"""Source archives for functions and builds: the upload URL, the upload itself and the download.

The upload URL holds a random token, and the token is the only key to the archive, as a signed URL
is. The archive is kept in the database. It is removed when its time is up, unless a function or a
build uses it, and then it stays with them.
"""

import uuid
from datetime import datetime
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import Response

from app.cloud import auth
from app.cloud.call import Call, Refused
from app.cloud.compute import google_functions_store as store
from app.cloud.compute import google_functions_values as x
from app.cloud.compute.settings_google_functions import GoogleFunctionsSettings
from app.cloud.compute.tables_google_functions import CloudFunctionUpload
from app.cloud.topics import google_values as v

PATH = "/google/functions/uploads/"
MB = 1024 * 1024
ZIP = "application/zip"


def upload_url(call: Call, token: str) -> str:
    return f"{auth.public_url(call.settings)}{PATH}{token}"


async def generate(
    call: Call, prefix: str | None, project: str, location: str, body: dict[str, Any]
) -> dict[str, Any]:
    """POST functions:generateUploadUrl. A new token, and the URL to send the archive to."""
    fn = GoogleFunctionsSettings()
    if prefix is None:
        raise Refused("PERMISSION_DENIED", "This key may not upload sources.", 403)
    if not fn.google_functions_enabled:
        raise v.precondition(
            "Sources are not taken on this server: set GOOGLE_FUNCTIONS_ENABLED=true."
        )
    if body.get("kmsKeyName"):
        raise v.later("Customer keys are not built: this server keeps the keys of its own data.")
    if body.get("environment") not in (None, "", "ENVIRONMENT_UNSPECIFIED", "GEN_2"):
        raise v.later("1st gen functions are not built: create a 2nd gen function (GEN_2).")
    x.check_location(call, project, location)
    await store.drop_expired(call.session, call.now)
    token = uuid.uuid4().hex
    expires = store.expiry(call.now, fn.google_functions_upload_minutes)
    await store.new_upload(call.session, token, project, location, expires)
    return {
        "uploadUrl": upload_url(call, token),
        # No generation yet: Google's JSON sends a generation as a number, so it is left out.
        "storageSource": {"bucket": "", "object": token},
    }


async def upload_for(
    session: AsyncSession, token: str, project: str, location: str | None, now: datetime
) -> CloudFunctionUpload:
    """The archive a function or build names. It must be sent already, and be of this project. A
    function names the location of its upload; a build (`location` None) may name an upload of any
    location of the project, as Cloud Build is global.

    A kept archive (one a function uses) has no time, so it is returned as it is.
    """
    row = await store.upload_row(session, x.token_of(token))
    if row is None or row.project != project or (location is not None and row.location != location):
        raise v.bad("The source archive is not found here: send it to the upload URL first.")
    if row.data is None:
        raise v.bad("The source archive has not been sent yet: send it to the upload URL first.")
    if row.expires_at is None or row.expires_at >= now:
        return row
    raise v.bad("The source archive has expired: send it again.")


async def serve_put(call: Call, token: str) -> Response:
    """PUT of the archive, by anyone who has the URL, once. The body is checked against the cap."""
    fn = GoogleFunctionsSettings()
    row = await store.upload_row(call.session, x.token_of(token))
    if row is None or (row.expires_at is not None and row.expires_at < call.now):
        raise v.missing("The upload is not found or has expired.")
    if row.data is not None:
        raise v.precondition(
            "This upload was already sent: make a new upload URL for another archive."
        )
    if len(call.request.body) > fn.google_functions_max_source_mb * MB:
        raise Refused(
            "RequestEntityTooLarge", "The source archive is too large for this server.", 413
        )
    if not call.request.body:
        raise v.bad("The source archive is empty.")
    await store.set_upload_data(call.session, token, call.request.body)
    return Response(status_code=200)


async def serve_get(call: Call, token: str) -> Response:
    """GET of a kept archive, for generateDownloadUrl. An archive that is not kept is not found."""
    row = await store.upload_row(call.session, x.token_of(token))
    if (
        row is None
        or row.data is None
        or (row.expires_at is not None and row.expires_at < call.now)
    ):
        raise v.missing("The source archive is not found or has expired.")
    return Response(bytes(row.data), 200, media_type=ZIP)


async def download_url(call: Call, token: str) -> dict[str, str]:
    """The URL of a function's archive, which is the upload's own URL."""
    row = await store.upload_row(call.session, x.token_of(token))
    if row is None or row.data is None:
        raise v.missing("The source archive is not found.")
    return {"downloadUrl": upload_url(call, token)}
