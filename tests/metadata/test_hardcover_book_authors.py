from typing import Any

import pytest

from shelfmark.core.cache import get_metadata_cache
from shelfmark.metadata_providers.hardcover import HardcoverProvider


@pytest.fixture(autouse=True)
def _fresh_book_cache():
    """get_book is cached per id; each test stubs a different response for the same book."""
    get_metadata_cache().clear()
    yield
    get_metadata_cache().clear()


def _authors(monkeypatch, book_fields: dict[str, Any]) -> list[str]:
    def fake_execute(_query, _variables, **_kwargs):
        return {"books": [{"id": 42, "title": "Good Omens", **book_fields}]}

    provider = HardcoverProvider(api_key="test-token")
    monkeypatch.setattr(provider, "_execute_query", fake_execute)
    book = provider.get_book("42")
    assert book is not None
    return book.authors


def _contributor(name: str, contribution: str | None) -> dict[str, Any]:
    return {"author": {"name": name}, "contribution": contribution}


def test_the_filtered_author_contributions_come_first(monkeypatch):
    fields = {
        "contributions": [{"author": {"name": "Neil Gaiman"}}],
        "cached_contributors": [_contributor("Stephen Briggs", "Narrator")],
    }

    assert _authors(monkeypatch, fields) == ["Neil Gaiman"]


def test_the_cached_contributors_fallback_leaves_out_narrators_and_translators(monkeypatch):
    fields = {
        "contributions": [],
        "cached_contributors": [
            _contributor("Neil Gaiman", None),
            _contributor("Terry Pratchett", "Author"),
            _contributor("Stephen Briggs", "Narrator"),
            _contributor("Jay Rubin", "Translator"),
            _contributor("Paul Kidby", "Illustrator"),
            {"name": "Jane Doe"},
            "John Roe",
        ],
    }

    assert _authors(monkeypatch, fields) == [
        "Neil Gaiman",
        "Terry Pratchett",
        "Jane Doe",
        "John Roe",
    ]


def test_a_book_crediting_only_other_roles_keeps_them_as_before(monkeypatch):
    # An anthology may credit only its editor; dropping them would leave no author to check.
    fields = {"contributions": [], "cached_contributors": [_contributor("Ellen Datlow", "Editor")]}

    assert _authors(monkeypatch, fields) == ["Ellen Datlow"]


def test_a_foreword_or_introduction_writer_is_not_an_author(monkeypatch):
    fields = {
        "contributions": [],
        "cached_contributors": [
            _contributor("Terry Pratchett", "Author"),
            _contributor("Neil Gaiman", "Foreword Author"),
            _contributor("Jane Doe", "Introduction author"),
            _contributor("John Roe", "Afterword Author"),
        ],
    }

    assert _authors(monkeypatch, fields) == ["Terry Pratchett"]


def test_authors_kept_but_nameless_fall_back_to_every_contributor(monkeypatch):
    # The filter must never empty the author list: that would switch the author check off.
    fields = {
        "contributions": [],
        "cached_contributors": [
            {"author": {"name": ""}, "contribution": "Author"},
            _contributor("Stephen Briggs", "Narrator"),
        ],
    }

    assert _authors(monkeypatch, fields) == ["Stephen Briggs"]
