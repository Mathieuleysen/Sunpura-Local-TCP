"""Number platform: power setpoint and SOC limits."""

from __future__ import annotations

from homeassistant.components.number import NumberDeviceClass, NumberEntity, NumberMode
from homeassistant.const import PERCENTAGE, EntityCategory, UnitOfPower
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .const import MAX_BATTERY_POWER_W, REG_MAX_SOC, REG_MIN_SOC
from .coordinator import SunpuraLocalCoordinator
from .entity import SunpuraEntity


async def async_setup_entry(hass: HomeAssistant, entry, async_add_entities: AddEntitiesCallback) -> None:
    coordinator: SunpuraLocalCoordinator = entry.runtime_data
    async_add_entities([
        SunpuraPowerSetpoint(coordinator),
        SunpuraSocLimit(coordinator, "min_soc", REG_MIN_SOC, 5, 50),
        SunpuraSocLimit(coordinator, "max_soc", REG_MAX_SOC, 50, 100),
    ])


class SunpuraPowerSetpoint(SunpuraEntity, NumberEntity):
    """+W = charge, −W = discharge, 0 = idle. Shows what the battery reports."""

    _attr_icon = "mdi:battery-sync"
    _attr_device_class = NumberDeviceClass.POWER
    _attr_native_unit_of_measurement = UnitOfPower.WATT
    _attr_native_min_value = -MAX_BATTERY_POWER_W
    _attr_native_max_value = MAX_BATTERY_POWER_W
    _attr_native_step = 1
    _attr_mode = NumberMode.BOX

    def __init__(self, coordinator: SunpuraLocalCoordinator) -> None:
        super().__init__(coordinator, "power_setpoint")

    @property
    def native_value(self) -> int | None:
        return self.coordinator.setpoint_w

    async def async_set_native_value(self, value: float) -> None:
        await self.coordinator.async_set_power_setpoint(value)


class SunpuraSocLimit(SunpuraEntity, NumberEntity):
    _attr_icon = "mdi:battery-lock"
    _attr_native_unit_of_measurement = PERCENTAGE
    _attr_native_step = 1
    _attr_mode = NumberMode.BOX
    _attr_entity_category = EntityCategory.CONFIG

    def __init__(self, coordinator, key: str, register: str, lo: int, hi: int) -> None:
        super().__init__(coordinator, key)
        self._register = register
        self._attr_native_min_value = lo
        self._attr_native_max_value = hi

    @property
    def native_value(self) -> int | None:
        value = self.coordinator.control.get(self._register)
        try:
            return int(float(value)) if value is not None else None
        except ValueError:
            return None

    async def async_set_native_value(self, value: float) -> None:
        await self.coordinator.async_set_soc_limit(self._register, int(value))
