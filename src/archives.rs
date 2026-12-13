use std::path::Path;
use std::process::Command;

pub fn is_archive(path: &Path) -> bool {
    let name = path
        .file_name()
        .and_then(|n| n.to_str())
        .unwrap_or("")
        .to_lowercase();
    [".zip", ".tar.gz", ".tgz", ".tar.xz", ".tar.bz2", ".tar", ".7z"]
        .iter()
        .any(|ext| name.ends_with(ext))
}

pub fn list_archive(path: &Path) -> Result<Vec<String>, String> {
    let name = path.to_string_lossy().to_lowercase();
    let out = if name.ends_with(".zip") {
        Command::new("unzip").arg("-l").arg(path).output()
    } else if name.ends_with(".7z") {
        Command::new("7z").arg("l").arg(path).output()
    } else {
        Command::new("tar").arg("-tf").arg(path).output()
    }
    .map_err(|e| format!("Archive tool unavailable: {e}"))?;

    if !out.status.success() {
        return Err(String::from_utf8_lossy(&out.stderr).trim().to_string());
    }
    Ok(String::from_utf8_lossy(&out.stdout)
        .lines()
        .take(200)
        .map(|s| s.to_string())
        .collect())
}

pub fn extract_here(path: &Path) -> Result<(), String> {
    let parent = path.parent().unwrap_or_else(|| Path::new("."));
    let name = path.to_string_lossy().to_lowercase();
    let out = if name.ends_with(".zip") {
        Command::new("unzip").arg("-o").arg(path).arg("-d").arg(parent).output()
    } else if name.ends_with(".7z") {
        Command::new("7z").arg("x").arg("-y").arg(format!("-o{}", parent.display())).arg(path).output()
    } else {
        Command::new("tar").arg("-xf").arg(path).arg("-C").arg(parent).output()
    }
    .map_err(|e| format!("Archive tool unavailable: {e}"))?;

    if !out.status.success() {
        let err = String::from_utf8_lossy(&out.stderr).trim().to_string();
        return Err(if err.is_empty() {
            "Archive extraction failed".into()
        } else {
            format!("Archive extraction failed: {err}")
        });
    }
    Ok(())
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_is_archive() {
        assert!(is_archive(Path::new("bundle.tar.gz")));
        assert!(is_archive(Path::new("data.zip")));
        assert!(!is_archive(Path::new("notes.md")));
    }
}
