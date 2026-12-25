#![cfg_attr(not(feature = "egui-ui"), allow(dead_code))]
use crate::fs_ops::{compress_to_tar_gz, copy_dir_recursive, extract_archive};
use std::collections::HashMap;
use std::fs;
use std::path::{Path, PathBuf};
use std::sync::atomic::{AtomicBool, Ordering};
use std::sync::mpsc::{self, Receiver, Sender};
use std::sync::Arc;
use std::thread;

#[derive(Debug, Clone, PartialEq, Eq)]
pub enum TaskStatus {
    Running,
    Completed(String),
    Failed(String),
    Cancelled,
}

#[derive(Debug, Clone)]
pub struct TaskSnapshot {
    pub id: u64,
    pub label: String,
    pub done: usize,
    pub total: usize,
    pub current_item: String,
    pub status: TaskStatus,
}

enum TaskUpdate {
    Progress {
        id: u64,
        done: usize,
        total: usize,
        current_item: String,
    },
    Finished {
        id: u64,
        status: TaskStatus,
    },
}

pub struct TaskManager {
    next_id: u64,
    tasks: Vec<TaskSnapshot>,
    cancel_flags: HashMap<u64, Arc<AtomicBool>>,
    tx: Sender<TaskUpdate>,
    rx: Receiver<TaskUpdate>,
    notifier: Option<Arc<dyn Fn() + Send + Sync>>,
}

impl TaskManager {
    pub fn new() -> Self {
        Self::with_notifier(None)
    }

    pub fn with_notifier(notifier: Option<Arc<dyn Fn() + Send + Sync>>) -> Self {
        let (tx, rx) = mpsc::channel();
        Self {
            next_id: 1,
            tasks: Vec::new(),
            cancel_flags: HashMap::new(),
            tx,
            rx,
            notifier,
        }
    }

    pub fn snapshots(&self) -> &[TaskSnapshot] {
        &self.tasks
    }

    pub fn running_count(&self) -> usize {
        self.tasks
            .iter()
            .filter(|t| matches!(t.status, TaskStatus::Running))
            .count()
    }

    pub fn cancel(&mut self, id: u64) {
        if let Some(flag) = self.cancel_flags.get(&id) {
            flag.store(true, Ordering::Relaxed);
        }
    }

    pub fn clear_finished(&mut self) {
        self.tasks
            .retain(|t| matches!(t.status, TaskStatus::Running));
    }

    /// Polls background updates; returns `Some(summary)` if any task newly completed/failed/cancelled.
    pub fn poll(&mut self) -> Option<String> {
        let mut last_msg = None;
        while let Ok(upd) = self.rx.try_recv() {
            match upd {
                TaskUpdate::Progress {
                    id,
                    done,
                    total,
                    current_item,
                } => {
                    if let Some(t) = self.tasks.iter_mut().find(|t| t.id == id) {
                        t.done = done;
                        t.total = total;
                        t.current_item = current_item;
                    }
                }
                TaskUpdate::Finished { id, status } => {
                    self.cancel_flags.remove(&id);
                    if let Some(t) = self.tasks.iter_mut().find(|t| t.id == id) {
                        match &status {
                            TaskStatus::Completed(m) => last_msg = Some(m.clone()),
                            TaskStatus::Failed(m) => last_msg = Some(m.clone()),
                            TaskStatus::Cancelled => {
                                last_msg = Some(format!("Cancelled: {}", t.label));
                            }
                            TaskStatus::Running => {}
                        }
                        t.status = status;
                    }
                }
            }
        }
        if self.tasks.len() > 24 {
            let mut removed = 0;
            let excess = self.tasks.len() - 24;
            self.tasks.retain(|t| {
                if removed < excess && !matches!(t.status, TaskStatus::Running) {
                    removed += 1;
                    false
                } else {
                    true
                }
            });
        }
        last_msg
    }

    fn register_task(&mut self, label: String, total: usize) -> (u64, Arc<AtomicBool>, Sender<TaskUpdate>) {
        let id = self.next_id;
        self.next_id += 1;
        let cancel = Arc::new(AtomicBool::new(false));
        self.cancel_flags.insert(id, cancel.clone());
        self.tasks.push(TaskSnapshot {
            id,
            label,
            done: 0,
            total: total.max(1),
            current_item: String::new(),
            status: TaskStatus::Running,
        });
        (id, cancel, self.tx.clone())
    }

    fn send_update(tx: &Sender<TaskUpdate>, notifier: &Option<Arc<dyn Fn() + Send + Sync>>, upd: TaskUpdate) {
        let _ = tx.send(upd);
        if let Some(ref cb) = notifier {
            cb();
        }
    }

    pub fn spawn_copy_or_move(
        &mut self,
        sources: Vec<PathBuf>,
        dest_dir: PathBuf,
        is_move: bool,
        overwrite: bool,
    ) -> u64 {
        let verb = if is_move { "Move" } else { "Copy" };
        let label = format!("{} {} item(s) → {}", verb, sources.len(), dest_dir.display());
        let (id, cancel, tx) = self.register_task(label, sources.len());
        let notifier = self.notifier.clone();
        let total = sources.len();

        thread::spawn(move || {
            let mut ok = 0usize;
            let mut remove_warnings = 0usize;
            for (idx, src) in sources.iter().enumerate() {
                if cancel.load(Ordering::Relaxed) {
                    Self::send_update(&tx, &notifier, TaskUpdate::Finished {
                        id,
                        status: TaskStatus::Cancelled,
                    });
                    return;
                }
                let name = src
                    .file_name()
                    .map(|n| n.to_string_lossy().to_string())
                    .unwrap_or_else(|| "item".into());
                Self::send_update(&tx, &notifier, TaskUpdate::Progress {
                    id,
                    done: idx,
                    total,
                    current_item: name.clone(),
                });

                let mut dst = dest_dir.join(&name);
                if dst == *src {
                    if is_move {
                        continue;
                    }
                    dst = unique_copy_path(&dest_dir, &name);
                } else if dst.exists() && !overwrite {
                    dst = unique_copy_path(&dest_dir, &name);
                }

                let meta = fs::symlink_metadata(src);
                let is_symlink = meta
                    .as_ref()
                    .map(|m| m.file_type().is_symlink())
                    .unwrap_or(false);
                let is_dir = !is_symlink && meta.as_ref().map(|m| m.is_dir()).unwrap_or(false);

                let res = if is_dir && (dst == *src || dst.starts_with(src)) {
                    Err("Cannot copy or move a folder into itself".into())
                } else if is_move {
                    match fs::rename(src, &dst) {
                        Ok(()) => Ok(()),
                        Err(_) => {
                            let r = if is_symlink {
                                #[cfg(unix)]
                                {
                                    fs::read_link(src)
                                        .and_then(|t| std::os::unix::fs::symlink(t, &dst))
                                        .map_err(|e| e.to_string())
                                }
                                #[cfg(not(unix))]
                                fs::copy(src, &dst).map(|_| ()).map_err(|e| e.to_string())
                            } else if is_dir {
                                copy_dir_recursive(src, &dst)
                            } else {
                                fs::copy(src, &dst)
                                    .map(|_| ())
                                    .map_err(|e| e.to_string())
                            };
                            if r.is_ok() {
                                if is_dir {
                                    if fs::remove_dir_all(src).is_err() {
                                        remove_warnings += 1;
                                    }
                                } else {
                                    let src_len = meta.as_ref().map(|m| m.len()).ok();
                                    let dst_len = fs::metadata(&dst).map(|m| m.len()).ok();
                                    if src_len.is_none() || src_len == dst_len {
                                        if fs::remove_file(src).is_err() {
                                            remove_warnings += 1;
                                        }
                                    } else {
                                        remove_warnings += 1;
                                    }
                                }
                            }
                            r
                        }
                    }
                } else if is_symlink {
                    #[cfg(unix)]
                    {
                        fs::read_link(src)
                            .and_then(|t| std::os::unix::fs::symlink(t, &dst))
                            .map_err(|e| e.to_string())
                    }
                    #[cfg(not(unix))]
                    fs::copy(src, &dst).map(|_| ()).map_err(|e| e.to_string())
                } else if is_dir {
                    copy_dir_recursive(src, &dst)
                } else {
                    fs::copy(src, &dst)
                        .map(|_| ())
                        .map_err(|e| e.to_string())
                };

                if let Err(e) = res {
                    Self::send_update(&tx, &notifier, TaskUpdate::Finished {
                        id,
                        status: TaskStatus::Failed(format!("{} failed on {}: {}", verb, name, e)),
                    });
                    return;
                }
                ok += 1;
            }
            Self::send_update(&tx, &notifier, TaskUpdate::Progress {
                id,
                done: total,
                total,
                current_item: String::new(),
            });
            let summary = if remove_warnings > 0 {
                format!(
                    "{} {} item(s) ({} source file(s) could not be deleted from device)",
                    verb, ok, remove_warnings
                )
            } else {
                format!("{} {} item(s)", verb, ok)
            };
            Self::send_update(&tx, &notifier, TaskUpdate::Finished {
                id,
                status: TaskStatus::Completed(summary),
            });
        });

        id
    }

    pub fn spawn_extract(&mut self, archive_path: PathBuf) -> u64 {
        let name = archive_path
            .file_name()
            .map(|n| n.to_string_lossy().to_string())
            .unwrap_or_else(|| "archive".into());
        let (id, _cancel, tx) = self.register_task(format!("Extract {}", name), 1);
        let notifier = self.notifier.clone();
        thread::spawn(move || {
            let status = match extract_archive(&archive_path) {
                Ok(m) => TaskStatus::Completed(m),
                Err(e) => TaskStatus::Failed(e),
            };
            Self::send_update(&tx, &notifier, TaskUpdate::Finished { id, status });
        });
        id
    }

    pub fn spawn_compress(&mut self, sources: Vec<PathBuf>, dest_dir: PathBuf) -> u64 {
        let (id, _cancel, tx) =
            self.register_task(format!("Compress {} item(s)", sources.len()), 1);
        let notifier = self.notifier.clone();
        thread::spawn(move || {
            let status = match compress_to_tar_gz(&sources, &dest_dir) {
                Ok(m) => TaskStatus::Completed(m),
                Err(e) => TaskStatus::Failed(e),
            };
            Self::send_update(&tx, &notifier, TaskUpdate::Finished { id, status });
        });
        id
    }
}

fn unique_copy_path(dest_dir: &Path, name: &str) -> PathBuf {
    let (stem, ext) = match name.rsplit_once('.') {
        Some((s, e)) if !s.is_empty() => (s, Some(e)),
        _ => (name, None),
    };
    for i in 1..=999 {
        let candidate = if let Some(e) = ext {
            if i == 1 {
                format!("{} (copy).{}", stem, e)
            } else {
                format!("{} (copy {}).{}", stem, i, e)
            }
        } else if i == 1 {
            format!("{} (copy)", stem)
        } else {
            format!("{} (copy {})", stem, i)
        };
        let p = dest_dir.join(candidate);
        if !p.exists() {
            return p;
        }
    }
    dest_dir.join(format!("{}_copy", name))
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::time::{Duration, SystemTime, UNIX_EPOCH};

    #[test]
    fn test_async_copy_and_cancel() {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let dir = std::env::temp_dir().join(format!("agyfiles_tasks_{}", nanos));
        let src_dir = dir.join("src");
        let dst_dir = dir.join("dst");
        fs::create_dir_all(&src_dir).unwrap();
        fs::create_dir_all(&dst_dir).unwrap();
        let f1 = src_dir.join("a.txt");
        fs::write(&f1, "hello").unwrap();

        let mut tm = TaskManager::new();
        let id = tm.spawn_copy_or_move(vec![f1], dst_dir.clone(), false, false);
        assert_eq!(tm.running_count(), 1);

        for _ in 0..50 {
            if tm.poll().is_some() {
                break;
            }
            thread::sleep(Duration::from_millis(10));
        }
        assert_eq!(tm.running_count(), 0);
        assert!(dst_dir.join("a.txt").exists());
        assert!(matches!(
            tm.snapshots().iter().find(|t| t.id == id).unwrap().status,
            TaskStatus::Completed(_)
        ));

        let _ = fs::remove_dir_all(&dir);
    }

    #[test]
    fn test_async_move_preserves_content() {
        let nanos = SystemTime::now()
            .duration_since(UNIX_EPOCH)
            .unwrap()
            .as_nanos();
        let dir = std::env::temp_dir().join(format!("agyfiles_move_{}", nanos));
        let src_dir = dir.join("src");
        let dst_dir = dir.join("dst");
        fs::create_dir_all(&src_dir).unwrap();
        fs::create_dir_all(&dst_dir).unwrap();
        let f1 = src_dir.join("photo.jpg");
        let payload = b"JPEG_TEST_PAYLOAD_1234567890";
        fs::write(&f1, payload).unwrap();

        let mut tm = TaskManager::new();
        let id = tm.spawn_copy_or_move(vec![f1.clone()], dst_dir.clone(), true, false);
        assert_eq!(tm.running_count(), 1);

        for _ in 0..50 {
            if tm.poll().is_some() {
                break;
            }
            thread::sleep(Duration::from_millis(10));
        }
        assert_eq!(tm.running_count(), 0);
        assert!(!f1.exists());
        assert_eq!(fs::read(dst_dir.join("photo.jpg")).unwrap(), payload);
        assert!(matches!(
            tm.snapshots().iter().find(|t| t.id == id).unwrap().status,
            TaskStatus::Completed(_)
        ));

        let _ = fs::remove_dir_all(&dir);
    }
}
