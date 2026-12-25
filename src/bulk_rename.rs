#![cfg_attr(not(feature = "egui-ui"), allow(dead_code))]
use regex::{Regex, RegexBuilder};
use std::collections::{HashMap, HashSet};
use std::fs;
use std::path::{Path, PathBuf};

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum BulkRenameMode {
    FindReplace {
        find: String,
        replace: String,
        use_regex: bool,
        case_sensitive: bool,
    },
    Template {
        pattern: String,
        start: usize,
        step: usize,
    },
}

#[derive(Debug, Clone)]
pub struct RenamePlanItem {
    pub src: PathBuf,
    pub old_name: String,
    pub new_name: String,
    pub dst: PathBuf,
    pub error: Option<String>,
}

pub fn validate_filename(name: &str) -> Result<(), String> {
    if name.trim().is_empty() {
        return Err("Filename cannot be empty".into());
    }
    if name == "." || name == ".." {
        return Err("Filename cannot be '.' or '..'".into());
    }
    if name.contains('/') || name.contains('\\') || name.contains('\0') {
        return Err("Filename cannot contain path separators or NUL".into());
    }
    Ok(())
}

fn apply_template(pattern: &str, old_name: &str, num: usize) -> String {
    let (stem, ext) = match old_name.rsplit_once('.') {
        Some((s, e)) if !s.is_empty() => (s, e),
        _ => (old_name, ""),
    };

    let mut out = pattern.replace("{name}", stem).replace("{ext}", ext);

    // Replace runs of '#' with zero-padded sequence number
    let mut result = String::with_capacity(out.len() + 8);
    let chars: Vec<char> = out.chars().collect();
    let mut i = 0;
    let mut replaced_hash = false;
    while i < chars.len() {
        if chars[i] == '#' {
            let mut count = 0;
            while i < chars.len() && chars[i] == '#' {
                count += 1;
                i += 1;
            }
            result.push_str(&format!("{:0width$}", num, width = count));
            replaced_hash = true;
        } else {
            result.push(chars[i]);
            i += 1;
        }
    }
    out = result;
    if !replaced_hash && out == pattern && !pattern.contains("{name}") {
        // If user didn't include # or {name}, append _num
        if ext.is_empty() {
            format!("{}_{}", out, num)
        } else {
            format!("{}_{}.{}", out, num, ext)
        }
    } else {
        out
    }
}

pub fn build_rename_plan(
    paths: &[PathBuf],
    mode: &BulkRenameMode,
) -> Result<Vec<RenamePlanItem>, String> {
    let compiled_regex: Option<Regex> = match mode {
        BulkRenameMode::FindReplace {
            find,
            use_regex: true,
            case_sensitive,
            ..
        } if !find.is_empty() => {
            let re = RegexBuilder::new(find)
                .case_insensitive(!*case_sensitive)
                .build()
                .map_err(|e| format!("Invalid regex: {}", e))?;
            Some(re)
        }
        _ => None,
    };

    let src_set: HashSet<PathBuf> = paths.iter().cloned().collect();
    let mut items = Vec::with_capacity(paths.len());

    for (idx, src) in paths.iter().enumerate() {
        let old_name = src
            .file_name()
            .map(|n| n.to_string_lossy().to_string())
            .unwrap_or_default();
        let new_name = match mode {
            BulkRenameMode::FindReplace {
                find,
                replace,
                use_regex,
                case_sensitive,
            } => {
                if find.is_empty() {
                    old_name.clone()
                } else if *use_regex {
                    compiled_regex
                        .as_ref()
                        .map(|re| re.replace_all(&old_name, replace.as_str()).to_string())
                        .unwrap_or_else(|| old_name.clone())
                } else if *case_sensitive {
                    old_name.replace(find.as_str(), replace.as_str())
                } else {
                    let re = RegexBuilder::new(&regex::escape(find))
                        .case_insensitive(true)
                        .build()
                        .map_err(|e| format!("Regex error: {}", e))?;
                    re.replace_all(&old_name, regex::NoExpand(replace.as_str()))
                        .to_string()
                }
            }
            BulkRenameMode::Template {
                pattern,
                start,
                step,
            } => {
                let num = start.saturating_add(idx.saturating_mul(*step));
                apply_template(pattern, &old_name, num)
            }
        };

        let parent = src.parent().unwrap_or_else(|| Path::new("."));
        let dst = parent.join(&new_name);
        let error = validate_filename(&new_name).err();

        items.push(RenamePlanItem {
            src: src.clone(),
            old_name,
            new_name,
            dst,
            error,
        });
    }

    // Check duplicate targets within the batch
    let mut dst_counts: HashMap<PathBuf, usize> = HashMap::new();
    for item in &items {
        *dst_counts.entry(item.dst.clone()).or_insert(0) += 1;
    }

    for item in &mut items {
        if item.error.is_some() {
            continue;
        }
        if dst_counts.get(&item.dst).copied().unwrap_or(0) > 1 {
            item.error = Some("Duplicate target filename in batch".into());
            continue;
        }
        if item.dst != item.src && item.dst.exists() && !src_set.contains(&item.dst) {
            item.error = Some("Target already exists on disk".into());
        }
    }

    Ok(items)
}

pub fn execute_rename_plan(plan: &[RenamePlanItem]) -> Result<usize, String> {
    if let Some(bad) = plan.iter().find(|i| i.error.is_some()) {
        return Err(format!(
            "Cannot apply: '{}' — {}",
            bad.old_name,
            bad.error.as_deref().unwrap_or("invalid")
        ));
    }

    let to_rename: Vec<&RenamePlanItem> = plan.iter().filter(|i| i.src != i.dst).collect();
    if to_rename.is_empty() {
        return Ok(0);
    }

    // Two-phase staging to safely handle cyclic/chain renames (e.g. a->b, b->a)
    let pid = std::process::id();
    let mut staged: Vec<(PathBuf, PathBuf, PathBuf)> = Vec::with_capacity(to_rename.len());

    for (idx, item) in to_rename.iter().enumerate() {
        let parent = item.src.parent().unwrap_or_else(|| Path::new("."));
        let tmp = parent.join(format!(".agyfiles_rename_{}_{}", pid, idx));
        if let Err(e) = fs::rename(&item.src, &tmp) {
            // Rollback already-staged files
            for (orig, stg, _) in staged.into_iter().rev() {
                let _ = fs::rename(&stg, &orig);
            }
            return Err(format!("Failed to stage '{}': {}", item.old_name, e));
        }
        staged.push((item.src.clone(), tmp, item.dst.clone()));
    }

    let mut completed: Vec<(PathBuf, PathBuf)> = Vec::new();
    for (orig, tmp, dst) in &staged {
        if let Err(e) = fs::rename(tmp, dst) {
            // Rollback completed and remaining staged files
            for (c_orig, c_dst) in completed.into_iter().rev() {
                let _ = fs::rename(&c_dst, &c_orig);
            }
            for (s_orig, s_tmp, _) in staged.iter().rev() {
                if s_tmp.exists() {
                    let _ = fs::rename(s_tmp, s_orig);
                }
            }
            return Err(format!(
                "Failed to rename '{}' -> '{}': {}",
                orig.display(),
                dst.display(),
                e
            ));
        }
        completed.push((orig.clone(), dst.clone()));
    }

    Ok(completed.len())
}

pub fn prepare_editor_rename_file(paths: &[PathBuf]) -> Result<PathBuf, String> {
    let tmp = std::env::temp_dir().join(format!("agyfiles_bulk_rename_{}.txt", std::process::id()));
    let lines: Vec<String> = paths
        .iter()
        .map(|p| {
            p.file_name()
                .map(|n| n.to_string_lossy().to_string())
                .unwrap_or_default()
        })
        .collect();
    fs::write(&tmp, lines.join("\n") + "\n")
        .map_err(|e| format!("Failed to write temp rename file: {}", e))?;
    Ok(tmp)
}

pub fn parse_editor_rename_file(
    paths: &[PathBuf],
    list_file: &Path,
) -> Result<Vec<RenamePlanItem>, String> {
    let raw = fs::read_to_string(list_file)
        .map_err(|e| format!("Failed to read rename file: {}", e))?;
    let new_names: Vec<String> = raw.lines().map(|l| l.to_string()).collect();
    if new_names.len() != paths.len() {
        return Err(format!(
            "Line count mismatch: expected {} lines, got {}",
            paths.len(),
            new_names.len()
        ));
    }

    let src_set: HashSet<PathBuf> = paths.iter().cloned().collect();
    let mut items = Vec::with_capacity(paths.len());
    for (src, new_name) in paths.iter().zip(new_names.into_iter()) {
        let old_name = src
            .file_name()
            .map(|n| n.to_string_lossy().to_string())
            .unwrap_or_default();
        let parent = src.parent().unwrap_or_else(|| Path::new("."));
        let dst = parent.join(&new_name);
        let error = validate_filename(&new_name).err();
        items.push(RenamePlanItem {
            src: src.clone(),
            old_name,
            new_name,
            dst,
            error,
        });
    }

    let mut dst_counts: HashMap<PathBuf, usize> = HashMap::new();
    for item in &items {
        *dst_counts.entry(item.dst.clone()).or_insert(0) += 1;
    }
    for item in &mut items {
        if item.error.is_some() {
            continue;
        }
        if dst_counts.get(&item.dst).copied().unwrap_or(0) > 1 {
            item.error = Some("Duplicate target filename in batch".into());
        } else if item.dst != item.src && item.dst.exists() && !src_set.contains(&item.dst) {
            item.error = Some("Target already exists on disk".into());
        }
    }
    Ok(items)
}

/// Parse and validate edited rename lines against original filenames.
pub fn parse_editor_rename_lines(
    originals: &[String],
    edited_lines: &[String],
) -> Result<Vec<(String, String)>, String> {
    if originals.len() != edited_lines.len() {
        return Err(format!(
            "Line count mismatch: expected {} lines, got {}",
            originals.len(),
            edited_lines.len()
        ));
    }

    let mut seen_targets = HashSet::with_capacity(edited_lines.len());
    let mut pairs = Vec::with_capacity(originals.len());

    for (orig, new_name) in originals.iter().zip(edited_lines.iter()) {
        validate_filename(new_name)?;
        if !seen_targets.insert(new_name.as_str()) {
            return Err(format!("Duplicate target filename: {}", new_name));
        }
        pairs.push((orig.clone(), new_name.clone()));
    }

    Ok(pairs)
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::{SystemTime, UNIX_EPOCH};

    fn make_temp_dir(tag: &str) -> PathBuf {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let dir = std::env::temp_dir().join(format!("agyfiles_br_{}_{}", tag, nanos));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn test_validate_filename() {
        assert!(validate_filename("hello.txt").is_ok());
        assert!(validate_filename("").is_err());
        assert!(validate_filename("   ").is_err());
        assert!(validate_filename(".").is_err());
        assert!(validate_filename("..").is_err());
        assert!(validate_filename("a/b.txt").is_err());
        assert!(validate_filename("a\\b.txt").is_err());
    }

    #[test]
    fn test_regex_and_template_plan() {
        let dir = make_temp_dir("regex");
        let p1 = dir.join("run_01.out");
        let p2 = dir.join("run_02.out");
        fs::write(&p1, "1").unwrap();
        fs::write(&p2, "2").unwrap();

        let plan = build_rename_plan(
            &[p1.clone(), p2.clone()],
            &BulkRenameMode::FindReplace {
                find: r"run_(\d+)".into(),
                replace: "opt_$1".into(),
                use_regex: true,
                case_sensitive: true,
            },
        )
        .unwrap();
        assert_eq!(plan[0].new_name, "opt_01.out");
        assert_eq!(plan[1].new_name, "opt_02.out");
        assert!(plan.iter().all(|i| i.error.is_none()));

        let tpl = build_rename_plan(
            &[p1, p2],
            &BulkRenameMode::Template {
                pattern: "frame_###.{ext}".into(),
                start: 1,
                step: 1,
            },
        )
        .unwrap();
        assert_eq!(tpl[0].new_name, "frame_001.out");
        assert_eq!(tpl[1].new_name, "frame_002.out");
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn test_collision_and_cyclic_rename() {
        let dir = make_temp_dir("cyclic");
        let a = dir.join("a.txt");
        let b = dir.join("b.txt");
        fs::write(&a, "A").unwrap();
        fs::write(&b, "B").unwrap();

        // Cyclic swap: a.txt -> b.txt, b.txt -> a.txt
        let plan = vec![
            RenamePlanItem {
                src: a.clone(),
                old_name: "a.txt".into(),
                new_name: "b.txt".into(),
                dst: b.clone(),
                error: None,
            },
            RenamePlanItem {
                src: b.clone(),
                old_name: "b.txt".into(),
                new_name: "a.txt".into(),
                dst: a.clone(),
                error: None,
            },
        ];
        let count = execute_rename_plan(&plan).unwrap();
        assert_eq!(count, 2);
        assert_eq!(fs::read_to_string(&a).unwrap(), "B");
        assert_eq!(fs::read_to_string(&b).unwrap(), "A");

        // Duplicate target detection
        let dup = build_rename_plan(
            &[a.clone(), b.clone()],
            &BulkRenameMode::Template {
                pattern: "same.txt".into(),
                start: 1,
                step: 1,
            },
        )
        .unwrap();
        assert!(dup[0].error.is_none()); // "same_1.txt" vs "same_2.txt" when no #
        let dup2 = build_rename_plan(
            &[a, b],
            &BulkRenameMode::FindReplace {
                find: "a.txt".into(),
                replace: "b.txt".into(),
                use_regex: false,
                case_sensitive: true,
            },
        )
        .unwrap();
        assert!(dup2.iter().any(|i| i.error.is_some()));

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn test_editor_rename_roundtrip() {
        let dir = make_temp_dir("editor");
        let a = dir.join("one.txt");
        let b = dir.join("two.txt");
        fs::write(&a, "1").unwrap();
        fs::write(&b, "2").unwrap();

        let tmp = prepare_editor_rename_file(&[a.clone(), b.clone()]).unwrap();
        fs::write(&tmp, "uno.txt\ndos.txt\n").unwrap();
        let plan = parse_editor_rename_file(&[a, b], &tmp).unwrap();
        assert_eq!(plan[0].new_name, "uno.txt");
        assert_eq!(plan[1].new_name, "dos.txt");
        assert!(plan.iter().all(|i| i.error.is_none()));
        let _ = fs::remove_file(&tmp);
        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn test_parse_editor_rename_lines_valid_and_safeguards() {
        let originals = vec!["a.txt".to_string(), "b.txt".to_string()];

        // Valid rename
        let valid = vec!["x.txt".to_string(), "y.txt".to_string()];
        let parsed = parse_editor_rename_lines(&originals, &valid).unwrap();
        assert_eq!(
            parsed,
            vec![
                ("a.txt".to_string(), "x.txt".to_string()),
                ("b.txt".to_string(), "y.txt".to_string()),
            ]
        );

        // Line count mismatch
        let mismatch = vec!["x.txt".to_string()];
        assert!(parse_editor_rename_lines(&originals, &mismatch).is_err());

        // Empty name
        let empty = vec!["".to_string(), "y.txt".to_string()];
        assert!(parse_editor_rename_lines(&originals, &empty).is_err());

        // Path separators
        let slash = vec!["dir/x.txt".to_string(), "y.txt".to_string()];
        assert!(parse_editor_rename_lines(&originals, &slash).is_err());
        let backslash = vec!["dir\\x.txt".to_string(), "y.txt".to_string()];
        assert!(parse_editor_rename_lines(&originals, &backslash).is_err());

        // Duplicate targets
        let dup = vec!["same.txt".to_string(), "same.txt".to_string()];
        assert!(parse_editor_rename_lines(&originals, &dup).is_err());
    }
}
