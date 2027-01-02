"""Synthetic DICOM files for the tests (and for trying the library by hand).

    python tests/make_dicom.py <folder>     writes the made-up studies of docs/REGRESSION.md

Nothing here is real patient data.
"""

import os
import shutil
import sys
import time

import numpy as np
import pydicom
from pydicom.dataset import Dataset, FileMetaDataset
from pydicom.encaps import encapsulate
from pydicom.uid import ExplicitVRLittleEndian, JPEGBaseline8Bit
from pydicom.uid import generate_uid as _any_uid

_SOP_CLASS = {
    'CT': '1.2.840.10008.5.1.4.1.1.2',
    'MR': '1.2.840.10008.5.1.4.1.1.4',
    'US': '1.2.840.10008.5.1.4.1.1.6.1',
    'CR': '1.2.840.10008.5.1.4.1.1.1',
}
_US_CLIP = '1.2.840.10008.5.1.4.1.1.3.1'
_ENDOSCOPY = '1.2.840.10008.5.1.4.1.1.77.1.1.1'

# What an ultrasound image made here shows in its four quarters (RGB).
QUARTERS = {'top left': (220, 40, 20), 'top right': (20, 60, 230),
            'bottom left': (30, 200, 60), 'bottom right': (128, 128, 128)}


def generate_uid():
    """Always as long as it can be: one in a hundred of pydicom's is shorter, and two files that are to
    be of one size are not."""
    return next(uid for uid in iter(_any_uid, None) if len(uid) == 64)


def _pixels(size, k, n):
    """A disc with a few blobs that change from slice to slice."""
    y, x = np.mgrid[0:size, 0:size].astype(np.float32)
    c = (size - 1) / 2.0
    r = np.hypot(x - c, y - c)
    img = np.where(r < size * 0.42, 900.0, 0.0)
    img += np.where(r < size * 0.36, 300.0 * np.cos(r / size * 9 + k / max(1, n) * 3), 0.0)
    bx, by = c + size * 0.15 * np.cos(k * 0.7), c + size * 0.15 * np.sin(k * 0.7)
    img += np.where(np.hypot(x - bx, y - by) < size * 0.07, 700.0, 0.0)
    return np.clip(img, 0, 4095).astype(np.uint16)


def write_file(path, *, study_uid, series_uid, sop_uid=None, modality='CT',
               patient_name='TEST^PATIENT', patient_id='T0001', birth_date='19700101',
               sex='M', age='', study_date='20261201', study_time='093000',
               study_description='Test study', accession='A0001',
               series_number=1, series_description='Series', instance_number=1,
               n_instances=1, size=64, charset='ISO_IR 192', institution='Test Hospital'):
    sop_uid = sop_uid or generate_uid()
    ds = Dataset()
    ds.file_meta = FileMetaDataset()
    ds.file_meta.MediaStorageSOPClassUID = _SOP_CLASS.get(modality, _SOP_CLASS['CT'])
    ds.file_meta.MediaStorageSOPInstanceUID = sop_uid
    ds.file_meta.TransferSyntaxUID = ExplicitVRLittleEndian
    ds.SpecificCharacterSet = charset
    ds.SOPClassUID = ds.file_meta.MediaStorageSOPClassUID
    ds.SOPInstanceUID = sop_uid
    if study_uid:
        ds.StudyInstanceUID = study_uid
    if series_uid:
        ds.SeriesInstanceUID = series_uid
    ds.PatientName = patient_name
    ds.PatientID = patient_id
    ds.PatientBirthDate = birth_date
    ds.PatientSex = sex
    if age:
        ds.PatientAge = age
    ds.StudyDate = study_date
    ds.StudyTime = study_time
    ds.StudyDescription = study_description
    ds.AccessionNumber = accession
    ds.InstitutionName = institution
    ds.Modality = modality
    ds.SeriesNumber = series_number
    ds.SeriesDescription = series_description
    ds.InstanceNumber = instance_number
    ds.ImagePositionPatient = [0.0, 0.0, float(instance_number) * 3.0]
    ds.ImageOrientationPatient = [1, 0, 0, 0, 1, 0]
    ds.PixelSpacing = [0.8, 0.8]
    ds.SliceThickness = 3.0
    ds.Rows = ds.Columns = size
    ds.SamplesPerPixel = 1
    ds.PhotometricInterpretation = 'MONOCHROME2'
    ds.BitsAllocated = 16
    ds.BitsStored = 12
    ds.HighBit = 11
    ds.PixelRepresentation = 0
    ds.RescaleIntercept = -1024 if modality == 'CT' else 0
    ds.RescaleSlope = 1
    ds.PixelData = _pixels(size, instance_number, n_instances).tobytes()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    try:
        ds.save_as(path, enforce_file_format=True)       # pydicom 3
    except TypeError:
        ds.save_as(path, write_like_original=False)      # pydicom 2
    return sop_uid


def change(path, **tags):
    """Write other values into a file"""
    ds = pydicom.dcmread(path)
    for tag, value in tags.items():
        setattr(ds, tag, value)
    ds.save_as(path)


def in_one_image():
    """What a single image of a study may tell about the patient, when all of them have this name
    -> it, [(the tag, its value, how it is written in a text)]"""
    number = Dataset()
    number.PatientID = 'BETA423'
    return '=洪吉童=홍길동', [
        ('PatientName', 'HONG^GILDONG=洪吉童=홍길동', 'HONG GILDONG'), ('OtherPatientNames', 'BETA^UNIQUE', 'BETA UNIQUE'),
        ('OtherPatientIDsSequence', [number], 'BETA423'), ('PatientBirthDate', '19930415', '19930415')]


def us_frame(k, rows=120, columns=160):
    """The picture in frame k as RGB: four colours, and a white bar of 4 columns
    that is k columns further to the right in each frame."""
    img = np.zeros((rows, columns, 3), np.uint8)
    h, w = rows // 2, columns // 2
    for (ys, xs), colour in zip(((slice(0, h), slice(0, w)), (slice(0, h), slice(w, None)),
                                 (slice(h, None), slice(0, w)), (slice(h, None), slice(w, None))),
                                QUARTERS.values()):
        img[ys, xs] = colour
    x = k % (columns - 4)
    img[h - 10:h + 10, x:x + 4] = 255
    return img


def _to_ybr(rgb):
    rgb = rgb.astype(np.float64)
    m = np.array([[0.299, 0.587, 0.114], [-0.168736, -0.331264, 0.5], [0.5, -0.418688, -0.081312]])
    return np.clip(np.rint(rgb @ m.T + [0, 128, 128]), 0, 255).astype(np.uint8)


def region(x0, y0, x1, y1, dx=0.05, dy=0.05, *, form=1, units=(3, 3), low_priority=False):
    """An item of the Sequence of Ultrasound Regions; dx, dy: cm per pixel."""
    item = Dataset()
    item.RegionSpatialFormat = form                 # 1: 2D, 2: M-mode, 3: spectral
    item.RegionDataType = 1
    item.RegionFlags = int(low_priority)
    item.RegionLocationMinX0, item.RegionLocationMinY0 = x0, y0
    item.RegionLocationMaxX1, item.RegionLocationMaxY1 = x1, y1
    item.PhysicalUnitsXDirection, item.PhysicalUnitsYDirection = units      # 3: cm, 4: seconds
    item.PhysicalDeltaX, item.PhysicalDeltaY = dx, dy
    return item


def write_us(path, *, colour='RGB', frames=1, compress=None, rows=120, columns=160, regions=None,
             planar=0, tags=None, **ids):
    """One ultrasound file.  colour: its Photometric Interpretation; compress: a
    transfer syntax pydicom can write, or a function (RGB frame) -> JPEG bytes;
    tags: further attributes; ids: as for write_file."""
    study_uid = ids.pop('study_uid', None) or generate_uid()
    write_file(path, study_uid=study_uid, series_uid=ids.pop('series_uid', None) or generate_uid(),
               modality='US', size=8, **ids)
    ds = pydicom.dcmread(path)
    for name in ('ImagePositionPatient', 'ImageOrientationPatient', 'PixelSpacing', 'SliceThickness',
                 'RescaleIntercept', 'RescaleSlope'):
        delattr(ds, name)
    ds.Rows, ds.Columns = rows, columns
    ds.BitsAllocated = ds.BitsStored = 8
    ds.HighBit = 7
    ds.PhotometricInterpretation = colour
    pictures = [us_frame(k, rows, columns) for k in range(frames)]
    if colour == 'PALETTE COLOR':
        table = np.array(list(QUARTERS.values()) + [(255, 255, 255)], np.uint8)
        pictures = [np.argmax((p[:, :, None] == table).all(-1), axis=-1).astype(np.uint8) for p in pictures]
        wide = np.resize(table, (256, 3)).astype(np.uint16) * 256 + 90       # (90: not to be seen)
        for name, k in (('Red', 0), ('Green', 1), ('Blue', 2)):
            ds.add_new(f'{name}PaletteColorLookupTableDescriptor', 'US', [256, 0, 16])
            ds.add_new(f'{name}PaletteColorLookupTableData', 'OW', wide[:, k].tobytes())
    elif colour == 'MONOCHROME2':
        pictures = [p[..., 0] for p in pictures]
    else:
        ds.SamplesPerPixel = 3
        ds.PlanarConfiguration = planar
        if colour.startswith('YBR') and not callable(compress):
            pictures = [_to_ybr(p) for p in pictures]
        if colour == 'YBR_FULL_422' and not callable(compress):       # Y Y B R, B and R of every other
            pictures = [np.stack([p[:, 0::2, 0], p[:, 1::2, 0], p[:, 0::2, 1], p[:, 0::2, 2]], -1)
                        for p in pictures]
        elif planar:
            pictures = [p.transpose(2, 0, 1) for p in pictures]
    if frames > 1:
        ds.NumberOfFrames = frames
        ds.SOPClassUID = ds.file_meta.MediaStorageSOPClassUID = _US_CLIP
    if regions is not None:
        ds.SequenceOfUltrasoundRegions = regions
    for name, value in (tags or {}).items():
        setattr(ds, name, value)
    if callable(compress):
        ds.PixelData = encapsulate([compress(us_frame(k, rows, columns)) for k in range(frames)])
        ds['PixelData'].VR = 'OB'
        ds['PixelData'].is_undefined_length = True
        ds.file_meta.TransferSyntaxUID = JPEGBaseline8Bit
    else:
        ds.PixelData = b''.join(p.tobytes() for p in pictures)
        ds['PixelData'].VR = 'OB'
        if compress:
            ds.compress(compress, generate_instance_uid=False)
    ds.save_as(path)
    return study_uid


def write_film(path, data, syntax, *, frames=40, rows=64, columns=96, pieces=1, tags=None, **ids):
    """One file with a film in it (see films.py) -> its study UID.  syntax: 102 for 1.2.840.10008.1.2.4.102;
    frames, rows, columns: what the header says, which need not be so."""
    study_uid = write_us(path, rows=rows, columns=columns, study_description='Endoscopy', **ids)
    ds = pydicom.dcmread(path)
    ds.SOPClassUID = ds.file_meta.MediaStorageSOPClassUID = _ENDOSCOPY
    ds.Modality = 'ES'
    ds.PhotometricInterpretation = 'YBR_PARTIAL_420'
    ds.NumberOfFrames, ds.FrameTime = frames, 40.0
    for name, value in (tags or {}).items():
        setattr(ds, name, value)
    ds.file_meta.TransferSyntaxUID = f'1.2.840.10008.1.2.4.{syntax}'
    each = -(-len(data) // pieces // 2) * 2
    ds.PixelData = encapsulate([data[k:k + each] for k in range(0, len(data), each)], has_bot=False)
    ds['PixelData'].VR = 'OB'
    ds['PixelData'].is_undefined_length = True
    ds.save_as(path)
    return study_uid


def write_study(folder, *, series=((1, 'Axial', 4),), ext='.dcm', study_uid=None, **tags):
    """Write one study -> (study_uid, [series_uid, ...]).

    series: (number, description, number of images) per series."""
    study_uid = study_uid or generate_uid()
    series_uids = []
    for number, desc, n in series:
        suid = generate_uid()
        series_uids.append(suid)
        for k in range(1, n + 1):
            write_file(os.path.join(folder, f"S{number:03d}", f"IM{k:04d}{ext}"),
                       study_uid=study_uid, series_uid=suid, series_number=number,
                       series_description=desc, instance_number=k, n_instances=n, **tags)
    return study_uid, series_uids


def write_over(path, source):
    """Another file comes to the place of this one: of the same size, and with the same time."""
    was = os.stat(path)
    with open(source, 'rb') as f:
        new = f.read()
    assert len(new) == was.st_size, (len(new), was.st_size)
    time.sleep(0.02)                                # (the clock of a file system has steps)
    with open(path, 'r+b') as f:
        f.write(new)
    os.utime(path, ns=(was.st_atime_ns, was.st_mtime_ns))


def numbers_again(library):
    """The next folder gets the number of one that is gone, as from versions before 4.9.5: a
    window of one can have the same library open."""
    with library._conn() as conn:
        conn.execute("DELETE FROM meta WHERE key='last_root'")


def write_twins(one, two, same=('series', 'sop'), n=3):
    """Two patients whose files have the same UIDs but for the study's, as some
    programs that de-identify leave them -> (their study UIDs, the series UID).
    The pictures of the second are negatives of the first's."""
    study, (series,) = write_study(one, series=((1, 'Axial', n),), patient_name='ONE', patient_id='1')
    other = generate_uid()
    for k in range(1, n + 1):
        ds = pydicom.dcmread(os.path.join(one, 'S001', f'IM{k:04d}.dcm'))
        ds.PatientName, ds.PatientID, ds.StudyInstanceUID = 'TWO', '2', other
        if 'sop' not in same:
            ds.SOPInstanceUID = ds.file_meta.MediaStorageSOPInstanceUID = generate_uid()
        ds.PixelData = (4095 - ds.pixel_array).astype(np.uint16).tobytes()
        os.makedirs(two, exist_ok=True)
        ds.save_as(os.path.join(two, f'{k}.dcm'))
    return study, other, series


def write_b_value(folder, b, n=5, **tags):
    """MR images of one b-value: {b}-1.dcm, ..."""
    for k in range(1, n + 1):
        path = os.path.join(folder, f'{b}-{k}.dcm')
        write_file(path, modality='MR', series_description='DWI', instance_number=k, **tags)
        ds = pydicom.dcmread(path)
        ds.DiffusionBValue = float(b)
        ds.save_as(path)


def write_mixed(root):
    """Two b-values that are not one DWI.  mixed: of two patients with the same UIDs, and
    another series, of a third, and a file that does not say whose it is.  nouids: of two days of
    one patient, each in its folder.  copies: images, and those of a program that de-identified
    them and left the UIDs; it is made here with other pixels, so that the values tell."""
    folder, study, series = os.path.join(root, 'mixed'), generate_uid(), generate_uid()
    for b, who in ((0, 'ONE'), (1000, 'TWO')):
        write_b_value(folder, b, study_uid=study, series_uid=series, patient_name=f'{who}^MIXED', patient_id=who)
    write_b_value(os.path.join(folder, 'more'), 50, study_uid=study, series_uid=generate_uid(), series_number=2,
                  patient_name='THREE^MIXED', patient_id='THREE')
    write_b_value(os.path.join(folder, 'nobody'), 2000, 1, study_uid=study, series_uid=series, patient_name='',
                  patient_id='', birth_date='')
    study, series, sops = generate_uid(), generate_uid(), [generate_uid() for _ in range(3)]
    for name, pid in (('ORIGINAL^COPIED', 'C1'), ('CODE-002', 'CODE-002')):
        for k, sop in enumerate(sops, 1):
            path = os.path.join(root, 'copies', pid, f'{k}.dcm')
            write_file(path, study_uid=study, series_uid=series, sop_uid=sop, instance_number=k, patient_name=name,
                       patient_id=pid)
            if pid != 'C1':
                ds = pydicom.dcmread(path)
                ds.PatientIdentityRemoved = 'YES'
                ds.PixelData = (4095 - ds.pixel_array).astype(np.uint16).tobytes()
                ds.save_as(path)
    for b, day in ((0, '20261101'), (1000, '20261102')):
        write_b_value(os.path.join(root, 'nouids', day), b, study_uid='', series_uid='', study_date=day,
                      patient_name='NOUID^DAYS', patient_id='N1')


def write_replaced(root):
    """What can come to the place of a study: before; after, of another patient; uids, of that one and with
    the UIDs of the first; pixels, the first one processed anew.  The files of all four have the same names,
    sizes and times.  names: eight images in one folder, half of them without .dcm, and one of the others twice."""
    for folder, who, uids, inverse in (('before', 1, 1, False), ('after', 2, 2, True), ('uids', 2, 1, True),
                                       ('pixels', 1, 1, True)):
        for k in range(1, 9):
            path, uid = os.path.join(root, folder, f'{k}.dcm'), f'1.2.826.0.1.3680043.8.498.77{uids}'
            write_file(path, study_uid=uid, series_uid=f'{uid}.1', sop_uid=f'{uid}.1.{k}', instance_number=k, n_instances=8,
                       patient_name=('FIRST^PATIENT', 'OTHER^PATIENT')[who - 1], patient_id=f'77{who}')
            if inverse:
                ds = pydicom.dcmread(path)
                ds.PixelData = (4095 - ds.pixel_array).astype(np.uint16).tobytes()
                ds.save_as(path)
            os.utime(path, (1.8e9, 1.8e9))
    for k in range(1, 9):
        path = os.path.join(root, 'names', f'IM{k}' + '.dcm' * (k < 5))
        write_file(path, study_uid='1.2.826.0.1.3680043.8.498.773', series_uid='1.2.826.0.1.3680043.8.498.773.1',
                   instance_number=k, n_instances=8, patient_name='HALF^NAMED', patient_id='773')
    shutil.copy(os.path.join(root, 'names', 'IM1.dcm'), os.path.join(root, 'names', 'IM1'))


def write_films(root):
    """One of each kind that can be in a DICOM file, each in a folder of its own."""
    from films import film
    for kind, syntax in {'mpeg2': 100, 'mpeg2_ts': 101, 'h264_ts': 102, 'h264_mp4': 103, 'hevc_ts': 107, 'hevc_10': 108}.items():
        write_film(os.path.join(root, kind, '1.dcm'), film(kind), syntax, patient_name=f'FILM^{kind.upper()}', patient_id=kind)


def _body(x, y, z, lesion):
    """What is at a point of a made-up patient (mm; x to the left, y to the back, z to the head): the
    liver is at the right, the spine at the back, and a lesion of this radius is in the liver."""
    out = np.where((x / 130) ** 2 + (y / 90) ** 2 + (z / 220) ** 2 < 1, 300.0, 0.0)
    out = np.where((x + 65) ** 2 + y ** 2 + (z - 20) ** 2 < 48 ** 2, 520.0, out)
    out = np.where((x ** 2 + (y - 62) ** 2 < 15 ** 2) & (out > 0), 800.0, out)
    return np.where((x + 70) ** 2 + (y + 10) ** 2 + (z - 20) ** 2 < lesion ** 2, 1000.0, out)


def write_views(root):
    """What the ways of looking at images can be tried with.  before, now: two MR studies of one patient,
    whose heights are counted from points 40 mm apart, and in the second of which the lesion has grown
    from 8 to 14 mm; each has axial and sagittal images and an ADC in mm2/s.  ct: of the same patient;
    someone: another one's.  single: a radiograph with MONOCHROME1, and pixels twice as high as they are wide."""
    axial, sagittal = ([1, 0, 0], [0, 1, 0]), ([0, 1, 0], [0, 0, -1])
    size, spacing = 192, 1.5
    steps = (np.arange(size) - (size - 1) / 2) * spacing
    down, across = np.meshgrid(steps, steps, indexing='ij')

    def study(name, series, lesion, highest=0.0, modality='MR', **tags):
        uid, frame = generate_uid(), generate_uid()
        for no, (description, n, (row, column)) in enumerate(series, 1):
            series_uid, through = generate_uid(), np.cross(row, column)
            for k in range(n):
                middle = through * (k - (n - 1) / 2) * 5 + [0, 0, 20]
                if row == sagittal[0]:
                    middle = middle * [-1, 1, 1] + [-60, 0, 0]
                x, y, z = (middle[i] + across * row[i] + down * column[i] for i in range(3))
                values, path = _body(x, y, z, lesion), os.path.join(root, name, f'S{no}', f'{k + 1:03}.dcm')
                write_file(path, study_uid=uid, series_uid=series_uid, series_number=no, series_description=description,
                           instance_number=k + 1, modality=modality, size=size, **tags)
                adc = 'ADC' in description
                change(path, PixelData=(values * (2 if adc else 1)).astype(np.uint16).tobytes(), SliceThickness=5.0,
                       ImagePositionPatient=[float(v) for v in middle + [0, 0, highest] + steps[0] * np.add(row, column)],
                       ImageOrientationPatient=[*row, *column], PixelSpacing=[spacing] * 2, FrameOfReferenceUID=frame,
                       **dict(RescaleSlope='1e-6', WindowCenter='0.001', WindowWidth='0.002') if adc else {})
    one = dict(patient_name='LOOK^TWICE', patient_id='20000010')
    study('before', [('T2 ax', 30, axial), ('T2 sag', 24, sagittal), ('ADC', 30, axial)], 8, 40.0, **one,
          study_date='20260302', study_description='Liver MRI')
    study('now', [('t2_sag', 24, sagittal), ('ADC map', 30, axial), ('t2_ax', 30, axial)], 14, **one,
          study_date='20260914', study_description='Liver MRI follow-up')
    study('ct', [('Portal', 30, axial)], 14, modality='CT', **one, study_date='20260914', study_description='Liver CT')
    study('someone', [('T2 ax', 30, axial)], 20, patient_name='SOMEONE^ELSE', patient_id='20000011',
          study_date='20260914', study_description='Liver MRI')
    for no, (name, tags) in enumerate({'mono1': dict(PhotometricInterpretation='MONOCHROME1'),
                                       'high': dict(Rows=size // 2, PixelSpacing=[2 * spacing, spacing])}.items(), 1):
        path = os.path.join(root, 'single', f'{name}.dcm')
        write_file(path, study_uid=generate_uid(), series_uid=generate_uid(), modality='CR', size=size, series_number=no,
                   series_description=name, **one)
        values = _body(across, down, 20.0, 14).astype(np.uint16)
        change(path, **tags, PixelData=(values[::2] if name == 'high' else 1000 - values).tobytes())


def write_demo(root):
    """A small made-up library: several patients, modalities and dates; among them
    a large series, a DWI with three b-values in one series, a clip in colour with
    its scale, and two patients whose files have the same UIDs."""
    from datetime import date, timedelta
    today = date.today()
    d = lambda n: (today - timedelta(days=n)).strftime('%Y%m%d')
    demo = [
        ('hong', dict(patient_name='홍길동', patient_id='10234567', sex='M', birth_date='19680412',
                      modality='MR', study_date=d(0), study_description='Prostate MRI (mp)'),
         [(2, 'T2 TSE ax', 24), (3, 'T2 TSE sag', 20), (5, 'DWI b1000', 22), (6, 'ADC', 22),
          (8, 'DCE', 30)]),
        ('kim', dict(patient_name='김영희', patient_id='10458821', sex='F', birth_date='19830920',
                     modality='MR', study_date=d(1), study_description='Liver MRI (Gd-EOB)'),
         [(2, 'T2 HASTE', 30), (4, 'In/Opp', 30), (6, 'DWI b800', 28), (8, 'Pre', 40),
          (9, 'Arterial', 40), (10, 'Portal', 40), (12, 'HBP 20min', 40)]),
        ('lee', dict(patient_name='이철수', patient_id='10099312', sex='M', birth_date='19590203',
                     modality='CT', study_date=d(4), study_description='Chest CT (low dose)'),
         [(2, 'Lung 1.0', 60), (3, 'Mediastinum 3.0', 30)]),
        ('park', dict(patient_name='박민수', patient_id='10377140', sex='M', birth_date='19551130',
                      modality='CT', study_date=d(12), study_description='Abdomen+Pelvis CT (CE)'),
         [(2, 'Pre', 40), (3, 'Arterial', 40), (4, 'Portal', 40), (5, 'Coronal', 30)]),
        ('choi', dict(patient_name='CHOI^JIWOO', patient_id='10510077', sex='F', age='034Y',
                      modality='US', study_date=d(40), study_description='Thyroid US'),
         [(1, 'Thyroid', 12)]),
        ('jung', dict(patient_name='정수빈', patient_id='10288190', sex='F', birth_date='19741008',
                      modality='CR', study_date=d(75), study_description='Chest PA'),
         [(1, 'PA', 1)]),
    ]
    for name, tags, series in demo:
        write_study(os.path.join(root, name), series=series, **tags)
    write_study(os.path.join(root, 'large'), series=((2, 'Axial 512', 300),), size=512, patient_name='LARGE^SERIES',
                patient_id='20000001', study_date=d(2), study_description='Abdomen CT')
    folder = os.path.join(root, 'dwi')
    write_study(folder, series=((4, 'DWI b0/400/800', 36),), size=256, patient_name='DWI^THREE', patient_id='20000002',
                modality='MR', study_date=d(3), study_description='Liver MRI')
    for sub, _dirs, names in os.walk(folder):
        for n, name in enumerate(sorted(names)):
            ds = pydicom.dcmread(os.path.join(sub, name))
            ds.ImagePositionPatient, ds.DiffusionBValue = [0, 0, n % 12 * 5.0], (0.0, 400.0, 800.0)[n // 12]
            ds.save_as(os.path.join(sub, name))
    write_us(os.path.join(root, 'clip', 'clip.dcm'), frames=60, rows=480, columns=640,
             regions=[region(40, 40, 600, 440)], patient_name='CLIP^COLOUR', patient_id='20000003', study_date=d(5),
             study_description='Liver US')
    write_twins(os.path.join(root, 'twins', 'one'), os.path.join(root, 'twins', 'two'), n=5)


if __name__ == '__main__':
    if len(sys.argv) != 2:
        sys.exit(__doc__)
    write_demo(sys.argv[1])
    print('written to', sys.argv[1])
