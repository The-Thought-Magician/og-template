"""Which questions a visitor reaches, from the answers they gave.

The walk goes through the questions in order. A question whose show rule does not hold is skipped,
and its answer is dropped: a rule on a question that is not reached does not hold either. After a
question, the first of its logic rules that holds sends the walk to a later page, or to the end.
Rules only go forward, so the walk always ends.
"""

from decimal import Decimal, InvalidOperation
from typing import Any

from app.forms_app.design import END, NUMBER_KINDS, columns_of_question

# An answer as a rule sees it: a checkbox as yes or no, a number as a number, a choice as its id.
Answer = bool | Decimal | str | list[str] | None


def normal(kind: str, raw: object, ids: set[str]) -> Answer:
    """The answer as a rule sees it. A value that does not fit its kind is no answer at all. `ids`
    are the choices of the question's column."""
    if kind == "checkbox":
        return raw is True
    if raw is None:
        return None
    if kind in ("choice", "yes_no"):
        return str(raw) if str(raw) in ids else None
    if kind == "choices":
        if not isinstance(raw, list):
            return []
        return [str(item) for item in raw if str(item) in ids]
    if kind in NUMBER_KINDS:
        try:
            return Decimal(str(raw))
        except InvalidOperation:
            return None
    return str(raw)


def holds(kind: str, op: str, rule: object, answer: Answer) -> bool:
    """Whether an answer fits a rule. A rule's value is checked when the design is saved."""
    if op == "is_not":
        return not holds(kind, "is", rule, answer)
    if op == "is":
        if kind == "checkbox":
            return answer is rule
        if answer is None:
            return False
        if isinstance(answer, Decimal):
            return answer == Decimal(str(rule))
        return str(answer).casefold() == str(rule).casefold()
    if answer is None:
        return False
    if op == "contains":
        if isinstance(answer, list):
            return any(name.casefold() == str(rule).casefold() for name in answer)
        return str(rule).casefold() in str(answer).casefold()
    if not isinstance(answer, Decimal):
        return False
    bound = Decimal(str(rule))
    return answer > bound if op == "more" else answer < bound


def reached_keys(
    stored: dict[str, Any], cells: dict[str, object], choices: dict[str, set[str]]
) -> set[str]:
    """The keys of the questions a visitor reaches. `choices` holds each column's choice ids."""
    pages = stored["pages"]
    page_of = {page["key"]: index for index, page in enumerate(pages)}
    flat = [(index, question) for index, page in enumerate(pages) for question in page["questions"]]
    answers: dict[str, tuple[str, Answer]] = {}
    reached: set[str] = set()
    position = 0
    while position < len(flat):
        page_index, question = flat[position]
        rule = question["show_when"]
        if rule is not None:
            source = answers.get(rule["question"])
            if source is None or not holds(source[0], rule["op"], rule["value"], source[1]):
                position += 1
                continue
        reached.add(question["key"])
        answer: Answer = None
        column_ids = columns_of_question(question)
        if column_ids:
            answer = normal(question["kind"], cells.get(column_ids[0]), choices[column_ids[0]])
            answers[question["key"]] = (question["kind"], answer)
        target = next(
            (
                logic["goto"]
                for logic in question["logic"]
                if holds(question["kind"], logic["op"], logic["value"], answer)
            ),
            None,
        )
        if target == END:
            break
        if target is None:
            position += 1
            continue
        target_page = page_of[target]
        position = next(
            (index for index, (page, _) in enumerate(flat) if page >= target_page), len(flat)
        )
    return reached
