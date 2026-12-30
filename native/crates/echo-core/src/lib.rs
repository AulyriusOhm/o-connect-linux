pub mod usb;
use std::{env, fs, os::unix::fs::FileTypeExt, path::PathBuf};

pub struct Service {
    pub name: &'static str,
    pub socket: PathBuf,
}

impl Service {
    pub fn socket_present(&self) -> std::io::Result<bool> {
        match fs::symlink_metadata(&self.socket) {
            Ok(meta) => Ok(meta.file_type().is_socket()),
            Err(e) if e.kind() == std::io::ErrorKind::NotFound => Ok(false),
            Err(e) => Err(e),
        }
    }
}

pub fn services() -> [Service; 1] {
    [("Contrôle à distance", "RC_IPC_SOCKET", "/tmp/dsprc-ipc")].map(|(name, key, default)| {
        Service {
            name,
            socket: env::var_os(key)
                .filter(|v| !v.is_empty())
                .map_or_else(|| default.into(), PathBuf::from),
        }
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::{fs::symlink, net::UnixListener};

    #[test]
    fn only_a_socket_counts_as_present() -> std::io::Result<()> {
        let dir = tempfile::tempdir()?;
        let service = Service {
            name: "Test",
            socket: dir.path().join("ipc"),
        };
        assert!(!service.socket_present()?);
        fs::write(&service.socket, b"")?;
        assert!(!service.socket_present()?);
        fs::remove_file(&service.socket)?;
        let _listener = UnixListener::bind(&service.socket)?;
        assert!(service.socket_present()?);

        let alias = Service {
            name: "Alias",
            socket: dir.path().join("link"),
        };
        symlink(&service.socket, &alias.socket)?;
        assert!(!alias.socket_present()?);
        Ok(())
    }
}
