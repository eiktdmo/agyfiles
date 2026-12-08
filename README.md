# AgyFiles

A lightweight, fast, KDE Breeze-styled Linux file explorer built in Rust, designed to integrate seamlessly with **`agemacs`**, **`agymol`**, and **`agydesk`**.

## Features
- **KDE Breeze Dark & Light Themes** with persistent XDG config.
- **Collapsible File Tree & Places Sidebar** with pinned bookmarks.
- **Fast Search Inside Folders:** Instant filter in the current folder + non-blocking recursive subfolder search (`.gitignore`-aware) + 1-click handoff to **`agydesk`**.
- **Remote & VPN Sidebar:** Auto-discovers SSH hosts, NetworkManager/Tailscale VPNs, and custom VPN scripts (`openconnect`, `openvpn`, etc.) with 1-click connect/disconnect.
- **Instant Preview Pane:** Code/text, images, folder summaries (with Git repo badge), and **molecule structure metadata** (`.pdb`, `.xyz`, `.cif`, `.mol2`, etc.) with 1-click **"Open in `agymol`"**.
- **Open in Adequate Program:** Configurable extension rules (`agemacs` for code/text, `agymol` for molecules, `xdg-open` for everything else).
- **Synced Embedded Console:** Built-in command runner synced to your active folder + 1-click pop-out to Konsole/terminal.
- **Intelligent File Removal:** Safe Freedesktop Trash with size/Git/non-empty-folder guardrails, plus a **Smart Clean** scanner for empty folders and clutter (`__pycache__`, `*.tmp`, `*~`, etc.).
- **Dedicated Settings Panel:** Customize keyboard shortcuts, app commands, file-type rules, and Smart Clean patterns.

## Build & Install

```bash
cd /home/andres/Programs/agyapps/agyfiles
./install.sh
```

This builds the optimized release binary, symlinks `~/.local/bin/agyfiles`, installs the 256×256 icon, and creates `~/.local/share/applications/agyfiles.desktop` for KDE Plasma / application launchers.

## Run

```bash
agyfiles              # opens current directory
agyfiles /path/to/dir # opens a specific directory
```
