"""The design of a form app: its pages, questions and settings, as they are sent and as they are
stored.

A stored question keeps its columns: one for most kinds, one per row for a matrix, none for a
section. Its choices are not kept here: they are the options of its column, so a choice has one id,
and a rule names a choice by its words.
"""

import re
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal, InvalidOperation
from typing import Annotated, Any, Literal
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import (
    AfterValidator,
    AwareDatetime,
    BaseModel,
    ConfigDict,
    Field,
    StrictBool,
    StrictInt,
    StringConstraints,
    model_validator,
)

from app.auth import readable
from app.inputs import TITLE_LENGTH, Colour, Description, storable
from app.tables.kinds import CHOICES, NewChoice

PAGES = 30
QUESTIONS = 100
ROWS = 20
RULES = 10
END = "end"
URL_LIMIT = 2000
YES_NO = [{"name": "Yes", "colour": "green"}, {"name": "No", "colour": "red"}]
KEYS_ONCE = "Use each key once: a page or a question has its own key."
END_KEY = 'A page cannot be called "end": that word sends a visitor to the end.'
RULE_KIND = "Only a question with one answer can have rules."
RULE_OP = "Pick a rule that fits this question: {kinds}."
RULE_VALUE = "Give a value that fits this question: {value}."
SHOW_EARLIER = "A question can only show when a question before it says so."
GOTO_LATER = 'Go to a later page, or to "end".'
CLOSES_AFTER = "Close after the time it opens."
EMAIL_QUESTION = "Ask for an email to let each email answer once."
CLOSED_TEXT = "This form is closed."
RIGHT_KIND = "Only a choice or yes/no question has a right answer."
QUIZ_ON = "Turn the quiz on to show the right answers."
TOO_MANY_QUESTIONS = f"A form asks at most {QUESTIONS} questions."
CHOICES_NEEDED = "A choice question needs at least one choice."
CHOICES_ONLY = "Only a choice, ranking or matrix question has choices."
ROWS_NEEDED = "A matrix needs at least one row."
ROWS_ONLY = "Only a matrix has rows."
SECTION_ASKS = "A section asks nothing, so it cannot be required."
HTTPS_ONLY = "Use a web address that starts with https:// and has a name."
SITE_ONLY = "Use a site as https://name, with no path, user or password."
EMBED_SITES = 20
# Letters, digits, dots and hyphens only: nothing a policy header could read as a second source.
SITE = re.compile(r"https://[A-Za-z0-9.-]+(:[0-9]{1,5})?/?")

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
Op = Literal["is", "is_not", "contains", "more", "less"]
Value = StrictBool | StrictInt | str
EQUALITY = frozenset({"is", "is_not"})
NUMERIC = frozenset({"is", "is_not", "more", "less"})
TEXT = frozenset({"is", "is_not", "contains"})
NUMBER_KINDS = frozenset({"number", "scale", "rating"})
TEXT_KINDS = frozenset({"text", "long_text", "url", "email", "phone"})
# The operators each kind of question answers to in a rule. Only these kinds can be rule sources.
RULE_OPS: dict[str, frozenset[str]] = {
    "checkbox": frozenset({"is"}),
    "choice": EQUALITY,
    "yes_no": EQUALITY,
    "choices": frozenset({"contains"}),
    **dict.fromkeys(NUMBER_KINDS, NUMERIC),
    **dict.fromkeys(TEXT_KINDS, TEXT),
}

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
# The kinds a rule or a right answer names a choice of. Their choices are ids once saved.
CHOICE_SOURCES = frozenset({"choice", "yes_no", "choices"})


class Strict(BaseModel):
    model_config = ConfigDict(extra="forbid")


class ShowWhen(Strict):
    """Shows a question only when an earlier question's answer fits this rule."""

    question: Key
    op: Op
    value: Value


class Logic(Strict):
    """After a question, when its answer fits this rule, go to a later page, or to the end."""

    op: Op
    value: Value
    goto: Key


class MatrixRow(Strict):
    label: Label
    # The row's column, when it is a row that already has one.
    column: UUID | None = None


class FormQuestion(Strict):
    key: Key
    kind: QuestionKind
    label: Label
    help: Description = ""
    required: bool = False
    column: UUID | None = None
    choices: list[NewChoice] = Field(default_factory=list, max_length=CHOICES)
    rows: list[MatrixRow] = Field(default_factory=list, max_length=ROWS)
    show_when: ShowWhen | None = None
    logic: list[Logic] = Field(default_factory=list, max_length=RULES)
    # The right choice, in a quiz: a choice name, as the choices of the question are named.
    correct: str | None = None

    @model_validator(mode="after")
    def parts_fit_kind(self) -> "FormQuestion":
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
        if self.correct is not None and self.kind not in ("choice", "yes_no"):
            raise ValueError(RIGHT_KIND)
        return self


def numeric(value: object) -> bool:
    """A number, as a number or as text. A true or false is not one."""
    if isinstance(value, bool):
        return False
    if isinstance(value, int):
        return True
    try:
        return Decimal(str(value)).is_finite()
    except InvalidOperation:
        return False


def rule_problem(kind: str, op: str, value: object) -> str | None:
    """Why a rule on a question of this kind cannot hold, or None when it can. A choice is named by
    its word here; which choice it is, is worked out when the design is saved."""
    allowed = RULE_OPS.get(kind)
    if allowed is None:
        return RULE_KIND
    if op not in allowed:
        return RULE_OP.format(kinds=", ".join(sorted(allowed)))
    if kind == "checkbox":
        fits = isinstance(value, bool)
    elif kind in ("choice", "yes_no", "choices"):
        fits = isinstance(value, str)
    elif kind in NUMBER_KINDS:
        fits = numeric(value)
    else:
        fits = isinstance(value, str)
    return None if fits else RULE_VALUE.format(value=value)


class Page(Strict):
    key: Key
    title: Words = ""
    text: Description = ""
    questions: list[FormQuestion] = Field(default_factory=list, max_length=QUESTIONS)


class End(Strict):
    title: Words = "Thank you"
    text: Description = ""


class FormDesign(Strict):
    pages: list[Page] = Field(min_length=1, max_length=PAGES)
    # Shown one question at a time, or one page at a time.
    step: Literal["question", "page"] = "question"
    colour: Colour = "blue"
    cover: Description = ""
    button: Label = "Send"
    end: End = Field(default_factory=End)
    # An https address to go to after the last answer; none when empty.
    go_to: Address | None = None
    opens_at: AwareDatetime | None = None
    closes_at: AwareDatetime | None = None
    # Answers in all, from the whole form; none for no limit.
    most_answers: int | None = Field(default=None, ge=1, le=1_000_000)
    # Each email answers once, after it confirms its address with a link. Needs an email question.
    one_answer_an_email: bool = False
    # What a visitor reads when the form is not open: before it opens, or once it is closed.
    closed_text: Description = CLOSED_TEXT
    # A quiz scores each right answer. quiz_answers shows the right answers at the end too.
    quiz: bool = False
    quiz_answers: bool = False
    # The https sites that may show the form in a frame. None listed: the form cannot be framed.
    embed_sites: list[Address] = Field(default_factory=list, max_length=EMBED_SITES)

    @model_validator(mode="after")
    def shape(self) -> "FormDesign":
        keys = [page.key for page in self.pages] + [
            question.key for page in self.pages for question in page.questions
        ]
        if len(set(keys)) != len(keys):
            raise ValueError(KEYS_ONCE)
        if len(keys) - len(self.pages) > QUESTIONS:
            raise ValueError(TOO_MANY_QUESTIONS)
        if self.go_to is not None and not https_address(self.go_to):
            raise ValueError(HTTPS_ONLY)
        if any(page.key == END for page in self.pages):
            raise ValueError(END_KEY)
        if self.opens_at and self.closes_at and self.closes_at <= self.opens_at:
            raise ValueError(CLOSES_AFTER)
        if self.quiz_answers and not self.quiz:
            raise ValueError(QUIZ_ON)
        if any(not https_site(site) for site in self.embed_sites):
            raise ValueError(SITE_ONLY)
        if self.one_answer_an_email and not any(
            question.kind == "email" for page in self.pages for question in page.questions
        ):
            raise ValueError(EMAIL_QUESTION)
        self.check_rules()
        return self

    def check_rules(self) -> None:
        """A show rule names an earlier question; a logic rule is on a question with one answer and
        goes forward. Values must fit the question they are on."""
        page_of = {page.key: index for index, page in enumerate(self.pages)}
        earlier: dict[str, FormQuestion] = {}
        for index, page in enumerate(self.pages):
            for question in page.questions:
                if question.show_when is not None:
                    source = earlier.get(question.show_when.question)
                    if source is None:
                        raise ValueError(SHOW_EARLIER)
                    problem = rule_problem(
                        source.kind, question.show_when.op, question.show_when.value
                    )
                    if problem is not None:
                        raise ValueError(problem)
                for rule in question.logic:
                    problem = rule_problem(question.kind, rule.op, rule.value)
                    if problem is not None:
                        raise ValueError(problem)
                    if rule.goto != END and page_of.get(rule.goto, -1) <= index:
                        raise ValueError(GOTO_LATER)
                earlier[question.key] = question


@dataclass(frozen=True)
class Placed:
    """Where a question's answer is stored: its column, or one column per matrix row."""

    column: UUID | None
    rows: list[UUID]


def moment(text: str | None) -> datetime | None:
    """A stored moment, or None when none is set."""
    return None if text is None else datetime.fromisoformat(text)


def https_site(text: str) -> bool:
    """A site as https://name or https://name:port, with a slash or nothing after it."""
    return SITE.fullmatch(text) is not None


def frame_ancestors(sites: list[str]) -> str:
    """The frame-ancestors policy of a form: the listed sites, or none at all."""
    if not sites:
        return "frame-ancestors 'none'"
    return "frame-ancestors " + " ".join(f"https://{urlsplit(site).netloc}" for site in sites)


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


def canonical(design: FormDesign, placed: dict[str, Placed]) -> dict[str, Any]:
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


def unbound(design: FormDesign) -> FormDesign:
    """The design with every id taken out: a draft names no column and no choice id."""
    pages = [
        page.model_copy(
            update={
                "questions": [
                    question.model_copy(
                        update={
                            "column": None,
                            "choices": [
                                choice.model_copy(update={"id": None})
                                for choice in question.choices
                            ],
                            "rows": [
                                row.model_copy(update={"column": None}) for row in question.rows
                            ],
                        }
                    )
                    for question in page.questions
                ]
            }
        )
        for page in design.pages
    ]
    return design.model_copy(update={"pages": pages})


def for_visitors(stored: dict[str, Any]) -> dict[str, Any]:
    """The design as a visitor sees it: the right answers are kept back until the end."""
    out = deepcopy(stored)
    for question in questions_of(out):
        question.pop("correct", None)
    return out


def word_of(choices: dict[str, list[dict[str, str]]], column: str, choice_id: str) -> str:
    """The present name of a choice of a column. An id that is not there is shown as it is."""
    names = {choice["id"]: choice["name"] for choice in choices[column]}
    return names.get(choice_id, choice_id)


def shown(stored: dict[str, Any], choices: dict[str, list[dict[str, str]]]) -> dict[str, Any]:
    """The stored design with each question's choices, with their ids, from its column. A rule or a
    right answer names its choice by id when stored; here it is shown by its present name.

    Not checked again: a stored design is valid, and the choices live in the columns.
    """
    out = deepcopy(stored)
    by_key = {question["key"]: question for question in questions_of(out)}
    for question in by_key.values():
        if question["kind"] in OPTION_KINDS:
            first = columns_of_question(question)[0]
            question["choices"] = choices[first]
        if question["kind"] in CHOICE_SOURCES:
            own = columns_of_question(question)[0]
            for rule in question["logic"]:
                rule["value"] = word_of(choices, own, rule["value"])
            if question["correct"] is not None:
                question["correct"] = word_of(choices, own, question["correct"])
        if question["show_when"] is not None:
            source = by_key[question["show_when"]["question"]]
            if source["kind"] in CHOICE_SOURCES:
                column = columns_of_question(source)[0]
                rule = question["show_when"]
                rule["value"] = word_of(choices, column, rule["value"])
    return out
