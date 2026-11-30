"""Switch platform: EMS master enable."""

from __future__ import annotations

from typing import Any

from homeassistant.components.switch import SwitchEntity
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import SunpuraLocalCoordinator
from .entity import SunpuraEntity


async def async_setup_entry(hass: HomeAssistant, entry, async_add_entities: AddEntitiesCallback) -> None:
    coordinator: SunpuraLocalCoordinator = entry.runtime_data
    async_add_entities([SunpuraEmsSwitch(coordinator)])


class SunpuraEmsSwitch(SunpuraEntity, SwitchEntity):
    """Mirrors ControlEnableStatus from the fast poll (register 3000)."""

    _attr_icon = "mdi:battery-sync"

    def __init__(self, coordinator: SunpuraLocalCoordinator) -> None:
        super().__init__(coordinator, "ems_enabled")

    @property
    def is_on(self) -> bool | None:
        value = self.coordinator.summary_val("ControlEnableStatus")
        if value is not None:
            return bool(int(value))
        reg = self.coordinator.control.get("3000")
        return None if reg is None else reg == "1"

    async def async_turn_on(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_ems(True)
        await self.coordinator.async_request_refresh()

    async def async_turn_off(self, **kwargs: Any) -> None:
        await self.coordinator.async_set_ems(False)
        await self.coordinator.async_request_refresh()
