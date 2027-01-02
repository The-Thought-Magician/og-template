"""How an event becomes a group: fingerprints, titles, levels, times, tags and refusals. No
network."""

from datetime import UTC, datetime

import pytest

from app.errors import grouping
from app.errors.envelope import Malformed

NOW = datetime(2027, 1, 1, 12, 0, tzinfo=UTC)
EID = "a" * 32


def _event(**extra: object) -> dict[str, object]:
    base: dict[str, object] = {
        "event_id": EID,
        "exception": {
            "values": [
                {
                    "type": "ValueError",
                    "value": "bad 42",
                    "stacktrace": {
                        "frames": [
                            {"filename": "lib.py", "function": "f", "in_app": False},
                            {
                                "filename": "app/x.py",
                                "module": "app.x",
                                "function": "g",
                                "lineno": 9,
                                "in_app": True,
                                "vars": {"a": 1},
                            },
                        ]
                    },
                }
            ]
        },
    }
    base.update(extra)
    return base


def test_title_and_culprit_come_from_the_last_exception() -> None:
    record = grouping.normalize(_event(), NOW)
    assert record.title == "ValueError: bad 42"
    assert record.kind == "ValueError"
    assert record.culprit == "app.x g"
    assert record.event_id == EID


def test_frames_keep_only_the_safe_keys() -> None:
    record = grouping.normalize(_event(), NOW)
    frames = record.data["exception"]["frames"]
    assert frames[-1] == {
        "filename": "app/x.py",
        "module": "app.x",
        "function": "g",
        "lineno": 9,
        "in_app": True,
    }


def test_same_place_groups_together_and_other_place_does_not() -> None:
    first = grouping.normalize(_event(), NOW)
    again = grouping.normalize(
        _event(
            exception={
                "values": [
                    {
                        "type": "ValueError",
                        "value": "other",
                        "stacktrace": {
                            "frames": [
                                {
                                    "filename": "app/x.py",
                                    "module": "app.x",
                                    "function": "g",
                                    "in_app": True,
                                }
                            ]
                        },
                    }
                ]
            }
        ),
        NOW,
    )
    assert first.fingerprint == again.fingerprint
    other = grouping.normalize(
        _event(exception={"values": [{"type": "KeyError", "value": "k"}]}), NOW
    )
    assert other.fingerprint != first.fingerprint


def test_sdk_fingerprint_is_used_and_default_mark_expands() -> None:
    plain = grouping.normalize(_event(fingerprint=["mine"]), NOW)
    assert plain.fingerprint != grouping.normalize(_event(), NOW).fingerprint
    mixed = grouping.normalize(_event(fingerprint=["{{ default }}", "extra"]), NOW)
    assert mixed.fingerprint != plain.fingerprint
    assert mixed.fingerprint != grouping.normalize(_event(), NOW).fingerprint


def test_message_event_without_exception_groups_by_template() -> None:
    one = grouping.normalize({"event_id": EID, "message": "user 17 failed"}, NOW)
    two = grouping.normalize({"event_id": EID, "message": "user 18 failed"}, NOW)
    assert one.kind == "message"
    assert one.title == "user 17 failed"
    assert one.fingerprint == two.fingerprint
    assert one.culprit == ""


def test_logentry_message_is_used_when_message_is_missing() -> None:
    record = grouping.normalize({"event_id": EID, "logentry": {"message": "from entry"}}, NOW)
    assert record.message == "from entry"
    assert grouping.normalize({"event_id": EID, "logentry": "not a dict"}, NOW).message == ""


def test_no_text_gives_a_plain_title() -> None:
    assert grouping.normalize({"event_id": EID}, NOW).title == "Event"


def test_level_falls_back_to_error() -> None:
    assert grouping.normalize(_event(level="warning"), NOW).level == "warning"
    assert grouping.normalize(_event(level="loud"), NOW).level == "error"
    assert grouping.normalize(_event(level=["error"]), NOW).level == "error"


def test_release_and_environment_are_cut_short() -> None:
    record = grouping.normalize(_event(release="1.0.0-" * 30, environment="prod"), NOW)
    assert record.release is not None
    assert len(record.release) == 120
    assert record.environment == "prod"
    assert grouping.normalize(_event(release=5), NOW).release is None


def test_timestamp_numbers_strings_and_bad_values() -> None:
    assert grouping.normalize(_event(timestamp=0), NOW).occurred_at == datetime(
        1970, 1, 1, tzinfo=UTC
    )
    iso = grouping.normalize(_event(timestamp="2026-12-31T23:00:00Z"), NOW).occurred_at
    assert iso == datetime(2026, 12, 31, 23, tzinfo=UTC)
    naive = grouping.normalize(_event(timestamp="2026-12-31T23:00:00"), NOW).occurred_at
    assert naive.tzinfo is not None
    assert grouping.normalize(_event(timestamp="soon"), NOW).occurred_at == NOW
    assert grouping.normalize(_event(timestamp=True), NOW).occurred_at == NOW
    assert grouping.normalize(_event(timestamp=1e30), NOW).occurred_at == NOW


def test_tags_as_dict_or_pairs_with_private_names_hidden() -> None:
    as_dict = grouping.normalize(_event(tags={"page": "home", "api_key": "x"}), NOW).data["tags"]
    assert as_dict == {"page": "home", "api_key": grouping.SECRET}
    as_pairs = grouping.normalize(_event(tags=[["page", "home"], ["bad"], "x"]), NOW).data["tags"]
    assert as_pairs == {"page": "home"}


def test_message_is_cleaned_of_an_email() -> None:
    record = grouping.normalize({"event_id": EID, "message": "mail a@b.example failed"}, NOW)
    assert "a@b.example" not in record.message


def test_event_id_with_dashes_is_accepted_and_lowercased() -> None:
    dashed = "AAAAAAAA-AAAA-AAAA-AAAA-AAAAAAAAAAAA"
    assert grouping.event_id({"event_id": dashed}) == "a" * 32


def test_event_id_that_is_not_hex_is_refused() -> None:
    with pytest.raises(Malformed, match="32 hex"):
        grouping.event_id({"event_id": "zz"})
    with pytest.raises(Malformed, match="not text"):
        grouping.event_id({"event_id": 5})


def test_missing_event_id_is_made_from_the_payload() -> None:
    made = grouping.event_id({"message": "m"})
    assert len(made) == 32
    assert made == grouping.event_id({"message": "m"})


def test_frames_are_capped_to_the_last_ones() -> None:
    frames = [{"filename": f"app/{i}.py", "function": "f", "in_app": True} for i in range(50)]
    record = grouping.normalize(
        _event(exception={"values": [{"type": "E", "stacktrace": {"frames": frames}}]}), NOW
    )
    kept = record.data["exception"]["frames"]
    assert len(kept) == grouping.KEEP_FRAMES
    assert kept[-1]["filename"] == "app/49.py"


def test_app_frame_falls_back_to_last_frame_and_empty_is_safe() -> None:
    only_lib = _event(
        exception={
            "values": [
                {
                    "type": "E",
                    "stacktrace": {
                        "frames": [{"filename": "lib.py", "function": "z", "in_app": False}]
                    },
                }
            ]
        }
    )
    assert grouping.normalize(only_lib, NOW).culprit == "lib.py z"
    no_frames = _event(exception={"values": [{"type": "E", "stacktrace": "bad"}]})
    record = grouping.normalize(no_frames, NOW)
    assert record.culprit == ""
    assert record.data["exception"]["frames"] == []
    assert grouping.normalize(_event(exception="bad"), NOW).kind == "message"


def test_message_event_has_no_exception_and_keeps_its_own_stack() -> None:
    plain = grouping.normalize({"event_id": EID, "message": "user 17 failed"}, NOW)
    assert plain.data["exception"] is None
    assert "frames" not in plain.data
    frame = {"filename": "app/x.py", "function": "f", "in_app": True}
    with_stack = grouping.normalize(
        {"event_id": EID, "message": "cache is cold", "stacktrace": {"frames": [frame]}}, NOW
    )
    assert with_stack.data["exception"] is None
    assert with_stack.data["frames"] == [frame]
