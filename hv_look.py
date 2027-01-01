"""How an image is looked at: which way up, through which window, where it is in the
patient, and which series of another study goes with it.

A point on an image is (row, column) as in hv_marks: counted from the outer corner
of the first pixel, whose centre is at 0.5, 0.5.  A *turn* is (quarter turns
clockwise, whether it was mirrored left to right before that).  What is drawn on an
image, measured or kept is always in the rows and columns of the file; only what
goes to the screen is turned.

No Qt here.
"""

import difflib
import math
import re

import numpy as np

import hv_marks as hvm
from hv_dicom import _number, is_clip, is_colour

# ─────────────────────────────────────────────────────────────
#  Which way up
# ─────────────────────────────────────────────────────────────
AS_IT_IS = (0, False)


def rotated(turn, quarters=1):
    """A turn, and then that many quarters clockwise on the screen."""
    return (turn[0] + quarters) % 4, turn[1]


def mirrored(turn, upside_down=False):
    """A turn, and then left and right (or top and bottom) exchanged on the screen."""
    return ((2 if upside_down else 0) - turn[0]) % 4, not turn[1]


def turned(arr, turn):
    """Pixels -> as they are on the screen."""
    quarters, mirror = turn
    if mirror:
        arr = arr[:, ::-1]
    return np.ascontiguousarray(np.rot90(arr, -quarters) if quarters else arr)


def to_screen(row, column, shape, turn):
    """A point on an image of this shape -> (down, across) on the turned one."""
    rows, columns = shape
    quarters, mirror = turn
    if mirror:
        column = columns - column
    for _ in range(quarters):
        row, column, rows, columns = column, rows - row, columns, rows
    return row, column


def to_image(down, across, shape, turn):
    """The reverse of to_screen."""
    rows, columns = shape
    quarters, mirror = turn
    if quarters % 2:
        rows, columns = columns, rows
    for _ in range(quarters):
        down, across, rows, columns = columns - across, down, columns, rows
    return down, columns - across if mirror else across


def turn_text(turn):
    """For the corner of the image: '' as it is in the file."""
    quarters, mirror = turn
    if mirror and quarters % 2 == 0:
        return 'flipped L-R' if quarters == 0 else 'flipped T-B'
    return ', '.join(x for x in ('flipped L-R' if mirror else '', f'rotated {90 * quarters}°' if quarters else '') if x)


_OPPOSITE = {'R': 'L', 'L': 'R', 'A': 'P', 'P': 'A', 'H': 'F', 'F': 'H'}


def _towards(vector):
    """The letters for a direction in the patient, the main one first."""
    parts = sorted(zip(vector, ('RL', 'AP', 'FH')), key=lambda part: -abs(part[0]))
    return ''.join(pair[v > 0] for i, (v, pair) in enumerate(parts) if abs(v) > 0.25 and i < 2)


def directions(ds, turn=AS_IT_IS):
    """What is at the left, the top, the right and the bottom of the image, as letters
    (R, L, A, P, H, F), or None if the file does not say."""
    right = below = ''
    try:
        iop = [float(v) for v in ds.get('ImageOrientationPatient') or ()]
    except (TypeError, ValueError):
        iop = []
    if len(iop) == 6 and all(map(math.isfinite, iop)):
        right, below = _towards(iop[:3]), _towards(iop[3:])
    else:
        said = ds.get('PatientOrientation')
        if said is not None and not isinstance(said, (str, bytes)) and hasattr(said, '__len__') and len(said) == 2:
            right, below = (str(v).strip().upper() for v in said)
    if not right or not below or not all(c in _OPPOSITE for c in right + below):
        return None
    left, above = (''.join(_OPPOSITE[c] for c in text) for text in (right, below))
    if turn[1]:
        left, right = right, left
    for _ in range(turn[0]):
        left, above, right, below = below, left, above, right
    return left, above, right, below


# ─────────────────────────────────────────────────────────────
#  Windows
# ─────────────────────────────────────────────────────────────
PRESETS = (('Abdomen', 40, 400), ('Lung', -600, 1500), ('Bone', 400, 1800), ('Mediastinum', 50, 350),
           ('Liver', 80, 160), ('Brain', 40, 80), ('Angio', 300, 600))       # level, width, in HU: for CT


def is_ct(ds):
    return str(ds.get('Modality') or '').upper() == 'CT' and not is_colour(ds)


def header_windows(ds):
    """All that a file suggests: [(name or '', level, width)]"""
    def each(name):
        value = ds.get(name)
        if value is None or value == '':
            return []
        return list(value) if hasattr(value, '__iter__') and not isinstance(value, str) else [value]
    out, names = [], each('WindowCenterWidthExplanation')
    for i, pair in enumerate(zip(each('WindowCenter'), each('WindowWidth'))):
        level, width = map(_number, pair)
        if level is not None and width and width > 0 and (level, width) not in [w[1:] for w in out]:
            out.append((str(names[i]).strip() if i < len(names) else '', level, width))
    return out


def text_of(level, width):
    """-> both as on the screen: whole numbers, but for a window that is narrow"""
    digits = 0 if width >= 10 else min(12, 2 - math.floor(math.log10(width)))
    return f"{level:.{digits}f}", f"{width:.{digits}f}"


def value_text(value):
    """A pixel's value: whole numbers as they are, others with four digits that count."""
    return f"{value:.0f}" if value == round(value) or abs(value) >= 1000 else f"{value:.4g}"


def drag_step(width, ct):
    """How much a step of the mouse changes a window that was this wide to begin with."""
    if ct or 200 <= width <= 2000:
        return 1.0
    return width / (200 if width < 200 else 2000)


def narrowest(width):
    """The least width for an image whose window was this wide to begin with."""
    return min(1.0, width / 200)


def carried_over(window, first, other, ct):
    """The window of another image, to go with a change of this one.  Each is (level, width);
    first, other: those that the two began with.  CT numbers mean the same everywhere; in
    other images only the proportions do."""
    if ct or first == other:
        return window
    scale = other[1] / first[1]
    return other[0] + (window[0] - first[0]) * scale, window[1] * scale


# ─────────────────────────────────────────────────────────────
#  In the patient
# ─────────────────────────────────────────────────────────────
class Plane:
    """Where an image is, by its header.  ValueError if that does not say."""
    __slots__ = ('corner', 'along_row', 'along_column', 'normal', 'spacing', 'shape')

    def __init__(self, ds):
        def numbers(name, n):
            value = ds.get(name)
            if value is None or not hasattr(value, '__len__') or len(value) != n:
                raise ValueError(name)
            value = np.array([float(v) for v in value], dtype=np.float64)
            if not np.all(np.isfinite(value)):
                raise ValueError(name)
            return value
        iop = numbers('ImageOrientationPatient', 6)
        self.along_row, self.along_column = iop[:3], iop[3:]
        normal = np.cross(iop[:3], iop[3:])
        size = float(np.linalg.norm(normal))
        if size < 0.5:
            raise ValueError('ImageOrientationPatient')
        self.normal = normal / size
        self.spacing = numbers('PixelSpacing', 2)           # from row to row, from column to column
        self.shape = int(ds.get('Rows') or 0), int(ds.get('Columns') or 0)
        if min(self.spacing) <= 0 or min(self.shape) <= 0:
            raise ValueError('PixelSpacing')
        # (ImagePositionPatient is the centre of the first pixel.)
        self.corner = (numbers('ImagePositionPatient', 3)
                       - self.spacing[1] / 2 * self.along_row - self.spacing[0] / 2 * self.along_column)

    def at(self, row, column):
        """-> the point in the patient, mm"""
        return self.corner + column * self.spacing[1] * self.along_row + row * self.spacing[0] * self.along_column

    def find(self, point):
        """-> (row, column, mm in front of or behind the image)"""
        way = point - self.corner
        return (float(way @ self.along_column / self.spacing[0]), float(way @ self.along_row / self.spacing[1]),
                float(way @ self.normal))

    def holds(self, row, column):
        return 0 <= row <= self.shape[0] and 0 <= column <= self.shape[1]


def plane_of(ds):
    """-> Plane, or None"""
    try:
        return Plane(ds)
    except (TypeError, ValueError, OverflowError):
        return None


def same_figure(points, plane, other, boxed):
    """The points of a region on one image, [(row, column), ...], on another that is parallel to it, or
    None: it would be cut off there, or have another shape.  boxed: they are two corners of an upright
    ellipse, which cannot be turned."""
    def there(*point):
        return np.array(other.find(plane.at(*point))[:2])
    if boxed:
        # (Not the two corners by themselves: of a long and narrow one they would come closer to each
        # other with every degree.  It is the middle that goes there, and how far it is to the edge.)
        turns = [abs(float(plane.along_row @ way)) for way in (other.along_row, other.along_column)]
        if max(turns) < 0.9998:
            return None                     # (1.15 degrees)
        (r0, c0), (r1, c1) = points
        high, wide = abs(r1 - r0) / 2 * plane.spacing[0], abs(c1 - c0) / 2 * plane.spacing[1]       # mm
        if turns[1] > turns[0]:
            high, wide = wide, high
        size = np.array([high, wide]) / other.spacing
        middle = there((r0 + r1) / 2, (c0 + c1) / 2)
        for axis, edge in enumerate((there(r1, (c0 + c1) / 2), there((r0 + r1) / 2, c1))):
            way, along = np.abs(edge - middle), axis ^ int(turns[1] > turns[0])
            if np.hypot(way[along] - size[along], way[1 - along]) > 0.5:
                return None                     # so long that one sees that it is turned
        found = [tuple(map(float, middle - size)), tuple(map(float, middle + size))]
        if _has_others(points, plane, found, other):
            return None
    else:
        found = [tuple(map(float, there(*p))) for p in points]
    rows, columns = other.shape
    if any(r < -0.01 or c < -0.01 or r > rows + 0.01 or c > columns + 0.01 for r, c in found):
        return None
    return [(min(max(r, 0.0), rows), min(max(c, 0.0), columns)) for r, c in found]


def _has_others(points, plane, found, other):
    """Whether an ellipse would be measured on another image by other tissue than on the first one: none of
    the pixels there is in the ellipse that was drawn, points; or of those that are in it there, found, more
    than one in ten is not or is missing, or one in fifty by more than rounding explains.  Only the pixels
    themselves say so.  A narrow one that is turned a little has others at its ends; and where the rows are
    further apart than it is wide there may be none in it at all, but it is taken to be a pixel wide
    (hv_marks.inside), and measured would be what is beside it."""
    used = hvm.inside('roi', hvm.rounded(found), other.shape)
    if used is None:
        return True
    row, column, mask = used
    rows, columns = (np.arange(max(0, first - 1), min(n, first + size + 1))
                     for first, size, n in zip((row, column), mask.shape, other.shape))
    is_used = np.zeros((len(rows), len(columns)), bool)
    is_used[row - rows[0]:, column - columns[0]:][:mask.shape[0], :mask.shape[1]] = mask
    (r0, c0), (r1, c1) = points
    high, wide = (max(0.5, abs(size) / 2) * mm for size, mm in zip((r1 - r0, c1 - c0), plane.spacing))
    way = (other.at(0.5, 0.5) - plane.at((r0 + r1) / 2, (c0 + c1) / 2)
           + rows[:, None, None] * other.spacing[0] * other.along_column
           + columns[None, :, None] * other.spacing[1] * other.along_row)
    down, across = way @ plane.along_column, way @ plane.along_row

    def drawn(more):
        return (down / (high + more[0])) ** 2 + (across / (wide + more[1])) ** 2 <= 1

    def others(more):
        return (is_used & ~drawn(more) | drawn(-more) & ~is_used).sum()
    turned = abs(float(plane.along_row @ other.along_row)) < 0.7
    # What hv_marks.rounded() can move it by: each way by its own, as a pixel can be longer than it is wide.
    edge = np.minimum(0.005 * (other.spacing[::-1] if turned else other.spacing), [high / 2, wide / 2])
    on_it = np.full(2, 1e-6)
    return bool(not drawn(on_it).any() or others(edge) > 0.02 * mask.sum() or others(on_it) > 0.1 * mask.sum())


def are_parallel(plane, other):
    return abs(float(plane.normal @ other.normal)) >= 0.98


def farthest(points, plane, other, boxed):
    """How far from the middle of a slice a region of another image gets, mm.  points, boxed: as for
    same_figure().  Of an ellipse two corners of its box say nothing: both can be in the slice while
    what is between them is not."""
    def depth(*point):
        return other.find(plane.at(*point))[2]
    if not boxed:
        return max(abs(depth(*p)) for p in points)
    (r0, c0), (r1, c1) = points
    middle = depth((r0 + r1) / 2, (c0 + c1) / 2)
    return abs(middle) + math.hypot(depth(r1, (c0 + c1) / 2) - middle, depth((r0 + r1) / 2, c1) - middle)


def crossing(plane, other):
    """Where an image goes through another one -> ((row, column), (row, column)) on that,
    or None: it does not, or they are nearly parallel."""
    if abs(float(plane.normal @ other.normal)) > 0.98:
        return None
    rows, columns = plane.shape
    corners = [plane.at(r, c) for r, c in ((0, 0), (0, columns), (rows, columns), (rows, 0))]
    far = [float((p - other.corner) @ other.normal) for p in corners]
    points = []
    for i in range(4):
        a, b = far[i], far[(i + 1) % 4]
        if (a < 0) != (b < 0):
            points.append(corners[i] + (corners[(i + 1) % 4] - corners[i]) * (a / (a - b)))
    if len(points) != 2:
        return None
    return _cut([other.find(p)[:2] for p in points], other.shape)


def _cut(ends, shape):
    """The part of a line that is on an image, or None."""
    (r0, c0), (r1, c1) = ends
    first, last = 0.0, 1.0
    for start, way, size in ((r0, r1 - r0, shape[0]), (c0, c1 - c0, shape[1])):
        if abs(way) < 1e-9:
            if not 0 <= start <= size:
                return None
            continue
        a, b = sorted((-start / way, (size - start) / way))
        first, last = max(first, a), min(last, b)
    if last <= first:
        return None
    return tuple((r0 + t * (r1 - r0), c0 + t * (c1 - c0)) for t in (first, last))


def frame_of(ds):
    """The coordinate system of its positions: two images of one have them in common."""
    return str(ds.get('FrameOfReferenceUID') or '').strip()


def reach(places, thickness):
    """How far from the middle of a slice a point still belongs to it, mm: half of its thickness, or
    half of the way to the next one where they are taken with a space in between.  places: where the
    slices of the series are along their normal.  Where some are missing the way is longer, and a
    point there is on none: it goes by the shortest, and only if that is no exception."""
    places = sorted(p for p in places if p is not None)
    gaps = sorted(gap for a, b in zip(places, places[1:]) if (gap := round(b - a, 2)) >= 0.1)
    size = thickness or 0.0
    if gaps and gaps[0] <= max(10.0, 2 * size) and (not size or len(gaps) > 1 and gaps[1] <= gaps[0] * 1.5):
        size = max(size, gaps[0])
    return size / 2 + min(0.5, size / 4) if size else 0.5


# ─────────────────────────────────────────────────────────────
#  Two studies side by side
# ─────────────────────────────────────────────────────────────
_SCOUT = frozenset(('localizer', 'localiser', 'loc', 'scout', 'topogram', 'surview', 'scanogram', 'survey', '3plane'))


def _words(ds):
    return set(re.findall(r'[^\W_]+', str(ds.get('SeriesDescription') or '').casefold()))


def is_scout(ds):
    """A picture to plan the others on."""
    return 'LOCALIZER' in str(ds.get('ImageType') or '').upper() or bool(_words(ds) & _SCOUT)


def _close(a, b, name, share=0.2):
    """Whether a number of two headers is nearly the same; None: not in both"""
    x, y = _number(a.get(name)), _number(b.get(name))
    return None if not x or not y else abs(x - y) <= share * max(abs(x), abs(y))


def likeness(one, other):
    """How well a series [(path, header), ...] goes with one of another study, larger is better;
    None: another kind of image."""
    a, b = (images[len(images) // 2][1] for images in (one, other))
    if str(a.get('Modality')) != str(b.get('Modality')) or is_clip(a) != is_clip(b):
        return None
    score = 0.0
    planes = plane_of(a), plane_of(b)
    if None not in planes:
        score += 40 if abs(float(planes[0].normal @ planes[1].normal)) > 0.9 else -40
    words = _words(a), _words(b)
    if words[0] and words[1]:
        alike = difflib.SequenceMatcher(None, ' '.join(sorted(words[0])), ' '.join(sorted(words[1]))).ratio()
        score += 20 * alike + 20 * len(words[0] & words[1]) / len(words[0] | words[1])
    for name, points in (('EchoTime', 8), ('RepetitionTime', 7), ('SliceThickness', 10)):
        same = _close(a, b, name)
        score += 0 if same is None else points if same else -points
    score += 15 if bool(a.get('ContrastBolusAgent')) == bool(b.get('ContrastBolusAgent')) else -5
    score += 10 * min(len(one), len(other)) / max(len(one), len(other))
    score += 5 if a.get('ConvolutionKernel') and str(a.get('ConvolutionKernel')) == str(b.get('ConvolutionKernel')) else 0
    score -= 60 if is_scout(a) != is_scout(b) else 0
    derived = ['DERIVED' in str(ds.get('ImageType') or '').upper() for ds in (a, b)]
    return score - (20 if derived[0] != derived[1] else 0)


def side_by_side(one, other):
    """Two studies, each a list of series -> which to show beside each other, by their numbers:
    [(that of one, that of the other), ...].  What was made to plan the scan comes at the end, and
    then those that have no counterpart, with None for it."""
    found = sorted(((score, -i, -j) for i, a in enumerate(one) for j, b in enumerate(other)
                    if (score := likeness(a, b)) is not None and score > 0), reverse=True)
    pairs, used = [], (set(), set())
    for _score, i, j in found:
        if -i not in used[0] and -j not in used[1]:
            pairs.append((-i, -j))
            used[0].add(-i)
            used[1].add(-j)
    if not pairs and one and other:             # a CT and an MR: the largest of each
        pairs = [tuple(max(range(len(s)), key=lambda i: (not is_scout(s[i][0][1]), len(s[i]))) for s in (one, other))]
        for taken, i in zip(used, pairs[0]):
            taken.add(i)
    pairs.sort(key=lambda pair: (is_scout(one[pair[0]][0][1]), pair[1]))
    return pairs + [(i, None) for i in range(len(one)) if i not in used[0]] + [
        (None, j) for j in range(len(other)) if j not in used[1]]
