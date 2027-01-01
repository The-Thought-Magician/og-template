"""The frame policy of a form app. A page that frames the form asks here which sites may frame it:
the answer is that policy only, and only for a form app that has an open link. No account is needed.
"""

from uuid import UUID

from fastapi import APIRouter, HTTPException, Response

from app.boards.share import NO_STORE
from app.db import Session
from app.forms_app.design import frame_ancestors
from app.tables.form_send import NO_FORM, reach_form

router = APIRouter(prefix="/api")


@router.get("/forms/{form_id}/frame")
async def frame_policy(form_id: UUID, session: Session) -> Response:
    found = await reach_form(session, form_id)
    if found is None:
        raise HTTPException(404, NO_FORM, headers=NO_STORE)
    form, _, _ = found
    if form.token_hash is None or "pages" not in form.design:
        raise HTTPException(404, NO_FORM, headers=NO_STORE)
    policy = frame_ancestors(form.design["embed_sites"])
    return Response(
        content=policy,
        media_type="text/plain",
        headers={**NO_STORE, "Content-Security-Policy": policy},
    )
