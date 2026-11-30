"""Select platform: work mode, read back from the battery."""

from __future__ import annotations

from homeassistant.components.select import SelectEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import WORK_MODES
from .coordinator import SunpuraLocalCoordinator
from .entity import SunpuraEntity


async def async_setup_entry(hass: HomeAssistant, entry, async_add_entities: AddEntitiesCallback) -> None:
    coordinator: SunpuraLocalCoordinator = entry.runtime_data
    async_add_entities([SunpuraWorkModeSelect(coordinator)])


class SunpuraWorkModeSelect(SunpuraEntity, SelectEntity):
    _attr_icon = "mdi:battery-sync"
    _attr_options = WORK_MODES

    def __init__(self, coordinator: SunpuraLocalCoordinator) -> None:
        super().__init__(coordinator, "work_mode")

    @property
    def current_option(self) -> str | None:
        return self.coordinator.work_mode

    async def async_select_option(self, option: str) -> None:
        await self.coordinator.async_set_work_mode(option)
