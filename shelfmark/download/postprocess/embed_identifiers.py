"""Write a request's Hardcover id and ISBN into a downloaded EPUB.

A request names the exact Hardcover book, but the file that reaches the library's
ingest folder carries no trace of it, so Calibre (and Calibre-Web-Automated on top of
it) falls back to a fuzzy title search and can pick the wrong book. Writing the id
into the EPUB's OPF gives Calibre the identifier ``hardcover-id:<id>``.

The identifier forms are the ones Calibre itself writes and reads back (checked
against the Calibre that CWA ships):

- EPUB 2: ``<dc:identifier opf:scheme="hardcover-id">123</dc:identifier>`` and
  ``opf:scheme="ISBN"``. Calibre does not read a ``hardcover-id:123`` value here.
- EPUB 3: ``<dc:identifier>hardcover-id:123</dc:identifier>`` and ``isbn:<isbn>``.
  ``opf:scheme`` is not part of EPUB 3.

An EPUB is untrusted input. The OPF is located and checked with a parser, but edited
as bytes: only the new or changed identifiers differ, so the declaration, encoding,
prefixes, comments and layout of the rest of the document stay exactly as they were.
"""

from __future__ import annotations

import codecs
import os
import re
import shutil
import stat
import struct
import tempfile
import zipfile
import zlib
from dataclasses import dataclass, field
from pathlib import Path, PurePosixPath
from typing import TYPE_CHECKING, Any, NoReturn
from urllib.parse import unquote
from xml.parsers import expat

from defusedxml import ElementTree as DefusedElementTree
from defusedxml.common import DefusedXmlException

import shelfmark.core.config as core_config
from shelfmark.core.logger import setup_logger
from shelfmark.download.fs import run_blocking_io
from shelfmark.download.staging import build_staging_dir

from .workspace import is_managed_workspace_path

if TYPE_CHECKING:
    from collections.abc import Sequence

    from shelfmark.core.models import DownloadTask

logger = setup_logger(__name__)

OPF_NS = "http://www.idpf.org/2007/opf"
DC_NS = "http://purl.org/dc/elements/1.1/"
CONTAINER_NS = "urn:oasis:names:tc:opendocument:xmlns:container"
XMLENC_NS = "http://www.w3.org/2001/04/xmlenc#"
HARDCOVER_SCHEME = "hardcover-id"
EPUB_MIMETYPE = b"application/epub+zip"

# Limits for untrusted archives: a real OPF is a few hundred KB at most, and an EPUB
# with tens of thousands of entries or gigabytes of content is not a book we should
# be unpacking just to add one line.
MAX_OPF_BYTES = 5 * 1024 * 1024
MAX_CONTAINER_BYTES = 1024 * 1024
MAX_ZIP_ENTRIES = 20_000
MAX_TOTAL_UNCOMPRESSED_BYTES = 4 * 1024 * 1024 * 1024

_DIGITS = re.compile(r"[0-9]+")
_ISBN = re.compile(r"[0-9]{13}|[0-9]{9}[0-9X]")
_XML_DECLARATION_ENCODING = re.compile(
    rb"""^<\?xml[^>]*?\bencoding\s*=\s*["']([A-Za-z0-9._-]+)["']"""
)
_ORGANIZATIONS_KEEPING_NAMES = frozenset({"none", "rename"})
# What zipfile, zlib and reading the raw records raise for a damaged or unsupported archive.
_ARCHIVE_ERRORS = (
    zipfile.BadZipFile,
    zlib.error,
    EOFError,
    NotImplementedError,
    RuntimeError,
    struct.error,
    UnicodeDecodeError,
)
# Zip records, as laid out by APPNOTE 4.3.7 and 4.3.12; bit 11 is the UTF-8 name flag.
_LOCAL_HEADER = struct.Struct("<4s2B4HL2L2H")
_CENTRAL_RECORD = struct.Struct("<4s4B4HL2L5H2L")
_UTF8_NAME_FLAG = 0x800


class EpubRejectedError(ValueError):
    """The EPUB is corrupt, unsupported or hostile; it must be handed over unchanged."""


@dataclass(frozen=True)
class RequestIdentifiers:
    """Ids from a request that are safe to write into XML."""

    hardcover_id: str
    isbn: str | None


@dataclass(frozen=True)
class EmbedOutcome:
    """Files to transfer after the step, and what the step left behind."""

    files: list[Path]
    cleanup_paths: list[Path] = field(default_factory=list)
    # True when a file the download client owns was replaced by Shelfmark's copy.
    substituted: bool = False

    def remove_created_paths(self) -> None:
        """Remove the directories this step created, and nothing else. Never raises."""
        for path in self.cleanup_paths:
            _remove_tree(path)


def _make_writable_and_retry(function: Any, path: str, _error: BaseException) -> None:
    # A copy keeps the client file's mode; on Windows a read-only file cannot be deleted.
    Path(path).chmod(stat.S_IREAD | stat.S_IWRITE)
    function(path)


def _remove_tree(path: Path) -> None:
    try:
        shutil.rmtree(path, onexc=_make_writable_and_retry)
    except Exception as exc:  # noqa: BLE001 - cleanup must never fail the download
        logger.warning("Could not remove %s: %s", path, exc)


# --- the request ---------------------------------------------------------------------


def _load_request(request_id: int) -> dict[str, Any] | None:
    """Read a request row the way other download-side code reads users.db."""
    from shelfmark.core.user_db import UserDB, get_users_db_path

    # A plain read: the app created and migrated the schema at startup.
    return UserDB(get_users_db_path()).get_request(request_id)


def normalize_isbn(value: object) -> str | None:
    """Return a 10 or 13 character ISBN with separators removed, or None."""
    if value is None:
        return None
    candidate = re.sub(r"[\s-]", "", str(value)).upper()
    return candidate if _ISBN.fullmatch(candidate) else None


def request_identifiers(task: DownloadTask) -> RequestIdentifiers | None:
    """Return the request's ids for this task, or None when there is nothing to do.

    Read once per download for both uses of the ids (EPUB metadata and the file-name
    tag); each use checks its own setting.
    """
    if not (
        core_config.config.get("EMBED_REQUEST_IDENTIFIERS", False)
        or core_config.config.get("TAG_REQUEST_ID_IN_FILENAME", False)
    ):
        return None
    request_id = task.request_id
    if request_id is None:
        return None

    try:
        request = _load_request(request_id)
    except Exception as exc:  # noqa: BLE001 - a lookup failure must never fail the download
        logger.warning(
            "Task %s: could not read request %s; its ids will not be written: %s",
            task.task_id,
            request_id,
            exc,
        )
        return None
    if not request:
        logger.warning(
            "Task %s: request %s not found; its ids will not be written", task.task_id, request_id
        )
        return None

    book_data = request.get("book_data")
    if not isinstance(book_data, dict):
        return None
    provider = str(book_data.get("provider") or "").strip().lower()
    if provider != "hardcover":
        logger.debug("Task %s: request %s is not for a Hardcover book", task.task_id, request_id)
        return None
    # Digits only: the id is written into XML, so nothing that needs escaping gets through.
    hardcover_id = str(book_data.get("provider_id") or "").strip()
    if not _DIGITS.fullmatch(hardcover_id):
        logger.debug("Task %s: request %s has no numeric Hardcover id", task.task_id, request_id)
        return None

    isbn = None
    for key in ("isbn_13", "isbn_10"):
        raw = book_data.get(key)
        if not raw:
            continue
        isbn = normalize_isbn(raw)
        if isbn:
            break
        logger.debug("Task %s: ignoring invalid %s %r", task.task_id, key, raw)
    return RequestIdentifiers(hardcover_id=hardcover_id, isbn=isbn)


def lookup_request_identifiers(task: DownloadTask) -> RequestIdentifiers | None:
    """request_identifiers, but never raises: the ids are optional for a download."""
    try:
        return request_identifiers(task)
    except Exception as exc:  # noqa: BLE001 - this optional step must never fail a download
        logger.warning("Task %s: not using the request's ids: %s", task.task_id, exc)
        return None


# --- the OPF edit --------------------------------------------------------------------


@dataclass
class _Element:
    qname: str
    attrs: dict[str, str]
    scope: dict[str | None, str]
    start: int
    tag_end: int = 0
    end: int = 0
    self_closing: bool = False
    text: list[str] = field(default_factory=list)

    def resolve(self, qname: str, *, attribute: bool = False) -> tuple[str | None, str]:
        prefix, _, local = qname.rpartition(":")
        if not prefix:
            # Unprefixed attributes are in no namespace; unprefixed elements take the default.
            return (None if attribute else self.scope.get(None)), local
        return self.scope.get(prefix), local

    def attribute(self, namespace: str | None, local: str) -> str | None:
        for name, value in self.attrs.items():
            if name.startswith("xmlns"):
                continue
            if self.resolve(name, attribute=True) == (namespace, local):
                return value
        return None


@dataclass
class _OpfScan:
    metadata: _Element | None = None
    identifiers: list[_Element] = field(default_factory=list)
    last_child_start: int | None = None


def _tag_end(data: bytes, start: int) -> int:
    """Index just past the ``>`` of the tag starting at ``start`` (quotes respected)."""
    quote = 0
    for index in range(start + 1, len(data)):
        byte = data[index]
        if quote:
            if byte == quote:
                quote = 0
        elif byte in (0x22, 0x27):
            quote = byte
        elif byte == 0x3E:
            return index + 1
    msg = "unterminated tag in OPF"
    raise EpubRejectedError(msg)


def _refuse_entities(*_args: object) -> NoReturn:
    msg = "OPF declares entities"
    raise EpubRejectedError(msg)


def _scan_opf(data: bytes) -> _OpfScan:
    """Find byte offsets of the metadata element and its dc:identifier children."""
    scan = _OpfScan()
    stack: list[_Element] = []
    parser = expat.ParserCreate()
    parser.SetParamEntityParsing(expat.XML_PARAM_ENTITY_PARSING_NEVER)
    parser.EntityDeclHandler = _refuse_entities
    parser.UnparsedEntityDeclHandler = _refuse_entities
    parser.ExternalEntityRefHandler = _refuse_entities
    parser.buffer_text = True

    def start(qname: str, attrs: dict[str, str]) -> None:
        scope = dict(stack[-1].scope) if stack else {}
        for name, value in attrs.items():
            if name == "xmlns":
                scope[None] = value
            elif name.startswith("xmlns:"):
                scope[name[6:]] = value
        element = _Element(qname, attrs, scope, parser.CurrentByteIndex)
        element.tag_end = _tag_end(data, element.start)
        element.self_closing = data[element.tag_end - 2 : element.tag_end] == b"/>"
        depth = len(stack)
        if depth == 1 and scan.metadata is None and element.resolve(qname) == (OPF_NS, "metadata"):
            scan.metadata = element
        elif depth == 2 and stack[-1] is scan.metadata:
            scan.last_child_start = element.start
            if element.resolve(qname) == (DC_NS, "identifier"):
                scan.identifiers.append(element)
        stack.append(element)

    def end(_qname: str) -> None:
        element = stack.pop()
        element.end = element.tag_end if element.self_closing else parser.CurrentByteIndex

    def text(chunk: str) -> None:
        if stack:
            stack[-1].text.append(chunk)

    parser.StartElementHandler = start
    parser.EndElementHandler = end
    parser.CharacterDataHandler = text
    try:
        parser.Parse(data, True)
    except expat.ExpatError as exc:
        msg = f"OPF is not well-formed: {exc}"
        raise EpubRejectedError(msg) from exc
    return scan


def _check_ascii_compatible(data: bytes) -> None:
    """Refuse encodings in which the ASCII bytes we insert would not mean the same."""
    if data[:2] in (b"\xff\xfe", b"\xfe\xff") or b"\x00" in data[:4]:
        msg = "OPF uses a UTF-16 or UTF-32 encoding"
        raise EpubRejectedError(msg)
    match = _XML_DECLARATION_ENCODING.match(data.removeprefix(codecs.BOM_UTF8))
    if not match:
        return
    name = match.group(1).decode("ascii")
    try:
        compatible = "<?xml>".encode(codecs.lookup(name).name) == b"<?xml>"
    except LookupError, UnicodeError:
        compatible = False
    if not compatible:
        msg = f"OPF declares unsupported encoding {name!r}"
        raise EpubRejectedError(msg)


def _parse_checked(data: bytes) -> Any:
    try:
        return DefusedElementTree.fromstring(data)
    except DefusedXmlException as exc:
        msg = f"OPF uses forbidden XML constructs ({type(exc).__name__})"
        raise EpubRejectedError(msg) from exc
    except DefusedElementTree.ParseError as exc:
        msg = f"OPF is not well-formed: {exc}"
        raise EpubRejectedError(msg) from exc


def _identifier_facts(root: Any) -> list[tuple[str | None, str, str | None]]:
    metadata = root.find(f"{{{OPF_NS}}}metadata")
    if metadata is None:
        return []
    return [
        (el.get(f"{{{OPF_NS}}}scheme"), (el.text or "").strip(), el.get("id"))
        for el in metadata.findall(f"{{{DC_NS}}}identifier")
    ]


def _prefix_for(scope: dict[str | None, str], namespace: str, preferred: str) -> tuple[str, str]:
    """Return a prefix bound to ``namespace`` and any declaration the element must carry."""
    if scope.get(preferred) == namespace:
        return preferred, ""
    for prefix, uri in scope.items():
        if prefix is not None and uri == namespace:
            return prefix, ""
    candidate, counter = preferred, 0
    while candidate in scope:
        counter += 1
        candidate = f"{preferred}{counter}"
    return candidate, f' xmlns:{candidate}="{namespace}"'


def _new_identifier(scope: dict[str | None, str], *, epub3: bool, scheme: str, value: str) -> str:
    if scope.get(None) == DC_NS:
        name, declarations = "identifier", ""
    else:
        dc_prefix, declarations = _prefix_for(scope, DC_NS, "dc")
        name = f"{dc_prefix}:identifier"
    if epub3:
        return f"<{name}{declarations}>{scheme.lower()}:{value}</{name}>"
    opf_prefix, opf_declaration = _prefix_for(scope, OPF_NS, "opf")
    return f'<{name}{declarations}{opf_declaration} {opf_prefix}:scheme="{scheme}">{value}</{name}>'


def _line_layout(data: bytes, metadata: _Element, scan: _OpfScan) -> tuple[int, bytes, bytes]:
    """Where to insert, and the indentation/newline that match the existing children."""
    close = metadata.end
    line_start = close
    while line_start > metadata.tag_end and data[line_start - 1] in b" \t":
        line_start -= 1
    if data[line_start - 1 : line_start] != b"\n":
        # The closing tag shares a line with content: insert inline, add no whitespace.
        return close, b"", b""
    newline = b"\r\n" if data[line_start - 2 : line_start] == b"\r\n" else b"\n"
    indent = data[line_start:close] + b"  "
    if scan.last_child_start is not None:
        child_line = scan.last_child_start
        while data[child_line - 1] in b" \t":
            child_line -= 1
        if data[child_line - 1 : child_line] == b"\n":
            indent = data[child_line : scan.last_child_start]
    return line_start, indent, newline


def _insert_before(data: bytes, element: _Element, line: str) -> tuple[int, int, bytes]:
    """An edit putting ``line`` just before ``element``, on its own line if it has one."""
    line_start = element.start
    while data[line_start - 1] in b" \t":
        line_start -= 1
    if data[line_start - 1 : line_start] != b"\n":
        # The element shares a line with other content: insert inline, add no whitespace.
        return element.start, element.start, line.encode("ascii")
    newline = b"\r\n" if data[line_start - 2 : line_start] == b"\r\n" else b"\n"
    block = line.encode("ascii") + newline + data[line_start : element.start]
    return element.start, element.start, block


def add_identifiers_to_opf(data: bytes, *, hardcover_id: str, isbn: str | None) -> bytes | None:
    """Return the OPF with the ids added or corrected, or None when it already has them.

    Raises EpubRejectedError when the OPF cannot be edited safely.
    """
    if not _DIGITS.fullmatch(hardcover_id):
        msg = "Hardcover id must be digits"
        raise ValueError(msg)
    isbn = normalize_isbn(isbn)
    _check_ascii_compatible(data)
    root = _parse_checked(data)
    if root.tag != f"{{{OPF_NS}}}package":
        msg = "OPF root is not an OPF package"
        raise EpubRejectedError(msg)
    if root.find(f"{{{OPF_NS}}}metadata") is None:
        msg = "OPF has no <metadata>"
        raise EpubRejectedError(msg)
    epub3 = str(root.get("version") or "").strip().startswith("3")
    unique_id = root.get("unique-identifier")

    scan = _scan_opf(data)
    metadata = scan.metadata
    if metadata is None or metadata.self_closing:
        msg = "OPF has no <metadata> block to add to"
        raise EpubRejectedError(msg)
    before = _identifier_facts(root)
    if len(before) != len(scan.identifiers):
        msg = "OPF identifiers could not be located"
        raise EpubRejectedError(msg)

    edits: list[tuple[int, int, bytes]] = []
    expected = list(before)
    has_hardcover = False
    has_isbn = False
    unique_conflict: tuple[int, _Element] | None = None
    for index, element in enumerate(scan.identifiers):
        scheme = (element.attribute(OPF_NS, "scheme") or "").strip()
        value = "".join(element.text).strip()
        lowered = value.lower()
        is_unique = unique_id is not None and element.attribute(None, "id") == unique_id
        if scheme.lower() == "isbn" or lowered.startswith(("urn:isbn:", "isbn:")):
            has_isbn = True

        if scheme.lower() == HARDCOVER_SCHEME:
            wanted = hardcover_id
        elif epub3 and lowered.startswith(f"{HARDCOVER_SCHEME}:"):
            wanted = f"{HARDCOVER_SCHEME}:{hardcover_id}"
        else:
            continue
        if value == wanted:
            has_hardcover = True
            continue
        if is_unique:
            # The package's own id is never changed; ours is added beside it, placed so
            # that it is the one Calibre keeps (see below).
            bare = value if scheme.lower() == HARDCOVER_SCHEME else value.partition(":")[2]
            logger.warning(
                "The EPUB's unique identifier is Hardcover id %s; the request's %s is written "
                "so that it is the one Calibre keeps",
                bare.strip(),
                hardcover_id,
            )
            unique_conflict = unique_conflict or (index, element)
            continue
        has_hardcover = True
        if element.self_closing:
            replacement = f">{wanted}</{element.qname}>".encode("ascii")
            edits.append((element.tag_end - 2, element.tag_end, replacement))
        else:
            edits.append((element.tag_end, element.end, wanted.encode("ascii")))
        expected[index] = (before[index][0], wanted, before[index][2])

    additions: list[str] = []
    if not has_hardcover:
        new_hardcover = _new_identifier(
            metadata.scope, epub3=epub3, scheme=HARDCOVER_SCHEME, value=hardcover_id
        )
        expected_hardcover = _expected_addition(HARDCOVER_SCHEME, hardcover_id, epub3=epub3)
        if epub3 and unique_conflict is not None:
            # Calibre keeps the FIRST hardcover-id of an EPUB 3 package (the last of an
            # EPUB 2 one, where the usual append already wins), so ours goes before it.
            conflict_index, conflict = unique_conflict
            edits.append(_insert_before(data, conflict, new_hardcover))
            expected.insert(conflict_index, expected_hardcover)
        else:
            additions.append(new_hardcover)
            expected.append(expected_hardcover)
    if isbn and not has_isbn:
        additions.append(_new_identifier(metadata.scope, epub3=epub3, scheme="ISBN", value=isbn))
        expected.append(_expected_addition("ISBN", isbn, epub3=epub3))

    if not edits and not additions:
        return None
    if additions:
        position, indent, newline = _line_layout(data, metadata, scan)
        block = b"".join(indent + line.encode("ascii") + newline for line in additions)
        edits.append((position, position, block))

    result = data
    for start, stop, replacement in sorted(edits, reverse=True):
        result = result[:start] + replacement + result[stop:]

    # Re-parse to prove the result is well-formed and holds exactly what was intended.
    after = _identifier_facts(_parse_checked(result))
    if after != expected:
        msg = "edited OPF does not hold the intended identifiers"
        raise EpubRejectedError(msg)
    return result


def _expected_addition(
    scheme: str, value: str, *, epub3: bool
) -> tuple[str | None, str, str | None]:
    """How an added identifier reads back as (scheme, value, id)."""
    if epub3:
        return None, f"{scheme.lower()}:{value}", None
    return scheme, value, None


# --- the archive ---------------------------------------------------------------------


def _safe_member_name(name: str) -> bool:
    if not name or name.startswith(("/", "\\")) or re.match(r"^[A-Za-z]:", name):
        return False
    return ".." not in re.split(r"[/\\]", name)


def _read_limited(zf: zipfile.ZipFile, info: zipfile.ZipInfo, limit: int, label: str) -> bytes:
    if info.file_size > limit:
        msg = f"{label} is larger than {limit} bytes"
        raise EpubRejectedError(msg)
    with zf.open(info) as handle:
        data = handle.read(limit + 1)
    if len(data) > limit:
        msg = f"{label} is larger than {limit} bytes"
        raise EpubRejectedError(msg)
    return data


def _find_opf_path(zf: zipfile.ZipFile, names: dict[str, zipfile.ZipInfo]) -> str:
    container_info = names.get("META-INF/container.xml")
    if container_info is None:
        msg = "META-INF/container.xml is missing"
        raise EpubRejectedError(msg)
    container = _parse_checked(
        _read_limited(zf, container_info, MAX_CONTAINER_BYTES, "container.xml")
    )
    for rootfile in container.iter(f"{{{CONTAINER_NS}}}rootfile"):
        media_type = rootfile.get("media-type", "application/oebps-package+xml")
        full_path = rootfile.get("full-path")
        if full_path and media_type == "application/oebps-package+xml":
            if full_path not in names or not _safe_member_name(full_path):
                msg = f"container.xml points at a missing OPF: {full_path}"
                raise EpubRejectedError(msg)
            return full_path
    msg = "container.xml names no OPF"
    raise EpubRejectedError(msg)


def _check_opf_not_encrypted(
    zf: zipfile.ZipFile, names: dict[str, zipfile.ZipInfo], opf_path: str
) -> None:
    info = names.get("META-INF/encryption.xml")
    if info is None:
        return
    encryption = _parse_checked(_read_limited(zf, info, MAX_CONTAINER_BYTES, "encryption.xml"))
    for reference in encryption.iter(f"{{{XMLENC_NS}}}CipherReference"):
        uri = unquote(reference.get("URI") or "")
        if PurePosixPath(uri.lstrip("/")).as_posix() == opf_path:
            msg = "the OPF is encrypted"
            raise EpubRejectedError(msg)


class _RawNameZipInfo(zipfile.ZipInfo):
    """An entry written with exactly the name bytes and UTF-8 flag it had in the source.

    zipfile decodes a name without the UTF-8 flag as cp437, and on writing re-encodes
    every name itself (ASCII or cp437 without the flag, else UTF-8 with it). A name
    stored as UTF-8 bytes without the flag, which is common, would come back as other
    bytes and break the OPF's links to it.
    """

    __slots__ = ("raw_name", "utf8_name")

    def __init__(self, filename: str, date_time: Any, raw_name: bytes, *, utf8_name: bool) -> None:
        super().__init__(filename, date_time=date_time)
        self.raw_name = raw_name
        self.utf8_name = utf8_name

    def _encodeFilenameFlags(self) -> tuple[bytes, int]:  # noqa: N802 - zipfile's name
        # Used for both the local header and the central directory record.
        flags = self.flag_bits & ~_UTF8_NAME_FLAG
        return self.raw_name, flags | (_UTF8_NAME_FLAG if self.utf8_name else 0)


def _raw_entry_names(path: Path) -> list[tuple[bytes, bool]]:
    """Each entry's name bytes and UTF-8 flag, read from the archive's own records.

    Read from the central directory and checked against every local header, so the
    comparison does not depend on how zipfile decodes names.
    """
    with zipfile.ZipFile(path) as zf, path.open("rb") as raw:
        infos = zf.infolist()
        names: list[tuple[bytes, bool]] = []
        # zipfile reads the central directory from start_dir in infolist() order.
        raw.seek(zf.start_dir)
        for info in infos:
            record = _CENTRAL_RECORD.unpack(raw.read(_CENTRAL_RECORD.size))
            name_length, extra_length, comment_length = record[12:15]
            name = raw.read(name_length)
            raw.seek(extra_length + comment_length, os.SEEK_CUR)
            utf8 = bool(record[5] & _UTF8_NAME_FLAG)
            decoded = name.decode("utf-8" if utf8 else "cp437")
            if record[0] != b"PK\x01\x02" or decoded != info.orig_filename:
                msg = "central directory does not match the archive's entries"
                raise EpubRejectedError(msg)
            names.append((name, utf8))
        for info, (name, utf8) in zip(infos, names, strict=True):
            raw.seek(info.header_offset)
            header = _LOCAL_HEADER.unpack(raw.read(_LOCAL_HEADER.size))
            local_name = raw.read(header[10])
            if (
                header[0] != b"PK\x03\x04"
                or local_name != name
                or bool(header[3] & _UTF8_NAME_FLAG) != utf8
            ):
                msg = f"local header of {info.filename!r} does not match the central directory"
                raise EpubRejectedError(msg)
    return names


def _copy_info(info: zipfile.ZipInfo, name: tuple[bytes, bool]) -> zipfile.ZipInfo:
    copy = _RawNameZipInfo(info.filename, info.date_time, name[0], utf8_name=name[1])
    copy.compress_type = info.compress_type
    copy.comment = info.comment
    copy.extra = info.extra
    copy.create_system = info.create_system
    copy.create_version = info.create_version
    copy.extract_version = info.extract_version
    copy.internal_attr = info.internal_attr
    copy.external_attr = info.external_attr
    copy.file_size = info.file_size
    return copy


def _checked_entries(zf: zipfile.ZipFile) -> list[zipfile.ZipInfo]:
    """The archive's entries, refusing anything an EPUB should not contain."""
    infos = zf.infolist()
    if len(infos) > MAX_ZIP_ENTRIES:
        msg = f"archive has more than {MAX_ZIP_ENTRIES} entries"
        raise EpubRejectedError(msg)
    seen: set[str] = set()
    for info in infos:
        if not _safe_member_name(info.filename):
            msg = f"unsafe member name {info.filename!r}"
            raise EpubRejectedError(msg)
        if info.filename in seen:
            msg = f"duplicate member {info.filename!r}"
            raise EpubRejectedError(msg)
        if info.flag_bits & 0x1:
            msg = f"member {info.filename!r} is zip-encrypted"
            raise EpubRejectedError(msg)
        seen.add(info.filename)
    if sum(info.file_size for info in infos) > MAX_TOTAL_UNCOMPRESSED_BYTES:
        msg = "archive content is implausibly large"
        raise EpubRejectedError(msg)
    if not infos or infos[0].filename != "mimetype":
        msg = "mimetype is not the first entry"
        raise EpubRejectedError(msg)
    if _read_limited(zf, infos[0], 1024, "mimetype").strip() != EPUB_MIMETYPE:
        msg = "mimetype is not application/epub+zip"
        raise EpubRejectedError(msg)
    return infos


def _write_epub(
    zf: zipfile.ZipFile,
    infos: list[zipfile.ZipInfo],
    names: list[tuple[bytes, bool]],
    target: Path,
    opf_path: str,
    new_opf: bytes,
) -> None:
    """Copy every entry to ``target`` in order, with the new OPF and a stored mimetype.

    Raises EpubRejectedError unless every entry of the written archive has exactly its
    source name bytes and UTF-8 flag.
    """
    with zipfile.ZipFile(target, "w") as out:
        out.comment = zf.comment
        mimetype = _copy_info(infos[0], names[0])
        mimetype.compress_type = zipfile.ZIP_STORED
        # OCF: no extra field on mimetype, so its bytes sit at a fixed offset.
        mimetype.extra = b""
        out.writestr(mimetype, EPUB_MIMETYPE)
        for info, name in zip(infos[1:], names[1:], strict=True):
            copy = _copy_info(info, name)
            if info.filename == opf_path:
                copy.file_size = len(new_opf)
                out.writestr(copy, new_opf)
                continue
            # Streamed, so a large image or font never sits in memory whole.
            with zf.open(info) as src, out.open(copy, "w") as dst:
                shutil.copyfileobj(src, dst, 1024 * 1024)
    # Proven on the written bytes, before the result replaces or stands in for anything.
    if _raw_entry_names(target) != names:
        msg = "the rewritten archive changed entry names"
        raise EpubRejectedError(msg)


def embed_identifiers_in_epub(
    source: Path, target: Path, *, hardcover_id: str, isbn: str | None
) -> bool:
    """Write a copy of ``source`` with the ids to ``target``; ``source`` is never modified.

    Returns False (and writes nothing) when the EPUB already holds the ids. Raises
    EpubRejectedError for a corrupt, unsupported or hostile EPUB.
    """
    try:
        source_names = _raw_entry_names(source)
        if not source_names or source_names[0][0] != b"mimetype":
            msg = "mimetype is not the first entry"
            raise EpubRejectedError(msg)
        with zipfile.ZipFile(source) as zf:
            infos = _checked_entries(zf)
            names = {info.filename: info for info in infos}
            opf_path = _find_opf_path(zf, names)
            _check_opf_not_encrypted(zf, names, opf_path)
            new_opf = add_identifiers_to_opf(
                _read_limited(zf, names[opf_path], MAX_OPF_BYTES, "OPF"),
                hardcover_id=hardcover_id,
                isbn=isbn,
            )
            if new_opf is None:
                return False
            try:
                _write_epub(zf, infos, source_names, target, opf_path, new_opf)
            except BaseException:
                target.unlink(missing_ok=True)
                raise
    except _ARCHIVE_ERRORS as exc:
        msg = f"unreadable archive: {exc}"
        raise EpubRejectedError(msg) from exc
    return True


# --- the step in the folder output ---------------------------------------------------


def _downloaded_by_shelfmark(task: DownloadTask) -> bool:
    """Whether Shelfmark itself downloaded the task's file into TMP_DIR.

    Fails safe: an unknown source, a missing handler or any error counts as not ours.
    """
    if task.original_download_path:
        return False
    try:
        # Imported here, as before: the handler modules import the download package.
        from shelfmark.release_sources import get_handler
        from shelfmark.release_sources.direct_download.handler import DirectDownloadHandler
        from shelfmark.release_sources.irc.handler import IRCDownloadHandler
        from shelfmark.release_sources.libgen.handler import LibgenHandler
        from shelfmark.release_sources.webshare.handler import WebshareHandler

        # The orchestrator runs get_handler(task.source), so the handler's exact class
        # names who wrote the file. These are the handlers that write a fresh file into
        # TMP_DIR themselves; every other handler (download clients, slskd, a subclass,
        # one added later) hands over files that may belong to someone else.
        own = (DirectDownloadHandler, IRCDownloadHandler, LibgenHandler, WebshareHandler)
        return type(get_handler(task.source)) in own
    except Exception:  # noqa: BLE001 - deciding must never fail; not ours means a copy
        return False


def _is_shelfmark_copy(path: Path, task: DownloadTask, staging_dirs: Sequence[Path]) -> bool:
    """Whether Shelfmark may rewrite this file in place.

    Only files in the managed workspace (TMP_DIR: direct downloads, extracted archives)
    can be Shelfmark's, and a file linked from somewhere else or under the client's path
    never is. Inside TMP_DIR a file is Shelfmark's only when Shelfmark downloaded it
    itself or it sits in a directory Shelfmark created for this task: a download client
    (usenet, slskd) may write inside TMP_DIR without setting an original path.
    """
    if path.is_symlink() or not is_managed_workspace_path(path):
        return False
    try:
        resolved = run_blocking_io(path.resolve)
        if task.original_download_path:
            original = run_blocking_io(Path(task.original_download_path).resolve)
            if resolved == original or original in resolved.parents:
                return False
        if not _downloaded_by_shelfmark(task) and not any(
            is_managed_workspace_path(directory)
            and run_blocking_io(directory.resolve) in resolved.parents
            for directory in staging_dirs
        ):
            return False
        return run_blocking_io(path.stat).st_nlink == 1
    except OSError:
        return False


def is_multi_book(task: DownloadTask) -> bool:
    """Whether the download is a pack of several books (see resolve_book_groups)."""
    return bool(task.book_plan or task.multi_book)


def _can_substitute(files: Sequence[Path], task: DownloadTask, organization_mode: str) -> bool:
    """Whether a copy at another path is transferred under the same name as the original.

    The transfer derives names from each file's stem when one file is delivered, and keeps
    each file's own name for several files in ``none``/``rename`` mode. Organize mode
    numbers parts by sorting full paths, and packs and skipped files match by
    release-relative paths: a copy elsewhere would change those, so it is not made.
    """
    if is_multi_book(task) or task.ignored_files:
        return False
    return len(files) == 1 or organization_mode in _ORGANIZATIONS_KEEPING_NAMES


def _rewrite_in_place(path: Path, ids: RequestIdentifiers) -> bool:
    handle, temp_name = tempfile.mkstemp(dir=path.parent, prefix=f".{path.stem}.", suffix=".tmp")
    temp = Path(temp_name)
    try:
        os.close(handle)
        if not embed_identifiers_in_epub(path, temp, hardcover_id=ids.hardcover_id, isbn=ids.isbn):
            return False
        shutil.copymode(path, temp)
        temp.replace(path)
        return True
    finally:
        temp.unlink(missing_ok=True)


def embed_request_identifiers(
    files: Sequence[Path],
    task: DownloadTask,
    *,
    organization_mode: str,
    staging_dirs: Sequence[Path] = (),
) -> EmbedOutcome:
    """Look the request up and write its ids into each prepared EPUB; see below."""
    return embed_identifiers_for_request(
        files,
        task,
        lookup_request_identifiers(task),
        organization_mode=organization_mode,
        staging_dirs=staging_dirs,
    )


def embed_identifiers_for_request(
    files: Sequence[Path],
    task: DownloadTask,
    ids: RequestIdentifiers | None,
    *,
    organization_mode: str,
    staging_dirs: Sequence[Path] = (),
) -> EmbedOutcome:
    """Write the request's ids into each prepared EPUB before it is transferred.

    Never raises and never fails the download: a file that cannot be handled is handed
    over unchanged. Files Shelfmark owns are rewritten in place; for any other file a
    modified copy is made in the workspace and transferred instead, and its directory is
    returned for cleanup. ``staging_dirs`` are the directories Shelfmark created for this
    task while preparing it (archive extraction).
    """
    unchanged = EmbedOutcome(files=list(files))
    if ids is None or not core_config.config.get("EMBED_REQUEST_IDENTIFIERS", False):
        return unchanged

    result = list(files)
    cleanup: list[Path] = []
    staging_root: Path | None = None
    substituted = False
    for index, path in enumerate(files):
        if path.suffix.lower() != ".epub":
            logger.debug("Task %s: not embedding ids in %s (not an EPUB)", task.task_id, path.name)
            continue
        try:
            if _is_shelfmark_copy(path, task, staging_dirs):
                changed = _rewrite_in_place(path, ids)
            elif not _can_substitute(files, task, organization_mode):
                logger.info(
                    "Task %s: not embedding ids in %s: it belongs to the download client and a "
                    "copy would change how this download is named",
                    task.task_id,
                    path.name,
                )
                continue
            else:
                if staging_root is None:
                    staging_root = build_staging_dir("embed", task.task_id)
                    cleanup.append(staging_root)
                copy_dir = staging_root / str(index)
                copy_dir.mkdir()
                copy = copy_dir / path.name
                changed = embed_identifiers_in_epub(
                    path, copy, hardcover_id=ids.hardcover_id, isbn=ids.isbn
                )
                if changed:
                    shutil.copymode(path, copy)
                    result[index] = copy
                    substituted = True
        except Exception as exc:  # noqa: BLE001 - a bad EPUB is handed over unchanged
            logger.warning(
                "Task %s: could not embed ids in %s, handing over the original: %s",
                task.task_id,
                path.name,
                exc,
            )
            continue
        if changed:
            logger.info("embedded hardcover-id %s in %s", ids.hardcover_id, path.name)

    if staging_root is not None and not substituted:
        _remove_tree(staging_root)
        cleanup = []
    return EmbedOutcome(files=result, cleanup_paths=cleanup, substituted=substituted)
