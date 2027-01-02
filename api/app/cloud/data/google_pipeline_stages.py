"""The stages of Firestore pipelines that google_pipeline does not run itself: literals, sample,
let (variables), unnest, find_nearest, union, subcollection, and the two write stages, delete and
update.

A write stage does not write. It adds a plan (a delete, or the new fields of a document) to the
list it is given, and google_pipeline applies that list once, at the end, inside the transaction.
"""

import copy
import random
from dataclasses import dataclass, field
from typing import Any

from sqlalchemy import select

from app.cloud.call import Refused
from app.cloud.data import google_names as n
from app.cloud.data import google_values as v
from app.cloud.data.google_filter import field_path
from app.cloud.data.google_pipeline_base import Env, Stored, _int, _kind, bad
from app.cloud.data.google_pipeline_fn import evaluate
from app.cloud.data.google_pipeline_vec import nearest, vector_of
from app.cloud.data.google_transforms import put_at
from app.cloud.data.tables_google import FirestoreDocument

MEASURES = ("euclidean", "cosine", "dot_product")


@dataclass
class Item:
    """One document or one computed row of a pipeline. `name` is None once a stage has shaped the
    fields, and `row` is the stored document the item came from, when it still is one. `env`
    holds the clock and the variables bound so far for this item."""

    name: str | None
    fields: dict[str, Any]
    row: FirestoreDocument | None
    env: Env = field(default_factory=Env)


@dataclass(frozen=True)
class Plan:
    """A write a write stage asked for: ("delete", name, None) or ("set", name, fields)."""

    kind: str
    name: str
    fields: dict[str, Any] | None


def map_items(value: dict[str, Any] | None) -> list[tuple[str, dict[str, Any]]]:
    """The entries of a map value, as (key, value) pairs in the order the client sent them."""
    if value is None or "mapValue" not in value:
        raise bad("This stage needs a map of its fields.")
    return list((value["mapValue"].get("fields") or {}).items())


def _no_writes(writes: list[Plan] | None) -> list[Plan]:
    if writes is None:
        raise Refused("INVALID_ARGUMENT", "A union takes no write stage.", 400)
    return writes


def literals(args: list[dict[str, Any]], now: Any) -> list[Item]:
    """Documents given in the request, as the source of a pipeline."""
    return [Item(None, v.stored_fields(dict(map_items(arg))), None, Env(now)) for arg in args]


def sample(items: list[Item], args: list[dict[str, Any]]) -> list[Item]:
    """A random sample: a count of documents, or a percentage (0 to 100) of each. Order is kept.
    The count is a whole number, and the percentage a double (the client's two forms)."""
    if len(args) != 2 or "stringValue" not in args[1]:
        raise bad("A sample takes a size and its mode, documents or percent.")
    mode = args[1]["stringValue"]
    if mode == "documents":
        if "integerValue" not in args[0] or int(args[0]["integerValue"]) < 0:
            raise bad("A document sample is a whole number, not negative.")
        count = int(args[0]["integerValue"])
        if count >= len(items):
            return list(items)
        keep = set(random.sample(range(len(items)), count))
        return [item for position, item in enumerate(items) if position in keep]
    if mode == "percent":
        percent = args[0].get("doubleValue")
        if percent is None or not 0 <= percent <= 100:
            raise bad("A percent sample is a number from 0 to 100.")
        return [item for item in items if random.random() * 100 < percent]
    raise bad("A sample mode is documents or percent.")


def let(items: list[Item], args: list[dict[str, Any]]) -> list[Item]:
    """Binds each name to its expression's value, for the stages after this one. Each name is
    bound in order, so a later one may read an earlier one."""
    if len(args) != 1:
        raise bad("let takes one map of names and expressions.")
    entries = map_items(args[0])
    out = []
    for item in items:
        variables = dict(item.env.variables)
        for alias, expr in entries:
            scope = Env(item.env.now, variables)
            variables[alias] = evaluate(expr, item.fields, item.name, env=scope)
        out.append(Item(item.name, item.fields, item.row, Env(item.env.now, variables)))
    return out


def unnest(items: list[Item], args: list[dict[str, Any]], options: dict[str, Any]) -> list[Item]:
    """One document per element of the array in the field, with the element in the alias field
    (and its position in the index field, when one is named). A document whose field is not an
    array is left out. The name and row of the document are kept (our reading, not confirmed)."""
    if len(args) != 2 or "fieldReferenceValue" not in args[1]:
        raise bad("unnest takes the array field and the alias field.")
    alias = field_path(args[1]["fieldReferenceValue"])
    index_field = options.get("index_field")
    index_path = None
    if index_field is not None:
        if "fieldReferenceValue" not in index_field:
            raise bad("The index of unnest is a field reference.")
        index_path = field_path(index_field["fieldReferenceValue"])
    out = []
    for item in items:
        array = evaluate(args[0], item.fields, item.name, env=item.env)
        if array is None or _kind(array) != "arrayValue":
            continue
        for position, element in enumerate(array["arrayValue"].get("values", [])):
            fields = copy.deepcopy(item.fields)
            put_at(fields, alias, element)
            if index_path is not None:
                put_at(fields, index_path, _int(position))
            out.append(Item(item.name, fields, item.row, item.env))
    return out


def find_nearest(
    items: list[Item], args: list[dict[str, Any]], options: dict[str, Any]
) -> list[Item]:
    """The documents whose vector is nearest to the query vector, nearest first. The arguments
    are the vector field, the query vector and the measure; the options are the limit and the
    field that receives the distance."""
    if len(args) != 3 or "stringValue" not in args[2]:
        raise bad("find_nearest takes the field, the vector and the measure.")
    measure = args[2]["stringValue"]
    if measure not in MEASURES:
        raise bad("A distance measure is euclidean, cosine or dot_product.")
    limit = None
    if "limit" in options:
        if "integerValue" not in options["limit"] or int(options["limit"]["integerValue"]) < 0:
            raise bad("The limit of find_nearest is a whole number, not negative.")
        limit = int(options["limit"]["integerValue"])
    distance_path = None
    if "distance_field" in options:
        if "fieldReferenceValue" not in options["distance_field"]:
            raise bad("The distance field of find_nearest is a field reference.")
        distance_path = field_path(options["distance_field"]["fieldReferenceValue"])
    pairs = []
    for item in items:
        pairs.append((item, evaluate(args[0], item.fields, item.name, env=item.env)))
    query_value = evaluate(args[1], {}, None, env=Env())
    query = _query_vector(query_value)
    found = nearest(pairs, query, measure, limit)
    out = []
    for score, item in found:
        fields = dict(item.fields)
        if distance_path is not None:
            put_at(fields, distance_path, {"doubleValue": score})
        out.append(Item(item.name, fields, item.row, item.env))
    return out


def _query_vector(value: Stored) -> list[float]:
    vector = vector_of(value)
    if vector is None:
        raise bad("The query of find_nearest is a vector of numbers.")
    return vector


def plan_delete(items: list[Item], writes: list[Plan] | None) -> list[Item]:
    """Plans the delete of each document in the pipeline. The items are passed on unchanged."""
    log = _no_writes(writes)
    for item in items:
        if item.name is not None and item.row is not None:
            log.append(Plan("delete", item.name, None))
    return items


def plan_update(
    items: list[Item], args: list[dict[str, Any]], now: Any, writes: list[Plan] | None
) -> list[Item]:
    """Plans the new fields of each document: the named expressions are written over its fields,
    and the items carry the new fields on."""
    log = _no_writes(writes)
    if len(args) != 1:
        raise bad("update takes one map of the fields to write.")
    entries = map_items(args[0])
    out = []
    for item in items:
        if item.name is None or item.row is None:
            out.append(item)
            continue
        fields = copy.deepcopy(item.fields)
        for alias, expr in entries:
            value = evaluate(expr, item.fields, item.name, env=item.env)
            if value is not None:
                put_at(fields, field_path(alias), value)
        log.append(Plan("set", item.name, fields))
        out.append(Item(item.name, fields, item.row, item.env))
    return out


async def union(items: list[Item], args: list[dict[str, Any]], run: Any) -> list[Item]:
    """The documents of this pipeline and of the pipeline in the argument, one after the other."""
    if len(args) != 1 or "pipelineValue" not in args[0]:
        raise bad("union takes one pipeline.")
    other = args[0]["pipelineValue"].get("stages") or []
    return items + await run(other)


async def subcollection(
    call: Any, database: str, items: list[Item], args: list[dict[str, Any]]
) -> list[Item]:
    """The documents of a subcollection of each document: the path of the subcollection is the
    argument (a collection ID, or a path relative to the document)."""
    if len(args) != 1 or "stringValue" not in args[0]:
        raise bad("subcollection takes the path of the subcollection.")
    path = args[0]["stringValue"].strip("/")
    if not path:
        raise bad("A subcollection path is not empty.")
    out: list[Item] = []
    for item in items:
        if item.name is None:
            continue
        collection = f"{item.name}/{path}"
        n.check_collection_name(collection)
        stmt = (
            select(FirestoreDocument)
            .where(
                FirestoreDocument.database == database, FirestoreDocument.collection == collection
            )
            .order_by(FirestoreDocument.name)
        )
        for row in (await call.session.execute(stmt)).scalars():
            out.append(Item(row.name, row.fields, row, item.env))
    return out
