use crate::tray::Event;
use async_channel::Sender;
use std::{
    env,
    fs::{self, OpenOptions},
    io,
    os::unix::{
        fs::{DirBuilderExt, MetadataExt, OpenOptionsExt},
        net::UnixDatagram,
    },
    path::Path,
};

pub fn start(tx: Sender<Event>) -> io::Result<bool> {
    let runtime =
        env::var_os("XDG_RUNTIME_DIR").ok_or_else(|| io::Error::other("XDG_RUNTIME_DIR absent"))?;
    let dir = Path::new(&runtime).join("echo-native");
    let stop = env::args_os().nth(1).is_some_and(|s| s == "--stop");
    listen(&dir, tx, stop)
}
fn listen(dir: &Path, tx: Sender<Event>, stop: bool) -> io::Result<bool> {
    if let Err(e) = fs::DirBuilder::new().mode(0o700).create(dir)
        && e.kind() != io::ErrorKind::AlreadyExists
    {
        return Err(e);
    }
    let meta = fs::symlink_metadata(dir)?;
    if !meta.is_dir() || meta.mode() & 0o077 != 0 || meta.uid() != fs::metadata("/proc/self")?.uid()
    {
        return Err(io::Error::other("Répertoire de session non privé"));
    }
    let lock = OpenOptions::new()
        .create(true)
        .truncate(false)
        .mode(0o600)
        .write(true)
        .open(dir.join("lock"))?;
    let path = dir.join("control");
    match lock.try_lock() {
        Err(std::fs::TryLockError::WouldBlock) => {
            let socket = UnixDatagram::unbound()?;
            socket.set_nonblocking(true)?;
            socket.send_to(if stop { b"quit" } else { b"show" }, path)?;
            return Ok(false);
        }
        Err(e) => return Err(e.into()),
        Ok(()) if stop => return Ok(false),
        Ok(()) => {}
    }
    if let Err(e) = fs::remove_file(&path)
        && e.kind() != io::ErrorKind::NotFound
    {
        return Err(e);
    }
    let socket = UnixDatagram::bind(&path)?;
    std::thread::spawn(move || {
        let _lock = lock;
        let mut buf = [0; 5];
        while let Ok(n) = socket.recv(&mut buf) {
            let event = match &buf[..n] {
                b"show" => Event::Show,
                b"quit" => Event::Quit,
                _ => continue,
            };
            if tx.try_send(event).is_err() {
                break;
            }
        }
    });
    Ok(true)
}
#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn second_instance_signals_first() -> io::Result<()> {
        let d = tempfile::tempdir()?;
        let dir = d.path().join("session");
        let (tx, rx) = async_channel::unbounded();
        assert!(listen(&dir, tx.clone(), false)?);
        assert!(!listen(&dir, tx.clone(), false)?);
        assert!(matches!(rx.recv_blocking(), Ok(Event::Show)));
        assert!(!listen(&dir, tx, true)?);
        assert!(matches!(rx.recv_blocking(), Ok(Event::Quit)));
        Ok(())
    }
}
