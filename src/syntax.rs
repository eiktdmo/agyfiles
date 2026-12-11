use eframe::egui::{self, Color32, FontId, TextFormat};
use std::path::Path;

const MAX_HIGHLIGHT_LINES: usize = 600;

pub fn language_label(path: &Path) -> &'static str {
    let ext = path
        .extension()
        .map(|e| e.to_string_lossy().to_lowercase())
        .unwrap_or_default();
    match ext.as_str() {
        "rs" => "Rust",
        "py" => "Python",
        "sh" | "bash" | "zsh" => "Shell",
        "c" | "h" => "C",
        "cpp" | "hpp" | "cc" => "C++",
        "js" | "jsx" => "JavaScript",
        "ts" | "tsx" => "TypeScript",
        "go" => "Go",
        "java" => "Java",
        "json" => "JSON",
        "toml" => "TOML",
        "yaml" | "yml" => "YAML",
        "md" => "Markdown",
        "tex" | "bib" => "LaTeX",
        "inp" | "com" | "gjf" => "QM Input",
        "slurm" | "pbs" | "sbatch" => "HPC Script",
        "log" | "out" => "Log",
        _ => "Plain Text",
    }
}

pub fn highlight_code(
    path: &Path,
    content: &str,
    dark: bool,
    font_size: f32,
) -> egui::text::LayoutJob {
    let mut job = egui::text::LayoutJob::default();
    let font = FontId::monospace(font_size);

    let ext = path
        .extension()
        .map(|e| e.to_string_lossy().to_lowercase())
        .unwrap_or_default();

    let (c_plain, c_kw, c_type, c_fn, c_str, c_comment, c_num, c_attr, c_gutter) = if dark {
        (
            Color32::from_rgb(171, 178, 191), // One Dark Pro fg
            Color32::from_rgb(198, 120, 221), // Purple keywords
            Color32::from_rgb(229, 192, 123), // Gold types
            Color32::from_rgb(97, 175, 239),  // Sky blue functions/macros
            Color32::from_rgb(152, 195, 121), // Sage green strings
            Color32::from_rgb(92, 99, 112),   // Muted slate comments
            Color32::from_rgb(209, 154, 102), // Amber numbers
            Color32::from_rgb(86, 182, 194),  // Teal attributes/sections
            Color32::from_rgb(75, 82, 99),    // Subtle line number gutter
        )
    } else {
        (
            Color32::from_rgb(40, 44, 52),
            Color32::from_rgb(166, 38, 164),
            Color32::from_rgb(193, 132, 1),
            Color32::from_rgb(64, 120, 242),
            Color32::from_rgb(80, 161, 79),
            Color32::from_rgb(160, 161, 167),
            Color32::from_rgb(152, 104, 1),
            Color32::from_rgb(1, 132, 188),
            Color32::from_rgb(165, 170, 178),
        )
    };

    let fmt = |color: Color32| TextFormat {
        font_id: font.clone(),
        color,
        ..Default::default()
    };

    let hash_comments = matches!(
        ext.as_str(),
        "py" | "sh" | "bash" | "zsh" | "toml" | "yaml" | "yml" | "slurm" | "pbs" | "inp" | "conf"
    );
    let slash_comments = matches!(
        ext.as_str(),
        "rs" | "c" | "cpp" | "h" | "hpp" | "js" | "ts" | "tsx" | "jsx" | "go" | "java" | "json"
    );
    let is_md = ext == "md";

    let mut line_no = 0usize;
    let mut offset = 0usize;

    for segment in content.split_inclusive('\n') {
        line_no += 1;
        if line_no > MAX_HIGHLIGHT_LINES {
            job.append(&content[offset..], 0.0, fmt(c_plain));
            break;
        }
        offset += segment.len();

        // Line number gutter
        job.append(&format!("{:>4} │ ", line_no), 0.0, fmt(c_gutter));

        let trimmed = segment.trim_start();
        if is_md && trimmed.starts_with('#') {
            job.append(segment, 0.0, fmt(c_attr));
            continue;
        }
        if (hash_comments && trimmed.starts_with('#'))
            || (slash_comments && trimmed.starts_with("//"))
            || trimmed.starts_with("#[")
            || trimmed.starts_with("@")
            || (ext == "toml" && trimmed.starts_with('['))
        {
            let col = if trimmed.starts_with("#[")
                || trimmed.starts_with('@')
                || (ext == "toml" && trimmed.starts_with('['))
            {
                c_attr
            } else {
                c_comment
            };
            job.append(segment, 0.0, fmt(col));
            continue;
        }

        let bytes = segment.as_bytes();
        let mut i = 0usize;
        while i < bytes.len() {
            let b = bytes[i];
            if slash_comments && b == b'/' && i + 1 < bytes.len() && bytes[i + 1] == b'/' {
                job.append(&segment[i..], 0.0, fmt(c_comment));
                break;
            }
            if hash_comments && b == b'#' {
                job.append(&segment[i..], 0.0, fmt(c_comment));
                break;
            }
            if b == b'"' || b == b'\'' {
                let quote = b;
                let start = i;
                i += 1;
                while i < bytes.len() {
                    if bytes[i] == b'\\' && i + 1 < bytes.len() {
                        i += 2;
                    } else if bytes[i] == quote {
                        i += 1;
                        break;
                    } else {
                        i += 1;
                    }
                }
                job.append(&segment[start..i], 0.0, fmt(c_str));
            } else if b.is_ascii_digit() {
                let start = i;
                while i < bytes.len()
                    && (bytes[i].is_ascii_alphanumeric() || bytes[i] == b'.' || bytes[i] == b'_')
                {
                    i += 1;
                }
                job.append(&segment[start..i], 0.0, fmt(c_num));
            } else if b.is_ascii_alphabetic() || b == b'_' {
                let start = i;
                while i < bytes.len() && (bytes[i].is_ascii_alphanumeric() || bytes[i] == b'_') {
                    i += 1;
                }
                let word = &segment[start..i];
                let next_non_ws = segment[i..].trim_start().as_bytes().first().copied();
                let col = if is_keyword(word) {
                    c_kw
                } else if is_type(word) || word.chars().next().map(|c| c.is_uppercase()).unwrap_or(false) {
                    c_type
                } else if next_non_ws == Some(b'(') || next_non_ws == Some(b'!') {
                    c_fn
                } else {
                    c_plain
                };
                job.append(word, 0.0, fmt(col));
            } else {
                let ch = segment[i..].chars().next().unwrap();
                let end = i + ch.len_utf8();
                job.append(&segment[i..end], 0.0, fmt(c_plain));
                i = end;
            }
        }
    }

    job
}

fn is_keyword(w: &str) -> bool {
    matches!(
        w,
        "fn" | "let"
            | "mut"
            | "pub"
            | "struct"
            | "enum"
            | "impl"
            | "use"
            | "mod"
            | "match"
            | "if"
            | "else"
            | "for"
            | "while"
            | "loop"
            | "return"
            | "self"
            | "Self"
            | "true"
            | "false"
            | "None"
            | "Some"
            | "Ok"
            | "Err"
            | "def"
            | "class"
            | "import"
            | "from"
            | "as"
            | "in"
            | "and"
            | "or"
            | "not"
            | "True"
            | "False"
            | "const"
            | "function"
            | "async"
            | "await"
            | "export"
            | "then"
            | "fi"
            | "do"
            | "done"
    )
}

fn is_type(w: &str) -> bool {
    matches!(
        w,
        "usize" | "isize" | "u8" | "u16" | "u32" | "u64" | "i8" | "i16" | "i32" | "i64"
            | "f32" | "f64" | "bool" | "char" | "str" | "String" | "Vec" | "Option" | "Result"
            | "Path" | "PathBuf" | "HashMap" | "HashSet" | "int" | "float" | "dict" | "list"
    )
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_highlight_preserves_lines_and_language_label() {
        assert_eq!(language_label(Path::new("main.rs")), "Rust");
        assert_eq!(language_label(Path::new("calc.inp")), "QM Input");
        let code = "fn main() {\n    let x = \"héllo\"; // inline\n    let n = 42;\n}\n";
        let job = highlight_code(Path::new("main.rs"), code, true, 12.5);
        assert!(job.text.contains("   1 │ fn main()"));
        assert!(job.text.contains("// inline"));
        assert!(job.sections.len() > 6);

        let empty = highlight_code(Path::new("empty.py"), "", false, 12.5);
        assert_eq!(empty.text, "");
    }
}
