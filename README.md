# Sunpura Local TCP Control

[![hacs_badge](https://img.shields.io/badge/HACS-Custom-orange.svg)](https://github.com/hacs/integration)
[![GitHub release](https://img.shields.io/github/release/Mathieuleysen/Sunpura-Local-TCP.svg)](https://github.com/Mathieuleysen/Sunpura-Local-TCP/releases)
![Maintained](https://img.shields.io/badge/maintained-yes-brightgreen.svg)

A Home Assistant custom integration for **direct local control of Sunpura (AECC EMS) home batteries** over your LAN — no cloud, no external servers.

<p align="center">
  <img src="icon.png" alt="Sunpura Local TCP" width="120"/>
</p>

Developed and tested on a **Sunpura S2400** (WiFi dongle firmware 1.4.9.9.9.1.x). Other AECC-based batteries that speak the same local API on TCP port 8080 will probably work, but are untested.

---

## ✨ Features

- **Local only** — talks straight to the battery's WiFi dongle on TCP port 8080
- **Fast** — power and SOC every 6 s; slow values (temperatures, counters) once a minute, spread out so the fast sensors never wait
- **Power setpoint control** — charge or discharge at any wattage up to 2400 W
- **Real state, not assumptions** — work mode, setpoint and SOC limits are read back from the battery, also after a Home Assistant restart. Every write is verified; if the battery does not apply it, you get an error instead of a wrong state
- **Temperatures, fault status and lifetime counters** (optional Modbus telemetry)
- **Energy Dashboard ready** — kWh totals that follow the battery's own counters without a jump in your history
- **Recovery-charge detection** — knows when the battery is force-charging to 20 % after a restart, so your automations can stay out of its way
- **Robust protocol handling** — every reply is matched to its request; late or split replies can no longer end up in the wrong sensor

---

## 🔧 Requirements

- Home Assistant **2024.12** or newer (tested on 2026.2 and 2026.11)
- The battery on the **same local network** as Home Assistant, with a **fixed IP address**
- TCP port **8080** reachable from Home Assistant

> ⚠️ **The battery accepts only one local client at a time.** Disable this integration before connecting anything else to port 8080 (scripts, other integrations), and enable it again afterwards.

---

## 📦 Installation via HACS

1. Open **HACS** in Home Assistant
2. Click the three-dot menu → **Custom repositories**
3. Add `https://github.com/Mathieuleysen/Sunpura-Local-TCP` with type **Integration**
4. Search for **Sunpura Local TCP Control** and click **Download**
5. Restart Home Assistant

## ⚙️ Manual installation

1. Download the latest release from [GitHub Releases](https://github.com/Mathieuleysen/Sunpura-Local-TCP/releases)
2. Copy `custom_components/sunpura_local` into your Home Assistant `config/custom_components/` folder
3. Restart Home Assistant

---

## 🚀 Configuration

1. **Settings → Devices & services → Add integration**
2. Search for **Sunpura Battery (Local TCP)**
3. Enter the battery's **IP address**, port **8080** and a **name**. The connection is tested before the entry is created.

### Options (Configure button)

| Option | Default | What it does |
|---|---|---|
| IP address / port / name | – | Change the connection without removing the integration |
| **Modbus telemetry** | off | Reads temperatures, fault status, alarm flags and the battery's lifetime energy counters once a minute. Energy Charged/Discharged then follow those counters. |
| **Developer mode** | off | Registers the raw debug services (see below). Leave off for daily use. |

---

## 🖥️ Entities

**Control**

| Entity | Type | Description |
|---|---|---|
| Power Setpoint | Number | `+W` = charge, `−W` = discharge, `0` = idle. Shows what the battery reports. |
| Work Mode | Select | Self-Consumption (AI) / Custom / Manual / Disabled — read back from the battery |
| EMS Enabled | Switch | Master EMS on/off |
| Minimum SOC / Maximum SOC | Number (config) | Discharge floor and charge ceiling stored on the battery (registers 3023 / 3024) |

**Sensors — every poll (6 s)**

| Entity | Description |
|---|---|
| Battery SOC | State of charge (%) |
| AC Charging Power | Charging power from the grid (W) |
| Battery Discharging Power | Discharging power (W) |
| Battery Charging Power | Battery-side charging power (W) |
| AC Power | Signed AC power at the inverter (W) |
| Storage Status | Raw status code (diagnostic) |
| Backup Power, PV Power, Meter Power, Grid Output Power | Disabled by default — only useful with backup output, PV inputs or a CT meter |

**Sensors — once a minute (Modbus telemetry)**

| Entity | Description |
|---|---|
| PV Radiator / Inverter / Transformer Temperature | °C. Shown as unavailable when the inverter is asleep and reports exact zeros. |
| Fault | Problem sensor, register 65039 (0 = normal) |
| Alarm Flags | Raw alarm bitfield (diagnostic) |
| Available Charge Power | Headroom towards full charge from the current operating point. At idle this is the battery's current charge limit; while discharging it is that limit **plus** the discharge power. |
| Lifetime Energy Charged / Discharged | The battery's own counters (kWh) |
| Lifetime Energy to Grid, Nominal (Battery) Power | Disabled by default (diagnostic) |
| WiFi Signal | Dongle RSSI (dBm, diagnostic) |
| Clock Drift | Difference between the battery clock and Home Assistant (s, diagnostic) |

**Energy Dashboard**

| Entity | Description |
|---|---|
| Energy Charged / Energy Discharged | kWh totals for the Energy Dashboard. Without Modbus telemetry they integrate the power reading; with it they follow the battery's lifetime counters, **continuing from their current value** — your Energy Dashboard history does not jump. A counter reset (e.g. after an inverter replacement) is detected and absorbed. |

**Binary sensors**

| Entity | Description |
|---|---|
| Recovery Charge | On after a battery restart until the battery's forced charge reaches 20 % SOC. Setpoints are ignored by the battery meanwhile — use this as a condition in your automations. |

---

## 📐 Power setpoint

| Value | Effect |
|---|---|
| `+2400` | Charge at 2400 W |
| `0` | Idle |
| `−2400` | Discharge at 2400 W |

The setpoint is written as an all-day time slot (00:00–23:59) in register 3003, using the battery's own SOC limits, so a drifting battery clock cannot make it expire. Internally the sign is inverted (negative = charge); the integration handles that. Changing the setpoint takes about 2 s because the integration confirms the battery applied it.

### Example: zero-export / self-consumption automation

```yaml
triggers:
  - trigger: time_pattern
    seconds: "/10"
conditions:
  - condition: state
    entity_id: binary_sensor.sunpura_battery_recovery_charge
    state: "off"
actions:
  - variables:
      current: "{{ states('number.sunpura_battery_power_setpoint') | int(0) }}"
      net_grid_w: "{{ states('sensor.your_grid_power_w') | float(0) }}"   # + = import
      soc: "{{ states('sensor.sunpura_battery_battery_soc') | float(0) }}"
      min_soc: "{{ states('number.sunpura_battery_minimum_soc') | float(10) }}"
      max_soc: "{{ states('number.sunpura_battery_maximum_soc') | float(98) }}"
      target: >-
        {% set t = current - net_grid_w %}
        {% if soc < min_soc and t < 0 %}{% set t = 0 %}{% endif %}
        {% if soc >= max_soc and t > 0 %}{% set t = 0 %}{% endif %}
        {{ ([[t, 2400] | min, -2400] | max) | int }}
  - if: "{{ target != current and (net_grid_w | abs > 20 or target == 0) }}"
    then:
      - action: number.set_value
        continue_on_error: true
        target:
          entity_id: number.sunpura_battery_power_setpoint
        data:
          value: "{{ target }}"
```

---

## 🛠️ Developer services

Only available with **Developer mode** enabled. All results are returned as a **service response** (Developer Tools → Actions shows them; in scripts use `response_variable`). Nothing is stored in entity attributes or written to the log above DEBUG.

```yaml
action: sunpura_local.read_registers
data:
  addresses: [3000, 3003, 3023, 3024]
```

```yaml
action: sunpura_local.try_command
data:
  direction: Get
  command: EnergyParameter
```

```yaml
action: sunpura_local.set_raw_register   # no validation – you can misconfigure the battery
data:
  address: "3023"
  value: "10"
```

Safety limits built in: `DeviceManagement` requires explicit registers and refuses the credential registers (7, 54–57); `DataTransmission` only allows Modbus read functions (03/04).

---

## 📋 Register map (S2400, confirmed)

**Control registers** — JSON command `Energycontrolparameters`

| Register | Description |
|---|---|
| 3000 | EMS enable (0/1) |
| 3003 | Time slot 1 — `switch,start,end,power,0,mode,0,0,0,chargeSOC,dischargeSOC` (power negative = charge) |
| 3021 / 3022 | AI smart charge / discharge (0/1) |
| 3023 / 3024 | Minimum discharge SOC / maximum charge SOC (%) |
| 3030 | Custom mode (0/1) |
| 3039 | Max feed power (W) |

**Modbus registers** — read through the JSON `DataTransmission` pass-through, function 03, unit 1

| Register | Description |
|---|---|
| 30073–30075 | PV radiator, inverter, transformer temperature (int16, 0.1 °C) |
| 65033 | Available charge power (W) |
| 65035 / 65037 | Nominal power / nominal battery power (W) |
| 65039 | Device status (0 = normal) |
| 65051–65052 | Alarm flags (uint32) |
| 52050 / 52052 | Lifetime energy charged / discharged (uint32 low word first, 0.1 kWh) |
| 52080 | Lifetime energy to grid (uint32 low word first, 0.1 kWh) |

---

## 🔒 Security

The battery's local API on port 8080 has **no authentication**. Anyone on the same network can control the battery and read its configuration, **including the WiFi credentials stored in the dongle**. Put the battery on an isolated IoT network/VLAN or firewall port 8080 so only Home Assistant can reach it.

This integration never reads the credential registers and never stores raw battery replies in Home Assistant.

## ⚠️ Do not scan the battery

The pass-through only handles **small** Modbus reads (≤ 23 registers). Raw Modbus TCP on port 8080 answers with zero-filled frames, and flooding the dongle with requests can hang the link between dongle and inverter until a full power cycle. The integration only reads the known blocks above, at most one small request per poll.

---

## 🐛 Troubleshooting

**Entities unavailable**
- Is anything else connected to port 8080? Only one client is accepted.
- Can Home Assistant reach the battery IP? Check the log for `sunpura_local`.

**Temperatures unavailable**
- Enable **Modbus telemetry** in the options.
- At idle and minimum SOC the inverter may sleep and report zeros — the sensors then show unavailable on purpose.

**Setpoint ignored / "not applied" error**
- Work Mode must be **Custom / Manual**.
- Check **Recovery Charge**: after a restart the battery charges to 20 % and ignores setpoints until then.

**Battery data all zero, app shows 0 %**
- The dongle has lost its link to the inverter. Power-cycle the system (inverter off, AC off, battery off, wait, reverse order).

---

## 🧪 Development

Tests run against a simulated battery inside a real Home Assistant test environment:

```bash
pip install -r requirements_test.txt
pytest
```

See [CHANGELOG.md](CHANGELOG.md) for the release history.
