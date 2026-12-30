use crate::theme::{ICONS, logo_source, resize_logo};
use std::sync::OnceLock;

const SIZES: [u32; 10] = [16, 22, 24, 32, 36, 44, 48, 64, 96, 128];
use async_channel::Sender;
use ksni::{blocking::TrayMethods, menu::StandardItem};

pub enum Event {
    Show,
    Disconnect,
    Quit,
    Unavailable,
    Ready(ksni::blocking::Handle<Tray>),
}
pub struct Tray {
    tx: Sender<Event>,
    pub icon: usize,
}
impl Tray {
    pub fn start(tx: Sender<Event>, icon: usize) {
        if std::env::var_os("OC_TRAY").is_some_and(|v| v == "0") {
            return;
        }
        std::thread::spawn(move || {
            match (Tray {
                tx: tx.clone(),
                icon,
            })
            .spawn()
            {
                Ok(handle) => {
                    let _ = tx.try_send(Event::Ready(handle));
                }
                Err(e) => eprintln!("Zone de notification indisponible : {e}"),
            }
        });
    }
}
#[test]
fn icons_export_argb_at_each_tray_size() {
    use ksni::Tray as _;
    let (tx, _) = async_channel::bounded(1);
    let tray = Tray { tx, icon: 0 };
    let icons = tray.icon_pixmap();
    assert_eq!(icons.len(), SIZES.len());
    for (icon, side) in icons.iter().zip(SIZES) {
        assert_eq!((icon.width, icon.height), (side as i32, side as i32));
        assert_eq!(icon.data.len(), (side * side * 4) as usize);
        let pixels = icon.data.as_chunks::<4>().0;
        assert!(pixels.iter().any(|p| (1..255).contains(&p[0])));
        let logo = crate::theme::logo(0, side);
        let reference = logo.as_bytes(0).unwrap().as_chunks::<4>().0;
        assert_eq!(pixels.len(), reference.len());
        for (argb, &[b, g, r, a]) in pixels.iter().zip(reference) {
            assert_eq!(*argb, [a, r, g, b]);
        }
    }
}

impl ksni::Tray for Tray {
    fn id(&self) -> String {
        "echo-native".into()
    }
    fn title(&self) -> String {
        "Écho".into()
    }
    fn icon_pixmap(&self) -> Vec<ksni::Icon> {
        static CACHE: [OnceLock<Vec<ksni::Icon>>; ICONS.len()] =
            [const { OnceLock::new() }; ICONS.len()];
        CACHE[self.icon]
            .get_or_init(|| {
                let source = logo_source(self.icon);
                SIZES
                    .into_iter()
                    .map(|side| {
                        let mut data = resize_logo(&source, side);
                        for pixel in data.pixels_mut() {
                            pixel.0.rotate_right(1); // StatusNotifierItem: ARGB, network byte order.
                        }
                        ksni::Icon {
                            width: side as i32,
                            height: side as i32,
                            data: data.into_raw(),
                        }
                    })
                    .collect()
            })
            .clone()
    }
    fn activate(&mut self, _: i32, _: i32, _: Option<String>) {
        let _ = self.tx.try_send(Event::Show);
    }
    fn tray_unavailable(&self, _: ksni::Error) -> bool {
        let _ = self.tx.try_send(Event::Unavailable);
        false
    }
    fn menu(&self) -> Vec<ksni::MenuItem<Self>> {
        vec![
            StandardItem {
                label: "Ouvrir Écho".into(),
                activate: Box::new(|tray: &mut Self, _| {
                    let _ = tray.tx.try_send(Event::Show);
                }),
                ..Default::default()
            }
            .into(),
            StandardItem {
                label: "Déconnecter le téléphone Wi-Fi".into(),
                activate: Box::new(|tray: &mut Self, _| {
                    let _ = tray.tx.try_send(Event::Disconnect);
                }),
                ..Default::default()
            }
            .into(),
            StandardItem {
                label: "Quitter Écho".into(),
                activate: Box::new(|tray: &mut Self, _| {
                    let _ = tray.tx.try_send(Event::Quit);
                }),
                ..Default::default()
            }
            .into(),
        ]
    }
}
