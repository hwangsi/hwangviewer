"""Where other modules connect to the viewer.

The viewer does without any and knows none by name.  One that is to add to it has
a function

    def attach(host): ...

which DicomViewer.extend(module name) calls with a Host; that is the only place
where the program calls code that it does not know.  Such a module uses Host, View
and Study and imports hv_* as it likes, but not dicom_viewer: that runs as
__main__ and would be loaded a second time.

What a module registers is gone again when it is dropped, or when attach() did not
come to its end.  Its mistakes are its own: they are logged by type and place, since
the text of an error can hold a patient's name, and the viewer carries on.

Everything here is for the GUI thread, except Host.pixels.  A point on an image is
(row, column) as in hv_marks: counted from the outer corner of the first pixel.
"""

import importlib
import os
import sys
import traceback

from PyQt6 import sip
from PyQt6.QtCore import Qt, QTimer
from PyQt6.QtGui import QAction, QActionGroup, QKeySequence
from PyQt6.QtWidgets import QDockWidget, QMenu

import hv_marks as hvm
from hv_dicom import _pixel_args, _read_pixel_array, image_key

EVENTS = (
    'opened',       # (Study): a study is on screen for the first time, or loaded again
    'closed',       # (Study): its tab was closed, or something else was loaded into it
    'shown',        # (Study, or None for the library and the empty tab): what is looked at now
    'marks',        # (): annotations or key images have changed, on whichever image
    'language',     # (code): see Host.language
    'leaving',      # (): the program ends, or the module is dropped: stop what is under way
)
# Keys that a panel or the window answers to without an action of their own.
_KEYS = frozenset(QKeySequence(k).toString() for k in (
    'Up', 'Down', 'Left', 'Right', 'PgUp', 'PgDown', 'Home', 'End', 'Return', 'Enter',
    'Esc', 'Del', 'Backspace', 'Tab', 'Shift+Tab', 'F1'))


def place_of(exc):
    """What the log says about an error: its type and where it was, not its text."""
    if isinstance(exc, SyntaxError):
        file, line = exc.filename, exc.lineno
    else:
        frames = [f for f in traceback.extract_tb(exc.__traceback__) if not f.filename.startswith('<')]
        file, line = (frames[-1].filename, frames[-1].lineno) if frames else (None, None)
    return (type(exc).__name__ + (f" {exc.name}" if isinstance(exc, ImportError) else '')
            + (f" ({os.path.basename(file)}:{line})" if file else ''))


class Study:
    """What a tab shows, from when it was loaded until it is closed or something
    else is loaded into it.  Keep it with what takes long to work out, and drop
    the result if it is not `is_open` any more."""

    def __init__(self, session):
        self._session = session
        # A path, or study:<UID>@<folder id>.  With was: in front if that was a teaching
        # collection with its diagnoses hidden, which was taken off the list since.
        self.source = session.source
        self.series = tuple(session.series_list)    # ((name, [(path, header), ...]), ...)

    @property
    def is_open(self):
        return self._session.study is self

    @property
    def title(self):
        """That of its tab: it has the patient's name in it."""
        return self._session.title

    @property
    def hides_diagnosis(self):
        """A teaching case whose diagnosis is hidden: show nothing that gives it away."""
        return self._session.grid.hiding

    @property
    def in_library(self):
        """(study UID, id of the folder or collection) if it was opened there, or None."""
        kind, _, rest = str(self.source).partition(':')
        uid, _, root = rest.rpartition('@')
        return (uid, int(root)) if kind == 'study' and uid and root.isdigit() else None

    def images(self):
        """All there is to page through: [(path, header), ...]"""
        return [image for _name, images in self.series for image in images]


class View:
    """A panel and the image in it.  Two of the same panel are equal."""

    def __init__(self, panel):
        self._panel = panel

    def __eq__(self, other):
        return isinstance(other, View) and other._panel is self._panel

    def __hash__(self):
        return hash(self._panel)

    images = property(lambda self: self._panel.series, doc="The series in it: [(path, header), ...]")
    index = property(lambda self: self._panel.idx, doc="Which of them is on screen")
    window = property(lambda self: (self._panel.wl, self._panel.ww), doc="(level, width)")
    captured = property(lambda self: self._panel._clip_bar.is_captured(),
                        doc="A picture of it is being taken, to be copied or saved")

    @property
    def image(self):
        """The (path, header) on screen, or None."""
        return self._panel.series[self._panel.idx] if self._panel.series else None

    @property
    def size(self):
        """(rows, columns) of the image on screen, or None if there is none to see."""
        pix = self._panel._raw_pix
        return (pix.height(), pix.width()) if pix is not None else None

    def to_screen(self, row, column):
        """(x, y) in the panel, or None."""
        return self._panel._image_to_screen(row, column)

    def to_image(self, x, y):
        """(row, column), or None beside the image."""
        at = self._panel._screen_to_image(x, y)
        return None if at[0] is None else at

    def go_to(self, index):
        if not sip.isdeleted(self._panel) and 0 <= index < len(self._panel.series):
            self._panel.bring(index)

    def update(self):
        """Paint it anew."""
        if not sip.isdeleted(self._panel):
            self._panel.update()


class Layers:
    """What modules draw on the images, the lowest first: above the image, below
    its text and the annotations, and like those hidden with T.

    A layer is an object with paint(view, painter) and, to be moved with the mouse,
    press(view, pos) -> whether the press was for it, move(view, pos), release(view,
    pos) and cancel(view): the image under the mouse has changed.  It is asked for a
    plain press of the left button where no annotation is, while no tool is chosen."""

    def __init__(self):
        self._all = []                      # [(host, layer)]
        self._held = None                   # (host, layer, panel, image) that has the mouse

    def __len__(self):
        return len(self._all)

    def add(self, host, layer):
        self._all.append((host, layer))

    def remove(self, layer):
        self._all = [x for x in self._all if x[1] is not layer]
        if self._held is not None and self._held[1] is layer:
            self._held = None

    def _ask(self, host, layer, what, *args):
        """Call it if it has that.  One that makes a mistake is gone: it would make
        it again with every movement."""
        call = getattr(layer, what, None)
        if call is None:
            return None
        try:
            return call(*args)
        except Exception as exc:
            self.remove(layer)
            host.failed(exc, f"layer.{what}")
            return None

    def paint(self, panel, painter):
        for host, layer in self._all:
            painter.save()
            self._ask(host, layer, 'paint', View(panel), painter)
            painter.restore()

    def press(self, panel, pos):
        self._held = None
        for host, layer in reversed(self._all):
            if self._ask(host, layer, 'press', View(panel), pos):
                self._held = (host, layer, panel, image_key(panel.series[panel.idx]))
                return True
        return False

    def holds(self, panel):
        return self._held is not None and self._held[2] is panel

    def move(self, panel, pos, pressed=True):
        """-> whether it was for one of them.  pressed: the button is still down;
        its release may have gone to a window that was opened meanwhile."""
        if not self.holds(panel):
            return False
        if not pressed:
            self.cancel(panel)
            return False
        host, layer, *_ = self._held
        self._ask(host, layer, 'move', View(panel), pos)
        return True

    def release(self, panel, pos):
        if not self.holds(panel):
            return False
        (host, layer, *_), self._held = self._held, None
        self._ask(host, layer, 'release', View(panel), pos)
        return True

    def cancel(self, panel, image=None):
        """image: the key of what is on screen now, if that is the reason."""
        if self.holds(panel) and image != self._held[3]:
            (host, layer, *_), self._held = self._held, None
            self._ask(host, layer, 'cancel', View(panel))


class Host:
    """The viewer, for one module."""

    def __init__(self, win, name):
        self.name = name                    # of the module
        self.window = win                   # to be the parent of dialogs
        self._title = name
        self._core = sys.modules[type(win).__module__]      # (it may be __main__)
        self._undo = []                     # what takes back what was registered
        self._calls = {event: [] for event in EVENTS}
        self._docks = []                    # [(dock, whether it stays with the library)]
        self._put_away = []                 # docks that were on screen when the library came
        self._bar = self._menu = self._group = None
        self.attached = False

    # ── coming and going ──────────────────────────────────────
    def attach(self):
        """-> whether the module is in"""
        self.attached = True
        try:
            importlib.import_module(self.name).attach(self)
        except (Exception, SystemExit) as exc:
            self.failed(exc, 'attach')
            self.detach()
            return False
        return True

    def detach(self):
        if not self.attached:
            return
        self.tell('leaving')
        self.attached = False
        self._calls = {event: [] for event in EVENTS}
        for step in reversed(self._undo):
            try:
                step()
            except Exception as exc:
                self.failed(exc, 'detach')
        self._undo, self._docks, self._put_away = [], [], []
        self._bar = self._menu = self._group = None

    def _ready(self):
        if not self.attached:
            raise RuntimeError(f"{self.name} has been dropped")

    def failed(self, exc, doing):
        """The module made a mistake."""
        self.log(f"{doing}: {place_of(exc)}")
        text = self._core.tr('ext_failed').format(name=self.title)
        QTimer.singleShot(0, lambda: self.say(text, 15000))         # (it may be painting now)

    def tell(self, event, *args):
        for call in list(self._calls[event]):
            try:
                call(*args)
            except Exception as exc:
                self.failed(exc, event)

    def on(self, event, call):
        """Have it called when something happens: see EVENTS.  What is open or on
        screen already is not told again: see studies and study."""
        self._ready()
        self._calls[event].append(call)

    # ── the window ────────────────────────────────────────────
    @property
    def title(self):
        """What the user knows the module by: the name of its menu."""
        return self._title

    @title.setter
    def title(self, text):
        self._title = text
        if self._menu is not None:
            self._menu.setTitle(text)

    def add_action(self, text, run, shortcut='', checkable=False, icon=None, always=False):
        """A button at the end of the toolbar and an entry in the module's menu -> its
        QAction.  run(checked)  always: also while the library is on screen."""
        self._ready()
        win = self.window
        keys = QKeySequence(shortcut).toString()
        if keys and (keys in _KEYS or any(keys == k.toString() for a in win.findChildren(QAction)
                                          for k in a.shortcuts())):
            raise ValueError(f"the shortcut {keys} is taken")      # Qt would answer to neither
        if self._menu is None:
            self._menu = QMenu(self._title, win)
            win.menuBar().insertMenu(win._help_menu.menuAction(), self._menu)
            self._bar = [QAction(win)]
            self._bar[0].setSeparator(True)
            win._all_tb_actions.append(self._bar[0])
            # Of a group that is off, no action is on; what the module itself has
            # switched off stays off when it is on again.
            self._group = QActionGroup(win)
            self._group.setExclusionPolicy(QActionGroup.ExclusionPolicy.None_)
            self._group.setEnabled(not win.shows_library())
            self._undo.append(self._drop_actions)
        action = QAction(text, win)
        if icon is not None:
            action.setIcon(icon)
        action.setCheckable(checkable)
        if keys:
            action.setShortcut(QKeySequence(shortcut))
        action.triggered.connect(lambda checked=False: self._run(run, checked))
        if not always:
            self._group.addAction(action)
        self._menu.addAction(action)
        self._bar.append(action)
        win._all_tb_actions.append(action)
        was = [text]

        def changed():
            if action.text() != was[0]:                     # another width
                was[0] = action.text()
                win.toolbar_changed()
        action.changed.connect(changed)
        win.toolbar_changed()
        return action

    @property
    def actions(self):
        """Those in the toolbar."""
        return self._bar or []

    def _run(self, run, *args):
        try:
            run(*args)
        except Exception as exc:
            self.failed(exc, 'action')

    def _drop_actions(self):
        win = self.window
        win._all_tb_actions = [a for a in win._all_tb_actions if a not in self._bar]
        win.toolbar_changed()
        win.menuBar().removeAction(self._menu.menuAction())
        for thing in (*self._bar, self._group, self._menu):
            thing.setParent(None)
            thing.deleteLater()

    def add_dock(self, title, widget, shown=True, always=False):
        """A panel on the right -> its QDockWidget; toggleViewAction() of that is an
        action to show and hide it.  always: also while the library is on screen."""
        self._ready()
        win = self.window
        dock = QDockWidget(title, win)
        dock.setObjectName(f"{self.name}-{len(self._docks) + 1}")
        dock.setWidget(widget)
        win.addDockWidget(Qt.DockWidgetArea.RightDockWidgetArea, dock)
        dock.setVisible(shown)
        self._docks.append((dock, always))

        def undo():
            win.removeDockWidget(dock)
            dock.setParent(None)
            dock.deleteLater()
        self._undo.append(undo)
        if win.shows_library():
            self.library_shown(True)
        return dock

    def library_shown(self, on):
        """The window: the library has come, or the viewer is back."""
        if self._group is not None:
            self._group.setEnabled(not on)
        if on:
            for dock, always in self._docks:
                if not always and not dock.isHidden():
                    self._put_away.append(dock)
                    dock.hide()
        else:
            back, self._put_away = self._put_away, []
            for dock in back:
                dock.show()

    def set_note(self, text):
        """Something that is to be seen all the time, in the title of the window."""
        self._ready()
        if self.name not in self.window._notes:
            self._undo.append(lambda: self.window.set_note(self.name, ''))
        self.window.set_note(self.name, text)

    def say(self, text, ms=6000):
        """In the status bar."""
        if not sip.isdeleted(self.window):
            self.window.statusBar().showMessage(text, ms)

    # ── what is open ──────────────────────────────────────────
    @property
    def studies(self):
        return [s.study for s in self.window._sessions if s.study is not None]

    @property
    def study(self):
        """The one on screen, or None."""
        return None if self.window.shows_library() else self.window._session.study

    @property
    def views(self):
        """The panels of the current tab."""
        return [View(p) for p in self.window.viewer_grid.panels]

    @property
    def view(self):
        """The active one."""
        panel = self.window.viewer_grid.active_panel
        return View(panel) if panel is not None else None

    @staticmethod
    def pixels(image):
        """The pixels of a (path, header) as they are measured, from any thread:
        float32 (rows, columns), or uint8 (rows, columns, 3) in colour, or None."""
        return _read_pixel_array(*_pixel_args(image))

    def show_image(self, image):
        """Bring an image of an open study on screen -> the View it is in, or None."""
        panel = self.window.show_image(image)
        return View(panel) if panel is not None else None

    def add_layer(self, layer):
        """Something to draw on the images: see Layers."""
        self._ready()
        self.window.layers.add(self, layer)

        def undo():
            self.window.layers.remove(layer)
            self.window.viewer_grid.update()
        self._undo.append(undo)
        self.window.viewer_grid.update()

    # ── annotations (hv_marks) ────────────────────────────────
    def marks(self, image):
        """What is on an image, key images too: [mark, ...].  Not to be changed."""
        marks = self.window.marks
        return marks.on(marks.key(image))

    def new_mark(self, image, kind, points=(), pixels=None, **rest):
        """A mark on an image, measured like one that is drawn, for put_marks -> it,
        or None: no pixel is inside, or the file cannot be read.  ValueError if it
        is not one.  pixels: of the image, if they are at hand.  rest: `text` of a
        text, `window` of a key image, and what the module wants to know again later;
        that stays with the mark in the library and in a collection, but does not go
        to a de-identified one."""
        if kind not in hvm.KINDS or not hvm.fits(kind, points):
            raise ValueError(f"not a mark: {kind} with {len(points)} points")
        mark = self.window.marks.draw(
            kind, image, points, (lambda: self.pixels(image)) if pixels is None else lambda: pixels, **rest)
        if mark is not None and hvm.clean(mark) != mark:
            raise ValueError(f"not a mark: {kind}")
        return mark

    def put_marks(self, marks):
        """Keep new or changed ones, as one step for Ctrl+Z.  A change is a copy of
        the mark with changed=hv_marks.stamp(mark)."""
        self.window.marks.put(marks)

    def delete_marks(self, marks):
        self.window.marks.put([hvm.deleted(m) for m in marks])

    # ── the library ───────────────────────────────────────────
    @property
    def library(self):
        """The hv_library.Library in use, or None.  Ask each time: it can become
        another one.  A thread that used it has to call its close()."""
        page = self.window.library_page
        return page.library() if page is not None else None

    def add_study_action(self, text, run, wanted=lambda root: True):
        """An entry in the menu of the selected studies and in that of a folder or
        collection -> its QAction, or None: there is no library.

        run(study UIDs, root): they are certain to be the patient's whose they are said
        to be.  root: that of the folder or collection the list shows, a dict with 'id',
        'path', 'name', 'kind' (folder, collection, anonymized) and 'purpose', or None
        for another view.  wanted(root) -> whether the entry is to be there."""
        return self._add_to_page('study_actions', text, lambda *args: self._run(run, *args),
                                 lambda root: self._wanted(wanted, root))

    def _wanted(self, wanted, root):
        try:
            return bool(wanted(root))
        except Exception as exc:
            self.failed(exc, 'wanted')
            return False

    def add_export_step(self, text, run, checked=False):
        """A box to tick in the export dialog -> its QAction, which knows whether it
        is, or None: there is no library.

        run(kind, folder, plans, is_cancelled) is called on a thread of the library,
        once everything is written; hv_export says what the first three are.  If it
        fails, the user is told together with the result."""
        action = self._add_to_page('export_steps', text, run, lambda exc: self.log(
            f"export step: {place_of(exc)}"))
        if action is not None:
            action.setCheckable(True)
            action.setChecked(checked)
        return action

    def _add_to_page(self, where, text, *how):
        """-> a QAction that stands for it, or None: there is no library."""
        self._ready()
        page = self.window.library_page
        if page is None:
            return None
        action = QAction(text, self.window)
        getattr(page, where).append((action, *how))

        def undo():
            setattr(page, where, [x for x in getattr(page, where) if x[0] is not action])
            action.setParent(None)
            action.deleteLater()
        self._undo.append(undo)
        return action

    # ── the rest ──────────────────────────────────────────────
    @property
    def language(self):
        """ko, en, es, ja or zh"""
        return self._core.LocaleManager.instance().lang()

    @property
    def version(self):
        return self._core.APP_VERSION

    @property
    def data_dir(self):
        """The folder for what the module keeps: that of the settings and the log."""
        return self._core._app_data_dir()

    def setting(self, key, default=None):
        """One of the module's own, kept with those of the viewer."""
        own = self._core._read_settings().get('modules', {}).get(self.name, {})
        return own.get(key, default)

    def set_setting(self, key, value):
        """value: what JSON has"""
        data = self._core._read_settings()
        data.setdefault('modules', {}).setdefault(self.name, {})[key] = value
        self._core._write_settings(data)

    def log(self, text):
        """A line in viewer.log: no names, IDs, dates or paths of patients."""
        self._core._log(f"[{self.name}] {text}")
