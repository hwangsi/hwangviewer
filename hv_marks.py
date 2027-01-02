"""Annotations and key images: how they are kept, and what is measured.

A *mark* is a dict, the same in the viewer, in the library (table `mark`) and in
a collection, which has a file for each study that has any
(annotations/<hash of the study UID>.json):

    id       made once; ids sort by when they were made.  That of a key image
             follows from the image: marked on two PCs it is still one mark
    study    StudyInstanceUID, or what the library calls a study that has none
             (x...; it may change), or '' where it does not know the file
    image    SOPInstanceUID, or 'x-' and a hash where the file has none of its own
    frame    1, 2, ... in a multi-frame file, 0 where the file is one image
    type     measure, angle, arrow, text, roi (an ellipse), polygon, or key: a key image
    points   [[row, column], ...] in pixels, counted from the outer corner of the
             first pixel; its centre is at 0.5, 0.5.
             measure, arrow: both ends; angle: an end, the corner, the other end;
             text: one point; roi: opposite corners of the box around it
    text     what a text says
    value    what was measured, as it was on the screen (see length and region)
    label    [dx, dy]: where the box with the values was moved to, on the screen
    window   [level, width] with which a key image was marked
    look     what the image looked like (see look_of).  Another one can have its UIDs, or
             come to its place.  A mark that was made up to v4.12 has none
    changed  ms since 1970
    deleted  true: then only id, study, image, frame and changed are left

Two versions of a mark, here and in a collection's file or another library, are
settled by `changed`: the later one counts, a deletion like any other change.
So it does not matter in which order things are brought together.  Types and
keys that this version does not know are kept.

No Qt and no database here.
"""

import base64
import binascii
import contextlib
import hashlib
import json
import math
import os
import secrets
import time

import numpy as np

import hv_collection as hvc
from hv_dicom import (
    Frame, _pixel_args, _read_dicom_header, _read_pixel_array, images_of, is_lossy, luminance,
    pixel_shape, scales_of)

FOLDER  = 'annotations'                 # in a collection
_FORMAT = 'hwangviewer-annotations'
_VERSION = 1

MEASURED = ('measure', 'angle', 'roi', 'polygon')   # those that have a value
_POINTS = {'measure': (2, 2), 'angle': (3, 3), 'arrow': (2, 2), 'text': (1, 1), 'roi': (2, 2),
           'polygon': (3, 20000), 'key': (0, 0)}    # how many: at least, at most
KINDS = tuple(_POINTS)
_HEAD = ('id', 'study', 'image', 'frame', 'changed')
_VALUES = {'measure': ('length', 'unit'), 'angle': ('angle', 'unit'), **dict.fromkeys(
    ('roi', 'polygon'), ('area', 'area_unit', 'mean', 'sd', 'min', 'max', 'unit'))}


# ─────────────────────────────────────────────────────────────
#  Which image
# ─────────────────────────────────────────────────────────────
def image_of(image):
    """(SOP instance UID or '', frame) of what the viewer pages through."""
    _path, ds = image
    frame = ds.frame + 1 if isinstance(ds, Frame) and ds.frames > 1 else 0
    return str(ds.get('SOPInstanceUID') or '').strip(), frame


def window_kept(window):
    """(level, width) as a key image has it"""
    return [float(f'{v:.6g}') for v in window]


def same_window(one, other):
    return window_kept(one) == window_kept(other)


def shared_uids(images):
    """Of [(UID, series, image number)]: the UIDs that different images have.

    Some programs that de-identify give every file the same one.  Where all
    three are equal it is one image, of which there are two copies."""
    first = {}
    return {uid for uid, *which in images if uid and first.setdefault(uid, which) != which}


SEEN_WHOLE = 2 << 20                # of a larger file content_id does not see the middle


def content_id(path):
    """What stands for the UID of a file that has none, or not one of its own:
    its size, its first and its last megabyte.  A copy of the file has the same."""
    size, sha = os.path.getsize(path), hashlib.sha1()
    with open(path, 'rb') as f:
        sha.update(f"{size}".encode())
        sha.update(f.read(1 << 20))
        f.seek(max(0, size - (1 << 20)))
        sha.update(f.read(1 << 20))
    return 'x-' + sha.hexdigest()


def _is_uid(study):
    return bool(study) and not study.startswith('x')


def belongs(mark, study):
    """Whether a mark with the UID and the frame of an image is on it.  study:
    the StudyInstanceUID in the header of the image, or ''.

    Two patients can have images with the same UIDs: some programs that
    de-identify give every file the same ones.  So the study has to be the same.
    Where the header has none, it is any but one that has a UID; and a file that
    has no UID itself is known by all that is in it."""
    if mark['image'].startswith('x-'):
        return True
    return mark['study'] == study if _is_uid(study) else not _is_uid(mark['study'])


# ─────────────────────────────────────────────────────────────
#  What an image looks like
# ─────────────────────────────────────────────────────────────
_LOOK = '1'                         # how it is worked out.  What is kept is compared for years: another
                                    # way needs another number, and this one has to stay
_BLOCKS = 8


def unit_of(ds):
    return 'HU' if str(ds.get('Modality') or '').upper() == 'CT' else 'SI'


def _scale_in(ds):
    """All of a header that measuring goes by, but for what makes the values of the pixels."""
    scale = scales_of(ds)
    if isinstance(scale, list):                 # the regions of an ultrasound screen
        def plain(v):
            return [plain(x) for x in v] if isinstance(v, (list, tuple)) else f'{v:.5g}' if isinstance(v, float) else v
        scale = ['r' + hashlib.sha1(json.dumps(plain(scale)).encode()).hexdigest()[:12]]
    return ':'.join(v if isinstance(v, str) else '-' if v is None else f'{v:.6g}'
                    for v in (*scale, *pixel_shape(ds), unit_of(ds)))


def look_of(image, pixels):
    """What tells an image, a (path, header), from another one with its UIDs, or None if it cannot be
    read: a hash of its pixels, as they are measured, and the scale; of one that is compressed with a
    loss it is how bright it is in each part, which is enough there.  Nothing of it says who it is."""
    if pixels is None or not pixels.size:
        return None
    sha = hashlib.sha1(f'{pixels.shape} {pixels.dtype.str}'.encode())
    sha.update(np.ascontiguousarray(pixels))
    grey = np.nan_to_num(luminance(pixels).astype(np.float64), posinf=0, neginf=0)
    rows, columns = (np.linspace(0, n, min(n, _BLOCKS) + 1).astype(int) for n in grey.shape)
    means = np.add.reduceat(np.add.reduceat(grey, rows[:-1], axis=0), columns[:-1], axis=1) / np.outer(
        np.diff(rows), np.diff(columns))
    low, high = float(means.min()), float(means.max())
    blocks = np.round((means - low) / ((high - low) or 1) * 255).astype(np.uint8)
    return ','.join((_LOOK, sha.hexdigest()[:24], _scale_in(image[1]), 'x'.join(map(str, grey.shape)) + '~' * is_lossy(image[1]),
                     f'{low:.6g}', f'{high:.6g}', f'{float(np.ptp(grey)):.4g}',
                     base64.b64encode(blocks.tobytes()).decode()))


def looks_like(one, other, kind=''):
    """Whether two of those are of the same image, or None: that cannot be told.  kind: of a mark; for
    one that has a value the scale has to be the same, too."""
    one, other = (look.split(',') if isinstance(look, str) else () for look in (one, other))
    if not len(one) == len(other) == 8 or not one[0] == other[0] == _LOOK:
        return None
    if kind in MEASURED and not _is_same_scale(one[2], other[2]):
        return False
    if one[1] == other[1]:
        return True
    if one[3].rstrip('~') != other[3].rstrip('~') or one[3] == other[3] and not one[3].endswith('~'):
        return False                            # (neither is compressed with a loss, or the size is another)
    try:
        (a, all_a), (b, all_b) = map(_blocks_of, (one, other))
    except (ValueError, binascii.Error):
        return None
    if a.shape != b.shape:
        return None
    most = 0.01 * max(float(np.ptp(a)), float(np.ptp(b))) + 0.004 * max(all_a, all_b)
    return bool((np.abs(a - b) <= most).all())


def is_same_look(one, other):
    """Whether all pixels are the same."""
    return one.split(',')[:2] == other.split(',')[:2]


def _blocks_of(look):
    low, high, all_ = map(float, look[4:7])
    return low + np.frombuffer(base64.b64decode(look[7], validate=True), np.uint8) * ((high - low) / 255), all_


def _is_same_scale(one, other):
    """(The same number can be written with more digits, or fewer.)"""
    def is_same(a, b):
        try:
            return abs(float(a) - float(b)) <= 0.002 * abs(float(a))
        except ValueError:
            return a == b
    one, other = one.split(':'), other.split(':')
    return len(one) == len(other) and all(map(is_same, one, other))


def looks_in(path, frames):
    """{frame: look_of} of some images in a file; a frame as in a mark.  Without those that
    cannot be read."""
    looks = {}
    with contextlib.suppress(Exception):            # a header or pixels that make no sense
        found = _read_dicom_header(path)
        images = {image_of(image)[1]: image for image in images_of(path, found[1])} if found else {}
        for frame in images.keys() & set(frames):
            looks[frame] = look_of(images[frame], _read_pixel_array(*_pixel_args(images[frame])))
    return {frame: look for frame, look in looks.items() if look}


# ─────────────────────────────────────────────────────────────
#  Making and settling
# ─────────────────────────────────────────────────────────────
_last = [0]


def stamp(old=None):
    """`changed` for a new version of a mark: later than any made here before,
    and than the old one even if the clock of the PC that made it was ahead."""
    _last[0] = max(time.time_ns() // 1_000_000, _last[0] + 1)
    return max(_last[0], old['changed'] + 1) if old else _last[0]


def new(kind, study, image, frame, **rest):
    now = stamp()
    where = f'{image}#{frame}' + (f'#{study}' if _is_uid(study) and not image.startswith('x-') else '')
    if 'look' in rest:                      # (two images with these UIDs are two key images)
        where += '#' + rest['look'].split(',')[1]
    mid = f"key-{hvc._hash(where, 24)}" if kind == 'key' else f"{now:012x}{secrets.token_hex(6)}"
    return {'id': mid, 'study': study, 'image': image, 'frame': frame, 'type': kind,
            'changed': now, **rest}


def deleted(mark):
    return {**{k: mark[k] for k in _HEAD}, 'changed': stamp(mark), 'deleted': True}


def rounded(points):
    """To hundredths of a pixel.  Before anything is measured, so that the
    values are those of the points that are kept."""
    return [[round(float(r), 2), round(float(c), 2)] for r, c in points]


def is_later(a, b):
    """Whether version a of a mark counts, not b.  Made in the same millisecond,
    both sides have to choose the same one."""
    if a['changed'] != b['changed']:
        return a['changed'] > b['changed']
    return json.dumps(a, sort_keys=True) > json.dumps(b, sort_keys=True)


def merged(mine, theirs):
    """{id: mark} from two lists."""
    out = {m['id']: m for m in mine}
    for m in theirs:
        if m['id'] not in out or is_later(m, out[m['id']]):
            out[m['id']] = m
    return out


def _finite(values, n=None):
    return (isinstance(values, (list, tuple)) and (n is None or len(values) == n) and all(
        isinstance(v, (int, float)) and not isinstance(v, bool) and abs(v) < 1e9 for v in values))


def _is_value(kind, value):
    if not isinstance(value, dict) or not isinstance(value.get('unit'), str):
        return False
    if kind == 'measure':
        return value['unit'] in ('mm', 'px') and _finite([value.get('length')])
    if kind == 'angle':
        return value['unit'] == 'deg' and _finite([value.get('angle')])
    return value.get('area_unit') in ('mm2', 'px2') and _finite(
        [value.get(k) for k in ('area', 'mean', 'sd', 'min', 'max')])


def fits(kind, points):
    """Whether these can be the points of a mark of this type."""
    least, most = _POINTS[kind]
    return least <= len(points) <= most and all(_finite(p, 2) for p in points)


def clean(mark):
    """A mark read from a file, which may have been edited by hand or made by a
    later version -> one that can be shown and kept, or None."""
    if not isinstance(mark, dict):
        return None
    texts = [mark.get(k) for k in ('id', 'image', 'study')]
    numbers = [mark.get(k) for k in ('frame', 'changed')]
    if not all(isinstance(t, str) and len(t) <= 200 for t in texts) or not all(texts[:2]) or not all(
            isinstance(n, int) and not isinstance(n, bool) and 0 <= n < 1 << 53 for n in numbers):
        return None
    if mark.get('deleted') is True:
        return {**{k: mark[k] for k in _HEAD}, 'deleted': True}
    kind = mark.get('type')
    if not isinstance(kind, str) or not kind:
        return None
    if kind not in _POINTS:
        return mark
    points = mark.get('points', [])
    if (not isinstance(points, list) or not fits(kind, points)
            or kind == 'text' and not isinstance(mark.get('text'), str)):
        return None
    mark = dict(mark)
    if 'value' in mark and not (kind in MEASURED and _is_value(kind, mark['value'])):
        del mark['value']
    for key in ('label', 'window'):
        if key in mark and not (_finite(mark[key], 2) and (key == 'label' or mark[key][1] > 0)):
            del mark[key]
    if 'look' in mark and not (isinstance(mark['look'], str) and 0 < len(mark['look']) <= 1000):
        del mark['look']
    return mark


def for_a_copy(mark):
    """What a de-identified copy gets of a mark: numbers, and the text of a text,
    which has to be looked at.  Whatever else there is, by hand or from a later
    version, may say who the patient is."""
    out = {k: mark[k] for k in ('points', 'label', 'window') if k in mark}
    if mark['type'] == 'text':
        out['text'] = mark['text']
    value = mark.get('value')
    if mark['type'] in MEASURED and value and value['unit'] in ('mm', 'px', 'deg', 'HU', 'SI'):
        out['value'] = {k: value[k] for k in _VALUES[mark['type']]}
    return out


# ─────────────────────────────────────────────────────────────
#  A study's file in a collection
# ─────────────────────────────────────────────────────────────
def file_name(study):
    return hvc._hash(study, 20) + '.json'


def load(path):
    """-> (study UID, [marks]).  OSError when it cannot be read, ValueError when
    it is not what it should be."""
    with open(path, 'rb') as f:
        raw = f.read()
    try:
        data = json.loads(raw.decode('utf-8-sig'))
        if data['format'] != _FORMAT or not isinstance(data['study'], str):
            raise ValueError
        items = data['marks']
        if not isinstance(items, list):
            raise ValueError
    except (ValueError, KeyError, TypeError, RecursionError):
        raise ValueError(os.path.basename(path)) from None
    return data['study'], [m for m in map(clean, items) if m is not None]


def save(collection, study, marks):
    """Write a study's file in one step.  A line for each mark, in the order of
    their ids: the same marks give the same file on every PC."""
    folder = os.path.join(collection, FOLDER)
    if not os.path.isdir(folder):
        os.mkdir(folder)                # not makedirs: the collection may just have gone
    head = json.dumps({'format': _FORMAT, 'version': _VERSION, 'study': study}, ensure_ascii=False)
    lines = [json.dumps(m, ensure_ascii=False, sort_keys=True, separators=(',', ':'))
             for m in sorted(marks, key=lambda m: m['id'])]
    hvc.write_whole(folder, file_name(study),
                    (head[:-1] + ', "marks": [\n' + ',\n'.join(lines) + '\n]}\n').encode('utf-8'))


# ─────────────────────────────────────────────────────────────
#  Measuring
# ─────────────────────────────────────────────────────────────
def length(p1, p2, spacing):
    """spacing: (mm from row to row, from column to column); (None, None) = not known"""
    down, across = p2[0] - p1[0], p2[1] - p1[1]
    if None in spacing:
        return {'length': math.hypot(down, across), 'unit': 'px'}
    return {'length': math.hypot(down * spacing[0], across * spacing[1]), 'unit': 'mm'}


def angle(points, spacing):
    """Between the two lines that meet in the second point, or None if one of them has no
    length.  spacing: as for length, or any two numbers in the same proportion"""
    a, corner, b = points
    ways = [((p[0] - corner[0]) * spacing[0], (p[1] - corner[1]) * spacing[1]) for p in (a, b)]
    if not all(math.hypot(*way) for way in ways):
        return None
    (y0, x0), (y1, x1) = ways
    return {'angle': math.degrees(math.atan2(abs(x0 * y1 - x1 * y0), x0 * x1 + y0 * y1)), 'unit': 'deg'}


def _crossings(points, y):
    """Where a horizontal line crosses an outline, from left to right."""
    out = []
    r0, c0 = points[-1]
    for r1, c1 in points:
        if (r0 <= y) != (r1 <= y):
            out.append(c0 + (y - r0) * (c1 - c0) / (r1 - r0))
        r0, c0 = r1, c1
    return sorted(out)


def inside(kind, points, shape):
    """Which pixels are in an ellipse or a polygon -> (first row, first column,
    mask), or None if there are none.  A pixel is in it if its centre is."""
    rs, cs = zip(*points)
    r0, r1 = max(0, math.floor(min(rs))), min(shape[0], math.ceil(max(rs)))
    c0, c1 = max(0, math.floor(min(cs))), min(shape[1], math.ceil(max(cs)))
    if r1 <= r0 or c1 <= c0:
        return None
    if kind == 'roi':
        y, x = np.ogrid[r0:r1, c0:c1]
        ry, rx = max(0.5, (max(rs) - min(rs)) / 2), max(0.5, (max(cs) - min(cs)) / 2)
        mask = (((y + 0.5 - (min(rs) + max(rs)) / 2) / ry) ** 2
                + ((x + 0.5 - (min(cs) + max(cs)) / 2) / rx) ** 2) <= 1.0
    else:
        mask = np.zeros((r1 - r0, c1 - c0), bool)
        for i, row in enumerate(mask):
            edges = _crossings(points, r0 + i + 0.5)
            for a, b in zip(edges[::2], edges[1::2]):       # from here to there it is in
                row[max(0, math.ceil(a - 0.5) - c0):max(0, math.ceil(b - 0.5) - c0)] = True
    return (r0, c0, mask) if mask.any() else None


def region(kind, points, pixels, spacing, unit):
    """What is in an ellipse or a polygon, or None if no pixel is.  Its area is
    that of the pixels the other values are of."""
    found = inside(kind, points, pixels.shape)
    if found is None:
        return None
    r0, c0, mask = found
    values = pixels[r0:r0 + mask.shape[0], c0:c0 + mask.shape[1]][mask]
    known = None not in spacing
    return {'area': float(values.size * (spacing[0] * spacing[1] if known else 1)),
            'area_unit': 'mm2' if known else 'px2',
            'mean': float(np.mean(values)), 'sd': float(np.std(values)),
            'min': float(np.min(values)), 'max': float(np.max(values)), 'unit': unit}


def _digits(value):
    """How many decimals the values of a region have.  One is enough for HU and for the grey of
    an MR; of a diffusion coefficient in mm2/s it would leave nothing."""
    most = max(abs(value['min']), abs(value['max']))
    if value['unit'] == 'HU' or most >= 10 or not most:
        return 1
    return min(12, 3 - math.floor(math.log10(most)))


def lines(mark):
    """What the box beside a mark says."""
    if mark['type'] == 'text':
        return [mark['text']]
    v = mark.get('value')
    if v is None:
        return []
    if mark['type'] == 'measure':
        return [f"{v['length']:.1f} {v['unit']}"]
    if mark['type'] == 'angle':
        return [f"{v['angle']:.1f}°"]
    if mark['type'] not in MEASURED:
        return []
    n = _digits(v)
    return [f"ROI {v['area']:.{int(v['area_unit'] == 'mm2')}f} {v['area_unit']}",
            f"Mean {v['mean']:.{n}f} {v['unit']}",
            f"Min {v['min']:.{n}f}  Max {v['max']:.{n}f}",
            f"SD {v['sd']:.{n}f}"]


def in_order(item):
    """To sort [(mark, {'number', 'image'} of its series and image)]."""
    mark, where = item
    return (*((n is None, n or 0) for n in (where['number'], where['image'])),
            mark['image'], mark['frame'], mark['id'])


def cells(mark):
    """The values for a table: length in mm, length in pixels, angle, area in mm2, area
    in pixels, mean, SD, min, max, unit.  As many digits as on the screen."""
    v = mark['value']
    if mark['type'] == 'measure':
        n = round(v['length'], 1)
        return [n if v['unit'] == 'mm' else '', n if v['unit'] == 'px' else ''] + [''] * 8
    if mark['type'] == 'angle':
        return ['', '', round(v['angle'], 1)] + [''] * 7
    mm, n = v['area_unit'] == 'mm2', _digits(v)
    return ['', '', '', round(v['area'], 1) if mm else '', '' if mm else int(round(v['area'])),
            *(round(v[k], n) for k in ('mean', 'sd', 'min', 'max')), v['unit']]
