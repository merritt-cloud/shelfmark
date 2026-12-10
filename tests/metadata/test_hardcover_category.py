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


def _get_book(monkeypatch, book_fields: dict[str, Any]):
    """Return (book, the GraphQL text sent) for a stubbed get_book response."""
    sent: list[str] = []

    def fake_execute(query, _variables, **_kwargs):
        sent.append(query)
        return {"books": [{"id": 42, "title": "Maus", **book_fields}]}

    provider = HardcoverProvider(api_key="test-token")
    monkeypatch.setattr(provider, "_execute_query", fake_execute)
    return provider.get_book("42"), sent[0]


def test_get_book_asks_hardcover_for_the_category(monkeypatch):
    _, query = _get_book(monkeypatch, {})
    assert "book_category_id" in query


def test_get_book_carries_the_category(monkeypatch):
    book, _ = _get_book(monkeypatch, {"book_category_id": 4})
    assert book is not None
    assert book.category == "graphic_novel"


@pytest.mark.parametrize("fields", [{}, {"book_category_id": None}, {"book_category_id": 11}])
def test_a_book_without_a_category_has_none(monkeypatch, fields):
    book, _ = _get_book(monkeypatch, fields)
    assert book is not None
    assert book.category is None
