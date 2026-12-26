from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import datetime

import httpx
from pydantic import BaseModel, field_validator
from pydantic import Field as Param


class Fact(BaseModel):
    key: str
    label: str
    value: str | int | float
    unit: str | None


class Highlight(BaseModel):
    """A comparison worked out in code, so that the AI does not have to."""

    label: str
    value: str
    evidence: list[str]


def listed(names: list[str]) -> str:
    return " and ".join(filter(None, [", ".join(names[:-1]), names[-1]]))


class Snapshot(BaseModel):
    title: str
    source_name: str
    source_url: str
    fetched_at: datetime
    facts: list[Fact]
    # Empty for a source with nothing to compare, and for snapshots saved before highlights.
    highlights: list[Highlight] = []

    @field_validator("facts")
    @classmethod
    def keys_are_unique(cls, facts: list[Fact]) -> list[Fact]:
        if len({fact.key for fact in facts}) != len(facts):
            raise ValueError("fact keys must be unique")
        return facts


class Field(BaseModel):
    name: str
    label: str
    placeholder: str


class Finding(BaseModel):
    title: str
    detail: str
    evidence: list[str] = Param(description="Keys of the facts that support this finding")


class Report(BaseModel):
    summary: str
    findings: list[Finding]


class SourceError(Exception):
    pass


@dataclass(frozen=True)
class Source[P: BaseModel]:
    id: str
    name: str
    description: str
    params: type[P]
    instructions: str
    suggestions: list[str]
    notice: str | None
    fetch: Callable[[httpx.AsyncClient, P], Awaitable[Snapshot]]

    @property
    def fields(self) -> list[Field]:
        return [
            Field(name=name, label=str(info.title), placeholder=str((info.examples or [""])[0]))
            for name, info in self.params.model_fields.items()
        ]
