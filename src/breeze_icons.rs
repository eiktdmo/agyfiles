use eframe::egui::{self, pos2, vec2, Color32, CornerRadius, Pos2, Rect, Response, Sense, Stroke, Ui};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum BreezeIcon {
    Back,
    Forward,
    Up,
    Refresh,
    ViewDetails,
    ViewGrid,
    ViewCompact,
    ViewColumns,
    Split,
    Preview,
    Console,
    Hidden,
    Settings,
    Sun,
    Moon,
    Jump,
    Sizes,
    Clean,
    Compare,
    Search,
    Editor,
    Info,
    FolderOpen,
    Undo,
}

pub fn paint_breeze_icon(painter: &egui::Painter, rect: Rect, icon: BreezeIcon, color: Color32) {
    let s = Stroke::new(1.35_f32, color);
    let c = rect.center();
    let r = rect.width().min(rect.height()) * 0.36;
    match icon {
        BreezeIcon::Back => {
            painter.line_segment([pos2(c.x + r * 0.4, c.y - r * 0.8), pos2(c.x - r * 0.5, c.y)], s);
            painter.line_segment([pos2(c.x - r * 0.5, c.y), pos2(c.x + r * 0.4, c.y + r * 0.8)], s);
        }
        BreezeIcon::Forward => {
            painter.line_segment([pos2(c.x - r * 0.4, c.y - r * 0.8), pos2(c.x + r * 0.5, c.y)], s);
            painter.line_segment([pos2(c.x + r * 0.5, c.y), pos2(c.x - r * 0.4, c.y + r * 0.8)], s);
        }
        BreezeIcon::Up => {
            painter.line_segment([pos2(c.x - r * 0.8, c.y + r * 0.3), pos2(c.x, c.y - r * 0.5)], s);
            painter.line_segment([pos2(c.x, c.y - r * 0.5), pos2(c.x + r * 0.8, c.y + r * 0.3)], s);
        }
        BreezeIcon::Refresh => {
            painter.circle_stroke(c, r * 0.75, s);
        }
        BreezeIcon::ViewDetails => {
            for dy in [-0.6, 0.0, 0.6] {
                painter.line_segment([pos2(c.x - r, c.y + r * dy), pos2(c.x + r, c.y + r * dy)], s);
            }
        }
        BreezeIcon::ViewGrid => {
            let d = r * 0.45;
            for dx in [-0.55, 0.55] {
                for dy in [-0.55, 0.55] {
                    painter.rect_stroke(
                        Rect::from_center_size(pos2(c.x + r * dx, c.y + r * dy), vec2(d * 1.4, d * 1.4)),
                        CornerRadius::same(1),
                        s,
                        egui::StrokeKind::Inside,
                    );
                }
            }
        }
        BreezeIcon::ViewCompact => {
            for dy in [-0.5, 0.5] {
                painter.line_segment([pos2(c.x - r, c.y + r * dy), pos2(c.x + r, c.y + r * dy)], s);
            }
        }
        BreezeIcon::ViewColumns => {
            for dx in [-0.6, 0.0, 0.6] {
                painter.line_segment([pos2(c.x + r * dx, c.y - r * 0.8), pos2(c.x + r * dx, c.y + r * 0.8)], s);
            }
        }
        BreezeIcon::Split => {
            painter.rect_stroke(Rect::from_center_size(c, vec2(r * 1.8, r * 1.5)), CornerRadius::same(1), s, egui::StrokeKind::Inside);
            painter.line_segment([pos2(c.x, c.y - r * 0.75), pos2(c.x, c.y + r * 0.75)], s);
        }
        BreezeIcon::Preview => {
            painter.rect_stroke(Rect::from_center_size(c, vec2(r * 1.8, r * 1.5)), CornerRadius::same(1), s, egui::StrokeKind::Inside);
            painter.line_segment([pos2(c.x + r * 0.25, c.y - r * 0.75), pos2(c.x + r * 0.25, c.y + r * 0.75)], s);
        }
        BreezeIcon::Console => {
            painter.rect_stroke(Rect::from_center_size(c, vec2(r * 1.8, r * 1.5)), CornerRadius::same(1), s, egui::StrokeKind::Inside);
            painter.line_segment([pos2(c.x - r * 0.5, c.y - r * 0.3), pos2(c.x - r * 0.1, c.y)], s);
            painter.line_segment([pos2(c.x - r * 0.1, c.y), pos2(c.x - r * 0.5, c.y + r * 0.3)], s);
        }
        BreezeIcon::Hidden => {
            painter.circle_stroke(c, r * 0.45, s);
            painter.line_segment([pos2(c.x - r, c.y), pos2(c.x + r, c.y)], s);
        }
        BreezeIcon::Settings => {
            painter.circle_stroke(c, r * 0.65, s);
            painter.circle_filled(c, r * 0.22, color);
        }
        BreezeIcon::Sun => {
            painter.circle_stroke(c, r * 0.5, s);
            for i in 0..4 {
                let a = (i as f32) * std::f32::consts::FRAC_PI_4;
                let (dx, dy) = (a.cos() * r * 0.9, a.sin() * r * 0.9);
                painter.line_segment([pos2(c.x - dx, c.y - dy), pos2(c.x + dx, c.y + dy)], Stroke::new(1.0_f32, color));
            }
        }
        BreezeIcon::Moon => {
            painter.circle_stroke(c, r * 0.65, s);
        }
        BreezeIcon::Jump => {
            painter.line_segment([pos2(c.x + r * 0.2, c.y - r * 0.8), pos2(c.x - r * 0.3, c.y + r * 0.1)], s);
            painter.line_segment([pos2(c.x - r * 0.3, c.y + r * 0.1), pos2(c.x + r * 0.3, c.y + r * 0.1)], s);
            painter.line_segment([pos2(c.x + r * 0.3, c.y + r * 0.1), pos2(c.x - r * 0.2, c.y + r * 0.8)], s);
        }
        BreezeIcon::Sizes => {
            painter.line_segment([pos2(c.x - r * 0.6, c.y + r * 0.7), pos2(c.x - r * 0.6, c.y + r * 0.1)], s);
            painter.line_segment([pos2(c.x, c.y + r * 0.7), pos2(c.x, c.y - r * 0.6)], s);
            painter.line_segment([pos2(c.x + r * 0.6, c.y + r * 0.7), pos2(c.x + r * 0.6, c.y - r * 0.2)], s);
        }
        BreezeIcon::Clean => {
            painter.line_segment([pos2(c.x - r * 0.6, c.y + r * 0.6), pos2(c.x + r * 0.6, c.y - r * 0.6)], s);
            painter.line_segment([pos2(c.x - r * 0.2, c.y + r * 0.7), pos2(c.x + r * 0.7, c.y + r * 0.7)], s);
        }
        BreezeIcon::Compare => {
            painter.line_segment([pos2(c.x - r * 0.7, c.y - r * 0.35), pos2(c.x + r * 0.7, c.y - r * 0.35)], s);
            painter.line_segment([pos2(c.x - r * 0.7, c.y + r * 0.35), pos2(c.x + r * 0.7, c.y + r * 0.35)], s);
        }
        BreezeIcon::Search => {
            let sc = pos2(c.x - r * 0.15, c.y - r * 0.15);
            painter.circle_stroke(sc, r * 0.55, s);
            painter.line_segment([pos2(sc.x + r * 0.4, sc.y + r * 0.4), pos2(c.x + r * 0.85, c.y + r * 0.85)], s);
        }
        BreezeIcon::Editor => {
            painter.line_segment([pos2(c.x - r * 0.6, c.y + r * 0.6), pos2(c.x + r * 0.6, c.y - r * 0.6)], s);
        }
        BreezeIcon::Info => {
            painter.circle_stroke(c, r * 0.8, s);
            painter.line_segment([pos2(c.x, c.y - r * 0.1), pos2(c.x, c.y + r * 0.45)], s);
            painter.circle_filled(pos2(c.x, c.y - r * 0.4), 1.0, color);
        }
        BreezeIcon::FolderOpen => {
            painter.rect_stroke(Rect::from_center_size(c, vec2(r * 1.8, r * 1.3)), CornerRadius::same(1), s, egui::StrokeKind::Inside);
        }
        BreezeIcon::Undo => {
            painter.line_segment([pos2(c.x - r * 0.7, c.y), pos2(c.x + r * 0.6, c.y)], s);
            painter.line_segment([pos2(c.x - r * 0.7, c.y), pos2(c.x - r * 0.25, c.y - r * 0.45)], s);
            painter.line_segment([pos2(c.x - r * 0.7, c.y), pos2(c.x - r * 0.25, c.y + r * 0.45)], s);
        }
    }
}

/// Flat KDE Breeze `autoRaise` toolbutton: transparent at rest, subtle Plasma Blue tint on hover/selected.
pub fn breeze_tool_btn(
    ui: &mut Ui,
    icon: BreezeIcon,
    label: Option<&str>,
    selected: bool,
    tooltip: &str,
) -> Response {
    let icon_size = 16.0;
    let pad_x = 6.0;
    let text_w = label
        .map(|l| {
            ui.fonts(|f| {
                f.layout_no_wrap(l.to_string(), egui::FontId::proportional(12.5), Color32::WHITE)
                    .size()
                    .x
            }) + 5.0
        })
        .unwrap_or(0.0);
    let desired = vec2(pad_x * 2.0 + icon_size + text_w, 24.0);
    let (rect, resp) = ui.allocate_exact_size(desired, Sense::click());

    if ui.is_rect_visible(rect) {
        let hovered = resp.hovered();
        let accent = Color32::from_rgb(61, 174, 233);
        if selected {
            ui.painter().rect_filled(
                rect,
                CornerRadius::same(3),
                Color32::from_rgba_unmultiplied(61, 174, 233, 44),
            );
            ui.painter().rect_stroke(
                rect,
                CornerRadius::same(3),
                Stroke::new(1.0_f32, accent),
                egui::StrokeKind::Inside,
            );
        } else if hovered {
            ui.painter().rect_filled(
                rect,
                CornerRadius::same(3),
                Color32::from_rgba_unmultiplied(61, 174, 233, 28),
            );
            ui.painter().rect_stroke(
                rect,
                CornerRadius::same(3),
                Stroke::new(1.0_f32, Color32::from_rgba_unmultiplied(61, 174, 233, 140)),
                egui::StrokeKind::Inside,
            );
        }

        let fg = if selected {
            accent
        } else {
            ui.visuals().widgets.inactive.fg_stroke.color
        };
        let icon_rect = Rect::from_min_size(
            Pos2::new(rect.min.x + pad_x, rect.center().y - icon_size * 0.5),
            vec2(icon_size, icon_size),
        );
        paint_breeze_icon(ui.painter(), icon_rect, icon, fg);

        if let Some(lbl) = label {
            ui.painter().text(
                Pos2::new(icon_rect.max.x + 5.0, rect.center().y),
                egui::Align2::LEFT_CENTER,
                lbl,
                egui::FontId::proportional(12.5),
                fg,
            );
        }
    }

    if tooltip.is_empty() {
        resp
    } else {
        resp.on_hover_text(tooltip)
    }
}
