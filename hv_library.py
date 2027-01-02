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
    `anon_mark` says which of them have been carried to de-identified copies, or
    never will be: a file with the same UID shows something else (_is_on).
  * Saved filters of the study list are in `meta` (see Library.filters).
  * A rescan only reads files whose size or modification time changed, or which were
    changed in any other way since they were read (file.changed; see _walk_candidates).

One connection per thread.  The scanner thread does the bulk writes in short
transactions; the GUI thread reads and writes the small user edits.
"""

import contextlib
import errno
import filecmp
import hashlib
import itertools
import json
import os
import re
import secrets
import shutil
import sqlite3
import sys
import tempfile
import threading
import time
import warnings
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor, wait
from datetime import datetime
from functools import lru_cache, partial, wraps
from types import SimpleNamespace

from hv_dicom import (pydicom, _is_image_header, _NON_DICOM_EXTS, _NON_DICOM_NAMES, _read_dicom_header, _tag,
                      changes_in, images_of, is_cut_short, may_lack_dcm, scale_between, stamp_of)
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
    changed         INTEGER,        -- see _walk_candidates; NULL: not known.  Since v4.13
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
# (root id, path, size, time, changed, SOP UID, study UID, series UID, instance number, patient);
# its series is there already
_UPSERT_FILE = """
INSERT INTO file(root_id, relpath, size, mtime_ns, changed, sop_uid, series_id, instance_number, patient)
VALUES(?, ?, ?, ?, ?, ?, (SELECT id FROM series WHERE study_uid=? AND series_uid=?), ?, ?)
ON CONFLICT(root_id, relpath) DO UPDATE SET
    size=excluded.size, mtime_ns=excluded.mtime_ns, changed=excluded.changed, sop_uid=excluded.sop_uid,
    series_id=excluded.series_id, instance_number=excluded.instance_number, patient=excluded.patient
"""
# Of those, for a file that is not DICOM and need not be read again.  Up to v4.9.2
# the patient of such a file was NULL, and it may have been one that could not be
# opened just then: those are read once more.
_NOT_DICOM = (None, None, None, None, '')
# For one in a collection of de-identified copies that is not such a copy: it is noted
# that there is one, and nothing of whose it is.
_NOT_A_COPY = (None, None, None, None, 'not a copy')
# For one without .dcm that is the same image as one with it in the same folder.
_TWICE = (None, None, None, None, 'twice')

# Up to v4.9.6 every image in a collection of de-identified copies was listed as one, also
# when another collection was in that folder by then.  Their names went into lists, and they
# out of the program, as if they were de-identified.  So a row there counts only when this
# version has seen that it is of such a copy (hv_anonymize.is_a_copy): one of its texts
# begins with this then, the patient of a file, the referring physician of a study and the
# body part of a series.  (No earlier version writes that, and each writes the whole row.
# To JSON it is nothing, and the other two are not shown anywhere.)
# A study is listed when all its rows count: its files alone do not say whose the name of
# the study is, which any file with its UID may have brought in, and with some of them left
# out it would leave the program as if it were whole.  The others are not listed, not even
# where nothing can be read or written: the drive may be away.  The next scan reads them.
_SEEN = ' '
_IN_COPIES = "IN (SELECT id FROM root WHERE kind='anonymized')"
_COUNTS = f"(f.root_id NOT {_IN_COPIES} OR f.patient LIKE '{_SEEN}%')"
_NOT_SEEN = f"(substr(f.patient, 1, 1) IS NOT '{_SEEN}' OR substr(se.body_part, 1, 1) IS NOT '{_SEEN}')"
_NAME_SEEN = "EXISTS (SELECT 1 FROM study WHERE study_uid = {} AND referring LIKE '%s%%')" % _SEEN
# For a row of study_root.  (An earlier version may have written that, with others in `patients`.)
_IS_LISTED = (f"(root_id NOT {_IN_COPIES} OR patients LIKE '{_SEEN}%' AND instr(patients, char(10) || '[') = 0 "
              f"AND {_NAME_SEEN.format('study_root.study_uid')} "
              "AND NOT EXISTS (SELECT 1 FROM series se CROSS JOIN file f ON f.series_id = se.id "
              f"WHERE se.study_uid = study_root.study_uid AND f.root_id = study_root.root_id AND {_NOT_SEEN}))")
# The studies in a folder that are not listed for one of their rows.
_TO_READ = ("SELECT se.study_uid FROM file f JOIN series se ON se.id = f.series_id WHERE f.root_id=?1 "
            f"AND ({_NOT_SEEN} OR NOT {_NAME_SEEN.format('se.study_uid')})")


def _index_rows(root_id, rel, sig, r, now, is_copy=False):
    """-> what _UPSERT_STUDY, _UPSERT_SERIES and _UPSERT_FILE take for a record
    of read_index_record.  sig: see _walk_candidates.  is_copy: of a file in a collection of
    de-identified copies.
    (The other two rows are those of every folder with that study: see _write_rows.)"""
    seen = _SEEN * is_copy
    return ((r['study_uid'], r['patient_name'], r['patient_id'], r['birth_date'], r['sex'], r['age'],
             r['study_date'], r['study_time'], r['description'], r['accession'],
             r['institution'], seen + r['referring'], now),
            (r['study_uid'], r['series_uid'], r['series_number'], r['series_desc'], r['modality'],
             seen + r['body_part']),
            (root_id, rel, *sig, r['sop_uid'], r['study_uid'], r['series_uid'], r['instance_number'],
             seen + json.dumps([r['patient_id'], r['patient_name'], r['birth_date']], ensure_ascii=False)))


# Whether a collection of de-identified copies lists a study (or a series of it): for (UID, UID or NULL)
_IS_THEIRS = (f"SELECT 1 FROM study_root WHERE study_uid=?1 AND root_id {_IN_COPIES} AND {_IS_LISTED} "
              "AND (?2 IS NULL OR EXISTS (SELECT 1 FROM series se CROSS JOIN file f ON f.series_id = se.id "
              "WHERE se.study_uid=?1 AND se.series_uid=?2 AND f.root_id = study_root.root_id))")


def _write_rows(conn, studies, series, files, is_copy=False):
    """Those rows, of the files in one folder.  What a collection of de-identified copies
    says of a study is not changed by one of them that is elsewhere: that may have been
    given another date or description since.  (By an original with its UID it is: the
    study is not listed in the collection then, up to the next scan.  See _SEEN.)"""
    def is_theirs(study_uid, series_uid=None):
        return not is_copy and conn.execute(_IS_THEIRS, (study_uid, series_uid)).fetchone() is not None

    def who(study_uid):
        return conn.execute("SELECT patient_name, patient_id FROM study WHERE study_uid=?", (study_uid,)).fetchone()
    conn.executemany(_UPSERT_STUDY, [row for row in studies if not (is_theirs(row[0]) and who(row[0]) == row[1:3])])
    conn.executemany(_UPSERT_SERIES, [row for row in series if not is_theirs(*row[:2])])
    conn.executemany(_UPSERT_FILE, files)


# For (study UID, folder id).  CROSS JOIN makes SQLite begin with the study: left
# to itself it goes through every file of the folder, for each study again.
_ROWS_OF_STUDY = ("FROM series se CROSS JOIN file f ON f.series_id = se.id "
                  f"WHERE se.study_uid=?1 AND f.root_id=?2 AND {_COUNTS}")
# Of one that is listed there: those to show and to take out of the program.
_FILES_OF_STUDY = (f"{_ROWS_OF_STUDY} AND (?2 NOT {_IN_COPIES} OR EXISTS (SELECT 1 FROM study_root "
                   f"WHERE study_uid=?1 AND root_id=?2 AND {_IS_LISTED}))")


# ─────────────────────────────────────────────────────────────
#  Header reading (top-level: runs in the viewer's worker processes)
# ─────────────────────────────────────────────────────────────
_INDEX_TAGS = [
    'SOPClassUID', 'SOPInstanceUID', 'StudyInstanceUID', 'SeriesInstanceUID',
    'PatientName', 'PatientID', 'PatientBirthDate', 'PatientSex', 'PatientAge',
    'StudyDate', 'StudyTime', 'StudyDescription', 'AccessionNumber',
    'InstitutionName', 'ReferringPhysicianName',
    'Modality', 'SeriesNumber', 'SeriesDescription', 'BodyPartExamined',
    'InstanceNumber', 'Rows', 'Columns', 'PatientIdentityRemoved', 'DeidentificationMethod',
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
    except Exception as exc:
        return UNOPENED if _is_unopened(exc) else None


def _is_unopened(exc):
    """Whether that says nothing about what is in the file.  (pydicom has an OSError of its own.)"""
    return isinstance(exc, (MemoryError, OSError)) and not (type(exc) is OSError and exc.errno is None)


def all_say(said):
    """[(name, ID)] of files of which nobody can tell which one it is about -> (name, ID): only
    what every one of them says, and None in place of the rest."""
    return tuple(one.pop() if len(one) == 1 else None for one in map(set, zip(*said)))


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
        'is_a_copy':       hva.is_a_copy(ds),
    }


def read_index_records(path_strs):
    """One worker task: what read_index_record says, in the order of the paths."""
    return [read_index_record(s) for s in path_strs]


def read_with_stat(path_strs):
    """Another one: (_signature of the file, as it was before it was read, record);
    None (or UNOPENED) if it is not there, cannot be read or is not DICOM."""
    out = []
    for s in path_strs:
        try:
            sig = _signature(s)
        except OSError:
            out.append(None)
            continue
        rec = read_index_record(s)
        out.append(rec and (sig, rec))
    return out


def _signature(path):
    """(size, mtime_ns, changed) of one file, as _walk_candidates has them."""
    st = os.stat(path)
    return st.st_size, st.st_mtime_ns, stamp_of(path)[-1] or None


def _is_same(known, now):
    """Whether a file is still the one it was, by two of those.  Where the drive does not tell when
    it was changed (FAT, some servers) the size and the time have to do."""
    return tuple(known[:2]) == now[:2] and now[2] in (None, known[2])


# ─────────────────────────────────────────────────────────────
#  Folder walk and batched reading
# ─────────────────────────────────────────────────────────────
def _walk_candidates(root, is_cancelled, leave_out=(), parts=None, shut=None, others=None):
    """{relpath: (size, mtime_ns, changed)} of the files under root worth a header read.

    Same rules as opening a folder in the viewer (skip dot files and the
    obvious non-DICOM extensions, and where there are *.dcm whatever does not
    look like an image: may_lack_dcm).  They come from the directory listing,
    so an unchanged tree costs no per-file system call on Windows.
    changed: ns since 1970, None where the drive does not tell.  (See stamp_of.  Many
    programs keep the time of what they copy, and some give all files the same one:
    another patient's file of the same size would be taken for the one before.)
    leave_out: folders (normcase'd paths) that are indexed on their own.
    parts: a list that gets the paths of half-written copies.  Only for a collection:
    links in one, and other collections, are left alone, as what is there is not its own.
    (Originals behind one would be listed as de-identified copies.)
    shut: a set that gets the relpaths of what could not be looked at ('' = root
    itself): what is in such a folder is not known, which is not the same as
    nothing.
    others: a list that gets the relpaths of the other collections in one."""
    out, others = {}, [] if others is None else others
    stack = [(root, '')]
    while stack:
        if is_cancelled():
            break
        folder, rel = stack.pop()
        dcm, other, below, unfinished = [], [], [], []
        try:
            with os.scandir(folder) as it:
                for e in it:
                    name = e.name
                    if name.startswith('.'):
                        if parts is not None and hvc.is_part(name):
                            unfinished.append(e.path)
                        continue
                    sub = f"{rel}/{name}" if rel else name
                    if parts is not None and rel and name.lower() == hvc.MANIFEST:
                        others.append(rel)
                        break
                    try:
                        if e.is_dir(follow_symlinks=False):
                            if parts is not None and hvc.is_link(e.stat(follow_symlinks=False)):
                                continue                      # (a junction)
                            if not leave_out or os.path.normcase(e.path) not in leave_out:
                                below.append((e.path, sub))
                            continue
                        if not e.is_file(follow_symlinks=parts is None):
                            continue
                        st = e.stat()
                    except OSError:
                        if shut is not None:
                            shut.add(sub)
                        continue
                    ext = os.path.splitext(name)[1].lower()
                    if ext == '.dcm':
                        dcm.append((sub, st))
                    elif _could_be_one(name, ext):
                        other.append((sub, st))
        except OSError:
            if shut is not None:
                shut.add(rel)
            continue
        if others[-1:] == [rel]:
            continue
        stack += below
        if parts is not None:
            parts += unfinished
        if dcm:
            other = [(sub, st) for sub, st in other if may_lack_dcm(sub)]
        changes = None
        if sys.platform == 'win32' and (dcm or other):
            with contextlib.suppress(OSError):
                changes = changes_in(folder)
            changes = changes or {}
        for sub, st in dcm + other:
            out[sub] = st.st_size, st.st_mtime_ns, (
                st.st_ctime_ns if changes is None else changes.get(sub.rpartition('/')[2])) or None
    return out


def _could_be_one(name, ext):
    """Whether a file that is not called .dcm can be an image, by its name."""
    return (ext not in _NON_DICOM_EXTS and name.lower() not in _NON_DICOM_NAMES
            and not ext.startswith(hvc.DAMAGED))


def _worth_reading(rels):
    """Those of all files of some folders ('/' in their paths) that _walk_candidates lists."""
    dcm, other = {}, {}
    for rel in rels:
        if rel[0] == '.' or '/.' in rel:
            continue
        folder, _slash, name = rel.rpartition('/')
        ext = os.path.splitext(name)[1].lower()
        if ext == '.dcm':
            dcm.setdefault(folder, set()).add(rel)
        elif _could_be_one(name, ext):
            other.setdefault(folder, set()).add(rel)
    return set().union(*dcm.values(), *(
        filter(may_lack_dcm, rels) if folder in dcm else rels for folder, rels in other.items()))


def _same_bytes(path, others):
    """Whether one of the other files is the same."""
    filecmp.clear_cache()
    with contextlib.suppress(OSError):
        return any(filecmp.cmp(path, other, shallow=False) for other in others)
    return False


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


class _NumberTaken(Exception):
    """Another PC has just given this number to another patient."""


class Behind(Exception):
    """A collection is not as the index has it, because of another PC or Explorer.
    Nothing in it is moved or taken away before it is scanned again."""


def _when_settled(act):
    """For what reads collection.json, changes it and writes it: once more when
    another PC has written it in between."""
    @wraps(act)
    def again(*args, **kwargs):
        for _ in range(4):
            with contextlib.suppress(hvc.ManifestChanged):
                return act(*args, **kwargs)
        return act(*args, **kwargs)
    return again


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


def _is_copy_of(path, file):
    """Whether a copy which the index did not know when the copying was planned is of
    this image (one of copy_plan's): its name only says that it has the same SOP
    instance UID.  None when that cannot be told, because it cannot be read."""
    if not file.get('image'):
        return True
    rec = read_index_record(path)
    return (rec['series_uid'], rec['instance_number']) == tuple(file['image']) if rec else None


class _NotNow(Exception):
    """Which study this file is of can only be told when every folder can be looked into."""


class _SyntheticIds:
    """Study and series IDs for files that carry none: each folder is one
    study (per patient ID) and one series.

    The ID is a hash of what is in the folder, not of where the folder is, so
    status, memo and tags survive a move.  Files that join a folder later get
    the ID its indexed files have.  In a collection, where the layout is not
    the original one, collection.json remembers the IDs ('series' of a study, by
    the folder of the series), whose files the program has put there ('patients': the
    name can be written in several ways, in each series in another), and of each series
    a few images ('images', with their hv_marks.content_id), by which it is known again.
    A file that the program has put there is known by its name (_is_ours)."""

    def __init__(self, conn, root_id, root_path, found, is_collection, is_all):
        self._conn, self._root_id, self._root = conn, root_id, root_path
        self._found = found
        self._is_all = is_all        # whether `found` is all there is: every folder told
        self._folders = None         # folder -> its files, made when first needed
        self._ids = {}               # (folder, 'study', patient ID) / (folder, 'series', study) -> ID
        self._used = {}              # ID -> folder, for the IDs made in this scan
        # From collection.json: folder of a series -> {(where it is listed, its IDs):
        # the images noted of it}
        self._series = None if is_collection else {}
        self._patients = {}          # the study of an entry there -> its patients, as copied
        self._answers = {}           # see _asked
        self._not_these = set()      # (folder, study): files in it are not of that study
        self._not_new = set()        # (folder, ID): nor is this one made for them again
        self._checked = set()
        self.renamed = {}            # ID up to v4.3 -> ID now

    def fill_in(self, rel, rec):
        folder, _slash, _name = rel.rpartition('/')
        listed_study, listed_series = self._listed(rel, rec)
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

    def _listed(self, rel, rec):
        """The IDs that collection.json has for the series this file is in, or none:
        also when the file is not of the patient they were given to."""
        if self._series is None:
            # Read now, after the folder was listed: a study is entered in
            # collection.json before its first file is there.
            self._series = {}
            try:
                man, _digest = hvc.load_manifest(self._root)
            except (OSError, ValueError):
                man = None
            for uid, e in (man or {'studies': {}})['studies'].items():
                self._patients[uid] = hvc.patients_of(e)
                for sdir, suid in hvc.series_of(e).items():
                    self._series.setdefault(sdir, {})[f'{hvc.entry_dir(e)}/{sdir}', (uid, suid)] = \
                        hvc.images_of(e).get(sdir)
        who, own = (rec['patient_id'], rec['patient_name'], rec['birth_date']), rel.rpartition('/')[0]
        for folder in hvc.paths_above(rel):
            if folder.rpartition('/')[2] in self._series:
                ids, is_theirs = self._asked(self._look_up, folder)
                if ids and rec['study_uid'] in ('', ids[0]) and is_theirs(who, rel, rec['sop_uid']):
                    return ids
                for path, listed in self._series[folder.rpartition('/')[2]]:
                    self._not_new.update((own, uid) for uid in listed)      # (_id is asked about `own`)
                    if path == folder or ids and listed[0] == ids[0]:
                        self._not_these.add((own, listed[0]))
        return None, None

    def _asked(self, ask, about):
        """ask(about), once; _NotNow is an answer as well."""
        if (ask, about) not in self._answers:
            try:
                self._answers[ask, about] = ask(about)
            except (_NotNow, OSError):
                self._answers[ask, about] = _NotNow
        if self._answers[ask, about] is _NotNow:
            raise _NotNow
        return self._answers[ask, about]

    # Which study a folder has is not told by its name: another patient's files can have
    # come to where these were, or be in a folder with the same name.  It is told by the
    # images that were noted, or that the program has put there, and of the other files in
    # it by whose they are.  Where that says no, what was entered stays in collection.json
    # (_may_be_there), and the files are another study.
    def _look_up(self, folder):
        """-> (the IDs collection.json has for what is in this folder, what tells whether
        a file in it is of that study: see _one_of), or (None, None)."""
        same_name = self._series[folder.rpartition('/')[2]]
        listed, found = {path for path, _ids in same_name}, []
        for path, ids in same_name:
            if path == folder and not found:
                if is_theirs := self._asked(self._in_its_place, (path, ids)):
                    found.append((ids, is_theirs))
        # Or it has moved: the program ended while it did, or it was Explorer, or v4.9.6
        # has written another place there.
        for place, images in same_name.items() if folder not in listed else ():
            if images and not self._asked(self._in_its_place, place) and (
                    is_theirs := self._all_there(folder, images)):
                found.append((place[1], is_theirs))
                for other in self._filled() - listed - {folder}:
                    if other.rpartition('/')[2] == folder.rpartition('/')[2]:
                        with contextlib.suppress(_NotNow, OSError):
                            found += [None] if self._all_there(other, images) else []
        if len(found) != 1:
            return None, None
        # It came piece by piece, and what was there first has got other IDs: one study.
        if any(is_same and study != found[0][0][0] and _synthetic(study) and found[0][1](*file)
               for study, file, is_same in self._rows_in(folder)):
            return None, None
        return found[0]

    def _in_its_place(self, place):
        """place: (path, IDs).  Whether those files are still there: None, or _one_of."""
        path, ids = place
        if path not in self._filled():
            return None
        images = self._series[path.rpartition('/')[2]][place]

        # (Without a name and a number the blank slices of two patients can be the same.)
        def is_known(patients):
            return any(any(_known(*who)[:2]) for who in patients)
        rows = [(who, is_same) for study, (who, *_file), is_same in self._rows_in(path) if study == ids[0]]
        listed, same = {who for who, _is_same in rows}, [who for who, is_same in rows if is_same]
        listed.update(self._patients[ids[0]])
        if same and (not images or is_known(same)):
            return self._one_of(listed)
        if not images:               # they were just copied (register_copy); or up to v4.9.6
            whose = self._asked(self._as_copied, ids[0])
            return self._one_of({*whose, *listed}) if whose else None
        same = [rel for rel, what in self._noted(path, images).items()
                if rel in self._found and hvm.content_id(_abs(self._root, rel)) == what]
        whose = [self._patient(rel) for rel in same]
        return self._one_of({*whose, *listed}) if len(same) == len(images) or is_known(whose) else None

    def _as_copied(self, study):
        """Its patients, if a file that the program has put there is still there, in any series,
        that is of one of them.  Up to v4.9.6 they were not entered: then it is the patient in
        the name of the study's folder."""
        patients, is_told = self._patients[study], True
        is_theirs = self._one_of(patients)
        for path in [path for places in self._series.values() for path, ids in places if ids[0] == study]:
            for rel in self._folders.get(path, ()):
                try:
                    rec = self._read(rel)
                    who = rec and (rec['patient_id'], rec['patient_name'], rec['birth_date'])
                    if who and self._is_ours(rel, rec['sop_uid']) and (
                            is_theirs(who, rel, rec['sop_uid']) if patients else
                            hvc.is_dir_of(path.split('/')[-2], who[1], who[0], study)):
                        return patients or [who]
                except _NotNow:
                    is_told = False
        if not is_told:
            raise _NotNow
        return None

    def _all_there(self, folder, images):
        """Whether the files that were noted are all in a folder: None, or _one_of."""
        rels = self._noted(folder, images)
        if not rels.keys() <= self._found.keys():
            if not self._is_all:                     # one may be where nothing can be looked at
                raise _NotNow
            return None
        if any(hvm.content_id(_abs(self._root, rel)) != what for rel, what in rels.items()):
            return None
        return self._one_of([self._patient(rel) for rel in rels])

    def _one_of(self, patients):
        """-> what tells whether a file (its patient, its path, its SOP UID) is of one of
        these patients: with the same number, or none as well, and nothing that says
        otherwise.  Another name says so only of a file that somebody else has put there:
        in the study that was copied it can be written in several ways.  Where one series
        of it says nothing at all, that is no reason to take in somebody who is named."""
        known = {_known(*who) for who in patients}
        named = {one for one in known if any(one)} or known

        def is_theirs(who, rel, sop):
            who, can_be = _known(*who), False
            for one in named if any(who) else known:
                if who[0] == one[0]:
                    born_apart = who[2] and one[2] and who[2] != one[2]
                    if not _are_two(who, one) and (who[0] or not born_apart):
                        return True
                    can_be = can_be or not born_apart or who[1] == one[1]
            return can_be and self._is_ours(rel, sop)
        return is_theirs

    def _is_ours(self, rel, sop):
        """Whether a file has the name that the program gives a copy: by its SOP UID, or
        by its content (hv_collection.copy_file).  All versions did."""
        name = rel.rpartition('/')[2]
        if sop and name == hvc.file_name(sop):
            return True
        try:
            return bool(re.fullmatch(r'[0-9a-f]{20}\.dcm', name)) and name == hvc.name_by_content(_abs(self._root, rel))
        except OSError:
            raise _NotNow from None

    @staticmethod
    def _noted(folder, images):
        return {f'{folder}/{image}': what for image, what in images.items()}

    def _read(self, rel):
        rec = read_index_record(_abs(self._root, rel))
        if rec is UNOPENED:
            raise _NotNow
        return rec

    def _patient(self, rel):
        rec = self._read(rel)
        return (rec['patient_id'], rec['patient_name'], rec['birth_date']) if rec else ('', '', '')

    def _filled(self):
        if self._folders is None:
            self._folders = {}
            for rel in sorted(self._found):
                self._folders.setdefault(rel.rpartition('/')[0], []).append(rel)
        return self._folders.keys()

    def _rows_in(self, folder):
        """[(study, (patient, path, SOP UID), whether it has not changed since)] of the
        indexed files in a folder."""
        return [(study, (tuple(json.loads(who)), rel, sop), rel in self._found and _is_same(sig, self._found[rel]))
                for rel, sop, who, study, *sig in map(list, self._conn.execute(
            "SELECT f.relpath, f.sop_uid, f.patient, se.study_uid, f.size, f.mtime_ns, f.changed FROM file f "
            "JOIN series se ON se.id = f.series_id WHERE f.root_id=? AND f.relpath>? AND f.relpath<? "
            "AND f.patient IS NOT NULL", (self._root_id, folder + '/', folder + '0')))]    # ('0' follows '/')

    def _id(self, folder, what, within):
        key = (folder, what, within)
        if key not in self._ids:
            for series, study, patient_id in self._indexed(folder):
                if (folder, study) in self._not_these:
                    continue
                if study.startswith('x2-'):
                    self._ids.setdefault((folder, 'study', patient_id or ''), study)
                if series.startswith('x2-'):
                    self._ids.setdefault((folder, 'series', study), series)
        if key not in self._ids:
            sig = self._signature(folder)
            uid = f"x2-{what}-" + hvc._hash(f"{sig}|{within}", 24)
            if (folder, uid) in self._not_new:           # that of those they do not belong to
                uid = f"x2-{what}-" + hvc._hash(f"{sig}|{within}|others", 24)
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
        self._filled()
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


_READ_AGAIN = 0.3, 0.6              # seconds before a file that could not be read is tried again


def read_identifiers(find, study_uid, paths):
    """One worker task: who the study with these files is of -> (all that find(header) finds,
    {path: whether it could be read, or None if it can tell nothing: a header that makes no
    sense, or one of another study by now})."""
    found, read = set(), {}
    with warnings.catch_warnings():
        warnings.simplefilter('ignore')                 # pydicom quotes values in its warnings
        for path in paths:
            read[path] = None
            try:
                ds = pydicom.dcmread(path, stop_before_pixels=True, force=True)
                if _is_image_header(ds) and _tag(ds, 'StudyInstanceUID') in ('', study_uid):
                    found |= find(ds)
                    read[path] = True
            except Exception as exc:
                if _is_unopened(exc):
                    read[path] = False
    return found, read


def _which(root_id, rel, series, sop, size):
    """What a file of a study can be known by when it is there again: the same image in its
    place, or the same file in another one.  Nothing in it tells who the patient is."""
    return ' '.join(hashlib.sha1(repr(x).encode()).hexdigest()[:20] for x in (
        (root_id, rel, sop), (rel.rpartition('/')[2], series, sop, size)))


def _same_patient(a, b):
    """Whether two (patient ID, name, birth date) are one patient.

    When in doubt they are not: a number given to two people would be worse
    than two numbers for one.  The same ID with another name and birth date is
    a patient of another hospital."""
    (id_a, name_a, born_a), (id_b, name_b, born_b) = (
        [str(x or '').strip().casefold() for x in p] for p in (a, b))
    id_a, id_b = ('' if x in hva.NOBODY or not x.strip('0') else x for x in (id_a, id_b))
    name_a, name_b = ('' if x in hva.NOBODY else x for x in (name_a, name_b))
    if id_a != id_b:
        return False
    same_name = bool(name_a) and name_a == name_b
    same_birth = bool(born_a) and born_a == born_b
    if not id_a:
        return same_name and same_birth
    return same_name or same_birth or not (name_a and name_b or born_a and born_b)


def _known(pid, name, born):
    """A patient (ID, name, birth date) without what says nothing: 'anonymous', '000'."""
    def said(x):
        x = ' '.join(x.casefold().split())
        return '' if x in hva.NOBODY or not x.strip('0') else x
    return said(pid).lstrip('0'), said(name), born


def _are_two(a, b):
    """Whether two patients, as _known has them, are certainly not one."""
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


def _as_who(pid, name, born, removed=False):
    pid, name = (' '.join(x.casefold().split()) for x in (pid, name))
    return pid.lstrip('0') or pid, name, born if born[:4] > '1900' else '', removed


def _who(ds):
    """Whose a header says it is: (ID, name, birth date, whether it was de-identified), '' for
    what it does not say.  Nobody was born in 1900: that is a date that was emptied."""
    return _as_who(_tag(ds, 'PatientID'), _person_name(_tag(ds, 'PatientName')),
                   _digits(_tag(ds, 'PatientBirthDate'), 8),
                   _tag(ds, 'PatientIdentityRemoved').upper() == 'YES')


class _Person:
    """What several headers say of one patient.  whos: as from _who, one with a number first."""

    def __init__(self, whos):
        self.whos = list(dict.fromkeys(whos))
        self.number, *_rest, self.removed = self.whos[0]
        self.known = [_known(*who[:3]) for who in self.whos]
        self.names, self.births = (
            {''.join(filter(str.isalnum, who[n])) or who[n] for who in self.whos if who[n]} for n in (1, 2))

    def is_not(self, other):
        """Whether they are two patients, or may be: then nothing that belongs to the one is put
        on the images of the other.  (_are_two is for a mark in the list of studies, which is of
        use only if it is rare.)  With the same number a name may be written in another way;
        without one the name and the birth date have to be the same."""
        if self.removed != other.removed or self.number and other.number and self.number != other.number:
            return True
        if self.known[0][0] and other.known[0][0]:
            return any(_are_two(a, b) for a in self.known for b in other.known)
        return any(a and b and not a & b for a, b in ((self.names, other.names), (self.births, other.births)))

    def has(self, other):
        return other.names <= self.names and other.births <= self.births


def _sort_out(loose, numbered=()):
    """loose: persons that may be the same; numbered: others, of whom all are different.
    -> (the persons there are, those that may be either of two)"""
    people = [*numbered, *loose]
    fits = [set() for _ in people]
    for i in range(len(numbered), len(people)):
        for j in range(i):
            if not people[i].is_not(people[j]):
                fits[i].add(j)
                fits[j].add(i)
    either = {i for i, others in enumerate(fits) if any(
        b not in fits[a] and not (i < len(numbered) and people[i].has(people[a]) and people[i].has(people[b]))
        for a, b in itertools.combinations(others, 2))}
    found, done = [], set(either)
    for i, person in enumerate(people):
        if i not in done:
            same = sorted(fits[i] - done)
            done.update(same)
            found.append(_Person([who for one in (person, *(people[j] for j in same)) for who in one.whos]))
    return found, [people[i] for i in sorted(either)]


def _rank(who):
    """In the order of how much they say, with the numbers first."""
    return not who[0], -sum(map(bool, who[:3])), who


def tell_apart(images, study_of):
    """Whose the files are that are opened together, [(path, header)]: some programs give those
    of all patients the same UIDs.  Every header gets
      who     what it says itself (_who)
      whose   (its study, a number for the patient in it, whether that is sure).  What may be of
              any of several patients of the study is by itself, and not sure.
    study_of(image) -> the study of one without a UID, or ''
    -> (the number of patients, whether there are files of which nobody can tell whose they are)"""
    studies, asked = {}, {}
    for image in images:
        path, ds = image
        ds.who = _who(ds)
        study = str(ds.get('StudyInstanceUID') or '').strip()
        if not study:
            folder = os.path.dirname(str(path))
            if (folder, ds.who) not in asked:
                asked[folder, ds.who] = study_of(image) or folder
            study = asked[folder, ds.who]
        studies.setdefault(study, []).append(ds)
    known, unknown = [], False
    for study, headers in studies.items():
        by_number, people, either = {}, [], []
        for who in sorted({ds.who for ds in headers}, key=_rank):
            by_number.setdefault(who[0], []).append(_Person([who]))
        loose = by_number.pop('', [])
        for same in by_number.values():                 # (there may be thousands)
            for found, of_all in zip(_sort_out(same), (people, either)):
                of_all += found
        people, others = _sort_out(loose, people)
        either += others
        whose = {who: (study, n, n < len(people)) for n, one in enumerate([*people, *either]) for who in one.whos}
        for ds in headers:
            ds.whose = whose[ds.who]
        known += people
        unknown = unknown or bool(either)
    # In two studies it is one patient if the number is the same or, where one has none, the name.
    patients, by_key = [], {}
    for one in sorted(known, key=lambda one: [_rank(who) for who in one.whos]):
        names = {(False, name) for name in one.names}
        keys = {(True, one.number)} if one.number else names
        if not keys:
            unknown = True
            continue
        found = sorted(set().union(*(by_key.get(key, ()) for key in keys)))
        n = next((n for n in found if not patients[n].is_not(one)), len(patients))
        patients[n:n + 1] = [_Person(patients[n].whos + one.whos) if n < len(patients) else one]
        for key in keys | names:
            by_key.setdefault(key, set()).add(n)
    return max(len(patients), 1), unknown and bool(patients)


def says_most(headers):
    """The one that says most about whose they are, of headers that tell_apart has seen."""
    return min(headers, key=lambda ds: _rank(ds.who))


def _people(records, listed):
    """-> [(name, ID)] of the patients whose files a study has besides those of
    the `listed` one, or [] if they may all be one patient's.  records:
    file.patient of the files.

    A name that is only written in another way is not another patient: that is
    common in hospitals, and nobody would look at the mark any more."""
    found, first = [], _known(listed[1], listed[0], '')
    for pid, name, born in sorted(map(json.loads, records), key=lambda r: (-sum(map(bool, r)), r)):
        who = _known(pid, name, born)
        if (name, pid) == listed and not first[2]:
            first = who
        if all(_are_two(who, other) for other, _shown in found):
            found.append((who, (name, pid)))
    if len(found) < 2:
        return []
    others = [shown for who, shown in found if _are_two(who, first)]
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
        self._written = {}                # (root id, digest of a collection.json) -> that of what we made of it
        self.marks_in = 0                 # goes up when annotations came in from elsewhere
        self._looks = {}                  # (path, frame) -> (its _signature, hv_marks.look_of then)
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
            if 'changed' not in {r[1] for r in conn.execute("PRAGMA table_info(file)")}:        # before v4.13
                conn.execute("ALTER TABLE file ADD COLUMN changed INTEGER")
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
        n_studies = {rid: (n, listed) for rid, n, listed in conn.execute(
            f"SELECT root_id, COUNT(*), SUM({_IS_LISTED}) FROM study_root GROUP BY root_id")}
        out = []
        for rid, kind, path, name, ctype, purpose, last_scan, n_files in conn.execute(
                "SELECT id, kind, path, name, ctype, purpose, last_scan, n_files FROM root "
                "ORDER BY name COLLATE NOCASE, id"):
            out.append({'id': rid, 'kind': kind, 'path': path, 'name': name,
                        'ctype': ctype, 'purpose': purpose or 'general',
                        'last_scan': last_scan, 'n_files': n_files,
                        'n_studies': (counted := n_studies.get(rid, (0, 0)))[1],
                        'n_waiting': counted[0] - counted[1],        # see waits_to_be_read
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
        for rid, rkind, rpath, rname, added in conn.execute(
                "SELECT id, kind, path, name, added_at FROM root").fetchall():
            if os.path.normcase(rpath) == os.path.normcase(path):
                return rid, 'exists', rname
            if _is_inside(path, rpath) and not (kind != 'folder' and rkind == 'folder'):
                return rid, 'inside', rname
            if _is_inside(rpath, path) and rkind == 'folder':
                inner.append((rid, rpath, added))
        if not name:
            name = os.path.basename(path) or path
        with conn:
            self._note_roots(conn)
            new_id = conn.execute(
                "INSERT INTO root(id, kind, path, name, ctype, added_at, rel) "
                "SELECT 1 + CAST(value AS INTEGER), ?, ?, ?, ?, ?, ? FROM meta WHERE key='last_root'",
                (kind, path, name, ctype, min([added or 0 for *_root, added in inner], default=time.time()),     # see _scan
                 _rel_to(path, self._home))).lastrowid
            self._note_roots(conn)
            made = {}
            for rid, rpath, _added in inner:
                prefix = os.path.relpath(rpath, path).replace(os.sep, '/')
                made.update({f'{prefix}/{p}': name for p, name in self.folders(rid).items()})
                conn.execute("UPDATE OR REPLACE file SET root_id=?, relpath=? || '/' || relpath "
                             "WHERE root_id=?", (new_id, prefix, rid))
                conn.execute("DELETE FROM study_root WHERE root_id=?", (rid,))
                conn.execute("DELETE FROM root WHERE id=?", (rid,))
                conn.executemany("DELETE FROM meta WHERE key=?", [(f"counted:{rid}",), (f"folders:{rid}",)])
                self._online.pop(rid, None)
            if inner:
                if made:
                    self._put_folders(new_id, made)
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
            for key, files in conn.execute("SELECT key, value FROM meta WHERE key LIKE 'unread:%'").fetchall():
                self._keep_unread(conn, key, json.loads(files))
            conn.executemany("DELETE FROM meta WHERE key=?", [
                (f"{what}:{root_id}",) for what in (
                    'manifest', 'scanned', 'whole', 'entries', 'parts', 'marks', 'counted', 'folders', 'copies')])
            self._prune(conn)
        self._online.pop(root_id, None)
        self._shrink()

    def refresh_online(self):
        """Check which folders are reachable.  Can block on a dead network
        drive, so call it from a background thread."""
        rows = self._conn().execute("SELECT id, path FROM root").fetchall()
        for rid, path in rows:
            self._online[rid] = os.path.isdir(path) and not self.why_away(rid)

    def root_online(self, root_id):
        return self._online.get(root_id, True)

    def check_root(self, root_id):
        """Look at one folder now -> whether it is reachable, and a collection still the
        one it was.  With another one in its place it counts as one that is away, and
        as long as nothing tells which one it is."""
        path = self.root_path(root_id)
        online = bool(path) and os.path.isdir(path) and not self.why_away(root_id)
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
        in the index, or out of it, and the next scan tries again.  One in a
        collection of de-identified copies that is not such a copy ('foreign')
        is not listed.  Nor is a study there with one that has to be read again
        ('waiting' counts these).

        One that was stopped may end late, on a slow drive, when the folder has
        been taken off the list: 'missing', as if it had never been there."""
        res = {'root_id': root_id, 'missing': False, 'offline': False, 'cancelled': False,
               'files': 0, 'read': 0, 'added': 0, 'removed': 0, 'unopened': 0, 'foreign': 0, 'waiting': 0,
               'seconds': 0.0,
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
        kind = self._kind(root_id)
        is_collection, is_anonymous = kind != 'folder', kind == 'anonymized'
        online = self.check_root(root_id)
        if not online:
            # Unplugged drive: keep the rows, the list shows them as offline.  Also with
            # another collection there: its images are not to be listed as this one's.
            res['offline'] = True
            return

        is_cancelled = cancel.is_set if cancel is not None else (lambda: False)
        if progress:
            progress(0, 0, False)
        parts = [] if is_collection else None        # nothing is ever deleted in a folder
        manifest = self._manifest_now(root_id) if is_collection else None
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

        # -2: noted as not DICOM up to v4.9.2, see _NOT_DICOM.
        # -1: of a study that is not listed for one of its rows, see _SEEN.  All its files:
        # any of them that can be read brings the name of the study back.
        known = {rel: sig for rel, *sig in conn.execute(
            "SELECT relpath, size, CASE WHEN series_id IS NULL AND patient IS NULL THEN -2 ELSE mtime_ns END, changed "
            "FROM file WHERE root_id=?", (root_id,))}
        if is_anonymous:
            known.update((rel, (size, -1, None)) for rel, size in conn.execute(
                "SELECT f.relpath, f.size FROM file f JOIN series se ON se.id = f.series_id "
                f"WHERE f.root_id=?1 AND se.study_uid IN ({_TO_READ})", (root_id,)).fetchall())
        gone = [(root_id, rel) for rel in known if rel not in found and not is_shut(rel)]
        # Files indexed up to v4.3 with an ID made from the folder's path are
        # read once more, for one that survives a move.
        old_ids = {} if is_collection else dict(conn.execute(
            "SELECT f.relpath, se.study_uid FROM file f "
            "JOIN series se ON se.id = f.series_id WHERE f.root_id=? "
            "AND (se.series_uid LIKE 'x-series-%' OR se.study_uid LIKE 'x-study-%')", (root_id,)))
        # Those of an index up to v4.12 do not say when they were changed.  They need not be read
        # again if that was before the folder was added.  (A day before: clocks differ.)  That
        # leaves out what was put there later by copying on Windows, which brings the time along.
        since = ((root[1] or 0) - 86400) * 1e9
        settled = [rel for rel, sig in found.items() if sig[2] and sig[2] < since and rel in known
                   and known[rel][2] is None and tuple(known[rel][:2]) == sig[:2]]
        for k in range(0, len(settled), 5000):
            with self._writing(root_id, root):
                conn.executemany("UPDATE file SET changed=? WHERE root_id=? AND relpath=?",
                                 [(found[rel][2], root_id, rel) for rel in settled[k:k + 5000]])
        known.update((rel, found[rel]) for rel in settled)
        todo = {rel for rel, sig in found.items() if rel not in known or not _is_same(known[rel], sig) or rel in old_ids}
        # One that was left out for another one of the same image (_TWICE) is read again when
        # anything in its folder has changed.  (-1: also when it is not reached this time.)
        stirred = {rel.rpartition('/')[0] for rel in itertools.chain(todo, (rel for _id, rel in gone))}
        twins = [rel for (rel,) in conn.execute(
            "SELECT relpath FROM file WHERE root_id=? AND series_id IS NULL AND patient=?", (root_id, _TWICE[-1]))
            if rel in found and rel.rpartition('/')[0] in stirred]
        if twins:
            with self._writing(root_id, root):
                conn.executemany("UPDATE file SET size=-1 WHERE root_id=? AND relpath=?", [(root_id, rel) for rel in twins])
        todo = sorted(todo.union(twins))
        kinds = {}
        for rel in found:
            kinds.setdefault(rel.rpartition('/')[0], set()).add(rel.lower().endswith('.dcm'))
        mixed = {folder for folder, both in kinds.items() if len(both) == 2}
        synthetic = _SyntheticIds(conn, root_id, root_path, found, is_collection, not shut)
        res['files'], res['removed'] = len(found), len(gone)
        res['unopened'] = max(sum(rel not in found for rel in known) - len(gone), len(shut))

        def is_whole(yes):
            """Whether the index has all there is in a collection."""
            if is_collection:
                conn.execute("INSERT OR REPLACE INTO meta(key, value) VALUES(?, ?)",
                             (f"whole:{root_id}", '1' if yes else ''))
        if gone or todo and is_collection:
            with self._writing(root_id, root):
                is_whole(False)
                conn.executemany("DELETE FROM file WHERE root_id=? AND relpath=?", gone)

        total = len(todo)
        done = since_notify = 0
        now = time.time()
        first = {}                      # UID, or (study UID, series UID) -> its row, from its first file
        studies, series, files = {}, {}, []             # not written yet
        was_listed = False              # one that is not a copy, up to now
        new = set()                     # those that are in res['added']

        def is_as_before(rel, r):
            """Whether a file says the same as before: some program has only touched it."""
            if rel not in known or known[rel][0] != found[rel][0] or known[rel][1] not in (None, -1, found[rel][1]):
                return False
            says = _index_rows(root_id, rel, found[rel], r, now, is_anonymous)[2][-1]
            return known[rel][1] in (None, -1) or conn.execute(
                "SELECT f.sop_uid, IFNULL(f.patient, ?), se.study_uid, se.series_uid FROM file f LEFT JOIN series se "
                "ON se.id = f.series_id WHERE f.root_id=? AND f.relpath=?", (says, root_id, rel)).fetchone() == (
                r['sop_uid'], says, r['study_uid'], r['series_uid'])

        def write():
            # With all their studies and series, also those written before: the
            # index may have been emptied meanwhile, and a file whose series is
            # not there would be taken for one that is not DICOM.
            _write_rows(conn, studies.values(), series.values(), files, is_anonymous)
            out = self._leave_out_twins(conn, root_id, root_path, mixed.intersection(
                file[1].rpartition('/')[0] for file in files))
            res['added'] -= len(new & out)
            for written in studies, series, files:
                written.clear()

        def pool_failed(exc):
            res['pool_error'] = repr(exc)

        paths = [_abs(root_path, rel) for rel in todo]
        for offset, recs in _read_in_batches(paths, get_executor, discard_executor,
                                             is_cancelled, pool_failed):
            for k, r in enumerate(recs):
                rel = todo[offset + k]
                sig = found[rel]
                if r is UNOPENED:
                    res['unopened'] += 1
                    continue
                if r is None:
                    files.append((root_id, rel, *sig, *_NOT_DICOM))
                    continue
                if is_anonymous and not r['is_a_copy']:
                    files.append((root_id, rel, *sig, *_NOT_A_COPY))
                    was_listed = was_listed or known.get(rel, (0, 0))[1] == -1
                    continue
                if not (r['study_uid'] and r['series_uid']):
                    try:
                        synthetic.fill_in(rel, r)
                    except _NotNow:
                        res['unopened'] += 1
                        continue
                if rel in old_ids and old_ids[rel] != r['study_uid']:
                    synthetic.renamed[old_ids[rel]] = r['study_uid']
                study, one, file = _index_rows(root_id, rel, sig, r, now, is_anonymous)
                studies[study[0]] = first.setdefault(study[0], study)
                series[one[:2]] = first.setdefault(one[:2], one)
                files.append(file)
                if not (rel in old_ids or is_as_before(rel, r)):
                    res['added'] += 1
                    new.add(rel)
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
            if was_listed:
                self._to_shrink(conn)
            if not res['cancelled']:
                conn.execute("UPDATE root SET last_scan=? WHERE id=?", (time.time(), root_id))
                is_whole(not res['unopened'])
        res['foreign'] = conn.execute("SELECT COUNT(*) FROM file WHERE root_id=? AND series_id IS NULL AND patient=?",
                                      (root_id, _NOT_A_COPY[-1])).fetchone()[0] if is_anonymous else 0
        res['waiting'] = conn.execute(
            f"SELECT COUNT(*) FROM study_root WHERE root_id=? AND NOT {_IS_LISTED}", (root_id,)).fetchone()[0]
        if is_collection and not res['cancelled']:
            self.sync_collection(root_id, manifest, self._images_to_note(root_id))
        elif not is_collection and (made := self.folders(root_id)):
            there = {p: name for p, name in made.items() if os.path.isdir(_abs(root_path, p))}
            with self._writing(root_id, root):
                self._put_folders(root_id, there)
        res['seconds'] = time.monotonic() - t0

    @staticmethod
    def _leave_out_twins(conn, root_id, root_path, folders):
        """Where a folder has images without .dcm besides those with it, they can be the same
        ones twice (hv_dicom.without_twins).  Note that of them -> their paths."""
        def is_dcm(rel):
            return rel.lower().endswith('.dcm')
        out = set()
        for folder in folders:
            lo, hi = (folder + '/', folder + '0') if folder else ('', '\U0010ffff')        # ('0' follows '/')
            images = [(rel, size, who) for rel, size, *who in conn.execute(
                "SELECT relpath, size, sop_uid, series_id, instance_number, patient FROM file "
                "WHERE root_id=? AND relpath>=? AND relpath<? AND series_id IS NOT NULL", (root_id, lo, hi))
                if rel.rpartition('/')[0] == folder]
            twins = {}
            for rel, size, who in images:
                if is_dcm(rel):
                    twins.setdefault((*who, None if who[0] else size), []).append(rel)
            for rel, size, who in images:
                others = () if is_dcm(rel) else twins.get((*who, None if who[0] else size), ())
                if others and (who[0] or _same_bytes(_abs(root_path, rel), [_abs(root_path, o) for o in others])):
                    out.add(rel)
        conn.executemany("UPDATE file SET sop_uid=?, series_id=?, mtime_ns=IFNULL(mtime_ns, ?), instance_number=?, "
                         "patient=? WHERE root_id=? AND relpath=?", [(*_TWICE, root_id, rel) for rel in out])
        return out

    def waits_to_be_read(self, root_id):
        """Whether there are studies in this collection of de-identified copies that are
        not listed before they are read again, as an earlier version has indexed some of
        it: see _SEEN."""
        return self._kind(root_id) == 'anonymized' and any(self._conn().execute(sql, (root_id,)).fetchone() for sql in (
            f"SELECT 1 FROM study_root WHERE root_id=? AND NOT {_IS_LISTED} LIMIT 1", f"{_TO_READ} LIMIT 1"))

    def unread(self, study_uids, root_id=None, whole=False):
        """{folder id: [paths in it]} of the files that have to be read again
        before these studies are shown, copied or taken away: where an index up
        to v4.9.0 may have mixed up two patients (see _shared_series), theirs
        and all others of a series with the same UID.  Not their de-identified
        copies: see _SEEN.  Of one folder, or of all that can be reached.
        whole: also every other such file of the folders these studies are in.
        A series that one of them lacks may be listed under another patient,
        and nothing here tells which."""
        conn, out = self._conn(), {}
        if not conn.execute("SELECT 1 FROM file WHERE mtime_ns IS NULL AND series_id>0 LIMIT 1").fetchone():
            return out
        uids = {uid for study in study_uids for (uid,) in conn.execute(
            "SELECT series_uid FROM series WHERE study_uid=?", (study,))}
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
        return {rid: sorted(rels) for rid, rels in out.items()
                if rels and self._kind(rid) != 'anonymized' and self.check_root(rid)}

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
                    if rec and rec[1]['study_uid'] and rec[1]['series_uid']:
                        read[rel] = _index_rows(root_id, rel, *rec, now)
            done += len(rels)
            with contextlib.suppress(_Gone):
                with self._writing(root_id, root):
                    rows = [read[rel] for (rel,) in conn.execute(
                        "SELECT relpath FROM file WHERE root_id=? AND mtime_ns IS NULL AND series_id>0", (root_id,))
                        if rel in read]
                    _write_rows(conn, {study[0]: study for study, _s, _f in rows}.values(),
                                {one[:2]: one for _s, one, _f in rows}.values(), [file for _s, _o, file in rows])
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
                f"SELECT DISTINCT f.patient {_ROWS_OF_STUDY} AND f.patient IS NOT NULL", (uid, root_id)))
        whose = f"CASE WHEN {_COUNTS} THEN f.patient END"
        rows = conn.execute(
            f"SELECT se.study_uid, COUNT(*), MIN(f.relpath), MAX(f.relpath), MIN({whose}), MAX({whose}) "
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
                f"SELECT study_uid, root_id, n_files, subdir, patients FROM study_root WHERE {_IS_LISTED}"):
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
        mid_path (the middle file of study_files, for a thumbnail) and certain:
        False while it may be another patient's (see unread)."""
        root = self.root_path(root_id)
        if root is None:
            return []
        out, cur, first = [], None, {}
        for suid, num, desc, mod, rel, certain, *image in self._conn().execute(
                "SELECT se.series_uid, se.number, se.description, se.modality, f.relpath, f.mtime_ns IS NOT NULL, "
                "       f.sop_uid, se.id, f.instance_number "
                f"{_FILES_OF_STUDY} "
                "ORDER BY se.number IS NULL, se.number, se.series_uid, "
                "         f.instance_number IS NULL, f.instance_number, f.relpath",
                (study_uid, root_id)):
            if cur is None or cur['series_uid'] != suid:
                cur = {'series_uid': suid, 'number': num, 'description': desc or '',
                       'modality': mod or '', 'certain': True, '_rels': []}
                out.append(cur)
            cur['_rels'].append(first.setdefault(tuple(image), rel) if image[0] else rel)    # not a second copy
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

    def places_of(self, paths, real=False):
        """{(UID under which the study of a file is listed, id of its folder)} for files.
        real: by where a link leads to.  This asks the disk."""
        conn, found = self._conn(), set()
        roots = conn.execute("SELECT id, path FROM root").fetchall()
        if real:
            follow = lru_cache(maxsize=None)(os.path.realpath)
            paths = [os.path.join(follow(os.path.dirname(path)), os.path.basename(path)) for path in paths]
            roots = [(rid, _norm_path(follow(root))) for rid, root in roots if self.root_online(rid)]
        for path in map(_norm_path, paths):
            for rid, root in roots:
                row = conn.execute("SELECT se.study_uid FROM file f JOIN series se ON se.id = f.series_id "
                                   "WHERE f.root_id=? AND f.relpath=?", (rid, _rel_to(path, root))
                                   ).fetchone() if _is_inside(path, root) else None
                if row:
                    found.add((row[0], rid))
                    break
        return found

    def study_at(self, path):
        """UID under which the study of a file is listed, '' if the file is not."""
        return next((uid for uid, _rid in self.places_of([path])), '')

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

    def _measured(self, study_uid):
        return [m for m in self.marks_of(study_uid) if m['type'] in hvm.MEASURED and 'value' in m]

    def looks_to_read(self, study_uids):
        """{path: [frames]} of the images on which something was measured in these studies, as far as
        _look_of() has to read them: measurements() and measured_in() ask for them."""
        out, roots = {}, {}
        for uid in study_uids:
            frames = {}
            for m in self._measured(uid):
                if 'look' in m:
                    frames.setdefault(m['image'], set()).add(m['frame'])
            for rid, rel, sop in self._conn().execute(
                    "SELECT f.root_id, f.relpath, f.sop_uid FROM series se CROSS JOIN file f ON f.series_id = se.id "
                    f"WHERE se.study_uid=? AND {_COUNTS}", (uid,)).fetchall() if frames else ():
                if rid not in roots:
                    roots[rid] = self.root_path(rid) if self.root_online(rid) else ''
                if sop in frames and roots[rid]:
                    path = _abs(roots[rid], rel)
                    with contextlib.suppress(OSError):
                        sig = _signature(path)
                        out[path] = [n for n in sorted(frames[sop]) if self._looks.get((path, n), ('',))[0] != sig]
        return {path: frames for path, frames in out.items() if frames}

    def read_looks(self, files, is_cancelled=lambda: False, progress=lambda n: None):
        """Read these, of looks_to_read(): several at a time, they may be on a slow drive."""
        def read(item):
            if not is_cancelled():
                path, frames = item
                with contextlib.suppress(OSError):
                    sig = _signature(path)
                    self._looks.update(((path, n), (sig, look)) for n, look in hvm.looks_in(path, frames).items())
        with ThreadPoolExecutor(4) as pool:
            for n, _done in enumerate(pool.map(read, files.items()), 1):
                progress(n)

    def _look_of(self, path, frame):
        """What an image in a file looks like now (hv_marks.look_of); None if it cannot be read."""
        with contextlib.suppress(OSError):
            if path and self._looks.get((path, frame), ('',))[0] != _signature(path):
                self._looks.pop((path, frame), None)
                self.read_looks({path: [frame]})
            return self._looks.get((path, frame), (None, None))[1]

    def _may_be_on(self, mark, path):
        """Whether something was drawn on an image in this file, or on another one that has its UID;
        None when that cannot be told: it is away, or the mark was made before v4.13."""
        return hvm.looks_like(mark['look'], self._look_of(path, mark['frame']), mark['type']) if 'look' in mark else None

    def measurements(self, study_uid):
        """[(mark, {'number', 'series', 'modality', 'image', 'patient'} of where it is)]:
        what was measured in a study, in the order of its images.  patient: the
        (name, ID) in that file, None in place of what cannot be told: several files
        can have the same UID and say different things (those of two patients, or an
        original and a copy without the name), and the file may be gone.  Whom the
        study is listed under is no answer: that may be another of them."""
        marks = self._measured(study_uid)
        files = self._conn().execute(
            "SELECT f.sop_uid, se.id, f.instance_number, se.number, se.description, se.modality, "
            "       f.patient, f.root_id, f.relpath, f.size, f.mtime_ns, f.changed, se.series_uid "
            "FROM series se CROSS JOIN file f ON f.series_id = se.id "
            f"WHERE se.study_uid=? AND {_COUNTS}", (study_uid,)).fetchall() if marks else []
        shared, with_uid = hvm.shared_uids(row[:3] for row in files), {}
        for row in files:
            with_uid.setdefault(row[0], []).append(row)
        # ('': one that is away.  Each file on a dead network drive would be waited for.)
        roots = {rid: self.root_path(rid) if self.root_online(rid) else '' for rid in {row[7] for row in files}}

        @lru_cache(maxsize=None)
        def says(row, look=False):
            """(name, ID) in a file, or None for both if it is not the one that the index has, or
            may not be.  look: read it, though the index has what it says."""
            sop, _id, image, *_series, patient, rid, rel, size, mtime, changed, series = row
            who, path, there = patient and tuple(json.loads(patient)), _abs(roots[rid], rel), None
            with contextlib.suppress(OSError):          # (gone, or on a drive that is: what it said then)
                there = roots[rid] and _signature(path)
            if not who and changed is None and there:           # (of an index up to v4.9.0)
                changed = there[2]
            changed = there and not _is_same((size, mtime, changed), there)
            if there and (look or changed or not who):          # (one of version 2 may not say)
                rec = read_index_record(path)
                same = rec and (rec['sop_uid'], rec['instance_number']) == (sop, image) and all(
                    uid == known if uid else known.startswith('x') for uid, known in (
                        (rec['study_uid'], study_uid), (rec['series_uid'], series)))
                now = same and (rec['patient_id'], rec['patient_name'], rec['birth_date'])
                if not same or (now != who if who else changed):
                    return None, None
                who = now
            return (who[1], who[0]) if who else (None, None)

        def place(mark):
            uid = mark['image']
            rows = [r for r in with_uid.get(uid) or by_content.get(uid, ())        # the files that may have it
                    if self._may_be_on(mark, roots[r[7]] and _abs(roots[r[7]], r[8])) is not False]
            row = rows[0] if len({r[1:3] for r in rows}) == 1 else None             # (else it may be several images)
            number, desc, modality = row[3:6] if row else (None, '', '')
            return dict(number=number, series=desc or '', modality=modality or '', image=row[2] if row else None,
                        patient=all_say(says(r, uid in by_content) for r in rows) if rows else (None, None))
        by_content, missing = {}, {m['image'] for m in marks if m['image'].startswith('x-')}
        own = not study_uid.startswith('x')             # (without one it may be another study's UID, too)
        for uid, rows in with_uid.items():
            if own and uid and uid not in shared and len({(row[6] or '').strip() for row in rows}) == 1:
                continue
            for row in rows:            # these have to be read
                if not missing:
                    break
                with contextlib.suppress(OSError):
                    found = roots[row[7]] and hvm.content_id(_abs(roots[row[7]], row[8]))
                    if found in missing:
                        by_content[found] = [row]
                        missing.discard(found)
        return sorted(((m, place(m)) for m in marks), key=hvm.in_order)

    def measured_in(self, study_uid, root_id, marks=None):
        """[(mark, record of the file it is on, as from index_record)] for a collection of
        de-identified copies: what was measured in a study (or marks: these).  None for
        the record: not for certain on an image there.  A file elsewhere can have the UIDs
        of a copy, and what is drawn on it may be on the copy, too.  So every file with the UID
        that may be the one (_may_be_on) has to be the same as the one there, and that the one of the last scan: another may
        have been put in its place.  All that is said is from that file, too: the rows of a
        study and its series are those of every folder that has it."""
        marks = self._measured(study_uid) if marks is None else marks
        roots, with_uid, here, ids, found = {}, {}, [], {}, {}
        for row in self._conn().execute(        # (as _index_rows has them)
                "SELECT f.root_id, f.relpath, f.size, f.mtime_ns, f.changed, f.sop_uid, se.study_uid, se.series_uid, "
                "f.instance_number, f.patient FROM series se CROSS JOIN file f ON f.series_id = se.id "
                f"WHERE se.study_uid=? AND {_COUNTS} ORDER BY f.relpath", (study_uid,)).fetchall() if marks else ():
            rid = row[0]
            if rid not in roots:        # ('': one that is away.  Each file on a dead network drive would be waited for.)
                roots[rid] = self.root_path(rid) if self.root_online(rid) else ''
            path = _abs(roots[rid], row[1]) if roots[rid] else None
            with_uid.setdefault(row[5], []).append((path, row[2]))
            if rid == root_id and path:
                here.append((path, tuple(row)))

        def content(path):
            if path not in ids:
                ids[path] = None
                with contextlib.suppress(OSError):
                    ids[path] = path and hvm.content_id(path)
            return ids[path]

        @lru_cache(maxsize=None)
        def record(path, row, others):
            """What it says, if it is that of the last scan, and the others are the same to the last byte"""
            try:
                sig, rec = _signature(path), read_index_record(path)
                if rec and rec['is_a_copy'] and row == _index_rows(
                        root_id, row[1], sig, rec, 0, is_copy=True)[2] and all(
                        other and (other == path or filecmp.cmp(path, other, shallow=False)) for other in others):
                    return rec
            except OSError:
                pass
        filecmp.clear_cache()

        def of(mark):
            uid = mark['image']
            if uid not in with_uid:
                return found.get(uid)
            those = {path for path, _size in with_uid[uid] if self._may_be_on(mark, path) is not False}
            return next((record(path, row, tuple(those)) for path, row in here if row[5] == uid and path in those), None)
        missing = {m['image'] for m in marks if m['image'].startswith('x-')}
        for path, row in sorted(here, key=lambda file: len(with_uid[file[1][5]]) == 1):
            if not missing:             # (all of a study may have to be read: those first that had to be told apart)
                break
            uid = content(path)
            if uid in missing:          # (another large file may have that, too; one that is away or in use can not say)
                found[uid] = record(path, row, tuple(
                    other for other, size in with_uid[row[5]]
                    if content(other) == uid or not content(other) and size == row[2] > hvm.SEEN_WHOLE))
                missing.discard(uid)
        return [(m, of(m)) for m in marks]

    def _sync_marks(self, root_id, root, studies):
        """Bring the annotations on a collection's images and its files of them
        into step.  Only those that changed on either side since the last time
        are read; that is known from what this library remembers of both.
        Everything is read before anything is written: the folder may be
        write-protected.  The file of a study that is not in the collection (any
        more) stays as it is: nothing there is deleted but by the user."""
        conn, folder = self._conn(), root[0]
        if hvc.leads_out(folder, hvm.FOLDER):
            return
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
                os.replace(path, f"{path}{hvc.DAMAGED}{time.strftime('%Y%m%d-%H%M%S')}")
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
            for rid, root, kind in sorted(roots, key=lambda r: -len(r[1])):      # a collection can be in a
                if _is_inside(path, root):                                       # folder: the inner one first
                    rel = os.path.relpath(path, root).replace(os.sep, '/')
                    return ('dir', rid, rel) if kind == 'folder' or rel in self.folders(rid) else None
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
        self.set_setting(f"scanned:{rid}", digest)
        self.set_setting(f"whole:{rid}", '1')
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

    # ── folders in them, and sub-collections ──────────────────
    def folders(self, root_id):
        """{path: name} of the sub-collections of a collection; of a registered
        folder, the folders that were made in it here, in which there may be
        nothing to index yet.  Paths are relative to it, with '/'."""
        try:
            return dict(json.loads(self.setting(f"folders:{root_id}", '{}')))
        except (ValueError, TypeError):
            return {}

    def _put_folders(self, root_id, folders):
        self._conn().execute("INSERT OR REPLACE INTO meta(key, value) VALUES(?, ?)", (
            f"folders:{root_id}", json.dumps(folders, ensure_ascii=False)))

    def make_folder(self, root_id, above, name):
        """Make an empty folder in a registered one, in its folder `above` ('' = in
        itself) -> its path.  ValueError for a name that no folder can have,
        FileExistsError, OSError."""
        name = str(name).strip()
        if not hvc.can_be_a_folder(name) or above and not hvc.is_inner(above):
            raise ValueError("name")
        root, path = self._root_now(root_id), f'{above}/{name}' if above else name
        os.mkdir(_abs(root[0], path))
        with self._writing(root_id, root):
            self._put_folders(root_id, {**self.folders(root_id), path: name})
        return path

    def make_sub(self, root_id, above, name):
        """Make a sub-collection, in the one at `above` ('' = in the collection itself)
        -> its path.  FileExistsError when there is one of that name, ValueError
        ('name', 'deep') when it cannot be, OSError."""
        name, dir_name = str(name).strip(), hvc.sub_dir_name(name)
        if not dir_name:
            raise ValueError("name")
        folder, root = self._collection_path(root_id), self._root_now(root_id)

        def make(folders):
            if above and above not in folders:
                raise FileNotFoundError(errno.ENOENT, "folder is gone")
            if above:
                hvc.keep_in(folder, above)
            beside = [p for p in folders if p.rpartition('/')[0] == above]
            if any(folders[p].casefold() == name.casefold() for p in beside):
                raise FileExistsError(errno.EEXIST, "folder exists")
            if made:                             # (another PC wrote collection.json just then)
                return {**folders, made[0]: name}
            for n in itertools.count(1):         # two names can come to the same folder: 4/5 and 4:5
                path = '/'.join(x for x in (above, dir_name if n == 1 else f'{dir_name}_{n}') if x)
                if path not in folders and not os.path.lexists(_abs(folder, path)):
                    break
            if path.count('/') >= hvc.SUB_DEPTH or not hvc.sub_fits(folder, path):
                raise ValueError("deep")
            os.makedirs(_abs(folder, path))
            made.append(path)
            return {**folders, path: name}
        made = []
        try:
            self._change_folders(root_id, root, make)
        except OSError:
            for path in made:                   # nothing knows of it
                with contextlib.suppress(OSError):
                    os.rmdir(_abs(folder, path))
            raise
        return made[0]

    def rename_sub(self, root_id, path, name):
        """Change the name that a sub-collection is shown with.  Its folder keeps its
        own, as that of a collection does.  Raises as make_sub."""
        name = str(name).strip()
        if not name:
            raise ValueError("name")

        def rename(folders):
            if path not in folders:
                raise FileNotFoundError(errno.ENOENT, "folder is gone")
            if any(p != path and p.rpartition('/')[0] == path.rpartition('/')[0]
                   and other.casefold() == name.casefold() for p, other in folders.items()):
                raise FileExistsError(errno.EEXIST, "folder exists")
            return {**folders, path: name}
        self._change_folders(root_id, self._root_now(root_id), rename)

    def drop_sub(self, root_id, path):
        """Take a sub-collection, and those in it, off the collection -> whether it was:
        not while there is a study in it.  Raises Behind when that is not known.
        Of the folders only theirs go, and only as far as they are empty."""
        if not self.is_current(root_id) or self.studies_in(root_id, path, waiting=True):
            raise Behind
        mine = [p for p in self.folders(root_id) if p == path or p.startswith(path + '/')]
        if not mine or self.studies_in(root_id, path):
            return False
        folder = self._collection_path(root_id)
        self._change_folders(root_id, self._root_now(root_id), lambda folders: {
            p: name for p, name in folders.items() if p not in mine})
        for p in sorted(mine, key=len, reverse=True):
            with contextlib.suppress(OSError):
                if not hvc.leads_out(folder, p):
                    os.rmdir(_abs(folder, p))
        return True

    def is_current(self, root_id):
        """Whether nobody else has written collection.json since the last scan.  If
        not, a study may be somewhere else by now, with a new memo, or there is
        one more, and the index does not know."""
        with self._manifest_lock:
            return self._same_but_for_us(
                root_id, self.setting(f"scanned:{root_id}", None), self._manifest_now(root_id))

    def why_away(self, root_id):
        """Why nothing is to be done with what is in the folder of a collection: 'other'
        when that is one of another kind by now, 'unsure' when nothing tells whether it
        is (collection.json cannot be read just now).  '' when it is the one that was
        listed, and for a registered folder."""
        try:
            self._manifest(root_id)
        except hvc.OtherCollection:
            return 'other'
        except OSError:
            return 'unsure'
        except ValueError:          # damaged, but the images are those of the index
            pass
        return ''

    def _kind(self, root_id):
        row = self._conn().execute("SELECT kind FROM root WHERE id=?", (root_id,)).fetchone()
        return row[0] if row else 'folder'

    def _manifest(self, root_id):
        """hv_collection.load_manifest.  Raises OtherCollection when it is not of the
        kind, or not with the numbers, that this library knows: what goes in there by
        the rules of the one that was listed could be a patient's name.  One that is
        damaged, or missing, is only made anew where the copies are that are in the index;
        OSError when that cannot be told, as when it cannot be read."""
        folder, damaged = self._collection_path(root_id), None
        try:
            man, digest = hvc.load_manifest(folder)
            ctype = '' if man is None else str(man.get('type') or 'general')
        except hvc.DamagedManifest as exc:
            damaged, ctype = exc, exc.ctype
        row = self._conn().execute("SELECT ctype FROM root WHERE id=?", (root_id,)).fetchone()
        if row and (ctype != (row[0] or 'general') if ctype else not self._is_known(root_id, folder)):
            raise hvc.OtherCollection(errno.EPERM, "another collection is in this folder now")
        if damaged:
            raise damaged
        return man, digest

    def _is_known(self, root_id, folder):
        """Whether this is the collection that the index knows, asked when no collection.json
        says which one it is: files that it has are there, or no image at all is.  OSError
        when not all of it can be looked at.

        Among them there may be some that the index has not seen: the program, or the PC,
        stopped while they were copied in.  Or it is another collection, and a few of our
        files were put back into it: then those are not what ours has."""
        conn, shut, others = self._conn(), set(), []
        found = _walk_candidates(folder, lambda: False, parts=[], shut=shut, others=others)
        if shut:
            raise OSError(errno.EACCES, "a folder cannot be looked into")
        known = dict(conn.execute(
            "SELECT relpath, size FROM file WHERE root_id=? AND series_id IS NOT NULL", (root_id,)))
        new = [rel for rel, sig in found.items() if known.get(rel) != sig[0]]
        if len(new) == len(found):
            return not found and not others
        ctype = conn.execute("SELECT ctype FROM root WHERE id=?", (root_id,)).fetchone()[0]
        set_id = hvc.set_of(ctype)
        given = {uid for (uid,) in conn.execute("SELECT new_uid FROM anon_study WHERE set_id=?", (set_id,))}
        for rel in {rel.rpartition('/')[0]: rel for rel in new}.values():       # one of each series
            rec = read_index_record(_abs(folder, rel))
            if rec is UNOPENED:
                raise OSError(errno.EACCES, "an image cannot be read")
            if rec and (rec['is_a_copy'] != bool(set_id) or given and rec['study_uid'] not in given):
                return False
        return True

    def _manifest_now(self, root_id):
        """Digest of collection.json, '' without one, None when it cannot be read."""
        try:
            return self._manifest(root_id)[1]
        except (OSError, ValueError):
            return None

    def _wrote(self, root_id, was, now):
        """We have written collection.json: its digest was `was`."""
        self._written[root_id, was] = now
        if self.setting(f"scanned:{root_id}") == was:
            self.set_setting(f"scanned:{root_id}", now)

    def _same_but_for_us(self, root_id, was, now):
        """Whether collection.json went from digest `was` to `now` by our hands alone."""
        passed = set()
        while was != now and was not in passed and (root_id, was) in self._written:
            passed.add(was)
            was = self._written[root_id, was]
        return was is not None and was == now

    def studies_in(self, root_id, path='', waiting=False):
        """UIDs of the studies in a folder, all or those in the folder `path` of it.
        waiting: of those that are not listed yet, see waits_to_be_read."""
        return [uid for uid, sub in self._conn().execute(
            f"SELECT study_uid, subdir FROM study_root WHERE root_id=? AND {'NOT ' * waiting}{_IS_LISTED}", (root_id,))
            if not path or sub == path or (sub or '').startswith(path + '/')]

    @_when_settled
    def _change_folders(self, root_id, root, change):
        """change({path: name}) -> what it is to be, in collection.json and here."""
        folder = root[0]
        with self._manifest_lock:
            man, digest = self._load_or_replace(folder, root_id)
            mine = digest == self.setting(f"manifest:{root_id}")
            folders = change(self._folders_with(root_id, man))
            hvc.folders_to(man, folders)
            written = hvc.save_manifest(folder, man, digest)
            self._wrote(root_id, digest, written)
            with self._writing(root_id, root):
                self._put_folders(root_id, folders)
                if mine:            # else sync_collection still has to take in what others wrote
                    self._agree(root_id, man, written)

    def _folders_with(self, root_id, man):
        """The sub-collections here and in collection.json, as merge_user.  Where that
        has no word about them they were not taken away: another version has made it."""
        mine = self.folders(root_id)
        if not isinstance(man.get('folders'), dict):
            return mine
        base = json.loads(self.setting(f"entries:{root_id}", '{}')).get('folders')
        return hvc.merge_folders(base, mine, hvc.folders_of(man))

    @_when_settled
    def _change_entries(self, root_id, change):
        """change(studies) in collection.json; written unless that returns False."""
        folder = self._collection_path(root_id)
        with self._manifest_lock:
            man, digest = self._load_or_replace(folder, root_id)
            mine = digest == self.setting(f"manifest:{root_id}")
            if change(man['studies']) is False:
                return
            written = hvc.save_manifest(folder, man, digest)
            self._wrote(root_id, digest, written)
            if mine:            # else sync_collection still has to take in what others wrote
                self.set_setting(f"manifest:{root_id}", written)

    def _study_dir(self, root_id, study_uid):
        """The folder of a study in a collection, 'sub/study', from where its files
        are: <folder>/<series>/<file>.  '' when that is not one folder for all."""
        conn = self._conn()
        all_in = conn.execute("SELECT subdir FROM study_root WHERE root_id=? AND study_uid=?",
                              (root_id, study_uid)).fetchone()
        one = conn.execute(f"SELECT f.relpath {_ROWS_OF_STUDY} LIMIT 1", (study_uid, root_id)).fetchone()
        if not all_in or not one or one[0].count('/') < 2:
            return ''
        where = one[0].rsplit('/', 2)[0]
        return where if all_in[0] == where or all_in[0].startswith(where + '/') else ''

    def move_copies(self, root_id, study_uids, into=''):
        """Put studies of a collection into one of its sub-collections, or ('') directly
        into the collection -> (UIDs of those moved, UIDs of those that could not be).

        Their folders are renamed, nothing is copied.  One that holds another study as
        well, or that some program does not let go of, stays.  Raises Behind."""
        folder, root = self._collection_path(root_id), self._root_now(root_id)
        conn, moved, stayed = self._conn(), {}, []
        rename = partial(hvc.when_free, os.rename)
        if not self.is_current(root_id):
            raise Behind
        if into and (into not in self.folders(root_id) or hvc.leads_out(folder, into)):
            return [], list(study_uids)
        for uid in study_uids:
            old = self._study_dir(root_id, uid)
            if old and old.rpartition('/')[0] == into:
                continue
            if not old or hvc.leads_out(folder, old) or self._shared_dir(root_id, uid, old):
                stayed.append(uid)
                continue
            name = old.rpartition('/')[2]
            new = next(p for p in ('/'.join(x for x in (into, n) if x) for n in itertools.chain(
                (name,), (f'{name}_{n}' for n in itertools.count(2)))) if not os.path.lexists(_abs(folder, p)))
            try:
                os.makedirs(os.path.dirname(_abs(folder, new)), exist_ok=True)
                rename(_abs(folder, old), _abs(folder, new))
            except OSError:
                stayed.append(uid)
                rename = os.rename              # waited for once: not for each of a hundred
                continue
            moved[uid] = new
            with self._writing(root_id, root):
                conn.execute("UPDATE OR REPLACE file SET relpath = ? || substr(relpath, ?) WHERE root_id=? "
                             "AND relpath>? AND relpath<?",
                             (new, len(old) + 1, root_id, old + '/', old + '0'))      # '0' comes after '/'
        def enter(studies):
            for uid, new in moved.items():
                studies.setdefault(uid, {'added': time.strftime('%Y-%m-%dT%H:%M:%S')})['dir'] = new
        if moved:
            self._recount(root_id, root)
            with contextlib.suppress(OSError):      # they have moved: sync_collection enters it later
                self._change_entries(root_id, enter)
        return list(moved), stayed

    def _shared_dir(self, root_id, study_uid, name):
        """Whether files of another study are in that folder of a collection, or some
        that are being copied into it, on another PC."""
        folder = self._collection_path(root_id)
        if self._conn().execute(
                "SELECT 1 FROM file f JOIN series se ON se.id = f.series_id WHERE f.root_id=? "
                "AND f.relpath>? AND f.relpath<? AND se.study_uid<>? LIMIT 1",
                (root_id, name + '/', name + '0', study_uid)).fetchone():
            return True
        return any(hvc.is_part(n) for _d, names in hvc.own_folders(_abs(folder, name)) for n in names)

    def copy_plan(self, root_id, study_uid, source_id, fields_from=None, into=''):
        """What copying a study from the folder `source_id` into a collection
        takes, or None if it has no files there: for hv_collection.copy_studies,
        or for hv_anonymize.anonymize_studies when the collection only takes
        de-identified copies (the plan then has a 'secret').
        fields_from: the collection to take the study's fields from, for
        de-identified copies; see _carry_fields.
        into: the sub-collection it is meant for.  One that is in the collection
        already, elsewhere, stays there and gets what it lacks: plan['dir'] tells.

        Raises NoLinkingKey when it does but was made in another library."""
        if into and not hvc.is_sub(into):
            raise ValueError("into")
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
            f"SELECT f.sop_uid, se.series_uid, f.instance_number, f.relpath {_ROWS_OF_STUDY} "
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
            which = _which(source_id, rel, suid, sop, size)
            its_uid = sop
            if sop in shared:                   # by its content, as one that has none
                if copied(sop, suid, image) not in there:       # (v4.9.0 put the first one in as a single image)
                    sop = None
            elif sop and taken and not _synthetic(suid):
                mine = copied(sop, suid, image)
                if mine[0] in taken and mine not in there:      # another image, from another folder
                    sop = None
            file = {'path': _abs(source, rel), 'size': size, 'sop': sop,
                    'image': None if _synthetic(suid) else copied(sop or '', suid, image)[1:]}
            if key is None:
                file['dir'] = hvc.series_dir_name(number, desc, suid)
                if _synthetic(suid) or _synthetic(study_uid):
                    series[file['dir']] = suid
            else:
                labels[suid] = (number, desc or '')
                file.update(series=suid, source_sop=sop, which=which, uid=its_uid,
                            sop=hva.new_uid(key['secret'], sop) if sop else None)
            files.append(file)
        if not files:
            return None
        plan = {'study_uid': uid, 'files': files, 'series': series, 'into': into,
                'have': [(sop, _abs(target, rel)) for sop, *_which, rel in have]}
        if key is None:
            plan['name'] = hvc.study_dir_name(*info, study_uid)
            plan['patients'] = [json.loads(who) for (who,) in conn.execute(
                f"SELECT DISTINCT f.patient {_FILES_OF_STUDY} AND f.patient IS NOT NULL ORDER BY f.patient",
                (study_uid, source_id))] if series else []
        else:              # a new study's folder is named after its number: start_anonymous
            plan.update(source_uid=study_uid, source_root=source_id, source_now=self._root_now(source_id),
                        secret=key['secret'], labels=labels, who=info,
                        fields=self._fields_to_carry(root_id, study_uid, fields_from))
        self._place(root_id, [plan])
        return plan

    def _place(self, root_id, plans):
        """Fill in plan['dir'], the folder for a study's copies: where the study is in
        the collection already, or else in plan['into'].  collection.json knows that
        before the index does: a copy may just have begun, or another PC moved it."""
        folder, conn = self._collection_path(root_id), self._conn()
        try:
            man = self._manifest(root_id)[0] or {'studies': {}}
        except (OSError, ValueError):
            man = {'studies': {}}
        subs, placed = hvc.folders_of(man), {}

        def others_in(name, uid):               # v4.9.0 put two patients in one folder
            return conn.execute(
                "SELECT 1 FROM file f JOIN series se ON se.id = f.series_id WHERE f.root_id=? "
                "AND f.relpath>? AND f.relpath<? AND se.study_uid<>? LIMIT 1",
                (root_id, name + '/', name + '0', uid)).fetchone()       # '0' comes after '/'
        for plan in plans:
            uid = plan['study_uid']
            listed = hvc.entry_dir(man['studies'].get(uid) or {})
            there = [d for d in ('' if listed in subs else listed,       # (up to v4.9.6 can take one for the study's)
                                 self._study_dir(root_id, uid)) if d and os.path.isdir(_abs(folder, d))]
            if uid in placed:                       # from another folder as well
                there = [placed[uid]]
            elif 'name' in plan and not (there and _synthetic(uid)):     # (in two folders it would not be known again)
                name = '/'.join(x for x in (plan['into'], plan['name']) if x)
                there = (d for d in itertools.chain(there, (name,), (f'{name}_{n}' for n in itertools.count(2)))
                         if not others_in(d, uid))
            plan['dir'] = placed[uid] = next(iter(there), '')

    def copy_into(self, root_id, plans, is_cancelled=lambda: False, progress=None,
                  get_executor=None, discard_executor=None):
        """Copy studies into a collection as copy_plan laid it out -> the result
        of hv_collection.copy_studies or hv_anonymize.anonymize_studies, the
        latter with that of _carry_fields as 'carried' and 'held_back', and that
        of _carry_marks as 'marks', also in 'held_back', and 'unsure'.  'elsewhere': how
        many of the studies were in the collection already, in another part than plan['into'].
        'error' is 'other' when the folder holds another collection by now."""
        folder, root = self._collection_path(root_id), self._root_now(root_id)
        anonymous = self._anon_key(root_id) is not None
        try:
            self._make_sure(root_id, plans, SimpleNamespace(is_set=is_cancelled), get_executor, discard_executor)
        except hvc.OtherCollection:
            return {**hvc.new_result(), 'error': 'other'}
        except OSError as exc:
            return {**hvc.new_result(), 'error': hvc.stop_reason(exc)}
        elsewhere = sum(bool(p['into'] and p['dir']) and p['dir'].rpartition('/')[0] != p['into'] for p in plans)

        def run(work, items, stop, long):
            how = dict(size=1, least=1, half=True) if long else dict(size=_ANON_BATCH)
            return _read_in_batches(items, get_executor, discard_executor, stop,
                                    work=work, settle=True, **how)
        if not anonymous:
            res = hvc.copy_studies(folder, plans, lambda p: self.register_copy(root_id, p),
                                   is_cancelled, progress, _is_copy_of, is_cut_short)
        else:
            def look(plan, typed=True):
                return self._identities(plan, typed, is_cancelled, get_executor, discard_executor)

            def look_first(plan):       # (when it is stopped later, a study that is in has its texts as well)
                texts = plan['fields'] or any(m['type'] == 'text' for m in self.marks_of(plan['source_uid']))
                return look(plan, False) and (not texts or plan['unread'] or look(plan))

            def go(stop_file=''):
                return hva.anonymize_studies(
                    folder, plans, look_first, lambda p: self.start_anonymous(root_id, p),
                    lambda p: self.undo_anonymous(root_id, p), run, is_cancelled, progress, stop_file, _is_copy_of)
            if any('reviewed' in p for p in plans):              # clips: these take long
                with tempfile.TemporaryDirectory(prefix='hv-copy-', ignore_cleanup_errors=True) as tmp:
                    stop_file = os.path.join(tmp, 'stop')
                    with _watched(is_cancelled, stop_file, get_executor or (lambda: None)):
                        res = go(stop_file)
            else:
                res = go()
        res['elsewhere'] = elsewhere
        if self._root_now(root_id) != root:         # erased while the last file took its time
            return res
        if anonymous:
            for plan, series, why, _n in res['skipped']:
                if why == hva.R_UNREAD and not plan.get('refused'):     # images that are not what they were
                    plan['typed'] = None                                # when they were read: the texts wait
                    self._note_unread(plan, self._unread(plan) | {
                        f['which']: [plan['source_root'], None] for f in plan['files'] if f['series'] == series})
            went = [p for p in plans if not p.get('refused')]
            res['carried'], res['held_back'], early = self._carry_fields(root_id, folder, went, look)
            res['marks'], held, res['unsure'], stopped = self._carry_marks(root_id, folder, went, look)
            res['held_back'] += held
            res['cancelled'] |= early or stopped
        if res['left']:
            known = json.loads(self.setting(f"parts:{root_id}", '[]'))
            self.set_setting(f"parts:{root_id}", json.dumps(
                known + [os.path.relpath(p, folder) for p in res['left']]))
        return res

    def _make_sure(self, root_id, plans, cancel, *executors):
        """Before a job: the plans may have waited, for another one into the same
        collection too, and meanwhile another PC may have changed it.  OSError when
        nothing can go in."""
        with contextlib.suppress(ValueError):         # damaged: register_copy makes a new one
            self._manifest(root_id)
        if not self.is_current(root_id) or any(
                not os.path.exists(path) for p in plans for _sop, path in p['have'][:1]):
            res = self.scan_root(root_id, None, cancel, *executors)
            if res['offline'] or res['missing']:
                raise OSError(errno.ENOENT, "the folder cannot be read")
        self._place(root_id, plans)
        subs = self.folders(root_id)
        if any(p['into'] and p['into'] not in subs and f"{p['dir'] or p['into']}/".startswith(p['into'] + '/')
               for p in plans):                       # (one that is elsewhere already stays there)
            raise OSError(errno.ENOENT, "the sub-collection is not there any more")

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
        return {'study_uid': study_uid, 'source': source_id, 'copies': self._kind(source_id) == 'anonymized',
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
        # (Not if another folder is in the place of the one that they were in.)
        ours = [rel for rel in known if not hvc.leads_out(folder, rel.replace(os.sep, '/'))]
        for rel in ours:
            hvc.drop_leftover(os.path.join(folder, rel), over=True)
        for path in found:
            hvc.drop_leftover(path)
        left = [rel for rel in ours if os.path.exists(os.path.join(folder, rel))]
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
        study's folder.  Fills in plan['code'], ['days'] and ['dir'].

        -> None, or R_UNREAD, when _identities could not read one of its files: the others may
        have a name in their descriptions that only this one would tell.  Or R_NUMBERED.
        That is when the study is in the collection already
        with a number from another library: this one cannot tell by how many days its
        dates were moved, and one study must not have two numbers.  The same when this
        library has another number or date for it than the copies there: it was at work
        with an older state of the table.  Or when its number is on a study there that
        this library does not know: whose that is, only the other one can tell, and two
        people must not have one number."""
        if plan.get('unread'):
            plan['refused'] = True
            return hva.R_UNREAD
        folder, key, conn = self._collection_path(root_id), self._anon_key(root_id), self._conn()
        uid, new_uid = plan['source_uid'], plan['study_uid']
        if plan['dir'] or plan['into']:
            hvc.keep_in(folder, plan['dir'] or plan['into'])      # before there is a number
        form = re.compile(re.escape(key['prefix']) + r'-(\d{1,9})(?:_|$)')

        def number(name):
            m = form.match(name or '')
            return int(m[1]) if m else 0

        def others(studies, but=()):     # numbers in collection.json: a study's folder is named after its own
            return [number(hvc.entry_dir(e).rpartition('/')[2]) for u, e in studies.items()
                    if u != new_uid and u not in but]

        def is_shared(code):             # by another patient, since two libraries were joined
            found, left = [(pid, pname, birth)], [r[3:6] for r in rows if r[1] == code and r[0] != uid]
            for one in found:
                found += [p for p in left if _same_patient(one, p)]
                left = [p for p in left if not _same_patient(one, p)]
            return bool(left)
        pname, pid, birth, sdate, desc, acc = (x or '' for x in conn.execute(
            "SELECT patient_name, patient_id, birth_date, study_date, description, accession "
            "FROM study WHERE study_uid=?", (uid,)).fetchone())
        while True:
            try:
                studies = (self._manifest(root_id)[0] or {'studies': {}})['studies']
            except ValueError:
                studies = {}
            listed = hvc.entry_dir(studies.get(new_uid) or {})
            there = listed if listed and os.path.isdir(_abs(folder, listed)) else ''
            with conn:
                rows = conn.execute("SELECT study_uid, code, days, patient_id, patient_name, birth_date, new_uid, "
                                    "study_date FROM anon_study WHERE set_id=?", (key['set_id'],)).fetchall()
                ours = {r[6] for r in rows}
                mine = next((r for r in rows if r[0] == uid), None)
                known = mine or next((r for r in rows if _same_patient((pid, pname, birth), r[3:6])
                                      and not is_shared(r[1])), None)
                is_in = there or conn.execute(
                    "SELECT 1 FROM study_root WHERE root_id=? AND study_uid=?", (root_id, new_uid)).fetchone()
                if (mine is None or not any(          # (its date may have been put right since)
                        self._is_copy_with(root_id, new_uid, there, *mine[1:3], d) for d in (mine[7], sdate))
                        ) if is_in else known and (
                        number(known[1]) in others(studies, ours) or is_shared(known[1])):
                    plan['refused'] = True
                    return hva.R_NUMBERED
                if known:
                    code, days = known[1:3]
                else:
                    # Numbers in the folder count too: another PC may have added some.
                    # Those in collection.json are there before the files are.
                    used = [number(c) for c in [r[1] for r in rows] + [c for (c,) in conn.execute(
                        "SELECT DISTINCT st.patient_id FROM study st JOIN study_root sr "
                        "ON sr.study_uid = st.study_uid WHERE sr.root_id=?", (root_id,))]]
                    code = f"{key['prefix']}-{max(used + others(studies), default=0) + 1:03d}"
                    # One to ten years back: no copy is dated in the future.
                    days = (None if key['dates'] == hva.REMOVE else -(366 + secrets.randbelow(3287)))
                if mine is None:
                    conn.execute(
                        "INSERT INTO anon_study(set_id, study_uid, new_uid, code, days, patient_id, "
                        "patient_name, birth_date, study_date, description, accession) "
                        "VALUES(?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                        (key['set_id'], uid, new_uid, code, days, pid, pname, birth, sdate, desc, acc))
            plan.update(code=code, days=days, fresh=mine is None)
            plan['dir'] = plan['dir'] or there or '/'.join(x for x in (plan['into'], hvc.study_dir_name(
                code, '', hva.shift_date(sdate, days) if days is not None else '', new_uid)) if x)
            hvc.keep_in(folder, plan['dir'])
            os.makedirs(_abs(folder, plan['dir']), exist_ok=True)
            try:
                self.register_copy(root_id, plan, None if is_in else (
                    lambda studies, n=number(code), but=ours if known else (), listed=listed:
                    n not in others(studies, but) and hvc.entry_dir(studies.get(new_uid) or {}) == listed))
                return None
            except _NumberTaken:                    # another PC was a moment earlier: the next one
                with contextlib.suppress(OSError):
                    os.rmdir(_abs(folder, plan['dir']))
                plan['dir'] = ''
                if plan['fresh']:
                    with conn:
                        conn.execute("DELETE FROM anon_study WHERE set_id=? AND study_uid=?", (key['set_id'], uid))

    def _is_copy_with(self, root_id, new_uid, there, code, days, study_date):
        """Whether the copies of a study in a collection have this number, and their dates
        moved by so many days.  By the name that start_anonymous gave their folder, or if
        that is another one now, by what is in them.  there: that folder, or ''."""
        date = hva.shift_date(study_date, days) if days is not None else ''
        name = (there or self._study_dir(root_id, new_uid)).rpartition('/')[2]
        made = hvc.study_dir_name(code, '', date, new_uid)
        if name == made or name.startswith(made + '_'):
            return True
        return self._conn().execute("SELECT 1 FROM study WHERE study_uid=? AND patient_id=? AND "
                                    "IFNULL(study_date, '')=?", (new_uid, code, date)).fetchone() is not None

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

    def _carry_fields(self, root_id, folder, plans, look):
        """Give de-identified copies what was entered for their originals ->
        (number of studies that got something, [(plan, field, words)] of what
        stays behind because of words that may say who the patient is, whether
        some were left for another time because look(plan) was stopped).

        Once per study: a field that was emptied or rewritten in the copy must
        not be filled again when images are added to it."""
        plans = [p for p in plans if p['fields'] and p['dir']
                 and os.path.isdir(os.path.join(folder, p['dir']))]
        if not plans:
            return 0, [], False
        try:
            entries = (hvc.load_manifest(folder)[0] or {'studies': {}})['studies']
        except (OSError, ValueError):
            entries = {}
        conn = self._conn()
        carried, held_back, stopped = 0, [], False
        for plan in plans:
            uid = plan['study_uid']
            if (self._fields(conn, root_id, uid) is not None
                    or hvc.fields_of(entries.get(uid, {})) is not None):
                continue
            found = self._look_for_identity(plan, {
                f: text for f, text in plan['fields'].items()
                if not (isinstance(hvc.FIELD_KINDS.get(f), tuple) and text in hvc.FIELD_KINDS[f])}, look)
            if found is None:
                stopped = True
                continue
            self._give_code(plan)
            if None in found.values():
                held_back += [(plan, f, []) for f in hvc.FIELD_KINDS if f in plan['fields']]
                continue
            with conn:
                self._store_fields(conn, root_id, uid, {
                    f: text for f, text in plan['fields'].items() if f not in found})
            carried += len(found) < len(plan['fields'])
            held_back += [(plan, f, found[f]) for f in hvc.FIELD_KINDS if f in found]
        return carried, held_back, stopped

    @staticmethod
    def _look_for_identity(plan, texts, look):
        """{key: [words]} of the texts to be carried to a de-identified copy in which something
        was found that may say who the patient is.  All of them, with None, when it is not known
        what to look for: they wait for the next time, when the files may be there.  None:
        look(plan), which is _identities, was stopped."""
        if not texts:
            return {}
        if not look(plan):
            return None
        if plan['typed'] is None:
            return dict.fromkeys(texts)
        found = {key: hva.found_in_text(text, plan['typed']) for key, text in texts.items()}
        return {key: words for key, words in found.items() if words}

    def _identities(self, plan, typed=True, is_cancelled=lambda: False, get_executor=None,
                    discard_executor=None):
        """Find out who the study of a plan is of: fill in plan['names'], what the headers of its
        copies must not have, or if typed (that takes longer) plan['typed'], what to look for in
        a text about it, None if that is not known.  plan['unread']: whether a file cannot be
        read although its folder is there.  -> False if it was stopped before.

        No choice of its files will do.  The name may be missing in one and be in the next, or in
        those of the same study in another folder; another spelling, a former name or a second
        number may be in a single one, and the index knows one spelling only.  So all of them are
        read.  For those in a folder that is away there is what the index has.  One that cannot be
        read now, because another program has it or it was moved, may be copied a moment later:
        it is tried again, and then nothing of the study goes in (start_anonymous).

        What could not be read is noted (_note_unread).  When a scan has taken it off the list,
        nobody knows what was in it: the images that are left can go in, without what the index
        had of it in their headers, but the texts wait until it is there again."""
        key, find = ('typed', hva.text_identifiers) if typed else ('names', hva.patient_identifiers)
        if key in plan:
            return True
        roots, files, source = {}, [], plan['source_root']
        for rid, rel, who, *which in self._conn().execute(
                "SELECT f.root_id, f.relpath, f.patient, se.series_uid, f.sop_uid, f.size "
                "FROM series se CROSS JOIN file f ON f.series_id = se.id "
                "WHERE se.study_uid=? ORDER BY f.root_id, f.relpath", (plan['source_uid'],)).fetchall():
            if rid not in roots:        # (each file on a dead network drive would be waited for)
                roots[rid] = self.root_path(rid) if self.root_online(rid) else None
            files.append((rid, roots[rid] and _abs(roots[rid], rel), who, _which(rid, rel, *which)))
        listed = {path for _rid, path, *_x in files}    # (a scan can have just missed them, or their folder)
        files += [(source, f['path'], None, f['which']) for f in plan['files'] if f['path'] not in listed]
        found, read = set(), {}
        todo = paths = [path for _rid, path, *_x in files if path]
        for pause in (0, *_READ_AGAIN):
            time.sleep(pause)
            for _offset, (some, those) in _read_in_batches(
                    todo, get_executor, discard_executor, is_cancelled, settle=True,
                    work=partial(read_identifiers, find, plan['source_uid'])):
                found |= some
                read.update(those)
            if len(read) < len(paths) or is_cancelled():        # (the last batch may have taken its time)
                return False
            todo = [path for path in todo if read[path] is False]
            if not 0 < len(todo) <= _BATCH:                     # (more: the drive is gone)
                break
        plan['unread'] = False in read.values()
        own = any(read.get(path) for rid, path, *_x in files if rid == source)
        unread = {which: [rid, who] for rid, path, who, which in files if not read.get(path) and (
            read.get(path) is False or not who or (rid == source and not own))}
        before = self._unread(plan)
        there = {part for _rid, path, _who, which in files if read.get(path) for part in which.split()}
        unread.update((which, x) for which, x in before.items() if there.isdisjoint(which.split()))
        for who in filter(None, {x[2] for x in files} | {who for _rid, who in before.values()}):
            ds = pydicom.Dataset()
            with warnings.catch_warnings():
                warnings.simplefilter('ignore')
                ds.PatientID, ds.PatientName, ds.PatientBirthDate = json.loads(who)
                found |= find(ds)
        plan[key] = None if typed and unread else frozenset(found - hva.NOBODY)
        if typed or plan['unread']:         # (else those before are still to be looked at for the texts)
            self._note_unread(plan, unread if typed else before | unread)
        return True

    def _unread(self, plan):
        """{_which(file): [folder, patient in the index or None]} of the study's files that could not
        be read when they were to be looked at, and have not been since."""
        return json.loads(self.setting(f"unread:{plan['source_uid']}", '{}'))

    def _note_unread(self, plan, files):
        if files != self._unread(plan):
            with contextlib.suppress(_Gone), self._writing(plan['source_root'], plan['source_now']):
                self._keep_unread(self._conn(), f"unread:{plan['source_uid']}", files)

    @staticmethod
    def _keep_unread(conn, key, files):
        """The name goes with the folder it was in: what is left says that there was a file."""
        roots = {rid for (rid,) in conn.execute("SELECT id FROM root")}
        conn.execute("DELETE FROM meta WHERE key=?", (key,))
        if files:
            conn.execute("INSERT INTO meta(key, value) VALUES(?, ?)", (key, json.dumps(
                {which: [rid, who if rid in roots else None] for which, (rid, who) in files.items()})))

    def _carry_marks(self, root_id, folder, plans, look):
        """Give de-identified copies the annotations and key images of their
        originals -> (how many, [(plan, 'annotation', words)] of the studies with
        texts that stay behind because they may say who the patient is (for another
        time when there are no words: see _look_for_identity), [(plan, how
        many)] of those with some that may not be on what the copy shows: _is_on, whether
        some were left for another time because look(plan) was stopped).

        Each of them once: one that was deleted in the copy must not come back
        when images are added to it."""
        key, conn = self._anon_key(root_id), self._conn()
        carried, held_back, unsure, stopped = 0, [], [], False
        for plan in plans:
            marks = [m for m in map(hvm.clean, self.marks_of(plan['source_uid']))
                     if m is not None and m['type'] in hvm.KINDS]
            if not marks or not plan['dir']:
                continue
            there = {n: os.path.join(d, n) for d, _dirs, names in os.walk(os.path.join(folder, plan['dir']))
                     for n in names}
            done = {i for (i,) in conn.execute("SELECT id FROM anon_mark WHERE set_id=?",
                                               (key['set_id'],))}
            marks = [m for m in marks if m['id'] not in done]
            copies = {f['source_sop']: (f['path'], f['sop']) for f in plan['files'] if f['sop']}
            for path, uid in [(f['path'], f['uid']) for f in plan['files'] if not f['sop']]:
                # Without a UID of its own.  A mark with the one that it shares says what it is on.
                with_it = [m for m in marks if m['image'] == uid and 'look' in m]
                if with_it or any(m['image'].startswith('x-') for m in marks):
                    try:
                        image = hvm.content_id(path)
                        copies[image] = path, hva.new_uid(key['secret'], hva.sop_from_content(path))
                    except OSError:
                        continue
                    on_it = {m['id'] for m in with_it if self._may_be_on(m, path)}
                    marks = [{**m, 'image': image} if m['id'] in on_it else m for m in marks]
            copies = {image: (path, new, there[hvc.file_name(new)]) for image, (path, new) in copies.items()
                      if hvc.file_name(new) in there}
            marks = [m for m in marks if m['image'] in copies]
            is_on = self._is_on(plan['source_uid'], marks, copies)
            sure = [m for m in marks if is_on[m['id']]]
            found = self._look_for_identity(plan, {m['id']: m['text'] for m in sure if m['type'] == 'text'}, look)
            if found is None:
                stopped = True
                continue
            left = [m for m in marks if not is_on[m['id']]]
            if left:
                self._give_code(plan)
                unsure.append((plan, len(left)))
            # (On which it is will not be known later either, when one of the files is not in the
            # list any more.  But one that could not be read now can be compared another time.)
            marks = [m for m in marks if is_on[m['id']] is not None and found.get(m['id'], ()) is not None]
            new = [hvm.new(m['type'], plan['study_uid'], copies[m['image']][1], m['frame'], **hvm.for_a_copy(m))
                   for m in sure if m['id'] not in found]
            with conn:
                conn.execute("BEGIN IMMEDIATE")
                self._put_marks(conn, new)
                conn.executemany("INSERT OR IGNORE INTO anon_mark(set_id, id) VALUES(?, ?)",
                                 [(key['set_id'], m['id']) for m in marks])
            carried += len(new)
            if found:
                self._give_code(plan)
                held_back.append((plan, 'annotation', list(dict.fromkeys(
                    w for words in found.values() for w in words or ()))))
        return carried, held_back, unsure, stopped

    def _is_on(self, study_uid, marks, copies):
        """{id of a mark: whether it is on what the copy of its image shows}.  copies: {image:
        (original, its new UID, the copy)}.  One that was made before v4.13 does not say on which
        file it was drawn, and its copy has a UID that no other file has: afterwards nobody can tell.
        So all files with the UID, in whatever folder, have to show the same.  They need not be the
        same to the last byte: a study that is sent twice is not.  False: one of them shows something
        else.  None: one cannot be read, or the copy is there already and of another file, or the
        mark is not on this one."""
        roots, files = {}, []
        for rid, rel, size, sop in self._conn().execute(
                "SELECT f.root_id, f.relpath, f.size, f.sop_uid FROM series se CROSS JOIN file f "
                "ON f.series_id = se.id WHERE se.study_uid=?", (study_uid,)).fetchall() if marks else ():
            if rid not in roots:        # (each file on a dead network drive would be waited for)
                roots[rid] = self.root_path(rid) if self.root_online(rid) else None
            files.append((sop, size, roots[rid] and _abs(roots[rid], rel)))

        @lru_cache(maxsize=8)
        def images(path):
            read = _read_dicom_header(path)
            return read and images_of(*read)

        @lru_cache(maxsize=None)
        def same(path, other, frame, is_copy=False):
            a = other and images(other)
            b = a and images(path)
            if not b:
                return None
            return hva.same_pixels(b[max(frame, 1) - 1], a[max(frame, 1) - 1], is_copy)

        def holds(mark, path, other, is_copy=False):
            """Of a mark on one file, whether it is right on another"""
            try:
                found = same(path, other, mark['frame'], is_copy)
                if found and mark.get('points'):
                    a, b = (images(p)[max(mark['frame'], 1) - 1][1] for p in (path, other))
                    found = scale_between(a, *mark['points']) == scale_between(b, *mark['points'])
                return found
            except Exception:           # a header that makes no sense, or no such frame
                return None

        @lru_cache(maxsize=None)
        def others(image):
            """The other files that may be the one with this mark; None for one that cannot be read"""
            path, out = copies[image][0], []
            size = next((s for _sop, s, p in files if p == path), 0)
            for sop, its_size, other in files:
                if other == path:
                    continue
                if sop == image:
                    out.append(other)
                elif image.startswith('x-') and its_size == size > hvm.SEEN_WHOLE:       # (see content_id)
                    try:
                        if other is None or hvm.content_id(other) == image:
                            out.append(other)
                    except OSError:
                        out.append(None)
            return out

        def is_on(mark):
            path, _uid, copy = copies[mark['image']]
            look = self._look_of(path, mark['frame']) if 'look' in mark else None
            if look and hvm.looks_like(mark['look'], look, mark['type']) is False:
                return None
            if look and hvm.is_same_look(mark['look'], look):           # to the last pixel
                return holds(mark, path, copy, True) or None
            answers = {holds(mark, path, other) for other in others(mark['image'])
                       if self._may_be_on(mark, other) is not False}
            if False in answers:
                return False
            return None not in answers and holds(mark, path, copy, True) or None
        return {m['id']: is_on(m) for m in marks}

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

    def register_copy(self, root_id, plan, is_free=None):
        """Enter a study in collection.json before its files arrive.
        is_free(studies): whether its number is; raises _NumberTaken if not."""
        def enter(studies):
            if is_free is not None and not is_free(studies):
                raise _NumberTaken
            entry = studies.setdefault(plan['study_uid'], {'added': time.strftime('%Y-%m-%dT%H:%M:%S')})
            entry['dir'] = plan['dir']
            if plan['series']:
                entry['series'] = {**hvc.series_of(entry), **plan['series']}
                entry['patients'] = sorted({*hvc.patients_of(entry), *map(tuple, plan.get('patients', ()))})
                # (One that was noted may be replaced.)
                entry['images'] = {s: few for s, few in hvc.images_of(entry).items() if s not in plan['series']}
        self._change_entries(root_id, enter)

    def _load_or_replace(self, folder, root_id):
        """collection.json, or a new one where there is none to go by."""
        try:
            man, digest = self._manifest(root_id)
        except hvc.DamagedManifest:
            hvc.set_manifest_aside(folder)
            man, digest = None, ''
        if man is None:
            row = self._conn().execute("SELECT name, ctype, purpose FROM root WHERE id=?", (root_id,)).fetchone()
            if row is None:
                raise _Gone
            man = hvc.new_manifest(row[0], row[1] or 'general', row[2])
        return man, digest

    def _images_to_note(self, root_id):
        """{study UID: {folder of a series: {name: content_id}}} for the series without UIDs
        of which collection.json does not have the images that _SyntheticIds needs: the
        first, the middle and the last one.  (Several, because the blank slices of two
        patients can be the same.  Not in sync_collection, which others wait for: this
        reads files.)"""
        try:
            folder, man = self._collection_path(root_id), self._manifest(root_id)[0]
        except (OSError, ValueError):
            return {}
        out = {}
        for uid, entry in man['studies'].items() if man else ():
            where = self._study_dir(root_id, uid) if hvc.series_of(entry) else ''
            for sdir in hvc.series_of(entry) if where else ():
                below, noted = f'{where}/{sdir}/', hvc.images_of(entry).get(sdir, {}).keys()
                there = [rel[len(below):] for (rel,) in self._conn().execute(
                    f"SELECT f.relpath {_FILES_OF_STUDY} AND f.relpath>? AND f.relpath<? ORDER BY f.relpath",
                    (uid, root_id, below, below[:-1] + '0'))]                       # ('0' follows '/')
                if not there or len(noted) == min(3, len(there)) and noted <= set(there):
                    continue
                few = {there[k] for k in (0, len(there) // 2, -1)}
                with contextlib.suppress(OSError):
                    out.setdefault(uid, {})[sdir] = {name: hvm.content_id(_abs(folder, below + name)) for name in few}
        return out

    def sync_collection(self, root_id, scanned=None, images=None):
        """Bring collection.json and this library into step -> whether it worked.
        scanned: its digest when a scan of the collection began, at the end of that.
        images: what _images_to_note says.

        What someone else wrote there (another PC, the collection's life
        before it was listed here) is taken in first; then the file gets what
        this library knows.  It is only written when that differs.
        A collection that cannot be reached catches up at its next scan.  One
        that is taken off the list meanwhile is left as it is (_writing)."""
        try:
            return self._sync(root_id, scanned, images or {})
        except (OSError, ValueError):
            return False

    @_when_settled
    def _sync(self, root_id, scanned, images):
        conn, root = self._conn(), self._root_now(root_id)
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
            if self._same_but_for_us(root_id, scanned, digest):
                self.set_setting(f"scanned:{root_id}", digest)
            before = json.dumps(man, sort_keys=True)
            folders = self.folders(root_id) if self.setting(f"folders:{root_id}") else hvc.folders_of(man)
            listed = dict(conn.execute(
                f"SELECT study_uid, subdir FROM study_root WHERE root_id=? AND {_IS_LISTED}", (root_id,)))
            for uid, sub in listed.items():
                # Where it is on the disk: moved in Explorer, or v4.9.6 has taken a
                # sub-collection, which it does not know, for the study's folder.
                # (Not if it is there no more: another PC has moved it since the scan,
                # or taken it out.)
                where = self._study_dir(root_id, uid)
                if (where and where != hvc.entry_dir(man['studies'].get(uid) or {})
                        and not os.path.isdir(_abs(folder, where))):
                    if uid not in man['studies']:
                        continue
                    where = sub = ''
                entry = man['studies'].setdefault(
                    uid, {'added': time.strftime('%Y-%m-%dT%H:%M:%S')})
                if where:
                    entry['dir'] = where
                elif sub and not hvc.entry_dir(entry) and sub.split('/')[0] not in folders:
                    entry['dir'] = sub.split('/')[0]
                for above in hvc.paths_above(where):
                    if above not in folders and hvc.is_sub(above) and not hvc.leads_out(folder, above):
                        folders[above] = above.rpartition('/')[2]
                if uid in images:
                    entry['images'] = {**hvc.images_of(entry), **images[uid]}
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
            hvc.folders_to(man, folders)
            if folders != self.folders(root_id):
                with self._writing(root_id, root):
                    self._put_folders(root_id, folders)
            if hvc.set_of(man.get('type')):
                # Up to v4.9.6 originals that somebody had put there were entered as well.
                for uid in [u for u in man['studies'] if u not in listed and not u.startswith('2.25.')]:
                    del man['studies'][uid]
            # (Else it may be what was not read.)
            whole = self.setting(f"whole:{root_id}") and not self.waits_to_be_read(root_id)
            for uid in [u for u in man['studies'] if u not in listed] if whole else ():
                sub = hvc.entry_dir(man['studies'][uid])
                if not (sub and not hvc.is_gone(folder, sub) or self._may_be_there(root_id, uid, man)):
                    del man['studies'][uid]          # its copy is gone
            try:
                if not digest or json.dumps(man, sort_keys=True) != before:
                    written = hvc.save_manifest(folder, man, digest)
                    self._wrote(root_id, digest, written)
                    with self._writing(root_id, root):
                        self._agree(root_id, man, written)
            finally:            # what others drew comes in also where nothing can be written
                self._sync_marks(root_id, root, man['studies'])
        return True

    def _may_be_there(self, root_id, uid, man):
        """Whether a study without UIDs may be one that the index has under another
        ID: its folder is gone, but there is one named as that of a series of it, and
        it was not certain to be that (_SyntheticIds._look_up).  What was entered is kept."""
        return _synthetic(uid) and any(self._conn().execute(
            "SELECT 1 FROM file WHERE root_id=? AND instr(relpath, ?) LIMIT 1",
            (root_id, f'/{sdir}/')).fetchone() for sdir in hvc.series_of(man['studies'][uid]))

    def _agree(self, root_id, man, digest):
        """Remember collection.json as it is now: the next change to it, or
        here, is told from what was the same on both sides.  In a transaction."""
        base = {'name': man.get('name'), 'purpose': hvc.purpose_of(man), 'folders': hvc.folders_of(man),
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
        self._put_folders(root_id, self._folders_with(root_id, man))
        purpose = hvc.purpose_of(man)
        if purpose and purpose != base.get('purpose'):
            conn.execute("UPDATE root SET purpose=? WHERE id=?", (purpose, root_id))

    def trash_list(self, root_id, study_uid):
        """What to send to the recycle bin to take a study out of a collection:
        its folder when nothing else is in it, otherwise its files one by one,
        and the file with its annotations.

        Raises Behind when some of its files are not as the index has them: the study
        may have moved, and what was entered for it must not go; or there are others
        now under their names.  Or when there are images in its folder that the index
        has not seen: they would stay, without what was entered.  OSError when a
        folder does not tell what is in it."""
        folder = self._collection_path(root_id)
        conn = self._conn()
        marks = os.path.join(folder, hvm.FOLDER, hvm.file_name(study_uid))
        marks = [marks] if os.path.lexists(marks) and not hvc.leads_out(folder, hvm.FOLDER) else []
        rels = {rel: (size, mtime) for rel, size, mtime in conn.execute(
            f"SELECT f.relpath, f.size, f.mtime_ns {_FILES_OF_STUDY}", (study_uid, root_id))}
        if not rels:                             # not listed any more: another window has read it
            raise Behind

        def is_same(rel, about):                 # (no time: it comes from the index of an earlier version)
            size, mtime = rels[rel]
            return about.st_size == size and (mtime in (None, -1) or about.st_mtime_ns == mtime)
        row = conn.execute("SELECT subdir FROM study_root WHERE root_id=? AND study_uid=?",
                           (root_id, study_uid)).fetchone()
        sub, study = row[0] if row else '', self._study_dir(root_id, study_uid)
        if study and study not in self.folders(root_id):         # not only its one series that is known
            sub = study
        if sub:
            hvc.keep_in(folder, sub)
            if not os.path.isdir(_abs(folder, sub)):
                raise Behind
            on_disk = {rel: about for rel, (about, _path) in hvc.files_below(folder, sub).items()
                       if not hvc.is_clutter(rel.rpartition('/')[2])}
            others = on_disk.keys() - rels.keys()
            if any(rel not in on_disk or not is_same(rel, on_disk[rel]) for rel in rels) or any(
                    conn.execute("SELECT 1 FROM file WHERE root_id=? AND relpath=?", (root_id, rel)).fetchone() is None
                    for rel in others & _worth_reading(on_disk)):
                raise Behind
            if not others:
                return [_abs(folder, sub)] + marks
        else:
            for rel in rels:
                try:
                    if not is_same(rel, os.lstat(_abs(folder, rel))):
                        raise Behind
                except FileNotFoundError:
                    raise Behind from None
        return [_abs(folder, rel) for rel in sorted(rels)] + marks

    def check_all_listed(self, root_id):
        """Before the folder of a collection goes as a whole: raises Behind when there are
        images in it that the index does not have as they are.  Those of a study that
        another PC has just put in, and nobody was asked about.  OtherCollection when
        there is another collection in it, or images that are not de-identified copies
        in one of those, OSError when not all of it can be looked into."""
        folder, shut, others = self._collection_path(root_id), set(), []
        found = _walk_candidates(folder, lambda: False, parts=[], shut=shut, others=others)
        if others or any(rel in found for (rel,) in self._conn().execute(
                "SELECT relpath FROM file WHERE root_id=? AND series_id IS NULL AND patient=?",
                (root_id, _NOT_A_COPY[-1]))):
            raise hvc.OtherCollection(errno.EPERM, "something else is in it")
        if shut:
            raise OSError(errno.EACCES, "a folder cannot be looked into")
        known = {rel: sig for rel, *sig in self._conn().execute(
            "SELECT relpath, size, mtime_ns, changed FROM file WHERE root_id=?", (root_id,))}

        def is_listed(rel, size, mtime, changed):           # (what the index does not know says nothing)
            was = known.get(rel)
            return was and was[0] == size and was[1] in (None, -1, mtime) and (
                changed is None or was[2] in (None, changed))
        if self.waits_to_be_read(root_id) or not all(is_listed(rel, *sig) for rel, sig in found.items()):
            raise Behind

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
        sub, stay = row[0] if row else '', self.folders(root_id)
        while sub and sub not in stay:            # folders this leaves empty
            try:
                os.rmdir(_abs(folder, sub))
            except FileNotFoundError:
                pass
            except OSError:
                break
            sub = sub.rpartition('/')[0]
        self._drop_entry(root_id, study_uid, row[0] if row else '')

    def _drop_entry(self, root_id, study_uid, was=None):
        """Take a study out of collection.json.  was: the folder that it was in; if
        another PC has it in another one by now, it is not gone."""
        folder = self._collection_path(root_id)

        def drop(studies):
            listed = hvc.entry_dir(studies.get(study_uid) or {})
            if study_uid not in studies or (was and listed and listed != was and not was.startswith(listed + '/')
                                            and os.path.isdir(_abs(folder, listed))):
                return False
            del studies[study_uid]
        with contextlib.suppress(OSError, ValueError):
            self._change_entries(root_id, drop)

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
            for src_id, kind, path, name, ctype, rel, purpose, since in src.execute(
                    f"SELECT id, kind, path, name, ctype, {rel_col}, {purpose_col}, added_at "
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
                    self._copy_index(src, src_id, rid, since)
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

    def _copy_index(self, src, src_root, root_id, since):
        """Take over what `src` knows about one folder, so its studies are
        listed at once; the scan that follows only reads what changed.
        since: when the folder was added there."""
        mine = "SELECT DISTINCT series_id FROM file WHERE root_id=? AND series_id IS NOT NULL"
        series = src.execute(
            "SELECT study_uid, series_uid, number, description, modality, body_part "
            f"FROM series WHERE id IN ({mine})", (src_root,)).fetchall()
        studies = src.execute(
            "SELECT study_uid, patient_name, patient_id, birth_date, sex, age, study_date, "
            "       study_time, description, accession, institution, referring FROM study "
            f"WHERE study_uid IN (SELECT study_uid FROM series WHERE id IN ({mine}))",
            (src_root,)).fetchall()
        changed = 'f.changed' if 'changed' in {r[1] for r in src.execute("PRAGMA table_info(file)")} else 'NULL'
        files = src.execute(
            f"SELECT f.relpath, f.size, f.mtime_ns, {changed}, f.sop_uid, se.study_uid, se.series_uid, "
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
            conn.execute("UPDATE root SET added_at=? WHERE id=?", (since or 0, root_id))     # (see _scan: settled)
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
        """Bring in who is who in the collections of de-identified copies.  Where the two
        have another number or date for a study, the one that its copies have is right."""
        conn = self._conn()
        has = "set_id, study_uid, new_uid, code, days, study_date"
        mine = {row[:2]: row for row in conn.execute(f"SELECT {has} FROM anon_study")}
        old = src.execute("SELECT 1 FROM sqlite_master WHERE name='anon_study'").fetchone() is None
        wrong = []
        for theirs in () if old else src.execute(f"SELECT {has} FROM anon_study").fetchall():
            ours = mine.get(theirs[:2])
            if ours and ours[3:5] != theirs[3:5]:
                for (rid,) in conn.execute("SELECT id FROM root WHERE ctype=?", (f"anonymized:{theirs[0]}",)).fetchall():
                    uid = theirs[2]
                    if self._study_dir(rid, uid) and not self._is_copy_with(rid, uid, '', *ours[3:]) and (
                            self._is_copy_with(rid, uid, '', *theirs[3:])):
                        wrong.append(theirs[:2])
        with conn:
            conn.executemany("DELETE FROM anon_study WHERE set_id=? AND study_uid=?", wrong)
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
