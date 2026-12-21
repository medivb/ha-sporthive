"""Competition results from SpeedskatingResults.com.

Uses the site's public JSON API (https://speedskatingresults.com/index.php?p=200),
which is free for non-commercial use provided SpeedskatingResults.com is
credited and linked. The parsing code at the top has no Home Assistant
imports, so it can be unit tested on its own.
"""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from datetime import date, timedelta
import logging
import re
from typing import Any
from urllib.parse import parse_qs, urlsplit

import aiohttp

_LOGGER = logging.getLogger(__name__)

SSR_BASE = "https://speedskatingresults.com"
SSR_API = f"{SSR_BASE}/api/json"
SSR_ATTRIBUTION = "Data provided by SpeedskatingResults.com"
SKATER_URL = f"{SSR_BASE}/index.php?p=18&s={{skater_id}}"
EVENT_URL = f"{SSR_BASE}/index.php?p=2&e={{event_id}}&s={{skater_id}}"

# Results are added after a competition; there is no need to poll often.
SSR_UPDATE_INTERVAL = timedelta(hours=6)
SSR_REQUEST_DELAY_SECONDS = 1.0
_TIMEOUT = aiohttp.ClientTimeout(total=30)

_SKATER_PARAM_RE = re.compile(r"(?:^|[?&])s=(\d{1,10})(?:&|#|$)")


# --- Parsing (no Home Assistant imports) ------------------------------------


def parse_skater_id(text: str | int | None) -> int | None:
    """Return the skater ID from a bare number or a URL containing s=123456."""
    if text is None:
        return None
    text = str(text).strip()
    if not text:
        return None
    if "s=" in text:
        match = _SKATER_PARAM_RE.search(text)
        return int(match.group(1)) if match else None
    return int(text) if text.isdigit() and len(text) <= 10 else None


def parse_time(value: str | None) -> float | None:
    """Convert '55,00', '1.52,55' or '1.02.03,4' to seconds; None for DQ, DNS etc."""
    if not value:
        return None
    value = value.strip()
    main, _, fraction = value.partition(",")
    parts = main.split(".")
    if not all(p.isdigit() for p in parts) or (fraction and not fraction.isdigit()):
        return None
    seconds = 0.0
    for part in parts:
        seconds = seconds * 60 + int(part)
    if fraction:
        seconds += float(f"0.{fraction}")
    return round(seconds, 3)


def season_of(day: str) -> int:
    """Season start year: a season runs from July to June."""
    parsed = date.fromisoformat(day)
    return parsed.year if parsed.month >= 7 else parsed.year - 1


def _https(url: str | None) -> str | None:
    if not url:
        return None
    return "https://" + url.split("://", 1)[1] if url.startswith("http://") else url


def parse_result(distance: int, item: dict[str, Any], skater_id: int) -> dict[str, Any]:
    """Normalise one entry of skater_results.php."""
    url = _https(item.get("link"))
    query = parse_qs(urlsplit(url or "").query)
    event_id = int(query["e"][0]) if query.get("e") else None
    race_id = int(query["r"][0]) if query.get("r") else None
    return {
        "distance": distance,
        "time": item.get("time"),
        "time_s": parse_time(item.get("time")),
        "date": item.get("date"),
        "location": item.get("location"),
        "competition": item.get("name"),
        "event_id": event_id,
        "race_id": race_id,
        "url": url,
        "event_url": EVENT_URL.format(event_id=event_id, skater_id=skater_id)
        if event_id
        else None,
    }


def distances_from(season_bests: dict[str, Any], personal_records: dict[str, Any]) -> list[int]:
    """All distances the skater has results for."""
    distances: set[int] = set()
    for season in season_bests.get("seasons") or []:
        for record in season.get("records") or []:
            if record.get("distance"):
                distances.add(int(record["distance"]))
    for record in personal_records.get("records") or []:
        if record.get("distance"):
            distances.add(int(record["distance"]))
    return sorted(distances)


def summarize_distance(
    distance: int, results: list[dict[str, Any]], today: date
) -> dict[str, Any]:
    """Personal record, season best and history for one distance."""
    timed = [r for r in results if r["time_s"] is not None]
    history = sorted(results, key=lambda r: (r["date"] or "", r["race_id"] or 0), reverse=True)
    best = min(timed, key=lambda r: r["time_s"], default=None)
    current = season_of(today.isoformat())
    this_season = [r for r in timed if r["date"] and season_of(r["date"]) == current]
    season_best = min(this_season, key=lambda r: r["time_s"], default=None)
    return {
        "distance": distance,
        "personal_record": best,
        "season_best": season_best,
        "last_result": history[0] if history else None,
        "results": history,
    }


def group_competitions(results: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Group distance results by competition, newest first."""
    competitions: dict[Any, dict[str, Any]] = {}
    for result in results:
        key = result["event_id"] or (result["competition"], result["date"])
        comp = competitions.setdefault(
            key,
            {
                "event_id": result["event_id"],
                "name": result["competition"],
                "location": result["location"],
                "date": result["date"],
                "url": result["event_url"],
                "results": [],
            },
        )
        if result["date"] and (comp["date"] is None or result["date"] > comp["date"]):
            comp["date"] = result["date"]
        comp["results"].append(result)
    for comp in competitions.values():
        comp["results"].sort(key=lambda r: (r["date"] or "", r["race_id"] or 0))
    return sorted(
        competitions.values(), key=lambda c: (c["date"] or "", c["event_id"] or 0), reverse=True
    )


@dataclass
class CompetitionData:
    """Everything the competition entities show."""

    skater_id: int
    distances: dict[int, dict[str, Any]] = field(default_factory=dict)
    competitions: list[dict[str, Any]] = field(default_factory=list)


def build_competition_data(
    skater_id: int, results_by_distance: dict[int, list[dict[str, Any]]], today: date
) -> CompetitionData:
    """Turn the raw API results into the data the entities use."""
    distances = {
        d: summarize_distance(d, results, today)
        for d, results in sorted(results_by_distance.items())
        if results
    }
    every = [r for results in results_by_distance.values() for r in results]
    return CompetitionData(skater_id, distances, group_competitions(every))


# --- API client ---------------------------------------------------------------


class SpeedskatingResultsError(Exception):
    """SpeedskatingResults.com could not be reached or answered unexpectedly."""


class SpeedskatingResultsClient:
    """Read-only client for the public SpeedskatingResults.com API."""

    def __init__(self, session: aiohttp.ClientSession) -> None:
        self._session = session

    async def _get(self, endpoint: str, **params: Any) -> dict[str, Any]:
        try:
            async with self._session.get(
                f"{SSR_API}/{endpoint}", params=params, timeout=_TIMEOUT
            ) as resp:
                if resp.status != 200:
                    raise SpeedskatingResultsError(f"{endpoint} returned {resp.status}")
                data = await resp.json(content_type=None)
        except (aiohttp.ClientError, TimeoutError, ValueError) as err:
            raise SpeedskatingResultsError(f"{endpoint} failed: {err}") from err
        if not isinstance(data, dict):
            raise SpeedskatingResultsError(f"{endpoint} returned no object")
        return data

    async def async_check_skater(self, skater_id: int) -> bool:
        """True when the API knows this skater ID."""
        data = await self._get("season_bests.php", skater=skater_id, start=0)
        return str(data.get("skater")) == str(skater_id)

    async def async_get_results(self, skater_id: int) -> dict[int, list[dict[str, Any]]]:
        """All results of a skater, per distance (one request per distance)."""
        delay = SSR_REQUEST_DELAY_SECONDS
        season_bests = await self._get("season_bests.php", skater=skater_id, start=0)
        await asyncio.sleep(delay)
        records = await self._get("personal_records.php", skater=skater_id)
        results: dict[int, list[dict[str, Any]]] = {}
        for distance in distances_from(season_bests, records):
            await asyncio.sleep(delay)
            data = await self._get("skater_results.php", skater=skater_id, distance=distance)
            results[distance] = [
                parse_result(distance, item, skater_id) for item in data.get("results") or []
            ]
        return results


# --- Home Assistant coordinator ---------------------------------------------
# Imported here (not at the top) so the parsing code above stays usable
# without Home Assistant installed.

from homeassistant.config_entries import ConfigEntry  # noqa: E402
from homeassistant.core import HomeAssistant  # noqa: E402
from homeassistant.helpers.aiohttp_client import async_get_clientsession  # noqa: E402
from homeassistant.helpers.update_coordinator import (  # noqa: E402
    DataUpdateCoordinator,
    UpdateFailed,
)
from homeassistant.util import dt as dt_util  # noqa: E402


class SpeedskatingResultsCoordinator(DataUpdateCoordinator[CompetitionData]):
    """Polls the competition results of one skater."""

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, skater_id: int) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"speedskatingresults_{skater_id}",
            update_interval=SSR_UPDATE_INTERVAL,
        )
        self.skater_id = skater_id
        self.client = SpeedskatingResultsClient(async_get_clientsession(hass))

    async def _async_update_data(self) -> CompetitionData:
        try:
            results = await self.client.async_get_results(self.skater_id)
        except SpeedskatingResultsError as err:
            raise UpdateFailed(f"Error communicating with SpeedskatingResults.com: {err}") from err
        return build_competition_data(self.skater_id, results, dt_util.now().date())
