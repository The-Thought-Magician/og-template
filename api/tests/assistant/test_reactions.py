import pytest

from app.assistant import reactions
from app.assistant.reactions import ALLOWED, DEFAULTS, RUDE, Call, outcome, pick, plain


def test_every_default_is_allowed_by_telegram_and_none_is_rude() -> None:
    assert len(ALLOWED) == len(set(ALLOWED)) == 73
    for choices in DEFAULTS.values():
        assert len(choices) > 1
        assert set(choices) <= set(ALLOWED) - RUDE
    assert RUDE <= set(ALLOWED)


@pytest.mark.parametrize(
    ("given", "found"),
    [("\u2764\ufe0f", "\u2764"), (" \u2764\ufe0f\u200d\U0001f525 ", "\u2764\u200d\U0001f525")],
)
def test_the_variation_mark_phones_add_is_taken_off(given: str, found: str) -> None:
    assert plain(given) == found
    assert found in ALLOWED


def test_the_same_emoji_is_not_picked_twice_in_a_row() -> None:
    assert {pick(["a", "b"], "a") for _ in range(20)} == {"b"}
    assert {pick(["a", "b", "c"], "b") for _ in range(100)} == {"a", "c"}
    assert pick(["a"], "a") == "a"
    assert pick([], None) is None


def call(tool: str, status: str = "done", emoji: str = "") -> Call:
    return (tool, status, {"emoji": emoji} if emoji else {})


@pytest.mark.parametrize(
    ("calls", "error", "expected"),
    [
        ([], None, ("done", "")),
        ([call("search_mail")], None, ("done", "")),
        ([call("create_reminder")], None, ("saved", "")),
        ([call("create_event")], None, ("saved", "")),
        ([call("change_event")], None, ("saved", "")),
        ([call("react", emoji="x")], None, ("done", "x")),
        ([call("create_event"), call("react", emoji="x")], None, ("saved", "x")),
        ([call("react", "refused", "x")], None, ("done", "")),
        ([call("send_email", "waiting"), call("react", emoji="x")], None, ("waiting", "")),
        ([call("send_email", "waiting"), call("read_mail", "failed")], "failed", ("waiting", "")),
        ([call("create_reminder"), call("read_mail", "failed")], None, ("failed", "")),
        ([call("save_note", "refused")], None, ("failed", "")),
        ([call("send_email", "unknown")], None, ("failed", "")),
        ([call("send_email", "running")], None, ("failed", "")),
        ([call("react", emoji="x")], "failed", ("failed", "")),
        ([call("save_note", "failed")], "stopped", ("stopped", "")),
        # A call that was corrected by a later one of the same tool is not a failure.
        ([call("create_event", "refused"), call("create_event")], None, ("saved", "")),
        ([call("read_mail", "failed"), call("read_mail")], None, ("done", "")),
        ([call("create_event"), call("create_event", "refused")], None, ("failed", "")),
        ([call("save_note", "refused"), call("create_event")], None, ("failed", "")),
        ([call("send_email", "failed"), call("send_email", "waiting")], None, ("waiting", "")),
        ([call("send_email", "unknown"), call("send_email")], None, ("failed", "")),
        ([call("send_email", "running"), call("send_email")], None, ("failed", "")),
    ],
)
def test_the_moment_comes_from_what_the_gate_recorded(
    calls: list[Call], error: reactions.Error | None, expected: tuple[str, str]
) -> None:
    assert outcome(calls, error) == expected
