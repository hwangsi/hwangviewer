# -*- mode: python ; coding: utf-8 -*-
#
# Hwang Viewer for Radiologic Presentation
#
# Build (or just run build.bat / build.bat onedir):
#   one file : .venv\Scripts\python.exe -m PyInstaller HwangViewer.spec
#              -> dist\HwangViewer.exe            (~48 MB, Python not required)
#   folder   : set HWANG_BUILD_MODE=onedir, then the same command
#              -> dist\HwangViewer\HwangViewer.exe (starts faster: nothing is
#                 unpacked to %TEMP% on each launch; ship the whole folder)
#
# Editions: the clinical one unless HWANG_EDITION=research, which adds the
# package research/ and is called HwangViewer-Research.  Same source, same
# version number (docs/ROADMAP.md, section 2).
#
import glob
import importlib.util
import os
import re
import sys
import zipfile

ONEDIR = os.environ.get('HWANG_BUILD_MODE', '').strip().lower() == 'onedir'
EDITION = os.environ.get('HWANG_EDITION', '').strip().lower() or 'clinical'
if EDITION not in ('clinical', 'research'):
    raise SystemExit(f"HWANG_EDITION is 'clinical' or 'research', not {EDITION!r}")
RESEARCH = EDITION == 'research'
NAME = 'HwangViewer-Research' if RESEARCH else 'HwangViewer'


def _modules(package):
    """All of a package of ours: it is imported by name, while the program runs,
    where the analysis does not see it."""
    top = os.path.join(SPECPATH, package)
    if not os.path.isfile(os.path.join(top, '__init__.py')):
        raise SystemExit(f"The research edition needs the package {top}")
    found = []
    for folder, subfolders, files in os.walk(top):
        subfolders[:] = sorted(d for d in subfolders if os.path.isfile(os.path.join(folder, d, '__init__.py')))
        at = os.path.relpath(folder, SPECPATH).split(os.sep)
        found += ['.'.join(at + ([] if f == '__init__.py' else [f[:-3]])) for f in sorted(files) if f.endswith('.py')]
    return found


# Single source of truth for the version: APP_VERSION in dicom_viewer.py
with open(os.path.join(SPECPATH, 'dicom_viewer.py'), encoding='utf-8') as _f:
    _src = _f.read()
VERSION = re.search(r'^APP_VERSION\s*=\s*["\']([0-9.]+)["\']', _src, re.M).group(1)

block_cipher = None

a = Analysis(
    ['dicom_viewer.py'],
    pathex=[],
    binaries=[],
    datas=[],
    hiddenimports=[
        'pydicom',
        'pydicom.pixels.decoders.gdcm',
        'pydicom.pixels.decoders.pylibjpeg',
        'pylibjpeg',
        # pylibjpeg loads its codecs through entry points, which static import
        # analysis cannot follow; name them so they are always bundled.
        'libjpeg',
        'openjpeg',
        'numpy',
    ] + (_modules('research') if RESEARCH else []),
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[
        'tkinter',
        'matplotlib',
        'scipy',
        'pandas',
        'PIL',
        'PySide6',
        'PyQt5',
        # No edition runs a model itself: that is for a server.
        'torch',
        'onnxruntime',
        'tensorflow',
    ] + ([] if RESEARCH else [
        # Not in the clinical edition, though they may be here for the other one.
        'research',
        'anthropic',
        'openai',
        'httpx',
    ]),
    win_no_prefer_redirects=False,
    win_private_assemblies=False,
    cipher=block_cipher,
    noarchive=False,
)

# Qt parts that the program never uses.  The one-file EXE writes every file to
# %TEMP% on each launch, and some security programs hold it up for each DLL that
# is new to them: seen with AhnLab Safe Transaction, 13 files of 0.5 to 0.9 s
# each when the EXE itself lies below %LOCALAPPDATA%, 6 of them of no use here.
# The image formats Qt can write stay (Qt6Gui itself has PNG and BMP): a picture
# is saved in the format of the name that is typed, .tif for example.
_UNUSED = re.compile(
    r'PyQt6/Qt6/(plugins/(generic|iconengines)/'
    r'|plugins/imageformats/(?!q(jpeg|tiff|webp|ico|icns)\.)'
    r'|plugins/platforms/(?!qwindows\.)'
    r'|translations/'
    r'|bin/(Qt6Network|Qt6Svg|opengl32sw)\.dll$)', re.I)
if sys.platform == 'win32':
    for _list in (a.binaries, a.datas):
        _list[:] = [e for e in _list if not _UNUSED.match(e[0].replace('\\', '/'))]


# FFmpeg, which PyQt6 brings along for QtMultimedia: hv_video plays films with it.  In the one-file
# EXE the five libraries are one packed file, which is unpacked when the first film is opened.
# Otherwise every start would have to write 20 MB more, and wait for the security program to look at
# five more DLLs.
def _video_parts(folder):
    parts = []
    for name in ('avutil', 'swresample', 'avcodec', 'avformat', 'swscale'):
        found = glob.glob(os.path.join(glob.escape(folder), name + '-*.dll'))
        if len(found) != 1:
            raise SystemExit(f"{name}-*.dll should be once in {folder}, not {len(found)} times")
        parts += found
    return parts


def _packed(parts, path):
    with zipfile.ZipFile(path, 'w', zipfile.ZIP_DEFLATED, compresslevel=9) as z:
        for part in parts:
            z.write(part, os.path.basename(part))
    return path


if sys.platform == 'win32':
    _parts = _video_parts(os.path.join(os.path.dirname(importlib.util.find_spec('PyQt6').origin), 'Qt6', 'bin'))
    if ONEDIR:
        a.datas += [(os.path.join('video', os.path.basename(p)), p, 'DATA') for p in _parts]
    else:
        a.datas += [('video.zip', _packed(_parts, os.path.join(workpath, 'video.zip')), 'DATA')]

pyz = PYZ(a.pure, a.zipped_data, cipher=block_cipher)

# Windows file properties (Explorer > Properties > Details).  An EXE with no
# version resource also looks more suspicious to antivirus heuristics.
version_info = None
if sys.platform == 'win32':
    from PyInstaller.utils.win32.versioninfo import (
        VSVersionInfo, FixedFileInfo, StringFileInfo, StringTable,
        StringStruct, VarFileInfo, VarStruct,
    )
    _nums = tuple(int(x) for x in VERSION.split('.'))[:4]
    _nums = _nums + (0,) * (4 - len(_nums))
    version_info = VSVersionInfo(
        ffi=FixedFileInfo(filevers=_nums, prodvers=_nums, mask=0x3F, flags=0x0,
                          OS=0x40004, fileType=0x1, subtype=0x0, date=(0, 0)),
        kids=[
            StringFileInfo([StringTable('040904B0', [
                StringStruct('CompanyName', 'Sungil Hwang'),
                StringStruct('FileDescription', 'Hwang Viewer for Radiologic Presentation'
                             + (' (Research)' if RESEARCH else '')),
                StringStruct('FileVersion', VERSION),
                StringStruct('InternalName', NAME),
                StringStruct('LegalCopyright', '(c) 2026 Sungil Hwang. Apache License 2.0'),
                StringStruct('OriginalFilename', NAME + '.exe'),
                StringStruct('ProductName', 'Hwang Viewer'),
                StringStruct('ProductVersion', VERSION),
            ])]),
            VarFileInfo([VarStruct('Translation', [0x0409, 1200])]),
        ],
    )

# UPX stays off: UPX-packed Qt DLLs are a common antivirus false positive and
# have to be unpacked again on every launch.
_exe_common = dict(
    name=NAME,
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=False,
    console=False,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
    icon=None,
    version=version_info,
)

if ONEDIR:
    exe = EXE(
        pyz,
        a.scripts,
        [],
        exclude_binaries=True,
        **_exe_common,
    )
    coll = COLLECT(
        exe,
        a.binaries,
        a.datas,
        strip=False,
        upx=False,
        upx_exclude=[],
        name=NAME,
    )
else:
    exe = EXE(
        pyz,
        a.scripts,
        a.binaries,
        a.zipfiles,
        a.datas,
        [],
        upx_exclude=[],
        runtime_tmpdir=None,
        **_exe_common,
    )
