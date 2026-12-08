use std::path::{Path, PathBuf};
use std::process::Command;

#[derive(Debug, Clone)]
pub struct ConsoleEntry {
    pub command: String,
    pub output: String,
    pub is_error: bool,
}

pub struct EmbeddedConsole {
    pub cwd: PathBuf,
    pub sync_with_explorer: bool,
    pub input: String,
    pub history: Vec<ConsoleEntry>,
}

impl EmbeddedConsole {
    pub fn new(initial_dir: PathBuf) -> Self {
        Self {
            cwd: initial_dir,
            sync_with_explorer: true,
            input: String::new(),
            history: Vec::new(),
        }
    }

    pub fn sync_dir(&mut self, dir: &Path) {
        if self.sync_with_explorer {
            self.cwd = dir.to_path_buf();
        }
    }

    pub fn run_command(&mut self, cmd_str: &str) -> Option<PathBuf> {
        let trimmed = cmd_str.trim();
        if trimmed.is_empty() {
            return None;
        }
        if trimmed == "clear" {
            self.history.clear();
            return None;
        }

        if let Some(rest) = trimmed.strip_prefix("cd ") {
            let target = rest.trim();
            let next = if target == "~" {
                directories::UserDirs::new()
                    .map(|u| u.home_dir().to_path_buf())
                    .unwrap_or_else(|| self.cwd.clone())
            } else {
                let p = PathBuf::from(target);
                if p.is_absolute() {
                    p
                } else {
                    self.cwd.join(p)
                }
            };
            if let Ok(canon) = next.canonicalize() {
                if canon.is_dir() {
                    self.cwd = canon.clone();
                    self.history.push(ConsoleEntry {
                        command: trimmed.to_string(),
                        output: format!("Changed directory to {}", canon.display()),
                        is_error: false,
                    });
                    return Some(canon);
                }
            }
            self.history.push(ConsoleEntry {
                command: trimmed.to_string(),
                output: format!("cd: no such directory: {}", target),
                is_error: true,
            });
            return None;
        }

        match Command::new("bash")
            .arg("-c")
            .arg(trimmed)
            .current_dir(&self.cwd)
            .output()
        {
            Ok(out) => {
                let stdout = String::from_utf8_lossy(&out.stdout);
                let stderr = String::from_utf8_lossy(&out.stderr);
                let mut combined = String::new();
                if !stdout.is_empty() {
                    combined.push_str(&stdout);
                }
                if !stderr.is_empty() {
                    if !combined.is_empty() {
                        combined.push('\n');
                    }
                    combined.push_str(&stderr);
                }
                if combined.is_empty() {
                    combined = "(done)".into();
                }
                self.history.push(ConsoleEntry {
                    command: trimmed.to_string(),
                    output: combined,
                    is_error: !out.status.success(),
                });
            }
            Err(e) => {
                self.history.push(ConsoleEntry {
                    command: trimmed.to_string(),
                    output: format!("Failed to run command: {}", e),
                    is_error: true,
                });
            }
        }
        if self.history.len() > 60 {
            let excess = self.history.len() - 60;
            self.history.drain(0..excess);
        }
        None
    }
}
