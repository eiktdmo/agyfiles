#![cfg_attr(not(feature = "egui-ui"), allow(dead_code))]
use crate::remote::{CustomVpn, RemoteProfile};
use directories::ProjectDirs;
use serde::{Deserialize, Serialize};
use std::fs;
use std::path::PathBuf;

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum ThemeMode {
    Dark,
    Light,
}

impl ThemeMode {
    pub fn toggle(&mut self) {
        *self = match self {
            Self::Dark => Self::Light,
            Self::Light => Self::Dark,
        };
    }
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum DateFormat {
    Relative,
    Iso,
    Short,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq, Serialize, Deserialize)]
pub enum ViewMode {
    Details,
    Icons,
    Compact,
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct Hotkeys {
    pub dual_pane: String,
    pub switch_pane: String,
    pub mark_toggle: String,
    pub select_all: String,
    pub copy_to_other: String,
    pub move_to_other: String,
    pub sync_to_other: String,
    pub run_calc: String,
    pub toggle_tail: String,
    pub yank_path: String,
    pub toggle_exec: String,
    pub permissions: String,
    pub focus_filter: String,
    pub edit_path: String,
    pub toggle_preview: String,
    pub toggle_console: String,
    pub open_editor: String,
    pub open_glint: String,
    pub trash_delete: String,
    pub undo_delete: String,
    pub new_folder: String,
    pub rename: String,
    pub toggle_hidden: String,
    pub parent_dir: String,
    pub refresh: String,
    pub quit: String,
    pub go_top: String,
    pub go_bottom: String,
    pub half_page_up: String,
    pub half_page_down: String,
    pub invert_selection: String,
    pub unmark_all: String,
    pub yank_files: String,
    pub cut_files: String,
    pub paste_files: String,
    pub jump_search: String,
    pub next_match: String,
    pub prev_match: String,
    pub shell_cmd: String,
    pub quick_jump: String,
    pub dir_sizes: String,
    pub visual_select: String,
    pub compare_panes: String,
}

impl Default for Hotkeys {
    fn default() -> Self {
        Self {
            dual_pane: "F3, Ctrl+X 3".into(),
            switch_pane: "Ctrl+Tab".into(),
            mark_toggle: "Space".into(),
            select_all: "Ctrl+A".into(),
            copy_to_other: "C".into(),
            move_to_other: "M".into(),
            sync_to_other: "S".into(),
            run_calc: "R".into(),
            toggle_tail: "T".into(),
            yank_path: "Y".into(),
            toggle_exec: "X".into(),
            permissions: "P".into(),
            focus_filter: "Ctrl+F".into(),
            edit_path: "Ctrl+L".into(),
            toggle_preview: "F11".into(),
            toggle_console: "F4".into(),
            open_editor: "Ctrl+E".into(),
            open_glint: "Ctrl+G".into(),
            trash_delete: "Delete, D".into(),
            undo_delete: "Z, Ctrl+Z".into(),
            new_folder: "F10".into(),
            rename: "F2".into(),
            toggle_hidden: "Ctrl+H".into(),
            parent_dir: "Alt+Up".into(),
            refresh: "F5".into(),
            quit: "Ctrl+Q".into(),
            go_top: "Home, G G".into(),
            go_bottom: "End, Shift+G".into(),
            half_page_up: "Ctrl+U".into(),
            half_page_down: "Ctrl+D".into(),
            invert_selection: "V".into(),
            unmark_all: "U".into(),
            yank_files: "Y Y".into(),
            cut_files: "Shift+X".into(),
            paste_files: "Shift+P".into(),
            jump_search: "Slash".into(),
            next_match: "N".into(),
            prev_match: "Shift+N".into(),
            shell_cmd: "Shift+4".into(),
            quick_jump: "Ctrl+J".into(),
            dir_sizes: "Alt+Shift+S".into(),
            visual_select: "Shift+V".into(),
            compare_panes: "Alt+Shift+C".into(),
        }
    }
}

#[derive(Debug, Clone, Serialize, Deserialize)]
#[serde(default)]
pub struct AppConfig {
    pub theme: ThemeMode,
    pub date_format: DateFormat,
    pub view_mode: ViewMode,
    pub show_file_icons: bool,
    pub show_toolbar_view_modes: bool,
    pub show_toolbar_split: bool,
    pub show_toolbar_preview: bool,
    pub show_toolbar_console: bool,
    pub show_toolbar_hidden: bool,
    pub show_hidden: bool,
    pub show_preview: bool,
    pub show_console: bool,
    pub show_col_perms: bool,
    pub show_col_type: bool,
    pub show_col_size: bool,
    pub show_col_modified: bool,
    pub respect_gitignore: bool,
    pub editor_cmd: String,
    pub mol_cmd: String,
    pub glint_cmd: String,
    pub terminal_cmd: String,
    pub editor_extensions: Vec<String>,
    pub mol_extensions: Vec<String>,
    pub smart_clean_patterns: Vec<String>,
    pub bookmarks: Vec<PathBuf>,
    pub remote_profiles: Vec<RemoteProfile>,
    pub custom_vpns: Vec<CustomVpn>,
    pub rsync_exclude_scratch: bool,
    pub auto_watch_fs: bool,
    pub recent_dirs: Vec<PathBuf>,
    pub hotkeys: Hotkeys,
}

impl Default for AppConfig {
    fn default() -> Self {
        let mut bookmarks = Vec::new();
        if let Some(home) = directories::UserDirs::new() {
            bookmarks.push(home.home_dir().to_path_buf());
            for p in [
                home.document_dir(),
                home.download_dir(),
                home.desktop_dir(),
            ]
            .into_iter()
            .flatten()
            {
                if p.exists() {
                    bookmarks.push(p.to_path_buf());
                }
            }
            let programs = home.home_dir().join("Programs");
            if programs.exists() {
                bookmarks.push(programs);
            }
        }

        Self {
            theme: ThemeMode::Dark,
            date_format: DateFormat::Relative,
            view_mode: ViewMode::Details,
            show_file_icons: true,
            show_toolbar_view_modes: true,
            show_toolbar_split: true,
            show_toolbar_preview: true,
            show_toolbar_console: true,
            show_toolbar_hidden: true,
            show_hidden: false,
            show_preview: true,
            show_console: false,
            show_col_perms: true,
            show_col_type: true,
            show_col_size: true,
            show_col_modified: true,
            respect_gitignore: true,
            editor_cmd: "agemacs".into(),
            mol_cmd: "agymolden".into(),
            glint_cmd: "agydesk".into(),
            terminal_cmd: "konsole".into(),
            editor_extensions: vec![
                "rs", "py", "js", "ts", "tsx", "jsx", "c", "cpp", "h", "hpp", "java", "go",
                "sh", "bash", "zsh", "md", "txt", "json", "toml", "yaml", "yml", "xml",
                "html", "css", "sql", "tex", "bib", "csv", "tsv", "ini", "cfg", "conf",
                "log", "out", "inp", "slurm", "pbs",
            ]
            .into_iter()
            .map(String::from)
            .collect(),
            mol_extensions: vec![
                "pdb", "xyz", "cif", "mol", "mol2", "sdf", "gro", "pqr", "cube", "fchk",
            ]
            .into_iter()
            .map(String::from)
            .collect(),
            smart_clean_patterns: vec![
                "__pycache__",
                ".pytest_cache",
                ".mypy_cache",
                "*.tmp",
                "*.bak",
                "*~",
                ".DS_Store",
                "Thumbs.db",
            ]
            .into_iter()
            .map(String::from)
            .collect(),
            bookmarks,
            remote_profiles: Vec::new(),
            custom_vpns: Vec::new(),
            rsync_exclude_scratch: true,
            auto_watch_fs: true,
            recent_dirs: Vec::new(),
            hotkeys: Hotkeys::default(),
        }
    }
}

impl AppConfig {
    pub fn config_path() -> Option<PathBuf> {
        ProjectDirs::from("com", "agyapps", "agyfiles")
            .map(|dirs| dirs.config_dir().join("config.json"))
    }

    pub fn load() -> Self {
        let Some(path) = Self::config_path() else {
            return Self::default();
        };
        let mut cfg: Self = match fs::read_to_string(&path) {
            Ok(data) => serde_json::from_str(&data).unwrap_or_default(),
            Err(_) => Self::default(),
        };
        let (shared_remotes, shared_vpns) = crate::remote::load_shared_remotes();
        for sr in shared_remotes {
            cfg.remote_profiles.retain(|p| p.name != sr.name);
            cfg.remote_profiles.push(sr);
        }
        for sv in shared_vpns {
            cfg.custom_vpns.retain(|v| v.name != sv.name);
            cfg.custom_vpns.push(sv);
        }
        cfg
    }

    pub fn save(&self) {
        if let Some(path) = Self::config_path() {
            if let Some(parent) = path.parent() {
                let _ = fs::create_dir_all(parent);
            }
            if let Ok(json) = serde_json::to_string_pretty(self) {
                let _ = fs::write(path, json);
            }
        }
        crate::remote::save_shared_remotes(&self.remote_profiles, &self.custom_vpns);
    }
}
