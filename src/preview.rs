use std::fs::{self, File};
use std::io::{Read, Seek, SeekFrom};
use std::path::{Path, PathBuf};
use std::process::Command;

#[derive(Debug, Clone)]
pub enum PreviewContent {
    Empty,
    Directory {
        path: PathBuf,
        dir_count: usize,
        file_count: usize,
        total_size: u64,
        sample_items: Vec<String>,
        is_git_repo: bool,
    },
    Molecule {
        path: PathBuf,
        format: String,
        atoms_estimate: usize,
        header: String,
        snippet: String,
        size: u64,
    },
    Image {
        width: usize,
        height: usize,
        rgba: Vec<u8>,
        size: u64,
    },
    Text {
        path: PathBuf,
        content: String,
        truncated: bool,
        size: u64,
    },
    Binary {
        ext: String,
        size: u64,
    },
    Error(String),
}

const MAX_TEXT_BYTES: usize = 32 * 1024;
const MAX_TAIL_BYTES: u64 = 16 * 1024;
const MAX_IMAGE_BYTES: u64 = 15 * 1024 * 1024;

pub fn load_tail_preview(path: &Path) -> PreviewContent {
    let Ok(mut file) = File::open(path) else {
        return PreviewContent::Error("Cannot open file for tail".into());
    };
    let size = file.metadata().map(|m| m.len()).unwrap_or(0);
    let start = size.saturating_sub(MAX_TAIL_BYTES);
    let _ = file.seek(SeekFrom::Start(start));
    let mut buf = Vec::with_capacity((size - start) as usize);
    let _ = file.read_to_end(&mut buf);
    let mut text = String::from_utf8_lossy(&buf).to_string();
    if start > 0 {
        // Drop partial first line cleanly
        if let Some(pos) = text.find('\n') {
            text = text[pos + 1..].to_string();
        }
    }
    PreviewContent::Text {
        path: path.to_path_buf(),
        content: text,
        truncated: start > 0,
        size,
    }
}

pub fn load_preview(path: &Path) -> PreviewContent {
    if !path.exists() {
        return PreviewContent::Error("Path does not exist".into());
    }
    if path.is_dir() {
        return load_dir_preview(path);
    }

    let size = fs::metadata(path).map(|m| m.len()).unwrap_or(0);
    let ext = path
        .extension()
        .map(|e| e.to_string_lossy().to_lowercase())
        .unwrap_or_default();

    if matches!(
        ext.as_str(),
        "pdb" | "xyz" | "cif" | "mol" | "mol2" | "sdf" | "gro" | "pqr"
    ) {
        return load_molecule_preview(path, &ext, size);
    }

    if ext == "pdf" {
        if let Some(pdf_img) = load_pdf_preview(path, size) {
            return pdf_img;
        }
    }

    if matches!(ext.as_str(), "zip" | "tar" | "gz" | "tgz" | "xz" | "bz2") {
        if let Some(arch) = load_archive_preview(path, &ext, size) {
            return arch;
        }
    }

    if matches!(ext.as_str(), "png" | "jpg" | "jpeg" | "gif" | "webp") && size <= MAX_IMAGE_BYTES {
        if let Ok(img) = image::open(path) {
            let thumb = img.thumbnail(420, 420);
            let rgba_img = thumb.to_rgba8();
            let (w, h) = rgba_img.dimensions();
            return PreviewContent::Image {
                width: w as usize,
                height: h as usize,
                rgba: rgba_img.into_raw(),
                size,
            };
        }
    }

    let Ok(mut file) = File::open(path) else {
        return PreviewContent::Error("Cannot open file".into());
    };
    let mut buf = vec![0u8; MAX_TEXT_BYTES];
    let n = file.read(&mut buf).unwrap_or(0);
    buf.truncate(n);

    // Detect binary via NUL byte
    if buf.iter().take(1024).any(|&b| b == 0) {
        return PreviewContent::Binary { ext, size };
    }

    let content = String::from_utf8_lossy(&buf).to_string();
    PreviewContent::Text {
        path: path.to_path_buf(),
        content,
        truncated: (size as usize) > MAX_TEXT_BYTES,
        size,
    }
}

fn load_dir_preview(path: &Path) -> PreviewContent {
    let Ok(rd) = fs::read_dir(path) else {
        return PreviewContent::Error("Cannot read directory".into());
    };
    let mut dir_count = 0usize;
    let mut file_count = 0usize;
    let mut total_size = 0u64;
    let mut sample_items = Vec::new();
    let is_git_repo = path.join(".git").exists();

    for e in rd.flatten() {
        let name = e.file_name().to_string_lossy().to_string();
        if let Ok(m) = e.metadata() {
            if m.is_dir() {
                dir_count += 1;
                if sample_items.len() < 18 {
                    sample_items.push(format!("📁 {}", name));
                }
            } else {
                file_count += 1;
                total_size += m.len();
                if sample_items.len() < 18 {
                    sample_items.push(format!("📄 {}", name));
                }
            }
        }
    }

    sample_items.sort();
    PreviewContent::Directory {
        path: path.to_path_buf(),
        dir_count,
        file_count,
        total_size,
        sample_items,
        is_git_repo,
    }
}

fn load_molecule_preview(path: &Path, ext: &str, size: u64) -> PreviewContent {
    let Ok(mut file) = File::open(path) else {
        return PreviewContent::Error("Cannot open molecule file".into());
    };
    let mut buf = vec![0u8; MAX_TEXT_BYTES];
    let n = file.read(&mut buf).unwrap_or(0);
    buf.truncate(n);
    let text = String::from_utf8_lossy(&buf).to_string();
    let lines: Vec<&str> = text.lines().collect();

    let mut atoms_estimate = 0usize;
    let mut header = String::new();

    match ext {
        "xyz" => {
            if let Some(first) = lines.first() {
                atoms_estimate = first.trim().parse().unwrap_or(0);
            }
            if let Some(second) = lines.get(1) {
                header = second.trim().to_string();
            }
        }
        "pdb" | "pqr" => {
            for line in &lines {
                if line.starts_with("ATOM  ") || line.starts_with("HETATM") {
                    atoms_estimate += 1;
                } else if header.is_empty() && (line.starts_with("TITLE") || line.starts_with("HEADER")) {
                    header = line.trim().to_string();
                }
            }
        }
        _ => {
            header = lines.first().copied().unwrap_or("").trim().to_string();
            atoms_estimate = lines.len();
        }
    }

    let snippet = lines.into_iter().take(40).collect::<Vec<_>>().join("\n");
    PreviewContent::Molecule {
        path: path.to_path_buf(),
        format: ext.to_uppercase(),
        atoms_estimate,
        header,
        snippet,
        size,
    }
}

fn load_pdf_preview(path: &Path, size: u64) -> Option<PreviewContent> {
    use std::sync::atomic::{AtomicU64, Ordering};
    static PDF_SEQ: AtomicU64 = AtomicU64::new(0);
    let seq = PDF_SEQ.fetch_add(1, Ordering::Relaxed);
    let tmp_base = std::env::temp_dir().join(format!("agyfiles_pdf_{}_{}", std::process::id(), seq));
    let status = Command::new("pdftoppm")
        .args(["-png", "-f", "1", "-l", "1", "-r", "120", "-singlefile"])
        .arg(path)
        .arg(&tmp_base)
        .status()
        .ok()?;
    let png_path = tmp_base.with_extension("png");
    if status.success() && png_path.exists() {
        let img = image::open(&png_path).ok()?;
        let _ = fs::remove_file(&png_path);
        let thumb = img.thumbnail(600, 800);
        let rgba_img = thumb.to_rgba8();
        let (w, h) = rgba_img.dimensions();
        return Some(PreviewContent::Image {
            width: w as usize,
            height: h as usize,
            rgba: rgba_img.into_raw(),
            size,
        });
    }
    let _ = fs::remove_file(&png_path);

    // Fallback to pdftotext if pdftoppm is unavailable
    let out = Command::new("pdftotext").arg(path).arg("-").output().ok()?;
    if out.status.success() {
        let mut text = String::from_utf8_lossy(&out.stdout).to_string();
        let truncated = text.len() > MAX_TEXT_BYTES;
        if truncated {
            let mut end = MAX_TEXT_BYTES;
            while end > 0 && !text.is_char_boundary(end) {
                end -= 1;
            }
            text.truncate(end);
        }
        return Some(PreviewContent::Text {
            path: path.to_path_buf(),
            content: text,
            truncated,
            size,
        });
    }
    None
}

fn load_archive_preview(path: &Path, ext: &str, size: u64) -> Option<PreviewContent> {
    let out = if ext == "zip" {
        Command::new("unzip").arg("-l").arg(path).output().ok()?
    } else {
        Command::new("tar").arg("-tf").arg(path).output().ok()?
    };
    if !out.status.success() {
        return None;
    }
    let text = String::from_utf8_lossy(&out.stdout);
    let lines: Vec<&str> = text.lines().take(60).collect();
    let truncated = text.lines().count() > 60;
    Some(PreviewContent::Text {
        path: path.to_path_buf(),
        content: lines.join("\n"),
        truncated,
        size,
    })
}
