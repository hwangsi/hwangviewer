"""DICOM file helpers shared by the viewer and the study library.

Everything here is top-level and Qt-free: the read functions run inside
ProcessPoolExecutor workers (they must be picklable, and a worker that never
imports Qt starts faster and uses less memory) and inside the prefetch and
indexing threads.
"""

import contextlib
import ctypes
import filecmp
import functools
import itertools
import math
import multiprocessing
import os
import re
import struct
import sys
import threading
from datetime import datetime
from pathlib import Path

import numpy as np

try:
    import pydicom
    PYDICOM_OK = True
except ImportError:
    pydicom = None
    PYDICOM_OK = False


# ─────────────────────────────────────────────────────────────
#  Worker processes
# ─────────────────────────────────────────────────────────────
def full_speed():
    """Ask Windows not to slow this process down while another window is in front.

    It does so to save power, the more on battery and when the window cannot be
    seen: a copy or a scan that was left to itself then takes several times as
    long.  When there is nothing to do this costs nothing."""
    if sys.platform != 'win32':
        return
    with contextlib.suppress(Exception):
        kernel = ctypes.WinDLL('kernel32')
        kernel.GetCurrentProcess.restype = ctypes.c_void_p
        kernel.SetProcessInformation.argtypes = [
            ctypes.c_void_p, ctypes.c_int, ctypes.c_void_p, ctypes.c_uint32]
        # EXECUTION_SPEED | IGNORE_TIMER_RESOLUTION, which Windows 10 does not know.
        # In one call: a second one takes back what the first has asked for.
        for what in (0x5, 0x1):
            state = (ctypes.c_uint32 * 3)(1, what, 0)      # version, what this is about, off
            if kernel.SetProcessInformation(kernel.GetCurrentProcess(), 4,     # ProcessPowerThrottling
                                            state, ctypes.sizeof(state)):
                break


@contextlib.contextmanager
def staying_awake():
    """The PC does not go to sleep for want of keys and mouse while this lasts.
    For the thread that calls it; the screen may go dark."""
    def ask(state):
        if sys.platform == 'win32':
            with contextlib.suppress(Exception):
                ctypes.WinDLL('kernel32').SetThreadExecutionState(ctypes.c_uint32(state))
    ask(0x80000001)                     # ES_CONTINUOUS | ES_SYSTEM_REQUIRED
    try:
        yield
    finally:
        ask(0x80000000)


def _end_with_parent():
    """Initializer of the workers: end when the program has ended.

    A program that is ended by force (task manager, crash) cannot send its
    workers home.  They would wait for work for ever, and with them the EXE
    would stay locked and its unpacked copy in Temp."""
    parent = multiprocessing.parent_process()
    if parent is None:
        return
    full_speed()

    def wait():
        parent.join()
        os._exit(1)          # also in the middle of a file: nobody is left to tell
    threading.Thread(target=wait, name="parent-watch", daemon=True).start()


# ─────────────────────────────────────────────────────────────
#  File reading
# ─────────────────────────────────────────────────────────────
_MEDIA_STORAGE_DIRECTORY = '1.2.840.10008.1.3.10'   # DICOMDIR SOP Class


def _is_image_header(ds):
    """True for a real DICOM image header.

    dcmread(force=True) "succeeds" on almost any file, so without this check the
    viewer.exe / *.dll / autorun.inf / html files that PACS CDs and USB exports
    ship with end up as a bogus 'unknown' series.  DICOMDIR is rejected too.
    """
    sop = str(getattr(ds, 'SOPClassUID', '') or '')
    if not sop:
        meta = getattr(ds, 'file_meta', None)
        if meta is not None:
            sop = str(getattr(meta, 'MediaStorageSOPClassUID', '') or '')
    if sop == _MEDIA_STORAGE_DIRECTORY:
        return False
    if getattr(ds, 'SeriesInstanceUID', None):
        return True
    return 'Rows' in ds and 'Columns' in ds


def stamp_of(path):
    """What tells a file from another one that is put in its place, or written over it: (size, times).
    Its size and time alone do not.  Many programs keep the time of what they copy, and some give all
    files the same one.  But when it was last changed in any way is not up to them.  (Copying on Windows
    takes it along: it can be of long ago, and the same again once the first file is back.)"""
    if sys.platform == 'win32':
        with contextlib.suppress(OSError):          # (a drive that cannot say, or no such file)
            return _stamp_on_windows(str(path))
    there = os.stat(path)
    return there.st_size, there.st_mtime_ns, 0 if sys.platform == 'win32' else there.st_ctime_ns


@functools.lru_cache(1)
def _files_of_windows():
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateFileW.restype = ctypes.c_void_p
    return kernel


def _stamp_on_windows(path):
    """os.stat does not tell there when a file was changed: what it has for that is when it was made,
    and that stays as it was when another one is written over it."""
    kernel = _files_of_windows()
    file = ctypes.c_void_p(kernel.CreateFileW(      # only to ask about it; whoever has it open can go on
        ctypes.c_wchar_p(path), 0x80, 7, None, 3, 0x02000000, None))
    if file.value in (None, ctypes.c_void_p(-1).value):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        times, sizes = (ctypes.c_int64 * 5)(), (ctypes.c_int64 * 3)()       # FILE_BASIC_INFO, FILE_STANDARD_INFO
        for what, answer in enumerate((times, sizes)):
            if not kernel.GetFileInformationByHandleEx(file, what, answer, ctypes.sizeof(answer)):
                raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel.CloseHandle(file)
    return sizes[1], times[2], times[0], _since_1970(times[3])      # the end; written, made, changed


def _since_1970(time):
    """A time of Windows in ns, as in os.stat; 0 for none."""
    return time and (time - 116444736000000000) * 100


def changes_in(folder):
    """{name: the last number of stamp_of()} of the files in a folder, on Windows: os.scandir does not
    tell there, and to ask for each file takes ten times as long.  Without those of which the drive
    does not know; OSError if it cannot say anything."""
    kernel, found = _files_of_windows(), {}
    handle = ctypes.c_void_p(kernel.CreateFileW(    # to list it, whatever others do with it
        ctypes.c_wchar_p(os.path.abspath(folder)), 0x1, 7, None, 3, 0x02000000, None))
    if handle.value in (None, ctypes.c_void_p(-1).value):
        raise ctypes.WinError(ctypes.get_last_error())
    try:
        buffer = (ctypes.c_int64 * 8192)()          # (64 KB: more is not possible over a network)
        while kernel.GetFileInformationByHandleEx(handle, 14, buffer, ctypes.sizeof(buffer)):   # FileFullDirectoryInfo
            data, at, step = bytes(buffer), 0, 1
            while step:
                step, _index, _made, _read, _written, changed, _end, _room, kind, length = struct.unpack_from(
                    '<LL6qLL', data, at)
                if changed > 0 and not kind & 0x410:        # neither a folder nor a link, which is not what it leads to
                    found[data[at + 68:at + 68 + length].decode('utf-16-le', 'surrogatepass')] = _since_1970(changed)
                at += step
        if ctypes.get_last_error() != 18:           # ERROR_NO_MORE_FILES
            raise ctypes.WinError(ctypes.get_last_error())
    finally:
        kernel.CloseHandle(handle)
    return found


def _without_damage(ds):
    """Take out what is of a kind that there is not: to ask for such an element is an
    error, each time, and one damaged file would keep a whole folder from opening."""
    from pydicom.values import converters
    for tag in [tag for tag, e in ds.items() if e.VR is not None and e.VR not in converters]:
        del ds[tag]


def _read_dicom_header(path_str: str):
    """Header-only read of one file -> (path_str, ds) or None."""
    try:
        with open(path_str, 'rb') as f:
            ds = pydicom.dcmread(f, stop_before_pixels=True, force=True)
            _without_damage(ds)
            if not _is_image_header(ds):
                return None
            if frame_count(ds) > 1 or is_video(ds):
                ds.pixels_at = f.tell()           # to read single frames from: see _read_frame
                if is_video(ds):
                    ds.film = _about_film(path_str, ds, f.seek(0, os.SEEK_END))
        _ = str(getattr(ds, 'SeriesInstanceUID', None) or '')
        return (path_str, ds)
    except Exception:
        return None


def _read_dicom_headers(path_strs):
    """Batch of header reads -> (n_attempted, [(path_str, ds), ...]).

    One task per batch instead of per file keeps the inter-process round trips
    (expensive on Windows) low."""
    out = []
    for s in path_strs:
        r = _read_dicom_header(s)
        if r:
            out.append(r)
    return len(path_strs), out


def is_lost(path_str):
    """Whether a file of which _read_dicom_header made nothing was to have been an image:
    it is damaged or cannot be read, not one of those that are no DICOM at all."""
    try:
        with open(path_str, 'rb') as f:
            if f.read(132)[128:] != b'DICM' and not path_str.lower().endswith('.dcm'):
                return False
            f.seek(0)
            ds = pydicom.dcmread(f, stop_before_pixels=True, force=True, specific_tags=['SOPClassUID'])
        kinds = ds.get('SOPClassUID'), ds.file_meta.get('MediaStorageSOPClassUID')
        return _MEDIA_STORAGE_DIRECTORY not in map(str, kinds)
    except Exception:
        return True


def _number(value):
    """A tag's value as a finite float, or None."""
    try:
        x = float(value)
        return x if math.isfinite(x) else None
    except (TypeError, ValueError):
        return None


def _transfer_syntax(ds):
    return pydicom.uid.UID(str(getattr(ds.file_meta, 'TransferSyntaxUID', '') or '1.2.840.10008.1.2'))


def frame_count(ds):
    return max(1, int(_number(ds.get('NumberOfFrames')) or 1)) if 'NumberOfFrames' in ds else 1


_PIXELS_AT = re.compile(rb'\xe0\x7f\x10\0(?:O[BW]\0\0)?(.{4})', re.DOTALL)


def _ends_with_its_pixels(f):
    """Whether that can be seen without reading the header, which takes much longer:
    as long as copying some files.  Nearly all files are like this."""
    size = f.seek(0, os.SEEK_END)
    f.seek(max(0, size - 8))
    is_marked = f.read(8) == b'\xfe\xff\xdd\xe0\0\0\0\0'          # as the end of compressed ones is
    f.seek(0)
    for m in _PIXELS_AT.finditer(f.read(1 << 17)):
        length = int.from_bytes(m[1], 'little')
        if is_marked if length == 0xFFFFFFFF else m.end() + length == size:
            return True
    return False


def is_cut_short(f):
    """Whether an image file, open at its beginning, lacks its end: by the lengths that it
    gives itself, its pixels are not all there.  Of the pixels only those are read.
    Not said when it cannot be told, nor of files that are odd in another way."""
    if _ends_with_its_pixels(f):
        return False
    f.seek(0)
    try:
        return _lacks_its_end(f)
    except MemoryError:
        raise
    except OSError as exc:
        if exc.errno is not None:
            raise
        return True                      # pydicom's own: it ends in the middle of a sequence
    except Exception:                    # a header that pydicom cannot read
        return False


def _lacks_its_end(f):
    ds = pydicom.dcmread(f, stop_before_pixels=True, force=True, specific_tags=[
        'SOPClassUID', 'NumberOfFrames', 'Rows', 'PixelDataProviderURL'])
    syntax, at = _transfer_syntax(ds), f.tell()
    size = f.seek(0, os.SEEK_END)
    if syntax == '1.2.840.10008.1.2.1.99':                       # deflated: `at` is not in the file
        return False
    if at >= size:                       # ended before its pixels, if it was to have any
        sop = str(ds.get('SOPClassUID') or '')
        name = pydicom.uid.UID(sop).name                         # (of a private one: itself)
        return 'PixelDataProviderURL' not in ds and ('Image Storage' in name or 'Rows' in ds and (
            not sop or name != sop and 'Spectroscopy' not in name))
    order = '<' if ds.original_encoding[1] else '>'
    f.seek(at)
    start = f.read(8)                    # (some files have their elements in another way than they say)
    head = 12 if start[4:6] in (b'OB', b'OW', b'OF', b'OD', b'UN') else 8
    start += f.read(head - 8)
    if start[:2] != struct.pack(order + 'H', 0x7FE0):
        return False
    length, at = struct.unpack(order + 'L', start[-4:])[0], at + head
    if length != 0xFFFFFFFF:
        return at + length > size
    items = 0                            # compressed: a table, then a piece or more for each frame
    while True:
        f.seek(at)
        item = f.read(8)
        if len(item) == 8 and item[:4] == b'\xfe\xff\x00\xe0':
            at += 8 + struct.unpack('<L', item[4:])[0]
            items += 1
            if at <= size:
                continue
        elif not 0 < len(item) < 8:      # the mark for the end, which some files do without
            return items <= (1 if is_video(ds) else frame_count(ds))
        return True


_FILM = re.compile(r'1\.2\.840\.10008\.1\.2\.4\.10\d')


def is_video(ds):
    """MPEG-2, H.264 or H.265 inside a DICOM file: that is for hv_video, not for pydicom."""
    return _FILM.match(_transfer_syntax(ds)) is not None


_FILM_READ_WHOLE = 200 << 20


def _about_film(path_str, ds, size):
    """(frames, frames a second or None, rows, columns).  What the film itself says goes before the
    header (PS3.5, 8.2.5).  To count them all of it is read, though not decoded: of a large one the
    number in the header is believed."""
    import hv_video
    try:
        n, *rest = hv_video.look_at(path_str, _pixel_source(ds), size <= _FILM_READ_WHOLE or 'NumberOfFrames' not in ds)
        return (frame_count(ds) if n is None else n), *rest
    except Exception:
        return 0, None, 0, 0
    finally:
        _close_films_of_a_worker()


def _close_films_of_a_worker():
    """There may be many workers, and none of them knows what it will be asked for next."""
    if 'hv_video' in sys.modules and multiprocessing.parent_process() is not None:
        sys.modules['hv_video'].close_films()


def is_slow(ds):
    """Compressed in a way that takes long to decode, during which no other
    thread gets a turn: neither uncompressed nor the JPEG that hv_jpeg does.  (Nor a film:
    the frames of one are decoded one after another, by whoever has it open.)"""
    return re.fullmatch(r'1\.2\.840\.10008\.1\.2(\.1|\.2|\.1\.99|\.4\.50|\.4\.51|\.4\.10\d(\.1)?)?',
                        _transfer_syntax(ds)) is None


# ─────────────────────────────────────────────────────────────
#  Multi-frame files
# ─────────────────────────────────────────────────────────────
class Frame:
    """The header of one frame of a multi-frame file.

    The viewer pages through a list of (path, header).  Such a file is in it
    once per frame, with one of these for a header: the frame's own values
    (position, scale, window...) where it has them, those of the file otherwise."""
    __slots__ = ('ds', 'frame', 'frames', 'own', 'source', 'clip', 'rate')

    def __init__(self, ds, frame, frames, own, source):
        self.ds = ds
        self.frame = frame              # from 0
        self.frames = frames
        self.own = own
        self.source = source            # for _read_pixel_array
        self.clip = False               # one image that moves, not a stack of slices
        self.rate = None                # frames per second, if the file says

    def __getattr__(self, name):        # only for what is not above
        if name.startswith('__'):
            raise AttributeError(name)
        return self.own[name] if name in self.own else getattr(self.ds, name)

    def __contains__(self, name):
        return name in self.own or name in self.ds

    def get(self, name, default=None):
        return self.own[name] if name in self.own else self.ds.get(name, default)

    def data_element(self, name):
        return None if name in self.own else self.ds.data_element(name)


# What the viewer uses of the functional groups of enhanced CT, MR and the like.
_FRAME_VALUES = (
    ('PlanePositionSequence', ('ImagePositionPatient',)),
    ('PlaneOrientationSequence', ('ImageOrientationPatient',)),
    ('PixelMeasuresSequence', ('PixelSpacing', 'SliceThickness')),
    ('FrameVOILUTSequence', ('WindowCenter', 'WindowWidth', 'VOILUTFunction')),
    ('PixelValueTransformationSequence', ('RescaleSlope', 'RescaleIntercept')),
    ('MRDiffusionSequence', ('DiffusionBValue',)),
)


def _values_of_frame(own, shared):
    out = {}
    for sequence, names in _FRAME_VALUES:
        for groups in (own, shared):
            items = groups.get(sequence) if groups is not None else None
            if items:
                for name in names:
                    value = items[0].get(name)
                    if value is not None and value != '':
                        out[name] = value
                if (sequence == 'MRDiffusionSequence' and names[0] not in out
                        and str(items[0].get('DiffusionDirectionality', '')).upper() == 'NONE'):
                    out[names[0]] = 0.0
                break
    return out


def images_of(path, ds):
    """What there is to page through in one file: [(path, header), ...]."""
    try:
        frames = _frames_of(ds)
    except Exception:
        frames = None                   # a header that makes no sense: at least the first image
    return [(path, f) for f in frames] if frames else [(path, ds)]


def _frames_of(ds):
    n, film = frame_count(ds), getattr(ds, 'film', None)
    groups = ds.get('PerFrameFunctionalGroupsSequence') or ()
    if film is not None:
        n = film[0]
    if n < 2 and not (groups and n):
        return None
    shared = (ds.get('SharedFunctionalGroupsSequence') or (None,))[0]
    source = _pixel_source(ds)
    common = _values_of_frame(None, shared)
    if film is not None and film[2:] != (ds.get('Rows'), ds.get('Columns')):
        # No scale is certain for pixels that are not those which the header speaks of.
        common.update(Rows=film[2], Columns=film[3], PixelSpacing=None, SequenceOfUltrasoundRegions=None)
    frames = [Frame(ds, i, n, _values_of_frame(groups[i], shared) if i < len(groups) else common, source)
              for i in range(n)]
    kinds = {(tuple(f.own.get('ImagePositionPatient') or ()), f.own.get('DiffusionBValue')) for f in frames}
    if n > 1 and len(kinds) < 2:
        rate = frame_rate(ds) or film and film[1]
        for f in frames:
            f.clip, f.rate = True, rate
    return frames


def is_clip(ds):
    return isinstance(ds, Frame) and ds.clip


def image_starts(images):
    """Where each image begins in such a list; a clip counts as one image."""
    return [i for i, (_path, ds) in enumerate(images) if not is_clip(ds) or ds.frame == 0]


def middle_frame(path, ds):
    """The frame of a clip that stands for it in the lists.  Of a large film the first: to find
    another one, all of it would have to be read."""
    return 0 if is_video(ds.ds) and os.path.getsize(path) > _FILM_READ_WHOLE else ds.frames // 2


def image_key(image):
    """Text that names one image or frame."""
    path, ds = image
    return f"{path}#{ds.frame}" if isinstance(ds, Frame) else str(path)


def still(image):
    """A frame of a clip as an image by itself, which can be in a list with others."""
    path, ds = image
    return (path, Frame(ds.ds, ds.frame, ds.frames, ds.own, ds.source)) if is_clip(ds) else image


def frame_rate(ds):
    """Frames per second at which a clip is meant to be seen, or None if the file does not say."""
    times = ds.get('FrameTimeVector')
    if times is not None:
        times = [t for t in map(_number, times if hasattr(times, '__iter__') else [times]) if t]
        times = sum(times) / len(times) if times else None
    for value, period in ((ds.get('RecommendedDisplayFrameRate'), False), (ds.get('CineRate'), False),
                          (ds.get('FrameTime'), True), (times, True)):
        value = _number(value)
        if value and value > 0:
            rate = 1000.0 / value if period else value
            if 0.1 <= rate <= 1000:
                return rate
    return None


# ─────────────────────────────────────────────────────────────
#  Pixels
# ─────────────────────────────────────────────────────────────
def is_colour(ds):
    kind = str(ds.get('PhotometricInterpretation', '') or '').upper()
    return 'PALETTE' in kind or (_number(ds.get('SamplesPerPixel')) or 1) >= 3


def _palette(ds):
    """(first value, uint8 table of n x 3) of a PALETTE COLOR image, None for others."""
    if 'PALETTE' not in str(ds.get('PhotometricInterpretation', '')).upper():
        return None
    from pydicom.pixels import apply_color_lut
    n, first = (int(v) for v in ds.RedPaletteColorLookupTableDescriptor[:2])
    table = apply_color_lut(first + np.arange(n or 65536, dtype=np.int32), ds)
    if table.dtype != np.uint8:
        table = (table >> 8 if table.max() > 255 else table).astype(np.uint8)
    return first, table


def _table(ds, item):
    """(first value, bits, table) of a modality or VOI LUT.  Values of 8 bits are stored two to
    a word or one to a word, and which of them it is only the length tells."""
    n, first, bits = (int(v) for v in item.LUTDescriptor)
    n, data = n or 65536, item.LUTData
    if isinstance(data, bytes):
        data = np.frombuffer(data, '>u2' if _transfer_syntax(ds) == pydicom.uid.ExplicitVRBigEndian else '<u2')
    data = np.atleast_1d(np.asarray(data, np.int64)) & 0xFFFF
    if bits <= 8 and len(data) == (n + 1) // 2 < n:
        data = data.astype('<u2').view(np.uint8)
    if len(data) < n:
        raise ValueError("the table is cut short")
    return first, bits, data[:n].astype(np.float32)


def _modality_lut(ds):
    """(first value, float32 table) of an image whose stored values are turned into those that
    count by a table, as in some radiographs, not by a slope and an intercept; else None."""
    if not ds.get('ModalityLUTSequence'):
        return None
    try:
        first, _bits, table = _table(ds, ds.ModalityLUTSequence[0])
        return first, table
    except Exception:
        return None


def _look_up(arr, lut):
    first, table = lut
    return table[np.clip(arr.astype(np.int64) - first, 0, len(table) - 1)]


def _pixel_source(ds):
    """What it takes to read single frames without going through the header
    again, which takes seconds when that describes thousands of frames."""
    if is_video(ds):
        grey = not is_colour(ds)
        return {'syntax': str(_transfer_syntax(ds)), 'at': getattr(ds, 'pixels_at', None), 'grey': grey,
                'options': {'photometric_interpretation': 'MONOCHROME2' if grey else 'RGB', 'bits_stored': 8},
                'palette': None, 'rescale': _rescale(ds), 'lut': None}
    from pydicom.pixels.utils import as_pixel_options
    options = as_pixel_options(ds)
    try:
        palette = _palette(ds)
    except Exception:
        palette = None                  # (shown in grey)
    return {'syntax': str(_transfer_syntax(ds)), 'at': getattr(ds, 'pixels_at', None),
            'options': options, 'palette': palette, 'rescale': _rescale(ds), 'lut': _modality_lut(ds)}


def _rescale(ds):
    slope, intercept = _number(ds.get('RescaleSlope')), _number(ds.get('RescaleIntercept'))
    return 1.0 if slope is None else slope, intercept or 0.0


def _decoder(syntax, without_qt):
    """What to tell pydicom: hv_jpeg, where it is installed, is not to be used."""
    jpeg = syntax in ('1.2.840.10008.1.2.4.50', '1.2.840.10008.1.2.4.51')
    return {'decoding_plugin': 'pylibjpeg'} if without_qt and jpeg else {}


def _read_frame(path_str, frame, source, without_qt=False):
    """One frame as it is stored (in RGB if it is in colour)."""
    if _FILM.match(source['syntax']):
        import hv_video
        return hv_video.read_frame(path_str, frame or 0, source)
    decoder = _decoder(source['syntax'], without_qt)
    if source['at'] is not None:
        from pydicom.pixels import get_decoder
        syntax = pydicom.uid.UID(source['syntax'])
        with open(path_str, 'rb') as f:
            f.seek(source['at'])                  # (in a deflated file there is something else)
            head, order = f.read(12), '<' if syntax.is_little_endian else '>'
            if len(head) == 12 and struct.unpack(order + 'HH', head[:4]) == (0x7FE0, 0x0010):
                options = dict(source['options'], pixel_keyword='PixelData', **decoder)
                if syntax.is_implicit_VR:
                    f.seek(source['at'] + 8)
                else:
                    options['pixel_vr'] = head[4:6].decode('ascii')
                return get_decoder(syntax).as_array(f, index=frame, **options)[0]
    from pydicom.pixels import pixel_array
    return pixel_array(pydicom.dcmread(path_str, force=True), index=frame, **decoder)


def _as_shown(arr, options, palette, rescale, lut=None):
    """Decoded pixels of one image -> what _read_pixel_array returns."""
    if palette is not None:
        return _look_up(arr, palette)
    if arr.ndim == 3:
        if 'PARTIAL' not in str(options.get('photometric_interpretation', '')).upper():
            arr = arr[..., :3]
            if arr.dtype != np.uint8:
                arr = (arr >> max(0, int(options.get('bits_stored') or 8) - 8)).astype(np.uint8)
            return np.ascontiguousarray(arr)
        arr = arr[..., 0]              # a kind of colour that pydicom leaves as it is: how bright it is
    if lut is not None:
        return _look_up(arr, lut)
    slope, intercept = rescale
    return arr.astype(np.float32) * slope + intercept


def _pixel_args(image):
    """The arguments of _read_pixel_array for a (path, header)."""
    path, ds = image
    if not isinstance(ds, Frame):
        return (str(path),)
    own = _rescale(ds) if 'RescaleSlope' in ds.own else None
    return str(path), ds.frame, ds.source, own


def _read_pixel_array(path_str: str, frame=None, source=None, rescale=None, without_qt=False):
    """Decode one image -> float32 (rows, columns) with the rescale applied, or
    uint8 (rows, columns, 3) if it is in colour; None if it cannot be read.

    Of a multi-frame file only the one frame is read and decoded.
    without_qt: exactly the values that the workers get, in this process too."""
    try:
        if source is None and _is_film(path_str):
            source = _pixel_source(_read_dicom_header(path_str)[1])
            arr = _read_frame(path_str, frame, source)
        elif source is None:
            ds = pydicom.dcmread(path_str, force=True)
            source = _pixel_source(ds)
            decoder = _decoder(source['syntax'], without_qt)
            if frame is None and source['options']['number_of_frames'] < 2:
                ds.pixel_array_options(**decoder)
                arr = ds.pixel_array
            else:
                from pydicom.pixels import pixel_array
                arr = pixel_array(ds, index=frame or 0, **decoder)
        else:
            arr = _read_frame(path_str, frame, source, without_qt)
        return _as_shown(arr, source['options'], source['palette'], rescale or source['rescale'],
                         None if rescale else source['lut'])
    except Exception:
        return None


def read_pixels(path_str, *of_frame):
    """(_read_pixel_array, stamp_of the file, None if it has gone since).  That comes after it: a file
    that is replaced meanwhile is not taken for the one before."""
    arr = _read_pixel_array(path_str, *of_frame)
    with contextlib.suppress(OSError):
        return arr, stamp_of(path_str)
    return arr, None


_LOSSY = frozenset(f'1.2.840.10008.1.2.4.{n}' for n in (50, 51, 52, 53, 54, 55, 56, 81, 91, 93, 203))


def is_lossy(ds):
    """Whether the pixels are not quite those that were taken: another program, or one that decodes it
    in another way, can have slightly different ones of the same image."""
    return (str(ds.get('LossyImageCompression') or '').strip() == '01' or is_video(ds)
            or _transfer_syntax(getattr(ds, 'ds', ds)) in _LOSSY)


def _is_film(path_str):
    with open(path_str, 'rb') as f:
        return _FILM.search(f.read(4096).decode('latin-1')) is not None \
            and is_video(pydicom.dcmread(path_str, stop_before_pixels=True, force=True))


def luminance(arr):
    """A colour image in shades of grey; others as they are."""
    if arr is None or arr.ndim != 3:
        return arr
    return (arr[..., 0] * np.float32(0.299) + arr[..., 1] * np.float32(0.587)
            + arr[..., 2] * np.float32(0.114))


AS_STORED = 127.5, 255.0        # the window (center, width) that leaves 8-bit values as they are


def header_window(ds):
    """(center, width) to begin with according to the header, or None."""
    if is_colour(ds):
        return AS_STORED
    try:
        center, width = ds.WindowCenter, ds.WindowWidth
        if hasattr(center, '__iter__'):
            center, width = center[0], width[0]
        center, width = _number(center), _number(width)
        if center is not None and width and width > 0:
            return center, width
    except Exception:
        pass
    if ds.get('VOILUTSequence'):
        try:
            n, first = (int(v) for v in ds.VOILUTSequence[0].LUTDescriptor[:2])
            return first + (n or 65536) / 2, float(n or 65536)         # all that the table is for
        except Exception:
            pass
    if str(ds.get('Modality', '')) in ('US', 'IVUS') and _number(ds.get('BitsStored')) == 8:
        return AS_STORED                # made for a screen, as the colour ones are
    return None


def auto_window(arr):
    """(center, width) for an image whose header has none."""
    low, high = (float(v) for v in np.percentile(arr, [5, 95]))
    if not high > low:                  # hardly anything on a plain background
        low, high = float(np.min(arr)), float(np.max(arr))
    if not (math.isfinite(low) and math.isfinite(high)):
        return 0.5, 1.0
    return (low + high) / 2, (high - low) or 1.0


def own_curve(ds):
    """How the file itself wants its values turned into shades of grey, where that is not along
    a line: 'SIGMOID', a table (first value, uint8 for each), or None."""
    try:
        if ds.get('WindowWidth') not in (None, ''):
            return 'SIGMOID' if str(ds.get('VOILUTFunction') or '').strip().upper() == 'SIGMOID' else None
        if not ds.get('VOILUTSequence') or is_colour(ds):
            return None
        first, bits, table = _table(ds, ds.VOILUTSequence[0])
        if bits == 16 and table.max() <= 4095:
            bits = 12                   # (as some say who mean how they are stored)
        most = max(float(table.max()), 2.0 ** bits - 1)
        return first, np.rint(table / most * 255).astype(np.uint8)
    except Exception:
        return None


def is_inverse(ds):
    """MONOCHROME1: the lowest value is white."""
    return str(ds.get('PhotometricInterpretation') or '').strip().upper() == 'MONOCHROME1'


def windowed(arr, center, width, curve=None, inverse=False):
    """Pixels -> what is on the screen: uint8, with or without colours.  curve: see own_curve"""
    lo, hi = center - width / 2, center + width / 2
    if arr.ndim == 3:
        if (center, width) != AS_STORED:
            table = np.rint((np.clip(np.arange(256), lo, hi) - lo) / (hi - lo) * 255).astype(np.uint8)
            arr = table[arr]
        return 255 - arr if inverse else arr
    if isinstance(curve, tuple):
        out = _look_up(arr, curve)
    elif curve == 'SIGMOID':
        out = (255 / (1 + np.exp(np.clip(-4 * (arr - center) / width, -50, 50)))).astype(np.uint8)
    else:
        out = ((np.clip(arr, lo, hi) - lo) / (hi - lo) * 255).astype(np.uint8)
    return 255 - out if inverse else out


def pixel_shape(ds):
    """(height, width) of a pixel, the shorter side being 1.  Nearly always 1, 1."""
    for name in ('PixelSpacing', 'PixelAspectRatio', 'ImagerPixelSpacing'):
        if name == 'PixelSpacing' and ds.get('SequenceOfUltrasoundRegions'):
            continue
        value = ds.get(name)
        if value is None or isinstance(value, (str, bytes)) or not hasattr(value, '__len__') or len(value) != 2:
            continue
        down, across = map(_number, value)
        if down and across and down > 0 and across > 0:
            ratio = down / across
            # (the values are rounded: 0.683594\0.68359)
            return (1.0, 1.0) if abs(ratio - 1) < 0.01 or not 0.1 <= ratio <= 10 else (
                max(1.0, ratio), max(1.0, 1 / ratio))
    return 1.0, 1.0


def _thumbnail(path_str: str, *of_frame):
    """Thumbnail source -> (w, h, bytes) or None: three bytes per pixel if the
    image is in colour, else one.  of_frame: see _pixel_args; without it, the
    middle of a multi-frame file is looked up.

    Runs in a worker process, so it stops at raw bytes; the QPixmap is built on
    the GUI thread (hv_library_ui.as_image)."""
    try:
        ds = None
        if not of_frame:
            found = _read_dicom_header(path_str)
            images = images_of(path_str, found[1]) if found else []
            if images:
                k = len(images) // 2
                if is_clip(images[0][1]):
                    k = middle_frame(path_str, images[0][1])
                ds = images[k][1]
                path_str, *of_frame = _pixel_args(images[k])
        else:                           # (not its header again: that can take seconds)
            ds = {'PhotometricInterpretation': of_frame[1]['options'].get('photometric_interpretation')}
        arr = _read_pixel_array(path_str, *of_frame)
        if arr is None:
            return None
        if arr.ndim == 2:
            # auto W/L (5-95 percentile)
            arr = windowed(arr, *auto_window(arr), inverse=ds is not None and is_inverse(ds))
        for axis, size in enumerate(pixel_shape(ds) if ds is not None else ()):
            if size > 1:                # a pixel that is not square
                n = arr.shape[axis]
                arr = np.take(arr, (np.arange(round(n * size)) / size).astype(int).clip(0, n - 1), axis)
        arr = np.ascontiguousarray(arr)
        return arr.shape[1], arr.shape[0], arr.tobytes()
    except Exception:
        return None
    finally:
        _close_films_of_a_worker()


# ─────────────────────────────────────────────────────────────
#  Distances
# ─────────────────────────────────────────────────────────────
def scale_between(ds, *points):
    """(mm per row, mm per column) that hold all the way between two points
    (row, column) of an image, or in the whole box with these four corners, or
    (None, None) if that is not certain."""
    regions = ds.get('SequenceOfUltrasoundRegions')
    if regions:
        return _ultrasound_scale(_areas(regions, _number(ds.get('Rows')), _number(ds.get('Columns'))), points)
    spacing = ds.get('PixelSpacing')
    if spacing is not None and not isinstance(spacing, (str, bytes)) and hasattr(spacing, '__len__') \
            and len(spacing) == 2:
        row, col = map(_number, spacing)
        if row and col and row > 0 and col > 0:
            return row, col
    return None, None


def scales_of(ds):
    """All that scale_between() goes by: two images with the same have one scale wherever it is measured.
    (In which order the regions are written does not matter to it.)"""
    regions = ds.get('SequenceOfUltrasoundRegions')
    return (sorted(_areas(regions, _number(ds.get('Rows')), _number(ds.get('Columns'))),
                   key=lambda area: (*area[:-1], area[-1] or ())) if regions
            else scale_between(ds, (0, 0), (1, 1)))


def _areas(regions, rows, columns):
    """An ultrasound image is a screen: the picture, a colour bar, perhaps a
    second picture or a spectrum, each in a region with a scale of its own
    -> [(low priority, top, left, bottom, right, scale or None)].
    [] if one reaches out of the image.  They are those of a larger one: it
    was made smaller or cut when it was sent on, and nobody changed them."""
    areas = []
    for r in regions:
        box = [_number(r.get(f'RegionLocation{k}')) for k in ('MinX0', 'MinY0', 'MaxX1', 'MaxY1')]
        if None in box:
            continue
        x0, y0, x1, y1 = box
        if not (rows and columns and x1 <= columns and y1 <= rows):
            return []
        scale = None
        if (_number(r.get('RegionSpatialFormat')) == 1                    # 2D, not M-mode or a spectrum
                and _number(r.get('PhysicalUnitsXDirection')) == 3
                and _number(r.get('PhysicalUnitsYDirection')) == 3):      # cm
            dy, dx = _number(r.get('PhysicalDeltaY')), _number(r.get('PhysicalDeltaX'))
            if dy and dx:
                scale = abs(dy) * 10, abs(dx) * 10
        areas.append((bool(int(_number(r.get('RegionFlags')) or 0) & 1), y0, x0, y1 + 1, x1 + 1, scale))
    return areas


def _ultrasound_scale(areas, points):
    """There is a distance only between points of one two-dimensional region
    in centimetres.  Where regions overlap, the pixels are those of the regions
    with priority; these have to agree, also with those that are passed or
    enclosed."""
    def holds(area, point):
        _low, top, left, bottom, right, _scale = area
        return top <= point[0] <= bottom and left <= point[1] <= right

    def shown(*at):
        """The regions whose pixels are at any of these points."""
        here = [a for a in areas if any(holds(a, p) for p in at)]
        return [a for a in here if not a[0]] or here

    found = shown(*points)
    if not any(all(holds(a, p) for p in points) for a in found):
        return None, None
    scales = {a[-1] for a in found + [a for p in _pieces(points, areas) for a in shown(p)]}
    if None in scales or any(max(way) > min(way) * 1.001 for way in zip(*scales)):
        return None, None
    return min(scales)                          # (not the first: in which order they are written says nothing)


def _pieces(points, areas):
    """A point in each piece into which the edges of the regions cut the line
    between two points, or the box with these corners."""
    def middles(cuts):
        cuts = sorted(set(cuts))
        return [(a + b) / 2 for a, b in zip(cuts, cuts[1:])] or cuts      # (as wide as a point)
    rows, columns = [a[k] for a in areas for k in (1, 3)], [a[k] for a in areas for k in (2, 4)]
    if len(points) == 2:
        (r, c), (r2, c2) = points
        cuts = [(y - r) / (r2 - r) for y in rows if r2 != r] + [(x - c) / (c2 - c) for x in columns if c2 != c]
        return [(r + t * (r2 - r), c + t * (c2 - c)) for t in middles([0, 1, *(t for t in cuts if 0 < t < 1)])]
    sides = []
    for values, edges in zip(zip(*points), (rows, columns)):
        low, high = min(values), max(values)
        sides.append(middles([low, high, *(e for e in edges if low < e < high)]))
    return list(itertools.product(*sides))


# Files that are never DICOM.  Skipping them up front matters on PACS CDs/USB
# exports, which carry a whole Windows viewer program next to the images.
_NON_DICOM_EXTS = frozenset({
    '.exe', '.dll', '.ocx', '.sys', '.msi', '.cab', '.inf', '.ini', '.cfg',
    '.config', '.manifest', '.bat', '.cmd', '.ps1', '.vbs', '.lnk', '.reg',
    '.htm', '.html', '.xhtml', '.js', '.css', '.xml', '.xsl', '.xslt', '.json',
    '.txt', '.log', '.rtf', '.pdf', '.doc', '.docx', '.chm', '.hlp', '.md',
    '.jpg', '.jpeg', '.png', '.gif', '.bmp', '.ico', '.tif', '.tiff', '.svg',
    '.zip', '.7z', '.rar', '.gz', '.db', '.mdb', '.sqlite', '.jar', '.class',
    '.mp4', '.avi', '.wmv', '.wav', '.mp3', '.swf', '.py', '.pyc',
})
# DICOMDIR is only an index (and can be several MB to parse); the rest is OS clutter.
_NON_DICOM_NAMES = frozenset({'dicomdir', 'thumbs.db', 'desktop.ini', 'autorun.inf'})


def may_lack_dcm(path):
    """Whether a file that lies among *.dcm may be an image, too, by its name: IM00012,
    1.2.840.113619.2, scan.IMA."""
    return re.fullmatch(r'(\.(\d+|ima|dic|dicom))?', os.path.splitext(path)[1].lower()) is not None


def without_twins(headers):
    """[(path, header)] without the images that are there twice, as IM1 and as IM1.dcm, in one folder."""
    def name(path, ds):
        uid = str(ds.get('SOPInstanceUID') or '')
        return (os.path.dirname(path), uid or os.path.getsize(path), *(str(ds.get(tag) or '') for tag in (
            'StudyInstanceUID', 'SeriesInstanceUID', 'InstanceNumber', 'PatientID', 'PatientName', 'PatientBirthDate',
            'StudyDate')))

    def is_dcm(path):
        return str(path).lower().endswith('.dcm')
    folders = {os.path.dirname(path) for path, _ds in headers if is_dcm(path)}
    lacking = {str(path) for path, _ds in headers if not is_dcm(path) and os.path.dirname(path) in folders}
    if not lacking:
        return headers
    there = {}
    for path, ds in headers:
        if is_dcm(path):
            with contextlib.suppress(OSError):
                there.setdefault(name(path, ds), []).append(path)

    def is_twin(path, ds):
        with contextlib.suppress(OSError):
            others = there.get(name(path, ds), ())
            return bool(others) and (bool(ds.get('SOPInstanceUID')) or any(
                filecmp.cmp(path, other, shallow=False) for other in others))
        return False
    return [(path, ds) for path, ds in headers if str(path) not in lacking or not is_twin(path, ds)]


def _collect_dicom_candidates(p: Path):
    """Files to header-scan under p.

    Of a folder with *.dcm files those, and what may be an image without that in its name
    (may_lack_dcm); of others every file that is not obviously something else.  As in the
    library.  Extensions are compared
    case-insensitively in a single walk: the old rglob("*.dcm") + rglob("*.DCM")
    matched every file twice on Windows, whose glob ignores case, doubling the scan
    and every slice in the stack."""
    if p.is_file():
        return [p]
    found = []
    for root, _dirs, files in os.walk(p):
        dcm, other = [], []
        for name in files:
            if name.startswith('.'):
                continue
            ext = os.path.splitext(name)[1].lower()
            if ext == '.dcm':
                dcm.append(Path(root, name))
            elif ext not in _NON_DICOM_EXTS and name.lower() not in _NON_DICOM_NAMES:
                other.append(Path(root, name))
        found += dcm + [path for path in other if may_lack_dcm(path)] if dcm else other
    return sorted(found)


# ─────────────────────────────────────────────────────────────
#  Tag values -> display text
# ─────────────────────────────────────────────────────────────
def _dicom_text(value, default=''):
    s = str(value).strip()
    if not s:
        return default

    candidates = [s]
    # Recover Korean text if pydicom had to decode bytes with a fallback charset.
    for src_enc in ('latin1', 'cp1252'):
        try:
            raw = s.encode(src_enc)
        except Exception:
            continue
        for dst_enc in ('cp949', 'euc-kr', 'utf-8'):
            try:
                cand = raw.decode(dst_enc).strip()
            except Exception:
                continue
            if cand and cand not in candidates:
                candidates.append(cand)

    def score(text):
        bad = text.count('\ufffd') * 8 + text.count('?') * 3
        bad += sum(1 for ch in text if ord(ch) < 32 and ch not in '\t\n\r')
        has_hangul = any('\uac00' <= ch <= '\ud7a3' for ch in text)
        return (bad, 0 if has_hangul else 1)

    return min(candidates, key=score) or default


def _decode_dicom_bytes(raw, default=''):
    if isinstance(raw, str):
        return _dicom_text(raw, default)
    if not isinstance(raw, (bytes, bytearray)):
        return default
    for enc in ('utf-8', 'cp949', 'euc-kr', 'latin1'):
        try:
            text = bytes(raw).decode(enc).strip()
        except Exception:
            continue
        if text:
            return _dicom_text(text, default)
    return default


def _tag(ds, attr, default=''):
    try:
        raw_text = ''
        if hasattr(ds, 'data_element'):
            elem = ds.data_element(attr)
            if elem is not None:
                raw_value = elem.value
                if hasattr(raw_value, 'original_string'):
                    raw_text = _decode_dicom_bytes(raw_value.original_string, default)
                elif isinstance(raw_value, (bytes, bytearray)):
                    raw_text = _decode_dicom_bytes(raw_value, default)
        v = getattr(ds, attr, default)
        if v is None:
            return raw_text or default
        if isinstance(v, (list, tuple)) or v.__class__.__name__ == 'MultiValue':
            v = v[0]
        text = _dicom_text(v, default)
        if raw_text and (text == default or text.count('?') > raw_text.count('?')):
            return raw_text
        return text
    except Exception:
        return default


def _fmt_date(raw):
    try:
        return datetime.strptime(raw, '%Y%m%d').strftime('%Y-%m-%d')
    except Exception:
        return raw
