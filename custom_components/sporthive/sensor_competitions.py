"""Sensors for SpeedskatingResults.com competition results."""

from __future__ import annotations

from typing import Any

from homeassistant.components.sensor import SensorDeviceClass, SensorEntity
from homeassistant.const import UnitOfTime
from homeassistant.core import callback
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .competitions import (
    SKATER_URL,
    SSR_ATTRIBUTION,
    CompetitionData,
    SpeedskatingResultsCoordinator,
)
from .const import DOMAIN, SSR_DEVICE_PREFIX

# Compact form of one result in attributes.
_RESULT_KEYS = ("distance", "time", "time_s", "date", "competition", "location", "url")


def _compact(result: dict[str, Any] | None) -> dict[str, Any] | None:
    return {k: result.get(k) for k in _RESULT_KEYS} if result else None


@callback
def async_setup_competition_sensors(
    coordinator: SpeedskatingResultsCoordinator,
    async_add_entities: AddConfigEntryEntitiesCallback,
    on_unload,
) -> None:
    """Add the competition sensors, and a record sensor for every new distance."""
    async_add_entities(
        [CompetitionCountSensor(coordinator), LastCompetitionSensor(coordinator)]
    )
    known: set[int] = set()

    @callback
    def _add_distances() -> None:
        data = coordinator.data
        if data is None:
            return
        new = [d for d in data.distances if d not in known]
        if not new:
            return
        known.update(new)
        async_add_entities(DistanceRecordSensor(coordinator, d) for d in new)

    _add_distances()
    on_unload(coordinator.async_add_listener(_add_distances))


class _CompetitionEntity(CoordinatorEntity[SpeedskatingResultsCoordinator], SensorEntity):
    """Common device and attribution for the competition sensors."""

    _attr_has_entity_name = True
    _attr_attribution = SSR_ATTRIBUTION
    # History lists can be long; keep them out of the recorder database.
    _unrecorded_attributes = frozenset({"results", "competitions"})

    def __init__(self, coordinator: SpeedskatingResultsCoordinator, key: str) -> None:
        super().__init__(coordinator)
        skater = coordinator.skater_id
        self._attr_unique_id = f"{SSR_DEVICE_PREFIX}{skater}_{key}"
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, f"{SSR_DEVICE_PREFIX}{skater}")},
            name="SpeedskatingResults.com competitions",
            manufacturer="SpeedskatingResults.com",
            model="Skater results",
            entry_type=DeviceEntryType.SERVICE,
            configuration_url=SKATER_URL.format(skater_id=skater),
        )

    @property
    def _data(self) -> CompetitionData | None:
        return self.coordinator.data

    @property
    def available(self) -> bool:
        return super().available and self._data is not None


class CompetitionCountSensor(_CompetitionEntity):
    """Number of competitions with results."""

    _attr_name = "Competitions"
    _attr_icon = "mdi:podium"

    def __init__(self, coordinator: SpeedskatingResultsCoordinator) -> None:
        super().__init__(coordinator, "competitions")

    @property
    def native_value(self) -> int | None:
        return len(self._data.competitions) if self._data else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        if not self._data:
            return None
        return {
            "skater_url": SKATER_URL.format(skater_id=self.coordinator.skater_id),
            "competitions": [
                {
                    "name": c["name"],
                    "date": c["date"],
                    "location": c["location"],
                    "url": c["url"],
                    "results": [
                        {"distance": r["distance"], "time": r["time"], "url": r["url"]}
                        for r in c["results"]
                    ],
                }
                for c in self._data.competitions
            ],
        }


class LastCompetitionSensor(_CompetitionEntity):
    """The most recent competition, with its distance results."""

    _attr_name = "Last competition"
    _attr_icon = "mdi:flag-checkered"

    def __init__(self, coordinator: SpeedskatingResultsCoordinator) -> None:
        super().__init__(coordinator, "last_competition")

    @property
    def _last(self) -> dict[str, Any] | None:
        return self._data.competitions[0] if self._data and self._data.competitions else None

    @property
    def native_value(self) -> str | None:
        last = self._last
        return last["name"] if last else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        last = self._last
        if not last:
            return None
        return {
            "date": last["date"],
            "location": last["location"],
            "url": last["url"],
            "results": [_compact(r) for r in last["results"]],
        }


class DistanceRecordSensor(_CompetitionEntity):
    """Personal record on one distance, with season best and all results."""

    _attr_icon = "mdi:timer-star-outline"
    _attr_device_class = SensorDeviceClass.DURATION
    _attr_native_unit_of_measurement = UnitOfTime.SECONDS
    _attr_suggested_display_precision = 2

    def __init__(self, coordinator: SpeedskatingResultsCoordinator, distance: int) -> None:
        super().__init__(coordinator, f"pr_{distance}m")
        self._distance = distance
        self._attr_name = f"Personal record {distance} m"

    @property
    def _summary(self) -> dict[str, Any] | None:
        return self._data.distances.get(self._distance) if self._data else None

    @property
    def available(self) -> bool:
        return super().available and self._summary is not None

    @property
    def native_value(self) -> float | None:
        summary = self._summary
        record = summary["personal_record"] if summary else None
        return record["time_s"] if record else None

    @property
    def extra_state_attributes(self) -> dict[str, Any] | None:
        summary = self._summary
        if not summary:
            return None
        record = summary["personal_record"] or {}
        season = summary["season_best"]
        return {
            "distance_m": self._distance,
            "time": record.get("time"),
            "date": record.get("date"),
            "competition": record.get("competition"),
            "location": record.get("location"),
            "url": record.get("url"),
            "season_best_s": season["time_s"] if season else None,
            "season_best": _compact(season),
            "last_result": _compact(summary["last_result"]),
            "result_count": len(summary["results"]),
            "results": [_compact(r) for r in summary["results"]],
        }
