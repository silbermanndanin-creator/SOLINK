"""Phase 3: investigations (AT8), evidence packages, chain of custody, retention holds, share links, redaction."""
import hashlib
import io
import json
import subprocess
import uuid
import zipfile
from datetime import timedelta
from pathlib import Path

import pytest
from sqlalchemy import select, text

from app.core.config import get_settings
from app.models import (AuditLog, ExceptionEvent, Investigation, InvestigationNote, Notification, SavedClip, Transaction,
                        TransactionEvent, VideoSegment)
from tests.conftest import PASSWORD, login
from tests.helpers import SAMPLE

needs_ffmpeg = pytest.mark.skipif(subprocess.run(["which", "ffmpeg"], capture_output=True).returncode != 0,
                                  reason="needs ffmpeg")


def _user(db, world, role: str, locations: list[int] | None, name: str) -> str:
    from app.core.security import hash_password
    from app.models import Role, User, UserLocationAccess
    email = f"{name.lower().replace(' ', '.')}-{uuid.uuid4().hex[:6]}@example.com"
    role_id = db.scalar(select(Role.id).where(Role.name == role))
    u = User(organisation_id=world.org.id, email=email, full_name=name, role_id=role_id,
             password_hash=hash_password(PASSWORD), all_locations=locations is None)
    db.add(u)
    db.flush()
    for loc in locations or []:
        db.add(UserLocationAccess(user_id=u.id, location_id=loc))
    db.commit()
    return email


def _make_clip(db, world, exc: ExceptionEvent | None = None, *, seconds: int = 3) -> SavedClip:
    """A real MP4 (H.264 + AAC) registered as a saved clip around the exception's time."""
    out_dir = get_settings().data_dir / "clips" / str(world.org.id)
    out_dir.mkdir(parents=True, exist_ok=True)
    path = out_dir / f"test-{uuid.uuid4().hex[:8]}.mp4"
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", f"testsrc2=size=320x180:rate=10:duration={seconds}",
                    "-f", "lavfi", "-i", f"sine=frequency=440:duration={seconds}", "-c:v", "libx264", "-preset", "ultrafast",
                    "-pix_fmt", "yuv420p", "-c:a", "aac", "-shortest", str(path)], check=True)
    at = exc.occurred_at if exc else db.scalar(select(TransactionEvent.source_event_time).limit(1))
    c = SavedClip(organisation_id=world.org.id, camera_id=world.cam.id, start_at=at - timedelta(seconds=1),
                  end_at=at + timedelta(seconds=seconds - 1), file_path=str(path), status="ready",
                  sha256=hashlib.sha256(path.read_bytes()).hexdigest(), size_bytes=path.stat().st_size,
                  duration_seconds=float(seconds), title="Counter clip",
                  exception_event_id=exc.id if exc else None, retain_until=None)
    db.add(c)
    db.commit()
    return c


def _setup(world, db):
    world.csv_integration()
    world.import_csv(SAMPLE)
    exc = db.scalar(select(ExceptionEvent).where(ExceptionEvent.organisation_id == world.org.id,
                                                 ExceptionEvent.rule_code == "A_DELETED_CASH_ORDER"))
    other_tx = db.scalar(select(Transaction).where(Transaction.organisation_id == world.org.id,
                                                   Transaction.id != exc.transaction_id).limit(1))
    return exc, other_tx


def _case(client, world, h=None, **kw):
    body = {"location_id": world.loc.id, "title": "Deleted cash order review", "priority": "high", **kw}
    r = client.post("/api/investigations", headers=h or world.h, json=body)
    assert r.status_code == 201, r.text
    return r.json()


@needs_ffmpeg
def test_create_investigation_and_attach_evidence(world, client, db):  # AT8
    exc, other_tx = _setup(world, db)
    clip = _make_clip(db, world, exc)
    lp = _user(db, world, "lp_manager", [world.loc.id], "Lee Reviewer")
    lp_id = db.scalar(text("select id from users where email=:e"), {"e": lp})
    inv = _case(client, world, assigned_to=lp_id, evidence=[{"type": "exception", "id": exc.id, "notes": "from queue"}])
    assert inv["reference"].startswith("INV-") and inv["status"] == "open" and inv["assigned_to_name"] == "Lee Reviewer"
    # linking moves the unreviewed exception to under_investigation through a normal (append-only) review
    db.expire_all()
    assert db.get(ExceptionEvent, exc.id).status == "under_investigation"
    # the assignee is notified
    assert db.scalar(select(Notification).where(Notification.user_id == lp_id, Notification.kind == "investigation"))
    r = client.post(f"/api/investigations/{inv['id']}/evidence", headers=world.h,
                    json=[{"type": "transaction", "id": other_tx.id}, {"type": "clip", "id": clip.id}])
    assert r.status_code == 201, r.text
    # duplicates are refused
    assert client.post(f"/api/investigations/{inv['id']}/evidence", headers=world.h,
                       json={"type": "clip", "id": clip.id}).status_code == 409
    r = client.post(f"/api/investigations/{inv['id']}/notes", headers=world.h, json={"body": "Footage requested from store."})
    assert r.status_code == 201
    d = client.get(f"/api/investigations/{inv['id']}", headers=world.h).json()
    assert sorted(e["type"] for e in d["evidence"]) == ["clip", "exception", "transaction"]
    clip_ev = next(e for e in d["evidence"] if e["type"] == "clip")
    assert clip_ev["target"]["sha256"] == clip.sha256
    assert [n["body"] for n in d["notes"]] == ["Footage requested from store."]
    actions = [h["action"] for h in d["history"]]
    assert actions.count("investigation.evidence_added") == 3 and "investigation.created" in actions
    # list and filter by linked transaction
    lst = client.get(f"/api/investigations?transaction_id={other_tx.id}", headers=world.h).json()
    assert [i["id"] for i in lst["items"]] == [inv["id"]] and lst["items"][0]["counts"]["clip"] == 1
    # removal is recorded, not deleted, and needs a reason
    tx_ev = next(e for e in d["evidence"] if e["type"] == "transaction")
    assert client.post(f"/api/investigations/{inv['id']}/evidence/{tx_ev['id']}/remove", headers=world.h,
                       json={"reason": "no"}).status_code == 422
    assert client.post(f"/api/investigations/{inv['id']}/evidence/{tx_ev['id']}/remove", headers=world.h,
                       json={"reason": "Linked to the wrong order"}).status_code == 200
    d = client.get(f"/api/investigations/{inv['id']}", headers=world.h).json()
    removed = next(e for e in d["evidence"] if e["id"] == tx_ev["id"])
    assert removed["removed_at"] and removed["removal_reason"] == "Linked to the wrong order"


def test_evidence_must_match_case_location_and_scope(world, client, db):
    exc, _ = _setup(world, db)
    inv = _case(client, world)
    # Store Two manager cannot see a Store One case (404, not 403) nor link to it
    mh = login(client, world.mgr_email)
    assert client.get(f"/api/investigations/{inv['id']}", headers=mh).status_code == 404
    assert inv["id"] not in [i["id"] for i in client.get("/api/investigations", headers=mh).json()["items"]]
    assert client.post(f"/api/investigations/{inv['id']}/notes", headers=mh, json={"body": "x"}).status_code == 404
    # a Store Two case cannot take Store One evidence
    other = _case(client, world, location_id=world.loc2.id)
    assert client.post(f"/api/investigations/{other['id']}/evidence", headers=world.h,
                       json={"type": "exception", "id": exc.id}).status_code == 422
    # assignee must have access to the case location
    mgr_id = db.scalar(text("select id from users where email=:e"), {"e": world.mgr_email})
    assert client.patch(f"/api/investigations/{inv['id']}", headers=world.h, json={"assigned_to": mgr_id}).status_code == 422
    # another organisation's case is invisible
    from tests.conftest import World
    w2 = World(db, client)
    assert client.get(f"/api/investigations/{inv['id']}", headers=w2.h).status_code == 404


def test_notes_are_append_only(world, client, db):
    inv = _case(client, world)
    client.post(f"/api/investigations/{inv['id']}/notes", headers=world.h, json={"body": "first"})
    note = db.scalar(select(InvestigationNote).where(InvestigationNote.investigation_id == inv["id"]))
    with pytest.raises(Exception, match="append-only"):
        db.execute(text("update investigation_notes set body='changed' where id=:i"), {"i": note.id})
    db.rollback()


def test_findings_need_authority_summary_and_reopen_reason(world, client, db):
    exc, _ = _setup(world, db)
    sm = _user(db, world, "store_manager", [world.loc.id], "Sam Manager")
    sh = login(client, sm)
    inv = _case(client, world, h=sh, evidence=[{"type": "exception", "id": exc.id}])
    url = f"/api/investigations/{inv['id']}/status"
    assert client.post(url, headers=sh, json={"status": "resolved", "finding": "legitimate"}).status_code == 422
    # adverse finding needs exceptions.finalize (store managers do not have it)
    r = client.post(url, headers=sh, json={"status": "resolved", "finding": "substantiated_policy_breach",
                                           "finding_summary": "Order deleted after cash was taken."})
    assert r.status_code == 403
    # a loss can only accompany an adverse finding
    assert client.post(url, headers=world.h, json={"status": "resolved", "finding": "legitimate", "finding_summary":
                                                   "Customer changed their mind.", "substantiated_loss": "10.00"}).status_code == 422
    r = client.post(url, headers=world.h, json={"status": "resolved", "finding": "substantiated_policy_breach",
                                                "finding_summary": "Order deleted after cash was taken; confirmed on video.",
                                                "substantiated_loss": "24.50"})
    assert r.status_code == 200, r.text
    assert r.json()["substantiated_loss_cents"] == 2450 and r.json()["resolved_by_name"] == "Owner"
    assert client.post(url, headers=world.h, json={"status": "closed"}).status_code == 200
    assert client.post(f"/api/investigations/{inv['id']}/notes", headers=world.h, json={"body": "late"}).status_code == 409
    assert client.post(url, headers=world.h, json={"status": "open"}).status_code == 409  # closed -> in_review only
    assert client.post(url, headers=world.h, json={"status": "in_review"}).status_code == 422  # needs a reason
    assert client.post(url, headers=world.h, json={"status": "in_review", "note": "New footage provided by the store."}).status_code == 200
    # the linked exception keeps its own review state: case findings do not overwrite exception reviews
    db.expire_all()
    assert db.get(ExceptionEvent, exc.id).status == "under_investigation"


@needs_ffmpeg
def test_retention_holds_follow_open_cases(world, client, db):
    from app.services.retention import enforce_org
    exc, _ = _setup(world, db)
    ev = db.get(TransactionEvent, exc.transaction_event_id)
    old = ev.source_event_time
    seg = VideoSegment(organisation_id=world.org.id, camera_id=world.cam.id, start_at=old - timedelta(minutes=2),
                       end_at=old + timedelta(minutes=3), file_path=str(get_settings().data_dir / "seg-held.mp4"), complete=True)
    unrelated = VideoSegment(organisation_id=world.org.id, camera_id=world.cam.id, start_at=old - timedelta(hours=5),
                             end_at=old - timedelta(hours=4, minutes=55), file_path=str(get_settings().data_dir / "seg-free.mp4"),
                             complete=True)
    db.add_all([seg, unrelated])
    db.commit()
    clip = _make_clip(db, world, exc)
    clip.retain_until = old  # already past its normal retention
    db.commit()
    inv = _case(client, world, evidence=[{"type": "exception", "id": exc.id}, {"type": "clip", "id": clip.id}])
    db.expire_all()
    assert db.get(VideoSegment, seg.id).retention_hold is True
    assert db.get(VideoSegment, unrelated.id).retention_hold is False
    assert db.get(SavedClip, clip.id).retention_hold is True
    enforce_org(db, world.org.id)  # the footage is old enough to be purged but is held
    db.expire_all()
    assert db.get(VideoSegment, seg.id) is not None and db.get(SavedClip, clip.id).status == "ready"
    assert db.get(VideoSegment, unrelated.id) is None
    url = f"/api/investigations/{inv['id']}/status"
    client.post(url, headers=world.h, json={"status": "resolved", "finding": "insufficient_evidence",
                                            "finding_summary": "Camera angle does not show the drawer."})
    db.expire_all()
    assert db.get(SavedClip, clip.id).retention_hold is True  # still held while resolved
    r = client.post(url, headers=world.h, json={"status": "closed"})
    assert r.status_code == 200, r.text
    assert r.json()["holds"]["released_clips"] >= 1, r.json()["holds"]
    db.expire_all()
    assert db.get(SavedClip, clip.id).retention_hold is False and db.get(VideoSegment, seg.id).retention_hold is False


def _zip(content: bytes) -> zipfile.ZipFile:
    return zipfile.ZipFile(io.BytesIO(content))


@needs_ffmpeg
def test_evidence_package_contents_and_hashes(world, client, db):  # AT9 (evidence manifest)
    exc, _ = _setup(world, db)
    clip = _make_clip(db, world, exc)
    inv = _case(client, world, evidence=[{"type": "exception", "id": exc.id}, {"type": "clip", "id": clip.id}])
    client.post(f"/api/investigations/{inv['id']}/notes", headers=world.h, json={"body": "Reviewed with the store manager."})
    r = client.post(f"/api/investigations/{inv['id']}/exports", headers=world.h, json={"purpose": "Internal review"})
    assert r.status_code == 201, r.text
    exp = r.json()
    dl = client.get(exp["download_url"], headers=world.h)
    assert dl.status_code == 200 and hashlib.sha256(dl.content).hexdigest() == exp["sha256"] == dl.headers["x-content-sha256"]
    z = _zip(dl.content)
    names = set(z.namelist())
    assert {"case.json", "manifest.json", "README.txt", "pos/transactions.json", "pos/transaction_events.csv",
            "exceptions.json", "cameras.json", "notes.json", "chain_of_custody.json",
            f"video/original/clip-{clip.id}.mp4"} <= names
    man = json.loads(z.read("manifest.json"))
    assert man["case_reference"] == inv["reference"] and hashlib.sha256(z.read("manifest.json")).hexdigest() == exp["manifest_sha256"]
    assert man["options"]["purpose"] == "Internal review"
    for f in man["files"]:  # every listed file matches its hash
        assert hashlib.sha256(z.read(f["path"])).hexdigest() == f["sha256"], f["path"]
    # the original clip is byte-identical to the stored clip
    assert hashlib.sha256(z.read(f"video/original/clip-{clip.id}.mp4")).hexdigest() == clip.sha256
    txs = json.loads(z.read("pos/transactions.json"))
    assert txs[0]["external_id"] and txs[0]["events"][0]["source_time_raw"] and txs[0]["currency"] == "AUD"
    excs = json.loads(z.read("exceptions.json"))
    assert excs[0]["flagged_amount_note"] == "Flagged value, not a loss."
    assert "not a finding of wrongdoing" in man["notice"]
    custody = json.loads(z.read("chain_of_custody.json"))
    assert {"investigation.created", "investigation.evidence_added", "investigation.note_added"} <= {c["action"] for c in custody}
    cams = json.loads(z.read("cameras.json"))
    assert cams[0]["name"] == "Counter Cam" and not any("url" in k or "password" in k for k in cams[0])
    assert db.scalar(select(AuditLog).where(AuditLog.action == "evidence.downloaded"))
    # without notes
    exp2 = client.post(f"/api/investigations/{inv['id']}/exports", headers=world.h,
                       json={"purpose": "Insurer", "include_notes": False}).json()
    assert "notes.json" not in _zip(client.get(exp2["download_url"], headers=world.h).content).namelist()
    # a store manager can manage cases but cannot export video evidence
    sm = login(client, _user(db, world, "store_manager", [world.loc.id], "Sam"))
    assert client.post(f"/api/investigations/{inv['id']}/exports", headers=sm, json={"purpose": "x y z"}).status_code == 403
    # tampering with a stored clip is detected and the export is refused
    Path(clip.file_path).write_bytes(Path(clip.file_path).read_bytes() + b"x")
    r = client.post(f"/api/investigations/{inv['id']}/exports", headers=world.h, json={"purpose": "Internal review"})
    assert r.status_code == 409 and "SHA-256" in r.json()["detail"]
    assert db.scalar(select(AuditLog).where(AuditLog.action == "evidence.integrity_failure"))


@needs_ffmpeg
def test_share_links_expire_limit_and_revoke(world, client, db, caplog):
    exc, _ = _setup(world, db)
    clip = _make_clip(db, world, exc)
    inv = _case(client, world, evidence=[{"type": "clip", "id": clip.id}])
    exp = client.post(f"/api/investigations/{inv['id']}/exports", headers=world.h, json={"purpose": "Police request"}).json()
    base = f"/api/investigations/{inv['id']}/exports/{exp['id']}/links"
    body = {"recipient": "NSW Police - Constable Example", "purpose": "Event 12345 request", "expires_in_hours": 24,
            "max_downloads": 2, "passcode": "correct horse"}
    # unredacted footage must be acknowledged; lifetime is capped
    assert client.post(base, headers=world.h, json=body).status_code == 422
    assert client.post(base, headers=world.h, json={**body, "acknowledge_unredacted": True, "expires_in_hours": 1000}).status_code == 422
    r = client.post(base, headers=world.h, json={**body, "acknowledge_unredacted": True})
    assert r.status_code == 201, r.text
    link = r.json()
    token = link["url"].rsplit("/", 1)[-1]
    from app.models import EvidenceShareLink
    assert db.scalar(select(EvidenceShareLink.token_hash).where(EvidenceShareLink.id == link["id"])) != token
    anon = {}  # no session cookie or bearer token
    info = client.get(f"/api/share/evidence/{token}", headers=anon)
    assert info.status_code == 200 and info.json()["requires_passcode"] and info.json()["case_reference"] == inv["reference"]
    assert client.post(f"/api/share/evidence/{token}/download", headers=anon, json={"passcode": "wrong one"}).status_code == 403
    caplog.clear()
    dl = client.post(f"/api/share/evidence/{token}/download", headers=anon, json={"passcode": "correct horse"})
    assert dl.status_code == 200 and hashlib.sha256(dl.content).hexdigest() == exp["sha256"]
    assert token not in caplog.text
    client.post(f"/api/share/evidence/{token}/download", headers=anon, json={"passcode": "correct horse"})
    # download limit reached
    assert client.get(f"/api/share/evidence/{token}", headers=anon).status_code == 404
    acts = [a.action for a in db.scalars(select(AuditLog).where(AuditLog.entity_type == "evidence_export",
                                                                 AuditLog.entity_id == str(exp["id"])))]
    assert acts.count("evidence.link_downloaded") == 2 and "evidence.link_passcode_failed" in acts and "evidence.link_refused" in acts
    # revocation and expiry
    l2 = client.post(base, headers=world.h, json={**body, "passcode": None, "acknowledge_unredacted": True}).json()
    t2 = l2["url"].rsplit("/", 1)[-1]
    assert client.post(f"/api/share/evidence/{t2}/download", headers=anon, json={}).status_code == 200
    assert client.post(f"/api/evidence-links/{l2['id']}/revoke", headers=world.h).json()["state"] == "revoked"
    assert client.post(f"/api/share/evidence/{t2}/download", headers=anon, json={}).status_code == 404
    l3 = client.post(base, headers=world.h, json={**body, "acknowledge_unredacted": True}).json()
    db.execute(text("update evidence_share_links set expires_at = now() - interval '1 minute' where id=:i"), {"i": l3["id"]})
    db.commit()
    assert client.get(f"/api/share/evidence/{l3['url'].rsplit('/', 1)[-1]}", headers=anon).status_code == 404
    # repeated wrong passcodes revoke the link
    l4 = client.post(base, headers=world.h, json={**body, "max_downloads": 20, "acknowledge_unredacted": True}).json()
    t4 = l4["url"].rsplit("/", 1)[-1]
    for _ in range(5):
        client.post(f"/api/share/evidence/{t4}/download", headers=anon, json={"passcode": "guess-guess"})
    assert client.post(f"/api/share/evidence/{t4}/download", headers=anon, json={"passcode": "correct horse"}).status_code == 404
    # links are listed on the case without their tokens
    d = client.get(f"/api/investigations/{inv['id']}", headers=world.h).json()
    states = {l["id"]: l["state"] for l in d["exports"][0]["links"]}
    assert states[link["id"]] == "used_up" and states[l2["id"]] == "revoked" and states[l3["id"]] == "expired"
    assert token not in json.dumps(d)


@needs_ffmpeg
def test_redacted_derivative_and_redacted_only_package(world, client, db):
    exc, _ = _setup(world, db)
    clip = _make_clip(db, world, exc)
    inv = _case(client, world, evidence=[{"type": "clip", "id": clip.id}])
    bad = client.post(f"/api/media/clips/{clip.id}/redact", headers=world.h,
                      json={"regions": [{"x": 0.9, "y": 0.1, "w": 0.3, "h": 0.2}], "reason": "Customer face"})
    assert bad.status_code == 422  # outside the frame
    r = client.post(f"/api/media/clips/{clip.id}/redact", headers=world.h, json={
        "regions": [{"x": 0.1, "y": 0.1, "w": 0.3, "h": 0.4}, {"x": 0.6, "y": 0.5, "w": 0.2, "h": 0.2, "start": 0, "end": 1.5}],
        "mode": "blur", "reason": "Customer faces obscured for external sharing", "investigation_id": inv["id"]})
    assert r.status_code == 201, r.text
    red = r.json()
    assert red["is_redacted"] and red["derived_from_clip_id"] == clip.id and red["sha256"] != clip.sha256
    assert red["title"].startswith("REDACTED")
    rc = db.get(SavedClip, red["id"])
    probe = json.loads(subprocess.run(["ffprobe", "-v", "error", "-show_entries", "stream=codec_type", "-of", "json", rc.file_path],
                                      capture_output=True, text=True, check=True).stdout)
    assert [s["codec_type"] for s in probe["streams"]] == ["video"]  # audio removed
    man = json.loads(Path(rc.manifest_path).read_text())
    assert man["derivative"] and "NOT original footage" in man["warning"] and man["derivation"]["original_sha256"] == clip.sha256
    # the original is untouched
    assert hashlib.sha256(Path(clip.file_path).read_bytes()).hexdigest() == clip.sha256
    # a redacted copy of a redacted copy is refused
    assert client.post(f"/api/media/clips/{red['id']}/redact", headers=world.h, json={
        "regions": [{"x": 0.1, "y": 0.1, "w": 0.2, "h": 0.2}], "reason": "again"}).status_code == 422
    # redacted-only package: originals withheld and listed; sharing needs no unredacted acknowledgement
    exp = client.post(f"/api/investigations/{inv['id']}/exports", headers=world.h,
                      json={"purpose": "Insurer", "include_original_clips": False}).json()
    assert exp["contains_original_footage"] is False and exp["contains_redacted_footage"] is True
    assert exp["clips_not_included"][0]["clip_id"] == clip.id
    z = _zip(client.get(exp["download_url"], headers=world.h).content)
    assert f"video/redacted/clip-{red['id']}.mp4" in z.namelist()
    assert not any(n.startswith("video/original/") for n in z.namelist())
    link = client.post(f"/api/investigations/{inv['id']}/exports/{exp['id']}/links", headers=world.h,
                       json={"recipient": "Insurer", "purpose": "Claim 77", "expires_in_hours": 2})
    assert link.status_code == 201, link.text
    # the original is held too while the derivative is case evidence
    db.expire_all()
    assert db.get(SavedClip, clip.id).retention_hold is True


def test_investigation_reference_and_demo_cases_visible(world, client, db):
    inv = _case(client, world)
    row = db.get(Investigation, inv["id"])
    assert inv["reference"] == f"INV-{row.created_at.year}-{row.id:05d}"
    assert client.get("/api/investigations?status=open", headers=world.h).json()["by_status"]["open"] >= 1


def test_comparison_report_scoped_and_case_losses_separate(world, client, db):
    exc, _ = _setup(world, db)
    day = exc.occurred_at.date().isoformat()
    inv = _case(client, world, evidence=[{"type": "exception", "id": exc.id}])
    client.post(f"/api/investigations/{inv['id']}/status", headers=world.h, json={
        "status": "resolved", "finding": "substantiated_policy_breach",
        "finding_summary": "Confirmed on footage and by the operator's statement.", "substantiated_loss": "12.00"})
    r = client.get(f"/api/reports/comparison?date={day}&days=7", headers=world.h)
    assert r.status_code == 200, r.text
    rows = {x["location"]: x for x in r.json()["rows"]}
    assert set(rows) == {"Store One", "Store Two"}
    one = rows["Store One"]
    assert one["exceptions"] >= 1 and one["substantiated_loss_cents"] == 0
    # case losses count in the period the case was resolved (today), separately from exception-level losses
    from app.core.timeutil import utcnow
    today = utcnow().astimezone(__import__("zoneinfo").ZoneInfo("Australia/Sydney")).date().isoformat()
    t = {x["location"]: x for x in client.get(f"/api/reports/comparison?date={today}&days=1", headers=world.h).json()["rows"]}
    assert t["Store One"]["case_substantiated_loss_cents"] == 1200 and t["Store One"]["substantiated_loss_cents"] == 0
    assert "not a loss" in r.json()["labels"]["flagged_value_cents"]
    csv_text = client.get(f"/api/reports/comparison?date={day}&days=7&format=csv", headers=world.h).text
    assert csv_text.splitlines()[0].startswith("location_id,location,")
    # a single-store manager only sees their store
    mh = login(client, world.mgr_email)
    assert [x["location"] for x in client.get(f"/api/reports/comparison?date={day}", headers=mh).json()["rows"]] == ["Store Two"]
    rep = client.get(f"/api/reports/exceptions?location_id={world.loc.id}&date={today}", headers=world.h).json()
    assert rep["investigations"]["resolved"] == 1 and rep["investigations"]["case_substantiated_loss_cents"] == 1200
    txt = client.get(f"/api/reports/exceptions?location_id={world.loc.id}&date={today}&format=text", headers=world.h).text
    assert "resolved investigations" in txt and "SUSPICIOUS ACTIVITY (not losses)" in txt
