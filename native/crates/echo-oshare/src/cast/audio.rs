use std::{
    ffi::{c_char, c_int, c_void},
    ptr::{self, NonNull},
    sync::{
        Arc,
        mpsc::{self, Receiver, SyncSender, TrySendError},
    },
    thread,
    time::{Duration, Instant},
};

const RATE: i32 = 48_000;
const CHANNELS: usize = 2;
const MAX_FRAMES: usize = 5760; // Opus: at most 120 ms per packet.
const RETRY: Duration = Duration::from_secs(2);
type Packet = (Instant, Arc<[u8]>);

#[derive(Default)]
pub(super) struct Audio {
    tx: Option<SyncSender<Packet>>,
    retry_at: Option<Instant>,
}

impl Audio {
    pub(super) fn push(&mut self, packet: Arc<[u8]>) {
        let now = Instant::now();
        if packet.is_empty() || self.retry_at.is_some_and(|t| now < t) {
            return;
        }
        if self.tx.is_none() {
            let (tx, rx) = mpsc::sync_channel(6);
            if let Err(err) = thread::Builder::new()
                .name("cast-audio".into())
                .spawn(move || play(rx))
            {
                eprintln!("Miroir · démarrage audio impossible : {err}");
                self.retry_at = Some(now + RETRY);
                return;
            }
            self.tx = Some(tx);
            self.retry_at = None;
        }
        // Never block WebRTC or video behind a suspended audio device.
        if let Some(tx) = &self.tx
            && let Err(TrySendError::Disconnected(_)) = tx.try_send((now, packet))
        {
            self.tx = None;
            self.retry_at = Some(now + RETRY);
        }
    }
}

fn play(rx: Receiver<Packet>) {
    let decoder = match Decoder::new() {
        Ok(decoder) => decoder,
        Err(code) => {
            eprintln!("Miroir · initialisation Opus impossible ({code})");
            return;
        }
    };
    let mut output = None;
    let mut pcm = [0i16; MAX_FRAMES * CHANNELS];
    let mut invalid = false;
    for (received, packet) in rx {
        if received.elapsed() > Duration::from_millis(150) {
            continue;
        }
        let samples = match decoder.decode(&packet, &mut pcm) {
            Ok(samples) => samples,
            Err(code) => {
                if !invalid {
                    eprintln!("Miroir · paquet Opus invalide ({code})");
                }
                invalid = true;
                continue;
            }
        };
        invalid = false;
        let sink = match output.get_or_insert_with(Output::open) {
            Ok(sink) => sink,
            Err(code) => {
                eprintln!("Miroir · sortie PulseAudio/PipeWire indisponible ({code})");
                return;
            }
        };
        if let Err(code) = sink.write(samples) {
            eprintln!("Miroir · sortie audio interrompue ({code})");
            return;
        }
    }
}

// Link the runtime SONAMEs: no development headers or unversioned symlinks.
#[link(name = "libopus.so.0", kind = "dylib", modifiers = "+verbatim")]
unsafe extern "C" {
    fn opus_decoder_create(rate: i32, channels: c_int, error: *mut c_int) -> *mut c_void;
    fn opus_decode(
        decoder: *mut c_void,
        data: *const u8,
        len: i32,
        pcm: *mut i16,
        frames: c_int,
        fec: c_int,
    ) -> c_int;
    fn opus_decoder_destroy(decoder: *mut c_void);
}

struct Decoder(NonNull<c_void>);

impl Decoder {
    fn new() -> Result<Self, i32> {
        let mut err = 0;
        let raw = unsafe { opus_decoder_create(RATE, CHANNELS as i32, &mut err) };
        NonNull::new(raw).map(Self).ok_or(err)
    }

    fn decode<'a>(
        &self,
        packet: &[u8],
        pcm: &'a mut [i16; MAX_FRAMES * CHANNELS],
    ) -> Result<&'a [i16], i32> {
        let len = i32::try_from(packet.len()).map_err(|_| -1)?;
        // SAFETY: the decoder stays on this worker; frame_size is per channel.
        let frames = unsafe {
            opus_decode(
                self.0.as_ptr(),
                packet.as_ptr(),
                len,
                pcm.as_mut_ptr(),
                MAX_FRAMES as i32,
                0,
            )
        };
        if frames < 0 {
            return Err(frames);
        }
        Ok(&pcm[..frames as usize * CHANNELS])
    }
}

impl Drop for Decoder {
    fn drop(&mut self) {
        unsafe { opus_decoder_destroy(self.0.as_ptr()) }
    }
}

#[repr(C)]
struct SampleSpec {
    format: c_int,
    rate: u32,
    channels: u8,
}

#[repr(C)]
struct BufferAttr {
    maxlength: u32,
    tlength: u32,
    prebuf: u32,
    minreq: u32,
    fragsize: u32,
}

#[link(name = "libpulse-simple.so.0", kind = "dylib", modifiers = "+verbatim")]
unsafe extern "C" {
    fn pa_simple_new(
        server: *const c_char,
        name: *const c_char,
        dir: c_int,
        dev: *const c_char,
        stream: *const c_char,
        spec: *const SampleSpec,
        map: *const c_void,
        attr: *const BufferAttr,
        error: *mut c_int,
    ) -> *mut c_void;
    fn pa_simple_write(
        s: *mut c_void,
        data: *const c_void,
        bytes: usize,
        error: *mut c_int,
    ) -> c_int;
    fn pa_simple_free(s: *mut c_void);
}

struct Output(NonNull<c_void>);

impl Output {
    fn open() -> Result<Self, i32> {
        const PA_STREAM_PLAYBACK: c_int = 1;
        const PA_SAMPLE_S16NE: c_int = if cfg!(target_endian = "little") { 3 } else { 4 };
        let spec = SampleSpec {
            format: PA_SAMPLE_S16NE,
            rate: RATE as u32,
            channels: CHANNELS as u8,
        };
        let bytes_per_ms = spec.rate / 1000 * CHANNELS as u32 * 2;
        let attr = BufferAttr {
            maxlength: 120 * bytes_per_ms,
            tlength: 60 * bytes_per_ms,
            prebuf: u32::MAX,
            minreq: 10 * bytes_per_ms,
            fragsize: u32::MAX,
        };
        let mut err = 0;
        // Null server and device follow the user's PulseAudio / pipewire-pulse defaults.
        let raw = unsafe {
            pa_simple_new(
                ptr::null(),
                c"O+ Connect".as_ptr(),
                PA_STREAM_PLAYBACK,
                ptr::null(),
                c"Miroir OPPO".as_ptr(),
                &spec,
                ptr::null(),
                &attr,
                &mut err,
            )
        };
        NonNull::new(raw).map(Self).ok_or(err)
    }

    fn write(&mut self, samples: &[i16]) -> Result<(), i32> {
        let mut err = 0;
        let status = unsafe {
            pa_simple_write(
                self.0.as_ptr(),
                samples.as_ptr().cast(),
                size_of_val(samples),
                &mut err,
            )
        };
        if status < 0 { Err(err) } else { Ok(()) }
    }
}

impl Drop for Output {
    fn drop(&mut self) {
        unsafe { pa_simple_free(self.0.as_ptr()) }
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn invalid_packet_does_not_stop_stereo_decoding() {
        let decoder = Decoder::new().unwrap();
        let mut pcm = [0; MAX_FRAMES * CHANNELS];
        assert!(decoder.decode(&[0xff], &mut pcm).is_err());
        for toc in [0xf8, 0xfc] {
            let samples = decoder.decode(&[toc, 0xff, 0xfe], &mut pcm).unwrap();
            assert_eq!(samples.len(), 960 * CHANNELS);
            assert!(samples.iter().all(|&s| s.abs() <= 1));
        }
    }

    #[test]
    fn slow_or_disconnected_output_never_blocks_media() {
        let (tx, rx) = mpsc::sync_channel(1);
        let mut audio = Audio {
            tx: Some(tx),
            retry_at: None,
        };
        audio.push(Arc::from([1]));
        audio.push(Arc::from([2]));
        assert_eq!(&*rx.try_recv().unwrap().1, &[1]);
        drop(rx);
        audio.push(Arc::from([3]));
        assert!(audio.tx.is_none());
        assert!(audio.retry_at.is_some());
    }
}
