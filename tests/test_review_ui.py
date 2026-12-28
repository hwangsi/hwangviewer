"""The screen on which ultrasound images are looked at before de-identified
copies are made (hv_review_ui), and what the library page does with it.  Runs
without a display."""

import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import Future, ProcessPoolExecutor, ThreadPoolExecutor
from concurrent.futures.process import BrokenProcessPool
from unittest import mock

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    from PyQt6.QtCore import QPoint, QPointF, Qt, QTimer
    from PyQt6.QtGui import QExposeEvent, QFontDatabase, QRegion, QWheelEvent
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QApplication, QDialog, QLabel, QMessageBox
    import hv_library_ui
    import hv_review_ui
    from hv_library_ui import LibraryPage, _LeftOutDialog
    from hv_review_ui import ReviewDialog
    import hv_jpeg
    from test_jpeg import damaged, jpeg, use_pylibjpeg
    HAVE_QT = True
except ImportError:
    HAVE_QT = False
import hv_anonymize as hva                          # noqa: E402
import hv_collection as hvc                         # noqa: E402
import hv_dicom as hvd                              # noqa: E402
from hv_library import Library                      # noqa: E402
from make_dicom import region, write_study, write_us      # noqa: E402
from qt_cleanup import close_page, close_review     # noqa: E402
from qt_wait import Waits, at_once, until_idle      # noqa: E402
import numpy as np                                  # noqa: E402
import pydicom                                      # noqa: E402
from pydicom.data import get_testdata_file          # noqa: E402
from pydicom.encaps import get_frame                # noqa: E402
from pydicom.uid import RLELossless, generate_uid   # noqa: E402


@unittest.skipUnless(HAVE_QT, "PyQt6 is not installed")
class ReviewTests(Waits, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv[:1])

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='hvrev-')
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.data = os.path.join(self.tmp, 'reading')
        self.lib = Library(os.path.join(self.tmp, 'db', 'library.db'))
        self.messages, self.warnings, self.logged = [], [], []
        strings = hv_library_ui.STRINGS['en']
        self.page = LibraryPage(self.lib, lambda k: strings.get(k, k),
                                os.path.join(self.tmp, 'thumbs'), log=self.logged.append)
        self.addCleanup(close_page, self.page)
        self.addCleanup(self._close_reviews)
        self.page._warn = self.warnings.append
        self.page.message.connect(self.messages.append)
        self.page.resize(1400, 900)
        self.page.show()

    def wait(self):
        until_idle(self.page, 0.1)                          # (a clip that plays never comes to rest)

    def _close_reviews(self):
        for dialog in self.page.findChildren(ReviewDialog):
            close_review(dialog)

    def study(self, folder, *images, name='HONG^GILDONG', pid='12345678'):
        uid, series = generate_uid(), generate_uid()
        for k, how in enumerate(images, 1):
            write_us(os.path.join(self.data, folder, f'{k}.dcm'), study_uid=uid, series_uid=series,
                     instance_number=k, patient_name=name, patient_id=pid,
                     **{'regions': [region(20, 30, 139, 99)], **how})
        return uid

    def add(self, *uids, name='US'):
        """Drop studies on a new collection of de-identified copies -> the dialog, if there is one."""
        self.page.add_folders([self.data])
        self.page.rescan(list(self.page._roots))            # (when it was there already)
        with at_once(self.page):
            self.wait()
        self.col, problem = self.page.new_collection(name, os.path.join(self.tmp, 'home'), ('US', 'shift'))
        self.assertEqual(problem, '')
        return self.again(*uids)

    def again(self, *uids):
        self.page.add_to_collection(list(uids), self.col)
        with at_once(self.page):
            self.wait()
        return self.dialog()

    def dialog(self):
        return next((w for w in self.app.topLevelWidgets()
                     if isinstance(w, ReviewDialog) and w.isVisible()), None)

    def shown(self, dlg):
        """Wait until the picture is there and was painted, and what is said about it is up to date."""
        self.pump_until(lambda: dlg.canvas.image is not None and dlg._frame in dlg.item.shown)
        self.app.processEvents()

    def down(self, dlg):
        QTest.keyClick(dlg.list, Qt.Key.Key_Down)
        self.shown(dlg)

    def drag(self, dlg, x0, y0, x1, y1):
        """Over a part of the picture, in pixels of the image."""
        c, box = dlg.canvas, dlg.canvas._box()
        k = box.width() / c.image.width()
        at = lambda x, y: QPoint(round(box.x() + x * k), round(box.y() + y * k))
        QTest.mousePress(c, Qt.MouseButton.LeftButton, pos=at(x0, y0))
        QTest.mouseMove(c, at((x0 + x1) / 2, y1))
        QTest.mouseRelease(c, Qt.MouseButton.LeftButton, pos=at(x1, y1))

    def wheel(self, dlg, delta):
        c = dlg.canvas
        at = QPointF(c.rect().center())
        self.app.sendEvent(c, QWheelEvent(at, c.mapToGlobal(at), QPoint(), QPoint(0, delta), Qt.MouseButton.NoButton,
                                          Qt.KeyboardModifier.NoModifier, Qt.ScrollPhase.NoScrollPhase, False))

    def copies(self):
        """{instance number: dataset} of what is in the collection."""
        out = {}
        for d, _s, names in os.walk(self.lib.root_path(self.col)):
            for n in names:
                if n.endswith('.dcm'):
                    ds = pydicom.dcmread(os.path.join(d, n))
                    out[int(ds.InstanceNumber)] = ds
        return out

    def left_out(self):
        """[(images, reason)] of the list, which is closed; what it says goes to self.told."""
        self.pump(0.1)
        out, self.told = [], []
        for w in self.app.topLevelWidgets():
            if isinstance(w, _LeftOutDialog) and w.isVisible() and w.parent() is self.page:
                for table in w.lists:
                    out += [(table.topLevelItem(i).text(2), table.topLevelItem(i).text(3))
                            for i in range(table.topLevelItemCount())]
                self.told += [label.text() for label in w.findChildren(QLabel)]
                w.accept()
        return out

    def text(self, key):
        return hv_library_ui.STRINGS['en'][key]

    def ask(self, dlg, answer, meanwhile=None, press=None, late=False):
        """Press the button that adds them (or another), and answer the question
        about clips that were not watched to the end -> its text, or None if there
        was none.  answer: the text of a button, a key, or 0: the question goes away
        by itself.  meanwhile: what happens before the answer, or, if it is late,
        when the question has just closed."""
        asked, since = [], time.time()

        def reply():
            box = self.app.activeModalWidget()
            if not isinstance(box, QMessageBox):
                return
            if box.text() not in asked:
                asked.append(box.text())
                if press is None:
                    self.assertFalse(dlg._timer.isActive())     # nothing goes on behind it
                if meanwhile is not None and not late:
                    meanwhile()
                if isinstance(answer, str):
                    next(b for b in box.buttons() if b.text() == answer).click()
                elif answer == 0:
                    box.done(0)
                elif answer:
                    QTest.keyClick(box, answer)             # (Esc takes 0.1 s on a Mac)
                if late:
                    self.app.processEvents()
                    meanwhile()
            elif time.time() - since > 5:                   # not expected, or the key does nothing
                asked.append('still there')
                box.done(0)
        timer = QTimer()
        timer.timeout.connect(reply)
        timer.start(20)
        try:
            (press or dlg.ok.click)()
        finally:
            timer.stop()
        self.in_front(dlg)
        self.assertLess(len(asked), 2)
        return asked[0] if asked else None

    def in_front(self, dlg):
        """Windows does that when a question closes; Qt's offscreen platform does not."""
        if dlg.isVisible():
            dlg.activateWindow()

    def mark(self, dlg, item):
        return dlg.list.item(dlg._rows.index(item)).text()[0]

    # ── the whole way ──
    def test_only_images_that_were_looked_at_go_in(self):
        uid = self.study('us', {}, {}, {}, dict(regions=[]), {})
        dlg = self.add(uid)
        self.assertEqual(self.copies(), {})
        self.shown(dlg)                                     # the first
        self.down(dlg)
        QTest.keyClick(dlg.list, Qt.Key.Key_X)              # the second: not that one
        self.down(dlg)                                      # the third; the fifth is not looked at
        self.assertIn('Add the 2', dlg.ok.text())
        self.assertEqual(dlg.count.text(), self.text('lib_rv_count').format(all=4, going=2, unseen=1, refused=1))
        QTest.keyClick(dlg.list, Qt.Key.Key_Return)         # not by accident
        self.assertTrue(dlg.isVisible())
        dlg.ok.click()
        self.wait()
        self.assertIsNone(self.dialog())                    # nobody is asked about the others again
        got = self.copies()
        self.assertEqual(sorted(got), [1, 3])
        self.assertEqual({str(ds.PatientName) for ds in got.values()}, {'US-001'})
        self.assertEqual(sorted(self.left_out()), sorted([
            ('1', self.text('lib_an_r_regions')), ('2', self.text('lib_an_r_refused'))]))
        self.assertIn(self.text('lib_an_left').format(name='US', new=2, n=3), self.told)     # told once, of both rounds
        self.assertIn('4 to look at', ' '.join(self.logged))
        self.assertNotIn('HONG', ' '.join(self.logged))
        dlg = self.again(uid)                               # later: only those that are not in yet
        self.assertEqual([i.path[-5:] for i in dlg.items], ['2.dcm', '5.dcm'])

    def test_nothing_goes_in_without_a_yes(self):
        uid = self.study('us', {}, {}, {})
        ct = write_study(os.path.join(self.data, 'ct'), series=[(1, 'Axial', 4)], patient_name='KIM',
                         patient_id='7')[0]
        dlg = self.add(uid, ct)
        self.assertEqual(len(self.copies()), 4)             # the CT does not wait for it
        self.shown(dlg)
        self.down(dlg)
        for answer, still_there in (('No', True), ('Yes', False)):
            with mock.patch.object(QMessageBox, 'question', return_value=QMessageBox.StandardButton[answer]) as ask:
                QTest.keyClick(dlg, Qt.Key.Key_Escape)
            self.assertIn('2 images', ask.call_args.args[2])
            self.assertEqual(self.dialog() is not None, still_there)
        self.wait()
        self.assertEqual({str(ds.PatientName) for ds in self.copies().values()}, {'US-001'})
        self.assertEqual(len(self.lib.linking_table(self.col)), 1)
        self.assertEqual(self.left_out(), [('3', self.text('lib_an_r_refused'))])

    def test_a_copy_that_was_stopped_does_not_go_on_with_it(self):
        self.add()
        res = {**hvc.new_result(), 'cancelled': True, 'skipped': [], 'review': [{}], 'new': 3}
        for how in ({}, {'cancelled': False, 'error': 'EIO'}):
            self.page._on_copied(self.col, {**res, **how})
            self.assertIsNone(self.dialog())
        self.assertIn(self.text('lib_cl_msg_stopped').format(name='US', new=3), self.messages)
        self.wait()

    def test_stopped_while_they_are_looked_through(self):
        """In the first round, with the only batch there is: no window."""
        uid, real = self.study('us', {}, {}), hva._one_file

        def one(*args):
            self.page.copier.stop()
            return real(*args)
        with mock.patch.object(hva, '_one_file', one):
            self.assertIsNone(self.add(uid))
        self.assertIn(self.text('lib_cl_msg_stopped').format(name='US', new=0), self.messages)
        self.assertEqual(len(self.again(uid).items), 2)

    def test_stopped_while_they_are_copied(self):
        """In the second round, in the middle of a clip: with and without a list
        of what was left out, it says that it was stopped."""
        for taken_out in (0, 1):
            with self.subTest(taken_out=taken_out):
                uid = self.study(f'us{taken_out}', {}, dict(frames=30), *[{}] * taken_out)
                name = f'US{taken_out}'
                dlg = self.add(uid, name=name)
                self.shown(dlg)
                self.down(dlg)
                real = hva._erase

                def erase(ds, path, look, syntax, stop):
                    if path.endswith('2.dcm'):
                        self.page.copier.stop()
                        end = time.time() + 10
                        while not os.path.exists(stop) and time.time() < end:
                            time.sleep(0.01)
                    return real(ds, path, look, syntax, stop)
                self.messages.clear()
                with mock.patch.object(hva, '_erase', erase):
                    dlg.accept()
                    self.wait()
                self.assertEqual(sorted(self.copies()), [1])
                self.assertEqual(self.left_out(), [('1', self.text('lib_an_r_refused'))] * taken_out)
                stopped = self.text('lib_cl_msg_stopped').format(name=name, new=1)
                self.assertEqual((self.messages.count(stopped), self.told.count(stopped)),
                                 (1 - taken_out, taken_out))
                self.assertEqual(self.warnings, [])

    def test_originals_that_are_no_longer_there(self):
        """Moved or gone, and the library has read the folder again meanwhile."""
        for how, copied in (('gone', []), ('renamed', []), ('one gone', [2])):
            with self.subTest(how):
                folder = how.replace(' ', '-')
                dlg = self.add(self.study(folder, {}, {}), name=folder)
                self.shown(dlg)
                self.down(dlg)
                src = os.path.join(self.data, folder)
                if how == 'one gone':
                    os.remove(os.path.join(src, '1.dcm'))
                elif how == 'gone':
                    shutil.rmtree(src)
                else:
                    shutil.move(src, src + '-2')
                self.page.rescan(list(self.page._roots))
                self.wait()
                self.warnings.clear()
                with mock.patch.object(self.page.copier, 'enqueue', wraps=self.page.copier.enqueue) as jobs:
                    dlg.accept()
                    self.wait()
                self.assertEqual(sorted(self.copies()), copied)
                self.assertEqual([len(p['files']) for c in jobs.call_args_list for p in c.args[1]], [1] * len(copied))
                self.assertEqual(self.warnings, [self.text('lib_an_failed').format(failed=2 - len(copied))])

    def test_a_dim_image_is_shown_brighter(self):
        dlg = self.add(self.study('us', dict(colour='MONOCHROME2', tags={'WindowCenter': 60, 'WindowWidth': 100})))
        self.shown(dlg)
        self.assertEqual(dlg.items[0].about['white'], 110)
        self.assertEqual(max(dlg.canvas.image.pixelColor(x, y).lightness()
                             for x in range(20, 140, 3) for y in range(30, 100, 3)), 255)     # 220 as stored
        dlg.accept()
        self.wait()
        self.assertEqual(self.copies()[1].pixel_array.max(), 220)

    def test_what_happened_in_both_rounds_is_told(self):
        uid = self.study('us', {})
        write_study(os.path.join(self.data, 'ct'), study_uid=uid, series=[(2, 'Axial', 3)],
                    patient_name='HONG^GILDONG', patient_id='12345678')
        dlg = self.add(uid)
        self.shown(dlg)
        self.messages.clear()
        dlg.accept()
        self.wait()
        self.assertIn(self.text('lib_cl_msg_copied').format(name='US', new=4, old=0),
                      ' '.join(self.messages))

    def test_text_that_is_dragged_over_is_black_in_the_copy(self):
        dlg = self.add(self.study('us', {}, {}, dict(rows=240, columns=320, regions=[region(20, 30, 299, 199)])))
        self.shown(dlg)
        self.assertFalse(dlg.undo.isEnabled() or dlg.everywhere.isEnabled())
        self.drag(dlg, 40, 40, 60, 50)
        self.drag(dlg, 100.5, 60.5, 101.2, 61.2)            # a click, or nearly: nothing
        self.drag(dlg, 100, 60, 200, 300)                   # beyond the edge
        (first, second) = dlg.items[0].black
        for got, meant in zip(first, (40, 40, 60, 50)):
            self.assertLessEqual(abs(got - meant), 1)
        box, seen = dlg.canvas._box(), dlg.canvas.grab().toImage()
        k, r = box.width() / 160, seen.devicePixelRatio()
        at = lambda x, y: seen.pixelColor(int((box.x() + x * k) * r), int((box.y() + y * k) * r))
        self.assertEqual(at(50, 45).lightness(), 0)         # and it is seen to be
        self.assertGreater(at(70, 45).lightness(), 20)
        self.assertEqual(second[2:], (160, 120))
        c = dlg.canvas

        def drawn(x0, y0, x1, y1):
            with mock.patch.multiple(c, _from=QPointF(box.x() + x0 * k, box.y() + y0 * k),
                                     _to=QPointF(box.x() + x1 * k, box.y() + y1 * k)):
                return c._drawn()
        # Three pixels of the image are enough, two are not, whatever size the window has.
        self.assertEqual(drawn(100.2, 60.2, 102.8, 62.8), (100, 60, 103, 63))
        self.assertEqual(drawn(102.8, 62.8, 100.2, 60.2), (100, 60, 103, 63))
        self.assertIsNone(drawn(100.2, 60.2, 101.8, 90))
        self.assertIsNone(drawn(100.2, 60.2, 130, 61.8))
        QTest.keyClick(dlg.list, Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)
        self.assertEqual(dlg.items[0].black, [first])
        dlg.everywhere.click()
        self.assertEqual([i.black for i in dlg.items], [[first], [first], []])    # the third is of another size
        dlg.everywhere.click()
        self.assertEqual(dlg.items[1].black, [first])
        self.down(dlg)
        self.down(dlg)
        self.assertFalse(dlg.everywhere.isEnabled())
        dlg.accept()
        self.wait()
        copies = self.copies()
        x0, y0, x1, y1 = first
        for k in (1, 2):
            self.assertFalse(copies[k].pixel_array[y0:y1, x0:x1].any())
            self.assertTrue(copies[k].pixel_array[y1 + 1:80, x0:x1].any())
        self.assertTrue(copies[3].pixel_array[40:50, 40:60].any())

    # ── the screen ──
    def test_the_picture_is_the_erased_one(self):
        dlg = self.add(self.study('us', dict(colour='YBR_FULL_422')))
        self.shown(dlg)
        image = dlg.canvas.image
        self.assertEqual((image.width(), image.height()), (160, 120))
        self.assertEqual(image.pixelColor(10, 10).lightness(), 0)
        self.assertGreater(image.pixelColor(30, 40).lightness(), 0)
        box, seen = dlg.canvas._box(), dlg.canvas.grab().toImage()
        r = seen.devicePixelRatio()
        at = lambda x, y: seen.pixelColor(int((box.x() + box.width() * x / 160) * r),
                                          int((box.y() + box.height() * y / 120) * r))
        self.assertEqual(at(10, 10).lightness(), 0)
        self.assertGreater(at(30, 40).lightness(), 20)
        self.assertTrue(dlg.careful.isHidden())

    def test_it_says_when_hardly_anything_was_erased(self):
        dlg = self.add(self.study('us', dict(regions=[region(0, 0, 159, 119)]), {}))
        self.shown(dlg)
        self.assertFalse(dlg.careful.isHidden())
        self.drag(dlg, 0, 0, 160, 12)
        self.assertTrue(dlg.careful.isHidden())
        self.down(dlg)
        self.assertTrue(dlg.careful.isHidden())

    def test_a_clip_plays_and_can_be_paged_through(self):
        dlg = self.add(self.study('us', dict(frames=12, tags={'CineRate': 60},
                                              regions=[region(0, 30, 139, 99)]), {}))
        self.shown(dlg)
        self.assertFalse(dlg.slider.isHidden())
        self.pump_until(lambda: dlg._frame > 3)
        self.assertTrue(dlg.canvas.image is not None)
        QTest.keyClick(dlg.list, Qt.Key.Key_S)
        at = dlg._frame
        self.pump(0.1)
        self.assertEqual(dlg._frame, at)
        dlg.slider.setValue(5)
        self.shown(dlg)
        self.assertEqual((dlg._frame, dlg.where.text()), (5, '6 / 12'))
        QTest.keyClick(dlg.list, Qt.Key.Key_Right)
        QTest.keyClick(dlg.list, Qt.Key.Key_Right)
        QTest.keyClick(dlg.list, Qt.Key.Key_Left)
        self.assertEqual(dlg._frame, 6)
        self.shown(dlg)
        w = dlg.canvas.image.width()
        row = [dlg.canvas.image.pixelColor(x, 55) for x in range(w)]     # us_frame draws a bar that moves
        self.assertEqual(next(x for x, c in enumerate(row) if min(c.red(), c.green(), c.blue()) > 240), 6)
        self.wheel(dlg, -60)                                             # half a notch, twice
        self.assertEqual(dlg._frame, 6)
        self.wheel(dlg, -60)
        self.assertEqual(dlg._frame, 7)
        self.wheel(dlg, -120 * 9)                                        # past the last frame
        self.assertIs(dlg.item, dlg.items[1])
        self.assertTrue(dlg.slider.isHidden())
        self.wheel(dlg, 120)
        self.assertIs(dlg.item, dlg.items[0])
        self.shown(dlg)
        dlg.accept()
        self.wait()
        self.assertEqual(self.copies()[1].NumberOfFrames, 12)

    def test_clips_are_watched_to_the_end(self):
        slow = dict(frames=9, tags={'CineRate': 1})
        dlg = self.add(self.study('us', {}, slow, {}, slow, slow))
        still, first, _third, second, refused = dlg.items
        self.shown(dlg)
        self.assertEqual((self.mark(dlg, still), dlg.rest.isHidden()), ('✓', True))
        self.assertNotIn('watched', dlg.count.text())

        def look_at(item, *frames):
            QTest.keyClick(dlg.list, Qt.Key.Key_S)
            self.assertFalse(dlg._playing)
            for k in frames:
                dlg.slider.setValue(k)
                self.shown(dlg)
        self.down(dlg)
        look_at(first, 1, 2, 6)
        self.assertEqual((self.mark(dlg, first), first.unseen, first.start()), ('◐', 5, 3))
        self.assertEqual((dlg.rest.isHidden(), dlg.rest.text()), (False, self.text('lib_rv_rest').format(n=5)))
        self.assertIn(self.text('lib_rv_count_part').format(n=1), dlg.count.text())
        self.down(dlg)
        self.down(dlg)
        look_at(second, *range(1, 8))                       # all but the last
        self.down(dlg)
        QTest.keyClick(dlg.list, Qt.Key.Key_X)              # one that does not go in
        self.assertEqual((self.mark(dlg, refused), refused.in_part()), ('✕', False))
        self.assertIn(self.text('lib_rv_count_part').format(n=2), dlg.count.text())
        question = self.text('lib_rv_part').format(n=2, frames=6)
        real, reads = hva.erased_picture, threading.Event()
        self.addCleanup(reads.set)

        def later(*args):
            reads.wait(20)
            return real(*args)
        dlg._pictures.clear()
        dlg._get_executor = None
        with mock.patch.object(hva, 'erased_picture', later):       # so that nothing more is seen meanwhile
            for answer in (Qt.Key.Key_Escape, Qt.Key.Key_Return, self.text('lib_rv_part_look'), 0):
                dlg.list.setCurrentRow(1)
                self.assertEqual(self.ask(dlg, answer), question)
                self.assertTrue(dlg.isVisible())            # goes on where nobody has looked
                self.assertEqual((dlg.item, dlg._frame, dlg._playing), (first, 3, True))
                self.assertEqual(self.ask(dlg, answer), question)       # (from the same clip, too)
                self.assertEqual((dlg.item, dlg._frame, dlg._playing), (first, 3, True))
            reads.set()
        first.rate = 100
        dlg._timer.stop()
        self.pump_until(lambda: not first.unseen)
        self.app.processEvents()
        self.assertEqual((self.mark(dlg, first), dlg.rest.text()), ('✓', ''))
        dlg.list.setCurrentRow(dlg._rows.index(second))     # goes on by itself, too
        self.assertEqual(dlg._frame, 8)
        dlg.list.setCurrentRow(dlg._rows.index(first))
        self.assertEqual(dlg._frame, 0)                     # this one was looked at: from the start
        dlg.list.setCurrentRow(dlg._rows.index(second))
        self.pump_until(lambda: not second.unseen)
        self.app.processEvents()
        self.assertNotIn('watched', dlg.count.text())
        self.assertIsNone(self.ask(dlg, None))
        self.wait()
        copies = self.copies()
        self.assertEqual(sorted(copies), [1, 2, 3, 4])
        self.assertEqual({ds.DeidentificationMethod[-1] for ds in copies.values()},
                         {'Screen around the image erased, result looked at'})

    def test_a_clip_can_go_in_without_being_watched_to_the_end(self):
        dlg = self.add(self.study('us', dict(frames=9, tags={'CineRate': 1})))
        self.shown(dlg)
        self.assertIn('(', self.ask(dlg, self.text('lib_rv_part_add')))
        self.assertFalse(dlg.isVisible())
        self.wait()
        ds = self.copies()[1]
        self.assertEqual(ds.NumberOfFrames, 9)
        self.assertEqual(ds.DeidentificationMethod[-1], 'Screen around the image erased, result looked at in part')
        self.assertLessEqual(max(map(len, ds.DeidentificationMethod)), 64)

    def test_dark_text_can_be_made_brighter(self):
        """On the screen only, and nothing that is not black stays black."""
        def dim(rows=120, columns=160):
            img = np.zeros((rows, columns, 3), np.uint8)
            img[40:50, 40:60] = 1
            img[60:70, 40:60] = (0, 3, 0)
            img[80:90, 40:60] = 255
            return img
        with mock.patch('make_dicom.us_frame', lambda _k, *size: dim(*size)):
            uid = self.study('us', dict(colour='MONOCHROME2'), dict(colour='RGB', frames=3, tags={'CineRate': 100}))
        dlg = self.add(uid)
        self.shown(dlg)
        at = lambda x, y: dlg.canvas.image.pixelColor(x, y).getRgb()[:3]
        self.assertEqual((at(30, 40), at(45, 45), at(45, 85)), ((0, 0, 0), (1, 1, 1), (255, 255, 255)))
        before = dict(dlg.items[0].shown)
        QTest.keyClick(dlg.list, Qt.Key.Key_B)
        self.assertTrue(dlg.bright.isChecked())
        self.assertEqual((at(30, 40), at(45, 45), at(45, 85)), ((0, 0, 0), (40, 40, 40), (255, 255, 255)))
        self.assertEqual(at(10, 10), (0, 0, 0))             # erased
        self.assertEqual(dlg.items[0].shown, before)
        self.down(dlg)                                      # and so are the others, until it is pressed again
        self.pump_until(lambda: not dlg.items[1].unseen)
        self.assertEqual((at(30, 40), at(45, 45)), ((0, 0, 0), (40, 40, 40)))
        r, g, b = at(45, 65)
        self.assertEqual((r, b), (0, 0))
        self.assertGreater(g, 40)
        dlg.bright.click()
        self.assertEqual(at(45, 65), (0, 3, 0))
        dlg.bright.click()
        self.assertIsNone(self.ask(dlg, None))
        self.wait()
        self.assertEqual(self.warnings, [])
        copies = self.copies()
        np.testing.assert_array_equal(copies[1].pixel_array[30:100, 20:140], dim()[30:100, 20:140, 0])
        np.testing.assert_array_equal(copies[2].pixel_array[1][30:100, 20:140], dim()[30:100, 20:140])
        lifted = hv_review_ui._BRIGHTER.astype(int)
        self.assertTrue((np.diff(lifted) >= 0).all())       # what is brighter stays brighter
        self.assertTrue((lifted >= np.arange(256)).all())

    def test_what_is_not_on_the_screen_yet_does_not_count(self):
        uid = self.study('us', dict(frames=6, tags={'CineRate': 100}), {})
        go_on, real = threading.Event(), hva.erased_picture
        self.addCleanup(go_on.set)

        def slow(args, *rest):
            if args[0].endswith('2.dcm') or args[1] > 1:
                go_on.wait(20)
            return real(args, *rest)
        with mock.patch.object(hva, 'erased_picture', slow):
            dlg = self.add(uid)
            self.shown(dlg)
            self.pump(0.3)
            self.assertEqual(dlg._frame, 1)                 # it waits, and shows what it has
            self.assertIsNotNone(dlg.canvas.image)
            QTest.keyClick(dlg.list, Qt.Key.Key_Down)
            self.pump(0.1)
            self.assertEqual(dlg.canvas.text, self.text('lib_rv_loading'))
            self.assertEqual([i.seen for i in dlg.items], [True, False])
            dlg.reject()
            self.pump(0.05)
            running = [f for f in self.page._thumb_jobs if not f.done()]
            self.assertTrue(running)                        # the originals are still being read
            go_on.set()
        self.pump_until(lambda: all(f.done() for f in running))
        self.assertEqual(self.copies(), {})

    def held_back(self, *images):
        """-> (dialog, reads): of the images only the first frame of the first one can
        be read until reads() is called.  It is on the screen, and stands still."""
        go_on, real = threading.Event(), hva.erased_picture
        self.addCleanup(go_on.set)

        def slow(args, *rest):
            if not args[0].endswith('1.dcm') or args[1:2] not in ((), (0,)):
                go_on.wait(20)
            return real(args, *rest)
        for w in self.app.topLevelWidgets():                # (one of a subtest that failed)
            if isinstance(w, ReviewDialog) and w.isVisible():
                w.done(0)
        patch = mock.patch.object(hva, 'erased_picture', slow)
        patch.start()
        self.addCleanup(patch.stop)
        self.dialogs = getattr(self, 'dialogs', 0) + 1
        dlg = self.add(self.study(f'us{self.dialogs}', *images), name=f'US{self.dialogs}')
        dlg._get_executor = None
        self.shown(dlg)
        if dlg.item.frames > 1:
            QTest.keyClick(dlg.list, Qt.Key.Key_S)
        self.assertEqual([set(i.shown) for i in dlg.items], [{0}] + [set()] * (len(images) - 1))

        def reads():
            go_on.set()
            self.pump_until(lambda: (id(dlg.item), dlg._frame) in dlg._pictures)
            self.pump(0.1)
        return dlg, reads

    def test_what_comes_behind_the_question_does_not_count(self):
        """The question is about what was looked at before it was asked."""
        slow, look, add = dict(frames=9, tags={'CineRate': 1}), 'lib_rv_part_look', 'lib_rv_part_add'
        for what, second, frame, late in (('an image', {}, 0, False), ('just as it closes', {}, 0, True),
                                          ('a clip nobody saw', slow, 0, False), ('more of the clip', None, 4, False)):
            for answer in (look, add):
                with self.subTest(what, answer=answer):
                    dlg, reads = self.held_back(slow, *([] if second is None else [second]))
                    item = dlg.items[-1]
                    if second is None:
                        dlg.slider.setValue(frame)
                    else:
                        QTest.keyClick(dlg.list, Qt.Key.Key_Down)
                    self.pump(0.1)
                    self.assertEqual(dlg.canvas.text, self.text('lib_rv_loading'))
                    behind = []

                    def meanwhile():
                        reads()
                        behind.append((dlg.ok.text(), [set(i.shown) for i in dlg.items]))
                    self.assertEqual(self.ask(dlg, self.text(answer), meanwhile, late=late),
                                     self.text('lib_rv_part').format(n=1, frames=8))
                    self.assertEqual(behind, [(self.text('lib_rv_ok').format(n=1),
                                               [{0}] + [set()] * (len(dlg.items) - 1))])
                    if answer == add:
                        self.assertEqual([(set(look['shown']), about['frames']) for about, look in dlg.approved()],
                                         [({0}, 9)])
                        self.wait()
                        self.assertEqual({k: ds.DeidentificationMethod[-1] for k, ds in self.copies().items()},
                                         {1: 'Screen around the image erased, result looked at in part'})
                        self.left_out()
                        continue
                    self.assertIs(dlg.item, dlg.items[0])       # and then it can be looked at
                    if second is None:
                        dlg.slider.setValue(frame)
                    else:
                        self.assertFalse(item.seen)
                        dlg.list.setCurrentRow(dlg._rows.index(item))
                    self.pump_until(lambda: frame in item.shown)
                    self.assertIsNotNone(dlg.canvas.image)
                    dlg.done(0)
                    self.left_out()

    def test_what_comes_behind_another_question_does_not_count(self):
        """Whether to cancel: there is nobody to see what comes, and a clip waits."""
        dlg, reads = self.held_back({}, {}, dict(frames=9, tags={'CineRate': 100}))
        dlg.items[1].shown[0] = b''                         # (two, so that it asks)
        QTest.keyClick(dlg.list, Qt.Key.Key_Down)
        QTest.keyClick(dlg.list, Qt.Key.Key_Down)
        clip, behind = dlg.items[2], []

        def meanwhile():
            reads()
            self.pump(0.2)
            behind.append((dict(clip.shown), dlg._frame))
            self.assertTrue(dlg._asking)                    # and not only for the box in front
            with mock.patch.object(QApplication, 'activeModalWidget', lambda: dlg):
                dlg._now_seen()
                self.assertEqual(clip.shown, {})
        self.assertEqual(self.ask(dlg, Qt.Key.Key_Escape, meanwhile, dlg.reject), self.text('lib_rv_really').format(n=2))
        self.assertEqual(behind, [({}, 0)])
        self.assertTrue(dlg.isVisible())
        self.pump_until(lambda: not clip.unseen)            # now it is there to be seen, and goes on

    def test_what_comes_behind_a_message_does_not_count(self):
        """Another copy or an export may end meanwhile, and says so."""
        for images, row in (([{}, {}], 1), ([dict(frames=9, tags={'CineRate': 100})], 0)):
            with self.subTest(images=len(images)):
                dlg, reads = self.held_back(*images)
                dlg.list.setCurrentRow(dlg._rows.index(dlg.items[row]))
                if not row:
                    dlg._toggle_play()
                before = [set(i.shown) for i in dlg.items]
                box = QMessageBox(QMessageBox.Icon.Information, '', 'Done', parent=self.page)
                box.open()
                self.assertIs(self.app.activeModalWidget(), box)
                reads()
                if not row:
                    self.pump_until(lambda: (id(dlg.item), 1) in dlg._pictures)
                    self.pump(0.2)
                self.assertEqual([set(i.shown) for i in dlg.items], before)
                box.done(0)
                self.in_front(dlg)
                self.pump_until(lambda: not dlg.item.unseen)        # by itself
                dlg.done(0)
                self.left_out()

    def test_what_comes_while_the_window_is_minimised_does_not_count(self):
        """This window, or the viewer behind it: then neither is on the screen."""
        for images, which in (([{}, {}], 'page'), ([{}, {}], 'dialog'), ([dict(frames=9, tags={'CineRate': 100})], 'page'),
                              ([dict(frames=9, tags={'CineRate': 100})], 'dialog')):
            with self.subTest(images=len(images), which=which):
                dlg, reads = self.held_back(*images)
                dlg.list.setCurrentRow(dlg._rows.index(dlg.items[-1]))
                if len(images) == 1:
                    dlg._toggle_play()
                before = [set(i.shown) for i in dlg.items]
                window = dlg if which == 'dialog' else self.page
                window.setWindowState(Qt.WindowState.WindowMinimized)
                self.pump(0.05)
                reads()
                self.pump(0.2)
                self.assertEqual([set(i.shown) for i in dlg.items], before)
                self.assertFalse(dlg.items[-1].seen and len(images) > 1)
                window.setWindowState(Qt.WindowState.WindowNoState)
                window.activateWindow()
                dlg.activateWindow()
                self.pump_until(lambda: not dlg.item.unseen)        # by itself
                dlg.done(0)
                self.left_out()

    def test_frames_that_were_passed_too_fast_do_not_count(self):
        """Those that nobody painted: keys, the slider and the wheel can be faster than that."""
        for how in ('keys', 'slider', 'wheel'):
            with self.subTest(how):
                dlg = self.add(self.study(how, dict(frames=6, tags={'CineRate': 100})), name=how)
                clip = dlg.items[0]
                self.shown(dlg)
                QTest.keyClick(dlg.list, Qt.Key.Key_S)
                dlg._show_frame(0)
                self.pump(0.1)
                self.pump_until(lambda: (id(clip), 1) in dlg._pictures)
                for k in range(6):                          # (so that they are all there)
                    clip.shown.pop(k, None)
                    dlg._pictures[id(clip), k] = dlg._pictures[id(clip), 1]
                for k in range(1, 6):
                    if how == 'keys':
                        QTest.keyClick(dlg.list, Qt.Key.Key_Right)
                    elif how == 'slider':
                        dlg.slider.setValue(k)
                    else:
                        self.wheel(dlg, -120)
                self.assertEqual((dlg._frame, set(clip.shown)), (5, set()))
                self.pump_until(lambda: clip.shown)
                self.pump(0.1)
                self.assertEqual(set(clip.shown), {5})
                self.assertEqual((self.mark(dlg, clip), dlg.rest.text()), ('◐', self.text('lib_rv_rest').format(n=5)))
                self.assertEqual(self.ask(dlg, self.text('lib_rv_part_look')),
                                 self.text('lib_rv_part').format(n=1, frames=5))
                dlg.done(0)
                self.left_out()

    def test_a_clip_leaves_no_frame_out(self):
        """Also where painting takes longer than a frame is to be shown."""
        painted, real = [], ReviewDialog._on_painted

        def slow(dlg):
            time.sleep(0.03)
            real(dlg)
            painted.append(dlg._frame)
        with mock.patch.object(ReviewDialog, '_on_painted', slow):
            dlg = self.add(self.study('us', dict(frames=9, tags={'CineRate': 100})))
            self.pump_until(lambda: not dlg.items[0].unseen)
            self.assertEqual(painted[:9], list(range(9)))
            dlg.canvas.setUpdatesEnabled(False)                 # nothing is painted for a while
            dlg.items[0].shown.clear()
            at = dlg._frame
            self.pump(0.2)
            self.assertEqual((dlg._playing, dlg._frame), (True, at))
            dlg.canvas.setUpdatesEnabled(True)
            self.pump_until(lambda: not dlg.items[0].unseen)
        self.assertIsNone(self.ask(dlg, None))
        self.wait()
        self.assertEqual(self.copies()[1].DeidentificationMethod[-1], 'Screen around the image erased, result looked at')

    def test_what_comes_while_another_program_is_used_does_not_count(self):
        """It may cover the picture: nobody tells us.  Nor when there is no screen where
        the window is, or it is hidden."""
        for images in ([{}, {}], [dict(frames=9, tags={'CineRate': 100})]):
            for what in ('another window', 'no screen', 'hidden'):
                with self.subTest(what, images=len(images)):
                    dlg, reads = self.held_back(*images)
                    dlg.activateWindow()
                    dlg.list.setCurrentRow(dlg._rows.index(dlg.items[-1]))
                    if len(images) == 1:
                        dlg._toggle_play()
                    before, at, other = [set(i.shown) for i in dlg.items], dlg.pos(), QLabel('another program')
                    if what == 'another window':
                        other.show()
                        other.activateWindow()
                        self.pump_until(other.isActiveWindow)
                    elif what == 'no screen':
                        dlg.move(20000, 20000)
                    else:
                        dlg.hide()
                    reads()
                    if len(images) == 1:
                        self.pump_until(lambda: (id(dlg.item), 1) in dlg._pictures)
                    self.pump(0.2)
                    self.assertEqual([set(i.shown) for i in dlg.items], before)
                    if what != 'hidden':
                        dlg.windowHandle().removeEventFilter(dlg)       # (Windows does not draw it again)
                        dlg.move(at)
                        other.close()
                        dlg.activateWindow()
                        self.pump_until(lambda: not dlg.item.unseen)    # by itself
                    dlg.done(0)
                    self.left_out()

    def test_what_comes_while_the_window_is_not_drawn_does_not_count(self):
        """Windows hides this window together with the one behind it, and tells nobody else."""
        dlg, reads = self.held_back({}, {})
        dlg.list.setCurrentRow(dlg._rows.index(dlg.items[1]))
        exposed = [False]
        with mock.patch.object(dlg, 'windowHandle', lambda: mock.Mock(isExposed=lambda: exposed[0])):
            reads()
            self.assertIsNotNone(dlg.canvas.image)
            self.assertFalse(dlg.items[1].seen)
            exposed[0] = True
            self.app.sendEvent(QDialog.windowHandle(dlg), QExposeEvent(QRegion(dlg.rect())))
            self.pump_until(lambda: dlg.items[1].seen)

    def test_images_that_cannot_be_read_do_not_go_in(self):
        uid = self.study('us', {}, dict(frames=3), {})
        real = hvd._read_pixel_array

        def broken(path, *args, **how):
            return None if path.endswith(('1.dcm', '2.dcm')) else real(path, *args, **how)
        with mock.patch.object(hvd, '_read_pixel_array', broken):
            dlg = self.add(uid)
            self.pump_until(lambda: dlg.items[0].broken and dlg.items[1].broken)
            self.assertFalse(dlg.ok.isEnabled())
            self.assertFalse(dlg.refuse.isEnabled())
            self.assertEqual(dlg.canvas.text, self.text('lib_rv_broken'))
            QTest.keyClick(dlg.list, Qt.Key.Key_Down)
            self.down(dlg)
            self.assertTrue(dlg.ok.isEnabled())
            dlg.accept()
            self.wait()
        self.assertEqual(sorted(self.copies()), [3])
        self.assertEqual(self.left_out(), [])               # nobody took them out
        self.assertIn(self.text('lib_an_failed').format(failed=2), ' '.join(self.warnings))

    def test_a_worker_that_dies_while_it_reads(self):
        class Dying:
            asked = 0

            def submit(self, *_args):
                self.asked += 1
                fut = Future()
                fut.set_exception(BrokenProcessPool('killed'))
                return fut
        pool = Dying()
        dlg = self.add(self.study('us', {}))
        self.shown(dlg)
        dlg._get_executor = lambda: pool
        dlg._pictures.clear()
        dlg.canvas.image = None
        dlg._refresh()
        self.shown(dlg)
        self.assertEqual((pool.asked, dlg.items[0].broken), (1, False))

    def test_going_through_them_fast_keeps_the_workers(self):
        """Reads that are called back because nobody wants them any more are no
        sign that the workers are gone."""
        dlg = self.add(self.study('us', *[{}] * 8))
        self.shown(dlg)
        waiting = []

        class Slow:
            def submit(self, *_args):
                waiting.append(Future())
                return waiting[-1]
        dlg._get_executor = Slow
        dlg._pictures.clear()
        for _ in range(7):
            QTest.keyClick(dlg.list, Qt.Key.Key_Down)
        self.pump(0.05)
        self.assertGreater(sum(f.cancelled() for f in waiting), 3)
        self.assertIs(dlg._get_executor, Slow)
        dlg.done(0)

    def test_a_picture_that_is_there_at_once(self):
        """Ready before anybody could wait for it: it must not come in while the
        screen is being brought up to date, and be painted over."""
        class Quick:
            def submit(self, work, *args):
                fut = Future()
                fut.set_result(work(*args))
                return fut
        dlg = self.add(self.study('us', {}, dict(frames=4)))
        self.shown(dlg)
        dlg._get_executor = Quick
        dlg._pictures.clear()
        dlg.canvas.image = None
        dlg._refresh()
        self.shown(dlg)
        self.down(dlg)
        self.pump_until(lambda: dlg._frame > 1)

    def test_reads_that_were_called_back_are_asked_for_again(self):
        waiting = []

        class Idle:                                         # sent home before it got to it
            def submit(self, *_args):
                waiting.append(Future())
                return waiting[-1]
        dlg = self.add(self.study('us', {}))
        self.shown(dlg)
        dlg._get_executor = Idle
        dlg._pictures.clear()
        dlg.canvas.image = None
        dlg._refresh()
        waiting[0].cancel()
        self.shown(dlg)
        # Results that arrive after the end start nothing.
        dlg._get_executor = Idle
        dlg._pictures.clear()
        dlg._refresh()
        late = threading.Thread(target=waiting[1].set_exception, args=(BrokenProcessPool('killed'),))
        late.start()
        late.join()
        dlg.done(0)
        self.pump(0.05)
        self.assertEqual(len(waiting), 2)

    def test_a_worker_that_dies_is_replaced_by_a_thread(self):
        pool = ThreadPoolExecutor(1)
        pool.shutdown()
        asked = mock.Mock(return_value=pool)
        with mock.patch.object(self.page.copier, '_get_executor', asked):
            dlg = self.add(self.study('us', {}))
            self.shown(dlg)
        self.assertTrue(asked.called)

    def test_workers_are_given_nothing_that_needs_qt(self):
        given = set()

        class Pool(ThreadPoolExecutor):
            def submit(self, work, *args):
                given.add((work.__module__, work.__name__))
                return super().submit(work, *args)
        with Pool(1) as pool, mock.patch.object(self.page.copier, '_get_executor', lambda: pool):
            dlg = self.add(self.study('us', dict(frames=3), {}))
            self.shown(dlg)
            self.assertEqual({w for w in given if w[0] == 'hv_review_ui'}, set())
            self.assertIn(('hv_anonymize', 'frames_of_file'), given)
            self.assertIn(('hv_anonymize', 'erased_picture'), given)
            dlg.reject()

    def test_who_decodes(self):
        """The workers do, whatever it is.  Without them this process does it as
        they would: not by Qt, which it uses for everything else."""
        hv_jpeg.install()
        self.addCleanup(use_pylibjpeg)
        colour = {'colour': 'YBR_FULL_422'}
        for k, how in enumerate((dict(compress=jpeg, **colour), {}, dict(compress=RLELossless))):
            for workers in (True, False):
                with self.subTest(how, workers=workers), mock.patch.object(hv_jpeg, '_by_qt') as by_qt:
                    given = []

                    class Pool(ThreadPoolExecutor):
                        def submit(self, work, *args):
                            given.append(work.__name__)
                            return super().submit(work, *args)
                    name = f'us{k}{workers}'
                    pool = Pool(1)
                    self.addCleanup(pool.shutdown)
                    with mock.patch.object(self.page.copier, '_get_executor', (lambda: pool) if workers else None):
                        dlg = self.add(self.study(name, dict(frames=9, tags={'CineRate': 100}, **how), how), name=name)
                        self.pump_until(lambda: dlg._frame > 5)
                        self.down(dlg)
                        self.assertEqual('erased_picture' in given, workers)
                        dlg.accept()
                        self.wait()
                    self.assertEqual(sorted(self.copies()), [1, 2])
                    self.assertFalse(by_qt.called)

    def test_what_was_on_the_screen_is_what_is_in_the_copy(self):
        """Two decoders fill up what is missing in a damaged JPEG in different
        ways, and text that one does not show can be read with the other."""
        hv_jpeg.install()
        self.addCleanup(use_pylibjpeg)
        size = dict(colour='YBR_FULL_422', rows=240, columns=320, regions=[region(10, 10, 309, 229)])

        def broken(quality, frames=1):
            data = iter([damaged(quality, k) for k in range(frames)])
            return dict(frames=frames, compress=lambda _: next(data), **size)
        gone = ThreadPoolExecutor(1)
        gone.shutdown()
        with ProcessPoolExecutor(2) as workers:
            for looking, copying in ((workers, workers), (gone, workers), (workers, gone)):
                name = f'us-{looking is gone}-{copying is gone}'
                with self.subTest(name):
                    uid = self.study(name, broken(75), broken(95), broken(75, 3), broken(95, 3))
                    with mock.patch.object(self.page.copier, '_get_executor', lambda: looking):
                        dlg = self.add(uid, name=name)
                    shown = {}
                    for n, item in enumerate(dlg.items, 1):
                        for k in range(item.frames):
                            self.shown(dlg)
                            self.pump_until(lambda: (id(item), k) in dlg._pictures)
                            image = dlg.canvas.image
                            bits = image.constBits()
                            bits.setsize(image.sizeInBytes())
                            shown[n, k] = np.frombuffer(bits, np.uint8).reshape(240, -1)[:, :960].reshape(240, 320, 3).copy()
                            if k + 1 < item.frames:
                                QTest.keyClick(dlg, Qt.Key.Key_Right)
                        if n < 4:
                            self.down(dlg)
                    with mock.patch.object(self.page.copier, '_get_executor', lambda: copying):
                        dlg.accept()
                        self.assertEqual({(n, k) for n, (_about, look) in enumerate(dlg.approved(), 1)
                                          for k in look['shown']}, set(shown))
                        self.wait()
                    copies = self.copies()
                    self.assertEqual(sorted(copies), [1, 2, 3, 4])
                    for (n, k), picture in shown.items():
                        written = copies[n].pixel_array.reshape(-1, 240, 320, 3)
                        self.assertEqual(len(written), dlg.items[n - 1].frames)
                        np.testing.assert_array_equal(written[k], picture)
                    self.assertEqual(self.warnings, [])

    def test_ordinary_images_go_in(self):
        """However they are stored: nothing is taken for changed that is not."""
        hv_jpeg.install()
        self.addCleanup(use_pylibjpeg)
        images = [dict(compress=lambda rgb, q=q: jpeg(rgb, quality=q), colour='YBR_FULL_422', frames=n)
                  for q in (95, 75) for n in (1, 40)]                 # 4:4:4 and 4:2:0
        images += [dict(compress=lambda rgb: jpeg(rgb, True), colour='MONOCHROME2', frames=n) for n in (1, 5)]
        images += [dict(colour=c, frames=n) for c in ('RGB', 'YBR_FULL', 'YBR_FULL_422', 'PALETTE COLOR', 'MONOCHROME2')
                   for n in (1, 3)]
        images += [dict(compress=RLELossless, frames=n) for n in (1, 3)]
        half = get_testdata_file('SC_rgb_dcmtk_+eb+cy+s2.dcm', download=False)
        if half:                                                      # 4:2:2
            data = get_frame(pydicom.dcmread(half).PixelData, 0, number_of_frames=1)
            images += [dict(compress=lambda _: data, colour='YBR_FULL_422', rows=100, columns=100, frames=n,
                            regions=[region(5, 5, 90, 90)]) for n in (1, 3)]
        with ProcessPoolExecutor(4) as pool, mock.patch.object(self.page.copier, '_get_executor', lambda: pool):
            dlg = self.add(self.study('us', *images))
            self.shown(dlg)
            for item in dlg.items[1:]:
                self.down(dlg)
                if item.frames > 1:
                    self.pump_until(lambda: len(item.shown) > 1)
            dlg.accept()
            self.wait()
        self.assertEqual((len(self.copies()), self.warnings), (len(images), []))

    def test_the_pictures_do_not_pile_up(self):
        with mock.patch.object(hv_review_ui, '_KEPT_BYTES', 160 * 120 * 3 * 9):
            dlg = self.add(self.study('us', dict(frames=30, tags={'CineRate': 200})))
            seen = set()
            self.pump_until(lambda: seen.add(dlg._frame) or len(seen) == 30)
            self.assertLessEqual(len(dlg._pictures), 9)

    def test_a_clip_is_played_as_fast_as_it_was_recorded(self):
        dlg = self.add(self.study('us', dict(frames=3)))
        self.assertEqual(dlg._timer.timerType(), Qt.TimerType.PreciseTimer)    # on Windows 21 frames/s, not 30

    def test_the_lines_of_the_list_fit(self):
        if not QFontDatabase.families():
            self.skipTest("no fonts (Qt's offscreen platform on Windows): every letter is a wide box")
        about = {'keep': ((20, 30, 140, 100),), 'stamp': None, 'rows': 120, 'columns': 160, 'white': 255, 'series': 's',
                 'plan': {}, 'file': {'path': os.path.join(self.tmp, 'gone.dcm')}}
        for lang, strings in hv_library_ui.STRINGS.items():
            with self.subTest(lang):
                dlg = ReviewDialog(strings.get, [{**about, 'frames': 1240}] * 28, lambda _plan: 'X' * 90)
                self.addCleanup(close_review, dlg)
                dlg.show()
                self.pump(0.02)
                room = dlg.list.viewport().width()
                for r in range(1, dlg.list.count()):
                    self.assertLessEqual(dlg.list.visualItemRect(dlg.list.item(r)).width(), room)
                    self.assertLessEqual(dlg.list.sizeHintForIndex(dlg.list.model().index(r, 0)).width(), room)
                self.assertLessEqual(dlg.list.width(), 340)
                close_review(dlg)
        dlg = ReviewDialog(strings.get, [{**about, 'frames': 1}], lambda _plan: 'X' * 90)
        self.addCleanup(close_review, dlg)
        self.assertEqual(dlg.list.width(), 250)                                # whatever the heading

    def test_two_studies_have_a_heading_each(self):
        a = self.study('a', {}, {})
        b = self.study('b', {}, name='KIM^YOUNGHEE', pid='777')
        dlg = self.add(a, b)
        texts = [dlg.list.item(r).text() for r in range(dlg.list.count())]
        self.assertEqual(len(texts), 5)
        self.assertIn('HONG GILDONG', texts[0])
        self.assertIn('KIM YOUNGHEE', texts[3])
        self.shown(dlg)
        self.down(dlg)
        self.down(dlg)                                      # over the heading
        self.assertIs(dlg.item, dlg.items[2])
        dlg.accept()
        self.wait()
        self.assertEqual([r[0] for r in self.lib.linking_table(self.col)], ['US-001', 'US-002'])


if __name__ == '__main__':
    unittest.main()
