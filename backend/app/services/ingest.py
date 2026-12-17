"""Turns raw device messages into database rows and live dashboard events."""

import asyncio
import logging
from typing import Any

from app.db import SessionLocal
from app.models import Alert, Command, Telemetry, utcnow
from app.schemas import AlertOut, CommandOut, TelemetryOut
from app.services.broadcaster import Broadcaster
from app.services.notifier import EmailNotifier
from app.services.state import DeviceState

log = logging.getLogger(__name__)

# Messages from the original (v1) firmware, still accepted.
_LEGACY_ALERTS = {"inundatie": "flood", "hot": "intrusion"}
ALERT_KINDS = {"flood", "intrusion"}


def _num(v: Any, cast=float):
    """Device sends NaN / null when a sensor read fails."""
    try:
        n = cast(v)
    except (TypeError, ValueError):
        return None
    return None if n != n else n  # NaN check


def normalise(body: dict[str, Any]) -> dict[str, Any] | None:
    """Map any supported message shape onto the v2 contract."""
    t = body.get("type")
    if t in {"telemetry", "alert", "ack", "state"}:
        return body
    for legacy, kind in _LEGACY_ALERTS.items():
        if legacy in body:
            return {"type": "alert", "kind": kind}
    if "temperature" in body or "humidity" in body:
        return {"type": "telemetry", **body}
    return None


class Ingestor:
    def __init__(
        self, state: DeviceState, broadcaster: Broadcaster, notifier: EmailNotifier
    ) -> None:
        self.state = state
        self.bus = broadcaster
        self.notifier = notifier

    async def handle(self, device_id: str, body: dict[str, Any]) -> None:
        if device_id != self.state.device_id:
            log.debug("Ignoring message from unknown device %s", device_id)
            return
        msg = normalise(body)
        if msg is None:
            log.info("Unrecognised message: %s", body)
            return

        was_online = self.state.online
        self.state.touch()

        match msg["type"]:
            case "telemetry":
                await self._telemetry(msg)
            case "alert":
                await self._alert(msg)
            case "ack":
                await self._ack(msg)
            case "state":
                await self._device_state(msg)

        if not was_online:
            await self.publish_status()

    async def publish_status(self) -> None:
        await self.bus.publish("status", self.state.as_dict())

    # ------------------------------------------------------------------------
    async def _telemetry(self, m: dict[str, Any]) -> None:
        row = Telemetry(
            device_id=self.state.device_id,
            temperature=_num(m.get("temperature")),
            humidity=_num(m.get("humidity")),
            water_level=_num(m.get("water"), int),
            rssi=_num(m.get("rssi"), int),
        )
        await asyncio.to_thread(_save, row)
        out = TelemetryOut.model_validate(row).model_dump(mode="json")
        self.state.telemetry = out
        if m.get("led") in {"on", "off", "blink"} and m["led"] != self.state.led:
            self.state.led = m["led"]
            await self.publish_status()
        await self.bus.publish("telemetry", out)

    async def _alert(self, m: dict[str, Any]) -> None:
        kind = m.get("kind")
        if kind not in ALERT_KINDS:
            log.warning("Unknown alert kind %r", kind)
            return
        row = Alert(device_id=self.state.device_id, kind=kind, value=_num(m.get("value"), int))
        await asyncio.to_thread(_save, row)
        await self.bus.publish("alert", AlertOut.model_validate(row).model_dump(mode="json"))

        if await self.notifier.send_alert(kind, row.value, row.ts):
            await asyncio.to_thread(_update, Alert, row.id, emailed=True)

    async def _ack(self, m: dict[str, Any]) -> None:
        cid = _num(m.get("id"), int)
        if cid is None:
            return
        cmd = await asyncio.to_thread(
            _update, Command, cid, status="delivered", delivered_at=utcnow(), error=None
        )
        if cmd:
            await self.bus.publish(
                "command", CommandOut.model_validate(cmd).model_dump(mode="json")
            )

    async def _device_state(self, m: dict[str, Any]) -> None:
        if m.get("led") in {"on", "off", "blink"}:
            self.state.led = m["led"]
        if m.get("fw"):
            self.state.firmware = str(m["fw"])
        await self.publish_status()


def _save(row) -> None:
    with SessionLocal() as s:
        s.add(row)
        s.commit()
        s.refresh(row)


def _update(model, pk: int, **values):
    with SessionLocal() as s:
        row = s.get(model, pk)
        if row is None:
            return None
        for k, v in values.items():
            setattr(row, k, v)
        s.commit()
        s.refresh(row)
        return row
