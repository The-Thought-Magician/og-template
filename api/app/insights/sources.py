from typing import Any

from app.insights.source import Source
from app.insights.weather import weather

SOURCES: dict[str, Source[Any]] = {source.id: source for source in [weather]}
