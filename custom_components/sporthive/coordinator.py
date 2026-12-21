"""Data update coordinator for Sporthive."""

from __future__ import annotations

import asyncio
from dataclasses import dataclass, field, replace
import logging
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import ConfigEntryAuthFailed
from homeassistant.helpers.storage import Store
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .api import SporthiveAuthError, SporthiveClient, SporthiveError, SporthiveNotFoundError
from .const import (
    BACKFILL_INTERVAL,
    CONF_ACCOUNT_ID,
    CONF_CHIP,
    CONF_EXCLUDED,
    CONF_FAST_LAP_MAX,
    CONF_FLAT_MARGIN,
    CONF_FLAT_MIN_LAPS,
    CONF_SEED_ACTIVITY,
    DEFAULT_FAST_LAP_MAX,
    DEFAULT_FLAT_MARGIN,
    DEFAULT_FLAT_MIN_LAPS,
    DOMAIN,
    INITIAL_ACTIVITY_COUNT,
    MAX_NEW_ACTIVITIES_PER_UPDATE,
    RECENT_ACTIVITY_COUNT,
    REQUEST_DELAY_SECONDS,
    STORAGE_VERSION,
    UPDATE_INTERVAL,
)
from .models import (
    LapSettings,
    activity_start,
    analyse_laps,
    annotate_laps,
    lap_times,
    location_label,
    location_overview,
    pack_laps,
    records_by_sport,
    related_activity_ids,
    summarize_activity,
    unpack_laps,
)
from .statistics import async_import_statistics

_LOGGER = logging.getLogger(__name__)


@dataclass
class SporthiveData:
    """Data exposed to the entities."""

    latest: dict[str, Any] | None
    latest_laps: list[dict[str, Any]] = field(default_factory=list)
    activity_count: int = 0
    pending_count: int = 0
    excluded_count: int = 0
    account_activity_count: int | None = None
    locations: dict[str, dict[str, Any]] = field(default_factory=dict)
    # Per sport code: {"best_lap": record | None, "fastest_speed": record | None, ...}
    records: dict[str, dict[str, dict[str, Any] | None]] = field(default_factory=dict)
    # Trainings that can be selected for the lap chart, newest first: (id, label).
    trainings: list[tuple[str, str]] = field(default_factory=list)
    # The training shown by the "Selected training" sensor.
    selected: SelectedTraining | None = None


@dataclass
class SelectedTraining:
    """One training with all its laps and flat streaks, for charts."""

    summary: dict[str, Any]
    laps: list[dict[str, Any]]
    streaks: list[dict[str, Any]]
    follow_latest: bool


class SporthiveCoordinator(DataUpdateCoordinator[SporthiveData]):
    """Discover activities, keep a local history and feed long-term statistics."""

    config_entry: ConfigEntry

    def __init__(self, hass: HomeAssistant, entry: ConfigEntry, client: SporthiveClient) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=DOMAIN,
            update_interval=UPDATE_INTERVAL,
        )
        self.client = client
        # SpeedskatingResults.com competition results, when a skater ID is set.
        self.results_coordinator: Any = None
        self.chip_code: str = entry.data[CONF_CHIP]
        self._seed_id: int = entry.data[CONF_SEED_ACTIVITY]
        self._excluded: set[str] = {str(i) for i in entry.options.get(CONF_EXCLUDED, [])}
        self._store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}"
        )
        # All laps per activity, kept apart from the summaries because this
        # file is much larger and only changes when new activities arrive.
        self._laps_store: Store[dict[str, Any]] = Store(
            hass, STORAGE_VERSION, f"{DOMAIN}.{entry.entry_id}.laps"
        )
        self._state: dict[str, Any] = {}
        self._laps: dict[str, list[list[Any]]] = {}
        self._analysis: dict[str, dict[str, Any]] = {}
        self.lap_settings = LapSettings(
            fast_lap_max_s=float(entry.options.get(CONF_FAST_LAP_MAX, DEFAULT_FAST_LAP_MAX)),
            flat_margin_s=float(entry.options.get(CONF_FLAT_MARGIN, DEFAULT_FLAT_MARGIN)),
            flat_min_laps=int(entry.options.get(CONF_FLAT_MIN_LAPS, DEFAULT_FLAT_MIN_LAPS)),
        )
        # Re-import statistics once after every (re)load, e.g. after the
        # exclusions changed or after an upgrade.
        self._needs_import = True

    async def async_load(self) -> None:
        """Load the locally stored history."""
        stored = await self._store.async_load() or {}
        self._state = {
            "activities": stored.get("activities", {}),
            "pending": stored.get("pending", []),
            "listed_all": stored.get("listed_all", False),
            "account_activity_count": stored.get("account_activity_count"),
            "statistic_ids": stored.get("statistic_ids", []),
            "selected_activity": stored.get("selected_activity"),
        }
        stored_laps = await self._laps_store.async_load() or {}
        self._laps = stored_laps.get("activities", {})
        # Activities stored by older versions lack the time of the best and
        # fastest lap (before v0.5) or their laps (before v1.1); fetch those
        # once more.
        for key, summary in self._state["activities"].items():
            if key in self._excluded:
                continue
            if "best_lap_at" not in summary or key not in self._laps:
                if int(key) not in self._state["pending"]:
                    self._state["pending"].append(int(key))

    # -- helpers -----------------------------------------------------------

    @property
    def excluded(self) -> set[str]:
        """Activity IDs excluded via the options."""
        return self._excluded

    @property
    def all_activities(self) -> dict[str, dict[str, Any]]:
        """All stored activities, including excluded ones (for the options form)."""
        return self._state["activities"]

    def _included(self) -> list[dict[str, Any]]:
        """Included activities, with their fast-lap and flat-streak figures."""
        return [
            {**a, **self._analyse(k)}
            for k, a in self.all_activities.items()
            if k not in self._excluded
        ]

    def laps(self, activity_id: str) -> list[dict[str, Any]] | None:
        """All laps of one activity, or None if they are not fetched yet."""
        rows = self._laps.get(str(activity_id))
        return None if rows is None else unpack_laps(rows)

    def _analyse(self, activity_id: str) -> dict[str, Any]:
        if activity_id not in self._analysis:
            self._analysis[activity_id] = analyse_laps(self.laps(activity_id), self.lap_settings)
        return self._analysis[activity_id]

    def _trainings(self, included: list[dict[str, Any]]) -> list[tuple[str, str]]:
        """(id, label) per training, newest first, with unique labels."""
        result: list[tuple[str, str]] = []
        seen: set[str] = set()
        for summary in sorted(included, key=activity_start, reverse=True):
            label = (
                f"{dt_util.as_local(activity_start(summary)).strftime('%Y-%m-%d %H:%M')} – "
                f"{location_label(summary)} – {summary.get('lap_count')} laps"
            )
            if label in seen:
                label = f"{label} ({summary['id']})"
            seen.add(label)
            result.append((str(summary["id"]), label))
        return result

    def _selected(self, included: list[dict[str, Any]]) -> SelectedTraining | None:
        by_id = {str(a["id"]): a for a in included}
        chosen = self._state.get("selected_activity")
        follow_latest = chosen not in by_id
        if follow_latest:
            if not included:
                return None
            summary = max(included, key=activity_start)
        else:
            summary = by_id[chosen]
        laps, streaks = annotate_laps(self.laps(str(summary["id"])) or [], self.lap_settings)
        return SelectedTraining(summary=summary, laps=laps, streaks=streaks, follow_latest=follow_latest)

    async def async_select_training(self, activity_id: str | None) -> None:
        """Show another training in the "Selected training" sensor.

        None follows the latest training.
        """
        self._state["selected_activity"] = activity_id
        await self._store.async_save(self._state)
        if self.data is not None:
            self.data = replace(self.data, selected=self._selected(self._included()))
            self.async_update_listeners()

    def _latest_summary(self) -> dict[str, Any] | None:
        included = self._included()
        return max(included, key=activity_start) if included else None

    def _queue(self, activity_ids: list[int]) -> None:
        pending: list[int] = self._state["pending"]
        for activity_id in activity_ids:
            key = str(activity_id)
            if key not in self.all_activities and key not in self._excluded and activity_id not in pending:
                pending.append(activity_id)

    async def _pause(self) -> None:
        await asyncio.sleep(REQUEST_DELAY_SECONDS)

    @property
    def account_id(self) -> str | None:
        """The MYLAPS account ID (used for the activity list and profile picture)."""
        return self.config_entry.data.get(CONF_ACCOUNT_ID)

    @property
    def _account_id(self) -> str | None:
        return self.config_entry.data.get(CONF_ACCOUNT_ID)

    # -- discovery ---------------------------------------------------------

    async def _ensure_account_id(self) -> None:
        """Entries created before v0.3 do not know the account ID yet."""
        if self._account_id:
            return
        activity = await self.client.async_get_activity(self._seed_id)
        account_id = activity.get("userId") or activity.get("gaUId")
        if account_id:
            self.hass.config_entries.async_update_entry(
                self.config_entry, data={**self.config_entry.data, CONF_ACCOUNT_ID: account_id}
            )

    async def _discover_from_account(self) -> bool:
        """Queue activities from the account list. Returns False if unavailable."""
        account_id = self._account_id
        if not account_id:
            return False
        count = RECENT_ACTIVITY_COUNT if self._state["listed_all"] else INITIAL_ACTIVITY_COUNT
        try:
            listing = await self.client.async_get_account_activities(account_id, count)
            total = listing.get("activityCount")
            if not self._state["listed_all"] and isinstance(total, int) and total > count:
                await self._pause()
                listing = await self.client.async_get_account_activities(account_id, total)
        except SporthiveNotFoundError:
            _LOGGER.warning("Sporthive account list not available; using activity links instead")
            return False

        ids = [int(a["id"]) for a in listing.get("activities") or [] if a.get("id") is not None]
        self._queue(ids)
        self._state["account_activity_count"] = listing.get("activityCount")
        if not self._state["listed_all"]:
            self._state["listed_all"] = True
            _LOGGER.debug(
                "Sporthive account lists %s activities (activityCount %s)",
                len(ids),
                listing.get("activityCount"),
            )
        return True

    async def _discover_from_links(self) -> None:
        """Fallback: follow the activity links in the newest activity."""
        latest = self._latest_summary()
        probe_id = latest["id"] if latest else self._seed_id
        probe = await self.client.async_get_activity(probe_id)
        self._queue(related_activity_ids(probe))

    # -- update ------------------------------------------------------------

    async def _async_update_data(self) -> SporthiveData:
        new_found = 0
        changed = False
        try:
            await self._ensure_account_id()
            if not await self._discover_from_account():
                await self._discover_from_links()
            changed = True  # listing state may have changed

            # Fetch a limited batch of unknown activities per update.
            processed = 0
            while self._state["pending"] and processed < MAX_NEW_ACTIVITIES_PER_UPDATE:
                activity_id = self._state["pending"][0]
                await self._pause()
                try:
                    activity = await self.client.async_get_activity(activity_id)
                    await self._pause()
                    sessions = await self.client.async_get_sessions(activity_id)
                except SporthiveNotFoundError:
                    _LOGGER.warning("Sporthive activity %s not found; skipping", activity_id)
                    self._state["pending"].pop(0)
                    continue

                summary = summarize_activity(activity, sessions)
                self.all_activities[str(activity_id)] = summary
                self._laps[str(activity_id)] = pack_laps(lap_times(sessions))
                self._analysis.pop(str(activity_id), None)
                self._state["pending"].pop(0)
                processed += 1
                new_found += 1

        except SporthiveAuthError as err:
            raise ConfigEntryAuthFailed("Signing in to Sporthive failed") from err
        except SporthiveError as err:
            raise UpdateFailed(f"Error communicating with Sporthive: {err}") from err
        finally:
            if new_found:
                await self._laps_store.async_save({"activities": self._laps})
            if changed or new_found:
                await self._store.async_save(self._state)

        included = self._included()
        latest = max(included, key=activity_start) if included else None
        laps: list[dict[str, Any]] = []
        if latest is not None:
            laps, _ = annotate_laps(self.laps(str(latest["id"])) or [], self.lap_settings)

        if new_found or self._needs_import:
            self._state["statistic_ids"] = async_import_statistics(
                self.hass, self.chip_code, included, self._state["statistic_ids"]
            )
            self._needs_import = False
            await self._store.async_save(self._state)

        _LOGGER.debug(
            "Sporthive: %s new, %s stored, %s excluded, %s pending",
            new_found,
            len(self.all_activities),
            len(self._excluded & set(self.all_activities)),
            len(self._state["pending"]),
        )

        # Poll faster while the history back-fill is still running.
        self.update_interval = BACKFILL_INTERVAL if self._state["pending"] else UPDATE_INTERVAL

        return SporthiveData(
            latest=latest,
            latest_laps=laps,
            activity_count=len(included),
            pending_count=len(self._state["pending"]),
            excluded_count=len(self._excluded & set(self.all_activities)),
            account_activity_count=self._state.get("account_activity_count"),
            locations=location_overview(included),
            records=records_by_sport(included),
            trainings=self._trainings(included),
            selected=self._selected(included),
        )
