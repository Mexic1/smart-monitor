import asyncio
import logging
import time
from collections.abc import Callable
from datetime import UTC, datetime
from email.message import EmailMessage
from zoneinfo import ZoneInfo

import aiosmtplib
from sqlalchemy import select

from app.config import Settings
from app.db import SessionLocal
from app.models import User

log = logging.getLogger(__name__)

LOCAL_TZ = ZoneInfo("Europe/Bucharest")

SUBJECTS = {
    "flood": "⚠️ Flood alert",
    "intrusion": "🚨 Intrusion alert",
}
BODIES = {
    "flood": "Water was detected (level {value}) at {when}.",
    "intrusion": "Motion / an intrusion was detected at {when}.",
}


def registered_emails() -> list[str]:
    """E-mails of every account: the app monitors a single device, so all users get its alerts."""
    with SessionLocal() as session:
        return list(session.scalars(select(User.email)))


class EmailNotifier:
    """Sends alert e-mails, at most one per kind every `cooldown` seconds,
    so a sensor flapping on and off doesn't flood the inbox.

    Recipients: every registered account plus the extra ALERT_RECIPIENTS,
    all in Bcc so users don't see each other's addresses."""

    def __init__(
        self, settings: Settings, user_emails: Callable[[], list[str]] = registered_emails
    ) -> None:
        self.s = settings
        self._user_emails = user_emails
        self._last_sent: dict[str, float] = {}

    def recipients(self) -> list[str]:
        try:
            users = self._user_emails()
        except Exception:
            log.exception("Could not read account e-mails")
            users = []
        seen: dict[str, None] = {}
        for addr in [*users, *self.s.recipients]:
            seen.setdefault(addr.strip().lower(), None)
        seen.pop("", None)
        return list(seen)

    def should_send(self, kind: str, now: float | None = None) -> bool:
        now = time.monotonic() if now is None else now
        last = self._last_sent.get(kind)
        return last is None or now - last >= self.s.alert_email_cooldown_s

    async def send_alert(self, kind: str, value: int | None, ts: datetime) -> bool:
        if not self.s.email_enabled or not self.should_send(kind):
            return False
        recipients = await asyncio.to_thread(self.recipients)
        if not recipients:
            log.warning("Alert e-mail skipped: no accounts and no ALERT_RECIPIENTS")
            return False
        self._last_sent[kind] = time.monotonic()

        if ts.tzinfo is None:  # SQLite hands back naive UTC datetimes
            ts = ts.replace(tzinfo=UTC)
        when = ts.astimezone(LOCAL_TZ).strftime("%d.%m.%Y %H:%M:%S")
        msg = EmailMessage()
        sender = self.s.smtp_from or self.s.smtp_username
        msg["From"] = sender
        msg["To"] = sender
        msg["Bcc"] = ", ".join(recipients)
        msg["Subject"] = SUBJECTS.get(kind, f"Alert: {kind}")
        msg.set_content(
            BODIES.get(kind, "Event {kind} at {when}.").format(value=value, when=when, kind=kind)
        )
        try:
            await aiosmtplib.send(
                msg,
                hostname=self.s.smtp_host,
                port=self.s.smtp_port,
                username=self.s.smtp_username or None,
                password=self.s.smtp_password or None,
                start_tls=self.s.smtp_port == 587,
                use_tls=self.s.smtp_port == 465,
                timeout=15,
            )
            log.info("Alert e-mail sent (%s) to %d recipient(s)", kind, len(recipients))
            return True
        except Exception:
            log.exception("Failed to send alert e-mail")
            return False
