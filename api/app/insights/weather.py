from datetime import UTC, date, datetime
from typing import Annotated

import httpx
from pydantic import BaseModel, StringConstraints
from pydantic import Field as Param

from app.insights.source import Fact, Snapshot, Source, SourceError


class City(BaseModel):
    city: Annotated[
        str,
        StringConstraints(strip_whitespace=True, min_length=1, max_length=100),
        Param(title="City", examples=["Mumbai"]),
    ]


class Place(BaseModel):
    name: str
    latitude: float
    longitude: float
    country: str | None = None


class Places(BaseModel):
    results: list[Place] = []


type Values = list[int | float | None]


class Daily(BaseModel):
    time: list[date]
    weather_code: list[int | None]
    temperature_2m_max: Values
    temperature_2m_min: Values
    precipitation_sum: Values
    precipitation_probability_max: Values
    wind_speed_10m_max: Values


class Units(BaseModel):
    temperature_2m_max: str
    temperature_2m_min: str
    precipitation_sum: str
    precipitation_probability_max: str
    wind_speed_10m_max: str


class Forecast(BaseModel):
    daily: Daily
    daily_units: Units


VARIABLES = {
    "weather_code": ("weather", "weather"),
    "temperature_2m_max": ("high", "highest temperature"),
    "temperature_2m_min": ("low", "lowest temperature"),
    "precipitation_sum": ("rain", "total precipitation"),
    "precipitation_probability_max": ("rain_chance", "chance of precipitation"),
    "wind_speed_10m_max": ("wind", "strongest wind"),
}

CONDITIONS = {
    0: "Clear sky",
    1: "Mainly clear",
    2: "Partly cloudy",
    3: "Overcast",
    45: "Fog",
    48: "Depositing rime fog",
    51: "Light drizzle",
    53: "Moderate drizzle",
    55: "Dense drizzle",
    56: "Light freezing drizzle",
    57: "Dense freezing drizzle",
    61: "Slight rain",
    63: "Moderate rain",
    65: "Heavy rain",
    66: "Light freezing rain",
    67: "Heavy freezing rain",
    71: "Slight snowfall",
    73: "Moderate snowfall",
    75: "Heavy snowfall",
    77: "Snow grains",
    80: "Slight rain showers",
    81: "Moderate rain showers",
    82: "Violent rain showers",
    85: "Slight snow showers",
    86: "Heavy snow showers",
    95: "Thunderstorm",
    96: "Thunderstorm with slight hail",
    99: "Thunderstorm with heavy hail",
}


async def get[T: BaseModel](
    client: httpx.AsyncClient, url: str, params: dict[str, str | float], answer: type[T]
) -> T:
    response = await client.get(url, params=params)
    response.raise_for_status()
    return answer.model_validate_json(response.content)


def facts_from(forecast: Forecast) -> list[Fact]:
    facts: list[Fact] = []
    units = forecast.daily_units.model_dump()
    for variable, (name, title) in VARIABLES.items():
        for day, value in zip(forecast.daily.time, getattr(forecast.daily, variable), strict=True):
            if variable == "weather_code":
                value = CONDITIONS.get(value)
            if value is not None:
                facts.append(
                    Fact(
                        key=f"{day}.{name}",
                        label=f"{day:%A} {day.day} {day:%B %Y}: {title}",
                        value=value,
                        unit=units.get(variable),
                    )
                )
    return sorted(facts, key=lambda fact: fact.key.split(".")[0])


async def fetch(client: httpx.AsyncClient, params: City) -> Snapshot:
    try:
        places = await get(
            client,
            "https://geocoding-api.open-meteo.com/v1/search",
            {"name": params.city, "count": 1},
            Places,
        )
        if not places.results:
            raise SourceError("No city with that name was found.")
        place = places.results[0]
        forecast = await get(
            client,
            "https://api.open-meteo.com/v1/forecast",
            {
                "latitude": place.latitude,
                "longitude": place.longitude,
                "daily": ",".join(VARIABLES),
                "timezone": "auto",
                "forecast_days": 7,
            },
            Forecast,
        )
        facts = facts_from(forecast)
        if not facts:
            raise ValueError("the forecast holds no facts")
        return Snapshot(
            title="Weather in " + ", ".join(filter(None, [place.name, place.country])),
            source_name="Open-Meteo",
            source_url="https://open-meteo.com/",
            fetched_at=datetime.now(UTC),
            facts=facts,
        )
    except httpx.TimeoutException as error:
        raise SourceError("The weather service took too long to answer.") from error
    except httpx.HTTPError as error:
        raise SourceError("The weather service could not be reached.") from error
    except ValueError as error:
        raise SourceError("The weather service sent an answer we could not read.") from error


weather = Source(
    id="weather",
    name="Weather",
    description="The forecast for the next seven days in a city.",
    params=City,
    instructions=(
        "The facts are a daily weather forecast for one place, for seven days. "
        "Each key is a date and a measure. Dates are local to that place. "
        "A forecast can be wrong, more so for later days, so do not present it as certain."
    ),
    suggestions=[
        "Which day is best to be outside?",
        "Will I need an umbrella?",
        "How does the temperature change over the week?",
    ],
    notice="This is a forecast and can change. Check official warnings before you act on it.",
    fetch=fetch,
)
