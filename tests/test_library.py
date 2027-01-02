"""Tests for the study index (hv_library).  Qt is not needed.

    python -m unittest discover -s tests
"""

import contextlib
import itertools
import json
import os
import pickle
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import unittest
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from unittest import mock

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import hv_library                                   # noqa: E402
from hv_library import Library                      # noqa: E402
from make_dicom import numbers_again, write_file, write_over, write_study, write_twins      # noqa: E402
from pydicom import Dataset, dcmread                # noqa: E402
from pydicom.dataelem import RawDataElement          # noqa: E402
from pydicom.tag import Tag                          # noqa: E402
from pydicom.uid import generate_uid                # noqa: E402
from pydicom.valuerep import PersonName              # noqa: E402


def as_version(version, db_path):
    """Make an index file as an earlier version wrote it.  2 (v4.3 to v4.9.0):
    a series is known by its UID alone, and is of the study that was read last;
    1: no study_root.subdir either.  The folders were added when their files had been
    there for days."""
    conn = sqlite3.connect(db_path)
    conn.executescript("""
        CREATE TABLE s(series_uid TEXT PRIMARY KEY, study_uid TEXT NOT NULL,
                       number INTEGER, description TEXT, modality TEXT, body_part TEXT);
        INSERT OR REPLACE INTO s SELECT series_uid, study_uid, number, description, modality, body_part
            FROM series ORDER BY id;
        CREATE TABLE f(id INTEGER PRIMARY KEY, root_id INTEGER NOT NULL, relpath TEXT NOT NULL,
                       size INTEGER, mtime_ns INTEGER, sop_uid TEXT, series_uid TEXT,
                       instance_number INTEGER, UNIQUE(root_id, relpath));
        INSERT INTO f SELECT file.id, root_id, relpath, size, mtime_ns, sop_uid, series_uid, instance_number
            FROM file LEFT JOIN series ON series.id = series_id;
        DROP TABLE file; ALTER TABLE f RENAME TO file; CREATE INDEX file_series ON file(series_uid, root_id);
        UPDATE root SET added_at = added_at + 2 * 86400;
        DROP TABLE series; ALTER TABLE s RENAME TO series; CREATE INDEX series_study ON series(study_uid);
        CREATE TABLE old AS SELECT * FROM study_root;
        DROP TABLE study_root;
        CREATE TABLE study_root(study_uid TEXT NOT NULL, root_id INTEGER NOT NULL, n_files INTEGER NOT NULL,
                                subdir TEXT NOT NULL DEFAULT '', PRIMARY KEY(study_uid, root_id));
        INSERT INTO study_root SELECT study_uid, root_id, COUNT(*), COALESCE((SELECT subdir FROM old
                WHERE old.study_uid=se.study_uid AND old.root_id=file.root_id), '')
            FROM file JOIN series se USING(series_uid) GROUP BY study_uid, root_id;
        DROP TABLE old;
        DELETE FROM study WHERE study_uid NOT IN (SELECT study_uid FROM series);
        UPDATE meta SET value='2' WHERE key='schema_version';
    """)
    if version == 1:
        conn.executescript("""
            CREATE TABLE old AS SELECT study_uid, root_id, n_files FROM study_root;
            DROP TABLE study_root;
            CREATE TABLE study_root(study_uid TEXT NOT NULL, root_id INTEGER NOT NULL,
                                    n_files INTEGER NOT NULL, PRIMARY KEY(study_uid, root_id));
            INSERT INTO study_root SELECT * FROM old;
            DROP TABLE old;
            UPDATE meta SET value='1' WHERE key='schema_version';
        """)
    conn.commit()
    conn.close()


def shut(*paths):
    """Files and folders that cannot be opened."""
    def closed(real):
        def act(path, *args, **kwargs):
            if str(path) in paths:
                raise PermissionError(13, 'Permission denied')
            return real(path, *args, **kwargs)
        return act
    return (mock.patch.object(hv_library.pydicom, 'dcmread', closed(dcmread)),
            mock.patch.object(hv_library.os, 'scandir', closed(os.scandir)))


class LibraryCase(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='hvlib-')
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.data = os.path.join(self.tmp, 'data')
        os.makedirs(self.data)
        self.lib = Library(os.path.join(self.tmp, 'db', 'library.db'))
        self.addCleanup(self.lib.close)

    def add(self, path=None):
        rid, outcome, _detail = self.lib.add_root(path or self.data)
        self.assertIn(outcome, ('added', 'merged'))
        return rid

    def by_uid(self):
        return {s['study_uid']: s for s in self.lib.studies()}


class ScanTests(LibraryCase):
    def test_indexes_studies_series_and_files(self):
        a, a_series = write_study(os.path.join(self.data, 'a'),
                                  series=[(2, 'Axial', 5), (3, 'Coronal', 3)],
                                  patient_name='홍길동', patient_id='P1', sex='M',
                                  birth_date='19680412', study_date='20261223',
                                  study_description='Liver MRI', modality='MR')
        b, _ = write_study(os.path.join(self.data, 'b'), series=[(1, 'PA', 1)],
                           patient_name='HONG^GIL DONG^^^', patient_id='P2', sex='F',
                           age='006M', study_date='20261101', modality='CR')
        rid = self.add()
        res = self.lib.scan_root(rid)
        self.assertEqual((res['files'], res['read'], res['added'], res['removed']), (9, 9, 9, 0))

        st = self.by_uid()
        self.assertEqual(set(st), {a, b})
        self.assertEqual(st[a]['patient_name'], '홍길동')
        self.assertEqual(st[a]['age'], '58')                 # from birth and study date
        self.assertEqual(st[a]['n_series'], 2)
        self.assertEqual(st[a]['n_images'], 8)
        self.assertEqual(st[a]['modalities'], ['MR'])
        self.assertEqual(st[a]['locations'], [(rid, 8)])
        self.assertEqual(st[b]['patient_name'], 'HONG GIL DONG')
        self.assertEqual(st[b]['age'], '6M')
        self.assertEqual(st[a]['status'], hv_library.STATUS_UNREAD)

        series = self.lib.series_of(a, rid)
        self.assertEqual([s['series_uid'] for s in series], a_series)
        self.assertEqual([s['n_images'] for s in series], [5, 3])
        self.assertTrue(series[0]['mid_path'].endswith('IM0003.dcm'))
        self.assertEqual(len(self.lib.study_files(a, rid)), 8)
        self.assertEqual(self.lib.roots()[0]['n_studies'], 2)

    def test_rescan_reads_only_what_changed(self):
        write_study(os.path.join(self.data, 'a'), series=[(1, 'Ax', 4)])
        rid = self.add()
        self.lib.scan_root(rid)
        self.assertEqual(self.lib.scan_root(rid)['read'], 0)

        write_study(os.path.join(self.data, 'new'), series=[(1, 'Ax', 2)])
        res = self.lib.scan_root(rid)
        self.assertEqual((res['read'], res['added']), (2, 2))
        self.assertEqual(len(self.lib.studies()), 2)

    def test_removed_files_and_returning_study_keep_user_entries(self):
        uid, _ = write_study(os.path.join(self.data, 'a'), series=[(1, 'Ax', 3)])
        rid = self.add()
        self.lib.scan_root(rid)
        self.lib.set_comment(uid, 'compare with prior')
        self.lib.set_flagged([uid], True)

        os.remove(os.path.join(self.data, 'a', 'S001', 'IM0003.dcm'))
        self.assertEqual(self.lib.scan_root(rid)['removed'], 1)
        self.assertEqual(self.by_uid()[uid]['n_images'], 2)

        parked = os.path.join(self.tmp, 'parked')
        shutil.move(os.path.join(self.data, 'a'), parked)
        self.lib.scan_root(rid)
        self.assertEqual(self.lib.studies(), [])

        shutil.move(parked, os.path.join(self.data, 'a'))
        self.lib.scan_root(rid)
        back = self.by_uid()[uid]
        self.assertEqual(back['comment'], 'compare with prior')
        self.assertTrue(back['flagged'])

    def test_non_dicom_files_are_remembered_not_reread(self):
        write_study(os.path.join(self.data, 'cd', 'img'), series=[(1, 'Ax', 2)], ext='')
        with open(os.path.join(self.data, 'cd', 'img', 'S001', 'NOTES'), 'w') as f:
            f.write('this is not DICOM\n' * 50)
        with open(os.path.join(self.data, 'cd', 'viewer.exe'), 'wb') as f:
            f.write(b'MZ' + b'\0' * 500)
        rid = self.add()
        res = self.lib.scan_root(rid)
        self.assertEqual((res['files'], res['added']), (3, 2))    # .exe never considered
        self.assertEqual(self.lib.scan_root(rid)['read'], 0)
        self.assertEqual(self.lib.roots()[0]['n_files'], 2)

    def scan(self, rid, closed=()):
        """-> (read, added, removed, unopened), and how many images each study has then"""
        opened, listed = shut(*closed)
        with opened, listed:
            res = self.lib.scan_root(rid)
        return (tuple(res[k] for k in ('read', 'added', 'removed', 'unopened')),
                {s['description']: s['n_images'] for s in self.lib.studies()})

    def test_the_list_grows_while_a_folder_is_scanned(self):
        for k in range(4):
            write_study(os.path.join(self.data, str(k)), series=((1, 'Axial', 32),))
        grown = []
        with mock.patch.multiple(hv_library, _FLUSH_EVERY=32, _NOTIFY_EVERY=64):
            self.lib.scan_root(self.add(), lambda done, total, committed: grown.append(
                (done, committed, len(self.lib.studies()))))
        self.assertEqual(grown, [(0, False, 0), (32, False, 0), (64, True, 2), (96, False, 2), (128, True, 4)])

    def test_what_is_kept_about_a_folder_goes_with_it(self):
        write_study(os.path.join(self.data, 'in', 'a'), series=((1, 'Axial', 2),))
        write_study(os.path.join(self.data, 'b'), series=((1, 'Axial', 2),))

        def left():
            return [self.lib._conn().execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0] for t in (
                'root', 'study', 'series', 'file', 'study_root', "meta WHERE key<>'last_root'")]
        inner = self.add(os.path.join(self.data, 'in'))
        self.lib.scan_root(inner)
        rid = self.add()                                                # takes over what is inside
        self.assertEqual(left(), [1, 1, 1, 2, 1, 2])
        self.lib.scan_root(rid)
        self.assertEqual(left(), [1, 2, 2, 4, 2, 2])
        shutil.rmtree(os.path.join(self.data, 'b'))
        self.lib.scan_root(rid)
        self.assertEqual(left(), [1, 1, 1, 2, 1, 2])
        self.lib.remove_root(rid)
        self.assertEqual(left(), [0, 0, 0, 0, 0, 1])                    # the version

    def test_a_number_is_not_given_to_another_folder(self):
        """A tab, or another window, may still know the one that had it."""
        folders = [os.path.join(self.tmp, name) for name in 'abcde']
        for f in folders:
            os.makedirs(os.path.join(f, 'in'))
        window = Library(self.lib.db_path)
        self.addCleanup(window.close)
        seen = [self.add(folders[0]), window.add_root(folders[1])[0]]
        self.lib.remove_root(seen[1])
        seen.append(window.add_root(folders[2])[0])
        window.remove_root(seen[2])
        window.remove_root(seen[0])
        seen.append(self.add(os.path.join(folders[3], 'in')))
        seen.append(self.add(folders[3]))                               # takes over what is inside
        self.lib.clear_index()
        self.lib.remove_root(seen[4])
        seen.append(window.create_collection('Cases', self.tmp))
        self.lib.wipe()
        seen.append(self.add(folders[4]))
        self.assertEqual(seen, sorted(set(seen)))
        # A library of an earlier version, which does not know how far it has got.
        numbers_again(self.lib)
        self.lib.remove_root(seen[-1])
        self.assertGreater(window.add_root(folders[0])[0], seen[-1])

    def test_a_file_that_could_not_be_opened_is_not_taken_for_another_kind(self):
        write_study(os.path.join(self.data, 'a'), series=((1, 'Axial', 10),), study_description='A')
        os.makedirs(os.path.join(self.data, 'b'))
        notes = os.path.join(self.data, 'b', 'notes')
        with open(notes, 'w') as f:
            f.write('nothing')
        images = [os.path.join(self.data, 'a', 'S001', f'IM{k:04d}.dcm') for k in range(1, 11)]
        rid = self.add()
        self.assertEqual(self.scan(rid, images[:3]), ((11, 7, 0, 3), {'A': 7}))
        self.assertEqual(self.scan(rid, images[1:3]), ((3, 1, 0, 2), {'A': 8}))
        self.assertEqual(self.scan(rid), ((2, 2, 0, 0), {'A': 10}))
        self.assertEqual(self.scan(rid), ((0, 0, 0, 0), {'A': 10}))                      # nor are the notes read again
        os.utime(images[0], (1, 1))                                      # one that is listed stays so
        self.assertEqual(self.scan(rid, images[:1]), ((1, 0, 0, 1), {'A': 10}))
        self.assertEqual(self.scan(rid), ((1, 1, 0, 0), {'A': 10}))
        os.utime(notes, (1, 1))
        with mock.patch.object(hv_library.pydicom, 'dcmread', side_effect=OSError("No tag to read")):    # pydicom's own
            self.assertEqual(self.lib.scan_root(rid)['unopened'], 0)
        self.assertEqual(self.scan(rid)[0], (0, 0, 0, 0))
        os.utime(images[0], (2, 2))
        with mock.patch.object(hv_library.pydicom, 'dcmread', side_effect=MemoryError):
            self.assertEqual(self.lib.scan_root(rid)['unopened'], 1)
        self.assertEqual(self.scan(rid), ((1, 1, 0, 0), {'A': 10}))
        self.assertIs(pickle.loads(pickle.dumps(hv_library.UNOPENED)), hv_library.UNOPENED)      # from a worker

    def test_a_folder_that_could_not_be_listed_is_not_taken_for_an_empty_one(self):
        """A network drive that goes away while it is looked through."""
        for name in 'ab':
            write_study(os.path.join(self.data, name), series=((1, 'Axial', 3), (2, 'Cor', 2)), study_description=name)
        rid = self.add()
        self.scan(rid)
        os.remove(os.path.join(self.data, 'a', 'S001', 'IM0001.dcm'))
        b = os.path.join(self.data, 'b')
        self.assertEqual(self.scan(rid, [b]), ((0, 0, 1, 5), {'a': 4, 'b': 5}))
        self.assertEqual(self.scan(rid, [os.path.join(b, 'S002')]), ((0, 0, 0, 2), {'a': 4, 'b': 5}))

        real = os.scandir

        class Entry:                                   # one file of which nothing is known
            def __init__(self, entry):
                self._entry = entry

            def __getattr__(self, name):
                return getattr(self._entry, name)

            def stat(self):
                if self.name == 'IM0002.dcm':
                    raise PermissionError(13, 'Permission denied')
                return self._entry.stat()

        @contextlib.contextmanager
        def entries(path):
            with real(path) as it:
                yield map(Entry, it)
        with mock.patch.object(hv_library.os, 'scandir', entries):
            self.assertEqual(self.scan(rid), ((0, 0, 0, 4), {'a': 4, 'b': 5}))
        before = self.lib.roots()
        opened, listed = shut(self.data)
        with opened, listed:
            res = self.lib.scan_root(rid)                                   # the whole folder: as if unplugged before
        self.assertEqual((res['offline'], res['removed'], self.lib.root_online(rid)), (True, 0, False))
        self.assertEqual(self.lib.roots(), [{**before[0], 'online': False}])
        shutil.rmtree(b)
        self.assertEqual(self.scan(rid), ((0, 0, 5, 0), {'a': 4}))
        self.assertTrue(self.lib.root_online(rid))

    def test_dcm_wins_is_decided_per_directory(self):
        a, _ = write_study(os.path.join(self.data, 'with_ext'), series=[(1, 'Ax', 2)])
        b, _ = write_study(os.path.join(self.data, 'no_ext'), series=[(1, 'Ax', 2)], ext='')
        rid = self.add()
        self.lib.scan_root(rid)
        self.assertEqual(set(self.by_uid()), {a, b})

    def test_another_file_of_the_same_size_and_time(self):
        """Programs that copy keep the time, and some give all files the same one."""
        place, other = os.path.join(self.data, 'a'), os.path.join(self.tmp, 'b')
        write_study(place, patient_name='KIM^ONE', patient_id='0001')
        uid, _series = write_study(other, patient_name='LEE^TWO', patient_id='0002')
        rid = self.add()
        self.lib.scan_root(rid)
        for k in range(1, 5):
            write_over(os.path.join(place, 'S001', f'IM000{k}.dcm'), os.path.join(other, 'S001', f'IM000{k}.dcm'))
        res = self.lib.scan_root(rid)
        self.assertEqual((res['read'], res['added']), (4, 4))
        self.assertEqual([(s['study_uid'], s['patient_id'], s['n_images']) for s in self.lib.studies()], [(uid, '0002', 4)])
        self.assertEqual(self.lib.scan_root(rid)['read'], 0)

        os.chmod(os.path.join(place, 'S001', 'IM0001.dcm'), 0o600)      # touched, by a virus scanner for one
        res = self.lib.scan_root(rid)
        self.assertIn((res['read'], res['added']), ((1, 0), (0, 0)))
        self.assertEqual(self.lib.scan_root(rid)['read'], 0)

    def test_a_drive_that_does_not_say_when_a_file_was_changed(self):
        write_study(os.path.join(self.data, 'a'))
        rid = self.add()
        with mock.patch.object(hv_library.sys, 'platform', 'win32'), \
                mock.patch.object(hv_library, 'changes_in', side_effect=OSError(1, 'no such thing')):
            self.assertEqual([self.lib.scan_root(rid)['read'] for _ in range(2)], [4, 0])
        self.assertEqual([self.lib.scan_root(rid)['read'] for _ in range(2)], [4, 0])      # (it does now)

    def test_an_index_that_does_not_know_when_files_were_changed(self):
        """Up to v4.12.  What has not been changed since its folder was added is not read again."""
        write_study(os.path.join(self.data, 'a'), patient_id='0001')
        rid = self.add(os.path.join(self.data, 'a'))
        self.lib.scan_root(rid)

        def forget(days):
            with self.lib._conn() as conn:
                conn.execute("UPDATE file SET changed=NULL")
                conn.execute("UPDATE root SET added_at=?", (time.time() + days * 86400,))
        forget(2)
        self.assertEqual(self.scan(rid)[0], (0, 0, 0, 0))
        self.assertEqual(self.lib._conn().execute("SELECT COUNT(*) FROM file WHERE changed IS NULL").fetchone(), (0,))
        for days in (0, -30):
            forget(days)
            self.assertEqual(self.scan(rid)[0], (4, 0, 0, 0))
            self.assertEqual(self.scan(rid)[0], (0, 0, 0, 0))
        forget(-30)
        outer, how, _inner = self.lib.add_root(self.data)
        self.assertEqual(how, 'merged')
        self.assertLess(self.lib._conn().execute("SELECT added_at FROM root WHERE id=?", (outer,)).fetchone()[0],
                        time.time() - 29 * 86400)
        self.assertEqual(self.scan(outer)[0], (4, 0, 0, 0))

    def test_v4_12_can_still_open_it(self):
        write_study(os.path.join(self.data, 'a'))
        rid = self.add()
        self.lib.scan_root(rid)
        with self.lib._conn() as conn:          # as it writes a file again
            conn.execute("INSERT INTO file(root_id, relpath, size, mtime_ns, sop_uid, series_id, instance_number, patient) "
                         "SELECT root_id, relpath, 1, 1, sop_uid, series_id, instance_number, patient FROM file WHERE true "
                         "ON CONFLICT(root_id, relpath) DO UPDATE SET size=excluded.size, mtime_ns=excluded.mtime_ns")
        self.assertEqual(self.scan(rid)[0][0], 4)
        self.assertEqual(hv_library.SCHEMA_VERSION, 3)

    def test_images_without_dcm_among_those_with_it(self):
        """Those are listed, too, unless they are the same ones twice."""
        folder = os.path.join(self.data, 'a')
        uid, (series,) = write_study(folder, series=[(1, 'Ax', 3)])
        folder = os.path.join(folder, 'S001')
        for name, k in (('IM0004', 4), ('1.2.840.5', 5), ('IM0006.IMA', 6)):
            write_file(os.path.join(folder, name), study_uid=uid, series_uid=series, instance_number=k)
        for name in ('README', 'notes.txt', 'IM0007.bak'):
            with open(os.path.join(folder, name), 'w') as f:
                f.write('this is not DICOM\n' * 50)
        for k in (1, 2):
            shutil.copy(os.path.join(folder, f'IM000{k}.dcm'), os.path.join(folder, f'IM000{k}'))
        rid = self.add()
        res = self.lib.scan_root(rid)
        self.assertEqual((res['files'], res['read'], res['added']), (9, 9, 6))
        self.assertEqual(self.by_uid()[uid]['n_images'], 6)
        self.assertEqual(len(self.lib.study_files(uid, rid)), 6)
        self.assertEqual(self.scan(rid)[0], (0, 0, 0, 0))

        os.remove(os.path.join(folder, 'IM0001.dcm'))                   # then the other one is the image
        self.assertEqual(self.scan(rid)[0][:3], (2, 1, 1))
        self.assertEqual(self.by_uid()[uid]['n_images'], 6)
        write_file(os.path.join(folder, 'IM0002.dcm'), study_uid=uid, series_uid=series, instance_number=9)
        self.scan(rid)
        self.assertEqual(self.by_uid()[uid]['n_images'], 7)             # and these are two images
        self.assertEqual(self.scan(rid)[0], (0, 0, 0, 0))

    def test_one_that_was_left_out_is_not_forgotten(self):
        uid, _series = write_study(os.path.join(self.data, 'a'), series=[(1, 'Ax', 1)])
        one = os.path.join(self.data, 'a', 'S001', 'IM0001.dcm')
        twin = shutil.copy(one, one[:-4])
        rid = self.add()
        self.scan(rid)
        os.remove(one)
        self.assertEqual(self.scan(rid, closed=[twin])[0], (1, 0, 1, 1))
        self.assertEqual(self.scan(rid)[1], {'Test study': 1})

    def test_those_without_uids_are_compared(self):
        folder = os.path.join(self.data, 'old')
        for k in (1, 2):
            path = os.path.join(folder, f'{k}.dcm')
            write_file(path, study_uid=None, series_uid=None, instance_number=k)
            ds = dcmread(path)
            del ds.SOPInstanceUID
            ds.save_as(path)
        shutil.copy(os.path.join(folder, '1.dcm'), os.path.join(folder, '1'))
        ds.PixelData = ds.PixelData[::-1]                               # another image of the same number
        ds.save_as(os.path.join(folder, '2'))
        rid = self.add()
        self.lib.scan_root(rid)
        self.assertEqual([s['n_images'] for s in self.lib.studies()], [3])

    def test_files_without_uids_group_by_folder(self):
        for k in (1, 2):
            write_file(os.path.join(self.data, 'old', f'IM{k}.dcm'), study_uid=None,
                       series_uid=None, instance_number=k)
        rid = self.add()
        self.lib.scan_root(rid)
        st = self.lib.studies()
        self.assertEqual(len(st), 1)
        self.assertEqual((st[0]['n_series'], st[0]['n_images']), (1, 2))

    def test_the_study_of_a_file(self):
        folders = [os.path.join(self.data, 'one', 'a'), os.path.join(self.data, 'one', 'b'),
                   os.path.join(self.tmp, 'two', 'a')]
        studies = [write_study(folder)[0] for folder in folders]
        for root in (os.path.join(self.data, 'one'), os.path.join(self.tmp, 'two')):
            self.lib.scan_root(self.add(root))
        for folder, uid in zip(folders, studies):
            for name in ('IM0001.dcm', 'IM0004.dcm'):
                self.assertEqual(self.lib.study_at(os.path.join(folder, 'S001', name)), uid)
        self.assertEqual(self.lib.study_at(os.path.join(folders[0], '..', 'b', 'S001', 'IM0002.dcm')), studies[1])
        for other in (os.path.join(folders[0], 'S001', 'IM0009.dcm'), os.path.join(self.tmp, 'x.dcm'), folders[0]):
            self.assertEqual(self.lib.study_at(other), '')

    def test_same_instance_twice_is_opened_once(self):
        study, series, sop = generate_uid(), generate_uid(), generate_uid()
        for name in ('IM1.dcm', 'copy of IM1.dcm'):
            write_file(os.path.join(self.data, 'a', name), study_uid=study,
                       series_uid=series, sop_uid=sop)
        rid = self.add()
        self.lib.scan_root(rid)
        self.assertEqual(len(self.lib.study_files(study, rid)), 1)
        cid = self.lib.create_collection('Mine', os.path.join(self.tmp, 'col'))
        for plan in ([f['sop'] for f in self.lib.copy_plan(cid, study, rid)['files']],
                     [f[2] for f in self.lib.export_plan(study, rid)['series'][0]['files']]):
            self.assertEqual(plan, [sop])

    def test_two_patients_with_the_same_series_and_image_uids(self):
        """One of them was missing, or had the name of the one and the images of
        the other: a series was known by its UID alone."""
        for same in (('series', 'sop'), ('series',)):
            for beside in (False, True):
                with self.subTest(same=same, one_folder=beside):
                    data = tempfile.mkdtemp(dir=self.tmp)
                    a, b = (os.path.join(data, n) for n in (('x', 'x/S001') if beside else ('a', 'b')))
                    one, two, series = write_twins(a, b, same)
                    ids = [self.add(p) for p in ([data] if beside or 'sop' in same else [a, b])]
                    for _ in range(2):
                        reads = [self.lib.scan_root(rid)['read'] for rid in ids]
                    self.assertEqual(sum(reads), 0)
                    for uid, name in ((one, 'ONE'), (two, 'TWO')):
                        s = self.by_uid()[uid]
                        ((rid, n),) = s['locations']
                        self.assertEqual((s['patient_name'], s['patient_id'], n, s['n_series']),
                                         (name, {'ONE': '1', 'TWO': '2'}[name], 3, 1))
                        files = self.lib.study_files(uid, rid)
                        self.assertEqual([str(dcmread(f).PatientName) for f in files], [name] * 3)
                        self.assertEqual({self.lib.study_at(f) for f in files}, {uid})
                        (strip,) = self.lib.series_of(uid, rid)
                        self.assertEqual((strip['series_uid'], strip['n_images']), (series, 3))
                        self.assertIn(strip['mid_path'], files)
                    for f in self.lib.study_files(two, self.by_uid()[two]['locations'][0][0]):
                        os.remove(f)
                    for rid in ids:
                        self.lib.scan_root(rid)
                    self.assertNotIn(two, self.by_uid())
                    self.assertEqual(self.by_uid()[one]['n_images'], 3)

    def test_a_study_with_files_of_several_patients(self):
        """The study UID is the same as well: one study, and the list says so."""
        uid = generate_uid()

        def study():
            return self.by_uid()[uid]

        def write(name, pid, folder, k, **tags):
            write_file(os.path.join(self.data, folder, f'{k}.dcm'), study_uid=uid, series_uid='1.2.3',
                       instance_number=k, patient_name=name, patient_id=pid, **tags)
        write('ONE', '1', 'a', 1)
        rid = self.add()
        self.lib.scan_root(rid)
        self.assertEqual(self.by_uid()[uid]['patients'], [])
        write('ONE', '1', 'a', 2)
        write('TWO', '2', 'a', 3)
        self.lib.scan_root(rid)
        self.assertEqual({(study()['patient_name'], study()['patient_id']), *study()['patients']},
                         {('ONE', '1'), ('TWO', '2')})
        self.assertEqual(len(study()['patients']), 1)                         # the one that is not listed
        os.remove(os.path.join(self.data, 'a', '3.dcm'))                    # gone: one patient again
        self.lib.scan_root(rid)
        self.assertEqual(self.by_uid()[uid]['patients'], [])
        elsewhere = os.path.join(self.tmp, 'elsewhere')                     # in another folder
        self.data, first = elsewhere, self.data
        write('THREE', '3', 'b', 1)
        self.lib.scan_root(self.add(elsewhere))
        self.assertEqual({study()['patient_id'], study()['patients'][0][1]}, {'1', '3'})
        exported = self.lib.export_to(os.path.join(self.tmp, 'out', 'library.db'))
        mine = Library(os.path.join(self.tmp, 'pc2', 'library.db'))
        self.addCleanup(mine.close)
        mine.import_from(exported)
        self.assertEqual((mine.studies()[0]['patients'], len(study()['patients'])), (study()['patients'], 1))
        self.lib.remove_root(rid)
        self.assertEqual(self.by_uid()[uid]['patients'], [])
        self.assertTrue(os.path.isdir(first))

    def test_what_is_another_patient(self):
        def same(*people):
            return hv_library._people({json.dumps(p) for p in people}, ('', '')) == []
        for a, b in ((('1', 'ONE', ''), ('1', 'ONE', '19700101')),
                     (('00123', 'ONE', ''), ('123', 'one', '')),
                     (('1', '홍길동', '19700101'), ('1', 'HONG GILDONG', '19700101')),      # written otherwise
                     (('1', '홍길동', ''), ('1', 'HONG GILDONG', '')),
                     (('1', 'HONG GILDONG', ''), ('1', 'HONG GIL DONG', '')),
                     (('1', 'HONG GILDONG', ''), ('1', 'HONGGILDONG', '')),
                     (('1', 'HONG GILDONG', ''), ('1', 'GILDONG HONG', '')),
                     (('1', 'ONE', '19700101'), ('1', 'TWO', '19700101')),                   # has another name now
                     (('1', 'ONE', ''), ('', '', '')),                                       # nothing is known
                     (('1', 'ONE', ''), ('ANONYMOUS', 'Anonymous', '')),
                     (('1', '홍길동', '19700101'), ('', 'HONG GILDONG', '19700101'))):
            with self.subTest(a=a, b=b):
                self.assertTrue(same(a, b))
        for a, b in ((('1', 'ONE', '19700101'), ('2', 'ONE', '19700101')),
                     (('1', 'ONE', '19700101'), ('1', 'TWO', '19800101')),                   # of another hospital
                     (('1', '홍길동', '19700101'), ('1', 'HONG GILDONG', '19800101')),
                     (('X', 'ANON 001', ''), ('X', 'CASE 002', '')),
                     (('', 'ONE', ''), ('', 'TWO', '')),
                     (('0', 'ONE', '19000101'), ('0', 'TWO', '19000101'))):                  # emptied, or all the same
            with self.subTest(a=a, b=b):
                self.assertFalse(same(a, b))
        people = hv_library._people({json.dumps(p) for p in (
            ('', '', ''), ('1', 'ONE', ''), ('1', 'ONE X', ''), ('2', 'TWO', ''), ('3', 'THREE', ''))}, ('TWO', '2'))
        self.assertEqual(sorted(people), [('ONE', '1'), ('THREE', '3')])   # besides the one that is listed
        for listed, others in ((('ONE', '1'), [('TWO', '2')]),                # written otherwise
                               (('', ''), [('ONE', '1'), ('TWO', '2')]),    # nothing is known of that one
                               (('GONE', '7'), [('ONE', '1'), ('TWO', '2')])):
            with self.subTest(listed=listed):
                self.assertEqual(sorted(hv_library._people({json.dumps(p) for p in (
                    ('1', 'ONE', ''), ('1', 'ONE X', ''), ('2', 'TWO', ''), ('', '', ''))}, listed)), others)
        self.assertEqual(hv_library._people({json.dumps(p) for p in (
            ('1', '홍길동', '19700101'), ('1', 'HONG GILDONG', '19800101'))}, ('홍길동', '1')), [('HONG GILDONG', '1')])

    @staticmethod
    def header(pid='', name='', born='', study='1.1', removed=''):
        ds = Dataset()
        ds.PatientID, ds.PatientName, ds.PatientBirthDate, ds.PatientIdentityRemoved = pid, name, born, removed
        ds.StudyInstanceUID = study
        return ds

    @staticmethod
    def told(headers, study_of=lambda image: ''):
        """-> ([the headers of one patient of a study, as '013'], what tell_apart says)"""
        images = [(os.path.join('folder', str(i)), ds) for i, ds in enumerate(headers)]
        said = hv_library.tell_apart(images, study_of)
        whose = {}
        for i, ds in enumerate(headers):
            whose[ds.whose] = whose.get(ds.whose, '') + str(i)
        return sorted(whose.values()), said

    def test_whose_images_are_not_put_together(self):
        def together(a, b):
            both = [self.told([self.header(*who) for who in people])[0] for people in ((a, b), (b, a))]
            self.assertEqual(both[0], both[1])
            return both[0] == ['01']
        for a, b in ((('000123', '김민', ''), ('123', 'KIM^MIN', '')),                       # written in two ways
                     (('1', '김민', '20000101'), ('1', 'KIM^MIN', '20000101')),
                     (('1', 'ONE', '19700101'), ('1', 'ONE', '19710101')),                   # one number: corrected
                     (('', 'HONG^GIL DONG', '19700101'), ('', 'hong^gil-dong', '19700101')),
                     (('', 'ONE', '19700101'), ('', 'ONE', '19000101')),                     # an emptied date
                     (('1', 'KIM^MIN', '20000101'), ('', 'KIM^MIN', '')),
                     (('', '', ''), ('1', 'ONE', '19700101')),
                     (('', '', ''), ('', '', '')),
                     (('000', 'ANONYMOUS', ''), ('000', 'ANONYMOUS', ''))):
            with self.subTest(a=a, b=b):
                self.assertTrue(together(a, b))
        for a, b in ((('', '', '20000101'), ('', '', '19820303')),
                     (('', 'KIM^MIN', '20000101'), ('', 'KIM^MIN', '19820303')),
                     (('1', 'KIM^MIN', '20000101'), ('', 'KIM^MIN', '19820303')),
                     (('1', 'KIM^MIN', '20000101'), ('2', 'KIM^MIN', '20000101')),
                     (('1', 'ONE', '19700101'), ('1', 'TWO', '19800101')),                   # of another hospital
                     # a birth date is no proof, twins have one: without two numbers the name has to be the same
                     (('', 'KIM^MIN', '20000101'), ('', 'KIM^SUN', '20000101')),
                     (('1', 'KIM^MIN', '20000101'), ('', 'KIM^SUN', '20000101')),
                     (('', 'KIM^MIN', '20000101'), ('', '박서준', '20000101')),
                     (('', 'KIM^MIN', '20000101'), ('', '김민', '20000101')),
                     (('1', 'KIM^MIN', '20000101'), ('', '박서준', '20000101')),
                     (('', 'LEE^JIN', '20000101'), ('', 'LEE^INJ', '20000101')),
                     (('', 'KIM^JI MIN', '20000101'), ('', 'KIM^MIN JI', '20000101')),
                     (('', 'ONE', '19000101'), ('', '하나', '19000101')),
                     (('1', 'ONE', '19700101'), ('000', 'ONE', '19700101')),
                     # of a copy that says nobody
                     (('1', 'ONE', '19700101'), ('000', 'ANONYMOUS', '')),
                     (('1', 'ONE', '19700101'), ('', 'ANONYMOUS', '')),
                     (('1', 'ONE', ''), ('1', 'ONE', '', '1.1', 'YES')),
                     (('1', 'ONE', ''), ('', '', '', '1.1', 'YES'))):
            with self.subTest(a=a, b=b):
                self.assertFalse(together(a, b))
        one, two = (hv_library._Person([hv_library._as_who(pid, 'KIM MIN', '20000101')]) for pid in ('1', '000'))
        self.assertTrue(one.is_not(two))

    def test_a_series_with_the_files_of_several_patients(self):
        one, two = ('1', 'KIM^MIN', '20000101'), ('2', 'LEE^TWO', '19820303')
        for people, wanted, said in (
                ((one, one, one), ['012'], (1, False)),
                ((one, two, one, two), ['02', '13'], (2, False)),
                ((one, ('', '', ''), ('0001', '김민', '20000101')), ['012'], (1, False)),
                ((('', '', ''), one, two), ['0', '1', '2'], (2, True)),                      # whose is the first?
                ((('', '', ''), ('', 'KIM^MIN', ''), two, one), ['0', '13', '2'], (2, True)),
                ((('1', '', ''), ('', 'A', ''), ('', 'B', '')), ['0', '1', '2'], (2, True)),  # or the number?
                ((('1', '', '20000101'), ('', 'KIM', ''), ('', 'LEE', '')), ['0', '1', '2'], (2, True)),
                ((('1', '', ''), ('1', 'A', ''), ('1', 'B', ''), ('2', 'C', '')), ['0', '1', '2', '3'], (3, True)),
                ((('1', 'A', ''), ('1', '', ''), ('2', 'B', '')), ['01', '2'], (2, False)),
                # a number that has the name in both ways, or two dates; and one that has not
                ((('01', 'KIM MIN', ''), ('1', '김민', ''), ('', 'KIM^MIN', ''), ('', '김민', '')), ['0123'], (1, False)),
                ((('1', 'A', '19700101'), ('1', 'A', '19710101'), ('', 'A', '19700101'), ('', '', '19710101')), ['0123'],
                 (1, False)),
                ((('1', 'A', ''), ('', 'A', '19700101'), ('', 'A', '19710101')), ['0', '1', '2'], (2, True)),
                ((('', 'A', ''), ('1', 'A', '19700101'), ('2', 'A', '')), ['0', '1', '2'], (2, True)),
                ((('', 'A', '19700101'), ('1', 'A', '19700101'), ('2', 'A', '')), ['0', '1', '2'], (2, True)),
                ((('1', 'A', ''), ('1', '', ''), ('', 'A', '')), ['012'], (1, False)),
                ((('', 'BETA', ''), ('2', 'BETA', ''), ('1', '', ''), ('1', 'ALPHA', '')), ['01', '23'], (2, False))):
            for order in itertools.permutations(range(len(people))):
                with self.subTest(people=people, order=order):
                    headers = [self.header(*people[i]) for i in order]
                    parts, found = self.told(headers)
                    parts = sorted(''.join(sorted(str(order[int(i)]) for i in part)) for part in parts)
                    self.assertEqual((parts, found), (sorted(wanted), said))
                    unsure = {i for i, ds in zip(order, headers) if not ds.whose[2]}
                    self.assertEqual(unsure, {0} if said[1] else set())
                    self.assertEqual(hv_library.says_most(headers).PatientID.lstrip('0'), '1')

    def test_a_header_that_is_written_wrongly_is_no_reason_not_to_open_the_folder(self):
        proper, no_charset, odd = self.header('1', '김민'), self.header('1'), self.header()
        no_charset.PatientName = PersonName('김민'.encode('euc-kr'))
        odd[0x00100010] = RawDataElement(Tag(0x00100010), 'US', 3, b'abc', 0, False, True)
        odd[0x00100020] = RawDataElement(Tag(0x00100020), 'LO', 5, b'1\\1\\2', 0, False, True)
        odd.PatientBirthDate = '1970'
        self.assertEqual(self.told([proper, no_charset, odd]), (['012'], (1, False)))
        self.assertEqual(no_charset.who, proper.who)

    def test_how_many_patients_there_are(self):
        one, two = ('1', 'KIM^MIN', '20000101'), ('2', 'LEE^TWO', '19820303')
        for people, wanted in ((((*one, '1.1'), (*one, '1.2')), (1, False)),
                               (((*one, '1.1'), (*two, '1.2'), (*one, '1.3')), (2, False)),
                               ((one, ('0001', '김민', '20000101', '1.2')), (1, False)),
                               ((('', '', '', '1.1'), ('', '', '', '1.2')), (1, False)),     # nothing is said of any
                               ((one, ('', '', '', '1.2')), (1, True)),                      # not said to be the same
                               ((one, ('', 'KIM^MIN', '', '1.2')), (1, False)),
                               ((one, ('', 'KIM^MIN', '19820303', '1.2')), (2, False)),
                               ((('', 'KIM^MIN', ''), ('5', '', '', '1.2')), (2, False)),
                               ((one, two, ('3', 'PARK', '')), (3, False)),
                               # the one name is that of the second number, whatever comes first
                               ((('', 'BETA', ''), ('B', 'BETA', ''), ('A', '', ''), ('A', 'ALPHA', '')), (2, False)),
                               ((('', 'BETA', '', '1.1'), ('B', 'BETA', '', '1.2'), ('A', '', '', '1.3'),
                                 ('A', 'ALPHA', '', '1.4')), (2, False))):
            for order in itertools.permutations(people):
                with self.subTest(people=order):
                    self.assertEqual(self.told([self.header(*who) for who in order])[1], wanted)

    def test_which_study_files_without_a_uid_are_of(self):
        """As the library has them, and it is asked once for each patient of a folder."""
        asked = []
        def study_of(image):
            asked.append(image[0])
            return {'k1': 'x2-1', 'k2': 'x2-1'}.get(os.path.basename(os.path.dirname(image[0])), '')
        def whose(*folders):
            images = [(os.path.join(folder, str(i)), self.header('1', 'ONE', study='')) for i, folder in enumerate(folders)]
            self.assertEqual(hv_library.tell_apart(images, study_of), (1, False))
            return len({ds.whose for _path, ds in images})
        self.assertEqual((whose('k1', 'k2'), whose('a', 'a'), whose('a', 'b'), whose('a', 'k1')), (1, 1, 2, 2))
        asked.clear()
        whose(*['a'] * 5)
        self.assertEqual(len(asked), 1)

    def test_thousands_of_patients_are_told_apart_soon(self):
        """A program that gives every file another ID, or another name."""
        for people, unknown in ([(f'A{i}', 'X', '19700101') for i in range(3000)], False), (
                [('', f'A{i}', '') for i in range(1000)], False), (
                [(f'A{i}', 'X', '') for i in range(3000)] + [('', '', '')], True):
            headers = [self.header(*who) for who in people]
            before = time.perf_counter()
            self.assertEqual(self.told(headers)[1], (len(headers) - unknown, unknown))
            self.assertLess(time.perf_counter() - before, 3)

    def test_the_picture_of_a_series_is_a_file_that_is_opened(self):
        """Of two copies of an image only the first is, and with the same UIDs they may be of two patients."""
        study, series, sops = generate_uid(), generate_uid(), [generate_uid() for _ in range(3)]
        for folder, pid in (('a', 'X1'), ('b', 'X2')):
            for k, sop in enumerate(sops, 1):
                write_file(os.path.join(self.data, folder, f'{k}.dcm'), study_uid=study, series_uid=series, sop_uid=sop,
                           instance_number=k, patient_id=pid, patient_name=pid)
        rid = self.lib.add_root(self.data)[0]
        self.lib.scan_root(rid)
        found, = [s for s in self.lib.series_of(study, rid)]
        self.assertEqual(found['n_images'], 6)
        files = self.lib.study_files(study, rid)
        self.assertEqual({os.path.basename(os.path.dirname(path)) for path in files}, {'a'})
        self.assertIn(found['mid_path'], files)
        self.assertEqual(os.path.basename(found['mid_path']), '2.dcm')

    def test_images_of_a_study_that_all_have_the_same_uid(self):
        """Taken for copies of one image, only the first was opened."""
        study, sop = generate_uid(), generate_uid()
        for k in range(1, 4):
            write_file(os.path.join(self.data, 'a', f'{k}.dcm'), study_uid=study, series_uid='1.2.3',
                       sop_uid=sop, instance_number=k)
        write_file(os.path.join(self.data, 'a', 'other series.dcm'), study_uid=study, series_uid='1.2.4', sop_uid=sop)
        shutil.copy(os.path.join(self.data, 'a', '2.dcm'), os.path.join(self.data, 'a', 'z again.dcm'))
        rid = self.add()
        self.lib.scan_root(rid)
        self.assertEqual([os.path.basename(p) for p in self.lib.study_files(study, rid)],
                         ['1.dcm', '2.dcm', '3.dcm', 'other series.dcm'])

    def test_one_study_is_found_without_reading_the_whole_folder(self):
        """Asked for every study when many are copied or exported, and on every
        click in the list: with 500,000 files it took 0.1 s each time."""
        study, _series = write_study(os.path.join(self.data, 'a'))
        rid = self.add()
        self.lib.scan_root(rid)
        cid = self.lib.create_collection('Mine', os.path.join(self.tmp, 'col'))
        self.lib.copy_into(cid, [self.lib.copy_plan(cid, study, rid)])
        self.lib.scan_root(cid)
        conn, asked = self.lib._conn(), []
        conn.set_trace_callback(asked.append)
        self.lib.study_files(study, rid)
        self.lib.series_of(study, rid)
        self.lib.export_plan(study, rid)
        self.lib.copy_plan(cid, study, rid)
        self.lib.trash_list(cid, study)
        conn.set_trace_callback(None)
        asked = [q for q in asked if 'file f' in q]
        self.assertEqual(len(asked), 9)
        for question in asked:
            plan = ' / '.join(r[3] for r in conn.execute('EXPLAIN QUERY PLAN ' + question))
            self.assertRegex(plan, r'INDEX file_series|\(root_id=\? AND relpath>\? AND relpath<\?\)')     # or a subfolder

    def test_cancel_keeps_a_consistent_partial_index(self):
        write_study(os.path.join(self.data, 'a'), series=[(1, 'Ax', 40)])
        rid = self.add()
        cancel = threading.Event()

        def progress(done, total, _committed):
            if done >= hv_library._BATCH:
                cancel.set()

        res = self.lib.scan_root(rid, progress=progress, cancel=cancel)
        self.assertTrue(res['cancelled'])
        self.assertEqual(self.lib.studies()[0]['n_images'], hv_library._BATCH)
        self.assertIsNone(self.lib.roots()[0]['last_scan'])
        res = self.lib.scan_root(rid)                         # picks up the rest
        self.assertEqual(res['read'], 40 - hv_library._BATCH)
        self.assertEqual(self.lib.studies()[0]['n_images'], 40)


class SubfolderTests(LibraryCase):
    def test_the_folder_of_each_study_is_recorded(self):
        deep, _ = write_study(os.path.join(self.data, 'group A', 'case 1'),
                              series=[(1, 'Ax', 2), (2, 'Cor', 2)])
        one_series, _ = write_study(os.path.join(self.data, 'group A', 'case 2'),
                                    series=[(1, 'Ax', 2)])
        top = generate_uid()
        write_file(os.path.join(self.data, 'loose.dcm'), study_uid=top, series_uid=generate_uid())
        spread = generate_uid()                     # one study, files in two branches
        for folder in ('x', 'y'):
            write_file(os.path.join(self.data, folder, 'im.dcm'), study_uid=spread,
                       series_uid=generate_uid())
        rid = self.add()
        self.lib.scan_root(rid)
        st = self.by_uid()
        self.assertEqual(st[deep]['subdirs'], {rid: 'group A/case 1'})
        # A study of one series lies in that series' folder.
        self.assertEqual(st[one_series]['subdirs'], {rid: 'group A/case 2/S001'})
        self.assertEqual(st[top]['subdirs'], {rid: ''})
        self.assertEqual(st[spread]['subdirs'], {rid: ''})

    def test_common_folder_of_sorted_paths(self):
        f = hv_library._common_dir
        self.assertEqual(f('a/b/1.dcm', 'a/b/1.dcm'), 'a/b')
        self.assertEqual(f('a/b1/x', 'a/b2/y'), 'a')            # not 'a/b'
        self.assertEqual(f('a/b/x', 'a/bb/y'), 'a')
        self.assertEqual(f('x.dcm', 'y.dcm'), '')
        self.assertEqual(f('가/나1/x', '가/나2/y'), '가')

    def test_folding_an_inner_folder_into_an_outer_one_moves_the_subfolder(self):
        uid, _ = write_study(os.path.join(self.data, 'in', 'case'), series=[(1, 'A', 2), (2, 'B', 2)])
        inner = self.add(os.path.join(self.data, 'in'))
        self.lib.scan_root(inner)
        self.assertEqual(self.by_uid()[uid]['subdirs'], {inner: 'case'})
        outer = self.add(self.data)
        self.assertEqual(self.by_uid()[uid]['subdirs'], {outer: 'in/case'})


class ExecutorTests(LibraryCase):
    def test_reads_through_an_executor(self):
        uid, _ = write_study(os.path.join(self.data, 'a'), series=[(1, 'Ax', 100)])
        rid = self.add()
        with ThreadPoolExecutor(3) as ex:
            res = self.lib.scan_root(rid, get_executor=lambda: ex)
        self.assertEqual(res['added'], 100)
        self.assertEqual(self.by_uid()[uid]['n_images'], 100)

    def test_falls_back_when_the_executor_breaks(self):
        uid, _ = write_study(os.path.join(self.data, 'a'), series=[(1, 'Ax', 100)])
        rid = self.add()
        ex = ThreadPoolExecutor(2)
        calls, discarded = [], []

        def get_executor():
            calls.append(1)
            if len(calls) == 2:
                ex.shutdown(wait=True)          # later submits now raise
            return ex

        res = self.lib.scan_root(rid, get_executor=get_executor,
                                 discard_executor=discarded.append)
        self.assertEqual(res['added'], 100)
        self.assertEqual(self.by_uid()[uid]['n_images'], 100)
        self.assertEqual(discarded, [ex])


class RootTests(LibraryCase):
    def test_overlapping_folders_are_never_indexed_twice(self):
        uid, _ = write_study(os.path.join(self.data, 'year', 'dec'), series=[(1, 'Ax', 3)])
        inner = os.path.join(self.data, 'year', 'dec')
        rid, outcome, _ = self.lib.add_root(inner)
        self.assertEqual(outcome, 'added')
        self.lib.scan_root(rid)

        self.assertEqual(self.lib.add_root(inner + os.sep)[:2], (rid, 'exists'))
        deeper = os.path.join(inner, 'S001')
        self.assertEqual(self.lib.add_root(deeper)[:2], (rid, 'inside'))

        outer, outcome, n = self.lib.add_root(os.path.join(self.data, 'year'))
        self.assertEqual((outcome, n), ('merged', 1))
        self.assertEqual([r['id'] for r in self.lib.roots()], [outer])
        self.assertEqual(self.by_uid()[uid]['locations'], [(outer, 3)])
        self.assertEqual(self.lib.scan_root(outer)['read'], 0)   # rows were carried over
        self.assertEqual(len(self.lib.study_files(uid, outer)), 3)

    def test_unplugged_folder_stays_listed_as_offline(self):
        uid, _ = write_study(os.path.join(self.data, 'usb', 'a'), series=[(1, 'Ax', 2)])
        usb = os.path.join(self.data, 'usb')
        rid = self.add(usb)
        self.lib.scan_root(rid)

        os.rename(usb, usb + '-unplugged')
        self.assertTrue(self.lib.scan_root(rid)['offline'])
        st = self.by_uid()[uid]
        self.assertEqual(st['n_images'], 2)
        self.assertFalse(self.lib.roots()[0]['online'])
        self.assertIsNone(self.lib.pick_root(st['locations']))

        os.rename(usb + '-unplugged', usb)
        self.lib.refresh_online()
        self.assertEqual(self.lib.pick_root(st['locations']), rid)

    def test_study_in_two_folders_is_one_row(self):
        tags = dict(series=[(1, 'Ax', 4)], study_uid=generate_uid())
        write_study(os.path.join(self.data, 'one', 'a'), **tags)
        write_study(os.path.join(self.data, 'two', 'a'), **tags)
        shutil.rmtree(os.path.join(self.data, 'two', 'a', 'S001'))
        write_study(os.path.join(self.data, 'two', 'a'), series=[(1, 'Ax', 2)],
                    study_uid=tags['study_uid'])
        r1 = self.add(os.path.join(self.data, 'one'))
        r2 = self.add(os.path.join(self.data, 'two'))
        self.lib.scan_root(r1)
        self.lib.scan_root(r2)
        st = self.lib.studies()
        self.assertEqual(len(st), 1)
        self.assertEqual(sorted(st[0]['locations']), [(r1, 4), (r2, 2)])
        self.assertEqual(self.lib.pick_root(st[0]['locations']), r1)        # most files
        self.assertEqual(self.lib.pick_root(st[0]['locations'], prefer=r2), r2)

        self.lib.remove_root(r1)
        self.assertEqual(self.lib.studies()[0]['locations'], [(r2, 2)])
        self.lib.remove_root(r2)
        self.assertEqual(self.lib.studies(), [])
        self.assertTrue(os.path.isdir(os.path.join(self.data, 'one', 'a')))  # files untouched


class UserDataTests(LibraryCase):
    def setUp(self):
        super().setUp()
        self.uid, _ = write_study(os.path.join(self.data, 'a'), series=[(1, 'Ax', 2)])
        self.rid = self.add()
        self.lib.scan_root(self.rid)

    def test_status_star_memo_tags(self):
        self.lib.mark_opened(self.uid)
        self.assertEqual(self.by_uid()[self.uid]['status'], hv_library.STATUS_ACTIVE)
        self.lib.set_status([self.uid], hv_library.STATUS_DONE)
        self.lib.mark_opened(self.uid)                       # does not reopen a finished study
        self.lib.set_flagged([self.uid], True)
        self.lib.set_comment(self.uid, 'S6 lesion')
        self.lib.set_tags(self.uid, ' HCC ; LR-4,, HCC ')
        st = self.by_uid()[self.uid]
        self.assertEqual(st['status'], hv_library.STATUS_DONE)
        self.assertTrue(st['flagged'])
        self.assertEqual(st['comment'], 'S6 lesion')
        self.assertEqual(st['tags'], 'HCC, LR-4')
        self.assertIsNotNone(st['opened_at'])

    def test_rebuild_keeps_entries_and_wipe_removes_them(self):
        self.lib.set_comment(self.uid, 'keep me')
        self.lib.clear_index()
        self.assertEqual(self.lib.studies(), [])
        self.assertEqual(len(self.lib.roots()), 1)
        self.lib.scan_root(self.rid)
        self.assertEqual(self.by_uid()[self.uid]['comment'], 'keep me')

        self.lib.wipe()
        self.assertEqual((self.lib.studies(), self.lib.roots()), ([], []))
        with open(self.lib.db_path, 'rb') as f:
            self.assertNotIn(b'keep me', f.read())
        self.assertTrue(os.path.exists(os.path.join(self.data, 'a', 'S001', 'IM0001.dcm')))

    def test_nothing_of_a_folder_that_was_taken_off_is_left_in_the_file(self):
        """SQLite only marks the place as free.  What is in it goes along into an exported file."""
        there = os.path.join(self.tmp, 'other')
        for n in range(30):
            write_study(os.path.join(there, f'SECRET{n:03d}'), series=((1, 'Axial', 3),), patient_name=f'SECRET^{n:03d}')

        def names(path):
            return sum(Path(path + end).read_bytes().count(b'SECRET')
                       for end in ('', '-wal') if os.path.exists(path + end))
        out = os.path.join(self.tmp, 'out', 'library.db')
        for was_before in (False, True):                        # deleted by a version that left it there
            other = self.lib.add_root(there)[0]
            self.lib.scan_root(other)
            self.assertGreater(names(self.lib.db_path), 100)
            if was_before:
                conn = self.lib._conn()
                conn.execute("PRAGMA secure_delete=OFF")
                with mock.patch.object(self.lib, '_shrink'):
                    self.lib.remove_root(other)
                conn.execute("PRAGMA wal_checkpoint(TRUNCATE)")
                self.assertGreater(names(self.lib.db_path), 100)
                self.lib.export_to(out)
                self.assertEqual(names(out), 0)
                conn.execute("PRAGMA secure_delete=ON")
                other = self.lib.add_root(os.path.join(self.tmp, 'none'))[0]
            self.lib.remove_root(other)
            self.assertEqual(names(self.lib.db_path), 0)
            self.assertEqual(len(self.lib.studies()), 1)
        self.lib.close()                                        # on every thread, not only on the first
        self.assertEqual(self.lib._conn().execute("PRAGMA secure_delete").fetchone(), (1,))

    def test_the_file_is_in_use_when_a_folder_is_taken_off(self):
        other = sqlite3.connect(self.lib.db_path)
        self.addCleanup(other.close)
        other.execute("BEGIN")
        other.execute("SELECT COUNT(*) FROM file").fetchone()        # another window reads
        start = time.monotonic()
        self.lib.remove_root(self.rid)
        self.assertLess(time.monotonic() - start, 5)
        self.assertEqual((self.lib.studies(), self.lib.roots()), ([], []))
        self.assertEqual(self.lib._conn().execute("PRAGMA busy_timeout").fetchone(), (15000,))
        self.assertGreater(self.names(), 0)                  # what the other one reads
        self.lib.tidy()
        self.assertGreater(self.names(), 0)
        other.execute("COMMIT")
        self.lib.tidy()                                              # after the next scan
        self.assertEqual((self.names(), self.lib.setting('shrink')), (0, ''))
        with mock.patch.object(self.lib, '_shrink') as again:
            self.lib.tidy()
        again.assert_not_called()

    def names(self, path=None):
        """How often the study is in the file, or in what was entered last."""
        path = path or self.lib.db_path
        return sum(Path(path + end).read_bytes().count(self.uid.encode())
                   for end in ('', '-wal') if os.path.exists(path + end))

    def test_the_file_was_in_use_until_the_program_ended(self):
        """Then it is written anew when it is opened.  So it is if it could not be at all."""
        path = self.lib.db_path
        for how in ('read', 'refused'):
            with self.subTest(how):
                other = sqlite3.connect(path)
                if how == 'read':
                    other.execute("BEGIN")
                    other.execute("SELECT COUNT(*) FROM file").fetchone()
                    self.lib.remove_root(self.rid)
                else:
                    with mock.patch.object(Library, '_shrink'):
                        self.lib.wipe()
                out = os.path.join(self.tmp, 'out', 'library.db')
                self.lib.export_to(out)
                self.assertEqual(self.names(out), 0)
                with contextlib.closing(sqlite3.connect(out)) as conn:
                    self.assertEqual(conn.execute("SELECT * FROM meta WHERE key='shrink'").fetchall(), [])
                self.lib.close()
                self.assertEqual(self.names() > 0, how == 'read')
                other.close()
                self.lib = Library(path)
                self.addCleanup(self.lib.close)
                self.assertEqual((self.names(), self.lib.setting('shrink')), (0, ''))
                self.rid = self.add()
                self.lib.scan_root(self.rid)
                self.assertGreater(self.names(), 0)

    def test_writes_from_another_thread(self):
        seen = []

        def worker():
            self.lib.set_comment(self.uid, 'from a thread')
            seen.append(self.by_uid()[self.uid]['comment'])
            self.lib.close()

        t = threading.Thread(target=worker)
        t.start()
        t.join()
        self.assertEqual(seen, ['from a thread'])
        self.assertEqual(self.by_uid()[self.uid]['comment'], 'from a thread')


class FilterTests(LibraryCase):
    """Saved filters of the study list."""

    def setUp(self):
        super().setUp()
        write_study(os.path.join(self.data, 'a', 'b'), series=[(1, 'Ax', 2)])
        write_study(os.path.join(self.data, 'c'), series=[(1, 'Ax', 2)])
        self.rid = self.add()
        self.lib.scan_root(self.rid)

    def views(self, lib=None):
        return {f['name']: f['view'] for f in (lib or self.lib).filters()}

    def test_what_is_saved_comes_back(self):
        self.assertEqual(self.lib.filters(), [])
        self.lib.save_filter('간 CT', ('quick', 'all'), '간 liver', 7, {'CT', 'MR'})
        self.lib.save_filter('here', ('root', self.rid), 'x')
        self.lib.save_filter('below', ('dir', self.rid, 'a/b'), mods=['CT'])
        self.assertEqual(self.lib.filters(), [
            {'name': '간 CT', 'view': ('quick', 'all'), 'text': '간 liver', 'days': 7,
             'mods': {'CT', 'MR'}},
            {'name': 'here', 'view': ('root', self.rid), 'text': 'x', 'days': None, 'mods': set()},
            {'name': 'below', 'view': ('dir', self.rid, 'a/b'), 'text': '', 'days': None,
             'mods': {'CT'}}])

    def test_replace_rename_delete(self):
        for name in ('one', 'two', 'three'):
            self.lib.save_filter(name, ('quick', 'all'), name)
        self.lib.save_filter('two', ('quick', 'today'), 'other')
        self.assertEqual([(f['name'], f['text']) for f in self.lib.filters()],     # in its place
                         [('one', 'one'), ('two', 'other'), ('three', 'three')])
        self.assertFalse(self.lib.rename_filter('one', 'three'))
        self.assertTrue(self.lib.rename_filter('one', 'uno'))
        self.lib.delete_filter('two')
        self.assertEqual(list(self.views()), ['uno', 'three'])

    def test_a_folder_taken_off_the_list_and_added_again(self):
        self.lib.save_filter('f', ('dir', self.rid, 'a'), 'x')
        self.lib.remove_root(self.rid)
        self.assertEqual(self.views(), {'f': None})
        other = os.path.join(self.tmp, 'other')
        os.makedirs(other)
        self.assertNotEqual(self.add(other), self.rid)
        self.assertEqual(self.views(), {'f': None})
        rid = self.add()
        self.assertEqual(self.views(), {'f': ('dir', rid, 'a')})

    def test_a_folder_that_becomes_part_of_another(self):
        self.lib.save_filter('all of it', ('root', self.rid), 'x')
        self.lib.save_filter('part', ('dir', self.rid, 'a'), 'x')
        rid = self.add(self.tmp)
        self.assertEqual(self.views(), {'all of it': ('dir', rid, 'data'), 'part': ('dir', rid, 'data/a')})

    def test_kept_when_the_index_is_rebuilt_and_gone_after_wipe(self):
        self.lib.save_filter('f', ('quick', 'all'), 'x')
        self.lib.clear_index()
        self.assertEqual(list(self.views()), ['f'])
        self.lib.wipe()
        self.assertEqual(self.lib.filters(), [])

    def test_unreadable_ones_do_no_harm(self):
        for stored in ('{', '[1, {"text": "x"}]', 'null', '{"name": "x"}'):
            self.lib.set_setting('filters', stored)
            self.assertEqual(self.lib.filters(), [], stored)
        self.lib.set_setting('filters', '[{"name": "x", "days": "7", "mods": null}]')
        self.assertEqual(self.lib.filters(), [
            {'name': 'x', 'view': ('quick', 'all'), 'text': '', 'days': None, 'mods': set()}])


class StorageTests(LibraryCase):
    def test_damaged_database_is_set_aside(self):
        path = os.path.join(self.tmp, 'bad', 'library.db')
        os.makedirs(os.path.dirname(path))
        with open(path, 'wb') as f:
            f.write(b'this is not a sqlite file' * 100)
        lib = Library(path)
        self.addCleanup(lib.close)
        self.assertEqual(lib.roots(), [])
        self.assertTrue(any('.damaged-' in n for n in os.listdir(os.path.dirname(path))))

    def test_newer_schema_drops_the_cache_but_not_the_user_data(self):
        uid, _ = write_study(os.path.join(self.data, 'a'), series=[(1, 'Ax', 2)])
        rid = self.add()
        self.lib.scan_root(rid)
        self.lib.set_comment(uid, 'still here')
        self.lib.close()

        conn = sqlite3.connect(self.lib.db_path)
        conn.execute("UPDATE meta SET value='0' WHERE key='schema_version'")
        conn.commit()
        conn.close()

        lib = Library(self.lib.db_path)
        self.addCleanup(lib.close)
        self.assertEqual(lib.studies(), [])
        self.assertEqual([r['id'] for r in lib.roots()], [rid])
        lib.scan_root(rid)
        self.assertEqual(lib.studies()[0]['comment'], 'still here')

    def reopened(self, version):
        """The library, once an earlier version has written it."""
        self.lib.close()
        as_version(version, self.lib.db_path)
        lib = Library(self.lib.db_path)
        self.addCleanup(lib.close)
        return lib

    def test_earlier_index_is_upgraded_without_reading_all_files_again(self):
        """One of each series, to know whose it is, and what was not DICOM, to be sure."""
        uid, _ = write_study(os.path.join(self.data, 'grp', 'a'), series=[(1, 'Ax', 2), (2, 'Co', 2)])
        write_study(os.path.join(self.data, 'grp', 'b'), series=[(1, 'Ax', 2)])
        with open(os.path.join(self.data, 'grp', 'notes.dcm'), 'w') as f:
            f.write('not DICOM')
        rid = self.add()
        self.lib.scan_root(rid)
        self.lib.set_comment(uid, 'still here')
        before = self.by_uid()
        for version in (1, 2):
            lib = self.reopened(version)
            self.assertEqual({s['study_uid']: s for s in lib.studies()}, before)
            self.assertEqual((before[uid]['comment'], before[uid]['subdirs']), ('still here', {rid: 'grp/a'}))
            res = lib.scan_root(rid)
            self.assertEqual((res['files'], res['read'], res['added'], res['removed']), (7, 4, 0, 0))
            self.assertEqual({s['study_uid']: s for s in lib.studies()}, before)
            self.assertEqual(lib.scan_root(rid)['read'], 0)
            fresh = Library(os.path.join(self.tmp, 'fresh', 'library.db'))       # laid out like a new one
            layout = [{t: conn.execute(f"PRAGMA {what}('{t}')").fetchall()
                       for what, kind in (('table_info', 'table'), ('index_info', 'index'))
                       for (t,) in conn.execute("SELECT name FROM sqlite_master WHERE type=?", (kind,)).fetchall()}
                      for conn in (lib._conn(), fresh._conn())]
            fresh.close()
            self.assertEqual(*layout)

    def test_only_what_may_be_mixed_up_is_read_again(self):
        """Of two patients with the same series UID one was listed, with the
        files of both, or each with the other's."""
        other, _ = write_study(os.path.join(self.data, 'other'), series=[(1, 'Ax', 5), (2, 'Co', 4)])
        one, two, _series = write_twins(os.path.join(self.data, 'one'), os.path.join(self.data, 'two'))
        for path in (os.path.join(self.data, 'two', f'{k}.dcm') for k in (1, 2, 3)):       # images 11, 12, 13
            ds = dcmread(path)
            ds.InstanceNumber += 10
            ds.save_as(path)
        near, far, _series = write_twins(os.path.join(self.data, 'x'), os.path.join(self.data, 'x', 'S001'))
        rid = self.add()
        self.lib.scan_root(rid)
        for uid in (one, two, near, far, other):
            self.lib.set_comment(uid, uid[-5:])
        right = self.by_uid()
        self.assertEqual(len(right), 5)
        for version in (2, 1):
            lib = self.reopened(version)
            listed = {s['study_uid'] for s in lib.studies()}                  # until the scan
            self.assertEqual([len(listed & some) for some in ({one, two}, {near, far}, {other})], [1, 1, 1])
            lib.scan_root(rid, cancel=(stopped := threading.Event()), progress=lambda *a: stopped.set())
            res = lib.scan_root(rid)
            self.assertLessEqual(res['read'], 14)                                # (one of each other series)
            self.assertEqual((res['added'], res['removed']), (0, 0))
            found = {s['study_uid']: {**s, 'added_at': 0} for s in lib.studies()}
            self.assertEqual(found, {uid: {**s, 'added_at': 0} for uid, s in right.items()})
            self.assertEqual(lib.scan_root(rid)['read'], 0)

    def test_an_index_that_cannot_be_upgraded_starts_over(self):
        uid, _ = write_study(os.path.join(self.data, 'a'), series=[(1, 'Ax', 2)])
        rid = self.add()
        self.lib.scan_root(rid)
        self.lib.set_comment(uid, 'still here')
        self.lib.close()
        for trouble in ("ALTER TABLE file DROP COLUMN instance_number",         # at the first step
                        "CREATE TABLE old_file(x)"):                            # half way through
            as_version(2, self.lib.db_path)
            conn = sqlite3.connect(self.lib.db_path)
            conn.execute(trouble)
            conn.commit()
            conn.close()
            lib = Library(self.lib.db_path)
            self.addCleanup(lib.close)
            self.assertEqual((lib.studies(), [r['id'] for r in lib.roots()]), ([], [rid]))
            self.assertEqual(lib.scan_root(rid)['read'], 2)
            self.assertEqual(lib.studies()[0]['comment'], 'still here')
            self.assertEqual(lib._conn().execute("SELECT 1 FROM sqlite_master WHERE name='old_series'").fetchall(), [])
            lib.close()

    def test_two_windows_upgrade_at_once(self):
        uid, _ = write_study(os.path.join(self.data, 'a'), series=[(1, 'Ax', 9)])
        rid = self.add()
        self.lib.scan_root(rid)
        self.lib.close()
        as_version(2, self.lib.db_path)

        def start(_n):
            lib = Library(self.lib.db_path)
            try:
                return [s['n_images'] for s in lib.studies()], lib.scan_root(rid)['read']
            finally:
                lib.close()
        with ThreadPoolExecutor(6) as ex:
            self.assertEqual({(n[0], read <= 1) for n, read in ex.map(start, range(6))}, {(9, True)})
        as_version(2, self.lib.db_path)             # the second may have waited for the first
        windows = [sqlite3.connect(self.lib.db_path) for _ in range(2)]
        for conn in windows:
            self.addCleanup(conn.close)
            self.assertTrue(self.lib._upgrade(conn))
            self.assertEqual(conn.execute("SELECT COUNT(*) FROM file JOIN series ON series.id=series_id "
                                          "WHERE study_uid=? AND mtime_ns>0", (uid,)).fetchone(), (8,))

    def test_files_of_the_other_patient_are_known_until_the_scan_has_read_them(self):
        """They are listed under the study that was read last.  Until v4.9.1 has
        read them again, that study must not be opened, copied or taken away."""
        other, _ = write_study(os.path.join(self.data, 'other'), series=[(1, 'Ax', 5)])
        data = [os.path.join(self.data, 'ab'), os.path.join(self.tmp, 'elsewhere')]
        one, two, _series = write_twins(os.path.join(data[0], 'one'), os.path.join(data[0], 'two'), n=40)
        shutil.copytree(os.path.join(data[0], 'one'), os.path.join(data[1], 'one'))
        rid, away = self.add(), self.lib.add_root(data[1])[0]
        for r in (rid, away):
            self.lib.scan_root(r)
        right = {uid: self.lib.study_files(uid, rid) for uid in (one, two)}
        lib = self.reopened(2)
        (listed,) = {s['study_uid'] for s in lib.studies()} & {one, two}
        self.assertNotEqual(lib.study_files(listed, rid), right[listed])                 # what v4.9.0 would open
        self.assertEqual({r: len(rels) for r, rels in lib.unread([listed]).items()}, {rid: 80, away: 40})
        self.assertEqual([len(rels) for rels in lib.unread([listed], away).values()], [40])
        self.assertEqual((lib.unread([other]), lib.unread([])), ({}, {}))      # though its patient is not known yet
        self.assertEqual([s['certain'] for uid in (listed, other) for s in lib.series_of(uid, rid)], [False, True])
        # a scan that was stopped, and the program was closed
        lib.scan_root(rid, cancel=(stopped := threading.Event()), progress=lambda done, *a: done and stopped.set())
        lib.close()
        lib = Library(self.lib.db_path)
        self.addCleanup(lib.close)
        left = sum(map(len, lib.unread([listed], rid).values()))
        self.assertTrue(0 < left < 80, left)
        for uid in {one, two} & {s['study_uid'] for s in lib.studies()}:
            self.assertEqual(len(lib.unread([uid], rid)[rid]), left)           # either may lack files that are left
        # a folder that is not there does not hold the others up, and is asked for again
        os.rename(data[1], data[1] + '-unplugged')
        lib.read_again(lib.unread([listed]))
        self.assertEqual(lib.unread([listed]), {})
        self.assertEqual({uid: lib.study_files(uid, rid) for uid in right}, right)
        self.assertEqual({s['study_uid']: s['n_images'] for s in lib.studies()}, {one: 40, two: 40, other: 5})
        os.rename(data[1] + '-unplugged', data[1])
        self.assertEqual({r: len(rels) for r, rels in lib.unread([one]).items()}, {away: 40})
        # nor is a file that cannot be read taken for one that was
        spoilt, gone = (os.path.join(data[1], 'one', 'S001', f'IM000{k}.dcm') for k in (1, 2))
        with open(spoilt, 'w') as f:
            f.write('not DICOM')
        os.remove(gone)
        lib.read_again(lib.unread([one]))
        self.assertEqual(lib.unread([one]), {away: ['one/S001/IM0001.dcm', 'one/S001/IM0002.dcm']})
        res = lib.scan_root(away)
        self.assertEqual((res['files'], res['read'], res['removed']), (39, 1, 1))
        self.assertEqual((lib.unread([one, two]), len(lib.study_files(one, away))), ({}, 38))
        self.assertLessEqual(lib.scan_root(rid)['read'], 5 + 1)
        self.assertEqual([lib.scan_root(r)['read'] for r in (rid, away)], [0, 0])

    def test_what_a_study_may_lack_is_looked_for_in_its_folders(self):
        """The one that is listed with fewer images than it has does not say so:
        its series is under the other patient.  All files that may be another's
        in the folders of a study count, but not those of another folder."""
        other, _ = write_study(os.path.join(self.tmp, 'apart', 'x'), series=[(1, 'Ax', 2)])
        places = [self.data, os.path.join(self.tmp, 'apart')]
        twins = write_twins(os.path.join(self.data, '1'), os.path.join(self.data, '2'), n=40)[:2]
        write_twins(os.path.join(places[1], '3'), os.path.join(places[1], '4'), n=5)
        for k in (0, 1):
            write_study(os.path.join(self.data, f'own {k}'), study_uid=twins[k], series=[(7, 'Own', 2)],
                        patient_name=('ONE', 'TWO')[k], patient_id=str(k + 1))
        rid, apart = (self.lib.add_root(p)[0] for p in places)
        for r in (rid, apart):
            self.lib.scan_root(r)
        lib = self.reopened(2)
        n = {uid: s['n_images'] for uid, s in ((s['study_uid'], s) for s in lib.studies())}
        lacking = min(twins, key=n.get)
        self.assertEqual((n[lacking], lib.unread([lacking])), (2, {}))
        count = lambda *a: {r: len(rels) for r, rels in lib.unread(*a, whole=True).items()}
        self.assertEqual(count([lacking]), {rid: 80})
        self.assertEqual((count([lacking], apart), count([other]), count([])), ({}, {apart: 10}, {}))
        self.assertEqual(count([lacking, other]), {rid: 80, apart: 10})
        # over several folders, it says how many files of all of them it has read
        told = []
        lib.read_again(lib.unread([lacking, other], whole=True), progress=told.append)
        self.assertEqual((told, told[-1]), (sorted(told), 90))
        self.assertEqual((count([lacking, other]), len(lib.study_files(lacking, rid))), ({}, 42))

    def rows(self, lib):
        return {t: lib._conn().execute(f"SELECT COUNT(*) FROM {t}").fetchone()[0]
                for t in ('study', 'series', 'file', 'study_root')}

    def test_what_is_read_again_late_brings_nothing_back(self):
        """Its reading was stopped, and ends after the folder was taken off the
        list, or everything was erased: nothing of the patients comes back, nor
        does it get into another folder that has the number now."""
        write_twins(os.path.join(self.data, '1'), os.path.join(self.data, '2'), n=20)
        other = os.path.join(self.tmp, 'other')                     # with files of the same names
        others = set(write_twins(os.path.join(other, '1'), os.path.join(other, '2'), n=20)[:2])
        rid = self.add()
        self.lib.scan_root(rid)
        self.lib.close()
        nothing = dict.fromkeys(('study', 'series', 'file', 'study_root'), 0)

        def another(lib):
            lib.remove_root(rid)
            numbers_again(lib)
            self.assertEqual(lib.add_root(other)[0], rid)
            lib.scan_root(rid)
            with lib._conn() as conn:                               # and they have to be read again as well
                conn.execute("UPDATE file SET mtime_ns=NULL")
            return self.rows(lib)

        def again(lib):
            lib.wipe()
            numbers_again(lib)
            time.sleep(0.02)                    # (the clock of Windows moves on every 16 ms)
            self.assertEqual(lib.add_root(self.data)[0], rid)
            return self.rows(lib)

        def scanned(lib):                                           # with a file gone, and another changed
            gone, changed = (os.path.join(self.data, '2', f'{k}.dcm') for k in (1, 2))
            os.remove(gone)
            ds = dcmread(changed)
            ds.StudyInstanceUID = generate_uid()
            ds.save_as(changed)
            lib.scan_root(rid)
            return self.rows(lib)
        for what, act in (('taken off the list', lambda lib: lib.remove_root(rid)), ('erased', Library.wipe),
                          ('index made anew', Library.clear_index), ('another folder', another),
                          ('erased and added again', again), ('scanned', scanned)):
            with self.subTest(what):
                path = os.path.join(self.tmp, what + '.db')
                shutil.copy(self.lib.db_path, path)
                as_version(2, path)
                lib, window = Library(path), Library(path)          # the reading has a connection of its own
                self.addCleanup(lib.close)
                self.addCleanup(window.close)
                files, expected = lib.unread([lib.studies()[0]['study_uid']], whole=True), []
                self.assertEqual([len(rels) for rels in files.values()], [40])
                lib.read_again(files, is_cancelled=lambda: bool(expected),
                               progress=lambda n: expected or expected.append(act(window) or nothing))
                self.assertEqual(self.rows(lib), expected[0])
                self.assertEqual(self.rows(lib), self.rows(window))
                if what == 'another folder':
                    self.assertEqual({s['study_uid'] for s in window.studies()}, others)
                self.assertEqual(self.rows(lib)['study'], {'another folder': 2, 'scanned': 3}.get(what, 0))

    def test_a_scan_that_ends_late_brings_nothing_back(self):
        """It was stopped, or not, and the folder has been taken off the list,
        or everything erased, before it wrote what it had read: nothing of the
        patients comes back, nor does it get into another folder that has the
        number now.  Where only the index was emptied, what it writes is right."""
        for k in range(4):
            write_study(os.path.join(self.data, str(k)), series=((1, 'Axial', 30),), patient_name=f'P{k}')
        other = os.path.join(self.tmp, 'other')                     # with a file that has the same name
        others = {write_study(os.path.join(other, name), series=((1, 'Axial', 2),))[0] for name in ('0', 'x')}

        def another(lib):
            lib.remove_root(1)
            numbers_again(lib)
            self.assertEqual(lib.add_root(other)[0], 1)
            lib.scan_root(1)

        def again(lib):
            lib.wipe()
            numbers_again(lib)
            time.sleep(0.02)                    # (the clock of Windows moves on every 16 ms)
            self.assertEqual(lib.add_root(self.data)[0], 1)
        walk = hv_library._walk_candidates
        acts = (('taken off the list', lambda lib: lib.remove_root(1)), ('erased', Library.wipe),
                ('another folder', another), ('erased and added again', again), ('index made anew', Library.clear_index))
        for what, act in acts:
            for when in ('listed', 'read', 'half written', 'read to the end'):
                for stopped in (True, False):
                    with self.subTest(what, when=when, stopped=stopped), \
                            mock.patch.multiple(hv_library, _FLUSH_EVERY=40, _NOTIFY_EVERY=40):
                        folder = tempfile.mkdtemp(dir=self.tmp)
                        lib, window = (Library(os.path.join(folder, 'library.db')) for _ in range(2))
                        self.addCleanup(lib.close)
                        self.addCleanup(window.close)
                        lib.add_root(self.data)
                        cancel, after = threading.Event(), []

                        def now():
                            if not after:
                                after.append(None)
                                if stopped:
                                    cancel.set()
                                act(window)
                                after[0] = self.rows(window), window.roots()

                        def listed(*args):
                            found = walk(*args)
                            if when == 'listed':
                                now()
                            return found

                        def read(done, total, _committed):
                            if done >= {'read': 32, 'half written': 64, 'read to the end': 120}.get(when, 999):
                                now()
                        with mock.patch.object(hv_library, '_walk_candidates', listed):
                            res = lib.scan_root(1, read, cancel)
                        self.assertEqual(len(after), 1)
                        if what == 'index made anew':
                            self.assertFalse(res['missing'])
                            self.assertEqual(lib._conn().execute(
                                "SELECT COUNT(*) FROM file WHERE series_id IS NULL").fetchone()[0], 0)
                            window.scan_root(1)
                            self.assertEqual([s['n_images'] for s in window.studies()], [30] * 4)
                            continue
                        self.assertTrue(res['missing'] or when == 'listed' and stopped)
                        self.assertEqual((res['added'], res['removed'], res['unopened']), (0, 0, 0))
                        self.assertEqual((self.rows(window), window.roots()), after[0])
                        self.assertEqual({s['study_uid'] for s in window.studies()},
                                         others if what == 'another folder' else set())

    def test_a_study_is_called_what_its_first_file_says(self):
        """Also when the files are written in several goes."""
        uid, _ = write_study(os.path.join(self.data, 'a'), series=((1, 'Axial', 40),))
        for k in range(2, 41):
            path = os.path.join(self.data, 'a', 'S001', f'IM{k:04d}.dcm')
            ds = dcmread(path)
            ds.StudyDescription, ds.SeriesDescription = f'Other {k}', f'Other {k}'
            ds.save_as(path)
        rid = self.add()
        with mock.patch.object(hv_library, '_FLUSH_EVERY', 1):
            self.lib.scan_root(rid)
        self.assertEqual(self.lib._conn().execute(
            "SELECT st.description, se.description, se.study_uid FROM study st, series se").fetchall(),
            [('Test study', 'Axial', uid)])

    def test_what_is_read_again_is_written_for_the_folder_that_was_read(self):
        write_twins(os.path.join(self.data, '1'), os.path.join(self.data, '2'))
        rid = self.add()
        self.lib.scan_root(rid)
        lib = self.reopened(2)
        files = lib.unread([lib.studies()[0]['study_uid']])
        looked, root_now, read = [], lib._root_now, hv_library.read_index_record

        def look(root_id):
            looked.append(root_id)
            if len(looked) > 1:                # it is still there; and nobody can take it away before the end
                other = sqlite3.connect(lib.db_path, timeout=0)
                try:
                    with self.assertRaises(sqlite3.OperationalError):
                        other.execute("DELETE FROM root")
                finally:
                    other.close()
            return root_now(root_id)

        def changed(path):                      # just after it was read
            rec = read(path)
            os.utime(path, (1, 1))
            return rec
        with mock.patch.object(lib, '_root_now', look), mock.patch.object(hv_library, 'read_index_record', changed):
            lib.read_again(files)
        self.assertEqual((looked, len(lib.studies())), ([rid] * 4, 2))
        looked.clear()
        with mock.patch.object(lib, '_root_now', look), mock.patch.object(hv_library, '_FLUSH_EVERY', 1):
            self.assertEqual(lib.scan_root(rid)['read'], 6)          # so the scan reads them once more
        self.assertEqual(looked, [rid] * 5)

    def test_nobody_waits_while_a_folder_is_counted(self):
        """That takes long in a big one: memos are saved meanwhile.  And when its
        files have changed meanwhile the older count is not written."""
        write_twins(os.path.join(self.data, '1'), os.path.join(self.data, '2'))
        write_study(os.path.join(self.data, '3'), series=((1, 'Axial', 4),))
        rid = self.add()
        self.lib.scan_root(rid)
        self.lib.close()
        as_version(2, self.lib.db_path)

        def listed(lib):
            return sorted(lib._conn().execute("SELECT * FROM study_root").fetchall())

        def taken_out(lib):                                         # as forget_copy does
            with lib._conn() as conn:
                conn.execute("DELETE FROM file WHERE relpath LIKE '1/%'")
                lib._summarise_root(conn, rid)
        for what in 'scan', 'half a scan', 'read again':
            for act in (lambda lib: lib.set_comment('x', 'memo'), Library.clear_index, taken_out,
                        lambda lib: lib.scan_root(rid)):
                folder = tempfile.mkdtemp(dir=self.tmp)
                shutil.copy(self.lib.db_path, folder)
                lib, window = (Library(os.path.join(folder, 'library.db')) for _ in range(2))
                self.addCleanup(lib.close)
                self.addCleanup(window.close)
                window._conn().execute("PRAGMA busy_timeout=0")                 # it would not wait
                files = lib.unread([s['study_uid'] for s in lib.studies()], whole=True)
                count, counts = lib._count, []

                def counting(conn, root_id):
                    rows = count(conn, root_id)
                    counts.append(rows)
                    if len(counts) == 1:
                        act(window)
                    return rows
                with self.subTest(what), mock.patch.object(lib, '_count', counting), \
                        mock.patch.multiple(hv_library, _FLUSH_EVERY=1 if what == 'half a scan' else 400,
                                            _NOTIFY_EVERY=1 if what == 'half a scan' else 2000):
                    if what == 'read again':
                        lib.read_again(files)
                    else:
                        lib.scan_root(rid)
                    self.assertEqual(listed(lib), sorted(count(lib._conn(), rid)))
                    self.assertEqual(window.roots()[0]['n_files'], sum(row[2] for row in listed(lib)))

    def test_what_an_earlier_version_took_for_another_kind_is_read_once_more(self):
        """Up to v4.9.2 a file that could not be opened was "not DICOM" for good."""
        write_study(os.path.join(self.data, 'a'), series=((1, 'Axial', 5),))
        for name in 'xy':
            with open(os.path.join(self.data, name), 'w') as f:
                f.write('nothing')
        self.lib.scan_root(self.add())
        conn = self.lib._conn()
        with conn:
            conn.execute("UPDATE file SET series_id=NULL, sop_uid=NULL, instance_number=NULL, patient=NULL "
                         "WHERE series_id IS NULL OR relpath LIKE 'a/S001/IM000_.dcm' AND relpath<'a/S001/IM0003'")
        self.lib.close()
        shutil.copy(self.lib.db_path, os.path.join(self.tmp, 'other.db'))
        other = Library(os.path.join(self.tmp, 'new.db'))
        self.addCleanup(other.close)
        other.import_from(os.path.join(self.tmp, 'other.db'))
        for lib in self.lib, other:
            for read, added in (4, 2), (0, 0):
                res = lib.scan_root(1)
                self.assertEqual((res['read'], res['added'], res['removed']), (read, added, 0))
            self.assertEqual([s['n_images'] for s in lib.studies()], [5])

    def test_reading_again_that_was_stopped_looks_at_nothing_more(self):
        """Not at the rest of the folder, nor at the next one."""
        places = [os.path.join(self.tmp, name) for name in ('f1', 'f2')]
        for place in places:
            write_twins(os.path.join(place, '1'), os.path.join(place, '2'), n=40)
        for place in places:
            self.lib.scan_root(self.lib.add_root(place)[0])
        lib = self.reopened(2)
        files = lib.unread([s['study_uid'] for s in lib.studies()], whole=True)
        self.assertEqual([len(rels) for rels in files.values()], [80, 80])
        looked, told, stat = [], [], os.stat

        def look(path, *args, **kwargs):
            if str(path).endswith('.dcm'):
                looked.append(str(path))
            return stat(path, *args, **kwargs)
        with mock.patch.object(hv_library.os, 'stat', look):
            lib.read_again(files, is_cancelled=lambda: bool(told), progress=told.append)
        self.assertEqual((told, len(set(looked))), ([32], 32))
        self.assertEqual(sum(map(len, lib.unread([s['study_uid'] for s in lib.studies()], whole=True).values())), 128)

    def test_a_file_whose_series_is_not_in_an_earlier_index_is_read_again(self):
        uid, (series, _other) = write_study(os.path.join(self.data, 'a'), series=[(1, 'Ax', 3), (2, 'Co', 2)])
        rid = self.add()
        self.lib.scan_root(rid)
        self.lib.close()
        as_version(2, self.lib.db_path)
        conn = sqlite3.connect(self.lib.db_path)
        conn.execute("DELETE FROM series WHERE series_uid=?", (series,))
        conn.commit()
        conn.close()
        lib = Library(self.lib.db_path)
        self.addCleanup(lib.close)
        self.assertEqual((lib.studies()[0]['n_images'], lib.unread([uid])), (5, {}))       # the count is the old one
        self.assertEqual(len(lib.study_files(uid, rid)), 2)
        self.assertEqual(lib.scan_root(rid)['read'], 3 + 1)
        self.assertEqual(len(lib.study_files(uid, rid)), 5)


class PortableTests(LibraryCase):
    """Export / import, and a library file that is moved with its folders."""

    def setUp(self):
        super().setUp()
        # <tmp>/usb/HV            the program's folder; the library is exported here
        # <tmp>/usb/HV/cases      a DICOM folder below it
        # <tmp>/usb/DICOM         a DICOM folder beside it
        self.usb = os.path.join(self.tmp, 'usb')
        self.inner = os.path.join(self.usb, 'HV', 'cases')
        self.beside = os.path.join(self.usb, 'DICOM')
        self.uid_in, _ = write_study(os.path.join(self.inner, 'a'), series=[(1, 'Ax', 3)])
        self.uid_out, _ = write_study(os.path.join(self.beside, 'b'), series=[(1, 'Ax', 2)])
        for folder in (self.inner, self.beside):
            self.lib.scan_root(self.add(folder))
        self.lib.set_comment(self.uid_in, 'S6 lesion')
        self.lib.set_flagged([self.uid_out], True)
        self.exported = self.lib.export_to(
            os.path.join(self.usb, 'HV', hv_library.PORTABLE_NAME))

    def open(self, path):
        lib = Library(path)
        self.addCleanup(lib.close)
        return lib

    def test_export_is_one_complete_file(self):
        self.assertEqual(sorted(os.listdir(os.path.dirname(self.exported))),
                         sorted(['cases', hv_library.PORTABLE_NAME]))
        lib = self.open(self.exported)
        self.assertEqual({s['study_uid'] for s in lib.studies()}, {self.uid_in, self.uid_out})
        self.assertEqual({r['path'] for r in lib.roots()}, {self.inner, self.beside})
        with self.assertRaises(ValueError):
            lib.export_to(self.exported)                   # onto itself

    def left_behind(self):
        """The program that had it open was killed: what was entered last is in the file beside it."""
        there = self.open(self.exported)
        there._conn().execute("PRAGMA wal_checkpoint(TRUNCATE)")
        there.set_comment(self.uid_in, 'entered last')
        with there._conn() as conn:
            conn.execute("INSERT OR REPLACE INTO anon_study(set_id, study_uid, new_uid, code) VALUES('s', '1.2', '2.25.1', 'US-001')")
        copies = {end: Path(self.exported + end).read_bytes() for end in ('', '-wal')}
        there.close()
        for end, data in copies.items():
            Path(self.exported + end).write_bytes(data)

    def test_what_cannot_be_replaced_stays_whole(self):
        self.left_behind()
        real = os.replace

        def refused(src, dst):
            if dst == self.exported:
                raise PermissionError(13, 'in use')
            real(src, dst)
        with mock.patch.object(hv_library.os, 'replace', refused), self.assertRaises(PermissionError):
            self.lib.export_to(self.exported)
        there = self.open(self.exported)
        self.assertEqual({s['comment'] for s in there.studies()}, {'entered last', ''})
        self.assertEqual(there._conn().execute("SELECT code FROM anon_study").fetchall(), [('US-001',)])
        # And one that another window has open is not replaced.
        there.set_comment(self.uid_in, 'still being entered')
        with self.assertRaises(sqlite3.OperationalError):
            self.lib.export_to(self.exported)
        self.assertEqual({s['comment'] for s in there.studies()}, {'still being entered', ''})
        there.close()
        self.assertEqual({s['comment'] for s in self.open(self.exported).studies()}, {'still being entered', ''})
        self.assertFalse(os.path.exists(self.exported + '.tmp'))

    def test_what_is_replaced_leaves_nothing(self):
        for what in ('a library', 'no library', 'only what is beside one'):
            with self.subTest(what):
                self.left_behind()
                if what == 'no library':
                    Path(self.exported).write_bytes(b'something else' * 1000)
                elif what != 'a library':
                    os.remove(self.exported)
                self.assertEqual(self.lib.export_to(self.exported), self.exported)
                self.assertEqual(sorted(os.listdir(os.path.dirname(self.exported))),
                                 sorted(['cases', hv_library.PORTABLE_NAME]))
                there = self.open(self.exported)
                self.assertEqual({s['comment'] for s in there.studies()}, {'S6 lesion', ''})
                there.close()

    def test_moved_drive_is_followed(self):
        moved = os.path.join(self.tmp, 'other-drive')
        os.rename(self.usb, moved)                          # same layout, new location
        lib = self.open(os.path.join(moved, 'HV', hv_library.PORTABLE_NAME))
        self.assertEqual({r['path'] for r in lib.roots()},
                         {os.path.join(moved, 'HV', 'cases'), os.path.join(moved, 'DICOM')})
        by_uid = {s['study_uid']: s for s in lib.studies()}
        self.assertEqual(by_uid[self.uid_in]['comment'], 'S6 lesion')
        self.assertTrue(by_uid[self.uid_out]['flagged'])
        for uid, st in by_uid.items():
            files = lib.study_files(uid, st['locations'][0][0])
            self.assertTrue(files and all(os.path.isfile(f) for f in files))
        for r in lib.roots():                               # nothing has to be read again
            res = lib.scan_root(r['id'])
            self.assertEqual((res['read'], res['removed'], res['offline']), (0, 0, False))

    def test_saved_filters_move_with_their_folders(self):
        inner = next(r['id'] for r in self.lib.roots() if r['path'] == self.inner)
        self.lib.save_filter('in', ('dir', inner, 'a'), 'x')
        self.lib.save_filter('all', ('quick', 'all'), 'y')
        self.lib.export_to(self.exported)
        moved = os.path.join(self.tmp, 'other-drive')
        os.rename(self.usb, moved)
        portable = os.path.join(moved, 'HV', hv_library.PORTABLE_NAME)
        lib = self.open(portable)
        rid = next(r['id'] for r in lib.roots() if r['path'] == os.path.join(moved, 'HV', 'cases'))
        self.assertEqual([(f['name'], f['view']) for f in lib.filters()],
                         [('in', ('dir', rid, 'a')), ('all', ('quick', 'all'))])
        lib.close()
        # and into another library, which has one of these names and one of the filters
        new = self.open(os.path.join(self.tmp, 'new', 'library.db'))
        new.save_filter('in', ('quick', 'today'), 'mine')
        new.save_filter('mine', ('quick', 'all'), 'y')
        for _again in range(2):
            new.import_from(portable)
            rid = next(r['id'] for r in new.roots() if r['path'] == os.path.join(moved, 'HV', 'cases'))
            self.assertEqual([(f['name'], f['view'], f['text']) for f in new.filters()], [
                ('in', ('quick', 'today'), 'mine'), ('mine', ('quick', 'all'), 'y'),
                ('in (2)', ('dir', rid, 'a'), 'x')])

    def test_folder_beside_is_not_swapped_for_a_lookalike(self):
        # Only the program folder is copied; DICOM stays where it was and an
        # unrelated folder has the same name beside the copy.
        there = os.path.join(self.tmp, 'pc2')
        shutil.copytree(os.path.join(self.usb, 'HV'), os.path.join(there, 'HV'))
        os.makedirs(os.path.join(there, 'DICOM', 'b'))
        path = os.path.join(there, 'HV', hv_library.PORTABLE_NAME)
        lib = Library(path)
        self.assertEqual({r['path'] for r in lib.roots()},
                         {os.path.join(there, 'HV', 'cases'), self.beside})
        lib.close()

        # Opening it there did not forget where the folder was relative to the
        # file: once the original is gone and the real one is beside the copy
        # (the stick on another PC), it is found.
        shutil.rmtree(os.path.join(there, 'DICOM'))
        shutil.copytree(self.beside, os.path.join(there, 'DICOM'))
        shutil.rmtree(self.usb)
        lib = Library(path)
        self.assertEqual({r['path'] for r in lib.roots()},
                         {os.path.join(there, 'HV', 'cases'), os.path.join(there, 'DICOM')})
        lib.close()

        # ...but a folder that only has the right name is not taken for it
        shutil.rmtree(os.path.join(there, 'DICOM', 'b', 'S001'))
        further = os.path.join(self.tmp, 'pc3')
        shutil.copytree(there, further)
        shutil.rmtree(there)
        lib = self.open(os.path.join(further, 'HV', hv_library.PORTABLE_NAME))
        self.assertEqual({r['path'] for r in lib.roots()},
                         {os.path.join(further, 'HV', 'cases'), os.path.join(there, 'DICOM')})

    def test_library_folder_itself_as_a_folder(self):
        # rel '.' and '..' always exist next to a copied file: they must not
        # be mistaken for the registered folder.
        home = os.path.join(self.tmp, 'q', 'HV')
        uid, _ = write_study(os.path.join(home, 's'), series=[(1, 'Ax', 2)])
        lib = Library(os.path.join(home, 'lib.db'))
        lib.scan_root(lib.add_root(home)[0])
        lib.scan_root(lib.add_root(os.path.join(self.tmp, 'q2'))[0])     # rel '../../q2', empty
        lib.close()
        os.makedirs(os.path.join(self.tmp, 'r', 'deep'))
        copy = os.path.join(self.tmp, 'r', 'deep', 'lib.db')
        shutil.copy(os.path.join(home, 'lib.db'), copy)
        lib = self.open(copy)
        self.assertEqual({r['path'] for r in lib.roots()}, {home, os.path.join(self.tmp, 'q2')})
        mine = self.open(os.path.join(self.tmp, 'pc2', 'library.db'))
        res = mine.import_from(copy)
        self.assertEqual({mine.root_path(r) for r in res['roots']},
                         {home, os.path.join(self.tmp, 'q2')})
        self.assertEqual([s['study_uid'] for s in mine.studies()], [uid])

        # The folder really moved with the file (its indexed files are there):
        # followed, while the empty one that has nothing to recognise stays.
        lib.close()
        shutil.copytree(os.path.join(home, 's'), os.path.join(self.tmp, 'r', 'deep', 's'))
        shutil.rmtree(os.path.join(self.tmp, 'q'))
        lib = self.open(copy)
        self.assertEqual({r['path'] for r in lib.roots()},
                         {os.path.join(self.tmp, 'r', 'deep'), os.path.join(self.tmp, 'q2')})

    def test_moved_folder_never_lands_on_another_folder(self):
        a, b = os.path.join(self.tmp, 'x', 'a'), os.path.join(self.tmp, 'x', 'a', 'b')
        clash = lambda path, others: hv_library._overlaps(
            path, 'folder', [(o, 'folder') for o in others])
        self.assertTrue(clash(a, [b]))
        self.assertTrue(clash(b, [a]))
        self.assertTrue(clash(a.upper() if os.name == 'nt' else a, [a]))
        self.assertFalse(clash(a + '2', [a, b]))
        # A collection may lie inside a registered folder, not the reverse.
        self.assertFalse(hv_library._overlaps(b, 'collection', [(a, 'folder')]))
        self.assertFalse(hv_library._overlaps(a, 'folder', [(b, 'collection')]))
        self.assertTrue(hv_library._overlaps(b, 'folder', [(a, 'collection')]))

    def test_unusable_portable_file_is_left_alone(self):
        path = os.path.join(self.tmp, 'bad', hv_library.PORTABLE_NAME)
        os.makedirs(os.path.dirname(path))
        with open(path, 'wb') as f:
            f.write(b'this is not a sqlite file' * 100)
        with self.assertRaises(sqlite3.DatabaseError):
            Library(path, set_aside=False)
        self.assertEqual(os.listdir(os.path.dirname(path)), [hv_library.PORTABLE_NAME])
        with self.assertRaises(ValueError):
            self.lib.import_from(path)
        os.remove(path)                                     # no handle left on it

    def test_import_sees_entries_still_in_the_wal(self):
        src = Library(self.exported)                        # in use: WAL mode, not checkpointed
        self.addCleanup(src.close)
        src.set_comment(self.uid_out, 'typed a second ago')
        before = sorted(os.listdir(os.path.dirname(self.exported)))
        mine = self.open(os.path.join(self.tmp, 'pc2', 'library.db'))
        mine.import_from(self.exported)
        self.assertEqual({s['study_uid']: s['comment'] for s in mine.studies()}[self.uid_out],
                         'typed a second ago')
        self.assertEqual(sorted(os.listdir(os.path.dirname(self.exported))), before)

    def test_folders_that_arrive_later_are_found(self):
        there = os.path.join(self.tmp, 'pc2')
        os.makedirs(os.path.join(there, 'HV'))
        shutil.copy(self.exported, os.path.join(there, 'HV'))
        shutil.copytree(self.beside, os.path.join(self.tmp, 'keep'))
        shutil.rmtree(self.usb)                             # the original places are gone
        path = os.path.join(there, 'HV', hv_library.PORTABLE_NAME)
        lib = Library(path)
        self.assertEqual({r['path'] for r in lib.roots()}, {self.inner, self.beside})
        lib.refresh_online()
        self.assertFalse(any(r['online'] for r in lib.roots()))
        self.assertEqual(len(lib.studies()), 2)             # still listed
        lib.close()

        shutil.copytree(os.path.join(self.tmp, 'keep'), os.path.join(there, 'DICOM'))
        lib = self.open(path)
        self.assertEqual({r['path'] for r in lib.roots()},
                         {self.inner, os.path.join(there, 'DICOM')})

    def test_index_from_before_relative_paths(self):
        self.lib.close()
        conn = sqlite3.connect(self.lib.db_path)
        conn.execute("ALTER TABLE root DROP COLUMN rel")
        conn.commit()
        conn.close()
        lib = self.open(self.lib.db_path)
        self.assertEqual({r['path'] for r in lib.roots()}, {self.inner, self.beside})
        rels = [r[0] for r in lib._conn().execute("SELECT rel FROM root")]
        self.assertTrue(all(rel and rel.startswith('..') for rel in rels), rels)

    def test_import_merges_folders_index_and_entries(self):
        moved = os.path.join(self.tmp, 'other-drive')
        os.rename(self.usb, moved)
        src = os.path.join(moved, 'HV', hv_library.PORTABLE_NAME)

        mine = self.open(os.path.join(self.tmp, 'pc2', 'library.db'))
        own_uid, _ = write_study(os.path.join(self.data, 'c'), series=[(1, 'Ax', 2)])
        mine.scan_root(mine.add_root(self.data)[0])
        mine.set_status([self.uid_in], hv_library.STATUS_DONE)   # known here before its files are
        mine.set_tags(self.uid_in, 'HCC')

        res = mine.import_from(src)
        self.assertEqual(len(res['roots']), 2)
        self.assertEqual(res['entries'], 2)
        by_uid = {s['study_uid']: s for s in mine.studies()}       # listed before any scan
        self.assertEqual(set(by_uid), {own_uid, self.uid_in, self.uid_out})
        self.assertEqual(by_uid[self.uid_in]['comment'], 'S6 lesion')
        self.assertEqual(by_uid[self.uid_in]['status'], hv_library.STATUS_DONE)
        self.assertEqual(by_uid[self.uid_in]['tags'], 'HCC')
        self.assertTrue(by_uid[self.uid_out]['flagged'])
        self.assertEqual(by_uid[self.uid_in]['n_images'], 3)
        for rid in res['roots']:
            self.assertTrue(os.path.isdir(mine.root_path(rid)))
            self.assertEqual(mine.scan_root(rid)['read'], 0)

        again = mine.import_from(src)                              # nothing new the second time
        self.assertEqual((again['roots'], again['entries']), ([], 0))
        self.assertEqual(sorted(again['scan']), sorted(res['roots']))   # still rescanned
        self.assertEqual(len(mine.roots()), 3)
        self.assertEqual(sorted(os.listdir(os.path.dirname(src))),   # the source is as it was
                         sorted(['cases', hv_library.PORTABLE_NAME]))

    def test_import_takes_over_the_index_of_an_earlier_version(self):
        # Exported before series were known by their study too, or before
        # study_root.subdir existed: the studies are still listed at once, with
        # their subfolders, and only one file of a series is read again.
        for version in (2, 1):
            exported = shutil.copy(self.exported, os.path.join(self.usb, 'HV', f'{version}.db'))
            as_version(version, exported)
            with open(exported, 'rb') as f:
                before = f.read()
            mine = self.open(os.path.join(self.tmp, f'pc{version}', 'library.db'))
            res = mine.import_from(exported)
            by_uid = {s['study_uid']: s for s in mine.studies()}       # before any scan
            self.assertEqual(set(by_uid), {self.uid_in, self.uid_out})
            self.assertEqual(list(by_uid[self.uid_in]['subdirs'].values()), ['a/S001'])
            self.assertEqual(list(by_uid[self.uid_out]['subdirs'].values()), ['b/S001'])
            self.assertEqual(by_uid[self.uid_in]['comment'], 'S6 lesion')
            for rid in res['roots']:
                self.assertEqual(mine.scan_root(rid)['read'], 1)
            with open(exported, 'rb') as f:
                self.assertEqual(f.read(), before)

    def test_import_of_two_patients_with_the_same_uids(self):
        one, two, _series = write_twins(os.path.join(self.inner, 'one'), os.path.join(self.beside, 'two'))
        for rid in [r['id'] for r in self.lib.roots()]:
            self.lib.scan_root(rid)
        for version in (3, 2):
            exported = self.lib.export_to(os.path.join(self.usb, 'HV', f'{version}.db'))
            if version == 2:
                as_version(2, exported)
            mine = self.open(os.path.join(self.tmp, f'pc{version}', 'library.db'))
            res = mine.import_from(exported)
            self.assertEqual(len(mine.studies()), {3: 4, 2: 3}[version])
            self.assertEqual(sum(mine.scan_root(rid)['read'] for rid in res['roots']), {3: 0, 2: 8}[version])
            for uid, name in ((one, 'ONE'), (two, 'TWO')):
                (s,) = [s for s in mine.studies() if s['study_uid'] == uid]
                ((rid, n),) = s['locations']
                self.assertEqual((s['patient_name'], n), (name, 3))
                self.assertEqual({str(dcmread(f).PatientName) for f in mine.study_files(uid, rid)}, {name})

    def test_import_rejects_other_files(self):
        other = os.path.join(self.tmp, 'other.db')
        conn = sqlite3.connect(other)
        conn.execute("CREATE TABLE t(x)")
        conn.commit()
        conn.close()
        with self.assertRaises(ValueError):
            self.lib.import_from(other)
        with self.assertRaises(ValueError):
            self.lib.import_from(self.lib.db_path)
        with self.assertRaises(OSError):
            self.lib.import_from(os.path.join(self.tmp, 'missing.db'))
        self.assertEqual(len(self.lib.roots()), 2)


if __name__ == '__main__':
    unittest.main()
