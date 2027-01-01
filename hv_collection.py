"""Collections on disk: a folder of copied studies plus collection.json.

    HCC LI-RADS/                      one collection
        collection.json               name, purpose, and per study: status, star, memo, tags, fields
        Typical/                      a sub-collection: a folder with studies of its own
        홍길동_20260101_3fa9c1d2/      patient _ study date _ hash of the study UID
            0008_HBP20m_7b21e0aa/     series number _ description _ hash of the series UID
                9c41...e7.dcm         hash of the SOP instance UID

A collection only ever holds copies; the files they were made from are read and
nothing else.  File names follow from the SOP instance UID, so copying a study
again adds what is missing and nothing twice.  The folder can be moved to
another PC and opened there: collection.json carries what the user entered.

No Qt and no database here (hv_library keeps the index).
"""

import contextlib
import errno
import hashlib
import io
import itertools
import json
import os
import re
import secrets
import shutil
import stat
import sys
import threading
import time
import unicodedata
from collections import deque
from concurrent.futures import ThreadPoolExecutor

MANIFEST = 'collection.json'
DAMAGED = '.damaged-'                    # at the end of the name of one that cannot be read, with the time
_FORMAT  = 'hwangviewer-collection'
# Collections that only take de-identified copies.  Under another format name,
# because v4.4.0 would copy originals into any collection it recognises; this
# one it takes for an ordinary folder, which it only reads.
_FORMAT_ANONYMOUS = 'hwangviewer-anonymized-collection'
_VERSION = 1

_PART         = '.hv-copy-'            # half-written copies; a dot file is never indexed
RUN           = secrets.token_hex(2)   # in the names of those this run of the program writes
_part_no      = itertools.count()
_HELD_WAITS   = (0.05, 0.1, 0.2, 0.4, 0.8)     # s, between tries when another program has a file open
_READ_WAITS   = (0.02, 0.05, 0.1, 0.15)        # the same for collection.json: the window may be waiting
_CHUNK        = 1 << 20
# Files copied at the same time.  Most of the time goes into opening and closing
# them, where a virus scanner has a look at each.
_COPIERS      = 6
_LARGE        = 3 << 19                # bytes; from here on one after the other: a hard disk, going to
                                       # and fro between them, reads 2 MB files a third slower
_same_name    = threading.Lock()       # for copies named after their content: only then is the name known
_SPACE_MARGIN = 200 * 1024 * 1024      # left free on the disk a collection is on

# Written as words so the file can be read, and edited, without this program.
_STATUS_WORDS = ('unread', 'active', 'done')

# What a collection is for, and what is entered for each of its studies then:
# one line, several, or one of the words given.  Kept per collection, unlike
# memo and tags: a study can be 'control' in one and a teaching case in another.
# The teaching fields are those of RSNA's MIRC teaching files.
PURPOSES = ('general', 'research', 'teaching')
LINE, TEXT = 'line', 'text'
FIELDS = {
    'research': {
        'subject': LINE, 'group': LINE, 'timepoint': LINE,
        'decision': ('include', 'exclude'), 'reason': LINE},
    'teaching': {
        'title': LINE, 'history': TEXT, 'findings': TEXT, 'diagnosis': LINE,
        'differential': TEXT, 'discussion': TEXT,
        'level': ('primary', 'intermediate', 'advanced'),
        'category': ('neuro', 'chest', 'cardiovascular', 'breast', 'gastrointestinal',
                     'genitourinary', 'musculoskeletal', 'pediatric', 'interventional',
                     'ultrasound', 'nuclear', 'other')},
}
FIELD_KINDS = {field: kind for fields in FIELDS.values() for field, kind in fields.items()}


# ─────────────────────────────────────────────────────────────
#  Names
# ─────────────────────────────────────────────────────────────
def _hash(text, n):
    return hashlib.sha1(str(text).encode('utf-8', 'replace')).hexdigest()[:n]


def safe_name(text, limit):
    """`text` as part of a file name on Windows ('' when nothing is left).

    Dots go too: 'CON.1' is the device CON to Windows, a trailing dot is
    dropped by it, and a leading one would hide the folder from the index."""
    s = unicodedata.normalize('NFC', str(text or ''))
    s = ''.join(' ' if (c in '<>:"/\\|?*.' or not c.isprintable()) else c for c in s)
    return re.sub(r'\s+', ' ', s).strip()[:limit].strip()


def collection_dir_name(name):
    s = safe_name(name, 40)
    if re.fullmatch(r'(?i)con|prn|aux|nul|com\d|lpt\d', s):
        s += '_'
    return s


def sub_dir_name(name):
    """The folder of a sub-collection; '' when nothing is left of the name."""
    s = safe_name(name, 24)
    if re.fullmatch(r'(?i)con|prn|aux|nul|com\d|lpt\d|annotations', s):
        s += '_'
    return s


def can_be_a_folder(name):
    """Whether Windows takes this name as it is, and the index would look into it."""
    return bool(name) and len(name) <= 100 and name[0] != '.' and name[-1] not in '. ' and not any(
        c in '<>:"/\\|?*' or not c.isprintable() for c in name) and not re.fullmatch(
        r'(?i)con|prn|aux|nul|com\d|lpt\d', name.split('.')[0].strip())


def study_dir_name(patient_name, patient_id, study_date, study_uid):
    who = safe_name(patient_name, 24) or safe_name(patient_id, 24) or 'study'
    return '_'.join(x for x in (who, study_date, _hash(study_uid, 8)) if x)


def is_dir_of(name, patient_name, patient_id, study_uid):
    """Whether a study's folder can be this patient's: study_dir_name has put the patient
    into its name.  One that somebody has renamed says nothing."""
    made = re.fullmatch(rf'(.*)_{_hash(study_uid, 8)}(_\d+)?', name)
    who = safe_name(patient_name, 24) or safe_name(patient_id, 24) or 'study'
    return made is None or re.fullmatch(re.escape(who) + r'(_\d{8})?', made[1]) is not None


def series_dir_name(number, description, series_uid):
    num = '' if number is None else f"{number:04d}"
    return '_'.join(x for x in (num, safe_name(description, 20), _hash(series_uid, 8)) if x)


def file_name(sop_uid):
    return _hash(sop_uid, 20) + '.dcm'


def name_by_content(path):
    """That of a copy without a SOP UID, or with one that other images have, too."""
    sha = hashlib.sha1()
    with open(path, 'rb') as f:
        while chunk := f.read(_CHUNK):
            sha.update(chunk)
    return sha.hexdigest()[:20] + '.dcm'


def synced_folder(path):
    """Whether `path` is kept in sync with a cloud service.  Windows often puts
    Documents inside OneDrive; copies of patient images would be uploaded."""
    p = os.path.normcase(os.path.abspath(path)).rstrip('\\/') + os.sep
    for var in ('OneDrive', 'OneDriveCommercial', 'OneDriveConsumer'):
        base = os.environ.get(var)
        if base and p.startswith(os.path.normcase(os.path.abspath(base)).rstrip('\\/') + os.sep):
            return True
    parts = [x.casefold() for x in re.split(r'[\\/]+', p) if x]
    return any(x.startswith(('onedrive', 'dropbox', 'google drive', 'googledrive',
                             'iclouddrive', 'icloud drive', 'com~apple~clouddocs'))
               for x in parts)


# ─────────────────────────────────────────────────────────────
#  collection.json
# ─────────────────────────────────────────────────────────────
class DamagedManifest(ValueError):
    ctype = ''                           # of _type_in


class ManifestChanged(OSError):
    """Another PC has written collection.json since it was read."""


class OtherCollection(OSError):
    """The folder holds another collection by now than the one that was listed."""


def set_of(ctype):
    """The set id of an anonymised collection ('anonymized:<id>'), else ''."""
    kind, _sep, set_id = str(ctype or '').partition(':')
    return set_id if kind == 'anonymized' else ''


def new_manifest(name, ctype='general', purpose=None):
    return {'format': _FORMAT_ANONYMOUS if set_of(ctype) else _FORMAT,
            'version': _VERSION, 'name': name, 'type': ctype,
            **({'purpose': purpose} if purpose else {}),
            'created': time.strftime('%Y-%m-%dT%H:%M:%S'), 'studies': {}}


def purpose_of(man):
    """What the collection is for, '' where the file does not say (v4.5)."""
    purpose = man.get('purpose')
    return purpose if isinstance(purpose, str) else ''


def load_manifest(folder):
    """-> (contents, digest), or (None, '') when the folder has none.

    Raises OSError when it cannot be read and DamagedManifest when it is not
    what it should be, so that neither is mistaken for 'no manifest' and
    written over."""
    def read():
        with open(os.path.join(folder, MANIFEST), 'rb') as f:
            return f.read()
    try:
        raw = when_free(read, waits=_READ_WAITS)
    except FileNotFoundError:
        return None, ''
    try:
        data = json.loads(raw.decode('utf-8-sig'))
        if not isinstance(data, dict):
            raise ValueError
        anonymous = bool(set_of(data.get('type')))
        if data['format'] != (_FORMAT_ANONYMOUS if anonymous else _FORMAT):
            raise ValueError
        studies = data.setdefault('studies', {})
        if not isinstance(studies, dict) or not all(
                isinstance(e, dict) for e in studies.values()):
            raise ValueError
    except (ValueError, KeyError, TypeError):
        exc = DamagedManifest(MANIFEST)
        exc.ctype = _type_in(raw)
        raise exc from None
    return data, hashlib.sha1(raw).hexdigest()


def _type_in(raw):
    """The type of the collection that a damaged collection.json is of, as far as it still
    says: '' if it does not.  'anonymized' when only that much is left of it."""
    def value(key):
        m = re.search(rb'"%s"\s*:\s*"([^"\\]{1,100})"' % key, raw)
        return m[1].decode('utf-8', 'replace') if m else ''
    ctype, form = value(b'type'), value(b'format')
    if form == _FORMAT_ANONYMOUS and not set_of(ctype):
        return 'anonymized'
    return ctype or ('general' if form == _FORMAT else '')


def write_whole(folder, name, raw, ready=lambda: None):
    """Write a file in one step: under its name it is always whole.
    ready() is called right before it gets that, and can raise an OSError."""
    tmp = os.path.join(folder, f"{_PART}{RUN}.json")
    try:
        with open(tmp, 'wb') as f:
            f.write(raw)
            f.flush()
            os.fsync(f.fileno())
        ready()
        when_free(os.replace, tmp, os.path.join(folder, name))
    except OSError:
        remove_quietly(tmp)             # or the next one written takes its place
        raise


def save_manifest(folder, data, read=None):
    """Replace collection.json in one step -> digest of what was written.
    read: the digest of what `data` was made from.  If the file is another one by
    now it is left alone, and ManifestChanged raised: that is to be read first."""
    raw = json.dumps(data, ensure_ascii=False, indent=1).encode('utf-8')

    def unchanged():
        try:
            with open(os.path.join(folder, MANIFEST), 'rb') as f:
                now = hashlib.sha1(f.read()).hexdigest()
        except FileNotFoundError:
            now = ''
        if now != read:
            raise ManifestChanged(errno.EAGAIN, "collection.json has changed")
    write_whole(folder, MANIFEST, raw, *(() if read is None else (unchanged,)))
    return hashlib.sha1(raw).hexdigest()


def set_manifest_aside(folder):
    """Keep a damaged collection.json under another name."""
    path = os.path.join(folder, MANIFEST)
    os.replace(path, f"{path}{DAMAGED}{time.strftime('%Y%m%d-%H%M%S')}")


def is_collection(folder):
    try:
        return load_manifest(folder)[0] is not None
    except (OSError, ValueError):
        return False


def collections_in(folder):
    """What a folder the user points at stands for -> (collections, whether
    there is anything else in it worth registering).

    The folder itself when it is a collection; otherwise the collections
    directly inside it, which is how they are kept.  Only the first few hundred
    entries are looked at: this runs while the user waits, and a network folder
    with thousands of patients is not where collections are kept."""
    if is_collection(folder):
        return [folder], False
    found, others = [], False
    try:
        with os.scandir(folder) as it:
            for n, e in enumerate(it):
                if n >= 300:
                    others = True
                    break
                if e.name.startswith('.'):
                    continue
                if e.is_dir(follow_symlinks=False) and is_collection(e.path):
                    found.append(e.path)
                elif not is_clutter(e.name):
                    others = True
    except OSError:
        return [], True
    return sorted(found), others or not found


def is_inner(path):
    """Whether this names a folder in the collection that the index looks into, and
    nothing outside it.  (By the name: see leads_out.)"""
    return isinstance(path, str) and all(
        part and part[0] != '.' and not re.search(r'[\\:\x00-\x1f]', part) for part in path.split('/'))


# What Windows has for a folder that is somewhere else: a symbolic link, a junction.
# (Not every reparse point: the folders in OneDrive are some as well.)
_LINKS = (0xA000000C, 0xA0000003)


def is_link(about):
    """Whether os.lstat is that of a link to a folder or file.  A junction is not one for
    os.path.islink, and os.walk and DirEntry.is_dir go into it as into any folder."""
    return stat.S_ISLNK(about.st_mode) or getattr(about, 'st_reparse_tag', 0) in _LINKS


def leads_out(folder, path):
    """Whether `path` in a collection comes to a place that is not the collection's:
    through a link, or into another collection.  What is written there would get
    past the rules of that one, and what is taken away would be somebody else's.
    To be asked before anything on the disk is changed."""
    for part in path.split('/'):
        folder = os.path.join(folder, part)
        try:
            about = os.lstat(folder)
        except FileNotFoundError:
            return False                         # nothing there yet, nor below it
        if is_link(about) or os.path.lexists(os.path.join(folder, MANIFEST)):
            return True
    return False


def is_gone(folder, path):
    """Whether there is nothing at `path` in a collection any more.  Not said of what is
    behind a link, which is not looked at: its drive may just be away."""
    for part in path.split('/'):
        folder = os.path.join(folder, part)
        try:
            if is_link(os.lstat(folder)):
                return False
        except (FileNotFoundError, NotADirectoryError):
            return True
        except OSError:
            return False
    return False


def own_folders(folder):
    """(path, names of its files) of a folder and of those below it, not through links
    and not in another collection that is in there: what is there is not ours to clean
    up.  A folder comes before those in it."""
    def is_own(path):
        try:
            return not is_link(os.lstat(path))
        except OSError:
            return False
    if is_own(folder):
        for d, subdirs, names in os.walk(folder):
            if d != os.fspath(folder) and any(n.lower() == MANIFEST for n in names):
                subdirs[:] = []
                continue
            subdirs[:] = [n for n in subdirs if is_own(os.path.join(d, n))]
            yield d, names


def _outside():
    return OSError(errno.EPERM, "the folder is a link, or another collection")


def keep_in(folder, path):
    """OSError when leads_out()."""
    if leads_out(folder, path):
        raise _outside()


def series_of(entry):
    """{folder: series UID} of a study without UIDs, for which this library made them."""
    series = entry.get('series')
    return series if isinstance(series, dict) else {}


def patients_of(entry):
    """[(ID, name, birth date)] of whom those files are, in each way it is written there."""
    patients = entry.get('patients')
    return [tuple(who) for who in patients if isinstance(who, list) and len(who) == 3
            and all(isinstance(x, str) for x in who)] if isinstance(patients, list) else []


def images_of(entry):
    """{folder: {name: hv_marks.content_id}} of a few images of each of those series.  None of
    one that is being copied; up to v4.9.6 there was no such thing."""
    images = entry.get('images')
    return {sdir: few for sdir, few in images.items() if isinstance(few, dict)} if isinstance(images, dict) else {}


def entry_dir(entry):
    """The study's folder from its entry, in a sub-collection 'sub/study', or '' if
    that is not a folder in the collection (the file can be edited by hand)."""
    d = entry.get('dir')
    return d if is_inner(d) else ''


# ── sub-collections ──────────────────────────────────────────
# Folders in the collection that hold studies, or further ones.  They share all
# that the collection has: collection.json, the purpose, the numbers of
# de-identified copies.  A study is in one place of a collection only.
# In collection.json: 'folders': {'path/of/it': {'name': as it is shown}}.
# (v4.9.6 keeps that, but does not know it: see Library.sync_collection.)
# That file can be edited by hand, and by other versions: a path there is only
# taken for one when is_sub().
SUB_DEPTH = 3              # how deep they go
_SUB_ROOM = 147            # characters for the path of one: 260 less what a copy in it needs


def is_sub(path):
    """Whether a sub-collection can have this path."""
    return is_inner(path) and path.count('/') < SUB_DEPTH and path.split('/')[0].lower() != 'annotations'


def folders_of(man):
    """{path: name} of the sub-collections, the ones above always there too."""
    given, out = man.get('folders'), {}
    for path, about in (given.items() if isinstance(given, dict) else ()):
        if is_sub(path):
            name = about.get('name') if isinstance(about, dict) else None
            for above in reversed(paths_above(path)):
                out.setdefault(above, above.rpartition('/')[2])
            out[path] = name if isinstance(name, str) and name.strip() else path.rpartition('/')[2]
    return out


def folders_to(man, folders):
    """Write {path: name} into collection.json's contents."""
    old = man.get('folders')
    old = old if isinstance(old, dict) else {}
    if folders or old:
        man['folders'] = {path: {**(old[path] if isinstance(old.get(path), dict) else {}), 'name': name}
                          for path, name in sorted(folders.items())}


def merge_folders(base, mine, theirs):
    """As merge_user, for the sub-collections."""
    base, out = base or {}, {}
    for path in dict.fromkeys((*mine, *theirs)):
        b, m, t = (side.get(path) for side in (base, mine, theirs))
        new = m if m == t or t == b else t if m == b else m or t
        if new:
            out[path] = new
    for path in list(out):                       # nothing without the one above it
        for above in paths_above(path):
            out.setdefault(above, above.rpartition('/')[2])
    return out


def paths_above(path):
    """'a/b/c' -> ['a/b', 'a']"""
    out = []
    while '/' in path:
        path = path.rpartition('/')[0]
        out.append(path)
    return out


def sub_fits(folder, path):
    """Whether copies in this sub-collection have paths that Windows can open."""
    return len(os.path.join(folder, *path.split('/'))) <= _SUB_ROOM


NO_ENTRY = (0, 0, '', '', None)      # status, star, memo, tags, open time of an untouched study


def has_user_part(entry):
    """False for a study that was only copied in: that says nothing about its
    memo, while an empty memo does."""
    return any(k in entry for k in ('status', 'flagged', 'memo', 'tags', 'opened'))


def entry_to_user(entry):
    """(status, flagged, memo, tags, opened_at) from a study's entry."""
    word = entry.get('status')
    tags = entry.get('tags') or []
    opened = entry.get('opened')
    return (_STATUS_WORDS.index(word) if word in _STATUS_WORDS else 0,
            1 if entry.get('flagged') else 0,
            str(entry.get('memo') or ''),
            ', '.join(str(t) for t in tags) if isinstance(tags, list) else str(tags),
            opened if isinstance(opened, (int, float)) and not isinstance(opened, bool) else None)


def user_to_entry(entry, user):
    """Write (status, flagged, memo, tags, opened_at) into a study's entry."""
    status, flagged, memo, tags, opened = user
    entry['status'] = _STATUS_WORDS[status] if 0 <= status < len(_STATUS_WORDS) else 'unread'
    entry['flagged'] = bool(flagged)
    entry['memo'] = memo
    entry['tags'] = [t.strip() for t in tags.split(',') if t.strip()]
    entry['opened'] = opened


def merge_user(base, mine, theirs):
    """One study's (status, flagged, memo, tags, opened_at) when it may have
    been edited both here and in the collection's file since the two agreed on
    `base` (None if they never did).

    The side that changed something wins.  Where both did, nothing typed is
    lost: both memos, and the tags of both less those either side removed."""
    base = base or NO_ENTRY
    out = []
    for field, b, m, t in zip(('status', 'flagged', 'memo', 'tags', 'opened'), base, mine, theirs):
        if m == t or t == b:
            out.append(m)
        elif m == b:
            out.append(t)
        elif field == 'memo':
            out.append(t if m in t else m if t in m else f"{m}\n{t}")
        elif field == 'tags':
            bs, ms, ts = ([x.strip() for x in s.split(',') if x.strip()] for s in (b, m, t))
            out.append(', '.join(x for x in dict.fromkeys(ms + ts)
                                 if x not in bs or (x in ms and x in ts)))
        else:
            out.append(max(x for x in (m, t) if x is not None))
    return tuple(out)


def fields_of(entry):
    """{field: text} from a study's entry; None where it has no fields at all,
    which does not mean that they were emptied."""
    fields = entry.get('fields')
    if not isinstance(fields, dict):
        return None
    return {k: v for k, v in fields.items() if isinstance(v, str) and v}


def fields_to_entry(entry, fields):
    """Write {field: text} into a study's entry.  What is not text there was
    not written by this version, and stays."""
    old = entry.get('fields')
    other = {k: v for k, v in old.items() if not isinstance(v, str)} if isinstance(old, dict) else {}
    entry['fields'] = {**{k: fields[k] for k in FIELD_KINDS if k in fields},      # in this order
                       **other, **fields}


def merge_fields(base, mine, theirs):
    """As merge_user, for the fields.  Where both sides changed one, both texts
    are kept; of two choices, the one made here."""
    base, out = base or {}, {}
    for field in dict.fromkeys((*mine, *theirs)):
        b, m, t = (side.get(field, '') for side in (base, mine, theirs))
        kind = FIELD_KINDS.get(field, LINE)
        if m == t or t == b:
            new = m
        elif m == b:
            new = t
        elif isinstance(kind, tuple):
            new = m or t
        else:
            between = '\n' if kind == TEXT else ' / '
            new = t if m in t else m if t in m else m + between + t
        if new:
            out[field] = new
    return out


# ─────────────────────────────────────────────────────────────
#  Copying
# ─────────────────────────────────────────────────────────────
def remove_quietly(path):
    try:
        os.remove(path)
    except OSError:
        pass


def when_free(act, *args, waits=_HELD_WAITS):
    """act(*args), tried again for a second and a half while access is refused.

    On Windows a file cannot be renamed, read or deleted while another program
    has it open and does not allow that; virus scanners, backup and sync
    clients open files that have just been written, for a moment."""
    for pause in waits:
        try:
            return act(*args)
        except PermissionError:
            time.sleep(pause)
    return act(*args)


def there_now(path):
    """What tells a file from another that has come to be in its place, or None: there is none."""
    try:
        now = os.stat(path)
        return now.st_dev, now.st_ino, now.st_size, now.st_mtime_ns
    except OSError:
        return None


def give_name(part, path, was):
    """A finished file gets its name -> what it is called.  was: there_now() when the user chose the
    name, and agreed to replace what there was.  Anything else that is there by now stays, and this
    one is called "name (2)"."""
    (name, ending), n = os.path.splitext(path), 1

    def put(goal):
        """-> whether it has that name now.  Looks again each time: it can be waited for."""
        now = there_now(goal)
        if now is not None and not (n == 1 and now == was):
            return False
        try:
            (_rename if now is None else os.replace)(part, goal)
            return True
        except FileExistsError:
            return False
    while True:
        goal = path if n == 1 else f'{name} ({n}){ending}'
        if when_free(put, goal):
            return goal
        n += 1


def _rename(part, goal):
    """os.rename, but FileExistsError everywhere, as on Windows, if the name has been taken."""
    if sys.platform != 'win32':
        try:
            os.link(part, goal)
            remove_quietly(part)
            return
        except FileExistsError:
            raise
        except OSError:                         # a file system without links
            pass
    os.rename(part, goal)


def take_away(part):
    """Delete a file that was not finished -> its path if another program does not let go of it, else ''."""
    try:
        when_free(os.remove, part)
    except FileNotFoundError:
        pass
    except OSError:
        return part
    return ''


def part_name(folder, run=RUN):
    """Where a file is written before it gets its name.  run: RUN of the
    program itself; its worker processes have another one of their own.
    Hardly longer than the final name: Windows counts the whole path."""
    return os.path.join(folder, f"{_PART}{run}{os.getpid():x}-{next(_part_no):x}.part")


def drop_parts(folder):
    """Delete what this run of the program left half-written in `folder`
    -> the paths of what another program does not let go."""
    left = [os.path.join(d, n) for d, files in own_folders(folder) for n in files
            if n.startswith(_PART + RUN)]
    for pause in (*_HELD_WAITS, 0):
        for path in left:
            remove_quietly(path)
        left = [p for p in left if os.path.exists(p)]
        if not left:
            break
        time.sleep(pause)
    return left


def is_part(name):
    return name.startswith(_PART)


def drop_leftover(path, over=False):
    """Delete a half-written copy.  Unless it is known that the writing is over
    it has to be a day old: another PC may be copying into the folder."""
    try:
        if is_part(os.path.basename(path)) and (
                over or time.time() - os.path.getmtime(path) > 86400):
            os.remove(path)
    except OSError:
        pass


def files_below(folder, top):
    """{path: (its os.stat, where it is)} of all files in the folder `top` of `folder`;
    the paths relative to `folder` and with '/'.  OSError when one of the folders cannot
    be looked into, or leads out: what is in there is not known, which is not the
    same as nothing.  (Out of the listing: no question for each file on Windows.)"""
    keep_in(folder, top)
    out, stack = {}, [top]
    while stack:
        above = stack.pop()
        with os.scandir(os.path.join(folder, *above.split('/'))) as there:
            for e in there:
                rel, about = f'{above}/{e.name}', e.stat(follow_symlinks=False)
                if e.name.lower() == MANIFEST or is_link(about) and e.is_dir():
                    raise _outside()
                if e.is_dir():
                    stack.append(rel)
                else:
                    out[rel] = about, e.path
    return out


def drop_empty_dirs(folder):
    """Remove `folder` and the folders in it as far as they are empty."""
    for d, _files in reversed(list(own_folders(folder))):
        try:
            os.rmdir(d)
        except OSError:
            pass


class SourceError(Exception):
    """This one file could not be read; the others may be fine."""


def _asked(is_cut, raw):
    """is_cut() of a file that is open already, from its beginning."""
    raw.seek(0)
    f = io.BufferedReader(raw)
    try:
        return is_cut(f)
    finally:
        f.detach()                               # or it would close the file


def _is_start_of(copy, original):
    """Whether a file is another one cut short, byte for byte."""
    try:
        with open(copy, 'rb') as a, open(original, 'rb') as b:
            while part := a.read(65536):
                if part != b.read(len(part)):
                    return False
            return bool(b.read(1))
    except OSError:
        return False


def copy_file(src, folder, name, run=RUN, known=None, over=False, is_cut=None):
    """Copy src into folder under `name`, or under the hash of its content
    when name is None -> True if a file was added, False if it was there.
    over: replace the one that is there.

    The copy is written under a temporary name and renamed when it is
    complete: a file with its final name is always whole.  Attributes are not
    copied, or files from a CD would come out read-only.
    run: as for part_name.  SourceError when it is `src` that gives trouble.
    known: its size in the index.  With another one it is another file by now, or
    not a whole one, which would keep the place of the image for good.
    is_cut(open file): whether it is one that lacks its end; then it is not copied."""
    tmp = part_name(folder, run)
    sha = None if name else hashlib.sha1()
    size, chunk = 0, memoryview(bytearray(_CHUNK))
    try:
        try:
            fin = open(src, 'rb', buffering=0)
        except OSError as exc:
            raise SourceError(str(exc.errno)) from None
        with fin, open(tmp, 'wb') as fout:
            while True:
                try:
                    n = fin.readinto(chunk)
                except OSError as exc:
                    raise SourceError(str(exc.errno)) from None
                if not n:
                    break
                if sha is not None:
                    sha.update(chunk[:n])
                size += n
                fout.write(chunk[:n])
            try:
                expected = os.fstat(fin.fileno()).st_size
                cut = is_cut is not None and _asked(is_cut, fin)
            except OSError as exc:
                raise SourceError(str(exc.errno)) from None
        if size != expected or not size or known not in (None, size) or cut:
            raise SourceError('incomplete')
        final = os.path.join(folder, name or sha.hexdigest()[:20] + '.dcm')
        with contextlib.nullcontext() if name else _same_name:
            if not over and os.path.exists(final):
                return False
            when_free(os.replace, tmp, final)
        return True
    finally:
        remove_quietly(tmp)


def is_clutter(name):
    """Files that come and go without anyone putting them there."""
    return (name.lower() in ('desktop.ini', 'thumbs.db', '.ds_store')
            or is_part(name))


def _present(plan, root):
    """Copies of this study that are in the collection already -> ({file name: (size,
    path)}, {SOP instance UID: path}).  Looked up on disk, not in the index: files may
    have been deleted since the last scan.  OSError when its folder leads out."""
    names = {}
    if plan['dir'] and os.path.lexists(os.path.join(root, plan['dir'])):
        for rel, (about, path) in files_below(root, plan['dir']).items():
            n = rel.rpartition('/')[2]
            names[n] = about.st_size, path
            if is_part(n):
                drop_leftover(path, over=n.startswith(_PART + RUN))
    return names, {sop: path for sop, path in plan['have'] if os.path.exists(path)}


def new_result():
    """What a copy job reports.  'error' is None, 'space' or the text of what
    stopped it; 'left' the half-written files that could not be deleted."""
    return {'new': 0, 'old': 0, 'failed': 0, 'cancelled': False, 'error': None,
            'need': 0, 'free': 0, 'left': []}


def missing_files(root, plans, res, is_cancelled, same=lambda path, file: True):
    """-> [(plan, those of its files that are not in the collection yet)].

    A copy that came in after the plan was made can be of another image with the same
    UID, from another folder.  same(path, file) tells; if it is not, the file goes in
    by its content, as in Library.copy_plan.  If that cannot be told (None) the file has
    failed: to say that it is there would be wrong if it is not.  One that is only the
    beginning of its original is not a copy: file['over'] is where to put the whole one."""
    def lacks(file, names, sops):
        sop = file['sop']
        size, path = names.get(file_name(sop), (None, None)) if sop else (None, None)
        is_it = True
        if sop in sops:
            path = sops[sop]
            size = names.get(os.path.basename(path), (None,))[0]
        elif path and (is_it := same(path, file)) is False:
            file['sop'] = None                                   # for who carries the annotations too
            if 'source_sop' in file:
                file['source_sop'] = None
            return file
        if not path:
            return file
        if (size is not None and size < (file['size'] or 0) and 'source_sop' not in file
                and _is_start_of(path, file['path'])):
            return {**file, 'over': path}
        if is_it is None:
            unknown.append(file)
        return None
    todo = []
    for plan in plans:
        if is_cancelled():
            res['cancelled'] = True
            break
        there, unknown = _present(plan, root), []
        files = [f for f in (lacks(f, *there) for f in plan['files']) if f]
        res['old'] += len(plan['files']) - len(files) - len(unknown)
        res['failed'] += len(unknown)
        res['need'] += sum(f['size'] or 0 for f in files)
        todo.append((plan, files))
    return todo


def has_room(root, res, total):
    res['free'] = shutil.disk_usage(root).free
    if total and res['need'] + _SPACE_MARGIN > res['free']:
        res['error'] = 'space'
    return not res['error']


def stop_reason(exc):
    """What stopped a copy on the collection's side: disk full, write-protected,
    unplugged.  strerror only: the exception's own text holds the path, and
    with it the patient's name."""
    return ('space' if exc.errno in (errno.ENOSPC, getattr(errno, 'EDQUOT', -1))
            else exc.strerror or type(exc).__name__)


def copy_studies(root, plans, register, is_cancelled=lambda: False, progress=None,
                 same=lambda path, file: True, is_cut=None):
    """Copy the planned studies (Library.copy_plan) into the collection `root`.
    same: as for missing_files.  is_cut: as for copy_file.

    register(plan) is called before a study's first file is written, to enter
    it in collection.json.  Returns new_result() filled in.  What was copied
    until an error stays, and copying the same studies again completes them.

    Several files at a time, on threads: with one after the other the disks wait
    for the program.  Not so with large ones, which take turns.  All have ended
    when this returns."""
    res = new_result()
    folders = []
    try:
        todo = missing_files(root, plans, res, is_cancelled, same)
    except OSError as exc:
        return {**res, 'error': stop_reason(exc)}
    total = sum(len(files) for _p, files in todo)
    done, dropped = 0, False
    if progress:
        progress(0, total)
    made, running, stop, large = set(), deque(), threading.Event(), threading.Lock()

    def copy_one(size, over, *what):
        """-> as copy_file, or None: none is begun once the copying has to stop."""
        with large if (size or 0) >= _LARGE else contextlib.nullcontext():
            if is_cancelled():
                stop.set()
            if stop.is_set():
                return None
            try:
                return copy_file(*what, RUN, size, over, is_cut)
            except OSError:
                stop.set()
                raise

    def finish(least):
        """Take in what the oldest copies came to, until only `least` are left."""
        nonlocal done, dropped
        while len(running) > least:
            try:
                added = running.popleft().result()
                if added is None:               # by the user, or by an error in a later one
                    dropped = True
                    continue
                res['new' if added else 'old'] += 1
            except SourceError:
                res['failed'] += 1
            except OSError as exc:              # the others may still end well: they count
                res['error'] = res['error'] or stop_reason(exc)
            done += 1
            if progress and not res['error']:
                progress(done, total)

    def copies():
        """The copies to make, each when its turn comes; its folder is there then."""
        for plan, files in todo:
            if files:           # the folder first: an entry without one is taken for a leftover
                keep_in(root, plan['dir'])
                folders.append(os.path.join(root, plan['dir']))
                os.makedirs(folders[-1], exist_ok=True)
                register(plan)
            for f in files:
                if 'over' in f:
                    keep_in(root, os.path.relpath(os.path.dirname(f['over']), root).replace(os.sep, '/'))
                    yield f['size'], True, f['path'], *os.path.split(f['over'])
                    continue
                folder = os.path.join(root, plan['dir'], f['dir'])
                if folder not in made:
                    keep_in(root, f"{plan['dir']}/{f['dir']}")
                    os.makedirs(folder, exist_ok=True)
                    made.add(folder)
                yield f['size'], False, f['path'], folder, file_name(f['sop']) if f['sop'] else None
    try:
        if res['cancelled'] or not has_room(root, res, total):
            return res
        with ThreadPoolExecutor(_COPIERS, thread_name_prefix='copy-file') as pool:
            try:
                for what in copies():
                    running.append(pool.submit(copy_one, *what))
                    finish(2 * _COPIERS)
                    if stop.is_set():
                        break
            except BaseException:       # of a folder, or register(): what waits is not to begin
                stop.set()
                raise
            finally:
                finish(0)
        res['cancelled'] = dropped and not res['error']
    except OSError as exc:
        res['error'] = res['error'] or stop_reason(exc)
    finally:
        for folder in folders:
            res['left'] += drop_parts(folder)
    return res
