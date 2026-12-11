use std::collections::HashSet;
use std::path::PathBuf;
use std::process::Command;

pub fn fuzzy_score(query: &str, candidate: &str) -> Option<i32> {
    let q = query.trim().to_lowercase();
    if q.is_empty() {
        return Some(0);
    }
    let c = candidate.to_lowercase();
    let q_chars: Vec<char> = q.chars().collect();
    let c_chars: Vec<char> = c.chars().collect();

    let mut qi = 0usize;
    let mut score = 0i32;
    let mut consecutive = 0i32;
    let last_slash = c.rfind('/');

    for (ci, &ch) in c_chars.iter().enumerate() {
        if qi < q_chars.len() && ch == q_chars[qi] {
            score += 10 + consecutive * 8;
            if ci == 0 || c_chars.get(ci.wrapping_sub(1)) == Some(&'/') {
                score += 12;
            }
            if last_slash.map(|s| ci > s).unwrap_or(true) {
                score += 20;
            }
            consecutive += 1;
            qi += 1;
        } else {
            consecutive = 0;
        }
    }

    if qi == q_chars.len() {
        Some(score - (c_chars.len() as i32 / 4))
    } else {
        None
    }
}

pub fn query_zoxide_paths() -> Vec<PathBuf> {
    let Ok(out) = Command::new("zoxide").args(["query", "-l"]).output() else {
        return Vec::new();
    };
    if !out.status.success() {
        return Vec::new();
    }
    String::from_utf8_lossy(&out.stdout)
        .lines()
        .map(|l| PathBuf::from(l.trim()))
        .filter(|p| p.is_dir())
        .collect()
}

pub fn merge_and_rank(query: &str, recent: &[PathBuf], zoxide: &[PathBuf]) -> Vec<PathBuf> {
    let mut seen = HashSet::new();
    let mut scored: Vec<(i32, usize, PathBuf)> = Vec::new();

    for (order, p) in recent.iter().chain(zoxide.iter()).enumerate() {
        if !p.is_dir() || !seen.insert(p.clone()) {
            continue;
        }
        let s = p.to_string_lossy();
        if let Some(sc) = fuzzy_score(query, &s) {
            scored.push((sc, order, p.clone()));
        }
    }

    if !query.trim().is_empty() {
        scored.sort_by(|a, b| b.0.cmp(&a.0).then_with(|| a.1.cmp(&b.1)));
    }
    scored.into_iter().take(50).map(|(_, _, p)| p).collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_fuzzy_score_and_ranking() {
        let s_base = fuzzy_score("agy", "/home/user/Programs/agyfiles").unwrap();
        let s_sub = fuzzy_score("agy", "/home/a/g/y/other").unwrap();
        assert!(s_base > s_sub);
        assert!(fuzzy_score("zzz", "/home/user/Programs").is_none());
    }
}
