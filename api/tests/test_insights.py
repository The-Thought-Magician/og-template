from httpx import ASGITransport, AsyncClient

from app.config import Settings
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
