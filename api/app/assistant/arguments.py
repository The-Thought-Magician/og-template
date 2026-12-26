"""The shapes of tool arguments. A field that is not listed is refused."""

from typing import Annotated
from uuid import UUID

from pydantic import BaseModel, ConfigDict, StringConstraints

Line = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=200, pattern=r"^[^\r\n]*$"),
]
Body = Annotated[str, StringConstraints(min_length=1, max_length=10_000)]


class Arguments(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ById(Arguments):
    id: UUID
