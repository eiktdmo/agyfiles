#[cfg(feature = "egui-ui")]
mod app;
mod archives;
#[cfg(feature = "egui-ui")]
mod breeze_icons;
mod bulk_rename;
mod cmd_templates;
mod config;
mod console;
mod console_highlight;
mod dir_sync;
mod fs_ops;
mod git_status;
#[cfg(any(feature = "egui-ui", test))]
mod glob_select;
mod kde_theme;
#[cfg(any(feature = "egui-ui", test))]
mod preview;
#[cfg(any(feature = "egui-ui", test))]
mod quick_jump;
mod remote;
mod remote_edit;
mod rpc;
#[cfg(any(feature = "egui-ui", test))]
mod search;
mod session_backup;
mod smart_clean;
#[cfg(feature = "egui-ui")]
mod syntax;
mod tasks;
mod thumbnails;
mod undo;
mod watcher;

#[cfg(feature = "egui-ui")]
use app::AgyFilesApp;
#[cfg(feature = "egui-ui")]
use eframe::egui;
#[cfg(any(feature = "egui-ui", test))]
use std::path::PathBuf;

#[cfg(feature = "egui-ui")]
fn load_app_icon() -> Option<egui::IconData> {
    let bytes = include_bytes!("../assets/icon-64.png");
    let img = image::load_from_memory(bytes).ok()?.into_rgba8();
    let (width, height) = img.dimensions();
    Some(egui::IconData {
        rgba: img.into_raw(),
        width,
        height,
    })
}

#[cfg(not(feature = "egui-ui"))]
fn main() {
    let mut args = std::env::args().skip(1);
    while let Some(arg) = args.next() {
        if arg == "--worker" {
            std::process::exit(rpc::run_worker());
        }
    }
    eprintln!(
        "agyfiles worker binary built without legacy egui UI. Launch the native Qt6 UI via ~/.local/bin/agyfiles (or rebuild with --features egui-ui)."
    );
    std::process::exit(1);
}

#[cfg(feature = "egui-ui")]
fn main() -> eframe::Result<()> {
    let mut initial_dir: Option<PathBuf> = None;
    let mut last_dir_file: Option<PathBuf> = None;
    let mut print_last_dir = false;
    let mut worker_mode = false;
    let mut args = std::env::args().skip(1);
    while let Some(arg) = args.next() {
        if arg == "--worker" {
            worker_mode = true;
        } else if arg == "--print-last-dir" {
            print_last_dir = true;
        } else if let Some(p) = arg.strip_prefix("--last-dir-path=") {
            last_dir_file = Some(PathBuf::from(p));
        } else if arg == "--last-dir-path" {
            if let Some(p) = args.next() {
                last_dir_file = Some(PathBuf::from(p));
            }
        } else if initial_dir.is_none() {
            initial_dir = Some(PathBuf::from(arg));
        }
    }

    if worker_mode {
        std::process::exit(rpc::run_worker());
    }

    let mut viewport = egui::ViewportBuilder::default()
        .with_app_id("agyfiles")
        .with_inner_size([1240.0, 780.0])
        .with_min_inner_size([800.0, 520.0])
        .with_title("AgyFiles");

    if let Some(icon) = load_app_icon() {
        viewport = viewport.with_icon(icon);
    }

    let options = eframe::NativeOptions {
        viewport,
        ..Default::default()
    };

    eframe::run_native(
        "AgyFiles",
        options,
        Box::new(move |cc| {
            kde_theme::install_system_fonts(&cc.egui_ctx);
            let mut app = AgyFilesApp::new(initial_dir);
            app.print_last_dir = print_last_dir;
            app.last_dir_file = last_dir_file;
            Ok(Box::new(app))
        }),
    )
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;
    use std::time::{SystemTime, UNIX_EPOCH};

    fn temp_test_dir(name: &str) -> PathBuf {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let dir = std::env::temp_dir().join(format!("agyfiles_test_{}_{}", name, nanos));
        fs::create_dir_all(&dir).unwrap();
        dir
    }

    #[test]
    fn test_read_and_sort_dir() {
        let dir = temp_test_dir("read");
        fs::create_dir(dir.join("alpha_dir")).unwrap();
        fs::write(dir.join("beta.txt"), "hello").unwrap();
        fs::write(dir.join(".hidden"), "secret").unwrap();

        let visible = fs_ops::read_dir_entries(&dir, false).unwrap();
        assert_eq!(visible.len(), 2);
        let mut all = fs_ops::read_dir_entries(&dir, true).unwrap();
        assert_eq!(all.len(), 3);
        fs_ops::sort_entries(&mut all, fs_ops::SortBy::Name, true);
        assert!(all[0].is_dir);

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn test_recursive_search() {
        let dir = temp_test_dir("search");
        fs::create_dir_all(dir.join("sub/nested")).unwrap();
        fs::write(dir.join("sub/nested/water.xyz"), "3\nwater\nO 0 0 0\n").unwrap();

        let hits = search::recursive_search(&dir, "water", false, false, 50);
        assert_eq!(hits.len(), 1);
        assert!(hits[0].rel_path.ends_with("water.xyz"));

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn test_smart_clean_and_molecule_preview() {
        let dir = temp_test_dir("clean");
        fs::create_dir(dir.join("empty_folder")).unwrap();
        fs::write(dir.join("temp.tmp"), "junk").unwrap();
        let mol = dir.join("mol.xyz");
        fs::write(&mol, "2\nH2 molecule\nH 0 0 0\nH 0 0 0.74\n").unwrap();

        let cfg = config::AppConfig::default();
        let cands = smart_clean::scan_smart_clean(&dir, &cfg.smart_clean_patterns);
        assert_eq!(cands.len(), 2);

        match preview::load_preview(&mol) {
            preview::PreviewContent::Molecule {
                format,
                atoms_estimate,
                ..
            } => {
                assert_eq!(format, "XYZ");
                assert_eq!(atoms_estimate, 2);
            }
            other => panic!("Expected Molecule preview, got {:?}", other),
        }

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn test_permissions_and_date_formats() {
        let dir = temp_test_dir("perms");
        let file = dir.join("run.sh");
        fs::write(&file, "#!/bin/sh\necho hi\n").unwrap();

        assert!(fs_ops::set_permissions(&file, 0o644, false).is_ok());
        assert_eq!(fs_ops::format_perms(0o644), "rw-r--r--");

        let msg = fs_ops::toggle_executable(&file).unwrap();
        assert!(msg.contains("+x"));

        let now = Some(SystemTime::now());
        assert!(!fs_ops::format_modified(now, config::DateFormat::Iso).is_empty());
        assert!(!fs_ops::format_modified(now, config::DateFormat::Short).is_empty());
        assert!(!fs_ops::format_modified(now, config::DateFormat::Relative).is_empty());

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn test_sensitive_delete_detection_and_tail_preview() {
        let dir = temp_test_dir("sensitive");
        let env_file = dir.join(".env");
        let key_file = dir.join("id_rsa");
        let git_dir = dir.join(".git");
        fs::write(&env_file, "SECRET=1").unwrap();
        fs::write(&key_file, "KEY").unwrap();
        fs::create_dir(&git_dir).unwrap();

        let warn = fs_ops::analyze_delete(&[env_file, key_file, dir.clone()]);
        assert!(warn.has_git_repo);
        assert_eq!(warn.sensitive_items.len(), 2);

        let log_file = dir.join("calc.out");
        let mut content = String::new();
        for i in 0..1000 {
            content.push_str(&format!("SCF cycle {}\n", i));
        }
        fs::write(&log_file, &content).unwrap();
        match preview::load_tail_preview(&log_file) {
            preview::PreviewContent::Text { content: tail, .. } => {
                assert!(tail.contains("SCF cycle 999"));
            }
            other => panic!("Expected Text tail preview, got {:?}", other),
        }

        let _ = fs::remove_dir_all(&dir);
    }
}
