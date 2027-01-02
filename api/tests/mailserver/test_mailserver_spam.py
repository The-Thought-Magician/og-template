"""Spam rules and scores, greylisting, blocks and rate windows. The rules are checked in memory; the
greylist, block, rate and prune steps run against the test database.

Each database test uses its own sender or address, so the tests do not depend on each other.
"""

import dataclasses
import secrets
from datetime import UTC, datetime, timedelta
from typing import cast

import pytest
from fastapi import FastAPI
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.mailserver import spam
from app.mailserver.settings_mail import MailserverSettings
from app.mailserver.tables_mail import MailBlock, MailGreylist, MailRateWindow

NOW = datetime(2027, 1, 1, tzinfo=UTC)
HEADERS = (
    b"From: a@x.net\r\n"
    b"Message-ID: <1@x.net>\r\n"
    b"Date: Tue, 1 Feb 2026 10:00:00 +0000\r\n"
    b"Subject: Hello there\r\n"
)
CLEAN = HEADERS + b"\r\nhi\r\n"


def _evidence(
    *,
    ip: str = "192.0.2.1",
    sender: str = "a@x.net",
    from_domain: str | None = "x.net",
    spf: str = "pass",
    dkim: tuple[str, ...] = ("pass",),
    dmarc: str = "none",
    arc: str = "pass",
    helo: str = "mx.x.net",
    raw: bytes = CLEAN,
) -> spam.Evidence:
    return spam.Evidence(
        ip=ip,
        helo=helo,
        sender=sender,
        recipient="b@example.com",
        from_domain=from_domain,
        spf=spf,
        dkim=dkim,
        dmarc_disposition=dmarc,
        arc=arc,
        raw=raw,
    )


def test_a_clean_message_breaks_no_content_rule() -> None:
    assert spam.content_rules(CLEAN) == []


def test_missing_headers_and_an_empty_subject_each_give_a_reason() -> None:
    raw = b"Subject:   \r\n\r\nhi\r\n"
    assert [reason for _, reason in spam.content_rules(raw)] == [
        "no From header",
        "no Message-ID header",
        "no Date header",
        "empty subject",
    ]


@pytest.mark.parametrize(
    ("subject", "flagged"),
    [
        ("BUY NOW FOR MONEY", True),
        ("HELLO THERE 42", True),
        ("HI", False),
        ("Buy now for money", False),
        ("HELLO!!!", False),
    ],
)
def test_all_capitals_is_flagged_only_with_ten_letters(subject: str, flagged: bool) -> None:
    raw = HEADERS.replace(b"Hello there", subject.encode()) + b"\r\nhi\r\n"
    reasons = [reason for _, reason in spam.content_rules(raw)]
    assert ("subject is all capitals" in reasons) is flagged


def test_more_than_twenty_links_in_the_body_is_flagged() -> None:
    links = b"".join(b"http://x.example/%d\r\n" % number for number in range(21))
    twenty = b"".join(b"https://x.example/%d\r\n" % number for number in range(20))
    assert (2.0, "many links in the body") in spam.content_rules(HEADERS + b"\r\n" + links)
    assert spam.content_rules(HEADERS + b"\r\n" + twenty) == []


def test_a_clean_message_scores_zero_and_is_accepted() -> None:
    verdict = spam.score(_evidence(), MailserverSettings(_env_file=None))  # pyright: ignore[reportCallIssue]
    assert (verdict.score, verdict.reasons, verdict.action) == (0.0, (), "accept")


@pytest.mark.parametrize(
    ("changes", "expected"),
    [
        ({"spf": "softfail"}, (1.0, "SPF soft-fails")),
        ({"dmarc_disposition": "quarantine"}, (3.0, "DMARC says quarantine")),
        ({"dkim": ("none", "fail")}, (1.0, "no DKIM signature passes")),
        ({"dkim": ()}, None),
        ({"dkim": ("none", "pass")}, None),
        ({"arc": "fail"}, (1.0, "ARC chain fails")),
        ({"helo": "localhost"}, (1.0, "HELO name is not a domain name")),
        ({"helo": "[192.0.2.1]"}, (1.0, "HELO name is not a domain name")),
        ({"helo": ""}, (1.0, "HELO name is not a domain name")),
    ],
)
def test_each_rule_adds_its_own_weight_and_reason(
    changes: dict[str, object], expected: tuple[float, str] | None
) -> None:
    evidence = dataclasses.replace(_evidence(), **changes)
    verdict = spam.score(evidence, MailserverSettings(_env_file=None))  # pyright: ignore[reportCallIssue]
    if expected is None:
        assert (verdict.score, verdict.reasons) == (0.0, ())
    else:
        assert (verdict.score, verdict.reasons) == (expected[0], (expected[1],))


def test_thresholds_pick_junk_or_reject_and_the_reasons_are_listed() -> None:
    settings = MailserverSettings(_env_file=None)  # pyright: ignore[reportCallIssue]
    junk = spam.score(_evidence(spf="fail", dmarc="quarantine"), settings)
    assert (junk.score, junk.action) == (5.0, "junk")
    assert junk.reasons == ("SPF fails", "DMARC says quarantine")
    reject = spam.score(
        _evidence(spf="fail", dmarc="reject", dkim=("none",), arc="fail", helo="localhost"),
        settings,
    )
    assert (reject.score, reject.action) == (11.0, "reject")
    lower = MailserverSettings(_env_file=None, junk_score=2.0)  # pyright: ignore[reportCallIssue]
    assert spam.score(_evidence(spf="softfail"), lower).action == "accept"
    assert spam.score(_evidence(spf="fail"), lower).action == "junk"


def test_the_same_network_and_the_same_pair_share_one_greylist_key() -> None:
    first = spam.greylist_key("2001:db8:0:1::1", "a@x.net", "b@example.com")
    assert first == spam.greylist_key("2001:db8:0:1:ffff::2", "A@x.net", "B@example.com")
    assert first != spam.greylist_key("2001:db8:0:2::1", "a@x.net", "b@example.com")


async def test_a_new_triplet_waits_then_passes_and_stays_passed(app: FastAPI) -> None:
    sender = f"{secrets.token_hex(4)}@x.net"
    settings = MailserverSettings(_env_file=None)  # pyright: ignore[reportCallIssue]
    async with app.state.sessions() as session:
        first = await spam.greylisted(
            session, "192.0.2.7", sender, "ann@example.com", NOW, settings
        )
        soon = await spam.greylisted(
            session, "192.0.2.7", sender, "ann@example.com", NOW + timedelta(seconds=60), settings
        )
        later = NOW + timedelta(seconds=301)
        passed = await spam.greylisted(
            session, "192.0.2.7", sender, "ann@example.com", later, settings
        )
        again = await spam.greylisted(
            session, "192.0.2.7", sender, "ann@example.com", later + timedelta(seconds=1), settings
        )
        assert (first, soon, passed, again) == (True, True, False, False)
        await session.commit()


async def test_a_triplet_seen_too_late_starts_its_wait_again(app: FastAPI) -> None:
    sender = f"{secrets.token_hex(4)}@x.net"
    settings = MailserverSettings(_env_file=None)  # pyright: ignore[reportCallIssue]
    async with app.state.sessions() as session:
        assert await spam.greylisted(session, "192.0.2.8", sender, "ann@example.com", NOW, settings)
        late = NOW + timedelta(hours=5)
        assert await spam.greylisted(
            session, "192.0.2.8", sender, "ann@example.com", late, settings
        )
        still = late + timedelta(seconds=10)
        assert await spam.greylisted(
            session, "192.0.2.8", sender, "ann@example.com", still, settings
        )
        await session.commit()


async def test_greylisting_switched_off_defers_nothing_and_writes_nothing(app: FastAPI) -> None:
    sender = f"{secrets.token_hex(4)}@x.net"
    off = MailserverSettings(_env_file=None, greylisting=False)  # pyright: ignore[reportCallIssue]
    async with app.state.sessions() as session:
        assert (
            await spam.greylisted(session, "192.0.2.9", sender, "ann@example.com", NOW, off)
            is False
        )
        key = spam.greylist_key("192.0.2.9", sender, "ann@example.com")
        assert await session.scalar(select(MailGreylist).where(MailGreylist.key == key)) is None


async def test_a_row_that_vanishes_before_it_is_read_defers_the_sender() -> None:
    class Vanished:
        """A session where the row is gone by the time it is read, as after a prune."""

        async def execute(self, statement: object) -> None:
            return None

        async def scalar(self, statement: object) -> None:
            return None

    settings = MailserverSettings(_env_file=None)  # pyright: ignore[reportCallIssue]
    session = cast(AsyncSession, Vanished())
    assert await spam.greylisted(session, "192.0.2.1", "a@x.net", "b@example.com", NOW, settings)


async def test_blocks_match_ip_sender_and_sender_domain_with_the_first_reason(app: FastAPI) -> None:
    tag = secrets.token_hex(4)
    domain = f"spam-{tag}.example"
    async with app.state.sessions() as session:
        await spam.add_block(session, "ip", "192.0.2.9", "scanner")
        await spam.add_block(session, "domain", domain.upper(), "spam house")
        await spam.add_block(session, "domain", domain, "second reason is ignored")
        await spam.add_block(session, "address", "BAD@x.net", "")
        await session.flush()
        by_ip = _evidence(ip="192.0.2.9")
        by_domain = _evidence(sender=f"news@{domain}", from_domain="x.net")
        by_address = _evidence(sender="bad@X.net", from_domain=None)
        clear = _evidence(sender="ok@x.net", from_domain="x.net")
        assert await spam.blocked(session, by_ip) == "scanner"
        assert await spam.blocked(session, by_domain) == "spam house"
        assert await spam.blocked(session, by_address) == "blocked by the owner"
        assert await spam.blocked(session, clear) is None
        no_sender = _evidence(ip="192.0.2.2", sender="", from_domain=None)
        assert await spam.blocked(session, no_sender) is None
        bare_sender = _evidence(ip="192.0.2.2", sender="nobody", from_domain=None)
        assert await spam.blocked(session, bare_sender) is None
        await spam.remove_block(session, "domain", domain)
        assert await spam.blocked(session, by_domain) is None


async def test_a_block_reason_is_kept_to_two_hundred_characters(app: FastAPI) -> None:
    async with app.state.sessions() as session:
        await spam.add_block(session, "ip", "192.0.2.50", "r" * 300)
        await session.flush()
        assert await spam.blocked(session, _evidence(ip="192.0.2.50")) == "r" * 200


async def test_an_unknown_block_kind_is_refused(app: FastAPI) -> None:
    async with app.state.sessions() as session:
        with pytest.raises(ValueError):
            await spam.add_block(session, "country", "xx", "no")
        rows = await session.scalars(select(MailBlock).where(MailBlock.kind == "country"))
        assert rows.all() == []


async def test_a_rate_window_refuses_the_call_after_its_limit(app: FastAPI) -> None:
    key = f"acct-{secrets.token_hex(4)}"
    hour = timedelta(hours=1)
    async with app.state.sessions() as session:
        results = [await spam.take(session, key, 2, NOW, hour) for _ in range(3)]
        assert results == [True, True, False]
        assert await spam.take(session, key, 2, NOW + timedelta(hours=2), hour) is True
        await session.commit()


async def test_rate_windows_are_pruned_once_their_time_has_passed(app: FastAPI) -> None:
    key = f"acct-{secrets.token_hex(4)}"
    hour = timedelta(hours=1)
    async with app.state.sessions() as session:
        await spam.take(session, key, 5, NOW, hour)
        await spam.prune(session, NOW + timedelta(hours=1))
        kept = await session.scalars(
            select(MailRateWindow.key).where(MailRateWindow.key.like(f"{key}:%"))
        )
        assert len(kept.all()) == 1
        await spam.prune(session, NOW + timedelta(hours=3))
        gone = await session.scalars(
            select(MailRateWindow.key).where(MailRateWindow.key.like(f"{key}:%"))
        )
        assert gone.all() == []
        await session.commit()


async def test_greylist_pruning_keeps_fresh_waits_and_recent_passes(app: FastAPI) -> None:
    settings = MailserverSettings(_env_file=None)  # pyright: ignore[reportCallIssue]
    tag = secrets.token_hex(4)
    pairs = {name: (f"{name}{tag}@x.net", "ann@example.com") for name in "abcd"}

    def key_of(name: str) -> str:
        sender, recipient = pairs[name]
        return spam.greylist_key("192.0.2.30", sender, recipient)

    async with app.state.sessions() as session:
        # a: an unpassed wait that began five hours ago, so it has expired.
        await spam.greylisted(
            session, "192.0.2.30", *pairs["a"], NOW - timedelta(hours=5), settings
        )
        # b: an unpassed wait that began an hour ago, so it is still live.
        await spam.greylisted(
            session, "192.0.2.30", *pairs["b"], NOW - timedelta(hours=1), settings
        )
        # c: passed 31 days ago, which is past the keep time.
        old = NOW - timedelta(days=31)
        await spam.greylisted(session, "192.0.2.30", *pairs["c"], old, settings)
        await spam.greylisted(
            session, "192.0.2.30", *pairs["c"], old + timedelta(minutes=10), settings
        )
        # d: passed a day ago, which is still kept.
        recent = NOW - timedelta(days=1)
        await spam.greylisted(session, "192.0.2.30", *pairs["d"], recent, settings)
        await spam.greylisted(
            session, "192.0.2.30", *pairs["d"], recent + timedelta(minutes=10), settings
        )
        await spam.prune_greylist(session, NOW, settings)
        remaining = set((await session.scalars(select(MailGreylist.key))).all())
        assert remaining == {key_of("b"), key_of("d")}
        await session.commit()
