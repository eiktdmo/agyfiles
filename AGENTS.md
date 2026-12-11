# AgyFiles (`agyfiles`) Project Rules

## 1. Purpose
- **AgyFiles** is a lightweight, fast, single-binary Rust file manager with dual-pane/preview, remote SSH/rsync/sshfs support, and an embedded console.
- Follow the workspace `rust-desktop-app` skill (`.agents/skills/rust-desktop-app/SKILL.md`) and root `AGENTS.md`.

## 2. Codebase Map
- `src/main.rs`: Entry point and viewport setup.
- `src/app.rs`: Main `eframe`/`egui` application state, panes, keyboard navigation, and UI.
- `src/config.rs`: XDG config persistence, themes, and hotkeys/settings.
- `src/fs_ops.rs`: Local filesystem operations and background workers.
- `src/remote.rs`: Remote SSH/rsync/sshfs integration.
- `src/console.rs`: Embedded terminal/console pane.

## 3. Invariants & Verification
- Keep binaries small, fast, and low-RAM (zero per-frame I/O or style cloning; `SeekFrom::End` for live log tailing; explicit `text_input_focused` + `set_focus_lock_filter` for `Tab`/arrow navigation in `egui 0.31`).
- Surface proactive self-service notices when optional external tools (`pdftoppm`, `rsync`, `sshfs`, `tar`, `unzip`) are missing.
- Never run `git commit`, `git push`, or build release bundles unless explicitly requested.
- Add a targeted regression test for every bug fix, and verify before reporting:
  ```bash
  cargo test
  cargo build --release
  ```
