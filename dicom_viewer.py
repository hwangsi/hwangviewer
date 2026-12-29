#!/usr/bin/env python3
"""
Hwang Viewer for Radiologic Presentation v4.8.1
==========================================
?ㅼ튂: pip install pydicom pyqt6 numpy pylibjpeg

議곗옉:
  Left drag (醫뚯슦/?곹븯)  : WW / WL 議곗젅
  Scroll                 : ?щ씪?댁뒪 ?대룞 (?댁쟾/?ㅼ쓬)
  Ctrl + Scroll          : ?뺣? / 異뺤냼
  T                      : DICOM ?쒓렇 ?ㅻ쾭?덉씠 ON/OFF
  R                      : W/L & Zoom 由ъ뀑
  Ctrl+1 / Ctrl+2        : 1횞1 / 2횞2 ?덉씠?꾩썐
  Ctrl+C                 : ?쒖꽦 ?⑤꼸 ?대┰蹂대뱶 蹂듭궗
  Ctrl+Shift+C           : ?꾩껜 ?⑤꼸 ?대┰蹂대뱶 蹂듭궗
  Ctrl+S / Ctrl+Shift+S  : ?쒖꽦/?꾩껜 ???
"""

import sys
import os
import re
import contextlib
import json
import time
import math
import multiprocessing
import threading
from bisect import bisect_right
import traceback
# numpy's OpenBLAS sets aside 32 MB for each core of the PC in every process, the workers too:
# 5.9 GB in all with 20 cores.  It looks here when numpy is imported; the workers inherit it.
os.environ.setdefault('OPENBLAS_NUM_THREADS', '1')
import numpy as np
from pathlib import Path
from datetime import datetime
from collections import OrderedDict
from concurrent.futures import ThreadPoolExecutor, ProcessPoolExecutor, as_completed

try:
    import pydicom
    PYDICOM_OK = True
except ImportError:
    PYDICOM_OK = False

APP_NAME    = "HwangViewer"
APP_VERSION = "4.9.6"


# ─────────────────────────────────────────────────────────────
#  DICOM I/O helpers live in hv_dicom.py (Qt-free, shared with the study
#  library).  Imported here, above the freeze_support() call, so the names
#  the pool workers and prefetch threads use are unchanged.
# ─────────────────────────────────────────────────────────────
from hv_dicom import (
    _read_dicom_header, _read_dicom_headers, _read_pixel_array, _pixel_args,
    _thumbnail, _collect_dicom_candidates, _tag, _fmt_date,
    _end_with_parent, images_of, image_starts, image_key, still, is_clip, is_colour, is_slow, is_video,
    header_window, windowed, luminance, scale_between, AS_STORED,
)


# ── Worker pool, started ahead of time ──────────────────────
# Starting a process on Windows costs a fresh interpreter plus numpy/pydicom
# imports (more again from a PyInstaller EXE).  The old code paid that on every
# folder load.  Now the workers are started in the background when a load is
# likely to follow (app launch, Open dialog, drag over the window) and are shut
# down again after a few idle minutes, so they don't hold memory while the user
# is just reading images.
_POOL = None
_POOL_LOCK = threading.Lock()
_pool_last_used = 0.0
_POOL_IDLE_SECONDS   = 180
_INPROCESS_MAX_FILES = 8      # smaller loads are faster without IPC
_COLD_POOL_MIN_FILES = 100    # with no workers running, start them only for big loads


def _pool_worker_count():
    # Each worker holds its own numpy/pydicom (~40-50 MB), and Windows'
    # ProcessPoolExecutor refuses more than 61 workers outright.
    return max(2, min(os.cpu_count() or 4, 8))


def _pool_ping():
    return os.getpid()


def _get_pool():
    global _POOL, _pool_last_used
    with _POOL_LOCK:
        if _POOL is None:
            _POOL = ProcessPoolExecutor(max_workers=_pool_worker_count(),
                                        initializer=_end_with_parent)
        _pool_last_used = time.monotonic()
        return _POOL


def _pool_running():
    return _POOL is not None


def _ensure_pool_warm():
    """Start the workers in the background unless they are already up."""
    if _POOL is None:
        _warm_pool_in_background()


def _trim_idle_pool():
    if _POOL is not None and time.monotonic() - _pool_last_used > _POOL_IDLE_SECONDS:
        _discard_pool()


def _warm_pool():
    """Spawn all workers now so the first folder load doesn't wait for them."""
    try:
        pool = _get_pool()
        for _ in range(_pool_worker_count()):
            pool.submit(_pool_ping)
    except Exception:
        _discard_pool()


def _warm_pool_in_background():
    # Process creation blocks the calling thread (CreateProcess per worker on
    # Windows), so keep it off the GUI thread.
    threading.Thread(target=_warm_pool, name="pool-warmup", daemon=True).start()


def _discard_pool():
    global _POOL
    with _POOL_LOCK:
        pool, _POOL = _POOL, None
    if pool is not None:
        try:
            pool.shutdown(wait=False, cancel_futures=True)
        except Exception:
            pass


def _discard_pool_if(pool):
    """Discard the workers only if `pool` is still the one in use.

    The library scanner calls this from its own thread when a batch fails; by
    then the GUI thread may already have replaced the pool for a load."""
    if pool is not None and pool is _POOL:
        _discard_pool()


# Pixel prefetch for smooth scrolling.  Threads do for most images; some
# decoders do not release the GIL, which matters for clips: see _read_ahead.
_PREFETCH_POOL = None
_prefetch_reads = set()     # futures not finished yet, also those no panel wants any more


def _prefetch_pool():
    global _PREFETCH_POOL
    if _PREFETCH_POOL is None:
        _PREFETCH_POOL = ThreadPoolExecutor(
            max_workers=max(2, min(4, os.cpu_count() or 2)),
            thread_name_prefix="prefetch")
    return _PREFETCH_POOL


if __name__ == '__main__':
    # PyInstaller EXE: every pool worker re-runs this file as __main__ up to the
    # freeze_support() call.  Calling it here, before PyQt6 is imported, keeps
    # the Qt DLLs out of the workers (faster spawn, less memory per worker).
    # No-op when running from source or in the main GUI process.
    multiprocessing.freeze_support()


# ── Per-user data folder, logs, crash reports ───────────────
def _app_data_dir():
    """%APPDATA%\\HwangViewer on Windows.

    The folder next to the script is not usable for settings: in the one-file
    EXE it is a temp directory that is deleted on exit."""
    base = os.environ.get('APPDATA')
    if base:
        return Path(base) / APP_NAME
    return Path.home() / f".{APP_NAME.lower()}"


def _local_data_dir():
    """%LOCALAPPDATA%\\HwangViewer: the study index and the thumbnail cache.

    Not %APPDATA%: on domain PCs that folder is often redirected to a network
    share, where an SQLite database can get corrupted, and a cache that a
    rescan rebuilds should not roam with the profile anyway."""
    base = os.environ.get('LOCALAPPDATA')
    if base:
        return Path(base) / APP_NAME
    return _app_data_dir()


def _program_dir():
    """The folder the program is in: the EXE's folder, or this file's when run
    from source.  A library file there travels with the program."""
    if getattr(sys, 'frozen', False):
        return Path(sys.executable).resolve().parent
    return Path(__file__).resolve().parent


def _open_library():
    """The study index -> (Library, whether a portable file was passed over).

    The portable file next to the program when there is one (exported there,
    or carried on a USB drive), else the per-user one.  A portable file that
    cannot be opened (write-protected drive, in use, not an index) is left
    exactly as it is."""
    portable = _program_dir() / PORTABLE_NAME
    skipped = False
    if portable.is_file():
        try:
            lib = Library(portable, set_aside=False)
            _log("[LIBRARY] using the library file next to the program")
            return lib, False
        except Exception:
            skipped = True
            _log("[LIBRARY] the library file next to the program could not be opened:\n"
                 + traceback.format_exc())
    return Library(_local_data_dir() / 'library.db'), skipped


_LOG_MAX_BYTES = 1_000_000


def _log(msg):
    """print() plus an append to %APPDATA%\\HwangViewer\\viewer.log.

    The windowed EXE has no console, so this file is the only place the
    [TIMER] lines can be read on a user's PC."""
    print(msg)
    try:
        d = _app_data_dir()
        d.mkdir(parents=True, exist_ok=True)
        path = d / 'viewer.log'
        if path.exists() and path.stat().st_size > _LOG_MAX_BYTES:
            path.replace(d / 'viewer.log.1')
        with open(path, 'a', encoding='utf-8') as f:
            f.write(f"{datetime.now():%Y-%m-%d %H:%M:%S}  {msg}\n")
    except Exception:
        pass


# Written when a program that reads the screen asks at a bad moment.  Windows says no to it and
# all goes on; faulthandler takes it for a crash, with a stack for every thread.
_NO_CRASH = re.compile(rb'(?:^Windows fatal exception: code 0x8001010d[^\r\n]*'
                       rb'(?:\r?\n(?:(?:(?:Current t|T)hread 0x|  [^ \r\n])[^\r\n]*)?)*)+', re.M)


def _tidy_crash_log(path):
    """Leave one line of what was no crash, so that somebody who looks finds the real ones.
    Not while another window has the file open: Windows does not replace it then."""
    tmp = Path(f"{path}.{os.getpid()}.tmp")
    try:
        old = path.read_bytes()
        new = _NO_CRASH.sub(lambda m: b"(0x8001010d from Windows, %d times: not an error)\n\n"
                            % m[0].count(b'0x8001010d'), old)
        if new != old:
            tmp.write_bytes(new)
            if path.stat().st_size == len(old):         # else one has just written an error there
                os.replace(tmp, path)
    except OSError:
        pass
    with contextlib.suppress(OSError):
        tmp.unlink()


_crash_file = None          # kept open for faulthandler
_on_error_logged = None     # set by DicomViewer to show a status-bar notice


def _install_crash_logging():
    """Write uncaught exceptions and hard crashes to crash_log.txt.

    In the windowed EXE stderr is None, so tracebacks were simply lost.  With a
    custom sys.excepthook PyQt6 also stops aborting the whole app on an
    exception raised inside a slot; the error is logged and the viewer keeps
    running."""
    global _crash_file
    try:
        d = _app_data_dir()
        d.mkdir(parents=True, exist_ok=True)
        crash_path = d / 'crash_log.txt'
    except Exception:
        return

    def hook(etype, value, tb):
        text = ''.join(traceback.format_exception(etype, value, tb))
        try:
            with open(crash_path, 'a', encoding='utf-8') as f:
                f.write(f"\n=== {datetime.now():%Y-%m-%d %H:%M:%S}  "
                        f"{APP_NAME} v{APP_VERSION} ===\n{text}")
        except Exception:
            pass
        if sys.__stderr__ is not None:
            sys.__excepthook__(etype, value, tb)
        if _on_error_logged is not None:
            try:
                _on_error_logged(str(crash_path))
            except Exception:
                pass

    sys.excepthook = hook
    _tidy_crash_log(crash_path)
    try:
        import faulthandler
        _crash_file = open(crash_path, 'a', encoding='utf-8')
        faulthandler.enable(file=_crash_file)
    except Exception:
        pass


# {folder path or 'study:<uid>@<root>': (_as_they_are() of the files asked for, [(Path, ds), ...])}, most recent last.
# Bounded: with the library a session opens many studies, and each entry
# holds every header of one of them.
_header_cache: OrderedDict = OrderedDict()
_HEADER_CACHE_MAX = 6


def _as_they_are(paths):
    """-> [(path, (size, time) or None)].  Equal to that of before: the same files, and nothing
    was written over them.  The names alone do not tell: with those of another patient in their
    place, the headers that were read before would put the wrong name over the images."""
    def now(path):
        try:
            there = os.stat(path)
            return path, (there.st_size, there.st_mtime_ns)
        except OSError:
            return path, None
    with ThreadPoolExecutor(8) as pool:                 # several at a time: they can be on a slow drive
        return list(pool.map(now, paths))


try:
    from PyQt6.QtWidgets import (
        QApplication, QMainWindow, QWidget, QLabel,
        QHBoxLayout, QVBoxLayout, QGridLayout,
        QListWidget, QFileDialog, QMessageBox, QInputDialog,
        QToolBar, QToolButton, QMenu, QProgressBar,
        QListWidgetItem, QPushButton,
        QDialog, QTextBrowser, QDialogButtonBox, QStackedWidget, QStyle, QTabBar
    )
    from PyQt6.QtCore import (
        Qt, QObject, pyqtSignal, QSize, QEvent, QRect, QPoint, QTimer, QSignalBlocker,
        QTranslator, QSaveFile, QPointF, QRectF, QSizeF
    )
    from PyQt6.QtGui import (
        QImage, QPixmap, QPainter, QPen, QColor,
        QFont, QFontMetrics, QPalette, QAction, QKeySequence, QCursor, QIcon, QImageWriter,
        QPolygonF
    )
    import hv_marks as hvm
    import sqlite3
    from hv_library import Library, PORTABLE_NAME, _person_name
    from hv_library_ui import LibraryPage, as_image, STRINGS as _LIBRARY_STRINGS
    import hv_extend
    PYQT_OK = True
except ImportError:
    PYQT_OK = False


# ?????????????????????????????????????????????????????????????
#  i18n ??translations & LocaleManager
# ?????????????????????????????????????????????????????????????
_SETTINGS_PATH        = _app_data_dir() / 'settings.json'
# Old location (next to the script); still read so an existing choice carries over.
_LEGACY_SETTINGS_PATH = Path(__file__).with_name('settings.json')

_SHORTCUTS_HTML = {
    'ko': """
<h2 style='margin-bottom:4px;'>Keyboard &amp; Mouse Shortcuts</h2>
<table width='100%' cellspacing='0' cellpadding='0'><tr>
<td width='50%' valign='top' style='padding-right:20px;'>
<h3>📂 File</h3>
<table cellpadding='4'>
<tr><td><b>Ctrl+O</b></td><td>파일 열기</td></tr>
<tr><td><b>Ctrl+Shift+O</b></td><td>폴더 열기</td></tr>
<tr><td><b>Ctrl+S</b></td><td>활성 패널 저장</td></tr>
<tr><td><b>Ctrl+Shift+S</b></td><td>전체 패널 저장</td></tr>
<tr><td><b>Ctrl+Alt+S</b></td><td>영역을 골라 저장</td></tr>
<tr><td><b>Ctrl+Q</b></td><td>종료</td></tr>
</table>
<h3>📋 Clipboard</h3>
<table cellpadding='4'>
<tr><td><b>Ctrl+C</b></td><td>활성 패널 복사 (Copy Image)</td></tr>
<tr><td><b>Ctrl+Shift+C</b></td><td>전체 화면 복사 (Copy Screen)<br><span style='color:#888;'>활성 테두리·사이드바·툴바 자동 제외</span></td></tr>
<tr><td><b>Ctrl+Alt+C</b></td><td>영역 선택 복사 (Copy Area)<br><span style='color:#888;'>드래그로 사각형 선택, Esc 취소</span></td></tr>
</table>
<h3>⇔ 이미지 이동 (PPT 캡처용 — 오버랩 허용)</h3>
<table cellpadding='4'>
<tr><td><b>Shift + 좌클릭 드래그</b></td><td>패널을 가운데/바깥으로 이동<br>
<span style='color:#888;'>한 번에 한 축만 (가로 또는 세로) 작동<br>
오른쪽/아래 = 안쪽 (오버랩)<br>
왼쪽/위 = 바깥쪽 (갭 증가)<br>
부드럽게: 마우스 4px 당 1px 이동</span></td></tr>
<tr><td><b>Ctrl+G</b></td><td>Reset Position — Gap / Zoom / Pan / W/L 모두 리셋</td></tr>
<tr><td colspan='2' style='color:#888;'>수동 입력 (다른 환자 재사용): View → 이미지 이동 설정...</td></tr>
</table>
<h3>🖱️ Mouse</h3>
<table cellpadding='4'>
<tr><td><b>휠 스크롤</b></td><td>슬라이스 이동</td></tr>
<tr><td><b>Ctrl + 휠</b></td><td>확대 / 축소</td></tr>
<tr><td><b>가운데 버튼 드래그 ↕</b></td><td>확대 / 축소 (위로 = 확대)</td></tr>
<tr><td><b>좌클릭 드래그 ↕</b></td><td>슬라이스 이동 (10px = 1장)</td></tr>
<tr><td><b>좌클릭 드래그 (Panning ON)</b></td><td>영상 위치 이동</td></tr>
<tr><td><b>우클릭 드래그</b></td><td>W/L (↕) &amp; W/W (↔)</td></tr>
<tr><td><b>좌클릭 (Cross-ref ON)</b></td><td>해당 위치 크로스 지정</td></tr>
</table>
</td><td width='50%' valign='top' style='padding-left:20px; border-left:1px solid #444;'>
<h3>⊞ Layout</h3>
<table cellpadding='4'>
<tr><td><b>Ctrl+1</b></td><td>1 × 1 (단일 패널)</td></tr>
<tr><td><b>Ctrl+2</b></td><td>2 × 2</td></tr>
<tr><td><b>Ctrl+3</b></td><td>3 × 3</td></tr>
<tr><td colspan='2' style='color:#888;'>그 외 1×2, 1×3, 2×1, 2×3, 3×1, 3×2 — View → Layout 메뉴</td></tr>
<tr><td><b>Space</b></td><td>활성 패널 1×1 ↔ 직전 multi 토글</td></tr>
<tr><td><b>S</b></td><td>클립(다중 프레임 영상) 재생 / 정지</td></tr>
<tr><td><b>PgUp / PgDn</b></td><td>이전 / 다음 영상 (클립은 하나로 셈)</td></tr>
</table>
<h3>🖼️ Display</h3>
<table cellpadding='4'>
<tr><td><b>W</b></td><td>라이브러리 ↔ 뷰어 전환</td></tr>
<tr><td><b>Ctrl+W</b></td><td>현재 스터디 탭 닫기</td></tr>
<tr><td><b>C</b></td><td>닫기 선택: 다시 C(또는 Enter) = 이 환자만, A = 모든 환자, Esc = 취소</td></tr>
<tr><td><b>Ctrl+Tab</b></td><td>다음 탭 (Ctrl+Shift+Tab: 이전 탭)</td></tr>
<tr><td><b>T</b></td><td>표시 3단계 전환<br><span style='color:#888;'>태그+annotation → annotation만 → 모두 숨김</span></td></tr>
<tr><td><b>R</b></td><td>활성 패널 W/L 리셋 (zoom/pan은 유지)</td></tr>
<tr><td><b>Ctrl+G</b></td><td>Reset Position — 모든 패널의 Gap / Zoom / Pan / W/L 리셋</td></tr>
<tr><td><b>X</b></td><td>Cross-reference ON/OFF</td></tr>
<tr><td><b>P</b></td><td>Panning ON/OFF<br><span style='color:#888;'>좌클릭 드래그가 영상 이동이 됨<br>줌이나 갭 줄임 후 영상 위치 조정용</span></td></tr>
</table>
<h3>✏️ Annotation</h3>
<table cellpadding='4'>
<tr><td><b>Measure / Arrow / Text / ROI / Polygon</b></td><td>툴바 또는 Annotation 메뉴에서 선택 후 영상 위에 작성<br><span style='color:#888;'>저장되어 다음에 열 때도 나옵니다. 지우려면 우클릭</span></td></tr>
<tr><td><b>Polygon</b></td><td>윤곽을 끌어서 따라 그리거나, 한 점씩 클릭<br><span style='color:#888;'>닫기: 더블클릭, 첫 점 클릭, 우클릭, Enter · 한 점 취소: Backspace · 그만두기: Esc</span></td></tr>
<tr><td><b>ESC</b></td><td>현재 annotation tool 종료</td></tr>
<tr><td><b>기존 annotation 드래그</b></td><td>툴 선택 없이도 위치 수정<br><span style='color:#888;'>ROI/선/화살표/text를 잡아 이동, ROI는 이동 후 통계 재계산</span></td></tr>
<tr><td><b>측정값 박스 드래그</b></td><td>ROI 통계나 length 라벨 박스 위치만 이동</td></tr>
<tr><td><b>Delete</b></td><td>마지막 annotation 삭제</td></tr>
<tr><td><b>Ctrl+Z</b></td><td>annotation 되돌리기</td></tr>
<tr><td><b>CLR Ann / CLR All Ann</b></td><td>활성 패널의 시리즈 또는 이 탭 전체의 annotation 삭제</td></tr>
<tr><td><b>K</b></td><td>대표 영상으로 표시 / 해제</td></tr>
<tr><td><b>Shift+K</b></td><td>대표 영상만 보기 / 원래 시리즈로</td></tr>
</table>
<h3>⌨ Navigation</h3>
<table cellpadding='4'>
<tr><td><b>↑ / ←</b></td><td>이전 슬라이스</td></tr>
<tr><td><b>↓ / →</b></td><td>다음 슬라이스</td></tr>
</table>
</td></tr></table>
""",
    'en': """
<h2 style='margin-bottom:4px;'>Keyboard &amp; Mouse Shortcuts</h2>
<table width='100%' cellspacing='0' cellpadding='0'><tr>
<td width='50%' valign='top' style='padding-right:20px;'>
<h3>📂 File</h3>
<table cellpadding='4'>
<tr><td><b>Ctrl+O</b></td><td>Open file</td></tr>
<tr><td><b>Ctrl+Shift+O</b></td><td>Open folder</td></tr>
<tr><td><b>Ctrl+S</b></td><td>Save active panel</td></tr>
<tr><td><b>Ctrl+Shift+S</b></td><td>Save all panels</td></tr>
<tr><td><b>Ctrl+Alt+S</b></td><td>Save an area</td></tr>
<tr><td><b>Ctrl+Q</b></td><td>Quit</td></tr>
</table>
<h3>📋 Clipboard</h3>
<table cellpadding='4'>
<tr><td><b>Ctrl+C</b></td><td>Copy active panel</td></tr>
<tr><td><b>Ctrl+Shift+C</b></td><td>Copy full screen<br><span style='color:#888;'>Active border, sidebar &amp; toolbar excluded</span></td></tr>
<tr><td><b>Ctrl+Alt+C</b></td><td>Area copy<br><span style='color:#888;'>Drag to select, Esc to cancel</span></td></tr>
</table>
<h3>⇔ Image Offset (for PPT — overlap allowed)</h3>
<table cellpadding='4'>
<tr><td><b>Shift + left-drag</b></td><td>Move panel inward/outward<br>
<span style='color:#888;'>One axis at a time (H or V)<br>
Right/down = inward (overlap)<br>
Left/up = outward (gap increase)<br>
Smooth: 1px per 4px mouse</span></td></tr>
<tr><td><b>Ctrl+G</b></td><td>Reset Position — Gap / Zoom / Pan / W/L</td></tr>
<tr><td colspan='2' style='color:#888;'>Manual input: View → Image Offset...</td></tr>
</table>
<h3>🖱️ Mouse</h3>
<table cellpadding='4'>
<tr><td><b>Scroll wheel</b></td><td>Navigate slices</td></tr>
<tr><td><b>Ctrl + scroll</b></td><td>Zoom in / out</td></tr>
<tr><td><b>Middle button drag ↕</b></td><td>Zoom (up = in)</td></tr>
<tr><td><b>Left-drag ↕</b></td><td>Navigate slices (10px = 1)</td></tr>
<tr><td><b>Left-drag (Panning ON)</b></td><td>Move image</td></tr>
<tr><td><b>Right-drag</b></td><td>W/L (↕) &amp; W/W (↔)</td></tr>
<tr><td><b>Left-click (Cross-ref ON)</b></td><td>Set cross position</td></tr>
</table>
</td><td width='50%' valign='top' style='padding-left:20px; border-left:1px solid #444;'>
<h3>⊞ Layout</h3>
<table cellpadding='4'>
<tr><td><b>Ctrl+1</b></td><td>1 × 1 (single panel)</td></tr>
<tr><td><b>Ctrl+2</b></td><td>2 × 2</td></tr>
<tr><td><b>Ctrl+3</b></td><td>3 × 3</td></tr>
<tr><td colspan='2' style='color:#888;'>Others: 1×2, 1×3, 2×1, 2×3, 3×1, 3×2 — View → Layout</td></tr>
<tr><td><b>Space</b></td><td>Toggle active panel 1×1 ↔ multi</td></tr>
<tr><td><b>S</b></td><td>Play / stop a clip (multi-frame image)</td></tr>
<tr><td><b>PgUp / PgDn</b></td><td>Previous / next image (a clip counts as one)</td></tr>
</table>
<h3>🖼️ Display</h3>
<table cellpadding='4'>
<tr><td><b>W</b></td><td>Switch between the library and the viewer</td></tr>
<tr><td><b>Ctrl+W</b></td><td>Close the current study tab</td></tr>
<tr><td><b>C</b></td><td>Close…: C again (or Enter) = this patient only, A = all patients, Esc = cancel</td></tr>
<tr><td><b>Ctrl+Tab</b></td><td>Next tab (Ctrl+Shift+Tab: previous tab)</td></tr>
<tr><td><b>T</b></td><td>3-step display cycle<br><span style='color:#888;'>Tags+annotations → annotations only → hide both</span></td></tr>
<tr><td><b>R</b></td><td>Reset W/L of active panel (zoom/pan preserved)</td></tr>
<tr><td><b>Ctrl+G</b></td><td>Reset Position — all panels Gap / Zoom / Pan / W/L</td></tr>
<tr><td><b>X</b></td><td>Cross-reference ON/OFF</td></tr>
<tr><td><b>P</b></td><td>Panning ON/OFF<br><span style='color:#888;'>Left-drag moves image<br>Use after zoom or gap reduction</span></td></tr>
</table>
<h3>✏️ Annotation</h3>
<table cellpadding='4'>
<tr><td><b>Measure / Arrow / Text / ROI / Polygon</b></td><td>Select from toolbar or Annotation menu, then draw on the image<br><span style='color:#888;'>Kept, and there again when the study is opened. Right-click to delete one</span></td></tr>
<tr><td><b>Polygon</b></td><td>Drag along the outline, or click point by point<br><span style='color:#888;'>Close it: double-click, click the first point, right-click, Enter · One point back: Backspace · Cancel: Esc</span></td></tr>
<tr><td><b>ESC</b></td><td>Exit the current annotation tool</td></tr>
<tr><td><b>Drag existing annotation</b></td><td>Edit position without selecting a tool<br><span style='color:#888;'>Move ROI, line, arrow, or text directly; ROI statistics are recalculated after move</span></td></tr>
<tr><td><b>Drag value box</b></td><td>Move only the ROI statistics or length label box</td></tr>
<tr><td><b>Delete</b></td><td>Delete the last annotation</td></tr>
<tr><td><b>Ctrl+Z</b></td><td>Undo the last change to the annotations</td></tr>
<tr><td><b>CLR Ann / CLR All Ann</b></td><td>Delete the annotations in the series of the active panel, or in the whole tab</td></tr>
<tr><td><b>K</b></td><td>Mark as a key image / unmark</td></tr>
<tr><td><b>Shift+K</b></td><td>Key images only / back to the series</td></tr>
</table>
<h3>⌨ Navigation</h3>
<table cellpadding='4'>
<tr><td><b>↑ / ←</b></td><td>Previous slice</td></tr>
<tr><td><b>↓ / →</b></td><td>Next slice</td></tr>
</table>
</td></tr></table>
""",
    'es': """
<h2 style='margin-bottom:4px;'>Keyboard &amp; Mouse Shortcuts</h2>
<table width='100%' cellspacing='0' cellpadding='0'><tr>
<td width='50%' valign='top' style='padding-right:20px;'>
<h3>📂 File</h3>
<table cellpadding='4'>
<tr><td><b>Ctrl+O</b></td><td>Abrir archivo</td></tr>
<tr><td><b>Ctrl+Shift+O</b></td><td>Abrir carpeta</td></tr>
<tr><td><b>Ctrl+S</b></td><td>Guardar panel activo</td></tr>
<tr><td><b>Ctrl+Shift+S</b></td><td>Guardar todos los paneles</td></tr>
<tr><td><b>Ctrl+Alt+S</b></td><td>Guardar un área</td></tr>
<tr><td><b>Ctrl+Q</b></td><td>Salir</td></tr>
</table>
<h3>📋 Clipboard</h3>
<table cellpadding='4'>
<tr><td><b>Ctrl+C</b></td><td>Copiar panel activo</td></tr>
<tr><td><b>Ctrl+Shift+C</b></td><td>Copiar pantalla completa<br><span style='color:#888;'>Borde activo, barra lateral y herramientas excluidos</span></td></tr>
<tr><td><b>Ctrl+Alt+C</b></td><td>Copiar área<br><span style='color:#888;'>Arrastrar para seleccionar, Esc para cancelar</span></td></tr>
</table>
<h3>⇔ Desplazamiento de imagen (para PPT — superposición permitida)</h3>
<table cellpadding='4'>
<tr><td><b>Shift + arrastrar izq.</b></td><td>Mover panel hacia adentro/afuera<br>
<span style='color:#888;'>Un eje a la vez (H o V)<br>
Derecha/abajo = adentro (superposición)<br>
Izquierda/arriba = afuera (aumenta espacio)<br>
Suave: 1px por cada 4px de ratón</span></td></tr>
<tr><td><b>Ctrl+G</b></td><td>Reset Position — Gap / Zoom / Pan / W/L</td></tr>
<tr><td colspan='2' style='color:#888;'>Entrada manual: View → Ajuste de imagen...</td></tr>
</table>
</td><td width='50%' valign='top' style='padding-left:20px; border-left:1px solid #444;'>
<h3>⊞ Layout</h3>
<table cellpadding='4'>
<tr><td><b>Ctrl+1</b></td><td>1 × 1 (panel único)</td></tr>
<tr><td><b>Ctrl+2</b></td><td>2 × 2</td></tr>
<tr><td><b>Ctrl+3</b></td><td>3 × 3</td></tr>
<tr><td colspan='2' style='color:#888;'>Otros: 1×2, 1×3, 2×1, 2×3, 3×1, 3×2 — View → Layout</td></tr>
<tr><td><b>Space</b></td><td>Alternar panel activo 1×1 ↔ multi</td></tr>
<tr><td><b>S</b></td><td>Reproducir / detener un clip (imagen multicuadro)</td></tr>
<tr><td><b>PgUp / PgDn</b></td><td>Imagen anterior / siguiente (un clip cuenta como una)</td></tr>
</table>
<h3>🖼️ Display</h3>
<table cellpadding='4'>
<tr><td><b>W</b></td><td>Cambiar entre la biblioteca y el visor</td></tr>
<tr><td><b>Ctrl+W</b></td><td>Cerrar la pestaña del estudio actual</td></tr>
<tr><td><b>C</b></td><td>Cerrar…: C otra vez (o Enter) = solo este paciente, A = todos, Esc = cancelar</td></tr>
<tr><td><b>Ctrl+Tab</b></td><td>Pestaña siguiente (Ctrl+Shift+Tab: anterior)</td></tr>
<tr><td><b>T</b></td><td>Superposición DICOM ON/OFF (incluye WL/WW)</td></tr>
<tr><td><b>R</b></td><td>Reset W/L del panel activo (zoom/pan preservados)</td></tr>
<tr><td><b>Ctrl+G</b></td><td>Reset Position — todos los paneles Gap / Zoom / Pan / W/L</td></tr>
<tr><td><b>X</b></td><td>Cross-reference ON/OFF</td></tr>
<tr><td><b>P</b></td><td>Paneo ON/OFF<br><span style='color:#888;'>Arrastrar mueve la imagen<br>Usar tras zoom o reducción de espacio</span></td></tr>
</table>
<h3>🖱️ Mouse</h3>
<table cellpadding='4'>
<tr><td><b>Rueda</b></td><td>Navegar cortes</td></tr>
<tr><td><b>Ctrl + rueda</b></td><td>Zoom + / -</td></tr>
<tr><td><b>Botón central arrastrar ↕</b></td><td>Zoom (arriba = acercar)</td></tr>
<tr><td><b>Arrastrar izq. ↕</b></td><td>Navegar cortes (10px = 1)</td></tr>
<tr><td><b>Arrastrar izq. (Paneo ON)</b></td><td>Mover imagen</td></tr>
<tr><td><b>Arrastrar der.</b></td><td>W/L (↕) &amp; W/W (↔)</td></tr>
<tr><td><b>Clic izq. (Cross-ref ON)</b></td><td>Establecer posición cruzada</td></tr>
</table>
<h3>✏️ Annotation</h3>
<table cellpadding='4'>
<tr><td><b>Measure / Arrow / Text / ROI / Polygon</b></td><td>Elegir en la barra o en el menú Annotation y dibujar sobre la imagen<br><span style='color:#888;'>Se guardan y aparecen al volver a abrir el estudio. Clic derecho para eliminar una</span></td></tr>
<tr><td><b>Polygon</b></td><td>Arrastrar siguiendo el contorno, o hacer clic punto por punto<br><span style='color:#888;'>Cerrar: doble clic, clic en el primer punto, clic derecho, Intro · Un punto atrás: Retroceso · Cancelar: Esc</span></td></tr>
<tr><td><b>ESC</b></td><td>Salir de la herramienta actual</td></tr>
<tr><td><b>Arrastrar una anotación</b></td><td>Moverla sin elegir herramienta; las estadísticas se recalculan</td></tr>
<tr><td><b>Arrastrar el cuadro de valores</b></td><td>Mover solo el cuadro</td></tr>
<tr><td><b>Supr</b></td><td>Eliminar la última anotación</td></tr>
<tr><td><b>Ctrl+Z</b></td><td>Deshacer el último cambio en las anotaciones</td></tr>
<tr><td><b>CLR Ann / CLR All Ann</b></td><td>Eliminar las anotaciones de la serie del panel activo o de toda la pestaña</td></tr>
<tr><td><b>K</b></td><td>Marcar como imagen clave / desmarcar</td></tr>
<tr><td><b>Mayús+K</b></td><td>Solo imágenes clave / volver a la serie</td></tr>
</table>
<h3>⌨ Navigation</h3>
<table cellpadding='4'>
<tr><td><b>↑ / ←</b></td><td>Corte anterior</td></tr>
<tr><td><b>↓ / →</b></td><td>Corte siguiente</td></tr>
</table>
</td></tr></table>
""",
    'ja': """
<h2 style='margin-bottom:4px;'>Keyboard &amp; Mouse Shortcuts</h2>
<table width='100%' cellspacing='0' cellpadding='0'><tr>
<td width='50%' valign='top' style='padding-right:20px;'>
<h3>📂 File</h3>
<table cellpadding='4'>
<tr><td><b>Ctrl+O</b></td><td>ファイルを開く</td></tr>
<tr><td><b>Ctrl+Shift+O</b></td><td>フォルダを開く</td></tr>
<tr><td><b>Ctrl+S</b></td><td>アクティブパネルを保存</td></tr>
<tr><td><b>Ctrl+Shift+S</b></td><td>全パネルを保存</td></tr>
<tr><td><b>Ctrl+Alt+S</b></td><td>領域を保存</td></tr>
<tr><td><b>Ctrl+Q</b></td><td>終了</td></tr>
</table>
<h3>📋 Clipboard</h3>
<table cellpadding='4'>
<tr><td><b>Ctrl+C</b></td><td>アクティブパネルをコピー</td></tr>
<tr><td><b>Ctrl+Shift+C</b></td><td>全画面コピー<br><span style='color:#888;'>アクティブ枠・サイドバー・ツールバーを除外</span></td></tr>
<tr><td><b>Ctrl+Alt+C</b></td><td>領域コピー<br><span style='color:#888;'>ドラッグで選択、Escでキャンセル</span></td></tr>
</table>
<h3>⇔ 画像オフセット (PPT用 — オーバーラップ可)</h3>
<table cellpadding='4'>
<tr><td><b>Shift + 左ドラッグ</b></td><td>パネルを内側/外側に移動<br>
<span style='color:#888;'>一度に1軸のみ (水平または垂直)<br>
右/下 = 内側 (オーバーラップ)<br>
左/上 = 外側 (ギャップ増加)<br>
スムーズ: マウス4px = 1px移動</span></td></tr>
<tr><td><b>Ctrl+G</b></td><td>Reset Position — Gap / Zoom / Pan / W/L</td></tr>
<tr><td colspan='2' style='color:#888;'>手動入力: View → 画像オフセット設定...</td></tr>
</table>
</td><td width='50%' valign='top' style='padding-left:20px; border-left:1px solid #444;'>
<h3>⊞ Layout</h3>
<table cellpadding='4'>
<tr><td><b>Ctrl+1</b></td><td>1 × 1 (単一パネル)</td></tr>
<tr><td><b>Ctrl+2</b></td><td>2 × 2</td></tr>
<tr><td><b>Ctrl+3</b></td><td>3 × 3</td></tr>
<tr><td colspan='2' style='color:#888;'>その他: 1×2, 1×3, 2×1, 2×3, 3×1, 3×2 — View → Layout</td></tr>
<tr><td><b>Space</b></td><td>アクティブパネル 1×1 ↔ マルチ 切替</td></tr>
<tr><td><b>S</b></td><td>クリップ（マルチフレーム画像）の再生 / 停止</td></tr>
<tr><td><b>PgUp / PgDn</b></td><td>前 / 次の画像（クリップは 1 枚と数える）</td></tr>
</table>
<h3>🖼️ Display</h3>
<table cellpadding='4'>
<tr><td><b>W</b></td><td>ライブラリ ↔ ビューア切り替え</td></tr>
<tr><td><b>Ctrl+W</b></td><td>現在の検査タブを閉じる</td></tr>
<tr><td><b>C</b></td><td>閉じる対象を選択: もう一度 C (または Enter) = この患者だけ、A = すべての患者、Esc = キャンセル</td></tr>
<tr><td><b>Ctrl+Tab</b></td><td>次のタブ (Ctrl+Shift+Tab: 前のタブ)</td></tr>
<tr><td><b>T</b></td><td>DICOMタグオーバーレイ ON/OFF (WL/WW含む)</td></tr>
<tr><td><b>R</b></td><td>アクティブパネルのW/Lリセット (zoom/pan保持)</td></tr>
<tr><td><b>Ctrl+G</b></td><td>Reset Position — 全パネルのGap / Zoom / Pan / W/L</td></tr>
<tr><td><b>X</b></td><td>Cross-reference ON/OFF</td></tr>
<tr><td><b>P</b></td><td>パンモード ON/OFF<br><span style='color:#888;'>左ドラッグで画像移動<br>ズームやギャップ縮小後の位置調整用</span></td></tr>
</table>
<h3>🖱️ Mouse</h3>
<table cellpadding='4'>
<tr><td><b>ホイール</b></td><td>スライスナビゲーション</td></tr>
<tr><td><b>Ctrl + ホイール</b></td><td>ズーム + / -</td></tr>
<tr><td><b>中ボタンドラッグ ↕</b></td><td>ズーム (上 = 拡大)</td></tr>
<tr><td><b>左ドラッグ ↕</b></td><td>スライスナビゲーション (10px = 1枚)</td></tr>
<tr><td><b>左ドラッグ (パンON)</b></td><td>画像移動</td></tr>
<tr><td><b>右ドラッグ</b></td><td>W/L (↕) &amp; W/W (↔)</td></tr>
<tr><td><b>左クリック (Cross-ref ON)</b></td><td>クロス位置を指定</td></tr>
</table>
<h3>✏️ Annotation</h3>
<table cellpadding='4'>
<tr><td><b>Measure / Arrow / Text / ROI / Polygon</b></td><td>ツールバーまたは Annotation メニューで選び、画像の上に描く<br><span style='color:#888;'>保存され、次に開いたときも表示されます。右クリックで削除</span></td></tr>
<tr><td><b>Polygon</b></td><td>輪郭をドラッグしてなぞるか、1点ずつクリック<br><span style='color:#888;'>閉じる: ダブルクリック、最初の点をクリック、右クリック、Enter · 1点戻す: Backspace · 中止: Esc</span></td></tr>
<tr><td><b>ESC</b></td><td>現在のツールを終了</td></tr>
<tr><td><b>注釈をドラッグ</b></td><td>ツールを選ばずに移動 (統計は再計算)</td></tr>
<tr><td><b>計測値の枠をドラッグ</b></td><td>枠だけを移動</td></tr>
<tr><td><b>Delete</b></td><td>最後の注釈を削除</td></tr>
<tr><td><b>Ctrl+Z</b></td><td>注釈の変更を元に戻す</td></tr>
<tr><td><b>CLR Ann / CLR All Ann</b></td><td>アクティブパネルのシリーズ、またはタブ全体の注釈を削除</td></tr>
<tr><td><b>K</b></td><td>代表画像にする / 外す</td></tr>
<tr><td><b>Shift+K</b></td><td>代表画像だけを表示 / 元のシリーズへ</td></tr>
</table>
<h3>⌨ Navigation</h3>
<table cellpadding='4'>
<tr><td><b>↑ / ←</b></td><td>前のスライス</td></tr>
<tr><td><b>↓ / →</b></td><td>次のスライス</td></tr>
</table>
</td></tr></table>
""",
    'zh': """
<h2 style='margin-bottom:4px;'>Keyboard &amp; Mouse Shortcuts</h2>
<table width='100%' cellspacing='0' cellpadding='0'><tr>
<td width='50%' valign='top' style='padding-right:20px;'>
<h3>📂 File</h3>
<table cellpadding='4'>
<tr><td><b>Ctrl+O</b></td><td>打开文件</td></tr>
<tr><td><b>Ctrl+Shift+O</b></td><td>打开文件夹</td></tr>
<tr><td><b>Ctrl+S</b></td><td>保存活动面板</td></tr>
<tr><td><b>Ctrl+Shift+S</b></td><td>保存所有面板</td></tr>
<tr><td><b>Ctrl+Alt+S</b></td><td>保存区域</td></tr>
<tr><td><b>Ctrl+Q</b></td><td>退出</td></tr>
</table>
<h3>📋 Clipboard</h3>
<table cellpadding='4'>
<tr><td><b>Ctrl+C</b></td><td>复制活动面板</td></tr>
<tr><td><b>Ctrl+Shift+C</b></td><td>复制全屏<br><span style='color:#888;'>自动排除活动边框、侧边栏和工具栏</span></td></tr>
<tr><td><b>Ctrl+Alt+C</b></td><td>区域复制<br><span style='color:#888;'>拖动选择矩形，Esc取消</span></td></tr>
</table>
<h3>⇔ 图像偏移 (PPT截图用 — 允许重叠)</h3>
<table cellpadding='4'>
<tr><td><b>Shift + 左键拖动</b></td><td>向内/向外移动面板<br>
<span style='color:#888;'>每次仅操作一个轴 (水平或垂直)<br>
右/下 = 向内 (重叠)<br>
左/上 = 向外 (增大间距)<br>
平滑: 鼠标4px = 1px移动</span></td></tr>
<tr><td><b>Ctrl+G</b></td><td>Reset Position — Gap / Zoom / Pan / W/L</td></tr>
<tr><td colspan='2' style='color:#888;'>手动输入: View → 图像偏移设置...</td></tr>
</table>
</td><td width='50%' valign='top' style='padding-left:20px; border-left:1px solid #444;'>
<h3>⊞ Layout</h3>
<table cellpadding='4'>
<tr><td><b>Ctrl+1</b></td><td>1 × 1 (单面板)</td></tr>
<tr><td><b>Ctrl+2</b></td><td>2 × 2</td></tr>
<tr><td><b>Ctrl+3</b></td><td>3 × 3</td></tr>
<tr><td colspan='2' style='color:#888;'>其他: 1×2, 1×3, 2×1, 2×3, 3×1, 3×2 — View → Layout</td></tr>
<tr><td><b>Space</b></td><td>切换活动面板 1×1 ↔ 多面板</td></tr>
<tr><td><b>S</b></td><td>播放 / 停止片段（多帧图像）</td></tr>
<tr><td><b>PgUp / PgDn</b></td><td>上一幅 / 下一幅图像（片段算作一幅）</td></tr>
</table>
<h3>🖼️ Display</h3>
<table cellpadding='4'>
<tr><td><b>W</b></td><td>在资料库与查看器之间切换</td></tr>
<tr><td><b>Ctrl+W</b></td><td>关闭当前检查标签页</td></tr>
<tr><td><b>C</b></td><td>选择关闭范围：再按 C（或 Enter）= 仅此患者，A = 所有患者，Esc = 取消</td></tr>
<tr><td><b>Ctrl+Tab</b></td><td>下一个标签页（Ctrl+Shift+Tab：上一个）</td></tr>
<tr><td><b>T</b></td><td>DICOM标签叠加 ON/OFF (含WL/WW)</td></tr>
<tr><td><b>R</b></td><td>重置活动面板W/L (保留zoom/pan)</td></tr>
<tr><td><b>Ctrl+G</b></td><td>Reset Position — 所有面板的Gap / Zoom / Pan / W/L</td></tr>
<tr><td><b>X</b></td><td>交叉参考 ON/OFF</td></tr>
<tr><td><b>P</b></td><td>平移模式 ON/OFF<br><span style='color:#888;'>左键拖动移动图像<br>缩放或缩小间距后用于位置调整</span></td></tr>
</table>
<h3>🖱️ Mouse</h3>
<table cellpadding='4'>
<tr><td><b>滚轮</b></td><td>切换层面</td></tr>
<tr><td><b>Ctrl + 滚轮</b></td><td>放大 / 缩小</td></tr>
<tr><td><b>中键拖动 ↕</b></td><td>缩放 (向上 = 放大)</td></tr>
<tr><td><b>左键拖动 ↕</b></td><td>切换层面 (10px = 1层)</td></tr>
<tr><td><b>左键拖动 (平移ON)</b></td><td>移动图像</td></tr>
<tr><td><b>右键拖动</b></td><td>W/L (↕) &amp; W/W (↔)</td></tr>
<tr><td><b>左键单击 (交叉参考ON)</b></td><td>设置交叉位置</td></tr>
</table>
<h3>✏️ Annotation</h3>
<table cellpadding='4'>
<tr><td><b>Measure / Arrow / Text / ROI / Polygon</b></td><td>在工具栏或 Annotation 菜单中选择后在图像上绘制<br><span style='color:#888;'>会保存，下次打开时仍然显示。右键可删除</span></td></tr>
<tr><td><b>Polygon</b></td><td>沿轮廓拖动描绘，或逐点单击<br><span style='color:#888;'>闭合: 双击、单击第一个点、右键、Enter · 退回一点: Backspace · 取消: Esc</span></td></tr>
<tr><td><b>ESC</b></td><td>退出当前工具</td></tr>
<tr><td><b>拖动已有标注</b></td><td>无需选择工具即可移动 (统计值会重新计算)</td></tr>
<tr><td><b>拖动数值框</b></td><td>仅移动数值框</td></tr>
<tr><td><b>Delete</b></td><td>删除最后一个标注</td></tr>
<tr><td><b>Ctrl+Z</b></td><td>撤销标注的更改</td></tr>
<tr><td><b>CLR Ann / CLR All Ann</b></td><td>删除当前面板序列或整个标签页的标注</td></tr>
<tr><td><b>K</b></td><td>标记为关键图像 / 取消</td></tr>
<tr><td><b>Shift+K</b></td><td>仅看关键图像 / 返回原序列</td></tr>
</table>
<h3>⌨ Navigation</h3>
<table cellpadding='4'>
<tr><td><b>↑ / ←</b></td><td>上一层面</td></tr>
<tr><td><b>↓ / →</b></td><td>下一层面</td></tr>
</table>
</td></tr></table>
""",
}

_TRANSLATIONS = {
    'ko': {
        'panel_placeholder':    "시리즈 목록에서 더블클릭\n또는 파일/폴더를 여기에 드롭",
        'panel_video':          "동영상 압축(MPEG·H.264)으로 저장된 영상이라\n이 뷰어에서 열 수 없습니다",
        'panel_unreadable':     "이 영상은 읽을 수 없습니다",
        'clip_tip':             "재생 / 정지 (S), 끌어서 이동",
        'status_no_clip':       "활성 패널에 재생할 클립이 없습니다",
        'area_select_hint':     "✂️  영역을 좌클릭 드래그로 선택하세요  (Esc 취소)",
        'sidebar_tip':          "  더블클릭 → 활성 패널 로드  |  ▲ ▼ 휠로 스크롤",
        'status_initial':       "File 메뉴 또는 드래그&드롭으로 DICOM 폴더 열기  |  T: 태그  R: 리셋  Ctrl+C: 복사",
        'status_no_dicom_found':    "DICOM 파일을 찾지 못했습니다.",
        'status_no_dicom_readable': "읽을 수 있는 DICOM 파일 없음.",
        'status_need_folder':   "먼저 DICOM 폴더를 열어주세요.",
        'status_cross_on':      "✛  Cross-reference ON  —  커서 위치 자동 지정  |  좌클릭=위치 변경  |  X=끄기",
        'status_cross_off':     "✛  Cross-reference OFF",
        'status_panning_on':    "✋  Panning ON  —  좌클릭 드래그로 영상 위치 이동  |  슬라이스는 휠로  |  P 또는 R로 종료/리셋",
        'status_panning_off':   "✋  Panning OFF",
        'status_copy_image':    "✓  클립보드 복사 완료  —  PowerPoint에 Ctrl+V 로 붙여넣기",
        'status_copy_screen':   "✓  전체 패널 클립보드 복사 완료",
        'status_area_cancel':   "✂️  영역 캡처 취소",
        'status_zoom_1x1':      "🔍  1×1 확대  |  Space: 복원",
        'status_restore_multi': "↩  복원  |  Space: 다시 확대",
        'status_wl_reset':      "↺  W/L 리셋",
        'status_position_reset':"↺  Position 리셋  —  Gap / Zoom / Pan / W/L 초기화",
        'status_scanning':      "파일 목록 수집 중: {path}",
        'status_header_scan':   "헤더 스캔 중: {total}개 파일",
        'status_thumbnails':    "썸네일 생성 중: {n}개 시리즈",
        'status_1series':       "✓  1개 시리즈  ({n}개 이미지) — 픽셀은 표시 시 로드",
        'status_multi_series':  "✓  {n}개 이미지, {s}개 시리즈  —  처음 {p}개 {mode} 배치 완료",
        'status_multi_hint':    "  |  ◀ ▶ 페이지  T: 태그  R: 리셋",
        'status_layout':        "⊞  Layout {mode}  —  {shown}/{total} 시리즈 표시 중",
        'status_tags_on':       "🏷️  DICOM 태그 오버레이: ON  ✓",
        'status_tags_off':      "🏷️  DICOM 태그 오버레이: OFF",
        'status_restore_mode':  "↩  {mode} 복원  |  Space: 다시 확대",
        'status_area_done':     "✓  영역 캡처 완료  —  {w}×{h}px  |  PowerPoint에 Ctrl+V",
        'status_img_offset_drag':"⇔  이미지 이동: x={ox}px, y={oy}px  |  Shift+드래그(한 축씩)  |  Ctrl+G 리셋",
        'status_img_offset_set':"✓  이미지 이동: x={nx}px, y={ny}px",
        'status_saved':         "✓  저장: {path}",
        'save_bad_kind':        "저장하지 못했습니다. '{name}' 이름으로는 그림을 저장할 수 없습니다.\n이름 끝을 .png, .jpg, .bmp, .tif, .webp 중 하나로 적어 주세요.",
        'save_failed':          "저장하지 못했습니다: {path}\n{error}",
        'status_page_nav':      "✓  시리즈 {s}–{e} 표시 중  (p{page}/{total})  |  ◀ ▶ 로 페이지 이동",
        'status_page_error':    "⚠ 페이지 전환 오류: {e}",
        'menu_img_offset':      "⇔  이미지 이동 설정...",
        'dlg_error_title':      "오류",
        'dlg_no_dicom':         "읽을 수 있는 DICOM 파일을 찾지 못했습니다.",
        'dlg_offset_x_title':   "이미지 이동 X",
        'dlg_offset_x_label':   "가로 이동량 (픽셀)\n\n양수 = 패널이 바깥쪽으로 (갭 증가)\n음수 = 패널이 안쪽으로 (오버랩)\n0    = 격자 정렬\n\n범위: -2000 ~ 2000",
        'dlg_offset_y_title':   "이미지 이동 Y",
        'dlg_offset_y_label':   "세로 이동량 (픽셀)\n\n양수 = 패널이 바깥쪽으로 (갭 증가)\n음수 = 패널이 안쪽으로 (오버랩)\n0    = 격자 정렬\n\n범위: -2000 ~ 2000",
        'about_desc':           "강의 자료(PPT) 제작을 위한 가볍고 빠른 DICOM 뷰어",
        'status_error_logged':  "⚠  오류가 발생해 기록했습니다: {path}",
        'tab_library':          "📚 라이브러리",
        'tab_viewer':           "뷰어",
        'tab_patients':         "{name} ({n}명)",
        'tab_close':            "탭 닫기",
        'tab_close_tip':        "탭 닫기 (Ctrl+W)",
        'tab_close_others':     "다른 탭 모두 닫기",
        'tab_close_all':        "모든 탭 닫기",
        'tab_close_one':        "이 환자만 닫기",
        'tab_close_every':      "모든 환자 닫기 ({n})",
        'mark_deleted':         "주석을 지웠습니다. Ctrl+Z로 되돌립니다.",
        'mark_cleared':         "주석 {n}개를 지웠습니다. Ctrl+Z로 되돌립니다.",
        'mark_text_title':      "글자 주석",
        'mark_text_label':      "영상에 적을 글:",
        'mark_delete':          "지우기",
        'mark_clear_title':     "주석 지우기",
        'mark_clear_ask':       "주석 {n}개를 지울까요? 저장된 것도 지워집니다.\n\n잠시 감추기만 하려면 T를 누르세요. 한 번에 태그, 두 번에 주석까지 꺼집니다.",
        'mark_none':            "지울 주석이 없습니다.",
        'mark_undone':          "되돌렸습니다.",
        'mark_no_undo':         "되돌릴 것이 없습니다.",
        'mark_not_saved':       "주석을 저장하지 못했습니다({error}). 다음에 주석을 고칠 때 다시 시도합니다.",
        'ext_failed':           "{name}에서 오류가 났습니다. 뷰어의 다른 기능은 그대로 쓸 수 있습니다.",
        'mark_outline':         "윤곽을 끌어서 따라 그리거나, 한 점씩 클릭하고 더블클릭으로 닫습니다.  Backspace: 한 점 취소  Esc: 그만두기",
        'key_on':               "대표 영상으로 표시했습니다.  Shift+K: 대표 영상만 보기",
        'key_off':              "대표 영상 표시를 지웠습니다.",
        'key_none':             "이 스터디에 대표 영상이 없습니다. 영상에서 K를 누르면 표시됩니다.",
        'key_shown':            "대표 영상 {n}장만 봅니다.  Shift+K: 원래 시리즈로",
        'key_back':             "원래 시리즈로 돌아왔습니다.",
        'key_button':           "★ 대표 영상 {n}",
        'key_button_tip':       "대표 영상만 넘겨 보기 / 원래 시리즈로 (Shift+K)",
        'btn_ok':               "확인",
        'btn_yes':              "예(&Y)",
        'btn_no':               "아니요(&N)",
        'btn_cancel':           "취소",
        'tab_limit_title':      "열린 탭이 많습니다",
        'tab_limit_body':       "스터디 탭은 {n}개까지 열 수 있습니다.\n\n가장 오래 보지 않은 탭을 닫고 열까요?\n{name}",
        'status_tab_switched':  "이미 열려 있는 탭으로 이동했습니다: {name}",
        'status_loading_busy':  "불러오는 중입니다. 끝난 뒤에 다시 열어 주세요.",
    },
    'en': {
        'panel_placeholder':    "Double-click in series list\nor drop file / folder here",
        'panel_video':          "This image is stored as compressed video (MPEG, H.264),\nwhich this viewer cannot open",
        'panel_unreadable':     "This image cannot be read",
        'clip_tip':             "Play / stop (S), drag to move",
        'status_no_clip':       "No clip to play in the active panel",
        'area_select_hint':     "✂️  Click and drag to select area  (Esc to cancel)",
        'sidebar_tip':          "  Double-click → load to active panel  |  ▲ ▼ scroll",
        'status_initial':       "Open DICOM folder via File menu or drag & drop  |  T: Tags  R: Reset  Ctrl+C: Copy",
        'status_no_dicom_found':    "No DICOM files found.",
        'status_no_dicom_readable': "No readable DICOM files.",
        'status_need_folder':   "Please open a DICOM folder first.",
        'status_cross_on':      "✛  Cross-reference ON  —  cursor auto-positioned  |  left-click=change position  |  X=off",
        'status_cross_off':     "✛  Cross-reference OFF",
        'status_panning_on':    "✋  Panning ON  —  left-drag to move image  |  scroll for slices  |  P or R to exit/reset",
        'status_panning_off':   "✋  Panning OFF",
        'status_copy_image':    "✓  Copied to clipboard  —  Ctrl+V to paste into PowerPoint",
        'status_copy_screen':   "✓  All panels copied to clipboard",
        'status_area_cancel':   "✂️  Area capture cancelled",
        'status_zoom_1x1':      "🔍  1×1 zoom  |  Space: restore",
        'status_restore_multi': "↩  Restored  |  Space: zoom again",
        'status_wl_reset':      "↺  W/L reset",
        'status_position_reset':"↺  Position reset  —  Gap / Zoom / Pan / W/L initialized",
        'status_scanning':      "Collecting files: {path}",
        'status_header_scan':   "Scanning headers: {total} files",
        'status_thumbnails':    "Generating thumbnails: {n} series",
        'status_1series':       "✓  1 series  ({n} images) — pixels loaded on display",
        'status_multi_series':  "✓  {n} images, {s} series  —  first {p} placed in {mode}",
        'status_multi_hint':    "  |  ◀ ▶ pages  T: Tags  R: Reset",
        'status_layout':        "⊞  Layout {mode}  —  {shown}/{total} series displayed",
        'status_tags_on':       "🏷️  DICOM tag overlay: ON  ✓",
        'status_tags_off':      "🏷️  DICOM tag overlay: OFF",
        'status_restore_mode':  "↩  {mode} restored  |  Space: zoom again",
        'status_area_done':     "✓  Area captured  —  {w}×{h}px  |  Ctrl+V in PowerPoint",
        'status_img_offset_drag':"⇔  Image offset: x={ox}px, y={oy}px  |  Shift+drag (one axis)  |  Ctrl+G reset",
        'status_img_offset_set':"✓  Image offset: x={nx}px, y={ny}px",
        'status_saved':         "✓  Saved: {path}",
        'save_bad_kind':        "Not saved: a picture cannot be written as '{name}'.\nPlease end the name with .png, .jpg, .bmp, .tif or .webp.",
        'save_failed':          "Not saved: {path}\n{error}",
        'status_page_nav':      "✓  Series {s}–{e} displayed  (p{page}/{total})  |  ◀ ▶ for pages",
        'status_page_error':    "⚠ Page navigation error: {e}",
        'menu_img_offset':      "⇔  Image Offset...",
        'dlg_error_title':      "Error",
        'dlg_no_dicom':         "No readable DICOM files found.",
        'dlg_offset_x_title':   "Image Offset X",
        'dlg_offset_x_label':   "Horizontal offset (pixels)\n\nPositive = panels outward (gap increase)\nNegative = panels inward (overlap)\n0        = grid alignment\n\nRange: -2000 ~ 2000",
        'dlg_offset_y_title':   "Image Offset Y",
        'dlg_offset_y_label':   "Vertical offset (pixels)\n\nPositive = panels outward (gap increase)\nNegative = panels inward (overlap)\n0        = grid alignment\n\nRange: -2000 ~ 2000",
        'about_desc':           "A lightweight, fast DICOM viewer for creating lecture slides",
        'status_error_logged':  "⚠  An error occurred and was logged: {path}",
        'tab_library':          "📚 Library",
        'tab_viewer':           "Viewer",
        'tab_patients':         "{name} ({n} patients)",
        'tab_close':            "Close tab",
        'tab_close_tip':        "Close tab (Ctrl+W)",
        'tab_close_others':     "Close other tabs",
        'tab_close_all':        "Close all tabs",
        'tab_close_one':        "Close this patient only",
        'tab_close_every':      "Close all patients ({n})",
        'mark_deleted':         "Annotation deleted. Ctrl+Z brings it back.",
        'mark_cleared':         "Annotations deleted: {n}. Ctrl+Z brings them back.",
        'mark_text_title':      "Text annotation",
        'mark_text_label':      "Text on the image:",
        'mark_delete':          "Delete",
        'mark_clear_title':     "Delete annotations",
        'mark_clear_ask':       "Delete the annotations ({n})? What was saved is deleted, too.\n\nTo hide them for now, press T: once for the tags, twice for the annotations as well.",
        'mark_none':            "There are no annotations to delete.",
        'mark_undone':          "Undone.",
        'mark_no_undo':         "There is nothing to undo.",
        'mark_not_saved':       "The annotations could not be saved ({error}). This is tried again with the next one.",
        'ext_failed':           "There was an error in {name}. The rest of the viewer works as before.",
        'mark_outline':         "Drag along the outline, or click point by point and double-click to close it.  Backspace: one point back  Esc: cancel",
        'key_on':               "Marked as a key image.  Shift+K: key images only",
        'key_off':              "No longer a key image.",
        'key_none':             "This study has no key images. Press K on an image to mark it.",
        'key_shown':            "Key images only ({n}).  Shift+K: back to the series",
        'key_back':             "Back in the series.",
        'key_button':           "★ Key images {n}",
        'key_button_tip':       "Key images only / back to the series (Shift+K)",
        'btn_ok':               "OK",
        'btn_yes':              "&Yes",
        'btn_no':               "&No",
        'btn_cancel':           "Cancel",
        'tab_limit_title':      "Many tabs are open",
        'tab_limit_body':       "Up to {n} study tabs can be open.\n\nClose the tab you have not looked at for the longest and open this one?\n{name}",
        'status_tab_switched':  "Already open: switched to its tab ({name})",
        'status_loading_busy':  "Still loading. Open it again when this has finished.",
    },
    'es': {
        'panel_placeholder':    "Doble clic en la lista de series\no arrastre archivo/carpeta aquí",
        'panel_video':          "Esta imagen está guardada como vídeo comprimido (MPEG, H.264)\ny este visor no puede abrirla",
        'panel_unreadable':     "No se puede leer esta imagen",
        'clip_tip':             "Reproducir / detener (S), arrastrar para mover",
        'status_no_clip':       "No hay ningún clip en el panel activo",
        'area_select_hint':     "✂️  Arrastre para seleccionar área  (Esc para cancelar)",
        'sidebar_tip':          "  Doble clic → cargar en panel activo  |  ▲ ▼ desplazar",
        'status_initial':       "Abrir carpeta DICOM desde menú Archivo o arrastrar y soltar  |  T: Etiquetas  R: Reset  Ctrl+C: Copiar",
        'status_no_dicom_found':    "No se encontraron archivos DICOM.",
        'status_no_dicom_readable': "Sin archivos DICOM legibles.",
        'status_need_folder':   "Por favor, abra primero una carpeta DICOM.",
        'status_cross_on':      "✛  Referencia cruzada ON  —  cursor posicionado  |  clic izq.=cambiar posición  |  X=apagar",
        'status_cross_off':     "✛  Referencia cruzada OFF",
        'status_panning_on':    "✋  Paneo ON  —  arrastrar para mover imagen  |  rueda para cortes  |  P/R para salir/reset",
        'status_panning_off':   "✋  Paneo OFF",
        'status_copy_image':    "✓  Copiado al portapapeles  —  Ctrl+V para pegar en PowerPoint",
        'status_copy_screen':   "✓  Todos los paneles copiados",
        'status_area_cancel':   "✂️  Captura de área cancelada",
        'status_zoom_1x1':      "🔍  Zoom 1×1  |  Espacio: restaurar",
        'status_restore_multi': "↩  Restaurado  |  Espacio: ampliar de nuevo",
        'status_wl_reset':      "↺  W/L reiniciado",
        'status_position_reset':"↺  Posición reiniciada  —  Gap / Zoom / Pan / W/L inicializados",
        'status_scanning':      "Recopilando archivos: {path}",
        'status_header_scan':   "Escaneando cabeceras: {total} archivos",
        'status_thumbnails':    "Generando miniaturas: {n} series",
        'status_1series':       "✓  1 serie  ({n} imágenes) — píxeles cargados al mostrar",
        'status_multi_series':  "✓  {n} imágenes, {s} series  —  primeras {p} en {mode}",
        'status_multi_hint':    "  |  ◀ ▶ páginas  T: Etiquetas  R: Reset",
        'status_layout':        "⊞  Layout {mode}  —  {shown}/{total} series mostradas",
        'status_tags_on':       "🏷️  Superposición DICOM: ON  ✓",
        'status_tags_off':      "🏷️  Superposición DICOM: OFF",
        'status_restore_mode':  "↩  {mode} restaurado  |  Espacio: ampliar de nuevo",
        'status_area_done':     "✓  Área capturada  —  {w}×{h}px  |  Ctrl+V en PowerPoint",
        'status_img_offset_drag':"⇔  Desplazamiento: x={ox}px, y={oy}px  |  Shift+arrastrar (un eje)  |  Ctrl+G reset",
        'status_img_offset_set':"✓  Desplazamiento: x={nx}px, y={ny}px",
        'status_saved':         "✓  Guardado: {path}",
        'save_bad_kind':        "No se ha guardado: no se puede escribir una imagen como '{name}'.\nTermine el nombre en .png, .jpg, .bmp, .tif o .webp.",
        'save_failed':          "No se ha guardado: {path}\n{error}",
        'status_page_nav':      "✓  Series {s}–{e} mostradas  (p{page}/{total})  |  ◀ ▶ para páginas",
        'status_page_error':    "⚠ Error de navegación: {e}",
        'menu_img_offset':      "⇔  Ajuste de imagen...",
        'dlg_error_title':      "Error",
        'dlg_no_dicom':         "No se encontraron archivos DICOM legibles.",
        'dlg_offset_x_title':   "Desplazamiento X",
        'dlg_offset_x_label':   "Desplazamiento horizontal (píxeles)\n\nPositivo = paneles hacia afuera (aumenta espacio)\nNegativo = paneles hacia adentro (superposición)\n0        = alineación de cuadrícula\n\nRango: -2000 ~ 2000",
        'dlg_offset_y_title':   "Desplazamiento Y",
        'dlg_offset_y_label':   "Desplazamiento vertical (píxeles)\n\nPositivo = paneles hacia afuera (aumenta espacio)\nNegativo = paneles hacia adentro (superposición)\n0        = alineación de cuadrícula\n\nRango: -2000 ~ 2000",
        'about_desc':           "Visor DICOM ligero y rápido para crear materiales de clase",
        'status_error_logged':  "⚠  Se produjo un error y se registró en: {path}",
        'tab_library':          "📚 Biblioteca",
        'tab_viewer':           "Visor",
        'tab_patients':         "{name} ({n} pacientes)",
        'tab_close':            "Cerrar pestaña",
        'tab_close_tip':        "Cerrar pestaña (Ctrl+W)",
        'tab_close_others':     "Cerrar las demás pestañas",
        'tab_close_all':        "Cerrar todas las pestañas",
        'tab_close_one':        "Cerrar solo este paciente",
        'tab_close_every':      "Cerrar todos los pacientes ({n})",
        'mark_deleted':         "Anotación eliminada. Ctrl+Z la recupera.",
        'mark_cleared':         "Anotaciones eliminadas: {n}. Ctrl+Z las recupera.",
        'mark_text_title':      "Anotación de texto",
        'mark_text_label':      "Texto sobre la imagen:",
        'mark_delete':          "Eliminar",
        'mark_clear_title':     "Eliminar anotaciones",
        'mark_clear_ask':       "¿Eliminar las anotaciones ({n})? También se elimina lo guardado.\n\nPara ocultarlas por ahora, pulse T: una vez oculta los datos DICOM, dos veces también las anotaciones.",
        'mark_none':            "No hay anotaciones que eliminar.",
        'mark_undone':          "Deshecho.",
        'mark_no_undo':         "No hay nada que deshacer.",
        'mark_not_saved':       "No se pudieron guardar las anotaciones ({error}). Se intentará de nuevo con la próxima.",
        'ext_failed':           "Se produjo un error en {name}. El resto del visor funciona como antes.",
        'mark_outline':         "Arrastre siguiendo el contorno, o haga clic punto por punto y doble clic para cerrarlo.  Retroceso: un punto atrás  Esc: cancelar",
        'key_on':               "Marcada como imagen clave.  Mayús+K: solo imágenes clave",
        'key_off':              "Ya no es una imagen clave.",
        'key_none':             "Este estudio no tiene imágenes clave. Pulse K en una imagen para marcarla.",
        'key_shown':            "Solo imágenes clave ({n}).  Mayús+K: volver a la serie",
        'key_back':             "De vuelta en la serie.",
        'key_button':           "★ Imágenes clave {n}",
        'key_button_tip':       "Solo imágenes clave / volver a la serie (Mayús+K)",
        'btn_ok':               "Aceptar",
        'btn_yes':              "&Sí",
        'btn_no':               "&No",
        'btn_cancel':           "Cancelar",
        'tab_limit_title':      "Hay muchas pestañas abiertas",
        'tab_limit_body':       "Se pueden abrir hasta {n} pestañas de estudios.\n\n¿Cerrar la pestaña que lleva más tiempo sin verse y abrir esta?\n{name}",
        'status_tab_switched':  "Ya estaba abierto: se cambió a su pestaña ({name})",
        'status_loading_busy':  "Aún se está cargando. Ábralo de nuevo cuando termine.",
    },
    'ja': {
        'panel_placeholder':    "シリーズ一覧でダブルクリック\nまたはファイル/フォルダをドロップ",
        'panel_video':          "動画圧縮（MPEG・H.264）で保存された画像のため\nこのビューアでは開けません",
        'panel_unreadable':     "この画像は読み込めません",
        'clip_tip':             "再生 / 停止 (S)、ドラッグで移動",
        'status_no_clip':       "アクティブパネルに再生できるクリップがありません",
        'area_select_hint':     "✂️  ドラッグで領域を選択  (Esc でキャンセル)",
        'sidebar_tip':          "  ダブルクリック → アクティブパネルに読み込む  |  ▲ ▼ スクロール",
        'status_initial':       "Fileメニューまたはドラッグ&ドロップでDICOMフォルダを開く  |  T: タグ  R: リセット  Ctrl+C: コピー",
        'status_no_dicom_found':    "DICOMファイルが見つかりません。",
        'status_no_dicom_readable': "読み取れるDICOMファイルがありません。",
        'status_need_folder':   "先にDICOMフォルダを開いてください。",
        'status_cross_on':      "✛  クロスリファレンス ON  —  カーソル自動配置  |  左クリック=位置変更  |  X=オフ",
        'status_cross_off':     "✛  クロスリファレンス OFF",
        'status_panning_on':    "✋  パンモード ON  —  左ドラッグで画像移動  |  ホイールでスライス  |  P/Rで終了/リセット",
        'status_panning_off':   "✋  パンモード OFF",
        'status_copy_image':    "✓  クリップボードにコピー完了  —  PowerPointでCtrl+Vで貼り付け",
        'status_copy_screen':   "✓  全パネルをクリップボードにコピー完了",
        'status_area_cancel':   "✂️  領域キャプチャをキャンセル",
        'status_zoom_1x1':      "🔍  1×1ズーム  |  Space: 復元",
        'status_restore_multi': "↩  復元  |  Space: 再拡大",
        'status_wl_reset':      "↺  W/L リセット",
        'status_position_reset':"↺  位置リセット  —  Gap / Zoom / Pan / W/L を初期化",
        'status_scanning':      "ファイル収集中: {path}",
        'status_header_scan':   "ヘッダースキャン中: {total}ファイル",
        'status_thumbnails':    "サムネイル生成中: {n}シリーズ",
        'status_1series':       "✓  1シリーズ  ({n}画像) — ピクセルは表示時に読み込み",
        'status_multi_series':  "✓  {n}画像, {s}シリーズ  —  最初の{p}個を{mode}に配置完了",
        'status_multi_hint':    "  |  ◀ ▶ ページ  T: タグ  R: リセット",
        'status_layout':        "⊞  レイアウト {mode}  —  {shown}/{total} シリーズ表示中",
        'status_tags_on':       "🏷️  DICOMタグオーバーレイ: ON  ✓",
        'status_tags_off':      "🏷️  DICOMタグオーバーレイ: OFF",
        'status_restore_mode':  "↩  {mode} 復元  |  Space: 再拡大",
        'status_area_done':     "✓  領域キャプチャ完了  —  {w}×{h}px  |  PowerPointでCtrl+V",
        'status_img_offset_drag':"⇔  画像オフセット: x={ox}px, y={oy}px  |  Shift+ドラッグ(1軸ずつ)  |  Ctrl+G リセット",
        'status_img_offset_set':"✓  画像オフセット: x={nx}px, y={ny}px",
        'status_saved':         "✓  保存: {path}",
        'save_bad_kind':        "保存できませんでした。「{name}」という名前では画像を保存できません。\n名前の最後を .png、.jpg、.bmp、.tif、.webp のいずれかにしてください。",
        'save_failed':          "保存できませんでした: {path}\n{error}",
        'status_page_nav':      "✓  シリーズ {s}–{e} 表示中  (p{page}/{total})  |  ◀ ▶ ページ移動",
        'status_page_error':    "⚠ ページ移動エラー: {e}",
        'menu_img_offset':      "⇔  画像オフセット設定...",
        'dlg_error_title':      "エラー",
        'dlg_no_dicom':         "読み取れるDICOMファイルが見つかりません。",
        'dlg_offset_x_title':   "画像オフセット X",
        'dlg_offset_x_label':   "水平移動量 (ピクセル)\n\n正の値 = パネルを外側に (ギャップ増加)\n負の値 = パネルを内側に (オーバーラップ)\n0      = グリッド整列\n\n範囲: -2000 ~ 2000",
        'dlg_offset_y_title':   "画像オフセット Y",
        'dlg_offset_y_label':   "垂直移動量 (ピクセル)\n\n正の値 = パネルを外側に (ギャップ増加)\n負の値 = パネルを内側に (オーバーラップ)\n0      = グリッド整列\n\n範囲: -2000 ~ 2000",
        'about_desc':           "講義スライド作成のための軽量・高速DICOMビューア",
        'status_error_logged':  "⚠  エラーが発生し、記録しました: {path}",
        'tab_library':          "📚 ライブラリ",
        'tab_viewer':           "ビューア",
        'tab_patients':         "{name}（{n}名）",
        'tab_close':            "タブを閉じる",
        'tab_close_tip':        "タブを閉じる (Ctrl+W)",
        'tab_close_others':     "他のタブをすべて閉じる",
        'tab_close_all':        "すべてのタブを閉じる",
        'tab_close_one':        "この患者だけ閉じる",
        'tab_close_every':      "すべての患者を閉じる ({n})",
        'mark_deleted':         "注釈を削除しました。Ctrl+Zで元に戻せます。",
        'mark_cleared':         "注釈{n}個を削除しました。Ctrl+Zで元に戻せます。",
        'mark_text_title':      "文字の注釈",
        'mark_text_label':      "画像に書く文字:",
        'mark_delete':          "削除",
        'mark_clear_title':     "注釈の削除",
        'mark_clear_ask':       "注釈{n}個を削除しますか？保存されたものも削除されます。\n\n一時的に隠すだけなら T を押してください。1回でタグ、2回で注釈も消えます。",
        'mark_none':            "削除する注釈がありません。",
        'mark_undone':          "元に戻しました。",
        'mark_no_undo':         "元に戻すものがありません。",
        'mark_not_saved':       "注釈を保存できませんでした({error})。次に注釈を変更したときに再試行します。",
        'ext_failed':           "{name}でエラーが発生しました。ビューアのほかの機能はそのまま使えます。",
        'mark_outline':         "輪郭をドラッグしてなぞるか、1点ずつクリックしてダブルクリックで閉じます。  Backspace: 1点戻す  Esc: 中止",
        'key_on':               "代表画像にしました。  Shift+K: 代表画像だけを表示",
        'key_off':              "代表画像の印を外しました。",
        'key_none':             "この検査に代表画像はありません。画像の上で K を押すと印が付きます。",
        'key_shown':            "代表画像{n}枚だけを表示しています。  Shift+K: 元のシリーズへ",
        'key_back':             "元のシリーズに戻りました。",
        'key_button':           "★ 代表画像 {n}",
        'key_button_tip':       "代表画像だけを表示 / 元のシリーズへ (Shift+K)",
        'btn_ok':               "OK",
        'btn_yes':              "はい(&Y)",
        'btn_no':               "いいえ(&N)",
        'btn_cancel':           "キャンセル",
        'tab_limit_title':      "開いているタブが多すぎます",
        'tab_limit_body':       "検査タブは {n} 個まで開けます。\n\n最も長く表示していないタブを閉じて開きますか？\n{name}",
        'status_tab_switched':  "すでに開いているタブに切り替えました: {name}",
        'status_loading_busy':  "読み込み中です。完了してからもう一度開いてください。",
    },
    'zh': {
        'panel_placeholder':    "双击系列列表\n或将文件/文件夹拖放至此",
        'panel_video':          "此图像以视频压缩格式（MPEG、H.264）存储，\n本查看器无法打开",
        'panel_unreadable':     "无法读取此图像",
        'clip_tip':             "播放 / 停止 (S)，拖动可移动",
        'status_no_clip':       "活动面板中没有可播放的片段",
        'area_select_hint':     "✂️  拖动鼠标选择区域  (Esc 取消)",
        'sidebar_tip':          "  双击 → 加载到活动面板  |  ▲ ▼ 滚动",
        'status_initial':       "通过File菜单或拖放方式打开DICOM文件夹  |  T: 标签  R: 重置  Ctrl+C: 复制",
        'status_no_dicom_found':    "未找到DICOM文件。",
        'status_no_dicom_readable': "没有可读取的DICOM文件。",
        'status_need_folder':   "请先打开DICOM文件夹。",
        'status_cross_on':      "✛  交叉参考 ON  —  自动定位光标  |  左键单击=更改位置  |  X=关闭",
        'status_cross_off':     "✛  交叉参考 OFF",
        'status_panning_on':    "✋  平移模式 ON  —  左键拖动移动图像  |  滚轮切换层面  |  P/R退出/重置",
        'status_panning_off':   "✋  平移模式 OFF",
        'status_copy_image':    "✓  已复制到剪贴板  —  在PowerPoint中Ctrl+V粘贴",
        'status_copy_screen':   "✓  所有面板已复制到剪贴板",
        'status_area_cancel':   "✂️  区域截图已取消",
        'status_zoom_1x1':      "🔍  1×1放大  |  Space: 还原",
        'status_restore_multi': "↩  已还原  |  Space: 再次放大",
        'status_wl_reset':      "↺  W/L 已重置",
        'status_position_reset':"↺  位置重置  —  Gap / Zoom / Pan / W/L 已初始化",
        'status_scanning':      "收集文件中: {path}",
        'status_header_scan':   "扫描文件头: {total}个文件",
        'status_thumbnails':    "生成缩略图: {n}个系列",
        'status_1series':       "✓  1个系列  ({n}幅图像) — 显示时加载像素",
        'status_multi_series':  "✓  {n}幅图像, {s}个系列  —  前{p}个已排列至{mode}",
        'status_multi_hint':    "  |  ◀ ▶ 翻页  T: 标签  R: 重置",
        'status_layout':        "⊞  布局 {mode}  —  显示 {shown}/{total} 个系列",
        'status_tags_on':       "🏷️  DICOM标签叠加: ON  ✓",
        'status_tags_off':      "🏷️  DICOM标签叠加: OFF",
        'status_restore_mode':  "↩  {mode} 已还原  |  Space: 再次放大",
        'status_area_done':     "✓  区域截图完成  —  {w}×{h}px  |  在PowerPoint中Ctrl+V",
        'status_img_offset_drag':"⇔  图像偏移: x={ox}px, y={oy}px  |  Shift+拖动(单轴)  |  Ctrl+G重置",
        'status_img_offset_set':"✓  图像偏移: x={nx}px, y={ny}px",
        'status_saved':         "✓  已保存: {path}",
        'save_bad_kind':        "未能保存：图像无法以“{name}”为名保存。\n请将文件名以 .png、.jpg、.bmp、.tif 或 .webp 结尾。",
        'save_failed':          "未能保存: {path}\n{error}",
        'status_page_nav':      "✓  显示系列 {s}–{e}  (p{page}/{total})  |  ◀ ▶ 翻页",
        'status_page_error':    "⚠ 页面切换错误: {e}",
        'menu_img_offset':      "⇔  图像偏移设置...",
        'dlg_error_title':      "错误",
        'dlg_no_dicom':         "未找到可读取的DICOM文件。",
        'dlg_offset_x_title':   "图像偏移 X",
        'dlg_offset_x_label':   "水平偏移量（像素）\n\n正值 = 面板向外（增大间距）\n负值 = 面板向内（重叠）\n0    = 网格对齐\n\n范围: -2000 ~ 2000",
        'dlg_offset_y_title':   "图像偏移 Y",
        'dlg_offset_y_label':   "垂直偏移量（像素）\n\n正值 = 面板向外（增大间距）\n负值 = 面板向内（重叠）\n0    = 网格对齐\n\n范围: -2000 ~ 2000",
        'about_desc':           "用于制作讲义幻灯片的轻量级快速DICOM查看器",
        'status_error_logged':  "⚠  发生错误，已记录到: {path}",
        'tab_library':          "📚 资料库",
        'tab_viewer':           "查看器",
        'tab_patients':         "{name}（{n} 位患者）",
        'tab_close':            "关闭标签页",
        'tab_close_tip':        "关闭标签页 (Ctrl+W)",
        'tab_close_others':     "关闭其他标签页",
        'tab_close_all':        "关闭所有标签页",
        'tab_close_one':        "仅关闭此患者",
        'tab_close_every':      "关闭所有患者 ({n})",
        'mark_deleted':         "已删除标注。按 Ctrl+Z 恢复。",
        'mark_cleared':         "已删除 {n} 个标注。按 Ctrl+Z 恢复。",
        'mark_text_title':      "文字标注",
        'mark_text_label':      "写在图像上的文字:",
        'mark_delete':          "删除",
        'mark_clear_title':     "删除标注",
        'mark_clear_ask':       "要删除 {n} 个标注吗？已保存的也会被删除。\n\n如果只想暂时隐藏，请按 T：按一次隐藏标签，按两次连标注一起隐藏。",
        'mark_none':            "没有可删除的标注。",
        'mark_undone':          "已撤销。",
        'mark_no_undo':         "没有可撤销的操作。",
        'mark_not_saved':       "无法保存标注（{error}）。下次修改标注时会再试。",
        'ext_failed':           "{name}发生错误。查看器的其他功能不受影响。",
        'mark_outline':         "沿轮廓拖动描画，或逐点单击并双击闭合。  Backspace：退回一点  Esc：取消",
        'key_on':               "已标为关键图像。  Shift+K：只看关键图像",
        'key_off':              "已取消关键图像标记。",
        'key_none':             "此检查没有关键图像。在图像上按 K 即可标记。",
        'key_shown':            "只显示 {n} 张关键图像。  Shift+K：回到原序列",
        'key_back':             "已回到原序列。",
        'key_button':           "★ 关键图像 {n}",
        'key_button_tip':       "只看关键图像 / 回到原序列 (Shift+K)",
        'btn_ok':               "确定",
        'btn_yes':              "是(&Y)",
        'btn_no':               "否(&N)",
        'btn_cancel':           "取消",
        'tab_limit_title':      "打开的标签页过多",
        'tab_limit_body':       "最多可打开 {n} 个检查标签页。\n\n是否关闭最久未查看的标签页并打开此检查？\n{name}",
        'status_tab_switched':  "已切换到已打开的标签页：{name}",
        'status_loading_busy':  "正在加载，请在完成后重新打开。",
    },
}

if PYQT_OK:
    for _lang, _strings in _LIBRARY_STRINGS.items():
        _TRANSLATIONS.setdefault(_lang, {}).update(_strings)


def _read_settings():
    for path in (_SETTINGS_PATH, _LEGACY_SETTINGS_PATH):
        try:
            if path.exists():
                data = json.loads(path.read_text(encoding='utf-8'))
                if isinstance(data, dict):
                    return data
        except Exception:
            pass
    return {}


def _write_settings(data):
    try:
        _SETTINGS_PATH.parent.mkdir(parents=True, exist_ok=True)
        tmp = _SETTINGS_PATH.with_suffix('.tmp')
        tmp.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding='utf-8')
        tmp.replace(_SETTINGS_PATH)
    except Exception:
        pass


class LocaleManager(QObject):
    language_changed = pyqtSignal(str)
    _instance = None

    def __init__(self):
        super().__init__()
        self._lang = 'ko'
        data = _read_settings()
        if data.get('language') in _TRANSLATIONS:
            self._lang = data['language']

    @classmethod
    def instance(cls):
        if cls._instance is None:
            cls._instance = cls()
        return cls._instance

    def lang(self):
        return self._lang

    def set_lang(self, lang):
        if lang in _TRANSLATIONS and lang != self._lang:
            self._lang = lang
            self.language_changed.emit(lang)
            data = _read_settings()
            data['language'] = lang
            _write_settings(data)

    def tr(self, key):
        d = _TRANSLATIONS.get(self._lang, _TRANSLATIONS['ko'])
        return d.get(key, _TRANSLATIONS['ko'].get(key, key))


def tr(key):
    return LocaleManager.instance().tr(key)


class _ButtonTexts(QTranslator):
    """OK / Yes / No / Cancel in message boxes and input dialogs.  Qt asks the
    installed translators each time it makes such a button, so the language
    chosen in the menu applies at once and to every dialog."""
    _KEYS = {'OK': 'btn_ok', '&Yes': 'btn_yes', '&No': 'btn_no', 'Cancel': 'btn_cancel'}

    def translate(self, context, source, disambiguation=None, n=-1):
        key = self._KEYS.get(source) if context == 'QPlatformTheme' else None
        return tr(key) if key else None        # None: Qt's own text


def build_overlay(ds, idx, total, hiding=False):
    """4-肄붾꼫 ?띿뒪??由ъ뒪??諛섑솚: (top_left, top_right, bot_left, bot_right)"""
    # ?곷떒 醫????섏옄/?ㅽ꽣??
    patient  = _tag(ds, 'PatientName', 'Anonymous')
    pat_id   = _tag(ds, 'PatientID',   '')
    sex      = _tag(ds, 'PatientSex',  '')
    age      = _tag(ds, 'PatientAge',  '')
    study_dt = _fmt_date(_tag(ds, 'StudyDate', ''))
    modality = _tag(ds, 'Modality', '')

    top_left = [patient, f"{pat_id}  {sex}  {age}".strip(),
                f"{study_dt}  {modality}".strip()]
    # hiding: without what the examination was called ("CT liver, HCC follow-up")
    sd = '' if hiding else _tag(ds, 'StudyDescription', '')
    if sd:
        top_left.append(sd)

    # ?곷떒 ?????쒕━利?
    top_right = []
    for attr in ('SeriesDescription', 'SequenceName', 'ProtocolName')[:2 if hiding else 3]:
        v = _tag(ds, attr, '')
        if v and v not in top_right:
            top_right.append(v)
    sn = _tag(ds, 'SeriesNumber', '')
    if sn:
        top_right.append(f"Series #{sn}")

    # ?섎떒 醫????щ씪?댁뒪
    bot_left = [f"Img {idx+1} / {total}"]
    if is_clip(ds):
        rate = f"   {ds.rate:.3g} fps" if ds.rate else ''
        bot_left.append(f"Frame {ds.frame+1} / {ds.frames}{rate}")
    sl = _tag(ds, 'SliceLocation', '')
    if sl:
        bot_left.append(f"Loc {float(sl):.1f} mm")
    st = _tag(ds, 'SliceThickness', '')
    if st:
        bot_left.append(f"Thick {st} mm")
    try:
        if not ds.get('SequenceOfUltrasoundRegions'):     # (each region has a scale of its own)
            sp = ds.PixelSpacing
            bot_left.append(f"Pixel {float(sp[0]):.2f} x {float(sp[1]):.2f} mm")
    except Exception:
        pass
    r = _tag(ds, 'Rows', ''); c = _tag(ds, 'Columns', '')
    if r and c:
        bot_left.append(f"{c} x {r} px")

    # ?섎떒 ????MR/CT ?뚮씪誘명꽣
    bot_right = []
    for label, attr in [("TR", "RepetitionTime"), ("TE", "EchoTime"),
                         ("TI", "InversionTime"),  ("FA", "FlipAngle")]:
        v = _tag(ds, attr, '')
        if v:
            try:
                bot_right.append(f"{label} {float(v):.0f}")
            except Exception:
                bot_right.append(f"{label} {v}")
    for label, attr in [("kV", "KVP"), ("mA", "XRayTubeCurrent")]:
        v = _tag(ds, attr, '')
        if v:
            bot_right.append(f"{v} {label}")

    return top_left, top_right, bot_left, bot_right


# ?????????????????????????????????????????????????????????????
#  Cross-reference 醫뚰몴 怨꾩궛 ?ы띁
# ?????????????????????????????????????????????????????????????
def _has_position_tags(ds):
    return (hasattr(ds, 'ImagePositionPatient') and
            hasattr(ds, 'ImageOrientationPatient') and
            hasattr(ds, 'PixelSpacing'))

def _pixel_to_world(ds, row_f, col_f):
    """?대?吏 ?쎌? (row, col) ??3D ?붾뱶 醫뚰몴 (mm)."""
    try:
        ipp     = np.array([float(x) for x in ds.ImagePositionPatient])
        iop     = np.array([float(x) for x in ds.ImageOrientationPatient])
        ps      = ds.PixelSpacing
        row_dir = iop[:3]
        col_dir = iop[3:]
        return ipp + col_f * float(ps[1]) * row_dir + row_f * float(ps[0]) * col_dir
    except Exception:
        return None

def _world_to_pixel(ds, world):
    """3D ?붾뱶 醫뚰몴 ???대?吏 ?쎌? (row_f, col_f)."""
    try:
        ipp     = np.array([float(x) for x in ds.ImagePositionPatient])
        iop     = np.array([float(x) for x in ds.ImageOrientationPatient])
        ps      = ds.PixelSpacing
        row_dir = iop[:3]
        col_dir = iop[3:]
        delta   = world - ipp
        col_f   = np.dot(delta, row_dir) / float(ps[1])
        row_f   = np.dot(delta, col_dir) / float(ps[0])
        return row_f, col_f
    except Exception:
        return None

def _find_best_slice(pairs, world):
    """?쒕━利덉뿉??world 醫뚰몴??媛??媛源뚯슫 ?щ씪?댁뒪 ?몃뜳??諛섑솚."""
    best_i, best_d = 0, float('inf')
    for i, (_, ds) in enumerate(pairs):
        try:
            ipp    = np.array([float(x) for x in ds.ImagePositionPatient])
            iop    = np.array([float(x) for x in ds.ImageOrientationPatient])
            normal = np.cross(iop[:3], iop[3:])
            dist   = abs(np.dot(world - ipp, normal))
            if dist < best_d:
                best_d, best_i = dist, i
        except Exception:
            continue
    return best_i


def _of_each(series, look_up):
    """[look_up(header), ...] for a series.  The frames of a clip share the
    answer: there can be thousands of them."""
    out, clip, value = [], None, None
    for _path, ds in series:
        if not is_clip(ds):
            value = look_up(ds)
        elif ds.ds is not clip:
            clip, value = ds.ds, look_up(ds)
        out.append(value)
    return out


def _get_bvalue(ds):
    """Return DiffusionBValue as int, or None if the slice has no b-value tag."""
    try:
        return int(round(float(ds.DiffusionBValue)))
    except Exception:
        pass
    for attr in ('ImageComments', 'SequenceName'):
        try:
            txt = str(getattr(ds, attr, ''))
            m = re.search(r'\bb\s*[=:]?\s*(\d+)', txt, re.IGNORECASE)
            if m:
                return int(m.group(1))
        except Exception:
            pass
    return None


def _slice_pos_key(ds):
    """Return a scalar (mm) representing the slice's position along the acquisition axis."""
    try:
        return round(float(ds.SliceLocation), 2)
    except Exception:
        pass
    try:
        ipp    = np.array([float(x) for x in ds.ImagePositionPatient])
        iop    = np.array([float(x) for x in ds.ImageOrientationPatient])
        normal = np.cross(iop[:3], iop[3:])
        nlen   = np.linalg.norm(normal)
        if nlen > 0:
            normal /= nlen
        return round(float(np.dot(ipp, normal)), 2)
    except Exception:
        return None


# ?????????????????????????????????????????????????????????????
#  洹몃９ ?숆린??留ㅻ땲?
# ?????????????????????????????????????????????????????????????
class GroupSyncManager:
    """Syncs scroll/WL/zoom/pan for a selected subset of DicomPanels.

    Activation paths:
      ????badge click  ??ctrl_toggle(panel): add/remove that panel
      ??Ctrl+click     ??ctrl_toggle(panel): add/remove individual panels
                         + ctrl_add(active): always include current active panel

    _sync_set holds the currently synced panels.  is_active = len >= 2.
    _propagating guard prevents re-broadcast loops.
    """

    def __init__(self):
        self._panels      = []       # all registered panels
        self._sync_set    = set()    # active sync subset
        self._propagating = False

    @property
    def is_active(self):
        return len(self._sync_set) >= 2

    def register(self, panel):
        if panel not in self._panels:
            self._panels.append(panel)

    def unregister(self, panel):
        try:
            self._panels.remove(panel)
        except ValueError:
            pass
        self._sync_set.discard(panel)
        self._refresh_all()

    # ?? toggle paths ?????????????????????????????????????????

    def toggle_badge(self):
        """??badge: toggle between all-panels sync and off."""
        if self._sync_set == set(self._panels):
            self._sync_set.clear()
        else:
            self._sync_set = set(self._panels)
        self._refresh_all()

    def toggle(self):
        """Alias for toggle_badge (connected via badge.clicked signal)."""
        self.toggle_badge()

    def ctrl_toggle(self, panel):
        """Ctrl+click: add/remove one panel from the sync set."""
        if panel in self._sync_set:
            self._sync_set.discard(panel)
        else:
            self._sync_set.add(panel)
        self._refresh_all()

    def ctrl_add(self, panel):
        """Add panel to sync set only ??never removes it (used for active-panel auto-include)."""
        if panel not in self._sync_set:
            self._sync_set.add(panel)
            self._refresh_all()

    def ctrl_clear(self):
        """Deselect all panels."""
        if self._sync_set:
            self._sync_set.clear()
            self._refresh_all()

    def _refresh_all(self):
        """Update every panel's _sync_selected flag, badge style, and border."""
        for p in self._panels:
            in_set = p in self._sync_set
            p._sync_selected = in_set
            if p._sync_badge is not None:
                p._sync_badge.set_active(in_set)
            p.update()

    # ?? helpers ??????????????????????????????????????????????

    def _src_world(self, src):
        """Return the 3-D center of src's current slice (broadcast position).
        Uses pre-cached _slice_centers when available, else computes from header."""
        if (src._slice_centers
                and src.idx < len(src._slice_centers)
                and src._slice_centers[src.idx] is not None):
            return src._slice_centers[src.idx]
        # Fallback: compute center directly from header
        ds = src._get_ds()
        if ds is None:
            return None
        try:
            ipp = np.array([float(x) for x in ds.ImagePositionPatient], dtype=np.float64)
            iop = np.array([float(x) for x in ds.ImageOrientationPatient], dtype=np.float64)
            ps   = [float(x) for x in ds.PixelSpacing]
            rows = int(ds.Rows)
            cols = int(ds.Columns)
            return (ipp
                    + (cols - 1) / 2.0 * ps[1] * iop[:3]
                    + (rows - 1) / 2.0 * ps[0] * iop[3:])
        except Exception:
            return None

    # ?? broadcast methods ????????????????????????????????????

    def broadcast_scroll(self, src, delta=0, images=False):
        """images: delta counts images (a clip is one), not slices and frames."""
        if not self.is_active or self._propagating or src not in self._sync_set:
            return
        # The frames of a clip are all in one place: go by the number of steps.
        world = None if is_clip(src._get_ds()) else self._src_world(src)
        src_normal = src._series_normal
        self._propagating = True
        try:
            for p in self._sync_set:
                if p is src or not p.series:
                    continue
                # Same orientation ??3-D projection sync (anatomically correct)
                # Cross-plane     ??delta sync (scroll together step-for-step)
                same_plane = (src_normal is not None
                              and p._series_normal is not None
                              and abs(float(np.dot(src_normal, p._series_normal))) > 0.9)
                if same_plane and world is not None:
                    p.sync_scroll_to_world(world)
                elif delta:
                    p.sync_scroll_delta(delta, images)
        finally:
            self._propagating = False

    def broadcast_wl(self, src, wl, ww):
        if not self.is_active or self._propagating or src not in self._sync_set:
            return
        self._propagating = True
        try:
            for p in self._sync_set:
                if p is src or not p.series:
                    continue
                p.sync_set_wl(wl, ww)
        finally:
            self._propagating = False

    def broadcast_zoom(self, src, zoom):
        if not self.is_active or self._propagating or src not in self._sync_set:
            return
        self._propagating = True
        try:
            for p in self._sync_set:
                if p is src or not p.series:
                    continue
                p.sync_set_zoom(zoom)
        finally:
            self._propagating = False

    def broadcast_pan_delta(self, src, dx, dy):
        if not self.is_active or self._propagating or src not in self._sync_set:
            return
        self._propagating = True
        try:
            for p in self._sync_set:
                if p is src or not p.series:
                    continue
                p.sync_pan_delta(dx, dy)
        finally:
            self._propagating = False


# ?????????????????????????????????????????????????????????????
#  諛섏쓳???고듃 ?좏떥由ы떚
# ?????????????????????????????????????????????????????????????
def _fit_font_px(text_lines, avail_w, font_family="Consolas", min_px=9, max_px=20):
    """text_lines 以?媛??湲?以꾩씠 avail_w ?덉뿉 ?ㅼ뼱?ㅻ뒗 理쒕? ?쎌? ?ш린瑜?諛섑솚.
    min_px?먯꽌?????ㅼ뼱?ㅻ㈃ min_px 諛섑솚 (?몄텧?먭? word-wrap 泥섎━)."""
    if not text_lines or avail_w <= 0:
        return max_px
    for px in range(max_px, min_px - 1, -1):
        f = QFont(font_family)
        f.setPixelSize(px)
        fm = QFontMetrics(f)
        if all(fm.horizontalAdvance(ln) <= avail_w for ln in text_lines if ln.strip()):
            return px
    return min_px


class AutoSizeLabel(QLabel):
    """媛?\\n 援щ텇 以꾩씠 ?꾩젽 ?덈퉬 ?덉뿉 ??以꾨줈 ?ㅼ뼱?ㅻ룄濡??고듃 ?ш린瑜??먮룞 議곗젙?섎뒗 QLabel.
    min_px?먯꽌?????ㅼ뼱?ㅻ㈃ word-wrap?쇰줈 ??以??덉슜."""

    def __init__(self, *args, font_family="Consolas", min_px=9, max_px=18,
                 h_pad=16, base_style="", **kwargs):
        super().__init__(*args, **kwargs)
        self._font_family = font_family
        self._min_px      = min_px
        self._max_px      = max_px
        self._h_pad       = h_pad
        self._base_style  = base_style
        self._last_px     = -1
        self._refreshing  = False
        self.setWordWrap(True)

    def setText(self, text):
        super().setText(text)
        self._refresh()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if not self._refreshing:
            self._refresh()

    def _refresh(self):
        if self._refreshing or self.width() <= 0:
            return
        text    = self.text()
        avail_w = max(1, self.width() - self._h_pad)
        lines   = [ln for ln in text.split('\n') if ln.strip()]
        if not lines:
            return
        px = _fit_font_px(lines, avail_w, self._font_family, self._min_px, self._max_px)
        if px != self._last_px:
            self._refreshing = True
            self._last_px    = px
            self.setStyleSheet(
                self._base_style +
                f"font-size:{px}px;font-family:{self._font_family};"
            )
            self._refreshing = False


# ─────────────────────────────────────────────────────────────
#  Playing a clip (multi-frame image)
# ─────────────────────────────────────────────────────────────
class _ClipPlayer(QObject):
    """Plays the clip a panel shows, round and round, at the recorded rate.

    Only decoded frames are shown, so the window never waits for one.  If
    drawing cannot keep up, frames are left out and the speed is kept; if
    decoding cannot keep up, it plays more slowly and shows every frame."""

    DEFAULT_RATE = 15.0         # for files that do not say

    def __init__(self, panel):
        super().__init__(panel)
        self.panel = panel
        self.on = False         # the user has started it (it may be on hold)
        self._holds = set()
        self._due = 0.0         # when the next frame is to be shown
        self._timer = QTimer(self)
        self._timer.setTimerType(Qt.TimerType.PreciseTimer)
        self._timer.setSingleShot(True)
        self._timer.timeout.connect(self._tick)

    def start(self):
        """-> whether there is something to play."""
        clip = self.panel.clip_range()
        if clip is None or self.panel._raw_pix is None:
            return False
        self.on = True
        self._holds.discard('seek')     # (should the end of a drag have been missed)
        self._go_on()
        self.panel._clip_bar.update()
        return True

    def stop(self):
        if self.on:
            self.on = False
            self._timer.stop()
            self.panel._clip_bar.update()

    def toggle(self):
        if self.on:
            self.stop()
        else:
            self.start()

    def hold(self, why):
        """Stand still until release(why)."""
        self._holds.add(why)
        self._timer.stop()

    def release(self, why):
        self._holds.discard(why)
        self._go_on()

    def _rate(self):
        return getattr(self.panel._get_ds(), 'rate', None) or self.DEFAULT_RATE

    def _go_on(self):
        if self.on and not self._holds:
            self.panel._schedule_prefetch()
            self._due = time.perf_counter() + 1.0 / self._rate()
            self._wait()

    def _wait(self):
        # At least a few ms: mouse and keyboard get their turn on a slow computer too.
        self._timer.start(max(4, math.ceil((self._due - time.perf_counter()) * 1000)))

    def _tick(self):
        panel = self.panel
        clip = panel.clip_range()
        if clip is None:
            self.stop()
            return
        first, end = clip
        now, rate = time.perf_counter(), self._rate()
        late = max(0, int((now - self._due) * rate))        # frames whose time has passed as well
        for step in range(min(1 + late, end - first - 1), 0, -1):
            idx = first + (panel.idx - first + step) % (end - first)
            if panel.is_ready(idx):
                self._due += step / rate
                if self._due < now:
                    self._due = now
                panel.show_frame(idx)
                break
        else:
            panel._schedule_prefetch()
            self._due = now                                 # not decoded yet: look again soon
        self._wait()


class _ClipBar(QWidget):
    """Play button and position, at the bottom of a clip."""
    _H = 22

    def __init__(self, panel):
        super().__init__(panel)
        self.panel = panel
        self._captured = False      # not in pictures that are copied or saved
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.hide()

    def capture(self, on):
        """A picture of the panel is about to be taken / has been taken."""
        self._captured = on
        if on:
            self.panel.player.hold('capture')
        else:
            self.panel.player.release('capture')
        self.panel._place_overlays()

    def is_captured(self):
        return self._captured

    def place(self):
        box = self.panel.letterbox()
        if (box is None or box.width() < 140 or self._captured or not self.panel.show_tags
                or self.panel.clip_range() is None):
            self.hide()
            return
        # In the middle; in a small panel beside the text in the corners, or above it.
        w = max(110, min(340, int(box.width() * 0.4)))
        left, right, height = self.panel.bottom_text(box.width())
        x, y = (box.width() - w) // 2, box.height() - self._H - 7
        room = box.width() - left - right - 16
        if room >= 90:
            w = min(w, room)
            x = max(left + 8, min(x, box.width() - right - 8 - w))
        else:
            y = max(0, y - height)
        self.setGeometry(box.x() + x, box.y() + y, w, self._H)
        self.setToolTip(tr('clip_tip'))
        self.show()
        self.raise_()
        self.update()

    def _track(self):
        return self._H + 2, self.width() - self._H - 12         # x, width

    def _seek(self, x):
        clip = self.panel.clip_range()
        if clip is not None:
            left, width = self._track()
            part = max(0.0, min(1.0, (x - left) / max(1, width)))
            self.panel.show_frame(clip[0] + round(part * (clip[1] - clip[0] - 1)))

    def mousePressEvent(self, event):
        event.accept()
        if event.button() != Qt.MouseButton.LeftButton:
            return
        grid = self.panel.parentWidget()
        if hasattr(grid, '_activate'):
            grid._activate(self.panel)
        if event.position().x() < self._H:
            self.panel.player.toggle()
        else:
            self.panel.player.hold('seek')
            self._seek(event.position().x())

    def mouseMoveEvent(self, event):
        event.accept()
        if 'seek' in self.panel.player._holds:
            self._seek(event.position().x())

    def mouseReleaseEvent(self, event):
        event.accept()
        self.panel.player.release('seek')

    def mouseDoubleClickEvent(self, event):
        self.mousePressEvent(event)         # not the panel's 1x1 toggle

    def paintEvent(self, event):
        ds = self.panel._get_ds()
        if not is_clip(ds):
            return
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(0, 0, 0, 130))
        p.drawRoundedRect(self.rect(), 10, 10)
        p.setBrush(QColor(235, 235, 235))
        c = self._H // 2
        if self.panel.player.on:
            p.drawRect(c - 4, c - 5, 3, 10)
            p.drawRect(c + 2, c - 5, 3, 10)
        else:
            p.drawPolygon([QPoint(c - 3, c - 6), QPoint(c - 3, c + 6), QPoint(c + 6, c)])
        left, width = self._track()
        p.setBrush(QColor(110, 110, 110))
        p.drawRoundedRect(left, c - 1, width, 3, 1, 1)
        done = int(width * ds.frame / max(1, ds.frames - 1))
        p.setBrush(QColor(10, 132, 255))
        p.drawRoundedRect(left, c - 1, done, 3, 1, 1)
        p.setBrush(QColor(235, 235, 235))
        p.drawEllipse(QPoint(left + done, c), 5, 5)
        p.end()


# ─────────────────────────────────────────────────────────────
#  Annotations and key images
# ─────────────────────────────────────────────────────────────
def _measure(kind, points, image, pixels):
    """-> what `value` of a mark is on a (path, header), or None: no pixel is
    inside, or the image cannot be read.  pixels() -> those of the image"""
    ds = image[1]
    if kind == 'measure':
        return hvm.length(*points, scale_between(ds, *points))
    rows, columns = zip(*points)
    spacing = scale_between(ds, *((r, c) for r in (min(rows), max(rows)) for c in (min(columns), max(columns))))
    found = luminance(pixels())
    if found is None:
        return None
    unit = 'HU' if str(ds.get('Modality') or '').upper() == 'CT' else 'SI'
    return hvm.region(kind, points, found, spacing, unit)


class _Marks(QObject):
    """The annotations and key images on all images that are open (hv_marks).

    There is one set for an image, whichever panels and tabs show it.  A change
    goes to the library at once; without one they last as long as the program."""
    changed = pyqtSignal()
    edited  = pyqtSignal(object)        # the UIDs of the studies, once it is in the library
    failed  = pyqtSignal(str)
    _UNDO_MAX = 100

    def __init__(self, library, study_of, parent=None):
        """library: function -> Library or None; study_of: (path, header) -> study UID

        A key names an image: its UID, the frame, and the study UID in its header."""
        super().__init__(parent)
        self._library, self._study_of = library, study_of
        self._on = {}            # (image UID, frame) -> {id: mark}
        self._ids = {}           # path of a file without a UID of its own -> _stand_in() of it
        self._shared = set()     # (UID, study UID) that different images have
        self._unsaved = {}       # id -> mark
        self._done = []          # for undo: [[(mark before or None, mark after)]]

    @staticmethod
    def _stand_in(path):
        """-> (what stands for its UID, what tells when another file is in its place)"""
        there = os.stat(path)
        return hvm.content_id(path), (there.st_size, there.st_mtime_ns)

    @staticmethod
    def _study_in(ds):
        return str(ds.get('StudyInstanceUID') or '').strip()

    def key(self, image, make=False):
        """The key of a (path, header), or None: the file has no UID of its own.
        make: work out something that stands for it; this reads the file."""
        uid, frame = hvm.image_of(image)
        study = self._study_in(image[1])
        if not uid or (uid, study) in self._shared:
            path = str(image[0])
            if make and path not in self._ids:
                with contextlib.suppress(OSError):
                    self._ids[path] = self._stand_in(path)
            uid = self._ids.get(path, (None,))[0]
        return (uid, frame, study) if uid else None

    def _read_ids(self, images):
        """key(make=True) of many: several at a time, as they may be on a slow drive."""
        def read(path):
            with contextlib.suppress(OSError):
                return self._stand_in(path)
        paths = list(dict.fromkeys(str(image[0]) for image in images if self.key(image) is None))
        if paths:
            with ThreadPoolExecutor(min(8, len(paths))) as pool:
                self._ids.update((path, found) for path, found in zip(paths, pool.map(read, paths)) if found)

    def on(self, key):
        """What is on an image, the oldest first."""
        if key is None:
            return []
        return sorted((m for m in self._on.get(key[:2], {}).values() if hvm.belongs(m, key[2])),
                      key=lambda m: m['id'])

    def load(self, images):
        """These have been opened: get what the library has on them."""
        self._shared |= hvm.shared_uids(
            ((hvm.image_of(image)[0], self._study_in(image[1])),
             image[1].get('SeriesInstanceUID'), image[1].get('InstanceNumber'))
            for image in dict(images).items() if image[1].get('SOPInstanceUID'))    # one frame of a file will do
        for path in {str(image[0]) for image in images} & self._ids.keys():
            try:
                there = os.stat(path)
                if self._ids[path][1] != (there.st_size, there.st_mtime_ns):
                    del self._ids[path]                 # another file by now
            except OSError:
                pass
        library = self._library()
        if library is None:
            return
        try:
            make = library.marks_by_content()
            if make:
                self._read_ids(images)
            uids = {key[0] for key in (self.key(image, make) for image in images) if key}
            marks = library.marks_on(uids)
        except sqlite3.Error as exc:
            self.failed.emit(str(exc))
            return
        for m in marks:
            if m['type'] in hvm.KINDS:
                self._on.setdefault((m['image'], m['frame']), {})[m['id']] = m

    def name_studies(self, images):
        """These have just been opened.  What was drawn on files without UIDs
        that the library did not have has no study yet; now it may."""
        self.put([{**m, 'study': study, 'changed': hvm.stamp(m)} for image in images
                  if (marks := [m for m in self.on(self.key(image)) if not m['study']])
                  and (study := self._study_of(image)) for m in marks], undoable=False)

    def reload(self, images):
        """The library got some from elsewhere, or is another one now."""
        if self._library() is not None:
            self._on = {}
            self.load(images)
            for m in self._unsaved.values():
                self._place(m)
        self.changed.emit()

    def make(self, kind, image, **rest):
        """A new mark on an image, not yet put -> it, or None."""
        key = self.key(image, make=True)
        return hvm.new(kind, self._study_of(image), *key[:2], **rest) if key else None

    def draw(self, kind, image, points, pixels, **rest):
        """The same with its points, and measured -> it, or None also if there is
        nothing to measure.  pixels() -> those of the image"""
        points = hvm.rounded(points)
        if kind in hvm.MEASURED:
            rest['value'] = _measure(kind, points, image, pixels)
            if rest['value'] is None:
                return None
        return self.make(kind, image, points=points, **rest)

    def _place(self, mark):
        """-> what was in its place"""
        here = self._on.setdefault((mark['image'], mark['frame']), {})
        before = here.get(mark['id'])
        if mark.get('deleted'):
            here.pop(mark['id'], None)
        else:
            here[mark['id']] = mark
        return before

    def put(self, marks, undoable=True):
        """New, changed or deleted marks, as one step for undo."""
        marks = [m for m in marks if m is not None]
        if not marks:
            return
        done = [(self._place(m), m) for m in marks]
        if undoable:
            self._done = [*self._done[1 - self._UNDO_MAX:], done]
        self._unsaved.update((m['id'], m) for m in marks)
        self.save()
        self.changed.emit()

    def save(self):
        library = self._library()
        if library is None or not self._unsaved:
            return
        try:
            library.put_marks(self._unsaved.values(), now=True)
        except sqlite3.Error as exc:            # locked or write-protected: with the next one
            self.failed.emit(str(exc))
            return
        studies = {m['study'] for m in self._unsaved.values()}
        self._unsaved = {}
        self.edited.emit(studies)

    def undo(self, images):
        """Take the last step on one of these images back -> the key of the
        image, or None if there was none."""
        studies = {}
        for key in filter(None, map(self.key, images)):
            studies.setdefault(key[:2], {})[key[2]] = key

        def at(mark):
            return next((key for study, key in studies.get((mark['image'], mark['frame']), {}).items()
                         if hvm.belongs(mark, study)), None)
        step = next((n for n in reversed(range(len(self._done)))
                     if any(at(after) for _before, after in self._done[n])), None)
        if step is None:
            return None
        back = []
        for before, after in self._done.pop(step):
            now = self._on.get((after['image'], after['frame']), {}).get(after['id'], after)
            back.append(hvm.deleted(now) if before is None else {**before, 'changed': hvm.stamp(now)})
        self.put(back, undoable=False)
        return next(filter(None, map(at, back)))

    def toggle_key(self, image, window):
        """Make an image a key image, or an ordinary one again -> whether it is one now."""
        marked = [m for m in self.on(self.key(image)) if m['type'] == 'key']     # (one, but for other versions)
        new = None if marked else self.make('key', image, window=[round(v, 2) for v in window])
        self.put([hvm.deleted(m) for m in marked] or [new])
        return new is not None

    def key_images(self, images):
        """Those of a list that are marked, each as an image by itself."""
        keys = {at: marked for at, marks in self._on.items()
                if (marked := [m for m in marks.values() if m['type'] == 'key'])}
        return [still(image) for image in images if (key := self.key(image)) and any(
            hvm.belongs(m, key[2]) for m in keys.get(key[:2], ()))] if keys else []


# ?????????????????????????????????????????????????????????????
#  ?⑥씪 DICOM ?⑤꼸
# ?????????????????????????????????????????????????????????????
_RATIO_CHANGE = getattr(QEvent.Type, 'DevicePixelRatioChange', None)      # since Qt 6.6


class DicomPanel(QWidget):
    clicked       = pyqtSignal(object)
    cross_clicked = pyqtSignal(object, object)  # (panel, world_np_array)

    def __init__(self, panel_id=0, parent=None):
        super().__init__(parent)
        self.panel_id  = panel_id
        self.series    = []
        self.idx       = 0
        self.wl        = 40.0
        self.ww        = 400.0
        self.initial_wl = None   # WL at series load time ??used by Reset W/L
        self.initial_ww = None
        self.zoom      = 1.0
        self._raw_pix  = None
        self._disp_pix = None
        self._disp_size = QSize()       # of the image on the panel (zoom included), in units of the panel
        self._last_pos    = None
        self._drag_accum  = 0
        self._drag_moved  = False      # ?쒕옒洹?vs ?대┃ 援щ텇
        self._active      = False
        self._pixel_cache = {}
        self._prefetch    = {}         # idx -> Future from _prefetch_pool()
        self._prefetch_queued = False
        self._last_render_idx = None   # scroll direction for prefetch
        self.show_tags    = True
        self.show_annotations = True
        self.hiding       = False      # see ViewerGrid.hide_diagnosis()
        self.covered      = None       # (ditto) or the ids of what was drawn here since: only that is shown
        self.cross_link   = False      # cross-reference ?쒖꽦 ?щ?
        self._crosshair   = None       # (row_f, col_f) ?대?吏 醫뚰몴, None=?놁쓬
        self.dwi_info            = None   # DWI position/b-value tables, or None
        self._bval_overlay       = None   # BValueOverlay child widget, or None
        self._active_bval_filter = None   # int b-value filter, or None = show all slices
        self.sync_manager        = None   # GroupSyncManager, set after construction
        self._sync_badge         = None   # SyncBadge child widget, or None
        self._sync_selected      = False  # True when Ctrl-selected for sync group
        self._series_normal      = None   # unit np.ndarray slice normal, or None
        self._slice_centers      = []     # 3-D world centre (np.ndarray) per slice
        self._slice_projections  = []     # dot(centre, normal) per slice (float|None)
        # Shift+?쒕옒洹?(?대?吏 ?대룞) ??1/2 ?띾룄 + axis lock
        self._gap_accum_x   = 0
        self._gap_accum_y   = 0
        self._gap_locked_ax = None     # None | 'x' | 'y'
        # ?대?吏瑜?widget ?덉뿉??媛?대뜲 ???덉そ?쇰줈 洹몃┫ ?뚯쓽 異붽? offset
        # (letterbox ?곸뿭??以꾩씠??phase. ViewerGrid媛 ?몃??먯꽌 set)
        self._paint_offset_x = 0
        self._paint_offset_y = 0
        # ?ъ슜??Panning offset (P 紐⑤뱶?먯꽌 醫뚰겢由??쒕옒洹몃줈 ?꾩쟻)
        self._pan_offset_x = 0
        self._pan_offset_y = 0
        self._pan_wanted   = None      # during a drag: without the pull of the edges nearby
        self._drawing  = None      # see "Annotations" below
        self._ann_press = False    # the button that is down was pressed for them
        self.keys      = None      # shows the key images of a study: what was here before (view())
        self._windows, self._window_of = {}, None       # see _follow_window
        self._starts   = []        # where each image of the series begins (a clip is one image)
        self._grey_idx = None      # first image with more than 256 shades of grey: W/L is for these
        self.player    = _ClipPlayer(self)
        self._clip_bar = _ClipBar(self)
        self._bottom_text = None, None      # see bottom_text()
        self._corners = None, None          # see _corner_text()

        self.setMinimumSize(200, 200)
        # 諛곌꼍 transparent ??letterbox ?곸뿭??ViewerGrid??寃?뺤씠 鍮꾩튂怨?
        # ?⑤꼸??寃뱀튂硫??ㅻⅨ ?⑤꼸 ?대?吏媛 蹂댁엫 (?ㅻ쾭??媛??
        self.setStyleSheet("background:transparent;")
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setMouseTracking(True)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self.setAcceptDrops(True)

    # ?? ?곗씠?????????????????????????????????????????????????
    # self.series: [(filepath, header_ds), ...]  ???ㅻ뜑留?蹂댁쑀
    # self._pixel_cache: {idx: np.ndarray}       ???쎌? 罹먯떆 (理쒓렐 N??

    def view(self):
        """What is here and how it is looked at, for look_as()."""
        return {'series': self.series, 'wl': self.wl, 'ww': self.ww, 'zoom': self.zoom,
                'initial_wl': self.initial_wl, 'initial_ww': self.initial_ww, 'b': self._active_bval_filter}

    def look_as(self, view):
        """The same series is back: look at it as before."""
        for name in ('wl', 'ww', 'zoom', 'initial_wl', 'initial_ww'):
            setattr(self, name, view[name])
        if view['b'] is not None and self.dwi_info and self.dwi_info['slice_bval'][self.idx] == view['b']:
            self._active_bval_filter = view['b']
        self._render()

    def load_series(self, file_header_pairs, start_idx=None, keys=None):
        """
        keys: view() of what was here, if these are the key images of a study.
        file_header_pairs: [(Path, header_ds), ...]
        header_ds ??stop_before_pixels=True 濡??쎌? ?ㅻ뜑 ?꾩슜 ds.
        """
        self.player.stop()
        self._drawing      = None
        self.keys, self._windows, self._window_of = keys, {}, None
        self.series        = file_header_pairs
        self._index_images()
        self._reset_pixel_cache()
        if start_idx is not None:
            self.idx = max(0, min(len(file_header_pairs) - 1, start_idx))
        else:
            self.idx = self._starts[len(self._starts) // 2] if self._starts else 0
        self.zoom = 1.0
        self._auto_wl()
        self.initial_wl = self.wl   # freeze load-time W/L for reset
        self.initial_ww = self.ww
        self._active_bval_filter = None
        self._build_dwi_info()
        self._build_position_cache()
        self._setup_bvalue_overlay()
        self._render()

    def adopt(self, series, idx, wl, ww, zoom, initial_wl, initial_ww, keys=None, playing=False):
        """Go on showing what another panel showed (Space: 1x1 <-> layout)."""
        self.player.stop()
        self._drawing = None
        self.keys, self._windows, self._window_of = keys, {}, idx
        self.series, self.idx = series, idx
        self.wl, self.ww, self.zoom = wl, ww, zoom
        self.initial_wl, self.initial_ww = initial_wl, initial_ww
        self._index_images()
        self._reset_pixel_cache()
        self._active_bval_filter = None
        self._build_dwi_info()
        self._build_position_cache()
        self._setup_bvalue_overlay()
        self._render()
        if playing:
            self.player.start()

    def _index_images(self):
        """Call when self.series changes."""
        self._starts = image_starts(self.series)
        self._grey_idx = next((i for i in self._starts if not is_colour(self.series[i][1])
                               and self.series[i][1].get('BitsStored') != 8), None)

    def _image_no(self, idx=None):
        """Which image of the series this is, from 0; a clip counts as one."""
        return bisect_right(self._starts, self.idx if idx is None else idx) - 1

    def clip_range(self):
        """(first, last + 1) of the frames of the clip on screen, or None."""
        if not self.series or not is_clip(self._get_ds()):
            return None
        first = self.idx - self._get_ds().frame
        return first, first + self._get_ds().frames

    def show_frame(self, idx):
        if idx != self.idx:
            self.idx = idx
            self._render()

    def bring(self, idx):
        """Show an image that somebody asks for, whichever b-value was chosen."""
        self.player.stop()
        if self._active_bval_filter is not None and self.dwi_info['slice_bval'][idx] != self._active_bval_filter:
            self._active_bval_filter = None
        self.show_frame(idx)

    def is_ready(self, idx):
        """Whether showing this one will not have to wait for the disk or the decoder."""
        fut = self._prefetch.get(idx)
        return idx in self._pixel_cache or (fut is not None and fut.done())

    def clear(self):
        self.player.stop()
        self.series        = []
        self._index_images()
        self._reset_pixel_cache()
        self._raw_pix = self._disp_pix = None
        self.initial_wl          = None
        self.initial_ww          = None
        self.dwi_info            = None
        self._active_bval_filter = None
        self._series_normal      = None
        self._slice_centers      = []
        self._slice_projections  = []
        self._drawing            = None
        self.keys                = None
        self._teardown_bvalue_overlay()
        self._clip_bar.place()
        self.update()

    def _get_ds(self):
        """?꾩옱 ?щ씪?댁뒪???ㅻ뜑 ds 諛섑솚."""
        if not self.series:
            return None
        return self.series[self.idx][1]

    # Pixel cache: at most this many slices / bytes per panel.  The byte cap
    # keeps large images (mammography, CR) from eating GBs at 40 slices each.
    _CACHE_MAX_SLICES = 40
    _CACHE_MAX_BYTES  = 192 * 1024 * 1024
    _PREFETCH_AHEAD   = 4
    _PREFETCH_BEHIND  = 2
    _PREFETCH_PLAYING = 8

    def _reset_pixel_cache(self):
        """Drop cached pixels and pending prefetches (call when self.series changes), and the
        text that was made of the headers: they can be the same ones with other values."""
        self._corners = self._bottom_text = None, None
        for fut in self._prefetch.values():
            fut.cancel()
        self._prefetch = {}
        self._pixel_cache = {}
        self._last_render_idx = None

    def _get_pixel(self, idx):
        """Pixel array for slice idx: cache -> finished/running prefetch -> disk."""
        if idx in self._pixel_cache:
            return self._pixel_cache[idx]
        if idx < 0 or idx >= len(self.series):
            return None
        arr = None
        fut = self._prefetch.pop(idx, None)
        if fut is not None and not fut.cancel():   # already running or done
            # (Workers that are just being started may take seconds to begin.)
            ds = self.series[idx][1]
            try:
                arr = fut.result(timeout=0.4 if is_clip(ds) and is_slow(ds) else None)
            except Exception:
                arr = None
        if arr is None:
            arr = _read_pixel_array(*_pixel_args(self.series[idx]))
        if arr is None:
            return None
        self._cache_put(idx, arr)
        return arr

    def _cache_put(self, idx, arr):
        self._pixel_cache[idx] = arr
        self._trim_cache(idx)

    def _trim_cache(self, keep):
        """Evict the slices farthest from the current one; while a clip plays,
        the frames whose turn comes last.  Then the limit includes what is read
        ahead: there is always some."""
        cache = self._pixel_cache
        clip = self.clip_range() if self.player.on else None
        ahead = sum(1 for i in self._prefetch_targets() if i not in cache) if clip else 0

        def distance(k):
            if clip is None:
                return abs(k - self.idx)
            first, end = clip
            return (k - self.idx) % (end - first) if first <= k < end else len(self.series)

        total = sum(a.nbytes for a in cache.values())
        if ahead:
            total += ahead * max(a.nbytes for a in cache.values())
        while len(cache) > 1 and (len(cache) + ahead > self._CACHE_MAX_SLICES
                                  or total > self._CACHE_MAX_BYTES):
            far = max((k for k in cache if k != keep), key=distance)
            total -= cache.pop(far).nbytes

    def _prefetch_targets(self):
        """Slice indices to read ahead, in navigation order (honours the b-value filter)."""
        clip = self.clip_range() if self.player.on else None
        if clip is not None:                       # playing: what comes next, round the end
            first, end = clip
            return [first + (self.idx - first + k) % (end - first)
                    for k in range(1, min(self._PREFETCH_PLAYING, end - first - 1) + 1)]
        last = self._last_render_idx
        direction = -1 if (last is not None and self.idx < last) else 1
        seq = None
        if self._active_bval_filter is not None and self.dwi_info:
            seq = self.dwi_info['b_value_slices'].get(self._active_bval_filter) or None
        if seq is not None:
            try:
                pos = seq.index(self.idx)
            except ValueError:
                return []
            at = lambda k: seq[pos + k] if 0 <= pos + k < len(seq) else None
        else:
            n = len(self.series)
            at = lambda k: self.idx + k if 0 <= self.idx + k < n else None
        # Right after a load nobody has scrolled yet: one slice each way is
        # enough (a 3x3 layout would otherwise queue 54 speculative decodes).
        ahead, behind = ((1, 1) if last is None
                         else (self._PREFETCH_AHEAD, self._PREFETCH_BEHIND))
        steps = ([direction * k for k in range(1, ahead + 1)]
                 + [-direction * k for k in range(1, behind + 1)])
        return [i for i in (at(k) for k in steps) if i is not None]

    def _request_prefetch(self):
        """Queue a prefetch for when the event loop is idle again.

        While scrolling that is right after this render; during a folder load
        it waits until all panels are filled, so background decoding doesn't
        compete with the panels still being loaded."""
        if not self._prefetch_queued:
            self._prefetch_queued = True
            QTimer.singleShot(0, self._run_queued_prefetch)

    def _run_queued_prefetch(self):
        self._prefetch_queued = False
        self._schedule_prefetch()

    def _read_ahead(self, idx):
        """-> Future of the pixels.

        RLE and the kinds of JPEG that Qt does not know take long to decode and
        keep the whole program waiting (a frame of JPEG 2000 a quarter of a
        second): in a clip that is work for the worker processes.  They are
        called here and nowhere else, as they go home after a while: a clip may
        go on playing long after it was opened, when its tab comes back."""
        args = _pixel_args(self.series[idx])
        if self.clip_range() is not None and is_slow(self.series[idx][1]):
            _ensure_pool_warm()
            if _pool_running():
                try:
                    return _get_pool().submit(_read_pixel_array, *args)
                except RuntimeError:         # a worker has died
                    _discard_pool()
        return _prefetch_pool().submit(_read_pixel_array, *args)

    def _schedule_prefetch(self):
        """Read neighbouring slices in the background so the next scroll step
        comes from memory instead of disk + decoder."""
        if not self.series or not self.isVisible():
            return                 # nothing to read ahead for a tab in the background
        if self.player.on and self._pixel_cache:
            self._trim_cache(self.idx)
        wanted = self._prefetch_targets()
        self._last_render_idx = self.idx
        keep = set(wanted)
        for i in [i for i in self._prefetch if i not in keep]:
            self._prefetch.pop(i).cancel()   # a running read just finishes unused
        try:
            for i in wanted:
                if i in self._pixel_cache or i in self._prefetch:
                    continue
                fut = self._read_ahead(i)
                self._prefetch[i] = fut
                _prefetch_reads.add(fut)
                fut.add_done_callback(_prefetch_reads.discard)
        except RuntimeError:   # pool already shut down (app is quitting)
            pass

    def _auto_wl(self):
        """The window to begin with.  In a series that has both, it is that of the
        CT or MR images: the colour ones are shown as they are."""
        if not self.series:
            return
        idx = self.idx
        if self._grey_idx is not None and is_colour(self.series[idx][1]):
            idx = self._grey_idx
        window = header_window(self.series[idx][1])
        if window is None:
            arr = self._get_pixel(idx)
            if arr is None:
                return
            p5, p95 = np.percentile(arr, [5, 95])
            window = float((p5 + p95) / 2), max(1.0, float(p95 - p5))
        self.wl, self.ww = window

    def _follow_window(self):
        """Key images come from different series: each has a window of its own,
        the one it was marked with or was given here since."""
        if not self.keys or self._window_of == self.idx:
            return
        if self._window_of is not None:
            self._windows[self._window_of] = self.wl, self.ww
        self._window_of = self.idx
        self._auto_wl()
        mark = self.key_mark()
        if mark is not None and 'window' in mark:
            self.wl, self.ww = mark['window']
        self.initial_wl, self.initial_ww = self.wl, self.ww
        self.wl, self.ww = self._windows.get(self.idx, (self.wl, self.ww))

    def _get_array(self):
        return self._get_pixel(self.idx)

    def _window_applies(self):
        return self._grey_idx is None or not is_colour(self._get_ds())

    # ── Rendering ─────────────────────────────────────────────
    def _render(self):
        if self._drawing is not None and self._drawing['key'] != self.mark_key():
            self._drawing = None            # the group has moved on, or a clip plays: that was on another image
        if self._layers is not None and self._layers.holds(self):
            self._layers.cancel(self, image_key(self.series[self.idx]) if self.series else '')
        try:
            self._follow_window()
            arr = self._get_array()
            if arr is None:
                self._blank()
                return
            arr8 = windowed(arr, *((self.wl, self.ww) if self._window_applies() else AS_STORED))
            self._raw_pix = QPixmap.fromImage(as_image(
                (arr8.shape[1], arr8.shape[0], arr8.tobytes())))
            self._make_display()
            self._request_prefetch()
        except Exception:
            # one panel that cannot be drawn must not stop the others from loading
            traceback.print_exc()
            self._blank()

    def _blank(self):
        """Nothing to show, or nothing that can be shown: paintEvent says which."""
        self._raw_pix = self._disp_pix = None
        self._place_overlays()
        self.update()

    def event(self, event):
        if event.type() == _RATIO_CHANGE and self._raw_pix:
            self._make_display()        # on a monitor with another scale
        return super().event(event)

    def _place_overlays(self):
        if self._bval_overlay is not None:
            self._update_bvalue_overlay()
        if self._sync_badge is not None:
            self._update_sync_badge()
        self._clip_bar.place()

    def letterbox(self):
        """QRect the image takes at zoom 1, inside the panel, or None."""
        if self._disp_pix is None or not self.series:
            return None
        zoom = max(0.001, float(self.zoom))
        w = int(round(self._disp_size.width() / zoom))
        h = int(round(self._disp_size.height() / zoom))
        return QRect((self.width() - w) // 2 + self._paint_offset_x,
                     (self.height() - h) // 2 + self._paint_offset_y, w, h)

    def worth_copying(self, k):
        """QRect of what is not an empty margin in a picture of the panel, or None; k: its pixels
        for each unit of the panel.  The text in the corners and what is written beside an
        annotation can be anywhere in the letterbox.  Without them it is the image, which does
        not fill that when it was made smaller or moved."""
        def pixels(rect):                   # as _in_pixels() has them: where they are drawn
            return QRect(round(rect.x() * k), round(rect.y() * k), round(rect.width() * k), round(rect.height() * k))
        box = self.letterbox()
        if box is None:
            return None
        if self.show_tags or self.annotations() or (self._layers and self._shows_all()):
            return pixels(box)
        w, h = self._disp_size.width(), self._disp_size.height()
        image = pixels(QRect((self.width() - w) // 2 + self._paint_offset_x + self._pan_offset_x,
                             (self.height() - h) // 2 + self._paint_offset_y + self._pan_offset_y, w, h))
        return image.intersected(pixels(box)) if image.intersects(pixels(box)) else pixels(box)

    _DRAWN_MAX = 4096 * 4096        # pixels; an image that is enlarged a lot gets by with fewer than the screen has

    @staticmethod
    def _in_pixels(p, rect):
        """-> QRectF of a rectangle of the panel, moved to whole pixels of what p paints on.
        Between them, at a scale of 125 or 150 %, a line of the image is left out."""
        to_screen = p.deviceTransform()
        at, k = to_screen.map(QPointF(rect.topLeft())), to_screen.m11()
        return to_screen.inverted()[0].mapRect(
            QRectF(round(at.x()), round(at.y()), round(rect.width() * k), round(rect.height() * k)))

    def _make_display(self):
        if self._raw_pix is None:
            return
        # ?⑤꼸 ?ш린??留욊쾶 苑?梨꾩슦??base scale 怨꾩궛 (zoom=1.0 = fit)
        pw, ph = self.width(), self.height()
        if pw < 1 or ph < 1:
            return
        iw, ih = self._raw_pix.width(), self._raw_pix.height()
        if iw < 1 or ih < 1:
            return
        base_scale = min(pw / iw, ph / ih)          # fit-to-panel
        final_w = max(1, int(iw * base_scale * self.zoom))
        final_h = max(1, int(ih * base_scale * self.zoom))

        # Everything is placed by _disp_size.  The pixmap has as many pixels as the screen
        # has there: at a scale of 150 % one of _disp_size would be stretched, and the fine
        # lines of a radiograph are lost.
        size = QSize(iw, ih).scaled(final_w, final_h, Qt.AspectRatioMode.KeepAspectRatio)
        W, H = max(1, size.width()), max(1, size.height())
        ratio = max(1.0, min(self.devicePixelRatioF(), math.sqrt(self._DRAWN_MAX / (W * H))))
        result = self._raw_pix.scaled(
            max(1, round(W * ratio)), max(1, round(H * ratio)),
            Qt.AspectRatioMode.IgnoreAspectRatio,
            Qt.TransformationMode.SmoothTransformation
        )
        result.setDevicePixelRatio(ratio)

        # Cross-reference: drawn on the pixmap, so that it stays with the image
        if self._crosshair is not None:
            painter = QPainter(result)
            row_f, col_f = self._crosshair
            ch_x = int(col_f * W / iw)
            ch_y = int(row_f * H / ih)
            pen = QPen(QColor(0, 255, 255), 1)
            pen.setStyle(Qt.PenStyle.DashLine)
            painter.setPen(pen)
            painter.drawLine(0, ch_y, W, ch_y)
            painter.drawLine(ch_x, 0, ch_x, H)
            painter.setPen(QPen(QColor(0, 255, 255), 2))
            painter.drawEllipse(ch_x - 6, ch_y - 6, 12, 12)
            painter.end()

        old, self._disp_size = self._disp_size if self._disp_pix is not None else None, QSize(W, H)
        self._disp_pix = result
        self.update()
        # Another size means other margins, from which the grid works out where
        # the images go.  (Not for every frame of a clip: it repaints all panels.)
        par = self.parent()
        if old != self._disp_size and hasattr(par, '_relayout_panels'):
            par._relayout_panels()
        self._place_overlays()

    def set_active(self, v):
        self._active = v
        self._make_display() if self._raw_pix else self.update()

    def toggle_tags(self, state=None):
        self.show_tags = (not self.show_tags) if state is None else state
        self._refresh_overlay_visibility()

    def set_overlay_visibility(self, show_tags=True, show_annotations=True):
        self.show_tags = bool(show_tags)
        self.show_annotations = bool(show_annotations)
        self._refresh_overlay_visibility()

    def _refresh_overlay_visibility(self):
        if self._bval_overlay is not None:
            if self.show_tags:
                self._update_bvalue_overlay()
            else:
                self._bval_overlay.hide()
        if self._sync_badge is not None:
            if self.show_tags:
                self._update_sync_badge()
            else:
                self._sync_badge.hide()
        self._clip_bar.place()
        self._make_display() if self._raw_pix else self.update()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        if self._raw_pix:
            self._make_display()

    # ?? 洹몃━湲????????????????????????????????????????????????
    def paintEvent(self, event):
        p = QPainter(self)
        # background 洹몃━吏 ?딆쓬 ??WA_TranslucentBackground濡?letterbox ?곸뿭??transparent
        if self._disp_pix:
            # zoom 1.0 ?쒖젏??letterbox(?대?吏媛 ?ㅼ뼱媛?? ?곸뿭 怨꾩궛.
            # ???곸뿭?쇰줈 clip?댁꽌, zoom?쇰줈 _disp_pix媛 而ㅼ졇???몄젒 ?⑤꼸 ?곸뿭??移⑤쾾?섏? ?딄쾶 ??
            zoom = max(0.001, float(self.zoom))
            base_w = int(round(self._disp_size.width()  / zoom))
            base_h = int(round(self._disp_size.height() / zoom))
            # base ?곸뿭??醫뚯긽????paint_offset(媛?議곗젅)? ?곕씪媛吏留?pan_offset? 誘몄쟻??
            # (panning? zoom ?대?吏 ?덉뿉???ㅻⅨ 遺遺꾩쓣 蹂대뒗 嫄곕땲源?clip ?곸뿭? 怨좎젙)
            cx = (self.width()  - base_w) // 2 + self._paint_offset_x
            cy = (self.height() - base_h) // 2 + self._paint_offset_y
            seen = self._in_pixels(p, QRect(cx, cy, base_w, base_h))
            p.setClipRect(seen)

            # ?ㅼ젣 洹몃┫ ?꾩튂 (paint + pan offset 紐⑤몢 ?곸슜)
            x = ((self.width()  - self._disp_size.width())  // 2
                 + self._paint_offset_x + self._pan_offset_x)
            y = ((self.height() - self._disp_size.height()) // 2
                 + self._paint_offset_y + self._pan_offset_y)
            # Smooth only where the pixmap has fewer pixels than the screen: one to one it
            # would blur.
            p.setRenderHint(QPainter.RenderHint.SmoothPixmapTransform,
                            self._disp_pix.devicePixelRatio() != p.device().devicePixelRatioF())
            p.drawPixmap(self._in_pixels(p, QRect(QPoint(x, y), self._disp_size)).topLeft(), self._disp_pix)
            if self._layers is not None and self._shows_all():
                self._layers.paint(self, p)

            # ?? clip ?댁젣 ??letterbox ?곸뿭 ?꾩뿉 ?띿뒪???뚮몢由??ㅻ쾭?덉씠 ??
            # zoom怨?臾닿??섍쾶 ??긽 letterbox ??媛?μ옄由ъ뿉 ?쒖떆?섎룄濡?paintEvent?먯꽌 洹몃┝
            p.setClipRect(seen)   # 湲???뚮몢由щ룄 letterbox ?곸뿭留?
            self._paint_overlay(p, cx, cy, base_w, base_h)
            p.setClipping(False)
        else:
            p.setPen(QColor(65, 65, 65))
            _ph   = min(self.width(), self.height())
            _fpx  = max(10, min(28, round(_ph * 0.028)))
            _pf   = QFont("Arial")
            _pf.setPixelSize(_fpx)
            p.setFont(_pf)
            text = f"Panel {self.panel_id + 1}\n\n{tr('panel_placeholder')}"
            if self.series:
                p.setPen(QColor(150, 150, 150))
                text = (f"Img {self._image_no() + 1} / {len(self._starts)}\n\n"
                        + tr('panel_video' if is_video(self._get_ds()) else 'panel_unreadable'))
            p.drawText(self.rect().adjusted(8, 8, -8, -8),
                       Qt.AlignmentFlag.AlignCenter | Qt.TextFlag.TextWordWrap, text)
            if self._active:
                p.setPen(QPen(QColor(0, 160, 255), 3))
                p.drawRect(1, 1, self.width() - 2, self.height() - 2)

    @staticmethod
    def _overlay_font(width):
        """-> (font, line height) for the text on an image of this width."""
        font = QFont("Consolas")
        size = max(8, min(13, round(width * 0.011)))
        font.setPixelSize(size)
        return font, size + 5

    def _corner_text(self, ds):
        """-> the lines of text in the four corners.  Made once for an image: with several panels
        that move together it takes as long as drawing them."""
        key = id(ds), self._virtual_idx_total(), self.hiding
        if self._corners[0] != key:
            self._corners = key, build_overlay(ds, *key[1], self.hiding), ds       # (ds: so that its id stays its own)
        return self._corners[1]

    def _window_text(self):
        zoom = f"{self.zoom:.1f}x"
        return f"WL {self.wl:.0f}  WW {self.ww:.0f}   {zoom}" if self._window_applies() else zoom

    def bottom_text(self, width):
        """(width on the left, width on the right, height) of the text in the
        lower corners of a clip; that of its last frame, which has the longest."""
        last = self.series[self.clip_range()[1] - 1][1]
        key = (id(last), width, self._window_text(), len(self.series))
        if self._bottom_text[0] != key:
            _tl, _tr, left, right = build_overlay(last, *self._virtual_idx_total(), self.hiding)
            font, line = self._overlay_font(width)
            measure = QFontMetrics(font).horizontalAdvance
            self._bottom_text = key, (5 + max(map(measure, left + [key[2]])),
                                      5 + max(map(measure, right)) if right else 0,
                                      line * (1 + max(len(left), len(right))))
        return self._bottom_text[1]

    def _paint_overlay(self, painter, cx, cy, cw, ch):
        """letterbox ?곸뿭 (cx,cy,cw,ch) ?꾩뿉 DICOM ?쒓렇 ?띿뒪??+ ?쒖꽦 ?뚮몢由?洹몃━湲?
        zoom???곹뼢??諛쏆? ?딆븘 ??긽 letterbox 媛?μ옄由ъ뿉 ?꾩튂."""
        FONT, LH = self._overlay_font(cw)
        painter.setFont(FONT)
        M  = 5

        def draw_text(x_local, y_local, text, right=False):
            """letterbox 醫뚯긽??湲곗? (x_local, y_local) ?꾩튂???⑹깋 洹몃┝???띿뒪??
            right=True硫?letterbox ?곗륫 ?뺣젹."""
            if not text or not text.strip():
                return
            if right:
                # ?곗륫 ?뺣젹??rect = letterbox ?곸뿭
                rect = QRect(cx, cy + y_local - LH + 2, cw - M, LH)
                flags = (Qt.AlignmentFlag.AlignTop | Qt.AlignmentFlag.AlignRight)
                # 洹몃┝??
                rect_s = QRect(cx + 1, cy + y_local - LH + 3, cw - M, LH)
                painter.setPen(QColor(0, 0, 0, 200))
                painter.drawText(rect_s, flags, text)
                painter.setPen(QColor(255, 255, 0))
                painter.drawText(rect, flags, text)
            else:
                ax = cx + x_local; ay = cy + y_local
                painter.setPen(QColor(0, 0, 0, 200))
                painter.drawText(ax + 1, ay + 1, text)
                painter.setPen(QColor(255, 255, 0))
                painter.drawText(ax, ay, text)

        # WL / WW / Zoom (T ?좉? ???
        if self.show_tags:
            draw_text(M, ch - 6, self._window_text())

        # DICOM ?쒓렇 4-corner ?ㅻ쾭?덉씠
        if self.show_tags and self.series:
            ds = self._get_ds()
            if ds is not None:
                tl, tr, bl, br = self._corner_text(ds)
                # ?곷떒 醫?
                for i, line in enumerate(tl):
                    draw_text(M, M + LH * i + LH, line)
                # ?곷떒 ??
                for i, line in enumerate(tr):
                    draw_text(M, M + LH * i + LH, line, right=True)
                # ?섎떒 醫?(WL 以??꾨줈)
                base = ch - 6 - LH
                for i, line in enumerate(reversed(bl)):
                    draw_text(M, base - LH * i, line)
                # ?섎떒 ??
                for i, line in enumerate(reversed(br)):
                    draw_text(M, base - LH * i, line, right=True)

        # ?쒖꽦 ?⑤꼸 ?뚮? ?뚮몢由???letterbox ?곸뿭 媛?μ옄由ъ뿉 (clip ?덉뿉 ?ㅼ뼱??
        if self._active:
            painter.setPen(QPen(QColor(0, 160, 255), 3))
            painter.drawRect(cx + 1, cy + 1, cw - 2, ch - 2)

        # Ctrl-?좏깮??sync ?⑤꼸 ???⑷툑??2px ?뚮몢由?
        if getattr(self, '_sync_selected', False):
            painter.setPen(QPen(QColor(255, 215, 0), 2))
            painter.drawRect(cx + 2, cy + 2, cw - 4, ch - 4)

        if self.show_annotations:
            self._paint_annotations(painter)
        if self._shows_all():
            self._paint_key_badge(painter, cx, cy, cw)

    def _image_to_screen(self, row_f, col_f):
        if self._raw_pix is None or self._disp_pix is None:
            return None
        iw = self._raw_pix.width()
        ih = self._raw_pix.height()
        dw = self._disp_size.width()
        dh = self._disp_size.height()
        if iw <= 0 or ih <= 0 or dw <= 0 or dh <= 0:
            return None
        ox = (self.width() - dw) // 2 + self._paint_offset_x + self._pan_offset_x
        oy = (self.height() - dh) // 2 + self._paint_offset_y + self._pan_offset_y
        return (ox + col_f * dw / iw, oy + row_f * dh / ih)

    # ── Annotations ───────────────────────────────────────────
    # They belong to the image, not to the panel: _Marks has them, and every
    # panel that shows the image draws them.  What is being drawn or dragged is
    # in self._drawing until the button is let go:
    #   what     'new' (measure, arrow, roi), 'outline' (polygon), 'move', 'box'
    #   mark     as it looks now; for 'move' and 'box' a copy of the one in _Marks
    #   key      of its image (_Marks.key)
    @property
    def _store(self):
        return getattr(self.window(), 'marks', None)

    def mark_key(self):
        """What names the image on screen in _Marks, or None."""
        if not self.series or self._store is None:
            return None
        return self._store.key(self.series[self.idx])

    def annotations(self):
        """Those on the image on screen, the oldest first; [] while they are hidden."""
        key = self.mark_key() if self.show_annotations else None
        if key is None:
            return []
        moving = self._drawing['mark'] if self._drawing and self._drawing['what'] in ('move', 'box') else None
        return [moving if moving is not None and m['id'] == moving['id'] else m
                for m in self._store.on(key) if m['type'] != 'key'
                and (self.covered is None or m['id'] in self.covered)]

    def _shows_all(self):
        """Whether what others put on the image is shown, too."""
        return self.show_annotations and self.covered is None

    def key_mark(self):
        """The mark that makes the image on screen a key image, or None."""
        key = self.mark_key()
        return next((m for m in self._store.on(key) if m['type'] == 'key'), None) if key else None

    def _measured(self, kind, points, idx=None):
        """-> what `value` of a mark is on an image of the series, or None: no
        pixel is inside, or the image cannot be read."""
        idx = self.idx if idx is None else idx
        return _measure(kind, points, self.series[idx], lambda: self._get_pixel(idx))

    def _new_mark(self, kind, points, idx=None, **rest):
        """A mark on an image of the series, measured -> it, or None if there is
        nothing to measure or the image has nothing to be recognised by."""
        idx = self.idx if idx is None else idx
        mark = self._store.draw(kind, self.series[idx], points, lambda: self._get_pixel(idx), **rest)
        if mark is not None and self.covered is not None:
            self.covered.add(mark['id'])
        return mark

    def _with_copies(self, mark):
        """A region that was drawn, and the same one on the other b-values of a
        DWI and on the images of a synchronised group: one for each image, though
        several panels may show it."""
        kind, points = mark['type'], mark['points']
        out = [mark]
        di = self.dwi_info
        here = di['slice_pidx'][self.idx] if di is not None and self.idx < len(di['slice_pidx']) else None
        if here is not None:
            for bval in di['b_values']:
                i = di['table'].get((here, bval))
                if i is not None and bval != di['slice_bval'][self.idx]:
                    out.append(self._new_mark(kind, points, i))
        sm, ds = self.sync_manager, self._get_ds()
        if sm is not None and sm.is_active and self._sync_selected and _has_position_tags(ds):
            # (An annotation counts from the corner of a pixel, DICOM from its centre.)
            world = [_pixel_to_world(ds, r - 0.5, c - 0.5) for r, c in points]
            for panel in list(sm._sync_set) if None not in [w if w is None else 1 for w in world] else ():
                if panel is self or not panel.series:
                    continue
                # On a DWI the image of the b-value that is on screen.
                i = panel._nearest_slice(world[0])
                there = panel.series[i][1]
                if not _has_position_tags(there):
                    continue
                to = [_world_to_pixel(there, w) for w in world]
                if any(at is None for at in to):
                    continue
                panel.show_frame(i)
                out.append(panel._new_mark(kind, [(r + 0.5, c + 0.5) for r, c in to]))
        first = {}
        for m in out:
            if m is not None:
                first.setdefault((m['study'], m['image'], m['frame']), m)
        return list(first.values())

    # drawing
    _MARK_COLOURS = {'arrow': QColor(255, 145, 0), 'text': QColor(255, 255, 255),
                     'roi': QColor(0, 255, 170), 'polygon': QColor(0, 255, 170)}

    def _annotation_label_rect(self, x, y, lines, label=None):
        if not lines:
            return None
        font = QFont("Consolas")
        font.setPixelSize(12)
        fm = QFontMetrics(font)
        pad = 4
        width = max(fm.horizontalAdvance(line) for line in lines) + pad * 2
        height = len(lines) * (fm.height() + 1) + pad * 2
        dx, dy = label or (8, -height - 8)
        rx = int(x + dx)
        ry = int(y + dy)
        # Inside the part of the panel in which the image is drawn: the rest is cut off.
        room = self.rect().intersected(self.letterbox() or self.rect()).adjusted(2, 2, -2, -2)
        if ry < room.top():
            ry = int(y + 8)
        rx = max(room.left(), min(rx, room.right() + 1 - width))
        ry = max(room.top(), min(ry, room.bottom() + 1 - height))
        return QRect(rx, ry, width, height)

    def _draw_arrow_head(self, painter, x1, y1, x2, y2, color):
        angle = math.atan2(y2 - y1, x2 - x1)
        size = 12
        for delta in (150, -150):
            a = angle + math.radians(delta)
            px = x2 + math.cos(a) * size
            py = y2 + math.sin(a) * size
            painter.drawLine(int(x2), int(y2), int(px), int(py))

    def _on_screen(self, mark):
        """Its points in the panel, [] if there is no image to place them on."""
        at = [self._image_to_screen(*p) for p in mark['points']]
        return [] if None in at else at

    def _label_of(self, mark):
        """-> (where its box hangs, what it says, QRect of the box); the last is
        None when it has none."""
        at, lines = self._on_screen(mark), hvm.lines(mark)
        if not at or not lines:
            return None, lines, None
        xs, ys = zip(*at)
        anchor = {'measure': (sum(xs) / 2, sum(ys) / 2), 'text': at[0]}.get(
            mark['type'], (max(xs), min(ys)))
        return anchor, lines, self._annotation_label_rect(*anchor, lines, mark.get('label'))

    def _paint_annotation(self, painter, mark, unfinished=False):
        kind, at = mark['type'], self._on_screen(mark)
        if not at:
            return
        color = self._MARK_COLOURS.get(kind, QColor(255, 210, 0))
        painter.setPen(QPen(color, 2, Qt.PenStyle.DashLine if unfinished else Qt.PenStyle.SolidLine))
        painter.setBrush(Qt.BrushStyle.NoBrush)
        if kind in ('measure', 'arrow'):
            (x1, y1), (x2, y2) = at
            painter.drawLine(int(x1), int(y1), int(x2), int(y2))
            if kind == 'arrow':
                self._draw_arrow_head(painter, x1, y1, x2, y2, color)
        elif kind == 'roi':
            (x1, y1), (x2, y2) = at
            painter.drawEllipse(int(min(x1, x2)), int(min(y1, y2)), int(abs(x2 - x1)), int(abs(y2 - y1)))
        elif kind == 'polygon':
            shape = QPolygonF([QPointF(x, y) for x, y in at])
            if unfinished:
                painter.drawPolyline(shape)
                if len(at) > 2:             # a click here closes it
                    painter.drawEllipse(QPointF(*at[0]), 4, 4)
            else:
                painter.drawPolygon(shape)
        _anchor, lines, rect = self._label_of(mark)
        if rect is None:
            return
        font = QFont("Consolas")
        font.setPixelSize(12)
        painter.setFont(font)
        fm = QFontMetrics(font)
        painter.fillRect(rect, QColor(0, 0, 0, 170))
        painter.setPen(color)
        for i, line in enumerate(lines):
            painter.drawText(rect.x() + 4, rect.y() + 4 + fm.ascent() + i * (fm.height() + 1), line)

    def _paint_annotations(self, painter):
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        for mark in self.annotations():
            self._paint_annotation(painter, mark)
        drawing = self._drawing
        if drawing is None or drawing['what'] not in ('new', 'outline') or drawing['key'] != self.mark_key():
            return
        mark = drawing['mark']
        if drawing['what'] == 'outline':
            mark = {**mark, 'points': [*mark['points'], drawing['at']]}
        elif mark['type'] == 'measure':
            mark = {**mark, 'value': self._measured('measure', mark['points'])}
        self._paint_annotation(painter, mark, unfinished=True)

    def _paint_key_badge(self, painter, cx, cy, cw):
        """This is a key image: for the reader, not in a picture that is copied."""
        if self._clip_bar.is_captured() or self.key_mark() is None:
            return
        font = QFont(self._overlay_font(cw)[0])
        font.setBold(True)
        painter.setFont(font)
        text = "★ KEY"
        width = QFontMetrics(font).horizontalAdvance(text) + 12
        box = QRect(cx + (cw - width) // 2, cy + 6, width, QFontMetrics(font).height() + 4)
        painter.fillRect(box, QColor(0, 0, 0, 170))
        painter.setPen(QColor(255, 205, 60))
        painter.drawText(box, Qt.AlignmentFlag.AlignCenter, text)

    # finding
    def _annotation_label_at(self, pos):
        """-> (annotation whose box is here, where the box hangs, its QRect)"""
        for mark in reversed(self.annotations()):
            anchor, _lines, rect = self._label_of(mark)
            if rect is not None and rect.adjusted(-4, -4, 4, 4).contains(pos.toPoint()):
                return mark, anchor, rect
        return None, None, None

    def _distance_to_segment(self, px, py, ax, ay, bx, by):
        vx = bx - ax
        vy = by - ay
        wx = px - ax
        wy = py - ay
        denom = vx * vx + vy * vy
        if denom <= 1e-6:
            return math.hypot(px - ax, py - ay)
        t = max(0.0, min(1.0, (wx * vx + wy * vy) / denom))
        cx = ax + t * vx
        cy = ay + t * vy
        return math.hypot(px - cx, py - cy)

    def _annotation_body_at(self, pos):
        """The annotation whose line is here.  An ellipse can also be taken hold
        of inside, unless a tool is chosen: then something is to be drawn there."""
        px, py = pos.x(), pos.y()
        for mark in reversed(self.annotations()):
            at = self._on_screen(mark)
            if not at:
                continue
            if mark['type'] in ('measure', 'arrow'):
                if self._distance_to_segment(px, py, *at[0], *at[1]) <= 7:
                    return mark
            elif mark['type'] == 'roi':
                (x1, y1), (x2, y2) = at
                rx, ry = max(4.0, abs(x2 - x1) / 2), max(4.0, abs(y2 - y1) / 2)
                far = math.hypot((px - (x1 + x2) / 2) / rx, (py - (y1 + y2) / 2) / ry)
                near = 7 / min(rx, ry)
                if far <= 1.06 and self._annotation_tool() == 'none' or abs(far - 1) <= near:
                    return mark
            elif mark['type'] == 'polygon':
                if any(self._distance_to_segment(px, py, *a, *b) <= 7
                       for a, b in zip(at, at[1:] + at[:1])):
                    return mark
        return None

    def _annotation_at(self, pos):
        return self._annotation_label_at(pos)[0] or self._annotation_body_at(pos)

    def _annotation_tool(self):
        return getattr(self.window(), '_annotation_tool', 'none')

    def _annotation_error(self, exc):
        traceback.print_exc()
        self._drawing = None
        win = self.window()
        if hasattr(win, 'statusBar'):
            win.statusBar().showMessage(f"Annotation error: {exc}", 5000)
        self.update()

    # what other modules draw on the image (hv_extend.Layers)
    @property
    def _layers(self):
        return getattr(self.window(), 'layers', None)

    def _press_layer(self, real, pos):
        """A press of the left button at pos in the panel `real`, which is seen
        there -> whether it was for a layer."""
        win, layers = self.window(), self._layers
        if (layers is None or not real._shows_all() or real._raw_pix is None
                or self._annotation_tool() != 'none' or win._pan_mode or not layers.press(real, pos)):
            return False
        real.player.stop()
        win.viewer_grid._activate(real)
        real._ann_press = True
        if real is not self and QApplication.mouseButtons() & Qt.MouseButton.LeftButton:
            real.grabMouse()            # (else it was let go while the layer asked something)
        return True

    # The mouse.  Its place is a QPointF: a screen has more pixels than there are whole steps,
    # and a step can be several of a large image.
    def _annotation_press(self, pos):
        """A press of the left button -> whether it was for the annotations."""
        self.player.stop()              # what is drawn belongs to one frame
        self._ann_press = self._begin_drawing(pos)
        return self._ann_press

    def _begin_drawing(self, pos):
        try:
            tool = self._annotation_tool()
            row, col = self._screen_to_image(pos.x(), pos.y())
            if self._drawing is not None and self._drawing['what'] == 'outline':
                if self._drawing['key'] == self.mark_key():
                    if row is not None:
                        self._add_corner(pos, (row, col))
                    return True
                self._drawing = None
            mark, anchor, rect = self._annotation_label_at(pos)
            if mark is not None:
                at = pos.toPoint()          # the box is moved by whole steps, as it is painted
                self._drawing = {'what': 'box', 'key': self.mark_key(), 'mark': dict(mark), 'was': mark,
                                 'grab': (at.x() - rect.x() + anchor[0], at.y() - rect.y() + anchor[1])}
                return True
            if row is None:
                return False
            mark = self._annotation_body_at(pos)
            if mark is not None:
                self._drawing = {'what': 'move', 'key': self.mark_key(), 'mark': dict(mark), 'was': mark,
                                 'from': (row, col)}
                return True
            if tool == 'none' or not self.series or self._store is None:
                return False
            key = self._store.key(self.series[self.idx], make=True)
            if key is None:
                return False
            if tool == 'text':
                text, ok = QInputDialog.getText(self, tr('mark_text_title'), tr('mark_text_label'))
                if ok and text.strip():
                    self._store.put([self._new_mark('text', [(row, col)], text=text.strip())])
                return True
            if tool == 'polygon':
                for panel in getattr(self.parentWidget(), 'panels', ()):
                    panel.stop_drawing()            # one that was left unfinished
                self._drawing = {'what': 'outline', 'key': key, 'at': (row, col), 'pressed': True,
                                 'traced': 0, 'mark': {'type': 'polygon', 'points': [(row, col)]}}
            else:
                self._drawing = {'what': 'new', 'key': key,
                                 'mark': {'type': tool, 'points': [(row, col), (row, col)]}}
            return True
        except Exception as exc:
            self._annotation_error(exc)
            return True

    def _annotation_move(self, pos):
        """The mouse has moved -> whether that was for the annotations."""
        drawing = self._drawing
        if drawing is None:
            return False
        try:
            mark = drawing['mark']
            if drawing['what'] == 'box':
                at = pos.toPoint()
                mark['label'] = [at.x() - drawing['grab'][0], at.y() - drawing['grab'][1]]
                self.update()
                return True
            row, col = self._screen_to_image(pos.x(), pos.y())
            if row is None:
                return True
            if drawing['what'] == 'move':
                dr, dc = row - drawing['from'][0], col - drawing['from'][1]
                mark['points'] = [[r + dr, c + dc] for r, c in drawing['was']['points']]
            elif drawing['what'] == 'new':
                mark['points'][1] = (row, col)
            else:
                drawing['at'] = (row, col)
                (x0, y0) = self._image_to_screen(*mark['points'][-1])
                far, last = math.hypot(pos.x() - x0, pos.y() - y0), mark['points'][-1]
                if drawing['pressed'] and far >= (2 if drawing['traced'] else 5) and math.hypot(
                        row - last[0], col - last[1]) >= 0.3:
                    mark['points'].append((row, col))
                    drawing['traced'] += 1
            self.update()
            return True
        except Exception as exc:
            self._annotation_error(exc)
            return True

    def _annotation_release(self, pos):
        """The left button was let go -> whether that was for the annotations."""
        drawing = self._drawing
        if drawing is None:
            return False
        try:
            if drawing['what'] == 'outline':
                self._annotation_move(pos)
                drawing['pressed'] = False
                # Traced from the start: letting go closes it.  Else more points follow.
                if drawing['traced'] > 2 and drawing['traced'] + 1 == len(drawing['mark']['points']):
                    self.finish_outline()
                return True
            self._annotation_move(pos)
            self._drawing = None
            mark = drawing['mark']
            if drawing['what'] == 'box':
                changed = mark if mark.get('label') != drawing['was'].get('label') else None
            elif drawing['what'] == 'move':
                changed = None
                if mark['points'] != drawing['was']['points']:
                    mark['points'] = hvm.rounded(mark['points'])
                    if mark['type'] in hvm.MEASURED:
                        mark['value'] = self._measured(mark['type'], mark['points'])
                    if mark.get('value', True) is not None:     # else it is off the image: back again
                        changed = mark
            else:
                a, b = mark['points']
                if self._screen_to_image(pos.x(), pos.y())[0] is not None and math.hypot(
                        b[0] - a[0], b[1] - a[1]) >= 2:
                    self._keep(self._new_mark(mark['type'], mark['points']))
                self.update()
                return True
            if changed is not None:
                self._store.put([{**changed, 'changed': hvm.stamp(drawing['was'])}])
            self.update()
            return True
        except Exception as exc:
            self._annotation_error(exc)
            return True

    def _keep(self, mark):
        """Something has been drawn: keep it, a region also where it has copies."""
        if mark is not None:
            self._store.put(self._with_copies(mark) if mark['type'] in ('roi', 'polygon') else [mark])

    # an outline, traced or point by point
    def _add_corner(self, pos, at):
        points = self._drawing['mark']['points']
        first = self._image_to_screen(*points[0])
        if len(points) > 2 and math.hypot(pos.x() - first[0], pos.y() - first[1]) <= 8:
            self.finish_outline()
            return
        points.append(at)
        self._drawing.update(at=at, pressed=True)
        self.update()

    def is_outlining(self):
        return self._drawing is not None and self._drawing['what'] == 'outline'

    def finish_outline(self):
        points, self._drawing = self._drawing['mark']['points'], None
        points = [p for i, p in enumerate(points) if i == 0 or p != points[i - 1]]
        if len(points) > 2:
            self._keep(self._new_mark('polygon', points))
        self.update()

    def undo_corner(self):
        points = self._drawing['mark']['points']
        points.pop()
        if not points:
            self._drawing = None
        self.update()

    def stop_drawing(self):
        if self._drawing is not None:
            self._drawing = None
            self.update()

    def delete_last_annotation(self):
        """The one made last on the image on screen -> whether there was one."""
        marks = self.annotations()
        return bool(marks) and self.delete_annotation(marks[-1])

    def delete_annotation(self, mark):
        self._drawing = None
        self._store.put([hvm.deleted(mark)])
        return True

    # ?? 留덉슦?????????????????????????????????????????????????
    def mousePressEvent(self, event):
        # 媛?以꾩엫/?ㅻ쾭???곹깭?먯꽌 z-order 湲곕컲?쇰줈 吏꾩쭨 蹂댁씠???⑤꼸??李얠븘 ?꾩엫.
        # QMouseEvent ?ъ깮?깆? PyQt 踰꾩쟾 媛??쒓렇?덉쿂 李⑥씠濡??꾪뿕 ??吏곸젒 ?곹깭留??뗭뾽.
        self._ann_press = False
        vg   = self.parentWidget()
        real = self
        r    = None      # panel whose letterbox contains the click (or None)
        gx   = gy = 0
        if vg is not None and hasattr(vg, '_panel_at_global'):
            gx = self.x() + event.pos().x()
            gy = self.y() + event.pos().y()
            r  = vg._panel_at_global(gx, gy)
            if r is not None:
                real = r
        ann_pos = event.position() + QPointF(self.pos() - real.pos())

        # Ctrl+click ??toggle clicked panel + auto-include the currently active panel
        if (event.button() == Qt.MouseButton.LeftButton
                and event.modifiers() & Qt.KeyboardModifier.ControlModifier):
            sm = real.sync_manager
            if sm is not None:
                sm.ctrl_toggle(real)
                # In overlap mode self may differ from real ??include it too
                if self is not real and self.sync_manager is not None:
                    self.sync_manager.ctrl_toggle(self)
                # Auto-include the currently active panel so the user never has
                # to Ctrl+click a panel that is already focused/active
                vg_parent = self.parentWidget()
                if vg_parent is not None and hasattr(vg_parent, 'active_panel'):
                    active = vg_parent.active_panel
                    if (active is not None
                            and active is not real
                            and active is not self
                            and active.sync_manager is not None):
                        active.sync_manager.ctrl_add(active)
            event.accept()
            return

        if (event.button() == Qt.MouseButton.LeftButton
                and not (event.modifiers() & Qt.KeyboardModifier.ControlModifier)):
            if (real.is_outlining() or real._annotation_at(ann_pos)) and real._annotation_press(ann_pos):
                if vg is not None and hasattr(vg, '_activate'):
                    vg._activate(real)
                if real is not self and real._drawing is not None:
                    real.grabMouse()
                event.accept()
                return
            if (event.modifiers() == Qt.KeyboardModifier.NoModifier
                    and self._press_layer(real, ann_pos.toPoint())):
                event.accept()
                return

        if event.button() == Qt.MouseButton.RightButton:
            if real.is_outlining():
                real.finish_outline()
                event.accept()
                return
            item = real._annotation_at(ann_pos)
            if item is not None:
                if vg is not None and hasattr(vg, '_activate'):
                    vg._activate(real)
                real.player.stop()
                menu = QMenu(real)
                delete_action = menu.addAction(tr('mark_delete'))
                chosen = menu.exec(event.globalPosition().toPoint())
                if chosen is delete_action and real.delete_annotation(item):
                    win = real.window()
                    if hasattr(win, 'statusBar'):
                        win.statusBar().showMessage(tr('mark_deleted'), 5000)
                event.accept()
                return

        if (event.button() == Qt.MouseButton.LeftButton
                and getattr(self.window(), '_annotation_tool', 'none') != 'none'):
            if vg is not None and hasattr(vg, 'active_panel') and real is not vg.active_panel:
                vg._activate(real)
            if real is not self and vg is not None:
                vg._activate(real)
            if real._annotation_press(ann_pos):
                if real is not self and real._drawing is not None:
                    real.grabMouse()
                event.accept()
                return

        # Plain left click: clear sync group when clicking a non-member viewport
        # or the black letterbox area.  Badge clicks never reach here (child accepts).
        if event.button() == Qt.MouseButton.LeftButton:
            sm = self.sync_manager
            if sm is not None:
                if r is None and self.series:
                    # Click landed in the black letterbox border (not in any image rect)
                    sm.ctrl_clear()
                elif r is not None and r not in sm._sync_set:
                    # Click on a viewport that is not part of the sync group
                    sm.ctrl_clear()

        if real is not self:
            # ?쒖꽦 ?⑤꼸 ?꾪솚 + ?쒕옒洹??숈븞??醫뚰몴 異붿쟻? real???대떦
            vg._activate(real)
            real._last_pos   = QPoint(gx - real.x(), gy - real.y())
            real._pan_wanted = None
            real._drag_accum = 0
            real._drag_moved = False
            real._gap_accum_x   = 0
            real._gap_accum_y   = 0
            real._gap_locked_ax = None
            # ?댄썑 mouse move/release??grabMouse濡?real??諛쏆쓬
            real.grabMouse()
            # Panning 紐⑤뱶 + 醫뚰겢由????ロ엺 ??
            if (event.button() == Qt.MouseButton.LeftButton
                    and getattr(self.window(), '_pan_mode', False)):
                real.setCursor(Qt.CursorShape.ClosedHandCursor)
            event.accept()
            return

        self._last_pos   = event.pos()
        self._pan_wanted = None
        self._drag_accum = 0
        self._drag_moved = False
        # Shift+?쒕옒洹??꾩쟻/lock 由ъ뀑 (???쒕옒洹??몄뀡 ?쒖옉)
        self._gap_accum_x   = 0
        self._gap_accum_y   = 0
        self._gap_locked_ax = None
        # Panning 紐⑤뱶 + 醫뚰겢由????ロ엺 ??而ㅼ꽌
        if (event.button() == Qt.MouseButton.LeftButton
                and getattr(self.window(), '_pan_mode', False)):
            self.setCursor(Qt.CursorShape.ClosedHandCursor)
        self.clicked.emit(self)

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton and (
                self._layers is not None and self._layers.release(self, event.pos())
                or self._annotation_release(event.position()) or self._ann_press):
            self._ann_press = False
            if QWidget.mouseGrabber() is self:
                self.releaseMouse()
            event.accept()
            return

        # cross-link 紐⑤뱶: 醫뚰겢由?씠怨??쒕옒洹명븯吏 ?딆? 寃쎌슦 ??crosshair ?ㅼ젙
        if (self.cross_link
                and event.button() == Qt.MouseButton.LeftButton
                and not self._drag_moved
                and self.series):
            self._emit_cross_click(event.position())
        # Shift+?대┃(?쒕옒洹??놁쓬) ??洹몃９ sync ?좉? (Shift+?쒕옒洹몃뒗 ?대?吏 ?대룞)
        if (event.button() == Qt.MouseButton.LeftButton
                and not self._drag_moved
                and event.modifiers() & Qt.KeyboardModifier.ShiftModifier
                and self.sync_manager is not None):
            self.sync_manager.ctrl_toggle(self)
        # Panning 紐⑤뱶硫??ㅼ떆 ?대┛ ?먯쑝濡?
        if (event.button() == Qt.MouseButton.LeftButton
                and getattr(self.window(), '_pan_mode', False)):
            self.setCursor(Qt.CursorShape.OpenHandCursor)
        self._last_pos   = None
        self._drag_accum = 0
        # mousePress?먯꽌 grabMouse瑜??덉쓣 ???덉쓬 ???덉쟾?섍쾶 ?댁젣
        if QApplication.mouseButtons() == Qt.MouseButton.NoButton:
            try:
                self.releaseMouse()
            except Exception:
                pass

    def mouseDoubleClickEvent(self, event):
        """?⑤꼸 ?붾툝?대┃ ??Space ?좉?怨??숈씪 (1횞1 ??multi-panel)."""
        if event.button() != Qt.MouseButton.LeftButton:
            return
        # z-order ???⑤꼸濡??꾩엫 (?쒖꽦 ?⑤꼸??洹??⑤꼸濡?留뚮벀)
        vg, real = self.parentWidget(), self
        if vg is not None and hasattr(vg, '_panel_at_global'):
            gx = self.x() + event.pos().x()
            gy = self.y() + event.pos().y()
            real = vg._panel_at_global(gx, gy)
            if real is not None and real is not self:
                vg._activate(real)
        if self._annotation_tool() != 'none':
            # Two quick clicks while drawing: the end of an outline, or the next
            # measurement begun close to where the last one was.
            if real is not None and real.is_outlining():
                real.finish_outline()
                self._ann_press = True
            else:
                self.mousePressEvent(event)
            return
        if (real is not None and event.modifiers() == Qt.KeyboardModifier.NoModifier
                and not real._annotation_at(at := event.position() + QPointF(self.pos() - real.pos()))
                and self._press_layer(real, at.toPoint())):
            return                          # taken hold of a second time, quickly
        win = self.window()
        if hasattr(win, '_toggle_panel_zoom'):
            win._toggle_panel_zoom()

    def _emit_cross_click(self, pos):
        """?대┃ ?꾩튂瑜?3D ?붾뱶 醫뚰몴濡?蹂?섑빐 cross_clicked ?쒓렇??諛쒖떊."""
        ds = self._get_ds()
        if ds is None or not _has_position_tags(ds):
            return
        row_f, col_f = self._screen_to_image(pos.x(), pos.y())
        if row_f is None:
            return
        world = _pixel_to_world(ds, row_f, col_f)
        if world is None:
            return
        self._crosshair = (row_f, col_f)
        self._make_display()
        self.cross_clicked.emit(self, world)

    def _screen_to_image(self, sx, sy):
        """?붾㈃ ?쎌?(sx,sy) ???대?吏 ?쎌?(row_f, col_f). 踰붿쐞 諛뽰씠硫?None,None.
        zoom + paint_offset(媛? + pan_offset 紐⑤몢 諛섏쁺."""
        if self._raw_pix is None or self._disp_pix is None:
            return None, None
        iw = self._raw_pix.width()
        ih = self._raw_pix.height()
        dw = self._disp_size.width()
        dh = self._disp_size.height()
        # _disp_pix媛 洹몃젮吏??widget ??醫뚯긽????paintEvent? ?숈씪 ??
        ox = (self.width()  - dw) // 2 + self._paint_offset_x + self._pan_offset_x
        oy = (self.height() - dh) // 2 + self._paint_offset_y + self._pan_offset_y
        lx = sx - ox
        ly = sy - oy
        if lx < 0 or ly < 0 or lx >= dw or ly >= dh:
            return None, None
        return ly * ih / dh, lx * iw / dw   # row_f, col_f

    def set_crosshair_from_world(self, world):
        """?몃??먯꽌 world 醫뚰몴瑜?諛쏆븘 援먯감???ㅼ젙 + 媛??媛源뚯슫 ?щ씪?댁뒪濡??대룞.
        Cross-link???щ씪?댁뒪 ?꾩튂留??숆린????W/L? ?덈? 蹂寃쏀븯吏 ?딅뒗??
        DWI ?쒕━利덈뒗 ?꾩옱 b-value瑜??좎???梨??대??숈쟻 ?꾩튂留??대룞."""
        if not self.series:
            return
        best_i = self._nearest_slice(world)
        self.idx = best_i
        ds = self.series[best_i][1]
        self._crosshair = _world_to_pixel(ds, world) if _has_position_tags(ds) else None
        self._render()

    def clear_crosshair(self):
        self._crosshair = None
        if self._raw_pix:
            self._make_display()

    # ?? DWI b-value support ??????????????????????????????????

    def _build_dwi_info(self):
        """Scan series headers for multi-b-value DWI and build position/b-value tables."""
        self.dwi_info = None
        if not self.series or self.keys:
            return
        slice_bvals = _of_each(self.series, _get_bvalue)
        unique_bvals = sorted({b for b in slice_bvals if b is not None})
        if len(unique_bvals) < 2:
            return  # not multi-b-value DWI
        slice_pos   = _of_each(self.series, _slice_pos_key)

        # Map rounded position ??sequential position index
        pos_keys  : list  = []
        pos_to_pi : dict  = {}
        for pos in slice_pos:
            if pos is None:
                continue
            rp = round(pos, 1)
            if rp not in pos_to_pi:
                pos_to_pi[rp] = len(pos_keys)
                pos_keys.append(rp)

        # (pos_index, bval) ??first slice index at that combination
        table     : dict  = {}
        slice_pidx: list  = []
        for i, (pos, bval) in enumerate(zip(slice_pos, slice_bvals)):
            rp   = round(pos, 1) if pos is not None else None
            pidx = pos_to_pi.get(rp) if rp is not None else None
            slice_pidx.append(pidx)
            if pidx is not None and bval is not None:
                table.setdefault((pidx, bval), i)

        # per-b-value list of raw slice indices (sorted by their order in series)
        b_value_slices = {bv: [i for i, b in enumerate(slice_bvals) if b == bv]
                          for bv in unique_bvals}

        self.dwi_info = {
            'b_values'      : unique_bvals,
            'pos_keys'      : pos_keys,
            'pos_to_pi'     : pos_to_pi,
            'table'         : table,
            'slice_bval'    : slice_bvals,
            'slice_pidx'    : slice_pidx,
            'b_value_slices': b_value_slices,
        }

    def _build_position_cache(self):
        """Pre-compute per-slice ImagePositionPatient and its projection onto the
        series normal.  Called at series load time.

        Algorithm (user spec):
          normal = cross(IOP_row, IOP_col) ??normalised
          per slice: center = IPP + (cols-1)/2*ps[1]*row_dir + (rows-1)/2*ps[0]*col_dir
          sync lookup: argmin |dot(broadcast_center, recv_normal) - recv_proj_i|
        """
        self._series_normal     = None
        self._slice_centers     = []     # 3-D center of each slice (np.array), or None
        self._slice_projections = []     # dot(IPP, series_normal) per slice, or None
        if not self.series or self.keys:
            return
        # Determine series normal from the first slice that has IOP
        normal = None
        for i in self._starts:
            try:
                iop  = np.array([float(x) for x in self.series[i][1].ImageOrientationPatient],
                                dtype=np.float64)
                n    = np.cross(iop[:3], iop[3:])
                nlen = float(np.linalg.norm(n))
                if nlen > 1e-9:
                    normal = n / nlen
                    break
            except Exception:
                continue
        if normal is None:
            return
        self._series_normal = normal
        # Cache slice CENTER and dot(IPP, normal) for every slice.
        # Center = IPP + half-FOV offset along row/col directions.
        # dot(IPP, normal) suffices for receiver lookup because all points on
        # the same plane share the same projection along the plane's own normal.
        def centre(ds):
            try:
                ipp = np.array([float(x) for x in ds.ImagePositionPatient],
                               dtype=np.float64)
                iop = np.array([float(x) for x in ds.ImageOrientationPatient],
                               dtype=np.float64)
                ps   = [float(x) for x in ds.PixelSpacing]
                rows = int(ds.Rows)
                cols = int(ds.Columns)
                return (ipp
                        + (cols - 1) / 2.0 * ps[1] * iop[:3]
                        + (rows - 1) / 2.0 * ps[0] * iop[3:]), float(np.dot(ipp, normal))
            except Exception:
                return None, None

        for center, projection in _of_each(self.series, centre):
            self._slice_centers.append(center)
            self._slice_projections.append(projection)

    def _nearest_slice(self, world):
        """Index of the image closest to a point; of a clip, the frame that is on screen."""
        i = (self._find_dwi_slice(world) if self.dwi_info is not None
             else _find_best_slice(self.series, world))
        return self._stay_in_clip(i)

    def _stay_in_clip(self, i):
        same = is_clip(self.series[i][1]) and self._image_no(i) == self._image_no()
        return self.idx if same else i

    def _find_dwi_slice(self, world):
        """For DWI: find anatomically closest slice while preserving the current b-value.
        Prevents interleaved DWI (b0/b1000 at identical positions) from jumping b-values."""
        best_i = _find_best_slice(self.series, world)
        di = self.dwi_info
        if di is None:
            return best_i
        pidx = (di['slice_pidx'][best_i]
                if best_i < len(di['slice_pidx']) else None)
        if pidx is None:
            return best_i
        # Use active filter b-value; fall back to the b-value of the current slice
        target_bval = self._active_bval_filter
        if target_bval is None:
            target_bval = (di['slice_bval'][self.idx]
                           if self.idx < len(di['slice_bval']) else None)
        if target_bval is None:
            return best_i
        same = di['table'].get((pidx, target_bval))
        return same if same is not None else best_i

    def _setup_bvalue_overlay(self):
        """Create BValueOverlay when series is multi-b-value DWI; teardown otherwise."""
        self._teardown_bvalue_overlay()
        if self.dwi_info is None:
            return
        ov = BValueOverlay(self.dwi_info['b_values'], parent=self)
        ov.b_value_clicked.connect(self._on_bvalue_selected)
        self._bval_overlay = ov

    def _teardown_bvalue_overlay(self):
        if self._bval_overlay is not None:
            self._bval_overlay.hide()
            self._bval_overlay.setParent(None)
            self._bval_overlay.deleteLater()
            self._bval_overlay = None

    def _update_bvalue_overlay(self):
        """Sync active-badge highlight and reposition overlay inside the letterbox."""
        ov = self._bval_overlay
        if ov is None:
            return
        # Hide with tags
        if not self.show_tags:
            ov.hide()
            return
        # Sync which badge is active (filter takes priority; fall back to per-slice tag)
        di = self.dwi_info
        active_bval = self._active_bval_filter
        if active_bval is None and di and 0 <= self.idx < len(di['slice_bval']):
            active_bval = di['slice_bval'][self.idx]
        if active_bval is not None:
            ov.set_active_bval(active_bval)
        # Reposition: bottom-left of the image letterbox
        if self._disp_pix is None or not self.series:
            ov.hide()
            return
        zoom   = max(0.001, float(self.zoom))
        base_w = int(round(self._disp_size.width()  / zoom))
        base_h = int(round(self._disp_size.height() / zoom))
        cx = (self.width()  - base_w) // 2 + self._paint_offset_x
        cy = (self.height() - base_h) // 2 + self._paint_offset_y
        MARGIN = 8
        ov.adjustSize()
        oy = cy + base_h - ov.height() - MARGIN
        ov.move(cx + MARGIN, max(cy + MARGIN, oy))
        ov.show()
        ov.raise_()

    def _on_bvalue_selected(self, bval):
        """Badge click: filter the slice stack to only the chosen b-value pool.
        Scrolling, drag, and key-nav will be restricted to that pool until another
        badge is clicked.  Img counter shows position within the filtered pool."""
        if not self.dwi_info or not self.series:
            return
        di   = self.dwi_info
        pool = di['b_value_slices'].get(bval, [])
        if not pool:
            return
        self._active_bval_filter = bval
        # 현재 z-위치(pidx) 보존: 같은 해부학적 위치의 새 b-value 슬라이스로 이동
        cur_pidx = (di['slice_pidx'][self.idx]
                    if self.idx < len(di['slice_pidx']) else None)
        same_pos = di['table'].get((cur_pidx, bval)) if cur_pidx is not None else None
        self.idx = same_pos if same_pos is not None else pool[0]
        self._render()

    # ?? slice navigation (respects active b-value filter pool) ??

    def _navigate_slice(self, step, images=False):
        """Go step slices or frames on, within the b-value that is shown if one
        is.  images: whole images, a clip being one; it goes on playing."""
        if not self.series or self._drawing is not None:
            return                         # (a drawing belongs to the image it was begun on)
        playing = self.player.on
        self.player.stop()
        new_idx = self._index_after(step, images)
        if new_idx != self.idx:
            self.idx = new_idx
            self._render()
            if self.sync_manager:
                self.sync_manager.broadcast_scroll(self, delta=step, images=images)
        if playing and images:
            self.player.start()

    def _index_after(self, step, images=False):
        if self._active_bval_filter is not None and self.dwi_info:
            pool = self.dwi_info['b_value_slices'].get(self._active_bval_filter, [])
            if pool:
                cur_pos = pool.index(self.idx) if self.idx in pool else 0
                return pool[max(0, min(len(pool) - 1, cur_pos + step))]
        if images:
            now = self._image_no()
            to = max(0, min(len(self._starts) - 1, now + step))
            return self.idx if to == now else self._starts[to]
        return max(0, min(len(self.series) - 1, self.idx + step))

    def _virtual_idx_total(self):
        """Return (display_idx, display_total) for the Img counter.
        When a b-value filter is active, reports position within the filtered pool."""
        if self._active_bval_filter is not None and self.dwi_info:
            pool = self.dwi_info['b_value_slices'].get(self._active_bval_filter, [])
            if pool:
                try:
                    vi = pool.index(self.idx)
                except ValueError:
                    vi = 0
                return vi, len(pool)
        return self._image_no(), len(self._starts)

    # ?? 洹몃９ ?숆린????????????????????????????????????????????

    def setup_sync(self, manager):
        """Attach panel to a GroupSyncManager and create the ??badge overlay."""
        self.sync_manager = manager
        manager.register(self)
        badge = SyncBadge(parent=self)
        badge.set_active(False)
        badge.clicked.connect(lambda: manager.ctrl_toggle(self))
        self._sync_badge = badge

    def _update_sync_badge(self):
        """Below the text in the upper left corner: over it, it would hide the name of the
        patient.  With that text it is hidden, and in pictures that are copied or saved."""
        badge = self._sync_badge
        if badge is None:
            return
        if not self.show_tags or self._clip_bar.is_captured() or self._disp_pix is None or not self.series:
            badge.hide()
            return
        zoom   = max(0.001, float(self.zoom))
        base_w = int(round(self._disp_size.width()  / zoom))
        base_h = int(round(self._disp_size.height() / zoom))
        cx = (self.width()  - base_w) // 2 + self._paint_offset_x
        cy = (self.height() - base_h) // 2 + self._paint_offset_y
        MARGIN = 8
        below = 11 + self._overlay_font(base_w)[1] * len(self._corner_text(self._get_ds())[0])
        badge.move(cx + MARGIN, cy + max(MARGIN, min(below, base_h - badge.height() - MARGIN)))
        badge.show()
        badge.raise_()

    def sync_scroll_delta(self, delta, images=False):
        """Receive cross-plane broadcast: step by delta (used when planes are perpendicular)."""
        if not self.series:
            return
        self.player.stop()
        new_idx = (self._index_after(delta, True) if images
                   else max(0, min(len(self.series) - 1, self.idx + delta)))
        if new_idx != self.idx:
            self.idx = new_idx
            self._render()

    def sync_scroll_to_world(self, world):
        """Receive broadcast scroll: navigate to closest slice at world position.
        Algorithm: project broadcast center onto this series' own normal; find argmin."""
        if not self.series:
            return
        if self.dwi_info is not None:
            idx = self._find_dwi_slice(world)
        elif self._series_normal is not None and self._slice_projections:
            # dot(broadcast_IPP, recv_normal) vs dot(IPP_i, recv_normal) per slice
            target = float(np.dot(world, self._series_normal))
            best_i, best_d = 0, float('inf')
            for i, proj in enumerate(self._slice_projections):
                if proj is None:
                    continue
                d = abs(proj - target)
                if d < best_d:
                    best_d, best_i = d, i
            idx = best_i
        else:
            idx = _find_best_slice(self.series, world)
        idx = self._stay_in_clip(max(0, min(len(self.series) - 1, idx)))
        if idx != self.idx:
            self.idx = idx
            self._render()

    def sync_set_wl(self, wl, ww):
        if not self.series:
            return
        self.wl = wl
        self.ww = ww
        self._render()

    def sync_set_zoom(self, zoom):
        if not self.series:
            return
        self.zoom = max(0.05, min(30.0, zoom))
        self._make_display()

    def sync_pan_delta(self, dx, dy):
        if not self.series:
            return
        self._pan_offset_x += dx
        self._pan_offset_y += dy
        self.update()

    def mouseMoveEvent(self, event):
        if (self._layers is not None and self._layers.move(
                self, event.pos(), bool(event.buttons() & Qt.MouseButton.LeftButton))
                or self._annotation_move(event.position())):
            event.accept()
            return

        if self._last_pos is None or not self.series:
            return
        dy = event.pos().y() - self._last_pos.y()
        dx = event.pos().x() - self._last_pos.x()

        # 3px ?댁긽 ?吏곸씠硫??쒕옒洹몃줈 ?먯젙
        if abs(dx) > 3 or abs(dy) > 3:
            self._drag_moved = True

        if event.buttons() & Qt.MouseButton.LeftButton:
            # Shift+醫뚰겢由??쒕옒洹???紐⑤뱺 ?⑤꼸 widget??媛?대뜲/諛붽묑 諛⑺뼢?쇰줈 ?대룞
            # (PPT 罹≪쿂??媛?議곗젅, ?ㅻ쾭???덉슜)
            #  ??1/2 ?띾룄: 留덉슦??2px ??offset 1px
            #  ??axis lock: ?쒕옒洹??몄뀡 ?쒖옉 ??dominant 異뺤쑝濡??좉?????諛⑺뼢留??묐룞
            #  ??諛⑺뼢: 留덉슦?????덉そ?쇰줈 ?뚮㈃ ?⑤꼸???덉そ?쇰줈 紐⑥엫
            if event.modifiers() & Qt.KeyboardModifier.ShiftModifier:
                self._gap_accum_x += dx
                self._gap_accum_y += dy

                # 泥?lock 寃곗젙 (4px ?댁긽 ?꾩쟻??dominant 異?
                if self._gap_locked_ax is None:
                    if (abs(self._gap_accum_x) >= 4
                            and abs(self._gap_accum_x) >= abs(self._gap_accum_y)):
                        self._gap_locked_ax = 'x'
                    elif abs(self._gap_accum_y) >= 4:
                        self._gap_locked_ax = 'y'

                win = self.window()
                # lock??異뺤뿉??2px ?꾩쟻???뚮쭏??1px ?곸슜 (1/2 ?띾룄) ??遺??諛섏쟾
                if self._gap_locked_ax == 'x':
                    step = self._gap_accum_x // 2
                    if step != 0:
                        self._gap_accum_x -= step * 2
                        if hasattr(win, '_adjust_image_offset_delta'):
                            win._adjust_image_offset_delta(-step, 0)
                elif self._gap_locked_ax == 'y':
                    step = self._gap_accum_y // 2
                    if step != 0:
                        self._gap_accum_y -= step * 2
                        if hasattr(win, '_adjust_image_offset_delta'):
                            win._adjust_image_offset_delta(0, -step)

                self._last_pos = event.pos()
                return

            # Panning 紐⑤뱶 (P ?⑥텞???먮뒗 ?대컮濡??쒖꽦) ???곸긽 ?꾩튂 ?대룞
            win = self.window()
            if getattr(win, '_pan_mode', False):
                old_pan_x, old_pan_y = self._pan_offset_x, self._pan_offset_y
                # Where the mouse has dragged it: an edge that has caught it lets go again.
                new_x, new_y = self._pan_wanted or (old_pan_x, old_pan_y)
                new_x, new_y = self._pan_wanted = new_x + dx, new_y + dy

                # ?먯꽍 ?④낵: ?몄젒 ?⑤꼸???대?吏 媛?μ옄由ъ뿉 8px ?대궡濡?媛源뚯썙吏硫??뺥솗??留욎땄
                vg = self.parentWidget()
                if vg is not None and hasattr(vg, '_snap_to_neighbors'):
                    new_x, new_y = vg._snap_to_neighbors(self, new_x, new_y, threshold=3)

                self._pan_offset_x = new_x
                self._pan_offset_y = new_y
                self.update()
                self._last_pos = event.pos()
                if self.sync_manager:
                    adx = self._pan_offset_x - old_pan_x
                    ady = self._pan_offset_y - old_pan_y
                    if adx != 0 or ady != 0:
                        self.sync_manager.broadcast_pan_delta(self, adx, ady)
                return

            # 醫뚰겢由??쒕옒洹??곹븯 ???щ씪?댁뒪 ?대룞 (10px ?꾩쟻留덈떎 1??
            self._drag_accum += dy
            step = int(self._drag_accum / 10)   # 10px = ?щ씪?댁뒪 1??
            if step != 0:
                self._drag_accum -= step * 10
                self._navigate_slice(step)
            self._last_pos = event.pos()

        elif event.buttons() & Qt.MouseButton.RightButton:
            # ?고겢由??쒕옒洹? 醫뚯슦 ??WW, ?곹븯 ??WL
            self.ww  = max(1.0, self.ww + dx * 3)
            self.wl += dy * 2
            self._last_pos = event.pos()
            self._render()
            if self.sync_manager:
                self.sync_manager.broadcast_wl(self, self.wl, self.ww)

        elif event.buttons() & Qt.MouseButton.MiddleButton:
            # 媛?대뜲 ?쒕옒洹? ?곹븯 ???뺣?/異뺤냼 (?꾨줈 = zoom in)
            # 5px ?????④퀎, Ctrl+?좉낵 ?숈씪??1.15 諛곗쑉
            self._drag_accum += dy
            step = int(self._drag_accum / 5)
            if step != 0:
                self._drag_accum -= step * 5
                # ?꾨줈 ?뚮㈃ dy<0 ???뺣?
                factor = (1 / 1.15) ** step
                self.zoom = max(0.05, min(30.0, self.zoom * factor))
                self._make_display()
                if self.sync_manager:
                    self.sync_manager.broadcast_zoom(self, self.zoom)
            self._last_pos = event.pos()

    def wheelEvent(self, event):
        # 媛?以꾩엫/?ㅻ쾭???곹깭?먯꽌 z-order ???⑤꼸??吏꾩쭨 ?ъ슜?먭? 蹂대뒗 寃???洹몄そ?쇰줈 ?꾩엫
        vg = self.parentWidget()
        if vg is not None and hasattr(vg, '_panel_at_global'):
            pos = event.position()
            gx = self.x() + pos.x()
            gy = self.y() + pos.y()
            real = vg._panel_at_global(int(gx), int(gy))
            if real is not None and real is not self:
                # QWheelEvent ?ъ깮?????吏곸젒 泥섎━ ???명솚???덉젙???곗꽑
                real._handle_wheel(event.angleDelta().y(), event.modifiers())
                event.accept()
                return
        self._handle_wheel(event.angleDelta().y(), event.modifiers())
        event.accept()

    def _handle_wheel(self, delta, modifiers):
        """wheelEvent 蹂몄껜 ???ㅻⅨ ?⑤꼸?먯꽌 ?꾩엫 ?몄텧??媛?ν븯?꾨줉 遺꾨━."""
        # Notches turned while the window was busy come as one event.  (The small
        # steps of a touchpad count as a notch each, as they always have.)
        if not delta:
            return                         # sideways
        notches = max(1, round(abs(delta) / 120)) * (1 if delta > 0 else -1)
        if modifiers & Qt.KeyboardModifier.ControlModifier:
            # Ctrl+?ㅽ겕濡????뺣?/異뺤냼
            factor = 1.15 ** notches
            self.zoom = max(0.05, min(30.0, self.zoom * factor))
            self._make_display()
            if self.sync_manager:
                self.sync_manager.broadcast_zoom(self, self.zoom)
        else:
            # ?ㅽ겕濡????щ씪?댁뒪 ?대룞
            if not self.series:
                return
            self._navigate_slice(-notches)

    def keyPressEvent(self, event):
        key = event.key()
        if key in (Qt.Key.Key_Up, Qt.Key.Key_Left):
            self._navigate_slice(-1)
        elif key in (Qt.Key.Key_Down, Qt.Key.Key_Right):
            self._navigate_slice(1)
        elif key in (Qt.Key.Key_PageUp, Qt.Key.Key_PageDown):
            self._navigate_slice(-1 if key == Qt.Key.Key_PageUp else 1, images=True)
        elif key == Qt.Key.Key_T:
            self.window()._toggle_tags()
        elif key == Qt.Key.Key_R:
            self.window()._reset_active()
        elif key == Qt.Key.Key_Space:
            self.window()._toggle_panel_zoom()
        elif key == Qt.Key.Key_X:
            self.window()._toggle_cross_link()
        elif self.is_outlining() and key == Qt.Key.Key_Backspace:
            self.undo_corner()
        elif self.is_outlining() and key == Qt.Key.Key_Escape:
            self.stop_drawing()
        elif self.is_outlining() and key in (Qt.Key.Key_Return, Qt.Key.Key_Enter):
            self.finish_outline()
        elif key in (Qt.Key.Key_Delete, Qt.Key.Key_Backspace):
            if self.delete_last_annotation():
                self.window().statusBar().showMessage(tr('mark_deleted'), 5000)
            else:
                super().keyPressEvent(event)
        elif key == Qt.Key.Key_Escape:
            if hasattr(self.window(), '_set_annotation_tool'):
                self.window()._set_annotation_tool('none')
            else:
                super().keyPressEvent(event)
        else:
            super().keyPressEvent(event)

    def hideEvent(self, event):
        super().hideEvent(event)
        self.player.hold('hidden')      # another tab, the library, a minimised window

    def showEvent(self, event):
        super().showEvent(event)
        self.player.release('hidden')

    # ?? ?쒕옒洹??쒕∼ ??????????????????????????????????????????
    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            _ensure_pool_warm()      # workers start before the drop lands
            event.accept()
        else:
            event.ignore()

    def dropEvent(self, event):
        urls = event.mimeData().urls()
        if urls:
            self.window()._open_dropped([u.toLocalFile() for u in urls])


# ?????????????????????????????????????????????????????????????
#  DWI b-value badge overlay
# ?????????????????????????????????????????????????????????????
class BValueOverlay(QWidget):
    """Semi-transparent pill-badge strip that floats inside a DicomPanel.
    Shows one badge per unique b-value; clicking a badge emits b_value_clicked(int)."""

    b_value_clicked = pyqtSignal(int)

    _BADGE_H  = 22
    _TOGGLE_W = 24
    _MARGIN   = 5
    _SPACING  = 4

    def __init__(self, b_values: list, parent=None):
        super().__init__(parent)
        self._b_values  = sorted(b_values)
        self._active    = self._b_values[0] if self._b_values else None
        self._collapsed = False

        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAutoFillBackground(False)

        lay = QHBoxLayout(self)
        lay.setContentsMargins(self._MARGIN, self._MARGIN,
                               self._MARGIN, self._MARGIN)
        lay.setSpacing(self._SPACING)

        # [b?? toggle button
        self._toggle = QPushButton("b", self)
        self._toggle.setFixedSize(self._TOGGLE_W, self._BADGE_H)
        self._toggle.setCursor(Qt.CursorShape.PointingHandCursor)
        self._toggle.clicked.connect(self._on_toggle)
        lay.addWidget(self._toggle)

        # One badge per b-value
        self._btns: dict[int, QPushButton] = {}
        for bv in self._b_values:
            lbl = "b0" if bv == 0 else f"b{bv}"
            btn = QPushButton(lbl, self)
            btn.setFixedHeight(self._BADGE_H)
            btn.setCursor(Qt.CursorShape.PointingHandCursor)
            btn.clicked.connect(
                lambda checked=False, b=bv: self.b_value_clicked.emit(b)
            )
            self._btns[bv] = btn
            lay.addWidget(btn)

        self._refresh_style()
        self.adjustSize()

    # ?? public API ???????????????????????????????????????????

    def set_active_bval(self, bval):
        if bval == self._active:
            return
        self._active = bval
        self._refresh_style()

    # ?? internals ????????????????????????????????????????????

    def _on_toggle(self):
        self._collapsed = not self._collapsed
        for btn in self._btns.values():
            btn.setVisible(not self._collapsed)
        self._toggle.setText("+" if self._collapsed else "-")
        self.adjustSize()
        p = self.parent()
        if p and hasattr(p, '_update_bvalue_overlay'):
            p._update_bvalue_overlay()

    def _refresh_style(self):
        base = ("border-radius:9px; font-family:Consolas; font-size:12px;"
                " font-weight:bold; padding:0 8px; border:none;")
        for bv, btn in self._btns.items():
            if bv == self._active:
                btn.setStyleSheet(base + " background:rgba(10,132,255,210); color:white;")
            else:
                btn.setStyleSheet(base + " background:rgba(30,30,30,190); color:#bbb;")
        self._toggle.setStyleSheet(
            "QPushButton { border-radius:4px; font-family:Consolas; font-size:10px;"
            " background:rgba(50,50,50,190); color:#999; border:none; padding:0 4px; }"
            "QPushButton:hover { background:rgba(80,80,80,210); }"
        )

    def paintEvent(self, event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)
        p.setPen(Qt.PenStyle.NoPen)
        p.setBrush(QColor(0, 0, 0, 80))
        p.drawRoundedRect(self.rect().adjusted(0, 0, -1, -1), 10, 10)
        p.end()


# ?????????????????????????????????????????????????????????????
#  ?숆린??諛곗? (?? bottom-right of viewport)
# ?????????????????????????????????????????????????????????????
class SyncBadge(QWidget):
    """Circular ∞ badge in the upper left corner of the image, below the text there.
    Clicking toggles global group sync ON/OFF via GroupSyncManager (all panels at once).
    Uses QPainter for text rendering to avoid QPushButton font/encoding issues."""

    clicked = pyqtSignal()
    _SIZE = 30

    def __init__(self, parent=None):
        super().__init__(parent)
        self._active = False
        self.setFixedSize(self._SIZE, self._SIZE)
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        self.setAttribute(Qt.WidgetAttribute.WA_TranslucentBackground, True)
        self.setAutoFillBackground(False)

    def set_active(self, v):
        if v != self._active:
            self._active = v
            self.update()

    def enterEvent(self, event):
        self.setCursor(Qt.CursorShape.PointingHandCursor)
        super().enterEvent(event)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self.clicked.emit()
            event.accept()

    def paintEvent(self, event):
        painter = QPainter(self)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        bg = QColor(10, 132, 255, 210) if self._active else QColor(30, 30, 30, 200)
        painter.setPen(Qt.PenStyle.NoPen)
        painter.setBrush(bg)
        painter.drawEllipse(self.rect().adjusted(1, 1, -1, -1))
        fg = QColor(255, 255, 255) if self._active else QColor(200, 200, 200)
        painter.setPen(fg)
        f = QFont()
        f.setPixelSize(16)
        f.setBold(True)
        painter.setFont(f)
        painter.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter, "∞")
        painter.end()


# ?????????????????????????????????????????????????????????????
#  酉곗뼱 洹몃━??
# ?????????????????????????????????????????????????????????????
class ViewerGrid(QWidget):
    LAYOUTS = {
        '1x1': (1, 1), '1x2': (1, 2), '1x3': (1, 3),
        '2x1': (2, 1), '2x2': (2, 2), '2x3': (2, 3),
        '3x1': (3, 1), '3x2': (3, 2), '3x3': (3, 3),
    }

    def __init__(self, parent=None):
        super().__init__(parent)
        self.panels       = []
        self.active_panel = None
        self._mode        = None
        # Space ?좉?: 吏곸쟾 multi-panel ?곹깭瑜????
        self._saved_multi      = []      # [(series, idx, wl, ww, zoom), ...]
        self._saved_multi_mode = '2x2'   # 吏곸쟾 multi 紐⑤뱶
        self._saved_multi_active = 0     # 吏곸쟾 ?쒖꽦 ?⑤꼸 ?몃뜳??
        self.sync_manager = None         # set by DicomViewer after construction
        self.hiding       = False

        # ?⑤꼸 widget ?먯껜???대룞 offset (PPT 罹≪쿂??媛?議곗젅)
        # ?묒닔 = 媛?대뜲濡쒕???硫?댁쭚 (媛?利앷?)
        # ?뚯닔 = 媛?대뜲濡?紐⑥엫 (?ㅻ쾭???덉슜)
        self._image_offset_x = 0
        self._image_offset_y = 0

        # background 寃????panels??transparent??letterbox ?곸뿭???닿쾶 鍮꾩묠
        self.setStyleSheet("background:#000;")
        self.set_layout('1x1')

    def set_layout(self, mode):
        if mode == self._mode:
            return
        if mode not in self.LAYOUTS:
            return
        rows, cols = self.LAYOUTS[mode]
        n_panels   = rows * cols

        old_series   = [p.series[:] for p in self.panels]
        old_keys     = [p.keys for p in self.panels]
        old_tags     = self.panels[0].show_tags if self.panels else True
        old_ann_vis  = self.panels[0].show_annotations if self.panels else True
        old_covered  = self.panels[0].covered if self.panels else None
        old_crosslnk = self.panels[0].cross_link if self.panels else False
        for p in self.panels:
            if self.sync_manager is not None:
                self.sync_manager.unregister(p)
            p.setParent(None)
            p.deleteLater()
        self.panels = []
        self._mode  = mode

        positions = [(r, c) for r in range(rows) for c in range(cols)]

        # ?⑥씪 ?쒕━利덈쭔 ?덉쓣 ????multi-panel濡?洹좊벑 遺꾨같
        unique = [s for s in old_series if s]
        all_same = len(unique) >= 1 and all(s is unique[0] for s in unique)
        single_series = unique[0] if unique else None

        for i, (r, c) in enumerate(positions):
            p = DicomPanel(panel_id=i, parent=self)
            p.show_tags  = old_tags
            p.show_annotations = old_ann_vis
            p.covered    = old_covered
            p.hiding     = self.hiding
            p.cross_link = old_crosslnk
            p.clicked.connect(self._on_clicked)
            if old_crosslnk:
                p.cross_clicked.connect(self._on_cross_clicked)
            p.setAcceptDrops(True)
            if self.sync_manager is not None:
                p.setup_sync(self.sync_manager)

            if n_panels > 1 and all_same and single_series:
                # 媛숈? ?쒕━利덈? N媛??⑤꼸??洹좊벑 遺꾨같
                p.load_series(single_series, start_idx=self._spread(single_series, i, n_panels),
                              keys=next(filter(None, old_keys), None))
            elif i < len(old_series) and old_series[i]:
                p.load_series(old_series[i], keys=old_keys[i])

            p.show()
            self.panels.append(p)

        self._relayout_panels()
        self._activate(self.panels[0])

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._relayout_panels()

    def _relayout_panels(self):
        """?꾩옱 mode + image_offset???곕씪 panels??setGeometry 吏곸젒 怨꾩궛.
        ?ㅻ쾭???숈옉 2?④퀎:
          Phase A ??癒쇱? widget ?덉뿉???대?吏(_disp_pix) ?꾩튂瑜??덉そ?쇰줈 ??꺼
                    letterbox(寃??媛?μ옄由? ?곸뿭??以꾩엫. ???④퀎?먯꽌??widget ?꾩튂 怨좎젙.
          Phase B ??letterbox媛 ???щ씪吏怨좊룄 ???뚮㈃ widget ?먯껜瑜??대룞 ???ㅼ젣 ?ㅻ쾭??
        諛붽묑履??대룞(offset > 0)? Phase A ?놁씠 怨㏃옣 widget ?대룞 (媛?利앷?).
        """
        if not self._mode or not self.panels:
            return
        rows, cols = self.LAYOUTS[self._mode]
        W, H = self.width(), self.height()
        if W <= 0 or H <= 0:
            return
        cell_w = W // cols
        cell_h = H // rows
        cr = (rows - 1) / 2.0
        cc = (cols - 1) / 2.0
        ox = self._image_offset_x   # ?묒닔=諛붽묑, ?뚯닔=?덉そ
        oy = self._image_offset_y

        for i, p in enumerate(self.panels):
            r = i // cols
            c = i %  cols
            # 媛?대뜲濡쒕???諛⑺뼢 遺??(-1, 0, +1)
            sx = 0 if abs(c - cc) < 1e-6 else (1 if c > cc else -1)
            sy = 0 if abs(r - cr) < 1e-6 else (1 if r > cr else -1)

            # 媛??⑤꼸??letterbox ?쒓퀎 (?대?吏 二쇰? 寃????
            if p._disp_pix is not None:
                lb_x = max(0, (cell_w - p._disp_size.width())  // 2)
                lb_y = max(0, (cell_h - p._disp_size.height()) // 2)
            else:
                lb_x = lb_y = 0

            # X異?
            if sx == 0:
                paint_x = 0; widget_x = 0
            elif ox < 0:
                # ?덉そ ?대룞: letterbox留뚰겮? paint, 珥덇낵遺꾨쭔 widget
                paint_x  = max(ox, -lb_x)         # ?뚯닔, |paint_x| ??lb_x
                widget_x = ox - paint_x            # ?⑥? ?덉そ ?대룞??(??)
            else:
                # 諛붽묑 ?대룞: paint ???곌퀬 widget留?
                paint_x = 0
                widget_x = ox

            # Y異?
            if sy == 0:
                paint_y = 0; widget_y = 0
            elif oy < 0:
                paint_y  = max(oy, -lb_y)
                widget_y = oy - paint_y
            else:
                paint_y = 0
                widget_y = oy

            # ?곸슜
            # paint_offset_for_panel: sx=-1 醫뚯륫 ?⑤꼸?닿퀬 paint_x=-5(?덉そ)硫?
            #   ?대?吏瑜?+5 (?ㅻⅨ履??덉そ) 諛⑺뼢?쇰줈 洹몃┝ ??sx * paint_x = -1 * -5 = +5 ??
            p._paint_offset_x = sx * paint_x
            p._paint_offset_y = sy * paint_y

            # widget ?꾩튂
            x = c * cell_w + sx * widget_x
            y = r * cell_h + sy * widget_y
            p.setGeometry(int(x), int(y), int(cell_w), int(cell_h))
            p._place_overlays()
            p.update()

    # ?? ?대?吏 ?대룞 (PPT 罹≪쿂??媛?議곗젅) ?????????????????????
    def image_offset(self):
        return (self._image_offset_x, self._image_offset_y)

    def set_image_offset(self, ox, oy):
        """?덈?媛??ㅼ젙. 蹂寃쎈맂 (ox, oy) 諛섑솚."""
        self._image_offset_x = int(ox)
        self._image_offset_y = int(oy)
        self._relayout_panels()
        return (self._image_offset_x, self._image_offset_y)

    def adjust_image_offset_by(self, dx, dy):
        self._image_offset_x += int(dx)
        self._image_offset_y += int(dy)
        self._relayout_panels()
        return (self._image_offset_x, self._image_offset_y)

    def reset_image_offset(self):
        self._image_offset_x = 0
        self._image_offset_y = 0
        self._relayout_panels()
        return (0, 0)

    def _panel_letterbox_global_rect(self, panel):
        """?⑤꼸??letterbox(?대?吏媛 ?ㅼ젣 蹂댁씠???곸뿭) 湲濡쒕쾶 醫뚰몴.
        zoom怨?臾닿? ???ъ슜?먭? ?붾㈃?먯꽌 ?대?吏 ?곸뿭?쇰줈 ?몄떇?섎뒗 ?ш컖??
        hit-test (?대뼡 ?⑤꼸???대┃?덈뒗媛) ??"""
        if not panel._disp_pix:
            return None
        zoom = max(0.001, float(panel.zoom))
        base_w = int(round(panel._disp_size.width()  / zoom))
        base_h = int(round(panel._disp_size.height() / zoom))
        # paintEvent? ?숈씪??letterbox 醫뚯긽????(pan_offset? 誘몄쟻??
        local_x = (panel.width()  - base_w) // 2 + panel._paint_offset_x
        local_y = (panel.height() - base_h) // 2 + panel._paint_offset_y
        return (panel.x() + local_x, panel.y() + local_y, base_w, base_h)

    def _panel_at_global(self, gx, gy):
        """ViewerGrid 醫뚰몴 (gx, gy)?먯꽌 ?대┃/留덉슦???꾩튂???대떦?섎뒗 ?⑤꼸 諛섑솚.

        Qt???ㅼ젣 widget z-order(self.children() 留덉?留?= 留???瑜?湲곗??쇰줈
        letterbox hit-test瑜??섑뻾?쒕떎.  panels 由ъ뒪???쒖꽌 ???children() ?쒖꽌瑜?
        ?ъ슜?섎?濡? _relayout_panels?먯꽌 raise_()濡?蹂댁젙??z-order媛 洹몃?濡?諛섏쁺?쒕떎.
        """
        panel_set = set(self.panels)
        for child in reversed(self.children()):
            if child not in panel_set:
                continue
            r = self._panel_letterbox_global_rect(child)
            if r is None:
                continue
            x, y, w, h = r
            if x <= gx < x + w and y <= gy < y + h:
                return child
        return None

    def _panel_image_global_rect(self, panel, pan_x=None, pan_y=None):
        """?⑤꼸??_disp_pix媛 李⑥??섎뒗 湲濡쒕쾶(ViewerGrid) 醫뚰몴 ?ш컖??
        pan_x, pan_y媛 二쇱뼱吏硫?洹?媛믪쑝濡? ?꾨땲硫?panel._pan_offset_*濡?"""
        if not panel._disp_pix:
            return None
        if pan_x is None:
            pan_x = panel._pan_offset_x
        if pan_y is None:
            pan_y = panel._pan_offset_y
        # ?⑤꼸 widget ?덉뿉??_disp_pix 洹몃젮吏??醫뚯긽??(paint_offset + pan_offset)
        local_x = ((panel.width()  - panel._disp_size.width())  // 2
                   + panel._paint_offset_x + pan_x)
        local_y = ((panel.height() - panel._disp_size.height()) // 2
                   + panel._paint_offset_y + pan_y)
        # 湲濡쒕쾶 醫뚰몴 = ?⑤꼸 widget???꾩튂 + 濡쒖뺄
        gx = panel.x() + local_x
        gy = panel.y() + local_y
        return (gx, gy, panel._disp_size.width(), panel._disp_size.height())

    def _snap_to_neighbors(self, active_panel, new_pan_x, new_pan_y, threshold=8):
        """active_panel??(new_pan_x, new_pan_y)濡?panning????
        ?몄젒 ?⑤꼸 ?대?吏??4媛?媛?μ옄由?L/R/T/B)??threshold ?대궡濡?媛源뚯썙吏硫??뺥솗???쇱튂?쒗궡.
        諛섑솚: 蹂댁젙??(pan_x, pan_y)."""
        rect_a = self._panel_image_global_rect(active_panel, new_pan_x, new_pan_y)
        if rect_a is None:
            return (new_pan_x, new_pan_y)
        ax, ay, aw, ah = rect_a
        a_left, a_right  = ax,         ax + aw
        a_top,  a_bot    = ay,         ay + ah

        # ?꾨낫 媛?μ옄由?紐⑥쓬
        best_dx = None; best_x_dist = threshold + 1
        best_dy = None; best_y_dist = threshold + 1

        for p in self.panels:
            if p is active_panel:
                continue
            r = self._panel_image_global_rect(p)
            if r is None:
                continue
            bx, by, bw, bh = r
            b_left, b_right = bx, bx + bw
            b_top,  b_bot   = by, by + bh

            # X 媛?μ옄由?留ㅼ묶: active 醫뚢넄?댁썐 醫? 醫뚢넄?? ?겸넄醫? ?겸넄??
            for ae, be in ((a_left, b_left), (a_left, b_right),
                           (a_right, b_left), (a_right, b_right)):
                d = be - ae   # ?댁썐 媛?μ옄由ъ뿉 留욎텛?ㅻ㈃ active瑜?d留뚰겮 ?대룞
                if abs(d) <= threshold and abs(d) < best_x_dist:
                    best_x_dist = abs(d)
                    best_dx = d

            # Y 媛?μ옄由?留ㅼ묶
            for ae, be in ((a_top, b_top), (a_top, b_bot),
                           (a_bot, b_top), (a_bot, b_bot)):
                d = be - ae
                if abs(d) <= threshold and abs(d) < best_y_dist:
                    best_y_dist = abs(d)
                    best_dy = d

        snapped_x = new_pan_x + (best_dx if best_dx is not None else 0)
        snapped_y = new_pan_y + (best_dy if best_dy is not None else 0)
        return (snapped_x, snapped_y)

    def _activate(self, panel):
        if self.active_panel and self.active_panel is not panel:
            self.active_panel.set_active(False)
        self.active_panel = panel
        panel.set_active(True)
        panel.setFocus()

    def _on_clicked(self, panel):
        self._activate(panel)

    def load_to_active(self, datasets):
        if self.active_panel:
            self.active_panel.load_series(datasets)

    @staticmethod
    def _spread(series, i, n):
        """Where panel i of n starts when they share one series: evenly over its
        images, or over the frames if it is a single clip."""
        starts = image_starts(series)
        at = starts if len(starts) > 1 else range(len(series))
        return at[int(len(at) * (i + 1) / (n + 1))] if at else 0

    def load_multi_series(self, series_list):
        """
        series_list: [(label, datasets), ...]
        ?꾩옱 layout??洹몃?濡??좎??섎㈃??N媛??⑤꼸??梨꾩썙 ?ｌ쓬.
        - 1媛??쒕━利?+ multi-panel ??紐⑤뱺 ?⑤꼸??洹좊벑 遺꾨같
        - ?щ윭 ?쒕━利???媛??⑤꼸???ㅻⅨ ?쒕━利? 遺議깊븳 ?⑤꼸? 鍮꾩?
        """
        n_panels = len(self.panels)
        n = min(len(series_list), n_panels)
        if n == 0:
            return

        if len(series_list) == 1 and n_panels > 1:
            # ?⑥씪 ?쒕━利덈? 紐⑤뱺 ?⑤꼸??洹좊벑 遺꾨같
            dss   = series_list[0][1]
            for i, p in enumerate(self.panels):
                p.load_series(dss, start_idx=self._spread(dss, i, n_panels))
        else:
            for i in range(n):
                self.panels[i].load_series(series_list[i][1])
            # ???섏씠吏媛 ?⑤꼸蹂대떎 ?곸쑝硫??붿뿬 ?⑤꼸 鍮꾩? (?댁쟾 ?섏씠吏 ?붿옱 ?쒓굅)
            for i in range(n, n_panels):
                self.panels[i].clear()

        # ?섏씠吏 ?꾪솚 ??泥??⑤꼸???쒖꽦?쇰줈
        if self.panels:
            self._activate(self.panels[0])

        self._activate(self.panels[0])

    def save_multi_state(self):
        """?꾩옱 multi-panel ?곹깭(layout + ?⑤꼸蹂?series, idx, wl, ww, zoom + active) ???"""
        self._saved_multi = [
            (p.series[:], p.idx, p.wl, p.ww, p.zoom, p.initial_wl, p.initial_ww,
             p.keys, p.show_tags, p.show_annotations, p.player.on)
            for p in self.panels
        ]
        self._saved_multi_mode = self._mode
        self._saved_multi_active = next(
            (i for i, p in enumerate(self.panels) if p is self.active_panel), 0
        )

    def restore_multi_state(self):
        """??λ맂 multi-panel ?곹깭 蹂듭썝. ?놁쑝硫?False 諛섑솚."""
        if not self._saved_multi:
            return False
        target_mode = getattr(self, '_saved_multi_mode', '2x2')
        if target_mode == self._mode:
            # 媛숈? 紐⑤뱶硫?set_layout ?몄텧??no-op?대?濡?媛뺤젣濡??⑤꼸 ?ъ깮?깊븯吏 ?딄퀬 ?곗씠?곕쭔 蹂듭썝
            pass
        else:
            self.set_layout(target_mode)
        for i, saved in enumerate(self._saved_multi):
            if i >= len(self.panels):
                break
            p = self.panels[i]
            (series, idx, wl, ww, zoom, initial_wl, initial_ww,
             keys, show_tags, show_annotations, playing) = saved
            if series:
                p.show_tags, p.show_annotations = show_tags, show_annotations
                p.adopt(series, idx, wl, ww, zoom, initial_wl, initial_ww, keys, playing)
        active_i = getattr(self, '_saved_multi_active', 0)
        active_i = min(max(active_i, 0), len(self.panels) - 1)
        self._activate(self.panels[active_i])
        return True

    # ?섏쐞 ?명솚 alias
    def save_2x2_state(self):     return self.save_multi_state()
    def restore_2x2_state(self):  return self.restore_multi_state()

    def toggle_tags_all(self):
        if not self.panels:
            return
        show_tags, show_annotations = self.overlay_state()
        if show_tags and show_annotations:
            new_state = (False, True)
        elif not show_tags and show_annotations:
            new_state = (False, False)
        else:
            new_state = (True, True)
        for p in self.panels:
            if new_state[1]:
                p.covered = None                 # somebody asks for it
            p.set_overlay_visibility(*new_state)

    def hide_diagnosis(self, on):
        """A teaching case whose diagnosis is hidden in the library: do not show
        what the examination was called either, nor what was drawn on the images
        until somebody asks for it (T).  Drawing on them does not ask for it: until
        then only what was drawn since is shown."""
        if on != self.hiding:
            self.hiding, covered = on, set() if on else None
            for p in self.panels:
                p.hiding, p.covered = on, covered
                p.show_annotations = not on
                p._refresh_overlay_visibility()
            # Those that Space brings back, too.
            self._saved_multi = [(*saved[:9], not on, *saved[10:]) for saved in self._saved_multi]

    def tag_state(self):
        return self.panels[0].show_tags if self.panels else True

    def overlay_state(self):
        if not self.panels:
            return True, True
        return self.panels[0].show_tags, self.panels[0]._shows_all()

    # ?? Cross-reference ??????????????????????????????????????
    def set_cross_link(self, active):
        """紐⑤뱺 ?⑤꼸??cross_link 紐⑤뱶 ?ㅼ젙 諛??쒓렇???곌껐/?댁젣."""
        for p in self.panels:
            p.cross_link = active
            try:
                p.cross_clicked.disconnect()
            except Exception:
                pass
            if active:
                p.cross_clicked.connect(self._on_cross_clicked)
        if not active:
            for p in self.panels:
                p.clear_crosshair()
        else:
            # X ?꾨Ⅸ 利됱떆 ?쒖꽦 ?⑤꼸 以묒븰??湲곗??쇰줈 cross-line ?쒖떆
            self._init_cross_from_active()

    def _init_cross_from_active(self):
        """X ?꾨Ⅸ 利됱떆 cross-line ?쒖떆.
        ?곗꽑?쒖쐞:
          1) 留덉슦??而ㅼ꽌媛 ?대뒓 ?대?吏 ?꾩뿉 ?덉쑝硫????대떦 ?⑤꼸/?쎌?
          2) ?꾨땲硫????쒖꽦 ?⑤꼸 ?대?吏 以묒븰
        """
        src         = None
        cross_pixel = None    # (row_f, col_f)

        # ?? 1) 而ㅼ꽌 ?꾨옒 ?대?吏 李얘린 ?????????????????????????
        global_pos = QCursor.pos()
        for p in self.panels:
            if not p.series:
                continue
            local = p.mapFromGlobal(global_pos)
            if not p.rect().contains(local):
                continue
            row_f, col_f = p._screen_to_image(local.x(), local.y())
            if row_f is None:
                continue                       # ?⑤꼸 ?덉씠吏留??대?吏 ?쎌? 諛?
            src         = p
            cross_pixel = (row_f, col_f)
            break

        # ?? 2) ?대갚: ?쒖꽦 ?⑤꼸 以묒븰 ???????????????????????????
        if src is None:
            src = self.active_panel
            if src is None or not src.series:
                src = next((p for p in self.panels if p.series), None)
                if src is None:
                    return
            ds_chk = src._get_ds()
            if ds_chk is None:
                return
            try:
                rows = int(ds_chk.Rows); cols = int(ds_chk.Columns)
            except Exception:
                return
            cross_pixel = (rows / 2.0, cols / 2.0)

        # ?? 怨듯넻: world 蹂??+ ?ㅻⅨ ?⑤꼸 ?숆린????????????????
        ds = src._get_ds()
        if ds is None or not _has_position_tags(ds):
            return
        row_f, col_f = cross_pixel
        world = _pixel_to_world(ds, row_f, col_f)
        if world is None:
            return
        src._crosshair = (row_f, col_f)
        src._make_display()
        for p in self.panels:
            if p is src:
                continue
            p.set_crosshair_from_world(world)

    def _on_cross_clicked(self, src_panel, world):
        """src_panel?먯꽌 ?대┃ ???섎㉧吏 ?⑤꼸??援먯감???щ씪?댁뒪 ?낅뜲?댄듃."""
        for p in self.panels:
            if p is src_panel:
                continue
            p.set_crosshair_from_world(world)

    def cross_link_state(self):
        return self.panels[0].cross_link if self.panels else False

    def grab_active(self):
        if not self.active_panel:
            return None
        ap = self.active_panel
        # 罹≪쿂 ???뚮? ?뚮몢由?+ cross-hair ?쒓굅
        ap._active = False
        ap._clip_bar.capture(True)
        ch_backup = ap._crosshair
        if ch_backup is not None:
            ap._crosshair = None
            if ap._raw_pix:
                ap._make_display()
        ap.repaint()
        QApplication.processEvents()
        try:
            pix = ap.grab()
            box = ap.worth_copying(pix.devicePixelRatio())
            if box is not None:             # without the empty margins of the panel
                pix = pix.copy(box.intersected(pix.rect()))
            seen, pix = pix, QPixmap(pix.size())
            pix.setDevicePixelRatio(seen.devicePixelRatio())
            pix.fill(Qt.GlobalColor.black)  # as behind the panels, which let it through
            painter = QPainter(pix)
            painter.drawPixmap(0, 0, seen)
            painter.end()
        finally:
            # 蹂듭썝
            ap._active = True
            ap._clip_bar.capture(False)
            if ch_backup is not None:
                ap._crosshair = ch_backup
                if ap._raw_pix:
                    ap._make_display()
            ap.update()
        return pix

    def grab_all(self):
        # ?꾩껜 罹≪쿂???쒖꽦 ?뚮몢由?+ 紐⑤뱺 cross-hair ?놁씠
        ap = self.active_panel
        was_active = False
        if ap and ap._active:
            was_active = True
            ap._active = False
            ap.update()

        # 紐⑤뱺 ?⑤꼸??crosshair ?좎떆 ?꾧린 + 諛깆뾽
        ch_backup = []
        for p in self.panels:
            p._clip_bar.capture(True)
            ch_backup.append((p, p._crosshair))
            if p._crosshair is not None:
                p._crosshair = None
                if p._raw_pix:
                    p._make_display()
        # 媛뺤젣 利됱떆 paint 泥섎━
        for p in self.panels:
            p.repaint()
        QApplication.processEvents()

        try:
            pix = self.grab()
        finally:
            if was_active and ap:
                ap._active = True
                ap.update()
            for p, ch in ch_backup:
                p._clip_bar.capture(False)
                if ch is not None:
                    p._crosshair = ch
                    if p._raw_pix:
                        p._make_display()
        return pix


# ?????????????????????????????????????????????????????????????
#  Copy Area ?곸뿭 ?좏깮 ?ㅻ쾭?덉씠
# ?????????????????????????????????????????????????????????????
class _AreaSelector(QWidget):
    """viewer_grid ?꾩뿉 ?꾩썙???ъ슜?먭? 醫뚰겢由??쒕옒洹몃줈 吏곸궗媛곹삎 ?곸뿭???좏깮.
    ?꾨즺/痍⑥냼 ??callback(rect) ?몄텧. rect??viewer_grid 醫뚰몴怨꾩쓽 QRect ?먮뒗 None(痍⑥냼)."""
    def __init__(self, target, callback):
        super().__init__(target)
        self.target   = target
        self.callback = callback
        self._start   = None
        self._cur     = None
        self._done    = False
        self.setGeometry(0, 0, target.width(), target.height())
        self.setMouseTracking(True)
        self.setCursor(Qt.CursorShape.CrossCursor)
        self.setFocusPolicy(Qt.FocusPolicy.StrongFocus)
        self._cancel = QTimer(self, singleShot=True, interval=0)
        self._cancel.timeout.connect(lambda: self._finish(cancel=True))
        target.installEventFilter(self)

    def eventFilter(self, obj, event):
        # On another monitor, say: this would cover a part of the panels, for good.
        if obj is self.target and event.type() in (QEvent.Type.Resize, _RATIO_CHANGE):
            self._cancel.start()
        return False

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self._finish(cancel=True)

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            self._start = event.pos()
            self._cur   = event.pos()
            self.update()

    def mouseMoveEvent(self, event):
        if self._start is not None:
            self._cur = event.pos()
            self.update()

    def mouseReleaseEvent(self, event):
        if event.button() != Qt.MouseButton.LeftButton:
            return
        if self._start is None:
            return
        self._cur = event.pos()
        self._finish(cancel=False)

    def _finish(self, cancel):
        # 肄쒕갚 ?꾩뿉 selector瑜?癒쇱? ?④? ??callback ?덉뿉??grab???몄텧?섎㈃
        # selector overlay媛 寃곌낵???ы븿?섏뼱 ?대몢???ш컖???멸낸?좎씠 罹≪쿂?섎뒗 嫄?諛⑹?
        if self._done:
            return
        self._done = True
        self.target.removeEventFilter(self)
        self.hide()
        QApplication.processEvents()
        if cancel or self._start is None or self._cur is None:
            self.callback(None)
        else:
            x1, y1 = self._start.x(), self._start.y()
            x2, y2 = self._cur.x(),   self._cur.y()
            rect = QRect(min(x1, x2), min(y1, y2),
                         abs(x2 - x1), abs(y2 - y1))
            self.callback(rect)
        self.deleteLater()

    def in_picture(self, rect):
        """-> QRect of this part of the target in a picture of all of it, in its pixels"""
        size = self.target.size()
        whole = (QSizeF(size) * self.target.devicePixelRatioF()).toSize()          # as grab() makes it
        kx, ky = whole.width() / max(1, size.width()), whole.height() / max(1, size.height())
        return QRect(round(rect.x() * kx), round(rect.y() * ky), round(rect.width() * kx), round(rect.height() * ky))

    def paintEvent(self, event):
        p = QPainter(self)
        # ?붾㈃ ?꾩껜 ?대몢???ㅻ쾭?덉씠 (?좏깮 ?곸뿭 ?쒖쇅)
        if self._start is not None and self._cur is not None:
            x1, y1 = self._start.x(), self._start.y()
            x2, y2 = self._cur.x(),   self._cur.y()
            sel = QRect(min(x1, x2), min(y1, y2),
                        abs(x2 - x1), abs(y2 - y1))
            # 4 ?곸뿭 ?대몼寃?
            dark = QColor(0, 0, 0, 128)
            p.fillRect(0, 0, self.width(), sel.top(), dark)            # ??
            p.fillRect(0, sel.bottom() + 1,
                       self.width(), self.height() - sel.bottom() - 1, dark)  # ?꾨옒
            p.fillRect(0, sel.top(),
                       sel.left(), sel.height() + 1, dark)             # 醫?
            p.fillRect(sel.right() + 1, sel.top(),
                       self.width() - sel.right() - 1, sel.height() + 1, dark)  # ??
            # ?좏깮 ?ш컖???멸낸??
            pen = QPen(QColor(0, 200, 255), 2)
            p.setPen(pen)
            p.drawRect(sel)
            # ?곗긽?⑥뿉 ?ш린 ?쒖떆
            size  = self.in_picture(sel).size()
            label = f"{size.width()} x {size.height()}"
            p.setFont(QFont("Consolas", 11))
            p.fillRect(sel.left(), sel.top() - 22,
                       len(label) * 9 + 12, 20, QColor(0, 0, 0, 200))
            p.setPen(QColor(0, 200, 255))
            p.drawText(sel.left() + 6, sel.top() - 7, label)
        else:
            # ?쒖옉 ?? ?꾩껜 ?댁쭩 ?대몼寃?+ ?덈궡 硫붿떆吏
            p.fillRect(self.rect(), QColor(0, 0, 0, 60))
            p.setPen(QColor(0, 200, 255))
            p.setFont(QFont("Arial", 14, QFont.Weight.Bold))
            p.drawText(self.rect(), Qt.AlignmentFlag.AlignCenter,
                       tr('area_select_hint'))


# ?????????????????????????????????????????????????????????????
#  ?덉씠?꾩썐 洹몃━???쇱빱 (PowerPoint ?ㅽ???
# ?????????????????????????????????????????????????????????????
class _LayoutPicker(QWidget):
    """Popup 3횞3 grid picker ??hover to preview, click to apply layout."""
    layout_selected = pyqtSignal(str)   # e.g. "2x3"

    CELL = 30   # px per cell
    GAP  = 5    # gap between cells
    PAD  = 12   # outer padding
    N    = 3    # grid dimension (3횞3 max)

    def __init__(self, parent=None):
        super().__init__(parent, Qt.WindowType.Popup | Qt.WindowType.FramelessWindowHint)
        self.setMouseTracking(True)
        self._hc = 0   # highlighted cols (1-based, 0 = none)
        self._hr = 0   # highlighted rows
        inner = self.N * self.CELL + (self.N - 1) * self.GAP
        self.setFixedSize(inner + self.PAD * 2,
                          inner + self.PAD * 2 + 24)  # 24 = label row

    # ?? geometry helpers ????????????????????????????????????????
    def _cell_rect(self, c, r):
        x = self.PAD + c * (self.CELL + self.GAP)
        y = self.PAD + r * (self.CELL + self.GAP)
        return QRect(x, y, self.CELL, self.CELL)

    def _hit(self, pos):
        """Return (col, row) 1-based under pos; (0,0) if outside grid."""
        x, y = pos.x(), pos.y()
        stride = self.CELL + self.GAP
        cx = (x - self.PAD) // stride
        ry = (y - self.PAD) // stride
        if cx < 0 or ry < 0 or cx >= self.N or ry >= self.N:
            return 0, 0
        # Reject if cursor landed in the gap, not the cell itself
        if (x - self.PAD) - cx * stride >= self.CELL:
            return 0, 0
        if (y - self.PAD) - ry * stride >= self.CELL:
            return 0, 0
        return int(cx) + 1, int(ry) + 1

    # ?? paint ???????????????????????????????????????????????????
    def paintEvent(self, _event):
        p = QPainter(self)
        p.setRenderHint(QPainter.RenderHint.Antialiasing)

        # background + rounded border
        p.fillRect(self.rect(), QColor(36, 36, 36))
        p.setPen(QPen(QColor(88, 88, 88), 1))
        p.drawRoundedRect(0, 0, self.width() - 1, self.height() - 1, 6, 6)

        hc, hr = self._hc, self._hr
        for r in range(self.N):
            for c in range(self.N):
                rect = self._cell_rect(c, r)
                lit = (c < hc and r < hr)
                fill   = QColor(0, 100, 200)   if lit else QColor(62, 62, 62)
                border = QColor(0, 160, 255)   if lit else QColor(105, 105, 105)
                p.fillRect(rect, fill)
                p.setPen(QPen(border, 1))
                p.drawRect(rect)

        # dimension label
        if hc > 0 and hr > 0:
            label = f"{hr} x {hc}"
            p.setPen(QColor(220, 220, 220))
        else:
            label = "Layout"
            p.setPen(QColor(140, 140, 140))
        label_y = self.PAD + self.N * (self.CELL + self.GAP) - self.GAP + 5
        p.setFont(QFont("Consolas", 10))
        p.drawText(QRect(0, label_y, self.width(), 20),
                   Qt.AlignmentFlag.AlignCenter, label)

    # ?? interaction ?????????????????????????????????????????????
    def mouseMoveEvent(self, event):
        c, r = self._hit(event.pos())
        if (c, r) != (self._hc, self._hr):
            self._hc, self._hr = c, r
            self.update()

    def mousePressEvent(self, event):
        if event.button() == Qt.MouseButton.LeftButton:
            c, r = self._hit(event.pos())
            if c > 0 and r > 0:
                self.layout_selected.emit(f"{r}x{c}")
        self.close()

    def keyPressEvent(self, event):
        if event.key() == Qt.Key.Key_Escape:
            self.close()
        else:
            super().keyPressEvent(event)

    def leaveEvent(self, _event):
        self._hc = self._hr = 0
        self.update()


# ?????????????????????????????????????????????????????????????
#  ?쒕━利??ъ씠?쒕컮
# ?????????????????????????????????????????????????????????????
class SeriesSidebar(QWidget):
    series_double_clicked = pyqtSignal(int)

    def __init__(self, parent=None):
        super().__init__(parent)
        self.setFixedWidth(336)

        layout = QVBoxLayout(self)
        layout.setContentsMargins(0, 0, 0, 0)
        layout.setSpacing(0)

        hdr = QLabel("  SERIES")
        hdr.setStyleSheet(
            "background:#222;color:#aaa;font:bold 16px Consolas;"
            "padding:8px;border-bottom:1px solid #444;"
        )
        layout.addWidget(hdr)

        self.study_info = AutoSizeLabel(
            "",
            font_family="Consolas",
            min_px=10, max_px=16,
            h_pad=18,
            base_style="background:#161616;color:#999;"
                       "padding:8px;border-bottom:1px solid #2a2a2a;"
        )
        layout.addWidget(self.study_info)

        self._tip_label = AutoSizeLabel(
            tr('sidebar_tip'),
            font_family="Consolas",
            min_px=9, max_px=14,
            h_pad=14,
            base_style="background:#111;color:#666;"
                       "padding:5px 6px;border-bottom:1px solid #222;"
        )
        layout.addWidget(self._tip_label)

        # ???꾨줈 ?ㅽ겕濡?踰꾪듉 (紐⑸줉 ?꾩そ)
        self.key_btn = QPushButton()
        self.key_btn.setFocusPolicy(Qt.FocusPolicy.NoFocus)
        self.key_btn.setStyleSheet("""
            QPushButton {
                background:#1a1a1a; color:#ffcd3c; border:none;
                border-bottom:1px solid #2a2a2a; padding:7px;
                font-size:15px;
            }
            QPushButton:hover   { background:#2a2a2a; }
            QPushButton:pressed { background:#004a8f; }
        """)
        self.key_btn.hide()
        layout.addWidget(self.key_btn)
        self._n_keys = 0

        self.up_btn = QPushButton("^")
        self.up_btn.setStyleSheet("""
            QPushButton {
                background:#1a1a1a; color:#ccc; border:none;
                border-bottom:1px solid #2a2a2a; padding:6px;
                font-size:18px;
            }
            QPushButton:hover   { background:#2a2a2a; color:#fff; }
            QPushButton:pressed { background:#004a8f; }
        """)
        self.up_btn.clicked.connect(lambda: self._scroll_by(-1))
        self.up_btn.setAutoRepeat(True)
        self.up_btn.setAutoRepeatDelay(300)
        self.up_btn.setAutoRepeatInterval(80)
        layout.addWidget(self.up_btn)

        self.lw = QListWidget()
        self.lw.setStyleSheet("""
            QListWidget {
                background:#111;color:#ccc;
                border:none;font-size:18px;font-family:Consolas;
            }
            QListWidget::item {
                padding:8px 6px;border-bottom:1px solid #1c1c1c;
            }
            QListWidget::item:selected { background:#004a8f;color:white; }
            QListWidget::item:hover    { background:#1e3a5f; }
        """)
        self.lw.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self.lw.setIconSize(QSize(144, 144))   # ?몃꽕???쒖떆 ?ш린 (2諛?
        self.lw.itemDoubleClicked.connect(
            lambda item: self.series_double_clicked.emit(self.lw.row(item))
        )
        layout.addWidget(self.lw, 1)

        # ???꾨옒濡??ㅽ겕濡?踰꾪듉 (紐⑸줉 ?꾨옒)
        self.down_btn = QPushButton("v")
        self.down_btn.setStyleSheet("""
            QPushButton {
                background:#1a1a1a; color:#ccc; border:none;
                border-top:1px solid #2a2a2a; padding:6px;
                font-size:18px;
            }
            QPushButton:hover   { background:#2a2a2a; color:#fff; }
            QPushButton:pressed { background:#004a8f; }
        """)
        self.down_btn.clicked.connect(lambda: self._scroll_by(1))
        self.down_btn.setAutoRepeat(True)
        self.down_btn.setAutoRepeatDelay(300)
        self.down_btn.setAutoRepeatInterval(80)
        layout.addWidget(self.down_btn)

    def _scroll_by(self, lines):
        """紐⑸줉??lines以꾨쭔???ㅽ겕濡?(????踰꾪듉)."""
        sb = self.lw.verticalScrollBar()
        sb.setValue(sb.value() + lines * sb.singleStep())

    def set_study(self, ds):
        patient  = _tag(ds, 'PatientName', 'Anonymous')
        pat_id   = _tag(ds, 'PatientID',  '')
        sex      = _tag(ds, 'PatientSex', '')
        age      = _tag(ds, 'PatientAge', '')
        date     = _fmt_date(_tag(ds, 'StudyDate', ''))
        modality = _tag(ds, 'Modality',   '')
        self.study_info.setText(
            f"{patient}\n"
            f"   {pat_id}  {sex}  {age}\n"
            f"{date}  [{modality}]"
        )

    def populate(self, series_list, thumbnails=None):
        """series_list: [(label, pairs), ...]
        thumbnails: [QPixmap or None, ...]  ??媛숈? 湲몄씠"""
        self.lw.clear()

        # ?? ?꾩씠肄?144px) + 醫뚯슦 ?щ갚???쒖쇅???띿뒪??媛??????
        # What is left for the text beside the picture, also with a scroll bar: Qt has a margin
        # on both sides of either, and the items have a padding of 6.
        self.lw.ensurePolished()
        margins = 4 * (self.lw.style().pixelMetric(QStyle.PixelMetric.PM_FocusFrameHMargin, None, self.lw) + 1) + 12
        avail_w = max(50, self.width() - 2 * self.lw.frameWidth() - self.lw.verticalScrollBar().sizeHint().width()
                      - 144 - margins - 2)

        # 1?④퀎: 紐⑤뱺 ??ぉ ?곗씠???섏쭛 + 泥?以??ㅻ챸) 紐⑸줉 ?앹꽦
        items_data   = []
        first_lines  = []
        for label, pairs in series_list:
            ds0  = pairs[0][1]
            num  = _tag(ds0, 'SeriesNumber',      '?')
            desc = _tag(ds0, 'SeriesDescription', f'Series {num}')
            mod  = _tag(ds0, 'Modality',           '')
            first_lines.append(f"[{num}] {desc}")
            starts = image_starts(pairs)
            clips  = sum(1 for i in starts if is_clip(pairs[i][1]))
            count = len(starts)
            more  = f"   {count} image{'s' * (count != 1)}  {mod}" + (f"\n   {clips} clip{'s' * (clips > 1)}" if clips else '')
            items_data.append((label, f"[{num}] {desc}\n{more}"))
            first_lines += more.split('\n')

        # 2?④퀎: 紐⑤뱺 泥?以꾩씠 ??以꾩뿉 ?ㅼ뼱?ㅻ뒗 理쒕? ?고듃 ?ш린 怨꾩궛
        font_px = _fit_font_px(first_lines, avail_w, "Consolas", min_px=11, max_px=18)

        # 3?④퀎: 理쒖냼 ?ш린?먯꽌???섏튂????ぉ???덉쑝硫?word-wrap ?쒖꽦??
        chk_f  = QFont("Consolas")
        chk_f.setPixelSize(font_px)
        chk_fm = QFontMetrics(chk_f)
        needs_wrap = any(chk_fm.horizontalAdvance(ln) > avail_w
                         for ln in first_lines if ln.strip())
        self.lw.setWordWrap(needs_wrap)

        # 4?④퀎: 怨꾩궛???ш린濡?stylesheet ?낅뜲?댄듃
        self.lw.setStyleSheet(f"""
            QListWidget {{
                background:#111;color:#ccc;
                border:none;font-size:{font_px}px;font-family:Consolas;
            }}
            QListWidget::item {{ padding:8px 6px;border-bottom:1px solid #1c1c1c; }}
            QListWidget::item:selected {{ background:#004a8f;color:white; }}
            QListWidget::item:hover    {{ background:#1e3a5f; }}
        """)

        # 5?④퀎: ??ぉ 異붽?
        for i, (label, text) in enumerate(items_data):
            item = QListWidgetItem(text)
            item.setToolTip(label)
            if thumbnails and i < len(thumbnails) and thumbnails[i] is not None:
                item.setIcon(QIcon(thumbnails[i]))
            self.lw.addItem(item)

    def clear_all(self):
        self.lw.clear()
        self.study_info.setText("")
        self.set_key_images(0)

    def set_key_images(self, n):
        self._n_keys = n
        self.key_btn.setText(tr('key_button').format(n=n))
        self.key_btn.setToolTip(tr('key_button_tip'))
        self.key_btn.setVisible(n > 0)

    def retranslate(self):
        self._tip_label.setText(tr('sidebar_tip'))
        self.set_key_images(self._n_keys)


class LoadingWindow(QWidget):
    """Small startup/load indicator for the single-file EXE path."""

    def __init__(self):
        super().__init__(
            None,
            Qt.WindowType.SplashScreen | Qt.WindowType.FramelessWindowHint
        )
        self.viewer = None          # the main window, when there is one
        self.setObjectName("loadingWindow")
        self.setFixedSize(420, 230)

        root = QVBoxLayout(self)
        root.setContentsMargins(28, 24, 28, 22)
        root.setSpacing(10)

        title = QLabel(f"HwangViewer {APP_VERSION}")
        title.setObjectName("loadingTitle")
        title.setAlignment(Qt.AlignmentFlag.AlignCenter)
        root.addWidget(title)

        subtitle = QLabel("Radiologic Presentation DICOM Viewer")
        subtitle.setObjectName("loadingSubtitle")
        subtitle.setAlignment(Qt.AlignmentFlag.AlignCenter)
        root.addWidget(subtitle)

        self.message = QLabel("Starting...")
        self.message.setObjectName("loadingMessage")
        self.message.setAlignment(Qt.AlignmentFlag.AlignCenter)
        root.addWidget(self.message)

        self.progress = QProgressBar()
        self.progress.setRange(0, 100)
        self.progress.setValue(0)
        self.progress.setTextVisible(True)
        root.addWidget(self.progress)

        footer = QLabel("F1 Help  |  Apache 2.0 License: use, modify, and distribute with notice; no warranty.")
        footer.setObjectName("loadingFooter")
        footer.setWordWrap(True)
        footer.setAlignment(Qt.AlignmentFlag.AlignCenter)
        root.addWidget(footer)

        self.setStyleSheet("""
            QWidget#loadingWindow {
                background: #1f1f1f;
                border: 1px solid #555;
                border-radius: 8px;
            }
            QLabel#loadingTitle {
                color: #f2f2f2;
                font-size: 24px;
                font-weight: 700;
            }
            QLabel#loadingSubtitle {
                color: #b8c2cc;
                font-size: 12px;
            }
            QLabel#loadingMessage {
                color: #e0e0e0;
                font-size: 13px;
                padding-top: 8px;
            }
            QLabel#loadingFooter {
                color: #9aa0a6;
                font-size: 11px;
            }
            QProgressBar {
                background: #111;
                color: #f0f0f0;
                border: 1px solid #555;
                border-radius: 4px;
                height: 18px;
                text-align: center;
            }
            QProgressBar::chunk {
                background: #0a84ff;
                border-radius: 3px;
            }
        """)

    def _center_on_screen(self):
        # On the monitor where the viewer is, once it is on one.
        over = self.viewer if self.viewer is not None and self.viewer.isVisible() else None
        screen = over.screen() if over is not None else QApplication.primaryScreen()
        if not screen:
            return
        available = screen.availableGeometry()
        self.move(
            available.center().x() - self.width() // 2,
            available.center().y() - self.height() // 2,
        )

    def set_progress(self, label, value, total):
        total = max(1, int(total))
        value = max(0, min(int(value), total))
        pct = int(value * 100 / total)
        self.message.setText(label)
        self.progress.setValue(pct)
        self.progress.setFormat(f"{pct}%")
        if not self.isVisible():
            self._center_on_screen()
            self.show()
        self.raise_()
        QApplication.processEvents()


# ?????????????????????????????????????????????????????????????
#  硫붿씤 ?덈룄??
# ?????????????????????????????????????????????????????????????
_MAX_STUDY_TABS = 10      # open studies; each keeps its headers and panels in memory


class _StudyTabBar(QTabBar):
    """The tabs above the pages: the library, then one per open study."""
    close_requested = pyqtSignal(int)
    WIDEST = 260                # the text of a tab, at 96 dpi

    def __init__(self, titles, parent=None):
        """titles(what is in tabData) -> its title and shorter ones, the shortest last"""
        super().__init__(parent)
        self._titles = titles
        self._fitting = False
        self.setExpanding(False)
        self.setDrawBase(False)
        self.setUsesScrollButtons(True)
        # Qt would make the tabs narrower and cut both ends of the title: the family
        # name was the first to go.
        self.setElideMode(Qt.TextElideMode.ElideNone)
        # No keyboard focus: the arrow keys belong to the active panel.
        self.setFocusPolicy(Qt.FocusPolicy.NoFocus)

    def fit(self):
        """The longest titles with which all tabs are in view.  When there is not even
        room for the names there are buttons to scroll."""
        if self._fitting:
            return
        self._fitting = True
        try:
            every = [self._titles(self.tabData(i)) for i in range(self.count())]
            measure, widest = self.fontMetrics(), round(self.WIDEST * self.logicalDpiX() / 96)
            for short in range(max(map(len, every), default=0)):
                titles = [texts[min(short, len(texts) - 1)] for texts in every]
                for i, text in enumerate(titles):
                    if titles.count(text) > 1:          # two studies of a patient: with their dates
                        text = every[i][0]
                    text = measure.elidedText(text, Qt.TextElideMode.ElideRight, widest)
                    if text != self.tabText(i):
                        self.setTabText(i, text)
                if sum(self.tabSizeHint(i).width() for i in range(self.count())) <= self.width():
                    break
        finally:
            self._fitting = False

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.fit()

    def changeEvent(self, event):
        super().changeEvent(event)
        if event.type() in (QEvent.Type.FontChange, QEvent.Type.StyleChange):
            self.fit()

    def tabRemoved(self, index):
        super().tabRemoved(index)
        self.fit()

    def mouseReleaseEvent(self, event):
        if event.button() == Qt.MouseButton.MiddleButton:
            i = self.tabAt(event.position().toPoint())
            if i >= 0:
                self.close_requested.emit(i)
                return
        super().mouseReleaseEvent(event)


class _KeyMenu(QMenu):
    """A popup whose items also answer to one plain key each, shown next to
    the item.  Qt's own menu mnemonics need '&' in the text and are switched
    off on macOS."""

    def __init__(self, parent=None):
        super().__init__(parent)
        self._by_key = {}

    def add_item(self, text, key, slot):
        action = self.addAction(f"{text}\t{QKeySequence(key).toString()}")
        action.triggered.connect(slot)
        self._by_key[key] = action
        return action

    def keyPressEvent(self, event):
        action = self._by_key.get(event.key())
        plain = not (event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier)
        if action is None or not plain:
            super().keyPressEvent(event)
            return
        event.accept()
        if action.isEnabled():
            self.close()
            action.trigger()


class _ViewerSession:
    """One viewer tab: a series sidebar and a panel grid of its own, so that
    everything set up in them (layout, W/L, zoom, annotations, b-value filter,
    sync groups) is still there when the user comes back to the tab."""

    def __init__(self):
        self.source      = None     # what is loaded: a path or the library's key; None = empty tab
        self.files       = []       # _as_they_are() when they were read
        self.title       = ''
        self.short_titles = ()          # for when the tabs do not fit, the shortest last
        self.tip         = ''
        self.last_used   = 0.0
        self.layout_chosen = False  # the user picked the layout (it was not chosen by series count)
        self.series_list = []
        self.series_page = 0
        self.study       = None     # hv_extend.Study: what is loaded, once it is all there

        self.page = QWidget()
        hbox = QHBoxLayout(self.page)
        hbox.setSpacing(4)
        hbox.setContentsMargins(4, 4, 4, 4)
        self.sidebar      = SeriesSidebar()
        self.grid         = ViewerGrid()
        self.sync_manager = GroupSyncManager()
        self.grid.sync_manager = self.sync_manager
        # Register the panel(s) already created by ViewerGrid's initial set_layout call
        for p in self.grid.panels:
            p.setup_sync(self.sync_manager)
        hbox.addWidget(self.sidebar)
        hbox.addWidget(self.grid, 1)

    def inherit_view(self, other):
        """A new tab starts with the overlay settings of the tab the user was
        looking at, and with its layout if the user picked that layout.  A
        layout that was chosen to fit the other study's series count is not
        carried over: this study gets one that fits its own."""
        grid, old = self.grid, other.grid
        if other.layout_chosen and old._mode != '1x1':
            grid.set_layout(old._mode)
            self.layout_chosen = True
        tags, annotations = old.overlay_state()
        annotations = annotations or old.hiding      # (hidden there for another reason)
        for p in grid.panels:
            p.show_tags, p.show_annotations = tags, annotations
        if old.cross_link_state():
            grid.set_cross_link(True)

    def images(self):
        """All there is to page through: [(path, header), ...]."""
        return [image for _label, pairs in self.series_list for image in pairs]

    def release_pixels(self):
        """Free decoded slices while the tab is in the background.  What is on
        screen stays; a slice is decoded again when the user scrolls to it."""
        for p in self.grid.panels:
            p._reset_pixel_cache()

    def dispose(self):
        self.study = None
        for p in list(self.grid.panels):
            p.clear()
            self.sync_manager.unregister(p)
        self.series_list = []
        self.sidebar.clear_all()
        self.page.setParent(None)
        self.page.deleteLater()


class DicomViewer(QMainWindow):
    def __init__(self, loading_window=None):
        super().__init__()
        self._loading_window = loading_window or LoadingWindow()
        self._loading_window.viewer = self
        self._loading_show("Starting Hwang Viewer", 5, 100)
        try:
            import hv_jpeg
            hv_jpeg.install()
        except Exception:
            traceback.print_exc()       # (JPEG is slower without)
        self._notes = {}
        self.set_note('', '')
        self.setAcceptDrops(True)
        self._extensions = {}                  # module name -> its hv_extend.Host
        self._told = [], None                  # see _tell_studies
        self.layers = hv_extend.Layers()
        self._pan_mode    = False
        self._annotation_tool = 'none'
        self._annotation_actions = {}
        self._build_annotation_actions()
        self.marks = _Marks(lambda: self.library_page.library() if self.library_page is not None else None,
                            self._study_of, self)
        self.marks.changed.connect(self._on_marks_changed)
        self.marks.edited.connect(self._on_marks_edited)
        self.marks.failed.connect(lambda why: self.statusBar().showMessage(
            tr('mark_not_saved').format(error=why), 15000))
        self.marks.changed.connect(lambda: self._tell('marks'))

        self._build_ui()
        self._loading_show("Building menus", 35, 100)
        self._build_menu()
        self._loading_show("Preparing toolbar", 55, 100)
        self._build_toolbar()
        self._loading_show("Applying display settings", 75, 100)
        LocaleManager.instance().language_changed.connect(self.retranslate)
        self._pool_idle_timer = QTimer(self)
        self._pool_idle_timer.timeout.connect(_trim_idle_pool)
        self._pool_idle_timer.start(30_000)
        # Not lower than the window has to be, with its two rows of buttons: they
        # come while it is being maximised.  Qt then still goes by this size, and
        # would make the window as small as they allow.
        room = self.screen().availableGeometry().size()
        least = self.minimumSizeHint().height() + 2 * self._toolbar1.sizeHint().height()
        self.resize((room * 0.8).expandedTo(QSize(0, min(least, room.height()))))
        self.showMaximized()       # ???쒖옉遺???꾩껜?붾㈃
        self._loading_show("Ready", 100, 100)
        self._loading_hide()

    # ── Modules that add to the viewer (hv_extend) ─────────────
    def extend(self, name):
        """Load a module that adds to the viewer -> whether it is in.  The only
        place where the program calls code that it does not know."""
        if name not in self._extensions:
            host = self._extensions[name] = hv_extend.Host(self, name)
            if not host.attach():
                del self._extensions[name]
                return False
        return True

    def drop_extension(self, name):
        host = self._extensions.pop(name, None)
        if host is not None:
            host.detach()

    def drop_extensions(self):
        for name in reversed(list(self._extensions)):
            self.drop_extension(name)

    def _tell(self, event, *args):
        for host in list(self._extensions.values()):
            host.tell(event, *args)

    def _tell_studies(self):
        """Tell what has been opened and closed and what is looked at now, as far
        as that is news.  Not while something is loading: a tab is half full then."""
        if self._loading:
            return
        now = [s.study for s in self._sessions if s.study is not None]
        shown = None if self.shows_library() else self._session.study
        (before, shown_before), self._told = self._told, (now, shown)
        for study in before:
            if study not in now:
                self._tell('closed', study)
        for study in now:
            if study not in before:
                self._tell('opened', study)
        if shown is not shown_before:
            self._tell('shown', shown)

    def shows_library(self):
        return self.library_page is not None and self._stack.currentWidget() is self.library_page

    def set_note(self, name, text):
        """Something that is to be seen all the time; '' takes it away."""
        self._notes = {k: v for k, v in {**self._notes, name: text}.items() if v}
        self.setWindowTitle(" · ".join(
            (f"Hwang Viewer for Radiologic Presentation v{APP_VERSION}", *self._notes.values())))

    def toolbar_changed(self):
        """There are other actions in _all_tb_actions, or one has another text."""
        self._tb_widths_stale = True
        QTimer.singleShot(0, self._fit_toolbar)          # once for all that are added now

    def _fit_toolbar(self):
        if self._tb_widths_stale:
            self._update_toolbar_layout()

    def show_image(self, image):
        """Bring an image of an open study on screen -> the panel it is in, or
        None.  Rather in the active panel, but in another one if that has the series."""
        wanted = image_key(image)

        def at(images):
            return next((i for i, x in enumerate(images) if image_key(x) == wanted), None)
        for session in () if self._loading else sorted(self._sessions, key=lambda s: s is not self._session):
            pairs = next((pairs for _label, pairs in session.series_list if at(pairs) is not None), None)
            if pairs is None:
                continue
            self._activate_session(session)
            self._show_library(False)
            grid = session.grid
            panel = next((p for p in (grid.active_panel, *grid.panels) if at(p.series) is not None), None)
            if panel is None:
                panel = grid.active_panel
                panel.load_series(pairs, start_idx=at(pairs))
            panel.bring(at(panel.series))
            grid._activate(panel)
            return panel
        return None

    # The viewer state lives in the current tab.  The rest of this class keeps
    # the names it used when there was a single viewer.
    viewer_grid  = property(lambda self: self._session.grid)
    sidebar      = property(lambda self: self._session.sidebar)
    sync_manager = property(lambda self: self._session.sync_manager)

    @property
    def _series_list(self):
        return self._session.series_list

    @_series_list.setter
    def _series_list(self, value):
        self._session.series_list = value

    @property
    def _series_page(self):
        return self._session.series_page

    @_series_page.setter
    def _series_page(self, value):
        self._session.series_page = value

    def _build_ui(self):
        # One window, several pages: the study library and a viewer page per
        # open study.  The tab bar above them switches; W toggles library/viewer.
        central = QWidget()
        vbox = QVBoxLayout(central)
        vbox.setContentsMargins(0, 0, 0, 0)
        vbox.setSpacing(0)
        self._tabs = _StudyTabBar(self._titles_of)
        self._tabs.currentChanged.connect(self._on_tab_changed)
        self._tabs.close_requested.connect(self._close_tab)
        self._tabs.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._tabs.customContextMenuRequested.connect(self._tab_menu)
        strip = QWidget()
        strip.setObjectName('tabStrip')
        strip.setAttribute(Qt.WidgetAttribute.WA_StyledBackground, True)
        strip_box = QHBoxLayout(strip)
        strip_box.setContentsMargins(6, 0, 6, 0)
        strip_box.addWidget(self._tabs, 1)
        self._tab_strip = strip
        self._stack = QStackedWidget()
        vbox.addWidget(strip)
        vbox.addWidget(self._stack, 1)
        self.setCentralWidget(central)

        self._sessions = []        # viewer tabs, in tab order
        self._session  = None      # the one the viewer page shows
        self._loading  = False     # a load is running (it pumps events)

        self.library_page = None
        try:
            library, self._portable_skipped = _open_library()
            self.library_page = LibraryPage(
                library, tr, _local_data_dir() / 'thumbs',
                get_executor=_get_pool, discard_executor=_discard_pool_if, log=_log,
                export_dir=_program_dir())
            self.library_page.open_files.connect(self._open_from_library)
            self.library_page.copies_leaving.connect(self._close_sources)
            self.library_page.hiding_changed.connect(self._on_hiding_changed)
            self.library_page.marks_changed.connect(self._reload_marks)
            self.library_page.message.connect(
                lambda m: self.statusBar().showMessage(m, 8000))
            self._stack.addWidget(self.library_page)
            with QSignalBlocker(self._tabs):
                self._tabs.setTabData(self._tabs.addTab(tr('tab_library')), 'library')
        except Exception:
            # The viewer works without the library (e.g. the data folder is
            # not writable): note why and carry on.
            self.library_page = None
            _log("[LIBRARY] unavailable:\n" + traceback.format_exc())

        self._session = self._new_session()        # an empty viewer tab
        self._stack.setCurrentWidget(self._session.page)
        self._select_tab(self._session)
        self._update_tab_strip()

        # statusBar 醫뚯륫???곴뎄 progress bar (?됱냼???④?)
        self._progress = QProgressBar()
        self._progress.setMaximumWidth(360)
        self._progress.setMinimumWidth(280)
        self._progress.setMaximumHeight(20)
        self._progress.setTextVisible(True)
        self._progress.hide()
        self.statusBar().addWidget(self._progress)

        self.statusBar().showMessage(tr('status_initial'))
        self.setStyleSheet(self._app_stylesheet(self._toolbar_params()))

    def _build_menu(self):
        mb = self.menuBar()

        fm = mb.addMenu("File")
        # Actions that stay enabled while the library page is shown.
        keep = [self._act(fm, "Open File...",    "Ctrl+O",       self.open_file),
                self._act(fm, "Open Folder...",  "Ctrl+Shift+O", self.open_folder)]
        fm.addSeparator()
        self._act(fm, "Save Img...",    "Ctrl+S",       self.save_active)
        self._act(fm, "Save Scr...",    "Ctrl+Shift+S", self.save_all)
        fm.addSeparator()
        save_area = self._act(fm, "Save Area...", "Ctrl+Alt+S", self.save_area)
        fm.addSeparator()
        keep.append(self._act(fm, "Quit", "Ctrl+Q", self.close))

        em = mb.addMenu("Edit")
        self._act(em, "Copy Img",     "Ctrl+C",       self.copy_active)
        self._act(em, "Copy Scr",     "Ctrl+Shift+C", self.copy_all)
        self._act(em, "Copy Area...", "Ctrl+Alt+C",   self.copy_area)

        em.addAction(save_area)           # (the same one: with two, Qt ignores the keys of both)

        vm = mb.addMenu("View")
        self._library_action = self._act(vm, "Library / Viewer", "W", self.toggle_library)
        self._library_action.setEnabled(self.library_page is not None)
        keep.append(self._library_action)
        keep.append(self._act(vm, "Close Tab", "Ctrl+W", self._close_current_tab))
        # Not in `keep`: on the library page the letter belongs to the search box.
        self._close_ask_action = self._act(vm, "Close Patient / All...", "C", self._ask_close_tabs)
        a_next = self._act(vm, "Next Tab", "", lambda: self._step_tab(1))
        a_next.setShortcuts([QKeySequence("Ctrl+Tab"), QKeySequence("Ctrl+PgDown")])
        a_prev = self._act(vm, "Previous Tab", "", lambda: self._step_tab(-1))
        # Shift+Tab reaches Qt as Backtab on some platforms: list both.
        a_prev.setShortcuts([QKeySequence("Ctrl+Shift+Tab"), QKeySequence("Ctrl+Shift+Backtab"),
                             QKeySequence("Ctrl+PgUp")])
        keep += [a_next, a_prev]
        vm.addSeparator()
        # ?? Layout ?쒕툕硫붾돱 (1횞1 ~ 3횞3 9醫? ???????????????
        lm = vm.addMenu("Layout")
        self._act(lm, "1 x 1",  "Ctrl+1", lambda: self._change_layout('1x1'))
        self._act(lm, "1 x 2",  "",       lambda: self._change_layout('1x2'))
        self._act(lm, "1 x 3",  "",       lambda: self._change_layout('1x3'))
        lm.addSeparator()
        self._act(lm, "2 x 1",  "",       lambda: self._change_layout('2x1'))
        self._act(lm, "2 x 2",  "Ctrl+2", lambda: self._change_layout('2x2'))
        self._act(lm, "2 x 3",  "",       lambda: self._change_layout('2x3'))
        lm.addSeparator()
        self._act(lm, "3 x 1",  "",       lambda: self._change_layout('3x1'))
        self._act(lm, "3 x 2",  "",       lambda: self._change_layout('3x2'))
        self._act(lm, "3 x 3",  "Ctrl+3", lambda: self._change_layout('3x3'))
        vm.addSeparator()
        self._act(vm, "Tag / Annotation Display",  "T",      self._toggle_tags)
        self._act(vm, "Reset W/L",                 "R",      self._reset_active)
        self._act(vm, "Toggle 1x1 / Multi",        "Space",  self._toggle_panel_zoom)
        self._act(vm, "Play / Stop Clip",          "S",      self._toggle_play)
        self._act(vm, "Cross-reference ON/OFF",    "X",      self._toggle_cross_link)
        self._act(vm, "Panning ON/OFF",            "P",      self._toggle_pan_mode)
        vm.addSeparator()
        self._act_img_offset = self._act(vm, tr('menu_img_offset'), "", self.set_image_offset_dialog)
        self._act(vm, "Reset Pos",                  "Ctrl+G", self.reset_image_offset)
        vm.addSeparator()
        self._act(vm, "Fill Grid with Series", "", self._fill_grid_with_series)

        am = mb.addMenu("Annotation")
        for tool in ('measure', 'arrow', 'text', 'roi', 'polygon'):
            am.addAction(self._annotation_actions[tool])
        am.addSeparator()
        am.addAction(self._key_action)
        self._act(am, "Show Key Images", "Shift+K", self._show_key_images)
        am.addSeparator()
        self._act(am, "Undo Annotation", "Ctrl+Z", self._undo_annotation)
        am.addAction(self._clear_annotation_action)
        am.addAction(self._clear_all_annotation_action)
        am.addSeparator()
        self._act(am, "Save Measurements...", "", self._save_measurements).setEnabled(
            self.library_page is not None)
        self._viewer_menus = (fm, em, vm, am)
        self._always_actions = keep

        hm = self._help_menu = mb.addMenu("Help")
        self._act(hm, "Keyboard & Mouse Shortcuts...", "F1", self._show_shortcuts)
        hm.addSeparator()
        self._act(hm, "About...", "", self._show_about)
        hm.addSeparator()
        lang_menu = hm.addMenu("Language")
        self._lang_actions = {}
        for _code, _label in [('ko', '한국어'), ('en', 'English'), ('es', 'Español'),
                               ('ja', '日本語'), ('zh', '中文')]:
            _act = QAction(_label, self)
            _act.triggered.connect(lambda checked=False, c=_code: self._switch_lang(c))
            lang_menu.addAction(_act)
            self._lang_actions[_code] = _act
        self._update_lang_marks()

    def _act(self, menu, label, shortcut, slot):
        a = QAction(label, self)
        if shortcut:
            a.setShortcut(QKeySequence(shortcut))
        a.triggered.connect(slot)
        menu.addAction(a)
        return a

    def _make_icon(self, kind, size=32):
        pix = QPixmap(size, size)
        pix.fill(Qt.GlobalColor.transparent)
        painter = QPainter(pix)
        painter.setRenderHint(QPainter.RenderHint.Antialiasing)
        fg = QColor(220, 225, 230)
        accent = QColor(0, 160, 255)
        warn = QColor(255, 190, 55)
        ok = QColor(0, 220, 160)
        danger = QColor(255, 90, 90)
        painter.setPen(QPen(fg, 2))
        painter.setBrush(Qt.BrushStyle.NoBrush)

        if kind == 'file':
            painter.drawRect(8, 5, 15, 22)
            painter.drawLine(17, 5, 23, 11)
            painter.drawLine(17, 5, 17, 11)
            painter.drawLine(17, 11, 23, 11)
        elif kind == 'folder':
            painter.drawLine(5, 11, 13, 11)
            painter.drawLine(13, 11, 15, 8)
            painter.drawLine(15, 8, 25, 8)
            painter.drawRect(5, 11, 22, 15)
        elif kind == 'layout':
            for x in (6, 17):
                for y in (6, 17):
                    painter.drawRect(x, y, 9, 9)
        elif kind == 'fill':
            painter.setPen(QPen(accent, 2))
            painter.drawRect(6, 6, 20, 20)
            painter.drawLine(10, 16, 22, 16)
            painter.drawLine(16, 10, 16, 22)
        elif kind == 'prev':
            painter.setBrush(fg)
            painter.drawPolygon([QPoint(10, 16), QPoint(21, 8), QPoint(21, 24)])
        elif kind == 'next':
            painter.setBrush(fg)
            painter.drawPolygon([QPoint(22, 16), QPoint(11, 8), QPoint(11, 24)])
        elif kind == 'tags':
            painter.setPen(QPen(accent, 2))
            painter.drawRect(7, 8, 18, 15)
            font = QFont("Arial")
            font.setBold(True)
            font.setPixelSize(12)
            painter.setFont(font)
            painter.drawText(QRect(7, 8, 18, 15), Qt.AlignmentFlag.AlignCenter, "T")
        elif kind == 'wl':
            painter.drawEllipse(7, 7, 18, 18)
            painter.drawLine(16, 7, 16, 25)
            painter.drawLine(9, 21, 23, 11)
        elif kind == 'position':
            painter.setPen(QPen(accent, 2))
            painter.drawLine(16, 5, 16, 27)
            painter.drawLine(5, 16, 27, 16)
            painter.drawEllipse(12, 12, 8, 8)
        elif kind == 'cross':
            painter.setPen(QPen(ok, 2))
            painter.drawLine(7, 7, 25, 25)
            painter.drawLine(25, 7, 7, 25)
        elif kind == 'pan':
            painter.drawLine(16, 6, 16, 26)
            painter.drawLine(6, 16, 26, 16)
            painter.drawLine(16, 6, 12, 10)
            painter.drawLine(16, 6, 20, 10)
            painter.drawLine(16, 26, 12, 22)
            painter.drawLine(16, 26, 20, 22)
            painter.drawLine(6, 16, 10, 12)
            painter.drawLine(6, 16, 10, 20)
            painter.drawLine(26, 16, 22, 12)
            painter.drawLine(26, 16, 22, 20)
        elif kind == 'copy':
            painter.drawRect(10, 8, 14, 17)
            painter.drawRect(6, 5, 14, 17)
        elif kind == 'area':
            painter.setPen(QPen(warn, 2, Qt.PenStyle.DashLine))
            painter.drawRect(7, 7, 18, 18)
        elif kind == 'save':
            painter.drawRect(7, 6, 18, 20)
            painter.drawRect(11, 18, 10, 6)
            painter.drawLine(11, 6, 11, 13)
            painter.drawLine(21, 6, 21, 13)
        elif kind == 'measure':
            painter.setPen(QPen(warn, 2))
            painter.drawLine(6, 22, 26, 10)
            for t in range(0, 5):
                x = 8 + t * 4
                y = 21 - t * 2
                painter.drawLine(x, y, x + 2, y + 4)
        elif kind == 'arrow':
            painter.setPen(QPen(QColor(255, 145, 0), 2))
            painter.drawLine(7, 23, 24, 8)
            painter.drawLine(24, 8, 22, 17)
            painter.drawLine(24, 8, 15, 10)
        elif kind == 'text':
            painter.setPen(QPen(fg, 2))
            font = QFont("Arial")
            font.setBold(True)
            font.setPixelSize(22)
            painter.setFont(font)
            painter.drawText(QRect(5, 3, 22, 25), Qt.AlignmentFlag.AlignCenter, "T")
        elif kind == 'roi':
            painter.setPen(QPen(ok, 2))
            painter.drawEllipse(7, 7, 18, 18)
            font = QFont("Arial")
            font.setBold(True)
            font.setPixelSize(13)
            painter.setFont(font)
            painter.drawText(QRect(7, 7, 18, 18), Qt.AlignmentFlag.AlignCenter, "O")
        elif kind == 'polygon':
            painter.setPen(QPen(ok, 2))
            painter.drawPolygon([QPoint(7, 12), QPoint(16, 6), QPoint(26, 11), QPoint(22, 24), QPoint(10, 25)])
        elif kind == 'key':
            painter.setPen(QPen(warn, 2))
            painter.drawPolygon([QPoint(*at) for at in (
                (16, 5), (19, 13), (27, 13), (21, 18), (23, 26), (16, 21), (9, 26), (11, 18), (5, 13), (13, 13))])
        elif kind == 'clear':
            painter.setPen(QPen(danger, 2))
            painter.drawLine(8, 8, 24, 24)
            painter.drawLine(24, 8, 8, 24)
        elif kind == 'clear_all':
            painter.setPen(QPen(danger, 2))
            painter.drawRect(7, 7, 18, 18)
            painter.drawLine(9, 9, 23, 23)
            painter.drawLine(23, 9, 9, 23)

        painter.end()
        return QIcon(pix)

    def _icon_action(self, label, slot=None, icon=None):
        action = QAction(self._make_icon(icon), label, self) if icon else QAction(label, self)
        if slot:
            action.triggered.connect(slot)
        return action

    def _build_annotation_actions(self):
        labels = {'measure': 'Measure', 'arrow': 'Arrow', 'text': 'Text', 'roi': 'ROI',
                  'polygon': 'Polygon'}
        self._annotation_actions = {}
        for tool, label in labels.items():
            action = QAction(self._make_icon(tool), label, self)
            action.setCheckable(True)
            action.triggered.connect(lambda checked=False, t=tool: self._set_annotation_tool(t))
            self._annotation_actions[tool] = action
        self._clear_annotation_action = QAction(self._make_icon('clear'), "CLR Ann", self)
        self._clear_annotation_action.triggered.connect(self._clear_active_annotations)
        self._clear_all_annotation_action = QAction(self._make_icon('clear_all'), "CLR All Ann", self)
        self._clear_all_annotation_action.triggered.connect(self._clear_all_annotations)
        self._key_action = QAction(self._make_icon('key'), "Key Img", self)
        self._key_action.setShortcut(QKeySequence("K"))
        self._key_action.triggered.connect(self._toggle_key_image)

    def _show_layout_picker(self):
        picker = _LayoutPicker(self)
        picker.layout_selected.connect(self._change_layout)
        for tb in getattr(self, '_dynamic_toolbars', (self._toolbar1, self._toolbar2)):
            w = tb.widgetForAction(self._layout_action)
            if w is not None:
                picker.move(w.mapToGlobal(QPoint(0, w.height())))
                break
        else:
            picker.move(QCursor.pos())
        picker.show()

    def _switch_lang(self, lang):
        LocaleManager.instance().set_lang(lang)

    def _update_lang_marks(self):
        current = LocaleManager.instance().lang()
        labels = {'ko': '한국어', 'en': 'English', 'es': 'Español', 'ja': '日本語', 'zh': '中文'}
        for code, act in self._lang_actions.items():
            act.setText(('* ' if code == current else '  ') + labels[code])

    def retranslate(self):
        self._act_img_offset.setText(tr('menu_img_offset'))
        self._update_lang_marks()
        for session in self._sessions:
            session.sidebar.retranslate()
            self._refresh_tab(session)
        i = self._tab_index('library')
        if i >= 0:
            self._tabs.fit()
        self.viewer_grid.update()
        if self.library_page is not None:
            self.library_page.retranslate()
        self._tell('language', LocaleManager.instance().lang())

    def _loading_show(self, label, value=0, total=100):
        if getattr(self, '_loading_window', None):
            self._loading_window.set_progress(label, value, total)

    def _loading_hide(self):
        if getattr(self, '_loading_window', None) and self._loading_window.isVisible():
            self._loading_window.hide()
            QApplication.processEvents()

    # ?? progress bar ?ы띁 ???????????????????????????????????
    def _progress_show(self, label, value, total):
        self._progress.setRange(0, max(1, total))
        self._progress.setValue(value)
        self._progress.setFormat(f"{label}: %v / %m  (%p%)")
        if not self._progress.isVisible():
            self._progress.show()
        self._loading_show(label, value, total)
        QApplication.processEvents()

    def _progress_hide(self):
        self._progress.hide()
        self._loading_hide()
        QApplication.processEvents()

    # ?? ?쒕━利?媛?대뜲 ?щ씪?댁뒪濡??몃꽕??QPixmap) ?앹꽦 ??????
    def _scan_headers(self, candidates):
        """Stage 1: header-only read of every candidate -> [(Path, ds), ...].

        Uses the worker pool in batches; results keep the input (sorted path)
        order.  Tiny loads, small loads while no workers are running (starting
        them would cost more than it saves), or a broken pool are read in this
        process instead."""
        total = len(candidates)
        paths = [str(f) for f in candidates]
        if total > _INPROCESS_MAX_FILES and (_pool_running()
                                             or total >= _COLD_POOL_MIN_FILES):
            batch = max(4, min(64, total // (_pool_worker_count() * 4)))
            chunks = [paths[i:i + batch] for i in range(0, total, batch)]
            try:
                pool = _get_pool()
                futures = {pool.submit(_read_dicom_headers, c): k
                           for k, c in enumerate(chunks)}
                parts, done = [None] * len(chunks), 0
                for fut in as_completed(futures):
                    n, part = fut.result()
                    parts[futures[fut]] = part
                    done += n
                    self._progress_show("Header scan", done, total)
                return [(Path(s), ds) for part in parts for s, ds in part]
            except Exception:
                traceback.print_exc()
                _discard_pool()          # recreated on next use
        out = []
        for i, s in enumerate(paths, 1):
            r = _read_dicom_header(s)
            if r:
                out.append((Path(r[0]), r[1]))
            if i % 10 == 0 or i == total:
                self._progress_show("Header scan", i, total)
        return out

    def _make_thumbnails(self, series_list, size=144):
        """Stage 3: middle-slice thumbnail per series -> [QPixmap or None, ...].

        Decoding runs in the worker pool (in parallel); only the cheap QPixmap
        conversion happens here on the GUI thread."""
        def middle(pairs):              # the middle image; of a clip, its middle frame
            starts = image_starts(pairs)
            i = starts[len(starts) // 2]
            return pairs[i + pairs[i][1].frames // 2 if is_clip(pairs[i][1]) else i]

        mids = [_pixel_args(middle(pairs)) if pairs else None for _label, pairs in series_list]
        n = len(mids)
        raw = [None] * n
        if n > 1 and _pool_running():
            try:
                pool = _get_pool()
                futures = {pool.submit(_thumbnail, *m): i
                           for i, m in enumerate(mids) if m}
                for done, fut in enumerate(as_completed(futures), 1):
                    raw[futures[fut]] = fut.result()
                    self._progress_show("Thumbnails", done, n)
                return [self._thumb_pixmap(r, size) for r in raw]
            except Exception:
                traceback.print_exc()
                _discard_pool()
                raw = [None] * n
        for i, m in enumerate(mids):
            if m:
                raw[i] = _thumbnail(*m)
            self._progress_show("Thumbnails", i + 1, n)
        return [self._thumb_pixmap(r, size) for r in raw]

    @staticmethod
    def _thumb_pixmap(raw, size=144):
        """(w, h, bytes) -> QPixmap of at most size x size (aspect kept), or None."""
        if raw is None:
            return None
        return QPixmap.fromImage(as_image(raw)).scaled(
            size, size,
            Qt.AspectRatioMode.KeepAspectRatio,
            Qt.TransformationMode.SmoothTransformation
        )

    def _build_toolbar(self):
        p = self._toolbar_params()
        self._tb_widths_stale  = True   # widths need measuring on first layout call
        self._tb_base_widths   = []     # widths measured at DPI-base font
        self._tb_font_applied  = None   # font_px currently reflected in stylesheet

        # ?? Toolbar rows (content distributed dynamically) ????????
        tb1 = QToolBar("Row 1", self)
        tb1.setMovable(False)
        tb1.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        tb1.setIconSize(QSize(p['icon_sz'], p['icon_sz']))
        self.addToolBar(tb1)
        self._toolbar1 = tb1

        self.addToolBarBreak()

        tb2 = QToolBar("Row 2", self)
        tb2.setMovable(False)
        tb2.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
        tb2.setIconSize(QSize(p['icon_sz'], p['icon_sz']))
        self.addToolBar(tb2)
        self._toolbar2 = tb2
        self._dynamic_toolbars = [tb1, tb2]

        for row in range(3, 6):
            self.addToolBarBreak()
            tb = QToolBar(f"Row {row}", self)
            tb.setMovable(False)
            tb.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            tb.setIconSize(QSize(p['icon_sz'], p['icon_sz']))
            self.addToolBar(tb)
            tb.hide()
            self._dynamic_toolbars.append(tb)

        # ?? helpers ???????????????????????????????????????????????
        def act(label, slot=None, icon=None):
            return self._icon_action(label, slot, icon)

        def sep():
            a = QAction(self)
            a.setSeparator(True)
            return a

        # ?? Layout action (replaces QToolButton; position resolved via widgetForAction) ??
        self._layout_action = act("⊞ Layout ▾", self._show_layout_picker)

        # ?? Page label action (replaces QLabel; dim-styled after each redistribution) ??
        self._page_action = act("  Series  -  ")

        # ?? Flat ordered list of ALL toolbar items ????????????????
        tb_file   = act("📁 File",   self.open_file)
        tb_folder = act("📁 Folder", self.open_folder)
        tb_lib    = act("📚 Library", self.toggle_library)
        self._always_actions += [tb_file, tb_folder, tb_lib]
        self._all_tb_actions = ([tb_lib, sep()] if self.library_page is not None else []) + [
            tb_file,
            tb_folder,
            sep(),
            self._layout_action,
            act("⊞ Fill",          self._fill_grid_with_series),
            sep(),
            self._page_action,
            act("◀",               self._series_prev_page),
            act("▶",               self._series_next_page),
            sep(),
            act("🏷️ Tags",        self._toggle_tags),
            act("↺ W/L",           self._reset_active),
            act("↺ Pos",           self.reset_image_offset),
            act("✣ X-ref",         self._toggle_cross_link),
            act("✋ Pan",          self._toggle_pan_mode),
            sep(),
            act("📋 Copy Img",     self.copy_active),
            act("🗂️ Copy Scr",    self.copy_all),
            act("✂️ Copy Area",    self.copy_area),
            sep(),
            act("💾 Save Img",     self.save_active),
            act("💾 Save Scr",     self.save_all),
            act("💾 Save Area",    self.save_area),
            sep(),
            self._annotation_actions['measure'],
            self._annotation_actions['arrow'],
            self._annotation_actions['text'],
            self._annotation_actions['roi'],
            self._annotation_actions['polygon'],
            self._key_action,
            self._clear_annotation_action,
            self._clear_all_annotation_action,
        ]

        # ?? Load all into tb1 initially; _update_toolbar_layout redistributes ??
        for a in self._all_tb_actions:
            tb1.addAction(a)

    # ?? DPI-adaptive toolbar scaling ????????????????????????????

    def _toolbar_params(self):
        """Compute toolbar font/icon sizes scaled to the current screen's logical DPI.

        Uses logicalDotsPerInch so that:
          ??100%-scaling 4K (high physical DPI, no OS scaling) ??scale > 1 (text grows)
          ??HiDPI-managed 4K (devicePixelRatio=2, logical DPI ??96) ??scale ??1 (Qt handles it)
          ??Windows 125%/150% text scaling ??scale 1.25/1.5
        """
        screen = self.screen()
        if screen is None:
            screen = QApplication.primaryScreen()
        dpi   = screen.logicalDotsPerInch() if screen else 96.0
        scale = max(0.6, min(3.0, dpi / 96.0))

        font_px = max(8,  round(24 * scale * 0.64 * 0.84))
        icon_sz = max(14, round(24 * scale * 0.8))
        pad_v   = max(1,  round(3  * scale))   # tight vertical padding
        pad_h   = max(3,  round(6 * scale))
        spacing = max(1,  round(2  * scale))   # tight inter-button spacing
        tb_pad  = max(1,  round(2  * scale))   # tight toolbar outer padding

        # Anti-clipping: iteratively reduce font_px until text height ??icon height.
        # This caps the toolbar row to max(icon_sz, font_h) + 2*pad_v, preventing
        # oversized text from blowing out the toolbar on extreme DPI values.
        f = QFont()
        f.setPixelSize(font_px)
        while QFontMetrics(f).height() > icon_sz and font_px > 8:
            font_px -= 1
            f.setPixelSize(font_px)

        return dict(scale=scale, font_px=font_px, icon_sz=icon_sz,
                    pad_v=pad_v, pad_h=pad_h, spacing=spacing, tb_pad=tb_pad)

    def _app_stylesheet(self, p):
        """Build the application stylesheet using DPI-scaled toolbar params."""
        sc  = p['scale']
        fs  = p['font_px']
        pv  = p['pad_v']
        ph  = p['pad_h']
        sp  = p['spacing']
        tbp = p['tb_pad']
        fs_s = max(10, round(14 * sc))   # status bar
        fs_m = max(11, round(15 * sc))   # menu bar
        fs_u = max(10, round(14 * sc))   # menus
        fs_p = max(8,  round(12 * sc))   # progress bar
        return f"""
            QMainWindow {{ background:#111; }}
            QStatusBar  {{ background:#1a1a1a;color:#888;font-size:{fs_s}px; }}
            QMenuBar    {{ background:#1e1e1e;color:#ccc;font-size:{fs_m}px; }}
            QMenuBar::item:selected {{ background:#333; }}
            QMenu       {{ background:#2a2a2a;color:#ccc;border:1px solid #444;font-size:{fs_u}px; }}
            QMenu::item:selected {{ background:#004a8f; }}
            QMenu::item:disabled {{ color:#666; }}
            QToolBar    {{ background:#1e1e1e;border-bottom:1px solid #333;
                          spacing:{sp}px;padding:{tbp}px; }}
            QToolButton {{ color:#ccc;padding:{pv}px {ph}px;border-radius:4px;font-size:{fs}px; }}
            QToolButton:hover   {{ background:#333; }}
            QToolButton:pressed {{ background:#004a8f; }}
            QToolButton:disabled {{ color:#5a5a5a; }}
            QWidget#tabStrip {{ background:#161616; border-bottom:1px solid #333; }}
            QTabBar {{ font-size:{fs_u}px; }}       /* what the widths of the tabs go by */
            QTabBar::tab {{
                background:#1c1c1c; color:#9a9a9a;
                border:1px solid #2c2c2c; border-bottom:none;
                border-top-left-radius:5px; border-top-right-radius:5px;
                padding:{pv + 3}px {ph + 8}px; margin:4px 2px 0px 0px;
                font-size:{fs_u}px;
            }}
            QTabBar::tab:selected {{ background:#004a8f; color:#fff; border-color:#004a8f; }}
            QTabBar::tab:hover:!selected {{ background:#2a2a2a; color:#ddd; }}
            QTabBar::scroller {{ width:{round(56 * sc)}px; }}      /* when not even the names fit */
            QTabBar QToolButton {{ background:#3a3a3a; border:1px solid #7a7a7a; margin-top:4px; }}
            QTabBar QToolButton:hover {{ background:#004a8f; }}
            QToolButton#tabClose {{
                color:#b0b0b0; background:transparent; border:none; padding:0px 4px; margin:0px 0px 0px 6px;
                border-radius:3px; font-size:{fs_u}px;
            }}
            QToolButton#tabClose:hover {{ background:#b33636; color:#fff; }}
            QProgressBar {{
                background:#222; color:#ddd; border:1px solid #333;
                border-radius:3px; text-align:center; font-size:{fs_p}px;
            }}
            QProgressBar::chunk {{ background:#0a84ff; border-radius:2px; }}
        """

    def _apply_toolbar_scale(self):
        """Re-apply DPI-scaled toolbar params (called on screen change)."""
        p = self._toolbar_params()
        self.setStyleSheet(self._app_stylesheet(p))
        for tb in getattr(self, '_dynamic_toolbars', []):
            tb.setIconSize(QSize(p['icon_sz'], p['icon_sz']))
        self._tb_widths_stale = True  # button sizes changed ??re-measure on next layout
        self._update_toolbar_layout()

    def _update_toolbar_layout(self):
        """Distribute toolbar actions across rows, growing font to fill row 1 when possible.

        Strategy:
          1. Measure button widths at base DPI font.
          2. If all fit in row 1 with slack, scale up font (linear estimate) so the
             row is filled.  Apply the new font and re-measure once to verify.
             If the scaled font overshoots, revert to base.
          3. If base font already overflows row 1, fall back to two rows.
        """
        if not hasattr(self, '_all_tb_actions') or not hasattr(self, '_toolbar1'):
            return

        actions   = self._all_tb_actions
        # QToolBar sizeHint can under-report a little on Windows/HiDPI with
        # text-beside-icon buttons. Use a conservative row width so actions
        # wrap before the right edge instead of being clipped.
        available = max(320, int(self.width() * 0.98) - 24)
        if available <= 0:
            return

        p         = self._toolbar_params()
        base_font = p['font_px']
        max_font  = p['icon_sz']   # text height must not exceed icon height

        def _do_measure(font_px):
            """Apply font_px to stylesheet, load all actions into tb1, return width list."""
            self.setStyleSheet(self._app_stylesheet(dict(p, font_px=font_px)))
            for tb in self._dynamic_toolbars:
                tb.setIconSize(QSize(p['icon_sz'], p['icon_sz']))
                tb.clear()
            for a in actions:
                self._toolbar1.addAction(a)
            return [
                0 if (w := self._toolbar1.widgetForAction(a)) is None else
                (self._page_width(w) if a is self._page_action else w.sizeHint().width()) + 1
                for a in actions
            ]

        # ?? (Re-)measure base widths when DPI changes ?????????????
        if getattr(self, '_tb_widths_stale', True):
            self._tb_base_widths  = _do_measure(base_font)
            self._tb_widths       = self._tb_base_widths[:]
            self._tb_font_applied = base_font
            self._tb_widths_stale = False

        base_total = sum(self._tb_base_widths)

        # ?? Determine target font ?????????????????????????????????
        if 0 < base_total <= available:
            # Everything fits in one row ??scale font to fill width
            target = min(round(base_font * available / base_total), max_font)
            target = max(target, base_font)
        else:
            target = base_font   # needs two rows; stay at base

        # ?? Apply target font if changed ??????????????????????????
        if target != getattr(self, '_tb_font_applied', base_font):
            new_w = _do_measure(target)
            if target > base_font and sum(new_w) > available:
                # Linear estimate overshot due to fixed padding ??revert
                new_w = _do_measure(base_font)
                target = base_font
            self._tb_widths       = new_w
            self._tb_font_applied = target

        rows = []
        cur = []
        cur_w = 0
        for action, width in zip(actions, self._tb_widths):
            if action.isSeparator() and not cur:
                continue
            if cur and cur_w + width > available:
                while cur and cur[-1].isSeparator():
                    cur.pop()
                if cur:
                    rows.append(cur)
                cur = []
                cur_w = 0
                if action.isSeparator():
                    continue
            cur.append(action)
            cur_w += width
        while cur and cur[-1].isSeparator():
            cur.pop()
        if cur:
            rows.append(cur)

        if len(rows) > 2 and sum(self._tb_widths) <= available * 2:
            best = None
            best_score = None
            for split in range(1, len(actions)):
                left = list(actions[:split])
                right = list(actions[split:])
                while left and left[-1].isSeparator():
                    left.pop()
                while right and right[0].isSeparator():
                    right.pop(0)
                while right and right[-1].isSeparator():
                    right.pop()
                if not left or not right:
                    continue
                left_w = sum(self._tb_widths[actions.index(a)] for a in left)
                right_w = sum(self._tb_widths[actions.index(a)] for a in right)
                if left_w <= available and right_w <= available:
                    score = max(left_w, right_w)
                    if best is None or score < best_score:
                        best = (left, right)
                        best_score = score
            if best is not None:
                rows = list(best)

        if not rows:
            rows = [[]]

        while len(rows) > len(self._dynamic_toolbars):
            self.addToolBarBreak()
            tb = QToolBar(f"Row {len(self._dynamic_toolbars) + 1}", self)
            tb.setMovable(False)
            tb.setToolButtonStyle(Qt.ToolButtonStyle.ToolButtonTextBesideIcon)
            tb.setIconSize(QSize(p['icon_sz'], p['icon_sz']))
            self.addToolBar(tb)
            self._dynamic_toolbars.append(tb)

        for i, tb in enumerate(self._dynamic_toolbars):
            tb.clear()
            if i < len(rows):
                for action in rows[i]:
                    tb.addAction(action)
                tb.show()
            else:
                tb.hide()

        for tb in self._dynamic_toolbars:
            w = tb.widgetForAction(self._page_action)
            if w is not None:
                w.setStyleSheet("color:#aaa; background:transparent;")
                w.setMinimumWidth(self._page_width(w))
                break

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self._update_toolbar_layout()

    def closeEvent(self, event):
        if self.library_page is not None and not self.library_page.may_close():
            event.ignore()
        else:
            super().closeEvent(event)

    def showEvent(self, event):
        super().showEvent(event)
        win = self.windowHandle()
        if win is not None and not getattr(self, '_screen_signal_connected', False):
            win.screenChanged.connect(self._on_screen_changed)
            self._screen_signal_connected = True
        self._update_toolbar_layout()

    def _on_screen_changed(self, _screen):
        self._apply_toolbar_scale()

    # ????????????????????????????????????????????????????????????

    def _page_size(self):
        """?꾩옱 layout???⑤꼸 ??(?섏씠吏???쒕━利???."""
        return max(1, len(self.viewer_grid.panels))

    def _update_page_label(self):
        self._page_action.setText(self._page_text(self._series_page))
        self._fit_page_label()

    def _pages(self):
        return max(1, (len(self._series_list) - 1) // self._page_size() + 1)

    def _page_text(self, page):
        n = len(self._series_list)
        if not n:
            return "  Series  -  "
        start = page * self._page_size() + 1
        end = min(start + self._page_size() - 1, n)
        return f"  Series  {start}-{end} / {n}  (p{page+1}/{self._pages()})  "

    def _page_width(self, button):
        """How wide the button with the page is for any page of this study, whichever it is at:
        the arrow next to it stays where it is."""
        button.ensurePolished()                 # a new one does not know its font yet

        def width(text, metrics=button.fontMetrics()):       # as the button works it out
            return metrics.size(Qt.TextFlag.TextShowMnemonic.value, text.strip()).width()
        return (button.sizeHint().width() - width(self._page_action.text())
                + max(width(self._page_text(page)) for page in range(self._pages())))

    def _fit_page_label(self):
        """The rows of the toolbar go by the widths of the buttons.  Laid out for a narrower
        one, the last button of its row would be hidden."""
        button = next(filter(None, (tb.widgetForAction(self._page_action)
                                    for tb in self._dynamic_toolbars)), None)
        if self._tb_widths_stale or button is None:
            return                          # they are measured anyway
        i, width = self._all_tb_actions.index(self._page_action), self._page_width(button) + 1
        if width == self._tb_widths[i]:
            return
        if self._tb_font_applied == self._toolbar_params()['font_px']:
            self._tb_widths[i] = self._tb_base_widths[i] = width
        else:                               # larger letters fill the row: how large is open again
            self._tb_widths_stale = True
        self._update_toolbar_layout()

    def _series_next_page(self):
        if not self._series_list:
            return
        try:
            ps          = self._page_size()
            total_pages = max(1, (len(self._series_list) - 1) // ps + 1)
            self._series_page = (self._series_page + 1) % total_pages
            self._load_current_page()
        except Exception as e:
            import traceback; traceback.print_exc()
            self.statusBar().showMessage(tr('status_page_error').format(e=e), 10000)

    def _series_prev_page(self):
        if not self._series_list:
            return
        try:
            ps          = self._page_size()
            total_pages = max(1, (len(self._series_list) - 1) // ps + 1)
            self._series_page = (self._series_page - 1) % total_pages
            self._load_current_page()
        except Exception as e:
            import traceback; traceback.print_exc()
            self.statusBar().showMessage(tr('status_page_error').format(e=e), 10000)

    def _load_current_page(self):
        if not self._series_list:
            return
        ps          = self._page_size()
        total_pages = max(1, (len(self._series_list) - 1) // ps + 1)
        # ?섏씠吏 ?몃뜳?ㅻ? ?뺤긽 踰붿쐞濡?蹂댁젙 (layout 蹂寃??깆쑝濡?鍮쀫굹媛붿쓣 ???덉쓬)
        self._series_page = max(0, min(self._series_page, total_pages - 1))
        start       = self._series_page * ps
        page_series = self._series_list[start:start + ps]
        self.viewer_grid.load_multi_series(page_series)
        self._update_page_label()
        s = start + 1
        e = min(start + ps, len(self._series_list))
        self.statusBar().showMessage(tr('status_page_nav').format(
            s=s, e=e, page=self._series_page + 1, total=total_pages))

    # ?? ?뚯씪 濡쒕뱶 ?????????????????????????????????????????????
    def open_file(self):
        _ensure_pool_warm()          # workers start while the dialog is open
        path, _ = QFileDialog.getOpenFileName(
            self, "Open DICOM File", "",
            "DICOM files (*.dcm *.DCM);;All files (*.*)"
        )
        if path:
            self._load_path(path)

    def open_folder(self):
        _ensure_pool_warm()          # workers start while the dialog is open
        path = QFileDialog.getExistingDirectory(self, "Open DICOM Folder")
        if path:
            self._load_path(path)

    def _load_path(self, path):
        """Open a file or a folder (everything under it) in a viewer tab."""
        if self._loading:
            self.statusBar().showMessage(tr('status_loading_busy'), 5000)
            return False
        self._loading_show("Scanning DICOM files", 0, 100)
        self.statusBar().showMessage(tr('status_scanning').format(path=path))
        QApplication.processEvents()

        p = Path(path)
        candidates = _collect_dicom_candidates(p)

        if not candidates:
            self._loading_hide()
            self.statusBar().showMessage(tr('status_no_dicom_found'))
            QMessageBox.warning(self, tr('dlg_error_title'), tr('dlg_no_dicom'))
            return False
        source = str(p.resolve())
        return self._load_candidates(candidates, source if p.is_dir() else None, source)

    def _load_candidates(self, candidates, cache_key=None, source=None):
        """Stages 1-4 for a list of files -> True if they are on screen.

        Opening a folder passes everything found under it; the library passes
        the files of one study.  cache_key names the entry in the header cache.
        source (default: cache_key) says what is being opened, so that opening
        it again goes to its tab instead of loading a second copy."""
        if self._loading:
            # The stages below pump events.  A second open arriving meanwhile
            # would switch tabs under the first one.
            self.statusBar().showMessage(tr('status_loading_busy'), 5000)
            return False
        self._loading = True
        try:
            return self._load_into_tab(candidates, cache_key, source or cache_key
                                       or f"files:{time.monotonic_ns()}")
        finally:
            self._loading = False
            self._tell_studies()

    def _load_into_tab(self, candidates, cache_key, source):
        total = len(candidates)
        files = _as_they_are(candidates)                    # before their headers are read
        open_tab = self._session_by_source(source)
        if open_tab is not None and open_tab.files == files:
            # Already open and unchanged: show its tab as the user left it.
            self._activate_session(open_tab)
            self._show_library(False)
            self._loading_hide()
            self.statusBar().showMessage(
                tr('status_tab_switched').format(name=open_tab.title), 5000)
            return True
        self._progress_show("Header scan", 0, total)
        self.statusBar().showMessage(tr('status_header_scan').format(total=total))

        _t_start = time.perf_counter()  # ??TIMER: ?꾩껜 ?쒖옉

        # ?? 1?④퀎: ?ㅻ뜑 蹂묐젹 ?쎄린 (罹먯떆 ?곗꽑) ??????????????????
        _t0       = time.perf_counter()  # ??TIMER: ?ㅻ뜑 ?ㅼ틪 ?쒖옉
        file_headers: list = []
        cache_hit = False

        if cache_key and cache_key in _header_cache:
            cached_files, cached_headers = _header_cache[cache_key]
            if cached_files == files:
                file_headers = list(cached_headers)
                cache_hit    = True
                _header_cache.move_to_end(cache_key)
            else:
                del _header_cache[cache_key]   # other files, moved or written over

        if not file_headers:
            file_headers = self._scan_headers(candidates)
            if cache_key and file_headers:
                _header_cache[cache_key] = (files, list(file_headers))
                while len(_header_cache) > _HEADER_CACHE_MAX:
                    _header_cache.popitem(last=False)

        _t1 = time.perf_counter()  # ??TIMER: ?ㅻ뜑 ?ㅼ틪 醫낅즺
        _log(f"[TIMER] 1단계 헤더 스캔:     {_t1-_t0:.3f}s  "
              f"({total}개 파일, {len(file_headers)}개 성공)"
              + (" [캐시 히트]" if cache_hit else ""))

        if not file_headers:
            self._progress_hide()
            self.statusBar().showMessage(tr('status_no_dicom_readable'))
            QMessageBox.warning(self, tr('dlg_error_title'), tr('dlg_no_dicom'))
            return False

        # The files are readable: choose the tab they go into and show it.
        # Until here the user kept looking at whatever was on screen.
        session = self._tab_for_load(open_tab)
        if session is None:
            self._progress_hide()
            return False
        session.source, session.files, session.study = source, files, None
        session.grid._saved_multi = []      # Space would bring back what the tab had before, with those headers
        session.grid.hide_diagnosis(self._hides_diagnosis(source))
        self._activate_session(session)
        self._show_library(False)

        # ?? 2?④퀎: SeriesInstanceUID 湲곗? 洹몃９??????????????????
        _t0 = time.perf_counter()  # ??TIMER: 洹몃９???쒖옉
        series_dict: dict = {}
        for fpath, ds in file_headers:
            uid = str(getattr(ds, 'SeriesInstanceUID', 'unknown'))      # two patients can have the same
            series_dict.setdefault((str(ds.get('StudyInstanceUID', '')), uid), []).append((fpath, ds))

        def inst_sort(pair):
            try:
                return float(getattr(pair[1], 'InstanceNumber', 0))
            except Exception:
                return 0.0

        self._series_list = []
        for (_study, uid), pairs in series_dict.items():
            pairs.sort(key=inst_sort)
            pairs = [image for fpath, ds in pairs for image in images_of(fpath, ds)]
            ds0   = pairs[0][1]
            num   = _tag(ds0, 'SeriesNumber',      '999')
            desc  = _tag(ds0, 'SeriesDescription', uid[:8])
            label = f"[{num}] {desc} ({len(image_starts(pairs))})"
            self._series_list.append((label, pairs))   # pairs = [(Path, hdr_ds), ...]

        self._series_list.sort(
            key=lambda x: _tag(x[1][0][1], 'SeriesNumber', '9999').zfill(6)
        )
        _t1 = time.perf_counter()  # ??TIMER: 洹몃９??醫낅즺
        _log(f"[TIMER] 2단계 시리즈 그룹:   {_t1-_t0:.3f}s  ({len(self._series_list)}개 시리즈)")

        # ?? 3?④퀎: ?쒕━利덈퀎 ?몃꽕???앹꽦 (媛?대뜲 ?щ씪?댁뒪) ??????
        _t0 = time.perf_counter()  # ??TIMER: ?몃꽕???쒖옉
        n_series = len(self._series_list)
        self._progress_show("Thumbnails", 0, n_series)
        self.statusBar().showMessage(tr('status_thumbnails').format(n=n_series))
        thumbs = self._make_thumbnails(self._series_list)
        _t1 = time.perf_counter()  # ??TIMER: ?몃꽕??醫낅즺
        _log(f"[TIMER] 3단계 썸네일 생성:   {_t1-_t0:.3f}s  "
              f"({n_series}개 시리즈, 평균 {((_t1-_t0)/max(1,n_series)):.3f}s/시리즈)")

        self.marks.load(session.images())
        self.marks.name_studies(session.images())
        self._offer_key_images(session)

        # ?ъ씠?쒕컮
        self.sidebar.set_study(file_headers[0][1])
        self.sidebar.populate(self._series_list, thumbs)
        self._series_page = 0

        # ?? 4?④퀎: 泥??대?吏 ?⑤꼸 濡쒕뱶 ?????????????????????????
        _t0 = time.perf_counter()  # ??TIMER: ?대?吏 濡쒕뱶 ?쒖옉
        n = len(self._series_list)
        if n == 1:
            self.viewer_grid.set_layout('1x1')
            self.viewer_grid.load_to_active(self._series_list[0][1])
            msg = tr('status_1series').format(n=len(file_headers))
        else:
            # ?ъ슜?먭? 1횞1濡??먭퀬 ?덉뿀?ㅻ㈃ ?쒕━利??섏뿉 留욌뒗 layout ?먮룞 ?좏깮.
            # ?대? multi-panel 紐⑤뱶硫?洹몃?濡?議댁쨷 (3횞3 怨⑤씪??쇰㈃ 9媛???梨꾩?)
            if self.viewer_grid._mode == '1x1':
                self.viewer_grid.set_layout(self._auto_pick_layout(n))
            ps = self._page_size()
            self.viewer_grid.load_multi_series(self._series_list[:ps])
            placed = min(n, ps)
            msg = tr('status_multi_series').format(
                n=len(file_headers), s=n, p=placed, mode=self.viewer_grid._mode)
        _t1 = time.perf_counter()  # ??TIMER: ?대?吏 濡쒕뱶 醫낅즺
        _log(f"[TIMER] 4단계 패널 로드:     {_t1-_t0:.3f}s")

        _log("[TIMER] ----------------------------------------")
        _log(f"[TIMER] 전체 로딩:           {_t1-_t_start:.3f}s  "
              f"(총 {total}개 파일, {len(self._series_list)}개 시리즈)")

        self._name_session(session)
        session.study = hv_extend.Study(session)
        self._update_page_label()
        self._progress_hide()
        self.statusBar().showMessage(msg + tr('status_multi_hint'))
        return True

    # ── Library page ───────────────────────────────────────────
    def toggle_library(self):
        if self.library_page is not None:
            self._show_library(self._stack.currentWidget() is not self.library_page)

    def _show_library(self, on):
        """Show the study list (on) or the current viewer tab."""
        on = bool(on) and self.library_page is not None
        was_on = (self.library_page is not None
                  and self._stack.currentWidget() is self.library_page)
        page = self.library_page if on else self._session.page
        changed = self._stack.currentWidget() is not page
        if changed:
            self._stack.setCurrentWidget(page)
        self._select_tab('library' if on else self._session)
        if on != was_on:
            # The viewer's single-key shortcuts (T, R, X, P, Space...) must not
            # act on hidden panels, and those letters should reach the search box.
            for a in self._viewer_actions():
                a.setEnabled(not on)
            for host in self._extensions.values():
                host.library_shown(on)
        if changed and on:
            self.library_page.focus_list()
            self.statusBar().showMessage(tr('lib_status_hint'))
        elif changed:
            if was_on:
                self.statusBar().clearMessage()
            panel = self.viewer_grid.active_panel
            if panel is not None:
                panel.setFocus()
        self._tell_studies()

    # ── Viewer tabs ────────────────────────────────────────────
    def _new_session(self):
        session = _ViewerSession()
        session.sidebar.series_double_clicked.connect(self._on_series_double_click)
        session.sidebar.key_btn.clicked.connect(self._show_key_images)
        self._stack.addWidget(session.page)
        self._sessions.append(session)
        with QSignalBlocker(self._tabs):
            self._tabs.setTabData(self._tabs.addTab(tr('tab_viewer')), session)
        self._update_tab_strip()
        return session

    def _update_tab_strip(self):
        # Without the library there is nothing to switch between until a
        # second study is open.
        self._tab_strip.setVisible(self.library_page is not None or len(self._sessions) > 1)

    def _tab_index(self, target):
        """Index of the library tab ('library') or of a session's tab."""
        for i in range(self._tabs.count()):
            data = self._tabs.tabData(i)
            if data is target or (isinstance(target, str) and data == target):
                return i
        return -1

    def _select_tab(self, target):
        i = self._tab_index(target)
        if i >= 0 and i != self._tabs.currentIndex():
            with QSignalBlocker(self._tabs):
                self._tabs.setCurrentIndex(i)

    @staticmethod
    def _titles_of(target):
        """For the tab with this in its tabData."""
        if isinstance(target, _ViewerSession) and target.title:
            return (target.title, *target.short_titles)
        return (tr('tab_library' if target == 'library' else 'tab_viewer'),)

    def _refresh_tab(self, session):
        """Title, tooltip and close button of a session's tab."""
        i = self._tab_index(session)
        if i < 0:
            return
        self._tabs.setTabToolTip(i, session.tip)
        side = QTabBar.ButtonPosition.RightSide
        button = self._tabs.tabButton(i, side)
        if session.source is None:             # the empty tab cannot be closed
            if button is not None:
                self._tabs.setTabButton(i, side, None)
                button.deleteLater()
        elif button is None:
            button = QToolButton()
            button.setObjectName('tabClose')
            button.setText("✕")
            button.setAutoRaise(True)
            button.setFocusPolicy(Qt.FocusPolicy.NoFocus)
            button.clicked.connect(lambda _checked=False, s=session: self._close_session(s))
            self._tabs.setTabButton(i, side, button)
        if button is not None and session.source is not None:
            button.setToolTip(tr('tab_close_tip'))
        self._tabs.fit()

    def _name_session(self, session):
        """Tab title and tooltip from what was loaded into the session."""
        firsts = [pairs[0][1] for _label, pairs in session.series_list if pairs]
        if not firsts:
            return
        ds = firsts[0]
        patients = {(_tag(d, 'PatientID', ''), _tag(d, 'PatientName', '')) for d in firsts}
        pid = _tag(ds, 'PatientID', '')
        name = _person_name(_tag(ds, 'PatientName', '')) or pid or 'Anonymous'
        date = _fmt_date(_tag(ds, 'StudyDate', ''))
        mods = '/'.join(sorted({_tag(d, 'Modality', '') for d in firsts} - {''}))
        path = str(session.source) if os.path.exists(str(session.source)) else ''
        if len(patients) > 1:
            folder = os.path.basename(path.rstrip('/\\')) or name
            session.title, session.short_titles = tr('tab_patients').format(name=folder, n=len(patients)), ()
            head = session.title
        else:
            session.title = ' · '.join(x for x in (name, mods, date) if x)
            session.short_titles = ' · '.join(x for x in (name, mods) if x), name
            head = '  '.join(x for x in (name, pid) if x)
        n_images = sum(len(image_starts(pairs)) for _label, pairs in session.series_list)
        session.tip = '\n'.join(x for x in (
            head,
            '  '.join(x for x in (date, mods, '' if session.grid.hiding else
                                  _tag(ds, 'StudyDescription', '')) if x),
            f"{len(session.series_list)} series, {n_images} images",
            path) if x)
        self._refresh_tab(session)

    def _session_by_source(self, source):
        if not source:
            return None
        return next((s for s in self._sessions if s.source == source), None)

    def _tab_for_load(self, reuse=None):
        """The tab a load goes into: the one already showing that source, else
        the empty tab, else a new one.  None = the tab limit was reached and
        the user kept the open tabs."""
        if reuse is not None:
            return reuse
        empty = next((s for s in self._sessions if s.source is None), None)
        if empty is not None:
            return empty
        if not self._make_room_for_tab():
            return None
        session = self._new_session()
        session.inherit_view(self._session)
        return session

    def _make_room_for_tab(self):
        """Every open study keeps its headers and panels in memory, so the
        number of tabs is limited.  At the limit, offer to close the tab that
        was looked at longest ago."""
        loaded = [s for s in self._sessions if s.source is not None]
        if len(loaded) < _MAX_STUDY_TABS:
            return True
        oldest = min((s for s in loaded if s is not self._session),
                     key=lambda s: s.last_used, default=None)
        if oldest is None:
            return False
        answer = QMessageBox.question(
            self, tr('tab_limit_title'),
            tr('tab_limit_body').format(n=_MAX_STUDY_TABS, name=oldest.title))
        if answer != QMessageBox.StandardButton.Yes:
            return False
        self._close_session(oldest, force=True)
        return True

    def _activate_session(self, session):
        """Make a viewer tab the current one.  The page itself is switched by
        _show_library(False)."""
        session.last_used = time.monotonic()
        old = self._session
        if session is old:
            return
        self._session = session
        if old is not None:
            old.release_pixels()
        self._sync_session_ui()

    def _sync_session_ui(self):
        """Window-level state that follows the current tab."""
        self._update_page_label()
        if self._annotation_tool != 'none':
            cursor = Qt.CursorShape.CrossCursor
        elif self._pan_mode:
            cursor = Qt.CursorShape.OpenHandCursor
        else:
            cursor = Qt.CursorShape.ArrowCursor
        for p in self.viewer_grid.panels:
            p.setCursor(cursor)

    def _on_tab_changed(self, index):
        target = self._tabs.tabData(index)
        if isinstance(target, _ViewerSession):
            if self._loading and target is not self._session:
                # A load is filling the current tab: stay on it.
                on_library = (self.library_page is not None
                              and self._stack.currentWidget() is self.library_page)
                self._select_tab('library' if on_library else self._session)
                return
            self._activate_session(target)
            self._show_library(False)
        elif target == 'library':
            self._show_library(True)

    def _step_tab(self, step):
        n = self._tabs.count()
        if n > 1:
            self._tabs.setCurrentIndex((self._tabs.currentIndex() + step) % n)

    def _close_tab(self, index):
        target = self._tabs.tabData(index)
        if isinstance(target, _ViewerSession):
            self._close_session(target)

    def _close_current_tab(self):
        if self._stack.currentWidget() is self._session.page:
            self._close_session(self._session)

    def _close_all_sessions(self):
        for session in list(self._sessions):
            self._close_session(session)

    def _ask_close_tabs(self):
        """C: a small popup under the current tab -- close this study (C again,
        or Enter) or every open study (A).  It asks every time, even for a
        single tab: C is one key away from X."""
        session = self._session
        if (self._loading or session.source is None
                or self._stack.currentWidget() is not session.page):
            return
        n = sum(1 for s in self._sessions if s.source is not None)
        menu = _KeyMenu(self)
        menu.aboutToHide.connect(menu.deleteLater)
        one = menu.add_item(tr('tab_close_one'), Qt.Key.Key_C,
                            lambda: self._close_session(session))
        every = menu.add_item(tr('tab_close_every').format(n=n), Qt.Key.Key_A,
                              self._close_all_sessions)
        every.setEnabled(n > 1)
        menu.setActiveAction(one)                       # Enter closes this one
        if self._tab_strip.isVisible():
            at = self._tabs.mapToGlobal(self._tabs.tabRect(self._tab_index(session)).bottomLeft())
        else:
            at = session.page.mapToGlobal(QPoint(8, 8))
        menu.popup(at)

    def _close_session(self, session, force=False):
        """Close a study tab.  Closing the last one leaves an empty viewer tab
        (and goes back to the study list if there is one to go back to)."""
        if session not in self._sessions or session.source is None:
            return
        if self._loading and not force:
            return                             # a load is using the tabs
        session.study = None
        showing = self._stack.currentWidget() is session.page
        if session is self._session:
            i = self._sessions.index(session)
            if len(self._sessions) == 1:
                self._new_session()
            after, before = self._sessions[i + 1:], self._sessions[:i]
            self._session = after[0] if after else before[-1]    # the tab to the right, else left
            self._session.last_used = time.monotonic()
            self._sync_session_ui()
        if showing:
            self._show_library(self._session.source is None
                               and self.library_page is not None
                               and self.library_page.has_folders())
        with QSignalBlocker(self._tabs):
            self._tabs.removeTab(self._tab_index(session))
        self._sessions.remove(session)
        self._stack.removeWidget(session.page)
        session.dispose()
        on_library = (self.library_page is not None
                      and self._stack.currentWidget() is self.library_page)
        self._select_tab('library' if on_library else self._session)
        self._update_tab_strip()
        self._tell_studies()

    def _hides_diagnosis(self, source):
        return self.library_page is not None and self.library_page.hides_diagnosis(source)

    def _on_hiding_changed(self):
        for session in self._sessions:
            source, hides = session.source, self._hides_diagnosis(session.source)
            session.grid.hide_diagnosis(hides or session.grid.hiding and self.library_page.left_hidden(source))
            self._name_session(session)

    def _close_sources(self, sources, reading):
        """Close the tabs of studies whose files are about to be deleted (taken
        out of a collection): slices not read yet could not be shown any more.
        Adds the reads that are still under way to `reading`."""
        for session in [s for s in self._sessions if s.source in sources]:
            self._close_session(session)
        for key in sources:
            _header_cache.pop(key, None)
        reading.extend(f for f in _prefetch_reads.copy() if f.running())

    def _tab_menu(self, pos):
        i = self._tabs.tabAt(pos)
        target = self._tabs.tabData(i) if i >= 0 else None
        if not isinstance(target, _ViewerSession) or target.source is None:
            return
        menu = QMenu(self)
        a_close  = menu.addAction(tr('tab_close'))
        a_others = menu.addAction(tr('tab_close_others'))
        a_all    = menu.addAction(tr('tab_close_all'))
        a_others.setEnabled(len(self._sessions) > 1)
        chosen = menu.exec(self._tabs.mapToGlobal(pos))
        if chosen is a_close:
            self._close_session(target)
        elif chosen is a_others:
            for other in [x for x in self._sessions if x is not target]:
                self._close_session(other)
        elif chosen is a_all:
            self._close_all_sessions()

    def _viewer_actions(self):
        acts = []

        def walk(menu):
            for a in menu.actions():
                if a.menu() is not None:
                    walk(a.menu())
                elif not a.isSeparator():
                    acts.append(a)

        for m in self._viewer_menus:
            walk(m)
        acts += [a for a in self._all_tb_actions if not a.isSeparator()]
        added = {a for host in self._extensions.values() for a in host.actions}      # these see to it themselves
        return [a for a in dict.fromkeys(acts) if a not in self._always_actions and a not in added]

    def _open_from_library(self, paths, cache_key, series_uid):
        """A study chosen in the library: load its files, then bring the series
        that was double-clicked (if any) to the active panel."""
        if not self._load_candidates([Path(p) for p in paths], cache_key):
            self._show_library(True)
            return
        if series_uid:
            self._focus_series(series_uid)

    def _focus_series(self, series_uid):
        idx = next((i for i, (_label, pairs) in enumerate(self._series_list)
                    if pairs and str(getattr(pairs[0][1], 'SeriesInstanceUID', ''))
                    == series_uid), None)
        if idx is None:
            return
        panels = self.viewer_grid.panels
        if len(panels) > 1:
            ps = self._page_size()
            if idx // ps != self._series_page:
                self._series_page = idx // ps
                self._load_current_page()
            if idx % ps < len(panels):
                self.viewer_grid._activate(panels[idx % ps])
        elif len(self._series_list) > 1:
            self.viewer_grid.load_to_active(self._series_list[idx][1])
        self.sidebar.lw.setCurrentRow(idx)

    def start_library(self, show):
        """After launch: start on the study list when folders are registered
        (unless a path was given), and refresh the index in the background."""
        page = self.library_page
        if page is None:
            return
        if show and page.has_folders():
            self._show_library(True)
        if getattr(self, '_portable_skipped', False):
            self.statusBar().showMessage(tr('lib_msg_portable_failed'), 20000)
        QTimer.singleShot(1500, page.start)

    def _shutdown_library(self):
        if self.library_page is not None:
            self.marks.save()             # what could not be saved so far
            self.library_page.shutdown()

    def _auto_pick_layout(self, n_series):
        """The layout in which this many series are seen largest.  On an upright monitor
        two of them side by side have a quarter of the size that they have one above the
        other.  (By the window: the panels of a new tab have no size yet.)"""
        upright = self._stack.height() > self._stack.width() - self.sidebar.width()
        if n_series <= 1:  return '1x1'
        if n_series == 2:  return '2x1' if upright else '1x2'
        if n_series <= 4:  return '2x2'
        if n_series <= 6:  return '3x2' if upright else '2x3'
        return '3x3'

    def _activate_panel(self, panel):
        self.viewer_grid._activate(panel)

    def _on_series_double_click(self, idx):
        if 0 <= idx < len(self._series_list):
            self.viewer_grid.load_to_active(self._series_list[idx][1])
            self.sidebar.lw.setCurrentRow(idx)

    def _fill_grid_with_series(self):
        """?꾩옱 layout???⑤꼸 ?섎쭔???쒕━利덈? 梨꾩썙 ?ｌ쓬."""
        if not self._series_list:
            self.statusBar().showMessage(tr('status_need_folder'))
            return
        self._load_current_page()

    def _change_layout(self, mode):
        """紐⑤뱺 layout 蹂寃쎌쓽 ?⑥씪 吏꾩엯??
        - set_layout?쇰줈 洹몃━???ш뎄??(湲곗〈 ?쒕━利??먮룞 ?좎?)
        - ?덈줈 ?앷릿 鍮??⑤꼸? ?ъ씠?쒕컮??誘몄궗???쒕━利덈줈 梨꾩?
        """
        grid = self.viewer_grid
        grid.set_layout(mode)
        self._session.layout_chosen = True

        if not self._series_list:
            self._update_page_label()
            return

        def _first_path(s):
            """?쒕━利덉쓽 泥??뚯씪 寃쎈줈 諛섑솚 (?덉젙??留ㅼ묶 ??."""
            if not s:
                return None
            try:
                first = s[0]
                if isinstance(first, tuple) and len(first) >= 1:
                    return str(first[0])
            except Exception:
                pass
            return None

        # ?대? 梨꾩썙吏??⑤꼸 ??_series_list ?몃뜳??留ㅼ묶 (file path 湲곗?)
        used_idx = set()
        for p in grid.panels:
            p_path = _first_path(p.series)
            if p_path is None:
                continue
            for i, (_, s) in enumerate(self._series_list):
                if _first_path(s) == p_path:
                    used_idx.add(i)
                    break

        # 鍮??⑤꼸??誘몄궗???쒕━利덈줈 ?쒖꽌?濡?梨꾩?
        next_i = 0
        for p in grid.panels:
            if p.series:
                continue
            while next_i < len(self._series_list) and next_i in used_idx:
                next_i += 1
            if next_i >= len(self._series_list):
                break
            p.load_series(self._series_list[next_i][1])
            used_idx.add(next_i)
            next_i += 1

        # ?섏씠吏 ?몃뜳?ㅻ? ??layout??留욎떠 媛깆떊 ??泥??⑤꼸 ?꾩튂 湲곗?
        first = grid.panels[0] if grid.panels else None
        first_path = _first_path(first.series) if first else None
        if first_path is not None:
            for i, (_, s) in enumerate(self._series_list):
                if _first_path(s) == first_path:
                    self._series_page = i // self._page_size()
                    break
        self._update_page_label()
        self.statusBar().showMessage(tr('status_layout').format(
            mode=mode, shown=len(used_idx), total=len(self._series_list)))

    def _toggle_play(self):
        """S: play or stop the clip of the active panel, and those of the panels
        it is synchronised with."""
        active, sync = self.viewer_grid.active_panel, self.sync_manager
        panels = [active] if active is not None else []
        if sync.is_active and active in sync._sync_set:
            panels += [p for p in self.viewer_grid.panels if p in sync._sync_set and p is not active]
        if any(p.player.on for p in panels):
            for p in panels:
                p.player.stop()
        elif not any([p.player.start() for p in panels]):
            self.statusBar().showMessage(tr('status_no_clip'), 5000)

    def _toggle_cross_link(self):
        new_state = not self.viewer_grid.cross_link_state()
        self.viewer_grid.set_cross_link(new_state)
        if new_state:
            self.statusBar().showMessage(tr('status_cross_on'))
        else:
            self.statusBar().showMessage(tr('status_cross_off'))

    def _toggle_tags(self):
        self.viewer_grid.toggle_tags_all()
        show_tags, show_annotations = self.viewer_grid.overlay_state()
        if show_tags and show_annotations:
            msg = "Overlay: DICOM headers + annotations"
        elif show_annotations:
            msg = "Overlay: DICOM headers hidden, annotations visible"
        else:
            msg = "Overlay: DICOM headers and annotations hidden"
        self.statusBar().showMessage(msg)

    def _show_shortcuts(self):
        """?꾩껜 ?⑥텞??/ 留덉슦??議곗옉 媛?대뱶"""
        lang = LocaleManager.instance().lang()
        html = _SHORTCUTS_HTML.get(lang, _SHORTCUTS_HTML['ko'])

        dlg = QDialog(self)
        dlg.setWindowTitle("Keyboard & Mouse Shortcuts")
        dlg.setWindowFlags(dlg.windowFlags() & ~Qt.WindowType.WindowContextHelpButtonHint)

        screen = self.screen() or QApplication.primaryScreen()
        if screen:
            sg = screen.availableGeometry()
            dlg.resize(min(int(sg.width() * 0.82), 1400),
                       min(int(sg.height() * 0.88), 1000))
        else:
            dlg.resize(1100, 800)

        layout = QVBoxLayout(dlg)
        layout.setContentsMargins(12, 12, 12, 8)

        browser = QTextBrowser()
        browser.setOpenExternalLinks(False)
        browser.setHtml(html)
        browser.setStyleSheet(
            "QTextBrowser { background:#1e1e1e; color:#ddd; "
            "font-size:13px; border:1px solid #444; }"
        )
        layout.addWidget(browser)

        btns = QDialogButtonBox(QDialogButtonBox.StandardButton.Ok)
        btns.accepted.connect(dlg.accept)
        layout.addWidget(btns)

        dlg.exec()

    def _show_about(self):
        """Show application information."""
        QMessageBox.about(
            self,
            "About",
            "<h2>Hwang Viewer for Radiologic Presentation</h2>"
            f"<p><b>v{APP_VERSION}</b></p>"
            f"<p>{tr('about_desc')}</p>"
            "<p>© 2026 Sungil Hwang<br>"
            "Department of Radiology<br>"
            "Seoul National University Bundang Hospital</p>"
            "<p><b>License:</b> Apache License 2.0<br>"
            "Use, modify, and distribute with license notice; no warranty.<br>"
            "See the LICENSE file for full terms.</p>"
            "<p style='color:#888;'>Built with Python, PyQt6, and pydicom</p>"
        )

    def _toggle_panel_zoom(self):
        """Toggle active panel between 1x1 zoom and previous multi-panel layout."""
        if self.viewer_grid._mode == '1x1':
            # 1횞1 ??吏곸쟾 multi ?덉씠?꾩썐 蹂듭썝
            if self.viewer_grid.restore_multi_state():
                mode = self.viewer_grid._mode
                self.statusBar().showMessage(tr('status_restore_mode').format(mode=mode))
            else:
                self._load_current_page()
                self.statusBar().showMessage(tr('status_restore_multi'))
        else:
            # multi ??1횞1: ?꾩옱 ?곹깭 ??????쒖꽦 ?⑤꼸 ?뺣?
            active = self.viewer_grid.active_panel
            if active and active.series:
                self.viewer_grid.save_multi_state()        # ???곹깭 ???
                state = (active.series[:], active.idx, active.wl, active.ww, active.zoom,
                         active.initial_wl, active.initial_ww, active.keys,
                         active.player.on)
                self.viewer_grid.set_layout('1x1')
                self.viewer_grid.panels[0].adopt(*state)
                self.statusBar().showMessage(tr('status_zoom_1x1'))

    def _reset_active(self):
        """?쒖꽦 ?⑤꼸??W/L留?由ъ뀑. zoom怨?pan? ?좎? (Reset Position???곕줈 ?대떦)."""
        p = self.viewer_grid.active_panel
        if p and p.series:
            if p.initial_wl is not None and p.initial_ww is not None:
                p.wl = p.initial_wl
                p.ww = p.initial_ww
            else:
                p._auto_wl()
            p._render()
            if p.sync_manager and p.sync_manager.is_active:
                p.sync_manager.broadcast_wl(p, p.wl, p.ww)
            self.statusBar().showMessage(tr('status_wl_reset'))

    # ?? Panning 紐⑤뱶 (P) ?????????????????????????????????????
    def _set_annotation_tool(self, tool):
        if tool == self._annotation_tool:
            tool = 'none'
        self._annotation_tool = tool
        for name, action in self._annotation_actions.items():
            action.blockSignals(True)
            action.setChecked(name == tool)
            action.blockSignals(False)
        for p in self.viewer_grid.panels:
            p.stop_drawing()
        if tool != 'none':
            self._pan_mode = False
            for p in self.viewer_grid.panels:
                p.setCursor(Qt.CursorShape.CrossCursor)
                if not p.show_annotations:            # nobody can draw unseen
                    p.set_overlay_visibility(p.show_tags, True)
            self.statusBar().showMessage(
                tr('mark_outline') if tool == 'polygon' else f"Annotation: {tool}")
        else:
            for p in self.viewer_grid.panels:
                p.setCursor(Qt.CursorShape.ArrowCursor)
            self.statusBar().showMessage("Annotation off")

    # ── Annotations and key images ────────────────────────────
    def _study_of(self, image):
        """UID of the study a (path, header) belongs to: of files without one,
        that under which the library lists them."""
        path, ds = image
        uid = str(ds.get('StudyInstanceUID') or '').strip()
        if uid or self.library_page is None:
            return uid
        try:
            return self.library_page._library.study_at(path)
        except sqlite3.Error:
            return ''

    def _on_marks_changed(self):
        for p in self.viewer_grid.panels:
            p.update()
        for session in self._sessions:
            self._offer_key_images(session)

    def _on_marks_edited(self, studies):
        if self.library_page is not None:
            self.library_page.marks_edited(studies)

    def _reload_marks(self):
        self.marks.reload([image for session in self._sessions for image in session.images()])

    def _offer_key_images(self, session):
        session.sidebar.set_key_images(len(self.marks.key_images(session.images())))

    def _undo_annotation(self):
        """In this tab: what has changed in another one would not be seen."""
        for p in self.viewer_grid.panels:
            if p.is_outlining():
                p.undo_corner()
                return
        at = self.marks.undo(self._session.images())
        text = tr('mark_no_undo' if at is None else 'mark_undone')
        for _label, pairs in self._series_list if at is not None else ():
            n = next((n for n, image in enumerate(pairs) if self.marks.key(image) == at), None)
            if n is not None:                        # it may not be the one on the screen
                number = pairs[n][1].get('SeriesNumber')
                text += f"  (Series #{number}, Img {n + 1} / {len(pairs)})"
                break
        self.statusBar().showMessage(text, 6000)

    def _clear_active_annotations(self):
        p = self.viewer_grid.active_panel
        if p is not None:
            p.stop_drawing()
            self._clear_annotations(p.series)

    def _clear_all_annotations(self):
        for p in self.viewer_grid.panels:
            p.stop_drawing()
        self._clear_annotations(self._session.images())

    def _clear_annotations(self, images):
        """Those on these images, key images stay what they are."""
        keys = dict.fromkeys(self.marks.key(image) for image in images)
        covered = self.viewer_grid.panels[0].covered
        found = [m for key in keys if key for m in self.marks.on(key) if m['type'] != 'key'
                 and (covered is None or m['id'] in covered)]          # not what a hidden diagnosis hides
        if len(found) > 1 and QMessageBox.question(
                self, tr('mark_clear_title'), tr('mark_clear_ask').format(n=len(found)),
                QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.Cancel,
                QMessageBox.StandardButton.Cancel) != QMessageBox.StandardButton.Yes:
            return
        self.marks.put([hvm.deleted(m) for m in found])
        self.statusBar().showMessage(
            tr('mark_cleared').format(n=len(found)) if found else tr('mark_none'), 6000)

    def _toggle_key_image(self):
        p = self.viewer_grid.active_panel
        if p is None or not p.series:
            return
        p.player.stop()
        on = self.marks.toggle_key(p.series[p.idx], (p.wl, p.ww))
        self.statusBar().showMessage(tr('key_on' if on else 'key_off'), 4000)

    def _show_key_images(self):
        """Only the key images of the study in the active panel, or the series
        that the one on screen is from again."""
        p = self.viewer_grid.active_panel
        if p is None:
            return
        now = image_key(p.series[p.idx]) if p.series else None
        if p.keys:
            for _label, pairs in self._series_list:
                i = next((i for i, image in enumerate(pairs) if image_key(image) == now), None)
                if i is not None:
                    before = p.keys
                    p.load_series(pairs, start_idx=i)
                    if before['series'] and image_key(before['series'][0]) == image_key(pairs[0]):
                        p.look_as(before)
                    break
            self.statusBar().showMessage(tr('key_back'), 4000)
            return
        images = self.marks.key_images(self._session.images())
        if not images:
            self.statusBar().showMessage(tr('key_none'), 8000)
            return
        p.load_series(images, keys=p.view(), start_idx=next(
            (i for i, image in enumerate(images) if image_key(image) == now), 0))
        p.setFocus()
        self.statusBar().showMessage(tr('key_shown').format(n=len(images)), 8000)

    def _save_measurements(self):
        """What was measured in the study of this tab, as a table."""
        rows = []
        for _label, pairs in self._series_list:
            seen = set()                            # (the same image may be there twice)
            for image in pairs:
                key = self.marks.key(image)
                if key and key not in seen:
                    seen.add(key)
                    rows += [(m, image[1]) for m in self.marks.on(key)
                             if m['type'] in hvm.MEASURED and 'value' in m]
        self.library_page.measured_dialog(self._session.source, rows)

    def _toggle_pan_mode(self):
        if self._annotation_tool != 'none':
            self._set_annotation_tool('none')
        self._pan_mode = not self._pan_mode
        cursor = (Qt.CursorShape.OpenHandCursor if self._pan_mode
                  else Qt.CursorShape.ArrowCursor)
        for p in self.viewer_grid.panels:
            p.setCursor(cursor)
        if self._pan_mode:
            self.statusBar().showMessage(tr('status_panning_on'))
        else:
            self.statusBar().showMessage(tr('status_panning_off'))

    # ?? 罹≪쿂 ?????????????????????????????????????????????????
    def copy_active(self):
        pix = self.viewer_grid.grab_active()
        if pix:
            QApplication.clipboard().setPixmap(pix)
            self.statusBar().showMessage(tr('status_copy_image'))

    def copy_all(self):
        pix = self.viewer_grid.grab_all()
        if pix:
            QApplication.clipboard().setPixmap(pix)
            self.statusBar().showMessage(tr('status_copy_screen'))

    def copy_area(self):
        """?ъ슜?먭? viewer_grid ?꾩뿉 ?ш컖?뺤쓣 洹몃젮??洹??곸뿭留?罹≪쿂."""
        def on_pixmap(cropped):
            if cropped:
                QApplication.clipboard().setPixmap(cropped)
                self.statusBar().showMessage(
                    tr('status_area_done').format(w=cropped.width(), h=cropped.height())
                )

        self._select_area_pixmap(on_pixmap)

    # ?? ?⑤꼸 ?대?吏 ?대룞 (PPT 罹≪쿂????媛?議곗젅 + ?ㅻ쾭?? ????
    def _select_area_pixmap(self, on_pixmap):
        active = self.viewer_grid.active_panel
        was_active = False
        if active and active._active:
            was_active = True
            active._active = False
            active.update()

        crosshair_backup = []
        for p in self.viewer_grid.panels:
            p._clip_bar.capture(True)
            crosshair_backup.append((p, p._crosshair))
            if p._crosshair is not None:
                p._crosshair = None
                if p._raw_pix:
                    p._make_display()
        QApplication.processEvents()

        def on_done(rect):
            try:
                if rect is None or rect.width() < 4 or rect.height() < 4:
                    self.statusBar().showMessage(tr('status_area_cancel'))
                    return
                if active is not None:
                    active.repaint()
                for p, _ch in crosshair_backup:
                    p.repaint()
                QApplication.processEvents()

                on_pixmap(self.viewer_grid.grab().copy(sel.in_picture(rect)))
            finally:
                if was_active and active:
                    active._active = True
                    active.update()
                for p, ch in crosshair_backup:
                    p._clip_bar.capture(False)
                    if ch is not None:
                        p._crosshair = ch
                        if p._raw_pix:
                            p._make_display()

        sel = _AreaSelector(self.viewer_grid, on_done)
        sel.show()
        sel.raise_()
        sel.setFocus()

    def _adjust_image_offset_delta(self, dx, dy):
        """Shift+?쒕옒洹몄뿉???몄텧 ???대?吏 offset??(dx, dy) ?뷀븯湲?"""
        ox, oy = self.viewer_grid.adjust_image_offset_by(dx, dy)
        self.statusBar().showMessage(
            tr('status_img_offset_drag').format(ox=f"{ox:+d}", oy=f"{oy:+d}"), 3000
        )

    def set_image_offset_dialog(self):
        """View 硫붾돱?먯꽌 ?몄텧 ???대?吏 offset ?섎룞 ?낅젰 (?ㅻⅨ ?섏옄?먯꽌??媛숈? 媛??ъ궗??."""
        ox, oy = self.viewer_grid.image_offset()
        x, ok = QInputDialog.getInt(
            self, tr('dlg_offset_x_title'), tr('dlg_offset_x_label'),
            ox, -2000, 2000, 5
        )
        if not ok:
            return
        y, ok = QInputDialog.getInt(
            self, tr('dlg_offset_y_title'), tr('dlg_offset_y_label'),
            oy, -2000, 2000, 5
        )
        if not ok:
            return
        nx, ny = self.viewer_grid.set_image_offset(x, y)
        self.statusBar().showMessage(tr('status_img_offset_set').format(nx=f"{nx:+d}", ny=f"{ny:+d}"))

    def reset_image_offset(self):
        """紐⑤뱺 ?꾩튂 愿???곹깭 由ъ뀑: 媛? ?⑤꼸 ?대룞, 紐⑤뱺 ?⑤꼸??zoom + pan + W/L."""
        self.viewer_grid.reset_image_offset()
        for p in self.viewer_grid.panels:
            if p.series:
                p.zoom = 1.0
                if p.initial_wl is not None and p.initial_ww is not None:
                    p.wl = p.initial_wl
                    p.ww = p.initial_ww
                else:
                    p._auto_wl()
                p._pan_offset_x = 0
                p._pan_offset_y = 0
                p._render()
            else:
                p._pan_offset_x = 0
                p._pan_offset_y = 0
                p.update()
        self.statusBar().showMessage(tr('status_position_reset'))

    def _save_picture(self, pix, path):
        """In the format that the name ends with.  A file that has this name is
        only replaced by a whole picture, and nothing is called saved that is not."""
        self.statusBar().clearMessage()                # of the one before
        kind = os.path.splitext(path)[1][1:].lower()
        if kind.encode() not in [bytes(k) for k in QImageWriter.supportedImageFormats()]:
            QMessageBox.warning(self, tr('dlg_error_title'), tr('save_bad_kind').format(
                name=os.path.basename(path)))
            return
        out = QSaveFile(path)
        if (out.open(QSaveFile.OpenModeFlag.WriteOnly) and pix.save(out, kind) and out.commit()):
            self.statusBar().showMessage(tr('status_saved').format(path=path))
        else:
            error = out.errorString()
            out.cancelWriting()
            QMessageBox.warning(self, tr('dlg_error_title'),
                                tr('save_failed').format(path=path, error=error))

    def save_active(self):
        path, _ = QFileDialog.getSaveFileName(
            self, "Save Screenshot", "capture",
            "PNG (*.png);;JPEG (*.jpg);;BMP (*.bmp)"
        )
        if path:
            pix = self.viewer_grid.grab_active()
            if pix:
                self._save_picture(pix, path)

    def save_all(self):
        path, _ = QFileDialog.getSaveFileName(
            self, "Save All Panels", "capture_all",
            "PNG (*.png);;JPEG (*.jpg);;BMP (*.bmp)"
        )
        if path:
            pix = self.viewer_grid.grab_all()
            if pix:
                self._save_picture(pix, path)

    def save_area(self):
        def on_pixmap(pix):
            if not pix:
                return
            path, _ = QFileDialog.getSaveFileName(
                self, "Save Area", "capture_area",
                "PNG (*.png);;JPEG (*.jpg);;BMP (*.bmp)"
            )
            if path:
                self._save_picture(pix, path)

        self._select_area_pixmap(on_pixmap)

    # ?? ?쒕옒洹??쒕∼ ??????????????????????????????????????????
    def dragEnterEvent(self, event):
        if event.mimeData().hasUrls():
            _ensure_pool_warm()      # workers start before the drop lands
            event.accept()
        else:
            event.ignore()

    def dropEvent(self, event):
        self._open_dropped([u.toLocalFile() for u in event.mimeData().urls()])

    def _open_dropped(self, paths):
        """Dropped items: several folders open as one tab each, anything else
        opens the first item (as before there were tabs)."""
        paths = [p for p in paths if p]
        folders = [p for p in paths if os.path.isdir(p)]
        for path in (folders[:_MAX_STUDY_TABS] if len(folders) > 1 else paths[:1]):
            if not self._load_path(path):
                break


# ?????????????????????????????????????????????????????????????
#  吏꾩엯??
# ?????????????????????????????????????????????????????????????
def main():
    missing = []
    if not PYQT_OK:
        missing.append("pyqt6")
    if not PYDICOM_OK:
        missing.append("pydicom")
    if missing:
        print(f"ERROR: pip install {' '.join(missing)} numpy pylibjpeg")
        sys.exit(1)

    _install_crash_logging()

    app = QApplication(sys.argv)
    app.setApplicationName("Hwang Viewer for Radiologic Presentation")
    app.setStyle("Fusion")
    button_texts = _ButtonTexts(app)
    app.installTranslator(button_texts)

    pal = QPalette()
    pal.setColor(QPalette.ColorRole.Window,          QColor(30,  30,  30))
    pal.setColor(QPalette.ColorRole.WindowText,      QColor(210, 210, 210))
    pal.setColor(QPalette.ColorRole.Base,            QColor(18,  18,  18))
    pal.setColor(QPalette.ColorRole.AlternateBase,   QColor(40,  40,  40))
    pal.setColor(QPalette.ColorRole.Text,            QColor(210, 210, 210))
    pal.setColor(QPalette.ColorRole.Button,          QColor(50,  50,  50))
    pal.setColor(QPalette.ColorRole.ButtonText,      QColor(210, 210, 210))
    pal.setColor(QPalette.ColorRole.Highlight,       QColor(0,   100, 200))
    pal.setColor(QPalette.ColorRole.HighlightedText, QColor(255, 255, 255))
    app.setPalette(pal)

    win = DicomViewer()
    win.show()

    global _on_error_logged
    _on_error_logged = lambda path: win.statusBar().showMessage(
        tr('status_error_logged').format(path=path), 15000)

    # Start the header/thumbnail workers once the window is up.
    QTimer.singleShot(500, _ensure_pool_warm)

    # A folder/file given on the command line: dropped onto HwangViewer.exe in
    # Explorer, "Send to", or a shortcut with an argument.
    start_path = next((a for a in sys.argv[1:] if os.path.exists(a)), None)
    if start_path:
        QTimer.singleShot(0, lambda: win._load_path(start_path))
    win.start_library(show=not start_path)
    app.aboutToQuit.connect(win.drop_extensions)
    app.aboutToQuit.connect(win._shutdown_library)    # stop indexing before the workers go
    app.aboutToQuit.connect(_shutdown_pools)
    sys.exit(app.exec())


def _shutdown_pools():
    _discard_pool()
    if _PREFETCH_POOL is not None:
        _PREFETCH_POOL.shutdown(wait=False, cancel_futures=True)


if __name__ == "__main__":
    multiprocessing.freeze_support()  # also called near the top, before PyQt6 is imported
    main()

