mod audio;
mod media;
mod offer;
mod video;

use anyhow::{Context, Result, bail, ensure};
use oplus_connect_daemon::{cast::server::PeerRole, state::AppState};
use serde_json::{Value, json};
use std::{collections::HashSet, time::Duration};
use tokio::{
    sync::watch,
    task::{JoinHandle, JoinSet},
    time::{self, Instant},
};

#[derive(Default)]
pub struct Mirror {
    active: Option<(watch::Sender<bool>, JoinHandle<()>)>,
}

fn report(phase: &str) {
    println!("{}", json!({"mirror":phase}));
}

impl Mirror {
    pub async fn command(&mut self, state: &AppState, cmd: &Value) {
        if cmd["mirror"] == false {
            if let Some((stop, _)) = &self.active {
                stop.send_replace(true);
            }
            return;
        }
        if self
            .active
            .as_ref()
            .is_some_and(|(_, job)| !job.is_finished())
        {
            return;
        }
        let devices = state.file_share.ready_device_ids();
        let [device] = devices.as_slice() else {
            report("expired");
            return;
        };
        let Some((token, _)) = state.verified_pairing(device).await else {
            report("expired");
            return;
        };
        if cmd["device"] != *device || cmd["session"] != token || cmd["mirror"] != true {
            report("expired");
            return;
        }
        let (stop, mut cancelled) = watch::channel(false);
        let state = state.clone();
        let device = device.clone();
        report("starting");
        let job = tokio::spawn(async move {
            let result = tokio::select! {
                _=cancelled.changed()=>Ok(()),
                result=run(&state,&device,token)=>result,
            };
            if current(&state, &device, token).await {
                let _ = state.cast.stop(&device).await;
            }
            report(if result.is_ok() { "idle" } else { "failed" });
        });
        self.active = Some((stop, job));
    }

    pub async fn shutdown(self) {
        if let Some((stop, job)) = self.active {
            stop.send_replace(true);
            let _ = time::timeout(Duration::from_secs(2), job).await;
        }
    }
}

async fn current(state: &AppState, device: &str, token: u64) -> bool {
    state
        .verified_pairing(device)
        .await
        .is_some_and(|(active, _)| active == token)
}

async fn run(state: &AppState, device: &str, token: u64) -> Result<()> {
    let bus = &state.cast;
    let started = bus.start(device, true).await.map_err(anyhow::Error::msg)?;
    let local = started
        .local_addr
        .context("Adresse du miroir absente")?
        .ip();
    let mut peers = JoinSet::new();
    let mut seen = HashSet::new();
    let mut playing = false;
    let (visible, mut frames) = watch::channel(false);
    let deadline = Instant::now() + Duration::from_secs(35);
    let mut poll = time::interval(Duration::from_millis(300));
    loop {
        tokio::select! {
            _=time::sleep_until(deadline),if !*frames.borrow()=>bail!("Aucune image reçue"),
            _=frames.changed()=>report("playing"),
            Some(ended)=peers.join_next(),if !peers.is_empty()=>{
                let (role,result)=ended?;
                if role!=PeerRole::Audio{return result;}
            },
            _=poll.tick()=>{
                ensure!(current(state,device,token).await,"Téléphone déconnecté");
                let status=bus.status(device).await.map_err(anyhow::Error::msg)?.status.context("Miroir arrêté")?;
                // ColorOS arms both receivers on the video bus before either SDP offer.
                if !playing {
                    let Some(&video) = status.connection_ids.iter().find(|id| {
                        status.peer_roles.get(id) != Some(&PeerRole::Audio)
                    }) else { continue };
                    bus.send(device, video, json!({"cmd":"start_play"})).await.map_err(anyhow::Error::msg)?;
                    playing = true;
                }
                for id in status.connection_ids {
                    if !seen.insert(id) { continue; }
                    ensure!(seen.len() <= 4, "Trop de flux");
                    let role = status.peer_roles.get(&id).copied().unwrap_or_default();
                    let stream = media::run(bus.clone(), device.to_owned(), id, role, local, visible.clone());
                    peers.spawn(async move { (role, stream.await) });
                }
            }
        }
    }
}
