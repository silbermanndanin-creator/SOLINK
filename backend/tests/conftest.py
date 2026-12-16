import os
from pathlib import Path
import tempfile
import uuid

# Tests DROP and recreate the public schema, so they only ever use SV_TEST_DATABASE_URL (never SV_DATABASE_URL)
# and refuse any database whose name does not end in "_test".
_test_url = os.environ.get("SV_TEST_DATABASE_URL",
                           "postgresql+psycopg://storevision:storevision@localhost:5432/storevision_test")
if not _test_url.rsplit("/", 1)[-1].split("?")[0].endswith("_test"):
    raise SystemExit(f"refusing to run tests against non-test database: {_test_url.rsplit('@', 1)[-1]}")
os.environ["SV_DATABASE_URL"] = _test_url
os.environ["SV_DATA_DIR"] = tempfile.mkdtemp(prefix="sv-test-")
os.environ["SV_TASKS_EAGER"] = "true"
os.environ["SV_SECRET_KEY"] = "test-secret-key-0123456789"
os.environ["SV_LOGIN_RATE_LIMIT_PER_MINUTE"] = "1000"
os.environ["SV_API_RATE_LIMIT_PER_MINUTE"] = "100000"

# ---- video relay for media tests: a real MediaMTX binary (SV_TEST_MEDIAMTX_BIN or `mediamtx` on PATH) + FFmpeg
import shutil as _shutil  # noqa: E402
import socket as _socket  # noqa: E402


def _free_port() -> int:
    with _socket.socket() as so:
        so.bind(("127.0.0.1", 0))
        return so.getsockname()[1]


MEDIAMTX_BIN = os.environ.get("SV_TEST_MEDIAMTX_BIN") or _shutil.which("mediamtx")
RELAY = None
if MEDIAMTX_BIN and _shutil.which("ffmpeg"):
    RELAY = {"api": _free_port(), "hls": _free_port(), "playback": _free_port(), "rtsp": _free_port(),
             "password": "relay-test-password-0123", "recordings": tempfile.mkdtemp(prefix="sv-rec-")}
    os.environ.update({
        "SV_MEDIA_RELAY_API_URL": f"http://127.0.0.1:{RELAY['api']}",
        "SV_MEDIA_RELAY_HLS_URL": f"http://127.0.0.1:{RELAY['hls']}",
        "SV_MEDIA_RELAY_PLAYBACK_URL": f"http://127.0.0.1:{RELAY['playback']}",
        "SV_MEDIA_RELAY_PASSWORD": RELAY["password"], "SV_RECORDINGS_DIR": RELAY["recordings"],
        "SV_MEDIA_PULL_SCRIPT": str(Path(__file__).resolve().parents[2] / "deploy" / "mediamtx" / "sv-pull.sh"),
        # camera pull backoff shortened for tests (production: 30 s / 5 min / 1 h, 12 s to prove a login)
        "SV_PULL_FAIL_DELAYS": "3 6 10", "SV_PULL_OK_SECONDS": "3",
        "SV_RECORD_SEGMENT_SECONDS": "4", "SV_CAMERA_OFFLINE_AFTER_SECONDS": "12"})

import pytest  # noqa: E402
from alembic import command  # noqa: E402
from alembic.config import Config  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402
from sqlalchemy import text  # noqa: E402

from app.core.db import SessionLocal, get_engine  # noqa: E402

BACKEND = os.path.dirname(os.path.dirname(__file__))
PASSWORD = "Test-Password-123!"


@pytest.fixture(scope="session", autouse=True)
def migrated():
    eng = get_engine()
    with eng.begin() as c:
        c.execute(text("DROP SCHEMA public CASCADE; CREATE SCHEMA public;"))
    cfg = Config(os.path.join(BACKEND, "alembic.ini"))
    cfg.set_main_option("script_location", os.path.join(BACKEND, "alembic"))
    command.upgrade(cfg, "head")
    with SessionLocal() as db:
        from app.seed.bootstrap import ensure_reference_data
        ensure_reference_data(db)
        db.commit()
    yield


@pytest.fixture
def db():
    s = SessionLocal()
    yield s
    s.close()


@pytest.fixture(scope="session")
def client():
    from app.main import app
    return TestClient(app)


def login(client, email, password=PASSWORD):
    r = client.post("/api/auth/login", json={"email": email, "password": password, "issue_bearer": True})
    assert r.status_code == 200, r.text
    client.cookies.clear()
    return {"Authorization": f"Bearer {r.json()['token']}"}


class World:
    """A fresh organisation with one location, registers, cameras and users."""

    def __init__(self, db, client):
        from app.models import Camera, Register, RegisterCameraMapping, Role, User, UserLocationAccess
        from app.seed.bootstrap import add_location, create_organisation
        from app.core.security import hash_password
        suffix = uuid.uuid4().hex[:8]
        self.org, owner = create_organisation(db, name=f"Org {suffix}", slug=f"org-{suffix}",
                                              admin_email=f"owner-{suffix}@example.com", admin_password=PASSWORD,
                                              admin_name="Owner")
        hours = {d: [["10:00", "21:00"]] for d in ("mon", "tue", "wed", "thu", "fri", "sat", "sun")}
        self.loc = add_location(db, self.org, "S1", "Store One", trading_hours=hours)
        self.loc2 = add_location(db, self.org, "S2", "Store Two", trading_hours=hours)
        self.reg = Register(organisation_id=self.org.id, location_id=self.loc.id, code="R1", name="Register 1")
        db.add(self.reg)
        db.flush()
        self.cam = Camera(organisation_id=self.org.id, location_id=self.loc.id, name="Counter Cam", status="online")
        self.cam2 = Camera(organisation_id=self.org.id, location_id=self.loc.id, name="Entrance Cam", status="online")
        db.add_all([self.cam, self.cam2])
        db.flush()
        db.add(RegisterCameraMapping(register_id=self.reg.id, camera_id=self.cam.id, is_primary=True))
        db.add(RegisterCameraMapping(register_id=self.reg.id, camera_id=self.cam2.id, is_primary=False, priority=1,
                                     camera_offset_seconds=1.5))
        roles = {r.name: r for r in db.query(Role)}
        self.mgr_email = f"mgr-{suffix}@example.com"
        mgr = User(organisation_id=self.org.id, email=self.mgr_email, full_name="Mgr", role_id=roles["store_manager"].id,
                   password_hash=hash_password(PASSWORD), all_locations=False)
        db.add(mgr)
        db.flush()
        db.add(UserLocationAccess(user_id=mgr.id, location_id=self.loc2.id))  # manager of Store Two only
        db.commit()
        self.owner_email = owner.email
        self.client = client
        self.h = login(client, self.owner_email)

    def csv_integration(self, export_mode="event_stream", caps=None, mapping=None):
        from tests.helpers import EVENT_MAPPING, FULL_CAPS
        r = self.client.post("/api/integrations", headers=self.h, json={
            "name": "CSV", "kind": "csv", "location_id": self.loc.id, "export_mode": export_mode,
            "capabilities": FULL_CAPS if caps is None else caps,
            "config": {}})
        assert r.status_code == 201, r.text
        self.integration_id = r.json()["id"]
        self.mapping = mapping or EVENT_MAPPING
        return self.integration_id

    def import_csv(self, content: str, mapping=None):
        r = self.client.post(f"/api/integrations/{self.integration_id}/uploads", headers=self.h,
                             files={"file": ("pos.csv", content.encode(), "text/csv")})
        assert r.status_code == 201, r.text
        job_id = r.json()["job"]["id"]
        r = self.client.post(f"/api/imports/{job_id}/run", headers=self.h, json={"mapping": mapping or self.mapping})
        assert r.status_code == 200, r.text
        return r.json()


@pytest.fixture
def world(db, client):
    from app.core.ratelimit import limiter
    limiter.reset()
    return World(db, client)
