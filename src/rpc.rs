#![cfg_attr(not(feature = "egui-ui"), allow(dead_code))]
use crate::archives;
#[cfg(feature = "egui-ui")]
use crate::breeze_icons::BreezeIcon;
use crate::bulk_rename::{
    build_rename_plan, execute_rename_plan, parse_editor_rename_lines, BulkRenameMode,
    RenamePlanItem,
};
use crate::cmd_templates::{
    default_templates, extract_placeholders, render_template, templates_config_path,
};
use crate::config::AppConfig;
use crate::console::{broadcast_bytes, EmbeddedConsole};
use crate::console_highlight::{classify_output_spans, HighlightKind};
use crate::dir_sync::{compare_entries, SyncDiff};
use crate::fs_ops::{delete_paths, read_dir_entries};
use crate::git_status::query_git_dir;
use crate::kde_theme::{load_kde_palette, ThemeMode as KdeThemeMode};
use crate::remote::{
    connect_custom_vpn, disconnect_vpn, discover_ssh_config_hosts, is_mounted, list_vpns,
    mount_point_for, mount_remote, rsync_transfer, toggle_vpn, unmount_remote, RemoteProfile,
    RemoteProtocol, VpnEntry,
};
use crate::remote_edit::RemoteEditManager;
use crate::session_backup::{
    export_encrypted_backup, import_encrypted_backup, lookup_secret, store_secret,
};
use crate::smart_clean::scan_smart_clean;
use crate::tasks::{TaskManager, TaskStatus};
use crate::thumbnails::{generate_image_thumbnail, thumbnail_cache_dir};
use crate::undo::{UndoAction, UndoStack};
use crate::watcher::DirWatcher;
use serde::{Deserialize, Serialize};
use serde_json::{json, Value};
use std::collections::HashMap;
use std::io::{self, BufRead, Write};
use std::path::PathBuf;
use std::sync::mpsc::{self, RecvTimeoutError};
use std::sync::Arc;
use std::time::Duration;

#[derive(Debug, Deserialize)]
struct RpcRequest {
    #[serde(default)]
    id: Value,
    method: String,
    #[serde(default)]
    params: Value,
}

#[derive(Debug, Serialize)]
struct RpcResponse {
    id: Value,
    ok: bool,
    #[serde(skip_serializing_if = "Option::is_none")]
    result: Option<Value>,
    #[serde(skip_serializing_if = "Option::is_none")]
    error: Option<String>,
}

pub struct WorkerState {
    pub config: AppConfig,
    pub tasks: TaskManager,
    pub watcher: DirWatcher,
    pub undo_stack: UndoStack,
    pub remote_edit: RemoteEditManager,
    pub consoles: Vec<EmbeddedConsole>,
    pub events_subscribed: bool,
}

impl WorkerState {
    pub fn new() -> Self {
        Self::with_notifier(None)
    }

    pub fn with_notifier(notifier: Option<Arc<dyn Fn() + Send + Sync>>) -> Self {
        Self {
            config: AppConfig::load(),
            tasks: TaskManager::with_notifier(notifier.clone()),
            watcher: DirWatcher::with_notifier(notifier),
            undo_stack: UndoStack::default(),
            remote_edit: RemoteEditManager::default(),
            consoles: Vec::new(),
            events_subscribed: false,
        }
    }
}

fn param_str<'a>(params: &'a Value, key: &str) -> Option<&'a str> {
    params.get(key).and_then(|v| v.as_str())
}

fn param_bool(params: &Value, key: &str, default: bool) -> bool {
    params.get(key).and_then(|v| v.as_bool()).unwrap_or(default)
}

fn param_u64(params: &Value, key: &str, default: u64) -> u64 {
    params.get(key).and_then(|v| v.as_u64()).unwrap_or(default)
}

fn param_paths(params: &Value, key: &str) -> Vec<PathBuf> {
    params
        .get(key)
        .and_then(|v| v.as_array())
        .map(|arr| {
            arr.iter()
                .filter_map(|v| v.as_str().map(PathBuf::from))
                .collect()
        })
        .unwrap_or_default()
}

fn param_strings(params: &Value, key: &str) -> Vec<String> {
    params
        .get(key)
        .and_then(|v| v.as_array())
        .map(|arr| {
            arr.iter()
                .filter_map(|v| v.as_str().map(String::from))
                .collect()
        })
        .unwrap_or_default()
}

fn template_to_command(template: &str) -> String {
    template
        .replace("{{file}}", "{file}")
        .replace("{{stem}}", "{stem}")
        .replace("{{dir}}", "{dir}")
        .replace("{{selected}}", "{selected}")
}

fn parse_store_secret_params<'a>(params: &'a Value) -> Result<(&'a str, &'a str, &'a str), String> {
    let service = param_str(params, "service")
        .filter(|s| !s.is_empty())
        .unwrap_or("agyfiles");
    let account = param_str(params, "account")
        .or_else(|| param_str(params, "key"))
        .ok_or("Missing 'account'")?;
    let secret = param_str(params, "secret").ok_or("Missing 'secret'")?;
    Ok((service, account, secret))
}

fn sync_diff_label(d: SyncDiff) -> &'static str {
    match d {
        SyncDiff::OnlyHere => "OnlyHere",
        SyncDiff::NewerHere => "NewerHere",
        SyncDiff::OlderHere => "OlderHere",
        SyncDiff::Same => "Same",
    }
}

fn highlight_kind_label(k: HighlightKind) -> &'static str {
    match k {
        HighlightKind::Normal => "Normal",
        HighlightKind::Error => "Error",
        HighlightKind::Warning => "Warning",
        HighlightKind::Success => "Success",
        HighlightKind::Url => "Url",
        HighlightKind::IpAddr => "IpAddr",
        HighlightKind::ToolKeyword => "ToolKeyword",
    }
}

fn vpn_to_json(v: &VpnEntry) -> Value {
    json!({
        "name": v.name,
        "kind": v.kind,
        "active": v.active,
        "server": v.server,
        "protocol": v.protocol,
        "username": v.username,
        "connect_cmd": v.connect_cmd,
        "process_match": v.process_match,
    })
}

pub fn handle_rpc_request(state: &mut WorkerState, line: &str) -> Option<String> {
    let trimmed = line.trim();
    if trimmed.is_empty() {
        return None;
    }
    let req: RpcRequest = match serde_json::from_str(trimmed) {
        Ok(r) => r,
        Err(e) => {
            let resp = RpcResponse {
                id: Value::Null,
                ok: false,
                result: None,
                error: Some(format!("Invalid JSON-RPC request: {e}")),
            };
            return serde_json::to_string(&resp).ok();
        }
    };

    let res = dispatch_method(state, &req.method, &req.params);
    let resp = match res {
        Ok(val) => RpcResponse {
            id: req.id,
            ok: true,
            result: Some(val),
            error: None,
        },
        Err(err) => RpcResponse {
            id: req.id,
            ok: false,
            result: None,
            error: Some(err),
        },
    };
    serde_json::to_string(&resp).ok()
}

fn dispatch_method(state: &mut WorkerState, method: &str, params: &Value) -> Result<Value, String> {
    match method {
        "ping" => Ok(json!({
            "ok": true,
            "version": env!("CARGO_PKG_VERSION"),
            "pid": std::process::id(),
        })),
        "events.subscribe" => {
            let enabled = param_bool(params, "enabled", true);
            state.events_subscribed = enabled;
            Ok(json!({ "subscribed": state.events_subscribed }))
        }

        // 1. Remote & VPN (remote.rs)
        "remote.list_vpns" => {
            let vpns = list_vpns(&state.config.custom_vpns);
            Ok(json!({
                "vpns": vpns.iter().map(vpn_to_json).collect::<Vec<_>>()
            }))
        }
        "remote.connect_vpn" => {
            let name = param_str(params, "name").ok_or("Missing 'name'")?;
            let username = param_str(params, "username").unwrap_or("");
            let vpn_pass = param_str(params, "vpn_pass").unwrap_or("");
            let sudo_pass = param_str(params, "sudo_pass").unwrap_or("");
            let vpns = list_vpns(&state.config.custom_vpns);
            let entry = vpns
                .iter()
                .find(|v| v.name == name)
                .ok_or_else(|| format!("VPN '{}' not found", name))?;
            let msg = if entry.kind == "custom" {
                connect_custom_vpn(entry, username, vpn_pass, sudo_pass)?
            } else if entry.active {
                format!("VPN '{}' already connected", entry.name)
            } else {
                toggle_vpn(entry)?
            };
            Ok(json!({ "message": msg }))
        }
        "remote.disconnect_vpn" => {
            let name = param_str(params, "name").ok_or("Missing 'name'")?;
            let vpns = list_vpns(&state.config.custom_vpns);
            let entry = vpns
                .iter()
                .find(|v| v.name == name)
                .ok_or_else(|| format!("VPN '{}' not found", name))?;
            let msg = disconnect_vpn(entry)?;
            Ok(json!({ "message": msg }))
        }
        "remote.list_mounts" => {
            let mut items = Vec::new();
            let mut seen = std::collections::HashSet::new();
            let (shared_remotes, _shared_vpns) = crate::remote::load_shared_remotes();
            for sr in shared_remotes {
                if !state.config.remote_profiles.iter().any(|p| p.name == sr.name) {
                    state.config.remote_profiles.push(sr);
                }
            }
            for p in &state.config.remote_profiles {
                let mp = mount_point_for(&p.name);
                let mounted = is_mounted(&mp);
                seen.insert(p.name.clone());
                items.push(json!({
                    "name": p.name,
                    "protocol": match p.protocol { RemoteProtocol::Sshfs => "sshfs", RemoteProtocol::Ftp => "ftp" },
                    "host": p.host,
                    "remote_path": p.remote_path,
                    "port": p.port,
                    "vpn_name": p.vpn_name,
                    "mount_point": mp.to_string_lossy(),
                    "mounted": mounted,
                    "source": "profile",
                }));
            }
            for p in discover_ssh_config_hosts() {
                if seen.contains(&p.name) {
                    continue;
                }
                let mp = mount_point_for(&p.name);
                let mounted = is_mounted(&mp);
                items.push(json!({
                    "name": p.name,
                    "protocol": "sshfs",
                    "host": p.host,
                    "remote_path": p.remote_path,
                    "port": p.port,
                    "vpn_name": p.vpn_name,
                    "mount_point": mp.to_string_lossy(),
                    "mounted": mounted,
                    "source": "ssh_config",
                }));
            }
            Ok(json!({ "mounts": items }))
        }
        "remote.mount" => {
            let name = param_str(params, "name").ok_or("Missing 'name'")?;
            let existing = state
                .config
                .remote_profiles
                .iter()
                .find(|p| p.name == name)
                .cloned();
            let protocol = match param_str(params, "protocol").unwrap_or("sshfs") {
                "ftp" => RemoteProtocol::Ftp,
                _ => RemoteProtocol::Sshfs,
            };
            let profile = if let Some(mut prof) = existing {
                if let Some(h) = param_str(params, "host") {
                    if !h.is_empty() {
                        prof.host = h.to_string();
                    }
                }
                if let Some(rp) = param_str(params, "remote_path") {
                    if !rp.is_empty() {
                        prof.remote_path = rp.to_string();
                    }
                }
                prof
            } else {
                RemoteProfile {
                    name: name.to_string(),
                    protocol,
                    host: param_str(params, "host").unwrap_or(name).to_string(),
                    remote_path: param_str(params, "remote_path").unwrap_or(".").to_string(),
                    port: param_str(params, "port").unwrap_or("").to_string(),
                    vpn_name: param_str(params, "vpn_name").unwrap_or("").to_string(),
                    password: String::new(),
                }
            };
            let pw = param_str(params, "password");
            let mp = mount_remote(&profile, pw)?;
            Ok(json!({ "mount_point": mp.to_string_lossy() }))
        }
        "remote.unmount" => {
            let mp = if let Some(path) = param_str(params, "mount_point") {
                PathBuf::from(path)
            } else if let Some(name) = param_str(params, "name") {
                mount_point_for(name)
            } else {
                return Err("Missing 'mount_point' or 'name'".into());
            };
            let msg = unmount_remote(&mp)?;
            Ok(json!({ "message": msg }))
        }
        "remote.rsync" => {
            let sources = param_paths(params, "sources");
            let dest = param_str(params, "dest_dir")
                .or_else(|| param_str(params, "dest"))
                .ok_or("Missing 'dest_dir'")?;
            let exclude_scratch =
                param_bool(params, "exclude_scratch", state.config.rsync_exclude_scratch);
            let msg = rsync_transfer(&sources, &PathBuf::from(dest), exclude_scratch)?;
            Ok(json!({ "message": msg }))
        }

        // 2. Git Status (git_status.rs)
        "git.status" => {
            let dir = param_str(params, "dir").ok_or("Missing 'dir'")?;
            if let Some(info) = query_git_dir(&PathBuf::from(dir)) {
                let mut statuses = serde_json::Map::new();
                for (path, st) in info.statuses {
                    statuses.insert(path.to_string_lossy().to_string(), json!(st.badge()));
                }
                Ok(json!({
                    "is_repo": true,
                    "repo_root": info.repo_root.to_string_lossy(),
                    "branch": info.branch,
                    "statuses": statuses,
                }))
            } else {
                Ok(json!({
                    "is_repo": false,
                    "repo_root": Value::Null,
                    "branch": "",
                    "statuses": {},
                }))
            }
        }

        // 3. Smart Clean (smart_clean.rs)
        "clean.scan" => {
            let root = param_str(params, "root").ok_or("Missing 'root'")?;
            let custom_pats = param_strings(params, "patterns");
            let patterns = if custom_pats.is_empty() {
                &state.config.smart_clean_patterns
            } else {
                &custom_pats
            };
            let cands = scan_smart_clean(&PathBuf::from(root), patterns);
            let list: Vec<Value> = cands
                .into_iter()
                .map(|c| {
                    json!({
                        "path": c.path.to_string_lossy(),
                        "rel_path": c.rel_path,
                        "reason": c.reason,
                        "size": c.size,
                        "is_dir": c.is_dir,
                        "selected": c.selected,
                    })
                })
                .collect();
            Ok(json!({ "candidates": list }))
        }
        "clean.trash" => {
            let paths = param_paths(params, "paths");
            let permanent = param_bool(params, "permanent", false);
            let removed = delete_paths(&paths, permanent)?;
            Ok(json!({ "removed": removed }))
        }

        // 4. Bulk Rename (bulk_rename.rs)
        "rename.plan" => {
            let paths = param_paths(params, "paths");
            let mode_str = param_str(params, "mode").unwrap_or("find_replace");
            let mode = if mode_str == "template" {
                BulkRenameMode::Template {
                    pattern: param_str(params, "pattern")
                        .unwrap_or("{name}_{###}.{ext}")
                        .to_string(),
                    start: param_u64(params, "start", 1) as usize,
                    step: param_u64(params, "step", 1).max(1) as usize,
                }
            } else {
                BulkRenameMode::FindReplace {
                    find: param_str(params, "find").unwrap_or("").to_string(),
                    replace: param_str(params, "replace").unwrap_or("").to_string(),
                    use_regex: param_bool(params, "use_regex", false),
                    case_sensitive: param_bool(params, "case_sensitive", false),
                }
            };
            let items = build_rename_plan(&paths, &mode)?;
            let serialized: Vec<Value> = items
                .into_iter()
                .map(|it| {
                    json!({
                        "src": it.src.to_string_lossy(),
                        "old_name": it.old_name,
                        "new_name": it.new_name,
                        "dst": it.dst.to_string_lossy(),
                        "error": it.error,
                    })
                })
                .collect();
            Ok(json!({ "items": serialized }))
        }
        "rename.parse_lines" => {
            let originals = param_strings(params, "originals");
            let edited_lines = param_strings(params, "edited_lines");
            let pairs = parse_editor_rename_lines(&originals, &edited_lines)?;
            Ok(json!({ "pairs": pairs }))
        }
        "rename.execute" => {
            let arr = params
                .get("items")
                .and_then(|v| v.as_array())
                .ok_or("Missing 'items' array")?;
            let mut plan = Vec::with_capacity(arr.len());
            for item in arr {
                let src = PathBuf::from(item.get("src").and_then(|v| v.as_str()).unwrap_or(""));
                let dst = PathBuf::from(item.get("dst").and_then(|v| v.as_str()).unwrap_or(""));
                let old_name = item
                    .get("old_name")
                    .and_then(|v| v.as_str())
                    .unwrap_or("")
                    .to_string();
                let new_name = item
                    .get("new_name")
                    .and_then(|v| v.as_str())
                    .unwrap_or("")
                    .to_string();
                let error = item
                    .get("error")
                    .and_then(|v| v.as_str())
                    .map(String::from);
                plan.push(RenamePlanItem {
                    src,
                    old_name,
                    new_name,
                    dst,
                    error,
                });
            }
            let count = execute_rename_plan(&plan)?;
            for it in &plan {
                if it.src != it.dst {
                    state.undo_stack.push(UndoAction::Rename {
                        from: it.src.clone(),
                        to: it.dst.clone(),
                    });
                }
            }
            Ok(json!({ "renamed": count }))
        }

        // 5. Dir Sync (dir_sync.rs)
        "sync.compare" => {
            let left_dir = PathBuf::from(param_str(params, "left_dir").ok_or("Missing 'left_dir'")?);
            let right_dir =
                PathBuf::from(param_str(params, "right_dir").ok_or("Missing 'right_dir'")?);
            let show_hidden = param_bool(params, "show_hidden", state.config.show_hidden);
            let left_entries = read_dir_entries(&left_dir, show_hidden)?;
            let right_entries = read_dir_entries(&right_dir, show_hidden)?;
            let cmp = compare_entries(&left_entries, &right_entries);
            let left_map: HashMap<String, &str> = cmp
                .left_map
                .into_iter()
                .map(|(k, v)| (k, sync_diff_label(v)))
                .collect();
            let right_map: HashMap<String, &str> = cmp
                .right_map
                .into_iter()
                .map(|(k, v)| (k, sync_diff_label(v)))
                .collect();
            Ok(json!({
                "left_map": left_map,
                "right_map": right_map,
                "only_left": cmp.only_left.iter().map(|p| p.to_string_lossy()).collect::<Vec<_>>(),
                "only_right": cmp.only_right.iter().map(|p| p.to_string_lossy()).collect::<Vec<_>>(),
                "newer_left": cmp.newer_left.iter().map(|p| p.to_string_lossy()).collect::<Vec<_>>(),
                "newer_right": cmp.newer_right.iter().map(|p| p.to_string_lossy()).collect::<Vec<_>>(),
            }))
        }

        // 6. Undo / Redo (undo.rs)
        "undo.push" => {
            let kind = param_str(params, "kind").ok_or("Missing 'kind'")?;
            let act = match kind {
                "rename" => UndoAction::Rename {
                    from: PathBuf::from(param_str(params, "from").ok_or("Missing 'from'")?),
                    to: PathBuf::from(param_str(params, "to").ok_or("Missing 'to'")?),
                },
                "move" => UndoAction::Move {
                    from: PathBuf::from(param_str(params, "from").ok_or("Missing 'from'")?),
                    to: PathBuf::from(param_str(params, "to").ok_or("Missing 'to'")?),
                },
                "create_dir" => UndoAction::CreateDir {
                    path: PathBuf::from(param_str(params, "path").ok_or("Missing 'path'")?),
                },
                other => return Err(format!("Unknown undo kind: {other}")),
            };
            state.undo_stack.push(act);
            Ok(json!({ "ok": true }))
        }
        "undo.undo" => {
            let res = state
                .undo_stack
                .undo()
                .map_err(|e| format!("Undo failed: {e}"))?;
            Ok(json!({
                "performed": res.is_some(),
                "message": res,
            }))
        }
        "undo.redo" => {
            let res = state
                .undo_stack
                .redo()
                .map_err(|e| format!("Redo failed: {e}"))?;
            Ok(json!({
                "performed": res.is_some(),
                "message": res,
            }))
        }

        // 7. Tasks (tasks.rs)
        "tasks.start_copy" | "tasks.start_move" => {
            let is_move = method == "tasks.start_move";
            let sources = param_paths(params, "sources");
            if sources.is_empty() {
                return Err("No sources provided".into());
            }
            let dest_dir =
                PathBuf::from(param_str(params, "dest_dir").ok_or("Missing 'dest_dir'")?);
            let overwrite = param_bool(params, "overwrite", false);
            let id = state
                .tasks
                .spawn_copy_or_move(sources, dest_dir, is_move, overwrite);
            Ok(json!({ "id": id }))
        }
        "tasks.start_compress" => {
            let sources = param_paths(params, "sources");
            let dest_dir =
                PathBuf::from(param_str(params, "dest_dir").ok_or("Missing 'dest_dir'")?);
            let id = state.tasks.spawn_compress(sources, dest_dir);
            Ok(json!({ "id": id }))
        }
        "tasks.start_extract" => {
            let archive_path =
                PathBuf::from(param_str(params, "archive_path").ok_or("Missing 'archive_path'")?);
            let id = state.tasks.spawn_extract(archive_path);
            Ok(json!({ "id": id }))
        }
        "tasks.poll" => {
            let (_last_msg, _running, payload) = build_tasks_poll_payload(state);
            Ok(payload)
        }
        "tasks.cancel" => {
            let id = param_u64(params, "id", 0);
            state.tasks.cancel(id);
            Ok(json!({ "ok": true }))
        }
        "tasks.clear_finished" => {
            state.tasks.clear_finished();
            Ok(json!({ "ok": true }))
        }

        // 8. Watcher (watcher.rs)
        "watcher.watch" => {
            let dirs = param_paths(params, "dirs");
            let count = dirs.len();
            state.watcher.watch_dirs(&dirs);
            Ok(json!({ "watched": count }))
        }
        "watcher.poll" => {
            let ms = param_u64(params, "debounce_ms", 120);
            let changed = state.watcher.poll_changed(Duration::from_millis(ms));
            Ok(json!({
                "changed": changed.iter().map(|p| p.to_string_lossy()).collect::<Vec<_>>()
            }))
        }

        // Auxiliary modules wired cleanly to eliminate dead-code warnings
        "archive.is_archive" => {
            let path = PathBuf::from(param_str(params, "path").ok_or("Missing 'path'")?);
            Ok(json!({ "is_archive": archives::is_archive(&path) }))
        }
        "archive.list" => {
            let path = PathBuf::from(param_str(params, "path").ok_or("Missing 'path'")?);
            let entries = archives::list_archive(&path)?;
            Ok(json!({ "entries": entries }))
        }
        "archive.extract_here" => {
            let path = PathBuf::from(param_str(params, "path").ok_or("Missing 'path'")?);
            archives::extract_here(&path)?;
            Ok(json!({ "ok": true }))
        }
        "thumb.cache_dir" => Ok(json!({
            "cache_dir": thumbnail_cache_dir().map(|p| p.to_string_lossy().to_string())
        })),
        "thumb.generate" => {
            let path = PathBuf::from(param_str(params, "path").ok_or("Missing 'path'")?);
            let size = param_u64(params, "size", 96).clamp(16, 512) as u32;
            let out = generate_image_thumbnail(&path, size);
            Ok(json!({
                "thumb_path": out.map(|p| p.to_string_lossy().to_string())
            }))
        }
        "templates.list" => {
            let templates: Vec<Value> = default_templates()
                .into_iter()
                .map(|t| {
                    let command = template_to_command(&t.template);
                    json!({
                        "name": t.name,
                        "category": t.category,
                        "template": t.template,
                        "command": command,
                        "description": t.description,
                    })
                })
                .collect();
            Ok(json!({
                "config_path": templates_config_path().map(|p| p.to_string_lossy().to_string()),
                "templates": templates,
            }))
        }
        "templates.render" => {
            let template = param_str(params, "template").ok_or("Missing 'template'")?;
            let placeholders = extract_placeholders(template);
            let mut values = HashMap::new();
            if let Some(obj) = params.get("values").and_then(|v| v.as_object()) {
                for (k, v) in obj {
                    if let Some(s) = v.as_str() {
                        values.insert(k.clone(), s.to_string());
                    }
                }
            }
            let rendered = render_template(template, &values);
            Ok(json!({
                "placeholders": placeholders,
                "rendered": rendered,
            }))
        }
        "console.highlight_line" => {
            let line = param_str(params, "line").unwrap_or("");
            let dark = param_bool(params, "dark", true);
            let spans = classify_output_spans(line);
            let out: Vec<Value> = spans
                .into_iter()
                .map(|(text, kind)| {
                    let (r, g, b) = kind.rgb(dark);
                    json!({
                        "text": text,
                        "kind": highlight_kind_label(kind),
                        "color": format!("#{:02x}{:02x}{:02x}", r, g, b),
                    })
                })
                .collect();
            Ok(json!({ "spans": out }))
        }
        "console.broadcast" => {
            let data = param_str(params, "data").unwrap_or("");
            let enable = param_bool(params, "enable", true);
            for c in &mut state.consoles {
                c.broadcast_mode = enable;
            }
            if state.consoles.iter().any(|c| c.broadcast_mode) && !data.is_empty() {
                broadcast_bytes(&mut state.consoles, data.as_bytes());
            }
            Ok(json!({ "sessions": state.consoles.len() }))
        }
        "remote_edit.download" => {
            let host = param_str(params, "host").ok_or("Missing 'host'")?;
            let remote_path = param_str(params, "remote_path").ok_or("Missing 'remote_path'")?;
            let port = param_str(params, "port").unwrap_or("");
            let cache_dir = directories::ProjectDirs::from("com", "agyapps", "agyfiles")
                .map(|d| d.cache_dir().to_path_buf())
                .unwrap_or_else(std::env::temp_dir);
            let local = state
                .remote_edit
                .download_for_edit(&cache_dir, host, remote_path, port)?;
            Ok(json!({ "local_path": local.to_string_lossy() }))
        }
        "remote_edit.poll_sync" => {
            let messages = state.remote_edit.poll_and_sync_changes();
            Ok(json!({ "messages": messages }))
        }
        "backup.store_secret" => {
            let (service, account, secret) = parse_store_secret_params(params)?;
            store_secret(service, account, secret)?;
            Ok(json!({ "ok": true }))
        }
        "backup.lookup_secret" => {
            let service = param_str(params, "service")
                .filter(|s| !s.is_empty())
                .unwrap_or("agyfiles");
            let account = param_str(params, "account")
                .or_else(|| param_str(params, "key"))
                .ok_or("Missing 'account'")?;
            let secret = lookup_secret(service, account)?;
            Ok(json!({ "secret": secret }))
        }
        "backup.export" => {
            let out_path = PathBuf::from(
                param_str(params, "out_path")
                    .or_else(|| param_str(params, "path"))
                    .ok_or("Missing 'out_path'")?,
            );
            let passphrase = param_str(params, "passphrase").unwrap_or("");
            let json_owned: String;
            let json_text = match param_str(params, "json_text") {
                Some(s) => s,
                None => {
                    json_owned = serde_json::to_string_pretty(&state.config)
                        .map_err(|e| format!("Failed to serialize config: {e}"))?;
                    &json_owned
                }
            };
            if let Some(parent) = out_path.parent() {
                if !parent.as_os_str().is_empty() {
                    let _ = std::fs::create_dir_all(parent);
                }
            }
            if passphrase.is_empty() {
                std::fs::write(&out_path, json_text.as_bytes())
                    .map_err(|e| format!("Failed to write backup: {e}"))?;
            } else {
                export_encrypted_backup(json_text.as_bytes(), passphrase, &out_path)?;
            }
            Ok(json!({ "ok": true, "path": out_path.to_string_lossy() }))
        }
        "backup.import" => {
            let in_path = PathBuf::from(
                param_str(params, "in_path")
                    .or_else(|| param_str(params, "path"))
                    .ok_or("Missing 'in_path'")?,
            );
            let passphrase = param_str(params, "passphrase").unwrap_or("");
            let apply = param_bool(params, "apply", true);
            if passphrase.is_empty() {
                let text = std::fs::read_to_string(&in_path)
                    .map_err(|e| format!("Failed to read backup: {e}"))?;
                let parsed: Value = serde_json::from_str(&text)
                    .map_err(|e| format!("Invalid backup JSON: {e}"))?;
                if apply {
                    if let Ok(cfg) = serde_json::from_str::<AppConfig>(&text) {
                        state.config = cfg;
                        state.config.save();
                    }
                }
                Ok(parsed)
            } else {
                let raw = import_encrypted_backup(&in_path, passphrase)?;
                let text = String::from_utf8_lossy(&raw).to_string();
                if apply {
                    if let Ok(cfg) = serde_json::from_str::<AppConfig>(&text) {
                        state.config = cfg;
                        state.config.save();
                    }
                }
                Ok(json!({ "json_text": text, "applied": apply }))
            }
        }
        "theme.info" => {
            let mode = param_str(params, "mode")
                .map(KdeThemeMode::from_str)
                .unwrap_or(KdeThemeMode::SystemKde);
            let pal = load_kde_palette().unwrap_or_default();
            #[cfg(feature = "egui-ui")]
            let icon_count = [
                BreezeIcon::ViewDetails,
                BreezeIcon::ViewCompact,
                BreezeIcon::ViewGrid,
                BreezeIcon::ViewColumns,
                BreezeIcon::Undo,
            ]
            .len();
            #[cfg(not(feature = "egui-ui"))]
            let icon_count = 5usize;
            Ok(json!({
                "mode": mode.as_str(),
                "is_dark": pal.is_dark,
                "accent": format!("#{:02x}{:02x}{:02x}", pal.accent.r(), pal.accent.g(), pal.accent.b()),
                "icon_count": icon_count,
            }))
        }

        // Parity endpoints shared with the egui app config (remote profiles,
        // custom VPNs, delete analysis, trash restore, disconnect-all).
        "fs.analyze_delete" => {
            let paths = param_paths(params, "paths");
            let w = crate::fs_ops::analyze_delete(&paths);
            Ok(json!({
                "item_count": w.item_count,
                "total_bytes": w.total_bytes,
                "has_non_empty_dir": w.has_non_empty_dir,
                "has_git_repo": w.has_git_repo,
                "sensitive_items": w.sensitive_items,
            }))
        }
        "fs.delete" => {
            let paths = param_paths(params, "paths");
            let permanent = param_bool(params, "permanent", false);
            let n = delete_paths(&paths, permanent)?;
            Ok(json!({ "count": n }))
        }
        "fs.restore_trashed" => {
            let paths = param_paths(params, "paths");
            let n = crate::fs_ops::restore_trashed_paths(&paths)?;
            Ok(json!({ "count": n }))
        }
        "config.list_remotes" => {
            let (shared_remotes, shared_vpns) = crate::remote::load_shared_remotes();
            for sr in shared_remotes {
                state.config.remote_profiles.retain(|p| p.name != sr.name);
                state.config.remote_profiles.push(sr);
            }
            for sv in shared_vpns {
                state.config.custom_vpns.retain(|v| v.name != sv.name);
                state.config.custom_vpns.push(sv);
            }
            Ok(json!({
                "profiles": state.config.remote_profiles.iter().map(|p| json!({
                    "name": p.name,
                    "protocol": match p.protocol { RemoteProtocol::Sshfs => "sshfs", RemoteProtocol::Ftp => "ftp" },
                    "host": p.host,
                    "remote_path": p.remote_path,
                    "port": p.port,
                    "vpn_name": p.vpn_name,
                })).collect::<Vec<_>>(),
                "custom_vpns": state.config.custom_vpns.iter().map(|v| json!({
                    "name": v.name, "server": v.server, "protocol": v.protocol,
                    "username": v.username, "connect_cmd": v.connect_cmd,
                    "process_match": v.process_match,
                })).collect::<Vec<_>>(),
            }))
        }
        "config.add_remote" => {
            let name = param_str(params, "name").unwrap_or("").trim().to_string();
            let host = param_str(params, "host").unwrap_or("").trim().to_string();
            if host.is_empty() {
                return Err("Missing 'host'".into());
            }
            let name = if name.is_empty() { host.clone() } else { name };
            let port_str = params
                .get("port")
                .and_then(|v| {
                    v.as_str()
                        .map(|s| s.to_string())
                        .or_else(|| v.as_u64().map(|n| n.to_string()))
                })
                .unwrap_or_default();
            let prof = RemoteProfile {
                name: name.clone(),
                protocol: match param_str(params, "protocol").unwrap_or("sshfs") {
                    "ftp" => RemoteProtocol::Ftp,
                    _ => RemoteProtocol::Sshfs,
                },
                host,
                remote_path: param_str(params, "remote_path").unwrap_or(".").to_string(),
                port: port_str,
                vpn_name: param_str(params, "vpn_name").unwrap_or("").to_string(),
                password: String::new(),
            };
            state.config.remote_profiles.retain(|p| p.name != name);
            state.config.remote_profiles.push(prof);
            if param_bool(params, "persist", true) {
                state.config.save();
            }
            Ok(json!({ "name": name }))
        }
        "config.remove_remote" => {
            let name = param_str(params, "name").ok_or("Missing 'name'")?;
            let before = state.config.remote_profiles.len();
            state.config.remote_profiles.retain(|p| p.name != name);
            if param_bool(params, "persist", true) {
                state.config.save();
            }
            Ok(json!({ "removed": before - state.config.remote_profiles.len() }))
        }
        "config.add_vpn" => {
            let name = param_str(params, "name").unwrap_or("").trim().to_string();
            if name.is_empty() {
                return Err("Missing 'name'".into());
            }
            let cv = crate::remote::CustomVpn {
                name: name.clone(),
                server: param_str(params, "server").unwrap_or("").to_string(),
                protocol: param_str(params, "protocol").unwrap_or("").to_string(),
                username: param_str(params, "username").unwrap_or("").to_string(),
                connect_cmd: param_str(params, "connect_cmd").unwrap_or("").to_string(),
                process_match: param_str(params, "process_match").unwrap_or("").to_string(),
            };
            state.config.custom_vpns.retain(|v| v.name != name);
            state.config.custom_vpns.push(cv);
            if param_bool(params, "persist", true) {
                state.config.save();
            }
            Ok(json!({ "name": name }))
        }
        "config.remove_vpn" => {
            let name = param_str(params, "name").ok_or("Missing 'name'")?;
            let before = state.config.custom_vpns.len();
            state.config.custom_vpns.retain(|v| v.name != name);
            if param_bool(params, "persist", true) {
                state.config.save();
            }
            Ok(json!({ "removed": before - state.config.custom_vpns.len() }))
        }
        "remote.disconnect_all" => {
            let mut msgs = Vec::new();
            let mut names: Vec<String> =
                state.config.remote_profiles.iter().map(|p| p.name.clone()).collect();
            names.extend(discover_ssh_config_hosts().into_iter().map(|p| p.name));
            names.sort();
            names.dedup();
            for n in names {
                let mp = mount_point_for(&n);
                if is_mounted(&mp) {
                    msgs.push(unmount_remote(&mp).unwrap_or_else(|e| e));
                }
            }
            for v in list_vpns(&state.config.custom_vpns).iter().filter(|v| v.active) {
                msgs.push(disconnect_vpn(v).unwrap_or_else(|e| e));
            }
            Ok(json!({ "message": "Disconnected all remotes & VPNs", "details": msgs }))
        }

        other => Err(format!("Unknown RPC method: {other}")),
    }
}

fn build_tasks_poll_payload(state: &mut WorkerState) -> (Option<String>, usize, Value) {
    let last_msg = state.tasks.poll();
    let running = state.tasks.running_count();
    let list: Vec<Value> = state
        .tasks
        .snapshots()
        .iter()
        .map(|t| {
            let (st, detail) = match &t.status {
                TaskStatus::Running => ("running", String::new()),
                TaskStatus::Completed(m) => ("completed", m.clone()),
                TaskStatus::Failed(m) => ("failed", m.clone()),
                TaskStatus::Cancelled => ("cancelled", "Cancelled".into()),
            };
            json!({
                "id": t.id,
                "label": t.label,
                "done": t.done,
                "total": t.total,
                "current_item": t.current_item,
                "status": st,
                "detail": detail,
            })
        })
        .collect();
    let payload = json!({
        "last_message": last_msg,
        "running_count": running,
        "tasks": list,
    });
    (last_msg, running, payload)
}

pub fn run_worker() -> i32 {
    enum WorkerSignal {
        RpcLine(String),
        StdinClosed,
        Wake,
    }

    let (sig_tx, sig_rx) = mpsc::channel::<WorkerSignal>();
    let stdin_tx = sig_tx.clone();
    std::thread::spawn(move || {
        let stdin = io::stdin();
        for line_res in stdin.lock().lines() {
            match line_res {
                Ok(line) => {
                    if stdin_tx.send(WorkerSignal::RpcLine(line)).is_err() {
                        break;
                    }
                }
                Err(_) => break,
            }
        }
        let _ = stdin_tx.send(WorkerSignal::StdinClosed);
    });

    let wake_tx = sig_tx;
    let wake_cb: Arc<dyn Fn() + Send + Sync> = Arc::new(move || {
        let _ = wake_tx.send(WorkerSignal::Wake);
    });

    let mut state = WorkerState::with_notifier(Some(wake_cb));
    let mut stdout = io::stdout().lock();

    loop {
        let signal = if state.events_subscribed && state.watcher.has_pending() {
            match sig_rx.recv_timeout(Duration::from_millis(120)) {
                Ok(s) => s,
                Err(RecvTimeoutError::Timeout) => WorkerSignal::Wake,
                Err(RecvTimeoutError::Disconnected) => break,
            }
        } else {
            match sig_rx.recv() {
                Ok(s) => s,
                Err(_) => break,
            }
        };

        match signal {
            WorkerSignal::RpcLine(line) => {
                if let Some(resp) = handle_rpc_request(&mut state, &line) {
                    if writeln!(stdout, "{resp}").is_err() || stdout.flush().is_err() {
                        break;
                    }
                }
            }
            WorkerSignal::StdinClosed => break,
            WorkerSignal::Wake => {
                if !state.events_subscribed {
                    continue;
                }
                state.watcher.drain_incoming();
                let changed = state.watcher.poll_changed(Duration::from_millis(120));
                if !changed.is_empty() {
                    let dirs: Vec<String> = changed
                        .iter()
                        .map(|p| p.to_string_lossy().to_string())
                        .collect();
                    let ev = json!({ "event": "dirs_changed", "dirs": dirs });
                    if writeln!(stdout, "{ev}").is_err() || stdout.flush().is_err() {
                        break;
                    }
                }
                let (last_msg, running, payload) = build_tasks_poll_payload(&mut state);
                if last_msg.is_some() || running > 0 {
                    let ev = json!({ "event": "tasks_updated", "data": payload });
                    if writeln!(stdout, "{ev}").is_err() || stdout.flush().is_err() {
                        break;
                    }
                }
            }
        }
    }
    0
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;
    use std::time::{SystemTime, UNIX_EPOCH};

    fn make_temp_dir(tag: &str) -> PathBuf {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let dir = std::env::temp_dir().join(format!("agyfiles_rpc_{tag}_{nanos}"));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    fn call(state: &mut WorkerState, id: u64, method: &str, params: Value) -> Value {
        let req = json!({ "id": id, "method": method, "params": params }).to_string();
        let raw = handle_rpc_request(state, &req).expect("response expected");
        serde_json::from_str(&raw).expect("valid json response")
    }

    #[test]
    fn test_rpc_ping_and_core_engines() {
        let dir = make_temp_dir("core");
        let left = dir.join("left");
        let right = dir.join("right");
        fs::create_dir_all(&left).unwrap();
        fs::create_dir_all(&right).unwrap();
        fs::write(left.join("a.txt"), "hello").unwrap();
        fs::write(left.join("junk.tmp"), "tmp").unwrap();

        let mut state = WorkerState::new();

        let p = call(&mut state, 1, "ping", json!({}));
        assert_eq!(p["ok"], true);

        let clean = call(
            &mut state,
            2,
            "clean.scan",
            json!({ "root": left.to_string_lossy() }),
        );
        assert_eq!(clean["ok"], true);
        assert_eq!(clean["result"]["candidates"].as_array().unwrap().len(), 1);

        let cmp = call(
            &mut state,
            3,
            "sync.compare",
            json!({ "left_dir": left.to_string_lossy(), "right_dir": right.to_string_lossy() }),
        );
        assert_eq!(cmp["ok"], true);
        assert_eq!(cmp["result"]["only_left"].as_array().unwrap().len(), 2);

        let plan = call(
            &mut state,
            4,
            "rename.plan",
            json!({
                "paths": [left.join("a.txt").to_string_lossy()],
                "mode": "find_replace",
                "find": "a.txt",
                "replace": "b.txt"
            }),
        );
        assert_eq!(plan["ok"], true);
        let exec = call(
            &mut state,
            5,
            "rename.execute",
            json!({ "items": plan["result"]["items"] }),
        );
        assert_eq!(exec["result"]["renamed"], 1);
        assert!(left.join("b.txt").exists());

        let undo = call(&mut state, 6, "undo.undo", json!({}));
        assert_eq!(undo["result"]["performed"], true);
        assert!(left.join("a.txt").exists());

        let redo = call(&mut state, 7, "undo.redo", json!({}));
        assert_eq!(redo["result"]["performed"], true);
        assert!(left.join("b.txt").exists());

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn test_rpc_tasks_watcher_templates_and_highlight() {
        let dir = make_temp_dir("aux");
        let src = dir.join("src");
        let dst = dir.join("dst");
        fs::create_dir_all(&src).unwrap();
        fs::create_dir_all(&dst).unwrap();
        let f = src.join("sample.txt");
        fs::write(&f, "data").unwrap();

        let mut state = WorkerState::new();
        let w = call(
            &mut state,
            10,
            "watcher.watch",
            json!({ "dirs": [src.to_string_lossy()] }),
        );
        assert_eq!(w["result"]["watched"], 1);

        let started = call(
            &mut state,
            11,
            "tasks.start_copy",
            json!({ "sources": [f.to_string_lossy()], "dest_dir": dst.to_string_lossy() }),
        );
        assert_eq!(started["ok"], true);
        for _ in 0..50 {
            let polled = call(&mut state, 12, "tasks.poll", json!({}));
            if polled["result"]["running_count"] == 0 {
                break;
            }
            std::thread::sleep(Duration::from_millis(10));
        }
        assert!(dst.join("sample.txt").exists());

        let hl = call(
            &mut state,
            13,
            "console.highlight_line",
            json!({ "line": "ERROR at 127.0.0.1", "dark": true }),
        );
        assert_eq!(hl["ok"], true);
        assert!(hl["result"]["spans"].as_array().unwrap().len() >= 2);

        let tpl = call(
            &mut state,
            14,
            "templates.render",
            json!({ "template": "echo {{msg}}", "values": { "msg": "ok" } }),
        );
        assert_eq!(tpl["result"]["rendered"], "echo ok");

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn test_rpc_contract_mismatches() {
        let dir = make_temp_dir("contracts");
        let src_file = dir.join("payload.txt");
        let dst_dir = dir.join("dst");
        fs::create_dir_all(&dst_dir).unwrap();
        fs::write(&src_file, "hello").unwrap();

        let mut state = WorkerState::new();

        // 1. remote.rsync accepts "dest" in addition to "dest_dir"
        let rsync_empty = call(
            &mut state,
            20,
            "remote.rsync",
            json!({ "sources": [], "dest": dst_dir.to_string_lossy() }),
        );
        assert_eq!(rsync_empty["ok"], false);
        assert_eq!(rsync_empty["error"], "No items selected");

        let rsync_real = call(
            &mut state,
            21,
            "remote.rsync",
            json!({
                "sources": [src_file.to_string_lossy()],
                "dest": dst_dir.to_string_lossy(),
            }),
        );
        if rsync_real["ok"] == true {
            assert!(dst_dir.join("payload.txt").exists());
        } else {
            let err = rsync_real["error"].as_str().unwrap_or("");
            assert!(!err.contains("Missing 'dest_dir'"));
        }

        // 2. backup.store_secret defaults "service" to "agyfiles" and accepts "key"
        let secret_params = json!({ "key": "work-cluster", "secret": "pw123" });
        let parsed_secret =
            parse_store_secret_params(&secret_params).expect("key + omitted service should parse");
        assert_eq!(parsed_secret, ("agyfiles", "work-cluster", "pw123"));

        let missing_sec = call(
            &mut state,
            22,
            "backup.store_secret",
            json!({ "key": "work-cluster" }),
        );
        assert_eq!(missing_sec["ok"], false);
        assert_eq!(missing_sec["error"], "Missing 'secret'");

        // 3. backup.export & backup.import accept "path", default json_text to config, and handle plain JSON when passphrase omitted/empty
        let plain_bak = dir.join("backup.json");
        let exp_plain = call(
            &mut state,
            23,
            "backup.export",
            json!({ "path": plain_bak.to_string_lossy() }),
        );
        assert_eq!(exp_plain["ok"], true);
        assert!(plain_bak.is_file());

        let imp_plain = call(
            &mut state,
            24,
            "backup.import",
            json!({ "path": plain_bak.to_string_lossy() }),
        );
        assert_eq!(imp_plain["ok"], true);
        assert!(imp_plain["result"].is_object());
        assert_eq!(imp_plain["result"]["editor_cmd"], state.config.editor_cmd);

        let enc_bak = dir.join("backup.enc");
        let exp_enc = call(
            &mut state,
            25,
            "backup.export",
            json!({
                "out_path": enc_bak.to_string_lossy(),
                "json_text": "{\"custom\":42}",
                "passphrase": "unit-test-passphrase",
            }),
        );
        if exp_enc["ok"] == true {
            let imp_enc = call(
                &mut state,
                26,
                "backup.import",
                json!({
                    "in_path": enc_bak.to_string_lossy(),
                    "passphrase": "unit-test-passphrase",
                }),
            );
            assert_eq!(imp_enc["ok"], true);
            assert_eq!(imp_enc["result"]["json_text"], "{\"custom\":42}");
        }

        // 4. templates.list includes "command" alongside "template" and converts {{file}}/{{stem}}/{{dir}}/{{selected}}
        let tlist = call(&mut state, 27, "templates.list", json!({}));
        assert_eq!(tlist["ok"], true);
        let arr = tlist["result"]["templates"].as_array().unwrap();
        assert!(!arr.is_empty());
        for item in arr {
            assert!(item.get("template").and_then(|v| v.as_str()).is_some());
            let cmd = item
                .get("command")
                .and_then(|v| v.as_str())
                .expect("command field must be present");
            assert!(!cmd.is_empty());
        }
        assert_eq!(
            template_to_command("run {{file}} {{stem}} {{dir}} {{selected}}"),
            "run {file} {stem} {dir} {selected}"
        );

        let _ = fs::remove_dir_all(&dir);
    }
}
