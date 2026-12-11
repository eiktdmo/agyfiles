use crate::fs_ops::FileEntry;
use std::path::PathBuf;

pub fn matches_glob(pattern: &str, name: &str) -> bool {
    let pat = pattern.trim();
    if pat.is_empty() {
        return false;
    }
    pat.split(',')
        .map(|p| p.trim())
        .filter(|p| !p.is_empty())
        .any(|sub| glob_match_ci(sub, name))
}

fn glob_match_ci(pattern: &str, text: &str) -> bool {
    let p: Vec<char> = pattern.to_lowercase().chars().collect();
    let t: Vec<char> = text.to_lowercase().chars().collect();
    let (mut pi, mut ti) = (0usize, 0usize);
    let (mut star_pi, mut star_ti) = (None, 0usize);

    while ti < t.len() {
        if pi < p.len() && (p[pi] == '?' || p[pi] == t[ti]) {
            pi += 1;
            ti += 1;
        } else if pi < p.len() && p[pi] == '*' {
            star_pi = Some(pi);
            star_ti = ti;
            pi += 1;
        } else if let Some(sp) = star_pi {
            pi = sp + 1;
            star_ti += 1;
            ti = star_ti;
        } else {
            return false;
        }
    }
    while pi < p.len() && p[pi] == '*' {
        pi += 1;
    }
    pi == p.len()
}

pub fn select_matching(entries: &[FileEntry], pattern: &str) -> Vec<PathBuf> {
    entries
        .iter()
        .filter(|e| matches_glob(pattern, &e.name))
        .map(|e| e.path.clone())
        .collect()
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_glob_matching() {
        assert!(matches_glob("*.rs", "main.RS"));
        assert!(matches_glob("*.out, *.log", "calc.log"));
        assert!(matches_glob("frame_??.xyz", "frame_01.xyz"));
        assert!(!matches_glob("frame_??.xyz", "frame_1.xyz"));
        assert!(!matches_glob("", "anything.txt"));
    }
}
