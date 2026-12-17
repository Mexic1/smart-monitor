from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
from typing import Any


@dataclass
class DeviceState:
    """In-memory snapshot of the device, served to newly opened dashboards."""

    device_id: str
    offline_after_s: int = 45
    last_seen: datetime | None = None
    led: str | None = None
    firmware: str | None = None
    telemetry: dict[str, Any] = field(default_factory=dict)

    @property
    def online(self) -> bool:
        if self.last_seen is None:
            return False
        return datetime.now(UTC) - self.last_seen < timedelta(seconds=self.offline_after_s)

    def touch(self) -> None:
        self.last_seen = datetime.now(UTC)

    def as_dict(self) -> dict[str, Any]:
        return {
            "device_id": self.device_id,
            "online": self.online,
            "last_seen": self.last_seen.isoformat() if self.last_seen else None,
            "led": self.led,
            "firmware": self.firmware,
            "telemetry": self.telemetry,
        }
