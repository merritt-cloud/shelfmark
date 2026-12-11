"""Try a newly filed request's automatic download straight away.

Without this a new request waits for the scheduler's next cycle, which can be a whole sync
interval (six hours by default). With ``AUTO_DOWNLOAD_ON_REQUEST`` on, the request routes
hand each new pending request's id to one small daemon worker, which runs the ordinary
auto-download pass limited to those ids (``hardcover_scheduler.run_for_requests``). That
pass applies every rule a scheduled one does (owner policy, blocked sources, format guard,
library check, failed releases, backoff), so nothing here decides whether to download.

The worker takes the scheduler's lock for each pass, so it never runs beside a cycle or
"Sync now" and never runs twice at once. A cycle that is already running may handle the
request itself; the pass that follows then finds it no longer pending and does nothing.
"""

from __future__ import annotations

import queue
import threading
import time
from collections.abc import Mapping
from typing import TYPE_CHECKING, Any

from shelfmark.core import hardcover_scheduler
from shelfmark.core.config import config as app_config
from shelfmark.core.logger import setup_logger
from shelfmark.core.request_validation import RequestStatus

if TYPE_CHECKING:
    from collections.abc import Iterable

logger = setup_logger(__name__)

SETTING = "AUTO_DOWNLOAD_ON_REQUEST"

# How long the worker waits for a running cycle before leaving the request to the next one.
# None is the cycle's own timeout; tests set it short.
_lock_timeout: float | None = None


class _State:
    """The queue of request ids, the worker that serves it, and a count for draining.

    ``None`` on the queue stops the worker; only ``_stop_for_tests`` puts it there.
    """

    def __init__(self) -> None:
        self.queue: queue.Queue[int | None] = queue.Queue()
        self.worker: threading.Thread | None = None
        self.start_lock = threading.Lock()
        self.idle = threading.Condition()
        self.outstanding = 0


_state = _State()


def _enabled() -> bool:
    """Both switches: this one does nothing without automatic downloads."""
    return bool(app_config.get(SETTING, False)) and bool(
        app_config.get("AUTO_DOWNLOAD_ENABLED", False)
    )


def _pending_ids(rows: Iterable[Mapping[str, Any]]) -> list[int]:
    ids: list[int] = []
    for row in rows:
        if not isinstance(row, Mapping):
            continue
        request_id = row.get("id")
        # bool is an int too, and never a request id.
        if not isinstance(request_id, int) or isinstance(request_id, bool):
            continue
        if str(row.get("status") or "").lower() == RequestStatus.PENDING:
            ids.append(request_id)
    return ids


def _ensure_worker(state: _State) -> None:
    with state.start_lock:
        if state.worker is not None and state.worker.is_alive():
            return
        state.worker = threading.Thread(
            target=_worker_loop, args=(state,), daemon=True, name="AutoDownloadOnRequest"
        )
        state.worker.start()


def notify_requests_created(rows: Iterable[Mapping[str, Any]]) -> None:
    """Queue an immediate attempt for each newly created pending request in ``rows``.

    Called by the request routes once the rows are committed. Returns at once and never
    raises: a failure here must not fail the request, which the next cycle still picks up.
    With either setting off it touches nothing, so the request path is what it was.
    """
    try:
        if not _enabled():
            return
        ids = _pending_ids(rows)
        if not ids:
            return
        state = _state
        _ensure_worker(state)
        with state.idle:
            state.outstanding += len(ids)
        for request_id in ids:
            state.queue.put(request_id)
    except Exception:
        # The request is filed either way, and the next cycle still picks it up.
        logger.exception("auto-download on request: could not queue the new request(s)")


def _take_batch(state: _State) -> list[int] | None:
    """Block for one id, then take whatever else is already waiting, so they share a pass.

    None when the worker is told to stop.
    """
    first = state.queue.get()
    if first is None:
        return None
    taken = [first]
    while True:
        try:
            item = state.queue.get_nowait()
        except queue.Empty:
            return taken
        if item is None:
            state.queue.put(None)  # stop once this batch is done
            return taken
        taken.append(item)


def _worker_loop(state: _State) -> None:
    while True:
        taken = _take_batch(state)
        if taken is None:
            return
        try:
            _attempt(frozenset(taken))
        except KeyboardInterrupt, SystemExit:
            raise
        except BaseException:
            # One bad attempt must not end the worker: later requests would never be tried.
            # BaseException too: a pass can hand back a gevent Timeout or a GreenletExit.
            logger.exception(
                "auto-download on request: attempt for %s failed",
                ", ".join(f"#{request_id}" for request_id in sorted(set(taken))),
            )
        finally:
            with state.idle:
                state.outstanding -= len(taken)
                state.idle.notify_all()


def _log(request_id: int, outcome: str) -> None:
    logger.info("auto-download on request #%s: %s", request_id, outcome)


def _attempt(request_ids: frozenset[int]) -> None:
    # Read again: turning the setting off stops attempts that were already queued.
    if not _enabled():
        for request_id in sorted(request_ids):
            _log(request_id, "setting turned off; left to the next cycle")
        return
    try:
        result = hardcover_scheduler.run_for_requests(request_ids, lock_timeout=_lock_timeout)
    except Exception:
        logger.exception("auto-download on request: pass failed")
        for request_id in sorted(request_ids):
            _log(request_id, "error")
        return
    if result is None:
        for request_id in sorted(request_ids):
            _log(request_id, "the scheduler stayed busy; left to the next cycle")
        return
    if result.get("status") != "ok":
        for request_id in sorted(request_ids):
            _log(request_id, f"not tried ({result.get('status')}); left to the next cycle")
        return
    summary = result.get("auto_download") or {}
    rows = result.get("requests") or {}
    for request_id in sorted(request_ids):
        if request_id not in rows:
            _log(request_id, "tried; outcome unknown (request could not be read back)")
            continue
        _log(request_id, _outcome(rows[request_id], summary, alone=len(request_ids) == 1))


def _no_match_passes(row: Mapping[str, Any]) -> int:
    from shelfmark.core.auto_download import BACKOFF_KEY

    book_data = row.get("book_data")
    state = book_data.get(BACKOFF_KEY) if isinstance(book_data, dict) else None
    passes = state.get("no_match_passes") if isinstance(state, dict) else None
    return passes if isinstance(passes, int) else 0


def _outcome(row: Mapping[str, Any] | None, summary: Mapping[str, Any], *, alone: bool) -> str:
    """The request's state after the pass, in plain words.

    The row read back is the truth for anything that changed it. A request still pending
    is described by the pass summary when it was the only one in the pass; in a shared
    pass the summary is a total, so only the no-match backoff the pass records on the row
    tells one request's search apart from the others.
    """
    if row is None:
        return "request no longer exists"
    from shelfmark.core.auto_download import IN_LIBRARY_NOTE

    status = str(row.get("status") or "").lower()
    delivery = str(row.get("delivery_state") or "none").lower()
    if row.get("admin_note") == IN_LIBRARY_NOTE:
        return "already in library; closed"
    if delivery not in {"none", ""}:
        # Possibly by an earlier cycle: "dispatched" says it is on its way, not who sent it.
        return f"dispatched ({delivery})"
    if status != RequestStatus.PENDING:
        return f"no longer pending ({status})"
    if alone:
        if summary.get("no_match"):
            return "no match yet"
        if summary.get("error"):
            return "error"
        if summary.get("awaiting_approval"):
            return "waiting for an admin"
        return "not eligible"
    if _no_match_passes(row) > 0:
        return "no match yet"
    if summary.get("error"):
        return "not queued (not eligible, or its search failed; see above)"
    return "not eligible"


def _drain_for_tests(timeout: float) -> bool:
    """Wait until every queued id has been handled. False if that took over ``timeout``."""
    state = _state
    deadline = time.monotonic() + timeout
    with state.idle:
        while state.outstanding > 0:
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return False
            state.idle.wait(remaining)
    return True


def _stop_for_tests(timeout: float) -> bool:
    """End the worker thread, if there is one. False if it was still alive after ``timeout``."""
    state = _state
    with state.start_lock:
        worker = state.worker
        if worker is None or not worker.is_alive():
            return True
        state.queue.put(None)
    worker.join(timeout)
    return not worker.is_alive()
