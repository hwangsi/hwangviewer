"""Local study library: a SQLite index of the DICOM studies in registered folders.

Qt-free, so it can be tested without a display and its header reader can run
in the viewer's worker processes.

How it is put together
  * A *root* is a folder the user registered.  Its files are indexed where
    they are and never modified, moved or deleted.
  * A *collection* is a root too (kind 'collection'), but one this program
    made: it holds copies of studies (hv_collection).  It may lie inside a
    registered folder; scanning that folder leaves it out.  One that only takes
    de-identified copies has the kind 'anonymized': v4.4.0, which knows nothing
    of them, treats that as a folder and does not copy originals into it.
  * `file` has one row per file path (not per SOP instance), so the same study
    may sit in several roots.  Files that turned out not to be DICOM are kept
    too (series_id NULL) so a rescan does not read them again.
  * A `series` is one of a study: some programs that de-identify give two
    patients series with the same UID.  Where the study's is the same as well
    they are one study; file.patient tells, and the list says so (_people).
  * `study`, `series`, `file` and `study_root` are a cache: a rescan rebuilds
    them.  What the user entered (status, star, memo, tags) is in `study_user`,
    keyed by StudyInstanceUID, and survives a rebuild.
  * `study_fields` holds what was entered in the fields of a research or a
    teaching collection (hv_collection.FIELDS), per collection and study.  Like
    status and memo it is in collection.json as well; sync_collection keeps the
    two in step.
  * `anon_set` and `anon_study` say which patient is which number in the
    collections of de-identified copies (hv_anonymize).  They are nowhere else:
    not in the collection's folder, and no rescan can bring them back.
  * `mark` holds the annotations on images and the key images (hv_marks), by SOP
    instance UID: whichever copy of an image is opened, they are on it.  A
    collection has those of its studies in files of its own (_sync_marks).
    `anon_mark` says which of them have been carried to de-identified copies.
  * Saved filters of the study list are in `meta` (see Library.filters).
  * A rescan only reads files whose size or modification time changed.

One connection per thread.  The scanner thread does the bulk writes in short
transactions; the GUI thread reads and writes the small user edits.
"""

import contextlib
import errno
import hashlib
import itertools
import json
import os
import re
import secrets
import shutil
import sqlite3
import tempfile
import threading
import time
import warnings
from collections import deque
from concurrent.futures import wait
from datetime import datetime

from hv_dicom import pydicom, _is_image_header, _NON_DICOM_EXTS, _NON_DICOM_NAMES, _tag
import hv_anonymize as hva
import hv_collection as hvc
import hv_export as hve
import hv_marks as hvm

# 2: study_root.subdir.  3: a series is one of a study; it was known by its UID
# alone, and two patients can have series with the same one.  Also file.patient
# and study_root.patients.
SCHEMA_VERSION = 3
_CAN_UPGRADE = ('1', '2')       # what _upgrade makes the present layout of, without reading all files again

# A library file with this name next to the program is used instead of the
# per-user one, so the program, its library and (optionally) the DICOM folders
# can travel together on a removable drive.
PORTABLE_NAME = 'HwangViewer-library.db'

STATUS_UNREAD = 0      # never opened
STATUS_ACTIVE = 1      # opened, not finished
STATUS_DONE   = 2

_BATCH          = 32     # files per worker task: short, so a study the user opens is not kept waiting
_EXPORT_TMP, _ALIVE = 'hv-export-', 'alive'     # its folder in Temp; the file that shows it is at work
_POOL_MIN_FILES = 64     # fewer changed files than this are read in the scanning thread
_ANON_BATCH     = 8      # files per worker task when making de-identified copies
_FLUSH_EVERY    = 400    # rows per write transaction (keeps the write lock short)
_NOTIFY_EVERY   = 2000   # files between "the list changed" notifications during a long scan

_INDEX_TABLES = ('file', 'series', 'study', 'study_root')

_SCHEMA = """
CREATE TABLE IF NOT EXISTS root(
    id        INTEGER PRIMARY KEY,
    kind      TEXT    NOT NULL DEFAULT 'folder',
    path      TEXT    NOT NULL UNIQUE,
    name      TEXT    NOT NULL,
    ctype     TEXT,
    added_at  REAL,
    last_scan REAL,
    n_files   INTEGER NOT NULL DEFAULT 0,
    rel       TEXT,
    purpose   TEXT);
CREATE TABLE IF NOT EXISTS study_user(
    study_uid TEXT PRIMARY KEY,
    status    INTEGER NOT NULL DEFAULT 0,
    flagged   INTEGER NOT NULL DEFAULT 0,
    comment   TEXT    NOT NULL DEFAULT '',
    tags      TEXT    NOT NULL DEFAULT '',
    opened_at REAL);
CREATE TABLE IF NOT EXISTS study(
    study_uid    TEXT PRIMARY KEY,
    patient_name TEXT, patient_id TEXT, birth_date TEXT, sex TEXT, age TEXT,
    study_date   TEXT, study_time TEXT, description TEXT, accession TEXT,
    institution  TEXT, referring TEXT, added_at REAL);
CREATE TABLE IF NOT EXISTS series(
    id          INTEGER PRIMARY KEY,
    study_uid   TEXT NOT NULL,
    series_uid  TEXT NOT NULL,
    number      INTEGER, description TEXT, modality TEXT, body_part TEXT,
    UNIQUE(study_uid, series_uid));
CREATE TABLE IF NOT EXISTS file(
    id              INTEGER PRIMARY KEY,
    root_id         INTEGER NOT NULL,
    relpath         TEXT    NOT NULL,
    size            INTEGER,
    mtime_ns        INTEGER,        -- NULL: not certain whose it is, see Library.unread
    sop_uid         TEXT,
    series_id       INTEGER,
    instance_number INTEGER,
    patient         TEXT,           -- [ID, name, birth date]; NULL: not read since version 2.
                                    -- '' for one that is not DICOM: see _NOT_DICOM
    UNIQUE(root_id, relpath));
CREATE INDEX IF NOT EXISTS file_series ON file(series_id, root_id);
CREATE INDEX IF NOT EXISTS file_unread ON file(series_id) WHERE mtime_ns IS NULL;
CREATE TABLE IF NOT EXISTS study_root(
    study_uid TEXT    NOT NULL,
    root_id   INTEGER NOT NULL,
    n_files   INTEGER NOT NULL,
    subdir    TEXT    NOT NULL DEFAULT '',
    patients  TEXT    NOT NULL DEFAULT '',      -- the different file.patient, one per line
    PRIMARY KEY(study_uid, root_id));
CREATE TABLE IF NOT EXISTS study_fields(
    root_id   INTEGER NOT NULL,
    study_uid TEXT    NOT NULL,
    data      TEXT    NOT NULL,
    PRIMARY KEY(root_id, study_uid));
CREATE TABLE IF NOT EXISTS anon_set(
    set_id TEXT PRIMARY KEY,
    prefix TEXT NOT NULL,
    dates  TEXT NOT NULL,
    secret TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS anon_study(
    set_id       TEXT NOT NULL,
    study_uid    TEXT NOT NULL,
    new_uid      TEXT NOT NULL,
    code         TEXT NOT NULL,
    days         INTEGER,
    patient_id   TEXT, patient_name TEXT, birth_date TEXT,
    study_date   TEXT, description  TEXT, accession  TEXT,
    PRIMARY KEY(set_id, study_uid));
CREATE TABLE IF NOT EXISTS mark(
    id        TEXT PRIMARY KEY,
    study_uid TEXT    NOT NULL,
    image     TEXT    NOT NULL,
    frame     INTEGER NOT NULL,
    type      TEXT    NOT NULL,     -- '' = deleted
    changed   INTEGER NOT NULL,
    data      TEXT    NOT NULL);
CREATE INDEX IF NOT EXISTS mark_image ON mark(image);
CREATE INDEX IF NOT EXISTS mark_study ON mark(study_uid);
CREATE TABLE IF NOT EXISTS anon_mark(
    set_id TEXT NOT NULL,
    id     TEXT NOT NULL,
    PRIMARY KEY(set_id, id));
"""

_MARKS = "SELECT id, study_uid, image, frame, type, changed, data FROM mark"
_UPSERT_STUDY = """
INSERT INTO study(study_uid, patient_name, patient_id, birth_date, sex, age, study_date,
                  study_time, description, accession, institution, referring, added_at)
VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
ON CONFLICT(study_uid) DO UPDATE SET
    patient_name=excluded.patient_name, patient_id=excluded.patient_id,
    birth_date=excluded.birth_date, sex=excluded.sex, age=excluded.age,
    study_date=excluded.study_date, study_time=excluded.study_time,
    description=excluded.description, accession=excluded.accession,
    institution=excluded.institution, referring=excluded.referring
"""
_UPSERT_SERIES = """
INSERT INTO series(study_uid, series_uid, number, description, modality, body_part)
VALUES(?, ?, ?, ?, ?, ?)
ON CONFLICT(study_uid, series_uid) DO UPDATE SET
    number=excluded.number, description=excluded.description,
    modality=excluded.modality, body_part=excluded.body_part
"""
# (root id, path, size, time, SOP UID, study UID, series UID, instance number, patient);
# its series is there already
_UPSERT_FILE = """
INSERT INTO file(root_id, relpath, size, mtime_ns, sop_uid, series_id, instance_number, patient)
VALUES(?, ?, ?, ?, ?, (SELECT id FROM series WHERE study_uid=? AND series_uid=?), ?, ?)
ON CONFLICT(root_id, relpath) DO UPDATE SET
    size=excluded.size, mtime_ns=excluded.mtime_ns, sop_uid=excluded.sop_uid,
    series_id=excluded.series_id, instance_number=excluded.instance_number, patient=excluded.patient
"""
# Of those, for a file that is not DICOM and need not be read again.  Up to v4.9.2
# the patient of such a file was NULL, and it may have been one that could not be
# opened just then: those are read once more.
_NOT_DICOM = (None, None, None, None, '')


def _index_rows(root_id, rel, size, mtime_ns, r, now):
    """-> what _UPSERT_STUDY, _UPSERT_SERIES and _UPSERT_FILE take for a record
    of read_index_record."""
    return ((r['study_uid'], r['patient_name'], r['patient_id'], r['birth_date'], r['sex'], r['age'],
             r['study_date'], r['study_time'], r['description'], r['accession'],
             r['institution'], r['referring'], now),
            (r['study_uid'], r['series_uid'], r['series_number'], r['series_desc'], r['modality'], r['body_part']),
            (root_id, rel, size, mtime_ns, r['sop_uid'], r['study_uid'], r['series_uid'], r['instance_number'],
             json.dumps([r['patient_id'], r['patient_name'], r['birth_date']], ensure_ascii=False)))


# For (study UID, folder id).  CROSS JOIN makes SQLite begin with the study: left
# to itself it goes through every file of the folder, for each study again.
_FILES_OF_STUDY = ("FROM series se CROSS JOIN file f ON f.series_id = se.id "
                   "WHERE se.study_uid=? AND f.root_id=?")


# ─────────────────────────────────────────────────────────────
#  Header reading (top-level: runs in the viewer's worker processes)
# ─────────────────────────────────────────────────────────────
_INDEX_TAGS = [
    'SOPClassUID', 'SOPInstanceUID', 'StudyInstanceUID', 'SeriesInstanceUID',
    'PatientName', 'PatientID', 'PatientBirthDate', 'PatientSex', 'PatientAge',
    'StudyDate', 'StudyTime', 'StudyDescription', 'AccessionNumber',
    'InstitutionName', 'ReferringPhysicianName',
    'Modality', 'SeriesNumber', 'SeriesDescription', 'BodyPartExamined',
    'InstanceNumber', 'Rows', 'Columns',
]


def _digits(text, n):
    d = ''.join(c for c in str(text) if c.isdigit())
    return d[:n] if len(d) >= n else ''


def _int(text):
    try:
        return int(float(str(text).strip()))
    except Exception:
        return None


def _person_name(text):
    """'HONG^GIL DONG^^^' -> 'HONG GIL DONG'.  Of several '='-separated
    representations the Hangul one is used if there is one."""
    groups = [g for g in str(text or '').split('=') if g.strip('^ ')]
    if not groups:
        return ''
    pick = next((g for g in groups if any('\uac00' <= c <= '\ud7a3' for c in g)), groups[0])
    return ' '.join(p.strip() for p in pick.split('^') if p.strip())


def _age_text(age, birth, study_date):
    """'058Y' -> '58', '006M' -> '6M'; from the two dates when the tag is empty."""
    a = str(age or '').strip().upper()
    if len(a) >= 2 and a[:-1].isdigit() and a[-1] in 'YMWD':
        n = int(a[:-1])
        return str(n) if a[-1] == 'Y' else f"{n}{a[-1]}"
    if a.isdigit():
        return str(int(a))
    try:
        b = datetime.strptime(birth, '%Y%m%d')
        s = datetime.strptime(study_date, '%Y%m%d')
        years = s.year - b.year - ((s.month, s.day) < (b.month, b.day))
        return str(years) if 0 <= years < 130 else ''
    except Exception:
        return ''


UNOPENED = False                    # in place of a record, like None
_BUSY_WAIT = 15                     # s, for another thread or window that writes to the library


def read_index_record(path_str):
    """The handful of tags the study list needs from one file; None if it is
    not a DICOM image; UNOPENED if that cannot be told, because the file could
    not be opened or read (in use, a drive that is gone, no permission, no memory)."""
    try:
        ds = pydicom.dcmread(path_str, stop_before_pixels=True, force=True,
                             specific_tags=_INDEX_TAGS)
        return index_record(ds) if _is_image_header(ds) else None
    except MemoryError:
        return UNOPENED
    except OSError as exc:
        return None if exc.errno is None else UNOPENED      # (pydicom raises some of its own)
    except Exception:
        return None


def index_record(ds):
    """Those tags of a header, as the study list has them."""
    birth = _digits(_tag(ds, 'PatientBirthDate'), 8)
    study_date = _digits(_tag(ds, 'StudyDate'), 8)
    return {
        'study_uid':       _tag(ds, 'StudyInstanceUID'),      # '' = has none: _SyntheticIds
        'series_uid':      _tag(ds, 'SeriesInstanceUID'),
        'sop_uid':         _tag(ds, 'SOPInstanceUID') or None,
        'patient_name':    _person_name(_tag(ds, 'PatientName')),
        'patient_id':      _tag(ds, 'PatientID'),
        'birth_date':      birth,
        'sex':             _tag(ds, 'PatientSex').upper()[:1],
        'age':             _age_text(_tag(ds, 'PatientAge'), birth, study_date),
        'study_date':      study_date,
        'study_time':      _digits(_tag(ds, 'StudyTime'), 6),
        'description':     _tag(ds, 'StudyDescription'),
        'accession':       _tag(ds, 'AccessionNumber'),
        'institution':     _tag(ds, 'InstitutionName'),
        'referring':       _person_name(_tag(ds, 'ReferringPhysicianName')),
        'modality':        _tag(ds, 'Modality').upper(),
        'series_number':   _int(_tag(ds, 'SeriesNumber')),
        'series_desc':     _tag(ds, 'SeriesDescription'),
        'body_part':       _tag(ds, 'BodyPartExamined'),
        'instance_number': _int(_tag(ds, 'InstanceNumber')),
    }


def read_index_records(path_strs):
    """One worker task: what read_index_record says, in the order of the paths."""
    return [read_index_record(s) for s in path_strs]


def read_with_stat(path_strs):
    """Another one: (size, mtime_ns, record), as the file was before it was read;
    None (or UNOPENED) if it is not there, cannot be read or is not DICOM."""
    out = []
    for s in path_strs:
        try:
            st = os.stat(s)
        except OSError:
            out.append(None)
            continue
        rec = read_index_record(s)
        out.append(rec and (st.st_size, st.st_mtime_ns, rec))
    return out


# ─────────────────────────────────────────────────────────────
#  Folder walk and batched reading
# ─────────────────────────────────────────────────────────────
def _walk_candidates(root, is_cancelled, leave_out=(), parts=None, shut=None):
    """{relpath: (size, mtime_ns)} of the files under root worth a header read.

    Same rules as opening a folder in the viewer (skip dot files and the
    obvious non-DICOM extensions), except that '*.dcm wins' is decided per
    directory: a registered folder holds many studies and some of them may use
    extension-less file names.  size and mtime come from the directory listing,
    so an unchanged tree costs no per-file system call on Windows.
    leave_out: folders (normcase'd paths) that are indexed on their own.
    parts: a list that gets the paths of half-written copies.
    shut: a set that gets the relpaths of what could not be looked at ('' = root
    itself): what is in such a folder is not known, which is not the same as
    nothing."""
    out = {}
    stack = [(root, '')]
    while stack:
        if is_cancelled():
            break
        folder, rel = stack.pop()
        dcm, other = [], []
        try:
            with os.scandir(folder) as it:
                for e in it:
                    name = e.name
                    if name.startswith('.'):
                        if parts is not None and hvc.is_part(name):
                            parts.append(e.path)
                        continue
                    sub = f"{rel}/{name}" if rel else name
                    try:
                        if e.is_dir(follow_symlinks=False):
                            if not leave_out or os.path.normcase(e.path) not in leave_out:
                                stack.append((e.path, sub))
                            continue
                        if not e.is_file():
                            continue
                        st = e.stat()
                    except OSError:
                        if shut is not None:
                            shut.add(sub)
                        continue
                    ext = os.path.splitext(name)[1].lower()
                    if ext == '.dcm':
                        dcm.append((sub, st))
                    elif ext not in _NON_DICOM_EXTS and name.lower() not in _NON_DICOM_NAMES:
                        other.append((sub, st))
        except OSError:
            if shut is not None:
                shut.add(rel)
            continue
        for sub, st in (dcm or other):
            out[sub] = (st.st_size, st.st_mtime_ns)
    return out


def _abs(root, rel):
    return os.path.join(root, *rel.split('/'))


def _read_in_batches(paths, get_executor, discard_executor, is_cancelled, on_error=None,
                     work=read_index_records, size=_BATCH, settle=False, least=_POOL_MIN_FILES,
                     half=False):
    """Yield (offset, work(slice)) for consecutive slices of paths, in order.

    With an executor only a few batches are in flight at a time, so whatever
    else the viewer submits (opening a study) gets a worker within one batch.
    If the executor fails or is shut down, on_error(exception) is called and
    the rest is read in this thread.
    least: with fewer paths than this the executor is not worth asking.
    half: leave half of the workers alone, for batches that take long.
    settle: for work that writes.  A batch that a worker has begun cannot be
    called back, so before this ends early, for whatever reason, it waits for
    those, and yields what they did as well."""
    chunks = [(i, paths[i:i + size]) for i in range(0, len(paths), size)]
    rest = range(len(chunks))
    if get_executor is not None and len(paths) >= least:
        pending = deque()      # (chunk index, future), oldest first
        nxt = 0
        ex = None

        def call_back():
            """Cancel what is pending -> what had been begun, as {chunk index: result}."""
            begun = [(k, fut) for k, fut in pending if not fut.cancel()]
            pending.clear()
            if not settle:
                return {}
            wait([fut for _k, fut in begun])
            return {k: fut.result() for k, fut in begun if fut.exception() is None}

        finished = {}
        try:
            while nxt < len(chunks) or pending:
                if is_cancelled():
                    rest = ()
                    finished = call_back()
                    break
                ex = get_executor()
                window = max(2, getattr(ex, '_max_workers', 4)) // (2 if half else 1)
                while nxt < len(chunks) and len(pending) < window:
                    pending.append((nxt, ex.submit(work, chunks[nxt][1])))
                    nxt += 1
                k, fut = pending[0]
                recs = fut.result()
                pending.popleft()
                yield chunks[k][0], recs
            else:
                return
        except Exception as exc:
            if on_error is not None:
                on_error(exc)
            if discard_executor is not None and ex is not None:
                try:
                    discard_executor(ex)
                except Exception:
                    pass
            first = pending[0][0] if pending else nxt
            finished = call_back()
            rest = [k for k in range(first, len(chunks)) if k not in finished]
        finally:
            call_back()                         # closed by the caller
        for k, recs in finished.items():
            yield chunks[k][0], recs
    for k in rest:
        if is_cancelled():
            return
        yield chunks[k][0], work(chunks[k][1])


class _Gone(ValueError):
    """The folder that was read is not on the list any more: see Library._writing()."""


@contextlib.contextmanager
def _watched(is_cancelled, stop_file, meanwhile):
    """While work goes on that takes the workers minutes: somebody has to tell
    them that the user wants to stop, by a file, and to see to it that they are
    not taken for idle and sent home.  meanwhile() is called every now and then."""
    over = threading.Event()

    def watch():
        while not over.wait(0.3):
            if is_cancelled():
                open(stop_file, 'w').close()
            meanwhile()
    watcher = threading.Thread(target=watch, name="watch-workers", daemon=True)
    watcher.start()
    try:
        yield
    finally:
        over.set()
        watcher.join()


# ─────────────────────────────────────────────────────────────
#  Files without UIDs
# ─────────────────────────────────────────────────────────────
_OLD_IDS = ('x-study-', 'x-series-')        # up to v4.3: a hash of the absolute folder path


def _synthetic(uid):
    return uid.startswith(('x-', 'x2-'))


class _SyntheticIds:
    """Study and series IDs for files that carry none: each folder is one
    study (per patient ID) and one series.

    The ID is a hash of what is in the folder, not of where the folder is, so
    status, memo and tags survive a move.  Files that join a folder later get
    the ID its indexed files have.  In a collection, where the layout is not
    the original one, collection.json remembers the IDs."""

    def __init__(self, conn, root_id, root_path, found, is_collection):
        self._conn, self._root_id, self._root = conn, root_id, root_path
        self._found = found
        self._folders = None         # folder -> its files, made when first needed
        self._ids = {}               # (folder, 'study', patient ID) / (folder, 'series', study) -> ID
        self._used = {}              # ID -> folder, for the IDs made in this scan
        self._listed_ids = None if is_collection else {}    # (study dir, series dir) -> IDs
        self._checked = set()
        self.renamed = {}            # ID up to v4.3 -> ID now

    def fill_in(self, rel, rec):
        folder, _slash, _name = rel.rpartition('/')
        listed_study, listed_series = self._listed(rel)
        if not rec['study_uid']:
            rec['study_uid'] = listed_study or self._id(
                folder, 'study', rec['patient_id'])
            if (folder, rec['patient_id']) not in self._checked:
                self._checked.add((folder, rec['patient_id']))
                where = os.path.dirname(_abs(self._root, rel))
                old = 'x-study-' + hvc._hash(f"{where}|{rec['patient_id']}", 24)
                self.renamed[old] = rec['study_uid']
        if not rec['series_uid']:
            rec['series_uid'] = listed_series or self._id(folder, 'series', rec['study_uid'])

    def _listed(self, rel):
        if self._listed_ids is None:
            # Read now, after the folder was listed: a study is entered in
            # collection.json before its first file is there.
            self._listed_ids = {}
            try:
                man, _digest = hvc.load_manifest(self._root)
            except (OSError, ValueError):
                man = None
            for uid, e in (man or {'studies': {}})['studies'].items():
                series = e.get('series')
                for sdir, suid in (series.items() if isinstance(series, dict) else ()):
                    self._listed_ids[(hvc.entry_dir(e), sdir)] = (uid, suid)
        return self._listed_ids.get(tuple(rel.split('/')[:2]), (None, None))

    def _id(self, folder, what, within):
        key = (folder, what, within)
        if key not in self._ids:
            for series, study, patient_id in self._indexed(folder):
                if study.startswith('x2-'):
                    self._ids.setdefault((folder, 'study', patient_id or ''), study)
                if series.startswith('x2-'):
                    self._ids.setdefault((folder, 'series', study), series)
        if key not in self._ids:
            sig = self._signature(folder)
            uid = f"x2-{what}-" + hvc._hash(f"{sig}|{within}", 24)
            if self._elsewhere(uid, what, folder):
                # The same files twice in one registered folder: two studies,
                # as it was, rather than one with every image double.
                uid = f"x2-{what}-" + hvc._hash(f"{sig}|{within}|{folder}", 24)
            self._ids[key] = uid
            self._used[uid] = folder
        return self._ids[key]

    def _indexed(self, folder):
        """(series, study, patient ID) of the indexed files directly in folder."""
        lo, hi = (folder + '/', folder + '0') if folder else ('', '\U0010ffff')   # '0' follows '/'
        return self._conn.execute(
            "SELECT DISTINCT se.series_uid, se.study_uid, st.patient_id FROM file f "
            "JOIN series se ON se.id = f.series_id "
            "JOIN study st ON st.study_uid = se.study_uid "
            "WHERE f.root_id=? AND f.relpath>? AND f.relpath<? "
            "AND instr(substr(f.relpath, ?), '/')=0 ORDER BY se.series_uid",
            (self._root_id, lo, hi, len(lo) + 1)).fetchall()

    def _elsewhere(self, uid, what, folder):
        if self._used.get(uid, folder) != folder:
            return True
        rel = self._conn.execute(
            "SELECT MIN(f.relpath) FROM file f JOIN series se ON se.id = f.series_id "
            f"WHERE f.root_id=? AND se.{what}_uid=?", (self._root_id, uid)).fetchone()[0]
        return rel is not None and rel.rpartition('/')[0] != folder

    def _signature(self, folder):
        """Number and sizes of the folder's files, and the content of the
        first, the middle and the last one.  Not the first alone: stripped
        data sets start with blank slices that are the same in every case."""
        if self._folders is None:
            self._folders = {}
            for rel in sorted(self._found):
                self._folders.setdefault(rel.rpartition('/')[0], []).append(rel)
        rels = self._folders.get(folder, [])
        sha = hashlib.sha1(repr([self._found[r][0] for r in rels]).encode())
        for k in sorted({0, len(rels) // 2, len(rels) - 1} if rels else ()):
            try:
                with open(_abs(self._root, rels[k]), 'rb') as f:
                    sha.update(hashlib.sha1(f.read(8 << 20)).digest())
            except OSError:
                sha.update(b'?')
        return sha.hexdigest()


# ─────────────────────────────────────────────────────────────
#  Paths
# ─────────────────────────────────────────────────────────────
def _common_dir(lo, hi):
    """The folder that holds every path sorting between lo and hi ('' = the
    top).  The first and the last path of a sorted set share exactly the prefix
    that all of them share, so two paths are enough."""
    n = 0
    for a, b in zip(lo, hi):
        if a != b:
            break
        n += 1
    cut = lo.rfind('/', 0, n)
    return lo[:cut] if cut > 0 else ''


def _norm_path(path):
    return os.path.normpath(os.path.abspath(os.path.expanduser(str(path))))


def _is_inside(child, parent):
    c, p = os.path.normcase(child), os.path.normcase(parent)
    return c != p and c.startswith(p.rstrip('\\/') + os.sep)


def _rel_to(path, home):
    """`path` relative to the folder `home`, with '/' separators; '' when it
    is on another drive (no relative path exists)."""
    drive = os.path.splitdrive(os.path.normcase(path))[0]
    if drive != os.path.splitdrive(os.path.normcase(home))[0]:
        return ''
    try:
        return os.path.relpath(path, home).replace(os.sep, '/')
    except ValueError:
        return ''


def _from_rel(home, rel):
    return os.path.normpath(os.path.join(home, rel.replace('/', os.sep)))


def _holds(folder, samples):
    """Whether `folder` holds the indexed files in `samples` (relpath, size):
    most of them must be there with the size the index remembers."""
    hits = 0
    for rel, size in samples:
        try:
            hits += os.path.getsize(_abs(folder, rel)) == size
        except OSError:
            pass
    return bool(samples) and hits * 2 > len(samples)


def _moved_with(home, rel, path, samples):
    """Where a folder registered as `path` is now, given that it was at `rel`
    from the library file and the library file is now in `home`.

    The new place is only believed when it holds files the index knows
    (`samples`), because a folder with the right name proves nothing: for
    rel '.' or '..' one always exists.  A folder that was never indexed is
    followed only by name, and only below the library file's folder.
    A folder beside or above the library file (rel starts with '..') keeps its
    old place while that still exists."""
    if not rel:
        return path
    cand = _from_rel(home, rel)
    if os.path.normcase(cand) == os.path.normcase(path) or not os.path.isdir(cand):
        return path
    outside = rel == '.' or rel.startswith('..')
    if outside and os.path.isdir(path):
        return path
    if samples:
        return cand if _holds(cand, samples) else path
    return path if outside else cand


def _overlaps(path, kind, others):
    """Whether a root of this kind at `path` would share files with one of
    `others` [(path, kind)]: the same folder, or one inside the other.  Only a
    collection may lie inside a registered folder."""
    p = os.path.normcase(path)
    return any(p == os.path.normcase(o)
               or _is_inside(path, o) and not (kind != 'folder' and okind == 'folder')
               or _is_inside(o, path) and okind == 'folder'
               for o, okind in others)


_SAMPLES_SQL = ("SELECT relpath, size FROM file WHERE root_id=? AND series_id IS NOT NULL "
                "ORDER BY id LIMIT 8")


def _shared_series(conn):
    """([(file id,)] of an index up to version 2 whose study is not certain,
    [(file id,)] of one file of every other series, to know the patient).

    It knew a series by its UID alone: if two patients had one with the same
    UID, all files were listed under the study that was read last.  Those are
    files in several places, or images that are there twice in one."""
    unsure, others = [], []
    for uid, rows in itertools.groupby(conn.execute(
            "SELECT series_uid, id, root_id, relpath, instance_number FROM file "
            "WHERE series_uid IS NOT NULL ORDER BY series_uid"), key=lambda r: r[0]):
        rows = list(rows)
        places = {(root, rel.rpartition('/')[0]) for _uid, _id, root, rel, _n in rows}
        if not _synthetic(uid):
            if len(places) == 1 and len({r[4] for r in rows}) == len(rows):
                others.append((rows[0][1],))
            else:
                unsure += [(r[1],) for r in rows]
    return unsure, others


# ─────────────────────────────────────────────────────────────
#  Library
# ─────────────────────────────────────────────────────────────
def _kind_of(ctype):
    return 'anonymized' if hvc.set_of(ctype) else 'collection'


class NoLinkingKey(Exception):
    """A collection of de-identified copies made in another library: without
    its linking table a patient would get a second number here."""


def anon_prefix(text):
    """What comes before the number of a de-identified patient: 'HCC' -> HCC-001."""
    return re.sub(r'[^A-Z0-9_-]', '', str(text).upper()).strip('-_')[:12]


_NOBODY = frozenset(('', 'anonymous', 'anonymized', 'anonymised', 'anon', 'unknown', 'none',
                     'noname', 'no name', 'patient', 'test'))


def _look_for_identity(plan, texts):
    """{key: [words]} of the texts to be carried to a de-identified copy in
    which something was found that may say who the patient is.  All of them,
    with no words, when the originals cannot be read to know what to look for."""
    if not texts:
        return {}
    if 'known' not in plan:
        known, read = set(), 0
        for path in {f['series']: f['path'] for f in plan['files']}.values():
            try:                               # one of each series: operators change
                with warnings.catch_warnings():
                    warnings.simplefilter('ignore')     # pydicom quotes values in its warnings
                    known |= hva.text_identifiers(
                        pydicom.dcmread(path, stop_before_pixels=True, force=True))
                read += 1
            except Exception:
                continue
        plan['known'] = known - _NOBODY if read else None
    if plan['known'] is None:
        return dict.fromkeys(texts, [])
    found = {key: hva.found_in_text(text, plan['known']) for key, text in texts.items()}
    return {key: words for key, words in found.items() if words}


def _same_patient(a, b):
    """Whether two (patient ID, name, birth date) are one patient.

    When in doubt they are not: a number given to two people would be worse
    than two numbers for one.  The same ID with another name and birth date is
    a patient of another hospital."""
    (id_a, name_a, born_a), (id_b, name_b, born_b) = (
        [str(x or '').strip().casefold() for x in p] for p in (a, b))
    id_a, id_b = ('' if x in _NOBODY or not x.strip('0') else x for x in (id_a, id_b))
    name_a, name_b = ('' if x in _NOBODY else x for x in (name_a, name_b))
    if id_a != id_b:
        return False
    same_name = bool(name_a) and name_a == name_b
    same_birth = bool(born_a) and born_a == born_b
    if not id_a:
        return same_name and same_birth
    return same_name or same_birth or not (name_a and name_b or born_a and born_b)


def _people(records, listed):
    """-> [(name, ID)] of the patients whose files a study has besides those of
    the `listed` one, or [] if they may all be one patient's.  records:
    file.patient of the files.

    A name that is only written in another way is not another patient: that is
    common in hospitals, and nobody would look at the mark any more."""
    def known(x):
        x = ' '.join(x.casefold().split())
        return '' if x in _NOBODY or not x.strip('0') else x

    def another(a, b):
        (id_a, name_a, born_a), (id_b, name_b, born_b) = a, b
        if id_a and id_b and id_a != id_b:
            return True
        if not (name_a and name_b) or name_a == name_b:
            return False
        if not (id_a or id_b):
            return True
        if born_a and born_b:
            return born_a != born_b
        words = [name.split() for name in (name_a, name_b)]
        return name_a.isascii() == name_b.isascii() and not set(words[0]) & set(words[1]) and not (
            ''.join(words[0]) in ''.join(words[1]) or ''.join(words[1]) in ''.join(words[0]))

    found, first = [], (known(listed[1]).lstrip('0'), known(listed[0]), '')
    for pid, name, born in sorted(map(json.loads, records), key=lambda r: (-sum(map(bool, r)), r)):
        who = known(pid).lstrip('0'), known(name), born
        if (name, pid) == listed and not first[2]:
            first = who
        if all(another(who, other) for other, _shown in found):
            found.append((who, (name, pid)))
    if len(found) < 2:
        return []
    others = [shown for who, shown in found if another(who, first)]
    return others or [shown for _who, shown in found]          # nothing is known of the one listed


class _Progress:
    """How far an export is: the images of the series that are finished and, from
    another thread, those done of the series under way.  It never goes back."""

    def __init__(self, tell):
        self._tell = tell or (lambda *_: None)
        self._lock = threading.Lock()
        self._finished = self._total = 0
        self._told = (-1, 0)

    def __call__(self, finished, total):
        self._finished, self._total = finished, total
        self.with_unfinished(0)

    def with_unfinished(self, n):
        with self._lock:
            now = min(self._finished + n, self._total), self._total
            if now[0] > self._told[0] and self._total:
                self._told = now
                self._tell(*now)


class Library:
    def __init__(self, db_path, set_aside=True):
        """set_aside=False: a file that is not a usable index raises instead
        of being moved out of the way and replaced by an empty one."""
        self.db_path = str(db_path)
        self._local = threading.local()
        self._online = {}                 # root id -> bool, as last seen
        self._manifest_lock = threading.RLock()     # one writer of collection.json at a time
        self.marks_in = 0                 # goes up when annotations came in from elsewhere
        self._home = os.path.dirname(_norm_path(self.db_path))
        folder = os.path.dirname(self.db_path)
        if folder:
            os.makedirs(folder, exist_ok=True)
        try:
            self._init_schema()
        except sqlite3.OperationalError:
            # Locked, read-only, no access: the file itself may be fine.
            self.close()
            raise
        except sqlite3.DatabaseError:
            # Unreadable file: keep it aside and start a new index.  The DICOM
            # files are untouched, so a rescan brings the list back.
            self.close()
            if not set_aside:
                raise
            self._set_aside()
            self._init_schema()
        try:
            self._follow_moved_roots()
            self.tidy()
        except (sqlite3.Error, OSError):
            pass

    # ── connection ────────────────────────────────────────────
    def _conn(self):
        c = getattr(self._local, 'conn', None)
        if c is None:
            c = sqlite3.connect(self.db_path, timeout=_BUSY_WAIT)
            try:
                c.execute("PRAGMA journal_mode=WAL")
                c.execute("PRAGMA synchronous=NORMAL")
                c.execute("PRAGMA secure_delete=ON")       # names of patients are not left in the file
            except sqlite3.Error:
                c.close()      # or the file stays locked on Windows
                raise
            self._local.conn = c
        return c

    def close(self):
        """Close the calling thread's connection."""
        c = getattr(self._local, 'conn', None)
        if c is not None:
            try:
                c.close()
            except Exception:
                pass
            self._local.conn = None

    def _set_aside(self):
        stamp = time.strftime('%Y%m%d-%H%M%S')
        for suffix in ('', '-wal', '-shm'):
            src = self.db_path + suffix
            if os.path.exists(src):
                try:
                    os.replace(src, f"{self.db_path}.damaged-{stamp}{suffix}")
                except OSError:
                    pass

    def _init_schema(self):
        conn = self._conn()
        with conn:
            conn.execute("CREATE TABLE IF NOT EXISTS meta(key TEXT PRIMARY KEY, value TEXT)")
            row = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
            old = None if row is None else str(row[0])
            if old not in (None, str(SCHEMA_VERSION)) and not self._upgrade(conn):
                # The index tables are a cache: drop them and let a rescan
                # refill them.  root and study_user are kept.
                for t in _INDEX_TABLES:
                    conn.execute(f"DROP TABLE IF EXISTS {t}")
                if conn.execute("SELECT 1 FROM sqlite_master WHERE name='root'").fetchone():
                    conn.execute("UPDATE root SET last_scan=NULL, n_files=0")
            conn.executescript(_SCHEMA)
            cols = {r[1] for r in conn.execute("PRAGMA table_info(root)")}
            for col in ('rel', 'purpose'):       # index made before v4.3, v4.6
                if col not in cols:
                    conn.execute(f"ALTER TABLE root ADD COLUMN {col} TEXT")
            conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('schema_version', ?)",
                         (str(SCHEMA_VERSION),))

    def _upgrade(self, conn):
        """Bring the index tables of an earlier version into the present layout
        -> whether that was possible.  If not, nothing has changed.

        Files whose study is not certain keep the one they are listed under
        until they are read again: by the next scan, or by read_again."""
        conn.execute("BEGIN IMMEDIATE")         # with the version in it: all of it or nothing
        try:
            old = conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0]
            if old == str(SCHEMA_VERSION):      # another window was faster
                conn.commit()
                return True
            if old not in _CAN_UPGRADE:
                raise ValueError(old)
            unsure, others = _shared_series(conn)
            for table in ('series', 'file'):
                conn.execute(f"ALTER TABLE {table} RENAME TO old_{table}")
                conn.execute(re.search(rf"CREATE TABLE IF NOT EXISTS {table}\(.*?\);", _SCHEMA, re.S)[0])
            conn.execute("INSERT INTO series(study_uid, series_uid, number, description, modality, body_part) "
                         "SELECT study_uid, series_uid, number, description, modality, body_part FROM old_series")
            conn.execute(
                "INSERT INTO file(id, root_id, relpath, size, mtime_ns, sop_uid, series_id, instance_number) "
                "SELECT f.id, f.root_id, f.relpath, f.size, "
                "       CASE WHEN f.series_uid IS NULL OR se.id IS NOT NULL THEN f.mtime_ns END, "
                "       f.sop_uid, se.id, f.instance_number "
                "FROM old_file f LEFT JOIN series se ON se.series_uid = f.series_uid")
            conn.executemany("UPDATE file SET mtime_ns=NULL WHERE id=?", unsure)
            conn.executemany("UPDATE file SET mtime_ns=-1 WHERE id=?", others)
            for table in ('series', 'file'):
                conn.execute(f"DROP TABLE old_{table}")
            before = {r[1] for r in conn.execute("PRAGMA table_info(study_root)")}
            for col in ('subdir', 'patients'):
                if col not in before:
                    conn.execute(f"ALTER TABLE study_root ADD COLUMN {col} TEXT NOT NULL DEFAULT ''")
            if 'subdir' not in before:                                                  # version 1
                for (rid,) in conn.execute("SELECT id FROM root").fetchall():
                    self._summarise_root(conn, rid)
            conn.execute("UPDATE meta SET value=? WHERE key='schema_version'", (str(SCHEMA_VERSION),))
            conn.commit()
            return True
        except (sqlite3.DatabaseError, ValueError, TypeError):
            conn.rollback()
            return False

    def _follow_moved_roots(self):
        """Each folder is stored with its path relative to the library file
        (root.rel).  When the file has been moved together with its folders
        (a USB stick with another drive letter, a copied directory), point the
        folders at where they are now.  Nothing is read from disk unless a
        stored path and its relative path disagree."""
        conn = self._conn()
        rows = conn.execute("SELECT id, path, rel, kind FROM root").fetchall()
        now = {rid: (path, kind) for rid, path, _rel, kind in rows}
        updates, moves = [], []
        for rid, path, rel, kind in rows:
            if rel is None:                       # not recorded yet
                updates.append((path, _rel_to(path, self._home), rid))
                continue
            if not rel or os.path.normcase(_from_rel(self._home, rel)) == os.path.normcase(path):
                continue
            new = _moved_with(self._home, rel, path,
                              conn.execute(_SAMPLES_SQL, (rid,)).fetchall())
            if new == path or _overlaps(new, kind, [o for r, o in now.items() if r != rid]):
                continue        # not moved (or not here yet): the hint stays for next time
            now[rid] = (new, kind)
            updates.append((new, rel, rid))
            moves.append((path, new))
        if updates:
            with conn:
                conn.executemany("UPDATE root SET path=?, rel=? WHERE id=?", updates)
        if moves and self._stored_filters():
            self._put_filters(self._filters_moved(self._stored_filters(), moves))

    # ── roots ─────────────────────────────────────────────────
    def roots(self):
        conn = self._conn()
        n_studies = dict(conn.execute(
            "SELECT root_id, COUNT(*) FROM study_root GROUP BY root_id"))
        out = []
        for rid, kind, path, name, ctype, purpose, last_scan, n_files in conn.execute(
                "SELECT id, kind, path, name, ctype, purpose, last_scan, n_files FROM root "
                "ORDER BY name COLLATE NOCASE, id"):
            out.append({'id': rid, 'kind': kind, 'path': path, 'name': name,
                        'ctype': ctype, 'purpose': purpose or 'general',
                        'last_scan': last_scan, 'n_files': n_files,
                        'n_studies': n_studies.get(rid, 0),
                        'online': self._online.get(rid, True)})
        return out

    @staticmethod
    def _note_roots(conn):
        """Remember the highest number a folder has had.  None is given again: tabs, and other
        windows with this file, still know the folder that had it."""
        conn.execute("INSERT OR REPLACE INTO meta(key, value) SELECT 'last_root', "
                     "MAX(IFNULL(MAX(id), 0), IFNULL((SELECT CAST(value AS INTEGER) FROM meta "
                     "WHERE key='last_root'), 0)) FROM root")

    def add_root(self, path, kind='folder', name=None, ctype=None):
        """Register a folder -> (root id, outcome, detail).

        outcome: 'added'; 'exists' (already registered); 'inside' (it lies
        within a registered folder, whose name is the detail; nothing added);
        'merged' (registered folders inside it were folded into it, detail =
        how many).  Folders never overlap, so no file is indexed twice; a
        collection inside a folder stays one, and the folder's scan skips it."""
        path = _norm_path(path)
        conn = self._conn()
        inner = []
        for rid, rkind, rpath, rname in conn.execute(
                "SELECT id, kind, path, name FROM root").fetchall():
            if os.path.normcase(rpath) == os.path.normcase(path):
                return rid, 'exists', rname
            if _is_inside(path, rpath) and not (kind != 'folder' and rkind == 'folder'):
                return rid, 'inside', rname
            if _is_inside(rpath, path) and rkind == 'folder':
                inner.append((rid, rpath))
        if not name:
            name = os.path.basename(path) or path
        with conn:
            self._note_roots(conn)
            new_id = conn.execute(
                "INSERT INTO root(id, kind, path, name, ctype, added_at, rel) "
                "SELECT 1 + CAST(value AS INTEGER), ?, ?, ?, ?, ?, ? FROM meta WHERE key='last_root'",
                (kind, path, name, ctype, time.time(), _rel_to(path, self._home))).lastrowid
            self._note_roots(conn)
            for rid, rpath in inner:
                prefix = os.path.relpath(rpath, path).replace(os.sep, '/')
                conn.execute("UPDATE OR REPLACE file SET root_id=?, relpath=? || '/' || relpath "
                             "WHERE root_id=?", (new_id, prefix, rid))
                conn.execute("DELETE FROM study_root WHERE root_id=?", (rid,))
                conn.execute("DELETE FROM root WHERE id=?", (rid,))
                conn.execute("DELETE FROM meta WHERE key=?", (f"counted:{rid}",))
                self._online.pop(rid, None)
            if inner:
                self._summarise_root(conn, new_id)
        return new_id, ('merged' if inner else 'added'), len(inner)

    def rename_root(self, root_id, name):
        name = str(name).strip()
        if name:
            conn = self._conn()
            with conn:
                conn.execute("UPDATE root SET name=? WHERE id=?", (name, root_id))

    def remove_root(self, root_id):
        """Forget a folder.  Only index rows are deleted, never files."""
        conn = self._conn()
        with conn:
            self._note_roots(conn)
            self._to_shrink(conn)
            conn.execute("DELETE FROM file WHERE root_id=?", (root_id,))
            conn.execute("DELETE FROM study_root WHERE root_id=?", (root_id,))
            conn.execute("DELETE FROM study_fields WHERE root_id=?", (root_id,))
            conn.execute("DELETE FROM root WHERE id=?", (root_id,))
            conn.executemany("DELETE FROM meta WHERE key=?", [
                (f"{what}:{root_id}",) for what in ('manifest', 'entries', 'parts', 'marks', 'counted')])
            self._prune(conn)
        self._online.pop(root_id, None)
        self._shrink()

    def refresh_online(self):
        """Check which folders are reachable.  Can block on a dead network
        drive, so call it from a background thread."""
        rows = self._conn().execute("SELECT id, path FROM root").fetchall()
        for rid, path in rows:
            self._online[rid] = os.path.isdir(path)

    def root_online(self, root_id):
        return self._online.get(root_id, True)

    def check_root(self, root_id):
        """Look at one folder now -> whether it is reachable."""
        path = self.root_path(root_id)
        online = bool(path) and os.path.isdir(path)
        self._online[root_id] = online
        return online

    # ── scanning ──────────────────────────────────────────────
    def _root_now(self, root_id):
        """Where a folder is and since when it is on the list, or None.  Both,
        because versions before 4.9.5 give its number to another one when it is gone."""
        return self._conn().execute("SELECT path, added_at FROM root WHERE id=?", (root_id,)).fetchone()

    @contextlib.contextmanager
    def _writing(self, root_id, root):
        """A transaction for what was read in a folder, which was `root` then
        (_root_now).  That can be long ago, on a slow drive: whoever stopped it
        does not wait for ever.  Meanwhile the user may have taken the folder off
        the list, or erased everything, and nothing about its patients must come
        back.  Then it raises _Gone, and nothing is written."""
        with (conn := self._conn()):
            conn.execute("BEGIN IMMEDIATE")          # nobody takes the folder away from here on
            if self._root_now(root_id) != root:
                raise _Gone
            yield

    def scan_root(self, root_id, progress=None, cancel=None,
                  get_executor=None, discard_executor=None):
        """Bring one folder's index up to date.

        progress(done, total, committed) is called from this thread: total is
        0 while the folder is being listed; committed says the visible study
        list changed.  Returns a dict of counts.

        A file that could not be opened ('unopened' counts them) stays as it is
        in the index, or out of it, and the next scan tries again.

        One that was stopped may end late, on a slow drive, when the folder has
        been taken off the list: 'missing', as if it had never been there."""
        res = {'root_id': root_id, 'missing': False, 'offline': False, 'cancelled': False,
               'files': 0, 'read': 0, 'added': 0, 'removed': 0, 'unopened': 0, 'seconds': 0.0,
               'pool_error': None}
        try:
            self._scan(root_id, res, progress, cancel, get_executor, discard_executor)
        except _Gone:
            res.update(missing=True, added=0, removed=0, unopened=0)
        return res

    def _scan(self, root_id, res, progress, cancel, get_executor, discard_executor):
        t0 = time.monotonic()
        conn, root = self._conn(), self._root_now(root_id)
        if root is None:
            raise _Gone
        root_path = root[0]
        is_collection = conn.execute(
            "SELECT 1 FROM root WHERE id=? AND kind<>'folder'", (root_id,)).fetchone() is not None
        online = os.path.isdir(root_path)
        self._online[root_id] = online
        if not online:
            # Unplugged drive: keep the rows, the list shows them as offline.
            res['offline'] = True
            return

        is_cancelled = cancel.is_set if cancel is not None else (lambda: False)
        if progress:
            progress(0, 0, False)
        parts = [] if is_collection else None        # nothing is ever deleted in a folder
        shut = set()
        found = _walk_candidates(root_path, is_cancelled, {
            os.path.normcase(p) for (p,) in conn.execute(
                "SELECT path FROM root WHERE kind<>'folder'") if _is_inside(p, root_path)}, parts, shut)
        if is_cancelled():
            res['cancelled'] = True
            return
        if '' in shut:                              # unplugged just now
            self._online[root_id], res['offline'] = False, True
            return
        if is_collection:
            self._drop_parts(root_id, root, parts)

        def is_shut(rel):
            while rel and rel not in shut:
                rel = rel.rpartition('/')[0]
            return rel in shut

        # (-2: noted as not DICOM up to v4.9.2, see _NOT_DICOM)
        known = {rel: (size, mt) for rel, size, mt in conn.execute(
            "SELECT relpath, size, CASE WHEN series_id IS NULL AND patient IS NULL THEN -2 ELSE mtime_ns END "
            "FROM file WHERE root_id=?", (root_id,))}
        gone = [(root_id, rel) for rel in known if rel not in found and not is_shut(rel)]
        # Files indexed up to v4.3 with an ID made from the folder's path are
        # read once more, for one that survives a move.
        old_ids = {} if is_collection else dict(conn.execute(
            "SELECT f.relpath, se.study_uid FROM file f "
            "JOIN series se ON se.id = f.series_id WHERE f.root_id=? "
            "AND (se.series_uid LIKE 'x-series-%' OR se.study_uid LIKE 'x-study-%')", (root_id,)))
        todo = sorted(rel for rel, sig in found.items()
                      if known.get(rel) != sig or rel in old_ids)
        synthetic = _SyntheticIds(conn, root_id, root_path, found, is_collection)
        res['files'], res['removed'] = len(found), len(gone)
        res['unopened'] = sum(rel not in found for rel in known) - len(gone)

        if gone:
            with self._writing(root_id, root):
                conn.executemany("DELETE FROM file WHERE root_id=? AND relpath=?", gone)

        total = len(todo)
        done = since_notify = 0
        now = time.time()
        first = {}                      # UID, or (study UID, series UID) -> its row, from its first file
        studies, series, files = {}, {}, []             # not written yet

        def write():
            # With all their studies and series, also those written before: the
            # index may have been emptied meanwhile, and a file whose series is
            # not there would be taken for one that is not DICOM.
            conn.executemany(_UPSERT_STUDY, studies.values())
            conn.executemany(_UPSERT_SERIES, series.values())
            conn.executemany(_UPSERT_FILE, files)
            for written in studies, series, files:
                written.clear()

        def pool_failed(exc):
            res['pool_error'] = repr(exc)

        paths = [_abs(root_path, rel) for rel in todo]
        for offset, recs in _read_in_batches(paths, get_executor, discard_executor,
                                             is_cancelled, pool_failed):
            for k, r in enumerate(recs):
                rel = todo[offset + k]
                size, mt = found[rel]
                if r is UNOPENED:
                    res['unopened'] += 1
                    continue
                if r is None:
                    files.append((root_id, rel, size, mt, *_NOT_DICOM))
                    continue
                if not (r['study_uid'] and r['series_uid']):
                    synthetic.fill_in(rel, r)
                if rel in old_ids and old_ids[rel] != r['study_uid']:
                    synthetic.renamed[old_ids[rel]] = r['study_uid']
                study, one, file = _index_rows(root_id, rel, size, mt, r, now)
                studies[study[0]] = first.setdefault(study[0], study)
                series[one[:2]] = first.setdefault(one[:2], one)
                files.append(file)
                res['added'] += not (rel in old_ids or rel in known and known[rel][1] in (None, -1))
            done += len(recs)
            since_notify += len(recs)
            committed = False
            if len(files) >= _FLUSH_EVERY:
                with self._writing(root_id, root):
                    write()
                if since_notify >= _NOTIFY_EVERY:
                    self._recount(root_id, root)
                    since_notify, committed = 0, True
            if progress:
                progress(done, total, committed)

        res['read'] = done
        res['cancelled'] = is_cancelled()
        with self._writing(root_id, root):
            write()
            for old, new in synthetic.renamed.items():
                self._move_user_entry(conn, old, new)
        self._recount(root_id, root)
        with self._writing(root_id, root):
            self._prune(conn)
            if not res['cancelled']:
                conn.execute("UPDATE root SET last_scan=? WHERE id=?", (time.time(), root_id))
        if is_collection and not res['cancelled']:
            self.sync_collection(root_id)
        res['seconds'] = time.monotonic() - t0

    def unread(self, study_uids, root_id=None, whole=False):
        """{folder id: [paths in it]} of the files that have to be read again
        before these studies are shown, copied or taken away: where an index up
        to v4.9.0 may have mixed up two patients (see _shared_series), theirs
        and all others of a series with the same UID.  Also those of their
        de-identified copies.  Of one folder, or of all that can be reached.
        whole: also every other such file of the folders these studies are in.
        A series that one of them lacks may be listed under another patient,
        and nothing here tells which."""
        conn, out = self._conn(), {}
        if not conn.execute("SELECT 1 FROM file WHERE mtime_ns IS NULL AND series_id>0 LIMIT 1").fetchone():
            return out
        uids = {uid for study in study_uids for (uid,) in conn.execute(
            "SELECT series_uid FROM series WHERE study_uid=?1 OR study_uid IN "
            "(SELECT new_uid FROM anon_study WHERE study_uid=?1)", (study,))}
        for sid, uid in conn.execute("SELECT id, series_uid FROM series").fetchall():
            for rid, rel in conn.execute("SELECT root_id, relpath FROM file WHERE series_id=? "
                                         "AND mtime_ns IS NULL", (sid,)) if uid in uids else ():
                if root_id in (None, rid):
                    out.setdefault(rid, set()).add(rel)
        roots = {rid for study in study_uids for (rid,) in conn.execute(
            "SELECT root_id FROM study_root WHERE study_uid=?", (study,))} if whole else ()
        for rid in roots:
            if root_id in (None, rid):
                out.setdefault(rid, set()).update(rel for (rel,) in conn.execute(
                    "SELECT relpath FROM file WHERE root_id=? AND mtime_ns IS NULL AND series_id>0", (rid,)))
        return {rid: sorted(rels) for rid, rels in out.items() if rels and self.check_root(rid)}

    def read_again(self, files, get_executor=None, discard_executor=None, is_cancelled=lambda: False,
                   progress=lambda n: None):
        """Read the files of unread() now, and list them where they belong.  One
        that is not there, or cannot be read, stays as it is: for the scan.  So
        do those that are left when it is stopped.  progress(files read so far)

        A read that was stopped may end late, on a slow drive, and the scan was
        faster.  So what was read is kept only for files that are waiting for
        it still."""
        conn, done = self._conn(), 0
        for root_id, rels in files.items():
            root, now, read = self._root_now(root_id), time.time(), {}
            if is_cancelled():
                break
            if root is None:
                continue
            for offset, recs in _read_in_batches([_abs(root[0], rel) for rel in rels], get_executor,
                                                 discard_executor, is_cancelled, work=read_with_stat):
                progress(done + offset + len(recs))
                for rel, rec in zip(rels[offset:], recs):
                    if rec and rec[2]['study_uid'] and rec[2]['series_uid']:
                        read[rel] = _index_rows(root_id, rel, *rec, now)
            done += len(rels)
            with contextlib.suppress(_Gone):
                with self._writing(root_id, root):
                    rows = [read[rel] for (rel,) in conn.execute(
                        "SELECT relpath FROM file WHERE root_id=? AND mtime_ns IS NULL AND series_id>0", (root_id,))
                        if rel in read]
                    conn.executemany(_UPSERT_STUDY, {study[0]: study for study, _s, _f in rows}.values())
                    conn.executemany(_UPSERT_SERIES, {one[:2]: one for _s, one, _f in rows}.values())
                    conn.executemany(_UPSERT_FILE, [file for _s, _o, file in rows])
                if rows:
                    self._recount(root_id, root)
                    with self._writing(root_id, root):
                        self._prune(conn)

    def _recount(self, root_id, root):
        """_summarise_root, for a folder whose files have just been written.

        Counting takes seconds in a big one, and whoever wants to save a memo or
        to open a study meanwhile would have to wait.  So it is done before the
        transaction, and once more if another count of this folder was written
        in between (read_again, another window): this one may be the older one."""
        while True:
            times = self.setting(f"counted:{root_id}")
            rows = self._count(self._conn(), root_id)
            with self._writing(root_id, root):
                if self.setting(f"counted:{root_id}") == times:
                    self._put_count(self._conn(), root_id, rows)
                    return

    @classmethod
    def _summarise_root(cls, conn, root_id):
        """Recount which studies this folder holds, where in it, and whose they are."""
        cls._put_count(conn, root_id, cls._count(conn, root_id))

    @staticmethod
    def _count(conn, root_id):
        """-> the rows of study_root for a folder, as its files say."""
        def patients(uid, lo, hi):
            return (lo or '') if lo == hi else '\n'.join(who for (who,) in conn.execute(
                f"SELECT DISTINCT f.patient {_FILES_OF_STUDY} AND f.patient IS NOT NULL", (uid, root_id)))
        rows = conn.execute(
            "SELECT se.study_uid, COUNT(*), MIN(f.relpath), MAX(f.relpath), MIN(f.patient), MAX(f.patient) "
            "FROM file f JOIN series se ON se.id = f.series_id "
            "WHERE f.root_id=? GROUP BY se.study_uid", (root_id,)).fetchall()
        return [(uid, root_id, n, _common_dir(lo, hi), patients(uid, *who)) for uid, n, lo, hi, *who in rows]

    @staticmethod
    def _put_count(conn, root_id, rows):
        conn.execute("DELETE FROM study_root WHERE root_id=?", (root_id,))
        conn.executemany(
            "INSERT INTO study_root(study_uid, root_id, n_files, subdir, patients) VALUES(?, ?, ?, ?, ?)", rows)
        conn.execute("UPDATE root SET n_files=? WHERE id=?", (sum(row[2] for row in rows), root_id))
        conn.execute("INSERT INTO meta(key, value) VALUES(?, 1) ON CONFLICT(key) DO UPDATE SET value=value+1",
                     (f"counted:{root_id}",))

    @staticmethod
    def _prune(conn):
        """Drop series and studies that no longer have a file anywhere."""
        conn.execute("DELETE FROM series WHERE NOT EXISTS "        # (looks up each one, not all the files)
                     "(SELECT 1 FROM file WHERE file.series_id = series.id)")
        conn.execute("DELETE FROM study WHERE study_uid NOT IN "
                     "(SELECT DISTINCT study_uid FROM series)")
        conn.execute("DELETE FROM study_root WHERE study_uid NOT IN "
                     "(SELECT study_uid FROM study)")

    # ── queries ───────────────────────────────────────────────
    def studies(self):
        """Every study that has files in at least one folder, as dicts.

        locations is [(root id, file count)]; subdirs maps a root id to the
        folder below that root which holds the study's files ('' = the root
        itself, '/'-separated); fields maps a collection's id to what was
        entered for the study there, {field: text}; marks: see mark_counts;
        patients: the others whose files are mixed up in it, see _people."""
        conn = self._conn()
        locations, subdirs, fields, patients, marks = {}, {}, {}, {}, self.mark_counts()
        for rid, uid, data in conn.execute("SELECT root_id, study_uid, data FROM study_fields"):
            fields.setdefault(uid, {})[rid] = json.loads(data)
        for uid, rid, n, sub, who in conn.execute(
                "SELECT study_uid, root_id, n_files, subdir, patients FROM study_root"):
            locations.setdefault(uid, []).append((rid, n))
            subdirs.setdefault(uid, {})[rid] = sub or ''
            if who:
                patients.setdefault(uid, set()).update(who.split('\n'))
        out = []
        for (uid, name, pid, birth, sex, age, date, tm, desc, acc, inst, added,
             status, flagged, comment, tags, opened, n_series, mods) in conn.execute(
                "SELECT st.study_uid, st.patient_name, st.patient_id, st.birth_date, st.sex, "
                "       st.age, st.study_date, st.study_time, st.description, st.accession, "
                "       st.institution, st.added_at, "
                "       COALESCE(u.status, 0), COALESCE(u.flagged, 0), COALESCE(u.comment, ''), "
                "       COALESCE(u.tags, ''), u.opened_at, a.n_series, a.mods "
                "FROM study st "
                "LEFT JOIN study_user u ON u.study_uid = st.study_uid "
                "LEFT JOIN (SELECT study_uid, COUNT(*) AS n_series, "
                "                  GROUP_CONCAT(DISTINCT modality) AS mods "
                "           FROM series GROUP BY study_uid) a ON a.study_uid = st.study_uid"):
            locs = locations.get(uid)
            if not locs:
                continue
            out.append({
                'study_uid': uid, 'patient_name': name or '', 'patient_id': pid or '',
                'birth_date': birth or '', 'sex': sex or '', 'age': age or '',
                'study_date': date or '', 'study_time': tm or '',
                'description': desc or '', 'accession': acc or '',
                'institution': inst or '', 'added_at': added,
                'status': status, 'flagged': bool(flagged), 'comment': comment,
                'tags': tags, 'opened_at': opened,
                'n_series': n_series or 0,
                'modalities': sorted(m for m in (mods or '').split(',') if m),
                'locations': locs,
                'subdirs': subdirs.get(uid, {}),
                'fields': fields.get(uid, {}),
                'marks': marks.get(uid, (0, 0, 0)),
                'patients': (_people(patients[uid], (name or '', pid or ''))
                             if len(patients.get(uid, ())) > 1 else []),
                'n_images': max(n for _rid, n in locs),
            })
        return out

    def pick_root(self, locations, prefer=None):
        """The folder to open a study from: the preferred one if the study is
        there and reachable, otherwise the reachable one with the most files.
        None when every location is offline."""
        online = [(rid, n) for rid, n in locations if self.root_online(rid)]
        if not online:
            return None
        if prefer is not None and any(rid == prefer for rid, _n in online):
            return prefer
        return max(online, key=lambda x: x[1])[0]

    def root_path(self, root_id):
        row = self._conn().execute("SELECT path FROM root WHERE id=?", (root_id,)).fetchone()
        return row[0] if row else None

    def series_of(self, study_uid, root_id):
        """Series of a study as stored in one folder, in series-number order:
        dicts with series_uid, number, description, modality, n_images,
        mid_path (the middle file, for a thumbnail) and certain: False while it
        may be another patient's (see unread)."""
        root = self.root_path(root_id)
        if root is None:
            return []
        out, cur = [], None
        for suid, num, desc, mod, rel, certain in self._conn().execute(
                "SELECT se.series_uid, se.number, se.description, se.modality, f.relpath, f.mtime_ns IS NOT NULL "
                f"{_FILES_OF_STUDY} "
                "ORDER BY se.number IS NULL, se.number, se.series_uid, "
                "         f.instance_number IS NULL, f.instance_number, f.relpath",
                (study_uid, root_id)):
            if cur is None or cur['series_uid'] != suid:
                cur = {'series_uid': suid, 'number': num, 'description': desc or '',
                       'modality': mod or '', 'certain': True, '_rels': []}
                out.append(cur)
            cur['_rels'].append(rel)
            cur['certain'] = cur['certain'] and bool(certain)
        for s in out:
            rels = s.pop('_rels')
            s['n_images'] = len(rels)
            s['mid_path'] = _abs(root, rels[len(rels) // 2])
        return out

    def study_files(self, study_uid, root_id):
        """Absolute paths of a study's files in one folder, sorted, with a
        second copy of the same image left out."""
        root = self.root_path(root_id)
        if root is None:
            return []
        seen, out = set(), []
        for rel, *image in self._conn().execute(
                f"SELECT f.relpath, f.sop_uid, se.id, f.instance_number {_FILES_OF_STUDY} "
                "ORDER BY f.relpath", (study_uid, root_id)):
            image = tuple(image)
            if image[0] and image in seen:
                continue
            seen.add(image)
            out.append(_abs(root, rel))
        return out

    def study_at(self, path):
        """UID under which the study of a file is listed, '' if the file is not."""
        path, conn = _norm_path(path), self._conn()
        for rid, root in conn.execute("SELECT id, path FROM root").fetchall():
            if _is_inside(path, root):
                row = conn.execute("SELECT se.study_uid FROM file f JOIN series se ON se.id = f.series_id "
                                   "WHERE f.root_id=? AND f.relpath=?", (rid, _rel_to(path, root))).fetchone()
                if row:
                    return row[0]
        return ''

    # ── what the user entered ─────────────────────────────────
    def _set_user(self, study_uids, column, value):
        if column not in ('status', 'flagged', 'comment', 'tags'):
            raise ValueError(column)
        conn = self._conn()
        with conn:
            conn.executemany(
                f"INSERT INTO study_user(study_uid, {column}) VALUES(?, ?) "
                f"ON CONFLICT(study_uid) DO UPDATE SET {column}=excluded.{column}",
                [(u, value) for u in study_uids])

    def set_status(self, study_uids, status):
        self._set_user(study_uids, 'status', int(status))

    def set_flagged(self, study_uids, flagged):
        self._set_user(study_uids, 'flagged', 1 if flagged else 0)

    def set_comment(self, study_uid, text):
        self._set_user([study_uid], 'comment', str(text))

    def set_tags(self, study_uid, text):
        """Store comma-separated tags, tidied (trimmed, no repeats); returns
        the stored text."""
        tags = [t.strip() for t in str(text).replace(';', ',').split(',')]
        stored = ', '.join(dict.fromkeys(t for t in tags if t))
        self._set_user([study_uid], 'tags', stored)
        return stored

    @staticmethod
    def _fields(conn, root_id, study_uid):
        row = conn.execute("SELECT data FROM study_fields WHERE root_id=? AND study_uid=?",
                           (root_id, study_uid)).fetchone()
        return None if row is None else json.loads(row[0])

    @staticmethod
    def _store_fields(conn, root_id, study_uid, fields):
        conn.execute("INSERT OR REPLACE INTO study_fields(root_id, study_uid, data) "
                     "VALUES(?, ?, ?)", (root_id, study_uid, json.dumps(fields, ensure_ascii=False)))

    def set_fields(self, root_id, study_uids, changes):
        """Enter {field: text} for studies in a collection; '' empties a field,
        and those not named stay as they are."""
        conn = self._conn()
        with conn:
            conn.execute("BEGIN IMMEDIATE")      # sync_collection may be taking in others
            for uid in study_uids:
                now = {**(self._fields(conn, root_id, uid) or {}), **changes}
                self._store_fields(conn, root_id, uid, {k: v for k, v in now.items() if v})

    def purposes_entered(self, root_id, study_uids):
        """For which purposes something is entered for these studies in a
        collection that copies for the same purpose would get."""
        conn = self._conn()
        used = set()
        for uid in study_uids:
            used.update(self._fields(conn, root_id, uid) or ())
        return {p for p, fields in hvc.FIELDS.items() if used & fields.keys() - {'subject'}}

    def unwritten_fields(self, root_id):
        """How many studies have something in their fields that has not reached
        collection.json, going by what this library last wrote or read there."""
        base = json.loads(self.setting(f"entries:{root_id}", '{}')).get('fields', {})
        return sum(json.loads(data) != base.get(uid, {}) for uid, data in self._conn().execute(
            "SELECT f.study_uid, f.data FROM study_fields f JOIN study_root sr "
            "ON sr.study_uid = f.study_uid AND sr.root_id = f.root_id WHERE f.root_id=?",
            (root_id,)))

    def set_purpose(self, root_id, purpose):
        """Say what a collection is for (hv_collection.PURPOSES).  What was
        entered in the fields of another purpose stays, and is back with it."""
        conn = self._conn()
        with conn:
            conn.execute("UPDATE root SET purpose=? WHERE id=? AND kind<>'folder'",
                         (purpose, root_id))

    def mark_opened(self, study_uid):
        """Record the open time; an unread study becomes 'in progress'."""
        conn = self._conn()
        with conn:
            conn.execute(
                "INSERT INTO study_user(study_uid, status, opened_at) VALUES(?, ?, ?) "
                "ON CONFLICT(study_uid) DO UPDATE SET opened_at=excluded.opened_at, "
                "status=CASE WHEN status=? THEN ? ELSE status END",
                (study_uid, STATUS_ACTIVE, time.time(), STATUS_UNREAD, STATUS_ACTIVE))

    # ── annotations and key images ────────────────────────────
    @staticmethod
    def _mark(row):
        """(id, study, image, frame, type, changed, data) -> a mark of hv_marks."""
        mark = dict(zip(('id', 'study', 'image', 'frame', 'type', 'changed'), row))
        if not mark['type']:
            del mark['type']
            return {**mark, 'deleted': True}
        return {**json.loads(row[6]), **mark}

    def put_marks(self, marks, now=False):
        """Keep marks that are new, changed or deleted -> those that were taken:
        not one of which a later version is here.  now: what the user has just
        done, which counts even if the clock of another PC was ahead."""
        conn = self._conn()
        with conn:
            conn.execute("BEGIN IMMEDIATE")      # sync_collection may be taking in others
            return self._put_marks(conn, marks, now)

    def _put_marks(self, conn, marks, now=False):
        taken = []
        for m in marks:
            row = conn.execute(f"{_MARKS} WHERE id=?", (m['id'],)).fetchone()
            if row is not None and not hvm.is_later(m, self._mark(row)):
                if not now:
                    continue
                m = {**m, 'changed': row[5] + 1}
            rest = {k: v for k, v in m.items() if k not in (
                'id', 'study', 'image', 'frame', 'type', 'changed', 'deleted')}
            conn.execute(
                "INSERT OR REPLACE INTO mark(id, study_uid, image, frame, type, changed, data) "
                "VALUES(?, ?, ?, ?, ?, ?, ?)",
                (m['id'], m['study'], m['image'], m['frame'], m.get('type', ''), m['changed'],
                 json.dumps(rest, ensure_ascii=False) if rest else '{}'))
            taken.append(m)
        return taken

    def marks_on(self, images):
        """What there is with the UIDs of these images, in the order it was made.
        Whether it is on them, hv_marks.belongs tells."""
        images, conn, out = list(dict.fromkeys(images)), self._conn(), []
        for i in range(0, len(images), 500):
            some = images[i:i + 500]
            out += conn.execute(f"{_MARKS} WHERE type<>'' AND image IN "
                                f"({', '.join('?' * len(some))})", some).fetchall()
        return [self._mark(row) for row in sorted(out)]

    def marks_of(self, study_uid, with_deleted=False):
        """What is on the images of a study."""
        rows = self._conn().execute(f"{_MARKS} WHERE study_uid=? ORDER BY id", (study_uid,))
        return [self._mark(row) for row in rows if row[4] or with_deleted]

    def marks_by_content(self):
        """Whether there are any on files without a UID, which have to be read
        to be recognised (hv_marks.content_id)."""
        return self._conn().execute("SELECT 1 FROM mark WHERE image>='x-' AND image<'x.' "
                                    "AND type<>'' LIMIT 1").fetchone() is not None

    def mark_counts(self, study_uid=None):
        """{study UID: (annotations, how many of them are measurements, key images)}"""
        out = {}
        for uid, kind, n, images in self._conn().execute(
                "SELECT study_uid, type, COUNT(*), COUNT(DISTINCT image || '#' || frame) FROM mark WHERE type<>'' "
                + ("" if study_uid is None else "AND study_uid=? ") + "GROUP BY study_uid, type",
                () if study_uid is None else (study_uid,)):
            notes, measured, keys = out.get(uid, (0, 0, 0))
            out[uid] = ((notes, measured, images) if kind == 'key' else
                        (notes + n, measured + n * (kind in hvm.MEASURED), keys))
        return out

    def measurements(self, study_uid):
        """[(mark, {'number', 'series', 'modality', 'image'} of where it is)]: what
        was measured in a study, in the order of its images."""
        marks = [m for m in self.marks_of(study_uid) if m['type'] in hvm.MEASURED and 'value' in m]
        files = self._conn().execute(
            "SELECT f.sop_uid, se.id, f.instance_number, se.number, se.description, se.modality, "
            "       f.root_id, f.relpath FROM series se CROSS JOIN file f ON f.series_id = se.id "
            "WHERE se.study_uid=?", (study_uid,)).fetchall() if marks else []
        shared = hvm.shared_uids(row[:3] for row in files)
        where, others = {}, []
        for sop, _series, image, number, desc, modality, *at in files:
            place = dict(number=number, series=desc or '', modality=modality or '', image=image)
            if sop and sop not in shared:
                where[sop] = place
            else:
                others.append((at, place))
        missing = {m['image'] for m in marks if m['image'].startswith('x-')}
        for (rid, rel), place in others:        # these have to be read
            if not missing:
                break
            try:
                found = hvm.content_id(_abs(self.root_path(rid), rel))
            except OSError:
                continue
            if found in missing:
                where[found] = place
                missing.discard(found)
        nowhere = dict(number=None, series='', modality='', image=None)
        return sorted(((m, where.get(m['image'], nowhere)) for m in marks), key=hvm.in_order)

    def _sync_marks(self, root_id, root, studies):
        """Bring the annotations on a collection's images and its files of them
        into step.  Only those that changed on either side since the last time
        are read; that is known from what this library remembers of both.
        Everything is read before anything is written: the folder may be
        write-protected.  The file of a study that is not in the collection (any
        more) stays as it is: nothing there is deleted but by the user."""
        conn, folder = self._conn(), root[0]
        known = json.loads(self.setting(f"marks:{root_id}", '{}'))
        place = os.path.join(folder, hvm.FOLDER)

        def on_disk(name):
            st = os.stat(os.path.join(place, name))
            return [st.st_size, st.st_mtime_ns]
        try:
            files = {n for n in os.listdir(place) if re.fullmatch(r'[0-9a-f]{20}\.json', n)}
        except FileNotFoundError:
            files = set()

        def in_library():
            return {uid: [n, total] for uid, n, total in conn.execute(
                "SELECT study_uid, COUNT(*), SUM(changed) FROM mark GROUP BY study_uid")}
        here = in_library()
        names = {hvm.file_name(uid): uid for uid in studies if uid in here or files}
        seen, damaged, to_write = {}, [], []
        for name in sorted(files | {n for n, uid in names.items() if uid in here}):
            uid = names.get(name)
            if uid is None:
                continue
            state = [on_disk(name) if name in files else None, here.get(uid)]
            if known.get(name) == state:
                seen[name] = state
                continue
            theirs = []
            if name in files:
                path = os.path.join(place, name)
                try:
                    study, theirs = hvm.load(path)
                    if hvm.file_name(study) != name:
                        continue                        # not a file of ours
                    theirs = [{**m, 'study': study} for m in theirs]
                except ValueError:
                    damaged.append(path)
                    files.discard(name)
            with self._writing(root_id, root):          # else nothing would be `mine`, and written there
                self.marks_in += len(self._put_marks(conn, theirs))
                mine = self.marks_of(uid, with_deleted=True)
            if name not in files and all(m.get('deleted') for m in mine):
                continue
            seen[name] = [state[0], [len(mine), sum(m['changed'] for m in mine)]]
            if name not in files or {m['id']: m for m in theirs} != {m['id']: m for m in mine}:
                to_write.append((name, uid, mine))
        try:
            for path in damaged:
                os.replace(path, f"{path}.damaged-{time.strftime('%Y%m%d-%H%M%S')}")
            while to_write:
                name, uid, mine = to_write[0]
                hvm.save(folder, uid, mine)
                seen[name][0] = on_disk(name)
                del to_write[0]
        finally:
            for name, *_what in to_write:               # again the next time
                del seen[name]
            if seen != known:
                with self._writing(root_id, root):
                    self.set_setting(f"marks:{root_id}", json.dumps(seen))

    # ── small settings ────────────────────────────────────────
    def setting(self, key, default=''):
        row = self._conn().execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        return default if row is None else row[0]

    def set_setting(self, key, value):
        conn = self._conn()
        with conn:
            conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES(?, ?)", (key, str(value)))

    # ── saved filters ─────────────────────────────────────────
    # In meta, as a list of {'name', 'quick' or 'path', 'text', 'days', 'mods'}.
    # A folder is kept by its path, not its id: one that is taken off the list
    # and added again, or absorbed by one above it, is still the one the filter
    # was made for.
    def _stored_filters(self, conn=None):
        """conn: of another library."""
        row = (conn or self._conn()).execute(
            "SELECT value FROM meta WHERE key='filters'").fetchone()
        try:
            return [f for f in json.loads(row[0] if row else '[]')
                    if isinstance(f, dict) and f.get('name')]
        except (ValueError, TypeError):
            return []

    def filters(self):
        """Saved filters as dicts: name, view (of the list; None while its
        folder is not registered), text, days (None = any), mods (a set)."""
        roots = self._conn().execute("SELECT id, path, kind FROM root").fetchall()

        def view(f):
            path = f.get('path')
            if not path:
                return ('quick', f.get('quick') or 'all')
            for rid, root, _kind in roots:
                if os.path.normcase(root) == os.path.normcase(path):
                    return ('root', rid)
            for rid, root, kind in roots:
                if kind == 'folder' and _is_inside(path, root):
                    return ('dir', rid, os.path.relpath(path, root).replace(os.sep, '/'))
            return None
        return [{'name': f['name'], 'view': view(f), 'text': str(f.get('text') or ''),
                 'days': f['days'] if isinstance(f.get('days'), int) else None,
                 'mods': frozenset(f.get('mods') or ())}
                for f in self._stored_filters()]

    def save_filter(self, name, view, text='', days=None, mods=()):
        """Keep a filter under a name, instead of one that has it already."""
        new = {'name': name, 'text': text, 'days': days, 'mods': sorted(mods)}
        if view[0] == 'quick':
            new['quick'] = view[1]
        else:
            new['path'] = os.path.join(self.root_path(view[1]), *(
                view[2].split('/') if view[0] == 'dir' else ()))
        stored = self._stored_filters()
        if any(f['name'] == name for f in stored):
            self._put_filters(new if f['name'] == name else f for f in stored)
        else:
            self._put_filters(stored + [new])

    def rename_filter(self, name, new):
        """-> whether it was; another filter may have that name."""
        stored = self._stored_filters()
        if any(f['name'] == new for f in stored):
            return False
        self._put_filters({**f, 'name': new} if f['name'] == name else f for f in stored)
        return True

    def delete_filter(self, name):
        self._put_filters(f for f in self._stored_filters() if f['name'] != name)

    def _put_filters(self, filters):
        self.set_setting('filters', json.dumps(list(filters), ensure_ascii=False))

    @staticmethod
    def _filters_moved(filters, moves):
        """filters with the folders at where they are now; moves: [(old, new)]"""
        out = []
        for f in filters:
            for old, new in moves:
                path = f.get('path')
                if path and (os.path.normcase(path) == os.path.normcase(old)
                             or _is_inside(path, old)):
                    f = {**f, 'path': os.path.normpath(
                        os.path.join(new, os.path.relpath(path, old)))}
                    break
            out.append(f)
        return out

    # ── collections ───────────────────────────────────────────
    def create_collection(self, name, home, ctype='general', purpose='general'):
        """Make an empty collection, a new folder below `home` -> its root id.
        purpose: which fields its studies have (hv_collection.FIELDS).

        Raises FileExistsError when a folder of that name is in use, ValueError
        for a name no folder can have or a place inside another collection,
        OSError when the folder cannot be made."""
        name = str(name).strip()
        folder_name = hvc.collection_dir_name(name)
        if not folder_name:
            raise ValueError("name")
        folder = os.path.join(_norm_path(home), folder_name)
        for (path,) in self._conn().execute("SELECT path FROM root WHERE kind<>'folder'"):
            if _is_inside(folder, path):
                raise ValueError("inside a collection")
        if os.path.lexists(folder) and not (os.path.isdir(folder) and not os.listdir(folder)):
            raise FileExistsError(errno.EEXIST, "folder exists")
        os.makedirs(folder, exist_ok=True)
        digest = hvc.save_manifest(folder, hvc.new_manifest(name, ctype, purpose))
        rid, _outcome, _detail = self.add_root(folder, kind=_kind_of(ctype), name=name, ctype=ctype)
        self.set_purpose(rid, purpose)
        self._online[rid] = True
        self.set_setting(f"manifest:{rid}", digest)
        return rid

    def create_anonymous(self, name, home, prefix, dates=hva.SHIFT, purpose='general'):
        """Make a collection that only takes de-identified copies -> its root id.
        Patients become <prefix>-001, -002, ...  Raises as create_collection.

        Which patient is which number stays in this library (anon_study), as
        does the secret the new UIDs are made with.  collection.json only names
        the set."""
        prefix = anon_prefix(prefix)
        if not prefix or dates not in (hva.SHIFT, hva.REMOVE):
            raise ValueError("prefix")
        set_id = secrets.token_hex(8)
        conn = self._conn()
        with conn:
            conn.execute("INSERT INTO anon_set(set_id, prefix, dates, secret) VALUES(?, ?, ?, ?)",
                         (set_id, prefix, dates, secrets.token_hex(32)))
        try:
            return self.create_collection(name, home, f"anonymized:{set_id}", purpose)
        except BaseException:
            with conn:
                conn.execute("DELETE FROM anon_set WHERE set_id=?", (set_id,))
            raise

    def adopt_collection(self, folder):
        """List a collection that exists on disk (made on another PC, or taken
        off the list before) -> as add_root.  Its entries come in with the scan."""
        man, _digest = hvc.load_manifest(folder)
        if man is None:
            raise ValueError("not a collection")
        name = str(man.get('name') or '').strip() or os.path.basename(_norm_path(folder))
        ctype = str(man.get('type') or 'general')
        rid, outcome, detail = self.add_root(folder, kind=_kind_of(ctype), name=name, ctype=ctype)
        if outcome == 'exists':
            conn = self._conn()
            with conn:            # it had been registered as an ordinary folder
                if conn.execute("UPDATE root SET kind=?, name=?, ctype=? WHERE id=? AND kind='folder'",
                                (_kind_of(ctype), name, ctype, rid)).rowcount:
                    outcome, detail = 'added', 0
        if outcome == 'added' and hvc.purpose_of(man):
            self.set_purpose(rid, hvc.purpose_of(man))
        return rid, outcome, detail

    def folders_around(self, path):
        """Registered folders that `path` lies in: they need a scan when a
        collection there comes or goes."""
        path = _norm_path(path)
        return [rid for rid, p in self._conn().execute(
            "SELECT id, path FROM root WHERE kind='folder'") if _is_inside(path, p)]

    def _collection_path(self, root_id):
        row = self._conn().execute("SELECT path FROM root WHERE id=? AND kind<>'folder'",
                                   (root_id,)).fetchone()
        if row is None:
            raise ValueError("not a collection")
        return row[0]

    def copy_plan(self, root_id, study_uid, source_id, fields_from=None):
        """What copying a study from the folder `source_id` into a collection
        takes, or None if it has no files there: for hv_collection.copy_studies,
        or for hv_anonymize.anonymize_studies when the collection only takes
        de-identified copies (the plan then has a 'secret').
        fields_from: the collection to take the study's fields from, for
        de-identified copies; see _carry_fields.

        Raises NoLinkingKey when it does but was made in another library."""
        target, source = self._collection_path(root_id), self.root_path(source_id)
        conn = self._conn()
        info = conn.execute("SELECT patient_name, patient_id, study_date FROM study "
                            "WHERE study_uid=?", (study_uid,)).fetchone()
        if source is None or info is None:
            return None
        key = self._anon_key(root_id)
        files, series, labels, seen = [], {}, {}, set()
        rows = conn.execute(
            "SELECT f.relpath, f.size, f.sop_uid, se.series_uid, f.instance_number, se.number, se.description "
            f"{_FILES_OF_STUDY} "
            "ORDER BY se.number IS NULL, se.number, se.series_uid, "
            "         f.instance_number IS NULL, f.instance_number, f.relpath",
            (study_uid, source_id)).fetchall()
        uid = study_uid if key is None else hva.new_uid(key['secret'], study_uid)
        have = conn.execute(
            f"SELECT f.sop_uid, se.series_uid, f.instance_number, f.relpath {_FILES_OF_STUDY} "
            "AND f.sop_uid IS NOT NULL", (uid, root_id)).fetchall()
        there = {tuple(x[:3]) for x in have}

        def copied(sop, suid, image):           # how the collection knows an image
            return (sop, suid, image) if key is None else (
                hva.new_uid(key['secret'], sop), hva.new_uid(key['secret'], suid), image)
        shared = hvm.shared_uids(row[2:5] for row in rows)
        taken = {sop for sop, *_which in there}
        for rel, size, sop, suid, image, number, desc in rows:
            if sop and (sop, suid, image) in seen:
                continue
            seen.add((sop, suid, image))
            if sop in shared:                   # by its content, as one that has none
                if copied(sop, suid, image) not in there:       # (v4.9.0 put the first one in as a single image)
                    sop = None
            elif sop and taken and not _synthetic(suid):
                mine = copied(sop, suid, image)
                if mine[0] in taken and mine not in there:      # another image, from another folder
                    sop = None
            file = {'path': _abs(source, rel), 'size': size, 'sop': sop}
            if key is None:
                file['dir'] = hvc.series_dir_name(number, desc, suid)
                if _synthetic(suid) or _synthetic(study_uid):
                    series[file['dir']] = suid
            else:
                labels[suid] = (number, desc or '')
                file.update(series=suid, source_sop=sop,
                            sop=hva.new_uid(key['secret'], sop) if sop else None)
            files.append(file)
        if not files:
            return None
        folder = ''
        try:
            man, _digest = hvc.load_manifest(target)
            folder = hvc.entry_dir((man or {'studies': {}})['studies'].get(uid) or {})
        except (OSError, ValueError):
            pass

        def others_in(name):                    # v4.9.0 put two patients in one folder
            return conn.execute(
                "SELECT 1 FROM file f JOIN series se ON se.id = f.series_id WHERE f.root_id=? "
                "AND f.relpath>? AND f.relpath<? AND se.study_uid<>? LIMIT 1",
                (root_id, name + '/', name + '0', uid)).fetchone()       # '0' comes after '/'
        plan = {'study_uid': uid, 'files': files, 'series': series,
                'have': [(sop, _abs(target, rel)) for sop, *_which, rel in have]}
        if key is None:
            name = hvc.study_dir_name(*info, study_uid)
            names = itertools.chain((folder, name), (f'{name}_{n}' for n in itertools.count(2)))
            plan['dir'] = next(d for d in names if d and not others_in(d))
        else:              # a new study's folder is named after its number: start_anonymous
            plan.update(dir=folder, source_uid=study_uid, secret=key['secret'],
                        labels=labels, who=info,
                        fields=self._fields_to_carry(root_id, study_uid, fields_from))
        return plan

    def copy_into(self, root_id, plans, is_cancelled=lambda: False, progress=None,
                  get_executor=None, discard_executor=None):
        """Copy studies into a collection as copy_plan laid it out -> the result
        of hv_collection.copy_studies or hv_anonymize.anonymize_studies, the
        latter with that of _carry_fields as 'carried' and 'held_back', and that
        of _carry_marks as 'marks' and also in 'held_back'."""
        folder, root = self._collection_path(root_id), self._root_now(root_id)

        def run(work, items, stop, long):
            how = dict(size=1, least=1, half=True) if long else dict(size=_ANON_BATCH)
            return _read_in_batches(items, get_executor, discard_executor, stop,
                                    work=work, settle=True, **how)
        anonymous = self._anon_key(root_id) is not None
        if not anonymous:
            res = hvc.copy_studies(folder, plans, lambda p: self.register_copy(root_id, p),
                                   is_cancelled, progress)
        else:
            def go(stop_file=''):
                return hva.anonymize_studies(
                    folder, plans, lambda p: self.start_anonymous(root_id, p),
                    lambda p: self.undo_anonymous(root_id, p), run, is_cancelled, progress, stop_file)
            if any('reviewed' in p for p in plans):              # clips: these take long
                with tempfile.TemporaryDirectory(prefix='hv-copy-', ignore_cleanup_errors=True) as tmp:
                    stop_file = os.path.join(tmp, 'stop')
                    with _watched(is_cancelled, stop_file, get_executor or (lambda: None)):
                        res = go(stop_file)
            else:
                res = go()
        if self._root_now(root_id) != root:         # erased while the last file took its time
            return res
        if anonymous:
            res['carried'], res['held_back'] = self._carry_fields(root_id, folder, plans)
            res['marks'], held = self._carry_marks(root_id, folder, plans)
            res['held_back'] += held
        if res['left']:
            known = json.loads(self.setting(f"parts:{root_id}", '[]'))
            self.set_setting(f"parts:{root_id}", json.dumps(
                known + [os.path.relpath(p, folder) for p in res['left']]))
        return res

    # ── export of studies ─────────────────────────────────────
    def export_plan(self, study_uid, source_id):
        """What hv_export.export needs to know about a study, as it is in one
        folder or collection; None if it has no files there."""
        source, conn = self.root_path(source_id), self._conn()
        info = conn.execute("SELECT patient_name, patient_id, study_date FROM study "
                            "WHERE study_uid=?", (study_uid,)).fetchone()
        if source is None or info is None:
            return None
        series, seen = {}, set()
        for rel, size, sop, uid, image, number, desc, modality in conn.execute(
                "SELECT f.relpath, f.size, f.sop_uid, se.series_uid, f.instance_number, se.number, "
                "       se.description, se.modality "
                f"{_FILES_OF_STUDY} "
                "ORDER BY se.number IS NULL, se.number, se.series_uid, "
                "         f.instance_number IS NULL, f.instance_number, f.relpath",
                (study_uid, source_id)):
            if sop and (sop, uid, image) in seen:
                continue
            seen.add((sop, uid, image))
            series.setdefault(uid, {
                'uid': uid, 'number': number, 'description': desc or '',
                'modality': modality or '', 'files': []})['files'].append(
                    (_abs(source, rel), size, sop))
        if not series:
            return None
        return {'study_uid': study_uid, 'source': source_id,
                'who': tuple(x or '' for x in info),
                'subject': (self._fields(conn, source_id, study_uid) or {}).get('subject', ''),
                'series': list(series.values()),
                'labels': {s['uid']: (s['number'], s['description']) for s in series.values()}}

    def export_studies(self, kind, folder, plans, is_cancelled=lambda: False, progress=None,
                       get_executor=None, discard_executor=None):
        """Write studies to a folder -> the result of hv_export.export."""
        def run(work, items, size, stop):
            return _read_in_batches(items, get_executor, discard_executor, stop, work=work,
                                    size=size, settle=True, half=kind == hve.NIFTI,
                                    least=2 if kind == hve.NIFTI else _POOL_MIN_FILES)
        tmp_dir = tempfile.mkdtemp(prefix=_EXPORT_TMP)
        stop_file = os.path.join(tmp_dir, 'stop')
        so_far = _Progress(progress)

        def at_work():
            try:
                open(os.path.join(tmp_dir, _ALIVE), 'w').close()
            except OSError:
                pass

        def meanwhile():
            at_work()
            if kind == hve.NIFTI:                 # one series can take minutes
                so_far.with_unfinished(hve.under_way(stop_file))
                if get_executor is not None and not is_cancelled():
                    get_executor()
        note = {'kind': kind, 'folder': folder, 'tmp': tmp_dir}
        at_work()                                 # before another window can read the note
        self._put_exports([*self._exports(), note])
        left = True
        try:
            with _watched(is_cancelled, stop_file, meanwhile):
                res = hve.export(kind, folder, plans, run, is_cancelled, stop_file, so_far)
            left = res['left']
            return res
        finally:
            if not left:
                self._put_exports([x for x in self._exports() if x != note])
            shutil.rmtree(tmp_dir, ignore_errors=True)

    # Exports under way are written down (in meta), and crossed out when nothing
    # unfinished is left of them or the user has been told.  What is still there
    # when the program starts ended with the program: patient images must not
    # stay somewhere without anybody knowing.
    def _exports(self):
        try:
            notes = json.loads(self.setting('exports', '[]'))
            return [x for x in notes if x['kind'] in hve.KINDS and x['folder'] and x['tmp']]
        except (ValueError, TypeError, KeyError):
            return []

    def _put_exports(self, notes):
        try:
            self.set_setting('exports', json.dumps(notes))
        except sqlite3.OperationalError:          # an index that cannot be written to
            pass

    def export_told(self, folder):
        """The user knows what is left of an export to this folder."""
        self._put_exports([x for x in self._exports() if x['folder'] != folder])

    def unfinished_exports(self):
        """What exports left behind that ended with the program -> paths.  Each
        is told once.  One that another window is still at is left alone."""
        notes, busy, found = self._exports(), [], []
        for note in notes:
            tmp = note['tmp']
            try:
                if time.time() - os.path.getmtime(os.path.join(tmp, _ALIVE)) < 10:
                    busy.append(note)
                    continue
            except OSError:
                pass
            if (os.path.basename(tmp).startswith(_EXPORT_TMP)
                    and os.path.dirname(tmp) == tempfile.gettempdir()):
                shutil.rmtree(tmp, ignore_errors=True)
            found += hve.unfinished(note['kind'], note['folder'])
        if notes:
            self._put_exports(busy)
        return found

    def _drop_parts(self, root_id, root, found):
        """Delete half-written copies in a collection: those a copy job of this
        library had to leave behind, in this run of the program or an earlier
        one, and whatever else of the kind is a day old.  `found` was found in
        `root` (_root_now), and that can be long ago."""
        folder = root[0]
        known = json.loads(self.setting(f"parts:{root_id}", '[]'))
        if self._root_now(root_id) != root:
            raise _Gone
        for rel in known:
            hvc.drop_leftover(os.path.join(folder, rel), over=True)
        for path in found:
            hvc.drop_leftover(path)
        left = [rel for rel in known if os.path.exists(os.path.join(folder, rel))]
        if left != known:
            with self._writing(root_id, root):
                self._conn().execute("INSERT OR REPLACE INTO meta(key, value) VALUES(?, ?)",
                                     (f"parts:{root_id}", json.dumps(left)))

    # ── de-identified copies ──────────────────────────────────
    def _anon_key(self, root_id):
        """{'set_id', 'prefix', 'dates', 'secret'} of a collection of
        de-identified copies, None for any other."""
        row = self._conn().execute("SELECT ctype FROM root WHERE id=?", (root_id,)).fetchone()
        set_id = hvc.set_of(row[0]) if row else ''
        if not set_id:
            return None
        row = self._conn().execute("SELECT prefix, dates, secret FROM anon_set WHERE set_id=?",
                                   (set_id,)).fetchone()
        if row is None:
            raise NoLinkingKey(set_id)
        return {'set_id': set_id, 'prefix': row[0], 'dates': row[1],
                'secret': bytes.fromhex(row[2])}

    def start_anonymous(self, root_id, plan):
        """Before a study's first de-identified file: give its patient a number,
        the one they already have in this set if there is one, and make the
        study's folder.  Fills in plan['code'], ['days'] and ['dir']."""
        key = self._anon_key(root_id)
        uid = plan['source_uid']
        conn = self._conn()
        pname, pid, birth, sdate, desc, acc = (x or '' for x in conn.execute(
            "SELECT patient_name, patient_id, birth_date, study_date, description, accession "
            "FROM study WHERE study_uid=?", (uid,)).fetchone())
        with conn:
            rows = conn.execute("SELECT study_uid, code, days, patient_id, patient_name, birth_date "
                                "FROM anon_study WHERE set_id=?", (key['set_id'],)).fetchall()
            mine = next((r for r in rows if r[0] == uid), None)
            known = mine or next((r for r in rows if _same_patient((pid, pname, birth), r[3:])), None)
            if known:
                code, days = known[1:3]
            else:
                # Numbers in the folder count too: another PC may have added some.
                used = [r[1] for r in rows] + [c for (c,) in conn.execute(
                    "SELECT DISTINCT st.patient_id FROM study st JOIN study_root sr "
                    "ON sr.study_uid = st.study_uid WHERE sr.root_id=?", (root_id,))]
                numbers = [int(m[1]) for m in (re.fullmatch(
                    re.escape(key['prefix']) + r'-(\d{1,9})', c or '') for c in used) if m]
                code = f"{key['prefix']}-{max(numbers, default=0) + 1:03d}"
                # One to ten years back: no copy is dated in the future.
                days = (None if key['dates'] == hva.REMOVE else -(366 + secrets.randbelow(3287)))
            if mine is None:
                conn.execute(
                    "INSERT INTO anon_study(set_id, study_uid, new_uid, code, days, patient_id, "
                    "patient_name, birth_date, study_date, description, accession) "
                    "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                    (key['set_id'], uid, plan['study_uid'], code, days, pid, pname, birth,
                     sdate, desc, acc))
        plan.update(code=code, days=days, fresh=mine is None)
        if not plan['dir']:
            plan['dir'] = hvc.study_dir_name(
                code, '', hva.shift_date(sdate, days) if days is not None else '',
                plan['study_uid'])
        os.makedirs(os.path.join(self._collection_path(root_id), plan['dir']), exist_ok=True)
        self.register_copy(root_id, plan)

    def undo_anonymous(self, root_id, plan):
        """None of a study's files can go in: take start_anonymous back, so
        that the number goes to the next patient."""
        if os.path.isdir(os.path.join(self._collection_path(root_id), plan['dir'])):
            return                                  # files from an earlier time
        self._drop_entry(root_id, plan['study_uid'])
        if plan['fresh']:
            conn = self._conn()
            with conn:
                conn.execute("DELETE FROM anon_study WHERE new_uid=?", (plan['study_uid'],))

    def _fields_to_carry(self, root_id, study_uid, source_id):
        """What was entered for a study in the collection `source_id`, as far as
        a collection of de-identified copies shows it: nothing goes along that
        nobody would see there."""
        conn = self._conn()
        purpose = conn.execute("SELECT purpose FROM root WHERE id=?", (root_id,)).fetchone()[0]
        fields = self._fields(conn, source_id, study_uid) or {}
        return {f: text for f, text in fields.items()
                if f in hvc.FIELDS.get(purpose, ()) and f != 'subject'
                and not (f == 'reason' and fields.get('decision') != 'exclude')}

    def _carry_fields(self, root_id, folder, plans):
        """Give de-identified copies what was entered for their originals ->
        (number of studies that got something, [(plan, field, words)] of what
        stays behind because of words that may say who the patient is).

        Once per study: a field that was emptied or rewritten in the copy must
        not be filled again when images are added to it."""
        plans = [p for p in plans if p['fields'] and p['dir']
                 and os.path.isdir(os.path.join(folder, p['dir']))]
        if not plans:
            return 0, []
        try:
            entries = (hvc.load_manifest(folder)[0] or {'studies': {}})['studies']
        except (OSError, ValueError):
            entries = {}
        conn = self._conn()
        carried, held_back = 0, []
        for plan in plans:
            uid = plan['study_uid']
            if (self._fields(conn, root_id, uid) is not None
                    or hvc.fields_of(entries.get(uid, {})) is not None):
                continue
            found = _look_for_identity(plan, {
                f: text for f, text in plan['fields'].items()
                if not (isinstance(hvc.FIELD_KINDS.get(f), tuple) and text in hvc.FIELD_KINDS[f])})
            self._give_code(plan)
            with conn:
                self._store_fields(conn, root_id, uid, {
                    f: text for f, text in plan['fields'].items() if f not in found})
            carried += len(found) < len(plan['fields'])
            held_back += [(plan, f, found[f]) for f in hvc.FIELD_KINDS if f in found]
        return carried, held_back

    def _carry_marks(self, root_id, folder, plans):
        """Give de-identified copies the annotations and key images of their
        originals -> (how many, [(plan, 'annotation', words)] of the studies with
        texts that stay behind because they may say who the patient is).

        Each of them once: one that was deleted in the copy must not come back
        when images are added to it."""
        key, conn = self._anon_key(root_id), self._conn()
        carried, held_back = 0, []
        for plan in plans:
            marks = [m for m in map(hvm.clean, self.marks_of(plan['source_uid']))
                     if m is not None and m['type'] in hvm.KINDS]
            if not marks or not plan['dir']:
                continue
            there = {n for _d, _dirs, names in os.walk(os.path.join(folder, plan['dir'])) for n in names}
            new_uids = {f['source_sop']: f['sop'] for f in plan['files'] if f['sop']}
            if any(m['image'].startswith('x-') for m in marks):         # files without a UID of their own
                for path in (f['path'] for f in plan['files'] if not f['sop']):
                    try:
                        new_uids[hvm.content_id(path)] = hva.new_uid(key['secret'], hva.sop_from_content(path))
                    except OSError:
                        continue
            new_uids = {old: new for old, new in new_uids.items() if hvc.file_name(new) in there}
            done = {i for (i,) in conn.execute("SELECT id FROM anon_mark WHERE set_id=?",
                                               (key['set_id'],))}
            marks = [m for m in marks if m['image'] in new_uids and m['id'] not in done]
            found = _look_for_identity(plan, {m['id']: m['text'] for m in marks if m['type'] == 'text'})
            new = [hvm.new(m['type'], plan['study_uid'], new_uids[m['image']], m['frame'], **hvm.for_a_copy(m))
                   for m in marks if m['id'] not in found]
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                self._put_marks(conn, new)
                conn.executemany("INSERT OR IGNORE INTO anon_mark(set_id, id) VALUES(?, ?)",
                                 [(key['set_id'], m['id']) for m in marks])
            carried += len(new)
            if found:
                self._give_code(plan)
                held_back.append((plan, 'annotation', list(dict.fromkeys(
                    w for words in found.values() for w in words))))
        return carried, held_back

    def _give_code(self, plan):
        if 'code' not in plan:                           # all its images were there already
            plan['code'] = (self._conn().execute(
                "SELECT code FROM anon_study WHERE new_uid=?", (plan['study_uid'],)).fetchone()
                or ('',))[0]

    def originals(self, root_id):
        """{study UID of a de-identified copy: the original's} for a collection."""
        row = self._conn().execute("SELECT ctype FROM root WHERE id=?", (root_id,)).fetchone()
        return dict(self._conn().execute("SELECT new_uid, study_uid FROM anon_study WHERE set_id=?",
                                         (hvc.set_of(row[0]) if row else '',)))

    def linking_table(self, root_id):
        """Who is who in a collection of de-identified copies: for each study in
        it (number, patient ID, name, birth date, study date, date in the copy,
        description, accession number, study UID, UID in the copy)."""
        key = self._anon_key(root_id)
        if key is None:
            return []
        return [(code, pid, name, birth, day, hva.shift_date(day, days) if days is not None else '',
                 desc, acc, uid, new) for code, pid, name, birth, day, days, desc, acc, uid, new
                in self._conn().execute(
                    "SELECT a.code, a.patient_id, a.patient_name, a.birth_date, a.study_date, "
                    "a.days, a.description, a.accession, a.study_uid, a.new_uid FROM anon_study a "
                    "JOIN study_root sr ON sr.study_uid = a.new_uid AND sr.root_id=? "
                    "WHERE a.set_id=? ORDER BY LENGTH(a.code), a.code, a.study_date",
                    (root_id, key['set_id']))]

    def register_copy(self, root_id, plan):
        """Enter a study in collection.json before its files arrive."""
        folder = self._collection_path(root_id)
        with self._manifest_lock:
            man, digest = self._load_or_replace(folder, root_id)
            entry = man['studies'].setdefault(
                plan['study_uid'], {'added': time.strftime('%Y-%m-%dT%H:%M:%S')})
            entry['dir'] = plan['dir']
            if plan['series']:
                entry['series'] = {**(entry.get('series') or {}), **plan['series']}
            mine = digest == self.setting(f"manifest:{root_id}")
            written = hvc.save_manifest(folder, man)
            if mine:            # else sync_collection still has to take in what others wrote
                self.set_setting(f"manifest:{root_id}", written)

    def _load_or_replace(self, folder, root_id):
        """collection.json, or a new one where there is none to go by."""
        try:
            man, digest = hvc.load_manifest(folder)
        except hvc.DamagedManifest:
            hvc.set_manifest_aside(folder)
            man, digest = None, ''
        if man is None:
            row = self._conn().execute("SELECT name, ctype, purpose FROM root WHERE id=?", (root_id,)).fetchone()
            if row is None:
                raise _Gone
            man = hvc.new_manifest(row[0], row[1] or 'general', row[2])
        return man, digest

    def sync_collection(self, root_id):
        """Bring collection.json and this library into step -> whether it worked.

        What someone else wrote there (another PC, the collection's life
        before it was listed here) is taken in first; then the file gets what
        this library knows.  It is only written when that differs.
        A collection that cannot be reached catches up at its next scan.  One
        that is taken off the list meanwhile is left as it is (_writing)."""
        conn, root = self._conn(), self._root_now(root_id)
        try:
            folder = self._collection_path(root_id)
            if not os.path.isdir(folder):
                return False
            with self._manifest_lock:
                man, digest = self._load_or_replace(folder, root_id)
                if digest and digest != self.setting(f"manifest:{root_id}"):
                    with self._writing(root_id, root):   # something may be typed here at this moment
                        self._take_in(root_id, man)
                        # Also when the file cannot be written below: a tag removed
                        # here must not come back at every scan.
                        self._agree(root_id, man, digest)
                before = json.dumps(man, sort_keys=True)
                listed = dict(conn.execute(
                    "SELECT study_uid, subdir FROM study_root WHERE root_id=?", (root_id,)))
                for uid, sub in listed.items():
                    entry = man['studies'].setdefault(
                        uid, {'added': time.strftime('%Y-%m-%dT%H:%M:%S')})
                    if not hvc.entry_dir(entry) and sub:
                        entry['dir'] = sub.split('/')[0]
                    user = conn.execute(
                        "SELECT status, flagged, comment, tags, opened_at FROM study_user "
                        "WHERE study_uid=?", (uid,)).fetchone()
                    if user is not None:
                        hvc.user_to_entry(entry, user)
                    fields = self._fields(conn, root_id, uid)
                    if fields is not None:
                        hvc.fields_to_entry(entry, fields)
                now = conn.execute(
                    "SELECT path, added_at, name, purpose FROM root WHERE id=?", (root_id,)).fetchone()
                if now is None or now[:2] != root:       # what was just read can be of another folder
                    raise _Gone
                man['name'] = now[2]
                if now[3]:
                    man['purpose'] = now[3]
                for uid in [u for u in man['studies'] if u not in listed]:
                    sub = hvc.entry_dir(man['studies'][uid])
                    if not sub or not os.path.isdir(os.path.join(folder, sub)):
                        del man['studies'][uid]          # its copy is gone
                try:
                    if not digest or json.dumps(man, sort_keys=True) != before:
                        digest = hvc.save_manifest(folder, man)
                        with self._writing(root_id, root):
                            self._agree(root_id, man, digest)
                finally:            # what others drew comes in also where nothing can be written
                    self._sync_marks(root_id, root, man['studies'])
            return True
        except (OSError, ValueError):
            return False

    def _agree(self, root_id, man, digest):
        """Remember collection.json as it is now: the next change to it, or
        here, is told from what was the same on both sides.  In a transaction."""
        base = {'name': man.get('name'), 'purpose': hvc.purpose_of(man),
                'studies': {uid: hvc.entry_to_user(e) for uid, e in man['studies'].items()
                            if hvc.has_user_part(e)},
                'fields': {uid: hvc.fields_of(e) for uid, e in man['studies'].items()
                           if hvc.fields_of(e) is not None}}
        self._conn().executemany("INSERT OR REPLACE INTO meta(key, value) VALUES(?, ?)", [
            (f"manifest:{root_id}", digest),
            (f"entries:{root_id}", json.dumps(base, ensure_ascii=False))])

    def _take_in(self, root_id, man):
        """Bring in what was changed in collection.json since _agree.  In a transaction."""
        base = json.loads(self.setting(f"entries:{root_id}", '{}'))
        known, known_fields = base.get('studies', {}), base.get('fields', {})
        conn = self._conn()
        for uid, entry in man['studies'].items():
            theirs = hvc.fields_of(entry)
            if theirs is not None:
                mine = self._fields(conn, root_id, uid) or {}
                new = hvc.merge_fields(known_fields.get(uid), mine, theirs)
                if new != mine:
                    self._store_fields(conn, root_id, uid, new)
            if not hvc.has_user_part(entry):
                continue
            row = conn.execute("SELECT status, flagged, comment, tags, opened_at "
                               "FROM study_user WHERE study_uid=?", (uid,)).fetchone()
            mine = row or hvc.NO_ENTRY
            new = hvc.merge_user(known.get(uid), mine, hvc.entry_to_user(entry))
            if new != mine:
                conn.execute("INSERT OR REPLACE INTO study_user(study_uid, status, flagged, "
                             "comment, tags, opened_at) VALUES(?, ?, ?, ?, ?, ?)", (uid,) + new)
        name = str(man.get('name') or '').strip()
        if name and name != base.get('name'):
            conn.execute("UPDATE root SET name=? WHERE id=?", (name, root_id))
        purpose = hvc.purpose_of(man)
        if purpose and purpose != base.get('purpose'):
            conn.execute("UPDATE root SET purpose=? WHERE id=?", (purpose, root_id))

    def trash_list(self, root_id, study_uid):
        """What to send to the recycle bin to take a study out of a collection:
        its folder when nothing else is in it, otherwise its files one by one,
        and the file with its annotations."""
        folder = self._collection_path(root_id)
        conn = self._conn()
        marks = os.path.join(folder, hvm.FOLDER, hvm.file_name(study_uid))
        marks = [marks] if os.path.lexists(marks) else []
        rels = {rel for (rel,) in conn.execute(
            f"SELECT f.relpath {_FILES_OF_STUDY}", (study_uid, root_id))}
        row = conn.execute("SELECT subdir FROM study_root WHERE root_id=? AND study_uid=?",
                           (root_id, study_uid)).fetchone()
        sub = row[0] if row else ''
        if sub:
            top = _abs(folder, sub)
            on_disk = {os.path.relpath(os.path.join(d, n), folder).replace(os.sep, '/')
                       for d, _dirs, names in os.walk(top) for n in names
                       if not hvc.is_clutter(n)}
            if on_disk <= rels:
                return ([top] if os.path.isdir(top) else []) + marks
        return [p for p in (_abs(folder, rel) for rel in sorted(rels)) if os.path.lexists(p)] + marks

    def forget_copy(self, root_id, study_uid):
        """Drop a study's rows for a collection once its files are gone."""
        folder = self._collection_path(root_id)
        conn = self._conn()
        row = conn.execute("SELECT subdir FROM study_root WHERE root_id=? AND study_uid=?",
                           (root_id, study_uid)).fetchone()
        with conn:
            conn.execute("DELETE FROM file WHERE root_id=? AND series_id IN "
                         "(SELECT id FROM series WHERE study_uid=?)", (root_id, study_uid))
            self._summarise_root(conn, root_id)
            self._prune(conn)
        sub = row[0] if row else ''
        while sub:                                # folders this leaves empty
            try:
                os.rmdir(_abs(folder, sub))
            except FileNotFoundError:
                pass
            except OSError:
                break
            sub = sub.rpartition('/')[0]
        self._drop_entry(root_id, study_uid)

    def _drop_entry(self, root_id, study_uid):
        """Take a study out of collection.json."""
        folder = self._collection_path(root_id)
        try:
            with self._manifest_lock:
                man, digest = hvc.load_manifest(folder)
                if man is not None and man['studies'].pop(study_uid, None) is not None:
                    mine = digest == self.setting(f"manifest:{root_id}")
                    written = hvc.save_manifest(folder, man)
                    if mine:
                        self.set_setting(f"manifest:{root_id}", written)
        except (OSError, ValueError):
            pass

    # ── export / import ───────────────────────────────────────
    def export_to(self, dest_path):
        """Write a copy of the whole library (folder list, index, user entries)
        to `dest_path` as a single file and return its path.

        The copy records each folder relative to its own location, so when it
        is opened elsewhere the folders that travelled with it are found."""
        dest = _norm_path(dest_path)
        if os.path.normcase(dest) == os.path.normcase(_norm_path(self.db_path)):
            raise ValueError("that is the library in use")
        home = os.path.dirname(dest)
        os.makedirs(home, exist_ok=True)
        tmp = dest + '.tmp'
        sides = ('', '-wal', '-shm', '-journal')
        for suffix in sides:
            if os.path.exists(tmp + suffix):
                os.remove(tmp + suffix)
        try:
            dst = sqlite3.connect(tmp)
            try:
                self._conn().backup(dst)
                rows = dst.execute("SELECT id, path FROM root").fetchall()
                with dst:
                    dst.executemany("UPDATE root SET rel=? WHERE id=?",
                                    [(_rel_to(path, home), rid) for rid, path in rows])
                    dst.execute("DELETE FROM meta WHERE key='shrink'")
                dst.execute("VACUUM")                          # see _shrink
                dst.execute("PRAGMA journal_mode=DELETE")      # one file, no -wal beside it
            finally:
                dst.close()
            if os.path.exists(dest) and any(os.path.exists(dest + suffix) for suffix in sides[1:]):
                self._settle(dest)
            for suffix in sides[1:]:                           # they would be taken for those of the new one
                with contextlib.suppress(FileNotFoundError):
                    os.remove(dest + suffix)
            os.replace(tmp, dest)
        except BaseException:
            for suffix in sides:                               # no half-written patient data left
                try:
                    os.remove(tmp + suffix)
                except OSError:
                    pass
            raise
        return dest

    @staticmethod
    def _settle(path):
        """Move what was entered last from the files beside a library into it, so that it is
        whole should nothing take its place.  sqlite3.OperationalError if it is in use."""
        with contextlib.closing(sqlite3.connect(path, timeout=1)) as conn:
            try:
                if conn.execute("PRAGMA journal_mode=DELETE").fetchone()[0] != 'delete':
                    raise sqlite3.OperationalError('database is locked')
            except sqlite3.OperationalError:
                raise
            except sqlite3.DatabaseError:
                pass                                           # nothing in it can be read

    def import_from(self, src_path):
        """Merge another library file into this one: its folders (found
        relative to that file when they moved with it), their index, and the
        user entries.  Nothing already here is removed.

        Returns {'roots': ids of the folders added, 'scan': ids of every
        folder it touched (scan them), 'entries': number of studies whose
        status/star/memo/tags, fields or annotations came in or changed}."""
        src_path = _norm_path(src_path)
        if os.path.normcase(src_path) == os.path.normcase(_norm_path(self.db_path)):
            raise ValueError("that is the library in use")
        if not os.path.isfile(src_path):
            raise FileNotFoundError(src_path)
        # Work on a private copy (with its -wal, where the newest entries may
        # still be): the source is not written to, no side files appear next
        # to it, and it may be on a read-only medium or a network share.
        tmp_dir = tempfile.mkdtemp(prefix='hv-import-')
        src = None
        try:
            copy = os.path.join(tmp_dir, 'library.db')
            shutil.copyfile(src_path, copy)
            if os.path.isfile(src_path + '-wal'):
                shutil.copyfile(src_path + '-wal', copy + '-wal')
            src = sqlite3.connect(copy)
            try:
                cols = {r[1] for r in src.execute("PRAGMA table_info(root)")}
                ok = 'path' in cols and src.execute(
                    "SELECT 1 FROM sqlite_master WHERE name='study_user'").fetchone()
            except sqlite3.DatabaseError:
                ok = False
            if not ok:
                raise ValueError("not a library file")
            row = src.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()
            readable = row is not None and (str(row[0]) == str(SCHEMA_VERSION) or self._upgrade(src))
            src_home = os.path.dirname(src_path)
            rel_col, purpose_col = (c if c in cols else 'NULL' for c in ('rel', 'purpose'))
            added, scan, entries, moves = [], [], set(), []
            for src_id, kind, path, name, ctype, rel, purpose in src.execute(
                    f"SELECT id, kind, path, name, ctype, {rel_col}, {purpose_col} "
                    "FROM root").fetchall():
                samples = src.execute(_SAMPLES_SQL, (src_id,)).fetchall() if readable else []
                now = _moved_with(src_home, rel, path, samples)
                moves.append((path, now))
                rid, outcome, _detail = self.add_root(now, kind=kind or 'folder',
                                                      name=name, ctype=ctype)
                if rid not in scan:
                    scan.append(rid)
                if outcome in ('added', 'merged'):
                    added.append(rid)
                if outcome == 'added' and readable:
                    self._copy_index(src, src_id, rid)
                if outcome in ('added', 'exists') and (kind or 'folder') != 'folder':
                    entries |= self._merge_fields(src, src_id, rid, purpose)
            entries |= self._merge_user_entries(src)
            entries |= self._merge_marks(src)
            self._merge_linking(src)
            self._merge_filters(src, moves)
        finally:
            if src is not None:
                src.close()
            shutil.rmtree(tmp_dir, ignore_errors=True)
        return {'roots': added, 'scan': scan, 'entries': len(entries)}

    def _copy_index(self, src, src_root, root_id):
        """Take over what `src` knows about one folder, so its studies are
        listed at once; the scan that follows only reads what changed."""
        mine = "SELECT DISTINCT series_id FROM file WHERE root_id=? AND series_id IS NOT NULL"
        series = src.execute(
            "SELECT study_uid, series_uid, number, description, modality, body_part "
            f"FROM series WHERE id IN ({mine})", (src_root,)).fetchall()
        studies = src.execute(
            "SELECT study_uid, patient_name, patient_id, birth_date, sex, age, study_date, "
            "       study_time, description, accession, institution, referring FROM study "
            f"WHERE study_uid IN (SELECT study_uid FROM series WHERE id IN ({mine}))",
            (src_root,)).fetchall()
        files = src.execute(
            "SELECT f.relpath, f.size, f.mtime_ns, f.sop_uid, se.study_uid, se.series_uid, "
            "       f.instance_number, f.patient "
            "FROM file f LEFT JOIN series se ON se.id = f.series_id WHERE f.root_id=?", (src_root,)).fetchall()
        now = time.time()
        conn = self._conn()
        with conn:
            conn.executemany(
                "INSERT OR IGNORE INTO study(study_uid, patient_name, patient_id, birth_date, "
                "sex, age, study_date, study_time, description, accession, institution, "
                "referring, added_at) VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                [s + (now,) for s in studies])
            conn.executemany(
                "INSERT OR IGNORE INTO series(study_uid, series_uid, number, description, "
                "modality, body_part) VALUES(?, ?, ?, ?, ?, ?)", series)
            conn.executemany(_UPSERT_FILE, [(root_id,) + f for f in files])
            self._summarise_root(conn, root_id)

    def _merge_user_entries(self, src):
        rows = src.execute("SELECT study_uid, status, flagged, comment, tags, opened_at "
                           "FROM study_user").fetchall()
        conn = self._conn()
        with conn:
            return self._merge_entries(conn, rows)

    def _merge_fields(self, src, src_root, root_id, purpose):
        """Bring in what was entered in the fields of one collection -> the
        studies changed.  What is here already stays."""
        changed = set()
        conn = self._conn()
        with conn:
            conn.execute("UPDATE root SET purpose=? WHERE id=? AND purpose IS NULL",
                         (purpose, root_id))
            if src.execute("SELECT 1 FROM sqlite_master WHERE name='study_fields'").fetchone():
                for uid, data in src.execute("SELECT study_uid, data FROM study_fields "
                                             "WHERE root_id=?", (src_root,)).fetchall():
                    mine = self._fields(conn, root_id, uid) or {}
                    new = {**json.loads(data), **mine}
                    if new != mine:
                        self._store_fields(conn, root_id, uid, new)
                        changed.add(uid)
        return changed

    def _merge_marks(self, src):
        """Bring in annotations and key images -> the studies changed."""
        if not src.execute("SELECT 1 FROM sqlite_master WHERE name='mark'").fetchone():
            return set()
        taken = self.put_marks([m for m in map(hvm.clean, map(self._mark, src.execute(_MARKS)))
                                if m is not None])
        self.marks_in += len(taken)
        return {m['study'] for m in taken}

    def _merge_filters(self, src, moves):
        """Bring in the saved filters that are not here yet, under another
        name if theirs is taken."""
        theirs, mine = self._stored_filters(src), self._stored_filters()
        for f in self._filters_moved(theirs, moves):
            if any({**x, 'name': ''} == {**f, 'name': ''} for x in mine):
                continue
            name, n = f['name'], 2
            while any(x['name'] == f['name'] for x in mine):
                f, n = {**f, 'name': f'{name} ({n})'}, n + 1
            mine.append(f)
        if theirs:
            self._put_filters(mine)

    def _merge_linking(self, src):
        """Bring in who is who in the collections of de-identified copies."""
        conn = self._conn()
        with conn:
            for table in ('anon_set', 'anon_study', 'anon_mark'):
                if src.execute("SELECT 1 FROM sqlite_master WHERE name=?", (table,)).fetchone():
                    cols = [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]
                    conn.executemany(
                        f"INSERT OR IGNORE INTO {table}({', '.join(cols)}) "
                        f"VALUES({', '.join('?' * len(cols))})",
                        src.execute(f"SELECT {', '.join(cols)} FROM {table}").fetchall())

    @staticmethod
    def _merge_entries(conn, rows):
        """Bring in status, star, memo and tags -> the studies changed.
        Where both sides have an entry: the further status, a star from
        either, both tag lists, and the memo already here unless it is empty."""
        changed = set()
        for uid, status, flagged, comment, tags, opened in rows:
            comment, tags = comment or '', tags or ''
            cur = conn.execute(
                "SELECT status, flagged, comment, tags, opened_at FROM study_user "
                "WHERE study_uid=?", (uid,)).fetchone()
            if cur is None:
                new = (status or 0, flagged or 0, comment, tags, opened)
            else:
                both = [t.strip() for t in (cur[3] + ',' + tags).split(',')]
                new = (max(cur[0], status or 0), max(cur[1], flagged or 0),
                       cur[2] or comment,
                       ', '.join(dict.fromkeys(t for t in both if t)),
                       max((t for t in (cur[4], opened) if t is not None), default=None))
                if new == tuple(cur):
                    continue
            conn.execute(
                "INSERT OR REPLACE INTO study_user(study_uid, status, flagged, comment, "
                "tags, opened_at) VALUES(?, ?, ?, ?, ?, ?)", (uid,) + new)
            changed.add(uid)
        return changed

    @classmethod
    def _move_user_entry(cls, conn, old_uid, new_uid):
        row = conn.execute("SELECT status, flagged, comment, tags, opened_at FROM study_user "
                           "WHERE study_uid=?", (old_uid,)).fetchone()
        if row is not None and old_uid != new_uid:
            cls._merge_entries(conn, [(new_uid,) + tuple(row)])
            conn.execute("DELETE FROM study_user WHERE study_uid=?", (old_uid,))
        conn.execute("UPDATE mark SET study_uid=? WHERE study_uid=?", (new_uid, old_uid))

    # ── maintenance ───────────────────────────────────────────
    def clear_index(self):
        """Empty the cache tables; folders and what the user entered stay.
        Rescan after."""
        conn = self._conn()
        with conn:
            for t in _INDEX_TABLES:
                conn.execute(f"DELETE FROM {t}")
            for (rid,) in conn.execute("SELECT id FROM root").fetchall():
                self._summarise_root(conn, rid)         # (for a scan that is just counting, see _recount)
            conn.execute("UPDATE root SET last_scan=NULL")

    def wipe(self):
        """Erase everything the library stored, user entries included, and
        shrink the file so the old content is gone from disk.  No scan may be
        running.  DICOM files are not touched."""
        conn = self._conn()
        with conn:
            self._note_roots(conn)
            for t in _INDEX_TABLES + ('root', 'study_user', 'study_fields',
                                      'anon_set', 'anon_study', 'mark', 'anon_mark'):
                conn.execute(f"DELETE FROM {t}")
            conn.execute("DELETE FROM meta WHERE key NOT IN ('schema_version', 'last_root')")
            self._to_shrink(conn)
        self._online.clear()
        self._shrink()

    @staticmethod
    def _to_shrink(conn):
        conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES('shrink', '1')")

    def _shrink(self):
        """Write the file anew without what was deleted, also by earlier versions, which left
        it in there.  While it is in use (another window, a long read) that cannot be done:
        then after the next scan, or when it is opened again (tidy)."""
        conn = self._conn()
        with contextlib.suppress(sqlite3.Error):
            conn.execute("PRAGMA busy_timeout=1000")            # the window waits for this
            try:
                conn.execute("VACUUM")
                if not conn.execute("PRAGMA wal_checkpoint(TRUNCATE)").fetchone()[0]:      # (else it is in use)
                    with conn:
                        conn.execute("DELETE FROM meta WHERE key='shrink'")
            finally:
                conn.execute(f"PRAGMA busy_timeout={_BUSY_WAIT * 1000}")

    def tidy(self):
        """Do what could not be done when something was deleted."""
        if self.setting('shrink'):
            self._shrink()
