use ignore::WalkBuilder;
use std::path::{Path, PathBuf};

#[derive(Debug, Clone)]
pub struct SearchHit {
    pub path: PathBuf,
    pub rel_path: String,
    pub is_dir: bool,
}

/// Fast fuzzy-subsequence scorer. Returns `Some(score)` if all characters of `query`
/// appear in `candidate` in order (case-insensitive), with higher scores for
/// exact, prefix, substring, boundary, and consecutive matches.
pub fn fuzzy_score(query: &str, candidate: &str) -> Option<usize> {
    let q = query.trim().to_lowercase();
    if q.is_empty() {
        return Some(0);
    }
    let c_lower = candidate.to_lowercase();
    let q_chars: Vec<char> = q.chars().collect();
    let c_chars: Vec<char> = c_lower.chars().collect();

    let mut qi = 0;
    let mut score: usize = 0;
    let mut prev_match_idx: Option<usize> = None;

    for (ci, &ch) in c_chars.iter().enumerate() {
        if qi < q_chars.len() && ch == q_chars[qi] {
            score += 10;
            if let Some(prev) = prev_match_idx {
                if ci == prev + 1 {
                    score += 15;
                }
            }
            if ci == 0
                || matches!(
                    c_chars[ci - 1],
                    '/' | '\\' | '_' | '-' | '.' | ' '
                )
            {
                score += 20;
            }
            prev_match_idx = Some(ci);
            qi += 1;
        }
    }

    if qi < q_chars.len() {
        return None;
    }

    if c_lower == q {
        score += 1000;
    } else if c_lower.starts_with(&q) {
        score += 500;
    } else if c_lower.contains(&q) {
        score += 200;
    }

    // Prefer shorter candidates when scores are otherwise tied.
    let len_bonus = 100usize.saturating_sub(c_chars.len());
    Some(score + len_bonus)
}

pub fn recursive_search(
    root: &Path,
    query: &str,
    show_hidden: bool,
    respect_gitignore: bool,
    max_results: usize,
) -> Vec<SearchHit> {
    let q = query.trim().to_lowercase();
    if q.is_empty() || max_results == 0 {
        return Vec::new();
    }

    let mut builder = WalkBuilder::new(root);
    builder
        .hidden(!show_hidden)
        .follow_links(false)
        .git_ignore(respect_gitignore)
        .git_global(respect_gitignore)
        .git_exclude(respect_gitignore)
        .max_depth(Some(10));

    let mut scored_hits: Vec<(usize, SearchHit)> = Vec::new();
    let collect_cap = max_results.saturating_mul(20).max(200);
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
        if let Some(score) = fuzzy_score(&q, &rel) {
            let is_dir = entry.metadata().ok().map(|m| m.is_dir()).unwrap_or(false);
            scored_hits.push((
                score,
                SearchHit {
                    path: path.to_path_buf(),
                    rel_path: rel,
                    is_dir,
                },
            ));
            if scored_hits.len() >= collect_cap {
                break;
            }
        }
    }

    scored_hits.sort_by(|(sa, a), (sb, b)| {
        sb.cmp(sa)
            .then_with(|| b.is_dir.cmp(&a.is_dir))
            .then_with(|| a.rel_path.len().cmp(&b.rel_path.len()))
    });
    scored_hits
        .into_iter()
        .take(max_results)
        .map(|(_, hit)| hit)
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn empty_or_zero_max_returns_empty() {
        let root = Path::new(".");
        assert!(recursive_search(root, "", false, true, 10).is_empty());
        assert!(recursive_search(root, "src", false, true, 0).is_empty());
    }

    #[test]
    fn fuzzy_score_ranks_exact_prefix_substring_and_fuzzy() {
        let exact = fuzzy_score("main.rs", "main.rs").unwrap();
        let prefix = fuzzy_score("main", "main.rs").unwrap();
        let substr = fuzzy_score("main", "src/main.rs").unwrap();
        let fuzzy = fuzzy_score("mrs", "main.rs").unwrap();

        assert!(exact > prefix);
        assert!(prefix > substr);
        assert!(substr > fuzzy);
        assert_eq!(fuzzy_score("xyz", "main.rs"), None);
    }

    #[test]
    fn fuzzy_score_is_case_insensitive() {
        assert!(fuzzy_score("MAIN", "src/main.rs").is_some());
        assert_eq!(
            fuzzy_score("Main.rs", "main.rs"),
            fuzzy_score("main.rs", "main.rs")
        );
    }
}
