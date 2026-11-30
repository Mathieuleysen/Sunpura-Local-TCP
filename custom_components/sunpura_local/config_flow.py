"""Config and options flow for the Sunpura Local Battery integration."""

from __future__ import annotations

import logging
from typing import Any

import voluptuous as vol

from homeassistant.config_entries import ConfigEntry, ConfigFlow, ConfigFlowResult, OptionsFlow
from homeassistant.core import callback

from .const import (
    CONF_DEV_MODE,
    CONF_HOST,
    CONF_MODBUS,
    CONF_NAME,
    CONF_PORT,
    DEFAULT_HOST,
    DEFAULT_NAME,
    DEFAULT_PORT,
    DOMAIN,
)
from .tcp_client import SunpuraBatteryClient, SunpuraConnectionError

_LOGGER = logging.getLogger(__name__)


async def _can_connect(host: str, port: int) -> bool:
    client = SunpuraBatteryClient(host, port, connect_timeout=5)
    try:
        reply = await client.get_energy_parameters(timeout=8)
    except SunpuraConnectionError:
        return False
    finally:
        await client.async_close()
    return bool(reply and reply.get("Storage_list"))


class SunpuraLocalConfigFlow(ConfigFlow, domain=DOMAIN):
    VERSION = 1

    @staticmethod
    @callback
    def async_get_options_flow(config_entry: ConfigEntry) -> SunpuraLocalOptionsFlow:
        return SunpuraLocalOptionsFlow()

    async def async_step_user(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        errors: dict[str, str] = {}
        if user_input is not None:
            host = user_input[CONF_HOST].strip()
            port = user_input[CONF_PORT]
            name = user_input[CONF_NAME].strip()
            await self.async_set_unique_id(f"{host}:{port}")
            self._abort_if_unique_id_configured()
            if await _can_connect(host, port):
                return self.async_create_entry(
                    title=name, data={CONF_HOST: host, CONF_PORT: port, CONF_NAME: name}
                )
            errors["base"] = "cannot_connect"

        schema = vol.Schema({
            vol.Required(CONF_HOST, default=(user_input or {}).get(CONF_HOST, DEFAULT_HOST)): str,
            vol.Required(CONF_PORT, default=(user_input or {}).get(CONF_PORT, DEFAULT_PORT)): vol.Coerce(int),
            vol.Required(CONF_NAME, default=(user_input or {}).get(CONF_NAME, DEFAULT_NAME)): str,
        })
        return self.async_show_form(step_id="user", data_schema=schema, errors=errors)


class SunpuraLocalOptionsFlow(OptionsFlow):
    """Connection details plus feature toggles. One reload via the update listener."""

    async def async_step_init(self, user_input: dict[str, Any] | None = None) -> ConfigFlowResult:
        entry = self.config_entry
        if user_input is not None:
            new_data = {
                CONF_HOST: user_input[CONF_HOST].strip(),
                CONF_PORT: user_input[CONF_PORT],
                CONF_NAME: user_input[CONF_NAME].strip(),
            }
            new_options = {
                CONF_MODBUS: bool(user_input.get(CONF_MODBUS, False)),
                CONF_DEV_MODE: bool(user_input.get(CONF_DEV_MODE, False)),
            }
            # data and options in one update → exactly one reload; the
            # create_entry below then carries identical options (no-op).
            self.hass.config_entries.async_update_entry(entry, data=new_data, options=new_options)
            return self.async_create_entry(data=new_options)

        data, options = entry.data, entry.options
        schema = vol.Schema({
            vol.Required(CONF_HOST, default=data.get(CONF_HOST, DEFAULT_HOST)): str,
            vol.Required(CONF_PORT, default=data.get(CONF_PORT, DEFAULT_PORT)): vol.Coerce(int),
            vol.Required(CONF_NAME, default=data.get(CONF_NAME, DEFAULT_NAME)): str,
            vol.Optional(CONF_MODBUS, default=options.get(CONF_MODBUS, False)): bool,
            vol.Optional(CONF_DEV_MODE, default=options.get(CONF_DEV_MODE, False)): bool,
        })
        return self.async_show_form(step_id="init", data_schema=schema)
