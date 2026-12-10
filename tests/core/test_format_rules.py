import pytest

from shelfmark.core import format_rules


@pytest.mark.parametrize(
    ("category_id", "slug"), [(1, "book"), (4, "graphic_novel"), (10, "light_novel")]
)
def test_a_hardcover_category_id_maps_to_its_slug(category_id, slug):
    assert format_rules.category_slug(category_id) == slug


@pytest.mark.parametrize("category_id", [None, 0, 11, "4x", "", [], 4.5])
def test_an_unknown_category_id_gives_no_category(category_id):
    assert format_rules.category_slug(category_id) is None


def test_a_numeric_string_id_is_understood():
    assert format_rules.category_slug("4") == "graphic_novel"


def test_all_ten_categories_are_offered_in_hardcover_order():
    options = format_rules.category_options()
    assert [o["value"] for o in options][:4] == ["book", "novella", "short_story", "graphic_novel"]
    assert len(options) == 10
    assert {"value": "graphic_novel", "label": "Graphic Novel"} in options


def test_a_slug_has_a_label_and_an_unknown_one_has_none():
    assert format_rules.category_label("short_story") == "Short Story"
    assert format_rules.category_label("nope") == ""
    assert format_rules.category_label(None) == ""
