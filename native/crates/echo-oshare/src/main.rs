mod cast;
mod diagnostics;
mod pairing;
use oplus_connect_daemon::{discovery::Announcer, probe, state::AppState};
use pairing::Pairing;
use serde_json::{Value, json};
use std::{io, path::PathBuf, time::Duration};
use tokio::{
    io::{AsyncBufReadExt, BufReader},
    net::TcpListener,
};

async fn listen(port: u16) -> io::Result<TcpListener> {
    TcpListener::bind((std::net::Ipv4Addr::UNSPECIFIED, port))
        .await
        .map_err(|e| {
            io::Error::new(
                e.kind(),
                format!("Port {port} indisponible : {e}. Arrêtez la pile DSP avant OShare."),
            )
        })
}

fn nearby(state: &AppState) -> Option<Value> {
    let mut phones = state
        .list_discovered_devices()
        .into_iter()
        .filter(|p| p.device_type == "phone");
    let p = phones.next()?;
    if phones.next().is_some() {
        return None;
    }
    Some(json!({"id": p.device_id, "name": p.device_name, "ip": p.ip_address, "port": p.port}))
}

async fn command(state: &AppState, cmd: &Value) -> Result<(), String> {
    if let Some(target) = cmd.get("connect") {
        if nearby(state).as_ref() != Some(target) || !state.file_share.ready_device_ids().is_empty()
        {
            return Err("Téléphone indisponible. Relancez la recherche.".into());
        }
        let ip = target["ip"]
            .as_str()
            .and_then(|s| s.parse().ok())
            .ok_or("Adresse invalide")?;
        let port = target["port"].as_u64().ok_or("Port absent")? as u16;
        let id = target["id"]
            .as_str()
            .ok_or("Identifiant absent")?
            .to_owned();
        let state = state.clone();
        tokio::spawn(async move {
            let result =
                oplus_connect_daemon::reverse::connect_with_port(ip, port, id, state).await;
            println!("{}", json!({"outgoing":result.is_ok()}));
        });
        return Ok(());
    }
    if let Some(enabled) = cmd["alerts"].as_bool() {
        state
            .alerts_enabled
            .store(enabled, std::sync::atomic::Ordering::Relaxed);
        return Ok(());
    }
    if let (Some(ip), Some(id), Some(yes)) = (
        cmd["ip"].as_str(),
        cmd["id"].as_str(),
        cmd["accept"].as_bool(),
    ) {
        let ok = if yes {
            probe::accept_peer(ip, id).await
        } else {
            probe::reject_peer(ip, id).await
        };
        return ok.then_some(()).ok_or_else(|| "Demande expirée.".into());
    }
    let device = cmd["device"].as_str().ok_or("Destinataire absent")?;
    let paths: Vec<PathBuf> =
        serde_json::from_value(cmd["paths"].clone()).map_err(|e| e.to_string())?;
    if paths.is_empty() || paths.iter().any(|p| !p.is_absolute()) {
        return Err("Sélection invalide".into());
    }
    state
        .file_share
        .send_paths(Some(device), &paths, false)
        .await
        .map(|_| ())
}

async fn clipboard_result(state: &AppState, cmd: &Value) -> Value {
    let device = cmd["device"].as_str();
    let session = cmd["session"].as_u64();
    let message = match (device, session, cmd["clipboard"].as_str()) {
        (Some(id), Some(token), Some(text)) if !id.trim().is_empty() && token != 0 => {
            match state.send_clipboard(id, token, text).await {
                Ok(()) => "Texte écrit sur le canal du téléphone.",
                Err(message) => message,
            }
        }
        _ => "Texte, appareil ou session invalide.",
    };
    json!({"clipboard_result":message, "session":session, "device":device})
}

async fn run() -> io::Result<()> {
    if std::env::var_os("OPLUS_AUTO_ACCEPT").is_some()
        || std::env::var("WAYLAND_DISPLAY").as_deref() != Ok("/dev/null")
    {
        return Err(io::Error::other("Démarrez OShare depuis Écho."));
    }
    probe::initialize_ksc()?;
    let state = AppState::new();
    let mut events = state.event_sender.subscribe();
    let mut sockets = vec![];
    for port in [
        10150, 10152, 10155, 46888, 46999, 47888, 47999, 48999, 48888,
    ] {
        sockets.push((port, listen(port).await?));
    }
    let path = oplus_connect_daemon::net_utils::config_dir().join("oppo-connect/echo-pairing.bin");
    let mut stored = Pairing::load(&path)?;
    if let Some(pair) = &stored {
        pair.restore().await;
    }
    let announcer = Announcer::new(10150)?.spawn_with_state(state.clone(), || None);
    for (port, socket) in sockets {
        if port < 20000 {
            tokio::spawn(probe::serve_port_probe(socket, state.clone()));
        } else {
            tokio::spawn(probe::serve_data_listener_with_state(socket, state.clone()));
        }
    }
    state.request_discovery();
    let mut lines = BufReader::new(tokio::io::stdin()).lines();
    let mut tick = tokio::time::interval(Duration::from_millis(300));
    let mut previous = Value::Null;
    let mut mirror = cast::Mirror::default();
    loop {
        tokio::select! {
            line = lines.next_line() => {
                let Some(line) = line? else {break};
                let Ok(cmd) = serde_json::from_str::<Value>(&line) else { continue };
                if cmd.get("clipboard").is_some() {
                    println!("{}", clipboard_result(&state, &cmd).await);
                } else if cmd.get("mirror").is_some() {
                    mirror.command(&state, &cmd).await;
                } else if let Some(request) = cmd.get("remember") {
                    match Pairing::remember(&state, request, &path).await {
                        Ok(pair) => stored = Some(pair),
                        Err(_) => println!("{}", json!({"pair_error":"Association impossible. Vérifiez la connexion du téléphone."})),
                    }
                } else if cmd["forget"] == true && stored.is_some() {
                    if std::fs::remove_file(&path).is_ok() {
                        println!("{}", json!({"forgotten":true}));
                        break;
                    }
                    println!("{}", json!({"pair_error":"Impossible de supprimer l’association locale."}));
                } else if let Err(e) = command(&state,&cmd).await {println!("{}", json!({"error":e}));}
            }
            event = events.recv() => {
                let Ok(raw) = event else { continue };
                let Ok(v) = serde_json::from_str::<Value>(&raw) else { continue };
                if v["payload"]["event"] == "onConnectRequested" {
                    println!("{}", json!({"request":v["payload"]["data"]}));
                } else if v["event"] == "file_transfer_update" && v["data"]["direction"] == "incoming" && v["data"]["state"] == "done" {
                    println!("{}", json!({"received":v["data"]["files"]}));
                }
            }
            _ = tick.tick() => {
                let devices = state.file_share.ready_device_ids();
                let device = match devices.as_slice() { [one] => Some(one), _ => None };
                let pairing = pairing::status(&state, device, stored.as_ref()).await;
                let session = match device {
                    Some(id) => state.verified_pairing(id).await.map(|(token,_)| token),
                    None => None,
                };
                let phones = state.devices.read().await;
                let name = device.and_then(|id| phones.values().find(|p| p.device_id.eq_ignore_ascii_case(id))).map(|p| &p.device_name);
                let transfers = state.file_share.list_transfers();
                let recent = transfers.iter().take(2).map(|r| json!({
                    "name":r.files.first(),"state":r.state,"direction":r.direction,
                    "total_bytes":r.total_bytes,"transferred_bytes":r.transferred_bytes
                })).collect::<Vec<_>>();
                let status = json!({"device":device,"session":session,"name":name,"count":devices.len(),"transfer":transfers.first(),
                    "pairing":pairing,"nearby":nearby(&state),"recent":recent,"alerts":state.alerts_enabled.load(std::sync::atomic::Ordering::Relaxed)});
                if status != previous {println!("{status}");previous=status;}
            }
        }
    }
    mirror.shutdown().await;
    announcer.shutdown().await.map_err(io::Error::other)
}

#[tokio::main]
async fn main() {
    diagnostics::init();
    if let Err(e) = run().await {
        println!("{}", json!({"error":e.to_string()}));
        std::process::exit(1);
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use oplus_connect_daemon::state::DiscoveredDevice;

    #[tokio::test]
    async fn clipboard_errors_are_addressed_and_private() {
        let state = AppState::new();
        let token = state.attach_data_session("A").await;
        for text in [
            json!("confidentiel"),
            json!(null),
            json!(""),
            json!("é".repeat(8193)),
        ] {
            let cmd = json!({"clipboard":text,"device":"A","session":token});
            let result = clipboard_result(&state, &cmd).await;
            assert_eq!(result["device"], "A");
            assert_eq!(result["session"], token);
            assert!(result["clipboard_result"].is_string());
            assert!(!result.to_string().contains("confidentiel"));
        }
        assert_eq!(
            clipboard_result(&state, &json!({"clipboard":"x"})).await,
            json!({"clipboard_result":"Texte, appareil ou session invalide.","session":null,"device":null})
        );
        assert_eq!(
            state.send_clipboard("A", token, &"é".repeat(8192)).await,
            Err("Session non vérifiée ou expirée.")
        );
        assert_eq!(
            state.send_clipboard("A", token, &"é".repeat(8193)).await,
            Err("Texte vide ou supérieur à 16 384 octets.")
        );
    }

    #[tokio::test]
    async fn only_offer_a_single_current_phone() {
        let state = AppState::new();
        let phone = |id: &str, ip: &str| DiscoveredDevice {
            device_id: id.into(),
            device_name: "OPPO".into(),
            device_type: "phone".into(),
            ip_address: ip.into(),
            port: 10152,
            last_seen: 1,
        };
        assert!(nearby(&state).is_none());
        state.upsert_discovered_device(phone("A", "192.168.1.2"));
        let target = nearby(&state).unwrap();
        assert_eq!(target["id"], "A");
        state.upsert_discovered_device(phone("A", "192.168.1.3"));
        assert!(command(&state, &json!({"connect":target})).await.is_err());
        state.upsert_discovered_device(phone("B", "192.168.1.4"));
        assert!(nearby(&state).is_none());
    }
    #[tokio::test]
    async fn stale_approval_and_unaddressed_send_fail() {
        let state = AppState::new();
        for input in [
            r#"{"ip":"127.0.0.1","id":"expired","accept":true}"#,
            r#"{"paths":["/tmp/file"]}"#,
            r#"{"device":"x","paths":["../file"]}"#,
        ] {
            assert!(
                command(&state, &serde_json::from_str(input).unwrap())
                    .await
                    .is_err()
            );
        }
    }
}
