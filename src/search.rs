use ignore::WalkBuilder;
use std::path::{Path, PathBuf};

#[derive(Debug, Clone)]
pub struct SearchHit {
    pub path: PathBuf,
    pub rel_path: String,
    pub is_dir: bool,
}

pub fn recursive_search(
    root: &Path,
    query: &str,
    show_hidden: bool,
    respect_gitignore: bool,
    max_results: usize,
) -> Vec<SearchHit> {
    let q = query.trim().to_lowercase();
    if q.is_empty() {
        return Vec::new();
    }

    let mut builder = WalkBuilder::new(root);
    builder
        .hidden(!show_hidden)
        .git_ignore(respect_gitignore)
        .git_global(respect_gitignore)
        .git_exclude(respect_gitignore)
        .max_depth(Some(10));

    let mut hits = Vec::new();
    for entry in builder.build().flatten() {
        if entry.depth() == 0 {
            continue;
        }
        let path = entry.path();
        let rel = path
            .strip_prefix(root)
            .unwrap_or(path)
            .to_string_lossy()
            .to_string();
        if rel.to_lowercase().contains(&q) {
            let is_dir = entry.metadata().ok().map(|m| m.is_dir()).unwrap_or(false);
            hits.push(SearchHit {
                path: path.to_path_buf(),
                rel_path: rel,
                is_dir,
            });
            if hits.len() >= max_results {
                break;
            }
        }
    }

    hits.sort_by(|a, b| {
        b.is_dir
            .cmp(&a.is_dir)
            .then_with(|| a.rel_path.len().cmp(&b.rel_path.len()))
    });
    hits
}
