from fastapi import APIRouter

from app.auth import CurrentUser

router = APIRouter(prefix="/api/insights")


@router.get("/sources")
async def list_sources(user: CurrentUser) -> list[str]:
    return []
