"""Single frames of a film inside a DICOM file: MPEG-2, H.264 and H.265.

pydicom has no decoder for these.  FFmpeg has, and PyQt6 comes with one of its own (for
QtMultimedia, which this program does not use): it is called here with ctypes.  Qt is not
imported, so this runs in the worker processes as well.

Only what these files can hold is opened (_KINDS), from the one file and nowhere else: FFmpeg
can also follow playlists to other places, and nobody is to be able to ask it for that.
"""

import contextlib
import ctypes
import errno
import glob
import importlib.util
import os
import re
import struct
import sys
import threading
import time
import zipfile
from bisect import bisect_right
from collections import OrderedDict

import numpy as np

from hv_dicom import stamp_of

_LIBRARIES = 'avutil', 'swresample', 'avcodec', 'avformat', 'swscale'       # each needs some of those before it
PACKED = 'video.zip'            # with these in it, in the EXE: see HwangViewer.spec
_KEPT, _KEPT_BYTES = 32, 128 << 20      # decoded frames of a film that are kept, to go back through
_FILMS = 3                      # that are kept open
_NO_TIME = -1 << 63             # AV_NOPTS_VALUE
_AGAIN, _END = -errno.EAGAIN, -0x20464F45               # AVERROR(EAGAIN), AVERROR_EOF

# Where things are in what FFmpeg hands out.  All of it is at the beginning of the structures
# and has been there for years; Film._open() makes sure of it.
_IO, _N_STREAMS, _STREAMS = 32, 44, 48                                  # AVFormatContext
_INDEX, _PARAMETERS, _TIME_BASE = 8, 16, 32                             # AVStream
_PTS, _DTS, _DATA, _SIZE, _STREAM, _FLAGS = 8, 16, 24, 32, 36, 40       # AVPacket
_LINES, _WIDTH, _HEIGHT, _FORMAT, _OF_PACKET = 64, 104, 108, 116, 136   # AVFrame (planes at 0)


class CannotDecode(Exception):
    pass


# ─────────────────────────────────────────────────────────────
#  FFmpeg
# ─────────────────────────────────────────────────────────────
_lock, _loaded = threading.Lock(), None


def _folder():
    """Where the libraries are.  The one-file EXE has them in one packed file, which is unpacked the
    first time that a film is opened: otherwise each start would have to wait for them."""
    top = getattr(sys, '_MEIPASS', None)
    if top:
        there, packed = os.path.join(top, 'video'), os.path.join(top, PACKED)
        if not os.path.isdir(there):
            fresh = f"{there}-{os.getpid()}-{threading.get_ident()}"
            with zipfile.ZipFile(packed) as z:
                z.extractall(fresh)
            try:
                os.rename(fresh, there)
            except OSError:             # another process was faster
                if not os.path.isdir(there):
                    return fresh
        return there
    found = importlib.util.find_spec('PyQt6')           # (this does not import it)
    for at in found.submodule_search_locations if found else ():
        for below in ('bin', 'lib'):
            folder = os.path.join(at, 'Qt6', below)
            if _file_of(folder, 'avcodec'):
                return folder
    raise CannotDecode("there is no FFmpeg here")


def _file_of(folder, name):
    """avcodec-63.dll, libavcodec.63.dylib, libavcodec.so.63"""
    found = [f for f in glob.glob(os.path.join(glob.escape(folder), f"*{name}*"))
             if re.fullmatch(rf"(lib)?{name}[-.](so\.)?\d+(\.dll|\.dylib)?", os.path.basename(f))]
    return found[0] if len(found) == 1 else None


def _ffmpeg():
    """The functions of it, by name."""
    global _loaded
    with _lock:
        if _loaded is None:
            _loaded = _load()
        return _loaded


class _Functions:
    pass


def _load():
    folder, here = _folder(), _Functions()
    libraries = {name: ctypes.CDLL(_file_of(folder, name)) for name in _LIBRARIES}
    p, i, i64, text = ctypes.c_void_p, ctypes.c_int, ctypes.c_int64, ctypes.c_char_p
    for library, name, gives, takes in (
            ('avutil', 'av_log_set_level', None, (i,)),
            ('avutil', 'av_malloc', p, (ctypes.c_size_t,)),
            ('avutil', 'av_freep', None, (p,)),
            ('avutil', 'av_dict_set', i, (p, text, text, i)),
            ('avutil', 'av_dict_free', None, (p,)),
            ('avutil', 'av_opt_get_int', i, (p, text, i, p)),
            ('avutil', 'av_get_pix_fmt', i, (text,)),
            ('avutil', 'av_get_pix_fmt_name', text, (i,)),
            ('avutil', 'av_frame_alloc', p, ()),
            ('avutil', 'av_frame_clone', p, (p,)),
            ('avutil', 'av_frame_free', None, (p,)),
            ('avcodec', 'av_packet_alloc', p, ()),
            ('avcodec', 'av_packet_free', None, (p,)),
            ('avcodec', 'av_packet_unref', None, (p,)),
            ('avcodec', 'avcodec_find_decoder', p, (i,)),
            ('avcodec', 'avcodec_alloc_context3', p, (p,)),
            ('avcodec', 'avcodec_free_context', None, (p,)),
            ('avcodec', 'avcodec_parameters_to_context', i, (p, p)),
            ('avcodec', 'avcodec_open2', i, (p, p, p)),
            ('avcodec', 'avcodec_send_packet', i, (p, p)),
            ('avcodec', 'avcodec_receive_frame', i, (p, p)),
            ('avcodec', 'avcodec_flush_buffers', None, (p,)),
            ('avformat', 'avio_alloc_context', p, (p, i, i, p, p, p, p)),
            ('avformat', 'avio_context_free', None, (p,)),
            ('avformat', 'avformat_alloc_context', p, ()),
            ('avformat', 'av_find_input_format', p, (text,)),
            ('avformat', 'avformat_open_input', i, (p, text, p, p)),
            ('avformat', 'avformat_close_input', None, (p,)),
            ('avformat', 'avformat_find_stream_info', i, (p, p)),
            ('avformat', 'av_find_best_stream', i, (p, i, i, i, p, i)),
            ('avformat', 'av_read_frame', i, (p, p)),
            ('avformat', 'av_seek_frame', i, (p, i, i64, i)),
            ('swscale', 'sws_getContext', p, (i, i, i, i, i, i, i, p, p, p)),
            ('swscale', 'sws_getCoefficients', p, (i,)),
            ('swscale', 'sws_setColorspaceDetails', i, (p, p, i, p, i, i, i, i)),
            ('swscale', 'sws_scale', i, (p, p, p, i, i, p, p)),
            ('swscale', 'sws_freeContext', None, (p,))):
        function = getattr(libraries[library], name)
        function.restype, function.argtypes = gives, takes
        setattr(here, name, function)
    here.av_log_set_level(-8)           # nothing: there is no console
    return here


def _at(kind, where, offset):
    return kind.from_address(where + offset)


_i32, _i64, _ptr = ctypes.c_int32, ctypes.c_int64, ctypes.c_void_p
_READ = ctypes.CFUNCTYPE(ctypes.c_int, ctypes.c_void_p, ctypes.c_void_p, ctypes.c_int)
_SEEK = ctypes.CFUNCTYPE(ctypes.c_int64, ctypes.c_void_p, ctypes.c_int64, ctypes.c_int)


# ─────────────────────────────────────────────────────────────
#  The film in the file
# ─────────────────────────────────────────────────────────────
def _pieces(f, at):
    """[(where it begins in the film, where in the file, length)] of the pixel data element that is
    at this place of a file.  They are to be read as one."""
    f.seek(at)
    head = f.read(12)
    if len(head) < 12 or struct.unpack('<HH', head[:4]) != (0x7FE0, 0x0010):
        raise CannotDecode("no pixels where they were said to be")
    length, at = struct.unpack('<L', head[8:])[0], at + 12
    if length != 0xFFFFFFFF:                            # (not as it should be, but what there is)
        return [(0, at, length)]
    pieces, n, size, first = [], 0, f.seek(0, os.SEEK_END), True
    while True:
        f.seek(at)
        item = f.read(8)
        if len(item) < 8 or item[:4] != b'\xfe\xff\x00\xe0':
            break
        length, at = struct.unpack('<L', item[4:])[0], at + 8
        if not first and length:                        # the first is a table, often an empty one
            pieces.append((n, at, min(length, size - at)))
            n += pieces[-1][2]
        first, at = False, at + length
        if at >= size:
            break
    return pieces


def _kind(start, syntax):
    """What FFmpeg calls a film that begins like this, None if it is nothing that belongs in a DICOM file."""
    if start[:1] == b'G' and start[188:189] == b'G' or start[4:5] == b'G' and start[196:197] == b'G':
        return b'mpegts'
    if start[4:8] in (b'ftyp', b'moov', b'mdat', b'free', b'skip', b'wide'):
        return b'mov'
    begin = start.find(b'\0\0\1')
    if begin < 0 or start[:begin].strip(b'\0'):
        return None
    if start[begin + 3] == 0xBA:
        return b'mpeg'
    number = int(re.match(r'1\.2\.840\.10008\.1\.2\.4\.(\d+)', syntax)[1])
    return b'mpegvideo' if number < 102 else b'h264' if number < 107 else b'hevc'


class Film:
    """A film that is open, for one thread at a time (self.lock).  The file is not: nobody is kept
    from moving or deleting it between two frames.

    FFmpeg gives the frames in the order in which they are shown, from a key frame on.  To know which
    one it is that comes, each packet is given its number in place of its time."""

    def __init__(self, path, source):
        self.lock, self.used = threading.Lock(), time.monotonic()
        self.let_go = False                     # whoever is not finished with it is to close it
        self.path, self.at = str(path), source['at']
        self.syntax, self.grey = source['syntax'], source['grey']
        self._file, self._place = None, 0
        self._context = self._decoder = self._io = self._scaler = None
        self._packet = self._frame = None
        self._scaled = None                     # for what self._scaler is
        self._kept = OrderedDict()              # number of the frame -> AVFrame
        self._packets = None                    # [(is a key frame, pts, dts, size)], of all
        self._shown = None                      # which packet each frame is, in the order in which they are shown
        self._turn = None                       # the other way round
        self._next_packet = 0
        self._next_frame = 0                    # which one comes next; None: see _turn
        self._whole_from = 0                    # those before it lack what they were made from
        self._has_ended = False

    # ── FFmpeg's view of it ────────────────────────────────────
    def _read(self, _opaque, buffer, n):
        try:
            k = bisect_right(self._pieces, self._place, key=lambda piece: piece[0]) - 1
            begin, at, length = self._pieces[k] if k >= 0 else (0, 0, 0)
            n = min(n, begin + length - self._place)
            if n <= 0:
                return _END
            self._file.seek(at + self._place - begin)
            data = self._file.read(n)
            ctypes.memmove(buffer, data, len(data))
            self._place += len(data)
            return len(data) or _END
        except Exception:
            return -5                           # EIO

    def _seek(self, _opaque, offset, whence):
        size = self._pieces[-1][0] + self._pieces[-1][2]
        if whence & 0x10000:                    # AVSEEK_SIZE
            return size
        place = offset + {0: 0, 1: self._place, 2: size}.get(whence & 3, 0)
        if place < 0:
            return -22
        self._place = place
        return place

    def _open(self):
        """From the beginning."""
        self._close()
        av = self.av = _ffmpeg()
        self._pieces = _pieces(self._file, self.at)
        if not self._pieces:
            raise CannotDecode("it is empty")
        self._file.seek(self._pieces[0][1])
        kind = _kind(self._file.read(4096), self.syntax)
        if kind is None:
            raise CannotDecode("an unknown kind of film")
        self._place = 0
        self._callbacks = _READ(self._read), _SEEK(self._seek)          # (to be kept as long as they can be called)
        self._io = av.avio_alloc_context(av.av_malloc(1 << 16), 1 << 16, 0, None, self._callbacks[0], None,
                                         self._callbacks[1])
        kind = av.av_find_input_format(kind)
        if not kind:                            # (without one it would look for itself, among all that it knows)
            raise CannotDecode("this FFmpeg does not know that kind of film")
        context = ctypes.c_void_p(av.avformat_alloc_context())
        _at(_ptr, context.value, _IO).value = self._io
        if av.avformat_open_input(ctypes.byref(context), None, kind, None) < 0:
            raise CannotDecode("not a film")            # (and it is gone)
        self._context = context
        if av.avformat_find_stream_info(context, None) < 0:
            raise CannotDecode("nothing in it")
        self._stream = av.av_find_best_stream(context, 0, -1, -1, None, 0)
        if not 0 <= self._stream < _at(_i32, context.value, _N_STREAMS).value:
            raise CannotDecode("no pictures in it")
        stream = _at(_ptr, _at(_ptr, context.value, _STREAMS).value, 8 * self._stream).value
        parameters = _at(_ptr, stream, _PARAMETERS).value
        kind, codec = (_at(_i32, parameters, k).value for k in (0, 4))
        if _at(_i32, stream, _INDEX).value != self._stream or kind != 0:
            raise CannotDecode("another FFmpeg than this was made for")
        self._tick = _at(_i32, stream, _TIME_BASE).value / max(1, _at(_i32, stream, _TIME_BASE + 4).value)
        decoder = av.avcodec_find_decoder(codec)
        if not decoder:
            raise CannotDecode("no decoder for it")
        self._decoder = ctypes.c_void_p(av.avcodec_alloc_context3(decoder))
        options = ctypes.c_void_p()
        av.av_dict_set(ctypes.byref(options), b'threads', str(min(4, os.cpu_count() or 1)).encode(), 0)
        failed = (av.avcodec_parameters_to_context(self._decoder, parameters) < 0
                  or av.avcodec_open2(self._decoder, decoder, ctypes.byref(options)) < 0)
        av.av_dict_free(ctypes.byref(options))
        if failed:
            raise CannotDecode("the decoder does not want it")
        self._packet, self._frame = ctypes.c_void_p(av.av_packet_alloc()), ctypes.c_void_p(av.av_frame_alloc())
        self._next_packet, self._next_frame, self._has_ended, self._whole_from = 0, 0, False, 0

    def _close(self):
        """(It can be asked for frames after that: by one who got it just before _film() let go of it, and
        who closes it again.)"""
        self._next_frame = None
        av = getattr(self, 'av', None)
        if av is None:
            return
        for name, free in (('_packet', av.av_packet_free), ('_frame', av.av_frame_free),
                           ('_decoder', av.avcodec_free_context), ('_context', av.avformat_close_input)):
            what = getattr(self, name)
            if what:
                free(ctypes.byref(what))
            setattr(self, name, None)
        if self._io:
            buffer = ctypes.c_void_p(_at(_ptr, self._io, 8).value)      # (not always the one that it was given)
            av.av_freep(ctypes.byref(buffer))
            av.avio_context_free(ctypes.byref(ctypes.c_void_p(self._io)))
            self._io = None

    def close(self):
        with self.lock:
            self._forget()
            self._close()
            if self._scaler:
                self.av.sws_freeContext(self._scaler)
                self._scaler = self._scaled = None

    def _forget(self):
        while self._kept:
            self._drop(next(iter(self._kept)))

    def _drop(self, number):
        frame = ctypes.c_void_p(self._kept.pop(number))
        self.av.av_frame_free(ctypes.byref(frame))

    # ── Packets ────────────────────────────────────────────────
    def _next(self):
        """Go to the next packet of the film -> whether there is one."""
        av, packet = self.av, self._packet
        while True:
            av.av_packet_unref(packet)
            if av.av_read_frame(self._context, packet) < 0:
                return False
            if _at(_i32, packet.value, _STREAM).value == self._stream and _at(_i32, packet.value, _SIZE).value:
                return True

    def _about(self):
        at = self._packet.value
        return (bool(_at(_i32, at, _FLAGS).value & 1), _at(_i64, at, _PTS).value, _at(_i64, at, _DTS).value,
                _at(_i32, at, _SIZE).value)

    def _look_through(self):
        """Which frames there are, and from where each can be decoded."""
        if self._shown is not None:
            return
        self._open()
        self._packets = []
        while self._next():
            self._packets.append(self._about())
        times = [pts for _key, pts, _dts, _size in self._packets]
        in_order = None
        if _NO_TIME not in times and len(set(times)) == len(times):
            in_order = sorted(range(len(times)), key=times.__getitem__)
        self._open()
        # What the times say is taken for true if it is so for the first ones.  It is not where a
        # frame is two packets, one for the odd lines and one for the even ones.
        first = self._all_numbers(stop=None if in_order is None else 48)
        if in_order is None or first != in_order[:len(first)] or not first and in_order:
            if in_order is not None:
                self._open()
                first = self._all_numbers()
            in_order = first
        self._shown, self._turn = in_order, {packet: k for k, packet in enumerate(in_order)}
        self._next_frame = None

    def _all_numbers(self, stop=None):
        """Decode from the beginning -> which packet each frame is, as they are shown."""
        out = []
        while stop is None or len(out) < stop:
            packet = self._decode()
            if packet is None:
                break
            out.append(packet)
        return out

    def _decode(self):
        """The next frame -> the number of its packet, None after the last."""
        av = self.av
        while True:
            answer = av.avcodec_receive_frame(self._decoder, self._frame)
            if answer == 0:
                return _at(_i64, self._frame.value, _OF_PACKET).value
            if answer != _AGAIN or self._has_ended:
                return None
            if self._next():
                _at(_i64, self._packet.value, _PTS).value = self._next_packet
                _at(_i64, self._packet.value, _DTS).value = _NO_TIME
                self._next_packet += 1
                av.avcodec_send_packet(self._decoder, self._packet)     # (one that is damaged is left out)
            else:
                self._has_ended = True
                av.avcodec_send_packet(self._decoder, None)

    # ── Frames ─────────────────────────────────────────────────
    def count(self):
        """How many frames there are."""
        with self.lock, self._with_file():
            self._look_through()
            return len(self._shown)

    def rate(self):
        """Frames per second by the times in the film, or None.  After count()."""
        times = sorted(pts for _key, pts, _dts, _size in self._packets)
        if len(times) < 2 or times[0] == _NO_TIME or times[0] == times[-1]:
            return None
        return (len(times) - 1) / ((times[-1] - times[0]) * self._tick) if self._tick else None

    def frame(self, number):
        """One frame, from 0: uint8 (rows, columns, 3), without the 3 if the film is grey."""
        with self.lock:
            self.used = time.monotonic()
            if number not in self._kept:
                with self._with_file():
                    self._go_to(number)
            frame = self._kept.get(number)
            if frame is None:
                raise CannotDecode("there is no such frame")
            return self._picture(frame)

    @contextlib.contextmanager
    def _with_file(self):
        with open(self.path, 'rb') as self._file:
            try:
                yield
            except BaseException:
                self._next_frame = None         # wherever it is now
                raise
            finally:
                self._file = None

    def _go_to(self, number):
        if self._context is None and self._shown is None and number == 0:
            self._open()                        # the first is shown without looking through them all
        if self._shown is None and self._next_frame != number:
            self._look_through()
        if self._shown is not None and not 0 <= number < len(self._shown):
            raise CannotDecode("there is no such frame")
        if self._next_frame is not None and self._next_frame <= number and (
                self._shown is None or self._key_before(number) <= self._next_packet):
            if self._decode_up_to(number):
                return
        # From the key frame before it; from an earlier one, should that not do.
        key = self._shown[number] + 1
        for _ in range(3):
            key = self._key_before(number, key)
            self._start_at(key)
            if self._decode_up_to(number) or key == 0:
                return
        self._start_at(0)
        self._decode_up_to(number)

    def _key_before(self, number, before=None):
        """The last packet from which this frame can be decoded."""
        before = self._shown[number] + 1 if before is None else before
        for k in range(min(before, len(self._packets)) - 1, 0, -1):
            if self._packets[k][0] and self._turn.get(k, number + 1) <= number:
                return k
        return 0

    def _start_at(self, key):
        """Go to this packet."""
        av, about = self.av, None
        if key and self._context is not None and self._packets[key][2] != _NO_TIME:
            av.avcodec_flush_buffers(self._decoder)
            if av.av_seek_frame(self._context, self._stream, self._packets[key][2], 1) >= 0:      # backwards
                for k in range(600):
                    if not self._next():
                        break
                    about = self._about()
                    if about == self._packets[key]:
                        break
                    if about[2] > self._packets[key][2]:
                        break
        if about != self._packets[key]:         # the long way
            self._open()
            for _ in range(key + 1):
                if not self._next():
                    raise CannotDecode("the film has changed")
        self._next_packet, self._next_frame, self._has_ended = key, None, False
        self._whole_from = self._turn.get(key, 0) if key else 0
        _at(_i64, self._packet.value, _PTS).value = key
        _at(_i64, self._packet.value, _DTS).value = _NO_TIME
        self._next_packet += 1
        av.avcodec_send_packet(self._decoder, self._packet)

    def _decode_up_to(self, number):
        """Decode until this one has come, and keep it and the ones before it -> whether it has."""
        while True:
            packet = self._decode()
            if packet is None:
                self._next_frame = None
                return False
            this = self._next_frame if self._shown is None else self._turn.get(packet)
            if this is None or this < self._whole_from:
                continue
            self._next_frame = this + 1
            if this not in self._kept:
                self._keep(this, number)
            if this >= number:
                return this == number

    def _keep(self, this, wanted):
        size = _at(_i32, self._frame.value, _WIDTH).value * _at(_i32, self._frame.value, _HEIGHT).value * 2
        most = max(4, min(_KEPT, _KEPT_BYTES // max(1, size)))
        while len(self._kept) >= most:
            self._drop(max(self._kept, key=lambda k: abs(k - wanted)))
        self._kept[this] = self.av.av_frame_clone(self._frame)

    def _picture(self, frame):
        """In colours for the screen."""
        av = self.av
        width, height, kind = (_at(_i32, frame, k).value for k in (_WIDTH, _HEIGHT, _FORMAT))
        if not (0 < width <= 16384 and 0 < height <= 16384 and _at(_i32, frame, _LINES).value >= width):
            raise CannotDecode("another FFmpeg than this was made for")
        if self._scaled != (width, height, kind):
            if self._scaler:
                av.sws_freeContext(self._scaler)
            self._scaler = av.sws_getContext(
                width, height, kind, width, height, av.av_get_pix_fmt(b'gray' if self.grey else b'rgb24'),
                0x2 | 0x2000 | 0x40000 | 0x80000, None, None, None)     # bilinear, all colours, exact
            if not self._scaler:
                raise CannotDecode("unknown colours")
            self._scaled = width, height, kind
            space, whole = self._colours(height, kind)
            table = av.sws_getCoefficients(space)
            av.sws_setColorspaceDetails(self._scaler, table, whole, table, 1, 0, 1 << 16, 1 << 16)
        depth = 1 if self.grey else 3
        line = (width * depth + 127) // 64 * 64         # (it may write a little past the end of each)
        out = np.empty((height + 1, line), np.uint8)
        planes, lines = (ctypes.c_void_p * 4)(out.ctypes.data), (ctypes.c_int * 4)(line)
        if av.sws_scale(self._scaler, frame, frame + _LINES, 0, height, planes, lines) != height:
            raise CannotDecode("no picture")
        out = np.ascontiguousarray(out[:height, :width * depth])
        return out if self.grey else out.reshape(height, width, depth)

    def _colours(self, height, kind):
        """(how the colours were made, whether black is 0 and white 255), as the film says, or
        else as is usual for its size."""
        said = {}
        for name in (b'colorspace', b'color_range'):
            value = ctypes.c_int64()
            said[name] = value.value if self.av.av_opt_get_int(self._decoder, name, 0, ctypes.byref(value)) >= 0 else 0
        space = {1: 1, 5: 5, 6: 5, 7: 7, 9: 9, 10: 9}.get(said[b'colorspace']) or (1 if height >= 720 else 5)
        name = self.av.av_get_pix_fmt_name(kind) or b''
        return space, int(said[b'color_range'] == 2 or name.startswith(b'yuvj'))


# ─────────────────────────────────────────────────────────────
#  Those that are open
# ─────────────────────────────────────────────────────────────
_films, _films_lock = OrderedDict(), threading.Lock()


@contextlib.contextmanager
def _film(path, source):
    key = str(path), stamp_of(path)             # (not the one that was there before it)
    with _films_lock:
        film = _films.pop(key, None) or Film(path, source)
        _films[key] = film
        old = [_forget(next(iter(_films))) for _ in range(len(_films) - _FILMS)]
    for one in old:
        one.close()
    try:
        yield film
    finally:
        if film.let_go:
            film.close()


def _forget(key):
    film = _films.pop(key)
    film.let_go = True
    return film


def is_open(path):
    """Whether it is open in this process: then it need not be looked through again."""
    with _films_lock:
        return any(name == str(path) for name, _stamp in _films)


def read_frame(path, number, source):
    """One frame of the film in a DICOM file, from 0: uint8 (rows, columns[, 3])."""
    with _film(path, source) as film:
        return film.frame(number)


def look_at(path, source, whole=True):
    """(how many frames there are, how many a second or None, rows, columns).  For the first two all of
    it has to be read; without that they are None."""
    with _film(path, source) as film:
        n, rate = (film.count(), film.rate()) if whole else (None, None)
        return n, rate, *(film.frame(0).shape[:2] if n != 0 else (0, 0))


def close_films(idle=0.0, paths=None):
    """Let go of those that nobody has asked for anything for so many seconds.  paths: only of these.
    One that is being decoded is waited for."""
    now = time.monotonic()
    with _films_lock:
        old = [_forget(key) for key, film in list(_films.items())
               if now - film.used >= idle and (paths is None or key[0] in paths)]
    for film in old:
        film.close()
