# Smart Monitor

Home monitoring system: an **Arduino UNO** reads all the sensors (water, motion,
DHT21 temperature/humidity), and an **ESP8266** is the gateway that sends everything through **Azure IoT Hub** to
a **FastAPI** web app with a live dashboard (WebSocket), history, email alerts and LED control.

```mermaid
flowchart LR
  subgraph Home
    W[Water sensor] --> UNO[Arduino UNO]
    M[Motion sensor] --> UNO
    DHT[DHT21] --> UNO
    UNO <-- "serial JSON 9600" --> ESP[ESP8266]
    UNO --> LED[Web LED D10]
  end
  ESP <-- "MQTT/TLS<br/>telemetry · direct methods · C2D · twin" --> HUB[(Azure IoT Hub)]
  HUB -- "Event Hub endpoint" --> APP[FastAPI]
  APP -- "direct method / C2D" --> HUB
  APP --- DB[(SQLite / Azure SQL)]
  APP -- SMTP --> MAIL[Alert email]
  APP <-- WebSocket --> UI[Browser dashboard]
```

## Status

### Done

- **Wiring:** the water sensor (HW-038), the motion sensor (E18-D80NK), the DHT21 and the web LED are connected on a
  breadboard to the UNO R3 + WiFi ESP8266 board (see [Hardware](#hardware)).
- **UNO and ESP8266 firmware** uploaded and tested on the board: heartbeat, flood and motion events, MQTT connection to IoT Hub.
- **Azure:** IoT Hub, the device and the consumer group are created; `backend/.env` and `iot_configs.h` are filled in.
- **End-to-end:** telemetry reaches the dashboard, alerts are raised for flood / intrusion.
- **Email:** alerts are emailed to every registered account (see [Email alerts](#email-alerts)).
- **Cloud:** the backend runs on Azure App Service at <https://smartmonitor-web.azurewebsites.net>,
  deployed by GitHub Actions on every push to `main` once CI passes.
- Backend tests, **simulator mode**, Docker, CI (tests + firmware build).
- Wiring diagram: `docs/breadboard-wiring.svg`.

### Next steps

1. Close sign-ups on the public site (`ALLOW_SIGNUP=false` in the App Service settings) once the accounts exist.
2. Architecture diagram for the current hardware.
3. Demonstration.

## Validation

Tested on the real board, end to end (sensor → UNO → ESP8266 → IoT Hub → web app → browser / email).

**Normal operation**

| Test | Expected | Result |
|---|---|---|
| Sensors idle, HW-038 dry | heartbeat every 5 s with `water` ≈ 0, `motion` 0, temperature and humidity | Passed |
| Drop of water across the HW-038 | after 3 readings above 200: `{"t":"water","s":1}`, flood alert on the dashboard, email | Passed |
| Hand in front of the E18-D80NK | `{"t":"motion","s":1}`, intrusion alert on the dashboard, email | To verify |
| ESP8266 boot | Wi-Fi, time sync, MQTT connected, telemetry every 10 s | Passed |
| Dashboard LED buttons | the LED on D10 follows; the UI shows the state confirmed by the device | To verify |
| Message from the dashboard | `sent → delivered` once the ESP sends its `ack` | To verify |

**Edge cases**

| Case | What happens | Result |
|---|---|---|
| Loose GND wire on the breadboard | every sensor reads wrong at once (water ≈ 950, motion stuck, no DHT data); fixed by reseating GND | Found and fixed |
| DHT21 read fails | `temp`/`hum` are left out of the heartbeat, the dashboard shows "no data" instead of a stale value | Passed |
| UNO silent (e.g. ESP in log mode) | the ESP stops sending sensor values instead of repeating old ones | Passed |
| Sensor stays triggered | no alert storm: water needs 3 readings + hysteresis (200 / 150), motion max one event per 10 s, email max one per alert type per 5 min | Passed |
| Board offline | alerts are queued on the ESP (up to 8) and sent on reconnect; C2D messages wait in IoT Hub | To verify |
| Running without hardware | simulator mode produces data and has buttons for flood / intrusion | Passed (automated tests) |

## Limitations

- **Free hosting tier (F1):** no *Always On*. After ~20 minutes without visitors the app sleeps and stops reading
  IoT Hub, so alerts (and their emails) are missed until the site is opened again. The B1 tier fixes this.
- **Alert queue in RAM:** the ESP's offline queue (8 alerts) is lost if the ESP reboots while offline.
- **Messages are not shown on the device:** they are stored in the ESP's EEPROM (last one only) and logged, but
  there is no display.
- **Motion = obstacle in front:** the E18-D80NK is an infrared proximity switch (3–80 cm, set by the screw on its
  back), not a room-wide PIR. It only sees what is directly in front of the lens.
- **No live motion state on the dashboard:** only intrusion alerts are shown.
- **One device:** the app monitors a single device (`DEVICE_ID`); every registered account gets its alerts.
- **One backend at a time:** a local backend and the cloud one both read IoT Hub, so running both sends every
  alert email twice.
- **SQLite:** fine for one instance; the app must run as a single worker (see [Deploy](#deploy-to-azure-app-service)).
- A prototype for a demo, not a certified safety or alarm system.

## Features

| Area | What it does |
|---|---|
| **Secrets** | everything in `backend/.env` / `firmware/esp8266_gateway/iot_configs.h`, ignored by git |
| **Users** | bcrypt passwords, signed session, `SameSite=Strict` cookie |
| **Live data** | WebSocket push + history chart (1h → 7 days) |
| **LED command** | *direct method*: the UI shows the state **confirmed** by the device (on / off / blink) |
| **Messages** | `sent → delivered` status (the ESP sends an `ack`), stored in EEPROM |
| **Alerts** | stored in the DB, can be acknowledged in the UI, email with *cooldown*, browser notification |
| **Listener** | async task with reconnect and back-off |
| **ESP8266** | automatic SAS token renewal, non-blocking loop, alerts queued while offline, persistent LED state |
| **UNO** | hysteresis + confirmation for water, debounce for motion, heartbeat with all values |
| **Development** | simulator mode, tests, CI, Docker |

## Structure

```
backend/                 web app (FastAPI)
  app/
    iot/                 azure.py (IoT Hub) · simulator.py (fake device)
    services/            ingest · broadcaster (WebSocket) · notifier (email) · state
    routers/             pages · auth · api (REST + /api/ws)
    templates/ static/   UI
  tests/
firmware/
  atmega_sensors/        Arduino UNO
  esp8266_gateway/       ESP8266 (the ESP-12E on the combo board)
.github/workflows/       ci.yml (tests + firmware build) · deploy.yml (Azure App Service)
```

## Quick start (no hardware)

```bash
cd backend
uv venv && uv pip install -e '.[dev]'      # or: python -m venv .venv && pip install -e '.[dev]'
cp .env.example .env                       # IOT_MODE=simulator is the default
# set a long SECRET_KEY in .env
uv run uvicorn app.main:app --reload
```

Open <http://localhost:8000>, create an account and you will see simulated data.
In simulator mode there are buttons to trigger a flood / intrusion.

With Docker: `docker compose up --build` (reads `backend/.env`).

Tests: `uv run pytest` · lint: `uv run ruff check .`

## Email alerts

Set in `backend/.env` (example for Yahoo; Gmail is `smtp.gmail.com`):

```
SMTP_HOST=smtp.mail.yahoo.com
SMTP_PORT=587
SMTP_USERNAME=sender@yahoo.com
SMTP_PASSWORD=app-password          # an app password, 16 letters, no spaces
SMTP_FROM=sender@yahoo.com
ALERT_RECIPIENTS=                   # optional extra addresses, comma separated
ALERT_EMAIL_COOLDOWN_S=300
```

Each alert is emailed to **every registered account** plus `ALERT_RECIPIENTS`, in Bcc, at most
once per alert type every `ALERT_EMAIL_COOLDOWN_S` seconds. Restart the backend after changing `.env`.

## Azure setup

```bash
az extension add --name azure-iot
HUB=hub-name; RG=resource-group

az iot hub create -n $HUB -g $RG --sku F1 --partition-count 2
# new hubs have SAS authentication disabled; this project uses SAS keys
az resource update -g $RG -n $HUB --resource-type Microsoft.Devices/IotHubs --set properties.disableLocalAuth=false
az iot hub device-identity create -n $HUB -d ArduinoID
az iot hub consumer-group create --hub-name $HUB -n webapp

# device key -> firmware/esp8266_gateway/iot_configs.h
az iot hub device-identity show -n $HUB -d ArduinoID --query authentication.symmetricKey.primaryKey -o tsv
# -> IOTHUB_CONNECTION_STRING
az iot hub connection-string show -n $HUB --policy-name service -o tsv
# -> EVENTHUB_CONNECTION_STRING
az iot hub connection-string show -n $HUB --policy-name service --eh -o tsv
```

In `backend/.env`: `IOT_MODE=azure`, the two connection strings, `EVENTHUB_CONSUMER_GROUP=webapp`.

> **Hostnames.** New hubs have three hostnames: `<hub>.azure-devices.net` (classic),
> `<hub>.device.azure-devices.net` and `<hub>.service.azure-devices.net`.
> - `az ... connection-string show --policy-name service` returns `HostName=<hub>.device...`, which
>   the hub rejects for service operations (twin, direct methods → `400`). In
>   `IOTHUB_CONNECTION_STRING` use `HostName=<hub>.service.azure-devices.net`.
> - In `iot_configs.h` use the **classic** hostname `<hub>.azure-devices.net`: its certificate
>   chains up to *DigiCert Global Root G2*, which is in `azure_ca.h` from the Azure SDK for C. `.device.` uses
>   an ECC chain up to *DigiCert Global Root G3*, which the firmware doesn't have → TLS fails.
>
> Current instance: hub `smartmonitor-hub`, resource group `Smart-monitor`,
> region `germanywestcentral` (the *Azure for Students* subscription only allows a few EU regions).

> The app uses the **`service`** policy, not `iothubowner`: if the key leaks, it can't be used to
> delete/create devices.

## Hardware

### Board: UNO R3 + WiFi ESP8266 (combo, single PCB)

The ATmega328P and the ESP8266 (ESP-12E) are on the same board and are linked **internally** through the DIP switches
(with an on-board level shifter): ATmega TX/RX ↔ ESP RXD/TXD. **No wire is needed between the UNO and the ESP.**

| Mode | 1 | 2 | 3 | 4 | 5 | 6 | 7 | 8 |
|---|---|---|---|---|---|---|---|---|
| **Run** (ATmega ↔ ESP) | ON | ON | OFF | OFF | OFF | OFF | OFF | OFF |
| Upload UNO sketch (USB ↔ ATmega) | OFF | OFF | ON | ON | OFF | OFF | OFF | OFF |
| Upload ESP sketch (USB ↔ ESP, flash) | OFF | OFF | OFF | OFF | ON | ON | ON | OFF |
| ESP logs (USB ↔ ESP, Serial Monitor 9600) | OFF | OFF | OFF | OFF | ON | ON | OFF | OFF |

### Connections

![Breadboard wiring](docs/breadboard-wiring.svg)

| From | To | Notes |
|---|---|---|
| Water sensor HW-038 `+` | UNO **D7** | powered only while reading (less corrosion) |
| Water sensor HW-038 `S` | UNO **A5** | `−` to GND; dry ≈ 0, wet > 200 |
| Motion sensor E18-D80NK black (OUT) | UNO **D12** | NPN open collector, active LOW, internal pull-up on; brown 5 V, blue GND |
| Web-controlled LED | UNO **D10** | + 220 Ω resistor; the command comes from the ESP over the serial link |
| DHT21 DATA | UNO **D8** | + 10 kΩ pull-up to 5 V (if it isn't a module); VCC to 5 V |
| Status LED | the blue LED on the ESP-12E module (GPIO2) | on = not connected to IoT Hub |

> - Nothing is wired to the ESP: it only has the cloud connection and the status LED on the module.
> - The ATmega ↔ ESP link is the board's hardware UART at 9600 baud. The ESP's logs go out on the same
>   Serial (the ATmega ignores them) and can be seen in "ESP logs" mode.
> - All sensors must share GND with the UNO: a loose GND wire makes every sensor read wrong at once.

### Firmware

Libraries (Library Manager):
- UNO: **DHT sensor library** + **Adafruit Unified Sensor**
- ESP8266: **Azure SDK for C**, **PubSubClient**, **ArduinoJson** (v7). Board: *Generic ESP8266 Module*, Flash Size 4MB, esp8266 core 3.x.

```bash
cp firmware/esp8266_gateway/iot_configs.example.h firmware/esp8266_gateway/iot_configs.h   # fill it in
# DIP 3+4 ON (rest OFF); press RESET when the upload starts if it fails
arduino-cli compile -b arduino:avr:uno --upload -p /dev/ttyUSB0 firmware/atmega_sensors
# DIP 5+6+7 ON (rest OFF)
arduino-cli compile -b esp8266:esp8266:generic:eesz=4M --upload -p /dev/ttyUSB0 firmware/esp8266_gateway
# then DIP 1+2 ON (rest OFF) to run
```

## Message protocol

**UNO → ESP** (one JSON line):
`{"t":"water","v":523,"s":1}` · `{"t":"motion","s":1}` ·
`{"t":"hb","water":112,"motion":0,"flood":0,"temp":23.4,"hum":41.0}` (every 5 s; `temp`/`hum` are missing if the DHT read fails)

**ESP → UNO:** `{"t":"led","m":0|1|2}` (off / on / blink), on every command and after every heartbeat
(resync if the UNO was reset). Test without the ESP: DIP 3+4, Serial Monitor 9600, send `{"t":"led","m":1}`.

**ESP → cloud** (D2C telemetry, `content-type: application/json`):

```json
{"type":"telemetry","temperature":23.4,"humidity":41.0,"water":112,"rssi":-61,"uptime":3600,"led":"off"}
{"type":"alert","kind":"flood","value":640}
{"type":"alert","kind":"intrusion"}
{"type":"ack","id":17}
{"type":"state","led":"on","fw":"2.0.0"}
```

**Cloud → ESP:** direct method `setLed {"mode":"on|off|blink"}`, `ping`;
C2D message `{"id":17,"message":"text"}`; reported twin properties `{"led","fw"}`.

## API

All routes require authentication (session cookie).

| Method | Route | |
|---|---|---|
| GET | `/api/state` | current state (online, LED, last telemetry) |
| GET | `/api/telemetry?hours=6` | history (max 360 points, averaged) |
| GET | `/api/alerts` · POST `/api/alerts/{id}/ack` | alerts |
| GET | `/api/commands` | commands and messages sent |
| POST | `/api/led` `{"mode":"on"}` | LED command (waits for confirmation) |
| POST | `/api/messages` `{"text":"…"}` | message to the device |
| WS | `/api/ws` | live events: `status`, `telemetry`, `alert`, `command` |

Interactive documentation: `/docs`.

## Deploy to Azure App Service

1. Create a Linux App Service, Python 3.13. In *Configuration*: **Web sockets = On**, **Always On = On** (Basic tier or higher).
2. *Startup command*: `python -m uvicorn app.main:app --host 0.0.0.0 --port 8000 --proxy-headers --forwarded-allow-ips=*`
3. *App settings*: the variables from `.env.example` (including the `SMTP_*` ones), with
   `DATABASE_URL=sqlite:////home/data/app.db` and `SECURE_COOKIES=true`.
4. In GitHub: the secrets `AZURE_CLIENT_ID`, `AZURE_TENANT_ID`, `AZURE_SUBSCRIPTION_ID` (OIDC) and
   the variable `AZURE_WEBAPP_NAME`. The `deploy.yml` workflow runs after a successful CI on `main`.

> Run **a single instance / a single worker**: the Event Hub listener and the WebSockets live
> in the same process.

> Current instance: web app `smartmonitor-web` (<https://smartmonitor-web.azurewebsites.net>) on plan
> `smartmonitor-plan`, **F1 Free**, region `italynorth` (no F1 quota in `germanywestcentral`).
> F1 has no *Always On*: after ~20 minutes without visitors the app sleeps and stops reading IoT Hub,
> so alerts are missed until the site is opened again. GitHub Actions logs in with the app registration
> `smartmonitor-github-deploy` (OIDC, *Website Contributor* on this web app only).
