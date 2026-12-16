"""Test fixture for e2e/tables.js: synthetic table recordings for a demo camera. Demo organisations only.

Run from backend/: PYTHONPATH=. .venv/bin/python ../frontend/e2e/tables_fixture.py prepare|record <camera_id>
  prepare - picks the first demo camera, turns analytics off, removes its zones, adds a recording of the clean table
  record  - adds a 40 s + 50 s recording after the acknowledgement (people leave a cup at 15 s; it is cleared at 60-66 s)
Needs ffmpeg and the models from scripts/fetch-models.sh yolox_tiny yunet test_image.
"""
import subprocess
import sys
import uuid
from datetime import timedelta

from sqlalchemy import delete, select

from app.core.config import get_settings
from app.core.db import SessionLocal
from app.core.timeutil import utcnow
from app.models import Camera, CameraZone, VideoSegment
from app.services import vision


def scene(seconds, cup="0", person="0"):
    out = get_settings().data_dir.resolve() / "e2e"
    out.mkdir(parents=True, exist_ok=True)
    path = out / f"table-{uuid.uuid4().hex[:10]}.mp4"
    img = get_settings().models_dir / "test_person.jpg"
    f = ("[0:v]drawbox=x=200:y=200:w=240:h=100:color=0xc8c8c8:t=fill,"
         f"drawbox=x=290:y=230:w=44:h=34:color=0x202020:t=fill:enable='{cup}'[bg];"
         f"[1:v]scale=230:-2[p];[bg][p]overlay=x=205:y=130:enable='{person}'")
    subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i",
                    f"color=c=0x505050:size=640x360:duration={seconds}:rate=10", "-i", str(img), "-filter_complex", f,
                    "-c:v", "libx264", "-pix_fmt", "yuv420p", "-t", str(seconds), str(path)], check=True)
    return str(path)


def main():
    with SessionLocal() as db:
        if sys.argv[1] == "prepare":
            cam = db.scalars(select(Camera).where(Camera.is_demo.is_(True)).order_by(Camera.id)).first()
            cam.analytics_enabled, cam.analytics_ack_at, cam.analytics_ack_by = False, None, None
            db.execute(delete(CameraZone).where(CameraZone.camera_id == cam.id))
            start = utcnow() - timedelta(minutes=5)
            db.add(VideoSegment(organisation_id=cam.organisation_id, camera_id=cam.id, start_at=start,
                                end_at=start + timedelta(seconds=4), file_path=scene(4), complete=True))
            db.commit()
            print(cam.id)
        else:
            cam = db.get(Camera, int(sys.argv[2]))
            assert cam.is_demo and cam.analytics_enabled
            start = max(utcnow(), cam.analytics_ack_at) + timedelta(seconds=1)
            for off, secs, cup, person in ((0, 40, "gte(t,15)", "lt(t,15)"), (40, 50, "lt(t,20)", "between(t,20,26)")):
                s = start + timedelta(seconds=off)
                db.add(VideoSegment(organisation_id=cam.organisation_id, camera_id=cam.id, start_at=s,
                                    end_at=s + timedelta(seconds=secs), file_path=scene(secs, cup, person), complete=True))
            db.commit()
            print(vision.run_analysis(db))


if __name__ == "__main__":
    main()
