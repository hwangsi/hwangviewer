"""Tests for sub-collections, and for folders made in a registered one: Library and page."""

import contextlib
import hashlib
import itertools
import json
import os
import shutil
import sqlite3
import sys
import threading
import unittest
from functools import partial
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import test_collections as base                     # noqa: E402
import test_collections_ui as base_ui               # noqa: E402
import hv_collection as hvc                         # noqa: E402
import hv_export as hve                             # noqa: E402
import hv_library                                   # noqa: E402
import hv_marks as hvm                              # noqa: E402
import pydicom                                      # noqa: E402
from make_dicom import write_file, write_study      # noqa: E402

try:
    from PyQt6.QtCore import QPoint, QPointF, Qt
    from PyQt6.QtGui import QDragMoveEvent, QDropEvent
    from PyQt6.QtWidgets import QInputDialog, QMenu, QMessageBox
    import hv_library_ui
except ImportError:                                 # (the page tests are skipped then)
    pass


@contextlib.contextmanager
def as_v496():
    """The index is written, and read, as v4.9.6 does it: every image in a collection
    of de-identified copies is one, and nothing says that it was seen to be."""
    files, _and, condition = hv_library._ROWS_OF_STUDY.partition(f' AND {hv_library._COUNTS}')
    assert _and and not condition
    with mock.patch.object(hv_library.hva, 'is_a_copy', return_value=True), (
            mock.patch.multiple(hv_library, _NOT_A_COPY=(None,) * 5, _SEEN='', _COUNTS='1', _IS_LISTED='1',
                                _TO_READ="SELECT 1 WHERE ?1 IS NULL", _ROWS_OF_STUDY=files, _FILES_OF_STUDY=files)):
        yield


def as_from_v496(path):
    """And this is one that has never been opened by a later version."""
    with contextlib.closing(sqlite3.connect(path)) as conn, conn:
        conn.execute("UPDATE file SET patient=LTRIM(patient)")
        conn.execute("UPDATE study SET referring=LTRIM(referring)")
        conn.execute("UPDATE series SET body_part=LTRIM(body_part)")
        conn.execute("UPDATE study_root SET patients=LTRIM(REPLACE(patients, char(10) || ' ', char(10)))")
        conn.execute("DELETE FROM meta WHERE key LIKE 'scanned:%' OR key LIKE 'whole:%'")


def unreadable(*paths):
    """These files cannot be opened, as when another program has them."""
    real = hv_library.read_index_record
    return mock.patch.object(hv_library, 'read_index_record', lambda path: (
        hv_library.UNOPENED if os.path.normcase(path) in map(os.path.normcase, paths) else real(path)))


class LibraryTests(base.CollectionCase):
    def setUp(self):
        super().setUp()
        self.kim, _ = write_study(os.path.join(self.data, 'kim'), series=[(2, 'T2', 3), (9, 'Arterial', 4)],
                                  patient_name='김영희', patient_id='P1', modality='MR')
        self.lee, _ = write_study(os.path.join(self.data, 'lee'), series=[(2, 'Lung', 5)],
                                  patient_name='이철수', patient_id='P2')
        self.src = self.folder()
        self.cid = self.lib.create_collection('HCC', self.home)
        self.path = self.lib.root_path(self.cid)

    def put(self, uid, into='', cid=None, lib=None, src=None):
        lib, cid = lib or self.lib, cid or self.cid
        res = lib.copy_into(cid, [lib.copy_plan(cid, uid, src or self.src, into=into)])
        lib.scan_root(cid)
        self.assertIsNone(res['error'])
        return res

    def where(self, uid, lib=None, cid=None):
        """The part of the collection a study is in, by its files, the index and collection.json."""
        lib, cid = lib or self.lib, cid or self.cid
        root = lib.root_path(cid)
        on_disk = {os.path.relpath(p, root).replace(os.sep, '/').rsplit('/', 3)[0] if
                   os.path.relpath(p, root).count(os.sep) > 2 else '' for p in lib.study_files(uid, cid)}
        listed = lib._study_dir(cid, uid)
        self.assertEqual(self.manifest(cid, lib)['studies'][uid]['dir'], listed)
        self.assertEqual(on_disk, {listed.rpartition('/')[0]})
        self.assertTrue(all(os.path.exists(p) for p in lib.study_files(uid, cid)))
        return listed.rpartition('/')[0]

    def test_make_rename_and_drop(self):
        lib, cid = self.lib, self.cid
        a = lib.make_sub(cid, '', ' Typical ')
        b = lib.make_sub(cid, a, 'PI-RADS 4/5')
        self.assertEqual((a, b), ('Typical', 'Typical/PI-RADS 4 5'))
        self.assertTrue(os.path.isdir(os.path.join(self.path, 'Typical', 'PI-RADS 4 5')))
        self.assertEqual(lib.folders(cid), {a: 'Typical', b: 'PI-RADS 4/5'})
        self.assertEqual(self.manifest(cid)['folders'], {a: {'name': 'Typical'}, b: {'name': 'PI-RADS 4/5'}})
        other = lib.make_sub(cid, a, 'PI-RADS 4:5')          # another name, that comes to the same folder
        self.assertEqual(other, 'Typical/PI-RADS 4 5_2')
        with self.assertRaises(FileExistsError):
            lib.make_sub(cid, '', 'typical')
        for name in ('', ' . ', '/'):
            with self.assertRaises(ValueError):
                lib.make_sub(cid, '', name)
        with self.assertRaises(FileNotFoundError):
            lib.make_sub(cid, 'nowhere', 'x')
        self.assertEqual(lib.make_sub(cid, '', 'annotations'), 'annotations_')       # that one is ours
        c = lib.make_sub(cid, b, 'third')
        with self.assertRaisesRegex(ValueError, 'deep'):
            lib.make_sub(cid, c, 'fourth')
        with mock.patch.object(hvc, '_SUB_ROOM', len(self.path) + 5), self.assertRaisesRegex(ValueError, 'deep'):
            lib.make_sub(cid, '', 'too long')

        with mock.patch.object(hvc, 'save_manifest', side_effect=PermissionError(13, 'Access is denied')), \
                self.assertRaises(PermissionError):
            lib.make_sub(cid, '', 'refused')
        self.assertFalse(os.path.exists(os.path.join(self.path, 'refused')))
        self.assertNotIn('refused', lib.folders(cid))

        with self.assertRaises(FileExistsError):
            lib.rename_sub(cid, other, 'pi-rads 4/5')
        lib.rename_sub(cid, a, '전형적')
        self.assertEqual(lib.folders(cid)[a], '전형적')
        self.assertTrue(os.path.isdir(os.path.join(self.path, 'Typical')))           # the folder keeps its name
        lib.scan_root(cid)
        self.assertEqual(lib.folders(cid)[a], '전형적')
        self.assertTrue(lib.drop_sub(cid, a))
        self.assertEqual(lib.folders(cid), {'annotations_': 'annotations'})
        self.assertFalse(os.path.exists(os.path.join(self.path, 'Typical')))
        lib.scan_root(cid)
        self.assertEqual(list(self.manifest(cid)['folders']), ['annotations_'])

    def test_copy_into_one_and_look_at_all(self):
        a = self.lib.make_sub(self.cid, '', 'A')
        b = self.lib.make_sub(self.cid, a, 'B')
        self.put(self.kim, a)
        self.put(self.lee, b)
        self.assertEqual((self.where(self.kim), self.where(self.lee)), (a, b))
        self.assertEqual(sorted(self.lib.studies_in(self.cid)), sorted([self.kim, self.lee]))
        self.assertEqual(sorted(self.lib.studies_in(self.cid, a)), sorted([self.kim, self.lee]))
        self.assertEqual(self.lib.studies_in(self.cid, b), [self.lee])
        self.assertFalse(self.lib.drop_sub(self.cid, a))          # not with studies in it
        self.assertEqual([(r['name'], r['n_studies']) for r in self.lib.roots() if r['kind'] != 'folder'],
                         [('HCC', 2)])
        # Again, meant for another part: what is missing goes where the study is.
        os.remove(self.lib.study_files(self.kim, self.cid)[0])
        res = self.put(self.kim, b)
        self.assertEqual((res['new'], res['old'], res['elsewhere']), (1, 6, 1))
        self.assertEqual(self.where(self.kim), a)
        self.assertEqual(self.put(self.kim, a)['elsewhere'], 0)
        self.assertEqual(self.put(self.kim)['elsewhere'], 0)       # into the collection: it is in it

    def test_moving_renames_and_copies_nothing(self):
        a, b = (self.lib.make_sub(self.cid, '', n) for n in 'AB')
        self.put(self.kim)
        self.put(self.lee, a)
        inodes = sorted(os.stat(p).st_ino for p in self.lib.study_files(self.kim, self.cid))
        order = self.lib.study_files(self.kim, self.cid)
        self.assertEqual(self.lib.move_copies(self.cid, [self.kim, self.lee], b), ([self.kim, self.lee], []))
        self.assertEqual((self.where(self.kim), self.where(self.lee)), (b, b))
        self.assertEqual(sorted(os.stat(p).st_ino for p in self.lib.study_files(self.kim, self.cid)), inodes)
        self.assertEqual([os.path.basename(p) for p in self.lib.study_files(self.kim, self.cid)],
                         [os.path.basename(p) for p in order])
        self.assertTrue(os.path.isdir(os.path.join(self.path, a)))               # empty, and still there
        res = self.lib.scan_root(self.cid)
        self.assertEqual((res['read'], res['added'], res['removed']), (0, 0, 0))
        self.assertEqual(self.lib.move_copies(self.cid, [self.kim], b), ([], []))       # it is there
        self.assertEqual(self.lib.move_copies(self.cid, [self.kim]), ([self.kim], []))
        self.assertEqual(self.where(self.kim), '')
        self.assertEqual(self.lib.move_copies(self.cid, [self.kim], 'nowhere'), ([], [self.kim]))

    def test_one_that_another_program_holds_stays(self):
        a = self.lib.make_sub(self.cid, '', 'A')
        self.put(self.kim)
        self.put(self.lee)
        real = os.rename

        def rename(src, dst):
            if '김영희' in src:
                raise PermissionError(13, 'Access is denied')
            real(src, dst)
        with mock.patch.object(hvc, '_HELD_WAITS', (0.001,)), mock.patch.object(os, 'rename', rename):
            self.assertEqual(self.lib.move_copies(self.cid, [self.kim, self.lee], a), ([self.lee], [self.kim]))
        self.assertEqual((self.where(self.kim), self.where(self.lee)), ('', a))
        # Refused for all of them: it is waited for once, not for each.
        self.lib.move_copies(self.cid, [self.lee])
        slept = []
        with mock.patch.object(hvc.time, 'sleep', slept.append), \
                mock.patch.object(os, 'rename', side_effect=PermissionError(13, 'Access is denied')):
            self.assertEqual(self.lib.move_copies(self.cid, [self.kim, self.lee], a), ([], [self.kim, self.lee]))
        self.assertEqual(slept, list(hvc._HELD_WAITS))
        # A copy under way on another PC.
        with open(os.path.join(self.path, self.lib._study_dir(self.cid, self.kim), '.hv-copy-x.part'), 'wb'):
            pass
        self.assertEqual(self.lib.move_copies(self.cid, [self.kim], a), ([], [self.kim]))

    def test_the_program_ends_in_the_middle_of_a_move(self):
        """The folder has its new place, and nothing was written about it yet."""
        a = self.lib.make_sub(self.cid, '', 'A')
        self.put(self.kim)
        old = self.lib._study_dir(self.cid, self.kim)
        os.rename(os.path.join(self.path, old), os.path.join(self.path, a, old))
        self.lib.scan_root(self.cid)
        self.assertEqual(self.where(self.kim), a)

    def test_taking_out(self):
        a = self.lib.make_sub(self.cid, '', 'A')
        for uid in (self.kim, self.lee):
            self.put(uid, a)
        for uid in (self.kim, self.lee):                 # (one with two series, one with a single one)
            for path in self.lib.trash_list(self.cid, uid):
                shutil.rmtree(path)
            self.lib.forget_copy(self.cid, uid)
        self.assertEqual(os.listdir(os.path.join(self.path, a)), [])
        self.assertEqual(self.manifest(self.cid)['studies'], {})
        self.assertEqual(self.lib.folders(self.cid), {a: 'A'})

    def test_two_pcs(self):
        """Each has its own library, the collection is on a shared drive."""
        other = self.library('other')
        a = self.lib.make_sub(self.cid, '', 'A')
        self.put(self.kim, a)
        theirs, _o, _d = other.adopt_collection(self.path)
        other.scan_root(theirs)
        self.assertEqual(other.folders(theirs), {a: 'A'})
        self.assertEqual(self.where(self.kim, other, theirs), a)
        # Both make one, and one of them renames the first.
        b, c = other.make_sub(theirs, '', 'B'), self.lib.make_sub(self.cid, a, 'C')
        other.rename_sub(theirs, a, 'Typical')
        self.lib.scan_root(self.cid)
        other.scan_root(theirs)
        for lib, cid in ((self.lib, self.cid), (other, theirs)):
            self.assertEqual(lib.folders(cid), {a: 'Typical', c: 'C', b: 'B'})
        # Moved there, dropped there.
        self.assertEqual(other.move_copies(theirs, [self.kim], b), ([self.kim], []))
        self.assertTrue(other.drop_sub(theirs, a))
        self.lib.scan_root(self.cid)
        self.assertEqual(self.lib.folders(self.cid), {b: 'B'})
        self.assertEqual(self.where(self.kim), b)
        other.scan_root(theirs)
        self.assertEqual(other.folders(theirs), {b: 'B'})

    def test_what_another_pc_has_moved(self):
        """The index has it where it was.  What was entered there meanwhile must not get lost."""
        a, b = (self.lib.make_sub(self.cid, '', n) for n in 'AB')
        self.lib.set_purpose(self.cid, 'teaching')
        self.put(self.kim, a)
        other = self.library('other')
        theirs = other.adopt_collection(self.path)[0]
        other.scan_root(theirs)
        self.assertTrue(self.lib.is_current(self.cid) and other.is_current(theirs))
        other.set_comment(self.kim, 'new')
        other.set_fields(theirs, [self.kim], {'diagnosis': 'FNH'})
        other.put_marks([hvm.new('text', self.kim, '1.2.3', 0, points=[[1, 2]], text='here')])
        other.sync_collection(theirs)
        other.move_copies(theirs, [self.kim], b)
        for _ in range(2):
            self.assertFalse(self.lib.is_current(self.cid))
            for act in (lambda: self.lib.move_copies(self.cid, [self.kim]),
                        lambda: self.lib.trash_list(self.cid, self.kim), lambda: self.lib.drop_sub(self.cid, b)):
                with self.assertRaises(hv_library.Behind):
                    act()
            self.lib.set_tags(self.kim, 'mine')         # what is typed here does not take it back
            self.assertTrue(self.lib.sync_collection(self.cid))
            self.assertEqual(self.manifest(self.cid)['studies'][self.kim]['dir'].split('/')[0], b)
        # Added again before a scan: it is found, and nothing is there twice.
        res = self.lib.copy_into(self.cid, [self.lib.copy_plan(self.cid, self.kim, self.src, into=a)])
        self.assertEqual((res['new'], res['old'], res['elsewhere']), (0, 7, 1))
        self.assertTrue(self.lib.is_current(self.cid))
        self.assertEqual(self.where(self.kim), b)
        mine = self.studies()[self.kim]
        self.assertEqual((mine['comment'], mine['tags'], mine['fields'][self.cid]), ('new', 'mine', {'diagnosis': 'FNH'}))
        self.assertEqual([m['text'] for m in self.lib.marks_of(self.kim)], ['here'])

    def test_moved_by_another_pc_during_a_scan(self):
        a, b = (self.lib.make_sub(self.cid, '', n) for n in 'AB')
        self.put(self.kim, a)
        other = self.library('other')
        theirs = other.adopt_collection(self.path)[0]
        other.scan_root(theirs)
        real = hv_library._walk_candidates

        def walk(*args):
            found = real(*args)
            other.move_copies(theirs, [self.kim], b)
            return found
        with mock.patch.object(hv_library, '_walk_candidates', walk):
            self.lib.scan_root(self.cid)
        self.assertEqual(self.manifest(self.cid)['studies'][self.kim]['dir'].split('/')[0], b)
        self.assertFalse(self.lib.is_current(self.cid))
        self.lib.scan_root(self.cid)
        self.assertTrue(self.lib.is_current(self.cid))
        self.assertEqual(self.where(self.kim), b)

    def test_what_is_typed_during_a_scan_is_ours(self):
        self.put(self.kim)
        real = hv_library._walk_candidates

        def walk(*args):
            for memo in ('one', 'two'):
                self.lib.set_comment(self.kim, memo)
                self.lib.sync_collection(self.cid)
            return real(*args)
        with mock.patch.object(hv_library, '_walk_candidates', walk):
            self.lib.scan_root(self.cid)
        self.assertTrue(self.lib.is_current(self.cid))

    def test_two_pcs_write_at_the_same_moment(self):
        """One reads collection.json, then the other writes it, then the first one."""
        other = self.library('other')
        theirs = other.adopt_collection(self.path)[0]
        other.scan_root(theirs)
        real, once = hvc.save_manifest, []

        def between(*args):
            if not once:
                once.append(1)
                with mock.patch.object(hvc, 'save_manifest', real):
                    then()
            return real(*args)

        def both(act, meanwhile):
            nonlocal then
            then = meanwhile
            once.clear()
            with mock.patch.object(hvc, 'save_manifest', between):
                act()
        then = None
        both(lambda: self.lib.make_sub(self.cid, '', 'mine'), lambda: other.make_sub(theirs, '', 'theirs'))
        self.assertEqual(sorted(self.manifest(self.cid)['folders']), ['mine', 'theirs'])
        self.assertEqual(sorted(os.listdir(self.path)), ['collection.json', 'mine', 'theirs'])
        both(lambda: self.put(self.kim, 'mine'), lambda: other.rename_sub(theirs, 'theirs', 'Other'))
        other.scan_root(theirs)
        self.lib.set_comment(self.kim, 'memo')
        both(lambda: self.lib.sync_collection(self.cid), lambda: other.make_sub(theirs, '', 'third'))
        for lib, cid in ((self.lib, self.cid), (other, theirs)):
            lib.scan_root(cid)
            self.assertEqual(lib.folders(cid), {'mine': 'mine', 'theirs': 'Other', 'third': 'third'})
            self.assertEqual(self.studies(lib)[self.kim]['comment'], 'memo')

    def test_added_twice_before_the_first_is_done(self):
        """Dropped on A and, while that waits, on B."""
        for cid in (self.cid, self.lib.create_anonymous('anon', self.home, 'HCC')):
            a, b = (self.lib.make_sub(cid, '', n) for n in 'AB')
            plans = [self.lib.copy_plan(cid, self.kim, self.src, into=into) for into in (a, b)]
            res = [self.lib.copy_into(cid, [plan]) for plan in plans]
            self.assertEqual([(r['new'], r['old'], r['elsewhere']) for r in res], [(7, 0, 0), (0, 7, 1)])
            self.lib.scan_root(cid)
            [uid] = self.lib.studies_in(cid, a)
            self.assertEqual(self.where(uid, cid=cid), a)
            self.assertEqual(self.lib.move_copies(cid, [uid], b), ([uid], []))

    def test_a_folder_made_in_explorer(self):
        self.put(self.kim)
        old = self.lib._study_dir(self.cid, self.kim)
        os.makedirs(os.path.join(self.path, 'by hand'))
        os.rename(os.path.join(self.path, old), os.path.join(self.path, 'by hand', old))
        self.lib.scan_root(self.cid)
        self.assertEqual(self.lib.folders(self.cid), {'by hand': 'by hand'})
        self.assertEqual(self.where(self.kim), 'by hand')

    def test_after_v4_9_6_has_written_there(self):
        """It takes the first folder on the way for the study's, and keeps the list."""
        a = self.lib.make_sub(self.cid, '', 'A')
        self.put(self.kim, a)
        dir_of = self.lib._study_dir(self.cid, self.kim)
        man = self.manifest(self.cid)
        man['studies'][self.kim]['dir'] = 'A'
        man['studies'][self.kim]['memo'] = 'theirs'
        hvc.save_manifest(self.path, man)
        self.assertEqual(self.lib.copy_plan(self.cid, self.kim, self.src)['dir'], dir_of)
        self.lib.scan_root(self.cid)
        self.assertEqual(self.where(self.kim), a)
        self.assertEqual(self.studies()[self.kim]['comment'], 'theirs')
        # A library that v4.9.6 has kept: it noted the file as read, not what it did not know.
        conn = self.lib._conn()
        with conn:
            conn.execute("DELETE FROM meta WHERE key=?", (f'folders:{self.cid}',))
        self.lib.sync_collection(self.cid)
        self.assertEqual(self.lib.folders(self.cid), {a: 'A'})

    def test_a_list_edited_by_hand_leads_nowhere_else(self):
        man = self.manifest(self.cid)
        man['folders'] = {'../out': {'name': 'x'}, 'a/../../b': {}, 'C:\\x': {}, '': {}, 'fine/below': {'name': 7},
                          'more': 'text'}
        hvc.save_manifest(self.path, man)
        self.lib.scan_root(self.cid)
        self.assertEqual(self.lib.folders(self.cid), {'fine': 'fine', 'fine/below': 'below', 'more': 'more'})
        self.assertEqual(hvc.entry_dir({'dir': '../x'}), '')
        self.assertEqual(hvc.entry_dir({'dir': '/x'}), '')
        self.assertEqual(hvc.entry_dir({'dir': 'a/b'}), 'a/b')
        # What the index does not look into, what is ours, what is too deep; and the end of a path in C.
        man['folders'] = {'.hidden': {}, 'fine/.x': {}, 'a\0b': {}, 'Annotations': {}, 'a/b/c/d': {}, 'a/b/c': {}}
        self.assertEqual(sorted(hvc.folders_of(man)), ['a', 'a/b', 'a/b/c'])

    def test_a_file_without_a_word_about_them(self):
        """Written anew by a version that does not know them: that is not 'all taken away'."""
        a, b = (self.lib.make_sub(self.cid, '', n) for n in 'AB')
        self.lib.rename_sub(self.cid, a, 'Typical')
        self.put(self.kim, a)
        for without in ('not a dict', None):
            man = self.manifest(self.cid)
            man['folders'] = without
            if without is None:
                del man['folders']
            hvc.save_manifest(self.path, man)
            self.lib.scan_root(self.cid)
            self.assertEqual(self.lib.folders(self.cid), {a: 'Typical', b: 'B'})
            self.assertEqual(self.manifest(self.cid)['folders'], {a: {'name': 'Typical'}, b: {'name': 'B'}})
        man['folders'] = {}                              # this is
        hvc.save_manifest(self.path, man)
        self.lib.scan_root(self.cid)
        self.assertEqual(self.lib.folders(self.cid), {a: a})        # (there is a study in that one)

    def link(self, at, to):
        """A link to another folder, as anybody can make one."""
        if sys.platform == 'win32':
            import _winapi
            _winapi.CreateJunction(to, at)
        else:
            os.symlink(to, at)

    def test_nothing_goes_through_a_link_or_into_another_collection(self):
        """An original would come into one of de-identified copies, past all of its rules."""
        anon = self.lib.root_path(self.lib.create_anonymous('anon', self.home, 'HCC'))
        inner = self.lib.root_path(self.lib.create_collection('inner', self.home))
        shutil.move(inner, os.path.join(self.path, 'inner'))
        self.link(os.path.join(self.path, 'link'), anon)
        os.makedirs(os.path.join(anon, 'empty', 'below'))
        man = self.manifest(self.cid)
        man['folders'] = {'link': {}, 'link/empty': {}, 'inner': {}}
        hvc.save_manifest(self.path, man)
        self.lib.scan_root(self.cid)
        self.put(self.lee)
        outside = base.tree(anon), base.tree(os.path.join(self.path, 'inner')), base.tree(self.data)
        for into in ('link', 'link/empty', 'inner'):
            res = self.lib.copy_into(self.cid, [self.lib.copy_plan(self.cid, self.kim, self.src, into=into)])
            self.assertEqual((res['new'], bool(res['error']), res['cancelled']), (0, True, False), into)
            self.assertEqual(self.lib.move_copies(self.cid, [self.lee], into), ([], [self.lee]))
            with self.assertRaises(OSError):
                self.lib.make_sub(self.cid, into, 'made')
        self.assertTrue(self.lib.drop_sub(self.cid, 'link'))
        self.assertTrue(os.path.isdir(os.path.join(anon, 'empty', 'below')))
        self.assertEqual(sorted(os.listdir(anon)), ['collection.json', 'empty'])
        self.assertEqual((base.tree(anon), base.tree(os.path.join(self.path, 'inner')), base.tree(self.data)), outside)
        # The other way round: into one of de-identified copies.
        cid = next(r['id'] for r in self.lib.roots() if r['name'] == 'anon')
        self.link(os.path.join(anon, 'back'), self.path)
        res = self.lib.copy_into(cid, [self.lib.copy_plan(cid, self.kim, self.src, into='back')])
        self.assertEqual((res['new'], bool(res['error'])), (0, True))
        self.assertEqual(self.where(self.lee), '')
        # A study's own folder can be one as well.
        dir_of = os.path.join(self.path, self.lib._study_dir(self.cid, self.lee))
        shutil.move(dir_of, os.path.join(self.tmp, 'gone'))
        self.link(dir_of, os.path.join(self.tmp, 'gone'))
        with self.assertRaises(OSError):
            self.lib.trash_list(self.cid, self.lee)

    def test_nor_through_the_folder_of_a_series(self):
        """That leads out as well, and is there before anything is copied: what comes in would
        be on the list of the other one, with the patient's name."""
        anon_id = self.lib.create_anonymous('anon', self.home, 'HCC')
        anon = self.lib.root_path(anon_id)
        plan = self.lib.copy_plan(self.cid, self.kim, self.src)
        series = os.path.join(self.path, plan['dir'], plan['files'][0]['dir'])
        os.makedirs(os.path.dirname(series))
        inner = self.lib.root_path(self.lib.create_anonymous('inner', self.home, 'HCC'))
        for nested in (False, True):
            if nested:
                shutil.move(inner, series)
            else:
                self.link(series, anon)
            outside = base.tree(anon), base.tree(series)
            res = self.lib.copy_into(self.cid, [self.lib.copy_plan(self.cid, self.kim, self.src)])
            self.assertEqual((res['new'], res['cancelled']), (0, False))
            self.assertIn('another collection', res['error'])
            self.assertEqual((base.tree(anon), base.tree(series)), outside)
            if not nested:
                os.rmdir(series) if os.name == 'nt' else os.unlink(series)
        shutil.rmtree(series)
        # It appears while the study is being copied.
        real = self.lib.register_copy

        def register(cid, plan, *more):
            real(cid, plan, *more)
            self.link(series, anon)
        with mock.patch.object(self.lib, 'register_copy', register):
            res = self.lib.copy_into(self.cid, [self.lib.copy_plan(self.cid, self.kim, self.src)])
        self.assertEqual((res['new'], bool(res['error'])), (0, True))
        self.assertEqual(os.listdir(anon), ['collection.json'])
        # The other way round: what has no name in it any more must not go elsewhere either.
        self.put(self.kim, cid=anon_id)
        copy = os.path.dirname(self.lib.study_files(self.lib.studies_in(anon_id)[0], anon_id)[0])
        shutil.rmtree(copy)
        self.link(copy, self.path)
        before = base.tree(self.path)
        res = self.lib.copy_into(anon_id, [self.lib.copy_plan(anon_id, self.kim, self.src)])
        self.assertEqual((res['new'], bool(res['error'])), (0, True))
        self.assertEqual(base.tree(self.path), before)

    def test_what_is_behind_a_link_is_not_ours(self):
        """Nothing is cleaned up, written or taken away there."""
        out = os.path.join(self.tmp, 'out')
        os.makedirs(out)
        plan = self.lib.copy_plan(self.cid, self.kim, self.src)
        part = os.path.join(out, '.hv-copy-old.part')
        with open(part, 'w'):
            pass
        os.utime(part, (1, 1))
        self.link(os.path.join(self.path, plan['dir']), out)
        self.assertTrue(self.lib.copy_into(self.cid, [plan])['error'])
        self.assertEqual(os.listdir(out), ['.hv-copy-old.part'])
        self.link(os.path.join(self.path, 'annotations'), out)
        self.put(self.lee)
        self.lib.put_marks([hvm.new('text', self.lee, '1.2.3', 0, points=[[1, 2]], text='here')])
        self.assertTrue(self.lib.sync_collection(self.cid))
        self.assertEqual(os.listdir(out), ['.hv-copy-old.part'])
        with open(os.path.join(out, hvm.file_name(self.lee)), 'w'):
            pass
        self.assertEqual(len(self.lib.trash_list(self.cid, self.lee)), 1)

    def test_what_is_behind_a_link_is_not_listed(self):
        """Nor does it go round in circles."""
        out = os.path.join(self.tmp, 'out')
        os.makedirs(os.path.join(out, 'empty'))
        self.put(self.lee)
        folder = os.path.join(self.path, 'by hand')
        os.makedirs(os.path.join(folder, 'empty'))
        self.link(os.path.join(folder, 'out'), out)
        self.link(os.path.join(folder, 'round'), self.path)
        self.link(os.path.join(folder, 'kim'), os.path.join(self.data, 'kim'))
        self.assertEqual(self.lib.scan_root(self.cid)['files'], 5)
        self.assertEqual(self.lib.studies_in(self.cid), [self.lee])
        hvc.drop_empty_dirs(folder)
        self.assertEqual(sorted(os.listdir(folder)), ['kim', 'out', 'round'])
        self.assertEqual(os.listdir(out), ['empty'])

    def test_another_collection_in_the_same_place(self):
        """The drive has another one there by now, or a backup was put back.  Originals must
        not go into one of de-identified copies, nor copies with one key among those of another."""
        def make(lib, kind):
            shutil.move(self.path, os.path.join(self.tmp, f'before {len(os.listdir(self.tmp))}'))
            return (lib.create_collection if kind == 'general' else lib.create_anonymous)(
                'HCC', self.home, *(() if kind == 'general' else ('ABC',)))
        a = self.lib.make_sub(self.cid, '', 'A')
        plans = [self.lib.copy_plan(self.cid, uid, self.src, into=a) for uid in (self.kim, self.lee)]
        other = self.library('other')
        theirs = make(other, 'anonymous')
        before = base.tree(self.path)
        self.assertEqual(self.lib.why_away(self.cid), 'other')
        self.assertFalse(self.lib.is_current(self.cid))
        self.assertEqual(self.lib.copy_into(self.cid, plans)['error'], 'other')
        self.lib.scan_root(self.cid)
        self.assertFalse(self.lib.sync_collection(self.cid))
        with self.assertRaises(hvc.OtherCollection):
            self.lib.make_sub(self.cid, '', 'B')
        self.assertEqual(base.tree(self.path), before)
        # One of another set, and an ordinary one.
        mine = self.library('mine')
        cid = mine.adopt_collection(self.path)[0]
        src = other.add_root(self.data)[0]
        other.scan_root(src)
        plan = other.copy_plan(theirs, self.kim, src)
        source = mine.add_root(self.data)[0]
        mine.scan_root(source)
        with self.assertRaises(hv_library.NoLinkingKey):
            mine.copy_plan(cid, self.kim, source)
        for kind in ('anonymous', 'general'):
            make(self.library(kind), kind)
            before = base.tree(self.path)
            self.assertEqual(other.copy_into(theirs, [plan])['error'], 'other')
            self.assertEqual((base.tree(self.path), other.linking_table(theirs)), (before, []))

    def test_the_images_of_another_collection_are_not_listed(self):
        """Originals would be shown as de-identified copies, and go out as such."""
        anon = self.lib.create_anonymous('anon', self.home, 'HCC')
        self.put(self.kim, cid=anon)
        plan = self.lib.copy_plan(anon, self.kim, self.src)
        path, copies = self.lib.root_path(anon), self.lib.studies_in(anon)
        shutil.move(path, path + ' before')
        other = self.library('other')
        cid = other.create_collection('anon', self.home)
        self.put(self.lee, cid=cid, lib=other, src=self.folder(lib=other))
        self.assertEqual(other.root_path(cid), path)
        for text in (None, '{"type": "general", "studies": []}', '{', ''):          # whole, damaged, gone
            if text:
                with open(os.path.join(path, 'collection.json'), 'w') as f:
                    f.write(text)
            elif text == '':
                os.remove(os.path.join(path, 'collection.json'))
            before = base.tree(path)
            res = self.lib.scan_root(anon)
            self.assertEqual((res['offline'], self.lib.check_root(anon)), (True, False), text)
            self.lib.refresh_online()
            self.assertFalse(self.lib.root_online(anon))
            self.assertEqual(self.lib.studies_in(anon), copies)                     # those that were in it
            self.assertFalse(self.lib.sync_collection(anon))
            self.assertEqual(self.lib.copy_into(anon, [plan])['error'], 'other')
            self.assertEqual(base.tree(path), before)
        shutil.move(path, path + ' theirs')
        shutil.move(path + ' before', path)
        self.assertFalse(self.lib.scan_root(anon)['offline'])
        ctype = self.manifest(anon)['type']
        for text in ('{', '', '{"type": "%s", "studies": []}' % ctype):           # nor is ours taken for another
            with open(os.path.join(path, 'collection.json'), 'w') as f:
                f.write(text)
            self.assertEqual(self.lib.copy_into(anon, [plan])['old'], 7, text)
            self.assertEqual(self.manifest(anon)['type'], ctype)
        with open(os.path.join(path, 'collection.json'), 'w') as f:
            f.write('{"format": "hwangviewer-anonymized-collection"')            # of which numbers?
        self.assertEqual(self.lib.why_away(anon), 'other')

    def locked(self):
        """Meanwhile no collection.json can be opened."""
        def refused(path, *args, **kwargs):
            if str(path).endswith(hvc.MANIFEST):
                raise PermissionError(13, 'Permission denied', path)
            return open(path, *args, **kwargs)
        return mock.patch.multiple(hvc, open=refused, _READ_WAITS=(), create=True)

    def replaced(self, cid, kind):
        """Another library has made another collection where this one was -> (its folder, where the
        one that was there is now)."""
        path = self.lib.root_path(cid)
        before = f'{path} before {len(os.listdir(self.home))}'
        shutil.move(path, before)
        other = self.library(f'of {os.path.basename(before)}')
        name = os.path.basename(path)
        theirs = other.create_collection(name, self.home) if kind == 'general' else (
            other.create_anonymous(name, self.home, 'HCC'))
        self.assertEqual(other.root_path(theirs), path)
        self.put(self.lee, cid=theirs, lib=other, src=self.folder(lib=other))
        return path, before

    def test_it_cannot_be_told_which_one_it_is(self):
        """collection.json is locked: then what is there is not taken for what was listed."""
        anon = self.lib.create_anonymous('anon', self.home, 'HCC')
        for cid, kind in ((anon, 'general'), (self.cid, 'anonymous')):
            self.put(self.kim, cid=cid)
            plan = self.lib.copy_plan(cid, self.kim, self.src)
            copies = self.lib.studies_in(cid)
            path, before = self.replaced(cid, kind)
            tree = base.tree(path)
            for is_locked in (True, False):
                with self.locked() if is_locked else contextlib.nullcontext():
                    self.assertEqual(self.lib.why_away(cid), 'unsure' if is_locked else 'other')
                    self.assertTrue(self.lib.scan_root(cid)['offline'])
                    self.assertFalse(self.lib.check_root(cid))
                    self.lib.refresh_online()
                    self.assertFalse(self.lib.root_online(cid))
                    self.assertTrue(self.lib.copy_into(cid, [plan])['error'])
                self.assertEqual((self.lib.studies_in(cid), base.tree(path)), (copies, tree))
            shutil.move(path, path + ' theirs' + kind)
            shutil.move(before, path)
            with self.locked():                         # nor is ours, but nothing is forgotten
                self.assertTrue(self.lib.scan_root(cid)['offline'])
                self.assertEqual(self.lib.studies_in(cid), copies)
            self.assertEqual((self.lib.scan_root(cid)['files'], self.lib.why_away(cid)), (7, ''))
            self.assertEqual(self.lib.copy_into(cid, [plan])['old'], 7)

    def test_it_is_only_locked_for_a_moment(self):
        real, tries = open, []

        def refused(path, *args, **kwargs):
            if str(path).endswith(hvc.MANIFEST) and len(tries) < 2:
                tries.append(path)
                raise PermissionError(13, 'Permission denied', path)
            return real(path, *args, **kwargs)
        with mock.patch.object(hvc, 'open', refused, create=True):
            self.assertTrue(self.lib.check_root(self.cid))
        self.assertEqual(len(tries), 2)

    def test_collection_json_is_gone(self):
        """Which one it was is told by what is there: by all of it, not by one image."""
        anon = self.lib.create_anonymous('anon', self.home, 'HCC')
        for cid, kind in ((anon, 'general'), (self.cid, 'anonymous')):
            self.put(self.kim, cid=cid)
            plan, ctype = self.lib.copy_plan(cid, self.kim, self.src), self.manifest(cid)['type']
            ours = os.path.relpath(self.lib.study_files(self.lib.studies_in(cid)[0], cid)[0], self.lib.root_path(cid))
            path, before = self.replaced(cid, kind)
            os.remove(os.path.join(path, hvc.MANIFEST))
            with self.shut(sorted(n for n in os.listdir(path))[0]):
                self.assertEqual((self.lib.why_away(cid), self.lib.scan_root(cid)['offline']), ('unsure', True))
                self.assertTrue(self.lib.copy_into(cid, [plan])['error'])
            for text in (None, '{'):
                if text:
                    with open(os.path.join(path, hvc.MANIFEST), 'w') as f:
                        f.write(text)
                os.makedirs(os.path.dirname(os.path.join(path, ours)), exist_ok=True)
                shutil.copy2(os.path.join(before, ours), os.path.join(path, ours))      # of a backup
                tree = base.tree(path)
                self.assertEqual((self.lib.why_away(cid), self.lib.scan_root(cid)['offline']), ('other', True))
                self.assertEqual(self.lib.copy_into(cid, [plan])['error'], 'other')
                self.assertEqual(base.tree(path), tree)
            shutil.move(path, path + ' theirs' + kind)
            shutil.move(before, path)
            # Ours: the PC has stopped while a study was copied in, and the file is lost.
            with mock.patch.object(self.lib, 'scan_root'):
                self.lib.copy_into(cid, [self.lib.copy_plan(cid, self.lee, self.src)])
            with open(os.path.join(path, hvc.MANIFEST), 'wb') as f:
                f.write(bytes(500))
            self.assertEqual((self.lib.why_away(cid), self.lib.scan_root(cid)['files']), ('', 12))
            self.assertEqual((self.manifest(cid)['type'], len(self.lib.studies_in(cid))), (ctype, 2))

    def test_an_original_among_de_identified_copies(self):
        """Put there by hand: it is not shown as one of them, and does not go with them."""
        anon = self.lib.create_anonymous('anon', self.home, 'HCC')
        self.put(self.kim, cid=anon)
        path, copies = self.lib.root_path(anon), self.lib.studies_in(anon)
        by_hand = os.path.join(path, 'by hand')
        shutil.copytree(os.path.dirname(self.lib.study_files(self.lee, self.src)[0]), by_hand)
        n = len(os.listdir(by_hand))
        for read in (n, 0):
            res = self.lib.scan_root(anon)
            self.assertEqual((res['read'], res['added'], res['foreign']), (read, 0, n))
            self.assertEqual(self.lib.studies_in(anon), copies)
        self.assertEqual(list(self.manifest(anon)['studies']), copies)
        self.assertEqual(self.lib._conn().execute(
            "SELECT DISTINCT series_id, patient FROM file WHERE root_id=? AND relpath LIKE 'by hand/%'",
            (anon,)).fetchall(), [(None, 'not a copy')])
        with self.assertRaises(hvc.OtherCollection):
            self.lib.check_all_listed(anon)
        shutil.rmtree(by_hand)
        self.assertEqual(self.lib.scan_root(anon)['foreign'], 0)
        self.lib.check_all_listed(anon)

    def test_originals_that_an_earlier_version_has_listed(self):
        """Up to v4.9.6, as de-identified copies: they are gone from the first list, and the file."""
        lib = self.library('earlier')
        src = self.folder(lib=lib)
        anon = lib.create_anonymous('anon', self.home, 'HCC')
        self.put(self.kim, cid=anon, lib=lib, src=src)
        copies = lib.studies_in(anon)
        by_hand = os.path.join(lib.root_path(anon), 'by hand')
        write_study(by_hand, patient_name='LATER^KNOWN', patient_id='L-1', study_uid='1.2.840.77')
        with as_v496():
            lib.scan_root(anon)
            man = self.manifest(anon, lib)
            man['studies']['1.2.840.77'] = {'dir': 'by hand', 'memo': 'x'}
            hvc.save_manifest(lib.root_path(anon), man)
            self.assertEqual(len(lib.studies_in(anon)), 2)
        lib.close()
        as_from_v496(lib.db_path)
        with as_v496():
            again = hv_library.Library(lib.db_path)
            self.assertEqual((len(again.studies_in(anon)), again.waits_to_be_read(anon)), (2, False))
            copy = again.export_to(os.path.join(self.tmp, 'copy.db'))
            again.close()
        self.lib.import_from(copy)
        now = hv_library.Library(lib.db_path)
        self.addCleanup(now.close)
        for one in (now, self.lib):
            cid = next(r['id'] for r in one.roots() if r['name'] == 'anon')
            self.assertEqual((one.studies_in(cid), one.waits_to_be_read(cid)), ([], True))
            self.assertFalse({'1.2.840.77', *copies} & self.studies(one).keys())
            self.assertEqual(next(r['n_studies'] for r in one.roots() if r['id'] == cid), 0)
            self.assertEqual(one.scan_root(cid)['foreign'], sum(len(files) for _d, _s, files in os.walk(by_hand)))
            self.assertEqual((one.studies_in(cid), list(self.manifest(cid, one)['studies'])), (copies, copies))
            self.assertFalse(one.waits_to_be_read(cid))
            one.tidy()
            for suffix in ('', '-wal'):
                if os.path.exists(one.db_path + suffix):
                    with open(one.db_path + suffix, 'rb') as f:
                        self.assertNotIn(b'LATER', f.read())

    def test_originals_with_the_looks_of_a_copy(self):
        """The UID, the ID and the name that is shown are as in a copy, but not what it says of itself."""
        anon = self.lib.create_anonymous('anon', self.home, 'HCC')
        self.put(self.kim, cid=anon)
        path, copies = self.lib.root_path(anon), self.lib.studies_in(anon)
        self.lib.set_comment(copies[0], 'memo')
        uids = []
        for k, code in enumerate(('A-001', 'A-001=FULL^NAME', 'AB12')):
            uids.append(f'2.25.7{k}')
            write_study(os.path.join(path, f'by hand {k}'), series=[(1, 'Axial', 4)], study_uid=uids[k],
                        patient_name=code, patient_id=code.partition('=')[0], birth_date='')
        res = self.lib.scan_root(anon)
        self.assertEqual((res['foreign'], self.lib.studies_in(anon)), (12, copies))
        self.assertFalse(self.lib.unread([*uids, *copies], anon, True))

        # Up to v4.9.6 they were listed.  Now nothing is before it was read again, however
        # long the drive is away.  When v4.9.6 has been used again, that is what it has read.
        with as_v496():
            with self.lib._conn() as conn:
                conn.execute("DELETE FROM file WHERE root_id=? AND patient='not a copy'", (anon,))
            self.lib.scan_root(anon)
            self.assertEqual(set(self.lib.studies_in(anon)), {*uids, *copies})
            plans = [self.lib.export_plan(uid, anon) for uid in (*uids, *copies)]
        for kind, n in ((hve.DICOM, 7), (hve.NIFTI, 2)):                    # whatever is listed
            res = self.lib.export_studies(kind, os.path.join(self.tmp, kind), plans)
            self.assertEqual((res['error'], res['new'], sum(k for _p, _s, why, k in res['skipped'] if why == 'original')),
                             (None, n, 12), res)
            for p in Path(self.tmp, kind).rglob('*'):
                self.assertFalse(p.is_file() and b'FULL' in p.read_bytes(), p)
        manifest = os.path.join(path, hvc.MANIFEST)
        for name in ('first', 'again', 'away', 'no manifest'):
            dest = self.lib.export_to(os.path.join(self.tmp, f'{name}.db'))
            if name != 'again':
                as_from_v496(dest)
            listed = copies if name == 'again' else []
            if name in ('away', 'no manifest'):
                put_aside = {'away': path, 'no manifest': manifest}[name]
                os.rename(put_aside, aside := os.path.join(self.tmp, 'aside'))
            for _n in range(2):
                lib = hv_library.Library(dest)
                self.addCleanup(lib.close)
                if name == 'away':
                    self.assertTrue(lib.scan_root(anon)['offline'])
                self.assertEqual((lib.studies_in(anon), lib.export_plan(uids[0], anon)), (listed, None))
                self.assertEqual({*uids, *copies} & self.studies(lib).keys(), {*listed})
                self.assertEqual((lib.study_files(uids[0], anon), lib.series_of(uids[0], anon)), ([], []))
                self.assertTrue(lib.waits_to_be_read(anon))
                self.assertFalse(lib.is_current(anon))
                if name == 'again':
                    with self.assertRaises(hv_library.Behind):
                        lib.check_all_listed(anon)
            if name == 'away':
                os.rename(aside, path)
            elif name == 'no manifest':                 # the copies are known without it
                for k in range(3):
                    shutil.rmtree(os.path.join(path, f'by hand {k}'))
            res = lib.scan_root(anon)
            self.assertEqual((res['foreign'], res['added'], lib.studies_in(anon)),
                             (0 if name == 'no manifest' else 12, 0, copies))
            self.assertEqual(self.studies(lib)[copies[0]]['comment'], 'memo')
            self.assertEqual(lib.scan_root(anon)['read'], 0)
            if name == 'no manifest':
                self.assertEqual(self.manifest(anon, lib)['studies'][copies[0]]['memo'], 'memo')
            lib.make_sub(anon, '', 'A')
            lib.move_copies(anon, copies, 'A')          # (counted again)
            again = hv_library.Library(lib.db_path)
            self.addCleanup(again.close)
            self.assertEqual(again.studies_in(anon), copies)
            lib.move_copies(anon, copies, '')
            lib.drop_sub(anon, 'A')

    def test_the_index_cannot_be_written_when_it_is_opened(self):
        """Another window writes for longer than anybody waits.  What v4.9.6 has listed is not
        shown for all that, and is right with the next scan."""
        anon = self.lib.create_anonymous('anon', self.home, 'HCC')
        self.put(self.kim, cid=anon)
        copies = self.lib.studies_in(anon)
        write_study(os.path.join(self.lib.root_path(anon), 'by hand'), study_uid='2.25.5', patient_name='A-001',
                    patient_id='A-001', birth_date='')
        with as_v496():
            self.lib.scan_root(anon)
        dest = self.lib.export_to(os.path.join(self.tmp, 'locked.db'))
        as_from_v496(dest)
        with contextlib.closing(sqlite3.connect(dest)) as conn:
            real = hv_library.Library._follow_moved_roots

            def follow(lib):
                real(lib)
                conn.execute("BEGIN IMMEDIATE")
            with mock.patch.object(hv_library, '_BUSY_WAIT', 0.05), (
                    mock.patch.object(hv_library.Library, '_follow_moved_roots', follow)):
                lib = hv_library.Library(dest)
                self.assertTrue(conn.in_transaction)
                self.addCleanup(lib.close)
                for _n in range(2):
                    self.assertEqual((lib.studies_in(anon), lib.waits_to_be_read(anon)), ([], True))
                    self.assertFalse({'2.25.5', *copies} & self.studies(lib).keys())
                    self.assertIsNone(lib.export_plan('2.25.5', anon))
                    with self.assertRaises(hv_library.Behind):
                        lib.check_all_listed(anon)
            conn.rollback()
        lib.close()                                 # (with it goes the short wait)
        self.assertEqual((lib.scan_root(anon)['foreign'] > 0, lib.studies_in(anon)), (True, copies))
        self.assertEqual((lib.waits_to_be_read(anon), lib.scan_root(anon)['read']), (False, 0))

    def test_v496_ended_before_it_had_counted(self):
        """What it has read is in the index, and it has not said so."""
        anon = self.lib.create_anonymous('anon', self.home, 'HCC')
        self.put(self.kim, cid=anon)
        path, copies = self.lib.root_path(anon), self.lib.studies_in(anon)
        by_hand = os.path.join(path, 'by hand', '1.dcm')
        original = dict(series_uid='2.25.6', patient_name='A-001', patient_id='A-001', birth_date='')
        write_file(by_hand, study_uid='2.25.5', **original)
        self.assertEqual(self.lib.scan_root(anon)['foreign'], 1)
        for uid in ('2.25.5', copies[0]):           # (or it is in the study of a copy)
            write_file(by_hand, study_uid=uid, series_description='longer than it was', **original)
            with as_v496(), mock.patch.object(hv_library.Library, '_recount', side_effect=KeyboardInterrupt), (
                    self.assertRaises(KeyboardInterrupt)):
                self.lib.scan_root(anon)
            listed = [] if uid in copies else copies        # (whose its name is, nobody knows)
            for _n in range(2):
                self.assertTrue(self.lib.waits_to_be_read(anon))
                self.assertEqual((self.lib.studies_in(anon), len(self.lib.study_files(copies[0], anon))),
                                 (listed, 7 * len(listed)))
                self.assertEqual({'2.25.5', *copies} & self.studies().keys(), {*listed})
                self.assertEqual(self.lib.export_plan(copies[0], anon) is None, not listed)
                with self.assertRaises(hv_library.Behind):
                    self.lib.check_all_listed(anon)
                self.lib._recount(anon, self.lib._root_now(anon))
            self.lib.sync_collection(anon)
            self.assertEqual(list(self.manifest(anon)['studies']), copies)
            res = self.lib.scan_root(anon)
            self.assertEqual((res['foreign'], res['read'], res['added'], self.lib.studies_in(anon)),
                             (1, 1 + 7 * (uid in copies), 0, copies))
            self.assertEqual(self.studies()[copies[0]]['patient_name'], 'HCC-001')

    def one_with_an_original(self):
        """(id, folder, UID) of a collection with seven copies of a study.  v4.9.6 has read all
        of it since, last of all an original with the same UID."""
        anon = self.lib.create_anonymous('anon', self.home, 'HCC')
        self.put(self.kim, cid=anon)
        self.lib.set_comment(uid := self.lib.studies_in(anon)[0], 'memo')
        path = self.lib.root_path(anon)
        write_file(os.path.join(path, 'zz', '1.dcm'), study_uid=uid, series_uid='2.25.6',
                   patient_name='PRIVATE^SYNTH', patient_id='RAW-999', series_description='RAW-SERIES')
        with as_v496():
            self.lib.scan_root(anon)
            self.assertEqual(self.studies()[uid]['patient_name'], 'PRIVATE SYNTH')
        return anon, path, uid

    def lib_series(self, anon, uid):
        with as_v496():
            return self.lib.series_of(uid, anon)

    def in_order(self, lib, anon, uid):
        """Nothing of the original is in what is shown or leaves the program."""
        self.assertEqual((lib.studies_in(anon), lib.waits_to_be_read(anon)), ([uid], False))
        row, plan = self.studies(lib)[uid], lib.export_plan(uid, anon)
        self.assertEqual((row['patient_name'], row['patient_id'], row['comment'], dict(row['locations'])[anon],
                          row['patients']), ('HCC-001', 'HCC-001', 'memo', 7, []))
        self.assertEqual((plan['who'][:2], sum(len(s['files']) for s in plan['series'])), (('HCC-001',) * 2, 7))
        self.assertNotRegex(repr((row, plan, lib.series_of(uid, anon))), 'PRIVATE|RAW')

    def is_hidden(self, lib, anon, uid):
        self.assertEqual((lib.studies_in(anon), lib.waits_to_be_read(anon)), ([], True))
        self.assertNotIn(uid, self.studies(lib))
        self.assertEqual((lib.export_plan(uid, anon), lib.study_files(uid, anon), lib.series_of(uid, anon)),
                         (None, [], []))
        root = next(r for r in lib.roots() if r['id'] == anon)
        self.assertEqual((root['n_studies'], root['n_waiting']), (0, 1))
        if os.path.isdir(root['path']):
            for ask in partial(lib.trash_list, anon, uid), partial(lib.check_all_listed, anon):
                self.assertRaises((hv_library.Behind, hvc.OtherCollection), ask)

    def test_an_original_with_the_uid_of_a_copy(self):
        """The name of the study was that of the original, over the copies alone."""
        anon, path, uid = self.one_with_an_original()
        dest = self.lib.export_to(os.path.join(self.tmp, 'theirs.db'))
        self.is_hidden(self.lib, anon, uid)
        os.rename(path, aside := os.path.join(self.tmp, 'aside'))       # the drive is not there
        lib = hv_library.Library(os.path.join(self.tmp, 'mine', 'library.db'))
        self.addCleanup(lib.close)
        lib.import_from(dest)
        cid = next(r['id'] for r in lib.roots() if r['kind'] != 'folder')
        self.assertTrue(lib.scan_root(cid)['offline'])
        self.is_hidden(lib, cid, uid)
        os.rename(aside, path)
        self.is_hidden(lib, cid, uid)
        for each, at in (lib, cid), (self.lib, anon):
            res = each.scan_root(at)
            self.assertEqual((res['read'], res['foreign'], res['added'], res['waiting']), (8, 1, 0, 0))
            self.in_order(each, at, uid)
            self.assertEqual(each.scan_root(at)['read'], 0)

    def test_a_copy_cannot_be_read_when_an_original_is_found(self):
        """Any other copy brings the name of the study back, and of its series.  Without one
        it is not listed, and is once they can be read."""
        anon, path, uid = self.one_with_an_original()
        copies = sorted(str(p) for p in Path(path).rglob('*.dcm') if p.parent.name != 'zz')
        series, = (s['series_uid'] for s in self.lib_series(anon, uid) if s['description'] == 'T2')
        for same in (False, True):
            if same:                            # as an image of the first series, which has three
                self.lib.scan_root(anon)        # (those that had another name for a while are read again)
                write_file(os.path.join(path, 'zz', '1.dcm'), study_uid=uid, series_uid=series,
                           patient_name='PRIVATE^SYNTH', patient_id='RAW-999', series_description='RAW-SERIES 2')
                with as_v496():
                    self.lib.scan_root(anon)
            dest = self.lib.export_to(os.path.join(self.tmp, f'theirs {same}.db'))
            for shut, away in ((copies[:1], ()), (copies[-1:], ()), (copies[:3], ()), (copies, ()),
                               ((), copies[:1]), ((), copies[:3])):
                with self.subTest(same=same, shut=len(shut), away=len(away)):
                    lib = hv_library.Library(shutil.copy(dest, os.path.join(self.tmp, 'now.db')))
                    hidden = len(shut) == 7 or same and len(shut) == 3
                    for p in away:
                        os.rename(p, os.path.join(os.path.dirname(p), '.' + os.path.basename(p)))
                    with unreadable(*shut):
                        for n in range(2):
                            res = lib.scan_root(anon)
                            self.assertEqual((res['unopened'], res['foreign'], res['waiting']),
                                             (0 if n and not hidden else len(shut), 1, hidden))
                            if hidden:
                                self.is_hidden(lib, anon, uid)
                            else:
                                self.assertEqual(self.studies(lib)[uid]['patient_name'], 'HCC-001')
                                self.assertEqual(len(lib.study_files(uid, anon)), 7 - len(away))
                                self.assertNotIn('RAW', repr(lib.series_of(uid, anon)))
                    for p in away:
                        os.rename(os.path.join(os.path.dirname(p), '.' + os.path.basename(p)), p)
                    lib.close()
                    lib = hv_library.Library(lib.db_path)
                    lib.scan_root(anon)
                    self.in_order(lib, anon, uid)
                    self.assertEqual(lib.scan_root(anon)['read'], 0)
                    lib.close()

    def test_one_image_of_a_study_is_not_read_the_first_time(self):
        """It is not listed as if the others were all of it, and says so."""
        anon = self.lib.create_anonymous('anon', self.home, 'HCC')
        self.put(self.kim, cid=anon)
        self.put(self.lee, cid=anon)
        kim, lee = (next(u for u in self.lib.studies_in(anon) if self.studies()[u]['patient_id'] == code)
                    for code in ('HCC-001', 'HCC-002'))
        dest = self.lib.export_to(os.path.join(self.tmp, 'v496.db'))
        as_from_v496(dest)
        files = self.lib.study_files(kim, anon)
        lib = hv_library.Library(shutil.copy(dest, os.path.join(self.tmp, 'now.db')))
        self.assertEqual(lib.scan_root(anon)['waiting'], 0)
        a = lib.make_sub(anon, '', 'A')
        lib.move_copies(anon, [kim], a)
        with lib._conn() as conn:                               # (v4.9.6 has read one again)
            conn.execute("UPDATE file SET patient=LTRIM(patient) WHERE relpath=(SELECT MIN(relpath) FROM file "
                         "WHERE root_id=? AND relpath>'A/')", (anon,))
        self.assertEqual((lib.studies_in(anon, a), lib.studies_in(anon, a, waiting=True)), ([], [kim]))
        self.assertRaises(hv_library.Behind, lib.drop_sub, anon, a)
        lib.scan_root(anon)
        self.assertEqual((lib.move_copies(anon, [kim]), lib.drop_sub(anon, a)), (([kim], []), True))
        lib.close()
        for shut in (files[0], files[3], files[-1]):
            lib = hv_library.Library(shutil.copy(dest, os.path.join(self.tmp, 'now.db')))
            with unreadable(shut):
                for _n in range(2):
                    res = lib.scan_root(anon)
                    self.assertEqual((res['unopened'], res['waiting'], lib.studies_in(anon)), (1, 1, [lee]))
                    self.assertIsNone(lib.export_plan(kim, anon))
                    self.assertEqual(len(lib.export_plan(lee, anon)['series'][0]['files']), 5)
            self.assertNotIn(kim, lib.studies_in(anon))                 # it can be read again, and was not
            res = lib.scan_root(anon)
            self.assertEqual((res['waiting'], set(lib.studies_in(anon)), len(lib.study_files(kim, anon))),
                             (0, {kim, lee}, 7))
            lib.close()

    def test_an_ordinary_folder_has_a_study_with_the_uid_of_a_copy(self):
        """There it is listed with its own name, and among the copies without."""
        anon, path, uid = self.one_with_an_original()
        self.lib.scan_root(anon)
        self.in_order(self.lib, anon, uid)
        os.rename(os.path.join(path, 'zz'), os.path.join(self.data, 'zz'))
        self.lib.scan_root(anon)
        self.lib.scan_root(self.src)
        self.assertEqual(self.lib.studies_in(anon), [])
        self.assertEqual(self.studies()[uid]['patient_name'], 'PRIVATE SYNTH')
        self.assertEqual(dict(self.studies()[uid]['locations']), {self.src: 1})
        self.assertEqual((self.lib.scan_root(anon)['read'], self.lib.studies_in(anon)), (7, [uid]))
        self.assertEqual(self.studies()[uid]['patient_name'], 'HCC-001')
        self.assertEqual((self.lib.scan_root(anon)['read'], self.lib.scan_root(self.src)['read']), (0, 0))

    def test_a_folder_of_originals_becomes_part_of_one(self):
        """It was registered, and then the collection around it."""
        anon = self.lib.create_anonymous('anon', self.home, 'HCC')
        self.put(self.kim, cid=anon)
        path, copies = self.lib.root_path(anon), self.lib.studies_in(anon)
        shutil.copytree(os.path.dirname(self.lib.study_files(self.lee, self.src)[0]), os.path.join(path, 'by hand'))
        for first in (os.path.join(path, 'by hand'), path):
            other = self.library(os.path.basename(first))
            self.folder(first, other)
            self.assertIn(self.lee, self.studies(other))
            cid = other.adopt_collection(path)[0]
            for _n in range(2):
                self.assertNotIn(self.lee, self.studies(other))
                other.scan_root(cid)
            self.assertEqual(other.studies_in(cid), copies)

    def test_nor_of_one_that_is_inside(self):
        anon = self.lib.create_anonymous('anon', self.home, 'HCC')
        cid = self.lib.create_collection('inner', self.home)
        self.put(self.lee, cid=cid)
        path = self.lib.root_path(anon)
        inner = os.path.join(path, 'by hand', 'inner')
        os.makedirs(os.path.dirname(inner))
        shutil.move(self.lib.root_path(cid), inner)
        os.makedirs(os.path.join(inner, 'empty'))
        part = os.path.join(inner, '.hv-copy-old.part')
        with open(part, 'w'):
            pass
        os.utime(part, (1, 1))
        if os.name != 'nt':                                      # (there it takes special rights)
            os.symlink(self.lib.study_files(self.kim, self.src)[0], os.path.join(path, 'x.dcm'))
        before = base.tree(inner)
        self.assertEqual((self.lib.scan_root(anon)['files'], self.lib.studies_in(anon)), (0, []))
        hvc.drop_empty_dirs(path)
        self.assertTrue(os.path.isdir(os.path.join(inner, 'empty')))
        self.assertEqual(base.tree(inner), before)
        self.assertEqual(self.manifest(anon)['studies'], {})
        with self.assertRaises(hvc.OtherCollection):
            self.lib.check_all_listed(anon)

    def test_paths_that_no_line_of_the_tree_has(self):
        for into in ('../out', '..', '/x', 'a/b/c/d', 'annotations'):
            with self.assertRaises(ValueError):
                self.lib.copy_plan(self.cid, self.kim, self.src, into=into)
        with self.assertRaises(ValueError):
            self.lib.make_folder(self.src, '../out', 'made')
        os.makedirs(os.path.join(self.tmp, 'out'))
        self.assertFalse(self.lib.drop_sub(self.cid, '../../out'))
        self.assertTrue(os.path.isdir(os.path.join(self.tmp, 'out')))

    def test_only_its_own_folders_go_with_one(self):
        a = self.lib.make_sub(self.cid, '', 'A')
        b = self.lib.make_sub(self.cid, a, 'B')
        os.makedirs(os.path.join(self.path, a, 'by hand'))
        self.assertTrue(self.lib.drop_sub(self.cid, a))
        self.assertEqual(self.lib.folders(self.cid), {})
        self.assertFalse(os.path.exists(os.path.join(self.path, b)))
        self.assertTrue(os.path.isdir(os.path.join(self.path, a, 'by hand')))

    def test_a_damaged_file_does_not_lose_them(self):
        a = self.lib.make_sub(self.cid, '', 'A')
        with open(os.path.join(self.path, 'collection.json'), 'w') as f:
            f.write('{')
        b = self.lib.make_sub(self.cid, '', 'B')
        self.assertEqual(self.lib.folders(self.cid), {a: 'A', b: 'B'})
        with open(os.path.join(self.path, 'collection.json'), 'w') as f:
            f.write('{')
        self.lib.scan_root(self.cid)
        self.assertEqual(sorted(self.manifest(self.cid)['folders']), [a, b])

    def test_files_without_uids(self):
        """Their IDs are in collection.json, by folder: also after a move, on another PC."""
        folder = os.path.join(self.data, 'none')
        for n in range(3):
            write_file(os.path.join(folder, f'{n}.dcm'), study_uid='', series_uid='', instance_number=n + 1,
                       patient_name='NONE')
        self.lib.scan_root(self.src)
        uid = next(u for u in self.studies() if u.startswith('x2-'))
        a, b = (self.lib.make_sub(self.cid, '', n) for n in 'AB')
        self.put(uid, a)
        self.assertEqual(self.where(uid), a)
        self.lib.move_copies(self.cid, [uid], b)
        other = self.library('other')
        theirs = other.adopt_collection(self.path)[0]
        other.scan_root(theirs)
        self.assertEqual(self.where(uid, other, theirs), b)

    def without_uids(self):
        """Images that have a UID each, and nothing that says which study they are of."""
        sops = sorted((f'1.2.3.{n}' for n in range(6)), key=hvc.file_name, reverse=True)
        for n, sop in enumerate(sops):                  # so that the first copy is not that of the first file
            write_file(os.path.join(self.data, 'none', f'{n}.dcm'), study_uid='', series_uid='', sop_uid=sop,
                       instance_number=n + 1, patient_id='P9')
        self.lib.scan_root(self.src)
        return next(u for u in self.studies() if u.startswith('x2-'))

    def test_a_move_that_was_cut_short_without_uids(self):
        """What makes the ID is in another order in the copy: a new one would be another study,
        without the memo, the fields and the annotations."""
        uid = self.without_uids()
        self.lib.set_purpose(self.cid, 'teaching')
        a, b = (self.lib.make_sub(self.cid, '', n) for n in 'AB')
        self.put(uid, a)
        self.lib.set_fields(self.cid, [uid], {'diagnosis': 'FNH'})
        self.lib.set_comment(uid, 'memo')
        self.lib.put_marks([hvm.new('text', uid, '1.2.3', 0, points=[[1, 2]], text='here')])
        self.lib.sync_collection(self.cid)

        def is_there(lib, cid, into):
            self.assertEqual(lib.studies_in(cid), [uid])
            self.assertEqual(self.where(uid, lib, cid), into)
            row = self.studies(lib)[uid]
            self.assertEqual((row['comment'], row['fields'][cid]), ('memo', {'diagnosis': 'FNH'}))
            self.assertEqual([m['text'] for m in lib.marks_of(uid)], ['here'])
        stop = sqlite3.OperationalError('the program ends here')
        into = b
        for n, what in enumerate((mock.patch.object(self.lib, '_writing', side_effect=stop),
                                  mock.patch.object(self.lib, '_recount', side_effect=stop),
                                  mock.patch.object(hvc, 'save_manifest', side_effect=OSError(28, 'full')))):
            with what, contextlib.suppress(sqlite3.OperationalError):
                self.lib.move_copies(self.cid, [uid], into)
            self.assertNotEqual(self.manifest(self.cid)['studies'][uid]['dir'].split('/')[0], into)
            if n != 1:                                  # another PC is first, or this one
                self.lib.scan_root(self.cid)
            other = self.library(f'other {n}')
            theirs = other.adopt_collection(self.path)[0]
            other.scan_root(theirs)
            is_there(other, theirs, into)
            self.lib.scan_root(self.cid)
            is_there(self.lib, self.cid, into)
            into = a if into == b else b
        # v4.9.6 has taken the sub-collection for the study's folder.
        man = self.manifest(self.cid)
        man['studies'][uid]['dir'] = man['studies'][uid]['dir'].split('/')[0]
        hvc.save_manifest(self.path, man)
        other = self.library('new')
        theirs = other.adopt_collection(self.path)[0]
        other.scan_root(theirs)
        is_there(other, theirs, b)
        self.assertEqual(list(self.manifest(self.cid)['studies']), [uid])

    def test_two_folders_with_the_name_of_the_one_that_moved(self):
        """The memo of one patient must not come to be on another: it goes by an image."""
        uid = self.without_uids()
        b = self.lib.make_sub(self.cid, '', 'B')
        self.put(uid)
        self.lib.set_comment(uid, 'memo')
        self.lib.sync_collection(self.cid)
        old = self.lib._study_dir(self.cid, uid)
        series = os.path.basename(os.path.dirname(self.lib.study_files(uid, self.cid)[0]))
        shutil.move(os.path.join(self.path, old), os.path.join(self.path, b, old))
        for n in (7, 8):
            write_file(os.path.join(self.path, 'second', series, f'{n}.dcm'), study_uid='', series_uid='',
                       sop_uid=f'1.2.3.{n}', patient_id='ANOTHER', instance_number=n)
        other = self.library('other')
        theirs = other.adopt_collection(self.path)[0]
        other.scan_root(theirs)
        found = {s['patient_id']: s for s in other.studies()}
        self.assertEqual({p: (s['n_images'], s['comment']) for p, s in found.items()},
                         {'P9': (6, 'memo'), 'ANOTHER': (2, '')})
        self.assertEqual(self.where(uid, other, theirs), b)
        # Up to v4.9.6 none was noted.  Then nothing tells which it is.
        man = self.manifest(self.cid)
        del man['studies'][uid]['images']
        man['studies'][uid]['dir'] = old
        hvc.save_manifest(self.path, man)
        third = self.library('third')
        theirs = third.adopt_collection(self.path)[0]
        for _n in range(2):
            third.scan_root(theirs)
            self.assertEqual({s['comment'] for s in third.studies()}, {''})
        self.assertEqual(self.manifest(self.cid)['studies'][uid]['memo'], 'memo')       # not lost

    def test_another_patient_while_the_one_that_is_meant_is_away(self):
        """The folder of a series has the same name, and its images may, too."""
        uid = self.without_uids()
        self.put(uid)
        self.lib.set_comment(uid, 'memo')
        self.lib.sync_collection(self.cid)
        old = os.path.join(self.path, self.lib._study_dir(self.cid, uid))
        paths = self.lib.study_files(uid, self.cid)
        series, away = paths[0].split(os.sep)[-2], os.path.join(self.tmp, 'away')
        for n, (sop, names) in enumerate((('1.2.4', ('7.dcm', '8.dcm')),
                                          ('1.2.3.0', [os.path.basename(p) for p in paths[:2]]))):
            for is_link in (False, True):
                shutil.move(old, away)
                if is_link:
                    self.link(old, away)
                second = os.path.join(self.path, f'second {n} {is_link}')
                for k, other_name in enumerate(names):
                    write_file(os.path.join(second, series, other_name), study_uid='', series_uid='',
                               sop_uid=sop, patient_id='ANOTHER', instance_number=k + 1)
                other = self.library(f'other {n} {is_link}')
                theirs = other.adopt_collection(self.path)[0]
                libs = (other, theirs), (self.lib, self.cid)
                for lib, cid in libs:
                    lib.scan_root(cid)
                    self.assertEqual([(s['patient_id'], s['comment']) for s in lib.studies()
                                      if cid in dict(s['locations'])], [('ANOTHER', '')])
                if is_link:
                    os.rmdir(old) if os.name == 'nt' else os.remove(old)
                shutil.move(away, old)
                for lib, cid in libs * 2:
                    lib.scan_root(cid)
                    self.assertEqual({s['patient_id']: (s['n_images'], s['comment']) for s in lib.studies()
                                      if cid in dict(s['locations'])}, {'P9': (6, 'memo'), 'ANOTHER': (2, '')})
                    self.assertIn(uid, lib.studies_in(cid))
                shutil.rmtree(second)
                self.lib.scan_root(self.cid)

    def test_another_patient_in_its_very_place(self):
        uid = self.without_uids()
        self.put(uid)
        self.lib.set_comment(uid, 'memo')
        self.lib.sync_collection(self.cid)
        folder = os.path.dirname(self.lib.study_files(uid, self.cid)[0])
        shutil.move(folder, os.path.join(self.tmp, 'away'))
        write_file(os.path.join(folder, '7.dcm'), study_uid='', series_uid='', sop_uid='1.2.4', patient_id='ANOTHER')
        other = self.library('other')
        libs = (other, other.adopt_collection(self.path)[0]), (self.lib, self.cid)

        def found(lib, cid):
            lib.scan_root(cid)
            return {s['patient_id']: s['comment'] for s in lib.studies() if cid in dict(s['locations'])}
        for lib, cid in libs * 2:
            self.assertEqual(found(lib, cid), {'ANOTHER': ''})
        shutil.rmtree(folder)
        shutil.move(os.path.join(self.tmp, 'away'), folder)
        for lib, cid in libs * 2:
            self.assertEqual(found(lib, cid), {'P9': 'memo'})

    def noted(self, n=6, name='FIRST', **tags):
        """A study without UIDs in the collection, with something of every kind entered
        -> its ID, the folder of its series, and the names of its files."""
        shutil.rmtree(os.path.join(self.data, name), ignore_errors=True)
        for k in range(n):
            write_file(os.path.join(self.data, name, f'{k}.dcm'), study_uid='', series_uid='', sop_uid=f'1.2.{n}.{k}',
                       patient_name=name, instance_number=k + 1, **tags)
        self.lib.scan_root(self.src)
        uid = next(u for u, s in self.studies().items() if u.startswith('x2-') and s['patient_name'] == name)
        self.put(uid)
        self.lib.set_purpose(self.cid, 'teaching')
        self.lib.set_comment(uid, 'memo')
        self.lib.set_fields(self.cid, [uid], {'diagnosis': 'FNH'})
        self.lib.put_marks([hvm.new('text', uid, f'1.2.{n}.0', 0, points=[[1, 2]], text='here')])
        self.lib.sync_collection(self.cid)
        folder = os.path.dirname(self.lib.study_files(uid, self.cid)[0])
        return uid, folder, sorted(os.listdir(folder))

    @staticmethod
    def of_another(folder, names, patient_id='P-2', sop='1.7', **tags):
        for k, name in enumerate(names):
            write_file(os.path.join(folder, name), study_uid='', series_uid='', sop_uid=f'{sop}.{k}',
                       patient_id=patient_id, patient_name='SECOND', instance_number=k + 1, **tags)

    def listed(self, lib, cid):
        """What is listed in the collection: {(name, images, memo, diagnosis, annotations)}, after a scan."""
        lib.scan_root(cid)
        return {(s['patient_name'], sum(p.startswith(lib.root_path(cid)) for p in lib.study_files(uid, cid)),
                 s['comment'], s['fields'].get(cid, {}).get('diagnosis', ''), len(lib.marks_of(uid)))
                for uid, s in self.studies(lib).items() if cid in dict(s['locations'])}

    def anew(self):
        lib = self.library(f'new {len(os.listdir(self.tmp))}')
        return lib, lib.adopt_collection(self.path)[0]

    def test_another_patient_in_its_place_with_a_name_in_common(self):
        """The place and the name of a file do not say whose it is: its content does."""
        for n, tags, how in ((1, {}, ''), (2, {}, ''), (5, {}, ''), (5, {}, 'sop'), (5, {'patient_id': ''}, ''),
                             (5, {}, 'shut'), (5, {}, 'no images'), (5, {'patient_id': ''}, 'no images')):
            with self.subTest(n=n, how=how, tags=tags):
                uid, folder, names = self.noted(n, f'FIRST {n} {how} {len(tags)}', **tags)
                name = self.studies()[uid]['patient_name']
                libs = [(self.lib, self.cid)] if how == 'no images' else [(self.lib, self.cid), self.anew()]
                for lib, cid in libs[1:]:
                    lib.scan_root(cid)
                if how == 'no images':                          # up to v4.9.6
                    man = self.manifest(self.cid)
                    del man['studies'][uid]['images']
                    hvc.save_manifest(self.path, man)
                before = self.manifest(self.cid)['studies'][uid]
                shutil.move(folder, away := os.path.join(self.tmp, 'away'))
                self.of_another(folder, [names[0], *(f'{k}.dcm' for k in range(1, n))], tags.get('patient_id', 'P-2'),
                                sop=f'1.2.{n}' if how == 'sop' else '1.7')
                other = os.path.join(self.path, 'other')
                os.makedirs(other, exist_ok=True)
                libs.append(self.anew())
                with self.shut('other') if how == 'shut' else contextlib.nullcontext():
                    for lib, cid in libs * 2:
                        self.assertEqual(self.listed(lib, cid), {('SECOND', n, '', '', 0)})
                now = self.manifest(self.cid)['studies'][uid]
                self.assertEqual({k: now[k] for k in ('memo', 'fields')}, {k: before[k] for k in ('memo', 'fields')})
                self.assertEqual(now.get('images'), before.get('images'))
                shutil.rmtree(folder)
                shutil.move(away, folder)
                for lib, cid in [*libs, self.anew()]:
                    self.assertEqual(self.listed(lib, cid), {(name, n, 'memo', 'FNH', 1)})
                    self.assertEqual(lib.studies_in(cid), [uid])
                shutil.rmtree(os.path.dirname(folder))
                self.lib.scan_root(self.cid)

    def test_an_image_of_another_patient_in_the_folder_that_moved(self):
        for n, tags in ((5, {}), (5, {'patient_id': ''}), (2, {}), (1, {})):
            for name in ('0.dcm', 'zz.dcm'):
                with self.subTest(n=n, name=name, tags=tags):
                    uid, folder, names = self.noted(n, f'FIRST {n} {name} {len(tags)}', **tags)
                    ours = self.studies()[uid]['patient_name'], n, 'memo', 'FNH', 1
                    libs = (self.lib, self.cid), self.anew()
                    moved = os.path.join(self.path, 'moved')
                    os.rename(os.path.dirname(folder), moved)
                    self.of_another(os.path.join(moved, os.path.basename(folder)), [name], tags.get('patient_id', 'P-2'))
                    for lib, cid in [*libs * 2, self.anew()]:
                        self.assertEqual(self.listed(lib, cid), {ours, ('SECOND', 1, '', '', 0)})
                    shutil.rmtree(moved)
                    self.lib.scan_root(self.cid)

    def test_one_image_was_replaced_in_the_folder_that_moved(self):
        """One that was noted, then it is not certain any more that this is the study; or another one."""
        for k, memo in ((1, 'memo'), (2, '')):
            uid, folder, names = self.noted(5, f'FIRST {k}')
            self.assertEqual(names[k] in self.manifest(self.cid)['studies'][uid]['images'][os.path.basename(folder)],
                             not memo)
            moved = os.path.join(self.path, 'moved')
            os.rename(os.path.dirname(folder), moved)
            self.of_another(os.path.join(moved, os.path.basename(folder)), [names[k]])
            for lib, cid in ((self.lib, self.cid), self.anew()) * 2:
                self.assertEqual({(name, n, m) for name, n, m, *_ in self.listed(lib, cid)},
                                 {(f'FIRST {k}', 4, memo), ('SECOND', 1, '')})
            self.assertEqual(self.manifest(self.cid)['studies'][uid]['memo'], 'memo')
            shutil.rmtree(moved)
            self.lib.scan_root(self.cid)

    def test_the_folder_that_moved_comes_piece_by_piece(self):
        """What came first is a study by then.  The rest joins it: the study is not in two."""
        uid, folder, names = self.noted(5)
        lib, cid = self.anew()
        lib.scan_root(cid)
        moved = os.path.join(self.path, 'moved', os.path.basename(folder))
        shutil.move(os.path.join(folder, names[-1]), self.tmp)
        os.renames(folder, moved)
        libs = (self.lib, self.cid), (lib, cid)
        for one in libs * 2:
            self.assertEqual(self.listed(*one), {('FIRST', 4, '', '', 0)})
        shutil.move(os.path.join(self.tmp, names[-1]), moved)
        for one in libs * 2:
            self.assertEqual(self.listed(*one), {('FIRST', 5, '', '', 0)})
        self.assertEqual(self.manifest(self.cid)['studies'][uid]['memo'], 'memo')
        for _n in range(2):                             # taken off the list and added again
            self.assertEqual(self.listed(*self.anew()), {('FIRST', 5, 'memo', 'FNH', 1)})
        # The other PC was not looking before all of it was there: its entry is for this place now.
        uid, folder, names = self.noted(5, 'NEXT')
        moved = os.path.join(self.path, 'next', os.path.basename(folder))
        shutil.move(os.path.join(folder, names[-1]), self.tmp)
        os.renames(folder, moved)
        self.assertIn(('NEXT', 4, '', '', 0), self.listed(lib, cid))
        shutil.move(os.path.join(self.tmp, names[-1]), moved)
        for _n in range(2):
            self.assertIn(('NEXT', 5, 'memo', 'FNH', 1), self.listed(self.lib, self.cid))
            self.assertIn(('NEXT', 5, '', '', 0), found := self.listed(lib, cid))
            self.assertEqual(len(found), 2)
        self.assertIn(('NEXT', 5, 'memo', 'FNH', 1), self.listed(*self.anew()))

    def test_one_patient_under_two_names(self):
        """One study in the folder, so one in the collection: also when it is read again, listed
        anew, or moved, in whatever order the names come."""
        korean = ('HONG GILDONG', '홍길동', 'HONG^GIL DONG', 'HONG GILDONG')
        for names, (patient_id, birth), (is_noted, sop) in itertools.product(
                (korean, ('KIM^SUJIN', 'GIM^SOOJIN'), ('HONG^GILDONG', *['HONG^GIL^DONG'] * 4), ('', *['HONG^GILDONG'] * 4)),
                (('P-9', ''), ('', ''), ('', '19700101')), ((True, '1.2'), (False, '1.2'), (False, ''))):
            for order in names, names[::-1]:
                with self.subTest(names=order, patient_id=patient_id, birth=birth, is_noted=is_noted, sop=sop):
                    sops = sorted((f'1.2.{k}' for k in range(len(order))), key=hvc.file_name)
                    for k, name in enumerate(order):
                        path = os.path.join(self.data, 'names', f'{k}.dcm')
                        write_file(path, study_uid='', series_uid='', birth_date=birth, patient_id=patient_id,
                                   patient_name=name, instance_number=k + 1, sop_uid=sops[k])
                        if not sop:
                            ds = pydicom.dcmread(path)
                            del ds.SOPInstanceUID
                            ds.save_as(path)
                    self.lib.scan_root(self.src)
                    uid = next(u for u in self.studies() if u.startswith('x2-'))
                    self.put(uid)
                    self.lib.set_comment(uid, 'memo')
                    self.lib.sync_collection(self.cid)
                    if not is_noted:                            # up to v4.9.6
                        man = self.manifest(self.cid)
                        del man['studies'][uid]['images']
                        hvc.save_manifest(self.path, man)
                    folder = os.path.dirname(os.path.dirname(self.lib.study_files(uid, self.cid)[0]))

                    def look(*libs):
                        for lib, cid in libs:
                            self.assertEqual({(n, memo) for _p, n, memo, *_ in self.listed(lib, cid)}, {(len(order), 'memo')})
                            self.assertEqual(lib.studies_in(cid), [uid])
                    if not is_noted:
                        look(self.anew())
                    for path in Path(folder).rglob('*.dcm'):
                        os.utime(path, (1, 1))
                    look((self.lib, self.cid), self.anew())
                    os.rename(folder, folder := os.path.join(self.path, 'moved'))
                    look((self.lib, self.cid), self.anew())
                    for away in folder, os.path.join(self.data, 'names'):
                        shutil.rmtree(away)
                    self.lib.scan_root(self.cid)
                    self.lib.scan_root(self.src)

    def of_two_series(self, folder, first, second, patient_id, birth, n=3):
        """A study without an ID, of eight images: up to the n-th in one series, the rest in
        another, whose files have another name -> its ID.  The first copy is of the last."""
        sops = sorted((f'1.5.{k}' for k in range(8)), key=hvc.file_name, reverse=True)
        for k, sop in enumerate(sops):
            write_file(os.path.join(self.data, folder, f'{k}.dcm'), study_uid='', series_uid=f'1.2.33.{1 + (k >= n)}',
                       series_number=1 + (k >= n), instance_number=k + 1, sop_uid=sop, patient_id=patient_id,
                       patient_name=second if k >= n else first, birth_date=birth)
        self.lib.scan_root(self.src)
        (uid, n), = [(u, s['n_images']) for u, s in self.studies().items() if u.startswith('x2-')]
        self.assertEqual(n, 8)
        return uid

    def test_two_series_with_a_name_each(self):
        """One study in its folder, so one in the collection, wherever it is read, and whatever
        version has put it there.  A file of somebody else in it is none of it."""
        self.lib.set_purpose(self.cid, 'teaching')
        self.lib.make_sub(self.cid, '', 'A')
        for first, second, patient_id, birth in (
                ('HONG^GILDONG', '홍길동', 'P-9', '19700101'), ('홍길동', 'HONG^GILDONG', 'P-9', ''),
                ('KIM^SUJIN', 'GIM^SOOJIN', 'P-9', ''), ('HONG^GILDONG', 'HONG^GIL^DONG', '', ''),
                ('HONG^GILDONG', '', 'P-9', '19700101'), ('', 'HONG^GILDONG', 'P-9', '19700101')):
            for is_noted in (True, False):
                with self.subTest(first=first, second=second, patient_id=patient_id, is_noted=is_noted):
                    uid = self.of_two_series('two', first, second, patient_id, birth)
                    self.put(uid)
                    self.lib.set_comment(uid, 'memo')
                    self.lib.set_fields(self.cid, [uid], {'diagnosis': 'FNH'})
                    self.lib.put_marks([hvm.new('text', uid, '1.5.0', 0, points=[[1, 2]], text='here')])
                    self.lib.sync_collection(self.cid)
                    if not is_noted:                            # up to v4.9.6
                        man = self.manifest(self.cid)
                        del man['studies'][uid]['images'], man['studies'][uid]['patients']
                        hvc.save_manifest(self.path, man)

                    def look(*libs, others=0):
                        for lib, cid in libs:
                            found = sorted((n, memo, dx, marks > 0)
                                           for _name, n, memo, dx, marks in self.listed(lib, cid))
                            self.assertEqual(found, [(1, '', '', False)] * others + [(8, 'memo', 'FNH', True)])
                            self.assertEqual([len(s['files']) for s in lib.export_plan(uid, cid)['series']], [3, 5])
                    look(self.anew(), (self.lib, self.cid), self.anew())
                    self.lib.move_copies(self.cid, [uid], 'A')
                    look((self.lib, self.cid), self.anew())
                    for path in self.lib.study_files(uid, self.cid):
                        os.utime(path, (1, 1))
                    look((self.lib, self.cid), self.anew())
                    for k, folder in enumerate({os.path.dirname(p) for p in self.lib.study_files(uid, self.cid)}):
                        write_file(os.path.join(folder, 'by hand.dcm'), study_uid='', series_uid='1.2.33.9',
                                   sop_uid=f'1.7.{k}', patient_id='P-2', patient_name=second)
                    look((self.lib, self.cid), self.anew(), (self.lib, self.cid), others=1)         # (alike)
                    self.assertEqual(self.manifest(self.cid)['studies'][uid]['memo'], 'memo')
                    for away in os.path.join(self.path, 'A', self.lib._study_dir(self.cid, uid).rpartition('/')[2]), (
                            os.path.join(self.data, 'two')):
                        shutil.rmtree(away)
                    self.lib.scan_root(self.cid)
                    self.lib.scan_root(self.src)

    def test_the_file_with_the_name_of_the_study_was_not_copied_at_first(self):
        """The others have their name in another way: the study is the same before and after."""
        self.lib.set_purpose(self.cid, 'teaching')
        for first, second in (('HONG^GILDONG', '홍길동'), ('홍길동', 'HONG^GILDONG'), ('HONG^GILDONG', '')):
            for n in (1, 7):
                with self.subTest(first=first, second=second, n=n):
                    uid = self.of_two_series('two', first, second, 'P-9', '19700101', n)
                    plan = self.lib.copy_plan(self.cid, uid, self.src)
                    self.assertEqual({name.replace(' ', '^') for _id, name, _birth in plan['patients']}, {first, second})
                    os.rename(path := os.path.join(self.data, 'two', '0.dcm'), path + '.away')
                    res = self.lib.copy_into(self.cid, [plan])
                    self.assertEqual((res['new'], res['failed']), (7, 1))
                    os.rename(path + '.away', path)
                    self.assertEqual({k for _p, k, *_ in self.listed(self.lib, self.cid)}, {7})
                    self.assertEqual(self.lib.studies_in(self.cid), [uid])
                    self.lib.set_fields(self.cid, [uid], {'diagnosis': 'FNH'})
                    self.lib.sync_collection(self.cid)
                    look = [self.anew()]
                    self.assertEqual({(k, dx) for _p, k, _memo, dx, _m in self.listed(*look[0])}, {(7, 'FNH')})
                    self.put(uid)
                    for lib, cid in (*look, (self.lib, self.cid), self.anew()):
                        self.assertEqual({(k, dx) for _p, k, _memo, dx, _m in self.listed(lib, cid)}, {(8, 'FNH')})
                        self.assertEqual(lib.studies_in(cid), [uid])
                    for away in os.path.join(self.path, self.lib._study_dir(self.cid, uid)), os.path.join(self.data, 'two'):
                        shutil.rmtree(away)
                    self.lib.scan_root(self.cid)
                    self.lib.scan_root(self.src)

    def test_an_image_that_was_put_there_before_the_rest_was_copied(self):
        """By hand, of another patient, or of one with the same name: what was entered is not
        for it, and the study is not in two."""
        for how in ('refill', 'refill after a scan', 'instead'):
            for name, patient_id, birth in (('SECOND', 'P-2', ''), ('', 'P-2', ''), ('', '', '19860420')):
                for file in ('0.dcm', 'zz.dcm'):
                    with self.subTest(how=how, name=name, patient_id=patient_id, file=file):
                        first = f'FIRST {how[-4:]} {len(name)} {patient_id} {file}'
                        uid, folder, names = self.noted(5, first, patient_id='P-1' if patient_id else '', birth_date='19700101')
                        theirs = dict(study_uid='', series_uid='', sop_uid='1.7', patient_name=name or first,
                                      patient_id=patient_id, birth_date=birth)
                        os.remove(os.path.join(folder, names[3]))
                        write_file(os.path.join(folder, file), **theirs)
                        if how == 'refill after a scan':
                            self.lib.scan_root(self.cid)
                        with mock.patch.object(self.lib, 'scan_root'):
                            self.assertEqual(self.copy(self.cid, uid, self.src)['new'], 1)
                        ours = {(first, 5, 'memo', 'FNH', 1)}
                        if how == 'instead':                    # the PC stopped, and then all was replaced
                            shutil.rmtree(folder)
                            write_file(os.path.join(folder, file), **theirs)
                            ours = set()
                        self.assertEqual(self.manifest(self.cid)['studies'][uid].get('images'), {})
                        for lib, cid in ((self.lib, self.cid), self.anew()) * 2:
                            self.assertEqual(self.listed(lib, cid), ours | {(name or first, 1, '', '', 0)})
                        self.assertEqual(self.manifest(self.cid)['studies'][uid]['memo'], 'memo')
                        shutil.rmtree(os.path.dirname(folder))
                        self.lib.scan_root(self.cid)

    def test_a_series_that_does_not_say_whose_it_is(self):
        """The other one does, and a file of somebody else in it is not of that study."""
        for k in range(8):
            write_file(os.path.join(self.data, 'half', f'{k}.dcm'), study_uid='', series_uid=f'1.2.34.{k // 3}',
                       series_number=k // 3, instance_number=k + 1, sop_uid=f'1.7.{k}', patient_id='',
                       patient_name='FIRST' if k < 3 else '', birth_date='19750505' if k < 3 else '')
        self.lib.scan_root(self.src)
        uid = next(u for u in self.studies() if u.startswith('x2-'))
        self.put(uid)
        self.lib.set_comment(uid, 'memo')
        self.lib.sync_collection(self.cid)
        self.assertEqual(self.manifest(self.cid)['studies'][uid]['patients'], [['', '', ''], ['', 'FIRST', '19750505']])
        first = next(p.parent for p in Path(self.path).rglob('*.dcm') if pydicom.dcmread(p).PatientName == 'FIRST')
        write_file(str(first / 'x.dcm'), study_uid='', series_uid='', sop_uid='1.8.1', patient_id='',
                   patient_name='OTHER', birth_date='19810101')
        for lib, cid in (self.lib, self.cid), self.anew():
            lib.scan_root(cid)
            rows = [r for r in self.studies(lib).values() if cid in dict(r['locations'])]
            self.assertEqual(sorted((r['patient_name'], dict(r['locations'])[cid], r['comment']) for r in rows),
                             [('FIRST', 8, 'memo'), ('OTHER', 1, '')])

    def test_another_patient_where_one_without_a_name_was_copied(self):
        """The PC stopped before the scan.  Nothing says that they are two, and nothing that
        what is there now is what was copied."""
        for k in range(3):
            write_file(os.path.join(self.data, 'none', f'{k}.dcm'), study_uid='', series_uid='', sop_uid=f'1.6.{k}',
                       patient_id='', patient_name='', birth_date='', instance_number=k + 1)
        self.lib.scan_root(self.src)
        uid = next(u for u in self.studies() if u.startswith('x2-'))
        self.lib.copy_into(self.cid, [self.lib.copy_plan(self.cid, uid, self.src)])
        man = self.manifest(self.cid)
        self.assertEqual([man['studies'][uid][k] for k in ('patients', 'images')], [[['', '', '']], {}])
        man['studies'][uid]['memo'] = 'memo'
        hvc.save_manifest(self.path, man)
        (folder,) = {str(p.parent) for p in Path(self.path).rglob('*.dcm')}
        self.assertEqual(self.listed(*self.anew()), {('', 3, 'memo', '', 0)})
        hvc.save_manifest(self.path, man)
        shutil.rmtree(folder)
        self.of_another(folder, ['0.dcm', '1.dcm'], '', birth_date='')
        for lib, cid in ((self.lib, self.cid), self.anew()) * 2:
            self.assertEqual(self.listed(lib, cid), {('SECOND', 2, '', '', 0)})
        self.assertEqual(self.manifest(self.cid)['studies'][uid]['memo'], 'memo')

    def test_one_that_was_not_noted_is_of_another_patient(self):
        """Of the same size, so that the ID made for the folder would be the same again."""
        for name, birth in ('OTHRS', '19860420'), ('FIRST', '19860420'), ('OTHRS', '19700101'), ('OTHRS', ''):
            for is_moved in (False, True):
                with self.subTest(name=name, birth=birth, is_moved=is_moved):
                    sops = sorted((f'1.4.{k}' for k in range(5)), key=hvc.file_name)
                    for k, sop in enumerate(sops):              # (in the same order as the names of the copies)
                        write_file(os.path.join(self.data, 'x', f'{k}.dcm'), study_uid='', series_uid='', sop_uid=sop,
                                   patient_name='FIRST', patient_id='', birth_date='19700101' if birth else '',
                                   instance_number=k + 1)
                    self.lib.scan_root(self.src)
                    uid = next(u for u in self.studies() if u.startswith('x2-'))
                    self.put(uid)
                    self.lib.set_comment(uid, 'memo')
                    self.lib.sync_collection(self.cid)
                    folder = os.path.dirname(self.lib.study_files(uid, self.cid)[0])
                    if is_moved:
                        os.rename(os.path.dirname(folder), os.path.join(self.path, 'moved'))
                        folder = os.path.join(self.path, 'moved', os.path.basename(folder))
                    path = os.path.join(folder, sorted(os.listdir(folder))[1])
                    size = os.path.getsize(path)
                    write_file(path, study_uid='', series_uid='', sop_uid='1.7.1', patient_name=name, patient_id='',
                               birth_date=birth, instance_number=2)
                    self.assertEqual(os.path.getsize(path), size)
                    for lib, cid in ((self.lib, self.cid), self.anew()) * 2:
                        found = {(n, memo) for _p, n, memo, *_ in self.listed(lib, cid)}
                        self.assertEqual(found, {(4, 'memo'), (1, '')})
                    for away in os.path.dirname(folder), os.path.join(self.data, 'x'):
                        shutil.rmtree(away)
                    self.lib.scan_root(self.cid)
                    self.lib.scan_root(self.src)

    def test_a_blank_slice_that_two_patients_share(self):
        """In data that was stripped of everything the first ones can be the same, byte for byte."""
        blank, *others = sorted((f'1.9.{n}' for n in range(7)), key=hvc.file_name)

        def write(folder, sops):
            for sop in sops:
                write_file(os.path.join(folder, hvc.file_name(sop)), study_uid='', series_uid='', sop_uid=sop,
                           patient_id='', patient_name='', birth_date='')
        write(os.path.join(self.data, 'none'), [blank, *others[:4]])
        self.lib.scan_root(self.src)
        uid = next(u for u in self.studies() if u.startswith('x2-'))
        self.put(uid)
        self.lib.set_comment(uid, 'memo')
        self.lib.sync_collection(self.cid)
        folder = os.path.dirname(self.lib.study_files(uid, self.cid)[0])
        shutil.move(os.path.dirname(folder), os.path.join(self.tmp, 'away'))
        write(second := os.path.join(self.path, 'second', os.path.basename(folder)), [blank, *others[4:]])
        same = hvc.file_name(blank)
        self.assertEqual(hvm.content_id(os.path.join(second, same)),
                         hvm.content_id(os.path.join(self.tmp, 'away', os.path.basename(folder), same)))
        self.assertIn(same, self.manifest(self.cid)['studies'][uid]['images'][os.path.basename(folder)])
        other = self.library('other')
        other.scan_root(other.adopt_collection(self.path)[0])
        self.assertEqual([(s['n_images'], s['comment']) for s in other.studies()], [(3, '')])

    def test_the_images_that_were_noted_are_there_no_more(self):
        uid = self.without_uids()
        self.put(uid)

        def images():
            return self.manifest(self.cid)['studies'][uid]['images']
        (sdir, noted), = images().items()
        folder = os.path.join(self.path, self.lib._study_dir(self.cid, uid), sdir)
        names = sorted(os.listdir(folder))
        self.assertEqual(sorted(noted), [names[0], names[3], names[5]])
        os.remove(os.path.join(folder, names[0]))
        self.lib.scan_root(self.cid)
        self.assertEqual(images()[sdir], {n: hvm.content_id(os.path.join(folder, n)) for n in (
            names[1], names[3], names[5])})
        with mock.patch.object(hvm, 'content_id', side_effect=AssertionError('read again')):
            self.lib.scan_root(self.cid)
        # Copied again: that one may be replaced.
        with mock.patch.object(self.lib, 'scan_root'):
            self.copy(self.cid, uid, self.src)
        self.assertEqual(images(), {})
        self.lib.scan_root(self.cid)
        self.assertEqual(images(), {sdir: noted})

    def test_nor_when_one_of_them_cannot_be_looked_into(self):
        """Then the other one looks like the only one there is."""
        uid = self.without_uids()
        a, b = (self.lib.make_sub(self.cid, '', n) for n in 'AB')
        self.put(uid, a)
        self.lib.set_comment(uid, 'memo')
        self.lib.sync_collection(self.cid)
        old = self.lib._study_dir(self.cid, uid)
        series = os.path.basename(os.path.dirname(self.lib.study_files(uid, self.cid)[0]))
        shutil.move(os.path.join(self.path, old), os.path.join(self.path, b, 'moved'))
        for n in (7, 8):
            write_file(os.path.join(self.path, a, 'second', series, f'{n}.dcm'), study_uid='', series_uid='',
                       sop_uid=f'1.2.4.{n}', instance_number=n, patient_id='P10')
        other = self.library('other')
        theirs = other.adopt_collection(self.path)[0]
        with self.shut(os.sep + b):
            res = other.scan_root(theirs)
        self.assertEqual((other.studies_in(theirs), res['added'], res['unopened']), ([], 0, 3))
        for lib, cid in ((other, theirs), (self.lib, self.cid)):
            lib.scan_root(cid)
            uids = lib.studies_in(cid)
            self.assertEqual(sorted(len(lib.study_files(u, cid)) for u in uids), [2, 6])
            for u in uids:
                people = {str(pydicom.dcmread(p).PatientID) for p in lib.study_files(u, cid)}
                self.assertEqual(len(people), 1)
                self.assertFalse(people == {'P10'} and self.studies(lib)[u]['comment'])
        self.assertEqual(self.manifest(self.cid)['studies'][uid]['memo'], 'memo')

    def test_a_folder_copied_by_hand_is_another_study(self):
        uid = self.without_uids()
        self.put(uid)
        folder = self.lib._study_dir(self.cid, uid)
        shutil.copytree(os.path.join(self.path, folder), os.path.join(self.path, 'again', folder))
        self.lib.scan_root(self.cid)
        self.assertEqual(len(self.lib.studies_in(self.cid)), 2)
        self.assertEqual(self.where(uid), '')

    def test_collection_json_cannot_be_written_after_a_move(self):
        a = self.lib.make_sub(self.cid, '', 'A')
        self.put(self.kim)
        with mock.patch.object(hvc, 'save_manifest', side_effect=OSError(28, 'No space left on device')):
            self.assertEqual(self.lib.move_copies(self.cid, [self.kim], a), ([self.kim], []))
        self.assertTrue(self.lib.sync_collection(self.cid))
        self.assertEqual(self.where(self.kim), a)

    def test_what_is_not_known_is_not_taken_out(self):
        self.put(self.kim)
        folder = os.path.join(self.path, self.lib._study_dir(self.cid, self.kim))
        os.makedirs(os.path.join(folder, 'theirs'))
        real = os.scandir

        def refused(path):
            if not isinstance(path, int) and str(path).endswith('theirs'):
                raise PermissionError(13, 'Access is denied')
            return real(path)
        with mock.patch.object(os, 'scandir', refused), self.assertRaises(PermissionError):
            self.lib.trash_list(self.cid, self.kim)
        self.assertEqual(self.lib.trash_list(self.cid, self.kim), [folder])
        with open(os.path.join(folder, 'theirs', 'notes.txt'), 'w'):       # stays, the files go one by one
            pass
        self.assertEqual(sorted(self.lib.trash_list(self.cid, self.kim)),
                         sorted(self.lib.study_files(self.kim, self.cid)))
        os.remove(self.lib.study_files(self.kim, self.cid)[0])             # a file fewer than in the index
        with self.assertRaises(hv_library.Behind):
            self.lib.trash_list(self.cid, self.kim)
        self.lib.scan_root(self.cid)
        self.assertEqual(len(self.lib.trash_list(self.cid, self.kim)), 6)

    def test_images_that_the_index_has_not_seen(self):
        """A folder could not be read when the collection was scanned.  Taken out by what is
        known, the rest would stay without the memo, the fields and the annotations."""
        self.put(self.kim)
        self.lib.set_comment(self.kim, 'memo')
        self.lib.sync_collection(self.cid)
        other = self.library('other')
        theirs = other.adopt_collection(self.path)[0]
        real = os.scandir
        kept = os.path.basename(os.path.dirname(self.lib.study_files(self.kim, self.cid)[-1]))

        def refused(path):
            if not isinstance(path, int) and str(path).endswith(kept):
                raise PermissionError(13, 'Access is denied', path)
            return real(path)
        with mock.patch.object(os, 'scandir', refused):
            res = other.scan_root(theirs)
        self.assertEqual((res['files'], res['unopened'], other.setting(f'whole:{theirs}')), (3, 1, ''))
        with self.assertRaises(hv_library.Behind):
            other.trash_list(theirs, self.kim)
        self.assertEqual(other.scan_root(theirs)['unopened'], 0)
        self.assertEqual(other.trash_list(theirs, self.kim), self.lib.trash_list(self.cid, self.kim))
        self.assertEqual(self.studies(other)[self.kim]['comment'], 'memo')

    def shut(self, *ends):
        """Meanwhile folders with these at the end of their paths cannot be listed."""
        real = os.scandir

        def refused(path):
            if not isinstance(path, int) and str(path).endswith(ends):
                raise PermissionError(13, 'Access is denied', path)
            return real(path)
        return mock.patch.object(os, 'scandir', refused)

    def test_nor_those_that_are_not_called_dcm(self):
        """Copied in by hand, as some CDs have them."""
        self.put(self.kim)
        self.lib.set_comment(self.kim, 'memo')
        self.lib.sync_collection(self.cid)
        folder = os.path.dirname(self.lib.study_files(self.kim, self.cid)[-1])
        for name in os.listdir(folder):
            os.rename(os.path.join(folder, name), os.path.join(folder, name[:-4]))
        other = self.library('other')
        theirs = other.adopt_collection(self.path)[0]
        with self.shut(os.path.basename(folder)):
            other.scan_root(theirs)
        self.assertEqual(len(other.study_files(self.kim, theirs)), 3)
        for look in (lambda: other.trash_list(theirs, self.kim), lambda: other.check_all_listed(theirs)):
            with self.assertRaises(hv_library.Behind):
                look()
        self.assertEqual(self.manifest(self.cid)['studies'][self.kim]['memo'], 'memo')
        with open(os.path.join(folder, 'notes.txt'), 'w'), self.shut(os.path.basename(folder)):
            with self.assertRaises(OSError):
                other.check_all_listed(theirs)
        other.scan_root(theirs)
        other.check_all_listed(theirs)
        self.assertEqual(len(other.trash_list(theirs, self.kim)), 7)           # (not the notes)
        os.makedirs(os.path.join(folder, '.hidden'))                           # as a NAS or a Mac leaves them
        with open(os.path.join(folder, '.hidden', 'x.dcm'), 'w'):
            pass
        other.check_all_listed(theirs)
        self.assertEqual(len(other.trash_list(theirs, self.kim)), 7)

    def test_other_images_under_the_same_names(self):
        """Somebody has put another study in the place of this one, in Explorer."""
        a = self.lib.make_sub(self.cid, '', 'A')
        for into in (a, ''):
            self.put(self.lee, into)
            files = self.lib.study_files(self.lee, self.cid)
            with open(files[0], 'rb') as f:
                was = f.read()
            for when in (1, 2):                    # another size; then only another time
                with open(files[0], 'wb') as f:
                    f.write(was + b'\0\0')
                os.utime(files[0], (when, when))
                self.assertTrue(self.lib.is_current(self.cid))
                with self.assertRaises(hv_library.Behind):
                    self.lib.trash_list(self.cid, self.lee)
                self.lib.scan_root(self.cid)
                self.assertEqual(len(self.lib.trash_list(self.cid, self.lee)), 1)
            shutil.rmtree(self.lib.trash_list(self.cid, self.lee)[0])
            self.lib.forget_copy(self.cid, self.lee)

    def test_a_scan_that_was_stopped_forgets_nothing(self):
        """Moved in Explorer: gone from where it was, and not read yet where it is."""
        b = self.lib.make_sub(self.cid, '', 'B')
        self.put(self.kim)
        self.lib.set_comment(self.kim, 'memo')
        self.lib.sync_collection(self.cid)
        old, stop = self.lib._study_dir(self.cid, self.kim), threading.Event()
        os.rename(os.path.join(self.path, old), os.path.join(self.path, b, old))

        def none(*_args, **_how):
            stop.set()
            return ()
        with mock.patch.object(hv_library, '_read_in_batches', none):
            self.assertTrue(self.lib.scan_root(self.cid, cancel=stop)['cancelled'])
        self.assertEqual(self.lib.studies_in(self.cid), [])
        self.assertTrue(self.lib.sync_collection(self.cid))
        self.assertEqual(self.manifest(self.cid)['studies'][self.kim]['memo'], 'memo')
        self.lib.scan_root(self.cid)
        self.assertEqual(self.where(self.kim), b)

    def test_what_was_taken_out_elsewhere_does_not_come_back(self):
        """Something is typed here before the scan: the list here still has the study."""
        self.put(self.kim)
        other = self.library('other')
        theirs = other.adopt_collection(self.path)[0]
        other.scan_root(theirs)
        for path in other.trash_list(theirs, self.kim):
            shutil.rmtree(path)
        other.forget_copy(theirs, self.kim)
        self.lib.put_marks([hvm.new('text', self.kim, '1.2.3', 0, points=[[1, 2]], text='here')])
        self.assertTrue(self.lib.sync_collection(self.cid))
        self.assertEqual(self.manifest(self.cid)['studies'], {})
        self.assertFalse(os.path.exists(os.path.join(self.path, 'annotations')))

    def test_the_sub_collection_was_deleted_meanwhile(self):
        a = self.lib.make_sub(self.cid, '', 'A')
        b = self.lib.make_sub(self.cid, '', 'B')
        self.put(self.lee, b)
        plan = self.lib.copy_plan(self.cid, self.kim, self.src, into=a)
        lees = self.lib.copy_plan(self.cid, self.lee, self.src, into=b)
        other = self.library('other')
        theirs = other.adopt_collection(self.path)[0]
        other.scan_root(theirs)
        other.drop_sub(theirs, a)
        res = self.lib.copy_into(self.cid, [plan])
        self.assertEqual((res['new'], res['error']), (0, 'the sub-collection is not there any more'))
        self.assertFalse(os.path.exists(os.path.join(self.path, a)))
        self.assertEqual(self.lib.folders(self.cid), {b: 'B'})
        self.assertIsNone(self.lib.copy_into(self.cid, [lees])['error'])

    def test_a_collection_that_cannot_be_listed(self):
        plan = self.lib.copy_plan(self.cid, self.kim, self.src)
        self.lib.set_setting(f'scanned:{self.cid}', '')
        real = os.scandir

        def refused(path):
            if path == self.path:
                raise PermissionError(13, 'Access is denied', path)
            return real(path)
        with mock.patch.object(os, 'scandir', refused):
            self.assertEqual(self.lib.copy_into(self.cid, [plan])['error'], 'the folder cannot be read')
        self.assertEqual(self.put(self.kim)['new'], 7)

    def test_not_known_is_not_up_to_date(self):
        """Neither collection.json nor a word of when it was scanned."""
        os.remove(os.path.join(self.path, 'collection.json'))
        with self.lib._conn() as conn:
            conn.execute("DELETE FROM meta WHERE key LIKE 'scanned:%'")
        self.assertFalse(self.lib.is_current(self.cid))
        self.lib.scan_root(self.cid)
        self.assertTrue(self.lib.is_current(self.cid))
        for text in ('[]', '"x"', '3', 'null'):
            with open(os.path.join(self.path, 'collection.json'), 'w') as f:
                f.write(text)
            self.assertFalse(self.lib.is_current(self.cid))
            self.assertTrue(self.lib.sync_collection(self.cid))
            self.assertEqual(self.manifest(self.cid)['name'], 'HCC')

    def test_an_entry_is_kept_when_the_study_has_moved_on(self):
        """Another PC moves it at the very moment that it is taken out here."""
        a = self.lib.make_sub(self.cid, '', 'A')
        self.put(self.kim, a)
        os.makedirs(os.path.join(self.path, 'B', 'kim'))
        man = self.manifest(self.cid)
        man['studies'][self.kim].update(dir='B/kim', memo='theirs')
        hvc.save_manifest(self.path, man)
        self.lib.forget_copy(self.cid, self.kim)
        self.assertEqual(self.manifest(self.cid)['studies'][self.kim]['memo'], 'theirs')

    def test_deidentified_copies(self):
        """One set of numbers for all of the collection."""
        cid = self.lib.create_anonymous('anon', self.home, 'HCC')
        a, b = (self.lib.make_sub(cid, '', n) for n in 'AB')
        for uid, into in ((self.kim, a), (self.lee, b)):
            self.put(uid, into, cid)
        copies = {s['patient_id']: s['study_uid'] for s in self.lib.studies() if dict(s['locations']).get(cid)}
        self.assertEqual(sorted(copies), ['HCC-001', 'HCC-002'])
        self.assertEqual([self.where(copies[c], cid=cid) for c in sorted(copies)], [a, b])
        self.assertEqual(self.lib.move_copies(cid, [copies['HCC-001']], b)[1], [])
        self.assertEqual(self.where(copies['HCC-001'], cid=cid), b)
        res = self.put(self.kim, a, cid)
        self.assertEqual((res['new'], res['old'], res['elsewhere']), (0, 7, 1))
        self.assertEqual(len(self.lib.linking_table(cid)), 2)

    def with_the_numbers(self, cid):
        """Another PC that has the key and the linking table so far -> (library, root id, id of the originals)."""
        other = self.library('numbers')
        other.import_from(self.lib.export_to(os.path.join(self.tmp, 'export', 'library.db')))
        ids = {r['path']: r['id'] for r in other.roots()}
        return other, ids[self.lib.root_path(cid)], ids[self.lib.root_path(self.src)]

    def codes(self, cid):
        return {(str(ds.StudyInstanceUID), str(ds.PatientID)) for ds in (
            pydicom.dcmread(os.path.join(d, n)) for d, _dirs, names in os.walk(self.lib.root_path(cid))
            for n in names if n.endswith('.dcm'))}

    def test_a_number_that_another_pc_is_about_to_use(self):
        """Its study is entered, and has no file yet: scanned at that moment, nothing here shows
        that there is one, neither then nor later."""
        cid = self.lib.create_anonymous('anon', self.home, 'HCC')
        other, theirs, src = self.with_the_numbers(cid)
        real = other.register_copy

        def register(*args):
            real(*args)
            self.lib.scan_root(cid)
        with mock.patch.object(other, 'register_copy', register):
            self.assertEqual(other.copy_into(theirs, [other.copy_plan(theirs, self.kim, src)])['new'], 7)
        self.assertTrue(self.lib.is_current(cid))
        self.assertEqual(self.lib.studies_in(cid), [])
        self.assertEqual(self.put(self.lee, cid=cid)['new'], 5)
        self.assertEqual(sorted(c for _uid, c in self.codes(cid)), ['HCC-001', 'HCC-002'])
        self.assertEqual([r[0] for r in self.lib.linking_table(cid)], ['HCC-002'])

    def test_two_pcs_give_the_same_number_at_the_same_moment(self):
        cid = self.lib.create_anonymous('anon', self.home, 'HCC')
        other, theirs, src = self.with_the_numbers(cid)
        real, first = hvc.save_manifest, [True]

        def save(*args):
            if first and first.pop():                       # it has been read here, and is about to be written
                other.copy_into(theirs, [other.copy_plan(theirs, self.kim, src)])
            return real(*args)
        with mock.patch.object(hvc, 'save_manifest', save):
            res = self.lib.copy_into(cid, [self.lib.copy_plan(cid, self.lee, self.src)])
        self.lib.scan_root(cid)
        self.assertEqual((res['new'], res['error']), (5, None))
        self.assertEqual(sorted(c for _uid, c in self.codes(cid)), ['HCC-001', 'HCC-002'])
        self.assertEqual([r[0] for r in self.lib.linking_table(cid)], ['HCC-002'])
        self.assertEqual(sorted(n[:7] for n in os.listdir(self.lib.root_path(cid)) if n[0] == 'H'),
                         ['HCC-001', 'HCC-002'])
        self.assertEqual(len(self.manifest(cid)['studies']), 2)

    def test_a_study_that_another_pc_has_numbered(self):
        """Which number, and how far its dates were moved, is only known there: what is missing
        would get another one, in the same study."""
        cid = self.lib.create_anonymous('anon', self.home, 'HCC')
        other, theirs, src = self.with_the_numbers(cid)
        other.copy_into(theirs, [other.copy_plan(theirs, self.kim, src)])
        res = self.put(self.kim, cid=cid)
        self.assertEqual((res['new'], res['old'], res['skipped']), (0, 7, []))       # nothing is missing
        copies = [os.path.join(d, n) for d, _dirs, names in os.walk(self.lib.root_path(cid))
                  for n in names if n.endswith('.dcm')]
        os.remove(copies[0])
        self.lib.scan_root(cid)
        res = self.put(self.kim, cid=cid)
        self.assertEqual((res['new'], res['old'], res['failed']), (0, 6, 0))
        self.assertEqual([(why, n) for _p, _s, why, n in res['skipped']], [('numbered', 1)])
        self.assertEqual((len(self.codes(cid)), self.lib.linking_table(cid)), (1, []))
        self.assertEqual(self.put(self.lee, cid=cid)['new'], 5)                      # others go in
        self.assertEqual(sorted(c for _uid, c in self.codes(cid)), ['HCC-001', 'HCC-002'])
        self.lib.import_from(other.export_to(os.path.join(self.tmp, 'export', 'theirs.db')))
        self.assertEqual(self.put(self.kim, cid=cid)['new'], 1)
        self.assertEqual(len(self.codes(cid)), 2)

    def test_a_number_that_was_free_for_another_pc(self):
        """The study that had it was taken out, and the other PC does not know that there was one."""
        again, _ = write_study(os.path.join(self.data, 'kim again'), patient_name='김영희', patient_id='P1',
                               study_date='20261220', series=[(1, 'T1', 2)])
        self.lib.scan_root(self.src)
        cid = self.lib.create_anonymous('anon', self.home, 'HCC')
        other, theirs, src = self.with_the_numbers(cid)
        self.put(self.kim, cid=cid)
        (_key, _code, new_uid), = self.lib._conn().execute("SELECT study_uid, code, new_uid FROM anon_study")
        for path in self.lib.trash_list(cid, new_uid):
            shutil.rmtree(path)
        self.lib.forget_copy(cid, new_uid)
        self.assertEqual(other.copy_into(theirs, [other.copy_plan(theirs, self.lee, src)])['new'], 5)
        self.assertEqual({c for _uid, c in self.codes(cid)}, {'HCC-001'})
        for uid in (self.kim, again):
            self.assertEqual(self.put(uid, cid=cid)['skipped'][0][2], 'numbered')
        self.assertEqual(len(self.codes(cid)), 1)
        self.lib.import_from(other.export_to(os.path.join(self.tmp, 'export', 'theirs.db')))
        self.assertEqual(self.put(self.kim, cid=cid)['new'], 0)               # (its number may be in use elsewhere)
        self.assertEqual(self.put(again, cid=cid)['new'], 2)
        self.assertEqual(sorted(c for _uid, c in self.codes(cid)), ['HCC-001', 'HCC-002'])

    def test_a_patient_whose_number_another_pc_uses_too(self):
        """It has the linking table, so its next study of the same patient has the same number."""
        again, _ = write_study(os.path.join(self.data, 'kim again'), patient_name='김영희', patient_id='P1',
                               study_date='20261220', series=[(1, 'T1', 2)])
        third, _ = write_study(os.path.join(self.data, 'kim third'), patient_name='김영희', patient_id='P1',
                               study_date='20261221', series=[(1, 'T1', 2)])
        self.lib.scan_root(self.src)
        cid = self.lib.create_anonymous('anon', self.home, 'HCC')
        self.put(self.kim, cid=cid)
        other, theirs, src = self.with_the_numbers(cid)
        other.copy_into(theirs, [other.copy_plan(theirs, again, src)])
        self.assertEqual(self.put(third, cid=cid)['skipped'][0][2], 'numbered')
        self.lib.import_from(other.export_to(os.path.join(self.tmp, 'export', 'theirs.db')))
        self.assertEqual(self.put(third, cid=cid)['new'], 2)
        self.assertEqual([c for _uid, c in self.codes(cid)], ['HCC-001'] * 3)

    def moved_by(self, days):
        """The next number comes with this many days to move the dates by."""
        return mock.patch.object(hv_library.secrets, 'randbelow', return_value=days)

    def take_out(self, cid, uid, lib=None):
        lib = lib or self.lib
        for path in lib.trash_list(cid, uid):
            shutil.rmtree(path) if os.path.isdir(path) else os.remove(path)
        lib.forget_copy(cid, uid)

    def dates(self, cid):
        return {(str(ds.PatientID), str(ds.StudyDate)) for ds in (
            pydicom.dcmread(os.path.join(d, n)) for d, _dirs, names in os.walk(self.lib.root_path(cid))
            for n in names if n.endswith('.dcm'))}

    def test_a_linking_table_that_is_not_the_one_of_the_copies(self):
        """Taken out here, and put in again by another PC that had an older table: with another
        number, or only with other dates.  Neither may come to be in one study with this one's."""
        for name, first in (('dates', None), ('numbers', self.lee)):
            cid = self.lib.create_anonymous(name, self.home, 'HCC')
            other = self.library(name)
            other.import_from(self.lib.export_to(os.path.join(self.tmp, name, 'old', 'library.db')))
            ids = {r['path']: r['id'] for r in other.roots()}
            theirs, src = ids[self.lib.root_path(cid)], ids[self.lib.root_path(self.src)]
            with self.moved_by(50):
                self.put(self.kim, cid=cid)
            (copy,) = self.lib.studies_in(cid)
            self.take_out(cid, copy)
            other.scan_root(theirs)
            with self.moved_by(650):
                for uid in filter(None, (first, self.kim)):
                    self.put(uid, cid=theirs, lib=other, src=src)
            self.lib.scan_root(cid)
            right = self.dates(cid)
            os.remove(self.lib.study_files(copy, cid)[0])
            self.lib.scan_root(cid)
            res = self.put(self.kim, cid=cid)                       # it knows another number, or date
            self.assertEqual([(why, n) for _p, _s, why, n in res['skipped']], [('numbered', 1)])
            self.assertEqual((res['new'], res['old'], self.dates(cid)), (0, 6, right))
            self.lib.import_from(other.export_to(os.path.join(self.tmp, name, 'new', 'library.db')))
            self.assertEqual(sorted(self.lib.linking_table(cid)), sorted(other.linking_table(theirs)))
            self.assertEqual(self.put(self.kim, cid=cid)['new'], 1)
            self.assertEqual((self.dates(cid), len(self.lib.study_files(copy, cid))), (right, 7))

    def test_the_date_of_the_original_was_put_right(self):
        cid = self.lib.create_anonymous('anon', self.home, 'HCC')
        self.put(self.lee, cid=cid)
        (copy,) = self.lib.studies_in(cid)
        for again in (False, True):                 # its copies have the old date, then the new one
            for path in self.lib.study_files(self.lee, self.src):
                ds = pydicom.dcmread(path)
                ds.StudyDate = '20261111'
                ds.save_as(path, enforce_file_format=True)
            self.lib.scan_root(self.src)
            if again:
                self.take_out(cid, copy)
                self.assertEqual(self.put(self.lee, cid=cid)['new'], 5)
            os.remove(self.lib.study_files(copy, cid)[0])
            self.lib.scan_root(cid)
            self.assertEqual(self.put(self.lee, cid=cid)['new'], 1)
        self.assertEqual({c for _uid, c in self.codes(cid)}, {'HCC-001'})

    def test_an_older_table_does_not_replace_the_right_one(self):
        cid = self.lib.create_anonymous('anon', self.home, 'HCC')
        other, theirs, src = self.with_the_numbers(cid)
        with self.moved_by(50):
            other.copy_into(theirs, [other.copy_plan(theirs, self.kim, src)])
        uid = next(iter(hvc.load_manifest(self.lib.root_path(cid))[0]['studies']))
        with self.assertRaises(hv_library.Behind):          # (it has not been read yet)
            other.trash_list(theirs, uid)
        other.scan_root(theirs)
        self.take_out(theirs, uid, other)
        with self.moved_by(650):
            self.put(self.kim, cid=cid)
        mine = self.lib.linking_table(cid)
        self.lib.import_from(other.export_to(os.path.join(self.tmp, 'export', 'theirs.db')))
        self.assertEqual(self.lib.linking_table(cid), mine)

    def test_the_same_study_from_two_pcs_at_the_same_moment(self):
        cid = self.lib.create_anonymous('anon', self.home, 'HCC')
        a, b = (self.lib.make_sub(cid, '', n) for n in 'AB')
        other, theirs, src = self.with_the_numbers(cid)
        real, first = hvc.save_manifest, [True]

        def save(*args):
            if first and first.pop():                       # it has been read here, and is about to be written
                other.copy_into(theirs, [other.copy_plan(theirs, self.kim, src, into=b)])
            return real(*args)
        with mock.patch.object(hvc, 'save_manifest', save):
            res = self.lib.copy_into(cid, [self.lib.copy_plan(cid, self.kim, self.src, into=a)])
        self.lib.scan_root(cid)
        self.assertEqual((res['new'], {why for _p, _s, why, _n in res['skipped']}), (0, {'numbered'}))
        self.assertEqual((len(self.codes(cid)), len(self.dates(cid)), self.lib.linking_table(cid)), (1, 1, []))
        self.assertEqual(self.where(self.lib.studies_in(cid)[0], cid=cid), b)

    def test_a_patient_that_nothing_is_known_of(self):
        """Is it the same one?  Of its own study there is no doubt."""
        uid, _ = write_study(os.path.join(self.data, 'nobody'), patient_name='', patient_id='', birth_date='',
                             series=[(1, 'T1', 2)])
        self.lib.scan_root(self.src)
        cid = self.lib.create_anonymous('anon', self.home, 'HCC')
        self.assertEqual(self.put(uid, cid=cid)['new'], 2)
        self.take_out(cid, self.lib.studies_in(cid)[0])
        self.assertEqual(self.put(uid, cid=cid)['new'], 2)
        self.assertEqual({c for _uid, c in self.codes(cid)}, {'HCC-001'})

    def test_a_copy_that_cannot_be_read_is_not_said_to_be_there(self):
        """It has the same UID, and may be of the image of another patient."""
        uid, places = '1.2.3.456', []
        for n in (1, 2):
            folder = os.path.join(self.tmp, f'from {n}')
            write_file(os.path.join(folder, 'x.dcm'), study_uid=uid, series_uid='1.2.3.4', sop_uid='1.2.3.999',
                       instance_number=n, patient_id='P8')
            places.append(self.folder(folder))
        for cid in (self.cid, self.lib.create_anonymous('anon', self.home, 'HCC')):
            plans = [self.lib.copy_plan(cid, uid, src) for src in places]
            self.lib.copy_into(cid, plans[:1])
            real = hv_library.read_index_record

            def read(path, inside=self.lib.root_path(cid)):
                return hv_library.UNOPENED if path.startswith(inside) else real(path)
            with mock.patch.object(hv_library, 'read_index_record', read):
                res = self.lib.copy_into(cid, plans[1:])
            self.assertEqual((res['new'], res['old'], res['failed']), (0, 0, 1))
            self.lib.scan_root(cid)
            self.assertEqual(self.put(uid, cid=cid, src=places[1])['new'], 1)

    def test_what_is_behind_a_link_may_only_be_away(self):
        self.put(self.kim)
        self.lib.set_comment(self.kim, 'memo')
        self.lib.sync_collection(self.cid)
        folder, out = os.path.join(self.path, self.lib._study_dir(self.cid, self.kim)), os.path.join(self.tmp, 'out')
        shutil.move(folder, out)
        self.link(folder, out)
        # And a copy that was left half-written there, when it was not a link yet.
        series = next(n for n in os.listdir(out) if os.path.isdir(os.path.join(out, n)))
        part = os.path.join(out, series, '.hv-copy-old.part')
        with open(part, 'w'):
            pass
        at = os.path.join(os.path.basename(folder), series, os.path.basename(part))
        self.lib.set_setting(f'parts:{self.cid}', json.dumps([at]))
        self.lib.scan_root(self.cid)
        self.assertTrue(os.path.exists(part))
        shutil.move(out, out + ' away')
        for _ in range(2):
            self.assertEqual(self.lib.scan_root(self.cid)['files'], 0)
            self.assertEqual(self.manifest(self.cid)['studies'][self.kim]['memo'], 'memo')
        os.rmdir(folder) if os.name == 'nt' else os.unlink(folder)
        self.lib.scan_root(self.cid)
        self.assertEqual(self.manifest(self.cid)['studies'], {})

    def test_no_number_for_what_cannot_go_in(self):
        cid = self.lib.create_anonymous('anon', self.home, 'HCC')
        a = self.lib.make_sub(cid, '', 'A')
        os.rmdir(os.path.join(self.lib.root_path(cid), a))
        self.link(os.path.join(self.lib.root_path(cid), a), self.path)
        self.assertTrue(self.lib.copy_into(cid, [self.lib.copy_plan(cid, self.kim, self.src, into=a)])['error'])
        self.assertEqual(self.lib._conn().execute("SELECT COUNT(*) FROM anon_study").fetchone(), (0,))
        self.put(self.lee, cid=cid)
        self.assertEqual({c for _uid, c in self.codes(cid)}, {'HCC-001'})

    def test_two_images_with_one_uid_from_two_folders(self):
        """The second is planned before the first is there: it is not a copy of that one."""
        uid, places = '1.2.3.456', []
        for n in (1, 2):
            folder = os.path.join(self.tmp, f'from {n}')
            write_file(os.path.join(folder, 'x.dcm'), study_uid=uid, series_uid='1.2.3.4', sop_uid='1.2.3.999',
                       instance_number=n, patient_id='P8')
            places.append(self.folder(folder))
        self.lib.put_marks([hvm.new('text', uid, '1.2.3.999', 0, points=[[1, 2]], text='one of them')])
        for cid in (self.cid, self.lib.create_anonymous('anon', self.home, 'HCC')):
            for scanned in (False, True):
                a, b = (self.lib.make_sub(cid, '', f'{n} {scanned}') for n in 'AB')
                plans = [self.lib.copy_plan(cid, uid, src, into=p) for src, p in zip(places, (a, b))]
                for plan in plans:
                    res = self.lib.copy_into(cid, [plan])
                    self.assertEqual((res['new'], res['old'], res['error']), (1, 0, None))
                    if scanned:
                        self.lib.scan_root(cid)
                self.lib.scan_root(cid)
                copy = plans[0]['study_uid']
                files = self.lib.study_files(copy, cid)
                self.assertEqual(sorted(int(pydicom.dcmread(p).InstanceNumber) for p in files), [1, 2])
                for src in places:
                    res = self.lib.copy_into(cid, [self.lib.copy_plan(cid, uid, src, into=b)])
                    self.assertEqual((res['new'], res['old']), (0, 1))
                self.assertEqual(self.lib.studies_in(cid, a), [copy])
                for path in self.lib.trash_list(cid, copy):
                    shutil.rmtree(path) if os.path.isdir(path) else os.remove(path)
                self.lib.forget_copy(cid, copy)

    def test_one_study_for_two_places_in_one_go(self):
        a, b = (self.lib.make_sub(self.cid, '', n) for n in 'AB')
        res = self.lib.copy_into(self.cid, [self.lib.copy_plan(self.cid, self.kim, self.src, into=p) for p in (a, b)])
        self.lib.scan_root(self.cid)
        self.assertEqual((res['new'], res['old'], self.where(self.kim)), (7, 7, a))

    def test_annotations_stay_with_a_study_that_moves(self):
        a = self.lib.make_sub(self.cid, '', 'A')
        self.put(self.kim)
        self.lib.put_marks([hvm.new('text', self.kim, '1.2.3', 0, points=[[1, 2]], text='here')])
        self.lib.sync_collection(self.cid)
        self.lib.move_copies(self.cid, [self.kim], a)
        other = self.library('other')
        theirs = other.adopt_collection(self.path)[0]
        other.scan_root(theirs)
        self.assertEqual([m['text'] for m in other.marks_of(self.kim)], ['here'])

    def test_a_saved_filter_for_one(self):
        a = self.lib.make_sub(self.cid, '', 'A')
        self.lib.save_filter('mine', ('dir', self.cid, a), 'liver')
        self.assertEqual(self.lib.filters()[0]['view'], ('dir', self.cid, a))
        # In a registered folder, that was there first: still the collection.
        top = self.lib.add_root(self.home)[0]
        self.assertEqual(self.lib.filters()[0]['view'], ('dir', self.cid, a))
        self.lib.save_filter('other', ('dir', top, 'x'))
        self.assertEqual(self.lib.filters()[1]['view'], ('dir', top, 'x'))
        cid = self.lib.create_collection('later', self.home)
        self.lib.save_filter('other', ('dir', cid, self.lib.make_sub(cid, '', 'B')))
        self.assertEqual(self.lib.filters()[1]['view'], ('dir', cid, 'B'))
        self.lib.drop_sub(self.cid, a)
        self.assertIsNone(self.lib.filters()[0]['view'])

    # ── folders in a registered one ───────────────────────────
    def test_an_empty_folder_in_a_registered_one(self):
        before = base.tree(self.data)
        made = self.lib.make_folder(self.src, '', 'new cases')
        below = self.lib.make_folder(self.src, 'kim', '3+1.5')
        self.assertEqual((made, below), ('new cases', 'kim/3+1.5'))
        self.assertTrue(os.path.isdir(os.path.join(self.data, 'kim', '3+1.5')))
        self.assertEqual(self.lib.folders(self.src), {made: made, below: '3+1.5'})
        with self.assertRaises(FileExistsError):
            self.lib.make_folder(self.src, '', 'kim')
        for name in ('', '..', '.hidden', 'a/b', 'a\\b', 'x:', 'end.', 'CON', 'nul.txt', 'q?'):
            with self.assertRaises(ValueError, msg=name):
                self.lib.make_folder(self.src, '', name)
        self.assertEqual(base.tree(self.data), before)
        self.lib.scan_root(self.src)
        self.assertEqual(sorted(self.lib.folders(self.src)), [below, made])
        os.rmdir(os.path.join(self.data, 'new cases'))
        self.lib.scan_root(self.src)
        self.assertEqual(self.lib.folders(self.src), {below: '3+1.5'})
        # Taken in by one above it, and off the list.
        top = self.lib.add_root(self.tmp)[0]
        self.assertEqual(self.lib.folders(top), {'data/' + below: '3+1.5'})
        self.lib.remove_root(top)
        self.assertEqual(self.lib.setting(f'folders:{top}'), '')


@unittest.skipUnless(base_ui.HAVE_QT, "PyQt6 is not installed")
class PageTests(base_ui.CollectionPageTests):
    def setUp(self):
        super().setUp()
        self.cid = self.make('HCC')

    def sub(self, name, above=''):
        self.assertEqual(self.page.make_folder(('dir', self.cid, above) if above else ('root', self.cid), name), '')
        return next(p for p, n in self.lib.folders(self.cid).items() if n == name)

    def item_of(self, view):
        def below(item):
            for i in range(item.childCount()):
                yield item.child(i)
                yield from below(item.child(i))
        for item in below(self.page.tree.invisibleRootItem()):
            if item.data(0, Qt.ItemDataRole.UserRole) == view:
                return item
        self.fail('not in the tree')

    def view(self, view):
        self.page.tree.setCurrentItem(self.item_of(view))
        base_ui.show_now(self.page)

    def names(self, view):
        item = self.item_of(view)
        return [(item.child(i).text(0), item.child(i).text(1)) for i in range(item.childCount())]

    def drop(self, uids, view):
        """Let go of studies on a line of the tree, as the mouse does."""
        for uid in uids:
            self.select(uid)
        table = self.page.table
        if len(uids) > 1:
            table.selectAll()
        mime = self.page.proxy.mimeData(table.selectionModel().selectedIndexes())
        at = self.page.tree.visualItemRect(self.item_of(view)).center()
        self.assertTrue(self.drag(mime, at, QDragMoveEvent).isAccepted())
        self.page.tree.grab()
        self.drag(mime, at, QDropEvent)
        self.wait()

    def test_the_tree(self):
        b, a = self.sub('B 10'), self.sub('B 2')
        inner = self.sub('inner', a)
        self.assertEqual(self.names(('root', self.cid)), [('B 2', '0'), ('B 10', '0')])
        self.assertEqual(self.names(('dir', self.cid, a)), [('inner', '0')])
        self.assertTrue(self.item_of(('root', self.cid)).isExpanded())
        self.view(('dir', self.cid, inner))
        self.assertEqual(self.page.stack.currentIndex(), 2)
        self.assertIn('sub-collection', self.page.note.text())
        self.drop_from_folder([self.kim, self.lee], ('dir', self.cid, inner))
        self.assertEqual(self.names(('root', self.cid)), [('B 2', '2'), ('B 10', '0')])
        self.view(('dir', self.cid, a))
        self.assertEqual(self.shown(), [self.kim, self.lee])
        self.view(('dir', self.cid, b))
        self.assertEqual(self.shown(), [])
        row = self.page.model.rows[self.page.model.row_of(self.kim)]
        self.assertIn('HCC › B 2 › inner', row['loc_text'])
        # Folded by the user: it stays so when the tree is made again.
        self.view(('root', self.cid))
        self.page.tree.collapseItem(self.item_of(('root', self.cid)))
        self.page.reload()
        self.assertFalse(self.item_of(('root', self.cid)).isExpanded())
        self.page.tree.expandItem(self.item_of(('root', self.cid)))
        self.page.reload()
        self.assertTrue(self.item_of(('root', self.cid)).isExpanded())

    def drop_from_folder(self, uids, view):
        self.view(('root', self.src))
        self.drop(uids, view)

    def test_drop_copies_from_a_folder_and_moves_in_the_collection(self):
        a, b = self.sub('A'), self.sub('B')
        self.drop_from_folder([self.kim, self.lee], ('dir', self.cid, a))
        self.assertEqual(sorted(self.lib.studies_in(self.cid, a)), sorted([self.kim, self.lee]))
        self.assertIn("Copied to 'HCC'", self.messages[-1])
        left = []
        self.page.copies_leaving.connect(lambda sources, _r: left.extend(sources))
        self.view(('root', self.cid))
        self.drop([self.kim], ('dir', self.cid, b))
        self.assertEqual(self.lib.studies_in(self.cid, b), [self.kim])
        self.assertIn("Studies moved to 'B': 1", self.messages)
        self.assertEqual(left, [f'study:{self.kim}@{self.cid}'])         # its tab in the viewer has to close
        self.assertEqual(self.names(('root', self.cid)), [('A', '1'), ('B', '1')])
        self.view(('dir', self.cid, b))
        self.drop([self.kim], ('root', self.cid))                        # out of all of them
        self.assertEqual(self.lib.studies_in(self.cid, b), [])
        self.assertEqual(self.names(('root', self.cid)), [('A', '1'), ('B', '0')])
        # From the folder again, on another part: it stays, and that is said.
        self.drop_from_folder([self.lee], ('dir', self.cid, b))
        self.assertEqual(self.lib.studies_in(self.cid, a), [self.lee])
        self.assertIn('1 already elsewhere in this collection', ' '.join(self.messages[-2:]))
        self.assertEqual((self.warnings, self.trashed), ([], []))

    def test_the_frame_is_on_what_the_studies_go_to(self):
        a = self.sub('A')
        self.view(('root', self.src))
        self.select(self.kim)
        mime = self.page.proxy.mimeData(self.page.table.selectionModel().selectedIndexes())
        for view, target in ((('root', self.cid), (self.cid, '')), (('dir', self.cid, a), (self.cid, a))):
            at = self.page.tree.visualItemRect(self.item_of(view)).center()
            self.drag(mime, at, QDragMoveEvent)
            self.assertEqual(self.page.tree._target, target)
            green = self.page.tree.viewport().grab().toImage()
            for other in (('root', self.cid), ('dir', self.cid, a)):
                line = self.page.tree.visualItemRect(self.item_of(other))
                ratio = green.devicePixelRatio()
                c = green.pixelColor(int((line.right() - 60) * ratio), int(line.center().y() * ratio))
                self.assertEqual(c.green() > c.red() + 20, other == view, (view, other, c.name()))

    def test_menu_of_studies(self):
        a, b = self.sub('A'), self.sub('B')
        self.view(('root', self.src))
        self.select(self.kim)
        targets, out = self.page._collection_actions(QMenu(self.page))
        self.assertEqual([(x.text(), t) for x, t in targets.items()], [
            ('HCC', (self.cid, '')), ('HCC › A', (self.cid, a)), ('HCC › B', (self.cid, b)),
            ('New collection…', None)])
        self.page.add_to_collection([self.kim], self.cid, into=a)
        self.wait()
        self.view(('root', self.cid))
        self.select(self.kim)
        targets, out = self.page._collection_actions(QMenu(self.page))
        self.assertEqual([(x.text(), x.isEnabled()) for x in list(targets)[4:]],
                         [('HCC (top)', True), ('HCC › A', False), ('HCC › B', True)])
        self.assertTrue(out.isEnabled())
        # Chosen for a study that is only there, from a view of everything.
        shutil.rmtree(os.path.join(self.data, 'kim'))
        self.page.rescan([self.src])
        self.wait()
        self.page.add_to_collection([self.kim], self.cid, into=b)
        self.wait()
        self.assertEqual(self.lib.studies_in(self.cid, b), [self.kim])

    def test_menu_of_the_tree(self):
        a = self.sub('A')
        asked = []

        def menu(view, choose):
            def run(this, *_):
                asked.append([x.text() for x in this.actions() if x.text()])
                return next((x for x in this.actions() if x.text() == choose), None)
            with mock.patch.object(hv_library_ui.QMenu, 'exec', run):
                self.page._source_menu(self.page.tree.visualItemRect(self.item_of(view)).center())
        with mock.patch.object(QInputDialog, 'getText', side_effect=[('A', True), ('B', True)]), \
                mock.patch.object(QMessageBox, 'warning') as told:
            menu(('root', self.cid), 'New sub-collection…')          # the name is taken: asked again
        self.assertEqual(told.call_count, 1)
        self.assertEqual(sorted(self.lib.folders(self.cid)), ['A', 'B'])
        with mock.patch.object(QInputDialog, 'getText', return_value=('Typical', True)) as ask:
            menu(('dir', self.cid, a), 'Rename…')
        self.assertEqual(ask.call_args.kwargs['text'], 'A')
        self.assertEqual(self.lib.folders(self.cid), {'A': 'Typical', 'B': 'B'})
        menu(('dir', self.cid, a), 'Delete sub-collection…')         # empty: nothing to ask
        self.assertEqual(self.lib.folders(self.cid), {'B': 'B'})
        with mock.patch.object(QInputDialog, 'getText', return_value=('later', True)):
            menu(('root', self.src), 'New subfolder…')
        self.assertTrue(os.path.isdir(os.path.join(self.data, 'later')))
        self.assertIn(('later', '0'), self.names(('root', self.src)))
        self.view(('dir', self.src, 'later'))
        self.assertIn('This folder is empty', self.page.note.text())
        self.page.rescan([self.src])
        self.wait()
        self.assertEqual(self.page._view, ('dir', self.src, 'later'))
        self.assertNotIn('Delete sub-collection…', asked[0] + asked[-1])
        # Three levels, no more.
        c = self.sub('C', self.sub('inner', 'B'))
        with mock.patch.object(hv_library_ui.QMenu, 'exec', lambda this, *_: asked.append(
                {x.text(): x.isEnabled() for x in this.actions()})):
            self.page._source_menu(self.page.tree.visualItemRect(self.item_of(('dir', self.cid, c))).center())
        self.assertFalse(asked[-1]['New sub-collection…'])

    def test_deleting_one_with_studies(self):
        a = self.sub('A')
        inner = self.sub('inner', a)
        self.page.add_to_collection([self.kim], self.cid, into=inner)
        self.page.add_to_collection([self.lee], self.cid, into=a)
        self.wait()
        self.assertTrue(self.page.delete_sub(('dir', self.cid, inner)))      # its study goes one level up
        self.assertEqual(self.lib._study_dir(self.cid, self.kim).rpartition('/')[0], a)
        self.view(('dir', self.cid, a))
        self.assertTrue(self.page.delete_sub(('dir', self.cid, a), copies_too=True))
        self.assertEqual(len(self.trashed), 2)
        self.assertEqual(self.lib.folders(self.cid), {})
        self.assertEqual(self.lib.studies_in(self.cid), [])
        self.assertEqual(self.page._view, ('root', self.cid))
        self.assertEqual(os.listdir(self.lib.root_path(self.cid)), ['collection.json'])
        self.assertTrue(os.path.exists(os.path.join(self.data, 'kim')))
        # Where the recycle bin refuses, nothing goes.
        a = self.sub('A')
        self.page.add_to_collection([self.kim], self.cid, into=a)
        self.wait()
        self.page._trash = lambda path: False
        self.assertFalse(self.page.delete_sub(('dir', self.cid, a), copies_too=True))
        self.wait()
        self.assertEqual(self.lib.studies_in(self.cid, a), [self.kim])

    def other_pc(self):
        """Another library with the same collection, as it is now -> (it, the id there)"""
        other = hv_library.Library(os.path.join(self.tmp, 'other', 'library.db'))
        self.addCleanup(other.close)
        cid = other.adopt_collection(self.lib.root_path(self.cid))[0]
        other.scan_root(cid)
        return other, cid

    def test_a_question_that_is_out_of_date(self):
        """While it is asked what is to become of the study in there, another PC adds one."""
        a = self.sub('A')
        self.page.add_to_collection([self.kim], self.cid, into=a)
        self.wait()
        other, theirs = self.other_pc()
        src = other.add_root(self.data)[0]
        other.scan_root(src)

        def ask(box, choose, scanned):
            self.assertIn('There are 1 studies', box.text())
            other.copy_into(theirs, [other.copy_plan(theirs, self.lee, src, into=a)])
            if scanned:
                self.page.rescan([self.cid])
                self.wait()
            self.chosen = next(b for b in box.buttons() if b.text() == choose)
        for choose in ('Move to recycle bin', 'Move up'):
            for scanned in (True, False):
                gone = len(self.trashed)
                with mock.patch.object(QMessageBox, 'exec', lambda box: ask(box, choose, scanned)), \
                        mock.patch.object(QMessageBox, 'clickedButton', lambda box: self.chosen):
                    self.page.delete_sub_dialog(('dir', self.cid, a))
                self.wait()
                self.assertIn('has changed since the list was read', self.warnings.pop())
                self.assertEqual((len(self.trashed), self.warnings), (gone, []))
                self.assertEqual(sorted(self.lib.studies_in(self.cid, a)), sorted([self.kim, self.lee]))
                self.assertTrue(self.page.take_out(self.cid, [self.lee]))
        # Asked for an empty one, there is no question; nor is it empty any more.
        b = self.sub('B')
        other.scan_root(theirs)
        other.copy_into(theirs, [other.copy_plan(theirs, self.lee, src, into=b)])
        self.page.delete_sub_dialog(('dir', self.cid, b))
        self.wait()
        self.assertIn('has changed', self.warnings.pop())
        self.assertEqual(self.lib.studies_in(self.cid, b), [self.lee])

    def test_a_question_about_the_collection_that_is_out_of_date(self):
        self.page.add_to_collection([self.kim], self.cid)
        self.wait()
        other, theirs = self.other_pc()
        src = other.add_root(self.data)[0]
        other.scan_root(src)

        def ask(box, scanned):
            self.assertIn('1', box.text())
            other.copy_into(theirs, [other.copy_plan(theirs, self.lee, src)])
            if scanned:
                self.page.rescan([self.cid])
                self.wait()
            self.chosen = next(b for b in box.buttons() if b.text() == 'Move to recycle bin')
        for scanned in (True, False):
            gone = len(self.trashed)
            with mock.patch.object(QMessageBox, 'exec', lambda box: ask(box, scanned)), \
                    mock.patch.object(QMessageBox, 'clickedButton', lambda box: self.chosen):
                self.page.delete_collection_dialog(self.cid)
            self.wait()
            self.assertIn('has changed since the list was read', self.warnings.pop())
            self.assertEqual((len(self.trashed), self.warnings), (gone, []))
            self.assertEqual(sorted(self.lib.studies_in(self.cid)), sorted([self.kim, self.lee]))
            self.assertTrue(self.page.take_out(self.cid, [self.lee]))
        self.assertTrue(self.page.delete_collection(self.cid))

    def test_deleting_one_with_a_study_that_nobody_was_told_of(self):
        """Another PC has entered it, and its images come after the last scan here."""
        self.page.add_to_collection([self.kim], self.cid)
        self.wait()
        other, theirs = self.other_pc()
        src = other.add_root(self.data)[0]
        other.scan_root(src)
        real = other.register_copy

        def register(*args):
            real(*args)
            self.lib.scan_root(self.cid)
        with mock.patch.object(other, 'register_copy', register):
            other.copy_into(theirs, [other.copy_plan(theirs, self.lee, src)])
        self.assertTrue(self.lib.is_current(self.cid))
        self.assertFalse(self.page.delete_collection(self.cid))
        self.wait()
        self.assertIn('has changed since the list was read', self.warnings.pop())
        self.assertEqual((self.trashed, sorted(self.lib.studies_in(self.cid))), ([], sorted([self.kim, self.lee])))
        inner = os.path.join(self.lib.root_path(self.cid), 'inner')
        shutil.move(self.lib.root_path(self.make('inner')), inner)
        self.assertFalse(self.page.delete_collection(self.cid))
        self.wait()
        self.assertIn("not this collection's, or another collection", self.warnings.pop())
        self.assertEqual(self.trashed, [])
        shutil.rmtree(inner)
        self.assertTrue(self.page.delete_collection(self.cid))
        self.assertEqual((len(self.trashed), self.warnings), (1, []))

    def test_originals_in_the_place_of_de_identified_copies(self):
        """They are not shown there, do not go into a list or out of the program."""
        cid = self.lib.create_anonymous('anon', self.home, 'HCC')
        path = self.lib.root_path(cid)
        shutil.move(path, path + ' before')
        other = hv_library.Library(os.path.join(self.tmp, 'other', 'library.db'))
        self.addCleanup(other.close)
        theirs, src = other.create_collection('anon', os.path.dirname(path)), other.add_root(self.data)[0]
        other.scan_root(src)
        other.copy_into(theirs, [other.copy_plan(theirs, self.kim, src)])
        self.page.rescan([cid])
        self.wait()
        self.page.reload()
        self.view(('root', cid))
        self.assertEqual((self.page.proxy.rowCount(), self.lib.studies_in(cid)), (0, []))
        self.assertFalse(self.lib.root_online(cid))
        # Nor when collection.json cannot be read, and they are told why nothing is done.
        said = []
        self.page.message.connect(said.append)
        with mock.patch.object(hvc, 'load_manifest', side_effect=PermissionError(13, 'Permission denied')):
            self.page.rescan([cid])
            self.wait()
            self.assertIn('cannot be read just now', said[-1])
            self.page.add_to_collection([self.lee], cid)
            self.assertIn('cannot be read just now', self.warnings.pop())
        self.assertEqual(self.lib.studies_in(cid), [])
        # Among copies they are not listed, and the page says that they are there.
        shutil.move(path, path + ' theirs')
        shutil.move(path + ' before', path)
        shutil.copytree(path + ' theirs', os.path.join(path, 'by hand'))
        os.remove(os.path.join(path, 'by hand', hvc.MANIFEST))
        self.page.rescan([cid])
        self.wait()
        self.assertIn('not de-identified copies: 7', said[-1])
        self.assertEqual((self.lib.root_online(cid), self.lib.studies_in(cid)), (True, []))

    def test_an_original_that_v496_has_listed_with_the_looks_of_a_copy(self):
        """It is in no list, nor in one that is saved, also while the drive is away."""
        cid = self.lib.create_anonymous('anon', self.home, 'HCC')
        self.lib.copy_into(cid, [self.lib.copy_plan(cid, self.kim, self.src)])
        write_study(os.path.join(self.lib.root_path(cid), 'by hand'), study_uid='2.25.5', patient_name='SOMEBODY',
                    patient_id='SOMEBODY', birth_date='', series=[(1, 'Axial', 2)])
        self.lib.scan_root(cid)
        copies = self.lib.studies_in(cid)
        self.lib.set_comment(copies[0], 'memo')
        with as_v496():
            with self.lib._conn() as conn:
                conn.execute("DELETE FROM file WHERE patient='not a copy'")
            self.lib.scan_root(cid)
            self.assertEqual(set(self.lib.studies_in(cid)), {*copies, '2.25.5'})
        self.lib.close()
        as_from_v496(self.lib.db_path)
        folder, away, path = self.lib.root_path(cid), os.path.join(self.tmp, 'away'), os.path.join(self.tmp, 'list.csv')

        def saved():
            with mock.patch.object(self.page, '_ask_table', return_value=path):
                self.page.list_dialog(cid)
            return Path(path).read_text(encoding='utf-8-sig')
        os.rename(folder, away)
        for _n in range(2):
            self.page.reload()
            self.view(('root', cid))
            self.assertEqual((self.shown(), len(saved().splitlines())), ([], 1))
            self.assertIn('have to be read again', self.page.note.text())
            self.page.rescan([cid])
            self.wait()
        os.rename(away, folder)
        self.page.rescan([cid])
        self.wait()
        self.assertEqual((self.lib.studies_in(cid), self.shown()), (copies, copies))
        self.assertIn('memo', text := saved())
        self.assertNotIn('SOMEBODY', text)

    def test_a_study_with_an_image_that_was_not_read_yet(self):
        """The collection says that there is one more, and asks before the others go out as if
        they were all of it."""
        cid = self.lib.create_anonymous('anon', self.home, 'HCC')
        self.lib.copy_into(cid, [self.lib.copy_plan(cid, uid, self.src) for uid in (self.kim, self.lee)])
        self.lib.scan_root(cid)
        kim = max(self.lib.studies_in(cid), key=lambda u: len(self.lib.study_files(u, cid)))
        shut, said, asked = self.lib.study_files(kim, cid)[-1], [], []
        self.lib.close()
        as_from_v496(self.lib.db_path)
        self.page.message.connect(said.append)

        def scan(*away):
            with unreadable(*away):
                self.page.rescan([cid])
                self.wait()

        def export(answer):
            with mock.patch.object(hv_library_ui.QMenu, 'exec', lambda this, *_: next(
                    x for x in this.actions() if x.text() == 'Export studies…')), (
                    mock.patch.object(QMessageBox, 'question', side_effect=lambda *a: asked.append(a[2]) or answer)), (
                    mock.patch.object(self.page, 'export_studies_dialog')) as dialog:
                self.page._source_menu(self.page.tree.visualItemRect(self.item_of(('root', cid))).center())
            return [len(call.args[0]) for call in dialog.call_args_list]
        for _n in range(2):
            scan(shut)
            item = self.item_of(('root', cid))
            self.assertEqual((item.text(0).split('  ')[-1], item.text(1)), ('(not checked yet: 1)', '1'))
            self.assertFalse(item.icon(0).isNull())              # the words can be cut off
            self.assertIn('not all of their images could be checked: 1.', item.toolTip(0))
            self.assertIn('could not be opened: 1.', said[-1])
            self.assertIn('not all of their images could be checked: 1.', said[-1])
        self.assertEqual(export(QMessageBox.StandardButton.Cancel), [])
        self.assertEqual(export(QMessageBox.StandardButton.Yes), [1])
        self.assertEqual(len(asked), 2)
        self.assertRegex(asked[0], r'checked: 1\.(.|\n)*Go on without them\?')
        scan()
        self.assertNotIn('checked', self.item_of(('root', cid)).text(0))
        self.assertTrue(self.item_of(('root', cid)).icon(0).isNull())
        self.assertEqual((export(None), len(asked), len(self.lib.study_files(kim, cid))), ([2], 2, 7))

    def test_another_collection_is_in_its_place(self):
        self.page.add_to_collection([self.kim], self.cid)
        self.wait()
        path = self.lib.root_path(self.cid)
        shutil.move(path, path + ' before')
        other = hv_library.Library(os.path.join(self.tmp, 'other', 'library.db'))
        self.addCleanup(other.close)
        other.create_anonymous('HCC', os.path.dirname(path), 'ABC')
        before = base.tree(path)
        self.page.add_to_collection([self.lee], self.cid)
        self.wait()
        self.assertFalse(self.page.delete_collection(self.cid))
        self.wait()
        self.assertEqual([('there is a different collection' in w) for w in self.warnings], [True] * 2)
        self.assertEqual((self.trashed, base.tree(path)), ([], before))

    def test_deleting_where_another_pc_has_moved_it_away(self):
        a, b = self.sub('A'), self.sub('B')
        self.page.add_to_collection([self.kim], self.cid, into=a)
        self.wait()
        other, theirs = self.other_pc()
        other.set_comment(self.kim, 'theirs')
        other.sync_collection(theirs)
        other.move_copies(theirs, [self.kim], b)
        for synced in (False, True):                 # (what is typed here takes in the memo, not the place)
            if synced:
                self.lib.sync_collection(self.cid)
            with mock.patch.object(self.page, 'rescan') as again:
                self.assertFalse(self.page.delete_sub(('dir', self.cid, a), copies_too=True))
                self.assertFalse(self.page.take_out(self.cid, [self.kim]))
                self.assertFalse(self.page.move_studies([self.kim], self.cid, ''))
            self.assertIn(mock.call([self.cid]), again.mock_calls)
            self.assertEqual([('has changed' in w) for w in self.warnings], [True] * 3)
            self.warnings.clear()
        self.assertEqual(self.trashed, [])
        self.page.rescan([self.cid])
        self.wait()
        self.assertEqual(self.lib.studies_in(self.cid, b), [self.kim])
        self.assertEqual(self.page.model.rows[self.page.model.row_of(self.kim)]['comment'], 'theirs')
        self.assertTrue(self.page.take_out(self.cid, [self.kim]))

    def test_what_cannot_be_looked_into_stays(self):
        a = self.sub('A')
        self.page.add_to_collection([self.kim], self.cid, into=a)
        self.wait()
        notes = os.path.join(self.lib.root_path(self.cid), self.lib._study_dir(self.cid, self.kim), 'theirs', 'n.txt')
        os.makedirs(os.path.dirname(notes))
        with open(notes, 'w'):
            pass
        real = os.scandir

        def refused(path):
            if not isinstance(path, int) and str(path).endswith('theirs'):
                raise PermissionError(13, 'Access is denied', path)
            return real(path)
        with mock.patch.object(os, 'scandir', refused):
            self.assertFalse(self.page.delete_sub(('dir', self.cid, a), copies_too=True))
            self.wait()
        self.assertTrue(os.path.exists(notes))
        self.assertEqual(self.trashed, [])
        self.assertIn('could not be moved to the recycle bin', self.warnings[-1])

    def test_dropped_on_two_of_them_one_after_the_other(self):
        a, b = self.sub('A'), self.sub('B')
        self.view(('root', self.src))
        entered, go_on, real = threading.Event(), threading.Event(), self.lib.copy_into

        def slow(*args, **kw):
            entered.set()
            go_on.wait(10)
            return real(*args, **kw)
        with mock.patch.object(self.lib, 'copy_into', slow):
            self.page._on_dropped([self.kim], self.cid, a)
            entered.wait(5)
            self.page._on_dropped([self.kim], self.cid, b)
            go_on.set()
            self.wait()
        self.assertEqual(self.lib.studies_in(self.cid, a), [self.kim])
        self.assertEqual(len(base.tree(self.lib.root_path(self.cid))), 8)       # with collection.json
        self.assertIn('1 already elsewhere in this collection', ' '.join(self.messages))
        self.assertTrue(self.page.move_studies([self.kim], self.cid, b))

    def test_a_move_that_cannot_be_written_down(self):
        a = self.sub('A')
        self.page.add_to_collection([self.kim], self.cid)
        self.wait()
        self.page._finish_sync(3)
        with mock.patch.object(hvc, 'save_manifest', side_effect=OSError(28, 'full', self.lib.root_path(self.cid))):
            self.assertTrue(self.page.move_studies([self.kim], self.cid, a))
        self.assertEqual(self.names(('root', self.cid)), [('A', '1')])
        self.page._finish_sync(3)
        with open(os.path.join(self.lib.root_path(self.cid), 'collection.json'), encoding='utf-8') as f:
            self.assertEqual(json.load(f)['studies'][self.kim]['dir'].split('/')[0], a)
        # The library itself cannot be written: told, and read again.
        with mock.patch.object(self.lib, 'move_copies', side_effect=sqlite3.OperationalError('database is locked')):
            self.assertFalse(self.page.move_studies([self.kim], self.cid, ''))
        self.wait()
        self.assertIn('could not be moved', self.warnings[-1])

    def test_which_is_which_in_the_menu(self):
        """Two collections of the same name, one of them for de-identified copies."""
        a = self.sub('A')
        anon = self.page.new_collection('HCC', os.path.join(self.tmp, 'elsewhere'), ('CASE', 'shift'))[0]
        self.lib.make_sub(anon, '', 'A')
        self.lib.make_sub(anon, 'A', 'B')
        self.page.reload()
        self.view(('root', self.src))
        self.select(self.kim)
        targets, _out = self.page._collection_actions(QMenu(self.page))
        names = {target: action.text() for action, target in targets.items()}
        self.assertEqual((names[self.cid, a], names[anon, 'A']), ('HCC › A', '[De-ID] HCC › A'))
        self.assertEqual(names[anon, 'A/B'], '[De-ID] HCC › A › B')
        self.assertEqual(len(set(names.values())), len(names))

    def test_the_order_of_the_studies_does_not_matter(self):
        """One is nowhere but in this collection and moves; the other has its original on a drive
        that is not there."""
        a, b = self.sub('A'), self.sub('B')
        self.page.add_to_collection([self.kim, self.lee], self.cid, into=a)
        self.wait()
        self.lib.remove_root(self.src)
        away = os.path.join(self.tmp, 'usb')
        shutil.copytree(os.path.join(self.data, 'lee'), away)
        usb = self.lib.add_root(away)[0]
        self.lib.scan_root(usb)
        shutil.move(away, away + ' unplugged')
        self.lib.check_root(usb)
        self.page.reload()
        for uids in ([self.kim, self.lee], [self.lee, self.kim]):
            self.page.add_to_collection(uids, self.cid, into=b)
            self.wait()
            self.assertEqual(self.lib.studies_in(self.cid, b), [self.kim])
            self.assertEqual(self.lib.studies_in(self.cid, a), [self.lee])
            self.lib.move_copies(self.cid, [self.kim], a)
            self.page.reload()

    def test_not_while_something_is_copied_from_there(self):
        a = self.sub('A')
        self.page.add_to_collection([self.kim], self.cid)
        self.wait()
        other = self.make('other')
        self.view(('root', self.cid))
        entered, go_on, real = threading.Event(), threading.Event(), self.lib.copy_into

        def slow(*args, **kw):
            entered.set()
            go_on.wait(10)
            return real(*args, **kw)
        with mock.patch.object(self.lib, 'copy_into', slow):
            self.page.add_to_collection([self.kim], other)
            entered.wait(5)
            self.assertFalse(self.page.move_studies([self.kim], self.cid, a))
            self.assertFalse(self.page.take_out(self.cid, [self.kim]))
            go_on.set()
            self.wait()
        self.assertEqual(len(self.lib.study_files(self.kim, other)), 7)
        self.assertTrue(self.page.move_studies([self.kim], self.cid, a))

    def test_an_original_that_has_changed_is_read_again(self):
        """Not copied now, as the index is about another file; the next time it is."""
        path = os.path.join(self.data, 'lee', 'S002', 'IM0002.dcm')
        with open(path, 'ab') as f:
            f.write(b'\0' * 100)
        self.page.add_to_collection([self.lee], self.cid)
        self.wait()
        self.assertIn('1 file(s) could not be read', self.warnings[-1])
        self.page.add_to_collection([self.lee], self.cid)
        self.wait()
        self.assertEqual((len(self.warnings), len(self.lib.study_files(self.lee, self.cid))), (1, 5))

    def test_a_copy_that_is_only_the_beginning_of_its_original(self):
        """The original was cut short when it was copied, and has been put right since."""
        path = os.path.join(self.data, 'lee', 'S002', 'IM0002.dcm')
        with open(path, 'rb') as f:
            whole = f.read()
        with open(path, 'wb') as f:
            f.write(whole[:len(whole) // 2])
        for n in range(2):                      # the second time the index has the short one
            self.page.add_to_collection([self.lee], self.cid)
            self.wait()
            self.assertEqual((len(self.warnings), len(self.lib.study_files(self.lee, self.cid))), (n + 1, 4))
        self.assertEqual(len([n for n in base.tree(self.lib.root_path(self.cid)) if n.endswith('.dcm')]), 4)
        # Up to v4.9.6 it went in as it was.
        there = os.path.dirname(self.lib.study_files(self.lee, self.cid)[0])
        with open(os.path.join(there, hvc.file_name(str(pydicom.dcmread(path).SOPInstanceUID))), 'wb') as f:
            f.write(whole[:len(whole) // 2])
        self.page.rescan([self.cid])
        self.wait()
        self.assertEqual(len(self.lib.study_files(self.lee, self.cid)), 5)
        with open(path, 'wb') as f:
            f.write(whole)
        self.page.rescan([self.src])
        self.wait()
        results = []
        for _ in range(2):
            real = self.lib.copy_into
            with mock.patch.object(self.lib, 'copy_into',
                                   lambda *a, **kw: results.append(real(*a, **kw)) or results[-1]):
                self.page.add_to_collection([self.lee], self.cid)
                self.wait()
        self.assertEqual([(r['new'], r['old']) for r in results], [(1, 4), (0, 5)])
        self.assertIn(hashlib.sha1(whole).hexdigest(), base.tree(self.lib.root_path(self.cid)).values())
        self.assertEqual((len(self.warnings), len(self.lib.study_files(self.lee, self.cid))), (2, 5))

    def test_not_while_something_is_copied_there(self):
        a = self.sub('A')
        self.page.add_to_collection([self.kim], self.cid)
        self.wait()
        with mock.patch.object(self.page.copier, 'busy_with', return_value=True):
            self.assertFalse(self.page.move_studies([self.kim], self.cid, a))
        self.assertIn('is being copied to', self.messages[-1])
        self.assertEqual(self.lib.studies_in(self.cid, a), [])

    def test_the_list_has_a_column_for_it(self):
        self.page.add_to_collection([self.kim], self.cid)
        self.wait()
        self.assertNotIn('Sub-collection', self.page._list_of(self.cid)[0])
        a = self.sub('A')
        self.page.add_to_collection([self.lee], self.cid, into=self.sub('PI-RADS 4/5', a))
        self.wait()
        head, *rows = self.page._list_of(self.cid)
        at = head.index('Sub-collection')
        self.assertEqual(sorted(row[at] for row in rows), ['', 'A › PI-RADS 4/5'])
        self.assertEqual({len(row) for row in rows}, {len(head)})


if base_ui.HAVE_QT:                 # its own tests only, not those of the class it is made from
    for name in dir(base_ui.CollectionPageTests):
        if name.startswith('test_') and name not in PageTests.__dict__:
            setattr(PageTests, name, None)


def load_tests(loader, _tests, _pattern):
    suite = unittest.TestSuite()
    for case in (LibraryTests, PageTests):
        suite.addTests(loader.loadTestsFromTestCase(case))
    return suite


if __name__ == '__main__':
    unittest.main()
