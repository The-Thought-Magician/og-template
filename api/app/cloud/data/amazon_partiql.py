"""PartiQL: ExecuteStatement, BatchExecuteStatement and ExecuteTransaction.

A statement is read into a small tree by a tokenizer and a parser; it is never run as SQL or as
code. Supported forms, with `?` for a parameter and attributes in double quotes or bare:

- SELECT * | attr, ... FROM "table" [WHERE attr op value AND ...]
- INSERT INTO "table" VALUE {'attr': value, ...}
- UPDATE "table" SET attr = value, ... [REMOVE attr, ...] WHERE key = value AND ...
- DELETE FROM "table" WHERE key = value AND ...

UPDATE and DELETE need the full key in WHERE, as DynamoDB requires. Any other statement is refused
with a plain sentence. Text values are read as strings, numbers as numbers, and a struct or list
as a map or list, all in DynamoDB's JSON form.
"""

import re
from collections.abc import Callable
from dataclasses import dataclass
from typing import Any

from sqlalchemy import select

from app.cloud import tokens
from app.cloud.auth import server_secret
from app.cloud.call import Refused
from app.cloud.data import amazon_eval as evaluate
from app.cloud.data import amazon_keys as keys
from app.cloud.data import amazon_types as types
from app.cloud.data.amazon_common import (
    Ask,
    Body,
    Detailed,
    int_param,
    list_param,
    table_named,
)
from app.cloud.data.amazon_expr import invalid
from app.cloud.data.amazon_items import consumed, read_units
from app.cloud.data.amazon_read import Target, order_and_start, page
from app.cloud.data.amazon_store import Store, indexes_of
from app.cloud.data.amazon_txn import idempotent
from app.cloud.data.tables_amazon import DynamoItem, DynamoTable

TOKEN = re.compile(
    r"\s*(?:(?P<str>'(?:[^']|'')*')|(?P<quoted>\"[^\"]+\")|(?P<num>-?\d+(?:\.\d+)?)"
    r"|(?P<word>[A-Za-z_][A-Za-z0-9_]*)|(?P<op><>|<=|>=|[=<>(),{}\[\]:?*.]))"
)
COMPARE = ("=", "<>", "<", "<=", ">", ">=")
# Structs and lists may nest this deep, as DynamoDB values may; past it a statement is refused,
# so a long run of brackets cannot reach Python's recursion limit.
MAX_DEPTH = 32
NEXT_CLOUD = "dynamo-partiql"
SCAN_LIMIT = 1000
Item = dict[str, Any]


@dataclass
class Statement:
    kind: str
    table: str
    projection: list[str] | None = None
    where: list[tuple[str, str, Any]] | None = None
    sets: list[tuple[str, Any]] | None = None
    removes: list[str] | None = None
    value: Any = None


def _tokens(text: str) -> list[tuple[str, str]]:
    found: list[tuple[str, str]] = []
    position = 0
    text = text.rstrip().rstrip(";").rstrip()
    while position < len(text):
        match = TOKEN.match(text, position)
        if match is None:
            raise invalid("Statement is not valid PartiQL: unexpected character")
        position = match.end()
        # One group always matches: the pattern's alternatives cover every token.
        kind = next(k for k in ("str", "quoted", "num", "word", "op") if match.group(k) is not None)
        found.append((kind, match.group(kind)))
    return found


class Reader:
    """Walks the tokens of one statement, and counts the `?` parameters as it goes."""

    def __init__(self, text: str, params: list[dict[str, Any]]) -> None:
        if len(text.encode()) > 8192:
            raise invalid("Statement size has exceeded the maximum allowed size")
        self.tokens = _tokens(text)
        self.at = 0
        self.params = params
        self.used = 0
        self.depth = 0

    def peek(self) -> tuple[str, str] | None:
        return self.tokens[self.at] if self.at < len(self.tokens) else None

    def take(self) -> tuple[str, str]:
        token = self.peek()
        if token is None:
            raise invalid("Statement is not valid PartiQL: unexpected end")
        self.at += 1
        return token

    def word(self, text: str) -> bool:
        token = self.peek()
        if token is not None and token[0] == "word" and token[1].upper() == text:
            self.at += 1
            return True
        return False

    def expect_word(self, text: str) -> None:
        if not self.word(text):
            raise invalid(f"Statement is not valid PartiQL: expected {text}")

    def op(self, text: str) -> bool:
        token = self.peek()
        if token == ("op", text):
            self.at += 1
            return True
        return False

    def expect_op(self, text: str) -> None:
        if not self.op(text):
            raise invalid(f"Statement is not valid PartiQL: expected {text}")

    def name(self) -> str:
        kind, text = self.take()
        if kind == "quoted":
            return text[1:-1]
        if kind == "word":
            return text
        raise invalid("Statement is not valid PartiQL: a name is expected")

    def value(self) -> Any:
        """A literal, a parameter, a struct or a list: returned as a DynamoDB value node."""
        kind, text = self.take()
        if kind == "op" and text == "?":
            index = self.used
            self.used += 1
            if index >= len(self.params):
                raise invalid("Number of parameters in request and statement don't match.")
            return ("const", self.params[index])
        if kind == "str":
            return ("const", {"S": text[1:-1].replace("''", "'")})
        if kind == "num":
            return ("const", {"N": text})
        if kind == "word" and text.upper() in ("TRUE", "FALSE"):
            return ("const", {"BOOL": text.upper() == "TRUE"})
        if kind == "word" and text.upper() == "NULL":
            return ("const", {"NULL": True})
        if kind == "op" and text == "{":
            return self._nested(self._struct)
        if kind == "op" and text == "[":
            return self._nested(self._list)
        raise invalid("Statement is not valid PartiQL: a value is expected")

    def _nested(self, read: Callable[[], Any]) -> Any:
        self.depth += 1
        if self.depth > MAX_DEPTH:
            raise invalid("Statement nesting is too deep")
        node = read()
        self.depth -= 1
        return node

    def _list(self) -> Any:
        items = []
        while not self.op("]"):
            items.append(self.value())
            self.op(",")
        return ("list", items)

    def _struct(self) -> Any:
        members = []
        while not self.op("}"):
            kind, key = self.take()
            if kind != "str":
                raise invalid("Statement is not valid PartiQL: struct keys are strings")
            self.expect_op(":")
            members.append((key[1:-1], self.value()))
            self.op(",")
        return ("struct", members)

    def finish(self) -> None:
        if self.at != len(self.tokens):
            raise invalid("Statement is not valid PartiQL: unexpected text at the end")
        if self.used != len(self.params):
            raise invalid("Number of parameters in request and statement don't match.")


def _node_value(node: Any) -> Any:
    """A parsed value node as a DynamoDB value. Structs and lists are built recursively."""
    if node[0] == "const":
        return types.check_value(node[1])
    if node[0] == "list":
        return {"L": [_node_value(item) for item in node[1]]}
    members = {name: _node_value(inner) for name, inner in node[1]}
    return {"M": members}


def _where(reader: Reader) -> list[tuple[str, str, Any]]:
    clauses = []
    while True:
        attribute = reader.name()
        operator = reader.take()
        op = operator[1]
        if op not in COMPARE:
            raise invalid("Statement is not valid PartiQL: comparison expected in WHERE")
        clauses.append((attribute, op, reader.value()))
        if not reader.word("AND"):
            return clauses


def parse(text: str, params: list[dict[str, Any]]) -> Statement:
    reader = Reader(text, params)
    if reader.word("SELECT"):
        projection: list[str] | None = None
        if reader.op("*"):
            projection = None
        else:
            projection = [reader.name()]
            while reader.op(","):
                projection.append(reader.name())
        reader.expect_word("FROM")
        table = reader.name()
        where = _where(reader) if reader.word("WHERE") else None
        reader.finish()
        return Statement("SELECT", table, projection=projection, where=where)
    if reader.word("INSERT"):
        reader.expect_word("INTO")
        table = reader.name()
        reader.expect_word("VALUE")
        value = reader.value()
        reader.finish()
        return Statement("INSERT", table, value=value)
    if reader.word("UPDATE"):
        table = reader.name()
        reader.expect_word("SET")
        sets: list[tuple[str, Any]] = []
        while True:
            attribute = reader.name()
            reader.expect_op("=")
            sets.append((attribute, reader.value()))
            if not reader.op(","):
                break
        removes: list[str] = []
        if reader.word("REMOVE"):
            removes.append(reader.name())
            while reader.op(","):
                removes.append(reader.name())
        reader.expect_word("WHERE")
        where = _where(reader)
        reader.finish()
        return Statement("UPDATE", table, where=where, sets=sets, removes=removes)
    if reader.word("DELETE"):
        reader.expect_word("FROM")
        table = reader.name()
        reader.expect_word("WHERE")
        where = _where(reader)
        reader.finish()
        return Statement("DELETE", table, where=where)
    raise Refused(
        "ValidationException",
        "This PartiQL statement is not built on this server; "
        "use a select, insert, update or delete.",
        400,
    )


def _key_from(table: DynamoTable, where: list[tuple[str, str, Any]] | None) -> keys.KeyParts | None:
    """The key a WHERE clause names in full, or None when it names less than the key."""
    if not where or any(op != "=" for _, op, _ in where):
        return None
    given = {attribute: _node_value(node) for attribute, _, node in where}
    names = set(keys.key_names(table)) - {None}
    if set(given) != names:
        return None
    return keys.parts_of(table, given)


def _filter(where: list[tuple[str, str, Any]] | None, item: dict[str, Any]) -> bool:
    for attribute, op, node in where or []:
        left = item.get(attribute)
        right = _node_value(node)
        if left is None:
            return False
        ok = {"=": types.equal, "<>": lambda a, b: not types.equal(a, b)}.get(op)
        if ok is not None:
            if not ok(left, right):
                return False
            continue
        if next(iter(left)) != next(iter(right)) or next(iter(left)) not in ("S", "N", "B"):
            return False
        order = types.compare(left, right)
        if not {"<": order < 0, "<=": order <= 0, ">": order > 0, ">=": order >= 0}[op]:
            return False
    return True


async def _run(ask: Ask, statement: Statement) -> Body:
    """Runs one parsed statement and answers its body."""
    table = await table_named(ask, statement.table)
    if statement.kind == "SELECT":
        return await _select(ask, table, statement)
    if statement.kind == "INSERT":
        return await _insert(ask, table, statement)
    if statement.kind == "UPDATE":
        return await _update(ask, table, statement)
    return await _delete(ask, table, statement)


async def _select(ask: Ask, table: DynamoTable, statement: Statement) -> Body:
    parts = _key_from(table, statement.where)
    items: list[dict[str, Any]] = []
    more_key: Item | None = None
    if parts is not None:
        found = (await ask.session.execute(_key_row(table, parts))).scalar_one_or_none()
        if found is not None and _filter(statement.where, found.attrs):
            items.append(found.attrs)
    else:
        items, more_key = await _scan(ask, table, statement)
    if statement.projection is not None:
        paths = [("path", (("name", n),)) for n in statement.projection]
        items = [evaluate.project(item, paths) for item in items]
    body: Body = {"Items": items}
    if more_key is not None:
        body["NextToken"] = tokens.issue(
            server_secret(ask.settings), NEXT_CLOUD, {"after": more_key}, ask.now
        )
    mode = ask.params.get("ConsumedCapacity")
    if mode:
        body["ConsumedCapacity"] = consumed(ask, table, read_units(0, True), mode)
    return body


def _key_row(table: DynamoTable, parts: keys.KeyParts) -> Any:
    return select(DynamoItem).where(
        DynamoItem.table_id == table.id,
        DynamoItem.hk == parts.hk_text,
        DynamoItem.rk_key == parts.rk_key,
    )


async def _scan(
    ask: Ask, table: DynamoTable, statement: Statement
) -> tuple[list[dict[str, Any]], Item | None]:
    """One page of the rows that pass the WHERE clause, in key order. The page ends with the key
    to continue from, which the caller sends back as NextToken."""
    target = Target(table, None)
    after = _after(ask, table)
    order, values = order_and_start(target, {}, after, scan=True)
    limit = int_param(ask.params, "Limit", 1, 100_000) or SCAN_LIMIT
    rows, more = await page(ask, target, [], order, values, True, limit)
    items = [row.item for row in rows if _filter(statement.where, row.item)]
    return items, (rows[-1].key if more and rows else None)


def _after(ask: Ask, table: DynamoTable) -> Item | None:
    token = ask.params.get("NextToken")
    if token is None:
        return None
    try:
        claims = tokens.check(server_secret(ask.settings), str(token), NEXT_CLOUD, ask.now)
    except tokens.TokenError:
        raise invalid("The NextToken is not valid") from None
    return claims["after"]


async def _insert(ask: Ask, table: DynamoTable, statement: Statement) -> Body:
    if statement.value is None or statement.value[0] != "struct":
        raise invalid("INSERT VALUE needs a struct")
    item = types.check_item(_node_value(statement.value)["M"])
    parts = keys.parts_from_item(table, item)
    store = Store(ask.session, table, await indexes_of(ask.session, table), ask.now)
    row = await store.lock_row(parts)
    if row.attrs:
        raise Refused("DuplicateItemException", "Duplicate primary key exists in table", 400)
    await store.commit(parts, row, item)
    return {"Items": []}


async def _update(ask: Ask, table: DynamoTable, statement: Statement) -> Body:
    parts = _key_from(table, statement.where)
    if parts is None:
        raise invalid("An UPDATE needs the full key in its WHERE clause")
    # A key attribute cannot change: the row's key columns would then disagree with its item.
    key_names = set(keys.key_names(table)) - {None}
    changed = [name for name, _ in statement.sets or []] + list(statement.removes or [])
    if any(name in key_names for name in changed):
        raise invalid("Cannot update attribute of the key. This attribute is part of the key")
    store = Store(ask.session, table, await indexes_of(ask.session, table), ask.now)
    row = await store.lock_row(parts)
    try:
        base = dict(row.attrs) if row.attrs else dict(parts.attrs(keys.key_names(table)))
        for attribute, node in statement.sets or []:
            base[attribute] = _node_value(node)
        for attribute in statement.removes or []:
            base.pop(attribute, None)
        types.check_item(base)
    except Refused:
        await _undo_empty(ask, row)
        raise
    await store.commit(parts, row, base)
    return {"Items": []}


async def _undo_empty(ask: Ask, row: DynamoItem) -> None:
    """Removes the empty row a refused write locked, so a batch keeps no trace of it."""
    if not row.attrs:
        await ask.session.delete(row)
        await ask.session.flush()


async def _delete(ask: Ask, table: DynamoTable, statement: Statement) -> Body:
    parts = _key_from(table, statement.where)
    if parts is None:
        raise invalid("A DELETE needs the full key in its WHERE clause")
    store = Store(ask.session, table, await indexes_of(ask.session, table), ask.now)
    row = await store.lock_row(parts)
    await store.commit(parts, row, None)
    return {"Items": []}


def _params_of(body: dict[str, Any]) -> list[dict[str, Any]]:
    values = list_param(body, "Parameters", 1, 1000) or []
    return [types.check_value(v) for v in values]


async def execute_statement(ask: Ask) -> Body:
    text = ask.params.get("Statement")
    if not isinstance(text, str) or not 1 <= len(text) <= 8192:
        raise invalid("Statement must be 1 to 8192 characters")
    statement = parse(text, _params_of(ask.params))
    return await _run(ask, statement)


async def batch_execute_statement(ask: Ask) -> Body:
    statements = list_param(ask.params, "Statements", 1, 25, required=True) or []
    responses: list[Body] = []
    for entry in statements:
        if not isinstance(entry, dict) or not isinstance(entry.get("Statement"), str):
            raise invalid("Each statement needs a Statement")
        params = _params_of(entry)
        try:
            responses.append(await _run(ask, parse(entry["Statement"], params)))
        except Refused as refused:
            responses.append({"Error": {"Code": refused.code, "Message": refused.message}})
    return {"Responses": [_batch_item(r) for r in responses]}


def _batch_item(body: Body) -> Body:
    if "Error" in body:
        return body
    shown = body.get("Items") or []
    return {"Item": shown[0]} if shown else {}


async def execute_transaction(ask: Ask) -> Body:
    async def run() -> Body:
        return await _execute_transaction(ask)

    return await idempotent(ask, run)


async def _execute_transaction(ask: Ask) -> Body:
    entries = list_param(ask.params, "TransactStatements", 1, 100, required=True) or []
    reasons: list[dict[str, Any]] = []
    responses: list[Body] = []
    failed = False
    for entry in entries:
        if not isinstance(entry, dict) or not isinstance(entry.get("Statement"), str):
            raise invalid("Each transact statement needs a Statement")
        params = _params_of(entry)
        try:
            result = await _run(ask, parse(entry["Statement"], params))
            reasons.append({"Code": "None"})
            responses.append(_batch_item(result))
        except Refused as refused:
            failed = True
            reasons.append({"Code": refused.code, "Message": refused.message})
            responses.append({})
    if failed:
        raise Detailed(
            "TransactionCanceledException",
            "Transaction cancelled, please refer cancellation reasons for specific reasons",
            400,
            {"CancellationReasons": reasons},
        )
    body: Body = {"Responses": responses}
    if ask.params.get("ReturnConsumedCapacity", "NONE") != "NONE":
        body["ConsumedCapacity"] = []
    return body
