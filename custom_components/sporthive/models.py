"""Parsing and aggregation of Sporthive practice data.

This module has no Home Assistant imports, so it can be unit tested on its own.
"""

from __future__ import annotations

from collections import deque
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
import re
from typing import Any

_ACTIVITY_ID_RE = re.compile(r"(?:practice/)?(\d{6,})")


def parse_activity_id(text: str | int | None) -> int | None:
    """Return the activity ID from a Sporthive URL or a bare number."""
    if text is None:
        return None
    match = _ACTIVITY_ID_RE.search(str(text).strip())
    return int(match.group(1)) if match else None


def clean_token(token: str) -> str:
    """Strip whitespace and an optional 'Bearer ' prefix from a pasted token."""
    token = token.strip()
    if token.lower().startswith("bearer "):
        token = token[7:].strip()
    return token


def parse_duration(value: str | float | int | None) -> float | None:
    """Convert '40.762', '1:40.333' or '1:02:03.456' to seconds."""
    if value is None or value == "":
        return None
    if isinstance(value, (int, float)):
        return float(value)
    negative = value.startswith("-")
    parts = value.lstrip("-").split(":")
    try:
        seconds = 0.0
        for part in parts:
            seconds = seconds * 60 + float(part)
    except ValueError:
        return None
    return -seconds if negative else seconds


def _kph(speed: dict[str, Any] | None) -> float | None:
    if not speed or speed.get("kph") is None:
        return None
    return round(float(speed["kph"]), 3)


def related_activity_ids(activity: dict[str, Any]) -> list[int]:
    """Return the activity IDs listed in an activity response (including itself)."""
    ids: list[int] = []
    if activity.get("id") is not None:
        ids.append(int(activity["id"]))
    dto = activity.get("practiceSessionsDto") or {}
    for item in dto.get("locations") or []:
        if item.get("id") is not None and int(item["id"]) not in ids:
            ids.append(int(item["id"]))
    return ids


def summarize_activity(activity: dict[str, Any], sessions: dict[str, Any]) -> dict[str, Any]:
    """Build a compact, JSON-serialisable summary of one activity.

    Personal fields in the API response (chip label, user and account IDs)
    are deliberately not copied.
    """
    location = activity.get("location") or {}
    stats = sessions.get("stats") or {}
    session_list = sessions.get("sessions") or []

    track_length = location.get("trackLength")
    if not track_length:
        sections = location.get("sections") or sessions.get("sections") or []
        track_length = sum(s.get("length") or 0 for s in sections) or None

    laps = [lap for session in session_list for lap in session.get("laps") or []]
    lap_count = stats.get("lapCount")
    if lap_count is None:
        lap_count = len(laps)

    distance_km = round(lap_count * track_length / 1000, 3) if track_length else None

    best = sessions.get("bestLap") or {}
    best_lap_s = parse_duration(stats.get("fastestTime")) or parse_duration(best.get("duration"))

    # When were the best lap and the fastest lap driven?
    timed = [
        (parse_duration(lap.get("duration")), _kph(lap.get("speed")), lap.get("dateTimeStart"))
        for lap in laps
    ]
    best_lap_at = min(
        (t for t in timed if t[0] is not None), key=lambda t: t[0], default=(None, None, None)
    )[2]
    fastest_at = max(
        (t for t in timed if t[1] is not None), key=lambda t: t[1], default=(None, None, None)
    )[2]

    return {
        "id": int(activity["id"]),
        "start": activity.get("startTime"),
        "end": activity.get("endTime"),
        "location": location.get("name"),
        "location_id": location.get("id"),
        "sport": location.get("sport"),
        "country": location.get("country"),
        "track_length_m": track_length,
        "session_count": len(session_list),
        "lap_count": lap_count,
        "distance_km": distance_km,
        "best_lap_s": best_lap_s,
        "best_lap_speed_kph": _kph(best.get("speed")),
        "best_lap_at": best_lap_at or activity.get("startTime"),
        "fastest_speed_at": fastest_at or activity.get("startTime"),
        "average_lap_s": parse_duration(stats.get("averageTime")),
        "median_lap_s": parse_duration(stats.get("medianTime")),
        "total_time_s": parse_duration(stats.get("totalTrainingTime")),
        "active_time_s": parse_duration(stats.get("activeTrainingTime")),
        "average_speed_kph": _kph(stats.get("averageSpeed")),
        "fastest_speed_kph": _kph(stats.get("fastestSpeed")),
    }


def lap_times(sessions: dict[str, Any]) -> list[dict[str, Any]]:
    """Return every lap of an activity, in order, with start and end time."""
    result: list[dict[str, Any]] = []
    for session in sessions.get("sessions") or []:
        for lap in session.get("laps") or []:
            result.append(
                _lap(
                    session.get("id"),
                    lap.get("nr"),
                    lap.get("dateTimeStart"),
                    parse_duration(lap.get("duration")),
                    _kph(lap.get("speed")),
                    lap.get("status"),
                )
            )
    return result


def _lap(
    session: Any,
    number: Any,
    start: str | None,
    duration_s: float | None,
    speed_kph: float | None,
    status: str | None,
) -> dict[str, Any]:
    end = None
    if start and duration_s is not None:
        end = (datetime.fromisoformat(start) + timedelta(seconds=duration_s)).isoformat(
            timespec="milliseconds"
        )
    return {
        "session": session,
        "lap": number,
        "start": start,
        "end": end,
        "duration_s": duration_s,
        "speed_kph": speed_kph,
        "status": status,
    }


# Laps are stored as compact rows; the end time is derived when unpacking.
LAP_COLUMNS = ("session", "lap", "start", "duration_s", "speed_kph", "status")


def pack_laps(laps: Iterable[dict[str, Any]]) -> list[list[Any]]:
    """Turn lap dictionaries into compact rows for storage."""
    return [[lap.get(column) for column in LAP_COLUMNS] for lap in laps]


def unpack_laps(rows: Iterable[list[Any]]) -> list[dict[str, Any]]:
    """Turn stored rows back into lap dictionaries (see lap_times)."""
    return [_lap(*row) for row in rows]


# --- Fast laps and flat streaks -------------------------------------------


@dataclass(frozen=True)
class LapSettings:
    """Thresholds for fast laps and flat streaks."""

    fast_lap_max_s: float = 70.0
    flat_margin_s: float = 10.0
    flat_min_laps: int = 3


def _is_fast(lap: dict[str, Any], settings: LapSettings) -> bool:
    duration = lap.get("duration_s")
    return duration is not None and duration < settings.fast_lap_max_s


def _longest_window(durations: list[float], margin: float) -> tuple[int, int]:
    """Longest run (first one on ties) whose slowest and fastest lap differ <= margin.

    Returns (start, end) as an inclusive index range.
    """
    best = (0, 0)
    left = 0
    max_q: deque[int] = deque()
    min_q: deque[int] = deque()
    for right, value in enumerate(durations):
        while max_q and durations[max_q[-1]] <= value:
            max_q.pop()
        max_q.append(right)
        while min_q and durations[min_q[-1]] >= value:
            min_q.pop()
        min_q.append(right)
        while durations[max_q[0]] - durations[min_q[0]] > margin + 1e-9:
            left += 1
            if max_q[0] < left:
                max_q.popleft()
            if min_q[0] < left:
                min_q.popleft()
        if right - left > best[1] - best[0]:
            best = (left, right)
    return best


def flat_streaks(laps: list[dict[str, Any]], settings: LapSettings) -> list[dict[str, Any]]:
    """Find flat streaks: consecutive fast laps within a small margin.

    A streak is a run of consecutive laps in one session, all faster than
    ``fast_lap_max_s``, where the slowest and the fastest lap differ by at
    most ``flat_margin_s``, with at least ``flat_min_laps`` laps. A slower lap
    or a new session ends a streak. Streaks do not overlap: the longest one
    is taken first, then the longest in the remaining laps, and so on.
    Lap indexes in the result refer to positions in ``laps``.
    """
    # Runs of consecutive fast laps within one session.
    segments: list[list[int]] = []
    current: list[int] = []
    previous_session: Any = object()
    for index, lap in enumerate(laps):
        fast = _is_fast(lap, settings)
        if current and (not fast or lap.get("session") != previous_session):
            segments.append(current)
            current = []
        if fast:
            current.append(index)
        previous_session = lap.get("session")
    if current:
        segments.append(current)

    minimum = max(2, settings.flat_min_laps)
    found: list[tuple[int, int]] = []
    todo = [segment for segment in segments if len(segment) >= minimum]
    while todo:
        segment = todo.pop()
        durations = [laps[i]["duration_s"] for i in segment]
        start, end = _longest_window(durations, settings.flat_margin_s)
        if end - start + 1 < minimum:
            continue
        found.append((segment[start], segment[end]))
        for part in (segment[:start], segment[end + 1 :]):
            if len(part) >= minimum:
                todo.append(part)

    streaks: list[dict[str, Any]] = []
    for number, (first, last) in enumerate(sorted(found), start=1):
        durations = [laps[i]["duration_s"] for i in range(first, last + 1)]
        streaks.append(
            {
                "streak": number,
                "first_lap": first + 1,
                "last_lap": last + 1,
                "laps": last - first + 1,
                "session": laps[first].get("session"),
                "start": laps[first].get("start"),
                "end": laps[last].get("end"),
                "duration_s": round(sum(durations), 3),
                "fastest_s": min(durations),
                "slowest_s": max(durations),
                "spread_s": round(max(durations) - min(durations), 3),
                "average_s": round(sum(durations) / len(durations), 3),
            }
        )
    return streaks


def analyse_laps(laps: list[dict[str, Any]] | None, settings: LapSettings) -> dict[str, Any]:
    """Fast-lap and flat-streak figures for one activity.

    Returns None values when the laps of the activity are not known yet.
    """
    if not laps:
        return {
            "fast_lap_count": None,
            "fast_lap_average_s": None,
            "flat_streak_count": None,
            "flat_streak_lap_count": None,
            "longest_flat_streak_laps": None,
            "longest_flat_streak_s": None,
            "longest_flat_streak_at": None,
        }
    fast = [lap["duration_s"] for lap in laps if _is_fast(lap, settings)]
    streaks = flat_streaks(laps, settings)
    longest = max(streaks, key=lambda s: (s["laps"], -s["first_lap"]), default=None)
    return {
        "fast_lap_count": len(fast),
        "fast_lap_average_s": round(sum(fast) / len(fast), 3) if fast else None,
        "flat_streak_count": len(streaks),
        "flat_streak_lap_count": sum(s["laps"] for s in streaks),
        "longest_flat_streak_laps": longest["laps"] if longest else 0,
        "longest_flat_streak_s": longest["duration_s"] if longest else None,
        "longest_flat_streak_at": longest["start"] if longest else None,
    }


def annotate_laps(
    laps: list[dict[str, Any]], settings: LapSettings
) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
    """Laps with their position, time since the first lap, fast flag and streak.

    Returns (laps, streaks). Intended for charts, e.g. the ApexCharts card.
    """
    streaks = flat_streaks(laps, settings)
    streak_of: dict[int, int] = {}
    for streak in streaks:
        for position in range(streak["first_lap"], streak["last_lap"] + 1):
            streak_of[position] = streak["streak"]
    first_start = next((lap["start"] for lap in laps if lap.get("start")), None)
    origin = datetime.fromisoformat(first_start) if first_start else None
    result: list[dict[str, Any]] = []
    for position, lap in enumerate(laps, start=1):
        offset = None
        if origin and lap.get("start"):
            offset = round((datetime.fromisoformat(lap["start"]) - origin).total_seconds(), 3)
        result.append(
            {
                "index": position,
                **lap,
                "offset_s": offset,
                "fast": _is_fast(lap, settings),
                "streak": streak_of.get(position),
            }
        )
    return result, streaks


def activity_start(summary: dict[str, Any]) -> datetime:
    """Return the activity start as an aware UTC datetime."""
    return datetime.fromisoformat(summary["start"]).astimezone(UTC)


def _sort_start(summary: dict[str, Any]) -> datetime:
    """Sort key that also accepts activities without a start time."""
    return activity_start(summary) if summary.get("start") else datetime.min.replace(tzinfo=UTC)


# --- Long-term statistics -------------------------------------------------


@dataclass(frozen=True)
class StatDef:
    """Definition of one external long-term statistic."""

    key: str
    name: str
    unit: str | None
    kind: str  # "mean" or "sum"
    value: Callable[[dict[str, Any]], float | None]


STAT_DEFS: tuple[StatDef, ...] = (
    StatDef("best_lap", "Best lap", "s", "mean", lambda a: a.get("best_lap_s")),
    StatDef("average_lap", "Average lap", "s", "mean", lambda a: a.get("average_lap_s")),
    StatDef("median_lap", "Median lap", "s", "mean", lambda a: a.get("median_lap_s")),
    StatDef("fastest_speed", "Fastest speed", "km/h", "mean", lambda a: a.get("fastest_speed_kph")),
    StatDef("laps", "Laps", None, "sum", lambda a: a.get("lap_count")),
    StatDef("distance", "Distance", "km", "sum", lambda a: a.get("distance_km")),
    StatDef(
        "active_time",
        "Active training time",
        "min",
        "sum",
        lambda a: None if a.get("active_time_s") is None else round(a["active_time_s"] / 60, 2),
    ),
    StatDef("fast_laps", "Fast laps", None, "sum", lambda a: a.get("fast_lap_count")),
    StatDef("flat_streaks", "Flat streaks", None, "sum", lambda a: a.get("flat_streak_count")),
    StatDef(
        "longest_flat_streak",
        "Longest flat streak",
        None,
        "mean",
        lambda a: a.get("longest_flat_streak_laps"),
    ),
)


@dataclass(frozen=True)
class StatSeries:
    """One external statistic with its rows."""

    statistic_id: str
    name: str
    unit: str | None
    kind: str
    rows: list[dict[str, Any]]


_SPORT_ICONS = {
    "iceskating": "mdi:skate",
    "inlineskating": "mdi:roller-skate",
    "cycling": "mdi:bike",
    "running": "mdi:run",
    "athletics": "mdi:run",
    "karting": "mdi:go-kart",
    "motorsport": "mdi:racing-helmet",
}


def sport_name(sport: str | None) -> str | None:
    """Turn 'IceSkating' into 'Ice skating'."""
    if not sport:
        return None
    words = re.sub(r"(?<=[a-z])(?=[A-Z])", " ", sport).split()
    return " ".join([words[0].capitalize(), *(w.lower() for w in words[1:])])


def sport_icon(sport: str | None) -> str:
    """Return a Material Design icon for a sport."""
    return _SPORT_ICONS.get((sport or "").lower().replace(" ", ""), "mdi:trophy-variant-outline")


def location_label(summary: dict[str, Any]) -> str:
    """Return e.g. 'IJsbaan Haarlem Scoreboard (IceSkating)'."""
    name = summary.get("location") or f"Location {summary.get('location_id')}"
    return f"{name} ({summary['sport']})" if summary.get("sport") else name


def statistic_series(
    domain: str, chip_code: str, summaries: Iterable[dict[str, Any]]
) -> list[StatSeries]:
    """Build all statistics: per location (all values) and overall totals (sums).

    Lap times and speeds are only comparable on the same track, so they are
    kept per location. Laps, distance and training time also get an overall
    total across locations.
    """
    summaries = list(summaries)
    slug = chip_slug(chip_code)
    series: list[StatSeries] = []

    totals = build_statistic_rows(summaries)
    for definition in STAT_DEFS:
        if definition.kind == "sum":
            series.append(
                StatSeries(
                    f"{domain}:{slug}_{definition.key}",
                    f"Sporthive {chip_code} {definition.name}",
                    definition.unit,
                    definition.kind,
                    totals[definition.key],
                )
            )

    by_location: dict[Any, list[dict[str, Any]]] = {}
    for summary in summaries:
        by_location.setdefault(summary.get("location_id") or 0, []).append(summary)
    for location_id, items in sorted(by_location.items(), key=lambda kv: str(kv[0])):
        label = location_label(items[-1])
        rows = build_statistic_rows(items)
        for definition in STAT_DEFS:
            series.append(
                StatSeries(
                    f"{domain}:{slug}_loc{location_id}_{definition.key}",
                    f"Sporthive {chip_code} {label} {definition.name}",
                    definition.unit,
                    definition.kind,
                    rows[definition.key],
                )
            )
    return series


def legacy_statistic_ids(domain: str, chip_code: str) -> list[str]:
    """Combined per-chip IDs used by v0.1–v0.2 for lap times and speeds."""
    slug = chip_slug(chip_code)
    return [
        f"{domain}:{slug}_{key}"
        for key in ("best_lap", "average_lap", "median_lap", "fastest_speed")
    ]


def location_overview(summaries: Iterable[dict[str, Any]]) -> dict[str, dict[str, Any]]:
    """Aggregate per location: personal best, fastest speed, distance, count."""
    result: dict[str, dict[str, Any]] = {}
    for summary in sorted(summaries, key=activity_start):
        key = str(summary.get("location_id") or 0)
        loc = result.setdefault(
            key,
            {
                "location_id": summary.get("location_id"),
                "name": summary.get("location"),
                "label": location_label(summary),
                "sport": summary.get("sport"),
                "track_length_m": summary.get("track_length_m"),
                "activities": 0,
                "laps": 0,
                "distance_km": 0.0,
                "personal_best_s": None,
                "personal_best_activity": None,
                "fastest_speed_kph": None,
                "last_activity": None,
            },
        )
        loc["activities"] += 1
        loc["laps"] += summary.get("lap_count") or 0
        loc["distance_km"] = round(loc["distance_km"] + (summary.get("distance_km") or 0), 3)
        loc["last_activity"] = summary.get("start")
        best = summary.get("best_lap_s")
        if best is not None and (loc["personal_best_s"] is None or best < loc["personal_best_s"]):
            loc["personal_best_s"] = best
            loc["personal_best_activity"] = summary.get("best_lap_at") or summary.get("start")
        speed = summary.get("fastest_speed_kph")
        if speed is not None and (loc["fastest_speed_kph"] is None or speed > loc["fastest_speed_kph"]):
            loc["fastest_speed_kph"] = speed
    return result


def overall_records(summaries: Iterable[dict[str, Any]]) -> dict[str, dict[str, Any] | None]:
    """All-time best lap and fastest speed, with where and when they were set.

    Note that lap times of tracks with different lengths are not comparable;
    the track length is included so this is visible.
    """
    summaries = list(summaries)

    def _record(
        value_key: str, at_key: str, pick, skip_zero: bool = False
    ) -> dict[str, Any] | None:
        # Oldest first, so the first activity that set a value keeps the record.
        candidates = sorted(
            (a for a in summaries if a.get(value_key) is not None), key=_sort_start
        )
        if not candidates:
            return None
        best = pick(candidates, key=lambda a: a[value_key])
        if skip_zero and not best[value_key]:
            return None
        return {
            "value": best[value_key],
            "achieved_at": best.get(at_key) or best.get("start"),
            "activity_id": best.get("id"),
            "activity_start": best.get("start"),
            "location": best.get("location"),
            "sport": best.get("sport"),
            "track_length_m": best.get("track_length_m"),
        }

    return {
        "best_lap": _record("best_lap_s", "best_lap_at", min),
        "fastest_speed": _record("fastest_speed_kph", "fastest_speed_at", max),
        "longest_flat_streak": _record(
            "longest_flat_streak_laps", "longest_flat_streak_at", max, skip_zero=True
        ),
    }


def records_by_sport(
    summaries: Iterable[dict[str, Any]],
) -> dict[str, dict[str, dict[str, Any] | None]]:
    """Overall records per sport, e.g. {'IceSkating': {'best_lap': ..., 'fastest_speed': ...}}.

    Lap times differ too much between sports (inline tracks often time half
    laps) to compare them, so each sport has its own records.
    """
    by_sport: dict[str, list[dict[str, Any]]] = {}
    for summary in summaries:
        by_sport.setdefault(summary.get("sport") or "Unknown", []).append(summary)
    return {sport: overall_records(items) for sport, items in by_sport.items()}


def sport_slug(sport: str) -> str:
    """Turn 'IceSkating' into 'ice_skating'."""
    return re.sub(r"[^a-z0-9]+", "_", (sport_name(sport) or "unknown").lower()).strip("_")


def chip_slug(chip_code: str) -> str:
    """Turn 'KX-12345' into 'kx_12345' for use in a statistic ID."""
    return re.sub(r"[^a-z0-9]+", "_", chip_code.lower()).strip("_") or "chip"


def build_statistic_rows(
    summaries: Iterable[dict[str, Any]],
) -> dict[str, list[dict[str, Any]]]:
    """Build hourly statistic rows per statistic key.

    Each activity becomes one row in the hour it started. Activities that
    start in the same hour are merged. Sum statistics carry a running total
    over the full history, so the result can be re-imported (upserted) as a
    whole at any time.
    """
    buckets: dict[datetime, list[dict[str, Any]]] = {}
    for summary in summaries:
        if not summary.get("start"):
            continue
        hour = activity_start(summary).replace(minute=0, second=0, microsecond=0)
        buckets.setdefault(hour, []).append(summary)

    rows: dict[str, list[dict[str, Any]]] = {d.key: [] for d in STAT_DEFS}
    for definition in STAT_DEFS:
        running = 0.0
        for hour in sorted(buckets):
            values = [v for v in (definition.value(a) for a in buckets[hour]) if v is not None]
            if not values:
                continue
            if definition.kind == "mean":
                rows[definition.key].append(
                    {
                        "start": hour,
                        "mean": round(sum(values) / len(values), 3),
                        "min": min(values),
                        "max": max(values),
                    }
                )
            else:
                state = float(sum(values))
                running += state
                rows[definition.key].append(
                    {"start": hour, "state": round(state, 3), "sum": round(running, 3)}
                )
    return rows
