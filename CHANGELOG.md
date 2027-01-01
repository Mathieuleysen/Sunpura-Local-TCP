# Changelog

## v1.1.1 — 2027-01-01

### 🐛 Fixed
- **A single false 0 % reading no longer triggers the recovery charge.** After a short communication hiccup the battery can answer once with charge level, power and status all at 0. The integration now keeps the last good values and only accepts such a reply after 3 in a row (about 18 seconds). A real battery restart is still detected, about 12 seconds later than before. 
- **One bad counter reading can no longer add thousands of kWh to the Energy Dashboard.** If the battery's lifetime counters read 0 or go back, the energy totals hold until 3 reads in a row (about 3 minutes) confirm it. A real inverter swap is still handled.
- **Faster recovery from a dead connection.** After 3 unanswered requests in a row the connection is reopened.
- **Integration icon.** The icon now sits in `custom_components/sunpura_local/brand/`, where Home Assistant 2026.3 and later looks for it.

### 🔧 Improved
- **Fewer requests to the battery.** The periodic settings read is skipped when a write was just read back, and the "to grid" counter is only read when its sensor is enabled.

## v1.1.0 — 2026-11-30

A big reliability and feature update. Existing entities keep their entity IDs, your Energy Dashboard history is preserved, and the device is merged rather than duplicated — just update and restart.

### ✨ New
- **Temperatures**: PV radiator, inverter and transformer temperature (Modbus telemetry option).
- **Fault** binary sensor and **Alarm Flags** sensor.
- **Lifetime energy counters** read from the battery itself (charged, discharged, to grid).
- **Energy Charged / Energy Discharged now follow the battery's own counters** when Modbus telemetry is on — continuing from their current value, so the Energy Dashboard shows no jump. Counter resets (e.g. new inverter) are absorbed.
- **Recovery Charge** binary sensor: on after a battery restart until the forced charge reaches 20 %. Use it to pause your automations.
- **Minimum SOC / Maximum SOC** number entities (registers 3023 / 3024).
- **Available Charge Power**, **Battery Charging Power**, **AC Power**, **Storage Status**, **WiFi Signal**, **Clock Drift**; optional Backup/PV/Meter/Grid Output power (disabled by default).
- Device page now shows manufacturer, serial number, firmware and hardware version.
- **Options**: Modbus telemetry and Developer mode toggles.

### 🔧 Improved
- **Work mode, setpoint and SOC limits are read back from the battery** — correct after a Home Assistant restart instead of "unknown".
- **Every write is verified** by reading the registers back. A write the battery ignores or rejects now raises an error instead of showing a state that isn't real.
- The setpoint slot uses the battery's own SOC limits instead of fixed 100 / 10.
- Fast sensors still update every 6 s; slow reads are spread out (one small request per poll at most).
- The config flow tests the connection before creating the entry.
- Device is identified by serial number as well as IP, so it survives an IP change.
- Entity names via translations; diagnostic entities categorised.

### 🐛 Fixed
- **Replies are now matched to their request.** A late reply to a timed-out request could previously be read by the next request, so sensors could show stale or wrong data.
- JSON replies that arrive split over several packets or glued together are handled.
- A timed-out write was reported as successful.
- `set_max_soc` wrote register 3002 instead of 3024.
- Reconnect errors after a dropped connection escaped unhandled.
- Changing options reloaded the integration twice.
- Energy totals no longer integrate stale data across an outage.

### 🔒 Security
- Raw battery replies are **no longer stored in entity attributes** (`last_set_response`, `register_scan` removed). Those attributes ended up in the recorder database and could contain the dongle's WiFi credentials.
- Debug services are only registered in **Developer mode**, return their result as a service response, and refuse the credential registers and Modbus write functions.
- Removed `scan_power_registers` and `probe_fast_command`.

### ⚠️ Breaking changes
- `scan_power_registers` and `probe_fast_command` services removed.
- `try_command`, `read_registers` and `set_raw_register` require Developer mode and return a service response.
- The `last_set_response` and `register_scan` attributes are gone from the Power Setpoint entity.
- Minimum Home Assistant version is now 2024.12.

### Upgrade notes
- After updating, open the integration's **Configure** dialog and enable **Modbus telemetry** to get temperatures, fault status and battery-counted energy.
- The Power Setpoint now shows the battery's real value right after a restart. Automations that waited for it to become available will start acting immediately.
- If you previously used `try_command` or `read_registers`, consider purging the Power Setpoint entity's history (`recorder.purge_entities`) — older attributes may contain raw battery replies.

## v1.0.0
- First release: local TCP control, power setpoint, work mode, EMS switch, AC charging / discharging power, SOC, integrated energy totals, developer services.
