from datetime import date, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import (
    DDL,
    BigInteger,
    CheckConstraint,
    Computed,
    DateTime,
    Double,
    ForeignKey,
    Identity,
    Index,
    LargeBinary,
    String,
    Text,
    UniqueConstraint,
    event,
    false,
    func,
    text,
    true,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB, TSVECTOR
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column


class Base(DeclarativeBase):
    type_annotation_map = {
        datetime: DateTime(timezone=True),
        dict[str, Any]: JSONB,
        list[dict[str, Any]]: JSONB,
        list[Any]: JSONB,
        list[str]: JSONB,
    }


class User(Base):
    __tablename__ = "users"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    email: Mapped[str] = mapped_column(unique=True)
    name: Mapped[str | None]
    password_hash: Mapped[str | None]
    email_confirmed_at: Mapped[datetime | None]
    plan: Mapped[str] = mapped_column(default="free", server_default="free")
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Team(Base):
    __tablename__ = "teams"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    name: Mapped[str]
    # Only when an owner turns it on may the AI read up to 200 matching rows of a book to answer.
    ai_reads_rows: Mapped[bool] = mapped_column(default=False, server_default=false())
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class TeamMember(Base):
    __tablename__ = "team_members"

    team_id: Mapped[UUID] = mapped_column(
        ForeignKey("teams.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    role: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class TeamInvite(Base):
    __tablename__ = "team_invites"
    __table_args__ = (UniqueConstraint("team_id", "email"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    team_id: Mapped[UUID] = mapped_column(ForeignKey("teams.id", ondelete="CASCADE"))
    email: Mapped[str]
    role: Mapped[str]
    token_hash: Mapped[str] = mapped_column(unique=True)
    expires_at: Mapped[datetime]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class InviteEmail(Base):
    """One invite email a person has sent, kept for a day to limit how many they send."""

    __tablename__ = "invite_emails"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


def trigram_index(column: str) -> Index:
    """Makes a search for any part of the text use an index."""
    return Index(
        f"ix_cards_{column}_trgm",
        column,
        postgresql_using="gin",
        postgresql_ops={column: "public.gin_trgm_ops"},
    )


# The indexes above need it. The migration makes it too; this is for tables made from the models.
event.listen(
    Base.metadata,
    "before_create",
    DDL("CREATE EXTENSION IF NOT EXISTS pg_trgm SCHEMA public"),
)


class Board(Base):
    __tablename__ = "boards"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    team_id: Mapped[UUID] = mapped_column(ForeignKey("teams.id", ondelete="CASCADE"), index=True)
    title: Mapped[str]
    colour: Mapped[str]
    archived_at: Mapped[datetime | None]
    is_template: Mapped[bool] = mapped_column(default=False, server_default=false())
    share_hash: Mapped[str | None] = mapped_column(unique=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class BoardList(Base):
    __tablename__ = "board_lists"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    board_id: Mapped[UUID] = mapped_column(ForeignKey("boards.id", ondelete="CASCADE"), index=True)
    title: Mapped[str]
    position: Mapped[int]
    archived_at: Mapped[datetime | None]


class Card(Base):
    __tablename__ = "cards"
    __table_args__ = (trigram_index("title"), trigram_index("description"))

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    board_id: Mapped[UUID] = mapped_column(ForeignKey("boards.id", ondelete="CASCADE"), index=True)
    list_id: Mapped[UUID] = mapped_column(
        ForeignKey("board_lists.id", ondelete="CASCADE"), index=True
    )
    title: Mapped[str]
    description: Mapped[str] = mapped_column(default="", server_default="")
    due_at: Mapped[datetime | None]
    due_done: Mapped[bool] = mapped_column(default=False, server_default=false())
    position: Mapped[int]
    archived_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


class BoardLabel(Base):
    __tablename__ = "board_labels"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    board_id: Mapped[UUID] = mapped_column(ForeignKey("boards.id", ondelete="CASCADE"), index=True)
    name: Mapped[str]
    colour: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class CardLabel(Base):
    __tablename__ = "card_labels"

    card_id: Mapped[UUID] = mapped_column(
        ForeignKey("cards.id", ondelete="CASCADE"), primary_key=True
    )
    label_id: Mapped[UUID] = mapped_column(
        ForeignKey("board_labels.id", ondelete="CASCADE"), primary_key=True, index=True
    )


class CardPerson(Base):
    __tablename__ = "card_people"

    card_id: Mapped[UUID] = mapped_column(
        ForeignKey("cards.id", ondelete="CASCADE"), primary_key=True
    )
    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True, index=True
    )


class Checklist(Base):
    __tablename__ = "checklists"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    card_id: Mapped[UUID] = mapped_column(ForeignKey("cards.id", ondelete="CASCADE"), index=True)
    title: Mapped[str]
    position: Mapped[int]


class ChecklistItem(Base):
    __tablename__ = "checklist_items"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    checklist_id: Mapped[UUID] = mapped_column(
        ForeignKey("checklists.id", ondelete="CASCADE"), index=True
    )
    text: Mapped[str]
    done: Mapped[bool] = mapped_column(default=False, server_default=false())
    position: Mapped[int]


class CardComment(Base):
    __tablename__ = "card_comments"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    card_id: Mapped[UUID] = mapped_column(ForeignKey("cards.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    text: Mapped[str]
    # The name of someone imported with no account here.
    writer: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class CardLink(Base):
    __tablename__ = "card_links"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    card_id: Mapped[UUID] = mapped_column(ForeignKey("cards.id", ondelete="CASCADE"), index=True)
    name: Mapped[str]
    url: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class BoardRule(Base):
    """A rule: when something happens to a card, do one thing to it."""

    __tablename__ = "board_rules"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    board_id: Mapped[UUID] = mapped_column(ForeignKey("boards.id", ondelete="CASCADE"), index=True)
    trigger: Mapped[str]
    list_id: Mapped[UUID | None] = mapped_column(ForeignKey("board_lists.id", ondelete="CASCADE"))
    label_id: Mapped[UUID | None] = mapped_column(ForeignKey("board_labels.id", ondelete="CASCADE"))
    action: Mapped[str]
    to_list_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("board_lists.id", ondelete="CASCADE")
    )
    with_label_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("board_labels.id", ondelete="CASCADE")
    )
    user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), index=True
    )
    days: Mapped[int | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class CardFile(Base):
    __tablename__ = "card_files"

    card_id: Mapped[UUID] = mapped_column(
        ForeignKey("cards.id", ondelete="CASCADE"), primary_key=True
    )
    file_id: Mapped[UUID] = mapped_column(
        ForeignKey("files.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class BoardActivity(Base):
    """What happened to a card: a kind, ids and a short name, never long text."""

    __tablename__ = "board_activity"
    __table_args__ = (Index("ix_board_activity_board_id_id", "board_id", "id"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    board_id: Mapped[UUID] = mapped_column(ForeignKey("boards.id", ondelete="CASCADE"))
    card_id: Mapped[UUID] = mapped_column(ForeignKey("cards.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    kind: Mapped[str]
    # The person it was about, such as the one assigned.
    person_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    name: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Book(Base):
    __tablename__ = "books"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    team_id: Mapped[UUID] = mapped_column(ForeignKey("teams.id", ondelete="CASCADE"), index=True)
    title: Mapped[str]
    colour: Mapped[str]
    archived_at: Mapped[datetime | None]
    # A template is left out of the book list and the free limit; a copy of it is a new book.
    is_template: Mapped[bool] = mapped_column(default=False, server_default=false())
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class BookTable(Base):
    __tablename__ = "book_tables"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    book_id: Mapped[UUID] = mapped_column(ForeignKey("books.id", ondelete="CASCADE"), index=True)
    title: Mapped[str]
    position: Mapped[int]


class TableColumn(Base):
    __tablename__ = "table_columns"
    # Titles are unique in a table whatever their case. The routes check first, under the lock.
    __table_args__ = (
        Index("ux_table_columns_title", "table_id", text("lower(title)"), unique=True),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    table_id: Mapped[UUID] = mapped_column(
        ForeignKey("book_tables.id", ondelete="CASCADE"), index=True
    )
    title: Mapped[str]
    kind: Mapped[str]
    options: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    position: Mapped[int]


class TableRow(Base):
    __tablename__ = "table_rows"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    table_id: Mapped[UUID] = mapped_column(
        ForeignKey("book_tables.id", ondelete="CASCADE"), index=True
    )
    # Keys are column ids. An empty cell has no key.
    cells: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    position: Mapped[int]
    # Made by the describe route as an example. "Remove the samples" removes only these.
    sample: Mapped[bool] = mapped_column(default=False, server_default=false())
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())
    created_by: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )


class BookAction(Base):
    """An AI change to a book, kept so that the last one can be undone. `made` holds the ids of
    what it made, and the counts of the whole book after it. A removal waits in `plan` with the
    state "waiting" until its second call."""

    __tablename__ = "book_actions"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    book_id: Mapped[UUID] = mapped_column(ForeignKey("books.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    what: Mapped[str]
    # "done", "waiting" (a removal to confirm) or "undone".
    state: Mapped[str]
    made: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    plan: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class BookAsk(Base):
    """A question asked of a book, and the sentence it was answered with. Kept for the person who
    asked only, and only the last five of them. `plan` is the query the model gave: {} when the
    book could not answer."""

    __tablename__ = "book_asks"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    book_id: Mapped[UUID] = mapped_column(ForeignKey("books.id", ondelete="CASCADE"), index=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    question: Mapped[str]
    sentence: Mapped[str]
    plan: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class RowLink(Base):
    """A link between two rows, held once: by the side with the smaller column id."""

    __tablename__ = "row_links"
    __table_args__ = (
        Index("ix_row_links_row_id", "row_id"),
        Index("ix_row_links_target", "target_id", "column_id"),
    )

    column_id: Mapped[UUID] = mapped_column(
        ForeignKey("table_columns.id", ondelete="CASCADE"), primary_key=True
    )
    row_id: Mapped[UUID] = mapped_column(
        ForeignKey("table_rows.id", ondelete="CASCADE"), primary_key=True
    )
    target_id: Mapped[UUID] = mapped_column(
        ForeignKey("table_rows.id", ondelete="CASCADE"), primary_key=True
    )
    position: Mapped[int]


class RowFile(Base):
    __tablename__ = "row_files"

    column_id: Mapped[UUID] = mapped_column(
        ForeignKey("table_columns.id", ondelete="CASCADE"), primary_key=True
    )
    row_id: Mapped[UUID] = mapped_column(
        ForeignKey("table_rows.id", ondelete="CASCADE"), primary_key=True, index=True
    )
    file_id: Mapped[UUID] = mapped_column(
        ForeignKey("files.id", ondelete="CASCADE"), primary_key=True, index=True
    )


class TableView(Base):
    """A saved way to look at a table. Its kind does not change."""

    __tablename__ = "table_views"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    table_id: Mapped[UUID] = mapped_column(
        ForeignKey("book_tables.id", ondelete="CASCADE"), index=True
    )
    title: Mapped[str]
    kind: Mapped[str]
    options: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    position: Mapped[int]


class ViewLink(Base):
    """The public link of a view: the hash of its token, and the columns it shows."""

    __tablename__ = "view_links"

    view_id: Mapped[UUID] = mapped_column(
        ForeignKey("table_views.id", ondelete="CASCADE"), primary_key=True
    )
    token_hash: Mapped[str] = mapped_column(unique=True)
    columns: Mapped[list[str]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class TableForm(Base):
    """A form that adds rows to a table. Its public link is kept as the hash of its token."""

    __tablename__ = "table_forms"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    table_id: Mapped[UUID] = mapped_column(
        ForeignKey("book_tables.id", ondelete="CASCADE"), index=True
    )
    title: Mapped[str]
    about: Mapped[str]
    # Each field: {column, label, help, required}. Keys are column ids.
    fields: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    thanks: Mapped[str]
    token_hash: Mapped[str | None] = mapped_column(unique=True)
    open: Mapped[bool]
    # Answers a day to the whole form, unless an owner changes it.
    daily_limit: Mapped[int] = mapped_column(default=200, server_default=text("200"))
    # A form app's pages, questions and settings (see app/forms_app). Empty for a plain form.
    design: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class FormSend(Base):
    """How many answers one address sent to a form on one day. The address is a keyed hash."""

    __tablename__ = "form_sends"

    form_id: Mapped[UUID] = mapped_column(
        ForeignKey("table_forms.id", ondelete="CASCADE"), primary_key=True
    )
    day: Mapped[date] = mapped_column(primary_key=True)
    address_hash: Mapped[str] = mapped_column(primary_key=True)
    count: Mapped[int]


class FormCount(Base):
    """How many times a day a form was started, left at a question, finished or answered. No
    visitor is kept, only counts. `question` is "" unless the event is a leaving at a question."""

    __tablename__ = "form_counts"

    form_id: Mapped[UUID] = mapped_column(
        ForeignKey("table_forms.id", ondelete="CASCADE"), primary_key=True
    )
    day: Mapped[date] = mapped_column(primary_key=True)
    event: Mapped[str] = mapped_column(primary_key=True)
    question: Mapped[str] = mapped_column(primary_key=True, server_default=text("''"))
    count: Mapped[int]


class FormAnswerEmail(Base):
    """An email that has answered a form whose answers are one an email. Kept as a keyed hash."""

    __tablename__ = "form_answer_emails"

    form_id: Mapped[UUID] = mapped_column(
        ForeignKey("table_forms.id", ondelete="CASCADE"), primary_key=True
    )
    address_hash: Mapped[str] = mapped_column(primary_key=True)


class FormPending(Base):
    """An answer waiting for its email to be confirmed by the link in it, for a day at most."""

    __tablename__ = "form_pending"

    token_hash: Mapped[str] = mapped_column(primary_key=True)
    form_id: Mapped[UUID] = mapped_column(
        ForeignKey("table_forms.id", ondelete="CASCADE"), index=True
    )
    address_hash: Mapped[str]
    cells: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    expires_at: Mapped[datetime]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class RowChange(Base):
    """What one change to a row set: each changed cell as [old, new, kind]."""

    __tablename__ = "row_changes"
    __table_args__ = (Index("ix_row_changes_row_id", "row_id", "created_at"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    row_id: Mapped[UUID] = mapped_column(ForeignKey("table_rows.id", ondelete="CASCADE"))
    user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    cells: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class RowComment(Base):
    __tablename__ = "row_comments"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    row_id: Mapped[UUID] = mapped_column(
        ForeignKey("table_rows.id", ondelete="CASCADE"), index=True
    )
    user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    text: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Subscription(Base):
    __tablename__ = "subscriptions"
    __table_args__ = (
        UniqueConstraint("provider", "external_id"),
        Index(
            "ix_subscriptions_one_live_per_user",
            "user_id",
            unique=True,
            postgresql_where=text("status IN ('open', 'active')"),
        ),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    provider: Mapped[str]
    external_id: Mapped[str]
    status: Mapped[str]
    ends_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Payment(Base):
    """A one-time payment. Amounts are in the smallest unit of the currency."""

    __tablename__ = "payments"
    __table_args__ = (UniqueConstraint("provider", "external_id"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    provider: Mapped[str]
    external_id: Mapped[str]
    amount: Mapped[int] = mapped_column(BigInteger)
    currency: Mapped[str]
    status: Mapped[str]
    refunded_amount: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")


class LoginSession(Base):
    __tablename__ = "sessions"

    token_hash: Mapped[str] = mapped_column(primary_key=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    expires_at: Mapped[datetime]


class EmailLink(Base):
    __tablename__ = "email_links"

    token_hash: Mapped[str] = mapped_column(primary_key=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    purpose: Mapped[str]
    expires_at: Mapped[datetime]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class LoginFailure(Base):
    __tablename__ = "login_failures"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    email: Mapped[str] = mapped_column(index=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class UptimeCheck(Base):
    """An address that our own checker watches."""

    __tablename__ = "uptime_checks"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    url: Mapped[str]
    name: Mapped[str]
    # None until the first look.
    up: Mapped[bool | None]


class AlertSent(Base):
    """When each alert key was last sent, so all processes send it once an hour."""

    __tablename__ = "alerts_sent"

    key: Mapped[str] = mapped_column(primary_key=True)
    sent_at: Mapped[datetime] = mapped_column(server_default=func.now())


class ProviderIdentity(Base):
    __tablename__ = "identities"

    provider: Mapped[str] = mapped_column(primary_key=True)
    subject: Mapped[str] = mapped_column(primary_key=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)


class Usage(Base):
    __tablename__ = "usage"

    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    day: Mapped[date] = mapped_column(primary_key=True)
    used: Mapped[int]


class Insight(Base):
    __tablename__ = "insights"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    source: Mapped[str]
    snapshot: Mapped[dict[str, Any]]
    report: Mapped[dict[str, Any]]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Message(Base):
    __tablename__ = "messages"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    position: Mapped[int] = mapped_column(BigInteger, Identity(), unique=True)
    insight_id: Mapped[UUID] = mapped_column(
        ForeignKey("insights.id", ondelete="CASCADE"), index=True
    )
    role: Mapped[str]
    content: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class MailMessage(Base):
    """One received mail. With forwarded_at and next_attempt_at both empty, it is only kept."""

    __tablename__ = "mail_messages"
    __table_args__ = (UniqueConstraint("source", "source_id"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    source: Mapped[str]
    source_id: Mapped[str]
    recipients: Mapped[list[str]] = mapped_column(ARRAY(String))
    sender: Mapped[str]
    subject: Mapped[str]
    raw: Mapped[bytes] = mapped_column(LargeBinary)
    received_at: Mapped[datetime] = mapped_column(server_default=func.now())
    forwarded_at: Mapped[datetime | None]
    attempts: Mapped[int] = mapped_column(default=0, server_default="0")
    next_attempt_at: Mapped[datetime | None] = mapped_column(server_default=func.now(), index=True)


class AssistantState(Base):
    """One row for the owner: the stop switch, the Telegram link and where polling is."""

    __tablename__ = "assistant_state"

    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    stopped: Mapped[bool] = mapped_column(default=False, server_default=text("false"))
    telegram_id: Mapped[int | None] = mapped_column(BigInteger)
    telegram_offset: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    link_hash: Mapped[str | None]
    link_expires_at: Mapped[datetime | None]
    # Telegram gets what happened from here on, not the backlog.
    linked_at: Mapped[datetime | None]
    budget_warned_on: Mapped[date | None]


class AssistantConversation(Base):
    """`system` is fixed when the conversation starts, so later turns replay the same bytes.
    `tainted` means text written by someone else has reached it.
    `built_with` marks the model and tools it was started with: its thinking blocks hold only for
    those. `after_update` means it replaced a chat started with others, which the owner is told."""

    __tablename__ = "assistant_conversations"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    position: Mapped[int] = mapped_column(BigInteger, Identity(), unique=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    scheduled: Mapped[bool] = mapped_column(default=False)
    system: Mapped[str]
    tainted: Mapped[bool] = mapped_column(default=False)
    built_with: Mapped[str] = mapped_column(default="", server_default="")
    after_update: Mapped[bool] = mapped_column(default=False, server_default=text("false"))


class AssistantMessage(Base):
    __tablename__ = "assistant_messages"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    position: Mapped[int] = mapped_column(BigInteger, Identity(), unique=True)
    conversation_id: Mapped[UUID] = mapped_column(
        ForeignKey("assistant_conversations.id", ondelete="CASCADE"), index=True
    )
    role: Mapped[str]
    content: Mapped[list[Any]] = mapped_column(JSONB)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class AssistantAction(Base):
    """Every tool call. One that waits for the owner is the approval."""

    __tablename__ = "assistant_actions"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    position: Mapped[int] = mapped_column(BigInteger, Identity(), unique=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    conversation_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("assistant_conversations.id", ondelete="CASCADE"), index=True
    )
    tool: Mapped[str]
    arguments: Mapped[dict[str, Any]]
    preview: Mapped[str]
    status: Mapped[str] = mapped_column(index=True)
    result: Mapped[str] = mapped_column(default="")
    undo: Mapped[dict[str, Any] | None]
    asked: Mapped[bool] = mapped_column(default=False)
    reported: Mapped[bool] = mapped_column(default=False)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    started_at: Mapped[datetime | None]
    expires_at: Mapped[datetime | None]


class AiRequests(Base):
    """AI requests made on one day, by a team, or by one person outside any team."""

    __tablename__ = "ai_requests"
    __table_args__ = (
        CheckConstraint("(team_id IS NULL) <> (user_id IS NULL)", name="one_scope"),
        Index(
            "ix_ai_requests_team_day",
            "team_id",
            "day",
            unique=True,
            postgresql_where=text("team_id IS NOT NULL"),
        ),
        Index(
            "ix_ai_requests_user_day",
            "user_id",
            "day",
            unique=True,
            postgresql_where=text("team_id IS NULL"),
        ),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    team_id: Mapped[UUID | None] = mapped_column(ForeignKey("teams.id", ondelete="CASCADE"))
    user_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"))
    day: Mapped[date]
    used: Mapped[int]


class AiLimits(Base):
    """What one person set for their own AI use. Null means the default: no request cap, and the
    assistant's start value for dollars. Dollars are in billionths of a US dollar."""

    __tablename__ = "ai_limits"

    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    requests_a_day: Mapped[int | None]
    dollars_a_day: Mapped[int | None] = mapped_column(BigInteger)


class AiPersonRequests(Base):
    """One person's AI requests on one day, in a team or outside one. Their own cap reads it."""

    __tablename__ = "ai_person_requests"

    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    day: Mapped[date] = mapped_column(primary_key=True)
    used: Mapped[int]


class AssistantGrant(Base):
    """A person's Google grant for the assistant, one for mail and one for calendar. The refresh
    token is sealed. `gone` means Google no longer accepts it, so the person must connect again."""

    __tablename__ = "assistant_grants"

    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    service: Mapped[str] = mapped_column(primary_key=True)
    sealed: Mapped[str]
    gone: Mapped[bool] = mapped_column(default=False, server_default=text("false"))


class AssistantSpend(Base):
    """One day's spending in billionths of a US dollar, open reservations included."""

    __tablename__ = "assistant_spend"

    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    day: Mapped[date] = mapped_column(primary_key=True)
    spent: Mapped[int] = mapped_column(BigInteger)


class AssistantEvent(Base):
    __tablename__ = "assistant_events"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    title: Mapped[str]
    starts_at: Mapped[datetime]
    ends_at: Mapped[datetime | None]
    details: Mapped[str] = mapped_column(default="")
    tainted: Mapped[bool] = mapped_column(default=False)


class AssistantReminder(Base):
    """A reminder, or with `ask_ai` a prompt the assistant runs. No due_at means it is over."""

    __tablename__ = "assistant_reminders"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    text: Mapped[str]
    ask_ai: Mapped[bool] = mapped_column(default=False)
    starts_at: Mapped[datetime]
    due_at: Mapped[datetime | None] = mapped_column(index=True)
    repeat: Mapped[str] = mapped_column(default="once")
    running_since: Mapped[datetime | None]
    tainted: Mapped[bool] = mapped_column(default=False)


class AssistantNote(Base):
    __tablename__ = "assistant_notes"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    kind: Mapped[str]
    content: Mapped[str]
    tainted: Mapped[bool] = mapped_column(default=False)
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


class AssistantReactions(Base):
    """The owner's own emoji per moment. A moment that is not listed keeps the normal ones."""

    __tablename__ = "assistant_reactions"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), unique=True)
    moments: Mapped[dict[str, Any]]


class AssistantNotice(Base):
    """Something to tell the owner. `attempted_at` is set before sending, so it is sent once."""

    __tablename__ = "assistant_notices"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    position: Mapped[int] = mapped_column(BigInteger, Identity(), unique=True)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    text: Mapped[str]
    action_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("assistant_actions.id", ondelete="CASCADE")
    )
    attempted_at: Mapped[datetime | None]
    delivered_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class AssistantSite(Base):
    """A site the assistant's browser may use, by its host name. Only the owner adds or removes
    one, on the Assistant page, and no tool can."""

    __tablename__ = "assistant_sites"

    user_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    host: Mapped[str] = mapped_column(primary_key=True)
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class File(Base):
    """One stored file: pending until it has arrived, then ready, then deleted.

    A row outlives its file and its account, so the command can still remove the object.
    """

    __tablename__ = "files"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    key: Mapped[str] = mapped_column(unique=True)
    name: Mapped[str]
    content_type: Mapped[str]
    size: Mapped[int] = mapped_column(BigInteger)
    state: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class CloudKey(Base):
    """An access key of our own queue and schedule server (app/cloud). The secret is encrypted,
    because checking a signature needs the secret itself."""

    __tablename__ = "cloud_keys"

    id: Mapped[str] = mapped_column(primary_key=True)
    # Only Amazon and Azure keys hold a secret the server can read back. Google and Oracle keep
    # the public key alone.
    secret: Mapped[bytes | None] = mapped_column(LargeBinary)
    # A name prefix the key is limited to. Empty means every name, NULL means none.
    queue_prefix: Mapped[str | None]
    group_prefix: Mapped[str | None]
    cloud: Mapped[str] = mapped_column(server_default=text("'amazon'"))
    secret_prefix: Mapped[str | None]
    # The log groups, namespaces, metrics and alarms the key may use (app/cloud/monitor).
    monitor_prefix: Mapped[str | None]
    # The From addresses this key may send from (`--mail PREFIX`). NULL: none.
    mail_prefix: Mapped[str | None]
    # The model names this key may use (`--ai PREFIX`). NULL: none.
    ai_prefix: Mapped[str | None]
    # The app user whose daily AI limit pays for the key's requests (`--ai-user EMAIL`). NULL: none.
    ai_user_id: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    # The table name prefix the key may use (`--dynamodb PREFIX`). Empty: every table. NULL: none.
    table_prefix: Mapped[str | None]
    # The name prefix of the SQL services (`--sql PREFIX`). Empty: every name. NULL: no SQL service.
    sql_prefix: Mapped[str | None]
    # The name prefix of the identity calls (`--identity PREFIX`). Empty: every name. NULL: none.
    identity_prefix: Mapped[str | None]
    # The compute names (`--functions`, `--cloudrun`, `--containers`, `--vms`, `--registry`). NULL:
    # none.
    function_prefix: Mapped[str | None]
    run_prefix: Mapped[str | None]
    container_prefix: Mapped[str | None]
    vm_prefix: Mapped[str | None]
    registry_prefix: Mapped[str | None]
    # The name prefix of the network calls (`--network PREFIX`). Empty: every name. NULL: none.
    network_prefix: Mapped[str | None]
    public_key: Mapped[str | None]
    # What the cloud's client needs to be told, such as a tenant id or a client email.
    settings: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class CloudSecret(Base):
    """A secret of the secrets service. Each cloud has its own, so one made through Amazon's
    calls is not seen through Google's. `purge_at` is when the row is removed for good."""

    __tablename__ = "cloud_secrets"
    __table_args__ = (UniqueConstraint("cloud", "scope", "name"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    cloud: Mapped[str]
    # Where the cloud puts it, such as a project, a vault or a compartment. Empty if none.
    scope: Mapped[str] = mapped_column(server_default=text("''"))
    name: Mapped[str]
    settings: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    deleted_at: Mapped[datetime | None]
    purge_at: Mapped[datetime | None]
    expires_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


class CloudSecretVersion(Base):
    """One value of a secret. `value` is encrypted, and NULL once it is destroyed."""

    __tablename__ = "cloud_secret_versions"
    __table_args__ = (UniqueConstraint("secret_id", "name"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    secret_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("cloud_secrets.id", ondelete="CASCADE"), index=True
    )
    name: Mapped[str]
    number: Mapped[int]
    value: Mapped[bytes | None] = mapped_column(LargeBinary)
    state: Mapped[str]
    labels: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    settings: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class CloudQueue(Base):
    __tablename__ = "cloud_queues"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    name: Mapped[str] = mapped_column(unique=True)
    # Only what was set. Defaults are filled in when read.
    attributes: Mapped[dict[str, Any]]
    tags: Mapped[dict[str, Any]]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    modified_at: Mapped[datetime] = mapped_column(server_default=func.now())
    purged_at: Mapped[datetime | None]


class CloudDeletedQueue(Base):
    """A name cannot be used again for 60 seconds."""

    __tablename__ = "cloud_deleted_queues"

    name: Mapped[str] = mapped_column(primary_key=True)
    deleted_at: Mapped[datetime]


class CloudMessage(Base):
    """`id` is the order of arrival and the FIFO sequence number."""

    __tablename__ = "cloud_messages"
    __table_args__ = (
        Index("ix_cloud_messages_ready", "queue_id", "visible_at", "id"),
        Index("ix_cloud_messages_group", "queue_id", "group_id", "id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    queue_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("cloud_queues.id", ondelete="CASCADE")
    )
    message_id: Mapped[UUID]
    body: Mapped[str]
    attributes: Mapped[dict[str, Any]]
    system_attributes: Mapped[dict[str, Any]]
    group_id: Mapped[str | None]
    dedup_id: Mapped[str | None]
    sender: Mapped[str]
    sent_at: Mapped[datetime]
    visible_at: Mapped[datetime]
    # All receives, and those from the queue it is in now, which the redrive policy counts.
    receives: Mapped[int] = mapped_column(default=0, server_default="0")
    queue_receives: Mapped[int] = mapped_column(default=0, server_default="0")
    first_received_at: Mapped[datetime | None]
    received_at: Mapped[datetime | None]
    # Set by each receive. Only the latest receipt handle deletes or changes the message.
    receipt: Mapped[UUID | None]
    attempt_id: Mapped[str | None] = mapped_column(index=True)
    dead_letter_source: Mapped[str | None]


class CloudGroup(Base):
    """One row per FIFO message group, locked so one request at a time handles the group."""

    __tablename__ = "cloud_groups"

    queue_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("cloud_queues.id", ondelete="CASCADE"), primary_key=True
    )
    group_id: Mapped[str] = mapped_column(primary_key=True)


class CloudDedup(Base):
    """FIFO deduplication, which must outlive the message."""

    __tablename__ = "cloud_dedup"

    queue_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("cloud_queues.id", ondelete="CASCADE"), primary_key=True
    )
    scope: Mapped[str] = mapped_column(primary_key=True)
    dedup_id: Mapped[str] = mapped_column(primary_key=True)
    message_id: Mapped[UUID]
    sequence: Mapped[int] = mapped_column(BigInteger)
    expires_at: Mapped[datetime]


class CloudMoveTask(Base):
    """A dead letter queue redrive. It is in the database, so it goes on after a restart."""

    __tablename__ = "cloud_move_tasks"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    source_arn: Mapped[str] = mapped_column(index=True)
    destination_arn: Mapped[str | None]
    max_per_second: Mapped[int | None]
    status: Mapped[str]
    moved: Mapped[int] = mapped_column(BigInteger, default=0, server_default="0")
    to_move: Mapped[int] = mapped_column(BigInteger)
    # Messages that arrive after the task started are left alone.
    last_message: Mapped[int] = mapped_column(BigInteger)
    failure: Mapped[str | None]
    started_at: Mapped[datetime]
    next_at: Mapped[datetime]
    # The queue name prefix of the key that started it.
    queue_prefix: Mapped[str]


class CloudScheduleGroup(Base):
    __tablename__ = "cloud_schedule_groups"

    name: Mapped[str] = mapped_column(primary_key=True)
    tags: Mapped[dict[str, Any]]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    modified_at: Mapped[datetime] = mapped_column(server_default=func.now())


class CloudSchedule(Base):
    __tablename__ = "cloud_schedules"
    __table_args__ = (UniqueConstraint("group_name", "name"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    group_name: Mapped[str] = mapped_column(
        ForeignKey("cloud_schedule_groups.name", ondelete="CASCADE")
    )
    name: Mapped[str]
    # The request's own fields, as GetSchedule gives them back.
    config: Mapped[dict[str, Any]]
    created_at: Mapped[datetime]
    modified_at: Mapped[datetime]
    # Rate expressions count from here.
    anchor: Mapped[datetime]
    # The next time the expression names that has not been planned yet. NULL when there is none.
    next_at: Mapped[datetime | None] = mapped_column(index=True)


class CloudOccurrence(Base):
    """One time a schedule is due, until it is delivered or given up."""

    __tablename__ = "cloud_occurrences"
    __table_args__ = (UniqueConstraint("schedule_id", "scheduled_at"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    schedule_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("cloud_schedules.id", ondelete="CASCADE")
    )
    scheduled_at: Mapped[datetime]
    run_at: Mapped[datetime] = mapped_column(index=True)
    attempts: Mapped[int] = mapped_column(default=0, server_default="0")


class CloudToken(Base):
    """A ClientToken and the answer it got, so that a repeated request does nothing twice."""

    __tablename__ = "cloud_tokens"

    token: Mapped[str] = mapped_column(primary_key=True)
    key_id: Mapped[str] = mapped_column(primary_key=True)
    digest: Mapped[str]
    answer: Mapped[dict[str, Any]]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class CloudTopic(Base):
    """A topic of the new services (app/cloud/topics): Amazon SNS, Google Pub/Sub, Oracle
    Notifications. Each cloud has its own, and `name` is unique within a scope."""

    __tablename__ = "cloud_topics"
    __table_args__ = (UniqueConstraint("cloud", "scope", "name"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    cloud: Mapped[str]
    scope: Mapped[str] = mapped_column(server_default=text("''"))
    name: Mapped[str]
    settings: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


class CloudFeed(Base):
    """A queue, or a subscription that is pulled, of the new services. `topic_id` is set for a
    subscription that takes what its topic publishes."""

    __tablename__ = "cloud_feeds"
    __table_args__ = (UniqueConstraint("cloud", "scope", "name"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    cloud: Mapped[str]
    scope: Mapped[str] = mapped_column(server_default=text("''"))
    name: Mapped[str]
    topic_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("cloud_topics.id", ondelete="CASCADE")
    )
    # Limits and the cloud's own names for them, such as the lease or the attempt limit.
    settings: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    state: Mapped[str] = mapped_column(server_default=text("'active'"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


class CloudFeedMessage(Base):
    """A message waiting in a feed. While a reader holds it, `visible_at` is its lease end and
    `receipt` is the only handle that can settle it."""

    __tablename__ = "cloud_feed_messages"
    __table_args__ = (
        Index("ix_cloud_feed_messages_ready", "feed_id", "visible_at", "id"),
        Index("ix_cloud_feed_messages_key", "feed_id", "order_key", "id"),
        Index("ix_cloud_feed_messages_receipt", "receipt"),
        Index("ix_cloud_feed_messages_session", "feed_id", "session_id", "id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    feed_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("cloud_feeds.id", ondelete="CASCADE")
    )
    message_id: Mapped[UUID] = mapped_column(default=uuid4)
    body: Mapped[bytes] = mapped_column(LargeBinary)
    attributes: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    order_key: Mapped[str | None]
    channel: Mapped[str | None]
    dedup_id: Mapped[str | None]
    visible_at: Mapped[datetime]
    expires_at: Mapped[datetime]
    receipt: Mapped[UUID | None]
    attempts: Mapped[int] = mapped_column(default=0, server_default=text("0"))
    sent_at: Mapped[datetime] = mapped_column(server_default=func.now())
    # Set when a feed keeps its acknowledged messages for a while, so a seek can bring them back.
    acked_at: Mapped[datetime | None]
    settings: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    # The session of the message: its group id in the Service Bus. Empty when it has none.
    session_id: Mapped[str | None]


class CloudBusSession(Base):
    """A session of a Service Bus queue or subscription: its lock, which one reader holds, and
    its state, which the client keeps as bytes."""

    __tablename__ = "cloud_bus_sessions"

    feed_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("cloud_feeds.id", ondelete="CASCADE"), primary_key=True
    )
    session_id: Mapped[str] = mapped_column(primary_key=True)
    locked_until: Mapped[datetime | None]
    lock_token: Mapped[UUID | None]
    state: Mapped[bytes | None] = mapped_column(LargeBinary)
    # When the state was last set, which the session list filters on.
    state_changed: Mapped[datetime | None]


class CloudSubscription(Base):
    """A subscription of a topic to an address: an https or http endpoint, an email, or a feed.
    It delivers only after it is confirmed, when the cloud asks for a confirmation."""

    __tablename__ = "cloud_subscriptions"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    cloud: Mapped[str]
    topic_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("cloud_topics.id", ondelete="CASCADE"), index=True
    )
    protocol: Mapped[str]
    endpoint: Mapped[str]
    # pending, active, or deleted. Only active subscriptions receive messages.
    state: Mapped[str] = mapped_column(server_default=text("'pending'"))
    # The confirmation token the endpoint must give back, and its time limit.
    token: Mapped[str | None]
    token_until: Mapped[datetime | None]
    # The cloud's own options, such as a filter policy, raw delivery or a retry policy.
    settings: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class CloudPush(Base):
    """One waiting delivery to an address or an email. A row is removed when it is done, and
    kept with state `dead` when the cloud's retries are used up."""

    __tablename__ = "cloud_pushes"
    __table_args__ = (Index("ix_cloud_pushes_due", "state", "next_at"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    cloud: Mapped[str]
    subscription_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("cloud_subscriptions.id", ondelete="CASCADE")
    )
    feed_id: Mapped[int | None] = mapped_column(
        BigInteger, ForeignKey("cloud_feeds.id", ondelete="CASCADE")
    )
    # The method, address or email, and headers. The body is kept apart.
    request: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    body: Mapped[bytes] = mapped_column(LargeBinary)
    # The cloud's retry rules and the statuses that count as done, retried or dead.
    settings: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    next_at: Mapped[datetime]
    first_at: Mapped[datetime]
    attempts: Mapped[int] = mapped_column(default=0, server_default=text("0"))
    state: Mapped[str] = mapped_column(server_default=text("'waiting'"))
    last_status: Mapped[int | None]


class CloudDuplicate(Base):
    """A dedup id that a topic or a queue saw, kept until its window ends. `owner` names the
    topic or the feed. It outlives the message, as `CloudDedup` does for a FIFO queue."""

    __tablename__ = "cloud_duplicates"

    cloud: Mapped[str] = mapped_column(primary_key=True)
    owner: Mapped[str] = mapped_column(primary_key=True)
    dedup_id: Mapped[str] = mapped_column(primary_key=True)
    until: Mapped[datetime] = mapped_column(index=True)


class CloudWorkRequest(Base):
    """A work request of Oracle Queue. Each admin call that changes something leaves one, as the
    cloud's do, so its id can be read back. `resources` and `logs` are kept as the cloud lists
    them."""

    __tablename__ = "cloud_work_requests"

    id: Mapped[str] = mapped_column(primary_key=True)
    scope: Mapped[str] = mapped_column(server_default=text("''"))
    operation: Mapped[str]
    compartment_id: Mapped[str | None]
    resources: Mapped[Any] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    logs: Mapped[Any] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class CloudLogGroup(Base):
    """A log group of our own monitor (app/cloud/monitor). Each cloud has its own, named within
    a scope. `retention_days` is None when the entries are kept for ever."""

    __tablename__ = "cloud_log_groups"
    __table_args__ = (UniqueConstraint("cloud", "scope", "name"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    cloud: Mapped[str]
    scope: Mapped[str] = mapped_column(server_default=text("''"))
    name: Mapped[str]
    settings: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    retention_days: Mapped[int | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


class CloudLogStream(Base):
    """A stream inside a log group. The name '' is the default stream."""

    __tablename__ = "cloud_log_streams"
    __table_args__ = (
        UniqueConstraint("group_id", "name"),
        Index("cloud_log_streams_group", "group_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    group_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("cloud_log_groups.id", ondelete="CASCADE")
    )
    name: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class CloudLogEntry(Base):
    """One log entry. `id` with `at` is the position a page or a scan continues from."""

    __tablename__ = "cloud_log_entries"
    __table_args__ = (
        Index("cloud_log_entries_group_at", "group_id", "at", "id"),
        Index("cloud_log_entries_stream", "stream_id"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    group_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("cloud_log_groups.id", ondelete="CASCADE")
    )
    stream_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("cloud_log_streams.id", ondelete="CASCADE")
    )
    at: Mapped[datetime]
    received_at: Mapped[datetime] = mapped_column(server_default=func.now())
    body: Mapped[str] = mapped_column(Text)
    fields: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    severity: Mapped[str | None]
    insert_id: Mapped[str | None]


class CloudMetric(Base):
    """A metric of our own monitor. Its labels are kept with a hash, which makes one key."""

    __tablename__ = "cloud_metrics"
    __table_args__ = (UniqueConstraint("cloud", "scope", "namespace", "name", "labels_hash"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    cloud: Mapped[str]
    scope: Mapped[str] = mapped_column(server_default=text("''"))
    namespace: Mapped[str]
    name: Mapped[str]
    labels: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    labels_hash: Mapped[str] = mapped_column(String(64))
    unit: Mapped[str] = mapped_column(server_default=text("''"))
    kind: Mapped[str] = mapped_column(server_default=text("''"))


class CloudPoint(Base):
    """One point of a metric, for one period. `values` keeps the raw values when the point was
    made from them, and is NULL for an aggregate."""

    __tablename__ = "cloud_points"
    __table_args__ = (Index("cloud_points_metric_at", "metric_id", "at"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    metric_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("cloud_metrics.id", ondelete="CASCADE")
    )
    at: Mapped[datetime]
    period: Mapped[int] = mapped_column(server_default=text("0"))
    count: Mapped[int]
    total: Mapped[float] = mapped_column("sum", Double)
    low: Mapped[float] = mapped_column("min", Double)
    high: Mapped[float] = mapped_column("max", Double)
    values: Mapped[list[float] | None] = mapped_column(JSONB)


class CloudAlarm(Base):
    """An alarm of our own monitor. `settings` keeps the cloud's own settings, the evaluation
    `period`, and the `actions` as sent. `evaluate_at` is when it is next looked at."""

    __tablename__ = "cloud_alarms"
    __table_args__ = (
        UniqueConstraint("cloud", "scope", "name"),
        Index("cloud_alarms_evaluate_at", "evaluate_at"),
    )

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    cloud: Mapped[str]
    scope: Mapped[str] = mapped_column(server_default=text("''"))
    name: Mapped[str]
    settings: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    state: Mapped[str]
    reason: Mapped[str] = mapped_column(server_default=text("''"))
    changed_at: Mapped[datetime]
    evaluate_at: Mapped[datetime]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


class CloudAlarmHistory(Base):
    """A change of state of an alarm, with the actions it sent."""

    __tablename__ = "cloud_alarm_history"
    __table_args__ = (Index("cloud_alarm_history_alarm", "alarm_id"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    alarm_id: Mapped[int] = mapped_column(
        BigInteger, ForeignKey("cloud_alarms.id", ondelete="CASCADE")
    )
    at: Mapped[datetime]
    from_state: Mapped[str]
    to_state: Mapped[str]
    reason: Mapped[str] = mapped_column(server_default=text("''"))
    actions: Mapped[list[Any]] = mapped_column(JSONB, server_default=text("'[]'::jsonb"))


class CloudMonitorItem(Base):
    """What a client only stores and reads back: dashboards, sinks, views, action groups and
    the like. The monitor does not act on them."""

    __tablename__ = "cloud_monitor_items"
    __table_args__ = (UniqueConstraint("cloud", "scope", "kind", "name"),)

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    cloud: Mapped[str]
    scope: Mapped[str] = mapped_column(server_default=text("''"))
    kind: Mapped[str]
    name: Mapped[str]
    settings: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


class JobOutbox(Base):
    """A job waiting to be sent to the queue, saved with the change that asked for it."""

    __tablename__ = "job_outbox"

    id: Mapped[int] = mapped_column(BigInteger, Identity(), primary_key=True)
    body: Mapped[str]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class SearchDocument(Base):
    """One owner's document, for our own search (app/platforms/search/postgres.py)."""

    __tablename__ = "search_documents"
    __table_args__ = (Index("ix_search_documents_words", "words", postgresql_using="gin"),)

    owner_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    id: Mapped[str] = mapped_column(primary_key=True)
    title: Mapped[str]
    text: Mapped[str]
    words: Mapped[str] = mapped_column(
        TSVECTOR, Computed("to_tsvector('english', title || ' ' || text)", persisted=True)
    )


class SearchVector(Base):
    """One owner's vector, for our own nearest search (app/platforms/vectors/postgres.py)."""

    __tablename__ = "search_vectors"

    owner_id: Mapped[UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    id: Mapped[str] = mapped_column(primary_key=True)
    vector: Mapped[list[float]] = mapped_column(ARRAY(Double))


class Meeting(Base):
    """A meeting recorded or uploaded by its owner. Private until shared with one team."""

    __tablename__ = "meetings"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    owner_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    team_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("teams.id", ondelete="SET NULL"), index=True
    )
    title: Mapped[str]
    started_at: Mapped[datetime] = mapped_column(server_default=func.now())
    seconds: Mapped[int] = mapped_column(default=0, server_default="0")
    # recording until its owner stops it, then stopped.
    state: Mapped[str] = mapped_column(default="recording", server_default="recording")
    # none, writing, ready or failed.
    notes_state: Mapped[str] = mapped_column(default="none", server_default="none")
    # When the notes state last changed. Notes left writing for a while can be written again.
    notes_at: Mapped[datetime] = mapped_column(server_default=func.now())
    notes: Mapped[dict[str, Any] | None]
    problem: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class MeetingPart(Base):
    """One part of a meeting's audio, a complete file of its own, and its text once heard."""

    __tablename__ = "meeting_parts"
    __table_args__ = (
        UniqueConstraint("key", name="uq_meeting_parts_key"),
        UniqueConstraint("meeting_id", "number", name="uq_meeting_parts_number"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    meeting_id: Mapped[UUID] = mapped_column(
        ForeignKey("meetings.id", ondelete="CASCADE"), index=True
    )
    number: Mapped[int]
    key: Mapped[str]
    content_type: Mapped[str]
    size: Mapped[int] = mapped_column(BigInteger)
    # uploading, uploaded, transcribing, done or failed.
    state: Mapped[str]
    # When the state last changed. A part left transcribing for a while can be tried again.
    state_at: Mapped[datetime] = mapped_column(server_default=func.now())
    text: Mapped[str] = mapped_column(default="", server_default="")
    problem: Mapped[str | None]
    audio_kept: Mapped[bool] = mapped_column(default=True, server_default=true())
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class MeetingCard(Base):
    """The card made from one proposed task of a meeting. A task has at most one."""

    __tablename__ = "meeting_cards"

    meeting_id: Mapped[UUID] = mapped_column(
        ForeignKey("meetings.id", ondelete="CASCADE"), primary_key=True
    )
    task_id: Mapped[UUID] = mapped_column(primary_key=True)
    card_id: Mapped[UUID | None] = mapped_column(ForeignKey("cards.id", ondelete="SET NULL"))


class Automation(Base):
    """Work that does itself: when something happens to rows or cards, run steps on them.

    Its scope is a book or a board, never both. `trigger`, `conditions` (a filter in the query's
    shape, for a book) and `steps` are checked when saved. `secret` seals the signing key of
    web address steps, shown once when it is made.
    """

    __tablename__ = "automations"
    __table_args__ = (
        CheckConstraint("(book_id IS NULL) <> (board_id IS NULL)", name="ck_automations_scope"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    team_id: Mapped[UUID] = mapped_column(ForeignKey("teams.id", ondelete="CASCADE"), index=True)
    book_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("books.id", ondelete="CASCADE"), index=True
    )
    board_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("boards.id", ondelete="CASCADE"), index=True
    )
    made_by: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    title: Mapped[str]
    turned_on: Mapped[bool] = mapped_column(default=False, server_default=false())
    # When it was last turned on. A timed trigger that came before this waits for its next time.
    turned_on_at: Mapped[datetime | None]
    # New automations start in test mode: a run says what it would do and does nothing.
    test: Mapped[bool] = mapped_column(default=True, server_default=true())
    trigger: Mapped[dict[str, Any]]
    conditions: Mapped[dict[str, Any] | None]
    steps: Mapped[list[dict[str, Any]]] = mapped_column(JSONB)
    secret: Mapped[str | None]
    # Runs that failed one after another. At 10 the automation is turned off.
    failures: Mapped[int] = mapped_column(default=0, server_default=text("0"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class AutomationRun(Base):
    """One run of an automation for one row or card.

    `key` is unique, so a job that runs twice does nothing the second time.
    """

    __tablename__ = "automation_runs"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    automation_id: Mapped[UUID] = mapped_column(
        ForeignKey("automations.id", ondelete="CASCADE"), index=True
    )
    key: Mapped[str] = mapped_column(unique=True)
    # queued, running, done, tested, failed or skipped.
    state: Mapped[str]
    # How many automations this run came from in a chain. A chain stops after 5.
    depth: Mapped[int] = mapped_column(default=0, server_default=text("0"))
    # The row or card the run is about. Not a foreign key: it may be removed meanwhile.
    target_id: Mapped[UUID | None]
    # What happened, in plain words.
    what: Mapped[str] = mapped_column(default="", server_default="")
    started_at: Mapped[datetime | None]
    # The steps that are done, in order. A run that is tried again goes on after them.
    steps_done: Mapped[int] = mapped_column(default=0, server_default=text("0"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now(), index=True)


class AutomationDay(Base):
    """How many runs and emails a team's automations made on one day."""

    __tablename__ = "automation_days"

    team_id: Mapped[UUID] = mapped_column(
        ForeignKey("teams.id", ondelete="CASCADE"), primary_key=True
    )
    day: Mapped[date] = mapped_column(primary_key=True)
    runs: Mapped[int] = mapped_column(default=0, server_default=text("0"))
    emails: Mapped[int] = mapped_column(default=0, server_default=text("0"))


class AutomationStop(Base):
    """An address that asked not to get an automation's emails. The address is a keyed hash.

    `token_hash` is the hash of the token in the last email's stop link; a new email replaces it.
    """

    __tablename__ = "automation_stops"

    automation_id: Mapped[UUID] = mapped_column(
        ForeignKey("automations.id", ondelete="CASCADE"), primary_key=True
    )
    address_hash: Mapped[str] = mapped_column(primary_key=True)
    token_hash: Mapped[str | None] = mapped_column(unique=True)
    stopped_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class Notice(Base):
    """A note in the app for one person, such as a step's "notify" or a turned-off automation."""

    __tablename__ = "notices"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    user_id: Mapped[UUID] = mapped_column(ForeignKey("users.id", ondelete="CASCADE"), index=True)
    team_id: Mapped[UUID | None] = mapped_column(ForeignKey("teams.id", ondelete="CASCADE"))
    text: Mapped[str]
    read_at: Mapped[datetime | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class MoneyLedger(Base):
    """A book of money in and out for a home, a trip or a small firm. Its currency is fixed once
    it has entries."""

    __tablename__ = "money_ledgers"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    team_id: Mapped[UUID] = mapped_column(ForeignKey("teams.id", ondelete="CASCADE"), index=True)
    title: Mapped[str]
    currency: Mapped[str] = mapped_column(String(3))
    archived_at: Mapped[datetime | None]
    made_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class MoneyCategory(Base):
    """Where money goes: a spending or an income category. Titles are unique in the ledger
    whatever their case."""

    __tablename__ = "money_categories"
    __table_args__ = (
        Index("ux_money_categories_title", "ledger_id", text("lower(title)"), unique=True),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    ledger_id: Mapped[UUID] = mapped_column(
        ForeignKey("money_ledgers.id", ondelete="CASCADE"), index=True
    )
    title: Mapped[str]
    colour: Mapped[str]
    kind: Mapped[str]
    position: Mapped[int]
    archived_at: Mapped[datetime | None]


class MoneyEntry(Base):
    """One amount in or out, on a day. `state` is "ok" or a claim's: waiting, approved, refused
    or paid. A repeat's day is kept in `MoneyRepeatMade`, not here, so a change or a removal of
    the entry does not make it again."""

    __tablename__ = "money_entries"
    __table_args__ = (
        CheckConstraint("amount > 0", name="ck_money_entries_amount"),
        CheckConstraint("kind IN ('spending', 'income')", name="ck_money_entries_kind"),
        CheckConstraint(
            "state IN ('ok', 'waiting', 'approved', 'refused', 'paid')",
            name="ck_money_entries_state",
        ),
        CheckConstraint("source IN ('hand', 'csv', 'repeat')", name="ck_money_entries_source"),
        Index("ix_money_entries_ledger_day", "ledger_id", "day"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    ledger_id: Mapped[UUID] = mapped_column(ForeignKey("money_ledgers.id", ondelete="CASCADE"))
    kind: Mapped[str]
    amount: Mapped[int] = mapped_column(BigInteger)
    day: Mapped[date]
    category_id: Mapped[UUID] = mapped_column(ForeignKey("money_categories.id"), index=True)
    what: Mapped[str]
    note: Mapped[str | None]
    paid_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    made_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    receipt_file_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("files.id", ondelete="SET NULL")
    )
    source: Mapped[str]
    repeat_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("money_repeats.id", ondelete="SET NULL")
    )
    state: Mapped[str] = mapped_column(server_default=text("'ok'"))
    claimed_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    # The reason a claim was refused with.
    claim_reason: Mapped[str | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())
    updated_at: Mapped[datetime] = mapped_column(server_default=func.now())


class MoneyShare(Base):
    """One person's part of an entry that is split. The parts add up to the entry's amount. A
    person who left the team keeps the part with no user."""

    __tablename__ = "money_shares"
    __table_args__ = (CheckConstraint("amount >= 0", name="ck_money_shares_amount"),)

    entry_id: Mapped[UUID] = mapped_column(
        ForeignKey("money_entries.id", ondelete="CASCADE"), primary_key=True
    )
    position: Mapped[int] = mapped_column(primary_key=True)
    user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    amount: Mapped[int] = mapped_column(BigInteger)


class MoneyBudget(Base):
    """The amount of a category from `month` until the next budget of that category."""

    __tablename__ = "money_budgets"
    __table_args__ = (
        UniqueConstraint("ledger_id", "category_id", "month", name="ux_money_budgets_month"),
        CheckConstraint("amount >= 0", name="ck_money_budgets_amount"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    ledger_id: Mapped[UUID] = mapped_column(
        ForeignKey("money_ledgers.id", ondelete="CASCADE"), index=True
    )
    category_id: Mapped[UUID] = mapped_column(
        ForeignKey("money_categories.id", ondelete="CASCADE"), index=True
    )
    month: Mapped[date]
    amount: Mapped[int] = mapped_column(BigInteger)
    carry_over: Mapped[bool] = mapped_column(default=False, server_default=false())


class MoneyRepeat(Base):
    """A rule that makes an entry every week, month or year, from a day until a day."""

    __tablename__ = "money_repeats"
    __table_args__ = (
        CheckConstraint("every IN ('week', 'month', 'year')", name="ck_money_repeats_every"),
        CheckConstraint("amount > 0", name="ck_money_repeats_amount"),
    )

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    ledger_id: Mapped[UUID] = mapped_column(
        ForeignKey("money_ledgers.id", ondelete="CASCADE"), index=True
    )
    every: Mapped[str]
    from_day: Mapped[date]
    until_day: Mapped[date | None]
    kind: Mapped[str]
    amount: Mapped[int] = mapped_column(BigInteger)
    category_id: Mapped[UUID] = mapped_column(ForeignKey("money_categories.id"))
    what: Mapped[str]
    note: Mapped[str | None]
    paid_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    made_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    # The shares each entry it makes gets: {"mode", "people": [{"user", "value"}]}.
    split: Mapped[dict[str, Any] | None]
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class MoneyRepeatMade(Base):
    """A day a repeat has made an entry for. Kept when that entry is changed or deleted, so the
    day is never made again. Written in the same transaction as the entry."""

    __tablename__ = "money_repeat_made"

    repeat_id: Mapped[UUID] = mapped_column(
        ForeignKey("money_repeats.id", ondelete="CASCADE"), primary_key=True
    )
    day: Mapped[date] = mapped_column(primary_key=True)


class MoneySettlement(Base):
    """A payment between two people, which is no spending."""

    __tablename__ = "money_settlements"
    __table_args__ = (CheckConstraint("amount > 0", name="ck_money_settlements_amount"),)

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    ledger_id: Mapped[UUID] = mapped_column(
        ForeignKey("money_ledgers.id", ondelete="CASCADE"), index=True
    )
    from_user: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    to_user: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    amount: Mapped[int] = mapped_column(BigInteger)
    day: Mapped[date]
    made_by: Mapped[UUID | None] = mapped_column(ForeignKey("users.id", ondelete="SET NULL"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class FormUpload(Base):
    """A file a visitor sent to a form, until an answer takes it. Its secret is kept as a hash. A
    file that no answer takes is removed a day after it was sent, by the clean-up of files."""

    __tablename__ = "form_uploads"

    file_id: Mapped[UUID] = mapped_column(
        ForeignKey("files.id", ondelete="CASCADE"), primary_key=True
    )
    form_id: Mapped[UUID] = mapped_column(
        ForeignKey("table_forms.id", ondelete="CASCADE"), index=True
    )
    question: Mapped[str]
    secret_hash: Mapped[str]
    day: Mapped[date]


class CrmBook(Base):
    """A CRM: a book with the tables People, Companies and Deals. `roles` holds the ids of the
    tables and columns that have a meaning, by name: "people", "deals.stage" and so on."""

    __tablename__ = "crm_books"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    book_id: Mapped[UUID] = mapped_column(ForeignKey("books.id", ondelete="CASCADE"), unique=True)
    currency: Mapped[str] = mapped_column(String(3))
    roles: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    # The chance of each stage, in per cent, set by an owner.
    chances: Mapped[dict[str, Any]] = mapped_column(server_default=text("'{}'::jsonb"))
    # A deal standing longer than this many days in one open stage is marked.
    stale_days: Mapped[int] = mapped_column(default=14, server_default=text("14"))
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


class CrmEntry(Base):
    """One line of a CRM timeline on a person, company or deal: a note, call, email, meeting, a
    move to another stage (with the days it stood in the last one), or a joined row."""

    __tablename__ = "crm_entries"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    crm_id: Mapped[UUID] = mapped_column(ForeignKey("crm_books.id", ondelete="CASCADE"), index=True)
    row_id: Mapped[UUID] = mapped_column(
        ForeignKey("table_rows.id", ondelete="CASCADE"), index=True
    )
    kind: Mapped[str]
    text: Mapped[str]
    days: Mapped[int | None]
    meeting_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("meetings.id", ondelete="SET NULL"), index=True
    )
    user_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    at: Mapped[datetime] = mapped_column(server_default=func.now())


class CrmTask(Base):
    """A task of a CRM: its day, the person row or deal it is about, and the team member who does
    it. No person means everybody's."""

    __tablename__ = "crm_tasks"

    id: Mapped[UUID] = mapped_column(primary_key=True, default=uuid4)
    crm_id: Mapped[UUID] = mapped_column(ForeignKey("crm_books.id", ondelete="CASCADE"), index=True)
    text: Mapped[str]
    day: Mapped[date] = mapped_column(index=True)
    done: Mapped[bool] = mapped_column(default=False, server_default=false())
    row_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("table_rows.id", ondelete="SET NULL"), index=True
    )
    person_id: Mapped[UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), index=True
    )
    created_at: Mapped[datetime] = mapped_column(server_default=func.now())


# The one place where every table module is imported, so that Base.metadata knows every table.
# Alembic's env.py and the tests' conftest import this module, so they see the tables through here.
# The imports come after Base is defined: each table module imports Base from this one.
from app.cloud.mailai import tables_amazon, tables_azure  # noqa: E402, F401
from app.errors import tables_errors  # noqa: E402, F401
from app.mailserver import tables_imap, tables_mail  # noqa: E402, F401
