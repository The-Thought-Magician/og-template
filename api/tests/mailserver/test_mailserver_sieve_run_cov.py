"""What a Sieve script does to one message (app/mailserver/sieve_run.py): the else branch, the
constant tests, anyof, the header, address and envelope tests with their lists, the flags, the
comparator, the :matches pattern, and a folder named twice is stored once. Each test runs a real
script through `evaluate` and checks the folders, the redirects or the reject."""

import pytest

from app.mailserver.sieve_parse import SieveError
from app.mailserver.sieve_run import Envelope, Outcome, evaluate

MESSAGE = (
    b"From: Ann <ann@example.com>\r\n"
    b"To: Bob <bob@example.net>\r\n"
    b"Subject: Hello\r\n"
    b"X-Tag: alpha beta\r\n"
    b"\r\n"
    b"body\r\n"
)
ENVELOPE = Envelope(sender="ann@example.com", recipient="bob@example.net")
REQUIRE = 'require ["copy", "envelope", "fileinto", "imap4flags"];\n'


def _run(script: str, raw: bytes = MESSAGE) -> Outcome:
    return evaluate(REQUIRE + script, raw, ENVELOPE)


def test_the_else_branch_runs_when_the_test_fails() -> None:
    outcome = _run('if header :is "subject" "Other" { fileinto "Yes"; } else { fileinto "No"; }')
    assert outcome.stores == [("No", ())]


def test_flags_are_set_removed_and_added_before_the_copy_is_stored() -> None:
    script = (
        r'setflag ["\\Seen", "\\Answered"];'
        + "\n"
        + r'removeflag "\\Seen";'
        + "\n"
        + r'addflag "\\Flagged";'
        + "\n"
        + 'fileinto "Archive";\n'
    )
    outcome = _run(script)
    assert outcome.stores == [("Archive", ("\\Answered", "\\Flagged"))]


def test_a_false_test_never_runs_its_block() -> None:
    outcome = _run('if false { fileinto "Never"; }')
    assert outcome.stores == [("INBOX", ())]


def test_anyof_runs_its_block_when_one_test_is_true() -> None:
    outcome = _run('if anyof(false, header :is "subject" "Hello") { fileinto "Any"; }')
    assert outcome.stores == [("Any", ())]


def test_a_header_test_that_matches_nothing_is_false() -> None:
    outcome = _run('if header :is "subject" "Nope" { fileinto "Never"; }')
    assert outcome.stores == [("INBOX", ())]


def test_a_header_test_checks_each_name_until_one_is_present() -> None:
    outcome = _run('if header :contains ["X-Missing", "X-Tag"] "beta" { fileinto "Tagged"; }')
    assert outcome.stores == [("Tagged", ())]


def test_address_tests_compare_the_whole_address_or_one_part() -> None:
    assert _run('if address :is "from" "ann@example.com" { fileinto "All"; }').stores == [
        ("All", ())
    ]
    assert _run('if address :localpart :is "to" "bob" { fileinto "Local"; }').stores == [
        ("Local", ())
    ]
    assert _run('if address :domain :is "from" "example.com" { fileinto "Dom"; }').stores == [
        ("Dom", ())
    ]


def test_an_empty_address_in_a_header_is_skipped_and_the_others_are_tried() -> None:
    raw = b"To: Nobody <>, Bob <bob@example.net>\r\nSubject: x\r\n\r\nbody\r\n"
    outcome = _run('if address :is "to" "bob@example.net" { fileinto "Found"; }', raw)
    assert outcome.stores == [("Found", ())]


def test_envelope_tests_match_the_sender_and_the_recipient() -> None:
    assert _run('if envelope :is "from" "ann@example.com" { fileinto "Sent"; }').stores == [
        ("Sent", ())
    ]
    assert _run('if envelope :is ["to"] ["bob@example.net"] { fileinto "Got"; }').stores == [
        ("Got", ())
    ]


def test_an_envelope_name_that_is_neither_from_nor_to_is_skipped() -> None:
    outcome = _run('if envelope :is ["x-other", "to"] ["bob@example.net"] { fileinto "Got"; }')
    assert outcome.stores == [("Got", ())]


def test_an_envelope_test_with_no_name_that_matches_is_false() -> None:
    outcome = _run('if envelope :is ["from", "to"] ["nobody@example.org"] { fileinto "Never"; }')
    assert outcome.stores == [("INBOX", ())]


def test_a_comparator_is_read_and_a_case_sensitive_one_is_exact() -> None:
    folded = _run('if header :is "subject" "hello" { fileinto "Folded"; }')
    assert folded.stores == [("Folded", ())]
    exact = _run('if header :comparator "i;octet" :is "subject" "hello" { fileinto "Exact"; }')
    assert exact.stores == [("INBOX", ())]
    exact_match = _run('if header :comparator "i;octet" :is "subject" "Hello" { fileinto "Same"; }')
    assert exact_match.stores == [("Same", ())]


def test_matches_takes_a_star_a_question_mark_and_a_repeated_star() -> None:
    assert _run('if header :matches "subject" "H*o" { fileinto "Star"; }').stores == [("Star", ())]
    assert _run('if header :matches "subject" "H?llo" { fileinto "Any"; }').stores == [("Any", ())]
    assert _run('if header :matches "subject" "H**o" { fileinto "Twice"; }').stores == [
        ("Twice", ())
    ]


def test_a_pattern_that_fails_moves_on_to_the_next_key() -> None:
    outcome = _run('if header :matches "subject" ["zzz*", "H*o"] { fileinto "Second"; }')
    assert outcome.stores == [("Second", ())]


def test_a_folder_named_twice_is_stored_once() -> None:
    outcome = _run('fileinto "Dup";\nfileinto "Dup";\n')
    assert outcome.stores == [("Dup", ())]


def test_two_header_tests_in_one_script_read_the_headers_once_and_both_see_them() -> None:
    script = (
        'if header :is "subject" "Hello" { fileinto "First"; }\n'
        'if header :is "x-tag" "alpha beta" { fileinto "Second"; }\n'
    )
    outcome = _run(script)
    assert outcome.stores == [("First", ()), ("Second", ())]


def test_a_script_that_files_into_too_many_folders_for_one_message_is_refused() -> None:
    script = "".join(f'fileinto "F{number}";\n' for number in range(21))
    with pytest.raises(SieveError, match="too many folders or addresses"):
        _run(script)


def test_a_plain_redirect_replaces_the_inbox_copy_and_a_copy_keeps_it() -> None:
    plain = _run('redirect "away@example.net";\n')
    assert plain.redirects == ["away@example.net"]
    assert plain.stores == []
    copied = _run('redirect :copy "away@example.net";\n')
    assert copied.redirects == ["away@example.net"]
    assert copied.stores == [("INBOX", ())]
