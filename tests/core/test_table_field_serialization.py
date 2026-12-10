"""Tests for how a TableField is serialised for the settings API."""

from shelfmark.core.settings_registry import TableField, serialize_field


def _serialized(**kwargs):
    field = TableField(key="MY_TABLE", label="Rows", columns=[], **kwargs)
    return serialize_field(field, "my_tab", include_value=False)


def test_a_table_says_whether_its_rows_collapse():
    assert _serialized(collapsible=True)["collapsible"] is True
    assert _serialized()["collapsible"] is False
