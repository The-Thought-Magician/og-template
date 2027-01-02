"""Amazon's composite alarm rules without the database: a rule reads its words, its groups and its
constants, names the alarms it reads, and is true or false by the states of those alarms. A rule
that does not read, that has text after its end, or that has a word it does not know is refused.
No cloud is called."""

import pytest

from app.cloud.monitor import amazon_rules
from app.cloud.monitor.common import Problem


@pytest.mark.parametrize(
    "rule",
    ["", "   ", "BOGUS", "AND", "TRUE TRUE", "(TRUE TRUE)", 'ALARM("a") AND'],
)
def test_a_rule_that_does_not_read_is_refused(rule: str) -> None:
    with pytest.raises(Problem):
        amazon_rules.parse_rule(rule)


def test_a_constant_rule_is_true_or_false_and_names_no_alarm() -> None:
    tree, refs = amazon_rules.parse_rule("FALSE OR TRUE")
    assert refs == []
    assert amazon_rules.truth(tree, {}) is True
    false_tree, _ = amazon_rules.parse_rule("FALSE")
    assert amazon_rules.truth(false_tree, {}) is False


def test_a_rule_names_its_alarms_and_reads_their_states() -> None:
    tree, refs = amazon_rules.parse_rule('ALARM("a") AND OK("b")')
    assert refs == ["a", "b"]
    assert amazon_rules.truth(tree, {"a": "ALARM", "b": "OK"}) is True
    assert amazon_rules.truth(tree, {"a": "ALARM", "b": "ALARM"}) is False
