import pytest

from shelfmark.core import format_rules
from shelfmark.core.format_rules import FormatRule
from shelfmark.metadata_providers import BookMetadata
from shelfmark.release_sources import Release, ReleaseProtocol

SUPPORTED = ["epub", "pdf", "cbz", "cbr"]
RULE = FormatRule("graphic_novel", "Graphic Novel", ("cbz", "cbr"))


class _Config:
    def __init__(self, **values):
        self.values = values

    def get(self, key, default=None, user_id=None):
        return self.values.get(key, default)


def _row(categories, *formats):
    return {
        "categories": categories,
        "formats": [{"id": fmt, "enabled": True} for fmt in formats],
    }


def _release(**overrides):
    fields = {
        "source": "prowlarr",
        "source_id": "rel-1",
        "title": "Saga",
        "format": "cbz",
        "protocol": ReleaseProtocol.TORRENT,
        "seeders": 10,
    }
    fields.update(overrides)
    return Release(**fields)


def _book(**overrides):
    fields = {
        "provider": "hardcover",
        "provider_id": "42",
        "title": "Saga",
        "authors": ["Brian K. Vaughan"],
        "category": "graphic_novel",
    }
    fields.update(overrides)
    return BookMetadata(**fields)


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


def test_no_rows_means_no_rule():
    assert format_rules.rule_for("graphic_novel", [], SUPPORTED) is None


def test_a_book_without_a_category_has_no_rule():
    assert format_rules.rule_for(None, [_row(["graphic_novel"], "cbz")], SUPPORTED) is None


def test_a_row_gives_its_enabled_formats_in_order():
    rule = format_rules.rule_for(
        "graphic_novel", [_row(["graphic_novel"], "cbr", "cbz")], SUPPORTED
    )
    assert rule == FormatRule("graphic_novel", "Graphic Novel", ("cbr", "cbz"))


def test_one_row_can_cover_several_categories():
    rows = [_row(["light_novel", "web_novel"], "epub")]
    assert format_rules.rule_for("web_novel", rows, SUPPORTED).formats == ("epub",)


def test_the_first_row_naming_a_category_wins():
    rows = [_row(["graphic_novel"], "cbz"), _row(["graphic_novel"], "pdf")]
    assert format_rules.rule_for("graphic_novel", rows, SUPPORTED).formats == ("cbz",)


def test_an_unticked_format_is_not_part_of_the_rule():
    rows = [
        {
            "categories": ["graphic_novel"],
            "formats": [{"id": "pdf", "enabled": False}, {"id": "cbz", "enabled": True}],
        }
    ]
    assert format_rules.rule_for("graphic_novel", rows, SUPPORTED).formats == ("cbz",)


def test_a_row_with_nothing_ticked_is_ignored():
    rows = [
        {"categories": ["graphic_novel"], "formats": [{"id": "cbz", "enabled": False}]},
        _row(["graphic_novel"], "cbr"),
    ]
    assert format_rules.rule_for("graphic_novel", rows, SUPPORTED).formats == ("cbr",)


def test_a_format_disabled_globally_is_dropped():
    rule = format_rules.rule_for(
        "graphic_novel", [_row(["graphic_novel"], "cbz", "cbr")], ["epub", "cbr"]
    )
    assert rule.formats == ("cbr",)


def test_a_rule_whose_formats_are_all_disabled_globally_still_exists_and_allows_nothing():
    rule = format_rules.rule_for("graphic_novel", [_row(["graphic_novel"], "cbz")], ["epub"])
    assert rule is not None
    assert rule.formats == ()
    assert format_rules.no_match_detail(rule) == "no enabled format in the Graphic Novel override"


def test_format_ids_are_lowercased_and_deduplicated():
    rows = [_row(["graphic_novel"], "CBZ", "cbz", "cbr")]
    assert format_rules.rule_for("graphic_novel", rows, SUPPORTED).formats == ("cbz", "cbr")


@pytest.mark.parametrize(
    "rows",
    [
        None,
        "x",
        [None],
        ["cbz"],
        [{"categories": "graphic_novel", "formats": None}],
        [{"categories": ["graphic_novel"], "formats": ["cbz"]}],
        [{"categories": ["graphic_novel"], "formats": [{"id": 5, "enabled": True}]}],
    ],
)
def test_a_malformed_saved_value_is_ignored_without_raising(rows):
    assert format_rules.rule_for("graphic_novel", rows, SUPPORTED) is None


def test_a_malformed_row_does_not_hide_a_good_one():
    rows = [{"categories": ["graphic_novel"], "formats": None}, _row(["graphic_novel"], "cbz")]
    assert format_rules.rule_for("graphic_novel", rows, SUPPORTED).formats == ("cbz",)


@pytest.mark.parametrize("reported", ["cbz", "CBZ", ".cbz", " Cbz "])
def test_a_reported_format_is_read_whatever_its_case_or_dot(reported):
    assert format_rules.release_format(_release(format=reported, title="Saga"), RULE) == "cbz"


def test_the_format_is_read_from_the_title_when_the_source_reports_none():
    release = _release(format=None, title="Saga v01 (2012) [CBR]")
    assert format_rules.release_format(release, RULE) == "cbr"


def test_a_format_in_the_title_must_be_a_whole_word():
    assert (
        format_rules.release_format(_release(format=None, title="Saga cbzine edition"), RULE)
        is None
    )


def test_a_reported_format_beats_the_title():
    release = _release(format="pdf", title="Saga.cbz")
    assert format_rules.release_format(release, RULE) == "pdf"
    assert format_rules.rule_allows(release, RULE) is False


def test_a_release_with_no_format_anywhere_is_not_allowed():
    release = _release(format=None, title="Saga Volume 1", content_type="ebook")
    assert format_rules.rule_allows(release, RULE) is False


def test_earlier_formats_rank_higher_and_others_rank_zero():
    cbz = format_rules.rule_rank(_release(format="cbz"), RULE)
    cbr = format_rules.rule_rank(_release(format="cbr"), RULE)
    assert cbz > cbr > 0
    assert format_rules.rule_rank(_release(format="pdf"), RULE) == 0


def test_the_no_match_detail_names_the_formats_and_the_category():
    assert format_rules.no_match_detail(RULE) == "no CBZ or CBR release found (Graphic Novel)"
    one = FormatRule("light_novel", "Light Novel", ("epub",))
    assert format_rules.no_match_detail(one) == "no EPUB release found (Light Novel)"
    three = FormatRule("graphic_novel", "Graphic Novel", ("cbz", "cbr", "pdf"))
    assert format_rules.no_match_detail(three) == "no CBZ, CBR or PDF release found (Graphic Novel)"


def test_the_record_for_the_request_card():
    assert format_rules.rule_record(RULE) == {
        "category": "graphic_novel",
        "label": "Graphic Novel",
        "formats": ["cbz", "cbr"],
    }


def test_configured_rule_reads_the_setting(monkeypatch):
    config = _Config(AUTO_DOWNLOAD_CATEGORY_FORMATS=[_row(["graphic_novel"], "cbz", "cbr")])
    monkeypatch.setattr(format_rules, "app_config", config)
    monkeypatch.setattr(format_rules, "get_supported_formats", lambda: SUPPORTED)
    assert format_rules.configured_rule(_book()) == RULE
    assert format_rules.configured_rule(_book(category=None)) is None


def test_a_settings_failure_means_no_rule(monkeypatch):
    class _Broken:
        def get(self, *args, **kwargs):
            raise RuntimeError("settings unavailable")

    monkeypatch.setattr(format_rules, "app_config", _Broken())
    assert format_rules.configured_rule(_book()) is None
