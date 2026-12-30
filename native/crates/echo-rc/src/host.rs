use serde_json::{Value, json};
use std::{
    env, fs,
    path::Path,
    process::{Child, Command, Stdio},
};
#[derive(Default)]
pub struct Host {
    inhibit: Option<Child>,
}
fn available(name: &str) -> bool {
    env::var_os("PATH").is_some_and(|path| env::split_paths(&path).any(|p| p.join(name).is_file()))
}
fn run(dry: bool, commands: &[&[&str]]) -> Value {
    let Some(cmd) = commands.iter().find(|c| dry || available(c[0])) else {
        return json!({"ok":false,"error":"outil indisponible"});
    };
    if dry {
        return json!({"ok":true,"dry_run":true,"cmd":cmd});
    }
    let short = |b: &[u8]| {
        String::from_utf8_lossy(b)
            .trim()
            .chars()
            .take(400)
            .collect::<String>()
    };
    match Command::new("timeout")
        .args(["-k", "1", "4"])
        .args(*cmd)
        .output()
    {
        Ok(o) => {
            json!({"ok":o.status.success(),"cmd":cmd,"returncode":o.status.code(),"stdout":short(&o.stdout),"stderr":short(&o.stderr)})
        }
        Err(e) => json!({"ok":false,"cmd":cmd,"error":e.to_string()}),
    }
}
impl Host {
    fn release(&mut self) {
        if let Some(mut child) = self.inhibit.take() {
            drop(child.stdin.take());
            let _ = child.wait();
        }
    }
    pub fn handle(&mut self, route: &str, p: &Value) -> Option<Value> {
        let dry = matches!(
            env::var("RC_DRY_RUN")
                .unwrap_or_default()
                .to_lowercase()
                .as_str(),
            "1" | "true" | "yes" | "on"
        );
        let display = ["DISPLAY", "WAYLAND_DISPLAY"]
            .iter()
            .any(|k| env::var_os(k).is_some_and(|s| !s.is_empty()));
        Some(match route {
            "get_system_version" => {
                let release = fs::read_to_string("/etc/os-release").unwrap_or_default();
                json!(
                    release
                        .lines()
                        .find_map(|s| s.strip_prefix("PRETTY_NAME="))
                        .unwrap_or("Linux")
                        .trim_matches('"')
                )
            }
            "get_screen_capture_permission" => json!(display.to_string()),
            "apply_auxiliary_permission" => json!("true"),
            "get_auxiliary_permission" => {
                json!({"microphone":available("arecord")||available("parecord")||Path::new("/dev/snd").exists(),"screen_capture":display,"full_disk_access":true})
            }
            "lock_screen" => run(
                dry,
                &[
                    &["loginctl", "lock-session"],
                    &["xdg-screensaver", "lock"],
                    &["gnome-screensaver-command", "-l"],
                ],
            ),
            "unlock_screen" => run(
                dry,
                &[
                    &["loginctl", "unlock-session"],
                    &["xdg-screensaver", "reset"],
                ],
            ),
            "query_lock_status" => json!({"locked":false}),
            "client_set_mute" => {
                let muted = crate::service::flag(p, "set_mute", "mute");
                let f = if muted { "1" } else { "0" };
                let mut r = run(
                    dry,
                    &[
                        &["wpctl", "set-mute", "@DEFAULT_AUDIO_SINK@", f],
                        &["pactl", "set-sink-mute", "@DEFAULT_SINK@", f],
                    ],
                );
                r["muted"] = json!(muted);
                r
            }
            "set_audio" => {
                let sink = crate::service::text(if p["id"].is_null() {
                    &p["sink"]
                } else {
                    &p["id"]
                });
                if sink.is_empty() {
                    json!({"ok":true,"sink":""})
                } else if sink.starts_with('-') {
                    json!({"ok":false})
                } else {
                    run(dry, &[&["pactl", "set-default-sink", &sink]])
                }
            }
            "prevent_sleep_event" => {
                let cmd = [
                    "systemd-inhibit",
                    "--what=idle:sleep",
                    "--who=Écho",
                    "--why=Remote control session",
                    "cat",
                ];
                if !crate::service::flag(p, "prevent_flag", "prevent") {
                    self.release();
                    json!({"ok":true,"active":false})
                } else if dry {
                    json!({"ok":true,"dry_run":true,"active":true,"cmd":cmd})
                } else {
                    if self
                        .inhibit
                        .as_mut()
                        .is_none_or(|c| !matches!(c.try_wait(), Ok(None)))
                    {
                        self.inhibit = Command::new(cmd[0])
                            .args(&cmd[1..])
                            .stdin(Stdio::piped())
                            .stdout(Stdio::null())
                            .spawn()
                            .ok();
                    }
                    json!({"ok":self.inhibit.is_some(),"active":self.inhibit.is_some(),"cmd":cmd,"pid":self.inhibit.as_ref().map(Child::id)})
                }
            }
            _ => return None,
        })
    }
}
impl Drop for Host {
    fn drop(&mut self) {
        self.release();
    }
}
