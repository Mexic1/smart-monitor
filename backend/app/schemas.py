from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_serializer


class _Out(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    @field_serializer("*", when_used="json", check_fields=False)
    def _dt(self, v):  # always emit timezone-aware ISO strings
        if isinstance(v, datetime) and v.tzinfo is None:
            return v.isoformat() + "Z"
        return v


class TelemetryOut(_Out):
    ts: datetime
    temperature: float | None
    humidity: float | None
    water_level: int | None
    rssi: int | None


class AlertOut(_Out):
    id: int
    kind: str
    value: int | None
    ts: datetime
    emailed: bool
    acknowledged_at: datetime | None


class CommandOut(_Out):
    id: int
    kind: str
    payload: str
    status: str
    error: str | None
    created_at: datetime
    delivered_at: datetime | None


class LedIn(BaseModel):
    mode: Literal["on", "off", "blink"]


class MessageIn(BaseModel):
    text: str = Field(min_length=1, max_length=200)
