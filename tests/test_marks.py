"""Annotations and key images outside the viewer: what is measured, the library,
collections, de-identified copies.  python -m unittest discover -s tests"""

import contextlib
import json
import math
import os
import random
import shutil
import sqlite3
import sys
import tempfile
import unittest
from collections import Counter
from unittest import mock

import numpy as np
import pydicom
from pydicom.uid import generate_uid

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import hv_anonymize as hva                                         # noqa: E402
import hv_collection as hvc                                        # noqa: E402
import hv_dicom as hd                                              # noqa: E402
import hv_library                                                  # noqa: E402
import hv_marks as hvm                                             # noqa: E402
from hv_library import Library                                     # noqa: E402
from make_dicom import change, in_one_image, region, write_file, write_study, write_us    # noqa: E402
import test_anon_collections                                       # noqa: E402
from test_anonymize import look_at                                 # noqa: E402
from test_library import as_version                                # noqa: E402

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


class WhatItLooksLike(unittest.TestCase):
    """What a mark says of the image that it is on: no other one that has the UIDs gets it."""
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix='hvlook-')
        self.addCleanup(shutil.rmtree, self.dir)
        self.path = os.path.join(self.dir, '1.dcm')

    def look(self, pixels=None, syntax=None, frame=0, **tags):
        """Of an image written with these"""
        write_file(self.path, study_uid='1.2', series_uid='1.2.3', sop_uid='1.2.3.4')
        ds = pydicom.dcmread(self.path)
        for tag, value in tags.items():
            setattr(ds, tag, value)
        if pixels is not None:
            ds.Rows, ds.Columns = pixels.shape[-2:]
            ds.PixelData = pixels.astype(np.uint16).tobytes()
        if syntax:
            ds.compress(syntax)
        ds.save_as(self.path)
        return hvm.looks_in(self.path, [frame]).get(frame)

    def test_it_is_the_same_in_years(self):
        """The libraries are full of it: what is worked out differently is on no image any more.  If
        this has to change, hv_marks._LOOK has to, too; then those of before are as if they said nothing."""
        r, c = np.mgrid[:40, :30]
        pixels = (r * 50 + c * c * 2 + 300) % 4096
        self.assertEqual(
            (self.look(pixels), self.look(pixels[:3, :5], PixelSpacing=None, RescaleSlope=0.5),
             self.look(np.stack([pixels, pixels // 2]), NumberOfFrames=2, frame=2)),
            ('1,db993c60258f1ed905ac649a,0.8:0.8:1:1:HU,40x30,-620.667,2641,3632,'
             'AAMLGCg7VnYUFx8sO09qiicqMj9PYn2dOz5GU2N2kbFOUVlndoqkxGJlbXqKnbjYdXiBjp2xzOuJjJShscTf/w==',
             '1,8dcb497175dcd72390f34ff8,-:-:1:1:HU,3x5,-874,-808,66,AAQPIz5hZHCDnsHF0eT/',
             '1,d22791d669e873892ed2bf23,0.8:0.8:1:1:HU,40x30,-822.333,808.5,1816,'
             'AAMLGCg7VnYUFx8sO09qiicqMj9PYn2dOz5GU2N2kbFOUVlndoqkxGJlbXqKnbjYdXiBjp2xzOuJjJShscTf/w=='))

    def test_which_are_of_one_image(self):
        rng = np.random.default_rng(1)
        pixels = np.clip(rng.normal(0, 30, (256, 256)).cumsum(0).cumsum(1) / 40 + 2000, 0, 4095)
        look, like = self.look(pixels), hvm.looks_like
        for name, tags, kinds in (
                ('the same', {}, (True, True)), ('who it is', dict(PatientName='X', PatientID='9', StudyDate='19990101'), (True, True)),
                ('a digit more', dict(PixelSpacing=[0.80001, 0.8]), (True, True)),
                ('the scale', dict(PixelSpacing=[0.5, 0.5]), (True, False)), ('no scale', dict(PixelSpacing=None), (True, False)),
                ('the values', dict(RescaleSlope=2), (False, False)), ('the unit', dict(Modality='MR'), (True, False))):
            with self.subTest(name):
                other = self.look(pixels, **tags)
                self.assertEqual((like(look, other, 'arrow'), like(look, other, 'roi')), kinds)
                self.assertEqual((like(other, look, 'arrow'), like(other, look, 'roi')), kinds)
        one = pixels.copy()
        one[7, 9] += 1
        self.assertFalse(like(look, self.look(one)))                    # one pixel, by one
        self.assertFalse(like(look, self.look(pixels[:, :-1])))
        self.assertTrue(like(look, self.look(pixels, pydicom.uid.RLELossless)))
        for other in (None, '', 'x', '2' + look[1:], look + ',x', look.rpartition(',')[0], 5):
            self.assertIsNone(like(look, other))
        self.assertIsNone(hvm.looks_in(os.path.join(self.dir, 'none.dcm'), [0]).get(0))

    def test_one_that_is_compressed_with_a_loss(self):
        """Each program that reads it gets slightly other values, and it is sent on in another way."""
        rng = np.random.default_rng(1)
        pixels = np.clip(rng.normal(0, 30, (256, 256)).cumsum(0).cumsum(1) / 40 + 2000, 0, 4095).astype(int)
        whole, lossy = self.look(pixels), dict(syntax=pydicom.uid.JPEG2000, j2k_cr=[20])
        write_file(self.path, study_uid='1.2', series_uid='1.2.3', sop_uid='1.2.3.4', size=256)
        ds = pydicom.dcmread(self.path)

        def look(pixels, ratio):
            ds.PixelData, ds.file_meta.TransferSyntaxUID = pixels.astype(np.uint16).tobytes(), pydicom.uid.ExplicitVRLittleEndian
            ds['PixelData'].VR = 'OW'
            ds.compress(lossy['syntax'], j2k_cr=[ratio])
            ds.save_as(self.path)
            return hvm.looks_in(self.path, [0])[0]
        a, b = look(pixels, 8), look(pixels, 20)
        self.assertNotEqual(a.split(',')[1], b.split(',')[1])
        for one, other in ((a, b), (a, whole), (whole, b)):
            self.assertTrue(hvm.looks_like(one, other, 'roi'))
        for name, other in (('negative', 4095 - pixels), ('moved', np.roll(pixels, 30, 0)), ('brighter', pixels + 60)):
            with self.subTest(name):
                self.assertFalse(hvm.looks_like(a, look(other, 8), 'roi'))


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
        self.assertEqual([(w['number'], w['series'], w['modality'], w['image'], w['patient']) for _m, w in got],
                         [(1, 'Axial', 'CT', 3, ('HONG GILDONG', '12345678')),
                          (2, 'HBP', 'CT', 2, ('HONG GILDONG', '12345678')), (None, '', '', None, (None, None))])

    LENGTH = {'length': 12.34, 'unit': 'mm'}

    def twins(self, folder, *whose, same_number=True):
        """Files that have the same UIDs, each in a folder of its own -> the UIDs of the study and
        the image, the paths"""
        study, series, sop, paths = generate_uid(), generate_uid(), generate_uid(), []
        for k, (pid, name) in enumerate(whose):
            paths.append(os.path.join(self.src, folder, str(k), '1.dcm'))
            write_file(paths[-1], study_uid=study, series_uid=series, sop_uid=sop, patient_id=pid, patient_name=name,
                       instance_number=1 if same_number else k + 1)
        return study, sop, paths

    def whose(self, study, m):
        """What the table of measurements has of the patient of one: (name, ID)"""
        return next(where['patient'] for other, where in self.lib.measurements(study) if other['id'] == m['id'])

    def measure(self, study, image):
        m = mark('measure', study, image, value=self.LENGTH)
        self.lib.put_marks([m])
        return m

    def test_whose_a_measurement_is_when_two_files_have_its_uid(self):
        """Only what both say: nothing tells on which of them it was made."""
        for n, (one, other, patient) in enumerate((
                (('7', 'A^B'), ('7', 'A^B'), ('A B', '7')), (('', ''), ('', ''), ('', '')),
                (('P1', 'A^B'), ('CODE', 'CODE'), (None, None)), (('P1', 'A^B'), ('', ''), (None, None)),
                (('P1', 'A^B'), ('', 'A^B'), ('A B', None)), (('P1', 'A^B'), ('P1', ''), (None, 'P1')),
                (('P1', 'A^B'), ('P1', 'CODE'), (None, 'P1')), (('P1', 'A^B'), ('000', 'ANONYMOUS'), (None, None)),
                (('7', 'KIM^MIN'), ('7', '김민'), (None, '7')), (('0', 'A^B'), ('00', 'A^B'), ('A B', None)))):
            for k, pair in enumerate(((one, other), (other, one))):
                with self.subTest(pair):
                    study, sop, paths = self.twins(f'{n}-{k}', *pair)
                    self.scan()
                    self.assertEqual(self.whose(study, self.measure(study, sop)), patient)
                    if one != other:                # what was drawn on one of them, with both there
                        for path, (pid, name) in zip(paths, pair):
                            m = self.measure(study, hvm.content_id(path))
                            self.assertEqual(self.whose(study, m), (name.replace('^', ' '), pid))

    def measure_on(self, path, study, sop):
        """As v4.13 does: it says what the image looks like."""
        m = mark('measure', study, sop, value=self.LENGTH, look=hvm.looks_in(path, [0])[0])
        self.lib.put_marks([m])
        return m

    def test_whose_a_measurement_is_when_it_says_what_it_is_on(self):
        who = ('P1', 'A^B'), ('CODE', 'CODE')
        for same_number in True, False:
            study, sop, paths = self.twins(f'{same_number}', *who, same_number=same_number)
            change(paths[1], PixelData=bytes(64 * 64 * 2))
            self.scan()
            on = [self.measure_on(path, study, sop) for path in paths]
            old = self.measure(study, sop)

            def places():
                return {m['id']: (where['image'], where['patient']) for m, where in self.lib.measurements(study)}
            number = (1, 1) if same_number else (1, 2)
            self.assertEqual(places(), {on[0]['id']: (number[0], ('A B', 'P1')), on[1]['id']: (number[1], ('CODE', 'CODE')),
                                        old['id']: (1 if same_number else None, (None, None))})
            # one that shows the same as the first, and is somebody else's
            third = os.path.join(self.src, f'{same_number}', '2', '1.dcm')
            os.makedirs(os.path.dirname(third))
            shutil.copy(paths[0], third)
            change(third, PatientName='A^B', PatientID='P3')
            self.scan()
            self.assertEqual((places()[on[0]['id']], places()[on[1]['id']]),
                             ((number[0], ('A B', None)), (number[1], ('CODE', 'CODE'))))
            # its file has gone: it is on none of the others
            os.remove(paths[1])
            self.assertEqual(places()[on[1]['id']], (number[1], ('CODE', 'CODE')))     # (what it said when it was there)
            self.scan()
            self.assertEqual(places()[on[1]['id']], (None, (None, None)))

    def test_whose_a_measurement_is_when_what_it_is_on_is_away(self):
        study, sop, paths = self.twins('t', ('P1', 'A^B'), ('P1', ''))
        change(paths[1], PixelData=bytes(64 * 64 * 2))
        self.scan()
        m = self.measure_on(paths[0], study, sop)
        self.assertEqual(self.whose(study, m), ('A B', 'P1'))
        away = shutil.move(self.src, self.src + '-away')
        self.lib.refresh_online()
        with mock.patch.object(hv_library.os, 'stat', side_effect=AssertionError), \
                mock.patch.object(hvm, 'looks_in', side_effect=AssertionError):
            self.assertEqual((self.whose(study, m), self.lib.looks_to_read([study])), ((None, 'P1'), {}))
        shutil.move(away, self.src)
        self.lib.refresh_online()
        self.assertEqual(self.whose(study, m), ('A B', 'P1'))

    def test_what_images_look_like_is_read_once(self):
        """And before the table is made, where it can be stopped."""
        study, sop, paths = self.twins('t', ('P1', 'A^B'), ('CODE', 'CODE'))
        change(paths[1], PixelData=bytes(64 * 64 * 2))
        self.scan()
        m = self.measure_on(paths[1], study, sop)
        self.measure(study, sop)
        self.assertEqual(self.lib.looks_to_read(["1.2"]), {})
        files, told = self.lib.looks_to_read([study]), []
        self.assertEqual({os.path.normcase(p): frames for p, frames in files.items()},
                         {os.path.normcase(os.path.realpath(p) if files.keys() & {os.path.realpath(p)} else p): [0] for p in paths})
        self.lib.read_looks(files, lambda: True, told.append)               # stopped
        self.assertEqual(self.lib.looks_to_read([study]), files)
        self.lib.read_looks(files, progress=told.append)
        self.assertEqual((self.lib.looks_to_read([study]), told), ({}, [1, 2, 1, 2]))
        with mock.patch.object(hvm, 'looks_in', side_effect=AssertionError):
            self.assertEqual(self.whose(study, m), ('CODE', 'CODE'))
        # the files change places
        one, two = (test_anon_collections.read(p) for p in paths)
        for path, data in zip(paths, (two, one)):
            with open(path, 'wb') as f:
                f.write(data)
        self.scan()
        self.assertEqual(len(self.lib.looks_to_read([study])), 2)
        self.assertEqual(self.whose(study, m), ('CODE', 'CODE'))

    def test_whose_a_measurement_is_when_they_are_in_two_registered_folders(self):
        """Whichever was registered first."""
        for n, order in enumerate(((0, 1), (1, 0))):
            study, sop, paths = self.twins(f'{n}', ('P1', 'A^B'), ('P1', ''))
            for k in order:
                self.lib.scan_root(self.lib.add_root(os.path.dirname(paths[k]))[0])
            self.assertEqual(self.whose(study, self.measure(study, sop)), (None, 'P1'))

    def test_whose_a_measurement_is_when_the_file_has_gone(self):
        study, sop, (_one, other) = self.twins('t', ('P1', 'A^B'), ('CODE', 'CODE'))
        self.scan()
        by_uid, by_content = (self.measure(study, image) for image in (sop, hvm.content_id(other)))

        def names():
            self.scan()
            return self.whose(study, by_uid), self.whose(study, by_content)
        self.assertEqual(names(), ((None, None), ('CODE', 'CODE')))
        away = shutil.move(other, os.path.join(self.dir, 'away.dcm'))
        self.assertEqual(names(), (('A B', 'P1'), (None, None)))
        shutil.move(away, other)
        self.assertEqual(names(), ((None, None), ('CODE', 'CODE')))

    def test_whose_a_measurement_is_when_the_folder_is_away(self):
        """What the index has; and no file is asked for: a dead network drive takes its time over each."""
        study, sop, (_one, other) = self.twins('t', ('P1', 'A^B'), ('P1', ''))
        self.scan()
        by_uid, by_content = (self.measure(study, image) for image in (sop, hvm.content_id(other)))
        away = shutil.move(self.src, self.src + '-away')
        self.lib.refresh_online()
        with mock.patch.object(hv_library.os, 'stat', side_effect=AssertionError), \
                mock.patch.object(hvm, 'content_id', side_effect=AssertionError):
            self.assertEqual((self.whose(study, by_uid), self.whose(study, by_content)), ((None, 'P1'), (None, None)))
        shutil.move(away, self.src)
        self.lib.refresh_online()
        self.assertEqual((self.whose(study, by_uid), self.whose(study, by_content)), ((None, 'P1'), ('', 'P1')))

    def test_whose_a_measurement_is_when_many_images_have_its_uid(self):
        """Which image it is on nobody knows; whose it is only if all of them are of one patient."""
        for whose, patient in (((('7', 'A^B'), ('7', 'A^B')), ('A B', '7')), ((('7', 'A^B'), ('8', 'A^B')), ('A B', None))):
            study, sop, _paths = self.twins(whose[1][0], *whose, same_number=False)
            self.scan()
            self.lib.put_marks([mark('measure', study, sop, value=self.LENGTH)])
            (_mark, place), = self.lib.measurements(study)
            self.assertEqual((place['patient'], place['image'], place['number']), (patient, None, None))

    def test_whose_a_measurement_is_when_its_file_has_no_uid(self):
        study, _sop, paths = self.twins('t', ('7', 'A^B'), ('7', 'A^B'))
        for n, path in enumerate(paths):
            ds = pydicom.dcmread(path)
            del ds.SOPInstanceUID
            ds.PixelData = bytes([n]) * len(ds.PixelData)
            ds.save_as(path)
        self.scan()
        self.lib.put_marks([mark('measure', study, hvm.content_id(paths[1]), value=self.LENGTH)])
        (_mark, place), = self.lib.measurements(study)
        self.assertEqual((place['patient'], place['image']), (('A B', '7'), 1))

    def test_whose_a_measurement_is_when_the_files_were_changed_after_the_scan(self):
        """What the index has of a path may be said of another file by now."""
        for same_stat in (False, True):
            study, sop, paths = self.twins(f't{same_stat}', ('P1', 'A^BC'), ('Q2', 'CODE'))
            for path in paths if same_stat else ():
                os.utime(path, ns=(5 * 10 ** 17,) * 2)
            self.assertEqual(*map(os.path.getsize, paths))
            self.scan()
            m = self.measure(study, hvm.content_id(paths[1]))
            self.assertEqual(self.whose(study, m), ('CODE', 'Q2'))
            folders, aside = [os.path.dirname(p) for p in paths], os.path.join(self.dir, 'aside')
            for a, b in ((folders[0], aside), (folders[1], folders[0]), (aside, folders[1])):
                os.rename(a, b)
            self.assertEqual(self.whose(study, m), (None, None))
        self.lib.close()
        os.remove(self.lib.db_path)
        self.lib = Library(self.lib.db_path)
        self.addCleanup(self.lib.close)
        self.scan()
        self.lib.put_marks([m])
        self.assertEqual(self.whose(study, m), ('CODE', 'Q2'))
        # one in the place of another
        study, sop, (path,) = self.twins('u', ('P1', 'A^B'))
        self.scan()
        m, there = self.measure(study, sop), os.stat(path)
        os.utime(path, ns=(5 * 10 ** 17,) * 2)                          # it says the same as before
        self.assertEqual(self.whose(study, m), ('A B', 'P1'))
        ds = pydicom.dcmread(path)
        ds.PatientID, ds.PatientName = 'CODE', 'CODE'
        ds.save_as(path)
        self.assertEqual(self.whose(study, m), (None, None))
        os.utime(path, ns=(there.st_atime_ns, there.st_mtime_ns))       # (many programs keep the time)
        self.assertEqual(self.whose(study, m), (None, None))
        self.scan()
        self.assertEqual(self.whose(study, m), ('CODE', 'CODE'))
        size, ds.PatientName = os.path.getsize(path), 'EDOC'            # as long as before, at another time
        ds.save_as(path)
        os.utime(path, ns=(6 * 10 ** 17,) * 2)
        self.assertEqual((os.path.getsize(path), self.whose(study, m)), (size, (None, None)))
        self.scan()
        self.assertEqual(self.whose(study, m), ('EDOC', 'CODE'))
        shutil.rmtree(os.path.dirname(path))                            # a drive that is not there
        self.assertEqual(self.whose(study, m), ('EDOC', 'CODE'))

    def test_whose_a_measurement_is_when_the_files_say_no_study(self):
        path = os.path.join(self.src, 'bare', '1.dcm')
        write_file(path, study_uid='', series_uid='', patient_id='7', patient_name='A^B')
        self.scan()
        study, = {r['study_uid'] for r in self.lib.studies()}
        m = self.measure(study, hvm.content_id(path))
        self.assertEqual(self.whose(study, m), ('A B', '7'))

    def test_whose_a_measurement_is_in_an_index_of_version_2(self):
        """It has the patient of one file of each series.  The others are looked at, and have to be
        those that it has."""
        study, series, sop = generate_uid(), generate_uid(), generate_uid()
        first, path = (os.path.join(self.src, 'old', name) for name in ('1.dcm', '2.dcm'))

        def write(path, study=study, series=series, sop=sop, number=2, pid='P1', name='A^B'):
            write_file(path, study_uid=study, series_uid=series, sop_uid=sop, instance_number=number, patient_id=pid,
                       patient_name=name)
        write(first, sop=generate_uid(), number=1)
        write(path)
        self.scan()
        m, of_first = (self.measure(study, str(pydicom.dcmread(p).SOPInstanceUID)) for p in (path, first))
        self.lib.close()
        as_version(2, self.lib.db_path)
        self.lib = Library(self.lib.db_path)
        self.addCleanup(self.lib.close)
        # the first is to be read again: until then nobody knows whether it is the one that was there
        self.assertEqual((self.whose(study, m), self.whose(study, of_first)), (('A B', 'P1'), (None, None)))
        self.scan()
        self.assertEqual((self.whose(study, m), self.whose(study, of_first)), (('A B', 'P1'),) * 2)
        known = dict(self.lib._conn().execute("SELECT f.instance_number, f.patient FROM file f JOIN series se "
                                              "ON se.id = f.series_id WHERE se.study_uid=?", (study,)))
        self.assertIsNone(known[2])
        self.assertIsNotNone(known[1])
        there = os.stat(path)
        with open(path, 'rb') as f:
            data = f.read()
        for change in (dict(study=generate_uid(), series=generate_uid()), dict(study=generate_uid()),
                       dict(series=generate_uid()), dict(study=''), dict(series=''), dict(sop=generate_uid()),
                       dict(number=3), None):
            for same_stat in (False, True):
                with self.subTest(change, same_stat=same_stat):
                    if change is None:                  # but it is of another patient
                        write(path, pid='B2', name='BETA')
                    else:
                        write(path, **{**dict(pid='B2', name='BETA'), **change})
                    if same_stat:                       # (as if it had been like that at the time of the scan)
                        now = os.stat(path)
                        with self.lib._conn() as conn:
                            conn.execute("UPDATE file SET size=?, mtime_ns=?, changed=NULL WHERE relpath='old/2.dcm'",
                                         (now.st_size, now.st_mtime_ns))
                    self.assertEqual(self.whose(study, m), ('BETA', 'B2') if same_stat and change is None else (None, None))
                    with self.lib._conn() as conn:
                        conn.execute("UPDATE file SET size=?, mtime_ns=?, changed=NULL WHERE relpath='old/2.dcm'",
                                     (there.st_size, there.st_mtime_ns))
        with open(path, 'wb') as f:
            f.write(data)
        os.utime(path, ns=(there.st_atime_ns, there.st_mtime_ns))
        self.assertEqual(self.whose(study, m), ('A B', 'P1'))
        os.remove(path)
        self.assertEqual(self.whose(study, m), (None, None))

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
            self.assertEqual(self.lib._look_for_identity(plan, {'x': 'S7 HCC'}, self.lib._identities), {'x': None})

    def names(self, folder, names):
        """Write these names into the files of a folder, in the order of their paths"""
        paths = [os.path.join(folder, p) for p in sorted(self.files(folder)) if p.endswith('.dcm')]
        for path, name in zip(paths, names, strict=True):
            ds = pydicom.dcmread(path)
            ds.PatientName = name
            ds.save_as(path)

    def said(self, col, source, words=('HONG GILDONG', 'S7 HCC'), on=range(5)):
        """Write texts on each image, or on some, and copy the study -> (the texts of the copy, the
        words found, _is_on)"""
        self.lib.put_marks([hvm.deleted(m) for m in self.lib.marks_of(self.uid)])
        images = [sop for sops in self.sops_a.values() for sop in sops]
        self.lib.put_marks([mark('text', self.uid, images[k], points=[(1, 1)], text=w) for k in on for w in words])
        res = self.add(col, [self.uid], source)
        new = self.lib.marks_of(self.rows(col)[0]['study_uid'])
        text = '\n'.join(test_anon_collections.read(os.path.join(d, n)).decode('utf-8') for d, _s, names
                         in os.walk(self.lib.root_path(col)) for n in names if n.endswith('.json'))
        self.assertEqual({w for w in words if w in text}, {m['text'] for m in new})
        return Counter(m['text'] for m in new), [w for *_x, words in res['held_back'] for w in words], res['unsure']

    def test_a_name_that_only_some_of_the_images_have(self):
        """HONG is written in one of the five, or in none of the folder that is copied."""
        for k in range(5):
            with self.subTest(k):
                self.names(os.path.join(self.src, 'a'), ['HONG^GILDONG' if n == k else '' for n in range(5)])
                self.lib.scan_root(self.src_id)
                col = self.lib.create_anonymous(f'C{k}', self.home, 'HCC')
                self.assertEqual(self.said(col, self.src_id), ({'S7 HCC': 5}, ['HONG GILDONG'], []))

    def test_a_name_that_only_another_folder_has(self):
        """A study that came twice, once without the name.  Whichever is copied."""
        there = self.twin()
        self.names(os.path.join(self.src, 'a'), [''] * 5)
        self.lib.scan_root(self.src_id)
        for source, name in ((self.src_id, 'A'), (self.register(there), 'B')):
            with self.subTest(name):
                col = self.lib.create_anonymous(name, self.home, name)
                self.assertEqual(self.said(col, source), ({'S7 HCC': 5}, ['HONG GILDONG'], []))

    def other_images(self):
        """More of the study in a folder of their own, with the name that the first one lacks"""
        there = os.path.join(self.dir, 'more')
        self.study('../more', study_uid=self.uid)
        self.names(os.path.join(self.src, 'a'), [''] * 5)
        self.lib.scan_root(self.src_id)
        return there, self.register(there)

    def test_a_name_in_a_folder_that_is_away(self):
        """The index knows it."""
        _there, rid = self.other_images()
        self.lib._online[rid] = False
        self.assertEqual(self.said(self.col, self.src_id), ({'S7 HCC': 5}, ['HONG GILDONG'], []))

    def test_a_name_that_the_index_does_not_know(self):
        """That of version 2 did not have the names of the files.  All of them are read, and as long
        as they cannot be read it is not known what to look for."""
        there, rid = self.other_images()
        self.names(there, ['', '', 'HONG^GILDONG', '', ''])
        self.lib.scan_root(rid)
        with contextlib.closing(sqlite3.connect(self.lib.db_path)) as db, db:
            db.execute("UPDATE file SET patient=NULL")
        self.assertEqual(self.said(self.col, self.src_id), ({'S7 HCC': 5}, ['HONG GILDONG'], []))
        self.lib._online[rid] = False
        self.lib.put_marks([hvm.deleted(m) for m in self.lib.marks_of(self.uid)])
        self.add(self.lib.create_anonymous('no texts', self.home, 'N'), [self.uid], self.src_id)
        self.assertEqual(self.lib.setting(f'unread:{self.uid}'), '')            # they were not needed
        col = self.lib.create_anonymous('away', self.home, 'away')
        for _ in range(2):
            self.assertEqual(self.said(col, self.src_id), ({}, [], []))
        self.lib._online[rid] = True                             # they have waited for this
        res = self.add(col, [self.uid], self.src_id)
        self.assertEqual((res['marks'], [w for *_x, w in res['held_back']]), (5, [['HONG GILDONG']]))
        with open(os.path.join(there, self.files(there)[2]), 'wb') as f:         # nobody will know
            f.write(b'\0' * 200)
        self.assertEqual(self.said(self.lib.create_anonymous('gone', self.home, 'G'), self.src_id), ({}, [], []))

    def test_a_name_that_cannot_be_read_for_a_moment(self):
        """The image that has it can be read again when it is copied, and could be before when the names
        for the headers were looked for."""
        self.names(os.path.join(self.src, 'a'), [''] * 4 + ['HONG^GILDONG'])
        self.lib.scan_root(self.src_id)
        path = os.path.join(self.src, 'a', sorted(self.files(os.path.join(self.src, 'a')))[-1])
        images = [sop for sops in self.sops_a.values() for sop in sops]
        self.lib.put_marks([mark('text', self.uid, images[0], points=[(1, 1)], text=w) for w in ('HONG GILDONG', 'S7')])
        for first in (1, 2):
            with self.subTest(first), self.away(path, first):
                res = self.add(self.col, [self.uid], self.src_id)
                self.assertEqual((res['new'], res['marks'], res['held_back'], [x[2:] for x in res['skipped']]),
                                 (0, 0, [], [(hva.R_UNREAD, 3), (hva.R_UNREAD, 2)]))
        res = self.add(self.col, [self.uid], self.src_id)
        self.assertEqual((res['new'], res['marks'], [w for *_x, w in res['held_back']]), (5, 1, [['HONG GILDONG']]))
        # the copies are there, and only the texts are looked at
        self.lib.put_marks([mark('text', self.uid, images[1], points=[(1, 1)], text=w) for w in ('GILDONG HONG', 'S8')])
        self.lib.put_marks([mark('arrow', self.uid, images[1])])
        with self.away(path):
            res = self.add(self.col, [self.uid], self.src_id)
            self.assertEqual((res['marks'], [w for *_x, w in res['held_back']]), (1, [[]]))
        res = self.add(self.col, [self.uid], self.src_id)
        self.assertEqual((res['marks'], [w for *_x, w in res['held_back']]), (1, [['GILDONG HONG']]))
        # one more image, but not now: nor is anything said about the texts
        write_file(os.path.join(self.src, 'a', 'more.dcm'), study_uid=self.uid, series_uid='1.2.3', patient_id='12345678')
        self.lib.scan_root(self.src_id)
        self.lib.put_marks([mark('text', self.uid, images[1], points=[(1, 1)], text='S9')])
        with self.away(path):
            res = self.add(self.col, [self.uid], self.src_id)
        self.assertEqual((res['marks'], res['held_back'], [x[2:] for x in res['skipped']]), (0, [], [(hva.R_UNREAD, 1)]))
        res = self.add(self.col, [self.uid], self.src_id)
        self.assertEqual((res['new'], res['marks'], res['held_back']), (1, 1, []))
        self.assertNotIn('HONG', self.text())

    def told(self, col):
        folder = self.lib.root_path(col)
        return b''.join(test_anon_collections.read(os.path.join(folder, p)) + p.encode() for p in self.files(folder))

    def test_a_name_in_a_file_that_is_off_the_list_by_now(self):
        """It could not be read, and then the folder was scanned without it.  The images that are left
        go in.  Nobody knows what else was in the file, so the texts wait until it is there again."""
        folder, aside = os.path.join(self.src, 'a'), os.path.join(self.dir, 'aside')
        for path in (os.path.join(folder, p) for p in self.files(folder)):
            change(path, SeriesDescription='T1 HONG')
        self.names(folder, [''] * 4 + ['HONG^GILDONG'])
        self.lib.scan_root(self.src_id)
        path, image = os.path.join(folder, sorted(self.files(folder))[-1]), self.sops_a[1][0]
        for case in ('new', 'there', 'changed', 'elsewhere'):
            with self.subTest(case), mock.patch.object(hv_library, '_READ_AGAIN', ()):
                self.lib.put_marks([hvm.deleted(m) for m in self.lib.marks_of(self.uid)])
                col = self.lib.create_anonymous(case, self.home, 'HCC')
                if case == 'there':
                    self.add(col, [self.uid], self.src_id)
                self.lib.put_marks([mark('text', self.uid, image, points=[(1, 1)], text=w) for w in ('HONG GILDONG', 'S7')])
                os.replace(path, aside)
                res = self.add(col, [self.uid], self.src_id)
                self.assertEqual((res['new'], sum(x[3] for x in res['skipped'])), (0, 0 if case == 'there' else 5))
                for _ in range(2):
                    self.lib.scan_root(self.src_id)
                    res = self.add(col, [self.uid], self.src_id)
                    self.assertEqual((res['marks'], [w for *_x, w in res['held_back']], res['skipped']), (0, [[]], []))
                    self.assertEqual(self.rows(col)[0]['n_images'], 5 if case == 'there' else 4)
                    self.assertNotIn(b'HONG', self.told(col))
                back = path
                if case == 'changed':           # another program was still writing it
                    change(aside, ImageComments='longer than it was')
                if case == 'elsewhere':
                    back = os.path.join(self.src, 'b', os.path.basename(path))
                    os.makedirs(os.path.dirname(back))
                os.replace(aside, back)
                self.lib.scan_root(self.src_id)
                res = self.add(col, [self.uid], self.src_id)
                self.assertEqual((res['marks'], [w for *_x, w in res['held_back']]), (1, [['HONG GILDONG']]))
                self.assertEqual(self.rows(col)[0]['n_images'], 5)
                told = self.told(col)
                self.assertEqual((b'HONG' in told, b'"S7"' in told), (False, True))
                self.assertEqual(self.lib.setting(f'unread:{self.uid}'), '')

    def test_a_name_in_a_file_whose_folder_is_off_the_list_by_now(self):
        """Its name goes with the folder, but not that there was a file."""
        there, rid = self.other_images()
        self.names(there, [''] * 4 + ['HONG^GILDONG'])
        self.lib.scan_root(rid)
        path = os.path.join(there, sorted(self.files(there))[-1])
        self.lib.put_marks([mark('text', self.uid, self.sops_a[1][0], points=[(1, 1)], text=w) for w in ('HONG GILDONG', 'S7')])
        with self.away(path):
            res = self.add(self.col, [self.uid], self.src_id)
        self.assertEqual((res['new'], res['held_back']), (0, []))
        noted = self.lib.setting(f'unread:{self.uid}')
        self.assertIn('HONG', noted)
        self.lib.remove_root(rid)
        noted = self.lib.setting(f'unread:{self.uid}')
        self.assertEqual((len(json.loads(noted)), 'HONG' in noted), (1, False))
        for _ in range(2):
            res = self.add(self.col, [self.uid], self.src_id)
            self.assertEqual((res['marks'], [w for *_x, w in res['held_back']]), (0, [[]]))
        self.assertNotIn(b'HONG', self.told(self.col))
        self.register(there)                                    # with another number
        res = self.add(self.col, [self.uid], self.src_id)
        self.assertEqual((res['marks'], [w for *_x, w in res['held_back']]), (1, [['HONG GILDONG']]))

    def test_a_file_that_was_there_again_for_a_moment_only(self):
        """It was back while another one could not be read, and nothing could go in.  Then it goes again."""
        folder, aside = os.path.join(self.src, 'a'), os.path.join(self.dir, 'aside')
        self.names(folder, [''] * 3 + ['HONG^GILDONG', 'KIM^CHULSOO'])
        self.lib.scan_root(self.src_id)
        first, other = (os.path.join(folder, p) for p in sorted(self.files(folder))[-2:])
        self.lib.put_marks([mark('text', self.uid, self.sops_a[1][0], points=[(1, 1)], text=w) for w in ('HONG GILDONG', 'S7')])
        for path in (first, other):
            with self.away(path):
                res = self.add(self.col, [self.uid], self.src_id)
            self.assertEqual((res['new'], res['marks'], {x[2] for x in res['skipped']}), (0, 0, {hva.R_UNREAD}))
        os.replace(first, aside)
        self.lib.scan_root(self.src_id)
        res = self.add(self.col, [self.uid], self.src_id)
        self.assertEqual((res['new'], res['marks'], [w for *_x, w in res['held_back']]), (4, 0, [[]]))
        self.assertNotIn(b'HONG', self.told(self.col))
        os.replace(aside, first)
        self.lib.scan_root(self.src_id)
        res = self.add(self.col, [self.uid], self.src_id)
        self.assertEqual((res['new'], res['marks'], [w for *_x, w in res['held_back']]), (1, 1, [['HONG GILDONG']]))
        self.assertNotIn(b'HONG', self.told(self.col))

    def test_a_name_in_a_file_that_another_image_has_replaced(self):
        folder = os.path.join(self.src, 'a')
        path = os.path.join(folder, sorted(self.files(folder))[-1])
        self.lib.put_marks([mark('text', self.uid, self.sops_a[1][0], points=[(1, 1)], text=w) for w in ('KIM YOUNGHEE', 'S7')])
        with self.away(path):
            self.add(self.col, [self.uid], self.src_id)
        change(path, SOPInstanceUID=generate_uid())
        self.lib.scan_root(self.src_id)
        res = self.add(self.col, [self.uid], self.src_id)
        self.assertEqual((res['new'], res['marks'], [w for *_x, w in res['held_back']]), (5, 0, [[]]))

    def test_nothing_is_noted_when_the_folder_goes_while_it_is_read(self):
        path = os.path.join(self.src, 'a', sorted(self.files(os.path.join(self.src, 'a')))[-1])
        plan, read = self.lib.copy_plan(self.col, self.uid, self.src_id), hv_library.read_identifiers

        def late(*args):
            self.lib.remove_root(self.src_id)
            return read(*args)
        os.remove(path)
        with mock.patch.object(hv_library, 'read_identifiers', late), mock.patch.object(hv_library, '_READ_AGAIN', ()):
            self.assertTrue(self.lib._identities(plan))
        self.assertEqual((plan['unread'], plan['typed'], self.lib.setting(f'unread:{self.uid}')), (True, None, ''))

    def test_a_name_that_only_the_folder_that_is_copied_has(self):
        """Its files are of another study by now.  What the index has of them is one spelling, and those
        in the other folder, which can be read, do not have the name."""
        there, _rid = self.other_images()
        self.names(there, [''] * 5)
        folder = os.path.join(self.src, 'a')
        self.names(folder, ['HONG^GILDONG=洪吉童=홍길동'] * 5)
        self.lib.scan_root(self.src_id)
        self.copy()
        self.lib.put_marks([mark('text', self.uid, self.sops_a[1][0], points=[(1, 1)], text=w) for w in ('HONG GILDONG', 'S7')])
        before = {p: test_anon_collections.read(os.path.join(folder, p)) for p in self.files(folder)}
        for p in before:
            change(os.path.join(folder, p), PatientName='OTHER', StudyInstanceUID=generate_uid())
        res = self.copy()
        self.assertEqual((res['marks'], [w for *_x, w in res['held_back']]), (0, [[]]))
        for p, data in before.items():
            with open(os.path.join(folder, p), 'wb') as f:
                f.write(data)
        res = self.copy()
        self.assertEqual((res['marks'], [w for *_x, w in res['held_back']]), (1, [['HONG GILDONG']]))
        self.assertNotIn('HONG', self.text())

    def test_a_name_that_an_image_has_got_since_the_names_were_looked_for(self):
        path = os.path.join(self.src, 'a', sorted(self.files(os.path.join(self.src, 'a')))[-1])
        self.lib.put_marks([mark('text', self.uid, self.sops_a[1][0], points=[(1, 1)], text=w)
                            for w in ('KIM YOUNGHEE', 'S7')])
        start = self.lib.start_anonymous
        with mock.patch.object(self.lib, 'start_anonymous', lambda *args: change(
                path, PatientName='KIM^YOUNGHEE') or start(*args)):
            res = self.add(self.col, [self.uid], self.src_id)
        self.assertEqual((res['new'], res['marks'], [w for *_x, w in res['held_back']]), (4, 0, [[]]))
        os.replace(path, path + '.x')                           # and has gone: nobody has read it
        self.lib.scan_root(self.src_id)
        res = self.add(self.col, [self.uid], self.src_id)
        self.assertEqual((res['new'], res['marks'], [w for *_x, w in res['held_back']]), (0, 0, [[]]))
        os.replace(path + '.x', path)
        self.lib.scan_root(self.src_id)
        res = self.add(self.col, [self.uid], self.src_id)
        self.assertEqual((res['new'], res['marks'], [w for *_x, w in res['held_back']]), (1, 1, [['KIM YOUNGHEE']]))

    def test_what_one_image_tells_about_the_patient(self):
        """Another spelling, a former name, a second number, a doctor: whichever image has it, and
        whichever the text is written on.  The index has one spelling of the name."""
        folder = os.path.join(self.src, 'a')
        name, those = in_one_image()
        those += [('PerformingPhysicianName', 'DELTA^DOCTOR', 'DELTA DOCTOR'),
                  ('InstitutionName', 'THETA MEDICAL CENTER', 'THETA MEDICAL CENTER')]
        self.names(folder, [name] * 5)
        paths = [os.path.join(folder, p) for p in sorted(self.files(folder))]
        for n, (tag, value, word) in enumerate(those):
            for k in (0, 1, 2, 4):
                with self.subTest(word, k=k):
                    before = test_anon_collections.read(paths[k])
                    change(paths[k], **{tag: value})
                    self.lib.scan_root(self.src_id)
                    for on in (0, 2, 4):
                        col = self.lib.create_anonymous(f'C{n}{k}{on}', self.home, 'HCC')
                        self.assertEqual(self.said(col, self.src_id, (word, 'S7 HCC'), (on,)),
                                         ({'S7 HCC': 1}, [word], []))
                    with open(paths[k], 'wb') as f:
                        f.write(before)

    def test_stopped_when_one_study_is_in(self):
        """That one has all, and the next one nothing yet."""
        two, sops = self.study('b', pid='2'), self.sops('b')
        self.lib.scan_root(self.src_id)
        self.lib.put_marks([mark('text', uid, sop, points=[(1, 1)], text=w) for w in ('HONG', 'S7 HCC')
                            for uid, sop in ((self.uid, self.sops_a[1][0]), (two, sops[1][0]))])
        done = []
        res = self.add(self.col, [self.uid, two], self.src_id, progress=lambda n, _of: done.append(n),
                       is_cancelled=lambda: bool(done and done[-1]))
        self.assertEqual((res['cancelled'], res['new'], res['marks'], [w for *_x, w in res['held_back']]),
                         (True, 5, 1, [['HONG']]))
        res = self.add(self.col, [self.uid, two], self.src_id)
        self.assertEqual((res['cancelled'], res['new'], res['marks'], [w for *_x, w in res['held_back']]),
                         (False, 5, 1, [['HONG']]))

    def test_stopped_while_it_looks_who_it_is(self):
        """The texts have not been looked at: they wait for the next time, with all of the study."""
        self.add(self.col, [self.uid], self.src_id)
        sop = self.sops_a[1][0]
        self.lib.put_marks([mark('text', self.uid, sop, points=[(1, 1)], text='HONG GILDONG'),
                            mark('text', self.uid, sop, points=[(1, 1)], text='S7 HCC'),
                            mark(study=self.uid, image=sop)])
        read = hv_library.read_identifiers
        for what, look in ((self.lib, self.lib._identities), (hv_library, read)):        # before, and in the last batch
            looks = []
            with mock.patch.object(what, look.__name__, lambda *args, look=look: looks.append(1) or look(*args)):
                res = self.add(self.col, [self.uid], self.src_id, is_cancelled=lambda: bool(looks))
            self.assertEqual((res['cancelled'], res['marks'], res['held_back']), (True, 0, []))
        res = self.add(self.col, [self.uid], self.src_id)
        self.assertEqual((res['cancelled'], res['marks'], [w for *_x, w in res['held_back']]),
                         (False, 2, [['HONG GILDONG']]))

    def test_a_name_that_is_nobody_s(self):
        self.names(os.path.join(self.src, 'a'), ['UNKNOWN'] * 5)
        self.lib.scan_root(self.src_id)
        self.assertEqual(self.said(self.col, self.src_id, ('primary unknown',)), ({'primary unknown': 5}, [], []))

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

    def twin(self, change=None, folder='twin', study='a', base=None):
        """Another folder with the files of a study, each changed by change(dataset) -> its path"""
        there = os.path.join(self.dir, folder)
        shutil.copytree(os.path.join(base or self.src, study), there)
        for path in self.files(there) if change else ():
            ds = pydicom.dcmread(os.path.join(there, path))
            change(ds)
            ds.save_as(os.path.join(there, path))
        return there

    def register(self, folder):
        rid = self.lib.add_root(folder)[0]
        self.lib.scan_root(rid)
        return rid

    def left(self, res):
        """What _carry_marks tells -> (how many went, [(number of the patient, how many are left)])"""
        return res['marks'], [(plan['code'], n) for plan, n in res['unsure']]

    @staticmethod
    def negative(ds):
        ds.PixelData = (4095 - ds.pixel_array).astype(np.uint16).tobytes()

    def some_marks(self, sop=None):
        sop = sop or self.sops_a[1][0]
        value = dict(area=1.0, area_unit='mm2', mean=2143.8, sd=0.0, min=2143.8, max=2143.8, unit='HU')
        marks = [mark('roi', self.uid, sop, value=value), mark('key', self.uid, sop),
                 mark('text', self.uid, sop, points=[(1, 1)], text='S7')]
        self.lib.put_marks(marks)
        return marks

    def test_not_when_another_file_with_the_uid_shows_something_else(self):
        """Which of the two they were drawn on is not known.  The new UID would hide that there were two."""
        other = self.register(self.twin(self.negative))
        elsewhere = mark(study=self.uid, image=self.sops_a[1][1])
        marks = self.some_marks()
        both = [(self.src_id, self.col, 'HCC-001'), (other, self.lib.create_anonymous('LIV', self.home, 'LIV'), 'LIV-001')]
        for source, col, number in both:
            with self.subTest(number):
                self.assertEqual(self.left(self.add(col, [self.uid], source)), (0, [(number, 3)]))
                uid = self.rows(col)[0]['study_uid']
                self.assertEqual(self.lib.marks_of(uid), [])
                self.assertEqual(self.left(self.add(col, [self.uid], source)), (0, []))         # told once
        self.assertEqual(self.lib.marks_of(self.uid), sorted(marks, key=lambda m: m['id']))    # still there
        # taking the other one off the list makes them no more certain
        self.lib.remove_root(other)
        self.assertEqual(self.left(self.copy()), (0, []))
        self.lib.put_marks([elsewhere])                         # but this one was drawn when there was only one
        self.assertEqual(self.left(self.copy()), (1, []))
        m, = self.lib.marks_of(self.rows(self.col)[0]['study_uid'])
        self.assertEqual(m['type'], 'arrow')

    def test_when_it_says_what_it_is_on(self):
        """Another file with the UIDs, which shows something else, is no obstacle.  And it has its own."""
        other = self.register(there := self.twin(self.negative))
        marks = {}
        for name, base in (('here', os.path.join(self.src, 'a')), ('there', there)):
            sop = self.sops_a[1][0]
            path = next(p for p in (os.path.join(base, x) for x in self.files(base)) if pydicom.dcmread(p).SOPInstanceUID == sop)
            look = hvm.looks_in(path, [0])[0]
            marks[name] = [{**m, 'id': m['id'][:-1] + name[0], 'look': look} for m in self.some_marks()]
            self.lib.put_marks([hvm.deleted(m) for m in self.lib.marks_of(self.uid) if 'look' not in m])
            self.lib.put_marks(marks[name])
        self.assertEqual(len(self.lib.marks_of(self.uid)), 6)
        for source, col, number, name in ((self.src_id, self.col, 'HCC-001', 'here'),
                                          (other, self.lib.create_anonymous('LIV', self.home, 'LIV'), 'LIV-001', 'there')):
            with self.subTest(number):
                for went in 3, 0:                       # those of the other one are not done with: it may come, too
                    self.assertEqual(self.left(self.add(col, [self.uid], source)), (went, [(number, 3)]))
                copied = self.lib.marks_of(self.rows(col)[0]['study_uid'])
                self.assertEqual(sorted(m['type'] for m in copied), ['key', 'roi', 'text'])
                self.assertFalse(any('look' in m for m in copied))      # a copy has UIDs that no other file has
        # where it is the only one now, and by another way of writing the same image
        self.lib.remove_root(other)
        self.assertEqual(self.left(self.copy()), (0, [('HCC-001', 3)]))

    def test_two_images_of_one_folder_that_have_one_uid(self):
        study, sop, paths = self.twins_in('pair')
        src = self.src_id
        self.lib.scan_root(src)
        for n, path in enumerate(paths):
            self.lib.put_marks([mark('text', study, sop, points=[(n, n)], text=f'S{n}', look=hvm.looks_in(path, [0])[0])])
        self.assertEqual(self.left(self.copy([study])), (2, []))
        uid = next(r['study_uid'] for r in self.rows(self.col))
        folder = self.lib.root_path(self.col)
        shown = {}
        for name in self.files(folder):
            if name.endswith('.dcm'):
                ds = pydicom.dcmread(os.path.join(folder, name))
                shown[ds.SOPInstanceUID] = bool(ds.pixel_array.any())
        self.assertEqual(sorted((shown[m['image']], m['text']) for m in self.lib.marks_of(uid)), [(False, 'S1'), (True, 'S0')])
        self.assertEqual(self.left(self.copy([study])), (0, []))

    def twins_in(self, folder):
        """Two images with one UID in one folder; the second is black."""
        study, series, sop = generate_uid(), generate_uid(), generate_uid()
        paths = [os.path.join(self.src, folder, f'{n}.dcm') for n in (1, 2)]
        for n, path in enumerate(paths, 1):
            write_file(path, study_uid=study, series_uid=series, sop_uid=sop, instance_number=n)
        change(paths[1], PixelData=bytes(64 * 64 * 2))
        return study, sop, paths

    def test_when_the_other_files_show_the_same(self):
        """A study that is sent twice is not the same to the last byte."""
        def sent_again(ds):
            ds.PatientName, ds.InstitutionName, ds.RetrieveAETitle = 'HONG^GIL DONG', 'Other Hospital', 'PACS2'
            ds.compress(pydicom.uid.RLELossless, generate_instance_uid=False)
        self.register(self.twin())
        self.register(self.twin(sent_again, 'again'))
        self.collect([self.uid], self.src_id, 'plain')
        self.some_marks()
        self.assertEqual(self.left(self.copy()), (3, []))

    def test_not_when_the_numbers_would_be_others(self):
        sop, other = self.sops_a[1][:2]
        for name, change, n in (('spacing', {'PixelSpacing': [0.5, 0.5]}, 1), ('rescale', {'RescaleSlope': 2}, 2),
                                ('size', {'Rows': 32}, 2)):
            with self.subTest(name):
                there = self.twin(lambda ds: [setattr(ds, k, v) for k, v in change.items()], name)
                rid = self.register(there)
                self.lib.put_marks([mark('measure', self.uid, sop), mark('key', self.uid, other)])
                col = self.lib.create_anonymous(name, self.home, 'X')
                self.assertEqual(self.left(self.add(col, [self.uid], self.src_id)), (2 - n, [('X-001', n)]))
                self.assertEqual(self.left(self.add(col, [self.uid], self.src_id)), (0, []))        # told once
                self.lib.remove_root(rid)
                self.lib.put_marks([hvm.deleted(m) for m in self.lib.marks_of(self.uid)])

    def test_when_the_other_file_can_not_be_looked_at_now(self):
        there = self.twin()
        rid = self.register(there)
        self.some_marks()
        self.lib._online[rid] = False
        with mock.patch.object(hv_library, '_read_dicom_header', wraps=hv_library._read_dicom_header) as looked:
            for _ in range(2):                                  # it is told each time
                self.assertEqual(self.left(self.copy()), (0, [('HCC-001', 3)]))
        self.assertEqual([c.args[0] for c in looked.call_args_list if c.args[0] and there in c.args[0]],
                         [])                                    # (each file on a dead network drive is waited for)
        self.lib._online[rid] = True
        for path in (os.path.join(there, p) for p in self.files(there)):        # gone, not scanned yet
            os.rename(path, path + '.x')
        self.assertEqual(self.left(self.copy()), (0, [('HCC-001', 3)]))
        for path in (os.path.join(there, p) for p in self.files(there)):
            with open(path[:-2], 'wb') as f:                                    # no image
                f.write(b'x' * 500)
        self.assertEqual(self.left(self.copy()), (0, [('HCC-001', 3)]))
        for path in (os.path.join(there, p) for p in self.files(there) if p.endswith('.x')):
            os.replace(path, path[:-2])
        self.assertEqual(self.left(self.copy()), (3, []))
        self.assertEqual(self.left(self.copy()), (0, []))

    def test_a_header_that_makes_no_sense_does_not_stop_the_copy(self):
        self.register(self.twin())
        self.some_marks()
        with mock.patch.object(hv_library, 'scale_between', side_effect=TypeError):
            res = self.copy()
        self.assertEqual((res['new'], res['error'], self.left(res)), (5, None, (1, [('HCC-001', 2)])))

    def test_not_when_the_copy_that_is_there_is_of_another_file(self):
        there = self.twin(self.negative)
        self.assertEqual(self.left(self.copy()), (0, []))                       # from the first folder
        self.lib.remove_root(self.src_id)
        other = self.register(there)
        self.some_marks()
        for _ in range(2):
            res = self.add(self.col, [self.uid], other)
            self.assertEqual((res['new'], self.left(res)), (0, (0, [('HCC-001', 3)])))
        self.assertEqual(self.lib.marks_of(self.rows(self.col)[0]['study_uid']), [])
        # a copy of that file gets them
        col = self.lib.create_anonymous('new', self.home, 'NEW')
        self.assertEqual(self.left(self.add(col, [self.uid], other)), (3, []))

    def test_only_the_frames_that_are_different(self):
        path = os.path.join(self.src, 'many', '1.dcm')
        uid, sop = generate_uid(), generate_uid()
        write_file(path, study_uid=uid, series_uid=generate_uid(), sop_uid=sop, size=16)
        ds = pydicom.dcmread(path)
        ds.NumberOfFrames, ds.PixelData = 3, np.arange(3 * 256, dtype=np.uint16).tobytes()
        ds.save_as(path)

        def second(ds):
            ds.PixelData = ds.PixelData[:512] + bytes(512) + ds.PixelData[1024:]

        def shorter(ds):
            ds.NumberOfFrames, ds.PixelData = 2, ds.PixelData[:1024]
        self.lib.scan_root(self.src_id)
        for change, n in ((second, 1), (shorter, 1)):
            rid = self.register(self.twin(change, change.__name__, 'many'))
            self.lib.put_marks([mark(study=uid, image=sop, frame=k) for k in (1, 2, 3)])
            col = self.lib.create_anonymous(change.__name__, self.home, 'X')
            self.assertEqual(self.left(self.add(col, [uid], self.src_id)), (3 - n, [('X-001', n)]))
            self.assertEqual({m['frame'] for m in self.lib.marks_of(self.rows(col)[0]['study_uid'])},
                             {1, 3} if change is second else {1, 2})
            self.lib.remove_root(rid)
            self.lib.put_marks([hvm.deleted(m) for m in self.lib.marks_of(uid)])

    def test_large_files_that_are_different_in_the_middle(self):
        """They have no UID of their own, and content_id is the same."""
        uid, series, sop = generate_uid(), generate_uid(), generate_uid()
        paths = [os.path.join(self.src, 'large', f'{k}.dcm') for k in (1, 2)]
        for path in paths:
            write_file(path, study_uid=uid, series_uid=series, sop_uid=sop, size=1100, instance_number=1)
        whole = test_anon_collections.read(paths[0])
        middle = len(whole) // 2
        with open(paths[1], 'wb') as f:
            f.write(whole[:middle] + bytes([whole[middle] ^ 1]) + whole[middle + 1:])
        for path, series in zip(paths, 'ab'):
            ds = pydicom.dcmread(path)
            del ds.SOPInstanceUID
            ds.save_as(path)
        image, = {hvm.content_id(p) for p in paths}
        self.lib.scan_root(self.src_id)
        self.lib.put_marks([mark(study=uid, image=image)])
        res = self.copy([uid])
        self.assertEqual((res['new'], self.left(res)), (2, (0, [('HCC-001', 1)])))
        os.remove(paths[1])
        self.lib.scan_root(self.src_id)
        self.lib.put_marks([mark(study=uid, image=image)])
        self.assertEqual(self.left(self.copy([uid])), (1, []))

    def test_on_ultrasound(self):
        """The copy is black around the image, and compressed in another way."""
        for k, (colour, frames, tags) in enumerate((
                ('RGB', 1, {}), ('MONOCHROME2', 3, {}), ('PALETTE COLOR', 1, {}),
                ('MONOCHROME2', 1, {'RescaleIntercept': 5, 'RescaleSlope': 2}))):
            with self.subTest(colour, frames=frames, **tags):
                uid, sop, name = generate_uid(), generate_uid(), f'us{k}'
                path = os.path.join(self.src, name, '1.dcm')
                write_us(path, study_uid=uid, sop_uid=sop, colour=colour, frames=frames, tags=tags,
                         regions=[region(20, 10, 139, 99)], patient_id=name)
                self.lib.scan_root(self.src_id)
                last = 0 if frames == 1 else frames
                self.lib.put_marks([mark('measure', uid, sop, last, points=[(30, 40), (50, 60)])])
                col = self.lib.create_anonymous(name, self.home, 'US')

                def add(source):
                    plan = self.lib.copy_plan(col, uid, source)
                    file, = plan['files']
                    about = test_anon_collections.hva._about_review(pydicom.dcmread(file['path']), file['path'])
                    plan['reviewed'] = {file['path']: look_at(about, file['path'])}
                    return self.left(self.lib.copy_into(col, [plan]))
                self.assertEqual(add(self.src_id), (1, []))
                # one of another picture does not get what is on this one
                there = self.twin(lambda ds: setattr(ds, 'PixelData', bytes([1]) * len(ds.PixelData)), 'x' + name, name)
                self.lib.put_marks([mark('key', uid, sop, last)])
                shutil.rmtree(os.path.dirname(path))
                self.lib.scan_root(self.src_id)
                self.assertEqual(add(self.register(there)), (0, [('US-001', 1)]))

    def test_which_pixels_are_the_same(self):
        hva, paths = test_anon_collections.hva, [os.path.join(self.dir, 'px', f'{k}.dcm') for k in range(3)]
        for path, colour in zip(paths, ((9, 0, 0), (9, 5, 0), (0, 0, 0))):
            write_us(path)
            ds = pydicom.dcmread(path)
            ds.PixelData = bytes(colour) * (len(ds.PixelData) // 3)
            ds.save_as(path)
        red, orange, black = ((p, hd._read_dicom_header(p)[1]) for p in paths)
        for a, b, is_copy, same in ((red, red, False, True), (orange, red, False, False), (orange, red, True, False),
                                    (red, black, False, False), (red, black, True, True), (black, red, True, False)):
            self.assertIs(hva.same_pixels(a, b, is_copy), same)
        with open(paths[2], 'wb'):
            pass
        self.assertIsNone(hva.same_pixels(red, black, True))

    def test_which_tables_are_the_same(self):
        """What is measured is what the Modality LUT says, not what is stored."""
        path, images = os.path.join(self.dir, 'px', 'lut.dcm'), []
        write_file(path, study_uid=generate_uid(), series_uid=generate_uid())
        for first, values in (None, None), (0, [3, 2, 1, 0]), (0, [3, 2, 1, 0]), (0, [3, 2, 1, 1]), (1, [3, 2, 1, 0]):
            ds = pydicom.dcmread(path)
            if values is not None:
                table = pydicom.Dataset()
                table.LUTDescriptor, table.LUTData = [4, first, 16], np.array(values, np.uint16).tobytes()
                ds.ModalityLUTSequence = [table]
                del ds.RescaleSlope, ds.RescaleIntercept
            name = os.path.join(self.dir, 'px', f'{len(images)}.dcm')
            ds.save_as(name)
            images.append((name, hd._read_dicom_header(name)[1]))
        self.assertEqual([hva.same_pixels(images[1], other) for other in images], [False, True, True, False, False])
        # a copy has the table of its original
        uid, sop = generate_uid(), generate_uid()
        path = os.path.join(self.src, 'lut', '1.dcm')
        write_file(path, study_uid=uid, series_uid=generate_uid(), sop_uid=sop)
        change(path, ModalityLUTSequence=pydicom.dcmread(images[1][0]).ModalityLUTSequence)
        self.lib.scan_root(self.src_id)
        self.lib.put_marks([mark(study=uid, image=sop)])
        self.assertEqual(self.left(self.copy([uid])), (1, []))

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
