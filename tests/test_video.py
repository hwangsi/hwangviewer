"""Tests for films in DICOM files (MPEG-2, H.264, H.265).  Without Qt: only its FFmpeg is used.

    python -m unittest discover -s tests
"""

import os
import random
import shutil
import sys
import tempfile
import threading
import unittest
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import numpy as np                                                       # noqa: E402
import hv_anonymize as hva                                               # noqa: E402
import hv_dicom as hd                                                    # noqa: E402
import hv_library                                                        # noqa: E402
import hv_video as hv                                                    # noqa: E402
import pydicom                                                           # noqa: E402
from films import COLUMNS, FRAMES, RATE, ROWS, film, number_of           # noqa: E402
from make_dicom import region, write_film, write_us                      # noqa: E402

KINDS = {'mpeg2': 100, 'mpeg2_ps': 100, 'mpeg2_ts': 101, 'h264': 102, 'h264_ts': 102, 'h264_mp4': 103,
         'h264_open': '102.1', 'h264_709': 102, 'hevc_ts': 107, 'hevc_10': 108}


class Films(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='hvfilms-')
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.addCleanup(hv.close_films)

    def path(self, name='a.dcm'):
        return os.path.join(self.tmp, name)

    def images(self, path):
        return hd.images_of(*hd._read_dicom_header(path))

    def read(self, image, **how):
        return hd._read_pixel_array(*hd._pixel_args(image), **how)

    def write(self, kind='h264_ts', name='a.dcm', **how):
        write_film(self.path(name), film(kind), KINDS[kind], **how)
        return self.images(self.path(name))

    # ── every kind of film ──
    def test_every_frame_of_every_kind(self):
        for kind in KINDS:
            with self.subTest(kind):
                images = self.write(kind, pieces=1 if kind < 'h264_ts' else 3)
                self.assertEqual(len(images), FRAMES)
                self.assertTrue(all(hd.is_clip(ds) and ds.rate == RATE for _path, ds in images))
                order = list(range(FRAMES))
                for numbers in (order, order[::-1], random.Random(1).sample(order, FRAMES)):
                    self.assertEqual([number_of(self.read(images[k])) for k in numbers], numbers)
                picture = self.read(images[7])
                self.assertEqual((picture.shape, picture.dtype), ((ROWS, COLUMNS, 3), np.uint8))
                for k, colour in enumerate(((255, 0, 0), (0, 255, 0), (0, 0, 255))):
                    got = picture[44:52, 32 * k + 12:32 * k + 20].reshape(-1, 3).mean(axis=0)
                    self.assertLess(np.abs(got - colour).max(), 14, (kind, colour, got))

    def test_a_frame_alone_is_the_same_as_in_its_turn(self):
        """... and the same in a worker, and for one who asks without the header."""
        for kind in ('mpeg2', 'h264_open', 'hevc_ts'):
            images = self.write(kind)
            there = [self.read(image) for image in images]
            for k in (0, 1, 13, 25, 39, 12):
                hv.close_films()
                np.testing.assert_array_equal(self.read(images[k]), there[k])
                np.testing.assert_array_equal(self.read(images[k], without_qt=True), there[k])
                np.testing.assert_array_equal(hd._read_pixel_array(images[k][0], k), there[k])

    def test_many_ask_at_once(self):
        films = [self.write(kind, f'{kind}.dcm') for kind in ('mpeg2', 'h264', 'h264_mp4', 'hevc_ts', 'hevc_10')]
        wrong = []

        def ask(seed):
            pick = random.Random(seed)
            for _ in range(60):
                k = pick.randrange(FRAMES)
                picture = self.read(pick.choice(films)[k])
                if picture is None or number_of(picture) != k:
                    wrong.append(k)
        threads = [threading.Thread(target=ask, args=(seed,)) for seed in range(6)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(wrong, [])
        self.assertLessEqual(len(hv._films), hv._FILMS)

    def test_grey(self):
        images = self.write(tags=dict(PhotometricInterpretation='MONOCHROME2', SamplesPerPixel=1))
        picture = self.read(images[5])
        self.assertEqual((picture.shape, picture.dtype), ((ROWS, COLUMNS), np.float32))
        self.assertEqual(number_of(picture), 5)

    # ── what the header says, and what is so ──
    def test_the_film_knows_better_how_many_frames_it_has(self):
        for said in (1, 12, 4000):
            images = self.write(frames=said)
            self.assertEqual(len(images), FRAMES)
            self.assertEqual(number_of(self.read(images[-1])), FRAMES - 1)
        path = self.path()
        ds = pydicom.dcmread(path)
        del ds.NumberOfFrames, ds.FrameTime
        ds.save_as(path)
        images = self.images(path)
        self.assertEqual((len(images), images[0][1].rate), (FRAMES, RATE))
        with mock.patch.object(hd, '_FILM_READ_WHOLE', 1000):               # a large one is not read for that
            self.assertEqual(len(self.write(frames=30)), 30)
            self.assertEqual(hd.middle_frame(*images[0]), 0)
            self.assertEqual(len(self.write(frames=90)), 90)
            self.assertIsNone(self.read(self.images(path)[60]))
        self.assertEqual(hd.middle_frame(*images[0]), 20)

    def test_a_scale_is_for_the_pixels_it_speaks_of(self):
        tags = dict(PixelSpacing=[0.5, 0.5], SequenceOfUltrasoundRegions=[region(0, 0, 95, 63)])
        ds = self.write(tags=dict(PixelSpacing=[0.5, 0.5]))[3][1]
        self.assertEqual(hd.scale_between(ds, (5, 5), (20, 20)), (0.5, 0.5))
        ds = self.write(tags=tags)[3][1]
        self.assertEqual(hd.scale_between(ds, (5, 5), (20, 20)), (0.5, 0.5))
        image = self.write(tags=tags, rows=128, columns=192)[3]
        self.assertEqual(hd.scale_between(image[1], (5, 5), (20, 20)), (None, None))
        self.assertEqual((image[1].Rows, image[1].Columns), (ROWS, COLUMNS))
        self.assertEqual(self.read(image).shape[:2], (ROWS, COLUMNS))

    # ── files that are not in order ──
    def test_damaged_ones(self):
        """Nothing is shown that is not there, and nothing else breaks."""
        good = film('h264_ts')
        for data in (b'', b'not really a film ', b'\0' * 5000, good[:188], bytes(random.Random(2).randbytes(9000)),
                     b'#EXTM3U\n#EXT-X-TARGETDURATION:9\n/etc/hosts\n', b'ffconcat version 1.0\nfile /etc/hosts\n',
                     b'RIFF\x10\0\0\0AVI LIST', b'\x1aE\xdf\xa3' + b'\0' * 400, film('h264_mp4')[:2000]):
            write_film(self.path(), data or b'\0\0', 102)
            header = hd._read_dicom_header(self.path())
            self.assertEqual(header[1].film, (0, None, 0, 0), data[:20])
            (_path, ds), = images = hd.images_of(*header)
            self.assertTrue(hd.is_video(ds))
            self.assertFalse(hd.is_clip(ds))
            self.assertIsNone(self.read(images[0]))
            self.assertIsNone(hd._thumbnail(self.path()))

    def test_one_that_ends_too_early_or_lacks_a_part(self):
        for kind in ('mpeg2_ts', 'h264_ts', 'hevc_ts'):
            data = film(kind)
            middle = len(data) // 188 // 2 * 188
            write_film(self.path(), data[:middle], KINDS[kind])
            images = self.images(self.path())
            self.assertTrue(8 < len(images) < FRAMES, (kind, len(images)))
            self.assertEqual([number_of(self.read(i)) for i in images[:-3]], list(range(len(images) - 3)))
            write_film(self.path(), data[:middle] + data[middle + 188 * 8:], KINDS[kind])
            images = self.images(self.path())
            first = [self.read(i) for i in images]
            self.assertEqual(number_of(first[0]), 0)
            for k in (len(images) - 1, 3, len(images) // 2):        # each time the same
                hv.close_films()
                np.testing.assert_array_equal(self.read(images[k]), first[k])

    def test_a_film_that_was_replaced_is_not_the_one_before(self):
        images = self.write('h264_ts')
        self.assertEqual(number_of(self.read(images[3])), 3)
        other = film('h264_mp4')
        write_film(self.path('b.dcm'), other, 103)
        os.replace(self.path('b.dcm'), self.path())                 # (it can be: nobody has it open)
        self.assertEqual(number_of(self.read(self.images(self.path())[9])), 9)
        os.remove(self.path())
        self.assertIsNone(self.read(images[3]))

    def test_none_is_left_open(self):
        self.write()
        self.assertEqual(len(hv._films), 1)
        kept, = hv._films.values()
        self.assertIsNone(kept._file)
        hv.close_films(1000)
        self.assertEqual(len(hv._films), 1)
        hv.close_films()
        self.assertEqual((len(hv._films), kept._context, len(kept._kept)), (0, None, 0))
        self.assertEqual(number_of(kept.frame(21)), 21)             # by one who still had it
        kept.close()

    def test_one_is_let_go_of_while_somebody_reads_it(self):
        """Then whoever reads it last closes it; and only those are let go of that are meant."""
        images, others = self.write(), self.write('mpeg2', 'b.dcm')
        self.read(images[0]), self.read(others[0])
        mine, other = (next(f for f in hv._films.values() if f.path == path) for path in (self.path(), self.path('b.dcm')))
        real, inside, go = hv.Film.frame, threading.Event(), threading.Event()

        def late(film, number):
            inside.set()
            go.wait(10)
            return real(film, number)
        got = []
        with mock.patch.object(hv.Film, 'frame', late):
            reading = threading.Thread(target=lambda: got.append(self.read(images[21])))
            reading.start()
            self.assertTrue(inside.wait(10))
            hv.close_films(paths={self.path()})
            self.assertEqual((list(hv._films.values()), mine._context), ([other], None))
            self.assertIsNotNone(other._context)
            go.set()
            reading.join(10)
        self.assertEqual(number_of(got[0]), 21)
        self.assertEqual((mine._context, mine._file, len(mine._kept)), (None, None, 0))
        self.assertEqual(number_of(self.read(images[22])), 22)      # by a new one
        self.assertEqual(len(hv._films), 2)

    def test_a_kind_that_this_ffmpeg_does_not_know(self):
        """It is not left to guess which of all its formats the file might be."""
        images = self.write()
        hv.close_films()
        av = hv._ffmpeg()
        with mock.patch.object(av, 'av_find_input_format', return_value=None) as asked, \
                mock.patch.object(av, 'avformat_open_input', side_effect=AssertionError('it was opened')) as opened:
            self.assertIsNone(self.read(images[3]))
        self.assertEqual((asked.call_count, opened.call_count), (1, 0))
        hv.close_films()
        self.assertEqual(number_of(self.read(images[3])), 3)

    # ── the rest of the program ──
    def test_thumbnail(self):
        self.write()
        width, height, data = hd._thumbnail(self.path())
        picture = np.frombuffer(data, np.uint8).reshape(height, width, 3)
        self.assertEqual(round(width / height, 1), 1.5)
        self.assertLess(np.abs(picture[height * 3 // 4, width // 6].astype(int) - (255, 0, 0)).max(), 14)

    def test_the_library_and_what_leaves_it(self):
        folder = os.path.join(self.tmp, 'films')
        write_film(os.path.join(folder, 'a.dcm'), film('h264_ts'), 102, series_number=1)
        write_film(os.path.join(folder, 'b.dcm'), b'nothing ', 102, series_number=2)
        library = hv_library.Library(self.path('library.db'))
        self.addCleanup(library.close)
        root = library.add_root(folder)[0]
        library.scan_root(root)
        self.assertEqual(len(library.studies()), 2)
        # A de-identified copy is not made: nobody has looked for names in it.
        ds = pydicom.dcmread(os.path.join(folder, 'a.dcm'))
        self.assertEqual(hva.why_not(ds), hva.R_KIND)
        ds.Modality = 'US'
        ds.SequenceOfUltrasoundRegions = [region(0, 0, 90, 60)]
        self.assertEqual(hva.why_not(ds), hva.R_KIND)

    def test_others_do_without_it(self):
        """FFmpeg is loaded for a film and for nothing else."""
        import subprocess
        write_us(self.path(), frames=3)
        code = ("import sys; sys.path.insert(0, sys.argv[1]); import hv_dicom as hd; "
                "hd._thumbnail(sys.argv[2]); print('hv_video' in sys.modules)")
        top = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        out = subprocess.run([sys.executable, '-c', code, top, self.path()], capture_output=True, text=True, timeout=60)
        self.assertEqual(out.stdout.strip(), 'False', out.stderr)


class Packed(unittest.TestCase):
    """In the EXE the libraries are in one file, to be unpacked when the first film is opened."""

    def test_they_are_unpacked_once(self):
        import zipfile
        top = tempfile.mkdtemp(prefix='hvpacked-')
        self.addCleanup(shutil.rmtree, top, ignore_errors=True)
        with zipfile.ZipFile(os.path.join(top, hv.PACKED), 'w') as z:
            z.writestr('avcodec-63.dll', b'one')
        with mock.patch.object(sys, '_MEIPASS', top, create=True):
            at = hv._folder()
            self.assertEqual((at, os.listdir(at)), (os.path.join(top, 'video'), ['avcodec-63.dll']))
            with open(os.path.join(at, 'avcodec-63.dll'), 'wb') as f:
                f.write(b'in use')
            self.assertEqual(hv._folder(), at)
            with open(os.path.join(at, 'avcodec-63.dll'), 'rb') as f:
                self.assertEqual(f.read(), b'in use')
            # Two processes at once: whoever comes second uses what the first has made.
            shutil.rmtree(at)

            def slower(a, b):
                shutil.copytree(a, b)
                raise OSError('there already')
            with mock.patch.object(hv.os, 'rename', slower):
                self.assertEqual(hv._folder(), at)
        self.assertEqual(sorted(hv._LIBRARIES), ['avcodec', 'avformat', 'avutil', 'swresample', 'swscale'])


if __name__ == '__main__':
    unittest.main()
