"""DataUpdateCoordinator for the Sunpura Local Battery integration.

Fast path (every POLL_INTERVAL s): one EnergyParameter request – power, SOC.
Slow path: at most ONE extra small request per fast cycle, round-robin, so the
power sensors never wait more than about a second:
  * control register read-back (work mode, setpoint slot, SOC limits)
  * dongle status (clock, WiFi signal)
  * Modbus blocks via DataTransmission (only with the Modbus option enabled):
    temperatures, status/fault, lifetime counters, energy to grid
"""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timedelta
import logging
import time
from collections.abc import Awaitable, Callable
from typing import Any

from homeassistant.config_entries import ConfigEntry
from homeassistant.core import HomeAssistant
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.update_coordinator import DataUpdateCoordinator, UpdateFailed
from homeassistant.util import dt as dt_util

from .const import (
    CONF_MODBUS,
    COUNTER_CONFIRMATIONS,
    DEFAULT_MAX_SOC,
    DEFAULT_MIN_SOC,
    DM_CLOCK,
    DM_FIRMWARE,
    DM_HW_VERSION,
    DM_IDENTITY_REGISTERS,
    DM_MODEL_CODE,
    DM_RSSI,
    DM_SERIAL,
    DM_STATUS_REGISTERS,
    DOMAIN,
    FAILURE_TOLERANCE,
    MB_COUNTERS,
    MB_DEVICE_STATUS,
    MB_STATUS,
    MB_TEMPS,
    MB_TO_GRID,
    MODE_CUSTOM,
    MODE_DISABLED,
    MODE_REGISTERS,
    MODE_SELF_CONSUMPTION,
    POLL_INTERVAL,
    MIN_POLL_INTERVAL,
    READBACK_REGISTERS,
    RECOVERY_SOC,
    REG_AI_SMART_CHARGE,
    REG_AI_SMART_DISC,
    REG_CONTROL_TIME1,
    REG_CUSTOM_MODE,
    REG_EMS_ENABLE,
    REG_MAX_SOC,
    REG_MIN_SOC,
    REQUEST_TIMEOUT,
    SET_TIMEOUT,
    SLOT_DISABLED,
    SLOW_INTERVAL,
    ZERO_REPLY_CONFIRMATIONS,
)
from .tcp_client import ModbusError, SunpuraBatteryClient, SunpuraConnectionError

_LOGGER = logging.getLogger(__name__)

# Storage_list power values arrive in tenths of a watt
_TENTHS_KEYS = {
    "PvChargingPower", "AcChargingPower", "BatteryDischargingPower",
    "AcInActivePower", "OffGridLoadPower", "BatteryChargingPower",
    "Pv1Power", "Pv2Power", "Pv3Power", "Pv4Power",
}

_SLOW_FAILURE_BACKOFF = 600   # s – pause a slow job after repeated failures
_SLOW_FAILURES_BEFORE_BACKOFF = 3
_CONTROL_READBACK_INTERVAL = 30


@dataclass
class _SlowJob:
    name: str
    func: Callable[[], Awaitable[None]]
    interval: float
    needs_modbus: bool = False
    next_due: float = 0.0
    failures: int = 0
    disabled: bool = False


@dataclass
class DeviceIdentity:
    serial: str | None = None
    firmware: str | None = None
    hw_version: str | None = None
    model_code: str | None = None


def _i16(word: int) -> int:
    return word - 0x10000 if word & 0x8000 else word


def parse_slot(slot: str | None) -> int | None:
    """Return the power setpoint (W, + = charge, − = discharge) encoded in a slot string."""
    if not slot:
        return None
    parts = slot.split(",")
    if len(parts) < 4:
        return None
    try:
        enabled = parts[0].strip() == "1"
        reg_power = int(float(parts[3]))
    except ValueError:
        return None
    return -reg_power if enabled else 0


class SunpuraLocalCoordinator(DataUpdateCoordinator[dict[str, Any]]):
    """Polls the battery and holds everything the entities show."""

    config_entry: ConfigEntry

    def __init__(
        self,
        hass: HomeAssistant,
        entry: ConfigEntry,
        client: SunpuraBatteryClient,
        poll_interval: int = POLL_INTERVAL,
    ) -> None:
        super().__init__(
            hass,
            _LOGGER,
            config_entry=entry,
            name=f"{DOMAIN}_{entry.title}",
            update_interval=timedelta(seconds=max(poll_interval, MIN_POLL_INTERVAL)),
        )
        self.client = client
        self.modbus_enabled: bool = bool(entry.options.get(CONF_MODBUS, False))

        self.identity = DeviceIdentity()
        self.control: dict[str, str] = {}
        self.modbus: dict[int, int] = {}            # register -> raw u16 word
        self.modbus_updated: dict[str, float] = {}  # job name -> monotonic time of last success
        self.wifi_rssi: int | None = None
        self.clock_drift: float | None = None

        self.recovery_active: bool = False
        self._failures = 0
        self._zero_replies = 0
        self._counter_doubts = 0
        self._in_outage = False
        self._last_good: dict[str, Any] | None = None

        start = time.monotonic()
        jobs = [
            _SlowJob("control", self._job_control, _CONTROL_READBACK_INTERVAL),
            _SlowJob("dongle", self._job_dongle, SLOW_INTERVAL),
            _SlowJob("temps", self._job_temps, SLOW_INTERVAL, needs_modbus=True),
            _SlowJob("status", self._job_status, SLOW_INTERVAL, needs_modbus=True),
            _SlowJob("counters", self._job_counters, SLOW_INTERVAL, needs_modbus=True),
            _SlowJob("to_grid", self._job_to_grid, SLOW_INTERVAL, needs_modbus=True),
        ]
        # Stagger: job i becomes due i fast cycles after start
        for i, job in enumerate(jobs):
            job.next_due = start + i * POLL_INTERVAL
        self._jobs = jobs

    # ── Setup ─────────────────────────────────────────────────────────────────

    async def _async_setup(self) -> None:
        """Connect and read identity + control state once before entities exist."""
        try:
            await self.client.async_connect()
        except SunpuraConnectionError as exc:
            raise UpdateFailed(str(exc)) from exc
        try:
            info = await self.client.get_device_management(DM_IDENTITY_REGISTERS)
        except SunpuraConnectionError:
            info = None
        if info:
            self.identity = DeviceIdentity(
                serial=_clean(info.get(str(DM_SERIAL))),
                firmware=_clean(info.get(str(DM_FIRMWARE))),
                hw_version=_clean(info.get(str(DM_HW_VERSION))),
                model_code=_clean(info.get(str(DM_MODEL_CODE))),
            )
        try:
            await self._job_control()
        except SunpuraConnectionError:
            pass

    # ── Fast poll ─────────────────────────────────────────────────────────────

    async def _async_update_data(self) -> dict[str, Any]:
        try:
            raw = await self.client.get_energy_parameters(timeout=REQUEST_TIMEOUT)
        except SunpuraConnectionError as exc:
            _LOGGER.debug("Poll failed: %s", exc)
            raw = None

        valid = bool(raw and raw.get("Storage_list") and raw.get("SSumInfoList"))
        if not valid:
            self._failures += 1
            if self._failures <= FAILURE_TOLERANCE and self._last_good is not None:
                return self._last_good
            self._in_outage = True
            raise UpdateFailed(
                f"No valid response from {self.client.host}:{self.client.port} "
                f"after {self._failures} consecutive failures"
            )

        assert raw is not None
        self._failures = 0

        # After a communication hiccup the dongle can answer once with SOC, power
        # and status all zero. Believe that only when it persists.
        if _is_zero_reply(raw):
            self._zero_replies += 1
            # Right after start-up there is nothing to hold on to: take it as is.
            if self._last_good is not None and self._zero_replies < ZERO_REPLY_CONFIRMATIONS:
                _LOGGER.debug("Ignoring all-zero reply %d/%d", self._zero_replies, ZERO_REPLY_CONFIRMATIONS)
                if not self._in_outage:
                    return self._last_good
                raise UpdateFailed("Battery answered with all-zero data – waiting for confirmation")
        else:
            self._zero_replies = 0

        self._last_good = raw
        self._update_recovery(raw)
        self._in_outage = False

        await self._run_one_slow_job()
        return raw

    def _update_recovery(self, raw: dict[str, Any]) -> None:
        soc = _to_float(((raw.get("Storage_list") or [{}])[0]).get("BatterySoc"))
        if soc is None:
            return
        if not self.recovery_active and soc < RECOVERY_SOC and (soc == 0 or self._in_outage):
            _LOGGER.info("Battery restart detected (SOC %s%%) – recovery charge to %d%% expected", soc, RECOVERY_SOC)
            self.recovery_active = True
        elif self.recovery_active and soc >= RECOVERY_SOC:
            _LOGGER.info("Recovery charge finished (SOC %s%%)", soc)
            self.recovery_active = False

    async def _run_one_slow_job(self) -> None:
        now = time.monotonic()
        due = [
            job for job in self._jobs
            if not job.disabled
            and job.next_due <= now
            and (self.modbus_enabled or not job.needs_modbus)
            and (job.name != "to_grid" or self._to_grid_wanted())
        ]
        if not due:
            return
        job = min(due, key=lambda j: j.next_due)
        try:
            await job.func()
        except ModbusError as exc:
            if exc.code == 0x02:
                _LOGGER.info("Slow read '%s' not supported by this firmware (%s) – disabled", job.name, exc)
                job.disabled = True
                return
            job.failures += 1
            _LOGGER.debug("Slow read '%s' failed: %s", job.name, exc)
        except (SunpuraConnectionError, ValueError) as exc:
            job.failures += 1
            _LOGGER.debug("Slow read '%s' failed: %s", job.name, exc)
        except Exception:  # never let a slow read break the fast poll
            job.failures += 1
            _LOGGER.exception("Slow read '%s' raised unexpectedly", job.name)
        else:
            job.failures = 0
        if job.failures >= _SLOW_FAILURES_BEFORE_BACKOFF:
            _LOGGER.debug("Slow read '%s' backing off for %ds", job.name, _SLOW_FAILURE_BACKOFF)
            job.failures = 0
            job.next_due = time.monotonic() + _SLOW_FAILURE_BACKOFF
        else:
            job.next_due = time.monotonic() + job.interval

    # ── Slow jobs ─────────────────────────────────────────────────────────────

    async def _job_control(self) -> None:
        regs = await self.client.get_control_parameters(READBACK_REGISTERS, timeout=REQUEST_TIMEOUT)
        if regs is None:
            raise ValueError("no control read-back")
        self.control.update(regs)
        # Also runs after every write: push back the periodic read-back so the
        # battery is not asked the same thing twice.
        for job in self._jobs:
            if job.name == "control":
                job.next_due = time.monotonic() + job.interval

    async def _job_dongle(self) -> None:
        info = await self.client.get_device_management(DM_STATUS_REGISTERS)
        if info is None:
            raise ValueError("no dongle status")
        rssi = _to_float(info.get(str(DM_RSSI)))
        self.wifi_rssi = int(rssi) if rssi is not None and rssi < 0 else None
        clock = _clean(info.get(str(DM_CLOCK)))
        self.clock_drift = None
        if clock:
            try:
                naive = datetime.strptime(clock, "%Y-%m-%d %H:%M:%S")
            except ValueError:
                pass
            else:
                device_time = naive.replace(tzinfo=dt_util.get_default_time_zone())
                self.clock_drift = round((device_time - dt_util.now()).total_seconds())

    async def _read_block(self, name: str, block: tuple[int, int]) -> None:
        start, count = block
        words = await self.client.read_holding_registers(start, count)
        if words is None:
            raise ValueError(f"no answer for {start} x{count}")
        for i, word in enumerate(words):
            self.modbus[start + i] = word
        self.modbus_updated[name] = time.monotonic()

    async def _job_temps(self) -> None:
        await self._read_block("temps", MB_TEMPS)

    async def _job_status(self) -> None:
        await self._read_block("status", MB_STATUS)

    async def _job_counters(self) -> None:
        start, count = MB_COUNTERS
        words = await self.client.read_holding_registers(start, count)
        if words is None:
            raise ValueError(f"no answer for {start} x{count}")
        # A lifetime counter never goes back, except after an inverter swap. A
        # single bad (e.g. all-zero) answer must not reach the energy totals:
        # the jump back up would be booked as thousands of kWh.
        doubtful = False
        for i in range(0, count, 2):
            new = words[i] | (words[i + 1] << 16)
            old_words = self.modbus.get(start + i), self.modbus.get(start + i + 1)
            if None in old_words:
                doubtful |= new == 0
            else:
                doubtful |= new < (old_words[0] | (old_words[1] << 16))
        if doubtful:
            self._counter_doubts += 1
            if self._counter_doubts < COUNTER_CONFIRMATIONS:
                _LOGGER.debug("Ignoring doubtful energy counters %s", words)
                return
        self._counter_doubts = 0
        for i, word in enumerate(words):
            self.modbus[start + i] = word
        self.modbus_updated["counters"] = time.monotonic()

    def _to_grid_wanted(self) -> bool:
        """Only ask for the grid counter when its sensor is enabled."""
        registry = er.async_get(self.hass)
        entity_id = registry.async_get_entity_id(
            "sensor", DOMAIN, f"{self.config_entry.entry_id}_lifetime_energy_to_grid"
        )
        entry = registry.async_get(entity_id) if entity_id else None
        return entry is not None and entry.disabled_by is None

    async def _job_to_grid(self) -> None:
        await self._read_block("to_grid", MB_TO_GRID)

    # ── Accessors for entities ────────────────────────────────────────────────

    @property
    def storage(self) -> dict[str, Any]:
        if not self.data:
            return {}
        return (self.data.get("Storage_list") or [{}])[0]

    @property
    def summary(self) -> dict[str, Any]:
        return self.data.get("SSumInfoList", {}) if self.data else {}

    def storage_val(self, key: str) -> float | int | None:
        val = _to_float(self.storage.get(key))
        if val is None:
            return None
        if key in _TENTHS_KEYS:
            return round(val / 10, 1)
        return int(val) if val == int(val) else val

    def summary_val(self, key: str) -> float | None:
        return _to_float(self.summary.get(key))

    def _fresh(self, job: str) -> bool:
        """Slow data counts as current for three slow rounds."""
        if not self.modbus_enabled:
            return False
        stamp = self.modbus_updated.get(job)
        return stamp is not None and time.monotonic() - stamp < 3 * SLOW_INTERVAL + 30

    def temperature(self, register: int) -> float | None:
        if not self._fresh("temps"):
            return None
        start, count = MB_TEMPS
        words = [self.modbus.get(start + i) for i in range(count)]
        if any(w is None for w in words) or all(w == 0 for w in words):
            return None  # inverter idle/asleep: it reports exact zeros
        return round(_i16(self.modbus[register]) * 0.1, 1)

    def status_word(self, register: int, signed: bool = False) -> int | None:
        if not self._fresh("status") or register not in self.modbus:
            return None
        word = self.modbus[register]
        return _i16(word) if signed else word

    def status_u32(self, register: int) -> int | None:
        if not self._fresh("status") or register not in self.modbus or register + 1 not in self.modbus:
            return None
        return self.modbus[register] | (self.modbus[register + 1] << 16)

    def lifetime_kwh(self, register: int) -> float | None:
        job = "to_grid" if register >= MB_TO_GRID[0] else "counters"
        if not self._fresh(job) or register not in self.modbus or register + 1 not in self.modbus:
            return None
        return round((self.modbus[register] | (self.modbus[register + 1] << 16)) * 0.1, 1)

    @property
    def fault(self) -> bool | None:
        status = self.status_word(MB_DEVICE_STATUS)
        return None if status is None else status != 0

    # Control state from read-back
    @property
    def setpoint_w(self) -> int | None:
        return parse_slot(self.control.get(REG_CONTROL_TIME1))

    @property
    def min_soc(self) -> int | None:
        return _to_int(self.control.get(REG_MIN_SOC))

    @property
    def max_soc(self) -> int | None:
        return _to_int(self.control.get(REG_MAX_SOC))

    @property
    def work_mode(self) -> str | None:
        if not self.control:
            return None
        if self.control.get(REG_EMS_ENABLE) == "0":
            return MODE_DISABLED
        if self.control.get(REG_CUSTOM_MODE) == "1":
            return MODE_CUSTOM
        if self.control.get(REG_AI_SMART_CHARGE) == "1" and self.control.get(REG_AI_SMART_DISC) == "1":
            return MODE_SELF_CONSUMPTION
        return None

    # ── Writes (always followed by a read-back) ──────────────────────────────

    async def _write(self, values: dict[str, str], what: str) -> None:
        try:
            reply = await self.client.set_control_parameters(values, timeout=SET_TIMEOUT)
        except SunpuraConnectionError as exc:
            raise HomeAssistantError(f"Sunpura: {what} failed – {exc}") from exc
        failed = (reply or {}).get("SetFailedField") or (reply or {}).get("SetFailedParameters")
        if failed:
            raise HomeAssistantError(f"Sunpura: battery rejected {what}: {failed}")
        if reply is None:
            _LOGGER.debug("%s: no acknowledgement – verifying by read-back", what)
        try:
            await self._job_control()
        except (SunpuraConnectionError, ValueError) as exc:
            if reply is None:
                raise HomeAssistantError(f"Sunpura: {what} not confirmed (no reply, read-back failed)") from exc
            return
        mismatched = {k: v for k, v in values.items() if k in self.control and self.control[k] != v}
        if mismatched:
            raise HomeAssistantError(
                f"Sunpura: {what} not applied – battery reports "
                + ", ".join(f"{k}={self.control[k]!r}" for k in mismatched)
            )
        # push the confirmed state to all entities right away
        self.async_update_listeners()

    async def async_set_power_setpoint(self, watts: float) -> None:
        """+W = charge, −W = discharge, 0 = idle. Writes slot 1 (register 3003)."""
        power_w = int(round(watts))
        if power_w == 0:
            slot = SLOT_DISABLED
        else:
            max_soc = self.max_soc or DEFAULT_MAX_SOC
            min_soc = self.min_soc or DEFAULT_MIN_SOC
            # 00:00–23:59 keeps the slot valid all day regardless of device clock drift
            slot = f"1,00:00,23:59,{-power_w},0,6,0,0,0,{max_soc},{min_soc}"
        # Only EMS enable + the slot: the battery rejects this write when the
        # work-mode registers are included.
        await self._write({REG_EMS_ENABLE: "1", REG_CONTROL_TIME1: slot}, f"setpoint {power_w:+d} W")

    async def async_set_work_mode(self, mode: str) -> None:
        registers = MODE_REGISTERS.get(mode)
        if registers is None:
            raise HomeAssistantError(f"Unknown work mode {mode!r}")
        await self._write(dict(registers), f"work mode {mode}")

    async def async_set_ems(self, enabled: bool) -> None:
        await self._write({REG_EMS_ENABLE: "1" if enabled else "0"}, "EMS " + ("on" if enabled else "off"))

    async def async_set_soc_limit(self, register: str, value: int) -> None:
        await self._write({register: str(int(value))}, f"SOC limit {register}={int(value)}")


def _is_zero_reply(raw: dict[str, Any]) -> bool:
    """True when SOC, status and every battery power in a reply are zero."""
    storage = (raw.get("Storage_list") or [{}])[0]
    if _to_float(storage.get("BatterySoc")) != 0:
        return False
    return not any(
        _to_float(storage.get(key))
        for key in ("StorageStatus", "AcChargingPower", "BatteryDischargingPower", "BatteryChargingPower")
    )


def _clean(value: Any) -> str | None:
    if value is None:
        return None
    text = str(value).strip()
    return None if text in ("", "NULL", "None") else text


def _to_float(value: Any) -> float | None:
    try:
        return float(value)
    except (TypeError, ValueError):
        return None


def _to_int(value: Any) -> int | None:
    val = _to_float(value)
    return None if val is None else int(val)
