"""Fixtures for the Sunpura Local tests."""
from __future__ import annotations

import time

import pytest
from pytest_homeassistant_custom_component.common import MockConfigEntry

from custom_components.sunpura_local.const import CONF_DEV_MODE, CONF_MODBUS, DOMAIN

from .fake_battery import FakeBattery


@pytest.fixture(autouse=True)
def auto_enable_custom_integrations(enable_custom_integrations):
    yield


@pytest.fixture
async def battery(socket_enabled):
    fake = FakeBattery()
    await fake.start()
    yield fake
    await fake.stop()


def make_entry(battery: FakeBattery, modbus: bool = True, dev: bool = False, entry_id: str = "01KQYSS9V303BWR7EWPRM8XG5B") -> MockConfigEntry:
    return MockConfigEntry(
        domain=DOMAIN,
        title="Sunpura Battery",
        unique_id=f"127.0.0.1:{battery.port}",
        entry_id=entry_id,
        data={"host": "127.0.0.1", "port": battery.port, "name": "Sunpura Battery"},
        options={CONF_MODBUS: modbus, CONF_DEV_MODE: dev},
    )


async def run_all_slow_jobs(hass, entry) -> None:
    """Make every slow job due and run fast polls until each has run once."""
    coordinator = entry.runtime_data
    for job in coordinator._jobs:
        job.next_due = 0.0
    for _ in range(len(coordinator._jobs) + 1):
        await coordinator.async_refresh()
    await hass.async_block_till_done()
