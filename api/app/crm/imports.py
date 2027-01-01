"""A CSV of people or companies. It goes through the import of Tables, and then the likely
duplicates among the rows are listed, so that someone looks at them before anything is joined."""

from uuid import UUID

from fastapi import APIRouter, HTTPException, Request
from pydantic import BaseModel

from app.auth import CurrentUser
from app.boards.access import find
from app.config import AppSettings
from app.crm.duplicates import Duplicates, groups_in
from app.db import Session
from app.live_changes import BookTeller
from app.models import CrmBook
from app.tables.csv_import import Imported, IntoExisting, import_csv, into_of

router = APIRouter(prefix="/api")

ONLY_CONTACTS = "Pick the People or Companies table of this CRM."


class Imports(BaseModel):
    imported: Imported
    duplicates: Duplicates


def contact_key(crm: CrmBook, into: str) -> str:
    """The key, "people" or "companies", of the table that the file goes into. Else 422."""
    where = into_of(into)
    if isinstance(where, IntoExisting):
        for key in ("people", "companies"):
            if str(where.table) == crm.roles[key]:
                return key
    raise HTTPException(422, ONLY_CONTACTS)


@router.post("/crm/{crm_id}/import", status_code=201)
async def import_contacts(
    crm_id: UUID,
    request: Request,
    into: str,
    user: CurrentUser,
    session: Session,
    settings: AppSettings,
    tell: BookTeller,
) -> Imports:
    # The import rolls back before it reads the file, which expires what was loaded: read again.
    user_id = user.id
    crm, book, _ = await find(session, CrmBook, crm_id, user_id, "member")
    key = contact_key(crm, into)
    imported = await import_csv(book.team_id, request, into, user, session, settings, tell)
    crm, _, _ = await find(session, CrmBook, crm_id, user_id, "viewer")
    return Imports(imported=imported, duplicates=await groups_in(session, crm, key))
