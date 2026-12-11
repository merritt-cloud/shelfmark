"""A cancel reaches the Anna's Archive detail fetch, not just the later download steps.

`download_book` resolves the detail page (and the download-count summary) before the first
byte is downloaded. That phase used to take no cancel flag, so a cancelled or stalled task
sat in a network call until it returned, and the UI showed nothing while it waited.
"""

from threading import Event
from types import SimpleNamespace

import pytest

from shelfmark.release_sources.direct_download import annas_archive as aa

_MD5 = "0123456789abcdef0123456789abcdef"
_DETAIL_URL = f"https://annas-archive.gl/md5/{_MD5}"
_SLOW_LINK = "/slow_download/0123456789abcdef0123456789abcdef/0/0"

# Just enough of the detail page for `_parse_book_info_page`: the nodes it selects by
# position, a slow-download link, and the metadata block that is the sixth from last child.
_DETAIL_PAGE = (
    "<html><body><main>"
    '<div><div><img src="/cover.jpg"></div></div>'
    # No whitespace between these children: the parser counts text nodes too.
    '<div class="main-inner"><div>'
    "<div>🔍 A Title</div>"
    "<div>pdf · 1.0MB</div>"
    f'<div><a href="{_SLOW_LINK}">Slow Partner Server #1</a> (no waitlist)</div>'
    "<div>filler</div><div>filler</div><div>filler</div>"
    "<div><div><div><div>Language</div><div>en</div></div></div></div>"
    "<div>filler</div><div>filler</div><div>filler</div><div>filler</div><div>filler</div>"
    "</div></div>"
    "</main></body></html>"
)


@pytest.fixture(autouse=True)
def _stub_environment(monkeypatch):
    monkeypatch.setattr(aa.network, "get_aa_base_url", lambda: "https://annas-archive.gl")
    monkeypatch.setattr(aa, "_get_source_priority", lambda: [{"id": "aa-slow-nowait"}])


def _record() -> aa.BrowseRecord:
    return aa.BrowseRecord(id=_MD5, title="A Title", source="direct_download")


def _record_requests(monkeypatch, *, on_request=None) -> list[str]:
    """Stub the network so each fetched URL is recorded, in order."""
    requested: list[str] = []

    def fake_get(url, **_kwargs):
        requested.append(url)
        if on_request:
            on_request(url)
        return '{"downloads_total": 7}' if "/summary/" in url else _DETAIL_PAGE

    monkeypatch.setattr(aa.downloader, "html_get_page", fake_get)
    return requested


def test_detail_page_is_not_requested_when_the_task_is_already_cancelled(monkeypatch):
    requested = _record_requests(monkeypatch)
    cancel = Event()
    cancel.set()
    urls_by_source: dict[str, list[str]] = {}

    aa._fetch_aa_page_urls(_record(), urls_by_source, cancel_flag=cancel)

    assert requested == []
    assert urls_by_source == {}


def test_a_cancelled_task_ends_the_download_as_cancelled_without_a_request(monkeypatch, tmp_path):
    requested = _record_requests(monkeypatch)
    cancel = Event()
    cancel.set()
    statuses: list[tuple[str, str | None]] = []

    result = aa.download_book(
        _record(),
        tmp_path / "book.pdf",
        cancel_flag=cancel,
        status_callback=lambda status, message: statuses.append((status, message)),
    )

    # None with the flag set is what the handler turns into the "cancelled" status.
    assert result is None
    assert requested == []
    assert ("error", "All sources failed") not in statuses


def test_a_cancel_between_the_detail_page_and_the_download_count_stops_before_the_next_request(
    monkeypatch,
):
    cancel = Event()
    requested = _record_requests(monkeypatch, on_request=lambda _url: cancel.set())

    aa.get_book_info(_MD5, cancel_flag=cancel)

    assert requested == [_DETAIL_URL]


def test_the_cancel_flag_reaches_the_http_helper_so_an_in_flight_request_can_stop(monkeypatch):
    cancel = Event()
    seen: list[dict] = []

    def fake_get(url, **kwargs):
        seen.append(kwargs)
        return _DETAIL_PAGE

    monkeypatch.setattr(aa.downloader, "html_get_page", fake_get)
    aa.get_book_info(_MD5, fetch_download_count=False, cancel_flag=cancel)

    assert seen[0]["cancel_flag"] is cancel


def test_without_a_flag_the_phase_makes_the_same_requests_and_returns_the_same_record(
    monkeypatch,
):
    requested = _record_requests(monkeypatch)
    plain = aa.get_book_info(_MD5)
    plain_requests = list(requested)

    requested.clear()
    explicit_none = aa.get_book_info(_MD5, cancel_flag=None, status_callback=None)

    assert plain_requests == [_DETAIL_URL, f"https://annas-archive.gl/dyn/md5/summary/{_MD5}"]
    assert requested == plain_requests
    assert explicit_none == plain
    assert plain.download_urls == [f"https://annas-archive.gl{_SLOW_LINK}"]
    assert plain.info["Downloads"] == ["7"]


def test_the_status_callback_reports_the_phase_with_an_existing_status_name(monkeypatch, tmp_path):
    _record_requests(monkeypatch)
    monkeypatch.setattr(aa, "_try_download_url", lambda *_a, **_k: None)
    statuses: list[tuple[str, str | None]] = []

    aa.download_book(
        _record(),
        tmp_path / "book.pdf",
        cancel_flag=Event(),
        status_callback=lambda status, message: statuses.append((status, message)),
    )

    assert ("resolving", "Fetching download sources") in statuses
    assert {status for status, _ in statuses} <= {"resolving", "error"}


def test_the_search_and_inspection_path_still_gets_a_record_without_passing_a_flag(monkeypatch):
    requested = _record_requests(monkeypatch)
    monkeypatch.setattr(aa, "ensure_available", lambda: None)

    record = aa.AnnasArchiveProvider.get_record(SimpleNamespace(), _MD5)

    assert record.id == _MD5
    assert requested[0] == _DETAIL_URL
