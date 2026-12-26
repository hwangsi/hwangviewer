"""Tests for the JPEG decoder of the viewer's own process.

    python -m unittest discover -s tests
"""

import contextlib
import functools
import os
import sys
import tempfile
import unittest
import warnings
from unittest import mock

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    from PyQt6.QtCore import QBuffer, QIODevice
    from PyQt6.QtGui import QImage, QImageWriter
    import hv_jpeg
    HAVE_QT = True
except ImportError:
    HAVE_QT = False

import hv_dicom as hd                                                    # noqa: E402
from make_dicom import us_frame, write_us                                # noqa: E402
import libjpeg                                                           # noqa: E402
import pydicom                                                           # noqa: E402
from pydicom.data import get_testdata_file                               # noqa: E402
from pydicom.pixels import get_decoder                                   # noqa: E402
from pydicom.uid import JPEGBaseline8Bit, JPEGExtended12Bit              # noqa: E402

RGB_IDS = {1: 82, 2: 71, 3: 66}


def jpeg(rgb, grey=False, quality=95):
    """As Qt writes it: YCbCr with a JFIF marker; the colours at half the size
    below a quality of 90 or so."""
    rows, columns = rgb.shape[:2]
    rgb = np.ascontiguousarray(rgb)
    image = QImage(rgb.tobytes(), columns, rows, 3 * columns, QImage.Format.Format_RGB888)
    if grey:
        image = image.convertToFormat(QImage.Format.Format_Grayscale8)
    out = QBuffer()
    out.open(QIODevice.OpenModeFlag.WriteOnly)
    image.save(out, 'JPEG', quality)
    return bytes(out.data())


def without_jfif(data):
    assert data[2:4] == b'\xff\xe0'
    return data[:2] + data[4 + int.from_bytes(data[4:6], 'big'):]


def adobe(transform):
    return lambda data: data[:2] + hv_jpeg._ADOBE_RGB[:-1] + bytes([transform]) + without_jfif(data)[2:]


def cut_off(data):
    return data[:len(data) * 2 // 3]


# The digits, 5 x 7 pixels each: there are no fonts on Qt's offscreen platform on Windows.
_DIGITS = ('0E11131519110E', '040C040404040E', '0E11010204081F', '1F02040201110E', '02060A121F0202',
           '1F101E0101110E', '0608101E11110E', '1F010204080808', '0E11110E11110E', '0E11110F01020C')


@functools.lru_cache(maxsize=None)
def damaged(quality, k=0):
    """A progressive JPEG, 320 x 240, of twelve lines of numbers over speckle.
    A third of its first scan, which has the coarse picture, is gone.  Qt makes
    something of all of these; this is the k-th that pylibjpeg can decode too."""
    for seed in range(1000):
        data = _damaged(quality, seed)
        with contextlib.suppress(RuntimeError):
            libjpeg.decode(data)
            k -= 1
            if k < 0:
                return data


def _damaged(quality, seed):
    rng = np.random.default_rng(seed)
    rgb = np.repeat(np.clip(rng.normal(45, 14, (240, 320, 1)), 0, 255).astype(np.uint8), 3, 2)
    for line in range(12):
        colour = ((255, 255, 255), (255, 220, 90), (255, 80, 80))[line % 3]
        for n, digit in enumerate(rng.integers(0, 10, 22)):
            glyph = np.array([[c == '1' for c in f'{row:05b}'] for row in bytes.fromhex(_DIGITS[digit])])
            y, x = 3 + 20 * line, 4 + (13 * line) % 40 + 12 * n
            rgb[y:y + 14, x:x + 10][np.kron(glyph, np.ones((2, 2), bool))] = colour
    out = QBuffer()
    out.open(QIODevice.OpenModeFlag.WriteOnly)
    writer = QImageWriter(out, b'jpeg')
    writer.setQuality(quality)
    writer.setProgressiveScanWrite(True)
    writer.write(QImage(rgb.tobytes(), 320, 240, 960, QImage.Format.Format_RGB888))
    data = bytearray(bytes(out.data()))
    begin = data.index(b'\xff\xda')
    begin = end = begin + 2 + int.from_bytes(data[begin + 2:begin + 4], 'big')
    while data[end] != 0xFF or data[end + 1] == 0:
        end += 1
    third = (end - begin) // 3
    data[begin + third:begin + 2 * third] = bytes(third)
    return bytes(data)


def use_pylibjpeg():
    """Undo hv_jpeg.install()."""
    for syntax in (JPEGBaseline8Bit, JPEGExtended12Bit):
        decoder = get_decoder(syntax)
        if 'hv_jpeg' in decoder.available_plugins:
            decoder.remove_plugin('hv_jpeg')


@unittest.skipUnless(HAVE_QT, "PyQt6 is not installed")
class Jpeg(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory(prefix='hvjpeg-', ignore_cleanup_errors=True)
        self.addCleanup(folder.cleanup)
        self.folder = folder.name
        # A window opened by another test may have installed it already.
        use_pylibjpeg()
        self.addCleanup(use_pylibjpeg)
        self.by_qt = []
        real = hv_jpeg._by_qt

        def watched(src, runner):
            frame = real(src, runner)
            self.by_qt.append(frame is not None)
            return frame
        patch = mock.patch.object(hv_jpeg, '_by_qt', watched)
        patch.start()
        self.addCleanup(patch.stop)

    def read(self, path, frame=None):
        """-> (by pylibjpeg, as in the viewer, whether that was Qt)"""
        with warnings.catch_warnings():
            warnings.simplefilter('ignore')               # (what pydicom thinks of the header)
            use_pylibjpeg()
            old = hd._read_pixel_array(path, frame)
            hv_jpeg.install()
            del self.by_qt[:]
            new = hd._read_pixel_array(path, frame)
        return old, new, all(self.by_qt) and bool(self.by_qt)

    def write(self, change=lambda data: data, colour='YBR_FULL_422', **kwargs):
        path = os.path.join(self.folder, 'a.dcm')
        write_us(path, colour=colour, compress=lambda rgb: change(jpeg(rgb, colour == 'MONOCHROME2')), **kwargs)
        return path

    def test_public_samples(self):
        """All the ways of saying which colours these are."""
        for name, qt in (('SC_rgb_jpeg_dcmtk.dcm', True), ('SC_rgb_dcmtk_+eb+cr.dcm', True),
                         ('SC_rgb_dcmtk_+eb+cy+s2.dcm', True), ('SC_rgb_dcmtk_+eb+cy+np.dcm', True),
                         ('SC_rgb_jpeg_app14_dcmd.dcm', True), ('SC_rgb_jpeg_lossy_gdcm.dcm', True),
                         ('SC_jpeg_no_color_transform.dcm', True), ('SC_jpeg_no_color_transform_2.dcm', True),
                         ('SC_rgb_small_odd_jpeg.dcm', True), ('examples_ybr_color.dcm', True),
                         ('JPGExtended.dcm', False)):                    # 12 bits
            path = get_testdata_file(name, download=False)
            if not path:
                continue
            with self.subTest(name):
                old, new, was_qt = self.read(path)
                self.assertEqual(was_qt, qt)
                self.assertEqual(new.shape, old.shape)
                self.assertLessEqual(np.abs(new.astype(float) - old).max(), 3 if qt else 0)

    def test_what_the_file_says_about_its_colours(self):
        for header, change, qt in (
                ('YBR_FULL_422', lambda d: d, True), ('YBR_FULL_422', without_jfif, True),
                ('YBR_FULL', adobe(1), True), ('RGB', lambda d: d, True),    # (JFIF: the header is wrong)
                ('RGB', without_jfif, True), ('RGB', adobe(0), True),
                ('RGB', adobe(1), False), ('YBR_FULL', adobe(0), False),     # they contradict each other
                ('YBR_PARTIAL_422', lambda d: d, False)):
            with self.subTest(header, change=change):
                old, new, was_qt = self.read(self.write(change, colour=header))
                self.assertEqual(was_qt, qt)
                self.assertLessEqual(np.abs(new.astype(float) - old).max(), 4 if qt else 0)

    def test_the_letters_rgb_for_names(self):
        def named(data):
            data = bytearray(without_jfif(data))
            sof, sos = data.index(b'\xff\xc0'), data.index(b'\xff\xda')
            for k in range(3):
                data[sof + 10 + 3 * k] = data[sos + 5 + 2 * k] = b'RGB'[k]
            return bytes(data)
        old, new, was_qt = self.read(self.write(named))
        self.assertTrue(was_qt)
        self.assertLessEqual(np.abs(new.astype(float) - old).max(), 4)

    def test_all_frames_of_a_clip_at_once(self):
        for change in (lambda d: d, without_jfif):
            path = self.write(change, frames=4)
            hv_jpeg.install()
            with warnings.catch_warnings():
                warnings.simplefilter('ignore')
                frames = pydicom.dcmread(path).pixel_array
            self.assertEqual(self.by_qt, [True] * 4)
            del self.by_qt[:]
            for k in range(4):
                self.assertLess(np.abs(frames[k].astype(float) - us_frame(k)).mean(), 2, k)

    def test_colours_stored_at_half_the_size(self):
        """The two make up the missing ones differently: only where the colour
        changes, and hardly any brighter or darker."""
        rgb = np.zeros((120, 160, 3), np.uint8)
        for k, colour in enumerate(((255, 0, 0), (0, 255, 0), (0, 0, 255), (255, 255, 0), (255, 255, 255))):
            rgb[:, 10 + 30 * k:13 + 30 * k] = rgb[10 + 20 * k:12 + 20 * k] = colour
        rgb[90:, 80:] = (200, 60, 40)
        data = jpeg(rgb, quality=75)
        frame = data.index(b'\xff\xc0')
        self.assertEqual([data[frame + 11 + 3 * k] for k in range(3)], [0x22, 0x11, 0x11])
        path = os.path.join(self.folder, 'half.dcm')
        write_us(path, colour='YBR_FULL_422', compress=lambda _: data)
        old, new, was_qt = self.read(path)
        self.assertTrue(was_qt)
        apart = np.abs(new.astype(float) - old)
        self.assertLessEqual(apart.max(), 64)
        self.assertLessEqual(apart.mean(), 2)
        self.assertLessEqual(apart[100:, 100:].max(), 3)                 # one colour all around
        self.assertLessEqual(np.abs((new.astype(float) - old) @ (.299, .587, .114)).max(), 12)

    def test_grey(self):
        old, new, was_qt = self.read(self.write(colour='MONOCHROME2', frames=3), 1)
        self.assertTrue(was_qt)
        self.assertEqual((new.dtype, new.shape), (np.float32, old.shape))
        self.assertLessEqual(np.abs(new - old).max(), 1)

    def test_rows_of_every_length(self):
        for columns in (160, 161, 162, 163):                             # (Qt fills them up to 4 bytes)
            for colour in ('YBR_FULL_422', 'MONOCHROME2'):
                if columns % 2 and colour != 'MONOCHROME2':
                    colour = 'YBR_FULL'
                old, new, was_qt = self.read(self.write(colour=colour, columns=columns))
                self.assertTrue(was_qt)
                self.assertLessEqual(np.abs(new.astype(float) - old).mean(), 1, columns)

    def test_cut_off_or_of_another_size_is_left_to_pylibjpeg(self):
        old, new, was_qt = self.read(self.write(cut_off))
        self.assertFalse(was_qt)
        np.testing.assert_array_equal(new, old)
        path = self.write()
        ds = pydicom.dcmread(path)
        ds.Rows = 100
        ds.save_as(path)
        old, new, was_qt = self.read(path)
        self.assertFalse(was_qt)

        self.assertIsNone(hv_jpeg._look_at(jpeg(us_frame(0)).replace(b'\xff\xc0\x00\x11\x08', b'\xff\xc1\x00\x11\x0c')))
        self.assertIsNotNone(hv_jpeg._look_at(jpeg(us_frame(0))))

    def test_without_qt(self):
        """What has to be the same in every process is not decoded by Qt here either."""
        for frames in (1, 3):
            for matters, colour, change in ((True, 'YBR_FULL_422', lambda _: damaged(75)),
                                            (True, 'YBR_FULL_422', lambda _: damaged(95)),
                                            (False, 'YBR_FULL_422', lambda rgb: jpeg(rgb, quality=75)),
                                            (False, 'MONOCHROME2', lambda rgb: jpeg(rgb, True))):
                with self.subTest(frames=frames, colour=colour, matters=matters):
                    path = os.path.join(self.folder, 'a.dcm')
                    write_us(path, colour=colour, frames=frames, compress=change, rows=240, columns=320)
                    args = hd._pixel_args(hd.images_of(*hd._read_dicom_header(path))[-1])
                    ways = [args]                            # and when the file has to be read anew
                    if frames > 1:
                        ways += [(path, 2), (path, 2, {**args[2], 'at': None})]
                    for way in ways:
                        use_pylibjpeg()
                        plain = hd._read_pixel_array(*way)
                        hv_jpeg.install()
                        del self.by_qt[:]
                        np.testing.assert_array_equal(hd._read_pixel_array(*way, without_qt=True), plain)
                        self.assertEqual(self.by_qt, [])
                        here = hd._read_pixel_array(*way)
                        self.assertEqual(self.by_qt, [True])
                    self.assertEqual(np.abs(here.astype(float) - plain).max() > 100, matters)
        for name in ('MR_small_RLE.dcm', 'CT_small.dcm', 'MR_small_jpeg_ls_lossless.dcm'):
            path = get_testdata_file(name, download=False)
            if path:                                         # no other decoder than before
                np.testing.assert_array_equal(hd._read_pixel_array(path, without_qt=True), hd._read_pixel_array(path))

    def test_installing_it_twice(self):
        hv_jpeg.install()
        hv_jpeg.install()
        for syntax in (JPEGBaseline8Bit, JPEGExtended12Bit):
            self.assertEqual(get_decoder(syntax).available_plugins, ('hv_jpeg', 'pylibjpeg'))


if __name__ == '__main__':
    unittest.main()
