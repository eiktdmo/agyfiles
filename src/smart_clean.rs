use std::fs;
use std::path::{Path, PathBuf};

#[derive(Debug, Clone)]
pub struct CleanCandidate {
    pub path: PathBuf,
    pub rel_path: String,
    pub reason: String,
    pub size: u64,
    pub is_dir: bool,
    pub selected: bool,
}

pub fn scan_smart_clean(root: &Path, patterns: &[String]) -> Vec<CleanCandidate> {
    let mut results = Vec::new();
    scan_dir(root, root, patterns, 0, 5, &mut results);
    results.sort_by(|a, b| b.size.cmp(&a.size));
    results
}

fn scan_dir(
    root: &Path,
    dir: &Path,
    patterns: &[String],
    depth: usize,
    max_depth: usize,
    out: &mut Vec<CleanCandidate>,
) {
    if depth > max_depth {
        return;
    }
    let Ok(rd) = fs::read_dir(dir) else {
        return;
    };

    for entry in rd.flatten() {
        let path = entry.path();
        let name = entry.file_name().to_string_lossy().to_string();
        if name == ".git" {
            continue;
        }
        let Ok(meta) = entry.metadata() else {
            continue;
        };
        let is_dir = meta.is_dir();

        if let Some(reason) = matches_pattern(&name, patterns) {
            let size = if is_dir {
                dir_size(&path)
            } else {
                meta.len()
            };
            let rel_path = path
                .strip_prefix(root)
                .unwrap_or(&path)
                .to_string_lossy()
                .to_string();
            out.push(CleanCandidate {
                path,
                rel_path,
                reason,
                size,
                is_dir,
                selected: true,
            });
            continue;
        }

        if is_dir {
            if is_empty_dir(&path) {
                let rel_path = path
                    .strip_prefix(root)
                    .unwrap_or(&path)
                    .to_string_lossy()
                    .to_string();
                out.push(CleanCandidate {
                    path,
                    rel_path,
                    reason: "Empty folder".into(),
                    size: 0,
                    is_dir: true,
                    selected: true,
                });
            } else {
                scan_dir(root, &path, patterns, depth + 1, max_depth, out);
            }
        }
    }
}

fn matches_pattern(name: &str, patterns: &[String]) -> Option<String> {
    for pat in patterns {
        let p = pat.trim();
        if p.is_empty() {
            continue;
        }
        if let Some(suffix) = p.strip_prefix('*') {
            if name.ends_with(suffix) {
                return Some(format!("Matches {}", p));
            }
        } else if name == p {
            return Some(format!("Matches {}", p));
        }
    }
    None
}

fn is_empty_dir(path: &Path) -> bool {
    fs::read_dir(path)
        .map(|mut rd| rd.next().is_none())
        .unwrap_or(false)
}

fn dir_size(dir: &Path) -> u64 {
    let mut total = 0u64;
    let mut stack = vec![dir.to_path_buf()];
    while let Some(cur) = stack.pop() {
        let Ok(rd) = fs::read_dir(&cur) else {
            continue;
        };
        for e in rd.flatten() {
            if let Ok(m) = e.metadata() {
                if m.is_dir() {
                    stack.push(e.path());
                } else {
                    total += m.len();
                }
            }
        }
    }
    total
}
