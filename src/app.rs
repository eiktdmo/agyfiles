use crate::bulk_rename::{
    build_rename_plan, execute_rename_plan, parse_editor_rename_file, prepare_editor_rename_file,
    BulkRenameMode, RenamePlanItem,
};
use crate::config::{AppConfig, DateFormat, ThemeMode, ViewMode};
use crate::console::EmbeddedConsole;
use crate::dir_sync::{compare_entries, DirCompareResult, SyncDiff};
use crate::fs_ops::{
    analyze_delete, copy_to_dir, create_empty_file, create_folder, create_symlink, delete_paths,
    dir_total_size, format_modified, format_perms, format_size, free_disk_space,
    launch_external_terminal, launch_in_dir, list_subdirs, move_to_dir, open_in_adequate_program,
    open_in_command, read_dir_entries, rename_item, resolve_program_label, restore_trashed_paths,
    set_permissions, sort_entries, suggest_run_command, toggle_executable, DeleteWarning,
    FileEntry, SortBy,
};
use crate::git_status::{query_git_dir, GitDirInfo};
use crate::glob_select::select_matching;
use crate::preview::{load_preview, load_tail_preview, PreviewContent};
use crate::quick_jump::{merge_and_rank, query_zoxide_paths};
use crate::remote::{
    connect_custom_vpn, disconnect_vpn, discover_ssh_config_hosts, is_mounted, list_vpns,
    mount_point_for, mount_remote, rsync_transfer, toggle_vpn, unmount_remote, CustomVpn,
    RemoteProfile, RemoteProtocol, VpnEntry,
};
use crate::search::{recursive_search, SearchHit};
use crate::smart_clean::{scan_smart_clean, CleanCandidate};
use crate::syntax::{highlight_code, language_label};
use crate::tasks::{TaskManager, TaskStatus};
use crate::watcher::DirWatcher;
use eframe::egui::{self, Color32, ColorImage, RichText, Stroke, TextureHandle, Vec2};
use std::collections::{HashMap, HashSet};
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{self, Receiver};
use std::sync::Arc;
use std::thread;
use std::time::{Duration, Instant};

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum ActiveView {
    Explorer,
    Settings,
}

#[derive(Debug, Clone, Copy, PartialEq, Eq)]
enum FocusArea {
    Sidebar,
    Pane(usize),
    Preview,
    Console,
}

#[derive(Debug, Clone)]
struct PaneState {
    current_dir: PathBuf,
    tabs: Vec<PathBuf>,
    active_tab: usize,
    back_stack: Vec<PathBuf>,
    forward_stack: Vec<PathBuf>,
    entries: Vec<FileEntry>,
    selected: HashSet<PathBuf>,
    cursor_idx: Option<usize>,
    scroll_to_cursor: bool,
    sort_by: SortBy,
    sort_asc: bool,
    filter_query: String,
    recursive_mode: bool,
    recursive_hits: Vec<SearchHit>,
    git_info: Option<GitDirInfo>,
    dir_sizes: HashMap<PathBuf, u64>,
    visual_anchor: Option<usize>,
}

impl PaneState {
    fn new(dir: PathBuf, show_hidden: bool) -> Self {
        let mut p = Self {
            tabs: vec![dir.clone()],
            active_tab: 0,
            current_dir: dir,
            back_stack: Vec::new(),
            forward_stack: Vec::new(),
            entries: Vec::new(),
            selected: HashSet::new(),
            cursor_idx: None,
            scroll_to_cursor: false,
            sort_by: SortBy::Name,
            sort_asc: true,
            filter_query: String::new(),
            recursive_mode: false,
            recursive_hits: Vec::new(),
            git_info: None,
            dir_sizes: HashMap::new(),
            visual_anchor: None,
        };
        let _ = p.reload(show_hidden);
        p
    }

    fn reload(&mut self, show_hidden: bool) -> Result<(), String> {
        let mut list = read_dir_entries(&self.current_dir, show_hidden)?;
        sort_entries(&mut list, self.sort_by, self.sort_asc);
        self.entries = list;
        if let Some(idx) = self.cursor_idx {
            if idx >= self.entries.len() {
                self.cursor_idx = if self.entries.is_empty() {
                    None
                } else {
                    Some(self.entries.len() - 1)
                };
            }
        } else if !self.entries.is_empty() {
            self.cursor_idx = Some(0);
            self.selected.insert(self.entries[0].path.clone());
        }
        Ok(())
    }

    fn navigate_to(&mut self, dir: PathBuf, show_hidden: bool) -> bool {
        if !dir.is_dir() || dir == self.current_dir {
            return false;
        }
        self.back_stack.push(self.current_dir.clone());
        self.forward_stack.clear();
        self.current_dir = dir.clone();
        if let Some(slot) = self.tabs.get_mut(self.active_tab) {
            *slot = dir;
        }
        self.selected.clear();
        self.cursor_idx = None;
        self.recursive_mode = false;
        self.recursive_hits.clear();
        let _ = self.reload(show_hidden);
        true
    }

    fn open_tab(&mut self, dir: PathBuf, show_hidden: bool) {
        if let Some(existing) = self.tabs.iter().position(|p| p == &dir) {
            self.switch_tab(existing, show_hidden);
            return;
        }
        self.tabs.push(dir.clone());
        self.active_tab = self.tabs.len() - 1;
        self.current_dir = dir;
        self.selected.clear();
        self.cursor_idx = None;
        self.recursive_mode = false;
        self.recursive_hits.clear();
        let _ = self.reload(show_hidden);
    }

    fn switch_tab(&mut self, idx: usize, show_hidden: bool) {
        if idx >= self.tabs.len() {
            return;
        }
        self.active_tab = idx;
        self.current_dir = self.tabs[idx].clone();
        self.selected.clear();
        self.cursor_idx = None;
        self.recursive_mode = false;
        self.recursive_hits.clear();
        let _ = self.reload(show_hidden);
    }

    fn close_tab(&mut self, idx: usize, show_hidden: bool) {
        if self.tabs.len() <= 1 || idx >= self.tabs.len() {
            return;
        }
        self.tabs.remove(idx);
        if self.active_tab >= self.tabs.len() {
            self.active_tab = self.tabs.len() - 1;
        }
        self.current_dir = self.tabs[self.active_tab].clone();
        self.selected.clear();
        self.cursor_idx = None;
        let _ = self.reload(show_hidden);
    }

    fn filtered_entries(&self) -> Vec<FileEntry> {
        let q = self.filter_query.trim().to_lowercase();
        if q.is_empty() {
            self.entries.clone()
        } else {
            self.entries
                .iter()
                .filter(|e| e.name.to_lowercase().contains(&q))
                .cloned()
                .collect()
        }
    }

    fn selected_primary(&self) -> Option<PathBuf> {
        if let Some(idx) = self.cursor_idx {
            let list = self.filtered_entries();
            if let Some(e) = list.get(idx) {
                return Some(e.path.clone());
            }
        }
        self.selected.iter().next().cloned()
    }
}

struct BulkRenameModalState {
    paths: Vec<PathBuf>,
    tab: usize, // 0 = Find/Replace, 1 = Template, 2 = Editor
    find: String,
    replace: String,
    use_regex: bool,
    case_sensitive: bool,
    template: String,
    start: usize,
    step: usize,
    editor_file: Option<PathBuf>,
    plan: Vec<RenamePlanItem>,
    plan_error: Option<String>,
}

struct QuickJumpModalState {
    query: String,
    zoxide_paths: Vec<PathBuf>,
    selected_idx: usize,
    need_focus: bool,
}

pub struct AgyFilesApp {
    config: AppConfig,
    applied_theme: Option<ThemeMode>,
    view: ActiveView,

    // Dual-pane support (0 = left, 1 = right)
    dual_pane: bool,
    active_pane: usize,
    focus_area: FocusArea,
    console_height: f32,
    sidebar_idx: usize,
    panes: [PaneState; 2],

    editing_path: bool,
    path_input: String,
    focus_path_bar: bool,
    focus_filter_pane: Option<usize>,
    text_input_focused: bool,

    // Tree state
    expanded_dirs: HashSet<PathBuf>,
    tree_cache: HashMap<PathBuf, Vec<PathBuf>>,

    // Recursive Search background channel
    search_rx: Option<Receiver<(usize, Vec<SearchHit>)>>,
    searching: bool,

    // Preview + Zoom + Inline Edit + Resizable Columns
    ui_font_scale: f32,
    col_perms_w: f32,
    col_type_w: f32,
    col_size_w: f32,
    col_mod_w: f32,
    preview_width: f32,
    preview_zoom: f32,
    preview_path: Option<PathBuf>,
    preview_content: PreviewContent,
    preview_rx: Option<Receiver<(PathBuf, PreviewContent)>>,
    preview_texture: Option<TextureHandle>,
    editing_inline: bool,
    focus_preview_editor: bool,
    inline_edit_buf: String,
    tail_follow: bool,
    last_tail_check: Instant,
    last_tail_size: u64,

    // Embedded Console
    console: EmbeddedConsole,

    // Smart Clean
    show_smart_clean: bool,
    clean_candidates: Vec<CleanCandidate>,
    clean_rx: Option<Receiver<Vec<CleanCandidate>>>,
    cleaning_scan: bool,

    // Remote (SSH/FTP), VPN & Background rsync Transfers
    ssh_discovered: Vec<RemoteProfile>,
    mounted_remotes: HashSet<PathBuf>,
    vpns: Vec<VpnEntry>,
    startup_rx: Option<Receiver<(Vec<RemoteProfile>, Vec<VpnEntry>, HashSet<PathBuf>)>>,
    vpn_rx: Option<Receiver<Result<String, String>>>,
    vpn_list_rx: Option<Receiver<Vec<VpnEntry>>>,
    add_remote_modal: Option<RemoteProfile>,
    ssh_auth_modal: Option<(RemoteProfile, String, bool)>,
    add_vpn_modal: Option<CustomVpn>,
    pub print_last_dir: bool,
    pub last_dir_file: Option<PathBuf>,
    file_clipboard: Vec<PathBuf>,
    file_clipboard_cut: bool,
    jump_search_open: bool,
    jump_search_query: String,
    focus_console_input: bool,
    vpn_connect_modal: Option<(VpnEntry, String, String, String, bool)>,
    mount_rx: Option<Receiver<Result<PathBuf, String>>>,
    transfer_rx: Option<Receiver<Result<String, String>>>,
    transfer_in_progress: bool,

    // Modals
    delete_confirm: Option<(Vec<PathBuf>, DeleteWarning, bool)>,
    last_trashed: Vec<PathBuf>,
    new_folder_modal: Option<String>,
    new_file_modal: Option<String>,
    properties_modal: Option<(PathBuf, u64, usize, u32, Option<PathBuf>)>,
    cached_free_space: String,
    cached_free_space_dir: PathBuf,
    rename_modal: Option<(PathBuf, String)>,
    perms_modal: Option<(PathBuf, u32, String, bool)>,

    // Settings buffers
    editor_exts_buf: String,
    mol_exts_buf: String,
    clean_pats_buf: String,
    recording_hotkey: Option<String>,
    dragging_paths: Vec<PathBuf>,
    drag_hover_target: Option<PathBuf>,
    recorded_chord: Vec<String>,
    pending_chord: Option<(String, Instant)>,

    // New power-user state
    watcher: DirWatcher,
    git_rx: Option<Receiver<(usize, PathBuf, Option<GitDirInfo>)>>,
    dir_size_rx: Option<Receiver<(usize, PathBuf, PathBuf, u64)>>,
    dir_size_cancel: Option<Arc<AtomicBool>>,
    task_manager: TaskManager,
    show_tasks_drawer: bool,
    bulk_rename_modal: Option<BulkRenameModalState>,
    quick_jump_modal: Option<QuickJumpModalState>,
    glob_select_modal: Option<(bool, String, bool)>,
    compare_mode: bool,
    compare_result: Option<DirCompareResult>,
    sync_confirm_modal: Option<(bool, Vec<PathBuf>, PathBuf)>,
    preview_syntax_highlight: bool,
    show_about_modal: bool,

    status_msg: String,
}

impl AgyFilesApp {
    pub fn new(initial_dir: Option<PathBuf>) -> Self {
        let config = AppConfig::load();
        let start_dir = initial_dir
            .filter(|p| p.is_dir())
            .or_else(|| std::env::current_dir().ok())
            .or_else(|| directories::UserDirs::new().map(|u| u.home_dir().to_path_buf()))
            .unwrap_or_else(|| PathBuf::from("/"));

        let mut expanded_dirs = HashSet::new();
        expanded_dirs.insert(start_dir.clone());
        if let Some(parent) = start_dir.parent() {
            expanded_dirs.insert(parent.to_path_buf());
        }

        let editor_exts_buf = config.editor_extensions.join(", ");
        let mol_exts_buf = config.mol_extensions.join(", ");
        let clean_pats_buf = config.smart_clean_patterns.join(", ");

        let left = PaneState::new(start_dir.clone(), config.show_hidden);
        let right = PaneState {
            tabs: vec![start_dir.clone()],
            active_tab: 0,
            current_dir: start_dir.clone(),
            back_stack: Vec::new(),
            forward_stack: Vec::new(),
            entries: Vec::new(),
            selected: HashSet::new(),
            cursor_idx: None,
            scroll_to_cursor: false,
            sort_by: SortBy::Name,
            sort_asc: true,
            filter_query: String::new(),
            recursive_mode: false,
            recursive_hits: Vec::new(),
            git_info: None,
            dir_sizes: HashMap::new(),
            visual_anchor: None,
        };

        // Discover SSH hosts, VPNs, and mounts asynchronously so startup is instant
        let (st_tx, st_rx) = mpsc::channel();
        let saved_remotes = config.remote_profiles.clone();
        let saved_vpns = config.custom_vpns.clone();
        thread::spawn(move || {
            let ssh = discover_ssh_config_hosts();
            let vpns = list_vpns(&saved_vpns);
            let mut mounted = HashSet::new();
            for p in saved_remotes.iter().chain(ssh.iter()) {
                let mp = mount_point_for(&p.name);
                if is_mounted(&mp) {
                    mounted.insert(mp);
                }
            }
            let _ = st_tx.send((ssh, vpns, mounted));
        });

        Self {
            config,
            applied_theme: None,
            view: ActiveView::Explorer,
            dual_pane: false,
            active_pane: 0,
            focus_area: FocusArea::Pane(0),
            console_height: 210.0,
            sidebar_idx: 0,
            panes: [left, right],
            editing_path: false,
            path_input: start_dir.display().to_string(),
            focus_path_bar: false,
            focus_filter_pane: None,
            text_input_focused: false,
            expanded_dirs,
            tree_cache: HashMap::new(),
            search_rx: None,
            searching: false,
            ui_font_scale: 1.0,
            col_perms_w: 74.0,
            col_type_w: 58.0,
            col_size_w: 72.0,
            col_mod_w: 112.0,
            preview_width: 340.0,
            preview_zoom: 1.0,
            preview_path: None,
            preview_content: PreviewContent::Empty,
            preview_rx: None,
            preview_texture: None,
            editing_inline: false,
            focus_preview_editor: false,
            inline_edit_buf: String::new(),
            tail_follow: false,
            last_tail_check: Instant::now(),
            last_tail_size: 0,
            console: EmbeddedConsole::new(start_dir.clone()),
            show_smart_clean: false,
            clean_candidates: Vec::new(),
            clean_rx: None,
            cleaning_scan: false,
            ssh_discovered: Vec::new(),
            mounted_remotes: HashSet::new(),
            vpns: Vec::new(),
            startup_rx: Some(st_rx),
            vpn_rx: None,
            vpn_list_rx: None,
            add_remote_modal: None,
            ssh_auth_modal: None,
            add_vpn_modal: None,
            print_last_dir: false,
            last_dir_file: None,
            file_clipboard: Vec::new(),
            file_clipboard_cut: false,
            jump_search_open: false,
            jump_search_query: String::new(),
            focus_console_input: false,
            vpn_connect_modal: None,
            mount_rx: None,
            transfer_rx: None,
            transfer_in_progress: false,
            delete_confirm: None,
            last_trashed: Vec::new(),
            new_folder_modal: None,
            new_file_modal: None,
            properties_modal: None,
            cached_free_space: free_disk_space(&start_dir).unwrap_or_default(),
            cached_free_space_dir: start_dir.clone(),
            rename_modal: None,
            perms_modal: None,
            editor_exts_buf,
            mol_exts_buf,
            clean_pats_buf,
            recording_hotkey: None,
            dragging_paths: Vec::new(),
            drag_hover_target: None,
            recorded_chord: Vec::new(),
            pending_chord: None,
            watcher: DirWatcher::new(),
            git_rx: None,
            dir_size_rx: None,
            dir_size_cancel: None,
            task_manager: TaskManager::new(),
            show_tasks_drawer: false,
            bulk_rename_modal: None,
            quick_jump_modal: None,
            glob_select_modal: None,
            compare_mode: false,
            compare_result: None,
            sync_confirm_modal: None,
            preview_syntax_highlight: true,
            show_about_modal: false,
            status_msg: "Ready — Use ↑/↓ to select, ←/→ to navigate, F3 for Dual Pane, Ctrl+←/→ to resize Preview".into(),
        }
    }

    fn active(&self) -> &PaneState {
        &self.panes[self.active_pane]
    }

    fn active_mut(&mut self) -> &mut PaneState {
        &mut self.panes[self.active_pane]
    }

    fn apply_kde_theme(&mut self, ctx: &egui::Context) {
        if self.applied_theme == Some(self.config.theme) {
            return;
        }
        self.applied_theme = Some(self.config.theme);
        apply_modern_theme(ctx, self.config.theme == ThemeMode::Dark);
    }

    fn navigate_pane(&mut self, pane_idx: usize, dir: PathBuf) {
        let show_hidden = self.config.show_hidden;
        if self.panes[pane_idx].navigate_to(dir.clone(), show_hidden) {
            self.panes[pane_idx].dir_sizes.clear();
            self.panes[pane_idx].visual_anchor = None;
            if pane_idx == self.active_pane {
                self.path_input = dir.display().to_string();
                self.editing_path = false;
                self.console.sync_dir(&dir);
            }
            self.expanded_dirs.insert(dir.clone());
            self.tree_cache.clear();
            self.record_recent_dir(&dir);
            self.sync_watcher();
            self.trigger_git_status(pane_idx);
            self.recompute_compare();
        }
    }

    fn record_recent_dir(&mut self, dir: &Path) {
        if !dir.is_dir() {
            return;
        }
        self.config.recent_dirs.retain(|d| d != dir);
        self.config.recent_dirs.insert(0, dir.to_path_buf());
        if self.config.recent_dirs.len() > 100 {
            self.config.recent_dirs.truncate(100);
        }
    }

    fn sync_watcher(&mut self) {
        if !self.config.auto_watch_fs {
            self.watcher.watch_dirs(&[]);
            return;
        }
        let mut dirs = vec![self.panes[0].current_dir.clone()];
        if self.dual_pane {
            dirs.push(self.panes[1].current_dir.clone());
        }
        self.watcher.watch_dirs(&dirs);
    }

    fn trigger_git_status(&mut self, pane_idx: usize) {
        let dir = self.panes[pane_idx].current_dir.clone();
        let (tx, rx) = mpsc::channel();
        self.git_rx = Some(rx);
        thread::spawn(move || {
            let info = query_git_dir(&dir);
            let _ = tx.send((pane_idx, dir, info));
        });
    }

    fn trigger_dir_sizes(&mut self, pane_idx: usize, ctx: &egui::Context) {
        if let Some(cancel) = self.dir_size_cancel.take() {
            cancel.store(true, Ordering::Relaxed);
        }
        let cancel = Arc::new(AtomicBool::new(false));
        self.dir_size_cancel = Some(cancel.clone());
        let dir = self.panes[pane_idx].current_dir.clone();
        let subdirs: Vec<PathBuf> = self.panes[pane_idx]
            .entries
            .iter()
            .filter(|e| e.is_dir)
            .map(|e| e.path.clone())
            .collect();
        if subdirs.is_empty() {
            self.status_msg = "No subfolders to measure".into();
            return;
        }
        let (tx, rx) = mpsc::channel();
        self.dir_size_rx = Some(rx);
        let ctx_clone = ctx.clone();
        self.status_msg = format!("Measuring {} subfolder(s)...", subdirs.len());
        thread::spawn(move || {
            for sub in subdirs {
                if cancel.load(Ordering::Relaxed) {
                    return;
                }
                let (sz, _) = dir_total_size(&sub);
                let _ = tx.send((pane_idx, dir.clone(), sub, sz));
                ctx_clone.request_repaint();
            }
        });
    }

    fn recompute_compare(&mut self) {
        if self.compare_mode && self.dual_pane {
            self.compare_result = Some(compare_entries(
                &self.panes[0].entries,
                &self.panes[1].entries,
            ));
        } else {
            self.compare_result = None;
        }
    }

    fn open_bulk_rename(&mut self, paths: Vec<PathBuf>) {
        if paths.is_empty() {
            return;
        }
        let mode = BulkRenameMode::FindReplace {
            find: String::new(),
            replace: String::new(),
            use_regex: false,
            case_sensitive: true,
        };
        let plan = build_rename_plan(&paths, &mode).unwrap_or_default();
        self.bulk_rename_modal = Some(BulkRenameModalState {
            paths,
            tab: 0,
            find: String::new(),
            replace: String::new(),
            use_regex: false,
            case_sensitive: true,
            template: "item_###.{ext}".into(),
            start: 1,
            step: 1,
            editor_file: None,
            plan,
            plan_error: None,
        });
    }

    fn open_quick_jump(&mut self) {
        let zoxide_paths = query_zoxide_paths();
        self.quick_jump_modal = Some(QuickJumpModalState {
            query: String::new(),
            zoxide_paths,
            selected_idx: 0,
            need_focus: true,
        });
    }

    fn refresh_mounted_remotes(&mut self) {
        self.mounted_remotes.clear();
        for p in self.config.remote_profiles.iter().chain(self.ssh_discovered.iter()) {
            let mp = mount_point_for(&p.name);
            if is_mounted(&mp) {
                self.mounted_remotes.insert(mp);
            }
        }
    }

    fn reload_all_panes(&mut self) {
        let show_hidden = self.config.show_hidden;
        let _ = self.panes[0].reload(show_hidden);
        if self.dual_pane {
            let _ = self.panes[1].reload(show_hidden);
        }
        self.tree_cache.clear();
        self.refresh_mounted_remotes();
        self.trigger_git_status(0);
        if self.dual_pane {
            self.trigger_git_status(1);
        }
        self.recompute_compare();
    }

    fn request_preview(&mut self, path: PathBuf, ctx: &egui::Context) {
        if self.preview_path.as_ref() == Some(&path) {
            return;
        }
        self.preview_path = Some(path.clone());
        self.preview_texture = None;
        self.editing_inline = false;
        self.tail_follow = false;
        self.last_tail_size = 0;
        let (tx, rx) = mpsc::channel();
        self.preview_rx = Some(rx);
        let ctx_clone = ctx.clone();
        thread::spawn(move || {
            let content = load_preview(&path);
            let _ = tx.send((path, content));
            ctx_clone.request_repaint();
        });
    }

    fn trigger_recursive_search(&mut self, pane_idx: usize, ctx: &egui::Context) {
        let root = self.panes[pane_idx].current_dir.clone();
        let query = self.panes[pane_idx].filter_query.clone();
        let show_hidden = self.config.show_hidden;
        let respect_git = self.config.respect_gitignore;
        let (tx, rx) = mpsc::channel();
        self.search_rx = Some(rx);
        self.searching = true;
        let ctx_clone = ctx.clone();
        thread::spawn(move || {
            let hits = recursive_search(&root, &query, show_hidden, respect_git, 300);
            let _ = tx.send((pane_idx, hits));
            ctx_clone.request_repaint();
        });
    }

    fn trigger_smart_clean(&mut self, ctx: &egui::Context) {
        self.show_smart_clean = true;
        self.cleaning_scan = true;
        self.clean_candidates.clear();
        let root = self.active().current_dir.clone();
        let pats = self.config.smart_clean_patterns.clone();
        let (tx, rx) = mpsc::channel();
        self.clean_rx = Some(rx);
        let ctx_clone = ctx.clone();
        thread::spawn(move || {
            let items = scan_smart_clean(&root, &pats);
            let _ = tx.send(items);
            ctx_clone.request_repaint();
        });
    }

    fn select_cursor_after_delete(&mut self, ctx: Option<&egui::Context>) {
        let pane_idx = self.active_pane;
        let list = self.panes[pane_idx].filtered_entries();
        self.panes[pane_idx].selected.clear();
        if list.is_empty() {
            self.panes[pane_idx].cursor_idx = None;
            return;
        }
        let next_idx = self.panes[pane_idx]
            .cursor_idx
            .unwrap_or(0)
            .min(list.len() - 1);
        let next_path = list[next_idx].path.clone();
        self.panes[pane_idx].cursor_idx = Some(next_idx);
        self.panes[pane_idx].selected.insert(next_path.clone());
        self.panes[pane_idx].scroll_to_cursor = true;
        if let Some(c) = ctx {
            self.request_preview(next_path, c);
        }
    }

    fn trigger_delete(&mut self, paths: Vec<PathBuf>, permanent: bool, ctx: &egui::Context) {
        if paths.is_empty() {
            return;
        }
        let warn = analyze_delete(&paths);
        let is_critical = permanent || warn.has_git_repo || !warn.sensitive_items.is_empty();
        if !is_critical {
            match delete_paths(&paths, false) {
                Ok(n) => {
                    self.last_trashed = paths;
                    self.status_msg = format!("Moved {} item(s) to Trash (press Z to restore)", n);
                    self.reload_all_panes();
                    self.select_cursor_after_delete(Some(ctx));
                }
                Err(e) => self.status_msg = e,
            }
        } else {
            self.delete_confirm = Some((paths, warn, permanent));
        }
    }

    fn trigger_vpn_refresh(&mut self, ctx: &egui::Context) {
        let (tx, rx) = mpsc::channel();
        self.vpn_list_rx = Some(rx);
        let custom_vpns = self.config.custom_vpns.clone();
        let ctx_clone = ctx.clone();
        thread::spawn(move || {
            let _ = tx.send(list_vpns(&custom_vpns));
            ctx_clone.request_repaint();
        });
    }

    fn any_modal_open(&self) -> bool {
        self.delete_confirm.is_some()
            || self.show_smart_clean
            || self.new_folder_modal.is_some()
            || self.new_file_modal.is_some()
            || self.properties_modal.is_some()
            || self.rename_modal.is_some()
            || self.add_remote_modal.is_some()
            || self.ssh_auth_modal.is_some()
            || self.add_vpn_modal.is_some()
            || self.vpn_connect_modal.is_some()
            || self.bulk_rename_modal.is_some()
            || self.quick_jump_modal.is_some()
            || self.glob_select_modal.is_some()
            || self.sync_confirm_modal.is_some()
            || self.show_about_modal
            || self.perms_modal.is_some()
    }

    fn run_file_in_console(&mut self, path: &Path) {
        let Some(cmd) = suggest_run_command(path) else {
            self.status_msg = "No run command configured for this file type".into();
            return;
        };
        if let Some(parent) = path.parent() {
            self.console.cwd = parent.to_path_buf();
        }
        self.config.show_console = true;
        self.console.run_command(&cmd);
        self.status_msg = format!("Executed: {}", cmd);
        self.reload_all_panes();
    }

    fn poll_background(&mut self, ctx: &egui::Context) {
        if let Some(rx) = &self.preview_rx {
            if let Ok((path, content)) = rx.try_recv() {
                if self.preview_path.as_ref() == Some(&path) {
                    if let PreviewContent::Image {
                        width,
                        height,
                        ref rgba,
                        ..
                    } = content
                    {
                        let img = ColorImage::from_rgba_unmultiplied([width, height], rgba);
                        self.preview_texture = Some(ctx.load_texture(
                            "agyfiles_preview_img",
                            img,
                            egui::TextureOptions::LINEAR,
                        ));
                    }
                    self.preview_content = content;
                }
                self.preview_rx = None;
            }
        }
        if let Some(rx) = &self.search_rx {
            if let Ok((pane_idx, hits)) = rx.try_recv() {
                self.panes[pane_idx].recursive_hits = hits;
                self.searching = false;
                self.search_rx = None;
            }
        }
        if let Some(rx) = &self.clean_rx {
            if let Ok(items) = rx.try_recv() {
                self.clean_candidates = items;
                self.cleaning_scan = false;
                self.clean_rx = None;
            }
        }
        if let Some(rx) = &self.git_rx {
            if let Ok((pane_idx, dir, info)) = rx.try_recv() {
                if self.panes[pane_idx].current_dir == dir {
                    self.panes[pane_idx].git_info = info;
                }
                self.git_rx = None;
            }
        }
        if let Some(rx) = &self.dir_size_rx {
            while let Ok((pane_idx, dir, sub, sz)) = rx.try_recv() {
                if self.panes[pane_idx].current_dir == dir {
                    self.panes[pane_idx].dir_sizes.insert(sub, sz);
                }
            }
        }
        if let Some(msg) = self.task_manager.poll() {
            self.status_msg = msg;
            self.reload_all_panes();
        }
        if self.config.auto_watch_fs {
            let changed = self.watcher.poll_changed(Duration::from_millis(250));
            if !changed.is_empty() {
                let show_hidden = self.config.show_hidden;
                let mut reloaded = false;
                for idx in 0..=usize::from(self.dual_pane) {
                    if changed.contains(&self.panes[idx].current_dir) {
                        let _ = self.panes[idx].reload(show_hidden);
                        self.trigger_git_status(idx);
                        reloaded = true;
                    }
                }
                if reloaded {
                    self.recompute_compare();
                }
            }
        }
        if let Some(rx) = &self.mount_rx {
            if let Ok(res) = rx.try_recv() {
                self.mount_rx = None;
                match res {
                    Ok(mp) => {
                        let sh = self.config.show_hidden;
                        if !self.dual_pane {
                            self.dual_pane = true;
                            self.panes[1] = PaneState::new(mp.clone(), sh);
                        } else {
                            self.panes[1].open_tab(mp.clone(), sh);
                        }
                        self.active_pane = 1;
                        self.focus_area = FocusArea::Pane(1);
                        self.mounted_remotes.insert(mp.clone());
                        self.status_msg = format!("Mounted remote at {}", mp.display());
                    }
                    Err(e) => self.status_msg = e,
                }
            }
        }
        if let Some(rx) = &self.transfer_rx {
            if let Ok(res) = rx.try_recv() {
                self.transfer_rx = None;
                self.transfer_in_progress = false;
                match res {
                    Ok(m) => {
                        self.status_msg = m;
                        self.reload_all_panes();
                    }
                    Err(e) => self.status_msg = e,
                }
            }
        }
        if let Some(rx) = &self.startup_rx {
            if let Ok((ssh, vpns, mounted)) = rx.try_recv() {
                self.ssh_discovered = ssh;
                self.vpns = vpns;
                self.mounted_remotes = mounted;
                self.startup_rx = None;
            }
        }
        if let Some(rx) = &self.vpn_rx {
            if let Ok(res) = rx.try_recv() {
                self.vpn_rx = None;
                match res {
                    Ok(m) | Err(m) => self.status_msg = m,
                }
                self.trigger_vpn_refresh(ctx);
            }
        }
        if let Some(rx) = &self.vpn_list_rx {
            if let Ok(list) = rx.try_recv() {
                self.vpns = list;
                self.vpn_list_rx = None;
            }
        }
        // Lightweight tail -f polling (1s interval, only re-reads last 16 KB if size changed)
        if self.tail_follow && self.config.show_preview {
            if let Some(ref p) = self.preview_path.clone() {
                if self.last_tail_check.elapsed() >= Duration::from_secs(1) {
                    self.last_tail_check = Instant::now();
                    let cur_size = fs::metadata(p).map(|m| m.len()).unwrap_or(0);
                    if cur_size != self.last_tail_size {
                        self.last_tail_size = cur_size;
                        self.preview_content = load_tail_preview(p);
                    }
                }
                ctx.request_repaint_after(Duration::from_secs(1));
            }
        }
    }

    fn is_preview_editable(&self) -> bool {
        self.config.show_preview
            && matches!(
                self.preview_content,
                PreviewContent::Text { truncated: false, .. }
            )
    }

    fn cycle_focus(&mut self, forward: bool) {
        let mut order = vec![FocusArea::Sidebar, FocusArea::Pane(0)];
        if self.dual_pane {
            order.push(FocusArea::Pane(1));
        }
        if self.config.show_preview {
            order.push(FocusArea::Preview);
        }
        if self.config.show_console {
            order.push(FocusArea::Console);
        }
        let cur_pos = order
            .iter()
            .position(|&a| a == self.focus_area)
            .unwrap_or(1);
        let next_pos = if forward {
            (cur_pos + 1) % order.len()
        } else {
            (cur_pos + order.len() - 1) % order.len()
        };
        self.focus_area = order[next_pos];

        match self.focus_area {
            FocusArea::Sidebar => {
                self.editing_inline = false;
                self.console.focused = false;
                self.status_msg = "Focus: Places (↑/↓/j/k + Enter)".into();
            }
            FocusArea::Pane(idx) => {
                self.editing_inline = false;
                self.console.focused = false;
                self.active_pane = idx;
                let dir = self.panes[idx].current_dir.clone();
                self.path_input = dir.display().to_string();
                self.console.sync_dir(&dir);
                self.status_msg = format!(
                    "Focus: {} Pane",
                    if idx == 0 { "Left" } else { "Right" }
                );
            }
            FocusArea::Preview => {
                self.console.focused = false;
                if let PreviewContent::Text {
                    content,
                    truncated: false,
                    ..
                } = &self.preview_content
                {
                    if !self.editing_inline {
                        self.inline_edit_buf = content.clone();
                        self.editing_inline = true;
                    }
                    self.focus_preview_editor = true;
                    self.status_msg = "Focus: Preview Quick Edit (Ctrl+Tab to leave)".into();
                }
            }
            FocusArea::Console => {
                self.editing_inline = false;
                self.console.focused = true;
                self.focus_console_input = true;
                self.status_msg = "Focus: Console (Alt+Tab or Esc to leave)".into();
            }
        }
    }

    fn handle_shortcuts(&mut self, ctx: &egui::Context) {
        if ctx.input(|i| {
            (i.modifiers.ctrl || i.modifiers.command) && i.key_pressed(egui::Key::Q)
        }) {
            ctx.send_viewport_cmd(egui::ViewportCommand::Close);
            return;
        }
        if self.view != ActiveView::Explorer || self.editing_path || self.any_modal_open() {
            return;
        }

        // Handle Ctrl+Tab / Alt+Tab (and Shift variants) directly
        let (ctrl_tab, ctrl_shift_tab) = ctx.input_mut(|i| {
            let pressed = i.key_pressed(egui::Key::Tab)
                && (i.modifiers.ctrl || i.modifiers.command || i.modifiers.alt);
            if pressed {
                let shift = i.modifiers.shift;
                let _ = i.consume_key(i.modifiers, egui::Key::Tab);
                (!shift, shift)
            } else {
                (false, false)
            }
        });
        if ctrl_tab || ctrl_shift_tab {
            self.cycle_focus(ctrl_tab);
            if self.focus_area != FocusArea::Preview {
                self.text_input_focused = false;
                let nav_id = egui::Id::new("agyfiles_nav_focus");
                ctx.memory_mut(|m| {
                    m.request_focus(nav_id);
                    m.set_focus_lock_filter(
                        nav_id,
                        egui::EventFilter {
                            tab: true,
                            horizontal_arrows: true,
                            vertical_arrows: true,
                            escape: true,
                        },
                    );
                });
            }
            return;
        }

        if self.config.show_console {
            let max_console_h = (ctx.screen_rect().height() * 0.45).max(160.0);
            let (grow, shrink) = ctx.input_mut(|i| {
                if i.modifiers.ctrl || i.modifiers.command {
                    let up = i.consume_key(i.modifiers, egui::Key::ArrowUp);
                    let down = i.consume_key(i.modifiers, egui::Key::ArrowDown);
                    (up, down)
                } else {
                    (false, false)
                }
            });
            if grow {
                self.console_height = (self.console_height + 24.0).clamp(120.0, max_console_h);
            } else if shrink {
                self.console_height = (self.console_height - 24.0).clamp(120.0, max_console_h);
            }
        }

        if self.editing_inline {
            if ctx.input(|i| i.key_pressed(egui::Key::Escape)) {
                self.editing_inline = false;
                self.focus_area = FocusArea::Pane(self.active_pane);
            }
            return;
        }
        // Skip arrow/letter shortcuts only when a TextEdit actually has focus
        if self.text_input_focused {
            return;
        }

        if let FocusArea::Pane(pane_idx) = self.focus_area {
            if self.panes[pane_idx].visual_anchor.is_some()
                && ctx.input(|i| i.key_pressed(egui::Key::Escape))
            {
                self.panes[pane_idx].visual_anchor = None;
                self.status_msg = "Visual selection off".into();
                return;
            }
            let (glob_add, glob_rem) = ctx.input_mut(|i| {
                if i.modifiers.ctrl || i.modifiers.command || i.modifiers.alt {
                    return (false, false);
                }
                let add = i.consume_key(egui::Modifiers::NONE, egui::Key::Plus)
                    || (i.modifiers.shift && i.consume_key(egui::Modifiers::SHIFT, egui::Key::Equals));
                let rem = !i.modifiers.shift && i.consume_key(egui::Modifiers::NONE, egui::Key::Minus);
                (add, rem)
            });
            if glob_add {
                self.glob_select_modal = Some((true, "*.log".into(), true));
                return;
            }
            if glob_rem {
                self.glob_select_modal = Some((false, "*.tmp".into(), true));
                return;
            }
        }

        // Alt+Letter / Alt+Digit: Dolphin-style jump to next file starting with that character
        if let FocusArea::Pane(pane_idx) = self.focus_area {
            let alt_char = ctx.input(|i| {
                if !i.modifiers.alt || i.modifiers.shift || i.modifiers.ctrl || i.modifiers.command {
                    return None;
                }
                for ev in &i.events {
                    if let egui::Event::Key {
                        key,
                        pressed: true,
                        ..
                    } = ev
                    {
                        let ch = match key {
                            egui::Key::A => Some('a'),
                            egui::Key::B => Some('b'),
                            egui::Key::C => Some('c'),
                            egui::Key::D => Some('d'),
                            egui::Key::E => Some('e'),
                            egui::Key::F => Some('f'),
                            egui::Key::G => Some('g'),
                            egui::Key::H => Some('h'),
                            egui::Key::I => Some('i'),
                            egui::Key::J => Some('j'),
                            egui::Key::K => Some('k'),
                            egui::Key::L => Some('l'),
                            egui::Key::M => Some('m'),
                            egui::Key::N => Some('n'),
                            egui::Key::O => Some('o'),
                            egui::Key::P => Some('p'),
                            egui::Key::Q => Some('q'),
                            egui::Key::R => Some('r'),
                            egui::Key::S => Some('s'),
                            egui::Key::T => Some('t'),
                            egui::Key::U => Some('u'),
                            egui::Key::V => Some('v'),
                            egui::Key::W => Some('w'),
                            egui::Key::X => Some('x'),
                            egui::Key::Y => Some('y'),
                            egui::Key::Z => Some('z'),
                            egui::Key::Num0 => Some('0'),
                            egui::Key::Num1 => Some('1'),
                            egui::Key::Num2 => Some('2'),
                            egui::Key::Num3 => Some('3'),
                            egui::Key::Num4 => Some('4'),
                            egui::Key::Num5 => Some('5'),
                            egui::Key::Num6 => Some('6'),
                            egui::Key::Num7 => Some('7'),
                            egui::Key::Num8 => Some('8'),
                            egui::Key::Num9 => Some('9'),
                            _ => None,
                        };
                        if ch.is_some() {
                            return ch;
                        }
                    }
                }
                None
            });
            if let Some(ch) = alt_char {
                let pane = &mut self.panes[pane_idx];
                let matches: Vec<usize> = pane
                    .entries
                    .iter()
                    .enumerate()
                    .filter(|(_, e)| {
                        e.name
                            .chars()
                            .next()
                            .map(|c| c.to_ascii_lowercase() == ch)
                            .unwrap_or(false)
                    })
                    .map(|(idx, _)| idx)
                    .collect();
                let cur = pane.cursor_idx.unwrap_or(0);
                if let Some(&next_idx) = matches
                    .iter()
                    .find(|&&idx| idx > cur)
                    .or_else(|| matches.first())
                {
                    pane.cursor_idx = Some(next_idx);
                    pane.selected.clear();
                    pane.selected.insert(pane.entries[next_idx].path.clone());
                    pane.scroll_to_cursor = true;
                    self.status_msg = format!("Jump: {}", pane.entries[next_idx].name);
                }
                return;
            }
        }

        // Sidebar (Places) keyboard navigation when focused
        if self.focus_area == FocusArea::Sidebar {
            let count = self.config.bookmarks.len();
            if count > 0 {
                if let FocusArea::Pane(idx) = self.focus_area {
            self.active_pane = idx;
        }

        ctx.input_mut(|i| {
                    if i.consume_key(egui::Modifiers::NONE, egui::Key::ArrowDown)
                        || i.consume_key(egui::Modifiers::NONE, egui::Key::J)
                    {
                        self.sidebar_idx = (self.sidebar_idx + 1).min(count - 1);
                    } else if i.consume_key(egui::Modifiers::NONE, egui::Key::ArrowUp)
                        || i.consume_key(egui::Modifiers::NONE, egui::Key::K)
                    {
                        self.sidebar_idx = self.sidebar_idx.saturating_sub(1);
                    } else if i.consume_key(egui::Modifiers::NONE, egui::Key::Enter)
                        || i.consume_key(egui::Modifiers::NONE, egui::Key::ArrowRight)
                    {
                        if let Some(bm) = self.config.bookmarks.get(self.sidebar_idx).cloned() {
                            let idx = self.active_pane;
                            self.navigate_pane(idx, bm);
                            self.focus_area = FocusArea::Pane(idx);
                        }
                    }
                });
            }
            return;
        }

        let mut nav_preview: Option<PathBuf> = None;

        // Ctrl + Mouse Wheel: zoom preview if hovered, otherwise scale file pane font
        let scroll_delta = ctx.input(|i| {
            if i.modifiers.ctrl {
                i.raw_scroll_delta.y
            } else {
                0.0
            }
        });
        if scroll_delta.abs() > 0.1 {
            let pointer_x = ctx.input(|i| i.pointer.hover_pos().map(|p| p.x));
            let screen_w = ctx.screen_rect().width();
            let over_preview = self.config.show_preview
                && pointer_x
                    .map(|x| x >= screen_w - self.preview_width - 12.0)
                    .unwrap_or(false);
            let step = if scroll_delta > 0.0 { 0.08 } else { -0.08 };
            if over_preview {
                self.preview_zoom = (self.preview_zoom + step).clamp(0.5, 2.5);
            } else {
                self.ui_font_scale = (self.ui_font_scale + step).clamp(0.75, 1.8);
            }
        }

        // Expire stale Emacs-style chord prefix after 1.5s
        if let Some((_, t)) = &self.pending_chord {
            if t.elapsed() > Duration::from_millis(1500) {
                self.pending_chord = None;
            }
        }

        let current_stroke = capture_keystroke(ctx);
        let full_chord = match (&self.pending_chord, &current_stroke) {
            (Some((prefix, _)), Some(cur)) => Some(format!("{} {}", prefix, cur)),
            _ => None,
        };

        let hk = self.config.hotkeys.clone();
        let all_specs = [
            hk.dual_pane.as_str(),
            hk.switch_pane.as_str(),
            hk.mark_toggle.as_str(),
            hk.select_all.as_str(),
            hk.copy_to_other.as_str(),
            hk.move_to_other.as_str(),
            hk.sync_to_other.as_str(),
            hk.run_calc.as_str(),
            hk.toggle_tail.as_str(),
            hk.yank_path.as_str(),
            hk.toggle_exec.as_str(),
            hk.permissions.as_str(),
            hk.focus_filter.as_str(),
            hk.edit_path.as_str(),
            hk.toggle_preview.as_str(),
            hk.toggle_console.as_str(),
            hk.open_editor.as_str(),
            hk.open_glint.as_str(),
            hk.trash_delete.as_str(),
            hk.undo_delete.as_str(),
            hk.new_folder.as_str(),
            hk.rename.as_str(),
            hk.toggle_hidden.as_str(),
            hk.parent_dir.as_str(),
            hk.refresh.as_str(),
            hk.quit.as_str(),
            hk.go_top.as_str(),
            hk.go_bottom.as_str(),
            hk.half_page_up.as_str(),
            hk.half_page_down.as_str(),
            hk.invert_selection.as_str(),
            hk.unmark_all.as_str(),
            hk.yank_files.as_str(),
            hk.cut_files.as_str(),
            hk.paste_files.as_str(),
            hk.jump_search.as_str(),
            hk.next_match.as_str(),
            hk.prev_match.as_str(),
            hk.shell_cmd.as_str(),
            hk.quick_jump.as_str(),
            hk.dir_sizes.as_str(),
            hk.visual_select.as_str(),
            hk.compare_panes.as_str(),
        ];

        let mut fired_chord = false;
        if let Some(ref stroke) = current_stroke {
            let match_action = |spec: &str| -> bool {
                if let Some(ref chord) = full_chord {
                    if binding_matches(spec, chord) {
                        return true;
                    }
                }
                binding_matches(spec, stroke)
            };

            if match_action(&hk.quit) {
                ctx.send_viewport_cmd(egui::ViewportCommand::Close);
                return;
            } else if match_action(&hk.dual_pane) {
                self.dual_pane = !self.dual_pane;
                if self.dual_pane {
                    let cur = self.panes[0].current_dir.clone();
                    let sh = self.config.show_hidden;
                    self.panes[1] = PaneState::new(cur, sh);
                } else {
                    self.active_pane = 0;
                    self.focus_area = FocusArea::Pane(0);
                }
                fired_chord = true;
            } else if self.dual_pane && match_action(&hk.switch_pane) {
                self.cycle_focus(true);
                fired_chord = true;
            } else if match_action(&hk.mark_toggle) {
                let list = self.active().filtered_entries();
                if !list.is_empty() {
                    let cur = self.active().cursor_idx.unwrap_or(0).min(list.len() - 1);
                    let p = list[cur].path.clone();
                    let pane = self.active_mut();
                    if pane.selected.contains(&p) {
                        pane.selected.remove(&p);
                    } else {
                        pane.selected.insert(p);
                    }
                    let next = (cur + 1).min(list.len() - 1);
                    pane.cursor_idx = Some(next);
                    pane.scroll_to_cursor = true;
                    nav_preview = Some(list[next].path.clone());
                }
                fired_chord = true;
            } else if match_action(&hk.select_all) {
                let list = self.active().filtered_entries();
                let pane = self.active_mut();
                for e in list {
                    pane.selected.insert(e.path);
                }
                fired_chord = true;
            } else if self.dual_pane && match_action(&hk.copy_to_other) {
                let pane_idx = self.active_pane;
                let other_dir = self.panes[1 - pane_idx].current_dir.clone();
                let paths: Vec<PathBuf> = self.panes[pane_idx].selected.iter().cloned().collect();
                let mut ok = 0;
                for p in &paths {
                    if copy_to_dir(p, &other_dir).is_ok() {
                        ok += 1;
                    }
                }
                if ok > 0 {
                    self.status_msg = format!("Copied {} item(s) → {}", ok, other_dir.display());
                    self.reload_all_panes();
                }
                fired_chord = true;
            } else if self.dual_pane && match_action(&hk.move_to_other) {
                let pane_idx = self.active_pane;
                let other_dir = self.panes[1 - pane_idx].current_dir.clone();
                let paths: Vec<PathBuf> = self.panes[pane_idx].selected.iter().cloned().collect();
                let mut ok = 0;
                for p in &paths {
                    if move_to_dir(p, &other_dir).is_ok() {
                        ok += 1;
                    }
                }
                if ok > 0 {
                    self.panes[pane_idx].selected.clear();
                    self.status_msg = format!("Moved {} item(s) → {}", ok, other_dir.display());
                    self.reload_all_panes();
                }
                fired_chord = true;
            } else if self.dual_pane && match_action(&hk.sync_to_other) && !self.transfer_in_progress {
                let pane_idx = self.active_pane;
                let other_dir = self.panes[1 - pane_idx].current_dir.clone();
                let paths: Vec<PathBuf> = self.panes[pane_idx].selected.iter().cloned().collect();
                if !paths.is_empty() {
                    let exclude = self.config.rsync_exclude_scratch;
                    let (tx, rx) = mpsc::channel();
                    self.transfer_rx = Some(rx);
                    self.transfer_in_progress = true;
                    self.status_msg = format!("Syncing {} item(s) via rsync...", paths.len());
                    let ctx_clone = ctx.clone();
                    thread::spawn(move || {
                        let _ = tx.send(rsync_transfer(&paths, &other_dir, exclude));
                        ctx_clone.request_repaint();
                    });
                }
                fired_chord = true;
            } else if match_action(&hk.run_calc) {
                if let Some(p) = self.active().selected_primary() {
                    self.run_file_in_console(&p);
                }
                fired_chord = true;
            } else if match_action(&hk.toggle_tail) {
                if let Some(p) = self.preview_path.clone() {
                    self.config.show_preview = true;
                    self.tail_follow = !self.tail_follow;
                    if self.tail_follow {
                        self.editing_inline = false;
                        self.last_tail_size = fs::metadata(&p).map(|m| m.len()).unwrap_or(0);
                        self.preview_content = load_tail_preview(&p);
                        self.last_tail_check = Instant::now();
                        self.status_msg = "Tail -f enabled".into();
                    } else {
                        self.preview_path = None;
                        self.request_preview(p, ctx);
                        self.status_msg = "Tail -f stopped".into();
                    }
                }
                fired_chord = true;
            } else if match_action(&hk.yank_path) {
                let target = self
                    .active()
                    .selected_primary()
                    .unwrap_or_else(|| self.active().current_dir.clone());
                let s = target.display().to_string();
                ctx.copy_text(s.clone());
                self.status_msg = format!("Copied path: {}", s);
                fired_chord = true;
            } else if match_action(&hk.toggle_exec) {
                if let Some(p) = self.active().selected_primary() {
                    match toggle_executable(&p) {
                        Ok(m) | Err(m) => {
                            self.status_msg = m;
                            self.reload_all_panes();
                        }
                    }
                }
                fired_chord = true;
            } else if match_action(&hk.permissions) {
                if let Some(p) = self.active().selected_primary() {
                    let mode = fs::metadata(&p)
                        .map(|m| {
                            use std::os::unix::fs::PermissionsExt;
                            m.permissions().mode() & 0o777
                        })
                        .unwrap_or(0o644);
                    self.perms_modal = Some((p, mode, format!("{:03o}", mode), false));
                }
                fired_chord = true;
            } else if match_action(&hk.focus_filter) {
                self.focus_filter_pane = Some(self.active_pane);
                fired_chord = true;
            } else if match_action(&hk.edit_path) {
                self.path_input = self.active().current_dir.display().to_string();
                self.editing_path = true;
                self.focus_path_bar = true;
                fired_chord = true;
            } else if match_action(&hk.refresh) {
                self.reload_all_panes();
                fired_chord = true;
            } else if match_action(&hk.toggle_console) {
                self.config.show_console = !self.config.show_console;
                if self.config.show_console {
                    let dir = self.active().current_dir.clone();
                    self.console.sync_dir(&dir);
                    self.focus_console_input = true;
                    self.console.focused = true;
                    self.focus_area = FocusArea::Console;
                } else {
                    self.console.focused = false;
                    if self.focus_area == FocusArea::Console {
                        self.focus_area = FocusArea::Pane(self.active_pane);
                    }
                }
                self.config.save();
                fired_chord = true;
            } else if match_action(&hk.toggle_preview) {
                self.config.show_preview = !self.config.show_preview;
                self.config.save();
                fired_chord = true;
            } else if match_action(&hk.toggle_hidden) {
                self.config.show_hidden = !self.config.show_hidden;
                self.config.save();
                self.reload_all_panes();
                fired_chord = true;
            } else if match_action(&hk.open_editor) {
                let target = self
                    .active()
                    .selected_primary()
                    .unwrap_or_else(|| self.active().current_dir.clone());
                match open_in_command(&self.config.editor_cmd, &target) {
                    Ok(m) | Err(m) => self.status_msg = m,
                }
                fired_chord = true;
            } else if match_action(&hk.open_glint) {
                let dir = self.active().current_dir.clone();
                match launch_in_dir(&self.config.glint_cmd, &dir) {
                    Ok(m) | Err(m) => self.status_msg = m,
                }
                fired_chord = true;
            } else if (match_action(&hk.trash_delete) || binding_matches("Shift+Delete", stroke))
                && !self.active().selected.is_empty()
            {
                let paths: Vec<PathBuf> = self.active().selected.iter().cloned().collect();
                let shift = ctx.input(|i| i.modifiers.shift);
                self.trigger_delete(paths, shift, ctx);
                fired_chord = true;
            } else if match_action(&hk.undo_delete) {
                match restore_trashed_paths(&self.last_trashed) {
                    Ok(n) => {
                        self.last_trashed.clear();
                        self.status_msg = format!("Restored {} item(s) from Trash", n);
                        self.reload_all_panes();
                    }
                    Err(e) => self.status_msg = e,
                }
                fired_chord = true;
            } else if match_action(&hk.rename) {
                if self.active().selected.len() >= 2 {
                    let paths: Vec<PathBuf> = self.active().selected.iter().cloned().collect();
                    self.open_bulk_rename(paths);
                } else if let Some(p) = self.active().selected_primary() {
                    let name = p
                        .file_name()
                        .map(|n| n.to_string_lossy().to_string())
                        .unwrap_or_default();
                    self.rename_modal = Some((p, name));
                }
                fired_chord = true;
            } else if match_action(&hk.quick_jump) {
                self.open_quick_jump();
                fired_chord = true;
            } else if match_action(&hk.dir_sizes) {
                let idx = self.active_pane;
                self.trigger_dir_sizes(idx, ctx);
                fired_chord = true;
            } else if match_action(&hk.visual_select) {
                let idx = self.active_pane;
                if self.panes[idx].visual_anchor.is_some() {
                    self.panes[idx].visual_anchor = None;
                    self.status_msg = "Visual selection off".into();
                } else {
                    self.panes[idx].visual_anchor = self.panes[idx].cursor_idx;
                    self.status_msg = "-- VISUAL -- (move cursor to extend, Esc to exit)".into();
                }
                fired_chord = true;
            } else if match_action(&hk.compare_panes) {
                if self.dual_pane {
                    self.compare_mode = !self.compare_mode;
                    self.recompute_compare();
                    self.status_msg = if self.compare_mode {
                        "Pane Compare: ON".into()
                    } else {
                        "Pane Compare: OFF".into()
                    };
                }
                fired_chord = true;
            } else if match_action(&hk.new_folder) {
                self.new_folder_modal = Some(String::new());
                fired_chord = true;
            } else if match_action(&hk.parent_dir) {
                if let Some(parent) = self.active().current_dir.parent().map(|p| p.to_path_buf()) {
                    let idx = self.active_pane;
                    self.navigate_pane(idx, parent);
                }
                fired_chord = true;
            } else if match_action(&hk.go_top) {
                let list = self.active().filtered_entries();
                if !list.is_empty() {
                    let p = list[0].path.clone();
                    let pane = self.active_mut();
                    pane.cursor_idx = Some(0);
                    pane.scroll_to_cursor = true;
                    pane.selected.clear();
                    pane.selected.insert(p.clone());
                    nav_preview = Some(p);
                }
                fired_chord = true;
            } else if match_action(&hk.go_bottom) {
                let list = self.active().filtered_entries();
                if !list.is_empty() {
                    let last = list.len() - 1;
                    let p = list[last].path.clone();
                    let pane = self.active_mut();
                    pane.cursor_idx = Some(last);
                    pane.scroll_to_cursor = true;
                    pane.selected.clear();
                    pane.selected.insert(p.clone());
                    nav_preview = Some(p);
                }
                fired_chord = true;
            } else if match_action(&hk.half_page_up) {
                let list = self.active().filtered_entries();
                if !list.is_empty() {
                    let cur = self.active().cursor_idx.unwrap_or(0);
                    let next = cur.saturating_sub(12);
                    let p = list[next].path.clone();
                    let pane = self.active_mut();
                    pane.cursor_idx = Some(next);
                    pane.scroll_to_cursor = true;
                    pane.selected.clear();
                    pane.selected.insert(p.clone());
                    nav_preview = Some(p);
                }
                fired_chord = true;
            } else if match_action(&hk.half_page_down) {
                let list = self.active().filtered_entries();
                if !list.is_empty() {
                    let cur = self.active().cursor_idx.unwrap_or(0);
                    let next = (cur + 12).min(list.len() - 1);
                    let p = list[next].path.clone();
                    let pane = self.active_mut();
                    pane.cursor_idx = Some(next);
                    pane.scroll_to_cursor = true;
                    pane.selected.clear();
                    pane.selected.insert(p.clone());
                    nav_preview = Some(p);
                }
                fired_chord = true;
            } else if match_action(&hk.invert_selection) {
                let list = self.active().filtered_entries();
                let pane = self.active_mut();
                let mut inverted = HashSet::new();
                for e in list {
                    if !pane.selected.contains(&e.path) {
                        inverted.insert(e.path);
                    }
                }
                pane.selected = inverted;
                self.status_msg = format!("Inverted selection ({} selected)", pane.selected.len());
                fired_chord = true;
            } else if match_action(&hk.unmark_all) {
                self.active_mut().selected.clear();
                self.status_msg = "Cleared selection".into();
                fired_chord = true;
            } else if match_action(&hk.yank_files) {
                let paths: Vec<PathBuf> = self.active().selected.iter().cloned().collect();
                if !paths.is_empty() {
                    let n = paths.len();
                    self.file_clipboard = paths;
                    self.file_clipboard_cut = false;
                    self.status_msg = format!("Copied {} item(s) to buffer (Shift+P to paste)", n);
                }
                fired_chord = true;
            } else if match_action(&hk.cut_files) {
                let paths: Vec<PathBuf> = self.active().selected.iter().cloned().collect();
                if !paths.is_empty() {
                    let n = paths.len();
                    self.file_clipboard = paths;
                    self.file_clipboard_cut = true;
                    self.status_msg = format!("Cut {} item(s) to buffer (Shift+P to paste)", n);
                }
                fired_chord = true;
            } else if match_action(&hk.paste_files) {
                if !self.file_clipboard.is_empty() {
                    let dest = self.active().current_dir.clone();
                    let mut ok = 0;
                    for p in &self.file_clipboard {
                        let res = if self.file_clipboard_cut {
                            move_to_dir(p, &dest)
                        } else {
                            copy_to_dir(p, &dest)
                        };
                        if res.is_ok() {
                            ok += 1;
                        }
                    }
                    let verb = if self.file_clipboard_cut { "Moved" } else { "Copied" };
                    if self.file_clipboard_cut {
                        self.file_clipboard.clear();
                        self.file_clipboard_cut = false;
                    }
                    self.status_msg = format!("{} {} item(s) → {}", verb, ok, dest.display());
                    self.reload_all_panes();
                } else {
                    self.status_msg = "Paste buffer is empty".into();
                }
                fired_chord = true;
            } else if match_action(&hk.jump_search) {
                self.jump_search_open = true;
                self.jump_search_query.clear();
                fired_chord = true;
            } else if match_action(&hk.next_match) || match_action(&hk.prev_match) {
                let forward = match_action(&hk.next_match);
                let q = self.jump_search_query.to_lowercase();
                if !q.is_empty() {
                    let list = self.active().filtered_entries();
                    if !list.is_empty() {
                        let cur = self.active().cursor_idx.unwrap_or(0);
                        let len = list.len();
                        let found = (1..=len).find_map(|step| {
                            let idx = if forward {
                                (cur + step) % len
                            } else {
                                (cur + len - (step % len)) % len
                            };
                            if list[idx].name.to_lowercase().contains(&q) {
                                Some(idx)
                            } else {
                                None
                            }
                        });
                        if let Some(idx) = found {
                            let p = list[idx].path.clone();
                            let pane = self.active_mut();
                            pane.cursor_idx = Some(idx);
                            pane.scroll_to_cursor = true;
                            pane.selected.clear();
                            pane.selected.insert(p.clone());
                            nav_preview = Some(p);
                        }
                    }
                }
                fired_chord = true;
            } else if match_action(&hk.shell_cmd) {
                self.config.show_console = true;
                self.focus_console_input = true;
                let dir = self.active().current_dir.clone();
                self.console.sync_dir(&dir);
                if let Some(primary) = self.active().selected_primary() {
                    let f_esc = primary.display().to_string().replace('\'', "'\\''");
                    let fx: Vec<String> = self
                        .active()
                        .selected
                        .iter()
                        .map(|p| format!("'{}'", p.display().to_string().replace('\'', "'\\''")))
                        .collect();
                    let export_cmd = format!(" export f='{}'; export fx=\"{}\"\n", f_esc, fx.join(" "));
                    self.console.send_raw(export_cmd.as_bytes());
                }
                fired_chord = true;
            } else if is_chord_prefix(&all_specs, stroke) {
                self.pending_chord = Some((stroke.clone(), Instant::now()));
                self.status_msg = format!("Chord: {} ...", stroke);
                return;
            }

            if fired_chord || self.pending_chord.is_some() {
                self.pending_chord = None;
                if fired_chord {
                    return;
                }
            }
        }

        if let FocusArea::Pane(idx) = self.focus_area {
            self.active_pane = idx;
        }

        let is_fullscreen = ctx.input(|i| i.viewport().fullscreen.unwrap_or(false));
        let is_left_extreme = matches!(self.focus_area, FocusArea::Sidebar);
        let is_right_extreme = matches!(self.focus_area, FocusArea::Preview)
            || (!self.config.show_preview && (!self.dual_pane || self.active_pane == 1));

        ctx.input_mut(|i| {
            // Ctrl+Left / Ctrl+Right: move active pane's barrier;
            // inactive at left/right extremes when in fullscreen mode.
            if i.consume_key(egui::Modifiers::COMMAND, egui::Key::ArrowLeft) {
                if is_fullscreen && is_left_extreme {
                    return;
                }
                self.config.show_preview = true;
                self.preview_width = (self.preview_width + 40.0).min(720.0);
                return;
            }
            if i.consume_key(egui::Modifiers::COMMAND, egui::Key::ArrowRight) {
                if is_fullscreen && is_right_extreme {
                    return;
                }
                self.preview_width = (self.preview_width - 40.0).max(200.0);
                return;
            }
            // Dolphin-style tabs: Ctrl+T (new tab), Ctrl+W (close tab), Ctrl+PgUp/PgDn
            if i.consume_key(egui::Modifiers::COMMAND, egui::Key::T) {
                let dir = self.active().current_dir.clone();
                let sh = self.config.show_hidden;
                self.active_mut().open_tab(dir, sh);
                return;
            }
            if i.consume_key(egui::Modifiers::COMMAND, egui::Key::W) {
                let idx = self.active().active_tab;
                let sh = self.config.show_hidden;
                self.active_mut().close_tab(idx, sh);
                return;
            }
            if i.consume_key(egui::Modifiers::COMMAND, egui::Key::PageUp) {
                let len = self.active().tabs.len();
                if len > 1 {
                    let cur = self.active().active_tab;
                    let prev = (cur + len - 1) % len;
                    let sh = self.config.show_hidden;
                    self.active_mut().switch_tab(prev, sh);
                }
                return;
            }
            if i.consume_key(egui::Modifiers::COMMAND, egui::Key::PageDown) {
                let len = self.active().tabs.len();
                if len > 1 {
                    let cur = self.active().active_tab;
                    let next = (cur + 1) % len;
                    let sh = self.config.show_hidden;
                    self.active_mut().switch_tab(next, sh);
                }
                return;
            }
            // Dolphin-style keyboard zoom: Ctrl++ / Ctrl+- / Ctrl+0
            if i.consume_key(egui::Modifiers::COMMAND, egui::Key::Plus)
                || i.consume_key(egui::Modifiers::COMMAND, egui::Key::Equals)
            {
                self.ui_font_scale = (self.ui_font_scale + 0.08).clamp(0.75, 1.8);
                return;
            }
            if i.consume_key(egui::Modifiers::COMMAND, egui::Key::Minus) {
                self.ui_font_scale = (self.ui_font_scale - 0.08).clamp(0.75, 1.8);
                return;
            }
            if i.consume_key(egui::Modifiers::COMMAND, egui::Key::Num0) {
                self.ui_font_scale = 1.0;
                return;
            }
            // Dolphin Properties dialog: Alt+Enter
            if i.consume_key(egui::Modifiers::ALT, egui::Key::Enter) {
                if let Some(p) = self.active().selected_primary() {
                    let (sz, count) = dir_total_size(&p);
                    let mode = fs::symlink_metadata(&p)
                        .map(|m| {
                            use std::os::unix::fs::PermissionsExt;
                            m.permissions().mode() & 0o777
                        })
                        .unwrap_or(0);
                    let link_target = fs::read_link(&p).ok();
                    self.properties_modal = Some((p, sz, count, mode, link_target));
                }
                return;
            }

            // Up / Down (or Gmail/Vim j / k) navigation with auto-scroll; Shift extends continuous selection
            let down_shift = i.consume_key(egui::Modifiers::SHIFT, egui::Key::ArrowDown)
                || i.consume_key(egui::Modifiers::SHIFT, egui::Key::J);
            let down_plain = !down_shift
                && (i.consume_key(egui::Modifiers::NONE, egui::Key::ArrowDown)
                    || i.consume_key(egui::Modifiers::NONE, egui::Key::J));
            if down_shift || down_plain {
                let list = self.active().filtered_entries();
                if !list.is_empty() {
                    let next = match self.active().cursor_idx {
                        Some(idx) if idx + 1 < list.len() => idx + 1,
                        Some(idx) => idx,
                        None => 0,
                    };
                    let p = list[next].path.clone();
                    let pane = self.active_mut();
                    pane.cursor_idx = Some(next);
                    pane.scroll_to_cursor = true;
                    if let Some(anchor) = pane.visual_anchor {
                        pane.selected.clear();
                        let (lo, hi) = (anchor.min(next), anchor.max(next));
                        for item in &list[lo..=hi] {
                            pane.selected.insert(item.path.clone());
                        }
                    } else {
                        if !down_shift {
                            pane.selected.clear();
                        }
                        pane.selected.insert(p.clone());
                    }
                    nav_preview = Some(p);
                }
            }

            // Home: jump to top (first item)
            if i.consume_key(egui::Modifiers::NONE, egui::Key::Home) {
                let list = self.active().filtered_entries();
                if !list.is_empty() {
                    let p = list[0].path.clone();
                    let pane = self.active_mut();
                    pane.cursor_idx = Some(0);
                    pane.scroll_to_cursor = true;
                    pane.selected.clear();
                    pane.selected.insert(p.clone());
                    nav_preview = Some(p);
                }
            }

            // End: jump to bottom (last item)
            if i.consume_key(egui::Modifiers::NONE, egui::Key::End) {
                let list = self.active().filtered_entries();
                if !list.is_empty() {
                    let last = list.len() - 1;
                    let p = list[last].path.clone();
                    let pane = self.active_mut();
                    pane.cursor_idx = Some(last);
                    pane.scroll_to_cursor = true;
                    pane.selected.clear();
                    pane.selected.insert(p.clone());
                    nav_preview = Some(p);
                }
            }

            let up_shift = i.consume_key(egui::Modifiers::SHIFT, egui::Key::ArrowUp)
                || i.consume_key(egui::Modifiers::SHIFT, egui::Key::K);
            let up_plain = !up_shift
                && (i.consume_key(egui::Modifiers::NONE, egui::Key::ArrowUp)
                    || i.consume_key(egui::Modifiers::NONE, egui::Key::K));
            if up_shift || up_plain {
                let list = self.active().filtered_entries();
                if !list.is_empty() {
                    let prev = match self.active().cursor_idx {
                        Some(idx) if idx > 0 => idx - 1,
                        _ => 0,
                    };
                    let p = list[prev].path.clone();
                    let pane = self.active_mut();
                    pane.cursor_idx = Some(prev);
                    pane.scroll_to_cursor = true;
                    if let Some(anchor) = pane.visual_anchor {
                        pane.selected.clear();
                        let (lo, hi) = (anchor.min(prev), anchor.max(prev));
                        for item in &list[lo..=hi] {
                            pane.selected.insert(item.path.clone());
                        }
                    } else {
                        if !up_shift {
                            pane.selected.clear();
                        }
                        pane.selected.insert(p.clone());
                    }
                    nav_preview = Some(p);
                }
            }

            // Home: jump to top (first item)
            if i.consume_key(egui::Modifiers::NONE, egui::Key::Home) {
                let list = self.active().filtered_entries();
                if !list.is_empty() {
                    let p = list[0].path.clone();
                    let pane = self.active_mut();
                    pane.cursor_idx = Some(0);
                    pane.scroll_to_cursor = true;
                    pane.selected.clear();
                    pane.selected.insert(p.clone());
                    nav_preview = Some(p);
                }
            }

            // End: jump to bottom (last item)
            if i.consume_key(egui::Modifiers::NONE, egui::Key::End) {
                let list = self.active().filtered_entries();
                if !list.is_empty() {
                    let last = list.len() - 1;
                    let p = list[last].path.clone();
                    let pane = self.active_mut();
                    pane.cursor_idx = Some(last);
                    pane.scroll_to_cursor = true;
                    pane.selected.clear();
                    pane.selected.insert(p.clone());
                    nav_preview = Some(p);
                }
            }

            // Right / Enter / l: enter folder or open file
            if i.consume_key(egui::Modifiers::NONE, egui::Key::ArrowRight)
                || i.consume_key(egui::Modifiers::NONE, egui::Key::Enter)
                || i.consume_key(egui::Modifiers::NONE, egui::Key::L)
            {
                if let Some(target) = self.active().selected_primary() {
                    if target.is_dir() {
                        let idx = self.active_pane;
                        self.navigate_pane(idx, target);
                    } else {
                        match open_in_adequate_program(&target, &self.config) {
                            Ok(m) | Err(m) => self.status_msg = m,
                        }
                    }
                }
            }

            // Left / Backspace / h: go to parent directory
            if i.consume_key(egui::Modifiers::NONE, egui::Key::ArrowLeft)
                || i.consume_key(egui::Modifiers::NONE, egui::Key::Backspace)
                || i.consume_key(egui::Modifiers::NONE, egui::Key::H)
            {
                if let Some(parent) = self.active().current_dir.parent().map(|p| p.to_path_buf()) {
                    let idx = self.active_pane;
                    self.navigate_pane(idx, parent);
                }
            }

            // Escape: clear selection
            if i.consume_key(egui::Modifiers::NONE, egui::Key::Escape) {
                self.active_mut().selected.clear();
            }
        });

        if let Some(p) = nav_preview {
            self.request_preview(p, ctx);
        }
    }

    fn render_top_toolbar(&mut self, ctx: &egui::Context) {
        egui::TopBottomPanel::top("top_toolbar")
            .frame(
                egui::Frame::side_top_panel(&ctx.style())
                    .inner_margin(egui::Margin::symmetric(12, 8)),
            )
            .show(ctx, |ui| {
                ui.horizontal(|ui| {
                    let pane_idx = self.active_pane;
                    let can_back = !self.panes[pane_idx].back_stack.is_empty();
                    let can_fwd = !self.panes[pane_idx].forward_stack.is_empty();

                    if ui
                        .add_enabled(can_back, egui::Button::new("◀"))
                        .on_hover_text("Back")
                        .clicked()
                    {
                        if let Some(prev) = self.panes[pane_idx].back_stack.pop() {
                            let cur = self.panes[pane_idx].current_dir.clone();
                            self.panes[pane_idx].forward_stack.push(cur);
                            self.panes[pane_idx].current_dir = prev.clone();
                            let sh = self.config.show_hidden;
                            let _ = self.panes[pane_idx].reload(sh);
                            self.console.sync_dir(&prev);
                        }
                    }
                    if ui
                        .add_enabled(can_fwd, egui::Button::new("▶"))
                        .on_hover_text("Forward")
                        .clicked()
                    {
                        if let Some(next) = self.panes[pane_idx].forward_stack.pop() {
                            let cur = self.panes[pane_idx].current_dir.clone();
                            self.panes[pane_idx].back_stack.push(cur);
                            self.panes[pane_idx].current_dir = next.clone();
                            let sh = self.config.show_hidden;
                            let _ = self.panes[pane_idx].reload(sh);
                            self.console.sync_dir(&next);
                        }
                    }
                    if ui.button("▲").on_hover_text("Parent Folder (←)").clicked() {
                        if let Some(parent) =
                            self.panes[pane_idx].current_dir.parent().map(|p| p.to_path_buf())
                        {
                            self.navigate_pane(pane_idx, parent);
                        }
                    }
                    if ui.button("⟳").on_hover_text("Refresh (F5)").clicked() {
                        self.reload_all_panes();
                    }

                    if self.config.show_toolbar_view_modes {
                        ui.separator();
                        if ui
                            .selectable_label(self.config.view_mode == ViewMode::Details, "☰")
                            .on_hover_text("Details Table View")
                            .clicked()
                        {
                            self.config.view_mode = ViewMode::Details;
                            self.config.save();
                        }
                        if ui
                            .selectable_label(self.config.view_mode == ViewMode::Icons, "▦")
                            .on_hover_text("Icons Grid View")
                            .clicked()
                        {
                            self.config.view_mode = ViewMode::Icons;
                            self.config.save();
                        }
                        if ui
                            .selectable_label(self.config.view_mode == ViewMode::Compact, "▤")
                            .on_hover_text("Compact List View")
                            .clicked()
                        {
                            self.config.view_mode = ViewMode::Compact;
                            self.config.save();
                        }
                    }

                    if self.config.show_toolbar_split {
                        if ui
                            .selectable_label(self.dual_pane, "◫")
                            .on_hover_text("Split Pane (F3 / Ctrl+X 3)")
                            .clicked()
                        {
                            self.dual_pane = !self.dual_pane;
                            if self.dual_pane {
                                let cur = self.panes[0].current_dir.clone();
                                let sh = self.config.show_hidden;
                                self.panes[1] = PaneState::new(cur, sh);
                            } else {
                                self.active_pane = 0;
                                self.focus_area = FocusArea::Pane(0);
                            }
                        }
                    }
                    if self.config.show_toolbar_preview {
                        if ui
                            .selectable_label(self.config.show_preview, "◨")
                            .on_hover_text("Toggle Preview (F11)")
                            .clicked()
                        {
                            self.config.show_preview = !self.config.show_preview;
                            self.config.save();
                        }
                    }
                    if self.config.show_toolbar_console {
                        if ui
                            .selectable_label(self.config.show_console, "⌨")
                            .on_hover_text("Toggle Console (F4)")
                            .clicked()
                        {
                            self.config.show_console = !self.config.show_console;
                            if self.config.show_console {
                                let dir = self.active().current_dir.clone();
                                self.console.sync_dir(&dir);
                                self.focus_console_input = true;
                            } else {
                                self.console.focused = false;
                            }
                            self.config.save();
                        }
                    }
                    if self.config.show_toolbar_hidden {
                        if ui
                            .selectable_label(self.config.show_hidden, "👁")
                            .on_hover_text("Toggle Hidden Files (Ctrl+H)")
                            .clicked()
                        {
                            self.config.show_hidden = !self.config.show_hidden;
                            self.config.save();
                            self.reload_all_panes();
                        }
                    }

                    ui.separator();

                    // Breadcrumb / editable path bar
                    if self.editing_path {
                        let resp = ui.add(
                            egui::TextEdit::singleline(&mut self.path_input).desired_width(320.0),
                        );
                        if resp.has_focus() {
                            self.text_input_focused = true;
                        }
                        if self.focus_path_bar {
                            resp.request_focus();
                            self.focus_path_bar = false;
                        }
                        if ui.input(|i| i.key_pressed(egui::Key::Escape)) {
                            self.editing_path = false;
                        } else if resp.lost_focus() && ui.input(|i| i.key_pressed(egui::Key::Enter)) {
                            let p = PathBuf::from(self.path_input.trim());
                            if p.is_dir() {
                                self.navigate_pane(pane_idx, p);
                            } else {
                                self.status_msg = format!("Not a directory: {}", p.display());
                                self.editing_path = false;
                            }
                        }
                        if ui.button("✕").clicked() {
                            self.editing_path = false;
                        }
                    } else {
                        let cur_dir = self.panes[pane_idx].current_dir.clone();
                        let mut acc = PathBuf::new();
                        let comps: Vec<String> = cur_dir
                            .components()
                            .map(|c| c.as_os_str().to_string_lossy().to_string())
                            .collect();
                        let mut nav_target = None;
                        for (idx, comp) in comps.iter().enumerate() {
                            acc.push(comp);
                            let label = if comp == "/" { "/" } else { comp.as_str() };
                            let is_last = idx + 1 == comps.len();
                            let text = if is_last {
                                RichText::new(label).strong()
                            } else {
                                RichText::new(label)
                            };
                            if ui.selectable_label(is_last, text).clicked() {
                                nav_target = Some(acc.clone());
                            }
                            if !is_last && comp != "/" {
                                ui.label(RichText::new("›").weak());
                            }
                        }
                        if let Some(t) = nav_target {
                            self.navigate_pane(pane_idx, t);
                        }
                        if ui.small_button("✎").on_hover_text("Edit path").clicked() {
                            self.path_input = cur_dir.display().to_string();
                            self.editing_path = true;
                            self.focus_path_bar = true;
                        }
                    }

                    ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                        let theme_icon = match self.config.theme {
                            ThemeMode::Dark => "☀",
                            ThemeMode::Light => "🌙",
                        };
                        if ui
                            .button(theme_icon)
                            .on_hover_text("Toggle Dark/Light Theme")
                            .clicked()
                        {
                            self.config.theme = match self.config.theme {
                                ThemeMode::Dark => ThemeMode::Light,
                                ThemeMode::Light => ThemeMode::Dark,
                            };
                            self.config.save();
                        }

                        let settings_active = self.view == ActiveView::Settings;
                        if ui.selectable_label(settings_active, "⚙ Settings").clicked() {
                            self.view = if settings_active {
                                ActiveView::Explorer
                            } else {
                                ActiveView::Settings
                            };
                        }

                        if ui
                            .selectable_label(self.config.show_console, "⌨ Console")
                            .on_hover_text("Toggle synced console (F4)")
                            .clicked()
                        {
                            self.config.show_console = !self.config.show_console;
                            self.config.save();
                        }

                        if ui
                            .selectable_label(self.config.show_preview, "👁 Preview")
                            .on_hover_text("Toggle preview (F11) | Ctrl+←/→ to resize")
                            .clicked()
                        {
                            self.config.show_preview = !self.config.show_preview;
                            self.config.save();
                        }

                        if ui
                            .selectable_label(self.dual_pane, "◫ Split")
                            .on_hover_text("Toggle Dual Pane (F3)")
                            .clicked()
                        {
                            self.dual_pane = !self.dual_pane;
                            if self.dual_pane {
                                let cur = self.panes[0].current_dir.clone();
                                let sh = self.config.show_hidden;
                                self.panes[1] = PaneState::new(cur, sh);
                            } else {
                                self.active_pane = 0;
                                self.focus_area = FocusArea::Pane(0);
                            }
                        }

                        if ui
                            .button("ℹ About")
                            .on_hover_text("About AgyFiles")
                            .clicked()
                        {
                            self.show_about_modal = true;
                        }
                        if ui
                            .button("🧹 Clean")
                            .on_hover_text("Smart Clean clutter & empty folders")
                            .clicked()
                        {
                            self.trigger_smart_clean(ctx);
                        }

                        if ui
                            .button("⚡ Jump")
                            .on_hover_text("Quick-Jump to recent / zoxide folder (Ctrl+J)")
                            .clicked()
                        {
                            self.open_quick_jump();
                        }

                        if ui
                            .button("📊 Sizes")
                            .on_hover_text("Compute subfolder sizes (Alt+Shift+S)")
                            .clicked()
                        {
                            let idx = self.active_pane;
                            self.trigger_dir_sizes(idx, ctx);
                        }

                        if self.dual_pane
                            && ui
                                .selectable_label(self.compare_mode, "⇄ Compare")
                                .on_hover_text("Compare Left & Right panes (Alt+Shift+C)")
                                .clicked()
                        {
                            self.compare_mode = !self.compare_mode;
                            self.recompute_compare();
                        }

                        if ui
                            .button("🔍 AgyDesk")
                            .on_hover_text("Launch AgyDesk in active folder (Ctrl+G)")
                            .clicked()
                        {
                            let dir = self.active().current_dir.clone();
                            match launch_in_dir(&self.config.glint_cmd, &dir) {
                                Ok(m) | Err(m) => self.status_msg = m,
                            }
                        }

                        if ui
                            .button("📝 Agemacs")
                            .on_hover_text("Open selected/folder in agemacs (Ctrl+E)")
                            .clicked()
                        {
                            let target = self
                                .active()
                                .selected_primary()
                                .unwrap_or_else(|| self.active().current_dir.clone());
                            match open_in_command(&self.config.editor_cmd, &target) {
                                Ok(m) | Err(m) => self.status_msg = m,
                            }
                        }
                    });
                });
            });
    }

    fn render_sidebar(&mut self, ctx: &egui::Context) {
        egui::SidePanel::left("kde_sidebar")
            .default_width(220.0)
            .resizable(true)
            .show(ctx, |ui| {
                ui.add_space(6.0);
                ui.horizontal(|ui| {
                    let sb_focused = self.focus_area == FocusArea::Sidebar;
                    ui.label(
                        RichText::new(if sb_focused { "● PLACES (ACTIVE)" } else { "PLACES" })
                            .strong()
                            .small()
                            .color(if sb_focused {
                                Color32::from_rgb(46, 204, 113)
                            } else {
                                Color32::from_rgb(61, 174, 233)
                            }),
                    );
                    ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                        if ui
                            .small_button("+ Pin")
                            .on_hover_text("Pin active folder")
                            .clicked()
                        {
                            let cur = self.active().current_dir.clone();
                            if !self.config.bookmarks.contains(&cur) {
                                self.config.bookmarks.push(cur);
                                self.config.save();
                            }
                        }
                    });
                });

                let bookmarks = self.config.bookmarks.clone();
                let active_dir = self.active().current_dir.clone();
                for (bm_idx, bm) in bookmarks.into_iter().enumerate() {
                    let name = bm
                        .file_name()
                        .map(|n| n.to_string_lossy().to_string())
                        .unwrap_or_else(|| bm.display().to_string());
                    let is_focused =
                        self.focus_area == FocusArea::Sidebar && self.sidebar_idx == bm_idx;
                    let selected = is_focused || bm == active_dir;
                    let text = if selected {
                        RichText::new(format!("📁  {}", name))
                            .color(Color32::WHITE)
                            .strong()
                    } else {
                        RichText::new(format!("📁  {}", name))
                    };
                    ui.horizontal(|ui| {
                        if ui.selectable_label(selected, text).clicked() {
                            self.sidebar_idx = bm_idx;
                            let idx = self.active_pane;
                            self.focus_area = FocusArea::Pane(idx);
                            self.navigate_pane(idx, bm.clone());
                        }
                        ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                            if ui.small_button("✕").on_hover_text("Unpin folder").clicked() {
                                self.config.bookmarks.retain(|b| b != &bm);
                                self.config.save();
                            }
                        });
                    });
                }

                ui.add_space(6.0);
                ui.separator();
                ui.horizontal(|ui| {
                    ui.label(
                        RichText::new("REMOTE (SSH / FTP)")
                            .strong()
                            .small()
                            .color(Color32::from_rgb(46, 204, 113)),
                    );
                    ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                        if ui
                            .small_button("+ Add")
                            .on_hover_text("Add SSH/SFTP or FTP server")
                            .clicked()
                        {
                            self.add_remote_modal = Some(RemoteProfile::default());
                        }
                    });
                });

                let mut all_remotes = self.config.remote_profiles.clone();
                for h in &self.ssh_discovered {
                    if !all_remotes.iter().any(|r| r.host == h.host) {
                        all_remotes.push(h.clone());
                    }
                }
                if all_remotes.is_empty() {
                    ui.label(RichText::new("No SSH/FTP hosts yet").weak().small());
                } else {
                    for prof in all_remotes {
                        let mp = mount_point_for(&prof.name);
                        let mounted = self.mounted_remotes.contains(&mp);
                        ui.horizontal(|ui| {
                            let dot = if mounted { "🟢" } else { "🌐" };
                            let proto = match prof.protocol {
                                RemoteProtocol::Sshfs => "SSH",
                                RemoteProtocol::Ftp => "FTP",
                            };
                            if ui
                                .selectable_label(mounted, format!("{} {} ({})", dot, prof.name, proto))
                                .on_hover_text("Click to mount & open in Right Pane (or new tab)")
                                .clicked()
                            {
                                if mounted {
                                    let sh = self.config.show_hidden;
                                    if !self.dual_pane {
                                        self.dual_pane = true;
                                        self.panes[1] = PaneState::new(mp.clone(), sh);
                                    } else {
                                        self.panes[1].open_tab(mp.clone(), sh);
                                    }
                                    self.active_pane = 1;
                                    self.focus_area = FocusArea::Pane(1);
                                } else if prof.protocol == RemoteProtocol::Sshfs
                                    && prof.password.is_empty()
                                {
                                    self.ssh_auth_modal = Some((prof.clone(), String::new(), false));
                                } else {
                                    self.status_msg = format!("Mounting {}...", prof.name);
                                    let (tx, rx) = mpsc::channel();
                                    self.mount_rx = Some(rx);
                                    let p_clone = prof.clone();
                                    let ctx_clone = ctx.clone();
                                    thread::spawn(move || {
                                        let _ = tx.send(mount_remote(&p_clone, None));
                                        ctx_clone.request_repaint();
                                    });
                                }
                            }
                            if mounted && ui.small_button("⏏").on_hover_text("Unmount").clicked() {
                                match unmount_remote(&mp) {
                                    Ok(m) | Err(m) => self.status_msg = m,
                                }
                                self.refresh_mounted_remotes();
                            }
                            let is_saved = self
                                .config
                                .remote_profiles
                                .iter()
                                .any(|r| r.name == prof.name && r.host == prof.host);
                            if is_saved {
                                ui.with_layout(
                                    egui::Layout::right_to_left(egui::Align::Center),
                                    |ui| {
                                        if ui
                                            .small_button("✕")
                                            .on_hover_text("Remove saved connection")
                                            .clicked()
                                        {
                                            self.config.remote_profiles.retain(|r| {
                                                !(r.name == prof.name && r.host == prof.host)
                                            });
                                            self.config.save();
                                        }
                                    },
                                );
                            }
                        });
                    }
                }

                ui.add_space(6.0);
                ui.separator();
                ui.horizontal(|ui| {
                    ui.label(
                        RichText::new("VPN")
                            .strong()
                            .small()
                            .color(Color32::from_rgb(187, 134, 252)),
                    );
                    ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                        if ui.small_button("⟳").on_hover_text("Refresh VPNs").clicked() {
                            self.trigger_vpn_refresh(ctx);
                        }
                        if ui.small_button("+ Add").on_hover_text("Add custom VPN script/command").clicked() {
                            self.add_vpn_modal = Some(CustomVpn::default());
                        }
                    });
                });
                if self.vpns.is_empty() {
                    ui.label(RichText::new("No VPNs configured").weak().small());
                } else {
                    let vpns = self.vpns.clone();
                    for v in vpns {
                        let v_disc = v.clone();
                        ui.horizontal(|ui| {
                            let icon = if v.active { "🔒" } else { "🔓" };
                            let lbl = format!("{} {}", icon, v.name);
                            if ui
                                .selectable_label(v.active, lbl)
                                .on_hover_text(if v.active {
                                    "Connected — click ⏏ to disconnect"
                                } else if v.kind == "custom" {
                                    "Click to enter credentials & connect"
                                } else {
                                    "Click to connect"
                                })
                                .clicked()
                            {
                                if v.active {
                                    self.status_msg = format!("Disconnecting VPN '{}'...", v.name);
                                    let (tx, rx) = mpsc::channel();
                                    self.vpn_rx = Some(rx);
                                    let ctx_clone = ctx.clone();
                                    thread::spawn(move || {
                                        let _ = tx.send(disconnect_vpn(&v));
                                        ctx_clone.request_repaint();
                                    });
                                } else if v.kind == "custom" {
                                    let user = v.username.clone();
                                    self.vpn_connect_modal =
                                        Some((v, user, String::new(), String::new(), true));
                                } else {
                                    self.status_msg = format!("Connecting VPN '{}'...", v.name);
                                    let (tx, rx) = mpsc::channel();
                                    self.vpn_rx = Some(rx);
                                    let ctx_clone = ctx.clone();
                                    thread::spawn(move || {
                                        let _ = tx.send(toggle_vpn(&v));
                                        ctx_clone.request_repaint();
                                    });
                                }
                            }
                            let v_name = v_disc.name.clone();
                            let is_custom_vpn = v_disc.kind == "custom";
                            if v_disc.active && ui.small_button("⏏").on_hover_text("Disconnect VPN").clicked() {
                                self.status_msg = format!("Disconnecting VPN '{}'...", v_disc.name);
                                let (tx, rx) = mpsc::channel();
                                self.vpn_rx = Some(rx);
                                let ctx_clone = ctx.clone();
                                thread::spawn(move || {
                                    let _ = tx.send(disconnect_vpn(&v_disc));
                                    ctx_clone.request_repaint();
                                });
                            }
                            if is_custom_vpn {
                                ui.with_layout(
                                    egui::Layout::right_to_left(egui::Align::Center),
                                    |ui| {
                                        if ui
                                            .small_button("✕")
                                            .on_hover_text("Remove custom VPN")
                                            .clicked()
                                        {
                                            self.config
                                                .custom_vpns
                                                .retain(|cv| cv.name != v_name);
                                            self.config.save();
                                            self.trigger_vpn_refresh(ctx);
                                        }
                                    },
                                );
                            }
                        });
                    }
                }

                let any_active_vpn = self.vpns.iter().any(|v| v.active);
                if !self.mounted_remotes.is_empty() || any_active_vpn {
                    ui.add_space(4.0);
                    if ui
                        .small_button("⏏ Disconnect All")
                        .on_hover_text("Unmount all SSH/FTP remotes & disconnect all active VPNs")
                        .clicked()
                    {
                        let mounts: Vec<PathBuf> = self.mounted_remotes.iter().cloned().collect();
                        let active_vpns: Vec<VpnEntry> =
                            self.vpns.iter().filter(|v| v.active).cloned().collect();
                        self.status_msg = "Disconnecting all services...".into();
                        let (tx, rx) = mpsc::channel();
                        self.vpn_rx = Some(rx);
                        let ctx_clone = ctx.clone();
                        thread::spawn(move || {
                            for mp in &mounts {
                                let _ = unmount_remote(mp);
                            }
                            for v in &active_vpns {
                                let _ = disconnect_vpn(v);
                            }
                            let _ = tx.send(Ok("Disconnected all remotes & VPNs".into()));
                            ctx_clone.request_repaint();
                        });
                        self.mounted_remotes.clear();
                    }
                }

                ui.add_space(6.0);
                ui.separator();
                ui.label(
                    RichText::new("FILE TREE")
                        .strong()
                        .small()
                        .color(Color32::from_rgb(61, 174, 233)),
                );
                egui::ScrollArea::vertical()
                    .id_salt("file_tree_scroll")
                    .show(ui, |ui| {
                        let root = directories::UserDirs::new()
                            .map(|u| u.home_dir().to_path_buf())
                            .unwrap_or_else(|| PathBuf::from("/"));
                        self.render_tree_node(ui, &root, 0);
                    });
            });
    }

    fn render_tree_node(&mut self, ui: &mut egui::Ui, dir: &Path, depth: usize) {
        if depth > 6 {
            return;
        }
        let is_expanded = self.expanded_dirs.contains(dir);
        let is_current = dir == self.active().current_dir;
        let name = dir
            .file_name()
            .map(|n| n.to_string_lossy().to_string())
            .unwrap_or_else(|| dir.display().to_string());

        ui.horizontal(|ui| {
            ui.add_space((depth as f32) * 14.0);
            let arrow = if is_expanded { "▾" } else { "▸" };
            if ui
                .add(
                    egui::Button::new(RichText::new(arrow).weak().size(12.0))
                        .frame(false)
                        .min_size(Vec2::new(16.0, 18.0)),
                )
                .clicked()
            {
                if is_expanded {
                    self.expanded_dirs.remove(dir);
                } else {
                    self.expanded_dirs.insert(dir.to_path_buf());
                }
            }
            let icon = if is_expanded { "📂" } else { "📁" };
            let lbl = if is_current {
                RichText::new(format!("{} {}", icon, name))
                    .color(Color32::WHITE)
                    .strong()
            } else {
                RichText::new(format!("{} {}", icon, name)).color(ui.visuals().text_color())
            };
            if ui.selectable_label(is_current, lbl).clicked() {
                let idx = self.active_pane;
                self.focus_area = FocusArea::Pane(idx);
                self.navigate_pane(idx, dir.to_path_buf());
            }
        });

        if is_expanded {
            let children = self
                .tree_cache
                .entry(dir.to_path_buf())
                .or_insert_with(|| list_subdirs(dir, self.config.show_hidden))
                .clone();
            for child in children {
                self.render_tree_node(ui, &child, depth + 1);
            }
        }
    }

    fn render_preview_pane(&mut self, ctx: &egui::Context) {
        if !self.config.show_preview {
            // Free texture & preview buffer memory when hidden
            if self.preview_texture.is_some() || !matches!(self.preview_content, PreviewContent::Empty) {
                self.preview_texture = None;
                self.preview_content = PreviewContent::Empty;
                self.preview_path = None;
            }
            return;
        }
        let resp = egui::SidePanel::right("preview_panel")
            .exact_width(self.preview_width)
            .resizable(true)
            .show(ctx, |ui| {
                ui.add_space(4.0);
                ui.horizontal(|ui| {
                    let pv_focused = self.focus_area == FocusArea::Preview;
                    ui.label(
                        RichText::new(if pv_focused { "● PREVIEW (ACTIVE)" } else { "PREVIEW" })
                            .strong()
                            .small()
                            .color(if pv_focused {
                                Color32::from_rgb(46, 204, 113)
                            } else {
                                Color32::from_rgb(61, 174, 233)
                            }),
                    );
                    ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                        if ui.small_button("+").on_hover_text("Zoom In").clicked() {
                            self.preview_zoom = (self.preview_zoom + 0.15).min(2.5);
                        }
                        if ui
                            .small_button(format!("{}%", (self.preview_zoom * 100.0) as i32))
                            .on_hover_text("Reset Zoom")
                            .clicked()
                        {
                            self.preview_zoom = 1.0;
                        }
                        if ui.small_button("−").on_hover_text("Zoom Out").clicked() {
                            self.preview_zoom = (self.preview_zoom - 0.15).max(0.5);
                        }
                    });
                });
                ui.separator();

                let content_clone = self.preview_content.clone();
                match content_clone {
                    PreviewContent::Empty => {
                        ui.label(RichText::new("Select a file or folder to preview.").weak());
                    }
                    PreviewContent::Error(e) => {
                        ui.colored_label(Color32::LIGHT_RED, e);
                    }
                    PreviewContent::Directory {
                        path,
                        dir_count,
                        file_count,
                        total_size,
                        sample_items,
                        is_git_repo,
                    } => {
                        let name = path
                            .file_name()
                            .map(|n| n.to_string_lossy().to_string())
                            .unwrap_or_else(|| path.display().to_string());
                        ui.heading(format!("📁 {}", name));
                        if is_git_repo {
                            ui.colored_label(Color32::from_rgb(46, 204, 113), "● Git Repository");
                        }
                        ui.label(format!("{} folders • {} files", dir_count, file_count));
                        ui.label(format!("Top-level size: {}", format_size(total_size)));
                        ui.separator();
                        egui::ScrollArea::vertical().show(ui, |ui| {
                            for item in sample_items {
                                ui.label(RichText::new(item).size(13.0 * self.preview_zoom));
                            }
                        });
                    }
                    PreviewContent::Molecule {
                        path,
                        format,
                        atoms_estimate,
                        header,
                        snippet,
                        size,
                    } => {
                        ui.heading(
                            RichText::new(format!("🧬 {} Structure", format))
                                .color(Color32::from_rgb(46, 204, 113)),
                        );
                        ui.label(format!("Atoms (est.): {}  •  {}", atoms_estimate, format_size(size)));
                        if !header.is_empty() {
                            ui.label(RichText::new(header).italics());
                        }
                        ui.horizontal(|ui| {
                            if ui.button(format!("🧬 Open in {}", self.config.mol_cmd)).clicked() {
                                match open_in_command(&self.config.mol_cmd, &path) {
                                    Ok(m) | Err(m) => self.status_msg = m,
                                }
                            }
                            if ui.button(format!("📝 {}", self.config.editor_cmd)).clicked() {
                                match open_in_command(&self.config.editor_cmd, &path) {
                                    Ok(m) | Err(m) => self.status_msg = m,
                                }
                            }
                        });
                        ui.separator();
                        egui::ScrollArea::both().show(ui, |ui| {
                            ui.label(
                                RichText::new(snippet)
                                    .monospace()
                                    .size(12.0 * self.preview_zoom),
                            );
                        });
                    }
                    PreviewContent::Image {
                        width,
                        height,
                        size,
                        ..
                    } => {
                        ui.label(format!("🖼 {}×{}  •  {}", width, height, format_size(size)));
                        ui.separator();
                        if let Some(tex) = &self.preview_texture {
                            let avail = (ui.available_width() - 8.0).max(80.0);
                            let draw_w = avail * self.preview_zoom;
                            let aspect = (height as f32) / (width as f32).max(1.0);
                            egui::ScrollArea::both().show(ui, |ui| {
                                ui.image((tex.id(), Vec2::new(draw_w, draw_w * aspect)));
                            });
                        }
                    }
                    PreviewContent::Text {
                        path,
                        content,
                        truncated,
                        size,
                    } => {
                        let prog = resolve_program_label(&path, &self.config);
                        ui.horizontal_wrapped(|ui| {
                            let line_cnt = content.lines().count();
                            ui.label(
                                RichText::new(format!(
                                    "{} · {} lines · {}",
                                    language_label(&path),
                                    line_cnt,
                                    format_size(size)
                                ))
                                .weak()
                                .small(),
                            );
                            if ui.small_button(format!("Open ({})", prog)).clicked() {
                                match open_in_adequate_program(&path, &self.config) {
                                    Ok(m) | Err(m) => self.status_msg = m,
                                }
                            }
                            if let Some(_) = suggest_run_command(&path) {
                                if ui
                                    .small_button(
                                        RichText::new("▶ Run")
                                            .color(Color32::from_rgb(46, 204, 113))
                                            .strong(),
                                    )
                                    .on_hover_text("Execute script/calculation in Console")
                                    .clicked()
                                {
                                    self.run_file_in_console(&path);
                                }
                            }
                            if ui
                                .selectable_label(self.preview_syntax_highlight, "🎨 Syntax")
                                .on_hover_text("Toggle syntax highlighting")
                                .clicked()
                            {
                                self.preview_syntax_highlight = !self.preview_syntax_highlight;
                            }
                            if ui
                                .selectable_label(
                                    self.tail_follow,
                                    RichText::new("📡 Tail -f").color(if self.tail_follow {
                                        Color32::WHITE
                                    } else {
                                        Color32::from_rgb(46, 204, 113)
                                    }),
                                )
                                .on_hover_text("Live-follow last 16 KB of calculation output (low RAM)")
                                .clicked()
                            {
                                self.tail_follow = !self.tail_follow;
                                if self.tail_follow {
                                    self.editing_inline = false;
                                    self.last_tail_size = fs::metadata(&path).map(|m| m.len()).unwrap_or(0);
                                    self.preview_content = load_tail_preview(&path);
                                    self.last_tail_check = Instant::now();
                                } else {
                                    self.preview_path = None;
                                    self.request_preview(path.clone(), ctx);
                                }
                            }
                            if !truncated {
                                if !self.editing_inline {
                                    if ui
                                        .small_button("✎ Quick Edit")
                                        .on_hover_text("Edit this file directly in Preview")
                                        .clicked()
                                    {
                                        self.inline_edit_buf = content.clone();
                                        self.editing_inline = true;
                                        self.focus_preview_editor = true;
                                    }
                                } else {
                                    let (hotkey_save, hotkey_save_as, hotkey_rename) = ctx.input_mut(|i| {
                                        let cmd = i.modifiers.ctrl || i.modifiers.command;
                                        let save_as = cmd && i.modifiers.shift && i.consume_key(i.modifiers, egui::Key::S);
                                        let save = cmd && !i.modifiers.shift && i.consume_key(i.modifiers, egui::Key::S);
                                        let ren = i.consume_key(egui::Modifiers::NONE, egui::Key::F2);
                                        (save, save_as, ren)
                                    });

                                    if ui
                                        .small_button(
                                            RichText::new("💾 Save")
                                                .color(Color32::from_rgb(61, 174, 233))
                                                .strong(),
                                        )
                                        .on_hover_text("Save (Ctrl+S)")
                                        .clicked()
                                        || hotkey_save
                                    {
                                        match fs::write(&path, &self.inline_edit_buf) {
                                            Ok(_) => {
                                                self.status_msg =
                                                    format!("Saved {}", path.display());
                                                self.editing_inline = false;
                                                self.focus_area = FocusArea::Pane(self.active_pane);
                                                self.preview_path = None;
                                                self.request_preview(path.clone(), ctx);
                                            }
                                            Err(e) => {
                                                self.status_msg = format!("Save failed: {}", e);
                                            }
                                        }
                                    }
                                    if ui
                                        .small_button("Save As...")
                                        .on_hover_text("Save As (Ctrl+Shift+S)")
                                        .clicked()
                                        || hotkey_save_as
                                    {
                                        let start_path = path.display().to_string();
                                        let picked = std::process::Command::new("kdialog")
                                            .args(["--getsavefilename", &start_path])
                                            .output()
                                            .ok()
                                            .filter(|o| o.status.success())
                                            .or_else(|| {
                                                std::process::Command::new("zenity")
                                                    .args(["--file-selection", "--save", "--confirm-overwrite", "--filename", &start_path])
                                                    .output()
                                                    .ok()
                                                    .filter(|o| o.status.success())
                                            })
                                            .and_then(|o| String::from_utf8(o.stdout).ok())
                                            .map(|s| PathBuf::from(s.trim()))
                                            .filter(|p| !p.as_os_str().is_empty());
                                        if let Some(dest) = picked {
                                            match fs::write(&dest, &self.inline_edit_buf) {
                                                Ok(_) => {
                                                    self.status_msg = format!("Saved as {}", dest.display());
                                                    self.editing_inline = false;
                                                    self.focus_area = FocusArea::Pane(self.active_pane);
                                                    self.reload_all_panes();
                                                    self.preview_path = None;
                                                    self.request_preview(dest, ctx);
                                                }
                                                Err(e) => {
                                                    self.status_msg = format!("Save As failed: {}", e);
                                                }
                                            }
                                        }
                                    }
                                    if ui
                                        .small_button("Rename")
                                        .on_hover_text("Rename file (F2)")
                                        .clicked()
                                        || hotkey_rename
                                    {
                                        let cur_name = path
                                            .file_name()
                                            .map(|n| n.to_string_lossy().to_string())
                                            .unwrap_or_default();
                                        self.rename_modal = Some((path.clone(), cur_name));
                                    }
                                    if ui.small_button("Cancel").clicked() {
                                        self.editing_inline = false;
                                        self.focus_area = FocusArea::Pane(self.active_pane);
                                    }
                                }
                            }
                        });
                        if truncated {
                            ui.label(RichText::new("(Showing first 32 KB — open in agemacs to edit)").weak().small());
                        }
                        ui.separator();
                        let font_size = 12.5 * self.preview_zoom;
                        egui::ScrollArea::both()
                            .stick_to_bottom(self.tail_follow)
                            .show(ui, |ui| {
                            if self.editing_inline {
                                let resp = ui.add(
                                    egui::TextEdit::multiline(&mut self.inline_edit_buf)
                                        .font(egui::FontId::monospace(font_size))
                                        .desired_width(ui.available_width())
                                        .desired_rows(28),
                                );
                                if resp.has_focus() {
                                    self.text_input_focused = true;
                                }
                                if self.focus_preview_editor {
                                    resp.request_focus();
                                    self.focus_preview_editor = false;
                                }
                            } else if self.preview_syntax_highlight {
                                let dark = self.config.theme == ThemeMode::Dark;
                                let bg = if dark {
                                    Color32::from_rgb(30, 33, 39)
                                } else {
                                    Color32::from_rgb(250, 250, 252)
                                };
                                let border = if dark {
                                    Color32::from_rgb(55, 60, 70)
                                } else {
                                    Color32::from_rgb(215, 220, 228)
                                };
                                let job = highlight_code(&path, &content, dark, font_size);
                                egui::Frame::NONE
                                    .fill(bg)
                                    .stroke(Stroke::new(1.0, border))
                                    .corner_radius(egui::CornerRadius::same(6))
                                    .inner_margin(egui::Margin::same(10))
                                    .show(ui, |ui| {
                                        ui.add(egui::Label::new(job).extend());
                                    });
                            } else {
                                ui.add(
                                    egui::Label::new(
                                        RichText::new(content).monospace().size(font_size),
                                    )
                                    .wrap(),
                                );
                            }
                        });
                    }
                    PreviewContent::Binary { ext, size, .. } => {
                        ui.label(format!("Binary file (.{})", ext));
                        ui.label(format!("Size: {}", format_size(size)));
                    }
                }
            });
        // Keep preview_width synced if user dragged the panel border
        self.preview_width = resp.response.rect.width().clamp(200.0, 720.0);
    }

    fn render_console_pane(&mut self, ctx: &egui::Context) {
        if self.jump_search_open {
            egui::TopBottomPanel::bottom("jump_search_bar").show(ctx, |ui| {
                ui.horizontal(|ui| {
                    ui.label(
                        RichText::new("/")
                            .monospace()
                            .strong()
                            .color(Color32::from_rgb(61, 174, 233)),
                    );
                    let resp = ui.add(
                        egui::TextEdit::singleline(&mut self.jump_search_query)
                            .desired_width(260.0)
                            .hint_text("Jump to filename (n / Shift+N for next/prev)"),
                    );
                    resp.request_focus();
                    self.text_input_focused = true;
                    if resp.changed() && !self.jump_search_query.is_empty() {
                        let q = self.jump_search_query.to_lowercase();
                        let list = self.active().filtered_entries();
                        if let Some((idx, entry)) = list
                            .iter()
                            .enumerate()
                            .find(|(_, e)| e.name.to_lowercase().contains(&q))
                        {
                            let p = entry.path.clone();
                            let pane = self.active_mut();
                            pane.cursor_idx = Some(idx);
                            pane.scroll_to_cursor = true;
                            pane.selected.clear();
                            pane.selected.insert(p);
                        }
                    }
                    if ui.input(|i| i.key_pressed(egui::Key::Enter) || i.key_pressed(egui::Key::Escape)) {
                        self.jump_search_open = false;
                    }
                });
            });
        }

        if !self.config.show_console {
            self.console.focused = false;
            return;
        }
        ctx.request_repaint_after(Duration::from_millis(60));
        let max_console_h = (ctx.screen_rect().height() * 0.45).max(160.0);
        egui::TopBottomPanel::bottom("console_panel")
            .exact_height(self.console_height.clamp(120.0, max_console_h))
            .min_height(120.0)
            .max_height(max_console_h)
            .resizable(true)
            .show(ctx, |ui| {
                ui.horizontal(|ui| {
                    ui.label(
                        RichText::new(format!(
                            "⌨ Terminal (VT100 bash) — {}",
                            self.console.cwd.display()
                        ))
                        .strong()
                        .small()
                        .color(Color32::from_rgb(61, 174, 233)),
                    );
                    ui.checkbox(&mut self.console.sync_with_explorer, "Sync folder");
                    if ui
                        .small_button("Ctrl+C")
                        .on_hover_text("Send SIGINT to running process")
                        .clicked()
                    {
                        self.console.send_ctrl_c();
                    }
                    if ui.small_button("Clear").clicked() {
                        self.console.clear();
                    }
                    if ui.small_button("Restart").clicked() {
                        self.console.spawn_shell();
                    }
                    if ui.small_button("Pop out Konsole").clicked() {
                        match launch_external_terminal(&self.config, &self.console.cwd) {
                            Ok(m) | Err(m) => self.status_msg = m,
                        }
                    }
                    if ui
                        .small_button("✕ Close")
                        .on_hover_text("Close Console (F4)")
                        .clicked()
                    {
                        self.config.show_console = false;
                        self.console.focused = false;
                        self.config.save();
                    }
                    if self.console.focused {
                        ui.label(
                            RichText::new("● TYPING ACTIVE (Esc or click files to leave)")
                                .small()
                                .color(Color32::from_rgb(46, 204, 113)),
                        );
                    } else {
                        ui.label(RichText::new("Click terminal to type").small().weak());
                    }
                });
                ui.separator();

                let term_bg = Color32::from_rgb(15, 19, 24);
                let border_col = if self.console.focused {
                    Color32::from_rgb(61, 174, 233)
                } else {
                    Color32::from_rgb(45, 52, 60)
                };
                let font_sz = 12.5 * self.ui_font_scale;
                let char_h = font_sz * 1.15;
                let char_w = font_sz * 0.62;
                let avail = ui.available_size();
                let term_h = (avail.y - 12.0).clamp(80.0, max_console_h - 40.0);
                let est_rows = (term_h / char_h).floor().clamp(6.0, 24.0) as u16;
                let est_cols = ((avail.x - 16.0) / char_w).floor().clamp(40.0, 200.0) as u16;
                self.console.resize(est_rows, est_cols);

                let frame_resp = egui::Frame::NONE
                    .fill(term_bg)
                    .stroke(Stroke::new(1.0_f32, border_col))
                    .inner_margin(egui::Margin::same(6))
                    .corner_radius(egui::CornerRadius::same(4))
                    .show(ui, |ui| {
                        ui.spacing_mut().item_spacing.y = 0.0;
                        egui::ScrollArea::vertical()
                            .id_salt("vt100_term_scroll")
                            .max_height(term_h)
                            .stick_to_bottom(true)
                            .show(ui, |ui| {
                                ui.set_min_size(Vec2::new((avail.x - 16.0).max(100.0), term_h));
                                let (lines, (cur_r, cur_c)) = self.console.screen_lines();
                                for (r_idx, line) in lines.iter().enumerate() {
                                    if self.console.focused && r_idx == cur_r as usize {
                                        let c = cur_c as usize;
                                        let mut padded = line.clone();
                                        while padded.chars().count() <= c {
                                            padded.push(' ');
                                        }
                                        let chars: Vec<char> = padded.chars().collect();
                                        let before: String = chars[..c].iter().collect();
                                        let under = chars[c];
                                        let after: String = chars[c + 1..].iter().collect();
                                        ui.horizontal(|ui| {
                                            ui.spacing_mut().item_spacing.x = 0.0;
                                            ui.label(
                                                RichText::new(before)
                                                    .monospace()
                                                    .size(font_sz)
                                                    .color(Color32::from_rgb(220, 226, 232)),
                                            );
                                            ui.label(
                                                RichText::new(under.to_string())
                                                    .monospace()
                                                    .size(font_sz)
                                                    .background_color(Color32::from_rgb(61, 174, 233))
                                                    .color(Color32::BLACK),
                                            );
                                            ui.label(
                                                RichText::new(after)
                                                    .monospace()
                                                    .size(font_sz)
                                                    .color(Color32::from_rgb(220, 226, 232)),
                                            );
                                        });
                                    } else {
                                        ui.label(
                                            RichText::new(line)
                                                .monospace()
                                                .size(font_sz)
                                                .color(Color32::from_rgb(220, 226, 232)),
                                        );
                                    }
                                }
                            });
                    });

                let term_resp = frame_resp.response.interact(egui::Sense::click());
                if term_resp.clicked() || self.focus_console_input {
                    self.console.focused = true;
                    self.focus_console_input = false;
                } else if ctx.input(|i| i.pointer.any_pressed()) && !term_resp.hovered() {
                    self.console.focused = false;
                }

                if self.console.focused {
                    self.text_input_focused = true;
                    let mut to_send: Vec<u8> = Vec::new();
                    ctx.input(|i| {
                        for ev in &i.events {
                            match ev {
                                egui::Event::Text(t) => to_send.extend_from_slice(t.as_bytes()),
                                egui::Event::Paste(t) => to_send.extend_from_slice(t.as_bytes()),
                                egui::Event::Copy => to_send.push(0x03), // Ctrl+C
                                egui::Event::Key {
                                    key,
                                    pressed: true,
                                    modifiers,
                                    ..
                                } => {
                                    if modifiers.ctrl {
                                        match key {
                                            egui::Key::C => to_send.push(0x03),
                                            egui::Key::D => to_send.push(0x04),
                                            egui::Key::L => to_send.push(0x0c),
                                            egui::Key::U => to_send.push(0x15),
                                            egui::Key::A => to_send.push(0x01),
                                            egui::Key::E => to_send.push(0x05),
                                            egui::Key::R => to_send.push(0x12),
                                            egui::Key::W => to_send.push(0x17),
                                            _ => {}
                                        }
                                    } else {
                                        match key {
                                            egui::Key::Enter => to_send.push(b'\r'),
                                            egui::Key::Backspace => to_send.push(0x7f),
                                            egui::Key::Tab => to_send.push(b'\t'),
                                            egui::Key::ArrowUp => to_send.extend_from_slice(b"\x1b[A"),
                                            egui::Key::ArrowDown => to_send.extend_from_slice(b"\x1b[B"),
                                            egui::Key::ArrowRight => to_send.extend_from_slice(b"\x1b[C"),
                                            egui::Key::ArrowLeft => to_send.extend_from_slice(b"\x1b[D"),
                                            egui::Key::Home => to_send.extend_from_slice(b"\x1b[H"),
                                            egui::Key::End => to_send.extend_from_slice(b"\x1b[F"),
                                            egui::Key::Delete => to_send.extend_from_slice(b"\x1b[3~"),
                                            _ => {}
                                        }
                                    }
                                }
                                _ => {}
                            }
                        }
                    });
                    if ctx.input(|i| i.key_pressed(egui::Key::Escape)) {
                        self.console.focused = false;
                        if self.focus_area == FocusArea::Console {
                            self.focus_area = FocusArea::Pane(self.active_pane);
                        }
                    } else if !to_send.is_empty() {
                        self.console.send_raw(&to_send);
                    }
                }
            });
    }

    fn pane_frame_colors(visuals: &egui::Visuals, is_active: bool) -> (Color32, Color32) {
        let accent = Color32::from_rgb(61, 174, 233);
        let base_bg = visuals.panel_fill;
        if is_active {
            let fill = if visuals.dark_mode {
                base_bg.lerp_to_gamma(accent, 0.08)
            } else {
                base_bg.lerp_to_gamma(accent, 0.06)
            };
            (fill, accent)
        } else {
            let fill = if visuals.dark_mode {
                base_bg.lerp_to_gamma(Color32::BLACK, 0.22)
            } else {
                base_bg.lerp_to_gamma(Color32::from_gray(200), 0.25)
            };
            (fill, visuals.widgets.noninteractive.bg_stroke.color)
        }
    }

    fn render_pane(&mut self, ui: &mut egui::Ui, pane_idx: usize, ctx: &egui::Context) {
        let is_active = self.focus_area == FocusArea::Pane(pane_idx);
        let (fill_col, border_col) = Self::pane_frame_colors(ui.visuals(), is_active);

        let pane_frame = egui::Frame::group(ui.style())
            .fill(fill_col)
            .stroke(Stroke::new(if is_active { 2.5 } else { 1.0 }, border_col))
            .corner_radius(egui::CornerRadius::same(8))
            .inner_margin(egui::Margin::same(8))
            .show(ui, |ui| {
                // Row 1: Pane label + Filter
                ui.horizontal_wrapped(|ui| {
                    if self.dual_pane {
                        let label = if pane_idx == 0 {
                            if is_active { "● LEFT (ACTIVE)" } else { "LEFT" }
                        } else if is_active {
                            "● RIGHT (ACTIVE)"
                        } else {
                            "RIGHT"
                        };
                        if ui
                            .selectable_label(
                                is_active,
                                RichText::new(label)
                                    .small()
                                    .strong()
                                    .color(if is_active {
                                        Color32::WHITE
                                    } else {
                                        ui.visuals().weak_text_color()
                                    }),
                            )
                            .clicked()
                        {
                            self.active_pane = pane_idx;
                            self.focus_area = FocusArea::Pane(pane_idx);
                            let dir = self.panes[pane_idx].current_dir.clone();
                            self.console.sync_dir(&dir);
                        }
                    }

                    ui.label("🔎");
                    let filter_w = (ui.available_width() - 120.0).clamp(80.0, 220.0);
                    let resp = ui.add(
                        egui::TextEdit::singleline(&mut self.panes[pane_idx].filter_query)
                            .desired_width(filter_w)
                            .hint_text(if self.panes[pane_idx].recursive_mode {
                                "Subfolder search..."
                            } else {
                                "Filter..."
                            }),
                    );
                    if resp.has_focus() {
                        self.text_input_focused = true;
                    }
                    if self.focus_filter_pane == Some(pane_idx) {
                        resp.request_focus();
                        self.focus_filter_pane = None;
                    }
                    let prev_rec = self.panes[pane_idx].recursive_mode;
                    ui.checkbox(&mut self.panes[pane_idx].recursive_mode, "Subfolders");
                    if self.panes[pane_idx].recursive_mode
                        && ((resp.lost_focus() && ui.input(|i| i.key_pressed(egui::Key::Enter)))
                            || (!prev_rec && !self.panes[pane_idx].filter_query.is_empty())
                            || ui.small_button("Go").clicked())
                    {
                        self.trigger_recursive_search(pane_idx, ctx);
                    }
                    if !self.panes[pane_idx].filter_query.is_empty() && ui.small_button("✕").clicked()
                    {
                        self.panes[pane_idx].filter_query.clear();
                        self.panes[pane_idx].recursive_hits.clear();
                    }
                });

                // Row 2: Compact wrapped action bar (never overlaps on narrow panes)
                ui.horizontal_wrapped(|ui| {
                    if ui
                        .small_button("+ 📁")
                        .on_hover_text("New Folder (F10)")
                        .clicked()
                    {
                        self.active_pane = pane_idx;
                        self.new_folder_modal = Some(String::new());
                    }
                    if ui
                        .small_button("+ 📄")
                        .on_hover_text("New Empty File")
                        .clicked()
                    {
                        self.active_pane = pane_idx;
                        self.new_file_modal = Some(String::new());
                    }
                    if ui
                        .small_button("+ Tab")
                        .on_hover_text("New Tab (Ctrl+T)")
                        .clicked()
                    {
                        let dir = self.panes[pane_idx].current_dir.clone();
                        let sh = self.config.show_hidden;
                        self.panes[pane_idx].open_tab(dir, sh);
                    }
                    if ui
                        .add_enabled(
                            !self.panes[pane_idx].selected.is_empty(),
                            egui::Button::new("🗑 Trash").small(),
                        )
                        .on_hover_text("Move selected to Trash (D / Del)")
                        .clicked()
                    {
                        let paths: Vec<PathBuf> =
                            self.panes[pane_idx].selected.iter().cloned().collect();
                        self.trigger_delete(paths, false, ctx);
                    }
                    if ui
                        .selectable_label(self.config.show_hidden, "Hidden")
                        .clicked()
                    {
                        self.config.show_hidden = !self.config.show_hidden;
                        self.config.save();
                        self.reload_all_panes();
                    }
                    if ui
                        .small_button("⤒ Top")
                        .on_hover_text("Jump to Top (Home / gg)")
                        .clicked()
                    {
                        let list = self.panes[pane_idx].filtered_entries();
                        if !list.is_empty() {
                            let p = list[0].path.clone();
                            let pane = &mut self.panes[pane_idx];
                            pane.cursor_idx = Some(0);
                            pane.scroll_to_cursor = true;
                            pane.selected.clear();
                            pane.selected.insert(p);
                        }
                    }
                    if ui
                        .small_button("⤓ Bottom")
                        .on_hover_text("Jump to Bottom (End / Shift+G)")
                        .clicked()
                    {
                        let list = self.panes[pane_idx].filtered_entries();
                        if !list.is_empty() {
                            let last = list.len() - 1;
                            let p = list[last].path.clone();
                            let pane = &mut self.panes[pane_idx];
                            pane.cursor_idx = Some(last);
                            pane.scroll_to_cursor = true;
                            pane.selected.clear();
                            pane.selected.insert(p);
                        }
                    }
                    if let Some(ref gi) = self.panes[pane_idx].git_info {
                        ui.label(
                            RichText::new(format!("⎇ {}", gi.branch))
                                .small()
                                .strong()
                                .color(Color32::from_rgb(187, 134, 252)),
                        );
                    }
                    if self.panes[pane_idx].visual_anchor.is_some() {
                        ui.label(
                            RichText::new("-- VISUAL --")
                                .small()
                                .strong()
                                .color(Color32::from_rgb(245, 176, 65)),
                        );
                    }
                    if self.compare_mode && self.dual_pane && pane_idx == 0 {
                        if let Some(ref cmp) = self.compare_result {
                            let l2r: Vec<PathBuf> = cmp
                                .only_left
                                .iter()
                                .chain(cmp.newer_left.iter())
                                .cloned()
                                .collect();
                            let r2l: Vec<PathBuf> = cmp
                                .only_right
                                .iter()
                                .chain(cmp.newer_right.iter())
                                .cloned()
                                .collect();
                            if !l2r.is_empty()
                                && ui
                                    .small_button(format!("Sync L→R ({})", l2r.len()))
                                    .clicked()
                            {
                                self.sync_confirm_modal = Some((
                                    true,
                                    l2r,
                                    self.panes[1].current_dir.clone(),
                                ));
                            }
                            if !r2l.is_empty()
                                && ui
                                    .small_button(format!("Sync R→L ({})", r2l.len()))
                                    .clicked()
                            {
                                self.sync_confirm_modal = Some((
                                    false,
                                    r2l,
                                    self.panes[0].current_dir.clone(),
                                ));
                            }
                        }
                    }
                    ui.menu_button(RichText::new("Cols ▾").small(), |ui| {
                        ui.label(RichText::new("Visible Columns").strong().small());
                        ui.separator();
                        let mut changed = false;
                        changed |= ui
                            .checkbox(&mut self.config.show_col_perms, "Permissions")
                            .changed();
                        changed |= ui
                            .checkbox(&mut self.config.show_col_type, "Type")
                            .changed();
                        changed |= ui
                            .checkbox(&mut self.config.show_col_size, "Size")
                            .changed();
                        changed |= ui
                            .checkbox(&mut self.config.show_col_modified, "Modified")
                            .changed();
                        if changed {
                            self.config.save();
                        }
                    });
                    if self.dual_pane && !self.panes[pane_idx].selected.is_empty() {
                        let other_dir = self.panes[1 - pane_idx].current_dir.clone();
                        ui.separator();
                        if ui
                            .add_enabled(
                                !self.transfer_in_progress,
                                egui::Button::new("⚡ Sync").small(),
                            )
                            .on_hover_text(format!(
                                "Background rsync to {} (resumable)",
                                other_dir.display()
                            ))
                            .clicked()
                        {
                            let paths: Vec<PathBuf> =
                                self.panes[pane_idx].selected.iter().cloned().collect();
                            let exclude = self.config.rsync_exclude_scratch;
                            let (tx, rx) = mpsc::channel();
                            self.transfer_rx = Some(rx);
                            self.transfer_in_progress = true;
                            self.status_msg = format!("Syncing {} item(s) via rsync...", paths.len());
                            let dest = other_dir.clone();
                            let ctx_clone = ctx.clone();
                            thread::spawn(move || {
                                let _ = tx.send(rsync_transfer(&paths, &dest, exclude));
                                ctx_clone.request_repaint();
                            });
                        }
                        if ui
                            .small_button("Copy ⇄")
                            .on_hover_text(format!("Copy selected to {}", other_dir.display()))
                            .clicked()
                        {
                            let paths: Vec<PathBuf> =
                                self.panes[pane_idx].selected.iter().cloned().collect();
                            let mut ok = 0;
                            for p in &paths {
                                if copy_to_dir(p, &other_dir).is_ok() {
                                    ok += 1;
                                }
                            }
                            self.status_msg = format!("Copied {} item(s)", ok);
                            self.reload_all_panes();
                        }
                        if ui
                            .small_button("Move ⇄")
                            .on_hover_text(format!("Move selected to {}", other_dir.display()))
                            .clicked()
                        {
                            let paths: Vec<PathBuf> =
                                self.panes[pane_idx].selected.iter().cloned().collect();
                            let mut ok = 0;
                            for p in &paths {
                                if move_to_dir(p, &other_dir).is_ok() {
                                    ok += 1;
                                }
                            }
                            self.panes[pane_idx].selected.clear();
                            self.status_msg = format!("Moved {} item(s)", ok);
                            self.reload_all_panes();
                        }
                    }
                });

                ui.separator();

                if self.panes[pane_idx].recursive_mode {
                    let hits = self.panes[pane_idx].recursive_hits.clone();
                    if self.searching {
                        ui.label("Searching subfolders...");
                    } else {
                        ui.label(RichText::new(format!("{} matches", hits.len())).weak().small());
                    }
                    egui::ScrollArea::vertical()
                        .id_salt(format!("rec_scroll_{}", pane_idx))
                        .show(ui, |ui| {
                            for hit in hits {
                                let (icon, col, _) = file_visual_style(
                                    hit.is_dir,
                                    hit.path
                                        .extension()
                                        .map(|e| e.to_string_lossy().to_lowercase())
                                        .unwrap_or_default()
                                        .as_str(),
                                    &self.config,
                                );
                                let is_sel = self.panes[pane_idx].selected.contains(&hit.path);
                                let resp = ui.selectable_label(
                                    is_sel,
                                    RichText::new(format!("{}  {}", icon, hit.rel_path)).color(col),
                                );
                                if resp.middle_clicked() && hit.is_dir {
                                    let sh = self.config.show_hidden;
                                    self.panes[pane_idx].open_tab(hit.path.clone(), sh);
                                }
                                if resp.clicked() {
                                    self.active_pane = pane_idx;
                                    self.panes[pane_idx].selected.clear();
                                    self.panes[pane_idx].selected.insert(hit.path.clone());
                                    self.request_preview(hit.path.clone(), ctx);
                                }
                                if resp.double_clicked() {
                                    if hit.is_dir {
                                        self.navigate_pane(pane_idx, hit.path);
                                    } else {
                                        match open_in_adequate_program(&hit.path, &self.config) {
                                            Ok(m) | Err(m) => self.status_msg = m,
                                        }
                                    }
                                }
                            }
                        });
                    return;
                }

                // Tab bar (shown when pane has multiple tabs, e.g. mounted remotes)
                if self.panes[pane_idx].tabs.len() > 1 {
                    let mut switch_to: Option<usize> = None;
                    let mut close_idx: Option<usize> = None;
                    ui.horizontal_wrapped(|ui| {
                        let active_t = self.panes[pane_idx].active_tab;
                        for (t_idx, t_path) in self.panes[pane_idx].tabs.iter().enumerate() {
                            let label = t_path
                                .file_name()
                                .map(|n| n.to_string_lossy().to_string())
                                .filter(|s| !s.is_empty())
                                .unwrap_or_else(|| t_path.display().to_string());
                            let is_cur = t_idx == active_t;
                            ui.horizontal(|ui| {
                                ui.spacing_mut().item_spacing.x = 2.0;
                                if ui.selectable_label(is_cur, RichText::new(label).small()).clicked() {
                                    switch_to = Some(t_idx);
                                }
                                if ui.small_button("×").clicked() {
                                    close_idx = Some(t_idx);
                                }
                            });
                        }
                    });
                    let sh = self.config.show_hidden;
                    if let Some(idx) = close_idx {
                        self.panes[pane_idx].close_tab(idx, sh);
                    } else if let Some(idx) = switch_to {
                        self.panes[pane_idx].switch_tab(idx, sh);
                    }
                    ui.separator();
                }

                // Sortable & resizable Dolphin-style table header with column visibility toggles
                const ROW_PAD_X: f32 = 8.0;
                const HANDLE_W: f32 = 6.0;
                const SCROLL_RESERVE: f32 = 14.0;
                let show_perms =
                    self.config.view_mode == ViewMode::Details && self.config.show_col_perms;
                let show_type =
                    self.config.view_mode == ViewMode::Details && self.config.show_col_type;
                let show_size =
                    self.config.view_mode == ViewMode::Details && self.config.show_col_size;
                let show_mod =
                    self.config.view_mode == ViewMode::Details && self.config.show_col_modified;

                let perms_w = if show_perms { self.col_perms_w } else { 0.0 };
                let type_w = if show_type { self.col_type_w } else { 0.0 };
                let size_w = if show_size { self.col_size_w } else { 0.0 };
                let mod_w = if show_mod { self.col_mod_w } else { 0.0 };
                let handle_count = (show_perms as usize
                    + show_type as usize
                    + show_size as usize
                    + show_mod as usize) as f32;
                let meta_total = perms_w + type_w + size_w + mod_w + HANDLE_W * handle_count;
                let avail_w = (ui.available_width() - SCROLL_RESERVE).max(160.0);
                let name_w = (avail_w - ROW_PAD_X * 2.0 - meta_total).max(80.0);

                let header_bg = match self.config.theme {
                    ThemeMode::Dark => Color32::from_rgb(34, 39, 46),
                    ThemeMode::Light => Color32::from_rgb(235, 239, 244),
                };

                egui::Frame::NONE
                    .fill(header_bg)
                    .corner_radius(egui::CornerRadius::same(4))
                    .inner_margin(egui::Margin::symmetric(ROW_PAD_X as i8, 4))
                    .show(ui, |ui| {
                        ui.horizontal(|ui| {
                            ui.spacing_mut().item_spacing.x = 0.0;
                            let sb = self.panes[pane_idx].sort_by;
                            let arrow = if self.panes[pane_idx].sort_asc { " ▲" } else { " ▼" };

                            table_cell(
                                ui,
                                name_w,
                                18.0,
                                egui::Layout::left_to_right(egui::Align::Center),
                                |ui| {
                                    let lbl = if sb == SortBy::Name {
                                        format!("Name{}", arrow)
                                    } else {
                                        "Name".into()
                                    };
                                    if ui
                                        .add_sized(
                                            [ui.available_width(), 18.0],
                                            egui::Button::new(
                                                RichText::new(lbl).strong().small(),
                                            )
                                            .selected(sb == SortBy::Name),
                                        )
                                        .clicked()
                                    {
                                        if sb == SortBy::Name {
                                            self.panes[pane_idx].sort_asc =
                                                !self.panes[pane_idx].sort_asc;
                                        } else {
                                            self.panes[pane_idx].sort_by = SortBy::Name;
                                            self.panes[pane_idx].sort_asc = true;
                                        }
                                        let (s, a) = (
                                            self.panes[pane_idx].sort_by,
                                            self.panes[pane_idx].sort_asc,
                                        );
                                        sort_entries(&mut self.panes[pane_idx].entries, s, a);
                                    }
                                },
                            );

                            if show_perms {
                                col_resize_handle(ui, "perms_res", &mut self.col_perms_w, 56.0, 120.0);
                                table_cell(
                                    ui,
                                    perms_w,
                                    18.0,
                                    egui::Layout::right_to_left(egui::Align::Center),
                                    |ui| {
                                        let lbl = if sb == SortBy::Perms {
                                            format!("Perms{}", arrow)
                                        } else {
                                            "Perms".into()
                                        };
                                        let r = ui.add_sized(
                                            [ui.available_width(), 18.0],
                                            egui::Button::new(
                                                RichText::new(lbl).strong().small(),
                                            )
                                            .selected(sb == SortBy::Perms),
                                        );
                                        if r.clicked() {
                                            if sb == SortBy::Perms {
                                                self.panes[pane_idx].sort_asc =
                                                    !self.panes[pane_idx].sort_asc;
                                            } else {
                                                self.panes[pane_idx].sort_by = SortBy::Perms;
                                                self.panes[pane_idx].sort_asc = true;
                                            }
                                            let (s, a) = (
                                                self.panes[pane_idx].sort_by,
                                                self.panes[pane_idx].sort_asc,
                                            );
                                            sort_entries(&mut self.panes[pane_idx].entries, s, a);
                                        }
                                    },
                                );
                            }

                            if show_type {
                                col_resize_handle(ui, "type_res", &mut self.col_type_w, 46.0, 130.0);
                                table_cell(
                                    ui,
                                    type_w,
                                    18.0,
                                    egui::Layout::right_to_left(egui::Align::Center),
                                    |ui| {
                                        let lbl = if sb == SortBy::Kind {
                                            format!("Type{}", arrow)
                                        } else {
                                            "Type".into()
                                        };
                                        let r = ui.add_sized(
                                            [ui.available_width(), 18.0],
                                            egui::Button::new(
                                                RichText::new(lbl).strong().small(),
                                            )
                                            .selected(sb == SortBy::Kind),
                                        );
                                        if r.clicked() {
                                            if sb == SortBy::Kind {
                                                self.panes[pane_idx].sort_asc =
                                                    !self.panes[pane_idx].sort_asc;
                                            } else {
                                                self.panes[pane_idx].sort_by = SortBy::Kind;
                                                self.panes[pane_idx].sort_asc = true;
                                            }
                                            let (s, a) = (
                                                self.panes[pane_idx].sort_by,
                                                self.panes[pane_idx].sort_asc,
                                            );
                                            sort_entries(&mut self.panes[pane_idx].entries, s, a);
                                        }
                                    },
                                );
                            }

                            if show_size {
                                col_resize_handle(ui, "size_res", &mut self.col_size_w, 52.0, 150.0);
                                table_cell(
                                    ui,
                                    size_w,
                                    18.0,
                                    egui::Layout::right_to_left(egui::Align::Center),
                                    |ui| {
                                        let lbl = if sb == SortBy::Size {
                                            format!("Size{}", arrow)
                                        } else {
                                            "Size".into()
                                        };
                                        let r = ui.add_sized(
                                            [ui.available_width(), 18.0],
                                            egui::Button::new(
                                                RichText::new(lbl).strong().small(),
                                            )
                                            .selected(sb == SortBy::Size),
                                        );
                                        if r.clicked() {
                                            if sb == SortBy::Size {
                                                self.panes[pane_idx].sort_asc =
                                                    !self.panes[pane_idx].sort_asc;
                                            } else {
                                                self.panes[pane_idx].sort_by = SortBy::Size;
                                                self.panes[pane_idx].sort_asc = true;
                                            }
                                            let (s, a) = (
                                                self.panes[pane_idx].sort_by,
                                                self.panes[pane_idx].sort_asc,
                                            );
                                            sort_entries(&mut self.panes[pane_idx].entries, s, a);
                                        }
                                    },
                                );
                            }

                            if show_mod {
                                col_resize_handle(ui, "mod_res", &mut self.col_mod_w, 64.0, 220.0);
                                table_cell(
                                    ui,
                                    mod_w,
                                    18.0,
                                    egui::Layout::right_to_left(egui::Align::Center),
                                    |ui| {
                                        let lbl = if sb == SortBy::Modified {
                                            format!("Modified{}", arrow)
                                        } else {
                                            "Modified".into()
                                        };
                                        let r = ui.add_sized(
                                            [ui.available_width(), 18.0],
                                            egui::Button::new(
                                                RichText::new(lbl).strong().small(),
                                            )
                                            .selected(sb == SortBy::Modified),
                                        );
                                        if r.clicked() {
                                            if sb == SortBy::Modified {
                                                self.panes[pane_idx].sort_asc =
                                                    !self.panes[pane_idx].sort_asc;
                                            } else {
                                                self.panes[pane_idx].sort_by = SortBy::Modified;
                                                self.panes[pane_idx].sort_asc = true;
                                            }
                                            let (s, a) = (
                                                self.panes[pane_idx].sort_by,
                                                self.panes[pane_idx].sort_asc,
                                            );
                                            sort_entries(&mut self.panes[pane_idx].entries, s, a);
                                        }
                                    },
                                );
                            }
                        });
                    });

                ui.add_space(2.0);

                let list = self.panes[pane_idx].filtered_entries();
                let zebra_bg = match self.config.theme {
                    ThemeMode::Dark => Color32::from_rgb(28, 32, 36),
                    ThemeMode::Light => Color32::from_rgb(246, 248, 250),
                };

                egui::ScrollArea::vertical()
                    .id_salt(format!("pane_scroll_{}", pane_idx))
                    .show(ui, |ui| {
                        if self.config.view_mode == ViewMode::Icons {
                            let tile_w = 104.0 * self.ui_font_scale;
                            let cols = ((ui.available_width() / (tile_w + 8.0)).floor() as usize).max(1);
                            egui::Grid::new(format!("icons_grid_{}", pane_idx))
                                .spacing([8.0, 8.0])
                                .show(ui, |ui| {
                                    for (row_idx, entry) in list.iter().enumerate() {
                                        let is_sel = self.panes[pane_idx].selected.contains(&entry.path);
                                        let (icon, accent, _) = file_visual_style(
                                            entry.is_dir,
                                            &entry.extension,
                                            &self.config,
                                        );
                                        let bg = if is_sel {
                                            ui.visuals().selection.bg_fill
                                        } else {
                                            Color32::TRANSPARENT
                                        };
                                        let resp = egui::Frame::NONE
                                            .fill(bg)
                                            .corner_radius(egui::CornerRadius::same(6))
                                            .inner_margin(egui::Margin::same(6))
                                            .show(ui, |ui| {
                                                ui.set_width(tile_w);
                                                ui.vertical_centered(|ui| {
                                                    ui.label(
                                                        RichText::new(icon)
                                                            .color(accent)
                                                            .size(30.0 * self.ui_font_scale),
                                                    );
                                                    ui.add(
                                                        egui::Label::new(
                                                            RichText::new(&entry.name)
                                                                .size(12.0 * self.ui_font_scale)
                                                                .color(if is_sel {
                                                                    Color32::WHITE
                                                                } else {
                                                                    ui.visuals().text_color()
                                                                }),
                                                        )
                                                        .truncate(),
                                                    );
                                                });
                                            })
                                            .response
                                            .interact(egui::Sense::click());
                                        if resp.middle_clicked() && entry.is_dir {
                                            let sh = self.config.show_hidden;
                                            self.panes[pane_idx].open_tab(entry.path.clone(), sh);
                                        }
                                        if resp.clicked() {
                                            self.active_pane = pane_idx;
                                            self.focus_area = FocusArea::Pane(pane_idx);
                                            self.panes[pane_idx].selected.clear();
                                            self.panes[pane_idx].selected.insert(entry.path.clone());
                                            self.panes[pane_idx].cursor_idx = Some(row_idx);
                                            self.request_preview(entry.path.clone(), ctx);
                                        }
                                        if resp.double_clicked() {
                                            if entry.is_dir {
                                                self.navigate_pane(pane_idx, entry.path.clone());
                                            } else {
                                                match open_in_adequate_program(&entry.path, &self.config) {
                                                    Ok(m) | Err(m) => self.status_msg = m,
                                                }
                                            }
                                        }
                                        if (row_idx + 1) % cols == 0 {
                                            ui.end_row();
                                        }
                                    }
                                });
                            return;
                        }
                        for (row_idx, entry) in list.iter().enumerate() {
                            let is_sel = self.panes[pane_idx].selected.contains(&entry.path);
                            let (icon, accent, badge) =
                                file_visual_style(entry.is_dir, &entry.extension, &self.config);

                            let row_bg = if is_sel {
                                ui.visuals().selection.bg_fill
                            } else if row_idx % 2 == 1 {
                                zebra_bg
                            } else {
                                Color32::TRANSPARENT
                            };

                            let row_font = 13.5 * self.ui_font_scale;
                            let meta_font = 11.5 * self.ui_font_scale;
                            let pill_bg = Color32::from_rgba_unmultiplied(
                                accent.r(),
                                accent.g(),
                                accent.b(),
                                if is_sel { 70 } else { 32 },
                            );

                            let frame_resp = egui::Frame::NONE
                                .fill(row_bg)
                                .corner_radius(egui::CornerRadius::same(6))
                                .inner_margin(egui::Margin::symmetric(ROW_PAD_X as i8, 5))
                                .show(ui, |ui| {
                                    let row_h = row_font + 4.0;
                                    let meta_col = if is_sel {
                                        Color32::from_rgb(230, 240, 250)
                                    } else {
                                        ui.visuals().weak_text_color()
                                    };
                                    ui.horizontal(|ui| {
                                        ui.spacing_mut().item_spacing.x = 0.0;

                                        // Name column (exact fixed width, clipped + truncated so it never overlaps)
                                        table_cell(
                                            ui,
                                            name_w,
                                            row_h,
                                            egui::Layout::left_to_right(egui::Align::Center),
                                            |ui| {
                                                if self.config.show_file_icons {
                                                    ui.label(
                                                        RichText::new(icon)
                                                            .color(accent)
                                                            .size(15.5 * self.ui_font_scale),
                                                    );
                                                    ui.add_space(6.0);
                                                }
                                                let name_col = if is_sel {
                                                    Color32::WHITE
                                                } else if entry.is_dir {
                                                    accent
                                                } else {
                                                    ui.visuals().text_color()
                                                };
                                                let name_text = if entry.is_dir {
                                                    RichText::new(&entry.name)
                                                        .color(name_col)
                                                        .size(row_font)
                                                        .strong()
                                                } else {
                                                    RichText::new(&entry.name)
                                                        .color(name_col)
                                                        .size(row_font)
                                                };
                                                ui.add(egui::Label::new(name_text).truncate());
                                                if let Some(ref gi) = self.panes[pane_idx].git_info {
                                                    if let Some(st) = gi.statuses.get(&entry.path) {
                                                        let col = match st {
                                                            crate::git_status::GitFileState::Modified => Color32::from_rgb(245, 176, 65),
                                                            crate::git_status::GitFileState::Added => Color32::from_rgb(46, 204, 113),
                                                            crate::git_status::GitFileState::Untracked => Color32::from_rgb(130, 170, 255),
                                                            crate::git_status::GitFileState::Deleted | crate::git_status::GitFileState::Conflict => Color32::from_rgb(236, 112, 99),
                                                            crate::git_status::GitFileState::Renamed => Color32::from_rgb(187, 134, 252),
                                                        };
                                                        ui.label(RichText::new(st.badge()).small().strong().color(col));
                                                    }
                                                }
                                                if self.compare_mode {
                                                    if let Some(ref cmp) = self.compare_result {
                                                        let map = if pane_idx == 0 { &cmp.left_map } else { &cmp.right_map };
                                                        if let Some(diff) = map.get(&entry.name) {
                                                            match diff {
                                                                SyncDiff::OnlyHere => {
                                                                    ui.label(RichText::new("＋").small().color(Color32::from_rgb(46, 204, 113)));
                                                                }
                                                                SyncDiff::NewerHere => {
                                                                    ui.label(RichText::new("↑").small().color(Color32::from_rgb(61, 174, 233)));
                                                                }
                                                                SyncDiff::OlderHere => {
                                                                    ui.label(RichText::new("↓").small().color(Color32::from_rgb(245, 176, 65)));
                                                                }
                                                                SyncDiff::Same => {}
                                                            }
                                                        }
                                                    }
                                                }
                                            },
                                        );

                                        if show_perms {
                                            ui.add_space(HANDLE_W);
                                            table_cell(
                                                ui,
                                                perms_w,
                                                row_h,
                                                egui::Layout::right_to_left(egui::Align::Center),
                                                |ui| {
                                                    ui.add(
                                                        egui::Label::new(
                                                            RichText::new(format_perms(entry.mode))
                                                                .size(meta_font * 0.88)
                                                                .monospace()
                                                                .color(meta_col),
                                                        )
                                                        .truncate(),
                                                    );
                                                },
                                            );
                                        }

                                        if show_type {
                                            ui.add_space(HANDLE_W);
                                            table_cell(
                                                ui,
                                                type_w,
                                                row_h,
                                                egui::Layout::right_to_left(egui::Align::Center),
                                                |ui| {
                                                    egui::Frame::NONE
                                                        .fill(pill_bg)
                                                        .corner_radius(egui::CornerRadius::same(4))
                                                        .inner_margin(egui::Margin::symmetric(5, 1))
                                                        .show(ui, |ui| {
                                                            ui.add(
                                                                egui::Label::new(
                                                                    RichText::new(badge)
                                                                        .size(meta_font * 0.9)
                                                                        .strong()
                                                                        .color(if is_sel {
                                                                            Color32::WHITE
                                                                        } else {
                                                                            accent
                                                                        }),
                                                                )
                                                                .truncate(),
                                                            );
                                                        });
                                                },
                                            );
                                        }

                                        if show_size {
                                            ui.add_space(HANDLE_W);
                                            table_cell(
                                                ui,
                                                size_w,
                                                row_h,
                                                egui::Layout::right_to_left(egui::Align::Center),
                                                |ui| {
                                                    ui.add(
                                                        egui::Label::new(
                                                            RichText::new(if entry.is_dir {
                                                                self.panes[pane_idx]
                                                                    .dir_sizes
                                                                    .get(&entry.path)
                                                                    .map(|s| format_size(*s))
                                                                    .unwrap_or_else(|| "—".into())
                                                            } else {
                                                                format_size(entry.size)
                                                            })
                                                            .size(meta_font)
                                                            .monospace()
                                                            .color(meta_col),
                                                        )
                                                        .truncate(),
                                                    );
                                                },
                                            );
                                        }

                                        if show_mod {
                                            ui.add_space(HANDLE_W);
                                            table_cell(
                                                ui,
                                                mod_w,
                                                row_h,
                                                egui::Layout::right_to_left(egui::Align::Center),
                                                |ui| {
                                                    ui.add(
                                                        egui::Label::new(
                                                            RichText::new(format_modified(
                                                                entry.modified,
                                                                self.config.date_format,
                                                            ))
                                                            .size(meta_font)
                                                            .color(meta_col),
                                                        )
                                                        .truncate(),
                                                    );
                                                },
                                            );
                                        }
                                    });
                                });

                            let resp = frame_resp.response.interact(egui::Sense::click_and_drag());
                            if resp.drag_started() {
                                if self.panes[pane_idx].selected.contains(&entry.path) {
                                    self.dragging_paths = self.panes[pane_idx].selected.iter().cloned().collect();
                                } else {
                                    self.dragging_paths = vec![entry.path.clone()];
                                }
                            }
                            if !self.dragging_paths.is_empty() && entry.is_dir && resp.hovered() {
                                self.drag_hover_target = Some(entry.path.clone());
                            }
                            if self.panes[pane_idx].scroll_to_cursor
                                && self.panes[pane_idx].cursor_idx == Some(row_idx)
                            {
                                resp.scroll_to_me(Some(egui::Align::Center));
                                self.panes[pane_idx].scroll_to_cursor = false;
                            }
                            if resp.middle_clicked() && entry.is_dir {
                                let sh = self.config.show_hidden;
                                self.panes[pane_idx].open_tab(entry.path.clone(), sh);
                            }
                            if resp.clicked() {
                                self.active_pane = pane_idx;
                                self.focus_area = FocusArea::Pane(pane_idx);
                                let multi = ui.input(|i| i.modifiers.ctrl || i.modifiers.shift);
                                if !multi {
                                    self.panes[pane_idx].selected.clear();
                                }
                                if is_sel && multi {
                                    self.panes[pane_idx].selected.remove(&entry.path);
                                } else {
                                    self.panes[pane_idx].selected.insert(entry.path.clone());
                                    self.panes[pane_idx].cursor_idx = Some(row_idx);
                                    self.request_preview(entry.path.clone(), ctx);
                                }
                                let dir = self.panes[pane_idx].current_dir.clone();
                                self.console.sync_dir(&dir);
                            }
                            if resp.double_clicked() {
                                self.active_pane = pane_idx;
                                self.focus_area = FocusArea::Pane(pane_idx);
                                if entry.is_dir {
                                    self.navigate_pane(pane_idx, entry.path.clone());
                                } else {
                                    match open_in_adequate_program(&entry.path, &self.config) {
                                        Ok(m) | Err(m) => self.status_msg = m,
                                    }
                                }
                            }
                            resp.context_menu(|ui| {
                                let prog = resolve_program_label(&entry.path, &self.config);
                                if ui.button(format!("Open ({})", prog)).clicked() {
                                    if entry.is_dir {
                                        self.navigate_pane(pane_idx, entry.path.clone());
                                    } else {
                                        match open_in_adequate_program(&entry.path, &self.config) {
                                            Ok(m) | Err(m) => self.status_msg = m,
                                        }
                                    }
                                    ui.close_menu();
                                }
                                if entry.is_dir && ui.button("Open in New Tab").clicked() {
                                    let sh = self.config.show_hidden;
                                    self.panes[pane_idx].open_tab(entry.path.clone(), sh);
                                    ui.close_menu();
                                }
                                if ui.button("📋 Copy Path").clicked() {
                                    let p = entry.path.to_string_lossy().to_string();
                                    ui.ctx().copy_text(p.clone());
                                    self.status_msg = format!("Copied path: {}", p);
                                    ui.close_menu();
                                }
                                let lower_name = entry.name.to_lowercase();
                                if !entry.is_dir
                                    && (lower_name.ends_with(".zip")
                                        || lower_name.ends_with(".tar.gz")
                                        || lower_name.ends_with(".tgz")
                                        || lower_name.ends_with(".tar.xz")
                                        || lower_name.ends_with(".tar.bz2")
                                        || lower_name.ends_with(".tar"))
                                    && ui.button("📦 Extract Here").clicked()
                                {
                                    self.task_manager.spawn_extract(entry.path.clone());
                                    self.show_tasks_drawer = true;
                                    ui.close_menu();
                                }
                                if ui.button("📦 Compress to .tar.gz").clicked() {
                                    let mut paths: Vec<PathBuf> =
                                        self.panes[pane_idx].selected.iter().cloned().collect();
                                    if paths.is_empty() {
                                        paths.push(entry.path.clone());
                                    }
                                    let dir = self.panes[pane_idx].current_dir.clone();
                                    self.task_manager.spawn_compress(paths, dir);
                                    self.show_tasks_drawer = true;
                                    ui.close_menu();
                                }
                                if ui.button("🔗 Create Symlink Here").clicked() {
                                    let dir = self.panes[pane_idx].current_dir.clone();
                                    let link_name = format!("{}.link", entry.name);
                                    match create_symlink(&entry.path, &dir, &link_name) {
                                        Ok(p) => {
                                            self.status_msg =
                                                format!("Created symlink {}", p.display());
                                            self.reload_all_panes();
                                        }
                                        Err(e) => self.status_msg = e,
                                    }
                                    ui.close_menu();
                                }
                                if self.panes[pane_idx].selected.len() == 2
                                    && ui.button("⇄ Compare (Diff) 2 Selected").clicked()
                                {
                                    let mut it = self.panes[pane_idx].selected.iter();
                                    if let (Some(a), Some(b)) = (it.next(), it.next()) {
                                        self.config.show_console = true;
                                        let cmd = format!(
                                            "diff -u '{}' '{}'",
                                            a.display(),
                                            b.display()
                                        );
                                        self.console.run_command(&cmd);
                                    }
                                    ui.close_menu();
                                }
                                if ui.button("ℹ Properties (Alt+Enter)").clicked() {
                                    let (sz, count) = dir_total_size(&entry.path);
                                    let link_target = fs::read_link(&entry.path).ok();
                                    self.properties_modal = Some((
                                        entry.path.clone(),
                                        sz,
                                        count,
                                        entry.mode & 0o777,
                                        link_target,
                                    ));
                                    ui.close_menu();
                                }
                                if !entry.is_dir && suggest_run_command(&entry.path).is_some() {
                                    if ui.button("▶ Run Calculation / Script").clicked() {
                                        self.run_file_in_console(&entry.path);
                                        ui.close_menu();
                                    }
                                }
                                if ui.button(format!("Open in {}", self.config.editor_cmd)).clicked() {
                                    match open_in_command(&self.config.editor_cmd, &entry.path) {
                                        Ok(m) | Err(m) => self.status_msg = m,
                                    }
                                    ui.close_menu();
                                }
                                if !entry.is_dir
                                    && ui.button(format!("Open in {}", self.config.mol_cmd)).clicked()
                                {
                                    match open_in_command(&self.config.mol_cmd, &entry.path) {
                                        Ok(m) | Err(m) => self.status_msg = m,
                                    }
                                    ui.close_menu();
                                }
                                if entry.is_dir && ui.button("Search in AgyDesk").clicked() {
                                    match launch_in_dir(&self.config.glint_cmd, &entry.path) {
                                        Ok(m) | Err(m) => self.status_msg = m,
                                    }
                                    ui.close_menu();
                                }
                                ui.separator();
                                if ui.button("Rename (F2)").clicked() {
                                    self.rename_modal =
                                        Some((entry.path.clone(), entry.name.clone()));
                                    ui.close_menu();
                                }
                                if ui.button("Move to Trash (D / Del)").clicked() {
                                    self.trigger_delete(vec![entry.path.clone()], false, ctx);
                                    ui.close_menu();
                                }
                                if ui.button("Delete Permanently").clicked() {
                                    self.trigger_delete(vec![entry.path.clone()], true, ctx);
                                    ui.close_menu();
                                }
                            });
                        }
                    });
            });

        if !self.any_modal_open() {
            let clicked_inside = ui.ctx().input(|i| {
                i.pointer.any_pressed()
                    && i.pointer
                        .interact_pos()
                        .map(|p| pane_frame.response.rect.contains(p))
                        .unwrap_or(false)
            });
            if clicked_inside {
                self.active_pane = pane_idx;
                self.focus_area = FocusArea::Pane(pane_idx);
            }
        }
    }

    fn render_explorer_center(&mut self, ctx: &egui::Context) {
        egui::CentralPanel::default().show(ctx, |ui| {
            let nav_id = egui::Id::new("agyfiles_nav_focus");
            let _ = ui.interact(
                egui::Rect::from_min_size(ui.min_rect().min, Vec2::splat(1.0)),
                nav_id,
                egui::Sense::focusable_noninteractive(),
            );
            if self.dual_pane {
                ui.columns(2, |cols| {
                    self.render_pane(&mut cols[0], 0, ctx);
                    self.render_pane(&mut cols[1], 1, ctx);
                });
            } else {
                self.render_pane(ui, 0, ctx);
            }
        });
    }

    fn render_settings_view(&mut self, ctx: &egui::Context) {
        egui::CentralPanel::default().show(ctx, |ui| {
            ui.heading("⚙ AgyFiles Settings");
            ui.separator();
            egui::ScrollArea::vertical().show(ui, |ui| {
                ui.label(RichText::new("Appearance & Behavior").strong());
                ui.horizontal(|ui| {
                    ui.label("Theme:");
                    if ui
                        .radio_value(&mut self.config.theme, ThemeMode::Dark, "KDE Breeze Dark")
                        .changed()
                        || ui
                            .radio_value(
                                &mut self.config.theme,
                                ThemeMode::Light,
                                "KDE Breeze Light",
                            )
                            .changed()
                    {
                        self.config.save();
                    }
                });
                ui.horizontal(|ui| {
                    ui.label("Date Format:");
                    if ui
                        .radio_value(&mut self.config.date_format, DateFormat::Relative, "Relative (5m ago)")
                        .changed()
                        || ui
                            .radio_value(&mut self.config.date_format, DateFormat::Iso, "ISO (2026-12-08 13:20)")
                            .changed()
                        || ui
                            .radio_value(&mut self.config.date_format, DateFormat::Short, "Short (Dec 08 13:20)")
                            .changed()
                    {
                        self.config.save();
                    }
                });
                if ui
                    .checkbox(
                        &mut self.config.respect_gitignore,
                        "Respect .gitignore in subfolder search",
                    )
                    .changed()
                {
                    self.config.save();
                }
                if ui
                    .checkbox(
                        &mut self.config.auto_watch_fs,
                        "Auto-watch local folders for live refresh",
                    )
                    .changed()
                {
                    self.config.save();
                    self.sync_watcher();
                }

                ui.add_space(10.0);
                ui.label(RichText::new("Display, View Mode & Toolbar Icons (Dolphin-style)").strong());
                ui.horizontal(|ui| {
                    ui.label("View Mode:");
                    if ui
                        .radio_value(&mut self.config.view_mode, ViewMode::Details, "☰ Details (Table)")
                        .changed()
                        || ui
                            .radio_value(&mut self.config.view_mode, ViewMode::Icons, "▦ Icons (Grid)")
                            .changed()
                        || ui
                            .radio_value(&mut self.config.view_mode, ViewMode::Compact, "▤ Compact")
                            .changed()
                    {
                        self.config.save();
                    }
                });
                ui.horizontal_wrapped(|ui| {
                    ui.label("Visible Columns:");
                    let mut ch = false;
                    ch |= ui.checkbox(&mut self.config.show_file_icons, "File Icons").changed();
                    ch |= ui.checkbox(&mut self.config.show_col_perms, "Permissions").changed();
                    ch |= ui.checkbox(&mut self.config.show_col_type, "Type").changed();
                    ch |= ui.checkbox(&mut self.config.show_col_size, "Size").changed();
                    ch |= ui.checkbox(&mut self.config.show_col_modified, "Modified").changed();
                    if ch {
                        self.config.save();
                    }
                });
                ui.horizontal_wrapped(|ui| {
                    ui.label("Exposed Toolbar Icons:");
                    let mut ch = false;
                    ch |= ui
                        .checkbox(&mut self.config.show_toolbar_view_modes, "☰/▦/▤ View Modes")
                        .changed();
                    ch |= ui
                        .checkbox(&mut self.config.show_toolbar_split, "◫ Split Pane")
                        .changed();
                    ch |= ui
                        .checkbox(&mut self.config.show_toolbar_preview, "◨ Preview")
                        .changed();
                    ch |= ui
                        .checkbox(&mut self.config.show_toolbar_console, "⌨ Console")
                        .changed();
                    ch |= ui
                        .checkbox(&mut self.config.show_toolbar_hidden, "👁 Hidden Files")
                        .changed();
                    if ch {
                        self.config.save();
                    }
                });

                ui.add_space(10.0);
                ui.label(RichText::new("Ecosystem Programs (Open in Adequate Program)").strong());
                egui::Grid::new("prog_grid")
                    .num_columns(2)
                    .spacing([12.0, 6.0])
                    .show(ui, |ui| {
                        ui.label("Editor command:");
                        ui.text_edit_singleline(&mut self.config.editor_cmd);
                        ui.end_row();
                        ui.label("Molecule viewer:");
                        ui.text_edit_singleline(&mut self.config.mol_cmd);
                        ui.end_row();
                        ui.label("Search / Duplicates:");
                        ui.text_edit_singleline(&mut self.config.glint_cmd);
                        ui.end_row();
                        ui.label("External Terminal:");
                        ui.text_edit_singleline(&mut self.config.terminal_cmd);
                        ui.end_row();
                        ui.label("Editor extensions (csv):");
                        ui.text_edit_singleline(&mut self.editor_exts_buf);
                        ui.end_row();
                        ui.label("Molecule extensions (csv):");
                        ui.text_edit_singleline(&mut self.mol_exts_buf);
                        ui.end_row();
                        ui.label("Smart Clean patterns (csv):");
                        ui.text_edit_singleline(&mut self.clean_pats_buf);
                        ui.end_row();
                    });

                ui.add_space(10.0);
                ui.label(RichText::new("Keyboard Shortcuts").strong());
                ui.label(
                    RichText::new(
                        "Navigation: ↑/↓ select • →/Enter open • ←/Backspace parent • F3 Dual Pane • Tab switch pane • Ctrl+←/→ resize Preview",
                    )
                    .weak()
                    .small(),
                );
                egui::Grid::new("hk_grid")
                    .num_columns(3)
                    .min_col_width(200.0)
                    .spacing([14.0, 6.0])
                    .show(ui, |ui| {
                        let captured = if self.recording_hotkey.is_some() {
                            capture_keystroke(ctx)
                        } else {
                            None
                        };
                        if let Some(ref stroke) = captured {
                            if stroke == "Escape" {
                                self.recording_hotkey = None;
                                self.recorded_chord.clear();
                            } else if stroke != "Enter" && self.recorded_chord.len() < 3 {
                                self.recorded_chord.push(stroke.clone());
                            }
                        }
                        let commit_enter = self.recording_hotkey.is_some()
                            && captured.as_deref() == Some("Enter")
                            && !self.recorded_chord.is_empty();

                        let mut finish_recording = false;

                        let hk = &mut self.config.hotkeys;
                        for (id, label, val) in [
                            ("dual_pane", "Toggle Dual Pane", &mut hk.dual_pane),
                            ("switch_pane", "Switch Pane Focus", &mut hk.switch_pane),
                            ("mark_toggle", "Mark / Select Item", &mut hk.mark_toggle),
                            ("select_all", "Select All in Pane", &mut hk.select_all),
                            ("copy_to_other", "Copy to Other Pane", &mut hk.copy_to_other),
                            ("move_to_other", "Move to Other Pane", &mut hk.move_to_other),
                            ("sync_to_other", "Rsync to Other Pane", &mut hk.sync_to_other),
                            ("run_calc", "Run Calculation / Script", &mut hk.run_calc),
                            ("toggle_tail", "Toggle Tail -f Preview", &mut hk.toggle_tail),
                            ("yank_path", "Copy Full Path", &mut hk.yank_path),
                            ("toggle_exec", "Toggle Executable (+x)", &mut hk.toggle_exec),
                            ("permissions", "Permissions (chmod)", &mut hk.permissions),
                            ("focus_filter", "Focus Filter / Search", &mut hk.focus_filter),
                            ("edit_path", "Edit Path Bar", &mut hk.edit_path),
                            ("toggle_preview", "Toggle Preview", &mut hk.toggle_preview),
                            ("toggle_console", "Toggle Console", &mut hk.toggle_console),
                            ("open_editor", "Open in Editor", &mut hk.open_editor),
                            ("open_glint", "Open in AgyDesk", &mut hk.open_glint),
                            ("trash_delete", "Trash Delete", &mut hk.trash_delete),
                            ("undo_delete", "Restore Last Deleted", &mut hk.undo_delete),
                            ("new_folder", "New Folder", &mut hk.new_folder),
                            ("rename", "Rename", &mut hk.rename),
                            ("toggle_hidden", "Toggle Hidden", &mut hk.toggle_hidden),
                            ("parent_dir", "Parent Directory", &mut hk.parent_dir),
                            ("refresh", "Refresh", &mut hk.refresh),
                            ("quit", "Close Program", &mut hk.quit),
                            ("go_top", "Jump to Top", &mut hk.go_top),
                            ("go_bottom", "Jump to Bottom", &mut hk.go_bottom),
                            ("half_page_up", "Half Page Up", &mut hk.half_page_up),
                            ("half_page_down", "Half Page Down", &mut hk.half_page_down),
                            ("invert_selection", "Invert Selection", &mut hk.invert_selection),
                            ("unmark_all", "Unmark All", &mut hk.unmark_all),
                            ("yank_files", "Copy Files to Buffer", &mut hk.yank_files),
                            ("cut_files", "Cut Files to Buffer", &mut hk.cut_files),
                            ("paste_files", "Paste Files from Buffer", &mut hk.paste_files),
                            ("quick_jump", "Quick-Jump (Recent & zoxide)", &mut hk.quick_jump),
                            ("dir_sizes", "Compute Subfolder Sizes", &mut hk.dir_sizes),
                            ("visual_select", "Visual Selection Mode", &mut hk.visual_select),
                            ("compare_panes", "Compare Left & Right Panes", &mut hk.compare_panes),
                            ("jump_search", "Jump Search (/)", &mut hk.jump_search),
                            ("next_match", "Next Jump Match", &mut hk.next_match),
                            ("prev_match", "Prev Jump Match", &mut hk.prev_match),
                            ("shell_cmd", "Open Console with $f/$fx", &mut hk.shell_cmd),
                        ] {
                            let is_rec = self.recording_hotkey.as_deref() == Some(id);
                            ui.label(label);
                            ui.add_sized([340.0, 22.0], egui::TextEdit::singleline(val))
                                .on_hover_text("Comma-separated bindings & Emacs chords, e.g.: F3, Ctrl+X 3");
                            ui.horizontal(|ui| {
                                if is_rec {
                                    let preview = if self.recorded_chord.is_empty() {
                                        "Press keys...".to_string()
                                    } else {
                                        self.recorded_chord.join(" ")
                                    };
                                    ui.label(
                                        RichText::new(&preview)
                                            .color(Color32::from_rgb(61, 174, 233))
                                            .strong(),
                                    );
                                    if (!self.recorded_chord.is_empty()
                                        && ui.small_button("✓ Add").clicked())
                                        || commit_enter
                                    {
                                        let combo = self.recorded_chord.join(" ");
                                        if val.trim().is_empty() {
                                            *val = combo;
                                        } else {
                                            *val = format!("{}, {}", val.trim(), combo);
                                        }
                                        finish_recording = true;
                                    }
                                    if ui.small_button("✕").clicked() {
                                        self.recording_hotkey = None;
                                        self.recorded_chord.clear();
                                    }
                                } else if ui.button("⌨ +Add").clicked() {
                                    self.recording_hotkey = Some(id.into());
                                    self.recorded_chord.clear();
                                }
                            });
                            ui.end_row();
                        }
                        if finish_recording {
                            self.recording_hotkey = None;
                            self.recorded_chord.clear();
                            self.config.save();
                            self.status_msg = "Shortcut combination added & saved".into();
                        }
                    });

                ui.add_space(12.0);
                ui.horizontal(|ui| {
                    if ui.button("💾 Save Settings").clicked() {
                        self.config.editor_extensions = split_csv(&self.editor_exts_buf);
                        self.config.mol_extensions = split_csv(&self.mol_exts_buf);
                        self.config.smart_clean_patterns = split_csv(&self.clean_pats_buf);
                        self.config.save();
                        self.status_msg = "Settings saved".into();
                    }
                    if ui.button("↺ Reset to Defaults").clicked() {
                        self.config = AppConfig::default();
                        self.editor_exts_buf = self.config.editor_extensions.join(", ");
                        self.mol_exts_buf = self.config.mol_extensions.join(", ");
                        self.clean_pats_buf = self.config.smart_clean_patterns.join(", ");
                        self.config.save();
                        self.status_msg = "Settings reset to defaults".into();
                    }
                    if ui.button("← Back to Explorer").clicked() {
                        self.view = ActiveView::Explorer;
                    }
                });
            });
        });
    }

    fn render_modals(&mut self, ctx: &egui::Context) {
        if let Some((paths, warn, permanent)) = self.delete_confirm.clone() {
            egui::Window::new(if permanent {
                "⚠ Permanent Delete"
            } else {
                "🗑 Move to Trash"
            })
            .collapsible(false)
            .resizable(false)
            .show(ctx, |ui| {
                ui.label(format!(
                    "Items: {}  |  Estimated size: {}",
                    warn.item_count,
                    format_size(warn.total_bytes)
                ));
                if !warn.sensitive_items.is_empty() {
                    ui.colored_label(
                        Color32::from_rgb(255, 90, 90),
                        "🚨 WARNING: Sensitive file(s) or system/config folder(s) selected!",
                    );
                    for s in &warn.sensitive_items {
                        ui.colored_label(Color32::YELLOW, format!("  • {}", s));
                    }
                }
                if warn.has_git_repo {
                    ui.colored_label(
                        Color32::YELLOW,
                        "⚠ Selection contains a Git repository (.git)!",
                    );
                }
                if warn.has_non_empty_dir {
                    ui.colored_label(
                        Color32::LIGHT_RED,
                        "⚠ Selection contains non-empty folders.",
                    );
                }
                let cancel_key = ui.input(|i| {
                    i.key_pressed(egui::Key::Escape) || i.key_pressed(egui::Key::A)
                });
                let confirm_key = ui.input(|i| {
                    i.key_pressed(egui::Key::Enter)
                        || if permanent {
                            i.key_pressed(egui::Key::E)
                        } else {
                            i.key_pressed(egui::Key::O)
                        }
                });
                ui.horizontal(|ui| {
                    if ui.button("cAncel").clicked() || cancel_key {
                        self.delete_confirm = None;
                    }
                    let btn_label = if permanent {
                        "dElete forever"
                    } else {
                        "mOve to trash"
                    };
                    if ui.button(btn_label).clicked() || confirm_key {
                        match delete_paths(&paths, permanent) {
                            Ok(n) => {
                                if !permanent {
                                    self.last_trashed = paths.clone();
                                    self.status_msg = format!(
                                        "Moved {} item(s) to Trash (press Z to restore)",
                                        n
                                    );
                                } else {
                                    self.status_msg = format!("Permanently deleted {} item(s)", n);
                                }
                                self.reload_all_panes();
                                self.select_cursor_after_delete(Some(ctx));
                            }
                            Err(e) => self.status_msg = e,
                        }
                        self.delete_confirm = None;
                    }
                });
            });
        }

        if self.show_smart_clean {
            egui::Window::new("🧹 Smart Clean — Intelligent File Removal")
                .default_width(520.0)
                .show(ctx, |ui| {
                    if self.cleaning_scan {
                        ui.label("Scanning current directory for clutter and empty folders...");
                    } else if self.clean_candidates.is_empty() {
                        ui.label("No clutter or empty folders found here.");
                    } else {
                        let total_sel: u64 = self
                            .clean_candidates
                            .iter()
                            .filter(|c| c.selected)
                            .map(|c| c.size)
                            .sum();
                        ui.label(format!(
                            "Found {} candidates  |  Selected to reclaim: {}",
                            self.clean_candidates.len(),
                            format_size(total_sel)
                        ));
                        egui::ScrollArea::vertical().max_height(260.0).show(ui, |ui| {
                            for cand in &mut self.clean_candidates {
                                ui.horizontal(|ui| {
                                    ui.checkbox(&mut cand.selected, "");
                                    ui.label(format!(
                                        "{} {}  [{} • {}]",
                                        if cand.is_dir { "📁" } else { "📄" },
                                        cand.rel_path,
                                        cand.reason,
                                        format_size(cand.size)
                                    ));
                                });
                            }
                        });
                    }
                    ui.separator();
                    ui.horizontal(|ui| {
                        if ui.button("Close").clicked() {
                            self.show_smart_clean = false;
                        }
                        if ui.button("Find Duplicates in AgyDesk").clicked() {
                            let dir = self.active().current_dir.clone();
                            match launch_in_dir(&self.config.glint_cmd, &dir) {
                                Ok(m) | Err(m) => self.status_msg = m,
                            }
                        }
                        let selected_paths: Vec<PathBuf> = self
                            .clean_candidates
                            .iter()
                            .filter(|c| c.selected)
                            .map(|c| c.path.clone())
                            .collect();
                        if ui
                            .add_enabled(
                                !selected_paths.is_empty(),
                                egui::Button::new("Move Selected to Trash"),
                            )
                            .clicked()
                        {
                            match delete_paths(&selected_paths, false) {
                                Ok(n) => {
                                    self.status_msg = format!("Smart Clean trashed {} item(s)", n);
                                    self.reload_all_panes();
                                }
                                Err(e) => self.status_msg = e,
                            }
                            self.show_smart_clean = false;
                        }
                    });
                });
        }

        if let Some(mut name) = self.new_folder_modal.clone() {
            let mut keep = true;
            egui::Window::new("New Folder")
                .collapsible(false)
                .resizable(false)
                .show(ctx, |ui| {
                    let resp = ui.text_edit_singleline(&mut name);
                    if !resp.has_focus() {
                        resp.request_focus();
                    }
                    let enter = ui.input(|i| i.key_pressed(egui::Key::Enter));
                    let esc = ui.input(|i| i.key_pressed(egui::Key::Escape));
                    if esc {
                        keep = false;
                    }
                    ui.horizontal(|ui| {
                        if ui.button("Cancel").clicked() {
                            keep = false;
                        }
                        if ui.button("Create").clicked() || enter {
                            let dir = self.active().current_dir.clone();
                            match create_folder(&dir, &name) {
                                Ok(_) => {
                                    self.status_msg = format!("Created folder '{}'", name);
                                    self.reload_all_panes();
                                }
                                Err(e) => self.status_msg = e,
                            }
                            keep = false;
                        }
                    });
                });
            self.new_folder_modal = if keep { Some(name) } else { None };
        }

        if let Some(mut name) = self.new_file_modal.clone() {
            let mut keep = true;
            egui::Window::new("📄 New Empty File")
                .collapsible(false)
                .resizable(false)
                .show(ctx, |ui| {
                    let resp = ui.text_edit_singleline(&mut name);
                    if resp.lost_focus() && ui.input(|i| i.key_pressed(egui::Key::Enter)) {
                        let parent = self.active().current_dir.clone();
                        match create_empty_file(&parent, &name) {
                            Ok(p) => {
                                self.status_msg = format!("Created {}", p.display());
                                self.reload_all_panes();
                            }
                            Err(e) => self.status_msg = e,
                        }
                        keep = false;
                    }
                    ui.horizontal(|ui| {
                        if ui.button("Cancel").clicked() {
                            keep = false;
                        }
                        if ui.button("Create").clicked() {
                            let parent = self.active().current_dir.clone();
                            match create_empty_file(&parent, &name) {
                                Ok(p) => {
                                    self.status_msg = format!("Created {}", p.display());
                                    self.reload_all_panes();
                                }
                                Err(e) => self.status_msg = e,
                            }
                            keep = false;
                        }
                    });
                });
            self.new_file_modal = if keep { Some(name) } else { None };
        }

        if let Some((path, total_sz, item_count, mode, link_target)) = self.properties_modal.clone()
        {
            let mut keep = true;
            egui::Window::new("ℹ Properties")
                .collapsible(false)
                .resizable(false)
                .show(ctx, |ui| {
                    egui::Grid::new("props_grid")
                        .num_columns(2)
                        .spacing([12.0, 6.0])
                        .show(ui, |ui| {
                            ui.label(RichText::new("Path:").strong());
                            ui.label(path.display().to_string());
                            ui.end_row();
                            ui.label(RichText::new("Type:").strong());
                            ui.label(if path.is_dir() { "Directory" } else { "File" });
                            ui.end_row();
                            ui.label(RichText::new("Size:").strong());
                            ui.label(format!(
                                "{} ({} bytes, {} item(s))",
                                format_size(total_sz),
                                total_sz,
                                item_count
                            ));
                            ui.end_row();
                            ui.label(RichText::new("Permissions:").strong());
                            ui.label(format!("{} ({:03o})", format_perms(mode), mode));
                            ui.end_row();
                            if let Some(target) = link_target {
                                ui.label(RichText::new("Symlink Target:").strong());
                                ui.label(target.display().to_string());
                                ui.end_row();
                            }
                        });
                    ui.add_space(6.0);
                    ui.horizontal(|ui| {
                        if ui.button("Copy Path").clicked() {
                            ctx.copy_text(path.display().to_string());
                        }
                        if ui.button("Close").clicked() {
                            keep = false;
                        }
                    });
                });
            if !keep {
                self.properties_modal = None;
            }
        }

        if let Some((path, mut new_name)) = self.rename_modal.clone() {
            let mut keep = true;
            egui::Window::new("Rename")
                .collapsible(false)
                .resizable(false)
                .show(ctx, |ui| {
                    let resp = ui.text_edit_singleline(&mut new_name);
                    if !resp.has_focus() {
                        resp.request_focus();
                    }
                    let enter = ui.input(|i| i.key_pressed(egui::Key::Enter));
                    let esc = ui.input(|i| i.key_pressed(egui::Key::Escape));
                    if esc {
                        keep = false;
                    }
                    ui.horizontal(|ui| {
                        if ui.button("Cancel").clicked() {
                            keep = false;
                        }
                        if ui.button("Rename").clicked() || enter {
                            match rename_item(&path, &new_name) {
                                Ok(_) => {
                                    self.status_msg = format!("Renamed to '{}'", new_name);
                                    self.reload_all_panes();
                                }
                                Err(e) => self.status_msg = e,
                            }
                            keep = false;
                        }
                    });
                });
            self.rename_modal = if keep { Some((path, new_name)) } else { None };
        }

        if let Some(mut prof) = self.add_remote_modal.clone() {
            let mut keep = true;
            egui::Window::new("🌐 Add Remote Connection (SSH / FTP)")
                .collapsible(false)
                .resizable(false)
                .show(ctx, |ui| {
                    egui::Grid::new("add_remote_grid")
                        .num_columns(2)
                        .spacing([10.0, 6.0])
                        .show(ui, |ui| {
                            ui.label("Name:");
                            ui.text_edit_singleline(&mut prof.name);
                            ui.end_row();
                            ui.label("Protocol:");
                            ui.horizontal(|ui| {
                                ui.radio_value(&mut prof.protocol, RemoteProtocol::Sshfs, "SSH / SFTP (sshfs)");
                                ui.radio_value(&mut prof.protocol, RemoteProtocol::Ftp, "FTP (curlftpfs)");
                            });
                            ui.end_row();
                            ui.label("Host (user@host):");
                            ui.text_edit_singleline(&mut prof.host);
                            ui.end_row();
                            ui.label("Remote Path:");
                            ui.text_edit_singleline(&mut prof.remote_path);
                            ui.end_row();
                            ui.label("Port (optional):");
                            ui.text_edit_singleline(&mut prof.port);
                            ui.end_row();
                            ui.label("VPN / Pre-connect:");
                            ui.text_edit_singleline(&mut prof.vpn_name)
                                .on_hover_text("NetworkManager VPN name, 'tailscale', or custom command");
                            ui.end_row();
                            ui.label("Password (optional):");
                            ui.add(
                                egui::TextEdit::singleline(&mut prof.password)
                                    .password(true)
                                    .hint_text("Leave blank to prompt or use SSH key"),
                            );
                            ui.end_row();
                        });
                    ui.checkbox(
                        &mut self.config.rsync_exclude_scratch,
                        "Exclude scratch (*.chk, *.rwf, *.tmp) during rsync",
                    );
                    ui.horizontal(|ui| {
                        if ui.button("Cancel").clicked() {
                            keep = false;
                        }
                        if ui.button("Save Connection").clicked() {
                            prof.name = prof.name.trim().to_string();
                            prof.host = prof.host.trim().to_string();
                            prof.remote_path = prof.remote_path.trim().to_string();
                            prof.port = prof.port.trim().to_string();
                            prof.vpn_name = prof.vpn_name.trim().to_string();
                            if prof.host.is_empty() {
                                self.status_msg =
                                    "Cannot save remote: Host (user@host) is required".into();
                            } else {
                                if prof.name.is_empty() {
                                    prof.name = prof.host.clone();
                                }
                                self.config.remote_profiles.push(prof.clone());
                                self.config.save();
                                self.status_msg = format!("Saved remote '{}'", prof.name);
                                keep = false;
                            }
                        }
                    });
                });
            self.add_remote_modal = if keep { Some(prof) } else { None };
        }

        if let Some((mut prof, mut pw, mut save_pw)) = self.ssh_auth_modal.clone() {
            let mut keep = true;
            let mut do_connect = false;
            egui::Window::new(format!("🔑 SSH Connect — {}", prof.name))
                .collapsible(false)
                .resizable(false)
                .show(ctx, |ui| {
                    ui.label(format!("Host: {}", prof.host));
                    ui.add_space(4.0);
                    let resp = ui.add(
                        egui::TextEdit::singleline(&mut pw)
                            .password(true)
                            .hint_text("Password (leave blank for SSH key)"),
                    );
                    if resp.lost_focus() && ui.input(|i| i.key_pressed(egui::Key::Enter)) {
                        do_connect = true;
                    }
                    ui.checkbox(&mut save_pw, "Store password for this connection");
                    ui.add_space(6.0);
                    ui.horizontal(|ui| {
                        if ui.button("Cancel").clicked() {
                            keep = false;
                        }
                        if ui.button("Connect").clicked() {
                            do_connect = true;
                        }
                    });
                });
            if do_connect {
                if save_pw && !pw.is_empty() {
                    prof.password = pw.clone();
                    if let Some(existing) = self
                        .config
                        .remote_profiles
                        .iter_mut()
                        .find(|r| r.name == prof.name && r.host == prof.host)
                    {
                        existing.password = pw.clone();
                    } else {
                        self.config.remote_profiles.push(prof.clone());
                    }
                    self.config.save();
                }
                self.status_msg = format!("Mounting {}...", prof.name);
                let (tx, rx) = mpsc::channel();
                self.mount_rx = Some(rx);
                let p_clone = prof.clone();
                let pw_opt = if pw.is_empty() { None } else { Some(pw.clone()) };
                let ctx_clone = ctx.clone();
                thread::spawn(move || {
                    let _ = tx.send(mount_remote(&p_clone, pw_opt.as_deref()));
                    ctx_clone.request_repaint();
                });
                keep = false;
            }
            self.ssh_auth_modal = if keep {
                Some((prof, pw, save_pw))
            } else {
                None
            };
        }

        if let Some(mut cv) = self.add_vpn_modal.clone() {
            let mut keep = true;
            egui::Window::new("🔒 Add Custom VPN")
                .collapsible(false)
                .resizable(false)
                .show(ctx, |ui| {
                    egui::Grid::new("add_vpn_grid")
                        .num_columns(2)
                        .spacing([10.0, 6.0])
                        .show(ui, |ui| {
                            ui.label("Name:");
                            ui.text_edit_singleline(&mut cv.name);
                            ui.end_row();
                            ui.label("Server (openconnect):");
                            ui.text_edit_singleline(&mut cv.server)
                                .on_hover_text("e.g. vpnpa.unal.edu.co");
                            ui.end_row();
                            ui.label("Protocol:");
                            ui.text_edit_singleline(&mut cv.protocol)
                                .on_hover_text("gp, anyconnect, fortinet, pulse, nc, f5");
                            ui.end_row();
                            ui.label("Username (optional):");
                            ui.text_edit_singleline(&mut cv.username);
                            ui.end_row();
                            ui.label("Process Match:");
                            ui.text_edit_singleline(&mut cv.process_match)
                                .on_hover_text("Used by pgrep to detect if connected (e.g. openconnect)");
                            ui.end_row();
                            ui.label("Fallback Script (optional):");
                            ui.text_edit_singleline(&mut cv.connect_cmd);
                            ui.end_row();
                        });
                    ui.horizontal(|ui| {
                        if ui.button("Cancel").clicked() {
                            keep = false;
                        }
                        if ui.button("Save VPN").clicked() {
                            if !cv.name.trim().is_empty()
                                && (!cv.server.trim().is_empty() || !cv.connect_cmd.trim().is_empty())
                            {
                                self.config.custom_vpns.push(cv.clone());
                                self.config.save();
                                self.trigger_vpn_refresh(ctx);
                                self.status_msg = format!("Saved VPN '{}'", cv.name);
                            }
                            keep = false;
                        }
                    });
                });
            self.add_vpn_modal = if keep { Some(cv) } else { None };
        }

        if let Some((entry, mut user, mut vpn_pass, mut sudo_pass, mut need_focus)) =
            self.vpn_connect_modal.clone()
        {
            let mut keep = true;
            egui::Window::new(format!("🔒 Connect — {}", entry.name))
                .collapsible(false)
                .resizable(false)
                .show(ctx, |ui| {
                    if !entry.server.is_empty() {
                        ui.label(
                            RichText::new(format!("Server: {} ({})", entry.server, entry.protocol))
                                .small()
                                .weak(),
                        );
                    }
                    egui::Grid::new("vpn_cred_grid")
                        .num_columns(2)
                        .spacing([10.0, 6.0])
                        .show(ui, |ui| {
                            ui.label("Username:");
                            let u_resp = ui.text_edit_singleline(&mut user);
                            if need_focus && user.trim().is_empty() {
                                u_resp.request_focus();
                                need_focus = false;
                            }
                            ui.end_row();
                            ui.label("VPN Password:");
                            let p_resp = ui.add(
                                egui::TextEdit::singleline(&mut vpn_pass).password(true),
                            );
                            if need_focus {
                                p_resp.request_focus();
                                need_focus = false;
                            }
                            ui.end_row();
                            ui.label("Sudo Password (opt):");
                            ui.add(
                                egui::TextEdit::singleline(&mut sudo_pass)
                                    .password(true)
                                    .hint_text("Leave blank for KDE prompt"),
                            );
                            ui.end_row();
                        });
                    let enter = ui.input(|i| i.key_pressed(egui::Key::Enter));
                    let esc = ui.input(|i| i.key_pressed(egui::Key::Escape));
                    ui.horizontal(|ui| {
                        if ui.button("Cancel").clicked() || esc {
                            keep = false;
                        }
                        if ui
                            .button("Run in Console")
                            .on_hover_text("Run interactively in built-in console (recommended for GlobalProtect / 2FA)")
                            .clicked()
                        {
                            let cmd = if !entry.server.trim().is_empty() {
                                let proto = if entry.protocol.trim().is_empty() {
                                    "gp"
                                } else {
                                    entry.protocol.trim()
                                };
                                format!(
                                    "sudo openconnect --protocol={} {}\n",
                                    proto,
                                    entry.server.trim()
                                )
                            } else {
                                format!("{}\n", entry.connect_cmd.trim())
                            };
                            self.config.show_console = true;
                            self.focus_area = FocusArea::Console;
                            self.console.focused = true;
                            self.focus_console_input = true;
                            self.console.send_raw(cmd.as_bytes());
                            self.status_msg = format!("Running {} in console...", entry.name);
                            keep = false;
                        }
                        if ui.button("Connect").clicked() || enter {
                            // Save username convenience (never save passwords)
                            if let Some(cv) = self
                                .config
                                .custom_vpns
                                .iter_mut()
                                .find(|c| c.name == entry.name)
                            {
                                if cv.username != user {
                                    cv.username = user.clone();
                                    self.config.save();
                                }
                            }
                            self.status_msg = format!("Connecting to {}...", entry.name);
                            let (tx, rx) = mpsc::channel();
                            self.vpn_rx = Some(rx);
                            let e_clone = entry.clone();
                            let u_clone = user.clone();
                            let vp_clone = vpn_pass.clone();
                            let sp_clone = sudo_pass.clone();
                            let ctx_clone = ctx.clone();
                            thread::spawn(move || {
                                let _ = tx.send(connect_custom_vpn(
                                    &e_clone,
                                    &u_clone,
                                    &vp_clone,
                                    &sp_clone,
                                ));
                                ctx_clone.request_repaint();
                            });
                            keep = false;
                        }
                    });
                });
            self.vpn_connect_modal = if keep {
                Some((entry, user, vpn_pass, sudo_pass, need_focus))
            } else {
                None
            };
        }

        if let Some((path, mut mode, mut octal_buf, mut recursive)) = self.perms_modal.clone() {
            let mut keep = true;
            let name = path
                .file_name()
                .map(|n| n.to_string_lossy().to_string())
                .unwrap_or_else(|| path.display().to_string());
            egui::Window::new(format!("🔐 Permissions — {}", name))
                .collapsible(false)
                .resizable(false)
                .show(ctx, |ui| {
                    ui.label(
                        RichText::new(format!("Current: {} ({:03o})", format_perms(mode), mode))
                            .monospace()
                            .strong(),
                    );
                    ui.horizontal(|ui| {
                        for (lbl, preset) in [
                            ("755 Exec", 0o755),
                            ("644 File", 0o644),
                            ("600 Private", 0o600),
                            ("775 Group", 0o775),
                        ] {
                            if ui.small_button(lbl).clicked() {
                                mode = preset;
                                octal_buf = format!("{:03o}", mode);
                            }
                        }
                    });
                    ui.separator();
                    egui::Grid::new("chmod_grid").num_columns(4).spacing([12.0, 4.0]).show(ui, |ui| {
                        ui.label("");
                        ui.label(RichText::new("Read").small().strong());
                        ui.label(RichText::new("Write").small().strong());
                        ui.label(RichText::new("Exec").small().strong());
                        ui.end_row();
                        for (who, r_bit, w_bit, x_bit) in [
                            ("Owner", 0o400, 0o200, 0o100),
                            ("Group", 0o040, 0o020, 0o010),
                            ("Other", 0o004, 0o002, 0o001),
                        ] {
                            ui.label(who);
                            for bit in [r_bit, w_bit, x_bit] {
                                let mut on = (mode & bit) != 0;
                                if ui.checkbox(&mut on, "").changed() {
                                    if on {
                                        mode |= bit;
                                    } else {
                                        mode &= !bit;
                                    }
                                    octal_buf = format!("{:03o}", mode);
                                }
                            }
                            ui.end_row();
                        }
                    });
                    ui.horizontal(|ui| {
                        ui.label("Octal:");
                        if ui.add(egui::TextEdit::singleline(&mut octal_buf).desired_width(60.0)).changed() {
                            if let Ok(parsed) = u32::from_str_radix(octal_buf.trim(), 8) {
                                mode = parsed & 0o777;
                            }
                        }
                        if path.is_dir() {
                            ui.checkbox(&mut recursive, "Apply recursively");
                        }
                    });
                    ui.separator();
                    let typing_octal = ctx.wants_keyboard_input();
                    let cancel_key = ui.input(|i| {
                        i.key_pressed(egui::Key::Escape)
                            || (!typing_octal && i.key_pressed(egui::Key::A))
                    });
                    let apply_key = ui.input(|i| {
                        i.key_pressed(egui::Key::Enter)
                            || (!typing_octal && i.key_pressed(egui::Key::P))
                    });
                    ui.horizontal(|ui| {
                        if ui.button("cAncel").clicked() || cancel_key {
                            keep = false;
                        }
                        if ui.button("aPply chmod").clicked() || apply_key {
                            match set_permissions(&path, mode, recursive) {
                                Ok(m) | Err(m) => {
                                    self.status_msg = m;
                                    self.reload_all_panes();
                                }
                            }
                            keep = false;
                        }
                    });
                });
            self.perms_modal = if keep {
                Some((path, mode, octal_buf, recursive))
            } else {
                None
            };
        }

        if self.show_tasks_drawer {
            let mut open = true;
            egui::Window::new("⏳ Background Tasks")
                .open(&mut open)
                .default_width(420.0)
                .show(ctx, |ui| {
                    ui.horizontal(|ui| {
                        if ui.small_button("Clear Finished").clicked() {
                            self.task_manager.clear_finished();
                        }
                    });
                    ui.separator();
                    let snaps = self.task_manager.snapshots().to_vec();
                    if snaps.is_empty() {
                        ui.label(RichText::new("No tasks yet").weak());
                    } else {
                        egui::ScrollArea::vertical().max_height(260.0).show(ui, |ui| {
                            for t in snaps.iter().rev() {
                                ui.horizontal(|ui| {
                                    ui.label(RichText::new(&t.label).small().strong());
                                    match &t.status {
                                        TaskStatus::Running => {
                                            let frac = (t.done as f32) / (t.total.max(1) as f32);
                                            ui.add(egui::ProgressBar::new(frac).desired_width(100.0));
                                            if ui.small_button("Cancel").clicked() {
                                                self.task_manager.cancel(t.id);
                                            }
                                        }
                                        TaskStatus::Completed(m) => {
                                            ui.label(RichText::new(format!("✓ {}", m)).small().color(Color32::from_rgb(46, 204, 113)));
                                        }
                                        TaskStatus::Failed(m) => {
                                            ui.label(RichText::new(format!("✕ {}", m)).small().color(Color32::from_rgb(236, 112, 99)));
                                        }
                                        TaskStatus::Cancelled => {
                                            ui.label(RichText::new("Cancelled").small().weak());
                                        }
                                    }
                                });
                            }
                        });
                    }
                });
            if !open {
                self.show_tasks_drawer = false;
            }
        }

        if let Some(mut st) = self.bulk_rename_modal.take() {
            let mut keep = true;
            let mut recompute = false;
            egui::Window::new(format!("✏ Batch Rename ({} items)", st.paths.len()))
                .collapsible(false)
                .default_width(560.0)
                .show(ctx, |ui| {
                    ui.horizontal(|ui| {
                        if ui.selectable_label(st.tab == 0, "Find / Replace").clicked() {
                            st.tab = 0;
                            recompute = true;
                        }
                        if ui.selectable_label(st.tab == 1, "Template (###)").clicked() {
                            st.tab = 1;
                            recompute = true;
                        }
                        if ui.selectable_label(st.tab == 2, "Edit in Editor").clicked() {
                            st.tab = 2;
                        }
                    });
                    ui.separator();

                    if st.tab == 0 {
                        ui.horizontal(|ui| {
                            ui.label("Find:");
                            let r1 = ui.text_edit_singleline(&mut st.find);
                            if r1.has_focus() {
                                self.text_input_focused = true;
                            }
                            recompute |= r1.changed();
                            ui.label("Replace:");
                            let r2 = ui.text_edit_singleline(&mut st.replace);
                            if r2.has_focus() {
                                self.text_input_focused = true;
                            }
                            recompute |= r2.changed();
                        });
                        ui.horizontal(|ui| {
                            recompute |= ui.checkbox(&mut st.use_regex, "Regex").changed();
                            recompute |= ui.checkbox(&mut st.case_sensitive, "Case sensitive").changed();
                        });
                    } else if st.tab == 1 {
                        ui.horizontal(|ui| {
                            ui.label("Pattern:");
                            let r = ui.text_edit_singleline(&mut st.template);
                            if r.has_focus() {
                                self.text_input_focused = true;
                            }
                            recompute |= r.changed();
                            ui.label(RichText::new("Use ### for padded number, {name}, {ext}").small().weak());
                        });
                    } else {
                        ui.horizontal(|ui| {
                            if ui.button("Open List in Editor").clicked() {
                                match prepare_editor_rename_file(&st.paths) {
                                    Ok(f) => {
                                        let _ = open_in_command(&self.config.editor_cmd, &f);
                                        st.editor_file = Some(f);
                                    }
                                    Err(e) => st.plan_error = Some(e),
                                }
                            }
                            if let Some(ref f) = st.editor_file {
                                if ui.button("Reload Edited List").clicked() {
                                    match parse_editor_rename_file(&st.paths, f) {
                                        Ok(p) => {
                                            st.plan = p;
                                            st.plan_error = None;
                                        }
                                        Err(e) => st.plan_error = Some(e),
                                    }
                                }
                            }
                        });
                    }

                    if recompute {
                        let mode = if st.tab == 0 {
                            BulkRenameMode::FindReplace {
                                find: st.find.clone(),
                                replace: st.replace.clone(),
                                use_regex: st.use_regex,
                                case_sensitive: st.case_sensitive,
                            }
                        } else {
                            BulkRenameMode::Template {
                                pattern: st.template.clone(),
                                start: st.start,
                                step: st.step,
                            }
                        };
                        match build_rename_plan(&st.paths, &mode) {
                            Ok(p) => {
                                st.plan = p;
                                st.plan_error = None;
                            }
                            Err(e) => st.plan_error = Some(e),
                        }
                    }

                    if let Some(ref err) = st.plan_error {
                        ui.label(RichText::new(err).color(Color32::from_rgb(236, 112, 99)));
                    }

                    ui.separator();
                    egui::ScrollArea::vertical().max_height(220.0).show(ui, |ui| {
                        for item in &st.plan {
                            ui.horizontal(|ui| {
                                ui.label(RichText::new(&item.old_name).small().weak());
                                ui.label("→");
                                if let Some(ref err) = item.error {
                                    ui.label(RichText::new(format!("{} ({})", item.new_name, err)).small().color(Color32::from_rgb(236, 112, 99)));
                                } else {
                                    ui.label(RichText::new(&item.new_name).small().strong());
                                }
                            });
                        }
                    });

                    let has_errors = st.plan_error.is_some() || st.plan.iter().any(|i| i.error.is_some());
                    ui.horizontal(|ui| {
                        if ui.button("Cancel").clicked() || ui.input(|i| i.key_pressed(egui::Key::Escape)) {
                            keep = false;
                        }
                        if ui.add_enabled(!has_errors, egui::Button::new("Apply Rename")).clicked() {
                            match execute_rename_plan(&st.plan) {
                                Ok(n) => {
                                    self.status_msg = format!("Renamed {} item(s)", n);
                                    self.reload_all_panes();
                                    keep = false;
                                }
                                Err(e) => st.plan_error = Some(e),
                            }
                        }
                    });
                });
            if keep {
                self.bulk_rename_modal = Some(st);
            }
        }

        if let Some(mut qj) = self.quick_jump_modal.take() {
            let mut keep = true;
            let ranked = merge_and_rank(&qj.query, &self.config.recent_dirs, &qj.zoxide_paths);
            if qj.selected_idx >= ranked.len() {
                qj.selected_idx = ranked.len().saturating_sub(1);
            }
            egui::Window::new("⚡ Quick-Jump (Recent & zoxide)")
                .collapsible(false)
                .default_width(480.0)
                .show(ctx, |ui| {
                    let r = ui.text_edit_singleline(&mut qj.query);
                    if qj.need_focus {
                        r.request_focus();
                        qj.need_focus = false;
                    }
                    if r.has_focus() {
                        self.text_input_focused = true;
                    }
                    if ui.input(|i| i.key_pressed(egui::Key::ArrowDown)) && qj.selected_idx + 1 < ranked.len() {
                        qj.selected_idx += 1;
                    }
                    if ui.input(|i| i.key_pressed(egui::Key::ArrowUp)) && qj.selected_idx > 0 {
                        qj.selected_idx -= 1;
                    }
                    let enter = ui.input(|i| i.key_pressed(egui::Key::Enter));
                    let esc = ui.input(|i| i.key_pressed(egui::Key::Escape));

                    ui.separator();
                    egui::ScrollArea::vertical().max_height(260.0).show(ui, |ui| {
                        for (idx, p) in ranked.iter().enumerate() {
                            let sel = idx == qj.selected_idx;
                            if ui.selectable_label(sel, p.display().to_string()).clicked() {
                                let pane_idx = self.active_pane;
                                self.navigate_pane(pane_idx, p.clone());
                                keep = false;
                            }
                        }
                    });

                    if enter {
                        if let Some(p) = ranked.get(qj.selected_idx) {
                            let pane_idx = self.active_pane;
                            self.navigate_pane(pane_idx, p.clone());
                        }
                        keep = false;
                    } else if esc {
                        keep = false;
                    }
                });
            if keep {
                self.quick_jump_modal = Some(qj);
            }
        }

        if let Some((select_mode, mut pat, mut need_focus)) = self.glob_select_modal.take() {
            let mut keep = true;
            let title = if select_mode { "Select by Glob (+)" } else { "Deselect by Glob (-)" };
            egui::Window::new(title)
                .collapsible(false)
                .resizable(false)
                .show(ctx, |ui| {
                    let r = ui.text_edit_singleline(&mut pat);
                    if need_focus {
                        r.request_focus();
                        need_focus = false;
                    }
                    if r.has_focus() {
                        self.text_input_focused = true;
                    }
                    let matches = select_matching(&self.active().entries, &pat);
                    ui.label(RichText::new(format!("{} matching item(s)", matches.len())).small().weak());
                    let enter = ui.input(|i| i.key_pressed(egui::Key::Enter));
                    let esc = ui.input(|i| i.key_pressed(egui::Key::Escape));
                    ui.horizontal(|ui| {
                        if ui.button("Cancel").clicked() || esc {
                            keep = false;
                        }
                        if ui.button("Apply").clicked() || enter {
                            let pane = self.active_mut();
                            for p in matches {
                                if select_mode {
                                    pane.selected.insert(p);
                                } else {
                                    pane.selected.remove(&p);
                                }
                            }
                            keep = false;
                        }
                    });
                });
            if keep {
                self.glob_select_modal = Some((select_mode, pat, need_focus));
            }
        }

        if let Some((l2r, files, dest_dir)) = self.sync_confirm_modal.take() {
            let mut keep = true;
            let dir_lbl = if l2r { "Left → Right" } else { "Right → Left" };
            egui::Window::new(format!("⇄ Confirm Sync ({})", dir_lbl))
                .collapsible(false)
                .show(ctx, |ui| {
                    ui.label(format!(
                        "Copy {} missing/newer file(s) to {}? (No files will be deleted.)",
                        files.len(),
                        dest_dir.display()
                    ));
                    ui.horizontal(|ui| {
                        if ui.button("Cancel").clicked() || ui.input(|i| i.key_pressed(egui::Key::Escape)) {
                            keep = false;
                        }
                        if ui.button("Sync").clicked() {
                            self.task_manager.spawn_copy_or_move(
                                files.clone(),
                                dest_dir.clone(),
                                false,
                                true,
                            );
                            self.show_tasks_drawer = true;
                            keep = false;
                        }
                    });
                });
            if keep {
                self.sync_confirm_modal = Some((l2r, files, dest_dir));
            }
        }

        if self.show_about_modal {
            let mut open = true;
            egui::Window::new("About AgyFiles")
                .open(&mut open)
                .collapsible(false)
                .default_width(520.0)
                .show(ctx, |ui| {
                    ui.heading(format!("AgyFiles v{}", env!("CARGO_PKG_VERSION")));
                    ui.label(
                        RichText::new("Created in Antigravity by Prof. Andrés Reyes,")
                            .strong(),
                    );
                    ui.label("Department of Chemistry, Universidad Nacional de Colombia.");
                    ui.add_space(6.0);
                    ui.label(
                        "AgyFiles is a fast, lightweight, KDE Breeze-styled Linux file explorer built in Rust, \
                         designed to integrate seamlessly with agemacs, agymol, and agydesk.",
                    );
                    ui.add_space(6.0);
                    for (title, desc) in [
                        ("Dual-Pane & Dolphin-Style File Manager:", "Resizable columns, tabs, live filesystem watching, on-demand folder sizes, and dual-pane compare/sync."),
                        ("Real Interactive Console:", "Persistent VT100 bash -i PTY synced to active folder (F4), resizable (Ctrl+↑/↓), with $f/$fx injection."),
                        ("Remote & VPN Integration:", "SSH/SFTP, FTP, NetworkManager, Tailscale, and custom VPNs (including interactive GlobalProtect/console mode)."),
                        ("Smart Preview Studio:", "Syntax-highlighted code with line numbers, images, PDFs, archives, Git status badges, and molecular structure previews."),
                        ("Power-User Ops & Safeguards:", "Batch/Regex/Editor rename with two-phase staging, lf & Dolphin shortcuts, visual & glob selection, quick-jump (zoxide), background task queue, and Smart Clean."),
                    ] {
                        ui.horizontal_wrapped(|ui| {
                            ui.label(RichText::new("•").strong());
                            ui.label(RichText::new(title).strong());
                            ui.label(desc);
                        });
                    }
                    ui.add_space(8.0);
                    ui.horizontal(|ui| {
                        ui.label(RichText::new("Licensed under the MIT License").small().weak());
                        ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                            if ui.button("Close").clicked() || ui.input(|i| i.key_pressed(egui::Key::Escape)) {
                                self.show_about_modal = false;
                            }
                        });
                    });
                });
            if !open {
                self.show_about_modal = false;
            }
        }
    }
}

impl AgyFilesApp {
    fn render_explorer_frame(&mut self, ctx: &egui::Context) {
        self.apply_kde_theme(ctx);
        self.poll_background(ctx);
        self.handle_shortcuts(ctx);
        self.text_input_focused = false;

        self.render_top_toolbar(ctx);

        let cur_dir = self.active().current_dir.clone();
        if cur_dir != self.cached_free_space_dir {
            self.cached_free_space_dir = cur_dir.clone();
            self.cached_free_space = free_disk_space(&cur_dir).unwrap_or_default();
        }
        egui::TopBottomPanel::bottom("status_bar").show(ctx, |ui| {
            ui.horizontal(|ui| {
                ui.label(RichText::new(&self.status_msg).small());
                ui.with_layout(egui::Layout::right_to_left(egui::Align::Center), |ui| {
                    let running = self.task_manager.running_count();
                    let total_tasks = self.task_manager.snapshots().len();
                    if total_tasks > 0 {
                        let lbl = if running > 0 {
                            format!("⏳ {} running", running)
                        } else {
                            format!("✓ {} tasks", total_tasks)
                        };
                        if ui
                            .selectable_label(self.show_tasks_drawer, RichText::new(lbl).small())
                            .on_hover_text("Toggle background tasks queue")
                            .clicked()
                        {
                            self.show_tasks_drawer = !self.show_tasks_drawer;
                        }
                    }
                    let free_str = if self.cached_free_space.is_empty() {
                        String::new()
                    } else {
                        format!("  •  Free: {}", self.cached_free_space)
                    };
                    ui.label(
                        RichText::new(format!(
                            "Items: {}  •  Selected: {}{}",
                            self.active().entries.len(),
                            self.active().selected.len(),
                            free_str
                        ))
                        .small()
                        .weak(),
                    );
                });
            });
        });

        match self.view {
            ActiveView::Explorer => {
                self.render_console_pane(ctx);
                self.render_sidebar(ctx);
                self.render_preview_pane(ctx);
                self.render_explorer_center(ctx);
            }
            ActiveView::Settings => {
                self.render_settings_view(ctx);
            }
        }

        self.render_modals(ctx);

        if self.view == ActiveView::Explorer
            && !self.text_input_focused
            && !self.editing_path
            && !self.editing_inline
            && !self.any_modal_open()
        {
            let nav_id = egui::Id::new("agyfiles_nav_focus");
            ctx.memory_mut(|m| {
                m.request_focus(nav_id);
                m.set_focus_lock_filter(
                    nav_id,
                    egui::EventFilter {
                        tab: true,
                        horizontal_arrows: true,
                        vertical_arrows: true,
                        escape: true,
                    },
                );
            });
        }
    }
}

impl eframe::App for AgyFilesApp {
    fn on_exit(&mut self, _gl: Option<&eframe::glow::Context>) {
        let dir = self.active().current_dir.display().to_string();
        if let Some(ref path) = self.last_dir_file {
            let _ = fs::write(path, format!("{}\n", dir));
        }
        if self.print_last_dir {
            println!("{}", dir);
        }
    }

    fn update(&mut self, ctx: &egui::Context, _frame: &mut eframe::Frame) {
        self.drag_hover_target = None;

        // External drag-and-drop into active pane
        let dropped: Vec<PathBuf> = ctx.input(|i| {
            i.raw
                .dropped_files
                .iter()
                .filter_map(|f| f.path.clone())
                .collect()
        });
        if !dropped.is_empty() {
            let dest_dir = self.panes[self.active_pane].current_dir.clone();
            let move_files = ctx.input(|i| i.modifiers.shift);
            let mut ok_count = 0usize;
            let mut err_count = 0usize;
            for src in dropped {
                if let Some(name) = src.file_name() {
                    let dst = dest_dir.join(name);
                    if dst != src && !dst.exists() {
                        let res = if move_files {
                            fs::rename(&src, &dst)
                        } else if src.is_dir() {
                            crate::fs_ops::copy_dir_recursive(&src, &dst).map_err(|e| std::io::Error::new(std::io::ErrorKind::Other, e))
                        } else {
                            fs::copy(&src, &dst).map(|_| ())
                        };
                        match res {
                            Ok(_) => ok_count += 1,
                            Err(_) => err_count += 1,
                        }
                    } else {
                        err_count += 1;
                    }
                }
            }
            self.reload_all_panes();
            let verb = if move_files { "Moved" } else { "Copied" };
            self.status_msg = format!("{verb} {ok_count} dropped item(s) ({err_count} skipped/failed).");
        }

        self.render_explorer_frame(ctx);

        // Internal drag-and-drop
        if !self.dragging_paths.is_empty() {
            let copy_mode = ctx.input(|i| i.modifiers.ctrl || i.modifiers.command);
            if ctx.input(|i| i.pointer.any_released()) {
                if let Some(dest_dir) = self.drag_hover_target.take() {
                    let mut ok_count = 0usize;
                    let mut err_count = 0usize;
                    for src in self.dragging_paths.drain(..) {
                        if let Some(name) = src.file_name() {
                            let dst = dest_dir.join(name);
                            if dst != src && !dst.exists() {
                                let res = if copy_mode {
                                    if src.is_dir() {
                                        crate::fs_ops::copy_dir_recursive(&src, &dst).map_err(|e| std::io::Error::new(std::io::ErrorKind::Other, e))
                                    } else {
                                        fs::copy(&src, &dst).map(|_| ())
                                    }
                                } else {
                                    fs::rename(&src, &dst)
                                };
                                match res {
                                    Ok(_) => ok_count += 1,
                                    Err(_) => err_count += 1,
                                }
                            } else {
                                err_count += 1;
                            }
                        }
                    }
                    self.reload_all_panes();
                    let verb = if copy_mode { "Copied" } else { "Moved" };
                    self.status_msg = format!("{verb} {ok_count} item(s) to {} ({err_count} skipped).", dest_dir.display());
                } else {
                    self.dragging_paths.clear();
                }
            } else {
                ctx.set_cursor_icon(egui::CursorIcon::Grabbing);
                let count = self.dragging_paths.len();
                let verb = if copy_mode { "Copy" } else { "Move" };
                if let Some(pos) = ctx.input(|i| i.pointer.hover_pos()) {
                    egui::Area::new(egui::Id::new("drag_badge"))
                        .fixed_pos(pos + egui::vec2(14.0, 14.0))
                        .interactable(false)
                        .show(ctx, |ui| {
                            egui::Frame::popup(ui.style()).show(ui, |ui| {
                                ui.label(format!("{verb} {count} item(s)"));
                            });
                        });
                }
            }
        }
    }
}

fn table_cell(
    ui: &mut egui::Ui,
    width: f32,
    height: f32,
    layout: egui::Layout,
    add_contents: impl FnOnce(&mut egui::Ui),
) {
    let (rect, _) = ui.allocate_exact_size(Vec2::new(width, height), egui::Sense::empty());
    let mut child = ui.new_child(egui::UiBuilder::new().max_rect(rect).layout(layout));
    child.set_clip_rect(rect.intersect(ui.clip_rect()));
    add_contents(&mut child);
}

fn col_resize_handle(ui: &mut egui::Ui, _id: &str, width: &mut f32, min_w: f32, max_w: f32) {
    let (rect, resp) = ui.allocate_exact_size(Vec2::new(6.0, 16.0), egui::Sense::drag());
    if resp.hovered() || resp.dragged() {
        ui.ctx().set_cursor_icon(egui::CursorIcon::ResizeHorizontal);
    }
    if resp.dragged() {
        // Right-to-left layout: dragging left widens the column
        *width = (*width - resp.drag_delta().x).clamp(min_w, max_w);
    }
    let col = if resp.hovered() || resp.dragged() {
        Color32::from_rgb(61, 174, 233)
    } else {
        ui.visuals().widgets.noninteractive.bg_stroke.color
    };
    ui.painter().line_segment(
        [rect.center_top(), rect.center_bottom()],
        Stroke::new(1.0, col),
    );
}

/// Apply a clean, modern KDE Breeze-inspired dark or light egui theme.
pub fn apply_modern_theme(ctx: &egui::Context, dark: bool) {
    let mut style = (*ctx.style()).clone();
    style.spacing.item_spacing = Vec2::new(8.0, 5.0);
    style.spacing.button_padding = Vec2::new(10.0, 5.0);
    style.spacing.window_margin = egui::Margin::same(10);
    style.spacing.indent = 16.0;
    style.visuals.striped = true;

    let mut visuals = if dark {
        let mut v = egui::Visuals::dark();
        // Exact KDE Dolphin Breeze Dark palette
        v.panel_fill = Color32::from_rgb(35, 38, 41);       // #232629
        v.window_fill = Color32::from_rgb(35, 38, 41);      // #232629
        v.extreme_bg_color = Color32::from_rgb(27, 30, 32); // #1b1e20
        v.faint_bg_color = Color32::from_rgb(32, 36, 40);   // #202428
        v.selection.bg_fill = Color32::from_rgb(29, 77, 107);
        v.selection.stroke = Stroke::new(1.0, Color32::from_rgb(61, 174, 233));
        v.hyperlink_color = Color32::from_rgb(61, 174, 233);
        v.widgets.noninteractive.bg_stroke = Stroke::new(1.0, Color32::from_rgb(48, 54, 62));
        v.widgets.noninteractive.fg_stroke = Stroke::new(1.0, Color32::from_rgb(225, 230, 236));
        v.widgets.inactive.bg_fill = Color32::from_rgb(34, 38, 44);
        v.widgets.inactive.weak_bg_fill = Color32::TRANSPARENT;
        v.widgets.inactive.bg_stroke = Stroke::NONE;
        v.widgets.inactive.fg_stroke = Stroke::new(1.0, Color32::from_rgb(220, 225, 232));
        v.widgets.hovered.bg_fill = Color32::from_rgb(52, 60, 70);
        v.widgets.hovered.bg_stroke = Stroke::new(1.0, Color32::from_rgb(61, 174, 233));
        v.widgets.active.bg_fill = Color32::from_rgb(41, 128, 185);
        v
    } else {
        let mut v = egui::Visuals::light();
        // Crisp KDE Breeze Light (Dolphin-inspired)
        v.panel_fill = Color32::from_rgb(239, 241, 244);
        v.window_fill = Color32::from_rgb(255, 255, 255);
        v.extreme_bg_color = Color32::from_rgb(255, 255, 255);
        v.faint_bg_color = Color32::from_rgb(245, 247, 250);
        v.selection.bg_fill = Color32::from_rgb(61, 174, 233);
        v.selection.stroke = Stroke::new(1.0, Color32::from_rgb(41, 128, 185));
        v.hyperlink_color = Color32::from_rgb(41, 128, 185);
        v.widgets.noninteractive.bg_stroke = Stroke::new(1.0, Color32::from_rgb(214, 220, 226));
        v.widgets.inactive.bg_fill = Color32::from_rgb(248, 249, 251);
        v.widgets.inactive.weak_bg_fill = Color32::from_rgb(242, 244, 247);
        v.widgets.inactive.bg_stroke = Stroke::new(1.0, Color32::from_rgb(214, 220, 226));
        v.widgets.hovered.bg_fill = Color32::from_rgb(225, 240, 250);
        v.widgets.hovered.bg_stroke = Stroke::new(1.0, Color32::from_rgb(61, 174, 233));
        v.widgets.active.bg_fill = Color32::from_rgb(61, 174, 233);
        v
    };

    visuals.window_corner_radius = egui::CornerRadius::same(10);
    visuals.widgets.noninteractive.corner_radius = egui::CornerRadius::same(6);
    visuals.widgets.inactive.corner_radius = egui::CornerRadius::same(6);
    visuals.widgets.hovered.corner_radius = egui::CornerRadius::same(6);
    visuals.widgets.active.corner_radius = egui::CornerRadius::same(6);
    visuals.widgets.open.corner_radius = egui::CornerRadius::same(6);
    style.visuals = visuals;
    ctx.set_style(style);
}

fn file_visual_style(is_dir: bool, ext: &str, config: &AppConfig) -> (&'static str, Color32, String) {
    if is_dir {
        return ("📁", Color32::from_rgb(61, 174, 233), "DIR".into());
    }
    if config.mol_extensions.iter().any(|e| e == ext) {
        return ("🧬", Color32::from_rgb(46, 204, 113), ext.to_uppercase());
    }
    match ext {
        "inp" | "out" | "log" | "slurm" | "sbatch" | "pbs" | "com" | "gjf" | "chk" | "fchk" => {
            ("⚗", Color32::from_rgb(187, 134, 252), ext.to_uppercase())
        }
        "py" | "rs" | "sh" | "bash" | "c" | "cpp" | "h" | "js" | "ts" | "go" | "java" => {
            ("⚙", Color32::from_rgb(245, 176, 65), ext.to_uppercase())
        }
        "png" | "jpg" | "jpeg" | "gif" | "webp" | "svg" => {
            ("🖼", Color32::from_rgb(236, 112, 99), ext.to_uppercase())
        }
        "mp4" | "mkv" | "avi" | "mov" | "webm" => {
            ("🎬", Color32::from_rgb(175, 122, 197), ext.to_uppercase())
        }
        "mp3" | "wav" | "flac" | "ogg" | "m4a" => {
            ("🎵", Color32::from_rgb(72, 201, 176), ext.to_uppercase())
        }
        "pdf" => ("📕", Color32::from_rgb(231, 76, 60), "PDF".into()),
        "tex" | "bib" | "sty" | "cls" => {
            ("📐", Color32::from_rgb(88, 214, 141), ext.to_uppercase())
        }
        "csv" | "tsv" | "xlsx" | "ods" => {
            ("📊", Color32::from_rgb(39, 174, 96), ext.to_uppercase())
        }
        "md" | "txt" | "toml" | "yaml" | "yml" | "json" | "ini" | "conf" | "docx" => {
            ("📝", Color32::from_rgb(93, 173, 226), ext.to_uppercase())
        }
        "zip" | "tar" | "gz" | "xz" | "7z" | "bz2" => {
            ("📦", Color32::from_rgb(235, 152, 78), ext.to_uppercase())
        }
        "appimage" | "deb" | "rpm" | "exe" | "so" => {
            ("⚡", Color32::from_rgb(243, 156, 18), ext.to_uppercase())
        }
        "" => ("📄", Color32::from_rgb(166, 172, 175), "FILE".into()),
        _ => ("📄", Color32::from_rgb(166, 172, 175), ext.to_uppercase()),
    }
}

fn split_csv(s: &str) -> Vec<String> {
    s.split(',')
        .map(|x| x.trim().to_lowercase())
        .filter(|x| !x.is_empty())
        .collect()
}

#[cfg(test)]
mod focus_tests {
    use super::*;

    #[test]
    fn test_ctrl_tab_focus_cycling() {
        let mut app = AgyFilesApp::new(Some(std::env::temp_dir()));
        assert_eq!(app.focus_area, FocusArea::Pane(0));

        // Single pane, preview hidden -> cycles Pane(0) -> Sidebar -> Pane(0)
        app.dual_pane = false;
        app.config.show_preview = false;
        app.preview_content = PreviewContent::Empty;
        app.cycle_focus(true);
        assert_eq!(app.focus_area, FocusArea::Sidebar);
        app.cycle_focus(true);
        assert_eq!(app.focus_area, FocusArea::Pane(0));

        // Dual pane + editable preview -> Pane(0) -> Pane(1) -> Preview -> Sidebar -> Pane(0)
        app.dual_pane = true;
        app.config.show_preview = true;
        app.preview_content = PreviewContent::Text {
            path: std::env::temp_dir().join("test.txt"),
            content: "hello".into(),
            truncated: false,
            size: 5,
        };
        app.cycle_focus(true);
        assert_eq!(app.focus_area, FocusArea::Pane(1));
        assert_eq!(app.active_pane, 1);
        app.cycle_focus(true);
        assert_eq!(app.focus_area, FocusArea::Preview);
        assert!(app.editing_inline);
        app.cycle_focus(false);
        assert_eq!(app.focus_area, FocusArea::Pane(1));
        assert!(!app.editing_inline);
    }

    #[test]
    fn test_binding_matches_and_chords() {
        assert!(binding_matches("F3, Ctrl+X 3", "f3"));
        assert!(binding_matches("F3, Ctrl+X 3", "ctrl+x 3"));
        assert!(!binding_matches("F3, Ctrl+X 3", "Ctrl+X"));
        assert!(is_chord_prefix(&["F3, Ctrl+X 3", "Ctrl+E"], "ctrl+x"));
        assert!(!is_chord_prefix(&["F3, Ctrl+X 3", "Ctrl+E"], "ctrl+e"));
    }

    #[test]
    fn test_select_cursor_after_delete_advances_and_clamps() {
        let dir = std::env::temp_dir().join(format!(
            "agyfiles_del_cursor_{}",
            std::process::id()
        ));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        fs::write(dir.join("a.txt"), "1").unwrap();
        fs::write(dir.join("b.txt"), "2").unwrap();
        fs::write(dir.join("c.txt"), "3").unwrap();

        let mut app = AgyFilesApp::new(Some(dir.clone()));
        app.panes[0].cursor_idx = Some(1);
        fs::remove_file(dir.join("b.txt")).unwrap();
        app.reload_all_panes();
        app.select_cursor_after_delete(None);

        assert_eq!(app.panes[0].cursor_idx, Some(1));
        assert!(app.panes[0].selected.contains(&dir.join("c.txt")));

        // Delete tail item -> clamps to index 0 (a.txt)
        fs::remove_file(dir.join("c.txt")).unwrap();
        app.reload_all_panes();
        app.select_cursor_after_delete(None);
        assert_eq!(app.panes[0].cursor_idx, Some(0));
        assert!(app.panes[0].selected.contains(&dir.join("a.txt")));

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn test_ctrl_tab_and_arrows_end_to_end() {
        let dir = std::env::temp_dir().join(format!("agyfiles_e2e_{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        fs::write(dir.join("a.txt"), "1").unwrap();
        fs::write(dir.join("b.txt"), "2").unwrap();
        fs::write(dir.join("c.txt"), "3").unwrap();

        let mut app = AgyFilesApp::new(Some(dir.clone()));
        app.dual_pane = true;
        app.config.show_preview = false;
        app.panes[1] = PaneState::new(dir.clone(), false);
        app.config.bookmarks = vec![dir.clone(), std::env::temp_dir()];
        app.sidebar_idx = 0;

        let ctx = egui::Context::default();
        // Warm-up frame simulating app launch with ZERO mouse clicks
        let _ = ctx.run(egui::RawInput::default(), |c| {
            app.render_explorer_frame(c);
        });

        let send_key = |app: &mut AgyFilesApp, key: egui::Key, modifiers: egui::Modifiers| {
            let mut raw = egui::RawInput::default();
            raw.modifiers = modifiers;
            raw.events.push(egui::Event::Key {
                key,
                physical_key: Some(key),
                pressed: true,
                repeat: false,
                modifiers,
            });
            let _ = ctx.run(raw, |c| {
                app.render_explorer_frame(c);
            });
        };

        // 1. Startup auto-selects index 0; j moves Pane(0) -> 1, k -> 0, ArrowDown -> 1 (without clicking)
        assert_eq!(app.panes[0].cursor_idx, Some(0));
        send_key(&mut app, egui::Key::J, egui::Modifiers::NONE);
        assert_eq!(app.panes[0].cursor_idx, Some(1));
        send_key(&mut app, egui::Key::K, egui::Modifiers::NONE);
        assert_eq!(app.panes[0].cursor_idx, Some(0));
        send_key(&mut app, egui::Key::ArrowDown, egui::Modifiers::NONE);
        assert_eq!(app.panes[0].cursor_idx, Some(1));
        assert_eq!(app.panes[1].cursor_idx, Some(0));

        // 2. Ctrl+Tab -> Pane(1), active_pane == 1, text_input_focused == false
        send_key(
            &mut app,
            egui::Key::Tab,
            egui::Modifiers::CTRL | egui::Modifiers::COMMAND,
        );
        assert_eq!(app.focus_area, FocusArea::Pane(1));
        assert_eq!(app.active_pane, 1);
        assert!(!app.text_input_focused);

        // 3. ArrowDown & j move Pane(1), NOT Pane(0)
        send_key(&mut app, egui::Key::ArrowDown, egui::Modifiers::NONE);
        assert_eq!(app.panes[1].cursor_idx, Some(1));
        assert_eq!(app.panes[0].cursor_idx, Some(1));
        send_key(&mut app, egui::Key::J, egui::Modifiers::NONE);
        assert_eq!(app.panes[1].cursor_idx, Some(2));
        assert_eq!(app.panes[0].cursor_idx, Some(1));

        // 4. Ctrl+Tab -> Sidebar, ArrowDown moves sidebar_idx without moving panes
        send_key(
            &mut app,
            egui::Key::Tab,
            egui::Modifiers::CTRL | egui::Modifiers::COMMAND,
        );
        assert_eq!(app.focus_area, FocusArea::Sidebar);
        send_key(&mut app, egui::Key::ArrowDown, egui::Modifiers::NONE);
        assert_eq!(app.sidebar_idx, 1);
        assert_eq!(app.panes[0].cursor_idx, Some(1));
        assert_eq!(app.panes[1].cursor_idx, Some(2));

        // 5. Ctrl+Shift+Tab -> back to Pane(1), k moves Pane(1) back to 1
        send_key(
            &mut app,
            egui::Key::Tab,
            egui::Modifiers::CTRL | egui::Modifiers::COMMAND | egui::Modifiers::SHIFT,
        );
        assert_eq!(app.focus_area, FocusArea::Pane(1));
        assert_eq!(app.active_pane, 1);
        send_key(&mut app, egui::Key::K, egui::Modifiers::NONE);
        assert_eq!(app.panes[1].cursor_idx, Some(1));

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn test_pane_frame_colors_distinguish_active_and_inactive() {
        for visuals in [egui::Visuals::dark(), egui::Visuals::light()] {
            let (active_fill, active_border) = AgyFilesApp::pane_frame_colors(&visuals, true);
            let (inactive_fill, inactive_border) = AgyFilesApp::pane_frame_colors(&visuals, false);
            assert_ne!(active_fill, inactive_fill);
            assert_ne!(active_border, inactive_border);
        }
    }

    #[test]
    fn test_visual_selection_and_alt_shift_guard() {
        let dir = std::env::temp_dir().join(format!("agyfiles_vis_{}", std::process::id()));
        let _ = fs::remove_dir_all(&dir);
        fs::create_dir_all(&dir).unwrap();
        fs::write(dir.join("a.txt"), "1").unwrap();
        fs::write(dir.join("s.txt"), "2").unwrap();

        let mut app = AgyFilesApp::new(Some(dir.clone()));
        app.config.show_preview = false;
        let ctx = egui::Context::default();
        let _ = ctx.run(egui::RawInput::default(), |c| {
            app.render_explorer_frame(c);
        });

        let send_key = |app: &mut AgyFilesApp, key: egui::Key, modifiers: egui::Modifiers| {
            let mut raw = egui::RawInput::default();
            raw.modifiers = modifiers;
            raw.events.push(egui::Event::Key {
                key,
                physical_key: Some(key),
                pressed: true,
                repeat: false,
                modifiers,
            });
            let _ = ctx.run(raw, |c| {
                app.render_explorer_frame(c);
            });
        };

        // Alt+Shift+S must NOT jump to s.txt (Alt+letter guard ignores shift)
        assert_eq!(app.panes[0].cursor_idx, Some(0));
        send_key(&mut app, egui::Key::S, egui::Modifiers::ALT | egui::Modifiers::SHIFT);
        assert_eq!(app.panes[0].cursor_idx, Some(0));

        // Shift+V enters visual mode, j extends selection to 2 items, Esc exits visual mode
        send_key(&mut app, egui::Key::V, egui::Modifiers::SHIFT);
        assert_eq!(app.panes[0].visual_anchor, Some(0));
        send_key(&mut app, egui::Key::J, egui::Modifiers::NONE);
        assert_eq!(app.panes[0].selected.len(), 2);
        send_key(&mut app, egui::Key::Escape, egui::Modifiers::NONE);
        assert_eq!(app.panes[0].visual_anchor, None);

        let _ = fs::remove_dir_all(&dir);
    }
}

fn binding_matches(spec: &str, pressed: &str) -> bool {
    let target = normalize_chord(pressed);
    spec.split(',')
        .map(normalize_chord)
        .any(|b| !b.is_empty() && b == target)
}

fn is_chord_prefix(all_specs: &[&str], stroke: &str) -> bool {
    let prefix = normalize_chord(stroke);
    for spec in all_specs {
        for binding in spec.split(',') {
            let norm = normalize_chord(binding);
            let mut parts = norm.split_whitespace();
            if let (Some(first), Some(_second)) = (parts.next(), parts.next()) {
                if first == prefix {
                    return true;
                }
            }
        }
    }
    false
}

fn normalize_chord(s: &str) -> String {
    s.split_whitespace()
        .map(|tok| tok.trim().to_uppercase())
        .collect::<Vec<_>>()
        .join(" ")
}

fn capture_keystroke(ctx: &egui::Context) -> Option<String> {
    ctx.input(|i| {
        for ev in &i.events {
            match ev {
                egui::Event::Cut => return Some("Ctrl+X".to_string()),
                egui::Event::Copy => return Some("Ctrl+C".to_string()),
                egui::Event::Key {
                    key,
                    pressed: true,
                    modifiers,
                    ..
                } => {
                    let mut parts = Vec::new();
                    if modifiers.ctrl {
                        parts.push("Ctrl".to_string());
                    }
                    if modifiers.alt {
                        parts.push("Alt".to_string());
                    }
                    if modifiers.shift {
                        parts.push("Shift".to_string());
                    }
                    parts.push(key_to_name(*key));
                    return Some(parts.join("+"));
                }
                _ => {}
            }
        }
        None
    })
}

fn key_to_name(key: egui::Key) -> String {
    match key {
        egui::Key::ArrowUp => "Up".into(),
        egui::Key::ArrowDown => "Down".into(),
        egui::Key::ArrowLeft => "Left".into(),
        egui::Key::ArrowRight => "Right".into(),
        egui::Key::Num0 => "0".into(),
        egui::Key::Num1 => "1".into(),
        egui::Key::Num2 => "2".into(),
        egui::Key::Num3 => "3".into(),
        egui::Key::Num4 => "4".into(),
        egui::Key::Num5 => "5".into(),
        egui::Key::Num6 => "6".into(),
        egui::Key::Num7 => "7".into(),
        egui::Key::Num8 => "8".into(),
        egui::Key::Num9 => "9".into(),
        other => format!("{:?}", other),
    }
}
