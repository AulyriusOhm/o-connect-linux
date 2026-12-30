mod clipboard;
use super::{Echo, Theme};
use gpui::{
    AnimationExt, Context, ExternalPaths, FontWeight, SpringAnimation, SpringConfig, div,
    prelude::*, px, relative, rgb,
};
use serde_json::{Value, json};
use std::{
    io::{self, BufRead, BufReader, Write},
    path::PathBuf,
    process::{Command, Stdio},
    thread,
};

#[derive(Default)]
pub struct OShare {
    tx: Option<async_channel::Sender<Value>>,
    status: Value,
    clipboard: clipboard::Clipboard,
    request: Option<Value>,
    error: String,
    stage: String,
    mirror_phase: String,
    pub connecting: bool,
    background: bool,
}

fn serve(
    commands: async_channel::Receiver<Value>,
    events: &async_channel::Sender<Value>,
) -> io::Result<()> {
    let path = std::env::current_exe()?.with_file_name("echo-oshare");
    let mut child = Command::new(path)
        .env_clear()
        .envs(std::env::vars_os().filter(|(k, _)| {
            matches!(
                k.to_str(),
                Some(
                    "HOME"
                        | "PATH"
                        | "XDG_RUNTIME_DIR"
                        | "DBUS_SESSION_BUS_ADDRESS"
                        | "LANG"
                        | "PULSE_SERVER"
                        | "PULSE_SINK"
                        | "PULSE_COOKIE"
                        | "XDG_SESSION_TYPE"
                        | "XDG_CURRENT_DESKTOP"
                )
            )
        }))
        .envs(
            [
                ("WAYLAND_DISPLAY", "ECHO_CAST_WAYLAND"),
                ("DISPLAY", "ECHO_CAST_X11"),
                ("XAUTHORITY", "XAUTHORITY"),
            ]
            .into_iter()
            .filter_map(|(key, name)| std::env::var_os(key).map(|value| (name, value))),
        )
        .env("WAYLAND_DISPLAY", "/dev/null")
        .stdin(Stdio::piped())
        .stdout(Stdio::piped())
        .spawn()?;
    let mut input = child.stdin.take().unwrap();
    let output = child.stdout.take().unwrap();
    let sender = events.clone();
    thread::spawn(move || {
        for line in BufReader::new(output).lines().map_while(Result::ok) {
            if let Ok(event) = serde_json::from_str(&line)
                && sender.send_blocking(event).is_err()
            {
                break;
            }
        }
        sender.close();
    });
    while let Ok(command) = commands.recv_blocking() {
        if writeln!(input, "{command}").is_err() {
            break;
        }
    }
    drop(input);
    child.wait()?;
    Ok(())
}

pub fn progress(record: &Value) -> String {
    let bytes = record["transferred_bytes"].as_u64().unwrap_or_default();
    let total = record["total_bytes"].as_u64().unwrap_or_default();
    let direction = if record["direction"] == "incoming" {
        "Réception"
    } else {
        "Envoi"
    };
    let state = match record["state"].as_str() {
        Some("done") => "terminé".into(),
        Some("failed")
            if record["error"]
                .as_str()
                .is_some_and(|e| e.starts_with("Phone did not connect")) =>
        {
            "le téléphone n’a pas récupéré le fichier dans les 60 s".into()
        }
        Some("failed") => "échec du transfert".into(),
        Some("cancelled") => "annulé".into(),
        Some("waiting") => "en attente".into(),
        _ if total > 0 => format!("{:.0} %", 100. * bytes as f64 / total as f64),
        _ => format!("{bytes} octets"),
    };
    format!("{direction} · {state}")
}

fn progress_bar(t: Theme, record: &Value) -> Option<impl IntoElement + use<>> {
    let id = record["id"].as_str()?;
    let fraction = match record["state"].as_str()? {
        "done" => 1.,
        "sending" | "receiving" => {
            let total = record["total_bytes"].as_u64().filter(|n| *n > 0)?;
            record["transferred_bytes"].as_u64()?.min(total) as f32 / total as f32
        }
        _ => return None,
    };
    let fill = div().h_full().rounded_full().bg(rgb(t.accent)).with_spring(
        format!("transfer-{id}"),
        SpringAnimation::new(SpringConfig::new(900., 60., 1.)).to(fraction),
        |el, value| el.w(relative(value.clamp(0., 1.))),
    );
    Some(
        div()
            .w_full()
            .h(px(4.))
            .rounded_full()
            .bg(rgb(t.line))
            .child(fill),
    )
}

fn action(t: Theme, label: &'static str, primary: bool) -> gpui::Stateful<gpui::Div> {
    div()
        .id(label)
        .flex()
        .items_center()
        .justify_center()
        .rounded_lg()
        .px_4()
        .py_2()
        .cursor_pointer()
        .text_sm()
        .font_weight(FontWeight::MEDIUM)
        .bg(rgb(if primary { t.accent } else { t.side }))
        .text_color(rgb(if primary { t.inverse } else { t.ink }))
        .hover(|s| s.opacity(0.82))
        .child(label)
}

impl OShare {
    pub fn close_window(&mut self, keep: bool) {
        self.clear_clipboard();
        if keep && self.phone().is_some() && self.request.is_none() && !self.connecting {
            self.background = true;
        } else {
            self.stop();
        }
    }

    pub fn resume_window(&mut self) -> bool {
        self.background = false;
        self.tx.as_ref().is_some_and(|tx| !tx.is_closed())
    }

    pub fn stop(&mut self) {
        if let Some(tx) = self.tx.take() {
            tx.close();
        }
        *self = Self::default();
    }
    pub fn start(&mut self, cx: &mut Context<Echo>) {
        self.stop();
        let (tx, rx) = async_channel::bounded(8);
        let (events, updates) = async_channel::bounded(32);
        self.tx = Some(tx.clone());
        thread::spawn(move || {
            if let Err(e) = serve(rx, &events) {
                let _ = events.send_blocking(json!({"error":format!("echo-oshare : {e}")}));
            }
        });
        cx.spawn(async move |this, cx| {
            loop {
                let update = updates.recv().await;
                if !matches!(
                    this.update(cx, |v, cx| {
                        let s = &mut v.oshare;
                        if !s.tx.as_ref().is_some_and(|active| active.same_channel(&tx)) {
                            return false;
                        }
                        match update {
                            Ok(event) if event.get("clipboard_result").is_some() => {
                                s.clipboard_result(&event);
                            }
                            Ok(event) if event["forgotten"] == true => {
                                s.stop();
                                v.notice = "Association supprimée. Connexion fermée.".into();
                            }
                            Ok(event) if event["pair_error"].is_string() => {
                                v.notice = event["pair_error"].as_str().unwrap().to_owned();
                            }
                            Ok(event) if event["received"].is_array() => {
                                if let Ok(files) = serde_json::from_value(event["received"].clone())
                                {
                                    super::received::notify(files, v.icon);
                                }
                            }
                            Ok(event) if event["mirror"].is_string() => {
                                s.mirror_phase = event["mirror"].as_str().unwrap().into();
                            }
                            Ok(event) if event["stage"].is_string() => {
                                s.stage = event["stage"].as_str().unwrap().into()
                            }
                            Ok(event) if event["outgoing"].is_boolean() => {
                                s.connecting = false;
                                if event["outgoing"] == false {
                                    s.error = "Connexion non établie. Vérifiez la demande sur le téléphone.".into();
                                }
                            }
                            Ok(event) if event["error"].is_string() => {
                                s.connecting = false;
                                s.error = event["error"].as_str().unwrap().into()
                            }
                            Ok(event) if event["request"].is_object() => {
                                if s.background {
                                    let r = &event["request"];
                                    s.send(json!({"accept":false,"ip":r["device_address"],"id":r["connection_id"]}));
                                } else if s.request.is_none() {
                                    s.request = Some(event["request"].clone());
                                }
                            }
                            Ok(event) if s.background && s.status["device"] != event["device"] => s.stop(),
                            Ok(event) => s.update_status(event),
                            Err(_) => {
                                tx.close();
                                s.tx = None;
                                s.connecting = false;
                                s.update_status(Value::Null);
                                s.request = None;
                                if s.error.is_empty() {
                                    s.error = "Service OShare arrêté.".into();
                                }
                            }
                        }
                        cx.notify();
                        s.tx.is_some()
                    }),
                    Ok(true)
                ) {
                    tx.close();
                    break;
                }
            }
        })
        .detach();
    }
    fn send(&mut self, command: Value) {
        self.error.clear();
        if !self
            .tx
            .as_ref()
            .is_some_and(|tx| tx.try_send(command).is_ok())
        {
            self.error = "Service occupé ou arrêté.".into();
        }
    }
    fn files(&mut self, device: &str, paths: &[PathBuf]) {
        if self.status["device"] != device || paths.iter().any(|p| p.to_str().is_none()) {
            self.error = "Destinataire modifié ou chemin non UTF-8.".into();
            return;
        }
        self.send(json!({"device":device,"paths":paths}));
    }
    pub fn diagnostic(&self) -> String {
        let detail = self.status["transfer"]["error"]
            .as_str()
            .unwrap_or(&self.error);
        [self.stage.as_str(), detail]
            .into_iter()
            .filter(|s| !s.is_empty())
            .collect::<Vec<_>>()
            .join(" · ")
    }

    fn update_status(&mut self, status: Value) {
        if self.status["device"] != status["device"] || self.status["session"] != status["session"]
        {
            self.clear_clipboard();
        }
        self.status = status;
    }

    pub fn nearby(&self) -> Option<&Value> {
        (self.status["count"] == 0 && self.request.is_none() && self.status["nearby"].is_object())
            .then_some(&self.status["nearby"])
    }
    pub fn connect_nearby(&mut self, target: &Value) {
        if !self.connecting && self.nearby() == Some(target) {
            self.send(json!({"connect":target}));
            self.connecting = self.error.is_empty();
        }
    }
    pub fn connection_error(&self) -> Option<&str> {
        (self.phone().is_none() && !self.error.is_empty()).then_some(self.error.as_str())
    }
    pub fn running(&self) -> bool {
        self.tx.is_some()
    }
    pub fn pending_name(&self) -> Option<&str> {
        self.request.as_ref().map(|request| {
            request["device_name"]
                .as_str()
                .map(str::trim)
                .filter(|name| !name.is_empty())
                .unwrap_or("Un téléphone")
        })
    }
    pub fn saved(&self) -> Option<&str> {
        self.status["pairing"]["saved"].as_str()
    }
    pub fn recognized(&self) -> bool {
        self.status["pairing"]["matched"] == true
    }
    pub fn pairable_session(&self) -> Option<u64> {
        if self.saved().is_some() || self.phone().is_none() {
            return None;
        }
        self.status["pairing"]["session"].as_u64()
    }
    pub fn remember(&mut self, session: u64) {
        if self.pairable_session() == Some(session) {
            self.send(json!({"remember":{"session":session, "id":self.status["device"]}}));
        }
    }
    pub fn forget(&mut self) {
        if self.saved().is_some() {
            self.send(json!({"forget":true}));
        }
    }
    pub fn phone(&self) -> Option<&str> {
        if self.recognized() {
            return self.saved();
        }
        self.status["device"].as_str().map(|_| {
            self.status["name"]
                .as_str()
                .filter(|s| !s.is_empty())
                .unwrap_or("Mon OPPO")
        })
    }
    pub fn recent(&self) -> impl Iterator<Item = &Value> {
        self.status["recent"].as_array().into_iter().flatten()
    }
    pub fn alerts(&self) -> bool {
        self.status["alerts"].as_bool().unwrap_or(true)
    }
    pub fn toggle_alerts(&mut self) {
        self.send(json!({"alerts":!self.alerts()}));
    }
    pub fn approval(&self, t: Theme, cx: &mut Context<Echo>) -> impl IntoElement + use<> {
        let mut body = div()
            .w_full()
            .p_4()
            .rounded_xl()
            .bg(rgb(t.side))
            .flex()
            .flex_col()
            .gap_3();
        let small = |text: &str| {
            div()
                .text_sm()
                .text_color(rgb(t.dim))
                .child(text.to_owned())
        };
        let row = || div().flex().flex_wrap().gap_2().items_center();
        let action = |label, primary| action(t, label, primary);
        if let Some(r) = &self.request {
            let ip = r["device_address"].as_str().unwrap_or_default();
            let name = self.pending_name().unwrap_or("Un téléphone");
            body = body
                .text_left()
                .child(
                    div()
                        .font_weight(FontWeight::SEMIBOLD)
                        .child(format!("{name} souhaite se connecter à ce PC")),
                )
                .child(small(&format!(
                    "Wi-Fi · {ip} · Réception automatique des fichiers une fois connecté."
                )));
            let mut buttons = row();
            for (label, accept) in [("Autoriser", true), ("Refuser", false)] {
                let request = r.clone();
                buttons=buttons.child(action(label,accept).on_click(cx.listener(move |v,_,_,cx| {
                    if v.oshare.request.as_ref()==Some(&request) {
                        v.oshare.request=None;
                        v.oshare.send(json!({"accept":accept,"ip":request["device_address"],"id":request["connection_id"]}));
                        cx.notify();
                    }
                })));
            }
            body = body.child(buttons);
        }
        super::appear(body, "approval-entry", 180)
    }

    pub fn mirror(&self, t: Theme, cx: &mut Context<Echo>) -> impl IntoElement + use<> {
        let device = self.status["device"].clone();
        let session = self.status["session"].clone();
        let (text, label, start) = match self.mirror_phase.as_str() {
            "starting" => (
                "Connexion en cours… Déverrouillez le téléphone et confirmez si nécessaire.",
                "Annuler",
                false,
            ),
            "playing" => (
                "Cliquez ou glissez sur l’écran du téléphone. Le clavier agit dans la fenêtre du miroir. Clic droit : retour.",
                "Arrêter le miroir",
                false,
            ),
            "failed" => (
                "Miroir interrompu. Déverrouillez le téléphone puis réessayez.",
                "Réessayer",
                true,
            ),
            "expired" => (
                "La connexion a changé. Vérifiez le téléphone connecté.",
                "Réessayer",
                true,
            ),
            _ => (
                "Affichez votre téléphone dans une fenêtre séparée sans interrompre les transferts.",
                "Démarrer le miroir",
                true,
            ),
        };
        let mut panel = div()
            .flex()
            .flex_col()
            .items_center()
            .gap_3()
            .max_w(px(480.))
            .child(self.phone().unwrap_or("OPPO").to_owned())
            .child(div().text_sm().text_color(rgb(t.dim)).child(text));
        if !start || session.is_u64() {
            panel = panel.child(action(t, label, start).on_click(cx.listener(
                move |v, _, _, cx| {
                    let s = &mut v.oshare;
                    if s.status["device"] == device && s.status["session"] == session {
                        s.send(json!({"mirror":start,"device":device,"session":session}));
                    }
                    cx.notify();
                },
            )));
        } else {
            panel = panel.child("En attente de l’authentification…");
        }
        if !self.error.is_empty() {
            panel = panel.child(self.error.clone());
        }
        panel
    }

    pub fn render(&self, t: Theme, cx: &mut Context<Echo>) -> impl IntoElement + use<> {
        let device = self.status["device"].as_str();
        let small = |text: &str| {
            div()
                .text_sm()
                .text_color(rgb(t.dim))
                .child(text.to_owned())
        };
        let row = || div().flex().flex_wrap().gap_2().items_center();
        let action = |label, primary| action(t, label, primary);

        let mut body = div().w_full().flex().flex_col().gap_4().text_left().child(
            div()
                .text_2xl()
                .font_weight(FontWeight::SEMIBOLD)
                .child("Fichiers"),
        );
        if self.request.is_some() {
            body = body.child(self.approval(t, cx));
        } else if let Some(device) = device {
            body = body.child(small(&format!(
                "Connecté à {}",
                self.phone().unwrap_or("OPPO")
            )));
            let target = device.to_owned();
            let drop_target = target.clone();
            body = body.child(
                div()
                    .flex()
                    .flex_col()
                    .items_center()
                    .gap_2()
                    .p_5()
                    .rounded_xl()
                    .border_1()
                    .border_color(rgb(t.line))
                    .on_drop(cx.listener(move |v, paths: &ExternalPaths, _, cx| {
                        v.oshare.files(&drop_target, paths.paths());
                        cx.notify();
                    }))
                    .child(action("↑   Envoyer un fichier", true).on_click(cx.listener(
                        move |v, _, _, cx| {
                            let target = target.clone();
                            let channel = v.oshare.tx.clone();
                            let work = cx.background_spawn(async { super::usb::choose(None) });
                            cx.spawn(async move |this, cx| {
                                let result = work.await;
                                let _ = this.update(cx, |v, cx| {
                                    if channel.is_none_or(|tx| tx.is_closed()) {
                                        return;
                                    }
                                    match result {
                                        Ok(Some(path)) => v.oshare.files(&target, &[path]),
                                        Ok(None) => (),
                                        Err(e) => v.oshare.error = e.to_string(),
                                    }
                                    cx.notify();
                                });
                            })
                            .detach();
                        },
                    )))
                    .child(small("ou déposez vos fichiers ici"))
                    .map(|card| super::appear(card, "drop-entry", 180)),
            );
        } else if self.tx.is_none() {
            body = body.child(
                action("Réessayer", true).on_click(cx.listener(|v, _, _, cx| {
                    v.oshare.start(cx);
                    cx.notify();
                })),
            );
        } else if self.status["count"].as_u64().unwrap_or(0) > 1 {
            body = body.child("Gardez un seul téléphone connecté pour envoyer.");
        } else {
            for (n, text) in [
                ("1", "Sur votre téléphone, ouvrez O+ Connect."),
                ("2", "Choisissez ce PC, puis confirmez ici."),
            ] {
                body = body.child(
                    row()
                        .child(
                            div()
                                .size(px(28.))
                                .flex()
                                .items_center()
                                .justify_center()
                                .rounded_full()
                                .bg(rgb(t.side))
                                .text_color(rgb(t.accent))
                                .text_sm()
                                .font_weight(FontWeight::SEMIBOLD)
                                .child(n),
                        )
                        .child(text),
                );
            }
        }
        let transfer = &self.status["transfer"];
        if transfer.is_object() {
            body = body.child(
                div()
                    .text_sm()
                    .font_weight(FontWeight::MEDIUM)
                    .flex()
                    .flex_col()
                    .gap_2()
                    .child(progress(transfer))
                    .children(progress_bar(t, transfer)),
            );
        }
        if self.tx.is_some() && !self.error.is_empty() {
            body = body.child(small(&self.error));
        }
        body.child(
            row()
                .justify_between()
                .border_t_1()
                .border_color(rgb(t.line))
                .pt_3()
                .child(small("Fichiers reçus"))
                .child(
                    action("↗   Ouvrir le dossier", false)
                        .on_click(|_, _, _| super::received::open(vec![])),
                ),
        )
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn reopening_reuses_the_authorized_channel_until_explicit_stop() {
        let (tx, rx) = async_channel::bounded(2);
        let mut service = super::OShare {
            tx: Some(tx),
            status: json!({"device":"A", "name":"Roman"}),
            ..Default::default()
        };
        service.close_window(true);
        assert!(service.background);
        assert!(service.resume_window());
        assert!(!service.background);
        assert_eq!(service.phone(), Some("Roman"));
        service.toggle_alerts();
        assert_eq!(rx.try_recv().unwrap(), json!({"alerts":false}));
        service.stop();
        assert!(rx.is_closed());
        assert!(!service.resume_window());
    }

    #[test]
    fn closing_does_not_keep_searches_pending_requests_or_disabled_sessions() {
        for (keep, status, request) in [
            (true, json!({"count":0}), None),
            (
                true,
                json!({"device":"A"}),
                Some(json!({"connection_id":"B"})),
            ),
            (false, json!({"device":"A"}), None),
        ] {
            let (tx, rx) = async_channel::bounded(1);
            let mut service = super::OShare {
                tx: Some(tx),
                status,
                request,
                ..Default::default()
            };
            service.close_window(keep);
            assert!(rx.is_closed());
            assert!(!service.resume_window());
        }
    }

    #[test]
    fn discovery_never_authorizes_a_phone() {
        let (tx, rx) = async_channel::bounded(2);
        let target = json!({"id":"a","name":"OPPO","ip":"192.168.1.2","port":10152});
        let mut service = super::OShare {
            tx: Some(tx),
            status: json!({"count":0, "nearby":target}),
            ..Default::default()
        };
        assert!(!service.connecting);
        assert_eq!(service.nearby(), Some(&target));
        assert!(service.phone().is_none());
        assert!(rx.is_empty());
        service.connect_nearby(&target);
        service.connect_nearby(&target);
        assert_eq!(rx.try_recv().unwrap(), json!({"connect":target}));
        assert!(rx.is_empty());
        assert!(service.connecting);
    }

    #[test]
    fn remember_is_bound_to_the_displayed_session() {
        let (tx, rx) = async_channel::bounded(2);
        let mut service = super::OShare {
            tx: Some(tx),
            status: json!({"device":"A","pairing":{"session":42}}),
            ..Default::default()
        };
        service.remember(41);
        assert!(rx.is_empty());
        service.remember(42);
        assert_eq!(
            rx.try_recv().unwrap(),
            json!({"remember":{"id":"A","session":42}})
        );
        service.status["pairing"]["saved"] = json!("OPPO");
        service.remember(42);
        assert!(rx.is_empty());
        assert!(!service.recognized());
        service.forget();
        assert_eq!(rx.try_recv().unwrap(), json!({"forget":true}));
    }

    #[test]
    fn pending_phone_is_not_a_connected_device() {
        let mut service = super::OShare::default();
        assert_eq!(service.pending_name(), None);
        service.request = Some(json!({"device_name":" OPPO Test "}));
        assert_eq!(service.pending_name(), Some("OPPO Test"));
        assert_eq!(service.phone(), None);
        service.request = Some(json!({"device_name":" "}));
        assert_eq!(service.pending_name(), Some("Un téléphone"));
    }

    #[test]
    fn progress_requires_completion_event() {
        let mut r = json!({"state":"sending","transferred_bytes":8,"total_bytes":8});
        assert_eq!(progress(&r), "Envoi · 100 %");
        r["state"] = json!("done");
        assert_eq!(progress(&r), "Envoi · terminé");
    }
}
