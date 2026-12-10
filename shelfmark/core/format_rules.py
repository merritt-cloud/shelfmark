"""Formats by Hardcover category.

Admins can limit which ebook formats are downloaded automatically depending on a
book's Hardcover category (graphic novel, poetry, ...). This module holds the
category vocabulary shared by the metadata provider, the settings UI and the rules.
"""

from __future__ import annotations

from dataclasses import dataclass
from typing import TYPE_CHECKING, Any

from shelfmark.core.config import config as app_config
from shelfmark.core.formats import get_supported_formats
from shelfmark.core.logger import setup_logger
from shelfmark.core.text_match import numeral_tokens

if TYPE_CHECKING:
    from collections.abc import Iterable

    from shelfmark.metadata_providers import BookMetadata
    from shelfmark.release_sources import Release

logger = setup_logger(__name__)

CATEGORY_FORMATS_KEY = "AUTO_DOWNLOAD_CATEGORY_FORMATS"

# Hardcover's `book_category_id` -> (slug, label). Slugs are what gets stored in
# settings, so they must stay stable even if Hardcover renames a label.
HARDCOVER_CATEGORIES: dict[int, tuple[str, str]] = {
    1: ("book", "Book"),
    2: ("novella", "Novella"),
    3: ("short_story", "Short Story"),
    4: ("graphic_novel", "Graphic Novel"),
    5: ("fan_fiction", "Fan Fiction"),
    6: ("research_paper", "Research Paper"),
    7: ("poetry", "Poetry"),
    8: ("collection", "Collection"),
    9: ("web_novel", "Web Novel"),
    10: ("light_novel", "Light Novel"),
}


def category_slug(category_id: object) -> str | None:
    """Return the slug for a Hardcover category id (int or digit string), else None."""
    # bool is an int subclass; True must not read as category 1.
    if isinstance(category_id, bool):
        return None
    if isinstance(category_id, str) and category_id.isascii() and category_id.isdigit():
        category_id = int(category_id)
    if not isinstance(category_id, int):
        return None
    entry = HARDCOVER_CATEGORIES.get(category_id)
    return entry[0] if entry else None


def category_label(slug: str | None) -> str:
    """Return the display label for a category slug, or "" if it is unknown."""
    for known_slug, label in HARDCOVER_CATEGORIES.values():
        if known_slug == slug:
            return label
    return ""


def category_options() -> list[dict[str, str]]:
    """Return the categories as select options, in Hardcover id order."""
    return [{"value": slug, "label": label} for slug, label in HARDCOVER_CATEGORIES.values()]


@dataclass(frozen=True)
class FormatRule:
    """The formats a category may be downloaded in, best first."""

    category: str
    label: str
    formats: tuple[str, ...]


def _row_categories(row: object) -> list[object]:
    categories = row.get("categories") if isinstance(row, dict) else None
    return categories if isinstance(categories, list) else []


def _enabled_formats(row: object) -> list[str] | None:
    """Return a row's ticked format ids, or None if the row has none or is malformed."""
    if not isinstance(row, dict) or not isinstance(row.get("formats"), list):
        return None
    ids = [
        item["id"]
        for item in row["formats"]
        if isinstance(item, dict)
        and item.get("enabled") is True
        and isinstance(item.get("id"), str)
    ]
    return [i.strip().lower() for i in ids] or None


def rule_for(category: str | None, rows: object, supported: Iterable[str]) -> FormatRule | None:
    """Return the rule from the first usable row naming the category, else None.

    The saved value is user-editable, so anything malformed is skipped rather than raised.
    """
    if category is None or not isinstance(rows, list):
        return None
    allowed = set(supported)
    for row in rows:
        ids = _enabled_formats(row)
        if ids is None or category not in _row_categories(row):
            continue
        # A format switched off globally can never be downloaded, so it can't be accepted.
        formats = tuple(dict.fromkeys(fmt for fmt in ids if fmt in allowed))
        return FormatRule(category, category_label(category), formats)
    return None


def configured_rule(book: BookMetadata) -> FormatRule | None:
    """Return the rule for a book's category from the saved settings, or None."""
    try:
        return rule_for(
            book.category, app_config.get(CATEGORY_FORMATS_KEY, []), get_supported_formats()
        )
    except Exception:
        # A broken setting must not stop automatic downloads; fall back to no restriction.
        logger.exception("Could not read category format rules")
        return None


def release_format(release: Release, rule: FormatRule) -> str | None:
    """Return a release's format: as the source reports it, else one of the rule's named in the title."""
    reported = (release.format or "").strip().lower().removeprefix(".")
    if reported:
        return reported
    title_tokens = set(numeral_tokens(release.title))
    return next((fmt for fmt in rule.formats if fmt in title_tokens), None)


def rule_allows(release: Release, rule: FormatRule) -> bool:
    return release_format(release, rule) in rule.formats


def rule_rank(release: Release, rule: FormatRule) -> int:
    """Rank an allowed release by how early its format comes in the rule; 0 if not allowed."""
    fmt = release_format(release, rule)
    if fmt not in rule.formats:
        return 0
    return len(rule.formats) - rule.formats.index(fmt)


def no_match_detail(rule: FormatRule) -> str:
    if not rule.formats:
        return f"no enabled format in the {rule.label} override"
    names = [fmt.upper() for fmt in rule.formats]
    wanted = names[0] if len(names) == 1 else f"{', '.join(names[:-1])} or {names[-1]}"
    return f"no {wanted} release found ({rule.label})"


def rule_record(rule: FormatRule) -> dict[str, Any]:
    """Return the rule as stored on a request for its card."""
    return {"category": rule.category, "label": rule.label, "formats": list(rule.formats)}
