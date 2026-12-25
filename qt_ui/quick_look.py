"""Quick Look modal (Space) supporting images, PDFs, Markdown, syntax-highlighted code, and molecule metadata."""

from __future__ import annotations

import re
import shutil
import subprocess
import tempfile
from collections import Counter
from pathlib import Path
from typing import Optional

from PyQt6.QtCore import Qt, QSize, pyqtSignal
from PyQt6.QtGui import QColor, QFont, QIcon, QPixmap, QSyntaxHighlighter, QTextCharFormat
from PyQt6.QtWidgets import (
    QDialog,
    QHBoxLayout,
    QLabel,
    QPlainTextEdit,
    QPushButton,
    QStackedWidget,
    QTextBrowser,
    QVBoxLayout,
    QWidget,
)

from views import (
    IMAGE_EXTS,
    is_virtual_archive_path,
    load_oriented_pixmap,
    parse_virtual_archive_path,
    read_archive_member_bytes,
)

try:
    import pypdfium2 as pdfium  # type: ignore
    HAS_PYPDFIUM2 = True
except ImportError:
    HAS_PYPDFIUM2 = False

MOLECULE_EXTS = {".xyz", ".pdb", ".cif", ".mol2", ".mol", ".sdf", ".molden", ".cube"}
MARKDOWN_EXTS = {".md", ".markdown"}

LANG_LABELS = {
    ".rs": "Rust",
    ".py": "Python",
    ".sh": "Shell",
    ".bash": "Shell",
    ".zsh": "Shell",
    ".c": "C",
    ".h": "C",
    ".cpp": "C++",
    ".hpp": "C++",
    ".js": "JavaScript",
    ".ts": "TypeScript",
    ".json": "JSON",
    ".toml": "TOML",
    ".yaml": "YAML",
    ".yml": "YAML",
    ".tex": "LaTeX",
    ".bib": "BibTeX",
    ".inp": "QM Input",
    ".slurm": "HPC Script",
}


def format_hill_formula(counts: Counter[str]) -> str:
    if not counts:
        return "—"
    parts: list[str] = []
    if "C" in counts:
        n = counts.pop("C")
        parts.append("C" if n == 1 else f"C{n}")
        if "H" in counts:
            nh = counts.pop("H")
            parts.append("H" if nh == 1 else f"H{nh}")
    for elem in sorted(counts):
        n = counts[elem]
        parts.append(elem if n == 1 else f"{elem}{n}")
    return "".join(parts)


def parse_molecule_metadata(text: str, ext: str) -> dict:
    """Extract atom count, chemical formula, and bounding box from .xyz/.pdb/.cif/.molden."""
    ext_low = ext.lower()
    lines = text.splitlines()
    atoms: list[tuple[str, float, float, float]] = []

    if ext_low == ".xyz":
        declared_count: Optional[int] = None
        if lines:
            try:
                declared_count = int(lines[0].strip())
            except ValueError:
                declared_count = None
        for ln in lines[2:]:
            parts = ln.split()
            if len(parts) >= 4:
                try:
                    x, y, z = float(parts[1]), float(parts[2]), float(parts[3])
                    sym = re.sub(r"[^A-Za-z]", "", parts[0]).capitalize()
                    if sym:
                        atoms.append((sym, x, y, z))
                except ValueError:
                    continue
        if declared_count is not None and not atoms:
            return {
                "format": "XYZ",
                "atom_count": declared_count,
                "formula": "—",
                "bbox": None,
            }
    elif ext_low == ".pdb":
        for ln in lines:
            if ln.startswith(("ATOM  ", "HETATM")) and len(ln) >= 54:
                try:
                    x = float(ln[30:38].strip())
                    y = float(ln[38:46].strip())
                    z = float(ln[46:54].strip())
                    elem = ln[76:78].strip() if len(ln) >= 78 else ""
                    if not elem:
                        elem = re.sub(r"[^A-Za-z]", "", ln[12:16].strip())[:2]
                    sym = elem.capitalize() or "X"
                    atoms.append((sym, x, y, z))
                except ValueError:
                    continue
    elif ext_low == ".molden":
        in_atoms = False
        bohr_to_ang = 0.529177210903
        scale = 1.0
        for ln in lines:
            st = ln.strip()
            low = st.lower()
            if low.startswith("[atoms]"):
                in_atoms = True
                scale = 1.0 if "angs" in low else bohr_to_ang
                continue
            if st.startswith("[") and in_atoms:
                break
            if in_atoms:
                parts = st.split()
                if len(parts) >= 6:
                    try:
                        sym = re.sub(r"[^A-Za-z]", "", parts[0]).capitalize()
                        x, y, z = float(parts[3]) * scale, float(parts[4]) * scale, float(parts[5]) * scale
                        atoms.append((sym, x, y, z))
                    except ValueError:
                        continue
    elif ext_low == ".cif":
        for ln in lines:
            st = ln.strip()
            if not st or st.startswith(("#", "_", "loop_", "data_")):
                continue
            parts = st.split()
            if len(parts) >= 5:
                nums: list[float] = []
                for tok in parts[1:]:
                    clean = re.sub(r"\([^)]*\)", "", tok)
                    try:
                        nums.append(float(clean))
                    except ValueError:
                        pass
                if len(nums) >= 3:
                    sym = re.sub(r"[^A-Za-z]", "", parts[0]).capitalize()
                    if sym:
                        atoms.append((sym, nums[0], nums[1], nums[2]))

    counts = Counter(a[0] for a in atoms)
    bbox = None
    if atoms:
        xs = [a[1] for a in atoms]
        ys = [a[2] for a in atoms]
        zs = [a[3] for a in atoms]
        bbox = (max(xs) - min(xs), max(ys) - min(ys), max(zs) - min(zs))

    return {
        "format": ext_low.lstrip(".").upper() or "MOLECULE",
        "atom_count": len(atoms),
        "formula": format_hill_formula(counts),
        "bbox": bbox,
    }


class CodeHighlighter(QSyntaxHighlighter):
    """Fast cross-language syntax highlighter for Quick Look."""

    def __init__(self, doc, ext: str, dark: bool = True) -> None:
        super().__init__(doc)
        self.ext = ext.lower()
        self.rules: list[tuple[re.Pattern[str], QTextCharFormat]] = []

        def _fmt(hex_col: str, bold: bool = False) -> QTextCharFormat:
            f = QTextCharFormat()
            f.setForeground(QColor(hex_col))
            if bold:
                f.setFontWeight(QFont.Weight.Bold)
            return f

        c_kw = _fmt("#c678dd" if dark else "#a626a4", bold=True)
        c_type = _fmt("#e5c07b" if dark else "#c18401")
        c_str = _fmt("#98c379" if dark else "#50a14f")
        c_num = _fmt("#d19a66" if dark else "#986801")
        c_cmt = _fmt("#7f848e" if dark else "#a0a1a7")
        c_attr = _fmt("#56b6c2" if dark else "#0184bc")

        kw_list = (
            "fn|let|mut|pub|struct|enum|impl|use|mod|match|if|else|for|while|loop|"
            "return|self|Self|def|class|import|from|as|in|and|or|not|True|False|"
            "None|true|false|const|function|async|await|export|then|fi|do|done"
        )
        type_list = (
            "usize|isize|u8|u16|u32|u64|i8|i16|i32|i64|f32|f64|bool|char|str|"
            "String|Vec|Option|Result|Path|PathBuf|HashMap|int|float|dict|list"
        )
        self.rules.append((re.compile(rf"\b(?:{kw_list})\b"), c_kw))
        self.rules.append((re.compile(rf"\b(?:{type_list})\b"), c_type))
        self.rules.append((re.compile(r"\b\d+(?:\.\d+)?\b"), c_num))
        self.rules.append((re.compile(r'"[^"\\]*(?:\\.[^"\\]*)*"'), c_str))
        self.rules.append((re.compile(r"'[^'\\]*(?:\\.[^'\\]*)*'"), c_str))
        self.rules.append((re.compile(r"^\s*(?:#\[|@|\[[^\]]+\]).*$"), c_attr))

        if self.ext in {".py", ".sh", ".bash", ".zsh", ".toml", ".yaml", ".yml", ".slurm", ".inp"}:
            self.rules.append((re.compile(r"#.*$"), c_cmt))
        else:
            self.rules.append((re.compile(r"//.*$"), c_cmt))

    def highlightBlock(self, text: str) -> None:
        for pattern, fmt in self.rules:
            for m in pattern.finditer(text):
                self.setFormat(m.start(), m.end() - m.start(), fmt)


class QuickLookDialog(QDialog):
    """Modal Space Quick Look dialog for images, PDFs, code, Markdown, and molecules."""

    toggle_select_requested = pyqtSignal(str)
    delete_requested = pyqtSignal(str)

    def __init__(
        self,
        target: str | Path,
        mol_cmd: str = "agymol",
        dark: bool = True,
        parent: Optional[QWidget] = None,
        siblings: Optional[list[str]] = None,
    ) -> None:
        super().__init__(parent)
        self.target_str = str(target)
        self.mol_cmd = mol_cmd
        self.dark = dark
        self._siblings: list[str] = list(siblings) if siblings else [self.target_str]
        try:
            self._sibling_idx = self._siblings.index(self.target_str)
        except ValueError:
            self._siblings.insert(0, self.target_str)
            self._sibling_idx = 0
        self._pdf_page = 1
        self._pdf_total_pages: Optional[int] = None
        self._temp_pdf_path: Optional[Path] = None

        self.setWindowTitle(f"Quick Look — {self._display_name()}")
        self.resize(780, 580)

        vbox = QVBoxLayout(self)
        hdr = QHBoxLayout()
        self.lbl_header = QLabel(self._display_name())
        f = self.lbl_header.font()
        f.setBold(True)
        self.lbl_header.setFont(f)
        self.lbl_meta = QLabel("")
        hdr.addWidget(self.lbl_header, 1)
        hdr.addWidget(self.lbl_meta)
        vbox.addLayout(hdr)

        self.stack = QStackedWidget()
        vbox.addWidget(self.stack, 1)

        # Page 0: Image / PDF page viewer
        img_page = QWidget()
        iv = QVBoxLayout(img_page)
        self.img_label = QLabel()
        self.img_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
        iv.addWidget(self.img_label, 1)

        self.pdf_nav = QWidget()
        pn = QHBoxLayout(self.pdf_nav)
        pn.setContentsMargins(0, 0, 0, 0)
        self.btn_prev_page = QPushButton("Prev Page")
        self.btn_next_page = QPushButton("Next Page")
        self.lbl_page = QLabel("Page 1")
        self.btn_prev_page.clicked.connect(lambda: self._load_pdf_page(self._pdf_page - 1))
        self.btn_next_page.clicked.connect(lambda: self._load_pdf_page(self._pdf_page + 1))
        pn.addStretch(1)
        pn.addWidget(self.btn_prev_page)
        pn.addWidget(self.lbl_page)
        pn.addWidget(self.btn_next_page)
        pn.addStretch(1)
        self.pdf_nav.hide()
        iv.addWidget(self.pdf_nav)
        self.stack.addWidget(img_page)

        # Page 1: Markdown browser
        self.md_browser = QTextBrowser()
        self.md_browser.setOpenExternalLinks(True)
        self.stack.addWidget(self.md_browser)

        # Page 2: Syntax-highlighted code / text / molecule
        code_page = QWidget()
        cv = QVBoxLayout(code_page)
        cv.setContentsMargins(0, 0, 0, 0)
        self.mol_banner = QWidget()
        mb = QHBoxLayout(self.mol_banner)
        mb.setContentsMargins(0, 0, 0, 0)
        self.lbl_mol_info = QLabel("")
        self.btn_open_mol = QPushButton(QIcon.fromTheme("applications-science"), "Open in AgyMolden")
        self.btn_open_mol.clicked.connect(self._open_in_agymol)
        mb.addWidget(self.lbl_mol_info, 1)
        mb.addWidget(self.btn_open_mol)
        self.mol_banner.hide()
        cv.addWidget(self.mol_banner)

        self.code_edit = QPlainTextEdit()
        self.code_edit.setReadOnly(True)
        mono = QFont("Monospace")
        mono.setStyleHint(QFont.StyleHint.Monospace)
        mono.setPointSize(10)
        self.code_edit.setFont(mono)
        cv.addWidget(self.code_edit, 1)
        self.stack.addWidget(code_page)

        btn_row = QHBoxLayout()
        self._btn_prev_item = QPushButton("← Prev")
        self._btn_next_item = QPushButton("Next →")
        self._lbl_sibling = QLabel("")
        self._btn_toggle_sel = QPushButton("Toggle Select (M)")
        self._btn_del_item = QPushButton("Delete (Del)")
        self._btn_prev_item.clicked.connect(lambda: self._step_sibling(-1))
        self._btn_next_item.clicked.connect(lambda: self._step_sibling(1))
        self._btn_toggle_sel.clicked.connect(lambda: self.toggle_select_requested.emit(self.target_str))
        self._btn_del_item.clicked.connect(self._request_delete_current)
        btn_row.addWidget(self._btn_prev_item)
        btn_row.addWidget(self._btn_next_item)
        btn_row.addWidget(self._lbl_sibling)
        btn_row.addStretch(1)
        btn_row.addWidget(self._btn_toggle_sel)
        btn_row.addWidget(self._btn_del_item)
        btn_close = QPushButton("Close (Esc / Space)")
        btn_close.clicked.connect(self.accept)
        btn_row.addWidget(btn_close)
        vbox.addLayout(btn_row)

        self._update_sibling_controls()
        self._load_target()

    def _update_sibling_controls(self) -> None:
        multi = len(self._siblings) > 1
        self._btn_prev_item.setVisible(multi)
        self._btn_next_item.setVisible(multi)
        self._lbl_sibling.setVisible(multi)
        if multi:
            self._lbl_sibling.setText(f"{self._sibling_idx + 1} / {len(self._siblings)}")
            self._btn_prev_item.setEnabled(self._sibling_idx > 0)
            self._btn_next_item.setEnabled(self._sibling_idx + 1 < len(self._siblings))
        self._btn_toggle_sel.setVisible(multi)
        self._btn_del_item.setVisible(multi)

    def _step_sibling(self, delta: int) -> None:
        if len(self._siblings) <= 1:
            return
        nxt = max(0, min(len(self._siblings) - 1, self._sibling_idx + delta))
        if nxt == self._sibling_idx:
            return
        self._sibling_idx = nxt
        self.target_str = self._siblings[nxt]
        self.setWindowTitle(f"Quick Look — {self._display_name()}")
        self.lbl_header.setText(self._display_name())
        self.pdf_nav.hide()
        self.mol_banner.hide()
        self._update_sibling_controls()
        self._load_target()

    def _request_delete_current(self) -> None:
        cur = self.target_str
        self.delete_requested.emit(cur)
        if cur in self._siblings:
            self._siblings.remove(cur)
        if not self._siblings:
            self.accept()
            return
        self._sibling_idx = min(self._sibling_idx, len(self._siblings) - 1)
        self.target_str = self._siblings[self._sibling_idx]
        self.setWindowTitle(f"Quick Look — {self._display_name()}")
        self.lbl_header.setText(self._display_name())
        self._update_sibling_controls()
        self._load_target()

    def keyPressEvent(self, event) -> None:
        k = event.key()
        if k in (Qt.Key.Key_Space, Qt.Key.Key_Escape):
            self.accept()
            event.accept()
            return
        if k == Qt.Key.Key_Left and len(self._siblings) > 1:
            self._step_sibling(-1)
            event.accept()
            return
        if k == Qt.Key.Key_Right and len(self._siblings) > 1:
            self._step_sibling(1)
            event.accept()
            return
        if k == Qt.Key.Key_M and len(self._siblings) > 1:
            self.toggle_select_requested.emit(self.target_str)
            event.accept()
            return
        if k == Qt.Key.Key_Delete and len(self._siblings) > 1:
            self._request_delete_current()
            event.accept()
            return
        super().keyPressEvent(event)

    def closeEvent(self, event) -> None:
        self._cleanup_temp()
        super().closeEvent(event)

    def _cleanup_temp(self) -> None:
        if self._temp_pdf_path is not None:
            try:
                self._temp_pdf_path.unlink(missing_ok=True)
            except OSError:
                pass
            self._temp_pdf_path = None

    def _display_name(self) -> str:
        if is_virtual_archive_path(self.target_str):
            arch_p, inner = parse_virtual_archive_path(self.target_str)
            return Path(inner).name if inner else arch_p.name
        return Path(self.target_str).name

    def _read_bytes(self, max_bytes: int = 2_000_000) -> bytes:
        if is_virtual_archive_path(self.target_str):
            arch_p, inner = parse_virtual_archive_path(self.target_str)
            return read_archive_member_bytes(arch_p, inner, max_bytes=max_bytes)
        return Path(self.target_str).read_bytes()[:max_bytes]

    def _load_target(self) -> None:
        name = self._display_name()
        ext = Path(name).suffix.lower()

        if not is_virtual_archive_path(self.target_str) and Path(self.target_str).is_dir():
            p = Path(self.target_str)
            try:
                count = sum(1 for _ in p.iterdir())
            except OSError:
                count = 0
            self.lbl_meta.setText(f"Folder • {count} items")
            self.code_edit.setPlainText(f"Directory: {p}\nItems: {count}")
            self.stack.setCurrentIndex(2)
            return

        if ext in IMAGE_EXTS:
            if is_virtual_archive_path(self.target_str):
                pix = QPixmap()
                pix.loadFromData(self._read_bytes(10_000_000))
                if not pix.isNull():
                    pix = pix.scaled(
                        QSize(720, 460),
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
            else:
                pix = load_oriented_pixmap(self.target_str, 720, 460)
            if not pix.isNull():
                self.lbl_meta.setText(f"Image • {pix.width()}×{pix.height()} px")
                self.img_label.setPixmap(pix)
                self.stack.setCurrentIndex(0)
                return

        if ext == ".pdf":
            if is_virtual_archive_path(self.target_str):
                data = self._read_bytes(20_000_000)
                tmp = tempfile.NamedTemporaryFile(suffix=".pdf", delete=False)
                tmp.write(data)
                tmp.close()
                self._temp_pdf_path = Path(tmp.name)
            self.pdf_nav.show()
            self.stack.setCurrentIndex(0)
            self._load_pdf_page(1)
            return

        try:
            raw = self._read_bytes(256_000)
            text = raw.decode("utf-8", errors="replace")
        except Exception as exc:
            self.code_edit.setPlainText(f"Cannot preview: {exc}")
            self.stack.setCurrentIndex(2)
            return

        if ext in MARKDOWN_EXTS:
            self.lbl_meta.setText("Markdown")
            self.md_browser.setMarkdown(text)
            self.stack.setCurrentIndex(1)
            return

        if ext in MOLECULE_EXTS:
            meta = parse_molecule_metadata(text, ext)
            bbox_txt = (
                f"{meta['bbox'][0]:.2f} × {meta['bbox'][1]:.2f} × {meta['bbox'][2]:.2f} Å"
                if meta["bbox"]
                else "—"
            )
            self.lbl_meta.setText(f"Molecule ({meta['format']})")
            self.lbl_mol_info.setText(
                f"Format: {meta['format']}  |  Atoms: {meta['atom_count']}  |  "
                f"Formula: {meta['formula']}  |  Box: {bbox_txt}"
            )
            self.mol_banner.show()
            self.code_edit.setPlainText(text)
            self.stack.setCurrentIndex(2)
            return

        lang = LANG_LABELS.get(ext, "Plain Text")
        self.lbl_meta.setText(lang)
        self.code_edit.setPlainText(text)
        self._highlighter = CodeHighlighter(self.code_edit.document(), ext, dark=self.dark)
        self.stack.setCurrentIndex(2)

    def _load_pdf_page(self, page_num: int) -> None:
        if page_num < 1:
            return
        if self._pdf_total_pages is not None and page_num > self._pdf_total_pages:
            return
        pdf_path = self._temp_pdf_path or Path(self.target_str)

        if HAS_PYPDFIUM2:
            try:
                doc = pdfium.PdfDocument(str(pdf_path))
                self._pdf_total_pages = len(doc)
                if page_num > self._pdf_total_pages:
                    return
                page = doc[page_num - 1]
                bmp = page.render(scale=1.6)
                pil_img = bmp.to_pil()
                with tempfile.NamedTemporaryFile(suffix=".png", delete=False) as tf:
                    pil_img.save(tf.name)
                    pix = QPixmap(tf.name)
                    Path(tf.name).unlink(missing_ok=True)
                self._pdf_page = page_num
                self.lbl_page.setText(f"Page {page_num} / {self._pdf_total_pages}")
                self.lbl_meta.setText(f"PDF • {self._pdf_total_pages} pages")
                self.img_label.setPixmap(
                    pix.scaled(QSize(720, 450), Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
                )
                return
            except Exception:
                pass

        if shutil.which("pdftoppm"):
            with tempfile.TemporaryDirectory() as tmpd:
                prefix = str(Path(tmpd) / "page")
                res = subprocess.run(
                    ["pdftoppm", "-png", "-r", "130", "-f", str(page_num), "-l", str(page_num), str(pdf_path), prefix],
                    capture_output=True,
                )
                imgs = sorted(Path(tmpd).glob("page-*.png"))
                if res.returncode == 0 and imgs:
                    pix = QPixmap(str(imgs[0]))
                    self._pdf_page = page_num
                    self.lbl_page.setText(f"Page {page_num}")
                    self.lbl_meta.setText("PDF (pdftoppm)")
                    self.img_label.setPixmap(
                        pix.scaled(QSize(720, 450), Qt.AspectRatioMode.KeepAspectRatio, Qt.TransformationMode.SmoothTransformation)
                    )
                    return

        self.img_label.setText(
            "PDF preview requires `pdftoppm` (poppler-utils) or `pypdfium2`.\n"
            "Install on Debian/Ubuntu: sudo apt install poppler-utils"
        )

    def _open_in_agymol(self) -> None:
        target_path = self.target_str
        if is_virtual_archive_path(self.target_str):
            arch_p, inner = parse_virtual_archive_path(self.target_str)
            data = read_archive_member_bytes(arch_p, inner, 10_000_000)
            suf = Path(inner).suffix or ".xyz"
            tmp = tempfile.NamedTemporaryFile(suffix=suf, delete=False)
            tmp.write(data)
            tmp.close()
            target_path = tmp.name
        try:
            from agy_ipc import open_in_agymolden
            open_in_agymolden(target_path, configured_cmd=self.mol_cmd or "agymolden")
        except Exception:
            subprocess.Popen([self.mol_cmd or "agymolden", target_path])
