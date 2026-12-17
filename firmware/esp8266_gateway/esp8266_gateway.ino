/*
 * Smart Monitor v2 - ESP8266 gateway (on-board ESP-12E of the "UNO R3 + WiFi
 * ESP8266" combo board)
 *
 *   ATmega328P <--(serial JSON lines)--> ESP8266 <--(MQTT/TLS)--> Azure IoT Hub
 *
 * With DIP switches 1+2 ON the board links the ATmega's D0/D1 to the ESP's
 * TXD/RXD (with on-board level shifting), so the link is the ESP's hardware
 * Serial. The ESP sends {"t":"led","m":0|1|2} to drive the dashboard LED on
 * the UNO's D10. Log lines are printed on the same Serial at LINK_BAUD; the
 * UNO ignores them, and you can read them in the Serial Monitor in
 * "USB <-> ESP" mode (switches 5+6 ON).
 *
 * What it does
 *  - forwards the latest UNO heartbeat (temperature, humidity, water level)
 *    as one telemetry message every TELEMETRY_INTERVAL_MS;
 *  - turns UNO water/motion events into "alert" messages (queued while offline);
 *  - handles direct methods  setLed {"mode":"on|off|blink"}  and  ping;
 *  - handles C2D messages {"id":N,"message":"..."}: stores the text in EEPROM
 *    and answers {"type":"ack","id":N} so the dashboard shows "delivered";
 *  - reports {"led","fw"} as device-twin reported properties;
 *  - regenerates the SAS token before it expires and reconnects WiFi / MQTT
 *    automatically, without blocking the loop.
 *
 * Libraries: "Azure SDK for C" (azure-sdk-for-c), PubSubClient, ArduinoJson 7.
 *            (The DHT21 is wired to the UNO, see atmega_sensors.ino.)
 * Board:     "Generic ESP8266 Module" (4MB flash) or NodeMCU 1.0, esp8266 core 3.x
 */

#include <cstdlib>
#include <string.h>
#include <time.h>

#include <ESP8266WiFi.h>
#include <PubSubClient.h>
#include <WiFiClientSecure.h>
#include <base64.h>
#include <bearssl/bearssl.h>
#include <bearssl/bearssl_hmac.h>
#include <libb64/cdecode.h>

#include <az_core.h>
#include <az_iot.h>
#include <azure_ca.h>

#include <ArduinoJson.h>
#include <EEPROM.h>

#include "iot_configs.h"

#define FW_VERSION "2.0.0"

// ---------------------------------------------------------------- pins
#define PIN_STATUS_LED 2    // GPIO2, blue LED on the ESP-12E module, active LOW: lit while NOT connected
// The dashboard LED is on the UNO (D10); see sendLedToUno().

// -------------------------------------------------------------- tuning
#define LINK_BAUD 9600
#define SAS_TOKEN_LIFETIME_S 3600
#define SAS_REFRESH_MARGIN_S 300      // reconnect 5 min before expiry
#define MQTT_RETRY_MS 5000
#define UNO_TIMEOUT_MS 20000          // water value considered stale after this
#define MQTT_PACKET_SIZE 1024
#define MAX_MESSAGE_LEN 200

#define AZURE_SDK_CLIENT_USER_AGENT "c%2F" AZ_SDK_VERSION_STRING "(ard;esp8266)"
#define sizeofarray(a) (sizeof(a) / sizeof(a[0]))

// ----------------------------------------------------------- EEPROM map
#define EE_SIZE 256
#define EE_MAGIC_ADDR 0
#define EE_MAGIC 0xA7
#define EE_LED_ADDR 1
#define EE_MSG_LEN_ADDR 2
#define EE_MSG_ADDR 3

enum LedMode : uint8_t { LED_OFF = 0, LED_ON = 1, LED_BLINK = 2 };
static const char* LED_NAMES[] = {"off", "on", "blink"};

// --------------------------------------------------------------- globals
static WiFiClientSecure wifiClient;
static X509List caCert((const char*)ca_pem);
static PubSubClient mqtt(wifiClient);
static az_iot_hub_client hubClient;
static HardwareSerial& link = Serial;  // ATmega <-> ESP on-board link

static char sasToken[256];
static uint32_t sasExpiry = 0;
static char telemetryTopic[128];
static char mqttClientId[128];
static char mqttUsername[192];

static LedMode ledMode = LED_OFF;

static int waterLevel = -1;
static float temperature = NAN;
static float humidity = NAN;
static unsigned long lastUnoMsg = 0;

static char lineBuf[128];
static size_t lineLen = 0;

static unsigned long nextTelemetry = 0;
static unsigned long nextMqttAttempt = 0;
static bool timeSynced = false;
static bool needStatePublish = true;
static uint32_t twinRequestId = 0;

// Alerts produced while offline are kept here and flushed after reconnecting.
struct PendingAlert { const char* kind; int value; };
static PendingAlert pending[8];
static uint8_t pendingCount = 0;

// =============================================================== helpers

static bool publishJson(const char* topic, JsonDocument& doc) {
  char buf[384];
  size_t n = serializeJson(doc, buf, sizeof(buf));
  if (n == 0 || n >= sizeof(buf)) return false;
  bool ok = mqtt.publish(topic, (const uint8_t*)buf, n, false);
  Serial.printf("[pub] %s %s\n", ok ? "ok " : "ERR", buf);
  return ok;
}

static bool publishTelemetry(JsonDocument& doc) {
  return mqtt.connected() && publishJson(telemetryTopic, doc);
}

// The UNO drives the LED (and blinks it). Leading newline: never glued to a log line.
static void sendLedToUno() {
  link.printf("\n{\"t\":\"led\",\"m\":%d}\n", (int)ledMode);
}

static void saveLed() {
  EEPROM.write(EE_LED_ADDR, ledMode);
  EEPROM.commit();
}

static void saveMessage(const char* msg) {
  size_t len = strnlen(msg, MAX_MESSAGE_LEN);
  EEPROM.write(EE_MSG_LEN_ADDR, (uint8_t)len);
  for (size_t i = 0; i < len; i++) EEPROM.write(EE_MSG_ADDR + i, msg[i]);
  EEPROM.commit();
}

static void loadPersisted() {
  EEPROM.begin(EE_SIZE);
  if (EEPROM.read(EE_MAGIC_ADDR) != EE_MAGIC) {
    EEPROM.write(EE_MAGIC_ADDR, EE_MAGIC);
    EEPROM.write(EE_LED_ADDR, LED_OFF);
    EEPROM.write(EE_MSG_LEN_ADDR, 0);
    EEPROM.commit();
  }
  uint8_t m = EEPROM.read(EE_LED_ADDR);
  ledMode = m <= LED_BLINK ? (LedMode)m : LED_OFF;

  uint8_t len = min<uint8_t>(EEPROM.read(EE_MSG_LEN_ADDR), MAX_MESSAGE_LEN);
  if (len) {
    Serial.print("[eeprom] last message: ");
    for (uint8_t i = 0; i < len; i++) Serial.print((char)EEPROM.read(EE_MSG_ADDR + i));
    Serial.println();
  }
}

static void queueAlert(const char* kind, int value) {
  if (pendingCount < sizeofarray(pending)) {
    pending[pendingCount++] = {kind, value};
  } else {  // keep the newest
    memmove(pending, pending + 1, sizeof(pending) - sizeof(pending[0]));
    pending[sizeofarray(pending) - 1] = {kind, value};
  }
}

static void flushAlerts() {
  while (pendingCount && mqtt.connected()) {
    JsonDocument doc;
    doc["type"] = "alert";
    doc["kind"] = pending[0].kind;
    if (pending[0].value >= 0) doc["value"] = pending[0].value;
    if (!publishTelemetry(doc)) return;
    memmove(pending, pending + 1, (--pendingCount) * sizeof(pending[0]));
  }
}

// ======================================================== SAS / Azure setup

static bool generateSasToken() {
  static uint8_t signature[256];
  static unsigned char hmac[32];
  static char decodedKey[64];

  uint32_t expiry = (uint32_t)time(NULL) + SAS_TOKEN_LIFETIME_S;
  az_span sigSpan = az_span_create(signature, sizeof(signature));
  az_span outSig;
  if (az_result_failed(az_iot_hub_client_sas_get_signature(&hubClient, expiry, sigSpan, &outSig))) {
    Serial.println("[sas] get_signature failed");
    return false;
  }

  int keyLen = base64_decode_chars(IOT_CONFIG_DEVICE_KEY, strlen(IOT_CONFIG_DEVICE_KEY), decodedKey);
  if (keyLen <= 0) {
    Serial.println("[sas] bad device key");
    return false;
  }

  br_hmac_key_context kc;
  br_hmac_key_init(&kc, &br_sha256_vtable, decodedKey, keyLen);
  br_hmac_context hc;
  br_hmac_init(&hc, &kc, 32);
  br_hmac_update(&hc, az_span_ptr(outSig), az_span_size(outSig));
  br_hmac_out(&hc, hmac);

  String b64 = base64::encode(hmac, br_hmac_size(&hc));
  az_span b64Span = az_span_create((uint8_t*)b64.c_str(), b64.length());
  if (az_result_failed(az_iot_hub_client_sas_get_password(
          &hubClient, expiry, b64Span, AZ_SPAN_EMPTY, sasToken, sizeof(sasToken), NULL))) {
    Serial.println("[sas] get_password failed");
    return false;
  }
  sasExpiry = expiry;
  return true;
}

static void mqttCallback(char* topic, byte* payload, unsigned int length);

static bool initHubClient() {
  az_iot_hub_client_options opts = az_iot_hub_client_options_default();
  opts.user_agent = AZ_SPAN_FROM_STR(AZURE_SDK_CLIENT_USER_AGENT);
  if (az_result_failed(az_iot_hub_client_init(
          &hubClient, AZ_SPAN_FROM_STR(IOT_CONFIG_IOTHUB_FQDN), AZ_SPAN_FROM_STR(IOT_CONFIG_DEVICE_ID),
          &opts))) {
    Serial.println("[hub] init failed");
    return false;
  }

  size_t len;
  if (az_result_failed(az_iot_hub_client_get_client_id(&hubClient, mqttClientId, sizeof(mqttClientId) - 1, &len)))
    return false;
  mqttClientId[len] = '\0';
  if (az_result_failed(az_iot_hub_client_get_user_name(&hubClient, mqttUsername, sizeof(mqttUsername), NULL)))
    return false;

  // Tell IoT Hub the body is UTF-8 JSON, so message routing / queries can read it.
  static char propBuf[] = "$.ct=application%2Fjson&$.ce=utf-8";
  az_iot_message_properties props;
  az_span propSpan = az_span_create((uint8_t*)propBuf, sizeof(propBuf) - 1);
  if (az_result_failed(az_iot_message_properties_init(&props, propSpan, az_span_size(propSpan))))
    return false;
  if (az_result_failed(az_iot_hub_client_telemetry_get_publish_topic(
          &hubClient, &props, telemetryTopic, sizeof(telemetryTopic), NULL)))
    return false;

  wifiClient.setTrustAnchors(&caCert);
  mqtt.setServer(IOT_CONFIG_IOTHUB_FQDN, 8883);
  mqtt.setBufferSize(MQTT_PACKET_SIZE);
  mqtt.setCallback(mqttCallback);
  return true;
}

// ======================================================= cloud -> device

static void respondMethod(az_span requestId, uint16_t status, JsonDocument& body) {
  char topic[128];
  if (az_result_failed(az_iot_hub_client_methods_response_get_publish_topic(
          &hubClient, requestId, status, topic, sizeof(topic), NULL))) {
    Serial.println("[method] response topic failed");
    return;
  }
  publishJson(topic, body);
}

static void handleMethod(az_iot_hub_client_method_request& req, const byte* payload, unsigned int length) {
  JsonDocument in, out;
  deserializeJson(in, payload, length);  // empty payload is fine for ping

  if (az_span_is_content_equal(req.name, AZ_SPAN_FROM_STR("setLed"))) {
    const char* mode = in["mode"] | "";
    int idx = -1;
    for (int i = 0; i < 3; i++)
      if (strcmp(mode, LED_NAMES[i]) == 0) idx = i;
    if (idx < 0) {
      out["error"] = "mode must be on, off or blink";
      respondMethod(req.request_id, 400, out);
      return;
    }
    ledMode = (LedMode)idx;
    sendLedToUno();
    saveLed();
    needStatePublish = true;
    out["led"] = LED_NAMES[ledMode];
    respondMethod(req.request_id, 200, out);
  } else if (az_span_is_content_equal(req.name, AZ_SPAN_FROM_STR("ping"))) {
    out["uptime"] = millis() / 1000;
    out["fw"] = FW_VERSION;
    respondMethod(req.request_id, 200, out);
  } else {
    out["error"] = "unknown method";
    respondMethod(req.request_id, 404, out);
  }
}

static void handleC2D(const byte* payload, unsigned int length) {
  JsonDocument in;
  if (deserializeJson(in, payload, length)) {
    Serial.println("[c2d] invalid JSON");
    return;
  }
  const char* msg = in["message"] | "";
  Serial.printf("[c2d] message: %s\n", msg);
  saveMessage(msg);

  if (!in["id"].isNull()) {
    JsonDocument ack;
    ack["type"] = "ack";
    ack["id"] = in["id"];
    publishTelemetry(ack);
  }
}

static void mqttCallback(char* topic, byte* payload, unsigned int length) {
  az_span topicSpan = az_span_create((uint8_t*)topic, strlen(topic));

  az_iot_hub_client_method_request methodReq;
  if (az_result_succeeded(az_iot_hub_client_methods_parse_received_topic(&hubClient, topicSpan, &methodReq))) {
    handleMethod(methodReq, payload, length);
    return;
  }
  az_iot_hub_client_c2d_request c2dReq;
  if (az_result_succeeded(az_iot_hub_client_c2d_parse_received_topic(&hubClient, topicSpan, &c2dReq))) {
    handleC2D(payload, length);
    return;
  }
  az_iot_hub_client_twin_response twinResp;
  if (az_result_succeeded(az_iot_hub_client_twin_parse_received_topic(&hubClient, topicSpan, &twinResp))) {
    if (twinResp.status >= 300) Serial.printf("[twin] status %d\n", twinResp.status);
    return;
  }
  Serial.printf("[mqtt] unhandled topic %s\n", topic);
}

// ======================================================= device -> cloud

static void publishState() {
  // 1) as a regular message, so the live dashboard updates immediately
  JsonDocument doc;
  doc["type"] = "state";
  doc["led"] = LED_NAMES[ledMode];
  doc["fw"] = FW_VERSION;
  if (!publishTelemetry(doc)) return;

  // 2) as twin reported properties, so the web app knows it after a restart
  char topic[128];
  char rid[12];
  snprintf(rid, sizeof(rid), "%lu", (unsigned long)++twinRequestId);
  if (az_result_succeeded(az_iot_hub_client_twin_patch_get_publish_topic(
          &hubClient, az_span_create((uint8_t*)rid, strlen(rid)), topic, sizeof(topic), NULL))) {
    JsonDocument reported;
    reported["led"] = LED_NAMES[ledMode];
    reported["fw"] = FW_VERSION;
    publishJson(topic, reported);
  }
  needStatePublish = false;
}

static void sendTelemetry() {
  JsonDocument doc;
  doc["type"] = "telemetry";
  // Sensor values come from the UNO; drop them if the UNO went silent.
  if (millis() - lastUnoMsg < UNO_TIMEOUT_MS) {
    if (!isnan(temperature)) doc["temperature"] = serialized(String(temperature, 1));
    if (!isnan(humidity)) doc["humidity"] = serialized(String(humidity, 1));
    if (waterLevel >= 0) doc["water"] = waterLevel;
  }
  doc["rssi"] = WiFi.RSSI();
  doc["uptime"] = millis() / 1000;
  doc["led"] = LED_NAMES[ledMode];
  publishTelemetry(doc);
}

// ============================================================ UNO link

static void handleUnoLine(const char* line) {
  JsonDocument doc;
  if (deserializeJson(doc, line)) {
    // v1 UNO firmware compatibility: single characters
    if (strcmp(line, "W") == 0) queueAlert("flood", -1);
    else if (strcmp(line, "H") == 0) queueAlert("intrusion", -1);
    return;
  }
  lastUnoMsg = millis();
  const char* t = doc["t"] | "";
  if (strcmp(t, "hb") == 0) {
    waterLevel = doc["water"] | -1;
    // "temp"/"hum" are omitted by the UNO when the DHT21 read fails
    temperature = doc["temp"].is<float>() ? doc["temp"].as<float>() : NAN;
    humidity = doc["hum"].is<float>() ? doc["hum"].as<float>() : NAN;
    sendLedToUno();  // resync: the UNO may have been reset
  } else if (strcmp(t, "water") == 0) {
    waterLevel = doc["v"] | -1;
    if ((doc["s"] | 0) == 1) queueAlert("flood", waterLevel);
  } else if (strcmp(t, "motion") == 0) {
    if ((doc["s"] | 0) == 1) queueAlert("intrusion", -1);
  }
}

static void readUno() {
  while (link.available()) {
    char c = link.read();
    if (c == '\r') continue;
    if (c == '\n') {
      lineBuf[lineLen] = '\0';
      if (lineLen) handleUnoLine(lineBuf);
      lineLen = 0;
    } else if (lineLen < sizeof(lineBuf) - 1) {
      lineBuf[lineLen++] = c;
    } else {
      lineLen = 0;  // overflow: drop the line
    }
  }
  // v1 UNO sends "W"/"H" without newline
  if (lineLen == 1 && (lineBuf[0] == 'W' || lineBuf[0] == 'H') && !link.available()) {
    lineBuf[1] = '\0';
    handleUnoLine(lineBuf);
    lineLen = 0;
  }
}

// ======================================================= connectivity

static void ensureConnected() {
  unsigned long now = millis();

  if (WiFi.status() != WL_CONNECTED) {
    digitalWrite(PIN_STATUS_LED, LOW);
    return;  // WiFi auto-reconnect is enabled; just wait
  }

  if (!timeSynced) {
    if (time(NULL) < 1700000000) return;  // SNTP still running
    timeSynced = true;
    Serial.printf("[time] synced: %lu\n", (unsigned long)time(NULL));
  }

  // Refresh the SAS token before it expires: drop the connection, reconnect below.
  if (mqtt.connected() && (uint32_t)time(NULL) + SAS_REFRESH_MARGIN_S >= sasExpiry) {
    Serial.println("[sas] token expiring, reconnecting");
    mqtt.disconnect();
  }

  if (mqtt.connected()) {
    digitalWrite(PIN_STATUS_LED, HIGH);
    return;
  }
  digitalWrite(PIN_STATUS_LED, LOW);
  if ((long)(now - nextMqttAttempt) < 0) return;
  nextMqttAttempt = now + MQTT_RETRY_MS;

  if (!generateSasToken()) return;
  Serial.print("[mqtt] connecting... ");
  if (mqtt.connect(mqttClientId, mqttUsername, sasToken)) {
    Serial.println("connected");
    mqtt.subscribe(AZ_IOT_HUB_CLIENT_C2D_SUBSCRIBE_TOPIC);
    mqtt.subscribe(AZ_IOT_HUB_CLIENT_METHODS_SUBSCRIBE_TOPIC);
    mqtt.subscribe(AZ_IOT_HUB_CLIENT_TWIN_RESPONSE_SUBSCRIBE_TOPIC);
    needStatePublish = true;
    nextTelemetry = now;  // send a fresh reading right away
  } else {
    Serial.printf("failed, state=%d\n", mqtt.state());
  }
}

// ================================================================ main

void setup() {
  Serial.begin(LINK_BAUD);
  Serial.println();
  Serial.println("Smart Monitor gateway " FW_VERSION);

  pinMode(PIN_STATUS_LED, OUTPUT);
  digitalWrite(PIN_STATUS_LED, LOW);

  loadPersisted();
  sendLedToUno();

  WiFi.mode(WIFI_STA);
  WiFi.setAutoReconnect(true);
  WiFi.persistent(false);
  WiFi.begin(IOT_CONFIG_WIFI_SSID, IOT_CONFIG_WIFI_PASSWORD);
  configTime(0, 0, "pool.ntp.org", "time.nist.gov");  // UTC; SAS tokens need correct epoch

  if (!initHubClient()) {
    Serial.println("FATAL: Azure client init failed, check iot_configs.h");
  }
}

void loop() {
  unsigned long now = millis();

  ensureConnected();
  mqtt.loop();
  readUno();

  if (mqtt.connected()) {
    if (needStatePublish) publishState();
    flushAlerts();
    if ((long)(now - nextTelemetry) >= 0) {
      nextTelemetry = now + TELEMETRY_INTERVAL_MS;
      sendTelemetry();
    }
  }

  yield();
}
