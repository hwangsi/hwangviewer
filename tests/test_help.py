"""Tests for the help window: complete in every language, true to the program, and at the
page that belongs to what is on the screen (the real main window).  Needs PyQt6; no display.

    python -m unittest discover -s tests
"""

import os
import re
import shutil
import sys
import tempfile
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    from PyQt6.QtCore import Qt
    from PyQt6.QtGui import QAction
    from PyQt6.QtWidgets import QApplication
    import dicom_viewer as dv
    import hv_help
    HAVE_QT = True
except ImportError:
    HAVE_QT = False

from qt_cleanup import close_viewer                 # noqa: E402
from qt_wait import Waits                           # noqa: E402


@unittest.skipUnless(HAVE_QT, "PyQt6 is not installed")
class HelpTests(Waits, unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app = QApplication.instance() or QApplication(sys.argv[:1])

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix='hvhelp-')
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        for patch in (mock.patch.dict(os.environ, {'LOCALAPPDATA': os.path.join(self.tmp, 'local'),
                                                   'APPDATA': os.path.join(self.tmp, 'roaming')}),
                      mock.patch.object(dv, '_program_dir', lambda: Path(self.tmp, 'program')),
                      mock.patch.object(dv.LocaleManager.instance(), '_lang', 'ko')):
            patch.start()
            self.addCleanup(patch.stop)

    def window(self):
        win = dv.DicomViewer()
        self.addCleanup(close_viewer, win)
        win.showNormal()
        win.resize(1400, 900)
        self.pump(0.05)
        return win

    def rows(self):
        for page, columns in hv_help._CONTENT.items():
            for column in columns:
                for title, rows in column:
                    yield page, title, ''
                    for key, text in rows:
                        yield page, key, text

    def test_every_line_is_there_in_every_language(self):
        self.assertEqual(sorted(hv_help.LANGS), sorted(dv._TRANSLATIONS))
        for _page, key, text in self.rows():
            for said in (key, text):
                if not isinstance(said, str):
                    self.assertEqual(len(said), len(hv_help.LANGS), said)
                    self.assertTrue(all(isinstance(t, str) and t.strip() for t in said), said)
                    # The same buttons are named in all of them.
                    self.assertEqual(len({tuple(sorted(re.findall(r'{(\w+)}', t))) for t in said}), 1, said)
        for at, lang in enumerate(hv_help.LANGS):
            def tr(key, words=dv._TRANSLATIONS[lang]):
                return words[key]                       # KeyError: a button that there is not
            for page in hv_help.PAGES:
                html = hv_help.page_html(page, lang, tr)
                self.assertNotIn('{', html)
                self.assertEqual(html.count('<td'), html.count('</td>'))
            if lang == 'en':
                self.assertIsNone(re.search('[가-힣ぁ-んァ-ヶ一-龥]', html))

    def test_the_keys_are_those_of_the_program(self):
        """Each shortcut of the main window is in the help, and the help names no other."""
        win = self.window()
        real = {key.toString() for a in win.findChildren(QAction) for key in a.shortcuts()} - {''}
        said = ' '.join(key if isinstance(key, str) else key[1] for page, key, _t in self.rows())
        named = {'.', ','} if '. / ,' in said else set()
        for part in re.split(r' / |, | → ', said.replace('Ctrl+1 / 2 / 3', 'Ctrl+1 / Ctrl+2 / Ctrl+3')
                             .replace('1 … 7', ' / '.join('1234567'))):
            for word in part.split():
                if re.fullmatch(r'(Ctrl\+|Shift\+|Alt\+)*([A-Z0-9]|F\d+|Tab|Space|Esc)', word):
                    named.add(word)
        named -= {'A'}
        of_lists = {'Ctrl+F', 'Ctrl+A'}                 # keys of the library's page, not of the window
        aliases = {'F1', 'Ctrl+PgDown', 'Ctrl+PgUp', 'Ctrl+Shift+Backtab'}
        self.assertEqual(named - of_lists - real, set())
        self.assertEqual(real - named - aliases, set())

    def test_it_opens_at_the_page_on_the_screen_and_follows(self):
        win = self.window()
        win._show_library(True)
        self.assertIn('도움말', win._help_btn.text())
        win._help_btn.click()
        window = win._help
        self.assertIn('진단에 쓰지 마세요', window.notice.text())
        self.assertTrue(window.isVisible())
        self.assertFalse(window.isModal())
        self.assertEqual(window.page(), 'library')
        self.assertIn('+ 폴더 추가…', window.tabs.currentWidget().toPlainText())
        win._show_library(False)                        # a click on the tab of a study
        self.assertEqual(window.page(), 'viewer')
        self.assertIn('Shift+K', window.tabs.currentWidget().toPlainText())
        window.tabs.setCurrentIndex(1)                  # the reader's own choice stays
        self.pump(0.02)
        self.assertEqual(window.page(), 'library')
        window.close()
        next(a for a in win._help_menu.actions() if a.shortcut().toString() == 'F1').trigger()
        self.assertIs(win._help, window)
        self.assertEqual((window.page(), window.isVisible()), ('viewer', True))
        win._show_library(True)
        self.assertEqual(window.page(), 'library')

    def test_language_and_width(self):
        win = self.window()
        win._show_help()
        window, manager = win._help, dv.LocaleManager.instance()
        manager._lang = 'en'
        win.retranslate()
        self.assertEqual((window.windowTitle(), win._help_btn.toolTip()), ('Help', 'Help (F1)'))
        self.assertIn('Previous / next image', window.tabs.currentWidget().toPlainText())
        for wide, columns in ((700, 1), (1200, 2)):
            window.resize(wide, 800)
            self.pump(0.05)
            self.assertEqual(window._columns, columns)
            self.assertEqual(window.tabs.currentWidget().horizontalScrollBar().maximum(), 0)

    def test_the_button_does_not_take_the_keys(self):
        """The arrow keys are the panel's."""
        win = self.window()
        self.assertEqual(win._help_btn.focusPolicy(), Qt.FocusPolicy.NoFocus)
        win.resize(win.minimumSizeHint().width(), 700)
        self.pump(0.05)
        self.assertLessEqual(win._help_btn.geometry().right(), win._tab_strip.width())


if __name__ == '__main__':
    unittest.main()
