"""Home Assistant-level tests against the fake battery."""
from __future__ import annotations

import pytest
from homeassistant.config_entries import ConfigEntryState
from homeassistant.core import HomeAssistant, State
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import device_registry as dr, entity_registry as er
from pytest_homeassistant_custom_component.common import (
    MockConfigEntry,
    mock_restore_cache,
    mock_restore_cache_with_extra_data,
)

from custom_components.sunpura_local.const import DOMAIN

from .conftest import make_entry, run_all_slow_jobs

E = "01KQYSS9V303BWR7EWPRM8XG5B"


async def _setup(hass: HomeAssistant, entry: MockConfigEntry) -> None:
    entry.add_to_hass(hass)
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()


def _st(hass, entity_id):
    state = hass.states.get(entity_id)
    assert state is not None, f"{entity_id} missing; have {sorted(hass.states.async_entity_ids())}"
    return state


async def test_setup_and_values(hass, battery):
    entry = make_entry(battery)
    await _setup(hass, entry)
    assert entry.state is ConfigEntryState.LOADED
    await run_all_slow_jobs(hass, entry)

    # fast sensors (entity ids as in v1.0)
    assert _st(hass, "sensor.sunpura_battery_battery_soc").state == "10"
    assert _st(hass, "sensor.sunpura_battery_battery_discharging_power").state == "4.0"
    assert _st(hass, "sensor.sunpura_battery_ac_charging_power").state == "0.0"
    assert _st(hass, "sensor.sunpura_battery_ac_power").state == "-1.0"
    # slow / Modbus
    assert _st(hass, "sensor.sunpura_battery_pv_radiator_temperature").state == "40.0"
    assert _st(hass, "sensor.sunpura_battery_inverter_temperature").state == "41.0"
    assert _st(hass, "sensor.sunpura_battery_transformer_temperature").state == "62.6"
    assert _st(hass, "sensor.sunpura_battery_available_charge_power").state == "2327"
    assert _st(hass, "sensor.sunpura_battery_lifetime_energy_charged").state == "1825.1"
    assert _st(hass, "sensor.sunpura_battery_lifetime_energy_discharged").state == "1728.6"
    assert _st(hass, "binary_sensor.sunpura_battery_fault").state == "off"
    assert _st(hass, "sensor.sunpura_battery_alarm_flags").state == "0"
    assert _st(hass, "sensor.sunpura_battery_wifi_signal").state == "-58"
    # control read-back
    assert _st(hass, "number.sunpura_battery_power_setpoint").state == "-2400"
    assert _st(hass, "select.sunpura_battery_work_mode").state == "Custom / Manual"
    assert _st(hass, "number.sunpura_battery_minimum_soc").state == "10"
    assert _st(hass, "number.sunpura_battery_maximum_soc").state == "98"
    assert _st(hass, "switch.sunpura_battery_ems_enabled").state == "on"
    # no raw replies stored in attributes any more
    for state in hass.states.async_all():
        if state.entity_id.startswith(("sensor.sunpura", "number.sunpura", "select.sunpura", "switch.sunpura")):
            assert "last_set_response" not in state.attributes
            assert "register_scan" not in state.attributes
    # device identity
    device = dr.async_get(hass).async_get_device(identifiers={(DOMAIN, "A24AM250706077")})
    assert device is not None
    assert device.serial_number == "A24AM250706077"
    assert device.sw_version == "1.4.9.9.9.1.0"
    assert device.manufacturer == "Sunpura"


async def test_never_reads_credential_registers(hass, battery):
    entry = make_entry(battery)
    await _setup(hass, entry)
    for _ in range(3):
        await run_all_slow_jobs(hass, entry)
    asked = {int(a) for r in battery.requests_for("DeviceManagement") for a in r.get("RegDeviceManagementAddr", [])}
    assert asked, "dongle was never queried"
    assert not asked & {7, 54, 55, 56, 57}
    # nothing with the secret anywhere in HA state
    for state in hass.states.async_all():
        assert "TopSecretPassword" not in str(state.as_dict())


async def test_only_small_read_only_modbus_requests(hass, battery):
    entry = make_entry(battery)
    await _setup(hass, entry)
    for _ in range(3):
        await run_all_slow_jobs(hass, entry)
    frames = [r["SetCommand"]["TransmittedData"] for r in battery.requests_for("DataTransmission")]
    assert frames
    for frame in frames:
        b = [int(x, 16) for x in frame.split()]
        assert b[1] == 3                       # read holding registers only
        assert (b[4] << 8 | b[5]) <= 23        # small blocks


async def test_one_slow_request_per_fast_poll(hass, battery):
    entry = make_entry(battery)
    await _setup(hass, entry)
    coordinator = entry.runtime_data
    for job in coordinator._jobs:
        job.next_due = 0.0
    before = len(battery.requests)
    await coordinator.async_refresh()
    sent = battery.requests[before:]
    assert len(sent) == 2                      # EnergyParameter + one slow job
    assert sent[0].get("Get") == "EnergyParameter"


async def test_modbus_off_by_default_means_no_datatransmission(hass, battery):
    entry = make_entry(battery, modbus=False)
    await _setup(hass, entry)
    for _ in range(2):
        await run_all_slow_jobs(hass, entry)
    assert not battery.requests_for("DataTransmission")
    assert _st(hass, "sensor.sunpura_battery_inverter_temperature").state == "unavailable"
    # control read-back still works without Modbus
    assert _st(hass, "select.sunpura_battery_work_mode").state == "Custom / Manual"


async def test_zero_temperatures_mean_unavailable(hass, battery):
    for reg in (30073, 30074, 30075):
        battery.state.modbus[reg] = 0
    entry = make_entry(battery)
    await _setup(hass, entry)
    await run_all_slow_jobs(hass, entry)
    assert _st(hass, "sensor.sunpura_battery_inverter_temperature").state == "unavailable"


async def test_setpoint_write_and_readback(hass, battery):
    entry = make_entry(battery)
    await _setup(hass, entry)
    await hass.services.async_call(
        "number", "set_value", {"entity_id": "number.sunpura_battery_power_setpoint", "value": 800}, blocking=True
    )
    # charge 800 W → register −800, SOC bounds from the battery's own limits (98/10)
    assert battery.state.control["3003"] == "1,00:00,23:59,-800,0,6,0,0,0,98,10"
    assert battery.state.control["3000"] == "1"
    assert _st(hass, "number.sunpura_battery_power_setpoint").state == "800"
    write = battery.requests_for("Energycontrolparameters")[-2]
    assert set(write["SetControlInfo"]) == {"3000", "3003"}   # never mixed with mode registers

    await hass.services.async_call(
        "number", "set_value", {"entity_id": "number.sunpura_battery_power_setpoint", "value": -300}, blocking=True
    )
    assert battery.state.control["3003"].split(",")[3] == "300"
    assert _st(hass, "number.sunpura_battery_power_setpoint").state == "-300"

    await hass.services.async_call(
        "number", "set_value", {"entity_id": "number.sunpura_battery_power_setpoint", "value": 0}, blocking=True
    )
    assert battery.state.control["3003"] == "0,00:00,00:00,0,0,0,0,0,0,100,10"
    assert _st(hass, "number.sunpura_battery_power_setpoint").state == "0"


async def test_ignored_write_raises(hass, battery):
    entry = make_entry(battery)
    await _setup(hass, entry)
    battery.ignore_sets = True
    with pytest.raises(HomeAssistantError, match="not applied"):
        await hass.services.async_call(
            "number", "set_value", {"entity_id": "number.sunpura_battery_power_setpoint", "value": 500}, blocking=True
        )
    # state keeps showing what the battery really does
    assert _st(hass, "number.sunpura_battery_power_setpoint").state == "-2400"


async def test_rejected_write_raises(hass, battery):
    entry = make_entry(battery)
    await _setup(hass, entry)
    battery.reject_sets = True
    with pytest.raises(HomeAssistantError, match="rejected"):
        await hass.services.async_call(
            "select", "select_option",
            {"entity_id": "select.sunpura_battery_work_mode", "option": "Disabled"}, blocking=True,
        )


async def test_work_mode_and_soc_limits(hass, battery):
    entry = make_entry(battery)
    await _setup(hass, entry)
    await hass.services.async_call(
        "select", "select_option",
        {"entity_id": "select.sunpura_battery_work_mode", "option": "Self-Consumption (AI)"}, blocking=True,
    )
    assert battery.state.control["3021"] == "1" and battery.state.control["3030"] == "0"
    assert _st(hass, "select.sunpura_battery_work_mode").state == "Self-Consumption (AI)"
    await hass.services.async_call(
        "number", "set_value", {"entity_id": "number.sunpura_battery_maximum_soc", "value": 95}, blocking=True
    )
    assert battery.state.control["3024"] == "95"
    assert _st(hass, "number.sunpura_battery_maximum_soc").state == "95"


async def test_energy_continues_from_v10_value_without_jump(hass, battery):
    """Upgrade: v1.0 restored 100.293 kWh (no extra data). Counter says 1825.1."""
    mock_restore_cache(hass, [State("sensor.sunpura_battery_energy_charged", "100.293")])
    entry = make_entry(battery)
    await _setup(hass, entry)
    await run_all_slow_jobs(hass, entry)
    assert _st(hass, "sensor.sunpura_battery_energy_charged").state == "100.293"   # no jump to 1825
    battery.state.set_counter(52050, 1826.6)                                        # +1.5 kWh
    await run_all_slow_jobs(hass, entry)
    assert float(_st(hass, "sensor.sunpura_battery_energy_charged").state) == pytest.approx(101.793, abs=1e-3)


async def test_energy_continues_across_restart_including_offline_energy(hass, battery):
    extra = {"value": 101.793, "mode": "counter", "base": 100.293, "ref": 1825.1, "last_counter": 1826.6}
    mock_restore_cache_with_extra_data(hass, [(State("sensor.sunpura_battery_energy_charged", "101.793"), extra)])
    battery.state.set_counter(52050, 1828.6)      # 2 kWh charged while HA was down
    entry = make_entry(battery)
    await _setup(hass, entry)
    await run_all_slow_jobs(hass, entry)
    assert float(_st(hass, "sensor.sunpura_battery_energy_charged").state) == pytest.approx(103.793, abs=1e-3)


async def test_energy_counter_reset_does_not_drop(hass, battery):
    mock_restore_cache(hass, [State("sensor.sunpura_battery_energy_charged", "100.0")])
    entry = make_entry(battery)
    await _setup(hass, entry)
    await run_all_slow_jobs(hass, entry)
    battery.state.set_counter(52050, 3.0)          # e.g. new inverter
    await run_all_slow_jobs(hass, entry)
    assert float(_st(hass, "sensor.sunpura_battery_energy_charged").state) == pytest.approx(100.0)
    battery.state.set_counter(52050, 4.5)
    await run_all_slow_jobs(hass, entry)
    assert float(_st(hass, "sensor.sunpura_battery_energy_charged").state) == pytest.approx(101.5)


async def test_energy_integrates_without_modbus(hass, battery, freezer):
    mock_restore_cache(hass, [State("sensor.sunpura_battery_energy_charged", "10.0")])
    battery.state.ac_charging = 36000   # 3600 W in tenths
    entry = make_entry(battery, modbus=False)
    await _setup(hass, entry)
    coordinator = entry.runtime_data
    freezer.tick(10)
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    # 3600 W for 10 s = 0.01 kWh
    assert float(_st(hass, "sensor.sunpura_battery_energy_charged").state) == pytest.approx(10.01, abs=1e-3)


async def test_recovery_charge_detection(hass, battery):
    battery.state.soc = 0
    entry = make_entry(battery)
    await _setup(hass, entry)
    coordinator = entry.runtime_data
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert _st(hass, "binary_sensor.sunpura_battery_recovery_charge").state == "on"
    battery.state.soc = 15
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert _st(hass, "binary_sensor.sunpura_battery_recovery_charge").state == "on"
    battery.state.soc = 20
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert _st(hass, "binary_sensor.sunpura_battery_recovery_charge").state == "off"


async def test_outage_then_recovery(hass, battery):
    entry = make_entry(battery)
    await _setup(hass, entry)
    coordinator = entry.runtime_data
    coordinator.client._lock  # noqa: B018
    battery.mute = True
    # shorten the wait so the test is quick
    import custom_components.sunpura_local.coordinator as coord_mod
    coord_mod.REQUEST_TIMEOUT = 0.2
    for _ in range(6):
        await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert _st(hass, "sensor.sunpura_battery_battery_soc").state == "unavailable"
    battery.mute = False
    battery.state.soc = 12          # came back below 20 % after the outage
    coord_mod.REQUEST_TIMEOUT = 8
    await coordinator.async_refresh()
    await hass.async_block_till_done()
    assert _st(hass, "sensor.sunpura_battery_battery_soc").state == "12"
    assert _st(hass, "binary_sensor.sunpura_battery_recovery_charge").state == "on"


async def test_dev_services_only_in_developer_mode(hass, battery):
    entry = make_entry(battery, dev=False)
    await _setup(hass, entry)
    assert not hass.services.has_service(DOMAIN, "try_command")
    assert not hass.services.has_service(DOMAIN, "scan_power_registers")
    assert not hass.services.has_service(DOMAIN, "probe_fast_command")


async def test_dev_services_return_response_and_block_secrets(hass, battery):
    entry = make_entry(battery, dev=True)
    await _setup(hass, entry)
    resp = await hass.services.async_call(
        DOMAIN, "read_registers", {"addresses": [3023, 3024]}, blocking=True, return_response=True
    )
    assert resp == {"registers": {"3023": "10", "3024": "98"}}
    with pytest.raises(HomeAssistantError, match="blocked"):
        await hass.services.async_call(
            DOMAIN, "try_command",
            {"direction": "Get", "command": "DeviceManagement", "payload": {"RegDeviceManagementAddr": [50, 56, 57]}},
            blocking=True, return_response=True,
        )
    with pytest.raises(HomeAssistantError, match="read function"):
        await hass.services.async_call(
            DOMAIN, "try_command",
            {"direction": "Set", "command": "DataTransmission",
             "payload": {"SetCommand": {"FunctionCode": 6, "TransmittedData": "01 06 00 00 00 01 48 0A"}}},
            blocking=True, return_response=True,
        )
    # unload removes the services
    assert await hass.config_entries.async_unload(entry.entry_id)
    assert not hass.services.has_service(DOMAIN, "try_command")


async def test_upgrade_keeps_v10_entity_ids(hass, battery):
    """Entities registered by v1.0 keep their entity_id and get the new features."""
    entry = make_entry(battery)
    entry.add_to_hass(hass)
    registry = er.async_get(hass)
    for platform, key, object_id in [
        ("sensor", "ac_charging_power", "sunpura_battery_ac_charging_power"),
        ("sensor", "energy_charged", "sunpura_battery_energy_charged"),
        ("number", "power_setpoint", "sunpura_battery_power_setpoint"),
        ("select", "work_mode", "sunpura_battery_work_mode"),
        ("switch", "ems_enabled", "sunpura_battery_ems_enabled"),
    ]:
        registry.async_get_or_create(platform, DOMAIN, f"{E}_{key}", suggested_object_id=object_id, config_entry=entry)
    # pre-existing v1.0 device identified only by host:port
    dr.async_get(hass).async_get_or_create(
        config_entry_id=entry.entry_id, identifiers={(DOMAIN, f"127.0.0.1:{battery.port}")},
        name="Sunpura Battery", manufacturer="Mathieu",
    )
    assert await hass.config_entries.async_setup(entry.entry_id)
    await hass.async_block_till_done()
    assert hass.states.get("number.sunpura_battery_power_setpoint") is not None
    assert hass.states.get("sensor.sunpura_battery_energy_charged") is not None
    devices = dr.async_entries_for_config_entry(dr.async_get(hass), entry.entry_id)
    assert len(devices) == 1                                   # merged, not duplicated
    assert devices[0].manufacturer == "Sunpura"
    assert (DOMAIN, "A24AM250706077") in devices[0].identifiers


async def test_options_flow_enables_modbus_with_single_reload(hass, battery):
    entry = make_entry(battery, modbus=False)
    await _setup(hass, entry)
    reloads = []
    original = hass.config_entries.async_reload

    async def counting_reload(entry_id):
        reloads.append(entry_id)
        return await original(entry_id)

    hass.config_entries.async_reload = counting_reload
    result = await hass.config_entries.options.async_init(entry.entry_id)
    result = await hass.config_entries.options.async_configure(
        result["flow_id"],
        {"host": "127.0.0.1", "port": battery.port, "name": "Sunpura Battery",
         "modbus_telemetry": True, "developer_mode": False},
    )
    await hass.async_block_till_done()
    assert result["type"] == "create_entry"
    assert entry.options["modbus_telemetry"] is True
    assert len(reloads) == 1
    assert entry.runtime_data.modbus_enabled is True
