"""Let the window work in a test, for as long as it has something to do.

A test used to give the window a fixed time ("0.2 s will do").  Most of that
was spent on doing nothing, and on a busy PC it was not always enough.  pump()
still has that time as its limit, but returns as soon as nothing can happen any
more: no thread or worker is at work, and no timer goes off within that time."""

import os
import sys
import threading
import time
import weakref
from concurrent.futures import Future, ProcessPoolExecutor, ThreadPoolExecutor
from contextlib import contextmanager

try:
    from PyQt6.QtCore import QAbstractEventDispatcher, QObject
    from PyQt6.QtWidgets import QApplication
except ImportError:                          # the tests that need it are skipped
    pass

# Qt's offscreen platform finds no fonts on Windows unless it is told where they are.
# Every letter is then a wide box, and titles are cut that fit in the real window.
if sys.platform == 'win32' and os.environ.get('QT_QPA_PLATFORM', '').startswith('offscreen'):
    os.environ.setdefault('QT_QPA_FONTDIR', os.path.join(os.environ.get('WINDIR', r'C:\Windows'), 'Fonts'))

ROUNDS = 4                                   # of events with nothing at work: one can lead to the next

# Reads and jobs that were handed to a pool.  done() is true a moment before the
# window is told (_invoke_callbacks), so what counts is that this is over.  A
# Future() that a test makes itself is not among them: it ends when the test says so.
_under_way, _lock = weakref.WeakSet(), threading.Lock()


def _tell(self, _real=Future._invoke_callbacks):
    try:
        _real(self)
    finally:
        with _lock:
            self.window_was_told = True
            _under_way.discard(self)


def _counted(submit):
    def counted(*args, **kwargs):
        future = submit(*args, **kwargs)
        with _lock:
            if not hasattr(future, 'window_was_told'):
                _under_way.add(future)
        return future
    return counted


Future._invoke_callbacks = _tell
for _pool in ThreadPoolExecutor, ProcessPoolExecutor:
    _pool.submit = _counted(_pool.submit)


def _only_waits(thread):
    """The threads that are always there, whether they have work or not.  What
    they do is in _under_way.  Any other thread has something to do."""
    target = getattr(thread, '_target', None)
    return (thread is threading.main_thread() or isinstance(thread, threading._DummyThread)
            or type(thread).__name__ == '_ExecutorManagerThread'
            or getattr(target, '__module__', '') in ('concurrent.futures.thread', 'multiprocessing.queues'))


def _at_work(seconds):
    """Whether anything can still happen within this time."""
    if not all(map(_only_waits, threading.enumerate())):
        return True
    with _lock:
        if len(_under_way):
            return True
    # Qt's own timers as well: a button that stays pressed for a moment, singleShot().
    clock = QAbstractEventDispatcher.instance()
    return any(clock.remainingTime(timer.timerId) <= seconds * 1000
               for top in (clock, *QApplication.topLevelWidgets()) for one in (top, *top.findChildren(QObject))
               for timer in clock.registeredTimers(one))


def pump(seconds):
    """Handle events until there is nothing to do, and for at most this long.
    So it also shows that something does not happen within that time."""
    app, end = QApplication.instance(), time.monotonic() + seconds
    # A real window system answers when it likes: there, always the whole time.
    alone = app.platformName() == 'offscreen'
    rounds = calm = 0
    while calm < ROUNDS:
        app.processEvents()
        rounds += 1
        left = end - time.monotonic()
        if left <= 0 and rounds >= ROUNDS:   # on a slow PC, one can take all of the time
            return
        if alone and not _at_work(left):
            calm += 1
        else:
            calm = 0
            time.sleep(0.002)


def pump_until(done, seconds=20):
    """Handle events until done(); the test fails if that takes too long."""
    app, end = QApplication.instance(), time.monotonic() + seconds
    while not done():
        if time.monotonic() > end:
            raise AssertionError(f'still not so after {seconds} s')
        app.processEvents()
        time.sleep(0.001)


@contextmanager
def at_once(page):
    """While a test gets ready: the page shows what is selected without waiting
    for more arrow keys (70 ms).  What a test is about has the viewer's own times.
    page: None in a viewer without a library."""
    if page is None:
        yield
        return
    timer = page._select_timer
    usual = timer.interval()
    timer.setInterval(0)
    try:
        yield
    finally:
        timer.setInterval(usual)


def show_now(page):
    """After a study or a view was selected: until the page shows it."""
    with at_once(page):
        pump(0.15)


def until_idle(page, rest=0.2):
    """Until the library page has scanned and copied what it was asked to, and
    has shown it.  A copy that is finished starts a scan."""
    pump(0.05)
    for _ in range(2):
        pump_until(lambda: not (page.scanner.busy() or page.copier.busy()), 30)
        pump(rest)


class Waits:
    """The same as methods, for test cases; wait() is for self.page."""
    pump, pump_until = staticmethod(pump), staticmethod(pump_until)

    def wait(self):
        until_idle(self.page)
