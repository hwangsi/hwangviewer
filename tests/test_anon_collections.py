"""Collections of de-identified copies in the library: python -m unittest discover -s tests"""

import contextlib
import itertools
import json
import os
import shutil
import sys
import tempfile
import threading
import time
import unittest
import zlib
from concurrent.futures import ProcessPoolExecutor, ThreadPoolExecutor
from unittest import mock

import pydicom
from pydicom.uid import DeflatedExplicitVRLittleEndian, generate_uid

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import hv_anonymize as hva                                         # noqa: E402
import hv_collection as hvc                                        # noqa: E402
import hv_library                                                  # noqa: E402
import hv_marks as hvm                                             # noqa: E402
from hv_library import Library, NoLinkingKey, anon_prefix, _same_patient   # noqa: E402
from make_dicom import (                                           # noqa: E402
    change, in_one_image, region, write_file, write_study, write_twins, write_us)
from test_anonymize import look_at                                 # noqa: E402
from test_library import as_version                                # noqa: E402


def read(path):
    with open(path, 'rb') as f:
        return f.read()


@contextlib.contextmanager
def held(times):
    """Every file just written is open in another program for a while: moving
    it is refused `times` times, as Windows does."""
    real, tries = os.replace, {}

    def replace(src, dst):
        tries[src, len(tries)] = 1
        if sum(s == src for s, _n in tries) <= times:
            raise PermissionError(13, 'Access is denied')
        real(src, dst)
    with mock.patch.object(os, 'replace', replace), \
            mock.patch.object(hvc, '_HELD_WAITS', (0.001,) * 3):
        yield tries


class Case(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix='hv-anoncol-')
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.src = os.path.join(self.dir, 'src')
        self.home = os.path.join(self.dir, 'Collections')
        self.lib = self.library('library.db')

    def library(self, name):
        lib = Library(os.path.join(self.dir, name))
        self.addCleanup(lib.close)
        return lib

    def study(self, folder, name='HONG^GILDONG', pid='12345678', birth='19700315', **tags):
        return write_study(os.path.join(self.src, folder), patient_name=name, patient_id=pid,
                           birth_date=birth, **{'series': ((1, 'Axial', 3), (2, 'HBP', 2)), **tags})[0]

    def scan(self, lib=None):
        lib = lib or self.lib
        rid = lib.add_root(self.src)[0]
        lib.scan_root(rid)
        return rid

    def add(self, col, uids, src, lib=None, **kw):
        lib = lib or self.lib
        res = lib.copy_into(col, [lib.copy_plan(col, u, src) for u in uids], **kw)
        lib.scan_root(col)
        lib.sync_collection(col)
        return res

    def rows(self, col, lib=None):
        lib = lib or self.lib
        return sorted((r for r in lib.studies() if any(x == col for x, _n in r['locations'])),
                      key=lambda r: (r['patient_id'], r['study_date']))

    def files(self, folder):
        return sorted(os.path.relpath(os.path.join(d, n), folder)
                      for d, _s, names in os.walk(folder) for n in names)


    @contextlib.contextmanager
    def away(self, path, first=1, last=10 ** 6):
        """A file is not there from the first to the last time that the names are looked for in it,
        and there again when the images are copied."""
        aside, count = os.path.join(self.dir, 'aside'), itertools.count(1)

        def put(there):
            if there != os.path.exists(path):
                os.replace(*((aside, path) if there else (path, aside)))

        def look(find, study, paths, work=hv_library.read_identifiers):
            if path in paths:
                put(not first <= next(count) <= last)
            try:
                return work(find, study, paths)
            finally:
                put(True)
        with mock.patch.object(hv_library, 'read_identifiers', look), \
                mock.patch.object(hv_library, '_READ_AGAIN', (0.001, 0.001)):
            yield


class Copying(Case):
    def test_studies_become_numbered_patients(self):
        a1 = self.study('a1', study_date='20260110')
        a2 = self.study('a2', study_date='20260210')
        b = self.study('b', name='KIM^YOUNGHEE', pid='87654321', birth='19800101')
        src = self.scan()
        before = {p: read(os.path.join(self.src, p)) for p in self.files(self.src)}
        col = self.lib.create_anonymous('HCC', self.home, 'hcc')
        res = self.add(col, [a1, a2, b], src)
        self.assertEqual((res['new'], res['failed'], res['skipped']), (15, 0, []))
        rows = self.rows(col)
        self.assertEqual([r['patient_id'] for r in rows], ['HCC-001', 'HCC-001', 'HCC-002'])
        self.assertEqual({r['patient_name'] for r in rows}, {'HCC-001', 'HCC-002'})
        self.assertEqual([r['n_images'] for r in rows], [5, 5, 5])
        # a patient's studies stay as far apart as they were
        days = [hva.date(int(d[:4]), int(d[4:6]), int(d[6:])) for d in
                (rows[0]['study_date'], rows[1]['study_date'])]
        self.assertEqual((days[1] - days[0]).days, 31)
        for row, original in zip(rows, ('20260110', '20260210', '20261201')):
            self.assertLess(row['study_date'], str(int(original) - 10000))     # over a year back
        # the originals are as they were, and nothing in the folder names anyone
        self.assertEqual(before, {p: read(os.path.join(self.src, p))
                                  for p in self.files(self.src)})
        folder = self.lib.root_path(col)
        text = read(os.path.join(folder, hvc.MANIFEST)).decode('utf-8')
        for needle in ('HONG', 'KIM', '12345678', '87654321', a1, a2, b, '20260110'):
            self.assertNotIn(needle, text)
            self.assertFalse([p for p in self.files(folder) if needle in p], needle)
        secret = self.lib._conn().execute("SELECT secret FROM anon_set").fetchone()[0]
        self.assertNotIn(secret, text)

    def test_a_name_that_only_another_image_has(self):
        """Of the same series, or of the same study in another folder.  The description tells it in all."""
        who = 'HONG^GILDONG=洪吉童=홍길동', '12345678'
        uid = self.study('a', *who, series=((1, 'T1 HONG GILDONG', 3), (2, 'T2 12345678', 2), (3, 'Axial', 1)))
        there = os.path.join(self.dir, 'there')
        shutil.copytree(os.path.join(self.src, 'a'), there)
        paths = [os.path.join(self.src, 'a', p) for p in self.files(os.path.join(self.src, 'a'))]
        src = self.lib.add_root(self.src)[0]

        def copies(name, where):
            """Of the study with the patient in some of the images -> the descriptions in the copies"""
            for k, path in enumerate(paths):
                ds = pydicom.dcmread(path)
                ds.PatientName, ds.PatientID = who if k in where else ('', '')
                ds.save_as(path)
            self.lib.scan_root(src)
            col = self.lib.create_anonymous(name, self.home, 'HCC')
            self.assertEqual(self.add(col, [uid], src)['new'], 6)
            folder = self.lib.root_path(col)
            for path in self.files(folder):
                for word in ('HONG', 'GILDONG', '12345678'):
                    self.assertNotIn(word, path)
                    self.assertNotIn(word.encode(), read(os.path.join(folder, path)))
            return [pydicom.dcmread(os.path.join(folder, p)).get('SeriesDescription')
                    for p in self.files(folder) if p.endswith('.dcm')]
        for k in range(6):
            with self.subTest(k):
                self.assertEqual(copies(f'C{k}', (k,)), [None] * 5 + ['Axial'])
        rid = self.lib.add_root(there)[0]
        self.lib.scan_root(rid)
        self.assertEqual(copies('there', ()), [None] * 5 + ['Axial'])
        self.lib.remove_root(rid)
        self.assertEqual(copies('all', range(6)), [None] * 5 + ['Axial'])

    def n_numbers(self):
        """How many studies have a number, also those of which nothing is in the collection"""
        return self.lib._conn().execute("SELECT COUNT(*) FROM anon_study").fetchone()[0]

    def told(self, col):
        """All that is written in a collection, and the names of its files"""
        folder = self.lib.root_path(col)
        return b''.join(read(os.path.join(folder, p)) + p.encode() for p in self.files(folder))

    def test_what_one_image_tells_about_the_patient(self):
        """Another spelling, a former name, a second number.  The index knows none of these."""
        name, those = in_one_image()
        uids = [self.study(f'{n}{k}', name=name, pid=f'1234{n}{k}', birth='',
                           series=((1, f'T1 {word}', 3), (2, 'Axial', 1)))
                for n, (_tag, _value, word) in enumerate(those) for k in range(3)]
        for n, (tag, value, _word) in enumerate(those):
            for k in range(3):
                folder = os.path.join(self.src, f'{n}{k}')
                change(os.path.join(folder, self.files(folder)[k]), **{tag: value})
        col, src = self.lib.create_anonymous('HCC', self.home, 'HCC'), self.scan()
        self.assertEqual(self.add(col, uids, src)['new'], 4 * 12)
        text = self.told(col)
        for _tag, _value, word in those:
            with self.subTest(word):
                self.assertNotIn(word.encode(), text)
                self.assertNotIn(word.replace(' ', '_').encode(), text)
        self.assertIn(b'Axial', text)

    def test_an_image_that_cannot_be_read_when_the_names_are_looked_for(self):
        """It is there again a moment later, when the images are copied.  Only this one has the name."""
        uid = self.study('a', name='', series=((1, 'T1 HONG', 40),))
        folder = os.path.join(self.src, 'a')
        path = os.path.join(folder, self.files(folder)[-1])
        change(path, PatientName='HONG^GILDONG')
        src, n = self.scan(), 0
        with ThreadPoolExecutor(2) as pool:
            for get in (None, lambda: pool):
                n += 1
                col = self.lib.create_anonymous(f'C{n}', self.home, 'HCC')
                before = self.n_numbers()
                with self.away(path):
                    res = self.add(col, [uid], src, get_executor=get)
                (_plan, _series, why, images), = res['skipped']
                self.assertEqual((why, images, res['new'], res['failed'], res['cancelled']),
                                 (hva.R_UNREAD, 40, 0, 0, False))
                self.assertEqual((self.n_numbers(), self.files(self.lib.root_path(col))), (before, [hvc.MANIFEST]))
                with self.away(path, last=2):                    # it does not take that long
                    res = self.add(col, [uid], src, get_executor=get)
                self.assertEqual((res['new'], res['skipped']), (40, []))
                self.assertNotIn(b'HONG', self.told(col))

    def test_a_drive_that_is_gone_is_not_tried_again(self):
        """Each of the files may have to be waited for."""
        uid = self.study('a', series=((1, 'T1', 40),))
        src, col = self.scan(), self.lib.create_anonymous('HCC', self.home, 'HCC')
        plan = self.lib.copy_plan(col, uid, src)
        os.rename(self.src, self.src + '.x')
        with mock.patch.object(hv_library, 'read_identifiers', wraps=hv_library.read_identifiers) as looked:
            res = self.lib.copy_into(col, [plan])
        self.assertEqual([x[2:] for x in res['skipped']], [(hva.R_UNREAD, 40)])
        self.assertEqual(sum(len(c.args[2]) for c in looked.call_args_list), 40)

    def test_an_image_in_another_folder_that_cannot_be_read(self):
        uid, two = self.study('a', name='', series=((1, 'T1 HONG', 1),)), self.study('b', pid='2')
        there = os.path.join(self.dir, 'there')
        path = os.path.join(there, '1.dcm')
        write_file(path, study_uid=uid, series_uid='1.2.3', patient_name='HONG', patient_id='12345678')
        src, rid = self.scan(), self.lib.add_root(there)[0]
        self.lib.scan_root(rid)
        col = self.lib.create_anonymous('HCC', self.home, 'HCC')
        with self.away(path):
            res = self.add(col, [uid, two], src)
        self.assertEqual((res['new'], [x[2:] for x in res['skipped']]), (5, [(hva.R_UNREAD, 1)]))
        os.remove(path)                                          # for good
        self.lib.scan_root(rid)
        res = self.add(col, [uid, two], src)
        self.assertEqual((res['new'], res['old'], res['skipped']), (1, 5, []))
        self.assertNotIn(b'HONG', self.told(col))                # the index knew that one

    def test_an_image_that_was_changed_after_that(self):
        """What it says about the patient now was not looked for in the others."""
        uid = self.study('a', name='', series=((1, 'T1', 12),))
        folder = os.path.join(self.src, 'a')
        path = os.path.join(folder, self.files(folder)[5])
        src, col = self.scan(), self.lib.create_anonymous('HCC', self.home, 'HCC')
        start = self.lib.start_anonymous
        with mock.patch.object(self.lib, 'start_anonymous', lambda *args: change(
                path, PatientName='HONG^GILDONG', SeriesDescription='T1 HONG') or start(*args)):
            res = self.add(col, [uid], src)
        self.assertEqual((res['new'], res['failed'], [x[2:] for x in res['skipped']]),
                         (11, 0, [(hva.R_UNREAD, 1)]))
        self.assertNotIn(b'HONG', self.told(col))
        res = self.add(col, [uid], src)
        self.assertEqual((res['new'], res['old'], res['skipped']), (1, 11, []))
        self.assertNotIn(b'HONG', self.told(col))

    def test_an_image_that_a_scan_has_just_missed(self):
        uid = self.study('a', name='', series=((1, 'T1 HONG', 3),))
        path = os.path.join(self.src, 'a', self.files(os.path.join(self.src, 'a'))[2])
        change(path, PatientName='HONG^GILDONG')
        src = self.scan()
        for online in (True, False):
            col = self.lib.create_anonymous(f'C{online}', self.home, 'HCC')
            plan = self.lib.copy_plan(col, uid, src)
            os.rename(path, path + '.x')
            self.lib.scan_root(src)
            os.rename(path + '.x', path)
            self.lib._online[src] = online
            self.assertEqual(self.lib.copy_into(col, [plan])['new'], 3)
            self.assertNotIn(b'HONG', self.told(col))
            self.lib._online[src] = True
            self.lib.scan_root(src)

    def test_a_damaged_image_does_not_keep_the_others_out(self):
        uid = self.study('a', series=((1, 'T1 HONG', 3),))
        path = os.path.join(self.src, 'a', self.files(os.path.join(self.src, 'a'))[2])
        src = self.scan()
        whole = read(path)
        ds = pydicom.dcmread(path)
        ds.file_meta.TransferSyntaxUID = DeflatedExplicitVRLittleEndian
        ds.save_as(path)
        packed = read(path)
        with self.assertRaises(zlib.error):                      # as reading it does
            zlib.decompress(packed[-99:])
        for n, what in enumerate((b'', b'\0' * 200, whole[:200], packed[:400] + b'\xff' * 400)):
            with self.subTest(n):
                with open(path, 'wb') as f:
                    f.write(what)
                res = self.add(col := self.lib.create_anonymous(f'C{n}', self.home, 'HCC'), [uid], src)
                self.assertEqual(res['new'], 2)
                self.assertNotIn(b'HONG', self.told(col))

    def test_a_file_that_is_of_another_study_by_now(self):
        """Its patient is nobody of this study.  Whose it was, the index has."""
        uid = self.study('a', name='', pid='', series=((1, 'T1 HONG', 1), (2, 'Portal phase', 1)))
        other = write_file(os.path.join(self.dir, 'there', '1.dcm'), study_uid=uid, series_uid='1.2.3',
                           patient_name='HONG', patient_id='')
        src, rid = self.scan(), self.lib.add_root(os.path.join(self.dir, 'there'))[0]
        self.lib.scan_root(rid)
        write_file(os.path.join(self.dir, 'there', '1.dcm'), study_uid='1.2.4', series_uid='1.2.3', sop_uid=other,
                   patient_name='PORTAL^JOE', patient_id='')
        col = self.lib.create_anonymous('HCC', self.home, 'HCC')
        self.add(col, [uid], src)
        self.assertNotIn(b'HONG', self.told(col))
        self.assertIn(b'Portal phase', self.told(col))

    def test_words_for_nobody_are_no_names(self):
        uid = self.study('a', name='', pid='', birth='', series=((1, 'TEST unknown primary', 2),))
        folder = os.path.join(self.src, 'a')
        change(os.path.join(folder, self.files(folder)[1]), PatientName='UNKNOWN', PatientID='TEST')
        src, col = self.scan(), self.lib.create_anonymous('HCC', self.home, 'HCC')
        self.assertEqual(self.add(col, [uid], src)['new'], 2)
        root = self.lib.root_path(col)
        self.assertEqual([pydicom.dcmread(os.path.join(root, p)).get('SeriesDescription')
                          for p in self.files(root) if p.endswith('.dcm')].count('TEST unknown primary'), 1)

    def test_stopped_while_it_looks_who_it_is(self):
        """Nothing has begun: no number, no folder.  With and without the workers."""
        uid = self.study('a', series=((1, 'Axial', 100),))
        src, col = self.scan(), self.lib.create_anonymous('HCC', self.home, 'HCC')
        with ThreadPoolExecutor(2) as pool:
            for get in (None, lambda: pool):
                looked = []

                def look(find, study, paths, work=hv_library.read_identifiers):
                    looked.extend(paths)
                    return work(find, study, paths)
                with mock.patch.object(hv_library, 'read_identifiers', look):
                    res = self.add(col, [uid], src, is_cancelled=lambda: bool(looked), get_executor=get)
                self.assertEqual((res['cancelled'], res['new'], res['failed']), (True, 0, 0))
                self.assertLess(len(looked), 100)
                self.assertEqual((self.n_numbers(), self.files(self.lib.root_path(col))), (0, [hvc.MANIFEST]))
        self.assertEqual(self.add(col, [uid], src)['new'], 100)

    def test_stopped_when_it_has_looked_at_the_last(self):
        uid = self.study('a', series=((1, 'Axial', 3),))
        src, col, looked = self.scan(), self.lib.create_anonymous('HCC', self.home, 'HCC'), []

        def look(*args, work=hv_library.read_identifiers):
            looked.append(1)
            return work(*args)
        with mock.patch.object(hv_library, 'read_identifiers', look):
            res = self.add(col, [uid], src, is_cancelled=lambda: bool(looked))
        self.assertEqual((res['cancelled'], res['new'], len(looked), self.n_numbers()), (True, 0, 1, 0))

    def test_a_name_that_only_a_folder_that_is_away_has(self):
        """The index knows it."""
        uid = self.study('a', series=((1, 'T1 HONG', 1), (2, 'Axial', 1)))
        there = os.path.join(self.dir, 'there')
        shutil.copytree(os.path.join(self.src, 'a'), there)
        for path in (os.path.join(self.src, 'a', p) for p in self.files(os.path.join(self.src, 'a'))):
            ds = pydicom.dcmread(path)
            ds.PatientName = ''
            ds.save_as(path)
        src, rid = self.scan(), self.lib.add_root(there)[0]
        self.lib.scan_root(rid)
        self.lib._online[rid] = False
        col = self.lib.create_anonymous('HCC', self.home, 'HCC')
        with mock.patch.object(hv_library, 'read_identifiers', wraps=hv_library.read_identifiers) as looked:
            self.add(col, [uid], src)
        paths = [path for c in looked.call_args_list for path in c.args[2]]
        self.assertEqual((len(paths), [p for p in paths if there in p]), (2, []))          # (each would wait)
        text = b''.join(read(os.path.join(d, n)) for d, _s, names in os.walk(self.lib.root_path(col)) for n in names)
        self.assertNotIn(b'HONG', text)
        self.assertIn(b'Axial', text)

    def test_adding_later_keeps_the_number_and_adds_nothing_twice(self):
        a1 = self.study('a1')
        src = self.scan()
        col = self.lib.create_anonymous('HCC', self.home, 'HCC')
        self.add(col, [a1], src)
        folder = self.lib.root_path(col)
        before = self.files(folder)
        res = self.add(col, [a1], src)
        self.assertEqual((res['new'], res['old']), (0, 5))
        self.assertEqual(self.files(folder), before)
        b = self.study('b', name='KIM', pid='2222', birth='19800101')
        a2 = self.study('a2', study_date='20260501')
        self.lib.scan_root(src)
        self.add(col, [b, a2], src)
        self.assertEqual([r['patient_id'] for r in self.rows(col)], ['HCC-001', 'HCC-001', 'HCC-002'])
        # one image deleted by hand comes back, alone
        gone = next(p for p in self.files(folder) if p.endswith('.dcm'))
        os.remove(os.path.join(folder, gone))
        self.lib.scan_root(col)
        res = self.add(col, [a1, b, a2], src)
        self.assertEqual((res['new'], res['old']), (1, 14))

    def test_everything_is_erased_while_the_last_file_is_copied(self):
        """What was entered and drawn is not brought back with the copy."""
        a = self.study('a', series=((1, 'Axial', 2),))
        src = self.scan()
        research = self.lib.create_collection('mine', self.home, purpose='teaching')
        self.lib.copy_into(research, [self.lib.copy_plan(research, a, src)])
        self.lib.scan_root(research)
        self.lib.set_fields(research, [a], {'diagnosis': 'HCC'})
        sop = pydicom.dcmread(os.path.join(self.src, 'a', 'S001', 'IM0001.dcm')).SOPInstanceUID
        self.lib.put_marks([hvm.new('text', a, sop, 0, points=[[1, 1]], text='here')])
        col = self.lib.create_anonymous('HCC', self.home, 'HCC', purpose='teaching')
        window = self.library('library.db')
        for erased in (False, True):
            plan = self.lib.copy_plan(col, a, research, fields_from=research)
            res = self.lib.copy_into(col, [plan], progress=lambda done, total: (
                window.wipe() if erased and done == total else None))
            self.assertEqual((res['new'], res.get('carried'), res.get('marks')), (0, None, None) if erased else (2, 1, 1))
        left = {table: window._conn().execute(f"SELECT * FROM {table}").fetchall()
                for table in ('root', 'study_fields', 'mark', 'anon_mark', 'meta')}
        self.assertEqual(left, {**dict.fromkeys(left, []), 'meta': [('schema_version', '3'), ('last_root', str(col))]})

    def test_dates_removed(self):
        a = self.study('a')
        src = self.scan()
        col = self.lib.create_anonymous('HCC', self.home, 'HCC', hva.REMOVE)
        self.add(col, [a], src)
        (row,) = self.rows(col)
        self.assertEqual((row['study_date'], row['study_time']), ('', ''))
        (line,) = self.lib.linking_table(col)
        self.assertEqual((line[0], line[1], line[4], line[5]), ('HCC-001', '12345678', '20261201', ''))

    def test_what_is_left_out_is_reported(self):
        a = self.study('a')
        ultrasound = self.study('us', modality='US', series=((1, 'Liver', 2),),
                                name='LEE', pid='333', birth='19900101')
        c = self.study('c', name='PARK', pid='4444', birth='19910101')
        path = os.path.join(self.src, 'a', 'dose.dcm')
        write_file(path, study_uid=a, series_uid='1.2.3.999', patient_name='HONG^GILDONG',
                   patient_id='12345678', series_number=99, series_description='Dose Report')
        src = self.scan()
        col = self.lib.create_anonymous('HCC', self.home, 'HCC')
        res = self.add(col, [a, ultrasound, c], src)
        self.assertEqual(res['new'], 10)
        self.assertEqual([(p['source_uid'], p['labels'][s], why, n) for p, s, why, n in res['skipped']],
                         [(a, (99, 'Dose Report'), 'capture', 1), (ultrasound, (1, 'Liver'), 'kind', 2)])
        # nothing is left of the study none of whose images could be copied
        self.assertEqual([r['patient_id'] for r in self.rows(col)], ['HCC-001', 'HCC-002'])
        folder = self.lib.root_path(col)
        self.assertEqual(len([n for n in os.listdir(folder) if n != hvc.MANIFEST]), 2)
        self.assertEqual(len(hvc.load_manifest(folder)[0]['studies']), 2)
        self.assertEqual([r[0] for r in self.lib.linking_table(col)], ['HCC-001', 'HCC-002'])

    def test_two_patients_with_the_same_series_and_image_uids(self):
        one, two, _series = write_twins(os.path.join(self.src, 'one'), os.path.join(self.src, 'two'))
        src = self.scan()
        col = self.lib.create_anonymous('HCC', self.home, 'HCC')
        res = self.add(col, [one, two], src)
        self.assertEqual((res['new'], res['old'], res['failed']), (6, 0, 0))
        self.assertEqual([(line[0], line[1]) for line in self.lib.linking_table(col)],
                         [('HCC-001', '1'), ('HCC-002', '2')])
        for row, uid in zip(self.rows(col), (one, two)):
            copies, originals = (self.lib.study_files(u, r) for u, r in ((row['study_uid'], col), (uid, src)))
            self.assertEqual({str(pydicom.dcmread(f).PatientID) for f in copies}, {row['patient_id']})
            self.assertEqual({pydicom.dcmread(f).PixelData for f in copies},
                             {pydicom.dcmread(f).PixelData for f in originals})
        res = self.add(col, [one, two], src)
        self.assertEqual((res['new'], res['old']), (0, 6))

    def test_a_study_whose_images_all_have_the_same_uid(self):
        uid, sop = generate_uid(), generate_uid()
        for k in range(1, 5):
            write_file(os.path.join(self.src, 'x', f'{k}.dcm'), study_uid=uid, series_uid='1.2.3.4',
                       sop_uid=sop, instance_number=k)
        src = self.scan()
        mark = hvm.new('measure', uid, hvm.content_id(os.path.join(self.src, 'x', '3.dcm')), 0,
                       points=[[1, 1], [9, 9]], value={'length': 9.05, 'unit': 'mm'})
        self.lib.put_marks([mark])
        (_mark, place), = self.lib.measurements(uid)
        self.assertEqual(place['image'], 3)
        col = self.lib.create_anonymous('HCC', self.home, 'HCC')
        res = self.add(col, [uid], src)
        self.assertEqual((res['new'], res['failed'], res['marks']), (4, 0, 1))
        (row,) = self.rows(col)
        copies = {str(ds.SOPInstanceUID): ds.InstanceNumber for ds in
                  map(pydicom.dcmread, self.lib.study_files(row['study_uid'], col))}
        self.assertEqual(sorted(copies.values()), [1, 2, 3, 4])           # each with a UID of its own
        (copied, place), = self.lib.measurements(row['study_uid'])
        self.assertEqual((copies[copied['image']], place['image']), (3, 3))
        self.assertEqual(self.add(col, [uid], src)['new'], 0)
        # v4.9.0 put the first one in, with the UID that a single image has
        col = self.lib.create_anonymous('Old', self.home, 'OLD')
        plan = self.lib.copy_plan(col, uid, src)
        plan['files'] = [{**plan['files'][0], 'sop': sop}]
        self.assertEqual(self.lib.copy_into(col, [plan])['new'], 1)
        self.lib.scan_root(col)
        for new, old in ((3, 1), (0, 4)):
            res = self.add(col, [uid], src)
            self.assertEqual((res['new'], res['old'], res['failed']), (new, old, 0))
        (row,) = self.rows(col)
        self.assertEqual(sorted(pydicom.dcmread(f).InstanceNumber for f in self.lib.study_files(row['study_uid'], col)),
                         [1, 2, 3, 4])

    def test_a_copy_that_is_changed_elsewhere(self):
        """It has the UIDs of the one in the collection, or of its study.  What is said there of a
        study and what was measured in it is from the files there, and from nothing else."""
        uid = self.study('a', series=((1, 'Axial', 4),))
        src = self.scan()
        col = self.lib.create_anonymous('HCC', self.home, 'HCC')
        self.add(col, [uid], src)
        copy = self.rows(col)[0]['study_uid']
        files = self.lib.study_files(copy, col)

        def changed(path, dest, **tags):
            ds = pydicom.dcmread(path)
            for tag, value in tags.items():
                setattr(ds, tag, value)
            ds.file_meta.MediaStorageSOPInstanceUID = ds.SOPInstanceUID
            os.makedirs(os.path.dirname(dest), exist_ok=True)
            ds.save_as(dest)
        for path in files:                                      # (its own files do change it)
            changed(path, path, StudyDescription='Liver', SeriesDescription='HBP')
        self.lib.scan_root(col)
        (row,) = self.rows(col)
        self.assertEqual((row['description'], self.lib.series_of(copy, col)[0]['description']), ('Liver', 'HBP'))
        there = [os.path.join(self.dir, 'pacs', f'{k}.dcm') for k in range(4)]
        other = dict(StudyDate='19980706', StudyDescription='EXTERNAL', SeriesDescription='EXTERNAL', SeriesNumber=7)
        changed(files[0], there[0], SOPInstanceUID='2.25.77', **other)
        changed(files[1], there[1], PixelData=bytes(len(pydicom.dcmread(files[1]).PixelData)), **other)
        shutil.copy(files[2], there[2])
        changed(files[0], there[3], SOPInstanceUID='2.25.78', SeriesInstanceUID='2.25.79', **other)
        self.assertTrue(all(hva.is_a_copy(pydicom.dcmread(path)) for path in there))

        def said():
            (row,) = self.rows(col)
            return [row[k] for k in ('patient_name', 'study_date', 'description')], [
                (s['number'], s['description']) for s in self.lib.series_of(copy, col)]
        before, (away,) = said(), {self.lib.add_root(os.path.dirname(there[0]))[0]}
        for k in range(3):
            self.assertEqual(self.lib.scan_root(away)['read'], 4)
            self.assertEqual(said(), before)
            self.assertEqual(sorted(s['number'] for s in self.lib.series_of(copy, away)), [1, 7])
            if k:                                               # (read outside a scan)
                with self.lib._conn() as conn:
                    conn.execute("UPDATE file SET mtime_ns=NULL WHERE root_id=?", (away,))
                self.lib.read_again({away: [os.path.basename(path) for path in there]})
                self.assertEqual(said(), before)
            for path in there:
                os.utime(path, ns=(0, k * 10 ** 9))
        self.lib.scan_root(away)
        # what the collection says counts when it has been read by this version
        with self.lib._conn() as conn:
            conn.execute("UPDATE study SET referring='', description='OLD' WHERE study_uid=?", (copy,))
        self.assertEqual(self.rows(col), [])
        os.utime(there[0], ns=(0, 0))
        self.lib.scan_root(away)
        self.assertEqual([r['description'] for r in self.rows(away)], ['EXTERNAL'])
        self.assertEqual(self.rows(col), [])
        self.lib.scan_root(col)
        self.assertEqual(said(), before)

        sops = [str(pydicom.dcmread(path).SOPInstanceUID) for path in files]
        marks = [hvm.new('measure', copy, image, 0, points=[[1, 1], [9, 9]], value={'length': 9.05, 'unit': 'mm'})
                 for image in (*sops, '2.25.77', hvm.content_id(files[3]), hvm.content_id(files[1]),
                               hvm.content_id(there[1]), '9.9')]
        self.lib.put_marks(marks)

        def found(only=None):
            """The file that each is on, by what is said of it"""
            got = self.lib.measured_in(copy, col, only)
            for m, rec in got:
                if rec:
                    self.assertEqual((rec['study_date'], rec['description'], rec['series_desc'], rec['patient_name']),
                                     (row['study_date'], 'Liver', 'HBP', 'HCC-001'))
            got = {m['id']: rec and sops.index(rec['sop_uid']) for m, rec in got}
            return [got[m['id']] for m in only or marks]
        self.assertEqual(found(), [0, None, 2, 3, None, 3, 1, None, None])
        self.assertEqual(found(marks[2:4]), [2, 3])
        new = {**marks[0], 'id': 'not in the library'}
        self.assertEqual(found([new]), [0])
        self.assertEqual(self.lib.measured_in(copy, col, []), [])
        self.lib._online[away] = False                          # nothing to compare with
        self.assertEqual(found(), [0, None, None, 3, None, 3, 1, None, None])
        shutil.move(os.path.dirname(there[0]), os.path.join(self.dir, 'unplugged'))
        self.lib.refresh_online()
        self.assertEqual(found(), [0, None, None, 3, None, 3, 1, None, None])
        self.lib.remove_root(away)
        self.assertEqual(found()[2:], [2, 3, None, 3, 1, None, None])
        # another file by now
        changed(files[0], files[0], PatientName='KIM^YOUNGHEE')
        changed(files[2], files[2], SOPInstanceUID='2.25.80')
        changed(files[3], files[3], StudyInstanceUID='2.25.81')
        self.assertEqual(found()[2:], [None, None, None, None, 1, None, None])
        self.assertIsNone(found()[0])
        os.remove(files[1])
        self.assertEqual(set(found()), {None})
        shutil.move(self.lib.root_path(col), os.path.join(self.dir, 'gone'))
        self.lib.refresh_online()
        self.assertEqual(set(found()), {None})

    def test_a_large_copy_that_is_changed_in_the_middle(self):
        """content_id does not see it: the first and the last megabyte are the same."""
        os.makedirs(self.src)
        uid = generate_uid()
        write_file(os.path.join(self.src, '1.dcm'), study_uid=uid, series_uid=generate_uid(), size=1100)
        col = self.lib.create_anonymous('HCC', self.home, 'HCC')
        self.add(col, [uid], self.scan())
        copy = self.rows(col)[0]['study_uid']
        (path,) = self.lib.study_files(copy, col)
        there = os.path.join(self.dir, 'pacs', '1.dcm')
        os.makedirs(os.path.dirname(there))
        whole = read(path)
        self.assertGreater(len(whole), hvm.SEEN_WHOLE)
        middle = len(whole) // 2
        with open(there, 'wb') as f:
            f.write(whole[:middle] + bytes([whole[middle] ^ 1]) + whole[middle + 1:])
        self.assertEqual(hvm.content_id(path), hvm.content_id(there))
        marks = [hvm.new('measure', copy, image, 0, points=[[1, 1], [9, 9]], value={'length': 9.05, 'unit': 'mm'})
                 for image in (str(pydicom.dcmread(path).SOPInstanceUID), hvm.content_id(path))]

        def found():
            return [rec is not None for _m, rec in self.lib.measured_in(copy, col, marks)]
        self.assertEqual(found(), [True, True])
        away = self.lib.add_root(os.path.dirname(there))[0]
        self.lib.scan_root(away)
        self.assertEqual(found(), [False, False])
        self.lib._online[away] = False
        self.assertEqual(found(), [False, False])
        self.lib._online[away] = True
        shutil.copyfile(path, there)
        self.assertEqual(found(), [True, True])
        st = os.stat(there)                                     # the same is not remembered of a file: it can
        with open(there, 'r+b') as f:                           # change and keep its size and its time
            f.seek(middle)
            f.write(bytes([whole[middle] ^ 1]))
        os.utime(there, ns=(st.st_atime_ns, st.st_mtime_ns))
        self.assertEqual(found(), [False, False])
        shutil.copyfile(path, there)
        self.lib._online[away] = False                          # (of the same size: who knows)
        self.assertEqual(found(), [False, False])
        self.lib._online[away] = True
        with open(there, 'ab') as f:
            f.write(bytes(2))
        self.lib.scan_root(away)
        self.assertEqual(found(), [False, True])
        self.lib._online[away] = False
        self.assertEqual(found(), [False, True])

    def test_copies_that_an_earlier_version_mixed_up_are_read_again(self):
        """The new UIDs of two patients with the same ones are the same again.  (Not with the
        study: no copy that an earlier version has listed counts before the next scan.)"""
        twins = write_twins(os.path.join(self.src, 'one'), os.path.join(self.src, 'two'))[:2]
        src = self.scan()
        col = self.lib.create_anonymous('HCC', self.home, 'HCC')
        self.assertEqual(self.add(col, twins, src)['new'], 6)
        self.lib.close()
        as_version(2, self.lib.db_path)
        self.lib = self.library('library.db')
        self.assertEqual((self.rows(col), self.lib.waits_to_be_read(col)), ([], True))
        listed = next(s['study_uid'] for s in self.lib.studies() if s['study_uid'] in twins)
        files = self.lib.unread([listed])
        self.assertEqual({rid: len(rels) for rid, rels in files.items()}, {src: 6})
        self.lib.read_again(files)
        self.assertEqual(self.lib.scan_root(col)['read'], 6)
        self.assertEqual(sorted(r['n_images'] for r in self.rows(col)), [3, 3])
        self.assertEqual(self.lib.unread(twins), {})
        for uid in twins:
            res = self.add(col, [uid], src)
            self.assertEqual((res['new'], res['old']), (0, 3))

    def test_other_images_with_the_same_uid_from_another_folder(self):
        uid, sop, places = generate_uid(), generate_uid(), []
        for k in (1, 2):
            write_file(os.path.join(self.dir, str(k), 'x.dcm'), study_uid=uid, series_uid='1.2.3.4',
                       sop_uid=sop, instance_number=k)
            places.append(self.lib.add_root(os.path.join(self.dir, str(k)))[0])
            self.lib.scan_root(places[-1])
        col = self.lib.create_anonymous('HCC', self.home, 'HCC')
        for new in ([1, 1], [0, 0]):
            self.assertEqual([self.add(col, [uid], src)['new'] for src in places], new)
        (row,) = self.rows(col)
        copies = [pydicom.dcmread(f) for f in self.lib.study_files(row['study_uid'], col)]
        self.assertEqual(sorted(ds.InstanceNumber for ds in copies), [1, 2])
        self.assertEqual(len({ds.SOPInstanceUID for ds in copies}), 2)

    def test_in_worker_processes(self):
        a = self.study('a', series=((1, 'Axial', 70),), size=16)
        src = self.scan()
        col = self.lib.create_anonymous('HCC', self.home, 'HCC')
        seen = []
        with ProcessPoolExecutor(2) as ex:
            res = self.add(col, [a], src, get_executor=lambda: ex,
                           progress=lambda done, total: seen.append((done, total)))
        self.assertEqual((res['new'], res['failed'], res['error']), (70, 0, None))
        self.assertEqual(seen[0], (0, 70))
        self.assertEqual(seen[-1], (70, 70))
        self.assertEqual(self.rows(col)[0]['n_images'], 70)

    def screens(self, folder, *images, name='CHOI', pid='555', study=None, series=None):
        """An ultrasound study: images are arguments for write_us -> its UID."""
        study, series = study or generate_uid(), series or generate_uid()
        for k, how in enumerate(images, 1):
            write_us(os.path.join(self.src, folder, f'{k}.dcm'), study_uid=study, series_uid=series,
                     instance_number=k, patient_name=name, patient_id=pid, birth_date='19800101',
                     **{'regions': [region(20, 30, 139, 99)], **how})
        return study

    def reviewed(self, col, uid, src, res, take=lambda k: True):
        """The second time round, as the review screen has it done."""
        plan = self.lib.copy_plan(col, uid, src)
        looks = {r['file']['path']: look_at(r, r['file']['path'])
                 for k, r in enumerate(res['review']) if take(k) and r['plan']['source_uid'] == uid}
        plan['files'] = [f for f in plan['files'] if f['path'] in looks]
        plan['reviewed'] = looks
        return plan

    def test_ultrasound_goes_in_after_somebody_has_looked_at_it(self):
        us = self.screens('us', {}, dict(frames=3), dict(regions=[]), {})
        ct = self.study('ct')
        src = self.scan()
        col = self.lib.create_anonymous('HCC', self.home, 'HCC')
        res = self.add(col, [us, ct], src)
        self.assertEqual((res['new'], len(res['review'])), (5, 3))
        self.assertEqual([(why, n) for _p, _s, why, n in res['skipped']], [('regions', 1)])
        self.assertEqual([r['file']['path'][-5:] for r in res['review']], ['1.dcm', '2.dcm', '4.dcm'])
        self.assertEqual([r['frames'] for r in res['review']], [1, 3, 1])
        # Until then the number belongs to nobody.
        self.assertEqual(self.numbers(col), {'HCC-001': 5})
        with ProcessPoolExecutor(2) as pool:
            again = self.lib.copy_into(col, [self.reviewed(col, us, src, res, lambda k: k != 2)],
                                       get_executor=lambda: pool)
        self.assertEqual((again['new'], again['failed'], again['review'], again['skipped']), (2, 0, [], []))
        self.assertEqual(self.numbers(col), {'HCC-001': 5, 'HCC-002': 2})
        self.lib.scan_root(col)
        self.assertEqual([r['patient_id'] for r in self.rows(col)], ['HCC-001', 'HCC-002'])
        third = self.add(col, [us], src)                     # those that are in are not asked about again
        self.assertEqual((third['old'], [r['file']['path'][-5:] for r in third['review']]), (2, ['4.dcm']))
        self.assertEqual(self.numbers(col), {'HCC-001': 5, 'HCC-002': 2})

    def test_stopped_during_the_last_batch(self):
        """All files were looked at then, but nobody wants to go on with them."""
        for n in (2, 8, 9):
            with self.subTest(n):
                us = self.screens(f'us{n}', *[{}] * n)
                src = self.scan()
                col = self.lib.create_anonymous(f'HCC{n}', self.home, 'HCC')
                looked, real = [], hva._one_file

                def one(*args):
                    looked.append(1)
                    return real(*args)
                with mock.patch.object(hva, '_one_file', one):
                    res = self.add(col, [us], src, is_cancelled=lambda: bool(looked))
                self.assertEqual((res['cancelled'], res['new'], res['error']), (True, 0, None))
        ct = self.study('ct')                                # all of it went in: nothing was stopped
        src, done = self.scan(), []
        res = self.add(self.lib.create_anonymous('CT', self.home, 'CT'), [ct], src,
                       progress=lambda n, _t: done.append(n), is_cancelled=lambda: bool(done and done[-1]))
        self.assertEqual((res['cancelled'], res['new']), (False, 5))

    def test_a_long_clip_can_be_stopped(self):
        us = self.screens('us', dict(frames=40))
        src = self.scan()
        col = self.lib.create_anonymous('HCC', self.home, 'HCC')
        plan = self.reviewed(col, us, src, self.add(col, [us], src))
        frames, told, real, work = [], [], hva.erased_frame, hva.anonymize_files

        def noted(job, items):
            told.append(job['stop'])
            return work(job, items)

        def slow(args, *rest):
            frames.append(args[1])
            end = time.time() + 10
            while len(frames) == 3 and not os.path.exists(told[0]) and time.time() < end:
                time.sleep(0.01)
            return real(args, *rest)
        with ThreadPoolExecutor(1) as pool, mock.patch.object(hva, 'erased_frame', slow), \
                mock.patch.object(hva, 'anonymize_files', noted):
            asked = mock.Mock(return_value=pool)
            res = self.lib.copy_into(col, [plan], lambda: len(frames) >= 3, None, asked, None)
        self.assertEqual((res['cancelled'], res['new'], res['failed'], res['error']), (True, 0, 0, None))
        self.assertEqual(len(frames), 3)
        self.assertFalse(os.path.exists(os.path.dirname(told[0])))
        self.assertNotIn('watch-workers', [t.name for t in threading.enumerate()])
        self.assertEqual([n for _d, _s, names in os.walk(self.lib.root_path(col)) for n in names],
                         ['collection.json'])
        # The number stays: what was begun might be there after all.
        self.assertEqual(self.add(col, [self.study('ct', name='KIM', pid='9')], self.scan())['new'], 5)
        self.assertEqual(self.numbers(col), {'HCC-002': 5})

    def test_workers_are_not_sent_home_during_a_long_clip(self):
        us = self.screens('us', {})
        src = self.scan()
        col = self.lib.create_anonymous('HCC', self.home, 'HCC')
        plan = self.reviewed(col, us, src, self.add(col, [us], src))
        real = hva.anonymize_files
        with ThreadPoolExecutor(1) as pool:
            asked = mock.Mock(return_value=pool)

            def slow(job, items):
                before, end = asked.call_count, time.time() + 10
                while asked.call_count < before + 2 and time.time() < end:
                    time.sleep(0.01)
                self.assertLess(time.time(), end)
                return real(job, items)
            with mock.patch.object(hva, 'anonymize_files', slow):
                self.assertEqual(self.lib.copy_into(col, [plan], get_executor=asked)['new'], 1)

    def test_a_clip_has_a_worker_to_itself(self):
        us = self.screens('us', *[{}] * 10)
        src = self.scan()
        col = self.lib.create_anonymous('HCC', self.home, 'HCC')
        res = self.add(col, [us], src)
        sizes, real = [], hva.anonymize_files

        def counted(job, items):
            sizes.append(len(items))
            return real(job, items)
        with ThreadPoolExecutor(2) as pool, mock.patch.object(hva, 'anonymize_files', counted):
            asked = mock.Mock(return_value=pool)
            again = self.lib.copy_into(col, [self.reviewed(col, us, src, res)], get_executor=asked)
        self.assertEqual((again['new'], sizes), (10, [1] * 10))
        self.assertTrue(asked.called)                        # few files, but not in this process

    def test_stopped_and_taken_up_again(self):
        a = self.study('a', series=((1, 'Axial', 20),), size=16)
        b = self.study('b', name='KIM', pid='2222')
        src = self.scan()
        col = self.lib.create_anonymous('HCC', self.home, 'HCC')
        done = [0]
        res = self.add(col, [a, b], src, progress=lambda n, _t: done.__setitem__(0, n),
                       is_cancelled=lambda: done[0] >= 8)
        self.assertTrue(res['cancelled'])
        self.assertEqual(res['new'], 8)
        res = self.add(col, [a, b], src)
        self.assertEqual((res['new'], res['old']), (17, 8))
        self.assertEqual([r['patient_id'] for r in self.rows(col)], ['HCC-001', 'HCC-002'])

    def test_an_error_of_the_disk_stops_the_copy(self):
        a = self.study('a')
        src = self.scan()
        col = self.lib.create_anonymous('HCC', self.home, 'HCC')
        with mock.patch.object(hva, '_one_file', side_effect=OSError(28, 'No space left')):
            res = self.add(col, [a], src)
        self.assertEqual((res['error'], res['new']), ('space', 0))
        self.assertEqual(self.files(self.lib.root_path(col)), [hvc.MANIFEST])
        self.assertEqual(self.lib.linking_table(col), [])
        res = self.add(col, [a], src)
        self.assertEqual((res['new'], [r['patient_id'] for r in self.rows(col)]), (5, ['HCC-001']))

    def numbers(self, col):
        """{patient number in the files: how many}; no folder may hold two."""
        folder, out = self.lib.root_path(col), {}
        for d in next(os.walk(folder))[1]:
            files = [p for p in self.files(os.path.join(folder, d)) if p.endswith('.dcm')]
            ids = {pydicom.dcmread(os.path.join(folder, d, p)).PatientID for p in files}
            self.assertEqual(len(ids), 1, ids)
            number = ids.pop()
            self.assertTrue(d.startswith(number), d)
            out[number] = out.get(number, 0) + len(files)
        return out

    def ended_early(self, trouble):
        """A copy that ends while workers are still writing, after nothing but
        images that are left out; then another patient, then the first again."""
        a = self.study('a', series=((1, 'Axial', 72),))
        b = self.study('b', name='KIM', pid='2222', birth='19800101')
        src = self.scan()
        col = self.lib.create_anonymous('HCC', self.home, 'HCC')
        plan = self.lib.copy_plan(col, a, src)
        order = {f['path']: n for n, f in enumerate(plan['files'])}
        real, done = hva._one_file, [0]

        def one_file(path, *rest):
            n = order.get(path, 0)
            if path in order and n < 8:
                return 'capture'
            if n >= 8:
                time.sleep(0.01)
                if trouble and n == 8:
                    raise OSError(28, 'No space left')
            return real(path, *rest)
        with ThreadPoolExecutor(6) as pool, mock.patch.object(hva, '_one_file', one_file):
            res = self.lib.copy_into(col, [plan], progress=lambda n, _t: done.__setitem__(0, n),
                                     is_cancelled=lambda: not trouble and done[0] >= 8,
                                     get_executor=lambda: pool)
            there = self.files(self.lib.root_path(col))
            time.sleep(0.2)
            self.assertEqual(self.files(self.lib.root_path(col)), there)      # it is over
        self.assertEqual(len(there) - 1, res['new'])
        self.assertGreater(res['new'], 0)
        self.assertEqual(done[0], res['new'] + 8)
        self.add(col, [b], src)
        self.add(col, [a], src)
        self.assertEqual(self.numbers(col), {'HCC-001': 72, 'HCC-002': 5})
        self.assertEqual([r[:2] for r in self.lib.linking_table(col)],
                         [('HCC-001', '12345678'), ('HCC-002', '2222')])
        return res

    def test_stopping_waits_for_what_the_workers_have_begun(self):
        self.assertTrue(self.ended_early(trouble=False)['cancelled'])

    def test_so_does_an_error_of_the_disk(self):
        self.assertEqual(self.ended_early(trouble=True)['error'], 'space')

    def test_a_stopped_study_keeps_its_number(self):
        """Also when nothing of it was copied: the number is given back only
        when all its files were looked at."""
        a = self.study('a')
        b = self.study('b', name='KIM', pid='2222', birth='19800101')
        src = self.scan()
        col = self.lib.create_anonymous('HCC', self.home, 'HCC')
        with mock.patch.object(hva, '_one_file', side_effect=AssertionError):
            res = self.add(col, [a], src, is_cancelled=lambda: self.n_numbers() > 0)
        self.assertEqual((res['cancelled'], res['new']), (True, 0))
        self.assertEqual(self.files(self.lib.root_path(col)), [hvc.MANIFEST])
        self.add(col, [b], src)
        self.add(col, [a], src)
        self.assertEqual([(r[0], r[1]) for r in self.lib.linking_table(col)],
                         [('HCC-001', '12345678'), ('HCC-002', '2222')])

    def test_workers_that_die(self):
        """What was done is counted once, the rest is done without them."""
        a = self.study('a', series=((1, 'Axial', 72),))
        src = self.scan()
        col = self.lib.create_anonymous('HCC', self.home, 'HCC')
        asked = []

        class Pool(ThreadPoolExecutor):
            def submit(self, *args):
                asked.append(1)
                if len(asked) > 5:
                    raise RuntimeError('cannot schedule new futures after shutdown')
                return super().submit(*args)
        with Pool(4) as pool:
            res = self.add(col, [a], src, get_executor=lambda: pool)
        self.assertEqual(len(asked), 6)
        self.assertEqual((res['new'], res['old'], res['failed'], res['cancelled']), (72, 0, 0, False))
        self.assertEqual(self.numbers(col), {'HCC-001': 72})

    def test_a_caller_that_fails_leaves_nothing_running(self):
        a = self.study('a', series=((1, 'Axial', 72),))
        src = self.scan()
        col = self.lib.create_anonymous('HCC', self.home, 'HCC')
        plan = self.lib.copy_plan(col, a, src)

        def progress(done, _total):
            if done:
                raise ZeroDivisionError
        real = hva._one_file
        with ThreadPoolExecutor(6) as pool, mock.patch.object(
                hva, '_one_file', lambda *args: time.sleep(0.01) or real(*args)):
            with self.assertRaises(ZeroDivisionError):
                self.lib.copy_into(col, [plan], progress=progress, get_executor=lambda: pool)
            there = self.files(self.lib.root_path(col))
            time.sleep(0.2)
            self.assertEqual(self.files(self.lib.root_path(col)), there)

    def test_a_file_held_by_another_program(self):
        a = self.study('a')
        src = self.scan()
        col = self.lib.create_anonymous('HCC', self.home, 'HCC')
        with held(2) as tries:
            res = self.add(col, [a], src)
        self.assertEqual((res['new'], res['failed'], res['error']), (5, 0, None))
        self.assertGreater(len(tries), 10)
        parts = {os.path.basename(src) for src, _n in tries if src.endswith('.part')}
        # by their names they are known as ours, whoever wrote them
        self.assertTrue(parts and all(n.startswith(hvc._PART + hvc.RUN) for n in parts), parts)
        self.assertFalse([p for p in self.files(self.lib.root_path(col)) if hvc._PART in p])

    def test_a_file_that_is_not_let_go(self):
        """The copy stops; what is half-written goes as soon as it can."""
        a = self.study('a')
        src = self.scan()
        col = self.lib.create_anonymous('HCC', self.home, 'HCC')
        plan = self.lib.copy_plan(col, a, src)
        real_replace, real_remove, keep = os.replace, os.remove, [2]

        def replace(src, dst):
            if src.endswith('.part'):
                raise PermissionError(13, 'Access is denied')
            real_replace(src, dst)

        def remove(path):
            if path.endswith('.part') and keep[0]:
                keep[0] -= 1
                raise PermissionError(13, 'Access is denied')
            real_remove(path)
        with mock.patch.object(os, 'replace', replace), mock.patch.object(os, 'remove', remove), \
                mock.patch.object(hvc, '_HELD_WAITS', (0.001,) * 3):
            res = self.lib.copy_into(col, [plan])
        self.assertEqual((res['new'], res['error'], keep), (0, 'Access is denied', [0]))
        self.assertEqual(self.files(self.lib.root_path(col)), [hvc.MANIFEST])

    def test_reasons_are_told_by_series(self):
        a = self.study('a', series=((1, 'Axial', 40), (2, 'Screen', 30), (3, 'HBP', 20)))
        src = self.scan()
        col = self.lib.create_anonymous('HCC', self.home, 'HCC')
        plan = self.lib.copy_plan(col, a, src)
        screen = next(s for s, (_n, desc) in plan['labels'].items() if desc == 'Screen')
        captures = {f['path'] for f in plan['files'] if f['series'] == screen}
        real = hva._one_file
        with ThreadPoolExecutor(4) as pool, mock.patch.object(
                hva, '_one_file', lambda p, *rest: 'capture' if p in captures else real(p, *rest)):
            res = self.lib.copy_into(col, [plan], get_executor=lambda: pool)
        self.assertEqual(res['new'], 60)
        self.assertEqual([x[1:] for x in res['skipped']], [(screen, 'capture', 30)])

    def test_from_one_set_into_another(self):
        a = self.study('a')
        src = self.scan()
        one = self.lib.create_anonymous('One', self.home, 'HCC')
        self.add(one, [a], src)
        first = self.rows(one)[0]['study_uid']
        two = self.lib.create_anonymous('Two', self.home, 'HCC')
        res = self.add(two, [first], one)
        self.assertEqual((res['new'], res['failed']), (5, 0))
        self.assertNotEqual(self.rows(two)[0]['study_uid'], first)


class Patients(unittest.TestCase):
    def test_same_patient(self):
        hong = ('123', 'HONG GILDONG', '19700315')
        for other, same in [
                (hong, True), (('123', '홍길동', '19700315'), True),
                (('123', 'hong gildong', ''), True), (('123', '', ''), True),
                (('123', 'KIM', '19800101'), False), (('123', 'KIM', ''), False),
                (('124', 'HONG GILDONG', '19700315'), False), (('', 'HONG GILDONG', '19700315'), False)]:
            self.assertEqual(_same_patient(hong, other), same, other)
            self.assertEqual(_same_patient(other, hong), same, other)
        # no usable ID: name and birth date, both
        self.assertTrue(_same_patient(('', 'HONG', '19700315'), ('0000', 'HONG', '19700315')))
        self.assertFalse(_same_patient(('', 'HONG', ''), ('', 'HONG', '')))
        # sets that were anonymised before: every study may be someone else
        self.assertFalse(_same_patient(('Anonymous', 'Anonymous', ''), ('Anonymous', 'Anonymous', '')))

    def test_prefix(self):
        self.assertEqual(anon_prefix(' hcc 2026/a '), 'HCC2026A')
        self.assertEqual(anon_prefix('간암'), '')
        self.assertEqual(anon_prefix('-_-'), '')


class Linking(Case):
    def setUp(self):
        super().setUp()
        self.a = self.study('a')
        self.src_id = self.scan()
        self.col = self.lib.create_anonymous('HCC', self.home, 'HCC')
        self.add(self.col, [self.a], self.src_id)
        self.folder = self.lib.root_path(self.col)

    def test_table(self):
        (row,) = self.lib.linking_table(self.col)
        new = self.rows(self.col)[0]
        self.assertEqual(row, ('HCC-001', '12345678', 'HONG GILDONG', '19700315', '20261201',
                               new['study_date'], 'Test study', 'A0001', self.a, new['study_uid']))
        self.assertEqual(self.lib.originals(self.col), {new['study_uid']: self.a})
        self.assertEqual(self.lib.linking_table(self.src_id), [])

    def test_survives_the_list_and_the_index(self):
        """Off the list and back, and an index made anew: the numbers stay."""
        before = self.lib.linking_table(self.col)
        self.lib.remove_root(self.col)
        col, outcome, _ = self.lib.adopt_collection(self.folder)
        self.assertEqual(outcome, 'added')
        self.lib.clear_index()
        for rid in (self.src_id, col):
            self.lib.scan_root(rid)
        self.assertEqual(self.lib.linking_table(col), before)
        self.study('a2', study_date='20260501')
        self.lib.scan_root(self.src_id)
        a2 = next(r['study_uid'] for r in self.lib.studies() if r['study_date'] == '20260501')
        self.add(col, [a2], self.src_id)
        self.assertEqual([r['patient_id'] for r in self.rows(col)], ['HCC-001', 'HCC-001'])

    def test_another_library_cannot_add_without_the_table(self):
        other = self.library('other.db')
        src = self.scan(other)
        col, _o, _d = other.adopt_collection(self.folder)
        other.scan_root(col)
        self.assertEqual(self.rows(col, other)[0]['patient_id'], 'HCC-001')
        with self.assertRaises(NoLinkingKey):
            other.copy_plan(col, self.a, src)
        with self.assertRaises(NoLinkingKey):
            other.linking_table(col)
        # with the first library's file it can, and the patient is known there
        b = self.study('b', name='KIM', pid='2222', birth='19800101')
        a2 = self.study('a2', study_date='20260501')
        other.scan_root(src)
        dest = self.lib.export_to(os.path.join(self.dir, 'moved', 'lib.db'))
        other.import_from(dest)
        self.assertEqual(other.linking_table(col), self.lib.linking_table(self.col))
        res = self.add(col, [b, a2], src, other)
        self.assertEqual(res['new'], 10)
        self.assertEqual([r['patient_id'] for r in self.rows(col, other)],
                         ['HCC-001', 'HCC-001', 'HCC-002'])

    def test_a_number_used_by_another_pc_is_not_given_again(self):
        dest = self.lib.export_to(os.path.join(self.dir, 'moved', 'lib.db'))
        other = self.library('other.db')
        other.import_from(dest)
        src = next(r['id'] for r in other.roots() if r['kind'] == 'folder')
        col = next(r['id'] for r in other.roots() if r['kind'] == 'anonymized')
        b = self.study('b', name='KIM', pid='2222', birth='19800101')
        c = self.study('c', name='PARK', pid='3333', birth='19810101')
        other.scan_root(src)
        self.lib.scan_root(self.src_id)
        self.add(col, [b], src, other)                 # HCC-002, there
        self.lib.scan_root(self.col)
        self.add(self.col, [c], self.src_id)
        self.assertEqual([r['patient_id'] for r in self.rows(self.col)],
                         ['HCC-001', 'HCC-002', 'HCC-003'])

    def test_listed_as_a_folder_and_then_as_what_it_is(self):
        self.lib.remove_root(self.col)
        rid, _o, _d = self.lib.add_root(self.folder)
        self.assertIsNone(self.lib._anon_key(rid))
        same, outcome, _d = self.lib.adopt_collection(self.folder)
        self.assertEqual((same, outcome), (rid, 'added'))
        self.assertIsNotNone(self.lib._anon_key(rid))

    def test_wipe_erases_the_table(self):
        self.lib.wipe()
        conn = self.lib._conn()
        for table in ('anon_set', 'anon_study'):
            self.assertEqual(conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone(), (0,))

    def test_a_lost_collection_file_is_written_again_as_what_it_was(self):
        """Or the next PC would take it for a collection that takes originals."""
        path = os.path.join(self.folder, hvc.MANIFEST)
        before = json.loads(read(path))
        for damage in (None, b'{"format'):
            os.remove(path)
            if damage:
                with open(path, 'wb') as f:
                    f.write(damage)
            self.assertTrue(self.lib.sync_collection(self.col))
            now = json.loads(read(path))
            self.assertEqual((now['format'], now['type']), (before['format'], before['type']))
        self.assertIsNotNone(self.lib.copy_plan(self.col, self.a, self.src_id)['secret'])

    def test_version_4_4_0_does_not_take_it_for_a_collection(self):
        """That version would copy originals into it."""
        data, _digest = hvc.load_manifest(self.folder)
        self.assertNotEqual(data['format'], 'hwangviewer-collection')
        kind = self.lib._conn().execute("SELECT kind FROM root WHERE id=?", (self.col,)).fetchone()[0]
        self.assertNotIn(kind, ('collection', 'folder'))
        data['format'] = 'hwangviewer-collection'          # and no half-way house here
        hvc.save_manifest(self.folder, data)
        with self.assertRaises(hvc.DamagedManifest):
            hvc.load_manifest(self.folder)

    def test_taking_out_and_adding_again(self):
        uid = self.rows(self.col)[0]['study_uid']
        date = self.rows(self.col)[0]['study_date']
        for path in self.lib.trash_list(self.col, uid):
            shutil.rmtree(path)
        self.lib.forget_copy(self.col, uid)
        self.assertEqual(self.lib.linking_table(self.col), [])
        self.add(self.col, [self.a], self.src_id)
        (row,) = self.rows(self.col)
        self.assertEqual((row['study_uid'], row['patient_id'], row['study_date']),
                         (uid, 'HCC-001', date))

    def test_names_that_cannot_be(self):
        with self.assertRaises(ValueError):
            self.lib.create_anonymous('X', self.home, '간암')
        with self.assertRaises(FileExistsError):
            self.lib.create_anonymous('HCC', self.home, 'HCC')
        self.assertEqual(self.lib._conn().execute("SELECT COUNT(*) FROM anon_set").fetchone(), (1,))

    def test_every_copy_reads_as_anonymised(self):
        for rel in self.files(self.folder):
            if rel.endswith('.dcm'):
                ds = pydicom.dcmread(os.path.join(self.folder, rel))
                self.assertEqual((ds.PatientIdentityRemoved, str(ds.PatientName)), ('YES', 'HCC-001'))


if __name__ == '__main__':
    unittest.main()
