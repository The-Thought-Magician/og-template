import re
from typing import Annotated

from pydantic import AfterValidator, BaseModel, StringConstraints
from pydantic import Field as Param

# The lookaheads hold the owner to 39 characters and keep "." and ".." out of the request path.
FULL_NAME = re.compile(
    r"(?=[A-Za-z0-9-]{1,39}/)[A-Za-z0-9]+(-[A-Za-z0-9]+)*/(?!\.\.?$)[A-Za-z0-9._-]{1,100}"
)


def check_full_name(value: str) -> str:
    if not FULL_NAME.fullmatch(value):
        raise ValueError("write the repository as owner/name")
    return value


type FullName = Annotated[str, AfterValidator(check_full_name)]


class Repository(BaseModel):
    repository: Annotated[
        str,
        StringConstraints(strip_whitespace=True),
        AfterValidator(check_full_name),
        Param(title="Repository", examples=["fastapi/fastapi"]),
    ]
