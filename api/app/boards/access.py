"""Finds a board or a book, or something on one, and checks the person's role.

Every route goes through here.

A change locks the board or book first and only then reads the role and the rows it works on, so
two parallel requests see each other's work. Locks are taken in the order team, board or book,
account.
"""

from typing import Any, overload
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy import Select, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models import (
    Board,
    BoardLabel,
    BoardList,
    Book,
    BookTable,
    Card,
    CardComment,
    CardLink,
    Checklist,
    ChecklistItem,
    MoneyBudget,
    MoneyCategory,
    MoneyEntry,
    MoneyLedger,
    MoneyRepeat,
    MoneySettlement,
    CrmBook,
    CrmTask,
    RowComment,
    TableColumn,
    TableForm,
    TableRow,
    TableView,
    TeamMember,
)
from app.teams import NOT_ALLOWED, RANK, ROLES, Role

CHANGED = "This changed while you worked. Try again."

# The joins that lead from each thing to its board or book, what a person calls it, and the
# board or book that holds it. The team of that board or book is what the person must be in.
PATHS: dict[
    type, tuple[str, type[Board] | type[Book] | type[MoneyLedger], tuple[tuple[type, Any], ...]]
] = {
    Board: ("board", Board, ()),
    BoardList: ("list", Board, ((Board, Board.id == BoardList.board_id),)),
    BoardLabel: ("label", Board, ((Board, Board.id == BoardLabel.board_id),)),
    Card: ("card", Board, ((Board, Board.id == Card.board_id),)),
    CardComment: (
        "comment",
        Board,
        ((Card, Card.id == CardComment.card_id), (Board, Board.id == Card.board_id)),
    ),
    CardLink: (
        "link",
        Board,
        ((Card, Card.id == CardLink.card_id), (Board, Board.id == Card.board_id)),
    ),
    Checklist: (
        "checklist",
        Board,
        ((Card, Card.id == Checklist.card_id), (Board, Board.id == Card.board_id)),
    ),
    ChecklistItem: (
        "item",
        Board,
        (
            (Checklist, Checklist.id == ChecklistItem.checklist_id),
            (Card, Card.id == Checklist.card_id),
            (Board, Board.id == Card.board_id),
        ),
    ),
    Book: ("book", Book, ()),
    BookTable: ("table", Book, ((Book, Book.id == BookTable.book_id),)),
    TableColumn: (
        "column",
        Book,
        (
            (BookTable, BookTable.id == TableColumn.table_id),
            (Book, Book.id == BookTable.book_id),
        ),
    ),
    TableRow: (
        "row",
        Book,
        ((BookTable, BookTable.id == TableRow.table_id), (Book, Book.id == BookTable.book_id)),
    ),
    TableView: (
        "view",
        Book,
        ((BookTable, BookTable.id == TableView.table_id), (Book, Book.id == BookTable.book_id)),
    ),
    TableForm: (
        "form",
        Book,
        ((BookTable, BookTable.id == TableForm.table_id), (Book, Book.id == BookTable.book_id)),
    ),
    CrmBook: ("crm", Book, ((Book, Book.id == CrmBook.book_id),)),
    CrmTask: (
        "crm task",
        Book,
        ((CrmBook, CrmBook.id == CrmTask.crm_id), (Book, Book.id == CrmBook.book_id)),
    ),
    RowComment: (
        "row comment",
        Book,
        (
            (TableRow, TableRow.id == RowComment.row_id),
            (BookTable, BookTable.id == TableRow.table_id),
            (Book, Book.id == BookTable.book_id),
        ),
    ),
    MoneyLedger: ("ledger", MoneyLedger, ()),
    MoneyCategory: (
        "category",
        MoneyLedger,
        ((MoneyLedger, MoneyLedger.id == MoneyCategory.ledger_id),),
    ),
    MoneyEntry: ("entry", MoneyLedger, ((MoneyLedger, MoneyLedger.id == MoneyEntry.ledger_id),)),
    MoneyBudget: (
        "budget",
        MoneyLedger,
        ((MoneyLedger, MoneyLedger.id == MoneyBudget.ledger_id),),
    ),
    MoneyRepeat: (
        "repeat",
        MoneyLedger,
        ((MoneyLedger, MoneyLedger.id == MoneyRepeat.ledger_id),),
    ),
    MoneySettlement: (
        "payment",
        MoneyLedger,
        ((MoneyLedger, MoneyLedger.id == MoneySettlement.ledger_id),),
    ),
}


@overload
async def find[
    Row: (Board, BoardList, BoardLabel, Card, CardComment, CardLink, Checklist, ChecklistItem)
](
    session: AsyncSession,
    model: type[Row],
    id: UUID,
    user_id: UUID,
    needed: Role,
    *,
    lock: bool = False,
    also: UUID | None = None,
) -> tuple[Row, Board, Role]: ...
@overload
async def find[
    Row: (
        Book,
        BookTable,
        TableColumn,
        TableForm,
        TableRow,
        TableView,
        RowComment,
        CrmBook,
        CrmTask,
    )
](
    session: AsyncSession,
    model: type[Row],
    id: UUID,
    user_id: UUID,
    needed: Role,
    *,
    lock: bool = False,
    also: UUID | None = None,
) -> tuple[Row, Book, Role]: ...
@overload
async def find[
    Row: (MoneyLedger, MoneyCategory, MoneyEntry, MoneyBudget, MoneyRepeat, MoneySettlement)
](
    session: AsyncSession,
    model: type[Row],
    id: UUID,
    user_id: UUID,
    needed: Role,
    *,
    lock: bool = False,
    also: UUID | None = None,
) -> tuple[Row, MoneyLedger, Role]: ...
async def find[
    Row: (
        Board,
        BoardList,
        BoardLabel,
        Card,
        CardComment,
        CardLink,
        Checklist,
        ChecklistItem,
        Book,
        BookTable,
        TableColumn,
        TableForm,
        TableRow,
        TableView,
        RowComment,
        MoneyLedger,
        MoneyCategory,
        MoneyEntry,
        MoneyBudget,
        MoneyRepeat,
        MoneySettlement,
        CrmBook,
        CrmTask,
    )
](
    session: AsyncSession,
    model: type[Row],
    id: UUID,
    user_id: UUID,
    needed: Role,
    *,
    lock: bool = False,
    also: UUID | None = None,
) -> tuple[Row, Board | Book | MoneyLedger, Role]:
    """The thing, its board or book, and the person's role in that team.

    With `lock`, the board or book, and `also` for a move to another board, stay locked until the
    transaction ends. Everything is read again after that.
    """
    name, box, joins = PATHS[model]
    missing = HTTPException(404, f"That {name} does not exist.")

    def theirs[*Columns](query: Select[*Columns]) -> Select[*Columns]:
        for table, on in joins:
            query = query.join(table, on)
        return query.join(TeamMember, TeamMember.team_id == box.team_id).where(
            model.id == id, TeamMember.user_id == user_id
        )

    locked: UUID | None = None
    if lock:
        # Membership is checked first, so an outsider cannot hold another team's board.
        locked = await session.scalar(theirs(select(box.id).select_from(model)))
        if locked is None:
            raise missing
        wanted = [locked] if also is None else [locked, also]
        await session.execute(
            select(box.id).where(box.id.in_(wanted)).order_by(box.id).with_for_update()
        )
    found = (
        await session.execute(
            theirs(select(model, box, TeamMember.role)).execution_options(populate_existing=True)
        )
    ).one_or_none()
    if found is None:
        raise missing
    row, holder, role = found
    # A card moved to another board while this request waited: that board is not locked.
    if locked is not None and holder.id != locked:
        raise HTTPException(409, CHANGED)
    assert role in ROLES
    if RANK[role] < RANK[needed]:
        raise HTTPException(403, NOT_ALLOWED)
    return row, holder, role
