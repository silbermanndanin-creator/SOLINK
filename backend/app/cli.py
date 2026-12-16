"""Command line utilities: python -m app.cli <command>"""
import argparse
import getpass
import json
import sys

from app.core.db import SessionLocal
from app.core.logging import configure_logging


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
    sub.add_parser("enforce-retention")
    m = sub.add_parser("media-maintenance", help="sync camera paths to the relay, index recordings, check health")
    m.add_argument("--loop", type=int, default=0, metavar="SECONDS", help="repeat every SECONDS (no Celery beat)")
    an = sub.add_parser("analytics-run", help="analyse new recordings of cameras with analytics enabled")
    an.add_argument("--loop", type=int, default=0, metavar="SECONDS", help="repeat every SECONDS (no Celery beat)")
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
        pw = getpass.getpass("Owner password (min 12 chars): ")
        with SessionLocal() as db:
            org, user = create_organisation(db, name=a.name, slug=a.slug, admin_email=a.email, admin_password=pw,
                                            admin_name=a.admin_name)
            add_location(db, org, a.location_code, a.location_name)
            db.commit()
            print(f"created organisation {org.id} and owner {user.email}")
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
