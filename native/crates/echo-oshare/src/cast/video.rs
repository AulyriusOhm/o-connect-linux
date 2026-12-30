use anyhow::{Result, ensure};
use std::{process::Stdio, sync::Arc};
use tokio::{
    io::{AsyncRead, AsyncReadExt, AsyncWrite, AsyncWriteExt},
    process::Command,
    sync::mpsc,
    task::JoinSet,
};

#[derive(Debug)]
pub enum WindowEvent {
    Input(Vec<u8>),
    DecoderError,
}

pub struct Video {
    tx: mpsc::Sender<(Arc<[u8]>, bool)>,
    controls: mpsc::Receiver<WindowEvent>,
    task: JoinSet<Result<()>>,
}

async fn send_video(
    mut input: impl AsyncWrite + Unpin,
    mut frames: mpsc::Receiver<(Arc<[u8]>, bool)>,
) -> Result<()> {
    while let Some((frame, ready)) = frames.recv().await {
        // The high bit announces that the WebRTC control channel is open.
        let header = frame.len() as u32 | (u32::from(ready) << 31);
        input.write_u32(header).await?;
        input.write_all(&frame).await?;
    }
    Ok(())
}

async fn read_controls(
    mut output: impl AsyncRead + Unpin,
    events: mpsc::Sender<WindowEvent>,
) -> Result<()> {
    while let Ok(len) = output.read_u8().await {
        if len == 0 {
            if events.send(WindowEvent::DecoderError).await.is_err() {
                break;
            }
            continue;
        }
        ensure!(matches!(len, 28 | 39 | 42), "Commande de contrôle invalide");
        let mut bytes = vec![0; len as usize];
        output.read_exact(&mut bytes).await?;
        ensure!(
            bytes.starts_with(&[0x81, 3, 1, 7]),
            "En-tête de contrôle invalide"
        );
        if events.send(WindowEvent::Input(bytes)).await.is_err() {
            break;
        }
    }
    Ok(())
}

#[tokio::test]
async fn control_pipe_preserves_order_and_rejects_truncation() {
    let (tx, mut rx) = mpsc::channel(4);
    let mut pipe = vec![0];
    for len in [42, 28, 39] {
        pipe.extend([len, 0x81, 3, 1, 7]);
        pipe.extend(vec![0; len as usize - 4]);
    }
    pipe.push(28);
    assert!(read_controls(pipe.as_slice(), tx).await.is_err());
    assert!(matches!(rx.recv().await, Some(WindowEvent::DecoderError)));
    for len in [42, 28, 39] {
        let Some(WindowEvent::Input(bytes)) = rx.recv().await else {
            panic!()
        };
        assert_eq!(bytes.len(), len);
    }
    assert!(rx.recv().await.is_none());
}

impl Video {
    pub fn start() -> Result<Self> {
        let mut cmd = Command::new(std::env::current_exe()?.with_file_name("echo-ui"));
        cmd.env_remove("WAYLAND_DISPLAY");
        for (src, dst) in [
            ("ECHO_CAST_WAYLAND", "WAYLAND_DISPLAY"),
            ("ECHO_CAST_X11", "DISPLAY"),
        ] {
            if let Some(value) = std::env::var_os(src) {
                cmd.env(dst, value);
            }
        }
        let mut child = cmd
            .arg("--mirror-window")
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .kill_on_drop(true)
            .spawn()?;
        let input = child.stdin.take().unwrap();
        let output = child.stdout.take().unwrap();
        let (tx, rx) = mpsc::channel(8);
        let (events, controls) = mpsc::channel(128);
        let mut task = JoinSet::new();
        task.spawn(async move {
            tokio::select! {
                status = child.wait() => ensure!(status?.success(), "Fenêtre du miroir indisponible"),
                result = send_video(input, rx) => result?,
                result = read_controls(output, events) => {
                    result?;
                    ensure!(child.wait().await?.success(), "Arrêt du décodeur");
                }
            }
            Ok(())
        });
        Ok(Self { tx, controls, task })
    }
    pub fn push(&self, frame: Arc<[u8]>, ready: bool) -> bool {
        self.tx.try_send((frame, ready)).is_ok()
    }
    pub fn ended(&mut self) -> Result<bool> {
        let Some(result) = self.task.try_join_next() else {
            return Ok(false);
        };
        result??;
        Ok(true)
    }
    pub async fn event(&mut self) -> WindowEvent {
        match self.controls.recv().await {
            Some(event) => event,
            None => std::future::pending().await,
        }
    }
}
