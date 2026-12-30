"""Annotations and key images outside the viewer: what is measured, the library,
collections, de-identified copies.  python -m unittest discover -s tests"""

import json
import math
import os
import random
import shutil
import sqlite3
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np
import pydicom
from pydicom.uid import generate_uid

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import hv_collection as hvc                                        # noqa: E402
import hv_dicom as hd                                              # noqa: E402
import hv_library                                                  # noqa: E402
import hv_marks as hvm                                             # noqa: E402
from hv_library import Library                                     # noqa: E402
from make_dicom import write_file, write_study, write_us            # noqa: E402
import test_anon_collections                                       # noqa: E402

SQUARE = [[10, 20], [10, 30], [20, 30], [20, 20]]


def mark(kind='arrow', study='1.2.3', image='1.2.3.4', frame=0, points=((1, 2), (3, 4)), **rest):
    if kind == 'key':
        return hvm.new(kind, study, image, frame, **rest)
    return hvm.new(kind, study, image, frame, points=hvm.rounded(points), **rest)


def ids(marks):
    return [m['id'] for m in marks]


class Measuring(unittest.TestCase):
    def setUp(self):
        self.pixels = np.arange(64 * 64, dtype=np.float32).reshape(64, 64)

    def in_it(self, kind, points, shape=(64, 64)):
        full = np.zeros(shape, bool)
        found = hvm.inside(kind, points, shape)
        if found is not None:
            r, c, mask = found
            full[r:r + mask.shape[0], c:c + mask.shape[1]] = mask
        return full

    def test_the_pixels_whose_centre_is_inside(self):
        square = self.in_it('polygon', SQUARE)
        self.assertTrue(square[10:20, 20:30].all())
        self.assertEqual(square.sum(), 100)
        # an ellipse is the same from all sides
        disc = self.in_it('roi', [[10, 20], [21, 31]])
        self.assertEqual((np.argwhere(disc).min(0).tolist(), np.argwhere(disc).max(0).tolist()),
                         ([10, 20], [20, 30]))
        for turned in (disc[10:21, 20:31][::-1], disc[10:21, 20:31][:, ::-1], disc[10:21, 20:31].T):
            self.assertTrue((turned == disc[10:21, 20:31]).all())
        self.assertAlmostEqual(self.in_it('roi', [[3, 4], [53, 44]]).sum(), math.pi * 25 * 20, delta=25)
        # which corners the box was drawn from makes no difference
        self.assertTrue((self.in_it('roi', [[21, 20], [10, 31]]) == disc).all())

    def test_any_outline_as_worked_out_point_by_point(self):
        rnd = random.Random(4)
        for n in range(60):
            points = [[rnd.uniform(-8, 40), rnd.uniform(-8, 40)] for _ in range(rnd.randint(3, 9))]
            if n % 3 == 0:                              # corners at the centres of pixels
                points = [[math.floor(r) + .5, math.floor(c) + .5] for r, c in points]
            slow = np.zeros((32, 32), bool)
            for r in range(32):
                for c in range(32):
                    odd, (r0, c0) = False, points[-1]
                    for r1, c1 in points:
                        if (r0 <= r + .5) != (r1 <= r + .5) and c + .5 >= c0 + (r + .5 - r0) * (c1 - c0) / (r1 - r0):
                            odd = not odd
                        r0, c0 = r1, c1
                    slow[r, c] = odd
            self.assertTrue((self.in_it('polygon', points, (32, 32)) == slow).all(), points)

    def test_values(self):
        got = hvm.region('polygon', SQUARE, self.pixels, (0.5, 0.8), 'HU')
        values = self.pixels[10:20, 20:30]
        self.assertAlmostEqual(got['area'], 100 * 0.5 * 0.8)
        self.assertEqual((got['area_unit'], got['unit']), ('mm2', 'HU'))
        for k, v in (('mean', values.mean()), ('sd', values.std()), ('min', values.min()), ('max', values.max())):
            self.assertAlmostEqual(got[k], v, places=3)
        self.assertEqual(hvm.region('roi', [[0, 0], [9, 9]], self.pixels, (None, None), 'SI')['area_unit'], 'px2')
        # the part that is on the image; nothing; between the centres of the pixels
        self.assertEqual(hvm.region('polygon', [[-5, -5], [-5, 5], [5, 5], [5, -5]],
                                    self.pixels, (1, 1), 'SI')['area'], 25)
        self.assertIsNone(hvm.region('polygon', [[-5, -5], [-5, -2], [-2, -2]], self.pixels, (1, 1), 'SI'))
        self.assertIsNone(hvm.region('polygon', [[3.6, 3.6], [3.6, 4.4], [4.4, 4.4], [4.4, 3.6]],
                                     self.pixels, (1, 1), 'SI'))
        self.assertEqual(hvm.length((0, 0), (3, 4), (2.0, 1.0)), {'length': math.hypot(6, 4), 'unit': 'mm'})
        self.assertEqual(hvm.length((0, 0), (3, 4), (None, None)), {'length': 5.0, 'unit': 'px'})

    def test_a_table_has_what_the_screen_shows(self):
        rnd = random.Random(1)
        for _ in range(400):
            mm = rnd.random() < .5
            value = {'area': rnd.uniform(0, 3000) if mm else float(rnd.randint(1, 9000)),
                     'area_unit': 'mm2' if mm else 'px2', 'unit': 'HU',
                     **{k: rnd.uniform(-1000, 3000) for k in ('mean', 'sd', 'min', 'max')}}
            m = {'type': 'roi', 'value': value}
            shown = ' '.join(hvm.lines(m)).split()
            *_length, area_mm, area_px, mean, sd, low, high, unit = hvm.cells(m)
            self.assertEqual(shown, ['ROI', f'{area_mm:.1f}' if mm else f'{area_px}', value['area_unit'], 'Mean',
                                     f'{mean:.1f}', unit, 'Min', f'{low:.1f}', 'Max', f'{high:.1f}', 'SD', f'{sd:.1f}'])
            self.assertEqual(area_px if mm else area_mm, '')
            length = {'type': 'measure', 'value': {'length': rnd.uniform(0, 400), 'unit': 'mm' if mm else 'px'}}
            row = hvm.cells(length)
            self.assertEqual(hvm.lines(length), [f"{row[0 if mm else 1]:.1f} {'mm' if mm else 'px'}"])
            self.assertEqual(row[1 if mm else 0], '')


class Marks(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix='hv-marks-')
        self.addCleanup(shutil.rmtree, self.dir, True)

    def test_which_image(self):
        one, clip = os.path.join(self.dir, 'one.dcm'), os.path.join(self.dir, 'clip.dcm')
        sop = write_file(one, study_uid='1.2', series_uid='1.2.1', sop_uid='1.2.1.1')
        write_us(clip, frames=3, sop_uid='1.2.1.2')
        images = [i for path in (one, clip) for i in hd.images_of(*hd._read_dicom_header(path))]
        self.assertEqual([hvm.image_of(i) for i in images],
                         [(sop, 0), ('1.2.1.2', 1), ('1.2.1.2', 2), ('1.2.1.2', 3)])

    def test_files_without_a_uid(self):
        path = os.path.join(self.dir, 'a')
        for size in (10, 3 << 20):
            with open(path, 'wb') as f:
                f.write(os.urandom(size))
            shutil.copy(path, path + '2')
            self.assertEqual(hvm.content_id(path), hvm.content_id(path + '2'))
            for at in (0, size - 1):
                with open(path, 'rb') as f:
                    data = bytearray(f.read())
                data[at] ^= 1
                with open(path + '3', 'wb') as f:
                    f.write(data)
                self.assertNotEqual(hvm.content_id(path), hvm.content_id(path + '3'))

    def test_the_later_version_counts_in_whatever_order(self):
        a = mark('text', points=[(1, 1)], text='a')
        b = {**a, 'text': 'b', 'changed': a['changed'] + 5}
        gone = hvm.deleted(b)
        self.assertGreater(gone['changed'], b['changed'])
        same = {**a, 'text': 'c'}                        # in the same millisecond on two PCs
        for versions, winner in (((a, b), b), ((a, b, gone), gone), ((a, same), max(
                a, same, key=lambda m: json.dumps(m, sort_keys=True)))):
            for order in (versions, versions[::-1]):
                got = {}
                for m in order:
                    got = hvm.merged(got.values(), [m])
                self.assertEqual(got, {a['id']: winner})
        ahead = {**a, 'changed': a['changed'] + 10 ** 9}      # the other PC's clock
        self.assertGreater(hvm.stamp(ahead), ahead['changed'])
        many = [hvm.stamp() for _ in range(500)]
        self.assertEqual(many, sorted(set(many)))

    def test_a_key_image_is_one_mark_wherever_it_is_made(self):
        self.assertEqual(mark('key')['id'], mark('key')['id'])
        self.assertNotEqual(mark('key')['id'], mark('key', frame=2)['id'])
        self.assertNotEqual(mark()['id'], mark()['id'])
        # of two studies whose images somebody gave the same UIDs each has its own
        self.assertNotEqual(mark('key', '1.2')['id'], mark('key', '1.3')['id'])
        # but the UID the library makes up for a study that has none is not the same for good
        self.assertEqual(len({mark('key', study, image)['id'] for study in ('', 'x2-study-1', 'x2-study-2')
                              for image in ('1.2.3',)}), 1)
        self.assertEqual(mark('key', '1.2', 'x-0')['id'], mark('key', '1.3', 'x-0')['id'])

    def test_whose_image_it_is(self):
        real, made_up = mark(study='1.2'), mark(study='x2-study-1')
        nameless, bare = mark(study=''), mark(study='x2-study-1', image='x-00')
        #               the header of the image says: 1.2, 1.3, nothing
        for m, wanted in ((real, (True, False, False)), (made_up, (False, False, True)),
                          (nameless, (False, False, True)), (bare, (True, True, True))):
            self.assertEqual(tuple(hvm.belongs(m, study) for study in ('1.2', '1.3', '')), wanted, m)

    def test_what_a_file_may_hold(self):
        good = mark('roi', value={'area': 1.0, 'area_unit': 'mm2', 'mean': 1.0, 'sd': 0.0, 'min': 1.0,
                                  'max': 1.0, 'unit': 'HU'}, label=[3, 4])
        self.assertEqual(hvm.clean(good), good)
        later = {**mark('sketch'), 'points': 'not as we know them', 'width': 3}
        self.assertEqual(hvm.clean(later), later)               # made by a later version: kept
        for wrong in (None, [], {}, {**good, 'id': ''}, {**good, 'image': 5}, {**good, 'frame': -1},
                      {**good, 'frame': True}, {**good, 'changed': 1.5}, {**good, 'type': ''},
                      {**good, 'type': None}, {**good, 'points': [[1, 2]]}, {**good, 'points': [[1, 2], [3]]},
                      {**good, 'points': [[1, 2], [3, float('nan')]]}, {**good, 'points': [[1, 2], [3, 1e30]]},
                      {**good, 'points': [[1, 2], [3, '4']]}, mark('text', points=[(1, 1)]),
                      mark('polygon'), {**mark('text', points=[(1, 1)]), 'text': 5},
                      {**good, 'id': 'x' * 300}):
            self.assertIsNone(hvm.clean(wrong), wrong)
        for key, bad in (('value', {'area': 1}), ('value', 5), ('value', {**good['value'], 'mean': 'x'}),
                         ('value', {**good['value'], 'area_unit': 'acres'}), ('label', [1]), ('label', 'x')):
            cleaned = hvm.clean({**good, key: bad})
            self.assertNotIn(key, cleaned)
            self.assertEqual(cleaned['points'], good['points'])
        self.assertNotIn('window', hvm.clean(mark('key', window=[40, 0])))
        self.assertEqual(hvm.clean({**good, 'deleted': True}).keys(),
                         {'id', 'study', 'image', 'frame', 'changed', 'deleted'})
        self.assertEqual(hvm.lines({'type': 'roi'}) + hvm.lines(later), [])

    def test_a_file_that_is_not_one_of_ours(self):
        path = os.path.join(self.dir, 'x.json')
        for text in ('', '[]', '{', '{"format": "hwangviewer-annotations"}', '\xff',
                     '{"format": "other", "study": "1", "marks": []}',
                     '{"format": "hwangviewer-annotations", "study": 1, "marks": []}',
                     '{"format": "hwangviewer-annotations", "study": "1", "marks": {}}', '[' * 100000):
            with open(path, 'w', encoding='latin-1') as f:
                f.write(text)
            with self.assertRaises(ValueError):
                hvm.load(path)
        m = mark('text', points=[(1, 1)], text='간 전이 "?"\n둘째 줄')
        hvm.save(self.dir, '1.2.3', [m])
        self.assertEqual(hvm.load(os.path.join(self.dir, 'annotations', hvm.file_name('1.2.3'))), ('1.2.3', [m]))
        self.assertEqual(os.listdir(os.path.join(self.dir, 'annotations')), [hvm.file_name('1.2.3')])
        with self.assertRaises(OSError):                # the drive has just gone
            hvm.save(os.path.join(self.dir, 'gone'), '1.2.3', [m])
        self.assertFalse(os.path.exists(os.path.join(self.dir, 'gone')))


class Case(test_anon_collections.Case):
    """A library with a folder of studies, src."""
    def sops(self, folder, base=None):
        """The files in a folder as {series number: [SOP instance UIDs]}"""
        out = {}
        for path in sorted(os.path.join(d, n) for d, _s, names in os.walk(
                os.path.join(base or self.src, folder)) for n in names if n.endswith('.dcm')):
            ds = pydicom.dcmread(path, stop_before_pixels=True)
            out.setdefault(int(ds.SeriesNumber), []).append((int(ds.InstanceNumber), str(ds.SOPInstanceUID)))
        return {k: [sop for _n, sop in sorted(v)] for k, v in out.items()}

    def snapshot(self, folder):
        return {p.replace(os.sep, '/'): test_anon_collections.read(os.path.join(folder, p)) for p in self.files(folder)}

    def move_on(self, library, m, **change):
        library.put_marks([{**m, **change, 'changed': hvm.stamp(m)}])

    def marks_file(self, col, uid, lib=None):
        return os.path.join((lib or self.lib).root_path(col), 'annotations', hvm.file_name(uid))

    def collect(self, uids, src, name='HCC'):
        col = self.lib.create_collection(name, self.home)
        self.add(col, uids, src)
        return col


class InTheLibrary(Case):
    def test_kept_changed_and_deleted(self):
        a = self.study('a')
        self.scan()
        sops = self.sops('a')[1]
        one, two = mark(study=a, image=sops[0]), mark('text', a, sops[1], points=[(5, 5)], text='여기')
        self.lib.put_marks([two, one])
        self.assertEqual(ids(self.lib.marks_on(sops)), sorted(ids([one, two])))
        self.assertEqual(self.lib.marks_on([sops[1]]), [two])
        self.assertEqual(self.lib.marks_on([]), [])
        self.move_on(self.lib, two, text='저기')
        self.assertEqual(self.lib.marks_on([sops[1]])[0]['text'], '저기')
        self.assertEqual(self.lib.put_marks([two]), [])               # an older version
        self.assertEqual(self.lib.marks_on([sops[1]])[0]['text'], '저기')
        self.lib.put_marks([hvm.deleted(one)])
        self.assertEqual(ids(self.lib.marks_of(a)), [two['id']])
        self.assertEqual(self.lib.marks_on([sops[0]]), [])
        self.assertEqual(ids(self.lib.marks_of(a, with_deleted=True)), sorted(ids([one, two])))
        self.assertEqual(self.lib.put_marks([one]), [])

    def test_what_the_user_does_counts_though_a_clock_was_ahead(self):
        ahead = mark('text', points=[(1, 1)], text='from the other PC')
        ahead['changed'] += 10 ** 8
        self.lib.put_marks([ahead])
        mine = {**ahead, 'text': 'mine', 'changed': hvm.stamp()}
        self.assertEqual(self.lib.put_marks([mine]), [])
        self.lib.put_marks([mine], now=True)
        got, = self.lib.marks_of('1.2.3')
        self.assertEqual((got['text'], got['changed'] > ahead['changed']), ('mine', True))

    def test_they_stay_when_the_index_goes(self):
        a = self.study('a')
        src = self.scan()
        m = mark(study=a, image=self.sops('a')[1][0])
        self.lib.put_marks([m])
        self.lib.remove_root(src)
        self.assertEqual(self.lib.marks_of(a), [m])
        self.lib.clear_index()
        self.scan()
        self.assertEqual(self.lib.studies()[0]['marks'], (1, 0, 0))
        self.lib.wipe()
        self.assertEqual(self.lib.marks_of(a), [])

    def test_counts_and_measurements(self):
        a, b = self.study('a'), self.study('b', pid='2')
        self.scan()
        sops = self.sops('a')
        length = {'length': 12.34, 'unit': 'mm'}
        area = {'area': 5.0, 'area_unit': 'px2', 'mean': 1.0, 'sd': 1.0, 'min': 0.0, 'max': 2.0, 'unit': 'SI'}
        late = mark('measure', a, sops[2][1], value=length)
        early = mark('polygon', a, sops[1][2], points=SQUARE, value=area)
        nowhere = mark('roi', a, '9.9', value=area)
        self.lib.put_marks([late, early, nowhere, mark(study=a, image=sops[1][0]), mark('key', a, sops[1][0]),
                            mark('measure', a, sops[1][0]),        # its values were damaged
                            hvm.deleted(mark('measure', a, sops[1][0], value=length))])
        rows = {r['study_uid']: r['marks'] for r in self.lib.studies()}
        self.assertEqual(rows, {a: (5, 4, 1), b: (0, 0, 0)})
        self.assertEqual(self.lib.mark_counts(b), {})
        got = self.lib.measurements(a)
        self.assertEqual(ids(m for m, _w in got), ids([early, late, nowhere]))
        self.assertEqual([(w['number'], w['series'], w['modality'], w['image']) for _m, w in got],
                         [(1, 'Axial', 'CT', 3), (2, 'HBP', 'CT', 2), (None, '', '', None)])

    def test_whose_a_measurement_is_when_two_files_have_its_uid(self):
        value = {'length': 12.34, 'unit': 'mm'}
        for n, (one, other, patient) in enumerate((
                (('7', 'A^B'), ('7', 'A^B'), ('A B', '7')), (('0', 'A^B'), ('00', 'A^B'), None),
                (('000', 'ANONYMOUS'), ('ANONYMOUS', 'ANONYMOUS'), None), (('', 'A^B'), ('', 'C^D'), None))):
            with self.subTest(one, other=other):
                study, series, sop = generate_uid(), generate_uid(), generate_uid()
                for k, (pid, name) in enumerate((one, other)):
                    write_file(os.path.join(self.src, str(n), str(k), '1.dcm'), study_uid=study, series_uid=series,
                               sop_uid=sop, patient_id=pid, patient_name=name)
                self.scan()
                self.lib.put_marks([mark('measure', study, sop, value=value)])
                (_mark, place), = self.lib.measurements(study)
                self.assertEqual(place['patient'], patient)

    def test_another_library_is_brought_in(self):
        a = self.study('a')
        self.scan()
        sop = self.sops('a')[1][0]
        both, mine = mark(study=a, image=sop), mark('key', a, sop)
        self.lib.put_marks([both, mine])
        copy = os.path.join(self.dir, 'usb', 'HwangViewer-library.db')
        os.makedirs(os.path.dirname(copy))
        self.lib.export_to(copy)
        usb = Library(copy)
        self.assertEqual(ids(usb.marks_of(a)), sorted(ids([both, mine])))
        theirs = mark('text', a, sop, points=[(1, 1)], text='USB')
        self.move_on(usb, both, points=[[7, 7], [8, 8]])
        usb.put_marks([theirs, hvm.deleted(mine)])
        # what a hand has been at is not taken
        usb._conn().execute("INSERT INTO mark VALUES('bad', ?, ?, 0, 'arrow', 5, '{\"points\": 3}')", (a, sop))
        usb._conn().commit()
        usb.close()
        before = self.lib.marks_in
        res = self.lib.import_from(copy)
        self.assertEqual((res['entries'], self.lib.marks_in - before), (1, 3))
        self.assertEqual(ids(self.lib.marks_of(a)), sorted(ids([both, theirs])))
        self.assertEqual(next(m for m in self.lib.marks_of(a) if m['id'] == both['id'])['points'], [[7, 7], [8, 8]])
        self.assertEqual(self.lib.import_from(copy)['entries'], 0)
        # one of v4.8.1 has no such table
        db = sqlite3.connect(copy)
        db.executescript("DROP TABLE mark; DROP TABLE anon_mark;")
        db.close()
        self.lib.import_from(copy)
        self.assertEqual(len(self.lib.marks_of(a)), 2)
        old = Library(copy)                                     # opened, it gets one
        old.put_marks([theirs])
        self.assertEqual(old.marks_of(a), [theirs])
        old.close()

    def test_a_study_without_uids(self):
        folder = os.path.join(self.src, 'bare')
        write_study(folder, series=((1, 'S', 3),))
        paths = sorted(os.path.join(d, n) for d, _s, names in os.walk(folder) for n in names)
        for path in paths:
            ds = pydicom.dcmread(path)
            for name in ('StudyInstanceUID', 'SeriesInstanceUID', 'SOPInstanceUID'):
                del ds[name]
            ds.save_as(path)
        src = self.scan()
        uid = self.lib.studies()[0]['study_uid']
        self.assertTrue(uid.startswith('x2-'))
        self.assertFalse(self.lib.marks_by_content())
        m = mark(study=uid, image=hvm.content_id(paths[1]))
        self.lib.put_marks([m])
        self.assertTrue(self.lib.marks_by_content())
        col = self.collect([uid], src)
        copies = [p for p in self.files(self.lib.root_path(col)) if p.endswith('.dcm')]
        self.assertEqual(sum(hvm.content_id(os.path.join(self.lib.root_path(col), p)) == m['image']
                             for p in copies), 1)
        self.assertEqual(hvm.load(self.marks_file(col, uid))[1], [m])


class InCollections(Case):
    def test_they_go_with_the_folder_to_another_pc(self):
        a, b = self.study('a'), self.study('b', pid='2')
        src = self.scan()
        sop = self.sops('a')[1][0]
        m = mark('text', a, sop, points=[(5, 5)], text='결절', label=[4, 5])
        key = mark('key', a, sop, window=[40, 400])
        self.lib.put_marks([m, key])
        originals = self.snapshot(self.src)
        col = self.collect([a, b], src)
        self.assertEqual(os.listdir(os.path.join(self.lib.root_path(col), 'annotations')), [hvm.file_name(a)])

        moved = os.path.join(self.dir, 'other PC', 'HCC')
        shutil.copytree(self.lib.root_path(col), moved)
        other = self.library('other.db')
        there = other.adopt_collection(moved)[0]
        other.scan_root(there)
        other.sync_collection(there)
        self.assertEqual({x['id']: x for x in other.marks_on([sop])}, {m['id']: m, key['id']: key})
        self.assertGreater(other.marks_in, 0)
        self.assertEqual(originals, self.snapshot(self.src))         # nothing was written there

        # changed there, brought back
        self.move_on(other, m, text='결절 9 mm')
        new = mark(study=b, image=self.sops('b')[2][0])
        other.put_marks([new, hvm.deleted(key)])
        other.sync_collection(there)
        for name in os.listdir(os.path.join(moved, 'annotations')):
            shutil.copy(os.path.join(moved, 'annotations', name),
                        os.path.join(self.lib.root_path(col), 'annotations', name))
        self.lib.sync_collection(col)
        self.assertEqual([x['text'] for x in self.lib.marks_of(a)], ['결절 9 mm'])
        self.assertEqual(self.lib.marks_of(b), [new])

    def test_both_sides_changed(self):
        a = self.study('a')
        src = self.scan()
        sop = self.sops('a')[1][0]
        first, second = mark(study=a, image=sop), mark(study=a, image=sop)
        self.lib.put_marks([first, second])
        col = self.collect([a], src)
        path = self.marks_file(col, a)
        theirs = mark(study=a, image=sop)
        hvm.save(self.lib.root_path(col), a, [hvm.deleted(first), second, theirs])
        self.move_on(self.lib, second, points=[[9, 9], [1, 1]])
        self.lib.sync_collection(col)
        self.assertEqual(ids(self.lib.marks_of(a)), ids([second, theirs]))
        study, on_disk = hvm.load(path)
        self.assertEqual((study, on_disk), (a, self.lib.marks_of(a, with_deleted=True)))
        self.assertEqual(len(on_disk), 3)

    def test_files_are_written_and_read_only_when_something_changed(self):
        a, b = self.study('a'), self.study('b', pid='2')
        src = self.scan()
        m = mark(study=a, image=self.sops('a')[1][0])
        self.lib.put_marks([m])
        col = self.collect([a, b], src)
        self.assertEqual(os.listdir(os.path.join(self.lib.root_path(col), 'annotations')), [hvm.file_name(a)])
        with mock.patch.object(hvm, 'save', side_effect=AssertionError), \
                mock.patch.object(hvm, 'load', side_effect=AssertionError):
            self.lib.scan_root(col)
            self.assertTrue(self.lib.sync_collection(col))
        # marks that were made and deleted before there was a file leave none
        other = mark(study=b, image=self.sops('b')[1][0])
        self.lib.put_marks([other])
        self.lib.put_marks([hvm.deleted(other)])
        self.lib.sync_collection(col)
        self.assertEqual(len(os.listdir(os.path.join(self.lib.root_path(col), 'annotations'))), 1)
        # a file that is gone is written again
        os.remove(self.marks_file(col, a))
        self.lib.sync_collection(col)
        self.assertEqual(hvm.load(self.marks_file(col, a)), (a, [m]))
        with mock.patch.object(hvm, 'load', side_effect=AssertionError):       # and not read after that
            self.lib.sync_collection(col)

    def test_a_damaged_file_is_put_aside(self):
        a = self.study('a')
        src = self.scan()
        m = mark(study=a, image=self.sops('a')[1][0])
        self.lib.put_marks([m])
        col = self.collect([a], src)
        path = self.marks_file(col, a)
        with open(path, 'w') as f:
            f.write('{"format": ')
        self.lib.sync_collection(col)
        self.assertEqual(hvm.load(path), (a, [m]))
        aside, = [n for n in os.listdir(os.path.dirname(path)) if '.damaged-' in n]
        self.assertEqual(test_anon_collections.read(os.path.join(os.path.dirname(path), aside)), b'{"format": ')
        self.lib.scan_root(col)
        self.assertEqual(self.lib.studies()[0]['study_uid'], a)
        self.assertEqual(len(self.lib.studies()), 1)

    def test_someone_elses_files_are_left_alone(self):
        a = self.study('a')
        src = self.scan()
        col = self.collect([a], src)
        place = os.path.join(self.lib.root_path(col), 'annotations')
        os.makedirs(place)
        wrong = hvm.file_name('1.2.3')
        hvm.save(self.lib.root_path(col), '9.9', [mark(study='9.9')])
        os.rename(os.path.join(place, hvm.file_name('9.9')), os.path.join(place, wrong))   # named after another
        for name in ('notes.txt', 'copy of x.json'):
            with open(os.path.join(place, name), 'w') as f:
                f.write('mine')
        before = self.snapshot(place)
        self.lib.sync_collection(col)
        self.assertEqual(self.snapshot(place), before)
        self.assertEqual(self.lib.marks_of('9.9'), [])

    def test_taking_a_study_out(self):
        a, b = self.study('a'), self.study('b', pid='2')
        src = self.scan()
        m = mark(study=a, image=self.sops('a')[1][0])
        self.lib.put_marks([m, mark(study=b, image=self.sops('b')[1][0])])
        col = self.collect([a, b], src)
        gone = self.lib.trash_list(col, a)
        self.assertIn(self.marks_file(col, a), gone)
        self.assertEqual(len(gone), 2)
        for path in gone:
            (shutil.rmtree if os.path.isdir(path) else os.remove)(path)
        self.lib.forget_copy(col, a)
        self.lib.sync_collection(col)
        self.assertEqual(os.listdir(os.path.join(self.lib.root_path(col), 'annotations')), [hvm.file_name(b)])
        self.assertEqual(self.lib.marks_of(a), [m])             # they are on the original as well
        # and when it is put in again, they are with it
        self.add(col, [a], src)
        self.assertEqual(hvm.load(self.marks_file(col, a)), (a, [m]))

    def test_a_copy_deleted_by_hand(self):
        """Nothing in a collection is deleted but by way of the recycle bin."""
        a, b = self.study('a'), self.study('b', pid='2')
        src = self.scan()
        col = self.collect([a, b], src)
        theirs = mark(study=a, image=self.sops('a')[1][0])           # not known here yet
        hvm.save(self.lib.root_path(col), a, [theirs])
        shutil.rmtree(self.lib.trash_list(col, a)[0])
        self.lib.scan_root(col)
        before = self.snapshot(self.lib.root_path(col))
        for _ in range(2):
            self.lib.sync_collection(col)
            self.assertIn('annotations/' + hvm.file_name(a), before)
            self.assertEqual({k: v for k, v in self.snapshot(self.lib.root_path(col)).items()
                              if k.startswith('annotations/')},
                             {k: v for k, v in before.items() if k.startswith('annotations/')})
        # they are there when the study is put in again
        self.add(col, [a], src)
        self.assertEqual(self.lib.marks_of(a), [theirs])
        self.assertEqual(hvm.load(self.marks_file(col, a)), (a, [theirs]))

    def test_the_drive_is_away(self):
        a = self.study('a')
        src = self.scan()
        col = self.collect([a], src)
        folder = self.lib.root_path(col)
        os.rename(folder, folder + '-away')
        m = mark(study=a, image=self.sops('a')[1][0])
        self.lib.put_marks([m])
        self.assertFalse(self.lib.sync_collection(col))
        os.rename(folder + '-away', folder)
        self.lib.sync_collection(col)
        self.assertEqual(hvm.load(self.marks_file(col, a)), (a, [m]))

    def test_a_collection_that_can_only_be_read(self):
        folders = {self.study('a'): 'a', self.study('b', pid='2'): 'b'}
        first, second = sorted(folders, key=hvm.file_name)
        src = self.scan()
        col = self.collect(folders, src)
        folder = self.lib.root_path(col)

        def new(uid):
            return mark(study=uid, image=self.sops(folders[uid])[1][0])
        theirs, mine = [new(second), new(second)], new(first)
        hvm.save(folder, second, theirs[:1])
        with mock.patch.object(hvc, 'write_whole', side_effect=PermissionError):
            self.lib.put_marks([mine])                          # cannot be written there
            self.assertFalse(self.lib.sync_collection(col))
        self.assertEqual(self.lib.marks_of(second), theirs[:1])     # but others have drawn something
        self.assertEqual(self.lib.marks_in, 1)
        hvm.save(folder, second, theirs)
        with mock.patch.object(hvc, 'write_whole', side_effect=PermissionError):
            self.lib.set_comment(first, 'memo')                 # nor can this
            self.assertFalse(self.lib.sync_collection(col))
            self.assertEqual(self.lib.marks_of(second), theirs)
            with mock.patch.object(hvm, 'load', side_effect=AssertionError):    # nothing new there
                self.assertFalse(self.lib.sync_collection(col))
        # a damaged file that cannot be put aside is not written over
        with open(self.marks_file(col, first), 'w') as f:
            f.write('?')
        with mock.patch.object(os, 'replace', side_effect=PermissionError):
            self.assertFalse(self.lib.sync_collection(col))
        with open(self.marks_file(col, first)) as f:
            self.assertEqual(f.read(), '?')
        self.assertTrue(self.lib.sync_collection(col))
        self.assertEqual(hvm.load(self.marks_file(col, first)), (first, [mine]))
        self.assertEqual(hvm.load(self.marks_file(col, second)), (second, theirs))

    def test_a_version_of_the_future(self):
        a = self.study('a')
        src = self.scan()
        col = self.collect([a], src)
        sketch = {**mark('sketch', a, self.sops('a')[1][0]), 'layers': [1, 2]}
        hvm.save(self.lib.root_path(col), a, [sketch])
        self.lib.sync_collection(col)
        self.lib.put_marks([mark(study=a, image=self.sops('a')[1][0])])
        self.lib.sync_collection(col)
        self.assertIn(sketch, hvm.load(self.marks_file(col, a))[1])


class InDeidentifiedCopies(Case):
    def setUp(self):
        super().setUp()
        self.uid = self.study('a')
        self.sops_a = self.sops('a')
        self.src_id = self.scan()
        self.col = self.lib.create_anonymous('HCC', self.home, 'HCC')

    def copy(self, uids=None):
        return self.add(self.col, uids or [self.uid], self.src_id)

    def text(self):
        folder = self.lib.root_path(self.col)
        return '\n'.join(test_anon_collections.read(os.path.join(folder, p)).decode('utf-8')
                         for p in self.files(folder) if p.endswith('.json'))

    def test_they_go_along_without_a_trace_of_the_original(self):
        first, second = self.sops_a[1][:2]
        value = {'length': 12.5, 'unit': 'mm'}
        marks = [mark('measure', self.uid, first, points=[(1, 2), (3, 4)], value=value, label=[5, 6]),
                 mark('polygon', self.uid, second, points=SQUARE),
                 mark('text', self.uid, second, points=[(9, 9)], text='조영증강 병변'),
                 mark('key', self.uid, second, window=[60, 300]),
                 {**mark('arrow', self.uid, first), 'author': 'Dr. Kim'}]      # a key we do not know
        self.lib.put_marks(marks)
        res = self.copy()
        self.assertEqual((res['marks'], res['held_back']), (5, []))
        row, = self.rows(self.col)
        self.assertEqual(row['marks'], (4, 2, 1))
        new = self.lib.marks_of(row['study_uid'])
        copies = self.sops('', self.lib.root_path(self.col))
        self.assertEqual({(m['type'], m['image']) for m in new},
                         {('measure', copies[1][0]), ('arrow', copies[1][0]), ('polygon', copies[1][1]),
                          ('text', copies[1][1]), ('key', copies[1][1])})
        for m in new:
            old = next(o for o in marks if o['type'] == m['type'])
            own = ('points', 'text', 'value', 'label', 'window')
            self.assertEqual({k: v for k, v in m.items() if k in own}, {k: v for k, v in old.items() if k in own})
        text = self.text()
        self.assertIn('조영증강 병변', text)
        for secret in (self.uid, first, second, 'Dr. Kim', *ids(marks), 'HONG', '12345678'):
            self.assertNotIn(secret, text)
        self.assertEqual(self.lib.marks_of(self.uid), sorted(marks, key=lambda m: m['id']))

    def test_only_what_is_looked_at_goes_along(self):
        """Such marks are not made by the viewer: by hand, or by a later version."""
        sop, who = self.sops_a[1][0], 'HONG GILDONG 12345678'
        values = {'area': 1.0, 'area_unit': 'mm2', 'mean': 1.0, 'sd': 0.0, 'min': 1.0, 'max': 1.0}
        marks = [{**mark('arrow', self.uid, sop), 'text': who},
                 mark('measure', self.uid, sop, value={'length': 1.0, 'unit': 'mm', 'note': who}),
                 mark('roi', self.uid, sop, value={**values, 'unit': who}),
                 mark('polygon', self.uid, sop, points=SQUARE, text=who, value={**values, 'unit': 'HU', 'by': who}),
                 {**mark('key', self.uid, sop, window=[40, 400]), 'text': who},
                 mark('text', self.uid, sop, points=[(1, 1)], text='S7 HCC', note=who,
                      value={'unit': 'mm', 'length': who})]
        self.lib.put_marks(marks)
        self.assertEqual(self.lib.marks_of(self.uid), sorted(marks, key=lambda m: m['id']))    # (kept as they are)
        self.assertEqual(self.copy()['marks'], 6)
        text = self.text()
        self.assertIn('S7 HCC', text)
        for secret in who.split():
            self.assertNotIn(secret, text)
        uid = self.rows(self.col)[0]['study_uid']
        self.assertEqual({m['type']: m.get('value') for m in self.lib.marks_of(uid)},
                         {'arrow': None, 'key': None, 'text': None, 'roi': None,
                          'measure': {'length': 1.0, 'unit': 'mm'}, 'polygon': {**values, 'unit': 'HU'}})

    def test_marks_that_are_not_as_they_should_be_do_not_stop_a_copy(self):
        """Library.put_marks takes them as they are."""
        sop = self.sops_a[1][0]
        text = mark('text', self.uid, sop, points=[(1, 1)], text='S7')
        del text['text']
        self.lib.put_marks([text, mark('measure', self.uid, sop, value={}), mark('roi', self.uid, sop, value={'unit': 'HU'}),
                            mark('arrow', self.uid, sop, points=[(1, 1)]), mark('text', self.uid, sop, points=[(1, 1)], text='S8')])
        self.assertEqual(self.copy()['marks'], 3)
        uid = self.rows(self.col)[0]['study_uid']
        self.assertEqual(sorted((m['type'], m.get('text'), m.get('value')) for m in self.lib.marks_of(uid)),
                         [('measure', None, None), ('roi', None, None), ('text', 'S8', None)])

    def test_texts_that_tell_who_it_is_stay_behind(self):
        sop = self.sops_a[1][0]
        self.lib.put_marks([mark('text', self.uid, sop, points=[(1, 1)], text=t) for t in (
            'HONG GILDONG', '12345678 F/U', '2026-12-01', 'S7 HCC')] + [mark('key', self.uid, sop)])
        res = self.copy()
        self.assertEqual(res['marks'], 2)
        (plan, field, words), = res['held_back']
        self.assertEqual((field, plan['code']), ('annotation', 'HCC-001'))
        self.assertEqual(len(words), len(set(words)))
        self.assertTrue(any('12345678' in w for w in words))
        text = self.text()
        self.assertIn('S7 HCC', text)
        for secret in ('HONG', '12345678', '2026-12-01'):
            self.assertNotIn(secret, text)
        # told once
        self.assertEqual((self.copy()['marks'], self.copy()['held_back']), (0, []))

    def test_texts_stay_behind_when_the_originals_cannot_be_read(self):
        sop = self.sops_a[1][0]
        self.lib.put_marks([mark('text', self.uid, sop, points=[(1, 1)], text='S7 HCC'),
                            mark(study=self.uid, image=sop)])
        with mock.patch.object(hv_library.pydicom, 'dcmread', side_effect=OSError):
            plan = self.lib.copy_plan(self.col, self.uid, self.src_id)
            self.assertEqual(hv_library._look_for_identity(plan, {'x': 'S7 HCC'}), {'x': []})

    def test_each_goes_once(self):
        sop = self.sops_a[1][0]
        self.lib.put_marks([mark(study=self.uid, image=sop)])
        self.copy()
        uid = self.rows(self.col)[0]['study_uid']
        there, = self.lib.marks_of(uid)
        self.lib.put_marks([hvm.deleted(there)])                 # not wanted in the copy
        self.assertEqual(self.copy()['marks'], 0)
        self.assertEqual(self.lib.marks_of(uid), [])
        self.lib.put_marks([mark('key', self.uid, sop)])         # but what is new goes
        self.assertEqual(self.copy()['marks'], 1)
        self.assertEqual([m['type'] for m in self.lib.marks_of(uid)], ['key'])

    def test_not_those_of_images_that_were_left_out(self):
        capture = generate_uid()
        path = os.path.join(self.src, 'a', 'capture.dcm')
        write_file(path, study_uid=self.uid, series_uid=generate_uid(), sop_uid=capture, series_number=9,
                   patient_name='HONG^GILDONG', patient_id='12345678')
        ds = pydicom.dcmread(path)
        ds.BurnedInAnnotation = 'YES'
        ds.save_as(path)
        self.lib.scan_root(self.src_id)
        self.lib.put_marks([mark(study=self.uid, image=capture)])
        res = self.copy()
        self.assertEqual((sum(n for *_x, n in res['skipped']), res['marks']), (1, 0))
        self.assertNotIn(capture, self.text())
        # it may go in another time
        ds.BurnedInAnnotation = 'NO'
        ds.save_as(path)
        self.lib.scan_root(self.src_id)
        self.assertEqual(self.copy()['marks'], 1)

    def test_files_without_a_uid(self):
        folder = os.path.join(self.src, 'bare')
        write_study(folder, series=((1, 'S', 3),), patient_id='77')
        paths = sorted(os.path.join(d, n) for d, _s, names in os.walk(folder) for n in names)
        for path in paths:
            ds = pydicom.dcmread(path)
            for name in ('StudyInstanceUID', 'SeriesInstanceUID', 'SOPInstanceUID'):
                del ds[name]
            ds.save_as(path)
        self.lib.scan_root(self.src_id)
        uid, = {r['study_uid'] for r in self.rows(self.src_id)} - {self.uid}
        image = hvm.content_id(paths[1])
        self.lib.put_marks([mark('arrow', uid, image), mark('arrow', uid, 'x-' + '0' * 40)])
        length = {'length': 1.0, 'unit': 'mm'}
        self.lib.put_marks([mark('measure', uid, i, value=length) for i in (image, 'x-' + '1' * 40)])
        self.assertEqual([(w['number'], w['series'], w['modality'], w['image']) for _m, w in self.lib.measurements(uid)],
                         [(1, 'S', 'CT', 2), (None, '', '', None)])
        self.lib.put_marks([hvm.deleted(m) for m in self.lib.marks_of(uid) if m['type'] == 'measure'])
        self.assertEqual(self.copy([uid])['marks'], 1)
        row, = self.rows(self.col)
        copied, = self.lib.marks_of(row['study_uid'])
        self.assertEqual(copied['image'], self.sops('', self.lib.root_path(self.col))[1][1])
        self.assertNotIn(image, self.text())

    def test_what_went_is_known_to_a_library_that_is_brought_in(self):
        self.lib.put_marks([mark(study=self.uid, image=self.sops_a[1][0])])
        self.copy()
        copy = os.path.join(self.dir, 'x.db')
        self.lib.export_to(copy)
        other = self.library('other.db')
        other.import_from(copy)
        col = next(r['id'] for r in other.roots() if r['kind'] != 'folder')
        src = next(r['id'] for r in other.roots() if r['kind'] == 'folder')
        other.scan_root(col)
        uid = self.rows(col, other)[0]['study_uid']
        other.put_marks([hvm.deleted(m) for m in other.marks_of(uid)])
        self.assertEqual(self.add(col, [self.uid], src, other)['marks'], 0)
        self.assertEqual(other.marks_of(uid), [])


if __name__ == '__main__':
    unittest.main()
