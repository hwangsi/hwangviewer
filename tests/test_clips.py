"""Tests for colour images, clips and ultrasound distances in the viewer (the
real main window).  Needs PyQt6; no display.

    python -m unittest discover -s tests
"""

import hashlib
import os
import pickle
import shutil
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import Future, ThreadPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from pathlib import Path
from unittest import mock

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    from PyQt6.QtCore import QEvent, QPoint, QPointF, Qt
    from PyQt6.QtGui import QMouseEvent
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QApplication
    import dicom_viewer as dv
    import hv_library_ui
    HAVE_QT = True
except ImportError:
    HAVE_QT = False

import numpy as np                                                       # noqa: E402
import hv_dicom as hd                                                    # noqa: E402
from films import FRAMES, film, number_of                                # noqa: E402
from make_dicom import QUARTERS, region, us_frame, write_file, write_film, write_us  # noqa: E402
from test_jpeg import jpeg                                              # noqa: E402
from qt_cleanup import close_viewer, stop_timer                          # noqa: E402
from qt_wait import Waits                                                # noqa: E402
import pydicom                                                           # noqa: E402
from pydicom.encaps import encapsulate                                   # noqa: E402
from pydicom.pixels import get_decoder                                   # noqa: E402
from pydicom.uid import JPEGBaseline8Bit, RLELossless, generate_uid      # noqa: E402


@unittest.skipUnless(HAVE_QT, "PyQt6 is not installed")
class ClipTests(Waits, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv[:1])

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='hvclips-')
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        patch = mock.patch.dict(os.environ, {
            'LOCALAPPDATA': os.path.join(self.tmp, 'local'),
            'APPDATA': os.path.join(self.tmp, 'roaming')})
        patch.start()
        self.addCleanup(patch.stop)
        patch = mock.patch.object(dv, '_program_dir', lambda: Path(self.tmp, 'program'))
        patch.start()
        self.addCleanup(patch.stop)
        # The texts the tests look for are Korean, whatever the viewer on this PC is set to.
        patch = mock.patch.object(dv.LocaleManager.instance(), '_lang', 'ko')
        patch.start()
        self.addCleanup(patch.stop)
        self.study = generate_uid()
        self.win = dv.DicomViewer()
        self.addCleanup(close_viewer, self.win)
        self.win.showNormal()
        self.win.resize(1400, 900)
        self.pump(0.05)

    def series(self, *images, number=1, folder='us', **kwargs):
        """One series: an image per dictionary of arguments for write_us."""
        uid = generate_uid()
        for k, how in enumerate(images, 1):
            write_us(os.path.join(self.tmp, folder, f'{number}-{k}.dcm'), study_uid=self.study, series_uid=uid,
                     series_number=number, instance_number=k, **{**kwargs, **how})
        return uid

    def open(self, folder='us'):
        self.assertTrue(self.win._load_path(os.path.join(self.tmp, folder)))
        self.pump(0.05)
        return self.win.viewer_grid.panels

    def colour_at(self, panel, x, y):
        """Colour on the screen at a place given as parts of the image's width and height."""
        box = panel.letterbox()
        img = panel.grab().toImage()
        r = img.devicePixelRatio()
        c = img.pixelColor(int((box.x() + box.width() * x) * r), int((box.y() + box.height() * y) * r))
        return c.red(), c.green(), c.blue()

    def frame_on_screen(self, panel):
        """Which frame the picture itself shows: us_frame draws a bar that moves."""
        img = panel._raw_pix.toImage()
        row = [img.pixelColor(x, img.height() // 2 - 5) for x in range(img.width())]
        return next(x for x, c in enumerate(row) if min(c.red(), c.green(), c.blue()) > 240)

    def text(self, panel):
        ds = panel._get_ds()
        text = dv.build_overlay(ds, *panel._virtual_idx_total())
        self.assertEqual(panel._corner_text(ds), text)          # what is on the screen is made once for a frame
        return text[2]

    # ── colour ──
    def test_colours_on_the_screen_in_copies_and_in_the_thumbnail(self):
        for k, kind in enumerate(('RGB', 'YBR_FULL_422', 'PALETTE COLOR'), 1):
            self.series(dict(colour=kind), number=k)
        panels = self.open()
        places = {'top left': (.25, .25), 'top right': (.75, .25),
                  'bottom left': (.25, .7), 'bottom right': (.75, .7)}
        self.win._toggle_tags()                               # nothing drawn over the image
        for k in range(3):
            for name, at in places.items():
                got = self.colour_at(panels[k], *at)
                self.assertLessEqual(max(abs(a - b) for a, b in zip(got, QUARTERS[name])), 3, (k, name, got))
            icon = self.win.sidebar.lw.item(k).icon().pixmap(144, 144).toImage()
            c = icon.pixelColor(icon.width() // 4, icon.height() // 4)
            self.assertLessEqual(abs(c.red() - 220) + abs(c.green() - 40) + abs(c.blue() - 20), 9)
        self.win.viewer_grid._activate(panels[0])
        self.win.copy_active()
        copied = QApplication.clipboard().pixmap().toImage()
        box, r = panels[0].letterbox(), copied.width() / panels[0].width()
        c = copied.pixelColor(int((box.x() + box.width() * .25) * r), int((box.y() + box.height() * .25) * r))
        self.assertEqual((c.red(), c.green(), c.blue()), QUARTERS['top left'])
        path = os.path.join(self.tmp, 'saved.png')
        with mock.patch.object(dv.QFileDialog, 'getSaveFileName', return_value=(path, '')):
            self.win.save_active()
        c = dv.QImage(path).pixelColor(int((box.x() + box.width() * .75) * r),
                                       int((box.y() + box.height() * .25) * r))
        self.assertEqual((c.red(), c.green(), c.blue()), QUARTERS['top right'])

    def test_a_picture_that_cannot_be_saved(self):
        """It is said, and a file of that name stays as it was."""
        self.series({})
        self.open()
        folder = os.path.join(self.tmp, 'pictures')
        os.mkdir(folder)
        old, told, bar = os.path.join(folder, 'old.gif'), [], self.win.statusBar()
        with open(old, 'wb') as f:
            f.write(b'something else')
        ways = (self.win.save_active, self.win.save_all, self.win.save_area)

        def save(path, way):
            bar.showMessage('✓  of the one before')
            told.clear()
            with mock.patch.object(dv.QFileDialog, 'getSaveFileName', return_value=(path, '')), \
                    mock.patch.object(dv.QMessageBox, 'warning', lambda _p, _t, text: told.append(text)), \
                    mock.patch.object(self.win, '_select_area_pixmap', lambda then: then(self.win.grab())):
                way()
            return bar.currentMessage()
        for way in ways:
            for name in ('old.gif', 'new.gif', 'no ending', 'a.b.xyz'):
                self.assertEqual(save(os.path.join(folder, name), way), '')
                self.assertIn(f"'{name}'", told[0])
                self.assertIn('.webp', told[0])                   # what would do
            self.assertEqual(os.listdir(folder), ['old.gif'])
            with open(old, 'rb') as f:
                self.assertEqual(f.read(), b'something else')
            # A place that cannot be written to.
            self.assertEqual(save(os.path.join(folder, 'gone', 'a.png'), way), '')
            self.assertEqual(len(told), 1)
        # Writing that fails half way leaves the old file.
        good = os.path.join(folder, 'good.PNG')
        for way in ways:
            self.assertIn(good, save(good, way))
            self.assertFalse(dv.QImage(good).isNull() or told)
        with open(good, 'rb') as f:
            before = f.read()
        with mock.patch.object(dv.QPixmap, 'save', lambda _s, out, _k: out.write(b'half') and False):
            self.assertEqual(save(good, self.win.save_all), '')
        self.assertEqual(len(told), 1)
        with open(good, 'rb') as f:
            self.assertEqual(f.read(), before)
        for kind in ('jpg', 'bmp', 'tif', 'webp'):
            path = os.path.join(folder, 'a.' + kind)
            self.assertIn(path, save(path, self.win.save_active))
            self.assertFalse(dv.QImage(path).isNull())

    def test_window_on_colours_and_reset(self):
        self.series({})
        panel = self.open()[0]
        self.assertEqual((panel.wl, panel.ww), (127.5, 255.0))
        panel.ww = 100
        panel._render()
        self.assertEqual(self.colour_at(panel, .25, .3)[1:], (0, 0))
        self.win._reset_active()
        self.assertEqual(self.colour_at(panel, .25, .3), QUARTERS['top left'])

    def test_a_colour_picture_among_ct_images(self):
        uid = generate_uid()
        folder = os.path.join(self.tmp, 'ct')
        write_us(os.path.join(folder, '2.dcm'), study_uid=self.study, series_uid=uid, instance_number=2)
        for k in (1, 3):
            write_file(os.path.join(folder, f'{k}.dcm'), study_uid=self.study, series_uid=uid, instance_number=k)
        panel = self.open('ct')[0]
        self.assertEqual(panel.idx, 1)                          # it opens at the colour one
        self.assertEqual(self.colour_at(panel, .25, .3), QUARTERS['top left'])
        wl, ww = panel.wl, panel.ww
        panel._navigate_slice(1)
        self.assertEqual((panel.wl, panel.ww), (wl, ww))
        self.assertLess(wl, 1500)
        self.assertGreater(ww, 300)                             # that of the CT images
        shown = panel._raw_pix.toImage()
        greys = {shown.pixelColor(x, 32).red() for x in range(64)}
        self.assertGreater(len(greys), 5)

    # ── frames ──
    def test_wheel_and_keys_go_through_the_frames(self):
        self.series({}, dict(frames=5, tags={'CineRate': 24}), {})
        panel = self.open()[0]
        self.assertEqual(panel.idx, 1)                          # the middle image, its first frame
        self.assertEqual(self.text(panel)[:2], ['Img 2 / 3', 'Frame 1 / 5   24 fps'])
        for k in range(1, 5):
            panel._handle_wheel(-120, Qt.KeyboardModifier.NoModifier)
            self.assertEqual(self.frame_on_screen(panel), k)
        self.assertEqual(self.text(panel)[:2], ['Img 2 / 3', 'Frame 5 / 5   24 fps'])
        QTest.keyClick(panel, Qt.Key.Key_Down)                  # on to the next image
        self.assertEqual(self.text(panel)[0], 'Img 3 / 3')
        self.assertNotIn('Frame', str(self.text(panel)))
        QTest.keyClick(panel, Qt.Key.Key_PageUp)                # the clip from its beginning
        self.assertEqual((panel.idx, self.frame_on_screen(panel)), (1, 0))
        QTest.keyClick(panel, Qt.Key.Key_PageUp)
        self.assertEqual(panel.idx, 0)
        QTest.keyClick(panel, Qt.Key.Key_PageUp)
        QTest.keyClick(panel, Qt.Key.Key_PageDown)
        self.assertEqual(panel.idx, 1)
        panel._handle_wheel(-120, Qt.KeyboardModifier.NoModifier)
        QTest.keyClick(panel, Qt.Key.Key_PageDown)
        self.assertEqual(panel.idx, 6)
        QTest.keyClick(panel, Qt.Key.Key_PageDown)
        self.assertEqual(panel.idx, 6)

    def test_no_notch_of_the_wheel_is_lost(self):
        """Notches that were turned while the window was busy arrive as one event."""
        self.series(*[{}] * 12)
        panel = self.open()[0]
        plain, ctrl = Qt.KeyboardModifier.NoModifier, Qt.KeyboardModifier.ControlModifier
        panel.idx = 0
        for delta, expected in ((-120, 1), (-360, 4), (240, 2), (-30, 3), (0, 3), (120, 2), (-12000, 11), (12000, 0)):
            panel._handle_wheel(delta, plain)
            self.assertEqual(panel.idx, expected, delta)
        before = panel.zoom
        for delta, notches in ((360, 3), (-240, 1), (0, 1), (-120, 0), (15, 1)):
            panel._handle_wheel(delta, ctrl)
            self.assertAlmostEqual(panel.zoom, before * 1.15 ** notches, places=6)

    def test_the_list_counts_images_and_clips(self):
        self.series({}, dict(frames=5), dict(frames=2), number=1)
        self.series({}, number=2)
        self.open()
        lines = [self.win.sidebar.lw.item(i).text().split('\n')[1:] for i in range(2)]
        self.assertEqual([[x.strip() for x in t] for t in lines],
                         [['3 images  US', '2 clips'], ['1 image  US']])
        self.assertIn('2 series, 4 images', self.win._session.tip)

    def test_panels_share_one_clip_or_one_series(self):
        self.series(dict(frames=9))
        self.open()
        self.win._change_layout('2x2')
        self.win._fill_grid_with_series()
        self.assertEqual([p.idx for p in self.win.viewer_grid.panels], [1, 3, 5, 7])
        self.win._close_session(self.win._session)
        self.series(dict(frames=4), dict(frames=9), dict(frames=9), {}, folder='more')
        self.open('more')
        self.win._change_layout('1x2')
        self.win._fill_grid_with_series()
        self.assertEqual([p.idx for p in self.win.viewer_grid.panels], [4, 13])     # images 2 and 3

    def test_page_down_on_the_last_clip_does_not_go_back_to_its_beginning(self):
        self.series({}, dict(frames=5))
        panel = self.open()[0]
        panel.show_frame(3)
        QTest.keyClick(panel, Qt.Key.Key_PageDown)
        self.assertEqual(panel.idx, 3)

    def test_the_thumbnail_is_the_middle_frame(self):
        self.series({}, dict(frames=9), {})
        with mock.patch.object(dv, '_thumbnail', return_value=None) as made:
            self.open()
        self.assertEqual(made.call_args.args[:2], (os.path.join(self.tmp, 'us', '1-2.dcm'), 4))

    def test_images_of_another_shape_are_put_where_they_belong(self):
        self.series(dict(columns=160), dict(columns=60), number=1)
        self.series({}, number=2)
        panel = self.open()[0]
        grid = self.win.viewer_grid
        grid.set_image_offset(-60, 0)                           # images moved towards the middle
        for step in (-1, 1):
            panel._navigate_slice(step)
            self.pump(0.01)
            now = [(p._paint_offset_x, p.x()) for p in grid.panels]
            grid._relayout_panels()
            self.assertEqual([(p._paint_offset_x, p.x()) for p in grid.panels], now)

    def test_a_beating_heart_beside_another_series_of_the_same_plane(self):
        """All frames of a cine image are in one place: a panel that follows by
        position would always go to the first one."""
        place = {'ImagePositionPatient': [0, 0, 6], 'ImageOrientationPatient': [1, 0, 0, 0, 1, 0],
                 'PixelSpacing': [1, 1], 'CineRate': 25}
        for number in (1, 2):
            self.series(dict(frames=8, tags=place, colour='MONOCHROME2'), number=number)
        a, b = self.open()[:2]
        self.win.sync_manager.ctrl_toggle(a)
        self.win.sync_manager.ctrl_toggle(b)
        for k in (1, 2, 3):
            a._navigate_slice(1)
            self.assertEqual((a.idx, b.idx), (k, k))
        b.set_crosshair_from_world(dv.hv_look.plane_of(a._get_ds()).at(20.5, 20.5))      # cross-reference
        self.assertEqual((b.idx, b._crosshair), (3, (20.5, 20.5)))               # the centre of that pixel
        b.sync_scroll_to_world(a._slice_centers[0])
        self.assertEqual(b.idx, 3)

    # ── playing ──
    def clip(self, *before, frames=12, rate=40, **more):
        self.series(*before, dict(frames=frames, tags={'CineRate': rate}), **more)
        panel = self.open(more.get('folder', 'us'))[0]
        if before:
            panel._navigate_slice(9, images=True)
        return panel

    def watch(self, panel, seconds):
        """Frames as they appear, in order."""
        seen, end = [panel.idx], time.time() + seconds
        while time.time() < end:
            self.app.processEvents()
            if panel.idx != seen[-1]:
                seen.append(panel.idx)
            time.sleep(0.001)
        return seen

    def test_it_plays_round_and_round_at_the_recorded_rate(self):
        panel = self.clip(rate=40)
        self.assertEqual(self.win._always_actions.count(None), 0)
        play = next(a for a in self.win.findChildren(dv.QAction) if a.shortcut().toString() == 'S')
        play.trigger()
        self.assertTrue(panel.player.on)
        begin = time.perf_counter()
        turns, last = 0, panel.idx
        while time.perf_counter() - begin < 1.0:
            self.app.processEvents()
            if panel.idx != last:
                turns += (panel.idx - last) % 12
                last = panel.idx
            time.sleep(0.001)
        self.assertGreaterEqual(turns, 30)                      # 40, on a computer that keeps up
        self.assertLessEqual(turns, 42)                         # never faster
        self.assertEqual(self.frame_on_screen(panel), panel.idx)
        play.trigger()
        self.assertFalse(panel.player.on)
        self.assertEqual(len(self.watch(panel, 0.15)), 1)

    def test_the_memory_limit_holds_while_it_plays(self):
        with mock.patch.object(dv.DicomPanel, '_CACHE_MAX_SLICES', 10):
            panel = self.clip(frames=30, rate=200)
            panel.player.start()
            most = 0
            rounds, last = 0, panel.idx
            end = time.time() + 10
            while rounds < 2 and time.time() < end:
                self.app.processEvents()
                most = max(most, len(panel._pixel_cache) + len(panel._prefetch))
                rounds += panel.idx < last
                last = panel.idx
            self.assertEqual(rounds, 2)
            self.assertLessEqual(most, 10)
            self.assertLessEqual(len(panel._prefetch), panel._PREFETCH_PLAYING)

    def test_slow_decoding_slows_it_down_and_skips_nothing(self):
        real = hd.read_pixels

        def slow(*args):
            time.sleep(0.05)
            return real(*args)
        panel = self.clip(rate=100, frames=30)
        panel._reset_pixel_cache()
        with mock.patch.object(dv, 'read_pixels', slow):
            panel.player.start()
            self.pump_until(lambda: panel.idx > 5)
            panel.player.stop()
            self.pump(0.1)
        # Which frames appear and when, by a clock of our own: on a busy computer
        # the timer is late, and then frames are left out as they should be.
        now, player = 1000.0, panel.player
        first, seen, ticks = panel.idx, [panel.idx], []

        def ready(idx):                 # four at a time, every 50 ms: 80 per second
            return (idx - first) % 30 - (seen[-1] - first) % 30 + len(seen) - 1 <= int((now - 1000) / 0.05) * 4
        with mock.patch.object(dv, 'time', mock.Mock(wraps=time, perf_counter=lambda: now)), \
                mock.patch.object(player, '_timer', mock.Mock(start=ticks.append)), \
                mock.patch.object(panel, 'is_ready', ready):
            player.start()
            while now < 1000.6:
                now += ticks[-1] / 1000
                player._tick()
                if panel.idx != seen[-1]:
                    seen.append(panel.idx)
            player.stop()
        self.assertEqual(seen, [(first + k) % 30 for k in range(len(seen))])
        self.assertGreater(len(seen), 42)
        self.assertLess(len(seen), 52)

    def test_kinds_that_block_the_program_are_decoded_elsewhere(self):
        self.series(dict(frames=30, compress=RLELossless, tags={'CineRate': 100}), {}, {}, folder='rle')
        self.series(dict(compress=RLELossless), dict(compress=RLELossless), folder='stills')
        elsewhere = ThreadPoolExecutor(1)
        self.addCleanup(elsewhere.shutdown)
        workers = mock.Mock(submit=mock.Mock(side_effect=lambda f, *args: elsewhere.submit(
            f, *pickle.loads(pickle.dumps(args)))))
        with mock.patch.object(dv, '_POOL', workers), mock.patch.object(dv, '_ensure_pool_warm'), \
                mock.patch.object(dv, '_pool_last_used', time.monotonic()):
            panel = self.open('rle')[0]
            panel._navigate_slice(-9, images=True)
            workers.submit.reset_mock()
            panel.player.start()
            self.pump_until(lambda: panel.idx > 5)
            self.assertGreater(workers.submit.call_count, 5)
            self.assertEqual(self.frame_on_screen(panel), panel.idx)
            workers.submit.side_effect = BrokenProcessPool     # and if a worker has died:
            self.pump_until(lambda: panel.idx < 5)             # it goes on without
            self.pump_until(lambda: panel.idx > 5)
            self.assertIsNone(dv._POOL)
            panel.player.stop()
        for folder, slow in (('stills', True), ('jpeg', False), ('us', False)):
            if folder == 'jpeg':
                self.series(dict(frames=9, colour='YBR_FULL', compress=jpeg), folder=folder)
            elif folder == 'us':
                self.series(dict(frames=9), folder=folder)
            panel = self.open(folder)[0]
            with mock.patch.object(dv, '_POOL', workers), \
                    mock.patch.object(dv, '_pool_last_used', time.monotonic()):
                workers.submit.reset_mock()
                self.assertEqual(hd.is_slow(panel._get_ds()), slow)
                panel._reset_pixel_cache()
                panel._schedule_prefetch()
                self.assertTrue(panel._prefetch)
                workers.submit.assert_not_called()

    def test_the_workers_are_called_for_a_slow_clip(self):
        """Whenever something is to be read: they go home after a few idle minutes."""
        with mock.patch.object(dv, '_ensure_pool_warm') as warm, mock.patch.object(dv, '_POOL', None):
            for how, called in (({}, False), (dict(compress=RLELossless), True)):
                def was_called():
                    self.pump(0.02)
                    self.assertEqual(warm.called, called)
                    warm.reset_mock()
                    panel._reset_pixel_cache()
                panel = self.clip(folder='slow' if called else 'us', frames=60, **how)
                was_called()                                    # opened
                panel._navigate_slice(1)
                was_called()                                    # paged with the wheel
                panel.player.start()
                was_called()
                self.win._show_library(True)
                self.pump(0.05)
                panel._reset_pixel_cache()
                warm.reset_mock()
                self.win._show_library(False)                   # back again: it goes on playing
                was_called()
                panel.player.stop()
                for k in range(60):
                    panel._pixel_cache[k] = panel._get_pixel(0)
                warm.reset_mock()
                panel.player.start()
                self.pump(0.05)
                warm.assert_not_called()                        # nothing to read
                panel.player.stop()

    def test_paging_does_not_wait_for_workers_that_are_starting(self):
        for how, waits in ((dict(compress=RLELossless), False), ({}, True)):
            panel = self.clip(folder='us' if waits else 'slow', **how)
            panel._reset_pixel_cache()
            late = Future()
            late.set_running_or_notify_cancel()
            timer = threading.Timer(0.8, late.set_result, [
                (np.zeros((4, 4), np.float32), dv.stamp_of(panel.series[5][0]))])
            timer.start()
            self.addCleanup(stop_timer, timer)
            panel._prefetch[5] = late
            begin = time.perf_counter()
            arr = panel._get_pixel(5)
            self.assertEqual(time.perf_counter() - begin > 0.75, waits)     # a disk that takes long is waited for
            self.assertEqual(arr.shape == (4, 4), waits)

    def test_the_viewer_decodes_jpeg_with_qt(self):
        self.assertEqual(get_decoder(JPEGBaseline8Bit).available_plugins, ('hv_jpeg', 'pylibjpeg'))

    def test_slow_drawing_leaves_frames_out_and_keeps_the_speed(self):
        panel = self.clip(rate=100, frames=30)
        for k in range(30):
            panel._get_pixel(k)                                 # all decoded
        real = panel._make_display

        def slow():
            time.sleep(0.03)
            real()
        with mock.patch.object(panel, '_make_display', slow):
            panel.player.start()
            begin, last, turns, shown = time.perf_counter(), panel.idx, 0, 0
            while time.perf_counter() - begin < 0.6:
                self.app.processEvents()
                if panel.idx != last:
                    turns, last, shown = turns + (panel.idx - last) % 30, panel.idx, shown + 1
            panel.player.stop()
        self.assertGreater(turns, 40)
        self.assertLess(shown, turns / 2)

    def test_it_does_not_hurry_after_a_delay(self):
        panel = self.clip(rate=20)
        panel.player.start()
        for ready in (0, 1):                                    # nothing is decoded; only the next one is
            before = panel.idx
            with mock.patch.object(panel, 'is_ready', lambda idx: ready and idx == before + 1):
                panel.player._due = time.perf_counter() - 0.3   # six frames late
                panel.player._tick()
            self.assertEqual(panel.idx, before + ready)
            self.assertGreater(panel.player._due, time.perf_counter() - 0.1)

    def test_what_stops_it_and_what_does_not(self):
        panel = self.clip({}, dict(frames=8, tags={'CineRate': 40}))
        self.assertEqual(panel.idx, 9)
        player = panel.player
        QTest.keyClick(panel, Qt.Key.Key_PageUp)                # not playing: it does not begin to
        self.assertFalse(player.on)
        player.start()
        QTest.keyClick(panel, Qt.Key.Key_PageDown)              # the next clip plays on
        self.assertTrue(player.on)
        self.assertGreater(len(self.watch(panel, 0.2)), 1)
        self.assertGreaterEqual(panel.idx, 9)
        panel._handle_wheel(-120, Qt.KeyboardModifier.NoModifier)
        self.assertFalse(player.on)
        player.start()
        QTest.keyClick(panel, Qt.Key.Key_PageUp)
        QTest.keyClick(panel, Qt.Key.Key_PageUp)                # a still image: nothing to play
        self.assertEqual((panel.idx, player.on), (0, False))
        self.assertFalse(player.start())
        self.win._toggle_play()
        self.assertEqual(self.win.statusBar().currentMessage(), dv.tr('status_no_clip'))
        # measuring belongs to one frame
        panel._navigate_slice(1, images=True)
        player.start()
        self.win._set_annotation_tool('measure')
        QTest.mousePress(panel, Qt.MouseButton.LeftButton, pos=panel.rect().center())
        self.assertFalse(player.on)
        QTest.mouseRelease(panel, Qt.MouseButton.LeftButton, pos=panel.rect().center())
        self.win._set_annotation_tool('none')
        # another series
        player.start()
        self.win._on_series_double_click(0)
        self.assertFalse(player.on)

    def test_it_waits_while_nobody_can_see_it(self):
        panel = self.clip()
        panel.player.start()
        self.pump_until(lambda: panel._pixel_cache)
        self.win.toggle_library()
        self.pump(0.05)
        idx = panel.idx
        panel.player.hold('capture')
        panel.player.release('capture')             # that is over; the panel is hidden still
        self.pump(0.15)
        self.assertEqual((panel.idx, panel.player.on), (idx, True))
        self.win.toggle_library()
        self.assertGreater(len(self.watch(panel, 0.2)), 1)
        panel._reset_pixel_cache()
        panel._request_prefetch()                   # just turned a page, and off to the library
        self.win.toggle_library()
        self.pump(0.15)
        self.assertEqual((panel._prefetch, len(panel._pixel_cache)), ({}, 0))

    def test_space_goes_on_playing(self):
        self.series(dict(frames=12, tags={'CineRate': 40}), number=1)
        self.series({}, number=2)
        grid = self.win.viewer_grid
        self.open()
        grid._activate(grid.panels[0])
        grid.panels[0].player.start()
        self.pump(0.1)
        for n_panels in (1, 2):
            self.win._toggle_panel_zoom()
            self.assertEqual(len(grid.panels), n_panels)
            self.assertTrue(grid.panels[0].player.on)
            self.assertGreater(len(self.watch(grid.panels[0], 0.2)), 1)

    def test_synchronised_panels_play_and_page_together(self):
        for number in (1, 2, 3):
            self.series(dict(frames=6, tags={'CineRate': 40}), dict(frames=6, tags={'CineRate': 40}),
                        number=number)
        self.open()
        a, b, c = self.win.viewer_grid.panels[:3]
        self.win.viewer_grid._activate(a)
        self.win.sync_manager.ctrl_toggle(a)
        self.win.sync_manager.ctrl_toggle(b)
        self.win._toggle_play()
        self.assertEqual([p.player.on for p in (a, b, c)], [True, True, False])
        self.win._toggle_play()
        self.assertEqual([p.player.on for p in (a, b, c)], [False] * 3)
        for p in (a, b, c):
            p.show_frame(2)
        a._navigate_slice(1, images=True)
        self.assertEqual([p.idx for p in (a, b, c)], [6, 6, 2])
        a._navigate_slice(2)
        self.assertEqual([p.idx for p in (a, b, c)], [8, 8, 2])

    # ── the bar ──
    def mouse(self, bar, kind, x, y=10):
        pos = QPointF(x, y)
        left = Qt.MouseButton.LeftButton
        event = QMouseEvent(kind, pos, bar.mapToGlobal(pos), left, left, Qt.KeyboardModifier.NoModifier)
        QApplication.sendEvent(bar, event)

    def test_the_bar(self):
        panel = self.clip({}, frames=11)
        bar = panel._clip_bar
        self.assertTrue(bar.isVisible())
        self.assertTrue(panel.letterbox().contains(bar.geometry()))
        self.mouse(bar, QEvent.Type.MouseButtonPress, 8)
        self.mouse(bar, QEvent.Type.MouseButtonRelease, 8)
        self.assertTrue(panel.player.on)
        left, width = bar._track()
        self.mouse(bar, QEvent.Type.MouseButtonPress, left + width)
        self.assertEqual(panel.idx, 11)                         # the last frame, and it stays there
        self.assertEqual(self.watch(panel, 0.1), [11])
        self.mouse(bar, QEvent.Type.MouseMove, left + width // 2)
        self.assertEqual(panel.idx, 6)
        self.mouse(bar, QEvent.Type.MouseButtonRelease, left + width // 2)
        self.assertGreater(len(self.watch(panel, 0.2)), 1)      # and goes on
        self.mouse(bar, QEvent.Type.MouseButtonPress, 8)
        self.mouse(bar, QEvent.Type.MouseButtonRelease, 8)
        self.assertFalse(panel.player.on)
        panel._navigate_slice(-1, images=True)
        self.assertFalse(bar.isVisible())                       # a still image
        panel._navigate_slice(1, images=True)
        self.assertTrue(bar.isVisible())
        self.win._toggle_tags()
        self.assertFalse(bar.isVisible())

    def test_the_bar_keeps_clear_of_the_text(self):
        self.series(dict(frames=150, rows=600, columns=800, tags={'CineRate': 30}))
        panel = self.open()[0]
        bar = panel._clip_bar
        self.assertLessEqual(abs(bar.geometry().center().x() - panel.letterbox().center().x()), 1)
        grid, beside, above = self.win.viewer_grid, 0, 0
        self.win.viewer_grid.set_layout('3x3')
        panel = grid.panels[0]
        for width in range(1400, 500, -60):
            self.win.resize(width, 900)
            self.pump(0.01)
            box, bar = panel.letterbox(), panel._clip_bar
            if not bar.isVisible():
                self.assertLess(box.width(), 140)
                continue
            left, right, height = panel.bottom_text(box.width())
            self.assertGreater(left, 60)
            self.assertTrue(box.contains(bar.geometry()))
            if bar.y() + bar.height() <= box.bottom() - height + 1:
                above += 1
            else:
                beside += 1
                self.assertGreaterEqual(bar.x() - box.x(), left)
                self.assertLessEqual(bar.x() + bar.width() - box.x(), box.width() - right)
        self.assertTrue(beside and above, (beside, above))
        panel.wl = 1234567890.0
        self.assertGreater(panel.bottom_text(box.width())[0], left)

    def test_the_bar_goes_where_the_image_goes(self):
        self.series(dict(frames=5))
        self.series(dict(frames=5), number=2)
        self.open()
        self.win.viewer_grid.set_layout('2x2')
        self.pump(0.05)
        panel = self.win.viewer_grid.panels[0]
        before, was = panel.letterbox(), panel._clip_bar.x()
        self.win.viewer_grid.set_image_offset(-20, 0)           # both towards the middle
        moved = panel.letterbox().x() - before.x()
        self.assertGreater(moved, 5)
        self.assertEqual(panel._clip_bar.x() - was, moved)

    def test_dragging_an_image_slowly(self):
        self.series({}, folder='two')
        self.series({}, number=2, folder='two')
        panels = self.open('two')
        self.win._toggle_pan_mode()
        self.assertTrue(self.win._pan_mode)
        a, at = panels[0], panels[0].letterbox().center()
        self.mouse(a, QEvent.Type.MouseButtonPress, at.x(), at.y())
        seen = []
        for k in range(1, 13):                                  # one pixel at a time, away from the edges
            self.mouse(a, QEvent.Type.MouseMove, at.x() + k, at.y() + k)
            seen.append(a._pan_offset_x)
        self.assertLessEqual(max(seen[:3]), 1)                  # the edge nearby holds it for 3 pixels
        self.assertEqual(seen[4:], list(range(5, 13)))          # and lets go
        self.assertEqual(a._pan_offset_y, 12)
        for k in range(12, -1, -1):
            self.mouse(a, QEvent.Type.MouseMove, at.x() + k, at.y() + k)
        self.assertLessEqual(max(a._pan_offset_x, a._pan_offset_y), 1)
        self.mouse(a, QEvent.Type.MouseMove, at.x() + 9, at.y())
        self.mouse(a, QEvent.Type.MouseButtonRelease, at.x() + 9, at.y())
        self.win.reset_image_offset()
        self.mouse(a, QEvent.Type.MouseButtonPress, at.x(), at.y())
        self.mouse(a, QEvent.Type.MouseMove, at.x() + 5, at.y())
        self.assertEqual(a._pan_offset_x, 5)                    # nothing left of the drag before
        self.mouse(a, QEvent.Type.MouseButtonRelease, at.x() + 5, at.y())

    def test_it_is_not_in_copied_pictures(self):
        panel = self.clip()
        panel.player.start()
        self.pump(0.1)
        at, ratio = panel._clip_bar.geometry().center() - QPoint(40, 0), panel.devicePixelRatioF()
        shown = panel.grab().toImage().pixelColor(at * ratio)
        # (a copy of the image begins where the image does)
        for copy, begins in (self.win.copy_active, panel.letterbox().topLeft()), (self.win.copy_all, QPoint()):
            copy()
            self.assertTrue(panel._clip_bar.isVisible())
            self.assertTrue(panel.player.on)
            got = QApplication.clipboard().pixmap().toImage().pixelColor((at - begins) * ratio)
            self.assertNotEqual(got.getRgb(), shown.getRgb())
            self.assertEqual(got.getRgb()[:3], QUARTERS['bottom left'])
        # choosing an area: the picture stands still until it is taken
        self.win.copy_area()
        idx = panel.idx
        self.pump(0.1)
        self.assertEqual((panel.idx, panel._clip_bar.isVisible()), (idx, False))
        selector = self.win.viewer_grid.findChild(dv._AreaSelector)
        QTest.keyClick(selector, Qt.Key.Key_Escape)
        self.assertGreater(len(self.watch(panel, 0.2)), 1)
        self.assertTrue(panel._clip_bar.isVisible())

    # ── annotations and distances ──
    def test_what_is_drawn_on_a_frame_stays_on_it(self):
        panel = self.clip(frames=4)
        panel._keep(panel._new_mark('measure', [(10, 10), (20, 20)]))
        middle = QPoint(*(int(v) for v in panel._image_to_screen(15, 15)))
        self.assertIsNotNone(panel._annotation_body_at(middle))
        panel._navigate_slice(1)
        self.assertIsNone(panel._annotation_body_at(middle))
        self.assertFalse(panel.delete_last_annotation())
        panel._navigate_slice(-1)
        self.assertTrue(panel.delete_last_annotation())

    def test_distances(self):
        left = region(0, 0, 79, 119, 0.05, 0.02)
        self.series(dict(regions=[left]), dict(regions=[left], frames=3), {}, tags={})
        panel = self.open()[0]

        def length(*points):
            return dv.hvm.lines(panel._new_mark('measure', points))[0]
        self.assertEqual(length((10, 10), (10, 50)), '20.0 mm')
        self.assertEqual(length((10, 10), (60, 10)), '10.0 mm')
        self.assertEqual(length((10, 10), (10, 110)), '100.0 px')       # out of the region
        self.assertEqual(length((10, 90), (10, 110)), '20.0 px')
        self.assertEqual(panel._measured('roi', ((10, 10), (40, 40)))['area_unit'], 'mm2')
        self.assertEqual(panel._measured('roi', ((10, 60), (40, 100)))['area_unit'], 'px2')
        area = panel._measured('roi', ((10, 10), (50, 50)))['area']
        self.assertAlmostEqual(area, 3.14159 * 20 * 20 * 0.5 * 0.2, delta=2)
        panel._navigate_slice(1, images=True)                   # not calibrated
        self.assertEqual(length((10, 10), (10, 50)), '40.0 px')

    def test_no_scale_for_the_whole_image_where_regions_have_their_own(self):
        tags = {'PixelSpacing': [0.3, 0.3]}
        self.series(dict(regions=[region(0, 0, 79, 119)], tags=tags), number=1)
        self.series(dict(tags=tags), number=2)
        a, b = self.open()[:2]
        self.assertNotIn('Pixel', str(self.text(a)))
        self.assertIn('Pixel 0.30 x 0.30 mm', self.text(b))

    # ── films ──
    def film_on_screen(self, panel):
        image = panel._raw_pix.toImage().convertToFormat(dv.QImage.Format.Format_RGB888)
        data = np.frombuffer(image.constBits().asarray(image.sizeInBytes()), np.uint8)
        return number_of(data.reshape(image.height(), image.bytesPerLine())[:, :image.width() * 3].reshape(
            image.height(), image.width(), 3))

    def test_a_film_is_a_clip(self):
        for k, (kind, syntax) in enumerate({'mpeg2': 100, 'h264_mp4': 102, 'hevc_ts': 107}.items(), 1):
            write_film(os.path.join(self.tmp, 'es', f'{kind}.dcm'), film(kind), syntax, study_uid=self.study,
                       series_uid=generate_uid(), series_number=k, tags=dict(PixelSpacing=[0.5, 0.5]))
        panels = self.open('es')
        for panel in panels[:3]:
            self.assertEqual((len(panel.series), self.film_on_screen(panel)), (FRAMES, 0))
            self.assertTrue(panel._clip_bar.isVisible())
            for k in (1, 2, 30, 7, FRAMES - 1, 0, 13):
                panel._navigate_slice(k - panel.idx)
                self.arrive(panel)
                self.assertEqual(self.film_on_screen(panel), k)
            self.assertIn('10.0 mm', dv.hvm.lines(panel._new_mark('measure', ((10, 10), (10, 30))))[0])
            panel.show_frame(25)
            self.assertEqual(self.film_on_screen(panel), 25)
        for k in range(3):
            icon = self.win.sidebar.lw.item(k).icon().pixmap(144, 144).toImage()
            c = icon.pixelColor(icon.width() // 6, icon.height() * 3 // 4)
            self.assertLess(abs(c.red() - 255) + c.green() + c.blue(), 40)
        panel = panels[1]
        panel._navigate_slice(-panel.idx)
        self.arrive(panel)
        seen, render = [], panel._render

        def look():
            render()
            seen.append((panel.idx, self.film_on_screen(panel)))
        with mock.patch.object(panel, '_render', look):
            panel.player.toggle()
            self.pump_until(lambda: len(seen) > 20, 10)
            panel.player.toggle()
        self.assertGreater(len(seen), 20)
        self.assertTrue(all(a == b for a, b in seen), seen)
        self.win._show_library(True)                        # a tab in the background keeps none of them open
        sys.modules['hv_video'].close_films()
        self.win.toggle_library()
        before = panel.idx
        panel._navigate_slice(1)
        self.arrive(panel)
        self.assertEqual((panel.idx, self.film_on_screen(panel)), (before + 1, before + 1))

    def arrive(self, panel):
        self.pump_until(lambda: panel.wanted() is None, 10)
        self.assertIsNone(panel.wanted())

    def slow_film(self, *more):
        """A film whose frames come when self.gate is set; those asked for are in self.asked."""
        write_film(os.path.join(self.tmp, 'es', 'a.dcm'), film('h264_mp4'), 102, study_uid=self.study,
                   series_uid=generate_uid(), series_number=1)
        if more:
            self.series(*more, number=2, folder='es')
        panels = self.open('es')
        self.pump(0.2)
        self.gate, self.asked, real = threading.Event(), [], dv.read_pixels
        self.addCleanup(self.gate.set)

        def slow(path, *args):
            if args:                                            # (the others are not films)
                self.assertIsNot(threading.current_thread(), threading.main_thread())
                self.asked.append(args[0])
                self.gate.wait(10)
            return real(path, *args)
        patch = mock.patch.object(dv, 'read_pixels', slow)
        patch.start()
        self.addCleanup(patch.stop)
        return panels

    def test_the_window_does_not_wait_for_a_film(self):
        """Far from where it was a frame takes seconds.  Until then the one before is there, with its number."""
        panel = self.slow_film()[0]
        seen, render, bar = [], panel._render, panel._clip_bar

        def look():
            render()
            seen.append((panel.idx, self.film_on_screen(panel)))
        patch = mock.patch.object(panel, '_render', look)
        patch.start()
        self.addCleanup(patch.stop)
        left, width = bar._track()
        for part in (1.0, 0.2, 0.9, 0.6):                       # dragged
            self.mouse(bar, QEvent.Type.MouseButtonPress if part == 1 else QEvent.Type.MouseMove, left + width * part)
            self.pump(0.03)
        last = round(0.6 * (FRAMES - 1))
        self.assertEqual((panel.idx, self.film_on_screen(panel), panel.wanted()), (0, 0, last))
        self.assertIn(f'1 / {FRAMES}', '\n'.join(self.text(panel)))
        handle = bar.grab().toImage().pixelColor(QPoint(left + int(width * last / (FRAMES - 1)), bar._H // 2)
                                                 * bar.devicePixelRatioF())
        self.assertLess(max(handle.getRgb()[:3]) - min(handle.getRgb()[:3]), 12)     # it is where the mouse is, and grey
        self.win._toggle_key_image()                            # belongs to what is seen
        self.assertEqual([k for k, image in enumerate(panel.series[:30:29]) if self.win.marks.on(image)], [0])
        self.mouse(bar, QEvent.Type.MouseButtonRelease, left + width * 0.6)
        self.assertEqual((panel.idx, self.asked), (0, [FRAMES - 1]))      # one at a time
        self.gate.set()
        self.arrive(panel)
        self.assertEqual(seen, [(FRAMES - 1, FRAMES - 1), (last, last)])    # what was decoded, and the last one
        self.assertEqual(self.asked[:2], [FRAMES - 1, last])
        self.pump(0.1)
        self.assertEqual(panel.idx, last)
        self.assertFalse(panel._seeker.isActive())

    def test_a_mark_is_on_the_frame_that_was_clicked(self):
        """A frame that comes while something is typed or drawn waits until that is done."""
        panel = self.slow_film()[0]
        store, asked, at = self.win.marks, [], QPointF(panel.letterbox().center())

        def far():
            """-> the frame on the screen; another one is on its way"""
            self.gate.clear()
            panel.show_frame(0)
            self.win._set_annotation_tool('none')
            panel._pixel_cache = {0: panel._pixel_cache[0]}
            panel._prefetch = {}
            panel.go_to(FRAMES - 1)
            self.assertEqual((panel.idx, panel.wanted()), (0, FRAMES - 1))

        def meanwhile():
            self.gate.set()
            self.pump_until(lambda: panel.is_ready(FRAMES - 1), 10)
            self.pump(0.1)
            return panel.idx, self.film_on_screen(panel), panel.wanted()

        def typed(word, ok):                                    # (nothing is to fail in here: it is called by Qt)
            box = QApplication.activeModalWidget()
            asked.append((type(box), *meanwhile()))
            if box is not None:
                box.setTextValue(word)
                (box.accept if ok else box.reject)()
        for word, ok in ('kept', True), ('not kept', False):
            with self.subTest(word):
                far()
                self.win._set_annotation_tool('text')
                dv.QTimer.singleShot(0, lambda: typed(word, ok))
                panel._annotation_press(at)
                panel._annotation_release(at)
                self.assertEqual(asked.pop(), (dv.QInputDialog, 0, 0, FRAMES - 1))
                self.assertEqual(panel.idx, 0)
                self.arrive(panel)                              # then it goes there
                self.assertEqual((panel.idx, self.film_on_screen(panel)), (FRAMES - 1, FRAMES - 1))
        on = [(k, m) for k, image in enumerate(panel.series) for m in store.on(image)]
        self.assertEqual([(k, m['frame'], m['type'], m['text']) for k, m in on], [(0, 1, 'text', 'kept')])
        self.assertEqual(on[0][1]['look'], store.look(panel.series[0], lambda: hd.read_pixels(*dv._pixel_args(panel.series[0]))[0]))
        store.put([{**on[0][1], 'deleted': True}])
        for tool, clicks in ('measure', 1), ('roi', 1), ('polygon', 3):
            with self.subTest(tool):
                far()
                self.win._set_annotation_tool(tool)
                for n in range(clicks):
                    panel._annotation_press(at + QPointF(0, 30 * (n == 2)))
                    if n == 0:
                        self.assertEqual(meanwhile(), (0, 0, FRAMES - 1))
                    panel._annotation_move(at + QPointF(40 * (n != 2), 30 * (n != 0 or clicks == 1)))
                    panel._annotation_release(at + QPointF(40 * (n != 2), 30 * (n != 0 or clicks == 1)))
                if panel.is_outlining():
                    self.pump(0.05)
                    self.assertEqual(panel.idx, 0)
                    panel.finish_outline()
                self.assertEqual(panel.idx, 0)
                mark = [m for m in panel.annotations() if m['type'] == tool]
                self.assertEqual([m['frame'] for m in mark], [1])
                self.arrive(panel)
                self.assertEqual((panel.idx, panel.annotations()), (FRAMES - 1, []))
                store.put([{**mark[0], 'deleted': True}])
        # The wheel does nothing meanwhile, and whoever clicks on the bar gives up what was being drawn.
        far()
        self.win._set_annotation_tool('polygon')
        panel._annotation_press(at)
        panel._annotation_release(at)
        panel._navigate_slice(-1)
        self.assertEqual((panel.is_outlining(), panel.wanted()), (True, FRAMES - 1))
        left, width = panel._clip_bar._track()
        for kind in QEvent.Type.MouseButtonPress, QEvent.Type.MouseButtonRelease:
            self.mouse(panel._clip_bar, kind, left + width * 0.5)
        half = panel.wanted()
        self.assertEqual((panel.is_outlining(), half), (False, round(0.5 * (FRAMES - 1))))
        self.gate.set()
        self.arrive(panel)
        self.assertEqual((panel.idx, self.film_on_screen(panel)), (half, half))

    def test_another_tab_does_not_wait_for_a_film(self):
        """... that is being decoded: it is let go of when that is done, and only that of the tab that was left."""
        path = os.path.join(self.tmp, 'es2', 'b.dcm')
        write_film(path, film('h264_mp4'), 102, study_uid=generate_uid(), series_uid=generate_uid(), series_number=1)
        other, tab2 = self.open('es2')[0], self.win._session
        panel, tab = self.slow_film()[0], self.win._session
        self.gate.set()
        self.assertIsNot(tab, tab2)
        video, name = sys.modules['hv_video'], str(panel.series[0][0])
        self.pump_until(lambda: not video.is_open(other.series[0][0]), 10)
        self.assertEqual((video.is_open(other.series[0][0]), video.is_open(name)), (False, True))
        video.close_films()                                     # (also what other tests have left)
        real, inside, go = video.Film.frame, threading.Event(), threading.Event()
        self.addCleanup(go.set)

        def frame(one, number):
            if one.path == name and number == FRAMES - 1:
                with one.lock:
                    inside.set()
                    go.wait(10)
            return real(one, number)
        with mock.patch.object(video.Film, 'frame', frame):
            panel.go_to(FRAMES - 1)
            self.assertTrue(inside.wait(10))
            began = time.monotonic()
            self.win._tabs.setCurrentIndex(self.win._tab_index(tab2))
            self.assertLess(time.monotonic() - began, 0.5)
            self.assertEqual((self.win._session, panel.wanted()), (tab2, None))
            other.go_to(3)
            self.arrive(other)
            kept = [f for f in video._films.values() if f.path == str(other.series[0][0])]
            go.set()
            self.pump_until(lambda: not video.is_open(name) and not dv._prefetch_reads, 10)
            self.pump(0.1)
        self.assertEqual(list(video._films.values()), kept)
        self.assertEqual((len(kept), self.film_on_screen(other)), (1, 3))

    def test_what_is_done_on_the_way_to_a_frame(self):
        panel, other = self.slow_film({}, {})[:2]
        bar, (left, width) = panel._clip_bar, panel._clip_bar._track()

        def click(part):
            self.gate.clear()
            self.mouse(bar, QEvent.Type.MouseButtonPress, left + width * part)
            self.mouse(bar, QEvent.Type.MouseButtonRelease, left + width * part)
            self.assertIsNotNone(panel.wanted())
        click(0.5)
        half = panel.wanted()
        for _ in range(3):                                      # the wheel: on from there
            panel._navigate_slice(1)
        self.assertEqual((panel.idx, panel.wanted()), (0, half + 3))
        bar.capture(True)                                       # a picture is being copied: it stands still
        self.gate.set()
        self.pump(0.2)
        self.assertEqual(panel.idx, 0)
        bar.capture(False)
        self.arrive(panel)
        self.assertEqual((panel.idx, self.film_on_screen(panel)), (half + 3, half + 3))
        # It plays on from there, not before.
        panel.player.start()
        self.pump(0.1)
        panel.player.hold('test')
        click(0.05)
        panel.player.release('test')
        was = panel.idx
        self.assertEqual(self.watch(panel, 0.1), [was])
        self.gate.set()
        self.arrive(panel)
        there = panel.idx
        self.assertLess(there, 6)
        self.pump_until(lambda: panel.idx > there + 2, 10)
        self.assertGreater(panel.idx, there + 2)
        self.assertTrue(panel.player.on)
        panel.player.stop()
        # Something else is shown meanwhile: then that stays.
        self.gate.set()
        self.pump(0.2)
        click(0.95)
        panel.load_series(other.series)
        self.assertIsNone(panel.wanted())
        self.gate.set()
        self.pump(0.2)
        self.assertEqual((panel.series is other.series, panel.idx, panel.player._holds), (True, 1, set()))
        self.assertIsNotNone(panel._raw_pix)

    def test_the_window_goes_on_while_a_film_is_opened(self):
        for k in range(2):
            write_film(os.path.join(self.tmp, 'es', f'{k}.dcm'), film('h264_mp4'), 102, study_uid=self.study,
                       series_uid=generate_uid(), series_number=k)
        beats, timer = [], dv.QTimer()
        timer.timeout.connect(lambda: beats.append(time.perf_counter()))
        timer.start(5)
        self.addCleanup(timer.stop)
        slow = {name: (lambda *args, real=getattr(dv, name): (time.sleep(0.4), real(*args))[1])
                for name in ('_read_dicom_header', '_thumbnail')}
        with mock.patch.multiple(dv, **slow), mock.patch.object(dv, '_pool_running', lambda: False):
            begun = time.perf_counter()
            self.open('es')
        self.assertGreater(len([t for t in beats if t < begun + 0.35]), 4)
        self.assertGreater(len([t for t in beats if t > begun + 0.45]), 4)
        self.assertEqual(len(self.win._series_list), 2)

    # ── images that cannot be shown ──
    def test_it_says_so(self):
        self.series({}, {}, {})
        path = os.path.join(self.tmp, 'us', '1-2.dcm')
        ds = pydicom.dcmread(path)
        ds.file_meta.TransferSyntaxUID = '1.2.840.10008.1.2.4.102'
        ds.PixelData = encapsulate([b'not really a film '])
        ds['PixelData'].is_undefined_length = True
        ds.save_as(path)
        os.truncate(os.path.join(self.tmp, 'us', '1-3.dcm'), 1500)
        panel = self.open()[0]
        said = []
        with mock.patch.object(dv, 'tr', lambda key: said.append(key) or key):
            for key in ('panel_video', 'panel_unreadable'):
                del said[:]
                self.assertIsNone(panel._disp_pix)
                self.assertFalse(panel._clip_bar.isVisible())
                panel.repaint()
                self.assertIn(key, said)
                panel._navigate_slice(1)
        panel._navigate_slice(-5)
        self.assertIsNotNone(panel._disp_pix)

    # ── the library's thumbnails ──
    def test_library_thumbnails_of_earlier_versions_are_made_again(self):
        """Those were in shades of grey (up to v4.7), or may be of another patient: one whose
        series has the same UID (up to v4.9.0), or the study as well (up to v4.10)."""
        uid = self.series(dict(frames=3))
        page = self.win.library_page
        grey = dv.QPixmap(144, 108)
        grey.fill(Qt.GlobalColor.gray)
        os.makedirs(page._thumbs_dir, exist_ok=True)
        old = [os.path.join(page._thumbs_dir, hashlib.sha1(name.encode()).hexdigest()[:24] + end)
               for name, end in ((uid, '.png'), (uid, '-c.png'), (f'{self.study}|{uid}', '-c.png'))]
        for path in old:
            grey.save(path, 'PNG')
        page.add_folders([os.path.join(self.tmp, 'us')])
        self.pump_until(lambda: not page.scanner.busy() and page.model.rowCount() == 1, 20)
        self.win._show_library(True)

        def later(*args):
            time.sleep(0.4)
            return hd._thumbnail(*args)
        with mock.patch('hv_library_ui._thumbnail', later):
            page.table.selectRow(0)
            self.pump_until(page.series.count)
            icon = page.series.item(0).icon().pixmap(144, 144).toImage()     # none meanwhile
            self.assertNotEqual(icon.pixelColor(72, 54), dv.QColor(Qt.GlobalColor.gray))
        path = page.series.item(0).data(hv_library_ui._PICTURE)
        self.pump_until(lambda: os.path.exists(page._thumb_file(self.study, uid, path)))
        self.pump(0.05)
        icon = page.series.item(0).icon().pixmap(144, 144).toImage()
        c = icon.pixelColor(icon.width() // 4, icon.height() // 4)
        self.assertGreater(c.red() - c.blue(), 150)
        self.assertEqual([os.path.exists(path) for path in old], [False] * 3)


if __name__ == '__main__':
    unittest.main()
