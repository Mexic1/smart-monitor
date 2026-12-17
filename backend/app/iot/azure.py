"""Azure IoT Hub transport.

* Device -> cloud: read from the IoT Hub built-in Event Hub-compatible endpoint
  with the async Event Hubs client. The listener reconnects with back-off
  instead of silently dying like the old thread did.
* Cloud -> device: direct methods (synchronous, the device answers, so the UI
  knows whether the LED really changed) and C2D messages for free text.
"""

import asyncio
import contextlib
import json
import logging
from typing import Any

from azure.eventhub import EventData
from azure.eventhub.aio import EventHubConsumerClient, PartitionContext
from azure.iot.hub import IoTHubRegistryManager
from azure.iot.hub.models import CloudToDeviceMethod

from app.iot.base import DeviceError, MessageHandler, MethodResult

log = logging.getLogger(__name__)

_DEVICE_ID_PROP = b"iothub-connection-device-id"


class AzureTransport:
    def __init__(
        self,
        iothub_connection_string: str,
        eventhub_connection_string: str,
        consumer_group: str,
        device_id: str,
        method_timeout_s: int = 10,
    ) -> None:
        if not iothub_connection_string or not eventhub_connection_string:
            raise ValueError(
                "IOT_MODE=azure requires IOTHUB_CONNECTION_STRING and EVENTHUB_CONNECTION_STRING"
            )
        self._eh_conn = eventhub_connection_string
        self._consumer_group = consumer_group
        self._device_id = device_id
        self._timeout = method_timeout_s
        self._registry = IoTHubRegistryManager.from_connection_string(iothub_connection_string)
        self._task: asyncio.Task | None = None
        self._client: EventHubConsumerClient | None = None
        self._on_message: MessageHandler | None = None

    # ------------------------------------------------------------------ receive
    async def start(self, on_message: MessageHandler) -> None:
        self._on_message = on_message
        self._task = asyncio.create_task(self._listen_forever(), name="eventhub-listener")

    async def _listen_forever(self) -> None:
        backoff = 1
        while True:
            try:
                self._client = EventHubConsumerClient.from_connection_string(
                    self._eh_conn, consumer_group=self._consumer_group
                )
                log.info("Event Hub listener connected (group %s)", self._consumer_group)
                async with self._client:
                    await self._client.receive(
                        on_event=self._on_event,
                        on_error=self._on_error,
                        starting_position="@latest",
                    )
                backoff = 1
            except asyncio.CancelledError:
                raise
            except Exception:
                log.exception("Event Hub listener crashed, retrying in %ss", backoff)
                await asyncio.sleep(backoff)
                backoff = min(backoff * 2, 60)

    async def _on_event(self, ctx: PartitionContext, event: EventData | None) -> None:
        if event is None or self._on_message is None:
            return
        raw_id = (event.system_properties or {}).get(_DEVICE_ID_PROP, b"")
        device_id = raw_id.decode() if isinstance(raw_id, bytes) else str(raw_id)
        try:
            body = event.body_as_json()
        except (TypeError, ValueError):
            log.warning("Ignoring non-JSON message from %s", device_id)
            return
        if not isinstance(body, dict):
            return
        try:
            await self._on_message(device_id or self._device_id, body)
        except Exception:
            log.exception("Error while handling message %s", body)

    async def _on_error(self, ctx: PartitionContext | None, error: Exception) -> None:
        log.warning("Event Hub partition %s error: %s", getattr(ctx, "partition_id", "?"), error)

    async def stop(self) -> None:
        if self._task:
            self._task.cancel()
            with contextlib.suppress(asyncio.CancelledError, Exception):
                await self._task
        if self._client:
            await self._client.close()

    # --------------------------------------------------------------------- send
    async def _invoke(self, method: str, payload: dict[str, Any]) -> MethodResult:
        req = CloudToDeviceMethod(
            method_name=method,
            payload=payload,
            response_timeout_in_seconds=self._timeout,
            connect_timeout_in_seconds=self._timeout,
        )
        try:
            # The registry SDK is synchronous; keep it off the event loop.
            res = await asyncio.to_thread(self._registry.invoke_device_method, self._device_id, req)
        except Exception as exc:  # HttpOperationError on timeout / device offline
            raise DeviceError(f"The device is not responding ({exc.__class__.__name__})") from exc
        result = MethodResult(status=int(res.status), payload=res.payload or {})
        if result.status >= 400:
            raise DeviceError(f"The device rejected the command: {result.payload}")
        return result

    async def set_led(self, mode: str) -> MethodResult:
        return await self._invoke("setLed", {"mode": mode})

    async def send_message(self, command_id: int, text: str) -> None:
        body = json.dumps({"id": command_id, "message": text})
        try:
            await asyncio.to_thread(
                self._registry.send_c2d_message,
                self._device_id,
                body,
                {"contentType": "application/json", "messageId": str(command_id)},
            )
        except Exception as exc:
            raise DeviceError(f"Sending failed ({exc.__class__.__name__})") from exc

    async def reported_state(self) -> dict[str, Any]:
        try:
            twin = await asyncio.to_thread(self._registry.get_twin, self._device_id)
        except Exception:
            log.warning("Could not read device twin", exc_info=True)
            return {}
        reported = dict(getattr(twin.properties, "reported", None) or {})
        reported.pop("$metadata", None)
        reported.pop("$version", None)
        reported["connectionState"] = getattr(twin, "connection_state", None)
        return reported
