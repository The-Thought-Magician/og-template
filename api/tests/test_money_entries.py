"""Entries: adding, listing with filters and pages, changing and deleting them, the limit per
ledger, and who may change an approved or paid entry."""

from datetime import date
from typing import Any
from uuid import UUID, uuid4

import pytest
from fastapi import FastAPI
from httpx import AsyncClient, Response
from sqlalchemy import select, update
from test_files import FakeStorage
from test_teams import Join, add, make_team

from app.config import Settings
from app.models import File, MoneyEntry, User
from app.money import entries
from app.money.entries import Filter, month_span


@pytest.fixture
def settings(settings: Settings) -> Settings:
    settings.money_enabled = True
    return settings


async def ledger_of(client: AsyncClient, team: str) -> str:
    response = await client.post(
        f"/api/teams/{team}/ledgers", json={"title": "Home", "currency": "INR"}
    )
    assert response.status_code == 201
    return str(response.json()["id"])


async def categories_of(client: AsyncClient, ledger: str) -> dict[str, UUID]:
    shown = (await client.get(f"/api/ledgers/{ledger}")).json()
    return {item["title"]: UUID(item["id"]) for item in shown["categories"]}


async def add_entry(client: AsyncClient, ledger: str, **extra: object) -> Response:
    """An entry in Food of 450.00 on 5 January, unless the test names other parts."""
    food = (await categories_of(client, ledger))["Food"]
    payload: dict[str, Any] = {
        "kind": "spending",
        "amount": 45000,
        "day": "2027-01-05",
        "category": str(food),
        "what": "Lunch",
        **extra,
    }
    return await client.post(f"/api/ledgers/{ledger}/entries", json=payload)


async def made(client: AsyncClient, ledger: str, **extra: object) -> dict[str, Any]:
    response = await add_entry(client, ledger, **extra)
    assert response.status_code == 201, response.text
    return response.json()


async def set_state(app: FastAPI, entry: str, state: str) -> None:
    async with app.state.sessions.begin() as session:
        await session.execute(
            update(MoneyEntry).where(MoneyEntry.id == UUID(entry)).values(state=state)
        )


async def user_id_of(app: FastAPI, name: str) -> UUID:
    async with app.state.sessions() as session:
        found = await session.scalar(select(User.id).where(User.email == f"{name}@example.com"))
    assert found is not None
    return found


async def file_of(app: FastAPI, name: str, state: str = "ready") -> str:
    owner = await user_id_of(app, name)
    async with app.state.sessions.begin() as session:
        made_file = File(
            id=uuid4(),
            user_id=owner,
            key=f"k/{uuid4()}",
            name="receipt.pdf",
            content_type="application/pdf",
            size=10,
            state=state,
        )
        session.add(made_file)
        return str(made_file.id)


def test_the_span_of_a_month_is_its_first_and_last_day() -> None:
    assert month_span("2027-01") == (date(2027, 1, 1), date(2027, 1, 31))
    assert month_span("2028-02") == (date(2028, 2, 1), date(2028, 2, 29))
    assert month_span("2027-12") == (date(2027, 12, 1), date(2027, 12, 31))


def test_a_filter_with_no_conditions_counts_the_ledger_only() -> None:
    clause = str(Filter().where(UUID(int=1)))
    assert "money_entries.ledger_id" in clause
    assert "money_entries.day" not in clause


async def test_a_member_adds_an_entry_in_a_category_of_its_kind(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    added = await made(ada, ledger)
    assert added["amount"] == 45000
    assert added["state"] == "ok"
    assert added["source"] == "hand"
    assert added["made_by"] is not None
    assert added["receipt_id"] is None
    income = await add_entry(ada, ledger, kind="income", amount=100)
    assert income.status_code == 422
    assert "same kind" in income.json()["detail"]


async def test_an_entry_needs_a_category_that_is_open_and_of_its_kind(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    categories = await categories_of(ada, ledger)
    await ada.post(f"/api/categories/{categories['Fun']}", json={"archived": True})
    archived = await add_entry(ada, ledger, category=str(categories["Fun"]))
    assert archived.status_code == 422
    missing = await add_entry(ada, ledger, category=str(uuid4()))
    assert missing.status_code == 422


@pytest.mark.parametrize(
    "extra",
    [
        {"amount": 0},
        {"amount": -5},
        {"amount": 10**15 + 1},
        {"what": "   "},
        {"day": "2027-13-01"},
        {"kind": "loan"},
        {"note": "x" * 20001},
    ],
)
async def test_an_entry_has_a_positive_amount_a_day_and_a_text(
    join: Join, extra: dict[str, Any]
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    response = await add_entry(ada, ledger, **extra)
    assert response.status_code == 422


async def test_a_person_paid_by_must_be_in_the_team(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    await join("bob")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    bob = str(await user_id_of(app, "bob"))
    outsider = await add_entry(ada, ledger, paid_by=bob)
    assert outsider.status_code == 422
    assert "not in the team" in outsider.json()["detail"]
    await add(app, team, "bob", "member")
    paid = await made(ada, ledger, paid_by=bob)
    assert paid["paid_by"] == bob


async def test_a_receipt_must_be_a_ready_file_of_the_person(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    await join("bob")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    own = await file_of(app, "ada")
    kept = await made(ada, ledger, receipt=own)
    assert kept["receipt_id"] == own
    pending = await file_of(app, "ada", state="pending")
    assert (await add_entry(ada, ledger, receipt=pending)).status_code == 422
    assert (await add_entry(ada, ledger, receipt=str(uuid4()))).status_code == 422
    theirs = await file_of(app, "bob")
    assert (await add_entry(ada, ledger, receipt=theirs)).status_code == 422


async def test_a_ledger_holds_a_limited_number_of_entries(
    app: FastAPI, join: Join, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(entries, "MAX_ENTRIES", 2)
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    await made(ada, ledger)
    await made(ada, ledger)
    full = await add_entry(ada, ledger)
    assert full.status_code == 409
    assert full.json()["detail"] == "A ledger holds 2 entries. Export or remove some first."


async def test_an_archived_ledger_takes_no_entries_and_an_outsider_gets_404(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    carol = await join("carol")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    outsider = {
        "kind": "spending",
        "amount": 1,
        "day": "2027-01-05",
        "category": str(uuid4()),
        "what": "x",
    }
    assert (await carol.post(f"/api/ledgers/{ledger}/entries", json=outsider)).status_code == 404
    await ada.post(f"/api/ledgers/{ledger}", json={"archived": True})
    assert (await add_entry(ada, ledger)).status_code == 409


async def test_a_viewer_reads_the_list_and_cannot_add(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    bob = await join("bob")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    await add(app, team, "bob", "viewer")
    await made(ada, ledger)
    assert (await add_entry(bob, ledger)).status_code == 403
    assert (await bob.get(f"/api/ledgers/{ledger}/entries")).status_code == 200


async def test_the_list_pages_and_counts_the_whole_filter(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    for day in ("2027-01-01", "2027-01-03", "2027-01-02"):
        await made(ada, ledger, day=day, amount=100)
    income = (await categories_of(ada, ledger))["Income"]
    await made(
        ada, ledger, kind="income", amount=900, category=str(income), what="Pay", day="2027-01-09"
    )
    first = (await ada.get(f"/api/ledgers/{ledger}/entries", params={"limit": 2})).json()
    assert first["count"] == 4
    assert first["totals"] == {"income": 900, "spending": 300}
    assert [row["day"] for row in first["entries"]] == ["2027-01-09", "2027-01-03"]
    later = (
        await ada.get(f"/api/ledgers/{ledger}/entries", params={"limit": 2, "offset": 2})
    ).json()
    assert [row["day"] for row in later["entries"]] == ["2027-01-02", "2027-01-01"]
    assert later["count"] == 4


async def test_the_list_filters_by_month_category_person_text_and_kind(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    await join("bob")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    await add(app, team, "bob", "member")
    bob = str(await user_id_of(app, "bob"))
    categories = await categories_of(ada, ledger)
    await made(ada, ledger, what="Bread 100%_sure", day="2027-01-02", amount=100)
    await made(ada, ledger, what="Bread", day="2027-02-02", amount=200, paid_by=bob)
    await made(
        ada, ledger, what="Bus", day="2027-02-03", amount=300, category=str(categories["Transport"])
    )
    await made(
        ada,
        ledger,
        kind="income",
        what="Bread sale",
        day="2027-02-04",
        amount=400,
        category=str(categories["Income"]),
    )
    url = f"/api/ledgers/{ledger}/entries"
    feb = (await ada.get(url, params={"month": "2027-02"})).json()
    assert feb["count"] == 3
    assert feb["totals"] == {"income": 400, "spending": 500}
    food = await ada.get(url, params={"category": str(categories["Food"])})
    assert food.json()["count"] == 2
    by_bob = await ada.get(url, params={"person": bob})
    assert [row["what"] for row in by_bob.json()["entries"]] == ["Bread"]
    percent = await ada.get(url, params={"text": "100%_"})
    assert [row["what"] for row in percent.json()["entries"]] == ["Bread 100%_sure"]
    bread = await ada.get(url, params={"text": "bread"})
    assert bread.json()["count"] == 3
    income = await ada.get(url, params={"kind": "income"})
    assert income.json()["count"] == 1


async def test_a_bad_month_or_page_is_refused(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    url = f"/api/ledgers/{ledger}/entries"
    for params in (
        {"month": "2027-13"},
        {"limit": 0},
        {"limit": 201},
        {"offset": -1},
        {"kind": "loan"},
    ):
        assert (await ada.get(url, params=params)).status_code == 422, params


async def test_a_change_is_checked_and_saved(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    first = await made(ada, ledger)
    changed = await ada.post(f"/api/entries/{first['id']}", json={"amount": 500, "note": "Team"})
    assert changed.status_code == 200
    assert changed.json()["amount"] == 500
    assert changed.json()["note"] == "Team"
    cleared = await ada.post(f"/api/entries/{first['id']}", json={"note": None})
    assert cleared.json()["note"] is None
    for name in ("amount", "day", "kind", "category", "what"):
        response = await ada.post(f"/api/entries/{first['id']}", json={name: None})
        assert response.status_code == 422, name


async def test_a_change_of_kind_needs_a_category_of_that_kind(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    first = await made(ada, ledger)
    wrong = await ada.post(f"/api/entries/{first['id']}", json={"kind": "income"})
    assert wrong.status_code == 422
    categories = await categories_of(ada, ledger)
    right = await ada.post(
        f"/api/entries/{first['id']}",
        json={"kind": "income", "category": str(categories["Income"])},
    )
    assert right.status_code == 200
    assert right.json()["kind"] == "income"
    moved = await ada.post(f"/api/entries/{first['id']}", json={"category": str(categories["Fun"])})
    assert moved.status_code == 422


async def test_a_changed_paid_by_and_receipt_are_checked(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    await join("bob")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    await add(app, team, "bob", "member")
    first = await made(ada, ledger)
    url = f"/api/entries/{first['id']}"
    bob = str(await user_id_of(app, "bob"))
    assert (await ada.post(url, json={"paid_by": bob})).json()["paid_by"] == bob
    assert (await ada.post(url, json={"paid_by": None})).json()["paid_by"] is None
    assert (await ada.post(url, json={"paid_by": str(uuid4())})).status_code == 422
    own = await file_of(app, "ada")
    assert (await ada.post(url, json={"receipt": own})).json()["receipt_id"] == own
    assert (await ada.post(url, json={"receipt": None})).json()["receipt_id"] is None
    assert (await ada.post(url, json={"receipt": str(uuid4())})).status_code == 422


async def test_approved_and_paid_entries_are_for_owners(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    bob = await join("bob")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    await add(app, team, "bob", "member")
    approved = await made(bob, ledger)
    await set_state(app, approved["id"], "approved")
    url = f"/api/entries/{approved['id']}"
    assert (await bob.post(url, json={"note": "x"})).status_code == 403
    assert (await bob.delete(url)).status_code == 403
    changed = await ada.post(url, json={"note": "x"})
    assert changed.status_code == 200
    assert changed.json()["state"] == "waiting"
    paid = await made(bob, ledger)
    await set_state(app, paid["id"], "paid")
    paid_url = f"/api/entries/{paid['id']}"
    assert (await bob.post(paid_url, json={"note": "x"})).status_code == 403
    by_owner = await ada.post(paid_url, json={"note": "x"})
    assert by_owner.json()["state"] == "paid"


async def test_a_member_deletes_an_entry_and_an_archived_ledger_keeps_it(
    app: FastAPI, join: Join
) -> None:
    ada = await join("ada")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    kept = await made(ada, ledger)
    gone = await made(ada, ledger)
    assert (await ada.delete(f"/api/entries/{gone['id']}")).status_code == 204
    assert (await ada.delete(f"/api/entries/{gone['id']}")).status_code == 404
    await ada.post(f"/api/ledgers/{ledger}", json={"archived": True})
    assert (await ada.delete(f"/api/entries/{kept['id']}")).status_code == 409
    assert (await ada.post(f"/api/entries/{kept['id']}", json={"note": "x"})).status_code == 409


@pytest.mark.parametrize(
    "change",
    [{"kind": "income"}, {"amount": 50000}, {"day": "2027-01-06"}, {"paid_by": "PAYER"}],
)
async def test_a_paid_back_entry_keeps_its_kind_amount_day_and_payer_even_for_an_owner(
    app: FastAPI, join: Join, change: dict[str, str]
) -> None:
    ada = await join("ada")
    bob = await join("bob")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    await add(app, team, "bob", "member")
    paid = await made(bob, ledger, paid_by=str(await user_id_of(app, "bob")))
    await set_state(app, paid["id"], "paid")
    url = f"/api/entries/{paid['id']}"
    if change.get("paid_by") == "PAYER":
        change = {"paid_by": str(await user_id_of(app, "ada"))}
    refused = await ada.post(url, json=change)
    assert refused.status_code == 409
    assert (
        refused.json()["detail"] == "A paid back entry's kind, amount, day and payer cannot change."
    )
    receipt = await file_of(app, "ada")
    kept = await ada.post(
        url, json={"note": "Shared", "category": paid["category_id"], "receipt": receipt}
    )
    assert kept.status_code == 200
    assert kept.json()["note"] == "Shared"
    assert kept.json()["receipt_id"] == receipt
    same = await ada.post(url, json={"amount": paid["amount"], "day": paid["day"]})
    assert same.status_code == 200


async def test_the_payer_of_an_open_claim_cannot_change(app: FastAPI, join: Join) -> None:
    ada = await join("ada")
    bob = await join("bob")
    team = await make_team(ada)
    ledger = await ledger_of(ada, team)
    await add(app, team, "bob", "member")
    mine = str(await user_id_of(app, "ada"))
    for state in ("waiting", "approved"):
        made_entry = await made(bob, ledger)
        await set_state(app, made_entry["id"], state)
        response = await ada.post(f"/api/entries/{made_entry['id']}", json={"paid_by": mine})
        assert response.status_code == 409, state
        assert response.json()["detail"] == "The payer of a claim cannot change while it is open."


async def test_a_receipt_downloads_for_anyone_who_reads_the_ledger(
    app: FastAPI, join: Join
) -> None:
    app.state.storage = FakeStorage()
    ada = await join("ada")
    bob = await join("bob")
    eve = await join("eve")
    team = await make_team(ada)
    await add(app, team, "bob", "viewer")
    ledger = await ledger_of(ada, team)
    own = await file_of(app, "ada")
    with_receipt = await made(ada, ledger, receipt=own)
    url = f"/api/entries/{with_receipt['id']}/receipt/download"
    link = await bob.get(url)
    assert link.status_code == 200
    assert link.json()["url"].startswith("https://storage.test/k/")
    assert (await eve.get(url)).status_code == 404
    without = await made(ada, ledger)
    assert (await bob.get(f"/api/entries/{without['id']}/receipt/download")).status_code == 404
    pending = await file_of(app, "ada", state="pending")
    await ada.post(f"/api/entries/{without['id']}", json={"receipt": None})
    async with app.state.sessions.begin() as session:
        await session.execute(
            update(MoneyEntry)
            .where(MoneyEntry.id == UUID(without["id"]))
            .values(receipt_file_id=UUID(pending))
        )
    assert (await bob.get(f"/api/entries/{without['id']}/receipt/download")).status_code == 404
