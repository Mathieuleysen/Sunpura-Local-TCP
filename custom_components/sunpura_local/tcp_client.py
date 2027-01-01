"""Sunpura / AECC battery TCP protocol client.

One persistent TCP connection, one request at a time. Every request carries a
SerialNumber and only the reply with the same SerialNumber is accepted; late
replies to earlier (timed-out) requests are discarded instead of being handed
to the next caller.

The battery's JSON replies are not reliably newline-terminated and can arrive
split over several reads or glued together, so objects are cut out of the
byte stream by brace matching (string-aware) rather than by line.
"""

from __future__ import annotations

import asyncio
import json
import logging
from typing import Any

from .const import MODBUS_MAX_COUNT, MODBUS_UNIT, RECONNECT_AFTER_TIMEOUTS

_LOGGER = logging.getLogger(__name__)

_MAX_BUFFER = 256 * 1024


class SunpuraConnectionError(Exception):
    """The TCP connection could not be made or broke during a request."""


class ModbusError(Exception):
    """The device answered a Modbus read with an exception code."""

    def __init__(self, code: int) -> None:
        super().__init__(f"Modbus exception 0x{code:02X}")
        self.code = code


def modbus_crc(data: bytes) -> bytes:
    """Modbus RTU CRC16, low byte first."""
    crc = 0xFFFF
    for byte in data:
        crc ^= byte
        for _ in range(8):
            crc = (crc >> 1) ^ 0xA001 if crc & 1 else crc >> 1
    return bytes((crc & 0xFF, crc >> 8))


def build_read_frame(unit: int, function: int, start: int, count: int) -> str:
    """Return a Modbus RTU read frame as the space-separated hex the API expects."""
    pdu = bytes((unit, function, start >> 8, start & 0xFF, count >> 8, count & 0xFF))
    return " ".join(f"{b:02X}" for b in pdu + modbus_crc(pdu))


def parse_read_reply(hex_data: str, unit: int, function: int, count: int) -> list[int]:
    """Decode a Modbus RTU read reply into unsigned 16-bit words.

    Raises ModbusError for an exception reply and ValueError for anything malformed.
    """
    frame = bytes(int(part, 16) for part in hex_data.split())
    if len(frame) < 5:
        raise ValueError(f"short reply: {hex_data!r}")
    if modbus_crc(frame[:-2]) != frame[-2:]:
        raise ValueError(f"bad CRC: {hex_data!r}")
    if frame[0] != unit:
        raise ValueError(f"reply from unit {frame[0]}, expected {unit}")
    if frame[1] == function | 0x80:
        raise ModbusError(frame[2])
    if frame[1] != function:
        raise ValueError(f"unexpected function {frame[1]}")
    byte_count = frame[2]
    if byte_count != 2 * count or len(frame) != 3 + byte_count + 2:
        raise ValueError(f"unexpected length in {hex_data!r}")
    body = frame[3:3 + byte_count]
    return [(body[i] << 8) | body[i + 1] for i in range(0, byte_count, 2)]


def _extract_objects(buffer: bytearray) -> list[dict[str, Any]]:
    """Cut complete JSON objects out of ``buffer`` (in place) and return them."""
    objects: list[dict[str, Any]] = []
    while True:
        start = buffer.find(b"{")
        if start < 0:
            buffer.clear()
            return objects
        if start:
            del buffer[:start]
        depth = 0
        in_string = False
        escaped = False
        end = -1
        for i, byte in enumerate(buffer):
            if in_string:
                if escaped:
                    escaped = False
                elif byte == 0x5C:  # backslash
                    escaped = True
                elif byte == 0x22:  # quote
                    in_string = False
            elif byte == 0x22:
                in_string = True
            elif byte == 0x7B:  # {
                depth += 1
            elif byte == 0x7D:  # }
                depth -= 1
                if depth == 0:
                    end = i + 1
                    break
        if end < 0:
            return objects  # incomplete – wait for more bytes
        chunk = bytes(buffer[:end])
        del buffer[:end]
        try:
            obj = json.loads(chunk.decode("utf-8", errors="replace"))
        except json.JSONDecodeError:
            _LOGGER.debug("Discarding undecodable frame: %r", chunk[:200])
            continue
        if isinstance(obj, dict):
            objects.append(obj)


class SunpuraBatteryClient:
    """Async client for the battery's local JSON-over-TCP API."""

    def __init__(self, host: str, port: int, connect_timeout: float = 10.0) -> None:
        self.host = host
        self.port = port
        self._connect_timeout = connect_timeout
        self._reader: asyncio.StreamReader | None = None
        self._writer: asyncio.StreamWriter | None = None
        self._buffer = bytearray()
        self._serial = 0
        self._timeouts = 0
        self._lock = asyncio.Lock()

    # ── Connection ──────────────────────────────────────────────────────────

    @property
    def connected(self) -> bool:
        return self._writer is not None and not self._writer.is_closing()

    async def async_connect(self) -> None:
        """Open the connection (no-op when already open)."""
        if self.connected:
            return
        try:
            self._reader, self._writer = await asyncio.wait_for(
                asyncio.open_connection(self.host, self.port),
                timeout=self._connect_timeout,
            )
        except (OSError, asyncio.TimeoutError) as exc:
            self._reader = self._writer = None
            raise SunpuraConnectionError(
                f"cannot connect to {self.host}:{self.port}: {exc or type(exc).__name__}"
            ) from exc
        self._buffer.clear()
        _LOGGER.debug("Connected to %s:%s", self.host, self.port)

    async def async_close(self) -> None:
        writer, self._writer, self._reader = self._writer, None, None
        self._buffer.clear()
        if writer is None:
            return
        writer.close()
        try:
            await writer.wait_closed()
        except (OSError, asyncio.CancelledError):
            pass

    # ── Core request ────────────────────────────────────────────────────────

    def _next_serial(self) -> int:
        self._serial = self._serial % 1_000_000 + 1
        return self._serial

    async def _request(
        self, verb: str, command: str, extra: dict[str, Any] | None, timeout: float
    ) -> dict[str, Any] | None:
        """Send one request and return the matching reply, or None on timeout.

        Raises SunpuraConnectionError when the socket fails; the socket is then
        closed and reopened on the next request.
        """
        async with self._lock:
            await self.async_connect()
            assert self._reader is not None and self._writer is not None
            serial = self._next_serial()
            payload = {verb: command, "SerialNumber": serial, "CommandSource": "HA", **(extra or {})}
            try:
                self._writer.write((json.dumps(payload) + "\n").encode("utf-8"))
                await self._writer.drain()
                reply = await self._wait_for_reply(command, serial, timeout)
            except (OSError, asyncio.IncompleteReadError, ConnectionError) as exc:
                await self.async_close()
                raise SunpuraConnectionError(f"{verb} {command}: {exc}") from exc
            if reply is not None:
                self._timeouts = 0
                return reply
            # A socket can be dead without an error, e.g. after the battery lost
            # power. Reopen it on the next request instead of waiting for TCP.
            self._timeouts += 1
            if self._timeouts >= RECONNECT_AFTER_TIMEOUTS:
                _LOGGER.debug("%d requests unanswered – reconnecting", self._timeouts)
                self._timeouts = 0
                await self.async_close()
            return None

    async def _wait_for_reply(self, command: str, serial: int, timeout: float) -> dict[str, Any] | None:
        assert self._reader is not None
        loop = asyncio.get_running_loop()
        deadline = loop.time() + timeout
        while True:
            for obj in _extract_objects(self._buffer):
                if obj.get("SerialNumber") == serial:
                    return obj
                if "SerialNumber" not in obj and obj.get("Response") == command:
                    return obj
                _LOGGER.debug("Discarding stale reply (serial %s, waiting for %s)", obj.get("SerialNumber"), serial)
            remaining = deadline - loop.time()
            if remaining <= 0:
                _LOGGER.debug("%s: no reply within %.0fs", command, timeout)
                return None
            try:
                chunk = await asyncio.wait_for(self._reader.read(4096), timeout=remaining)
            except asyncio.TimeoutError:
                _LOGGER.debug("%s: no reply within %.0fs", command, timeout)
                return None
            if not chunk:
                raise ConnectionResetError("battery closed the connection")
            self._buffer += chunk
            if len(self._buffer) > _MAX_BUFFER:
                _LOGGER.warning("Receive buffer overflow – discarding %d bytes", len(self._buffer))
                self._buffer.clear()

    # ── Public API ──────────────────────────────────────────────────────────

    async def get(self, command: str, extra: dict[str, Any] | None = None, timeout: float = 8.0) -> dict[str, Any] | None:
        return await self._request("Get", command, extra, timeout)

    async def set(self, command: str, extra: dict[str, Any] | None = None, timeout: float = 5.0) -> dict[str, Any] | None:
        return await self._request("Set", command, extra, timeout)

    async def get_energy_parameters(self, timeout: float = 8.0) -> dict[str, Any] | None:
        return await self.get("EnergyParameter", timeout=timeout)

    async def get_control_parameters(self, addresses: list[int], timeout: float = 8.0) -> dict[str, str] | None:
        reply = await self.get("Energycontrolparameters", {"RegControlAddr": addresses}, timeout)
        info = (reply or {}).get("ControlInfo")
        return {str(k): str(v) for k, v in info.items()} if isinstance(info, dict) else None

    async def set_control_parameters(self, values: dict[str, str], timeout: float = 5.0) -> dict[str, Any] | None:
        return await self.set("Energycontrolparameters", {"SetControlInfo": values}, timeout)

    async def get_device_management(self, addresses: list[int], timeout: float = 5.0) -> dict[str, str] | None:
        reply = await self.get("DeviceManagement", {"RegDeviceManagementAddr": addresses}, timeout)
        info = (reply or {}).get("ControlInfo")
        return {str(k): str(v) for k, v in info.items()} if isinstance(info, dict) else None

    async def read_holding_registers(self, start: int, count: int, timeout: float = 5.0) -> list[int] | None:
        """Read registers through the JSON DataTransmission pass-through (function 03).

        Returns the words, None when there was no usable answer, or raises
        ModbusError when the device answered with an exception code.
        """
        if not 1 <= count <= MODBUS_MAX_COUNT:
            raise ValueError(f"count must be 1..{MODBUS_MAX_COUNT}")
        frame = build_read_frame(MODBUS_UNIT, 3, start, count)
        reply = await self.set(
            "DataTransmission",
            {"SetCommand": {"FunctionCode": 3, "TransmittedData": frame}},
            timeout,
        )
        response = (reply or {}).get("CommandResponse")
        if not isinstance(response, dict) or response.get("ControlState") != "succeed":
            return None
        try:
            return parse_read_reply(str(response.get("TransmittedData", "")), MODBUS_UNIT, 3, count)
        except ValueError as exc:
            _LOGGER.debug("Modbus read %d x%d: %s", start, count, exc)
            return None
