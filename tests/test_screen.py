"""Tests for what depends on the screen: its scale (100 to 200 %), its size, several
monitors (the real main window).  Needs PyQt6; no display.

    python -m unittest discover -s tests
"""

import itertools
import os
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    from PyQt6.QtCore import QEvent, QPoint, QRect, QSize, QSizeF, Qt
    from PyQt6.QtGui import QColor, QFont, QFontMetrics, QImage, QPixmap, QResizeEvent
    from PyQt6.QtWidgets import QApplication
    import dicom_viewer as dv
    HAVE_QT = True
except ImportError:
    HAVE_QT = False

import numpy as np                                  # noqa: E402
import pydicom                                      # noqa: E402
from pydicom.uid import generate_uid                # noqa: E402
from make_dicom import write_file, write_study      # noqa: E402
from qt_cleanup import close_viewer                 # noqa: E402
from qt_wait import Waits                           # noqa: E402


@unittest.skipUnless(HAVE_QT, "PyQt6 is not installed")
class ScreenTests(Waits, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv[:1])

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='hvscreen-')
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        for patch in (mock.patch.dict(os.environ, {'LOCALAPPDATA': os.path.join(self.tmp, 'local'),
                                                   'APPDATA': os.path.join(self.tmp, 'roaming')}),
                      mock.patch.object(dv, '_program_dir', lambda: Path(self.tmp, 'program')),
                      mock.patch.object(dv.LocaleManager.instance(), '_lang', 'ko')):
            patch.start()
            self.addCleanup(patch.stop)
        self.win = dv.DicomViewer()
        self.addCleanup(close_viewer, self.win)
        self.win.showNormal()
        self.win.resize(1400, 900)
        self.pump(0.05)

    def lines(self, rows=1500, columns=1100):
        """A radiograph of lines two pixels wide, open in one panel without text -> the panel."""
        path = os.path.join(self.tmp, 'lines', 'a.dcm')
        write_file(path, study_uid=generate_uid(), series_uid=generate_uid(), modality='CR')
        ds = pydicom.dcmread(path)
        a = np.add.outer(np.arange(rows) // 2 % 2, np.arange(columns) // 2 % 2) * 500
        ds.Rows, ds.Columns, ds.PixelData = rows, columns, a.astype(ds.pixel_array.dtype).tobytes()
        ds.save_as(path)
        self.assertTrue(self.win._load_path(os.path.dirname(path)))
        panel = self.win.viewer_grid.panels[0]
        panel.wl, panel.ww, panel._active = 0.0, 3000.0, False
        panel.toggle_tags(False)
        return panel

    def at_scale(self, panel, ratio):
        """The panel believes that it is on a screen with this scale, and is told so by Qt."""
        panel.devicePixelRatioF = lambda: ratio
        if dv._RATIO_CHANGE is None:                # before Qt 6.6
            panel._make_display()
        else:
            self.app.sendEvent(panel, QEvent(dv._RATIO_CHANGE))
        self.assertEqual(panel._disp_pix.devicePixelRatio(), 1.0 if panel._in_part else ratio)

    def copied(self, copy=None):
        """-> the picture that Copy Img, or this, puts on the clipboard, in place of what is there"""
        board, before = QApplication.clipboard(), QPixmap(3, 3)
        before.fill(QColor(255, 0, 0))
        for _ in range(20 if QApplication.platformName() == 'windows' else 1):   # another program can have it open
            board.setPixmap(before)
            (copy or self.win.copy_active)()
            got = board.pixmap()                     # empty while Windows itself looks at it
            if not got.isNull() and got.size() != before.size():
                return got
            self.pump(0.05)
        self.fail('nothing was copied')

    def on_screen(self, panel, ratio, grey=True):
        """-> grey values of the panel as such a screen shows it"""
        pix = QPixmap(round(panel.width() * ratio), round(panel.height() * ratio))
        pix.setDevicePixelRatio(ratio)
        pix.fill(QColor(0, 0, 0))
        panel.render(pix, QPoint())
        return self.grey(pix) if grey else pix

    @staticmethod
    def grey(pix):
        img = pix.toImage().convertToFormat(QImage.Format.Format_Grayscale8)
        return np.frombuffer(img.constBits().asstring(img.sizeInBytes()), np.uint8).reshape(
            img.height(), img.bytesPerLine())[:, :img.width()].astype(int)

    # ── the image ──
    def test_an_image_has_every_pixel_of_the_screen(self):
        """Up to v4.9.3 it was reduced for a scale of 100 % and then stretched."""
        panel = self.lines()
        sizes = set()
        for ratio in (1.0, 1.25, 1.5, 1.75, 2.0):
            self.at_scale(panel, ratio)
            for zoom, pan in ((1.0, (0, 0)), (1.0, (3, 5)), (2.3, (0, 0)), (2.3, (-7, 11))):
                panel.zoom, panel._pan_offset_x, panel._pan_offset_y = zoom, *pan
                panel._make_display()
                size = panel._disp_size
                sizes.add((zoom, size.width(), size.height()))
                once = self.grey(panel._raw_pix.scaled(
                    round(size.width() * ratio), round(size.height() * ratio),
                    Qt.AspectRatioMode.IgnoreAspectRatio, Qt.TransformationMode.SmoothTransformation))
                x = round(((panel.width() - size.width()) // 2 + pan[0]) * ratio)
                y = round(((panel.height() - size.height()) // 2 + pan[1]) * ratio)
                box = panel.letterbox()                 # what is seen of it; without the edge
                left, right = round(box.left() * ratio) + 12, round((box.left() + box.width()) * ratio) - 12
                top, bottom = round(box.top() * ratio) + 20, round((box.top() + box.height()) * ratio) - 20
                seen = self.on_screen(panel, ratio)[top:bottom, left:right]
                # (half a pixel may be rounded either way, but in all of the image alike)
                off = min(float(np.abs(seen.astype(int) - once[top - y - dy:bottom - y - dy, left - x - dx:right - x - dx]
                                       ).mean()) for dy in (0, -1, 1) for dx in (0, -1, 1))
                # Enlarged, only what is seen is made, by the painter: it rounds in its own way.
                self.assertLessEqual(off, 6.0 if panel._in_part else 0.0, (ratio, zoom, pan))
        # and is in the same place at every scale: the annotations go by that
        self.assertEqual(len(sizes), 2, sizes)

    def test_enlarged_a_lot_it_needs_no_more_memory_than_before(self):
        panel = self.lines(400, 300)
        self.at_scale(panel, 2.0)
        for zoom, whole in ((1.0, True), (1.3, True), (9.0, False), (30.0, False)):
            panel.zoom = zoom
            panel._make_display()
            size, pix = panel._disp_size, panel._disp_pix
            self.assertAlmostEqual(size.width() / panel.letterbox().width(), zoom, delta=zoom / 100)
            self.assertLessEqual(pix.width() * pix.height(), 4100 * 4100)   # up to v4.11.0 gigabytes at 30
            self.assertEqual(pix.devicePixelRatio() == 2.0, whole, zoom)
            self.assertEqual(panel._in_part, not whole)

    def test_a_copy_of_the_image_is_the_image_and_nothing_else(self):
        """Up to v4.9.3 the empty margins of the panel were in it: more than half on a wide screen."""
        panel = self.lines(500, 380)
        frame = np.zeros((500, 380), dtype=np.uint16)
        frame[0], frame[-1], frame[:, 0], frame[:, -1] = 3000, 3000, 3000, 3000
        ds = pydicom.dcmread(panel.series[0][0])
        ds.PixelData = frame.tobytes()
        ds.save_as(panel.series[0][0])
        panel._pixel_cache.clear()
        panel.wl, panel.ww = 1500.0, 3000.0                     # black, and the frame white
        panel._render()
        ratio = panel.devicePixelRatioF()
        for width, height in ((1400, 900), (1401, 903), (900, 1300), (700, 1001)):
            self.win.resize(width, height)
            self.pump(0.05)
            for zoom in (1.0, 2.0):
                panel.zoom = zoom
                panel._make_display()
                got, box = self.grey(self.copied()), panel.letterbox()
                self.assertEqual(got.shape, (round(box.height() * ratio), round(box.width() * ratio)))
                edges = [got[0].min(), got[-1].min(), got[:, 0].min(), got[:, -1].min()]
                if zoom == 1.0:                             # the frame at the very edge of the image is there
                    self.assertGreater(min(edges), 100, (width, height, edges))
                else:                                       # enlarged: what is seen of it
                    self.assertEqual(max(edges), 0)
        # Made smaller or moved it does not fill the letterbox, which only counts for what is in the
        # corners of that.  What is black in the image itself stays.
        self.win.resize(1400, 900)
        for zoom, pan in ((0.5, (0, 0)), (0.3, (0, 0)), (0.5, (40, -30)), (1.0, (120, 0)), (1.0, (-90, 60)),
                          (0.5, (9000, 0))):                    # (the last: out of sight altogether)
            panel.zoom, panel._pan_offset_x, panel._pan_offset_y = zoom, *pan
            panel._make_display()
            self.pump(0.02)
            size, box = panel._disp_size, panel.letterbox()
            for scale in (1.0, 1.25, 1.5, 1.75, 2.0):
                self.at_scale(panel, scale)
                for tags in (True, False):
                    panel.set_overlay_visibility(tags, True)
                    shot = self.on_screen(panel, scale, grey=False)
                    with mock.patch.object(panel, 'grab', lambda: shot):
                        got = self.grey(self.copied())
                    if tags or pan[0] > 1000:               # to the pixel, at the far edge of the panel as well
                        wanted = box.width(), box.height()
                        self.assertEqual(list(got.shape), [
                            min(round(at * scale) + round(n * scale), end) - round(at * scale) for at, n, end in (
                                (box.y(), box.height(), shot.height()), (box.x(), box.width(), shot.width()))])
                    elif zoom < 1:
                        wanted = size.width(), size.height()
                    else:
                        wanted = size.width() - abs(pan[0]), size.height() - abs(pan[1])
                    # (three are rounded where it is cut: the image's corner, its size, and the edge)
                    self.assertTrue(all(abs(n - w * scale) <= 1.5 for n, w in zip(got.shape[::-1], wanted)),
                                    (zoom, pan, scale, tags, got.shape, wanted))
                    if not tags and zoom < 1 and pan[0] < 1000:         # the frame, thinner than a pixel now
                        self.assertGreater(min(e.min() for e in (got[0], got[-1], got[:, 0], got[:, -1])), 25)
                        self.assertEqual(got[got.shape[0] // 2, got.shape[1] // 2], 0)
        panel.wl, panel.ww = -5000.0, 10.0                      # white all over: no line of a margin at the edges
        panel._render()
        for size in ((1400, 900), (1401, 903), (1127, 731), (900, 1300)):
            self.win.resize(*size)
            self.pump(0.02)
            for scale in (1.0, 1.25, 1.5, 1.75, 2.0):
                self.at_scale(panel, scale)
                for zoom, pan in itertools.product((0.37, 0.5, 1.0, 1.7), ((0, 0), (-90, 60), (31, -17), (7, 3))):
                    panel.zoom, panel._pan_offset_x, panel._pan_offset_y = zoom, *pan
                    panel._active = False                       # (it was given its frame back after the last)
                    panel._make_display()
                    shot = self.on_screen(panel, scale, grey=False)
                    with mock.patch.object(panel, 'grab', lambda: shot):
                        got = self.grey(self.win.viewer_grid.grab_active())
                    self.assertEqual(min(e.min() for e in (got[0], got[-1], got[:, 0], got[:, -1])), 255,
                                     (size, scale, zoom, pan))
                    white = self.grey(shot) == 255              # and no line of the image is missing
                    seen = [np.flatnonzero(white.any(axis)) for axis in (1, 0)]
                    self.assertEqual(got.shape, tuple(at[-1] - at[0] + 1 for at in seen), (size, scale, zoom, pan))
        panel.wl, panel.ww = 1500.0, 3000.0
        panel._render()
        self.win.resize(1400, 900)
        self.at_scale(panel, ratio)
        panel._pan_offset_x = panel._pan_offset_y = 0
        panel.zoom = 0.5
        panel._make_display()
        self.win.marks.put([panel._new_mark('text', [[20.0, 370.0]], text='beside the image')])
        self.assertEqual(self.copied().width(), round(panel.letterbox().width() * ratio))
        panel.set_overlay_visibility(True, True)
        # the same at a scale of 150 %
        panel.zoom = 1.0
        self.pump(0.05)
        box = panel.letterbox()
        shot = self.on_screen(panel, 1.5, grey=False)
        with mock.patch.object(panel, 'grab', lambda: shot):
            got = self.grey(self.win.viewer_grid.grab_active())
        self.assertEqual(got.shape, (round(box.height() * 1.5), round(box.width() * 1.5)))
        self.assertGreater(min(got[1].min(), got[-2].min(), got[:, 1].min(), got[:, -2].min()), 60)
        # beside another panel and moved together, and where there is no image
        folder = os.path.join(self.tmp, 'ct')
        write_study(folder, series=[(1, 'A', 1), (2, 'B', 1)], modality='CT')
        self.win._load_path(folder)
        self.win.viewer_grid.set_image_offset(-60, 0)
        self.pump(0.05)
        panel = self.win.viewer_grid.active_panel
        got, box = self.copied(), panel.letterbox()
        self.assertEqual((got.width(), got.height()), (round(box.width() * ratio), round(box.height() * ratio)))
        panel.clear()
        got = self.copied()
        self.assertEqual(got.size(), (QSizeF(panel.size()) * ratio).toSize())        # (as Qt rounds, not Python)

    def test_a_copy_is_black_where_the_panel_is(self):
        """The panels let what is behind them through.  In a copy that was nothing at all, which
        is white on a slide."""
        panel = self.lines(500, 500)
        panel.toggle_tags(True)                             # the text keeps the outside in the copy
        panel.zoom = 0.5
        panel._make_display()
        img = self.copied().toImage().convertToFormat(QImage.Format.Format_ARGB32)
        self.assertGreater(img.width(), panel._disp_pix.width() * 1.5)
        outside = [img.pixelColor(img.width() // 2, y) for y in (1, img.height() - 2)]
        self.assertEqual([c.getRgb() for c in outside], [(0, 0, 0, 255)] * 2)
        data = np.frombuffer(img.constBits().asstring(img.sizeInBytes()), np.uint8).reshape(img.height(), -1, 4)
        self.assertEqual(data[:, :img.width(), 3].min(), 255)
        self.assertGreater(data[:, :, :3].max(), 100)       # and all else is there

    def test_the_cross_is_at_the_same_place_of_the_image(self):
        panel = self.lines()
        panel._crosshair = (300.0, 800.0)                       # row, column
        for ratio in (1.0, 1.5, 2.0):
            self.at_scale(panel, ratio)
            size, box = panel._disp_size, panel.letterbox()
            img = self.on_screen(panel, ratio, grey=False).toImage()
            x, y = box.left() + int(800 * size.width() / 1100), box.top() + int(300 * size.height() / 1500)
            row = [img.pixelColor(k, int(y * ratio)) for k in range(img.width())]
            cyan = [c.green() > 200 and c.red() < 90 for c in row]
            self.assertGreater(sum(cyan), size.width() * ratio * .4, ratio)            # the dashes
            column = [img.pixelColor(int(x * ratio), k) for k in range(img.height())]
            self.assertGreater(sum(c.green() > 200 and c.red() < 90 for c in column), size.height() * ratio * .4, ratio)

    # ── what lies on the image ──
    def test_the_sync_badge_leaves_the_name_free(self):
        folder = os.path.join(self.tmp, 'ct')
        write_study(folder, series=[(n, f'Series {n}', 2) for n in range(1, 8)], patient_name='홍길동',
                    study_description='Abdomen')
        self.win._load_path(folder)
        for mode in ('1x1', '2x2', '3x3'):
            self.win.viewer_grid.set_layout(mode)
            self.pump(0.05)
            for panel in [p for p in self.win.viewer_grid.panels if p.series]:
                badge, box = panel._sync_badge, panel.letterbox()
                lines = dv.build_overlay(panel._get_ds(), 0, 1)[0]
                self.assertEqual(len(lines), 4)
                text = 5 + 4 * panel._overlay_font(box.width())[1] + 3       # with the tails of the last line
                self.assertTrue(badge.isVisible())
                self.assertGreaterEqual(badge.y(), box.y() + text, mode)
                self.assertLess(badge.geometry().bottom(), box.bottom())
        panel.toggle_tags(False)
        self.assertFalse(badge.isVisible())
        panel.toggle_tags(True)
        self.assertTrue(badge.isVisible())
        # An image with fewer lines, and one that is too low for them.
        four, path = self.win._series_list[0][1], os.path.join(self.tmp, 'other', 'a.dcm')
        write_file(path, study_uid=generate_uid(), series_uid=generate_uid(), study_description='')
        self.win._load_path(os.path.dirname(path))
        panel = self.win.viewer_grid.panels[0]
        badge, line = panel._sync_badge, panel._overlay_font(panel.letterbox().width())[1]
        text = badge.y() - panel.letterbox().y()
        panel.load_series(four)
        self.assertEqual(badge.y() - panel.letterbox().y(), text + line)
        panel = self.lines(60, 900)
        panel.toggle_tags(True)
        badge, box = panel._sync_badge, panel.letterbox()
        self.assertLess(box.height(), 100)
        self.assertTrue(box.contains(badge.geometry()), (box, badge.geometry()))

    def test_the_text_is_made_once_for_an_image(self):
        """Reading the tags takes as long as drawing, which is felt with panels that move together."""
        folder = os.path.join(self.tmp, 'ct')
        write_study(folder, series=[(1, 'Axial', 5), (2, 'Coronal', 5)])
        self.win._load_path(folder)
        panel = self.win.viewer_grid.panels[0]
        for (_label, pairs), name in zip(self.win._series_list, ('Axial', 'Coronal')):      # image 1 of 5 in both
            panel.load_series(pairs)
            panel.grab()
            self.assertIn(name, str(panel._corner_text(panel._get_ds())))
        with mock.patch.object(dv, 'build_overlay', wraps=dv.build_overlay) as made:
            for n in range(1, 5):
                panel.idx = 0 if panel.idx else 3
                panel._render()
                panel.grab()
                panel.grab()
                self.assertEqual(made.call_count, n)
            panel.load_series(panel.series)
            ds = panel._get_ds()
            for change in (lambda: [setattr(ds, 'SeriesDescription', 'Corrected'), panel.load_series(panel.series)],
                           lambda: setattr(panel, 'hiding', True), lambda: panel._starts.pop()):
                before = made.call_count
                change()                            # what the text says is another thing now
                panel.grab()
                self.assertGreater(made.call_count, before)
                self.assertIn('Corrected', str(panel._corner_text(ds)))

    def test_nor_is_it_in_pictures_that_are_copied(self):
        folder = os.path.join(self.tmp, 'ct')
        write_study(folder, series=[(1, 'Axial', 2)])
        self.win._load_path(folder)
        panel = self.win.viewer_grid.panels[0]
        for copy in (self.win.copy_active, self.win.copy_all):
            got = self.copied(copy).toImage()
            self.assertTrue(panel._sync_badge.isVisible())
            with mock.patch.object(panel, '_update_sync_badge', panel._sync_badge.hide):
                panel._place_overlays()
                without = self.copied(copy).toImage()
            self.assertEqual(without, got)
            panel._place_overlays()

    def test_the_size_shown_for_an_area_is_that_of_the_picture(self):
        folder = os.path.join(self.tmp, 'ct')
        write_study(folder, series=[(1, 'Axial', 2)])
        self.win._load_path(folder)
        taken = []
        self.win._select_area_pixmap(taken.append)
        selector = self.win.viewer_grid.findChild(dv._AreaSelector)
        area = QRect(11, 13, 301, 203)
        told = selector.in_picture(area)
        selector._start, selector._cur = area.topLeft(), area.topLeft() + QPoint(area.width(), area.height())
        selector._finish(cancel=False)
        self.assertEqual(taken[0].size(), told.size())
        # Between two pixels at these scales: one more or one less than it said.
        for scale, size, area, wanted in (
                (1.5, (1052, 747), (11, 13, 301, 203), (452, 305)), (1.75, (1052, 746), (1, 1, 1049, 743), (1836, 1301)),
                (1.5, (1200, 700), (10, 20, 450, 250), (675, 375)), (1.25, (1200, 700), (0, 0, 1200, 700), (1500, 875)),
                (1.25, (1200, 700), (3, 5, 101, 203), (126, 254))):
            shot = QPixmap((QSizeF(*size) * scale).toSize())
            shot.setDevicePixelRatio(scale)
            self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)         # the one before
            self.win._select_area_pixmap(taken.append)
            selector, area = self.win.viewer_grid.findChild(dv._AreaSelector), QRect(*area)
            with mock.patch.object(self.win.viewer_grid, 'devicePixelRatioF', lambda: scale, create=True), \
                    mock.patch.object(self.win.viewer_grid, 'size', lambda: QSize(*size)), \
                    mock.patch.object(self.win.viewer_grid, 'grab', lambda: shot):
                told = selector.in_picture(area).size()
                selector._start, selector._cur = area.topLeft(), area.topLeft() + QPoint(area.width(), area.height())
                selector._finish(cancel=False)
            got = taken.pop().size()
            self.assertEqual((got.width(), got.height()), wanted)
            self.assertEqual((told.width(), told.height()), wanted)

    def test_choosing_an_area_ends_when_the_window_changes(self):
        """Moved to another monitor meanwhile, the panels were left dark in part."""
        folder = os.path.join(self.tmp, 'ct')
        write_study(folder, series=[(1, 'Axial', 2)])
        self.win._load_path(folder)
        grid, taken = self.win.viewer_grid, []
        for begun, change in ((False, 'size'), (True, 'size'), (True, 'scale'))[:3 if dv._RATIO_CHANGE else 2]:
            self.win._select_area_pixmap(taken.append)
            selector = grid.findChild(dv._AreaSelector)
            if begun:
                selector._start, selector._cur = QPoint(10, 10), QPoint(90, 90)
            if change == 'size':
                self.win.resize(self.win.width() - 200, 800)
            else:                                   # to a monitor on which it has the same size
                self.app.sendEvent(grid, QEvent(dv._RATIO_CHANGE))
            self.pump(0.1)
            self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
            self.assertIsNone(grid.findChild(dv._AreaSelector))
            self.assertEqual(taken, [])
            self.assertTrue(grid.active_panel._active)
        self.assertEqual(self.win.statusBar().currentMessage(), dv.tr('status_area_cancel'))

    # ── the window ──
    def test_the_layout_goes_by_the_shape_of_the_window(self):
        studies = {}
        for n in (1, 2, 3, 4, 5, 6, 7):
            studies[n] = os.path.join(self.tmp, f'n{n}')
            write_study(studies[n], series=[(k, f'S{k}', 1) for k in range(1, n + 1)], patient_id=f'P{n}')
        for size, two, six in (((1600, 900), '1x2', '2x3'), ((900, 1600), '2x1', '3x2'), ((1440, 850), '1x2', '2x3')):
            self.win.resize(*size)
            self.pump(0.05)
            for n, mode in ((1, '1x1'), (2, two), (3, '2x2'), (4, '2x2'), (5, six), (6, six), (7, '3x3')):
                self.win._show_library(True)            # as when it is opened from the list
                self.win._load_path(studies[n])
                self.assertEqual(self.win.viewer_grid._mode, mode, (size, n))
                self.assertEqual(sum(bool(p.series) for p in self.win.viewer_grid.panels), n)
            for session in list(self.win._sessions):
                self.win._close_session(session)
        # What counts is the room beside the sidebar.
        stack, high = self.win._stack, 1000 - self.win.sidebar.width()
        with mock.patch.object(stack, 'width', lambda: 1000):
            for height, two in ((high - 1, '1x2'), (high + 1, '2x1')):
                with mock.patch.object(stack, 'height', lambda: height):
                    self.assertEqual(self.win._auto_pick_layout(2), two)

    def test_the_names_in_the_tabs_are_never_cut(self):
        tabs, day = self.win._tabs, lambda n: f'202612{n + 10}'
        names = ['홍길동', '김영희', '이철수', '박민수', 'CHOI^JIWOO', '정수빈', '황보관우']
        for n, name in enumerate(names):
            folder = os.path.join(self.tmp, f's{n}')
            write_study(folder, series=[(1, 'Axial', 1)], patient_name=name, patient_id=f'P{n}', study_date=day(n))
            self.win._load_path(folder)
        names = [name.replace('^', ' ') for name in names]

        def look(titles, spare=0):
            """-> the titles on a row of tabs that has just enough room for these.  (The row is only told so:
            how wide they are depends on the font, and no window is larger than the screen.)"""
            measure = tabs.fontMetrics().horizontalAdvance
            around = sum(tabs.tabSizeHint(i).width() - measure(tabs.tabText(i)) for i in range(tabs.count()))
            width = around + sum(map(measure, (library, *titles))) + spare
            with mock.patch.object(tabs, 'width', lambda: width):
                self.app.sendEvent(tabs, QResizeEvent(tabs.size(), tabs.size()))
            for i in range(tabs.count()):
                self.assertGreaterEqual(tabs.tabRect(i).width(), tabs.tabSizeHint(i).width())        # nothing made narrower
            self.assertEqual(tabs.tabText(0), library)
            return [tabs.tabText(i) for i in range(1, tabs.count())]
        library = '📚 라이브러리'
        full = [f'{name} · CT · 2026-12-{n + 10}' for n, name in enumerate(names)]
        some = [f'{name} · CT' for name in names]
        for titles in (full, some, names):
            self.assertEqual(look(titles, 20), titles)
        self.assertEqual(look(names, -300), names)
        self.assertEqual(look(full, -20), some)
        self.assertEqual(look(some, -20), names)
        self.assertEqual(look(full, 20), full)
        # the study before and the one now of a patient are told apart by the date
        folder = os.path.join(self.tmp, 'before')
        write_study(folder, series=[(1, 'Axial', 1)], patient_name='홍길동', patient_id='P0', study_date='20250301')
        self.win._load_path(folder)
        before = '홍길동 · CT · 2025-03-01'
        for others in (full, some, names):
            self.assertEqual(look([full[0], *others[1:], before], 20), [full[0], *others[1:], before])
        # with some closed there is room again
        for session in list(self.win._sessions)[2:]:
            self.win._close_session(session)
        self.assertEqual(look(full[:2], 20), full[:2])

    def test_with_a_tab_closed_there_is_room_again(self):
        tabs = self.win._tabs
        for n in range(3):
            folder = os.path.join(self.tmp, f's{n}')
            write_study(folder, series=[(1, 'Axial', 1)], patient_name=f'김영희{n}', patient_id=f'P{n}')
            self.win._load_path(folder)
        three = sum(tabs.tabSizeHint(i).width() for i in range(4))
        with mock.patch.object(tabs, 'width', lambda: three - 5):
            tabs.fit()
            self.assertEqual(tabs.tabText(2), '김영희1 · CT')
            self.win._close_session(self.win._sessions[0])
            self.assertEqual(tabs.tabText(2), '김영희2 · CT · 2026-12-01')

    def test_a_very_long_title_is_shortened_at_its_end(self):
        folder = os.path.join(self.tmp, 'long')
        write_study(folder, series=[(1, 'Axial', 1)], patient_name='MONTGOMERY-FEATHERSTONE^BARTHOLOMEW ALEXANDER')
        self.win._load_path(folder)
        text = self.win._tabs.tabText(1)
        self.assertTrue(text.startswith('MONTGOMERY-FEATHERSTONE') and text.endswith('…'), text)

    def test_the_text_beside_the_thumbnails_fits(self):
        folder = os.path.join(self.tmp, 'many')
        write_study(folder, series=[(n, 'T2', 120 if n == 1 else 1) for n in range(1, 12)], modality='MR')
        self.win._load_path(folder)
        self.pump(0.05)
        lw = self.win.sidebar.lw
        self.assertEqual(lw.item(0).text(), '[1] T2\n   120 images  MR')
        self.assertEqual(lw.item(1).text(), '[2] T2\n   1 image  MR')
        self.assertGreater(lw.verticalScrollBar().maximum(), 0)
        self.assertEqual(lw.horizontalScrollBar().maximum(), 0)
        self.assertFalse(lw.horizontalScrollBar().isVisible())
        # At a scale of 200 % the letters can be a little wider than they were measured, by less than
        # the padding (6) to their right.
        spare = 0 if lw.devicePixelRatioF() == 1 else 5
        letters, wrapped = QFont('Consolas'), []
        letters.setPixelSize(11)                        # as small as they get
        for n in range(16, 80):
            for _label, pairs in self.win._series_list:
                pairs[0][1].SeriesDescription = text = 'M' * (n // 4) + 'i' * (n % 4)
            self.win.sidebar.populate(self.win._series_list, [QPixmap(144, 144)] * 11)
            self.app.processEvents()
            wanted = max(lw.sizeHintForIndex(lw.model().index(row, 0)).width() for row in range(lw.count()))
            wrapped.append((lw.wordWrap(), QFontMetrics(letters).horizontalAdvance(f'[11] {text}')))
            self.assertTrue(lw.wordWrap() or wanted <= lw.viewport().width() + spare,
                            (n, wanted, lw.viewport().width()))
        # In more than one line from a certain width on.  (Not from a certain n: three i are wider
        # than an M where all letters have the same width.)
        one, more = ([width for how, width in wrapped if how == w] for w in (False, True))
        self.assertLess(max(one), min(more))

    def test_the_first_size_is_large_enough_to_be_maximised(self):
        """Made larger than its first size by the buttons, the window would not fill the screen."""
        for width, height in ((1280, 740), (1440, 852), (2560, 1400)):
            sizes, screen = [], mock.Mock(wraps=self.app.primaryScreen(),
                                          availableGeometry=lambda: QRect(0, 0, width, height))
            with mock.patch.object(dv.DicomViewer, 'showMaximized', lambda win: sizes.append(win.size())), \
                    mock.patch.object(dv.DicomViewer, 'screen', lambda win: screen):
                win = dv.DicomViewer()
            self.addCleanup(close_viewer, win)
            win.showNormal()
            win.resize(width, height)
            self.pump(0.05)
            rows = [tb for tb in win._dynamic_toolbars if tb.actions()]
            self.assertEqual(len(rows) > 1, sum(win._tb_widths) > int(win.width() * 0.98) - 24)
            if width >= 1440:                       # the laptop: two rows of buttons, not three
                self.assertLessEqual(len(rows), 2)
            self.assertGreaterEqual(sizes[0].height(), win.minimumSizeHint().height())
            self.assertGreaterEqual(sizes[0].height(), int(height * 0.8))
            self.assertLessEqual(sizes[0].height(), height)
            self.assertAlmostEqual(sizes[0].width(), width * 0.8, delta=2)

    def test_the_loading_window_is_on_the_monitor_of_the_viewer(self):
        window, tall = self.win._loading_window, QRect(-2160, 0, 1440, 2520)
        screen = mock.Mock(availableGeometry=lambda: tall)
        with mock.patch.object(self.win, 'screen', lambda: screen):
            window._center_on_screen()
            self.assertTrue(tall.contains(window.geometry()), window.geometry())
            # not on one yet
            with mock.patch.object(self.win, 'isVisible', lambda: False):
                window._center_on_screen()
        self.assertTrue(self.app.primaryScreen().geometry().contains(window.geometry().center()))


if __name__ == '__main__':
    unittest.main()
