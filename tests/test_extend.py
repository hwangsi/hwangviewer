"""Where other modules connect to the viewer (hv_extend), with one that is made for
this: fake_extension.  The real main window.  Needs PyQt6; no display.

    python -m unittest discover -s tests
"""

import json
import os
import sys
import threading
import types
import unittest
from pathlib import Path
from unittest import mock

os.environ.setdefault('QT_QPA_PLATFORM', 'offscreen')
sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))

try:
    from PyQt6.QtCore import QItemSelectionModel, Qt
    from PyQt6.QtGui import QAction, QColor
    from PyQt6.QtTest import QTest
    from PyQt6.QtWidgets import QDockWidget, QMenu
    import dicom_viewer as dv
    import fake_extension
    import hv_extend
    import hv_library_ui as ui
    HAVE_QT = True
except ImportError:
    HAVE_QT = False
import numpy as np                                                  # noqa: E402

import hv_export as hve                                             # noqa: E402
import hv_marks as hvm                                              # noqa: E402
from make_dicom import write_study, write_us                        # noqa: E402
from qt_wait import at_once                                         # noqa: E402
from test_annotations import Case                                   # noqa: E402

NAME = 'fake_extension'


@unittest.skipUnless(HAVE_QT, "PyQt6 is not installed")
class Added(Case):
    def setUp(self):
        super().setUp()
        patch = mock.patch.object(dv, '_SETTINGS_PATH', Path(self.tmp, 'settings.json'))
        patch.start()
        self.addCleanup(patch.stop)
        self.addCleanup(self.win.drop_extensions)

    def add(self):
        self.assertTrue(self.win.extend(NAME))
        self.pump(0.05)
        return fake_extension.added

    def module(self, attach, name='fake_other'):
        """A module that does only this."""
        module = types.ModuleType(name)
        module.attach = attach
        patch = mock.patch.dict(sys.modules, {name: module})
        patch.start()
        self.addCleanup(patch.stop)
        return name

    def look(self):
        """All that a module can change in the window."""
        self.pump(0.05)
        win = self.win
        return {'menus': [a.text() for a in win.menuBar().actions()],
                'buttons': [a.text() for a in win._all_tb_actions],
                'seen': [a.text() for tb in win._dynamic_toolbars for a in tb.actions()],
                'actions': len(win.findChildren(QAction)),
                'docks': [d.windowTitle() for d in win.findChildren(QDockWidget)],
                'layers': len(win.layers._all), 'title': win.windowTitle(),
                'page': (len(win.library_page.study_actions), len(win.library_page.export_steps))}

    def log(self):
        path = Path(self.tmp, 'roaming', 'HwangViewer', 'viewer.log')
        return path.read_text(encoding='utf-8') if path.exists() else ''

    def library_with(self, *folders):
        with at_once(self.win.library_page):
            self.win.library_page.add_folders([os.path.join(self.data, f) for f in folders])
            self.pump_until(lambda: not self.win.library_page.scanner.busy())
            self.pump(0.1)
        return self.win.library_page

    def pixel(self, picture, at, down=0):
        """The colour of a picture of a panel at a point of the panel."""
        r = picture.devicePixelRatio()
        return picture.pixelColor(round(at.x() * r), round((at.y() + down) * r))


class Window(Added):
    def test_all_of_it_comes_and_goes(self):
        before = self.look()
        self.assertEqual((before['docks'], before['layers'], before['page']), ([], 0, (0, 0)))
        panel = self.open()[0]
        added = self.add()
        added.box(panel.series[0], [10, 10, 20, 20])
        self.assertTrue(self.win.extend(NAME))                       # once is enough
        self.assertIs(fake_extension.added, added)
        now = self.look()
        self.assertEqual(now['menus'], [*before['menus'][:-1], 'Fake', 'Help'])
        self.assertEqual(now['buttons'][len(before['buttons']):], ['', 'Fake run', 'Fake on'])
        self.assertEqual(now['docks'], ['Fake panel'])
        self.assertEqual((now['layers'], now['page']), (1, (1, 1)))
        self.assertEqual(now['title'], before['title'] + ' · FOR TESTS')
        for tb in self.win._dynamic_toolbars:                        # none is squeezed out
            for a in tb.actions():
                button = tb.widgetForAction(a)
                self.assertTrue(a.isSeparator() or button.isVisible() and tb.rect().contains(button.geometry()),
                                a.text())
        self.win.drop_extension(NAME)
        self.assertEqual(added.told[-1], ('leaving',))
        after = self.look()
        before['buttons'] = [t for t in after['buttons']]            # (the label of the page is another)
        before['seen'], before['actions'] = after['seen'], before['actions']
        self.assertEqual(after, before)
        self.assertNotIn('Fake run', after['buttons'] + after['seen'])
        self.assertEqual(len(after['buttons']), len(now['buttons']) - 3)
        self.win._tell('marks')
        self.assertEqual(added.told[-1], ('leaving',))               # it is told nothing any more
        for call in (lambda: added.host.add_layer(None), lambda: added.host.add_action('x', print),
                     lambda: added.host.add_dock('x', None), lambda: added.host.on('marks', print)):
            self.assertRaises(RuntimeError, call)
        self.add()                                                   # and once more
        again = self.look()
        self.assertEqual((again['menus'], again['docks'], again['page']), (now['menus'], now['docks'], now['page']))

    def test_actions(self):
        added, win = self.add(), self.win
        self.open()
        self.key(Qt.Key.Key_F9)
        added.switch.trigger()
        added.switch.trigger()
        self.assertEqual([t for t in added.told if t[0] in ('run', 'on')], [('run', False), ('on', True), ('on', False)])
        # The library: letters and keys are its own, but for what is always there.
        tags = next(a for a in win.findChildren(QAction) if a.shortcut().toString() == 'T')
        self.assertTrue(tags.isEnabled() and added.button.isEnabled())
        win._show_library(True)
        self.assertEqual((tags.isEnabled(), added.button.isEnabled(), added.switch.isEnabled()), (False, False, True))
        added.button.setEnabled(False)                               # its own reasons
        win._show_library(False)
        self.assertEqual((tags.isEnabled(), added.button.isEnabled()), (True, False))
        added.button.setEnabled(True)
        self.assertTrue(added.button.isEnabled())
        added.button.setEnabled(False)
        win._show_library(True)
        added.button.setEnabled(True)                                # not yet: with the viewer
        self.assertFalse(added.button.isEnabled())
        late = added.host.add_action('Late', print)
        self.assertFalse(late.isEnabled())
        win._show_library(False)
        self.assertTrue(added.button.isEnabled() and late.isEnabled())
        self.pump(0.05)
        # A longer text needs a wider button.
        added.button.setText('Fake run, now with a much longer name')
        self.pump(0.05)
        i = win._all_tb_actions.index(added.button)
        button = next(filter(None, (tb.widgetForAction(added.button) for tb in win._dynamic_toolbars)))
        self.assertGreaterEqual(win._tb_widths[i], button.sizeHint().width())
        for taken in ('T', 'Ctrl+S', 'F9', 'Left', 'Del', 'PgUp'):   # or neither would do anything
            with self.assertRaisesRegex(ValueError, 'taken'):
                added.host.add_action('x', print, taken)
        added.host.add_action('x', print, 'Ctrl+Alt+Y')
        win._show_library(True)                                      # a module that comes there
        here = []
        self.assertTrue(win.extend(self.module(lambda host: here.extend(
            host.add_action(str(always), print, always=always) for always in (False, True)))))
        self.assertEqual([a.isEnabled() for a in here], [False, True])

    def test_docks(self):
        added, win = self.add(), self.win
        self.open()
        more = [added.host.add_dock(name, ui.QLabel(name), shown=shown, always=always)
                for name, shown, always in (('closed', False, False), ('always', True, True))]
        docks = (added.dock, *more)

        def seen():
            self.pump(0.05)
            return [d.isVisible() for d in docks]
        self.assertEqual(win.dockWidgetArea(added.dock), Qt.DockWidgetArea.RightDockWidgetArea)
        self.assertEqual(len({d.objectName() for d in docks}), 3)
        self.assertEqual(seen(), [True, False, True])
        for _again in range(2):
            win._show_library(True)
            self.assertEqual(seen(), [False, False, True])
            win._show_library(False)
            self.assertEqual(seen(), [True, False, True])
        added.dock.close()
        win._show_library(True)
        win._show_library(False)
        self.assertEqual(seen(), [False, False, True])
        added.dock.toggleViewAction().trigger()
        self.assertEqual(seen(), [True, False, True])
        win._show_library(True)
        late = added.host.add_dock('late', ui.QLabel('late'))
        self.pump(0.05)
        self.assertFalse(late.isVisible())
        win._show_library(False)
        self.pump(0.05)
        self.assertTrue(late.isVisible())

    def test_settings_note_and_the_rest(self):
        host = self.add().host
        self.assertIsNone(host.setting('server'))
        self.assertEqual(host.setting('n', 3), 3)
        with mock.patch.object(dv.LocaleManager.instance(), '_lang', 'en'):
            dv.LocaleManager.instance().set_lang('ja')
            self.assertEqual(host.language, 'ja')
        self.assertIn(('language', 'ja'), fake_extension.added.told)
        host.set_setting('server', {'port': 1234})
        host.set_setting('n', 5)
        self.assertEqual((host.setting('server'), host.setting('n')), ({'port': 1234}, 5))
        self.assertEqual(json.loads(Path(self.tmp, 'settings.json').read_text(encoding='utf-8')),
                         {'language': 'ja', 'modules': {NAME: {'server': {'port': 1234}, 'n': 5}}})
        host.set_note('')
        self.assertNotIn('FOR TESTS', self.win.windowTitle())
        self.assertEqual(host.version, dv.APP_VERSION)
        self.assertEqual(host.data_dir, Path(self.tmp, 'roaming', 'HwangViewer'))
        self.assertIs(host.library, self.library)
        host.say('here')
        self.assertEqual(self.said(), 'here')


class Layers(Added):
    def colours(self, view_or_pix):
        """How many points of a panel or a picture have the colour of the box."""
        pix = view_or_pix if hasattr(view_or_pix, 'toImage') else view_or_pix.grab()
        image = pix.toImage()
        step = round(4 * image.devicePixelRatio())
        return sum(image.pixelColor(x, y) == fake_extension.COLOUR
                   for x in range(0, image.width(), step) for y in range(0, image.height(), step))

    def test_painted(self):
        panel = self.open()[0]
        added = self.add()
        self.assertEqual(self.colours(panel), 0)
        added.box(panel.series[panel.idx], [10, 10, 30, 30])
        n = self.colours(panel)
        self.assertGreater(n, 100)
        (x, y), (x2, y2) = panel._image_to_screen(10, 10), panel._image_to_screen(40, 40)
        self.assertAlmostEqual(n, (x2 - x) * (y2 - y) / 16, delta=n / 8)
        # below the annotations and the text, and not with its pen
        self.tool('measure')
        self.drag(panel, (25, 5), (25, 30), (25, 50))
        self.tool('none')
        at, picture = self.at(panel, 25, 15), panel.grab().toImage()
        self.assertIn(QColor(255, 210, 0), [self.pixel(picture, at, d) for d in (-1, 0, 1)])
        # in a picture that is copied, like the annotations
        self.assertGreater(self.colours(self.win.viewer_grid.grab_active()), 100)
        # T: without the text, then without what is drawn, too
        self.win._toggle_tags()
        self.assertGreater(self.colours(panel), 100)
        self.win._toggle_tags()
        self.assertEqual(self.colours(panel), 0)
        self.win._toggle_tags()
        self.assertGreater(self.colours(panel), 100)
        panel.show_frame(panel.idx - 1)                              # only on its image
        self.assertEqual(self.colours(panel), 0)
        panel.show_frame(panel.idx + 1)
        added.host.window.layers.remove(added.layer)
        self.assertEqual(self.colours(panel), 0)

    def test_whether_a_picture_is_taken(self):
        self.open()
        seen = []
        layer = types.SimpleNamespace(paint=lambda view, painter: seen.append(view.captured))
        self.add().host.add_layer(layer)
        self.pump(0.05)
        self.win.viewer_grid.grab_active()
        self.pump(0.05)
        self.assertEqual((seen[0], True in seen, seen[-1]), (False, True, False))

    def test_not_on_a_case_whose_diagnosis_is_hidden(self):
        """What a model has found is an answer, too.  Nor when somebody draws on it, until T."""
        panel, grid = self.open()[0], self.win.viewer_grid
        seen, asked = [], []
        self.add().host.add_layer(types.SimpleNamespace(
            paint=lambda view, painter: seen.append(1), press=lambda *_: asked.append(1)))

        def shown():
            seen.clear()
            asked.clear()
            panel.grab()
            self.mouse('Click', panel, 50, 50)
            return bool(seen), bool(asked)
        self.assertEqual(shown(), (True, True))
        grid.hide_diagnosis(True)
        self.assertEqual(shown(), (False, False))
        self.tool('measure')
        self.tool('none')
        self.assertTrue(panel.show_annotations)
        self.assertEqual(shown(), (False, False))
        self.win._toggle_tags()
        self.assertEqual(shown(), (True, True))

    def test_a_painter_that_is_not_left_as_it_was(self):
        panel = self.open()[0]
        host = self.add().host

        def paint(_view, painter):
            painter.translate(5000, 0)
            painter.setOpacity(0)
        host.add_layer(types.SimpleNamespace(paint=paint))
        fake_extension.added.box(panel.series[panel.idx], [10, 10, 30, 30])
        self.assertGreater(self.colours(panel), 100)

    def test_the_mouse(self):
        panel, other = self.open()
        added = self.add()
        added.box(panel.series[panel.idx], [10, 10, 20, 20])
        before = panel.idx
        self.drag(panel, (20, 20), (25, 24), (30, 28))
        self.near([added.layer.box], [(20, 18, 20, 20)])
        self.assertEqual((added.mouse, panel.idx), (['press', 'release'], before))
        self.assertIs(self.win.viewer_grid.active_panel, panel)
        self.drag(panel, (50, 5), (49, 5), (47, 5))                  # beside it: other images, as ever
        self.assertEqual((added.mouse, panel._drawing), (['press', 'release'], None))
        self.assertNotEqual(panel.idx, before)
        panel.show_frame(before)
        # not while a tool is chosen, with Shift or Ctrl, on an annotation, in the panning mode, or hidden
        self.tool('roi')
        self.drag(panel, (22, 20), (25, 24), (34, 30))
        self.tool('none')
        self.assertEqual(len(panel.annotations()), 1)
        self.drag(panel, (28, 25), (30, 25), (32, 25))               # the ROI, which is above the box
        self.assertNotEqual(panel.annotations()[0]['points'], [[22, 20], [34, 30]])
        self.win._undo_annotation()
        self.win._undo_annotation()
        self.win._toggle_pan_mode()
        self.drag(panel, (25, 25), (25, 26))
        self.win._toggle_pan_mode()
        panel.show_annotations = False
        self.drag(panel, (25, 25), (25, 26))
        panel.show_annotations = True
        for key in Qt.KeyboardModifier.ShiftModifier, Qt.KeyboardModifier.ControlModifier:
            QTest.mouseClick(panel, Qt.MouseButton.LeftButton, key, self.at(panel, 25, 25))
        self.assertEqual(added.mouse, ['press', 'release'])
        # in the other panel it is not there; its image can be brought there
        self.win.viewer_grid._activate(other)
        self.drag(panel, (25, 25), (25, 30))
        self.assertEqual(added.mouse, ['press', 'release'] * 2)
        self.assertIs(self.win.viewer_grid.active_panel, panel)

    def test_quickly_twice(self):
        """A second press soon after the first is a double click for Qt."""
        panel = self.open()[0]
        added = self.add()
        added.box(panel.series[panel.idx], [10, 10, 20, 20])
        mode = self.win.viewer_grid._mode
        self.mouse('DClick', panel, 20, 20)
        self.assertEqual((added.mouse, self.win.viewer_grid._mode), (['press', 'release'] * 2, mode))
        self.mouse('DClick', panel, 50, 50)
        self.assertNotEqual(self.win.viewer_grid._mode, mode)
        # an annotation above the box is what was meant
        panel = self.win.viewer_grid.active_panel
        self.tool('roi')
        self.drag(panel, (12, 12), (20, 20), (28, 28))
        self.tool('none')
        self.mouse('DClick', panel, 20, 20)
        self.assertEqual(added.mouse, ['press', 'release'] * 2)

    def test_the_uppermost_is_asked_first(self):
        panel = self.open()[0]
        host, asked = self.add().host, []
        for name, takes in ('lowest', True), ('middle', True), ('upper', False):
            host.add_layer(types.SimpleNamespace(press=lambda *_, n=name, t=takes: asked.append(n) or t,
                                                 release=lambda *_, n=name: asked.append(n)))
        self.drag(panel, (20, 20), (22, 22))
        self.assertEqual(asked, ['upper', 'middle', 'middle'])

    def test_a_panel_below_another(self):
        """Moved over each other (P), an image can be seen through the empty part
        of the panel above it, which is the one that gets the press."""
        panel, other = self.open()
        added = self.add()
        added.box(panel.series[panel.idx], [10, 10, 20, 20])
        above = other.mapTo(self.win, other.rect().center())
        other.setGeometry(panel.geometry())
        other.raise_()
        other._raw_pix = other._disp_pix = None                      # all of it is empty
        self.assertIs(self.win.childAt(panel.mapTo(self.win, self.at(panel, 20, 20))), other, above)
        self.drag(panel, (20, 20), (25, 24), (30, 28))
        self.near([added.layer.box], [(20, 18, 20, 20)])
        self.assertEqual((added.mouse, dv.QWidget.mouseGrabber()), (['press', 'release'], None))
        with mock.patch.object(dv.QApplication, 'mouseButtons', lambda: Qt.MouseButton.NoButton):
            self.mouse('Press', panel, 30, 28)                       # let go while the layer asked something
        self.assertIsNone(dv.QWidget.mouseGrabber())

    def test_another_image_comes_under_the_mouse(self):
        panel = self.open()[0]
        added = self.add()
        added.box(panel.series[panel.idx], [10, 10, 20, 20])
        self.mouse('Press', panel, 20, 20)
        self.mouse('Move', panel, 22, 22)
        panel._render()                                              # the same one, painted anew
        self.assertEqual(added.mouse, ['press'])
        panel._navigate_slice(1)
        self.assertEqual((added.mouse, added.layer.box), (['press', 'cancel'], [10, 10, 20, 20]))
        before = panel.idx
        self.mouse('Move', panel, 40, 40)
        self.mouse('Release', panel, 45, 40)
        self.assertEqual((added.mouse, panel.idx), (['press', 'cancel'], before))
        self.assertIsNone(self.win.layers._held)

    def test_one_that_asks_something_when_it_is_pressed(self):
        """Its dialog gets the release: the mouse is not to stay with the layer."""
        panel, seen = self.open()[0], []
        layer = types.SimpleNamespace(press=lambda *_: True, move=lambda *_: seen.append('move'),
                                      cancel=lambda *_: seen.append('cancel'))
        self.add().host.add_layer(layer)
        self.win.layers.press(panel, self.at(panel, 20, 20))
        self.mouse('Move', panel, 30, 30)                            # with no button down
        self.mouse('Move', panel, 32, 30)
        self.assertEqual((seen, self.win.layers._held), (['cancel'], None))

    def test_a_clip_stops(self):
        write_us(os.path.join(self.data, 'us', 'clip.dcm'), frames=12)
        panel = self.open('us')[0]
        added = self.add()
        added.box(panel.series[0], [0, 0, 60, 60])
        panel.player.start()
        with mock.patch.object(fake_extension.Box, '_here', lambda *_: True):
            self.drag(panel, (20, 20), (22, 22))
        self.assertEqual((panel.player.on, added.mouse[0]), (False, 'press'))
        panel.player.start()
        added.host.view.go_to(5)                                     # so it stays there
        self.assertEqual((panel.player.on, panel.idx), (False, 5))


class Studies(Added):
    def test_what_is_on_screen(self):
        panels = self.open()
        host = self.add().host
        self.assertEqual([len(host.views), host.view == host.views[0], host.view == host.views[1]], [2, True, False])
        view, panel = host.view, panels[0]
        self.assertEqual(len({view, host.view, *host.views}), 2)
        self.assertEqual((view.images, view.index, view.image), (panel.series, panel.idx, panel.series[panel.idx]))
        self.assertEqual((view.window, view.size, view.captured), ((panel.wl, panel.ww), (64, 64), False))
        self.near([view.to_image(*view.to_screen(12.5, 40.25))], [(12.5, 40.25)])
        self.assertIsNone(view.to_image(-5, -5))
        view.go_to(0)
        self.assertEqual((panel.idx, view.index), (0, 0))
        view.go_to(99)                                               # there is none
        self.assertEqual(panel.idx, 0)
        got = []
        t = threading.Thread(target=lambda: got.append(host.pixels(view.image)))
        t.start()
        t.join(10)
        np.testing.assert_array_equal(got[0], panel._get_pixel(0))
        study = host.study
        self.assertEqual([study], host.studies)
        self.assertEqual(([name for name, _images in study.series], len(study.images())),
                         ([label for label, _pairs in self.win._series_list], 7))
        self.assertTrue(study.is_open and not study.hides_diagnosis and study.in_library is None)
        self.assertIn('HONG', study.title)
        self.win._change_layout('1x1')                               # its panel is gone
        self.pump(0.05)
        view.update()
        view.go_to(1)

    def test_told_what_opens_and_closes(self):
        write_study(os.path.join(self.data, 'b'), series=((1, 'Axial', 2),), patient_name='KIM')
        added, host = self.add(), fake_extension.added.host
        self.assertEqual((host.studies, host.study), ([], None))
        self.open('a')
        a = host.study
        self.assertEqual(added.told, [('opened', a), ('shown', a)])
        self.open('b')
        b = host.study
        self.assertEqual(added.told[2:], [('opened', b), ('shown', b)])
        self.assertIsNot(a, b)
        added.told.clear()
        self.win._tabs.setCurrentIndex(self.win._tab_index(self.win._sessions[0]))
        self.win._show_library(True)
        self.assertIsNone(host.study)
        self.win._show_library(True)                                 # it is on screen already
        self.win._show_library(False)
        self.assertEqual(added.told, [('shown', a), ('shown', None), ('shown', a)])
        added.told.clear()
        self.open('b')                                               # goes to its tab
        self.assertEqual((added.told, host.studies), ([('shown', b)], [a, b]))
        added.told.clear()
        write_study(os.path.join(self.data, 'b', 'more'), series=((3, 'Late', 1),), patient_name='KIM')
        name, meanwhile = self.win._name_session, []
        with mock.patch.object(self.win, '_name_session', lambda session: (meanwhile.append(b.is_open), name(session))):
            self.open('b')                                           # there is more of it now
        self.assertEqual(meanwhile, [False])
        new = host.study
        self.assertEqual(added.told, [('closed', b), ('opened', new), ('shown', new)])
        self.assertEqual((a.is_open, b.is_open, new.is_open), (True, False, True))
        added.told.clear()
        self.win._close_session(self.win._sessions[0])               # one behind
        self.assertEqual((added.told, a.is_open), ([('closed', a)], False))
        self.win._close_session(self.win._session)
        self.assertEqual(added.told[1:], [('closed', new), ('shown', None)])
        self.assertEqual(host.studies, [])

    def test_not_told_before_all_is_there(self):
        seen = []

        def attach(host):
            host.on('opened', lambda study: seen.append(
                (study.is_open, self.win._loading, len(host.view.images), len(study.images()))))
            host.on('shown', lambda study: seen.append(study is not None))
        self.assertTrue(self.win.extend(self.module(attach)))
        self.open()
        self.assertEqual(seen, [(True, False, 4, 7), True])
        with mock.patch.object(dv.QMessageBox, 'warning'):           # nothing is opened, nothing is told
            os.mkdir(os.path.join(self.data, 'empty'))
            self.assertFalse(self.win._load_path(os.path.join(self.data, 'empty')))
        self.assertEqual(len(seen), 2)

    def test_a_result_that_comes_late(self):
        """The use of Study.is_open: the tab was closed, or shows something else."""
        self.open()
        study = self.add().host.study
        self.win._close_session(self.win._session)
        self.assertFalse(study.is_open)
        self.open()                                                  # the same files, but opened anew
        self.assertFalse(study.is_open)

    def test_bring_an_image_on_screen(self):
        write_study(os.path.join(self.data, 'b'), series=((1, 'Axial', 2),), patient_name='KIM')
        self.open('a')
        first = self.win._session
        host = self.add().host
        (_n1, axial), (_n2, late) = host.study.series
        view = host.show_image(late[2])
        self.assertEqual((view, view.index), (host.views[1], 2))     # it is there already
        self.assertEqual(host.view, view)
        self.win._change_layout('1x1')
        view = host.show_image(axial[1])
        self.assertEqual(view.image, axial[1])
        view = host.show_image(late[0])
        self.assertEqual((len(host.views), view.image), (1, late[0]))
        self.win._change_layout('1x2')                               # the same series in both
        for panel in self.win.viewer_grid.panels:
            panel.load_series(axial)
        for i in 1, 0:
            self.win.viewer_grid._activate(self.win.viewer_grid.panels[i])
            self.assertEqual(host.show_image(axial[2]), host.views[i])
        self.open('b')
        self.win._show_library(True)
        view = host.show_image(axial[3])                             # in the tab behind
        self.assertEqual((view.image, self.win._session, self.win.shows_library()), (axial[3], first, False))
        self.win._close_session(first)
        self.assertIsNone(host.show_image(axial[3]))

    def test_an_image_of_another_b_value(self):
        self.dwi()
        panel = self.open('dwi')[0]
        host = self.add().host
        for wanted, kept in ((1000, 1000), (0, None)):               # the choice stays while it can
            panel._on_bvalue_selected(1000)
            image = next(x for x, b in zip(panel.series, panel.dwi_info['slice_bval']) if b == wanted)
            host.show_image(image)
            self.assertEqual((host.view.image, panel._active_bval_filter), (image, kept))

    def test_opened_in_the_library(self):
        page = self.library_with('a')
        host = self.add().host
        with at_once(page):
            page.table.selectRow(0)
            page.open_selected()
            self.pump(0.1)
        rid = self.library.roots()[0]['id']
        self.assertEqual(host.study.in_library, (self.uid, rid))


class Marks(Added):
    def test_like_one_that_is_drawn(self):
        self.library_with('a')
        panel = self.open()[0]
        added, host = self.add(), fake_extension.added.host
        self.tool('roi')
        self.drag(panel, (20, 12), (30, 30), (44, 36))
        self.tool('none')
        drawn, = host.marks(host.view.image)
        added.told.clear()
        mark = host.new_mark(host.view.image, 'roi', drawn['points'], by='somebody')
        self.assertEqual((mark['value'], mark['by'], mark['study']), (drawn['value'], 'somebody', self.uid))
        self.assertEqual(len(host.marks(host.view.image)), 1)        # not yet
        length = host.new_mark(host.view.image, 'measure', [(1, 1), (4, 5)])
        host.put_marks([mark, length])
        self.assertEqual(added.told, [('marks',)])
        self.assertEqual(len(panel.annotations()), 3)
        self.assertEqual([m['id'] for m in self.library.marks_of(self.uid)], [drawn['id'], mark['id'], length['id']])
        self.assertEqual(self.library.marks_of(self.uid)[1]['by'], 'somebody')
        self.key(Qt.Key.Key_Z, Qt.KeyboardModifier.ControlModifier)  # both, in one step
        self.assertEqual([m['id'] for m in panel.annotations()], [drawn['id']])
        host.put_marks([mark])
        moved = {**mark, 'points': [[1, 1], [9, 9]], 'changed': hvm.stamp(mark)}
        host.put_marks([moved])
        self.assertEqual(host.marks(host.view.image)[-1]['points'], [[1, 1], [9, 9]])
        host.delete_marks([moved])
        self.assertEqual([m['id'] for m in host.marks(host.view.image)], [drawn['id']])

    def test_on_an_image_that_no_panel_shows(self):
        self.open()
        host = self.add().host
        image = host.study.series[1][1][2]
        mark = host.new_mark(image, 'polygon', [(10, 10), (10, 30), (30, 30)])
        given = host.new_mark(image, 'polygon', [(10, 10), (10, 30), (30, 30)], pixels=np.full((64, 64), 7.0))
        self.assertEqual((given['value']['mean'], given['value']['area']), (7.0, mark['value']['area']))
        self.assertAlmostEqual(mark['value']['mean'], float(np.mean(host.pixels(image)[mask(mark)])), places=3)
        host.put_marks([mark])
        self.assertEqual(host.marks(image), [mark])
        self.assertIsNone(host.new_mark(image, 'roi', [(-20, -20), (-10, -10)]))         # nothing is inside
        key = host.new_mark(image, 'key', window=[40, 400])
        host.put_marks([key])
        self.assertEqual(self.win._session.sidebar.key_btn.isVisibleTo(self.win._session.sidebar), True)
        for kind, points, rest in (('roi', [(1, 1)], {}), ('measure', [(1, 1), (2, 2), (3, 3)], {}),
                                   ('box', [(1, 1), (2, 2)], {}), ('text', [(1, 1)], {}),
                                   ('polygon', [(1, 1), (2, 2), (3, float('nan'))], {}), ('key', [], {'window': [1, 0]})):
            with self.assertRaises(ValueError, msg=kind):
                host.new_mark(image, kind, points, **rest)


def mask(mark):
    r, c, m = hvm.inside(mark['type'], mark['points'], (64, 64))
    out = np.zeros((64, 64), bool)
    out[r:r + m.shape[0], c:c + m.shape[1]] = m
    return out


class InTheLibrary(Added):
    def setUp(self):
        super().setUp()
        self.other, _ = write_study(os.path.join(self.data, 'b'), series=((1, 'Axial', 2),), patient_name='KIM',
                                    patient_id='2')
        self.page = self.library_with('a', 'b')
        self.a, self.b = (r['id'] for r in self.library.roots())
        self.win._show_library(True)
        self.page._show_view(('quick', 'all'))

    def choose(self, text, where=None):
        """Take an entry of the menu of the selected studies or of an entry of the
        tree -> the texts in that menu."""
        page, texts = self.page, []

        def pick(menu, *_a):
            texts.extend(a.text() for a in menu.actions())
            return next((a for a in menu.actions() if a.text() == text), None)
        with mock.patch.object(QMenu, 'exec', pick), at_once(page):
            if where is None:
                page._study_menu(page.table.visualRect(page.table.currentIndex()).center())
            else:
                items = page.tree.findItems('', Qt.MatchFlag.MatchContains | Qt.MatchFlag.MatchRecursive)
                item = next(i for i in items if i.data(0, Qt.ItemDataRole.UserRole) == where)
                page._source_menu(page.tree.visualItemRect(item).center())
            self.pump(0.1)
        return texts

    def studies(self):
        return [t for t in fake_extension.added.told if t[0] == 'studies']

    def test_an_entry_for_studies(self):
        page = self.page
        page.table.selectAll()
        self.assertNotIn('Fake studies', self.choose(''))
        added = self.add()
        with mock.patch.object(page, '_certain', wraps=page._certain) as certain:
            self.assertEqual(self.choose('Fake studies')[-1], 'Fake studies')
        (_what, uids, root), = self.studies()
        self.assertEqual((sorted(uids), root), (sorted([self.uid, self.other]), None))
        self.assertEqual(sorted(certain.call_args.args[0]), sorted(uids))
        added.told.clear()
        self.choose('Fake studies', ('root', self.b))
        self.assertEqual(self.studies(), [('studies', [self.other], 'b')])
        added.told.clear()
        with mock.patch.object(page, '_certain', lambda *_a, **_k: False):       # to be read first
            self.choose('Fake studies')
            self.choose('Fake studies', ('root', self.b))
        self.assertEqual(self.studies(), [])
        # What was typed just before is in the library by then.
        with at_once(page):
            page.table.selectRow(0)
            self.pump(0.05)
        seen = []
        page.memo.setPlainText('typed')
        added.host.add_study_action('Look', lambda uids, _root: seen.append(
            [s['comment'] for s in self.library.studies() if s['study_uid'] in uids]))
        self.choose('Look')
        self.assertEqual(seen, [['typed']])
        # Not for what cannot be reached.
        os.rename(os.path.join(self.data, 'b'), os.path.join(self.data, 'away'))
        self.library.refresh_online()
        with at_once(page):
            page.reload()
            self.pump(0.1)
        self.assertNotIn('Look', self.choose('', ('root', self.b)))
        os.rename(os.path.join(self.data, 'away'), os.path.join(self.data, 'b'))
        # Not in the menu of a collection: that is what the module said.
        rid, _problem = page.new_collection('HCC', os.path.join(self.tmp, 'home'), None)
        with at_once(page):
            page.add_to_collection([self.uid], rid, self.a)
            self.pump_until(lambda: not page.copier.busy() and not page.scanner.busy())
            self.pump(0.1)
        self.assertNotIn('Fake studies', self.choose('', ('root', rid)))
        self.assertIn('Fake studies', self.choose('', ('root', self.a)))
        self.win.drop_extension(NAME)
        self.assertNotIn('Fake studies', self.choose('', ('root', self.a)))

    def export(self, tick=None, kind=hve.NIFTI):
        """-> (texts of the boxes, whether they were ticked, what the user is told)"""
        page, out, told = self.page, os.path.join(self.tmp, 'out'), []
        os.makedirs(out, exist_ok=True)
        self.library.set_setting('export_home', out)
        self.library.set_setting('export_kind', kind)
        boxes = []

        def run(dlg):
            boxes.extend((box.text(), box.isChecked()) for box, _step in dlg.steps)
            for box, _step in dlg.steps:
                if tick is not None:
                    box.setChecked(tick)
            dlg.show()
            self.app.processEvents()
            dlg.ok.click()
        with mock.patch.object(ui._ExportDialog, 'exec', run), mock.patch.object(
                page, '_tell', lambda text, *_a: told.append(text)):
            page.export_studies_dialog([self.uid])
            self.pump_until(lambda: not page.copier.busy())
            self.pump(0.1)
        return boxes, told

    def test_a_step_of_an_export(self):
        self.assertEqual(self.export()[0], [])
        added, seen = self.add(), []

        def step(kind, folder, _plans, _is_cancelled):
            seen.append((threading.current_thread() is threading.main_thread(), 'series.csv' in os.listdir(folder)))

        def fails(*_a):
            raise ValueError('HONG^GILDONG')
        after = added.host.add_export_step('After', step, checked=True)
        self.assertEqual(self.export(), ([('Fake step', False), ('After', True)], mock.ANY))
        self.assertEqual((added.exported, seen), ([], [(False, True)]))     # only what is ticked, once all is there
        added.step.setText('More')                                          # as for another language
        self.export(True)
        (kind, folder, uids, cancelled), = added.exported
        self.assertEqual((kind, os.path.dirname(folder), uids, cancelled),
                         (hve.NIFTI, os.path.join(self.tmp, 'out'), [self.uid], False))
        self.assertEqual(self.export(kind=hve.DICOM)[0], [('More', True), ('After', True)])     # as it was left
        self.assertEqual([x[0] for x in added.exported], [hve.NIFTI, hve.DICOM])
        for res in {'new': 3, 'cancelled': True}, {'new': 0}:               # stopped, or nothing to go on with
            with mock.patch.object(hve, 'export', lambda kind, folder, *_a, res=res: {
                    **hve.hvc.new_result(), 'kind': kind, 'folder': folder, 'skipped': [], 'left': [], **res}):
                self.export()
        self.assertEqual(len(added.exported), 2)
        # One that fails keeps neither the others from their work nor the user in the dark.
        after.setChecked(False)
        added.host.add_export_step('Wrong', fails, checked=True)
        _boxes, (told,) = self.export()
        self.assertEqual(len(added.exported), 3)
        self.assertRegex(told, r'추가 단계는 마치지 못했습니다: Wrong$')
        self.assertNotIn('HONG', told + self.log())
        self.assertRegex(self.log(), r'\[fake_extension\] export step: ValueError \(test_extend\.py:\d+\)')


class Mistakes(Added):
    def wrong(self, attach, title=''):
        """A module whose attach() does this is not in, and leaves nothing."""
        before = self.look()
        name = attach if isinstance(attach, str) else self.module(attach)
        self.assertFalse(self.win.extend(name))
        self.pump(0.05)
        self.assertEqual(self.said(), f'{title or name}에서 오류가 났습니다. 뷰어의 다른 기능은 그대로 쓸 수 있습니다.')
        self.assertEqual((self.win._extensions, self.look()), ({}, before))

    def test_modules_that_do_not_work(self):
        self.wrong('there_is_no_such_module')
        folder = Path(self.tmp, 'modules')
        folder.mkdir()
        for name, text in (('fake_syntax', 'def attach(host:\n'), ('fake_empty', ''), ('fake_exit', 'import sys; sys.exit(3)')):
            (folder / f'{name}.py').write_text(text, encoding='utf-8')
        with mock.patch.object(sys, 'path', [str(folder), *sys.path]):
            for name in 'fake_syntax', 'fake_empty', 'fake_exit':
                self.wrong(name)

        def halfway(host):
            fake_extension.Added(host).box(('x', {}), [1, 1, 1, 1])
            raise KeyError('HONG^GILDONG 12345678')
        self.wrong(halfway, 'Fake')
        self.assertRegex(self.log(), r'\[fake_other\] attach: KeyError \(test_extend\.py:\d+\)')
        self.assertNotIn('HONG', self.log())
        self.open()                                                  # and all works
        self.assertEqual(len(self.win.viewer_grid.panels), 2)
        self.assertTrue(self.win.extend(NAME))

    def test_a_layer_that_fails(self):
        panel = self.open()[0]
        host = self.add().host
        for what in 'paint', 'press', 'move', 'release':
            seen = []

            def fail(*_a):
                seen.append(1)
                raise ZeroDivisionError('HONG^GILDONG')
            layer = types.SimpleNamespace(**{**{'press': lambda *_: True}, what: fail})
            good = types.SimpleNamespace(paint=lambda _view, painter: painter.fillRect(0, 0, 999, 999, QColor(1, 2, 3)))
            host.add_layer(layer)
            host.add_layer(good)
            self.win.statusBar().clearMessage()
            self.pump(0.05)
            self.drag(panel, (20, 20), (25, 25), (30, 30))
            self.pump(0.05)
            self.assertEqual(len(seen), 1, what)                     # not again with every movement
            self.assertEqual(self.said(), 'Fake에서 오류가 났습니다. 뷰어의 다른 기능은 그대로 쓸 수 있습니다.')
            self.assertEqual([x for _host, x in self.win.layers._all], [good])
            self.assertEqual(self.pixel(panel.grab().toImage(), self.at(panel, 32, 32)), QColor(1, 2, 3))
            self.win.layers.remove(good)
        self.assertNotIn('HONG', self.log())

    def test_what_is_called_fails(self):
        def attach(host):
            def fail(*_a):
                raise OSError('HONG^GILDONG')
            for event in hv_extend.EVENTS:
                host.on(event, fail)
                host.on(event, lambda *_a, event=event: seen.append(event))
            actions.append(host.add_action('x', fail))
            host.add_study_action('y', fail, fail)
        seen, actions = [], []
        self.library_with('a')
        added = self.add()                                           # the other module carries on
        self.assertTrue(self.win.extend(self.module(attach)))
        self.open()
        self.assertEqual((seen, [t[0] for t in added.told]), (['opened', 'shown'], ['opened', 'shown']))
        actions[0].trigger()
        self.win._show_library(True)
        with mock.patch.object(QMenu, 'exec', lambda menu, *_a: self.assertNotIn('y', [a.text() for a in menu.actions()])):
            page = self.win.library_page
            page.table.selectionModel().setCurrentIndex(page.proxy.index(0, 0),
                                                        QItemSelectionModel.SelectionFlag.ClearAndSelect)
            page._study_menu(page.table.rect().center())
        self.win.drop_extensions()
        self.assertEqual(seen[-1], 'leaving')
        for where in 'opened', 'shown', 'action', 'wanted', 'leaving':
            self.assertIn(f'[fake_other] {where}: OSError (test_extend.py:', self.log())
        self.assertNotIn('HONG', self.log())


if __name__ == '__main__':
    unittest.main()
