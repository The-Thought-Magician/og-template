import json
from collections.abc import Callable
from typing import Any

import httpx
import pytest
from pydantic import ValidationError

from app.insights.source import Snapshot, SourceError
from app.insights.weather import City, weather

PLACES: dict[str, Any] = {
    "results": [
        {"name": "Mumbai", "latitude": 19.07283, "longitude": 72.88261, "country": "India"}
    ],
    "generationtime_ms": 0.247413,
}

FORECAST: dict[str, Any] = {
    "latitude": 19.086115,
    "longitude": 72.85291,
    "timezone": "Asia/Kolkata",
    "daily_units": {
        "time": "iso8601",
        "weather_code": "wmo code",
        "temperature_2m_max": "°C",
        "temperature_2m_min": "°C",
        "precipitation_sum": "mm",
        "precipitation_probability_max": "%",
        "wind_speed_10m_max": "km/h",
    },
    "daily": {
        "time": [
            "2026-12-26",
            "2026-12-27",
            "2026-12-28",
            "2026-12-29",
            "2026-12-30",
            "2026-12-31",
            "2027-01-01",
        ],
        "weather_code": [3, 3, 2, 0, 0, 0, 1],
        "temperature_2m_max": [28.2, 27.0, 28.0, 29.3, 32.9, 33.3, 34.2],
        "temperature_2m_min": [22.2, 21.8, 19.6, 19.0, 21.8, 22.3, 22.9],
        "precipitation_sum": [0.00, 0.00, 0.00, 0.00, 0.00, 0.00, 0.00],
        "precipitation_probability_max": [0, 0, 0, 0, 0, 0, 0],
        "wind_speed_10m_max": [17.1, 19.0, 16.0, 13.4, 11.3, 10.5, 7.8],
    },
}

Handler = Callable[[httpx.Request], httpx.Response]


def answers(places: object = PLACES, forecast: object = FORECAST) -> Handler:
    def handle(request: httpx.Request) -> httpx.Response:
        body = places if request.url.host == "geocoding-api.open-meteo.com" else forecast
        return httpx.Response(200, content=json.dumps(body))

    return handle


async def fetch(handler: Handler, city: str = "Mumbai") -> Snapshot:
    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        return await weather.fetch(client, City(city=city))


async def test_snapshot_has_a_fact_per_day_and_variable() -> None:
    snapshot = await fetch(answers())
    assert snapshot.title == "Weather in Mumbai, India"
    assert snapshot.source_name == "Open-Meteo"
    assert snapshot.source_url == "https://open-meteo.com/"
    assert snapshot.fetched_at.utcoffset() is not None
    assert len(snapshot.facts) == 42
    facts = {fact.key: fact for fact in snapshot.facts}
    assert facts["2026-12-26.weather"].model_dump() == {
        "key": "2026-12-26.weather",
        "label": "Saturday 26 December 2026: weather",
        "value": "Overcast",
        "unit": None,
    }
    assert facts["2027-01-01.high"].model_dump() == {
        "key": "2027-01-01.high",
        "label": "Friday 1 January 2027: highest temperature",
        "value": 34.2,
        "unit": "°C",
    }
    assert facts["2026-12-29.weather"].value == "Clear sky"
    assert facts["2026-12-26.rain_chance"].value == 0
    assert [fact.key for fact in snapshot.facts[:6]] == [
        f"2026-12-26.{name}" for name in ("weather", "high", "low", "rain", "rain_chance", "wind")
    ]


async def test_city_goes_only_into_the_query() -> None:
    urls: list[httpx.URL] = []

    def handle(request: httpx.Request) -> httpx.Response:
        urls.append(request.url)
        return answers()(request)

    await fetch(handle, "  a&count=9/../x  ")
    geocoding, forecast = urls
    assert (geocoding.scheme, geocoding.host, geocoding.path) == (
        "https",
        "geocoding-api.open-meteo.com",
        "/v1/search",
    )
    assert dict(geocoding.params) == {"name": "a&count=9/../x", "count": "1"}
    assert (forecast.scheme, forecast.host, forecast.path) == (
        "https",
        "api.open-meteo.com",
        "/v1/forecast",
    )
    assert dict(forecast.params) == {
        "latitude": "19.07283",
        "longitude": "72.88261",
        "daily": "weather_code,temperature_2m_max,temperature_2m_min,precipitation_sum,"
        "precipitation_probability_max,wind_speed_10m_max",
        "timezone": "auto",
        "forecast_days": "7",
    }


async def test_missing_values_and_unknown_codes_are_left_out() -> None:
    daily = {name: values[:2] for name, values in FORECAST["daily"].items()}
    daily["precipitation_sum"] = [None, 1.5]
    daily["weather_code"] = [42, None]
    snapshot = await fetch(answers(forecast=FORECAST | {"daily": daily}))
    keys = {fact.key for fact in snapshot.facts}
    assert len(keys) == 9
    assert "2026-12-27.rain" in keys
    assert not keys & {"2026-12-26.rain", "2026-12-26.weather", "2026-12-27.weather"}


async def test_a_place_without_a_country() -> None:
    place = {"name": "Nowhere", "latitude": 1.0, "longitude": 2.0}
    snapshot = await fetch(answers(places={"results": [place]}))
    assert snapshot.title == "Weather in Nowhere"


async def test_unknown_city() -> None:
    with pytest.raises(SourceError, match="^No city with that name was found.$"):
        await fetch(answers(places={"generationtime_ms": 0.1}))


async def test_timeout() -> None:
    def handle(request: httpx.Request) -> httpx.Response:
        raise httpx.ReadTimeout("slow", request=request)

    with pytest.raises(SourceError, match="^The weather service took too long to answer.$"):
        await fetch(handle)


def refused(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("refused", request=request)


@pytest.mark.parametrize(
    "handler", [refused, lambda _: httpx.Response(500), lambda _: httpx.Response(302)]
)
async def test_service_failure(handler: Handler) -> None:
    with pytest.raises(SourceError, match="^The weather service could not be reached.$"):
        await fetch(handler)


@pytest.mark.parametrize(
    "handler",
    [
        lambda _: httpx.Response(200, content="<html>"),
        answers(places={"results": [{"name": "Mumbai"}]}),
        answers(forecast={"daily": {}}),
        answers(forecast=FORECAST | {"daily": FORECAST["daily"] | {"precipitation_sum": [1.0]}}),
        answers(forecast=FORECAST | {"daily_units": {}}),
        answers(forecast=FORECAST | {"daily": {name: [] for name in FORECAST["daily"]}}),
        answers(
            forecast=FORECAST
            | {"daily": {name: v[:1] * 2 for name, v in FORECAST["daily"].items()}}
        ),
    ],
)
async def test_malformed_answer(handler: Handler) -> None:
    with pytest.raises(
        SourceError, match="^The weather service sent an answer we could not read.$"
    ):
        await fetch(handler)


@pytest.mark.parametrize("city", ["", "   ", "x" * 101])
def test_city_length(city: str) -> None:
    with pytest.raises(ValidationError):
        City(city=city)


def test_city_is_trimmed_and_described() -> None:
    assert City(city=f" {'x' * 100} ").city == "x" * 100
    assert [field.model_dump() for field in weather.fields] == [
        {"name": "city", "label": "City", "placeholder": "Mumbai"}
    ]
