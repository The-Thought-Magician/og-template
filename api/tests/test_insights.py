import pytest
from httpx import ASGITransport, AsyncClient

from app.config import Settings
from app.insights.weather import weather
from app.main import create_app


async def test_routes_exist_only_when_insights_are_enabled(
    client: AsyncClient, settings: Settings
) -> None:
    assert (await client.get("/api/insights/sources")).status_code == 401
    settings.insights_enabled = False
    async with AsyncClient(
        transport=ASGITransport(create_app(settings)), base_url="http://t"
    ) as off:
        for response in (
            await off.get("/api/insights/sources"),
            await off.post("/api/insights", json={}),
            await off.get("/api/insights"),
        ):
            assert response.status_code == 404
            assert response.json() == {"detail": "Not Found"}


@pytest.fixture
async def member(client: AsyncClient) -> AsyncClient:
    body = {"email": "a@example.com", "password": "password1"}
    assert (await client.post("/api/auth/signup", json=body)).status_code == 201
    return client


async def test_sources_are_described_for_the_form(member: AsyncClient) -> None:
    listed = (await member.get("/api/insights/sources")).json()
    assert {
        "id": "weather",
        "name": "Weather",
        "description": weather.description,
        "fields": [{"name": "city", "label": "City", "placeholder": "Mumbai"}],
        "suggestions": weather.suggestions,
        "notice": weather.notice,
    } in listed
