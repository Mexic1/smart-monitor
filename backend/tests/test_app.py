import time

from app.config import Settings
from app.models import Telemetry
from app.routers.api import downsample
from app.security import hash_password, verify_password
from app.services.ingest import normalise
from app.services.notifier import EmailNotifier
from tests.conftest import push

# ---------------------------------------------------------------- auth


def test_password_hashing():
    h = hash_password("secret-pass")
    assert h != "secret-pass"
    assert verify_password("secret-pass", h)
    assert not verify_password("wrong", h)


def test_dashboard_requires_login(client):
    r = client.get("/", follow_redirects=False)
    assert r.status_code == 303 and r.headers["location"] == "/login"
    assert client.get("/api/state").status_code == 401


def test_signup_validation(client):
    r = client.post(
        "/signup",
        data={"email": "x@y.ro", "password": "short", "password_repeat": "short"},
        follow_redirects=True,
    )
    assert "at least 8" in r.text
    r = client.post(
        "/signup",
        data={"email": "x@y.ro", "password": "parola123", "password_repeat": "altceva1"},
        follow_redirects=True,
    )
    assert "passwords don&#39;t match" in r.text or "passwords don't match" in r.text


def test_duplicate_signup_and_bad_login(auth_client):
    auth_client.post("/logout")
    r = auth_client.post(
        "/signup",
        data={"email": "A@B.ro", "password": "parola123", "password_repeat": "parola123"},
        follow_redirects=True,
    )
    assert "already exists" in r.text
    r = auth_client.post(
        "/signin", data={"email": "a@b.ro", "password": "nope"}, follow_redirects=True
    )
    assert "Wrong email or password" in r.text


def test_signup_disabled(settings, sim):
    from fastapi.testclient import TestClient

    from app.main import create_app

    settings.allow_signup = False
    with TestClient(create_app(settings, sim)) as c:
        r = c.post(
            "/signup",
            data={"email": "x@y.ro", "password": "parola123", "password_repeat": "parola123"},
            follow_redirects=True,
        )
        assert "disabled" in r.text


# ------------------------------------------------------------- ingest


def test_normalise_legacy_messages():
    assert normalise({"inundatie": "inundatie"}) == {"type": "alert", "kind": "flood"}
    assert normalise({"hot": "hot"}) == {"type": "alert", "kind": "intrusion"}
    assert normalise({"temperature": 20, "humidity": 40})["type"] == "telemetry"
    assert normalise({"foo": 1}) is None


def test_telemetry_flow(auth_client):
    push(auth_client, {"type": "telemetry", "temperature": 21.5, "humidity": 40, "water": 12})
    push(auth_client, {"type": "telemetry", "temperature": float("nan"), "humidity": 41})

    state = auth_client.get("/api/state").json()
    assert state["online"] is True
    assert state["telemetry"]["humidity"] == 41
    assert state["telemetry"]["temperature"] is None  # NaN -> null

    hist = auth_client.get("/api/telemetry?hours=1").json()
    assert [h["temperature"] for h in hist][-2:] == [21.5, None]


def test_messages_from_other_devices_are_ignored(auth_client):
    push(auth_client, {"type": "telemetry", "temperature": 99}, device_id="intruder")
    assert 99 not in [t["temperature"] for t in auth_client.get("/api/telemetry").json()]


def test_live_websocket(auth_client):
    with auth_client.websocket_connect("/api/ws") as ws:
        assert ws.receive_json()["event"] == "status"
        push(auth_client, {"type": "alert", "kind": "flood", "value": 600})
        alert = ws.receive_json()
        while alert["event"] != "alert":
            alert = ws.receive_json()
        assert alert["data"]["kind"] == "flood" and alert["data"]["value"] == 600


def test_websocket_rejects_anonymous(client):
    import pytest
    from starlette.websockets import WebSocketDisconnect

    with pytest.raises(WebSocketDisconnect), client.websocket_connect("/api/ws") as ws:
        ws.receive_json()


def test_alert_ack(auth_client):
    push(auth_client, {"type": "alert", "kind": "intrusion"})
    [alert] = auth_client.get("/api/alerts").json()
    assert alert["acknowledged_at"] is None
    r = auth_client.post(f"/api/alerts/{alert['id']}/ack")
    assert r.json()["acknowledged_at"] is not None


# ----------------------------------------------------------- commands


def test_led_command(auth_client, sim):
    r = auth_client.post("/api/led", json={"mode": "blink"})
    assert r.status_code == 200 and r.json()["status"] == "delivered"
    assert sim.led == "blink"
    assert auth_client.get("/api/state").json()["led"] == "blink"
    assert auth_client.post("/api/led", json={"mode": "disco"}).status_code == 422


def test_led_command_device_offline(auth_client, sim):
    from app.iot.base import DeviceError

    async def boom(mode):
        raise DeviceError("The device is not responding")

    sim.set_led = boom
    r = auth_client.post("/api/led", json={"mode": "on"})
    assert r.status_code == 504
    assert auth_client.get("/api/commands").json()[0]["status"] == "failed"


def test_message_is_acknowledged(auth_client):
    r = auth_client.post("/api/messages", json={"text": "salut"})
    assert r.status_code == 200
    cid = r.json()["id"]
    for _ in range(30):
        cmd = next(c for c in auth_client.get("/api/commands").json() if c["id"] == cid)
        if cmd["status"] == "delivered":
            break
        time.sleep(0.05)
    assert cmd["status"] == "delivered"


# --------------------------------------------------------------- misc


def test_email_cooldown():
    n = EmailNotifier(Settings(secret_key="x" * 40, alert_email_cooldown_s=300))
    assert n.should_send("flood", now=1000)
    n._last_sent["flood"] = 1000
    assert not n.should_send("flood", now=1100)
    assert n.should_send("intrusion", now=1100)
    assert n.should_send("flood", now=1301)


def test_email_recipients_are_accounts_plus_extra():
    s = Settings(secret_key="x" * 40, alert_recipients="Extra@x.ro, a@b.ro")
    n = EmailNotifier(s, user_emails=lambda: ["a@b.ro", "c@d.ro"])
    assert n.recipients() == ["a@b.ro", "c@d.ro", "extra@x.ro"]


def test_alert_email_bcc_to_registered_accounts(auth_client, monkeypatch):
    sent = []

    async def fake_send(msg, **kw):
        sent.append(msg)

    monkeypatch.setattr("app.services.notifier.aiosmtplib.send", fake_send)
    ctx = auth_client.app.state.ctx
    ctx.ingestor.notifier.s = ctx.settings.model_copy(
        update={"smtp_host": "smtp.example.com", "smtp_from": "from@x.ro"}
    )
    push(auth_client, {"type": "alert", "kind": "flood", "value": 500})
    assert len(sent) == 1
    assert sent[0]["From"] == "from@x.ro" and sent[0]["Bcc"] == "a@b.ro"


def test_downsample():
    from datetime import UTC, datetime, timedelta

    t0 = datetime.now(UTC)
    rows = [
        Telemetry(ts=t0 + timedelta(seconds=i), temperature=float(i), humidity=None)
        for i in range(1000)
    ]
    out = downsample(rows, 100)
    assert len(out) == 100
    assert out[0].temperature == 4.5 and out[0].humidity is None
