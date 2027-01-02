"""Handler checks for the Azure data fixes, with a fake session that answers from preset rows.

The statements are not read: a test lists the rows each query returns, in the order the handler
asks for them. No database, network or container is used.
"""

import base64
import json
from datetime import UTC, datetime
from types import SimpleNamespace
from typing import Any, cast

import pytest
from pydantic import SecretStr
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.cloud import tokens
from app.cloud.auth import server_secret
from app.cloud.call import Call, Request
from app.cloud.data import (
    azure_auth,
    azure_cosmos,
    azure_cosmos_auth,
    azure_cosmos_items,
    azure_cosmos_users,
    azure_entities,
    azure_keys,
)
from app.cloud.data.azure_errors import Failure
from app.cloud.data.tables_azure import (
    AzureContainer,
    AzureDatabase,
    AzureEntity,
    AzureItem,
    AzureTable,
)
from app.config import Settings
from app.models import CloudKey

NOW = datetime(2027, 1, 1, tzinfo=UTC)
DATE = "Sun, 01 Jan 2027 00:00:00 GMT"
BEARER_CLAIMS = {"key": "acct", "aud": "https://storage.azure.com", "tid": "tenant"}
SETTINGS = cast(Settings, SimpleNamespace(cloud_secret=SecretStr("k" * 40)))
CALLER = azure_cosmos_auth.CosmosCaller("cosmos-acct", "", None)


class Rows:
    def __init__(self, items: list[Any]) -> None:
        self._items = list(items)

    def all(self) -> list[Any]:
        return list(self._items)

    def first(self) -> Any:
        return self._items[0] if self._items else None


class Savepoint:
    async def __aenter__(self) -> "Savepoint":
        return self

    async def __aexit__(self, *exc: object) -> bool:
        return False


class FakeSession:
    def __init__(
        self,
        gets: dict[Any, Any] | None = None,
        lists: list[list[Any]] | None = None,
        scalars: list[Any] | None = None,
        fail_flush: list[Exception] | None = None,
    ) -> None:
        self.gets = dict(gets or {})
        self.lists = list(lists or [])
        self.values = list(scalars or [])
        self.fail_flush = list(fail_flush or [])
        self.added: list[Any] = []

    async def get(self, model: object, ident: Any, with_for_update: bool | None = None) -> Any:
        return self.gets.get(ident)

    async def scalars(self, stmt: object) -> Rows:
        return Rows(self.lists.pop(0))

    async def scalar(self, stmt: object) -> Any:
        return self.values.pop(0)

    def begin_nested(self) -> Savepoint:
        return Savepoint()

    def add(self, row: Any) -> None:
        self.added.append(row)

    async def flush(self) -> None:
        if self.fail_flush:
            raise self.fail_flush.pop(0)


def _make(
    method: str,
    path: str,
    headers: dict[str, str] | None = None,
    body: bytes = b"",
    session: Any = None,
) -> Call:
    request = Request(
        method=method, raw_path=path, query="", headers=headers or {}, body=body, request_id="r"
    )
    return Call(request=request, session=session, settings=SETTINGS, now=NOW)


def _container(lsn: int = 0) -> AzureContainer:
    return AzureContainer(
        account="cosmos-acct",
        database="d",
        id="c",
        rid="rc",
        paths=["/pk"],
        indexing={},
        default_ttl=None,
        unique_keys=[],
        offer=400,
        offer_rid="o",
        lsn=lsn,
        created_at=NOW,
    )


def _item(lsn: int, live: bool) -> AzureItem:
    doc = {"_ts": int(NOW.timestamp()) if live else 0, "ttl": 10}
    return AzureItem(
        account="cosmos-acct",
        database="d",
        container="c",
        pk='["p"]',
        id=f"i{lsn}",
        doc=doc,
        lsn=lsn,
    )


def _scope(session: FakeSession, scan_rows: int = 1000) -> azure_cosmos_items.Scope:
    return azure_cosmos_items.Scope(
        session=cast(AsyncSession, session),
        account="cosmos-acct",
        database="d",
        container=_container(),
        now=NOW,
        item_bytes=10**6,
        scan_rows=scan_rows,
        seconds=5.0,
        sql_bytes=10**5,
    )


def _database() -> AzureDatabase:
    return AzureDatabase(account="cosmos-acct", id="d", rid="rd", created_at=None)


def _fake_box(monkeypatch: pytest.MonkeyPatch, opened: list[bytes]) -> None:
    def decrypt(value: bytes) -> bytes:
        opened.append(value)
        return value

    monkeypatch.setattr(azure_cosmos_auth, "box", lambda secret: SimpleNamespace(decrypt=decrypt))


async def test_master_sign_in_opens_only_the_key_of_the_address(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    raw = b"m" * 64
    opened: list[bytes] = []
    _fake_box(monkeypatch, opened)
    key = CloudKey(
        id="cosmos-acct", cloud=azure_cosmos_auth.KIND, secret=raw, settings={"databases": ""}
    )
    other = CloudKey(
        id="cosmos-other",
        cloud=azure_cosmos_auth.KIND,
        secret=b"o" * 64,
        settings={"databases": ""},
    )
    session = FakeSession(gets={"cosmos-acct": key, "cosmos-other": other})
    sig = azure_cosmos_auth.master_signature(raw, "GET", "dbs", "", DATE, "")
    call = _make("GET", "/dbs", {"x-ms-date": DATE, "host": "acct.localhost:8200"}, session=session)
    caller = await azure_cosmos_auth._master(call, {"sig": sig}, "/dbs")
    assert caller == azure_cosmos_auth.CosmosCaller("cosmos-acct", "", None)
    assert opened == [raw]


async def test_master_sign_in_with_no_account_in_the_address_opens_no_key(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    opened: list[bytes] = []
    _fake_box(monkeypatch, opened)
    session = FakeSession(
        gets={"cosmos-other": CloudKey(id="cosmos-other", cloud=azure_cosmos_auth.KIND)}
    )
    call = _make("GET", "/dbs", {"x-ms-date": DATE, "host": "127.0.0.1:8200"}, session=session)
    with pytest.raises(Failure):
        await azure_cosmos_auth._master(call, {"sig": "x"}, "/dbs")
    assert opened == []


@pytest.mark.parametrize(
    ("host", "name"),
    [
        ("Acct.example:80", "acct"),
        ("127.0.0.1:8200", ""),
        ("localhost:8200", ""),
        ("-bad.example", ""),
    ],
)
def test_account_is_the_first_label_of_the_address(host: str, name: str) -> None:
    assert azure_cosmos_auth.account_of(host) == name


async def test_database_list_pages_with_a_continuation() -> None:
    rows = [
        AzureDatabase(account="cosmos-acct", id=name, rid=f"r{name}", created_at=None)
        for name in ("a1", "a2", "a3")
    ]
    session = FakeSession(lists=[rows])
    response = await azure_cosmos._dbs(
        _make("GET", "/dbs", {"x-ms-max-item-count": "2"}, session=session), CALLER, []
    )
    body = json.loads(bytes(response.body))
    assert [db["id"] for db in body["Databases"]] == ["a1", "a2"]
    assert base64.urlsafe_b64decode(response.headers["x-ms-continuation"]).decode() == "a2"


async def test_user_list_pages_with_a_continuation() -> None:
    users = [SimpleNamespace(id=name, rid=f"u{name}") for name in ("u1", "u2", "u3")]
    session = FakeSession(gets={("cosmos-acct", "d"): _database()}, lists=[users])
    call = _make("GET", "/dbs/d/users", {"x-ms-max-item-count": "2"}, session=session)
    response = await azure_cosmos_users._users(call, CALLER, "d", [])
    assert [user["id"] for user in json.loads(bytes(response.body))["Users"]] == ["u1", "u2"]
    assert "x-ms-continuation" in response.headers


async def test_containers_route_lists_and_reads_partition_key_ranges() -> None:
    cont = _container()
    session = FakeSession(
        gets={("cosmos-acct", "d"): _database(), ("cosmos-acct", "d", "c"): cont},
        lists=[[cont]],
    )
    listed = await azure_cosmos._dbs(
        _make("GET", "/dbs/d/colls", session=session), CALLER, ["d", "colls"]
    )
    assert json.loads(bytes(listed.body))["_count"] == 1
    ranges = await azure_cosmos._dbs(
        _make("GET", "/dbs/d/colls/c/pkranges", session=session),
        CALLER,
        ["d", "colls", "c", "pkranges"],
    )
    assert json.loads(bytes(ranges.body))["PartitionKeyRanges"][0]["maxExclusive"] == "FF"


async def test_a_container_with_a_throughput_out_of_range_is_refused() -> None:
    session = FakeSession(gets={("cosmos-acct", "d"): _database()})
    body = json.dumps({"id": "c", "partitionKey": {"paths": ["/pk"], "kind": "Hash"}}).encode()
    call = _make("POST", "/dbs/d/colls", {"x-ms-offer-throughput": "10"}, body, session)
    with pytest.raises(Failure):
        await azure_cosmos._dbs(call, CALLER, ["d", "colls"])


async def test_change_feed_moves_past_expired_rows_instead_of_stalling() -> None:
    result = await azure_cosmos_items.change_feed(
        _scope(FakeSession(lists=[[_item(5, False), _item(6, False)]])), None, None, None
    )
    assert result.status == 304
    assert result.etag == "6"
    result = await azure_cosmos_items.change_feed(
        _scope(FakeSession(lists=[[_item(5, False), _item(7, True)]])), None, None, None
    )
    assert result.status == 200
    assert result.etag == "7"
    assert result.body["_count"] == 1


async def test_read_feed_stops_at_the_scan_limit_and_continues_from_the_last_row(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    monkeypatch.setattr(azure_cosmos_items, "SCAN_CHUNK", 2)
    chunk = [_item(1, False), _item(2, False)]
    result = await azure_cosmos_items.read_feed(
        _scope(FakeSession(lists=[chunk]), scan_rows=2), "1", None
    )
    assert result.body["_count"] == 0
    cursor = azure_cosmos_items._cursor(azure_cosmos_items._token_decode(result.token))
    assert cursor == (chunk[-1].pk, chunk[-1].id)


async def test_upsert_that_loses_a_race_updates_the_entity_the_other_request_made() -> None:
    existing = AzureEntity(
        account="acct",
        table_name="tbl",
        partition_key="p",
        row_key="r",
        stamp=NOW,
        props={"a": ["Edm.String", "x"]},
    )
    session = FakeSession(
        gets={("acct", "tbl"): AzureTable(account="acct", name="tbl", acl=[])},
        scalars=[None, existing],
        fail_flush=[IntegrityError("insert", {}, Exception("duplicate"))],
    )
    row = await azure_entities.write(
        cast(AsyncSession, session),
        "acct",
        "tbl",
        ("p", "r"),
        {"PartitionKey": "p", "RowKey": "r", "b": "y"},
        NOW,
        merge=False,
        if_match=None,
        upsert=True,
    )
    assert row is existing
    assert row.props == {"b": ["Edm.String", "y"]}


async def test_a_key_made_at_the_same_moment_is_refused_in_a_sentence() -> None:
    session = FakeSession(fail_flush=[IntegrityError("insert", {}, Exception("duplicate"))])
    with pytest.raises(ValueError):
        await azure_keys.make_cosmos(cast(AsyncSession, session), SETTINGS, "acct", None)


async def test_a_new_cosmos_key_is_added_with_its_database_prefix() -> None:
    session = FakeSession()
    text = await azure_keys.make_cosmos(cast(AsyncSession, session), SETTINGS, "acct", "app")
    assert base64.b64decode(text)
    assert session.added[0].id == "cosmos-acct"
    assert session.added[0].settings == {"databases": "app"}


async def test_a_table_token_is_refused_on_another_accounts_path() -> None:
    token = tokens.issue(server_secret(SETTINGS), "azure", BEARER_CLAIMS, NOW)
    key = CloudKey(id="acct", cloud=azure_auth.KIND, settings={"tables": ""})
    headers = {"authorization": f"Bearer {token}", "dataserviceversion": "3.0"}
    with pytest.raises(Failure):
        await azure_auth.caller(
            _make("GET", "/other/Tables", headers, session=FakeSession(gets={"acct": key}))
        )
    caller = await azure_auth.caller(
        _make("GET", "/acct/Tables", headers, session=FakeSession(gets={"acct": key}))
    )
    assert caller.account == "acct"
