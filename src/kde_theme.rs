#![cfg_attr(not(feature = "egui-ui"), allow(dead_code))]
#[cfg(feature = "egui-ui")]
use eframe::egui::{self, Color32, CornerRadius, FontData, FontDefinitions, FontFamily, Stroke};
use std::collections::HashMap;
use std::path::PathBuf;
#[cfg(feature = "egui-ui")]
use std::sync::Arc;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub struct Rgb(pub u8, pub u8, pub u8);

impl Rgb {
    pub const fn from_rgb(r: u8, g: u8, b: u8) -> Self {
        Self(r, g, b)
    }

    pub const fn r(self) -> u8 {
        self.0
    }

    pub const fn g(self) -> u8 {
        self.1
    }

    pub const fn b(self) -> u8 {
        self.2
    }

    #[cfg(feature = "egui-ui")]
    pub fn to_color32(self) -> Color32 {
        Color32::from_rgb(self.0, self.1, self.2)
    }
}

#[cfg(not(feature = "egui-ui"))]
type Color32 = Rgb;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum ThemeMode {
    SystemKde,
    Dark,
    Light,
}

impl ThemeMode {
    pub fn from_str(s: &str) -> Self {
        match s.to_lowercase().as_str() {
            "dark" => Self::Dark,
            "light" => Self::Light,
            _ => Self::SystemKde,
        }
    }

    pub fn as_str(&self) -> &'static str {
        match self {
            Self::SystemKde => "system",
            Self::Dark => "dark",
            Self::Light => "light",
        }
    }
}

#[derive(Debug, Clone)]
pub struct KdePalette {
    pub is_dark: bool,
    pub window_bg: Color32,
    pub view_bg: Color32,
    pub button_bg: Color32,
    pub text: Color32,
    pub muted_text: Color32,
    pub accent: Color32,
    pub border: Color32,
}

impl Default for KdePalette {
    fn default() -> Self {
        Self::breeze_dark()
    }
}

impl KdePalette {
    pub fn breeze_dark() -> Self {
        Self {
            is_dark: true,
            window_bg: Color32::from_rgb(32, 35, 38),
            view_bg: Color32::from_rgb(20, 22, 24),
            button_bg: Color32::from_rgb(41, 44, 48),
            text: Color32::from_rgb(252, 252, 252),
            muted_text: Color32::from_rgb(161, 169, 177),
            accent: Color32::from_rgb(61, 174, 233),
            border: Color32::from_rgb(59, 64, 69),
        }
    }

    pub fn breeze_light() -> Self {
        Self {
            is_dark: false,
            window_bg: Color32::from_rgb(239, 240, 241),
            view_bg: Color32::from_rgb(252, 252, 252),
            button_bg: Color32::from_rgb(252, 252, 252),
            text: Color32::from_rgb(35, 38, 41),
            muted_text: Color32::from_rgb(127, 140, 141),
            accent: Color32::from_rgb(61, 174, 233),
            border: Color32::from_rgb(189, 195, 199),
        }
    }
}

fn parse_rgb(val: &str) -> Option<Color32> {
    let parts: Vec<u8> = val
        .split(',')
        .filter_map(|p| p.trim().parse::<u8>().ok())
        .collect();
    if parts.len() >= 3 {
        Some(Color32::from_rgb(parts[0], parts[1], parts[2]))
    } else {
        None
    }
}

pub fn parse_kdeglobals_str(content: &str) -> KdePalette {
    let mut section = String::new();
    let mut map: HashMap<(String, String), String> = HashMap::new();
    for raw in content.lines() {
        let line = raw.trim();
        if line.is_empty() || line.starts_with('#') {
            continue;
        }
        if line.starts_with('[') && line.ends_with(']') {
            section = line[1..line.len() - 1].to_string();
        } else if let Some((k, v)) = line.split_once('=') {
            map.insert((section.clone(), k.trim().to_string()), v.trim().to_string());
        }
    }

    let scheme = map
        .get(&("General".into(), "ColorScheme".into()))
        .map(|s| s.to_lowercase())
        .unwrap_or_default();
    let is_dark = if scheme.contains("light") {
        false
    } else if scheme.contains("dark") {
        true
    } else {
        map.get(&("Colors:Window".into(), "BackgroundNormal".into()))
            .and_then(|v| parse_rgb(v))
            .map(|c| (c.r() as u16 + c.g() as u16 + c.b() as u16) < 384)
            .unwrap_or(true)
    };

    let mut pal = if is_dark {
        KdePalette::breeze_dark()
    } else {
        KdePalette::breeze_light()
    };

    if let Some(c) = map.get(&("Colors:Window".into(), "BackgroundNormal".into())).and_then(|v| parse_rgb(v)) {
        pal.window_bg = c;
    }
    if let Some(c) = map.get(&("Colors:View".into(), "BackgroundNormal".into())).and_then(|v| parse_rgb(v)) {
        pal.view_bg = c;
    }
    if let Some(c) = map.get(&("Colors:Button".into(), "BackgroundNormal".into())).and_then(|v| parse_rgb(v)) {
        pal.button_bg = c;
    }
    if let Some(c) = map.get(&("Colors:Window".into(), "ForegroundNormal".into())).and_then(|v| parse_rgb(v)) {
        pal.text = c;
    }
    if let Some(c) = map.get(&("Colors:Window".into(), "ForegroundInactive".into())).and_then(|v| parse_rgb(v)) {
        pal.muted_text = c;
    }
    if let Some(c) = map.get(&("Colors:Selection".into(), "BackgroundNormal".into())).and_then(|v| parse_rgb(v)) {
        pal.accent = c;
    }
    pal
}

pub fn load_kde_palette() -> Option<KdePalette> {
    let home = std::env::var_os("HOME")?;
    let path = PathBuf::from(home).join(".config/kdeglobals");
    let content = std::fs::read_to_string(path).ok()?;
    Some(parse_kdeglobals_str(&content))
}

#[cfg(feature = "egui-ui")]
pub fn install_system_fonts(ctx: &egui::Context) {
    let mut fonts = FontDefinitions::default();
    let prop_candidates: &[(&str, &str)] = &[
        ("noto_sans", "/usr/share/fonts/truetype/noto/NotoSans-Regular.ttf"),
        ("dejavu_sans", "/usr/share/fonts/truetype/dejavu/DejaVuSans.ttf"),
        ("macos_sf", "/System/Library/Fonts/SFNS.ttf"),
        ("macos_helv", "/System/Library/Fonts/Helvetica.ttc"),
        ("win_segoe", "C:\\Windows\\Fonts\\segoeui.ttf"),
    ];
    for (name, path) in prop_candidates {
        if let Ok(bytes) = std::fs::read(path) {
            fonts.font_data.insert((*name).to_owned(), Arc::new(FontData::from_owned(bytes)));
            fonts.families.entry(FontFamily::Proportional).or_default().insert(0, (*name).to_owned());
            break;
        }
    }
    let mono_candidates: &[(&str, &str)] = &[
        ("dejavu_mono", "/usr/share/fonts/truetype/dejavu/DejaVuSansMono.ttf"),
        ("hack_mono", "/usr/share/fonts/truetype/hack/Hack-Regular.ttf"),
        ("macos_menlo", "/System/Library/Fonts/Menlo.ttc"),
        ("win_consolas", "C:\\Windows\\Fonts\\consola.ttf"),
    ];
    for (name, path) in mono_candidates {
        if let Ok(bytes) = std::fs::read(path) {
            fonts.font_data.insert((*name).to_owned(), Arc::new(FontData::from_owned(bytes)));
            fonts.families.entry(FontFamily::Monospace).or_default().insert(0, (*name).to_owned());
            break;
        }
    }
    if let Ok(bytes) = std::fs::read("/usr/share/fonts/truetype/noto/NotoSansSymbols2-Regular.ttf") {
        fonts.font_data.insert("noto_symbols2".to_owned(), Arc::new(FontData::from_owned(bytes)));
        fonts.families.entry(FontFamily::Proportional).or_default().push("noto_symbols2".to_owned());
        fonts.families.entry(FontFamily::Monospace).or_default().push("noto_symbols2".to_owned());
    }
    ctx.set_fonts(fonts);
}

#[cfg(feature = "egui-ui")]
pub fn apply_breeze_style(ctx: &egui::Context, mode: ThemeMode) {
    let pal = match mode {
        ThemeMode::SystemKde => load_kde_palette().unwrap_or_else(KdePalette::breeze_dark),
        ThemeMode::Dark => KdePalette::breeze_dark(),
        ThemeMode::Light => KdePalette::breeze_light(),
    };

    let mut style = (*ctx.style()).clone();
    let mut v = if pal.is_dark { egui::Visuals::dark() } else { egui::Visuals::light() };
    v.panel_fill = pal.window_bg;
    v.window_fill = pal.window_bg;
    v.extreme_bg_color = pal.view_bg;
    v.faint_bg_color = pal.button_bg;
    v.selection.bg_fill = Color32::from_rgba_unmultiplied(pal.accent.r(), pal.accent.g(), pal.accent.b(), 56);
    v.selection.stroke = Stroke::new(1.0_f32, pal.accent);

    let r = CornerRadius::same(3);
    v.widgets.noninteractive.bg_fill = pal.window_bg;
    v.widgets.noninteractive.fg_stroke = Stroke::new(1.0_f32, pal.text);
    v.widgets.noninteractive.bg_stroke = Stroke::NONE;
    v.widgets.noninteractive.corner_radius = r;

    v.widgets.inactive.bg_fill = pal.button_bg;
    v.widgets.inactive.fg_stroke = Stroke::new(1.0_f32, pal.text);
    v.widgets.inactive.bg_stroke = Stroke::new(1.0_f32, pal.border);
    v.widgets.inactive.corner_radius = r;

    v.widgets.hovered.bg_fill = pal.button_bg;
    v.widgets.hovered.fg_stroke = Stroke::new(1.0_f32, pal.text);
    v.widgets.hovered.bg_stroke = Stroke::new(1.0_f32, pal.accent);
    v.widgets.hovered.corner_radius = r;

    v.widgets.active.bg_fill = pal.accent;
    v.widgets.active.fg_stroke = Stroke::new(1.0_f32, Color32::WHITE);
    v.widgets.active.bg_stroke = Stroke::new(1.0_f32, pal.accent);
    v.widgets.active.corner_radius = r;

    style.visuals = v;
    style.spacing.item_spacing = egui::vec2(6.0, 5.0);
    style.spacing.button_padding = egui::vec2(8.0, 4.0);
    style.spacing.scroll.bar_width = 6.0;
    ctx.set_style(style);
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_parse_kdeglobals_breeze_dark() {
        let sample = r#"
[General]
ColorScheme=BreezeDark

[Colors:Window]
BackgroundNormal=32,35,38
ForegroundNormal=252,252,252

[Colors:Selection]
BackgroundNormal=61,174,233
"#;
        let pal = parse_kdeglobals_str(sample);
        assert!(pal.is_dark);
        assert_eq!(pal.window_bg, Color32::from_rgb(32, 35, 38));
        assert_eq!(pal.accent, Color32::from_rgb(61, 174, 233));
    }
}
