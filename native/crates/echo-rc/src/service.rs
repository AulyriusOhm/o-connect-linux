use crate::{error, host::Host};
use percent_encoding::percent_decode_str;
use serde_json::{Value, json};
use std::{
    collections::VecDeque,
    env, fs, io,
    path::{Path, PathBuf},
    time::{SystemTime, UNIX_EPOCH},
};
pub fn text(v: &Value) -> String {
    match v {
        Value::String(s) => s.clone(),
        Value::Number(n) => n.to_string(),
        _ => String::new(),
    }
}
pub fn flag(p: &Value, a: &str, b: &str) -> bool {
    let v = p.get(a).unwrap_or(&p[b]);
    v.as_bool().unwrap_or_else(|| {
        v.as_f64().is_some_and(|x| x != 0.)
            || matches!(
                text(v).trim().to_lowercase().as_str(),
                "1" | "on" | "yes" | "true"
            )
    })
}
fn active(t: &Value) -> bool {
    matches!(t["status"].as_str(), Some("queued" | "running"))
}
fn fallback(a: &Value, b: &Value) -> String {
    let s = text(a);
    if s.is_empty() { text(b) } else { s }
}
struct Store {
    path: PathBuf,
    rows: Vec<Value>,
}
impl Store {
    fn load(path: PathBuf) -> io::Result<Self> {
        let rows = match fs::read(&path) {
            Ok(bytes) => serde_json::from_slice(&bytes)?,
            Err(e) if e.kind() == io::ErrorKind::NotFound => vec![],
            Err(e) => return Err(e),
        };
        Ok(Self { path, rows })
    }
    fn save(&mut self, rows: Vec<Value>) -> io::Result<()> {
        let dir = self.path.parent().unwrap_or(Path::new("."));
        fs::create_dir_all(dir)?;
        let tmp = tempfile::NamedTempFile::new_in(dir)?;
        serde_json::to_writer(&tmp, &rows)?;
        tmp.persist(&self.path)?;
        self.rows = rows;
        Ok(())
    }
}
pub struct Service {
    history: Store,
    tasks: Store,
    session: Option<Value>,
    state: Value,
    trans: VecDeque<Value>,
    host: Host,
    counter: u64,
}
impl Service {
    pub fn new() -> io::Result<Self> {
        let root = env::var_os("XDG_STATE_HOME")
            .filter(|s| !s.is_empty())
            .map(PathBuf::from)
            .or_else(|| env::var_os("HOME").map(|p| PathBuf::from(p).join(".local/state")))
            .ok_or_else(|| io::Error::other("HOME absent"))?
            .join("oplus-connect");
        let store = |key: &str, name: &str| {
            Store::load(
                env::var_os(key)
                    .filter(|s| !s.is_empty())
                    .map_or_else(|| root.join(name), PathBuf::from),
            )
        };
        Ok(Self {
            history: store("RC_HISTORY_PATH", "rc-history.json")?,
            tasks: store("RC_FILE_QUEUE_PATH", "rc-file-queue.json")?,
            session: None,
            state: json!({}),
            trans: VecDeque::new(),
            host: Host::default(),
            counter: 0,
        })
    }
    fn event(&mut self, p: &Value, now: u64) -> io::Result<Value> {
        let n = text(&p["event_num"]).parse::<i64>().unwrap_or(0);
        let state = match n {
            1..=3 => {
                let mut session = p.clone();
                session["start_time"] = json!(now);
                self.session = Some(session);
                "started"
            }
            4.. => {
                let session = self.session.as_ref().unwrap_or(p);
                let id = fallback(&session["device_id"], &p["device_id"]);
                if !id.is_empty() {
                    let start = session["start_time"].as_u64().unwrap_or(now);
                    let mut rows = self.history.rows.clone();
                    rows.push(json!({
                        "id": format!("{id}-{start}"),
                        "device_id": id,
                        "device_name": fallback(&session["device_name"], &p["device_name"]),
                        "device_type": text(&p["device_type"]).parse::<i64>().unwrap_or(8),
                        "connect_type": text(&session["connect_method"]).parse::<u64>().unwrap_or(8),
                        "connect_method": fallback(&session["connect_method"], &p["connect_method"]),
                        "start_time": start,
                        "end_time": now,
                        "duration": now.saturating_sub(start),
                        "message_id": fallback(&p["message_id"], &session["message_id"])
                    }));
                    self.history.save(rows)?;
                }
                self.session = None;
                "stopped"
            }
            _ => "unknown",
        };
        Ok(json!({"event_num":n,"state":state}))
    }
    fn enqueue(&mut self, p: &Value, path: String, retry: bool, now: u64) -> io::Result<Value> {
        let mut rows = self.tasks.rows.clone();
        let existing = rows
            .iter()
            .position(|t| active(t) && t["file_path"] == path);
        let i = if let Some(i) = existing {
            i
        } else {
            self.counter += 1;
            rows.push(json!({"task_id":format!("rc-{now}-{}",self.counter),"exists":Path::new(&path).exists(),"file_path":path,"status":"queued","progress":0,"created_at":now,"resume":false,"retry":retry}));
            rows.len() - 1
        };
        let t = &mut rows[i];
        if p.get("resume").is_some() {
            t["resume"] = json!(flag(p, "resume", "resume"));
        }
        if retry {
            t["retry"] = json!(true);
        }
        if (existing.is_some() && retry) || (existing.is_none() && !p["retryTimestamp"].is_null()) {
            t["retry_timestamp"] = p["retryTimestamp"].clone();
        }
        let mut out = t.clone();
        out["accepted"] = json!(true);
        if existing.is_some() {
            out["duplicate"] = json!(true);
        }
        rows.drain(..rows.len().saturating_sub(50));
        self.tasks.save(rows)?;
        Ok(out)
    }
    pub fn handle(&mut self, ui: bool, route: &str, p: Value) -> io::Result<Value> {
        let p = if let Some(s) = p.as_str() {
            serde_json::from_str(s).unwrap_or_default()
        } else {
            p
        };
        let now = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap_or_default()
            .as_secs();
        let mut reply = json!({"status":200,"msg":""});
        let task = self.tasks.rows.iter().find(|t| active(t));
        let session = self.session.is_some();
        let decode = |a: &str, b: &str| {
            percent_decode_str(&fallback(&p[a], &p[b]))
                .decode_utf8_lossy()
                .into_owned()
        };
        let data = match route {
            "ping" => json!({"service":if ui{"rc-service-ui"}else{"rc-service"}}),
            "set_privacy_screen_user" | "set_privacy_screen"
                if ui == (route == "set_privacy_screen_user") =>
            {
                json!({"status":flag(&p,"status","isOpen")})
            }
            _ if ui => return Ok(error(404)),
            "init" => json!({"initialized":true}),
            "clear_state" | "silent_clear_state" => {
                self.session = None;
                json!({"cleared":true,"silent":route.starts_with("silent")})
            }
            "restart_session_opt" => json!({"restarted":true}),
            "accept_oppo_addr_session" => json!({"accepted":true}),
            "set_audio_by_type" => {
                json!({"selected":{"device_type":p.get("device_type").cloned().unwrap_or(json!("")),"type_uid":p.get("type_uid").cloned().unwrap_or(json!(""))}})
            }
            "rc_and_rf_event" => self.event(&p, now)?,
            "get_remote_control_active_state" => {
                json!({"active":session,"device_id":self.session.as_ref().map(|s|text(&s["device_id"])).unwrap_or_default()})
            }
            "UPDATE_DEVICE" => json!({"updated":true}),
            "WS_STATE" => json!({"ws_state":"local","cloud":false}),
            "CONTROL_STATE" => json!({"state":0,"active":session}),
            "data_trans_session" | "data_trans_session_encode" => {
                let inner = match &p["data_string"] {
                    Value::String(s) => serde_json::from_str(s).unwrap_or_default(),
                    v if v.is_object() => v.clone(),
                    _ => p.clone(),
                };
                let event = text(&inner["dateTransEvent"]);
                let kind = text(&inner["dateTransType"]);
                self.trans.push_back(json!({"timestamp":now,"event":event,"type":kind,"body":inner["dateTransMsgBody"]}));
                if self.trans.len() > 20 {
                    self.trans.pop_front();
                }
                json!({"accepted":true,"event":event,"type":kind})
            }
            "get_history_list" | "delete_history_list" | "update_history_device_name" => {
                if route != "get_history_list" {
                    let mut rows = self.history.rows.clone();
                    let id = text(&p["device_id"]);
                    let name = text(&p["device_name"]);
                    if route == "delete_history_list" {
                        rows.retain(|r| !id.is_empty() && r["device_id"] != id);
                    } else if !name.is_empty() {
                        for r in rows.iter_mut().filter(|r| r["device_id"] == id) {
                            r["device_name"] = json!(name);
                        }
                    }
                    self.history.save(rows)?;
                }
                json!(serde_json::to_string(&self.history.rows)?)
            }
            "send_file" | "retry_send_file" => {
                let path = decode("filepath", "file_path");
                if path.is_empty() {
                    return Ok(error(400));
                }
                self.enqueue(&p, path, route == "retry_send_file", now)?
            }
            "cancel_file_task" => {
                let mut rows = self.tasks.rows.clone();
                let mut n = 0;
                for t in rows.iter_mut().filter(|t| active(t)) {
                    t["status"] = json!("cancelled");
                    n += 1;
                }
                if n > 0 {
                    self.tasks.save(rows)?;
                }
                json!({"cancelled":n})
            }
            "check_file_task_status" => {
                let state = if task.is_some() { "active" } else { "inactive" };
                reply["state"] = json!(state);
                json!({"active":task.is_some(),"state":state,"tasks":self.tasks.rows.len()})
            }
            "get_file_task_info" => {
                reply["active_task"] = task.cloned().unwrap_or_else(
                    || json!({"task_id":"","file_path":"","status":"idle","progress":0}),
                );
                json!({"active":task.is_some(),"tasks":self.tasks.rows.len()})
            }
            "ping_file_task" => {
                json!({"alive":true,"active":task.is_some(),"task_id":task.map(|t|text(&t["task_id"])).unwrap_or_default()})
            }
            "set_file_path" => json!({"file_path":decode("p_opt_val","path")}),
            _ => match self.host.handle(route, &p) {
                Some(v) => v,
                None => return Ok(error(404)),
            },
        };
        if matches!(
            route,
            "init"
                | "restart_session_opt"
                | "accept_oppo_addr_session"
                | "set_privacy_screen"
                | "set_privacy_screen_user"
                | "set_audio_by_type"
                | "set_file_path"
                | "UPDATE_DEVICE"
                | "WS_STATE"
                | "CONTROL_STATE"
        ) {
            self.state[route] = p;
        }
        reply["data"] = data;
        Ok(reply)
    }
}
