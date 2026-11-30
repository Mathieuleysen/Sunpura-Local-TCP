"""Binary sensors: fault status and post-restart recovery charge."""

from __future__ import annotations

from homeassistant.components.binary_sensor import BinarySensorDeviceClass, BinarySensorEntity
from homeassistant.const import EntityCategory
from homeassistant.core import HomeAssistant
from homeassistant.helpers.entity_platform import AddEntitiesCallback

from .coordinator import SunpuraLocalCoordinator
from .entity import SunpuraEntity


async def async_setup_entry(hass: HomeAssistant, entry, async_add_entities: AddEntitiesCallback) -> None:
    coordinator: SunpuraLocalCoordinator = entry.runtime_data
    async_add_entities([SunpuraFaultSensor(coordinator), SunpuraRecoveryChargeSensor(coordinator)])


class SunpuraFaultSensor(SunpuraEntity, BinarySensorEntity):
    """Device status register 65039: 0 normal, anything else fault (Modbus option)."""

    _attr_device_class = BinarySensorDeviceClass.PROBLEM

    def __init__(self, coordinator: SunpuraLocalCoordinator) -> None:
        super().__init__(coordinator, "fault")

    @property
    def is_on(self) -> bool | None:
        return self.coordinator.fault

    @property
    def available(self) -> bool:
        return super().available and self.coordinator.fault is not None


class SunpuraRecoveryChargeSensor(SunpuraEntity, BinarySensorEntity):
    """On after a battery restart until the forced charge reaches 20 % SOC.

    Use it as a condition so automations leave the battery alone meanwhile –
    it ignores setpoints until then.
    """

    _attr_device_class = BinarySensorDeviceClass.BATTERY_CHARGING
    _attr_entity_category = EntityCategory.DIAGNOSTIC
    _attr_icon = "mdi:battery-sync-outline"

    def __init__(self, coordinator: SunpuraLocalCoordinator) -> None:
        super().__init__(coordinator, "recovery_charge")

    @property
    def is_on(self) -> bool:
        return self.coordinator.recovery_active
