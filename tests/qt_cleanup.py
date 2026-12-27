"""Finish work owned by a Qt test before its temporary directory goes away."""

import threading
import time
from contextlib import ExitStack


def _join(threads):
    end = time.monotonic() + 5
    for thread in threads:
        thread.join(max(0, end - time.monotonic()))
        if thread.is_alive():
            raise AssertionError(f'{thread.name} still running at teardown')


def stop_timer(timer):
    timer.cancel()
    _join([timer])


def close_review(dialog):
    from PyQt6 import sip
    if sip.isdeleted(dialog):
        return
    if not dialog._over:
        dialog.done(0)                       # stops playback and cancels reads
    _join(dialog._threads._threads)
    _delete(dialog)


def _delete(widget):
    from PyQt6 import sip
    from PyQt6.QtCore import QCoreApplication, QEvent

    if widget.isVisible():
        widget.close()
    widget.deleteLater()
    # processEvents in a loop does not deliver DeferredDelete. Only dispatch
    # this object's deletion, not arbitrary events for the next test.
    QCoreApplication.sendPostedEvents(widget, QEvent.Type.DeferredDelete)
    if not sip.isdeleted(widget):
        raise AssertionError('Qt widget not destroyed')


def _finish_page(page):
    # stop() can release the scanner's current thread before its finally
    # closes SQLite, and a previous scan may still be winding down.
    names = {'library-scan', 'collection-copy', 'lib-sync', 'lib-thumb-trim', 'lib-read-again'}
    _join(t for t in threading.enumerate() if t.name in names)
    _join(page._thumb_pool._threads)
    for timer in (page._select_timer, page._fit_timer, page._memo_timer,
                  page._fields_timer, page._sync_timer):
        if timer.isActive():
            raise AssertionError('LibraryPage timer still active after shutdown')


def close_page(page, *, shared=False):
    from PyQt6 import sip
    if sip.isdeleted(page):                    # replaced by an earlier index
        return
    with ExitStack() as cleanup:
        if not shared:
            cleanup.callback(page.library().close)
        cleanup.callback(_delete, page)
        cleanup.callback(_finish_page, page)
        page.shutdown()


def _finish_pools(dv):
    _join(t for t in threading.enumerate() if t.name == 'pool-warmup')
    pool, prefetch = dv._POOL, dv._PREFETCH_POOL
    manager = pool._executor_manager_thread if pool is not None else None
    dv._shutdown_pools()
    dv._PREFETCH_POOL = None
    if manager is not None:
        _join([manager])
    if prefetch is not None:
        _join(prefetch._threads)


def close_viewer(win):
    import dicom_viewer as dv

    page = win.library_page
    with ExitStack() as cleanup:
        if page is not None:
            cleanup.callback(page.library().close)
        cleanup.callback(_delete, win)
        cleanup.callback(_finish_pools, dv)
        if page is not None:
            cleanup.callback(_finish_page, page)
        cleanup.callback(win._shutdown_library)
        win._pool_idle_timer.stop()
        for panel in win.findChildren(dv.DicomPanel):
            panel.player.stop()
            panel._reset_pixel_cache()
