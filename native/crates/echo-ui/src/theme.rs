use gpui::{Image, ImageFormat, WindowAppearance};
use std::sync::Arc;
#[derive(Clone, Copy)]
pub struct Theme {
    pub name: &'static str,
    pub paper: u32,
    pub side: u32,
    pub ink: u32,
    pub dim: u32,
    pub accent: u32,
    pub inverse: u32,
    pub line: u32,
    scene: [u32; 7],
}
pub const THEMES: [Theme; 6] = [
    Theme {
        name: "Argile",
        paper: 0xfafaf8,
        side: 0xeeeee9,
        ink: 0x282b27,
        dim: 0x62675f,
        accent: 0xad4427,
        inverse: 0xffffff,
        line: 0xd5d6ce,
        scene: [
            0x152d2c, 0xe9d8b8, 0xd75631, 0xb69672, 0x49635b, 0x243f3d, 0xd9c4a0,
        ],
    },
    Theme {
        name: "Herbier",
        paper: 0xfaf6e9,
        side: 0xe7ecdb,
        ink: 0x29382c,
        dim: 0x58654f,
        accent: 0x306044,
        inverse: 0xfffff7,
        line: 0xcdd1bb,
        scene: [
            0x163b34, 0xf0e2b9, 0xe59c3e, 0xb5b885, 0x58735d, 0x315443, 0xe5d4a0,
        ],
    },
    Theme {
        name: "Glacier",
        paper: 0xf8fafc,
        side: 0xe8eff6,
        ink: 0x172c46,
        dim: 0x4e647b,
        accent: 0x2258be,
        inverse: 0xffffff,
        line: 0xcdd8e4,
        scene: [
            0x102c51, 0xdae9f4, 0xf6fcff, 0xa7c5df, 0x436d9d, 0x254976, 0xb4e3f2,
        ],
    },
    Theme {
        name: "Marée",
        paper: 0x142329,
        side: 0x192f35,
        ink: 0xe2f0ed,
        dim: 0xacc2c5,
        accent: 0x7bd5c5,
        inverse: 0x0d302f,
        line: 0x30464d,
        scene: [
            0x0b2b36, 0x254656, 0xd3ede1, 0x416877, 0x236566, 0x16434b, 0x87c9c2,
        ],
    },
    Theme {
        name: "Aubergine",
        paper: 0x241e29,
        side: 0x2e2634,
        ink: 0xf4eae6,
        dim: 0xc6b3be,
        accent: 0xe9af85,
        inverse: 0x311e22,
        line: 0x483b4d,
        scene: [
            0x291e32, 0x50364f, 0xf5c59d, 0x835970, 0x562e4a, 0x402941, 0xe6a17f,
        ],
    },
    Theme {
        name: "Carbone",
        paper: 0x181919,
        side: 0x212222,
        ink: 0xf1f0eb,
        dim: 0xb6b7b2,
        accent: 0xff874a,
        inverse: 0x221708,
        line: 0x383a39,
        scene: [
            0x111616, 0x303436, 0xff7134, 0x676560, 0x373e40, 0x232929, 0xe67e48,
        ],
    },
];
impl Theme {
    pub fn resolve(name: &str, appearance: WindowAppearance) -> Self {
        THEMES
            .into_iter()
            .find(|t| t.name == name)
            .unwrap_or(match appearance {
                WindowAppearance::Dark | WindowAppearance::VibrantDark => THEMES[3],
                _ => THEMES[0],
            })
    }
    pub fn icon_index(self, preference: &str) -> usize {
        let name = match self.name {
            "Glacier" => "Bleu glacier",
            "Aubergine" => "Crépuscule",
            "Carbone" => "Graphite",
            other => other,
        };
        let find = |target: &str| ICONS.iter().position(|(label, _)| *label == target);
        find(preference)
            .or_else(|| find(name))
            .expect("Icône du thème absente")
    }
    pub fn landscape(self) -> Arc<Image> {
        let mut svg = include_str!("landscape.svg").to_string();
        for (name, value) in [
            "deep", "sky", "sun", "sand", "sea", "pine", "water", "side", "dim", "line",
        ]
        .into_iter()
        .zip(
            self.scene
                .into_iter()
                .chain([self.side, self.dim, self.line]),
        ) {
            svg = svg.replace(&format!("var(--{name})"), &format!("#{value:06x}"));
        }
        Arc::new(Image::from_bytes(ImageFormat::Svg, svg.into_bytes()))
    }
}
pub const ICONS: [(&str, &[u8]); 8] = [
    ("Iris", include_bytes!("logo.png")),
    ("Porcelaine", include_bytes!("logo-porcelaine.png")),
    ("Crépuscule", include_bytes!("logo-crepuscule.png")),
    ("Bleu glacier", include_bytes!("logo-bleu-glacier.png")),
    ("Argile", include_bytes!("logo-argile.png")),
    ("Graphite", include_bytes!("logo-graphite.png")),
    ("Herbier", include_bytes!("logo-herbier.png")),
    ("Marée", include_bytes!("logo-maree.png")),
];

pub fn logo_source(index: usize) -> image::RgbaImage {
    let mut source = image::load_from_memory(ICONS[index].1)
        .expect("embedded logo PNG")
        .into_rgba8();
    // Filter premultiplied colors so transparent pixels cannot darken the edges.
    for pixel in source.pixels_mut() {
        let alpha = u16::from(pixel[3]);
        for c in &mut pixel.0[..3] {
            *c = ((u16::from(*c) * alpha + 127) / 255) as u8;
        }
    }
    source
}

pub fn resize_logo(source: &image::RgbaImage, side: u32) -> image::RgbaImage {
    use image::imageops::{FilterType, resize};
    let mut result = resize(source, side, side, FilterType::Lanczos3);
    for pixel in result.pixels_mut() {
        let alpha = u16::from(pixel[3]);
        for c in &mut pixel.0[..3] {
            *c = (u16::from(*c) * 255 + alpha / 2)
                .checked_div(alpha)
                .unwrap_or(0)
                .min(255) as u8;
        }
    }
    result
}

pub fn logo(index: usize, side: u32) -> Arc<gpui::RenderImage> {
    let mut pixels = resize_logo(&logo_source(index), side);
    for pixel in pixels.pixels_mut() {
        pixel.0.swap(0, 2); // GPUI uses BGRA.
    }
    Arc::new(gpui::RenderImage::new([image::Frame::new(pixels)]))
}

#[cfg(test)]
mod tests {
    use super::*;
    #[test]
    fn automatic_icons_follow_the_palette_unless_overridden() {
        for (theme, name) in THEMES.into_iter().zip([
            "Argile",
            "Herbier",
            "Bleu glacier",
            "Marée",
            "Crépuscule",
            "Graphite",
        ]) {
            let (label, png) = ICONS[theme.icon_index("")];
            assert_eq!(label, name);
            assert!(image::load_from_memory(png).is_ok());
            assert_eq!(ICONS[theme.icon_index("Iris")].0, "Iris");
        }
    }
}
