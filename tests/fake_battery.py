"""Simulated Sunpura/AECC battery for tests.

Speaks the JSON-over-TCP protocol including the DataTransmission Modbus
pass-through. Register contents are taken from a real S2400 (29 Nov 2026).
"""

from __future__ import annotations

import asyncio
import json
from dataclasses import dataclass, field
from typing import Any


def crc(data: bytes) -> bytes:
    c = 0xFFFF
    for b in data:
        c ^= b
        for _ in range(8):
            c = (c >> 1) ^ 0xA001 if c & 1 else c >> 1
    return bytes((c & 0xFF, c >> 8))


def extract(buf: bytearray) -> list[dict]:
    out = []
    while True:
        s = buf.find(b"{")
        if s < 0:
            buf.clear()
            return out
        del buf[:s]
        depth, ins, esc, end = 0, False, False, -1
        for i, ch in enumerate(buf):
            if ins:
                if esc:
                    esc = False
                elif ch == 0x5C:
                    esc = True
                elif ch == 0x22:
                    ins = False
            elif ch == 0x22:
                ins = True
            elif ch == 0x7B:
                depth += 1
            elif ch == 0x7D:
                depth -= 1
                if depth == 0:
                    end = i + 1
                    break
        if end < 0:
            return out
        out.append(json.loads(bytes(buf[:end])))
        del buf[:end]


@dataclass
class BatteryState:
    soc: int = 10
    ac_charging: int = 0          # tenths of W
    discharging: int = 40         # tenths of W
    battery_charging: int = 0
    ac_in: int = -10
    control: dict[str, str] = field(default_factory=lambda: {
        "3000": "1", "3001": "0", "3002": "0",
        "3003": "1,00:00,23:59,2400,0,6,0,0,0,100,10",
        "3004": "0,00:00,00:00,0,0,0,0,0,0,100,10",
        "3021": "0", "3022": "0", "3023": "10", "3024": "98", "3030": "1", "3039": "2400",
    })
    device_mgmt: dict[int, str] = field(default_factory=lambda: {
        7: "123456", 8: "A24AM250706077", 16: "28:37:2f:f1:98:a4", 20: "GTSW0000",
        21: "1.4.9.9.9.1.0", 22: "V1.0", 30: "GMT+8", 31: "2026-11-29 22:25:33",
        54: "secret-key", 56: "TestSSID", 57: "TopSecretPassword", 76: "-58",
    })
    modbus: dict[int, int] = field(default_factory=dict)

    def __post_init__(self) -> None:
        if not self.modbus:
            temps = [400, 410, 626]
            status = [20, 4, 0, 2327, 0, 2400, 0, 2400, 0, 0, 0, 0, 0, 0, 1, 0, 0, 0, 0, 0, 0, 0, 0]
            counters = [18251, 0, 17286, 0]
            for i, w in enumerate(temps):
                self.modbus[30073 + i] = w
            for i, w in enumerate(status):
                self.modbus[65030 + i] = w
            for i, w in enumerate(counters):
                self.modbus[52050 + i] = w
            self.modbus[52080] = 0
            self.modbus[52081] = 0

    def set_counter(self, reg: int, kwh: float) -> None:
        raw = int(round(kwh * 10))
        self.modbus[reg] = raw & 0xFFFF
        self.modbus[reg + 1] = raw >> 16


class FakeBattery:
    """asyncio TCP server. Behaviour switches are plain attributes."""

    def __init__(self) -> None:
        self.state = BatteryState()
        self.requests: list[dict] = []
        self.port = 0
        self._server: asyncio.base_events.Server | None = None
        # quirks
        self.mute = False                 # never answer
        self.ignore_sets = False          # accept writes silently without applying
        self.reject_sets = False          # answer with SetFailedField
        self.no_newline = True            # real firmware: replies not newline terminated
        self.split_replies = False        # send each reply in 3 pieces
        self.delay_next: float = 0.0      # delay the next reply by this many seconds
        self.echo_serial = True
        self.connections = 0
        self._writers: list[asyncio.StreamWriter] = []

    async def start(self) -> None:
        self._server = await asyncio.start_server(self._handle, "127.0.0.1", 0)
        self.port = self._server.sockets[0].getsockname()[1]

    async def stop(self) -> None:
        if self._server:
            self._server.close()
            for w in self._writers:
                w.close()
            try:
                await asyncio.wait_for(self._server.wait_closed(), 2)
            except asyncio.TimeoutError:
                pass

    def drop_connections(self) -> None:
        for w in self._writers:
            w.transport.abort()

    def requests_for(self, command: str) -> list[dict]:
        return [r for r in self.requests if r.get("Get") == command or r.get("Set") == command]

    async def _handle(self, reader: asyncio.StreamReader, writer: asyncio.StreamWriter) -> None:
        self.connections += 1
        self._writers.append(writer)
        buf = bytearray()
        try:
            while True:
                chunk = await reader.read(4096)
                if not chunk:
                    break
                buf += chunk
                for req in extract(buf):
                    self.requests.append(req)
                    if self.mute:
                        continue
                    reply = self._reply(req)
                    if reply is None:
                        continue
                    delay, self.delay_next = self.delay_next, 0.0
                    asyncio.get_running_loop().create_task(self._send(writer, reply, delay))
        except (ConnectionError, asyncio.CancelledError):
            pass
        finally:
            writer.close()

    async def _send(self, writer: asyncio.StreamWriter, reply: dict, delay: float) -> None:
        if delay:
            await asyncio.sleep(delay)
        data = json.dumps(reply).encode()
        if not self.no_newline:
            data += b"\n"
        try:
            if self.split_replies and len(data) > 6:
                third = len(data) // 3
                for part in (data[:third], data[third:2 * third], data[2 * third:]):
                    writer.write(part)
                    await writer.drain()
                    await asyncio.sleep(0.02)
            else:
                writer.write(data)
                await writer.drain()
        except ConnectionError:
            pass

    def _reply(self, req: dict) -> dict | None:
        s = self.state
        serial = req.get("SerialNumber")
        base: dict[str, Any] = {"Target": "HA"}
        if self.echo_serial:
            base["SerialNumber"] = serial
        if req.get("Get") == "EnergyParameter":
            return {**base, "Response": "EnergyParameter",
                    "SSumInfoList": {"AverageBatteryAverageSOC": s.soc, "ControlEnableStatus": int(s.control.get("3000", "1")),
                                     "MeterTotalActivePower": 0, "TotalACChargePower": s.ac_charging // 10,
                                     "TotalBackUpPower": 0, "TotalBatteryOutputPower": s.discharging // 10,
                                     "TotalChargePower": 0, "TotalGridOutputPower": -1, "TotalPVChargePower": 0,
                                     "TotalPVPower": 0, "TotalSmartLoadElectricalPower": 0},
                    "Storage_list": [{"AcChargingPower": s.ac_charging, "AcInActivePower": s.ac_in,
                                      "BatteryChargingPower": s.battery_charging, "BatteryDischargingPower": s.discharging,
                                      "BatterySoc": s.soc, "DevAddr": 1, "OffGridLoadPower": 0, "Pv1Power": 0,
                                      "Pv2Power": 0, "Pv3Power": 0, "Pv4Power": 0, "PvChargingPower": 0,
                                      "PvStringCount": 4, "StorageSN": "A24AM250706077", "StorageStatus": 1}]}
        if req.get("Get") == "Energycontrolparameters":
            addrs = [str(a) for a in req.get("RegControlAddr", [])]
            return {**base, "Response": "Energycontrolparameters",
                    "ControlInfo": {a: s.control.get(a, "0") for a in addrs}}
        if req.get("Set") == "Energycontrolparameters":
            values = req.get("SetControlInfo", {})
            if self.reject_sets:
                return {**base, "Response": "Energycontrolparameters", "SetFailedField": {k: "rejected" for k in values}}
            if self.ignore_sets:
                return None
            s.control.update({str(k): str(v) for k, v in values.items()})
            return {**base, "Response": "Energycontrolparameters", "SetParameters": values}
        if req.get("Get") == "DeviceManagement":
            addrs = req.get("RegDeviceManagementAddr", [])
            return {**base, "Response": "DeviceManagement",
                    "ControlInfo": {str(a): s.device_mgmt.get(int(a), "0") for a in addrs}}
        if req.get("Set") == "DataTransmission":
            cmd = req.get("SetCommand", {})
            frame = bytes(int(x, 16) for x in cmd.get("TransmittedData", "").split())
            unit, fc = frame[0], frame[1]
            start = (frame[2] << 8) | frame[3]
            count = (frame[4] << 8) | frame[5]
            assert crc(frame[:6]) == frame[6:8], "client sent bad CRC"
            assert fc in (3, 4), "client sent a non-read function code"
            if count > 23:
                pdu = bytes((unit, fc | 0x80, 0x0A))
            elif any(start + i not in s.modbus for i in range(count)):
                pdu = bytes((unit, fc | 0x80, 0x02))
            else:
                body = b"".join(s.modbus[start + i].to_bytes(2, "big") for i in range(count))
                pdu = bytes((unit, fc, len(body))) + body
            out = pdu + crc(pdu)
            return {**base, "Response": "DataTransmission",
                    "CommandResponse": {"FunctionCode": fc, "ControlState": "succeed",
                                        "TransmittedData": " ".join(f"{b:02X}" for b in out) + " "}}
        return None
