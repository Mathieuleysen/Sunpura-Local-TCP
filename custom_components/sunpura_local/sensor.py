"""Sensor platform for the Sunpura Local Battery integration."""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime
import logging
from typing import Any

from homeassistant.components.sensor import (
    SensorDeviceClass,
    SensorEntity,
    SensorEntityDescription,
    SensorStateClass,
)
from homeassistant.const import (
    PERCENTAGE,
    SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
    EntityCategory,
    UnitOfEnergy,
    UnitOfPower,
    UnitOfTemperature,
    UnitOfTime,
)
from homeassistant.core import HomeAssistant, callback
from homeassistant.helpers.entity_platform import AddEntitiesCallback
from homeassistant.helpers.restore_state import ExtraStoredData, RestoreEntity
from homeassistant.util.dt import utcnow

from .const import (
    MB_ALARM_FLAGS,
    MB_AVAILABLE_CHARGE_POWER,
    MB_COUNTERS,
    MB_NOMINAL_BATTERY_POWER,
    MB_NOMINAL_POWER,
    MB_TEMPS,
    MB_TO_GRID,
)
from .coordinator import SunpuraLocalCoordinator
from .entity import SunpuraEntity

_LOGGER = logging.getLogger(__name__)

_W = UnitOfPower.WATT
_C = UnitOfTemperature.CELSIUS
_KWH = UnitOfEnergy.KILO_WATT_HOUR
_POWER = SensorDeviceClass.POWER
_MEAS = SensorStateClass.MEASUREMENT
_DIAG = EntityCategory.DIAGNOSTIC

_CHARGED_REG = MB_COUNTERS[0]          # 52050
_DISCHARGED_REG = MB_COUNTERS[0] + 2   # 52052


@dataclass(frozen=True, kw_only=True)
class SunpuraSensorDescription(SensorEntityDescription):
    value_fn: Callable[[SunpuraLocalCoordinator], Any]


def _storage(key: str) -> Callable[[SunpuraLocalCoordinator], Any]:
    return lambda c: c.storage_val(key)


def _summary(key: str) -> Callable[[SunpuraLocalCoordinator], Any]:
    return lambda c: c.summary_val(key)


SENSORS: tuple[SunpuraSensorDescription, ...] = (
    # ── fast (every poll) – keys of the first three are unchanged from v1.0 ──
    SunpuraSensorDescription(key="ac_charging_power", icon="mdi:power-plug", device_class=_POWER,
                             state_class=_MEAS, native_unit_of_measurement=_W, value_fn=_storage("AcChargingPower")),
    SunpuraSensorDescription(key="battery_discharging_power", icon="mdi:battery-arrow-down", device_class=_POWER,
                             state_class=_MEAS, native_unit_of_measurement=_W, value_fn=_storage("BatteryDischargingPower")),
    SunpuraSensorDescription(key="battery_soc", icon="mdi:battery", device_class=SensorDeviceClass.BATTERY,
                             state_class=_MEAS, native_unit_of_measurement=PERCENTAGE, value_fn=_storage("BatterySoc")),
    SunpuraSensorDescription(key="battery_charging_power", icon="mdi:battery-arrow-up", device_class=_POWER,
                             state_class=_MEAS, native_unit_of_measurement=_W, value_fn=_storage("BatteryChargingPower")),
    SunpuraSensorDescription(key="ac_power", icon="mdi:transmission-tower", device_class=_POWER,
                             state_class=_MEAS, native_unit_of_measurement=_W, value_fn=_storage("AcInActivePower")),
    SunpuraSensorDescription(key="backup_power", icon="mdi:power-socket-eu", device_class=_POWER,
                             state_class=_MEAS, native_unit_of_measurement=_W, value_fn=_storage("OffGridLoadPower"),
                             entity_registry_enabled_default=False),
    SunpuraSensorDescription(key="pv_power", icon="mdi:solar-power", device_class=_POWER,
                             state_class=_MEAS, native_unit_of_measurement=_W, value_fn=_storage("PvChargingPower"),
                             entity_registry_enabled_default=False),
    SunpuraSensorDescription(key="meter_power", icon="mdi:meter-electric", device_class=_POWER,
                             state_class=_MEAS, native_unit_of_measurement=_W, value_fn=_summary("MeterTotalActivePower"),
                             entity_registry_enabled_default=False),
    SunpuraSensorDescription(key="grid_output_power", icon="mdi:transmission-tower-export", device_class=_POWER,
                             state_class=_MEAS, native_unit_of_measurement=_W, value_fn=_summary("TotalGridOutputPower"),
                             entity_registry_enabled_default=False),
    SunpuraSensorDescription(key="storage_status", icon="mdi:information-outline", entity_category=_DIAG,
                             value_fn=_storage("StorageStatus")),
    # ── slow (Modbus, every 60 s – only with the Modbus option) ──────────────
    SunpuraSensorDescription(key="pv_radiator_temperature", device_class=SensorDeviceClass.TEMPERATURE,
                             state_class=_MEAS, native_unit_of_measurement=_C,
                             value_fn=lambda c: c.temperature(MB_TEMPS[0])),
    SunpuraSensorDescription(key="inverter_temperature", device_class=SensorDeviceClass.TEMPERATURE,
                             state_class=_MEAS, native_unit_of_measurement=_C,
                             value_fn=lambda c: c.temperature(MB_TEMPS[0] + 1)),
    SunpuraSensorDescription(key="transformer_temperature", device_class=SensorDeviceClass.TEMPERATURE,
                             state_class=_MEAS, native_unit_of_measurement=_C,
                             value_fn=lambda c: c.temperature(MB_TEMPS[0] + 2)),
    SunpuraSensorDescription(key="available_charge_power", icon="mdi:battery-charging-high", device_class=_POWER,
                             state_class=_MEAS, native_unit_of_measurement=_W,
                             value_fn=lambda c: c.status_word(MB_AVAILABLE_CHARGE_POWER, signed=True)),
    SunpuraSensorDescription(key="nominal_power", device_class=_POWER, native_unit_of_measurement=_W,
                             entity_category=_DIAG, entity_registry_enabled_default=False,
                             value_fn=lambda c: c.status_word(MB_NOMINAL_POWER, signed=True)),
    SunpuraSensorDescription(key="nominal_battery_power", device_class=_POWER, native_unit_of_measurement=_W,
                             entity_category=_DIAG, entity_registry_enabled_default=False,
                             value_fn=lambda c: c.status_word(MB_NOMINAL_BATTERY_POWER, signed=True)),
    SunpuraSensorDescription(key="alarm_flags", icon="mdi:alert-outline", entity_category=_DIAG,
                             value_fn=lambda c: c.status_u32(MB_ALARM_FLAGS)),
    SunpuraSensorDescription(key="lifetime_energy_charged", icon="mdi:battery-charging", device_class=SensorDeviceClass.ENERGY,
                             state_class=SensorStateClass.TOTAL_INCREASING, native_unit_of_measurement=_KWH,
                             value_fn=lambda c: c.lifetime_kwh(_CHARGED_REG)),
    SunpuraSensorDescription(key="lifetime_energy_discharged", icon="mdi:battery-arrow-down-outline",
                             device_class=SensorDeviceClass.ENERGY, state_class=SensorStateClass.TOTAL_INCREASING,
                             native_unit_of_measurement=_KWH, value_fn=lambda c: c.lifetime_kwh(_DISCHARGED_REG)),
    SunpuraSensorDescription(key="lifetime_energy_to_grid", icon="mdi:transmission-tower-export",
                             device_class=SensorDeviceClass.ENERGY, state_class=SensorStateClass.TOTAL_INCREASING,
                             native_unit_of_measurement=_KWH, entity_category=_DIAG,
                             entity_registry_enabled_default=False, value_fn=lambda c: c.lifetime_kwh(MB_TO_GRID[0])),
    # ── dongle ────────────────────────────────────────────────────────────────
    SunpuraSensorDescription(key="wifi_signal", device_class=SensorDeviceClass.SIGNAL_STRENGTH,
                             state_class=_MEAS, native_unit_of_measurement=SIGNAL_STRENGTH_DECIBELS_MILLIWATT,
                             entity_category=_DIAG, value_fn=lambda c: c.wifi_rssi),
    SunpuraSensorDescription(key="clock_drift", icon="mdi:clock-alert-outline", device_class=SensorDeviceClass.DURATION,
                             state_class=_MEAS, native_unit_of_measurement=UnitOfTime.SECONDS,
                             entity_category=_DIAG, value_fn=lambda c: c.clock_drift),
)


async def async_setup_entry(hass: HomeAssistant, entry, async_add_entities: AddEntitiesCallback) -> None:
    coordinator: SunpuraLocalCoordinator = entry.runtime_data
    entities: list[SensorEntity] = [SunpuraSensor(coordinator, d) for d in SENSORS]
    entities += [
        SunpuraEnergySensor(coordinator, "energy_charged", "mdi:battery-charging", "AcChargingPower", _CHARGED_REG),
        SunpuraEnergySensor(coordinator, "energy_discharged", "mdi:battery-arrow-down-outline",
                            "BatteryDischargingPower", _DISCHARGED_REG),
    ]
    async_add_entities(entities)


class SunpuraSensor(SunpuraEntity, SensorEntity):
    entity_description: SunpuraSensorDescription

    def __init__(self, coordinator: SunpuraLocalCoordinator, description: SunpuraSensorDescription) -> None:
        super().__init__(coordinator, description.key)
        self.entity_description = description

    @property
    def native_value(self) -> Any:
        return self.entity_description.value_fn(self.coordinator)

    @property
    def available(self) -> bool:
        return super().available and self.native_value is not None


# ── Energy totals with seamless switch to the battery's own counter ─────────

_MAX_GAP_SECONDS = 60      # integration mode: skip gaps longer than this
_RESET_TOLERANCE = 0.2     # kWh a counter may move backwards before it counts as a reset


@dataclass
class _EnergyExtra(ExtraStoredData):
    value: float
    mode: str | None          # "counter" | "integral" | None
    base: float | None        # sensor value when the counter reference was taken
    ref: float | None         # battery counter at that moment
    last_counter: float | None

    def as_dict(self) -> dict[str, Any]:
        return {"value": self.value, "mode": self.mode, "base": self.base,
                "ref": self.ref, "last_counter": self.last_counter}


class SunpuraEnergySensor(SunpuraEntity, RestoreEntity, SensorEntity):
    """kWh total for the Energy Dashboard.

    With Modbus telemetry: follows the battery's lifetime counter, continuing
    from the sensor's own previous value (no jump in long-term statistics):
        value = base + (counter − ref)
    Without it: integrates the power reading, like v1.0.
    """

    _attr_device_class = SensorDeviceClass.ENERGY
    _attr_state_class = SensorStateClass.TOTAL_INCREASING
    _attr_native_unit_of_measurement = _KWH
    _attr_suggested_display_precision = 3

    def __init__(self, coordinator, key: str, icon: str, power_key: str, counter_reg: int) -> None:
        super().__init__(coordinator, key)
        self._attr_icon = icon
        self._power_key = power_key
        self._counter_reg = counter_reg
        self._value = 0.0
        self._mode: str | None = None
        self._base: float | None = None
        self._ref: float | None = None
        self._last_counter: float | None = None
        self._last_time: datetime | None = None

    @property
    def native_value(self) -> float:
        return round(self._value, 3)

    @property
    def available(self) -> bool:
        return True  # a total never becomes unknown; it just stops moving

    @property
    def extra_restore_state_data(self) -> _EnergyExtra:
        return _EnergyExtra(self._value, self._mode, self._base, self._ref, self._last_counter)

    async def async_added_to_hass(self) -> None:
        await super().async_added_to_hass()
        last_state = await self.async_get_last_state()
        if last_state and last_state.state not in ("unknown", "unavailable"):
            try:
                self._value = float(last_state.state)
            except ValueError:
                self._value = 0.0
        extra = await self.async_get_last_extra_data()
        if extra:
            data = extra.as_dict()
            self._mode = data.get("mode")
            self._base = data.get("base")
            self._ref = data.get("ref")
            self._last_counter = data.get("last_counter")
            try:
                self._value = max(self._value, float(data.get("value") or 0.0))
            except (TypeError, ValueError):
                pass
        self._handle_coordinator_update()

    @callback
    def _handle_coordinator_update(self) -> None:
        coordinator = self.coordinator
        if not coordinator.last_update_success:
            self._last_time = None  # do not integrate stale data across an outage
        elif coordinator.modbus_enabled:
            counter = coordinator.lifetime_kwh(self._counter_reg)
            if counter is not None:
                self._apply_counter(counter)
            # else: hold the value until the counter is readable – never mix methods
            self._last_time = None
        else:
            self._integrate(coordinator.storage_val(self._power_key))
        self.async_write_ha_state()

    def _apply_counter(self, counter: float) -> None:
        if self._mode != "counter" or self._ref is None or self._base is None:
            self._mode, self._base, self._ref = "counter", self._value, counter
            _LOGGER.info("%s: following battery counter from %.3f kWh (counter %.1f)", self.entity_id, self._value, counter)
        elif self._last_counter is not None and counter < self._last_counter - _RESET_TOLERANCE:
            _LOGGER.warning("%s: battery counter went back (%.1f → %.1f) – new reference", self.entity_id,
                            self._last_counter, counter)
            self._base, self._ref = self._value, counter
        self._last_counter = counter
        self._value = max(self._value, self._base + (counter - self._ref))

    def _integrate(self, power_w: Any) -> None:
        if self._mode != "integral":
            self._mode, self._base, self._ref, self._last_counter = "integral", None, None, None
            self._last_time = None
        now = utcnow()
        try:
            watts = float(power_w)
        except (TypeError, ValueError):
            return
        if self._last_time is not None:
            delta = (now - self._last_time).total_seconds()
            if 0 < delta <= _MAX_GAP_SECONDS and watts > 0:
                self._value += watts * delta / 3_600_000
        self._last_time = now
