"""Tests for trying a new request's automatic download as soon as it is filed."""

from __future__ import annotations

import threading
from typing import Any

import pytest

from shelfmark.core import hardcover_scheduler as scheduler
from shelfmark.core import request_auto_download as on_request
from tests.core.fakes import FakeConfig, capture_log

# Generous: a healthy worker finishes in milliseconds, and nothing here waits this long
# unless a test is about to fail.
_WAIT = 5.0


class _FakeUserDB:
    def __init__(self) -> None:
        self.rows: dict[int, dict[str, Any]] = {}

    def get_request(self, request_id: int) -> dict[str, Any] | None:
        row = self.rows.get(request_id)
        return dict(row) if row is not None else None


class _Pass:
    """Stands in for ``auto_download_pending`` and records how it was called."""

    def __init__(self) -> None:
        self.calls: list[dict[str, Any]] = []
        self.called = threading.Event()
        self.release = threading.Event()
        self.release.set()
        self.raise_for: set[int] = set()
        self.exception: type[BaseException] = RuntimeError
        self.result: dict[str, int] = {"queued": 0, "no_match": 0, "skipped": 0, "error": 0}
        self.on_call: Any = None

    def __call__(self, user_db: Any, **kwargs: Any) -> dict[str, int]:
        self.calls.append(
            {
                "user_db": user_db,
                "kwargs": kwargs,
                "thread": threading.get_ident(),
                "cycle_remaining": scheduler.cycle_remaining(),
                "cycle_expired": scheduler.cycle_expired(),
            }
        )
        self.called.set()
        assert self.release.wait(_WAIT)
        if self.on_call is not None:
            self.on_call(user_db, kwargs)
        if self.raise_for & set(kwargs["only_request_ids"]):
            msg = "search exploded"
            raise self.exception(msg)
        return dict(self.result)

    @property
    def id_sets(self) -> list[frozenset[int]]:
        return [call["kwargs"]["only_request_ids"] for call in self.calls]


@pytest.fixture
def user_db() -> _FakeUserDB:
    return _FakeUserDB()


@pytest.fixture
def fake_pass(monkeypatch: pytest.MonkeyPatch) -> _Pass:
    fake = _Pass()
    monkeypatch.setattr("shelfmark.core.auto_download.auto_download_pending", fake)
    return fake


@pytest.fixture
def queue_release() -> object:
    return object()


@pytest.fixture(autouse=True)
def _isolated(monkeypatch: pytest.MonkeyPatch, user_db: _FakeUserDB, queue_release: object) -> Any:
    """A fresh queue and worker, a free scheduler lock and both settings on."""
    monkeypatch.setattr(on_request, "_state", on_request._State())
    monkeypatch.setattr(on_request, "_lock_timeout", None)
    monkeypatch.setattr(
        on_request,
        "app_config",
        FakeConfig(AUTO_DOWNLOAD_ENABLED=True, AUTO_DOWNLOAD_ON_REQUEST=True),
    )
    monkeypatch.setattr(scheduler, "_run_lock", threading.Lock())
    monkeypatch.setattr(scheduler, "app_config", FakeConfig())
    monkeypatch.setattr(scheduler, "_abandoned", [])
    monkeypatch.setattr(
        scheduler,
        "_ctx",
        {"user_db": user_db, "queue_release": queue_release, "db_path": "/data/users.db"},
    )
    yield
    # Let a worker this test started finish, then end its thread, so none outlives its test.
    on_request._drain_for_tests(_WAIT)
    assert on_request._stop_for_tests(_WAIT)


def _pending(*ids: int) -> list[dict[str, Any]]:
    return [{"id": request_id, "status": "pending"} for request_id in ids]


def _settings(monkeypatch: pytest.MonkeyPatch, **values: Any) -> None:
    monkeypatch.setattr(on_request, "app_config", FakeConfig(**values))


def _worker_threads() -> list[threading.Thread]:
    return [t for t in threading.enumerate() if t.name.startswith("AutoDownloadOnRequest")]


def test_with_the_setting_off_nothing_is_attempted_and_no_thread_starts(monkeypatch, fake_pass):
    _settings(monkeypatch, AUTO_DOWNLOAD_ENABLED=True, AUTO_DOWNLOAD_ON_REQUEST=False)
    before = len(_worker_threads())

    on_request.notify_requests_created(_pending(1))

    assert on_request._state.worker is None
    assert on_request._state.queue.empty()
    assert len(_worker_threads()) == before
    assert fake_pass.calls == []


def test_with_automatic_downloads_off_nothing_is_attempted(monkeypatch, fake_pass):
    _settings(monkeypatch, AUTO_DOWNLOAD_ENABLED=False, AUTO_DOWNLOAD_ON_REQUEST=True)

    on_request.notify_requests_created(_pending(1))

    assert on_request._state.worker is None
    assert fake_pass.calls == []


def test_a_new_request_gets_one_pass_of_its_own_on_another_thread(
    fake_pass, user_db, queue_release
):
    on_request.notify_requests_created(_pending(42))

    assert on_request._drain_for_tests(_WAIT)
    assert len(fake_pass.calls) == 1
    call = fake_pass.calls[0]
    assert call["user_db"] is user_db
    # The same context the scheduled pass is given, and nothing that widens it.
    assert call["kwargs"] == {
        "queue_release": queue_release,
        "db_path": "/data/users.db",
        "only_request_ids": frozenset({42}),
    }
    assert call["thread"] != threading.get_ident()


def test_the_pass_runs_under_the_cycle_deadline(fake_pass):
    on_request.notify_requests_created(_pending(7))

    assert on_request._drain_for_tests(_WAIT)
    assert fake_pass.calls[0]["cycle_remaining"] is not None
    assert fake_pass.calls[0]["cycle_remaining"] > 0
    assert fake_pass.calls[0]["cycle_expired"] is False


def test_requests_filed_together_share_one_pass(fake_pass):
    on_request.notify_requests_created(_pending(1, 2, 3))

    assert on_request._drain_for_tests(_WAIT)
    assert fake_pass.id_sets == [frozenset({1, 2, 3})]


def test_ids_that_arrive_while_a_pass_runs_collapse_into_the_next_one(fake_pass):
    fake_pass.release.clear()
    on_request.notify_requests_created(_pending(1))
    assert fake_pass.called.wait(_WAIT)

    on_request.notify_requests_created(_pending(2))
    on_request.notify_requests_created(_pending(3))
    on_request.notify_requests_created(_pending(2))
    fake_pass.release.set()

    assert on_request._drain_for_tests(_WAIT)
    assert fake_pass.id_sets == [frozenset({1}), frozenset({2, 3})]


def test_the_same_id_twice_is_passed_once(fake_pass):
    on_request.notify_requests_created([*_pending(5), *_pending(5)])

    assert on_request._drain_for_tests(_WAIT)
    assert fake_pass.id_sets == [frozenset({5})]


def test_the_attempt_waits_for_a_running_cycle_and_runs_once_it_ends(fake_pass):
    scheduler._run_lock.acquire()
    try:
        on_request.notify_requests_created(_pending(9))
        # Short on purpose: this only shows the pass has not started; the release below is
        # what the test waits on.
        assert not fake_pass.called.wait(0.2)
    finally:
        scheduler._run_lock.release()

    assert on_request._drain_for_tests(_WAIT)
    assert fake_pass.id_sets == [frozenset({9})]


def test_an_attempt_that_cannot_get_the_lock_is_dropped_and_the_worker_carries_on(
    monkeypatch, fake_pass
):
    info = capture_log(monkeypatch, on_request.logger, "info")
    monkeypatch.setattr(on_request, "_lock_timeout", 0.05)
    scheduler._run_lock.acquire()
    try:
        on_request.notify_requests_created(_pending(1))
        assert on_request._drain_for_tests(_WAIT)
    finally:
        scheduler._run_lock.release()

    assert fake_pass.calls == []
    assert any(
        line.startswith("auto-download on request #1: ") and "next cycle" in line for line in info
    )

    on_request.notify_requests_created(_pending(2))

    assert on_request._drain_for_tests(_WAIT)
    assert fake_pass.id_sets == [frozenset({2})]


@pytest.mark.parametrize("status", ["fulfilled", "rejected", "cancelled"])
def test_a_request_that_is_not_pending_gets_no_attempt(fake_pass, status):
    on_request.notify_requests_created([{"id": 3, "status": status}])

    assert on_request._drain_for_tests(_WAIT)
    assert on_request._state.worker is None
    assert fake_pass.calls == []


def test_a_pass_that_raises_does_not_stop_the_worker(monkeypatch, fake_pass):
    info = capture_log(monkeypatch, on_request.logger, "info")
    monkeypatch.setattr(on_request.logger, "exception", lambda *_, **__: None)
    fake_pass.raise_for = {1}

    on_request.notify_requests_created(_pending(1))
    assert on_request._drain_for_tests(_WAIT)
    on_request.notify_requests_created(_pending(2))
    assert on_request._drain_for_tests(_WAIT)

    assert fake_pass.id_sets == [frozenset({1}), frozenset({2})]
    assert "auto-download on request #1: error" in info


class _Boxed(BaseException):
    """Like gevent's Timeout or a GreenletExit the cycle thread boxed and handed back."""


def test_a_pass_that_raises_a_base_exception_does_not_stop_the_worker(monkeypatch, fake_pass):
    errors = capture_log(monkeypatch, on_request.logger, "exception")
    fake_pass.raise_for = {1}
    fake_pass.exception = _Boxed

    on_request.notify_requests_created(_pending(1))
    assert on_request._drain_for_tests(_WAIT)
    worker = on_request._state.worker
    on_request.notify_requests_created(_pending(2))
    assert on_request._drain_for_tests(_WAIT)

    assert fake_pass.id_sets == [frozenset({1}), frozenset({2})]
    assert on_request._state.worker is worker  # the same thread, not a restarted one
    assert any("#1" in line for line in errors)


def test_stopping_the_worker_for_tests_ends_its_thread(fake_pass):
    on_request.notify_requests_created(_pending(1))
    assert on_request._drain_for_tests(_WAIT)
    worker = on_request._state.worker
    assert worker is not None

    assert on_request._stop_for_tests(_WAIT)

    assert not worker.is_alive()
    assert on_request._stop_for_tests(_WAIT)  # nothing left to stop is fine too


def test_each_request_gets_one_info_line_with_its_outcome(monkeypatch, fake_pass, user_db):
    info = capture_log(monkeypatch, on_request.logger, "info")
    user_db.rows[1] = {"id": 1, "status": "pending", "delivery_state": "none", "book_data": {}}
    user_db.rows[2] = {"id": 2, "status": "pending", "delivery_state": "none", "book_data": {}}
    user_db.rows[3] = {"id": 3, "status": "pending", "delivery_state": "none", "book_data": {}}

    def _act(db: _FakeUserDB, _kwargs: dict[str, Any]) -> None:
        db.rows[1].update(status="fulfilled", delivery_state="queued")
        db.rows[2]["book_data"] = {"search_backoff": {"no_match_passes": 1}}

    fake_pass.on_call = _act
    fake_pass.result = {"queued": 1, "no_match": 1, "skipped": 1, "error": 0}

    on_request.notify_requests_created(_pending(1, 2, 3))
    assert on_request._drain_for_tests(_WAIT)

    lines = [line for line in info if line.startswith("auto-download on request #")]
    assert sorted(lines) == [
        "auto-download on request #1: dispatched (queued)",
        "auto-download on request #2: no match yet",
        "auto-download on request #3: not eligible",
    ]


@pytest.mark.parametrize(
    ("result", "expected"),
    [
        ({"queued": 0, "no_match": 1, "skipped": 0, "error": 0}, "no match yet"),
        ({"queued": 0, "no_match": 0, "skipped": 1, "error": 0}, "not eligible"),
        ({"queued": 0, "no_match": 0, "skipped": 0, "error": 1}, "error"),
        ({"queued": 0, "no_match": 0, "skipped": 0, "error": 0}, "not eligible"),
    ],
)
def test_a_request_tried_on_its_own_is_described_by_the_pass_summary(
    monkeypatch, fake_pass, user_db, result, expected
):
    info = capture_log(monkeypatch, on_request.logger, "info")
    user_db.rows[4] = {"id": 4, "status": "pending", "delivery_state": "none", "book_data": {}}
    fake_pass.result = result

    on_request.notify_requests_created(_pending(4))
    assert on_request._drain_for_tests(_WAIT)

    assert f"auto-download on request #4: {expected}" in info


def test_turning_the_setting_off_stops_attempts_already_queued(monkeypatch, fake_pass):
    fake_pass.release.clear()
    on_request.notify_requests_created(_pending(1))
    assert fake_pass.called.wait(_WAIT)
    on_request.notify_requests_created(_pending(2))

    _settings(monkeypatch, AUTO_DOWNLOAD_ENABLED=True, AUTO_DOWNLOAD_ON_REQUEST=False)
    fake_pass.release.set()

    assert on_request._drain_for_tests(_WAIT)
    assert fake_pass.id_sets == [frozenset({1})]


@pytest.mark.parametrize(
    "rows",
    [
        None,
        [None],
        [{}],
        [{"status": "pending"}],
        [{"id": None, "status": "pending"}],
        [{"id": "12", "status": "pending"}],
        [{"id": True, "status": "pending"}],
        [{"id": 1.5, "status": "pending"}],
        ["pending"],
        [{"id": 1, "status": None}],
        42,
    ],
)
def test_malformed_rows_never_raise(fake_pass, rows):
    on_request.notify_requests_created(rows)

    assert on_request._drain_for_tests(_WAIT)
    assert fake_pass.calls == []


def test_a_good_row_beside_malformed_ones_is_still_attempted(fake_pass):
    on_request.notify_requests_created([None, {"id": "x"}, {"id": 8, "status": "pending"}])

    assert on_request._drain_for_tests(_WAIT)
    assert fake_pass.id_sets == [frozenset({8})]


def test_run_for_requests_runs_only_the_auto_download_pass(monkeypatch, fake_pass):
    synced: list[object] = []
    monkeypatch.setattr(
        "shelfmark.core.hardcover_sync.sync_wishlist", lambda *a, **k: synced.append(a)
    )
    monkeypatch.setattr(scheduler, "_tag_audiobookshelf", lambda: synced.append("tag"))

    result = scheduler.run_for_requests(frozenset({11}), lock_timeout=1.0)

    assert result is not None
    assert result["status"] == "ok"
    assert fake_pass.id_sets == [frozenset({11})]
    assert synced == []
    assert not scheduler._run_lock.locked()


def test_run_for_requests_gives_up_when_the_lock_stays_taken(fake_pass):
    with scheduler._run_lock:
        assert scheduler.run_for_requests(frozenset({1}), lock_timeout=0.05) is None
    assert fake_pass.calls == []
