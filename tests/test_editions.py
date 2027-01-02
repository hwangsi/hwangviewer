"""What keeps the clinical edition what it is: no network, no other packages, no
word of the research modules, which it does without; and how the editions are built.

    python -m unittest discover -s tests
"""

import ast
import glob
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
CORE = sorted(os.path.basename(p) for p in [os.path.join(ROOT, 'dicom_viewer.py'), *glob.glob(
    os.path.join(ROOT, 'hv_*.py'))])

# Of the standard library, what talks to other computers.
NETWORK = {'socket', 'ssl', 'http', 'urllib', 'ftplib', 'smtplib', 'poplib', 'imaplib', 'nntplib', 'telnetlib',
           'xmlrpc', 'socketserver', 'asyncio', 'wsgiref', 'webbrowser'}
PACKAGES = {'numpy', 'pydicom', 'PyQt6', 'pylibjpeg', 'openjpeg', 'libjpeg'}
QT = {'QtCore', 'QtGui', 'QtWidgets', 'sip'}


def read(name):
    with open(os.path.join(ROOT, name), encoding='utf-8') as f:
        return f.read()


def imported(tree):
    """The full names of what a module imports, wherever it does."""
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            yield from (alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            yield from (f'{node.module}.{alias.name}' for alias in node.names)


def called(tree):
    for node in ast.walk(tree):
        if isinstance(node, ast.Call):
            yield getattr(node.func, 'id', None) or getattr(node.func, 'attr', None)


class SourceTests(unittest.TestCase):
    def test_what_the_core_imports(self):
        self.assertIn('hv_extend.py', CORE)
        ours, seen = {name[:-3] for name in CORE}, set()
        for name in CORE:
            for full in imported(ast.parse(read(name))):
                top, *rest = full.split('.')
                seen.add(top)
                with self.subTest(file=name, imports=full):
                    self.assertNotIn(top, NETWORK)
                    self.assertTrue(top in ours or top in PACKAGES or top in sys.stdlib_module_names, "a new package")
                    self.assertNotEqual(full.split('.')[:2], ['pydicom', 'data'])        # it downloads files
                    if top == 'PyQt6':
                        self.assertIn(rest[0], QT)
        self.assertLessEqual({'numpy', 'pydicom', 'PyQt6'}, seen)            # (it was looked at)

    def test_one_place_calls_what_the_core_does_not_know(self):
        for name in CORE:
            tree = ast.parse(read(name))
            calls = [c for c in called(tree) if c in ('import_module', '__import__', 'exec_module', 'run_path',
                                                      'run_module')]
            calls += [n.func.id for n in ast.walk(tree) if isinstance(n, ast.Call)
                      and getattr(n.func, 'id', None) in ('eval', 'exec', 'compile')]
            self.assertEqual(calls, ['import_module'] if name == 'hv_extend.py' else [], name)

    def test_the_core_does_not_know_the_research_modules(self):
        for name in CORE:
            text = read(name)
            for word in (r'\bai_\w+', r'\bresearch\.\w', r'\banthropic\b', r'\bopenai\b', r'\bclaude\b', r'medgemma',
                         r'unsloth', r'lm.?studio'):
                self.assertIsNone(re.search(word, text, re.I), f'{word} in {name}')

    def test_packages(self):
        names = [re.split(r'[<>=~!\[; ]', line)[0].lower() for line in read('requirements.txt').splitlines()
                 if line.strip() and not line.startswith('#')]
        self.assertEqual(sorted(names), ['numpy', 'pydicom', 'pylibjpeg', 'pylibjpeg-libjpeg', 'pylibjpeg-openjpeg',
                                         'pyqt6'])


# The program as main() starts it, up to where it would wait for the user.  In a
# process of its own: what is imported and connected to is known for all of it.
VIEWER = '''
import os, sys
asked = []
def hook(event, args):
    if event in ('socket.connect', 'socket.getaddrinfo', 'socket.gethostbyname', 'socket.sendto', 'socket.bind'):
        at = args[1] if event in ('socket.connect', 'socket.sendto', 'socket.bind') else args[0]
        host = at[0] if isinstance(at, tuple) else None         # (a path: within this computer)
        if host not in (None, '127.0.0.1', '::1', 'localhost'):
            asked.append((event, host))
sys.addaudithook(hook)
broken, data, tests = sys.argv[1:]
sys.path[:0] = [broken, os.path.dirname(tests), tests]
import dicom_viewer as dv
from unittest import mock
from PyQt6.QtWidgets import QApplication, QDockWidget
from qt_cleanup import close_viewer
from qt_wait import pump, pump_until, at_once
def use(app):
    [win] = [w for w in app.topLevelWidgets() if isinstance(w, dv.DicomViewer)]
    page = win.library_page
    with at_once(page):
        page.add_folders([data])
        pump_until(lambda: not page.scanner.busy())
        pump(0.1)
        page.table.selectRow(0)
        page.open_selected()
        pump(0.1)
    dv._ensure_pool_warm()
    print('IMAGES', len(win._session.images()))
    print('MENUS', [a.text() for a in win.menuBar().actions()])
    print('LAST', [a.text() for a in win._all_tb_actions][-1])
    print('ADDED', win._extensions, win.findChildren(QDockWidget), win.windowTitle().endswith(dv.APP_VERSION))
    print('MODULES', sorted(m for m in sys.modules if m.split('.')[0] in (
        'research', 'ai_panel', 'anthropic', 'openai', 'httpx', 'requests', 'torch') or m == 'PyQt6.QtNetwork'))
    print('IN', win.extend('research'), win.extend('ai_panel'))     # and if somebody wants them, though they are broken
    pump(0.05)
    print('SAID', win.statusBar().currentMessage())
    close_viewer(win)
    print('ASKED', asked)
    return 0
dv.LocaleManager.instance()._lang = 'en'
del sys.argv[1:]
with mock.patch.object(QApplication, 'exec', use):
    dv.main()
'''


class ViewerTests(unittest.TestCase):
    def test_without_research_modules_and_without_a_network(self):
        try:
            import PyQt6.QtWidgets                                           # noqa: F401
        except ImportError:
            self.skipTest("PyQt6 is not installed")
        from make_dicom import write_study
        tmp = tempfile.mkdtemp(prefix='hvedi-')
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        broken, data = os.path.join(tmp, 'broken'), os.path.join(tmp, 'data')
        os.makedirs(os.path.join(broken, 'research'))
        for name in (os.path.join('research', '__init__.py'), 'ai_panel.py'):
            with open(os.path.join(broken, name), 'w', encoding='utf-8') as f:
                f.write("print('LOADED', __name__)\nraise RuntimeError('broken')\n")
        write_study(data, series=((1, 'Axial', 3),))
        env = {**os.environ, 'QT_QPA_PLATFORM': 'offscreen', 'PYTHONIOENCODING': 'utf-8',
               'LOCALAPPDATA': os.path.join(tmp, 'local'), 'APPDATA': os.path.join(tmp, 'roaming')}
        done = subprocess.run([sys.executable, '-c', VIEWER, broken, data, os.path.join(ROOT, 'tests')], env=env,
                              cwd=tmp, capture_output=True, encoding='utf-8', timeout=120)
        self.assertEqual(done.returncode, 0, done.stderr[-3000:])
        said = [line for line in done.stdout.splitlines() if re.match(r'[A-Z]+ ', line)]
        self.assertEqual(said, [
            'IMAGES 3', "MENUS ['File', 'Edit', 'View', 'Image', 'Annotation', 'Help']", 'LAST CLR All Ann',
            'ADDED {} [] True', 'MODULES []', 'LOADED research', 'LOADED ai_panel', 'IN False False',
            'SAID There was an error in ai_panel. The rest of the viewer works as before.', 'ASKED []'])


class BuildTests(unittest.TestCase):
    """HwangViewer.spec, with stand-ins for PyInstaller."""

    def build(self, folder=ROOT, **env):
        """-> {'Analysis': its arguments, 'EXE': ..., 'COLLECT': ...}"""
        got = {}

        def part(name):
            def call(*_args, **kwargs):
                got[name] = kwargs
                return type(name, (), dict(pure=[], zipped_data=[], scripts=[], binaries=[], zipfiles=[], datas=[]))()
            return call
        saved = {k: os.environ.pop(k, None) for k in ('HWANG_BUILD_MODE', 'HWANG_EDITION')}
        os.environ.update(env)
        self.spec = {'SPECPATH': folder, **{k: part(k) for k in ('Analysis', 'PYZ', 'EXE', 'COLLECT')}}
        try:
            # (The version information is made with PyInstaller itself, on Windows only.)
            source = read('HwangViewer.spec').replace("sys.platform == 'win32'", 'False')
            exec(compile(source, 'HwangViewer.spec', 'exec'), self.spec)
        finally:
            for k, v in saved.items():
                os.environ.pop(k, None)
                if v is not None:
                    os.environ[k] = v
        return got

    def test_the_clinical_edition(self):
        for env in {}, {'HWANG_EDITION': 'clinical'}, {'HWANG_EDITION': ''}:
            got = self.build(**env)
            self.assertEqual((got['EXE']['name'], 'COLLECT' in got), ('HwangViewer', False))
            self.assertFalse([m for m in got['Analysis']['hiddenimports'] if m.startswith('research')])
            self.assertLessEqual({'research', 'anthropic', 'torch', 'onnxruntime'}, set(got['Analysis']['excludes']))
        self.assertEqual(self.build(HWANG_BUILD_MODE='onedir')['COLLECT']['name'], 'HwangViewer')
        with self.assertRaisesRegex(SystemExit, 'reserch'):                  # not the other one by mistake
            self.build(HWANG_EDITION='reserch')

    def test_what_films_are_played_with(self):
        """It is packed as hv_video looks for it, and a build without it is none."""
        import hv_video
        self.build()
        tmp = tempfile.mkdtemp(prefix='hvspec-')
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        names = [f'{name}-63.dll' for name in hv_video._LIBRARIES]
        for name in names[:-1] + ['Qt6Core.dll']:
            with open(os.path.join(tmp, name), 'wb') as f:
                f.write(name.encode())
        with self.assertRaisesRegex(SystemExit, 'swscale'):
            self.spec['_video_parts'](tmp)
        with open(os.path.join(tmp, names[-1]), 'wb') as f:
            f.write(names[-1].encode())
        path = self.spec['_packed'](self.spec['_video_parts'](tmp), os.path.join(tmp, hv_video.PACKED))
        with mock.patch.object(sys, '_MEIPASS', tmp, create=True):
            folder = hv_video._folder()
            self.assertEqual(sorted(os.listdir(folder)), sorted(names))
            for name in hv_video._LIBRARIES:
                self.assertEqual(hv_video._file_of(folder, name), os.path.join(folder, f'{name}-63.dll'))
            os.remove(path)
            self.assertEqual(hv_video._folder(), folder)            # a folder build has them like this

    def test_the_research_edition(self):
        tmp = tempfile.mkdtemp(prefix='hvspec-')
        self.addCleanup(shutil.rmtree, tmp, ignore_errors=True)
        shutil.copy(os.path.join(ROOT, 'dicom_viewer.py'), tmp)
        with self.assertRaisesRegex(SystemExit, 'research'):
            self.build(tmp, HWANG_EDITION='research')
        for name in ('__init__.py', 'panel.py', 'notes.txt', 'reader/__init__.py', 'reader/run.py', 'data/x.py'):
            path = os.path.join(tmp, 'research', *name.split('/'))
            os.makedirs(os.path.dirname(path), exist_ok=True)
            open(path, 'w').close()
        got = self.build(tmp, HWANG_EDITION='Research', HWANG_BUILD_MODE='onedir')
        self.assertEqual((got['EXE']['name'], got['COLLECT']['name']), ('HwangViewer-Research',) * 2)
        self.assertEqual([m for m in got['Analysis']['hiddenimports'] if m.startswith('research')],
                         ['research', 'research.panel', 'research.reader', 'research.reader.run'])
        self.assertIn('torch', got['Analysis']['excludes'])
        self.assertFalse({'research', 'anthropic'} & set(got['Analysis']['excludes']))


if __name__ == '__main__':
    unittest.main()
