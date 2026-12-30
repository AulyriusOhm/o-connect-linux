mod host;
mod service;
use base64::{
    Engine,
    engine::general_purpose::{STANDARD_NO_PAD, URL_SAFE_NO_PAD},
};
use percent_encoding::percent_decode_str;
use serde_json::{Value, json};
use service::Service;
use std::{
    env, fs, io,
    os::unix::fs::{MetadataExt, PermissionsExt},
    path::PathBuf,
    sync::{Arc, Mutex},
    time::Duration,
};
use tokio::{
    io::{AsyncBufReadExt, AsyncReadExt, AsyncWriteExt, BufReader},
    net::{UnixListener, UnixStream},
    signal::unix::{SignalKind, signal},
    sync::{Semaphore, watch},
    time::timeout,
};
struct Socket {
    listener: UnixListener,
    path: PathBuf,
    ino: u64,
}
impl Drop for Socket {
    fn drop(&mut self) {
        if fs::symlink_metadata(&self.path).is_ok_and(|m| m.ino() == self.ino) {
            let _ = fs::remove_file(&self.path);
        }
    }
}
impl Socket {
    fn bind(key: &str, default: &str) -> io::Result<Self> {
        let path = env::var_os(key)
            .filter(|s| !s.is_empty())
            .map_or_else(|| PathBuf::from(default), PathBuf::from);
        let listener = UnixListener::bind(&path)?;
        let ino = fs::symlink_metadata(&path)?.ino();
        let socket = Self {
            listener,
            path,
            ino,
        };
        fs::set_permissions(&socket.path, fs::Permissions::from_mode(0o600))?;
        Ok(socket)
    }
}
fn params(raw: &str) -> Option<Value> {
    let text = percent_decode_str(raw).decode_utf8().ok()?;
    if text.is_empty() {
        return Some(json!({}));
    }
    if let Ok(v) = serde_json::from_str(&text) {
        return Some(v);
    }
    let b64 = text.trim_end_matches(['}', '=']);
    let bytes = STANDARD_NO_PAD
        .decode(b64)
        .or_else(|_| URL_SAFE_NO_PAD.decode(b64))
        .ok()?;
    serde_json::from_slice(&bytes)
        .or_else(|_| {
            serde_json::from_slice(&percent_encoding::percent_decode(&bytes).collect::<Vec<_>>())
        })
        .ok()
}
fn error(status: u16) -> Value {
    json!({"status":status,"data":{},"msg":match status{404=>"endpoint inconnu",405=>"méthode refusée",400=>"paramètres invalides",_=>"erreur interne"}})
}
type Shared = Arc<Mutex<Service>>;
async fn http(stream: UnixStream, ui: bool, service: Shared) -> io::Result<()> {
    let mut r = BufReader::new(stream);
    loop {
        let mut head = String::new();
        loop {
            let n = (&mut r)
                .take((65536 - head.len()) as u64)
                .read_line(&mut head)
                .await?;
            if n == 0 {
                return Ok(());
            }
            if head.ends_with("\r\n\r\n") {
                break;
            }
        }
        let mut lines = head.lines();
        let mut first = lines.next().unwrap_or_default().split_whitespace();
        let method = first.next().unwrap_or_default();
        let target = first.next().unwrap_or_default();
        let (route, query) = target
            .trim_start_matches('/')
            .split_once('?')
            .unwrap_or((target.trim_start_matches('/'), ""));
        let mut length = 0;
        let mut close = false;
        for line in lines {
            if let Some((key, value)) = line.split_once(':') {
                match key.to_ascii_lowercase().as_str() {
                    "content-length" => {
                        length = value.trim().parse::<usize>().unwrap_or(usize::MAX)
                    }
                    "connection" => close = value.trim().eq_ignore_ascii_case("close"),
                    "transfer-encoding" => return Ok(()),
                    _ => {}
                }
            }
        }
        if length > 1048576 {
            return Ok(());
        }
        let mut body = vec![0; length];
        r.read_exact(&mut body).await?;
        let input = match query
            .split('&')
            .find_map(|s| s.strip_prefix("params="))
            .filter(|s| !s.is_empty())
        {
            Some(raw) => params(raw),
            None => serde_json::from_slice(&body)
                .ok()
                .or_else(|| params(std::str::from_utf8(&body).ok()?)),
        };
        let reply = if !matches!(method, "GET" | "POST") {
            error(405)
        } else if let Some(data) = input {
            let svc = service.clone();
            let route = route.to_owned();
            tokio::task::spawn_blocking(move || {
                svc.lock()
                    .unwrap()
                    .handle(ui, &route, data)
                    .unwrap_or_else(|e| {
                        eprintln!("RC: {e}");
                        error(500)
                    })
            })
            .await
            .map_err(io::Error::other)?
        } else {
            error(400)
        };
        let status = reply["status"].as_u64().unwrap_or(500);
        let payload = reply.to_string();
        let conn = if close { "close" } else { "keep-alive" };
        let reason = if status == 200 { "OK" } else { "Error" };
        r.get_mut().write_all(format!("HTTP/1.1 {status} {reason}\r\nContent-Type: application/json\r\nContent-Length: {}\r\nConnection: {conn}\r\n\r\n{payload}",payload.len()).as_bytes()).await?;
        if close {
            return Ok(());
        }
    }
}
async fn events(mut stream: UnixStream, mut stop: watch::Receiver<bool>) -> io::Result<()> {
    let mut buf = [0; 512];
    for status in ["rc_service_connected", "rc_service_disconnected"] {
        let line = json!({"event":"bind_service","msg":json!({"status":status}).to_string()});
        stream.write_all(format!("{line}\n").as_bytes()).await?;
        if status == "rc_service_connected" {
            loop {
                tokio::select! {_=stop.changed()=>break,n=stream.read(&mut buf)=>if n?==0{return Ok(())}}
            }
        }
    }
    Ok(())
}
#[tokio::main(worker_threads = 2)]
async fn main() -> io::Result<()> {
    let mut term = signal(SignalKind::terminate())?;
    let mut int = signal(SignalKind::interrupt())?;
    let svc = Arc::new(Mutex::new(Service::new()?));
    let (stop, rx) = watch::channel(false);
    let mut tasks = tokio::task::JoinSet::new();
    for (i, (key, path)) in [
        ("RC_IPC_SOCKET", "/tmp/dsprc-ipc"),
        ("RCUI_IPC_SOCKET", "/tmp/dsprcui-ipc"),
        ("RC_EVENT_SOCKET", "/tmp/dsprc-event"),
        ("RCUI_EVENT_SOCKET", "/tmp/dsprcui-event"),
    ]
    .into_iter()
    .enumerate()
    {
        let socket = Socket::bind(key, path)?;
        let mut end = rx.clone();
        let svc = svc.clone();
        tasks.spawn(async move {
            let slots = Arc::new(Semaphore::new(32));
            loop {
                let (stream, _) = tokio::select! {
                    _ = end.changed() => return Ok::<_, io::Error>(()),
                    res = socket.listener.accept() => res?,
                };
                if stream.peer_cred()?.uid() != rustix::process::geteuid().as_raw() { continue; }
                let Ok(permit) = slots.clone().try_acquire_owned() else { continue; };
                let service = svc.clone();
                let mut done = end.clone();
                tokio::spawn(async move {
                    let _permit = permit;
                    if i >= 2 {
                        let _ = events(stream, done).await;
                    } else {
                        tokio::select! {
                            _ = done.changed() => (),
                            _ = timeout(Duration::from_secs(90), http(stream, i == 1, service)) => (),
                        }
                    }
                });
            }
        });
    }
    println!("echo-rc ready");
    tokio::select! {
        _ = term.recv() => (),
        _ = int.recv() => (),
        Some(result) = tasks.join_next() => result.map_err(io::Error::other)??,
    }
    stop.send_replace(true);
    while tasks.join_next().await.is_some() {}
    drop(rx);
    let _ = timeout(Duration::from_millis(300), stop.closed()).await;
    Ok(())
}
