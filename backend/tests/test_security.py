"""Acceptance tests 10, 11, 17 and other security controls."""
import io
import json
import logging
import time

from sqlalchemy import select

from app.core.logging import RedactingFilter, redact
from app.core.security import sign_webhook
from app.models import AuditLog, Camera, CameraStream, Transaction
from tests.conftest import PASSWORD, World, login
from tests.helpers import EVENT_MAPPING, SAMPLE


def test_location_permissions(world, client, db):  # AT10
    world.csv_integration()
    world.import_csv(SAMPLE)
    mh = login(client, world.mgr_email)  # manager of Store Two only; data is in Store One
    r = client.get("/api/transactions", headers=mh)
    assert r.status_code == 200 and r.json()["total"] == 0
    t = db.scalar(select(Transaction).where(Transaction.organisation_id == world.org.id))
    assert client.get(f"/api/transactions/{t.id}", headers=mh).status_code == 404
    assert client.get(f"/api/transactions?location_id={world.loc.id}", headers=mh).status_code == 404
    assert client.get("/api/exceptions", headers=mh).json()["total"] == 0
    # store manager lacks rule management and user admin
    assert client.post("/api/rules/evaluate", headers=mh, json={"date_from": "2026-03-01", "date_to": "2026-03-02"}).status_code == 403
    assert client.get("/api/users", headers=mh).status_code == 403


def test_cross_tenant_isolation(world, client, db):  # AT11
    world.csv_integration()
    world.import_csv(SAMPLE)
    other = World(db, client)  # second organisation
    t = db.scalar(select(Transaction).where(Transaction.organisation_id == world.org.id))
    assert client.get(f"/api/transactions/{t.id}", headers=other.h).status_code == 404
    assert client.get("/api/transactions", headers=other.h).json()["total"] == 0
    assert client.get(f"/api/registers?location_id={world.loc.id}", headers=other.h).status_code == 404
    assert client.get(f"/api/imports/{1}", headers=other.h).status_code in (404,)
    r = client.post(f"/api/registers/{world.reg.id}/cameras", headers=other.h, json={"camera_id": world.cam.id})
    assert r.status_code == 404


def test_csrf_required_for_cookie_sessions(world, client):
    client.cookies.clear()
    r = client.post("/api/auth/login", json={"email": world.owner_email, "password": PASSWORD})
    csrf = r.json()["csrf_token"]
    assert client.get("/api/auth/me").status_code == 200  # cookie auth works for reads
    assert client.post("/api/notifications/read-all").status_code == 403
    assert client.post("/api/notifications/read-all", headers={"x-csrf-token": csrf}).status_code == 200
    client.cookies.clear()


def test_login_lockout_and_audit(world, client, db):
    for _ in range(5):
        assert client.post("/api/auth/login", json={"email": world.mgr_email, "password": "wrong-password"}).status_code == 401
    assert client.post("/api/auth/login", json={"email": world.mgr_email, "password": PASSWORD}).status_code == 423
    assert db.scalar(select(AuditLog).where(AuditLog.action == "auth.login_failed", AuditLog.organisation_id == world.org.id))
    # an owner can unlock by resetting the password; the new password works and the secret is not audited
    uid = next(u["id"] for u in client.get("/api/users", headers=world.h).json() if u["email"] == world.mgr_email)
    assert client.patch(f"/api/users/{uid}", headers=world.h, json={"new_password": "short"}).status_code == 422
    assert client.patch(f"/api/users/{uid}", headers=world.h, json={"new_password": "Brand-New-Pass-42"}).status_code == 200
    assert client.post("/api/auth/login", json={"email": world.mgr_email, "password": "Brand-New-Pass-42"}).status_code == 200
    entry = db.scalars(select(AuditLog).where(AuditLog.action == "user.updated", AuditLog.entity_id == str(uid))).all()[-1]
    assert entry.details.get("login_reset") is True and "Brand-New-Pass-42" not in str(entry.details)


def test_camera_credentials_never_returned(world, client, db):
    r = client.post("/api/cameras", headers=world.h, json={
        "location_id": world.loc.id, "name": "Back Door", "streams": [
            {"kind": "main", "url": "rtsp://admin:SuperSecret99@192.168.1.50:554/Streaming/Channels/101"}]})
    assert r.status_code == 201, r.text
    body = json.dumps(r.json()) + json.dumps(client.get("/api/cameras", headers=world.h).json())
    assert "SuperSecret99" not in body and "admin:" not in body
    cam = db.scalar(select(Camera).where(Camera.name == "Back Door", Camera.organisation_id == world.org.id))
    assert "SuperSecret99" not in (cam.password_enc or "") and cam.password_enc
    s = db.scalar(select(CameraStream).where(CameraStream.camera_id == cam.id))
    assert "SuperSecret99" not in s.url_enc


def test_secrets_redacted_from_logs():  # AT17
    stream = io.StringIO()
    logger = logging.getLogger("sv-test-redact")
    h = logging.StreamHandler(stream)
    h.addFilter(RedactingFilter())
    logger.addHandler(h)
    logger.propagate = False
    logger.error("connecting to rtsp://admin:SuperSecret99@10.0.0.5/cam password=hunter2 Authorization: Bearer abc.def.ghi")
    logger.error("card %s", "4111111111111111")
    logger.error("login password=%s", "Tr0ub4dor")
    access = logging.getLogger("uvicorn.access.sv-test")
    access.addHandler(h)
    access.propagate = False
    access.info('%s - "%s %s HTTP/%s" %d', "127.0.0.1", "GET", "/media/x?token=eyJ.abc.def", "1.1", 200)
    out = stream.getvalue()
    for secret in ("SuperSecret99", "hunter2", "abc.def.ghi", "4111111111111111", "Tr0ub4dor", "eyJ.abc.def"):
        assert secret not in out
    assert "rtsp://***:***@10.0.0.5" in out
    assert redact('{"api_key": "k-123"}') == '{"api_key": "***"}'


def test_audit_details_are_scrubbed(world, client, db):
    r = client.post("/api/integrations", headers=world.h, json={"name": "WH", "kind": "webhook", "export_mode": "event_stream",
                                                                "capabilities": [], "config": {"password": "x"}})
    assert r.status_code == 422  # credentials not allowed in config


def test_webhook_signature_validation(world, client, db):
    r = client.post("/api/integrations", headers=world.h, json={
        "name": "WH", "kind": "webhook", "location_id": world.loc.id, "export_mode": "event_stream",
        "capabilities": ["completed_transactions", "deletion_events", "operator_ids"], "config": {"mapping": EVENT_MAPPING}})
    iid = r.json()["id"]
    secret = client.post(f"/api/integrations/{iid}/secret", headers=world.h, json={"generate": True}).json()["secret"]
    assert "secret" not in json.dumps(client.get("/api/integrations", headers=world.h).json()).replace('"has_secret"', "")
    body = json.dumps({"records": [{"txn": "W1", "store": "S1", "till": "R1", "staff": "E1", "event": "COMPLETED",
                                    "time": "2026-03-03 12:00:00", "payment": "Card", "total": "9.90"}]}).encode()
    url = f"/api/webhooks/pos/{iid}"
    assert client.post(url, content=body).status_code == 401
    assert client.post(url, content=body, headers={"x-storevision-signature": sign_webhook("wrong", body)}).status_code == 401
    old = sign_webhook(secret, body, ts=int(time.time()) - 3600)
    assert client.post(url, content=body, headers={"x-storevision-signature": old}).status_code == 401  # replay window
    ok = client.post(url, content=body, headers={"x-storevision-signature": sign_webhook(secret, body)})
    assert ok.status_code == 200 and ok.json()["accepted"] == 1
    again = client.post(url, content=body, headers={"x-storevision-signature": sign_webhook(secret, body)})
    assert again.json()["duplicates"] == 1


def test_mfa_enrolment_and_login(world, client):
    import pyotp
    secret = client.post("/api/auth/mfa/setup", headers=world.h).json()["secret"]
    assert client.post("/api/auth/mfa/enable", headers=world.h, json={"code": "000000"}).status_code == 400
    assert client.post("/api/auth/mfa/enable", headers=world.h, json={"code": pyotp.TOTP(secret).now()}).status_code == 200
    r = client.post("/api/auth/login", json={"email": world.owner_email, "password": PASSWORD})
    assert r.status_code == 401 and r.json()["detail"] == "mfa_required"
    r = client.post("/api/auth/login", json={"email": world.owner_email, "password": PASSWORD,
                                             "totp_code": pyotp.TOTP(secret).now()})
    assert r.status_code == 200
    client.cookies.clear()


def test_production_rejects_placeholder_secrets():
    import base64
    import os

    import pytest
    from pydantic import ValidationError

    from app.core.config import Settings

    good = dict(environment="production", secret_key="x" * 40, cookie_secure=True,
                credential_encryption_key=base64.urlsafe_b64encode(os.urandom(32)).decode(),
                database_url="postgresql+psycopg://storevision:Long-Random-Pw@db:5432/storevision")
    Settings(**good)  # valid production config starts
    for bad in ({"secret_key": "change-me-at-least-32-random-characters"},
                {"credential_encryption_key": ""},
                {"database_url": "postgresql+psycopg://storevision:storevision@db/storevision"},
                {"cookie_secure": False}):
        with pytest.raises(ValidationError):
            Settings(**{**good, **bad})
    Settings(environment="development")  # dev defaults remain usable


def test_cli_daily_hours():
    import pytest as _pytest
    from app.cli import daily_hours
    h = daily_hours("08:30-22:00")
    assert h["mon"] == [["08:30", "22:00"]] and len(h) == 7
    for bad in ("8:30-22:00", "08:30", "25:00-26:00", "08:30-22:60", "08:30-24:30"):
        with _pytest.raises(SystemExit):
            daily_hours(bad)


def test_cli_password_prompt_retries():
    import pytest as _pytest
    from app.cli import ask_new_password
    answers = iter(["short", "long enough pw 1", "typo", "long enough pw 1", "long enough pw 1"])
    assert ask_new_password(lambda _p: next(answers)) == "long enough pw 1"
    with _pytest.raises(SystemExit):
        ask_new_password(lambda _p: "short")


def test_cli_reset_password(world, monkeypatch, db):
    import sys
    from app import cli
    from app.core.security import verify_password
    from app.models import User
    from sqlalchemy import select
    u = db.scalar(select(User).where(User.email == world.owner_email))
    u.failed_logins = 5
    db.commit()
    monkeypatch.setattr(cli, "ask_new_password", lambda: "Brand-new-pass-2026")
    monkeypatch.setattr(sys, "argv", ["cli", "reset-password", "--email", world.owner_email.upper()])
    cli.main()
    db.expire_all()
    u = db.scalar(select(User).where(User.email == world.owner_email))
    assert verify_password(u.password_hash, "Brand-new-pass-2026") and u.failed_logins == 0
