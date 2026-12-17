"""A fake device that speaks the same message contract as the real ESP8266.

Lets you develop, test and demo the dashboard without hardware or Azure.
"""

import asyncio
import contextlib
import math
import random
import time
from typing import Any

from app.iot.base import LED_MODES, DeviceError, MessageHandler, MethodResult


class SimulatorTransport:
    def __init__(self, device_id: str, interval_s: float = 5.0, random_alerts: bool = True):
        self.device_id = device_id
        self.interval_s = interval_s
        self.random_alerts = random_alerts
        self.led = "off"
        self._on_message: MessageHandler | None = None
        self._task: asyncio.Task | None = None
        self._start = time.monotonic()

    async def start(self, on_message: MessageHandler) -> None:
        self._on_message = on_message
        await self._emit({"type": "state", "led": self.led, "fw": "sim-2.0.0"})
        self._task = asyncio.create_task(self._run(), name="simulator")

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError):
                await self._task

    async def _emit(self, body: dict[str, Any]) -> None:
        if self._on_message:
            await self._on_message(self.device_id, body)

    async def _run(self) -> None:
        while True:
            t = time.monotonic() - self._start
            await self._emit(
                {
                    "type": "telemetry",
                    "temperature": round(22 + 2 * math.sin(t / 300) + random.uniform(-0.2, 0.2), 1),
                    "humidity": round(45 + 5 * math.cos(t / 400) + random.uniform(-0.5, 0.5), 1),
                    "water": random.randint(0, 60),
                    "rssi": random.randint(-70, -50),
                    "uptime": int(t),
                    "led": self.led,
                }
            )
            if self.random_alerts and random.random() < 0.01:
                await self.trigger(random.choice(["flood", "intrusion"]))
            await asyncio.sleep(self.interval_s)

    async def trigger(self, kind: str) -> None:
        value = random.randint(300, 700) if kind == "flood" else None
        await self._emit({"type": "alert", "kind": kind, "value": value})

    async def set_led(self, mode: str) -> MethodResult:
        if mode not in LED_MODES:
            raise DeviceError("invalid mode")
        self.led = mode
        await self._emit({"type": "state", "led": mode})
        return MethodResult(status=200, payload={"led": mode})

    async def send_message(self, command_id: int, text: str) -> None:
        async def _ack() -> None:
            await asyncio.sleep(0.3)
            await self._emit({"type": "ack", "id": command_id})

        asyncio.create_task(_ack())

    async def reported_state(self) -> dict[str, Any]:
        return {"led": self.led, "fw": "sim-2.0.0", "connectionState": "Connected"}
