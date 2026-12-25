#![cfg_attr(not(feature = "egui-ui"), allow(dead_code))]
use crate::git_status::is_remote_mount;
use notify::{RecommendedWatcher, RecursiveMode, Watcher};
use std::collections::{HashMap, HashSet};
use std::path::PathBuf;
use std::sync::mpsc::{self, Receiver};
use std::sync::Arc;
use std::time::{Duration, Instant};

pub struct DirWatcher {
    watcher: Option<RecommendedWatcher>,
    rx: Receiver<PathBuf>,
    watched: HashSet<PathBuf>,
    pending: HashMap<PathBuf, Instant>,
}

impl DirWatcher {
    pub fn new() -> Self {
        Self::with_notifier(None)
    }

    pub fn with_notifier(notifier: Option<Arc<dyn Fn() + Send + Sync>>) -> Self {
        let (tx, rx) = mpsc::channel::<PathBuf>();
        let watcher = notify::recommended_watcher(move |res: notify::Result<notify::Event>| {
            if let Ok(ev) = res {
                let mut sent = false;
                for p in ev.paths {
                    let dir = if p.is_dir() {
                        p
                    } else {
                        p.parent().map(|d| d.to_path_buf()).unwrap_or(p)
                    };
                    if tx.send(dir).is_ok() {
                        sent = true;
                    }
                }
                if sent {
                    if let Some(ref cb) = notifier {
                        cb();
                    }
                }
            }
        })
        .ok();

        Self {
            watcher,
            rx,
            watched: HashSet::new(),
            pending: HashMap::new(),
        }
    }

    pub fn has_pending(&self) -> bool {
        !self.pending.is_empty()
    }

    pub fn drain_incoming(&mut self) -> bool {
        let now = Instant::now();
        while let Ok(dir) = self.rx.try_recv() {
            if self.watched.contains(&dir) {
                self.pending.insert(dir, now);
            } else if let Some(parent) = dir.parent() {
                let p = parent.to_path_buf();
                if self.watched.contains(&p) {
                    self.pending.insert(p, now);
                }
            }
        }
        !self.pending.is_empty()
    }

    pub fn watch_dirs(&mut self, dirs: &[PathBuf]) {
        let Some(watcher) = self.watcher.as_mut() else {
            return;
        };

        let desired: HashSet<PathBuf> = dirs
            .iter()
            .filter(|d| d.is_dir() && !is_remote_mount(d))
            .cloned()
            .collect();

        let to_unwatch: Vec<PathBuf> = self
            .watched
            .difference(&desired)
            .cloned()
            .collect();
        for old in to_unwatch {
            let _ = watcher.unwatch(&old);
            self.watched.remove(&old);
            self.pending.remove(&old);
        }

        for new_dir in desired {
            if !self.watched.contains(&new_dir) {
                if watcher.watch(&new_dir, RecursiveMode::NonRecursive).is_ok() {
                    self.watched.insert(new_dir);
                }
            }
        }
    }

    pub fn poll_changed(&mut self, debounce: Duration) -> Vec<PathBuf> {
        let now = Instant::now();
        while let Ok(dir) = self.rx.try_recv() {
            if self.watched.contains(&dir) {
                self.pending.insert(dir, now);
            } else if let Some(parent) = dir.parent() {
                let p = parent.to_path_buf();
                if self.watched.contains(&p) {
                    self.pending.insert(p, now);
                }
            }
        }

        let ready: Vec<PathBuf> = self
            .pending
            .iter()
            .filter(|(_, ts)| now.duration_since(**ts) >= debounce)
            .map(|(d, _)| d.clone())
            .collect();

        for d in &ready {
            self.pending.remove(d);
        }
        ready
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;
    use std::thread;
    use std::time::{SystemTime, UNIX_EPOCH};

    #[test]
    fn test_watcher_detects_create_and_skips_remote() {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let dir = std::env::temp_dir().join(format!("agyfiles_watch_{}", nanos));
        fs::create_dir_all(&dir).unwrap();

        let mut w = DirWatcher::new();
        let remote = PathBuf::from("/home/u/.cache/agyfiles_mounts/work");
        w.watch_dirs(&[dir.clone(), remote.clone()]);
        assert!(!w.watched.contains(&remote));

        fs::write(dir.join("hello.txt"), "hi").unwrap();
        let mut found = false;
        for _ in 0..20 {
            thread::sleep(Duration::from_millis(25));
            let changed = w.poll_changed(Duration::from_millis(10));
            if changed.contains(&dir) {
                found = true;
                break;
            }
        }
        assert!(found);

        let _ = fs::remove_dir_all(&dir);
    }
}
