from app.config import Settings
from app.iot.base import DeviceTransport


def build_transport(settings: Settings) -> DeviceTransport:
    if settings.iot_mode == "azure":
        from app.iot.azure import AzureTransport

        return AzureTransport(
            settings.iothub_connection_string,
            settings.eventhub_connection_string,
            settings.eventhub_consumer_group,
            settings.device_id,
            settings.direct_method_timeout_s,
        )
    from app.iot.simulator import SimulatorTransport

    return SimulatorTransport(settings.device_id)
