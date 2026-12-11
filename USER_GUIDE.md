# AgyFiles User Guide

**AgyFiles** is a fast, KDE-styled Linux file explorer with dual-pane support, a real interactive bash PTY console, Dolphin-style resizable columns, SSH/FTP/VPN remote mounting, and `lf` / `lfcd`-inspired keyboard navigation.

---

## 1. Launching AgyFiles

- **KRunner / Application Menu**: Search for `AgyFiles`
- **Terminal**:
  ```bash
  agyfiles [optional_directory]
  ```
- **Change directory on exit (`agycd`, like `lfcd`)**:
  ```bash
  agycd [optional_directory]
  ```
  When you close `agyfiles`, your terminal automatically `cd`s into the last active directory. (Installed in `~/.bashrc` using `agyfiles --last-dir-path=...`.)

---

## 2. Dolphin-Style File Table & Columns

- **Uniform Fixed-Width Columns**: **Name**, **Perms**, **Type**, **Size**, and **Modified** align vertically across every row.
- **Resize Columns**: Drag the vertical divider between any two column headers.
- **Sort Columns**: Click or double-click any column header (**Name**, **Perms**, **Type**, **Size**, **Modified**) to sort ascending (`▲`) or toggle descending (`▼`). Directories always stay at the top.
- **Show / Hide Columns**: Click the **`▾`** button at the right edge of the table header (or right-click anywhere on the header) to toggle **Permissions**, **Type**, **Size**, and **Modified**. Your choices are saved automatically to `~/.config/agyfiles/config.json`.
- **Jump to Top / Bottom**: Click **`⤒`** / **`⤓`** in the header bar, or press `Home` / `gg` and `End` / `Shift+G`.

---

## 3. Dual Pane & Tabs

- Toggle **Dual Pane** with `F3` or `Ctrl+X 3`.
- Switch focus between left pane, right pane, and preview with `Ctrl+Tab` / `Ctrl+Shift+Tab`.
- When mounting or opening a remote connection:
  - If **one pane** is open, it opens the remote in the **second pane**.
  - If **two panes** are already open, it opens the remote as a **new tab** on the second pane (click tabs to switch, click `×` to close).

---

## 4. Real Interactive Console (Bash PTY)

- Toggle the bottom terminal panel with `F4` (or press `$` / `Shift+4` to open it with selected files exported as `$f` and `$fx`).
- Runs a **persistent interactive `bash -i` PTY session** — `cd`, `export`, `conda activate`, aliases, interactive commands, and streaming output all persist across commands.
- **Controls**:
  - `↑` / `↓`: Recall previous commands
  - **Ctrl+C** button: Send `SIGINT` to interrupt a running process
  - **Sync folder**: Automatically `cd` the console when you navigate in the file pane
  - **Clear** / **Restart Shell** / **Pop out Konsole**

---

## 5. Remote Connections (SSH / SFTP, FTP & VPN)

1. Click **`+ Add`** under **REMOTE (SSH / FTP)** in the left sidebar.
2. Fill in:
   - **Name**: Friendly label (e.g., `work`)
   - **Host (user@host)**: Full SSH target (e.g., `andres@168.176.88.106`)
   - **Remote Path**: Starting folder on the server (e.g., `.` or `/home/andres`)
   - **Port** *(optional)*: Custom SSH port
   - **VPN / Pre-connect** *(optional)*: NetworkManager VPN name, `tailscale`, or custom command
   - **Password** *(optional)*: Leave blank to be prompted on connect or to use SSH keys
3. Click the saved remote in the sidebar to connect. If no password is stored, a password prompt appears with a **Store password for this connection** checkbox.
4. Click **`⏏`** next to a mounted remote to unmount it.

---

## 6. Default Keyboard Shortcuts (All Customizable)

Open **⚙ Settings → Hotkeys** to view or change any shortcut. Supports single keys, modifiers (`Ctrl+`, `Alt+`, `Shift+`), comma-separated alternatives, and Emacs-style chords (e.g. `Ctrl+X 3`, `G G`).

### Navigation & Jumping (`lf`-style)
| Action | Default Hotkey |
| :--- | :--- |
| Move Up / Down | `↑` / `↓` or `k` / `j` |
| Enter Folder / Open File | `Enter`, `→`, `l` |
| Parent Directory | `←`, `Backspace`, `h`, `Alt+Up` |
| Jump to Top | `Home`, `G G` |
| Jump to Bottom | `End`, `Shift+G` |
| Half Page Up / Down | `Ctrl+U` / `Ctrl+D` |
| Jump Search (incremental) | `/` (`Slash`) |
| Next / Previous Jump Match | `N` / `Shift+N` |
| Focus Filter | `Ctrl+F` |
| Edit Path Bar | `Ctrl+L` |
| Refresh | `F5` |

### Selection & File Operations
| Action | Default Hotkey |
| :--- | :--- |
| Mark / Toggle Selection | `Space` |
| Select All | `Ctrl+A` |
| Invert Selection | `V` |
| Unmark All | `U` |
| Copy Files to Buffer | `Y Y` |
| Cut Files to Buffer | `Shift+X` |
| Paste Files from Buffer | `Shift+P` |
| Copy / Move / Rsync to Other Pane | `C` / `M` / `S` |
| Rename | `F2` |
| New Folder | `F10` |
| Move to Trash | `Delete`, `D` |
| Permanent Delete | `Shift+Delete` |
| Undo Trash Delete | `Z`, `Ctrl+Z` |
| Copy File Path | `Y` |
| Permissions (`chmod`) | `P` |
| Toggle Executable (`+x`) | `X` |

### Panes, Tools & Integrations
| Action | Default Hotkey |
| :--- | :--- |
| Toggle Dual Pane | `F3`, `Ctrl+X 3` |
| Switch Pane / Preview Focus | `Ctrl+Tab` |
| Toggle Preview Pane | `F11` |
| Resize Preview Pane | `Ctrl+←` / `Ctrl+→` |
| Toggle Interactive Console | `F4` |
| Resize Console Height | `Ctrl+↑` / `Ctrl+↓` |
| Visit Console in Focus Cycle | `Alt+Tab` / `Ctrl+Tab` |
| Jump to File by First Letter | `Alt+<letter>` / `Alt+<digit>` |
| Quick-Jump (Recent & `zoxide`) | `Ctrl+J` |
| Compute Subfolder Sizes | `Alt+Shift+S` |
| Visual Selection Mode | `Shift+V` |
| Compare Left & Right Panes | `Alt+Shift+C` |
| Open Console with `$f` / `$fx` | `$` (`Shift+4`) |
| Run Calculation in Console | `R` |
| Toggle `tail -f` on Preview | `T` |
| Open in `agemacs` | `Ctrl+E` |
| Open in `agydesk` | `Ctrl+G` |
| Toggle Hidden Files | `Ctrl+H` |
| Quit | `Ctrl+Q` |

---

## 7. Power-User Features & Safeguards

- **Live Filesystem Watching**: Local folders auto-refresh (250 ms debounce) when files change externally; slow network mounts are skipped automatically.
- **Batch / Bulk Rename (`F2` with ≥2 files selected)**: Supports Find/Replace (with Regex), `###` sequence templates, and **Edit in `agemacs`**. Uses two-phase staging so cyclic renames (`a↔b`) succeed safely, and blocks apply on any invalid name or collision.
- **Per-File Git Status**: Displays `[⎇ branch]` in the pane header and `M` / `A` / `?` / `D` / `R` / `!` badges beside files (skipped on remote mounts).
- **On-Demand Folder Sizes (`Alt+Shift+S` or `📊 Sizes`)**: Computes subfolder sizes asynchronously in the background.
- **Quick-Jump (`Ctrl+J` or `⚡ Jump`)**: Fuzzy-searches your recent directories and `zoxide` history.
- **Visual Selection (`Shift+V`)**: Anchor at cursor and move `↑`/`↓` or `k`/`j` to select a contiguous range (`Esc` to exit).
- **Background Tasks Queue**: Copy/move/sync operations run in the background with progress bars and cancellation (`⏳` in the status bar).
- **Syntax-Highlighted Previews**: Code, config, and HPC/molecule input files are highlighted in the preview pane (toggle with `🎨 Syntax`).
- **Dual-Pane Compare & Sync (`Alt+Shift+C` or `⇄ Compare`)**: Highlights `＋` (only here), `↑` (newer), and `↓` (older) files with additive/update-only sync confirmation (never deletes files).
