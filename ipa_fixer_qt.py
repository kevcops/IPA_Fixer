#!/usr/bin/env python3
# ipa_fixer_qt.py
#
# Drag & drop cropper for images (and ZIPs/folders) using PySide6.
# - Drop files/folders/ZIPs onto the big drop zone
# - Set top and bottom crop heights
# - Optional: zip the outputs
# - Progress bar + live log
#
# Dependencies: PySide6, Pillow

import sys
import shutil
import tempfile
from zipfile import ZipFile, ZIP_DEFLATED
from pathlib import Path
from typing import List, Tuple

from PIL import Image, UnidentifiedImageError

from PySide6.QtCore import Qt, QObject, QThread, Signal
from PySide6.QtWidgets import (
    QApplication, QWidget, QMainWindow, QFileDialog, QVBoxLayout, QHBoxLayout,
    QLabel, QLineEdit, QPushButton, QProgressBar, QTextEdit, QCheckBox,
    QSlider, QSpinBox, QGroupBox, QMessageBox
)

IMAGE_EXTS = {'.jpg', '.jpeg', '.png', '.bmp', '.tiff', '.tif'}

def is_image(path: Path) -> bool:
    return path.suffix.lower() in IMAGE_EXTS

def gather_inputs(items: List[Path]) -> Tuple[List[Path], Path | None]:
    """
    Expand dropped items (zip, folder, files) into a flat list of image Paths.
    Returns (image_paths, temp_extract_dir_or_None).
    """
    tmp_dir = None
    all_images: List[Path] = []

    def add_from_dir(d: Path):
        for p in d.rglob('*'):
            if p.is_file() and is_image(p):
                all_images.append(p)

    for p in items:
        if not p.exists():
            continue
        if p.is_dir():
            add_from_dir(p)
        elif p.is_file():
            if p.suffix.lower() == '.zip':
                if tmp_dir is None:
                    tmp_dir = Path(tempfile.mkdtemp(prefix="ipa_fixer_extract_"))
                with ZipFile(p, 'r') as zf:
                    zf.extractall(tmp_dir)
                add_from_dir(tmp_dir)
            elif is_image(p):
                all_images.append(p)

    return all_images, tmp_dir

def safe_open_image(path: Path):
    try:
        img = Image.open(path)
        img.load()
        return img
    except (UnidentifiedImageError, OSError):
        return None

def crop_image(img: Image.Image, top_crop_height: int, bottom_crop_height: int) -> Image.Image:
    width, height = img.size
    top_cropped = img.crop((0, 0, width, min(top_crop_height, height)))
    new_height = top_cropped.height
    if new_height > bottom_crop_height:
        final_crop = top_cropped.crop((0, new_height - bottom_crop_height, width, new_height))
    else:
        final_crop = top_cropped
    return final_crop

def ensure_unique_path(path: Path) -> Path:
    if not path.exists():
        return path
    stem, ext = path.stem, path.suffix
    k = 1
    new_path = path
    while new_path.exists():
        new_path = path.with_name(f"{stem}({k}){ext}")
        k += 1
    return new_path

def save_image(img: Image.Image, src_path: Path, out_dir: Path, quality: int) -> Path | None:
    out_dir.mkdir(parents=True, exist_ok=True)
    # keep original extension; normalize .tif -> .tiff
    ext = (src_path.suffix.lower() if src_path.suffix.lower() in IMAGE_EXTS else '.png')
    if ext == '.tif':
        ext = '.tiff'
    out_path = ensure_unique_path(out_dir / (src_path.stem + ext))

    save_kwargs = {}
    fmt = None
    if ext in ('.jpg', '.jpeg'):
        fmt = 'JPEG'
        save_kwargs.update(dict(quality=quality, optimize=True))
    elif ext == '.png':
        fmt = 'PNG'
    elif ext == '.tiff':
        fmt = 'TIFF'

    try:
        if fmt is None:
            img.save(out_path, **save_kwargs)
        else:
            img.save(out_path, format=fmt, **save_kwargs)
        return out_path
    except Exception:
        return None

def zip_outputs(files: List[Path], zip_path: Path):
    with ZipFile(zip_path, 'w', compression=ZIP_DEFLATED) as zf:
        for f in files:
            zf.write(f, arcname=f.name)

class WorkerSignals(QObject):
    log = Signal(str)
    progress = Signal(int, int)  # current, total
    done = Signal(int, str)      # count, out_dir
    error = Signal(str)

class ProcessWorker(QThread):
    def __init__(self, items: List[Path], out_dir: Path, top: int, bottom: int, quality: int,
                 make_zip: bool, zip_name: str, parent=None):
        super().__init__(parent)
        self.items = items
        self.out_dir = out_dir
        self.top = top
        self.bottom = bottom
        self.quality = quality
        self.make_zip = make_zip
        self.zip_name = zip_name
        self.signals = WorkerSignals()

    def run(self):
        tmp_extract_dir = None
        try:
            self.signals.log.emit("Gathering inputs…")
            imgs, tmp_extract_dir = gather_inputs(self.items)
            total = len(imgs)
            if not imgs:
                self.signals.error.emit("No images found. Drop a ZIP, folder, or image files.")
                return

            self.signals.log.emit(f"Found {total} images.")
            self.out_dir.mkdir(parents=True, exist_ok=True)

            outputs: List[Path] = []
            for i, p in enumerate(imgs, start=1):
                self.signals.progress.emit(i, total)
                self.signals.log.emit(f"Processing: {p.name}")
                img = safe_open_image(p)
                if img is None:
                    self.signals.log.emit(f"  Skipped (unreadable): {p.name}")
                    continue
                try:
                    cropped = crop_image(img, self.top, self.bottom)
                    out_path = save_image(cropped, p, self.out_dir, self.quality)
                    if out_path:
                        outputs.append(out_path)
                    else:
                        self.signals.log.emit(f"  Error saving: {p.name}")
                except Exception as e:
                    self.signals.log.emit(f"  Error on {p.name}: {e}")

            if self.make_zip and outputs:
                zip_path = self.out_dir / (self.zip_name if self.zip_name else "cropped_images.zip")
                if zip_path.suffix.lower() != '.zip':
                    zip_path = zip_path.with_suffix('.zip')
                self.signals.log.emit(f"Zipping {len(outputs)} files → {zip_path.name}")
                zip_outputs(outputs, zip_path)
                self.signals.log.emit(f"ZIP saved: {zip_path}")

            self.signals.done.emit(len(outputs), str(self.out_dir))
        except Exception as e:
            self.signals.error.emit(str(e))
        finally:
            if tmp_extract_dir and Path(tmp_extract_dir).exists():
                try:
                    shutil.rmtree(tmp_extract_dir, ignore_errors=True)
                except Exception:
                    pass

class DropArea(QLabel):
    """A big label that accepts file/folder/zip drops."""
    pathsChanged = Signal(list)

    def __init__(self):
        super().__init__("Drop ZIPs, folders, or images here")
        self.setAlignment(Qt.AlignCenter)
        self.setAcceptDrops(True)
        self.setStyleSheet("""
            QLabel {
                border: 2px dashed #888;
                border-radius: 12px;
                padding: 24px;
                color: #666;
                font-size: 16px;
            }
        """)

    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()
            self.setStyleSheet("""
                QLabel {
                    border: 2px dashed #4a90e2;
                    border-radius: 12px;
                    padding: 24px;
                    color: #4a90e2;
                    font-size: 16px;
                }
            """)
        else:
            event.ignore()

    def dragLeaveEvent(self, event):
        self.setStyleSheet("""
            QLabel {
                border: 2px dashed #888;
                border-radius: 12px;
                padding: 24px;
                color: #666;
                font-size: 16px;
            }
        """)

    def dropEvent(self, event):
        self.setStyleSheet("""
            QLabel {
                border: 2px dashed #888;
                border-radius: 12px;
                padding: 24px;
                color: #666;
                font-size: 16px;
            }
        """)
        urls = event.mimeData().urls()
        if not urls:
            return
        paths = []
        for u in urls:
            try:
                p = Path(u.toLocalFile())
                if p.exists():
                    paths.append(p)
            except Exception:
                pass
        if paths:
            self.pathsChanged.emit(paths)

def sweep_old_tempdirs():
    """Clean up any orphaned temp extract dirs from previous runs."""
    tmp = Path(tempfile.gettempdir())
    for p in tmp.glob("ipa_fixer_extract_*"):
        try:
            shutil.rmtree(p, ignore_errors=True)
        except Exception:
            pass

class MainWindow(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("IPA Fixer – Drag & Drop (Qt)")
        self.resize(900, 650)

        self.dropped_items: List[Path] = []

        # --- Widgets ---
        self.drop = DropArea()
        self.drop.pathsChanged.connect(self.on_paths_dropped)

        # Crop settings
        crop_group = QGroupBox("Crop Settings")
        crop_layout = QHBoxLayout()
        crop_group.setLayout(crop_layout)

        self.top_spin = QSpinBox()
        self.top_spin.setRange(1, 50000)
        self.top_spin.setValue(3250)

        self.bottom_spin = QSpinBox()
        self.bottom_spin.setRange(1, 50000)
        self.bottom_spin.setValue(3020)

        self.quality_slider = QSlider(Qt.Horizontal)
        self.quality_slider.setRange(60, 100)
        self.quality_slider.setValue(92)
        self.quality_label = QLabel("JPEG quality: 92")

        def on_quality_change(val):
            self.quality_label.setText(f"JPEG quality: {val}")
        self.quality_slider.valueChanged.connect(on_quality_change)

        crop_layout.addWidget(QLabel("Top crop height:"))
        crop_layout.addWidget(self.top_spin)
        crop_layout.addSpacing(16)
        crop_layout.addWidget(QLabel("Bottom crop height:"))
        crop_layout.addWidget(self.bottom_spin)
        crop_layout.addSpacing(16)
        crop_layout.addWidget(self.quality_label)
        crop_layout.addWidget(self.quality_slider)

        # Output settings
        out_group = QGroupBox("Output")
        out_layout = QHBoxLayout()
        out_group.setLayout(out_layout)

        self.out_edit = QLineEdit()
        default_out = Path.home() / "Documents" / "IPA Fixer"
        self.out_edit.setText(str(default_out))
        # Ensure the directory exists so it shows up immediately
        default_out.mkdir(parents=True, exist_ok=True)

        self.out_browse = QPushButton("Choose folder…")
        self.out_browse.clicked.connect(self.choose_out_dir)

        self.zip_check = QCheckBox("Zip results after processing")
        self.zip_check.setChecked(True)
        self.zip_name_edit = QLineEdit("cropped_images.zip")
        self.zip_name_edit.setPlaceholderText("ZIP filename")

        out_layout.addWidget(QLabel("Output folder:"))
        out_layout.addWidget(self.out_edit, 1)
        out_layout.addWidget(self.out_browse)
        out_layout.addSpacing(16)
        out_layout.addWidget(self.zip_check)
        out_layout.addWidget(self.zip_name_edit)

        # Controls
        self.start_btn = QPushButton("Start")
        self.clear_btn = QPushButton("Clear list")
        self.start_btn.clicked.connect(self.start_processing)
        self.clear_btn.clicked.connect(self.clear_items)

        # Progress + log
        self.progress = QProgressBar()
        self.log = QTextEdit()
        self.log.setReadOnly(True)
        self.log.setPlaceholderText("Log output…")

        # Simple “added items” display
        self.added_label = QLabel("No items added yet.")

        # Layout
        central = QWidget()
        main = QVBoxLayout(central)
        main.addWidget(self.drop)
        main.addWidget(self.added_label)
        main.addWidget(crop_group)
        main.addWidget(out_group)

        btn_row = QHBoxLayout()
        btn_row.addWidget(self.start_btn)
        btn_row.addWidget(self.clear_btn)
        btn_row.addStretch(1)
        main.addLayout(btn_row)

        main.addWidget(self.progress)
        main.addWidget(self.log, 1)

        self.setCentralWidget(central)

        self.worker: ProcessWorker | None = None

    # --- UI helpers ---
    def choose_out_dir(self):
        d = QFileDialog.getExistingDirectory(self, "Select output folder", str(Path.home()))
        if d:
            self.out_edit.setText(d)

    def on_paths_dropped(self, paths: List[Path]):
        self.dropped_items.extend(paths)
        names = ", ".join(p.name for p in paths[:5])
        more = f" (+{len(paths)-5} more)" if len(paths) > 5 else ""
        self.added_label.setText(f"Added: {names}{more}")
        self.append_log(f"Added {len(paths)} item(s).")

    def clear_items(self):
        self.dropped_items = []
        self.added_label.setText("No items added yet.")
        self.append_log("Cleared item list.")
        self.progress.setValue(0)

    def append_log(self, msg: str):
        self.log.append(msg)

    # --- Processing ---
    def start_processing(self):
        if not self.dropped_items:
            QMessageBox.warning(self, "No inputs", "Drop a ZIP, folder, or image files first.")
            return

        out_dir_text = self.out_edit.text().strip()
        out_dir = Path(out_dir_text) if out_dir_text else (Path.home() / "Documents" / "IPA Fixer")
        top = int(self.top_spin.value())
        bottom = int(self.bottom_spin.value())
        quality = int(self.quality_slider.value())
        make_zip = self.zip_check.isChecked()
        zip_name = self.zip_name_edit.text().strip() or "cropped_images.zip"

        # Kick off worker thread
        self.worker = ProcessWorker(self.dropped_items, out_dir, top, bottom, quality, make_zip, zip_name)
        self.worker.signals.log.connect(self.append_log)
        self.worker.signals.progress.connect(self.on_progress)
        self.worker.signals.done.connect(self.on_done)
        self.worker.signals.error.connect(self.on_error)
        self.start_btn.setEnabled(False)
        self.append_log("Started…")
        self.worker.start()

    def on_progress(self, i: int, total: int):
        pct = int((i / total) * 100) if total else 0
        self.progress.setValue(pct)

    def on_done(self, count: int, out_dir: str):
        self.append_log(f"Done! Processed {count} image(s).\nSaved to: {out_dir}")
        self.progress.setValue(100)
        self.start_btn.setEnabled(True)

    def on_error(self, msg: str):
        self.append_log(f"Error: {msg}")
        self.start_btn.setEnabled(True)

def main():
    sweep_old_tempdirs()
    app = QApplication(sys.argv)
    win = MainWindow()
    win.show()
    sys.exit(app.exec())

if __name__ == "__main__":
    main()
