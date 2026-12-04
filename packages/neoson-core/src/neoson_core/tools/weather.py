"""Ferramenta `weather_forecast`: tempo agora e previsão diária (Open-Meteo, sem chave).

O lugar é fixo, vindo da configuração local: o modelo não escolhe coordenadas e
nada da conversa vai para o serviço, só a latitude/longitude configuradas.
"""

import time
from collections.abc import Callable
from datetime import date

import httpx2
from pydantic import BaseModel, ConfigDict, Field

from neoson_core.engine.tools import RiskLevel, ToolContext
from neoson_core.tools.registry import Tool, ToolOutput

URL = "https://api.open-meteo.com/v1/forecast"
CACHE_SECONDS = 600
WEEKDAYS = ("Segunda", "Terça", "Quarta", "Quinta", "Sexta", "Sábado", "Domingo")
# Códigos WMO do Open-Meteo; os de neve ficam no texto genérico.
CONDITIONS = {
    0: "céu limpo",
    1: "predominantemente limpo",
    2: "parcialmente nublado",
    3: "nublado",
    45: "neblina",
    48: "neblina",
    51: "garoa fraca",
    53: "garoa",
    55: "garoa forte",
    61: "chuva fraca",
    63: "chuva",
    65: "chuva forte",
    80: "pancadas de chuva fracas",
    81: "pancadas de chuva",
    82: "pancadas de chuva fortes",
    95: "trovoada",
    96: "trovoada com granizo",
    99: "trovoada com granizo",
}


class _Current(BaseModel):
    temperature_2m: float
    apparent_temperature: float
    weather_code: int
    wind_speed_10m: float


class _Daily(BaseModel):
    time: list[date]
    weather_code: list[int]
    temperature_2m_min: list[float]
    temperature_2m_max: list[float]
    precipitation_probability_max: list[int | None]
    precipitation_sum: list[float | None]


class _Forecast(BaseModel):
    current: _Current
    daily: _Daily


class WeatherArguments(BaseModel):
    model_config = ConfigDict(extra="forbid")

    days: int = Field(
        default=2, ge=1, le=7, description="Dias a partir de hoje (1 = só hoje)."
    )


class WeatherForecast(Tool[WeatherArguments]):
    name = "weather_forecast"
    description = (
        "Tempo agora e previsão diária (condição, mínima, máxima e chance de chuva) "
        "no local do usuário, que é fixo na configuração. Use para perguntas sobre "
        "tempo, clima, chuva, frio ou calor de hoje ou dos próximos dias."
    )
    risk = RiskLevel.READ
    arguments = WeatherArguments

    def __init__(
        self,
        latitude: float,
        longitude: float,
        timezone: str,
        place: str | None = None,
        *,
        client: httpx2.AsyncClient | None = None,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self._params: dict[str, str | float | int] = {
            "latitude": latitude,
            "longitude": longitude,
            "timezone": timezone,
            "forecast_days": 7,
            "current": "temperature_2m,apparent_temperature,weather_code,"
            "wind_speed_10m",
            "daily": "weather_code,temperature_2m_min,temperature_2m_max,"
            "precipitation_probability_max,precipitation_sum",
        }
        self._where = f"Agora em {place}" if place else "Agora"
        self._client = client or httpx2.AsyncClient(timeout=8, trust_env=False)
        self._clock = clock
        self._cached: tuple[float, _Forecast] | None = None

    async def run(
        self, arguments: WeatherArguments, context: ToolContext
    ) -> ToolOutput:
        forecast = await self._forecast()
        now, daily = forecast.current, forecast.daily
        lines = [
            f"{self._where}: {now.temperature_2m:.0f} °C (sensação "
            f"{now.apparent_temperature:.0f} °C), {_condition(now.weather_code)}, "
            f"vento {now.wind_speed_10m:.0f} km/h."
        ]
        for i, day in enumerate(daily.time[: arguments.days]):
            name = ("Hoje", "Amanhã")[i] if i < 2 else WEEKDAYS[day.weekday()]
            rain = daily.precipitation_probability_max[i]
            total = daily.precipitation_sum[i]
            lines.append(
                f"{name} ({day:%d/%m}): {_condition(daily.weather_code[i])}, "
                f"mín {daily.temperature_2m_min[i]:.0f} °C, "
                f"máx {daily.temperature_2m_max[i]:.0f} °C"
                + (f", chuva {rain}%" if rain is not None else "")
                + (f", {total:.0f} mm" if total is not None and total >= 1 else "")
                + "."
            )
        return ToolOutput(summary=" ".join(lines) + " Fonte: Open-Meteo.")

    async def _forecast(self) -> _Forecast:
        now = self._clock()
        if self._cached is not None and now - self._cached[0] < CACHE_SECONDS:
            return self._cached[1]
        response = await self._client.get(URL, params=self._params)
        response.raise_for_status()
        forecast = _Forecast.model_validate_json(response.content)
        self._cached = (now, forecast)
        return forecast


def _condition(code: int) -> str:
    return CONDITIONS.get(code, "condição não identificada")
