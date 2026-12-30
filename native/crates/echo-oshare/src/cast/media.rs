// Adapted from YuKongA's cast_media/engine.rs (MIT, see LICENSE-YuKongA).
use super::{
    audio::Audio,
    offer::{normalize_offer, offer_mids},
    video::{Video, WindowEvent},
};
use anyhow::{Context, Result, bail};
use oplus_connect_daemon::cast::{
    control::CastRegistry,
    server::{IncomingMessage, PeerRole},
};
use serde_json::{Value, json};
use std::{
    net::IpAddr,
    sync::Arc,
    time::{Duration, Instant},
};
use str0m::{
    Candidate, Event, IceConnectionState, Input, Output, Rtc,
    change::SdpAnswer,
    media::{Direction, KeyframeRequestKind, MediaKind, Pt},
    net::{Protocol, Receive},
    rtp::Extension,
};
use tokio::{net::UdpSocket, sync::watch, time};

fn receiver(video: bool, audio: bool) -> Rtc {
    let mut builder = Rtc::builder()
        // A 720 × 1568 IDR can span far more than the default 30 packets.
        .set_reordering_size_video(512)
        .clear_codecs()
        .clear_extension_map()
        .set_extension(1, Extension::AudioLevel)
        .set_extension(2, Extension::AbsoluteSendTime)
        .set_extension(3, Extension::AbsoluteCaptureTime)
        .set_extension(5, Extension::TransportSequenceNumber)
        .set_extension(6, Extension::RtpMid)
        .set_extension(13, Extension::VideoOrientation);
    if video {
        builder
            .codec_config()
            .add_h264(Pt::new_with_value(100), None, true, 0x42e01f);
    }
    if audio {
        builder.codec_config().enable_opus(true, false);
    }
    builder.build(Instant::now())
}

#[derive(Default)]
struct Recovery {
    waiting: bool,
    last_request: Option<Instant>,
}

impl Recovery {
    fn accept(&mut self, contiguous: bool, keyframe: bool) -> bool {
        if keyframe {
            self.waiting = false;
        } else if !contiguous {
            self.waiting = true;
        }
        !self.waiting
    }

    fn due(&self) -> bool {
        self.waiting
            && self
                .last_request
                .is_none_or(|t| t.elapsed() >= Duration::from_millis(300))
    }
}

#[test]
fn skip_dependent_frames_after_loss_until_idr() {
    let mut recovery = Recovery::default();
    assert!(recovery.accept(true, true));
    assert!(recovery.accept(true, false));
    assert!(!recovery.accept(false, false));
    assert!(recovery.due());
    recovery.last_request = Some(Instant::now());
    assert!(!recovery.due());
    assert!(!recovery.accept(true, false));
    assert!(recovery.accept(false, true));
    assert!(recovery.accept(true, false));
    assert!(!recovery.due());
}

fn disconnected(payload: &Value) -> bool {
    let msg = &payload["msg"];
    [payload, msg, &payload["data"]]
        .iter()
        .any(|v| v["COMMAND"] == "REMOTE_DISCONNECT")
        || msg
            .as_str()
            .and_then(|s| serde_json::from_str::<Value>(s).ok())
            .is_some_and(|v| v["COMMAND"] == "REMOTE_DISCONNECT")
}

pub async fn run(
    bus: Arc<CastRegistry>,
    device: String,
    id: u64,
    role: PeerRole,
    local: IpAddr,
    visible: watch::Sender<bool>,
) -> Result<()> {
    let video = role != PeerRole::Audio;
    let audio = role != PeerRole::Video;
    let socket = UdpSocket::bind((local, 0)).await?;
    if video {
        rustix::net::sockopt::set_socket_recv_buffer_size(&socket, 4 * 1024 * 1024)?;
    }
    let addr = socket.local_addr()?;
    let mut rtc = receiver(video, audio);
    let candidate = Candidate::host(addr, Protocol::Udp)?;
    let ice = candidate.to_sdp_string();
    rtc.add_local_candidate(candidate);
    let mut api = rtc.sdp_api();
    let vmid =
        video.then(|| api.add_media(MediaKind::Video, Direction::RecvOnly, None, None, None));
    let amid =
        audio.then(|| api.add_media(MediaKind::Audio, Direction::RecvOnly, None, None, None));
    let input_id = video.then(|| api.add_channel("OdmfDataChannel".into()));
    let (offer, pending) = api.apply().context("Offre WebRTC absente")?;
    let mut pending = Some(pending);
    let sdp = normalize_offer(&offer.to_sdp_string());
    let mids = offer_mids(&sdp);
    let mid = mids.first().context("Canal vidéo absent")?;
    let send = |payload| bus.send(&device, id, payload);
    if video {
        send(json!({"cmd":"send","codec":"H264","type":"pc_codec"}))
            .await
            .map_err(anyhow::Error::msg)?;
        bus.configure_video(&device, id, 720, 30)
            .await
            .map_err(anyhow::Error::msg)?;
    }
    send(json!({"type":"offer","sdp":sdp}))
        .await
        .map_err(anyhow::Error::msg)?;
    send(json!({"type":"candidate","candidate":ice,"id":mid,"label":0}))
        .await
        .map_err(anyhow::Error::msg)?;
    // A slow signaling RPC must never stall UDP reception or keyboard events.
    let poll = || async {
        time::sleep(Duration::from_millis(25)).await;
        bus.receive(&device, id, 16)
            .await
            .map_err(anyhow::Error::msg)
    };
    let signal = poll();
    tokio::pin!(signal);
    let mut health = time::interval(Duration::from_millis(100));
    let mut buf = vec![0; 65536];
    let mut screen: Option<Video> = None;
    let mut control = None;
    let mut sound = Audio::default();
    let mut queue = std::collections::VecDeque::new();
    let mut candidates = Vec::new();
    let mut recovery = Recovery::default();
    while rtc.is_alive() {
        let deadline = loop {
            match rtc.poll_output()? {
                Output::Timeout(t) => break t,
                Output::Transmit(tx) => {
                    socket.send_to(&tx.contents, tx.destination).await?;
                }
                Output::Event(Event::IceConnectionStateChange(
                    IceConnectionState::Disconnected,
                )) => bail!("Connexion média perdue"),
                Output::Event(Event::ChannelOpen(id, _)) if Some(id) == input_id => {
                    control = Some(id);
                }
                Output::Event(Event::ChannelClose(id)) if control == Some(id) => {
                    control = None;
                }
                Output::Event(Event::MediaData(m)) if Some(m.mid) == vmid => {
                    if screen.is_none() {
                        screen = Some(Video::start()?);
                    }
                    if !recovery.accept(m.contiguous, m.is_keyframe()) {
                        continue;
                    }
                    if !screen.as_ref().unwrap().push(m.data, control.is_some()) {
                        recovery.waiting = true;
                    } else if !*visible.borrow() {
                        visible.send_replace(true);
                    }
                }
                Output::Event(Event::MediaData(m)) if Some(m.mid) == amid => sound.push(m.data),
                _ => {}
            }
        };
        if recovery.due()
            && let Some(mut writer) = vmid.and_then(|m| rtc.writer(m))
            && writer.is_request_keyframe_possible(KeyframeRequestKind::Pli)
        {
            let _ = writer.request_keyframe(None, KeyframeRequestKind::Pli);
            recovery.last_request = Some(Instant::now());
            continue;
        }
        if pending.is_none()
            && let Some(c) = candidates.pop()
        {
            rtc.add_remote_candidate(c);
            continue;
        }
        if let Some(item) = queue.pop_front() {
            match item {
                IncomingMessage::Control(v) if disconnected(&v) => break,
                IncomingMessage::Signaling(v) if v["type"] == "answer" => {
                    let answer = SdpAnswer::from_sdp_string(
                        v["sdp"].as_str().context("Réponse SDP absente")?,
                    )?;
                    rtc.sdp_api()
                        .accept_answer(pending.take().context("Réponse SDP répétée")?, answer)?;
                }
                IncomingMessage::Signaling(v) if v["type"] == "candidate" => {
                    if let Some(raw) = v["candidate"].as_str()
                        && let Ok(c) = Candidate::from_sdp_string(raw.trim_start_matches("a="))
                    {
                        if candidates.len() >= 64 {
                            bail!("Trop de candidats ICE");
                        }
                        candidates.push(c);
                    }
                }
                _ => {}
            }
            continue;
        }
        tokio::select! {
            event = async { screen.as_mut().unwrap().event().await }, if screen.is_some() => {
                match event {
                    WindowEvent::DecoderError => recovery.waiting = true,
                    WindowEvent::Input(bytes) => {
                        if let Some(mut channel) = control.and_then(|id| rtc.channel(id))
                            && !channel.write(true, &bytes)? {
                            bail!("Le canal de contrôle est saturé");
                        }
                    }
                }
            },
            messages = &mut signal => {
                queue.extend(messages?);
                signal.set(poll());
            },
            _ = health.tick() => {
                if let Some(player) = &mut screen && player.ended()? {
                    break;
                }
            },
            _ = time::sleep_until(deadline.into()) => rtc.handle_input(Input::Timeout(Instant::now()))?,
            packet = socket.recv_from(&mut buf) => {
                let (n, source) = packet?;
                if let Ok(contents) = (&buf[..n]).try_into() {
                    let packet = Receive { proto: Protocol::Udp, source, destination: addr, contents };
                    let input = Input::Receive(Instant::now(), packet);
                    if rtc.accepts(&input) {
                        rtc.handle_input(input)?;
                    }
                }
            }
        }
    }
    Ok(())
}

#[test]
fn offer_supports_split_and_bundled_audio() {
    for (video, audio) in [(true, true), (false, true), (true, false)] {
        let mut rtc = receiver(video, audio);
        let mut api = rtc.sdp_api();
        if video {
            api.add_media(MediaKind::Video, Direction::RecvOnly, None, None, None);
            api.add_channel("OdmfDataChannel".into());
        }
        if audio {
            api.add_media(MediaKind::Audio, Direction::RecvOnly, None, None, None);
        }
        let sdp = normalize_offer(&api.apply().unwrap().0.to_sdp_string());
        assert_eq!(sdp.contains("H264/90000"), video);
        assert_eq!(sdp.contains("opus/48000/2"), audio);
        assert!(!sdp.contains("bundle-only"));
        assert!(!offer_mids(&sdp).is_empty());
    }
}
