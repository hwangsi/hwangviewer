"""Annotations and key images in the viewer: the real main window, with a library
in a temporary folder.  Needs PyQt6; no display.

    python -m unittest discover -s tests
"""

import csv
import io
import itertools
import os
import shutil
import sqlite3
import struct
import sys
import tempfile
import time
import unittest
from pathlib import Path
from threading import Lock
from unittest import mock

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    from PyQt6.QtCore import QEvent, QPoint, QPointF, Qt
    from PyQt6.QtGui import QMouseEvent
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QApplication, QMessageBox
    import dicom_viewer as dv
    HAVE_QT = True
except ImportError:
    HAVE_QT = False

import pydicom                                                      # noqa: E402
from pydicom.uid import generate_uid                                # noqa: E402
import hv_anonymize as hva                                          # noqa: E402
import hv_dicom as hvd                                              # noqa: E402
import hv_library                                                   # noqa: E402
import hv_library_ui                                                # noqa: E402
import hv_marks as hvm                                              # noqa: E402
from qt_cleanup import close_viewer                                 # noqa: E402
from qt_wait import Waits, at_once                                  # noqa: E402
from test_collections_ui import cells                               # noqa: E402
from make_dicom import (                                            # noqa: E402
    numbers_again, region, write_b_value, write_file, write_study, write_twins, write_us)

LEFT = getattr(Qt, 'MouseButton', None) and Qt.MouseButton.LeftButton if HAVE_QT else None


@unittest.skipUnless(HAVE_QT, "PyQt6 is not installed")
class Case(Waits, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv[:1])

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='hvann-')
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        for patch in (
                mock.patch.dict(os.environ, {'LOCALAPPDATA': os.path.join(self.tmp, 'local'),
                                             'APPDATA': os.path.join(self.tmp, 'roaming')}),
                mock.patch.object(dv, '_program_dir', lambda: Path(self.tmp, 'program')),
                mock.patch.object(dv.LocaleManager.instance(), '_lang', 'ko')):
            patch.start()
            self.addCleanup(patch.stop)
        self.data = os.path.join(self.tmp, 'data')
        self.uid, self.series = write_study(os.path.join(self.data, 'a'), series=((1, 'Axial', 4), (2, 'HBP', 3)),
                                            patient_name='HONG^GILDONG', patient_id='12345678')
        self.win = self.window()

    def window(self):
        win = dv.DicomViewer()
        self.addCleanup(close_viewer, win)
        win.showNormal()
        win.resize(1400, 900)
        with at_once(win.library_page):
            self.pump(0.05)
        return win

    def open(self, folder='a', win=None):
        win = win or self.win
        self.assertTrue(win._load_path(os.path.join(self.data, folder)))
        self.pump(0.05)
        return win.viewer_grid.panels

    def dwi(self):
        """A folder with one series of two b-values, 3 images each."""
        folder, series = os.path.join(self.data, 'dwi'), generate_uid()
        for b in (0, 1000):
            for k in range(1, 4):
                path = os.path.join(folder, f'{b}-{k}.dcm')
                write_file(path, study_uid=self.uid, series_uid=series, modality='MR', series_number=5,
                           series_description='DWI', instance_number=k + (3 if b else 0))
                ds = pydicom.dcmread(path)
                ds.ImagePositionPatient = [0, 0, k * 3.0]
                ds.DiffusionBValue = float(b)
                ds.save_as(path)
        return folder

    @property
    def library(self):
        return self.win.library_page._library

    # the mouse, as the window system reports it
    def at(self, panel, row, col):
        return QPoint(*(round(v) for v in panel._image_to_screen(row, col)))

    def mouse(self, what, panel, row, col, button=LEFT):
        self.mouse_at(what, panel, self.at(panel, row, col), button)

    def mouse_at(self, what, panel, place, button=LEFT):
        win = panel.window()
        place = panel.mapTo(win, place)
        if what == 'Move':
            QTest.mouseMove(win.windowHandle(), place)
        else:
            getattr(QTest, 'mouse' + what)(win.windowHandle(), button, Qt.KeyboardModifier.NoModifier, place)
        self.app.processEvents()

    def drag(self, panel, *points):
        self.drag_at(panel, *(self.at(panel, *p) for p in points))

    def drag_at(self, panel, *places):
        self.mouse_at('Press', panel, places[0])
        for place in places[1:]:
            self.mouse_at('Move', panel, place)
        self.mouse_at('Release', panel, places[-1])

    def as_v412(self, image=None):
        """All marks are as v4.12 wrote them: they do not say what the image looked like.
        image: what it had in place of a UID that several images have"""
        with self.library._conn() as conn:
            conn.execute("UPDATE mark SET data=json_remove(data, '$.look'), image=coalesce(?, image)", (image,))
        self.win.marks.reload(*(s.images() for s in self.win._sessions))

    def key(self, key, modifier=None):
        if not self.win.isActiveWindow():                    # else it gets no shortcuts
            self.win.activateWindow()
            self.pump_until(self.win.isActiveWindow)
        QTest.keyClick(self.win.focusWidget() or self.win, key, modifier or Qt.KeyboardModifier.NoModifier)
        # Qt can still report Ctrl or Shift after keyClick releases it. End
        # with the key up without modifiers, or selectRow can act as Ctrl-click.
        if modifier and self.app.keyboardModifiers() & modifier:
            QTest.keyRelease(self.win, key)
        self.app.processEvents()
        self.assertEqual(self.app.keyboardModifiers(), Qt.KeyboardModifier.NoModifier)

    def tool(self, name):
        self.win._set_annotation_tool(name)

    def near(self, points, wanted):
        self.assertEqual(len(points), len(wanted), points)
        for p, w in zip(points, wanted):
            for a, b in zip(p, w):
                self.assertAlmostEqual(a, b, delta=0.15)

    def said(self):
        return self.win.statusBar().currentMessage()


class Drawing(Case):
    def test_drawn_kept_and_there_again(self):
        before = {str(p): p.read_bytes() for p in Path(self.data).rglob('*') if p.is_file()}
        panel = self.open()[0]
        panel.show_frame(1)
        self.tool('measure')
        self.drag(panel, (10, 10), (20, 20), (30, 40))
        self.tool('roi')
        self.drag(panel, (20, 12), (30, 30), (44, 36))
        self.tool('arrow')
        self.drag(panel, (50, 50), (40, 45), (30, 40))
        self.tool('text')
        with mock.patch.object(dv.QInputDialog, 'getText', return_value=(' 간 전이 ', True)) as ask:
            self.mouse('Click', panel, 55, 12)
        self.tool('none')
        marks = panel.annotations()
        self.assertEqual(ask.call_args.args[1:], ('글자 주석', '영상에 적을 글:'))
        self.assertEqual([m['type'] for m in marks], ['measure', 'roi', 'arrow', 'text'])
        self.near(marks[0]['points'], [(10, 10), (30, 40)])
        self.assertAlmostEqual(marks[0]['value']['length'], 0.8 * (20 ** 2 + 30 ** 2) ** .5, delta=0.2)
        self.assertEqual((marks[1]['value']['unit'], marks[3]['text']), ('HU', '간 전이'))
        self.assertEqual({m['study'] for m in marks}, {self.uid})
        ds = pydicom.dcmread(panel.series[panel.idx][0])
        self.assertEqual({(m['image'], m['frame']) for m in marks}, {(str(ds.SOPInstanceUID), 0)})
        # not on the next slice
        panel._navigate_slice(1)
        self.assertEqual(panel.annotations(), [])
        panel._navigate_slice(-1)
        picture = panel.grab().toImage()
        # the tab is closed and the study opened again
        self.win._close_session(self.win._session)
        self.pump(0.05)
        panel = self.open()[0]
        panel.show_frame(1)
        self.assertEqual(panel.annotations(), marks)
        self.assertEqual(panel.grab().toImage(), picture)
        # the program is started again
        other = self.window()
        panel = self.open(win=other)[0]
        panel.show_frame(1)
        self.assertEqual(panel.annotations(), marks)
        # and nothing has been written among the images
        self.assertEqual(before, {str(p): p.read_bytes() for p in Path(self.data).rglob('*') if p.is_file()})

    def test_a_region_has_the_values_of_the_pixels_in_it(self):
        panel = self.open()[0]
        self.tool('polygon')
        for p in ((10, 20), (10, 40), (30, 40)):
            self.mouse('Click', panel, *p)
        self.mouse('DClick', panel, 30, 20)
        mark, = panel.annotations()
        self.near(mark['points'], [(10, 20), (10, 40), (30, 40), (30, 20)])
        ds = pydicom.dcmread(panel.series[panel.idx][0])
        values = (ds.pixel_array.astype(float) - 1024)[10:30, 20:40]
        v = mark['value']
        self.assertAlmostEqual(v['area'], 400 * 0.8 * 0.8, delta=0.1)
        self.assertAlmostEqual(v['mean'], values.mean(), places=2)
        self.assertAlmostEqual(v['sd'], values.std(), places=2)
        self.assertEqual((v['min'], v['max'], v['unit']), (values.min(), values.max(), 'HU'))
        self.assertEqual(panel._measured('polygon', mark['points']), v)      # of the points as they are kept
        self.assertEqual(panel._label_of(mark)[1],
                         [f"ROI {v['area']:.1f} mm2", f"Mean {v['mean']:.1f} HU",
                          f"Min {v['min']:.1f}  Max {v['max']:.1f}", f"SD {v['sd']:.1f}"])

    def test_outlines_point_by_point(self):
        panel = self.open()[0]
        self.tool('polygon')
        corners = ((10, 20), (10, 40), (30, 40))

        def begin():
            for p in corners:
                self.mouse('Click', panel, *p)
            self.assertTrue(panel.is_outlining())
        # closed with a click on the first point, the right button, Enter
        for close in (lambda: self.mouse('Click', panel, 10.3, 20.3),
                      lambda: self.mouse('Click', panel, 20, 50, Qt.MouseButton.RightButton),
                      lambda: self.key(Qt.Key.Key_Return)):
            begin()
            close()
            self.assertFalse(panel.is_outlining())
            self.near(panel.annotations()[-1]['points'], corners)
            self.assertTrue(panel.delete_last_annotation())
        # one point back
        begin()
        # (Not twice in the same place: with real windows that is a double click, which closes it.)
        for row, key, modifier in ((50, Qt.Key.Key_Backspace, None), (20, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)):
            self.mouse('Click', panel, row, 50)
            self.key(key, modifier)
        self.key(Qt.Key.Key_Return)
        self.near(panel.annotations()[-1]['points'], corners)
        # given up
        self.mouse('Click', panel, 45, 20)
        self.mouse('Click', panel, 45, 40)
        self.assertTrue(panel.is_outlining())
        self.key(Qt.Key.Key_Escape)
        self.assertEqual((panel.is_outlining(), len(panel.annotations()), self.win._annotation_tool),
                         (False, 1, 'none'))
        # two points are no outline
        self.tool('polygon')
        self.mouse('Click', panel, 50, 10)
        self.mouse('Click', panel, 50, 20)
        self.key(Qt.Key.Key_Return)
        self.assertEqual((panel.is_outlining(), len(panel.annotations())), (False, 1))

    def lit(self):
        """The one button that says what the left button of the mouse does; the cursor agrees."""
        win = self.win
        lit = [a.text().split()[-1] for a in (win._pointer_action, win._pan_action, *win._annotation_actions.values())
               if a.isChecked()]
        self.assertEqual(len(lit), 1, lit)
        shape = {'Pointer': Qt.CursorShape.ArrowCursor, 'Pan': Qt.CursorShape.OpenHandCursor}.get(
            lit[0], Qt.CursorShape.CrossCursor)
        self.assertEqual({p.cursor().shape() for p in win.viewer_grid.panels}, {shape}, lit)
        return lit[0]

    def test_back_to_the_pointer(self):
        win, panel = self.win, self.open()[0]
        self.assertEqual(self.lit(), 'Pointer')
        button = next(filter(None, (tb.widgetForAction(win._pointer_action) for tb in win._dynamic_toolbars)))
        ways = {'Esc': lambda: self.key(Qt.Key.Key_Escape),
                # (after a double-click in the list the keys go there)
                'Esc in the list': lambda: (win.sidebar.lw.setFocus(), self.key(Qt.Key.Key_Escape)),
                'button': lambda: QTest.mouseClick(button, LEFT),
                'menu': win._pointer_action.trigger}
        for name, way in ways.items():
            for tool, label in (('measure', 'Measure'), ('arrow', 'Arrow'), ('text', 'Text'), ('roi', 'ROI'), ('polygon', 'Polygon')):
                with self.subTest(way=name, tool=tool):
                    win._annotation_actions[tool].trigger()
                    self.assertEqual((self.lit(), win._annotation_tool), (label, tool))
                    way()
                    self.assertEqual((self.lit(), win._annotation_tool), ('Pointer', 'none'))
                    way()                                       # once more changes nothing
                    self.assertEqual((self.lit(), win._annotation_tool), ('Pointer', 'none'))
            with self.subTest(way=name, tool='pan'):
                win._pan_action.trigger()
                self.assertEqual((self.lit(), win._pan_mode), ('Pan', True))
                way()
                self.assertEqual((self.lit(), win._pan_mode), ('Pointer', False))
        # The mouse pages through the images again, and nothing was drawn meanwhile.
        idx = panel.idx
        self.drag(panel, (10, 10), (14, 10), (20, 10))
        self.assertNotEqual(panel.idx, idx)
        self.assertEqual(self.library.marks_of(self.uid), [])

    def test_esc_drops_what_is_half_drawn(self):
        panel = self.open()[0]
        for tool in ('measure', 'roi', 'arrow'):
            self.tool(tool)
            self.mouse('Press', panel, 10, 10)
            self.mouse('Move', panel, 20, 30)
            self.assertIsNotNone(panel._drawing)
            self.key(Qt.Key.Key_Escape)
            self.mouse('Release', panel, 25, 35)
            self.assertEqual((panel.annotations(), self.win._annotation_tool), ([], 'none'), tool)
        self.tool('polygon')
        for p in ((10, 20), (10, 40), (30, 40)):
            self.mouse('Click', panel, *p)
        self.win._pointer_action.trigger()
        self.assertEqual((panel.is_outlining(), panel.annotations(), self.lit()), (False, [], 'Pointer'))
        # One that is moved goes back to where it was.
        self.tool('measure')
        self.drag(panel, (10, 10), (20, 20), (30, 40))
        self.key(Qt.Key.Key_Escape)
        was = panel.annotations()
        self.mouse('Press', panel, 20, 25)
        self.mouse('Move', panel, 40, 30)
        self.key(Qt.Key.Key_Escape)
        self.mouse('Release', panel, 40, 30)
        self.assertEqual(panel.annotations(), was)

    def test_pointer_in_another_tab_drops_what_is_half_drawn_in_this_one(self):
        win = self.win
        panel, first = self.open()[0], win._session
        self.dwi()
        self.open('dwi')
        second = win._session
        for back in (lambda: self.key(Qt.Key.Key_Escape), win._pointer_action.trigger, win._pan_action.trigger,
                     lambda: win._annotation_actions['roi'].trigger()):
            win._on_tab_changed(win._tab_index(first))
            self.tool('polygon')
            for p in ((10, 20), (10, 40), (30, 40)):
                self.mouse('Click', panel, *p)
            self.assertTrue(panel.is_outlining())
            win._on_tab_changed(win._tab_index(second))
            back()
            win._on_tab_changed(win._tab_index(first))
            self.assertFalse(panel.is_outlining())
            self.key(Qt.Key.Key_Return)
            self.mouse('Click', panel, 20, 50, Qt.MouseButton.RightButton)
            self.assertEqual(self.library.marks_of(self.uid), [])
            win._use_pointer()

    def test_what_is_being_moved_stays_where_it_was_when_the_tool_is_changed_in_another_tab(self):
        win = self.win
        panel, first = self.open()[0], win._session
        self.tool('roi')
        self.drag(panel, (10, 10), (20, 20), (30, 30))
        was, = self.library.marks_of(self.uid)
        self.dwi()
        self.open('dwi')
        second = win._session
        for back in (lambda: self.key(Qt.Key.Key_Escape), win._pan_action.trigger,
                     lambda: win._annotation_actions['measure'].trigger()):
            win._on_tab_changed(win._tab_index(first))
            win._use_pointer()
            self.mouse('Press', panel, 20, 20)
            self.mouse('Move', panel, 30, 40)
            self.assertEqual(panel._drawing['what'], 'move')
            win._on_tab_changed(win._tab_index(second))
            back()
            win._on_tab_changed(win._tab_index(first))
            self.assertIsNone(panel._drawing)
            self.mouse('Release', panel, 30, 40)
            self.assertEqual(self.library.marks_of(self.uid), [was])
            self.assertEqual(panel.annotations(), [was])

    def test_a_button_says_so_from_the_start(self):
        self.assertEqual(self.lit(), 'Pointer')
        self.dwi()
        self.assertEqual(len(self.open('dwi')), 1)          # one series: the layout stays as it is
        self.assertEqual(self.lit(), 'Pointer')
        self.win._close_all_sessions()
        self.assertEqual(self.lit(), 'Pointer')

    def test_esc_while_the_image_is_moved(self):
        """What is left of that drag is not for paging through the images."""
        for off in (lambda: self.key(Qt.Key.Key_Escape), lambda: self.key(Qt.Key.Key_P)):
            panel = self.open()[0]
            panel.show_frame(1)
            self.win._toggle_pan_mode()
            idx = panel.idx
            self.mouse('Press', panel, 10, 10)
            self.mouse('Move', panel, 14, 14)
            moved = panel._pan_offset_x, panel._pan_offset_y
            self.assertNotEqual(moved, (0, 0))
            off()
            self.assertEqual(self.lit(), 'Pointer')
            for row in (30, 50):
                self.mouse('Move', panel, row, 14)
            self.mouse('Release', panel, 50, 14)
            self.assertEqual((panel.idx, (panel._pan_offset_x, panel._pan_offset_y)), (idx, moved))
            self.drag(panel, (10, 10), (20, 10), (40, 10))      # the next one is
            self.assertNotEqual(panel.idx, idx)
            self.win.reset_image_offset()

    def test_nobody_draws_unseen(self):
        """The annotations were hidden (T) in a tab, or after the tool was chosen."""
        win = self.win
        self.dwi()
        self.open('dwi')
        hidden = win._session
        for _ in range(2):
            win.viewer_grid.toggle_tags_all()
        self.open('a')
        self.tool('roi')
        win._on_tab_changed(win._tab_index(hidden))
        panel = win.viewer_grid.panels[0]
        for n in (1, 2):
            self.assertFalse(panel.show_annotations)
            self.drag(panel, (10, 10 * n), (20, 10 * n + 6), (30, 10 * n + 12))
            self.assertTrue(all(p.show_annotations and not p.show_tags for p in win.viewer_grid.panels))
            self.assertEqual(len(panel.annotations()), n)
            while panel.show_annotations:
                win.viewer_grid.toggle_tags_all()
            win.viewer_grid.panels[0].set_overlay_visibility(False, False)

    def test_another_layout_while_an_area_is_chosen(self):
        win, failed = self.win, []
        self.open()
        win._change_layout('2x2')
        self.tool('roi')
        with mock.patch.object(sys, 'excepthook', lambda *what: failed.append(what)):
            for change in (lambda: win._change_layout('1x1'), lambda: win._change_layout('2x2'), win._toggle_panel_zoom):
                win.copy_area()
                self.assertEqual(len([s for s in win.viewer_grid.findChildren(dv._AreaSelector) if s.isVisible()]), 1)
                change()
                self.pump(0.05)
                self.assertEqual([s for s in win.viewer_grid.findChildren(dv._AreaSelector) if s.isVisible()], [])
                self.assertEqual(self.lit(), 'ROI')
                self.assertEqual([p._active for p in win.viewer_grid.panels],
                                 [p is win.viewer_grid.active_panel for p in win.viewer_grid.panels])
        self.key(Qt.Key.Key_Escape)
        self.assertEqual((self.lit(), failed), ('Pointer', []))

    def test_the_tool_stays_chosen_in_another_layout_or_tab(self):
        win = self.win
        self.open()
        self.dwi()
        win._annotation_actions['roi'].trigger()
        for change in (lambda: win._change_layout('2x2'), win._toggle_panel_zoom, win._toggle_panel_zoom,
                       lambda: self.open('dwi'), lambda: win._step_tab(-1)):
            change()
            self.assertEqual((self.lit(), win._annotation_tool), ('ROI', 'roi'))
        win._toggle_pan_mode()
        self.assertEqual((self.lit(), win._annotation_tool), ('Pan', 'none'))
        win._change_layout('3x3')
        self.assertEqual(self.lit(), 'Pan')
        win._annotation_actions['roi'].trigger()
        self.assertEqual((self.lit(), win._pan_mode), ('ROI', False))
        win._annotation_actions['roi'].trigger()                # its button a second time, as ever
        self.assertEqual(self.lit(), 'Pointer')

    def test_esc_belongs_to_the_library_there(self):
        win = self.win
        self.open()
        win._annotation_actions['roi'].trigger()
        win._show_library(True)
        self.assertFalse(win._pointer_action.isEnabled())
        win.library_page.search.setText('x')
        win.library_page.search.setFocus()
        self.key(Qt.Key.Key_Escape)
        self.assertEqual((win.library_page.search.text(), win._annotation_tool), ('', 'roi'))
        win._show_library(False)
        self.assertEqual(self.lit(), 'ROI')

    def test_esc_ends_first_the_choice_of_an_area(self):
        win = self.win
        self.open()
        for focus in (lambda: None, win.sidebar.lw.setFocus):
            win._annotation_actions['roi'].trigger()
            win.copy_area()
            focus()
            self.key(Qt.Key.Key_Escape)
            self.assertEqual([s for s in win.viewer_grid.findChildren(dv._AreaSelector) if s.isVisible()], [])
            self.assertEqual((self.lit(), self.said()), ('ROI', dv.tr('status_area_cancel')))
            self.key(Qt.Key.Key_Escape)
            self.assertEqual(self.lit(), 'Pointer')

    def test_outlines_traced(self):
        panel = self.open()[0]
        self.tool('polygon')
        path = [(10, c) for c in range(20, 40, 2)] + [(r, 40) for r in range(10, 30, 2)] + [
            (30, c) for c in range(40, 20, -2)] + [(r, 20) for r in range(30, 11, -2)]
        self.drag(panel, *path)
        self.assertFalse(panel.is_outlining())
        mark, = panel.annotations()
        self.assertGreater(len(mark['points']), 30)
        self.assertAlmostEqual(mark['value']['area'], 400 * 0.64, delta=8)
        # partly traced, partly by clicks
        self.mouse('Click', panel, 40, 10)
        self.drag(panel, *((40, c) for c in range(20, 50, 2)))
        self.assertTrue(panel.is_outlining())
        self.mouse('DClick', panel, 58, 30)
        self.assertGreater(len(panel.annotations()[-1]['points']), 10)

    def test_the_picture_stands_still_while_something_is_drawn(self):
        panel = self.open()[0]
        idx = panel.idx
        self.tool('polygon')
        self.mouse('Click', panel, 10, 20)
        self.mouse('Click', panel, 10, 40)
        for key in (Qt.Key.Key_Down, Qt.Key.Key_PageDown):
            self.key(key)
            panel._handle_wheel(-120, Qt.KeyboardModifier.NoModifier)
        self.assertEqual(panel.idx, idx)
        self.key(Qt.Key.Key_Escape)
        self.key(Qt.Key.Key_Down)
        self.assertEqual(panel.idx, idx + 1)

    def test_what_is_being_drawn_does_not_get_on_another_image(self):
        """The group moves on, or a clip plays: no wheel or key in this panel is needed."""
        panel = self.open()[0]
        here = panel.idx
        closers = (lambda: self.key(Qt.Key.Key_Return),
                   lambda: self.mouse('Click', panel, 20, 50, Qt.MouseButton.RightButton),
                   lambda: self.mouse('DClick', panel, 30, 20))
        for close in closers:
            self.tool('polygon')
            for p in ((10, 20), (10, 40), (30, 40)):
                self.mouse('Click', panel, *p)
            panel._render()                         # W/L, for instance
            self.assertTrue(panel.is_outlining())
            panel.sync_scroll_delta(1)
            self.assertEqual((panel.idx, panel.is_outlining()), (here + 1, False))
            close()
            self.key(Qt.Key.Key_Escape)
            self.tool('none')
            self.assertEqual(self.library.marks_of(self.uid), [])
            panel._handle_wheel(120, Qt.KeyboardModifier.NoModifier)            # it is not stuck
            self.assertEqual(panel.idx, here)
        # something new, and something that is moved
        self.tool('measure')
        self.mouse('Press', panel, 10, 10)
        self.mouse('Move', panel, 30, 30)
        panel.sync_scroll_delta(1)
        self.mouse('Move', panel, 40, 40)
        self.mouse('Release', panel, 40, 40)
        self.assertEqual(self.library.marks_of(self.uid), [])
        panel.show_frame(here)
        self.drag(panel, (10, 10), (20, 20), (30, 30))
        self.tool('roi')
        self.drag(panel, (30, 20), (40, 30), (50, 50))
        self.tool('none')
        before = self.library.marks_of(self.uid)
        self.assertEqual(len(before), 2)
        for grab in ((20, 20), (40, 20)):
            self.mouse('Press', panel, *grab)
            self.mouse('Move', panel, grab[0] + 4, grab[1] + 4)
            self.assertIsNotNone(panel._drawing)
            panel.sync_scroll_delta(1)
            self.mouse('Release', panel, grab[0] + 8, grab[1] + 8)
            self.assertIsNone(panel._drawing)
            panel.show_frame(here)
            self.assertEqual(self.library.marks_of(self.uid), before)

    def test_a_distance_across_regions_with_other_scales(self):
        """An inset with a picture of its own: which way a line goes there makes no difference."""
        inset = region(100, 0, 140, 30, 0.01, 0.01)
        for low in (False, True):
            folder = 'us%d' % low
            uid = generate_uid()
            write_us(os.path.join(self.data, folder, '1.dcm'), study_uid=uid,
                     regions=[region(0, 0, 159, 119, 0.05, 0.05, low_priority=low), inset])
            panel = self.open(folder)[0]
            for tool, a, b, unit in (
                    ('measure', (10, 120), (110, 30), 'px'), ('measure', (110, 30), (10, 120), 'px'),
                    ('measure', (10, 120), (110, 150), 'px'), ('measure', (110, 150), (10, 120), 'px'),
                    ('measure', (50, 20), (100, 90), 'mm'), ('measure', (100, 20), (50, 90), 'mm'),
                    ('roi', (100, 20), (20, 120), 'px2'), ('roi', (20, 120), (100, 20), 'px2'),
                    ('roi', (20, 20), (100, 120), 'px2'), ('roi', (40, 20), (100, 120), 'mm2')):
                self.tool(tool)
                self.drag(panel, a, ((a[0] + b[0]) / 2, (a[1] + b[1]) / 2), b)
                self.tool('none')
                m, = self.library.marks_of(uid)
                self.assertEqual(m['value'].get('area_unit') or m['value']['unit'], unit, (low, a, b))
                self.assertIn(unit, panel._label_of(m)[1][0])
                panel.delete_last_annotation()

    def test_a_region_as_thin_as_a_line(self):
        """The two ends of the mouse can be in one row or column: it still has pixels in it."""
        uid = generate_uid()
        write_us(os.path.join(self.data, 'thin', '1.dcm'), study_uid=uid, regions=[
            region(0, 0, 159, 119, 0.05, 0.05, low_priority=True), region(40, 40, 49, 49, 0.01, 0.01)])
        panel = self.open('thin')[0]
        for a, b, unit in (((45.5, 39.75), (45.5, 90), 'px2'), ((45.5, 10), (45.5, 90), 'px2'), ((10, 45.5), (90, 45.5), 'px2'),
                           ((45.5, 10), (45.51, 90), 'px2'), ((60.5, 10), (60.5, 90), 'mm2'), ((10, 60.5), (90, 60.5), 'mm2'),
                           ((45.5, 41), (45.5, 48), 'mm2')):
            for ends in ((a, b), (b, a)):
                with self.subTest(ends):
                    self.assertEqual(panel._new_mark('roi', ends)['value']['area_unit'], unit)
        self.tool('roi')
        for a, b, unit in (((45, 10), (45, 120), 'px2'), ((90, 30), (90, 120), 'mm2')):
            # With the mouse, in one row of the screen that is not between two of the image.
            p, q = (QPointF(self.at(panel, *at)) for at in (a, b))
            p.setY(p.y() + 0.5)
            q.setY(p.y())
            for kind, place in ((QEvent.Type.MouseButtonPress, p), (QEvent.Type.MouseMove, (p + q) / 2),
                                (QEvent.Type.MouseMove, q), (QEvent.Type.MouseButtonRelease, q)):
                self.app.sendEvent(panel, QMouseEvent(
                    kind, place, panel.mapToGlobal(place), Qt.MouseButton.NoButton if kind == QEvent.Type.MouseMove else LEFT,
                    Qt.MouseButton.NoButton if kind == QEvent.Type.MouseButtonRelease else LEFT,
                    Qt.KeyboardModifier.NoModifier))
            mark = max(self.library.marks_of(uid), key=lambda m: m['id'])
            self.assertEqual(mark['points'][0][0], mark['points'][1][0])
            self.assertEqual(mark['value']['area_unit'], unit)
            self.assertIn(unit, panel._label_of(mark)[1][0])

    def test_the_ends_are_where_the_mouse_is_between_two_steps(self):
        """At 200 % the mouse has two places in every step, and a step is several pixels of a
        large image.  The box with the values is moved by whole steps, as it is painted."""
        panel = self.open()[0]

        def mouse(kind, place, button=LEFT, buttons=LEFT):
            self.app.sendEvent(panel, QMouseEvent(kind, place, panel.mapToGlobal(place), button, buttons,
                                                  Qt.KeyboardModifier.NoModifier))

        image = lambda p: list(panel._screen_to_image(p.x(), p.y()))                       # noqa: E731

        def drag(a, b):
            mouse(QEvent.Type.MouseButtonPress, a)
            mouse(QEvent.Type.MouseMove, (a + b) / 2, Qt.MouseButton.NoButton)
            if panel._drawing['what'] == 'new':
                for x, y in zip(panel._drawing['mark']['points'][1], image((a + b) / 2)):
                    self.assertAlmostEqual(x, y, delta=0.001)
            mouse(QEvent.Type.MouseMove, b, Qt.MouseButton.NoButton)
            mouse(QEvent.Type.MouseButtonRelease, b, buttons=Qt.MouseButton.NoButton)
        a = QPointF(self.at(panel, 10, 10)) + QPointF(0.5, 0.5)
        b = QPointF(self.at(panel, 30, 30)) + QPointF(0.5, 0)
        self.tool('measure')
        drag(a, b)
        self.tool('none')
        mark, = panel.annotations()
        for got, wanted in zip(mark['points'], (image(a), image(b))):
            for x, y in zip(got, wanted):
                self.assertAlmostEqual(x, y, delta=0.006)                   # (kept to 1/100)
        middle = (a + b) / 2
        drag(middle, middle + QPointF(4.5, 0))
        moved, = panel.annotations()
        self.assertAlmostEqual(moved['points'][0][1], image(a + QPointF(4.5, 0))[1], delta=0.011)
        box = panel._label_of(moved)[2]
        inside = QPointF(box.center()) + QPointF(0.5, 0.5)
        drag(inside, inside + QPointF(20.25, 10.25))
        self.assertEqual(panel._label_of(panel.annotations()[0])[2], box.translated(20, 10))
        self.assertEqual(panel.annotations()[0]['points'], moved['points'])

    def test_quick_clicks(self):
        """A second measurement begun near the end of the first at once is a
        double click to the window system."""
        panels = self.open()
        layout = self.win.viewer_grid._mode
        self.tool('measure')
        self.drag(panels[0], (10, 10), (20, 20), (30, 30))
        win, place = self.win.windowHandle(), panels[0].mapTo(self.win, self.at(panels[0], 32, 32))
        QTest.mouseDClick(win, LEFT, Qt.KeyboardModifier.NoModifier, place)
        self.app.processEvents()
        self.assertEqual(self.win.viewer_grid._mode, layout)
        self.assertEqual(len(panels[0].annotations()), 1)
        self.tool('none')
        QTest.mouseDClick(win, LEFT, Qt.KeyboardModifier.NoModifier, place)
        self.app.processEvents()
        self.assertEqual(self.win.viewer_grid._mode, '1x1')

    def test_what_was_taken_back_is_where_it_was(self):
        """Delete takes the last one that was drawn, not the last that came back."""
        panel = self.open()[0]
        for tool, row in (('measure', 10), ('arrow', 30), ('measure', 50)):
            self.tool(tool)
            self.drag(panel, (row, 10), (row, 20), (row, 30))
        self.tool('none')
        first, arrow, last = panel.annotations()
        panel.delete_annotation(first)
        self.key(Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        ids = lambda: [m['id'] for m in panel.annotations()]                            # noqa: E731
        self.assertEqual(ids(), [m['id'] for m in (first, arrow, last)])
        self.key(Qt.Key.Key_Delete)
        self.assertEqual(ids(), [first['id'], arrow['id']])

    def test_the_first_click_in_another_panel_draws(self):
        for n in (3, 4):
            write_study(os.path.join(self.data, 'a', str(n)), study_uid=self.uid, series=((n, 'More', 2),))
        panels = self.open()
        self.assertEqual(len(panels), 4)
        for tool in ('measure', 'roi', 'arrow', 'polygon'):
            self.tool(tool)
            for overlap in (0, 60):
                self.win.viewer_grid.set_image_offset(overlap, overlap)
                self.pump(0.02)
                had = [len(p.annotations()) for p in panels]
                for n, k in enumerate((0, 1, 2, 3, 1, 0, 3, 2)):
                    r = 22 + 14 * (n > 3)                       # not where there is something already
                    self.drag(panels[k], *((r, c) for c in range(22, 38, 2)), (r + 3, 36), (r + 7, 30))
                    if tool == 'measure':
                        self.near(panels[k].annotations()[-1]['points'], [(r, 22), (r + 7, 30)])
                self.assertEqual([len(p.annotations()) - n for p, n in zip(panels, had)], [2] * 4, (tool, overlap))
                with mock.patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Yes):
                    self.win._clear_all_annotations()

    def test_an_image_under_the_edge_of_another_panel(self):
        """Pushed together (P), the empty edge of one panel lies over the image of the next: it gets the mouse."""
        for n in (3, 4):
            write_study(os.path.join(self.data, 'a', str(n)), study_uid=self.uid, series=((n, 'More', 2),))
        panel, over = self.open()[:2]
        grid = self.win.viewer_grid
        grid.set_image_offset(-300, -300)
        self.pump(0.02)

        def covered(row, col):
            place = panel.mapTo(grid, self.at(panel, row, col))
            return grid.childAt(place) is over and grid._panel_at_global(place.x(), place.y()) is panel
        row = next(r for r in range(30, 62) if covered(r, 59) and covered(r, 53))
        self.tool('measure')
        self.drag(panel, (row, 53), (row, 56), (row, 59))
        self.assertEqual(over.annotations(), [])
        mark, = panel.annotations()
        self.near(mark['points'], [(row, 53), (row, 59)])

    def test_moving_and_taking_it_back(self):
        panel = self.open()[0]
        self.tool('measure')
        self.drag(panel, (10, 10), (20, 20), (30, 30))
        self.tool('roi')
        self.drag(panel, (40, 20), (45, 30), (54, 40))
        self.tool('none')
        line, disc = panel.annotations()
        self.drag(panel, (20, 20), (22, 24), (25, 30))
        self.near(panel.annotations()[0]['points'], [(15, 20), (35, 40)])
        self.assertAlmostEqual(panel.annotations()[0]['value']['length'], line['value']['length'], delta=0.02)
        self.drag(panel, (47, 30), (45, 25), (27, 30))
        self.assertNotEqual(panel.annotations()[1]['value'], disc['value'])
        # its box
        box = panel._label_of(panel.annotations()[1])[2]
        r, c = panel._screen_to_image(box.center().x(), box.center().y())
        self.drag(panel, (r, c), (r - 2, c - 4), (r - 5, c - 8))
        moved = panel._label_of(panel.annotations()[1])[2]
        self.assertLess(moved.x() - box.x(), -30)           # (to the left: without fonts it is as wide as it gets)
        kept = self.library.marks_of(self.uid)
        self.assertEqual(kept, sorted(panel.annotations(), key=lambda m: m['id']))
        for n in range(3):
            self.key(Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        strip = lambda m: {k: v for k, v in m.items() if k != 'changed'}                # noqa: E731
        self.assertEqual([strip(m) for m in panel.annotations()], [strip(line), strip(disc)])
        self.assertEqual([strip(m) for m in self.library.marks_of(self.uid)], [strip(line), strip(disc)])
        for n in range(2):
            self.key(Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual((panel.annotations(), self.library.marks_of(self.uid)), ([], []))
        self.key(Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(self.said(), dv.tr('mark_no_undo'))

    def test_undo_is_about_the_study_that_is_shown(self):
        write_study(os.path.join(self.data, 'b'), series=((7, 'T2', 3),))
        first = self.open()[0]
        self.tool('arrow')
        self.drag(first, (10, 10), (20, 20), (30, 30))
        other = self.open('b')[0]
        other.show_frame(2)
        self.drag(other, (10, 10), (20, 20), (30, 30))
        other.show_frame(0)
        self.win._undo_annotation()
        self.assertIn('Series #7, Img 3 / 3', self.said())
        other.show_frame(2)
        self.assertEqual((other.annotations(), len(first.annotations())), ([], 1))
        self.win._undo_annotation()                                # nothing more in this tab
        self.assertEqual((self.said(), len(first.annotations())), (dv.tr('mark_no_undo'), 1))
        self.win._activate_session(self.win._sessions[0])
        self.win._undo_annotation()
        self.assertEqual(first.annotations(), [])

    def test_a_region_cannot_be_moved_off_the_image(self):
        panel = self.open()[0]
        self.tool('polygon')
        for p in ((40, 40), (40, 46), (46, 46)):
            self.mouse('Click', panel, *p)
        self.key(Qt.Key.Key_Return)
        self.tool('none')
        mark, = panel.annotations()
        with mock.patch.object(panel, '_screen_to_image', side_effect=[(40, 43), (100, 100), (100, 100)]):
            panel._annotation_press(QPointF(self.at(panel, 40, 43)))
            panel._annotation_release(QPointF(0, 0))
        self.assertEqual(panel.annotations(), [mark])

    def test_deleting(self):
        panel = self.open()[0]
        for tool in ('measure', 'arrow'):
            self.tool(tool)
            row = 10 if tool == 'measure' else 50
            self.drag(panel, (row, 10), (row + 2, 20), (row + 4, 30))
        self.tool('none')
        panel.setFocus()
        self.key(Qt.Key.Key_Delete)                             # the last
        self.assertEqual([m['type'] for m in panel.annotations()], ['measure'])
        self.assertEqual(self.said(), dv.tr('mark_deleted'))
        self.key(Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(len(panel.annotations()), 2)
        line = panel.annotations()[0]
        with mock.patch.object(dv.QMenu, 'exec', lambda menu, *_a: next(
                a for a in menu.actions() if a.text() == '지우기')):
            self.mouse('Press', panel, 12, 20, Qt.MouseButton.RightButton)
            self.mouse('Release', panel, 12, 20, Qt.MouseButton.RightButton)
        self.assertEqual([m['type'] for m in panel.annotations()], ['arrow'])
        self.assertNotIn(line['id'], [m['id'] for m in self.library.marks_of(self.uid)])

    def test_clearing(self):
        first, second = self.open()[:2]
        self.tool('measure')
        for panel in (first, second):
            self.drag(panel, (10, 10), (20, 20), (30, 30))
        first._navigate_slice(1)
        self.drag(first, (10, 10), (20, 20), (30, 30))
        self.win.viewer_grid._activate(first)
        self.key(Qt.Key.Key_K)
        self.tool('none')

        def clear(whole, answer):
            with mock.patch.object(QMessageBox, 'question', return_value=answer) as ask:
                (self.win._clear_all_annotations if whole else self.win._clear_active_annotations)()
            return ask.call_count
        yes, cancel = QMessageBox.StandardButton.Yes, QMessageBox.StandardButton.Cancel
        self.assertEqual(clear(False, cancel), 1)
        self.assertEqual(self.library.mark_counts()[self.uid], (3, 3, 1))
        self.assertEqual(clear(False, yes), 1)                   # the series in the active panel
        self.assertEqual(self.library.mark_counts()[self.uid], (1, 1, 1))
        self.win._undo_annotation()                                  # in one go
        self.assertEqual(self.library.mark_counts()[self.uid], (3, 3, 1))
        self.assertEqual(clear(True, yes), 1)
        self.assertEqual(self.library.mark_counts()[self.uid], (0, 0, 1))
        self.assertEqual(clear(True, yes), 0)
        self.assertEqual(self.said(), dv.tr('mark_none'))
        self.assertIsNotNone(first.key_mark())

    def test_hidden_and_shown(self):
        panel = self.open()[0]
        plain = panel.grab().toImage()
        self.tool('measure')
        self.drag(panel, (10, 10), (20, 20), (30, 30))
        self.tool('none')
        drawn = panel.grab().toImage()
        self.assertNotEqual(drawn, plain)
        panel.set_overlay_visibility(True, False)
        self.assertEqual(panel.grab().toImage(), plain)
        self.assertIsNone(panel._annotation_at(QPointF(self.at(panel, 20, 20))))
        self.assertFalse(panel.delete_last_annotation())             # not what cannot be seen
        self.tool('measure')                                          # to draw, they are shown
        self.assertEqual(panel.grab().toImage(), drawn)


    def test_the_box_with_the_values_is_not_cut_off(self):
        panel = self.open()[0]
        for zoom in (1.0, 2.0):
            panel.zoom = zoom
            panel._make_display()
            room = panel.letterbox()
            self.assertGreater(panel.height(), room.height())
            for x in (room.left() - 50, room.center().x(), room.right() - 5, room.right() + 90):
                for y in (room.top() - 90, room.center().y(), room.bottom() + 90):
                    for label in (None, [60, 40]):
                        rect = panel._annotation_label_rect(x, y, ['-1.2 HU'], label)
                        self.assertTrue(room.contains(rect), (rect, room))


class Shared(Case):
    def test_the_same_image_elsewhere(self):
        first, second = self.open()[:2]
        second.load_series(first.series, start_idx=first.idx)
        self.tool('measure')
        self.drag(first, (10, 10), (20, 20), (30, 30))
        self.assertEqual(second.annotations(), first.annotations())
        self.drag(second, (40, 10), (40, 20), (40, 30))
        self.assertEqual(len(first.annotations()), 2)
        # a copy of the study in another folder, in another tab
        shutil.copytree(os.path.join(self.data, 'a'), os.path.join(self.data, 'copy'))
        other = self.open('copy')[0]
        self.assertEqual(len(self.win._sessions), 2)
        self.assertEqual(other.annotations(), first.annotations())
        other.delete_last_annotation()
        self.assertEqual(len(first.annotations()), 1)

    def other_patient(self, folder, change):
        """The study once more, change(header) made to each of its files."""
        shutil.copytree(os.path.join(self.data, 'a'), os.path.join(self.data, folder))
        for path in Path(self.data, folder).rglob('*.dcm'):
            ds = pydicom.dcmread(path)
            change(ds)
            ds.save_as(path)

    def test_images_of_two_patients_with_the_same_uids(self):
        """As programs that de-identify may leave them."""
        uid = generate_uid()

        def someone_else(ds):
            ds.StudyInstanceUID, ds.PatientName, ds.PatientID = uid, 'LEE^OTHER', '999'
        self.other_patient('b', someone_else)
        first = self.open()[0]
        self.win._toggle_key_image()
        self.tool('measure')
        self.drag(first, (10, 10), (20, 20), (30, 30))
        tab = self.win._session
        second = self.open('b')[0]
        self.assertEqual(hvm.image_of(second.series[second.idx]), hvm.image_of(first.series[first.idx]))
        self.assertEqual((second.annotations(), second.key_mark()), ([], None))
        self.assertEqual(self.win.marks.key_images(self.win._session.images()), [])
        # each has its own: making, undoing and clearing here is not about the other
        self.win._toggle_key_image()
        self.drag(second, (40, 10), (40, 20), (40, 30))
        self.tool('none')
        self.assertEqual((len(second.annotations()), len(first.annotations())), (1, 1))
        self.assertIsNotNone(first.key_mark())
        self.assertEqual(self.library.mark_counts(), {self.uid: (1, 1, 1), uid: (1, 1, 1)})
        rows = []
        with mock.patch.object(self.win.library_page, 'measured_parts', lambda parts: rows.extend(parts[0][1])):
            self.win._save_measurements()
        self.assertEqual([(m['study'], str(ds.PatientID)) for m, (ds,) in rows], [(uid, '999')])
        for _ in range(2):
            self.key(Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        self.key(Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)             # nothing left to undo here
        self.assertEqual(self.said(), dv.tr('mark_no_undo'))
        self.win._clear_all_annotations()
        self.assertEqual(self.library.mark_counts(), {self.uid: (1, 1, 1)})
        # and so it is when both are opened again
        for session in (self.win._session, tab):
            self.win._close_session(session)
        second, first = self.open('b')[0], self.open()[0]
        self.assertEqual((len(second.annotations()), len(first.annotations())), (0, 1))
        self.assertTrue(second.key_mark() is None and first.key_mark() is not None)

    def test_a_folder_with_two_patients_with_the_same_uids(self):
        """They were one series, with the images of both in turn."""
        write_twins(os.path.join(self.data, 'x', '1'), os.path.join(self.data, 'x', '2'))
        panels = self.open('x')
        self.assertEqual([len(pairs) for _label, pairs in self.win._series_list], [3, 3])
        self.assertEqual(sorted({str(ds.PatientName) for _path, ds in pairs} for _label, pairs in
                                self.win._series_list), [{'ONE'}, {'TWO'}])
        self.tool('measure')
        self.drag(panels[0], (10, 10), (20, 20), (30, 30))
        self.assertEqual([len(p.annotations()) for p in panels[:2]], [1, 0])

    def test_images_of_a_study_that_all_have_the_same_uid(self):
        """What was drawn on one of them was on all."""
        uid, sop = generate_uid(), generate_uid()
        for k in range(1, 5):
            write_file(os.path.join(self.data, 'x', f'{k}.dcm'), study_uid=uid, series_uid='1.2.3', sop_uid=sop,
                       instance_number=k)
        shutil.copy(os.path.join(self.data, 'x', '2.dcm'), os.path.join(self.data, 'x', '2 again.dcm'))
        panel = self.open('x')[0]

        def on_each():
            out = []
            for k in range(len(panel.series)):
                panel.show_frame(k)
                out.append((len(panel.annotations()), panel.key_mark() is not None))
            return out
        panel.show_frame(1)
        self.assertEqual(panel.series[1][1].InstanceNumber, 2)
        self.tool('measure')
        self.drag(panel, (10, 10), (20, 20), (30, 30))
        self.tool('none')
        self.win._toggle_key_image()
        wanted = [(0, False), (1, True), (1, True), (0, False), (0, False)]       # (2 is there twice)
        now = on_each()
        del now[2]                          # (found when it is opened, as with files without a UID)
        self.assertEqual(now, wanted[:2] + wanted[3:])
        self.assertEqual(self.library.mark_counts(), {uid: (1, 1, 1)})
        self.win._close_session(self.win._session)
        panel = self.open('x')[0]
        self.assertEqual(on_each(), wanted)
        self.key(Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)               # as in any study
        self.key(Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(on_each(), [(0, False)] * 5)

    def test_a_study_the_library_has_another_uid_for_now(self):
        """The library makes one up for a study that has none.  When that is another one
        some day, what was drawn is still on the images."""
        for folder, names in (('bare', ('StudyInstanceUID', 'SeriesInstanceUID', 'SOPInstanceUID')),
                              ('nostudy', ('StudyInstanceUID',))):
            self.other_patient(folder, lambda ds: [ds.pop(n) for n in names])
            panel = self.open(folder)[0]
            self.tool('measure')
            self.drag(panel, (10, 10), (20, 20), (30, 30))
            self.tool('none')
            self.win._toggle_key_image()
            now = panel.annotations() + [panel.key_mark()]
            self.library.put_marks([{**m, 'study': 'x2-study-gone', 'changed': hvm.stamp(m)} for m in now])
            self.win._close_session(self.win._session)
            panel = self.open(folder)[0]
            self.assertEqual([m['study'] for m in panel.annotations() + [panel.key_mark()]], ['x2-study-gone'] * 2)
            # a study that has a UID is another one, though its images have the same
            if folder == 'nostudy':
                self.assertEqual(self.open()[0].annotations(), [])

    def test_what_comes_in_from_another_pc_is_on_the_images_that_are_open(self):
        page = self.win.library_page
        page.add_folders([self.data])
        self.pump_until(lambda: not page.scanner.busy())
        rid, _problem = page.new_collection('HCC', os.path.join(self.tmp, 'home'))
        page.add_to_collection([self.uid], rid)
        self.pump_until(lambda: not (page.copier.busy() or page.scanner.busy()))
        self.pump(0.1)
        panel = self.open()[0]
        self.tool('arrow')
        self.drag(panel, (10, 10), (20, 20), (30, 30))
        page._finish_sync(10)
        folder = page._roots[rid]['path']
        path = os.path.join(folder, 'annotations', hvm.file_name(self.uid))
        self.assertEqual(hvm.load(path), (self.uid, panel.annotations()))
        mine, = panel.annotations()
        theirs = hvm.new('text', self.uid, *hvm.image_of(panel.series[panel.idx]), points=[[5, 5]], text='from there')
        hvm.save(folder, self.uid, [theirs, hvm.deleted(mine)])
        page.rescan([rid])
        self.pump_until(lambda: panel.annotations() == [theirs])
        # its row in the list says so as well
        row = page.model.rows[page.model.row_of(self.uid)]
        self.assertEqual(row['marks'], (1, 0, 0))

    def test_frames_of_a_clip(self):
        path = os.path.join(self.data, 'us', 'clip.dcm')
        write_us(path, frames=5)
        panel = self.open('us')[0]
        panel._navigate_slice(2)
        self.tool('measure')
        self.drag(panel, (30, 30), (40, 40), (60, 90))
        mark, = panel.annotations()
        self.assertEqual((mark['frame'], mark['value']['unit']), (panel._get_ds().frame + 1, 'px'))
        self.win._toggle_key_image()
        self.win._close_session(self.win._session)
        panel = self.open('us')[0]
        seen = {}
        for k in range(5):
            seen[panel._get_ds().frame + 1] = len(panel.annotations()), panel.key_mark() is not None
            panel.show_frame((panel.idx + 1) % 5)
        self.assertEqual(seen, {n: (int(n == mark['frame']), n == mark['frame']) for n in range(1, 6)})
        # a click on something while the clip plays is about one frame of it
        panel.player.start()
        self.assertTrue(panel.player.on)
        self.drag(panel, (10, 10), (15, 15), (20, 20))
        self.assertFalse(panel.player.on)

    def test_files_without_uids(self):
        folder = os.path.join(self.data, 'bare')
        write_study(folder, series=((1, 'S', 3),))
        for path in Path(folder).rglob('*.dcm'):
            ds = pydicom.dcmread(path)
            for name in ('StudyInstanceUID', 'SeriesInstanceUID', 'SOPInstanceUID'):
                del ds[name]
            ds.save_as(path)
        panel = self.open('bare')[0]
        panel._navigate_slice(1)
        self.tool('measure')
        self.drag(panel, (10, 10), (20, 20), (30, 30))
        mark, = panel.annotations()
        self.assertTrue(mark['image'].startswith('x-'))
        self.win._close_session(self.win._session)
        panel = self.open('bare')[0]
        self.assertEqual(panel.annotations(), [])
        panel._navigate_slice(1)
        self.assertEqual(panel.annotations(), [mark])
        # opened by its path the study has no name; the library has one for it
        self.assertEqual(mark['study'], '')
        self.win._close_session(self.win._session)
        page = self.win.library_page
        page.add_folders([folder])
        self.pump_until(lambda: not page.scanner.busy() and self.library.studies())
        uid = self.library.studies()[0]['study_uid']
        self.assertEqual(self.library.mark_counts(uid), {})
        page.reload()
        page._select_all()
        page.open_selected()
        self.pump(0.05)
        self.assertEqual(self.library.mark_counts(uid), {uid: (1, 1, 0)})
        now, = self.library.marks_of(uid)
        self.assertEqual({**now, 'study': '', 'changed': 0}, {**mark, 'changed': 0})
        panel = self.win.viewer_grid.panels[0]
        panel._navigate_slice(1)
        self.assertEqual(panel.annotations(), [now])
        # and so it has when the same folder is opened by its path once more
        self.win._close_session(self.win._session)
        panel = self.open('bare')[0]
        self.drag(panel, (10, 10), (20, 20), (30, 30))
        self.assertEqual(self.library.mark_counts(uid), {uid: (2, 2, 0)})
        self.assertEqual(panel.annotations()[0]['study'], uid)

    def test_another_file_in_the_place_of_one_without_uids(self):
        """While the program is open: what was drawn on the one is not on the other."""
        folder = os.path.join(self.data, 'bare')
        path = os.path.join(folder, '1.dcm')

        def write(patient, number):
            write_file(path, study_uid='1.2', series_uid='1.3', instance_number=number, patient_name=patient)
            ds = pydicom.dcmread(path)
            for name in ('StudyInstanceUID', 'SeriesInstanceUID', 'SOPInstanceUID'):
                del ds[name]
            ds.save_as(path)
            return Path(path).read_bytes()
        first = write('HONG', 1)
        panel = self.open('bare')[0]
        self.tool('measure')
        self.drag(panel, (10, 10), (20, 20), (30, 30))
        mark, = panel.annotations()
        self.win._close_session(self.win._session)
        write('KIM', 7)
        self.assertEqual(self.open('bare')[0].annotations(), [])
        self.win._close_session(self.win._session)
        Path(path).write_bytes(first)
        self.assertEqual(self.open('bare')[0].annotations(), [mark])

    def test_files_without_uids_are_looked_at_several_at_a_time(self):
        """The window waits for them, and on a network drive each takes its time."""
        folder = os.path.join(self.data, 'bare')
        paths = [os.path.join(folder, f'{k}.dcm') for k in range(16)]
        for k, path in enumerate(paths):
            write_file(path, study_uid='1.2', series_uid='1.3', instance_number=k)
        marks, real, at_once, most, lock = dv._Marks(lambda: None, lambda image: ''), hvm.content_id, [0], [0], Lock()

        def slow(path):
            with lock:
                at_once[0] += 1
                most[0] = max(most[0], at_once[0])
            time.sleep(0.02)
            with lock:
                at_once[0] -= 1
            return real(path)
        images = [(path, pydicom.Dataset()) for path in paths]
        images += [images[0], (os.path.join(folder, 'gone.dcm'), pydicom.Dataset())]
        asked_for = [path for path, _ds in images]
        with mock.patch.object(hvm, 'content_id', side_effect=slow) as asked:
            marks._read_ids(asked_for)
            self.assertEqual({path: uid for path, (uid, _there) in marks._ids.items()},
                             {path: real(path) for path in paths})
            marks._read_ids(asked_for[:-1])                    # known by now
            self.assertEqual(asked.call_count, 16)
        self.assertGreater(most[0], 3)
        with mock.patch.object(self.library, 'marks_by_content', lambda: True), \
                mock.patch.object(self.win.marks, '_read_ids') as read:
            self.win.marks.load(images)
            read.assert_called_once()

    def test_a_region_is_on_an_image_once(self):
        """The panels of a group can show the same images."""
        self.dwi()
        for folder, there, images in (('a', 0, 1), ('dwi', 0, 2), ('dwi', 3, 2)):       # (3: of the other b-value)
            with self.subTest(folder, there=there):
                self.open(folder)
                self.win._change_layout('1x2')
                self.pump(0.05)
                first, second = self.win.viewer_grid.panels[:2]
                self.win.viewer_grid._activate(second)
                second.load_series(first.series)
                first.show_frame(0)
                second.show_frame(there)
                first.sync_manager.ctrl_clear()
                for panel in (first, second):
                    first.sync_manager.ctrl_add(panel)
                self.assertTrue(first.sync_manager.is_active)
                for tool, points in (('roi', ((10, 10), (20, 20), (30, 30))), ('polygon', ((10, 20), (10, 40), (30, 40), (30, 20)))):
                    self.tool(tool)
                    self.drag(first, *points)
                    marks = self.library.marks_of(self.uid)
                    self.assertEqual(len(marks), images)
                    self.assertEqual(len({m['image'] for m in marks}), images)
                    self.assertIn(hvm.image_of(first.series[first.idx])[0], {m['image'] for m in marks})
                    self.key(Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
                    self.assertEqual(self.library.marks_of(self.uid), [])

    def test_a_region_on_all_b_values_and_in_the_group(self):
        folder = self.dwi()
        # another series with half the pixel size
        fine = generate_uid()
        for k in range(1, 4):
            path = os.path.join(folder, f'fine-{k}.dcm')
            write_file(path, study_uid=self.uid, series_uid=fine, modality='MR', series_number=6,
                       instance_number=k, size=128)
            ds = pydicom.dcmread(path)
            ds.PixelSpacing = [0.4, 0.4]
            ds.ImagePositionPatient = [-0.2, -0.2, k * 3.0]        # the corners of both are in the same place
            ds.save_as(path)
        dwi, other = self.open('dwi')[:2]
        self.assertIsNotNone(dwi.dwi_info)
        for panel in (dwi, other):
            dwi.sync_manager.ctrl_add(panel)
        self.assertTrue(dwi.sync_manager.is_active)
        self.tool('polygon')
        for p in ((10, 20), (10, 40), (30, 40), (30, 20)):
            self.mouse('Click', dwi, *p)
        self.key(Qt.Key.Key_Return)
        marks = self.library.marks_of(self.uid)
        self.assertEqual(len(marks), 3)                       # both b-values, and the other series
        self.assertEqual(len({m['image'] for m in marks}), 3)
        self.near(other.annotations()[0]['points'], [(20, 40), (20, 80), (60, 80), (60, 40)])
        for m in marks:
            self.assertAlmostEqual(m['value']['area'], 256, delta=2)
        self.key(Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)      # one step
        self.assertEqual(self.library.marks_of(self.uid), [])

    def test_a_region_does_not_go_to_another_study_of_the_group(self):
        """Panels that page together may show several patients, or two studies of one: a place in
        the one is no place in the other."""
        def study(folder, series=('one', 'two'), study_uid=None, **who):
            uid = study_uid or generate_uid()
            for n, name in enumerate(series, 1):
                of = generate_uid()
                for k in range(1, 4):
                    path = os.path.join(self.data, 'mix', folder, f'{name}-{k}.dcm')
                    write_file(path, study_uid=uid, series_uid=of, modality='MR', series_number=n,
                               series_description=f'{folder} {name}', instance_number=k, **who)
                    ds = pydicom.dcmread(path)
                    ds.ImagePositionPatient = [0, 0, k * 3.0]
                    ds.save_as(path)
            return uid
        x1 = study('x1', patient_name='KIM^A', patient_id='X1')
        x2 = study('x2', patient_name='LEE^B', patient_id='X2')
        later = study('x1b', patient_name='KIM^A', patient_id='X1')
        study('x3', study_uid=x1, patient_name='PARK^C', patient_id='X3')           # (programs do that)
        study('x4', study_uid=x1, patient_name='kim a', patient_id='X1')            # one patient, written otherwise
        panels = self.open('mix')
        self.assertGreaterEqual(len(panels), 9)
        named = {label.split('] ')[1].rsplit(' (', 1)[0]: i for i, (label, _pairs) in enumerate(self.win._series_list)}
        first, second = panels[:2]
        self.win._show_series(named['x1 one'], first)
        first.sync_manager.ctrl_clear()
        for panel in (first, second):
            first.sync_manager.ctrl_add(panel)
        for there, goes in (('x1 two', True), ('x2 one', False), ('x1b one', False), ('x3 one', False), ('x4 one', True)):
            self.win._show_series(named[there], second)
            self.assertTrue(first.sync_manager.is_active)
            first.show_frame(0)
            second.show_frame(2)
            for tool, points in (('roi', ((10, 10), (20, 20), (30, 30))), ('polygon', ((10, 20), (10, 40), (30, 40), (30, 20)))):
                with self.subTest(there, tool=tool):
                    self.tool(tool)
                    self.drag(first, *points)
                    marks = [m for uid in (x1, x2, later) for m in self.library.marks_of(uid)]
                    self.assertEqual(sorted(m['image'] for m in marks), sorted(
                        [hvm.image_of(p.series[p.idx])[0] for p in (first, second)[:1 + goes]]))
                    self.assertEqual((len(first.annotations()), len(second.annotations()), second.idx),
                                     (1, int(goes), 0 if goes else 2))
                    self.assertEqual(self.said() == dv.tr('mark_left_out').format(n=1), not goes)
                    self.win.statusBar().clearMessage()
                    self.key(Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
                    self.assertEqual([m for uid in (x1, x2, later) for m in self.library.marks_of(uid)], [])

    SHAPES = (('roi', ((10, 10), (20, 20), (30, 30))), ('polygon', ((10, 20), (10, 40), (30, 40), (30, 20))))

    def test_a_region_does_not_go_to_a_b_value_of_another_day(self):
        """Files that have the same UIDs of study and series, though they are of two studies."""
        folder = self.dwi()

        def change(which, **tags):
            for path in Path(folder).glob(which):
                ds = pydicom.dcmread(path)
                for tag, value in tags.items():
                    setattr(ds, tag, value)
                ds.save_as(path)
        for name, tags, goes in (('nobody', {}, True), ('another day', {'StudyDate': '20261202'}, False),
                                 ('no day', {'StudyDate': ''}, True)):
            change('*.dcm', PatientName='', PatientID='', PatientBirthDate='', StudyDate='20261201')
            change('1000-*.dcm', **tags)
            panel = self.open('dwi')[0]
            self.assertIsNotNone(panel.dwi_info)
            for tool, points in self.SHAPES:
                with self.subTest(name, tool=tool):
                    self.win.statusBar().clearMessage()
                    self.tool(tool)
                    self.drag(panel, *points)
                    self.assertEqual(len(self.library.marks_of(self.uid)), 1 + goes)
                    self.assertEqual(self.said() == dv.tr('mark_left_out').format(n=1), not goes)
                    self.key(Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
                    self.assertEqual(self.library.marks_of(self.uid), [])

    def test_files_without_uids_in_two_folders_are_two_series(self):
        """Nothing says that they are of one study, and the library has two."""
        for folder, who in (('blank', dict(patient_name='', patient_id='', birth_date='')),
                            ('one', dict(patient_name='KIM^MIN', patient_id='123', birth_date='20000101'))):
            for day, b in ((1, 0), (2, 1000)):
                write_b_value(os.path.join(self.data, folder, f'day{day}'), b, 2, study_uid='', series_uid='',
                              study_date=f'2026110{day}', **who)
            for registered in (False, True):
                if registered:
                    root = self.library.add_root(os.path.join(self.data, folder))[0]
                    self.library.scan_root(root)
                panels = self.open(folder)
                self.assertEqual([len(pairs) for _label, pairs in self.win._series_list], [2, 2])
                first, second = panels[:2]
                self.assertIsNone(first.dwi_info)
                first.sync_manager.ctrl_clear()
                for panel in (first, second):
                    first.sync_manager.ctrl_add(panel)
                for tool, points in self.SHAPES:
                    with self.subTest(folder, registered=registered, tool=tool):
                        self.tool(tool)
                        self.drag(first, *points)
                        self.assertEqual((len(first.annotations()), second.annotations()), (1, []))
                        self.assertEqual(self.said(), dv.tr('mark_left_out').format(n=1))
                        mark, = first.annotations()
                        self.assertEqual([m['id'] for m in self.library.marks_on({mark['image']})], [mark['id']])
                        if registered:
                            self.assertEqual(len(self.library.marks_of(mark['study'])), 1)
                        self.key(Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
                        self.assertEqual(first.annotations(), [])

    def test_a_series_without_its_uid_is_one_in_each_folder(self):
        study = generate_uid()
        for day, b in ((1, 0), (2, 1000)):
            write_b_value(os.path.join(self.data, 'half', f'part{day}'), b, 2, study_uid=study, series_uid='')
        self.open('half')
        self.assertEqual([len(pairs) for _label, pairs in self.win._series_list], [2, 2])

    def test_a_file_without_uids_that_is_there_twice_is_one_line_in_the_table(self):
        """There is a series for each folder, and one annotation, as it is the same image."""
        path = os.path.join(self.data, 'nouids', 'a', '1.dcm')
        write_file(path, study_uid='', series_uid='', patient_id='N1', patient_name='NO^UID')
        os.makedirs(os.path.join(self.data, 'nouids', 'b'))
        shutil.copy(path, os.path.join(self.data, 'nouids', 'b', '1.dcm'))
        panels = [p for p in self.open('nouids') if p.series]
        self.tool('roi')
        self.drag(panels[0], (10, 10), (20, 20), (30, 30))
        self.tool('none')
        self.assertEqual([len(p.annotations()) for p in panels], [1, 1])
        self.assertEqual({who: [name for name, _mean in rows] for who, rows in
                          self.tables(self.win._save_measurements).items()}, {'N1': ['NO UID']})

    def test_a_table_has_the_name_and_the_number_that_the_file_has(self):
        """Also of one patient: what is missing in a file is not taken from another."""
        study, files = generate_uid(), (('123', 'KIM^MIN'), ('', 'KIM^MIN'), ('', '김민'))
        for n, (pid, name) in enumerate(files):
            write_file(os.path.join(self.data, 'part', f'{n}.dcm'), study_uid=study, series_uid=generate_uid(),
                       series_number=n + 1, patient_id=pid, patient_name=name)
        panels = [p for p in self.open('part') if p.series]
        self.assertEqual(len(panels), 3)
        self.tool('roi')
        for panel in panels:
            self.drag(panel, (10, 10), (20, 20), (30, 30))
        self.tool('none')
        self.library.scan_root(self.library.add_root(os.path.join(self.data, 'part'))[0])
        page = self.win.library_page
        page.reload()
        self.assertEqual(page.model.rows[page.model.row_of(study)]['patients'], [])
        for save in (self.win._save_measurements, lambda: page.measurements_dialog([study])):
            self.assertEqual({who: [name for name, _mean in rows] for who, rows in self.tables(save).items()},
                             {'123': ['KIM MIN'], '': ['KIM MIN', '김민']})

    def copies(self, folder, first, same_image=True, code='CODE-002', same_pixels=False):
        """An image, and one of a program that de-identified it and left all its UIDs, with other
        pixels.  first: which comes first; code: its name and its number there -> {ID: path}"""
        study, series, sop = generate_uid(), generate_uid(), generate_uid()
        paths = {}
        for n, pid in enumerate((first, code if first == 'P1' else 'P1')):
            path = paths[pid] = os.path.join(self.data, folder, str(n), '1.dcm')
            write_file(path, study_uid=study, series_uid=series, sop_uid=sop if same_image else None, patient_id=pid,
                       patient_name='ONE^PATIENT' if pid == 'P1' else pid, birth_date='19700101' if pid else '')
            if pid != 'P1':
                ds = pydicom.dcmread(path)
                ds.PatientIdentityRemoved = 'YES'
                if not same_pixels:
                    ds.PixelData = (4095 - ds.pixel_array).astype('<u2').tobytes()
                ds.save_as(path)
        return study, paths

    def tables(self, save):
        """What save() writes, as {ID: [(name, mean)]}; the same as a workbook and as text."""
        page, found = self.win.library_page, []
        for path in (os.path.join(self.tmp, 'table.csv'), os.path.join(self.tmp, 'table.xlsx')):
            with mock.patch.object(page, '_ask_table', return_value=path):
                save()
            if path.endswith('x'):
                head, *rows = cells(path)
            else:
                with open(path, encoding='utf-8-sig', newline='') as f:
                    head, *rows = csv.reader(f)
            by_id = {}
            for row in rows:
                by_id.setdefault(row[1], []).append((row[0], round(float(row[head.index('평균')]), 1)))
            found.append(by_id)
        self.assertEqual(*found)
        return found[0]

    def test_one_at_a_time(self):
        """Two files with the same UIDs, which the viewer never has open together: what was drawn on the one
        does not come up on the other, and the user is told that there is something."""
        win, page = self.win, self.win.library_page
        study, paths = self.copies('pair', 'P1')
        folders = {pid: os.path.relpath(os.path.dirname(path), self.data) for pid, path in paths.items()}
        drawn = {}
        for pid, other in ('P1', 'CODE-002'), ('CODE-002', 'P1'):
            panel = self.open(folders[pid])[0]
            self.assertEqual((panel.annotations(), panel.key_mark()), ([], None))
            told = dv.tr('marks_of_another').format(n=2)
            self.assertEqual(told in self.said(), bool(drawn))
            self.tool('roi')
            self.drag(panel, (10, 10), (20, 20), (30, 30))
            self.tool('none')
            self.key(Qt.Key.Key_K)
            drawn[pid] = [*panel.annotations(), panel.key_mark()]
            self.assertEqual([m['type'] for m in drawn[pid]], ['roi', 'key'])
            self.win.statusBar().clearMessage()
            panel.show_frame(0)
            self.assertEqual(self.said(), '')               # told once
            win._close_session(win._session)
        one, two = drawn.values()
        self.assertNotEqual(one[1]['id'], two[1]['id'])
        self.assertEqual({m['image'] for m in (*one, *two)}, {pydicom.dcmread(paths['P1']).SOPInstanceUID})
        for fresh in False, True:
            if fresh:
                win = self.win = self.window()
                page = win.library_page
            for pid in paths:
                panel = self.open(folders[pid])[0]
                self.assertEqual([*panel.annotations(), panel.key_mark()], drawn[pid])
                n = 1 if fresh and pid != 'P1' else 2           # (the key image of the first is left by then)
                self.assertIn(dv.tr('marks_of_another').format(n=n), self.said())
                # to take them away leaves those of the other one
                if fresh and pid == 'P1':
                    win._clear_annotations(panel.series)
                    self.assertEqual(panel.annotations(), [])
                win._close_session(win._session)
        self.assertEqual({m['id'] for m in self.library.marks_of(study) if m['type'] == 'roi'}, {two[0]['id']})
        # in the list they are one study
        self.library.scan_root(self.library.add_root(os.path.join(self.data, 'pair'))[0])
        page.reload()
        self.assertEqual({who: [name for name, _mean in rows] for who, rows in
                          self.tables(lambda: page.measurements_dialog([study])).items()}, {'CODE-002': ['CODE-002']})

    def test_one_from_before_says_what_it_is_on_once_it_is_moved(self):
        study, paths = self.copies('pair', 'P1')
        one, two = (os.path.relpath(os.path.dirname(paths[pid]), self.data) for pid in ('P1', 'CODE-002'))
        panel = self.open(one)[0]
        self.tool('measure')
        self.drag(panel, (10, 10), (20, 20), (30, 30))
        self.tool('none')
        self.as_v412()
        self.assertEqual(len(self.open(two)[0].annotations()), 1)           # as ever: nobody knows
        panel = self.open(one)[0]
        self.assertNotIn('look', panel.annotations()[0])
        self.drag(panel, (20, 20), (24, 20), (26, 20))
        self.assertIn('look', panel.annotations()[0])
        self.assertEqual(self.open(two)[0].annotations(), [])

    def test_a_table_that_takes_long_can_be_stopped(self):
        """The images are read for it."""
        page = self.win.library_page
        study, paths = self.copies('pair', 'P1')
        panel = self.open(os.path.relpath(os.path.dirname(paths['P1']), self.data))[0]
        self.tool('roi')
        self.drag(panel, (10, 10), (20, 20), (30, 30))
        self.tool('none')
        self.library.scan_root(self.library.add_root(os.path.join(self.data, 'pair'))[0])
        page.reload()
        real, seen = hvm.looks_in, []

        def slowly(*args):
            time.sleep(0.3)
            return real(*args)

        def answer(dlg):
            seen.append((dlg.windowTitle(), dlg.findChild(dv.QLabel).text(), dlg.bar.maximum()))
            if len(seen) == 1:
                return dlg.DialogCode.Rejected
            while dlg._read() is not None:
                self.pump(0.02)
            return dlg.DialogCode.Accepted
        with mock.patch.object(hvm, 'looks_in', slowly), mock.patch.object(hv_library_ui, '_READ_QUIETLY', 0.05), \
                mock.patch.object(hv_library_ui._ReadingDialog, 'exec', answer), \
                mock.patch.object(page, '_measured_dialog') as made:
            page.measurements_dialog([study])
            self.assertFalse(made.called)
            page.measurements_dialog([study])
        (rows, _rid), = (c.args for c in made.call_args_list)
        self.assertEqual([where['patient'] for _study, _mark, where in rows], [('ONE PATIENT', 'P1')])
        self.assertEqual(seen, [(page._tr('lib_ms_menu').rstrip('…'), page._tr('lib_ms_reading'), 2)] * 2)

    def test_images_that_show_the_same_have_the_same(self):
        """Two patients' empty slices with one UID: nothing tells them apart.  A table says nothing that is not
        certain."""
        win = self.win
        study, paths = self.copies('same', 'P1', same_pixels=True)
        panels = [p for p in self.open('same') if p.series]
        self.assertEqual(len(panels), 2)
        self.tool('roi')
        self.drag(panels[0], (10, 10), (20, 20), (30, 30))
        self.tool('none')
        self.assertEqual([len(p.annotations()) for p in panels], [1, 1])
        with mock.patch.object(win.library_page, '_tell') as told:
            table = self.tables(win._save_measurements)
        self.assertEqual({who: [name for name, _mean in rows] for who, rows in table.items()}, {'': ['']})
        self.assertEqual(told.call_args[0][0], dv.tr('lib_ms_unknown').format(n=1))

    def test_a_copy_with_the_same_uids_has_annotations_of_its_own(self):
        """What was measured in the one patient is not said of the other, on the screen or in a table."""
        win, page = self.win, self.win.library_page
        names = {'P1': 'ONE PATIENT', 'CODE-002': 'CODE-002'}
        for first in ('P1', 'CODE-002'):
            for same_image in (True, False):
                folder = f'{first} {same_image}'
                study, paths = self.copies(folder, first, same_image)
                for pid, other in (('P1', 'CODE-002'), ('CODE-002', 'P1')):
                    with self.subTest(folder, drawn=pid):
                        def panels():
                            self.open(folder)
                            found = {str(p.series[0][1].PatientID): p for p in win.viewer_grid.panels if p.series}
                            self.assertEqual(set(found), set(paths))
                            return found
                        there = panels()
                        there[pid].sync_manager.ctrl_clear()
                        for panel in there.values():
                            panel.sync_manager.ctrl_add(panel)
                        self.tool('roi')
                        self.drag(there[pid], (10, 10), (20, 20), (30, 30))
                        self.tool('none')
                        mark, = there[pid].annotations()
                        self.assertEqual(there[other].annotations(), [])
                        self.assertEqual([m['id'] for m in self.library.marks_of(study)], [mark['id']])
                        with Path(paths[pid]).open('rb') as f:
                            pixels = pydicom.dcmread(f).pixel_array.astype(float) - 1024
                        r, c, mask = hvm.inside('roi', mark['points'], pixels.shape)
                        mean = pixels[r:r + mask.shape[0], c:c + mask.shape[1]][mask].mean()
                        wanted = {pid: [(names[pid], round(mean, 1))]}
                        self.assertEqual(self.tables(win._save_measurements), wanted)
                        # a key image is one of them, too
                        win.viewer_grid._activate(there[pid])
                        win._toggle_key_image()
                        self.assertEqual({who for who, p in there.items()
                                          if any(m['type'] == 'key' for m in p.marks_here())}, {pid})
                        win._toggle_key_image()
                        # opened again
                        win._close_session(win._session)
                        there = panels()
                        self.assertEqual((there[pid].annotations(), there[other].annotations()), ([mark], []))
                        self.assertEqual(self.tables(win._save_measurements), wanted)
                        # the list in the library has them as one study
                        rid = self.library.add_root(os.path.join(self.data, folder))[0]
                        self.library.scan_root(rid)
                        page.reload()
                        self.assertEqual(self.tables(lambda: page.measurements_dialog([study])), wanted)
                        # and one of its own for the other
                        self.tool('roi')
                        self.drag(there[other], (10, 10), (20, 20), (30, 30))
                        self.tool('none')
                        table = self.tables(win._save_measurements)
                        self.assertEqual({who: [name for name, _mean in rows] for who, rows in table.items()},
                                         {who: [name] for who, name in names.items()})
                        self.assertEqual(table[pid], wanted[pid])
                        self.assertNotAlmostEqual(table[other][0][1], table[pid][0][1], delta=100)
                        self.assertEqual(self.tables(lambda: page.measurements_dialog([study])), table)
                        for panel in there.values():
                            self.assertTrue(panel.delete_last_annotation())
                        self.library.remove_root(rid)
                        win._close_session(win._session)

    def test_a_table_does_not_take_a_name_from_the_list(self):
        """A copy with the UIDs of its original, which is the one that the list names.  What was
        measured in the copy is not the original's, though the copy says nobody, or has gone."""
        win, page = self.win, self.win.library_page
        for code in ('CODE-002', '', '000'):
            for first in ('P1', code):
                folder = f'{code or "nobody"} {first or "nobody"}'
                study, paths = self.copies(folder, first, code=code)
                rid = self.library.add_root(os.path.join(self.data, folder))[0]

                def table():
                    self.library.scan_root(rid)
                    page.reload()
                    told = []
                    with mock.patch.object(page, '_tell', lambda text, *_a: told.append(text)):
                        found = self.tables(lambda: page.measurements_dialog([study]))
                    self.assertEqual(told, [self.unknown] * 2 if told else [])
                    return {who: [name for name, _mean in rows] for who, rows in found.items()}, bool(told)
                self.unknown = page._tr('lib_ms_unknown').format(n=1)
                self.open(folder)
                self.tool('roi')
                self.drag(next(p for p in win.viewer_grid.panels if p.series and p.series[0][1].PatientID == code),
                          (10, 10), (20, 20), (30, 30))
                self.tool('none')
                with self.subTest(folder):
                    self.assertEqual({who: [name for name, _mean in rows] for who, rows in
                                      self.tables(win._save_measurements).items()}, {code: [code]})
                    self.assertEqual(table(), ({code: [code]}, False))
                    win._close_session(win._session)
                    away = shutil.move(paths[code], os.path.join(self.tmp, 'away.dcm'))
                    self.assertEqual(table(), ({'': ['']}, True))
                    shutil.move(away, paths[code])
                    self.assertEqual(table(), ({code: [code]}, False))
                self.library.remove_root(rid)

    def test_a_table_does_not_say_what_a_copy_leaves_out(self):
        """The name or the number, though the original beside it in the library has it.  Where they show
        the same, or the mark is from before v4.13, it is not known which of the two was measured."""
        win, page, code = self.win, self.win.library_page, 'CODE-002'
        for (n, (tags, viewer, library)), same in itertools.product(enumerate((
                (dict(PatientName='', PatientID='P1'), {'P1': ['']}, {'P1': ['']}),
                (dict(PatientName='ONE^PATIENT', PatientID=''), {'': ['ONE PATIENT']}, {'': ['ONE PATIENT']}),
                (dict(PatientName='CODE', PatientID='P1'), {'P1': ['CODE']}, {'P1': ['']}))), (True, False)):
            for first in ('P1', code):
                with self.subTest(tags, first=first, same_pixels=same):
                    folder = f'{n} {first} {same}'
                    study, paths = self.copies(folder, first, same_pixels=same)
                    ds = pydicom.dcmread(paths[code])
                    for tag, value in tags.items():
                        setattr(ds, tag, value)
                    ds.PatientBirthDate = '19700101'
                    ds.save_as(paths[code])
                    for path in paths.values():         # the first is registered first
                        self.library.scan_root(self.library.add_root(os.path.dirname(path))[0])
                    page.reload()
                    panel = self.open(os.path.relpath(os.path.dirname(paths[code]), self.data))[0]
                    self.tool('roi')
                    self.drag(panel, (10, 10), (20, 20), (30, 30))
                    self.tool('none')
                    def saved(save):
                        with mock.patch.object(page, '_tell') as told:
                            table = self.tables(save)
                        if told.call_args_list:
                            self.assertEqual([c[0][0] for c in told.call_args_list],
                                             [page._tr('lib_ms_unknown').format(n=1)] * 2)
                        return {who: [name for name, _mean in rows] for who, rows in table.items()}, told.called
                    self.assertEqual(saved(win._save_measurements), (viewer, False))
                    win._close_session(win._session)
                    self.assertEqual(saved(lambda: page.measurements_dialog([study])), (library, True) if same else (viewer, False))
                    self.as_v412()
                    self.assertEqual(saved(lambda: page.measurements_dialog([study])), (library, True))

    KIM = dict(patient_id='7', patient_name='KIM^MIN', birth_date='19700101', study_date='20261201', series_number=2)

    def test_a_header_that_cannot_be_read_is_no_other_file(self):
        """Without a study.  The rest of the folder opens, and what is drawn is on this one only."""
        for n, (tag, bad) in enumerate(((0x00100010, (1, 2)), (0x00100020, (1, 2)), (0x00100030, (1, 2)),
                                        (0x00120062, (1, 2)), (0x00100020, (0, 1, 2)), (0x00100020, ()))):
            with self.subTest(hex(tag), bad=bad):
                self.win._close_all_sessions()
                folder, series, sop = os.path.join(self.data, f'bad{n}'), generate_uid(), generate_uid()
                for k in (0, 1, 2):
                    path = Path(folder, str(k), '1.dcm')
                    write_file(str(path), study_uid='', series_uid=series, sop_uid=sop, **self.KIM)
                    ds = pydicom.dcmread(path)
                    ds.PatientIdentityRemoved = 'NO'
                    if bad:
                        ds.PixelData = (ds.pixel_array // (k + 1)).astype('<u2').tobytes()
                    ds.save_as(path)
                    if k in bad:
                        data = path.read_bytes()
                        at = data.index(struct.pack('<HH', tag >> 16, tag & 0xffff))
                        length, = struct.unpack('<H', data[at + 6:at + 8])
                        path.write_bytes(data[:at + 4] + b'US\x03\x00abc' + data[at + 8 + length:])
                self.open(f'bad{n}')
                images = [(p, k) for p in self.win.viewer_grid.panels if p.series for k in range(len(p.series))]
                self.assertEqual(len(images), 3)
                panel, k = images[0]
                self.win.viewer_grid._activate(panel)
                panel.show_frame(k)
                self.tool('roi')
                self.drag(panel, (10, 10), (20, 20), (30, 30))
                self.tool('none')
                shown = []
                for p, k in images:
                    p.show_frame(k)
                    shown.append(len(p.annotations()))
                self.assertEqual(sorted(shown), [0, 0, 1] if bad else [1, 1, 1])
                images[0][0].show_frame(images[0][1])
                self.assertTrue(images[0][0].delete_last_annotation())

    def test_which_files_with_one_uid_are_one_image(self):
        """Copies of a file say the same.  What was measured in another image is not said of this one,
        nor what one of them has and the other leaves out."""
        page = self.win.library_page
        differ = [('birth_date', ''), ('patient_id', ''), ('patient_id', '8'), ('patient_id', '07'), ('patient_name', ''),
                  ('patient_name', '김민'), ('study_date', '20261202'), ('study_date', ''), ('series_number', 3), None]
        # one patient written in two ways is one, where the files say themselves that they are of one study
        one_with_uids = [('birth_date', ''), ('patient_id', ''), ('patient_id', '07'), ('patient_name', ''), ('patient_name', '김민'),
                         ('series_number', 3), None]
        for n, (uids, change, order) in enumerate(itertools.product((False, True), differ, ((0, 1), (1, 0)))):
            with self.subTest(change, uids=uids, order=order):
                self.win._close_all_sessions()                  # (one that failed leaves its tab)
                other = {**self.KIM, **dict([change] if change else [])}
                one = change in one_with_uids if uids else change is None
                study, series = (generate_uid(), generate_uid()) if uids else ('', '')
                sop, means, where = generate_uid(), [], os.path.join(self.data, f'way{n}')
                for k, tags in zip(order, (self.KIM, other)):
                    path = os.path.join(where, str(k), '1.dcm')
                    write_file(path, study_uid=study, series_uid=series, sop_uid=sop, **tags)
                    ds = pydicom.dcmread(path)
                    if tags is other and not one:
                        ds.PixelData = (4095 - ds.pixel_array).astype('<u2').tobytes()
                        ds.save_as(path)
                rid = self.library.add_root(where)[0]
                self.library.scan_root(rid)
                page.reload()
                self.open(f'way{n}')

                def of(ds):
                    return tuple(str(ds.get(tag) or '') for tag in
                                 ('PatientID', 'PatientName', 'PatientBirthDate', 'StudyDate', 'SeriesNumber'))
                panels = sorted((p for p in self.win.viewer_grid.panels if p.series),
                                key=lambda p: of(p.series[0][1]) != tuple(map(str, self.KIM.values())))
                images = [(p, k) for p in panels for k in range(len(p.series))]         # (one series if both say the same)
                self.assertEqual(len(images), 2)
                for drawn in (0, 1):
                    panel, k = images[drawn]
                    self.win.viewer_grid._activate(panel)
                    panel.show_frame(k)
                    self.tool('roi')
                    self.drag(panel, (10, 10), (20, 20), (30, 30))
                    self.tool('none')
                    mark, = panel.annotations()
                    shown = []
                    for p, i in images:
                        p.show_frame(i)
                        shown.append(p.annotations())
                    self.assertEqual(shown, [[mark] if one or i == drawn else [] for i in (0, 1)])
                    means.append(round(mark['value']['mean'], 1))
                    said = [self.KIM, other] if one else [(self.KIM, other)[drawn]]
                    name, pid = ({s[tag].replace('^', ' ') for s in said} for tag in ('patient_name', 'patient_id'))
                    wanted = {pid.pop() if len(pid) == 1 else '': [(name.pop() if len(name) == 1 else '', means[-1])]}
                    told = []
                    with mock.patch.object(page, '_tell', lambda text, *_a: told.append(text)):
                        self.assertEqual(self.tables(self.win._save_measurements), wanted)
                        self.assertEqual(told, [page._tr('lib_ms_unknown').format(n=1)] * 2 * (len(name) + len(pid) > 0))
                        self.assertEqual(self.tables(lambda: page.measurements_dialog([mark['study']])), wanted)
                        if uids and not one:            # one from before v4.13, drawn when nobody had seen the other
                            self.as_v412()
                            name, pid = (len({s[tag] for s in (self.KIM, other)}) == 1 and self.KIM[tag].replace('^', ' ') or ''
                                         for tag in ('patient_name', 'patient_id'))
                            self.assertEqual(self.tables(lambda: page.measurements_dialog([mark['study']])),
                                             {pid: [(name, means[-1])]})
                            self.library.put_marks([mark], now=True)
                            self.win.marks.reload(self.win._session.images())
                    panel.show_frame(k)
                    self.assertTrue(panel.delete_last_annotation())
                self.assertEqual(means[0] == means[1], one)
                self.library.remove_root(rid)

    def test_files_without_a_study_in_two_folders_that_have_the_same_uids(self):
        """Of two patients: there is nothing but the folder that tells their images apart."""
        win, page = self.win, self.win.library_page
        for series in ('', generate_uid()):
            for registered in (False, True):
                folder, sop = f'{bool(series)} {registered}', generate_uid()
                for pid, name in (('A1', 'ALPHA'), ('B2', 'BETA')):
                    path = os.path.join(self.data, folder, pid, '1.dcm')
                    write_file(path, study_uid='', series_uid=series, sop_uid=sop, patient_id=pid, patient_name=name)
                    ds = pydicom.dcmread(path)
                    ds.PixelData = (ds.pixel_array // (1 + (pid == 'B2'))).astype('<u2').tobytes()
                    ds.save_as(path)
                if registered:
                    self.library.scan_root(self.library.add_root(os.path.join(self.data, folder))[0])
                    page.reload()
                for drawn, name in (('A1', 'ALPHA'), ('B2', 'BETA')):
                    with self.subTest(folder, drawn=drawn):
                        self.open(folder)
                        there = {str(p.series[0][1].PatientID): p for p in win.viewer_grid.panels if p.series}
                        self.assertEqual(set(there), {'A1', 'B2'})
                        self.tool('roi')
                        self.drag(there[drawn], (10, 10), (20, 20), (30, 30))
                        self.tool('none')
                        self.assertEqual({who: len(p.annotations()) for who, p in there.items()},
                                         {'A1': drawn == 'A1', 'B2': drawn == 'B2'})
                        table = self.tables(win._save_measurements)
                        self.assertEqual({who: [n for n, _mean in rows] for who, rows in table.items()}, {drawn: [name]})
                        if registered:
                            study = there[drawn].annotations()[0]['study']
                            self.assertEqual(self.tables(lambda: page.measurements_dialog([study])), table)
                        self.assertTrue(there[drawn].delete_last_annotation())
                        win._close_session(win._session)

    def test_annotations_of_which_nobody_knows_whose_they_are(self):
        """Drawn before v4.13, while only one of two files with the same UIDs was there: not shown on
        both, and the user is told."""
        win, page = self.win, self.win.library_page
        study, paths = self.copies('two', 'P1')
        away = shutil.move(paths['CODE-002'], os.path.join(self.tmp, 'away.dcm'))
        panel = self.open('two')[0]
        self.tool('roi')
        self.drag(panel, (10, 10), (20, 20), (30, 30))
        self.tool('none')
        self.as_v412()
        mark, = panel.annotations()
        self.assertNotIn(dv.tr('marks_unclear').format(n=1), self.said())
        win._close_session(win._session)
        shutil.move(away, paths['CODE-002'])
        panels = [p for p in self.open('two') if p.series]
        self.assertEqual([p.annotations() for p in panels], [[], []])
        self.assertEqual(self.said(), dv.tr('marks_unclear').format(n=1))
        said = []
        with mock.patch.object(page, '_tell', lambda *a: said.append(a[0])):
            win._save_measurements()
        self.assertEqual(said, [dv.tr('lib_ms_none')])
        # the library has it, and does not say whose it is
        self.library.scan_root(self.library.add_root(os.path.join(self.data, 'two'))[0])
        page.reload()
        table = self.tables(lambda: page.measurements_dialog([study]))
        self.assertEqual({who: [name for name, _mean in rows] for who, rows in table.items()}, {'': ['']})
        win._close_session(win._session)
        os.remove(paths['CODE-002'])
        self.assertEqual((self.open('two')[0].annotations(), self.said()), ([], dv.tr('marks_unclear').format(n=1)))
        self.assertEqual(self.open('two', self.window())[0].annotations(), [mark])       # started again

    def test_a_file_of_which_nobody_knows_whose_it_is(self):
        """Beside two patients with the same UIDs: nothing goes to it, and nothing from it."""
        win, study, series = self.win, generate_uid(), generate_uid()
        for n, (pid, name) in enumerate((('X1', 'FIRST^ONE'), ('X2', 'SECOND^TWO'), ('', ''), ('', ''))):
            write_b_value(os.path.join(self.data, 'three'), n * 100, 1, study_uid=study, series_uid=series,
                          patient_id=pid, patient_name=name, birth_date='')
        self.open('three')
        there = {str(p.series[0][1].PatientID): p for p in win.viewer_grid.panels if p.series}
        self.assertEqual({who: len(p.series) for who, p in there.items()}, {'X1': 1, 'X2': 1, '': 2})
        self.assertEqual(win._session.title, 'three (2명)')
        for who, panel in there.items():
            for tool, points in self.SHAPES:
                with self.subTest(who, tool=tool):
                    panel.sync_manager.ctrl_clear()
                    for p in there.values():
                        panel.sync_manager.ctrl_add(p)
                    self.tool(tool)
                    self.drag(panel, *points)
                    self.assertEqual({w: len(p.annotations()) for w, p in there.items()}, {w: int(w == who) for w in there})
                    self.assertEqual(self.said(), dv.tr('mark_left_out').format(n=2 if who else 3))
                    self.assertEqual(len(self.library.marks_of(study)), 1)
                    self.assertEqual([*self.tables(win._save_measurements)], [who])
                    self.key(Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
                    self.assertEqual(self.library.marks_of(study), [])

    def test_what_was_left_out_is_not_said_of_the_next_one(self):
        folder = self.dwi()
        path = os.path.join(folder, '1000-1.dcm')
        ds = pydicom.dcmread(path)
        ds.StudyDate = '20261202'
        ds.save_as(path)
        panel = self.open('dwi')[0]
        self.tool('roi')
        for k, n in ((0, 1), (1, 2), (0, 1)):
            panel.show_frame(k)
            before = len(self.library.marks_of(self.uid))
            self.drag(panel, (10, 10), (20, 20), (30, 30))
            self.assertEqual(len(self.library.marks_of(self.uid)) - before, n)
            self.assertEqual(self.said(), dv.tr('mark_left_out').format(n=1) if n == 1 else '')
            self.assertTrue(panel.delete_last_annotation())
        self.win.statusBar().showMessage('something else')
        panel.show_frame(1)
        self.drag(panel, (10, 10), (20, 20), (30, 30))
        self.assertEqual(self.said(), 'something else')

    def test_which_images_are_of_one_study(self):
        def image(folder, study=None, name='', pid='', day=''):
            ds = pydicom.Dataset()
            ds.PatientName, ds.PatientID, ds.StudyDate = name, pid, day
            if study is not None:
                ds.StudyInstanceUID = study
            return os.path.join(self.tmp, folder, 'x.dcm'), ds
        def one(a, b):
            """As in one tab, whichever was read first."""
            hv_library.tell_apart([a, b], self.win._study_of)
            return self.win.marks.one_study(a, b)
        known = {os.path.join(self.tmp, folder, 'x.dcm'): 'x2-study-1' for folder in ('k1', 'k2')}
        with mock.patch.object(self.library, 'study_at', lambda path: known.get(str(path), '')):
            for a, b, wanted in (
                    (image('a', '1.2'), image('b', '1.2'), True),
                    (image('a', '1.2'), image('a', '1.3'), False),
                    (image('a', '1.2', 'KIM^A', '1'), image('b', '1.2', 'kim a', '1'), True),
                    (image('a', '1.2', 'KIM^A', '1'), image('b', '1.2', '', ''), True),
                    (image('a', '1.2', 'KIM^A', '1'), image('b', '1.2', 'KIM^A', '2'), False),
                    (image('a', '1.2', 'KIM^A'), image('a', '1.2', 'LEE^B'), False),
                    (image('a', '1.2', day='20261101'), image('a', '1.2', day='20261101'), True),
                    (image('a', '1.2', day='20261101'), image('a', '1.2'), True),
                    (image('a', '1.2', 'KIM^A', '1', '20261101'), image('a', '1.2', 'KIM^A', '1', '20261102'), False),
                    (image('a', day='20261101'), image('a', day='20261102'), False),
                    # without UIDs: by what the library knows, else by the folder
                    (image('k1'), image('k2'), True),
                    (image('a'), image('a'), True),
                    (image('a', ''), image('b'), False),
                    (image('a'), image('k1'), False),
                    (image('a', '1.2'), image('a'), False)):
                with self.subTest(a=a, b=b):
                    self.assertEqual((one(a, b), one(b, a)), (wanted, wanted))

    def test_the_cross_is_not_that_of_the_series_before(self):
        win = self.win
        folder = self.dwi()
        write_us(os.path.join(folder, 'us.dcm'), study_uid=self.uid)
        panels = self.open('dwi')
        self.assertGreaterEqual(len(panels), 2)
        dwi = next(i for i, (_label, pairs) in enumerate(win._series_list) if pairs[0][1].Modality == 'MR')
        win._toggle_cross_link()
        for i in (1 - dwi, dwi):
            win._show_series(dwi, panels[0])
            self.mouse('Click', panels[0], 20 + 20 * i, 30)         # (not twice in the same place: see above)
            self.assertIsNotNone(panels[0]._crosshair)
            win._show_series(i, panels[0])
            self.assertIsNone(panels[0]._crosshair)

    def test_without_a_library(self):
        with mock.patch.object(dv, '_open_library', side_effect=OSError('no')):
            win = self.window()
        self.assertIsNone(win.library_page)
        panel = self.open(win=win)[0]
        win._set_annotation_tool('measure')
        self.drag(panel, (10, 10), (20, 20), (30, 30))
        mark, = panel.annotations()
        win._undo_annotation()
        self.assertEqual(panel.annotations(), [])
        self.assertIsNotNone(mark['value'])

    def test_the_library_is_locked_for_a_moment(self):
        panel = self.open()[0]
        self.tool('measure')
        with mock.patch.object(self.library, 'put_marks', side_effect=sqlite3.OperationalError('database is locked')):
            self.drag(panel, (10, 10), (20, 20), (30, 30))
        self.assertIn('database is locked', self.said())
        self.assertEqual((len(panel.annotations()), self.library.marks_of(self.uid)), (1, []))
        self.drag(panel, (40, 10), (40, 20), (40, 30))
        self.assertEqual(self.library.marks_of(self.uid), panel.annotations())
        # what was not saved is not lost when the library has news
        with mock.patch.object(self.library, 'put_marks', side_effect=sqlite3.OperationalError('database is locked')):
            self.drag(panel, (50, 10), (50, 20), (50, 30))
        self.win._reload_marks()
        self.assertEqual(len(panel.annotations()), 3)

    def test_a_case_whose_diagnosis_is_hidden(self):
        panel = self.open()[0]
        self.tool('text')
        with mock.patch.object(dv.QInputDialog, 'getText', return_value=('HCC', True)):
            self.mouse('Click', panel, 30, 30)
        self.tool('none')
        self.win.viewer_grid.hide_diagnosis(True)
        self.assertEqual([p.annotations() for p in self.win.viewer_grid.panels if p.series], [[], []])
        self.win.viewer_grid._activate(panel)
        self.win._toggle_tags()                              # T: on, with the overlay
        while not panel.annotations():
            self.win._toggle_tags()
        self.assertEqual(panel.annotations()[0]['text'], 'HCC')

    def test_what_is_hidden_stays_hidden(self):
        """When Space brings the other panels back, and when somebody draws on it."""
        self.open()
        self.win._change_layout('1x2')
        grid, space = self.win.viewer_grid, self.win._toggle_panel_zoom
        panel = lambda: grid.panels[0]                                                     # noqa: E731
        texts = lambda: [m.get('text') or m['type'] for m in panel().annotations()]        # noqa: E731
        picture = lambda: panel().grab().toImage()                                         # noqa: E731
        grid.hide_diagnosis(True)
        plain = picture()
        space()
        plain_alone = picture()
        space()
        grid.hide_diagnosis(False)
        image = panel().series[panel().idx]
        for kind, rest in (('text', dict(points=[[30, 30]], text='HCC')), ('key', dict(window=[50, 400]))):
            self.win.marks.put([self.win.marks.make(kind, image, **rest)])
        self.assertEqual(texts(), ['HCC'])
        for before in (True, False):                            # hidden before the panel was alone, or while it was
            with self.subTest(before=before):
                if before:
                    grid.hide_diagnosis(True)
                space()
                grid.hide_diagnosis(True)
                self.assertEqual((texts(), picture()), ([], plain_alone))
                space()
                self.assertEqual((texts(), picture()), ([], plain))
                self.assertFalse(any(p.annotations() for p in grid.panels))
                self.tool('measure')                            # what is drawn now is shown, and nothing else
                self.assertEqual((texts(), picture()), ([], plain))
                self.drag(panel(), (10, 10), (20, 20), (30, 30))
                self.tool('none')
                self.assertEqual(texts(), ['measure'])
                self.assertEqual(grid.overlay_state(), (True, False))
                for _ in range(2):
                    space()
                    self.assertEqual(texts(), ['measure'])
                self.win._clear_annotations([image])            # nobody knows of the other one
                self.assertEqual((texts(), picture()), ([], plain))
                self.assertEqual({m['type'] for m in self.library.marks_of(self.uid)}, {'text', 'key'})
                self.win._toggle_tags()                         # T asks for it
                self.assertEqual((texts(), grid.overlay_state()), (['HCC'], (True, True)))
                self.assertNotEqual(picture(), plain)
                space()
                self.assertEqual(texts(), ['HCC'])
                grid.hide_diagnosis(False)                      # and here nothing is hidden any more
                space()
                self.assertEqual((texts(), grid.overlay_state()), (['HCC'], (True, True)))
        grid.hide_diagnosis(True)                               # or no more while the panel is alone
        space()
        grid.hide_diagnosis(False)
        space()
        self.assertEqual((texts(), grid.overlay_state()), (['HCC'], (True, True)))

    def test_what_was_drawn_before_it_was_hidden(self):
        """It may be the answer, too, and so may what is drawn on the same image in another tab."""
        panel = self.open()[0]
        self.tool('measure')
        self.drag(panel, (10, 10), (20, 20), (30, 30))
        before = panel.annotations()
        self.win.viewer_grid.hide_diagnosis(True)
        self.assertEqual(panel.annotations(), [])
        self.drag(panel, (40, 10), (40, 20), (40, 30))          # (the tool was chosen already)
        drawn, = panel.annotations()
        self.assertNotEqual(drawn['id'], before[0]['id'])
        self.tool('none')
        self.tool('measure')
        self.assertEqual(panel.annotations(), [drawn])
        self.win.marks.put([self.win.marks.make('text', panel.series[0], points=[[5, 5]], text='HCC')])
        self.assertEqual([m['type'] for m in panel.annotations()], ['measure'])


class Replaced(Case):
    """Other files under the same names, while the program runs: the name and the annotations
    over the images are those of the files now there, not of the ones that were there before."""
    def setUp(self):
        super().setUp()
        dv._header_cache.clear()
        self.addCleanup(dv._header_cache.clear)
        self.files = sorted(Path(self.data, 'a').rglob('*.dcm'))
        self.times = 0
        page = self.win.library_page
        page.add_folders([self.data])
        self.pump_until(lambda: not page.scanner.busy())

    def again(self, way):
        """Opened from the folder, or from the library, which has not looked at the folder since."""
        if way == 'folder':
            self.open()
        else:
            self.win.library_page.open_study(self.uid)
            self.pump(0.05)

    def shown(self, n=2):
        """The name on the tab, in the corner of each of the n panels and over the series, and what is drawn on the first image."""
        win = self.win
        panels = [p for p in win.viewer_grid.panels if p.series]
        self.assertEqual(len(panels), n)
        names = {win._session.title.split(' · ')[0], win.sidebar.study_info.text().split('\n')[0]}
        for p in panels:
            names |= {p._corner_text(ds)[0][0] for _path, ds in p.series}
        return {n.replace('^', ' ') for n in names}, [m['type'] for m in panels[0].annotations()]

    def replace(self, name, other=True, same='size', files=None):
        """other: another patient's, else the same images with the name put right.
        same: the size of each file or its time is what it was, or both are"""
        self.times += 1
        for path in files or self.files:
            before, ds = path.stat(), pydicom.dcmread(path)
            ds.PatientName = name
            if other:
                for tag in ('StudyInstanceUID', 'SeriesInstanceUID', 'SOPInstanceUID'):
                    setattr(ds, tag, f'{ds.get(tag)[:-4]}{1000 + self.times}')
                ds.file_meta.MediaStorageSOPInstanceUID = ds.SOPInstanceUID
            ds.save_as(path)
            later = before.st_mtime_ns + (10**6 if same == 'size' else 0)
            os.utime(path, ns=(later, later))
            self.assertEqual((path.stat().st_size == before.st_size, path.stat().st_mtime_ns == before.st_mtime_ns),
                             (same != 'time', same != 'size'))

    def test_the_name_is_that_of_the_files_now_there(self):
        for way in ('folder', 'library'):
            for left_open in (True, False):
                for n, (other, same) in enumerate(itertools.product((True, False), ('size', 'time', 'both'))):
                    with self.subTest(way, left_open=left_open, other=other, same=same):
                        self.again(way)
                        panel = self.win.viewer_grid.panels[0]
                        self.tool('measure')
                        self.drag(panel, (10, 10), (20, 20), (30, 30))
                        self.tool('none')
                        drawn = self.shown()[1]
                        self.assertIn('measure', drawn)
                        old = str(pydicom.dcmread(self.files[0]).PatientName)
                        name = 'ABCDEFGH'[n] * (len(old) + 2 * (same == 'time'))
                        self.assertNotEqual(name, old)
                        tabs = len(self.win._sessions)
                        if not left_open:
                            self.win._close_session(self.win._session)
                        self.replace(name, other, same)
                        self.again(way)
                        self.assertEqual(self.shown(), ({name}, [] if other else drawn))
                        self.assertEqual(len(self.win._sessions), tabs)

    def test_one_of_them_is_enough(self):
        for way in ('folder', 'library'):
            for left_open in (True, False):
                with self.subTest(way, left_open=left_open):
                    self.again(way)
                    if not left_open:
                        self.win._close_session(self.win._session)
                    name = 'CORRECTED NAME ' + 'XY' * (self.times + 1)
                    self.replace(name, False, 'time', self.files[-1:])
                    self.again(way)
                    self.assertEqual(self.shown()[0], {'HONG GILDONG', name})

    def test_a_file_that_is_opened_by_itself(self):
        path = self.files[0]
        for left_open in (True, False):
            with self.subTest(left_open=left_open):
                self.assertTrue(self.win._load_path(str(path)))
                if not left_open:
                    self.win._close_session(self.win._session)
                name = 'SOMEONE ELSE ' + 'XY' * (self.times + 1)
                self.replace(name, same='time', files=[path])
                self.assertTrue(self.win._load_path(str(path)))
                self.assertEqual((self.shown(1), len(self.win._sessions)), (({name}, []), 1))

    def test_space_does_not_bring_the_former_ones_back(self):
        """It goes back to the panels as they were before 1x1: not to those of the files before."""
        for n_series in (2, 1):
            for times in (1, 2):                            # in; in and out again
                with self.subTest(n_series=n_series, times=times):
                    for path in self.files[4 if n_series == 1 else 7:]:
                        path.unlink()
                        self.files.remove(path)
                    self.again('folder')
                    self.win._change_layout('1x2')
                    self.tool('measure')
                    self.drag(self.win.viewer_grid.panels[0], (10, 10), (20, 20), (30, 30))
                    self.tool('none')
                    self.assertEqual(self.shown()[1], ['measure'])
                    for _ in range(times):
                        self.win._toggle_panel_zoom()
                    name = 'SOMEONE ELSE ' + 'XY' * (self.times + 1)
                    self.replace(name, same='time')
                    self.again('folder')
                    self.assertEqual(self.shown(n_series), ({name}, []))
                    self.win._change_layout('1x1')
                    self.win._toggle_panel_zoom()
                    self.assertEqual(self.shown(len(self.win.viewer_grid.panels)), ({name}, []))

    def test_replaced_while_they_are_being_read(self):
        """What was read is of the files before: it is not kept for those that came after."""
        real = dv.DicomViewer._scan_headers

        def meanwhile(win, files):
            headers = real(win, files)
            self.replace('SOMEONE^ELSE')
            return headers
        with mock.patch.object(dv.DicomViewer, '_scan_headers', meanwhile):
            self.again('folder')
        self.again('folder')
        self.assertEqual(self.shown()[0], {'SOMEONE ELSE'})

    def rows(self):
        return [tuple(row) for row in self.library._conn().execute('SELECT * FROM mark ORDER BY id')]

    def test_nothing_is_drawn_on_what_came_in_its_place(self):
        """The tab is still that of the files before, and nobody has opened them again: what would be measured
        by now is not theirs."""
        panel = self.open()[0]
        draw = {'measure': ((10, 10), (20, 20), (30, 30)), 'roi': ((40, 10), (50, 20), (56, 30)),
                'arrow': ((10, 40), (20, 50), (30, 55)), 'polygon': ((40, 40), (40, 50), (50, 50), (50, 41), (44, 40))}
        for tool, points in draw.items():
            self.tool(tool)
            self.drag(panel, *points)
        self.tool('none')
        name = 'X' * len('HONG^GILDONG')
        moves = [('none', move) for move in (((20, 20), (24, 20)), ((48, 20), (50, 22)), ((20, 48), (24, 48)),
                                             ((45, 40), (47, 42)))]
        new = [(tool, [(r, c + 24 if c < 35 else c - 30) for r, c in points]) for tool, points in draw.items()]
        for n, (tool, points) in enumerate([*moves, *new, ('key', ())]):
            seen, same = ('before', 'after')[n % 2], ('both', 'size')[n // 2 % 2]
            with self.subTest(tool, n=n, seen=seen, same=same):     # its pixels are those of before, or let go of
                panel = self.open()[0]                  # (there are others again)
                for what, where in draw.items() if n else ():
                    self.tool(what)
                    self.drag(panel, *where)
                self.tool('none')
                drawn, kept = panel.annotations(), self.rows()
                self.assertEqual([m['type'] for m in drawn], list(draw))
                self.replace(name, same=same)
                name = chr(ord(name[0]) + 1) * len(name)
                if seen == 'after':
                    panel.release_pixels()
                places = [[self.at(panel, *p) for p in points] for _tool, points in (*moves, *new)]
                self.win.statusBar().clearMessage()
                if tool == 'key':
                    self.key(Qt.Key.Key_K)
                else:
                    self.tool(tool)
                    self.drag(panel, *points)
                self.assertEqual(self.said(), dv.tr('mark_replaced'))
                self.assertEqual((panel.annotations(), self.rows()), (drawn, kept))
                self.assertIsNone(panel.key_mark())
                # The picture has gone, with the name that is not its own: there is nothing to draw on.
                self.assertEqual((panel._raw_pix, panel._why_blank), (None, 'panel_replaced'))
                idx = panel.idx
                for (what, _points), at in zip((*moves, *new), places):
                    self.tool(what)
                    self.drag_at(panel, *at)
                    panel.show_frame(idx)               # (that pages, where there is no image)
                self.tool('none')
                self.assertEqual((panel.annotations(), self.rows()), (drawn, kept))
                if n % 4 == 0:
                    # To take one away is another thing, and that they come back.
                    self.assertTrue(panel.delete_last_annotation())
                    self.win._undo_annotation()
                    self.assertEqual([m['id'] for m in panel.annotations()], [m['id'] for m in drawn])

    def test_paged_to_what_came_in_its_place(self):
        """Nobody draws, and nobody has opened it again: no image is shown under the name of another patient."""
        for same in 'both', 'size', 'time':
            with self.subTest(same):
                panel = self.open()[0]
                panel.show_frame(0)
                was = panel._raw_pix.toImage()
                paths = {str(p[0]) for p in panel.series}
                self.replace({'both': 'A' * 12, 'size': 'B' * 12, 'time': 'C' * 10}[same], other=False, same=same,
                             files=[p for p in self.files if str(p) in paths and str(p) != str(panel.series[0][0])])
                panel._reset_pixel_cache()                      # (nothing was read ahead)
                panel.show_frame(1)
                self.assertEqual((panel._raw_pix, panel._why_blank), (None, 'panel_replaced'))
                panel.show_frame(0)                             # that is the one that was opened
                self.assertEqual((panel._raw_pix.toImage(), panel._why_blank), (was, ''))
                # opened again all of it is there, under its own name
                panel = self.open()[0]
                panel.show_frame(1)
                self.assertIsNotNone(panel._raw_pix)

    def test_the_files_of_before_are_back(self):
        """Windows copies also when a file was last changed: those are the ones that were opened, to the last number."""
        def stamp(path):
            there = os.stat(path)
            return there.st_size, there.st_mtime_ns, 0
        with mock.patch.object(dv, 'stamp_of', stamp), mock.patch.object(hvd, 'stamp_of', stamp):
            panel = self.open()[0]
            first, *rest = (Path(p) for p, _ds in panel.series)
            held = {p: (p.read_bytes(), p.stat().st_mtime_ns) for p in (first, *rest)}

            def put_back():
                for path, (data, time_ns) in held.items():
                    path.write_bytes(data)
                    os.utime(path, ns=(time_ns, time_ns))

            def others(files):
                self.replace('Z' * 12, other=False, files=files)
                for path in files:
                    ds, there = pydicom.dcmread(path), path.stat()
                    ds.PixelData = (4095 - ds.pixel_array).astype('<u2').tobytes()
                    ds.save_as(path)
                    os.utime(path, ns=(there.st_mtime_ns,) * 2)
            panel.show_frame(1)
            second = panel._raw_pix.toImage()
            panel.show_frame(0)
            was = panel._raw_pix.toImage()
            for way in 'folder', 'library', 'key', 'tab':
                with self.subTest(way):
                    self.again('library' if way == 'library' else 'folder')
                    panel = self.win.viewer_grid.panels[0]
                    panel.show_frame(0)
                    others([first])
                    self.assertTrue(panel.look_again())
                    self.assertEqual((panel._raw_pix, panel._why_blank), (None, 'panel_replaced'))
                    self.assertFalse(panel.look_again())        # (they are still there)
                    self.assertIsNone(panel._raw_pix)
                    put_back()
                    if way == 'key':
                        self.key(Qt.Key.Key_K)
                        self.assertEqual(self.said(), dv.tr('mark_look_again'))
                        self.assertIsNone(panel.key_mark())     # of an image that was not on the screen
                    elif way == 'tab':
                        self.win._show_library(True)
                        self.win._show_library(False)
                    else:
                        self.again(way)
                    self.assertIs(self.win.viewer_grid.panels[0], panel)
                    self.assertEqual((panel._raw_pix and panel._raw_pix.toImage(), panel._why_blank), (was, ''))
            # Read ahead while the others were there: that is not the image of this header.
            for gone in False, True:
                with self.subTest('read ahead', gone=gone):
                    others(rest)
                    panel._reset_pixel_cache()
                    panel._render()
                    self.pump_until(lambda: 1 in panel._prefetch and panel._prefetch[1].done())
                    put_back()
                    if gone:
                        rest[0].unlink()
                    panel.show_frame(1)
                    self.assertEqual(panel._raw_pix and panel._raw_pix.toImage(), None if gone else second)
                    put_back()
                    panel.show_frame(0)

    def test_replaced_while_another_tab_was_up(self):
        """The header says the same to the letter, or not: the picture is that of the file when the tab comes back."""
        for header, library in itertools.product((True, False), (False, True)):
            with self.subTest(same_header=header, library=library):
                panel, tab = self.open()[0], self.win._session
                was, path = panel._raw_pix.toImage(), panel.series[panel.idx][0]
                if library:
                    self.win._show_library(True)
                else:
                    write_study(os.path.join(self.data, f'other {header}'), series=((1, 'Axial', 2),))
                    self.open(f'other {header}')
                ds = pydicom.dcmread(path)
                ds.PixelData = (4095 - ds.pixel_array).astype('<u2').tobytes()
                if not header:
                    ds.PatientName = 'YZ'[library] * 12
                time.sleep(0.02)
                ds.save_as(path)
                self.win._select_tab(tab)
                self.win._on_tab_changed(self.win._tabs.currentIndex())
                self.pump(0.05)
                if not header:
                    self.assertEqual((panel._raw_pix, panel._why_blank), (None, 'panel_replaced'))
                    continue
                self.assertNotEqual(panel._raw_pix.toImage(), was)
                self.tool('roi')
                self.drag(panel, (10, 10), (20, 20), (30, 30))
                self.tool('none')
                mark, = panel.annotations()
                r, c, mask = hvm.inside('roi', mark['points'], ds.pixel_array.shape)
                mean = (ds.pixel_array.astype(float) - 1024)[r:r + mask.shape[0], c:c + mask.shape[1]][mask].mean()
                self.assertAlmostEqual(mark['value']['mean'], mean, delta=0.1)
                self.assertTrue(panel.delete_last_annotation())

    def test_one_gets_a_copy_after_it_was_replaced(self):
        """A region that is drawn in a linked panel: what is measured is what is on the screen there."""
        def grey(p):
            return p._raw_pix.toImage().pixelColor(32, 32).red()

        def fill(no, hu, name=None, new=True):
            path = Path(self.data, folder, f'{no}.dcm')
            if new:
                write_file(str(path), study_uid=self.uid, series_uid=f'2.25.{no}0{k}', series_number=no,
                           sop_uid=f'2.25.{no}1{k}')
            was, ds = path.stat(), pydicom.dcmread(path)
            ds.RescaleSlope, ds.RescaleIntercept, ds.WindowCenter, ds.WindowWidth = 1, -1024, 0, 1000
            ds.PixelData = (hu + 1024).to_bytes(2, 'little') * (ds.Rows * ds.Columns)
            ds.ImagePositionPatient, ds.PixelSpacing = [0, 0, 0], [.8, .8]
            ds.PatientName = name or ds.PatientName
            ds.save_as(path)
            if same and not new:
                os.utime(path, ns=(was.st_atime_ns, was.st_mtime_ns))
        # Left for another tab and back before it is replaced, or never left
        for k, (same, left, other) in enumerate(itertools.product((False, True), (True, False), (False, True))):
            with self.subTest(same_time=same, left=left, other=other):
                folder, was_there = f'pair{k}', len(self.rows())
                fill(1, 100), fill(2, -300)
                panels, pair = self.open(folder)[:2], self.win._session
                for p in panels:
                    if not p._sync_selected:
                        self.win.sync_manager.ctrl_toggle(p)
                if left:
                    self.open()
                    self.win._tabs.setCurrentIndex(self.win._tab_index(pair))
                    self.pump(0.1)
                self.assertIs(self.win._session, pair)
                before = [grey(p) for p in panels]
                self.assertLess(before[1], before[0])
                fill(2, 300, 'KIM' if other else None, new=False)
                self.tool('roi')
                self.drag(panels[0], (10, 10), (20, 20), (30, 30))
                first, = panels[0].annotations()
                self.assertEqual((first['value']['mean'], grey(panels[0])), (100, before[0]))
                if other:                       # nothing of the one is put on the other
                    self.assertEqual((panels[1]._raw_pix, panels[1]._why_blank), (None, 'panel_replaced'))
                    self.assertEqual(self.said(), dv.tr('mark_left_out').format(n=1))
                    self.assertEqual(len(self.rows()), was_there + 1)
                else:
                    self.assertGreater(grey(panels[1]), before[0])
                    copy, = panels[1].annotations()
                    self.assertEqual(copy['value']['mean'], 300)
                    # What is made there itself is of the same one.
                    self.win.viewer_grid._activate(panels[1])
                    self.win._toggle_key_image()
                    self.assertEqual(panels[1].key_mark()['look'], copy['look'])
                    self.drag(panels[1], (35, 35), (40, 40), (45, 45))
                    self.assertEqual({(m['value']['mean'], m['look'] == copy['look']) for m in panels[1].annotations()},
                                     {(300, True)})
                self.tool('none')
                self.win._close_session(pair)

    def test_its_pixels_are_read_again_for_something_else(self):
        """After another tab was up, the value under the mouse is enough for that: then the picture is a new one, too."""
        panel = self.open()[0]
        path, was = panel.series[panel.idx][0], panel._raw_pix.toImage()
        self.win._show_library(True)
        panel.release_pixels()
        self.win._show_library(False)
        ds = pydicom.dcmread(path)
        ds.PixelData = (4095 - ds.pixel_array).astype('<u2').tobytes()
        ds.save_as(path)
        self.assertEqual(panel._get_pixel(panel.idx)[5, 5], ds.pixel_array[5, 5] - 1024.0)
        self.pump(0.05)
        self.assertNotEqual(panel._raw_pix.toImage(), was)
        self.assertEqual(panel._shown, dv.stamp_of(path))
        self.assertFalse(panel.look_again())

    def test_replaced_while_it_is_drawn(self):
        """Between the first point and the last one, or while its values are worked out."""
        panel = self.open()[0]
        real = dv._measure
        for n, tool in enumerate(('measure', 'roi')):
            for when in 'drag', 'measure':
                with self.subTest(tool=tool, when=when):
                    panel, name = self.open()[0], 'ABCD'[2 * n + (when == 'drag')] * 12

                    def meanwhile(*args):
                        value = real(*args)
                        if when == 'measure' and not panel._drawing:
                            self.replace(name, same='both')
                        return value
                    self.tool(tool)
                    with mock.patch.object(dv, '_measure', meanwhile):
                        self.mouse('Press', panel, 10, 10)
                        self.mouse('Move', panel, 20, 20)
                        if when == 'drag':
                            self.replace(name, same='both')
                        self.mouse('Release', panel, 30, 30)
                    self.assertEqual((panel.annotations(), self.rows()), ([], []))
                    self.assertEqual(self.said(), dv.tr('mark_replaced'))
                    self.tool('none')

    def test_only_its_pixels_are_others(self):
        """The header says the same to the letter: a value is of what is there, not of what was."""
        panel = self.open()[0]
        path = panel.series[panel.idx][0]
        was, ds = os.stat(path), pydicom.dcmread(path)
        ds.PixelData = bytes(len(ds.PixelData))
        ds.save_as(path)
        os.utime(path, ns=(was.st_atime_ns, was.st_mtime_ns))
        self.tool('roi')
        self.drag(panel, (10, 10), (20, 20), (30, 30))
        self.assertEqual((panel.annotations(), self.said()), ([], dv.tr('mark_look_again')))
        self.assertEqual(panel._raw_pix.toImage().pixelColor(5, 5).red(), 0)        # that is what is there now
        self.drag(panel, (10, 10), (20, 20), (30, 30))
        self.tool('none')
        self.assertEqual([m['value']['mean'] for m in panel.annotations()], [-1024])

    def test_the_same_file_however_it_is_counted(self):
        """A program has touched it, a server counts its files anew each time it is asked, or it is gone by
        now: nothing else is in its place."""
        for what in 'touched', 'copied', 'counted', 'gone':
            with self.subTest(what):
                panel = self.open()[0]
                path = panel.series[panel.idx][0]
                counter, real = itertools.count(1), dv.stamp_of
                if what == 'touched':
                    os.utime(path)
                elif what == 'copied':
                    whole = path.read_bytes()
                    path.unlink()
                    path.write_bytes(whole)
                elif what == 'gone':
                    path.unlink()
                with mock.patch.object(dv, 'stamp_of', lambda p: (*real(p), *([next(counter)] * (what == 'counted')))):
                    for tool in 'measure', 'roi':
                        self.tool(tool)
                        self.win.statusBar().clearMessage()
                        self.drag(panel, (10, 10), (20, 20), (30, 30))
                        self.assertEqual(([m['type'] for m in panel.annotations()], self.said()), ([tool], ''))
                        panel.delete_last_annotation()
                    self.tool('none')

    def test_a_frame_of_a_clip(self):
        path = Path(self.data, 'us', 'clip.dcm')
        write_us(path, frames=5)
        for what, kept in ('touched', ['measure']), ('replaced', []):
            with self.subTest(what):
                panel = self.open('us')[0]
                panel.show_frame(3)
                if what == 'touched':
                    os.utime(path)
                else:
                    was, ds = path.stat(), pydicom.dcmread(path)
                    ds.PatientName = 'X' * len(str(ds.PatientName))
                    ds.save_as(path)
                    os.utime(path, ns=(was.st_atime_ns, was.st_mtime_ns))
                    self.assertEqual(path.stat().st_size, was.st_size)
                    self.assertTrue(panel.delete_last_annotation())
                self.tool('measure')
                self.win.statusBar().clearMessage()
                self.drag(panel, (20, 20), (25, 30), (30, 40))
                self.assertEqual(([m['type'] for m in panel.annotations()], self.said()),
                                 (kept, '' if kept else dv.tr('mark_replaced')))
                self.tool('none')

    def test_what_tells_a_file_from_another(self):
        """Put in its place or written over it, with the size and the time it had.  To read it is no change."""
        path, other = Path(self.data, 'x'), Path(self.data, 'y')
        path.write_bytes(b'one')
        was = path.stat()

        def over():
            with open(path, 'r+b') as f:
                f.write(b'two')

        def swap():
            other.write_bytes(b'six')
            os.replace(other, path)

        def copy():
            other.write_bytes(b'ten')
            shutil.copy2(other, path)

        def anew():
            path.unlink()
            path.write_bytes(b'new')
        for change in over, swap, copy, anew:
            with self.subTest(change.__name__):
                before = hvd.stamp_of(path)
                path.read_bytes()
                self.assertEqual(hvd.stamp_of(str(path)), before)
                time.sleep(0.02)                            # (the clock of Windows goes in steps of up to 16 ms)
                change()
                os.utime(path, ns=(was.st_atime_ns, was.st_mtime_ns))
                now = path.stat()
                self.assertEqual((now.st_size, now.st_mtime_ns), (was.st_size, was.st_mtime_ns))
                self.assertNotEqual(hvd.stamp_of(path), before)
        path.unlink()
        self.assertRaises(FileNotFoundError, hvd.stamp_of, path)

    def test_what_did_not_change_is_not_read_again(self):
        for way in ('folder', 'library'):
            with self.subTest(way):
                self.again(way)
                tab = self.win._session
                tab.grid.panels[0].zoom = 3.0
                with mock.patch.object(dv.DicomViewer, '_scan_headers', autospec=True,
                                       side_effect=dv.DicomViewer._scan_headers) as read:
                    self.again(way)
                    self.assertEqual((self.win._session, tab.grid.panels[0].zoom), (tab, 3.0))
                    self.win._close_session(tab)
                    self.again(way)                         # from the headers that were kept
                    self.assertEqual(self.shown()[0], {'HONG GILDONG'})
                read.assert_not_called()
        # Some are gone, and the library does not know it yet: those that are left.
        self.files[0].unlink()
        self.files[-1].unlink()
        with mock.patch.object(dv.DicomViewer, '_scan_headers', autospec=True,
                               side_effect=dv.DicomViewer._scan_headers) as read:
            for close in (False, True, False):
                self.again('library')
                self.assertEqual([len(p.series) for p in self.win.viewer_grid.panels], [3, 2])
                self.assertEqual(self.win._session.source.split('@')[0], f'study:{self.uid}')
                if close:
                    self.win._close_session(self.win._session)
        read.assert_called_once()


class KeyImages(Case):
    def test_not_one_that_cannot_be_seen(self):
        """A file that was cut short: there is nothing on the screen.  One that is a key image already can be let go of."""
        path = self.open()[0].series[0][0]
        whole = Path(path).read_bytes()
        Path(path).write_bytes(whole[:-len(whole) // 3])
        panel = self.open()[0]
        panel.show_frame(0)
        self.assertIsNone(panel._raw_pix)
        self.win._toggle_key_image()
        self.assertEqual((panel.key_mark(), self.library.mark_counts()), (None, {}))
        self.assertEqual(self.said(), panel.why_blank().split('\n')[0])
        self.assertTrue(self.said())
        self.win.marks.toggle_key(panel.series[0], (40, 400))
        self.assertIsNotNone(panel.key_mark())
        self.win._toggle_key_image()
        self.assertIsNone(panel.key_mark())
        panel.show_frame(2)
        self.win._toggle_key_image()
        self.assertIsNotNone(panel.key_mark())

    def test_marked_and_paged_through(self):
        first, second = self.open()[:2]
        self.assertFalse(self.win.sidebar.key_btn.isVisible())
        self.win.viewer_grid._activate(first)
        first.show_frame(2)
        first.wl, first.ww = 55.0, 222.0
        first._render()
        self.key(Qt.Key.Key_K)
        self.assertIsNotNone(first.key_mark())
        self.assertEqual(first.key_mark()['window'], [55.0, 222.0])
        self.win.viewer_grid._activate(second)
        second.show_frame(0)
        self.key(Qt.Key.Key_K)
        self.assertEqual(self.library.mark_counts()[self.uid], (0, 0, 2))
        self.assertTrue(self.win.sidebar.key_btn.isVisible())
        self.assertIn('2', self.win.sidebar.key_btn.text())
        wanted = [first.series[2][0], second.series[0][0]]
        # only those two, from both series, each with its window
        self.win.viewer_grid._activate(first)
        self.key(Qt.Key.Key_K, Qt.KeyboardModifier.ShiftModifier)
        self.assertEqual([p for p, _ds in first.series], wanted)
        self.assertEqual((first.idx, first.wl, first.ww, bool(first.keys)), (0, 55.0, 222.0, True))
        self.key(Qt.Key.Key_Down)
        self.assertEqual(first.idx, 1)
        self.assertNotEqual((first.wl, first.ww), (55.0, 222.0))
        self.key(Qt.Key.Key_Up)
        self.assertEqual((first.wl, first.ww), (55.0, 222.0))
        # back in the series, at the same image
        self.key(Qt.Key.Key_K, Qt.KeyboardModifier.ShiftModifier)
        self.assertEqual((first.keys, len(first.series), first.idx), (None, 4, 2))
        self.assertEqual((first.wl, first.ww), (55.0, 222.0))
        # not one any more
        self.key(Qt.Key.Key_K)
        self.assertIsNone(first.key_mark())
        self.key(Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        self.assertIsNotNone(first.key_mark())
        self.key(Qt.Key.Key_K)
        self.key(Qt.Key.Key_K)
        self.assertIsNotNone(first.key_mark())
        self.assertEqual(self.library.mark_counts()[self.uid], (0, 0, 2))
        # there again tomorrow
        self.win._close_session(self.win._session)
        self.open()
        self.assertTrue(self.win.sidebar.key_btn.isVisible())
        self.win.sidebar.key_btn.click()
        panel = self.win.viewer_grid.active_panel
        self.assertEqual([p for p, _ds in panel.series], wanted)

    def test_there_are_none(self):
        panel = self.open()[0]
        series = panel.series
        self.tool('arrow')
        self.drag(panel, (10, 10), (20, 20), (30, 30))
        self.assertFalse(self.win.sidebar.key_btn.isVisible())
        self.win._show_key_images()
        self.assertIs(panel.series, series)
        self.assertEqual(self.said(), dv.tr('key_none'))

    def test_marked_again_though_the_clock_of_another_pc_was_ahead(self):
        panel = self.open()[0]
        self.win._toggle_key_image()
        gone = hvm.deleted(panel.key_mark())
        self.library.put_marks([{**gone, 'changed': gone['changed'] + 10 ** 8}])
        self.win._reload_marks()
        self.assertIsNone(panel.key_mark())
        self.win._toggle_key_image()
        self.assertEqual(self.library.mark_counts(), {self.uid: (0, 0, 1)})

    def test_an_image_that_is_marked_twice_is_one(self):
        """By another version, which gives the marks other ids."""
        panel = self.open()[0]
        self.win._toggle_key_image()
        self.library.put_marks([{**panel.key_mark(), 'id': 'key-other'}])
        self.win._reload_marks()
        self.assertEqual(len(panel.marks_here()), 2)
        self.assertEqual(self.library.mark_counts(), {self.uid: (0, 0, 1)})
        self.win._toggle_key_image()
        self.assertIsNone(panel.key_mark())
        self.assertEqual(self.library.mark_counts(), {})
        self.win.marks.undo(panel.series)
        self.assertEqual(self.library.mark_counts(), {self.uid: (0, 0, 1)})

    def test_they_stay_through_layouts(self):
        panel = self.open()[0]
        self.win.viewer_grid._activate(panel)
        for idx in (0, 3):
            panel.show_frame(idx)
            self.win._toggle_key_image()
        self.win._show_key_images()
        self.assertTrue(panel.keys)
        self.win._toggle_panel_zoom()
        panel = self.win.viewer_grid.active_panel
        self.assertEqual((bool(panel.keys), len(panel.series)), (True, 2))
        self.win._toggle_panel_zoom()
        panel = self.win.viewer_grid.active_panel
        self.assertEqual((bool(panel.keys), len(panel.series)), (True, 2))
        self.win._change_layout('2x2')
        self.assertEqual([bool(p.keys) for p in self.win.viewer_grid.panels].count(True), 1)
        # one panel becomes several, all with them
        self.win._change_layout('1x1')
        panel = self.win.viewer_grid.active_panel
        self.assertTrue(panel.keys)
        self.win._change_layout('1x2')
        panels = self.win.viewer_grid.panels
        self.assertEqual([(bool(p.keys), len(p.series)) for p in panels], [(True, 2)] * 2)
        self.win.viewer_grid._activate(panels[1])
        self.win._show_key_images()
        self.assertEqual([(bool(p.keys), len(p.series)) for p in panels], [(True, 2), (False, 4)])

    def test_back_from_them_it_looks_as_before(self):
        panel, other = self.open()[:2]
        grid = self.win.viewer_grid
        grid._activate(other)
        other.show_frame(0)
        self.win._toggle_key_image()
        grid._activate(panel)
        for idx in (0, 3):
            panel.show_frame(idx)
            self.win._toggle_key_image()
        panel.wl, panel.ww, panel.zoom = 40.0, 400.0, 1.5
        panel._render()
        loaded = panel.initial_wl, panel.initial_ww
        look = lambda p: (p.wl, p.ww, p.zoom, p.initial_wl, p.initial_ww)                # noqa: E731
        self.win._show_key_images()
        self.assertNotEqual((panel.wl, panel.ww), (40.0, 400.0))
        panel.wl, panel.zoom = 7.0, 3.0
        self.win._toggle_panel_zoom()                       # in 1x1 and back meanwhile
        self.win._toggle_panel_zoom()
        panel = grid.active_panel
        self.win._show_key_images()
        self.assertEqual((panel.keys, panel.idx, look(panel)), (None, 3, (40.0, 400.0, 1.5, *loaded)))
        # but not in the series of another key image
        self.win._show_key_images()
        panel.show_frame(2)
        self.win._show_key_images()
        self.assertEqual((len(panel.series), panel.idx, panel.zoom), (3, 0, 1.0))
        self.assertNotEqual(panel.wl, 40.0)
        # a panel with nothing in it
        self.win._change_layout('2x2')
        empty = grid.panels[3]
        self.assertEqual(empty.series, [])
        grid._activate(empty)
        self.win._show_key_images()
        self.assertEqual(len(empty.series), 3)
        self.win._show_key_images()
        self.assertEqual((empty.keys, len(empty.series)), (None, 4))

    def test_back_from_them_to_one_b_value(self):
        folder, place = os.path.join(self.data, 'dwi'), generate_uid()
        for k in range(6):
            path = os.path.join(folder, f'{k}.dcm')
            write_file(path, study_uid=self.uid, series_uid=place, modality='MR', instance_number=k + 1)
            ds = pydicom.dcmread(path)
            ds.ImagePositionPatient, ds.DiffusionBValue = [0, 0, k % 3 * 3.0], 1000.0 * (k > 2)
            ds.save_as(path)
        panel = self.open('dwi')[0]
        for idx, b, kept in ((4, 1000, 1000), (1, 1000, None)):      # one of b=1000 and one of b=0
            panel.show_frame(idx)
            self.win._toggle_key_image()
            panel._on_bvalue_selected(b)
            self.win._show_key_images()
            panel.show_frame(next(i for i, (p, _ds) in enumerate(panel.series) if Path(p).stem == str(idx)))
            self.win._show_key_images()
            self.assertEqual((panel.idx, panel._active_bval_filter), (idx, kept))

    def test_frames_of_a_clip_are_single_images_there(self):
        write_us(os.path.join(self.data, 'us', 'clip.dcm'), frames=6)
        panel = self.open('us')[0]
        for frame in (1, 4):
            panel.show_frame(frame)
            self.win._toggle_key_image()
        self.win._show_key_images()
        self.assertEqual([ds.frame for _p, ds in panel.series], [1, 4])
        self.assertIsNone(panel.clip_range())
        self.assertEqual(panel._virtual_idx_total(), (1, 2))
        self.win._show_key_images()
        self.assertEqual((panel.idx, panel.clip_range()), (4, (0, 6)))

    def test_the_star_is_not_in_pictures(self):
        panel = self.open()[0]
        self.win._change_layout('1x1')
        panel = self.win.viewer_grid.active_panel
        self.win.copy_active()
        before = QApplication.clipboard().pixmap().toImage()
        shown = panel.grab().toImage()
        self.win._toggle_key_image()
        self.assertNotEqual(panel.grab().toImage(), shown)
        self.win.copy_active()
        self.assertEqual(QApplication.clipboard().pixmap().toImage(), before)

    def test_in_the_library_k_is_a_letter(self):
        page = self.win.library_page
        page.add_folders([self.data])
        self.pump_until(lambda: not page.scanner.busy())
        self.open()
        self.win._show_library(True)
        self.pump(0.05)
        page.focus_list()
        self.key(Qt.Key.Key_K)
        self.assertEqual(page.search.text().lower(), 'k')
        self.key(Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(self.library.mark_counts(), {})


class Tables(Case):
    def table(self, act):
        """The table that act() saves, as (path asked for, rows)."""
        out = []
        page = self.win.library_page

        def save(path, rows, names=True):
            out.append((path, rows, names))
            return True
        with mock.patch.object(page, '_ask_table', side_effect=lambda title, name, names=True: name), \
                mock.patch.object(page, '_save_table', side_effect=save):
            act()
        return out[0] if out else None

    def test_the_table_has_what_the_screen_shows(self):
        page = self.win.library_page
        page.add_folders([self.data])
        self.pump_until(lambda: not page.scanner.busy())
        first, second = self.open()[:2]
        self.tool('roi')
        self.drag(second, (20, 20), (30, 30), (40, 44))
        first.show_frame(1)
        self.tool('polygon')
        self.drag(first, *((30, c) for c in range(20, 50, 2)), (50, 45), (55, 25))
        self.tool('measure')
        self.drag(first, (14, 10), (15, 20), (16, 30))
        self.tool('arrow')
        self.drag(first, (60, 50), (61, 45), (62, 40))
        first.show_frame(0)
        self.tool('measure')
        self.drag(first, (10, 10), (20, 20), (33, 41))
        shown = []
        for panel, idx in ((first, 0), (first, 1), (second, second.idx)):
            panel.show_frame(idx)
            shown += [' '.join(panel._label_of(m)[1]) for m in panel.annotations() if m['type'] != 'arrow']
        self.assertEqual(len(shown), 4)
        name, viewer, names = self.table(self.win._save_measurements)
        self.assertEqual((name, names), ('측정값', True))
        library = self.table(lambda: page.measurements_dialog([self.uid]))
        self.assertEqual(library[1], viewer)                         # from either place
        head, *rows = viewer
        self.assertEqual(len(rows), 4)
        self.assertTrue(all(len(r) == len(head) for r in rows))
        for row, said in zip(rows, shown):
            row = dict(zip(head, row))
            if row['측정'] == '거리':
                self.assertEqual(said, f"{row['길이 (mm)']:.1f} mm")
            else:
                self.assertEqual(said, 'ROI {면적 (mm²):.1f} mm2 Mean {평균:.1f} {단위} Min {최소:.1f}  '
                                 'Max {최대:.1f} SD {표준편차:.1f}'.format(**row))
        self.assertEqual([r[head.index('측정')] for r in rows], ['거리', '다각형', '거리', '타원'])
        self.assertEqual([r[head.index('영상 번호')] for r in rows], [1, 2, 2, second.idx + 1])
        self.assertEqual({(r[0], r[1]) for r in rows}, {('HONG GILDONG', '12345678')})

    def test_an_image_that_is_there_twice(self):
        path = next(Path(self.data, 'a').rglob('IM0001.dcm'))
        shutil.copy(path, path.with_name('again.dcm'))
        panel = self.open()[0]
        panel.show_frame(0)
        self.tool('measure')
        self.drag(panel, (10, 10), (20, 20), (30, 30))
        self.assertEqual(len(self.table(self.win._save_measurements)[1]), 2)
        self.assertEqual([m['image'] for m in panel.annotations()], [pydicom.dcmread(path).SOPInstanceUID])
        panel.show_frame(1)                                  # the copy
        self.assertEqual(len(panel.annotations()), 1)

    def test_a_tab_of_a_collection_that_is_gone(self):
        """The one its tab was opened from may have the number of a de-identified one now (up to
        v4.9.4 they were given again).  No names are written then, and none are taken for numbers."""
        page = self.win.library_page
        page.add_folders([self.data])
        self.pump_until(lambda: not page.scanner.busy())
        home = os.path.join(self.tmp, 'home')
        rid, _ = page.new_collection('HCC', home, purpose='research')
        page.add_to_collection([self.uid], rid)
        self.pump_until(lambda: not (page.copier.busy() or page.scanner.busy()))
        self.pump(0.1)
        source = f'study:{self.uid}@{rid}'
        record = [(hvm.new('measure', self.uid, '1.2', 0, points=[[1, 1], [2, 2]],
                           value={'length': 1.0, 'unit': 'mm'}), [self.open()[0]._get_ds()])]
        name, (head, _row), names = self.table(lambda: page.measured_dialog(source, record))
        self.assertEqual((names, '대상자 번호' in head), (True, True))
        page.remove_folder(rid)
        numbers_again(self.library)
        again, _ = page.new_collection('Anon', home, ('AN', 'shift'))
        self.assertEqual(again, rid)
        with mock.patch.object(page, '_tell') as told:
            self.assertIsNone(self.table(lambda: page.measured_dialog(source, record)))
        self.assertEqual(told.call_args[0][0], page._tr('lib_ms_elsewhere').format(n=1))

    def test_a_copy_that_is_not_what_was_measured(self):
        """It was open when another file took its place, with its UIDs; and files elsewhere have them, too."""
        win, page, lib = self.win, self.win.library_page, self.library
        page.add_folders([self.data])
        self.pump_until(lambda: not page.scanner.busy())
        rid, _ = page.new_collection('HCC', os.path.join(self.tmp, 'home'), ('HCC', 'shift'))
        page.add_to_collection([self.uid], rid)
        self.pump_until(lambda: not (page.copier.busy() or page.scanner.busy()))
        self.pump(0.1)
        uid = next(r['study_uid'] for r in lib.studies() if r['patient_id'] == 'HCC-001')

        def draw():
            win._show_library(True)
            page.open_study(uid, root_id=rid)
            self.pump(0.1)
            self.assertEqual(win._session.source, f'study:{uid}@{rid}')
            panel = next(p for p in win.viewer_grid.panels if p.series)
            for mark in panel.annotations():
                win.marks.put([hvm.deleted(mark)])
            self.tool('roi')
            self.drag(panel, (10, 10), (20, 20), (30, 30))
            self.tool('none')
            return panel.series[panel.idx][0]

        def saved():
            """Whether each menu writes it, and is silent"""
            page.reload()
            out = []
            for save in (win._save_measurements, lambda: page.measurements_dialog([uid], rid)):
                with mock.patch.object(page, '_tell') as told:
                    table = self.table(save)
                self.assertEqual([c[0][0] for c in told.call_args_list],
                                 [] if table else [page._tr('lib_ms_elsewhere').format(n=1)])
                out.append(table and table[1][1][0])
            return out
        path = draw()
        self.assertEqual(saved(), ['HCC-001'] * 2)
        with open(path, 'rb') as f:
            whole = f.read()
        stat = os.stat(path)

        def put(as_before=False, **tags):
            ds = pydicom.dcmread(io.BytesIO(whole))
            for tag, value in tags.items():
                setattr(ds, tag, value)
            ds.save_as(path)
            os.utime(path, ns=(0, stat.st_mtime_ns if as_before else stat.st_mtime_ns + 10 ** 9))
        for tags in (dict(PatientName='HCC-999', PatientID='HCC-999'), dict(SeriesInstanceUID='2.25.5'),
                     dict(InstanceNumber=77), dict(StudyDate='19990101'), dict(StudyDescription='Other')):
            with self.subTest(tags):
                put(**tags)
                self.assertTrue(hva.is_a_copy(pydicom.dcmread(path)))
                self.assertEqual(saved(), [None, None])
                lib.scan_root(rid)                      # what it is now is known; the tab has that before
                self.assertEqual(saved()[0], None)
                put(as_before=True)
                lib.scan_root(rid)
                self.assertEqual(saved(), ['HCC-001'] * 2)
        method = pydicom.dcmread(path).DeidentificationMethod
        for tags in (dict(PatientName='HCC-999', PatientID='HCC-999'), dict(DeidentificationMethod=method[::-1])):
            put(as_before=True, **tags)                 # of the same size and time
            self.assertEqual(os.stat(path).st_size, stat.st_size)
            self.assertEqual(saved(), [None, None])
        put(as_before=True)

        # an original with these UIDs: the study is not listed in the collection up to its next scan
        folder = os.path.join(self.tmp, 'pacs')
        os.makedirs(folder)
        ds = pydicom.dcmread(path)
        ds.PatientName, ds.PatientID, ds.PatientIdentityRemoved = 'PRIVATE^SYNTH', 'RAW999', None
        ds.PixelData = bytes(len(ds.PixelData))
        ds.save_as(os.path.join(folder, '1.dcm'))
        other = lib.add_root(folder)[0]
        lib.scan_root(other)
        page.reload()
        self.assertNotIn(rid, dict(page.model.rows[page.model.row_of(uid)]['locations']))
        with mock.patch.object(page, '_tell') as told:
            self.assertIsNone(self.table(win._save_measurements))
        self.assertEqual(told.call_args[0][0], page._tr('lib_ms_elsewhere').format(n=1))
        lib.scan_root(rid)
        self.assertEqual(saved(), ['HCC-001'] * 2)      # it does not show what was measured
        ds.PixelData = pydicom.dcmread(path).PixelData
        ds.save_as(os.path.join(folder, '1.dcm'))
        lib.scan_root(other)
        lib.scan_root(rid)
        self.assertEqual(saved(), [None, None])         # now it does
        ds.PixelData = bytes(len(ds.PixelData))
        ds.save_as(os.path.join(folder, '1.dcm'))
        lib.scan_root(other)
        lib.scan_root(rid)
        self.as_v412()
        self.assertEqual(saved(), [None, None])         # which it was is not known
        lib.remove_root(other)
        lib.scan_root(rid)
        self.assertEqual(saved(), ['HCC-001'] * 2)

    def test_nothing_was_measured(self):
        self.open()
        told = []
        with mock.patch.object(self.win.library_page, '_tell', side_effect=lambda *a: told.append(a[0])):
            self.assertIsNone(self.table(self.win._save_measurements))
        self.assertEqual(told, [dv.tr('lib_ms_none')])


if __name__ == '__main__':
    unittest.main()
