"""Transport abstraction between the web app and the physical device.

Message contract (device -> cloud, JSON body of every telemetry message):

    {"type": "telemetry", "temperature": 23.4, "humidity": 41.0,
     "water": 112, "rssi": -61, "uptime": 3600, "led": "off"}
    {"type": "alert", "kind": "flood" | "intrusion", "value": 640}
    {"type": "ack", "id": 17}                       # C2D message 17 received
    {"type": "state", "led": "on", "fw": "2.0.0"}   # sent on boot / change

Cloud -> device:
    direct method  "setLed"  payload {"mode": "on" | "off" | "blink"}
    direct method  "ping"    payload {}
    C2D message    {"id": 17, "message": "free text"}
"""

from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import Any, Protocol

MessageHandler = Callable[[str, dict[str, Any]], Awaitable[None]]

LED_MODES = ("on", "off", "blink")


class DeviceError(Exception):
    """The device could not be reached or rejected the request."""


@dataclass
class MethodResult:
    status: int
    payload: dict[str, Any]


class DeviceTransport(Protocol):
    async def start(self, on_message: MessageHandler) -> None:
        """Begin receiving device messages; must return quickly (spawn tasks)."""

    async def stop(self) -> None: ...

    async def set_led(self, mode: str) -> MethodResult: ...

    async def send_message(self, command_id: int, text: str) -> None: ...

    async def reported_state(self) -> dict[str, Any]:
        """Last known reported properties (e.g. from the device twin)."""
