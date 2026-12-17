/*
 * Smart Monitor v2 - Arduino UNO (ATmega328P) sensor node
 *
 * Reads the water sensor, the motion/intrusion sensor and the DHT21
 * (temperature / humidity) and reports to the ESP8266 gateway over serial as
 * one JSON object per line:
 *
 *   {"t":"water","v":523,"s":1}     water state changed (s=1 flood, s=0 dry)
 *   {"t":"motion","s":1}            intrusion detected
 *   {"t":"hb","water":112,"motion":0,"flood":0,"temp":23.4,"hum":41.0}
 *                                   heartbeat every HEARTBEAT_MS
 *                                   ("temp"/"hum" omitted if the DHT read fails)
 *
 * and listens for one command from the ESP8266 (dashboard LED):
 *
 *   {"t":"led","m":0}               0 = off, 1 = on, 2 = blink  -> LED on D10
 *
 * Anything else the ESP prints (its log lines) is ignored.
 *
 * Libraries: DHT sensor library (Adafruit) + Adafruit Unified Sensor.
 *
 * Improvements over v1:
 *  - hysteresis + N consecutive readings before raising/clearing a flood
 *    (no more alert storms around the threshold);
 *  - motion input debounced, with a re-arm cooldown;
 *  - structured messages carry the measured value, heartbeat lets the
 *    cloud see the water level continuously and know the UNO is alive;
 *  - the dashboard LED sits on the UNO (D10); the ESP forwards the command.
 */

#include <DHT.h>

// ---------------------------------------------------------------- pins
const uint8_t PIN_WATER_POWER = 7;   // powers the water sensor only while reading (less corrosion)
const uint8_t PIN_WATER_SIGNAL = A5;
const uint8_t PIN_WEB_LED = 10;      // LED controlled from the dashboard (via the ESP)
const uint8_t PIN_MOTION = 12;
const bool MOTION_ACTIVE_LOW = true;  // E18-D80NK (NPN NO) pulls the line LOW on detection
const uint8_t PIN_DHT = 8;
#define DHTTYPE DHT21

// ------------------------------------------------------------- tuning
const unsigned long LINK_BAUD = 9600;          // must match the ESP8266
const unsigned long WATER_READ_MS = 1000;
const int WATER_ON_THRESHOLD = 200;            // raw ADC value (0..1023)
const int WATER_OFF_THRESHOLD = 150;           // hysteresis
const uint8_t WATER_CONFIRM_READINGS = 3;      // consecutive readings to change state
const unsigned long MOTION_DEBOUNCE_MS = 50;
const unsigned long MOTION_COOLDOWN_MS = 10000;  // max one intrusion event per 10 s
const unsigned long HEARTBEAT_MS = 5000;
const unsigned long DHT_READ_MS = 2500;        // DHT21 needs >= 2 s between reads
const unsigned long BLINK_INTERVAL_MS = 500;

// --------------------------------------------------------------- state
DHT dht(PIN_DHT, DHTTYPE);
float temperature = NAN;
float humidity = NAN;
unsigned long nextDhtRead = 0;

int waterLevel = 0;
bool flood = false;
uint8_t waterCounter = 0;

bool motionStable = false;
bool motionLastRaw = false;
unsigned long motionChangedAt = 0;
unsigned long lastMotionEventAt = 0;
bool motionEverReported = false;

unsigned long nextWaterRead = 0;
unsigned long nextHeartbeat = 0;

uint8_t ledMode = 0;                // 0 off, 1 on, 2 blink
bool ledLevel = false;
unsigned long lastBlink = 0;

char rxBuf[48];                     // ESP log lines are longer: they overflow and get dropped
uint8_t rxLen = 0;
bool rxOverflow = false;

int readWater() {
  digitalWrite(PIN_WATER_POWER, HIGH);
  delay(10);
  int v = analogRead(PIN_WATER_SIGNAL);
  digitalWrite(PIN_WATER_POWER, LOW);
  return v;
}

bool readMotionRaw() {
  bool level = digitalRead(PIN_MOTION) == HIGH;
  return MOTION_ACTIVE_LOW ? !level : level;
}

void sendWater() {
  Serial.print(F("{\"t\":\"water\",\"v\":"));
  Serial.print(waterLevel);
  Serial.print(F(",\"s\":"));
  Serial.print(flood ? 1 : 0);
  Serial.println(F("}"));
}

void sendMotion() {
  Serial.println(F("{\"t\":\"motion\",\"s\":1}"));
}

void sendHeartbeat() {
  Serial.print(F("{\"t\":\"hb\",\"water\":"));
  Serial.print(waterLevel);
  Serial.print(F(",\"motion\":"));
  Serial.print(motionStable ? 1 : 0);
  Serial.print(F(",\"flood\":"));
  Serial.print(flood ? 1 : 0);
  if (!isnan(temperature)) {
    Serial.print(F(",\"temp\":"));
    Serial.print(temperature, 1);
  }
  if (!isnan(humidity)) {
    Serial.print(F(",\"hum\":"));
    Serial.print(humidity, 1);
  }
  Serial.println(F("}"));
}

void updateDht(unsigned long now) {
  if ((long)(now - nextDhtRead) < 0) return;
  nextDhtRead = now + DHT_READ_MS;
  // NAN on a failed read, so a broken sensor shows as "no data" instead of a stale value.
  temperature = dht.readTemperature();
  humidity = dht.readHumidity();
}

void updateWater(unsigned long now) {
  if ((long)(now - nextWaterRead) < 0) return;
  nextWaterRead = now + WATER_READ_MS;

  waterLevel = readWater();
  bool wantFlood = flood ? (waterLevel > WATER_OFF_THRESHOLD) : (waterLevel > WATER_ON_THRESHOLD);

  if (wantFlood != flood) {
    if (++waterCounter >= WATER_CONFIRM_READINGS) {
      flood = wantFlood;
      waterCounter = 0;
      sendWater();
    }
  } else {
    waterCounter = 0;
  }
}

void updateMotion(unsigned long now) {
  bool raw = readMotionRaw();
  if (raw != motionLastRaw) {
    motionLastRaw = raw;
    motionChangedAt = now;
  }
  if (raw != motionStable && now - motionChangedAt >= MOTION_DEBOUNCE_MS) {
    motionStable = raw;
    bool cooledDown = !motionEverReported || now - lastMotionEventAt >= MOTION_COOLDOWN_MS;
    if (motionStable && cooledDown) {
      lastMotionEventAt = now;
      motionEverReported = true;
      sendMotion();
    }
  }
}

void setLed(uint8_t mode) {
  ledMode = mode;
  if (ledMode != 2) {
    ledLevel = ledMode == 1;
    digitalWrite(PIN_WEB_LED, ledLevel ? HIGH : LOW);
  }
}

// Expects exactly {"t":"led","m":N}; everything else is ignored.
void handleEspLine(const char* line) {
  if (strncmp(line, "{\"t\":\"led\",\"m\":", 15) != 0) return;
  char m = line[15];
  if (m >= '0' && m <= '2' && line[16] == '}') setLed(m - '0');
}

void readEsp() {
  while (Serial.available()) {
    char c = Serial.read();
    if (c == '\r') continue;
    if (c == '\n') {
      rxBuf[rxLen] = '\0';
      if (!rxOverflow && rxLen) handleEspLine(rxBuf);
      rxLen = 0;
      rxOverflow = false;
    } else if (rxLen < sizeof(rxBuf) - 1) {
      rxBuf[rxLen++] = c;
    } else {
      rxOverflow = true;
    }
  }
}

void updateBlink(unsigned long now) {
  if (ledMode != 2 || now - lastBlink < BLINK_INTERVAL_MS) return;
  lastBlink = now;
  ledLevel = !ledLevel;
  digitalWrite(PIN_WEB_LED, ledLevel ? HIGH : LOW);
}

void setup() {
  pinMode(PIN_WATER_POWER, OUTPUT);
  digitalWrite(PIN_WATER_POWER, LOW);
  pinMode(PIN_WEB_LED, OUTPUT);
  digitalWrite(PIN_WEB_LED, LOW);
  pinMode(PIN_MOTION, INPUT_PULLUP);  // E18-D80NK is NPN open-collector: needs a pull-up

  Serial.begin(LINK_BAUD);
  dht.begin();

  // Don't report an intrusion just because the sensor starts in the active state.
  motionStable = motionLastRaw = readMotionRaw();
}

void loop() {
  unsigned long now = millis();
  updateWater(now);
  updateMotion(now);
  updateDht(now);
  readEsp();
  updateBlink(now);
  if ((long)(now - nextHeartbeat) >= 0) {
    nextHeartbeat = now + HEARTBEAT_MS;
    sendHeartbeat();
  }
}
