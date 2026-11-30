"""Sunpura Battery – local TCP integration for Home Assistant."""

from __future__ import annotations

import json
import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry
from homeassistant.const import Platform
from homeassistant.core import HomeAssistant, ServiceCall, ServiceResponse, SupportsResponse
from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError
from homeassistant.helpers import config_validation as cv

from .const import CONF_DEV_MODE, CONF_HOST, CONF_PORT, DEFAULT_TIMEOUT, DOMAIN
from .coordinator import SunpuraLocalCoordinator
from .tcp_client import SunpuraBatteryClient, SunpuraConnectionError

_LOGGER = logging.getLogger(__name__)

PLATFORMS = [Platform.BINARY_SENSOR, Platform.NUMBER, Platform.SELECT, Platform.SENSOR, Platform.SWITCH]

# DeviceManagement registers that hold credentials on this firmware
_DM_BLOCKED = {7, 54, 55, 56, 57}

SERVICE_TRY_COMMAND = "try_command"
SERVICE_READ_REGISTERS = "read_registers"
SERVICE_SET_RAW_REGISTER = "set_raw_register"
DEV_SERVICES = (SERVICE_TRY_COMMAND, SERVICE_READ_REGISTERS, SERVICE_SET_RAW_REGISTER)

type SunpuraConfigEntry = ConfigEntry[SunpuraLocalCoordinator]


async def async_setup_entry(hass: HomeAssistant, entry: SunpuraConfigEntry) -> bool:
    client = SunpuraBatteryClient(entry.data[CONF_HOST], entry.data[CONF_PORT], connect_timeout=DEFAULT_TIMEOUT)
    coordinator = SunpuraLocalCoordinator(hass, entry, client)
    try:
        await coordinator.async_config_entry_first_refresh()
    except ConfigEntryNotReady:
        await client.async_close()
        raise

    entry.runtime_data = coordinator
    await hass.config_entries.async_forward_entry_setups(entry, PLATFORMS)

    if entry.options.get(CONF_DEV_MODE):
        _register_dev_services(hass, entry)

    entry.async_on_unload(entry.add_update_listener(_async_update_listener))
    return True


async def _async_update_listener(hass: HomeAssistant, entry: SunpuraConfigEntry) -> None:
    await hass.config_entries.async_reload(entry.entry_id)


async def async_unload_entry(hass: HomeAssistant, entry: SunpuraConfigEntry) -> bool:
    unloaded = await hass.config_entries.async_unload_platforms(entry, PLATFORMS)
    if unloaded:
        await entry.runtime_data.client.async_close()
        for service in DEV_SERVICES:
            if hass.services.has_service(DOMAIN, service):
                hass.services.async_remove(DOMAIN, service)
    return unloaded


# ── Developer services (Developer mode option only) ──────────────────────────
# Results are returned to the caller (service response), never stored in
# entity attributes or logged above DEBUG, so nothing ends up in the recorder.


def _register_dev_services(hass: HomeAssistant, entry: SunpuraConfigEntry) -> None:
    coordinator = entry.runtime_data

    def _payload(raw: Any) -> dict[str, Any]:
        if not raw:
            return {}
        if isinstance(raw, dict):
            return raw
        try:
            value = json.loads(str(raw))
        except json.JSONDecodeError as exc:
            raise HomeAssistantError(f"payload is not valid JSON: {exc}") from exc
        if not isinstance(value, dict):
            raise HomeAssistantError("payload must be a JSON object")
        return value

    async def try_command(call: ServiceCall) -> ServiceResponse:
        direction = str(call.data.get("direction", "Get")).strip().lower()
        command = str(call.data["command"]).strip()
        payload = _payload(call.data.get("payload"))
        if command == "DeviceManagement":
            addrs = payload.get("RegDeviceManagementAddr") or []
            if not addrs or any(int(a) in _DM_BLOCKED for a in addrs):
                raise HomeAssistantError(
                    "DeviceManagement: list explicit registers; 7 and 54–57 are blocked (they hold credentials)"
                )
        if command == "DataTransmission":
            fc = int((payload.get("SetCommand") or {}).get("FunctionCode", 0))
            if fc not in (3, 4):
                raise HomeAssistantError("DataTransmission: only read function codes 3 and 4 are allowed")
        try:
            if direction == "set":
                reply = await coordinator.client.set(command, payload or None)
            else:
                reply = await coordinator.client.get(command, payload or None)
        except SunpuraConnectionError as exc:
            raise HomeAssistantError(str(exc)) from exc
        _LOGGER.debug("try_command %s %s → %s", direction, command, reply)
        return {"response": reply}

    async def read_registers(call: ServiceCall) -> ServiceResponse:
        addresses = [int(a) for a in call.data["addresses"]]
        try:
            regs = await coordinator.client.get_control_parameters(addresses)
        except SunpuraConnectionError as exc:
            raise HomeAssistantError(str(exc)) from exc
        return {"registers": regs or {}}

    async def set_raw_register(call: ServiceCall) -> ServiceResponse:
        address = str(call.data["address"]).strip()
        value = str(call.data["value"]).strip()
        try:
            reply = await coordinator.client.set_control_parameters({address: value})
        except SunpuraConnectionError as exc:
            raise HomeAssistantError(str(exc)) from exc
        await coordinator.async_request_refresh()
        return {"response": reply}

    hass.services.async_register(
        DOMAIN, SERVICE_TRY_COMMAND, try_command,
        schema=vol.Schema({
            vol.Optional("direction", default="Get"): vol.In(["Get", "Set", "get", "set"]),
            vol.Required("command"): cv.string,
            vol.Optional("payload"): vol.Any(dict, cv.string),
        }),
        supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register(
        DOMAIN, SERVICE_READ_REGISTERS, read_registers,
        schema=vol.Schema({vol.Required("addresses"): vol.All(cv.ensure_list, [vol.Coerce(int)])}),
        supports_response=SupportsResponse.ONLY,
    )
    hass.services.async_register(
        DOMAIN, SERVICE_SET_RAW_REGISTER, set_raw_register,
        schema=vol.Schema({vol.Required("address"): cv.string, vol.Required("value"): cv.string}),
        supports_response=SupportsResponse.OPTIONAL,
    )
