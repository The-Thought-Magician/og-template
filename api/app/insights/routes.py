from fastapi import APIRouter
from pydantic import BaseModel

from app.auth import CurrentUser
from app.insights.source import Field
from app.insights.sources import SOURCES

router = APIRouter(prefix="/api/insights")


class SourceInfo(BaseModel):
    id: str
    name: str
    description: str
    fields: list[Field]
    suggestions: list[str]
    notice: str | None


@router.get("/sources")
async def list_sources(user: CurrentUser) -> list[SourceInfo]:
    return [SourceInfo.model_validate(source, from_attributes=True) for source in SOURCES.values()]
