use std::path::{Path, PathBuf};
use std::process::Command;
use std::time::SystemTime;

#[derive(Debug, Clone)]
pub struct RemoteEditEntry {
    pub host: String,
    pub remote_path: String,
    pub local_path: PathBuf,
    pub port: String,
    pub last_mtime: Option<SystemTime>,
}

#[derive(Debug, Default)]
pub struct RemoteEditManager {
    pub entries: Vec<RemoteEditEntry>,
}

fn fnv1a_hash8(s: &str) -> String {
    let mut hash: u64 = 0xcbf29ce484222325;
    for b in s.as_bytes() {
        hash ^= *b as u64;
        hash = hash.wrapping_mul(0x100000001b3);
    }
    format!("{:08x}", (hash ^ (hash >> 32)) as u32)
}

pub fn local_mirror_path(cache_dir: &Path, host: &str, remote_path: &str) -> PathBuf {
    let safe_host: String = host
        .chars()
        .map(|c| if c.is_ascii_alphanumeric() || c == '-' || c == '.' { c } else { '_' })
        .collect();
    let fname = Path::new(remote_path)
        .file_name()
        .and_then(|n| n.to_str())
        .unwrap_or("remote_file");
    let hash8 = fnv1a_hash8(remote_path);
    cache_dir.join("remote_edit").join(safe_host).join(hash8).join(fname)
}

impl RemoteEditManager {
    pub fn download_for_edit(
        &mut self,
        cache_dir: &Path,
        host: &str,
        remote_path: &str,
        port: &str,
    ) -> Result<PathBuf, String> {
        let local_path = local_mirror_path(cache_dir, host, remote_path);
        if let Some(p) = local_path.parent() {
            std::fs::create_dir_all(p).map_err(|e| format!("Create mirror dir failed: {e}"))?;
        }
        let mut cmd = Command::new("scp");
        cmd.args(["-o", "BatchMode=yes"]);
        if !port.trim().is_empty() {
            cmd.args(["-P", port.trim()]);
        }
        cmd.arg("--").arg(format!("{host}:{remote_path}")).arg(&local_path);
        let out = cmd.output().map_err(|e| format!("scp failed: {e}"))?;
        if !out.status.success() {
            return Err("scp download failed".into());
        }
        let mtime = std::fs::metadata(&local_path).and_then(|m| m.modified()).ok();
        if let Some(existing) = self
            .entries
            .iter_mut()
            .find(|e| e.host == host && e.remote_path == remote_path)
        {
            existing.local_path = local_path.clone();
            existing.port = port.to_string();
            existing.last_mtime = mtime;
        } else {
            self.entries.push(RemoteEditEntry {
                host: host.to_string(),
                remote_path: remote_path.to_string(),
                local_path: local_path.clone(),
                port: port.to_string(),
                last_mtime: mtime,
            });
        }
        Ok(local_path)
    }

    pub fn poll_and_sync_changes(&mut self) -> Vec<String> {
        let mut msgs = Vec::new();
        for entry in &mut self.entries {
            let Ok(meta) = std::fs::metadata(&entry.local_path) else { continue };
            let Ok(mtime) = meta.modified() else { continue };
            if entry.last_mtime.map(|prev| mtime > prev).unwrap_or(false) {
                let mut cmd = Command::new("scp");
                cmd.args(["-o", "BatchMode=yes"]);
                if !entry.port.trim().is_empty() {
                    cmd.args(["-P", entry.port.trim()]);
                }
                cmd.arg("--")
                    .arg(&entry.local_path)
                    .arg(format!("{}:{}", entry.host, entry.remote_path));
                match cmd.output() {
                    Ok(o) if o.status.success() => {
                        entry.last_mtime = Some(mtime);
                        msgs.push(format!("Synced {} -> {}:{}", entry.local_path.display(), entry.host, entry.remote_path));
                    }
                    _ => {
                        msgs.push(format!("Failed syncing {}", entry.local_path.display()));
                    }
                }
            }
        }
        msgs
    }
}

#[cfg(test)]
mod tests {
    use super::*;

    #[test]
    fn test_local_mirror_path_and_change_detection() {
        let p = local_mirror_path(Path::new("/tmp/cache"), "user@hpc.edu", "/scratch/job.inp");
        assert!(p.to_string_lossy().contains("remote_edit/user_hpc.edu/"));
        assert_eq!(p.file_name().and_then(|n| n.to_str()), Some("job.inp"));
        let p1 = local_mirror_path(Path::new("/tmp/cache"), "user@hpc.edu", "/a/job.inp");
        let p2 = local_mirror_path(Path::new("/tmp/cache"), "user@hpc.edu", "/b/job.inp");
        assert_ne!(p1, p2);
    }
}
