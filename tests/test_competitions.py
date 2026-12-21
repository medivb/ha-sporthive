"""Tests for the SpeedskatingResults.com competition results."""

from __future__ import annotations

from datetime import date

import pytest

from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant
from homeassistant.data_entry_flow import FlowResultType
from homeassistant.helpers import device_registry as dr

from custom_components.sporthive.competitions import (
    SSR_API,
    build_competition_data,
    parse_result,
    parse_skater_id,
    parse_time,
    season_of,
)
from custom_components.sporthive.const import (
    CONF_EXCLUDED,
    CONF_FAST_LAP_MAX,
    CONF_FLAT_MARGIN,
    CONF_FLAT_MIN_LAPS,
    CONF_SSR_SKATER,
    DOMAIN,
)

from .test_integration import _calls, _entry, _mock_api, _mock_login

SKATER = 123456
BASE = "http://speedskatingresults.com/index.php"

# Example data in the shape of the public API (invented competitions and times).
SEASON_BESTS = {
    "skater": SKATER,
    "seasons": [
        {"start": 2026, "records": [{"distance": 500, "time": "55,00"}, {"distance": 1000, "time": "1.52,55"}]},
        {"start": 2025, "records": [{"distance": 100, "time": "14,67"}, {"distance": 500, "time": "57,27"}]},
    ],
}
PERSONAL_RECORDS = {
    "skater": SKATER,
    "records": [{"distance": 500, "time": "55,00"}, {"distance": 1000, "time": "1.52,55"}],
}
RESULTS = {
    500: [
        {"time": "55,00", "date": "2026-12-13", "location": "Heerenveen (NED)", "name": "Winter Cup",
         "link": f"{BASE}?p=3&e=900&r=10001&s={SKATER}"},
        {"time": "57,27", "date": "2026-03-07", "location": "Haarlem (NED)", "name": "Club Championship",
         "link": f"{BASE}?p=3&e=800&r=10002&s={SKATER}"},
        {"time": "57,65", "date": "2026-10-24", "location": "Haarlem (NED)", "name": "Autumn Race",
         "link": f"{BASE}?p=3&e=850&r=10003&s={SKATER}"},
        {"time": "DQ", "date": "2025-12-12", "location": "Heerenveen (NED)", "name": "Winter Cup",
         "link": f"{BASE}?p=3&e=700&r=10001&s={SKATER}"},
    ],
    1000: [
        {"time": "1.52,55", "date": "2026-12-13", "location": "Heerenveen (NED)", "name": "Winter Cup",
         "link": f"{BASE}?p=3&e=900&r=10005&s={SKATER}"},
    ],
    100: [
        {"time": "14,67", "date": "2025-12-12", "location": "Heerenveen (NED)", "name": "Winter Cup",
         "link": f"{BASE}?p=3&e=700&r=10009&s={SKATER}"},
    ],
}


def _results_by_distance() -> dict[int, list[dict]]:
    return {d: [parse_result(d, item, SKATER) for item in items] for d, items in RESULTS.items()}


@pytest.mark.parametrize(
    ("value", "expected"),
    [("55,00", 55.0), ("1.52,55", 112.55), ("3.22,73", 202.73), ("1.02.03,4", 3723.4),
     ("43", 43.0), ("DQ", None), ("", None), (None, None)],
)
def test_parse_time(value, expected) -> None:
    assert parse_time(value) == expected


@pytest.mark.parametrize(
    ("value", "expected"),
    [("123456", 123456), (" 123456 ", 123456),
     ("https://speedskatingresults.com/index.php?p=18&s=123456", 123456),
     ("https://speedskatingresults.com/index.php?p=3&e=1&r=2&s=654321", 654321),
     ("s=42", 42), ("abc", None), ("", None), (None, None),
     ("https://speedskatingresults.com/index.php?p=18", None)],
)
def test_parse_skater_id(value, expected) -> None:
    assert parse_skater_id(value) == expected


def test_season_of() -> None:
    assert season_of("2026-12-13") == 2026
    assert season_of("2026-03-07") == 2025
    assert season_of("2026-07-01") == 2026


def test_parse_result_links() -> None:
    result = parse_result(500, RESULTS[500][0], SKATER)
    assert result["url"] == f"https://speedskatingresults.com/index.php?p=3&e=900&r=10001&s={SKATER}"
    assert result["event_url"] == f"https://speedskatingresults.com/index.php?p=2&e=900&s={SKATER}"
    assert (result["event_id"], result["race_id"], result["time_s"]) == (900, 10001, 55.0)


def test_build_competition_data() -> None:
    data = build_competition_data(SKATER, _results_by_distance(), date(2026, 12, 21))
    d500 = data.distances[500]
    assert d500["personal_record"]["time_s"] == 55.0
    # Season 2026-2027 holds the 55,00 and the 57,65.
    assert d500["season_best"]["time_s"] == 55.0
    assert d500["last_result"]["date"] == "2026-12-13"
    assert len(d500["results"]) == 4  # the DQ is kept in the history
    assert data.distances[100]["season_best"] is None

    # Competitions newest first, with all distances of that competition.
    names = [(c["name"], c["date"]) for c in data.competitions]
    assert names[0] == ("Winter Cup", "2026-12-13")
    assert len(data.competitions) == 4
    last = data.competitions[0]
    assert [r["distance"] for r in last["results"]] == [500, 1000]
    assert last["url"] == f"https://speedskatingresults.com/index.php?p=2&e=900&s={SKATER}"


def _mock_ssr(aioclient_mock, *, status: int = 200) -> None:
    aioclient_mock.get(f"{SSR_API}/season_bests.php", json=SEASON_BESTS, status=status)
    aioclient_mock.get(f"{SSR_API}/personal_records.php", json=PERSONAL_RECORDS, status=status)
    for distance, items in RESULTS.items():
        aioclient_mock.get(
            f"{SSR_API}/skater_results.php?distance={distance}",
            json={"skater": SKATER, "distance": distance, "results": items},
            status=status,
        )


def _options(**extra) -> dict:
    return {CONF_FAST_LAP_MAX: 70.0, CONF_FLAT_MARGIN: 10.0, CONF_FLAT_MIN_LAPS: 3,
            CONF_EXCLUDED: [], **extra}


async def _setup(hass: HomeAssistant, aioclient_mock, **options):
    _mock_login(aioclient_mock)
    _mock_api(aioclient_mock)
    entry = _entry()
    entry.add_to_hass(hass)
    if options:
        hass.config_entries.async_update_entry(entry, options=_options(**options))
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    return entry


async def test_competition_sensors(hass: HomeAssistant, aioclient_mock) -> None:
    _mock_ssr(aioclient_mock)
    entry = await _setup(hass, aioclient_mock, **{CONF_SSR_SKATER: str(SKATER)})
    assert entry.state is ConfigEntryState.LOADED

    pr = hass.states.get("sensor.speedskatingresults_com_competitions_personal_record_500_m")
    assert pr.state == "55.0"
    assert pr.attributes["time"] == "55,00"
    assert pr.attributes["competition"] == "Winter Cup"
    assert pr.attributes["url"].endswith("p=3&e=900&r=10001&s=123456")
    assert pr.attributes["season_best_s"] == 55.0
    assert pr.attributes["result_count"] == 4
    assert pr.attributes["results"][0]["url"].startswith("https://")
    assert pr.attributes["attribution"] == "Data provided by SpeedskatingResults.com"
    assert hass.states.get("sensor.speedskatingresults_com_competitions_personal_record_100_m").state == "14.67"

    last = hass.states.get("sensor.speedskatingresults_com_competitions_last_competition")
    assert last.state == "Winter Cup"
    assert last.attributes["date"] == "2026-12-13"
    assert [r["distance"] for r in last.attributes["results"]] == [500, 1000]
    assert all(r["url"] for r in last.attributes["results"])
    count = hass.states.get("sensor.speedskatingresults_com_competitions_competitions")
    assert count.state == "4"

    device = dr.async_get(hass).async_get_device({(DOMAIN, f"ssr_{SKATER}")})
    assert device.configuration_url == f"https://speedskatingresults.com/index.php?p=18&s={SKATER}"


async def test_site_down_does_not_block_sporthive(hass: HomeAssistant, aioclient_mock) -> None:
    _mock_ssr(aioclient_mock, status=500)
    entry = await _setup(hass, aioclient_mock, **{CONF_SSR_SKATER: str(SKATER)})
    assert entry.state is ConfigEntryState.LOADED
    assert hass.states.get("sensor.sporthive_kx_00000_last_training_laps").state == "26"
    last = hass.states.get("sensor.speedskatingresults_com_competitions_last_competition")
    assert last.state == "unavailable"


async def test_options_set_and_clear_skater(hass: HomeAssistant, aioclient_mock) -> None:
    _mock_ssr(aioclient_mock)
    entry = await _setup(hass, aioclient_mock)
    assert hass.states.get("sensor.speedskatingresults_com_competitions_last_competition") is None

    # A pasted address works; junk is refused.
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], _options(**{CONF_SSR_SKATER: "not a number"})
    )
    assert result["errors"] == {CONF_SSR_SKATER: "invalid_skater"}
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        _options(**{CONF_SSR_SKATER: f"https://speedskatingresults.com/index.php?p=18&s={SKATER}"}),
    )
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert entry.options[CONF_SSR_SKATER] == str(SKATER)
    assert hass.states.get("sensor.speedskatingresults_com_competitions_last_competition").state == "Winter Cup"

    # Clearing the ID removes the competition device again.
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(result["flow_id"], _options())
    assert result["type"] is FlowResultType.CREATE_ENTRY
    await hass.async_block_till_done()
    assert CONF_SSR_SKATER not in entry.options
    assert dr.async_get(hass).async_get_device({(DOMAIN, f"ssr_{SKATER}")}) is None
    assert hass.states.get("sensor.sporthive_kx_00000_last_training_laps").state == "26"


async def test_options_unknown_skater(hass: HomeAssistant, aioclient_mock) -> None:
    aioclient_mock.get(f"{SSR_API}/season_bests.php", json={"skater": 0, "seasons": []})
    entry = await _setup(hass, aioclient_mock)
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"], _options(**{CONF_SSR_SKATER: "999999"})
    )
    assert result["errors"] == {CONF_SSR_SKATER: "unknown_skater"}
    assert not _calls(aioclient_mock, "get", "skater_results")
