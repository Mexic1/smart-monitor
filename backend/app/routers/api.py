import json
import logging
from datetime import UTC, datetime, timedelta

from fastapi import APIRouter, Depends, HTTPException, Query, WebSocket, WebSocketDisconnect
from sqlalchemy import select
from sqlalchemy.orm import Session

from app.context import AppContext, get_ctx, get_ws_ctx
from app.db import get_session
from app.iot.base import DeviceError
from app.models import Alert, Command, Telemetry, User, utcnow
from app.schemas import AlertOut, CommandOut, LedIn, MessageIn, TelemetryOut
from app.security import current_user, websocket_user_id

log = logging.getLogger(__name__)
router = APIRouter(prefix="/api")

MAX_POINTS = 360


@router.get("/state")
def get_state(_: User = Depends(current_user), ctx: AppContext = Depends(get_ctx)):
    return ctx.state.as_dict()


@router.get("/telemetry", response_model=list[TelemetryOut])
def telemetry_history(
    hours: int = Query(6, ge=1, le=24 * 7),
    session: Session = Depends(get_session),
    ctx: AppContext = Depends(get_ctx),
    _: User = Depends(current_user),
):
    since = datetime.now(UTC) - timedelta(hours=hours)
    rows = session.scalars(
        select(Telemetry)
        .where(Telemetry.device_id == ctx.state.device_id, Telemetry.ts >= since)
        .order_by(Telemetry.ts)
    ).all()
    return downsample(rows, MAX_POINTS)


def downsample(rows, max_points: int) -> list[TelemetryOut]:
    """Average consecutive buckets so the chart never gets thousands of points."""
    if len(rows) <= max_points:
        return [TelemetryOut.model_validate(r) for r in rows]
    size = -(-len(rows) // max_points)  # ceil
    out = []
    for i in range(0, len(rows), size):
        chunk = rows[i : i + size]

        def avg(attr, chunk=chunk):
            vals = [getattr(r, attr) for r in chunk if getattr(r, attr) is not None]
            return round(sum(vals) / len(vals), 2) if vals else None

        water = avg("water_level")
        rssi = avg("rssi")
        out.append(
            TelemetryOut(
                ts=chunk[len(chunk) // 2].ts,
                temperature=avg("temperature"),
                humidity=avg("humidity"),
                water_level=round(water) if water is not None else None,
                rssi=round(rssi) if rssi is not None else None,
            )
        )
    return out


@router.get("/alerts", response_model=list[AlertOut])
def list_alerts(
    limit: int = Query(50, ge=1, le=500),
    session: Session = Depends(get_session),
    _: User = Depends(current_user),
):
    return session.scalars(select(Alert).order_by(Alert.ts.desc()).limit(limit)).all()


@router.post("/alerts/{alert_id}/ack", response_model=AlertOut)
async def ack_alert(
    alert_id: int,
    session: Session = Depends(get_session),
    user: User = Depends(current_user),
    ctx: AppContext = Depends(get_ctx),
):
    alert = session.get(Alert, alert_id)
    if alert is None:
        raise HTTPException(404, "Alert not found")
    if alert.acknowledged_at is None:
        alert.acknowledged_at = utcnow()
        alert.acknowledged_by = user.id
        session.commit()
    out = AlertOut.model_validate(alert)
    await ctx.broadcaster.publish("alert", out.model_dump(mode="json"))
    return out


@router.get("/commands", response_model=list[CommandOut])
def list_commands(
    limit: int = Query(50, ge=1, le=500),
    session: Session = Depends(get_session),
    _: User = Depends(current_user),
):
    return session.scalars(select(Command).order_by(Command.created_at.desc()).limit(limit)).all()


async def _finish(session: Session, cmd: Command, ctx: AppContext, error: str | None, status: str):
    cmd.status = status
    cmd.error = error
    if status == "delivered":
        cmd.delivered_at = utcnow()
    session.commit()
    out = CommandOut.model_validate(cmd).model_dump(mode="json")
    await ctx.broadcaster.publish("command", out)
    return out


@router.post("/led")
async def set_led(
    body: LedIn,
    session: Session = Depends(get_session),
    user: User = Depends(current_user),
    ctx: AppContext = Depends(get_ctx),
):
    cmd = Command(
        device_id=ctx.state.device_id,
        kind="led",
        payload=json.dumps({"mode": body.mode}),
        user_id=user.id,
    )
    session.add(cmd)
    session.commit()
    try:
        result = await ctx.transport.set_led(body.mode)
    except DeviceError as exc:
        out = await _finish(session, cmd, ctx, str(exc), "failed")
        raise HTTPException(504, detail={"message": str(exc), "command": out}) from exc

    ctx.state.led = result.payload.get("led", body.mode)
    await ctx.ingestor.publish_status()
    return await _finish(session, cmd, ctx, None, "delivered")


@router.post("/messages")
async def send_message(
    body: MessageIn,
    session: Session = Depends(get_session),
    user: User = Depends(current_user),
    ctx: AppContext = Depends(get_ctx),
):
    cmd = Command(
        device_id=ctx.state.device_id, kind="message", payload=body.text.strip(), user_id=user.id
    )
    session.add(cmd)
    session.commit()
    try:
        await ctx.transport.send_message(cmd.id, cmd.payload)
    except DeviceError as exc:
        out = await _finish(session, cmd, ctx, str(exc), "failed")
        raise HTTPException(502, detail={"message": str(exc), "command": out}) from exc
    # "delivered" is set later, when the device sends {"type":"ack","id":...}.
    # Only move forward: the ack may already have arrived.
    session.refresh(cmd)
    if cmd.status == "queued":
        return await _finish(session, cmd, ctx, None, "sent")
    return CommandOut.model_validate(cmd).model_dump(mode="json")


@router.post("/simulator/{kind}", include_in_schema=False)
async def simulator_trigger(
    kind: str, _: User = Depends(current_user), ctx: AppContext = Depends(get_ctx)
):
    trigger = getattr(ctx.transport, "trigger", None)
    if trigger is None or kind not in {"flood", "intrusion"}:
        raise HTTPException(404)
    await trigger(kind)
    return {"ok": True}


@router.websocket("/ws")
async def live(ws: WebSocket):
    ctx = get_ws_ctx(ws)
    if websocket_user_id(ws) is None:
        await ws.close(code=4401)
        return
    await ws.accept()
    await ctx.broadcaster.add(ws)
    try:
        await ws.send_json({"event": "status", "data": ctx.state.as_dict()})
        while True:
            await ws.receive_text()  # keep-alive pings from the client
    except WebSocketDisconnect:
        pass
    finally:
        await ctx.broadcaster.remove(ws)
