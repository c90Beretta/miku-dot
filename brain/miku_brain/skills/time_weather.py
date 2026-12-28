"""Time, date, and free Open-Meteo live weather skills (no API key required)."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from zoneinfo import ZoneInfo

import httpx

from ..config import WeatherConfig

DIAS_ES = [
    "lunes",
    "martes",
    "miércoles",
    "jueves",
    "viernes",
    "sábado",
    "domingo",
]

MESES_ES = [
    "enero",
    "febrero",
    "marzo",
    "abril",
    "mayo",
    "junio",
    "julio",
    "agosto",
    "septiembre",
    "octubre",
    "noviembre",
    "diciembre",
]

# WMO Weather interpretation codes in natural Spanish
WMO_WEATHER_ES: dict[int, str] = {
    0: "cielo despejado",
    1: "mayormente despejado",
    2: "parcialmente nublado",
    3: "nublado",
    45: "niebla",
    48: "niebla con escarcha",
    51: "llovizna ligera",
    53: "llovizna moderada",
    55: "llovizna intensa",
    56: "llovizna helada",
    57: "llovizna helada intensa",
    61: "lluvia ligera",
    63: "lluvia moderada",
    65: "lluvia fuerte",
    66: "lluvia helada",
    67: "lluvia helada fuerte",
    71: "nevada ligera",
    73: "nevada moderada",
    75: "nevada fuerte",
    77: "granizo fino",
    80: "chubascos ligeros",
    81: "chubascos moderados",
    82: "chubascos fuertes",
    85: "chubascos de nieve",
    86: "chubascos de nieve fuertes",
    95: "tormenta eléctrica",
    96: "tormenta con granizo ligero",
    99: "tormenta con granizo fuerte",
}


def get_current_time_info(timezone_name: str = "auto") -> dict[str, Any]:
    """Return structured and spoken Spanish time & date."""
    if timezone_name and timezone_name != "auto":
        try:
            now = datetime.now(ZoneInfo(timezone_name))
        except Exception:
            now = datetime.now().astimezone()
    else:
        now = datetime.now().astimezone()

    hour_24 = now.hour
    minute = now.minute
    hour_12 = hour_24 % 12 or 12
    period = "de la madrugada" if hour_24 < 6 else (
        "de la mañana" if hour_24 < 12 else (
            "de la tarde" if hour_24 < 20 else "de la noche"
        )
    )

    if minute == 0:
        time_spoken = f"la una en punto {period}" if hour_12 == 1 else f"las {hour_12} en punto {period}"
    elif minute == 15:
        time_spoken = f"la una y cuarto {period}" if hour_12 == 1 else f"las {hour_12} y cuarto {period}"
    elif minute == 30:
        time_spoken = f"la una y media {period}" if hour_12 == 1 else f"las {hour_12} y media {period}"
    else:
        min_str = f"con {minute} minutos" if minute > 1 else "con un minuto"
        time_spoken = f"la una {min_str} {period}" if hour_12 == 1 else f"las {hour_12} {min_str} {period}"

    day_name = DIAS_ES[now.weekday()]
    month_name = MESES_ES[now.month - 1]
    date_spoken = f"{day_name} {now.day} de {month_name} de {now.year}"

    return {
        "iso": now.isoformat(),
        "time_24": now.strftime("%H:%M"),
        "date": now.strftime("%Y-%m-%d"),
        "timezone": str(now.tzinfo or "local"),
        "spoken_time": f"Son {time_spoken}.",
        "spoken_date": f"Hoy es {date_spoken}.",
        "spoken_full": f"Son {time_spoken}, hoy es {date_spoken}.",
    }


async def fetch_weather(city: str | None, config: WeatherConfig) -> dict[str, Any]:
    """Fetch current weather and today's min/max + rain chance via Open-Meteo (free, no key)."""
    target_city = (city or config.default_city or "Ciudad de Mexico").strip()
    temp_unit = "fahrenheit" if config.units == "imperial" else "celsius"
    unit_label = "grados Fahrenheit" if config.units == "imperial" else "grados"

    async with httpx.AsyncClient(timeout=10.0) as client:
        geo_resp = await client.get(
            "https://geocoding-api.open-meteo.com/v1/search",
            params={"name": target_city, "count": 1, "language": "es", "format": "json"},
        )
        geo_resp.raise_for_status()
        geo_data = geo_resp.json()
        results = geo_data.get("results") or []
        if not results:
            return {
                "ok": False,
                "city": target_city,
                "spoken": f"No encontré la ubicación {target_city} para consultar el clima.",
            }

        loc = results[0]
        lat = loc["latitude"]
        lon = loc["longitude"]
        resolved_name = loc.get("name", target_city)
        admin = loc.get("admin1", "")
        country = loc.get("country", "")
        display_city = f"{resolved_name}, {admin}" if admin and admin != resolved_name else resolved_name

        wx_resp = await client.get(
            "https://api.open-meteo.com/v1/forecast",
            params={
                "latitude": lat,
                "longitude": lon,
                "current": "temperature_2m,apparent_temperature,relative_humidity_2m,weather_code,wind_speed_10m",
                "daily": "temperature_2m_max,temperature_2m_min,precipitation_probability_max",
                "temperature_unit": temp_unit,
                "timezone": "auto",
                "forecast_days": 1,
            },
        )
        wx_resp.raise_for_status()
        wx = wx_resp.json()

    cur = wx.get("current") or {}
    daily = wx.get("daily") or {}
    temp = round(float(cur.get("temperature_2m", 0.0)))
    feels = round(float(cur.get("apparent_temperature", temp)))
    humidity = int(cur.get("relative_humidity_2m", 0))
    wind = round(float(cur.get("wind_speed_10m", 0.0)))
    code = int(cur.get("weather_code", 0))
    condition = WMO_WEATHER_ES.get(code, "condiciones variables")

    t_max = round(float((daily.get("temperature_2m_max") or [temp])[0]))
    t_min = round(float((daily.get("temperature_2m_min") or [temp])[0]))
    rain_prob = int((daily.get("precipitation_probability_max") or [0])[0] or 0)

    rain_part = (
        f" Hay un {rain_prob} por ciento de probabilidad de lluvia."
        if rain_prob >= 20
        else " Baja probabilidad de lluvia."
    )
    spoken = (
        f"En {resolved_name} hace {temp} {unit_label} con {condition}, "
        f"sensación térmica de {feels}. Hoy la máxima será de {t_max} y la mínima de {t_min}.{rain_part}"
    )

    return {
        "ok": True,
        "city": display_city,
        "country": country,
        "temperature": temp,
        "feels_like": feels,
        "humidity": humidity,
        "wind_kmh": wind,
        "condition": condition,
        "temp_max": t_max,
        "temp_min": t_min,
        "rain_probability": rain_prob,
        "units": config.units,
        "spoken": spoken,
    }
