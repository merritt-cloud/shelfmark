"""Formats by Hardcover category.

Admins can limit which ebook formats are downloaded automatically depending on a
book's Hardcover category (graphic novel, poetry, ...). This module holds the
category vocabulary shared by the metadata provider, the settings UI and the rules.
"""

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
