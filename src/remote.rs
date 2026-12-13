use serde::{Deserialize, Serialize};
use std::fs;
use std::io::Write;
use std::path::{Path, PathBuf};
use std::process::{Command, Stdio};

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
    #[serde(default)]
    pub password: String,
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
            password: String::new(),
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct CustomVpn {
    pub name: String,
    pub server: String,
    pub protocol: String,
    pub username: String,
    pub connect_cmd: String,
    pub process_match: String,
}

impl Default for CustomVpn {
    fn default() -> Self {
        Self {
            name: String::new(),
            server: String::new(),
            protocol: "gp".into(),
            username: String::new(),
            connect_cmd: String::new(),
            process_match: "openconnect".into(),
        }
    }
}

#[derive(Debug, Clone)]
pub struct VpnEntry {
    pub name: String,
    pub kind: String,
    pub active: bool,
    pub server: String,
    pub protocol: String,
    pub username: String,
    pub connect_cmd: String,
    pub process_match: String,
}

pub fn list_vpns(custom_vpns: &[CustomVpn]) -> Vec<VpnEntry> {
    let mut vpns = Vec::new();
    for cv in custom_vpns {
        if cv.name.trim().is_empty()
            || (cv.server.trim().is_empty() && cv.connect_cmd.trim().is_empty())
        {
            continue;
        }
        let pattern = if cv.process_match.trim().is_empty() {
            if !cv.server.trim().is_empty() {
                "openconnect"
            } else {
                cv.connect_cmd.trim()
            }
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
            server: cv.server.clone(),
            protocol: cv.protocol.clone(),
            username: cv.username.clone(),
            connect_cmd: cv.connect_cmd.clone(),
            process_match: pattern.to_string(),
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
                        server: String::new(),
                        protocol: String::new(),
                        username: String::new(),
                        connect_cmd: String::new(),
                        process_match: String::new(),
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
            server: String::new(),
            protocol: String::new(),
            username: String::new(),
            connect_cmd: String::new(),
            process_match: String::new(),
        });
    }

    vpns
}

pub fn connect_custom_vpn(
    entry: &VpnEntry,
    username: &str,
    vpn_pass: &str,
    sudo_pass: &str,
) -> Result<String, String> {
    let server = entry.server.trim();
    if !server.is_empty() {
        let proto = if entry.protocol.trim().is_empty() {
            "gp"
        } else {
            entry.protocol.trim()
        };
        let mut cmd = if !sudo_pass.is_empty() {
            let mut c = Command::new("sudo");
            c.args(["-S", "openconnect"]);
            c
        } else {
            let mut c = Command::new("sudo");
            c.arg("openconnect");
            c
        };
        cmd.arg(format!("--protocol={}", proto))
            .arg("--background");
        if !vpn_pass.is_empty() {
            cmd.arg("--passwd-on-stdin");
        }
        if !username.trim().is_empty() {
            cmd.arg(format!("--user={}", username.trim()));
        }
        cmd.arg(server)
            .stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());

        let mut child = cmd
            .spawn()
            .map_err(|e| format!("Failed to start openconnect: {}", e))?;
        if let Some(mut stdin) = child.stdin.take() {
            let payload = if !sudo_pass.is_empty() {
                format!("{}\n{}\n", sudo_pass, vpn_pass)
            } else {
                format!("{}\n", vpn_pass)
            };
            let _ = stdin.write_all(payload.as_bytes());
        }
        let out = child
            .wait_with_output()
            .map_err(|e| format!("VPN wait failed: {}", e))?;
        if out.status.success() {
            Ok(format!("Connected to {} ({})", entry.name, server))
        } else {
            let err = String::from_utf8_lossy(&out.stderr).trim().to_string();
            Err(if err.is_empty() {
                format!("Failed to connect {}", entry.name)
            } else {
                format!("VPN error: {}", err)
            })
        }
    } else {
        let mut cmd = if !sudo_pass.is_empty() {
            let mut c = Command::new("sudo");
            c.args(["-S", "sh", "-c", entry.connect_cmd.trim()]);
            c
        } else {
            let mut c = Command::new("bash");
            c.args(["-c", entry.connect_cmd.trim()]);
            c
        };
        cmd.stdin(Stdio::piped())
            .stdout(Stdio::piped())
            .stderr(Stdio::piped());
        let mut child = cmd
            .spawn()
            .map_err(|e| format!("Failed to run VPN script: {}", e))?;
        if let Some(mut stdin) = child.stdin.take() {
            let payload = if !sudo_pass.is_empty() {
                format!("{}\n{}\n", sudo_pass, vpn_pass)
            } else {
                format!("{}\n", vpn_pass)
            };
            let _ = stdin.write_all(payload.as_bytes());
        }
        let out = child
            .wait_with_output()
            .map_err(|e| format!("VPN script failed: {}", e))?;
        if out.status.success() {
            Ok(format!("Connected {}", entry.name))
        } else {
            Err(format!(
                "VPN error: {}",
                String::from_utf8_lossy(&out.stderr).trim()
            ))
        }
    }
}

pub fn disconnect_vpn(entry: &VpnEntry) -> Result<String, String> {
    if entry.kind == "custom" {
        let pat = entry.process_match.trim();
        let ok_direct = Command::new("pkill")
            .args(["-SIGINT", "-f", pat])
            .output()
            .map(|o| o.status.success())
            .unwrap_or(false);
        if ok_direct {
            return Ok(format!("Disconnected VPN '{}'", entry.name));
        }
        let out = Command::new("pkexec")
            .args(["pkill", "-SIGINT", "-f", pat])
            .output()
            .map_err(|e| format!("Failed to disconnect {}: {}", entry.name, e))?;
        if out.status.success() {
            return Ok(format!("Disconnected VPN '{}'", entry.name));
        }
        return Err(format!(
            "Disconnect failed: {}",
            String::from_utf8_lossy(&out.stderr).trim()
        ));
    }

    if entry.kind == "tailscale" {
        let out = Command::new("tailscale")
            .arg("down")
            .output()
            .map_err(|e| format!("tailscale failed: {}", e))?;
        if out.status.success() {
            return Ok("Tailscale down".into());
        }
        return Err(String::from_utf8_lossy(&out.stderr).trim().to_string());
    }

    let out = Command::new("nmcli")
        .args(["connection", "down", &entry.name])
        .output()
        .map_err(|e| format!("nmcli failed: {}", e))?;
    if out.status.success() {
        Ok(format!("VPN '{}' disconnected", entry.name))
    } else {
        Err(format!(
            "VPN error: {}",
            String::from_utf8_lossy(&out.stderr).trim()
        ))
    }
}

pub fn toggle_vpn(entry: &VpnEntry) -> Result<String, String> {
    if entry.active {
        return disconnect_vpn(entry);
    }

    if entry.kind == "tailscale" {
        let out = Command::new("tailscale")
            .arg("up")
            .output()
            .map_err(|e| format!("tailscale failed: {}", e))?;
        if out.status.success() {
            return Ok("Tailscale up".into());
        }
        return Err(String::from_utf8_lossy(&out.stderr).trim().to_string());
    }

    let out = Command::new("nmcli")
        .args(["connection", "up", &entry.name])
        .output()
        .map_err(|e| format!("nmcli failed: {}", e))?;
    if out.status.success() {
        Ok(format!("VPN '{}' connected", entry.name))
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
        let _ = Command::new("tailscale").arg("up").output();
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
                        password: String::new(),
                    });
                }
            }
        }
    }
    hosts
}

pub fn mount_remote(
    profile: &RemoteProfile,
    password_override: Option<&str>,
) -> Result<PathBuf, String> {
    ensure_vpn_connected(&profile.vpn_name)?;
    let mp = mount_point_for(&profile.name);
    fs::create_dir_all(&mp).map_err(|e| format!("Cannot create mount dir: {}", e))?;
    if is_mounted(&mp) {
        return Ok(mp);
    }

    let effective_pw = password_override
        .filter(|s| !s.is_empty())
        .or_else(|| {
            if profile.password.is_empty() {
                None
            } else {
                Some(profile.password.as_str())
            }
        });

    match profile.protocol {
        RemoteProtocol::Sshfs => {
            let mut cmd = Command::new("sshfs");
            let spec = format!("{}:{}", profile.host.trim(), profile.remote_path.trim());
            cmd.arg(spec).arg(&mp).args([
                "-o",
                "reconnect,ServerAliveInterval=15,ConnectTimeout=10,StrictHostKeyChecking=accept-new",
            ]);
            if !profile.port.trim().is_empty() {
                cmd.arg("-p").arg(profile.port.trim());
            }
            let out = if let Some(pw) = effective_pw {
                cmd.args(["-o", "password_stdin"])
                    .stdin(Stdio::piped())
                    .stdout(Stdio::piped())
                    .stderr(Stdio::piped());
                let mut child = cmd
                    .spawn()
                    .map_err(|e| format!("sshfs not found or failed (install sshfs): {}", e))?;
                if let Some(mut stdin) = child.stdin.take() {
                    let _ = writeln!(stdin, "{}", pw);
                }
                child
                    .wait_with_output()
                    .map_err(|e| format!("sshfs failed: {}", e))?
            } else {
                cmd.args(["-o", "BatchMode=yes"]);
                cmd.output()
                    .map_err(|e| format!("sshfs not found or failed (install sshfs): {}", e))?
            };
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
