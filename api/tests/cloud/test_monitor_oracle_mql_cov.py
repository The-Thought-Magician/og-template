"""Oracle's metric query language, read into its tree: each form it takes is read as written, and
each form it does not take is refused with the reason. Nothing here reads a point."""

import pytest

from app.cloud.monitor import oracle_mql as mql
from app.cloud.monitor.common import Problem


def single(text: str) -> mql.Single:
    node = mql.parse(text)
    assert isinstance(node, mql.Single)
    return node


def refusal(text: str) -> str:
    with pytest.raises(Problem) as caught:
        mql.parse(text)
    assert caught.value.kind == "invalid"
    return caught.value.message


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ("1x", "an interval is 1m to 60m, 1h to 24h, or 1d"),
        ("0m", "an interval is 1m to 60m, 1h to 24h, or 1d"),
        ("61m", "an interval is 1m to 60m, 1h to 24h, or 1d"),
        ("2d", "an interval is 1m to 60m, 1h to 24h, or 1d"),
    ],
)
def test_an_interval_outside_the_steps_is_refused(text: str, reason: str) -> None:
    assert reason in refusal(f"cpu[{text}].mean() > 1")


def test_the_intervals_in_range_are_read_in_seconds() -> None:
    assert mql.interval_seconds("60m") == 3600
    assert mql.interval_seconds("1d") == 86400


@pytest.mark.parametrize(
    ("text", "reason"),
    [
        ('"cpu"[1m].mean() > 1', "expected a name"),
        ("cpu[m].mean() > 1", "an interval is required, such as [1m]"),
        ('cpu[1m]{host "x"}.mean() > 1', "a dimension filter uses = or =~"),
        ("cpu[1m]{host = 5}.mean() > 1", "a dimension filter compares with a text"),
        ("cpu[1m].percentile(1.5)", "a percentile is between 0.0 and 1.0"),
        ("cpu[1m].percentile(1)", "percentile takes a fraction, such as 0.99"),
        ("cpu[1m].absent(4d)", "an absence period is 1m to 3d"),
        ("cpu[1m].absent(0m)", "an absence period is 1m to 3d"),
        ("cpu[1m].absent(5x)", "an absence period is a number and m, h or d"),
        ("cpu[1m].mean() == abc", "a predicate compares with a number or a text"),
        ("cpu[1m].mean() in (1", "expected ')'"),
        ("cpu[1m].mean() not 5", "expected 'in'"),
        ("cpu[1m].mean() > 1 extra", "unexpected text"),
    ],
)
def test_a_query_outside_the_language_is_refused_with_the_reason(text: str, reason: str) -> None:
    assert reason in refusal(text)


def test_a_filter_option_longer_than_the_wildcard_limit_is_refused() -> None:
    long_option = "a" * (mql.MAX_WILDCARD + 1)
    text = f'cpu[1m]{{host =~ "{long_option}"}}.mean() > 1'
    assert "a filter option is at most 256 characters" in refusal(text)
    fits = f'cpu[1m]{{host =~ "{"a" * mql.MAX_WILDCARD}"}}.mean() > 1'
    assert single(fits).filters[0].value == "a" * mql.MAX_WILDCARD


def test_a_percentile_reads_as_a_fraction() -> None:
    assert single("cpu[1m].percentile(0.99)").stat == mql.Stat("percentile", 0.99)


def test_an_absence_period_reads_in_seconds_and_defaults_to_two_hours() -> None:
    assert single("cpu[1m].absent(30m)").stat == mql.Stat("absent", 1800)
    assert single("cpu[1m].absent()").stat == mql.Stat("absent", mql.DEFAULT_ABSENT)


def test_a_predicate_may_compare_with_a_text_or_list_numbers_and_texts() -> None:
    equal = single('cpu[1m].mean() == "x"')
    assert equal.predicate == mql.Predicate("==", ("x",))
    listed = single('cpu[1m].mean() in (1, "a", 2.5)')
    assert listed.predicate == mql.Predicate("in", (1, "a", 2.5))
    missing = single("cpu[1m].mean() not in (1, 2)")
    assert missing.predicate == mql.Predicate("notin", (1, 2))


def test_a_predicate_may_be_absent() -> None:
    assert single("cpu[1m].mean() absent").predicate == mql.Predicate("absent")


def test_a_group_by_may_name_several_dimensions() -> None:
    assert single("cpu[1m].groupBy(host, zone).mean()").group_by == ("host", "zone")


def test_the_leaves_of_a_joined_query_are_listed_in_order() -> None:
    text = "cpu[1m].mean() > 1 && mem[1m].mean() > 2 || disk[1m].mean() > 3"
    assert [leaf.metric for leaf in mql.leaves(mql.parse(text))] == ["cpu", "mem", "disk"]
