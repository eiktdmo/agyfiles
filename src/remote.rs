use serde::{Deserialize, Serialize};
use std::fs;
use std::path::{Path, PathBuf};
use std::process::Command;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum RemoteProtocol {
    Sshfs,
    Ftp,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct RemoteProfile {
    pub name: String,
    pub protocol: RemoteProtocol,
    pub host: String,
    pub remote_path: String,
    pub port: String,
    pub vpn_name: String,
}

impl Default for RemoteProfile {
    fn default() -> Self {
        Self {
            name: String::new(),
            protocol: RemoteProtocol::Sshfs,
            host: String::new(),
            remote_path: ".".into(),
            port: String::new(),
            vpn_name: String::new(),
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct CustomVpn {
    pub name: String,
    pub connect_cmd: String,
    pub process_match: String,
    pub interactive_terminal: bool,
}

impl Default for CustomVpn {
    fn default() -> Self {
        Self {
            name: String::new(),
            connect_cmd: String::new(),
            process_match: "openconnect".into(),
            interactive_terminal: true,
        }
    }
}

#[derive(Debug, Clone)]
pub struct VpnEntry {
    pub name: String,
    pub kind: String,
    pub active: bool,
    pub connect_cmd: String,
    pub process_match: String,
    pub interactive: bool,
}

pub fn list_vpns(custom_vpns: &[CustomVpn]) -> Vec<VpnEntry> {
    let mut vpns = Vec::new();
    for cv in custom_vpns {
        if cv.name.trim().is_empty() || cv.connect_cmd.trim().is_empty() {
            continue;
        }
        let pattern = if cv.process_match.trim().is_empty() {
            cv.connect_cmd.trim()
        } else {
            cv.process_match.trim()
        };
        let active = Command::new("pgrep")
            .args(["-f", pattern])
            .output()
            .map(|o| o.status.success())
            .unwrap_or(false);
        vpns.push(VpnEntry {
            name: cv.name.clone(),
            kind: "custom".into(),
            active,
            connect_cmd: cv.connect_cmd.clone(),
            process_match: pattern.to_string(),
            interactive: cv.interactive_terminal,
        });
    }

    let active_set: std::collections::HashSet<String> = Command::new("nmcli")
        .args(["-t", "-f", "NAME,TYPE", "connection", "show", "--active"])
        .output()
        .ok()
        .map(|o| {
            String::from_utf8_lossy(&o.stdout)
                .lines()
                .filter_map(|l| l.split(':').next().map(|s| s.to_string()))
                .collect()
        })
        .unwrap_or_default();

    if let Ok(out) = Command::new("nmcli")
        .args(["-t", "-f", "NAME,TYPE", "connection", "show"])
        .output()
    {
        for line in String::from_utf8_lossy(&out.stdout).lines() {
            let mut parts = line.split(':');
            if let (Some(name), Some(kind)) = (parts.next(), parts.next()) {
                if kind.contains("vpn") || kind.contains("wireguard") {
                    vpns.push(VpnEntry {
                        name: name.to_string(),
                        kind: kind.to_string(),
                        active: active_set.contains(name),
                        connect_cmd: String::new(),
                        process_match: String::new(),
                        interactive: false,
                    });
                }
            }
        }
    }

    // Check Tailscale if installed
    if let Ok(out) = Command::new("tailscale").args(["status", "--json"]).output() {
        let txt = String::from_utf8_lossy(&out.stdout);
        let active = txt.contains("\"BackendState\":\"Running\"");
        vpns.push(VpnEntry {
            name: "Tailscale".into(),
            kind: "tailscale".into(),
            active,
            connect_cmd: String::new(),
            process_match: String::new(),
            interactive: false,
        });
    }

    vpns
}

pub fn toggle_vpn(entry: &VpnEntry, terminal_cmd: &str) -> Result<String, String> {
    if entry.kind == "custom" {
        if !entry.active {
            if entry.interactive {
                let shell_cmd = format!(
                    "{}; echo ''; echo 'Press Enter to close...'; read _",
                    entry.connect_cmd.trim()
                );
                Command::new(terminal_cmd.trim())
                    .args(["-e", "sh", "-c", &shell_cmd])
                    .spawn()
                    .map_err(|e| format!("Failed to launch terminal '{}': {}", terminal_cmd, e))?;
                return Ok(format!("Launched VPN '{}' in terminal", entry.name));
            } else {
                Command::new("bash")
                    .args(["-c", entry.connect_cmd.trim()])
                    .spawn()
                    .map_err(|e| format!("Failed to run VPN command: {}", e))?;
                return Ok(format!("Started VPN '{}'", entry.name));
            }
        } else {
            let pat = entry.process_match.trim();
            if entry.interactive {
                let shell_cmd = format!(
                    "sudo pkill -SIGINT -f '{}' && echo 'Disconnected {}' || echo 'Could not stop {}'; sleep 1",
                    pat, entry.name, entry.name
                );
                Command::new(terminal_cmd.trim())
                    .args(["-e", "sh", "-c", &shell_cmd])
                    .spawn()
                    .map_err(|e| format!("Failed to launch terminal '{}': {}", terminal_cmd, e))?;
                return Ok(format!("Disconnecting VPN '{}'...", entry.name));
            } else {
                let _ = Command::new("pkill").args(["-SIGINT", "-f", pat]).status();
                return Ok(format!("Disconnected VPN '{}'", entry.name));
            }
        }
    }

    if entry.kind == "tailscale" {
        let arg = if entry.active { "down" } else { "up" };
        let out = Command::new("tailscale")
            .arg(arg)
            .output()
            .map_err(|e| format!("tailscale failed: {}", e))?;
        if out.status.success() {
            return Ok(format!("Tailscale {}", arg));
        }
        return Err(String::from_utf8_lossy(&out.stderr).trim().to_string());
    }

    let action = if entry.active { "down" } else { "up" };
    let out = Command::new("nmcli")
        .args(["connection", action, &entry.name])
        .output()
        .map_err(|e| format!("nmcli failed: {}", e))?;
    if out.status.success() {
        Ok(format!("VPN '{}' {}", entry.name, action))
    } else {
        Err(format!(
            "VPN error: {}",
            String::from_utf8_lossy(&out.stderr).trim()
        ))
    }
}

pub fn ensure_vpn_connected(vpn_spec: &str) -> Result<(), String> {
    let spec = vpn_spec.trim();
    if spec.is_empty() {
        return Ok(());
    }
    if spec.eq_ignore_ascii_case("tailscale") {
        let _ = Command::new("tailscale").arg("up").status();
        return Ok(());
    }
    // If it contains spaces, treat as a custom shell pre-connect command (e.g. openconnect / wg-quick)
    if spec.contains(' ') {
        let out = Command::new("bash")
            .arg("-c")
            .arg(spec)
            .output()
            .map_err(|e| format!("Pre-connect command failed: {}", e))?;
        if out.status.success() {
            return Ok(());
        }
        return Err(format!(
            "VPN command failed: {}",
            String::from_utf8_lossy(&out.stderr).trim()
        ));
    }
    // Otherwise treat as NetworkManager VPN name
    let active = Command::new("nmcli")
        .args(["-t", "-f", "NAME", "connection", "show", "--active"])
        .output()
        .ok()
        .map(|o| {
            String::from_utf8_lossy(&o.stdout)
                .lines()
                .any(|l| l.trim() == spec)
        })
        .unwrap_or(false);
    if active {
        return Ok(());
    }
    let out = Command::new("nmcli")
        .args(["connection", "up", spec])
        .output()
        .map_err(|e| format!("nmcli failed: {}", e))?;
    if out.status.success() {
        Ok(())
    } else {
        Err(format!(
            "Could not connect VPN '{}': {}",
            spec,
            String::from_utf8_lossy(&out.stderr).trim()
        ))
    }
}

pub fn mount_base_dir() -> PathBuf {
    directories::ProjectDirs::from("com", "agyapps", "agyfiles")
        .map(|d| d.cache_dir().join("mounts"))
        .unwrap_or_else(|| std::env::temp_dir().join("agyfiles_mounts"))
}

pub fn mount_point_for(name: &str) -> PathBuf {
    let safe: String = name
        .chars()
        .map(|c| if c.is_alphanumeric() || c == '-' || c == '_' { c } else { '_' })
        .collect();
    mount_base_dir().join(if safe.is_empty() { "remote" } else { &safe })
}

pub fn is_mounted(mountpoint: &Path) -> bool {
    let Ok(mounts) = fs::read_to_string("/proc/mounts") else {
        return false;
    };
    let target = mountpoint.to_string_lossy();
    mounts.lines().any(|line| {
        line.split_whitespace()
            .nth(1)
            .map(|p| p == target.as_ref())
            .unwrap_or(false)
    })
}

pub fn discover_ssh_config_hosts() -> Vec<RemoteProfile> {
    let Some(user_dirs) = directories::UserDirs::new() else {
        return Vec::new();
    };
    let ssh_cfg = user_dirs.home_dir().join(".ssh/config");
    let Ok(text) = fs::read_to_string(ssh_cfg) else {
        return Vec::new();
    };

    let mut hosts = Vec::new();
    for line in text.lines() {
        let trimmed = line.trim();
        if let Some(rest) = trimmed
            .strip_prefix("Host ")
            .or_else(|| trimmed.strip_prefix("host "))
        {
            for token in rest.split_whitespace() {
                if token.contains('*') || token.contains('?') || token.starts_with('!') {
                    continue;
                }
                if !hosts.iter().any(|h: &RemoteProfile| h.host == token) {
                    hosts.push(RemoteProfile {
                        name: token.to_string(),
                        protocol: RemoteProtocol::Sshfs,
                        host: token.to_string(),
                        remote_path: ".".into(),
                        port: String::new(),
                        vpn_name: String::new(),
                    });
                }
            }
        }
    }
    hosts
}

pub fn mount_remote(profile: &RemoteProfile) -> Result<PathBuf, String> {
    ensure_vpn_connected(&profile.vpn_name)?;
    let mp = mount_point_for(&profile.name);
    fs::create_dir_all(&mp).map_err(|e| format!("Cannot create mount dir: {}", e))?;
    if is_mounted(&mp) {
        return Ok(mp);
    }

    match profile.protocol {
        RemoteProtocol::Sshfs => {
            let mut cmd = Command::new("sshfs");
            let spec = format!("{}:{}", profile.host.trim(), profile.remote_path.trim());
            cmd.arg(spec)
                .arg(&mp)
                .args(["-o", "reconnect,ServerAliveInterval=15,ConnectTimeout=10"]);
            if !profile.port.trim().is_empty() {
                cmd.arg("-p").arg(profile.port.trim());
            }
            let out = cmd
                .output()
                .map_err(|e| format!("sshfs not found or failed (install sshfs): {}", e))?;
            if out.status.success() {
                Ok(mp)
            } else {
                Err(format!(
                    "sshfs error: {}",
                    String::from_utf8_lossy(&out.stderr).trim()
                ))
            }
        }
        RemoteProtocol::Ftp => {
            let url = if profile.host.starts_with("ftp://") {
                profile.host.clone()
            } else {
                format!("ftp://{}", profile.host.trim())
            };
            let out = Command::new("curlftpfs")
                .arg(&url)
                .arg(&mp)
                .output()
                .map_err(|e| format!("curlftpfs not found (install curlftpfs): {}", e))?;
            if out.status.success() {
                Ok(mp)
            } else {
                Err(format!(
                    "FTP mount error: {}",
                    String::from_utf8_lossy(&out.stderr).trim()
                ))
            }
        }
    }
}

pub fn unmount_remote(mountpoint: &Path) -> Result<String, String> {
    for bin in ["fusermount3", "fusermount"] {
        if let Ok(out) = Command::new(bin).arg("-u").arg(mountpoint).output() {
            if out.status.success() {
                return Ok(format!("Unmounted {}", mountpoint.display()));
            }
        }
    }
    Err(format!("Failed to unmount {}", mountpoint.display()))
}

pub fn rsync_transfer(
    sources: &[PathBuf],
    dest_dir: &Path,
    exclude_scratch: bool,
) -> Result<String, String> {
    if sources.is_empty() {
        return Err("No items selected".into());
    }
    let mut cmd = Command::new("rsync");
    cmd.args(["-avh", "--partial"]);
    if exclude_scratch {
        cmd.args([
            "--exclude=*.chk",
            "--exclude=*.rwf",
            "--exclude=*.tmp",
            "--exclude=__pycache__",
        ]);
    }
    for s in sources {
        cmd.arg(s);
    }
    cmd.arg(dest_dir);

    let out = cmd
        .output()
        .map_err(|e| format!("rsync failed (is rsync installed?): {}", e))?;
    if out.status.success() {
        Ok(format!(
            "rsync completed ({} item(s) → {})",
            sources.len(),
            dest_dir.display()
        ))
    } else {
        Err(format!(
            "rsync error: {}",
            String::from_utf8_lossy(&out.stderr).trim()
        ))
    }
}
