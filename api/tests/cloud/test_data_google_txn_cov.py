"""Firestore transactions that stay open too long, on Postgres: one older than 270 seconds, or one
idle for more than 60 seconds, is aborted when it is used again. The ages are set in the database
so that the test does not wait."""

import base64
from datetime import UTC, datetime, timedelta
from urllib.parse import quote

from fastapi import FastAPI
from sqlalchemy import update

from app.cloud.data.tables_google import FirestoreTransaction

from .data_google_support import DB, DOCS, Google, google, google_on, limited_google  # noqa: F401

USERS = f"{DOCS}/users"


async def age(cloud: FastAPI, token: str, **ages: timedelta) -> None:
    """Sets the start or the last use of a transaction this many seconds back."""
    now = datetime.now(UTC)
    values = {name: now - delta for name, delta in ages.items()}
    async with cloud.state.sessions.begin() as session:
        await session.execute(
            update(FirestoreTransaction)
            .where(FirestoreTransaction.id == base64.b64decode(token))
            .values(**values)
        )


async def test_a_transaction_older_than_270_seconds_is_aborted(
    google: Google, cloud: FastAPI
) -> None:
    begun = await google.ok("POST", f"/v1/{DB}/documents:beginTransaction", {})
    token = begun["transaction"]
    await age(cloud, token, started=timedelta(seconds=271), last_used=timedelta(seconds=1))
    refused = await google.refused("GET", f"/v1/{USERS}/gone", None, f"transaction={quote(token)}")
    assert refused == "ABORTED"


async def test_a_transaction_idle_for_more_than_60_seconds_is_aborted(
    google: Google, cloud: FastAPI
) -> None:
    begun = await google.ok("POST", f"/v1/{DB}/documents:beginTransaction", {})
    token = begun["transaction"]
    await age(cloud, token, last_used=timedelta(seconds=61))
    refused = await google.refused("GET", f"/v1/{USERS}/gone", None, f"transaction={quote(token)}")
    assert refused == "ABORTED"


async def test_a_transaction_used_within_its_limits_still_reads(
    google: Google, cloud: FastAPI
) -> None:
    begun = await google.ok("POST", f"/v1/{DB}/documents:beginTransaction", {})
    token = begun["transaction"]
    await age(cloud, token, started=timedelta(seconds=200), last_used=timedelta(seconds=30))
    query = f"transaction={quote(token)}"
    assert await google.refused("GET", f"/v1/{USERS}/gone", None, query) == "NOT_FOUND"


async def test_a_transaction_of_one_database_is_refused_on_another(google: Google) -> None:
    begun = await google.ok("POST", f"/v1/{DB}/documents:beginTransaction", {})
    other = "projects/p/databases/elsewhere/documents/users/gone"
    query = f"transaction={quote(begun['transaction'])}"
    assert await google.refused("GET", f"/v1/{other}", None, query) == "INVALID_ARGUMENT"
