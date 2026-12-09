"""Select which training the "Selected training" sensor shows."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.device_registry import DeviceEntryType, DeviceInfo
from homeassistant.helpers.entity_platform import AddConfigEntryEntitiesCallback
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from . import SporthiveConfigEntry
from .const import DOMAIN
from .coordinator import SporthiveCoordinator

# First option: always show the newest training.
LATEST_OPTION = "Latest training"


async def async_setup_entry(
    hass: HomeAssistant,
    entry: SporthiveConfigEntry,
    async_add_entities: AddConfigEntryEntitiesCallback,
) -> None:
    """Set up the training selector."""
    async_add_entities([SporthiveTrainingSelect(entry.runtime_data)])


class SporthiveTrainingSelect(CoordinatorEntity[SporthiveCoordinator], SelectEntity):
    """Choose a training for the lap chart, e.g. in an ApexCharts card."""

    _attr_has_entity_name = True
    _attr_name = "Training"
    _attr_icon = "mdi:calendar-search"

    def __init__(self, coordinator: SporthiveCoordinator) -> None:
        super().__init__(coordinator)
        self._attr_unique_id = f"{coordinator.chip_code.lower()}_training"
        # Full device info: this platform may be set up before the sensors.
        self._attr_device_info = DeviceInfo(
            identifiers={(DOMAIN, coordinator.chip_code)},
            name=f"Sporthive {coordinator.chip_code}",
            manufacturer="MYLAPS",
            model="Transponder",
            entry_type=DeviceEntryType.SERVICE,
        )

    @property
    def options(self) -> list[str]:
        return [LATEST_OPTION, *(label for _, label in self.coordinator.data.trainings)]

    @property
    def current_option(self) -> str | None:
        selected = self.coordinator.data.selected
        if selected is None or selected.follow_latest:
            return LATEST_OPTION
        wanted = str(selected.summary["id"])
        return next(
            (label for key, label in self.coordinator.data.trainings if key == wanted),
            LATEST_OPTION,
        )

    async def async_select_option(self, option: str) -> None:
        if option == LATEST_OPTION:
            await self.coordinator.async_select_training(None)
            return
        activity_id = next(
            (key for key, label in self.coordinator.data.trainings if label == option), None
        )
        await self.coordinator.async_select_training(activity_id)
