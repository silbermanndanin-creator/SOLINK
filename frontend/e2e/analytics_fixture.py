"""Test fixture for e2e/analytics.js: synthetic recordings for a demo camera. Demo organisations only.

Run from backend/: PYTHONPATH=. .venv/bin/python ../frontend/e2e/analytics_fixture.py prepare|record <camera_id>
  prepare  - picks the first demo camera, turns analytics off, removes its zones and adds one older recording (for snapshots)
  record   - adds 3 x 10 s recordings starting now (after the acknowledgement) and analyses them
Needs ffmpeg and the models from scripts/fetch-models.sh yolox_tiny yunet test_image.
"""
import os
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


def walk_video(path):
    img = get_settings().models_dir / "test_person.jpg"
    if not path.exists():
        subprocess.run(["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "lavfi", "-i", "color=c=0x606060:size=640x360:duration=10:rate=10",
                        "-i", str(img), "-filter_complex", "[1:v]scale=260:-2[p];[0:v][p]overlay=x='-260+t*90':y=190",
                        "-c:v", "libx264", "-pix_fmt", "yuv420p", "-t", "10", str(path)], check=True)
    return path


def copy(video):
    """Segments need unique file paths: hard-link the clip under a new name."""
    dst = video.with_name(f"seg-{uuid.uuid4().hex[:12]}.mp4")
    os.link(video, dst)
    return str(dst)


def main():
    out = get_settings().data_dir.resolve() / "e2e"
    out.mkdir(parents=True, exist_ok=True)
    video = walk_video(out / "walk.mp4")
    with SessionLocal() as db:
        if sys.argv[1] == "prepare":
            cam = db.scalars(select(Camera).where(Camera.is_demo.is_(True)).order_by(Camera.id)).first()
            cam.analytics_enabled, cam.analytics_ack_at, cam.analytics_ack_by = False, None, None
            db.execute(delete(CameraZone).where(CameraZone.camera_id == cam.id))
            start = utcnow() - timedelta(hours=2)
            db.add(VideoSegment(organisation_id=cam.organisation_id, camera_id=cam.id, start_at=start,
                                end_at=start + timedelta(seconds=10), file_path=copy(video), complete=True))
            db.commit()
            print(cam.id)
        else:
            cam = db.get(Camera, int(sys.argv[2]))
            assert cam.is_demo and cam.analytics_enabled
            start = max(utcnow(), cam.analytics_ack_at) + timedelta(seconds=1)
            for i in range(3):
                s = start + timedelta(seconds=10 * i)
                db.add(VideoSegment(organisation_id=cam.organisation_id, camera_id=cam.id, start_at=s,
                                    end_at=s + timedelta(seconds=10), file_path=copy(video), complete=True))
            db.commit()
            print(vision.run_analysis(db))


if __name__ == "__main__":
    main()
