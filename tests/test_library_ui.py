"""Tests for the library page (hv_library_ui).  Needs PyQt6; no display.

    python -m unittest discover -s tests
"""

import ast
import hashlib
import os
import re
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import Future
from datetime import date, timedelta
from unittest import mock

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    from PyQt6.QtCore import QEvent, QPoint, QPointF, Qt, QTimer
    from PyQt6.QtGui import QFocusEvent, QImage, QInputMethodEvent, QInputMethodQueryEvent, QMouseEvent
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QApplication, QInputDialog, QMenu, QMessageBox
    import hv_library_ui
    from hv_library_ui import LibraryPage
    HAVE_QT = True
except ImportError:
    HAVE_QT = False

import pydicom                                      # noqa: E402
import hv_library                                   # noqa: E402
from hv_library import Library                      # noqa: E402
from make_dicom import write_study, write_twins     # noqa: E402
from test_library import as_version                 # noqa: E402
from qt_cleanup import close_page                   # noqa: E402
from qt_wait import Waits, at_once, show_now        # noqa: E402


def _day(n):
    return (date.today() - timedelta(days=n)).strftime('%Y%m%d')


@unittest.skipUnless(HAVE_QT, "PyQt6 is not installed")
class LibraryPageTests(Waits, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv[:1])

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='hvui-')
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.data = os.path.join(self.tmp, 'reading')
        self.kim, self.kim_series = write_study(
            os.path.join(self.data, 'kim'), series=[(2, 'T2', 3), (9, 'Arterial', 4)],
            patient_name='김영희', patient_id='10458821', sex='F', modality='MR',
            study_date=_day(0), study_description='Liver MRI')
        self.lee, _ = write_study(
            os.path.join(self.data, 'lee'), series=[(2, 'Lung', 5)],
            patient_name='이철수', patient_id='10099312', sex='M', modality='CT',
            study_date=_day(3), study_description='Chest CT')
        self.old, _ = write_study(
            os.path.join(self.data, 'old'), series=[(1, 'PA', 1)],
            patient_name='PARK^MINSU', patient_id='10377140', sex='M', modality='CR',
            study_date=_day(90), study_description='Chest PA')

        self.lib = Library(os.path.join(self.tmp, 'db', 'library.db'))
        self.messages, self.opened = [], []
        strings = hv_library_ui.STRINGS['en']
        self.page = LibraryPage(self.lib, lambda k: strings.get(k, k),
                                os.path.join(self.tmp, 'thumbs'))
        self.addCleanup(close_page, self.page)
        self.page.message.connect(self.messages.append)
        self.page.open_files.connect(lambda *a: self.opened.append(a[:3]))
        self.page.resize(1400, 900)
        self.page.show()
        with at_once(self.page):
            self.page.add_folders([self.data])
            self.wait()

    def shown(self):
        proxy = self.page.proxy
        return [self.page._row_at(proxy.index(i, 0))['study_uid']
                for i in range(proxy.rowCount())]

    def select(self, uid):
        src = self.page.model.index(self.page.model.row_of(uid), 0)
        self.page.table.selectRow(self.page.proxy.mapFromSource(src).row())
        show_now(self.page)

    def stored(self, uid):
        return next(s for s in self.lib.studies() if s['study_uid'] == uid)

    def entries(self):
        """{view: (text, count)} of the tree, what is highlighted in it."""
        tree, out = self.page.tree, {}

        def walk(item):
            for k in range(item.childCount()):
                kid = item.child(k)
                out[kid.data(0, Qt.ItemDataRole.UserRole)] = (kid.text(0), kid.text(1))
                walk(kid)
        walk(tree.invisibleRootItem())
        now = tree.currentItem()
        return out, now and now.data(0, Qt.ItemDataRole.UserRole)

    def choose(self, view):
        """Click on an entry of the tree."""
        tree = self.page.tree

        def find(item):
            for k in range(item.childCount()):
                kid = item.child(k)
                if kid.data(0, Qt.ItemDataRole.UserRole) == view:
                    return kid
                if find(kid) is not None:
                    return find(kid)
        QTest.mouseClick(tree.viewport(), Qt.MouseButton.LeftButton,
                         pos=tree.visualItemRect(find(tree.invisibleRootItem())).center())
        self.pump(0.12)

    def answer(self, *names, replace=True):
        """Answer the questions for a name, and whether to replace."""
        names = list(names)
        yes = QMessageBox.StandardButton.Yes if replace else QMessageBox.StandardButton.No
        asked = []

        def text(_parent, _title, label, text=''):
            asked.append((label, text))
            name = names.pop(0) if names else None
            return (text if name is ... else name or '', name is not None)
        for what in (mock.patch.object(QInputDialog, 'getText', text),
                     mock.patch.object(QMessageBox, 'question', side_effect=lambda *a: asked.append(
                         a[2]) or yes)):
            what.start()
            self.addCleanup(what.stop)
        return asked

    def state(self):
        page = self.page
        return (page._view, page.search.text(),
                next(b.property('days') for b in page._date_chips if b.isChecked()),
                {m for m, b in page._mod_chips.items() if b.isChecked()})

    # ── scan ──────────────────────────────────────────────────
    def test_files_that_could_not_be_opened_are_told(self):
        folder, logged = os.path.join(self.data, 'old', 'S001'), []
        self.page._log = logged.append
        for k in 2, 3:
            shutil.copy(os.path.join(folder, 'IM0001.dcm'), os.path.join(folder, f'IM000{k}.dcm'))
        real = hv_library.pydicom.dcmread

        def read(path, *args, **kwargs):
            if path.endswith('IM0002.dcm') and 'old' in path:
                raise PermissionError(13, 'Permission denied')
            return real(path, *args, **kwargs)
        rid = self.lib.roots()[0]['id']
        for after_copy in False, True:                  # also then: the copy itself had nothing to complain of
            for closed, added, said in (
                    (True, 1, "Indexed reading  —  {} new files, 0 gone   "
                              "Files that could not be opened: 1. The next scan reads them again."),
                    (False, 1, None if after_copy else "Indexed reading  —  1 new files, 0 gone")):
                self.messages.clear()
                if after_copy:
                    self.page._after_copy.add(rid)
                with mock.patch.object(hv_library.pydicom, 'dcmread', read if closed else real), at_once(self.page):
                    self.page.scanner.enqueue([rid])
                    self.wait()
                self.assertEqual(self.messages, [said.format(0 if after_copy else 1)] if said else [])
                self.assertEqual('[1 not opened]' in logged[-1], closed)
                self.assertNotIn('IM000', logged[-1])
                self.assertEqual(self.page._after_copy, set())
            with self.lib._conn() as conn:
                conn.execute("DELETE FROM file WHERE relpath LIKE '%IM0002.dcm' AND relpath LIKE 'old%'")

    # ── list ──────────────────────────────────────────────────
    def test_lists_newest_first_with_counts(self):
        self.assertEqual(self.shown(), [self.kim, self.lee, self.old])
        counts = {}
        tree = self.page.tree
        for i in range(tree.topLevelItemCount()):
            top = tree.topLevelItem(i)
            for k in range(top.childCount()):
                view = top.child(k).data(0, Qt.ItemDataRole.UserRole)
                counts[view] = top.child(k).text(1)
        self.assertEqual(counts[('quick', 'all')], '3')
        self.assertEqual(counts[('quick', 'today')], '1')
        self.assertEqual(counts[('quick', '7d')], '2')
        self.assertEqual(counts[('quick', 'unread')], '3')
        self.assertEqual(counts[('quick', 'flagged')], '0')
        self.assertEqual(self.page.stack.currentIndex(), 0)

    def test_search_and_chips(self):
        self.page.table.setFocus()
        QTest.keyClicks(self.page.table, 'chest')        # typing in the list searches
        self.pump(0.1)
        self.assertEqual(self.page.search.text(), 'chest')
        self.assertEqual(self.shown(), [self.lee, self.old])
        QTest.keyClicks(self.page.search, ' 1037')        # every word must match
        self.pump(0.1)
        self.assertEqual(self.shown(), [self.old])
        QTest.keyClick(self.page.search, Qt.Key.Key_Escape)
        self.pump(0.1)
        self.assertEqual(len(self.shown()), 3)

        self.page._mod_chips['CT'].click()
        self.assertEqual(self.shown(), [self.lee])
        self.page._mod_chips['MR'].click()                # either modality
        self.assertEqual(self.shown(), [self.kim, self.lee])
        self.page._mod_chips['CT'].click()
        self.page._mod_chips['MR'].click()

        self.page._date_chips[2].click()                  # 7 days
        self.assertEqual(self.shown(), [self.kim, self.lee])
        self.page._date_chips[1].click()                  # today
        self.assertEqual(self.shown(), [self.kim])
        self.page.search.setText('nothing like this')
        self.pump(0.1)
        self.assertEqual(self.page.stack.currentIndex(), 2)   # "no studies match"

    def compose(self, commit='', preedit=''):
        """What an input method sends to the list while Hangul is typed."""
        ev = QInputMethodEvent(preedit, [])
        ev.setCommitString(commit)
        QApplication.sendEvent(self.page.table, ev)
        self.pump(0.02)

    # ── saved filters ─────────────────────────────────────────
    def test_save_a_filter_and_use_it(self):
        page = self.page
        self.assertFalse(page.save_act.isVisible())               # nothing to save
        QTest.keyClicks(page.search, 'chest')
        page._mod_chips['CT'].click()
        page._date_chips[2].click()                               # 7 days
        self.assertTrue(page.save_act.isVisible())
        asked = self.answer(...)
        page.save_act.trigger()
        self.assertEqual(asked, [('Name shown in the list on the left', 'reading · chest · CT · 7 days')]
                         if page._view[0] == 'root' else
                         [('Name shown in the list on the left', 'chest · CT · 7 days')])
        name = asked[0][1]
        entries, now = self.entries()
        self.assertEqual((entries[('saved', name)], now), ((name, '1'), ('saved', name)))
        self.assertFalse(page.save_act.isVisible())               # that is saved now
        saved = self.state()
        # leaving it takes its conditions along
        self.choose(('quick', 'all'))
        self.assertEqual(self.state(), (('quick', 'all'), '', None, set()))
        self.assertEqual(self.shown(), [self.kim, self.lee, self.old])
        self.choose(('saved', name))
        self.assertEqual((self.state(), self.shown()), (saved, [self.lee]))
        self.choose(saved[0])                                     # also to the view it is in
        self.assertEqual(self.state(), (saved[0], '', None, set()))
        self.assertEqual(self.entries()[1], saved[0])

    def test_a_filter_that_is_changed_is_no_longer_the_saved_one(self):
        page = self.page
        page._show_view(('quick', 'all'))
        page.search.setText('chest')
        page.save_filter('Chest')
        QTest.keyClicks(page.search, ' ct')
        self.pump(0.1)
        self.assertEqual((self.entries()[1], self.shown()), (('quick', 'all'), [self.lee]))
        self.assertTrue(page.save_act.isVisible())
        # what was typed stays when another view is chosen now
        self.choose(('quick', '7d'))
        self.assertEqual(self.state()[:2], (('quick', '7d'), 'chest ct'))
        # saved again: the same name is offered while it is a change of that one
        self.choose(('saved', 'Chest'))
        QTest.keyClicks(page.search, ' ct')
        asked = self.answer(..., replace=True)
        page.save_act.trigger()
        self.assertEqual([a if isinstance(a, str) else a[1] for a in asked],
                         ['Chest', "There is a filter 'Chest' already. Replace it with what is set now?"])
        self.assertEqual([(f['name'], f['text']) for f in self.lib.filters()], [('Chest', 'chest ct')])
        self.assertEqual(self.entries()[1], ('saved', 'Chest'))

    def test_a_name_that_is_taken_and_not_to_be_replaced(self):
        self.page.search.setText('one')
        self.page.save_filter('Mine')
        self.page.search.setText('two')
        asked = self.answer('Mine', '  Other   name ', replace=False)
        self.page.save_act.trigger()
        self.assertEqual(len(asked), 3)
        self.assertEqual([(f['name'], f['text']) for f in self.lib.filters()],
                         [('Mine', 'one'), ('Other name', 'two')])
        self.page.search.setText('three')
        self.answer(None)                                         # cancelled
        self.page.save_act.trigger()
        self.answer('   ')
        self.page.save_act.trigger()
        self.assertEqual(len(self.lib.filters()), 2)

    def test_the_same_conditions_are_not_offered_twice(self):
        page = self.page
        page._show_view(('quick', 'all'))
        page.search.setText('Chest  CT')
        page.save_filter('x')
        for text, offered in (('chest', True), ('chest ct ', False), ('', False)):
            page.search.setText(text)
            self.assertEqual(page.save_act.isVisible(), offered, text)
        page.search.setText('chest ct')
        page._show_view(('quick', 'today'))                       # another view, another filter
        self.assertTrue(page.save_act.isVisible())

    def test_rename_and_delete_a_filter(self):
        page = self.page
        page.search.setText('chest')
        page.save_filter('A')
        page.search.setText('liver')
        page.save_filter('B')

        def menu(name, action):
            item = next(i for i in self.items() if i.data(0, Qt.ItemDataRole.UserRole) == ('saved', name))
            with mock.patch.object(QMenu, 'exec', lambda m, *_a: next(
                    a for a in m.actions() if a.text() == action)):
                page._source_menu(page.tree.visualItemRect(item).center())
        asked = self.answer('A', 'C')
        menu('B', 'Rename…')                                      # to one that is taken, first
        self.assertEqual([label for label, _t in asked],
                         ['Name shown in the list on the left',
                          'There is a filter with this name already. Choose another one.'])
        self.assertEqual([f['name'] for f in self.lib.filters()], ['A', 'C'])
        self.assertEqual(self.entries()[1], ('saved', 'C'))        # it is still in use
        menu('C', 'Delete filter')
        entries, now = self.entries()
        self.assertEqual(([v for v in entries if v and v[0] == 'saved'], now), ([('saved', 'A')], page._view))
        self.assertEqual(page.search.text(), 'liver')             # the list stays as it is
        menu('A', 'Delete filter')
        self.assertNotIn('Saved filters', [page.tree.topLevelItem(i).text(0)
                                           for i in range(page.tree.topLevelItemCount())])

    def items(self):
        tree = self.page.tree
        return [tree.topLevelItem(i).child(k) for i in range(tree.topLevelItemCount())
                for k in range(tree.topLevelItem(i).childCount())]

    def test_filter_of_a_subfolder(self):
        page, rid = self.page, self.lib.roots()[0]['id']
        page._show_view(('dir', rid, 'lee'))
        page._mod_chips['CT'].click()
        page.save_filter('Lee')
        item = next(i for i in self.items() if i.data(0, Qt.ItemDataRole.UserRole) == ('saved', 'Lee'))
        self.assertEqual((item.text(1), item.toolTip(0)), ('1', 'reading › lee · CT'))
        self.choose(('quick', 'all'))
        self.choose(('saved', 'Lee'))
        self.assertEqual((self.state(), self.shown()), ((('dir', rid, 'lee'), '', None, {'CT'}), [self.lee]))
        # its folder is taken off the list, and comes back
        page.remove_folder(rid)
        self.assertNotIn(('saved', 'Lee'), self.entries()[0])
        self.assertEqual((page._view, page._applied), (('quick', 'all'), None))
        page.add_folders([self.data])
        self.wait()
        self.assertIn(('saved', 'Lee'), self.entries()[0])

    def test_counts_of_filters_follow_the_studies(self):
        page = self.page
        page._show_view(('quick', 'unread'))
        page._mod_chips['CT'].click()
        page.save_filter('to read')
        self.assertEqual(self.entries()[0][('saved', 'to read')][1], '1')
        write_study(os.path.join(self.data, 'new'), series=[(1, 'x', 2)], modality='CT')
        page.rescan()
        self.wait()
        self.assertEqual(self.entries()[0][('saved', 'to read')][1], '2')
        self.assertEqual(self.entries()[1], ('saved', 'to read'))
        self.assertEqual(len(self.shown()), 2)

    def test_modality_buttons_for_a_filter(self):
        """There is a button for what the list is limited to, however rare, and
        never more of them than fit."""
        for k, m in enumerate(('AA', 'BB', 'CC', 'DD', 'EE', 'FF', 'GG')):
            for n in range(2):
                write_study(os.path.join(self.data, f'{m}{n}'), series=[(1, 'x', 1)], modality=m)
        page = self.page
        page.rescan()
        self.wait()
        self.assertEqual(list(page._mod_chips), ['AA', 'BB', 'CC', 'DD', 'EE', 'FF', 'GG'])
        self.lib.save_filter('rare', ('quick', 'all'), mods={'CR', 'AA'})
        page.reload()
        self.choose(('saved', 'rare'))
        self.assertEqual(list(page._mod_chips), ['AA', 'BB', 'CC', 'DD', 'EE', 'FF', 'CR'])
        self.assertEqual(self.state()[3], {'AA', 'CR'})
        self.assertIn(self.old, self.shown())
        page._mod_chips['CR'].click()                             # and it can be switched off
        self.assertEqual(page.proxy.mods, {'AA'})

    def test_filter_applied_while_a_syllable_is_composed(self):
        page = self.page
        page.search.setText('chest')
        page.save_filter('x')
        self.choose(('quick', 'all'))
        page.table.setFocus()
        self.app.sendEvent(page.table, QInputMethodEvent('김', []))
        self.assertEqual(page.search.text(), '김')
        self.choose(('saved', 'x'))
        self.assertEqual((page.search.text(), page._ime_tail), ('chest', ''))

    def test_filter_button_does_not_widen_the_page(self):
        page = self.page
        least = page.minimumSizeHint().width()
        page.search.setText('chest')
        self.pump(0.05)
        self.assertTrue(page.save_act.isVisible())
        self.assertEqual(page.minimumSizeHint().width(), least)
        page.save_filter('a name that is a good deal longer than the list on the left is wide')
        self.pump(0.05)
        self.assertEqual(page.minimumSizeHint().width(), least)

    def test_the_description_has_room_in_a_narrow_window(self):
        page, hh = self.page, self.page.table.horizontalHeader()

        def widths(room):
            """with a list that is so much wider than the columns with a fixed width"""
            fixed = sum(hh.sectionSize(c) for c in range(hh.count())
                        if c not in (hv_library_ui.C_DESC, hv_library_ui.C_MEMO, hv_library_ui.C_LOC))
            for _ in range(3):
                page.resize(page.width() + fixed + room - page.table.viewport().width(), page.height())
                self.pump(0.03)
            self.assertEqual(page.table.viewport().width(), fixed + room)
            return [hh.sectionSize(c) for c in (hv_library_ui.C_DESC, hv_library_ui.C_MEMO, hv_library_ui.C_LOC)]
        aside, desc = page.table.horizontalScrollBar(), hv_library_ui._DESC_WIDTH
        memo, loc = (page._least[c] for c in (hv_library_ui.C_MEMO, hv_library_ui.C_LOC))
        least = desc + memo + loc
        self.assertEqual((widths(least), aside.maximum()), ([desc, memo, loc], 0))
        self.assertEqual((widths(least - 80), aside.maximum()), ([desc, memo, loc], 80))
        for more in (1, 2, 3, 50, 101):                # what there is goes to the two, to the pixel
            got = widths(least + more)
            self.assertEqual((got[0], sum(got), aside.maximum()), (desc, least + more, 0))
            self.assertTrue(got[1] >= memo and got[2] >= loc)
        self.assertEqual((widths(900), aside.maximum()), ([510, 220, 170], 0))
        # Back from a collection with columns of its own.
        cid = self.lib.create_collection('Cases', os.path.join(self.tmp, 'home'), purpose='teaching')
        page.reload()
        self.choose(('root', cid))
        self.assertEqual(hh.sectionSize(hv_library_ui.C_MEMO), 220)
        self.choose(('quick', 'all'))
        self.assertEqual(widths(least), [desc, memo, loc])
        # A width that the user chose stays, and the others make up for it at once.
        hh.resizeSection(hv_library_ui.C_MEMO, 160)
        self.pump(0.03)
        self.assertEqual((hh.sectionSize(hv_library_ui.C_DESC), aside.maximum()), (desc, 160 - memo))
        self.assertEqual(widths(900), [570, 160, 170])
        self.assertEqual((widths(desc + 160 + loc - 44), aside.maximum()), ([desc, 160, loc], 44))
        hh.resizeSection(hv_library_ui.C_DESC, 300)
        self.assertEqual(widths(430), [300, 160, loc])
        self.assertEqual(widths(900), [570, 160, 170])

    def test_nothing_moves_that_the_mouse_does_not_drag(self):
        """The list is painted between two moves of the mouse: with widths that fit already."""
        page, hh = self.page, self.page.table.horizontalHeader()
        C_DESC, C_MEMO, C_LOC = hv_library_ui.C_DESC, hv_library_ui.C_MEMO, hv_library_ui.C_LOC
        desc = hv_library_ui._DESC_WIDTH
        fixed = sum(hh.sectionSize(c) for c in range(hh.count()) if c not in (C_DESC, C_MEMO, C_LOC))
        for _ in range(3):
            page.resize(page.width() + fixed + desc + sum(page._least.values()) + 40
                        - page.table.viewport().width(), page.height())
            self.pump(0.03)
        memo, loc = hh.sectionSize(C_MEMO), hh.sectionSize(C_LOC)
        self.assertEqual(hh.sectionSize(C_DESC), desc)
        x, y = hh.sectionViewportPosition(C_MEMO) + memo - 1, hh.height() // 2

        def mouse(kind, dx, button, buttons):
            at = QPointF(x + dx, y)
            QApplication.sendEvent(hh.viewport(), QMouseEvent(
                kind, at, QPointF(hh.viewport().mapToGlobal(at.toPoint())), button, buttons,
                Qt.KeyboardModifier.NoModifier))
        left, none = Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton
        mouse(QEvent.Type.MouseMove, 0, none, none)
        mouse(QEvent.Type.MouseButtonPress, 0, left, left)
        for dx in (*range(1, 16), *range(14, 3, -1)):
            mouse(QEvent.Type.MouseMove, dx, none, left)
            self.assertEqual([hh.sectionSize(c) for c in (C_MEMO, C_DESC)], [memo + dx, desc])
            if dx % 5 == 0:
                self.pump(0.01)
                self.assertEqual([hh.sectionSize(c) for c in (C_MEMO, C_DESC)], [memo + dx, desc])
        mouse(QEvent.Type.MouseButtonRelease, 4, left, none)
        self.pump(0.03)
        self.assertEqual([hh.sectionSize(c) for c in (C_DESC, C_MEMO, C_LOC)], [desc, memo + 4, loc - 4])
        # Dragged back past the width it had: it is still the user's.
        page.resize(page.width() + 200, page.height())
        self.pump(0.03)
        x = hh.sectionViewportPosition(C_LOC)
        mouse(QEvent.Type.MouseMove, 0, none, none)
        mouse(QEvent.Type.MouseButtonPress, 0, left, left)
        for dx in range(-1, -8, -1):
            mouse(QEvent.Type.MouseMove, dx, none, left)
            self.assertEqual(hh.sectionSize(C_LOC), loc - 4 - dx)
        mouse(QEvent.Type.MouseButtonRelease, -7, left, none)
        self.pump(0.03)
        self.assertEqual(hh.sectionSize(C_LOC), loc + 3)

    def test_a_column_on_the_right_gets_wider_to_the_left(self):
        """The right edge of the list stands still.  What was taken hold of followed the
        mouse only left of the description; on the right the column before gave way instead."""
        page, table, hh = self.page, self.page.table, self.page.table.horizontalHeader()
        self.choose(('quick', 'all'))
        left, C = Qt.MouseButton.LeftButton, hv_library_ui
        page.resize(2200, page.height())
        self.pump(0.02)
        if page.width() < 2200:
            self.skipTest('a real window, and the screen is too small for it')
        order = hh.sortIndicatorSection(), hh.sortIndicatorOrder()

        def pull(column, by, steps=5):
            """Drag the left edge of a column -> how far it went at each step."""
            x, y = hh.sectionViewportPosition(column) + 1, 15
            QTest.mousePress(hh.viewport(), left, pos=QPoint(x, y))
            went = []
            for n in range(1, steps + 1):
                to = QPointF(x + by * n // steps, y)
                hh.mouseMoveEvent(QMouseEvent(QEvent.Type.MouseMove, to, hh.viewport().mapToGlobal(to),
                                              Qt.MouseButton.NoButton, left, Qt.KeyboardModifier.NoModifier))
                went.append(hh.sectionViewportPosition(column) + 1 - x)
            QTest.mouseRelease(hh.viewport(), left, pos=QPoint(x + by, y))
            self.pump(0.02)
            self.assertEqual(hh.sectionViewportPosition(column) + 1 - x, went[-1])
            return went

        def widths():
            return {c: hh.sectionSize(c) for c in (C.C_DESC, C.C_COUNTS, C.C_MEMO, C.C_LOC)}
        self.assertEqual(hh.length(), hh.viewport().width())
        for column in (C.C_LOC, C.C_MEMO, C.C_COUNTS):
            before = widths()
            self.assertEqual(pull(column, -60), [-12, -24, -36, -48, -60])
            self.assertEqual(widths(), {**before, column: before[column] + 60,
                                        C.C_DESC: before[C.C_DESC] - 60})
            self.assertEqual(pull(column, 30)[-1], 30)
            self.assertEqual(hh.length(), hh.viewport().width())
        self.assertEqual((hh.sortIndicatorSection(), hh.sortIndicatorOrder()), order)      # no click

        # Farther than the others can give way: the list gets wider than the window, and
        # stays at its right end.
        x = hh.sectionViewportPosition(C.C_LOC)
        self.assertEqual(pull(C.C_LOC, -(x - 100))[-1], -(x - 100))
        self.assertGreater(hh.length(), hh.viewport().width())
        self.assertEqual(hh.sectionSize(C.C_DESC), C._DESC_WIDTH)
        self.assertEqual(hh.sectionViewportPosition(C.C_LOC) + hh.sectionSize(C.C_LOC), hh.viewport().width())
        # Never narrower than a column has to be.
        pull(C.C_LOC, hh.sectionSize(C.C_LOC) + 200)
        self.assertEqual(hh.sectionSize(C.C_LOC), hh.minimumSectionSize())

        # A column on the left still has its right edge to be taken by.
        page.resize(2200, page.height())
        self.pump(0.02)
        table.horizontalScrollBar().setValue(0)
        was, edge = hh.sectionSize(C.C_ID), hh.sectionViewportPosition(C.C_ID) + hh.sectionSize(C.C_ID)
        QTest.mousePress(hh.viewport(), left, pos=QPoint(edge - 1, 15))
        to = QPointF(edge + 24, 15)
        hh.mouseMoveEvent(QMouseEvent(QEvent.Type.MouseMove, to, hh.viewport().mapToGlobal(to),
                                      Qt.MouseButton.NoButton, left, Qt.KeyboardModifier.NoModifier))
        QTest.mouseRelease(hh.viewport(), left, pos=QPoint(edge + 24, 15))
        self.assertEqual(hh.sectionSize(C.C_ID), was + 25)

    def speak(self, lang):
        strings = hv_library_ui.STRINGS[lang]
        self.page._tr = self.page.model._tr = lambda k: strings.get(k, k)
        self.page.retranslate()
        self.pump(0.02)

    def test_the_titles_of_the_columns_are_whole_in_every_language(self):
        page, hh = self.page, self.page.table.horizontalHeader()
        views = [('quick', 'all')] + [('root', self.lib.create_collection(
            p, os.path.join(self.tmp, 'home'), purpose=p)) for p in ('research', 'teaching')]
        page.reload()
        for view in views:
            self.choose(view)
            for lang in (*hv_library_ui.STRINGS, 'en'):
                with self.subTest(view=view, lang=lang):
                    self.speak(lang)
                    page.resize(page.minimumSizeHint().width(), page.height())      # the narrowest window
                    self.pump(0.02)
                    self.assertEqual([page.model.headerData(c, Qt.Orientation.Horizontal)
                                      for c in range(hh.count()) if not hh.isSectionHidden(c)
                                      and hh.sectionSize(c) < hh.title_width(c)], [])
                    self.assertGreaterEqual(hh.sectionSize(hv_library_ui.C_DATE),
                                            page.table.sizeHintForColumn(hv_library_ui.C_DATE))
        # A width that the user chose stays in another language.
        self.choose(('quick', 'all'))
        hh.resizeSection(hv_library_ui.C_COUNTS, 90)
        self.speak('es')
        self.assertEqual(hh.sectionSize(hv_library_ui.C_COUNTS), 90)

    def test_the_buttons_of_the_details_are_whole_in_every_language(self):
        page = self.page
        self.choose(('quick', 'all'))
        page.table.selectRow(0)
        for lang in (*hv_library_ui.STRINGS, 'es', 'en'):        # also one after the other
            self.speak(lang)
            for b in (*page._status_btns.values(), page.star_btn, page.open_btn, page.reveal_btn):
                self.assertGreaterEqual(b.width(), b.sizeHint().width(), (lang, b.text()))

    def test_a_click_on_the_box_above_the_dots_selects_all(self):
        page, hh = self.page, self.page.table.horizontalHeader()
        self.choose(('quick', 'all'))
        order = hh.sortIndicatorSection(), hh.sortIndicatorOrder()
        left = Qt.MouseButton.LeftButton
        chosen = lambda: {r['study_uid'] for r in page._selected_rows()}

        def click(x, to=None):
            QTest.mousePress(hh.viewport(), left, pos=QPoint(x, 15))
            QTest.mouseRelease(hh.viewport(), left, pos=QPoint(x if to is None else to, 15))
        page.search.setFocus()
        click(20)
        self.assertEqual(chosen(), {self.kim, self.lee, self.old})
        self.assertIs(page.focusWidget(), page.table)              # the arrow keys, Enter
        self.assertEqual((hh.sortIndicatorSection(), hh.sortIndicatorOrder()), order)
        page.table.clearSelection()
        QTest.mouseDClick(hh.viewport(), left, pos=QPoint(20, 15))   # (the second press only)
        QTest.mouseRelease(hh.viewport(), left, pos=QPoint(20, 15))
        self.assertEqual(len(chosen()), 3)
        # Only what the list shows.
        page.search.setText('liver')
        self.pump(0.4)
        page.table.clearSelection()
        click(20)
        self.assertEqual(chosen(), {self.kim})
        page.search.clear()
        self.pump(0.4)
        page.table.clearSelection()
        # Not when the mouse is let go elsewhere, with another button or on another title.
        wide = hh.sectionSize(hv_library_ui.C_STATUS)
        click(20, wide + 40)
        QTest.mouseClick(hh.viewport(), Qt.MouseButton.RightButton, pos=QPoint(20, 15))
        self.assertEqual(chosen(), set())
        click(wide + 40)
        self.assertEqual((chosen(), hh.sortIndicatorSection()), (set(), hv_library_ui.C_PATIENT))
        # Its edge still gives the column a width.
        QTest.mousePress(hh.viewport(), left, pos=QPoint(wide - 1, 15))
        for x in (wide + 5, wide + 19):
            at = QPointF(x, 15)
            QApplication.sendEvent(hh.viewport(), QMouseEvent(
                QEvent.Type.MouseMove, at, QPointF(hh.viewport().mapToGlobal(at.toPoint())),
                Qt.MouseButton.NoButton, left, Qt.KeyboardModifier.NoModifier))
        QTest.mouseRelease(hh.viewport(), left, pos=QPoint(wide + 19, 15))
        self.assertEqual((chosen(), hh.sectionSize(hv_library_ui.C_STATUS)), (set(), wide + 20))
        self.assertIn('Ctrl+A', page.model.headerData(0, Qt.Orientation.Horizontal, Qt.ItemDataRole.ToolTipRole))

    def test_the_menu_of_the_titles(self):
        page, hh = self.page, self.page.table.horizontalHeader()
        self.choose(('quick', 'all'))

        def pick(name):
            with mock.patch.object(QMenu, 'exec', lambda menu, _pos: next(
                    a for a in menu.actions() if a.text() == hv_library_ui.STRINGS['en'][name])):
                hh.customContextMenuRequested.emit(QPoint(20, 15))
        self.select(self.lee)
        page._on_status_clicked(hv_library_ui.STATUS_DONE)
        pick('lib_sort_status')
        self.assertEqual(self.shown()[-1], self.lee)
        pick('lib_sort_status')
        self.assertEqual(self.shown()[0], self.lee)                # the other way round
        page.search.setFocus()
        pick('lib_pick_all')
        self.assertEqual(len(page._selected_rows()), 3)
        self.assertIs(page.focusWidget(), page.table)

    def test_no_text_is_given_twice(self):
        """The second one would quietly take the place of the first."""
        folder = os.path.dirname(hv_library_ui.__file__)
        for name in ('hv_library_ui.py', 'dicom_viewer.py'):
            with open(os.path.join(folder, name), encoding='utf-8') as f:
                tree = ast.parse(f.read())
            for node in ast.walk(tree):
                if isinstance(node, ast.Dict):
                    keys = [k.value for k in node.keys if isinstance(k, ast.Constant)]
                    self.assertEqual([k for k in set(keys) if keys.count(k) > 1], [], (name, node.lineno))

    def test_the_sort_arrow_is_not_on_the_title(self):
        page, hh = self.page, self.page.table.horizontalHeader()
        self.addCleanup(self.app.setStyle, self.app.style().name())
        self.app.setStyle('Fusion')                    # as the program does; others put it elsewhere

        def title(c, column, order):
            """What is seen above and in the title of c when the list is sorted by the column."""
            page.table.sortByColumn(column, order)
            self.pump(0.02)
            image, r = hh.grab().toImage(), hh.devicePixelRatioF()
            x, wide = hh.sectionViewportPosition(c), hh.sectionSize(c)
            return [image.copy(int(x * r), int(y * r), int(wide * r), int(n * r))
                    for y, n in ((0, 7), (7, hh.height() - 7))]
        for c in (hv_library_ui.C_SEXAGE, hv_library_ui.C_COUNTS):
            above, plain = title(c, hv_library_ui.C_DATE, Qt.SortOrder.DescendingOrder)
            up, text_up = title(c, c, Qt.SortOrder.AscendingOrder)
            down, text_down = title(c, c, Qt.SortOrder.DescendingOrder)
            self.assertTrue(text_up == plain == text_down)
            self.assertTrue(above != up and up != down and down != above)

    def test_hangul_typed_on_the_list_searches_from_the_first_letter(self):
        page = self.page
        page.window().activateWindow()
        page.table.setFocus()
        self.pump(0.1)
        ask = QInputMethodQueryEvent(Qt.InputMethodQuery.ImEnabled)
        QApplication.sendEvent(page.table, ask)              # the input method stays on for the list
        self.assertTrue(ask.value(Qt.InputMethodQuery.ImEnabled))

        # 김영희, as the Korean keyboard composes it: each event replaces the
        # syllable in progress; a finished syllable comes with the next one.
        for preedit in ('ㄱ', '기', '김'):
            self.compose(preedit=preedit)
            self.assertEqual(page.search.text(), preedit)
            # "ㄱ" and "기" match nothing.  The list stays where it is all the
            # same: swapping it for the "no studies match" page hid the widget
            # with the focus, and with the real Windows input method that
            # broke the syllable up and left the keyboard dead.
            self.assertEqual(self.shown(), [self.kim] if preedit == '김' else [])
            self.assertEqual(page.stack.currentIndex(), 0)
            self.assertTrue(page.table.isVisible())
            self.assertIs(page.focusWidget(), page.table)
        self.assertEqual(self.shown(), [self.kim])           # filtered while the syllable is composed
        self.assertIs(page.focusWidget(), page.table)        # the focus has not moved: it would break the syllable
        self.compose(commit='김', preedit='ㅇ')
        self.assertEqual(page.search.text(), '김ㅇ')
        self.compose(preedit='영')
        self.assertIs(page.focusWidget(), page.table)
        self.compose(commit='영')                            # finished (Space, Enter, another key...)
        self.assertEqual(page.search.text(), '김영')
        self.assertIs(page.focusWidget(), page.search)       # ...then on in the search box, as after "kim"
        self.assertEqual(self.shown(), [self.kim])

        # Some input methods finish the syllable first and start the next one
        # in a second event: nothing is lost or doubled either way.
        page.search.clear()
        page.table.setFocus()
        self.compose(preedit='이')
        self.compose(commit='이')
        self.compose(preedit='ㅊ')
        self.compose(preedit='철')
        self.compose(commit='철')
        self.assertEqual(page.search.text(), '이철')
        self.assertEqual(self.shown(), [self.lee])

        # A syllable that still matches nothing when it is finished: only
        # then the "no studies match" page -- and the keys go on working, in
        # the search box.
        page.search.clear()
        page.table.setFocus()
        self.pump(0.05)
        self.compose(preedit='ㅋ')
        self.compose(preedit='쿄')
        self.assertEqual(page.stack.currentIndex(), 0)
        self.assertIs(page.focusWidget(), page.table)
        self.compose(commit='쿄')
        self.assertEqual(page.search.text(), '쿄')
        self.assertEqual(page.stack.currentIndex(), 2)
        self.assertIs(page.focusWidget(), page.search)
        QTest.keyClick(page.focusWidget(), Qt.Key.Key_Return)   # no list to go to...
        QTest.keyClick(page.focusWidget(), Qt.Key.Key_Backspace)
        self.pump(0.05)
        self.assertEqual(page.search.text(), '')
        self.assertEqual(page.stack.currentIndex(), 0)
        self.assertEqual(len(self.shown()), 3)
        self.assertIs(page.focusWidget(), page.search)          # ...and none that takes the focus when it is back
        QTest.keyClick(page.focusWidget(), Qt.Key.Key_Down)  # back to the list, as ever
        self.assertIs(page.focusWidget(), page.table)

        # A syllable taken back with Backspace leaves nothing behind...
        page.search.clear()
        page.table.setFocus()
        self.compose(preedit='ㅊ')
        self.compose()
        self.assertEqual(page.search.text(), '')
        self.assertIs(page.focusWidget(), page.table)
        self.assertEqual(len(self.shown()), 3)
        # The composition ended because the focus went elsewhere (a click on
        # the folder list): the text is kept, the focus is not pulled back.
        page.search.clear()
        page.table.setFocus()
        self.compose(preedit='박')
        page.tree.setFocus()
        self.compose(commit='박')
        self.assertEqual(page.search.text(), '박')
        self.assertIs(page.focusWidget(), page.tree)
        page.table.setFocus()
        # ...and Backspace on the list takes back what was typed there.
        page.search.setText('kim')
        QTest.keyClick(page.table, Qt.Key.Key_Backspace)
        self.assertEqual(page.search.text(), 'ki')
        self.assertIs(page.focusWidget(), page.search)

    # ── opening ───────────────────────────────────────────────
    def test_enter_opens_the_study_and_marks_it_in_progress(self):
        self.select(self.kim)
        QTest.keyClick(self.page.table, Qt.Key.Key_Return)
        self.pump(0.1)
        self.assertEqual(len(self.opened), 1)
        paths, key, series_uid = self.opened[0]
        self.assertEqual(len(paths), 7)
        self.assertTrue(all(os.path.isfile(p) for p in paths))
        self.assertTrue(key.startswith(f"study:{self.kim}@"))
        self.assertEqual(series_uid, '')
        self.assertEqual(self.stored(self.kim)['status'], hv_library.STATUS_ACTIVE)
        self.assertEqual(self.stored(self.lee)['status'], hv_library.STATUS_UNREAD)

    def test_series_strip_opens_at_that_series(self):
        self.select(self.kim)
        self.assertEqual(self.page.series.count(), 2)
        item = self.page.series.item(1)
        self.assertEqual(item.text(), '[9] Arterial')
        self.page.series.itemDoubleClicked.emit(item)
        self.assertEqual(self.opened[0][2], self.kim_series[1])
        self.pump(1.0)                                    # thumbnails land in the cache
        self.assertEqual(len(os.listdir(os.path.join(self.tmp, 'thumbs'))), 2)

    def test_thumbnails_of_two_patients_with_the_same_series_uid(self):
        one, two, _series = write_twins(os.path.join(self.data, 'twins', '1'), os.path.join(self.data, 'twins', '2'))
        self.page.rescan()
        self.wait()
        for _ in range(2):                          # made, and from the folder of thumbnails
            corner = {}
            for uid in (one, two):
                self.select(uid)
                self.pump(0.3)
                self.assertEqual(self.page.series.count(), 1)
                image = self.page.series.item(0).icon().pixmap(144, 144).toImage()
                corner[uid] = image.pixelColor(3, 3).lightness()
            self.assertLess(corner[one], 40)
            self.assertGreater(corner[two], 200)

    def corner(self):
        """Of the picture of the series shown: 0 dark (patient ONE of
        write_twins), 255 light (TWO); None: there is none yet."""
        self.assertEqual(self.page.series.count(), 1)
        image = self.page.series.item(0).icon().pixmap(144, 144).toImage()
        if image == self.page._blank.toImage():
            return None
        return image.pixelColor(3, 3).lightness()

    def test_a_thumbnail_of_an_earlier_version_is_not_shown(self):
        """It was named after the series alone, and may be another patient's."""
        one, _two, series = write_twins(os.path.join(self.data, 'twins', '1'), os.path.join(self.data, 'twins', '2'))
        os.makedirs(os.path.join(self.tmp, 'thumbs'), exist_ok=True)
        old = os.path.join(self.tmp, 'thumbs', hashlib.sha1(series.encode()).hexdigest()[:24] + '-c.png')
        white = QImage(144, 144, QImage.Format.Format_RGB32)
        white.fill(Qt.GlobalColor.white)
        self.assertTrue(white.save(old))
        self.page.rescan()
        self.wait()
        with mock.patch.object(self.page._thumb_pool, 'submit', return_value=Future()):
            self.select(one)
            self.assertIsNone(self.corner())
        self.assertTrue(os.path.exists(old))
        self.select(self.kim)
        self.select(one)
        self.pump(0.3)
        self.assertLess(self.corner(), 40)
        self.assertFalse(os.path.exists(old))

    def earlier(self):
        """The page, as it comes up after v4.9.0: before the first scan."""
        close_page(self.page)
        as_version(2, self.lib.db_path)
        self.lib = Library(self.lib.db_path)
        strings = hv_library_ui.STRINGS['en']
        self.page = LibraryPage(self.lib, lambda k: strings.get(k, k), os.path.join(self.tmp, 'thumbs'))
        self.addCleanup(close_page, self.page)
        self.warned = []
        self.page._warn = self.warned.append
        self.page.message.connect(self.messages.append)
        self.page.open_files.connect(lambda *a: self.opened.append(a[:3]))
        self.page.resize(1400, 900)
        self.page.show()
        self.page.reload()
        self.pump(0.1)

    def who(self, paths):
        return {str(pydicom.dcmread(p).PatientName) for p in paths}

    def test_mixed_up_files_are_read_again_before_they_are_opened(self):
        """v4.9.0 listed two patients' files under one of them.  Until the scan
        has read them the page must not show the other's under that name."""
        twins = write_twins(os.path.join(self.data, 'twins', '1'), os.path.join(self.data, 'twins', '2'))[:2]
        self.page.rescan()
        self.wait()
        self.earlier()
        (listed,) = {r['study_uid'] for r in self.page.model.rows} & set(twins)
        self.select(listed)
        self.pump(0.3)
        self.assertIsNone(self.corner())
        self.assertFalse(os.path.exists(os.path.join(self.tmp, 'thumbs')))
        self.select(self.kim)                      # nobody else's: as ever
        self.page.open_current()
        self.assertEqual((self.who(self.opened[-1][0]), self.warned), ({'김영희'}, []))
        self.assertEqual({r['study_uid'] for r in self.page.model.rows} & set(twins), {listed})
        # few: read on the spot
        self.select(listed)
        self.page.open_current()
        for uid in (listed, *(uid for uid in twins if uid != listed)):
            name = ('ONE', 'TWO')[uid == twins[1]]
            if uid != listed:
                self.select(uid)
                self.page.open_current()
            self.assertEqual((self.who(self.opened[-1][0]), len(self.opened[-1][0])), ({name}, 3))
            self.pump(0.3)
            self.assertEqual(self.corner() > 128, name == 'TWO')
        self.assertEqual((self.warned, len(self.opened), self.page.scanner.busy()), ([], 3, False))

    def test_a_study_that_is_not_there_after_all_says_so(self):
        """All that is left of the one listed are the files of the other."""
        folders = [os.path.join(self.tmp, name) for name in ('f1', 'f2')]
        twins = write_twins(*folders)[:2]
        rid, problem = self.page.new_collection('HCC', os.path.join(self.tmp, 'collections'))
        self.assertEqual(problem, '')
        for act in (lambda uid: self.page.add_to_collection([uid], rid),
                    lambda uid: self.page.export_studies_dialog([uid]),
                    lambda uid: self.page.measurements_dialog([uid]),
                    lambda uid: self.page.open_current()):
            self.page.add_folders(folders)
            self.wait()
            self.earlier()
            (listed,) = {r['study_uid'] for r in self.page.model.rows} & set(twins)
            k = twins.index(listed)
            self.page.remove_folder(next(r['id'] for r in self.lib.roots() if r['name'] == ('f1', 'f2')[k]))
            self.select(listed)
            self.messages.clear()
            act(listed)
            self.assertEqual((self.opened, self.warned, self.messages),
                             ([], [], [self.page._tr('lib_msg_regrouped')]))
            self.assertFalse(self.page.copier.busy())
        self.select(twins[1 - k])
        self.page.open_current()
        self.assertEqual([self.who(paths) for paths, *_ in self.opened], [{('TWO', 'ONE')[k]}])

    def while_reading(self, *acts, until=32, then=lambda: None):
        """Open the twins that are listed, once for each of acts: it is called
        with the dialog once that says that so many of their files were read.
        The others are not read before self.go is set.  -> how far the dialog
        said it was, of how many, and how many files had been begun by then"""
        self.go, real, seen = threading.Event(), hv_library.read_index_record, []
        self.begun = begun = []

        def read(path):
            begun.append(path)
            if len(begun) > until:
                self.go.wait(20)
            return real(path)
        look = QTimer(interval=20)

        def looks():
            dlg = QApplication.activeModalWidget()
            if isinstance(dlg, hv_library_ui._ReadingDialog) and (
                    dlg.bar.value() >= until or time.monotonic() > self.enough):
                look.stop()
                self.assertTrue(dlg.isVisible())
                seen.append((dlg.bar.value(), dlg.bar.maximum(), len(begun)))
                act(dlg)
        look.timeout.connect(looks)
        with mock.patch.object(hv_library, 'read_index_record', read), \
                mock.patch.object(hv_library_ui, '_READ_QUIETLY', 0.05):
            for act in acts:
                self.enough = time.monotonic() + (0.3 if seen else 20)
                look.start()
                self.page.open_current()
                look.stop()
            then()
            self.go.set()
            self.pump_until(lambda: not any(t.name == 'lib-read-again' for t in threading.enumerate()))
        self.assertIsNone(QApplication.overrideCursor())
        return seen

    def many_twins(self):
        """As they are listed after v4.9.0, the listed one selected -> their UIDs, that one first."""
        twins = write_twins(os.path.join(self.data, 'twins', '1'), os.path.join(self.data, 'twins', '2'), n=40)[:2]
        self.page.rescan()
        self.wait()
        self.earlier()
        (listed,) = {r['study_uid'] for r in self.page.model.rows} & set(twins)
        self.select(listed)
        return sorted(twins, key=listed.__ne__)

    def test_reading_again_goes_on_by_itself(self):
        """From a slow drive it takes a while: the window shows how far it is."""
        twins = self.many_twins()
        self.assertEqual(self.while_reading(lambda dlg: self.go.set()), [(32, 80, 33)])
        self.assertEqual([(len(paths), source.partition('@')[0]) for paths, source, _s in self.opened],
                         [(40, f'study:{twins[0]}')])
        self.assertEqual((self.warned, self.lib.unread(twins)), ([], {}))

    def test_reading_again_can_be_stopped(self):
        twins = self.many_twins()
        self.assertEqual(self.while_reading(lambda dlg: dlg.cancel.click()), [(32, 80, 33)])
        self.assertEqual((self.opened, self.warned), ([], []))
        self.pump(0.2)                               # what was read until then is listed
        self.assertEqual({r['study_uid'] for r in self.page.model.rows} & set(twins), set(twins))
        self.assertEqual([len(rels) for rels in self.lib.unread(twins).values()], [16])     # of 32 + 32 + 16
        for uid in twins:                            # and the rest is read now
            self.select(uid)
            self.page.open_current()
        self.assertEqual([(len(paths), len(self.who(paths))) for paths, *_ in self.opened], [(40, 1)] * 2)
        self.assertEqual((self.warned, self.lib.unread(twins)), ([], {}))

    def test_one_that_was_stopped_ends_before_the_next_begins(self):
        """It has a file open, and Windows moves no folder in which one is."""
        self.many_twins()
        self.assertEqual(self.while_reading(lambda dlg: dlg.cancel.click(), lambda dlg: self.go.set()),
                         [(32, 80, 33), (0, 80, 33)])
        self.assertEqual([len(paths) for paths, *_ in self.opened], [40])
        self.assertEqual(self.warned, [])

    def test_folders_are_taken_away_after_reading_again_was_stopped(self):
        """It may end later, on a slow drive: no patient comes back with it."""
        for act in (lambda: self.page.remove_folder(self.lib.roots()[0]['id']), lambda: self.page.wipe_all(),
                    lambda: self.page.rebuild_index()):
            shutil.rmtree(os.path.join(self.data, 'twins'), ignore_errors=True)
            self.page.add_folders([self.data])
            self.wait()
            self.many_twins()
            late = []

            def taken_away():
                with mock.patch.object(hv_library_ui, '_LATE_WAIT', 0.05), \
                        mock.patch.object(self.page, 'rescan'):
                    act()
                late.extend(t.name for t in threading.enumerate() if t.name == 'lib-read-again')
            self.while_reading(lambda dlg: dlg.cancel.click(), then=taken_away)
            self.pump(0.2)
            self.assertEqual(late, ['lib-read-again'])              # it was reading still
            count = lambda table: self.lib._conn().execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
            self.assertEqual([count(t) for t in ('study', 'series', 'file', 'study_root')], [0] * 4)
            self.assertEqual(self.page.model.rows, [])

    def test_taking_a_folder_away_waits_for_what_is_being_read(self):
        self.many_twins()
        left = []

        def taken_away():
            threading.Timer(0.1, self.go.set).start()
            self.page.remove_folder(self.lib.roots()[0]['id'])
            left.extend(t for t in threading.enumerate() if t.name == 'lib-read-again')
        self.while_reading(lambda dlg: dlg.cancel.click(), then=taken_away)
        self.assertEqual((left, len(self.begun)), ([], 64))

    def test_the_window_is_closed_while_files_are_read_again(self):
        self.many_twins()

        def close(_dlg):
            threading.Timer(0.1, self.go.set).start()
            self.page.shutdown()
            left.extend(t for t in threading.enumerate() if t.name == 'lib-read-again')
        left = []
        self.assertEqual(self.while_reading(close), [(32, 80, 33)])
        self.assertEqual((self.opened, left, len(self.begun)), ([], [], 64))      # the 32 it was at

    def test_a_file_that_cannot_be_read_again_is_for_the_scan(self):
        twins = self.many_twins()
        os.remove(os.path.join(self.data, 'twins', '1', 'S001', 'IM0001.dcm'))
        self.page.open_current()
        self.assertEqual((self.warned, self.opened), ([self.page._tr('lib_msg_unread')], []))
        self.assertTrue(self.page.scanner.busy())
        self.wait()
        for uid in twins:
            self.select(uid)
            self.page.open_current()
        self.assertEqual(sorted(len(paths) for paths, *_ in self.opened), [39, 40])

    def test_a_thumbnail_that_comes_late_is_not_shown_for_another_patient(self):
        """Whose series has the same UID."""
        one, two, _series = write_twins(os.path.join(self.data, 'twins', '1'), os.path.join(self.data, 'twins', '2'))
        self.page.rescan()
        self.wait()
        jobs = []

        def later(fn, path):
            jobs.append((fn, path, fut := Future()))
            return fut
        with mock.patch.object(self.page._thumb_pool, 'submit', later), \
                mock.patch.object(Future, 'cancel', return_value=False):       # it had begun
            self.select(one)
            self.select(two)
        self.assertEqual(len(jobs), 2)
        for fn, path, fut in reversed(jobs):
            fut.set_result(fn(path))
            self.pump(0.1)
            self.assertGreater(self.corner(), 200)

    def test_a_long_scan_shows_what_it_has_found_and_can_be_stopped(self):
        for k in range(3):
            write_study(os.path.join(self.data, 'more', str(k)), series=[(1, 'Ax', 40)], patient_id=str(k))
        go, scan = threading.Event(), self.lib.scan_root

        def held(rid, progress, **kw):
            def tell(done, total, committed):
                progress(done, total, committed)
                if committed:
                    go.wait(20)
            return scan(rid, progress=tell, **kw)
        with mock.patch.object(hv_library, '_FLUSH_EVERY', 32), mock.patch.object(hv_library, '_NOTIFY_EVERY', 64), \
                mock.patch.object(self.lib, 'scan_root', held):
            self.page.rescan()
            try:
                self.pump_until(lambda: len(self.page.model.rows) > 3, 10)
                self.assertTrue(self.page.scanner.busy())
                self.page.scanner.stop()
            finally:
                go.set()
            self.pump_until(lambda: not any(t.name == 'library-scan' for t in threading.enumerate()))
            self.pump(0.1)
        self.assertEqual(sum(r['n_images'] for r in self.page.model.rows), 13 + 64)
        self.page.rescan()
        self.wait()
        self.assertEqual(sum(r['n_images'] for r in self.page.model.rows), 13 + 120)

    def mouse(self, kind, uid, dx=0, modifiers=None):
        """An event of the left button on a study in the list."""
        table, none = self.page.table, Qt.MouseButton.NoButton
        src = self.page.model.index(self.page.model.row_of(uid), hv_library_ui.C_PATIENT)
        at = QPointF(table.visualRect(self.page.proxy.mapFromSource(src)).center() + QPoint(dx, 0))
        kind, left = getattr(QEvent.Type, kind), Qt.MouseButton.LeftButton
        QApplication.sendEvent(table.viewport(), QMouseEvent(
            kind, at, QPointF(table.viewport().mapToGlobal(at.toPoint())),
            none if kind == QEvent.Type.MouseMove else left,
            none if kind == QEvent.Type.MouseButtonRelease else left,
            modifiers or Qt.KeyboardModifier.NoModifier))

    def test_a_double_click_opens_and_a_drag_after_a_click_does_not(self):
        dragged, table = [], self.page.table

        class Drag(hv_library_ui.QDrag):
            def exec(self, *_actions):
                dragged.append(self.mimeData().data(hv_library_ui._STUDIES_MIME).data().decode())
                return Qt.DropAction.CopyAction
        with mock.patch.object(hv_library_ui, 'QDrag', Drag):
            for uid in (self.kim, self.lee):
                self.opened.clear()
                self.mouse('MouseButtonPress', uid)
                self.mouse('MouseButtonRelease', uid)
                self.mouse('MouseButtonDblClick', uid)
                self.mouse('MouseMove', uid, 2)                             # a hand is not that steady
                self.assertEqual(self.opened, [])
                self.mouse('MouseButtonRelease', uid, 2)
                self.assertEqual([cache_key.split('@')[0] for _p, cache_key, _s in self.opened], [f'study:{uid}'])
                self.assertEqual([r['study_uid'] for r in self.page._selected_rows()], [uid])
            self.assertEqual(dragged, [])
            self.mouse('MouseButtonPress', self.lee)                        # one more click opens nothing
            self.mouse('MouseButtonRelease', self.lee)
            self.assertEqual(len(self.opened), 1)

            # Chosen with a click, and taken to a collection at once.
            self.opened.clear()
            self.mouse('MouseButtonPress', self.old)
            self.mouse('MouseButtonRelease', self.old)
            self.mouse('MouseButtonDblClick', self.old)
            for dx in (4, 9, 20, 40):
                self.mouse('MouseMove', self.old, dx)
            self.assertEqual(dragged, [self.old])
            self.mouse('MouseButtonRelease', self.old, 40)                  # (Windows keeps this one)
            self.assertEqual(self.opened, [])

            # The second press on another study, as when the mouse is moving.
            self.mouse('MouseButtonPress', self.kim)
            self.mouse('MouseButtonRelease', self.kim)
            self.mouse('MouseButtonDblClick', self.lee)
            self.mouse('MouseButtonRelease', self.lee)
            self.assertEqual(self.opened, [])
            self.assertEqual([r['study_uid'] for r in self.page._selected_rows()], [self.lee])
        self.assertEqual(table.state(), table.State.NoState)

    def test_a_double_click_opens_what_was_clicked_or_nothing(self):
        """The study opens when the button goes up, and by then another can be the chosen one."""
        page, table = self.page, self.page.table

        def key(*keys):
            return lambda: [QTest.keyClick(table, k) for k in keys]
        down, up = Qt.Key.Key_Down, Qt.Key.Key_Up
        nothing, itself = [], [self.lee]                    # the one in the middle of three
        for what, meanwhile, opens in (
                ('nothing', lambda: None, itself),
                ('the next', key(down), nothing),
                ('the one above', key(up), nothing),
                ('there and back', key(down, up), itself),
                ('the last', key(Qt.Key.Key_PageDown), nothing),
                ('all of them', table.selectAll, nothing),
                ('none', table.clearSelection, nothing),
                ('the other way round', lambda: table.sortByColumn(
                    hv_library_ui.C_DATE, Qt.SortOrder.AscendingOrder), itself),
                ('not in the list any more', lambda: page.search.setText('김영희'), nothing),
                ('still in the list', lambda: page.search.setText('이철수'), itself),
                ('read again', page.reload, nothing),
                ('after a scan', page.scanner.changed.emit, itself),
                ('elsewhere', lambda: QApplication.sendEvent(table, QFocusEvent(QEvent.Type.FocusOut)), nothing)):
            with self.subTest(what):
                page.search.clear()
                table.sortByColumn(hv_library_ui.C_DATE, Qt.SortOrder.DescendingOrder)
                self.pump(0.05)
                self.assertEqual(self.shown(), [self.kim, self.lee, self.old])
                self.opened.clear()
                self.mouse('MouseButtonPress', self.lee)
                self.mouse('MouseButtonRelease', self.lee)
                self.mouse('MouseButtonDblClick', self.lee)
                with mock.patch.object(QApplication, 'mouseButtons', lambda: Qt.MouseButton.LeftButton):
                    meanwhile()
                at = QPointF(5, 5)                          # wherever that is
                QApplication.sendEvent(table.viewport(), QMouseEvent(
                    QEvent.Type.MouseButtonRelease, at, QPointF(table.viewport().mapToGlobal(at.toPoint())),
                    Qt.MouseButton.LeftButton, Qt.MouseButton.NoButton, Qt.KeyboardModifier.NoModifier))
                self.assertEqual([cache_key[6:].split('@')[0] for _p, cache_key, _s in self.opened], opens)

        # With Ctrl the first click takes it out of what is chosen, and another study is left there.
        page.reload()
        ctrl = Qt.KeyboardModifier.ControlModifier
        self.opened.clear()
        page._restore_selection([self.kim, self.lee], self.lee)
        for kind in ('MouseButtonPress', 'MouseButtonRelease', 'MouseButtonDblClick', 'MouseButtonRelease'):
            self.mouse(kind, self.lee, modifiers=ctrl)
        self.assertEqual(page._selected_uids(), [self.kim])
        self.assertEqual([cache_key.split('@')[0] for _p, cache_key, _s in self.opened], [f'study:{self.lee}'])

    def test_a_thumbnail_opens_its_own_study(self):
        """Those of the study before are there for another moment after an arrow key."""
        page = self.page
        self.select(self.kim)
        self.pump(0.2)
        item = page.series.item(1)
        for how in ('double click', 'menu'):
            with self.subTest(how):
                self.opened.clear()
                page.table.selectRow(page.proxy.mapFromSource(page.model.index(page.model.row_of(self.lee), 0)).row())
                self.assertEqual(page._current_uid(), self.lee)
                self.assertEqual(page._series_sig[0], self.kim)
                if how == 'menu':
                    with mock.patch.object(hv_library_ui.QMenu, 'exec', lambda menu, _at: menu.actions()[0]):
                        page._series_menu(page.series.visualItemRect(item).center())
                else:
                    page.series.itemDoubleClicked.emit(item)
                (_paths, cache_key, series), = self.opened
                self.assertEqual((cache_key.split('@')[0], series),
                                 (f'study:{self.kim}', item.data(Qt.ItemDataRole.UserRole)))
                page.table.selectRow(page.proxy.mapFromSource(page.model.index(page.model.row_of(self.kim), 0)).row())

    def test_a_scan_does_not_come_between_two_clicks(self):
        """On a list that was renewed after the first press, the second is a first one."""
        self.pump(0.6)
        page, now = self.page, [0]
        rows, timer = page.model.rows, page._refresh_timer
        # A clock that only goes on when the test says so.
        clock = mock.Mock(start=lambda: now.__setitem__(0, 0), isValid=lambda: True, elapsed=lambda: now[0])
        with mock.patch.object(QApplication, 'doubleClickInterval', lambda: 200), \
                mock.patch.object(page.table, '_since', clock):
            self.mouse('MouseButtonPress', self.kim)
            self.mouse('MouseButtonRelease', self.kim)
            for scanned in (page.scanner.changed.emit, lambda: page._on_root_done(1, {}), page._on_scan_idle):
                timer.stop()
                scanned()
                self.assertTrue(page.model.rows is rows)
                self.assertTrue(timer.isActive())
                self.assertEqual(timer.interval(), 220)
            now[0] = 150
            self.mouse('MouseButtonDblClick', self.kim)
            now[0] = 60000                                                  # held down for long
            for what, there in ('mouseButtons', Qt.MouseButton.LeftButton), ('activePopupWidget', page):   # (a menu)
                with mock.patch.object(QApplication, what, lambda: there):
                    for _ in range(3):
                        timer.stop()
                        timer.timeout.emit()
                        self.assertTrue(page.model.rows is rows)
                        self.assertTrue(timer.isActive())
            self.mouse('MouseButtonRelease', self.kim)
            self.assertEqual(len(self.opened), 1)
            self.pump_until(lambda: page.model.rows is not rows)
            # What the user does shows at once, and so does a scan while nothing is pressed.
            for renew in (page.reload, page.scanner.changed.emit):
                rows = page.model.rows
                renew()
                self.assertTrue(page.model.rows is not rows)

    def test_a_study_in_two_places_gets_its_thumbnails_after_the_scan(self):
        """There may be another patient's among its files; mostly there is not,
        and nothing else about the study changes."""
        shutil.copytree(os.path.join(self.data, 'kim'), os.path.join(self.data, 'kim again'))
        self.page.rescan()
        self.wait()
        self.earlier()

        def pictures():
            blank = self.page._blank.toImage()
            return [self.page.series.item(i).icon().pixmap(144, 144).toImage() != blank
                    for i in range(self.page.series.count())]
        self.select(self.kim)
        self.pump(0.3)
        self.assertEqual(pictures(), [False, False])
        self.page.rescan()
        self.wait()
        self.pump(0.3)
        self.assertEqual(pictures(), [True, True])

    def test_shutdown_while_scan_results_are_queued(self):
        """A stop still posts idle. Its reload used to revive the selection
        timer, which then tried to open this database in the next setUp."""
        self.select(self.kim)
        page = self.page
        page.memo.setPlainText('saved on exit')
        idle = []
        page.scanner.idle.connect(lambda: idle.append(True))
        page.rescan()
        worker = page.scanner._thread
        page.shutdown()
        if worker is not None:
            worker.join(3)
            self.assertFalse(worker.is_alive())
        self.assertEqual(self.stored(self.kim)['comment'], 'saved on exit')
        self.lib.close()
        self.app.processEvents()                     # queued scanner results
        self.assertEqual(idle, [True])
        self.assertFalse(page._select_timer.isActive())
        self.assertIsNone(self.lib._local.conn)
        page.start()                                 # delayed startup
        self.assertFalse(page.scanner.busy())
        page.table.clearSelection()
        page.search.setText('Chest')
        page.table.selectRow(0)
        self.assertFalse(page._select_timer.isActive())
        self.assertIsNone(self.lib._local.conn)

    def test_many_mixed_up_files_have_to_wait_for_the_scan(self):
        twins = write_twins(os.path.join(self.data, 'twins', '1'), os.path.join(self.data, 'twins', '2'))[:2]
        self.page.rescan()
        self.wait()
        self.earlier()
        (listed,) = {r['study_uid'] for r in self.page.model.rows} & set(twins)
        with mock.patch.object(hv_library_ui, '_READ_NOW', 5):
            self.select(self.kim)
            self.page.table.selectAll()                     # and of these kim is the last to be opened
            self.page.open_selected()
            self.assertEqual(self.warned, [self.page._tr('lib_msg_unread')])
            self.assertFalse({source.partition(':')[2].partition('@')[0] for _paths, source, _series in self.opened}
                             & {listed, self.kim})
            self.assertTrue(self.page.scanner.busy())
            self.wait()
            self.opened.clear()
            for uid in twins:
                self.select(uid)
                self.page.open_current()
        self.assertEqual([self.who(paths) for paths, *_ in self.opened], [{'ONE'}, {'TWO'}])
        self.assertEqual(len(self.warned), 1)

    def test_mixed_up_files_in_two_folders(self):
        """The one listed may have none in the folder that is looked at."""
        folders = [os.path.join(self.tmp, name) for name in ('f1', 'f2')]
        twins = write_twins(*folders)[:2]
        self.page.add_folders(folders)
        self.wait()
        self.earlier()
        (listed,) = {r['study_uid'] for r in self.page.model.rows} & set(twins)
        k = twins.index(listed)
        place = next(r['id'] for r in self.lib.roots() if r['name'] == ('f1', 'f2')[1 - k])
        self.choose(('root', place))
        self.assertEqual(self.shown(), [listed])
        self.select(listed)
        self.page.open_current()
        self.assertEqual([(self.who(paths), len(paths)) for paths, *_ in self.opened], [({('ONE', 'TWO')[k]}, 3)])
        self.assertEqual((self.shown(), self.warned), ([twins[1 - k]], []))

    def test_a_study_with_files_of_several_patients_is_marked(self):
        one, two, _series = write_twins(os.path.join(self.data, 'twins', '1'), os.path.join(self.data, 'twins', '2'))
        for name in os.listdir(os.path.join(self.data, 'twins', '2')):
            path = os.path.join(self.data, 'twins', '2', name)
            ds = pydicom.dcmread(path)
            ds.StudyInstanceUID = one
            ds.save_as(path)
        self.page.rescan()
        self.wait()
        model = self.page.model
        icon, tip = Qt.ItemDataRole.DecorationRole, Qt.ItemDataRole.ToolTipRole
        for uid in (one, self.kim, self.lee, self.old):
            at = model.index(model.row_of(uid), hv_library_ui.C_PATIENT)
            self.assertEqual((model.data(at, icon) is not None, model.data(at, tip) is not None), (uid == one,) * 2)
        self.assertIn('TWO (2)', model.data(model.index(model.row_of(one), hv_library_ui.C_PATIENT), tip))
        warn = self.page.d_mixed
        self.select(self.old)                                   # (a name in the same script: they differ in height)
        size = self.page.minimumSizeHint()
        self.select(one)
        self.assertTrue(warn.isVisible())
        self.assertEqual(warn._full, 'Also files of: TWO (2)')          # ONE is right above
        self.assertEqual(self.page.minimumSizeHint(), size)
        self.select(self.kim)
        self.assertFalse(warn.isVisible())
        self.page.table.selectAll()
        self.pump(0.1)
        self.assertTrue(warn.isVisible())
        self.assertEqual(warn._full, self.page._tr('lib_mixed_n').format(n=1))
        for text in ('one', 'two'):                             # found by either name
            self.page.search.setText(text)
            self.pump(0.4)
            self.assertEqual(self.shown(), [one])
        self.assertIn('two', self.page._visible_text(model.rows[model.row_of(one)]))

    def test_unplugged_folder_is_kept_and_cannot_be_opened(self):
        os.rename(self.data, self.data + '-gone')
        self.page.rescan()
        self.wait()
        self.assertEqual(len(self.shown()), 3)
        self.assertFalse(any(r['online'] for r in self.page.model.rows))
        self.select(self.kim)
        self.assertFalse(self.page.open_btn.isEnabled())
        self.assertEqual(self.page.series.count(), 2)     # still listed from the index
        self.page.open_current()
        self.assertEqual(self.opened, [])
        self.assertIn('not connected', self.messages[-1])

        os.rename(self.data + '-gone', self.data)
        self.page.rescan()
        self.wait()
        self.assertTrue(all(r['online'] for r in self.page.model.rows))

    def test_drive_pulled_after_the_last_scan(self):
        self.select(self.kim)
        os.rename(self.data, self.data + '-gone')
        self.page.open_current()                          # the index still says online
        self.pump(0.1)
        self.assertEqual(self.opened, [])
        self.assertFalse(any(r['online'] for r in self.page.model.rows))

    # ── what the user enters ──────────────────────────────────
    def test_status_star_tags_and_memo_are_saved(self):
        self.select(self.lee)
        self.page._status_btns[hv_library.STATUS_DONE].click()
        self.page.star_btn.click()
        self.page.tags.setFocus()
        QTest.keyClicks(self.page.tags, 'nodule; follow-up, nodule')
        QTest.keyClick(self.page.tags, Qt.Key.Key_Return)
        self.page.memo.setFocus()
        QTest.keyClicks(self.page.memo, 'window width 1500')   # W types, it is not a shortcut
        self.select(self.kim)                             # leaving the study saves the memo
        st = self.stored(self.lee)
        self.assertEqual(st['status'], hv_library.STATUS_DONE)
        self.assertTrue(st['flagged'])
        self.assertEqual(st['tags'], 'nodule, follow-up')
        self.assertEqual(st['comment'], 'window width 1500')
        self.assertEqual(self.stored(self.kim)['comment'], '')

        self.page.search.setText('follow-up')             # memo and tags are searchable
        self.pump(0.1)
        self.assertEqual(self.shown(), [self.lee])

    def test_a_memo_that_could_not_be_saved(self):
        """Another window writes for too long: it is saved when the study is left, or later."""
        page = self.page
        self.lib._conn().execute("PRAGMA busy_timeout=20")
        other = sqlite3.connect(self.lib.db_path, isolation_level=None)
        self.addCleanup(other.close)
        for k, leave in enumerate((lambda: self.select(self.lee), page._memo_timer.timeout.emit, page._flush_edits)):
            with self.subTest(k):
                self.select(self.kim)
                page.memo.setPlainText(f'finding {k}')
                other.execute("BEGIN IMMEDIATE")
                with self.assertRaises(sqlite3.OperationalError):
                    page._save_memo()
                self.assertTrue(page._memo_timer.isActive())            # it tries again by itself
                page.reload()                                           # a scan has ended meanwhile
                self.select(self.kim)
                self.assertEqual(page.memo.toPlainText(), f'finding {k}')
                other.execute("ROLLBACK")
                leave()
                self.assertEqual(self.stored(self.kim)['comment'], f'finding {k}')
                self.select(self.lee)
                self.select(self.kim)
                self.assertEqual(page.memo.toPlainText(), f'finding {k}')
                self.assertFalse(page._memo_timer.isActive())

    def test_any_file_that_is_left_is_enough(self):
        """Of a study with many, before a scan has seen that the others are gone."""
        uid, _ = write_study(os.path.join(self.data, 'many'), series=[(1, 'Ax', 9), (2, 'Cor', 7)])
        self.page.rescan()
        self.wait()
        rid = next(iter(self.page._roots))
        paths = self.lib.study_files(uid, rid)
        self.assertEqual(len(paths), 16)
        self.messages.clear()
        for left in (paths[1::2], paths[-1:]):
            for p in paths:
                if p not in left and os.path.exists(p):
                    os.remove(p)
            self.page.open_study(uid)
            self.assertEqual((len(self.opened), self.messages), (1, []))
            self.opened.clear()
        os.remove(paths[-1])
        self.page.open_study(uid)
        self.assertEqual((self.opened, self.messages), ([], [hv_library_ui.STRINGS['en']['lib_msg_gone']]))
        self.wait()

    def test_names_that_had_to_stay_are_gone_after_the_next_scan(self):
        """Something was reading in the file when the folder was taken off the list."""
        write_study(os.path.join(self.tmp, 'other'), patient_name='SECRET')
        self.page.add_folders([os.path.join(self.tmp, 'other')])
        self.wait()
        reader = sqlite3.connect(self.lib.db_path)
        self.addCleanup(reader.close)
        reader.execute("BEGIN")
        reader.execute("SELECT COUNT(*) FROM file").fetchone()

        def names():
            count = 0
            for end in ('', '-wal'):
                if os.path.exists(self.lib.db_path + end):
                    with open(self.lib.db_path + end, 'rb') as f:
                        count += f.read().count(b'SECRET')
            return count
        self.page.remove_folder(max(self.page._roots))
        self.assertGreater(names(), 0)
        reader.execute("COMMIT")
        self.page.rescan()
        self.wait()
        self.assertEqual((names(), self.lib.setting('shrink')), (0, ''))

    def test_a_folder_that_went_away_while_the_user_was_told_something_else(self):
        self.page._after_copy.add(1)
        name = self.page._root_name(1)
        self.page._on_root_done(1, {'root_id': 1, 'offline': True})
        self.assertIn(hv_library_ui.STRINGS['en']['lib_msg_root_offline'].format(name=name), self.messages)

    def test_status_applies_to_every_selected_study(self):
        self.page.table.selectAll()
        self.pump(0.15)
        self.page._status_btns[hv_library.STATUS_DONE].click()
        self.assertEqual({s['status'] for s in self.lib.studies()}, {hv_library.STATUS_DONE})

    def test_rescan_while_typing_leaves_the_field_alone(self):
        self.select(self.lee)
        self.page.activateWindow()
        self.page.tags.setFocus()
        QTest.keyClicks(self.page.tags, 'nodule, ')
        self.assertTrue(self.page.tags.hasFocus())
        self.page.reload()                                # what a background scan does
        self.pump(0.2)
        self.assertEqual(self.page.tags.text(), 'nodule, ')

    def test_enter_opens_every_selected_study_the_focused_one_last(self):
        self.page.table.selectAll()
        cur = self.page.proxy.mapFromSource(
            self.page.model.index(self.page.model.row_of(self.lee), 0))
        self.page.table.selectionModel().setCurrentIndex(
            cur, self.page.table.selectionModel().SelectionFlag.NoUpdate)
        self.pump(0.2)
        QTest.keyClick(self.page.table, Qt.Key.Key_Return)
        self.pump(0.1)
        keys = [key.split('@')[0] for _paths, key, _series in self.opened]
        self.assertEqual(sorted(keys), sorted(f"study:{u}" for u in (self.kim, self.lee, self.old)))
        self.assertEqual(keys[-1], f"study:{self.lee}")
        self.assertTrue(all(self.stored(u)['status'] == hv_library.STATUS_ACTIVE
                            for u in (self.kim, self.lee, self.old)))

    # ── folder hierarchy ──────────────────────────────────────
    def source(self, view):
        """The source-tree item of a view, looking only at what is filled in."""
        def walk(item):
            if item.data(0, Qt.ItemDataRole.UserRole) == view:
                return item
            for i in range(item.childCount()):
                found = walk(item.child(i))
                if found is not None:
                    return found
            return None
        tree = self.page.tree
        for i in range(tree.topLevelItemCount()):
            found = walk(tree.topLevelItem(i))
            if found is not None:
                return found
        return None

    def below(self, item):
        return [(item.child(i).text(0), item.child(i).text(1)) for i in range(item.childCount())]

    def add_research_folder(self):
        base = os.path.join(self.tmp, 'research')
        uids = {}
        for group, case in (('benign', 'case 2'), ('benign', 'case 10'), ('cancer', 'case 9')):
            uids[case], _ = write_study(os.path.join(base, group, case),
                                        series=[(1, 'T2', 2), (2, 'ADC', 2)],
                                        patient_name='ANON', patient_id=case, modality='MR',
                                        study_date=_day(5))
        self.page.add_folders([base])
        self.wait()
        rid = next(r['id'] for r in self.lib.roots() if r['path'].endswith('research'))
        return rid, uids

    def test_subfolders_are_listed_and_filter_the_list(self):
        rid, uids = self.add_research_folder()
        root = self.source(('root', rid))
        self.assertEqual(root.text(1), '3')
        self.assertEqual(self.below(root), [])            # filled in when opened
        root.setExpanded(True)
        self.pump(0.05)
        self.assertEqual(self.below(root), [('benign', '2'), ('cancer', '1')])

        benign = self.source(('dir', rid, 'benign'))
        self.page.tree.setCurrentItem(benign)
        self.pump(0.1)
        self.assertEqual(sorted(self.shown()), sorted([uids['case 2'], uids['case 10']]))
        benign.setExpanded(True)
        self.pump(0.05)
        self.assertEqual(self.below(benign), [('case 2', '1'), ('case 10', '1')])   # 2 before 10

        self.page.tree.setCurrentItem(self.source(('dir', rid, 'benign/case 10')))
        self.pump(0.1)
        self.assertEqual(self.shown(), [uids['case 10']])
        self.select(uids['case 10'])
        self.page.open_current()                          # opened from the folder it is shown in
        self.assertTrue(self.opened[-1][1].endswith(f"@{rid}"))

        # A rescan rebuilds the tree: what was open stays open, the choice stays.
        self.page.rescan()
        self.wait()
        self.assertEqual(self.page._view, ('dir', rid, 'benign/case 10'))
        self.assertEqual(self.page.tree.currentItem().text(0), 'case 10')
        self.assertEqual(self.below(self.source(('root', rid))), [('benign', '2'), ('cancer', '1')])
        self.assertEqual(self.shown(), [uids['case 10']])

        # The folder goes away: fall back to the registered folder.
        shutil.rmtree(os.path.join(self.tmp, 'research', 'benign', 'case 10'))
        self.page.rescan()
        self.wait()
        self.assertEqual(self.page._view, ('root', rid))
        self.assertEqual(sorted(self.shown()), sorted([uids['case 2'], uids['case 9']]))

    def test_a_long_folder_tree_stays_where_it_was_scrolled(self):
        base = os.path.join(self.tmp, 'many')
        for k in range(1, 46):
            write_study(os.path.join(base, f"case {k}"), series=[(1, 'A', 1), (2, 'B', 1)],
                        patient_id=f"M{k}", study_date=_day(8))
        self.page.add_folders([base])
        self.wait()
        rid = next(r['id'] for r in self.lib.roots() if r['path'].endswith('many'))
        self.source(('root', rid)).setExpanded(True)
        self.pump(0.1)
        bar = self.page.tree.verticalScrollBar()
        self.assertGreater(bar.maximum(), 0)
        bar.setValue(bar.maximum())
        self.pump(0.05)
        where = bar.value()
        self.page.reload()                                # as a scan in progress does
        self.assertEqual(bar.value(), where)
        self.pump(0.1)
        self.assertEqual(bar.value(), where)
        self.select(self.kim)
        self.page._on_status_clicked(hv_library.STATUS_DONE)     # rebuilds the counts
        self.pump(0.1)
        self.assertEqual(bar.value(), where)

    def test_series_folders_are_not_listed_below_a_study(self):
        rid = self.lib.roots()[0]['id']
        root = self.source(('root', rid))
        root.setExpanded(True)
        self.pump(0.05)
        self.assertEqual([name for name, _n in self.below(root)], ['kim', 'lee', 'old'])
        kim = self.source(('dir', rid, 'kim'))            # two series folders inside
        self.assertEqual(kim.childIndicatorPolicy(),
                         kim.ChildIndicatorPolicy.DontShowIndicatorWhenChildless)
        self.assertEqual(kim.childCount(), 0)

    def test_folder_names_are_shown_and_searchable(self):
        rid, uids = self.add_research_folder()
        row = next(r for r in self.page.model.rows if r['study_uid'] == uids['case 9'])
        self.assertEqual(row['loc_text'], 'research › cancer › case 9')
        self.assertTrue(row['loc_tip'].endswith(os.path.join('research', 'cancer', 'case 9')))
        self.page.tree.setCurrentItem(self.source(('quick', 'all')))
        self.page.search.setText('cancer')
        self.pump(0.1)
        self.assertEqual(self.shown(), [uids['case 9']])

    # ── folders ───────────────────────────────────────────────
    def test_remove_rebuild_and_wipe(self):
        self.select(self.kim)
        QTest.keyClicks(self.page.memo, 'keep this')
        self.page.rebuild_index()                         # memo typed just before is saved
        self.wait()
        self.assertEqual(len(self.shown()), 3)
        self.assertEqual(self.stored(self.kim)['comment'], 'keep this')

        self.select(self.kim)
        self.pump(1.0)
        self.assertTrue(os.listdir(os.path.join(self.tmp, 'thumbs')))
        rid = self.lib.roots()[0]['id']
        self.page.remove_folder(rid)
        self.assertEqual(self.shown(), [])
        self.assertEqual(self.page.stack.currentIndex(), 1)   # "no folders yet"

        self.page.add_folders([self.data])
        self.wait()
        self.assertEqual(self.stored(self.kim)['comment'], 'keep this')
        self.page.wipe_all()
        self.assertEqual((self.lib.roots(), self.lib.studies()), ([], []))
        self.assertEqual(os.listdir(os.path.join(self.tmp, 'thumbs')), [])
        self.assertEqual(self.page.stack.currentIndex(), 1)
        self.assertTrue(os.path.isdir(os.path.join(self.data, 'kim', 'S002')))   # files untouched

        self.page.add_folders([self.data])
        self.wait()
        self.assertEqual(self.stored(self.kim)['comment'], '')

    def test_export_then_import_into_an_empty_library(self):
        self.lib.set_comment(self.kim, 'from the first PC')
        dest = os.path.join(self.tmp, 'usb', hv_library.PORTABLE_NAME)
        self.assertEqual(self.page.export_library(dest), dest)
        self.assertIn('exported', self.messages[-1])
        self.assertIsNone(self.page.export_library(self.lib.db_path))
        self.assertIn('in use', self.messages[-1])

        self.page.wipe_all()
        self.assertEqual(self.shown(), [])
        self.assertTrue(self.page.import_library(dest))
        self.assertEqual(len(self.shown()), 3)                # listed at once, from the file
        self.assertIn('1 folder', self.messages[-1])
        self.wait()
        self.assertEqual(len(self.shown()), 3)
        self.assertEqual(self.stored(self.kim)['comment'], 'from the first PC')

        self.assertFalse(self.page.import_library(os.path.join(self.tmp, 'nothing.db')))
        self.assertIn('could not be imported', self.messages[-1])

    def test_export_next_to_the_program_carries_on_in_that_file(self):
        program = os.path.join(self.tmp, 'program')
        self.page._export_dir = program
        dest = os.path.join(program, hv_library.PORTABLE_NAME)
        self.assertEqual(self.page.export_library(dest), dest)
        self.assertIn('Now using', self.messages[-1])
        self.lib = self.page._library                         # closed by close_page()
        self.assertEqual(self.lib.db_path, dest)
        self.wait()
        self.assertEqual(len(self.shown()), 3)
        self.select(self.kim)
        QTest.keyClicks(self.page.memo, 'after the export')
        self.page._flush_edits()
        reopened = Library(dest)
        self.addCleanup(reopened.close)
        self.assertEqual(next(s for s in reopened.studies()
                              if s['study_uid'] == self.kim)['comment'], 'after the export')

    def test_folder_tree_in_an_exported_and_in_an_imported_library(self):
        rid, uids = self.add_research_folder()
        self.source(('root', rid)).setExpanded(True)
        self.pump(0.05)
        self.page.tree.setCurrentItem(self.source(('dir', rid, 'benign')))
        self.pump(0.1)

        # Carrying on in the file exported next to the program: the tree is
        # as it was opened and the chosen subfolder still filters the list.
        program = os.path.join(self.tmp, 'program')
        self.page._export_dir = program
        dest = os.path.join(program, hv_library.PORTABLE_NAME)
        self.assertEqual(self.page.export_library(dest), dest)
        self.lib = self.page._library                         # closed by close_page()
        self.wait()
        self.assertEqual(self.page._view, ('dir', rid, 'benign'))
        self.assertEqual(self.below(self.source(('root', rid))), [('benign', '2'), ('cancer', '1')])
        self.assertEqual(sorted(self.shown()), sorted([uids['case 2'], uids['case 10']]))

        # Imported into an emptied library: the subfolders come with the index.
        usb = os.path.join(self.tmp, 'usb', hv_library.PORTABLE_NAME)
        self.assertEqual(self.page.export_library(usb), usb)
        self.page.wipe_all()
        self.assertTrue(self.page.import_library(usb))
        rid = next(r['id'] for r in self.lib.roots() if r['path'].endswith('research'))
        root = self.source(('root', rid))
        root.setExpanded(True)                                # the scan has not reported yet
        self.assertEqual(self.below(root), [('benign', '2'), ('cancer', '1')])
        self.wait()                                           # ...and it rebuilds the tree
        self.assertEqual(self.below(self.source(('root', rid))), [('benign', '2'), ('cancer', '1')])
        self.page.tree.setCurrentItem(self.source(('dir', rid, 'cancer')))
        self.pump(0.1)
        self.assertEqual(self.shown(), [uids['case 9']])

    def test_rescan_right_after_stop_is_not_lost(self):
        big, _ = write_study(os.path.join(self.data, 'big'), series=[(1, 'Ax', 400)],
                             patient_id='BIG')
        self.page.rescan()
        self.page.scanner.stop()                          # "Stop", then "Rescan" at once
        self.page.rescan()
        self.wait()
        self.assertEqual(self.stored(big)['n_images'], 400)
        self.assertFalse(self.page.scanner.busy())
        self.assertFalse(self.page.scan_box.isVisible())

    def test_adding_the_same_or_a_nested_folder_adds_nothing(self):
        self.page.add_folders([self.data, os.path.join(self.data, 'kim')])
        self.wait()
        self.assertEqual(len(self.lib.roots()), 1)
        self.assertIn('already in the list', self.messages[-2])
        self.assertIn('inside the folder', self.messages[-1])
        self.assertEqual(len(self.shown()), 3)


@unittest.skipUnless(HAVE_QT, "PyQt6 is not installed")
class StringTests(unittest.TestCase):
    def test_every_language_has_every_string_with_the_same_fields(self):
        ref = hv_library_ui.STRINGS['ko']
        fields = lambda text: sorted(re.findall(r'\{(\w+)\}', text))
        for lang, table in hv_library_ui.STRINGS.items():
            self.assertEqual(set(table), set(ref), lang)
            for key, text in table.items():
                self.assertEqual(fields(text), fields(ref[key]), f"{lang}:{key}")


if __name__ == '__main__':
    unittest.main()
