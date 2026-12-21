"""Cash drawer check (experimental): a drawer seen open on the POS camera with no sale on that register is flagged."""
import subprocess
from datetime import datetime, timedelta, timezone
from pathlib import Path

import numpy as np
from sqlalchemy import select

from app.models import Camera, CameraZone, ExceptionEvent, ExceptionReview, Register, VideoEvent
from app.rules import engine
from app.rules.engine import evaluate_drawers
from app.services import vision
from tests.helpers import HEADER
from tests.test_analytics import SYD, _enable_direct, _segment

DRAWER = [[0.3125, 0.5556], [0.6875, 0.5556], [0.6875, 0.8333], [0.3125, 0.8333]]  # 200..440 x 200..300 at 640x360


def _scene(path: Path, seconds: int, *, open_: str = "0", light: str = "0") -> Path:
    """A counter with a shut drawer; `open_` (ffmpeg enable expression over t) slides the cash tray out."""
    f = ("drawbox=x=200:y=200:w=240:h=100:color=0x303030:t=fill,"
         f"drawbox=x=205:y=205:w=230:h=90:color=0xb8b8b8:t=fill:enable='{open_}',"
         f"drawbox=x=260:y=205:w=8:h=90:color=0x202020:t=fill:enable='{open_}',"
         f"drawbox=x=330:y=205:w=8:h=90:color=0x202020:t=fill:enable='{open_}',"
         f"eq=brightness=0.08:enable='{light}'")
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
                    f"color=c=0x707070:size=640x360:duration={seconds}:rate=10", "-vf", f,
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-t", str(seconds), str(path)], check=True)
    return path


def test_drawer_watcher():
    w = vision.DrawerWatcher()
    t = 0.0
    for c in [0.0] * 4 + [0.6] + [0.0] * 4 + [0.6] * 10 + [0.1] * 3 + [0.7] * 2 + [0.0] * 6:
        w.update(t, c)
        t += 0.5
    # a single open-looking sample is ignored; a short dip back to shut (1.5 s) does not end the opening
    assert [(o.start, o.end, o.still_open) for o in w.finish(t)] == [(4.5, 11.5, False)]
    w = vision.DrawerWatcher()
    for i in range(6):
        w.update(i * 0.5, 0.5)
    o = w.finish(2.5)
    assert len(o) == 1 and o[0].still_open and o[0].end == 2.5
    w = vision.DrawerWatcher(open_at_start=True)  # still open from the previous recording
    for i in range(10):
        w.update(i * 0.5, 0.6 if i < 4 else 0.0)
    o = w.finish(4.5)
    assert len(o) == 1 and o[0].continues and not o[0].still_open and o[0].end == 1.5


def test_changed_fraction_ignores_lighting():
    import cv2
    frame = np.full((360, 640, 3), 110, np.uint8)
    cv2.rectangle(frame, (200, 200), (440, 300), (48, 48, 48), -1)
    ref, mask = vision.zone_crop(frame, DRAWER)
    brighter = cv2.convertScaleAbs(frame, alpha=1.0, beta=25)
    assert vision.changed_fraction(vision.zone_crop(brighter, DRAWER)[0], ref, mask) < 0.01
    cv2.rectangle(frame, (205, 205), (435, 295), (184, 184, 184), -1)
    assert vision.changed_fraction(vision.zone_crop(frame, DRAWER)[0], ref, mask) > vision.DRAWER_OPEN_FRACTION


def _sales(world, *times: str) -> None:
    # no payment column values, like Lightspeed's usual reports
    rows = [f"S{t.replace(':', '')},S1,R1,E1,COMPLETED,03/12/2026 {t},,10.00,0.91,,,,,," for t in times]
    world.import_csv(HEADER + "\n".join(rows) + "\n")


def test_drawer_open_without_sale_is_flagged(world, client, db, tmp_path, monkeypatch):
    monkeypatch.setattr(engine, "DRAWER_TIMING_MIN_OPENINGS", 1)  # judge without waiting for the drawer's timing
    cam, reg = world.cam, world.reg
    reg.clock_offset_seconds = 7.0  # the till's clock runs 7 s behind the recorder (calibrated)
    db.commit()
    world.csv_integration()
    r = client.post(f"/api/analytics/cameras/{cam.id}/zones", headers=world.h,
                    json={"name": "Drawer POS 1", "zone_type": "cash_drawer", "polygon": DRAWER, "register_id": reg.id})
    assert r.status_code == 201, r.text
    zid = r.json()["id"]
    assert r.json()["config"] == {"register_ids": [reg.id]}  # an older client's single register_id is accepted
    other = client.post(f"/api/analytics/cameras/{cam.id}/zones", headers=world.h,
                        json={"name": "x", "zone_type": "cash_drawer", "polygon": DRAWER, "register_id": 999999})
    assert other.status_code == 422
    t0 = datetime(2026, 12, 3, 12, 0, tzinfo=SYD).astimezone(timezone.utc)
    _segment(db, world, cam, _scene(tmp_path / "shut.mp4", 4), t0 - timedelta(minutes=10), 4)
    r = client.post(f"/api/analytics/zones/{zid}/mark-shut", headers=world.h)
    assert r.status_code == 200, r.text
    assert r.json()["config"]["reference_at"] and "reference" not in r.json()["config"]  # no server path in responses
    _enable_direct(db, cam, detect_people=False)  # drawer checks need no person detector
    # 12:00:10 drawer opens for 8 s (a cash sale at 12:00:12); 12:05:10 it opens again with no sale near it,
    # with the lights changing at 12:05:30 (must not look like an opening)
    _segment(db, world, cam, _scene(tmp_path / "a.mp4", 30, open_="between(t,10,18)"), t0, 30)
    _segment(db, world, cam, _scene(tmp_path / "b.mp4", 40, open_="between(t,10,16)", light="gte(t,30)"),
             t0 + timedelta(minutes=5), 40)
    _sales(world, "12:00:05")  # 12:00:12 on the recorder's clock
    r = vision.run_analysis(db)
    assert r["errors"] == 0, r
    evs = list(db.scalars(select(VideoEvent).where(VideoEvent.zone_id == zid).order_by(VideoEvent.start_at)))
    assert len(evs) == 2, [(e.start_at, e.end_at, e.details) for e in evs]
    assert abs((evs[0].start_at - (t0 + timedelta(seconds=10))).total_seconds()) <= 1.5
    assert abs((evs[1].start_at - (t0 + timedelta(minutes=5, seconds=10))).total_seconds()) <= 1.5
    # the POS has not reported past either opening's window yet: nothing is judged, nothing flagged
    assert all("pos_check" not in e.details for e in evs)
    assert db.scalar(select(ExceptionEvent).where(ExceptionEvent.rule_code == "R_DRAWER_OPEN_NO_SALE",
                                                  ExceptionEvent.organisation_id == world.org.id)) is None
    _sales(world, "12:12:00")  # the next hourly report: sales up to 12:12 settle both openings
    db.expire_all()
    evs = list(db.scalars(select(VideoEvent).where(VideoEvent.zone_id == zid).order_by(VideoEvent.start_at)))
    assert [e.details.get("pos_check") for e in evs] == ["sale", "flagged"]
    exc = list(db.scalars(select(ExceptionEvent).where(ExceptionEvent.rule_code == "R_DRAWER_OPEN_NO_SALE",
                                                       ExceptionEvent.organisation_id == world.org.id)))
    assert len(exc) == 1
    e = exc[0]
    assert e.register_id == reg.id and e.status == "unreviewed" and e.transaction_id is None
    assert abs((e.occurred_at - evs[1].start_at).total_seconds()) < 1
    assert "no cash sale, refund or no-sale was recorded on Register 1 within 20 s" in e.explanation
    assert "sale S120005 $10.00 on Register 1 at 12:00:12 (5 min before)" in e.explanation and "not a finding" in e.explanation
    assert any("no payment method" in m for m in e.missing_data)
    assert evaluate_drawers(db, world.org.id, t0 - timedelta(days=1), t0 + timedelta(days=1)) == 0  # judged once
    d = client.get(f"/api/exceptions/{e.id}", headers=world.h).json()
    seek = datetime.fromisoformat(d["video"]["cameras"][0]["seek_time"])
    assert abs((seek - evs[1].start_at).total_seconds()) < 1  # the footage opens at the drawer opening
    listed = client.get("/api/exceptions?rule_code=R_DRAWER_OPEN_NO_SALE", headers=world.h)
    assert listed.status_code == 200 and e.public_id in listed.text
    s = client.get(f"/api/analytics/summary?location_id={world.loc.id}&date=2026-12-03", headers=world.h).json()
    d = next(x for x in s["drawers"] if x["zone_id"] == zid)
    assert (d["openings"], d["matched_to_sale"], d["flagged"], d["register_name"]) == (2, 1, 1, "Register 1")
    # moving the zone drops the shut picture
    moved = [[x + 0.01, y] for x, y in DRAWER]
    r = client.put(f"/api/analytics/zones/{zid}", headers=world.h,
                   json={"name": "Drawer POS 1", "zone_type": "cash_drawer", "polygon": moved, "register_ids": [reg.id]})
    assert r.status_code == 200 and r.json()["config"] == {"register_ids": [reg.id]}
    assert not vision.reference_path(cam, zid).exists()


def test_keep_analytics_only(world, db):
    cam, cam2 = world.cam, world.cam2
    for c in (cam, cam2):
        c.analytics_enabled = True
    zs = [CameraZone(camera_id=cam.id, name="Drawer", zone_type="cash_drawer", polygon=DRAWER, config={}),
          CameraZone(camera_id=cam.id, name="Queue", zone_type="queue", polygon=DRAWER, config={}),
          CameraZone(camera_id=cam2.id, name="Dining", zone_type="occupancy", polygon=DRAWER, config={})]
    db.add_all(zs)
    db.flush()
    t = datetime(2026, 12, 3, 1, 0, tzinfo=timezone.utc)
    db.add_all([VideoEvent(organisation_id=world.org.id, camera_id=cam2.id, zone_id=zs[2].id, event_type="person",
                           start_at=t, end_at=t, details={}),
                VideoEvent(organisation_id=world.org.id, camera_id=cam.id, zone_id=zs[0].id, event_type="drawer_open",
                           start_at=t, end_at=t, details={})])
    db.commit()
    try:
        vision.keep_analytics_only(db, "nope", org_id=world.org.id)
        raise AssertionError("expected an error")
    except ValueError as exc:
        assert "Counter Cam" in str(exc)
    r = vision.keep_analytics_only(db, "counter cam", org_id=world.org.id)
    db.commit()
    assert r["analytics_turned_off"] == ["Entrance Cam"] and r["zones_deleted"] == 2 and r["drawer_zones_left"] == 1
    db.expire_all()
    assert db.get(Camera, cam.id).analytics_enabled and not db.get(Camera, cam2.id).analytics_enabled
    assert [z.name for z in db.scalars(select(CameraZone).where(CameraZone.camera_id.in_([cam.id, cam2.id])))] == ["Drawer"]
    assert [e.event_type for e in db.scalars(select(VideoEvent).where(VideoEvent.organisation_id == world.org.id))] == \
        ["drawer_open"]


def test_drawer_matches_only_cash_sales_on_its_own_tills(world, client, db, monkeypatch):
    """Far drawer serves R1 and R3. Openings: cash sale (cleared), card sale (not cash), a sale on another till only
    (flagged), a cash sale 40 s later (outside 20 s: flagged), a cash sale on R3 (cleared)."""
    monkeypatch.setattr(engine, "DRAWER_TIMING_MIN_OPENINGS", 1)
    cam = world.cam
    r2 = Register(organisation_id=world.org.id, location_id=world.loc.id, code="R2", name="Register 2")
    r3 = Register(organisation_id=world.org.id, location_id=world.loc.id, code="R3", name="Register 3")
    db.add_all([r2, r3])
    db.flush()
    z = CameraZone(camera_id=cam.id, name="Far drawer", zone_type="cash_drawer", polygon=DRAWER,
                   config={"register_ids": [world.reg.id, r3.id]})
    db.add(z)
    db.flush()
    opens = ["13:00:00", "13:10:00", "13:20:00", "13:30:00", "13:40:00"]
    for hhmmss in opens:
        t = datetime.strptime(f"2026-12-03 {hhmmss}", "%Y-%m-%d %H:%M:%S").replace(tzinfo=SYD).astimezone(timezone.utc)
        db.add(VideoEvent(organisation_id=world.org.id, camera_id=cam.id, zone_id=z.id, event_type="drawer_open",
                          start_at=t, end_at=t + timedelta(seconds=6), details={}))
    db.commit()
    world.csv_integration()
    rows = [("A", "R1", "13:00:03", "Cash"), ("B", "R1", "13:10:04", "EFTPOS"), ("C", "R2", "13:20:05", "Cash"),
            ("D", "R1", "13:30:40", "Cash"), ("E", "R3", "13:40:02", "Cash"), ("F", "R1", "14:00:00", "Cash")]
    world.import_csv(HEADER + "\n".join(f"{t},S1,{reg},E1,COMPLETED,03/12/2026 {at},{pay},10.00,0.91,,,,,,"
                                         for t, reg, at, pay in rows) + "\n")
    db.expire_all()
    evs = list(db.scalars(select(VideoEvent).where(VideoEvent.zone_id == z.id).order_by(VideoEvent.start_at)))
    assert [e.details.get("pos_check") for e in evs] == ["sale", "not_cash", "flagged", "flagged", "sale"]
    exc = {x.dedupe_key.split("drawer")[1]: x for x in db.scalars(select(ExceptionEvent).where(
        ExceptionEvent.rule_code == "R_DRAWER_OPEN_NO_SALE", ExceptionEvent.organisation_id == world.org.id))}
    assert set(exc) == {str(evs[1].id), str(evs[2].id), str(evs[3].id)}
    card = exc[str(evs[1].id)].explanation
    assert "the only POS activity on Register 1 / Register 3 within 20 s was sale B $10.00 on Register 1" in card
    assert "paid card" in card
    other_till = exc[str(evs[2].id)].explanation
    assert "no cash sale, refund or no-sale was recorded on Register 1 / Register 3" in other_till
    assert not any("no payment method" in m for m in exc[str(evs[2].id)].missing_data)  # this POS reports payments


def test_drawer_model_loading_is_numpy_only(tmp_path):
    import pickle
    n = 32 * 36 * 3 + 4 * 8 * 9
    rng = np.random.default_rng(0)
    good = [(np.zeros(n), np.ones(n), (rng.normal(size=(n, 4)) * 0.01, np.zeros(4), np.ones(4), np.float64(0.0)))]
    p = tmp_path / "drawer_model.pkl"
    p.write_bytes(pickle.dumps(good))
    m = vision.load_drawer_model(p)
    assert len(m) == 1
    frame = np.full((360, 640, 3), 90, np.uint8)
    assert 0.0 <= vision.drawer_model_score(m, frame, DRAWER) <= 1.0

    class Evil:
        def __reduce__(self):
            return (print, ("ran",))
    bad = tmp_path / "evil.pkl"
    bad.write_bytes(pickle.dumps([Evil()]))
    try:
        vision.load_drawer_model(bad)
        raise AssertionError("expected the loader to refuse")
    except pickle.UnpicklingError as exc:
        assert "not allowed" in str(exc)
    wrong = tmp_path / "wrong.pkl"
    wrong.write_bytes(pickle.dumps([(np.zeros(5), np.ones(5), (np.zeros((5, 2)), np.zeros(2), np.zeros(2), 0.0))]))
    try:
        vision.load_drawer_model(wrong)
        raise AssertionError("expected a shape error")
    except vision.AnalyticsUnavailable:
        pass


def test_drawer_model_replaces_shut_picture(tmp_path, monkeypatch):
    """With a model, zones need no shut picture and the model's score drives openings."""
    video = _scene(tmp_path / "m.mp4", 20, open_="between(t,5,12)")

    def fake_score(models, frame, poly):
        grey, mask = vision.zone_crop(frame, poly)
        return 0.9 if grey[mask].mean() > 120 else 0.1
    monkeypatch.setattr(vision, "drawer_model_score", fake_score)
    zones = [{"id": 7, "type": "cash_drawer", "polygon": DRAWER, "config": {}}]
    res = vision.analyse_file(video, start_at=datetime(2026, 12, 3, tzinfo=timezone.utc), zones=zones,
                              settings={"detect_people": False, "detect_vehicles": False, "min_confidence": 0.45,
                                        "motion": True, "after_hours_alerts": False},
                              loc=None, detector=None, drawer_model=[object()])
    assert res["drawer_method"] == "model"
    (o,) = res["drawers"][7]
    assert abs(o.start - 5) <= 1 and abs(o.end - 12) <= 1.5 and not o.still_open


def test_drawer_zone_command(world, db):
    r3 = Register(organisation_id=world.org.id, location_id=world.loc.id, code="R3", name="POS 3")
    db.add(r3)
    db.commit()
    r = vision.set_drawer_zone(db, camera_name="counter cam", name="Far drawer", box_1080=(162, 402, 288, 256),
                               register_names=["Register 1", "pos 3"], org_id=world.org.id)
    db.commit()
    assert r["polygon"] == [[0.0844, 0.3722], [0.2344, 0.3722], [0.2344, 0.6093], [0.0844, 0.6093]]
    assert r["register_ids"] == sorted([world.reg.id, r3.id])
    again = vision.set_drawer_zone(db, camera_name="Counter Cam", name="Far drawer", box_1080=(160, 400, 288, 256),
                                   register_names=["R1"], org_id=world.org.id)
    assert again["zone_id"] == r["zone_id"] and again["register_ids"] == [world.reg.id]
    for bad in (dict(box_1080=(1800, 0, 288, 256), register_names=["R1"]), dict(box_1080=(0, 0, 10, 10), register_names=["nope"])):
        try:
            vision.set_drawer_zone(db, camera_name="Counter Cam", name="x", org_id=world.org.id, **bad)
            raise AssertionError("expected an error")
        except ValueError:
            pass


def test_estimate_drawer_offset():
    rng = np.random.default_rng(1)
    opens = list(np.cumsum(rng.uniform(120, 600, 60)))
    sales = [o + 34 + rng.uniform(0, 4) for o in opens[:45]] + list(rng.uniform(0, opens[-1], 30))  # 15 with no sale
    gap, n = engine.estimate_drawer_offset(opens, sales)
    assert gap is not None and 34 <= gap <= 38 and n >= 45
    assert engine.estimate_drawer_offset(opens, list(rng.uniform(0, opens[-1], 60)))[0] is None  # chance only
    assert engine.estimate_drawer_offset(opens[:5], [o + 35 for o in opens[:5]])[0] is None  # too few to trust


def _local(hhmmss: str) -> datetime:
    return datetime.strptime(f"2026-12-03 {hhmmss}", "%Y-%m-%d %H:%M:%S").replace(tzinfo=SYD).astimezone(timezone.utc)


def test_drawer_timing_is_measured_and_wrong_flags_are_closed(world, client, db, monkeypatch):
    """The till's sales land 35 s after the camera sees the drawer open (beyond the 20 s window). Judged without the
    correction every opening looks unexplained; once the gap is measured only the openings with no sale stay flagged,
    flags nobody reviewed are closed with a note, and a reviewed one is left alone."""
    cam = world.cam
    z = CameraZone(camera_id=cam.id, name="Far drawer", zone_type="cash_drawer", polygon=DRAWER,
                   config={"register_ids": [world.reg.id]})
    db.add(z)
    db.flush()
    opens = [_local("09:00:00") + timedelta(minutes=5 * i) for i in range(34)]
    for t in opens:
        db.add(VideoEvent(organisation_id=world.org.id, camera_id=cam.id, zone_id=z.id, event_type="drawer_open",
                          start_at=t, end_at=t + timedelta(seconds=6), details={}))
    db.commit()
    world.csv_integration()
    no_sale = set(range(30, 34))

    def sale_rows(idx):
        out = []
        for i in idx:
            at = (opens[i] + timedelta(seconds=35)).astimezone(SYD)
            out.append(f"T{i:03d},S1,R1,E1,COMPLETED,03/12/2026 {at:%H:%M:%S},,10.00,0.91,,,,,,")
        return out

    # 1) a few openings' sales only: timing not known yet, so nothing is judged (and nothing flagged)
    world.import_csv(HEADER + "\n".join(sale_rows(range(5)) + ["LATE,S1,R1,E1,COMPLETED,03/12/2026 13:00:00,,5.00,0.45,,,,,,"]) + "\n")
    db.expire_all()
    assert not db.get(CameraZone, z.id).config["timing"]["ready"]
    assert all("pos_check" not in e.details for e in db.scalars(select(VideoEvent).where(VideoEvent.zone_id == z.id)))

    # 2) the old behaviour, judged with no correction: every opening is flagged (sales 35 s away)
    monkeypatch.setattr(engine, "DRAWER_TIMING_MIN_OPENINGS", 1)
    monkeypatch.setattr(engine, "estimate_drawer_offset", lambda o, s: (None, 0))
    world.import_csv(HEADER + "\n".join(sale_rows(i for i in range(5, 34) if i not in no_sale)) + "\n")
    evaluate_drawers(db, world.org.id, opens[0] - timedelta(hours=1), opens[-1] + timedelta(hours=1))
    db.commit()
    q = select(ExceptionEvent).where(ExceptionEvent.rule_code == "R_DRAWER_OPEN_NO_SALE",
                                     ExceptionEvent.organisation_id == world.org.id)
    assert len(list(db.scalars(q))) == 34
    evs = list(db.scalars(select(VideoEvent).where(VideoEvent.zone_id == z.id).order_by(VideoEvent.start_at)))
    by_ev = {int(x.dedupe_key.split("drawer")[1]): x for x in db.scalars(q)}
    reviewed = by_ev[evs[7].id]
    reviewed.status = "under_investigation"  # someone has already looked at this one
    db.commit()

    # 3) measure the timing: the gap is found, openings are judged again
    monkeypatch.undo()
    timing = engine.calibrate_drawer_zone(db, db.get(CameraZone, z.id), force=True)
    assert timing["ready"] and 34 <= timing["offsets"][str(world.reg.id)] <= 36 and timing["openings"] == 34
    evaluate_drawers(db, world.org.id, opens[0] - timedelta(hours=1), opens[-1] + timedelta(hours=1))
    db.commit()
    db.expire_all()
    evs = list(db.scalars(select(VideoEvent).where(VideoEvent.zone_id == z.id).order_by(VideoEvent.start_at)))
    checks = [e.details.get("pos_check") for e in evs]
    assert [i for i, c in enumerate(checks) if c == "flagged"] == [7, 30, 31, 32, 33]
    assert all(c == "sale" for i, c in enumerate(checks) if i not in (7, *no_sale))  # 7 kept its reviewed verdict
    st = {int(x.dedupe_key.split("drawer")[1]): x for x in db.scalars(q)}
    assert {i for i, e in enumerate(evs) if st[e.id].status == "unreviewed"} == no_sale
    assert st[evs[7].id].status == "under_investigation"
    assert all(st[evs[i].id].status == "legitimate" for i in range(30) if i != 7)
    note = db.scalar(select(ExceptionReview.note).where(ExceptionReview.exception_id == st[evs[0].id].id))
    assert note.startswith("Closed automatically: after correcting the drawer's timing, Register 1 recorded T000 at 09:00:35")

    # a newly judged opening says which correction was used
    t = _local("12:50:00")
    db.add(VideoEvent(organisation_id=world.org.id, camera_id=cam.id, zone_id=z.id, event_type="drawer_open",
                      start_at=t, end_at=t + timedelta(seconds=6), details={}))
    db.commit()
    evaluate_drawers(db, world.org.id, t - timedelta(minutes=5), t + timedelta(minutes=5))
    db.commit()
    new = db.scalar(q.where(ExceptionEvent.occurred_at == t))
    assert "Register 1 sales land +35 s from the camera" in new.explanation
    s = client.get(f"/api/analytics/summary?location_id={world.loc.id}&date=2026-12-03", headers=world.h).json()
    d = next(x for x in s["drawers"] if x["zone_id"] == z.id)
    assert d["timing"]["ready"] and d["timing"]["tills"][0]["register_name"] == "Register 1"
    assert 34 <= d["timing"]["tills"][0]["gap_seconds"] <= 36
