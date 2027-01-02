"""Datadog tags: a name and a value, with the characters that break the tag cleaned out."""

import pytest

from app.platforms.metrics.datadog import _tag


@pytest.mark.parametrize(
    ("name", "value", "tag"),
    [
        ("env", "prod", "env:prod"),
        # A colon in a name would split the tag in two, so it becomes _.
        ("bad name:x{", "v{1}", "bad_name_x_:v_1_"),
        ("service", "", "service:none"),
        ("", "value", "none:value"),
        # A colon is kept in a value, as in a host:port.
        ("host", "a:8080", "host:a:8080"),
    ],
)
def test_a_tag_is_a_clean_name_and_value(name: str, value: str, tag: str) -> None:
    assert _tag(name, value) == tag
