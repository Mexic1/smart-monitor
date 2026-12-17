"""Application settings, loaded from environment variables or a `.env` file.

Nothing secret lives in the source code any more: every key, password and
connection string comes from here.
"""

from functools import lru_cache
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    # --- General -----------------------------------------------------------
    secret_key: str = Field(min_length=32, description="Signs the session cookie.")
    database_url: str = "sqlite:///./data/app.db"
    allow_signup: bool = True
    # Set to false only for local HTTP development.
    secure_cookies: bool = True

    # --- IoT transport ------------------------------------------------------
    # "azure"     -> real device through Azure IoT Hub
    # "simulator" -> built-in fake device, no Azure needed (demo / development)
    iot_mode: Literal["azure", "simulator"] = "simulator"

    # IoT Hub *service* connection string (policy "service": ServiceConnect).
    # Do NOT use the "iothubowner" policy for the web app.
    iothub_connection_string: str = ""
    # Built-in Event Hub-compatible endpoint (IoT Hub -> Built-in endpoints),
    # also with the "service" policy.
    eventhub_connection_string: str = ""
    # Create a dedicated consumer group (e.g. "webapp") so `az iot hub monitor-events`
    # and other readers don't steal messages from the app.
    eventhub_consumer_group: str = "$Default"
    device_id: str = "ArduinoID"
    direct_method_timeout_s: int = 10

    # Device is considered offline after this many seconds without any message.
    device_offline_after_s: int = 45

    # --- Alerts / e-mail ----------------------------------------------------
    smtp_host: str = ""
    smtp_port: int = 587
    smtp_username: str = ""
    smtp_password: str = ""
    smtp_from: str = ""
    alert_recipients: str = ""  # comma separated, extra to the registered accounts
    # Minimum seconds between two e-mails of the same alert kind.
    alert_email_cooldown_s: int = 300

    # --- Data retention -----------------------------------------------------
    telemetry_retention_days: int = 30

    @property
    def recipients(self) -> list[str]:
        return [r.strip() for r in self.alert_recipients.split(",") if r.strip()]

    @property
    def email_enabled(self) -> bool:
        # Recipients are the registered accounts (+ alert_recipients), resolved at send time.
        return bool(self.smtp_host)


@lru_cache
def get_settings() -> Settings:
    return Settings()  # type: ignore[call-arg]
