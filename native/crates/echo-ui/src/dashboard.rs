use super::{Action, Echo, ICONS, Page, THEMES, Theme, button, oshare};
use gpui::{
    Animation, AnimationExt, Context, FontWeight, Image, RenderImage, SpringAnimation,
    SpringConfig, div, img, prelude::*, px, rgb,
};
use std::{cell::RefCell, collections::HashMap, sync::Arc, time::Duration};

const NAV: [(Page, &str, &str); 7] = [
    (Page::Welcome, "Accueil", ""),
    (Page::Wifi, "Écran miroir", "Afficher le téléphone"),
    (Page::OShare, "Fichiers", "Envoyer et recevoir"),
    (Page::Clipboard, "Presse-papiers", "Partager du texte"),
    (Page::Notifications, "Notifications", "Gérer les alertes"),
    (Page::Usb, "Câble USB", ""),
    (Page::Settings, "Paramètres", ""),
];
const PATHS: [&str; 8] = [
    "M3 10 12 3l9 7v10H15v-6H9v6H3Z",
    "M3 4h18v13H3z M8 21h8m-4-4v4 M7 8h4m-4 0v4m9-4v4h-4",
    "M3 6a2 2 0 0 1 2-2h5l3 3h7a1 1 0 0 1 1 1v10a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2z M3 10h18",
    "M9 5H6a2 2 0 0 0-2 2v13h16V7a2 2 0 0 0-2-2h-3 M9 3h6v4H9z M8 12h8M8 16h6",
    "M5 10a7 7 0 0 1 14 0v4l2 3H3l2-3z M10 20q2 3 4 0",
    "M12 3v15m-3-12 3-3 3 3M5 9v4l7 4 7-4V9M10 19h4v3h-4zM4 8h2v2H4zM18 8h2v2h-2z",
    "M4 6h6m4 0h6M4 12h10m4 0h2M4 18h3m4 0h9M10 4h4v4h-4zM14 10h4v4h-4zM7 16h4v4H7z",
    "M9 5l7 7-7 7",
];
fn glyph(path: &str, color: u32, side: u32) -> Arc<RenderImage> {
    use gpui::{SvgRenderer, SvgSize, size};
    static RENDERER: std::sync::LazyLock<SvgRenderer> =
        std::sync::LazyLock::new(|| SvgRenderer::new(Arc::new(())));
    let svg = format!(
        r#"<svg xmlns="http://www.w3.org/2000/svg" width="24" height="24" viewBox="0 0 24 24"><path d="{path}" fill="none" stroke="white" stroke-width="1.7" stroke-linecap="round" stroke-linejoin="round"/></svg>"#
    );
    let tree = RENDERER.parse_svg(svg.as_bytes()).expect("embedded glyph");
    let n = (side * 4).into();
    let mask = RENDERER
        .render_parsed(&tree, SvgSize::ExactSize(size(n, n)))
        .unwrap();
    let bytes = mask.as_bytes(0).unwrap();
    let alpha = image::GrayImage::from_raw(
        side * 4,
        side * 4,
        bytes.iter().skip(3).step_by(4).copied().collect(),
    )
    .unwrap();
    let coverage = image::imageops::thumbnail(&alpha, side, side);
    let [b, g, r, _] = color.to_le_bytes();
    let pixels = image::RgbaImage::from_fn(side, side, |x, y| {
        image::Rgba([b, g, r, coverage[(x, y)][0]])
    });
    Arc::new(RenderImage::new([image::Frame::new(pixels)]))
}

pub struct Art {
    theme: &'static str,
    scene: Arc<Image>,
    scale: f32,
    glyphs: RefCell<HashMap<(usize, u32, u32), Arc<RenderImage>>>,
    logos: RefCell<HashMap<(usize, u32), Arc<RenderImage>>>,
}
impl Art {
    pub fn new(t: Theme) -> Self {
        Self {
            theme: t.name,
            scene: t.landscape(),
            scale: 1.,
            glyphs: RefCell::default(),
            logos: RefCell::default(),
        }
    }
    pub fn resolve(&mut self, t: Theme, scale: f32) {
        if self.theme != t.name {
            self.theme = t.name;
            self.scene = t.landscape();
            self.glyphs.get_mut().clear();
        }
        if self.scale != scale {
            self.scale = scale;
            self.glyphs.get_mut().clear();
            self.logos.get_mut().clear();
        }
    }
    fn glyph(&self, i: usize, color: u32, logical: f32) -> Arc<RenderImage> {
        let side = (logical * self.scale).round() as u32;
        self.glyphs
            .borrow_mut()
            .entry((i, color, side))
            .or_insert_with(|| glyph(PATHS[i], color, side))
            .clone()
    }
    fn logo(&self, i: usize, logical: f32) -> Arc<RenderImage> {
        let side = (logical * self.scale).round() as u32;
        self.logos
            .borrow_mut()
            .entry((i, side))
            .or_insert_with(|| crate::theme::logo(i, side))
            .clone()
    }
}
#[test]
fn icons_follow_window_scale_and_keep_antialiased_edges() {
    let mut art = Art::new(THEMES[0]);
    for (scale, side, logo_side) in [(1., 19, 30), (1.25, 24, 38), (1.5, 29, 45), (2., 38, 60)] {
        art.resolve(THEMES[0], scale);
        for i in 0..PATHS.len() {
            let icon = art.glyph(i, 0x123456, 19.);
            assert_eq!(icon.size(0).width.0, side);
            assert!(Arc::ptr_eq(&icon, &art.glyph(i, 0x123456, 19.)));
            let pixels = icon.as_bytes(0).unwrap().as_chunks::<4>().0;
            assert!(
                pixels
                    .iter()
                    .any(|p| p[..3] == [0x56, 0x34, 0x12] && (1..255).contains(&p[3]))
            );
        }
        let logo = art.logo(0, 30.);
        assert_eq!(logo.size(0).width.0, logo_side);
        let pixels = logo.as_bytes(0).unwrap().as_chunks::<4>().0;
        assert!(pixels.iter().any(|p| (1..255).contains(&p[3])));
    }
}

fn heading(title: &'static str) -> impl IntoElement {
    div()
        .text_2xl()
        .font_weight(FontWeight::SEMIBOLD)
        .child(title)
}
fn muted(t: Theme, text: impl Into<gpui::SharedString>) -> impl IntoElement {
    div().text_xs().text_color(rgb(t.dim)).child(text.into())
}
fn row() -> gpui::Div {
    div().flex().items_center().gap_3()
}
fn wash(t: Theme) -> gpui::Rgba {
    rgb(t.paper).blend(rgb(t.accent).opacity(0.10))
}
impl Echo {
    pub fn sidebar(
        &self,
        t: Theme,
        compact: bool,
        cx: &mut Context<Self>,
    ) -> impl IntoElement + use<> {
        let mut nav = div()
            .flex_none()
            .w(px(if compact { 64. } else { 184. }))
            .h_full()
            .flex()
            .flex_col()
            .p_3()
            .gap_1()
            .bg(rgb(t.paper).blend(rgb(t.ink).opacity(0.04)))
            .border_r_1()
            .border_color(rgb(t.line))
            .child(
                row()
                    .mt_2()
                    .mb_6()
                    .when(!compact, |d| d.pl_2())
                    .when(compact, |d| d.justify_center())
                    .child(img(self.art.logo(self.icon, 30.)).size(px(30.)))
                    .when(!compact, |d| {
                        d.child(
                            div()
                                .text_xl()
                                .font_weight(FontWeight::SEMIBOLD)
                                .child("Écho"),
                        )
                    }),
            );
        let selected = match self.page() {
            Page::Files => Page::Usb,
            Page::Diagnostics => Page::Settings,
            p => p,
        };
        for (i, (page, label, _)) in NAV.iter().copied().enumerate() {
            if i == 5 {
                nav = nav.child(div().flex_1());
            }
            let active = selected == page;
            nav = nav.child(
                row()
                    .id(("nav", i))
                    .cursor_pointer()
                    .rounded_lg()
                    .h(px(40.))
                    .flex_shrink(1.)
                    .when(compact, |d| {
                        d.justify_center()
                            .tooltip(move |_, cx| cx.new(|_| NavTip(label)).into())
                    })
                    .when(!compact, |d| d.px_3())
                    .text_sm()
                    .when(active, |d| {
                        d.text_color(rgb(t.accent))
                            .bg(wash(t))
                            .font_weight(FontWeight::SEMIBOLD)
                    })
                    .hover(move |d| d.bg(wash(t)))
                    .on_click(cx.listener(move |v, _, _, cx| v.act(Action::Go(page), cx)))
                    .child(
                        img(self
                            .art
                            .glyph(i, if active { t.accent } else { t.ink }, 19.))
                        .size(px(19.)),
                    )
                    .when(!compact, |d| d.child(label)),
            );
        }
        nav
    }
    pub fn dashboard(
        &self,
        t: Theme,
        narrow: bool,
        cx: &mut Context<Self>,
    ) -> impl IntoElement + use<> {
        let phone = self.oshare.phone();
        let pending = self.oshare.pending_name();
        let nearby = self.oshare.nearby();
        let running = self.oshare.running();
        let state = if phone.is_some() {
            "Connecté"
        } else if pending.is_some() {
            "En attente d’autorisation"
        } else if self.oshare.connecting {
            "Connexion en cours…"
        } else if nearby.is_some() {
            "Détecté en Wi-Fi"
        } else if running {
            "Recherche en cours…"
        } else {
            "Non connecté"
        };
        let connecting = self.oshare.connecting && phone.is_none() && pending.is_none();
        let dot = div()
            .size(px(8.))
            .rounded_full()
            .bg(rgb(if phone.is_some() { 0x409866 } else { t.dim }));
        let dot = if connecting {
            dot.bg(rgb(t.accent))
                .with_animation(
                    "connecting-dot",
                    Animation::new(Duration::from_millis(1200))
                        .repeat()
                        .with_max_fps(20.),
                    |el, phase| el.opacity(0.62 + 0.38 * (std::f32::consts::TAU * phase).cos()),
                )
                .into_any_element()
        } else {
            dot.into_any_element()
        };
        let mut meta = div()
            .flex_1()
            .min_w_0()
            .flex()
            .flex_col()
            .gap_2()
            .pl_5()
            .child(super::appear(
                row().child(dot).child(muted(t, state)),
                state,
                340,
            ))
            .child(
                div()
                    .text_2xl()
                    .truncate()
                    .font_weight(FontWeight::SEMIBOLD)
                    .child(
                        phone
                            .or(pending)
                            .or_else(|| nearby?.get("name")?.as_str())
                            .unwrap_or("Mon OPPO")
                            .to_owned(),
                    ),
            );
        if connecting {
            meta = meta.child(muted(t, "Confirmez sur le téléphone si demandé."));
        } else if let Some(target) = nearby {
            let ip = target["ip"].as_str().unwrap_or_default().to_owned();
            let target = target.clone();
            meta = meta.child(
                row()
                    .child(
                        div()
                            .id("connect-nearby")
                            .cursor_pointer()
                            .rounded_lg()
                            .px_3()
                            .py_2()
                            .text_sm()
                            .bg(rgb(t.accent))
                            .text_color(rgb(t.inverse))
                            .child("Se connecter")
                            .on_click(cx.listener(move |v, _, _, cx| {
                                v.oshare.connect_nearby(&target);
                                cx.notify();
                            })),
                    )
                    .child(muted(t, ip)),
            );
        } else if running {
            meta = meta.child(muted(
                t,
                if self.oshare.recognized() {
                    "Wi-Fi · Téléphone reconnu"
                } else if phone.is_some() && self.oshare.saved().is_some() {
                    "Session non mémorisée"
                } else if phone.is_some() || pending.is_some() {
                    "Wi-Fi · Réseau local"
                } else if self.oshare.saved().is_some() {
                    "En attente de la reprise du téléphone."
                } else {
                    "Dans O+ Connect, choisissez ce PC."
                },
            ));
        } else {
            meta =
                meta.child(row().child(button("Connecter en Wi-Fi", Action::Connect, true, t, cx)));
        }
        let hero = row()
            .w_full()
            .h(px(148.))
            .overflow_hidden()
            .rounded_xl()
            .bg(rgb(t.side))
            .child(meta)
            .when(!narrow, |d| {
                d.child(img(self.art.scene.clone()).w(px(269.)).h(px(148.)))
            });
        let mut grid = div()
            .grid()
            .grid_cols(if narrow { 1 } else { 2 })
            .gap_3()
            .w_full();
        for (i, (page, label, desc)) in NAV.iter().copied().enumerate().take(5).skip(1) {
            let arrow = self.art.glyph(7, t.ink, 15.);
            let card = row()
                .w_full()
                .rounded_xl()
                .border_1()
                .p_3()
                .child(
                    row()
                        .justify_center()
                        .rounded_lg()
                        .size(px(39.))
                        .bg(wash(t))
                        .child(img(self.art.glyph(i, t.accent, 21.)).size(px(21.))),
                )
                .child(
                    div()
                        .flex_1()
                        .min_w_0()
                        .child(
                            div()
                                .text_sm()
                                .font_weight(FontWeight::SEMIBOLD)
                                .child(label),
                        )
                        .child(muted(t, desc)),
                )
                .with_spring(
                    ("tile-lift", i),
                    SpringAnimation::new(SpringConfig::new(440., 36., 1.))
                        .to(self.hovered_tile == Some(page)),
                    move |d, phase| {
                        let lift = phase.interpolate_clamped(0., 1.);
                        d.top(px(-6. * lift))
                            .bg(rgb(t.paper).blend(rgb(t.accent).opacity(0.10 * lift)))
                            .border_color(rgb(t.line).blend(rgb(t.accent).opacity(0.8 * lift)))
                            .when(lift > 0.15, |d| d.shadow_md())
                            .child(
                                img(arrow)
                                    .size(px(15.))
                                    .left(px(5. * lift))
                                    .opacity(0.55 + 0.45 * lift),
                            )
                    },
                );
            grid = grid.child(super::entrance(
                div()
                    .id(("tile", i))
                    .cursor_pointer()
                    .on_hover(cx.listener(move |v, over, _, cx| {
                        if *over {
                            v.hovered_tile = Some(page);
                        } else if v.hovered_tile == Some(page) {
                            v.hovered_tile = None;
                        }
                        cx.notify();
                    }))
                    .on_click(cx.listener(move |v, _, _, cx| v.act(Action::Go(page), cx)))
                    .child(card),
                ("tile-entry", i),
                440,
                80 + i as u64 * 85,
                0.,
                36.,
            ));
        }
        let mut body = div()
            .w_full()
            .max_w(px(790.))
            .flex()
            .flex_col()
            .gap_5()
            .text_left()
            .child(
                row()
                    .justify_between()
                    .child(heading("Mon téléphone"))
                    .when(running, |d| {
                        d.child(self.text_action(
                            if phone.is_some() {
                                "Déconnecter"
                            } else {
                                "Arrêter la recherche"
                            },
                            Action::Disconnect,
                            t,
                            cx,
                        ))
                    }),
            )
            .child(super::entrance(hero, "hero-entry", 460, 65, 0., 26.))
            .when(phone.is_some() && self.oshare.saved().is_none(), |body| {
                if let Some(session) = self.oshare.pairable_session() {
                    body.child(row().flex_wrap()
                        .child(button("Mémoriser ce téléphone", Action::Remember(session), true, t, cx))
                        .child(muted(t, "Sur ce PC uniquement")))
                } else {
                    body.child(div().flex().flex_col().gap_1()
                        .child(div().text_sm().font_weight(FontWeight::MEDIUM).child("Mémorisation indisponible"))
                        .child(muted(t, "Aucune clé propre à ce téléphone n’a été vérifiée. Relancez la connexion depuis O+ Connect sur le téléphone.")))
                }
            })
            .child(grid)
            .child(
                row()
                    .justify_between()
                    .child(
                        div()
                            .text_lg()
                            .font_weight(FontWeight::SEMIBOLD)
                            .child("Activité récente"),
                    )
                    .child(self.text_action("Fichiers reçus", Action::Received, t, cx)),
            );
        if let Some(error) = self.oshare.connection_error() {
            body = body.child(muted(t, error.to_owned()));
        }
        if self.oshare.recent().next().is_none() {
            body = body.child(muted(t, "Les échanges de cette session apparaîtront ici."));
        }
        for (i, r) in self.oshare.recent().enumerate() {
            let name = r["name"].as_str().unwrap_or("Transfert").to_owned();
            let received = r["direction"] == "incoming" && r["state"] == "done";
            let target = name.clone();
            body = body.child(
                row()
                    .id(("activity", i))
                    .cursor_pointer()
                    .on_click(cx.listener(move |v, _, _, cx| {
                        if received {
                            super::received::open(vec![target.clone()]);
                        } else {
                            v.act(Action::Go(Page::OShare), cx)
                        }
                    }))
                    .child(img(self.art.glyph(2, t.accent, 18.)).size(px(18.)))
                    .child(div().flex_1().min_w_0().truncate().text_sm().child(name))
                    .child(muted(t, oshare::progress(r))),
            );
        }
        body
    }
    fn text_action(
        &self,
        label: &'static str,
        action: Action,
        t: Theme,
        cx: &mut Context<Self>,
    ) -> impl IntoElement + use<> {
        div()
            .id(label)
            .text_sm()
            .cursor_pointer()
            .text_color(rgb(t.accent))
            .hover(|d| d.underline())
            .on_click(cx.listener(move |v, _, _, cx| v.act(action, cx)))
            .child(label)
    }
    fn setting(
        &self,
        label: &'static str,
        action: Action,
        t: Theme,
        cx: &mut Context<Self>,
    ) -> impl IntoElement + use<> {
        row()
            .id(label)
            .cursor_pointer()
            .rounded_lg()
            .p_3()
            .text_sm()
            .justify_between()
            .hover(move |d| d.bg(wash(t)))
            .on_click(cx.listener(move |v, _, _, cx| v.act(action, cx)))
            .child(label)
            .child(img(self.art.glyph(7, t.ink, 15.)).size(px(15.)))
    }
    fn switch(
        &self,
        label: &'static str,
        enabled: bool,
        action: Action,
        t: Theme,
        cx: &mut Context<Self>,
    ) -> impl IntoElement + use<> {
        row()
            .id(label)
            .justify_between()
            .p_3()
            .text_sm()
            .cursor_pointer()
            .on_click(cx.listener(move |v, _, _, cx| v.act(action, cx)))
            .child(label)
            .child(
                row()
                    .w(px(36.))
                    .h(px(22.))
                    .p(px(3.))
                    .rounded_full()
                    .bg(rgb(if enabled { t.accent } else { t.dim }))
                    .when(enabled, |d| d.justify_end())
                    .child(div().size(px(16.)).rounded_full().bg(rgb(t.paper))),
            )
    }
    pub fn notifications(&self, t: Theme, cx: &mut Context<Self>) -> impl IntoElement + use<> {
        let mut body = div()
            .w_full()
            .flex()
            .flex_col()
            .gap_4()
            .text_left()
            .child(heading("Notifications"));
        if self.oshare.running() {
            body = body
                .child(self.switch(
                    "Alertes du téléphone",
                    self.oshare.alerts(),
                    Action::Alerts,
                    t,
                    cx,
                ))
                .child(muted(t, "Ce choix s’applique à la session Wi-Fi en cours."));
        } else {
            body = body
                .child(muted(
                    t,
                    "Connectez votre téléphone pour gérer ses alertes.",
                ))
                .child(self.setting("Mon téléphone", Action::Go(Page::Welcome), t, cx));
        }
        body.child(self.setting("Tester une notification", Action::Notify, t, cx))
    }
    pub fn preferences(&self, t: Theme, cx: &mut Context<Self>) -> impl IntoElement + use<> {
        let mut themes = row().flex_wrap();
        for (i, p) in THEMES.iter().copied().enumerate() {
            let active = self.prefs.theme == p.name;
            themes = themes.child(
                div()
                    .id(("theme", i))
                    .cursor_pointer()
                    .flex()
                    .flex_col()
                    .items_center()
                    .gap_2()
                    .on_click(cx.listener(move |v, _, _, cx| v.act(Action::Theme(p.name), cx)))
                    .child(
                        div()
                            .w(px(72.))
                            .h(px(50.))
                            .flex()
                            .items_end()
                            .justify_center()
                            .border_2()
                            .border_color(rgb(if active { t.accent } else { t.line }))
                            .rounded_lg()
                            .bg(rgb(p.paper))
                            .child(
                                div()
                                    .bg(wash(p))
                                    .w(px(52.))
                                    .h(px(31.))
                                    .rounded_t_md()
                                    .p_2()
                                    .child(
                                        div().w(px(25.)).h(px(5.)).rounded_full().bg(rgb(p.accent)),
                                    ),
                            ),
                    )
                    .child(muted(t, p.name)),
            );
        }
        let auto = self.prefs.icon.is_empty();
        let mut body = div()
            .w_full()
            .max_w(px(700.))
            .flex()
            .flex_col()
            .gap_4()
            .text_left()
            .child(heading("Paramètres"))
            .child(
                div()
                    .text_lg()
                    .font_weight(FontWeight::SEMIBOLD)
                    .child("Apparence"),
            )
            .child(self.switch(
                "Suivre le thème du système",
                self.prefs.theme.is_empty() || self.prefs.theme == "Auto",
                Action::Theme(
                    if self.prefs.theme.is_empty() || self.prefs.theme == "Auto" {
                        t.name
                    } else {
                        "Auto"
                    },
                ),
                t,
                cx,
            ))
            .child(themes)
            .child(self.switch(
                "Icône · Suivre le thème",
                auto,
                Action::Icon(if auto { ICONS[self.icon].0 } else { "" }),
                t,
                cx,
            ));
        if !auto {
            let mut icons = row().flex_wrap();
            for (i, (name, _)) in ICONS.iter().copied().enumerate() {
                icons = icons.child(
                    div()
                        .id(("logo", i))
                        .p_1()
                        .cursor_pointer()
                        .rounded_lg()
                        .border_2()
                        .border_color(rgb(if self.prefs.icon == name {
                            t.accent
                        } else {
                            t.paper
                        }))
                        .child(img(self.art.logo(i, 33.)).size(px(33.)))
                        .on_click(cx.listener(move |v, _, _, cx| v.act(Action::Icon(name), cx))),
                );
            }
            body = body.child(icons);
        }
        if self.tray.is_some() {
            body = body.child(self.switch("Garder la connexion en arrière-plan",
                !self.prefs.disconnect_on_close, Action::ToggleBackground, t, cx))
                .child(muted(t, "Fermer la fenêtre laisse les transferts et les notifications actifs. Quitter Écho coupe la connexion."));
        }
        if let Some(name) = self.oshare.saved() {
            body = body
                .child(
                    div()
                        .font_weight(FontWeight::SEMIBOLD)
                        .child("Appairage local"),
                )
                .child(muted(
                    t,
                    format!("{name} · L’oubli ferme la connexion et interrompt les transferts."),
                ))
                .child(self.setting("Oublier ce téléphone", Action::Forget, t, cx));
        } else if let Some(session) = self.oshare.pairable_session() {
            body = body.child(self.setting(
                "Mémoriser ce téléphone",
                Action::Remember(session),
                t,
                cx,
            ));
        } else if !self.oshare.running() {
            body = body.child(self.setting(
                "Activer le Wi-Fi pour gérer l’appairage",
                Action::Connect,
                t,
                cx,
            ));
        } else {
            body = body.child(muted(t, "Pour mémoriser un téléphone, lancez la connexion depuis O+ Connect sur le téléphone, puis ouvrez l’accueil."));
        }
        body.child(
            div()
                .border_t_1()
                .border_color(rgb(t.line))
                .pt_2()
                .child(self.setting("Notifications", Action::Go(Page::Notifications), t, cx))
                .child(self.setting("Services locaux", Action::Go(Page::Diagnostics), t, cx))
                .child(self.setting("Quitter Écho", Action::Quit, t, cx)),
        )
    }
}
struct NavTip(&'static str);
impl gpui::Render for NavTip {
    fn render(&mut self, _: &mut gpui::Window, _: &mut Context<Self>) -> impl IntoElement {
        div()
            .p_2()
            .text_sm()
            .bg(rgb(0x282b27))
            .text_color(rgb(0xffffff))
            .rounded_md()
            .child(self.0)
    }
}
