"""De-identification of single files (hv_anonymize): python -m unittest discover -s tests"""

import copy
import io
import os
import re
import shutil
import sys
import tempfile
import unittest
from unittest import mock

import numpy as np
import pydicom
from pydicom._dicom_dict import DicomDictionary
from pydicom.dataelem import DataElement
from pydicom.dataset import Dataset
from pydicom.encaps import encapsulate
from pydicom.uid import ImplicitVRLittleEndian, JPEG2000Lossless, RLELossless, generate_uid

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), '..'))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

import hv_anonymize as hva                 # noqa: E402
import hv_dicom as hvd                     # noqa: E402
from make_dicom import region, write_file, write_us      # noqa: E402
from test_jpeg import jpeg                 # noqa: E402

SECRET = b'k' * 32
STUDY, SERIES = '1.2.410.200001.1.1', '1.2.410.200001.1.2'


def look_at(about, path):
    """What the review screen hands on when every frame was on the screen."""
    images = hvd.images_of(*hvd._read_dicom_header(path))
    pictures = [hva.erased_picture(hvd._pixel_args(i), about['keep']) for i in images]
    return {'keep': about['keep'], 'stamp': about['stamp'], 'black': (),
            'shown': {k: p and p[3] for k, p in enumerate(pictures)}}


class Case(unittest.TestCase):
    def setUp(self):
        self.dir = tempfile.mkdtemp(prefix='hv-anon-')
        self.addCleanup(shutil.rmtree, self.dir, True)
        self.out = os.path.join(self.dir, 'out')

    def make(self, change=None, name='a.dcm', **tags):
        """Write one image, changed by change(dataset) -> its path."""
        path = os.path.join(self.dir, 'src', name)
        args = dict(study_uid=STUDY, series_uid=SERIES, patient_name='홍^길동',
                    patient_id='12345678', birth_date='19700315', study_date='20260302',
                    accession='A2603020001', institution='Seoul Test Hospital')
        args.update(tags)
        write_file(path, **args)
        if change:
            ds = pydicom.dcmread(path)
            change(ds)
            ds.save_as(path, enforce_file_format=True)
        return path

    def job(self, days=-1000, code='HCC-001', study=STUDY, **more):
        return {'folder': self.out, 'secret': SECRET, 'code': code, 'days': days,
                'study_uid': study, 'run': 'test', **more}

    def run_one(self, path, series=SERIES, **job):
        sop = str(pydicom.dcmread(path, force=True, stop_before_pixels=True)
                  .get('SOPInstanceUID', '')) or None
        (what,), trouble = hva.anonymize_files(self.job(**job), [(path, sop, series)])
        self.assertIsNone(trouble)
        return what

    def written(self):
        return sorted(os.path.join(d, n) for d, _s, names in os.walk(self.out) for n in names)

    def copy(self, path, **job):
        self.assertEqual(self.run_one(path, **job), 'new')
        (out,) = self.written()
        return pydicom.dcmread(out)

    def header_bytes(self):
        """The written file without its pixels."""
        (out,) = self.written()
        n = len(pydicom.dcmread(out).PixelData)
        with open(out, 'rb') as f:
            return f.read()[:-n]

    def digits_left(self):
        """The same without the digits that are there by chance or on purpose:
        the new UIDs, and the edition of the standard."""
        return re.sub(rb'2\.25\.\d+|PS3\.15 2026e', b'', self.header_bytes())


class Identity(Case):
    def test_what_is_a_copy(self):
        """By what this program writes, and all of it: an original can look like one."""
        path = self.make()
        self.assertFalse(hva.is_a_copy(pydicom.dcmread(path)))
        for days in (-1000, None):
            ds = self.copy(path, days=days)
            self.assertTrue(hva.is_a_copy(ds))
            method = list(ds.DeidentificationMethod)
            shutil.rmtree(self.out)
        for tag, value in (
                ('PatientIdentityRemoved', 'NO'), ('PatientIdentityRemoved', None),
                ('PatientName', 'HCC-001=홍^길동'), ('PatientName', 'HCC-002'), ('PatientName', ''),
                ('PatientBirthDate', '19700315'),
                ('StudyInstanceUID', STUDY), ('SeriesInstanceUID', SERIES), ('SOPInstanceUID', '1.2.3'),
                ('DeidentificationMethod', None), ('DeidentificationMethod', method[0]),
                ('DeidentificationMethod', [method[0]]), ('DeidentificationMethod', method[::-1]),
                ('DeidentificationMethod', ['OTHER PROGRAM', *method[1:]]),
                ('DeidentificationMethod', [method[0], 'Dates kept'])):
            with self.subTest(tag=tag, value=value):
                other = copy.deepcopy(ds)
                setattr(other, tag, value) if value is not None else delattr(other, tag)
                self.assertFalse(hva.is_a_copy(other))
        for code, is_one in (('MY-1-0123', True), ('HCC-01', False), ('HCC001', False), ('', False), ('-001', False)):
            ds.PatientName = ds.PatientID = code
            self.assertEqual(hva.is_a_copy(ds), is_one, code)
        self.assertFalse(hva.is_a_copy(Dataset()))

    def test_patient_becomes_the_number(self):
        path = self.make(sex='F')
        before = pydicom.dcmread(path)
        ds = self.copy(path)
        self.assertEqual(str(ds.PatientName), 'HCC-001')
        self.assertEqual(ds.PatientID, 'HCC-001')
        self.assertEqual(ds.PatientBirthDate, '')
        self.assertEqual(ds.PatientSex, 'F')
        self.assertEqual(ds.PatientAge, '055Y')            # worked out from the two dates
        self.assertEqual(ds.AccessionNumber, '')
        self.assertNotIn('InstitutionName', ds)
        self.assertEqual(ds.PatientIdentityRemoved, 'YES')
        self.assertEqual([c.CodeValue for c in ds.DeidentificationMethodCodeSequence],
                         ['113100', '113105', '113107', '113108'])
        self.assertEqual(ds.LongitudinalTemporalInformationModified, 'MODIFIED')
        self.assertEqual(ds.PixelData, before.PixelData)
        self.assertEqual(ds.file_meta.TransferSyntaxUID, before.file_meta.TransferSyntaxUID)
        self.assertEqual(ds.file_meta.MediaStorageSOPInstanceUID, ds.SOPInstanceUID)
        for tag in ('Rows', 'Columns', 'PixelSpacing', 'RescaleSlope', 'RescaleIntercept',
                    'ImagePositionPatient', 'SliceThickness', 'SeriesNumber', 'InstanceNumber',
                    'SeriesDescription', 'StudyDescription', 'Modality'):
            self.assertEqual(ds[tag].value, before[tag].value, tag)

    def test_nothing_of_the_patient_is_left_in_the_file(self):
        """The needles are put everywhere a scanner or a PACS might put them."""
        def change(ds):
            ds.preamble = b'HONG 12345678'.ljust(128, b'\0')
            ds.file_meta.SourceApplicationEntityTitle = 'NEEDLE_AE'
            ds.OtherPatientIDs = ['12345678', '87654321']
            ds.OtherPatientNames = 'HONG^GILDONG'
            ds.PatientAddress = 'NEEDLE street 1'
            ds.PatientTelephoneNumbers = '010-1234-5678'
            ds.ReferringPhysicianName = 'NEEDLE^REFERRER'
            ds.OperatorsName = 'NEEDLE^OPERATOR'
            ds.StationName = 'NEEDLE_ST'
            ds.DeviceSerialNumber = 'NEEDLE77'
            ds.PatientComments = 'NEEDLE'
            ds.ImageComments = 'NEEDLE'
            ds.AdditionalPatientHistory = 'NEEDLE'
            item = Dataset()
            item.PatientID = '12345678'
            item.RequestedProcedureDescription = 'NEEDLE'
            item.AccessionNumber = 'A2603020001'
            ds.RequestAttributesSequence = [item]
            ds.add_new(0x00091010, 'LO', 'NEEDLE creator')
            ds.private_block(0x0029, 'SIEMENS CSA HEADER', create=True).add_new(
                0x10, 'OB', b'NEEDLE 12345678 ')
            inner = Dataset()
            inner.PatientName = 'HONG^GILDONG'
            ds.private_block(0x0031, 'NEEDLE PRIV', create=True).add_new(0x01, 'SQ', [inner])
            ds.add_new(0x60000010, 'US', 64)
            ds.add_new(0x60000011, 'US', 64)
            ds.add_new(0x60000022, 'LO', 'NEEDLE overlay')
            ds.add_new(0x60003000, 'OW', b'NEEDLE'.ljust(512, b'\0'))
            ds.add_new(0x50000005, 'US', 1)
            ds.add_new(0x50003000, 'OW', b'NEEDLE')
            icon = Dataset()
            icon.Rows = icon.Columns = icon.BitsAllocated = 8
            icon.PixelData = b'NEEDLE'
            ds.IconImageSequence = [icon]
            ds.add_new(0xFFFCFFFC, 'OB', b'NEEDLE')
        self.copy(self.make(change))
        raw = self.header_bytes()
        for needle in ('NEEDLE', '12345678', '87654321', 'HONG', 'GILDONG', '1234-5678',
                       'A2603020001', '20260302', '19700315', STUDY, SERIES, 'Seoul'):
            self.assertNotIn(needle.encode(), raw, needle)
        for enc in ('utf-8', 'cp949'):
            self.assertNotIn('길동'.encode(enc), raw)

    def test_descriptions_stay_unless_they_name_the_patient(self):
        cases = {
            'Liver dynamic, HONG': True, 'liver hong protocol': True, '간 MRI 홍길동': True,
            'recheck 12345678': True, 'CT 2026-03-02': True, 'CT 260302': True,
            'born 700315': True, 'Seoul Test Hospital CT': True, 'tel 010-9999-8888': True,
            '700315-1234567': True, 'reader@hospital.org': True,
            'HONGKONG protocol': False, 'HBP 20 min': False, '123456789 b': False,
            '조영증강 간 MRI': False,
        }
        for k, (text, goes) in enumerate(cases.items()):
            with self.subTest(text):
                shutil.rmtree(self.out, True)
                ds = self.copy(self.make(
                    lambda d: setattr(d, 'OtherPatientNames', 'HONG^GILDONG'),
                    name=f'{k}.dcm', series_description=text))
                self.assertEqual('SeriesDescription' in ds, not goes)
                self.assertEqual('StudyDescription' in ds, True)

    def test_names_that_are_words_of_ours(self):
        """What we write about the cleaning is not the patient's name."""
        for k, name in enumerate(('TEST^PATIENT', 'BASIC^DICOM', 'DATES^MODIFIED', 'HCC-001')):
            with self.subTest(name):
                shutil.rmtree(self.out, True)
                ds = self.copy(self.make(name=f'{k}.dcm', patient_name=name))
                self.assertEqual(len(ds.DeidentificationMethodCodeSequence), 4)

    def test_a_name_in_a_wrongly_declared_character_set(self):
        """Korean bytes in a file that says it is plain ASCII."""
        def change(ds):
            ds.SpecificCharacterSet = 'ISO_IR 100'
            ds.PatientName = '홍길동'.encode('cp949').decode('latin1')
            ds.SeriesDescription = 'Liver ' + '홍길동'.encode('cp949').decode('latin1')
        ds = self.copy(self.make(change))
        self.assertNotIn('SeriesDescription', ds)
        self.assertNotIn('홍길동'.encode('cp949'), self.header_bytes())

    def test_a_name_that_only_one_of_two_places_decodes(self):
        mojibake = 'Liver ' + '홍길동'.encode('cp949').decode('latin1')
        pattern = hva._pattern(frozenset(['홍길동']))
        self.assertTrue(hva._leaks(DataElement(0x0008103E, 'LO', mojibake), pattern))
        self.assertFalse(hva._leaks(DataElement(0x0008103E, 'LO', 'Liver'), pattern))

    def test_descriptions_inside_sequences_are_searched(self):
        def change(ds):
            item = Dataset()
            item.CodeValue, item.CodingSchemeDesignator = 'X1', '99LOCAL'
            item.CodeMeaning = 'Liver of 12345678'
            ds.ProcedureCodeSequence = [item]
        ds = self.copy(self.make(change))
        self.assertNotIn('CodeMeaning', ds.ProcedureCodeSequence[0])
        self.assertEqual(ds.ProcedureCodeSequence[0].CodeValue, 'X1')

    def test_attributes_no_one_knows_go(self):
        def change(ds):
            ds.add_new(0x00089999, 'LO', 'something')
            ds.SecondaryReviewerName = 'KIM^DOCTOR'     # and more that the table does not list
            ds.PatientBirthDateInAlternativeCalendar = 'Showa 45'
            ds.CommentsOnTheScheduledProcedureStep = 'worked at the harbour'
            ds.RetrieveURL = 'http://pacs.example/x'
            ds.FillerOrderNumberProcedure = 'O77'
            ds.NTPSourceAddress = '10.1.2.3'
            issuer = Dataset()
            issuer.LocalNamespaceEntityID = 'Harbour Hospital'
            ds.IssuerOfAccessionNumberSequence = [issuer]
            ds.EncryptedAttributesSequence = [Dataset()]
            ds.VisitStatusID = 'ADMITTED'
            ds.ConvolutionKernel = 'B30f'
        ds = self.copy(self.make(change))
        for gone in (0x00089999, 'SecondaryReviewerName', 'PatientBirthDateInAlternativeCalendar',
                     'CommentsOnTheScheduledProcedureStep', 'RetrieveURL',
                     'FillerOrderNumberProcedure', 'IssuerOfAccessionNumberSequence',
                     'EncryptedAttributesSequence', 'VisitStatusID', 'NTPSourceAddress'):
            self.assertNotIn(gone, ds)
        self.assertEqual(ds.ConvolutionKernel, 'B30f')

    def test_high_age_and_childrens_age(self):
        for k, (tags, age) in enumerate([
                (dict(birth_date='19300101'), '090Y'), (dict(age='095Y'), '090Y'),
                (dict(age='089Y'), '089Y'), (dict(age='006M'), '006M'),
                (dict(birth_date='20250901'), '006M'), (dict(birth_date=''), None),
                (dict(birth_date='00000000', study_date='00000000'), None),
                (dict(birth_date='19700000'), None)]):
            with self.subTest(tags):
                shutil.rmtree(self.out, True)
                ds = self.copy(self.make(name=f'{k}.dcm', **tags))
                self.assertEqual(ds.get('PatientAge'), age)


class Dates(Case):
    def change(self, ds):
        ds.SeriesDate, ds.SeriesTime = '20260302', '101500'
        ds.AcquisitionDateTime = '20260302101501.250000+0900'
        ds.AcquisitionTime = '101501'
        ds.ContentDate = '20260303'
        ds.DateOfLastCalibration = ['20260101', '20260201']
        item = Dataset()
        item.RadiopharmaceuticalStartDateTime = '20260302093000'
        ds.RadiopharmaceuticalInformationSequence = [item]
        ds.StudyUpdateDateTime = '20260304'                 # not in the table

    def test_all_dates_move_by_the_same_days(self):
        ds = self.copy(self.make(self.change), days=-1000)
        self.assertEqual(ds.StudyDate, '20230606')
        self.assertEqual(ds.StudyTime, '093000')
        self.assertEqual((ds.SeriesDate, ds.SeriesTime), ('20230606', '101500'))
        self.assertEqual(ds.AcquisitionDateTime, '20230606101501.250000+0900')
        self.assertEqual(ds.ContentDate, '20230607')
        self.assertEqual(list(ds.DateOfLastCalibration), ['20230407', '20230508'])
        self.assertEqual(ds.RadiopharmaceuticalInformationSequence[0]
                         .RadiopharmaceuticalStartDateTime, '20230606093000')
        self.assertEqual(ds.StudyUpdateDateTime, '20230608')
        self.assertNotIn(b'2026', self.digits_left())

    def test_dates_and_times_can_go(self):
        ds = self.copy(self.make(self.change), days=None)
        self.assertEqual((ds.StudyDate, ds.StudyTime), ('', ''))
        for tag in ('SeriesDate', 'SeriesTime', 'AcquisitionDateTime', 'AcquisitionTime',
                    'StudyUpdateDateTime', 'DateOfLastCalibration'):
            self.assertNotIn(tag, ds)
        self.assertEqual(ds.PatientAge, '055Y')
        self.assertEqual(ds.LongitudinalTemporalInformationModified, 'REMOVED')
        self.assertNotIn('113107', [c.CodeValue for c in ds.DeidentificationMethodCodeSequence])
        raw = self.digits_left()
        for left in (b'2026', b'1015', b'0930'):
            self.assertNotIn(left, raw)

    def test_shift_date(self):
        self.assertEqual(hva.shift_date('20240301', -1), '20240229')
        self.assertEqual(hva.shift_date('2024.03.01', 1), '20240302')
        for bad in ('', '2024', '202403', '20241301', 'abc', '20240301x'):
            self.assertEqual(hva.shift_date(bad, 5), '', bad)


class Uids(Case):
    def test_references_still_fit_and_classes_stay(self):
        frame, other = generate_uid(), generate_uid()

        def change(ds):
            ds.FrameOfReferenceUID = frame
            ref = Dataset()
            ref.ReferencedSOPClassUID = ds.SOPClassUID
            ref.ReferencedSOPInstanceUID = other
            ds.ReferencedImageSequence = [ref]
        path = self.make(change)
        before = pydicom.dcmread(path)
        ds = self.copy(path)
        self.assertEqual(ds.SOPClassUID, before.SOPClassUID)
        self.assertEqual(ds.StudyInstanceUID, hva.new_uid(SECRET, STUDY))
        self.assertEqual(ds.FrameOfReferenceUID, hva.new_uid(SECRET, frame))
        ref = ds.ReferencedImageSequence[0]
        self.assertEqual(ref.ReferencedSOPClassUID, before.SOPClassUID)
        self.assertEqual(ref.ReferencedSOPInstanceUID, hva.new_uid(SECRET, other))
        self.assertTrue(ds.SOPInstanceUID.is_valid)
        self.assertNotEqual(hva.new_uid(b'x' * 32, STUDY), hva.new_uid(SECRET, STUDY))

    def test_uids_that_everyone_shares_stay(self):
        private_class, talairach = '1.3.46.670589.11.0.0.12.1', '1.2.840.10008.1.4.1.1'

        def change(ds):
            ds.SOPClassUID = ds.file_meta.MediaStorageSOPClassUID = private_class
            ds.FrameOfReferenceUID = talairach
        ds = self.copy(self.make(change))
        self.assertEqual((ds.SOPClassUID, ds.file_meta.MediaStorageSOPClassUID,
                          ds.FrameOfReferenceUID), (private_class, private_class, talairach))

    def test_a_second_copy_is_not_written(self):
        path = self.make()
        self.copy(path)
        self.assertEqual(self.run_one(path), 'old')
        self.assertEqual(len(self.written()), 1)

    def test_files_without_uids(self):
        def change(ds):
            del ds.StudyInstanceUID, ds.SeriesInstanceUID
        path = self.make(change)
        ds = pydicom.dcmread(path)
        del ds.SOPInstanceUID
        ds.save_as(path)
        ds = self.copy(path, study='x2-study-1', series='x2-series-1')
        self.assertEqual(ds.StudyInstanceUID, hva.new_uid(SECRET, 'x2-study-1'))
        self.assertEqual(ds.SeriesInstanceUID, hva.new_uid(SECRET, 'x2-series-1'))
        self.assertEqual(self.run_one(path, study='x2-study-1', series='x2-series-1'), 'old')


class Formats(Case):
    def test_diffusion_values_survive(self):
        def change(ds):
            ds.private_block(0x0019, 'SIEMENS MR HEADER', create=True).add_new(0x0C, 'IS', '800')
            ds.private_block(0x0019, 'SIEMENS MR HEADER').add_new(0x08, 'CS', 'NEEDLE')
            ds.private_block(0x0043, 'GEMS_PARM_01', create=True).add_new(
                0x39, 'IS', ['1000000800', '8', '0', '0'])
            ds.private_block(0x2001, 'Philips Imaging DD 001', create=True).add_new(0x03, 'FL', 800.0)
            ds.DiffusionBValue = 800.0
        ds = self.copy(self.make(change, modality='MR'))
        self.assertEqual(ds.private_block(0x0019, 'SIEMENS MR HEADER')[0x0C].value, 800)
        self.assertNotIn(0x08, ds.private_block(0x0019, 'SIEMENS MR HEADER'))
        self.assertEqual(ds.private_block(0x0043, 'GEMS_PARM_01')[0x39].value[0], 1000000800)
        self.assertEqual(ds.private_block(0x2001, 'Philips Imaging DD 001')[0x03].value, 800.0)
        self.assertEqual(ds.DiffusionBValue, 800.0)
        self.assertIn('113111', [c.CodeValue for c in ds.DeidentificationMethodCodeSequence])

    def test_compressed_pixels_are_copied_as_they_are(self):
        data = encapsulate([bytes(range(200)) * 3])

        def change(ds):
            ds.file_meta.TransferSyntaxUID = JPEG2000Lossless
            ds.PixelData = data
            ds['PixelData'].VR = 'OB'
            ds['PixelData'].is_undefined_length = True
        ds = self.copy(self.make(change))
        self.assertEqual(ds.file_meta.TransferSyntaxUID, JPEG2000Lossless)
        self.assertEqual(ds.PixelData, data)

    def test_a_file_that_has_been_cut_short(self):
        """The copy would look whole: it is written anew, with the length it has."""
        def compressed(ds):
            ds.file_meta.TransferSyntaxUID = JPEG2000Lossless
            ds.PixelData = encapsulate([bytes(range(200)) * 3])
            ds['PixelData'].VR = 'OB'
            ds['PixelData'].is_undefined_length = True
        def of_floats(ds):
            ds.FloatPixelData = bytes(4 * ds.Rows * ds.Columns)
            ds.BitsAllocated = 32
            del ds.PixelData
        for k, change in enumerate((None, compressed, of_floats)):
            path = self.make(change, name=f'{k}.dcm')
            os.truncate(path, os.path.getsize(path) - 100)
            self.assertNotEqual(self.run_one(path), 'new')
            self.assertEqual(self.written(), [])

    def test_which_files_lack_their_end(self):
        """By their lengths alone; a file that is only odd is not said to."""
        frames = [bytes(range(200)) * 3, bytes(range(100)) * 2, bytes(300)]

        def compressed(syntax=JPEG2000Lossless, n=3, **how):
            def change(ds):
                ds.file_meta.TransferSyntaxUID = syntax
                ds.NumberOfFrames = n
                ds.PixelData = encapsulate(frames[:n], **how)
                ds['PixelData'].VR = 'OB'
                ds['PixelData'].is_undefined_length = True
            return change

        def of_floats(ds):
            ds.FloatPixelData = bytes(4 * ds.Rows * ds.Columns)
            del ds.PixelData

        def padded(ds):
            ds.PixelData += bytes(50)
            ds.add_new(0xFFFCFFFC, 'OB', bytes(200))
        kinds = {'explicit': None, 'floats': of_floats, 'padded': padded, 'compressed': compressed(),
                 'no table': compressed(has_bot=False), 'in pieces': compressed(fragments_per_frame=2),
                 'video': compressed('1.2.840.10008.1.2.4.102', 1)}
        paths = {name: self.make(change, name=name) for name, change in kinds.items()}
        for name, how in (('implicit', dict(implicit_vr=True, little_endian=True)),
                          ('big endian', dict(implicit_vr=False, little_endian=False))):
            ds = pydicom.dcmread(paths['explicit'])
            bare = Dataset()
            bare.update(ds)
            paths[name] = os.path.join(self.dir, 'src', name)
            if name == 'implicit':                    # also without a word about which it is
                with open(paths[name], 'wb') as f:
                    pydicom.dcmwrite(f, bare, enforce_file_format=False, **how)
            else:
                bare.file_meta = ds.file_meta
                bare.file_meta.TransferSyntaxUID = pydicom.uid.ExplicitVRBigEndian
                pydicom.dcmwrite(paths[name], bare, enforce_file_format=True)

        def is_cut(raw):
            return hvd.is_cut_short(io.BytesIO(raw))
        for name, path in paths.items():
            with open(path, 'rb') as f:
                raw = f.read()
            self.assertFalse(is_cut(raw), name)
            end = raw.rfind(b'\xfe\xff\xdd\xe0') if name in ('compressed', 'no table', 'in pieces', 'video') else (
                raw.rfind(b'\xfc\xff\xfc\xff') if name == 'padded' else len(raw))
            begin = max(raw.rfind(tag) for tag in (b'\xe0\x7f\x10\0', b'\xe0\x7f\x08\0', b'\x7f\xe0\0\x10'))
            for at in (end - 1, end - 300, begin + 20, begin + 3, begin, begin - 40):
                self.assertTrue(is_cut(raw[:at]), (name, at - begin))
            if end < len(raw):                        # only the mark for the end, or what comes after
                self.assertFalse(is_cut(raw[:end]), name)
        # What has no pixels, and is not meant to have any.
        for sop, cut in (('1.2.840.10008.5.1.4.1.1.4', True), ('1.2.840.10008.5.1.4.1.1.4.2', False),
                         ('1.2.840.10008.5.1.4.1.1.66', False), ('1.3.46.670589.11.0.0.12.1', False)):
            def header(ds, sop=sop):
                ds.SOPClassUID = ds.file_meta.MediaStorageSOPClassUID = sop
                del ds.PixelData
                if sop.endswith('.66'):
                    del ds.Rows
            with open(self.make(header, name='header'), 'rb') as f:
                self.assertEqual(is_cut(f.read()), cut, sop)
        self.assertFalse(is_cut(b'something else' * 100))

    def test_implicit_file_without_a_header(self):
        """As some old exports are: no preamble, no file meta information."""
        path = self.make()
        ds = pydicom.dcmread(path)
        pixels = ds.PixelData
        bare = Dataset()
        bare.update(ds)
        with open(path, 'wb') as f:
            pydicom.dcmwrite(f, bare, implicit_vr=True, little_endian=True, enforce_file_format=False)
        ds = self.copy(path)
        self.assertEqual(ds.file_meta.TransferSyntaxUID, ImplicitVRLittleEndian)
        self.assertEqual(ds.PixelData, pixels)

    def test_multi_frame_keeps_what_it_requires(self):
        def change(ds):
            ds.SOPClassUID = ds.file_meta.MediaStorageSOPClassUID = '1.2.840.10008.5.1.4.1.1.4.1'
            shared, frame, content = Dataset(), Dataset(), Dataset()
            content.FrameAcquisitionDateTime = '20260302101500'
            content.FrameComments = 'NEEDLE'
            frame.FrameContentSequence = [content]
            ds.SharedFunctionalGroupsSequence = [shared]
            ds.PerFrameFunctionalGroupsSequence = [frame]
            ds.NumberOfFrames = 1
            ds.DeviceSerialNumber = 'NEEDLE77'
        ds = self.copy(self.make(change, modality='MR'), days=-1000)
        content = ds.PerFrameFunctionalGroupsSequence[0].FrameContentSequence[0]
        self.assertEqual(content.FrameAcquisitionDateTime, '20230606101500')
        self.assertNotIn('FrameComments', content)
        self.assertEqual(ds.DeviceSerialNumber, 'ANONYMIZED')
        shutil.rmtree(self.out)                    # and someone cleaned it before
        self.copy(self.make(change, name='b.dcm', modality='MR', patient_name='ANONYMIZED'))


class LeftOut(Case):
    def test_empty_attributes_say_nothing(self):
        """Philips writes a Conversion Type without a value into every MR image;
        others do so with other attributes."""
        def philips(ds):
            ds.Manufacturer = 'Philips Medical Systems'
            ds.ImageType = ['ORIGINAL', 'PRIMARY', 'M_SE', 'M', 'SE']
            ds.ConversionType = ds.SecondaryCaptureDeviceManufacturer = ''
            ds.SecondaryCaptureDeviceID = ds.BurnedInAnnotation = ''
            ds.DiffusionBValue = 800
            block = ds.private_block(0x2001, 'Philips Imaging DD 001', create=True)
            block.add_new(0x03, 'FL', 800.0)
            block.add_new(0x10, 'LO', '홍길동')
        ds = self.copy(self.make(philips, modality='MR'))
        self.assertEqual(ds.DiffusionBValue, 800)
        self.assertEqual([e.value for e in ds if e.tag.is_private], ['Philips Imaging DD 001', 800.0])

        def everything(ds):
            for tag, (vr, _vm, _name, _retired, keyword) in DicomDictionary.items():
                if keyword and tag >> 16 not in (0, 2, 4, 0xFFFC, 0xFFFE) and tag not in ds:
                    ds.add_new(tag, vr.split()[0], [] if vr == 'SQ' else None)
            for element, vr in ((0x10, 'US'), (0x11, 'US'), (0x100, 'US'), (0x3000, 'OW')):
                ds.add_new((0x6000, element), vr, None)
        ds = pydicom.dcmread(self.make(everything, name='b.dcm'))
        self.assertGreater(len(ds), 3000)
        self.assertEqual(hva.why_not(ds), '')
        shutil.rmtree(self.out)
        self.copy(self.make(everything, name='b.dcm'))

    def test_reasons(self):
        def tag(**values):
            def change(ds):
                for k, v in values.items():
                    setattr(ds, k, v)
            return change

        def overlay_in_pixels(ds):
            ds.add_new(0x60000010, 'US', 64)
            ds.add_new(0x60000100, 'US', 16)
            ds.add_new(0x60000102, 'US', 12)

        def overlay_said_to_be_elsewhere(ds):
            overlay_in_pixels(ds)
            ds.add_new(0x60003000, 'OW', b'')

        def no_pixels(ds):
            del ds.PixelData
        capture = '1.2.840.10008.5.1.4.1.1.7'
        cases = [
            (tag(BurnedInAnnotation='YES'), {}, 'marked'),
            (tag(SOPClassUID=capture), {}, 'capture'),
            (tag(ImageType=['DERIVED', 'SECONDARY', 'SCREEN SAVE']), {}, 'capture'),
            (tag(ImageType=['DERIVED', 'SECONDARY', 'OTHER', 'CT_SOM5 PROT']), {}, 'capture'),
            (tag(ConversionType='WSD'), {}, 'capture'),
            (None, {'series_description': 'Dose Report'}, 'capture'),
            (None, {'modality': 'US'}, 'kind'),
            (tag(Modality='OT'), {}, 'kind'),
            (tag(PhotometricInterpretation='RGB'), {}, 'colour'),
            (overlay_in_pixels, {}, 'overlay'),
            (overlay_said_to_be_elsewhere, {}, 'overlay'),
            (no_pixels, {}, 'no_image'),
            (tag(PixelData=b''), {}, 'no_image'),
            (tag(ImageType=['DERIVED', 'SECONDARY', 'AXIAL', 'MPR'], BurnedInAnnotation='NO'),
             {'series_description': 'Screening low dose'}, 'new'),
        ]
        for k, (change, tags, expected) in enumerate(cases):
            with self.subTest(expected, k=k):
                self.assertEqual(self.run_one(self.make(change, name=f'{k}.dcm', **tags)), expected)
        self.assertEqual(len(self.written()), 1)

    def test_a_file_that_changed_since_it_was_indexed(self):
        path = self.make()
        self.assertEqual(self.run_one(path, study='1.2.3.4'), 'failed')
        (what,), _ = hva.anonymize_files(self.job(), [(path, '1.2.3.4.5', SERIES)])
        self.assertEqual(what, 'failed')
        self.assertEqual(self.written(), [])

    def test_unreadable_files(self):
        path = os.path.join(self.dir, 'broken.dcm')
        with open(path, 'wb') as f:
            f.write(b'not a dicom file')
        items = [(path, None, 'x'), (os.path.join(self.dir, 'gone.dcm'), None, 'x')]
        outcomes, trouble = hva.anonymize_files(self.job(), items)
        self.assertNotIn('new', outcomes)
        self.assertIsNone(trouble)
        self.assertEqual(self.written(), [])

    def test_a_copy_that_does_not_pass_is_not_kept(self):
        """Should the cleaning miss something, the check of the written file
        stops it."""
        real = hva._drop_leaks
        hva._drop_leaks = lambda ds, pattern: None
        self.addCleanup(setattr, hva, '_drop_leaks', real)
        self.assertEqual(self.run_one(self.make(series_description='for 12345678')), 'failed')
        hva._drop_leaks = real
        clean = hva._clean

        def forgetful(ds, *args):
            private = [ds[t] for t in ds.keys() if t.is_private]
            clean(ds, *args)
            for e in private:
                ds.add(e)
        hva._clean = forgetful
        self.addCleanup(setattr, hva, '_clean', clean)
        self.assertEqual(self.run_one(self.make(
            lambda ds: ds.add_new(0x00091010, 'LO', 'x'), name='b.dcm')), 'failed')
        self.assertEqual(self.written(), [])

    def test_trouble_on_the_side_of_the_copies_is_told_without_the_path(self):
        with open(self.out, 'w') as f:
            f.write('a file where the folder should be')
        outcomes, trouble = hva.anonymize_files(self.job(), [(self.make(), None, SERIES)] * 2)
        self.assertEqual(outcomes, [])
        self.assertNotIn(self.dir, trouble[1])


class Texts(Case):
    """What people type about a study."""

    def known(self, **tags):
        return hva.text_identifiers(pydicom.dcmread(self.make(**{
            'patient_name': 'SMITH^JOHN=金吉東=홍길동', 'patient_id': 'X-990017', 'accession': '72345678',
            'birth_date': '19700704', 'study_date': '20260105', 'institution': '가나다대학교병원', **tags})))

    def test_what_may_tell_who_it_is(self):
        """Each is found as a whole, and with other words around it."""
        known = self.known()
        for text in (
                '15-Mar-2025', '15 Mar 25', 'Mar-2025', '2025 March', '04Jul2026', '4-JUL-26', "'25.3",
                'March 15', 'MARCH 15', 'july 4', '20 Aug', 'MAR-2025', 'Mar 15', '15 March', '15th of March', 'March 15, 2025',
                'may 2025', 'May 5', '5 May', '15 de marzo de 2025', '15 of May 2025',
                '2025-03-15', '2025. 3. 15', '2025.3', '20250315', '221205', '25.3.15', '15/03/2025',
                '2025년 3월', '25년 3월 2일', '3월 15일', '3月15日',
                '1/5', '01/05', '1/5/26', '7/4', '2026-01-05', '19700704',
                '93M', '93 F', 'F/93', 'M / 95', '95세', '93yo', '93 y.o', '93-yr-old', 'aged 93', '102-year-old',
                'x-990017', '990017', 'X990017', '72345678', '7234-5678', '10234567', 'S26-12345', 'MR 26-0012345',
                '02-2072-1234', '010-1234-5678', '+82-10-1234-5678', '900101-1234567',
                '홍길동', '홍 길동', '길동 님', '길동씨', '홍씨', '金吉東', 'JOHN', 'Smith', 'John Smith', 'Smith, John',
                '가나다대', '가나다대학교병원'):
            for typed in (text, f'가 {text}, 나', f'({text})'):
                with self.subTest(typed):
                    self.assertEqual(hva.found_in_text(typed, known), [text])
        self.assertEqual(hva.found_in_text('Mar 2025에 길동님이 가나다대병원', known),
                         ['Mar 2025', '길동님', '가나다대'])
        self.assertTrue(hva.found_in_text('write to a@b.com', known))
        for typed, word in (('간암, 홍길동', '홍길동'), ('내원 May 5', 'May 5')):          # as from a Mac
            self.assertEqual(hva.found_in_text(hva.unicodedata.normalize('NFD', typed), known), [word])

    def test_names(self):
        for name, texts in {
                '김지연': ('김지연', '김 지연', '지연 님', '김씨'), '김^지연': ('김지연', '지연씨'), '김훈': ('김훈',),
                'KIM^MIN SOO': ('Min-soo', 'Minsoo Kim', 'KIM', 'kimminsoo'), 'KIM YOUNG HEE': ('Young Hee',),
                'WHITE^JOHN': ('John White', 'White, John', 'whitejohn'), '李^英姬': ('英姬',)}.items():
            for text in texts:
                with self.subTest(name=name, text=text):
                    self.assertTrue(hva.found_in_text(text, self.known(patient_name=name)))
        # parts of names that are words, too
        for name, text in {
                '김지연': '지연기에 씻김, 지연 조영증강', '김^지연': '지연 영상', '박지수': '체질량지수', '김하나': '결절이 하나',
                '김신호': '고신호강도', '박성인': '성인 환자', '김정상': '정상 간, 정상군', '김훈': '훈련',
                'KIM^MIN SOO': 'HBP 20 min', 'KIM YOUNG HEE': 'young woman',
                'WHITE^JOHN': 'white matter'}.items():
            with self.subTest(name=name, text=text):
                self.assertEqual(hva.found_in_text(text, self.known(patient_name=name)), [])

    def test_hospitals(self):
        for name, text in {'Seoul National University Hospital': 'Seoul National', '서울아산병원': '서울아산',
                           '다라대병원': '다라대', 'Mayo Clinic': 'Mayo Clinic'}.items():
            with self.subTest(name):
                self.assertEqual(hva.found_in_text(text, self.known(institution=name)), [text])
        for name, text in {'아주대학교병원': '아주 대형 종괴, 아주 대동맥 가까이', 'Mayo Clinic': 'mayo criteria',
                           'General Hospital': 'general'}.items():
            with self.subTest(name):
                self.assertEqual(hva.found_in_text(text, self.known(institution=name)), [])

    def test_what_belongs_in_a_teaching_file(self):
        known = self.known(patient_id='1234')
        for text in ('58세 남자, 만성 B형간염. AFP 12 ng/mL', 'S8에 2.4 cm 결절, 조영 후 washout',
                     'b=0, 50, 400, 800 s/mm2', 'LN 2/15 전이, Ki-67 10%', '1.5 x 2.3 x 3.1 cm',
                     '12.5-10.2 mm', 'LI-RADS v2018 LR-5', 'TR/TE 2500/80', 'ADC 0.0012345',
                     'Gleason 4+3=7, PI-RADS 4/5', '90세 이상, aged 58', 'PLT 150000', '2018년 개정판',
                     'AASLD 2023 guideline', '3-5 min 지연기', 'HU 45/120/90', '1년 후, 6개월 간격',
                     'C-spine 4-5-6', 'S5/6/7', 'Johnson criteria', 'may enhance 10 percent',
                     'HBV DNA 1250000 IU/mL', 'HBV DNA 1250000', 'AFP 1200000 ng/mL', 'AFP: 1200000',
                     '120315 IU/L', '혈소판 150101', 'CA 19-9 1203456', '150101 copies', 'LI-RADS v2018.12',
                     'PMID 33620287', 'PMID: 33620287', 'NCT04158713', 'KCT0001234', '12.5.3 mm',
                     'slice 1/5/10 mm', 'AFP 1234.5', 'Tc-99m MDP', 'TC-99M MDP', '99mTc-DTPA', '99m Tc',
                     'may 10 percent', 'LI-RADS v2018 may be', 'march fracture', 'OCT 3', 'MAR 2 적용',
                     'CT with MAR 10', '5 sep', '100 F', '95 M/s', '120 kVp, 100 mL', '91 m/s', '100m 거리',
                     'T10-12 압박골절', '3.0T', 'G12-3456'):
            with self.subTest(text):
                self.assertEqual(hva.found_in_text(text, known), [])
        # the patient's own number is one, whatever stands around it
        self.assertEqual(hva.found_in_text('AFP 1250000 IU/mL', self.known(patient_id='1250000')), ['1250000'])


class Ultrasound(Case):
    """Pictures of a screen: a name at the top, the image in a region below."""
    KEEP = (20, 30, 140, 100)

    def screen(self, name='us.dcm', regions=None, **how):
        path = os.path.join(self.dir, 'src', name)
        args = dict(study_uid=STUDY, series_uid=SERIES, patient_name='홍^길동', patient_id='12345678',
                    birth_date='19700315', study_date='20260302',
                    regions=[region(20, 30, 139, 99)] if regions is None else regions)
        write_us(path, **{**args, **how})
        return path

    def go(self, path, **reviewed):
        """Copy it, as reviewed -> (outcome, the pictures in the copy or None)."""
        look = self.run_one(path)
        self.assertIsInstance(look, dict, look)
        self.assertEqual(self.written(), [])
        look = {**look_at(look, path), **reviewed}
        what = self.run_one(path, reviewed={path: look})
        return what, [self.pictures(p) for p in self.written()]

    @staticmethod
    def pictures(path):
        return [hvd._read_pixel_array(*hvd._pixel_args(i))
                for i in hvd.images_of(*hvd._read_dicom_header(path))]

    def test_only_the_image_is_left(self):
        kinds = [('RGB', None), ('YBR_FULL', None), ('YBR_FULL_422', None), ('PALETTE COLOR', None),
                 ('MONOCHROME2', None), ('RGB', RLELossless), ('YBR_FULL_422', jpeg)]
        for colour, compress in kinds:
            for frames in (1, 3):
                with self.subTest(colour, compress=compress, frames=frames):
                    shutil.rmtree(self.out, ignore_errors=True)
                    path = self.screen(colour=colour, compress=compress, frames=frames)
                    before = self.pictures(path)
                    what, (after,) = self.go(path, black=((50, 40, 60, 45),))
                    self.assertEqual((what, len(after)), ('new', frames))
                    for a, b in zip(before, after):
                        self.assertGreater(a[:30].max(), 0)
                        expected = np.zeros_like(a)
                        expected[30:100, 20:140] = a[30:100, 20:140]
                        expected[40:45, 50:60] = 0
                        np.testing.assert_array_equal(b, expected)

    def test_the_header_of_the_copy(self):
        path = self.screen(colour='PALETTE COLOR', frames=2, tags={
            'ImageType': ['ORIGINAL', 'PRIMARY', 'ABDOMINAL'], 'BurnedInAnnotation': 'YES', 'CineRate': 20})
        ds = pydicom.dcmread(path)
        ds.add_new(0x00280106, 'US', 3)                          # smallest value of what the pixels were
        ds.file_meta.TransferSyntaxUID = ImplicitVRLittleEndian   # as many devices write it
        ds.save_as(path)
        self.assertTrue(pydicom.dcmread(path).original_encoding[0])
        self.assertEqual(self.go(path)[0], 'new')
        ds = pydicom.dcmread(self.written()[0])
        self.assertEqual((str(ds.PatientName), ds.PatientID), ('HCC-001', 'HCC-001'))
        self.assertEqual(ds.file_meta.TransferSyntaxUID, JPEG2000Lossless)
        self.assertEqual((ds.SamplesPerPixel, ds.PhotometricInterpretation, ds.PlanarConfiguration),
                         (3, 'YBR_RCT', 0))
        self.assertEqual((ds.NumberOfFrames, ds.CineRate, ds.Rows, ds.Columns), (2, 20, 120, 160))
        self.assertEqual(ds.ImageType, ['DERIVED', 'PRIMARY', 'ABDOMINAL'])
        self.assertEqual(ds.BurnedInAnnotation, 'NO')
        self.assertIn('113101', [c.CodeValue for c in ds.DeidentificationMethodCodeSequence])
        self.assertEqual(ds.SequenceOfUltrasoundRegions[0].PhysicalDeltaX, 0.05)       # still measured in mm
        self.assertNotIn('LossyImageCompression', ds)
        for name in ('RedPaletteColorLookupTableData', 'SmallestImagePixelValue'):
            self.assertNotIn(name, ds)
        self.assertEqual(ds.pixel_array.shape, (2, 120, 160, 3))                       # others can read it
        for how, there in (({'colour': 'YBR_FULL_422', 'compress': jpeg}, '01'),
                           ({'colour': 'YBR_FULL_422', 'compress': jpeg,
                             'tags': {'LossyImageCompression': '01', 'LossyImageCompressionRatio': 9}}, '01'),
                           ({'colour': 'MONOCHROME2'}, None)):
            shutil.rmtree(self.out)
            self.assertEqual(self.go(self.screen(**how))[0], 'new')
            ds = pydicom.dcmread(self.written()[0])
            self.assertEqual(ds.get('LossyImageCompression'), there)
        self.assertEqual((ds.SamplesPerPixel, ds.PhotometricInterpretation), (1, 'MONOCHROME2'))
        self.assertNotIn('PlanarConfiguration', ds)

    def test_what_is_looked_at_is_what_is_written(self):
        path = self.screen(frames=3, colour='YBR_FULL_422', compress=jpeg)
        look = self.run_one(path)
        self.assertEqual((look['keep'], look['frames'], look['rows'], look['columns']), ((self.KEEP,), 3, 120, 160))
        black = ((30, 35, 90, 60),)
        _what, (after,) = self.go(path, black=black)
        for image, written in zip(hvd.images_of(*hvd._read_dicom_header(path)), after):
            w, h, data, digest = hva.erased_picture(hvd._pixel_args(image), look['keep'])
            seen = np.frombuffer(data, np.uint8).reshape(h, w, 3).copy()
            self.assertEqual(digest, hva._digest(seen))
            seen[35:60, 30:90] = 0
            np.testing.assert_array_equal(seen, written)
        self.assertIsNone(hva.erased_picture((os.path.join(self.dir, 'gone.dcm'),), look['keep']))

    def test_grey_values_with_a_rescale(self):
        """What is 0 in the file need not be 0 after the rescale of the header."""
        for frames in (1, 3):
            for slope, intercept in ((1, -5), (2, 10), (1, 0)):
                with self.subTest(frames=frames, slope=slope, intercept=intercept):
                    shutil.rmtree(self.out, ignore_errors=True)
                    path = self.screen(colour='MONOCHROME2', frames=frames,
                                       tags={'RescaleSlope': slope, 'RescaleIntercept': intercept})
                    self.assertEqual(self.go(path, black=((50, 40, 60, 45),))[0], 'new')
                    ds = pydicom.dcmread(self.written()[0])
                    self.assertEqual((ds.RescaleSlope, ds.RescaleIntercept), (slope, intercept))
                    before = pydicom.dcmread(path).pixel_array.reshape(frames, 120, 160)
                    after = ds.pixel_array.reshape(frames, 120, 160)
                    expected = np.zeros_like(before)
                    expected[:, 30:100, 20:140] = before[:, 30:100, 20:140]
                    expected[:, 40:45, 50:60] = 0
                    np.testing.assert_array_equal(after, expected)

    def test_a_dim_image_is_looked_at_as_bright_as_viewers_show_it(self):
        def white(colour='MONOCHROME2', **tags):
            return self.run_one(self.screen(colour=colour, tags=tags))['white']
        self.assertEqual(white(), 255)
        self.assertEqual(white(WindowCenter=127, WindowWidth=255), 254.5)
        self.assertEqual(white(WindowCenter=60, WindowWidth=100), 110)
        self.assertEqual(white(WindowCenter=60, WindowWidth=100, RescaleSlope=2, RescaleIntercept=10), 50)
        self.assertEqual(white(WindowCenter=300, WindowWidth=400), 255)
        self.assertEqual(white(WindowCenter=60, WindowWidth=100, RescaleSlope=0, RescaleIntercept=0), 255)
        self.assertEqual(white(WindowCenter=-60, WindowWidth=100), 255)
        self.assertEqual(white('RGB', WindowCenter=60, WindowWidth=100), 255)       # a window is not for colours

        def shown(values, top):
            with mock.patch.object(hva, 'erased_frame', lambda *_: np.array([values], np.uint8)):
                return list(hva.erased_picture(('x',), (), top)[2])
        self.assertEqual(shown([0, 1, 60, 200], 255), [0, 1, 60, 200])
        self.assertEqual(shown([0, 1, 7, 15], 15), [0, 17, 119, 255])
        self.assertEqual(shown([0, 7, 15], 60), [0, 30, 64])
        self.assertEqual(shown([0, 7, 15, 102], 15), [0, 18, 38, 255])      # brighter than white: nothing is cut off
        self.assertEqual(shown([0, 0], 15), [0, 0])

    def test_regions(self):
        def regions(*items, **size):
            ds = Dataset()
            ds.Rows, ds.Columns = 100, 200
            for name, value in size.items():
                setattr(ds, name, value)
            ds.SequenceOfUltrasoundRegions = list(items)
            return hva.image_regions(ds)
        image, bar = region(10, 20, 99, 89), region(150, 20, 159, 89, form=5, units=(0, 0))
        self.assertEqual(regions(image, bar, image), ((10, 20, 100, 90), (150, 20, 160, 90)))
        self.assertEqual(regions(region(0, 0, 200, 100)), ((0, 0, 200, 100),))      # ends counted from 1
        for form in (2, 3, 4):
            self.assertEqual(len(regions(region(10, 20, 99, 89, form=form))), 1)
        broken = region(10, 20, 99, 89)
        del broken.RegionLocationMaxY1
        self.assertEqual(regions(image, broken), ((10, 20, 100, 90),))
        for none in ((), (bar,), (broken,), (region(10, 20, 99, 89, form=0),), (region(50, 20, 50, 89),),
                     (image, region(10, 20, 201, 89)), (image, region(10, 20, 99, 101))):
            self.assertEqual(regions(*none), ())

    def test_which_ones_can_be_looked_at(self):
        def tag(**tags):
            return {'tags': tags}
        capture = '1.2.840.10008.5.1.4.1.1.7'
        for k, (how, expected) in enumerate((
                (dict(regions=[]), 'regions'),
                (dict(regions=[region(20, 30, 400, 99)]), 'regions'),
                (tag(SOPClassUID=capture), 'capture'),
                (tag(BitsAllocated=16, BitsStored=12), 'kind'),
                (tag(PixelRepresentation=1), 'kind'),
                (tag(PhotometricInterpretation='YBR_PARTIAL_420'), 'kind'),
                (tag(PhotometricInterpretation='MONOCHROME1'), 'kind'),
                (tag(ConversionType='WSD', BurnedInAnnotation='YES', Modality='IVUS'), None))):
            with self.subTest(expected, k=k):
                got = self.run_one(self.screen(f'{k}.dcm', **how))
                self.assertEqual(None if isinstance(got, dict) else got, expected)
        path = self.screen('film.dcm', frames=2)
        ds = pydicom.dcmread(path)
        del ds.PixelData
        ds.save_as(path)
        self.assertEqual(self.run_one(path), 'no_image')
        ds.file_meta.TransferSyntaxUID = '1.2.840.10008.1.2.4.102'
        ds.PixelData = encapsulate([b'not really a film '])
        ds['PixelData'].VR = 'OB'
        ds.save_as(path)
        self.assertEqual(self.run_one(path), 'kind')
        self.assertEqual(self.written(), [])

    def test_only_what_was_looked_at_goes_in(self):
        path, other = self.screen(), self.screen('other.dcm', instance_number=2)
        about = self.run_one(path)
        look = look_at(about, path)
        self.assertIsInstance(self.run_one(other, reviewed={path: look}), dict)      # not this one
        whole = look_at({**about, 'keep': ((0, 0, 160, 120),)}, path)
        self.assertEqual(self.run_one(path, reviewed={path: whole}), 'failed')
        with open(path, 'ab') as f:                                                  # changed since
            f.write(b'\0\0')
        self.assertEqual(self.run_one(path, reviewed={path: look}), 'failed')
        self.assertEqual(self.written(), [])

    def test_a_frame_that_is_not_what_was_on_the_screen(self):
        """Whatever the reason: a clip goes in only if every frame that was shown
        is the same when it is written."""
        path = self.screen(frames=5, regions=[region(0, 30, 139, 99)])       # (what moves is in it)
        shown = look_at(self.run_one(path), path)['shown']
        self.assertEqual(len(set(shown.values())), 5)
        for wrong in ({}, {7: shown[0]}, {k: shown[0] for k in shown}, *({**shown, k: b'?' * 16} for k in shown)):
            self.assertEqual(self.go(path, shown=wrong), ('failed', []))
        real = hva._stored
        for x, y, what in ((30, 40, 'failed'), (5, 5, 'new')):               # in the image, and what is erased
            def otherwise(args):
                arr = real(args).copy()
                if args[1] == 3:
                    arr[y, x] ^= 1
                return arr
            look = look_at(self.run_one(path), path)
            with mock.patch.object(hva, '_stored', otherwise):
                self.assertEqual(self.run_one(path, reviewed={path: look}), what)
            self.assertEqual(len(self.written()), what == 'new')
        shutil.rmtree(self.out)
        self.assertEqual(self.go(path, shown={3: shown[3]})[0], 'new')        # the others were not looked at

    def test_a_copy_that_is_not_black_is_not_kept(self):
        path = self.screen(frames=3)
        with mock.patch.object(hva, 'erased_frame', lambda args, *_: hvd._read_pixel_array(*args[:3], (1.0, 0.0))):
            self.assertEqual(self.go(path)[0], 'failed')
        with mock.patch.object(hva, 'erased_frame', lambda *_: None):
            self.assertEqual(self.go(path)[0], 'failed')
        real = hva._erase
        with mock.patch.object(hva, '_erase', lambda ds, path, look, *rest: real(ds, path, {**look, 'black': ()}, *rest)):
            self.assertEqual(self.go(path, black=((50, 40, 60, 45),))[0], 'failed')
        self.assertEqual(self.written(), [])

    def test_nothing_of_the_patient_is_left(self):
        path = self.screen(tags={'PatientComments': '홍길동', 'StudyDescription': 'US 12345678',
                                 'InstitutionName': 'Seoul Test Hospital'})
        self.go(path)
        with open(self.written()[0], 'rb') as f:
            data = f.read()
        for text in ('홍', '12345678', 'Seoul'):
            self.assertNotIn(text.encode(), data)


class Table(unittest.TestCase):
    def test_table_is_whole(self):
        """Table E.1-1 of the 2026e edition: 653 plain tags."""
        self.assertEqual(len(hva._ACTIONS), 653)
        self.assertEqual(hva._ACTIONS[0x00100010], 'Z')
        self.assertEqual(hva._ACTIONS[0x00100020], 'Z/D')
        self.assertEqual(hva._ACTIONS[0x0020000D], 'U')
        self.assertEqual(hva._ACTIONS[0x00104000], 'X')
        self.assertTrue(all(t in hva._ACTIONS for t in hva._DATES | hva._KEPT))
        self.assertNotIn(0x00100030, hva._DATES)


if __name__ == '__main__':
    unittest.main()
