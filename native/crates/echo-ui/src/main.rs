mod dashboard;
mod instance;
mod mirror;
mod oshare;
mod received;
mod settings;
mod theme;
mod tray;
mod usb;
use gpui::{
    Animation, AnimationExt, App, Bounds, Context, Entity, QuitMode, Window, WindowBounds,
    WindowOptions, div, prelude::*, px, rgb, size,
};
use settings::Settings;
use std::time::Duration;
use theme::{ICONS, THEMES, Theme};
use tray::{Event, Tray};

#[derive(Clone, Copy, PartialEq, Debug)]
enum Page {
    Welcome,
    Clipboard,
    Notifications,
    Usb,
    Files,
    Wifi,
    OShare,
    Settings,
    Diagnostics,
}
#[derive(Clone, Copy)]
enum Action {
    Go(Page),
    Usb(usb::Operation),
    PreviewClipboard,
    ConfirmClipboard,
    CancelClipboard,
    Connect,
    Received,
    Disconnect,
    Alerts,
    ToggleBackground,
    Remember(u64),
    Forget,
    Theme(&'static str),
    Icon(&'static str),
    Refresh,
    Notify,
    Quit,
}
struct Echo {
    current: Page,
    hovered_tile: Option<Page>,
    art: dashboard::Art,
    usb: usb::Usb,
    oshare: oshare::OShare,
    prefs: Settings,
    icon: usize,

    tray: Option<ksni::blocking::Handle<Tray>>,
    rows: Vec<(echo_core::Service, std::io::Result<bool>)>,
    refreshing: bool,
    saving: bool,
    notice: String,
}
impl Echo {
    fn new(prefs: Settings) -> Self {
        Self {
            current: Page::Welcome,
            hovered_tile: None,
            art: dashboard::Art::new(THEMES[0]),
            usb: usb::Usb::default(),
            oshare: oshare::OShare::default(),
            icon: THEMES[0].icon_index(&prefs.icon),
            prefs,

            tray: None,
            rows: vec![],
            refreshing: false,
            saving: false,
            notice: String::new(),
        }
    }
    fn sync_tray(&self, cx: &mut Context<Self>) {
        if let Some(tray) = self.tray.clone() {
            let index = self.icon;
            cx.background_spawn(async move {
                tray.update(|t| t.icon = index);
            })
            .detach();
        }
    }
    fn page(&self) -> Page {
        self.current
    }
    fn refresh(&mut self, cx: &mut Context<Self>) {
        if self.refreshing {
            return;
        }
        self.refreshing = true;
        let scan = cx.background_spawn(async {
            echo_core::services()
                .into_iter()
                .map(|s| {
                    let status = s.socket_present();
                    (s, status)
                })
                .collect()
        });
        cx.spawn(async move |this, cx| {
            let rows = scan.await;
            let _ = this.update(cx, |v, cx| {
                v.rows = rows;
                v.refreshing = false;
                cx.notify();
            });
        })
        .detach();
    }
    fn save(&mut self, prefs: Settings, cx: &mut Context<Self>) {
        if self.saving {
            return;
        }
        self.saving = true;
        let save = cx.background_spawn(async move {
            prefs.save(&settings::path()?)?;
            Ok::<_, std::io::Error>(prefs)
        });
        cx.spawn(async move |this, cx| {
            let result = save.await;
            let _ = this.update(cx, |v, cx| {
                v.saving = false;
                match result {
                    Ok(prefs) => {
                        v.prefs = prefs;
                        v.notice.clear();
                    }
                    Err(e) => v.notice = format!("Enregistrement impossible : {e}"),
                };
                cx.notify();
            });
        })
        .detach();
    }
    fn act(&mut self, a: Action, cx: &mut Context<Self>) {
        match a {
            Action::Go(p) => {
                if self.current == p {
                    return;
                }
                if matches!(self.current, Page::Usb | Page::Files)
                    && !matches!(p, Page::Usb | Page::Files)
                {
                    self.usb.stop_session();
                }
                if self.current == Page::Clipboard {
                    self.oshare.clear_clipboard();
                }
                self.hovered_tile = None;
                self.current = p;
                match p {
                    Page::OShare | Page::Wifi if !self.oshare.running() => self.oshare.start(cx),
                    Page::Diagnostics => self.refresh(cx),
                    Page::Usb => self.usb_action(usb::Operation::Detect, cx),
                    Page::Files => self.usb_action(usb::Operation::List, cx),
                    _ => {}
                }
            }
            Action::Connect => self.oshare.start(cx),
            Action::Received => received::open(vec![]),
            Action::Disconnect => self.oshare.stop(),
            Action::Alerts => self.oshare.toggle_alerts(),
            Action::ToggleBackground => self.save(
                Settings {
                    disconnect_on_close: !self.prefs.disconnect_on_close,
                    ..self.prefs.clone()
                },
                cx,
            ),
            Action::Remember(token) => self.oshare.remember(token),
            Action::Forget => self.oshare.forget(),
            Action::Usb(op) => self.usb_action(op, cx),
            Action::PreviewClipboard => {
                if self.current == Page::Clipboard && self.oshare.can_preview() {
                    self.oshare
                        .preview(cx.read_from_clipboard().and_then(|item| item.text()));
                }
            }
            Action::ConfirmClipboard => self.oshare.confirm_clipboard(),
            Action::CancelClipboard => self.oshare.clear_clipboard(),
            Action::Theme(name) => self.save(
                Settings {
                    theme: name.into(),
                    ..self.prefs.clone()
                },
                cx,
            ),
            Action::Icon(name) => self.save(
                Settings {
                    icon: name.into(),
                    ..self.prefs.clone()
                },
                cx,
            ),
            Action::Refresh => self.refresh(cx),
            Action::Notify => cx.show_system_notification(gpui::SystemNotification {
                tag: "echo-test".into(),
                title: "Écho".into(),
                body: "Les notifications locales fonctionnent sur ce PC.".into(),
                actions: vec![],
            }),
            Action::Quit => cx.quit(),
        }
        cx.notify();
    }
}
fn appear(
    element: impl IntoElement + Styled + 'static,
    id: impl Into<gpui::ElementId>,
    millis: u64,
) -> impl IntoElement {
    entrance(element, id, millis, 0, 0., 14.)
}

fn entrance(
    element: impl IntoElement + Styled + 'static,
    id: impl Into<gpui::ElementId>,
    duration: u64,
    delay: u64,
    x: f32,
    y: f32,
) -> impl IntoElement {
    let total = duration + delay;
    element.with_animation(
        id,
        Animation::new(Duration::from_millis(total)),
        move |el, phase| {
            let progress = ((phase * total as f32 - delay as f32) / duration as f32).clamp(0., 1.);
            let remaining = (1. - progress).powi(3);
            el.left(px(x * remaining))
                .top(px(y * remaining))
                .opacity(1. - (1. - progress).powi(2))
        },
    )
}

fn button(
    label: &'static str,
    a: Action,
    primary: bool,
    t: Theme,
    cx: &mut Context<Echo>,
) -> impl IntoElement + use<> {
    div()
        .id((label, usize::from(matches!(a, Action::Icon(_)))))
        .rounded_lg()
        .px_4()
        .py_2()
        .cursor_pointer()
        .text_sm()
        .bg(rgb(if primary { t.accent } else { t.side }))
        .text_color(rgb(if primary { t.inverse } else { t.ink }))
        .hover(move |s| s.shadow_sm().opacity(0.82))
        .on_click(cx.listener(move |v, _, _, cx| v.act(a, cx)))
        .child(label)
}
impl Render for Echo {
    fn render(&mut self, w: &mut Window, cx: &mut Context<Self>) -> impl IntoElement {
        let t = Theme::resolve(&self.prefs.theme, w.appearance());
        let index = t.icon_index(&self.prefs.icon);
        if self.icon != index {
            self.icon = index;
            self.sync_tray(cx);
        }
        let page = self.page();
        let mut body = div()
            .flex()
            .flex_col()
            .items_center()
            .p_6()
            .gap_4()
            .text_center();
        let title = |s: &'static str| {
            div()
                .text_2xl()
                .font_weight(gpui::FontWeight::SEMIBOLD)
                .child(s)
        };
        let note = |s: &'static str| div().text_color(rgb(t.dim)).max_w(px(520.)).child(s);
        let link = |label, p, cx: &mut Context<Self>| button(label, Action::Go(p), false, t, cx);
        let compact = w.viewport_size().width < px(710.);
        let narrow = w.viewport_size().width < px(530.);
        self.art.resolve(t, w.scale_factor());
        if self.oshare.pending_name().is_some() && page != Page::OShare {
            body = body.child(self.oshare.approval(t, cx));
        }
        match page {
            Page::Welcome => body = body.child(self.dashboard(t, narrow, cx)),
            Page::Notifications => body = body.child(self.notifications(t, cx)),
            Page::Usb => {
                body = body
                    .child(title("Connexion USB"))
                    .child(self.usb.render(page, t, cx));
                if self.usb.phone.is_none() {
                    body=body.child(note("Déverrouillez votre téléphone et branchez un câble de données."))
                    .child(note("Dans À propos de l’appareil, touchez sept fois le numéro de version. Activez ensuite le débogage USB dans les options pour les développeurs."))
                    .child(note("Le débogage donne un accès étendu au téléphone. Autorisez uniquement un PC de confiance."));
                }
            }
            Page::Files => {
                body = body
                    .child(title("Fichiers · Download/OConnect"))
                    .child(self.usb.render(page, t, cx));
            }
            Page::Wifi => {
                body = body.child(title("Écran miroir"));
                if self.oshare.pending_name().is_some() {
                    body = body.child(self.oshare.approval(t, cx));
                } else if self.oshare.phone().is_some() {
                    body = body.child(self.oshare.mirror(t, cx));
                } else {
                    body = body.child(note("Connectez votre téléphone en Wi-Fi depuis l’accueil pour afficher son écran."))
                        .child(link("Aller à l’accueil", Page::Welcome, cx));
                }
                body = body.child(link("Utiliser plutôt le câble USB", Page::Usb, cx));
            }
            Page::Clipboard => {
                body = body.child(title("Presse-papiers"));
                body = body.child(self.oshare.clipboard_view(t, cx));
            }
            Page::OShare => body = body.child(self.oshare.render(t, cx)),
            Page::Settings => body = body.child(self.preferences(t, cx)),
            Page::Diagnostics => {
                body = body.child(title("Services locaux")).child(
                    div()
                        .text_sm()
                        .text_color(rgb(t.dim))
                        .child(self.oshare.diagnostic()),
                );
                for (s, status) in &self.rows {
                    let label = match status {
                        Ok(true) => "Socket présent",
                        Ok(false) => "Socket absent",
                        Err(_) => "Accès impossible",
                    };
                    body = body.child(
                        div()
                            .flex()
                            .w_full()
                            .justify_between()
                            .border_b_1()
                            .border_color(rgb(t.line))
                            .pb_3()
                            .child(
                                div().text_left().child(s.name).child(
                                    div()
                                        .text_sm()
                                        .text_color(rgb(t.dim))
                                        .child(s.socket.display().to_string()),
                                ),
                            )
                            .child(label),
                    );
                }
                body = body
                    .child(note(
                        "La présence d’un socket ne garantit pas que le service répond.",
                    ))
                    .child(button(
                        if self.refreshing {
                            "Vérification…"
                        } else {
                            "Actualiser"
                        },
                        Action::Refresh,
                        true,
                        t,
                        cx,
                    ));
            }
        }
        div()
            .size_full()
            .flex()
            .bg(rgb(t.paper))
            .text_color(rgb(t.ink))
            .child(self.sidebar(t, compact, cx))
            .child(
                div()
                    .min_w_0()
                    .flex_1()
                    .flex()
                    .flex_col()
                    .child(
                        div()
                            .id(("page", page as usize))
                            .flex_1()
                            .overflow_y_scroll()
                            .child(entrance(
                                body,
                                ("page-entry", page as usize),
                                420,
                                0,
                                if page == Page::Welcome { -44. } else { 52. },
                                0.,
                            )),
                    )
                    .when(!self.notice.is_empty(), |d| {
                        d.child(div().p_2().child(self.notice.clone()))
                    }),
            )
    }
}
fn show(view: Entity<Echo>, cx: &mut App) {
    if let Some(window) = cx.windows().first() {
        let _ = window.update(cx, |_, window, _| window.activate_window());
        return;
    }
    let bounds = Bounds::centered(None, size(px(890.), px(640.)), cx);
    let open = cx.open_window(
        WindowOptions {
            window_bounds: Some(WindowBounds::Windowed(bounds)),
            window_min_size: Some(size(px(420.), px(360.))),
            ..Default::default()
        },
        move |window, cx| {
            window.set_window_title("Écho");
            view.update(cx, |v, cx| {
                if !v.oshare.resume_window() {
                    v.oshare.start(cx);
                }
            });
            view
        },
    );
    cx.spawn(async move |cx| {
        if let Err(err) = open.await {
            eprintln!("Ouverture impossible : {err}");
            cx.update(|cx| cx.quit());
        }
    })
    .detach();
    cx.activate(true);
}
fn main() -> std::io::Result<()> {
    if std::env::args_os().nth(1).as_deref() == Some(std::ffi::OsStr::new("--mirror-window")) {
        mirror::run();
        return Ok(());
    }
    let (tx, rx) = async_channel::unbounded();
    if !instance::start(tx.clone())? {
        return Ok(());
    }
    gpui_platform::application().run(move |cx: &mut App| {
        let view = cx.new(|_| Echo::new(Settings::default()));
        let closing = view.clone();
        cx.on_window_closed(move |cx, _| {
            closing.update(cx, |v, _| {
                v.usb.stop_session();
                let keep = !v.prefs.disconnect_on_close
                    && v.tray.as_ref().is_some_and(|tray| !tray.is_stopped());
                v.oshare.close_window(keep);
                v.hovered_tile = None;
                v.current = Page::Welcome;
            });
        })
        .detach();
        let quitting = view.clone();
        cx.on_app_quit(move |cx| {
            quitting.update(cx, |v, _| {
                v.usb.stop_session();
                v.oshare.stop();
            });
            async {}
        })
        .detach();
        show(view.clone(), cx);
        let load = cx.background_spawn(async { Settings::load(&settings::path()?) });
        cx.spawn(async move |cx| {
            let prefs = load.await;
            let index = view.update(cx, |v, cx| {
                match prefs {
                    Ok(p) if !v.saving && v.prefs == Settings::default() => {
                        v.prefs = p;
                    }
                    Err(e) => v.notice = format!("Préférences illisibles : {e}"),
                    _ => {}
                }
                cx.notify();
                Theme::resolve(&v.prefs.theme, cx.window_appearance()).icon_index(&v.prefs.icon)
            });
            Tray::start(tx, index);
            while let Ok(event) = rx.recv().await {
                cx.update(|cx| match event {
                    Event::Show => show(view.clone(), cx),
                    Event::Quit => cx.quit(),
                    Event::Disconnect => view.update(cx, |v, cx| {
                        v.oshare.stop();
                        cx.notify();
                    }),
                    Event::Ready(handle) if handle.is_stopped() => (),
                    Event::Ready(handle) => {
                        cx.set_quit_mode(QuitMode::Explicit);
                        view.update(cx, |v, cx| {
                            v.tray = Some(handle);
                            v.sync_tray(cx);
                        });
                    }
                    Event::Unavailable => {
                        cx.set_quit_mode(QuitMode::LastWindowClosed);
                        view.update(cx, |v, _| v.tray = None);
                        if cx.windows().is_empty() {
                            cx.quit();
                        }
                    }
                });
            }
        })
        .detach();
    });
    Ok(())
}
