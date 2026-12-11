"""Folder output with TAG_REQUEST_ID_IN_FILENAME, through the real staging and transfer code."""

import logging
import os
import re
import sys
import zipfile
from pathlib import Path
from threading import Event
from unittest.mock import MagicMock, patch

import pytest

from shelfmark.core.models import DownloadTask, SearchMode

# The consumer's regex, verbatim from the agreed contract.
CONTRACT = re.compile(r" \[hardcover-id (\d{1,12})\]$")
TAG = " [hardcover-id 386446]"

CONTAINER = """<?xml version="1.0"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles><rootfile full-path="OEBPS/content.opf" media-type="application/oebps-package+xml"/></rootfiles>
</container>
"""

OPF = """<?xml version="1.0" encoding="UTF-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="2.0" unique-identifier="BookId">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:opf="http://www.idpf.org/2007/opf">
    <dc:title>The Way of Kings</dc:title>
    <dc:identifier id="BookId">urn:uuid:1</dc:identifier>
  </metadata>
  <manifest/>
  <spine/>
</package>
"""

HARDCOVER_LINE = b'<dc:identifier opf:scheme="hardcover-id">386446</dc:identifier>'
FORMATS = ["epub", "cbz", "cbr", "azw3", "pdf", "mobi"]


def _build_epub(path: Path) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(zipfile.ZipInfo("mimetype"), b"application/epub+zip")
        zf.writestr("META-INF/container.xml", CONTAINER, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/content.opf", OPF, compress_type=zipfile.ZIP_DEFLATED)
    return path


def _build_book(path: Path) -> Path:
    if path.suffix == ".epub":
        return _build_epub(path)
    path.write_bytes(b"book bytes for " + path.name.encode())
    return path


def _opf(path: Path) -> bytes:
    with zipfile.ZipFile(path) as zf:
        return zf.read("OEBPS/content.opf")


def _config(
    destination: Path,
    *,
    organization: str = "rename",
    hardlink: bool = False,
    tag: bool = True,
    embed: bool = False,
):
    values = {
        "DESTINATION": str(destination),
        "INGEST_DIR": str(destination),
        "DESTINATION_AUDIOBOOK": str(destination),
        "FILE_ORGANIZATION": organization,
        "FILE_ORGANIZATION_AUDIOBOOK": organization,
        "TEMPLATE_RENAME": "{Author} - {Title}",
        "TEMPLATE_ORGANIZE": "{Author}/{Title}{ - PartNumber}",
        "TEMPLATE_AUDIOBOOK_RENAME": "{Author} - {Title}",
        "TEMPLATE_AUDIOBOOK_ORGANIZE": "{Author}/{Title}{ - PartNumber}",
        "SUPPORTED_FORMATS": FORMATS,
        "SUPPORTED_AUDIOBOOK_FORMATS": ["m4b"],
        "HARDLINK_TORRENTS": hardlink,
        "HARDLINK_TORRENTS_AUDIOBOOK": hardlink,
        "EMBED_REQUEST_IDENTIFIERS": embed,
        "TAG_REQUEST_ID_IN_FILENAME": tag,
    }
    return MagicMock(side_effect=lambda key, default=None, **_kwargs: values.get(key, default))


def _task(**overrides) -> DownloadTask:
    values = {
        "task_id": "tag-1",
        "source": "direct_download",
        "title": "The Way of Kings",
        "author": "Brandon Sanderson",
        "search_mode": SearchMode.DIRECT,
        "request_id": 7,
    }
    values.update(overrides)
    return DownloadTask(**values)


def _torrent_task(path: Path, **overrides) -> DownloadTask:
    values = {
        "task_id": "tag-torrent",
        "source": "prowlarr",
        "search_mode": SearchMode.UNIVERSAL,
        "original_download_path": str(path),
    }
    values.update(overrides)
    return _task(**values)


def _request(**book_data):
    data = {"provider": "hardcover", "provider_id": "386446", "isbn_13": "9780765326355"}
    data.update(book_data)
    return {"id": 7, "book_data": data}


REQUEST = _request()


def _process(input_path: Path, task: DownloadTask, tmp_dir: Path, config, request=REQUEST):
    from shelfmark.download.postprocess.router import post_process_download

    statuses: list[tuple[str, str | None]] = []
    with (
        patch("shelfmark.core.config.config") as mock_config,
        patch("shelfmark.config.env.TMP_DIR", tmp_dir),
        patch(
            "shelfmark.download.postprocess.embed_identifiers._load_request",
            MagicMock(return_value=request),
        ),
    ):
        mock_config.get = config
        mock_config.CUSTOM_SCRIPT = None
        result = post_process_download(
            input_path,
            task,
            Event(),
            lambda status, message: statuses.append((status, message)),
            preserve_source_on_failure=True,
        )
    return result, statuses


def _delivered(ingest: Path) -> list[str]:
    return sorted(p.relative_to(ingest).as_posix() for p in ingest.rglob("*") if p.is_file())


@pytest.fixture
def dirs(tmp_path):
    paths = {name: tmp_path / name for name in ("tmp", "client", "ingest")}
    for path in paths.values():
        path.mkdir()
    return paths


@pytest.fixture
def tag_log():
    """Collect records from the tagging module's logger (setup_logger bypasses caplog)."""
    from shelfmark.download.postprocess import filename_tag

    records: list[logging.LogRecord] = []

    class _Capture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record)

    handler = _Capture(level=logging.DEBUG)
    logger = filename_tag.logger
    previous_level = logger.level
    logger.setLevel(logging.DEBUG)
    logger._cache.clear()
    logger.addHandler(handler)
    yield records
    logger.removeHandler(handler)
    logger.setLevel(previous_level)
    logger._cache.clear()


def _messages(records: list[logging.LogRecord], level: int) -> list[str]:
    return [r.getMessage() for r in records if r.levelno == level]


# --- every format --------------------------------------------------------------------


@pytest.mark.parametrize("fmt", ["epub", "cbz", "cbr", "azw3", "pdf"])
def test_every_book_format_is_delivered_with_the_tag_and_its_own_bytes(dirs, fmt):
    temp_file = _build_book(dirs["tmp"] / f"abc123.{fmt}")
    source_bytes = temp_file.read_bytes()

    result, statuses = _process(temp_file, _task(format=fmt), dirs["tmp"], _config(dirs["ingest"]))

    assert result is not None
    final = Path(result)
    assert final.name == f"Brandon Sanderson - The Way of Kings{TAG}.{fmt}"
    match = CONTRACT.search(final.stem)
    assert match is not None
    assert match.group(1) == "386446"
    # Embedding is off: even the EPUB is byte-identical.
    assert final.read_bytes() == source_bytes
    assert statuses[-1] == ("complete", "Complete")


def test_an_epub_gets_both_the_embedded_id_and_the_tag_when_both_are_on(dirs):
    temp_file = _build_epub(dirs["tmp"] / "abc123.epub")

    result, _ = _process(temp_file, _task(), dirs["tmp"], _config(dirs["ingest"], embed=True))

    assert result is not None
    final = Path(result)
    assert final.name == f"Brandon Sanderson - The Way of Kings{TAG}.epub"
    assert HARDCOVER_LINE in _opf(final)


def test_with_the_embedding_on_and_the_tag_off_the_name_has_no_tag(dirs):
    temp_file = _build_epub(dirs["tmp"] / "abc123.epub")

    result, _ = _process(
        temp_file, _task(), dirs["tmp"], _config(dirs["ingest"], embed=True, tag=False)
    )

    assert result is not None
    final = Path(result)
    assert final.name == "Brandon Sanderson - The Way of Kings.epub"
    assert HARDCOVER_LINE in _opf(final)


def test_with_the_tag_on_and_the_embedding_off_the_epub_bytes_are_unchanged(dirs):
    original = _build_epub(dirs["client"] / "Stormlight.epub")
    original_bytes = original.read_bytes()

    result, _ = _process(
        original, _torrent_task(original), dirs["tmp"], _config(dirs["ingest"], embed=False)
    )

    assert result is not None
    assert Path(result).name == f"Brandon Sanderson - The Way of Kings{TAG}.epub"
    assert Path(result).read_bytes() == original_bytes
    assert HARDCOVER_LINE not in _opf(Path(result))


@pytest.mark.parametrize(
    ("organization", "expected_name"),
    [
        ("rename", f"Brandon Sanderson - The Way of Kings{TAG}.epub"),
        ("none", f"Stormlight.Archive.01{TAG}.epub"),
    ],
)
def test_a_clients_epub_is_delivered_tagged_and_with_the_id_inside_while_the_original_is_untouched(
    dirs, organization, expected_name
):
    original = _build_epub(dirs["client"] / "Stormlight.Archive.01.epub")
    original_bytes = original.read_bytes()

    result, _ = _process(
        original,
        _torrent_task(original),
        dirs["tmp"],
        _config(dirs["ingest"], organization=organization, embed=True, tag=True),
    )

    assert result is not None
    # The name comes from the client's file, not from the staged copy's.
    assert _delivered(dirs["ingest"]) == [expected_name]
    assert HARDCOVER_LINE in _opf(Path(result))
    assert original.name == "Stormlight.Archive.01.epub"
    assert original.read_bytes() == original_bytes
    assert list(dirs["tmp"].iterdir()) == []


# --- organisation modes --------------------------------------------------------------


def test_rename_mode_ends_the_templated_name_with_the_tag(dirs):
    temp_file = _build_book(dirs["tmp"] / "abc123.cbz")

    result, _ = _process(temp_file, _task(format="cbz"), dirs["tmp"], _config(dirs["ingest"]))

    assert result is not None
    assert _delivered(dirs["ingest"]) == [f"Brandon Sanderson - The Way of Kings{TAG}.cbz"]


def test_organize_mode_tags_the_file_and_leaves_the_folders_alone(dirs):
    temp_file = _build_book(dirs["tmp"] / "abc123.cbz")

    result, _ = _process(
        temp_file,
        _task(format="cbz"),
        dirs["tmp"],
        _config(dirs["ingest"], organization="organize"),
    )

    assert result is not None
    assert _delivered(dirs["ingest"]) == [f"Brandon Sanderson/The Way of Kings{TAG}.cbz"]
    assert [p.name for p in dirs["ingest"].iterdir()] == ["Brandon Sanderson"]


def test_none_mode_appends_the_tag_to_the_original_stem(dirs):
    temp_file = _build_book(dirs["tmp"] / "Stormlight.Archive.01.cbz")

    result, _ = _process(
        temp_file, _task(format="cbz"), dirs["tmp"], _config(dirs["ingest"], organization="none")
    )

    assert result is not None
    assert _delivered(dirs["ingest"]) == [f"Stormlight.Archive.01{TAG}.cbz"]


# --- length and collisions -----------------------------------------------------------


@pytest.mark.parametrize("unit", ["Ж", "書", "📚", "a"], ids=["cyrillic", "cjk", "emoji", "ascii"])
def test_a_very_long_title_is_shortened_but_the_tag_and_extension_survive(dirs, unit):
    title = "The " + unit * 300
    # A 245-byte name in a deep temp folder passes Windows' 260-character path limit.
    if sys.platform == "win32" and len(str(dirs["ingest"])) + 245 // len(unit.encode()) + 40 > 259:
        pytest.skip("path longer than Windows MAX_PATH; runs on Linux")
    temp_file = _build_book(dirs["tmp"] / "abc123.cbz")

    result, _ = _process(
        temp_file, _task(format="cbz", title=title), dirs["tmp"], _config(dirs["ingest"])
    )

    assert result is not None
    final = Path(result)
    assert final.exists()
    assert final.suffix == ".cbz"
    assert len(final.stem.encode("utf-8")) <= 245
    match = CONTRACT.search(final.stem)
    assert match is not None
    assert match.group(1) == "386446"
    head = final.stem.removesuffix(TAG)
    # The title part was shortened, whole characters only.
    assert head.startswith(f"Brandon Sanderson - The {unit}")
    assert f"Brandon Sanderson - {title}".startswith(head)
    assert "�" not in head
    assert len(head) < len(f"Brandon Sanderson - {title}")


@pytest.mark.parametrize("kind", ["move", "copy", "hardlink"])
def test_a_name_collision_puts_the_counter_before_the_tag(dirs, kind):
    taken = dirs["ingest"] / f"Brandon Sanderson - The Way of Kings{TAG}.cbz"
    taken.write_bytes(b"already here")
    if kind == "move":
        source = _build_book(dirs["tmp"] / "abc123.cbz")
        task, config = _task(format="cbz"), _config(dirs["ingest"])
    else:
        source = _build_book(dirs["client"] / "Release.cbz")
        task = _torrent_task(source, format="cbz")
        config = _config(dirs["ingest"], hardlink=kind == "hardlink")

    result, _ = _process(source, task, dirs["tmp"], config)

    assert result is not None
    final = Path(result)
    assert final.name == f"Brandon Sanderson - The Way of Kings_1{TAG}.cbz"
    assert CONTRACT.search(final.stem) is not None
    assert taken.read_bytes() == b"already here"
    if kind == "hardlink":
        assert os.stat(final).st_ino == os.stat(source).st_ino


def test_a_second_collision_counts_on_and_the_tag_stays_last(dirs):
    for name in (
        f"Brandon Sanderson - The Way of Kings{TAG}.cbz",
        f"Brandon Sanderson - The Way of Kings_1{TAG}.cbz",
    ):
        (dirs["ingest"] / name).write_bytes(b"already here")
    temp_file = _build_book(dirs["tmp"] / "abc123.cbz")

    result, _ = _process(temp_file, _task(format="cbz"), dirs["tmp"], _config(dirs["ingest"]))

    assert result is not None
    assert Path(result).name == f"Brandon Sanderson - The Way of Kings_2{TAG}.cbz"


# --- idempotence ---------------------------------------------------------------------


def test_a_name_already_tagged_with_the_same_id_is_not_tagged_twice(dirs):
    temp_file = _build_book(dirs["tmp"] / f"Stormlight{TAG}.cbz")

    result, _ = _process(
        temp_file, _task(format="cbz"), dirs["tmp"], _config(dirs["ingest"], organization="none")
    )

    assert result is not None
    assert Path(result).name == f"Stormlight{TAG}.cbz"


def test_a_name_tagged_with_another_id_gets_the_requests_id_instead(dirs, tag_log):
    temp_file = _build_book(dirs["tmp"] / "Stormlight [hardcover-id 999].cbz")

    result, _ = _process(
        temp_file, _task(format="cbz"), dirs["tmp"], _config(dirs["ingest"], organization="none")
    )

    assert result is not None
    assert Path(result).name == f"Stormlight{TAG}.cbz"
    assert any("999" in m and "386446" in m for m in _messages(tag_log, logging.INFO))


# --- setting off and requests without a usable id -------------------------------------


@pytest.mark.parametrize(
    ("organization", "source_name", "expected"),
    [
        ("rename", "abc123.cbz", "Brandon Sanderson - The Way of Kings.cbz"),
        ("organize", "abc123.cbz", "Brandon Sanderson/The Way of Kings.cbz"),
        ("none", "Stormlight.Archive.01.cbz", "Stormlight.Archive.01.cbz"),
    ],
)
def test_with_the_setting_off_names_are_exactly_as_before(
    dirs, organization, source_name, expected
):
    temp_file = _build_book(dirs["tmp"] / source_name)

    with patch(
        "shelfmark.download.postprocess.filename_tag.tag_file_name",
        side_effect=AssertionError("must not be called"),
    ):
        result, _ = _process(
            temp_file,
            _task(format="cbz"),
            dirs["tmp"],
            _config(dirs["ingest"], organization=organization, tag=False),
        )

    assert result is not None
    assert _delivered(dirs["ingest"]) == [expected]


@pytest.mark.parametrize(
    ("case", "task_overrides", "request_row"),
    [
        ("no request_id", {"request_id": None}, REQUEST),
        ("request missing", {}, None),
        ("provider not hardcover", {}, _request(provider="openlibrary")),
        ("non-numeric id", {}, _request(provider_id="38a446")),
        ("13-digit id", {}, _request(provider_id="1234567890123")),
    ],
)
def test_a_request_without_a_usable_hardcover_id_gets_no_tag(
    dirs, case, task_overrides, request_row
):
    temp_file = _build_book(dirs["tmp"] / "abc123.cbz")

    result, _ = _process(
        temp_file,
        _task(format="cbz", **task_overrides),
        dirs["tmp"],
        _config(dirs["ingest"]),
        request=request_row,
    )

    assert result is not None, case
    assert _delivered(dirs["ingest"]) == ["Brandon Sanderson - The Way of Kings.cbz"], case


def test_a_twelve_digit_id_is_tagged(dirs):
    temp_file = _build_book(dirs["tmp"] / "abc123.cbz")

    result, _ = _process(
        temp_file,
        _task(format="cbz"),
        dirs["tmp"],
        _config(dirs["ingest"]),
        request=_request(provider_id="123456789012"),
    )

    assert result is not None
    assert (
        Path(result).name == "Brandon Sanderson - The Way of Kings [hardcover-id 123456789012].cbz"
    )


# --- what gets tagged ----------------------------------------------------------------


def test_an_audiobook_is_never_tagged(dirs):
    temp_file = _build_book(dirs["tmp"] / "abc123.m4b")

    result, _ = _process(
        temp_file,
        _task(format="m4b", content_type="audiobook"),
        dirs["tmp"],
        _config(dirs["ingest"]),
    )

    assert result is not None
    assert _delivered(dirs["ingest"]) == ["Brandon Sanderson - The Way of Kings.m4b"]


def test_no_file_of_a_multi_book_pack_is_tagged(dirs, tag_log):
    release = dirs["client"] / "Stormlight"
    release.mkdir()
    _build_book(release / "Book One.cbz")
    _build_book(release / "Book Two.cbz")
    task = _torrent_task(
        release,
        book_plan=[
            {"title": "The Way of Kings", "files": ["Book One.cbz"]},
            {"title": "Words of Radiance", "files": ["Book Two.cbz"]},
        ],
    )

    result, _ = _process(
        release, task, dirs["tmp"], _config(dirs["ingest"], organization="organize")
    )

    assert result is not None
    assert _delivered(dirs["ingest"]) == [
        "Brandon Sanderson/The Way of Kings.cbz",
        "Brandon Sanderson/Words of Radiance.cbz",
    ]
    assert _messages(tag_log, logging.INFO) == []


def test_no_file_of_a_pack_flagged_multi_book_is_tagged_even_when_names_are_kept(dirs):
    release = dirs["client"] / "Stormlight"
    release.mkdir()
    _build_book(release / "Book One.cbz")
    _build_book(release / "Book Two.cbz")

    result, _ = _process(
        release,
        _torrent_task(release, multi_book=True),
        dirs["tmp"],
        _config(dirs["ingest"], organization="none"),
    )

    assert result is not None
    assert _delivered(dirs["ingest"]) == ["Book One.cbz", "Book Two.cbz"]


@pytest.mark.parametrize(
    ("organization", "expected"),
    [
        ("rename", [f"Book{TAG}.epub", f"Book{TAG}.pdf"]),
        ("none", [f"Book{TAG}.epub", f"Book{TAG}.pdf"]),
        (
            "organize",
            [
                f"Brandon Sanderson/The Way of Kings - 01{TAG}.epub",
                f"Brandon Sanderson/The Way of Kings - 02{TAG}.pdf",
            ],
        ),
    ],
)
def test_two_formats_of_one_book_are_both_tagged(dirs, organization, expected):
    release = dirs["client"] / "Release"
    release.mkdir()
    _build_epub(release / "Book.epub")
    _build_book(release / "Book.pdf")

    result, _ = _process(
        release,
        _torrent_task(release),
        dirs["tmp"],
        _config(dirs["ingest"], organization=organization),
    )

    assert result is not None
    assert _delivered(dirs["ingest"]) == expected


# --- the client's file ---------------------------------------------------------------


@pytest.mark.parametrize("hardlink", [False, True], ids=["copy", "hardlink"])
def test_the_clients_file_keeps_its_name_and_bytes_and_the_delivered_file_is_tagged(dirs, hardlink):
    original = _build_book(dirs["client"] / "Stormlight.Archive.01.cbz")
    original_bytes = original.read_bytes()

    result, _ = _process(
        original,
        _torrent_task(original, format="cbz"),
        dirs["tmp"],
        _config(dirs["ingest"], hardlink=hardlink),
    )

    assert result is not None
    final = Path(result)
    assert final.name == f"Brandon Sanderson - The Way of Kings{TAG}.cbz"
    assert sorted(p.name for p in dirs["client"].iterdir()) == ["Stormlight.Archive.01.cbz"]
    assert original.read_bytes() == original_bytes
    assert final.read_bytes() == original_bytes
    linked = os.stat(final).st_ino == os.stat(original).st_ino
    assert linked is hardlink
    assert list(dirs["tmp"].iterdir()) == []


# --- failures and logging ------------------------------------------------------------


def test_an_error_while_computing_the_tag_delivers_the_untagged_name_with_a_warning(dirs, tag_log):
    temp_file = _build_book(dirs["tmp"] / "abc123.cbz")

    with patch(
        "shelfmark.download.postprocess.filename_tag.tag_file_name",
        side_effect=RuntimeError("boom"),
    ):
        result, statuses = _process(
            temp_file, _task(format="cbz"), dirs["tmp"], _config(dirs["ingest"])
        )

    assert result is not None
    assert Path(result).name == "Brandon Sanderson - The Way of Kings.cbz"
    assert statuses[-1] == ("complete", "Complete")
    assert any("boom" in m for m in _messages(tag_log, logging.WARNING))


def test_each_tagged_file_is_logged_once_at_info(dirs, tag_log):
    temp_file = _build_book(dirs["tmp"] / "abc123.cbz")

    result, _ = _process(temp_file, _task(format="cbz"), dirs["tmp"], _config(dirs["ingest"]))

    assert result is not None
    assert _messages(tag_log, logging.INFO) == [
        f"tagged Brandon Sanderson - The Way of Kings{TAG}.cbz with hardcover-id 386446"
    ]
