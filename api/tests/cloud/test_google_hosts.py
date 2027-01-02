"""The Host names of the Google APIs: a name sends a call to that API only, and no name keeps the
fixed rules of the shared addresses (app/cloud/google_hosts.py)."""

import json
from collections.abc import AsyncIterator
from datetime import UTC, datetime, timedelta
from typing import Any, cast

import httpx
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI

from app.cloud import google_hosts
from app.cloud.keys import make_google
from app.cloud.mailai import Options as MailaiOptions
from app.cloud.server import Signals, services
from app.config import Settings

from .secrets_support import jwt

SECRETS = "secretmanager.googleapis.com"
NOTHING: Any = None


def claimed_by(raw_path: str, query: str, headers: dict[str, str]) -> list[str]:
    listed = services(NOTHING, NOTHING, Signals(), cast(MailaiOptions, NOTHING))
    return [service.name for service in listed if service.claims(raw_path, query, headers)]


@pytest.mark.parametrize(
    ("headers", "name"),
    [
        ({"host": "firestore.localhost:8200"}, "firestore"),
        ({"host": "redis.localhost"}, "redis"),
        ({"host": "Firestore.localhost"}, None),
        ({"host": "firestore"}, None),
        ({"host": "sqs.localhost"}, None),
        ({"host": "localhost:8200"}, None),
        ({}, None),
    ],
)
def test_a_host_names_a_google_api_only_when_its_label_is_one(
    headers: dict[str, str], name: str | None
) -> None:
    assert google_hosts.named(headers) == name


def test_only_admits_the_named_apis_and_every_api_when_no_name() -> None:
    assert google_hosts.only({"host": "test"}, "pubsub")
    assert google_hosts.only({"host": "pubsub.localhost"}, "pubsub", "cloudtasks")
    assert not google_hosts.only({"host": "firestore.localhost"}, "pubsub")


def test_a_named_firestore_call_is_claimed_by_firestore_alone() -> None:
    headers = {"host": "firestore.localhost"}
    assert claimed_by("/v1/projects/p/databases/(default)/documents/c/d", "", headers) == ["data"]
    assert claimed_by("/v1/projects/p/secrets", "", headers) == []


def test_a_named_secret_manager_call_is_not_claimed_by_firestore() -> None:
    headers = {"host": "secretmanager.localhost"}
    assert claimed_by("/v1/projects/p/locations/us-east-1/backups", "", headers) == ["secrets"]


def test_an_unnamed_region_backup_is_claimed_by_firestore_and_then_secret_manager() -> None:
    assert claimed_by("/v1/projects/p/locations/us-east-1/backups", "", {}) == ["data", "secrets"]
    assert claimed_by("/v1/projects/p/locations/us/backups", "", {}) == ["data", "secrets"]


def test_cloud_logging_locations_are_claimed_only_by_a_logging_name() -> None:
    assert claimed_by("/v2/projects/p/locations/us-east-1", "", {}) == ["topics"]
    assert claimed_by("/v2/projects/p/locations/us-east-1", "", {"host": "logging.localhost"}) == [
        "monitor"
    ]


def test_a_shared_operation_list_is_claimed_by_network_only_for_its_own_names() -> None:
    operations = "/v1/projects/p/locations/global/operations"
    assert claimed_by(operations, "", {}) == ["sql", "secrets"]
    assert claimed_by(operations, "", {"host": "apigateway.localhost"}) == ["network"]


@pytest.fixture
async def http(cloud: FastAPI) -> AsyncIterator[httpx.AsyncClient]:
    transport = httpx.ASGITransport(cloud)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        yield client


async def secret_manager_token(cloud: FastAPI, cloud_settings: Settings) -> str:
    async with cloud.state.sessions.begin() as session:
        key = json.loads(await make_google(session, cloud_settings, ""))
    private = serialization.load_pem_private_key(key["private_key"].encode(), None)
    assert isinstance(private, rsa.RSAPrivateKey)
    now = datetime.now(UTC)
    header = {"alg": "RS256", "typ": "JWT", "kid": key["private_key_id"]}
    claims = {
        "iss": key["client_email"],
        "sub": key["client_email"],
        "aud": f"https://{SECRETS}/",
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=30)).timestamp()),
    }
    return jwt(private, header, claims)


async def test_an_unnamed_region_backup_is_answered_by_secret_manager(
    cloud: FastAPI, cloud_settings: Settings, http: httpx.AsyncClient
) -> None:
    token = await secret_manager_token(cloud, cloud_settings)
    reply = await http.get(
        "/v1/projects/p1/locations/us-east-1/backups", headers={"authorization": f"Bearer {token}"}
    )
    assert reply.status_code == 200, reply.text
    assert reply.json() == {"backups": [], "unreachable": []}


async def test_a_backup_named_for_firestore_is_refused_in_firestore_shape(
    cloud: FastAPI, cloud_settings: Settings, http: httpx.AsyncClient
) -> None:
    token = await secret_manager_token(cloud, cloud_settings)
    reply = await http.get(
        "/v1/projects/p1/locations/us-east-1/backups",
        headers={"authorization": f"Bearer {token}", "host": "firestore.localhost"},
    )
    # Firestore's calls are off on this server, so its own refusal answers the named call.
    assert reply.status_code == 503, reply.text
    assert reply.json()["error"]["message"].startswith("Firestore")


async def test_a_google_named_call_that_no_part_claims_is_not_found_in_google_shape(
    http: httpx.AsyncClient,
) -> None:
    reply = await http.get("/v2/projects/P", headers={"host": "logging.localhost"})
    assert reply.status_code == 404
    assert reply.json() == {
        "error": {
            "code": 404,
            "message": "This address is not one of this server's calls.",
            "status": "NOT_FOUND",
        }
    }
