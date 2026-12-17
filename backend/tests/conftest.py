import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.iot.simulator import SimulatorTransport
from app.main import create_app


@pytest.fixture
def settings(tmp_path):
    return Settings(
        secret_key="x" * 40,
        database_url=f"sqlite:///{tmp_path}/test.db",
        iot_mode="simulator",
        device_id="dev1",
        secure_cookies=False,
    )


@pytest.fixture
def sim():
    # Huge interval: tests push messages explicitly instead of waiting on the loop.
    return SimulatorTransport("dev1", interval_s=3600, random_alerts=False)


@pytest.fixture
def client(settings, sim):
    app = create_app(settings, transport=sim)
    with TestClient(app) as c:
        yield c


@pytest.fixture
def auth_client(client):
    client.post(
        "/signup",
        data={"email": "a@b.ro", "password": "parola123", "password_repeat": "parola123"},
    )
    r = client.post(
        "/signin", data={"email": "a@b.ro", "password": "parola123"}, follow_redirects=False
    )
    assert r.status_code == 303 and r.headers["location"] == "/"
    return client


def push(client, body, device_id="dev1"):
    """Inject a device message as if it arrived from IoT Hub."""
    ctx = client.app.state.ctx
    client.portal.call(ctx.ingestor.handle, device_id, body)
