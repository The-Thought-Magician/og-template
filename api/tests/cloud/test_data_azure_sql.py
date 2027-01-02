"""Cosmos SQL and its evaluation over documents. No database and no network."""

import pytest

from app.cloud.data import azure_cosmos_eval as evaluate
from app.cloud.data import azure_cosmos_sql as sql
from app.cloud.data.azure_errors import Failure

DOCS = [{"id": "a", "n": 1, "tags": ["x"]}, {"id": "b", "n": 5}, {"id": "c", "n": 3, "name": "Ann"}]


def run(text: str, params: dict | None = None) -> list:
    return evaluate.run(
        sql.parse_query(text, 10_000), [dict(doc) for doc in DOCS], params or {}, 5.0
    )


def test_filter_order_and_top() -> None:
    assert run("SELECT VALUE c.id FROM c WHERE c.n >= 3 ORDER BY c.n DESC") == ["b", "c"]
    assert run("SELECT TOP 1 c.id FROM c ORDER BY c.n") == [{"id": "a"}]


def test_aggregates_over_all_matches() -> None:
    assert run("SELECT VALUE COUNT(1) FROM c") == [3]
    assert run("SELECT VALUE SUM(c.n) FROM c") == [9]


def test_parameters_and_between() -> None:
    assert run("SELECT c.id FROM c WHERE c.id = @id", {"id": "b"}) == [{"id": "b"}]
    assert [doc["id"] for doc in run("SELECT * FROM c WHERE c.n BETWEEN 2 AND 4")] == ["c"]


def test_missing_properties_are_left_out() -> None:
    # The document matches, and its empty projection is still a result, as Cosmos returns it.
    assert run("SELECT c.name FROM c WHERE c.id = 'a'") == [{}]


def test_refused_features_are_named() -> None:
    for text in [
        "SELECT * FROM c JOIN d IN c.x",
        "SELECT VALUE c.id FROM c UNION SELECT VALUE c.id FROM c",
        "SELECT * FROM c WHERE NOPE(c.id)",
    ]:
        with pytest.raises(Failure):
            run(text)


def test_query_length_is_capped() -> None:
    with pytest.raises(Failure):
        sql.parse_query("SELECT * FROM c", 4)
