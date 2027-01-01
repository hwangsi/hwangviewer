"""Moving pictures: MP4 by the encoder that comes with Windows, and GIF.

A frame is an array (rows, columns, 3) of uint8, red, green, blue, all of one size.

    with open_movie(path, (width, height), rate) as movie:
        for frame in frames:
            movie.add(frame)

The file has its name only when it is whole: until then it is beside it under
another one, and if anything goes wrong it is taken away again.  The exception
has .left then: its path, if another program does not let go of it, or ''.

No Qt here.  MP4 is Media Foundation (Windows 8 and later; the editions "N" have it
only with the Media Feature Pack) called through ctypes: no package is needed.
"""

import ctypes
import os
import struct
import sys
import uuid

import numpy as np

from hv_collection import give_name, take_away, there_now

LONGEST = 1920              # of a frame: what every player and projector can do


class CannotWrite(Exception):
    """.args[0]: 'no_encoder' (this Windows has none), or the code of what failed"""


def frame_size(width, height, longest=LONGEST):
    """The size to save a picture of this size in: not larger, and even, as video has to be."""
    scale = min(1.0, longest / max(width, height))
    return tuple(max(2, int(round(v * scale)) // 2 * 2) for v in (width, height))


def can_mp4():
    return sys.platform == 'win32'


def open_movie(path, size, rate, **how):
    return (Gif if str(path).lower().endswith('.gif') else Mp4)(path, size, rate, **how)


class _Movie:
    ending = ''

    def __init__(self, path, size, rate, was=False, keep=None):
        """was: see give_name(); False: what is there when this is called
        keep(): asked when all is written, before the file gets its name; it can raise something instead"""
        self.path, self.size, self.rate, self.n = str(path), size, float(rate), 0
        self._was, self._keep = there_now(self.path) if was is False else was, keep
        folder, name = os.path.split(os.path.abspath(self.path))
        self.part = os.path.join(folder, f'.hv-movie-{uuid.uuid4().hex[:12]}{self.ending}')

    def __enter__(self):
        try:
            self.begin()
        except BaseException as exc:
            exc.left = take_away(self.part)
            raise
        return self

    def __exit__(self, kind, exc, _tb):
        try:
            self.end(whole=kind is None)
            if kind is None:
                if self._keep is not None:
                    self._keep()
                self.path = give_name(self.part, self.path, self._was)
        except BaseException as failed:
            failed.left = take_away(self.part)
            raise
        if kind is not None:
            exc.left = take_away(self.part)


# ─────────────────────────────────────────────────────────────
#  GIF
# ─────────────────────────────────────────────────────────────
def _packed(indices):
    """LZW of the GIF format."""
    out, held, n = bytearray(), 256, 9          # (it begins with "clear")
    table, following, bits = {}, 258, 9
    look = table.get
    values = iter(indices)
    now = next(values)
    for value in values:
        key = now << 8 | value
        got = look(key)
        if got is not None:
            now = got
            continue
        held |= now << n
        n += bits
        if following < 4096:
            table[key] = following
            following += 1
            if following - 1 == 1 << bits and bits < 12:
                bits += 1
        else:
            held |= 256 << n
            n += bits
            table.clear()
            following, bits = 258, 9
        if n > 4000:
            whole = n // 8
            out += (held & (1 << 8 * whole) - 1).to_bytes(whole, 'little')
            held >>= 8 * whole
            n -= 8 * whole
        now = value
    held |= now << n
    n += bits
    held |= 257 << n
    n += bits
    return bytes(out + held.to_bytes((n + 7) // 8, 'little'))


# 128 greys, and a cube of 5 x 5 x 5 colours for what is drawn on the images and for colour
# Doppler.  Colours between these are made of dots of them, in a pattern that stays in its place.
_LEVELS = np.array([0, 64, 128, 191, 255], dtype=np.uint8)
_PALETTE = np.concatenate([
    np.repeat(np.linspace(0, 255, 128).round().astype(np.uint8)[:, None], 3, 1),
    np.stack(np.meshgrid(_LEVELS, _LEVELS, _LEVELS, indexing='ij'), -1).reshape(-1, 3),
    np.zeros((3, 3), np.uint8)])


_DOTS = np.array([[0, 8, 2, 10], [12, 4, 14, 6], [3, 11, 1, 9], [15, 7, 13, 5]], dtype=np.int16)


def gif_frame(frame):
    """An image of the file, compressed.  (For a worker process: it takes a second.)"""
    f = frame.astype(np.int16)
    grey = (f.max(2) - f.min(2)) <= 12
    rows, columns = grey.shape
    dots = np.tile(_DOTS, (rows // 4 + 1, columns // 4 + 1))[:rows, :columns, None]
    cube = (f * 64 // 255 + dots) // 16
    indices = np.where(grey, (f.mean(2) * 127 / 255 + .5).astype(np.int16),
                       128 + cube[:, :, 0] * 25 + cube[:, :, 1] * 5 + cube[:, :, 2]).astype(np.uint8)
    return _packed(indices.tobytes())


GIF_MOST = 50.0                 # images per second


class Gif(_Movie):
    ending = '.gif'

    def begin(self):
        self.file = open(self.part, 'wb')
        width, height = self.size
        self.file.write(b'GIF89a' + struct.pack('<HHBBB', width, height, 0xF7, 0, 0) + _PALETTE.tobytes()
                        + b'\x21\xFF\x0BNETSCAPE2.0\x03\x01\0\0\0')             # again and again

    def add(self, frame):
        self.add_packed(gif_frame(frame))

    def add_packed(self, data):
        """data: gif_frame() of it"""
        # Hundredths of a second, rounded so that all of it takes as long as it should.  Less
        # than 2 is shown by many programs as 10.
        at = [round(100 * k / min(self.rate, GIF_MOST)) for k in (self.n, self.n + 1)]
        self.n += 1
        self.file.write(b'\x21\xF9\x04\x04' + struct.pack('<H', at[1] - at[0]) + b'\0\0\x2C'
                        + struct.pack('<HHHHB', 0, 0, *self.size, 0) + b'\x08')
        for i in range(0, len(data), 255):
            piece = data[i:i + 255]
            self.file.write(bytes([len(piece)]) + piece)
        self.file.write(b'\0')

    def end(self, whole):
        try:
            if whole:
                self.file.write(b';')
        finally:
            self.file.close()


# ─────────────────────────────────────────────────────────────
#  MP4
# ─────────────────────────────────────────────────────────────
def nv12(frame, hd):
    """What the encoder takes: the brightness of each pixel, then the colour of each two by
    two, in the range of television.  hd: by BT.709, otherwise BT.601"""
    kr, kb = (0.2126, 0.0722) if hd else (0.299, 0.114)
    f = frame.astype(np.float32)
    r, g, b = f[:, :, 0], f[:, :, 1], f[:, :, 2]
    y = kr * r + (1 - kr - kb) * g + kb * b
    out = np.empty((frame.shape[0] * 3 // 2, frame.shape[1]), np.uint8)
    rows = frame.shape[0]
    out[:rows] = (y * (219 / 255) + 16.5).astype(np.uint8)
    if np.array_equal(r, g) and np.array_equal(g, b):
        out[rows:] = 128
        return out
    for k, (colour, weight) in enumerate(((b, kb), (r, kr))):
        d = (colour - y) * (112 / 255 / (1 - weight))
        out[rows:, k::2] = ((d[::2, ::2] + d[1::2, ::2] + d[::2, 1::2] + d[1::2, 1::2]) / 4 + 128.5).astype(np.uint8)
    return out


def _guid(text):
    return (ctypes.c_ubyte * 16).from_buffer_copy(uuid.UUID(text).bytes_le)


def _fourcc(code):
    return _guid(f"{int.from_bytes(code.encode(), 'little'):08x}-0000-0010-8000-00aa00389b71")


_VIDEO = _guid('73646976-0000-0010-8000-00aa00389b71')
_MAJOR, _SUBTYPE = _guid('48eba18e-f8c9-4687-bf11-0a74c9f96a8f'), _guid('f7e34c9a-42e8-4714-b74b-cb29d72c35e5')
_BITRATE, _INTERLACE = _guid('20332624-fb0d-4d9e-bd0d-cbf6786c102e'), _guid('e2724bb8-e676-4806-b4b2-a8d6efb44ccd')
_SIZE, _RATE = _guid('1652c33d-d6b2-4012-b834-72030849a37d'), _guid('c459a2e8-3d2c-4e44-b132-fee5156c7bb0')
_ASPECT, _PROFILE = _guid('c6376a1e-8d0a-4027-be45-6d9a0ad39bb6'), _guid('ad76a80b-2d5c-4e0b-b375-64e520137036')
_STRIDE, _RANGE = _guid('644b4e48-1e02-4516-b0eb-c01ca9d49ac6'), _guid('c21b8ee5-b956-4071-8daf-325edf5cab11')
_MATRIX = _guid('3e23d450-2c75-4d25-a00e-b91670d12327')
_CONTAINER, _MPEG4 = _guid('150ff23f-4abc-478b-ac4f-e1916fba1cca'), _guid('dc6cd05d-b9d0-40ef-bd35-fa622c1ab28a')
_NO_THROTTLE = _guid('08b845d8-2b74-4afe-9d53-be16d2d5ae4f')
_RATE_CONTROL, _QUALITY = _guid('1c0608e9-370c-4710-8a58-cb6181c42423'), _guid('fcbf57a3-7ea5-4b0c-9644-69b40c39c391')

# Numbers of the methods in the tables of the interfaces
_RELEASE, _SET32, _SET64, _SET_GUID = 2, 21, 22, 24                         # IUnknown, IMFAttributes
_ADD_STREAM, _SET_INPUT, _BEGIN, _WRITE, _FINALIZE = 3, 4, 5, 6, 11         # IMFSinkWriter
_LOCK, _UNLOCK, _SET_LENGTH = 3, 4, 6                                       # IMFMediaBuffer
_SET_TIME, _SET_DURATION, _ADD_BUFFER = 36, 38, 42                          # IMFSample


def _check(code, what):
    if code < 0:
        raise CannotWrite(f"{what} 0x{code & 0xFFFFFFFF:08x}")
    return code


def _call(thing, number, types, *args):
    """A method of a COM object."""
    table = ctypes.cast(thing, ctypes.POINTER(ctypes.POINTER(ctypes.c_void_p)))[0]
    method = ctypes.WINFUNCTYPE(ctypes.c_long, ctypes.c_void_p, *types)(table[number])
    return _check(method(thing, *args), f"method {number}")


class _Kind:
    """IMFMediaType"""

    def __init__(self, plat):
        self.thing = ctypes.c_void_p()
        _check(plat.MFCreateMediaType(ctypes.byref(self.thing)), 'MFCreateMediaType')

    def put(self, key, value):
        where = ctypes.byref(key)
        if isinstance(value, int):
            _call(self.thing, _SET32, (ctypes.c_void_p, ctypes.c_uint32), where, value)
        elif isinstance(value, tuple):
            _call(self.thing, _SET64, (ctypes.c_void_p, ctypes.c_uint64), where, value[0] << 32 | value[1])
        else:
            _call(self.thing, _SET_GUID, (ctypes.c_void_p, ctypes.c_void_p), where, ctypes.byref(value))


def _attributes(plat):
    """IMFAttributes"""
    thing = ctypes.c_void_p()
    _check(plat.MFCreateAttributes(ctypes.byref(thing), 2), 'MFCreateAttributes')
    return thing


class Mp4(_Movie):
    """H.264.  All of it in one thread: the one that began it."""
    ending = '.mp4'

    def begin(self):
        self.plat = self.writer = None
        self._mine = []                         # what has to be given back
        if sys.platform != 'win32':
            raise CannotWrite('no_encoder')
        self.ole = ctypes.WinDLL('ole32')
        self._com = self.ole.CoInitializeEx(None, 0) >= 0       # (or the thread has it in another way)
        try:
            plat, self.readwrite = ctypes.WinDLL('mfplat'), ctypes.WinDLL('mfreadwrite')
        except OSError:
            self._leave()
            raise CannotWrite('no_encoder') from None
        try:
            _check(plat.MFStartup(0x00020070, 0), 'MFStartup')
            self.plat = plat
            self._open()
        except CannotWrite:
            self._leave()
            raise

    def _thing(self, thing):
        self._mine.append(thing)
        return thing

    def _open(self):
        plat, (width, height) = self.plat, self.size
        hd = height >= 720
        attributes = self._thing(_attributes(plat))
        _call(attributes, _SET_GUID, (ctypes.c_void_p, ctypes.c_void_p), ctypes.byref(_CONTAINER), ctypes.byref(_MPEG4))
        _call(attributes, _SET32, (ctypes.c_void_p, ctypes.c_uint32), ctypes.byref(_NO_THROTTLE), 1)
        writer = ctypes.c_void_p()
        _check(self.readwrite.MFCreateSinkWriterFromURL(ctypes.c_wchar_p(self.part), None, attributes,
                                                        ctypes.byref(writer)), 'MFCreateSinkWriterFromURL')
        self.writer = self._thing(writer)
        rate = round(self.rate * 1000), 1000
        out, into = _Kind(plat), _Kind(plat)
        self._mine += [out.thing, into.thing]
        for kind, subtype in (out, _fourcc('H264')), (into, _fourcc('NV12')):
            for key, value in ((_MAJOR, _VIDEO), (_SUBTYPE, subtype), (_INTERLACE, 2), (_SIZE, self.size),
                               (_RATE, rate), (_ASPECT, (1, 1)), (_RANGE, 2), (_MATRIX, 1 if hd else 2)):
                kind.put(key, value)
        # Every image as good as the next: with so many bits a second, which is what an encoder does
        # if it is not told, the lines on one image stay on the next ten as a shadow.
        steady = self._thing(_attributes(plat))
        for key, value in (_RATE_CONTROL, 3), (_QUALITY, 85):
            _call(steady, _SET32, (ctypes.c_void_p, ctypes.c_uint32), ctypes.byref(key), value)
        # For one that does not know this.  Noise, and the edges of letters, need more than a film does.
        bits = width * height * min(self.rate, 30.0) * 0.35
        out.put(_BITRATE, int(min(50e6, max(4e6, bits))))
        out.put(_PROFILE, 100)
        into.put(_STRIDE, width)
        stream = ctypes.c_uint32()
        try:
            _call(writer, _ADD_STREAM, (ctypes.c_void_p, ctypes.c_void_p), out.thing, ctypes.byref(stream))
            kinds = ctypes.c_uint32, ctypes.c_void_p, ctypes.c_void_p
            try:
                _call(writer, _SET_INPUT, kinds, stream, into.thing, steady)
            except CannotWrite:
                _call(writer, _SET_INPUT, kinds, stream, into.thing, None)
        except CannotWrite as exc:
            if str(exc).endswith(('c00d5212', 'c00d36b4', '80040154')):     # no such codec, not accepted, not registered
                raise CannotWrite('no_encoder') from exc
            raise
        _call(writer, _BEGIN, ())
        self.stream, self.hd = stream, hd

    def add(self, frame):
        data = nv12(frame, self.hd)
        buffer, sample = ctypes.c_void_p(), ctypes.c_void_p()
        _check(self.plat.MFCreateMemoryBuffer(ctypes.c_uint32(data.nbytes), ctypes.byref(buffer)), 'MFCreateMemoryBuffer')
        try:
            to = ctypes.c_void_p()
            _call(buffer, _LOCK, (ctypes.c_void_p, ctypes.c_void_p, ctypes.c_void_p), ctypes.byref(to), None, None)
            ctypes.memmove(to, data.ctypes.data, data.nbytes)
            _call(buffer, _UNLOCK, ())
            _call(buffer, _SET_LENGTH, (ctypes.c_uint32,), data.nbytes)
            _check(self.plat.MFCreateSample(ctypes.byref(sample)), 'MFCreateSample')
            _call(sample, _ADD_BUFFER, (ctypes.c_void_p,), buffer)
            at = [round(k * 1e7 / self.rate) for k in (self.n, self.n + 1)]
            _call(sample, _SET_TIME, (ctypes.c_int64,), at[0])
            _call(sample, _SET_DURATION, (ctypes.c_int64,), at[1] - at[0])
            _call(self.writer, _WRITE, (ctypes.c_uint32, ctypes.c_void_p), self.stream, sample)
            self.n += 1
        finally:
            for thing in sample, buffer:
                if thing:
                    _call(thing, _RELEASE, ())

    def end(self, whole):
        try:
            if whole:
                _call(self.writer, _FINALIZE, ())
        finally:
            self._leave()

    def _leave(self):
        while self._mine:
            thing = self._mine.pop()
            if thing:
                try:
                    _call(thing, _RELEASE, ())
                except CannotWrite:             # (it returns a count, not a code)
                    pass
        if self.plat is not None:
            self.plat.MFShutdown()
            self.plat = None
        if self._com:
            self.ole.CoUninitialize()
            self._com = False
