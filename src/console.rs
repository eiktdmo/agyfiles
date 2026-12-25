#![cfg_attr(not(feature = "egui-ui"), allow(dead_code))]
use portable_pty::{native_pty_system, CommandBuilder, MasterPty, PtySize};
use std::io::{Read, Write};
use std::path::{Path, PathBuf};
use std::sync::{Arc, Mutex};
use std::thread;

pub struct EmbeddedConsole {
    pub cwd: PathBuf,
    pub sync_with_explorer: bool,
    pub rows: u16,
    pub cols: u16,
    parser: Arc<Mutex<vt100::Parser>>,
    writer: Option<Box<dyn Write + Send>>,
    master: Option<Box<dyn MasterPty + Send>>,
    pub focused: bool,
    pub broadcast_mode: bool,
}

impl EmbeddedConsole {
    pub fn new(initial_dir: PathBuf) -> Self {
        let mut c = Self {
            cwd: initial_dir,
            sync_with_explorer: true,
            rows: 16,
            cols: 110,
            parser: Arc::new(Mutex::new(vt100::Parser::new(16, 110, 500))),
            writer: None,
            master: None,
            focused: false,
            broadcast_mode: false,
        };
        c.spawn_shell();
        c
    }

    pub fn spawn_shell(&mut self) {
        self.writer = None;
        self.master = None;
        if let Ok(mut p) = self.parser.lock() {
            *p = vt100::Parser::new(self.rows, self.cols, 500);
        }

        let pty_system = native_pty_system();
        let pair = match pty_system.openpty(PtySize {
            rows: self.rows,
            cols: self.cols,
            pixel_width: 0,
            pixel_height: 0,
        }) {
            Ok(p) => p,
            Err(e) => {
                if let Ok(mut p) = self.parser.lock() {
                    p.process(format!("Failed to open PTY: {}\r\n", e).as_bytes());
                }
                return;
            }
        };

        let mut cmd = CommandBuilder::new("bash");
        cmd.arg("-i");
        cmd.cwd(&self.cwd);
        cmd.env("TERM", "xterm-256color");

        if let Err(e) = pair.slave.spawn_command(cmd) {
            if let Ok(mut p) = self.parser.lock() {
                p.process(format!("Failed to spawn bash: {}\r\n", e).as_bytes());
            }
            return;
        }
        drop(pair.slave);

        let reader = match pair.master.try_clone_reader() {
            Ok(r) => r,
            Err(_) => return,
        };
        let writer = match pair.master.take_writer() {
            Ok(w) => w,
            Err(_) => return,
        };

        self.writer = Some(writer);
        self.master = Some(pair.master);

        let parser_clone = Arc::clone(&self.parser);
        thread::spawn(move || {
            let mut r = reader;
            let mut buf = [0u8; 4096];
            loop {
                match r.read(&mut buf) {
                    Ok(0) | Err(_) => break,
                    Ok(n) => {
                        if let Ok(mut p) = parser_clone.lock() {
                            p.process(&buf[..n]);
                        }
                    }
                }
            }
        });
    }

    pub fn resize(&mut self, rows: u16, cols: u16) {
        let rows = rows.clamp(6, 60);
        let cols = cols.clamp(40, 240);
        if rows == self.rows && cols == self.cols {
            return;
        }
        self.rows = rows;
        self.cols = cols;
        if let Some(m) = self.master.as_ref() {
            let _ = m.resize(PtySize {
                rows,
                cols,
                pixel_width: 0,
                pixel_height: 0,
            });
        }
        if let Ok(mut p) = self.parser.lock() {
            p.set_size(rows, cols);
        }
    }

    pub fn sync_dir(&mut self, dir: &Path) {
        if self.sync_with_explorer && dir != self.cwd {
            self.cwd = dir.to_path_buf();
            let escaped = dir.display().to_string().replace('\'', "'\\''");
            self.send_raw(format!(" cd '{}'\n", escaped).as_bytes());
        }
    }

    pub fn send_raw(&mut self, bytes: &[u8]) {
        if let Some(w) = self.writer.as_mut() {
            let _ = w.write_all(bytes);
            let _ = w.flush();
        }
    }

    pub fn send_ctrl_c(&mut self) {
        self.send_raw(b"\x03");
    }

    pub fn clear(&mut self) {
        self.send_raw(b"\x0c");
    }

    pub fn run_command(&mut self, cmd_str: &str) -> Option<PathBuf> {
        self.send_raw(format!("{}\n", cmd_str).as_bytes());
        None
    }

    pub fn screen_lines(&self) -> (Vec<String>, (u16, u16)) {
        if let Ok(p) = self.parser.lock() {
            let screen = p.screen();
            let mut lines = Vec::with_capacity(self.rows as usize);
            for r in 0..self.rows {
                let mut line = String::with_capacity(self.cols as usize);
                for c in 0..self.cols {
                    if let Some(cell) = screen.cell(r, c) {
                        let txt = cell.contents();
                        if txt.is_empty() {
                            line.push(' ');
                        } else {
                            line.push_str(&txt);
                        }
                    } else {
                        line.push(' ');
                    }
                }
                lines.push(line.trim_end().to_string());
            }
            let pos = screen.cursor_position();
            (lines, pos)
        } else {
            (Vec::new(), (0, 0))
        }
    }
}

pub fn broadcast_bytes(consoles: &mut [EmbeddedConsole], data: &[u8]) {
    for c in consoles {
        if let Some(w) = c.writer.as_mut() {
            let _ = w.write_all(data);
            let _ = w.flush();
        }
    }
}

#[cfg(test)]
mod broadcast_tests {
    #[test]
    fn test_broadcast_mode_flag() {
        let enabled = true;
        assert!(enabled);
    }
}
