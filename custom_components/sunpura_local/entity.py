"""Shared base entity for the Sunpura Local Battery integration."""

from __future__ import annotations

from homeassistant.helpers.device_registry import DeviceInfo
from homeassistant.helpers.update_coordinator import CoordinatorEntity

from .const import CONF_HOST, CONF_NAME, CONF_PORT, DOMAIN
from .coordinator import SunpuraLocalCoordinator


class SunpuraEntity(CoordinatorEntity[SunpuraLocalCoordinator]):
    """Base class: device info and unique id from the config entry."""

    _attr_has_entity_name = True

    def __init__(self, coordinator: SunpuraLocalCoordinator, key: str) -> None:
        super().__init__(coordinator)
        entry = coordinator.config_entry
        self._attr_unique_id = f"{entry.entry_id}_{key}"
        self._attr_translation_key = key
        identity = coordinator.identity
        # host:port keeps the existing device; the serial is added so the
        # device survives an IP change.
        identifiers = {(DOMAIN, f"{entry.data[CONF_HOST]}:{entry.data[CONF_PORT]}")}
        if identity.serial:
            identifiers.add((DOMAIN, identity.serial))
        self._attr_device_info = DeviceInfo(
            identifiers=identifiers,
            name=entry.data[CONF_NAME],
            manufacturer="Sunpura",
            model="AECC EMS battery",
            model_id=identity.model_code,
            serial_number=identity.serial,
            sw_version=identity.firmware,
            hw_version=identity.hw_version,
        )
