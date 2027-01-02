"""Tests for hv_look, hv_movie, hv_pptx and what hv_dicom makes of unusual images.  No Qt.

    python -m unittest discover -s tests
"""

import os
import shutil
import struct
import sys
import tempfile
import unittest
import xml.etree.ElementTree as ET
import zipfile
import zlib
from pathlib import Path

import numpy as np
import pydicom
from pydicom.dataset import Dataset
from pydicom.sequence import Sequence
from pydicom.uid import generate_uid

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import hv_dicom as hvd                                                  # noqa: E402
import hv_look as look                                                  # noqa: E402
import hv_marks as hvm                                                  # noqa: E402
import hv_movie                                                         # noqa: E402
import hv_pptx                                                          # noqa: E402
from make_dicom import change, write_file, write_study                  # noqa: E402

AXIAL, SAGITTAL = [1, 0, 0, 0, 1, 0], [0, 1, 0, 0, 0, -1]


def header(**tags):
    ds = Dataset()
    for name, value in tags.items():
        setattr(ds, name, value)
    return ds


def unpacked(data):
    """LZW of a GIF -> bytes: the other way round from hv_movie, written from the format."""
    bits = ''.join(f'{b:08b}'[::-1] for b in data)
    out, at, size, table, before = bytearray(), 0, 9, {}, None
    while True:
        code = int(bits[at:at + size][::-1], 2)
        at += size
        if code == 256:
            size, table, before = 9, {i: bytes([i]) for i in range(256)}, None
            table[256] = table[257] = b''
            continue
        if code == 257:
            return bytes(out)
        text = table[code] if code in table else before + before[:1]
        out += text
        if before is not None and len(table) < 4096:
            table[len(table)] = before + text[:1]
            if len(table) == 1 << size and size < 12:
                size += 1
        before = text


class TurnTests(unittest.TestCase):
    def test_a_point_goes_where_its_pixel_goes(self):
        picture = np.arange(12).reshape(3, 4)
        for quarters in range(4):
            for mirror in False, True:
                turn = quarters, mirror
                seen = look.turned(picture, turn)
                for row in range(3):
                    for column in range(4):
                        down, across = look.to_screen(row + 0.5, column + 0.5, picture.shape, turn)
                        self.assertEqual(seen[int(down), int(across)], picture[row, column])
                        self.assertEqual(look.to_image(down, across, picture.shape, turn), (row + 0.5, column + 0.5))
                np.testing.assert_array_equal(look.turned(picture, look.rotated(turn)), np.rot90(seen, -1))
                np.testing.assert_array_equal(look.turned(picture, look.rotated(turn, 3)), np.rot90(seen))
                np.testing.assert_array_equal(look.turned(picture, look.mirrored(turn)), seen[:, ::-1])
                np.testing.assert_array_equal(look.turned(picture, look.mirrored(turn, True)), seen[::-1])

    def test_what_the_corner_says(self):
        says = look.turn_text
        self.assertEqual([says((n, False)) for n in range(4)], ['', 'rotated 90°', 'rotated 180°', 'rotated 270°'])
        self.assertEqual([says((n, True)) for n in range(4)], [
            'flipped L-R', 'flipped L-R, rotated 90°', 'flipped T-B', 'flipped L-R, rotated 270°'])

    def test_letters(self):
        axial, sagittal = header(ImageOrientationPatient=AXIAL), header(ImageOrientationPatient=SAGITTAL)
        self.assertEqual(look.directions(axial), ('R', 'A', 'L', 'P'))
        self.assertEqual(look.directions(sagittal), ('A', 'H', 'P', 'F'))
        self.assertEqual(look.directions(axial, (1, False)), ('P', 'R', 'A', 'L'))
        self.assertEqual(look.directions(axial, (0, True)), ('L', 'A', 'R', 'P'))
        self.assertEqual(look.directions(axial, look.mirrored(look.AS_IT_IS, True)), ('R', 'P', 'L', 'A'))
        tilted = header(ImageOrientationPatient=[1, 0, 0, 0, 0.87, -0.5])           # gantry of a CT
        self.assertEqual(look.directions(tilted), ('R', 'AH', 'L', 'PF'))
        # a radiograph says it in letters, and most of the others say nothing
        self.assertEqual(look.directions(header(PatientOrientation=['L', 'F'])), ('R', 'H', 'L', 'F'))
        for unknown in ({}, {'PatientOrientation': ''}, {'PatientOrientation': ['L', '']},
                        {'ImageOrientationPatient': [1, 0, 0]}, {'PatientOrientation': ['X', 'F']}):
            self.assertIsNone(look.directions(header(**unknown)), unknown)

    def test_a_letter_is_where_the_side_is(self):
        """The same answer as from the place of the pixels in the patient."""
        ds = header(ImageOrientationPatient=AXIAL, ImagePositionPatient=[-50, -50, 0], PixelSpacing=[1, 1],
                    Rows=100, Columns=100)
        plane = look.Plane(ds)
        for turn in ((0, False), (1, False), (3, True), (2, True)):
            left = plane.at(*look.to_image(50, 1, (100, 100), turn))
            right = plane.at(*look.to_image(50, 99, (100, 100), turn))
            way = left - right                                      # towards the left edge of the screen
            axis = int(np.argmax(np.abs(way)))
            self.assertEqual(look.directions(ds, turn)[0], ('RL', 'AP', 'FH')[axis][int(way[axis] > 0)])


class WindowTests(unittest.TestCase):
    def test_numbers(self):
        self.assertEqual(look.text_of(40, 400), ('40', '400'))
        self.assertEqual(look.text_of(1.2, 3.456), ('1.20', '3.46'))
        self.assertEqual(look.text_of(0.00114, 0.0023), ('0.00114', '0.00230'))
        self.assertEqual([look.value_text(v) for v in (-1000.0, 57.0, 0.001137, 1234.56)],
                         ['-1000', '57', '0.001137', '1235'])

    def test_a_drag_goes_by_what_there_is(self):
        self.assertEqual([look.drag_step(w, False) for w in (300, 2, 20000)], [1.0, 0.01, 10.0])
        self.assertEqual(look.drag_step(4000, True), 1.0)
        self.assertEqual([look.narrowest(w) for w in (400, 0.002)], [1.0, 1e-5])

    def test_to_another_image(self):
        self.assertEqual(look.carried_over((40, 400), (50, 350), (500, 1000), True), (40, 400))
        level, width = look.carried_over((150, 100), (100, 200), (1000, 800), False)
        self.assertEqual((level, width), (1200, 400))               # a quarter of a width up, half as wide

    def test_those_of_the_file(self):
        ds = header(WindowCenter=[40, 400, 40], WindowWidth=[400, 2000, 400],
                    WindowCenterWidthExplanation=['SOFT', 'BONE', 'AGAIN'])
        self.assertEqual(look.header_windows(ds), [('SOFT', 40, 400), ('BONE', 400, 2000)])
        self.assertEqual(look.header_windows(header(WindowCenter=40, WindowWidth=400)), [('', 40, 400)])
        self.assertEqual(look.header_windows(header(WindowCenter=40, WindowWidth=0)), [])
        self.assertEqual(look.header_windows(header()), [])


class PlaceTests(unittest.TestCase):
    def plane(self, position, orientation, **more):
        return look.Plane(header(**{**dict(ImagePositionPatient=position, ImageOrientationPatient=orientation,
                                           PixelSpacing=[1, 1], Rows=100, Columns=100), **more}))

    def test_there_and_back(self):
        plane = self.plane([-50, -40, 30], AXIAL, PixelSpacing=[0.5, 2], Rows=80, Columns=60)
        np.testing.assert_allclose(plane.at(0.5, 0.5), [-50, -40, 30])      # the centre of the first pixel
        np.testing.assert_allclose(plane.at(10.5, 20.5), [-10, -35, 30])
        np.testing.assert_allclose(plane.find(plane.at(7, 9)), (7, 9, 0), atol=1e-9)
        self.assertTrue(plane.holds(0, 60) and not plane.holds(0, 60.1) and not plane.holds(-0.1, 0))

    def test_where_they_cross(self):
        axial, sagittal = self.plane([-50, -50, 0], AXIAL), self.plane([0, -50, 50], SAGITTAL)
        (r0, c0), (r1, c1) = look.crossing(axial, sagittal)
        self.assertAlmostEqual(r0, 50.5)
        self.assertAlmostEqual(r1, 50.5)
        self.assertEqual({round(c0), round(c1)}, {0, 100})
        (r0, c0), (r1, c1) = look.crossing(sagittal, axial)
        self.assertEqual((round(c0, 3), round(c1, 3)), (50.5, 50.5))
        # not where the other one ends, and not on one that is parallel or too far away
        self.assertIsNone(look.crossing(axial, axial))
        self.assertIsNone(look.crossing(self.plane([-50, -50, 400], AXIAL), sagittal))
        small = self.plane([-50, 20, 0], AXIAL, Rows=10)
        ends = look.crossing(small, sagittal)
        self.assertAlmostEqual(abs(ends[0][1] - ends[1][1]), 10)

    def test_a_region_on_another_image(self):
        plane = self.plane([-50, -50, 0], AXIAL)
        same = lambda points, other, boxed=True: look.same_figure(points, plane, other, boxed)      # noqa: E731
        box = [(20.0, 30.0), (40.0, 70.0)]
        self.assertEqual(same(box, self.plane([-50, -50, 3], AXIAL)), box)
        np.testing.assert_allclose(same(box, self.plane([-50, -50, 3], AXIAL, PixelSpacing=[2, 0.5], Columns=200)),
                                   [(9.75 + .5, 59.75), (19.75 + .5, 139.75)], atol=0.3)
        self.assertEqual(same([(0.0, 0.0), (100.0, 100.0)], self.plane([-50, -50, 3], AXIAL)),
                         [(0, 0), (100, 100)])                      # the whole image
        # cut off at each side
        for at in [-50, -25], [-50, -115], [-15, -50], [-85, -50]:
            self.assertIsNone(same(box, self.plane([*at, 3], AXIAL)), at)
        # turned: by a quarter it is the same ellipse, by a few degrees another; the corners of an outline can be
        def turned(degrees):
            c, s = np.cos(np.radians(degrees)), np.sin(np.radians(degrees))
            return self.plane([-50 * c + 50 * s, -50 * s - 50 * c, 3], [c, s, 0, -s, c, 0])
        for degrees, whole in (0.5, True), (3, False), (45, False), (89.8, True), (180, True), (-90, True):
            self.assertEqual(same(box, turned(degrees)) is not None, whole, degrees)
            self.assertIsNotNone(same(box, turned(degrees), boxed=False), degrees)

    def test_an_ellipse_keeps_its_size(self):
        """However long and narrow, where the other image is turned a little or has other pixels."""
        plane = self.plane([-50, -50, 0], AXIAL)
        size = lambda points, spacing=(1, 1): [abs(b - a) * mm for a, b, mm in zip(*points, spacing)]    # noqa: E731
        kept = set()
        for degrees in 0, 0.1, 0.2, 0.5, 0.95, 89.8, 90, -0.95, 180:
            c, s = np.cos(np.radians(degrees)), np.sin(np.radians(degrees))
            across = 45 < degrees < 135
            for spacing in (1, 1), (0.5, 1), (1, 0.5):
                # (about the middle of the image, the centre of its first pixel being half of one away from the corner)
                along, down = np.array([c, s, 0]), np.array([-s, c, 0])
                other = look.Plane(header(
                    ImagePositionPatient=((-50 + spacing[1] / 2) * along + (-50 + spacing[0] / 2) * down - [.5, .5, 0]).tolist(),
                    ImageOrientationPatient=[*along.tolist(), *down.tolist()], PixelSpacing=list(spacing),
                    Rows=round(100 / spacing[0]), Columns=round(100 / spacing[1])))
                for high, wide in (4, 48), (6, 90), (24, 48), (40, 40):
                    points = [(50.0 - high / 2, 50.0 - wide / 2), (50.0 + high / 2, 50.0 + wide / 2)]
                    with self.subTest(degrees=degrees, spacing=spacing, high=high, wide=wide):
                        # Turned so far that the ends of a long one would be seen beside it: none.  (Which
                        # others have something else in them there: test_an_ellipse_is_measured_by_the_same_pixels.)
                        off = np.sin(np.radians(abs(degrees) % 90 if abs(degrees) % 90 < 45 else 90 - abs(degrees) % 90))
                        found = look.same_figure(points, plane, other, True)
                        if off * wide / 2 > 0.5 * max(spacing):
                            self.assertIsNone(found)
                        elif not degrees % 90:
                            self.assertIsNotNone(found)
                        if found is not None:
                            kept.add((degrees, high))
                            self.assertEqual([round(v, 6) for v in size(found, spacing)],
                                             size(points)[::-1] if across else size(points))
        self.assertLessEqual({(0.1, 4), (0.5, 24), (0.95, 40), (89.8, 24), (180, 6)}, kept)

    def test_a_narrow_ellipse_has_the_same_in_it(self):
        """A band of 900 in an image of 100, seen again with the image turned a little: where the ellipse
        goes there, it has the band in it and nothing else to speak of."""
        plane = self.plane([-50, -50, 0], AXIAL)
        rows, columns = np.mgrid[:100, :100] + 0.5
        seen = {}
        for degrees in 0.1, 0.2, 0.3, 0.5, 0.7, 0.9, 1.0, 1.1:
            c, s = np.cos(np.radians(degrees)), np.sin(np.radians(degrees))
            along, down = np.array([c, s, 0]), np.array([-s, c, 0])
            other = look.Plane(header(ImagePositionPatient=(-49.5 * along - 49.5 * down - [.5, .5, 0]).tolist(),
                                      ImageOrientationPatient=[*along.tolist(), *down.tolist()],
                                      PixelSpacing=[1, 1], Rows=100, Columns=100))
            for high in 1.0, 2.0, 3.94, 8.0, 20.0:
                points = [(50.0 - high / 2, 26.0), (50.0 + high / 2, 74.0)]
                if (found := look.same_figure(points, plane, other, True)) is None:
                    continue
                # (by a hundred places in every pixel, as far as they are in the ellipse)
                (r0, c0), (r1, c1) = found
                r, q = np.mgrid[r0:r1:200j, c0:c1:200j]
                within = ((r - 50) / (r1 - r0) * 2) ** 2 + ((q - 50) / (c1 - c0) * 2) ** 2 <= 1
                back = np.array([plane.find(other.at(a, b))[:2] for a, b in zip(r[within][::50], q[within][::50])])
                value = np.where((((back - 50) / [high / 2, 24]) ** 2).sum(1) <= 1, 900, 100)
                seen[degrees, high] = value.mean()
        self.assertGreater(len(seen), 8)
        self.assertNotIn((1.1, 3.94), seen)
        self.assertNotIn((0.9, 3.94), seen)
        self.assertGreater(min(seen.values()), 880)

    def test_an_ellipse_is_measured_by_the_same_pixels(self):
        """On an image with other pixels, or one that is turned a little: those whose middle is in the ellipse
        that was drawn, or there is none.  Of an ordinary one there is."""
        def image(degrees, spacing, n, off=(0, 0)):
            c, s = np.cos(np.radians(degrees)), np.sin(np.radians(degrees))
            along, down = np.array([c, s, 0]), np.array([-s, c, 0])
            first = -((n - 1) / 2 + off[1]) * spacing[1] * along - ((n - 1) / 2 + off[0]) * spacing[0] * down
            return look.Plane(header(ImagePositionPatient=first.tolist(), ImageOrientationPatient=[*along, *down],
                                     PixelSpacing=list(spacing), Rows=n, Columns=n))

        def pixels(points, shape):
            row, column, mask = hvm.inside('roi', hvm.rounded(points), shape)
            return {(row + r, column + c) for r, c in zip(*np.nonzero(mask))}

        def check(points, plane, other):
            """-> how many pixels it is measured by there, or None"""
            found = look.same_figure(points, plane, other, True)
            if found is None:
                return None
            used = pixels(found, other.shape)
            (r0, c0), (r1, c1) = points
            half = max(.5, (r1 - r0) / 2), max(.5, (c1 - c0) / 2)

            def far(r, c):                                  # 1 on the edge; (as far as a point says: .01 of a pixel)
                row, column, _mm = plane.find(other.at(r + .5, c + .5))
                return np.hypot((row - (r0 + r1) / 2) / half[0], (column - (c0 + c1) / 2) / half[1])
            edge = .01 * max(other.spacing) / min(half[0] * plane.spacing[0], half[1] * plane.spacing[1])
            around = {(r + a, c + b) for r, c in used for a in (-1, 0, 1) for b in (-1, 0, 1)}
            for more, most in (edge, .02), (1e-6, .1):
                wrong = sum(far(*at) > 1 + more if at in used else far(*at) < 1 - more for at in around
                            if 0 <= at[0] < other.shape[0] and 0 <= at[1] < other.shape[1])
                self.assertLessEqual(wrong, most * len(used))
            self.assertTrue(any(far(*at) <= 1 + 1e-6 for at in used))
            return len(used)
        plane = image(0, (1, 1), 64)
        thin = lambda high: [(32 - high, 7.03), (32 + high, 56.97)]                     # noqa: E731
        for degrees, spacing, off, high, want in (
                (0, (1, 1), 0, .6, 56), (90, (1, 1), 0, .6, 56), (0, (2, 1), .12, .6, None), (90, (1, 2), .12, .6, None),
                (.05, (1.5, 1), .1, .6, None), (90.05, (1, 1.5), .1, .6, None), (.065, (1, 1), 0, .6, None),
                (-.065, (1, 1), 0, .6, None), (.22, (1, 1), 0, 1.97, None), (0, (2, 1), 0, .6, None)):
            with self.subTest(degrees=degrees, spacing=spacing, high=high):
                there = image(degrees, spacing, 64, (off, 0) if degrees < 45 else (0, off))
                self.assertEqual(check(thin(high), plane, there), want)
        # The nearest rows are a hundredth of a mm beside it, which is less than a point that is rounded to a
        # hundredth of a pixel can be off in the long way of these, but not in the other; and it is not in them.
        for spacing in (1.22, 2.44), (1.21, 1.21):
            for degrees in 0, 90, 180:
                with self.subTest(spacing=spacing, degrees=degrees):
                    there = image(degrees, spacing[::-1] if degrees == 90 else spacing, 64)
                    self.assertIsNone(check(thin(.6), plane, there))
        # One that has the middle of two rows just in it: a little turned, and one end of each row is out of it.
        short = [(31.49, 28), (32.51, 36)]
        for degrees, points, want in (0, short, 4), (1, short, None), (91, short, None), (.05, thin(.51), None):
            with self.subTest(degrees=degrees, points=points):
                self.assertEqual(check(points, plane, image(degrees, (1, 1), 64)), want)
        random = np.random.default_rng(1)
        for (mm, n), (there, m) in (((.5, .5), 200), ((1.5, 1.5), 70)), (((1.5, 1.5), 70), ((.5, .5), 200)), (
                ((.7, .7), 150), ((2, 1.5), 60)):
            one = image(0, mm, n)
            for degrees in 0, .3:
                for size in (3, 3), (5, 5), (8, 6):
                    for _ in range(4):
                        half, middle = np.array(size) / mm, n / 2 + random.uniform(-9, 9, 2)
                        points = hvm.rounded([middle - half, middle + half])
                        with self.subTest(mm=mm, there=there, degrees=degrees, size=size):
                            self.assertIsNotNone(check(points, one, image(degrees, there, m, random.uniform(-.5, .5, 2))))

    def test_how_far_a_region_is_from_the_middle_of_a_slice(self):
        """An ellipse with both corners of its box in the slice, and its sides in the next ones."""
        plane = self.plane([-50, -50, 0], AXIAL)
        tilt = np.radians(0.9)
        # turned about the diagonal from the first corner of the box to the other
        axis = np.array([1, 1, 0]) / np.sqrt(2)
        turn = lambda v: (v * np.cos(tilt) + np.cross(axis, v) * np.sin(tilt)                            # noqa: E731
                          + axis * (axis @ v) * (1 - np.cos(tilt)))
        along, down = turn(np.array([1.0, 0, 0])), turn(np.array([0, 1.0, 0]))
        other = look.Plane(header(ImagePositionPatient=(-49.5 * along - 49.5 * down - [.5, .5, 0]).tolist(),
                                  ImageOrientationPatient=[*along.tolist(), *down.tolist()],
                                  PixelSpacing=[1, 1], Rows=100, Columns=100))
        self.assertTrue(look.are_parallel(plane, other))
        for r0, c0, r1, c1 in (20, 20, 80, 80), (80, 80, 20, 20), (20, 80, 80, 20), (40, 20, 60, 80), (10, 10, 30, 30):
            points = [(r0, c0), (r1, c1)]
            a = np.linspace(0, 2 * np.pi, 721)
            edge = zip((r0 + r1) / 2 + np.cos(a) * (r1 - r0) / 2, (c0 + c1) / 2 + np.sin(a) * (c1 - c0) / 2)
            far = max(abs(other.find(plane.at(r, c))[2]) for r, c in edge)
            self.assertAlmostEqual(look.farthest(points, plane, other, True), far, 4)
            box = [(r0, c0), (r0, c1), (r1, c1), (r1, c0)]
            self.assertAlmostEqual(look.farthest(box, plane, other, False),
                                   max(abs(other.find(plane.at(*p))[2]) for p in box), 9)
        both = [(20, 20), (80, 80)]
        self.assertLess(max(abs(other.find(plane.at(*p))[2]) for p in both), 0.02)
        self.assertGreater(look.farthest(both, plane, other, True), 0.45)

    def test_a_header_that_does_not_say(self):
        good = dict(ImagePositionPatient=[0, 0, 0], ImageOrientationPatient=AXIAL, PixelSpacing=[1, 1], Rows=9, Columns=9)
        self.assertIsNotNone(look.plane_of(header(**good)))
        for name, value in (('PixelSpacing', [0, 1]), ('ImageOrientationPatient', [1, 0, 0, 1, 0, 0]),
                            ('ImagePositionPatient', [0, 0]), ('Rows', 0)):
            self.assertIsNone(look.plane_of(header(**{**good, name: value})), name)

    def test_how_far_a_slice_reaches(self):
        self.assertEqual(look.reach([0, 3, 6, 9], 3.0), 2.0)
        self.assertEqual(look.reach([0, 10, 20], 3.0), 5.5)         # with gaps between them
        self.assertEqual(look.reach([4.0], None), 0.5)
        # where some are missing the others do not reach further
        for places in ([0, 3, 100], [100, 3, 0], [0, 3, 6, 100, 103], [0, 97, 100], [0, 100], [0, 100, 200]):
            self.assertEqual(look.reach(places, 3.0), 2.0, places)
        self.assertEqual(look.reach([0, 10, 20, 90, 100], 3.0), 5.5)
        self.assertEqual(look.reach([0, 12, 24], 10.0), 6.5)
        self.assertEqual(look.reach([0, 3, 100], None), 2.0)
        # slices that overlap; that are thinner than half a millimetre is long; twice at nearly one place
        self.assertEqual(look.reach([0, 2.5, 5, 7.5], 5.0), 3.0)
        self.assertLess(look.reach([0, 0.6, 1.2], 0.6), 0.6)
        self.assertAlmostEqual(look.reach([0, 0.02, 3, 3.01, 6], None), 2.0, delta=0.02)


class SideBySideTests(unittest.TestCase):
    def series(self, description, n=20, orientation=AXIAL, modality='MR', **more):
        return [(f'{description}{k}', header(**{**dict(
            Modality=modality, SeriesDescription=description, ImageOrientationPatient=orientation,
            ImagePositionPatient=[0, 0, 3 * k], PixelSpacing=[1, 1], Rows=64, Columns=64, SliceThickness=3,
            ImageType=['ORIGINAL', 'PRIMARY']), **more})) for k in range(n)]

    def test_what_goes_together(self):
        before = [self.series('localizer', 3), self.series('T2 TSE ax', EchoTime=100, RepetitionTime=4000),
                  self.series('T2 TSE sag', orientation=SAGITTAL, EchoTime=100, RepetitionTime=4000),
                  self.series('T1 VIBE dynamic', 60, EchoTime=1.5, RepetitionTime=4)]
        now = [self.series('t2_tse_sag', 24, orientation=SAGITTAL, EchoTime=105, RepetitionTime=4200),
               self.series('t1_vibe_dynamic', 60, EchoTime=1.4, RepetitionTime=4), self.series('Localizer', 3),
               self.series('t2_tse_tra', 24, EchoTime=105, RepetitionTime=4200), self.series('ADC', 24)]
        order = look.side_by_side(before, now)
        self.assertEqual(order[:4], [(2, 0), (3, 1), (1, 3), (0, 2)])
        self.assertEqual(order[4:], [(None, 4)])                    # nothing like it before

    def test_every_series_is_there_once(self):
        one = [self.series(x) for x in ('a', 'b', 'c')]
        for other in ([self.series('a', modality='CT')], [], [self.series('a')] * 5):
            order = look.side_by_side(one, other)
            for side, study in enumerate((one, other)):
                self.assertEqual(sorted(row[side] for row in order if row[side] is not None), list(range(len(study))))
            self.assertNotIn((None, None), order)

    def test_different_kinds_of_images(self):
        ct = [self.series('scout', 2, modality='CT'), self.series('CT portal', 90, modality='CT')]
        mr = [self.series('T2', 20), self.series('DWI', 60)]
        self.assertEqual(look.side_by_side(ct, mr), [(1, 1), (0, None), (None, 0)])      # the largest of each


class ImageTests(unittest.TestCase):
    """What of a file is shown."""

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='hvlook-')
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def file(self, name='a.dcm', **tags):
        path = os.path.join(self.tmp, name)
        write_file(path, study_uid=generate_uid(), series_uid=generate_uid(), size=32, modality='CR')
        if tags:
            change(path, **tags)
        return path

    def thumbnail(self, path):
        w, h, data = hvd._thumbnail(path)
        return np.frombuffer(data, np.uint8).reshape(h, w)

    def test_low_values_can_be_white(self):
        plain, inverse = self.file('a.dcm'), self.file('b.dcm', PhotometricInterpretation='MONOCHROME1')
        arr = hvd._read_pixel_array(inverse)
        np.testing.assert_array_equal(arr, hvd._read_pixel_array(plain))    # the values stay
        self.assertFalse(hvd.is_inverse(pydicom.dcmread(plain)))
        self.assertTrue(hvd.is_inverse(pydicom.dcmread(inverse)))
        np.testing.assert_array_equal(hvd.windowed(arr, 500, 1000, inverse=True), 255 - hvd.windowed(arr, 500, 1000))
        np.testing.assert_array_equal(self.thumbnail(inverse), 255 - self.thumbnail(plain))

    def test_small_values(self):
        arr = np.linspace(0, 0.003, 1000, dtype=np.float32).reshape(20, 50)
        level, width = hvd.auto_window(arr)
        self.assertLess(width, 0.003)
        self.assertGreater(len(np.unique(hvd.windowed(arr, level, width))), 200)
        flat = np.full((20, 20), 7.0)
        self.assertEqual(hvd.auto_window(flat), (7.0, 1.0))
        flat[0, 0] = 9                                              # hardly anything on a plain background
        self.assertEqual(hvd.auto_window(flat), (8.0, 2.0))

    def test_tables_in_a_radiograph(self):
        lut = Dataset()
        lut.LUTDescriptor = [256, 0, 16]
        lut.add_new('LUTData', 'US', [3 * i + 100 for i in range(256)])
        lut.ModalityLUTType = 'OD'
        path = self.file()
        ds = pydicom.dcmread(path)
        del ds.RescaleSlope, ds.RescaleIntercept
        ds.PixelData = (ds.pixel_array % 256).astype(np.uint16).tobytes()
        stored = ds.pixel_array.astype(int)
        ds.ModalityLUTSequence = Sequence([lut])
        ds.save_as(path)
        np.testing.assert_array_equal(hvd._read_pixel_array(path), 3 * stored + 100)
        # the one for the screen
        voi = Dataset()
        voi.LUTDescriptor = [1000, 0, 8]
        voi.LUTData = (np.sqrt(np.arange(1000) / 999) * 255).astype(np.uint16).tobytes()       # (as OW)
        ds.VOILUTSequence = Sequence([voi])
        for packed in False, True:                                  # one to a word, or two
            if packed:
                voi.LUTData = np.frombuffer(voi.LUTData, np.uint16).astype(np.uint8).tobytes()
            ds.save_as(path)
            header = pydicom.dcmread(path)
            self.assertEqual(hvd.header_window(header), (500.0, 1000.0))
            shown = hvd.windowed(np.array([[0.0, 250.0, 999.0, 5000.0]]), 500, 1000, hvd.own_curve(header))
            self.assertEqual(shown.tolist()[0][0::2], [0, 255])
            self.assertAlmostEqual(int(shown[0, 1]), 127, delta=2)  # (along a line it would be 64)
            self.assertEqual(shown[0, 3], 255)
        voi.LUTData = voi.LUTData[:400]                             # cut short: along a line
        ds.save_as(path)
        self.assertIsNone(hvd.own_curve(pydicom.dcmread(path)))

    def test_curve_by_a_formula(self):
        ds = header(WindowCenter=100, WindowWidth=50, VOILUTFunction='SIGMOID')
        self.assertEqual(hvd.own_curve(ds), 'SIGMOID')
        shown = hvd.windowed(np.array([[-1e6, 100.0, 1e6]]), 100, 50, 'SIGMOID')[0]
        self.assertEqual((shown[0], shown[2]), (0, 255))
        self.assertAlmostEqual(int(shown[1]), 127, delta=1)
        self.assertIsNone(hvd.own_curve(header(WindowCenter=100, WindowWidth=50, VOILUTFunction='LINEAR')))

    def test_pixels_that_are_not_square(self):
        self.assertEqual(hvd.pixel_shape(header(PixelSpacing=[2.0, 0.5])), (4.0, 1.0))
        self.assertEqual(hvd.pixel_shape(header(PixelAspectRatio=[1, 2])), (1.0, 2.0))
        for square in ({}, {'PixelSpacing': [0.683594, 0.68359]}, {'PixelSpacing': [0, 1]}, {'PixelSpacing': [1, 900]}):
            self.assertEqual(hvd.pixel_shape(header(**square)), (1.0, 1.0), square)
        self.assertEqual(self.thumbnail(self.file(PixelSpacing=[1.6, 0.8])).shape, (64, 32))

    def test_one_damaged_header_does_not_keep_the_others_out(self):
        good = self.file('good.dcm')
        data = bytearray(Path(good).read_bytes())
        at = data.index(b'\x08\x00\x80\x00LO')                      # the name of the hospital
        data[at + 4:at + 6] = b'Q~'                                 # a kind of value that there is not
        bad = os.path.join(self.tmp, 'bad.dcm')
        Path(bad).write_bytes(data)
        with self.assertRaises(Exception):
            pydicom.dcmread(bad).InstitutionName                    # what it used to end with, anywhere
        path, ds = hvd._read_dicom_header(bad)
        self.assertNotIn('InstitutionName', ds)
        self.assertEqual(str(ds.PatientName), 'TEST^PATIENT')
        self.assertIsNotNone(hvd._read_pixel_array(bad))

    def test_files_that_should_have_been_images(self):
        good = self.file('good')
        cut = os.path.join(self.tmp, 'cut')
        Path(cut).write_bytes(Path(good).read_bytes()[:200])
        text, empty, gone = (os.path.join(self.tmp, n) for n in ('notes', 'empty.dcm', 'gone.dcm'))
        Path(text).write_text('hello ' * 100)
        Path(empty).write_bytes(b'')
        directory = self.file('DIR', SOPClassUID='1.2.840.10008.1.3.10')
        ds = pydicom.dcmread(directory)
        ds.file_meta.MediaStorageSOPClassUID = '1.2.840.10008.1.3.10'
        ds.save_as(directory)
        self.assertEqual({os.path.basename(p): hvd.is_lost(p) for p in (cut, text, empty, gone, directory)},
                         {'cut': True, 'notes': False, 'empty.dcm': True, 'gone.dcm': True, 'DIR': False})

    def test_a_folder_with_dcm_does_not_hide_the_others(self):
        write_study(os.path.join(self.tmp, 'one'), series=((1, 'A', 2),))
        write_study(os.path.join(self.tmp, 'two'), series=((1, 'B', 3),), ext='')
        for name in ('readme.txt', 'thumbs.db', 'readme'):          # beside .dcm files
            Path(self.tmp, 'one', 'S001', name).write_text('x')
        found = hvd._collect_dicom_candidates(Path(self.tmp))
        self.assertEqual([len([p for p in found if part in p.parts]) for part in ('one', 'two')], [3, 3])
        self.assertEqual([p.name for p in found if not hvd._read_dicom_header(p)], ['readme'])     # (it is looked at)


class MeasureTests(unittest.TestCase):
    def test_angle(self):
        right = [[10.0, 50.0], [50.0, 50.0], [50.0, 90.0]]
        self.assertAlmostEqual(hvm.angle(right, (1, 1))['angle'], 90)
        self.assertAlmostEqual(hvm.angle([[0, 0], [0, 10], [10, 0]], (1, 1))['angle'], 45)
        # as it is in the patient, not in pixels: they are twice as high as they are wide
        self.assertAlmostEqual(hvm.angle([[0, 0], [0, 10], [10, 0]], (2, 1))['angle'], 63.43, places=1)
        self.assertIsNone(hvm.angle([[5, 5], [5, 5], [9, 9]], (1, 1)))

    def test_values_as_they_are_read(self):
        """1137 in units of 10⁻⁶ mm²/s, or the same in mm²/s: as many digits that count."""
        def text(k):
            arr = np.full((20, 20), 1137.0 * k)
            arr[8:12, 8:12] = 1240 * k
            return ' '.join(hvm.lines({'type': 'roi', 'points': [[2, 2], [18, 18]],
                                       'value': hvm.region('roi', [[2, 2], [18, 18]], arr, (1, 1), 'SI')}))
        self.assertIn('Mean 1144.9', text(1.0))
        self.assertIn('Mean 0.001145', text(1e-6))


class FileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='hvmovie-')
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)

    def frames(self, n=5, w=48, h=32):
        ramp = np.tile(np.linspace(0, 255, w).astype(np.uint8), (h, 1))
        out = []
        for k in range(n):
            frame = np.repeat(ramp[:, :, None], 3, 2).copy()
            frame[4:10, 4 + k:10 + k] = (255, 255, 0)
            out.append(frame)
        return out

    def test_gif(self):
        path, frames = os.path.join(self.tmp, '영상.gif'), self.frames()
        with hv_movie.open_movie(path, (48, 32), 12) as movie:
            self.assertFalse(os.path.exists(path))                  # not before it is whole
            for frame in frames:
                movie.add(frame)
        data = Path(path).read_bytes()
        self.assertEqual((data[:6], struct.unpack('<HH', data[6:10])), (b'GIF89a', (48, 32)))
        palette = np.frombuffer(data[13:13 + 768], np.uint8).reshape(256, 3)
        at, times, seen = 13 + 768 + 19, [], []
        while data[at:at + 1] != b';':
            self.assertEqual(data[at:at + 3], b'\x21\xF9\x04')
            times.append(struct.unpack('<H', data[at + 4:at + 6])[0])
            at += 8 + 10 + 1                                        # its place, and how wide a code is
            packed = b''
            while data[at]:
                packed += data[at + 1:at + 1 + data[at]]
                at += 1 + data[at]
            at += 1
            seen.append(palette[np.frombuffer(unpacked(packed), np.uint8)].reshape(32, 48, 3))
        self.assertEqual(at, len(data) - 1)
        self.assertEqual(len(seen), 5)
        self.assertEqual(sum(times), round(100 * 5 / 12))           # as long as it should be
        for frame, got in zip(frames, seen):
            self.assertLessEqual(np.abs(got.astype(int) - frame).max(), 1)
        self.assertEqual(os.listdir(self.tmp), ['영상.gif'])

    def test_colours_of_a_gif(self):
        """There are 125 of them: the others are made of dots."""
        colours = (220, 40, 20), (255, 145, 0), (0, 255, 170), (0, 160, 255), (120, 20, 90), (255, 255, 0)
        frame = np.concatenate([np.full((40, 40, 3), colour, np.uint8) for colour in colours])
        got = hv_movie._PALETTE[np.frombuffer(unpacked(hv_movie.gif_frame(frame)), np.uint8)].reshape(-1, 40, 40, 3)
        for colour, patch in zip(colours, got):
            self.assertLess(np.abs(patch.mean((0, 1)) - colour).max(), 4, colour)
        self.assertTrue((got[-1] == colours[-1]).all())             # one of the 125

    def test_gif_of_noise(self):
        """The table of the codes gets full, several times."""
        noise = np.repeat(np.random.default_rng(1).integers(0, 256, (200, 260, 1), np.uint8), 3, 2)
        packed = hv_movie.gif_frame(noise)
        self.assertEqual(len(unpacked(packed)), 200 * 260)
        grey = hv_movie._PALETTE[np.frombuffer(unpacked(packed), np.uint8)].reshape(200, 260, 3)
        self.assertLessEqual(np.abs(grey.astype(int) - noise).max(), 1)

    def test_nothing_is_left_of_half_a_movie(self):
        path = os.path.join(self.tmp, 'a.gif')
        Path(path).write_bytes(b'before')
        with self.assertRaises(RuntimeError):
            with hv_movie.open_movie(path, (48, 32), 12) as movie:
                movie.add(self.frames(1)[0])
                raise RuntimeError
        self.assertEqual(Path(path).read_bytes(), b'before')        # what was there stays
        self.assertEqual(os.listdir(self.tmp), ['a.gif'])
        with self.assertRaises(OSError):
            with hv_movie.open_movie(os.path.join(self.tmp, 'no', 'a.gif'), (48, 32), 12):
                pass

    def test_sizes(self):
        self.assertEqual(hv_movie.frame_size(640, 480, 1280), (640, 480))
        self.assertEqual(hv_movie.frame_size(2001, 1001, 1280), (1280, 640))
        self.assertEqual(hv_movie.frame_size(333, 777, 1920), (332, 776))

    def test_colours_for_the_encoder(self):
        frame = np.zeros((4, 4, 3), np.uint8)
        frame[:2], frame[2:] = 255, (255, 0, 0)
        for hd, red in (False, (81, 90, 240)), (True, (63, 102, 240)):
            out = hv_movie.nv12(frame, hd)
            self.assertEqual(out.shape, (6, 4))
            self.assertEqual(out[0].tolist(), [235] * 4)
            self.assertEqual(out[4].tolist(), [128] * 4)            # white has no colour
            for got, want in zip((out[2, 0], out[5, 0], out[5, 1]), red):
                self.assertAlmostEqual(int(got), want, delta=1)

    @unittest.skipUnless(sys.platform == 'win32', "the encoder is part of Windows")
    def test_mp4(self):
        path, frames = os.path.join(self.tmp, '영상.mp4'), self.frames(20, 320, 200)
        try:
            with hv_movie.open_movie(path, (320, 200), 10) as movie:
                for frame in frames:
                    movie.add(frame)
        except hv_movie.CannotWrite as exc:
            self.skipTest(str(exc))
        data = Path(path).read_bytes()
        self.assertEqual(data[4:8], b'ftyp')
        at = data.index(b'mvhd') + 4                                # how long it is
        scale, length = struct.unpack('>LL', data[at + 12:at + 20]) if data[at] == 0 else (
            struct.unpack('>L', data[at + 20:at + 24]) + struct.unpack('>Q', data[at + 24:at + 32]))
        self.assertAlmostEqual(length / scale, 2.0, delta=0.11)
        self.assertIn(b'avc1', data)
        self.assertEqual(os.listdir(self.tmp), ['영상.mp4'])

    @unittest.skipIf(sys.platform == 'win32', "there is an encoder")
    def test_no_mp4_elsewhere(self):
        self.assertFalse(hv_movie.can_mp4())
        with self.assertRaises(hv_movie.CannotWrite) as caught:
            with hv_movie.open_movie(os.path.join(self.tmp, 'a.mp4'), (48, 32), 12):
                pass
        self.assertEqual(caught.exception.args, ('no_encoder',))
        self.assertEqual(os.listdir(self.tmp), [])

    def test_slides(self):
        def chunk(kind, data):
            return struct.pack('>I', len(data)) + kind + data + struct.pack('>I', zlib.crc32(kind + data))
        png = (b'\x89PNG\r\n\x1a\n' + chunk(b'IHDR', struct.pack('>IIBBBBB', 1, 1, 8, 0, 0, 0, 0))
               + chunk(b'IDAT', zlib.compress(b'\0\x80')) + chunk(b'IEND', b''))
        path = os.path.join(self.tmp, '강의.pptx')
        places = hv_pptx.places(4)
        hv_pptx.write(path, [[hv_pptx.Picture(png, *hv_pptx.fit((512, 512), at)) for at in places[:n]] for n in (4, 1)])
        self.assertEqual(os.listdir(self.tmp), ['강의.pptx'])
        with zipfile.ZipFile(path) as z:
            names = set(z.namelist())
            self.assertIsNone(z.testzip())
            self.assertEqual(len([n for n in names if n.startswith('ppt/media/')]), 5)
            trees = {n: ET.fromstring(z.read(n)) for n in names if n.endswith(('.xml', '.rels'))}   # all of it is XML
        # what the parts are called and what they refer to is there
        listed = {e.get('PartName')[1:] for e in trees['[Content_Types].xml'] if e.get('PartName')}
        self.assertEqual(listed, {n for n in names if n.startswith('ppt/') and n.endswith('.xml')})
        for name, tree in trees.items():
            if name.endswith('.rels'):
                folder = os.path.dirname(os.path.dirname(name))
                for e in tree:
                    self.assertIn(os.path.normpath(os.path.join(folder, e.get('Target'))).replace(os.sep, '/'), names)
        a = '{http://schemas.openxmlformats.org/drawingml/2006/main}'
        p = '{http://schemas.openxmlformats.org/presentationml/2006/main}'
        pics = trees['ppt/slides/slide1.xml'].findall(f'.//{p}pic')
        self.assertEqual(len(pics), 4)
        wide, high = hv_pptx.WIDTH * 9525, hv_pptx.HEIGHT * 9525
        for pic in pics:
            at, size = pic.find(f'.//{a}off'), pic.find(f'.//{a}ext')
            self.assertEqual(size.get('cx'), size.get('cy'))        # not stretched
            self.assertLessEqual(int(at.get('x')) + int(size.get('cx')), wide)
            self.assertLessEqual(int(at.get('y')) + int(size.get('cy')), high)
        self.assertEqual([t.text for t in trees['ppt/slides/slide1.xml'].iter(f'{a}t')], [])     # no text at all

    def test_slides_that_cannot_be_written(self):
        path = os.path.join(self.tmp, 'a.pptx')
        with self.assertRaises(AttributeError):
            hv_pptx.write(path, [[object()]])
        self.assertEqual(os.listdir(self.tmp), [])

    def test_places_on_a_slide(self):
        for n in range(1, 10):
            places = hv_pptx.places(n)
            self.assertEqual(len(places), n)
            for i, (x, y, w, h) in enumerate(places):
                self.assertGreaterEqual(min(x - 40, y - 84, 1240.01 - x - w, 696.01 - y - h), 0)
                for x2, y2, w2, h2 in places[i + 1:]:
                    self.assertTrue(x + w <= x2 or x2 + w2 <= x or y + h <= y2 or y2 + h2 <= y)


if __name__ == '__main__':
    unittest.main()
