"""The file-name tag carrying a request's Hardcover id."""

from __future__ import annotations

import re

import pytest

from shelfmark.download.postprocess.filename_tag import tag_file_name

CONTRACT = re.compile(r" \[hardcover-id (\d{1,12})\]$")


def _stem(name: str) -> str:
    return name.rsplit(".", 1)[0]


@pytest.mark.parametrize(
    ("name", "attempt", "expected"),
    [
        (
            "Saga, Volume 1 - Brian K. Vaughan.cbz",
            0,
            "Saga, Volume 1 - Brian K. Vaughan [hardcover-id 427798].cbz",
        ),
        ("Saga.cbz", 1, "Saga_1 [hardcover-id 427798].cbz"),
        ("Saga.cbz", 12, "Saga_12 [hardcover-id 427798].cbz"),
        ("Saga [hardcover-id 427798].cbz", 0, "Saga [hardcover-id 427798].cbz"),
        ("Saga [hardcover-id 427798].cbz", 1, "Saga_1 [hardcover-id 427798].cbz"),
        ("Saga [hardcover-id 5].cbz", 0, "Saga [hardcover-id 427798].cbz"),
        ("Saga [hardcover-id 12345678901234].cbz", 0, "Saga [hardcover-id 427798].cbz"),
        ("Saga .cbz", 0, "Saga [hardcover-id 427798].cbz"),
        ("Vol. 2.5 - Saga.pdf", 0, "Vol. 2.5 - Saga [hardcover-id 427798].pdf"),
        ("[hardcover-id 427798].cbz", 0, "Unknown [hardcover-id 427798].cbz"),
    ],
)
def test_the_tag_is_the_last_thing_in_the_stem(name, attempt, expected):
    result = tag_file_name(name, "427798", attempt)

    assert result == expected
    match = CONTRACT.search(_stem(result))
    assert match is not None
    assert match.group(1) == "427798"


@pytest.mark.parametrize("name", ["Saga", "Vol. 2 - Saga", "Saga.", "Saga.c b z"])
def test_a_name_without_a_clean_extension_gets_no_tag(name):
    assert tag_file_name(name, "427798") is None


@pytest.mark.parametrize("bad", ["", "12a", "1234567890123", "١٢", " 12"])
def test_an_id_that_cannot_satisfy_the_contract_is_refused(bad):
    with pytest.raises(ValueError, match="Hardcover id"):
        tag_file_name("Saga.cbz", bad)


@pytest.mark.parametrize("unit", ["a", "Ж", "書", "📚"])
@pytest.mark.parametrize("attempt", [0, 7, 123])
def test_a_long_name_is_cut_before_the_tag_on_a_character_boundary(unit, attempt):
    name = "Title " + unit * 400 + ".epub"

    result = tag_file_name(name, "123456789012", attempt)

    assert result is not None
    stem = _stem(result)
    assert result.endswith(".epub")
    assert len(stem.encode("utf-8")) <= 245
    assert stem.endswith(f"{f'_{attempt}' if attempt else ''} [hardcover-id 123456789012]")
    assert CONTRACT.search(stem) is not None
    head = stem.split(" [hardcover-id")[0].removesuffix(f"_{attempt}" if attempt else "")
    assert name.startswith(head)
    assert "�" not in head
