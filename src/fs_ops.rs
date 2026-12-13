use crate::config::{AppConfig, DateFormat};
use std::fs;
#[cfg(unix)]
use std::os::unix::fs::PermissionsExt;
use std::path::{Path, PathBuf};
use std::process::Command;
use std::time::{SystemTime, UNIX_EPOCH};

#[derive(Debug, Clone)]
pub struct FileEntry {
    pub name: String,
    pub path: PathBuf,
    pub is_dir: bool,
    pub size: u64,
    pub modified: Option<SystemTime>,
    pub mode: u32,
    pub extension: String,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
pub enum SortBy {
    Name,
    Perms,
    Size,
    Modified,
    Kind,
}

#[derive(Debug, Clone)]
pub struct DeleteWarning {
    pub item_count: usize,
    pub total_bytes: u64,
    pub has_non_empty_dir: bool,
    pub has_git_repo: bool,
    pub sensitive_items: Vec<String>,
}

pub fn read_dir_entries(dir: &Path, show_hidden: bool) -> Result<Vec<FileEntry>, String> {
    let rd = fs::read_dir(dir).map_err(|e| format!("Cannot read {}: {}", dir.display(), e))?;
    let mut entries = Vec::new();
    for item in rd.flatten() {
        let path = item.path();
        let name = item.file_name().to_string_lossy().to_string();
        let is_hidden = name.starts_with('.');
        if !show_hidden && is_hidden {
            continue;
        }
        let meta = fs::metadata(&path).or_else(|_| item.metadata()).ok();
        let is_dir = meta.as_ref().map(|m| m.is_dir()).unwrap_or(false);
        let size = if is_dir {
            0
        } else {
            meta.as_ref().map(|m| m.len()).unwrap_or(0)
        };
        let modified = meta.as_ref().and_then(|m| m.modified().ok());
        #[cfg(unix)]
        let mode = meta.as_ref().map(|m| m.permissions().mode() & 0o777).unwrap_or(0o644);
        #[cfg(not(unix))]
        let mode = meta
            .as_ref()
            .map(|m| if m.permissions().readonly() { 0o444 } else { 0o644 })
            .unwrap_or(0o644);
        let extension = if is_dir {
            String::new()
        } else {
            path.extension()
                .map(|e| e.to_string_lossy().to_lowercase())
                .unwrap_or_default()
        };
        entries.push(FileEntry {
            name,
            path,
            is_dir,
            size,
            modified,
            mode,
            extension,
        });
    }
    Ok(entries)
}

pub fn natural_cmp(a: &str, b: &str) -> std::cmp::Ordering {
    let mut ia = a.chars().peekable();
    let mut ib = b.chars().peekable();
    loop {
        match (ia.peek(), ib.peek()) {
            (None, None) => return std::cmp::Ordering::Equal,
            (None, Some(_)) => return std::cmp::Ordering::Less,
            (Some(_), None) => return std::cmp::Ordering::Greater,
            (Some(&ca), Some(&cb)) if ca.is_ascii_digit() && cb.is_ascii_digit() => {
                let mut na = String::new();
                while let Some(&c) = ia.peek() {
                    if c.is_ascii_digit() {
                        na.push(c);
                        ia.next();
                    } else {
                        break;
                    }
                }
                let mut nb = String::new();
                while let Some(&c) = ib.peek() {
                    if c.is_ascii_digit() {
                        nb.push(c);
                        ib.next();
                    } else {
                        break;
                    }
                }
                let va = na.trim_start_matches('0');
                let vb = nb.trim_start_matches('0');
                let ord = va.len().cmp(&vb.len()).then_with(|| va.cmp(vb));
                if ord != std::cmp::Ordering::Equal {
                    return ord;
                }
            }
            (Some(_), Some(_)) => {
                let ca = ia.next().unwrap().to_lowercase().next().unwrap_or('\0');
                let cb = ib.next().unwrap().to_lowercase().next().unwrap_or('\0');
                if ca != cb {
                    return ca.cmp(&cb);
                }
            }
        }
    }
}

pub fn sort_entries(entries: &mut [FileEntry], sort_by: SortBy, ascending: bool) {
    entries.sort_by(|a, b| {
        // Directories always first (Dolphin / KDE convention)
        match (a.is_dir, b.is_dir) {
            (true, false) => return std::cmp::Ordering::Less,
            (false, true) => return std::cmp::Ordering::Greater,
            _ => {}
        }
        let ord = match sort_by {
            SortBy::Name => natural_cmp(&a.name, &b.name),
            SortBy::Perms => (a.mode & 0o777)
                .cmp(&(b.mode & 0o777))
                .then_with(|| natural_cmp(&a.name, &b.name)),
            SortBy::Size => a
                .size
                .cmp(&b.size)
                .then_with(|| natural_cmp(&a.name, &b.name)),
            SortBy::Modified => a
                .modified
                .cmp(&b.modified)
                .then_with(|| natural_cmp(&a.name, &b.name)),
            SortBy::Kind => a
                .extension
                .cmp(&b.extension)
                .then_with(|| natural_cmp(&a.name, &b.name)),
        };
        if ascending {
            ord
        } else {
            ord.reverse()
        }
    });
}

pub fn list_subdirs(dir: &Path, show_hidden: bool) -> Vec<PathBuf> {
    let Ok(rd) = fs::read_dir(dir) else {
        return Vec::new();
    };
    let mut dirs: Vec<PathBuf> = rd
        .flatten()
        .filter_map(|e| {
            let name = e.file_name().to_string_lossy().to_string();
            if !show_hidden && name.starts_with('.') {
                return None;
            }
            if e.path().is_dir() {
                Some(e.path())
            } else {
                None
            }
        })
        .collect();
    dirs.sort_by(|a, b| {
        a.file_name()
            .unwrap_or_default()
            .to_ascii_lowercase()
            .cmp(&b.file_name().unwrap_or_default().to_ascii_lowercase())
    });
    dirs
}

pub fn resolve_program_label(path: &Path, config: &AppConfig) -> String {
    if path.is_dir() {
        return config.editor_cmd.clone();
    }
    let ext = path
        .extension()
        .map(|e| e.to_string_lossy().to_lowercase())
        .unwrap_or_default();
    if config.mol_extensions.iter().any(|e| e == &ext) {
        return config.mol_cmd.clone();
    }
    if config.editor_extensions.iter().any(|e| e == &ext) {
        return config.editor_cmd.clone();
    }
    "System Default".into()
}

pub fn open_in_adequate_program(path: &Path, config: &AppConfig) -> Result<String, String> {
    let ext = path
        .extension()
        .map(|e| e.to_string_lossy().to_lowercase())
        .unwrap_or_default();

    if !path.is_dir() && config.mol_extensions.iter().any(|e| e == &ext) {
        if Command::new(&config.mol_cmd).arg(path).spawn().is_ok() {
            return Ok(format!("Opened in {}", config.mol_cmd));
        }
    }

    if !path.is_dir() && config.editor_extensions.iter().any(|e| e == &ext) {
        if Command::new(&config.editor_cmd).arg(path).spawn().is_ok() {
            return Ok(format!("Opened in {}", config.editor_cmd));
        }
    }

    open::that(path)
        .map(|_| "Opened with system default".to_string())
        .map_err(|e| format!("Failed to open {}: {}", path.display(), e))
}

pub fn open_in_command(cmd: &str, path: &Path) -> Result<String, String> {
    Command::new(cmd)
        .arg(path)
        .spawn()
        .map(|_| format!("Launched {} on {}", cmd, path.display()))
        .map_err(|e| format!("Failed to launch {}: {}", cmd, e))
}

pub fn launch_in_dir(cmd: &str, dir: &Path) -> Result<String, String> {
    Command::new(cmd)
        .current_dir(dir)
        .spawn()
        .map(|_| format!("Launched {} in {}", cmd, dir.display()))
        .map_err(|e| format!("Failed to launch {}: {}", cmd, e))
}

pub fn launch_external_terminal(config: &AppConfig, dir: &Path) -> Result<String, String> {
    let term = config.terminal_cmd.trim();
    if term == "konsole" {
        if Command::new("konsole")
            .arg("--workdir")
            .arg(dir)
            .spawn()
            .is_ok()
        {
            return Ok(format!("Opened Konsole in {}", dir.display()));
        }
    }
    Command::new(term)
        .current_dir(dir)
        .spawn()
        .map(|_| format!("Opened {} in {}", term, dir.display()))
        .map_err(|e| format!("Failed to launch terminal '{}': {}", term, e))
}

pub fn analyze_delete(paths: &[PathBuf]) -> DeleteWarning {
    let mut total_bytes = 0u64;
    let mut has_non_empty_dir = false;
    let mut has_git_repo = false;
    let mut sensitive_items = Vec::new();
    let home_dir = directories::UserDirs::new().map(|u| u.home_dir().to_path_buf());

    for p in paths {
        if let Some(reason) = check_sensitive_path(p, home_dir.as_deref()) {
            let name = p
                .file_name()
                .map(|n| n.to_string_lossy().to_string())
                .unwrap_or_else(|| p.display().to_string());
            sensitive_items.push(format!("{} ({})", name, reason));
        }
        if p.is_dir() {
            if p.join(".git").exists() {
                has_git_repo = true;
            }
            if let Ok(mut rd) = fs::read_dir(p) {
                if rd.next().is_some() {
                    has_non_empty_dir = true;
                }
            }
            total_bytes += dir_size_quick(p, 500);
        } else if let Ok(m) = fs::metadata(p) {
            total_bytes += m.len();
        }
    }

    DeleteWarning {
        item_count: paths.len(),
        total_bytes,
        has_non_empty_dir,
        has_git_repo,
        sensitive_items,
    }
}

fn check_sensitive_path(path: &Path, home: Option<&Path>) -> Option<&'static str> {
    if let Some(h) = home {
        if path == h {
            return Some("Home directory");
        }
    }
    let s = path.to_string_lossy();
    if matches!(
        s.as_ref(),
        "/" | "/etc" | "/usr" | "/bin" | "/boot" | "/var" | "/home" | "/root"
    ) {
        return Some("System directory");
    }
    let name = path
        .file_name()
        .map(|n| n.to_string_lossy().to_lowercase())
        .unwrap_or_default();
    if matches!(
        name.as_str(),
        ".ssh"
            | ".gnupg"
            | ".config"
            | ".local"
            | ".git"
            | ".bashrc"
            | ".zshrc"
            | ".profile"
            | ".env"
            | "id_rsa"
            | "id_ed25519"
            | "authorized_keys"
            | "known_hosts"
    ) {
        return Some("Critical config / credentials");
    }
    if name.ends_with(".key")
        || name.ends_with(".pem")
        || name.ends_with(".kdbx")
        || name.contains("backup")
        || name.contains("password")
        || name.contains("secret")
        || name.contains("token")
    {
        return Some("Sensitive key / backup / secret");
    }
    None
}

fn dir_size_quick(dir: &Path, max_entries: usize) -> u64 {
    let mut total = 0u64;
    let mut count = 0usize;
    let mut stack = vec![dir.to_path_buf()];
    while let Some(cur) = stack.pop() {
        let Ok(rd) = fs::read_dir(&cur) else {
            continue;
        };
        for e in rd.flatten() {
            count += 1;
            if count > max_entries {
                return total;
            }
            let p = e.path();
            if let Ok(m) = e.metadata() {
                if m.is_dir() {
                    stack.push(p);
                } else {
                    total += m.len();
                }
            }
        }
    }
    total
}

pub fn delete_paths(paths: &[PathBuf], permanent: bool) -> Result<usize, String> {
    let mut removed = 0;
    for p in paths {
        if permanent {
            if p.is_dir() {
                fs::remove_dir_all(p)
                    .map_err(|e| format!("Failed to delete {}: {}", p.display(), e))?;
            } else {
                fs::remove_file(p)
                    .map_err(|e| format!("Failed to delete {}: {}", p.display(), e))?;
            }
        } else {
            trash::delete(p).map_err(|e| format!("Failed to trash {}: {}", p.display(), e))?;
        }
        removed += 1;
    }
    Ok(removed)
}

pub fn restore_trashed_paths(original_paths: &[PathBuf]) -> Result<usize, String> {
    if original_paths.is_empty() {
        return Err("Nothing to restore".into());
    }
    let items = trash::os_limited::list()
        .map_err(|e| format!("Cannot read Trash: {}", e))?;
    let mut to_restore = Vec::new();
    for item in items {
        let orig = item.original_path();
        if original_paths.iter().any(|p| p == &orig) {
            to_restore.push(item);
        }
    }
    if to_restore.is_empty() {
        return Err("Last deleted item(s) no longer found in Trash".into());
    }
    let count = to_restore.len();
    trash::os_limited::restore_all(to_restore)
        .map_err(|e| format!("Restore failed: {}", e))?;
    Ok(count)
}

pub fn create_folder(parent: &Path, name: &str) -> Result<PathBuf, String> {
    let trimmed = name.trim();
    if trimmed.is_empty() || trimmed.contains('/') {
        return Err("Invalid folder name".into());
    }
    let target = parent.join(trimmed);
    fs::create_dir(&target).map_err(|e| format!("Cannot create folder: {}", e))?;
    Ok(target)
}

pub fn rename_item(path: &Path, new_name: &str) -> Result<PathBuf, String> {
    let trimmed = new_name.trim();
    if trimmed.is_empty() || trimmed.contains('/') {
        return Err("Invalid name".into());
    }
    let parent = path.parent().ok_or("Cannot determine parent folder")?;
    let target = parent.join(trimmed);
    fs::rename(path, &target).map_err(|e| format!("Rename failed: {}", e))?;
    Ok(target)
}

pub fn copy_to_dir(src: &Path, dest_dir: &Path) -> Result<PathBuf, String> {
    let name = src.file_name().ok_or("Invalid source name")?;
    let target = dest_dir.join(name);
    if src.is_dir() {
        copy_dir_recursive(src, &target)?;
    } else {
        fs::copy(src, &target).map_err(|e| format!("Copy failed: {}", e))?;
    }
    Ok(target)
}

pub fn copy_dir_recursive(src: &Path, dst: &Path) -> Result<(), String> {
    fs::create_dir_all(dst).map_err(|e| format!("Cannot create dir {}: {}", dst.display(), e))?;
    for entry in fs::read_dir(src).map_err(|e| e.to_string())?.flatten() {
        let p = entry.path();
        let target = dst.join(entry.file_name());
        if p.is_dir() {
            copy_dir_recursive(&p, &target)?;
        } else {
            fs::copy(&p, &target).map_err(|e| format!("Copy failed: {}", e))?;
        }
    }
    Ok(())
}

pub fn move_to_dir(src: &Path, dest_dir: &Path) -> Result<PathBuf, String> {
    let name = src.file_name().ok_or("Invalid source name")?;
    let target = dest_dir.join(name);
    fs::rename(src, &target).map_err(|e| format!("Move failed: {}", e))?;
    Ok(target)
}

pub fn suggest_run_command(path: &Path) -> Option<String> {
    let ext = path
        .extension()
        .map(|e| e.to_string_lossy().to_lowercase())
        .unwrap_or_default();
    let name = path.file_name()?.to_string_lossy();
    match ext.as_str() {
        "sh" | "bash" => Some(format!("bash \"{}\"", name)),
        "py" => Some(format!("python3 \"{}\"", name)),
        "slurm" | "sbatch" => Some(format!("sbatch \"{}\"", name)),
        "pbs" => Some(format!("qsub \"{}\"", name)),
        "inp" => Some(format!("orca \"{}\" > \"{}.out\" &", name, name)),
        "com" | "gjf" => Some(format!("g16 \"{}\"", name)),
        _ => None,
    }
}

pub fn format_size(bytes: u64) -> String {
    const KB: f64 = 1024.0;
    const MB: f64 = KB * 1024.0;
    const GB: f64 = MB * 1024.0;
    let b = bytes as f64;
    if b >= GB {
        format!("{:.2} GB", b / GB)
    } else if b >= MB {
        format!("{:.1} MB", b / MB)
    } else if b >= KB {
        format!("{:.1} KB", b / KB)
    } else {
        format!("{} B", bytes)
    }
}

pub fn format_perms(mode: u32) -> String {
    let bits = [
        (0o400, 'r'), (0o200, 'w'), (0o100, 'x'),
        (0o040, 'r'), (0o020, 'w'), (0o010, 'x'),
        (0o004, 'r'), (0o002, 'w'), (0o001, 'x'),
    ];
    bits.iter()
        .map(|(mask, ch)| if mode & mask != 0 { *ch } else { '-' })
        .collect()
}

#[cfg(unix)]
pub fn toggle_executable(path: &Path) -> Result<String, String> {
    let meta = fs::metadata(path).map_err(|e| format!("Cannot read metadata: {}", e))?;
    let mut mode = meta.permissions().mode() & 0o777;
    let now_exec = if mode & 0o100 != 0 {
        mode &= !0o111;
        false
    } else {
        mode |= 0o111;
        true
    };
    fs::set_permissions(path, fs::Permissions::from_mode(mode))
        .map_err(|e| format!("chmod failed: {}", e))?;
    Ok(format!(
        "{} ({:03o} {})",
        if now_exec { "Made executable (+x)" } else { "Removed executable (-x)" },
        mode,
        format_perms(mode)
    ))
}

#[cfg(not(unix))]
pub fn toggle_executable(_path: &Path) -> Result<String, String> {
    Err("POSIX executable permissions are only supported on Unix".into())
}

#[cfg(unix)]
pub fn set_permissions(path: &Path, mode: u32, recursive: bool) -> Result<String, String> {
    let clean = mode & 0o777;
    fs::set_permissions(path, fs::Permissions::from_mode(clean))
        .map_err(|e| format!("chmod failed: {}", e))?;
    if recursive && path.is_dir() {
        let mut stack = vec![path.to_path_buf()];
        while let Some(dir) = stack.pop() {
            if let Ok(rd) = fs::read_dir(&dir) {
                for entry in rd.flatten() {
                    let p = entry.path();
                    let _ = fs::set_permissions(&p, fs::Permissions::from_mode(clean));
                    if p.is_dir() {
                        stack.push(p);
                    }
                }
            }
        }
    }
    Ok(format!("chmod {:03o} ({}) applied", clean, format_perms(clean)))
}

#[cfg(not(unix))]
pub fn set_permissions(_path: &Path, _mode: u32, _recursive: bool) -> Result<String, String> {
    Err("POSIX permissions are only supported on Unix".into())
}

pub fn format_modified(time: Option<SystemTime>, fmt: DateFormat) -> String {
    let Some(t) = time else {
        return "-".into();
    };
    match fmt {
        DateFormat::Relative => {
            let Ok(dur) = SystemTime::now().duration_since(t) else {
                return "now".into();
            };
            let secs = dur.as_secs();
            if secs < 60 {
                format!("{}s ago", secs)
            } else if secs < 3600 {
                format!("{}m ago", secs / 60)
            } else if secs < 86400 {
                format!("{}h ago", secs / 3600)
            } else {
                format!("{}d ago", secs / 86400)
            }
        }
        DateFormat::Iso | DateFormat::Short => {
            let Ok(dur) = t.duration_since(UNIX_EPOCH) else {
                return "-".into();
            };
            let secs = dur.as_secs() as i64;
            let days = secs.div_euclid(86400);
            let rem = secs.rem_euclid(86400);
            let hour = rem / 3600;
            let min = (rem % 3600) / 60;
            let (y, m, d) = civil_from_days(days);
            if fmt == DateFormat::Iso {
                format!("{:04}-{:02}-{:02} {:02}:{:02}", y, m, d, hour, min)
            } else {
                const MONTHS: [&str; 12] = [
                    "Jan", "Feb", "Mar", "Apr", "May", "Jun",
                    "Jul", "Aug", "Sep", "Oct", "Nov", "Dec",
                ];
                let mon = MONTHS.get((m - 1) as usize).copied().unwrap_or("?");
                format!("{} {:02} {:02}:{:02}", mon, d, hour, min)
            }
        }
    }
}

fn civil_from_days(z: i64) -> (i64, u32, u32) {
    let z = z + 719468;
    let era = if z >= 0 { z } else { z - 146096 } / 146097;
    let doe = (z - era * 146097) as u64;
    let yoe = (doe - doe / 1460 + doe / 36524 - doe / 146096) / 365;
    let y = (yoe as i64) + era * 400;
    let doy = doe - (365 * yoe + yoe / 4 - yoe / 100);
    let mp = (5 * doy + 2) / 153;
    let d = doy - (153 * mp + 2) / 5 + 1;
    let m = if mp < 10 { mp + 3 } else { mp - 9 };
    let y = if m <= 2 { y + 1 } else { y };
    (y, m as u32, d as u32)
}

pub fn create_empty_file(parent: &Path, name: &str) -> Result<PathBuf, String> {
    let trimmed = name.trim();
    if trimmed.is_empty() || trimmed.contains('/') {
        return Err("Invalid file name".into());
    }
    let dest = parent.join(trimmed);
    if dest.exists() {
        return Err(format!("'{}' already exists", trimmed));
    }
    fs::File::create(&dest).map_err(|e| format!("Failed to create file: {}", e))?;
    Ok(dest)
}

pub fn create_symlink(target: &Path, link_dir: &Path, link_name: &str) -> Result<PathBuf, String> {
    let trimmed = link_name.trim();
    if trimmed.is_empty() || trimmed.contains('/') {
        return Err("Invalid link name".into());
    }
    let dest = link_dir.join(trimmed);
    #[cfg(unix)]
    std::os::unix::fs::symlink(target, &dest)
        .map_err(|e| format!("Failed to create symlink: {}", e))?;
    #[cfg(windows)]
    {
        if target.is_dir() {
            std::os::windows::fs::symlink_dir(target, &dest)
                .map_err(|e| format!("Failed to create symlink: {}", e))?;
        } else {
            std::os::windows::fs::symlink_file(target, &dest)
                .map_err(|e| format!("Failed to create symlink: {}", e))?;
        }
    }
    Ok(dest)
}

pub fn extract_archive(path: &Path) -> Result<String, String> {
    let parent = path.parent().unwrap_or_else(|| Path::new("."));
    let name = path.to_string_lossy().to_lowercase();
    let out = if name.ends_with(".zip") {
        Command::new("unzip")
            .arg("-o")
            .arg(path)
            .arg("-d")
            .arg(parent)
            .output()
    } else if name.ends_with(".tar.gz")
        || name.ends_with(".tgz")
        || name.ends_with(".tar.xz")
        || name.ends_with(".tar.bz2")
        || name.ends_with(".tar")
    {
        Command::new("tar")
            .arg("-xf")
            .arg(path)
            .arg("-C")
            .arg(parent)
            .output()
    } else {
        return Err("Unsupported archive format".into());
    };
    match out {
        Ok(o) if o.status.success() => Ok(format!("Extracted {}", path.display())),
        Ok(o) => Err(format!(
            "Extract failed: {}",
            String::from_utf8_lossy(&o.stderr).trim()
        )),
        Err(e) => Err(format!("Extract error: {}", e)),
    }
}

pub fn compress_to_tar_gz(paths: &[PathBuf], dest_dir: &Path) -> Result<String, String> {
    if paths.is_empty() {
        return Err("No files selected".into());
    }
    let base = paths[0]
        .file_name()
        .map(|n| n.to_string_lossy().to_string())
        .unwrap_or_else(|| "archive".into());
    let archive = dest_dir.join(format!("{}.tar.gz", base));
    let mut cmd = Command::new("tar");
    cmd.arg("-czf").arg(&archive).arg("-C").arg(dest_dir);
    for p in paths {
        if let Some(n) = p.file_name() {
            cmd.arg(n);
        }
    }
    match cmd.output() {
        Ok(o) if o.status.success() => Ok(format!("Created {}", archive.display())),
        Ok(o) => Err(format!(
            "Compress failed: {}",
            String::from_utf8_lossy(&o.stderr).trim()
        )),
        Err(e) => Err(format!("Compress error: {}", e)),
    }
}

pub fn free_disk_space(path: &Path) -> Option<String> {
    let out = Command::new("df")
        .args(["-B1", "--output=avail"])
        .arg(path)
        .output()
        .ok()?;
    let text = String::from_utf8_lossy(&out.stdout);
    let bytes: u64 = text.lines().nth(1)?.trim().parse().ok()?;
    Some(format_size(bytes))
}

pub fn dir_total_size(path: &Path) -> (u64, usize) {
    if !path.is_dir() {
        let sz = fs::metadata(path).map(|m| m.len()).unwrap_or(0);
        return (sz, 1);
    }
    let mut total = 0u64;
    let mut count = 0usize;
    let mut stack = vec![path.to_path_buf()];
    while let Some(dir) = stack.pop() {
        if let Ok(rd) = fs::read_dir(&dir) {
            for entry in rd.flatten() {
                let p = entry.path();
                if let Ok(meta) = fs::symlink_metadata(&p) {
                    count += 1;
                    if meta.is_dir() {
                        stack.push(p);
                    } else {
                        total = total.saturating_add(meta.len());
                    }
                }
            }
        }
    }
    (total, count)
}
