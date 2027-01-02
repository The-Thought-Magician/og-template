"""Sieve scripts: reading and checking (sieve_parse), running on a message (sieve_run), and the
command line's size reading (cli). No database and no network."""

import pytest

from app.mailserver import cli
from app.mailserver.sieve_parse import SieveError, parse
from app.mailserver.sieve_run import Envelope, Outcome, _glob, evaluate

MAIL = (
    b"From: Ann <ann@example.com>\r\n"
    b"To: bob@example.net\r\n"
    b"Subject: Weekly Report\r\n"
    b"X-Spam: yes\r\n"
    b"\r\n"
    b"Numbers are in the sheet.\r\n"
)
ENV = Envelope(sender="ann@example.com", recipient="bob@example.net")


def run(script: str, raw: bytes = MAIL, env: Envelope = ENV) -> Outcome:
    return evaluate(script, raw, env)


def test_no_action_keeps_in_inbox() -> None:
    out = run('require ["fileinto"];')
    assert out.stores == [("INBOX", ())]


def test_fileinto_cancels_the_implicit_keep() -> None:
    out = run('require ["fileinto"];\nfileinto "Reports";')
    assert out.stores == [("Reports", ())]


def test_copy_keeps_the_implicit_keep() -> None:
    out = run('require ["fileinto", "copy"];\nfileinto :copy "Reports";')
    assert out.stores == [("Reports", ()), ("INBOX", ())]


def test_header_and_address_tests() -> None:
    script = (
        'require ["fileinto"];\n'
        'if header :contains "subject" "weekly" { fileinto "Weekly"; }\n'
        'elsif address :domain :is "from" "example.com" { fileinto "Ann"; }\n'
        'else { fileinto "Other"; }\n'
    )
    assert run(script).stores == [("Weekly", ())]


def test_address_localpart_and_envelope_tests() -> None:
    script = (
        'require ["fileinto", "envelope"];\n'
        'if envelope :localpart :is "from" "ann" { fileinto "Ann"; }\n'
    )
    assert run(script).stores == [("Ann", ())]


def test_exists_size_and_not() -> None:
    script = (
        'require ["fileinto"];\n'
        'if allof (exists "X-Spam", not size :over 10M) { fileinto "Junk"; }\n'
    )
    assert run(script).stores == [("Junk", ())]


def test_match_types_and_glob() -> None:
    script = 'require ["fileinto"];\nif header :matches "subject" "weekly*" { fileinto "W"; }\n'
    assert run(script).stores == [("W", ())]
    assert _glob("a?c*", "abcdef")
    assert not _glob("a?c", "abd")
    assert _glob("*", "")
    assert _glob(r"a\*b", "a*b")
    assert not _glob(r"a\*b", "axb")


def test_flags_apply_to_the_copies() -> None:
    script = 'require ["fileinto", "imap4flags"];\naddflag "\\\\Seen";\nfileinto "Done";'
    assert run(script).stores == [("Done", ("\\Seen",))]


def test_discard_and_stop() -> None:
    assert run('require ["fileinto"];\ndiscard;').stores == []
    assert run('require ["fileinto"];\nfileinto "A";\nstop;\nfileinto "B";').stores == [("A", ())]


def test_reject_refuses_the_message() -> None:
    out = run('require ["reject"];\nreject "no thanks";')
    assert out.reject == "no thanks"
    assert out.stores == []


def test_redirect_is_listed_and_a_copy_keeps_inbox() -> None:
    out = run('require ["copy"];\nredirect :copy "next@example.org";')
    assert out.redirects == ["next@example.org"]
    assert out.stores == [("INBOX", ())]


def test_multiline_text_and_dot_stuffing() -> None:
    script = (
        'require ["fileinto"];\n'
        'if header :is "subject" text:\nWeekly Report\n.\n{ fileinto "Y"; }\n'
    )
    assert run(script).stores == [("Y", ())]


def test_comments_and_size_units() -> None:
    script = (
        '# a note\n/* a block */ require ["fileinto"];\nif size :under 1K { fileinto "Small"; }'
    )
    assert run(script).stores == [("Small", ())]
    script = 'require ["fileinto"];\nif size :over 1K { fileinto "Big"; }'
    assert run(script).stores == [("INBOX", ())]


@pytest.mark.parametrize(
    "script",
    [
        'fileinto "x";',
        'require ["vacation"];',
        'require ["fileinto"];\nfileinto "x"',
        'require ["fileinto"];\nif header "x" { fileinto "y"; ',
        'require ["fileinto"];\nvacation "away";',
        'require ["fileinto"];\nfileinto :copy "x";',
        'require ["fileinto"];\nif header :regex "subject" "x" { keep; }',
        'require ["fileinto"];\nkeep; require ["fileinto"];',
        'require ["fileinto"];\nif address :user "from" "x" { keep; }',
        'require ["fileinto"];\nif true { } else { } else { }',
        'require ["fileinto"];\nif { keep; }',
    ],
)
def test_bad_or_unsupported_scripts_are_refused(script: str) -> None:
    with pytest.raises(SieveError):
        parse(script)


def test_require_lists_are_checked() -> None:
    with pytest.raises(SieveError):
        parse('require ["fileinto", "relational"];')


def test_nesting_is_limited() -> None:
    script = 'require ["fileinto"];\n' + "if true {" * 20 + "keep;" + "}" * 20
    out = run(script)
    assert out.stores == [("INBOX", ())]
    with pytest.raises(SieveError):
        parse('require ["fileinto"];\n' + "if true {" * 21 + "keep;" + "}" * 21)
    deep = 'require ["fileinto"];\nif ' + "not " * 30 + "true { keep; }"
    with pytest.raises(SieveError):
        parse(deep)


def test_parse_size_reads_units_and_refuses_the_rest() -> None:
    assert cli.parse_size("500M") == 500 * 1024**2
    assert cli.parse_size("2g") == 2 * 1024**3
    assert cli.parse_size("4096") == 4096
    for bad in ("0", "-1", "2GB", "", "x"):
        with pytest.raises(ValueError):
            cli.parse_size(bad)
