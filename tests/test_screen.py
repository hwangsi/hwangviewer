"""Tests for what depends on the screen: its scale (100 to 200 %), its size, several
monitors (the real main window).  Needs PyQt6; no display.

    python -m unittest discover -s tests
"""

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
    from PyQt6.QtCore import QEvent, QPoint, QRect, Qt
    from PyQt6.QtGui import QColor, QImage, QPixmap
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
        self.app.sendEvent(panel, QEvent(QEvent.Type.DevicePixelRatioChange))

    def on_screen(self, panel, ratio):
        """-> grey values of the panel as such a screen shows it"""
        pix = QPixmap(round(panel.width() * ratio), round(panel.height() * ratio))
        pix.setDevicePixelRatio(ratio)
        pix.fill(QColor(0, 0, 0))
        panel.render(pix, QPoint())
        return self.grey(pix)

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
                self.assertTrue(any(np.array_equal(seen, once[top - y - dy:bottom - y - dy, left - x - dx:right - x - dx])
                                    for dy in (0, -1, 1) for dx in (0, -1, 1)), (ratio, zoom, pan))
        # and is in the same place at every scale: the annotations go by that
        self.assertEqual(len(sizes), 2, sizes)

    def test_enlarged_a_lot_it_needs_no_more_memory_than_before(self):
        panel = self.lines(400, 300)
        self.at_scale(panel, 2.0)
        for zoom, whole in ((1.0, True), (2.5, True), (9.0, False)):
            panel.zoom = zoom
            panel._make_display()
            size, pix = panel._disp_size, panel._disp_pix
            self.assertLessEqual(pix.width() * pix.height(), max(4100 * 4100, size.width() * size.height()))
            self.assertEqual(pix.devicePixelRatio() == 2.0, whole, zoom)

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
                self.win.copy_active()
                got, box = self.grey(QApplication.clipboard().pixmap()), panel.letterbox()
                self.assertEqual(got.shape, (round(box.height() * ratio), round(box.width() * ratio)))
                edges = [got[0].min(), got[-1].min(), got[:, 0].min(), got[:, -1].min()]
                if zoom == 1.0:                             # the frame at the very edge of the image is there
                    self.assertGreater(min(edges), 100, (width, height, edges))
                else:                                       # enlarged: what is seen of it
                    self.assertEqual(max(edges), 0)
        # beside another panel and moved together, and where there is no image
        folder = os.path.join(self.tmp, 'ct')
        write_study(folder, series=[(1, 'A', 1), (2, 'B', 1)], modality='CT')
        self.win._load_path(folder)
        self.win.viewer_grid.set_image_offset(-60, 0)
        self.pump(0.05)
        panel = self.win.viewer_grid.active_panel
        self.win.copy_active()
        got, box = QApplication.clipboard().pixmap(), panel.letterbox()
        self.assertEqual((got.width(), got.height()), (round(box.width() * ratio), round(box.height() * ratio)))
        panel.clear()
        self.win.copy_active()
        got = QApplication.clipboard().pixmap()
        self.assertEqual((got.width(), got.height()), (round(panel.width() * ratio), round(panel.height() * ratio)))

    def test_the_cross_is_at_the_same_place_of_the_image(self):
        panel = self.lines()
        panel._crosshair = (300.0, 800.0)                       # row, column
        for ratio in (1.0, 1.5, 2.0):
            self.at_scale(panel, ratio)
            img = panel._disp_pix.toImage()
            size = panel._disp_size
            x, y = int(800 * size.width() / 1100), int(300 * size.height() / 1500)
            row = [img.pixelColor(k, int((y - 0) * ratio)) for k in range(img.width())]
            cyan = [c.green() > 200 and c.red() < 90 for c in row]
            self.assertGreater(sum(cyan), img.width() * .4, ratio)            # the dashes
            column = [img.pixelColor(int(x * ratio), k) for k in range(img.height())]
            self.assertGreater(sum(c.green() > 200 and c.red() < 90 for c in column), img.height() * .4, ratio)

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

    def test_nor_is_it_in_pictures_that_are_copied(self):
        folder = os.path.join(self.tmp, 'ct')
        write_study(folder, series=[(1, 'Axial', 2)])
        self.win._load_path(folder)
        panel = self.win.viewer_grid.panels[0]
        for copy in (self.win.copy_active, self.win.copy_all):
            copy()
            got = QApplication.clipboard().pixmap().toImage()
            self.assertTrue(panel._sync_badge.isVisible())
            with mock.patch.object(panel, '_update_sync_badge', panel._sync_badge.hide):
                panel._place_overlays()
                copy()
            self.assertEqual(QApplication.clipboard().pixmap().toImage(), got)
            panel._place_overlays()

    def test_the_size_shown_for_an_area_is_that_of_the_picture(self):
        folder = os.path.join(self.tmp, 'ct')
        write_study(folder, series=[(1, 'Axial', 2)])
        self.win._load_path(folder)
        taken = []
        self.win._select_area_pixmap(taken.append)
        selector = self.win.viewer_grid.findChild(dv._AreaSelector)
        area = QRect(11, 13, 301, 203)
        told = selector.picture_size(area)
        selector._start, selector._cur = area.topLeft(), area.topLeft() + QPoint(area.width(), area.height())
        selector._finish(cancel=False)
        self.assertEqual((taken[0].width(), taken[0].height()), told)
        with mock.patch.object(selector.target, 'devicePixelRatioF', lambda: 1.5, create=True):
            self.assertEqual(selector.picture_size(QRect(0, 0, 450, 250)), (675, 375))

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

    def test_the_names_in_the_tabs_are_never_cut(self):
        tabs, day = self.win._tabs, lambda n: f'202612{n + 10}'
        names = ['홍길동', '김영희', '이철수', '박민수', 'CHOI^JIWOO', '정수빈', '황보관우']
        for n, name in enumerate(names):
            folder = os.path.join(self.tmp, f's{n}')
            write_study(folder, series=[(1, 'Axial', 1)], patient_name=name, patient_id=f'P{n}', study_date=day(n))
            self.win._load_path(folder)
        names = [name.replace('^', ' ') for name in names]

        def look(width):
            self.win.resize(width, 700)
            self.pump(0.05)
            texts = [tabs.tabText(i) for i in range(tabs.count())]
            for i in range(tabs.count()):
                self.assertGreaterEqual(tabs.tabRect(i).width(), tabs.tabSizeHint(i).width())        # nothing made narrower
            self.assertEqual(texts[0], '📚 라이브러리')
            return texts[1:], sum(tabs.tabRect(i).width() for i in range(tabs.count())) <= tabs.width()
        full = [f'{name} · CT · 2026-12-{n + 10}' for n, name in enumerate(names)]
        self.assertEqual(look(2600), (full, True))
        self.assertEqual(look(1300), ([f'{name} · CT' for name in names], True))
        texts, _all_in_view = look(800)
        self.assertEqual(texts, names)
        self.assertEqual(look(2600), (full, True))
        # the study before and the one now of a patient are told apart by the date
        folder = os.path.join(self.tmp, 'before')
        write_study(folder, series=[(1, 'Axial', 1)], patient_name='홍길동', patient_id='P0', study_date='20250301')
        self.win._load_path(folder)
        texts, _all_in_view = look(1500)
        self.assertEqual((texts[0], texts[-1]), ('홍길동 · CT · 2026-12-10', '홍길동 · CT · 2025-03-01'))
        self.assertEqual(texts[1:-1], [f'{name} · CT' for name in names[1:]])
        # with one closed there is room again
        for session in list(self.win._sessions)[:5]:
            self.win._close_session(session)
        self.pump(0.05)
        self.assertEqual([tabs.tabText(i) for i in range(1, tabs.count())], [*full[5:], '홍길동 · CT · 2025-03-01'])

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
            self.assertEqual(bool(win._toolbar2.actions()), width < 2000)                # a second row of them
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
