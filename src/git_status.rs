use std::collections::HashMap;
use std::path::{Path, PathBuf};
use std::process::Command;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum GitFileState {
    Modified,
    Added,
    Untracked,
    Deleted,
    Renamed,
    Conflict,
}

impl GitFileState {
    pub fn badge(self) -> &'static str {
        match self {
            GitFileState::Modified => "M",
            GitFileState::Added => "A",
            GitFileState::Untracked => "?",
            GitFileState::Deleted => "D",
            GitFileState::Renamed => "R",
            GitFileState::Conflict => "!",
        }
    }
}

#[derive(Debug, Clone)]
pub struct GitDirInfo {
    #[allow(dead_code)]
    pub repo_root: PathBuf,
    pub branch: String,
    pub statuses: HashMap<PathBuf, GitFileState>,
}

/// Safeguard: avoid running `git status` on slow SSHFS/FTP/GVFS network mounts.
pub fn is_remote_mount(dir: &Path) -> bool {
    let s = dir.to_string_lossy();
    s.contains("/agyfiles_mounts/")
        || (s.starts_with("/run/user/") && s.contains("/gvfs/"))
}

pub fn parse_porcelain(repo_root: &Path, output: &str) -> HashMap<PathBuf, GitFileState> {
    let mut map = HashMap::new();
    for line in output.lines() {
        if line.len() < 4 {
            continue;
        }
        let code = &line[..2];
        let rest = line[3..].trim();
        let rel = if let Some((_, new_path)) = rest.split_once(" -> ") {
            new_path.trim()
        } else {
            rest
        };
        let rel = rel.trim_matches('"');
        let full = repo_root.join(rel);

        let state = match code {
            "??" => GitFileState::Untracked,
            "UU" | "AA" | "DD" | "AU" | "UA" | "DU" | "UD" => GitFileState::Conflict,
            c if c.contains('R') => GitFileState::Renamed,
            c if c.contains('A') => GitFileState::Added,
            c if c.contains('D') => GitFileState::Deleted,
            c if c.contains('M') => GitFileState::Modified,
            _ => continue,
        };
        map.insert(full, state);
    }
    map
}

pub fn query_git_dir(dir: &Path) -> Option<GitDirInfo> {
    if is_remote_mount(dir) || !dir.exists() {
        return None;
    }

    let top = Command::new("git")
        .arg("-C")
        .arg(dir)
        .args(["rev-parse", "--show-toplevel"])
        .output()
        .ok()?;
    if !top.status.success() {
        return None;
    }
    let repo_root = PathBuf::from(String::from_utf8_lossy(&top.stdout).trim());

    let br = Command::new("git")
        .arg("-C")
        .arg(dir)
        .args(["rev-parse", "--abbrev-ref", "HEAD"])
        .output()
        .ok()?;
    let branch = if br.status.success() {
        String::from_utf8_lossy(&br.stdout).trim().to_string()
    } else {
        "HEAD".into()
    };

    let st = Command::new("git")
        .arg("-C")
        .arg(&repo_root)
        .args(["status", "--porcelain=v1", "-uall"])
        .output()
        .ok()?;
    let statuses = if st.status.success() {
        parse_porcelain(&repo_root, &String::from_utf8_lossy(&st.stdout))
    } else {
        HashMap::new()
    };

    Some(GitDirInfo {
        repo_root,
        branch,
        statuses,
    })
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;
    use std::time::{SystemTime, UNIX_EPOCH};

    #[test]
    fn test_is_remote_mount() {
        assert!(is_remote_mount(Path::new("/home/u/.cache/agyfiles_mounts/work")));
        assert!(is_remote_mount(Path::new("/run/user/1000/gvfs/sftp:host=x")));
        assert!(!is_remote_mount(Path::new("/home/u/Programs/agyfiles")));
    }

    #[test]
    fn test_parse_porcelain() {
        let root = Path::new("/tmp/repo");
        let sample = " M src/main.rs\n?? new.txt\nA  added.rs\nD  old.rs\nR  a.txt -> b.txt\nUU conflict.rs\n";
        let map = parse_porcelain(root, sample);
        assert_eq!(map.get(&root.join("src/main.rs")), Some(&GitFileState::Modified));
        assert_eq!(map.get(&root.join("new.txt")), Some(&GitFileState::Untracked));
        assert_eq!(map.get(&root.join("added.rs")), Some(&GitFileState::Added));
        assert_eq!(map.get(&root.join("old.rs")), Some(&GitFileState::Deleted));
        assert_eq!(map.get(&root.join("b.txt")), Some(&GitFileState::Renamed));
        assert_eq!(map.get(&root.join("conflict.rs")), Some(&GitFileState::Conflict));
    }

    #[test]
    fn test_non_git_dir_returns_none() {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let dir = std::env::temp_dir().join(format!("agyfiles_nongit_{}", nanos));
        fs::create_dir_all(&dir).unwrap();
        assert!(query_git_dir(&dir).is_none());
        let _ = fs::remove_dir_all(&dir);
    }
}
