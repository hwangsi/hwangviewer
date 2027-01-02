"""Tests for the viewer's study tabs (the real main window).  Needs PyQt6; no display.

    python -m unittest discover -s tests
"""

import os
import shutil
import sys
import tempfile
import time
import unittest
from pathlib import Path
from unittest import mock

import pydicom
from pydicom.uid import generate_uid

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    from PyQt6.QtCore import QEvent, QMimeData, QPoint, QPointF, Qt, QUrl
    from PyQt6.QtGui import QDragEnterEvent, QDragLeaveEvent, QDragMoveEvent, QDropEvent, QMouseEvent, QWheelEvent
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QApplication, QMenu, QMessageBox, QToolButton
    import dicom_viewer as dv
    import hv_library_ui
    HAVE_QT = True
except ImportError:
    HAVE_QT = False

from hv_library import Library                      # noqa: E402
from make_dicom import write_b_value, write_file, write_mixed, write_study     # noqa: E402
from qt_cleanup import close_viewer                 # noqa: E402
from qt_wait import Waits, until_idle               # noqa: E402


def path_in(path, folder):
    return os.path.realpath(path).startswith(os.path.realpath(folder) + os.sep)


@unittest.skipUnless(HAVE_QT, "PyQt6 is not installed")
class ViewerTabTests(Waits, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv[:1])

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='hvtabs-')
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        # The window keeps its index, settings and logs below these two: point
        # them at the temporary folder, never at the real ones.
        patch = mock.patch.dict(os.environ, {
            'LOCALAPPDATA': os.path.join(self.tmp, 'local'),
            'APPDATA': os.path.join(self.tmp, 'roaming')})
        patch.start()
        self.addCleanup(patch.stop)
        # A library file exported next to the program is used instead of the
        # per-user one: the program folder is a temporary one here as well.
        self.program = os.path.join(self.tmp, 'program')
        patch = mock.patch.object(dv, '_program_dir', lambda: Path(self.program))
        patch.start()
        self.addCleanup(patch.stop)

        # The texts the tests look for are Korean, whatever the viewer on this PC is set to.
        patch = mock.patch.object(dv.LocaleManager.instance(), '_lang', 'ko')
        patch.start()
        self.addCleanup(patch.stop)
        self.data = os.path.join(self.tmp, 'data')
        self.a = os.path.join(self.data, 'a')
        self.b = os.path.join(self.data, 'b')
        self.c = os.path.join(self.data, 'c')
        self.uid_a, self.series_a = write_study(
            self.a, series=[(1, 'T2', 4), (2, 'DWI', 4), (3, 'ADC', 4)],
            patient_name='KIM^YOUNGHEE', patient_id='A1', modality='MR', study_date='20261224')
        self.uid_b, _ = write_study(
            self.b, series=[(1, 'Axial', 5), (2, 'Coronal', 3)],
            patient_name='이철수', patient_id='B2', modality='CT', study_date='20261220')
        self.uid_c, _ = write_study(
            self.c, series=[(1, 'Pre', 2), (2, 'Post', 2)],
            patient_name='PARK^MINSU', patient_id='C3', modality='CT', study_date='20261101')

        self.win = dv.DicomViewer()
        self.addCleanup(close_viewer, self.win)
        self.win.showNormal()
        self.win.resize(1400, 900)
        self.pump(0.05)

    def wait_idle(self):
        until_idle(self.win.library_page)

    def titles(self):
        """Tab titles without the library tab."""
        tabs = self.win._tabs
        return [tabs.tabText(i) for i in range(tabs.count()) if tabs.tabData(i) != 'library']

    def current_title(self):
        return self.win._tabs.tabText(self.win._tabs.currentIndex())

    def on_library(self):
        return self.win._stack.currentWidget() is self.win.library_page

    def click_tab(self, session):
        self.win._tabs.setCurrentIndex(self.win._tab_index(session))
        self.pump(0.05)

    def open_study(self, uid, series_uid=''):
        """Open a study from the library list, as Enter on its row does."""
        page = self.win.library_page
        src = page.model.index(page.model.row_of(uid), 0)
        page.table.selectRow(page.proxy.mapFromSource(src).row())
        self.pump(0.1)
        page.open_current(series_uid)
        self.pump(0.1)

    # ── opening ───────────────────────────────────────────────
    def test_each_study_gets_a_tab_and_keeps_what_was_set_up_in_it(self):
        win = self.win
        self.assertEqual(self.titles(), ['뷰어'])                 # the empty tab
        self.assertTrue(win._load_path(self.a))
        self.assertEqual(self.titles(), ['KIM YOUNGHEE · MR · 2026-12-24'])   # it was filled, not added to
        tab_a = win._session
        self.assertEqual((len(win._series_list), win.viewer_grid._mode), (3, '2x2'))
        panel = win.viewer_grid.panels[1]
        panel.wl, panel.ww, panel.zoom, panel.idx = 111.0, 222.0, 2.0, 3
        panel._render()
        win.viewer_grid._activate(panel)
        win.sync_manager.ctrl_toggle(win.viewer_grid.panels[0])
        win.sync_manager.ctrl_toggle(win.viewer_grid.panels[2])
        self.assertTrue(any(p._pixel_cache for p in tab_a.grid.panels))

        self.assertTrue(win._load_path(self.b))
        tab_b = win._session
        self.assertIsNot(tab_b, tab_a)
        self.assertEqual(self.titles(), ['KIM YOUNGHEE · MR · 2026-12-24', '이철수 · CT · 2026-12-20'])
        self.assertEqual(self.current_title(), '이철수 · CT · 2026-12-20')
        self.assertIs(win._stack.currentWidget(), tab_b.page)
        self.assertEqual((len(win._series_list), win.viewer_grid._mode), (2, '1x2'))
        self.assertFalse(win.sync_manager.is_active)             # sync groups are per tab
        # Decoded slices of the tab in the background were given back.
        self.assertFalse(any(p._pixel_cache for p in tab_a.grid.panels))

        self.click_tab(tab_a)
        self.assertIs(win._session, tab_a)
        self.assertIs(win._stack.currentWidget(), tab_a.page)
        self.assertEqual((len(win._series_list), win.viewer_grid._mode), (3, '2x2'))
        self.assertIs(win.viewer_grid.panels[1], panel)
        self.assertEqual((panel.wl, panel.ww, panel.zoom, panel.idx), (111.0, 222.0, 2.0, 3))
        self.assertIs(win.viewer_grid.active_panel, panel)
        self.assertTrue(win.sync_manager.is_active)
        self.assertIn('1-3 / 3', win._page_action.text())
        panel._navigate_slice(-1)                                # scrolling decodes again
        self.assertEqual(panel.idx, 2)
        self.assertIsNotNone(panel._disp_pix)

    def test_opening_what_is_already_open_goes_to_its_tab(self):
        win = self.win
        win._load_path(self.a)
        tab_a = win._session
        win.viewer_grid.panels[0].zoom = 3.0
        win._load_path(self.b)
        self.assertTrue(win._load_path(self.a))
        self.assertIs(win._session, tab_a)
        self.assertEqual(len(self.titles()), 2)
        self.assertEqual(win.viewer_grid.panels[0].zoom, 3.0)    # not loaded again

        # The folder changed on disk: the same tab is loaded again.
        write_study(self.a, series=[(9, 'Late', 2)], study_uid=self.uid_a,
                    patient_name='KIM^YOUNGHEE', patient_id='A1', modality='MR',
                    study_date='20261224')
        self.assertTrue(win._load_path(self.a))
        self.assertIs(win._session, tab_a)
        self.assertEqual(len(self.titles()), 2)
        self.assertEqual(len(win._series_list), 4)

    def test_a_folder_that_cannot_be_read_leaves_the_tabs_alone(self):
        win = self.win
        win._load_path(self.a)
        empty = os.path.join(self.tmp, 'empty')
        os.makedirs(empty)
        with open(os.path.join(empty, 'notes.dcm'), 'wb') as f:
            f.write(b'not dicom at all' * 50)
        with mock.patch.object(QMessageBox, 'warning', return_value=None):
            self.assertFalse(win._load_path(empty))
        self.assertEqual(self.titles(), ['KIM YOUNGHEE · MR · 2026-12-24'])
        self.assertEqual(len(win._series_list), 3)

    def test_several_dropped_folders_open_one_tab_each(self):
        self.win._open_dropped([self.a, self.b, self.c])
        self.assertEqual(len(self.titles()), 3)
        self.assertEqual(self.current_title(), 'PARK MINSU · CT · 2026-11-01')

    def test_a_folder_with_several_patients_is_named_after_the_folder(self):
        self.win._load_path(self.data)
        self.assertEqual(self.titles(), ['data (3명)'])
        self.assertEqual(len(self.win._series_list), 7)

    def test_a_new_tab_takes_over_a_layout_only_if_the_user_chose_it(self):
        win = self.win
        win._load_path(self.a)                                   # 3 series -> 2x2 by itself
        win._load_path(self.b)
        self.assertEqual(win.viewer_grid._mode, '1x2')           # fits its own 2 series
        win._change_layout('3x3')
        win._toggle_tags()                                       # overlay: annotations only
        win._load_path(self.c)
        self.assertEqual(win.viewer_grid._mode, '3x3')
        self.assertEqual(win.viewer_grid.overlay_state(), (False, True))

    # ── closing ───────────────────────────────────────────────
    def test_closing_tabs(self):
        win = self.win
        win._load_path(self.a)
        tab_a = win._session
        win._load_path(self.b)
        tab_b = win._session
        win._load_path(self.c)
        self.click_tab(tab_b)
        win._close_current_tab()                                 # Ctrl+W: on to the tab at its right
        self.assertEqual(self.titles(), ['KIM YOUNGHEE · MR · 2026-12-24', 'PARK MINSU · CT · 2026-11-01'])
        self.assertEqual(self.current_title(), 'PARK MINSU · CT · 2026-11-01')
        self.assertNotIn(tab_b, win._sessions)
        self.assertEqual(win._stack.indexOf(tab_b.page), -1)

        win._close_session(tab_a)                                # a tab in the background
        self.assertEqual(self.current_title(), 'PARK MINSU · CT · 2026-11-01')
        self.assertEqual(len(win._series_list), 2)

        win._close_current_tab()                                 # the last one
        self.assertEqual(self.titles(), ['뷰어'])
        self.assertEqual(win._series_list, [])
        self.assertFalse(self.on_library())                      # no folders registered: stay here
        self.assertEqual(win.viewer_grid._mode, '1x1')
        win._close_current_tab()                                 # the empty tab cannot be closed
        self.assertEqual(self.titles(), ['뷰어'])
        self.assertTrue(win._load_path(self.a))                  # and it is used again
        self.assertEqual(self.titles(), ['KIM YOUNGHEE · MR · 2026-12-24'])

    def test_at_the_tab_limit_the_longest_unused_tab_can_make_room(self):
        win = self.win
        with mock.patch.object(dv, '_MAX_STUDY_TABS', 2):
            win._load_path(self.a)
            win._load_path(self.b)
            with mock.patch.object(QMessageBox, 'question',
                                   return_value=QMessageBox.StandardButton.No) as ask:
                self.assertFalse(win._load_path(self.c))
            self.assertIn('KIM YOUNGHEE', ask.call_args[0][2])
            self.assertEqual(len(self.titles()), 2)
            self.assertEqual(self.current_title(), '이철수 · CT · 2026-12-20')
            with mock.patch.object(QMessageBox, 'question',
                                   return_value=QMessageBox.StandardButton.Yes):
                self.assertTrue(win._load_path(self.c))
            self.assertEqual(self.titles(), ['이철수 · CT · 2026-12-20', 'PARK MINSU · CT · 2026-11-01'])
            self.assertEqual(len(win._series_list), 2)

    def test_tabs_stay_put_while_a_study_is_loading(self):
        win = self.win
        win._load_path(self.a)
        tab_a = win._session
        win._load_path(self.b)
        tab_b = win._session
        win._loading = True                                      # as during a load
        try:
            self.assertFalse(win._load_path(self.c))
            self.click_tab(tab_a)
            self.assertIs(win._session, tab_b)
            self.assertEqual(self.current_title(), '이철수 · CT · 2026-12-20')
            win._close_current_tab()
            self.assertIn(tab_b, win._sessions)
        finally:
            win._loading = False
        self.assertEqual(len(self.titles()), 2)

    # ── with the library ──────────────────────────────────────
    def test_a_double_click_shows_the_patient_that_was_clicked(self):
        """With an arrow key before the button goes up, the next one was opened."""
        page = self.win.library_page
        page.add_folders([self.data])
        self.wait_idle()
        table, left, none = page.table, Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton
        for keys, name in (((Qt.Key.Key_Down,), None), ((Qt.Key.Key_Up,), None), ((), 'B2'),
                           ((Qt.Key.Key_Down, Qt.Key.Key_Up), 'B2')):
            self.win._close_all_sessions()
            self.win._show_library(True)
            self.pump(0.05)
            before = self.win._session
            row = page.proxy.mapFromSource(page.model.index(page.model.row_of(self.uid_b), 0)).row()
            self.assertEqual(row, 1)                        # with another patient above and below
            at = QPointF(table.visualRect(page.proxy.index(row, 3)).center())
            for kind, button in (('Press', left), ('Release', none), ('DblClick', left), (keys, None), ('Release', none)):
                if button is None:
                    for key in keys:
                        QTest.keyClick(table, key)
                    continue
                QApplication.sendEvent(table.viewport(), QMouseEvent(
                    getattr(QEvent.Type, 'MouseButton' + kind), at, QPointF(table.viewport().mapToGlobal(at.toPoint())),
                    left, button, Qt.KeyboardModifier.NoModifier))
            self.pump(0.1)
            if name is None:
                self.assertTrue(self.on_library())
                self.assertTrue(self.win._session is before)
                self.assertIsNone(self.win._session.source)
                continue
            self.assertFalse(self.on_library())
            self.assertEqual(self.win._session.source.split('@')[0], f'study:{self.uid_b}')
            shown = self.win.viewer_grid.panels[0].series[0][1]
            self.assertEqual((shown.PatientID, shown.StudyInstanceUID), (name, self.uid_b))
            self.assertIn('이철수', self.current_title())

    def test_library_studies_open_in_tabs_and_w_switches(self):
        win, page = self.win, self.win.library_page
        win._show_library(True)
        page.add_folders([self.data])
        self.wait_idle()
        self.assertEqual(page.model.rowCount(), 3)
        open_study = self.open_study

        open_study(self.uid_a)
        tab_a = win._session
        self.assertFalse(self.on_library())
        self.assertTrue(tab_a.source.startswith(f"study:{self.uid_a}@"))
        self.assertEqual(self.titles(), ['KIM YOUNGHEE · MR · 2026-12-24'])

        win.toggle_library()                                     # W
        self.assertTrue(self.on_library())
        self.assertEqual(win._tabs.tabData(win._tabs.currentIndex()), 'library')
        self.assertFalse(any(a.isEnabled() for a in win._viewer_actions()))
        open_study(self.uid_b)
        self.assertEqual(len(self.titles()), 2)
        win.toggle_library()
        win.toggle_library()                                     # back to the tab that was showing
        self.assertEqual(self.current_title(), '이철수 · CT · 2026-12-20')
        self.assertTrue(all(a.isEnabled() for a in win._viewer_actions()))

        # Opening A again from the list, at one of its series: its tab, that series active.
        win.toggle_library()
        open_study(self.uid_a, self.series_a[2])
        self.assertIs(win._session, tab_a)
        self.assertEqual(len(self.titles()), 2)
        active = win.viewer_grid.active_panel
        self.assertEqual(str(active.series[0][1].SeriesInstanceUID), self.series_a[2])

        # Enter on a selection of several studies: one tab each.
        win.toggle_library()
        page.table.selectAll()
        self.pump(0.1)
        page.open_selected()
        self.pump(0.1)
        self.assertEqual(len(self.titles()), 3)

        # Closing the last tab goes back to the list.
        for session in list(win._sessions):
            win._close_session(session)
        self.assertEqual(self.titles(), ['뷰어'])
        self.assertTrue(self.on_library())
        self.assertEqual(win._tabs.tabData(win._tabs.currentIndex()), 'library')

    def test_exporting_next_to_the_program_leaves_the_open_tabs_alone(self):
        win, page = self.win, self.win.library_page
        win._show_library(True)
        page.add_folders([self.data])
        self.wait_idle()
        self.open_study(self.uid_a)
        tab_a = win._session
        panel = win.viewer_grid.panels[0]
        panel.wl, panel.zoom = 77.0, 1.5
        win.toggle_library()

        # Exported into the program's folder, the window carries on in that file.
        dest = os.path.join(self.program, dv.PORTABLE_NAME)
        self.assertEqual(page.export_library(dest), dest)
        self.wait_idle()
        self.assertEqual(page._library.db_path, dest)
        self.assertEqual(page.model.rowCount(), 3)
        self.assertEqual(self.titles(), ['KIM YOUNGHEE · MR · 2026-12-24'])

        # The study that was open is still known as open: its tab, as it was.
        self.open_study(self.uid_a)
        self.assertIs(win._session, tab_a)
        self.assertEqual(len(self.titles()), 1)
        self.assertEqual((panel.wl, panel.zoom), (77.0, 1.5))
        # ...and another one opens from the new file into a tab of its own.
        win.toggle_library()
        self.open_study(self.uid_b)
        self.assertEqual(self.titles(), ['KIM YOUNGHEE · MR · 2026-12-24', '이철수 · CT · 2026-12-20'])

    def press_c(self):
        """C in the viewer -> the popup it opens (None if it opened nothing)."""
        win = self.win
        win.activateWindow()
        panel = win.viewer_grid.active_panel
        if panel is not None:
            panel.setFocus()
        self.pump(0.1)
        if win.isActiveWindow() and panel is not None:
            QTest.keyClick(panel, Qt.Key.Key_C)          # the key itself, through the shortcut
        else:
            win._close_ask_action.trigger()
        self.pump(0.05)
        return QApplication.activePopupWidget()

    def test_taking_a_study_out_of_a_collection_closes_its_tab(self):
        page = self.win.library_page
        page.add_folders([self.a, self.b])
        self.wait_idle()
        src = {r['name']: r['id'] for r in page._library.roots()}
        rid, _problem = page.new_collection('set', os.path.join(self.tmp, 'home'))
        page.add_to_collection([self.uid_a, self.uid_b], rid)
        while page.copier.busy():
            self.pump(0.02)
        self.wait_idle()
        page._trash = lambda path: shutil.rmtree(path) or True       # never the real recycle bin

        for view in (('root', rid), ('root', src[os.path.basename(self.a)])):
            page._view = page.proxy.view = view
            page._refilter()
            self.open_study(self.uid_a)
        page._view = page.proxy.view = ('root', rid)
        page._refilter()
        self.open_study(self.uid_b)
        self.assertEqual(len(self.titles()), 3)       # the copy of a, a itself, the copy of b
        self.win._show_library(True)
        page.take_out(rid, [self.uid_a])
        self.assertEqual([s.source for s in self.win._sessions],
                         [f'study:{self.uid_a}@{src[os.path.basename(self.a)]}',
                          f'study:{self.uid_b}@{rid}'])
        self.assertTrue(self.on_library())
        page.delete_collection(rid)
        self.assertEqual(len(self.win._sessions), 1)
        self.assertTrue(self.on_library())
        self.assertFalse([k for k in dv._header_cache if k.endswith(f'@{rid}')])

    def test_a_study_open_in_the_viewer_is_moved_to_a_sub_collection(self):
        page = self.win.library_page
        page.add_folders([self.a])
        self.wait_idle()
        rid, _problem = page.new_collection('set', os.path.join(self.tmp, 'home'))
        page.add_to_collection([self.uid_a], rid)
        while page.copier.busy():
            self.pump(0.02)
        self.wait_idle()
        self.assertEqual(page.make_folder(('root', rid), '간'), '')
        page._view = page.proxy.view = ('root', rid)
        page._refilter()
        self.open_study(self.uid_a)
        self.assertEqual(self.win._session.source, f'study:{self.uid_a}@{rid}')
        page.move_studies([self.uid_a], rid, '간')             # its files have other paths now
        self.assertEqual([s.source for s in self.win._sessions], [None])
        self.open_study(self.uid_a)
        self.assertEqual(self.win._session.source, f'study:{self.uid_a}@{rid}')
        self.assertTrue(all(os.sep + '간' + os.sep in p for p in page.library().study_files(self.uid_a, rid)))
        panel = self.win.viewer_grid.active_panel
        self.assertIsNotNone(panel._get_pixel(0))

    def test_a_copy_is_seen_from_the_viewer(self):
        """It goes on whatever is on the screen; without this it looked as if it had stopped."""
        page, button = self.win.library_page, self.win._work_btn
        title = self.win.windowTitle()
        seen = []
        page.working.connect(lambda short, _full: seen.append((short, button.isHidden(), self.win.windowTitle())))
        page.add_folders([self.a])
        self.wait_idle()
        self.assertEqual(seen, [])                              # a scan is not told there
        rid, _problem = page.new_collection('set', os.path.join(self.tmp, 'home'))
        self.open_study(self.uid_a)
        self.assertFalse(self.on_library())
        page._on_copy_progress(rid, 4567, 10000)
        page._on_scan_progress(rid, 1, 5)
        page._on_copy_progress(rid, 4568, 10000)
        self.assertEqual([s for s, *_x in seen], ['복사 중 45%'])
        self.assertTrue(button.isVisible())
        self.assertEqual(button.text(), '복사 중 45%')
        self.assertEqual(button.toolTip(), '복사 중: set  4,567 / 10,000')
        self.assertTrue(self.win.windowTitle().endswith('복사 중 45%'))
        width = button.width()
        page._on_copy_progress(rid, 10000, 10000)
        self.pump(0.02)
        self.assertEqual(button.width(), width)
        button.click()
        self.assertTrue(self.on_library())
        seen.clear()
        page.add_to_collection([self.uid_a], rid)
        while page.copier.busy():
            self.pump(0.02)
        self.wait_idle()
        self.assertEqual(seen[-1][0], '')
        self.assertTrue(button.isHidden())
        self.assertEqual(self.win.windowTitle(), title)

    def test_a_case_whose_diagnosis_is_hidden(self):
        page = self.win.library_page
        page.add_folders([self.data])
        self.wait_idle()
        rid, _ = page.new_collection('Cases', os.path.join(self.tmp, 'home'), purpose='teaching')
        page.add_to_collection([self.uid_a], rid)
        end = time.time() + 20
        while page.copier.busy() and time.time() < end:
            self.pump(0.02)
        self.wait_idle()
        named = lambda s: 'Test study' in s.tip                                     # noqa: E731

        def overlay(session):
            """What the panels of a tab write over the images."""
            out = []
            real = dv.DicomPanel._corner_text                                       # (made before, or now)
            with mock.patch.object(dv.DicomPanel, '_corner_text',
                                   lambda *a: out.append(real(*a)) or out[-1]):
                for p in session.grid.panels:
                    p.grab()
            self.assertGreaterEqual(len(out), sum(bool(p.series) for p in session.grid.panels))
            return str(out)
        page._library.set_setting('hide_diagnoses', '1')
        page.reload()
        self.open_study(self.uid_a)                         # from 'All studies': the folder's
        page._view = page.proxy.view = ('root', rid)
        page.reload()
        self.pump(0.1)
        self.win._show_library(True)
        self.open_study(self.uid_a)                         # the collection's
        folder, case = self.win._sessions
        self.assertNotEqual(folder.source, case.source)
        self.assertTrue(named(folder) and 'Test study' in overlay(folder))
        self.assertFalse(named(case) or 'Test study' in overlay(case))
        self.assertIn('T2', overlay(case))
        case.grid.set_layout('2x2' if case.grid._mode != '2x2' else '1x3')
        self.assertNotIn('Test study', overlay(case))
        page.hide_diagnoses(False)
        self.assertTrue(named(case) and 'Test study' in overlay(case))
        page.hide_diagnoses(True)
        self.assertFalse(named(case) or 'Test study' in overlay(case))
        self.assertTrue(named(folder) and 'Test study' in overlay(folder))

    def test_a_thumbnail_opens_from_the_folder_it_is_of(self):
        """A teaching case that is in its original folder as well.  Just after another view was
        chosen the thumbnails are still those of the case, whose diagnosis is hidden.  The other
        way round, when they are those of the original, it has been hidden by now."""
        page = self.win.library_page
        page.add_folders([self.data])
        self.wait_idle()
        home = os.path.join(self.tmp, 'home')
        rid, _ = page.new_collection('Cases', home, purpose='teaching')
        page.add_to_collection([self.uid_a], rid)
        end = time.time() + 20
        while page.copier.busy() and time.time() < end:
            self.pump(0.02)
        self.wait_idle()
        page._library.set_setting('hide_diagnoses', '1')
        folder = next(r for r in page._roots if r != rid)

        def row(uid):
            return page.proxy.mapFromSource(page.model.index(page.model.row_of(uid), 0)).row()
        for how in ('double click', 'menu', 'no longer there', 'taken out'):
            for seen, other in ((rid, ('quick', 'all')), (folder, ('root', rid))):
                if seen != rid and how in ('no longer there', 'taken out'):
                    continue
                with self.subTest(how, seen=seen):
                    self.win._close_all_sessions()
                    self.win._show_library(True)
                    page._show_view(('root', seen))
                    page.reload()
                    page.table.selectRow(row(self.uid_a))
                    self.pump(0.2)
                    self.assertEqual(page._series_sig[:2], (self.uid_a, seen))
                    item = page.series.item(0)
                    page._show_view(other)
                    page.table.selectRow(row(self.uid_b) if other[0] == 'quick' else 0)
                    self.assertEqual(page._series_sig[:2], (self.uid_a, seen))              # for another 70 ms
                    before, said = self.win._session, []
                    page.message.connect(said.append)
                    gone = mock.patch.object(page._library, 'root_online', lambda r: r != rid) \
                        if how == 'no longer there' else \
                        mock.patch.dict(page.model.rows[page.model.row_of(self.uid_a)], locations=[(folder, 12)]) \
                        if how == 'taken out' else mock.patch.dict({})
                    with gone:
                        if how == 'menu':
                            with mock.patch.object(QMenu, 'exec', lambda menu, _at: menu.actions()[0]):
                                page._series_menu(page.series.visualItemRect(item).center())
                        else:
                            page.series.itemDoubleClicked.emit(item)
                    page.message.disconnect(said.append)
                    if how in ('no longer there', 'taken out'):         # and not from the other folder
                        self.assertTrue(self.on_library())
                        self.assertTrue(self.win._session is before and before.source is None)
                        self.assertEqual(said, [dv.tr('lib_msg_offline').format(name='Cases')
                                                if how == 'no longer there' else dv.tr('lib_msg_gone')])
                        continue
                    now = self.win._session
                    self.assertEqual(now.source, f'study:{self.uid_a}@{rid}')
                    self.assertTrue(now.grid.hiding)
                    self.assertNotIn('Test study', now.tip)
                    self.assertTrue(all(path_in(path, home) for panel in now.grid.panels for path, _ds in panel.series))
        # Nothing hidden: from the folder of the thumbnail, both ways.
        page.hide_diagnoses(False)
        for seen, other in ((rid, folder), (folder, rid)):
            self.win._close_all_sessions()
            self.win._show_library(True)
            page._show_view(('root', seen))
            page.table.selectRow(row(self.uid_a))
            self.pump(0.2)
            page._show_view(('root', other))
            page.series.itemDoubleClicked.emit(page.series.item(0))
            self.assertEqual(self.win._session.source, f'study:{self.uid_a}@{seen}')
        # A study of the view before that is not in the collection.
        page.hide_diagnoses(True)
        self.win._close_all_sessions()
        self.win._show_library(True)
        page._show_view(('root', folder))
        page.table.selectRow(row(self.uid_b))
        self.pump(0.2)
        page._show_view(('root', rid))
        said = []
        page.message.connect(said.append)
        page.series.itemDoubleClicked.emit(page.series.item(0))
        self.assertTrue(self.on_library())
        self.assertEqual(said, [dv.tr('lib_msg_gone')])

    def test_a_hidden_case_is_opened_from_its_collection_or_not_at_all(self):
        """The original of a teaching case is in the library as well, and a tab opened from there
        shows the answer.  The copies are gone, or their drive is: the scan knows it or not yet,
        and the list, which waits for the second press of a double click, or not yet."""
        page, left = self.win.library_page, Qt.MouseButton.LeftButton
        page.add_folders([self.data])
        self.wait_idle()
        folder = next(iter(page._roots))
        rid, _ = page.new_collection('Cases', os.path.join(self.tmp, 'home'), purpose='teaching')
        page.add_to_collection([self.uid_a, self.uid_b], rid)
        self.pump_until(lambda: not page.copier.busy())
        self.wait_idle()
        page._show_view(('root', folder))
        self.open_study(self.uid_a)
        panel = self.win.viewer_grid.active_panel
        self.win.marks.put([panel._new_mark('text', [[20.0, 20.0]], text='THE ANSWER')])
        page.hide_diagnoses(True)
        cases, away = page._roots[rid]['path'], os.path.join(self.tmp, 'away')
        copies = page._library.study_files(self.uid_a, rid)
        self.assertEqual(len(copies), 12)

        def place():
            index = page.proxy.mapFromSource(page.model.index(page.model.row_of(self.uid_a), 1))
            return page.table.visualRect(index).center()

        def second_press():
            QTest.mouseDClick(page.table.viewport(), left, pos=place())
            QTest.mouseRelease(page.table.viewport(), left, pos=place())

        def with_the_other():
            page.table.selectAll()
            QTest.keyClick(page.table, Qt.Key.Key_Return)

        def menu(show, pos):
            with mock.patch.object(QMenu, 'exec', lambda menu, _at: menu.actions()[0]):
                show(pos)
        thumbnail = lambda: page.series.visualItemRect(page.series.item(0)).center()            # noqa: E731
        ways = {'double click': second_press,
                'Enter': lambda: QTest.keyClick(page.table, Qt.Key.Key_Return),
                'two at once': with_the_other,
                'button': lambda: page.open_btn.click(),
                'menu': lambda: menu(page._study_menu, place()),
                'thumbnail': lambda: page.series.itemDoubleClicked.emit(page.series.item(0)),
                'menu of a thumbnail': lambda: menu(page._series_menu, thumbnail())}

        def move(there):
            """The copies of the case, or all of the collection."""
            if state.startswith('drive'):
                os.rename(*((cases, away) if there else (away, cases)))
            else:
                for n, path in enumerate(copies):
                    os.rename(*((path, f'{away}-{n}') if there else (f'{away}-{n}', path)))

        def tabs():
            return [s for s in self.win._sessions if s.source is not None]
        offline = dv.tr('lib_msg_offline').format(name='Cases')
        for state in ('all there', 'files', 'files, scanned', 'drive', 'drive, scanned', 'drive, list renewed'):
            for way, act in ways.items():
                with self.subTest(state, way=way):
                    self.win._close_all_sessions()
                    self.win._show_library(True)
                    dv._header_cache.clear()
                    page._show_view(('root', rid))
                    page.reload()
                    self.pump(0.2)
                    said = []
                    with mock.patch.object(QApplication, 'doubleClickInterval', lambda: 60000), \
                            mock.patch.object(QMessageBox, 'warning', lambda *a: said.append(a[2])):
                        page.table.setFocus()
                        QTest.mouseClick(page.table.viewport(), left, pos=place())
                        self.pump(0.2)
                        self.assertEqual((page._detail_uid, page._series_sig[1]), (self.uid_a, rid))
                        if state != 'all there':
                            move(True)
                        try:
                            if 'scanned' in state or 'renewed' in state:
                                page.rescan([rid])
                                self.wait_idle()
                                self.assertEqual(len(page._library.study_files(self.uid_a, rid)),
                                                 12 if state.startswith('drive') else 0)
                                self.assertTrue(page._refresh_timer.isActive())        # the list is as it was
                            if 'renewed' in state:
                                page.reload()
                                QTest.mouseClick(page.table.viewport(), left, pos=place())     # on a new row
                                self.pump(0.2)
                                self.assertEqual(page._series_sig[1:3], (rid, False))
                                self.assertEqual(page.series.count(), 3)
                                if way == 'menu of a thumbnail':
                                    with mock.patch.object(QMenu, 'exec') as asked:    # there is none
                                        page._series_menu(thumbnail())
                                    asked.assert_not_called()
                                    self.assertEqual(tabs(), [])
                                    continue
                            page.message.connect(said.append)
                            act()
                            page.message.disconnect(said.append)
                            self.pump(0.3)
                            for tab in tabs():
                                self.assertIn(tab.source, (f'study:{self.uid_a}@{rid}', f'study:{self.uid_b}@{rid}'))
                                self.assertTrue(tab.grid.hiding)
                                self.assertNotIn('Test study', tab.tip)
                                for panel in [p for p in tab.grid.panels if p.series]:
                                    self.assertNotIn('Test study', str(panel._corner_text(panel._get_ds())))
                                    self.assertFalse([m for m in panel.annotations() if m['type'] == 'text'])
                                    for path, ds in panel.series:
                                        self.assertTrue(path_in(path, cases), path)
                                        self.assertEqual(f'study:{ds.StudyInstanceUID}@{rid}', tab.source)
                            others = [t for t in tabs() if t.source.startswith(f'study:{self.uid_b}@')]
                            self.assertEqual(len(others), way == 'two at once' and not state.startswith('drive'))
                            self.assertEqual(len(tabs()) - len(others), state == 'all there')
                            if state != 'all there':
                                self.assertIn({'files': dv.tr('lib_msg_gone'),
                                               'files, scanned': dv.tr('lib_msg_gone')}.get(state, offline), said)
                                self.assertTrue(self.on_library() or others)
                            if state == 'files, scanned':                   # the list knows it now
                                self.assertEqual(page.proxy.rowCount(), 1)
                        finally:
                            if state != 'all there':
                                move(False)
                                page.rescan([rid])
                                self.wait_idle()
        # Nor is the folder of the original shown in the Explorer.
        state, shown, said = 'drive', [], []
        page._show_view(('root', rid))
        page.message.connect(said.append)
        with mock.patch.object(hv_library_ui.QDesktopServices, 'openUrl', lambda url: shown.append(url.toLocalFile())):
            for there in (True, False):
                page.reload()
                page.table.selectRow(page.proxy.mapFromSource(page.model.index(page.model.row_of(self.uid_a), 0)).row())
                self.pump(0.2)
                page.reveal_btn.click()
                self.assertEqual(len(shown), 1)
                if there:
                    self.assertTrue(path_in(shown[0], cases))
                    move(True)
                    page.rescan([rid])
                    self.wait_idle()
        self.assertIn(offline, said)
        # ...nor a folder that is not there any more, or not with these files.
        move(False)
        page.rescan([rid])
        self.wait_idle()
        for state, why in (('drive', offline), ('files, scanned', dv.tr('lib_msg_gone'))):
            page.reload()
            page.table.selectRow(page.proxy.mapFromSource(page.model.index(page.model.row_of(self.uid_a), 0)).row())
            self.pump(0.2)
            said.clear()
            move(True)
            if state != 'drive':
                with mock.patch.object(page, 'refresh'):                    # the list is behind
                    page.rescan([rid])
                    self.wait_idle()
            page.reveal_btn.click()
            self.assertEqual((len(shown), said[-1]), (1, why))
            move(False)
            page.rescan([rid])
            self.wait_idle()
        # While several are opened the copies of the last one go, and the list hears of it.
        page._show_view(('root', rid))
        page.reload()
        page.table.selectAll()
        page.table.selectionModel().setCurrentIndex(
            page.proxy.mapFromSource(page.model.index(page.model.row_of(self.uid_a), 0)),
            page.table.selectionModel().SelectionFlag.NoUpdate)
        self.pump(0.2)
        said.clear()

        def between(_paths, key, _series, _picture):
            self.assertEqual(key, f'study:{self.uid_b}@{rid}')
            move(True)
            page._library.scan_root(rid)
            page.reload()
        page.open_files.connect(between)
        page.open_selected()
        page.open_files.disconnect(between)
        self.assertIn(dv.tr('lib_msg_gone'), said)
        self.assertNotIn(dv.tr('lib_msg_regrouped'), said)
        self.assertEqual([t.source for t in tabs() if t.source.startswith(f'study:{self.uid_a}@')], [])
        page.message.disconnect(said.append)
        move(False)
        page._library.scan_root(rid)
        state = 'drive'
        move(True)
        page.rescan([rid])
        self.wait_idle()
        # Not hidden, the original is opened when the copy cannot be, as from any folder.
        page.hide_diagnoses(False)
        self.win._close_all_sessions()
        self.win._show_library(True)
        self.open_study(self.uid_a)
        self.assertEqual([t.source for t in tabs()], [f'study:{self.uid_a}@{folder}'])
        self.assertIn('THE ANSWER', str(self.win.viewer_grid.active_panel.annotations()))
        # Hidden again while the thumbnails are those of the original: they are not any more.
        self.win._show_library(True)
        self.assertEqual(page._series_sig[1], folder)
        page.hide_diagnoses(True)
        self.assertEqual(page._series_sig[1:3], (rid, False))

    def test_files_that_were_moved_are_read_where_they_are_now(self):
        """As many files as before, in another subfolder: neither the headers that were kept nor
        the open tab are of any use."""
        page = self.win.library_page
        page.add_folders([self.data])
        self.wait_idle()
        page._show_view(('quick', 'all'))
        for closed, name in ((True, 'a2'), (False, 'a3')):
            self.open_study(self.uid_a)
            session = self.win._session
            if closed:
                self.win._close_all_sessions()
            self.win._show_library(True)
            os.rename(self.a, os.path.join(self.data, name))
            self.a = os.path.join(self.data, name)
            page.rescan()
            self.wait_idle()
            page.reload()
            self.open_study(self.uid_a)
            now = self.win._session
            if not closed:
                self.assertIs(now, session)
            paths = [path for panel in now.grid.panels for path, _ds in panel.series]
            self.assertEqual(len(paths), 12)
            self.assertTrue(all(path_in(path, self.a) for path in paths), paths[:1])
            self.assertTrue(all(p._raw_pix is not None for p in now.grid.panels if p.series))
        with mock.patch.object(dv.DicomViewer, '_scan_headers') as read:      # nothing has changed
            self.win._show_library(True)
            now.grid.panels[0].zoom = 2.5
            self.open_study(self.uid_a)
            self.assertIs(self.win._session, now)
            self.assertEqual(now.grid.panels[0].zoom, 2.5)                    # as it was left
            self.win._close_all_sessions()
            self.open_study(self.uid_a)
            self.assertEqual(len(self.win._series_list), 3)
        read.assert_not_called()

    def test_what_the_overlay_leaves_out(self):
        ds = pydicom.Dataset()
        ds.StudyDescription, ds.ProtocolName, ds.SeriesDescription = 'HCC follow-up', 'Liver HCC', 'Arterial'
        self.assertIn('HCC follow-up', str(dv.build_overlay(ds, 0, 1)))
        self.assertIn('Liver HCC', str(dv.build_overlay(ds, 0, 1)))
        self.assertNotIn('HCC', str(dv.build_overlay(ds, 0, 1, True)))
        self.assertIn('Arterial', str(dv.build_overlay(ds, 0, 1, True)))

    def test_slices_being_read_ahead_do_not_keep_a_copy_from_the_bin(self):
        page = self.win.library_page
        page.add_folders([self.a])
        self.wait_idle()
        rid, _problem = page.new_collection('set', os.path.join(self.tmp, 'home'))
        page.add_to_collection([self.uid_a], rid)
        while page.copier.busy():
            self.pump(0.02)
        self.wait_idle()
        reading, tries = [], []

        def slow_read(path):
            reading.append(path)
            time.sleep(0.5)
            reading.remove(path)
            return None, None

        def trash(path):                              # Windows does not move an open file
            tries.append(path)
            if any(p.startswith(path + os.sep) for p in reading):
                return False
            shutil.rmtree(path)
            return True
        page._trash = trash
        for closed_before in (False, True):           # with its tab open, and just closed
            page._view = page.proxy.view = ('root', rid)
            page._refilter()
            self.open_study(self.uid_a)
            with mock.patch.object(dv, 'read_pixels', slow_read):
                panel = self.win.viewer_grid.panels[0]
                panel._reset_pixel_cache()
                panel._schedule_prefetch()
                self.pump(0.1)
                self.assertTrue([p for p in reading if os.sep + 'home' + os.sep in p])
                if closed_before:
                    self.win._close_session(self.win._session)
                self.assertTrue(page.take_out(rid, [self.uid_a]))
            self.assertEqual((len(tries), reading), (1, []))
            del tries[:]
            page.add_to_collection([self.uid_a], rid)
            while page.copier.busy():
                self.pump(0.02)
            self.wait_idle()

    def test_c_asks_to_close_this_patient_or_all_of_them(self):
        win = self.win
        self.assertEqual(win._close_ask_action.shortcut().toString(), 'C')
        self.assertIsNone(self.press_c())                    # nothing is open: nothing to ask
        for path in (self.a, self.b, self.c):
            win._load_path(path)
        tab_a, tab_b, tab_c = win._sessions
        self.click_tab(tab_b)

        menu = self.press_c()
        self.assertEqual([a.text() for a in menu.actions()],
                         ['이 환자만 닫기\tC', '모든 환자 닫기 (3)\tA'])
        QTest.keyClick(menu, Qt.Key.Key_Escape)              # changed my mind
        self.pump(0.05)
        self.assertEqual(win._sessions, [tab_a, tab_b, tab_c])

        QTest.keyClick(self.press_c(), Qt.Key.Key_C)         # C, C: this patient only
        self.pump(0.05)
        self.assertIsNone(QApplication.activePopupWidget())
        self.assertEqual(win._sessions, [tab_a, tab_c])
        self.assertIs(win._session, tab_c)                   # the tab to the right is showing
        self.assertIs(win.focusWidget(), win.viewer_grid.active_panel)   # arrow keys go on working

        QTest.keyClick(self.press_c(), Qt.Key.Key_Return)    # Enter takes the first choice
        self.pump(0.05)
        self.assertEqual(win._sessions, [tab_a])

        menu = self.press_c()                                # one study left: "all" is greyed out
        self.assertFalse(menu.actions()[1].isEnabled())
        QTest.keyClick(menu, Qt.Key.Key_A)
        self.pump(0.05)
        self.assertEqual(win._sessions, [tab_a])
        QTest.keyClick(menu, Qt.Key.Key_Escape)
        self.pump(0.05)

        win._load_path(self.b)
        win._load_path(self.c)
        win._loading = True                                  # not while a study is loading
        win._close_ask_action.trigger()
        self.assertIsNone(QApplication.activePopupWidget())
        win._loading = False
        QTest.keyClick(self.press_c(), Qt.Key.Key_A)         # C, A: every patient
        self.pump(0.05)
        self.assertEqual(self.titles(), ['뷰어'])

        # On the library page the letter belongs to the search box.
        win._load_path(self.a)
        win._show_library(True)
        self.assertFalse(win._close_ask_action.isEnabled())
        win._close_ask_action.trigger()
        self.assertIsNone(QApplication.activePopupWidget())
        self.assertEqual(len(self.titles()), 1)

    def test_no_two_commands_have_the_same_keys(self):
        """Qt would ignore the keys of both."""
        actions = {id(a): a for a in self.win.findChildren(type(self.win._library_action))}.values()
        keys = [k.toString() for a in actions for k in a.shortcuts() if not k.isEmpty()]
        self.assertIn('Ctrl+Alt+S', keys)
        self.assertEqual(sorted(k for k in set(keys) if keys.count(k) > 1), [])

    def test_tab_shortcuts(self):
        win = self.win
        win._load_path(self.a)
        win._load_path(self.b)
        order = [win._tabs.tabData(i) for i in range(win._tabs.count())]
        win._step_tab(1)                                         # past the last tab: the library
        self.assertTrue(self.on_library())
        win._step_tab(1)
        self.assertIs(win._session, order[1])
        self.assertFalse(self.on_library())
        win._step_tab(-1)
        self.assertTrue(self.on_library())
        win._step_tab(-1)
        self.assertIs(win._session, order[2])
        close = next(a for a in win.findChildren(type(win._library_action)) if a.text() == 'Close Tab')
        self.assertEqual(close.shortcut().toString(), 'Ctrl+W')
        close.trigger()
        self.assertEqual(self.titles(), ['KIM YOUNGHEE · MR · 2026-12-24'])

    def wheel(self, widget, at, turned):
        self.app.sendEvent(widget, QWheelEvent(
            QPointF(at), QPointF(widget.mapToGlobal(at)), QPoint(), QPoint(0, turned), Qt.MouseButton.NoButton,
            Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False))

    def test_the_wheel_over_the_tabs_leaves_the_study_on_screen(self):
        """Paging through the images with the wheel, the mouse gets up to the tabs: the viewer
        went to the library by itself."""
        win, tabs = self.win, self.win._tabs
        win._load_path(self.a)
        first = win._session
        win._load_path(self.b)
        places = [tabs.tabRect(i).center() for i in range(tabs.count())] + [
            QPoint(tabs.width() - 5, tabs.height() // 2)]
        for session in (win._session, first):
            self.click_tab(session)                                 # (a click goes there, as ever)
            self.assertIs(win._session, session)
            for at in places:
                for turned in (120, -120, 360, -360, *[30] * 8, *[-30] * 8):
                    self.wheel(tabs, at, turned)
                    self.assertEqual((win._session is session, self.on_library()), (True, False), (at, turned))
        panel = win.viewer_grid.panels[0]
        idx = panel.idx
        self.wheel(panel, panel.rect().center(), 120)
        self.assertEqual(panel.idx, idx - 1)

    # ── series dragged from the list on the left ──────────────
    def dragged(self, kind, panel, mime, at=None):
        at = at or panel.rect().center()
        if kind is QDragLeaveEvent:
            event = QDragLeaveEvent()
        else:
            event = kind(QPointF(at) if kind is QDropEvent else at, Qt.DropAction.CopyAction, mime,
                         Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
            event.ignore()
        {QDragEnterEvent: panel.dragEnterEvent, QDragMoveEvent: panel.dragMoveEvent,
         QDragLeaveEvent: panel.dragLeaveEvent, QDropEvent: panel.dropEvent}[kind](event)
        return event

    def mime_of(self, row, sidebar=None):
        """What the list hands over when this row is dragged."""
        lw, given = (sidebar or self.win.sidebar).lw, []

        class Drag(dv.QDrag):
            def exec(self, action):
                given.append((self.mimeData(), self.pixmap(), self.hotSpot(), action))

        lw.setCurrentRow(row)
        with mock.patch.object(dv, 'QDrag', Drag):
            lw.startDrag(Qt.DropAction.CopyAction)
        (mime, picture, spot, action), = given
        size = picture.deviceIndependentSize()
        self.assertEqual((size.width(), size.height(), spot, action), (96, 96, QPoint(48, 48), Qt.DropAction.CopyAction))
        copy = QMimeData()                  # (the drag takes its own along)
        for name in mime.formats():
            copy.setData(name, mime.data(name))
        return copy

    def shown(self):
        return [str(p.series[0][1].SeriesDescription) if p.series else None for p in self.win.viewer_grid.panels]

    def aimed(self):
        return [i for i, p in enumerate(self.win.viewer_grid.panels) if p.aimed]

    def test_a_series_is_dragged_onto_a_panel(self):
        win = self.win
        win._load_path(self.a)
        grid, panels = win.viewer_grid, win.viewer_grid.panels
        self.assertEqual((self.shown(), grid.active_panel), (['T2', 'DWI', 'ADC', None], panels[0]))
        adc = self.mime_of(2)
        # What a drop would do is seen before: in the panel under the mouse, and in no other.
        for n in (1, 3):                                    # one with images, and an empty one
            self.assertTrue(self.dragged(QDragEnterEvent, panels[n], adc).isAccepted())
            self.assertEqual(self.aimed(), [n])
            self.assertTrue(self.dragged(QDragMoveEvent, panels[n], adc).isAccepted())
            green = panels[n].grab().toImage()
            box = panels[n].letterbox() or panels[n].rect()
            at = QPointF(box.left() + 2, box.center().y()) * green.devicePixelRatio()
            self.assertEqual(green.pixelColor(at.toPoint()).getRgb()[:3], (79, 191, 115))
            self.dragged(QDragLeaveEvent, panels[n], adc)
            self.assertEqual(self.aimed(), [])
        self.assertEqual(self.shown(), ['T2', 'DWI', 'ADC', None])
        # There, not in the one that was active.
        for n, then in ((3, ['T2', 'DWI', 'ADC', 'ADC']), (0, ['ADC', 'DWI', 'ADC', 'ADC'])):
            self.dragged(QDragEnterEvent, panels[n], adc)
            event = self.dragged(QDropEvent, panels[n], adc)
            self.assertEqual((event.isAccepted(), event.dropAction()), (True, Qt.DropAction.CopyAction))
            self.assertEqual((self.shown(), grid.active_panel, self.aimed()), (then, panels[n], []))
            self.assertEqual(win.sidebar.lw.currentRow(), 2)
        self.assertEqual(win._stack.currentWidget(), win._session.page)

    def test_what_is_not_a_series_of_this_tab_is_not_taken(self):
        win = self.win
        win._load_path(self.a)
        other = win._session.sidebar
        foreign = self.mime_of(1, other)            # (this tab has a row 1 as well)
        win._load_path(self.b)
        panel, before = win.viewer_grid.panels[0], self.shown()
        broken = []
        for said in (b'', b'x', b'0', win.sidebar.lw._sign.encode(), f'{win.sidebar.lw._sign}2'.encode(),
                     f'{win.sidebar.lw._sign}-1'.encode(), b'\xff\xfe'):
            broken.append(QMimeData())
            broken[-1].setData(win.sidebar.lw.MIME, said)
        text = QMimeData()
        text.setText('0')
        for mime in (foreign, text, *broken):
            for kind in (QDragEnterEvent, QDragMoveEvent):
                self.assertFalse(self.dragged(kind, panel, mime).isAccepted())
            self.dragged(QDropEvent, panel, mime)
            self.assertEqual((self.shown(), self.aimed()), (before, []))
        # Files and folders are, as ever.
        files, opened = QMimeData(), []
        files.setUrls([QUrl.fromLocalFile(self.c)])
        for kind in (QDragEnterEvent, QDragMoveEvent):
            self.assertTrue(self.dragged(kind, panel, files).isAccepted())
        self.assertEqual(self.aimed(), [])
        with mock.patch.object(win, '_open_dropped', opened.append):
            self.dragged(QDropEvent, panel, files)
        self.assertEqual([[os.path.normpath(p) for p in x] for x in opened], [[os.path.normpath(self.c)]])
        # Nor while something else is being loaded into the tab.
        mime = self.mime_of(1)
        win._loading = True
        self.dragged(QDropEvent, panel, mime)
        win._loading = False
        self.assertEqual(self.shown(), before)

    def test_dropped_where_panels_lie_over_each_other(self):
        """It goes to the one whose image is seen there."""
        win = self.win
        win._load_path(self.a)
        grid = win.viewer_grid
        grid.set_image_offset(-150, 0)
        left, right = grid.panels[:2]
        mime = self.mime_of(2)
        for wanted, below in ((left, right), (right, left)):
            wanted.raise_()
            shared = wanted.letterbox().translated(wanted.pos()).intersected(below.letterbox().translated(below.pos()))
            self.assertGreater(shared.width(), 10)
            at = shared.center()
            self.dragged(QDragMoveEvent, below, mime, at - below.pos())
            self.assertTrue(wanted.aimed and not below.aimed)
            before = below.series
            self.dragged(QDropEvent, below, mime, at - below.pos())
            self.assertEqual(str(wanted.series[0][1].SeriesDescription), 'ADC')
            self.assertIs(grid.active_panel, wanted)
            self.assertIs(below.series, before)
            wanted.load_series(win._series_list[0][1])

    def test_the_list_was_filled_again_while_a_series_was_dragged(self):
        """The row that was taken hold of can be a series of another patient by then."""
        win = self.win
        win._load_path(self.a)
        grid, held = win.viewer_grid, self.mime_of(1)
        self.assertTrue(self.dragged(QDragEnterEvent, grid.panels[3], held).isAccepted())
        shutil.rmtree(self.a)
        write_study(self.a, series=[(1, 'New-1', 2), (2, 'New-2', 2), (3, 'New-3', 2)],
                    patient_name='SOMEBODY^ELSE', patient_id='N9', modality='MR', study_date='20261225')
        self.assertTrue(win._load_path(self.a))
        self.assertIs(win.viewer_grid, grid)
        then = self.shown()
        self.assertEqual(then, ['New-1', 'New-2', 'New-3', None])
        for kind in (QDragMoveEvent, QDropEvent):
            self.assertFalse(self.dragged(kind, grid.panels[3], held).isAccepted())
            self.assertEqual((self.shown(), self.aimed()), (then, []))
        # What is taken hold of now goes there; opened again unchanged, the list is the same.
        held = self.mime_of(1)
        self.assertTrue(win._load_path(self.a))
        self.dragged(QDropEvent, grid.panels[3], held)
        self.assertEqual(self.shown(), [*then[:3], 'New-2'])
        # Nor does the list of a tab that has been closed come back in that of another.
        signs = {win.sidebar.lw._sign}
        for _ in range(5):
            win._close_all_sessions()
            win._load_path(self.a)
            self.assertNotIn(win.sidebar.lw._sign, signs)
            signs.add(win.sidebar.lw._sign)

    def test_the_view_changes_while_a_series_is_dragged(self):
        win = self.win
        win._load_path(self.b)
        other = win._session
        win._load_path(self.a)
        session, grid = win._session, win.viewer_grid
        before = self.shown()
        for away in (lambda: win._show_library(True), lambda: self.click_tab(other)):
            held, panel = self.mime_of(2), grid.panels[1]
            self.dragged(QDragMoveEvent, panel, held)
            self.assertTrue(panel.aimed)
            away()
            self.assertFalse(panel.aimed)                   # (perhaps it is let go somewhere else)
            for kind in (QDragMoveEvent, QDropEvent):       # still on its way to the panel that was there
                self.assertFalse(self.dragged(kind, panel, held).isAccepted())
            self.click_tab(session)
            self.assertEqual((self.shown(), self.aimed()), (before, []))
        # Another layout: the panels are others, too.
        held, panel = self.mime_of(2), grid.panels[1]
        self.dragged(QDragMoveEvent, panel, held)
        win._change_layout('1x1')
        self.dragged(QDragLeaveEvent, panel, held)
        for kind in (QDragMoveEvent, QDropEvent):
            self.assertFalse(self.dragged(kind, panel, held).isAccepted())
        self.assertEqual((self.shown(), self.aimed()), (['T2'], []))
        # Something is being loaded: nothing is offered that would not be done.
        held, win._loading = self.mime_of(2), True
        self.assertFalse(self.dragged(QDragEnterEvent, grid.panels[0], held).isAccepted())
        self.assertEqual(self.aimed(), [])
        win._loading = False
        self.dragged(QDragMoveEvent, grid.panels[0], held)
        win._loading = True
        self.dragged(QDropEvent, grid.panels[0], held)
        win._loading = False
        self.assertEqual((self.shown(), self.aimed()), (['T2'], []))

    def test_a_series_asked_for_in_the_library_is_the_one_that_is_active(self):
        """Also when the panels do not show the series in their order any more."""
        win, page = self.win, self.win.library_page
        page.add_folders([self.data])
        self.wait_idle()

        def ask(n, shown, at):
            self.win._show_library(True)
            self.open_study(self.uid_a, self.series_a[n])
            self.assertFalse(self.on_library())
            active = win.viewer_grid.active_panel
            self.assertEqual((str(active.series[0][1].SeriesInstanceUID), win.sidebar.lw.currentRow()),
                             (self.series_a[n], n))
            self.assertEqual((self.shown(), win.viewer_grid.panels.index(active)), (shown, at))
        ask(0, ['T2', 'DWI', 'ADC', None], 0)
        ask(2, ['T2', 'DWI', 'ADC', None], 2)
        panels = win.viewer_grid.panels
        win._show_series(2, panels[0])
        ask(1, ['ADC', 'DWI', 'ADC', None], 1)
        win._show_series(2, panels[3])
        ask(2, ['ADC', 'DWI', 'ADC', 'ADC'], 3)         # the active one of several
        win.viewer_grid._activate(panels[1])
        ask(2, ['ADC', 'DWI', 'ADC', 'ADC'], 0)
        panels[0].wl = 77.0
        ask(2, ['ADC', 'DWI', 'ADC', 'ADC'], 0)
        self.assertEqual(panels[0].wl, 77.0)            # left as it was
        win.viewer_grid._activate(panels[3])
        ask(0, ['ADC', 'DWI', 'ADC', 'T2'], 3)          # nowhere to be seen: in the active one
        # Two pages of two; one panel.
        win._change_layout('1x2')
        win._load_current_page()
        ask(2, ['ADC', 'ADC'], 0)
        win._show_series(0, win.viewer_grid.panels[1])
        ask(0, ['ADC', 'T2'], 1)
        win._change_layout('1x1')
        ask(1, ['DWI'], 0)

    def test_whose_series_they_are_in_a_folder_of_several_patients(self):
        win = self.win
        win._load_path(self.data)
        lw = win.sidebar.lw
        for i, (_label, pairs) in enumerate(win._series_list):
            name, pid = {'A1': ('KIM YOUNGHEE', 'A1'), 'B2': ('이철수', 'B2'),
                         'C3': ('PARK MINSU', 'C3')}[pairs[0][1].PatientID]
            self.assertEqual([x.strip() for x in lw.item(i).text().split('\n')[-2:]], [name, pid])
        self.assertEqual(win.sidebar.study_info.text(), 'data (3명)')
        win._load_path(self.a)
        self.assertNotIn('KIM', win.sidebar.lw.item(0).text())      # one patient: above the list
        self.assertIn('YOUNGHEE', win.sidebar.study_info.text())

    def test_a_series_with_the_files_of_several_patients(self):
        """Programs that give everybody the same UIDs: no row may have the name of one and the
        images of another."""
        win, folder = self.win, os.path.join(self.data, 'mixed')
        study, series = generate_uid(), generate_uid()

        def write(name, series, who, b, number=1):
            pid, patient, born = who
            write_b_value(os.path.join(folder, name), b, 2, study_uid=study, series_uid=series, series_number=number,
                          patient_id=pid, patient_name=patient, birth_date=born)

        def rows():
            lw = win.sidebar.lw
            return [[x.strip() for x in lw.item(i).text().split('\n')[2:]] for i in range(lw.count())]
        first, second = ('X1', 'FIRST^ONE', '19700101'), ('X2', 'SECOND^TWO', '19800101')
        write('a', series, first, 0)
        write('b', series, second, 1000)
        self.assertTrue(win._load_path(folder))
        self.assertEqual(rows(), [['FIRST ONE', 'X1'], ['SECOND TWO', 'X2']])
        self.assertEqual(win.sidebar.study_info.text(), 'mixed (2명)')
        for panel, (pid, name, _born) in zip(win.viewer_grid.panels, (first, second)):
            self.assertIsNone(panel.dwi_info)
            self.assertEqual({str(ds.PatientID) for _path, ds in panel.series}, {pid})
            self.assertEqual(panel._corner_text(panel._get_ds())[0][0], name)
        write('c', generate_uid(), ('X3', 'THIRD^THREE', '19900101'), 0, 2)
        self.assertTrue(win._load_path(folder))
        self.assertEqual(rows(), [['FIRST ONE', 'X1'], ['SECOND TWO', 'X2'], ['THIRD THREE', 'X3']])
        self.assertEqual(win.sidebar.study_info.text(), 'mixed (3명)')
        self.assertIn('mixed (3명)', win._tabs.tabText(win._tab_index(win._session)))
        # nobody is said to be somebody
        write('a', series, ('', '', ''), 0)
        self.assertTrue(win._load_path(folder))
        self.assertEqual(rows(), [['Anonymous'], ['SECOND TWO', 'X2'], ['THIRD THREE', 'X3']])
        self.assertEqual(win.sidebar.study_info.text(), 'mixed (2명)')
        write('d', series, first, 0)
        self.assertTrue(win._load_path(folder))
        self.assertEqual(sorted(rows()), [['Anonymous'], ['FIRST ONE', 'X1'], ['SECOND TWO', 'X2'], ['THIRD THREE', 'X3']])

    def test_a_picture_in_the_library_opens_the_patient_it_is_of(self):
        """Two patients with the same UIDs are one series there, with the middle file as its picture;
        opened they are two."""
        win, page = self.win, self.win.library_page
        for name, sizes in (('second', (1, 2)), ('first', (3, 1))):
            with self.subTest(name):
                folder, study, series = os.path.join(self.data, name), generate_uid(), generate_uid()
                k = 0
                for pid, n in zip(('X1', 'X2'), sizes):
                    for _ in range(n):
                        k += 1
                        write_file(os.path.join(folder, f'{k}.dcm'), study_uid=study, series_uid=series, patient_id=pid,
                                   patient_name=f'{name}^{pid}', instance_number=k, series_description=name)
                rid = page._library.add_root(folder)[0]
                page._library.scan_root(rid)
                win._show_library(True)
                page._show_view(('root', rid))
                page.reload()
                page.table.selectRow(0)
                self.pump_until(lambda: page.series.count() and folder in page.series.item(0).data(hv_library_ui._PICTURE))
                item, = (page.series.item(i) for i in range(page.series.count()))
                picture = item.data(hv_library_ui._PICTURE)
                wanted = {'second': 'X2', 'first': 'X1'}[name]
                self.assertEqual(str(pydicom.dcmread(picture).PatientID), wanted)
                for other in (None, 0, 1):                          # whichever was active before
                    if other is not None:
                        win.viewer_grid._activate(win.viewer_grid.panels[other])
                        win._show_library(True)
                    page.series.itemDoubleClicked.emit(item)
                    panel = win.viewer_grid.active_panel
                    self.assertEqual({str(ds.PatientID) for _path, ds in panel.series}, {wanted})
                    row = win.sidebar.lw.currentRow()
                    self.assertIs(win._series_list[row][1], panel.series)
                    self.assertIn(wanted, win.sidebar.lw.item(row).text())
                    self.assertEqual(len(win._series_list), 2)
                # it is not there any more: none of them is said to be the one
                win.viewer_grid._activate(win.viewer_grid.panels[1])
                win._focus_series(series, os.path.join(folder, 'gone.dcm'))
                self.assertIs(win.viewer_grid.active_panel, win.viewer_grid.panels[1])
                self.assertEqual(win.statusBar().currentMessage(), dv.tr('series_of_several'))
        # the menu of the picture is another way
        with mock.patch.object(hv_library_ui, 'QMenu') as menu:
            menu.return_value.exec.return_value = opens = object()
            menu.return_value.addAction.side_effect = [opens, object()]
            win._show_library(True)
            win._session.grid._activate(win._session.grid.panels[1])
            page._series_menu(page.series.visualItemRect(page.series.item(0)).center())
        self.assertEqual({str(ds.PatientID) for _path, ds in win.viewer_grid.active_panel.series}, {'X1'})

    def test_a_picture_is_kept_under_the_file_it_was_made_from(self):
        """When there are more files another is in the middle, and it may be another patient's."""
        page, folder = self.win.library_page, os.path.join(self.data, 'grows')
        study, series = generate_uid(), generate_uid()

        def write(k, pid):
            path = os.path.join(folder, f'{k}.dcm')
            write_file(path, study_uid=study, series_uid=series, patient_id=pid, patient_name=pid, instance_number=k)
            if pid:
                ds = pydicom.dcmread(path)
                ds.PixelData = (4095 - ds.pixel_array).astype('<u2').tobytes()
                ds.save_as(path)
        shown = []
        for files in (((1, ''),), ((2, 'X2'), (3, 'X2'))):
            for file in files:
                write(*file)
            rid = page._library.add_root(folder)[0]
            page._library.scan_root(rid)
            self.win._show_library(True)
            page._show_view(('root', rid))
            page.reload()
            page.table.selectRow(0)
            self.pump_until(lambda: page.series.count() and page.series.item(0).data(hv_library_ui._PICTURE).endswith(
                f'{files[0][0]}.dcm') and all(job.done() for job in page._thumb_jobs))
            self.pump(0.1)
            shown.append(page.series.item(0).icon().pixmap(100, 100).toImage())
        self.assertNotEqual(shown[0], shown[1])

    def test_what_one_patient_and_nobody_look_like(self):
        """A study that does not say whose it is, beside one that does: the list tells which is which."""
        win, folder = self.win, os.path.join(self.data, 'beside')
        for k, who in enumerate((dict(patient_id='X1', patient_name='FIRST^ONE'),
                                 dict(patient_id='', patient_name='', birth_date='')), 1):
            write_study(os.path.join(folder, str(k)), series=((k, 'T2', 1),), **who)
        self.assertTrue(win._load_path(folder))
        rows = [win.sidebar.lw.item(i).text() for i in range(win.sidebar.lw.count())]
        self.assertEqual([('FIRST ONE' in row, 'Anonymous' in row) for row in rows], [(True, False), (False, True)])
        self.assertTrue(win._session.title.startswith('FIRST ONE'))
        shutil.rmtree(os.path.join(folder, '2'))
        self.assertTrue(win._load_path(folder))
        self.assertNotIn('FIRST ONE', win.sidebar.lw.item(0).text())

    def test_what_the_regression_list_opens(self):
        win = self.win
        write_mixed(self.data)
        for folder, title, sizes in (('mixed', 'mixed (3명)', [1, 5, 5, 5]), ('nouids', 'NOUID DAYS', [5, 5]),
                                     ('copies', 'copies (2명)', [3, 3])):
            self.assertTrue(win._load_path(os.path.join(self.data, folder)))
            self.assertEqual(win._session.title.split(' · ')[0], title)
            self.assertEqual(sorted(len(pairs) for _label, pairs in win._series_list), sizes)

    def test_one_patient_whose_name_is_written_in_two_ways(self):
        win, folder = self.win, os.path.join(self.data, 'ways')
        study, series = generate_uid(), generate_uid()
        for k, (pid, name) in enumerate((('', ''), ('000123', 'KIM^MIN'), ('123', '김민')), 1):
            write_file(os.path.join(folder, f'{k}.dcm'), study_uid=study, series_uid=series, instance_number=k,
                       series_number=9, patient_id=pid, patient_name=name, birth_date='20000101')
            write_file(os.path.join(folder, f'{k}b.dcm'), study_uid=study, series_uid=generate_uid(),
                       series_number=k, patient_id=pid, patient_name=name, birth_date='20000101')
        self.assertTrue(win._load_path(folder))
        self.assertEqual([len(pairs) for _label, pairs in win._series_list], [1, 1, 1, 3])
        self.assertEqual([x.split()[0] for x in win.sidebar.study_info.text().split('\n')[:2]], ['KIM^MIN', '000123'])
        self.assertTrue(win._session.title.startswith('KIM MIN · '))                # not those of the first file: it has none
        self.assertEqual([win.sidebar.lw.item(i).text().count('KIM') for i in range(4)], [0] * 4)

    def test_the_mouse_drags_a_series_out_of_the_list(self):
        win, begun = self.win, []
        win._load_path(self.a)
        lw = win.sidebar.lw
        places = [lw.visualItemRect(lw.item(i)).center() for i in range(3)]
        with mock.patch.object(lw, 'startDrag', lambda _a: begun.append(lw.currentRow())):
            QTest.mousePress(lw.viewport(), Qt.MouseButton.LeftButton, pos=places[1])
            QTest.mouseMove(lw.viewport(), places[1] + QPoint(4, 0))        # a click that is not steady
            self.assertEqual(begun, [])
            for x in (30, 60):
                QTest.mouseMove(lw.viewport(), places[1] + QPoint(x, 0))
            QTest.mouseRelease(lw.viewport(), Qt.MouseButton.LeftButton, pos=places[1])
        self.assertEqual(begun[:1], [1])
        win.viewer_grid._activate(win.viewer_grid.panels[3])
        for click in (QTest.mouseClick, QTest.mouseDClick):                             # as ever
            click(lw.viewport(), Qt.MouseButton.LeftButton, pos=places[0])
        self.assertEqual(self.shown(), ['T2', 'DWI', 'ADC', 'T2'])

    # ── toolbar ───────────────────────────────────────────────
    def test_no_button_of_the_toolbar_is_hidden(self):
        """Its rows go by the widths of the buttons, and 'Series 1-4 / 4 (p1/1)' is a wider
        one than the 'Series -' of an empty tab."""
        win = self.win
        win._load_path(self.a)
        series = win._series_list
        wanted = [a for a in win._all_tb_actions if not a.isSeparator()]
        larger = 0
        for width in [*range(1100, 2100, 50), *range(2100, 5000, 200)]:
            win.resize(width, 900)
            for n in (0, 3, 120, 0):
                win._series_list = series * (n // 3)
                win._update_page_label()
                for _ in range(2):              # (a real window is laid out after the first)
                    self.app.processEvents()
                seen = [a for tb in win._dynamic_toolbars if tb.isVisible() for a in tb.actions()
                        if not a.isSeparator() and tb.widgetForAction(a).isVisible()]
                self.assertEqual([a.text() for a in seen], [a.text() for a in wanted], (width, n))
            larger += win._tb_font_applied > win._toolbar_params()['font_px']
        self.assertGreater(larger, 0)                       # (letters that grew to fill one row, too)
        win._series_list = series


    def test_the_arrow_beside_the_page_stays_where_it_is(self):
        """From 'Series 9-9 / 12 (p9/12)' to 'Series 10-10 / 12 (p10/12)'."""
        win = self.win
        win._load_path(self.a)
        win._change_layout('1x1')
        series, arrows = win._series_list, []
        for width in (1400, 3400):                          # (in larger letters)
            win.resize(width, 900)
            places = set()
            for n in (4, 40):
                win._series_list, win._series_page = series * n, 0
                win._update_page_label()
                self.app.processEvents()
                for page in range(3 * n):
                    win._series_page = page
                    win._update_page_label()
                    self.app.processEvents()
                    button = next(b for tb in win._dynamic_toolbars if (b := tb.widgetForAction(win._page_action)))
                    after = next(b for b in button.parent().findChildren(QToolButton)
                                 if b.isVisible() and b.y() == button.y() and b.x() > button.x())
                    self.assertGreaterEqual(button.width(), button.sizeHint().width())
                    places.add((n, min(b.x() for b in button.parent().findChildren(QToolButton)
                                       if b.isVisible() and b.x() > button.x()), after.y()))
            self.assertEqual(len(places), 2, places)        # one for each number of series
            arrows.append(places)
        if win.width() == width:                            # (Windows makes no window wider than the screen)
            self.assertNotEqual(*arrows)
        win._series_list, win._series_page = series, 0

    # ── what a study is not shown without ─────────────────────
    def case(self, purpose='teaching', name='Cases'):
        """The study a in a collection as well, which is shown -> (folder, collection)"""
        page = self.win.library_page
        page.add_folders([self.data])
        self.wait_idle()
        folder = next(iter(page._roots))
        rid, problem = page.new_collection(name, os.path.join(self.tmp, 'home'), purpose=purpose)
        self.assertEqual(problem, '')
        page.add_to_collection([self.uid_a], rid)
        self.pump_until(lambda: not page.copier.busy())
        self.wait_idle()
        page._show_view(('root', rid))
        self.pump(0.1)
        return folder, rid

    def test_a_tab_stays_hidden_when_its_collection_is_taken_off_the_list(self):
        page = self.win.library_page
        folder, rid = self.case()
        page.hide_diagnoses(True)
        self.open_study(self.uid_a)
        case, path = self.win._session, page._roots[rid]['path']
        told = case.study
        hidden = lambda: (case.grid.hiding, 'Test study' in case.tip)                      # noqa: E731
        self.assertEqual((hidden(), case.source), ((True, False), f'study:{self.uid_a}@{rid}'))
        page.remove_folder(rid)
        self.assertEqual(hidden(), (True, False))
        self.assertEqual(told.in_library, (self.uid_a, rid))
        # The next one, in which nothing is hidden, is not taken for it.
        page.new_collection('Another', os.path.join(self.tmp, 'home'))
        page.hiding_changed.emit()
        self.assertEqual(hidden(), (True, False))
        # The original is another tab, in which it is not hidden, as before.
        self.win._show_library(True)
        page._show_view(('root', folder))
        self.open_study(self.uid_a)
        self.assertIsNot(self.win._session, case)
        self.assertFalse(self.win._session.grid.hiding)
        # The collection comes back, and its diagnoses are shown.
        page.add_folders([path])
        self.wait_idle()
        self.assertEqual(hidden(), (True, False))
        page.hide_diagnoses(False)
        self.assertEqual(hidden(), (False, True))

    def test_its_collection_is_taken_off_the_list_in_another_window(self):
        """And another folder or collection with the same study is added there, before this
        window knows of it."""
        page = self.win.library_page
        for kind in ('folder', 'teaching'):
            with self.subTest(kind):
                _folder, rid = self.case(name=f'Cases of {kind}')
                page.hide_diagnoses(True)
                self.open_study(self.uid_a)
                case = self.win._session
                window = Library(page._library.db_path)
                self.addCleanup(window.close)
                window.remove_root(rid)
                where = tempfile.mkdtemp(dir=self.tmp)
                if kind == 'folder':
                    shutil.copytree(self.a, os.path.join(where, 'a'))
                    other = window.add_root(where)[0]
                    window.scan_root(other)
                else:
                    other = window.create_collection('Another', where, purpose='teaching')
                self.assertNotEqual(other, rid)
                self.win._show_library(True)
                self.assertEqual(page._only_root(), rid)            # (it does not know yet)
                self.assertEqual(page._library.study_files(self.uid_a, rid), [])
                said = []
                page.message.connect(said.append)
                with mock.patch.object(hv_library_ui, '_ExportDialog') as window_, \
                        mock.patch.object(QMessageBox, 'exec'):
                    page.export_studies_dialog([self.uid_a], rid)
                    page.reload()
                    page.export_studies_dialog([self.uid_a], rid)   # (from a menu that was open)
                window_.assert_not_called()                         # nothing of the other one
                self.assertEqual((case.grid.hiding, 'Test study' in case.tip), (True, False))
                self.win._close_all_sessions()
                page.hide_diagnoses(False)

    def test_shown_again_without_any_teaching_collection_on_the_list(self):
        page = self.win.library_page
        _folder, rid = self.case()
        page.hide_diagnoses(True)
        self.open_study(self.uid_a)
        case = self.win._session
        page.remove_folder(rid)
        self.assertTrue(case.grid.hiding)
        page.hide_diagnoses(False)
        self.assertFalse(case.grid.hiding)

    def test_what_is_hidden_no_longer_when_the_collection_is_for_something_else(self):
        page = self.win.library_page
        _folder, rid = self.case()
        page.hide_diagnoses(True)
        self.open_study(self.uid_a)
        page.set_purpose(rid, 'general')
        self.assertFalse(self.win._session.grid.hiding)

    def test_a_study_whose_files_are_gone(self):
        """The scan has not seen it yet.  It is opened from another folder that has it; if there
        is none, the user is told, no tab with unreadable images opens, and the folder is read."""
        page, said = self.win.library_page, []
        page.message.connect(said.append)
        folder, rid = self.case('general')
        gone, tabs = dv.tr('lib_msg_gone'), lambda: [s.source for s in self.win._sessions if s.source]
        patch = mock.patch.object(QMessageBox, 'warning')
        box = patch.start()                                 # (it would wait for an answer)
        self.addCleanup(patch.stop)
        for path in page._library.study_files(self.uid_a, rid):
            os.remove(path)
        self.open_study(self.uid_a)
        self.assertEqual((tabs(), gone in said), ([f'study:{self.uid_a}@{folder}'], False))
        self.wait_idle()
        self.assertEqual(page._library.study_files(self.uid_a, rid), [])            # it was read again
        self.win._close_all_sessions()
        page._show_view(('root', folder))
        some = page._library.study_files(self.uid_b, folder)
        for path in some[:-1]:                              # one is left: that one is opened
            os.remove(path)
        for left in (some[-1:], some):
            self.assertTrue(hv_library_ui._any_there(left))
        self.assertFalse(hv_library_ui._any_there(some[:-1]))
        self.open_study(self.uid_b)
        self.assertEqual((tabs(), gone in said), ([f'study:{self.uid_b}@{folder}'], False))
        self.win._close_all_sessions()
        shutil.rmtree(self.c)
        self.open_study(self.uid_c)
        self.assertEqual((tabs(), said[-1]), ([], gone))
        self.wait_idle()
        self.assertEqual(page.model.row_of(self.uid_c), -1)
        box.assert_not_called()
        # Nor is a folder shown in the Explorer that is not there any more.
        page.table.selectRow(page.proxy.mapFromSource(page.model.index(page.model.row_of(self.uid_a), 0)).row())
        self.pump(0.1)
        shutil.rmtree(self.a)
        said.clear()
        with mock.patch.object(hv_library_ui.QDesktopServices, 'openUrl') as shown:
            page.reveal_btn.click()
            shown.assert_not_called()
        self.assertEqual(said, [gone])
        self.wait_idle()
        self.assertEqual((page.model.row_of(self.uid_a), said), (-1, [gone]))

    def test_copied_after_a_scan_has_seen_that_the_files_are_gone(self):
        """The list does not know it yet: the user is told."""
        page, said = self.win.library_page, []
        _folder, rid = self.case('general')
        target, _ = page.new_collection('Another', os.path.join(self.tmp, 'home'))
        page._show_view(('root', rid))
        self.pump(0.1)
        for path in page._library.study_files(self.uid_a, rid):
            os.remove(path)
        window = Library(page._library.db_path)
        self.addCleanup(window.close)
        window.scan_root(rid)
        page.message.connect(said.append)
        self.assertIn(rid, dict(page.model.rows[page.model.row_of(self.uid_a)]['locations']))
        page.add_to_collection([self.uid_a], target)
        self.assertEqual(said, [dv.tr('lib_msg_gone')])
        self.assertFalse(page.copier.busy())
        self.assertNotIn(rid, dict(page.model.rows[page.model.row_of(self.uid_a)]['locations']))

    def test_the_collection_is_not_connected_and_the_folder_is(self):
        """Nobody has seen yet that its drive is away: the first double click is enough."""
        page, said = self.win.library_page, []
        page.message.connect(said.append)
        folder, rid = self.case('general')
        cases = page._roots[rid]['path']
        os.rename(cases, cases + '-away')
        offline = [dv.tr('lib_msg_offline').format(name=n) for n in ('Cases', 'data', 'data, Cases', 'Cases, data')]
        self.open_study(self.uid_a)
        self.assertEqual([s.source for s in self.win._sessions], [f'study:{self.uid_a}@{folder}'])
        self.assertFalse(set(said) & set(offline))
        self.assertFalse(page._roots[rid]['online'])                                # the list knows it now
        # So it is in the Explorer: only what is away is named, if there is nothing else.
        self.win._close_all_sessions()
        self.win._show_library(True)
        page.table.selectRow(page.proxy.mapFromSource(page.model.index(page.model.row_of(self.uid_a), 0)).row())
        self.pump(0.1)
        with mock.patch.object(hv_library_ui.QDesktopServices, 'openUrl') as shown:
            page._library.check_root(folder)
            page.reveal_btn.setEnabled(True)
            page.reveal_btn.click()
            self.assertTrue(shown.call_args.args[0].toLocalFile().startswith(self.a.replace(os.sep, '/')))
            self.assertFalse(set(said) & set(offline))
        # Both away: both are named.  One away, and the files of the other gone: the one.
        os.rename(self.data, self.data + '-away')
        self.open_study(self.uid_a)
        self.assertIn(said[-1], offline[2:])
        os.rename(self.data + '-away', self.data)
        shutil.rmtree(self.a)
        page._library.check_root(folder)
        self.open_study(self.uid_a)
        self.assertEqual(said[-1], offline[0])
        self.assertEqual([s.source for s in self.win._sessions], [None])

    def test_the_crash_log_does_not_cry_wolf(self):
        """Windows says 0x8001010d to a program that reads the screen.  It is no crash."""
        path = Path(self.tmp, 'crash_log.txt')
        noise = ('Windows fatal exception: code 0x8001010d\n\nThread 0x00003a18 (most recent call first):\n'
                 '  File "threading.py", line 324 in wait\n\nCurrent thread 0x00001b2c (most recent call first):\n'
                 '  File "dicom_viewer.py", line 7570 in main\n\n').encode()
        error = '\r\n=== 2026-12-28 10:00:00  Hwang Viewer v4.9.5 ===\r\nValueError: 가\r\n'.encode()
        crash = noise.replace(b'code 0x8001010d', b'access violation')
        fatal = b'Fatal Python error: Aborted\n\n' + noise.split(b'\n\n', 1)[1]
        trace = b'Traceback (most recent call last):\n  File "x.py", line 1, in f\n    g()\nValueError: 1\n'
        for before, after in ((b'', []), (error, [error]), (crash, [crash]), (fatal, [fatal]),
                              (noise, [1]), (noise * 3, [3]), (error + noise + error, [error, 1, error[2:]]),
                              (noise + crash + noise * 2 + fatal, [1, crash, 2, fatal]),
                              (noise + trace, [1, trace]), (noise.rstrip() + b'\n' + trace + noise, [1, trace, 1]),
                              (noise.replace(b'\n', b'\r\n') + trace, [1, trace]),
                              (noise.replace(b'8001010d', b'80010108'), [noise.replace(b'8001010d', b'80010108')])):
            with self.subTest(before=before):
                path.write_bytes(before)
                dv._tidy_crash_log(path)
                self.assertEqual(path.read_bytes(), b''.join(
                    x if isinstance(x, bytes) else b'(0x8001010d from Windows, %d times: not an error)\n\n' % x
                    for x in after))
                self.assertEqual([p.name for p in Path(self.tmp).glob('crash_log*')], ['crash_log.txt'])
        path.write_bytes(noise)                             # another window has it open
        with mock.patch.object(dv.os, 'replace', side_effect=PermissionError(13, 'in use')):
            dv._tidy_crash_log(path)
        self.assertEqual((path.read_bytes(), [p.name for p in Path(self.tmp).glob('crash_log*')]),
                         (noise, ['crash_log.txt']))
        real = Path.write_bytes                             # and has just written an error there

        def written(tmp, data):
            with open(path, 'ab') as f:
                f.write(error)
            return real(tmp, data)
        with mock.patch.object(Path, 'write_bytes', written):
            dv._tidy_crash_log(path)
        self.assertEqual((path.read_bytes(), [p.name for p in Path(self.tmp).glob('crash_log*')]),
                         (noise + error, ['crash_log.txt']))
        path.unlink()
        dv._tidy_crash_log(path)
        self.assertFalse(path.exists())
        # When the program starts, before it has the file open itself.
        path = dv._app_data_dir() / 'crash_log.txt'
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_bytes(error + noise)
        with mock.patch('faulthandler.enable') as enable, mock.patch.object(dv, '_crash_file'), \
                mock.patch.object(sys, 'excepthook'):
            dv._install_crash_logging()
            dv._crash_file.close()
            enable.assert_called_once()
        self.assertEqual(path.read_bytes().count(b'most recent call'), 0)
        self.assertIn(b'ValueError', path.read_bytes())


@unittest.skipUnless(HAVE_QT, "PyQt6 is not installed")
class StringTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        # Kept: when the application goes, LocaleManager goes with it.
        cls.app = QApplication.instance() or QApplication(sys.argv[:1])

    def test_dialog_buttons_are_in_the_language_of_the_app(self):
        app = self.app
        texts = dv._ButtonTexts()
        app.installTranslator(texts)
        self.addCleanup(app.removeTranslator, texts)
        loc = dv.LocaleManager.instance()
        self.addCleanup(setattr, loc, '_lang', loc._lang)
        B = QMessageBox.StandardButton
        shown = {}
        for lang in dv._TRANSLATIONS:
            loc._lang = lang
            box = QMessageBox(QMessageBox.Icon.Question, 't', 'q', B.Ok | B.Yes | B.No | B.Cancel)
            shown[lang] = [box.button(b).text() for b in (B.Ok, B.Yes, B.No, B.Cancel)]
            box.deleteLater()
        self.assertEqual(shown['ko'], ['확인', '예(&Y)', '아니요(&N)', '취소'])
        self.assertEqual(shown['en'], ['OK', '&Yes', '&No', 'Cancel'])
        self.assertEqual([len(set(v)) for v in shown.values()], [4] * 5)
        # Everything else keeps Qt's text.
        self.assertEqual(app.translate('QPlatformTheme', 'Save'), 'Save')
        self.assertEqual(app.translate('Other', 'Cancel'), 'Cancel')

    def test_every_language_has_the_tab_strings(self):
        ref = {k for k in dv._TRANSLATIONS['ko'] if k.startswith('tab_')}
        self.assertIn('tab_limit_body', ref)
        for lang, table in dv._TRANSLATIONS.items():
            self.assertEqual({k for k in table if k.startswith('tab_')}, ref, lang)
            for key in ('status_tab_switched', 'status_loading_busy'):
                self.assertIn(key, table, lang)
            self.assertEqual(table['tab_limit_body'].count('{n}'), 1, lang)
            self.assertEqual(table['tab_limit_body'].count('{name}'), 1, lang)
            self.assertEqual(table['tab_close_every'].count('{n}'), 1, lang)


if __name__ == '__main__':
    unittest.main()
