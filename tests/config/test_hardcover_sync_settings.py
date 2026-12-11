"""Tests for the Hardcover Sync settings tab registration and action buttons."""

import shelfmark.config.hardcover_sync_settings  # noqa: F401 - registers the tab
from shelfmark.core import settings_registry


def _field_map():
    tab = settings_registry.get_settings_tab("hardcover_sync")
    assert tab is not None
    return {field.key: field for field in tab.fields if hasattr(field, "key")}


def test_tab_is_registered():
    tab = settings_registry.get_settings_tab("hardcover_sync")

    assert tab is not None
    assert tab.display_name == "Hardcover Sync"


def test_everything_is_off_by_default():
    fields = _field_map()

    assert fields["HARDCOVER_SYNC_ENABLED"].default is False
    assert fields["AUTO_DOWNLOAD_ENABLED"].default is False


def test_the_setting_is_off_by_default_and_sits_under_automatic_downloads():
    tab = settings_registry.get_settings_tab("hardcover_sync")
    assert tab is not None
    keys = [getattr(field, "key", None) for field in tab.fields]
    field = _field_map()["AUTO_DOWNLOAD_ON_REQUEST"]

    assert keys.index("AUTO_DOWNLOAD_ON_REQUEST") == keys.index("AUTO_DOWNLOAD_ENABLED") + 1
    assert field.default is False
    assert field.env_supported is True
    assert field.label == "Download requests as they come in"
    assert field.description == (
        "Try a new request straight away instead of waiting for the next sync interval. "
        "Needs automatic downloads to be on."
    )


def test_schedule_and_content_type_defaults():
    fields = _field_map()

    assert fields["HARDCOVER_SYNC_INTERVAL"].default == 6
    assert fields["HARDCOVER_SYNC_INTERVAL"].min_value == 1
    assert fields["HARDCOVER_SYNC_INTERVAL_UNIT"].default == "hours"
    assert fields["HARDCOVER_SYNC_CONTENT_TYPE"].default == "audiobook"
    assert fields["HARDCOVER_SYNC_STATUSES"].default == "1"
    assert fields["AUTO_DOWNLOAD_SOURCE_PRIORITY"].default == []


def test_failed_downloads_are_retried_after_a_week_and_it_can_be_turned_off():
    field = _field_map()["AUTO_DOWNLOAD_RETRY_DAYS"]

    assert field.default == 7
    assert field.min_value == 0  # 0 is the off switch


def test_shelf_options_come_from_hardcover_statuses():
    options = _field_map()["HARDCOVER_SYNC_STATUSES"].options()

    assert {"value": "1", "label": "Want to Read"} in options


def test_action_buttons_are_registered():
    fields = _field_map()

    assert fields["sync_now"].callback is not None
    assert fields["sync_now_admin"].callback is not None
    assert fields["sync_now"].label == "Sync (all)"
    assert fields["sync_now_admin"].label == "Sync (admin)"


def test_sync_now_reports_busy_when_a_run_is_active(monkeypatch):
    monkeypatch.setattr("shelfmark.core.hardcover_scheduler.trigger_async", lambda **_: False)

    result = settings_registry.execute_action("hardcover_sync", "sync_now")

    assert result["success"] is False
    assert "already running" in result["message"]


def test_sync_now_starts_a_forced_run(monkeypatch):
    seen = []

    def _trigger(**kwargs):
        seen.append(kwargs)
        return True

    monkeypatch.setattr("shelfmark.core.hardcover_scheduler.trigger_async", _trigger)

    result = settings_registry.execute_action("hardcover_sync", "sync_now")

    assert result["success"] is True
    assert seen == [{"force": True, "scope": "all"}]


def test_sync_admin_starts_a_forced_admin_only_run(monkeypatch):
    seen = []

    def _trigger(**kwargs):
        seen.append(kwargs)
        return True

    monkeypatch.setattr("shelfmark.core.hardcover_scheduler.trigger_async", _trigger)

    result = settings_registry.execute_action("hardcover_sync", "sync_now_admin")

    assert result["success"] is True
    assert seen == [{"force": True, "scope": "admin"}]


def test_request_as_offers_both_and_ebook_sources_have_their_own_priority_list():
    fields = _field_map()
    options = fields["HARDCOVER_SYNC_CONTENT_TYPE"].options
    values = {o["value"] for o in (options() if callable(options) else options)}

    assert values == {"audiobook", "ebook", "both"}
    assert "AUTO_DOWNLOAD_EBOOK_SOURCE_PRIORITY" in fields
    assert fields["AUTO_DOWNLOAD_EBOOK_SOURCE_PRIORITY"].default == []


def test_category_formats_table_is_registered_and_empty_by_default():
    field = _field_map()["AUTO_DOWNLOAD_CATEGORY_FORMATS"]

    assert isinstance(field, settings_registry.TableField)
    assert field.default == []
    assert field.add_label == "Add override"
    assert field.env_supported is False


def test_the_overrides_table_collapses_its_rows():
    field = _field_map()["AUTO_DOWNLOAD_CATEGORY_FORMATS"]

    assert field.collapsible is True


def test_category_formats_columns_offer_the_categories_and_the_supported_formats(monkeypatch):
    monkeypatch.setattr(
        "shelfmark.config.hardcover_sync_settings.get_supported_formats",
        lambda: ["epub", "cbz", "cbr"],
    )
    field = _field_map()["AUTO_DOWNLOAD_CATEGORY_FORMATS"]

    columns = field.columns() if callable(field.columns) else field.columns
    by_key = {column["key"]: column for column in columns}

    assert by_key["categories"]["type"] == "multiselect"
    assert len(by_key["categories"]["options"]) == 10
    assert {"value": "graphic_novel", "label": "Graphic Novel"} in by_key["categories"]["options"]
    assert by_key["categories"]["uniqueAcrossRows"] is True
    assert by_key["categories"]["uniqueHint"] == "Already in another override"
    assert by_key["formats"]["type"] == "orderedlist"
    assert by_key["formats"]["options"] == [
        {"value": "epub", "label": "EPUB"},
        {"value": "cbz", "label": "CBZ"},
        {"value": "cbr", "label": "CBR"},
    ]


def test_a_format_without_a_known_label_is_labelled_by_its_upper_cased_id(monkeypatch):
    monkeypatch.setattr(
        "shelfmark.config.hardcover_sync_settings.get_supported_formats", lambda: ["lit"]
    )
    field = _field_map()["AUTO_DOWNLOAD_CATEGORY_FORMATS"]

    formats = next(column for column in field.columns() if column["key"] == "formats")

    assert formats["options"] == [{"value": "lit", "label": "LIT"}]


def test_the_overrides_are_their_own_last_section_below_the_sync_buttons():
    tab = settings_registry.get_settings_tab("hardcover_sync")
    keys = [f.key for f in tab.fields if hasattr(f, "key")]

    # The sync buttons act on the whole tab; kept above so they do not read as part of this section.
    assert keys[-2:] == ["category_formats_heading", "AUTO_DOWNLOAD_CATEGORY_FORMATS"]
    assert keys.index("sync_now") < keys.index("category_formats_heading")


def test_a_saved_override_round_trips_through_the_settings_registry(tmp_path, monkeypatch):
    from shelfmark.core import format_rules
    from shelfmark.core.config import config
    from shelfmark.metadata_providers import BookMetadata

    # Work on copies of the shared config so the original state comes back afterwards.
    monkeypatch.setattr(settings_registry, "_get_config_dir", lambda: tmp_path)
    for name in ("_cache", "_field_map"):
        monkeypatch.setattr(config, name, dict(getattr(config, name)))
    for name in ("_loaded", "_last_refresh_time"):
        monkeypatch.setattr(config, name, getattr(config, name))
    monkeypatch.setattr(format_rules, "get_supported_formats", lambda: ["epub", "cbz", "cbr"])

    rows = [
        {
            "categories": ["graphic_novel"],
            "formats": [{"id": "cbr", "enabled": True}, {"id": "cbz", "enabled": True}],
        }
    ]
    result = settings_registry.update_settings(
        "hardcover_sync", {"AUTO_DOWNLOAD_CATEGORY_FORMATS": rows}
    )

    assert result["success"] is True
    saved = settings_registry.load_config_file("hardcover_sync")
    assert saved["AUTO_DOWNLOAD_CATEGORY_FORMATS"] == rows
    field = _field_map()["AUTO_DOWNLOAD_CATEGORY_FORMATS"]
    shown = settings_registry.serialize_field(field, "hardcover_sync")["value"]
    assert shown == rows
    book = BookMetadata(
        provider="hardcover", provider_id="1", title="Saga", category="graphic_novel"
    )
    assert format_rules.configured_rule(book).formats == ("cbr", "cbz")
