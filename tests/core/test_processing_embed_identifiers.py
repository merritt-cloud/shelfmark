"""Folder output with EMBED_REQUEST_IDENTIFIERS, through the real staging and transfer code."""

import os
import zipfile
from pathlib import Path
from threading import Event
from unittest.mock import MagicMock, patch

import pytest

from shelfmark.core.models import DownloadTask, SearchMode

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


def _build_epub(path: Path, opf: str = OPF) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(zipfile.ZipInfo("mimetype"), b"application/epub+zip")
        zf.writestr("META-INF/container.xml", CONTAINER, compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("OEBPS/content.opf", opf, compress_type=zipfile.ZIP_DEFLATED)
    return path


def _opf(path: Path) -> bytes:
    with zipfile.ZipFile(path) as zf:
        return zf.read("OEBPS/content.opf")


def _config(
    destination: Path, *, organization: str = "rename", hardlink: bool = False, enabled: bool = True
):
    values = {
        "DESTINATION": str(destination),
        "INGEST_DIR": str(destination),
        "FILE_ORGANIZATION": organization,
        "TEMPLATE_RENAME": "{Author} - {Title}",
        "TEMPLATE_ORGANIZE": "{Author}/{Title}{ - PartNumber}",
        "SUPPORTED_FORMATS": ["epub", "pdf"],
        "HARDLINK_TORRENTS": hardlink,
        "EMBED_REQUEST_IDENTIFIERS": enabled,
    }
    return MagicMock(side_effect=lambda key, default=None, **_kwargs: values.get(key, default))


def _task(**overrides) -> DownloadTask:
    values = {
        "task_id": "embed-1",
        "source": "direct_download",
        "title": "The Way of Kings",
        "author": "Brandon Sanderson",
        "format": "epub",
        "search_mode": SearchMode.DIRECT,
        "request_id": 7,
    }
    values.update(overrides)
    return DownloadTask(**values)


REQUEST = {
    "id": 7,
    "book_data": {"provider": "hardcover", "provider_id": "386446", "isbn_13": "9780765326355"},
}


def _process(
    input_path: Path,
    task: DownloadTask,
    tmp_dir: Path,
    config,
    request=REQUEST,
    *,
    cancel_flag: Event | None = None,
    custom_script: str | None = None,
):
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
        mock_config.CUSTOM_SCRIPT = custom_script
        result = post_process_download(
            input_path,
            task,
            cancel_flag or Event(),
            lambda status, message: statuses.append((status, message)),
            preserve_source_on_failure=True,
        )
    return result, statuses


@pytest.fixture
def dirs(tmp_path):
    paths = {name: tmp_path / name for name in ("tmp", "client", "ingest")}
    for path in paths.values():
        path.mkdir()
    return paths


def test_a_direct_download_lands_in_the_destination_with_the_id_and_the_expected_name(dirs):
    temp_file = _build_epub(dirs["tmp"] / "abc123.epub")

    result, statuses = _process(temp_file, _task(), dirs["tmp"], _config(dirs["ingest"]))

    assert result is not None
    final = Path(result)
    assert final.parent == dirs["ingest"]
    assert final.name == "Brandon Sanderson - The Way of Kings.epub"
    assert HARDCOVER_LINE in _opf(final)
    assert b'opf:scheme="ISBN">9780765326355<' in _opf(final)
    assert statuses[-1] == ("complete", "Complete")
    assert list(dirs["tmp"].iterdir()) == []


@pytest.mark.parametrize("hardlink", [False, True], ids=["copy", "hardlink"])
def test_a_torrent_file_is_never_modified_and_the_temporary_copy_is_cleaned_up(dirs, hardlink):
    original = _build_epub(dirs["client"] / "Stormlight.Archive.01.epub")
    original_bytes = original.read_bytes()
    original_stat = original.stat()
    task = _task(
        task_id="torrent-embed",
        source="prowlarr",
        search_mode=SearchMode.UNIVERSAL,
        original_download_path=str(original),
    )

    result, statuses = _process(
        original, task, dirs["tmp"], _config(dirs["ingest"], hardlink=hardlink)
    )

    assert result is not None
    # The copy carrying the ids is copied, never hardlinked.
    assert ("resolving", "Copying file") in statuses
    final = Path(result)
    assert final.name == "Brandon Sanderson - The Way of Kings.epub"
    assert HARDCOVER_LINE in _opf(final)
    assert original.read_bytes() == original_bytes
    assert original.stat().st_mtime_ns == original_stat.st_mtime_ns
    assert os.stat(final).st_ino != os.stat(original).st_ino
    assert original.stat().st_nlink == 1
    assert list(dirs["tmp"].iterdir()) == []


def test_a_usenet_clients_file_is_never_modified(dirs):
    original = _build_epub(dirs["client"] / "Some.Release.epub")
    original_bytes = original.read_bytes()
    task = _task(task_id="usenet-embed", source="prowlarr", search_mode=SearchMode.UNIVERSAL)

    result, _ = _process(original, task, dirs["tmp"], _config(dirs["ingest"]))

    assert result is not None
    assert HARDCOVER_LINE in _opf(Path(result))
    assert original.read_bytes() == original_bytes
    assert list(dirs["tmp"].iterdir()) == []


def test_a_soulseek_file_inside_the_temp_folder_is_not_rewritten_in_place(dirs):
    """slskd's non-isolated single file is slskd's own, though it sets no original path.

    The original's bytes are read when the transfer is handed the files, right after the
    embed step: the pipeline's later cleanup of a TMP_DIR input is not this step's doing.
    """
    from shelfmark.download.postprocess.transfer import transfer_book_files

    client_dir = dirs["tmp"] / "slskd" / "downloads"
    client_dir.mkdir(parents=True)
    original = _build_epub(client_dir / "Some.Release.epub")
    original_bytes = original.read_bytes()
    task = _task(task_id="slskd-embed", source="slskd", search_mode=SearchMode.UNIVERSAL)
    seen: list[tuple[list[Path], bytes]] = []

    def _spy(files, **kwargs):
        seen.append((list(files), original.read_bytes()))
        return transfer_book_files(files, **kwargs)

    with patch("shelfmark.download.postprocess.pipeline.transfer_book_files", _spy):
        result, _ = _process(original, task, dirs["tmp"], _config(dirs["ingest"]))

    assert result is not None
    assert HARDCOVER_LINE in _opf(Path(result))
    [([delivered], original_at_transfer)] = seen
    assert delivered != original
    assert original_at_transfer == original_bytes


def test_an_epub_extracted_from_a_torrents_archive_is_rewritten_where_it_was_extracted(
    dirs, transferred
):
    archive = dirs["client"] / "Release.zip"
    epub = _build_epub(dirs["tmp"].parent / "Book.epub")
    with zipfile.ZipFile(archive, "w") as zf:
        zf.write(epub, "Book.epub")
    epub.unlink()
    archive_bytes = archive.read_bytes()
    task = _task(
        task_id="torrent-archive",
        source="prowlarr",
        search_mode=SearchMode.UNIVERSAL,
        original_download_path=str(archive),
    )

    result, _ = _process(archive, task, dirs["tmp"], _config(dirs["ingest"]))

    assert result is not None
    assert HARDCOVER_LINE in _opf(Path(result))
    [[delivered]] = transferred
    # Shelfmark's own extraction directory: rewritten there, no copy made.
    assert delivered.parent.name.startswith("extract_")
    assert archive.read_bytes() == archive_bytes
    assert list(dirs["tmp"].iterdir()) == []


def test_with_the_setting_off_the_destination_file_is_the_source_and_nothing_is_copied(dirs):
    original = _build_epub(dirs["client"] / "Stormlight.epub")
    original_bytes = original.read_bytes()
    task = _task(
        task_id="torrent-off",
        source="prowlarr",
        search_mode=SearchMode.UNIVERSAL,
        original_download_path=str(original),
    )

    with (
        patch(
            "shelfmark.download.postprocess.embed_identifiers.embed_identifiers_in_epub",
            side_effect=AssertionError("must not be called"),
        ),
        patch(
            "shelfmark.download.postprocess.embed_identifiers.build_staging_dir",
            side_effect=AssertionError("must not be called"),
        ),
    ):
        result, _ = _process(original, task, dirs["tmp"], _config(dirs["ingest"], enabled=False))

    assert result is not None
    assert Path(result).read_bytes() == original_bytes
    assert original.read_bytes() == original_bytes
    assert list(dirs["tmp"].iterdir()) == []


def test_a_corrupt_epub_is_still_delivered_unchanged(dirs):
    temp_file = dirs["tmp"] / "abc123.epub"
    temp_file.write_bytes(b"PK\x03\x04 broken")

    result, statuses = _process(temp_file, _task(), dirs["tmp"], _config(dirs["ingest"]))

    assert result is not None
    assert Path(result).read_bytes() == b"PK\x03\x04 broken"
    assert statuses[-1] == ("complete", "Complete")


def test_a_multi_format_torrent_in_rename_mode_keeps_its_names_and_gets_the_id(dirs):
    release = dirs["client"] / "Release"
    release.mkdir()
    book = _build_epub(release / "Book.epub")
    pdf = release / "Book.pdf"
    pdf.write_bytes(b"%PDF-1.4")
    book_bytes = book.read_bytes()
    task = _task(
        task_id="torrent-multi",
        source="prowlarr",
        search_mode=SearchMode.UNIVERSAL,
        original_download_path=str(release),
    )

    result, _ = _process(release, task, dirs["tmp"], _config(dirs["ingest"]))

    assert result is not None
    assert sorted(p.name for p in dirs["ingest"].iterdir()) == ["Book.epub", "Book.pdf"]
    assert HARDCOVER_LINE in _opf(dirs["ingest"] / "Book.epub")
    assert book.read_bytes() == book_bytes
    assert pdf.exists()
    assert list(dirs["tmp"].iterdir()) == []


def test_a_multi_format_torrent_in_organize_mode_is_delivered_unchanged(dirs):
    release = dirs["client"] / "Release"
    release.mkdir()
    book = _build_epub(release / "Book.epub")
    (release / "Book.pdf").write_bytes(b"%PDF-1.4")
    book_bytes = book.read_bytes()
    task = _task(
        task_id="torrent-organize",
        source="prowlarr",
        search_mode=SearchMode.UNIVERSAL,
        original_download_path=str(release),
    )

    result, _ = _process(
        release, task, dirs["tmp"], _config(dirs["ingest"], organization="organize")
    )

    assert result is not None
    delivered = sorted(
        p.relative_to(dirs["ingest"]).as_posix() for p in dirs["ingest"].rglob("*.*")
    )
    assert delivered == [
        "Brandon Sanderson/The Way of Kings - 01.epub",
        "Brandon Sanderson/The Way of Kings - 02.pdf",
    ]
    assert (dirs["ingest"] / delivered[0]).read_bytes() == book_bytes
    assert book.read_bytes() == book_bytes


def _torrent(dirs, task_id: str) -> tuple[Path, bytes, DownloadTask]:
    original = _build_epub(dirs["client"] / "Stormlight.epub")
    task = _task(
        task_id=task_id,
        source="prowlarr",
        search_mode=SearchMode.UNIVERSAL,
        original_download_path=str(original),
    )
    return original, original.read_bytes(), task


@pytest.fixture
def transferred():
    """Record what the real transfer code is handed, without replacing it."""
    from shelfmark.download.postprocess.transfer import transfer_book_files

    calls: list[list[Path]] = []

    def _spy(files, **kwargs):
        calls.append(list(files))
        return transfer_book_files(files, **kwargs)

    with patch("shelfmark.download.postprocess.pipeline.transfer_book_files", _spy):
        yield calls


def _assert_copy_removed(dirs, transferred, original: Path, original_bytes: bytes) -> None:
    [[copy]] = transferred
    assert copy != original
    assert dirs["tmp"] in copy.parents
    assert not copy.exists()
    assert list(dirs["tmp"].iterdir()) == []
    assert original.read_bytes() == original_bytes


def test_the_copy_is_removed_when_the_transfer_returns_an_error(dirs, transferred):
    original, original_bytes, task = _torrent(dirs, "torrent-error")

    # The real transfer reports "No book files found" when nothing is left to deliver.
    with patch("shelfmark.download.postprocess.transfer.drop_ignored_files", return_value=[]):
        result, statuses = _process(original, task, dirs["tmp"], _config(dirs["ingest"]))

    assert result is None
    assert statuses[-1] == ("error", "No book files found")
    _assert_copy_removed(dirs, transferred, original, original_bytes)


def test_the_copy_is_removed_when_the_transfer_raises(dirs, transferred):
    original, original_bytes, task = _torrent(dirs, "torrent-raise")

    with (
        patch(
            "shelfmark.download.postprocess.transfer.atomic_copy",
            side_effect=OSError("disk full"),
        ),
        pytest.raises(OSError, match="disk full"),
    ):
        _process(original, task, dirs["tmp"], _config(dirs["ingest"]))

    _assert_copy_removed(dirs, transferred, original, original_bytes)


def test_the_copy_is_removed_when_the_custom_script_fails(dirs, transferred, tmp_path):
    original, original_bytes, task = _torrent(dirs, "torrent-script")

    result, _ = _process(
        original,
        task,
        dirs["tmp"],
        _config(dirs["ingest"]),
        custom_script=str(tmp_path / "missing-script.sh"),
    )

    assert result is None
    _assert_copy_removed(dirs, transferred, original, original_bytes)


def test_the_copy_is_removed_on_cancel(dirs):
    from shelfmark.download.postprocess import embed_identifiers

    original, original_bytes, task = _torrent(dirs, "torrent-cancel")
    cancel = Event()
    written: list[Path] = []
    real_embed = embed_identifiers.embed_identifiers_in_epub

    def _embed_then_cancel(source, target, **kwargs):
        written.append(target)
        changed = real_embed(source, target, **kwargs)
        cancel.set()
        return changed

    with patch.object(embed_identifiers, "embed_identifiers_in_epub", _embed_then_cancel):
        result, _ = _process(
            original, task, dirs["tmp"], _config(dirs["ingest"]), cancel_flag=cancel
        )

    assert result is None
    assert list(dirs["ingest"].iterdir()) == []
    _assert_copy_removed(dirs, [written], original, original_bytes)


def test_the_copy_of_a_read_only_client_file_is_still_removed(dirs, transferred):
    original, original_bytes, task = _torrent(dirs, "torrent-readonly")
    original.chmod(0o444)
    result = None
    try:
        result, _ = _process(original, task, dirs["tmp"], _config(dirs["ingest"]))

        assert result is not None
        assert HARDCOVER_LINE in _opf(Path(result))
        _assert_copy_removed(dirs, transferred, original, original_bytes)
    finally:
        original.chmod(0o644)
        if result:
            Path(result).chmod(0o644)
