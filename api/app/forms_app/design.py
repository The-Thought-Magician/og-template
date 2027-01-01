"""The design of a form app: its pages, questions and settings, as they are sent and as they are
stored.

A stored question keeps its columns: one for most kinds, one per row for a matrix, none for a
section. Its choices are not kept here: they are the options of its column, so a choice has one id,
and a rule names a choice by its words.
"""

from copy import deepcopy
from dataclasses import dataclass
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import (
    AfterValidator,
    BaseModel,
    ConfigDict,
    Field,
    StringConstraints,
    model_validator,
)

from app.auth import readable
from app.inputs import TITLE_LENGTH, Colour, Description, storable
from app.tables.kinds import CHOICES, NewChoice

PAGES = 30
QUESTIONS = 100
ROWS = 20
URL_LIMIT = 2000
YES_NO = [{"name": "Yes", "colour": "green"}, {"name": "No", "colour": "red"}]
KEYS_ONCE = "Use each key once: a page or a question has its own key."
TOO_MANY_QUESTIONS = f"A form asks at most {QUESTIONS} questions."
CHOICES_NEEDED = "A choice question needs at least one choice."
CHOICES_ONLY = "Only a choice, ranking or matrix question has choices."
ROWS_NEEDED = "A matrix needs at least one row."
ROWS_ONLY = "Only a matrix has rows."
SECTION_ASKS = "A section asks nothing, so it cannot be required."
HTTPS_ONLY = "Use a web address that starts with https:// and has a name."

Key = Annotated[str, StringConstraints(pattern=r"^[a-z0-9][a-z0-9-]{0,39}$")]
Label = Annotated[
    str,
    StringConstraints(strip_whitespace=True, min_length=1, max_length=TITLE_LENGTH),
    AfterValidator(readable),
]
Words = Annotated[
    str,
    StringConstraints(strip_whitespace=True, max_length=TITLE_LENGTH),
    AfterValidator(storable),
]
Address = Annotated[str, StringConstraints(max_length=URL_LIMIT)]

QuestionKind = Literal[
    "text",
    "long_text",
    "url",
    "email",
    "phone",
    "number",
    "checkbox",
    "date",
    "choice",
    "choices",
    "rating",
    "yes_no",
    "scale",
    "ranking",
    "matrix",
    "section",
    "file",
]
# The kind of column a question's answer is stored in, for each kind that has one.
COLUMN_KIND: dict[str, str] = {
    "yes_no": "choice",
    "scale": "number",
    "ranking": "choices",
    "matrix": "choice",
    "file": "file",
}
# The kinds whose column has choices, and the kinds that take a list of choices from the maker.
OPTION_KINDS = frozenset({"choice", "choices", "yes_no", "ranking", "matrix"})
MAKER_CHOICES = frozenset({"choice", "choices", "ranking", "matrix"})


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class MatrixRow(Strict):
    label: Label
    # The row's column, when it is a row that already has one.
    column: UUID | None = None


class Question(Strict):
    key: Key
    kind: QuestionKind
    label: Label
    help: Description = ""
    required: bool = False
    column: UUID | None = None
    choices: list[NewChoice] = Field(default_factory=list, max_length=CHOICES)
    rows: list[MatrixRow] = Field(default_factory=list, max_length=ROWS)

    @model_validator(mode="after")
    def parts_fit_kind(self) -> "Question":
        if self.kind in MAKER_CHOICES and not self.choices:
            raise ValueError(CHOICES_NEEDED)
        if self.kind not in MAKER_CHOICES and self.choices:
            raise ValueError(CHOICES_ONLY)
        if self.kind == "matrix" and not self.rows:
            raise ValueError(ROWS_NEEDED)
        if self.kind != "matrix" and self.rows:
            raise ValueError(ROWS_ONLY)
        if self.kind == "section" and self.required:
            raise ValueError(SECTION_ASKS)
        return self


class Page(Strict):
    key: Key
    title: Words = ""
    text: Description = ""
    questions: list[Question] = Field(default_factory=list, max_length=QUESTIONS)


class End(Strict):
    title: Words = "Thank you"
    text: Description = ""


class Design(Strict):
    pages: list[Page] = Field(min_length=1, max_length=PAGES)
    # Shown one question at a time, or one page at a time.
    step: Literal["question", "page"] = "question"
    colour: Colour = "blue"
    cover: Description = ""
    button: Label = "Send"
    end: End = Field(default_factory=End)
    # An https address to go to after the last answer; none when empty.
    go_to: Address | None = None

    @model_validator(mode="after")
    def shape(self) -> "Design":
        keys = [page.key for page in self.pages] + [
            question.key for page in self.pages for question in page.questions
        ]
        if len(set(keys)) != len(keys):
            raise ValueError(KEYS_ONCE)
        if len(keys) - len(self.pages) > QUESTIONS:
            raise ValueError(TOO_MANY_QUESTIONS)
        if self.go_to is not None and not https_address(self.go_to):
            raise ValueError(HTTPS_ONLY)
        return self


@dataclass(frozen=True)
class Placed:
    """Where a question's answer is stored: its column, or one column per matrix row."""

    column: UUID | None
    rows: list[UUID]


def https_address(text: str) -> bool:
    """An https address with a name, and no user or password in it."""
    parts = urlsplit(text)
    return parts.scheme == "https" and bool(parts.hostname) and "@" not in parts.netloc


def questions_of(stored: dict[str, Any]) -> list[dict[str, Any]]:
    """The stored questions in order, as stored."""
    return [question for page in stored.get("pages", []) for question in page["questions"]]


def columns_of_question(question: dict[str, Any]) -> list[str]:
    """The ids of the columns a stored question keeps its answer in, in order."""
    if question["kind"] == "matrix":
        return [row["column"] for row in question["rows"]]
    return [question["column"]] if question["column"] else []


def canonical(design: Design, placed: dict[str, Placed]) -> dict[str, Any]:
    """The design as it is stored: each question names its columns, and choices are not kept."""
    stored = design.model_dump(mode="json")
    for page in stored["pages"]:
        for question in page["questions"]:
            found = placed[question["key"]]
            question["choices"] = []
            question["column"] = None if found.column is None else str(found.column)
            question["rows"] = [
                {"label": row["label"], "column": str(column)}
                for row, column in zip(question["rows"], found.rows, strict=True)
            ]
    return stored


def shown(stored: dict[str, Any], choices: dict[str, list[dict[str, str]]]) -> dict[str, Any]:
    """The stored design with each question's choices, with their ids, from its column.

    Not checked again: a stored design is valid, and the choices live in the columns.
    """
    out = deepcopy(stored)
    for question in questions_of(out):
        if question["kind"] in OPTION_KINDS:
            first = columns_of_question(question)[0]
            question["choices"] = choices[first]
    return out
