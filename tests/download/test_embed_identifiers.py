"""Writing a request's Hardcover id and ISBN into a downloaded EPUB."""

from __future__ import annotations

import logging
import struct
import zipfile
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock, patch

import pytest
from defusedxml import ElementTree

from shelfmark.core.models import DownloadTask

OPF_NS = "http://www.idpf.org/2007/opf"
DC_NS = "http://purl.org/dc/elements/1.1/"
MODULE = "shelfmark.download.postprocess.embed_identifiers"

CONTAINER = """<?xml version="1.0"?>
<container version="1.0" xmlns="urn:oasis:names:tc:opendocument:xmlns:container">
  <rootfiles>
    <rootfile full-path="{path}" media-type="application/oebps-package+xml"/>
  </rootfiles>
</container>
"""

UID = "urn:uuid:0f1e2d3c-4b5a-6978-8796-a5b4c3d2e1f0"


def opf_v2(extra: str = "") -> str:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="2.0" unique-identifier="BookId">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/" xmlns:opf="http://www.idpf.org/2007/opf">
    <dc:title>The Way of Kings</dc:title>
    <dc:creator opf:role="aut">Brandon Sanderson</dc:creator>
    <dc:language>en</dc:language>
    <dc:identifier id="BookId" opf:scheme="UUID">{UID}</dc:identifier>{extra}
  </metadata>
  <manifest>
    <item id="c1" href="c1.xhtml" media-type="application/xhtml+xml"/>
  </manifest>
  <spine>
    <itemref idref="c1"/>
  </spine>
</package>
"""


def opf_v3(extra: str = "") -> str:
    return f"""<?xml version="1.0" encoding="UTF-8"?>
<package xmlns="http://www.idpf.org/2007/opf" version="3.0" unique-identifier="BookId">
  <metadata xmlns:dc="http://purl.org/dc/elements/1.1/">
    <dc:title>The Way of Kings</dc:title>
    <dc:creator>Brandon Sanderson</dc:creator>
    <dc:language>en</dc:language>
    <dc:identifier id="BookId">{UID}</dc:identifier>{extra}
    <meta property="dcterms:modified">2020-01-01T00:00:00Z</meta>
  </metadata>
  <manifest>
    <item id="c1" href="c1.xhtml" media-type="application/xhtml+xml"/>
  </manifest>
  <spine>
    <itemref idref="c1"/>
  </spine>
</package>
"""


V2_HARDCOVER_LINE = '    <dc:identifier opf:scheme="hardcover-id">12345</dc:identifier>\n'
V2_ISBN_LINE = '    <dc:identifier opf:scheme="ISBN">9780765326355</dc:identifier>\n'
V3_HARDCOVER_LINE = "    <dc:identifier>hardcover-id:12345</dc:identifier>\n"
V3_ISBN_LINE = "    <dc:identifier>isbn:9780765326355</dc:identifier>\n"

XHTML = b'<?xml version="1.0" encoding="UTF-8"?>\n<html xmlns="http://www.w3.org/1999/xhtml"><body><p>Hi</p></body></html>\n'
CUSTOM_EXTRA = b"\xfe\xca\x02\x00ok"


def build_epub(
    path: Path,
    opf: str | bytes,
    *,
    opf_path: str = "OEBPS/content.opf",
    container: str | bytes | None = None,
    mimetype: str | None = "first",
    extra_entries: list[tuple[str, bytes]] | None = None,
) -> Path:
    """Build an EPUB with entries that exercise every attribute the rewrite must keep."""
    opf_bytes = opf.encode("utf-8") if isinstance(opf, str) else opf
    if container is None:
        container = CONTAINER.format(path=opf_path)
    container_bytes = container.encode("utf-8") if isinstance(container, str) else container

    def _mimetype(zf: zipfile.ZipFile) -> None:
        info = zipfile.ZipInfo("mimetype", date_time=(2020, 1, 2, 3, 4, 6))
        zf.writestr(info, b"application/epub+zip", compress_type=zipfile.ZIP_STORED)

    with zipfile.ZipFile(path, "w") as zf:
        if mimetype == "first":
            _mimetype(zf)
        zf.writestr(
            zipfile.ZipInfo("META-INF/container.xml", date_time=(2020, 1, 2, 3, 4, 8)),
            container_bytes,
            compress_type=zipfile.ZIP_DEFLATED,
        )
        opf_info = zipfile.ZipInfo(opf_path, date_time=(2021, 5, 6, 7, 8, 10))
        zf.writestr(opf_info, opf_bytes, compress_type=zipfile.ZIP_DEFLATED)

        chapter = zipfile.ZipInfo("OEBPS/c1.xhtml", date_time=(2019, 11, 12, 13, 14, 16))
        chapter.comment = b"chapter one"
        chapter.external_attr = 0o100644 << 16
        chapter.extra = CUSTOM_EXTRA
        zf.writestr(chapter, XHTML, compress_type=zipfile.ZIP_DEFLATED)

        image = zipfile.ZipInfo("OEBPS/cover.jpg", date_time=(2018, 3, 4, 5, 6, 8))
        image.external_attr = 0o100600 << 16
        zf.writestr(
            image, b"\xff\xd8\xff" + bytes(range(256)) * 4, compress_type=zipfile.ZIP_STORED
        )

        for name, data in extra_entries or []:
            zf.writestr(zipfile.ZipInfo(name, date_time=(2020, 1, 1, 0, 0, 0)), data)

        if mimetype == "last":
            _mimetype(zf)
        zf.comment = b"archive comment"
    return path


def snapshot(path: Path) -> list[dict[str, object]]:
    with zipfile.ZipFile(path) as zf:
        return [
            {
                "name": info.filename,
                "compress_type": info.compress_type,
                "date_time": info.date_time,
                "external_attr": info.external_attr,
                "comment": info.comment,
                "extra": info.extra,
                "data": zf.read(info),
            }
            for info in zf.infolist()
        ]


def read_member(path: Path, name: str) -> bytes:
    with zipfile.ZipFile(path) as zf:
        return zf.read(name)


def identifiers(opf: bytes) -> list[tuple[str | None, str, str | None]]:
    root = ElementTree.fromstring(opf)
    metadata = root.find(f"{{{OPF_NS}}}metadata")
    assert metadata is not None
    return [
        (el.get(f"{{{OPF_NS}}}scheme"), (el.text or "").strip(), el.get("id"))
        for el in metadata.findall(f"{{{DC_NS}}}identifier")
    ]


def embed(source: Path, target: Path, *, hardcover_id: str = "12345", isbn: str | None = None):
    from shelfmark.download.postprocess.embed_identifiers import embed_identifiers_in_epub

    return embed_identifiers_in_epub(source, target, hardcover_id=hardcover_id, isbn=isbn)


def assert_entries_kept(before: Path, after: Path, opf_path: str = "OEBPS/content.opf") -> None:
    """Every entry but the OPF is byte-identical, in the same order, with the same attributes."""
    old, new = snapshot(before), snapshot(after)
    assert [e["name"] for e in new] == [e["name"] for e in old]
    assert new[0]["name"] == "mimetype"
    assert new[0]["compress_type"] == zipfile.ZIP_STORED
    for old_entry, new_entry in zip(old, new, strict=True):
        if old_entry["name"] == opf_path:
            assert new_entry["compress_type"] == old_entry["compress_type"]
            assert new_entry["date_time"] == old_entry["date_time"]
            continue
        if old_entry["name"] == "mimetype":
            assert new_entry["data"] == old_entry["data"]
            continue
        assert new_entry == old_entry
    with zipfile.ZipFile(before) as zb, zipfile.ZipFile(after) as za:
        assert za.comment == zb.comment
        assert za.testzip() is None


@pytest.fixture
def module_log():
    """Collect records from the module logger (setup_logger loggers bypass caplog)."""
    from shelfmark.download.postprocess import embed_identifiers

    records: list[logging.LogRecord] = []

    class _Capture(logging.Handler):
        def emit(self, record: logging.LogRecord) -> None:
            records.append(record)

    handler = _Capture(level=logging.DEBUG)
    logger = embed_identifiers.logger
    previous_level = logger.level
    # The logger is not registered with the logging manager, so setLevel does not reset
    # its isEnabledFor cache; an earlier test may have cached DEBUG as disabled.
    logger.setLevel(logging.DEBUG)
    logger._cache.clear()
    logger.addHandler(handler)
    yield records
    logger.removeHandler(handler)
    logger.setLevel(previous_level)
    logger._cache.clear()


def messages(records: list[logging.LogRecord], level: int) -> list[str]:
    return [r.getMessage() for r in records if r.levelno == level]


# --- the pure EPUB core -------------------------------------------------------------


def test_an_epub2_package_gets_one_hardcover_id_in_the_scheme_form_and_nothing_else_changes(
    tmp_path,
):
    source = build_epub(tmp_path / "book.epub", opf_v2())
    original = source.read_bytes()
    target = tmp_path / "out.epub"

    assert embed(source, target) is True

    assert source.read_bytes() == original
    new_opf = read_member(target, "OEBPS/content.opf")
    old_opf = read_member(source, "OEBPS/content.opf")
    assert new_opf == old_opf.replace(
        b"  </metadata>", V2_HARDCOVER_LINE.encode() + b"  </metadata>"
    )
    ids = identifiers(new_opf)
    assert [i for i in ids if i[0] == "hardcover-id"] == [("hardcover-id", "12345", None)]
    assert ids[0] == ("UUID", UID, "BookId")
    assert_entries_kept(source, target)


def test_an_epub3_package_gets_the_prefixed_value_form_calibre_reads(tmp_path):
    source = build_epub(tmp_path / "book.epub", opf_v3())
    target = tmp_path / "out.epub"

    assert embed(source, target, isbn="9780765326355") is True

    old_opf = read_member(source, "OEBPS/content.opf")
    new_opf = read_member(target, "OEBPS/content.opf")
    assert new_opf == old_opf.replace(
        b"  </metadata>",
        (V3_HARDCOVER_LINE + V3_ISBN_LINE).encode() + b"  </metadata>",
    )
    assert b"opf:scheme" not in new_opf
    ids = identifiers(new_opf)
    assert ids == [
        (None, UID, "BookId"),
        (None, "hardcover-id:12345", None),
        (None, "isbn:9780765326355", None),
    ]
    assert_entries_kept(source, target)


def test_an_epub2_package_gets_the_isbn_in_the_scheme_form(tmp_path):
    source = build_epub(tmp_path / "book.epub", opf_v2())
    target = tmp_path / "out.epub"

    assert embed(source, target, isbn="9780765326355") is True

    old_opf = read_member(source, "OEBPS/content.opf")
    assert read_member(target, "OEBPS/content.opf") == old_opf.replace(
        b"  </metadata>", (V2_HARDCOVER_LINE + V2_ISBN_LINE).encode() + b"  </metadata>"
    )


@pytest.mark.parametrize(
    ("opf", "existing", "expected"),
    [
        (
            opf_v2,
            '\n    <dc:identifier opf:scheme="hardcover-id">999</dc:identifier>',
            '\n    <dc:identifier opf:scheme="hardcover-id">12345</dc:identifier>',
        ),
        (
            opf_v2,
            '\n    <dc:identifier opf:scheme="HARDCOVER-ID"> 999 </dc:identifier>',
            '\n    <dc:identifier opf:scheme="HARDCOVER-ID">12345</dc:identifier>',
        ),
        (
            opf_v3,
            "\n    <dc:identifier>hardcover-id:999</dc:identifier>",
            "\n    <dc:identifier>hardcover-id:12345</dc:identifier>",
        ),
    ],
)
def test_an_existing_hardcover_id_with_another_value_is_replaced_in_place(
    tmp_path, opf, existing, expected
):
    source = build_epub(tmp_path / "book.epub", opf(existing))
    target = tmp_path / "out.epub"

    assert embed(source, target) is True

    assert read_member(target, "OEBPS/content.opf") == opf(expected).encode()


@pytest.mark.parametrize(
    ("opf", "existing"),
    [
        (opf_v2, '\n    <dc:identifier opf:scheme="hardcover-id">12345</dc:identifier>'),
        (opf_v3, "\n    <dc:identifier>hardcover-id:12345</dc:identifier>"),
    ],
)
def test_the_same_hardcover_id_is_not_duplicated_and_the_file_is_not_rewritten(
    tmp_path, opf, existing
):
    source = build_epub(tmp_path / "book.epub", opf(existing))
    target = tmp_path / "out.epub"

    assert embed(source, target) is False

    assert not target.exists()


V2_UID_LINE = f'<dc:identifier id="BookId" opf:scheme="UUID">{UID}</dc:identifier>'
V2_UID_HARDCOVER_LINE = '<dc:identifier id="BookId" opf:scheme="hardcover-id">999</dc:identifier>'
V3_UID_LINE = f'<dc:identifier id="BookId">{UID}</dc:identifier>'
V3_UID_HARDCOVER_LINE = '<dc:identifier id="BookId">hardcover-id:999</dc:identifier>'


def test_an_epub2_whose_unique_identifier_is_another_hardcover_id_gets_the_requests_id_last(
    tmp_path,
):
    # Calibre keeps the last hardcover-id of an EPUB 2 package, so ours goes after it.
    opf = opf_v2().replace(V2_UID_LINE, V2_UID_HARDCOVER_LINE)
    source = build_epub(tmp_path / "book.epub", opf)
    target = tmp_path / "out.epub"

    assert embed(source, target, isbn="9780765326355") is True

    new_opf = read_member(target, "OEBPS/content.opf")
    assert new_opf == opf.encode().replace(
        b"  </metadata>", (V2_HARDCOVER_LINE + V2_ISBN_LINE).encode() + b"  </metadata>"
    )
    assert b'unique-identifier="BookId"' in new_opf
    assert identifiers(new_opf) == [
        ("hardcover-id", "999", "BookId"),
        ("hardcover-id", "12345", None),
        ("ISBN", "9780765326355", None),
    ]


def test_an_epub3_whose_unique_identifier_is_another_hardcover_id_gets_the_requests_id_first(
    tmp_path,
):
    # Calibre keeps the first hardcover-id of an EPUB 3 package, so ours goes before it.
    opf = opf_v3().replace(V3_UID_LINE, V3_UID_HARDCOVER_LINE)
    source = build_epub(tmp_path / "book.epub", opf)
    target = tmp_path / "out.epub"

    assert embed(source, target, isbn="9780765326355") is True

    new_opf = read_member(target, "OEBPS/content.opf")
    assert new_opf == opf.encode().replace(
        V3_UID_HARDCOVER_LINE.encode(),
        V3_HARDCOVER_LINE.strip().encode() + b"\n    " + V3_UID_HARDCOVER_LINE.encode(),
    ).replace(b"  </metadata>", V3_ISBN_LINE.encode() + b"  </metadata>")
    assert b'unique-identifier="BookId"' in new_opf
    assert identifiers(new_opf) == [
        (None, "hardcover-id:12345", None),
        (None, "hardcover-id:999", "BookId"),
        (None, "isbn:9780765326355", None),
    ]


def test_an_epub3_hardcover_unique_identifier_sharing_a_line_gets_ours_inline_before_it(
    tmp_path,
):
    opf = opf_v3().replace(
        f"<dc:language>en</dc:language>\n    {V3_UID_LINE}",
        f"<dc:language>en</dc:language>{V3_UID_HARDCOVER_LINE}",
    )
    source = build_epub(tmp_path / "book.epub", opf)
    target = tmp_path / "out.epub"

    assert embed(source, target) is True

    assert read_member(target, "OEBPS/content.opf") == opf.encode().replace(
        V3_UID_HARDCOVER_LINE.encode(),
        V3_HARDCOVER_LINE.strip().encode() + V3_UID_HARDCOVER_LINE.encode(),
    )


@pytest.mark.parametrize(
    ("opf", "uid_line"),
    [
        (opf_v2().replace(V2_UID_LINE, V2_UID_HARDCOVER_LINE), V2_UID_HARDCOVER_LINE),
        (opf_v3().replace(V3_UID_LINE, V3_UID_HARDCOVER_LINE), V3_UID_HARDCOVER_LINE),
    ],
    ids=["epub2", "epub3"],
)
def test_a_hardcover_unique_identifier_warning_names_the_bare_ids(
    tmp_path, module_log, opf, uid_line
):
    source = build_epub(tmp_path / "book.epub", opf)

    assert embed(source, tmp_path / "out.epub") is True

    assert messages(module_log, logging.WARNING) == [
        "The EPUB's unique identifier is Hardcover id 999; the request's 12345 is written "
        "so that it is the one Calibre keeps"
    ]
    assert uid_line.encode() in read_member(tmp_path / "out.epub", "OEBPS/content.opf")


@pytest.mark.parametrize(
    "existing_isbn",
    [
        '<dc:identifier opf:scheme="ISBN">9780000000002</dc:identifier>',
        '<dc:identifier opf:scheme="isbn">9780000000002</dc:identifier>',
        "<dc:identifier>urn:isbn:9780000000002</dc:identifier>",
        "<dc:identifier>URN:ISBN:9780000000002</dc:identifier>",
        "<dc:identifier>isbn:9780000000002</dc:identifier>",
    ],
)
def test_no_isbn_is_added_when_the_opf_already_has_one_in_any_recognised_form(
    tmp_path, existing_isbn
):
    source = build_epub(tmp_path / "book.epub", opf_v2(f"\n    {existing_isbn}"))
    target = tmp_path / "out.epub"

    assert embed(source, target, isbn="9780765326355") is True

    new_opf = read_member(target, "OEBPS/content.opf")
    assert b"9780765326355" not in new_opf
    assert new_opf.count(b"hardcover-id") == 1


def test_an_isbn_used_as_the_unique_identifier_counts_as_present(tmp_path):
    opf = opf_v2().replace(f'opf:scheme="UUID">{UID}<', 'opf:scheme="ISBN">9780000000002<')
    source = build_epub(tmp_path / "book.epub", opf)
    target = tmp_path / "out.epub"

    assert embed(source, target, isbn="9780765326355") is True

    assert b"9780765326355" not in read_member(target, "OEBPS/content.opf")


def test_the_opf_at_the_archive_root_is_found_through_the_container(tmp_path):
    source = build_epub(tmp_path / "book.epub", opf_v2(), opf_path="content.opf")
    target = tmp_path / "out.epub"

    assert embed(source, target) is True

    assert b"hardcover-id" in read_member(target, "content.opf")
    assert_entries_kept(source, target, opf_path="content.opf")


def test_a_dublin_core_prefix_other_than_dc_is_reused(tmp_path):
    opf = (
        opf_v2()
        .replace(
            'xmlns:dc="http://purl.org/dc/elements/1.1/"',
            'xmlns:d="http://purl.org/dc/elements/1.1/"',
        )
        .replace("<dc:", "<d:")
        .replace("</dc:", "</d:")
    )
    source = build_epub(tmp_path / "book.epub", opf)
    target = tmp_path / "out.epub"

    assert embed(source, target) is True

    assert (
        read_member(target, "OEBPS/content.opf")
        == opf.replace(
            "  </metadata>",
            '    <d:identifier opf:scheme="hardcover-id">12345</d:identifier>\n  </metadata>',
        ).encode()
    )


def test_a_metadata_block_with_dublin_core_as_its_default_namespace(tmp_path):
    opf = """<?xml version="1.0" encoding="UTF-8"?>
<opf:package xmlns:opf="http://www.idpf.org/2007/opf" version="2.0" unique-identifier="BookId">
  <opf:metadata xmlns="http://purl.org/dc/elements/1.1/">
    <title>The Way of Kings</title>
    <language>en</language>
    <identifier id="BookId">urn:uuid:1</identifier>
  </opf:metadata>
  <opf:manifest/>
  <opf:spine/>
</opf:package>
"""
    source = build_epub(tmp_path / "book.epub", opf)
    target = tmp_path / "out.epub"

    assert embed(source, target) is True

    new_opf = read_member(target, "OEBPS/content.opf")
    assert (
        new_opf
        == opf.replace(
            "  </opf:metadata>",
            '    <identifier opf:scheme="hardcover-id">12345</identifier>\n  </opf:metadata>',
        ).encode()
    )
    assert identifiers(new_opf)[-1] == ("hardcover-id", "12345", None)


def test_an_epub2_opf_without_an_opf_prefix_declares_it_on_the_new_element(tmp_path):
    opf = (
        opf_v2()
        .replace(' xmlns:opf="http://www.idpf.org/2007/opf"', "")
        .replace(' opf:role="aut"', "")
        .replace(' opf:scheme="UUID"', "")
    )
    source = build_epub(tmp_path / "book.epub", opf)
    target = tmp_path / "out.epub"

    assert embed(source, target) is True

    new_opf = read_member(target, "OEBPS/content.opf")
    assert (
        new_opf
        == opf.replace(
            "  </metadata>",
            '    <dc:identifier xmlns:opf="http://www.idpf.org/2007/opf" opf:scheme="hardcover-id">'
            "12345</dc:identifier>\n  </metadata>",
        ).encode()
    )
    assert identifiers(new_opf)[-1] == ("hardcover-id", "12345", None)


def test_a_utf8_bom_is_kept(tmp_path):
    opf = b"\xef\xbb\xbf" + opf_v2().encode()
    source = build_epub(tmp_path / "book.epub", opf)
    target = tmp_path / "out.epub"

    assert embed(source, target) is True

    new_opf = read_member(target, "OEBPS/content.opf")
    assert new_opf.startswith(b"\xef\xbb\xbf<?xml")
    assert new_opf == opf.replace(b"  </metadata>", V2_HARDCOVER_LINE.encode() + b"  </metadata>")


def test_a_non_utf8_declared_encoding_is_kept_byte_for_byte(tmp_path):
    opf = (
        opf_v2()
        .replace('encoding="UTF-8"', 'encoding="ISO-8859-1"')
        .replace("The Way of Kings", "Le Chemin des Rois été")
        .encode("latin-1")
    )
    source = build_epub(tmp_path / "book.epub", opf)
    target = tmp_path / "out.epub"

    assert embed(source, target) is True

    new_opf = read_member(target, "OEBPS/content.opf")
    assert new_opf == opf.replace(b"  </metadata>", V2_HARDCOVER_LINE.encode() + b"  </metadata>")
    assert b"\xe9t\xe9" in new_opf


def test_comments_crlf_line_endings_and_unusual_whitespace_are_kept(tmp_path):
    opf = (
        '<?xml version="1.0"  encoding="UTF-8" ?>\r\n'
        "<!-- produced by hand -->\r\n"
        '<package   xmlns="http://www.idpf.org/2007/opf" version="2.0"\r\n'
        '         unique-identifier="BookId">\r\n'
        '\t<metadata xmlns:dc="http://purl.org/dc/elements/1.1/"\r\n'
        '\t          xmlns:opf="http://www.idpf.org/2007/opf">\r\n'
        "\t\t<!-- the title -->\r\n"
        "\t\t<dc:title>T</dc:title>\r\n"
        '\t\t<dc:identifier id="BookId">urn:uuid:1</dc:identifier>\r\n'
        "\t</metadata>\r\n"
        "\t<manifest/>\r\n"
        "\t<spine/>\r\n"
        "</package>\r\n"
    )
    source = build_epub(tmp_path / "book.epub", opf)
    target = tmp_path / "out.epub"

    assert embed(source, target) is True

    assert (
        read_member(target, "OEBPS/content.opf")
        == opf.replace(
            "\t</metadata>",
            '\t\t<dc:identifier opf:scheme="hardcover-id">12345</dc:identifier>\r\n\t</metadata>',
        ).encode()
    )


def test_a_metadata_block_on_one_line_gets_the_identifier_without_new_whitespace(tmp_path):
    opf = opf_v2().replace(
        f'opf:scheme="UUID">{UID}</dc:identifier>\n  </metadata>',
        f'opf:scheme="UUID">{UID}</dc:identifier></metadata>',
    )
    source = build_epub(tmp_path / "book.epub", opf)
    target = tmp_path / "out.epub"

    assert embed(source, target) is True

    assert (
        read_member(target, "OEBPS/content.opf")
        == opf.replace(
            "</metadata>",
            '<dc:identifier opf:scheme="hardcover-id">12345</dc:identifier></metadata>',
        ).encode()
    )


def test_a_mimetype_entry_that_was_compressed_is_written_first_and_stored(tmp_path):
    source = tmp_path / "book.epub"
    with zipfile.ZipFile(source, "w") as zf:
        zf.writestr("mimetype", b"application/epub+zip", compress_type=zipfile.ZIP_DEFLATED)
        zf.writestr("META-INF/container.xml", CONTAINER.format(path="content.opf"))
        zf.writestr("content.opf", opf_v2())
    target = tmp_path / "out.epub"

    assert embed(source, target) is True

    with zipfile.ZipFile(target) as zf:
        first = zf.infolist()[0]
        assert first.filename == "mimetype"
        assert first.compress_type == zipfile.ZIP_STORED
        assert zf.read(first) == b"application/epub+zip"


def test_fonts_obfuscated_through_encryption_xml_are_copied_through_untouched(tmp_path):
    encryption = b"""<?xml version="1.0"?>
<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container"
            xmlns:enc="http://www.w3.org/2001/04/xmlenc#">
  <enc:EncryptedData>
    <enc:EncryptionMethod Algorithm="http://www.idpf.org/2008/embedding"/>
    <enc:CipherData><enc:CipherReference URI="OEBPS/fonts/f.otf"/></enc:CipherData>
  </enc:EncryptedData>
</encryption>
"""
    font = bytes(range(256)) * 8
    source = build_epub(
        tmp_path / "book.epub",
        opf_v2(),
        extra_entries=[("META-INF/encryption.xml", encryption), ("OEBPS/fonts/f.otf", font)],
    )
    target = tmp_path / "out.epub"

    assert embed(source, target) is True

    assert read_member(target, "OEBPS/fonts/f.otf") == font
    assert_entries_kept(source, target)


# --- entry names, at the byte level -------------------------------------------------

UTF8_FLAG = 0x800
CENTRAL_RECORD = struct.Struct("<4s4B4HL2L5H2L")
LOCAL_HEADER = struct.Struct("<4s2B4HL2L2H")


def _central_records(data: bytes) -> list[tuple[int, int, bytes, int]]:
    """(record offset, flags, raw name, local header offset), read without zipfile."""
    end = data.rfind(b"PK\x05\x06")
    count, _size, offset = struct.unpack("<HII", data[end + 10 : end + 20])
    records = []
    for _ in range(count):
        fields = CENTRAL_RECORD.unpack_from(data, offset)
        assert fields[0] == b"PK\x01\x02"
        name_length, extra_length, comment_length = fields[12:15]
        name = data[offset + CENTRAL_RECORD.size : offset + CENTRAL_RECORD.size + name_length]
        records.append((offset, fields[5], name, fields[18]))
        offset += CENTRAL_RECORD.size + name_length + extra_length + comment_length
    return records


def raw_names(path: Path) -> list[tuple[bytes, bool]]:
    """Each entry's name bytes and UTF-8 flag, from the central directory."""
    return [
        (name, bool(flags & UTF8_FLAG)) for _, flags, name, _ in _central_records(path.read_bytes())
    ]


def local_names(path: Path) -> list[tuple[bytes, bool]]:
    """Each entry's name bytes and UTF-8 flag, from its local file header."""
    data = path.read_bytes()
    names = []
    for _, _, _, local in _central_records(data):
        fields = LOCAL_HEADER.unpack_from(data, local)
        assert fields[0] == b"PK\x03\x04"
        start = local + LOCAL_HEADER.size
        names.append((data[start : start + fields[10]], bool(fields[3] & UTF8_FLAG)))
    return names


def patch_entry_name(path: Path, old: bytes, new: bytes, *, utf8_flag: bool) -> None:
    """Store an entry's name as ``new`` bytes with the flag as given, as other tools do.

    zipfile itself always writes non-ASCII names as UTF-8 with the flag set, so
    archives from other tools are reproduced by patching the bytes it wrote.
    """
    assert len(old) == len(new)
    data = bytearray(path.read_bytes())
    found = False
    for offset, flags, name, local in _central_records(bytes(data)):
        if name != old:
            continue
        found = True
        flags = (flags | UTF8_FLAG) if utf8_flag else (flags & ~UTF8_FLAG)
        struct.pack_into("<H", data, offset + 8, flags)
        data[offset + CENTRAL_RECORD.size : offset + CENTRAL_RECORD.size + len(new)] = new
        local_flags = struct.unpack_from("<H", data, local + 6)[0]
        local_flags = (local_flags | UTF8_FLAG) if utf8_flag else (local_flags & ~UTF8_FLAG)
        struct.pack_into("<H", data, local + 6, local_flags)
        assert data[local + LOCAL_HEADER.size : local + LOCAL_HEADER.size + len(old)] == old
        data[local + LOCAL_HEADER.size : local + LOCAL_HEADER.size + len(new)] = new
    assert found, old
    path.write_bytes(bytes(data))


def entry_contents(path: Path) -> list[bytes]:
    with zipfile.ZipFile(path) as zf:
        return [zf.read(info) for info in zf.infolist()]


def assert_names_kept_byte_for_byte(source: Path, target: Path) -> None:
    assert raw_names(target) == raw_names(source)
    assert local_names(target) == local_names(source)
    old, new = entry_contents(source), entry_contents(target)
    opf_index = [name for name, _ in raw_names(source)].index(b"OEBPS/content.opf")
    del old[opf_index], new[opf_index]
    assert new == old


CAFE_UTF8 = "café".encode()  # 5 bytes
CHAPTER_UTF8 = "第一章".encode()  # 9 bytes


def _epub_with_flagless_utf8_names(path: Path) -> Path:
    """Chapter names stored as UTF-8 bytes with the UTF-8 flag clear."""
    build_epub(
        path,
        opf_v2(),
        extra_entries=[
            ("OEBPS/cafeX.xhtml", b"<p>accented</p>"),
            ("OEBPS/chapterXX.xhtml", b"<p>cjk</p>"),
        ],
    )
    patch_entry_name(path, b"OEBPS/cafeX.xhtml", b"OEBPS/" + CAFE_UTF8 + b".xhtml", utf8_flag=False)
    patch_entry_name(
        path, b"OEBPS/chapterXX.xhtml", b"OEBPS/" + CHAPTER_UTF8 + b".xhtml", utf8_flag=False
    )
    return path


def test_entry_names_stored_as_utf8_without_the_flag_survive_the_rewrite_byte_for_byte(tmp_path):
    source = _epub_with_flagless_utf8_names(tmp_path / "book.epub")
    assert (b"OEBPS/" + CAFE_UTF8 + b".xhtml", False) in raw_names(source)
    with zipfile.ZipFile(source) as zf:
        # zipfile reads such a name as cp437, which is how the rewrite used to break it.
        assert "OEBPS/caf├⌐.xhtml" in zf.namelist()
    target = tmp_path / "out.epub"

    assert embed(source, target) is True

    assert_names_kept_byte_for_byte(source, target)
    assert b"hardcover-id" in read_member(target, "OEBPS/content.opf")


def test_entry_names_with_the_utf8_flag_survive_the_rewrite_byte_for_byte(tmp_path):
    source = build_epub(
        tmp_path / "book.epub",
        opf_v2(),
        extra_entries=[
            ("OEBPS/café.xhtml", b"<p>accented</p>"),
            ("OEBPS/第一章.xhtml", b"<p>cjk</p>"),
        ],
    )
    # Some tools set the flag on every name, ASCII ones included.
    patch_entry_name(source, b"OEBPS/c1.xhtml", b"OEBPS/c1.xhtml", utf8_flag=True)
    names = raw_names(source)
    assert (b"OEBPS/" + CAFE_UTF8 + b".xhtml", True) in names
    assert (b"OEBPS/" + CHAPTER_UTF8 + b".xhtml", True) in names
    assert (b"OEBPS/c1.xhtml", True) in names
    target = tmp_path / "out.epub"

    assert embed(source, target) is True

    assert_names_kept_byte_for_byte(source, target)


def test_a_cp437_entry_name_survives_or_is_left_alone(tmp_path):
    # 0x82 is "é" in cp437 and is not valid UTF-8.
    source = build_epub(
        tmp_path / "book.epub", opf_v2(), extra_entries=[("OEBPS/cafX.xhtml", b"<p>dos</p>")]
    )
    patch_entry_name(source, b"OEBPS/cafX.xhtml", b"OEBPS/caf\x82.xhtml", utf8_flag=False)
    target = tmp_path / "out.epub"

    assert embed(source, target) is True

    assert (b"OEBPS/caf\x82.xhtml", False) in raw_names(target)
    assert_names_kept_byte_for_byte(source, target)


def test_a_rewrite_that_would_change_an_entry_name_is_refused_and_writes_nothing(
    tmp_path, monkeypatch
):
    from shelfmark.download.postprocess import embed_identifiers

    # Put zipfile's own name encoding back: the check after writing must catch it.
    monkeypatch.setattr(
        embed_identifiers._RawNameZipInfo,
        "_encodeFilenameFlags",
        zipfile.ZipInfo._encodeFilenameFlags,
    )
    source = _epub_with_flagless_utf8_names(tmp_path / "book.epub")
    original = source.read_bytes()
    target = tmp_path / "out.epub"

    with pytest.raises(embed_identifiers.EpubRejectedError, match="entry names"):
        embed(source, target)

    assert not target.exists()
    assert source.read_bytes() == original


# --- corrupt and hostile input ------------------------------------------------------


def _not_a_zip(path: Path) -> Path:
    path.write_bytes(b"this is not a zip file")
    return path


def _no_container(path: Path) -> Path:
    with zipfile.ZipFile(path, "w") as zf:
        zf.writestr(zipfile.ZipInfo("mimetype"), b"application/epub+zip")
        zf.writestr("OEBPS/content.opf", opf_v2())
    return path


def _missing_opf(path: Path) -> Path:
    return build_epub(path, opf_v2(), container=CONTAINER.format(path="OEBPS/missing.opf"))


def _malformed_opf(path: Path) -> Path:
    return build_epub(path, opf_v2().replace("</metadata>", "</metadata"))


def _no_metadata(path: Path) -> Path:
    opf = '<?xml version="1.0"?>\n<package xmlns="http://www.idpf.org/2007/opf" version="2.0"><manifest/></package>\n'
    return build_epub(path, opf)


def _no_mimetype(path: Path) -> Path:
    return build_epub(path, opf_v2(), mimetype=None)


def _misplaced_mimetype(path: Path) -> Path:
    return build_epub(path, opf_v2(), mimetype="last")


def _dotdot_member(path: Path) -> Path:
    return build_epub(path, opf_v2(), extra_entries=[("OEBPS/../../evil.txt", b"x")])


def _absolute_member(path: Path) -> Path:
    return build_epub(path, opf_v2(), extra_entries=[("/etc/evil.txt", b"x")])


def _oversized_opf(path: Path) -> Path:
    padding = "<!--" + "x" * (5 * 1024 * 1024 + 10) + "-->"
    return build_epub(path, opf_v2().replace("<manifest>", padding + "<manifest>"))


def _encrypted_opf(path: Path) -> Path:
    encryption = b"""<?xml version="1.0"?>
<encryption xmlns="urn:oasis:names:tc:opendocument:xmlns:container"
            xmlns:enc="http://www.w3.org/2001/04/xmlenc#">
  <enc:EncryptedData>
    <enc:CipherData><enc:CipherReference URI="OEBPS/content.opf"/></enc:CipherData>
  </enc:EncryptedData>
</encryption>
"""
    return build_epub(path, opf_v2(), extra_entries=[("META-INF/encryption.xml", encryption)])


def _entity_bomb(path: Path) -> Path:
    opf = (
        opf_v2()
        .replace(
            '<?xml version="1.0" encoding="UTF-8"?>\n',
            '<?xml version="1.0" encoding="UTF-8"?>\n<!DOCTYPE package [\n'
            '<!ENTITY a "aaaaaaaaaa">\n<!ENTITY b "&a;&a;&a;&a;&a;&a;&a;&a;&a;&a;">\n'
            '<!ENTITY c "&b;&b;&b;&b;&b;&b;&b;&b;&b;&b;">\n]>\n',
        )
        .replace("The Way of Kings", "&c;")
    )
    return build_epub(path, opf)


def _external_entity(path: Path) -> Path:
    opf = (
        opf_v2()
        .replace(
            '<?xml version="1.0" encoding="UTF-8"?>\n',
            '<?xml version="1.0" encoding="UTF-8"?>\n'
            '<!DOCTYPE package [<!ENTITY ext SYSTEM "file:///etc/passwd">]>\n',
        )
        .replace("The Way of Kings", "&ext;")
    )
    return build_epub(path, opf)


def _utf16_opf(path: Path) -> Path:
    return build_epub(path, opf_v2().replace("UTF-8", "UTF-16").encode("utf-16"))


BROKEN_EPUBS = {
    "not a zip": _not_a_zip,
    "zip without container.xml": _no_container,
    "container pointing at a missing OPF": _missing_opf,
    "malformed OPF XML": _malformed_opf,
    "OPF without metadata": _no_metadata,
    "missing mimetype": _no_mimetype,
    "misplaced mimetype": _misplaced_mimetype,
    "member with ..": _dotdot_member,
    "member with an absolute path": _absolute_member,
    "oversized OPF": _oversized_opf,
    "encrypted OPF": _encrypted_opf,
    "entity bomb": _entity_bomb,
    "external entity": _external_entity,
    "UTF-16 OPF": _utf16_opf,
}


@pytest.mark.parametrize("kind", list(BROKEN_EPUBS))
def test_the_core_refuses_a_corrupt_or_hostile_epub_and_writes_nothing(tmp_path, kind):
    source = BROKEN_EPUBS[kind](tmp_path / "book.epub")
    original = source.read_bytes()
    target = tmp_path / "out.epub"

    from shelfmark.download.postprocess.embed_identifiers import EpubRejectedError

    with pytest.raises(EpubRejectedError):
        embed(source, target)

    assert source.read_bytes() == original
    assert not target.exists()


def test_an_epub_with_too_many_entries_is_refused(tmp_path, monkeypatch):
    from shelfmark.download.postprocess import embed_identifiers

    monkeypatch.setattr(embed_identifiers, "MAX_ZIP_ENTRIES", 5)
    source = build_epub(tmp_path / "book.epub", opf_v2(), extra_entries=[("a", b""), ("b", b"")])

    with pytest.raises(embed_identifiers.EpubRejectedError, match="entries"):
        embed(source, tmp_path / "out.epub")


# --- reading the request ------------------------------------------------------------


def _task(**overrides) -> DownloadTask:
    values = {
        "task_id": "task-1",
        "source": "direct_download",
        "title": "The Way of Kings",
        "author": "Brandon Sanderson",
        "format": "epub",
        "request_id": 7,
    }
    values.update(overrides)
    return DownloadTask(**values)


def _config(enabled: bool = True):
    values = {"EMBED_REQUEST_IDENTIFIERS": enabled}
    return SimpleNamespace(get=lambda key, default=None, **_kw: values.get(key, default))


def _request(**book_data):
    data = {"provider": "hardcover", "provider_id": "12345"}
    data.update(book_data)
    return {"id": 7, "book_data": data}


def _request_identifiers(task: DownloadTask, request, *, enabled: bool = True):
    from shelfmark.download.postprocess.embed_identifiers import request_identifiers

    loader = request if callable(request) else MagicMock(return_value=request)
    with (
        patch("shelfmark.core.config.config", _config(enabled)),
        patch(f"{MODULE}._load_request", loader),
    ):
        return request_identifiers(task), loader


def test_request_identifiers_returns_the_hardcover_id_and_prefers_isbn_13():
    ids, loader = _request_identifiers(
        _task(), _request(provider_id=" 12345 ", isbn_13="978-0-7653-2635-5", isbn_10="0765326353")
    )

    assert ids is not None
    assert ids.hardcover_id == "12345"
    assert ids.isbn == "9780765326355"
    loader.assert_called_once_with(7)


def test_request_identifiers_falls_back_to_isbn_10_and_accepts_an_x_check_digit():
    ids, _ = _request_identifiers(_task(), _request(isbn_13="", isbn_10="0-8044-2957-x"))

    assert ids is not None
    assert ids.isbn == "080442957X"


@pytest.mark.parametrize(
    "bad_isbn", ["12345", "97807653263550", "978076532635X", "isbn", "X765326353"]
)
def test_request_identifiers_drops_an_invalid_isbn_but_keeps_the_id(bad_isbn):
    ids, _ = _request_identifiers(_task(), _request(isbn_13=bad_isbn))

    assert ids is not None
    assert ids.isbn is None


def test_request_identifiers_accepts_an_integer_provider_id():
    ids, _ = _request_identifiers(_task(), _request(provider_id=12345))

    assert ids is not None
    assert ids.hardcover_id == "12345"


@pytest.mark.parametrize(
    ("case", "task_overrides", "request_row", "enabled"),
    [
        ("setting off", {}, _request(), False),
        ("no request_id", {"request_id": None}, _request(), True),
        ("request row missing", {}, None, True),
        ("provider not hardcover", {}, _request(provider="openlibrary"), True),
        ("no provider id", {}, _request(provider_id=None), True),
        ("non-numeric id", {}, _request(provider_id="abc"), True),
        ("id with inner spaces", {}, _request(provider_id="12 345"), True),
        ("id with markup", {}, _request(provider_id="1</dc:identifier><x>"), True),
        ("unicode digits", {}, _request(provider_id="١٢"), True),
        ("book_data not an object", {}, {"id": 7, "book_data": None}, True),
    ],
)
def test_request_identifiers_returns_none_when_there_is_nothing_safe_to_embed(
    case, task_overrides, request_row, enabled
):
    ids, _ = _request_identifiers(_task(**task_overrides), request_row, enabled=enabled)

    assert ids is None, case


def test_a_failure_reading_the_request_is_logged_and_returns_none(module_log):
    def _boom(_request_id):
        raise OSError("database is locked")

    ids, _ = _request_identifiers(_task(), _boom)

    assert ids is None
    assert any("database is locked" in m for m in messages(module_log, logging.WARNING))


def test_request_identifiers_reads_the_request_from_the_user_database(tmp_path, monkeypatch):
    from shelfmark.core.user_db import UserDB
    from shelfmark.download.postprocess.embed_identifiers import request_identifiers

    monkeypatch.setenv("CONFIG_DIR", str(tmp_path))
    user_db = UserDB(str(tmp_path / "users.db"))
    user_db.initialize()
    user = user_db.create_user(username="reader")
    request = user_db.create_request(
        user_id=user["id"],
        content_type="ebook",
        request_level="book",
        policy_mode="request_book",
        book_data={
            "title": "The Way of Kings",
            "author": "Brandon Sanderson",
            "provider": "hardcover",
            "provider_id": "386446",
            "isbn_13": "9780765326355",
        },
    )

    with patch("shelfmark.core.config.config", _config()):
        found = request_identifiers(_task(request_id=request["id"]))
        missing = request_identifiers(_task(request_id=request["id"] + 100))

    assert found is not None
    assert (found.hardcover_id, found.isbn) == ("386446", "9780765326355")
    assert missing is None


def test_reading_the_request_does_not_initialize_the_user_database(tmp_path, monkeypatch):
    """A read needs no schema setup or migration checks: the app did that at startup."""
    from shelfmark.core.user_db import UserDB
    from shelfmark.download.postprocess.embed_identifiers import request_identifiers

    monkeypatch.setenv("CONFIG_DIR", str(tmp_path))
    user_db = UserDB(str(tmp_path / "users.db"))
    user_db.initialize()
    user = user_db.create_user(username="reader")
    request = user_db.create_request(
        user_id=user["id"],
        content_type="ebook",
        request_level="book",
        policy_mode="request_book",
        book_data={"title": "T", "author": "A", "provider": "hardcover", "provider_id": "7"},
    )

    with (
        patch("shelfmark.core.config.config", _config()),
        patch.object(UserDB, "initialize", side_effect=AssertionError("initialize called")),
    ):
        found = request_identifiers(_task(request_id=request["id"]))

    assert found is not None
    assert found.hardcover_id == "7"


# --- the step called from the folder output ----------------------------------------


def _run_step(
    files: list[Path],
    task: DownloadTask,
    request=None,
    *,
    enabled: bool = True,
    tmp_dir: Path,
    staging_dirs: list[Path] | None = None,
):
    from shelfmark.download.postprocess.embed_identifiers import embed_request_identifiers

    request = _request() if request is None else request
    with (
        patch("shelfmark.core.config.config", _config(enabled)),
        patch(f"{MODULE}._load_request", MagicMock(return_value=request)),
        patch("shelfmark.config.env.TMP_DIR", tmp_dir),
    ):
        return embed_request_identifiers(
            files, task, organization_mode="rename", staging_dirs=staging_dirs or []
        )


@pytest.fixture
def workspace(tmp_path):
    tmp_dir = tmp_path / "tmp"
    tmp_dir.mkdir()
    return tmp_dir


def test_the_step_rewrites_shelfmarks_own_epub_in_place_and_logs_once(workspace, module_log):
    book = build_epub(workspace / "book.epub", opf_v2())

    result = _run_step([book], _task(), tmp_dir=workspace)

    assert result.files == [book]
    assert result.cleanup_paths == []
    assert result.substituted is False
    assert b"hardcover-id" in read_member(book, "OEBPS/content.opf")
    assert sorted(p.name for p in workspace.iterdir()) == ["book.epub"]
    assert messages(module_log, logging.INFO) == ["embedded hardcover-id 12345 in book.epub"]


@pytest.mark.parametrize(
    ("case", "task_overrides", "request_row", "enabled"),
    [
        ("setting off", {}, _request(), False),
        ("no request_id", {"request_id": None}, _request(), True),
        ("provider not hardcover", {}, _request(provider="openlibrary"), True),
        ("non-numeric id", {}, _request(provider_id="12a"), True),
        ("id with markup", {}, _request(provider_id="<b>1</b>"), True),
    ],
)
def test_the_step_leaves_the_file_alone_when_there_is_nothing_to_embed(
    workspace, case, task_overrides, request_row, enabled
):
    book = build_epub(workspace / "book.epub", opf_v2())
    original = book.read_bytes()

    result = _run_step(
        [book], _task(**task_overrides), request_row, enabled=enabled, tmp_dir=workspace
    )

    assert result.files == [book], case
    assert result.cleanup_paths == []
    assert book.read_bytes() == original
    assert sorted(p.name for p in workspace.iterdir()) == ["book.epub"]


def test_the_step_leaves_the_file_alone_when_the_request_row_is_missing(workspace):
    from shelfmark.download.postprocess.embed_identifiers import embed_request_identifiers

    book = build_epub(workspace / "book.epub", opf_v2())
    original = book.read_bytes()
    with (
        patch("shelfmark.core.config.config", _config()),
        patch(f"{MODULE}._load_request", MagicMock(return_value=None)),
        patch("shelfmark.config.env.TMP_DIR", workspace),
    ):
        result = embed_request_identifiers([book], _task(), organization_mode="rename")

    assert result.files == [book]
    assert book.read_bytes() == original


@pytest.mark.parametrize("kind", list(BROKEN_EPUBS))
def test_a_corrupt_or_hostile_epub_is_handed_over_unchanged_with_a_warning(
    workspace, module_log, kind
):
    book = BROKEN_EPUBS[kind](workspace / "book.epub")
    original = book.read_bytes()

    result = _run_step([book], _task(), tmp_dir=workspace)

    assert result.files == [book]
    assert result.cleanup_paths == []
    assert book.read_bytes() == original
    assert sorted(p.name for p in workspace.iterdir()) == ["book.epub"]
    warnings = messages(module_log, logging.WARNING)
    assert len(warnings) == 1
    assert "book.epub" in warnings[0]
    assert messages(module_log, logging.INFO) == []


def test_other_formats_are_left_alone_with_only_a_debug_line(workspace, module_log):
    others = []
    for name in ("book.mobi", "book.pdf", "comic.cbz", "book.azw3"):
        path = workspace / name
        path.write_bytes(b"not an epub " + name.encode())
        others.append(path)
    before = {p: p.read_bytes() for p in others}
    book = build_epub(workspace / "book.epub", opf_v2())

    result = _run_step([*others, book], _task(), tmp_dir=workspace)

    assert result.files == [*others, book]
    assert {p: p.read_bytes() for p in others} == before
    debug = messages(module_log, logging.DEBUG)
    for path in others:
        assert any(path.name in m for m in debug)
    assert messages(module_log, logging.WARNING) == []
    assert messages(module_log, logging.INFO) == ["embedded hardcover-id 12345 in book.epub"]


def test_two_epubs_both_get_the_id_and_a_corrupt_one_does_not_stop_the_other(workspace, module_log):
    first = build_epub(workspace / "one.epub", opf_v2())
    broken = _malformed_opf(workspace / "broken.epub")
    second = build_epub(workspace / "two.epub", opf_v3())
    broken_bytes = broken.read_bytes()

    result = _run_step([first, broken, second], _task(), tmp_dir=workspace)

    assert result.files == [first, broken, second]
    assert b"hardcover-id" in read_member(first, "OEBPS/content.opf")
    assert b"hardcover-id:12345" in read_member(second, "OEBPS/content.opf")
    assert broken.read_bytes() == broken_bytes
    assert messages(module_log, logging.INFO) == [
        "embedded hardcover-id 12345 in one.epub",
        "embedded hardcover-id 12345 in two.epub",
    ]
    assert len(messages(module_log, logging.WARNING)) == 1


def test_an_epub_that_already_has_the_id_is_not_rewritten(workspace, module_log):
    book = build_epub(
        workspace / "book.epub",
        opf_v2('\n    <dc:identifier opf:scheme="hardcover-id">12345</dc:identifier>'),
    )
    original = book.read_bytes()
    stat_before = book.stat()

    result = _run_step([book], _task(), tmp_dir=workspace)

    assert result.files == [book]
    assert book.read_bytes() == original
    assert book.stat().st_mtime_ns == stat_before.st_mtime_ns
    assert sorted(p.name for p in workspace.iterdir()) == ["book.epub"]
    assert messages(module_log, logging.INFO) == []


def test_an_in_place_rewrite_keeps_entry_names_stored_without_the_utf8_flag(workspace):
    book = _epub_with_flagless_utf8_names(workspace / "book.epub")
    names_before = raw_names(book)

    result = _run_step([book], _task(), tmp_dir=workspace)

    assert result.files == [book]
    assert b"hardcover-id" in read_member(book, "OEBPS/content.opf")
    assert raw_names(book) == names_before
    assert sorted(p.name for p in workspace.iterdir()) == ["book.epub"]


def test_a_refused_in_place_rewrite_leaves_the_original_bytes_identical(
    workspace, module_log, monkeypatch
):
    from shelfmark.download.postprocess import embed_identifiers

    monkeypatch.setattr(
        embed_identifiers._RawNameZipInfo,
        "_encodeFilenameFlags",
        zipfile.ZipInfo._encodeFilenameFlags,
    )
    book = _epub_with_flagless_utf8_names(workspace / "book.epub")
    original = book.read_bytes()

    result = _run_step([book], _task(), tmp_dir=workspace)

    assert result.files == [book]
    assert book.read_bytes() == original
    assert sorted(p.name for p in workspace.iterdir()) == ["book.epub"]
    [warning] = messages(module_log, logging.WARNING)
    assert "entry names" in warning
    assert messages(module_log, logging.INFO) == []


def test_an_epub_outside_the_workspace_is_copied_and_the_original_is_never_touched(
    tmp_path, workspace, module_log
):
    client_dir = tmp_path / "client"
    client_dir.mkdir()
    book = build_epub(client_dir / "Release.Name.epub", opf_v2())
    original = book.read_bytes()

    result = _run_step(
        [book], _task(source="prowlarr", original_download_path=str(book)), tmp_dir=workspace
    )

    assert book.read_bytes() == original
    assert result.substituted is True
    [copy] = result.files
    assert copy != book
    assert copy.name == book.name
    assert workspace in copy.parents
    assert b"hardcover-id" in read_member(copy, "OEBPS/content.opf")
    assert len(result.cleanup_paths) == 1
    assert result.cleanup_paths[0] in copy.parents
    assert messages(module_log, logging.INFO) == [
        "embedded hardcover-id 12345 in Release.Name.epub"
    ]


def test_removing_the_created_paths_removes_only_those_and_never_raises(tmp_path, module_log):
    from shelfmark.download.postprocess.embed_identifiers import EmbedOutcome

    created = tmp_path / "embed_1"
    (created / "0").mkdir(parents=True)
    copy = created / "0" / "book.epub"
    copy.write_bytes(b"copy")
    copy.chmod(0o444)
    neighbour = tmp_path / "client.epub"
    neighbour.write_bytes(b"client")

    outcome = EmbedOutcome(files=[copy], cleanup_paths=[created, tmp_path / "already-gone"])
    outcome.remove_created_paths()

    assert not created.exists()
    assert neighbour.read_bytes() == b"client"
    assert any("already-gone" in m for m in messages(module_log, logging.WARNING))
    EmbedOutcome(files=[neighbour]).remove_created_paths()
    assert neighbour.exists()


def test_a_file_inside_the_workspace_that_is_the_download_clients_path_is_not_owned(workspace):
    client_dir = workspace / "client"
    client_dir.mkdir()
    book = build_epub(client_dir / "book.epub", opf_v2())
    original = book.read_bytes()

    result = _run_step(
        [book], _task(source="prowlarr", original_download_path=str(client_dir)), tmp_dir=workspace
    )

    assert book.read_bytes() == original
    assert result.substituted is True
    assert result.files[0] != book


@pytest.mark.parametrize("source", ["prowlarr", "newznab"])
def test_a_usenet_tasks_file_inside_the_workspace_is_not_modified_in_place(workspace, source):
    """A usenet client may write inside TMP_DIR, and usenet tasks set no original path."""
    client_dir = workspace / "sabnzbd" / "complete"
    client_dir.mkdir(parents=True)
    book = build_epub(client_dir / "Some.Release.epub", opf_v2())
    original = book.read_bytes()

    result = _run_step([book], _task(source=source), tmp_dir=workspace)

    assert book.read_bytes() == original
    assert result.substituted is True
    [copy] = result.files
    assert copy != book
    assert copy.name == book.name
    assert b"hardcover-id" in read_member(copy, "OEBPS/content.opf")


def test_a_download_client_file_extracted_into_the_tasks_staging_dir_is_rewritten_in_place(
    tmp_path, workspace
):
    client_dir = tmp_path / "client"
    client_dir.mkdir()
    archive = client_dir / "Release.zip"
    archive.write_bytes(b"the client's archive")
    extract_dir = workspace / "extract_1234"
    extract_dir.mkdir()
    book = build_epub(extract_dir / "book.epub", opf_v2())
    task = _task(source="prowlarr", original_download_path=str(archive))

    result = _run_step([book], task, tmp_dir=workspace, staging_dirs=[extract_dir])

    assert result.files == [book]
    assert result.substituted is False
    assert b"hardcover-id" in read_member(book, "OEBPS/content.opf")


def test_a_download_client_file_in_the_workspace_but_outside_a_staging_dir_is_not_owned(
    workspace,
):
    extract_dir = workspace / "extract_1234"
    extract_dir.mkdir()
    book = build_epub(workspace / "book.epub", opf_v2())
    original = book.read_bytes()

    result = _run_step(
        [book], _task(source="prowlarr"), tmp_dir=workspace, staging_dirs=[extract_dir]
    )

    assert book.read_bytes() == original
    assert result.substituted is True


def test_a_direct_download_in_the_temp_folder_is_still_rewritten_in_place(workspace):
    book = build_epub(workspace / "abc123.epub", opf_v2())

    result = _run_step([book], _task(source="direct_download"), tmp_dir=workspace)

    assert result.files == [book]
    assert result.substituted is False
    assert result.cleanup_paths == []
    assert b"hardcover-id" in read_member(book, "OEBPS/content.opf")
    assert sorted(p.name for p in workspace.iterdir()) == ["abc123.epub"]


def test_a_soulseek_file_inside_the_temp_folder_is_not_owned(workspace):
    """slskd's non-isolated single file sets no original path and is not an external client."""
    client_dir = workspace / "slskd" / "downloads"
    client_dir.mkdir(parents=True)
    book = build_epub(client_dir / "Book.epub", opf_v2())
    original = book.read_bytes()

    result = _run_step([book], _task(source="slskd"), tmp_dir=workspace)

    assert book.read_bytes() == original
    assert result.substituted is True
    [copy] = result.files
    assert copy != book
    assert b"hardcover-id" in read_member(copy, "OEBPS/content.opf")


def test_a_file_from_an_unknown_source_is_not_rewritten_in_place(workspace):
    book = build_epub(workspace / "book.epub", opf_v2())
    original = book.read_bytes()

    result = _run_step([book], _task(source="no_such_source"), tmp_dir=workspace)

    assert book.read_bytes() == original
    assert result.substituted is True
    [copy] = result.files
    assert copy != book
    assert b"hardcover-id" in read_member(copy, "OEBPS/content.opf")


def test_an_error_while_deciding_ownership_counts_as_not_owned(workspace):
    book = build_epub(workspace / "book.epub", opf_v2())
    original = book.read_bytes()

    with patch("shelfmark.release_sources.get_handler", side_effect=RuntimeError("registry broke")):
        result = _run_step([book], _task(), tmp_dir=workspace)

    assert book.read_bytes() == original
    assert result.substituted is True
    [copy] = result.files
    assert copy != book
    assert b"hardcover-id" in read_member(copy, "OEBPS/content.opf")


def test_a_hardlinked_file_inside_the_workspace_is_not_owned(tmp_path, workspace):
    book = build_epub(workspace / "book.epub", opf_v2())
    elsewhere = tmp_path / "linked.epub"
    try:
        elsewhere.hardlink_to(book)
    except OSError:
        pytest.skip("hardlinks are not supported here")
    original = book.read_bytes()

    result = _run_step([book], _task(), tmp_dir=workspace)

    assert elsewhere.read_bytes() == original
    assert book.read_bytes() == original
    assert result.substituted is True


def test_a_not_owned_epub_in_a_multi_file_organize_download_is_left_alone(
    tmp_path, workspace, module_log
):
    """A copy elsewhere would change the part numbering, so the file is handed over as is."""
    from shelfmark.download.postprocess.embed_identifiers import embed_request_identifiers

    client_dir = tmp_path / "client"
    client_dir.mkdir()
    book = build_epub(client_dir / "book.epub", opf_v2())
    other = client_dir / "book.pdf"
    other.write_bytes(b"%PDF")
    original = book.read_bytes()
    task = _task(source="prowlarr", original_download_path=str(client_dir))

    with (
        patch("shelfmark.core.config.config", _config()),
        patch(f"{MODULE}._load_request", MagicMock(return_value=_request())),
        patch("shelfmark.config.env.TMP_DIR", workspace),
    ):
        result = embed_request_identifiers([book, other], task, organization_mode="organize")

    assert result.files == [book, other]
    assert result.substituted is False
    assert book.read_bytes() == original
    assert list(workspace.iterdir()) == []
    assert any("book.epub" in m for m in messages(module_log, logging.INFO))
