"""Protocol-level tests for the TCP client, against the fake battery."""
from __future__ import annotations

import asyncio

import pytest

from custom_components.sunpura_local.tcp_client import (
    ModbusError,
    SunpuraBatteryClient,
    SunpuraConnectionError,
    _extract_objects,
    parse_read_reply,
)

# Real replies captured from Mathieu's S2400 on 29 Nov 2026
REAL_TEMPS_IDLE = "01 03 06 01 1B 01 18 01 61 05 25 "
REAL_TEMPS_LOAD = "01 03 06 01 90 01 9A 02 72 40 2F "
REAL_COUNTERS = "01 03 08 47 4B 00 00 43 86 00 00 DF 68 "
REAL_EXCEPTION = "01 83 0A C1 37 "


def test_parse_real_replies():
    assert parse_read_reply(REAL_TEMPS_IDLE, 1, 3, 3) == [283, 280, 353]
    assert parse_read_reply(REAL_TEMPS_LOAD, 1, 3, 3) == [400, 410, 626]
    assert parse_read_reply(REAL_COUNTERS, 1, 3, 4) == [18251, 0, 17286, 0]
    with pytest.raises(ModbusError) as err:
        parse_read_reply(REAL_EXCEPTION, 1, 3, 80)
    assert err.value.code == 0x0A


def test_parse_rejects_bad_crc_and_length():
    with pytest.raises(ValueError):
        parse_read_reply("01 03 06 01 1B 01 18 01 61 05 26", 1, 3, 3)  # CRC off by one
    with pytest.raises(ValueError):
        parse_read_reply(REAL_TEMPS_IDLE, 1, 3, 4)  # asked for 4 words, got 3


def test_extract_split_glued_and_strings():
    buf = bytearray(b'garbage{"a": 1}{"b": "x}{y", "c": {"d": 2}}{"incompl')
    assert _extract_objects(buf) == [{"a": 1}, {"b": "x}{y", "c": {"d": 2}}]
    assert bytes(buf) == b'{"incompl'
    buf += b'ete": true}'
    assert _extract_objects(buf) == [{"incomplete": True}]
    assert not buf


async def test_basic_reads(battery):
    client = SunpuraBatteryClient("127.0.0.1", battery.port)
    raw = await client.get_energy_parameters()
    assert raw["Storage_list"][0]["BatterySoc"] == 10
    assert await client.read_holding_registers(30073, 3) == [400, 410, 626]
    assert await client.get_control_parameters([3023, 3024]) == {"3023": "10", "3024": "98"}
    await client.async_close()


async def test_split_replies(battery):
    battery.split_replies = True
    client = SunpuraBatteryClient("127.0.0.1", battery.port)
    raw = await client.get_energy_parameters()
    assert raw["Storage_list"][0]["StorageSN"] == "A24AM250706077"
    await client.async_close()


async def test_late_reply_is_not_given_to_next_request(battery):
    """v1.0 bug: a reply arriving after a timeout was read by the next request."""
    client = SunpuraBatteryClient("127.0.0.1", battery.port)
    battery.delay_next = 1.2
    assert await client.get_control_parameters([3023], timeout=0.5) is None   # times out
    await asyncio.sleep(1.0)                                                   # late reply lands in socket
    raw = await client.get_energy_parameters(timeout=2)
    assert raw is not None and raw["Response"] == "EnergyParameter"           # not the stale ControlInfo
    await client.async_close()


async def test_reply_without_serial_matches_on_command(battery):
    battery.echo_serial = False
    client = SunpuraBatteryClient("127.0.0.1", battery.port)
    raw = await client.get_energy_parameters(timeout=2)
    assert raw["Response"] == "EnergyParameter"
    await client.async_close()


async def test_timeout_returns_none_and_keeps_connection(battery):
    client = SunpuraBatteryClient("127.0.0.1", battery.port)
    battery.mute = True
    assert await client.get_energy_parameters(timeout=0.3) is None
    battery.mute = False
    assert (await client.get_energy_parameters(timeout=2)) is not None
    assert battery.connections == 1
    await client.async_close()


async def test_modbus_exception_raised(battery):
    client = SunpuraBatteryClient("127.0.0.1", battery.port)
    with pytest.raises(ModbusError) as err:
        await client.read_holding_registers(40000, 2)
    assert err.value.code == 0x02
    with pytest.raises(ValueError):
        await client.read_holding_registers(30000, 80)  # refused client-side, never sent
    assert not [r for r in battery.requests if "80" in str(r.get("SetCommand"))]
    await client.async_close()


async def test_connection_refused(socket_enabled):
    client = SunpuraBatteryClient("127.0.0.1", 1, connect_timeout=1)
    with pytest.raises(SunpuraConnectionError):
        await client.get_energy_parameters()


async def test_reconnect_after_server_drop(battery):
    client = SunpuraBatteryClient("127.0.0.1", battery.port)
    assert await client.get_energy_parameters() is not None
    battery.drop_connections()          # battery closes the socket
    await asyncio.sleep(0.05)
    # the next request either fails cleanly or reconnects – never hangs or crashes
    try:
        await client.get_energy_parameters(timeout=1)
    except SunpuraConnectionError:
        pass
    assert await client.get_energy_parameters(timeout=2) is not None
    assert battery.connections == 2
    await client.async_close()
