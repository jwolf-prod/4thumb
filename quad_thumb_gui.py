import os
import sys
import ctypes
import shutil
import tempfile
import subprocess
from dataclasses import dataclass
from typing import Optional

from mutagen.mp4 import MP4, MP4Cover
from PySide6.QtCore import Qt, QThread, Signal
from PySide6.QtGui import QImage, QPixmap, QDragEnterEvent, QDropEvent
from PySide6.QtWidgets import (
    QApplication,
    QButtonGroup,
    QCheckBox,
    QFileDialog,
    QGroupBox,
    QHBoxLayout,
    QLabel,
    QListWidget,
    QListWidgetItem,
    QMainWindow,
    QMessageBox,
    QProgressBar,
    QPushButton,
    QSpinBox,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

HAS_FFMPEG = shutil.which("ffmpeg") is not None and shutil.which("ffprobe") is not None
HAS_MKVPROPEDIT = shutil.which("mkvpropedit") is not None
SUBPROCESS_FLAGS = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


# ---------------------------------------------------------------------------
# Windows Shell thumbnail extraction (IShellItemImageFactory)
# ---------------------------------------------------------------------------

if sys.platform == "win32":
    class _GUID(ctypes.Structure):
        _fields_ = [
            ("Data1", ctypes.c_ulong),
            ("Data2", ctypes.c_ushort),
            ("Data3", ctypes.c_ushort),
            ("Data4", ctypes.c_ubyte * 8),
        ]

    class _SIZE(ctypes.Structure):
        _fields_ = [
            ("cx", ctypes.c_long),
            ("cy", ctypes.c_long),
        ]

    class _BITMAP(ctypes.Structure):
        _fields_ = [
            ("bmType", ctypes.c_long),
            ("bmWidth", ctypes.c_long),
            ("bmHeight", ctypes.c_long),
            ("bmWidthBytes", ctypes.c_long),
            ("bmPlanes", ctypes.c_ushort),
            ("bmBitsPixel", ctypes.c_ushort),
            ("bmBits", ctypes.c_void_p),
        ]

    class _BITMAPINFOHEADER(ctypes.Structure):
        _fields_ = [
            ("biSize", ctypes.c_uint32),
            ("biWidth", ctypes.c_int32),
            ("biHeight", ctypes.c_int32),
            ("biPlanes", ctypes.c_uint16),
            ("biBitCount", ctypes.c_uint16),
            ("biCompression", ctypes.c_uint32),
            ("biSizeImage", ctypes.c_uint32),
            ("biXPelsPerMeter", ctypes.c_int32),
            ("biYPelsPerMeter", ctypes.c_int32),
            ("biClrUsed", ctypes.c_uint32),
            ("biClrImportant", ctypes.c_uint32),
        ]

    class _BITMAPINFO(ctypes.Structure):
        _fields_ = [
            ("bmiHeader", _BITMAPINFOHEADER),
            ("bmiColors", ctypes.c_uint32 * 3),
        ]

    _IID_IShellItemImageFactory = _GUID(
        0xBCC18B79,
        0xBA16,
        0x442F,
        (ctypes.c_ubyte * 8)(0x80, 0xC4, 0x8A, 0x59, 0xC3, 0x0C, 0x46, 0x3B),
    )

    _ole32 = ctypes.WinDLL("ole32")
    _ole32.CoInitializeEx.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    _ole32.CoInitializeEx.restype = ctypes.c_long
    _ole32.CoUninitialize.argtypes = []
    _ole32.CoUninitialize.restype = None

    _shell32 = ctypes.WinDLL("shell32")
    _shell32.SHCreateItemFromParsingName.argtypes = [
        ctypes.c_wchar_p,
        ctypes.c_void_p,
        ctypes.POINTER(_GUID),
        ctypes.POINTER(ctypes.c_void_p),
    ]
    _shell32.SHCreateItemFromParsingName.restype = ctypes.c_long

    _user32 = ctypes.WinDLL("user32")
    _user32.GetDC.argtypes = [ctypes.c_void_p]
    _user32.GetDC.restype = ctypes.c_void_p
    _user32.ReleaseDC.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
    _user32.ReleaseDC.restype = ctypes.c_int

    _gdi32 = ctypes.WinDLL("gdi32")
    _gdi32.GetObjectW.argtypes = [ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p]
    _gdi32.GetObjectW.restype = ctypes.c_int
    _gdi32.GetDIBits.argtypes = [
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_uint,
        ctypes.c_uint,
        ctypes.c_void_p,
        ctypes.c_void_p,
        ctypes.c_uint,
    ]
    _gdi32.GetDIBits.restype = ctypes.c_int
    _gdi32.DeleteObject.argtypes = [ctypes.c_void_p]
    _gdi32.DeleteObject.restype = ctypes.c_int

    _RELEASE_PROTO = ctypes.WINFUNCTYPE(ctypes.c_ulong, ctypes.c_void_p)
    _GET_IMAGE_PROTO = ctypes.WINFUNCTYPE(
        ctypes.c_long,
        ctypes.c_void_p,
        _SIZE,
        ctypes.c_int,
        ctypes.POINTER(ctypes.c_void_p),
    )


def extract_windows_shell_thumbnail(video_path: str, max_dim: int = 640) -> Optional[str]:
    """Fetches the exact thumbnail Windows Explorer shows (returns None if blank/unavailable)."""
    if sys.platform != "win32":
        return None

    COINIT_APARTMENTTHREADED = 0x2
    SIIGBF_THUMBNAILONLY = 0x08

    com_hr = _ole32.CoInitializeEx(None, COINIT_APARTMENTTHREADED)
    com_inited = com_hr in (0, 1)  # S_OK or S_FALSE

    p_factory = ctypes.c_void_p()
    hbitmap = ctypes.c_void_p()
    hdc = None
    release_fn = None

    try:
        norm_path = os.path.normpath(os.path.abspath(video_path))
        hr = _shell32.SHCreateItemFromParsingName(
            norm_path,
            None,
            ctypes.byref(_IID_IShellItemImageFactory),
            ctypes.byref(p_factory),
        )
        if hr < 0 or not p_factory.value:
            return None

        vtable_addr = ctypes.cast(p_factory, ctypes.POINTER(ctypes.c_void_p))[0]
        vtable = ctypes.cast(ctypes.c_void_p(vtable_addr), ctypes.POINTER(ctypes.c_void_p))
        release_fn = _RELEASE_PROTO(vtable[2])
        get_image_fn = _GET_IMAGE_PROTO(vtable[3])

        hr = get_image_fn(
            p_factory,
            _SIZE(max_dim, max_dim),
            SIIGBF_THUMBNAILONLY,
            ctypes.byref(hbitmap),
        )
        if hr < 0 or not hbitmap.value:
            return None

        bm = _BITMAP()
        if not _gdi32.GetObjectW(hbitmap, ctypes.sizeof(bm), ctypes.byref(bm)):
            return None
        w, h = bm.bmWidth, bm.bmHeight
        if w <= 0 or h <= 0:
            return None

        bmi = _BITMAPINFO()
        bmi.bmiHeader.biSize = ctypes.sizeof(_BITMAPINFOHEADER)
        bmi.bmiHeader.biWidth = w
        bmi.bmiHeader.biHeight = -h  # negative = top-down DIB
        bmi.bmiHeader.biPlanes = 1
        bmi.bmiHeader.biBitCount = 32
        bmi.bmiHeader.biCompression = 0  # BI_RGB

        buf = ctypes.create_string_buffer(w * h * 4)
        hdc = _user32.GetDC(None)
        if not hdc:
            return None

        lines = _gdi32.GetDIBits(hdc, hbitmap, 0, h, buf, ctypes.byref(bmi), 0)
        if lines == 0:
            return None

        raw_bytes = buf.raw
        qimg = QImage(raw_bytes, w, h, w * 4, QImage.Format.Format_RGB32)
        if qimg.isNull():
            return None

        tmp = tempfile.NamedTemporaryFile(suffix=".png", delete=False)
        out_path = tmp.name
        tmp.close()
        if qimg.save(out_path, "PNG"):
            return out_path
        if os.path.exists(out_path):
            os.remove(out_path)
        return None
    except Exception:
        return None
    finally:
        if hdc:
            _user32.ReleaseDC(None, hdc)
        if hbitmap.value:
            _gdi32.DeleteObject(hbitmap)
        if p_factory.value and release_fn is not None:
            release_fn(p_factory)
        if com_inited:
            _ole32.CoUninitialize()


# ---------------------------------------------------------------------------
# Core 4thumb logic (adapted from make_quad_thumb.py)
# ---------------------------------------------------------------------------

def get_duration(video_path: str) -> float:
    cmd = [
        "ffprobe", "-v", "error",
        "-show_entries", "format=duration",
        "-of", "default=noprint_wrappers=1:nokey=1",
        video_path,
    ]
    out = subprocess.check_output(
        cmd, text=True, timeout=15, creationflags=SUBPROCESS_FLAGS
    )
    return float(out.strip())


def has_existing_cover(video_path: str) -> bool:
    ext = os.path.splitext(video_path)[1].lower()
    if ext == ".mp4":
        try:
            video = MP4(video_path)
            return bool(video.tags and "covr" in video.tags and len(video.tags["covr"]) > 0)
        except Exception:
            return False
    elif ext == ".mkv" and HAS_MKVPROPEDIT:
        try:
            cmd = [
                "ffprobe", "-v", "error",
                "-select_streams", "t",
                "-show_entries", "stream_tags=filename",
                "-of", "default=noprint_wrappers=1:nokey=1",
                video_path,
            ]
            out = subprocess.check_output(
                cmd, text=True, timeout=15, creationflags=SUBPROCESS_FLAGS
            )
            return any(line.strip().lower() == "cover.jpg" for line in out.splitlines())
        except Exception:
            return False
    return False


def extract_embedded_cover(video_path: str) -> Optional[str]:
    """Extracts an existing embedded cover to a temp file, or returns None if missing."""
    ext = os.path.splitext(video_path)[1].lower()
    try:
        if ext == ".mp4":
            video = MP4(video_path)
            if not video.tags or "covr" not in video.tags or not video.tags["covr"]:
                return None
            cover_item = video.tags["covr"][0]
            data = bytes(cover_item)
            if not data:
                return None
            suffix = ".png" if getattr(cover_item, "imageformat", None) == MP4Cover.FORMAT_PNG else ".jpg"
            tmp = tempfile.NamedTemporaryFile(suffix=suffix, delete=False)
            try:
                tmp.write(data)
            finally:
                tmp.close()
            return tmp.name

        elif ext == ".mkv" and HAS_FFMPEG:
            cmd = [
                "ffprobe", "-v", "error",
                "-select_streams", "t",
                "-show_entries", "stream=index:stream_tags=filename,mimetype",
                "-of", "csv=p=0",
                video_path,
            ]
            out = subprocess.check_output(
                cmd, text=True, timeout=15, creationflags=SUBPROCESS_FLAGS
            )
            target_idx = None
            target_ext = ".jpg"
            for line in out.splitlines():
                parts = [p.strip() for p in line.split(",")]
                if not parts or not parts[0].isdigit():
                    continue
                idx = parts[0]
                meta = ",".join(parts[1:]).lower()
                if "cover." in meta or "image/" in meta:
                    target_idx = idx
                    if "png" in meta:
                        target_ext = ".png"
                    break

            if target_idx is not None:
                tmp = tempfile.NamedTemporaryFile(suffix=target_ext, delete=False)
                out_path = tmp.name
                tmp.close()
                subprocess.run(
                    [
                        "ffmpeg", "-nostdin", "-y", "-loglevel", "error",
                        f"-dump_attachment:{target_idx}", out_path, "-i", video_path,
                    ],
                    timeout=15,
                    stdout=subprocess.DEVNULL,
                    stderr=subprocess.DEVNULL,
                    creationflags=SUBPROCESS_FLAGS,
                )
                if os.path.exists(out_path) and os.path.getsize(out_path) > 0:
                    return out_path
                if os.path.exists(out_path):
                    os.remove(out_path)

            cmd_v = [
                "ffprobe", "-v", "error",
                "-select_streams", "v",
                "-show_entries", "stream=index:disposition=attached_pic",
                "-of", "csv=p=0",
                video_path,
            ]
            out_v = subprocess.check_output(
                cmd_v, text=True, timeout=15, creationflags=SUBPROCESS_FLAGS
            )
            for line in out_v.splitlines():
                parts = [p.strip() for p in line.split(",")]
                if len(parts) >= 2 and parts[0].isdigit() and parts[1] == "1":
                    tmp = tempfile.NamedTemporaryFile(suffix=".jpg", delete=False)
                    out_path = tmp.name
                    tmp.close()
                    res = subprocess.run(
                        [
                            "ffmpeg", "-nostdin", "-y", "-loglevel", "error",
                            "-i", video_path, "-map", f"0:{parts[0]}", "-frames:v", "1", out_path,
                        ],
                        timeout=15,
                        stdout=subprocess.DEVNULL,
                        stderr=subprocess.DEVNULL,
                        creationflags=SUBPROCESS_FLAGS,
                    )
                    if res.returncode == 0 and os.path.exists(out_path) and os.path.getsize(out_path) > 0:
                        return out_path
                    if os.path.exists(out_path):
                        os.remove(out_path)
                    break
    except Exception:
        return None
    return None


def extract_original_thumbnail(video_path: str) -> tuple[Optional[str], str]:
    """Returns (temp_image_path, source) where source is 'embedded', 'windows', or 'none'."""
    embedded = extract_embedded_cover(video_path)
    if embedded:
        return embedded, "embedded"

    win_thumb = extract_windows_shell_thumbnail(video_path, max_dim=640)
    if win_thumb:
        return win_thumb, "windows"

    return None, "none"


def generate_quad_jpg(
    video_path: str,
    thumb_path: str,
    percents: tuple[float, float, float, float] = (0.20, 0.40, 0.60, 0.80),
) -> float:
    """Generates a 1280x720 (2x2 of 640x360) quad JPEG and returns duration in seconds."""
    duration = get_duration(video_path)
    if duration <= 0:
        raise ValueError("Video duration is 0 or unreadable.")

    timestamps = [max(0.0, min(duration - 0.1, duration * p)) for p in percents]
    cmd = ["ffmpeg", "-nostdin", "-y", "-loglevel", "error"]
    for t in timestamps:
        cmd += ["-ss", f"{t:.2f}", "-i", video_path]

    filter_complex = (
        "[0:v]scale=640:360:force_original_aspect_ratio=decrease,pad=640:360:(ow-iw)/2:(oh-ih)/2[v0];"
        "[1:v]scale=640:360:force_original_aspect_ratio=decrease,pad=640:360:(ow-iw)/2:(oh-ih)/2[v1];"
        "[2:v]scale=640:360:force_original_aspect_ratio=decrease,pad=640:360:(ow-iw)/2:(oh-ih)/2[v2];"
        "[3:v]scale=640:360:force_original_aspect_ratio=decrease,pad=640:360:(ow-iw)/2:(oh-ih)/2[v3];"
        "[v0][v1][v2][v3]xstack=inputs=4:layout=0_0|w0_0|0_h0|w0_h0[out]"
    )

    cmd += [
        "-filter_complex", filter_complex,
        "-map", "[out]",
        "-frames:v", "1",
        "-q:v", "3",
        "-strict", "unofficial",
        thumb_path,
    ]
    subprocess.run(
        cmd,
        check=True,
        timeout=30,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.PIPE,
        text=True,
        creationflags=SUBPROCESS_FLAGS,
    )
    return duration


def embed_jpg_into_video(video_path: str, thumb_path: str) -> None:
    ext = os.path.splitext(video_path)[1].lower()
    if ext == ".mp4":
        video = MP4(video_path)
        if video.tags is None:
            video.add_tags()
        with open(thumb_path, "rb") as img:
            video["covr"] = [MP4Cover(img.read(), imageformat=MP4Cover.FORMAT_JPEG)]
        video.save()
    elif ext == ".mkv":
        if not HAS_MKVPROPEDIT:
            raise RuntimeError("mkvpropedit is not installed (needed for .mkv files).")
        already_has = has_existing_cover(video_path)
        cmd = [
            "mkvpropedit", video_path,
            "--attachment-name", "cover.jpg",
            "--attachment-mime-type", "image/jpeg",
        ]
        if already_has:
            cmd += ["--replace-attachment", f"name:cover.jpg:{thumb_path}"]
        else:
            cmd += ["--add-attachment", thumb_path]
        subprocess.run(
            cmd,
            check=True,
            timeout=30,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.PIPE,
            text=True,
            creationflags=SUBPROCESS_FLAGS,
        )
    else:
        raise ValueError(f"Unsupported file type: {ext}")


def format_duration(seconds: float) -> str:
    total = int(seconds)
    h, rem = divmod(total, 3600)
    m, s = divmod(rem, 60)
    return f"{h}:{m:02d}:{s:02d}" if h else f"{m}:{s:02d}"


# ---------------------------------------------------------------------------
# Background Workers
# ---------------------------------------------------------------------------

class PreviewWorker(QThread):
    # request_id, updated_jpg_path, duration, has_cover, original_path ("" if none), orig_source
    preview_ready = Signal(int, str, float, bool, str, str)
    failed = Signal(int, str)

    def __init__(
        self,
        request_id: int,
        video_path: str,
        percents: tuple[float, float, float, float],
        extract_original: bool,
    ):
        super().__init__()
        self.request_id = request_id
        self.video_path = video_path
        self.percents = percents
        self.extract_original = extract_original

    def run(self):
        tmp = tempfile.NamedTemporaryFile(suffix=".jpg", delete=False)
        thumb_path = tmp.name
        tmp.close()
        orig_path = ""
        orig_source = "none"

        try:
            cover = has_existing_cover(self.video_path)
            if self.extract_original:
                extracted, orig_source = extract_original_thumbnail(self.video_path)
                orig_path = extracted or ""
            duration = generate_quad_jpg(self.video_path, thumb_path, self.percents)
            self.preview_ready.emit(self.request_id, thumb_path, duration, cover, orig_path, orig_source)
        except subprocess.TimeoutExpired:
            self._safe_remove(thumb_path)
            self._safe_remove(orig_path)
            self.failed.emit(self.request_id, "Timed out (file may be corrupt or slow over network).")
        except subprocess.CalledProcessError as e:
            self._safe_remove(thumb_path)
            self._safe_remove(orig_path)
            last_err = (e.stderr or "").strip().splitlines()[-1:] or [str(e)]
            self.failed.emit(self.request_id, last_err[0])
        except Exception as e:
            self._safe_remove(thumb_path)
            self._safe_remove(orig_path)
            self.failed.emit(self.request_id, str(e))

    @staticmethod
    def _safe_remove(path: str):
        if path and os.path.exists(path):
            try:
                os.remove(path)
            except OSError:
                pass


class ApplySingleWorker(QThread):
    apply_done = Signal(int)     # row
    failed = Signal(int, str)    # row, error

    def __init__(self, row: int, video_path: str, thumb_path: str):
        super().__init__()
        self.row = row
        self.video_path = video_path
        self.thumb_path = thumb_path

    def run(self):
        try:
            embed_jpg_into_video(self.video_path, self.thumb_path)
            self.apply_done.emit(self.row)
        except subprocess.CalledProcessError as e:
            last_err = (e.stderr or "").strip().splitlines()[-1:] or [str(e)]
            self.failed.emit(self.row, last_err[0])
        except Exception as e:
            self.failed.emit(self.row, str(e))


class BatchWorker(QThread):
    item_updated = Signal(int, str, str)  # row, status, detail
    progress = Signal(int, int)           # completed, total
    finished_all = Signal(int, int, int)  # updated, skipped, failed

    def __init__(
        self,
        tasks: list[tuple[int, str]],
        percents: tuple[float, float, float, float],
        force: bool,
    ):
        super().__init__()
        self.tasks = tasks
        self.percents = percents
        self.force = force
        self._stop = False

    def stop(self):
        self._stop = True

    def run(self):
        updated = skipped = failed = 0
        total = len(self.tasks)

        for idx, (row, video_path) in enumerate(self.tasks, start=1):
            if self._stop:
                break

            tmp = tempfile.NamedTemporaryFile(suffix=".jpg", delete=False)
            thumb_path = tmp.name
            tmp.close()

            try:
                if not self.force and has_existing_cover(video_path):
                    skipped += 1
                    self.item_updated.emit(row, "Skipped", "Already has cover")
                else:
                    generate_quad_jpg(video_path, thumb_path, self.percents)
                    embed_jpg_into_video(video_path, thumb_path)
                    updated += 1
                    self.item_updated.emit(row, "Applied", "")
            except subprocess.TimeoutExpired:
                failed += 1
                self.item_updated.emit(row, "Error", "Timed out (likely corrupt)")
            except subprocess.CalledProcessError as e:
                failed += 1
                last_err = (e.stderr or "").strip().splitlines()[-1:] or [str(e)]
                self.item_updated.emit(row, "Error", last_err[0])
            except Exception as e:
                failed += 1
                self.item_updated.emit(row, "Error", str(e))
            finally:
                if os.path.exists(thumb_path):
                    try:
                        os.remove(thumb_path)
                    except OSError:
                        pass

            self.progress.emit(idx, total)

        self.finished_all.emit(updated, skipped, failed)


# ---------------------------------------------------------------------------
# Main Window
# ---------------------------------------------------------------------------

@dataclass
class QueueEntry:
    path: str
    status: str = "Pending"
    error: str = ""
    preview_path: Optional[str] = None
    original_preview_path: Optional[str] = None
    original_source: str = "none"
    original_loaded: bool = False


class QuadThumbApp(QMainWindow):
    def __init__(self):
        super().__init__()
        self.setWindowTitle("4Thumb — Quadrant Thumbnail Previewer")
        self.resize(1020, 640)
        self.setAcceptDrops(True)

        self.entries: list[QueueEntry] = []
        self.request_counter = 0
        self.view_mode = "updated"  # "original" or "updated"
        self._running_workers: set[QThread] = set()
        self.active_batch_worker: Optional[BatchWorker] = None

        self._build_ui()
        self._check_tools()

    def _track_worker(self, worker: QThread):
        """Keep a strong Python reference until the QThread actually exits."""
        self._running_workers.add(worker)
        worker.finished.connect(lambda w=worker: self._on_worker_exited(w))

    def _on_worker_exited(self, worker: QThread):
        self._running_workers.discard(worker)
        if worker is self.active_batch_worker:
            self.active_batch_worker = None
        worker.deleteLater()

    def _build_ui(self):
        central = QWidget()
        self.setCentralWidget(central)
        root_layout = QVBoxLayout(central)

        # Top toolbar
        top_bar = QHBoxLayout()
        self.btn_add_files = QPushButton("Add Files...")
        self.btn_add_folder = QPushButton("Add Folder...")
        self.btn_clear = QPushButton("Clear Queue")
        self.chk_force = QCheckBox("Overwrite existing covers (Batch)")
        self.chk_force.setChecked(False)

        self.btn_add_files.clicked.connect(self.add_files_dialog)
        self.btn_add_folder.clicked.connect(self.add_folder_dialog)
        self.btn_clear.clicked.connect(self.clear_queue)

        top_bar.addWidget(self.btn_add_files)
        top_bar.addWidget(self.btn_add_folder)
        top_bar.addWidget(self.btn_clear)
        top_bar.addStretch()
        top_bar.addWidget(self.chk_force)
        root_layout.addLayout(top_bar)

        # Main splitter: Left = Queue, Right = Preview & Controls
        splitter = QSplitter(Qt.Orientation.Horizontal)

        # Left pane
        left_widget = QWidget()
        left_layout = QVBoxLayout(left_widget)
        left_layout.setContentsMargins(0, 0, 0, 0)

        queue_header = QHBoxLayout()
        queue_header.setContentsMargins(4, 0, 0, 0)
        self.chk_select_all = QCheckBox("Check All")
        self.chk_select_all.clicked.connect(self.on_select_all_clicked)
        queue_header.addWidget(self.chk_select_all)
        queue_header.addWidget(QLabel("(drag & drop files or folders here)"))
        queue_header.addStretch()
        left_layout.addLayout(queue_header)

        self.list_widget = QListWidget()
        self.list_widget.currentRowChanged.connect(self.on_selection_changed)
        self.list_widget.itemChanged.connect(self._sync_select_all_checkbox)
        left_layout.addWidget(self.list_widget)
        splitter.addWidget(left_widget)

        # Right pane
        right_widget = QWidget()
        right_layout = QVBoxLayout(right_widget)
        right_layout.setContentsMargins(8, 0, 0, 0)

        # Preview header: File info on left, Original/Updated switcher on right
        preview_header = QHBoxLayout()
        self.lbl_file_info = QLabel("Select a video to generate a 2×2 preview.")
        self.lbl_file_info.setWordWrap(True)
        self.lbl_file_info.setStyleSheet("font-weight: bold;")
        preview_header.addWidget(self.lbl_file_info, stretch=1)

        switcher_layout = QHBoxLayout()
        switcher_layout.setSpacing(0)
        switcher_layout.setContentsMargins(0, 0, 0, 0)

        self.btn_view_original = QPushButton("Original")
        self.btn_view_updated = QPushButton("Updated")
        for btn in (self.btn_view_original, self.btn_view_updated):
            btn.setCheckable(True)
            btn.setMinimumWidth(78)

        self.btn_view_original.setStyleSheet(
            "QPushButton { border: 1px solid #888; border-right: none; padding: 3px 10px; "
            "border-top-left-radius: 3px; border-bottom-left-radius: 3px; background: #e8e8e8; }"
            "QPushButton:checked { background: #0078d7; color: white; border-color: #005a9e; font-weight: bold; }"
        )
        self.btn_view_updated.setStyleSheet(
            "QPushButton { border: 1px solid #888; padding: 3px 10px; "
            "border-top-right-radius: 3px; border-bottom-right-radius: 3px; background: #e8e8e8; }"
            "QPushButton:checked { background: #0078d7; color: white; border-color: #005a9e; font-weight: bold; }"
        )

        self.view_mode_group = QButtonGroup(self)
        self.view_mode_group.setExclusive(True)
        self.view_mode_group.addButton(self.btn_view_original)
        self.view_mode_group.addButton(self.btn_view_updated)
        self.btn_view_updated.setChecked(True)

        self.btn_view_original.clicked.connect(lambda: self.set_view_mode("original"))
        self.btn_view_updated.clicked.connect(lambda: self.set_view_mode("updated"))

        switcher_layout.addWidget(self.btn_view_original)
        switcher_layout.addWidget(self.btn_view_updated)
        preview_header.addLayout(switcher_layout)
        right_layout.addLayout(preview_header)

        self.lbl_preview = QLabel("No preview loaded")
        self.lbl_preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        self.lbl_preview.setMinimumSize(640, 360)
        self.lbl_preview.setStyleSheet(
            "background-color: #181818; color: #aaaaaa; border: 1px solid #333;"
        )
        right_layout.addWidget(self.lbl_preview, stretch=1)

        # Quadrant timestamp controls
        quad_group = QGroupBox("Quadrant Sample Positions (%)")
        quad_layout = QHBoxLayout(quad_group)
        self.spin_boxes: list[QSpinBox] = []
        for label_text, default_val in [("Top-Left:", 20), ("Top-Right:", 40), ("Bottom-Left:", 60), ("Bottom-Right:", 80)]:
            quad_layout.addWidget(QLabel(label_text))
            spin = QSpinBox()
            spin.setRange(1, 99)
            spin.setSuffix("%")
            spin.setValue(default_val)
            self.spin_boxes.append(spin)
            quad_layout.addWidget(spin)

        self.btn_refresh = QPushButton("Regenerate")
        self.btn_reset_pct = QPushButton("Reset")
        self.btn_refresh.clicked.connect(self.regenerate_current_preview)
        self.btn_reset_pct.clicked.connect(self.reset_percentages)
        quad_layout.addWidget(self.btn_refresh)
        quad_layout.addWidget(self.btn_reset_pct)
        right_layout.addWidget(quad_group)

        # Action buttons
        action_bar = QHBoxLayout()
        self.btn_apply = QPushButton("Apply Thumbnail")
        self.btn_skip = QPushButton("Skip / Next")
        self.btn_batch = QPushButton("Apply All Pending (0)")
        self.btn_stop = QPushButton("Stop Batch")
        self.btn_stop.setVisible(False)

        self.btn_apply.clicked.connect(self.apply_current)
        self.btn_skip.clicked.connect(self.skip_current)
        self.btn_batch.clicked.connect(self.start_batch)
        self.btn_stop.clicked.connect(self.stop_batch)

        self.btn_apply.setEnabled(False)

        action_bar.addWidget(self.btn_apply)
        action_bar.addWidget(self.btn_skip)
        action_bar.addStretch()
        action_bar.addWidget(self.btn_batch)
        action_bar.addWidget(self.btn_stop)
        right_layout.addLayout(action_bar)

        self.progress_bar = QProgressBar()
        self.progress_bar.setVisible(False)
        right_layout.addWidget(self.progress_bar)

        splitter.addWidget(right_widget)
        splitter.setSizes([320, 700])
        root_layout.addWidget(splitter)

    def _check_tools(self):
        if not HAS_FFMPEG:
            QMessageBox.critical(
                self,
                "Missing FFmpeg",
                "ffmpeg and/or ffprobe were not found in PATH.\nInstall FFmpeg before using this app.",
            )
            self.statusBar().showMessage("Error: ffmpeg/ffprobe not found in PATH.")
        elif not HAS_MKVPROPEDIT:
            self.statusBar().showMessage("Ready (MP4 supported; install MKVToolNix for MKV support).")
        else:
            self.statusBar().showMessage("Ready (MP4 & MKV supported).")

    # -----------------------------------------------------------------------
    # Drag & Drop + File Loading + Selection Checkboxes
    # -----------------------------------------------------------------------

    def dragEnterEvent(self, event: QDragEnterEvent):
        if event.mimeData().hasUrls():
            event.acceptProposedAction()

    def dropEvent(self, event: QDropEvent):
        paths = [url.toLocalFile() for url in event.mimeData().urls() if url.isLocalFile()]
        self.add_paths(paths)

    def add_files_dialog(self):
        flt = "Videos (*.mp4 *.mkv)" if HAS_MKVPROPEDIT else "MP4 Videos (*.mp4)"
        files, _ = QFileDialog.getOpenFileNames(self, "Select Video Files", "", flt)
        if files:
            self.add_paths(files)

    def add_folder_dialog(self):
        folder = QFileDialog.getExistingDirectory(self, "Select Folder")
        if folder:
            self.add_paths([folder])

    def add_paths(self, targets: list[str]):
        allowed_exts = (".mp4", ".mkv") if HAS_MKVPROPEDIT else (".mp4",)
        existing = {e.path for e in self.entries}
        added = 0

        self.list_widget.blockSignals(True)
        try:
            for target in targets:
                if os.path.isfile(target) and target.lower().endswith(allowed_exts):
                    if target not in existing:
                        self._append_entry(target)
                        existing.add(target)
                        added += 1
                elif os.path.isdir(target):
                    for root, _, files in os.walk(target):
                        for name in sorted(files):
                            if name.lower().endswith(allowed_exts):
                                full = os.path.join(root, name)
                                if full not in existing:
                                    self._append_entry(full)
                                    existing.add(full)
                                    added += 1
        finally:
            self.list_widget.blockSignals(False)

        self._sync_select_all_checkbox()
        if added > 0 and self.list_widget.currentRow() == -1:
            self.list_widget.setCurrentRow(0)
        self.statusBar().showMessage(f"Added {added} video(s). Total in queue: {len(self.entries)}")

    def _append_entry(self, path: str):
        entry = QueueEntry(path=path)
        self.entries.append(entry)
        item = QListWidgetItem(f"[Pending] {os.path.basename(path)}")
        item.setToolTip(path)
        item.setFlags(item.flags() | Qt.ItemFlag.ItemIsUserCheckable)
        item.setCheckState(Qt.CheckState.Unchecked)
        self.list_widget.addItem(item)

    def on_select_all_clicked(self):
        total = self.list_widget.count()
        if total == 0:
            self.chk_select_all.setCheckState(Qt.CheckState.Unchecked)
            return

        checked_count = sum(
            1 for i in range(total)
            if self.list_widget.item(i).checkState() == Qt.CheckState.Checked
        )
        target_state = (
            Qt.CheckState.Unchecked
            if checked_count == total
            else Qt.CheckState.Checked
        )

        self.list_widget.blockSignals(True)
        try:
            for i in range(total):
                self.list_widget.item(i).setCheckState(target_state)
        finally:
            self.list_widget.blockSignals(False)

        self._sync_select_all_checkbox()

    def _sync_select_all_checkbox(self, _item=None):
        total = self.list_widget.count()
        checked = sum(
            1 for i in range(total)
            if self.list_widget.item(i).checkState() == Qt.CheckState.Checked
        )
        self.chk_select_all.blockSignals(True)
        if total == 0 or checked == 0:
            self.chk_select_all.setCheckState(Qt.CheckState.Unchecked)
        elif checked == total:
            self.chk_select_all.setCheckState(Qt.CheckState.Checked)
        else:
            self.chk_select_all.setCheckState(Qt.CheckState.PartiallyChecked)
        self.chk_select_all.blockSignals(False)
        self.btn_batch.setText(f"Apply All Pending ({checked})")

    def _update_row_label(self, row: int):
        entry = self.entries[row]
        item = self.list_widget.item(row)
        suffix = f" — {entry.error}" if entry.error else ""
        self.list_widget.blockSignals(True)
        try:
            item.setText(f"[{entry.status}] {os.path.basename(entry.path)}{suffix}")
        finally:
            self.list_widget.blockSignals(False)

    def clear_queue(self):
        if self.active_batch_worker and self.active_batch_worker.isRunning():
            return
        self.request_counter += 1  # Invalidate any in-flight previews
        self._cleanup_all_previews()
        self.entries.clear()
        self.list_widget.clear()
        self._sync_select_all_checkbox()
        self.lbl_file_info.setText("Select a video to generate a 2×2 preview.")
        self.lbl_preview.setPixmap(QPixmap())
        self.lbl_preview.setText("No preview loaded")
        self.btn_apply.setEnabled(False)

    # -----------------------------------------------------------------------
    # Preview Generation & Original/Updated Switcher
    # -----------------------------------------------------------------------

    def set_view_mode(self, mode: str):
        self.view_mode = mode
        self._render_current_preview()

    def _render_current_preview(self):
        row = self.list_widget.currentRow()
        if row < 0 or row >= len(self.entries):
            self.lbl_preview.setPixmap(QPixmap())
            self.lbl_preview.setText("No preview loaded")
            return

        entry = self.entries[row]

        if self.view_mode == "original":
            if not entry.original_loaded:
                self.lbl_preview.setPixmap(QPixmap())
                self.lbl_preview.setText("Loading original thumbnail...")
                return
            if entry.original_preview_path and os.path.exists(entry.original_preview_path):
                pix = QPixmap(entry.original_preview_path)
                if not pix.isNull():
                    scaled = pix.scaled(
                        self.lbl_preview.size(),
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                    self.lbl_preview.setPixmap(scaled)
                    if entry.original_source == "embedded":
                        self.statusBar().showMessage("Viewing original embedded cover.")
                    elif entry.original_source == "windows":
                        self.statusBar().showMessage("Viewing original Windows Explorer thumbnail.")
                    return
                self.lbl_preview.setPixmap(QPixmap())
                self.lbl_preview.setText("Original thumbnail is blank or unreadable.")
                return
            self.lbl_preview.setPixmap(QPixmap())
            self.lbl_preview.setText("No original thumbnail available (blank or unreadable).")
        else:
            if entry.preview_path and os.path.exists(entry.preview_path):
                pix = QPixmap(entry.preview_path)
                if not pix.isNull():
                    scaled = pix.scaled(
                        self.lbl_preview.size(),
                        Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation,
                    )
                    self.lbl_preview.setPixmap(scaled)
                    return
                self.lbl_preview.setPixmap(QPixmap())
                self.lbl_preview.setText("Updated preview is unreadable.")
                return
            self.lbl_preview.setPixmap(QPixmap())
            if entry.status == "Error" and entry.error:
                self.lbl_preview.setText(f"Preview failed:\n{entry.error}")
            else:
                self.lbl_preview.setText("Extracting frames with ffmpeg...")

    def current_percents(self) -> tuple[float, float, float, float]:
        return tuple(sb.value() / 100.0 for sb in self.spin_boxes)  # type: ignore

    def reset_percentages(self):
        for sb, val in zip(self.spin_boxes, (20, 40, 60, 80)):
            sb.setValue(val)
        self.regenerate_current_preview()

    def on_selection_changed(self, row: int):
        if row < 0 or row >= len(self.entries):
            return
        self.regenerate_current_preview()

    def regenerate_current_preview(self):
        row = self.list_widget.currentRow()
        if row < 0 or row >= len(self.entries) or not HAS_FFMPEG:
            return

        entry = self.entries[row]
        self.request_counter += 1
        req_id = self.request_counter

        self.btn_apply.setEnabled(False)
        self.lbl_file_info.setText(f"Loading preview: {os.path.basename(entry.path)}...")
        if self.view_mode == "original" and entry.original_loaded:
            self._render_current_preview()
        else:
            self.lbl_preview.setPixmap(QPixmap())
            self.lbl_preview.setText(
                "Loading original thumbnail..." if self.view_mode == "original" else "Extracting frames with ffmpeg..."
            )

        worker = PreviewWorker(
            req_id,
            entry.path,
            self.current_percents(),
            extract_original=not entry.original_loaded,
        )
        worker.preview_ready.connect(
            lambda rid, jpg, dur, cov, orig, src, r=row: self._on_preview_ready(rid, r, jpg, dur, cov, orig, src)
        )
        worker.failed.connect(lambda rid, err, r=row: self._on_preview_failed(rid, r, err))
        self._track_worker(worker)
        worker.start()

    def _on_preview_ready(
        self,
        req_id: int,
        row: int,
        jpg_path: str,
        duration: float,
        has_cover: bool,
        orig_path: str,
        orig_source: str,
    ):
        # Ignore stale preview if user already moved on
        if req_id != self.request_counter or row >= len(self.entries):
            for p in (jpg_path, orig_path):
                if p and os.path.exists(p):
                    try:
                        os.remove(p)
                    except OSError:
                        pass
            return

        entry = self.entries[row]
        if entry.preview_path and os.path.exists(entry.preview_path):
            try:
                os.remove(entry.preview_path)
            except OSError:
                pass
        entry.preview_path = jpg_path

        if not entry.original_loaded:
            entry.original_loaded = True
            entry.original_preview_path = orig_path or None
            entry.original_source = orig_source
        elif orig_path and os.path.exists(orig_path):
            try:
                os.remove(orig_path)
            except OSError:
                pass

        cover_note = " | Already has embedded cover" if has_cover else " | No embedded cover"
        self.lbl_file_info.setText(
            f"{os.path.basename(entry.path)}  ({format_duration(duration)}{cover_note})"
        )
        self.btn_apply.setEnabled(True)
        self._render_current_preview()

    def _on_preview_failed(self, req_id: int, row: int, err: str):
        if req_id != self.request_counter or row >= len(self.entries):
            return
        entry = self.entries[row]
        entry.status = "Error"
        entry.error = err
        self._update_row_label(row)
        self.lbl_file_info.setText(f"{os.path.basename(entry.path)} — Error")
        self._render_current_preview()

    # -----------------------------------------------------------------------
    # Apply / Skip / Batch
    # -----------------------------------------------------------------------

    def apply_current(self):
        row = self.list_widget.currentRow()
        if row < 0 or row >= len(self.entries):
            return
        entry = self.entries[row]
        if not entry.preview_path or not os.path.exists(entry.preview_path):
            return

        self.btn_apply.setEnabled(False)
        self.statusBar().showMessage(f"Embedding thumbnail into {os.path.basename(entry.path)}...")

        worker = ApplySingleWorker(row, entry.path, entry.preview_path)
        worker.apply_done.connect(self._on_apply_done)
        worker.failed.connect(self._on_apply_failed)
        self._track_worker(worker)
        worker.start()

    def _on_apply_done(self, row: int):
        if row < len(self.entries):
            entry = self.entries[row]
            entry.status = "Applied"
            entry.error = ""
            self._update_row_label(row)
            self.statusBar().showMessage(f"Applied thumbnail to {os.path.basename(entry.path)}")
        self.btn_apply.setEnabled(True)

    def _on_apply_failed(self, row: int, err: str):
        if row < len(self.entries):
            entry = self.entries[row]
            entry.status = "Error"
            entry.error = err
            self._update_row_label(row)
        self.statusBar().showMessage(f"Apply failed: {err}")
        self.btn_apply.setEnabled(True)

    def skip_current(self):
        row = self.list_widget.currentRow()
        if 0 <= row < len(self.entries) and self.entries[row].status == "Pending":
            self.entries[row].status = "Skipped"
            self._update_row_label(row)
        self._select_next_row()

    def _select_next_row(self):
        nxt = self.list_widget.currentRow() + 1
        if nxt < len(self.entries):
            self.list_widget.setCurrentRow(nxt)

    def start_batch(self):
        force = self.chk_force.isChecked()
        tasks = [
            (i, e.path)
            for i, e in enumerate(self.entries)
            if self.list_widget.item(i).checkState() == Qt.CheckState.Checked
            and (force or e.status != "Applied")
        ]
        if not tasks:
            QMessageBox.information(
                self,
                "Nothing to Process",
                "No checked pending items in the queue.\nCheck the boxes next to the videos you want to process.",
            )
            return

        self._set_batch_controls_running(True)
        self.progress_bar.setMaximum(len(tasks))
        self.progress_bar.setValue(0)

        worker = BatchWorker(tasks, self.current_percents(), force)
        worker.item_updated.connect(self._on_batch_item)
        worker.progress.connect(lambda done, tot: self.progress_bar.setValue(done))
        worker.finished_all.connect(self._on_batch_finished)
        self.active_batch_worker = worker
        self._track_worker(worker)
        worker.start()

    def stop_batch(self):
        if self.active_batch_worker:
            self.active_batch_worker.stop()
            self.statusBar().showMessage("Stopping batch after current file...")

    def _on_batch_item(self, row: int, status: str, detail: str):
        if row < len(self.entries):
            self.entries[row].status = status
            self.entries[row].error = detail
            self._update_row_label(row)

    def _on_batch_finished(self, updated: int, skipped: int, failed: int):
        self._set_batch_controls_running(False)
        self.statusBar().showMessage(
            f"Batch complete: {updated} applied, {skipped} skipped, {failed} failed."
        )

    def _set_batch_controls_running(self, running: bool):
        self.btn_batch.setVisible(not running)
        self.btn_stop.setVisible(running)
        self.progress_bar.setVisible(running)
        self.btn_add_files.setEnabled(not running)
        self.btn_add_folder.setEnabled(not running)
        self.btn_clear.setEnabled(not running)
        self.btn_apply.setEnabled(not running)
        self.chk_select_all.setEnabled(not running)

    # -----------------------------------------------------------------------
    # Cleanup
    # -----------------------------------------------------------------------

    def _cleanup_all_previews(self):
        for e in self.entries:
            for p in (e.preview_path, e.original_preview_path):
                if p and os.path.exists(p):
                    try:
                        os.remove(p)
                    except OSError:
                        pass
            e.preview_path = None
            e.original_preview_path = None
            e.original_source = "none"
            e.original_loaded = False

    def closeEvent(self, event):
        if self.active_batch_worker and self.active_batch_worker.isRunning():
            self.active_batch_worker.stop()
        for worker in list(self._running_workers):
            if worker.isRunning():
                worker.wait(5000)
        self._cleanup_all_previews()
        super().closeEvent(event)


if __name__ == "__main__":
    app = QApplication(sys.argv)
    window = QuadThumbApp()
    window.show()
    sys.exit(app.exec())
