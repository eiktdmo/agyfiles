use crate::fs_ops::FileEntry;
use std::collections::HashMap;
use std::path::PathBuf;
use std::time::SystemTime;

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SyncDiff {
    OnlyHere,
    NewerHere,
    OlderHere,
    Same,
}

#[derive(Debug, Clone, Default)]
pub struct DirCompareResult {
    pub left_map: HashMap<String, SyncDiff>,
    pub right_map: HashMap<String, SyncDiff>,
    pub only_left: Vec<PathBuf>,
    pub only_right: Vec<PathBuf>,
    pub newer_left: Vec<PathBuf>,
    pub newer_right: Vec<PathBuf>,
}

const MTIME_TOLERANCE_SECS: u64 = 2;

fn mtime_diff_gt(a: Option<SystemTime>, b: Option<SystemTime>) -> Option<bool> {
    let (Some(ta), Some(tb)) = (a, b) else {
        return None;
    };
    if let Ok(d) = ta.duration_since(tb) {
        if d.as_secs() > MTIME_TOLERANCE_SECS {
            return Some(true); // a is newer than b
        }
    } else if let Ok(d) = tb.duration_since(ta) {
        if d.as_secs() > MTIME_TOLERANCE_SECS {
            return Some(false); // b is newer than a
        }
    }
    None // within tolerance
}

pub fn compare_entries(left: &[FileEntry], right: &[FileEntry]) -> DirCompareResult {
    let mut res = DirCompareResult::default();
    let left_by_name: HashMap<&str, &FileEntry> =
        left.iter().map(|e| (e.name.as_str(), e)).collect();
    let right_by_name: HashMap<&str, &FileEntry> =
        right.iter().map(|e| (e.name.as_str(), e)).collect();

    for l in left {
        if let Some(r) = right_by_name.get(l.name.as_str()) {
            if l.is_dir != r.is_dir {
                res.left_map.insert(l.name.clone(), SyncDiff::NewerHere);
                continue;
            }
            if l.is_dir && r.is_dir {
                res.left_map.insert(l.name.clone(), SyncDiff::Same);
                continue;
            }
            match mtime_diff_gt(l.modified, r.modified) {
                Some(true) => {
                    res.left_map.insert(l.name.clone(), SyncDiff::NewerHere);
                    res.newer_left.push(l.path.clone());
                }
                Some(false) => {
                    res.left_map.insert(l.name.clone(), SyncDiff::OlderHere);
                }
                None => {
                    if l.size != r.size {
                        res.left_map.insert(l.name.clone(), SyncDiff::NewerHere);
                        res.newer_left.push(l.path.clone());
                    } else {
                        res.left_map.insert(l.name.clone(), SyncDiff::Same);
                    }
                }
            }
        } else {
            res.left_map.insert(l.name.clone(), SyncDiff::OnlyHere);
            res.only_left.push(l.path.clone());
        }
    }

    for r in right {
        if let Some(l) = left_by_name.get(r.name.as_str()) {
            if l.is_dir != r.is_dir {
                res.right_map.insert(r.name.clone(), SyncDiff::NewerHere);
                continue;
            }
            if r.is_dir && l.is_dir {
                res.right_map.insert(r.name.clone(), SyncDiff::Same);
                continue;
            }
            match mtime_diff_gt(r.modified, l.modified) {
                Some(true) => {
                    res.right_map.insert(r.name.clone(), SyncDiff::NewerHere);
                    res.newer_right.push(r.path.clone());
                }
                Some(false) => {
                    res.right_map.insert(r.name.clone(), SyncDiff::OlderHere);
                }
                None => {
                    if r.size != l.size {
                        res.right_map.insert(r.name.clone(), SyncDiff::NewerHere);
                        res.newer_right.push(r.path.clone());
                    } else {
                        res.right_map.insert(r.name.clone(), SyncDiff::Same);
                    }
                }
            }
        } else {
            res.right_map.insert(r.name.clone(), SyncDiff::OnlyHere);
            res.only_right.push(r.path.clone());
        }
    }

    res
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::Duration;

    fn entry(name: &str, size: u64, modified: SystemTime) -> FileEntry {
        FileEntry {
            name: name.into(),
            path: PathBuf::from(name),
            is_dir: false,
            size,
            modified: Some(modified),
            mode: 0o644,
            extension: "txt".into(),
        }
    }

    #[test]
    fn test_compare_entries() {
        let now = SystemTime::now();
        let older = now - Duration::from_secs(60);
        let left = vec![
            entry("only_l.txt", 10, now),
            entry("shared_same.txt", 10, now),
            entry("newer_l.txt", 10, now),
        ];
        let right = vec![
            entry("only_r.txt", 10, now),
            entry("shared_same.txt", 10, now + Duration::from_secs(1)), // within 2s tolerance
            entry("newer_l.txt", 10, older),
        ];

        let cmp = compare_entries(&left, &right);
        assert_eq!(cmp.left_map.get("only_l.txt"), Some(&SyncDiff::OnlyHere));
        assert_eq!(cmp.right_map.get("only_r.txt"), Some(&SyncDiff::OnlyHere));
        assert_eq!(cmp.left_map.get("shared_same.txt"), Some(&SyncDiff::Same));
        assert_eq!(cmp.left_map.get("newer_l.txt"), Some(&SyncDiff::NewerHere));
        assert_eq!(cmp.right_map.get("newer_l.txt"), Some(&SyncDiff::OlderHere));
    }
}
