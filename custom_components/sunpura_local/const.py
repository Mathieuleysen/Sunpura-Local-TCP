"""Constants for the Sunpura Local Battery integration."""

from __future__ import annotations

DOMAIN = "sunpura_local"

# Config entry keys (data)
CONF_HOST = "host"
CONF_PORT = "port"
CONF_NAME = "name"

# Options
CONF_MODBUS = "modbus_telemetry"   # read temperatures/status/counters via DataTransmission
CONF_DEV_MODE = "developer_mode"   # register raw debug services

# Default connection values
DEFAULT_HOST = "192.168.0.1"
DEFAULT_PORT = 8080
DEFAULT_NAME = "Sunpura Battery"
DEFAULT_TIMEOUT = 10        # seconds – TCP connect timeout
REQUEST_TIMEOUT = 8         # seconds – wait for a JSON reply
SET_TIMEOUT = 5             # seconds – wait for a write acknowledgement

POLL_INTERVAL = 6           # seconds – fast EnergyParameter poll
MIN_POLL_INTERVAL = 6       # seconds – hard floor to avoid flooding the device
SLOW_INTERVAL = 60          # seconds – one full round of slow reads
FAILURE_TOLERANCE = 5       # fast polls that may fail before entities go unavailable
RECONNECT_AFTER_TIMEOUTS = 3  # unanswered requests in a row before the socket is reopened
COUNTER_CONFIRMATIONS = 3     # reads in a row before a counter that went back is believed
ZERO_REPLY_CONFIRMATIONS = 3  # all-zero battery replies in a row before they are believed
MAX_BATTERY_POWER_W = 2400  # watts – rated max charge/discharge

# ─── Control registers (JSON "Energycontrolparameters") ─────────────────────
REG_EMS_ENABLE      = "3000"   # 0 = off, 1 = on
REG_CONTROL_TIME1   = "3003"   # first time slot – the power setpoint lives here
REG_AI_SMART_CHARGE = "3021"   # 0 = off, 1 = on
REG_AI_SMART_DISC   = "3022"   # 0 = off, 1 = on
REG_MIN_SOC         = "3023"   # minimum discharge SOC
REG_MAX_SOC         = "3024"   # maximum charge SOC
REG_CUSTOM_MODE     = "3030"   # 0 = off, 1 = on
REG_MAX_FEED_POWER  = "3039"   # max feed power in W

READBACK_REGISTERS = [3000, 3003, 3021, 3022, 3023, 3024, 3030, 3039]

# Time-slot format: "switch,start,end,power,0,mode,0,0,0,chargingSOC,dischargingSOC"
#   register power negative → charge, positive → discharge
SLOT_DISABLED = "0,00:00,00:00,0,0,0,0,0,0,100,10"
DEFAULT_MAX_SOC = 100
DEFAULT_MIN_SOC = 10

# Work modes
MODE_SELF_CONSUMPTION = "Self-Consumption (AI)"
MODE_CUSTOM           = "Custom / Manual"
MODE_DISABLED         = "Disabled"
WORK_MODES = [MODE_SELF_CONSUMPTION, MODE_CUSTOM, MODE_DISABLED]

MODE_REGISTERS = {
    MODE_SELF_CONSUMPTION: {
        REG_EMS_ENABLE:      "1",
        REG_AI_SMART_CHARGE: "1",
        REG_AI_SMART_DISC:   "1",
        REG_CUSTOM_MODE:     "0",
    },
    MODE_CUSTOM: {
        REG_EMS_ENABLE:      "1",
        REG_AI_SMART_CHARGE: "0",
        REG_AI_SMART_DISC:   "0",
        REG_CUSTOM_MODE:     "1",
        REG_MAX_FEED_POWER:  str(MAX_BATTERY_POWER_W),
    },
    MODE_DISABLED: {
        REG_EMS_ENABLE: "0",
    },
}

# ─── DeviceManagement (WiFi dongle) registers ───────────────────────────────
# Only harmless registers are ever requested. Registers 7 and 54–57 hold
# credentials on this firmware and must never be read.
DM_SERIAL = 8
DM_MAC = 16
DM_MODEL_CODE = 20
DM_FIRMWARE = 21
DM_HW_VERSION = 22
DM_CLOCK = 31
DM_RSSI = 76
DM_IDENTITY_REGISTERS = [DM_SERIAL, DM_MAC, DM_MODEL_CODE, DM_FIRMWARE, DM_HW_VERSION]
DM_STATUS_REGISTERS = [DM_CLOCK, DM_RSSI]

# ─── Modbus registers via JSON "DataTransmission" (function 03, read only) ──
# Confirmed on a Sunpura S2400 (dongle fw 1.4.9.9.9.1.x), Nov 2026.
MODBUS_UNIT = 1
MODBUS_MAX_COUNT = 23       # largest block known to work through the pass-through

MB_TEMPS = (30073, 3)       # PV radiator, inverter, transformer (i16, 0.1 °C)
MB_STATUS = (65030, 23)     # 65033 available charge power, 65035/65037 nominal, 65039 fault, 65051 alarms
MB_COUNTERS = (52050, 4)    # 52050 charged, 52052 discharged (u32 low word first, 0.1 kWh)
MB_TO_GRID = (52080, 2)     # 52080 energy to grid (u32 low word first, 0.1 kWh)

MB_AVAILABLE_CHARGE_POWER = 65033
MB_NOMINAL_POWER = 65035
MB_NOMINAL_BATTERY_POWER = 65037
MB_DEVICE_STATUS = 65039    # 0 normal, 1 fault
MB_ALARM_FLAGS = 65051      # u32, bit meanings unknown

# Recovery charge: after a restart the battery force-charges to this SOC
RECOVERY_SOC = 20
