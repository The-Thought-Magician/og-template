"""Automations without a database: the shapes of a body, the values filled in, the web address
rules, the signature, the sealed secret, and what a run says in test mode."""

import hashlib
import hmac
from dataclasses import fields
from datetime import UTC, datetime, timedelta
from uuid import uuid4

import pytest
from cryptography.fernet import InvalidToken
from pydantic import ValidationError

from app.automations import web
from app.automations.hooks import Chain
from app.automations.run import due, table_of
from app.automations.shapes import NewAutomation, placeholders
from app.automations.steps import plan
from app.automations.values import Texts, fill
from app.config import Settings
from app.models import AutomationRun
from app.platforms.email import Email

TABLE = str(uuid4())
LIST = str(uuid4())
USER = str(uuid4())


def body(trigger: dict[str, object], steps: list[dict[str, object]]) -> dict[str, object]:
    return {"title": "Gym", "trigger": trigger, "steps": steps}


def test_a_body_with_a_known_trigger_and_steps_is_read() -> None:
    made = NewAutomation.model_validate(
        body(
            {"kind": "row_made", "table_id": TABLE},
            [{"kind": "notify", "user_id": USER, "text": "Hi"}],
        )
    )
    assert made.trigger.kind == "row_made"
    assert made.steps[0].kind == "notify"


@pytest.mark.parametrize(
    ("trigger", "steps"),
    [
        (
            {"kind": "sometimes", "table_id": TABLE},
            [{"kind": "notify", "user_id": USER, "text": "x"}],
        ),
        (
            {"kind": "row_made", "table_id": TABLE, "extra": 1},
            [{"kind": "notify", "user_id": USER, "text": "x"}],
        ),
        (
            {"kind": "every", "time": "25:00", "zone": "UTC"},
            [{"kind": "notify", "user_id": USER, "text": "x"}],
        ),
        (
            {"kind": "every", "time": "09:00", "weekday": 7, "zone": "UTC"},
            [{"kind": "notify", "user_id": USER, "text": "x"}],
        ),
        (
            {"kind": "every", "time": "09:00", "zone": "Mars/Base"},
            [{"kind": "notify", "user_id": USER, "text": "x"}],
        ),
        ({"kind": "row_made", "table_id": TABLE}, []),
        (
            {"kind": "row_made", "table_id": TABLE},
            [{"kind": "notify", "user_id": USER, "text": "x"}] * 11,
        ),
        ({"kind": "row_made", "table_id": TABLE}, [{"kind": "fly", "text": "x"}]),
        (
            {"kind": "row_changed", "table_id": TABLE, "columns": []},
            [{"kind": "notify", "user_id": USER, "text": "x"}],
        ),
    ],
)
def test_a_body_that_is_not_one_of_the_shapes_is_refused(
    trigger: dict[str, object], steps: list[dict[str, object]]
) -> None:
    with pytest.raises(ValidationError):
        NewAutomation.model_validate(body(trigger, steps))


def test_placeholders_are_read_and_filled_with_text_and_nothing_for_a_missing_name() -> None:
    assert placeholders("Hi {Name}, {Plan}") == ["Name", "Plan"]
    texts = Texts({"name": "Ana", "plan": "Monthly"}, {})
    assert fill("Hi {Name}, {Plan} and {Nobody}", texts) == "Hi Ana, Monthly and "


@pytest.mark.parametrize(
    ("url", "expected"),
    [
        ("https://example.com/hook?x=1", ("example.com", "/hook?x=1")),
        ("https://Example.com:443", ("example.com", "/")),
    ],
)
def test_a_web_address_is_https_on_port_443_with_no_login(
    url: str, expected: tuple[str, str]
) -> None:
    assert web.check_url(url) == expected


@pytest.mark.parametrize(
    "url",
    [
        "http://example.com/hook",
        "https://user:pass@example.com/hook",
        "https://example.com:8443/hook",
        "https://example.com:99999/hook",
        "https:///hook",
    ],
)
def test_a_web_address_that_breaks_a_rule_is_refused(url: str) -> None:
    with pytest.raises(ValueError):
        web.check_url(url)


@pytest.mark.parametrize(
    ("address", "public"),
    [
        ("8.8.8.8", True),
        ("2606:4700::1111", True),
        ("::ffff:8.8.8.8", True),
        ("10.0.0.1", False),
        ("127.0.0.1", False),
        ("169.254.169.254", False),
        ("224.0.0.1", False),
        ("240.0.0.1", False),
        ("::1", False),
        ("fe80::1", False),
        ("::ffff:10.0.0.1", False),
        ("2002:0a00:0001::", False),
    ],
)
def test_only_public_addresses_are_sent_to(address: str, public: bool) -> None:
    assert web.public(address) is public


def test_the_signature_is_hmac_sha256_over_time_and_body() -> None:
    expected = hmac.new(b"secret", b"123.{}", hashlib.sha256).hexdigest()
    assert web.signature("secret", "123", b"{}") == expected
    assert web.signature("secret", "124", b"{}") != expected
    assert web.signature("secret", "123", b"{ }") != expected


def test_a_secret_is_sealed_with_the_form_key_and_opens_only_with_it() -> None:
    url = "postgresql+psycopg://user:pass@127.0.0.1:1/none"
    one = Settings(_env_file=None, database_url=url, form_key="a long random key")  # pyright: ignore[reportCallIssue]
    other = Settings(_env_file=None, database_url=url, form_key="another long key")  # pyright: ignore[reportCallIssue]
    sealed = web.seal(one, "the secret")
    assert "the secret" not in sealed
    assert web.unseal(one, sealed) == "the secret"
    with pytest.raises(InvalidToken):
        web.unseal(other, sealed)


def test_a_run_is_queued_or_stuck_only_when_it_is_due() -> None:
    now = datetime.now(UTC)
    assert due(AutomationRun(state="queued"))
    assert not due(AutomationRun(state="done"))
    assert not due(AutomationRun(state="running", started_at=now))
    assert due(AutomationRun(state="running", started_at=now - timedelta(minutes=20)))


def test_a_run_names_its_table_and_a_chain_starts_at_no_automation() -> None:
    assert table_of({"table_id": TABLE}) is not None
    assert table_of({"kind": "every"}) is None
    assert Chain() == Chain(origin=None, depth=0)


def test_test_mode_says_what_each_step_would_do() -> None:
    steps = NewAutomation.model_validate(
        body(
            {"kind": "row_made", "table_id": TABLE},
            [
                {"kind": "change", "cells": {"x": "y", "z": "w"}},
                {"kind": "make_row", "table_id": TABLE},
                {"kind": "make_card", "list_id": LIST, "title": "Card"},
                {"kind": "give", "user_id": USER, "column": TABLE},
                {"kind": "notify", "user_id": USER, "text": "Hi"},
                {"kind": "email", "user_id": USER, "subject": "s", "text": "t"},
                {"kind": "web", "url": "https://example.com/hook"},
            ],
        )
    ).steps
    assert [plan(step) for step in steps] == [
        "Would change 2 cells.",
        "Would make a row.",
        "Would make a card.",
        "Would give it to a person.",
        "Would tell a person in the app.",
        "Would send an email.",
        "Would send the data to a web address.",
    ]


def test_an_automation_email_is_plain_text_only() -> None:
    """The mail platforms are given a text body and no html part, so the email has none."""
    names = {field.name for field in fields(Email)}
    assert names == {"sender", "to", "subject", "text", "in_reply_to", "references"}
