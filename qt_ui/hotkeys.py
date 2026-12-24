"""Configurable chorded hotkey engine for AgyFiles Qt6.

Supports:
- Comma-separated alternatives: ``"F3, Ctrl+X 3"``
- Multi-key chords: ``"Ctrl+X 3"``, ``"G G"``, ``"Y Y"``
- Special key names: ``Slash``, ``Space``, ``Delete``, ``Home``, ``End``, ``Tab``,
  ``Up``, ``Down``, ``Left``, ``Right``, ``F1``..``F12``, ``Shift+4``, etc.
"""

from __future__ import annotations

import time
from dataclasses import dataclass
from typing import Callable, Optional

from PyQt6.QtCore import Qt
from PyQt6.QtGui import QKeyEvent


DEFAULT_HOTKEYS: dict[str, str] = {
    "dual_pane": "F3, Ctrl+X 3",
    "switch_pane": "Ctrl+Tab",
    "mark_toggle": "Space",
    "select_all": "Ctrl+A",
    "copy_to_other": "C",
    "move_to_other": "M",
    "sync_to_other": "S",
    "run_calc": "R",
    "toggle_tail": "T",
    "yank_path": "Shift+Y",
    "toggle_exec": "X",
    "permissions": "P",
    "focus_filter": "Ctrl+F",
    "edit_path": "Ctrl+L",
    "toggle_preview": "F11",
    "toggle_console": "F4",
    "open_editor": "Ctrl+E",
    "open_glint": "Ctrl+G",
    "trash_delete": "Delete, D",
    "undo_delete": "Z, Ctrl+Z",
    "new_folder": "F10",
    "rename": "F2",
    "toggle_hidden": "Ctrl+H",
    "parent_dir": "Alt+Up",
    "refresh": "F5",
    "quit": "Ctrl+Q",
    "go_top": "Home, G G",
    "go_bottom": "End, Shift+G",
    "half_page_up": "Ctrl+U",
    "half_page_down": "Ctrl+D",
    "invert_selection": "V",
    "unmark_all": "U",
    "yank_files": "Y Y",
    "cut_files": "Shift+X",
    "paste_files": "Shift+P",
    "jump_search": "Slash",
    "next_match": "N",
    "prev_match": "Shift+N",
    "shell_cmd": "Shift+4",
    "quick_jump": "Ctrl+J",
    "dir_sizes": "Alt+Shift+S",
    "visual_select": "Shift+V",
    "compare_panes": "Alt+Shift+C",
}

HOTKEY_LABELS: dict[str, str] = {
    "dual_pane": "Toggle Dual Pane",
    "switch_pane": "Switch Active Pane",
    "mark_toggle": "Mark / Unmark Item",
    "select_all": "Select All",
    "copy_to_other": "Copy to Other Pane",
    "move_to_other": "Move to Other Pane",
    "sync_to_other": "Sync to Other Pane",
    "run_calc": "Run File / Calculation",
    "toggle_tail": "Toggle Tail -f",
    "yank_path": "Copy Path to Clipboard",
    "toggle_exec": "Toggle Executable (+x)",
    "permissions": "Permissions (chmod)",
    "focus_filter": "Focus Filter / Search",
    "edit_path": "Edit Path Bar",
    "toggle_preview": "Toggle Preview Pane",
    "toggle_console": "Toggle Console Pane",
    "open_editor": "Open in Editor",
    "open_glint": "Open in AgyDesk",
    "trash_delete": "Move to Trash / Delete",
    "undo_delete": "Undo Delete / Action",
    "new_folder": "New Folder",
    "rename": "Rename",
    "toggle_hidden": "Toggle Hidden Files",
    "parent_dir": "Parent Directory",
    "refresh": "Refresh",
    "quit": "Quit",
    "go_top": "Go to Top",
    "go_bottom": "Go to Bottom",
    "half_page_up": "Half Page Up",
    "half_page_down": "Half Page Down",
    "invert_selection": "Invert Selection",
    "unmark_all": "Unmark All",
    "yank_files": "Yank (Copy) Files",
    "cut_files": "Cut Files",
    "paste_files": "Paste Files",
    "jump_search": "Jump Search (/)",
    "next_match": "Next Search Match",
    "prev_match": "Previous Search Match",
    "shell_cmd": "Shell Command ($)",
    "quick_jump": "Quick Jump",
    "dir_sizes": "Calculate Directory Sizes",
    "visual_select": "Visual Select Mode",
    "compare_panes": "Compare Panes",
}


_KEY_NAME_MAP: dict[str, int] = {
    "space": int(Qt.Key.Key_Space),
    "slash": int(Qt.Key.Key_Slash),
    "/": int(Qt.Key.Key_Slash),
    "delete": int(Qt.Key.Key_Delete),
    "del": int(Qt.Key.Key_Delete),
    "home": int(Qt.Key.Key_Home),
    "end": int(Qt.Key.Key_End),
    "tab": int(Qt.Key.Key_Tab),
    "backtab": int(Qt.Key.Key_Backtab),
    "up": int(Qt.Key.Key_Up),
    "down": int(Qt.Key.Key_Down),
    "left": int(Qt.Key.Key_Left),
    "right": int(Qt.Key.Key_Right),
    "enter": int(Qt.Key.Key_Return),
    "return": int(Qt.Key.Key_Return),
    "esc": int(Qt.Key.Key_Escape),
    "escape": int(Qt.Key.Key_Escape),
    "backspace": int(Qt.Key.Key_Backspace),
    "pageup": int(Qt.Key.Key_PageUp),
    "pagedown": int(Qt.Key.Key_PageDown),
}
for _i in range(1, 13):
    _KEY_NAME_MAP[f"f{_i}"] = int(getattr(Qt.Key, f"Key_F{_i}"))
for _ch in "abcdefghijklmnopqrstuvwxyz0123456789":
    _KEY_NAME_MAP[_ch] = ord(_ch.upper())


@dataclass(frozen=True)
class KeyStroke:
    key: int
    ctrl: bool = False
    alt: bool = False
    shift: bool = False

    def has_non_shift_modifier(self) -> bool:
        return self.ctrl or self.alt or (Qt.Key.Key_F1 <= self.key <= Qt.Key.Key_F12)


def parse_key_stroke(token: str) -> Optional[KeyStroke]:
    parts = [p.strip() for p in token.strip().split("+") if p.strip()]
    if not parts:
        return None
    ctrl = False
    alt = False
    shift = False
    key_part = parts[-1].lower()
    for mod in parts[:-1]:
        m = mod.lower()
        if m in ("ctrl", "control"):
            ctrl = True
        elif m == "alt":
            alt = True
        elif m == "shift":
            shift = True
    key_code = _KEY_NAME_MAP.get(key_part)
    if key_code is None:
        return None
    return KeyStroke(key=key_code, ctrl=ctrl, alt=alt, shift=shift)


def parse_chord(chord_str: str) -> tuple[KeyStroke, ...]:
    tokens = [t for t in chord_str.strip().split() if t]
    strokes: list[KeyStroke] = []
    for tok in tokens:
        st = parse_key_stroke(tok)
        if st is None:
            return ()
        strokes.append(st)
    return tuple(strokes)


def event_to_stroke(event: QKeyEvent) -> Optional[KeyStroke]:
    key = int(event.key())
    if key in (
        int(Qt.Key.Key_Control),
        int(Qt.Key.Key_Shift),
        int(Qt.Key.Key_Alt),
        int(Qt.Key.Key_Meta),
    ):
        return None
    mods = event.modifiers()
    ctrl = bool(mods & Qt.KeyboardModifier.ControlModifier)
    alt = bool(mods & Qt.KeyboardModifier.AltModifier)
    shift = bool(mods & Qt.KeyboardModifier.ShiftModifier)
    # Normalize Backtab -> Tab + Shift
    if key == int(Qt.Key.Key_Backtab):
        key = int(Qt.Key.Key_Tab)
        shift = True
    # Normalize Shift+4 when Qt reports '$'
    if key == ord("$"):
        key = ord("4")
        shift = True
    return KeyStroke(key=key, ctrl=ctrl, alt=alt, shift=shift)


class HotkeyEngine:
    """Matches QKeyEvents against configured chorded hotkeys."""

    CHORD_TIMEOUT_SECS = 1.2

    def __init__(self, bindings: Optional[dict[str, str]] = None) -> None:
        self._bindings: dict[str, str] = dict(DEFAULT_HOTKEYS)
        if bindings:
            self._bindings.update(bindings)
        self._chords: list[tuple[tuple[KeyStroke, ...], str]] = []
        self._pending: list[KeyStroke] = []
        self._pending_time: float = 0.0
        self._rebuild()

    def update_bindings(self, bindings: dict[str, str]) -> None:
        self._bindings = dict(DEFAULT_HOTKEYS)
        self._bindings.update(bindings)
        self._rebuild()

    def _rebuild(self) -> None:
        self._chords.clear()
        for action, spec in self._bindings.items():
            for alt in spec.split(","):
                chord = parse_chord(alt)
                if chord:
                    self._chords.append((chord, action))
        # Longest chords first so "Y Y" takes precedence when pending
        self._chords.sort(key=lambda item: len(item[0]), reverse=True)

    def clear_pending(self) -> None:
        self._pending.clear()

    def pending_text(self) -> str:
        if not self._pending:
            return ""
        return " ".join(
            ("Ctrl+" if s.ctrl else "")
            + ("Alt+" if s.alt else "")
            + ("Shift+" if s.shift else "")
            + chr(s.key) if 32 <= s.key <= 126 else f"K{s.key}"
            for s in self._pending
        )

    def handle_event(
        self,
        event: QKeyEvent,
        *,
        in_text_input: bool = False,
    ) -> Optional[str]:
        stroke = event_to_stroke(event)
        if stroke is None:
            return None
        if in_text_input and not stroke.has_non_shift_modifier():
            return None

        now = time.monotonic()
        if self._pending and (now - self._pending_time) > self.CHORD_TIMEOUT_SECS:
            self._pending.clear()

        seq = tuple(self._pending) + (stroke,)

        # Check if any chord starts with `seq` (and is longer than `seq`)
        has_prefix = any(
            len(chord) > len(seq) and chord[: len(seq)] == seq
            for chord, _ in self._chords
        )
        exact_action: Optional[str] = None
        for chord, action in self._chords:
            if chord == seq:
                exact_action = action
                break

        if has_prefix and exact_action is None:
            self._pending = list(seq)
            self._pending_time = now
            return None

        if exact_action is not None:
            self._pending.clear()
            return exact_action

        # If we had a pending prefix that didn't match, retry with just the new stroke
        if self._pending:
            self._pending.clear()
            return self.handle_event(event, in_text_input=in_text_input)

        return None
