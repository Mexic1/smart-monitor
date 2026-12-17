import asyncio
import logging
from typing import Any

from fastapi import WebSocket

log = logging.getLogger(__name__)


class Broadcaster:
    """Pushes events to every connected dashboard over WebSocket."""

    def __init__(self) -> None:
        self._clients: set[WebSocket] = set()
        self._lock = asyncio.Lock()

    async def add(self, ws: WebSocket) -> None:
        async with self._lock:
            self._clients.add(ws)

    async def remove(self, ws: WebSocket) -> None:
        async with self._lock:
            self._clients.discard(ws)

    @property
    def count(self) -> int:
        return len(self._clients)

    async def publish(self, event: str, data: Any) -> None:
        message = {"event": event, "data": data}
        async with self._lock:
            clients = list(self._clients)
        dead = []
        for ws in clients:
            try:
                await asyncio.wait_for(ws.send_json(message), timeout=5)
            except Exception:
                dead.append(ws)
        for ws in dead:
            await self.remove(ws)
