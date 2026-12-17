from dataclasses import dataclass

from fastapi import Request, WebSocket

from app.config import Settings
from app.iot.base import DeviceTransport
from app.services.broadcaster import Broadcaster
from app.services.ingest import Ingestor
from app.services.state import DeviceState


@dataclass
class AppContext:
    settings: Settings
    transport: DeviceTransport
    broadcaster: Broadcaster
    state: DeviceState
    ingestor: Ingestor


def get_ctx(request: Request) -> AppContext:
    return request.app.state.ctx


def get_ws_ctx(ws: WebSocket) -> AppContext:
    return ws.app.state.ctx
