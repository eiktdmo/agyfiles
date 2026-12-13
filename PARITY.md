# AgyFiles Qt6 Parity Checklist (vs. Rust `egui` HEAD)

Legend:
- `[x]` **Already present** or **Ported**
- `[ ]` **Missing / To port**
- `[-]` **Not possible in Qt6/Python** (with reason)

---

## 1. CLI Flags (`src/main.rs`)
- [x] Positional `[initial_dir]` argument
- [x] `--last-dir-path <path>` / `--last-dir-path=<path>` (writes active directory on exit)
- [ ] `--print-last-dir` (prints active directory to stdout on exit)

## 2. Hotkeys & Chord Engine (`src/config.rs`, `handle_shortcuts`)
- [ ] Configurable hotkey engine supporting chords (`Ctrl+X 3`, `G G`, `Y Y`), comma-separated alternatives (`F3, Ctrl+X 3`), and `Slash` / `Shift+4` etc.
- [ ] All 44 `Hotkeys` fields configurable in Settings:
  - `dual_pane`: `F3, Ctrl+X 3`
  - `switch_pane`: `Ctrl+Tab`
  - `mark_toggle`: `Space`
  - `select_all`: `Ctrl+A`
  - `copy_to_other`: `C`
  - `move_to_other`: `M`
  - `sync_to_other`: `S`
  - `run_calc`: `R`
  - `toggle_tail`: `T`
  - `yank_path`: `Y`
  - `toggle_exec`: `X`
  - `permissions`: `P`
  - `focus_filter`: `Ctrl+F`
  - `edit_path`: `Ctrl+L`
  - `toggle_preview`: `F11`
  - `toggle_console`: `F4`
  - `open_editor`: `Ctrl+E`
  - `open_glint`: `Ctrl+G`
  - `trash_delete`: `Delete, D`
  - `undo_delete`: `Z, Ctrl+Z`
  - `new_folder`: `F10`
  - `rename`: `F2`
  - `toggle_hidden`: `Ctrl+H`
  - `parent_dir`: `Alt+Up`
  - `refresh`: `F5`
  - `quit`: `Ctrl+Q`
  - `go_top`: `Home, G G`
  - `go_bottom`: `End, Shift+G`
  - `half_page_up`: `Ctrl+U`
  - `half_page_down`: `Ctrl+D`
  - `invert_selection`: `V`
  - `unmark_all`: `U`
  - `yank_files`: `Y Y`
  - `cut_files`: `Shift+X`
  - `paste_files`: `Shift+P`
  - `jump_search`: `Slash`
  - `next_match`: `N`
  - `prev_match`: `Shift+N`
  - `shell_cmd`: `Shift+4`
  - `quick_jump`: `Ctrl+J`
  - `dir_sizes`: `Alt+Shift+S`
  - `visual_select`: `Shift+V`
  - `compare_panes`: `Alt+Shift+C`
- [x] `Backspace` / `Left` -> parent dir, `Enter` / `Right` -> open/enter
- [x] `Esc` -> cancel visual select / chord / search / filter

## 3. Top Toolbar (`render_top_toolbar`)
- [x] Back / Forward / Up navigation
- [x] Breadcrumb / editable path bar (`Ctrl+L`)
- [x] View mode toggles (List / Grid / Miller)
- [x] Split / Dual-pane toggle (`F3`)
- [x] Preview toggle (`F11`)
- [x] Console toggle (`F4`)
- [x] Hidden files toggle (`Ctrl+H`)
- [x] Search / Filter box (`Ctrl+F`)
- [ ] Recursive search toggle & results view
- [ ] Tasks / Background progress indicator
- [ ] Settings button (`SettingsDialog`)
- [ ] About button (`AboutDialog`)
- [ ] Theme quick-toggle (Dark / Light / System)

## 4. Sidebar (`render_sidebar`)
- [x] Places (Home, Desktop, Documents, Downloads, Pictures, Root)
- [x] Bookmarks (add/remove/reorder/open)
- [ ] Recent Directories list
- [ ] Directory Tree view (`render_tree_node` expandable tree)
- [x] VPNs list + connect/disconnect
- [ ] VPN Credentials modal & Disconnect All button
- [ ] Custom VPN add/remove
- [ ] Saved Remotes list + mount/unmount (fix unmount payload bug & list saved remotes)
- [ ] Add Remote / SSH Config mounts

## 5. File Pane (`render_pane`)
- [x] Table view with Name, Size, Modified, Type, Permissions columns
- [ ] Header `▾` column visibility toggle menu (`show_col_perms`, `show_col_type`, `show_col_size`, `show_col_modified`)
- [ ] `⤒` / `⤓` (Jump to Top / Bottom) or quick scroll buttons
- [x] Natural sorting & folders-first
- [x] Inline rename (`F2`)
- [x] Drag & Drop between panes / tabs
- [x] Git status badges (`git.status` RPC)
- [ ] Compare panes markers (`Alt+Shift+C` highlighting differences between left & right panes)
- [ ] Per-extension `file_visual_style` (colors/icons)
- [ ] Visual select mode (`Shift+V`)
- [ ] Dir sizes (`Alt+Shift+S` -> `DirModel.set_dir_size` fix)
- [ ] Context menu: Open, Open in Editor, Open in Glint, Open in Terminal, Copy, Cut, Paste, Copy to Other Pane, Move to Other Pane, Rename, Permissions (`chmod`), Toggle Executable (`X`), Yank Path (`Y`), Compress, Extract, Trash/Delete, Restore

## 6. Preview Pane (`render_preview_pane`)
- [x] Image, PDF, Text, Syntax-highlighted preview
- [x] `tail -f` live log tailing (`T`)
- [ ] Editable text preview (edit & save directly in preview pane)

## 7. Console Pane (`render_console_pane`)
- [x] Embedded PTY terminal (`pty_terminal.py`)
- [ ] `send_command` & `restart` methods on `PtyTerminalWidget`
- [ ] Run file / calculation in console (`R`) using `RunTemplateDialog`
- [ ] Broadcast command to both panes / terminals

## 8. Modals & Dialogs (`render_modals`)
- [x] `SmartCleanDialog`
- [x] `BulkRenameDialog`
- [x] `DirSyncDialog`
- [x] `PermissionsDialog` (`chmod`)
- [x] `QuickJumpDialog` (`Ctrl+J`)
- [x] `AddRemoteDialog`
- [x] `RunTemplateDialog` (`R`)
- [ ] `ShellCommandDialog` (`Shift+4` / `$`)
- [ ] `VpnCredentialsDialog`
- [ ] `SshAuthDialog`
- [ ] `AboutDialog`
- [ ] `GlobSelectDialog` (wired to menu/hotkey)

## 9. Settings (`render_settings_view`)
- [x] Theme, DateFormat, ViewMode, Show Hidden, Show File Icons
- [ ] Toolbar visibility toggles (`show_toolbar_view_modes`, `show_toolbar_split`, `show_toolbar_preview`, `show_toolbar_console`, `show_toolbar_hidden`)
- [ ] Column visibility toggles (`show_col_perms`, `show_col_type`, `show_col_size`, `show_col_modified`)
- [ ] `respect_gitignore`, `auto_watch_fs`, `rsync_exclude_scratch`
- [ ] External commands (`editor_cmd`, `mol_cmd`, `glint_cmd`, `terminal_cmd`) & extensions (`editor_extensions`, `mol_extensions`)
- [ ] `smart_clean_patterns` editor
- [ ] Full Hotkeys editor tab (all 44 hotkeys)
