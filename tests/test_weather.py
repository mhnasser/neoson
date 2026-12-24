import asyncio
import os
from datetime import UTC, datetime
from pathlib import Path
from typing import Any
from uuid import uuid4

import httpx2
import pytest

from neoson_core.engine import ToolCall, ToolResultStatus
from neoson_core.engine.tools import ToolContext
from neoson_core.infrastructure.config import ConfigError, load_settings
from neoson_core.memory.curated import SqliteCuratedMemory
from neoson_core.tools.registry import ToolRegistry
from neoson_core.tools.weather import CACHE_SECONDS, WeatherArguments, WeatherForecast
from neoson_gateway.composition import TOOL_NAMES, build_tools
from neoson_gateway.routing_runtime import runtime_hash

CONTEXT = ToolContext(run_id=uuid4(), session_id=uuid4())
# Coordenadas fictícias (meio do oceano): nenhum lugar real nos testes.
LAT, LON = -10.0, -30.0
FORECAST: dict[str, Any] = {
    "current": {
        "temperature_2m": 23.6,
        "apparent_temperature": 24.2,
        "weather_code": 2,
        "wind_speed_10m": 9.8,
    },
    "daily": {
        "time": ["2026-12-04", "2026-12-05", "2026-12-06"],
        "weather_code": [61, 3, 42],
        "temperature_2m_min": [17.9, 18.4, 16.0],
        "temperature_2m_max": [27.2, 25.0, 22.1],
        "precipitation_probability_max": [80, 10, None],
        "precipitation_sum": [6.4, 0.2, None],
    },
}


class Http:
    def __init__(self, status: int = 200) -> None:
        self.requests: list[httpx2.Request] = []
        self.status = status
        self.client = httpx2.AsyncClient(transport=httpx2.MockTransport(self.handle))

    def handle(self, request: httpx2.Request) -> httpx2.Response:
        self.requests.append(request)
        return httpx2.Response(self.status, json=FORECAST)


def tool(http: Http, now: list[float] | None = None) -> WeatherForecast:
    clock = now or [0.0]
    return WeatherForecast(
        LAT,
        LON,
        "America/Sao_Paulo",
        "Cidade Fictícia",
        client=http.client,
        clock=lambda: clock[0],
    )


def test_summary_has_current_conditions_and_requested_days() -> None:
    http = Http()
    output = asyncio.run(tool(http).run(WeatherArguments(days=3), CONTEXT))

    assert output.summary == (
        "Agora em Cidade Fictícia: 24 °C (sensação 24 °C), parcialmente nublado, "
        "vento 10 km/h. Hoje (04/12): chuva fraca, mín 18 °C, máx 27 °C, chuva 80%, "
        "6 mm. Amanhã (05/12): nublado, mín 18 °C, máx 25 °C, chuva 10%. "
        "Domingo (06/12): condição não identificada, mín 16 °C, máx 22 °C. "
        "Fonte: Open-Meteo."
    )
    (request,) = http.requests
    assert request.url.host == "api.open-meteo.com"
    params = request.url.params
    assert (params["latitude"], params["longitude"]) == ("-10.0", "-30.0")
    assert params["timezone"] == "America/Sao_Paulo"


def test_forecast_is_cached_for_a_few_minutes() -> None:
    http, now = Http(), [100.0]
    weather = tool(http, now)

    asyncio.run(weather.run(WeatherArguments(days=1), CONTEXT))
    now[0] += CACHE_SECONDS - 1
    asyncio.run(weather.run(WeatherArguments(), CONTEXT))
    assert len(http.requests) == 1
    now[0] += 2
    asyncio.run(weather.run(WeatherArguments(), CONTEXT))
    assert len(http.requests) == 2


def test_service_failure_becomes_a_safe_tool_error() -> None:
    registry = ToolRegistry([tool(Http(status=503))])
    call = ToolCall(id="w1", name="weather_forecast", arguments={"days": 2})

    result = asyncio.run(registry.execute(call, CONTEXT))

    assert result.status is ToolResultStatus.ERROR
    assert "Open-Meteo" not in result.summary


def test_days_are_bounded_and_extra_arguments_rejected() -> None:
    with pytest.raises(ValueError):
        WeatherArguments(days=8)
    with pytest.raises(ValueError):
        WeatherArguments.model_validate({"days": 1, "latitude": 0})


def test_composition_registers_weather_only_with_both_coordinates(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    for name in list(os.environ):
        if name.upper().startswith("NEOSON_") or name.upper() == "OPENAI_API_KEY":
            monkeypatch.delenv(name)
    monkeypatch.chdir(tmp_path)
    monkeypatch.setenv("OPENAI_API_KEY", "chave-ficticia")
    monkeypatch.setenv("NEOSON_LLM_MODEL", "modelo-x")
    monkeypatch.setenv("NEOSON_DB_PATH", str(tmp_path / "neoson.db"))
    monkeypatch.setenv(
        "NEOSON_WEB_FETCH_ENABLED", "false"
    )  # opcional, ligada por padrão

    def names() -> tuple[set[str], str]:
        settings = load_settings(env_file=None)
        memory = SqliteCuratedMemory(settings.db_path)
        tools = build_tools(settings, memory, lambda: datetime.now(UTC))
        return {s.name for s in tools.specs()}, runtime_hash(settings)

    plain, before = names()
    assert plain == set(TOOL_NAMES)
    monkeypatch.setenv("NEOSON_WEATHER_LATITUDE", str(LAT))
    with pytest.raises(ConfigError, match="NEOSON_WEATHER_LONGITUDE"):
        names()
    monkeypatch.setenv("NEOSON_WEATHER_LONGITUDE", str(LON))
    enabled, after = names()
    assert enabled == set(TOOL_NAMES) | {"weather_forecast"} and after != before
    monkeypatch.setenv("NEOSON_WEATHER_LATITUDE", "-91")
    with pytest.raises(ConfigError, match="NEOSON_WEATHER_LATITUDE"):
        load_settings(env_file=None)
