"""The window that lets a key through a set number of times: its limit, each key on its own, the
times that pass again, and a key with none left being forgotten."""

import pytest

from app import rate


@pytest.fixture
def clock(monkeypatch: pytest.MonkeyPatch) -> list[float]:
    """The time the window reads, which the test moves on by hand."""
    now = [100.0]
    monkeypatch.setattr(rate.time, "monotonic", lambda: now[0])
    return now


def test_a_key_gets_its_limit_and_then_again_when_the_time_passes(clock: list[float]) -> None:
    window = rate.Window(2, 10.0)
    assert window.take("ana") and window.take("ana")
    assert not window.take("ana")
    clock[0] = 109.9
    assert not window.take("ana")
    clock[0] = 110.0
    assert window.take("ana")


def test_each_key_has_its_own_limit(clock: list[float]) -> None:
    window = rate.Window(1, 10.0)
    assert window.take("ana")
    assert window.take("bo")
    assert not window.take("ana")


def test_a_key_with_no_times_left_is_forgotten(clock: list[float]) -> None:
    window = rate.Window(0, 10.0)
    assert not window.take("ana")
    assert "ana" not in window.times


def test_a_key_with_times_left_is_kept_until_they_pass(clock: list[float]) -> None:
    window = rate.Window(1, 10.0)
    assert window.take("ana")
    assert list(window.times) == ["ana"]
    clock[0] = 111.0
    assert window.take("ana")
    assert list(window.times) == ["ana"]
