#[cfg(feature = "egui-ui")]
use eframe::egui::Color32;
use regex::Regex;
use std::sync::OnceLock;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum HighlightKind {
    Normal,
    Error,
    Warning,
    Success,
    Url,
    IpAddr,
    ToolKeyword,
}

impl HighlightKind {
    pub fn rgb(self, dark: bool) -> (u8, u8, u8) {
        match (self, dark) {
            (Self::Normal, true) => (201, 209, 217),
            (Self::Normal, false) => (31, 35, 40),
            (Self::Error, true) => (255, 123, 114),
            (Self::Error, false) => (207, 34, 46),
            (Self::Warning, true) => (210, 153, 34),
            (Self::Warning, false) => (154, 103, 0),
            (Self::Success, true) => (63, 185, 80),
            (Self::Success, false) => (17, 99, 41),
            (Self::Url, true) => (88, 166, 255),
            (Self::Url, false) => (9, 105, 218),
            (Self::IpAddr, true) => (57, 197, 207),
            (Self::IpAddr, false) => (27, 124, 131),
            (Self::ToolKeyword, true) => (188, 140, 255),
            (Self::ToolKeyword, false) => (130, 80, 223),
        }
    }

    #[cfg(feature = "egui-ui")]
    pub fn color(self, dark: bool) -> Color32 {
        let (r, g, b) = self.rgb(dark);
        Color32::from_rgb(r, g, b)
    }
}

fn highlight_regex() -> &'static Regex {
    static RE: OnceLock<Regex> = OnceLock::new();
    RE.get_or_init(|| {
        Regex::new(
            r"(?x)
            (?P<url>https?://[^\s\x22\x27<>]+)
            | (?P<ip>\b(?:\d{1,3}\.){3}\d{1,3}\b)
            | (?P<err>\b(?:ERROR|FAILED|FATAL|panic|Exception|Traceback)\b)
            | (?P<warn>\b(?:WARN|WARNING|DEPRECATED)\b)
            | (?P<ok>\b(?:OK|PASS|PASSED|SUCCEEDED|active\s*\(running\))\b)
            | (?P<tool>\b(?:git|docker|systemctl|kubectl|sbatch|orca|rsync)\b)
            ",
        )
        .expect("valid highlight regex")
    })
}

pub fn classify_output_spans(line: &str) -> Vec<(String, HighlightKind)> {
    let re = highlight_regex();
    let mut out = Vec::new();
    let mut last = 0;
    for caps in re.captures_iter(line) {
        let Some(m) = caps.get(0) else { continue };
        if m.start() > last {
            out.push((line[last..m.start()].to_string(), HighlightKind::Normal));
        }
        let kind = if caps.name("url").is_some() {
            HighlightKind::Url
        } else if caps.name("ip").is_some() {
            HighlightKind::IpAddr
        } else if caps.name("err").is_some() {
            HighlightKind::Error
        } else if caps.name("warn").is_some() {
            HighlightKind::Warning
        } else if caps.name("ok").is_some() {
            HighlightKind::Success
        } else {
            HighlightKind::ToolKeyword
        };
        out.push((m.as_str().to_string(), kind));
        last = m.end();
    }
    if last < line.len() {
        out.push((line[last..].to_string(), HighlightKind::Normal));
    }
    if out.is_empty() {
        out.push((String::new(), HighlightKind::Normal));
    }
    out
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_classify_error_and_url_and_ip() {
        let spans = classify_output_spans("ERROR connecting 192.168.1.10 via https://example.com/api");
        assert!(spans.iter().any(|(t, k)| t == "ERROR" && *k == HighlightKind::Error));
        assert!(spans.iter().any(|(t, k)| t == "192.168.1.10" && *k == HighlightKind::IpAddr));
        assert!(spans
            .iter()
            .any(|(t, k)| t == "https://example.com/api" && *k == HighlightKind::Url));
    }
}
