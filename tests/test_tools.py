"""The image menu, the lines and links between panels, two studies side by side, movies and
slides: the real main window, with a library in a temporary folder.  Needs PyQt6; no display.

    python -m unittest discover -s tests
"""

import gc
import itertools
import os
import string
import sys
import threading
import time
import unittest
import zipfile
from pathlib import Path
from unittest import mock

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

from qt_wait import until_idle                                          # noqa: E402
from test_annotations import HAVE_QT, Case                              # noqa: E402

if HAVE_QT:
    from PyQt6.QtCore import QEvent, QEventLoop, QPoint, QPointF, QRect, Qt, QTimer
    from PyQt6.QtGui import QFontMetrics, QImage, QMouseEvent, QPainter, QWheelEvent
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QApplication, QDialog, QFileDialog, QMessageBox
    import dicom_viewer as dv
    import hv_save
    import hv_tools

import numpy as np                                                      # noqa: E402
import pydicom                                                          # noqa: E402
import hv_look                                                          # noqa: E402
import hv_marks as hvm                                                  # noqa: E402
import hv_movie                                                         # noqa: E402
import hv_collection as hvc                                              # noqa: E402
from films import FRAMES, film, number_of                               # noqa: E402
from make_dicom import (change, generate_uid, region, write_file, write_film, write_study, write_us,     # noqa: E402
                        write_views)

AXIAL, SAGITTAL = [1, 0, 0, 0, 1, 0], [0, 1, 0, 0, 0, -1]


class ToolCase(Case):
    def stack(self, folder, series, *, uid=None, frame=None, lowest=0.0, **tags):
        """A study of 64 x 64 mm images 3 mm apart: series = [(description, n, orientation)]
        -> its UID.  lowest: where the first axial image is"""
        uid, frame = uid or generate_uid(), frame or generate_uid()
        for no, (description, n, orientation) in enumerate(series, 1):
            series_uid = generate_uid()
            for k in range(n):
                path = os.path.join(self.data, folder, f's{no}', f'{k:03}.dcm')
                write_file(path, study_uid=uid, series_uid=series_uid, instance_number=k + 1, series_number=no,
                           series_description=description, **{'modality': 'MR', **tags})
                at = [-32, -32, lowest + 3 * k] if orientation is AXIAL else [3 * k - 3 * n / 2, -32, lowest + 64]
                change(path, ImageOrientationPatient=orientation, ImagePositionPatient=at, PixelSpacing=[1, 1],
                       FrameOfReferenceUID=frame, WindowCenter=1100, WindowWidth=600)
        return uid

    def height(self, panel):
        return float(panel.series[panel.idx][1].ImagePositionPatient[2])

    def wheel(self, panel, notches, shift=False):
        at = QPointF(panel.rect().center())
        self.app.sendEvent(panel, QWheelEvent(
            at, panel.mapToGlobal(at), QPoint(), QPoint(0, 120 * notches), Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.ShiftModifier if shift else Qt.KeyboardModifier.NoModifier,
            Qt.ScrollPhase.NoScrollPhase, False))
        self.app.processEvents()

    def hover(self, panel, row, column):
        at = QPointF(*panel._image_to_screen(row, column))
        self.app.sendEvent(panel, QMouseEvent(QEvent.Type.MouseMove, at, panel.mapToGlobal(at), Qt.MouseButton.NoButton,
                                              Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier))

    def seen(self, panel):
        """The image as it is drawn -> array of its greys"""
        image = panel._disp_pix.toImage().convertToFormat(dv.QImage.Format.Format_Grayscale8)
        return np.frombuffer(image.constBits().asstring(image.sizeInBytes()), np.uint8).reshape(
            image.height(), image.bytesPerLine())[:, :image.width()].astype(int)

    def let_go(self):
        """The panels from before go.  In the program they do by themselves; in a test, where only
        processEvents() is called, they stay to the end of the run, with all their images."""
        loop = QEventLoop()
        QTimer.singleShot(1, loop.quit)
        loop.exec()
        gc.collect()

    def said(self):
        return self.win.statusBar().currentMessage()

    def link(self, *panels):
        self.win.sync_manager.ctrl_clear()
        for p in panels:
            self.win.sync_manager.ctrl_add(p)


@unittest.skipUnless(HAVE_QT, "PyQt6 is not installed")
class Looks(ToolCase):
    """Which way up, and how bright."""

    def test_turns(self):
        panel = self.open()[0]
        before = self.seen(panel)
        for key, want in ((Qt.Key.Key_Period, np.rot90(before, -1)), (Qt.Key.Key_Comma, before),
                          (Qt.Key.Key_H, before[:, ::-1]), (Qt.Key.Key_V, before[::-1, ::-1])):
            self.key(key)
            self.assertEqual(self.seen(panel).shape, want.shape)
            self.assertLess(np.abs(self.seen(panel) - want).mean(), 1, key)
        self.assertIn('rotated 180°', panel._window_text())
        self.key(Qt.Key.Key_I)
        self.assertLess(np.abs(self.seen(panel) + want - 255).mean(), 1)
        self.assertIn('inverted', panel._window_text())
        # only this panel, and only until another series is in it
        other = self.win.viewer_grid.panels[1]
        self.assertEqual((other.turn, other.inverted), (hv_look.AS_IT_IS, False))
        self.win.reset_image_offset()                       # Ctrl+G
        self.assertEqual((panel.turn, panel.inverted), (hv_look.AS_IT_IS, False))
        self.key(Qt.Key.Key_Period)
        panel.load_series(other.series)
        self.assertEqual(panel.turn, hv_look.AS_IT_IS)

    def test_the_line_below_fits(self):
        """Turned, flipped and inverted: more words than a small panel has room for."""
        panel = self.open()[0]
        for key in Qt.Key.Key_H, Qt.Key.Key_Period, Qt.Key.Key_I:
            self.key(key)
        for width in 1000, 400, 250, 180:
            measure = QFontMetrics(panel._overlay_font(width)[0]).horizontalAdvance
            lines = panel._window_lines(measure, width)
            self.assertEqual('   '.join(lines), panel._window_text())
            self.assertLessEqual(max(map(measure, lines)), width - 10, lines)
        self.assertGreater(len(lines), 1)
        # and the rest of the text makes room for it, on both sides
        written = []

        class Painter(QPainter):
            def drawText(self, *args):
                if isinstance(args[0], QRect):
                    room, flags, text = args
                    width = self.fontMetrics().horizontalAdvance(text)
                    written.append((QRect(room.right() - width, room.y(), width, 8), text))
                else:
                    x, y, text = args
                    written.append((QRect(x, y - 8, self.fontMetrics().horizontalAdvance(text), 8), text))
        for ds in {id(ds): ds for _path, ds in panel.series}.values():
            ds.FlipAngle, ds.RepetitionTime, ds.EchoTime = 150, 4000, 100
        panel.load_series(panel.series)
        for key in Qt.Key.Key_H, Qt.Key.Key_Period, Qt.Key.Key_I:
            self.key(key)
        image = QImage(235, 235, QImage.Format.Format_RGB32)
        painter = Painter(image)
        try:
            panel._paint_overlay(painter, 0, 0, 235, 235)
        finally:
            painter.end()                   # (before the image is gone)
        self.assertTrue([text for _room, text in written if text.startswith('FA')], written)
        for i, (room, text) in enumerate(written):
            for other, its in written[:i]:
                self.assertFalse(text != its and room.intersects(other), (text, its))

    def test_drawing_on_a_turned_image(self):
        """The points are those of the file, whichever way up it is shown."""
        panel = self.open()[0]
        self.key(Qt.Key.Key_Period)                         # the left side is now above
        box = panel.letterbox()
        k = box.width() / 64
        row, column = 40, 10
        x, y = panel._image_to_screen(row, column)
        self.assertAlmostEqual(x - box.x(), (64 - row) * k, delta=1.5)
        self.assertAlmostEqual(y - box.y(), column * k, delta=1.5)
        self.tool('measure')
        self.drag(panel, (40, 10), (40, 20), (40, 30))
        mark = panel.annotations()[0]
        self.near(mark['points'], [(40, 10), (40, 30)])
        length = mark['value']['length']
        self.key(Qt.Key.Key_H)
        self.assertEqual(panel.annotations()[0]['value']['length'], length)
        # the values of a region too: it is the same pixels
        self.tool('roi')
        self.drag(panel, (20, 20), (30, 30), (44, 44))
        mark = next(m for m in panel.annotations() if m['type'] == 'roi')
        arr = panel._pixel_cache[panel.idx]
        self.assertEqual(mark['value'], hvm.region('roi', mark['points'], arr, (0.8, 0.8), 'HU'))

    def test_turning_an_enlarged_image(self):
        """What is in the middle stays there."""
        panel = self.open()[0]
        panel.zoom = 4.0
        panel._render()
        panel._pan_offset_x, panel._pan_offset_y = 200, -300
        middle = panel.rect().center()
        place = panel._screen_to_image(middle.x(), middle.y())
        for key in (Qt.Key.Key_Period, Qt.Key.Key_V, Qt.Key.Key_Comma, Qt.Key.Key_H):
            self.key(key)
            for a, b in zip(panel._screen_to_image(middle.x(), middle.y()), place):
                self.assertAlmostEqual(a, b, delta=0.3)

    def test_presets(self):
        ct = self.open()[0]
        self.key(Qt.Key.Key_2)
        self.assertEqual((ct.wl, ct.ww), (-600, 1500))
        self.key(Qt.Key.Key_R)
        self.assertEqual((ct.wl, ct.ww), (ct.initial_wl, ct.initial_ww))
        self.stack('mr', [('T2', 3, AXIAL)])
        mr = self.open('mr')[0]
        self.key(Qt.Key.Key_2)                              # those numbers mean HU
        self.assertEqual((mr.wl, mr.ww), (1100, 600))
        self.assertEqual(self.said(), dv.tr('tool_ct_only'))
        ids = dict(study_uid=generate_uid(), series_uid=generate_uid())
        write_file(os.path.join(self.data, 'mixed', '1.dcm'), instance_number=1, **ids)
        write_us(os.path.join(self.data, 'mixed', '2.dcm'), instance_number=2, **ids)
        panel = self.open('mixed')[0]
        panel.bring(1)                                      # one in colour among others in grey
        self.win.tools.ask_window()
        self.assertIsNone(self.app.activeModalWidget())
        self.assertEqual(self.said(), dv.tr('tool_no_window'))

    def test_those_of_the_file(self):
        for path in Path(self.data, 'a').rglob('*.dcm'):
            change(path, WindowCenter=[40, 400], WindowWidth=[400, 2000], WindowCenterWidthExplanation=['SOFT', 'BONE'])
        panel, menu = self.open()[0], self.win.tools.windows
        for _ in range(2):                                  # (and not once more each time)
            menu.aboutToShow.emit()
            own = [a for a in menu.actions() if 'SOFT' in a.text() or 'BONE' in a.text()]
            self.assertEqual([a.text() for a in own], ['SOFT   (40 / 400)', 'BONE   (400 / 2000)'])
        own[1].trigger()
        self.assertEqual((panel.wl, panel.ww), (400, 2000))

    def test_numbers(self):
        panel = self.open()[0]
        before = panel.wl, panel.ww
        for accept in False, True:
            self.key(Qt.Key.Key_L, Qt.KeyboardModifier.ControlModifier)
            dialog = self.app.activeModalWidget()
            self.assertIsInstance(dialog, hv_tools.WindowDialog)
            self.assertEqual((dialog.level.value(), dialog.width_.value()), before)
            dialog.level.setValue(77)
            dialog.width_.setValue(333)
            self.assertEqual((panel.wl, panel.ww), (77, 333))       # while it is typed
            (dialog.accept if accept else dialog.reject)()
            self.pump(0.02)
            self.assertEqual((panel.wl, panel.ww), (77, 333) if accept else before)
        # what is linked follows while it is typed, and has its own again when it is not wanted
        one, two = self.win.viewer_grid.panels[:2]
        one.set_window(40, 400)
        two.set_window(-600, 1500)
        self.link(one, two)
        self.win.tools.ask_window()
        dialog = self.app.activeModalWidget()
        dialog.level.setValue(100)
        self.assertEqual((two.wl, two.ww), (100, 400))
        dialog.reject()
        self.assertEqual([(p.wl, p.ww) for p in (one, two)], [(40, 400), (-600, 1500)])

    def test_small_values(self):
        """An ADC map in mm²/s: with whole numbers for the window it was black or white."""
        uid, series = generate_uid(), generate_uid()
        path = os.path.join(self.data, 'adc', '1.dcm')
        write_file(path, study_uid=uid, series_uid=series, modality='MR')
        ds = pydicom.dcmread(path)
        ds.RescaleSlope, ds.RescaleIntercept = 1e-6, 0
        ds.PixelData = np.linspace(0, 3000, 64 * 64).astype(np.uint16).tobytes()
        ds.WindowCenter, ds.WindowWidth = 0.0015, 0.003
        ds.save_as(path)
        panel = self.open('adc')[0]
        self.assertGreater(len(np.unique(self.seen(panel))), 100)
        self.assertIn('WL 0.00150  WW 0.00300', panel._window_text())
        at = panel.rect().center()
        button = Qt.MouseButton.RightButton
        for kind, place in ((QEvent.Type.MouseButtonPress, at), (QEvent.Type.MouseMove, at + QPoint(50, 0)),
                            (QEvent.Type.MouseButtonRelease, at + QPoint(50, 0))):
            self.app.sendEvent(panel, QMouseEvent(kind, QPointF(place), panel.mapToGlobal(QPointF(place)), button, button,
                                                  Qt.KeyboardModifier.NoModifier))
        self.assertTrue(0.00301 < panel.ww < 0.02, panel.ww)
        self.assertGreater(len(np.unique(self.seen(panel))), 30)

    def test_the_value_below_the_mouse(self):
        panel = self.open()[0]
        told = []
        with mock.patch.object(type(self.win), 'show_value', lambda _win, text: told.append(text)):
            self.hover(panel, 20.5, 30.5)
            value = panel._pixel_cache[panel.idx][20, 30]
            self.assertEqual(told[-1], f"x 30  y 20   {value:.0f} HU")
            self.key(Qt.Key.Key_Period)                     # the same pixel is somewhere else now
            self.hover(panel, 20.5, 30.5)
            self.assertEqual(told[-1], f"x 30  y 20   {value:.0f} HU")
            # so it is after zooming, with the mouse where it was
            at = QPointF(panel.letterbox().center()) + QPointF(25, 37)
            for turn in (1, 1, -1):
                self.app.sendEvent(panel, QMouseEvent(QEvent.Type.MouseMove, at, panel.mapToGlobal(at),
                                                      Qt.MouseButton.NoButton, Qt.MouseButton.NoButton,
                                                      Qt.KeyboardModifier.NoModifier))
                panel._handle_wheel(480 * turn, Qt.KeyboardModifier.ControlModifier)
                row, column = panel._screen_to_image(at.x(), at.y())
                self.assertTrue(told[-1].startswith(f"x {int(column)}  y {int(row)}   "), (told[-1], row, column))
            self.app.sendEvent(panel, QEvent(QEvent.Type.Leave))
            self.assertEqual(told[-1], '')

    def test_beside_an_enlarged_image_there_is_nothing(self):
        """What is enlarged goes on behind the edge of its frame; nobody sees it there."""
        self.open()
        self.win.viewer_grid.set_layout('1x1')
        panel, told = self.win.viewer_grid.panels[0], []
        panel.zoom = 3
        panel.turn_to((0, True))
        box = panel.letterbox()
        self.assertGreater(box.x(), 40)
        beside, inside = QPointF(box.x() - 20, box.center().y()), QPointF(box.x() + 20, box.center().y())
        self.assertEqual(panel._screen_to_image(beside.x(), beside.y()), (None, None))
        self.assertIsNotNone(panel._screen_to_image(inside.x(), inside.y())[0])
        self.tool('measure')
        with mock.patch.object(type(self.win), 'show_value', lambda _win, text: told.append(text)):
            for start, n in (beside, 0), (inside, 1):
                for what, at in (('Press', start), ('Move', start + QPointF(60, 40)), ('Release', start + QPointF(60, 40))):
                    place = panel.mapTo(self.win, at.toPoint())
                    if what == 'Move':
                        QTest.mouseMove(self.win.windowHandle(), place)
                    else:
                        getattr(QTest, 'mouse' + what)(self.win.windowHandle(), Qt.MouseButton.LeftButton,
                                                       Qt.KeyboardModifier.NoModifier, place)
                    self.app.processEvents()
                self.assertEqual(len(panel.annotations()), n)
            self.tool(None)
            for at, some in (inside, True), (beside, False):
                self.app.sendEvent(panel, QMouseEvent(QEvent.Type.MouseMove, at, panel.mapToGlobal(at),
                                                      Qt.MouseButton.NoButton, Qt.MouseButton.NoButton,
                                                      Qt.KeyboardModifier.NoModifier))
                self.assertEqual(bool(told[-1]), some)

    def test_frames_with_a_curve_of_their_own(self):
        path, groups = os.path.join(self.data, 'mf', '1.dcm'), []
        write_file(path, study_uid=generate_uid(), series_uid=generate_uid(), modality='MR')
        for k in range(3):
            group, window, place = (pydicom.Dataset() for _ in range(3))
            window.WindowCenter, window.WindowWidth, window.VOILUTFunction = 200, 100, 'SIGMOID'
            place.ImagePositionPatient = [0, 0, 3 * k]
            group.FrameVOILUTSequence, group.PlanePositionSequence = [window], [place]
            groups.append(group)
        change(path, NumberOfFrames=3, PerFrameFunctionalGroupsSequence=groups, RescaleSlope=1, RescaleIntercept=0,
               PixelData=np.stack([np.full((64, 64), v, np.uint16) for v in (100, 200, 300)]).tobytes())
        panel, greys = self.open('mf')[0], []
        self.assertEqual((panel.wl, panel.ww), (200, 100))
        for i in range(3):
            panel.bring(i)
            greys.append(int(self.seen(panel)[30, 30]))
        self.assertEqual(greys[1], 127)                     # 255 / (1 + e^±4): with a line it would be 0 and 255
        self.assertTrue(2 < greys[0] < 8 and 247 < greys[2] < 253, greys)

    def test_key_images_of_a_file_with_a_table(self):
        """The table of the file is for how the file says it is to be seen, not for a window of the user."""
        path = os.path.join(self.data, 'lut', '1.dcm')
        write_file(path, study_uid=generate_uid(), series_uid=generate_uid(), modality='MR')
        table = pydicom.Dataset()
        table.LUTDescriptor, table.LUTData = [256, 0, 8], np.arange(255, -1, -1, dtype=np.uint16).tobytes()
        change(path, VOILUTSequence=[table], RescaleSlope=1, RescaleIntercept=0,
               PixelData=np.tile(np.arange(0, 256, 4, dtype=np.uint16), (64, 1)).tobytes())
        for window in None, (100, 200):
            panel = self.open('lut')[0]
            if window is not None:
                panel.set_window(*window)
            want = self.seen(panel)
            self.assertEqual(want[30, 5] < want[30, -5], window is not None)
            self.win._toggle_key_image()
            self.win._show_key_images()
            self.assertTrue(panel.keys)
            self.assertLess(np.abs(self.seen(panel) - want).max(), 2, window)
            target = os.path.join(self.tmp, 'keys.pptx')
            self.assertTrue(self.win.saver.write_slides(target, 'keys', 1, False, False))
            with zipfile.ZipFile(target) as z:
                image = QImage.fromData(z.read('ppt/media/image1.png'))
            self.assertEqual(image.pixelColor(10, 800).red() < image.pixelColor(1590, 800).red(), window is not None)
            self.win._show_key_images()
            self.win._toggle_key_image()
            self.win._close_session(self.win._session)

    def test_what_low_values_are_white_looks_like(self):
        path = os.path.join(self.data, 'xr', '1.dcm')
        write_file(path, study_uid=generate_uid(), series_uid=generate_uid(), modality='CR')
        plain = self.seen(self.open('xr')[0])
        change(path, PhotometricInterpretation='MONOCHROME1')
        self.win._close_session(self.win._session)
        panel = self.open('xr')[0]
        self.assertLess(np.abs(self.seen(panel) + plain - 255).mean(), 1)
        self.key(Qt.Key.Key_I)
        self.assertLess(np.abs(self.seen(panel) - plain).mean(), 1)

    def test_pixels_that_are_not_square(self):
        uid = generate_uid()
        path = os.path.join(self.data, 'wide', '1.dcm')
        write_file(path, study_uid=uid, series_uid=generate_uid(), modality='CT')
        change(path, PixelSpacing=[1.0, 0.5])
        panel = self.open('wide')[0]
        self.assertAlmostEqual(panel._disp_size.height() / panel._disp_size.width(), 2, delta=0.02)
        self.tool('measure')
        self.drag(panel, (10, 32), (30, 32), (50, 32))
        self.assertAlmostEqual(panel.annotations()[0]['value']['length'], 40, delta=0.8)

    def test_angle(self):
        panel = self.open()[0]
        self.tool('angle')
        self.drag(panel, (10, 30), (30, 30), (40, 30))      # two lines, each dragged
        self.assertEqual(panel.annotations(), [])
        self.drag(panel, (40, 30), (40, 40), (40, 60))
        mark = panel.annotations()[0]
        self.near(mark['points'], [(10, 30), (40, 30), (40, 60)])
        self.assertAlmostEqual(mark['value']['angle'], 90, delta=1.5)
        for at in (50, 5), (50, 25), (58, 25):              # or three clicks
            self.drag(panel, at)
        self.assertEqual(len(panel.annotations()), 2)
        self.drag(panel, (20, 5), (20, 10), (20, 20))       # one that is not finished
        self.key(Qt.Key.Key_Escape)
        self.assertEqual(len(panel.annotations()), 2)
        self.assertEqual(len(self.library.marks_of(self.uid)), 2)


@unittest.skipUnless(HAVE_QT, "PyQt6 is not installed")
class Tags(ToolCase):
    def test_it_goes_along_with_the_images(self):
        panel = self.open()[0]
        self.key(Qt.Key.Key_D, Qt.KeyboardModifier.ControlModifier)
        window = self.win.tools._tags
        self.addCleanup(window.close)
        rows = {row[1]: row for row in window.model.rows}
        self.assertEqual(rows['(0010,0020)'][2:], ('Patient ID', 'LO', '12345678'))
        self.assertIn('(0002,0010)', rows)                  # what the file says of itself
        number = rows['(0020,0013)'][4]
        panel._navigate_slice(1)
        window.follow()
        self.assertEqual({row[1]: row for row in window.model.rows}['(0020,0013)'][4], str(int(number) + 1))
        for text in 'patient id', '00100020', '(0010,0020)', '12345678':
            window.search.setText(text)
            self.assertEqual([row[1] for row in window.model.rows if row[1] == '(0010,0020)'], ['(0010,0020)'], text)
            self.assertLess(len(window.model.rows), 4)
        window.table.selectRow(0)
        window.copy()
        self.assertIn('12345678', QApplication.clipboard().text())
        # not where the answer is not to be seen, and nothing of a tab that is closed
        window.search.clear()
        self.win.viewer_grid.hide_diagnosis(True)
        window.follow()
        self.assertEqual((window.model.rows, window.which.text()), ([], dv.tr('tags_hidden')))
        self.win.viewer_grid.hide_diagnosis(False)
        window.follow()
        self.assertTrue(window.model.rows)
        self.win.toggle_library()
        window.follow()
        self.assertEqual(window.model.rows, [])
        window.close()
        self.assertFalse(window._timer.isActive())

    def test_while_a_clip_plays(self):
        """Not read again for each frame; but when it is another image, or is hidden now, at once."""
        write_us(os.path.join(self.data, 'clip', '1.dcm'), frames=8, patient_id='BETA', study_description='SECRET')
        still, clip = self.open()[0], self.open('clip')[0]
        self.win._activate_session(self.win._sessions[-2])
        self.win.tools.show_tags()
        window = self.win.tools._tags
        self.addCleanup(window.close)

        def rows():
            return {row[1]: row[4] for row in window.model.rows}
        self.assertEqual(rows()['(0010,0020)'], str(still._get_ds().PatientID))
        self.win._activate_session(self.win._sessions[-1])
        clip.player.start()
        self.addCleanup(clip.player.stop)
        window.follow()
        self.assertEqual((clip.player.on, rows()['(0010,0020)'], rows()['(0008,1030)']), (True, 'BETA', 'SECRET'))
        with mock.patch.object(hv_tools, 'tag_rows', side_effect=AssertionError):
            clip._navigate_slice(1)
            clip.player.start()
            window.follow()
        self.win.viewer_grid.hide_diagnosis(True)
        QApplication.clipboard().setText('before')
        window.table.selectAll()
        window.copy()                                       # (before the next look at the panel)
        self.assertEqual((clip.player.on, rows(), QApplication.clipboard().text()), (True, {}, 'before'))

    def test_it_is_in_the_language_of_the_rest(self):
        self.open()
        self.win.tools.show_tags()
        window = self.win.tools._tags
        self.addCleanup(window.close)
        for lang in 'es', 'ko':
            dv.LocaleManager.instance()._lang = lang        # (the case puts it back)
            self.win.retranslate()
            words = hv_tools.STRINGS[lang]
            self.assertEqual((window.windowTitle(), window.search.placeholderText(), window.hint.text()),
                             (words['tags_title'], words['tags_search'], words['tags_hint']))
            self.assertEqual([window.model.headerData(i, Qt.Orientation.Horizontal) for i in range(4)],
                             words['tags_head'].split('|'))

    def test_where_it_appears(self):
        """At the right, and not on the tabs, even if the window of the viewer is further down."""
        self.open()
        room = self.win.screen().availableGeometry()
        self.win.move(room.x(), room.y() + room.height() // 3)
        self.app.processEvents()
        self.win.tools.show_tags()
        window, grid = self.win.tools._tags, self.win.viewer_grid
        self.addCleanup(window.close)
        self.assertTrue(room.contains(window.geometry()), (room, window.geometry()))
        self.assertGreaterEqual(window.y(), grid.mapToGlobal(QPoint()).y())
        edge = min(grid.mapToGlobal(QPoint(grid.width(), 0)).x(), room.right() + 1)
        self.assertLess(abs(window.geometry().right() - edge), 20)

    def test_rows(self):
        ds = pydicom.Dataset()
        ds.PatientName = '홍^길동'
        ds.add_new((0x0009, 0x0010), 'LO', 'VENDOR')
        ds.add_new((0x0009, 0x1001), 'OB', b'\x01\x02\x03\x04')
        ds.add_new((0x0009, 0x1002), 'UN', b'B-VALUE 50 ')
        ds.ImageType = ['ORIGINAL', 'PRIMARY']
        ds.ReferencedSeriesSequence = [pydicom.Dataset() for _ in range(130)]
        for i, item in enumerate(ds.ReferencedSeriesSequence):
            item.SeriesInstanceUID = f'1.{i}'
        rows = hv_tools.tag_rows(ds)
        text = {(row[1], row[2]): row[4] for row in rows}
        self.assertEqual(text['(0010,0010)', "Patient's Name"], '홍^길동')
        self.assertEqual([row[4] for row in rows if row[1].startswith('(0009,10')], ['4 bytes', 'B-VALUE 50'])
        self.assertEqual(text['(0008,0008)', 'Image Type'], 'ORIGINAL\\PRIMARY')
        self.assertEqual(len([row for row in rows if row[2] == 'Series Instance UID']), 100)
        self.assertEqual(rows[-1][2], '… 30')


@unittest.skipUnless(HAVE_QT, "PyQt6 is not installed")
class Panels(ToolCase):
    """What the panels have to do with each other."""

    def test_reference_lines(self):
        self.stack('a2', [('ax', 21, AXIAL), ('sag', 9, SAGITTAL)])
        axial, sagittal = self.open('a2')[:2]
        self.assertIsNone(sagittal.reference)
        self.key(Qt.Key.Key_L)
        self.assertEqual(self.said(), dv.tr('tool_lines_on'))
        (r0, c0), (r1, c1) = sagittal.reference             # z = 30: 34 mm below the top
        self.assertEqual((r0, r1, {c0, c1}), (34.5, 34.5, {0.0, 64.0}))
        self.assertIsNone(axial.reference)
        self.wheel(axial, -2)
        self.assertEqual(sagittal.reference[0][0], 28.5)
        self.win.viewer_grid._activate(sagittal)
        self.assertIsNone(sagittal.reference)
        self.assertIsNotNone(axial.reference)
        # also in the tabs that are opened after it, and not in another patient
        self.stack('b2', [('sag', 3, SAGITTAL)])
        self.win.compare([(s, [str(p) for p in Path(self.data, name).rglob('*.dcm')]) for s, name in (('x', 'a2'), ('y', 'b2'))])
        self.assertTrue(self.win.viewer_grid.lines)
        self.assertEqual([p.reference for p in self.win.viewer_grid.panels], [None, None])
        self.key(Qt.Key.Key_L)
        self.assertFalse(any(s.grid.lines for s in self.win._sessions))

    def test_the_cross_only_where_the_place_is(self):
        self.stack('a2', [('ax', 21, AXIAL), ('sag', 9, SAGITTAL), ('ax2', 21, AXIAL)])
        other = generate_uid()                              # somebody else, in the same folder
        self.stack('a2/other', [('ax', 21, AXIAL)], uid=other, patient_name='LEE^OTHER', patient_id='2')
        panels = self.open('a2')
        self.assertEqual(len(panels), 4)
        grid, source = self.win.viewer_grid, panels[0]
        stranger = next(p for p in panels if str(p.series[0][1].PatientID) == '2')
        source, sagittal, second = (p for p in panels if p is not stranger)
        before = stranger.idx
        grid._on_cross_clicked(source, [5.0, 3.0, 12.0])
        self.assertEqual(second.idx, 4)
        self.near([second._crosshair], [(35.5, 37.5)])
        self.near([sagittal._crosshair], [(52.5, 35.5)])
        self.assertEqual((stranger.idx, stranger._crosshair), (before, None))
        self.assertEqual(self.said(), dv.tr('cross_left_out').format(n=1))
        at = sagittal.idx
        grid._on_cross_clicked(source, [30.0, 3.0, 12.0])   # beside the sagittal images
        self.assertEqual((sagittal.idx, sagittal._crosshair), (at, None))

    def test_the_cross_among_key_images(self):
        """Of two patients, in one panel: the cross looks for its place among those of its own patient."""
        for name, pid in ('a1', 'A'), ('b1', 'B'):
            self.stack(name, [('ax', 7, AXIAL)], patient_id=pid, patient_name='KIM^' + pid)
        self.assertTrue(self.win.compare([(name, [str(p) for p in Path(self.data, name).rglob('*.dcm')])
                                          for name in ('a1', 'b1')]))
        grid = self.win.viewer_grid
        keys, source = grid.panels
        for panel, i in (keys, 1), (source, 4):
            grid._activate(panel)
            panel.bring(i)
            self.win._toggle_key_image()
        grid._activate(keys)
        self.win._show_key_images()
        self.assertEqual([str(ds.PatientID) for _path, ds in keys.series], ['A', 'B'])
        keys.bring(0)
        grid._on_cross_clicked(source, [1.0, 2.0, 12.0])
        self.assertEqual((str(keys._get_ds().PatientID), self.height(keys)), ('B', 12))
        self.near([keys._crosshair], [(34.5, 33.5)])
        self.wheel(keys, 1)                                 # the other patient, whose place it is not
        self.assertEqual((str(keys._get_ds().PatientID), keys._crosshair), ('A', None))
        self.wheel(keys, -1)
        self.near([keys._crosshair], [(34.5, 33.5)])
        keys.bring(0)
        grid._on_cross_clicked(source, [1.0, 2.0, 3.0])     # where only the other patient has an image
        self.assertEqual((keys.idx, keys._crosshair), (0, None))
        self.wheel(keys, -1)
        self.assertIsNone(keys._crosshair)

    def test_the_cross_is_on_its_slice(self):
        """It marks a place in the patient: not on the images above and below it."""
        self.stack('a2', [('ax', 9, AXIAL), ('ax2', 9, AXIAL)])
        one, two = self.open('a2')[:2]
        self.key(Qt.Key.Key_X)
        one._emit_cross_click(QPointF(*one._image_to_screen(20.5, 30.5)))
        at = one.idx
        self.assertEqual(two.idx, at)
        for panel in one, two:
            self.near([panel._crosshair], [(20.5, 30.5)])
            self.wheel(panel, -2)
            self.assertEqual((panel.idx, panel._crosshair), (at + 2, None))
            self.wheel(panel, 2)
            self.near([panel._crosshair], [(20.5, 30.5)])
        self.key(Qt.Key.Key_X)
        self.wheel(one, 1)
        self.wheel(one, -1)
        self.assertEqual([p._crosshair for p in (one, two)], [None, None])

    def test_two_places_in_one_study(self):
        """The patient lay down twice: one study, two counts of the heights."""
        uid = generate_uid()
        for name, lowest in ('b/1', 0.0), ('b/2', 500.0):
            self.stack(name, [('ax', 7, AXIAL)], uid=uid, lowest=lowest)
        one, two = self.open('b')[:2]
        self.link(one, two)
        before = self.height(two) - self.height(one)
        self.wheel(one, -1)
        self.assertEqual(self.height(two) - self.height(one), before)
        self.tool('roi')
        self.drag(one, (20, 20), (30, 30), (40, 40))
        self.assertEqual((len(one.annotations()), len(two.annotations())), (1, 0))
        self.assertEqual(self.said(), dv.tr('mark_left_out').format(n=1))

    def test_a_region_only_where_its_place_is(self):
        """Not on an image that is the nearest, but far; and not on another plane, where it is a line."""
        uid, frame = generate_uid(), generate_uid()
        self.stack('b/1', [('ax', 9, AXIAL), ('sag', 9, SAGITTAL)], uid=uid, frame=frame)
        self.stack('b/2', [('ax2', 4, AXIAL)], uid=uid, frame=frame)
        panels = [p for p in self.open('b') if p.series]
        axial, sagittal, few = (next(p for p in panels if p.series[0][1].SeriesDescription == name)
                                for name in ('ax', 'sag', 'ax2'))
        self.link(*panels)
        self.tool('roi')
        for height, n in (6, 1), (18, 1):
            self.win.sync_manager.ctrl_clear()
            axial.bring(height // 3)
            few.bring(0)
            self.link(*panels)
            self.drag(axial, (20, 20), (30, 30), (40, 40))
            self.assertEqual(len(axial.annotations()), 1)
            self.assertEqual(sum(len(self.win.marks.on(image)) for image in few.series), n)
        self.assertFalse(any(self.win.marks.on(image) for image in sagittal.series))

    def test_a_region_only_as_it_is(self):
        """Where it would be cut off or have another shape there is none, and the user is told."""
        c = 2 ** -.5
        places = {'same': (AXIAL, [-32, -32]), 'quarter': ([0, 1, 0, -1, 0, 0], [32, -32]),
                  'aside': (AXIAL, [-32, 0]), 'turned': ([c, c, 0, -c, c, 0], [0, -64 * c])}
        uid, frame = generate_uid(), generate_uid()
        self.stack('b', [(name, 3, AXIAL) for name in places], uid=uid, frame=frame)
        for no, (orientation, corner) in enumerate(places.values(), 1):
            for path in Path(self.data, 'b', f's{no}').glob('*.dcm'):
                change(path, ImageOrientationPatient=orientation, ImagePositionPatient=[*corner, 3 * int(path.stem)])
        panels = self.open('b')
        self.link(*panels)
        area = lambda p: [round(m['value']['area']) for m in p.annotations()]       # noqa: E731
        self.tool('roi')
        self.drag(panels[0], (16, 24), (30, 30), (40, 36))              # 24 x 12 mm, in the middle of the others
        first = area(panels[0])
        self.assertEqual([area(p) for p in panels], [first, first, [], []])
        self.near(panels[1].annotations()[0]['points'], [(29, 16), (41, 40)])
        self.assertEqual(self.said(), dv.tr('mark_left_out').format(n=2))
        # the corners of an outline can be turned; it has to be in the image, too
        self.tool('polygon')
        for at in (44, 30), (54, 30), (54, 38), (44, 38), (44, 30):
            self.drag(panels[0], at)
        self.assertEqual([len(panel.annotations()) for panel in panels], [2, 2, 1, 1])
        for panel in panels:
            self.assertAlmostEqual(area(panel)[-1], 80, delta=6)

    def test_a_region_is_all_in_the_slice_and_of_the_same_tissue(self):
        """Not one whose two corners are in the slice while its sides leave it, and not a narrow one that
        would have something else in it there: on the images of a group as on another b-value."""
        def turned(axis, degrees):
            axis, angle = np.array(axis, float) / np.linalg.norm(axis), np.radians(degrees)
            return [v * np.cos(angle) + np.cross(axis, v) * np.sin(angle) + axis * (axis @ v) * (1 - np.cos(angle))
                    for v in np.eye(3)[:2]]
        rows, columns = np.mgrid[:64, :64] + 0.5
        band = np.where(((rows - 32) / 1.97) ** 2 + ((columns - 32) / 24) ** 2 <= 1, 900, 100)
        wide, narrow = ((6, 6), (32, 32), (58, 58)), ((30.03, 8), (31, 20), (33.97, 56))
        # the corners of the wide one are on the axis that the slice is tilted about: its sides 0.48 mm away
        for name, axis, degrees, thick, drag, want in (
                ('tilted', (1, 1, 0), 1.5, .3, wide, False), ('thick enough', (1, 1, 0), 1.5, 3, wide, True),
                ('the other way', (1, -1, 0), 1.5, .3, wide, False), ('hardly', (1, 1, 0), .4, .3, wide, True),
                ('narrow', (0, 0, 1), .95, 3, narrow, False), ('narrow, hardly', (0, 0, 1), .1, 3, narrow, True)):
            for way in 'group', 'dwi':
                with self.subTest(name=name, way=way):
                    along, down = turned(axis, degrees)
                    # (about the middle of the image)
                    at = {0: [-31.5, -31.5, 0], 1: (-31.5 * along - 31.5 * down).tolist()}
                    folder, uid, one = os.path.join(self.data, name, way), generate_uid(), generate_uid()
                    for k, b in enumerate((0.0, 1000.0)):
                        path = os.path.join(folder, f'{k}.dcm')
                        write_file(path, study_uid=uid, series_uid=one if way == 'dwi' else generate_uid(), modality='MR',
                                   series_number=1 if way == 'dwi' else k + 1, instance_number=k + 1)
                        values = band
                        if k:                               # the same band where it is on that image
                            plane = hv_look.Plane(pydicom.dcmread(os.path.join(folder, '0.dcm')))
                            point = np.array(at[1])[:, None, None] + along[:, None, None] * (columns - .5) + (
                                down[:, None, None] * (rows - .5))
                            r, c = (np.tensordot(way_, point - np.array(at[0])[:, None, None], 1) + .5
                                    for way_ in (plane.along_column, plane.along_row))
                            values = np.where(((r - 32) / 1.97) ** 2 + ((c - 32) / 24) ** 2 <= 1, 900, 100)
                        change(path, DiffusionBValue=b if way == 'dwi' else None, ImagePositionPatient=at[k],
                               ImageOrientationPatient=np.concatenate([along, down]).tolist() if k else AXIAL,
                               SliceLocation=0, SliceThickness=thick, PixelSpacing=[1, 1], RescaleSlope=1, RescaleIntercept=0,
                               PixelData=values.astype(np.uint16).tobytes())
                    panels = self.open(f'{name}/{way}')
                    panels[0].show_frame(0)
                    if way == 'group':
                        self.link(*panels[:2])
                    self.tool('roi')
                    self.win.statusBar().clearMessage()
                    self.drag(panels[0], *drag)
                    said = self.said()
                    self.tool('none')
                    images = [image for _label, pairs in self.win._series_list for image in pairs]
                    first, other = ([m['value'] for m in self.win.marks.on(image)] for image in images)
                    self.assertEqual((len(first), len(other)), (1, int(want)))
                    self.assertEqual(said, '' if want else dv.tr('mark_left_out').format(n=1))
                    if want:
                        self.assertAlmostEqual(first[0]['mean'], other[0]['mean'], delta=20)
                    self.win._close_session(self.win._session)

    def test_a_region_narrower_than_a_pixel_of_the_other_image(self):
        """There is nothing of it there to measure: not what is beside it, as if it were a pixel wide."""
        rows, columns = np.mgrid[:64, :64] + 0.5
        for way in 'group', 'dwi':
            for kind, apart, want in ('roi', 2, False), ('roi', 1, True), ('polygon', 2, False):
                with self.subTest(way=way, kind=kind, apart=apart):
                    folder, uid, one = os.path.join(self.data, 'thin', way, f'{kind}{apart}'), generate_uid(), generate_uid()
                    for k, mm in enumerate((1, apart)):
                        path = os.path.join(folder, f'{k}.dcm')
                        write_file(path, study_uid=uid, series_uid=one if way == 'dwi' else generate_uid(), modality='MR',
                                   series_number=1 if way == 'dwi' else k + 1, instance_number=k + 1)
                        off = .12 * (mm - 1)                # the nearest rows are .76 and 1.24 mm from the middle
                        high = (rows - 32 - off) * mm
                        change(path, DiffusionBValue=1000. * k if way == 'dwi' else None, PixelSpacing=[mm, 1],
                               ImagePositionPatient=[-31.5, (-31.5 - off) * mm, 0], ImageOrientationPatient=AXIAL,
                               SliceLocation=0, SliceThickness=3, RescaleSlope=1, RescaleIntercept=0,
                               PixelData=np.where((high / .6) ** 2 + ((columns - 32) / 25) ** 2 <= 1, 900, 100
                                                  ).astype(np.uint16).tobytes())
                    panels = self.open(f'thin/{way}/{kind}{apart}')
                    panels[0].show_frame(0)
                    if way == 'group':
                        self.link(*panels[:2])
                    self.win.statusBar().clearMessage()
                    box = [(31.4, 7.03), (32.6, 56.97)]
                    mark = panels[0]._new_mark(kind, box if kind == 'roi' else [
                        box[0], (box[0][0], box[1][1]), box[1], (box[1][0], box[0][1])])
                    self.win.marks.put(panels[0]._with_copies(mark))
                    images = [image for _label, pairs in self.win._series_list for image in pairs]
                    first, other = ([m['value'] for m in self.win.marks.on(image)] for image in images)
                    self.assertEqual((len(first), len(other)), (1, int(want)))
                    self.assertEqual([v['mean'] for v in other], [900] * want)
                    self.assertEqual(self.said(), '' if want else dv.tr('mark_left_out').format(n=1))
                    self.win._close_session(self.win._session)

    def test_a_region_on_the_other_b_values(self):
        """Where the image of another b-value is the same slice, and only there: that both are in one row
        of the table says that one number is the same."""
        c, s = .5, .75 ** .5
        flat = dict(ImageOrientationPatient=AXIAL, ImagePositionPatient=[-32, -32, 6.0])
        for name, tags, want in (
                ('the same', {}, True), ('moved by the correction', dict(ImagePositionPatient=[-32, -32, 6.4]), True),
                ('another height', dict(ImagePositionPatient=[-32, -32, 106.0]), False),
                ('tilted', dict(ImageOrientationPatient=[1, 0, 0, 0, c, -s],
                                ImagePositionPatient=[-32, -32 * c, 32 * s + 6.0]), False),
                ('across', dict(ImageOrientationPatient=SAGITTAL, ImagePositionPatient=[0, -32, 38.0]), False),
                ('quarter', dict(ImageOrientationPatient=[0, 1, 0, -1, 0, 0], ImagePositionPatient=[32, -32, 6.0]), True),
                ('no place', dict(ImagePositionPatient=None), False),
                ('no way up', dict(ImageOrientationPatient=None), False)):
            with self.subTest(name):
                folder = os.path.join(self.data, name)
                ids = dict(study_uid=generate_uid(), series_uid=generate_uid(), modality='MR')
                for k, b in enumerate((0.0, 1000.0), 1):
                    path = os.path.join(folder, f'{k}.dcm')
                    write_file(path, instance_number=k, **ids)
                    change(path, DiffusionBValue=b, SliceLocation=6.0, SliceThickness=3, PixelSpacing=[1, 1],
                           **{**flat, **(tags if b else {})})
                panel = self.open(name)[0]
                self.assertEqual(len(panel.dwi_info['table']), 2)
                panel.show_frame(0)
                self.tool('roi')
                self.drag(panel, (12, 20), (20, 30), (32, 44))
                said = self.said()
                self.tool('none')
                on = [self.win.marks.on(image) for image in panel.series]
                self.assertEqual([len(marks) for marks in on], [1, int(want)])
                if want:
                    first, other = (marks[0]['value']['area'] for marks in on)
                    self.assertAlmostEqual(other, first, delta=first * .02)
                else:
                    self.assertEqual(said, dv.tr('mark_left_out').format(n=1))

    def test_a_region_on_b_values_without_a_place(self):
        """Only if the headers are the same in all that would say it."""
        for name, tags, want in ('the same', {}, 1), ('pixels', dict(PixelSpacing=[2, 2]), 0), (
                'place', dict(ImagePositionPatient=[0, 0, 50]), 0):
            with self.subTest(name):
                ids = dict(study_uid=generate_uid(), series_uid=generate_uid(), modality='MR')
                for k, b in enumerate((0.0, 1000.0), 1):
                    path = os.path.join(self.data, name, f'{k}.dcm')
                    write_file(path, instance_number=k, **ids)
                    change(path, **{**dict(DiffusionBValue=b, SliceLocation=6.0, ImageOrientationPatient=None,
                                           ImagePositionPatient=[0, 0, 6]), **(tags if b else {})})
                panel = self.open(name)[0]
                panel.show_frame(0)
                self.tool('roi')
                self.drag(panel, (12, 20), (20, 30), (32, 44))
                self.tool('none')
                self.assertEqual(len(self.win.marks.on(panel.series[1])), want)

    def test_where_slices_are_missing(self):
        """The cross and a region are on the slice where the place is, not on the next one there is."""
        uid, frame = generate_uid(), generate_uid()
        for heights, whose in ((0, 3, 100), [0]), ((100, 3, 0), [0]), ((0, 3, 6), [0]), ((0, 1.5, 3), [0, 1.5]):
            with self.subTest(heights=heights):
                name = str(heights)
                self.stack(name, [('ax', 3, AXIAL), ('other', 3, AXIAL)], uid=uid, frame=frame)
                for path in Path(self.data, name).rglob('*.dcm'):
                    change(path, ImagePositionPatient=[-32, -32, heights[int(path.stem)]], SliceThickness=3)
                one, two = self.open(name)[:2]
                at = {float(image[1].ImagePositionPatient[2]): i for i, image in enumerate(one.series)}
                one.show_frame(at[0])
                self.win.viewer_grid._activate(one)
                self.key(Qt.Key.Key_X)
                one._emit_cross_click(QPointF(*one._image_to_screen(30, 30)))
                seen = []
                for height in sorted(heights):
                    one.show_frame(at[height])
                    seen += [height] if one._crosshair else []
                self.key(Qt.Key.Key_X)
                self.assertEqual(seen, whose)
                # the other panel has nothing at this height
                two.load_series([two.series[i] for i in range(3) if float(two.series[i][1].ImagePositionPatient[2]) >= 3])
                one.show_frame(at[0])
                self.link(one, two)
                self.tool('roi')
                self.drag(one, (12, 20), (20, 30), (32, 44))
                self.tool('none')
                self.assertEqual([len(self.win.marks.on(image)) for image in two.series],
                                 [0] * len(two.series))

    def test_one_place_in_all_planes(self):
        """The made-up patient of docs/REGRESSION.md: what the cross is on is the lesion everywhere, and
        in the other study the lesion is at the same height of the body."""
        write_views(self.data)
        axial = next(p for p in self.open('now') if 't2_ax' in str(p.series[0][1].SeriesDescription))
        axial.turn_to((1, True))                            # (it does not matter how it is shown)
        self.key(Qt.Key.Key_X)
        row, column = 95.5 - 10 / 1.5, 95.5 - 70 / 1.5      # 70 mm to the right, 10 to the front
        axial._emit_cross_click(QPointF(*axial._image_to_screen(row + .5, column + .5)))
        for p in self.win.viewer_grid.panels:
            if p.series:
                (r, c), image = p._crosshair, p._pixel_cache[p.idx]
                self.assertEqual(image[int(r), int(c)], image.max(), p.series[0][1].SeriesDescription)
        self.assertTrue(self.win.compare([(name, [str(p) for p in Path(self.data, name).rglob('*.dcm')])
                                          for name in ('now', 'before')]))
        names = [str(images[0][1].SeriesDescription) for _label, images in self.win._series_list]
        self.assertEqual(names, ['T2 sag', 't2_sag', 'ADC', 'ADC map', 'T2 ax', 't2_ax'])

    def test_two_studies_go_by_what_is_on_screen(self):
        """The heights are counted from another point each time a patient lies down."""
        for folder, lowest in ('now', 0.0), ('before', 500.0):
            self.stack(folder, [('ax', 21, AXIAL)], lowest=lowest)
        self.assertTrue(self.win.compare([(name, [str(p) for p in Path(self.data, name).rglob('*.dcm')])
                                          for name in ('now', 'before')]))
        one, two = self.win.viewer_grid.panels
        self.assertEqual([self.height(p) for p in (one, two)], [30, 530])
        self.wheel(one, -3)
        self.assertEqual([self.height(p) for p in (one, two)], [39, 539])
        self.wheel(two, -1, shift=True)                     # only this one: from now on like this
        self.assertEqual([self.height(p) for p in (one, two)], [39, 542])
        self.wheel(one, 2)
        self.assertEqual([self.height(p) for p in (one, two)], [33, 536])

    def test_windows_are_not_handed_on_to_another_kind(self):
        self.stack('mr', [('T2', 5, AXIAL)], patient_name='HONG^GILDONG', patient_id='12345678')
        for path in Path(self.data, 'mr').rglob('*.dcm'):
            os.makedirs(os.path.join(self.data, 'both'), exist_ok=True)
            os.replace(path, os.path.join(self.data, 'both', 'mr' + path.name))
        write_study(os.path.join(self.data, 'both'), series=((1, 'Axial', 4), (2, 'HBP', 3)),
                    patient_name='HONG^GILDONG', patient_id='12345678')
        panels = [p for p in self.open('both') if p.series]
        ct, ct2 = (p for p in panels if p.series[0][1].Modality == 'CT')
        mr = next(p for p in panels if p.series[0][1].Modality == 'MR')
        self.link(*panels)
        before = mr.wl, mr.ww
        ct.set_window(50, 350)
        self.assertEqual(((ct2.wl, ct2.ww), (mr.wl, mr.ww)), ((50, 350), before))
        mr.set_window(450, 300)
        self.assertEqual((ct.wl, ct.ww), (50, 350))

    def test_another_layout_keeps_how_it_looks(self):
        self.stack('a2', [('ax', 21, AXIAL), ('sag', 9, SAGITTAL)])
        one, two = self.open('a2')[:2]
        grid = self.win.viewer_grid
        one._navigate_slice(4)
        one.set_window(222, 444)
        one.turn_to((1, False))
        one.zoom = 2.0
        one._render()
        self.link(one, two)
        self.win._change_layout('2x2')
        one, two = grid.panels[:2]
        self.assertEqual((one.idx, one.wl, one.ww, one.zoom, one.turn), (14, 222, 444, 2.0, (1, False)))
        self.assertEqual(self.win.sync_manager._sync_set, {one, two})
        one._pan_offset_x = 40
        self.key(Qt.Key.Key_Space)
        self.assertEqual(len(grid.panels), 1)
        only = grid.panels[0]
        self.assertEqual((only.idx, only.wl, only.ww, only.zoom, only.turn), (14, 222, 444, 2.0, (1, False)))
        self.key(Qt.Key.Key_Space)
        one = grid.panels[0]
        self.assertEqual((one.idx, one.wl, one.zoom, one._pan_offset_x), (14, 222, 2.0, 40))
        self.assertEqual(self.win.sync_manager._sync_set, set(grid.panels[:2]))

    def test_space_leaves_an_empty_panel_empty(self):
        self.stack('a2', [('ax', 5, AXIAL), ('sag', 5, SAGITTAL), ('ax2', 5, AXIAL)])
        panels = self.open('a2')
        self.assertEqual([bool(p.series) for p in panels], [True] * 3 + [False])
        for _ in range(2):
            self.key(Qt.Key.Key_Space)
        self.assertEqual([bool(p.series) for p in self.win.viewer_grid.panels], [True] * 3 + [False])

    def test_b_values_where_the_maker_keeps_them(self):
        uid, series = generate_uid(), generate_uid()
        for k, b in enumerate((0, 800), 1):
            path = os.path.join(self.data, 'b', f'{k}.dcm')
            write_file(path, study_uid=uid, series_uid=series, modality='MR', instance_number=k)
            ds = pydicom.dcmread(path)
            ds.private_block(0x0019, 'SIEMENS MR HEADER', create=True).add_new(0x0C, 'IS', str(b))
            ds.private_block(0x0043, 'GEMS_PARM_01', create=True).add_new(0x39, 'IS', [10 ** 9 + 1, 2])   # (not asked)
            ds.save_as(path)
        self.assertEqual(self.open('b')[0].dwi_info['b_values'], [0, 800])

    def test_a_height_without_the_b_value(self):
        """Of those with the chosen one the nearest: another b-value is not shown under its name."""
        folder = self.dwi()
        os.remove(os.path.join(folder, '1000-2.dcm'))
        panel = self.open('dwi')[0]
        panel._on_bvalue_selected(1000)
        for height in 3.0, 6.0, 9.0:
            panel.sync_scroll_to_world(np.array([0.0, 0.0, height]))
            self.assertEqual(float(panel._get_ds().DiffusionBValue), 1000, height)
        self.assertEqual(self.height(panel), 9)

    def test_key_images_beside_each_other(self):
        """One panel becomes two: each key image with the window it was marked with, and the b-value
        that was chosen also when one image only has it."""
        one, two = self.open()[:2]
        for panel, window in (one, (40, 400)), (two, (-600, 1500)):
            self.win.viewer_grid._activate(panel)
            panel.set_window(*window)
            self.win._toggle_key_image()
        self.win.viewer_grid.set_layout('1x1')
        self.win._show_key_images()
        self.win.viewer_grid.set_layout('1x2')
        self.assertEqual([(p.idx, p.wl, p.ww) for p in self.win.viewer_grid.panels],
                         [(0, 40, 400), (1, -600, 1500)])
        self.stack('b', [('ax', 7, AXIAL)])
        for k, path in enumerate(sorted(Path(self.data, 'b').rglob('*.dcm'))):
            change(path, DiffusionBValue=800.0 if k == 3 else 0.0)
        self.open('b')[0]._on_bvalue_selected(800)
        self.win.viewer_grid.set_layout('1x2')
        self.assertEqual([(p.idx, p._active_bval_filter) for p in self.win.viewer_grid.panels], [(3, 800), (3, 800)])

    def test_space_keeps_the_b_value(self):
        folder = os.path.join(self.data, 'b')
        uid, series = generate_uid(), generate_uid()
        for b in (0, 800):
            for k in range(1, 5):
                path = os.path.join(folder, f'{b}-{k}.dcm')
                write_file(path, study_uid=uid, series_uid=series, modality='MR', instance_number=k + (4 if b else 0))
                change(path, ImagePositionPatient=[0, 0, 3.0 * k], DiffusionBValue=float(b))
        write_file(os.path.join(folder, 'other.dcm'), study_uid=uid, series_uid=generate_uid(), modality='MR',
                   series_number=2)
        panel = next(p for p in self.open('b') if p.dwi_info)
        self.win.viewer_grid._activate(panel)
        panel._on_bvalue_selected(800.0)
        self.assertEqual(panel._active_bval_filter, 800.0)
        for _ in range(2):
            self.key(Qt.Key.Key_Space)
            panel = next(p for p in self.win.viewer_grid.panels if p.dwi_info)
            self.assertEqual(panel._active_bval_filter, 800.0)
        # its button makes room for the line with the W/L when that becomes two
        self.win.viewer_grid.set_layout('3x3')
        self.app.processEvents()
        panel = next(p for p in self.win.viewer_grid.panels if p.dwi_info)
        self.win.viewer_grid._activate(panel)
        box = panel.letterbox()
        before = box.bottom() - panel._bval_overlay.geometry().bottom()
        for key in Qt.Key.Key_H, Qt.Key.Key_Period, Qt.Key.Key_I:
            self.key(key)
        font, line = panel._overlay_font(box.width())
        lines = len(panel._window_lines(QFontMetrics(font).horizontalAdvance, box.width()))
        self.assertGreater(lines, 1)
        self.assertEqual(box.bottom() - panel._bval_overlay.geometry().bottom(), before + line * (lines - 1))


@unittest.skipUnless(HAVE_QT, "PyQt6 is not installed")
class TwoStudies(ToolCase):
    def setUp(self):
        super().setUp()
        for folder, date, series in (
                ('before', '20260110', [('T2 ax', 21, AXIAL), ('T2 sag', 9, SAGITTAL)]),
                ('now', '20261220', [('t2_sag', 9, SAGITTAL), ('T1', 21, AXIAL), ('t2_ax', 21, AXIAL)])):
            self.stack(folder, series, study_date=date, patient_name='KIM^YOUNGHEE', patient_id='77',
                       study_description='SECRET ' + folder)

    def both(self):
        self.open('before')
        self.open('now')
        before, now = self.win._sessions[-2:]
        menu = dv.QMenu()
        self.win._activate_session(before)
        self.win._list_others(menu)
        next(a for a in menu.actions() if a.text() == now.title).trigger()
        self.pump(0.05)
        return before, now, self.win._session

    def test_from_the_tabs(self):
        before, now, both = self.both()
        self.assertNotIn(both, (before, now))
        self.assertEqual(both.title, 'KIM YOUNGHEE · 2026-01-10 ↔ 2026-12-20')
        names = [str(pairs[0][1].SeriesDescription) for _label, pairs in both.series_list]
        self.assertEqual(sorted(names[:4]), ['T2 ax', 'T2 sag', 't2_ax', 't2_sag'])
        self.assertEqual([a.casefold().replace('_', ' ') for a in names[0:4:2]],
                         [a.casefold().replace('_', ' ') for a in names[1:4:2]])
        self.assertEqual(names[4:], ['T1'])
        panels = both.grid.panels
        self.assertEqual(len(panels), 2)
        self.assertEqual(both.sync_manager._sync_set, set(panels))
        # the same two again: that tab, not one more; and not a study with itself
        n = len(self.win._sessions)
        self.win._activate_session(before)
        self.win._compare_tabs(before, now)
        self.assertEqual((len(self.win._sessions), self.win._session), (n, both))
        self.assertFalse(self.win.compare([(s.source, s.shown_study()) for s in (now, now)]))
        self.assertEqual(self.said(), dv.tr('compare_same'))
        self.assertEqual(self.win._others_to_compare(both), [])
        # the next pair
        self.win._series_next_page()
        self.assertEqual([str(p.series[0][1].SeriesDescription) for p in both.grid.panels], names[2:4])

    def shown(self):
        return [str(p.series[0][1].SeriesDescription) if p.series else None for p in self.win.viewer_grid.panels]

    def test_what_has_no_counterpart_is_alone(self):
        *_tabs, both = self.both()
        pairs = [self.shown()]
        for _ in range(2):
            self.win._series_next_page()
            pairs.append(self.shown())
        self.assertEqual(pairs[2], [None, 'T1'])            # (the later study is at the right)
        self.assertIn(dv.tr('compare_alone'), self.said())
        self.assertIs(both.grid.active_panel, both.grid.panels[1])
        self.assertEqual(self.win._page_action.text().split(), ['Series', '5-5', '/', '5', '(p3/3)'])
        self.win._series_next_page()
        self.assertEqual(self.shown(), pairs[0])
        # more panels: still beside each other; one: one after the other
        self.win._change_layout('2x2')
        self.assertEqual(self.shown(), pairs[0] + pairs[1])
        self.win._series_next_page()
        self.assertEqual(self.shown(), [None, 'T1', None, None])
        self.win._series_next_page()
        self.win._change_layout('1x1')
        seen = [self.shown()[0]]
        for _ in range(4):
            self.win._series_next_page()
            seen += self.shown()
        self.assertEqual(seen, pairs[0] + pairs[1] + ['T1'])

    def test_the_pairs_through_all_layouts(self):
        *_tabs, both = self.both()
        win, grid = self.win, both.grid
        pairs = [self.shown()]
        for _ in range(2):
            win._series_next_page()
            pairs.append(self.shown())
        alone = pairs[2]
        self.assertEqual(alone, [None, 'T1'])
        out = Path(self.tmp, 'seen.pptx')
        gap = [None]                                        # (of three columns the last one: a pair is in one row)
        for mode, want in (('1x1', ['T1']), ('2x1', alone), ('2x2', alone + gap * 2), ('1x3', alone + gap),
                           ('3x3', pairs[0] + gap + pairs[1] + gap + alone + gap), ('1x2', alone),
                           ('2x3', alone + gap + gap * 3), ('3x2', sum(pairs, []))):
            win._change_layout(mode)
            self.assertEqual(self.shown(), want, mode)
            self.assertEqual(dv.tr('compare_alone') in self.said(), mode != '1x1', mode)
            self.assertEqual(grid.active_panel.series[0][1].SeriesDescription, 'T1', mode)
            for _ in range(2 if mode != '1x1' else 0):
                self.key(Qt.Key.Key_Space)
            self.assertEqual(self.shown(), want, mode)
            self.assertTrue(win.saver.write_slides(str(out), 'whole', tags=False, marks=False))
            with zipfile.ZipFile(out) as z:
                self.assertEqual(sum(name.startswith('ppt/media/') for name in z.namelist()),
                                 sum(name is not None for name in want), mode)
            self.assertIn(f'(p{win._series_page + 1}/{win._pages()})', win._page_action.text())
        # every page of them: whole pairs, which are beside each other (or one above the other in one column)
        for mode, n in ('3x3', 1), ('2x3', 2), ('1x3', 3), ('3x1', 3), ('2x2', 2), ('3x2', 1):
            win._change_layout(mode)
            self.assertEqual(win._pages(), n)
            columns, seen = grid.LAYOUTS[mode][1], []
            win._series_page = 0
            win._load_current_page()
            for _ in range(n):
                shown = self.shown()
                if columns == 3:
                    self.assertEqual(shown[2::3], [None] * (len(shown) // 3))
                    shown = [s for i, s in enumerate(shown) if i % 3 < 2]
                self.assertEqual(dv.tr('compare_alone') in self.said(), 'T1' in shown, mode)
                seen += shown[:len(shown) // 2 * 2]
                win._series_next_page()
            self.assertEqual(seen[:6], sum(pairs, []))
            self.assertFalse(any(seen[6:]))

    def test_a_pair_comes_back_as_it_was(self):
        """From one panel, by the layout as with Space: the other one of the pair goes along again."""
        *_tabs, both = self.both()
        win, sync = self.win, both.sync_manager
        self.assertEqual(len(sync._sync_set), 2)
        one, two = both.grid.panels
        self.wheel(two, -2, shift=True)                     # from now on two images further
        two.set_window(900, 500)
        apart = two.idx - one.idx
        for how in 'layout', 'space':
            both.grid._activate(both.grid.panels[0])
            win._change_layout('1x1') if how == 'layout' else self.key(Qt.Key.Key_Space)
            self.wheel(both.grid.panels[0], 1)
            at = both.grid.panels[0].idx
            win._change_layout('1x2')
            one, two = both.grid.panels
            self.assertEqual((one.idx, two.idx - one.idx, two.wl, two.ww), (at, apart, 900, 500), how)
            self.assertEqual(sync._sync_set, {one, two})
        # two others, which had not been linked yet, as they are with the arrow
        win._change_layout('2x2')
        both.grid._activate(both.grid.panels[2])
        win._change_layout('1x2')
        self.assertEqual(sync._sync_set, set(both.grid.panels))
        sync.ctrl_clear()
        win._change_layout('1x1')
        win._change_layout('1x2')
        self.assertFalse(sync.is_active)

    def grey(self, panel):
        image = panel._raw_pix.toImage()
        return image.pixelColor(image.width() // 2, image.height() // 2).red()

    def saved_greys(self):
        """The middle of each picture of the whole view as it is saved"""
        out = os.path.join(self.tmp, 'whole.pptx')
        self.assertTrue(self.win.saver.write_slides(out, 'whole', tags=False, marks=False))
        with zipfile.ZipFile(out) as z:
            images = [QImage.fromData(z.read(name)) for name in sorted(z.namelist()) if name.endswith('.png')]
        return [image.pixelColor(image.width() // 2, image.height() // 2).red() for image in images]

    def test_one_series_at_two_places(self):
        """Next to itself, two heights of it to compare: whatever becomes of the layout, they stay so."""
        for folder, date in ('p', '20260110'), ('q', '20261220'):
            self.stack(folder, [('ax', 9, AXIAL), ('ax late', 9, AXIAL)], study_date=date)
            for path in Path(self.data, folder).rglob('*.dcm'):
                change(path, PixelData=np.full((64, 64), 850 + 50 * int(path.stem), np.uint16).tobytes(),
                       RescaleSlope=1, RescaleIntercept=0)
        for active in 0, 1:
            with self.subTest(active=active):
                self.assertTrue(self.compare('p', 'q'))
                win, grid, sync = self.win, self.win.viewer_grid, self.win.sync_manager
                win._show_series(0, grid.panels[1])
                self.link(*grid.panels)
                self.wheel(grid.panels[0], 2)
                self.wheel(grid.panels[1], -4, shift=True)
                places = [p.idx for p in grid.panels]
                self.assertEqual(places, [2, 6])
                greys = [self.grey(p) for p in grid.panels]
                self.assertEqual(len(set(greys)), 2)
                origins = [at for _n, at in sync.links()]
                grid._activate(grid.panels[active])

                def check(how):
                    self.assertTrue(all(p.series is win._series_list[0][1] for p in grid.panels[:2]), how)
                    self.assertEqual([p.idx for p in grid.panels[:2]], places, how)
                    self.assertEqual(sync._sync_set, set(grid.panels[:2]), how)
                    np.testing.assert_allclose([at for _n, at in sync.links()], origins, err_msg=how)
                    self.assertEqual([self.grey(p) for p in grid.panels[:2]], greys, how)
                    self.assertEqual(self.saved_greys()[:2], greys, how)
                check('linked')
                for mode in '2x2', '3x3', '1x3', '2x1':
                    win._change_layout(mode)
                    check(mode)
                    self.assertIs(grid.active_panel, grid.panels[active])
                for out in 'space', '1x1':
                    for back in 'space', '2x1', '1x2', '1x3', '2x2', '2x3':
                        self.key(Qt.Key.Key_Space) if out == 'space' else win._change_layout('1x1')
                        self.assertEqual([self.grey(p) for p in grid.panels], [greys[active]])
                        self.key(Qt.Key.Key_Space) if back == 'space' else win._change_layout(back)
                        check((out, back))
                        self.assertEqual(grid._mode, '2x1' if (out, back) == ('space', 'space') else
                                         '2x3' if back == 'space' else back)
                        self.assertIs(grid.active_panel, grid.panels[active])
                # a closer look at one of them that was moved on there goes back to its own place
                self.key(Qt.Key.Key_Space)
                self.wheel(grid.panels[0], -1)
                win._change_layout('1x2')
                self.assertEqual([p.idx for p in grid.panels], [i + 1 for i in places])
                self.assertNotIn(dv.tr('compare_alone'), self.said())       # (it has one, if not on the screen)
                win._close_session(win._session)

    def test_a_link_outlasts_a_page_with_one_side(self):
        """What is linked is the two sides, also while one of them is empty."""
        self.stack('later', [('t2_ax', 21, AXIAL)], study_date='20270110', patient_name='KIM^YOUNGHEE', patient_id='77')
        space = lambda: self.key(Qt.Key.Key_Space)                                      # noqa: E731
        ways = {'space': (space, space), 'menu': tuple(lambda m=m: self.win._change_layout(m) for m in ('1x1', '1x2')),
                'menu and space': (lambda: self.win._change_layout('1x1'), space),
                'more': tuple(lambda m=m: self.win._change_layout(m) for m in ('2x2', '1x2')), 'arrow': ()}
        for folders, empty in (('before', 'now'), 0), (('now', 'later'), 1):
            for way, steps in ways.items():
                for linked in True, False:
                    with self.subTest(folders=folders, way=way, linked=linked):
                        self.assertTrue(self.compare(*folders))
                        win, grid, sync = self.win, self.win.viewer_grid, self.win.sync_manager
                        self.assertTrue(sync.is_active)
                        if not linked:
                            sync.ctrl_clear()
                        while all(p.series for p in grid.panels):
                            win._series_next_page()
                        self.assertFalse(grid.panels[empty].series)
                        for step in steps:
                            step()
                        self.assertEqual([bool(p.series) for p in grid.panels], [bool(empty), not empty])
                        win._series_page = 0
                        win._load_current_page()
                        self.assertEqual(sync.is_active, linked)
                        before = [p.idx for p in grid.panels]
                        self.wheel(grid.panels[0], -2)
                        self.assertEqual([p.idx - i for p, i in zip(grid.panels, before)], [2, 2 * linked])
                        win._close_session(win._session)

    def test_a_link_outlasts_a_page_without_the_pair(self):
        """It is the two panels that go together: also over a page on which both are empty."""
        space, arrow = (lambda: self.key(Qt.Key.Key_Space)), (lambda: self.win._series_next_page())
        menu = lambda mode: lambda: self.win._change_layout(mode)                       # noqa: E731
        ways = {'arrow': (), 'menu': (menu('2x3'), menu('2x2')), 'one': (menu('1x1'), menu('2x2')),
                'space': (space, space), 'space and menu': (space, menu('2x2')), 'menu and space': (menu('1x1'), space),
                'on with one': (space, arrow, space), 'on, and the menu': (space, arrow, menu('2x2')),
                'pair': (menu('1x2'), menu('3x2'), menu('3x3'), menu('2x2'))}
        for way, steps in ways.items():
            for linked in (2, 3), (0, 1), ():
                with self.subTest(way=way, linked=linked):
                    self.assertTrue(self.compare('before', 'now'))
                    win, grid, sync = self.win, self.win.viewer_grid, self.win.sync_manager
                    win._change_layout('2x2')
                    self.assertTrue(all(p.series for p in grid.panels))
                    self.link(*(grid.panels[n] for n in linked))
                    win._series_next_page()
                    self.assertEqual(self.shown(), [None, 'T1', None, None])
                    for step in steps:
                        step()
                    self.assertEqual(grid._mode, '2x2')
                    win._series_page = 0
                    win._load_current_page()
                    there = [n for n, p in enumerate(grid.panels) if p in sync._sync_set]
                    if way == 'pair':                       # (with two panels those two)
                        self.assertEqual(there, [0, 1] if linked else [])
                    else:
                        self.assertEqual(there, list(linked))
                        before = [p.idx for p in grid.panels]
                        self.wheel(grid.panels[there[0] if there else 0], -2)
                        self.assertEqual([p.idx - i for p, i in zip(grid.panels, before)],
                                         [2 * (n in (linked or (0,))) for n in range(4)])
                    win._close_session(win._session)
                    self.let_go()

    def every_change(self, modes):
        """-> the layouts one after the other so that each is changed to each of the others once"""
        left = {a: [b for b in modes if b != a] for a in modes}
        way, done = [modes[0]], []
        while way:                                          # (Hierholzer)
            if left[way[-1]]:
                way.append(left[way[-1]].pop())
            else:
                done.append(way.pop())
        self.assertEqual(len(set(zip(done, done[1:]))), len(modes) * (len(modes) - 1))
        return done[::-1]

    def test_no_other_pair_is_linked(self):
        """Whatever becomes of the layout, from whichever page: of one pair that is linked there are never two,
        on that page and, with the arrows, on all the others."""
        lost = 0
        for name, n, alone in ('even', 4, ()), ('odd', 3, (('pd', 3, SAGITTAL), ('swi', 3, AXIAL))):
            parts = name + ' p', name + ' q'
            for k, (folder, date) in enumerate(zip(parts, ('20260110', '20261220'))):
                self.stack(folder, [(f't{i}', 3, AXIAL) for i in range(n)] + [*alone[k:k + 1]], study_date=date)
            self.assertTrue(self.compare(*parts))
            win, grid, sync = self.win, self.win.viewer_grid, self.win.sync_manager
            slots = win._session.slots or list(range(2 * n))
            self.assertEqual(slots.count(None), len(alone))

            def check(how):
                """-> whether one is linked, as it has to be if any is"""
                there = [n for n, p in enumerate(grid.panels) if p in sync._sync_set]
                self.assertIn(len(there), (0, 2), how)
                if there:
                    seats = win._seats(grid._mode)
                    self.assertEqual(seats.index(there[1]), seats.index(there[0]) ^ 1, how)
                return bool(there)
            way = self.every_change(['2x2', '3x3', '1x1', '2x3', '1x2', '3x2', '1x3', '2x1'])
            for i in [max(i for i in pair if i is not None) for pair in zip(slots[::2], slots[1::2])]:
                for row in 0, 1:
                    with self.subTest(studies=name, active=i, row=row):
                        win._change_layout('2x2')
                        win._series_page = win._page_of(i)
                        win._load_current_page()
                        grid._activate(grid.panels[win._numbers_here().index(i)])
                        self.link(*grid.panels[2 * row:2 * row + 2])
                        for was, mode in zip(way, way[1:]):
                            win._change_layout(mode)
                            self.assertEqual(win._number_of(grid.active_panel.view()), i)
                            if mode != '1x1':
                                lost += not check((was, mode))
                        for page in range(win._pages()):
                            win._series_next_page()
                            check(page)
                        self.let_go()
            win._close_session(win._session)
        self.assertEqual(lost, 0)

    def test_a_region_goes_to_no_other_pair(self):
        """What is linked by mistake is not only paged: a region that is drawn is kept there."""
        count = lambda: self.library._conn().execute('SELECT COUNT(*) FROM mark').fetchone()[0]           # noqa: E731
        for linked in True, False:
            for apart in 0, 1:
                with self.subTest(linked=linked, apart=apart):
                    parts = f'p{linked}{apart}', f'q{linked}{apart}'
                    for folder, date in zip(parts, ('20260110', '20261220')):
                        self.stack(folder, [(f't{k}', 7, AXIAL) for k in range(4)], study_date=date)
                    self.assertTrue(self.compare(*parts))
                    win, grid, sync = self.win, self.win.viewer_grid, self.win.sync_manager
                    win._change_layout('2x2')
                    win._series_next_page()
                    self.link(*(grid.panels[2:] if linked else ()))
                    grid._activate(grid.panels[2])
                    if apart:
                        self.wheel(grid.panels[3], -1, shift=True)
                    links = [at for _n, at in sync.links()]
                    win._change_layout('3x2')
                    self.assertEqual(sync.links(), [(n, at) for n, at in enumerate(links)])
                    win._series_prev_page()
                    self.assertEqual([n for n, _at in sync.links()], [0, 1] if linked else [])
                    before = [p.idx for p in grid.panels]
                    self.wheel(grid.panels[0], -1)
                    self.assertEqual([p.idx - i for p, i in zip(grid.panels, before)], [1, int(linked), 0, 0, 0, 0])
                    rows = count()
                    self.tool('roi')
                    self.drag(grid.panels[0], (14, 14), (20, 20), (33, 33))
                    self.tool('none')
                    self.assertEqual((count() - rows, [len(p.annotations()) for p in grid.panels]), (1, [1, 0, 0, 0, 0, 0]))
                    win._close_session(win._session)

    def test_the_arrows_go_on_from_what_is_on_screen(self):
        """One panel, by Space as by the menu: the page is that of its series, and back it is the page
        with the series that is there by then."""
        self.stack('p', [('ax', 5, AXIAL), ('sag', 5, SAGITTAL), ('ax late', 5, AXIAL)], study_date='20260110')
        self.stack('q', [('ax', 5, AXIAL), ('sag', 5, SAGITTAL), ('ax late', 5, AXIAL)], study_date='20261220')
        self.assertTrue(self.compare('p', 'q'))
        win, grid, sync = self.win, self.win.viewer_grid, self.win.sync_manager
        number = lambda: [next(i for i, (_l, s) in enumerate(win._series_list) if s is p.series)           # noqa: E731
                          for p in grid.panels]
        label = lambda: win._page_action.text().split()[-1]                             # noqa: E731
        for i in range(6):
            for how in 'space', 'menu':
                for turn, arrow in (1, win._series_next_page), (-1, win._series_prev_page), (0, None):
                    with self.subTest(i=i, how=how, turn=turn):
                        win._series_page = i // 2
                        win._load_current_page()
                        grid._activate(grid.panels[i % 2])
                        self.key(Qt.Key.Key_Space) if how == 'space' else win._change_layout('1x1')
                        self.assertEqual((number(), label()), ([i], f'(p{i + 1}/6)'))
                        if arrow:
                            arrow()
                        there = (i + turn) % 6
                        self.assertEqual((number(), label()), ([there], f'(p{there + 1}/6)'))
                        self.wheel(grid.panels[0], -1)
                        at = grid.panels[0].idx
                        self.key(Qt.Key.Key_Space)
                        pair = [there // 2 * 2, there // 2 * 2 + 1]
                        self.assertEqual((number(), label()), (pair, f'(p{there // 2 + 1}/3)'))
                        self.assertIs(grid.active_panel, grid.panels[there % 2])
                        self.assertEqual(sync._sync_set, set(grid.panels))
                        if there // 2 != i // 2:            # (to the panels it came from: as they were)
                            self.assertEqual([p.idx for p in grid.panels], [at, at])
        # what Space had once is not brought back when something else was chosen since
        win._series_page = 1
        win._load_current_page()
        grid._activate(grid.panels[1])
        for _ in range(2):
            self.key(Qt.Key.Key_Space)
        grid._activate(grid.panels[0])
        win._change_layout('1x1')
        self.assertEqual(number(), [2])
        self.key(Qt.Key.Key_Space)
        self.assertEqual((number(), grid.active_panel), ([2, 3], grid.panels[0]))
        # a series that was chosen in the list counts like one that was paged to
        self.key(Qt.Key.Key_Space)
        win._on_series_double_click(5)
        self.assertEqual(label(), '(p6/6)')
        win._series_prev_page()
        self.assertEqual(number(), [4])
        # four panels: to another page, linked as with the arrows; then a layout from the menu
        win._change_layout('2x2')
        self.assertEqual([p.series is not None and bool(p.series) for p in grid.panels], [True, True, False, False])
        win._series_prev_page()
        self.link(*grid.panels[:2])
        grid._activate(grid.panels[3])
        self.key(Qt.Key.Key_Space)
        win._series_next_page()
        self.key(Qt.Key.Key_Space)
        self.assertEqual([bool(p.series) for p in grid.panels], [True, True, False, False])
        self.assertEqual(sync._sync_set, set(grid.panels[:2]))

    def test_the_arrows_in_one_study(self):
        self.stack('five', [(f's{k}', 5, AXIAL) for k in range(5)])
        self.open('five')
        win, grid, sync = self.win, self.win.viewer_grid, self.win.sync_manager
        win._change_layout('2x2')
        self.link(*grid.panels[:2])
        names = lambda: [str(p.series[0][1].SeriesDescription) if p.series else None for p in grid.panels]  # noqa: E731
        grid._activate(grid.panels[2])
        grid.panels[2].set_window(900, 300)
        self.key(Qt.Key.Key_Space)
        self.assertEqual((names(), win._page_action.text().split()[-1]), (['s2'], '(p3/5)'))
        win._series_next_page()
        self.key(Qt.Key.Key_Space)                          # it is one of those that were there
        self.assertEqual((names(), grid.active_panel), (['s0', 's1', 's2', 's3'], grid.panels[3]))
        self.assertEqual((grid.panels[2].wl, sync._sync_set), (900, set(grid.panels[:2])))
        self.key(Qt.Key.Key_Space)
        win._series_next_page()
        self.wheel(grid.panels[0], -1)
        self.key(Qt.Key.Key_Space)                          # and this one is on the next page
        self.assertEqual((names()[0], grid._mode, grid.active_panel.idx), ('s4', '2x2', 3))
        self.assertIs(grid.active_panel, grid.panels[0])
        self.assertEqual(win._page_action.text().split()[-1], '(p2/2)')

    def test_fewer_panels_are_those_around_the_active_one(self):
        self.stack('five', [(f's{k}', 5, AXIAL) for k in range(5)])
        names = lambda: [str(p.series[0][1].SeriesDescription) if p.series else None for p in grid.panels]  # noqa: E731
        label = lambda: win._page_action.text().split()[-1]                             # noqa: E731
        for mode, active, shown, page, linked in (
                ('1x1', 2, ['s2'], '(p3/5)', []), ('1x1', 0, ['s0'], '(p1/5)', []),
                ('1x2', 2, ['s2', 's3'], '(p2/3)', [0, 1]), ('1x2', 3, ['s2', 's3'], '(p2/3)', [0, 1]),
                ('2x1', 1, ['s0', 's1'], '(p1/3)', [])):
            with self.subTest(mode=mode, active=active):
                self.open('five')
                win, grid, sync = self.win, self.win.viewer_grid, self.win.sync_manager
                win._change_layout('2x2')
                self.link(*grid.panels[2:])
                grid._activate(grid.panels[active])
                self.wheel(grid.active_panel, -1)
                grid.active_panel.set_window(900, 300)
                at = grid.active_panel.idx
                win._change_layout(mode)
                self.assertEqual((names(), label()), (shown, page))
                here = grid.active_panel
                self.assertEqual((here.series[0][1].SeriesDescription, here.idx, here.wl, here.ww), (f's{active}', at, 900, 300))
                self.assertEqual([n for n, p in enumerate(grid.panels) if p in sync._sync_set], linked)
                if mode == '1x1':                           # as Space does
                    self.key(Qt.Key.Key_Space)
                    self.assertEqual((names(), grid.active_panel), (['s0', 's1', 's2', 's3'], grid.panels[active]))
                    self.assertEqual(sync._sync_set, set(grid.panels[2:]))
                    win._change_layout('1x1')
                    win._series_next_page()
                    self.assertEqual(names(), [f's{active + 1}'])
                win._close_session(win._session)
        # the last one of a page that is not full: the page with it, as with the arrows
        self.open('five')
        win, grid = self.win, self.win.viewer_grid
        win._change_layout('3x3')
        grid._activate(grid.panels[4])
        win._change_layout('2x2')
        self.assertEqual((names(), label(), grid.active_panel), (['s4'] * 4, '(p2/2)', grid.panels[0]))
        win._change_layout('3x3')
        self.assertEqual(sorted(filter(None, names())), [f's{k}' for k in range(5)])
        # the one in the only panel: in all of them
        win._change_layout('1x1')
        win._change_layout('1x3')
        self.assertEqual(names(), ['s4'] * 3)
        self.assertEqual([p.idx for p in grid.panels], sorted({p.idx for p in grid.panels}))
        self.stack('one', [('s', 9, AXIAL)])
        self.open('one')
        grid = win.viewer_grid
        for mode, n in ('2x2', 4), ('1x2', 2):
            win._change_layout(mode)
            self.assertEqual(names(), ['s'] * n)

    def test_another_layout_has_the_page_as_the_arrows_have_it(self):
        """One study: with the series of the active panel there is all that is on its page, no matter from
        which layout; what was on screen is looked at as before."""
        way = self.every_change(['2x2', '3x3', '1x2', '2x3', '1x3', '3x2', '2x1', '3x1'])
        for n in 5, 8, 9:
            self.stack(f'of {n}', [(f's{k}', 3, AXIAL) for k in range(n)])
            self.open(f'of {n}')
            win, grid, sync = self.win, self.win.viewer_grid, self.win.sync_manager
            for i in n // 2, n - 1:
                with self.subTest(n=n, active=i):
                    win._change_layout(way[0])
                    win._series_page = win._page_of(i)
                    win._load_current_page()
                    grid._activate(grid.panels[win._numbers_here().index(i)])
                    grid.active_panel.bring(2)
                    grid.active_panel.set_window(900, 300 + i)
                    for was, mode in zip(way, way[1:]):
                        before, linked = win._numbers_here(), {i}
                        if was in ('2x2', '1x3'):           # the active one and the next
                            k = grid.panels.index(grid.active_panel)
                            other = k - 1 if k else k + 1
                            self.link(grid.panels[k], grid.panels[other])
                            linked = {i, before[other]}
                        win._change_layout(mode)
                        rows, columns = grid.LAYOUTS[mode]
                        size, first = rows * columns, i // (rows * columns) * (rows * columns)
                        here = [*range(first, min(n, first + size))]
                        now = here * size if len(here) == 1 else here + [None] * (size - len(here))
                        how = was, mode
                        self.assertEqual(win._numbers_here(), now, how)
                        active = grid.active_panel
                        self.assertEqual((win._number_of(active.view()), active.idx, active.wl, active.ww),
                                         (i, 2, 900, 300 + i), how)
                        self.assertEqual(win._page_action.text().split(),
                                         ['Series', f'{first + 1}-{here[-1] + 1}', '/', str(n),
                                          f'(p{first // size + 1}/{(n - 1) // size + 1})'], how)
                        there = {win._number_of(p.view()) for p in sync._sync_set}
                        if before.count(i) == 1:            # (one alone is next to itself)
                            self.assertEqual(there, linked if linked <= set(here) and len(linked) > 1 else set(), how)
                        else:
                            self.assertLessEqual(there, {i}, how)
                        sync.ctrl_clear()
                        if how == ('2x3', '2x2'):
                            self.assertEqual(len(self.saved_greys()), sum(v is not None for v in now))
                    self.let_go()
            win._close_session(win._session)

    def test_what_the_user_has_put_there_is_not_left_out(self):
        """Fewer panels than before, as the user has filled them: none is empty while another one goes."""
        self.stack('eight', [(f's{k}', 3, AXIAL) for k in range(8)])
        for mode, more in ('2x3', '2x2'), ('3x3', '2x3'), ('2x2', '1x3'), ('2x3', '1x3'):
            for active in range(int(mode[0]) * int(mode[2])):
                with self.subTest(mode=mode, more=more, active=active):
                    self.open('eight')
                    win, grid = self.win, self.win.viewer_grid
                    win._change_layout(mode)
                    win._show_series(0, grid.panels[1])
                    before = win._numbers_here()
                    if before[active] is not None:
                        grid._activate(grid.panels[active])
                        win._change_layout(more)
                        now = win._numbers_here()
                        self.assertNotIn(None, now)
                        self.assertIn(before[active], now)
                        self.assertIn(now, [before[k:k + len(now)] for k in range(len(before))])
                        self.assertEqual(win._number_of(grid.active_panel.view()), before[active])
                    win._close_session(win._session)
                    self.let_go()

    def test_what_the_user_has_put_there_in_a_comparison_is_not_left_out(self):
        """The same with pairs: no row is empty while another one goes, and none is taken apart."""
        for active in 0, 1, 2, 3, 5:
            with self.subTest(active=active):
                *_tabs, both = self.both()
                win, grid = self.win, both.grid
                win._change_layout('3x2')
                last = win._numbers_here()[5]
                win._show_series(last, grid.panels[0])
                before = win._numbers_here()
                self.assertEqual((before[0], before.count(None)), (last, 1))
                grid._activate(grid.panels[active])
                win._change_layout('2x2')
                now = win._numbers_here()
                self.assertEqual(now, before[:4] if active < 4 else before[2:])
                self.assertEqual(win._number_of(grid.active_panel.view()), before[active])
                for session in list(win._sessions):
                    win._close_session(session)

    def test_what_the_user_has_put_there_stays(self):
        *_tabs, both = self.both()
        pair, alone = self.shown(), dv.tr('compare_alone')
        names = [str(pairs[0][1].SeriesDescription) for _label, pairs in both.series_list]
        self.win._show_series(names.index('T1'), both.grid.panels[1])
        self.win._change_layout('2x2')
        self.assertEqual(self.shown(), [pair[0], 'T1', *names[2:4]])
        self.assertIn(alone, self.said())
        both.grid._activate(both.grid.panels[3])
        self.win._change_layout('1x2')
        self.assertEqual(self.shown(), names[2:4])
        self.assertNotIn(alone, self.said())
        # one that has its counterpart, which is not on the screen: nothing is said about that
        self.win._show_series(0, both.grid.panels[0])
        self.win._show_series(0, both.grid.panels[1])
        for mode, more in (('2x1', []), ('1x3', [None]), ('2x2', names[2:4])):
            self.win._change_layout(mode)
            self.assertEqual((self.shown()[:2], self.shown()[2:]), ([names[0]] * 2, more), mode)
            self.assertNotIn(alone, self.said())

    def test_one_that_cannot_be_read(self):
        """Not the other one by itself: it would look as if this were all there is."""
        os.makedirs(os.path.join(self.data, 'bad'))
        Path(self.data, 'bad', '1.dcm').write_bytes(b'not an image')
        self.open('now')
        tabs = list(self.win._sessions)
        with mock.patch.object(QMessageBox, 'warning') as warning:
            self.assertFalse(self.compare('now', 'bad'))
        self.assertIn(dv.tr('compare_unread'), warning.call_args[0][2])
        self.assertEqual(self.win._sessions, tabs)

    def compare(self, *folders, sources=None):
        return self.win.compare([(source, [str(p) for p in Path(self.data, folder).rglob('*.dcm')])
                                 for source, folder in zip(sources or folders, folders)])

    def test_no_place_of_one_in_the_other(self):
        """Even if both say that they count from the same point: the patient lay there another time."""
        frame = generate_uid()
        for folder in 'before', 'now':
            for path in Path(self.data, folder).rglob('*.dcm'):
                change(path, FrameOfReferenceUID=frame)
        *_tabs, both = self.both()
        both.grid.set_layout('2x2')
        self.win._load_current_page()
        panels = both.grid.panels
        date = lambda p: str(p.series[0][1].StudyDate)      # noqa: E731
        plane = lambda p: 'sag' in str(p.series[0][1].SeriesDescription)        # noqa: E731
        both.grid._activate(next(p for p in panels if not plane(p)))
        both.grid.show_lines(True)
        active, others = both.grid.active_panel, [p for p in panels if p is not both.grid.active_panel]
        self.assertEqual([p.reference is not None for p in others], [plane(p) and date(p) == date(active) for p in others])
        both.grid._on_cross_clicked(active, [1.0, 2.0, 12.0])
        self.assertEqual([p._crosshair is not None for p in others], [date(p) == date(active) for p in others])

    def test_two_days_in_one_study(self):
        """All UIDs say that it is one place, the dates that it is not."""
        uid, frame = generate_uid(), generate_uid()
        for folder, date, plane in ('d1', '20260101', AXIAL), ('d2', '20261231', SAGITTAL), ('d3', '20261231', AXIAL):
            self.stack(folder, [(folder, 9, plane)], uid=uid, frame=frame, study_date=date)
        for other, along in (('d2', False), ('d3', False)):
            self.assertTrue(self.compare('d1', other))
            grid = self.win.viewer_grid
            one, two = grid.panels
            grid._activate(one)
            grid.show_lines(True)
            grid._on_cross_clicked(one, [1.0, 1.0, 6.0])
            self.assertEqual((two._crosshair, two.reference), (None, None))
        self.assertEqual(self.said(), dv.tr('cross_left_out').format(n=1))

    def test_drawn_on_both_and_opened_again(self):
        """What was drawn on two images with one UID when they were next to each other is there the next
        time, also when nothing else with this UID was drawn."""
        ids = dict(study_uid=generate_uid(), series_uid=generate_uid(), sop_uid=generate_uid(), modality='MR')
        for folder, value in ('one', 100), ('two', 900):
            path = os.path.join(self.data, folder, '1.dcm')
            write_file(path, **ids)
            change(path, PixelData=np.full((64, 64), value, np.uint16).tobytes())
        self.assertTrue(self.compare('one', 'two'))
        self.win.sync_manager.ctrl_clear()
        self.tool('roi')
        means = lambda win: [[m['value']['mean'] for m in p.annotations()] for p in win.viewer_grid.panels]   # noqa: E731
        for panel in self.win.viewer_grid.panels:
            self.drag(panel, (30, 30), (35, 35), (44, 44))
        drawn = means(self.win)
        self.assertEqual([len(m) for m in drawn], [1, 1])
        self.win = self.window()
        self.assertTrue(self.compare('one', 'two'))
        self.assertEqual(means(self.win), drawn)

    def test_two_films(self):
        """Endoscopies of two days: they play beside each other."""
        for folder, kind, syntax in ('before', 'mpeg2', 100), ('after', 'h264_mp4', 102):
            write_film(os.path.join(self.data, folder, '1.dcm'), film(kind), syntax, patient_id='7')
        self.assertTrue(self.compare('before', 'after'))
        panels = [p for p in self.win.viewer_grid.panels if p.series]
        self.assertEqual([len(p.series) for p in panels], [FRAMES, FRAMES])
        for k in 5, 39, 2:
            for p in panels:
                p.show_frame(k)
                image = p._raw_pix.toImage()
                row = [image.pixelColor(16 * n + 8, 16).lightness() > 127 for n in range(6)]
                self.assertEqual(sum(1 << n for n in range(6) if row[n]), k)

    def test_large_files_that_differ_in_the_middle(self):
        """What stood for a UID up to v4.12 does not see that: a mark that has it can be of either.  Those
        that are drawn now say what they are on."""
        ids = dict(study_uid=generate_uid(), series_uid=generate_uid(), sop_uid=generate_uid(), modality='MR')
        pixels = np.full((1280, 1280), 100, np.uint16)
        for folder in 'one', 'two':
            path = os.path.join(self.data, folder, '1.dcm')
            write_file(path, size=1280, **ids)
            change(path, PixelData=pixels.tobytes())
            pixels[600:680, 600:680] = 900
        files = [Path(self.data, folder, '1.dcm') for folder in ('one', 'two')]
        self.assertEqual(*map(hvm.content_id, files))
        # an annotation that had been kept when this was not looked at
        self.library.put_marks([hvm.new('text', ids['study_uid'], hvm.content_id(files[0]), 0, points=[[5, 5]], text='x')])
        self.assertTrue(self.compare('one', 'two'))
        self.assertIn(dv.tr('marks_unclear').format(n=1), self.said())
        self.win.sync_manager.ctrl_clear()
        for panel in self.win.viewer_grid.panels:
            self.assertEqual(panel.annotations(), [])
            self.win.viewer_grid._activate(panel)
            self.tool('roi')
            self.drag(panel, (600, 600), (620, 620), (660, 660))
            self.tool('none')
            self.win._toggle_key_image()
        for again in False, True:
            if again:
                self.win = self.window()
                self.assertTrue(self.compare('one', 'two'))
            self.assertEqual([[m['value']['mean'] for m in p.annotations()] for p in self.win.viewer_grid.panels], [[100], [900]])
            self.assertEqual(len({p.key_mark()['id'] for p in self.win.viewer_grid.panels}), 2)

    def test_three_of_which_two_cannot_be_told_apart_by_what_v412_kept(self):
        """Of three large files with one UID two differ where content_id looks.  What it kept of these is
        not shown either: a third one may have been meant.  It stays as it is, and is counted."""
        ids = dict(study_uid=generate_uid(), series_uid=generate_uid(), sop_uid=generate_uid(), modality='MR')
        for folder, middle, edge in ('x', 100, 0), ('y', 900, 0), ('z', 700, 50):
            path = os.path.join(self.data, folder, '1.dcm')
            write_file(path, size=1280, **ids)
            pixels = np.full((1280, 1280), edge, np.uint16)
            pixels[450:830] = middle
            change(path, PixelData=pixels.tobytes())
        x, y, z = (hvm.content_id(Path(self.data, folder, '1.dcm')) for folder in 'xyz')
        self.assertEqual((x == y, x == z), (True, False))
        study = ids['study_uid']
        marks = lambda: [[m['value'].get('mean') for m in p.annotations()] for p in self.win.viewer_grid.panels]  # noqa: E731

        def draw():
            """Something new on each of them is on no other -> the values of it"""
            self.win.sync_manager.ctrl_clear()
            before, out = marks(), []
            for n, panel in enumerate(self.win.viewer_grid.panels):
                self.win.viewer_grid._activate(panel)
                self.tool('roi')
                self.drag(panel, (500, 600), (520, 620), (560, 660))
                self.tool('none')
                self.win._toggle_key_image()
                out.append(panel.annotations()[-1]['value']['mean'])
                self.assertEqual(marks(), [[*m, *([out[-1]] if k == n else [])] for k, m in enumerate(before)])
                self.assertEqual([p.key_mark() is not None for p in self.win.viewer_grid.panels],
                                 [k == n for k in range(len(before))])
                self.win._toggle_key_image()
                self.assertTrue(panel.delete_last_annotation())
            return out
        # one by its UID, from when x was open by itself; and two that an earlier version would have kept
        self.open('x')
        self.tool('roi')
        self.drag(self.win.viewer_grid.panels[0], (600, 600), (620, 620), (660, 660))
        self.tool('none')
        self.assertEqual(marks(), [[100]])
        value = self.win.viewer_grid.panels[0].annotations()[0]['value']
        self.library.put_marks([hvm.new('roi', study, name, 0, points=[[600, 600], [660, 660]], value={**value, 'mean': mean})
                                for name, mean in ((x, 111), (z, 777))])
        rows = lambda: [tuple(row) for row in self.library._conn().execute(                                     # noqa: E731
            "SELECT * FROM mark WHERE type<>'' ORDER BY id")]
        kept, means = rows(), dict(x=100, y=900, z=700)
        self.assertEqual(len(kept), 3)
        # whichever two, in whichever order, in one window and in one that has not seen the others
        for fresh in False, True:
            for folders in 'xz', 'yz', 'xy', 'yx', 'zx', 'zy':
                with self.subTest(folders=folders, fresh=fresh):
                    if fresh:
                        self.win = self.window()
                    self.assertTrue(self.compare(*folders))
                    there = [[100] if folder == 'x' else [] for folder in folders]
                    self.assertEqual(marks(), there)
                    self.assertEqual(self.said(), dv.tr('marks_unclear').format(n=2 if 'z' in folders else 1))
                    self.assertEqual(draw(), [means[folder] for folder in folders])
                    self.assertEqual((marks(), rows()), (there, kept))
                    got = []
                    with mock.patch.object(self.win.library_page, '_measured_dialog', lambda found, rid: got.extend(found)):
                        self.win._save_measurements()
                    self.assertEqual([m['value']['mean'] for _study, m, _where in got], [100] * ('x' in folders))
                    # the same by itself, as long as it is known that there is another one
                    self.win._close_session(self.win._session)
                    self.open(folders[0])
                    self.assertEqual((marks(), draw()), ([there[0]], [means[folders[0]]]))
                    self.win._close_session(self.win._session)
        self.win = self.window()
        self.open('x')
        self.assertEqual(marks(), [[100]])
        self.assertEqual(rows(), kept)

    def test_one_whose_size_cannot_be_read(self):
        """It may be a large one: what v4.12 kept of it is not shown until it is opened again and can be read."""
        ids = dict(study_uid=generate_uid(), series_uid=generate_uid(), sop_uid=generate_uid(), modality='MR')
        for folder, value in ('x', 100), ('y', 900):
            path = os.path.join(self.data, folder, '1.dcm')
            write_file(path, **ids)
            change(path, PixelData=np.full((64, 64), value, np.uint16).tobytes())
        size, gone = os.path.getsize, [os.path.join(self.data, 'y', '1.dcm')]
        self.library.put_marks([hvm.new('roi', ids['study_uid'], hvm.content_id(gone[0]), 0, points=[[30, 30], [44, 44]],
                                        value=dict(mean=900, sd=0, min=900, max=900, area=1, pixels=1, unit='', area_unit='mm²'))])

        def getsize(path):
            if str(path) in gone:
                raise OSError(5, 'no answer')
            return size(path)
        marks = lambda: [[round(m['value']['mean']) for m in p.annotations()] for p in self.win.viewer_grid.panels]  # noqa: E731
        with mock.patch.object(os.path, 'getsize', getsize):
            for want in [[], []], [[], [900]]:
                self.assertTrue(self.compare('x', 'y'))
                self.assertEqual(marks(), want)
                self.win._close_session(self.win._session)
                gone.clear()

    def replace(self, folder, by):
        """Another file where one was: nothing of the folder says so, not the size and not the time."""
        there, new = (os.path.join(self.data, name, '1.dcm') for name in (folder, by))
        was = os.stat(there)
        self.assertEqual(was.st_size, os.path.getsize(new))
        os.replace(new, there)
        os.utime(there, ns=(was.st_atime_ns, was.st_mtime_ns))
        self.assertEqual(os.stat(there).st_mtime_ns, was.st_mtime_ns)

    def test_another_file_in_the_place_of_one_that_was_compared(self):
        """What was found when they were compared does not hold for it, however alike its name, size and time."""
        rows = lambda: [tuple(row) for row in self.library._conn().execute('SELECT * FROM mark ORDER BY id')]   # noqa: E731
        marks = lambda: [[round(m['value']['mean']) for m in p.annotations()] for p in self.win.viewer_grid.panels]  # noqa: E731
        for (kind, size), how in itertools.product((('large', 1280), ('small', 64)), ('closed', 'behind', 'in front', 'as v4.12')):
            name = f'{kind} {how}'
            with self.subTest(name):
                ids = dict(study_uid=generate_uid(), series_uid=generate_uid(), sop_uid=generate_uid(), modality='MR')
                x, y, z = (f'{name} {k}' for k in 'xyz')
                for folder, middle in (x, 100), (y, 100), (z, 900):
                    path = os.path.join(self.data, folder, '1.dcm')
                    write_file(path, size=size, **ids)
                    pixels = np.zeros((size, size), np.uint16)
                    pixels[size // 4:-size // 4] = middle
                    change(path, PixelData=pixels.tobytes(), SliceLocation=0)
                shape = [(size * k, size * k) for k in (.4, .45, .6)]

                def draw(panel):
                    self.win.sync_manager.ctrl_clear()
                    self.tool('roi')
                    self.drag(panel, *shape)
                    self.tool('none')
                self.assertTrue(self.compare(x, y))
                draw(self.win.viewer_grid.panels[0])
                self.assertEqual(marks(), [[100], [100]])   # it is one image
                both = self.win._session
                before, old = rows(), how == 'as v4.12'     # (that does not say what it was drawn on)
                if old:
                    self.as_v412()
                    before = rows()
                if how == 'closed' or old:
                    self.win._close_session(both)
                elif how == 'behind':
                    self.open('a')
                self.replace(y, z)
                if how == 'in front':                       # it is on screen all the time: nobody has opened it again
                    panel = both.grid.panels[1]
                    self.drag(panel, (size * .5, size * .5), (size * .52, size * .52), (size * .56, size * .56))
                    self.assertEqual((marks(), rows(), self.said()), ([[100], []], before, dv.tr('mark_look_again')))
                self.assertTrue(self.compare(x, y))
                self.assertEqual(self.win._session is both, how in ('behind', 'in front'))
                self.assertEqual(marks(), [[] if old else [100], []])
                draw(self.win.viewer_grid.panels[1])
                self.assertEqual(marks(), [[] if old else [100], [900]])
                self.assertEqual(rows()[:len(before)], before)
                self.assertEqual(len(rows()) - len(before), 1)
                self.win._close_session(self.win._session)
                self.win = self.window()
                self.open(x)
                self.assertEqual(marks(), [[100]])
                self.win._close_session(self.win._session)

    def test_another_file_in_the_place_of_one_without_a_uid(self):
        """What stands for its UID is worked out again when it is opened; with no library, too."""
        for library in True, False:
            with self.subTest(library=library):
                x, y = f'x{library}', f'y{library}'
                for folder, value in (x, 100), (y, 900):
                    path = os.path.join(self.data, folder, '1.dcm')
                    write_file(path, modality='MR', study_uid=None, series_uid=None, sop_uid='1.2.3.4')
                    change(path, StudyInstanceUID=None, SeriesInstanceUID=None, SOPInstanceUID=None,
                           PixelData=np.full((64, 64), value, np.uint16).tobytes())
                if not library:
                    self.win = self.window()
                    self.win.marks._library = lambda: None
                marks = lambda: [round(m['value']['mean']) for m in self.win.viewer_grid.panels[0].annotations()]  # noqa: E731
                panel = self.open(x)[0]
                self.tool('roi')
                self.drag(panel, (30, 30), (35, 35), (44, 44))
                self.tool('none')
                self.assertEqual(marks(), [100])
                self.win._close_session(self.win._session)
                self.open(x)
                self.assertEqual(marks(), [100])
                self.win._close_session(self.win._session)
                self.replace(x, y)
                self.open(x)
                self.assertEqual(marks(), [])
                self.win._close_session(self.win._session)

    def test_what_a_value_goes_by(self):
        """An angle goes by the shape of a pixel where nobody says how long it is, and the unit of a
        region by what made the image: the same pixels are not enough."""
        corner = (20, 20), (20, 40), (40, 20)               # 45 degrees, and 63.4 on pixels twice as high
        for name, tool, points, tags, want in (
                ('shape', 'angle', corner, [dict(PixelAspectRatio=[1, 1]), dict(PixelAspectRatio=[2, 1])],
                 [(45, 'deg'), (65, 'deg')]),
                ('detector', 'angle', corner, [dict(ImagerPixelSpacing=[1, 1]), dict(ImagerPixelSpacing=[2, 1])],
                 [(45, 'deg'), (65, 'deg')]),
                ('unit', 'roi', ((10, 10), (20, 20), (30, 34)), [dict(Modality='CT'), dict(Modality='MR')],
                 [(100, 'HU'), (100, 'SI')])):
            with self.subTest(name):
                ids = dict(study_uid=generate_uid(), series_uid=generate_uid(), sop_uid=generate_uid(), modality='MR')
                for folder, more in zip('ab', tags):
                    path = os.path.join(self.data, name, folder, '1.dcm')
                    write_file(path, **ids)
                    change(path, RescaleSlope=1, RescaleIntercept=0, **{'PixelSpacing': None, **more},
                           PixelData=np.full((64, 64), 100, np.uint16).tobytes())
                sides = [f'{name}/a', f'{name}/b']

                def values():
                    return [[(5 * round(m['value'].get('mean', m['value'].get('angle')) / 5), m['value']['unit'])
                             for m in panel.annotations()] for panel in self.win.viewer_grid.panels]
                self.assertTrue(self.compare(*sides))
                self.win.sync_manager.ctrl_clear()
                one, two = self.win.viewer_grid.panels
                self.tool(tool)
                for panel, seen in (one, [want[:1], []]), (two, [want[:1], want[1:]]):
                    for at in [[point] for point in points] if tool == 'angle' else [points]:
                        self.drag(panel, *at)
                    self.assertEqual(values(), seen)
                self.tool('none')
                self.win = self.window()
                self.assertTrue(self.compare(*sides))
                self.assertEqual(values(), [want[:1], want[1:]])
                got = []
                with mock.patch.object(self.win.library_page, '_measured_dialog', lambda rows, rid: got.extend(rows)):
                    self.win._save_measurements()
                self.assertEqual(sorted(mark['value']['unit'] for _study, mark, _where in got), sorted(unit for _value, unit in want))

    def test_ultrasound_with_another_scale(self):
        """The same picture and the same UIDs, but what a pixel is long is not, where it is measured."""
        ids = dict(study_uid=generate_uid(), series_uid=generate_uid(), sop_uid=generate_uid())
        bar = region(140, 5, 155, 110, form=2)
        for folder, cm in ('one', .05), ('two', .1), ('again', .05):
            regions = [region(5, 5, 135, 110, dx=cm, dy=cm), bar]
            write_us(os.path.join(self.data, folder, '1.dcm'), regions=regions[::-1] if folder == 'again' else regions,
                     tags={'InstitutionName': folder}, **ids)
        self.tool('measure')
        for other, both in ('again', True), ('two', False):
            self.assertTrue(self.compare('one', other))
            one, two = self.win.viewer_grid.panels
            self.win.sync_manager.ctrl_clear()
            self.drag(one, (20, 20), (20, 30), (20, 40))
            self.assertAlmostEqual(one.annotations()[-1]['value']['length'], 10, delta=0.3)
            self.assertEqual(len(two.annotations()), 1 if both else 0)

    def test_ultrasound_with_regions_in_another_order(self):
        """Three of them one on the other, each with a scale that is nearly that of the next one: a line
        has a length whatever the order is, or has none."""
        self.tool('measure')
        for name, widths, unit in ('apart', (.10009, .1, .10018), 'px'), ('close', (.10004, .1, .10009), 'mm'):
            ids = dict(study_uid=generate_uid(), series_uid=generate_uid(), sop_uid=generate_uid())
            regions = [region(5, 5, 140, 110, dx=dx, dy=.1) for dx in widths]
            orders = list(itertools.permutations(regions))
            for k, order in enumerate(orders):
                write_us(os.path.join(self.data, name, str(k), '1.dcm'), regions=order,
                         tags={'InstitutionName': str(k)}, **ids)
            for k in range(1, len(orders)):
                with self.subTest(name=name, order=k):
                    self.assertTrue(self.compare(f'{name}/0', f'{name}/{k}'))
                    self.win.sync_manager.ctrl_clear()
                    panels = self.win.viewer_grid.panels
                    found = [p._measured('measure', [(30, 20), (30, 120)]) for p in panels]
                    self.assertEqual(found[0], found[1])
                    self.assertEqual(found[0]['unit'], unit)
                    if k == 1:
                        self.drag(panels[0], (30, 20), (30, 60), (30, 120))
                    self.assertEqual([[m['value']['unit'] for m in p.annotations()] for p in panels], [[unit]] * 2)
                    self.win._close_session(self.win._session)

    def test_uids_that_are_the_same(self):
        """Programs that de-identify can give the images of two studies the same UIDs, all of them.  What
        is measured on one is not on the other, unless that shows the same."""
        ids = dict(study_uid=generate_uid(), series_uid=generate_uid(), sop_uid=generate_uid(), modality='MR')
        for folder, value in ('one', 100), ('two', 900), ('again', 100):
            path = os.path.join(self.data, folder, '1.dcm')
            write_file(path, patient_name=folder, **ids)
            change(path, PixelData=np.full((64, 64), value, np.uint16).tobytes(), PatientID='1', PatientName='A')
        means = lambda: [[m['value']['mean'] for m in p.annotations()] for p in self.win.viewer_grid.panels]  # noqa: E731
        panel = self.open('one')[0]                         # one that was there before they are beside each other
        self.tool('roi')
        self.drag(panel, (10, 10), (15, 15), (24, 24))
        old = panel.annotations()[0]['value']['mean']
        self.assertTrue(self.compare('one', 'again'))
        self.assertEqual(means(), [[old], [old]])
        self.assertTrue(self.compare('one', 'two'))
        self.assertEqual(means(), [[old], []])
        self.as_v412()
        self.assertEqual(means(), [[], []])                 # (now it does not say on which of them it was drawn)
        self.win.sync_manager.ctrl_clear()
        for panel in self.win.viewer_grid.panels:
            self.drag(panel, (30, 30), (35, 35), (44, 44))
        self.assertEqual([len(m) for m in means()], [1, 1])
        self.assertNotEqual(*means())

    def test_from_the_folder_of_a_collection(self):
        """A study that was opened by its path is hidden, and may not be in a table with others, as it is
        when it is opened in the library."""
        page, library = self.win.library_page, self.library
        uid = self.open('now')[0].series[0][1].StudyInstanceUID
        root = library.add_root(os.path.join(self.data, 'now'))[0]
        library.scan_root(root)
        copies = library.create_anonymous('COPIES', os.path.join(self.tmp, 'collections'), 'DEMO', purpose='teaching')
        library.copy_into(copies, [library.copy_plan(copies, uid, root)])
        library.scan_root(copies)
        library.sync_collection(copies)
        page.reload()
        page.hide_diagnoses(True)
        self.assertEqual(page._copies, {copies})
        copy = next(row['study_uid'] for row in library.studies() if row['patient_id'] == 'DEMO-001')
        parts = [(f'study:{u}@{rid}', [str(p) for p in library.study_files(u, rid)])
                 for rid, u in ((root, uid), (copies, copy))]
        by_path = [(os.path.dirname(files[0]), files) for _source, files in parts]
        self.assertTrue(self.win.compare(by_path))
        tab = self.win._session
        self.assertEqual(set(tab.sources()), {source for source, _files in parts})
        self.assertTrue(tab.grid.hiding)
        self.assertNotIn('SECRET', tab.tip)
        for again in parts, parts[::-1], by_path[::-1]:     # it is that tab, whichever way
            self.assertTrue(self.win.compare(again))
            self.assertIs(self.win._session, tab)
        self.tool('measure')
        for panel in tab.grid.panels:
            self.drag(panel, (10, 10), (20, 20), (30, 30))
        with mock.patch.object(page, '_tell') as tell, mock.patch.object(page, '_ask_table') as ask:
            self.win._save_measurements()
            self.assertEqual((tell.call_args[0][0], ask.called), (page._tr('lib_ms_apart'), False))
            # nor if the library does not know them any more
            page.hide_diagnoses(False)
            library.remove_root(copies)
            page.reload()
            self.win._close_session(tab)
            self.assertTrue(self.win.compare(by_path))
            self.assertIn(by_path[1][0], self.win._session.sources())
            self.tool('measure')
            for panel in self.win.viewer_grid.panels:
                self.drag(panel, (40, 10), (44, 20), (50, 30))
            tell.reset_mock()
            self.win._save_measurements()
            self.assertEqual((tell.call_args[0][0], ask.called), (page._tr('lib_ms_apart'), False))

    def test_through_a_link_to_a_collection(self):
        """It is that collection, whatever the path to it is called."""
        page, library = self.win.library_page, self.library
        uid = self.open('now')[0].series[0][1].StudyInstanceUID
        root = library.add_root(os.path.join(self.data, 'now'))[0]
        library.scan_root(root)
        cases = library.create_collection('CASES', os.path.join(self.tmp, 'collections'), 'general', purpose='teaching')
        library.copy_into(cases, [library.copy_plan(cases, uid, root)])
        library.scan_root(cases)
        page.reload()
        page.hide_diagnoses(True)
        files = library.study_files(uid, cases)
        home, link = os.path.dirname(os.path.dirname(files[0])), os.path.join(self.tmp, 'shortcut')
        try:
            if os.name == 'nt':
                import _winapi
                _winapi.CreateJunction(home, link)
            else:
                os.symlink(home, link)
        except OSError as exc:
            self.skipTest(f"no links here: {exc}")
        linked = [os.path.join(link, os.path.relpath(path, home)) for path in files]
        self.assertTrue(all(map(os.path.exists, linked)))
        self.assertEqual(page.source_of(linked), f'study:{uid}@{cases}')
        self.assertTrue(self.win.compare([(link, linked), ('before', list(Path(self.data, 'before').rglob('*.dcm')))]))
        self.assertTrue(self.win.viewer_grid.hiding)
        self.assertNotIn('SECRET now', self.win._session.tip)
        self.assertEqual(page.source_of(list(Path(self.data, 'before').rglob('*.dcm'))), '')

    def test_from_the_library(self):
        page = self.win.library_page
        page.add_folders([self.data])
        until_idle(page)
        self.win._show_library(True)
        rows = [i for i, row in enumerate(page.model.rows) if row['patient_id'] == '77']
        self.assertEqual(len(rows), 2)
        page.table.clearSelection()
        for i in rows:
            page.table.selectionModel().select(
                page.proxy.mapFromSource(page.model.index(i, 0)),
                page.table.selectionModel().SelectionFlag.Select | page.table.selectionModel().SelectionFlag.Rows)
        page.compare_selected()
        self.pump(0.05)
        both = self.win._session
        self.assertIsNotNone(both.parts)
        self.assertEqual(both.title, 'KIM YOUNGHEE · 2026-01-10 ↔ 2026-12-20')
        self.assertFalse(self.win.shows_library())

    def test_what_is_measured_is_of_its_own_study(self):
        _before, _now, both = self.both()
        self.tool('measure')
        for panel in both.grid.panels:
            self.drag(panel, (10, 10), (20, 20), (30, 30))
        got = []
        with mock.patch.object(self.win.library_page, '_measured_dialog', lambda rows, rid: got.extend(rows)):
            self.win._save_measurements()
        self.assertEqual(sorted(where['study_date'] if 'study_date' in where else study['study_date']
                                for study, _mark, where in got), ['20260110', '20261220'])

    def test_hidden_diagnoses_stay_hidden(self):
        """A case of a collection that hides them, next to one of a folder."""
        _before, _now, both = self.both()
        self.assertIn('SECRET', both.tip)
        hidden = both.sources()[1]
        with mock.patch.object(self.win.library_page, 'hides_diagnosis', lambda source: source == hidden):
            self.win._on_hiding_changed()
            self.assertTrue(both.grid.hiding)
            self.assertNotIn('SECRET', both.tip)
        self.win._on_hiding_changed()
        self.assertFalse(both.grid.hiding)

    def test_two_patients(self):
        self.stack('other', [('t2_ax', 21, AXIAL)], patient_name='LEE^OTHER', patient_id='88')
        self.open('before')
        self.open('other')
        self.win._compare_tabs(*self.win._sessions[-2:])
        self.assertIn(dv.tr('compare_others'), self.said())
        self.assertEqual(self.win._session.title.count('↔'), 1)
        self.assertIn('LEE OTHER', self.win._session.title)
        # a region on one is not on the other, who is somebody else
        self.tool('roi')
        one, two = self.win.viewer_grid.panels
        self.drag(one, (20, 20), (30, 30), (40, 40))
        self.assertEqual((len(one.annotations()), len(two.annotations())), (1, 0))


@unittest.skipUnless(HAVE_QT, "PyQt6 is not installed")
class Saving(ToolCase):
    def setUp(self):
        super().setUp()
        self.out = os.path.join(self.tmp, 'out')
        os.makedirs(self.out)
        self.stack('a2', [('ax', 12, AXIAL), ('sag', 9, SAGITTAL)])

    def made(self):
        self.pump_until(lambda: self.win.saver.making is None)

    def movie(self, name, positions=None, **how):
        """-> [array of each frame that was written]"""
        frames, gif = [], hv_movie.gif_frame

        def note(frame):
            frames.append(np.array(frame))
            return gif(frame)
        path = os.path.join(self.out, name)
        with mock.patch.object(self.win.saver, '_get_executor', None), mock.patch.object(hv_movie, 'gif_frame', note):
            self.win.saver.make(path, positions or list(range(12)), 10, **{'longest': 320, **how})
            self.made()
        return frames

    def test_movie_of_a_panel(self):
        panel = self.open('a2')[0]
        panel.set_window(1200, 500)
        now = panel.idx, panel.zoom, panel.wl
        frames = self.movie('a.gif')
        self.assertEqual([f.shape for f in frames], [(320, 320, 3)] * 12)
        self.assertEqual(Path(self.out, 'a.gif').read_bytes()[:6], b'GIF89a')
        self.assertEqual((panel.idx, panel.zoom, panel.wl), now)        # the screen stays as it is
        self.assertIn('a.gif', self.said())
        # each frame is its image, with the window that is on screen
        for i in (0, 11):
            panel.bring(i)
            want = np.asarray(dv.windowed(panel._pixel_cache[i], 1200, 500)).astype(int)
            got = frames[i][2::5, 2::5, 0].astype(int)
            self.assertLess(np.abs(got - want).mean(), 6)
        # turned as it is here, and with what was drawn if that is wanted
        self.key(Qt.Key.Key_Period)
        turned = self.movie('b.gif', [11])[0]
        self.assertLess(np.abs(turned.astype(int) - np.rot90(frames[11], -1).astype(int)).mean(), 4)
        self.tool('measure')
        self.drag(panel, (10, 10), (30, 30), (50, 50))
        with_, without = (self.movie('c.gif', [11], marks=on)[0].astype(int) for on in (True, False))
        self.assertTrue((with_.max(2) - with_.min(2)).any())            # (the colour of a line)
        self.assertFalse((without.max(2) - without.min(2)).any())
        # no names unless they are asked for
        self.assertTrue((self.movie('d.gif', [11], marks=False, tags=True)[0].astype(int) - without).any())

    def test_what_is_hidden_is_not_saved(self):
        """A teaching case whose diagnosis is hidden: not by way of a movie or a slide either."""
        panel, grid = self.open('a2')[0], self.win.viewer_grid
        panel.bring(11)
        plain = self.movie('a.gif', [11], tags=True)[0]
        self.tool('measure')
        self.drag(panel, (40, 40), (44, 44), (54, 46))
        grid.hide_diagnosis(True)
        hidden = self.movie('b.gif', [11], tags=True)[0]
        changed = (hidden != plain).any(2)                      # the line with the description, nothing else
        self.assertTrue(changed.any())
        self.assertFalse(changed[:, changed.shape[1] // 2:].any() or changed[changed.shape[0] // 2:].any())
        self.drag(panel, (20, 20), (22, 24), (24, 34))          # what is drawn since is seen here, so it is there too
        since = (self.movie('c.gif', [11], tags=True)[0] != hidden).any(2)
        self.assertTrue(since.any())
        self.assertFalse(since[since.shape[0] * 5 // 8:].any())
        grid.hide_diagnosis(False)
        every = (self.movie('d.gif', [11], tags=True)[0] != hidden).any(2)
        self.assertTrue(every[every.shape[0] * 5 // 8:].any())

    def test_it_is_where_the_panel_was_moved_to(self):
        """The image that is as large as the panel, moved a quarter to the side; and alone it is larger."""
        panel = self.open('a2')[0]
        for path in Path(self.data, 'a2').rglob('*.dcm'):
            change(path, PixelData=np.tile(np.arange(64, dtype=np.uint16) * 30, (64, 1)).tobytes(),
                   WindowCenter=960, WindowWidth=1920, RescaleSlope=1, RescaleIntercept=0)
        panel = self.open('a2')[0]
        panel.show_tags = panel.show_annotations = False
        for zoom in 1.0, 0.8, 2.0:
            panel.zoom = zoom
            panel._render()
            panel._pan_offset_x, panel._pan_offset_y = round(panel._disp_size.width() / 4), 0
            box = panel.letterbox()
            shot = hv_save._pixels(hv_save._on_black(panel.grab(box).toImage(), (320, 320))).astype(int)
            frame = self.movie('a.gif', [panel.idx])[0].astype(int)
            self.assertLess(np.abs(shot[40:280, 8:312] - frame[40:280, 8:312]).mean(), 6, zoom)
            path = os.path.join(self.out, 'a.pptx')
            self.assertTrue(self.win.saver.write_slides(path, 'active', tags=False, marks=False))
            with zipfile.ZipFile(path) as z:
                image = QImage.fromData(z.read('ppt/media/image1.png')).convertToFormat(QImage.Format.Format_RGB888)
            slide = hv_save._pixels(hv_save._on_black(image, (320, 320))).astype(int)
            self.assertLess(np.abs(slide - frame)[40:280, 8:312].mean(), 6, zoom)

    def test_cancelled_while_it_is_finished(self):
        """As long as the file does not have its name, cancelling leaves what was there."""
        self.open('a2')
        path, at, end = Path(self.out, 'a.gif'), threading.Event(), hv_movie.Gif.end

        def slowly(movie, whole):
            at.set()
            time.sleep(0.2)
            end(movie, whole)

        def cancel():
            if self.win.saver.making is not None and not at.is_set():
                QTimer.singleShot(2, cancel)
            elif self.win.saver.making is not None:
                self.win.saver.making._dialog.cancel()
        path.write_bytes(b'before')
        with mock.patch.object(self.win.saver, '_get_executor', None), mock.patch.object(hv_movie.Gif, 'end', slowly):
            self.win.saver.make(str(path), [0, 1], 10, 320)
            cancel()
            self.made()
        self.assertEqual((os.listdir(self.out), path.read_bytes()), (['a.gif'], b'before'))
        self.assertEqual(self.said(), dv.tr('save_stopped'))
        # once it has it, it is there, and that is what is said
        give = hv_movie.give_name

        def named(*args):
            self.win.saver.making._dialog.cancel()          # (too late)
            return give(*args)
        with mock.patch.object(self.win.saver, '_get_executor', None), mock.patch.object(hv_movie, 'give_name', named):
            self.win.saver.make(str(path), [0, 1], 10, 320)
            self.made()
        self.assertEqual(path.read_bytes()[:3], b'GIF')
        self.assertEqual(self.said(), dv.tr('status_saved').format(path=path))

    def test_all_frames_though_the_encoder_is_slow(self):
        self.open('a2')
        slow, n = hv_movie.Gif.add_packed, []

        def add(movie, data):
            time.sleep(0.03)
            n.append(1)
            slow(movie, data)
        for count in 5, 6, 7, 8, 15, 21:                    # (as many as wait for it, and one more or less)
            n.clear()
            with mock.patch.object(hv_movie.Gif, 'add_packed', add):
                self.movie('a.gif', [k % 12 for k in range(count)])
            self.assertEqual(len(n), count)
            self.assertIn('a.gif', self.said())
        # the disk is full while the last frames wait for it: nobody takes them any more
        path = Path(self.out, 'a.gif')
        path.write_bytes(b'before')

        def fail(_movie, _data):
            waiting = self.win.saver.making._encoder.frames
            for _ in range(300):
                if waiting.full():
                    break
                time.sleep(0.001)
            raise OSError(28, 'No space left on device')
        for count in range(12, 17):                         # (8 are in its hands, and 6 can wait)
            with mock.patch.object(hv_movie.Gif, 'add_packed', fail), mock.patch.object(QMessageBox, 'warning') as warning:
                self.movie('a.gif', [k % 12 for k in range(count)])
            self.assertIn('No space left on device', warning.call_args[0][2])
            self.assertEqual((os.listdir(self.out), path.read_bytes()), (['a.gif'], b'before'))

    def test_a_file_that_has_come_since(self):
        """Only what the user has agreed to replace is replaced."""
        self.open('a2')
        name = Path(self.out, 'a.gif')
        for before in None, b'agreed to':
            for path in Path(self.out).iterdir():
                path.unlink()
            if before:
                name.write_bytes(before)
            write = hv_movie.gif_frame

            def meanwhile(frame):
                name.write_bytes(b'of another program')
                return write(frame)
            with mock.patch.object(self.win.saver, '_get_executor', None), mock.patch.object(
                    hv_movie, 'gif_frame', meanwhile), mock.patch.object(QMessageBox, 'information') as told:
                self.win.saver.make(str(name), [0, 1], 10, 320)
                self.made()
            self.assertEqual(name.read_bytes(), b'of another program')
            beside = Path(self.out, 'a (2).gif')
            self.assertEqual(beside.read_bytes()[:3], b'GIF')
            self.assertIn(str(beside), told.call_args[0][2])
            self.assertEqual(len(os.listdir(self.out)), 2)
        deck, slides = Path(self.out, 'a.pptx'), type(self.win.saver)._slides

        def with_another(saver, *args):
            deck.write_bytes(b'of another program')
            return slides(saver, *args)
        with mock.patch.object(type(self.win.saver), '_slides', with_another), mock.patch.object(
                QMessageBox, 'information') as told:
            self.assertTrue(self.win.saver.write_slides(str(deck), 'active'))
        self.assertEqual(deck.read_bytes(), b'of another program')
        self.assertTrue(zipfile.is_zipfile(Path(self.out, 'a (2).pptx')))
        self.assertIn('a (2).pptx', told.call_args[0][2])

    def test_a_file_that_comes_at_the_last_moment(self):
        """While the first image is made ready, while another program holds the file, between looking and
        renaming; or one of the same size and time."""
        self.open('a2')
        other, stage, replace = b'of another program', hv_save._Stage, os.replace

        def fresh(ending):
            for path in Path(self.out).iterdir():
                path.unlink()
            name = Path(self.out, 'a' + ending)
            name.write_bytes(b'agreed to replace.')
            os.utime(name, (1.7e9, 1.7e9))      # (the clock of Windows goes in steps of up to 16 ms)
            self.assertEqual(name.stat().st_size, len(other))
            return name

        def save(name):
            if name.suffix == '.pptx':
                return self.win.saver.write_slides(str(name), 'active')
            self.win.saver.make(str(name), [0, 1], 10, 320)
            self.made()

        def in_its_place(name):
            was, new = name.stat(), Path(self.out, 'new')
            new.write_bytes(other)
            os.utime(new, ns=(was.st_atime_ns, was.st_mtime_ns))
            replace(new, name)
        for ending in '.gif', '.pptx':
            for when in 'ready', 'held', 'alike', 'new':
                name = fresh(ending)
                tried = []

                def prepared(*args, **how):
                    if when in ('ready', 'alike'):
                        in_its_place(name) if when == 'alike' else name.write_bytes(other)
                    return stage(*args, **how)

                def held(part, goal):
                    tried.append(goal)
                    if len(tried) == 1:
                        name.write_bytes(other)
                        raise PermissionError(13, 'held')
                    replace(part, goal)
                look = hvc.there_now

                def seen(path):
                    found = look(path)
                    if when == 'new' and found is None and not name.exists():
                        name.write_bytes(other)             # just after it was looked for
                    return found
                if when == 'new':
                    name.unlink()
                with (mock.patch.object(self.win.saver, '_get_executor', None),
                      mock.patch.object(hv_save, '_Stage', prepared), mock.patch.object(QMessageBox, 'information') as told,
                      mock.patch.object(hvc.os, 'replace', held if when == 'held' else replace),
                      mock.patch.object(hvc, 'there_now', seen)):
                    save(name)
                beside = Path(self.out, f'a (2){ending}')
                self.assertEqual(name.read_bytes(), other, (ending, when))
                self.assertEqual(sorted(os.listdir(self.out)), sorted([name.name, beside.name]), (ending, when))
                self.assertEqual(told.call_args[0][1:], (
                    dv.tr('movie_title' if ending == '.gif' else 'slides_title'),
                    dv.tr('save_beside').format(path=beside)), (ending, when))

    def test_what_cannot_be_deleted_is_named(self):
        """An unfinished file shows the patient: one that another program holds is not passed over."""
        self.open('a2')
        remove, tries = os.remove, []

        def held(times):
            def act(path):
                if os.path.basename(path).startswith('.hv-'):
                    tries.append(path)
                    if len(tries) <= times:
                        raise PermissionError(13, 'held')
                remove(path)
            tries.clear()
            return act

        def stopped():
            self.win.saver.make(os.path.join(self.out, 'a.gif'), list(range(12)), 10, 320)
            QTimer.singleShot(30, lambda: self.win.saver.making and self.win.saver.making._dialog.cancel())
            self.made()

        def failed():
            with mock.patch.object(hv_movie.Gif, 'add_packed', side_effect=OSError(28, 'No space left on device')):
                self.win.saver.make(os.path.join(self.out, 'a.gif'), list(range(12)), 10, 320)
                self.made()

        def slides():
            with mock.patch.object(hv_save.hv_pptx, '_fill', side_effect=OSError(28, 'No space left on device')):
                self.win.saver.write_slides(os.path.join(self.out, 'a.pptx'), 'active')
        slow = hv_movie.gif_frame
        for what in stopped, failed, slides:
            for times in 2, 99:                             # let go of soon, or not
                with (mock.patch.object(hv_movie, 'gif_frame', lambda frame: (time.sleep(0.02), slow(frame))[1]),
                      mock.patch.object(self.win.saver, '_get_executor', None), mock.patch.object(hvc.os, 'remove', held(times)),
                      mock.patch.dict(hvc.when_free.__kwdefaults__, waits=(0.01,) * 3),
                      mock.patch.object(QMessageBox, 'warning') as warning):
                    what()
                left = [os.path.join(self.out, name) for name in os.listdir(self.out)]
                said = [call[0][2] for call in warning.call_args_list]
                self.assertEqual(len(left), 0 if times == 2 else 1, (what, times))
                self.assertEqual([text for text in said if 'No space' not in text],
                                 [dv.tr('save_left').format(path=path) for path in left])
                self.assertEqual(len(said), len(left) + (what is not stopped))
                # the status bar is about this one and not about the one that was saved before
                wanted = os.path.join(self.out, 'a.pptx' if what is slides else 'a.gif')
                self.assertEqual(self.said(), dv.tr('save_remains').format(path=left[0]) if left else
                                 dv.tr('save_stopped') if what is stopped else dv.tr('save_none').format(path=wanted))
                self.win.statusBar().showMessage(dv.tr('status_saved').format(path=wanted))
                for path in left:
                    remove(path)

    def test_an_interrupted_call_is_not_a_cancel(self):
        self.open('a2')
        name = Path(self.out, 'a.gif')
        name.write_bytes(b'before')
        with mock.patch.object(self.win.saver, '_get_executor', None), mock.patch.object(
                hvc.os, 'replace', side_effect=InterruptedError(4, 'Interrupted system call')), mock.patch.object(
                QMessageBox, 'warning') as warning:
            self.win.saver.make(str(name), [0, 1], 10, 320)
            self.made()
        self.assertIn('Interrupted system call', warning.call_args[0][2])
        self.assertEqual((os.listdir(self.out), name.read_bytes()), (['a.gif'], b'before'))

    def test_an_image_that_cannot_be_read(self):
        """No movie or slide that is black there, as if the image were."""
        bad = os.path.join(self.data, 'a2', 's1', '005.dcm')
        ds = pydicom.dcmread(bad)
        ds.PixelData = ds.PixelData[:100]
        ds.save_as(bad)
        panel = self.open('a2')[0]
        path = Path(self.out, 'a.gif')
        path.write_bytes(b'before')
        with mock.patch.object(QMessageBox, 'warning') as warning:
            self.movie('a.gif')
            self.assertEqual(warning.call_count, 1)
            self.assertEqual(warning.call_args[0][2], dv.tr('save_unreadable').format(image='Img 6 / 12'))
            self.assertEqual((os.listdir(self.out), path.read_bytes()), (['a.gif'], b'before'))
            panel.bring(5)
            for what in 'active', 'whole':
                self.assertFalse(self.win.saver.write_slides(os.path.join(self.out, 'a.pptx'), what))
            self.win.marks.toggle_key(panel.series[5], (40, 400))               # from when it could be read
            self.assertIsNotNone(panel.key_mark())
            self.assertFalse(self.win.saver.write_slides(os.path.join(self.out, 'a.pptx'), 'keys'))
        self.assertEqual(os.listdir(self.out), ['a.gif'])
        self.assertEqual(len(self.movie('b.gif', [0, 1, 2])), 3)            # those without it can be saved

    def test_an_image_of_another_patient_by_now(self):
        """Its file was replaced after the study was opened: not under the name of the one before."""
        panel = self.open('a2')[0]
        change(os.path.join(self.data, 'a2', 's1', '005.dcm'), PatientName='OTHER^ONE', PatientID='9')
        panel._reset_pixel_cache()
        panel.bring(0)
        with mock.patch.object(QMessageBox, 'warning') as warning:
            self.movie('a.gif', tags=True)
        self.assertEqual([c[0][2] for c in warning.call_args_list], [dv.tr('save_unreadable').format(image='Img 6 / 12')])
        self.assertEqual(os.listdir(self.out), [])

    def test_from_a_film(self):
        """Of an endoscopy, which is a film already"""
        write_film(os.path.join(self.data, 'es', '1.dcm'), film('h264_mp4'), 102)
        panel = self.open('es')[0]
        self.assertEqual(len(panel.series), FRAMES)
        frames = self.movie('a.gif', [0, 7, 39, 20])
        self.assertEqual(len(frames), 4)
        rows, columns = frames[0].shape[:2]
        seen = [number_of(f[np.arange(64) * rows // 64][:, np.arange(96) * columns // 96]) for f in frames]
        self.assertEqual(seen, [0, 7, 39, 20])
        write_film(os.path.join(self.data, 'es', '2.dcm'), film('hevc_ts'), 107, series_number=2)
        pair = self.open('es')[:2]                              # and all panels, those that are linked going along
        for p in pair:
            self.win.sync_manager.ctrl_toggle(p)
        stage = hv_save._Stage(self.win)
        self.addCleanup(stage.close)
        for k in (7, 39, 20):
            stage.go(k)
            self.assertEqual([number_of(p._get_pixel(p.idx)) for p in stage.grid.panels[:2]], [k, k])
            self.assertEqual([p.idx for p in stage.grid.panels[:2]], [k, k])
            self.assertEqual([p.wanted() for p in stage.grid.panels[:2]], [None, None])
        panel = pair[0]
        panel.show_frame(13)
        self.win._toggle_key_image()
        path = os.path.join(self.out, 'a.pptx')
        self.assertTrue(self.win.saver.write_slides(path, 'keys'))
        with zipfile.ZipFile(path) as z:
            self.assertEqual(sum('slides/slide' in n and n.endswith('.xml') for n in z.namelist()), 1)

    def test_names_in_the_pixels_are_pointed_out(self):
        """For what is to be saved, not for the panel that happens to be active."""
        write_us(os.path.join(self.data, 'a2', 's9', '1.dcm'), study_uid=self.ids('a2'), series_number=9)
        panels = self.open('a2')
        screen = next(p for p in panels if p.series and p.series[0][1].Modality == 'US')
        plain = next(p for p in panels if p.series and p is not screen)
        self.win.viewer_grid._activate(plain)
        movie = hv_save.MovieDialog(dv.tr, self.win, {})
        slides = hv_save.SlidesDialog(dv.tr, self.win, 0, {})
        for dialog in movie, slides:
            self.addCleanup(dialog.deleteLater)
            for button, hint in (dialog.whole, True), (dialog.active, False), (dialog.whole, True):
                button.setChecked(True)
                self.assertEqual(dialog.hint.isVisibleTo(dialog), hint)
        self.win.viewer_grid._activate(screen)
        self.win._toggle_key_image()
        self.win.viewer_grid._activate(plain)
        slides = hv_save.SlidesDialog(dv.tr, self.win, 1, {})
        self.addCleanup(slides.deleteLater)
        self.assertTrue(slides.keys.isChecked() and slides.hint.isVisibleTo(slides))
        slides.active.setChecked(True)
        self.assertFalse(slides.hint.isVisibleTo(slides))
        # of a series those that are in the movie
        self.stack('b2', [('ax', 5, AXIAL)])
        change(Path(self.data, 'b2', 's1', '004.dcm'), BurnedInAnnotation='YES')
        self.open('b2')
        movie = hv_save.MovieDialog(dv.tr, self.win, {})
        self.addCleanup(movie.deleteLater)
        for last, hint in (5, True), (4, False), (5, True):
            movie.last.setValue(last)
            self.assertEqual(movie.hint.isVisibleTo(movie), hint)

    def ids(self, folder):
        return str(pydicom.dcmread(next(Path(self.data, folder).rglob('*.dcm'))).StudyInstanceUID)

    def test_how_fast_a_gif_can_be(self):
        self.open('a2')
        with mock.patch.object(hv_movie, 'can_mp4', lambda: True):
            ask = hv_save.MovieDialog(dv.tr, self.win, {'rate': 60.0})
        self.addCleanup(ask.deleteLater)
        self.assertEqual(ask.rate.value(), 60)
        ask.gif.setChecked(True)
        self.assertEqual(ask.rate.value(), 50)
        ask.mp4.setChecked(True)
        self.assertEqual(ask.rate.value(), 60)
        for rate in 50.0, 30.0, 12.5, 0.5:                  # as long as it says
            path = os.path.join(self.out, 'a.gif')
            with hv_movie.open_movie(path, (16, 16), rate) as movie:
                for _ in range(30):
                    movie.add(np.zeros((16, 16, 3), np.uint8))
            data, at, lasts = Path(path).read_bytes(), 0, 0
            while (at := data.find(b'\x21\xf9\x04', at) + 1) > 0:
                lasts += int.from_bytes(data[at + 3:at + 5], 'little')
            self.assertAlmostEqual(lasts / 100, 30 / rate, delta=0.011)

    def test_movie_of_all_panels(self):
        one, two = self.open('a2')[:2]
        self.link(one, two)
        frames = self.movie('a.gif', whole=True, longest=640)
        self.assertEqual(frames[0].shape[1], 640)
        half = frames[0].shape[1] // 2
        for part in np.s_[:, :half], np.s_[:, half:]:       # those that are linked go along
            self.assertTrue((frames[0][part] != frames[6][part]).any())

    def test_stopped_and_failed(self):
        self.open('a2')
        path = os.path.join(self.out, 'a.gif')
        self.win.saver.make(path, list(range(12)) * 200, 10, 640)
        self.pump_until(lambda: self.win.saver.making._at > 3)
        self.win.saver.making._dialog.cancel()
        self.made()
        self.assertEqual(os.listdir(self.out), [])
        self.assertEqual(self.said(), dv.tr('save_stopped'))
        with mock.patch.object(QMessageBox, 'warning') as warning:
            self.win.saver.make(os.path.join(self.out, 'no', 'a.gif'), [0, 1], 10, 320)
            self.made()
        self.assertEqual(warning.call_count, 1)
        self.app.sendPostedEvents(None, QEvent.Type.DeferredDelete)
        self.assertEqual([p for p in self.win.findChildren(type(self.win.viewer_grid))
                          if p not in [s.grid for s in self.win._sessions]], [])        # the hidden grids are gone

    def test_what_is_asked(self):
        panel = self.open('a2')[0]
        with mock.patch.object(hv_movie, 'can_mp4', lambda: True):
            ask = hv_save.MovieDialog(dv.tr, self.win, {})
        self.addCleanup(ask.deleteLater)
        self.assertTrue(ask.mp4.isChecked() and ask.active.isChecked())
        self.assertEqual((ask.positions(), ask.size_.currentData()), (list(range(12)), 1280))
        ask.first.setValue(3)
        ask.last.setValue(6)
        ask.back.setChecked(True)
        self.assertEqual(ask.positions(), [2, 3, 4, 5, 4, 3])
        ask.first.setValue(8)
        ask.back.setChecked(False)
        self.assertEqual(ask.positions(), [7, 6, 5])
        ask.gif.setChecked(True)
        self.assertEqual(ask.size_.currentData(), 640)
        # the whole way through, as the user does it
        path = os.path.join(self.out, 'x')                  # (the ending is added)

        def answer(dialog):
            dialog.gif.setChecked(True)
            dialog.last.setValue(2)
            return QDialog.DialogCode.Accepted
        with mock.patch.object(hv_save.MovieDialog, 'exec', answer), mock.patch.object(
                QFileDialog, 'getSaveFileName', lambda *a, **k: (path, '')), mock.patch.object(
                QMessageBox, 'question') as question:
            self.key(Qt.Key.Key_M, Qt.KeyboardModifier.ControlModifier)
            self.made()
        self.assertEqual((os.listdir(self.out), question.call_count), (['x.gif'], 0))
        self.assertIs(self.win.viewer_grid.active_panel, panel)

    def dialogs(self, ending, names, reply=QMessageBox.StandardButton.No, *more):
        """The whole way through for a GIF or for slides, with these names from the dialog ('': cancelled)
        -> what the question was about, each time"""
        def answer(dialog):
            if ending == '.gif':
                dialog.gif.setChecked(True)
                dialog.last.setValue(2)
            return QDialog.DialogCode.Accepted
        names, asked = iter(names), []

        def name(*_args, options):
            self.assertEqual(options, QFileDialog.Option.DontConfirmOverwrite)
            found = next(names)
            return (found() if callable(found) else found), ''

        def question(_parent, _title, text, buttons, default):
            self.assertEqual(default, QMessageBox.StandardButton.No)
            asked.append(text)
            return reply() if callable(reply) else reply
        with (mock.patch.object(hv_save.MovieDialog, 'exec', answer), mock.patch.object(hv_save.SlidesDialog, 'exec', answer),
              mock.patch.object(QFileDialog, 'getSaveFileName', name), mock.patch.object(QMessageBox, 'question', question),
              mock.patch.object(self.win.saver, '_get_executor', None)):
            (self.win.saver.save_movie if ending == '.gif' else self.win.saver.save_slides)()
            self.made()
        self.assertEqual(list(names), [])
        return asked

    def test_what_is_there_is_replaced_when_the_user_says_so(self):
        self.open('a2')
        for ending, starts in ('.gif', b'GIF'), ('.pptx', b'PK'):
            path, there = os.path.join(self.out, 'x'), Path(self.out, 'x' + ending)
            there.write_bytes(b'before')
            text = dv.tr('save_replace').format(name=there.name)
            # (with the ending it is the name of a file that is there; No: the name is asked for again)
            self.assertEqual(self.dialogs(ending, [path, str(there), '']), [text] * 2)
            self.assertEqual(there.read_bytes(), b'before')
            self.assertEqual(self.dialogs(ending, [path, os.path.join(self.out, 'y')]), [text])
            self.assertEqual(there.read_bytes(), b'before')
            self.assertTrue(Path(self.out, 'y' + ending).read_bytes().startswith(starts))
            self.assertEqual(self.dialogs(ending, [path], QMessageBox.StandardButton.Yes), [text])
            self.assertTrue(there.read_bytes().startswith(starts))
        self.assertEqual(sorted(os.listdir(self.out)), ['x.gif', 'x.pptx', 'y.gif', 'y.pptx'])

    def test_a_file_that_comes_while_the_name_is_given(self):
        """There is no moment between the dialog and our looking in which a new file is taken for the one
        that the user has agreed to replace."""
        self.open('a2')
        other, look = b'of another program', hv_save.there_now
        for ending, starts in ('.gif', b'GIF'), ('.pptx', b'PK'):
            for when in 'closing', 'noted', 'asked':
                with self.subTest(ending=ending, when=when):
                    for path in Path(self.out).iterdir():
                        path.unlink()
                    there, beside = Path(self.out, 'x' + ending), Path(self.out, f'x (2){ending}')

                    def closing():
                        there.write_bytes(other)
                        return str(there)

                    def noted(path):
                        found = look(path)
                        if found is None:
                            there.write_bytes(other)
                        return found

                    def agreed():
                        there.write_bytes(other)
                        return QMessageBox.StandardButton.Yes
                    with mock.patch.object(QMessageBox, 'information') as told:
                        if when == 'closing':           # after the last look of the dialog: so we ask
                            asked = self.dialogs(ending, [closing, ''])
                        elif when == 'noted':           # after ours: nothing was agreed to
                            with mock.patch.object(hv_save, 'there_now', noted):
                                asked = self.dialogs(ending, [str(there)])
                        else:                           # instead of the one that was agreed to
                            there.write_bytes(b'before')
                            asked = self.dialogs(ending, [str(there)], agreed)
                    self.assertEqual(there.read_bytes(), other)
                    self.assertEqual(len(asked), when != 'noted')
                    self.assertEqual(told.call_count, when != 'closing')
                    self.assertEqual(sorted(os.listdir(self.out)),
                                     [there.name] if when == 'closing' else sorted([there.name, beside.name]))
                    if when != 'closing':
                        self.assertTrue(beside.read_bytes().startswith(starts))

    def slides(self, what, **how):
        """-> [how many pictures each slide has]"""
        path = os.path.join(self.out, 'a.pptx')
        self.assertTrue(self.win.saver.write_slides(path, what, **how))
        with zipfile.ZipFile(path) as z:
            return [z.read(f'ppt/slides/slide{n}.xml').count(b'<p:pic>')
                    for n in range(1, 1 + len([x for x in z.namelist() if x.startswith('ppt/slides/slide')]))]

    def test_slides(self):
        panel = self.open('a2')[0]
        self.assertEqual(self.slides('whole'), [2])
        self.assertEqual(self.slides('active'), [1])
        for i in range(5):
            panel.bring(i)
            self.win._toggle_key_image()
        self.assertEqual(self.slides('keys'), [1] * 5)
        self.assertEqual(self.slides('keys', per=2), [2, 2, 1])
        self.assertEqual(self.slides('keys', per=9), [5])
        self.assertEqual(panel.idx, 4)
        with mock.patch.object(QMessageBox, 'warning') as warning:
            self.assertFalse(self.win.saver.write_slides(os.path.join(self.out, 'no', 'a.pptx'), 'active'))
        self.assertEqual(warning.call_count, 1)

    def test_nothing_to_save(self):
        self.win.saver.save_movie()
        self.assertEqual(self.said(), dv.tr('tool_no_image'))
        self.win.saver.save_slides()
        self.assertIsNone(self.app.activeModalWidget())


@unittest.skipUnless(HAVE_QT, "PyQt6 is not installed")
class Told(ToolCase):
    def test_files_that_were_left_out(self):
        good = sorted(Path(self.data, 'a').rglob('*.dcm'))
        good[0].write_bytes(good[0].read_bytes()[:300])
        panels = self.open()
        self.assertIn(dv.tr('files_lost').format(n=1), self.said())
        self.assertEqual(sum(len(pairs) for _label, pairs in self.win._series_list), len(good) - 1)
        self.assertTrue(panels[0].series)

    def test_all_texts_in_all_languages(self):
        for strings in hv_tools.STRINGS, hv_save.STRINGS:
            first = strings['ko']
            for lang, texts in strings.items():
                self.assertEqual(texts.keys(), first.keys(), lang)
                for key, text in texts.items():
                    self.assertTrue(text.strip(), (lang, key))
                    fields = [{f for _t, f, _s, _c in string.Formatter().parse(x) if f} for x in (text, first[key])]
                    self.assertEqual(*fields, (lang, key))

    def test_the_buttons(self):
        self.open()
        for label, menu in ('◐', self.win.tools.windows), ('⟳', self.win.tools.menu), ('🎞', self.win._movie_menu):
            action = next(a for a in self.win._all_tb_actions if a.text().startswith(label))
            action.trigger()
            self.assertIs(self.app.activePopupWidget(), menu)
            menu.close()


if __name__ == '__main__':
    unittest.main()
