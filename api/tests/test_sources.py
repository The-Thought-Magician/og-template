from datetime import UTC, datetime
from typing import Annotated

import httpx
import pytest
from pydantic import BaseModel, ValidationError
from pydantic import Field as Param

from app.insights.github import github
from app.insights.source import Fact, Field, Snapshot, Source
from app.insights.sources import SOURCES
from app.insights.weather import weather


def snapshot(*facts: Fact) -> Snapshot:
    return Snapshot(
        title="Title",
        source_name="Name",
        source_url="https://example.com/",
        fetched_at=datetime(2026, 12, 26, tzinfo=UTC),
        facts=list(facts),
    )


def test_form_fields_come_from_the_params_model() -> None:
    class Params(BaseModel):
        owner: Annotated[str, Param(title="Owner", examples=["python", "other"])]
        repo: Annotated[str, Param(title="Repository", examples=["cpython"])]

    async def fetch(client: httpx.AsyncClient, params: Params) -> Snapshot:
        return snapshot()

    source = Source(
        id="repo",
        name="Repository",
        description="A repository.",
        params=Params,
        instructions="",
        suggestions=[],
        notice=None,
        fetch=fetch,
    )
    assert source.fields == [
        Field(name="owner", label="Owner", placeholder="python"),
        Field(name="repo", label="Repository", placeholder="cpython"),
    ]


def test_fact_values_keep_their_type() -> None:
    values = [Fact(key=str(v), label="x", value=v, unit=None).value for v in ("1", 1, 1.0)]
    assert [type(v) for v in values] == [str, int, float]


def test_fact_keys_are_unique_in_a_snapshot() -> None:
    fact = Fact(key="a", label="A", value=1, unit=None)
    with pytest.raises(ValidationError, match="unique"):
        snapshot(fact, fact)


def test_sources_are_listed_by_id() -> None:
    assert SOURCES == {"weather": weather, "github": github}
    assert all(key == source.id for key, source in SOURCES.items())
