"""End a requested book's delivered file name with ``[hardcover-id N]``.

Only EPUB can carry the request's Hardcover id inside the file in a form Calibre reads.
For every format, the library side (Calibre-Web-Automated with a matching patch) reads
the id from the file name instead, strips it and sets the identifier on import. The
two sides agreed on this contract: the stem (the name without its final extension)
ends with `` [hardcover-id N]``, N being 1 to 12 ASCII digits, and the consumer
matches it with `` \\[hardcover-id (\\d{1,12})\\]$``. Nothing may follow the tag.

The tag is applied to the destination name only, after the naming template and the
sanitiser ran, so neither can alter it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from pathlib import Path
from typing import TYPE_CHECKING

import shelfmark.core.config as core_config
from shelfmark.core.logger import setup_logger
from shelfmark.core.utils import is_audiobook

from .embed_identifiers import is_multi_book

if TYPE_CHECKING:
    from collections.abc import Iterable

    from shelfmark.core.models import DownloadTask

    from .embed_identifiers import RequestIdentifiers

logger = setup_logger(__name__)

# What the consumer matches; every tagged name is checked against it before use.
TAG_PATTERN = re.compile(r" \[hardcover-id (\d{1,12})\]$")
# Any tag already present, whatever its id, so it is replaced rather than repeated.
_EXISTING_TAG = re.compile(r" ?\[hardcover-id ([0-9]+)\]$")
_ID = re.compile(r"[0-9]{1,12}")
# A final extension we can keep the tag in front of. Anything else (no dot, a dot in
# the middle of a title) would leave the tag outside the consumer's stem.
_EXTENSION = re.compile(r"\.[A-Za-z0-9]{1,10}")
# The byte limit shelfmark.core.naming.sanitize_filename enforces on a name.
STEM_MAX_BYTES = 245
_FALLBACK_STEM = "Unknown"


def tag_file_name(name: str, hardcover_id: str, attempt: int = 0) -> str | None:
    """Return ``name`` with its stem ending in the tag, or None when it has no extension.

    ``attempt`` > 0 adds the destination's collision counter (``_1``, ``_2``...) before
    the tag, as the transfer otherwise would after the whole stem. When the result
    would exceed the naming code's byte limit, the part before the tag is shortened
    (on a character boundary); the counter, the tag and the extension are kept whole.
    Raises ValueError for an id the contract cannot carry.
    """
    if not _ID.fullmatch(hardcover_id):
        msg = f"Hardcover id must be 1 to 12 ASCII digits: {hardcover_id!r}"
        raise ValueError(msg)
    extension = Path(name).suffix
    if not _EXTENSION.fullmatch(extension):
        return None
    stem = name[: -len(extension)]
    existing = _EXISTING_TAG.search(stem)
    if existing:
        stem = stem[: existing.start()]

    ending = f"{f'_{attempt}' if attempt else ''} [hardcover-id {hardcover_id}]"
    budget = STEM_MAX_BYTES - len(ending.encode("utf-8"))
    head = stem.encode("utf-8")[:budget].decode("utf-8", errors="ignore")
    if len(head) < len(stem):
        # Cut mid-title: drop a dangling separator so the name reads cleanly.
        head = re.sub(r"[\s\-_.,]+$", "", head)
    head = head.rstrip() or _FALLBACK_STEM

    tagged = f"{head}{ending}"
    match = TAG_PATTERN.search(tagged)
    if match is None or match.group(1) != hardcover_id:
        msg = f"tagged name {tagged!r} does not end with the tag"
        raise ValueError(msg)
    return f"{tagged}{extension}"


@dataclass(frozen=True)
class FileNameTag:
    """Names each destination for the transfer; see transfer_book_files."""

    hardcover_id: str
    task_id: str

    def __call__(self, dest_path: Path, attempt: int) -> Path | None:
        """The tagged destination for this attempt, or None to deliver it untagged."""
        try:
            if attempt == 0:
                self._note_replaced_tag(dest_path.name)
            name = tag_file_name(dest_path.name, self.hardcover_id, attempt)
        except Exception as exc:  # noqa: BLE001 - the tag must never fail a download
            logger.warning(
                "Task %s: could not tag %s with hardcover-id %s, delivering it untagged: %s",
                self.task_id,
                dest_path.name,
                self.hardcover_id,
                exc,
            )
            return None
        if name is None:
            logger.debug(
                "Task %s: not tagging %s: it has no file extension", self.task_id, dest_path.name
            )
            return None
        return dest_path.with_name(name)

    def _note_replaced_tag(self, name: str) -> None:
        existing = _EXISTING_TAG.search(Path(name).stem)
        if existing and existing.group(1) != self.hardcover_id:
            logger.info(
                "Task %s: %s carries hardcover-id %s; replacing it with the request's %s",
                self.task_id,
                name,
                existing.group(1),
                self.hardcover_id,
            )

    def log_delivered(self, paths: Iterable[Path]) -> None:
        """Log each delivered file that carries the tag."""
        for path in paths:
            match = TAG_PATTERN.search(path.stem)
            if match and match.group(1) == self.hardcover_id:
                logger.info("tagged %s with hardcover-id %s", path.name, self.hardcover_id)


def file_name_tag(task: DownloadTask, ids: RequestIdentifiers | None) -> FileNameTag | None:
    """The tag for this task's delivered files, or None when they are not tagged.

    Never raises: a failure here delivers the files untagged.
    """
    try:
        if ids is None or not core_config.config.get("TAG_REQUEST_ID_IN_FILENAME", False):
            return None
        if is_audiobook(task.content_type):
            logger.debug("Task %s: not tagging an audiobook's file names", task.task_id)
            return None
        if is_multi_book(task):
            # One id would mislabel every other book of the pack.
            logger.debug("Task %s: not tagging the files of a multi-book pack", task.task_id)
            return None
        if not _ID.fullmatch(ids.hardcover_id):
            logger.debug(
                "Task %s: Hardcover id %s is longer than 12 digits; not tagging the file name",
                task.task_id,
                ids.hardcover_id,
            )
            return None
        return FileNameTag(hardcover_id=ids.hardcover_id, task_id=task.task_id)
    except Exception as exc:  # noqa: BLE001 - the tag must never fail a download
        logger.warning("Task %s: not tagging file names: %s", task.task_id, exc)
        return None
