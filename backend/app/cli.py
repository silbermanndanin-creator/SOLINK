"""Command line utilities: python -m app.cli <command>"""
import argparse
import getpass
import json
import sys

from app.core.db import SessionLocal
from app.core.logging import configure_logging

WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def ask_new_password(prompt=getpass.getpass, attempts: int = 3) -> str:
    """Ask for a new owner password twice; nothing is shown while typing. Re-asks instead of failing on a typo."""
    from app.core.security import MIN_PASSWORD_LENGTH
    for _ in range(attempts):
        pw = prompt(f"Choose a password for the StoreVision owner login (at least {MIN_PASSWORD_LENGTH} characters, "
                    "nothing is shown while you type): ")
        if len(pw) < MIN_PASSWORD_LENGTH:
            print(f"That password has {len(pw)} characters; it needs at least {MIN_PASSWORD_LENGTH}. Try again.")
            continue
        if prompt("Type the same password again: ") != pw:
            print("The two passwords did not match. Try again.")
            continue
        return pw
    raise SystemExit("No password set; nothing was created. Run the command again.")


def daily_hours(spec: str) -> dict:
    """'08:30-22:00' -> the same span every day, in the location's trading_hours format."""
    import re
    m = re.fullmatch(r"([01]\d|2[0-3]):([0-5]\d)-([01]\d|2[0-3]|24):([0-5]\d)", spec.strip())
    if not m or (m[3] == "24" and m[4] != "00"):
        raise SystemExit(f"--hours must look like 08:30-22:00, got {spec!r}")
    start, end = f"{m[1]}:{m[2]}", f"{m[3]}:{m[4]}"
    return {d: [[start, end]] for d in WEEKDAYS}


def main(argv=None) -> int:
    configure_logging("INFO")
    p = argparse.ArgumentParser(prog="storevision")
    sub = p.add_subparsers(dest="cmd", required=True)
    sub.add_parser("init-reference", help="create permissions and roles")
    d = sub.add_parser("seed-demo", help="(re)create the demonstration organisation")
    d.add_argument("--days", type=int, default=30)
    o = sub.add_parser("create-org", help="create a real organisation and its first owner")
    o.add_argument("--name", required=True)
    o.add_argument("--slug", required=True)
    o.add_argument("--email", required=True)
    o.add_argument("--admin-name", required=True)
    o.add_argument("--location-code", required=True)
    o.add_argument("--location-name", required=True)
    o.add_argument("--hours", default=None, metavar="HH:MM-HH:MM",
                   help="same trading hours every day, e.g. 08:30-22:00 (enables the outside-trading-hours rule)")
    rp = sub.add_parser("reset-password", help="set a new password for a user (asks twice, clears lockout)")
    rp.add_argument("--email", required=True)
    sub.add_parser("enforce-retention")
    m = sub.add_parser("media-maintenance", help="sync camera paths to the relay, index recordings, check health")
    m.add_argument("--loop", type=int, default=0, metavar="SECONDS", help="repeat every SECONDS (no Celery beat)")
    an = sub.add_parser("analytics-run", help="analyse new recordings of cameras with analytics enabled")
    an.add_argument("--loop", type=int, default=0, metavar="SECONDS", help="repeat every SECONDS (no Celery beat)")
    ko = sub.add_parser("analytics-keep-only", help="keep video analytics on one camera (e.g. POS) and delete the rest")
    ko.add_argument("--camera", required=True, help="camera name, e.g. POS")
    dz = sub.add_parser("drawer-zone", help="create or move a cash drawer zone from a box in a 1920x1080 frame")
    dz.add_argument("--camera", required=True, help="camera name, e.g. POS")
    dz.add_argument("--name", required=True, help="zone name, e.g. 'Far drawer'")
    dz.add_argument("--box", required=True, metavar="X,Y,W,H", help="pixels in the frame scaled to 1920x1080")
    dz.add_argument("--registers", required=True, help="tills this drawer serves, comma separated, e.g. 'POS 1,POS 2'")
    fm = sub.add_parser("fetch-models", help="download the pinned analytics models and verify their SHA-256")
    fm.add_argument("names", nargs="*", help="yolox_nano yolox_tiny yolox_s yunet test_image (default: yolox_tiny yunet)")
    fm.add_argument("--dir", default=None, help="target directory (default SV_MODELS_DIR)")
    a = p.parse_args(argv)
    if a.cmd == "init-reference":
        from app.seed.bootstrap import ensure_reference_data
        with SessionLocal() as db:
            ensure_reference_data(db)
            db.commit()
        print("reference data ok")
    elif a.cmd == "seed-demo":
        from app.seed.demo import reset_demo
        print(json.dumps(reset_demo(days=a.days), indent=2, default=str))
    elif a.cmd == "create-org":
        from app.seed.bootstrap import add_location, create_organisation
        hours = daily_hours(a.hours) if a.hours else None
        pw = ask_new_password()
        with SessionLocal() as db:
            org, user = create_organisation(db, name=a.name, slug=a.slug, admin_email=a.email, admin_password=pw,
                                            admin_name=a.admin_name)
            add_location(db, org, a.location_code, a.location_name, trading_hours=hours)
            db.commit()
            print(f"created organisation {org.id} and owner {user.email}")
    elif a.cmd == "reset-password":
        from sqlalchemy import func, select

        from app.core.security import hash_password
        from app.models import User
        with SessionLocal() as db:
            u = db.scalar(select(User).where(func.lower(User.email) == a.email.strip().lower()))
            if u is None:
                raise SystemExit(f"no user with email {a.email}")
            u.password_hash = hash_password(ask_new_password())
            u.failed_logins, u.locked_until = 0, None
            from app.services.audit import audit
            audit(db, action="user.password_reset_cli", org_id=u.organisation_id, entity_type="user", entity_id=u.id)
            db.commit()
            print(f"password reset for {u.email}")
    elif a.cmd == "enforce-retention":
        from app.services.retention import enforce_all
        with SessionLocal() as db:
            print(json.dumps(enforce_all(db), default=str))
    elif a.cmd == "media-maintenance":
        import time

        from app.services.media import run_maintenance
        while True:
            with SessionLocal() as db:
                print(json.dumps(run_maintenance(db), default=str), flush=True)
                db.commit()
            if a.loop <= 0:
                break
            time.sleep(a.loop)
    elif a.cmd == "analytics-keep-only":
        from app.services.vision import keep_analytics_only
        with SessionLocal() as db:
            try:
                r = keep_analytics_only(db, a.camera)
            except ValueError as exc:
                raise SystemExit(str(exc))
            db.commit()
            print(json.dumps(r, indent=2))
    elif a.cmd == "drawer-zone":
        from app.services.vision import set_drawer_zone
        try:
            box = tuple(int(v) for v in a.box.split(","))
            if len(box) != 4:
                raise ValueError("--box needs four numbers: X,Y,W,H")
            with SessionLocal() as db:
                r = set_drawer_zone(db, camera_name=a.camera, name=a.name, box_1080=box,
                                    register_names=[x for x in a.registers.split(",") if x.strip()])
                db.commit()
        except ValueError as exc:
            raise SystemExit(str(exc))
        print(json.dumps(r, indent=2))
    elif a.cmd == "fetch-models":
        from pathlib import Path

        from app.services.vision import fetch_models
        for name, state in fetch_models(a.names or None, directory=Path(a.dir) if a.dir else None).items():
            print(f"ok   {name} ({state})")
    elif a.cmd == "analytics-run":
        import time

        from app.services.vision import run_analysis
        while True:
            with SessionLocal() as db:
                r = run_analysis(db)
                if a.loop <= 0 or r.get("analysed") or r.get("errors"):
                    print(json.dumps(r, default=str), flush=True)
            if a.loop <= 0:
                break
            time.sleep(a.loop)
    return 0


if __name__ == "__main__":
    sys.exit(main())
