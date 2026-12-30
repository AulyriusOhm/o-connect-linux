use oplus_connect_daemon::{probe, state::AppState};
use rustix::{fs::OFlags, process::geteuid};
use serde_json::{Value, json};
use std::{
    fs,
    io::{self, Read, Write},
    os::unix::fs::{MetadataExt, OpenOptionsExt},
    path::Path,
};

pub struct Pairing {
    pub id: String,
    pub name: String,
    key: [u8; 16],
}

fn invalid() -> io::Error {
    io::Error::other("Association locale invalide ou non privée")
}

impl Pairing {
    pub fn load(path: &Path) -> io::Result<Option<Self>> {
        let file = match fs::OpenOptions::new()
            .read(true)
            .custom_flags((OFlags::NOFOLLOW | OFlags::NONBLOCK).bits() as i32)
            .open(path)
        {
            Ok(file) => file,
            Err(e) if e.kind() == io::ErrorKind::NotFound => return Ok(None),
            Err(e) => return Err(e),
        };
        let meta = file.metadata()?;
        if !meta.is_file()
            || meta.uid() != geteuid().as_raw()
            || meta.mode() & 0o077 != 0
            || meta.len() > 4096
        {
            return Err(invalid());
        }
        let mut bytes = Vec::new();
        file.take(4097).read_to_end(&mut bytes)?;
        if bytes.len() < 28 || bytes.len() > 4096 || !bytes[..12].iter().all(u8::is_ascii_hexdigit)
        {
            return Err(invalid());
        }
        let id = String::from_utf8(bytes[..12].to_vec()).map_err(|_| invalid())?;
        let name = String::from_utf8(bytes[28..].to_vec()).map_err(|_| invalid())?;
        let key = bytes[12..28].try_into().map_err(|_| invalid())?;
        Ok(Some(Self { id, name, key }))
    }

    fn save(&self, path: &Path) -> io::Result<()> {
        if self.id.len() != 12 || !self.id.bytes().all(|b| b.is_ascii_hexdigit()) {
            return Err(invalid());
        }
        let mut file = tempfile::NamedTempFile::new_in(path.parent().ok_or_else(invalid)?)?;
        file.write_all(self.id.as_bytes())?;
        file.write_all(&self.key)?;
        file.write_all(self.name.as_bytes())?;
        file.as_file().sync_all()?;
        file.persist_noclobber(path).map_err(|e| e.error)?;
        Ok(())
    }

    pub async fn restore(&self) {
        probe::remember_session_ksc(&self.id, &self.key).await;
    }

    pub async fn remember(state: &AppState, request: &Value, path: &Path) -> io::Result<Self> {
        let ids = state.file_share.ready_device_ids();
        let [id] = ids.as_slice() else {
            return Err(invalid());
        };
        let (token, key) = verified(state, id).await.ok_or_else(invalid)?;
        if request["id"] != *id || request["session"] != token {
            return Err(invalid());
        }
        let phones = state.devices.read().await;
        let name = phones
            .values()
            .find(|p| p.device_id.eq_ignore_ascii_case(id))
            .map(|p| {
                p.device_name
                    .chars()
                    .filter(|c| !c.is_control())
                    .take(64)
                    .collect::<String>()
            })
            .filter(|s| !s.is_empty())
            .unwrap_or_else(|| "Mon OPPO".into());
        drop(phones);
        let pairing = Self {
            id: id.to_ascii_uppercase(),
            key,
            name,
        };
        pairing.save(path)?;
        Ok(pairing)
    }
}

// The desktop's own KSC can be shared by multiple outgoing connections.
// Only a phone-specific key verified on a live data channel can be remembered.
async fn verified(state: &AppState, id: &str) -> Option<(u64, [u8; 16])> {
    let (token, key) = state.verified_pairing(id).await?;
    let local = probe::KSC.as_ref().ok()?;
    (key != local.key.as_slice()).then_some((token, key))
}

pub async fn status(state: &AppState, device: Option<&String>, stored: Option<&Pairing>) -> Value {
    let active = match device {
        Some(id) => verified(state, id).await,
        None => None,
    };
    let matched = stored.is_some_and(|p| {
        device.is_some_and(|id| p.id.eq_ignore_ascii_case(id))
            && active.is_some_and(|(_, key)| p.key == key)
    });
    json!({"saved":stored.map(|p| &p.name), "matched":matched, "session":active.map(|(token,_)| token)})
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::os::unix::fs::{PermissionsExt, symlink};

    #[tokio::test]
    async fn restored_key_requires_a_confirmed_data_channel() {
        use oplus_connect_daemon::panta;
        use tokio::{
            io::{AsyncReadExt, AsyncWriteExt},
            net::{TcpListener, TcpStream},
        };
        async fn read(sock: &mut TcpStream) -> Vec<u8> {
            let mut data = vec![0; sock.read_u16().await.unwrap() as usize];
            sock.read_exact(&mut data).await.unwrap();
            data
        }
        tokio::time::timeout(std::time::Duration::from_secs(3), async {
            let state = AppState::new();
            let pair = Pairing {
                id: "010203040506".into(),
                name: "Test".into(),
                key: [37; 16],
            };
            pair.restore().await;
            let listener = TcpListener::bind("127.0.0.1:0").await.unwrap();
            let mut phone = TcpStream::connect(listener.local_addr().unwrap())
                .await
                .unwrap();
            let (socket, addr) = listener.accept().await.unwrap();
            let server = tokio::spawn(panta::serve_with_events(
                socket,
                addr,
                "test",
                1,
                |id| async move { probe::session_ksc_for_device(&id).await },
                None,
                Some(state.clone()),
            ));
            assert_eq!(read(&mut phone).await[0], panta::MSG_EPI_OFFER);
            let nonce = *b"12345678";
            let counter = 47_u64;
            let mut request = vec![panta::MSG_AUTH_REQUEST, 2];
            request.extend(nonce);
            request.extend(counter.to_be_bytes());
            request.extend(panta::mac_client(&pair.key, &nonce, counter));
            request.extend([1, 2, 3, 4, 5, 6]);
            request.extend([0; 6]);
            phone.write_u16(request.len() as u16).await.unwrap();
            phone.write_all(&request).await.unwrap();
            let response = read(&mut phone).await;
            assert_eq!(response[0], panta::MSG_AUTH_RESPONSE);
            assert!(state.verified_pairing(&pair.id).await.is_none());
            let mut confirmation = vec![panta::MSG_AUTH_CONFIRM, 2, 0];
            confirmation.extend(panta::mac_confirm(
                &pair.key,
                response[3..11].try_into().unwrap(),
                counter,
            ));
            phone.write_u16(confirmation.len() as u16).await.unwrap();
            phone.write_all(&confirmation).await.unwrap();
            read(&mut phone).await;
            assert!(
                state
                    .verified_pairing(&pair.id)
                    .await
                    .is_some_and(|(_, key)| key == pair.key)
            );
            drop(phone);
            server.await.unwrap();
            assert!(state.verified_pairing(&pair.id).await.is_none());
        })
        .await
        .unwrap();
    }

    #[tokio::test]
    async fn private_pairing_restores_only_the_saved_device() -> io::Result<()> {
        let dir = tempfile::tempdir()?;
        let path = dir.path().join("phone");
        let p = Pairing {
            id: "012345ABCDEF".into(),
            name: "Téléphone".into(),
            key: [23; 16],
        };
        assert!(Pairing::load(&path)?.is_none());
        p.save(&path)?;
        assert!(p.save(&path).is_err());
        let saved = Pairing::load(&path)?.unwrap();
        assert_eq!(saved.name, p.name);
        saved.restore().await;
        assert_eq!(
            probe::session_ksc_for_device("012345abcdef").await,
            Some(p.key.to_vec())
        );
        assert!(
            probe::session_ksc_for_device("012345ABCDE0")
                .await
                .is_none()
        );
        let state = AppState::new();
        assert!(state.verified_pairing(&p.id).await.is_none());
        let status = status(&state, Some(&p.id), Some(&p)).await;
        assert_eq!(
            status,
            json!({"saved":"Téléphone","matched":false,"session":null})
        );
        let link = dir.path().join("link");
        symlink(&path, &link)?;
        assert!(Pairing::load(&link).is_err());
        fs::set_permissions(&path, fs::Permissions::from_mode(0o644))?;
        assert!(Pairing::load(&path).is_err());
        fs::remove_file(&path)?;
        assert!(Pairing::load(&path)?.is_none());
        Ok(())
    }
}
