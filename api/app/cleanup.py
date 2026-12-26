"""The leftover file cleanup of app/files.py as a background job."""

from app.files import clean
from app.jobs import Services, job
from app.platforms import connect
from app.platforms.storage import Storage

CLEAN = "clean-files"


@job(CLEAN)
async def clean_files(services: Services, data: dict[str, object]) -> None:
    name = services.settings.storage_provider or ""
    storage = connect("storage", name, services.http, Storage)
    if await clean(services.sessions, storage):
        raise RuntimeError("Some objects could not be deleted.")
