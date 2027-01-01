"""Emails logged on a CRM's timeline: which people they go to, what is kept, and what is refused."""

from datetime import UTC, datetime, timedelta
from email.message import EmailMessage
from uuid import uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient
from test_crm_books import crm_with_roles
from test_crm_timeline import timeline
from test_tables_books import column_named, ok
from test_teams import Join, add

from app.config import Settings
from app.crm.emails import MAX_BYTES, TEXT_LIMIT

EML = "message/rfc822"


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.tables_enabled = True
    settings.crm_enabled = True
    return settings


async def people_with_addresses(
    app: FastAPI, client: AsyncClient, crm: dict, *emails: str
) -> dict[str, str]:
    """A person for each address, and their ids by address."""
    table = crm["roles"]["people"]
    email_column = await column_named(app, table, "Email")
    name_column = await column_named(app, table, "Name")
    made: dict[str, str] = {}
    for address in emails:
        body = {"rows": [{"cells": {name_column: address, email_column: address}}]}
        made[address] = str(
            (await ok(client.post(f"/api/tables/{table}/rows", json=body))).json()[0]["id"]
        )
    return made


def message(sender: str, subject: str, text: str, to: str = "") -> EmailMessage:
    built = EmailMessage()
    built["From"] = sender
    if to:
        built["To"] = to
    built["Subject"] = subject
    built.set_content(text)
    return built


async def test_a_pasted_email_goes_to_everyone_in_its_headers_who_is_a_person(
    join: Join, app: FastAPI
) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    ids = await people_with_addresses(
        app, ada, crm, "ana@example.com", "bob@example.com", "cy@example.com"
    )
    text = (
        "From: Ana <ANA@example.com>\n"
        "To: ada@example.org, Bob <bob@example.com>\n"
        "Cc: nobody@example.net\n"
        "Subject: Pilot\n\n"
        "Hello team."
    )
    response = await ada.post(f"/api/crm/{crm['id']}/emails", json={"text": text})
    assert response.status_code == 201
    assert sorted(item["name"] for item in response.json()["people"]) == [
        "ana@example.com",
        "bob@example.com",
    ]
    for address in ("ana@example.com", "bob@example.com"):
        entries = await timeline(ada, crm["id"], ids[address])
        assert [(entry["kind"], entry["text"]) for entry in entries] == [
            ("email", "Pilot\n\nHello team.")
        ]
    assert await timeline(ada, crm["id"], ids["cy@example.com"]) == []


async def test_an_email_with_no_address_of_a_person_is_refused(join: Join, app: FastAPI) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    await people_with_addresses(app, ada, crm, "ana@example.com")
    stranger = await ada.post(
        f"/api/crm/{crm['id']}/emails", json={"text": "From: zed@example.net\n\nHi"}
    )
    assert stranger.status_code == 422
    assert stranger.json() == {"detail": "No person in this CRM has an address in this email."}
    plain = await ada.post(f"/api/crm/{crm['id']}/emails", json={"text": "No headers here"})
    assert plain.status_code == 422


async def test_a_pasted_email_is_a_text_that_is_not_empty_and_not_too_big(
    join: Join, app: FastAPI
) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    empty = await ada.post(f"/api/crm/{crm['id']}/emails", json={"text": ""})
    assert empty.status_code == 422
    big = await ada.post(f"/api/crm/{crm['id']}/emails", json={"text": "a" * (MAX_BYTES + 1)})
    assert big.status_code == 413
    assert big.json() == {"detail": "An email is at most 5 MB."}


async def test_an_eml_file_keeps_its_text_and_no_attachment(join: Join, app: FastAPI) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    ids = await people_with_addresses(app, ada, crm, "ana@example.com")
    built = message("ana@example.com", "Quote", "Plain text")
    built.add_alternative("<p>The HTML</p>", subtype="html")
    built.add_attachment(b"%PDF-1.4", maintype="application", subtype="pdf", filename="q.pdf")
    response = await ada.post(
        f"/api/crm/{crm['id']}/emails/eml", content=built.as_bytes(), headers={"Content-Type": EML}
    )
    assert response.status_code == 201, response.text
    entries = await timeline(ada, crm["id"], ids["ana@example.com"])
    assert [entry["text"] for entry in entries] == ["Quote\n\nPlain text"]


async def test_an_html_only_email_is_read_as_text_without_scripts(join: Join, app: FastAPI) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    ids = await people_with_addresses(app, ada, crm, "ana@example.com")
    built = EmailMessage()
    built["From"] = "ana@example.com"
    built["Subject"] = "Styled"
    built.set_content(
        "<style>p {color: red}</style><p>Hello <b>you</b></p><script>alert(1)</script>",
        subtype="html",
    )
    response = await ada.post(
        f"/api/crm/{crm['id']}/emails/eml", content=built.as_bytes(), headers={"Content-Type": EML}
    )
    assert response.status_code == 201
    assert [entry["text"] for entry in await timeline(ada, crm["id"], ids["ana@example.com"])] == [
        "Styled\n\nHello you"
    ]


async def test_an_email_without_a_body_or_a_subject_is_kept_with_a_name(
    join: Join, app: FastAPI
) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    ids = await people_with_addresses(app, ada, crm, "ana@example.com")
    built = EmailMessage()
    built["From"] = "ana@example.com"
    response = await ada.post(
        f"/api/crm/{crm['id']}/emails/eml", content=built.as_bytes(), headers={"Content-Type": EML}
    )
    assert response.status_code == 201
    assert [entry["text"] for entry in await timeline(ada, crm["id"], ids["ana@example.com"])] == [
        "Email with no text"
    ]


async def test_a_long_email_is_kept_up_to_its_limit(join: Join, app: FastAPI) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    ids = await people_with_addresses(app, ada, crm, "ana@example.com")
    long = message("ana@example.com", "Long", "b" * (TEXT_LIMIT + 500))
    await ada.post(
        f"/api/crm/{crm['id']}/emails/eml", content=long.as_bytes(), headers={"Content-Type": EML}
    )
    entries = await timeline(ada, crm["id"], ids["ana@example.com"])
    assert len(entries[0]["text"]) == TEXT_LIMIT


async def test_an_eml_that_is_too_big_or_has_an_unknown_charset_is_refused(
    join: Join, app: FastAPI
) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    await people_with_addresses(app, ada, crm, "ana@example.com")
    url = f"/api/crm/{crm['id']}/emails/eml"
    big = await ada.post(url, content=b"x" * (MAX_BYTES + 1), headers={"Content-Type": EML})
    assert big.status_code == 413
    raw = b"From: ana@example.com\r\nContent-Type: text/plain; charset=no-such-charset\r\n\r\nHi"
    unreadable = await ada.post(url, content=raw, headers={"Content-Type": EML})
    assert unreadable.status_code == 422
    assert unreadable.json() == {"detail": "That email cannot be read."}


async def test_members_log_emails_viewers_cannot_and_outsiders_see_nothing(
    join: Join, app: FastAPI
) -> None:
    ada, team, crm = await crm_with_roles(join, app)
    await people_with_addresses(app, ada, crm, "ana@example.com")
    body = {"text": "From: ana@example.com\n\nHi"}
    vic = await join("vic")
    await add(app, team, "vic", "viewer")
    assert (await vic.post(f"/api/crm/{crm['id']}/emails", json=body)).status_code == 403
    outsider = await join("oli")
    assert (await outsider.post(f"/api/crm/{crm['id']}/emails", json=body)).status_code == 404
    unknown = await ada.post(
        f"/api/crm/{uuid4()}/emails/eml", content=b"", headers={"Content-Type": EML}
    )
    assert unknown.status_code == 404
    assert (
        await ada.post(
            f"/api/crm/{crm['id']}/emails/eml", content=b"", headers={"Content-Type": EML}
        )
    ).status_code == 422
    assert (
        await vic.post(
            f"/api/crm/{crm['id']}/emails/eml", content=b"", headers={"Content-Type": EML}
        )
    ).status_code == 403


async def test_an_email_address_in_any_letter_case_is_matched(join: Join, app: FastAPI) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    ids = await people_with_addresses(app, ada, crm, "ana@example.com")
    response = await ada.post(
        f"/api/crm/{crm['id']}/emails", json={"text": "To: ANA@Example.COM\n\nHi"}
    )
    assert response.status_code == 201
    assert len(await timeline(ada, crm["id"], ids["ana@example.com"])) == 1


async def test_a_pasted_email_keeps_its_own_date_and_a_missing_or_future_one_is_now(
    join: Join, app: FastAPI
) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    ids = await people_with_addresses(app, ada, crm, "ana@example.com")
    url = f"/api/crm/{crm['id']}/emails"
    dated = "From: ana@example.com\nDate: Mon, 5 Jan 2026 10:00:00 +0000\n\nOld news"
    await ok(ada.post(url, json={"text": dated}))
    future = "From: ana@example.com\nDate: Wed, 1 Jan 2031 10:00:00 +0000\n\nLater"
    await ok(ada.post(url, json={"text": future}))
    unzoned = "From: ana@example.com\nDate: Mon, 6 Jan 2026 10:00:00 -0000\n\nUnzoned"
    await ok(ada.post(url, json={"text": unzoned}))
    await ok(ada.post(url, json={"text": "From: ana@example.com\n\nNo date"}))
    now = datetime.now(UTC)
    found = await timeline(ada, crm["id"], ids["ana@example.com"])
    entries = {entry["text"]: entry for entry in found}
    assert entries["Old news"]["at"].startswith("2026-01-05T10:00:00")
    assert entries["Unzoned"]["at"].startswith("2026-01-06T10:00:00")
    assert datetime.fromisoformat(entries["Later"]["at"]) <= now + timedelta(minutes=1)
    assert datetime.fromisoformat(entries["No date"]["at"]) >= now - timedelta(minutes=1)


async def test_pasted_text_goes_to_the_rows_given_when_it_has_no_headers(
    join: Join, app: FastAPI
) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    ids = await people_with_addresses(app, ada, crm, "ana@example.com")
    ana = ids["ana@example.com"]
    url = f"/api/crm/{crm['id']}/emails"
    logged = await ok(ada.post(url, json={"text": "Thanks for the call", "rows": [ana]}))
    assert logged.json() == {"people": [{"id": ana, "name": "ana@example.com"}]}
    texts = [entry["text"] for entry in await timeline(ada, crm["id"], ana)]
    assert texts == ["Thanks for the call"]
    deal = await ok(
        ada.post(
            f"/api/tables/{crm['roles']['deals']}/rows",
            json={"rows": [{"cells": {}}]},
        )
    )
    refused = await ada.post(url, json={"text": "Hi", "rows": [deal.json()[0]["id"]]})
    assert refused.status_code == 422
    assert refused.json() == {"detail": "No person in this CRM has an address in this email."}
    unknown = await ada.post(url, json={"text": "Hi", "rows": [str(uuid4())]})
    assert unknown.status_code == 422


async def test_an_email_that_is_broken_in_any_shape_answers_422_and_never_500(
    join: Join, app: FastAPI
) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    await people_with_addresses(app, ada, crm, "ana@example.com")
    url = f"/api/crm/{crm['id']}/emails/eml"
    mangled = [
        b"",
        b"\x00\x01\x02",
        b"From: ana@example.com",
        b"From: ana@example.com\r\nContent-Type: multipart/mixed\r\n\r\nno boundary",
        b'From: ana@example.com\r\nContent-Type: multipart/alternative; boundary="x"\r\n'
        b"\r\n--x\r\n--x--",
        b"From: ana@example.com\r\nContent-Transfer-Encoding: base64\r\n\r\n!!!not base64!!!",
        b"From: ana@example.com\r\nContent-Transfer-Encoding: quoted-printable\r\n\r\n=ZZ=\r\n",
        b"From: ana@example.com\r\nContent-Type: text/html; charset=utf-16\r\n\r\n<p>x</p>",
        b"From: ana@example.com\r\nContent-Type: text/plain; charset=utf-8\r\n\r\n\xff\xfe\xfa",
        b"From: ana@example.com\r\nContent-Type: text/plain; charset=ascii\r\n\r\n\xc3\xa9",
        b'From: ana@example.com\r\nContent-Type: text/plain; charset=""\r\n\r\nHi',
        b"From: ana@example.com\r\nContent-Type:\r\n\r\nHi",
        b"From: ana@example.com\r\nDate: not a date\r\n\r\nHi",
        b"From: ana@example.com\r\nDate: Mon, 99 Foo 2026 99:99:99 +9999\r\n\r\nHi",
        b"From: ana@example.com\r\nDate: \r\n\r\nHi",
        b"From: =?utf-8?q?broken?= <ana@example.com>\r\n\r\nHi",
        b"From: =?bogus-charset?q?x?= <ana@example.com>\r\n\r\nHi",
        b"From: ana@example.com\r\nSubject: =?utf-8?b?!!!?=\r\n\r\nHi",
        b"From: ana@example.com, , <>,,\r\n\r\nHi",
        b'From: "unterminated <ana@example.com\r\n\r\nHi',
        b"To: ana@example.com\r\nCc: ;;;\r\n\r\nHi",
        b"From: ana@example.com\r\nContent-Type: message/rfc822\r\n\r\nHi",
        b"From: ana@example.com\r\nContent-Type: multipart/mixed; boundary=b\r\n\r\n--b\r\n"
        b"Content-Type: text/html\r\n\r\n<html><body>unclosed <div style='display:none'>x",
        b"From: ana@example.com\r\nContent-Type: multipart/mixed; boundary=\r\n\r\n--\r\n",
        b"From: ana@example.com\r\nContent-Type: text/html\r\n\r\n" + b"<" * 5000 + b"\r\n",
        b"From: ana@example.com\r\nContent-Type: text/html\r\n\r\n<script>",
        b"From: ana@example.com\r\nContent-Type: text/html\r\n\r\n</div></p><![CDATA[x]]><!-->",
        b"From: ana@example.com\r\nContent-Type: image/png\r\n\r\nPNGDATA",
        b'From: ana@example.com\r\nContent-Type: multipart/alternative; boundary="q"\r\n\r\n'
        b"--q\r\nContent-Type: text/plain; charset=bogus\r\n\r\nx\r\n--q--\r\n",
        b"From: ana@example.com\r\nX: " + b"a" * 100000 + b"\r\n\r\nHi",
    ]
    for raw in mangled:
        response = await ada.post(url, content=raw, headers={"Content-Type": EML})
        assert response.status_code in (201, 422), raw[:60]
    # Raw JSON: a lone surrogate cannot be sent by the client's own encoder.
    for body in [b'{"text": "\\ud800"}', b'{"text": "From: ana@example.com\\n\\n\\ud800"}']:
        pasted = await ada.post(
            f"/api/crm/{crm['id']}/emails",
            content=body,
            headers={"Content-Type": "application/json"},
        )
        assert pasted.status_code in (201, 422), body


async def test_an_eml_over_the_limit_says_5_mb(join: Join, app: FastAPI) -> None:
    ada, _, crm = await crm_with_roles(join, app)
    big = await ada.post(
        f"/api/crm/{crm['id']}/emails/eml",
        content=b"x" * (MAX_BYTES + 1),
        headers={"Content-Type": EML},
    )
    assert big.status_code == 413
    assert big.json() == {"detail": "An email is at most 5 MB."}
