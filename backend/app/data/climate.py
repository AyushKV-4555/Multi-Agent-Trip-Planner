"""Build monthly climate normals per city from 5 years of Open-Meteo history.

Run once (`python -m app.cli fetch-climate`); the output JSON is committed so seeding works
offline. The planner uses these when a trip is beyond the 16-day forecast horizon.
"""

import asyncio
import datetime as dt
import json
from collections import defaultdict
from importlib import resources
from pathlib import Path
from statistics import fmean

import httpx

from app.config import get_settings
from app.data.generator.reference import load_reference

YEARS = (2020, 2024)
# Open-Meteo's free tier weights long history requests as many calls; stay well under it.
PAUSE_BETWEEN_CITIES_S = 7
DAILY_VARS = "temperature_2m_max,temperature_2m_min,precipitation_sum,snowfall_sum"


async def _fetch_city(client: httpx.AsyncClient, url: str, lat: float, lon: float) -> dict:
    params = {
        "latitude": lat, "longitude": lon,
        "start_date": f"{YEARS[0]}-01-01", "end_date": f"{YEARS[1]}-12-31",
        "daily": DAILY_VARS, "timezone": "Asia/Kolkata",
    }
    for attempt in range(5):
        try:
            resp = await client.get(url, params=params)
            if resp.status_code == 429:
                print("    rate limited, waiting 65s")
                await asyncio.sleep(65)
                continue
            resp.raise_for_status()
            return resp.json()["daily"]
        except (httpx.HTTPError, KeyError):
            if attempt == 4:
                raise
            await asyncio.sleep(2 ** attempt * 2)
    raise RuntimeError("unreachable")


def _normals(daily: dict) -> list[dict]:
    buckets: dict[int, dict[str, list[float]]] = defaultdict(lambda: defaultdict(list))
    for i, day in enumerate(daily["time"]):
        month = dt.date.fromisoformat(day).month
        values = {k: daily[k][i] for k in DAILY_VARS.split(",")}
        if any(v is None for v in values.values()):
            continue
        b = buckets[month]
        b["tmax"].append(values["temperature_2m_max"])
        b["tmin"].append(values["temperature_2m_min"])
        b["rain"].append(values["precipitation_sum"])
        b["snow"].append(values["snowfall_sum"])
    out = []
    for month in range(1, 13):
        b = buckets[month]
        out.append({
            "month": month,
            "temp_max_c": round(fmean(b["tmax"]), 1),
            "temp_min_c": round(fmean(b["tmin"]), 1),
            "precipitation_mm": round(fmean(b["rain"]), 2),
            "rainy_day_fraction": round(sum(r >= 1.0 for r in b["rain"]) / len(b["rain"]), 2),
            "snow_day_fraction": round(sum(s >= 0.5 for s in b["snow"]) / len(b["snow"]), 2),
        })
    return out


async def build_climate_normals(output: Path | None = None) -> Path:
    """Fetch normals for every city. Resumable: cities already in the output are skipped."""
    settings = get_settings()
    ref = load_reference()
    output = output or Path(str(resources.files("app.data.reference"))) / "climate_normals.json"
    results: dict[str, list[dict]] = {}
    if output.exists():
        results = json.loads(output.read_text(encoding="utf-8")).get("cities", {})

    def save() -> None:
        payload = {
            "_source": f"Open-Meteo historical archive, {YEARS[0]}-{YEARS[1]} daily means",
            "cities": dict(sorted(results.items())),
        }
        output.write_text(json.dumps(payload, indent=1), encoding="utf-8")

    async with httpx.AsyncClient(timeout=60) as client:
        todo = [c for c in ref.cities if c.id not in results]
        for i, city in enumerate(todo):
            daily = await _fetch_city(client, settings.open_meteo_archive_url, city.lat, city.lon)
            results[city.id] = _normals(daily)
            save()
            print(f"  {city.name}: ok ({len(results)}/{len(ref.cities)})")
            if i < len(todo) - 1:
                await asyncio.sleep(PAUSE_BETWEEN_CITIES_S)
    return output
