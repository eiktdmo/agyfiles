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
    #[serde(default, skip_serializing)]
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
                format!("openconnect.*{}", cv.server.trim())
            } else {
                cv.connect_cmd.trim().to_string()
            }
        } else {
            cv.process_match.trim().to_string()
        };
        let active = Command::new("pgrep")
            .args(["-f", &pattern])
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
            process_match: pattern,
        });
    }

    let active_set: std::collections::HashSet<String> = Command::new("nmcli")
        .args(["-t", "-f", "NAME,TYPE", "connection", "show", "--active"])
        .output()
        .ok()
        .map(|o| {
            String::from_utf8_lossy(&o.stdout)
                .lines()
                .filter_map(|l| l.rsplit_once(':').map(|(n, _)| n.replace("\\:", ":")))
                .collect()
        })
        .unwrap_or_default();

    if let Ok(out) = Command::new("nmcli")
        .args(["-t", "-f", "NAME,TYPE", "connection", "show"])
        .output()
    {
        for line in String::from_utf8_lossy(&out.stdout).lines() {
            if let Some((raw_name, kind)) = line.rsplit_once(':') {
                let name = raw_name.replace("\\:", ":");
                if kind.contains("vpn") || kind.contains("wireguard") {
                    vpns.push(VpnEntry {
                        name: name.clone(),
                        kind: kind.to_string(),
                        active: active_set.contains(&name),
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
        let active = serde_json::from_slice::<serde_json::Value>(&out.stdout)
            .ok()
            .and_then(|v| v.get("BackendState").and_then(|s| s.as_str()).map(|s| s == "Running"))
            .unwrap_or(false);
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
        let sudo_cached = !sudo_pass.is_empty()
            && Command::new("sudo")
                .args(["-n", "true"])
                .status()
                .map(|s| s.success())
                .unwrap_or(false);
        let mut cmd = if !sudo_pass.is_empty() && !sudo_cached {
            let mut c = Command::new("sudo");
            c.args(["-S", "openconnect"]);
            c
        } else {
            let mut c = Command::new("sudo");
            c.args(["-n", "openconnect"]);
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
            let payload = if !sudo_pass.is_empty() && !sudo_cached {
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

    if entry.kind == "custom" {
        return Err(format!(
            "Custom VPN '{}' requires interactive or credential connect",
            entry.name
        ));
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
    // Always treat as NetworkManager VPN name (supports names with spaces safely)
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

pub fn unescape_proc_mounts_path(raw: &str) -> String {
    raw.replace("\\040", " ")
        .replace("\\011", "\t")
        .replace("\\012", "\n")
        .replace("\\134", "\\")
}

pub fn is_mounted(mountpoint: &Path) -> bool {
    let Ok(mounts) = fs::read_to_string("/proc/mounts") else {
        return false;
    };
    let target = mountpoint.to_string_lossy();
    mounts.lines().any(|line| {
        line.split_whitespace()
            .nth(1)
            .map(|p| unescape_proc_mounts_path(p) == target.as_ref())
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
    if is_mounted(&mp) {
        if fs::read_dir(&mp).is_ok() {
            return Ok(mp);
        }
        // Stale FUSE mount (e.g. ENOTCONN) -> unmount before recreating
        let _ = unmount_remote(&mp);
    }
    fs::create_dir_all(&mp).map_err(|e| format!("Cannot create mount dir: {}", e))?;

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
            let raw_host = profile.host.trim();
            let (scheme, rest) = if let Some(r) = raw_host.strip_prefix("ftp://") {
                ("ftp://", r)
            } else {
                ("ftp://", raw_host)
            };
            let (creds, host_part) = match rest.rsplit_once('@') {
                Some((u, h)) => (Some(u), h),
                None => (None, rest),
            };
            let port = profile.port.trim();
            let host_with_port = if !port.is_empty() && !host_part.contains(':') {
                format!("{host_part}:{port}")
            } else {
                host_part.to_string()
            };
            let rpath = profile.remote_path.trim().trim_start_matches('/');
            let url = if !rpath.is_empty() && rpath != "." {
                format!("{scheme}{host_with_port}/{rpath}")
            } else {
                format!("{scheme}{host_with_port}")
            };
            let mut cmd = Command::new("curlftpfs");
            let mut temp_netrc: Option<PathBuf> = None;
            if let Some(pw) = effective_pw {
                let user = creds.unwrap_or("anonymous").split(':').next().unwrap_or("anonymous");
                let host_only = host_part.split(':').next().unwrap_or(host_part);
                let netrc_path = std::env::temp_dir()
                    .join(format!(".agyfiles_netrc_{}", std::process::id()));
                let netrc_body = format!("machine {host_only} login {user} password {pw}\n");
                if fs::write(&netrc_path, netrc_body.as_bytes()).is_ok() {
                    #[cfg(unix)]
                    {
                        use std::os::unix::fs::PermissionsExt;
                        let _ = fs::set_permissions(&netrc_path, fs::Permissions::from_mode(0o600));
                    }
                    cmd.env("NETRC", &netrc_path);
                    cmd.args(["-o", "netrc"]);
                    temp_netrc = Some(netrc_path);
                } else {
                    return Err("Failed to write temporary netrc file for FTP authentication".into());
                }
            } else if let Some(u) = creds {
                cmd.args(["-o", &format!("user={u}")]);
            }
            let out_res = cmd
                .arg(&url)
                .arg(&mp)
                .output();
            if let Some(p) = temp_netrc {
                let _ = fs::remove_file(p);
            }
            let out = out_res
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
    for (bin, args) in [
        ("fusermount3", ["-u"].as_slice()),
        ("fusermount", ["-u"].as_slice()),
        ("fusermount3", ["-uz"].as_slice()),
        ("fusermount", ["-uz"].as_slice()),
    ] {
        if let Ok(out) = Command::new(bin).args(args).arg(mountpoint).output() {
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
    if !sources.is_empty() {
        cmd.arg("--");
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

#[cfg(test)]
mod remote_regression_tests {
    use super::*;

    #[test]
    fn test_remote_profile_skips_serializing_password() {
        let p = RemoteProfile {
            name: "hpc".into(),
            protocol: RemoteProtocol::Sshfs,
            host: "hpc.example.edu".into(),
            remote_path: "/scratch".into(),
            port: "22".into(),
            vpn_name: String::new(),
            password: "super-secret-password".into(),
        };
        let json = serde_json::to_string(&p).unwrap();
        assert!(!json.contains("super-secret-password"));
    }

    #[test]
    fn test_unescape_proc_mounts_and_custom_vpn_toggle() {
        assert_eq!(unescape_proc_mounts_path("/mnt/my\\040drive"), "/mnt/my drive");
        let entry = VpnEntry {
            name: "corp".into(),
            kind: "custom".into(),
            active: false,
            server: "vpn.example.com".into(),
            protocol: "gp".into(),
            username: String::new(),
            connect_cmd: String::new(),
            process_match: String::new(),
        };
        assert!(toggle_vpn(&entry).is_err());
    }
}

pub fn shared_remotes_path() -> PathBuf {
    if let Ok(p) = std::env::var("AGYAPPS_REMOTES_PATH") {
        let trimmed = p.trim();
        if !trimmed.is_empty() {
            return PathBuf::from(trimmed);
        }
    }
    if let Ok(xdg) = std::env::var("XDG_CONFIG_HOME") {
        let trimmed = xdg.trim();
        if !trimmed.is_empty() {
            return PathBuf::from(trimmed).join("agyapps").join("remotes.json");
        }
    }
    if let Some(ud) = directories::UserDirs::new() {
        #[cfg(windows)]
        if let Ok(appdata) = std::env::var("APPDATA") {
            if !appdata.trim().is_empty() {
                return PathBuf::from(appdata).join("agyapps").join("remotes.json");
            }
        }
        return ud.home_dir().join(".config").join("agyapps").join("remotes.json");
    }
    PathBuf::from(".config/agyapps/remotes.json")
}

pub fn load_shared_remotes_from(path: &Path) -> (Vec<RemoteProfile>, Vec<CustomVpn>) {
    let Ok(text) = fs::read_to_string(path) else {
        return (Vec::new(), Vec::new());
    };
    let Ok(val) = serde_json::from_str::<serde_json::Value>(&text) else {
        return (Vec::new(), Vec::new());
    };

    let mut profiles = Vec::new();
    if let Some(arr) = val.get("remotes").and_then(|v| v.as_array()) {
        for item in arr {
            let host_raw = item.get("host").and_then(|v| v.as_str()).unwrap_or("").trim();
            if host_raw.is_empty() {
                continue;
            }
            let user = item.get("user").and_then(|v| v.as_str()).unwrap_or("").trim();
            let host = if !user.is_empty() && !host_raw.contains('@') {
                format!("{user}@{host_raw}")
            } else {
                host_raw.to_string()
            };
            let name = item
                .get("name")
                .and_then(|v| v.as_str())
                .map(|s| s.trim().to_string())
                .filter(|s| !s.is_empty())
                .unwrap_or_else(|| host.clone());
            let protocol = match item.get("protocol").and_then(|v| v.as_str()).unwrap_or("sshfs") {
                "ftp" => RemoteProtocol::Ftp,
                _ => RemoteProtocol::Sshfs,
            };
            let remote_path = item
                .get("remote_path")
                .and_then(|v| v.as_str())
                .map(|s| s.to_string())
                .filter(|s| !s.is_empty())
                .unwrap_or_else(|| ".".into());
            let port = item
                .get("port")
                .and_then(|v| {
                    v.as_str()
                        .map(|s| s.trim().to_string())
                        .or_else(|| v.as_u64().map(|n| n.to_string()))
                })
                .filter(|s| !s.is_empty() && s != "0")
                .unwrap_or_default();
            let vpn_name = item
                .get("vpn_name")
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .to_string();

            profiles.push(RemoteProfile {
                name,
                protocol,
                host,
                remote_path,
                port,
                vpn_name,
                password: String::new(),
            });
        }
    }

    let mut vpns = Vec::new();
    if let Some(arr) = val.get("vpns").and_then(|v| v.as_array()) {
        for item in arr {
            let name = item.get("name").and_then(|v| v.as_str()).unwrap_or("").trim().to_string();
            if name.is_empty() {
                continue;
            }
            let protocol = item
                .get("protocol")
                .or_else(|| item.get("kind"))
                .and_then(|v| v.as_str())
                .unwrap_or("gp")
                .to_string();
            let connect_cmd = item
                .get("connect_cmd")
                .or_else(|| item.get("command"))
                .and_then(|v| v.as_str())
                .unwrap_or("")
                .to_string();
            vpns.push(CustomVpn {
                name,
                server: item.get("server").and_then(|v| v.as_str()).unwrap_or("").to_string(),
                protocol,
                username: item.get("username").and_then(|v| v.as_str()).unwrap_or("").to_string(),
                connect_cmd,
                process_match: item.get("process_match").and_then(|v| v.as_str()).unwrap_or("").to_string(),
            });
        }
    }

    (profiles, vpns)
}

pub fn load_shared_remotes() -> (Vec<RemoteProfile>, Vec<CustomVpn>) {
    load_shared_remotes_from(&shared_remotes_path())
}

pub fn save_shared_remotes_to(path: &Path, profiles: &[RemoteProfile], vpns: &[CustomVpn]) {
    use serde_json::{json, Map, Value};

    if let Some(parent) = path.parent() {
        let _ = fs::create_dir_all(parent);
    }

    let existing: Value = fs::read_to_string(path)
        .ok()
        .and_then(|t| serde_json::from_str(&t).ok())
        .unwrap_or_else(|| json!({ "version": 1, "remotes": [], "vpns": [] }));

    let mut existing_remotes: std::collections::HashMap<String, Map<String, Value>> =
        std::collections::HashMap::new();
    if let Some(arr) = existing.get("remotes").and_then(|v| v.as_array()) {
        for item in arr {
            if let Some(obj) = item.as_object() {
                if let Some(n) = obj.get("name").and_then(|v| v.as_str()) {
                    existing_remotes.insert(n.to_string(), obj.clone());
                }
            }
        }
    }

    let mut out_remotes = Vec::with_capacity(existing_remotes.len() + profiles.len());
    for p in profiles {
        let mut obj = existing_remotes.remove(&p.name).unwrap_or_default();
        obj.remove("password");
        let (user, host) = match p.host.trim().rsplit_once('@') {
            Some((u, h)) => (u.to_string(), h.to_string()),
            None => (
                obj.get("user").and_then(|v| v.as_str()).unwrap_or("").to_string(),
                p.host.trim().to_string(),
            ),
        };
        obj.insert("name".into(), json!(p.name));
        obj.insert(
            "protocol".into(),
            json!(match p.protocol {
                RemoteProtocol::Ftp => "ftp",
                RemoteProtocol::Sshfs => "sshfs",
            }),
        );
        obj.insert("host".into(), json!(host));
        obj.insert("user".into(), json!(user));
        if let Ok(port_num) = p.port.trim().parse::<u64>() {
            if port_num > 0 {
                obj.insert("port".into(), json!(port_num));
            }
        } else if !p.port.trim().is_empty() {
            obj.insert("port".into(), json!(p.port.trim()));
        }
        obj.insert("remote_path".into(), json!(p.remote_path));
        obj.insert("vpn_name".into(), json!(p.vpn_name));
        out_remotes.push(Value::Object(obj));
    }
    // Preserve remotes added by companion apps (agemacs, agymolden) that weren't in memory here.
    for (_name, obj) in existing_remotes {
        out_remotes.push(Value::Object(obj));
    }

    let mut existing_vpns: std::collections::HashMap<String, Map<String, Value>> =
        std::collections::HashMap::new();
    if let Some(arr) = existing.get("vpns").and_then(|v| v.as_array()) {
        for item in arr {
            if let Some(obj) = item.as_object() {
                if let Some(n) = obj.get("name").and_then(|v| v.as_str()) {
                    existing_vpns.insert(n.to_string(), obj.clone());
                }
            }
        }
    }
    let mut out_vpns: Vec<Value> = Vec::with_capacity(existing_vpns.len() + vpns.len());
    for v in vpns {
        let mut obj = existing_vpns.remove(&v.name).unwrap_or_default();
        obj.insert("name".into(), json!(v.name));
        obj.insert("server".into(), json!(v.server));
        obj.insert("protocol".into(), json!(v.protocol));
        obj.insert("kind".into(), json!(v.protocol));
        obj.insert("username".into(), json!(v.username));
        obj.insert("connect_cmd".into(), json!(v.connect_cmd));
        obj.insert("command".into(), json!(v.connect_cmd));
        obj.insert("process_match".into(), json!(v.process_match));
        out_vpns.push(Value::Object(obj));
    }
    for (_name, obj) in existing_vpns {
        out_vpns.push(Value::Object(obj));
    }

    let mut payload_map = existing.as_object().cloned().unwrap_or_default();
    payload_map.insert("version".into(), json!(1));
    payload_map.insert("remotes".into(), Value::Array(out_remotes));
    payload_map.insert("vpns".into(), Value::Array(out_vpns));
    let payload = Value::Object(payload_map);

    if let Ok(text) = serde_json::to_string_pretty(&payload) {
        let tmp = path.with_file_name(format!("remotes.json.{}.tmp", std::process::id()));
        if fs::write(&tmp, text.as_bytes()).is_ok() {
            #[cfg(unix)]
            {
                use std::os::unix::fs::PermissionsExt;
                let _ = fs::set_permissions(&tmp, fs::Permissions::from_mode(0o600));
            }
            let _ = fs::rename(&tmp, path);
        }
    }
}

pub fn save_shared_remotes(profiles: &[RemoteProfile], vpns: &[CustomVpn]) {
    save_shared_remotes_to(&shared_remotes_path(), profiles, vpns);
}

#[cfg(test)]
mod shared_remotes_tests {
    use super::*;

    #[test]
    fn test_shared_remotes_roundtrip_preserves_extra_fields_and_omits_password() {
        let tmp = std::env::temp_dir().join(format!("agyfiles_shared_rem_{}.json", std::process::id()));
        let _ = fs::remove_file(&tmp);
        fs::write(
            &tmp,
            r#"{
              "version": 1,
              "remotes": [
                {
                  "name": "HPC",
                  "protocol": "sshfs",
                  "host": "hpc.edu",
                  "user": "chem",
                  "port": 2222,
                  "remote_path": "/scratch",
                  "use_slurm": true,
                  "identity_file": "~/.ssh/id_ed25519"
                }
              ],
              "vpns": []
            }"#,
        )
        .unwrap();

        let (mut profiles, vpns) = load_shared_remotes_from(&tmp);
        assert_eq!(profiles.len(), 1);
        assert_eq!(profiles[0].host, "chem@hpc.edu");
        assert_eq!(profiles[0].port, "2222");
        profiles[0].password = "secret-pw".into();

        save_shared_remotes_to(&tmp, &profiles, &vpns);
        let saved = fs::read_to_string(&tmp).unwrap();
        assert!(!saved.contains("secret-pw"));
        assert!(saved.contains("\"use_slurm\": true"));
        assert!(saved.contains("\"identity_file\""));
        let _ = fs::remove_file(&tmp);
    }
}
