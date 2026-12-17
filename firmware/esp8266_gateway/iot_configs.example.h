// Copy this file to `iot_configs.h` and fill in your values.
// `iot_configs.h` is git-ignored: never commit real credentials.
#pragma once

// WiFi
#define IOT_CONFIG_WIFI_SSID "your-wifi"
#define IOT_CONFIG_WIFI_PASSWORD "your-wifi-password"

// Azure IoT Hub (IoT Hub -> Devices -> <device> -> Primary key)
#define IOT_CONFIG_IOTHUB_FQDN "your-hub.azure-devices.net"
#define IOT_CONFIG_DEVICE_ID "ArduinoID"
#define IOT_CONFIG_DEVICE_KEY "base64-device-primary-key"

// Telemetry period
#define TELEMETRY_INTERVAL_MS 10000
