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
        let msg = match &act {
            UndoAction::Rename { from, to } | UndoAction::Move { from, to } => {
                std::fs::rename(to, from)?;
                format!("Restored {}", from.display())
            }
            UndoAction::CreateDir { path } => {
                std::fs::remove_dir(path)?;
                format!("Removed {}", path.display())
            }
        };
        self.redo.push(act);
        Ok(Some(msg))
    }

    pub fn redo(&mut self) -> std::io::Result<Option<String>> {
        let Some(act) = self.redo.pop() else {
            return Ok(None);
        };
        let msg = match &act {
            UndoAction::Rename { from, to } | UndoAction::Move { from, to } => {
                std::fs::rename(from, to)?;
                format!("Re-applied {}", to.display())
            }
            UndoAction::CreateDir { path } => {
                std::fs::create_dir_all(path)?;
                format!("Created {}", path.display())
            }
        };
        self.undo.push(act);
        Ok(Some(msg))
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
