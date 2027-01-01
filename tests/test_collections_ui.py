"""Tests for collections on the library page.  Runs without a display."""

import csv
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
import zipfile
from concurrent.futures import Future
from datetime import date, timedelta
from unittest import mock
from xml.etree import ElementTree

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    from PyQt6.QtCore import QMimeData, QPoint, QPointF, Qt, QUrl
    from PyQt6.QtGui import QDragEnterEvent, QDragMoveEvent, QDropEvent, QFontDatabase
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QApplication, QLabel, QMenu, QMessageBox
    import hv_library_ui
    from hv_library_ui import LibraryPage, _LeftOutDialog, _NewCollectionDialog
    HAVE_QT = True
except ImportError:
    HAVE_QT = False
import pydicom                                      # noqa: E402
from pydicom.uid import generate_uid                # noqa: E402
import hv_anonymize as hva                          # noqa: E402
import hv_collection as hvc                         # noqa: E402
import hv_library                                   # noqa: E402
import hv_marks as hvm                              # noqa: E402
import hv_xlsx                                      # noqa: E402
from hv_library import Library                      # noqa: E402
from make_dicom import write_file, write_study, write_twins     # noqa: E402
from test_library import as_version                 # noqa: E402
from qt_cleanup import close_page, stop_timer       # noqa: E402
from qt_wait import Waits, at_once, show_now        # noqa: E402


def cells(path):
    """The text in a workbook written by hv_xlsx, row by row."""
    ns = '{http://schemas.openxmlformats.org/spreadsheetml/2006/main}'
    with zipfile.ZipFile(path) as z:
        sheet = ElementTree.fromstring(z.read('xl/worksheets/sheet1.xml'))
    width = len(sheet.find(f'.//{ns}row'))
    out = []
    for row in sheet.iter(f'{ns}row'):
        line = [''] * width
        for c in row:
            number = c.find(f'{ns}v')
            line[ord(c.get('r')[0]) - 65] = (c.find(f'{ns}is/{ns}t').text if number is None
                                             else json.loads(number.text))
        out.append(line)
    return out


@unittest.skipUnless(HAVE_QT, "PyQt6 is not installed")
class CollectionPageTests(Waits, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv[:1])

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='hvcui-')
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.data = os.path.join(self.tmp, 'reading')
        self.home = os.path.join(self.tmp, 'HwangViewer Library')
        day = lambda n: (date.today() - timedelta(days=n)).strftime('%Y%m%d')
        self.kim, self.kim_series = write_study(
            os.path.join(self.data, 'kim'), series=[(2, 'T2', 3), (9, 'Arterial', 4)],
            patient_name='김영희', patient_id='P1', modality='MR', study_date=day(0))
        self.lee, _ = write_study(os.path.join(self.data, 'lee'), series=[(2, 'Lung', 5)],
                                  patient_name='이철수', patient_id='P2', study_date=day(3))
        self.lib = Library(os.path.join(self.tmp, 'db', 'library.db'))
        self.messages, self.opened, self.warnings, self.trashed, self.logged = [], [], [], [], []
        strings = hv_library_ui.STRINGS['en']
        self.page = LibraryPage(self.lib, lambda k: strings.get(k, k),
                                os.path.join(self.tmp, 'thumbs'), log=self.logged.append)
        self.addCleanup(close_page, self.page)
        self.page._warn = self.warnings.append
        self.page._trash = self.trash              # never the real recycle bin
        waits = mock.patch.object(hv_library_ui, '_BIN_WAITS', (0.01,))
        waits.start()
        self.addCleanup(waits.stop)
        self.page.message.connect(self.messages.append)
        self.page.open_files.connect(lambda *a: self.opened.append(a[:3]))
        self.page.resize(1400, 900)
        self.page.show()
        with at_once(self.page):
            self.page.add_folders([self.data])
            self.wait()
        self.src = self.lib.roots()[0]['id']

    def earlier(self):
        """The page, as it comes up after v4.9.0: before the first scan."""
        close_page(self.page)
        as_version(2, self.lib.db_path)
        self.lib = Library(self.lib.db_path)
        strings = hv_library_ui.STRINGS['en']
        self.page = LibraryPage(self.lib, lambda k: strings.get(k, k), os.path.join(self.tmp, 'thumbs'))
        self.addCleanup(close_page, self.page)
        self.page._warn = self.warnings.append
        self.page._trash = self.trash
        self.page.resize(1400, 900)
        self.page.show()
        self.page.reload()
        self.pump(0.1)

    def twins(self):
        """Two patients with the same UIDs in the registered folder, as an
        earlier version listed them -> (their studies, the one that is listed)."""
        twins = write_twins(os.path.join(self.data, 'twins', '1'), os.path.join(self.data, 'twins', '2'))[:2]
        self.page.rescan()
        self.wait()
        return twins

    def who(self, uid, rid):
        return [str(pydicom.dcmread(p).PatientName) for p in self.lib.study_files(uid, rid)]

    def trash(self, path):
        bin_dir = os.path.join(self.tmp, 'bin', str(len(self.trashed)))
        os.makedirs(bin_dir)
        shutil.move(path, bin_dir)
        self.trashed.append(path)
        return True

    def make(self, name='HCC'):
        rid, problem = self.page.new_collection(name, self.home)
        self.assertEqual(problem, '')
        return rid

    def show(self, rid):
        item = self.item(rid)
        self.page.tree.setCurrentItem(item)
        show_now(self.page)

    def item(self, rid):
        return self.item_of(('root', rid))

    def item_of(self, view):
        tree = self.page.tree
        for i in range(tree.topLevelItemCount()):
            top = tree.topLevelItem(i)
            for k in range(top.childCount()):
                if top.child(k).data(0, Qt.ItemDataRole.UserRole) == view:
                    return top.child(k)
        self.fail('not in the tree')

    def shown(self):
        proxy = self.page.proxy
        return [self.page._row_at(proxy.index(i, 0))['study_uid']
                for i in range(proxy.rowCount())]

    def select(self, uid):
        src = self.page.model.index(self.page.model.row_of(uid), 0)
        self.page.table.selectRow(self.page.proxy.mapFromSource(src).row())
        show_now(self.page)

    def manifest(self, rid):
        with open(os.path.join(self.lib.root_path(rid), 'collection.json'), encoding='utf-8') as f:
            return json.load(f)

    # ── making and filling ────────────────────────────────────
    def test_make_fill_look_and_open(self):
        rid = self.make()
        entry = self.item(rid)
        self.assertEqual(entry.parent().text(0), 'Collections')
        self.assertEqual((entry.text(0), entry.text(1)), ('HCC', '0'))
        self.show(rid)
        self.assertEqual(self.page.stack.currentIndex(), 2)
        self.assertIn('Drag studies', self.page.note.text())

        self.page.add_to_collection([self.kim, self.lee], rid)
        self.wait()
        self.assertEqual(self.warnings, [])
        self.assertIn("Copied to 'HCC'  —  12 new files, 0 already there", self.messages[-1])
        self.assertFalse(self.page.scan_box.isVisible())
        self.assertEqual(self.shown(), [self.kim, self.lee])
        self.assertEqual(self.item(rid).text(1), '2')
        self.assertEqual(self.item(rid).childCount(), 0)       # not our per-study folders
        row = self.page.model.rows[self.page.model.row_of(self.kim)]
        self.assertEqual(set(row['loc_text'].split(', ')), {'reading › kim', 'HCC'})

        # Opened from the collection: its own copies.
        self.select(self.kim)
        self.page.open_current()
        paths, key, _series = self.opened[-1]
        self.assertEqual(len(paths), 7)
        self.assertTrue(all(p.startswith(self.home + os.sep) for p in paths))
        self.assertEqual(key, f'study:{self.kim}@{rid}')

        self.page.add_to_collection([self.kim], rid)             # its only other place is the source
        self.wait()
        self.assertIn('0 new files, 7 already there', self.messages[-1])
        self.assertFalse([m for m in self.logged if 'HCC' in m or self.tmp in m])   # counts only

    def test_dialog_checks_name_and_place(self):
        with mock.patch.object(hvc, 'synced_folder', return_value=True):
            dlg = _NewCollectionDialog(self.page._tr, self.home, lambda *a: '', self.page)
            self.assertIn('cloud', dlg.problem.text())
        made = []

        def create(*what):
            rid, problem = self.page.new_collection(*what)
            made.append(rid)
            return problem
        dlg = _NewCollectionDialog(self.page._tr, self.home, create, self.page)
        self.assertEqual(dlg.problem.text(), '')
        self.assertFalse(dlg.ok.isEnabled())
        dlg.name.setText('???')
        self.assertFalse(dlg.ok.isEnabled())
        os.makedirs(os.path.join(self.home, 'taken', 'x'))
        dlg.name.setText('taken')
        dlg.accept()
        self.assertIn('already a folder', dlg.problem.text())
        self.assertEqual(dlg.result(), 0)                       # still open
        dlg.name.setText('증례: 간')
        dlg.accept()
        self.assertEqual(dlg.result(), 1)
        self.assertEqual(self.page._roots[made[-1]]['name'], '증례: 간')
        self.assertEqual(self.page._collection_home(), (self.home, ''))     # remembered

    def test_a_dialog_that_grows_stays_on_the_screen(self):
        room = self.app.primaryScreen().availableGeometry()
        for lang, strings in hv_library_ui.STRINGS.items():
            for later in (True, False):                         # 'de-identified' is chosen in it, or was before
                dlg = _NewCollectionDialog(lambda k: strings.get(k, k), self.home, lambda *a: '', self.page,
                                           anonymous=not later, purpose='research', entered=('research',))
                dlg.move(room.left() + 40, room.bottom() - 330)
                dlg.show()
                self.pump(0.02)
                top = dlg.y()
                if later:
                    dlg.anonymous.click()
                    self.pump(0.02)
                    self.assertLess(dlg.y(), top, lang)
                self.assertTrue(dlg.frameGeometry().bottom() <= room.bottom() or dlg.y() == room.top(), lang)
                self.assertGreaterEqual(dlg.y(), room.top(), lang)
                dlg.done(0)

    def test_dialog_says_when_the_last_place_is_gone(self):
        gone, default = os.path.join(self.tmp, 'E', 'cases'), os.path.join(self.tmp, 'default')
        self.lib.set_setting('collection_home', gone)
        shown = []

        def look(dlg):
            shown.append((dlg.home, dlg.problem.text()))
            dlg.home = self.home                                # another one is chosen
            dlg._check()
            shown.append((dlg.home, dlg.problem.text()))
            return 0
        with mock.patch.object(hv_library_ui, '_default_collection_home', return_value=default), \
                mock.patch.object(_NewCollectionDialog, 'exec', look):
            self.page.new_collection_dialog()
            self.assertEqual(shown[0][0], default)
            self.assertIn(gone, shown[0][1])
            self.assertEqual(shown[1], (self.home, ''))
            for last in ('', default):                          # nothing to tell
                self.lib.set_setting('collection_home', last)
                self.assertEqual(self.page._collection_home(), (default, ''))

    def test_default_place_is_not_a_synced_one(self):
        cloud = os.path.join(self.tmp, 'OneDrive - Hospital', 'Documents')
        with mock.patch.object(hv_library_ui.QStandardPaths, 'writableLocation',
                               return_value=cloud):
            self.assertFalse(hvc.synced_folder(hv_library_ui._default_collection_home()))
        plain = os.path.join(self.tmp, 'Documents')
        with mock.patch.object(hv_library_ui.QStandardPaths, 'writableLocation',
                               return_value=plain):
            self.assertEqual(hv_library_ui._default_collection_home(),
                             os.path.join(plain, 'HwangViewer Library'))

    def test_new_collection_from_the_study_menu_takes_the_selection(self):
        def fill(dlg):
            dlg.home = self.home
            dlg.name.setText('from menu')
            dlg.accept()
            return dlg.result()
        with mock.patch.object(_NewCollectionDialog, 'exec', fill):
            self.page.new_collection_dialog([self.lee])
        self.wait()
        rid = next(r['id'] for r in self.lib.roots() if r['name'] == 'from menu')
        self.show(rid)
        self.assertEqual(self.shown(), [self.lee])

    def test_menu_entries(self):
        a, b = self.make('a & b'), self.make('b')
        self.page.add_to_collection([self.kim], a)
        self.wait()
        self.select(self.kim)
        targets, out = self.page._collection_actions(QMenu(self.page))
        self.assertEqual([(x.text(), t) for x, t in targets.items()],
                         [('a && b', (a, '')), ('b', (b, '')), ('New collection…', None)])
        self.assertIsNone(out)                                  # a folder is shown, not a collection
        self.show(a)
        targets, out = self.page._collection_actions(QMenu(self.page))
        self.assertEqual([x.isEnabled() for x in targets], [False, True, True])
        self.assertTrue(out.isEnabled())

    # ── de-identified copies ──────────────────────────────────
    def make_anonymous(self, name='HCC', prefix='HCC', dates=hva.SHIFT):
        rid, problem = self.page.new_collection(name, self.home, (prefix, dates))
        self.assertEqual(problem, '')
        return rid

    def rows_in(self, rid):
        return sorted((r for r in self.page.model.rows if any(x == rid for x, _n in r['locations'])),
                      key=lambda r: r['patient_id'])

    def test_dialog_for_deidentified_copies(self):
        got = []
        dlg = _NewCollectionDialog(self.page._tr, self.home,
                                   lambda *a: got.append(a) or '', self.page)
        dlg.show()
        self.assertFalse(dlg.prefix.isVisible() or dlg.no_dates.isVisible())
        self.assertIn('not changed', dlg.about.text())
        dlg.name.setText('LI-RADS 증례')
        dlg.anonymous.setChecked(True)
        self.assertTrue(dlg.prefix.isVisible() and dlg.no_dates.isVisible())
        self.assertIn('Ultrasound images are shown to you', dlg.about.text())
        self.assertEqual(dlg.prefix.text(), 'LI')               # from the name ...
        dlg.name.setText('간암')
        self.assertEqual(dlg.prefix.text(), 'CASE')
        dlg.prefix.clear()
        QTest.keyClicks(dlg.prefix, 'hcc')                      # ... until one is typed
        dlg.name.setText('Liver')
        self.assertEqual(dlg.prefix.text(), 'hcc')
        self.assertIn('HCC-001', dlg.example.text())
        dlg.prefix.setText('???')
        dlg._on_prefix('???')
        self.assertFalse(dlg.ok.isEnabled())
        dlg.prefix.setText('hcc')
        dlg._on_prefix('hcc')
        dlg.no_dates.click()
        self.assertIn('SUV', dlg.about_dates.text())
        dlg.accept()
        self.assertEqual(got, [('Liver', self.home, ('HCC', hva.REMOVE), 'general')])

    def test_dropping_studies_gives_numbered_copies(self):
        rid = self.make_anonymous()
        self.page.add_to_collection([self.lee, self.kim], rid)
        self.wait()
        rows = self.rows_in(rid)
        self.assertEqual([(r['patient_name'], r['patient_id'], r['n_images']) for r in rows],
                         [('HCC-001', 'HCC-001', 5), ('HCC-002', 'HCC-002', 7)])
        self.assertEqual(self.item(rid).text(0), '[De-ID] HCC')
        self.assertTrue(any('12 new' in m for m in self.messages), self.messages)
        self.assertEqual(self.warnings, [])
        self.assertEqual([x for x in self.logged if 'HCC' in x or '김' in x], [])
        # adding them again is no news, and no second copy
        self.page.add_to_collection([self.kim], rid)
        self.wait()
        self.assertEqual(len(self.rows_in(rid)), 2)
        # not two more studies to read
        self.assertEqual(self.item_of(('quick', 'unread')).text(1), '2')
        self.assertEqual(self.item_of(('quick', 'all')).text(1), '4')

    def test_what_was_left_out_is_listed(self):
        us, _ = write_study(os.path.join(self.data, 'us'), series=[(3, 'Liver US', 2)],
                            patient_name='박민수', patient_id='P3', modality='US',
                            study_date='20260105')
        self.page.rescan()
        self.wait()
        rid = self.make_anonymous()
        self.page.add_to_collection([self.kim, us], rid)
        self.wait()
        (dlg,) = self.page.findChildren(_LeftOutDialog)
        (images,) = dlg.lists                                      # nothing was entered to go along
        item = images.topLevelItem(0)
        self.assertEqual(images.topLevelItemCount(), 1)
        self.assertEqual([item.text(c) for c in range(4)],
                         ['박민수  (P3)  2026-01-05', '3  Liver US', '2',
                          'A kind of image that usually has text in it'])
        self.assertEqual(self.warnings, [])
        self.assertTrue(any('2 left out' in x for x in self.logged), self.logged)
        dlg.accept()
        self.assertEqual([r['patient_id'] for r in self.rows_in(rid)], ['HCC-001'])

    def test_a_whole_collection_deidentified(self):
        plain = self.make('Liver')
        self.page.add_to_collection([self.kim, self.lee], plain)
        self.wait()
        seen = []

        def fill(dlg):
            seen.append((dlg.name.text(), dlg.anonymous.isChecked()))
            dlg.accept()
            return dlg.result()

        def choose(menu, _pos):
            return next(a for a in menu.actions() if a.text() == 'Make a de-identified copy…')
        with mock.patch.object(_NewCollectionDialog, 'exec', fill), \
                mock.patch.object(QMenu, 'exec', choose):
            self.page._source_menu(self.page.tree.visualItemRect(self.item(plain)).center())
        self.wait()
        self.assertEqual(seen, [('Liver de-identified', True)])
        rid = next(r['id'] for r in self.lib.roots() if r['name'] == 'Liver de-identified')
        self.assertEqual({r['patient_id'] for r in self.rows_in(rid)}, {'LIVER-001', 'LIVER-002'})
        self.assertEqual(len(self.rows_in(plain)), 2)

    def test_linking_table(self):
        rid = self.make_anonymous()
        self.page.add_to_collection([self.kim, self.lee], rid)
        self.wait()
        path = os.path.join(self.tmp, 'who.csv')
        self.assertTrue(self.page.save_linking_table(rid, path))
        with open(path, encoding='utf-8-sig', newline='') as f:
            head, *rows = list(csv.reader(f))
        self.assertEqual(head[:3], ['Number', 'Patient ID', 'Name'])
        self.assertEqual([r[:3] for r in rows], [['HCC-001', 'P1', '김영희'], ['HCC-002', 'P2', '이철수']])
        self.assertEqual(rows[0][4], date.today().isoformat())
        self.assertLess(rows[0][5], rows[0][4])
        inside = os.path.join(self.lib.root_path(rid), 'who.csv')
        self.assertFalse(self.page.save_linking_table(rid, inside))
        self.assertFalse(os.path.exists(inside))
        self.assertIn('inside', self.warnings[-1])
        self.assertFalse(self.page.save_linking_table(rid, os.path.join(self.tmp, 'no', 'x.csv')))
        self.assertNotIn(self.tmp, self.warnings[-1])
        os.chmod(path, 0o444)                                   # as good as open in Excel
        self.addCleanup(os.chmod, path, 0o644)
        self.assertFalse(self.page.save_linking_table(rid, path))
        self.assertIn('close it', self.warnings[-1])
        self.assertGreater(os.path.getsize(path), 100)

    def test_linking_table_for_excel(self):
        rid = self.make_anonymous('간암')
        self.page.add_to_collection([self.kim, self.lee], rid)
        self.wait()
        table, book = (os.path.join(self.tmp, n) for n in ('who.csv', 'who.XLSX'))
        for path in (table, book):
            self.assertTrue(self.page.save_linking_table(rid, path))
        with open(table, encoding='utf-8-sig', newline='') as f:
            self.assertEqual(cells(book), list(csv.reader(f)))

    def test_linking_table_file_name(self):
        """The kind chosen in the dialog counts, whatever the name ends in."""
        rid = self.make_anonymous()
        at = lambda n: os.path.join(self.tmp, n)                                # noqa: E731
        with open(at('there.csv'), 'w'):
            pass
        excel, table = "Excel (*.xlsx)", "CSV (*.csv)"
        for answers, saved in [
                ([(at('a.xlsx'), excel)], at('a.xlsx')), ([(at('a.csv'), table)], at('a.csv')),
                ([(at('a.xlsx'), table)], at('a.csv')), ([(at('a'), excel)], at('a.xlsx')),
                ([(at('a b.c'), table)], at('a b.c.csv')), ([(at('a.xlsx'), '')], at('a.xlsx')),
                ([('', '')], None),
                ([(at('there.xlsx'), table), (at('there.csv'), table)], at('there.csv')),
                ([(at('there.xlsx'), table), ('', '')], None)]:
            with mock.patch.object(hv_library_ui.QFileDialog, 'getSaveFileName',
                                   side_effect=answers) as ask, \
                    mock.patch.object(self.page, 'save_linking_table') as save:
                self.page.linking_table_dialog(rid)
            self.assertEqual(ask.call_count, len(answers))
            self.assertTrue(ask.call_args_list[0].args[2].endswith('.xlsx'))
            self.assertEqual([c.args for c in save.call_args_list], [(rid, saved)] if saved else [])

    def test_list_of_studies(self):
        rid, _ = self.page.new_collection('Trial', self.home, purpose='research')
        self.page.add_to_collection([self.kim, self.lee], rid)
        self.wait()
        lib = self.lib
        lib.set_fields(rid, [self.kim], {'subject': 'S-10', 'decision': 'include', 'reason': 'motion'})
        lib.set_fields(rid, [self.lee], {'subject': 'S-9', 'decision': 'exclude', 'reason': 'motion',
                                         'group': '=1+1', 'title': 'of another purpose'})
        lib.set_comment(self.kim, '- 2 cm\n@S8')
        lib.set_tags(self.kim, 'HCC, LR-4')
        lib.set_flagged([self.kim], True)
        self.page.reload()
        table, book = (os.path.join(self.tmp, n) for n in ('list.csv', 'list.xlsx'))
        for path in (table, book):
            self.assertTrue(self.page.save_list(rid, path))
            self.assertIn('names and IDs', self.messages[-1])
        head, lee, kim = cells(book)
        self.assertEqual(head, [
            'Patient', 'ID', 'Sex', 'Age', 'Date', 'Modality', 'Description', 'Accession No.', 'Series',
            'Images', 'Subject no.', 'Group', 'Timepoint', 'Inclusion', 'Reason', 'Status', '★',
            'Tags', 'Memo', 'Study UID'])
        lee, kim = dict(zip(head, lee)), dict(zip(head, kim))              # S-9 before S-10
        self.assertEqual([lee[k] for k in ('Patient', 'ID', 'Subject no.', 'Inclusion', 'Reason')],
                         ['이철수', 'P2', 'S-9', 'Excluded', 'motion'])
        self.assertEqual([kim[k] for k in ('Patient', 'Subject no.', 'Inclusion', 'Reason', '★')],
                         ['김영희', 'S-10', 'Included', '', '★'])            # the reason is not shown then
        self.assertEqual((kim['Tags'], kim['Memo'], kim['Study UID']), ('HCC, LR-4', '- 2 cm\n@S8', self.kim))
        self.assertEqual(kim['Date'], date.today().isoformat())
        row = self.page.model.rows[self.page.model.row_of(self.kim)]
        self.assertEqual((kim['Series'], kim['Images']), (row['n_series'], row['n_images']))
        self.assertEqual(kim['Age'], int(row['age']))                      # to calculate with
        # the same in the other file, but for what Excel would take for a formula
        with open(table, encoding='utf-8-sig', newline='') as f:
            rows = list(csv.reader(f))
        same = [[str(v) for v in r] for r in cells(book)]
        self.assertEqual([rows[1][11], rows[2][18]], ["'=1+1", "'- 2 cm\n@S8"])
        rows[1][11], rows[2][18] = same[1][11], same[2][18]
        self.assertEqual(rows, same)

    def test_list_of_deidentified_studies(self):
        rid, _ = self.page.new_collection('copies', self.home, ('HCC', hva.SHIFT), 'teaching')
        self.page.add_to_collection([self.kim, self.lee], rid)
        self.wait()
        uid = self.lib.linking_table(rid)[0][-1]
        self.lib.set_fields(rid, [uid], {'title': 'Liver mass', 'level': 'advanced'})
        self.page.reload()
        path = os.path.join(self.lib.root_path(rid), 'list.xlsx')            # goes with the folder
        self.assertTrue(self.page.save_list(rid, path))
        self.assertNotIn('names', self.messages[-1])
        head, one, two = cells(path)
        self.assertEqual(head[:3] + head[7:10], ['Patient', 'Sex', 'Age', 'Images', 'Title', 'History'])
        self.assertFalse({'ID', 'Accession No.', 'Subject no.'} & set(head))
        self.assertEqual((one[0], one[8], dict(zip(head, one))['Level']), ('HCC-001', 'Liver mass', 'Advanced'))
        self.assertEqual((two[0], two[8]), ('HCC-002', ''))
        self.assertNotIn('김영희', str(one))
        self.page.set_purpose(rid, 'research')
        self.assertTrue(self.page.save_list(rid, path))
        self.assertEqual(cells(path)[0][8:10], ['Group', 'Timepoint'])       # the number is the patient's
        # one with names in it does not
        plain, _ = self.page.new_collection('plain', self.home)
        self.page.add_to_collection([self.kim], plain)
        self.wait()
        inside = os.path.join(self.lib.root_path(rid), 'names.xlsx')
        self.assertFalse(self.page.save_list(plain, inside))
        self.assertFalse(os.path.exists(inside))
        self.assertIn('names', self.warnings[-1])
        self.assertTrue(self.page.save_list(plain, os.path.join(self.lib.root_path(plain), 'names.xlsx')))

    def test_list_asked_for_from_the_menu(self):
        plain = self.make('Liver')
        self.page.add_to_collection([self.kim], plain)
        self.wait()
        anon = self.make_anonymous('copies')
        self.page.add_to_collection([self.kim], anon)
        self.wait()
        path = os.path.join(self.tmp, 'OneDrive', 'x.xlsx')
        os.makedirs(os.path.dirname(path))
        for rid, asked in ((plain, 1), (anon, 0)):                     # no names, nothing to ask
            choose = lambda menu, _pos: next(                                    # noqa: E731
                a for a in menu.actions() if a.text() == 'Save list of studies…')
            no = hv_library_ui.QMessageBox.StandardButton.Cancel
            with mock.patch.object(hv_library_ui.QMenu, 'exec', choose), \
                    mock.patch.object(hvc, 'synced_folder', lambda p: 'OneDrive' in p), \
                    mock.patch.object(hv_library_ui.QFileDialog, 'getSaveFileName',
                                      return_value=(path, "Excel (*.xlsx)")) as ask, \
                    mock.patch.object(hv_library_ui.QMessageBox, 'question', return_value=no) as question:
                self.page._source_menu(self.page.tree.visualItemRect(self.item(rid)).center())
            self.assertTrue(ask.call_args.args[2].endswith(
                f"{self.page._roots[rid]['name']} studies.xlsx"))
            self.assertEqual(question.call_count, asked)
            self.assertEqual(os.path.exists(path), not asked)

    def test_cells_of_tables(self):
        for text in ('=1+1', '+82', '-a', '@x', '\tx', '- 2 cm'):
            self.assertEqual(hv_xlsx.csv_cell(text), text if text == '+82' else "'" + text)
        for value in ('', 'a=b', '-5', '-1.5', '+3,5', 'P-1', 7, -7):
            self.assertEqual(hv_xlsx.csv_cell(value), value)
        path = os.path.join(self.tmp, 'x.xlsx')
        with open(path, 'wb') as f:
            f.write(hv_xlsx.workbook([['a', 'b', 'c'], [0, '7', None], [12, 'x' * 40000, '\x01<&\n'],
                                      [12.5, -0.1, float('nan')]]))
        self.assertEqual(cells(path), [['a', 'b', 'c'], [0, '7', ''], [12, 'x' * 32767, '<&\n'], [12.5, -0.1, 'nan']])

    # ── annotations and measurements ──────────────────────────
    AREA = {'area': 100.04, 'area_unit': 'mm2', 'mean': -12.34, 'sd': 3.0, 'min': -20.0, 'max': 5.0, 'unit': 'HU'}

    def draw(self, uid, *marks):
        """Put annotations on the first image of a study, as the viewer does: (type, whatever else)"""
        sop, = self.lib._conn().execute(
            "SELECT f.sop_uid FROM file f JOIN series s ON s.id = f.series_id "
            "WHERE s.study_uid=? ORDER BY s.number, f.instance_number LIMIT 1", (uid,)).fetchone()
        points = {'key': None, 'text': [[1, 2]], 'polygon': [[1, 1], [1, 9], [9, 9]]}
        new = []
        for kind, rest in marks:
            at = points.get(kind, [[1, 1], [9, 9]])
            new.append(hvm.new(kind, uid, sop, 0, **({'points': at} if at else {}), **rest))
        self.lib.put_marks(new)
        self.page.marks_edited({uid})
        return new

    def test_the_details_say_how_many_there_are(self):
        self.select(self.kim)
        self.assertEqual(self.page.d_marks.text(), '')
        line, *_rest = self.draw(self.kim, ('measure', {'value': {'length': 5.0, 'unit': 'mm'}}), ('arrow', {}), ('key', {}))
        self.assertEqual(self.page.d_marks.text(), 'Annotations 2  ·  Key images 1')
        self.lib.put_marks([hvm.deleted(line)])
        self.page.marks_edited({self.kim, 'a study that is in no folder'})
        self.assertEqual(self.page.d_marks.text(), 'Annotations 1  ·  Key images 1')
        self.select(self.lee)
        self.assertEqual(self.page.d_marks.text(), '')
        self.select(self.kim)
        self.assertNotEqual(self.page.d_marks.text(), '')
        self.page.table.selectAll()                             # whose would they be?
        self.pump(0.12)
        self.assertEqual(self.page.d_marks.text(), '')

    def test_annotations_reach_the_folder_of_a_collection_by_themselves(self):
        rid = self.make()
        self.page.add_to_collection([self.kim], rid)
        self.wait()
        new, = self.draw(self.kim, ('arrow', {}))
        self.page._finish_sync(10)
        self.assertEqual(hvm.load(os.path.join(self.lib.root_path(rid), 'annotations', hvm.file_name(self.kim))),
                         (self.kim, [new]))

    def test_the_viewer_is_told_of_annotations_from_elsewhere(self):
        told = []
        self.page.marks_changed.connect(lambda: told.append(1))
        self.draw(self.kim, ('arrow', {}))
        self.page.reload()
        self.assertEqual(told, [])                             # its own
        other = Library(os.path.join(self.tmp, 'other.db'))
        other.put_marks([hvm.new('arrow', self.kim, '1.2', 0, points=[[1, 1], [2, 2]])])
        other.close()
        self.assertTrue(self.page.import_library(os.path.join(self.tmp, 'other.db')))
        self.assertEqual(told, [1])
        self.page.reload()
        self.assertEqual(told, [1])
        self.wait()
        self.page.wipe_all()
        self.assertEqual(told, [1, 1])

    def test_a_message_with_two_buttons_can_be_sent_away(self):
        for close in (lambda box: QTest.keyClick(box, Qt.Key.Key_Escape), lambda box: box.close()):
            self.page._tell('Done', 'Export', False, ('Open the folder', self.fail))
            box, = (b for b in self.page.findChildren(QMessageBox) if b.isVisible())
            close(box)
            self.pump(0.2)
            self.assertFalse(any(b.isVisible() for b in self.page.findChildren(QMessageBox)))

    def test_the_columns_of_what_was_left_out_fit(self):
        if not QFontDatabase.families():
            self.skipTest("no fonts (Qt's offscreen platform on Windows): every letter is a wide box")
        for lang, strings in hv_library_ui.STRINGS.items():
            row = ('AN-001', 'HONG GILDONG  2026-12-01', strings['lib_f_annotation'], 'HONG')
            dlg = _LeftOutDialog([('t', ['a'], strings['lib_an_kept_head'].split('|'), (110, 290, 110), [row], 'b')],
                                 self.page)
            table, = dlg.lists
            for c in range(3):
                need = table.fontMetrics().horizontalAdvance(row[c]) + 6
                self.assertGreaterEqual(table.columnWidth(c), need, (lang, c))
            dlg.done(0)

    def test_table_of_measurements(self):
        rid, _ = self.page.new_collection('Trial', self.home, purpose='research')
        self.page.add_to_collection([self.kim, self.lee], rid)
        self.wait()
        self.lib.set_fields(rid, [self.kim], {'subject': 'S-10', 'group': '=1+1', 'timepoint': 'baseline'})
        self.page.reload()
        length, area, _arrow = self.draw(self.kim, ('measure', {'value': {'length': 12.345, 'unit': 'mm'}}),
                                         ('polygon', {'value': self.AREA}), ('arrow', {}))
        wide, = self.draw(self.lee, ('measure', {'value': {'length': 7.0, 'unit': 'px'}}))
        table, book = (os.path.join(self.tmp, n) for n in ('m.csv', 'm.xlsx'))
        uids, seen = [self.lee, self.kim], []
        for path in (table, book):
            with mock.patch.object(self.page, '_ask_table', side_effect=lambda _t, name, names: seen.append(
                    (name, names)) or path):
                self.page.measurements_dialog(uids, rid)
            self.assertIn('3 measurements saved. The file holds patient names', self.messages[-1])
        self.assertEqual(seen, [('Trial measurements', True)] * 2)
        head, *rows = cells(book)
        self.assertEqual(head, [
            'Patient', 'ID', 'Subject no.', 'Group', 'Timepoint', 'Date', 'Description', 'Modality', 'Series no.',
            'Series', 'Image no.', 'Frame', 'Measured with', 'Length (mm)', 'Length (px)', 'Angle (°)',
            'Area (mm²)', 'Area (px²)', 'Mean', 'SD', 'Min', 'Max', 'Unit', 'Study UID', 'SOP Instance UID'])
        rows = {(r['Patient'], r['Measured with']): r for r in (dict(zip(head, r)) for r in rows)}
        self.assertEqual(len(rows), 3)
        a, b, c = rows['김영희', 'Distance'], rows['김영희', 'Polygon'], rows['이철수', 'Distance']
        self.assertEqual([a[k] for k in ('ID', 'Subject no.', 'Group', 'Date', 'Modality', 'Series no.', 'Series',
                                         'Image no.', 'Frame', 'Length (mm)', 'Length (px)', 'Mean', 'Study UID')],
                         ['P1', 'S-10', '=1+1', date.today().isoformat(), 'MR', 2, 'T2', 1, '', 12.3, '', '', self.kim])
        self.assertEqual([b[k] for k in ('Length (mm)', 'Area (mm²)', 'Area (px²)', 'Mean', 'SD', 'Min', 'Max', 'Unit')],
                         ['', 100.0, '', -12.3, 3.0, -20.0, 5.0, 'HU'])
        self.assertEqual((b['SOP Instance UID'], c['Length (px)'], c['Length (mm)'], c['Subject no.']),
                         (area['image'], 7.0, '', ''))
        with open(table, encoding='utf-8-sig', newline='') as f:
            lines = {(r['Patient'], r['Measured with']): r for r in csv.DictReader(f)}
        self.assertEqual(lines['김영희', 'Polygon']['Mean'], '-12.3')
        self.assertEqual(lines['김영희', 'Distance']['Group'], "'=1+1")
        # of a study in the list, without the entries of a collection
        with mock.patch.object(self.page, '_ask_table', side_effect=lambda _t, name, names: seen.append(
                (name, names)) or book):
            self.page.measurements_dialog([self.lee])
        self.assertEqual((seen[-1], len(cells(book)), len(cells(book)[0])), (('measurements', True), 2, 22))

    def test_table_of_measurements_on_deidentified_copies(self):
        self.draw(self.kim, ('polygon', {'value': self.AREA}))
        rid, _ = self.page.new_collection('copies', self.home, ('HCC', hva.SHIFT), 'research')
        self.page.add_to_collection([self.kim], rid)
        self.wait()
        self.assertIn('with 1 annotations and key image marks', self.messages[-1])
        row, = self.rows_in(rid)
        self.assertEqual(row['marks'], (1, 1, 0))
        path = os.path.join(self.lib.root_path(rid), 'm.xlsx')               # goes with the folder
        with mock.patch.object(self.page, '_ask_table', side_effect=lambda _t, _n, names: names or path):
            self.page.measurements_dialog([row['study_uid']], rid)
        self.assertNotIn('names', self.messages[-1])
        head, one = cells(path)
        self.assertFalse({'ID', 'Subject no.'} & set(head))
        self.assertEqual((one[0], dict(zip(head, one))['Area (mm²)']), ('HCC-001', 100.0))
        for secret in ('김영희', 'P1', self.kim, date.today().isoformat()):
            self.assertNotIn(secret, str(one))
        # what names people is not saved in there
        rows = [(self.page.model.rows[self.page.model.row_of(self.kim)], mark, where)
                for mark, where in self.lib.measurements(self.kim)]
        inside = os.path.join(self.lib.root_path(rid), 'names.xlsx')
        self.assertFalse(self.page.save_measurements(inside, rows))
        self.assertFalse(os.path.exists(inside))

    def test_the_table_of_deidentified_copies_has_nothing_from_elsewhere(self):
        """A file in another folder can have the UID of the copy's study, and a name in it: one that
        went to a PACS and was given a name there."""
        rid, _ = self.page.new_collection('copies', self.home, ('HCC', hva.SHIFT))
        self.page.add_to_collection([self.kim], rid)
        self.wait()
        row, = self.rows_in(rid)
        uid, (copy, *_rest) = row['study_uid'], self.lib.study_files(row['study_uid'], rid)
        copied = str(pydicom.dcmread(copy).SOPInstanceUID)
        folder, away = os.path.join(self.tmp, 'pacs'), os.path.join(self.tmp, 'away')
        for n, sop in enumerate((generate_uid(), copied)):
            write_file(os.path.join(folder, f'{n}.dcm'), study_uid=uid, series_uid=generate_uid(), sop_uid=sop,
                       patient_id='RAW999', patient_name='PRIVATE^SYNTH', series_description='PRIVATE SERIES')
        elsewhere = str(pydicom.dcmread(os.path.join(folder, '0.dcm')).SOPInstanceUID)
        other = self.lib.add_root(folder)[0]
        for k in (other, rid):
            self.lib.scan_root(k)
        self.lib.sync_collection(rid)
        self.page.reload()

        def saved(save=lambda: self.page.measurements_dialog([uid], rid)):
            """What the menu of the collection saves: (its rows, what the user is told)"""
            out = []
            for name in ('m.csv', 'm.xlsx'):
                path, told = os.path.join(self.lib.root_path(rid), name), []            # goes with the folder
                with mock.patch.object(self.page, '_ask_table', return_value=path), \
                        mock.patch.object(self.page, '_tell', lambda text, *_a: told.append(text)):
                    save()
                if os.path.exists(path):
                    head, *rows = cells(path) if name.endswith('x') else csv.reader(open(path, encoding='utf-8-sig'))
                    self.assertNotIn('PRIVATE', str(rows))
                    self.assertNotIn('RAW999', str(rows))
                    self.assertEqual(len(rows), self.messages[-1].startswith('1 '))
                    os.remove(path)
                    rows = [(r[0], r[-1]) for r in rows]
                else:
                    rows = None
                out.append((rows, told))
            self.assertEqual(*out)
            return out[0]

        def left(n):
            return [self.page._tr('lib_ms_elsewhere').format(n=n)]
        value = {'value': {'length': 7.0, 'unit': 'mm'}}
        there = hvm.new('measure', uid, elsewhere, 0, points=[[1, 1], [2, 2]], **value)
        self.lib.put_marks([there])
        self.page.reload()
        self.assertEqual(saved(), (None, left(1)))                  # nothing to save
        good = next(str(ds.SOPInstanceUID) for ds in map(pydicom.dcmread, _rest) if str(ds.SOPInstanceUID) != copied)
        self.lib.put_marks([hvm.new('measure', uid, good, 0, points=[[1, 1], [2, 2]], **value)])
        self.page.reload()
        self.assertEqual(saved(), ([('HCC-001', good)], left(1)))
        self.lib.put_marks([hvm.new('measure', uid, copied, 0, points=[[1, 1], [2, 2]], **value)])
        self.assertEqual(saved(), ([('HCC-001', good)], left(2)))   # that one may be of the other file
        # the viewer does not take what is open for what is in the collection
        opened, own = pydicom.dcmread(os.path.join(folder, '1.dcm')), next(
            ds for ds in map(pydicom.dcmread, _rest) if ds.SOPInstanceUID == good)

        def of(*headers, only=None, source=f'study:{uid}@{rid}'):
            return saved(lambda: self.page.measured_dialog(source, [
                (m, [*headers]) for m in self.lib.marks_of(uid) if only in (None, m['image'])]))
        self.assertEqual(of(own), ([('HCC-001', good)], left(2)))
        self.assertEqual(of(own, only=good), ([('HCC-001', good)], []))         # of what is open there, and no more
        self.assertEqual(of(own, only=copied), (None, left(1)))
        self.assertEqual(of(opened), (None, left(3)))
        self.assertEqual(of(own, opened, only=good), (None, left(1)))
        own.StudyDescription += ' as it was'                        # the file is another by now
        self.assertEqual(of(own, only=good), (None, left(1)))
        self.assertEqual(of(only='9.9'), (None, [self.page._tr('lib_ms_none')]))
        own = pydicom.dcmread(next(path for path in _rest if pydicom.dcmread(path).SOPInstanceUID == good))
        with mock.patch.object(self.page, '_measured_dialog') as dialog:        # a folder's own is with names, and has all
            self.page.measurements_dialog([uid], other)
        (rows, _rid), _ = dialog.call_args
        self.assertEqual(sorted(where['patient'] for _study, _mark, where in rows if where['patient'][0]),
                         [('HCC-001', 'HCC-001'), ('PRIVATE SYNTH', 'RAW999')])
        self.assertEqual(len(rows), 3)
        os.rename(folder, away)
        self.lib.refresh_online()
        self.assertEqual(saved(), ([('HCC-001', good)], left(2)))
        self.lib.remove_root(other)
        self.page.reload()
        self.lib.put_marks([hvm.deleted(m) for m in self.lib.marks_of(uid) if m['image'] == copied])
        self.assertEqual(saved(), ([('HCC-001', good)], left(1)))
        self.lib.put_marks([hvm.deleted(there)])
        self.assertEqual(saved(), ([('HCC-001', good)], []))
        self.lib.remove_root(rid)                                   # still open in the viewer
        self.page.reload()
        self.assertEqual(self.page.model.row_of(uid), -1)
        with mock.patch.object(self.page, '_measured_dialog') as dialog:
            self.page.measured_dialog(f'study:{uid}@{rid}', [(m, [own]) for m in self.lib.marks_of(uid)])
        ((_study, _mark, where),), _rid = dialog.call_args[0]
        self.assertIsNone(where)

    def test_measurements_from_the_menus(self):
        rid = self.make()
        self.page.add_to_collection([self.kim, self.lee], rid)
        self.wait()
        self.draw(self.kim, ('measure', {'value': {'length': 5.0, 'unit': 'mm'}}))
        self.draw(self.lee, ('arrow', {}))
        seen = []

        def choose(menu, _pos):
            action = next(a for a in menu.actions() if a.text() == 'Save measurements…')
            seen.append(action.isEnabled())
            return action
        table = self.page.table
        with mock.patch.object(hv_library_ui.QMenu, 'exec', choose), \
                mock.patch.object(self.page, 'measurements_dialog') as ask:
            for uid in (self.kim, self.lee):
                self.select(uid)
                self.page._study_menu(table.visualRect(table.currentIndex()).center())
            self.page._source_menu(self.page.tree.visualItemRect(self.item(rid)).center())
            self.page._source_menu(self.page.tree.visualItemRect(self.item(self.src)).center())
        self.assertEqual(seen, [True, False, True, True])
        self.assertEqual([c.args for c in ask.call_args_list][:2], [([self.kim], None), ([self.lee], None)])
        self.assertEqual([(sorted(c.args[0]), c.args[1]) for c in ask.call_args_list][2:],
                         [(sorted([self.kim, self.lee]), rid), (sorted([self.kim, self.lee]), self.src)])

    def test_both_rounds_of_a_copy_count(self):
        res = {'new': 1, 'old': 0, 'failed': 0, 'carried': 1, 'marks': 2, 'skipped': [], 'held_back': [], 'error': ''}
        self.assertEqual(self.page._together(res, res)['marks'], 4)
        self.assertEqual(self.page._together({**res, 'unsure': [1]}, {**res, 'unsure': [2]})['unsure'], [1, 2])

    def test_a_study_with_a_file_that_cannot_be_read_is_listed(self):
        """The images that are left go in when it is off the list, and the texts when it is there again."""
        self.draw(self.kim, ('text', {'text': '김영희 님'}), ('text', {'text': 'S7'}))
        rid, path = self.make_anonymous(), self.lib.study_files(self.kim, self.src)[2]
        os.rename(path, path + '.x')
        with mock.patch.object(hv_library, '_READ_AGAIN', ()):
            self.page.add_to_collection([self.kim, self.lee], rid)
            self.wait()
        dlg, = self.page.findChildren(_LeftOutDialog)
        left, = dlg.lists
        rows = [left.topLevelItem(k) for k in range(left.topLevelItemCount())]
        self.assertEqual({(r.text(0).startswith('김영희'), r.text(3)) for r in rows},
                         {(True, self.page._tr('lib_an_r_unread'))})
        self.assertEqual(sum(int(r.text(2)) for r in rows), 7)
        self.assertEqual([r['n_images'] for r in self.rows_in(rid)], [5])
        self.assertIn(self.page._tr('lib_an_unread'), [x.text() for x in dlg.findChildren(QLabel)])
        dlg.accept()
        self.assertEqual(len(self.lib.study_files(self.kim, self.src)), 7)      # it may have the only name
        self.page.rescan()
        self.wait()
        self.page.add_to_collection([self.kim], rid)
        self.wait()
        self.assertEqual([r['n_images'] for r in self.rows_in(rid)], [5, 6])

        def told():
            dlg, = (x for x in self.page.findChildren(_LeftOutDialog) if x.isVisible())
            texts = [x.text() for x in dlg.findChildren(QLabel)]
            words = [dlg.lists[0].topLevelItem(k).text(3) for k in range(dlg.lists[0].topLevelItemCount())]
            dlg.accept()
            uid = next(r['study_uid'] for r in self.rows_in(rid) if r['n_images'] > 5)
            return words, self.page._tr('lib_an_unread') in texts, [m['text'] for m in self.lib.marks_of(uid)]
        self.assertEqual(told(), ([self.page._tr('lib_an_kept_unread')], True, []))
        os.rename(path + '.x', path)
        self.page.rescan()
        self.wait()
        self.page.add_to_collection([self.kim], rid)
        self.wait()
        self.assertEqual(told(), (['김영희'], False, ['S7']))
        self.assertEqual([r['n_images'] for r in self.rows_in(rid)], [5, 7])
        self.assertEqual(self.warnings, [])

    def test_texts_on_images_that_stay_behind_are_listed(self):
        self.draw(self.kim, ('text', {'text': '김영희 님'}), ('text', {'text': 'S7'}), ('key', {}))
        rid = self.make_anonymous()
        self.page.add_to_collection([self.kim, self.lee], rid)
        self.wait()
        dlg, = self.page.findChildren(_LeftOutDialog)
        kept, = dlg.lists
        item = kept.topLevelItem(0)
        self.assertEqual((kept.topLevelItemCount(), item.text(0), item.text(2)), (1, 'HCC-001', 'Text on an image'))
        self.assertIn('김영희', item.text(1))
        self.assertTrue(any('2 annotations, 1 fields held back' in x for x in self.logged), self.logged)
        self.assertFalse([x for x in self.logged if '김' in x])
        dlg.accept()

    def test_annotations_that_may_be_on_another_file_are_listed(self):
        self.draw(self.kim, ('measure', {}), ('key', {}))
        self.draw(self.lee, ('measure', {}))
        other = os.path.join(self.tmp, 'other')
        for i, path in enumerate(self.lib.study_files(self.kim, self.src)):
            ds = pydicom.dcmread(path)
            ds.PixelData = bytes(len(ds.PixelData))
            os.makedirs(other, exist_ok=True)
            ds.save_as(os.path.join(other, f'{i}.dcm'))
        self.lib.scan_root(self.lib.add_root(other)[0])
        self.page.reload()
        rid = self.make_anonymous()
        self.page.add_to_collection([self.kim, self.lee], rid, self.src)
        self.wait()
        dlg, = self.page.findChildren(_LeftOutDialog)
        table, = dlg.lists
        item = table.topLevelItem(0)
        self.assertEqual((table.topLevelItemCount(), item.text(0), item.text(2)), (1, 'HCC-001', '2'))
        self.assertIn('김영희', item.text(1))
        said = [w.text() for w in dlg.findChildren(hv_library_ui.QLabel)]
        self.assertTrue(any(t.startswith("2 annotation(s)") and "'HCC'" in t for t in said), said)
        self.assertTrue(any('1 annotations, 2 annotations left behind' in x for x in self.logged), self.logged)
        self.assertFalse([x for x in self.logged if '김' in x])
        dlg.accept()

    def test_nothing_is_added_without_the_linking_table(self):
        rid = self.make_anonymous()
        folder = self.lib.root_path(rid)
        self.page.add_to_collection([self.kim], rid)
        self.wait()
        conn = self.lib._conn()
        with conn:                                   # as in another library
            conn.execute("DELETE FROM anon_set")
            conn.execute("DELETE FROM anon_study")
        before = self.on_disk(folder)
        self.page.add_to_collection([self.lee], rid)
        self.wait()
        self.assertIn('another library', self.warnings[-1])
        self.assertEqual(self.on_disk(folder), before)

    def on_disk(self, folder):
        return sorted(n for _d, _s, names in os.walk(folder) for n in names if n.endswith('.dcm'))

    def test_last_copy_warning_looks_at_the_original(self):
        rid = self.make_anonymous()
        self.page.add_to_collection([self.kim, self.lee], rid)
        self.wait()
        uids = [r['study_uid'] for r in self.rows_in(rid)]
        self.assertEqual(self.page._only_here(rid, uids), 0)
        shutil.rmtree(os.path.join(self.data, 'kim'))
        self.assertEqual(self.page._only_here(rid, uids), 1)
        self.assertTrue(self.page.take_out(rid, uids[:1]))
        self.assertEqual([r['patient_id'] for r in self.rows_in(rid)], ['HCC-002'])
        self.assertEqual(len(self.trashed), 1)

    # ── drag and drop ─────────────────────────────────────────
    def drag(self, mime, pos, kind):
        args = (Qt.DropAction.CopyAction | Qt.DropAction.MoveAction, mime,
                Qt.MouseButton.LeftButton, Qt.KeyboardModifier.NoModifier)
        ev = kind(QPointF(pos) if kind is QDropEvent else pos, *args)
        ev.ignore()
        {QDragEnterEvent: self.page.tree.dragEnterEvent, QDragMoveEvent: self.page.tree.dragMoveEvent,
         QDropEvent: self.page.tree.dropEvent}[kind](ev)
        return ev

    def test_studies_are_dropped_on_a_collection(self):
        rid = self.make()
        table, tree = self.page.table, self.page.tree
        table.selectAll()
        mime = self.page.proxy.mimeData(table.selectionModel().selectedIndexes())
        on_it = tree.visualItemRect(self.item(rid)).center()
        on_folder = tree.visualItemRect(self.item(self.src)).center()

        self.assertTrue(self.drag(mime, on_it, QDragEnterEvent).isAccepted())
        self.assertFalse(self.drag(mime, on_folder, QDragMoveEvent).isAccepted())
        self.assertFalse(self.drag(mime, on_folder, QDropEvent).isAccepted())
        self.assertTrue(self.drag(mime, on_it, QDragMoveEvent).isAccepted())
        self.assertEqual(tree._target, (rid, ''))
        self.page.reload()                                      # a scan rebuilds the tree meanwhile
        tree.grab()                                             # ...and it is drawn
        self.assertEqual(self.drag(mime, on_it, QDropEvent).dropAction(), Qt.DropAction.CopyAction)
        self.assertIsNone(tree._target)
        self.assertFalse(self.page.copier.busy())               # it may have to ask: not while Explorer waits
        self.wait()
        self.show(rid)
        self.assertEqual(self.shown(), [self.kim, self.lee])

        # Nobody has to hit the line: the heading counts as the first one, a
        # few lines below as the last.  Farther down is a place to let go.
        last = self.make('Pancreas')
        self.pump(0.05)
        first, line = tree.visualItemRect(self.item(rid)), tree.visualItemRect(self.item(last))
        self.assertLess(line.bottom() + 5 * line.height(), tree.viewport().height())
        for y, expected in ((first.top() - 3, rid), (first.top() - first.height() + 1, rid),
                            (first.top() - first.height() - 3, None),            # the folder above
                            (first.top() + 1, rid), (first.bottom() - 1, rid), (line.top() + 1, last),
                            (line.bottom() + 1, last), (line.bottom() + 3 * line.height(), last),
                            (line.bottom() + 3 * line.height() + 2, None), (tree.viewport().height() - 2, None)):
            for x in (1, tree.viewport().width() - 2):
                ev = self.drag(mime, QPoint(x, y), QDragMoveEvent)
                self.assertEqual((tree._target, ev.isAccepted()),
                                 ((expected, '') if expected else None, expected is not None), y)
        asked = []
        tree.studies_dropped.disconnect()
        tree.studies_dropped.connect(lambda uids, *to: asked.append((len(uids), *to)))
        self.drag(mime, QPoint(30, line.bottom() + 40), QDropEvent)
        self.assertEqual(asked, [(2, last, '')])

        # Folders from Explorer still belong to the page.
        files = QMimeData()
        files.setUrls([QUrl.fromLocalFile(self.data)])
        self.assertFalse(self.drag(files, on_it, QDragEnterEvent).isAccepted())

    def test_what_is_dragged_does_not_hide_where_it_goes(self):
        table, made = self.page.table, []

        class Drag(hv_library_ui.QDrag):
            def exec(self, *actions):
                made.append((self.mimeData().data(hv_library_ui._STUDIES_MIME).data().decode().split('\n'),
                             self.pixmap(), self.hotSpot(), actions))
                return Qt.DropAction.IgnoreAction
        with mock.patch.object(hv_library_ui, 'QDrag', Drag):
            table.clearSelection()
            table.startDrag(Qt.DropAction.CopyAction)                   # nothing to drag
            self.assertEqual(made, [])
            table.selectAll()
            table.startDrag(Qt.DropAction.CopyAction)
        self.assertEqual(len(table.chosen()), 2)
        (uids, picture, spot, actions), = made
        self.assertEqual((sorted(uids), actions), (sorted([self.kim, self.lee]), (Qt.DropAction.CopyAction,)))
        r, image = picture.devicePixelRatio(), picture.toImage()
        self.assertLess((picture.width() / r, picture.height() / r), (200, 60))
        # Nothing of it at the mouse, above or to the left, where the line and its frame are.
        clear = [image.pixelColor(int((spot.x() + x) * r), int((spot.y() + y) * r)).alpha()
                 for x in range(0, 60, 3) for y in range(0, 15, 3)]
        self.assertEqual(set(clear), {0})
        self.assertEqual(image.pixelColor(int(26 * r), int(22 * r)).name(), '#004a8f')
        with mock.patch.object(table, '_tr', lambda key: {'lib_dragged': '{n}' * 9}[key]):
            self.assertGreater(table._label(1000).width(), table._label(1).width())

    # ── what the user enters ──────────────────────────────────
    def test_entries_reach_the_collection_and_its_name_follows(self):
        rid = self.make()
        self.page.add_to_collection([self.kim], rid)
        self.wait()
        self.select(self.kim)
        self.page._sync_timer.setInterval(50)
        QTest.keyClicks(self.page.memo, 'S8 HCC')
        self.page._flush_edits()
        self.page._on_star_clicked(True)
        self.pump(0.4)
        entry = self.manifest(rid)['studies'][self.kim]
        self.assertEqual((entry['memo'], entry['flagged']), ('S8 HCC', True))

        # Still pending when the window closes: written then.
        self.page._sync_timer.setInterval(60000)
        self.page._on_status_clicked(2)
        self.assertNotEqual(self.manifest(rid)['studies'][self.kim]['status'], 'done')
        self.page.shutdown()
        self.assertEqual(self.manifest(rid)['studies'][self.kim]['status'], 'done')

    # ── taking out and deleting ───────────────────────────────
    def test_take_out_sends_only_the_copies_to_the_bin(self):
        rid = self.make()
        self.page.add_to_collection([self.kim, self.lee], rid)
        self.wait()
        self.show(rid)
        folder = self.lib.root_path(rid)
        copies = os.path.dirname(self.lib.study_files(self.kim, rid)[0])
        leaving = []
        self.page.copies_leaving.connect(
            lambda keys, _reading: leaving.append((keys, os.path.isdir(copies))))
        self.assertTrue(self.page.take_out(rid, [self.kim]))
        self.assertEqual(leaving, [([f'study:{self.kim}@{rid}'], True)])     # told before they go
        self.assertEqual(self.shown(), [self.lee])
        self.assertEqual(len(self.trashed), 1)
        self.assertTrue(self.trashed[0].startswith(folder + os.sep))
        self.assertEqual(len(os.listdir(folder)), 2)            # the other study, collection.json
        self.assertTrue(os.path.isfile(os.path.join(self.data, 'kim', 'S002', 'IM0001.dcm')))
        self.wait()
        self.assertEqual(self.shown(), [self.lee])

        self.page._trash = lambda path: False                   # a drive without a recycle bin
        self.assertFalse(self.page.take_out(rid, [self.lee]))
        self.assertEqual(len(self.warnings), 1)
        self.wait()
        self.assertEqual(self.shown(), [self.lee])              # nothing lost, still listed

    def test_thumbnails_being_read_are_waited_for(self):
        big, _ = write_study(os.path.join(self.data, 'big'), patient_name='박민수',
                             series=[(n, f'S{n}', 1) for n in range(1, 7)])
        self.page.rescan([self.src])
        self.wait()
        rid = self.make()
        self.page.add_to_collection([big, self.lee], rid)
        self.wait()
        self.show(rid)
        reading, read, tries = [], [], []

        def slow_thumbnail(path):
            read.append(path)
            reading.append(path)
            time.sleep(0.4)
            reading.remove(path)

        def trash(path):                        # Windows does not move an open file
            tries.append(path)
            return not any(p.startswith(path + os.sep) for p in reading) and self.trash(path)
        self.page._trash = trash
        with mock.patch.object(hv_library_ui, '_thumbnail', slow_thumbnail):
            for moved_on in (False, True):      # still selected; another one selected since
                shutil.rmtree(os.path.join(self.tmp, 'thumbs'), ignore_errors=True)
                del read[:], tries[:]
                self.select(big)
                while not reading:
                    self.pump(0.02)
                if moved_on:
                    self.select(self.lee)
                    self.page._show_current()
                folder = os.path.dirname(os.path.dirname(reading[0]))
                self.assertTrue(self.page.take_out(rid, [big]))
                self.assertEqual((tries, self.warnings), ([folder], []))
                # Two at a time: the other series were not read first.
                self.assertLessEqual(len([p for p in read if p.startswith(folder)]), 2)
                self.assertIsNone(QApplication.overrideCursor())
                self.page.add_to_collection([big], rid)
                self.wait()
                while reading:
                    self.pump(0.02)

    def test_reads_in_the_viewer_are_waited_for_but_not_for_ever(self):
        rid = self.make()
        self.page.add_to_collection([self.kim, self.lee], rid)
        self.wait()
        futures = [Future(), Future()]
        for fut in futures:
            fut.set_running_or_notify_cancel()
        self.page.copies_leaving.connect(lambda _keys, reading: reading.append(futures[0]))
        done = []
        self.page._trash = lambda path: done.append(futures[0].done()) or self.trash(path)
        timer = threading.Timer(0.3, futures[0].set_result, [None])
        timer.start()
        self.addCleanup(stop_timer, timer)
        self.assertTrue(self.page.take_out(rid, [self.kim]))
        self.assertEqual(done, [True])
        futures[0] = futures[1]                 # one that hangs
        start = time.time()
        with mock.patch.object(hv_library_ui, '_READ_WAIT', 0.1):
            self.assertTrue(self.page.delete_collection(rid))
        self.assertLess(time.time() - start, 4)
        futures[1].set_result(None)

    def test_a_refused_move_is_tried_again_but_not_for_every_study(self):
        rid = self.make()
        self.page.add_to_collection([self.kim, self.lee], rid)
        self.wait()
        tries = []

        def busy_twice(path):
            tries.append(path)
            return len(tries) > 2 and self.trash(path)
        with mock.patch.object(hv_library_ui, '_BIN_WAITS', (0.01, 0.01, 0.01)):
            self.page._trash = busy_twice                       # held by another program
            self.assertTrue(self.page.take_out(rid, [self.kim]))
            self.assertEqual((len(tries), self.warnings), (3, []))

            self.page.add_to_collection([self.kim], rid)
            self.wait()
            del tries[:]
            self.page._trash = lambda path: tries.append(path)  # a drive without a recycle bin
            self.assertFalse(self.page.take_out(rid, [self.kim, self.lee]))
            self.assertEqual(len(tries), 2 + 3)
            self.assertEqual(len(set(tries)), 2)
            self.assertEqual(len(self.warnings), 1)

    def test_confirmation_says_when_it_is_the_last_copy(self):
        rid = self.make()
        self.page.add_to_collection([self.kim], rid)
        self.wait()
        asked = []
        with mock.patch.object(QMessageBox, 'question', side_effect=lambda *a: (
                asked.append(a[2]), QMessageBox.StandardButton.Cancel)[1]):
            self.page.take_out_dialog(rid, [self.kim])
            os.rename(os.path.join(self.data, 'kim'), os.path.join(self.tmp, 'gone'))
            self.page.take_out_dialog(rid, [self.kim])          # deleted, not scanned since
            os.rename(os.path.join(self.tmp, 'gone'), os.path.join(self.data, 'kim'))
            self.page.remove_folder(self.src)
            self.page.take_out_dialog(rid, [self.kim])
        self.assertEqual(['last copy' in a for a in asked if 'Take' in a or 'collection' in a],
                         [False, True, True])
        self.assertEqual(self.trashed, [])                      # cancelled

    def test_delete_and_unlist(self):
        a, b = self.make('a'), self.make('b')
        for rid in (a, b):
            self.page.add_to_collection([self.kim], rid)
        self.wait()
        path_a, path_b = self.lib.root_path(a), self.lib.root_path(b)
        self.assertTrue(self.page.delete_collection(a))
        self.assertEqual(self.trashed, [path_a])
        self.assertFalse(self.page.delete_collection(self.src))  # a registered folder: never
        self.page._trash = lambda path: False
        self.assertFalse(self.page.delete_collection(b))
        self.assertIn(b, self.page._roots)
        self.wait()
        self.page.remove_folder(b)                               # off the list, still on disk
        self.assertTrue(os.path.isfile(os.path.join(path_b, 'collection.json')))
        self.assertEqual([r['id'] for r in self.lib.roots()], [self.src])

        # Dropping the folder that holds the collections brings them back.
        self.page.add_folders([self.home])
        self.wait()
        self.assertEqual([(r['name'], r['kind']) for r in self.lib.roots()],
                         [('b', 'collection'), ('reading', 'folder')])
        self.assertEqual(len(self.page.model.rows[self.page.model.row_of(self.kim)]['locations']), 2)

    # ── after a library of v4.9.0 ─────────────────────────────
    def test_mixed_up_files_are_read_again_before_anything_is_done_with_them(self):
        """Of two patients with the same UIDs it listed one, with the files of
        both.  Until the scan has read them, nothing may be copied, written or
        taken away under that name."""
        twins, names = self.twins(), ('ONE', 'TWO')
        both = self.make('Both')
        self.page.add_to_collection(twins, both)
        self.wait()
        for uid in twins:
            path = self.lib.study_files(uid, self.src)[0]
            self.lib.put_marks([hvm.new('measure', uid, str(pydicom.dcmread(path).SOPInstanceUID), 0,
                                        points=[[1, 1], [9, 9]], value={'length': 9.05, 'unit': 'mm'})])
        menu, got = {}, []

        def choose(m, _pos):
            action = next(a for a in m.actions() if a.text() == menu['text'])
            return action if action.isEnabled() else None

        def fill(dlg):
            dlg.accept()
            return dlg.result()

        def exported(dlg):
            got.append(sorted((p['who'][0], n) for p, n in (
                (p, sum(len(s['files']) for s in p['series'])) for p in dlg._plans)))
            return 0

        def from_menu(rid, text):
            menu['text'] = text
            with mock.patch.object(QMenu, 'exec', choose), mock.patch.object(_NewCollectionDialog, 'exec', fill), \
                    mock.patch.object(hv_library_ui._ExportDialog, 'exec', exported):
                self.page._source_menu(self.page.tree.visualItemRect(self.item(rid)).center())
            self.wait()

        def begin():
            self.earlier()
            (listed,) = {r['study_uid'] for r in self.page.model.rows} & set(twins)
            self.assertEqual(self.item(both).text(1), '1')
            got.clear()
            return listed

        with self.subTest('copied'):
            listed = begin()
            mine = self.make('Mine')
            self.page.add_to_collection([listed], mine)
            self.wait()
            self.assertEqual(self.who(listed, mine), [names[twins.index(listed)]] * 3)
            self.assertEqual([r['study_uid'] for r in self.rows_in(mine)], [listed])
        with self.subTest('de-identified'):
            begin()
            from_menu(both, 'Make a de-identified copy…')
            rid = next(r['id'] for r in self.lib.roots() if r['name'] == 'Both de-identified')
            self.assertEqual([(r['patient_id'], r['n_images']) for r in self.rows_in(rid)],
                             [('BOTH-001', 3), ('BOTH-002', 3)])
        with self.subTest('exported'):
            begin()
            from_menu(both, 'Export studies…')
            self.assertEqual(got, [[('ONE', 3), ('TWO', 3)]])
        with self.subTest('exported from the list'):
            listed = begin()
            with mock.patch.object(hv_library_ui._ExportDialog, 'exec', exported):
                self.page.export_studies_dialog([listed])
            self.assertEqual(got, [[(names[twins.index(listed)], 3)]])
            self.assertEqual(self.lib.unread([listed]), {})
        with self.subTest('listed in a table'):
            begin()
            with mock.patch.object(self.page, 'save_list', lambda rid, _path: got.append(
                    [row[0] for row in self.page._list_of(rid)[1:]])), \
                    mock.patch.object(self.page, '_ask_table', return_value='x'):
                from_menu(both, 'Save list of studies…')
            self.assertEqual(got, [['ONE', 'TWO']])
        with self.subTest('measurements'), mock.patch.object(
                LibraryPage, '_measured_dialog', lambda _page, rows, _rid: got.append(
                    sorted(study['patient_name'] for study, *_ in rows))):
            begin()
            from_menu(both, 'Save measurements…')
            self.assertEqual(got, [['ONE', 'TWO']])
            listed = begin()
            self.page.measurements_dialog([listed])
            self.assertEqual(got, [[names[twins.index(listed)]]])
            self.assertEqual(self.lib.unread([listed]), {})
        with self.subTest('taken out'):
            listed = begin()
            with mock.patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton.Yes):
                self.page.take_out_dialog(both, [listed])
            self.wait()
            k = twins.index(listed)
            self.assertEqual([self.who(uid, both) for uid in twins],
                             [[] if i == k else [names[i]] * 3 for i in (0, 1)])
        self.assertEqual(self.warnings, [])
        with self.subTest('deleted'):                   # is anything in it the last copy?
            self.page.remove_folder(mine)
            self.page.add_to_collection([listed], both)
            self.wait()
            shutil.rmtree(os.path.join(self.data, 'twins', str(2 - k)))
            self.page.rescan()
            self.wait()
            begin()
            with mock.patch.object(QMessageBox, 'exec', lambda box: got.append(box.text())):
                self.page.delete_collection_dialog(both)
            self.assertIn("'Both' (2 studies)", got[0])
            self.assertIn('1 of them are in no other folder', got[0])

    def test_a_series_listed_under_another_patient_is_not_left_behind(self):
        """v4.9.0 listed a series that two patients' files share under one of
        them.  The other has series of their own and looks complete, so what is
        copied or written has to be looked for in the whole folder first."""
        twins = write_twins(os.path.join(self.data, 'twins', '1'), os.path.join(self.data, 'twins', '2'))[:2]
        for k, name in enumerate(('ONE', 'TWO')):
            write_study(os.path.join(self.data, 'twins', str(k + 1), 'own'), study_uid=twins[k],
                        series=[(7, 'Own', 2)], patient_name=name, patient_id=str(k + 1))
        self.page.rescan()
        self.wait()
        got = []

        def begin():
            self.earlier()
            rows = {r['study_uid']: r['n_images'] for r in self.page.model.rows if r['study_uid'] in twins}
            self.assertEqual(sorted(rows.values()), [2, 8])
            got.clear()
            return min(rows, key=rows.get)

        def exported(dlg):
            got.append([sum(len(s['files']) for s in p['series']) for p in dlg._plans])
            return 0
        with self.subTest('copied'):
            lacking, rid = begin(), self.make()
            self.page.add_to_collection([lacking], rid)
            self.wait()
            self.assertEqual(self.who(lacking, rid), [('ONE', 'TWO')[twins.index(lacking)]] * 5)
        with self.subTest('de-identified'):
            lacking, rid = begin(), self.make_anonymous('Without names')
            self.page.add_to_collection([lacking], rid)
            self.wait()
            self.assertEqual([r['n_images'] for r in self.rows_in(rid)], [5])
        with self.subTest('exported'), mock.patch.object(hv_library_ui._ExportDialog, 'exec', exported):
            lacking = begin()
            self.page.export_studies_dialog([lacking], self.src)
            self.assertEqual(got, [[5]])
        with self.subTest('measurements'), mock.patch.object(
                LibraryPage, '_measured_dialog', lambda _page, rows, _rid: got.append([r[0]['n_images'] for r in rows])):
            lacking = begin()
            path = next(p for p in self.lib.study_files(lacking, self.src))
            self.lib.put_marks([hvm.new('measure', lacking, str(pydicom.dcmread(path).SOPInstanceUID), 0,
                                        points=[[1, 1], [9, 9]], value={'length': 9.05, 'unit': 'mm'})])
            self.page.measurements_dialog([lacking])
            self.assertEqual(got, [[5]])
        with self.subTest('too many to read now'), mock.patch.object(hv_library_ui, '_READ_NOW', 5):
            lacking, rid = begin(), self.make('Later')
            self.page.add_to_collection([lacking], rid)
            self.assertEqual(self.warnings, [self.page._tr('lib_msg_unread')])
            self.assertFalse(self.page.copier.busy())
            with mock.patch.object(_NewCollectionDialog, 'exec', side_effect=AssertionError('asked before')):
                self.page.new_collection_dialog([lacking])      # nor is there an empty one
            self.assertEqual(len(self.warnings), 2)
            self.wait()
            self.assertEqual(self.rows_in(rid), [])
            self.page.add_to_collection([lacking], rid)
            self.wait()
            self.assertEqual([r['n_images'] for r in self.rows_in(rid)], [5])
        self.assertEqual(len(self.warnings), 2)

    def test_only_what_is_still_in_a_collection_is_taken_out(self):
        """The copy listed there as the one patient's is the other's."""
        twins, places = self.twins(), []
        for uid, name in zip(twins, ('Of one', 'Of two')):
            places.append(self.make(name))
            self.page.add_to_collection([uid, self.kim], places[-1])
            self.wait()
        asked = []

        def ask(_parent, _title, text, *_more):
            asked.append(text)
            return QMessageBox.StandardButton.Yes
        self.earlier()
        (listed,) = {r['study_uid'] for r in self.page.model.rows} & set(twins)
        rid, other = places[1 - twins.index(listed)], twins[1 - twins.index(listed)]
        self.show(rid)
        self.assertEqual(set(self.shown()), {listed, self.kim})
        before, there = self.manifest(rid), self.on_disk(self.lib.root_path(rid))
        self.page.message.connect(self.messages.append)
        with mock.patch.object(QMessageBox, 'question', ask):
            self.page.take_out_dialog(rid, [listed])
            self.assertEqual((asked, self.trashed), ([], []))
            self.assertEqual(self.messages[-1], self.page._tr('lib_msg_regrouped'))
            self.assertEqual((self.manifest(rid), self.on_disk(self.lib.root_path(rid))), (before, there))
            self.assertEqual({r['study_uid'] for r in self.rows_in(rid)}, {other, self.kim})
            self.page.take_out_dialog(rid, [listed, self.kim])
        self.assertEqual(asked, [self.page._tr('lib_cl_take_out_confirm').format(name=self.lib.roots()[
            [r['id'] for r in self.lib.roots()].index(rid)]['name'], n=1)])
        self.assertEqual(len(self.trashed), 1)
        self.assertEqual([r['study_uid'] for r in self.rows_in(rid)], [other])

    # ── when things go wrong ──────────────────────────────────
    def test_offline_places(self):
        rid = self.make()
        path = self.lib.root_path(rid)
        os.rename(path, path + '.away')
        self.page.add_to_collection([self.kim], rid)
        self.assertIn('offline', self.messages[-1])
        self.assertFalse(os.path.exists(path))
        os.rename(path + '.away', path)
        os.rename(self.data, self.data + '.away')
        self.page.add_to_collection([self.kim], rid)
        self.assertIn('not connected', self.messages[-1])
        self.assertFalse(self.page.copier.busy())

    def test_problems_are_shown_until_read(self):
        rid = self.make()
        with mock.patch.object(hvc.shutil, 'disk_usage', return_value=mock.Mock(free=2048)):
            self.page.add_to_collection([self.kim], rid)
            self.wait()
        self.assertIn('free 2 KB', self.warnings[-1])
        os.remove(os.path.join(self.data, 'kim', 'S002', 'IM0002.dcm'))
        self.page.add_to_collection([self.kim], rid)
        self.wait()
        self.assertIn('1 file(s) could not be read', self.warnings[-1])
        self.assertIn('6 new files', self.warnings[-1])

    def test_stop_and_busy_collection_is_left_alone(self):
        rid, other = self.make('one'), self.make('two')
        gate, started = threading.Event(), threading.Event()
        real = hvc.copy_file

        def slow(*args):
            started.set()
            gate.wait(10)
            return real(*args)
        with mock.patch.object(hvc, 'copy_file', slow), mock.patch.object(hvc, '_COPIERS', 1):
            self.page.add_to_collection([self.kim], rid)
            self.page.add_to_collection([self.kim], other)
            started.wait(5)
            self.pump(0.05)
            self.assertIn('Copying: one', self.page.scan_label.text())
            self.assertFalse(self.page.take_out(rid, [self.kim]))
            self.assertFalse(self.page.delete_collection(other))   # queued counts too
            self.page.stop_btn.click()
            gate.set()
            self.wait()
        self.assertEqual(self.warnings, [])
        self.assertIn('was stopped  —  1 files copied', ' '.join(self.messages))
        self.assertEqual(len(self.lib.study_files(self.kim, rid)), 1)
        self.assertEqual(self.lib.study_files(self.kim, other), [])
        self.page.add_to_collection([self.kim], rid)              # goes on where it stopped
        self.wait()
        self.assertEqual(len(self.lib.study_files(self.kim, rid)), 7)

    def test_wipe_leaves_collections_on_disk_with_their_entries(self):
        rid = self.make()
        self.page.add_to_collection([self.kim], rid)
        self.wait()
        path = self.lib.root_path(rid)
        self.select(self.kim)
        QTest.keyClicks(self.page.memo, 'kept')
        self.page.wipe_all()
        self.assertEqual(self.lib.roots(), [])
        self.assertEqual(self.lib.setting('collection_home'), '')
        self.page.add_folders([path])
        self.wait()
        self.assertEqual([r['comment'] for r in self.lib.studies()], ['kept'])
        self.assertEqual(self.page._viewed_collection(), self.lib.roots()[0]['id'])

    def test_only_collections_and_no_folder(self):
        self.page.remove_folder(self.src)
        self.assertEqual(self.page.stack.currentIndex(), 1)
        rid = self.make()
        self.assertEqual(self.page.stack.currentIndex(), 1)       # still: add a folder first
        self.show(rid)
        self.assertEqual(self.page.stack.currentIndex(), 2)


if __name__ == '__main__':
    unittest.main()
