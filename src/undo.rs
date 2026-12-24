use std::path::PathBuf;

#[derive(Debug, Clone)]
pub enum UndoAction {
    Rename { from: PathBuf, to: PathBuf },
    Move { from: PathBuf, to: PathBuf },
    CreateDir { path: PathBuf },
}

#[derive(Debug, Default)]
pub struct UndoStack {
    undo: Vec<UndoAction>,
    redo: Vec<UndoAction>,
}

impl UndoStack {
    pub fn push(&mut self, action: UndoAction) {
        self.undo.push(action);
        if self.undo.len() > 64 {
            self.undo.remove(0);
        }
        self.redo.clear();
    }

    pub fn undo(&mut self) -> std::io::Result<Option<String>> {
        let Some(act) = self.undo.pop() else {
            return Ok(None);
        };
        let res = match &act {
            UndoAction::Rename { from, to } | UndoAction::Move { from, to } => {
                if std::fs::symlink_metadata(from).is_ok() {
                    Err(std::io::Error::new(
                        std::io::ErrorKind::AlreadyExists,
                        format!("Destination already exists: {}", from.display()),
                    ))
                } else {
                    std::fs::rename(to, from).map(|()| format!("Restored {}", from.display()))
                }
            }
            UndoAction::CreateDir { path } => {
                std::fs::remove_dir(path).map(|()| format!("Removed {}", path.display()))
            }
        };
        match res {
            Ok(msg) => {
                self.redo.push(act);
                Ok(Some(msg))
            }
            Err(e) => {
                self.undo.push(act);
                Err(e)
            }
        }
    }

    pub fn redo(&mut self) -> std::io::Result<Option<String>> {
        let Some(act) = self.redo.pop() else {
            return Ok(None);
        };
        let res = match &act {
            UndoAction::Rename { from, to } | UndoAction::Move { from, to } => {
                if std::fs::symlink_metadata(to).is_ok() {
                    Err(std::io::Error::new(
                        std::io::ErrorKind::AlreadyExists,
                        format!("Destination already exists: {}", to.display()),
                    ))
                } else {
                    std::fs::rename(from, to).map(|()| format!("Re-applied {}", to.display()))
                }
            }
            UndoAction::CreateDir { path } => {
                std::fs::create_dir_all(path).map(|()| format!("Created {}", path.display()))
            }
        };
        match res {
            Ok(msg) => {
                self.undo.push(act);
                Ok(Some(msg))
            }
            Err(e) => {
                self.redo.push(act);
                Err(e)
            }
        }
    }
}

#[cfg(test)]
mod tests {
    use super::*;
    use std::fs;

    #[test]
    fn test_undo_redo_rename() {
        let tmp = std::env::temp_dir().join("agyfiles_undo_test");
        let _ = fs::remove_dir_all(&tmp);
        fs::create_dir_all(&tmp).unwrap();
        let a = tmp.join("a.txt");
        let b = tmp.join("b.txt");
        fs::write(&a, b"data").unwrap();
        fs::rename(&a, &b).unwrap();

        let mut stack = UndoStack::default();
        stack.push(UndoAction::Rename { from: a.clone(), to: b.clone() });
        assert!(stack.undo().unwrap().is_some());
        assert!(a.exists() && !b.exists());
        assert!(stack.redo().unwrap().is_some());
        assert!(!a.exists() && b.exists());
        let _ = fs::remove_dir_all(&tmp);
    }
}
