use super::{Action, Echo, Page, Theme, button};
use echo_core::usb::{self, Entry, Phone};
use gpui::{Context, div, prelude::*, rgb};
use std::{
    io,
    path::PathBuf,
    process::{Child, Command},
};

#[derive(Clone, Copy, PartialEq)]
pub enum Operation {
    Detect,
    List,
    Send,
    Receive(usize),
    Mirror,
    Alerts,
}
#[derive(Default)]
pub struct Usb {
    pub phone: Option<Phone>,
    files: Vec<Entry>,
    message: String,
    busy: bool,
    mirror: Option<Mirror>,
    watch: Option<gpui::Task<()>>,
    alerts: Option<gpui::Task<()>>,
    cancelled: bool,
}
struct Mirror(Child);
impl Drop for Mirror {
    fn drop(&mut self) {
        let _ = self.0.kill();
        let _ = self.0.wait();
    }
}
pub(super) fn choose(name: Option<&str>) -> io::Result<Option<PathBuf>> {
    let mut command = Command::new("zenity");
    command.arg("--file-selection");
    if let Some(name) = name {
        command.args([
            "--save",
            "--title=Enregistrer sur ce PC",
            &format!("--filename={name}"),
        ]);
    } else {
        command.arg("--title=Envoyer au téléphone");
    }
    let result = command
        .output()
        .map_err(|e| io::Error::other(format!("Zenity indisponible : {e}")))?;
    if result.status.code() == Some(1) {
        return Ok(None);
    }
    if !result.status.success() {
        return Err(io::Error::other("Sélection du fichier impossible."));
    }
    let path = String::from_utf8(result.stdout).map_err(io::Error::other)?;
    Ok(Some(path.strip_suffix('\n').unwrap_or(&path).into()))
}
enum Response {
    Connected(Phone),
    Files(Vec<Entry>),
    Message(&'static str),
    Mirror(Mirror),
}
fn run(op: Operation, phone: Option<Phone>, name: Option<String>) -> io::Result<Response> {
    if op == Operation::Detect {
        return usb::detect().map(Response::Connected);
    }
    let phone = phone.ok_or_else(|| io::Error::other("Revérifiez la connexion USB."))?;
    match op {
        Operation::Detect | Operation::Alerts => unreachable!(),
        Operation::List => phone.files().map(Response::Files),
        Operation::Send => {
            let Some(path) = choose(None)? else {
                return Ok(Response::Message("Envoi annulé."));
            };
            phone.send(&path)?;
            Ok(Response::Message(
                "Fichier envoyé et vérifié. Actualisez la liste.",
            ))
        }
        Operation::Receive(_) => {
            let name = name.ok_or_else(|| io::Error::other("Actualisez la liste."))?;
            let Some(path) = choose(Some(&name))? else {
                return Ok(Response::Message("Réception annulée."));
            };
            phone.receive(&name, &path)?;
            Ok(Response::Message("Fichier enregistré et vérifié."))
        }
        Operation::Mirror => phone.mirror().map(|p| Response::Mirror(Mirror(p))),
    }
}
impl Echo {
    pub fn usb_action(&mut self, op: Operation, cx: &mut Context<Self>) {
        if self.usb.busy {
            return;
        }
        if op == Operation::Alerts {
            if self.usb.alerts.take().is_some() {
                self.usb.message = "Alertes désactivées.".into();
                return;
            }
            let Some(phone) = self.usb.phone.clone() else {
                return;
            };
            self.usb.message =
                "Alertes actives pour cette session USB. Le texte des messages reste masqué."
                    .into();
            self.usb.alerts = Some(cx.spawn(async move |this, cx| {
                let mut alerts = usb::Alerts::default();
                loop {
                    let target = phone.clone();
                    let (next, result) = cx
                        .background_spawn(async move {
                            let result = alerts.poll(&target);
                            (alerts, result)
                        })
                        .await;
                    alerts = next;
                    match result {
                        Ok(apps) => cx.update(|cx| {
                            for app in apps {
                                cx.show_system_notification(gpui::SystemNotification {
                                    tag: format!("echo-{app}").into(),
                                    title: app.into(),
                                    body: "Nouvelle notification sur le téléphone".into(),
                                    actions: vec![],
                                });
                            }
                        }),
                        Err(e) => {
                            let _ = this.update(cx, |v, cx| {
                                v.usb.message = format!("Alertes interrompues : {e}");
                                v.usb.alerts = None;
                                cx.notify();
                            });
                            break;
                        }
                    }
                    cx.background_executor()
                        .timer(std::time::Duration::from_secs(3))
                        .await;
                }
            }));
            return;
        }
        if op == Operation::Mirror && self.usb.mirror.take().is_some() {
            self.usb.message = "Miroir arrêté.".into();
            return;
        }
        if op == Operation::Detect {
            self.usb = Usb::default();
        }
        let phone = self.usb.phone.clone();
        let name = if let Operation::Receive(i) = op {
            self.usb.files.get(i).map(|f| f.name.clone())
        } else {
            None
        };
        self.usb.cancelled = false;
        self.usb.busy = true;
        self.usb.message = "Opération USB en cours…".into();
        let task = cx.background_spawn(async move { run(op, phone, name) });
        cx.spawn(async move |this, cx| {
            let result = task.await;
            let _ = this.update(cx, |v, cx| {
                let visible = v.page() == Page::Usb;
                let u = &mut v.usb;
                u.busy = false;
                if op == Operation::Mirror && (!visible || u.cancelled) {
                    u.message.clear();
                    return;
                }
                u.message = match result {
                    Ok(Response::Connected(p)) => {
                        u.phone = Some(p);
                        "Connexion USB autorisée.".into()
                    }
                    Ok(Response::Files(files)) => {
                        u.files = files;
                        format!(
                            "{} fichier(s) · Sélectionnez un fichier à enregistrer sur le PC.",
                            u.files.len()
                        )
                    }
                    Ok(Response::Message(s)) => s.into(),
                    Ok(Response::Mirror(m)) => {
                        u.mirror = Some(m);
                        u.watch = Some(cx.spawn(async move |this, cx| {
                            loop {
                                cx.background_executor()
                                    .timer(std::time::Duration::from_secs(1))
                                    .await;
                                if this
                                    .update(cx, |v, cx| {
                                        let Some(m) = v.usb.mirror.as_mut() else {
                                            return false;
                                        };
                                        match m.0.try_wait() {
                                            Ok(None) => return true,
                                            Ok(Some(status)) if status.success() => {
                                                v.usb.message = "Miroir fermé.".into()
                                            }
                                            _ => v.usb.message =
                                                "Miroir interrompu. Vérifiez le câble et scrcpy."
                                                    .into(),
                                        }
                                        v.usb.mirror = None;
                                        cx.notify();
                                        false
                                    })
                                    .ok()
                                    != Some(true)
                                {
                                    break;
                                }
                            }
                        }));
                        "Contrôlez le téléphone dans la fenêtre scrcpy.".into()
                    }
                    Err(e) => {
                        if op == Operation::List {
                            u.files.clear();
                        }
                        e.to_string()
                    }
                };
                cx.notify();
            });
        })
        .detach();
    }
}
impl Usb {
    pub fn stop_session(&mut self) {
        self.alerts = None;
        self.watch = None;
        self.cancelled = true;
        self.mirror = None;
    }
    pub fn render(&self, page: Page, t: Theme, cx: &mut Context<Echo>) -> impl IntoElement + use<> {
        let mut body = div().flex().flex_col().items_center().gap_3().w_full();
        if let Some(p) = &self.phone {
            body = body.child(p.model.clone());
        }
        body = body.child(
            div()
                .text_sm()
                .text_color(rgb(t.dim))
                .child(self.message.clone()),
        );
        if self.busy {
            return body;
        }
        if page == Page::Usb {
            if self.phone.is_some() {
                body = body
                    .child(button("Fichiers", Action::Go(Page::Files), true, t, cx))
                    .child(button(
                        if self.alerts.is_some() {
                            "Désactiver les alertes"
                        } else {
                            "Afficher les alertes Android sans leur contenu"
                        },
                        Action::Usb(Operation::Alerts),
                        false,
                        t,
                        cx,
                    ))
                    .child(button(
                        if self.mirror.is_some() {
                            "Arrêter le miroir"
                        } else {
                            "Démarrer le miroir"
                        },
                        Action::Usb(Operation::Mirror),
                        false,
                        t,
                        cx,
                    ));
            }
            body.child(button(
                "Revérifier",
                Action::Usb(Operation::Detect),
                self.phone.is_none(),
                t,
                cx,
            ))
        } else {
            body = body
                .child(button(
                    "Envoyer depuis le PC…",
                    Action::Usb(Operation::Send),
                    true,
                    t,
                    cx,
                ))
                .child(button(
                    "Actualiser",
                    Action::Usb(Operation::List),
                    false,
                    t,
                    cx,
                ));
            for (i, file) in self.files.iter().enumerate() {
                body = body.child(
                    div()
                        .id(("file", i))
                        .w_full()
                        .flex()
                        .justify_between()
                        .gap_2()
                        .cursor_pointer()
                        .rounded_md()
                        .p_2()
                        .hover(move |s| s.bg(rgb(t.side)))
                        .on_click(cx.listener(move |v, _, _, cx| {
                            v.act(Action::Usb(Operation::Receive(i)), cx)
                        }))
                        .child(div().truncate().child(file.name.clone()))
                        .child(format!("{} o", file.size)),
                );
            }
            body
        }
    }
}
