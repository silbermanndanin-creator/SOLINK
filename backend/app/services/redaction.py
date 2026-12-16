"""Redaction: produce a re-encoded derivative of a clip with regions blurred or blacked out.

Regions are drawn by a person, and optionally faces are blurred automatically: every frame goes through the on-premises
YuNet face *detector* (no recognition), and detected faces are pixelated and blurred. Automatic detection can miss
faces, so the derivative's manifest says so and the copy must be reviewed before it is shared.

The original clip is never modified. The derivative is a new SavedClip (is_redacted, derived_from_clip_id) with its
own SHA-256 and a manifest that names the original and lists every region, so it is never mistaken for original
footage. Audio is always dropped from redacted copies.
"""
from __future__ import annotations

import json
import subprocess
import uuid
from dataclasses import dataclass
from pathlib import Path

from app.core.timeutil import utcnow
from app.models import SavedClip
from app.services.evidence import sha256_file

MODES = ("blur", "box")
ENCODER = {"codec": "libx264", "preset": "veryfast", "crf": 20, "pix_fmt": "yuv420p"}


@dataclass(frozen=True)
class Region:
    x: float
    y: float
    w: float
    h: float
    start: float | None = None  # seconds from clip start; None = whole clip
    end: float | None = None

    def validate(self, duration: float | None) -> None:
        for v in (self.x, self.y, self.w, self.h):
            if not 0 <= v <= 1:
                raise ValueError("region coordinates must be fractions between 0 and 1")
        if self.w < 0.01 or self.h < 0.01 or self.x + self.w > 1.0001 or self.y + self.h > 1.0001:
            raise ValueError("region must be at least 1% of the frame and inside it")
        if (self.start is None) != (self.end is None):
            raise ValueError("give both start and end, or neither")
        if self.start is not None:
            if not 0 <= self.start < self.end:
                raise ValueError("region start must be before its end")
            if duration and self.start > duration:
                raise ValueError("region starts after the clip ends")


def filter_graph(regions: list[Region], mode: str) -> tuple[str, str]:
    """Build an FFmpeg filter graph. All values are validated floats, formatted here (no user strings)."""
    f = lambda v: f"{v:.4f}"  # noqa: E731
    parts, cur = [], "0:v"
    for i, r in enumerate(regions):
        enable = f":enable='between(t,{f(r.start)},{f(r.end)})'" if r.start is not None else ""
        nxt = f"v{i}"
        if mode == "box":
            parts.append(f"[{cur}]drawbox=x=iw*{f(r.x)}:y=ih*{f(r.y)}:w=iw*{f(r.w)}:h=ih*{f(r.h)}:color=black@1:t=fill{enable}[{nxt}]")
        else:
            parts.append(f"[{cur}]split=2[b{i}][s{i}]")
            parts.append(f"[s{i}]crop=w=iw*{f(r.w)}:h=ih*{f(r.h)}:x=iw*{f(r.x)}:y=ih*{f(r.y)},"
                         r"boxblur=luma_radius=min(w\,h)/5:luma_power=3:chroma_radius=min(cw\,ch)/5:chroma_power=3"
                         f"[r{i}]")
            parts.append(f"[b{i}][r{i}]overlay=x=main_w*{f(r.x)}:y=main_h*{f(r.y)}{enable}[{nxt}]")
        cur = nxt
    return ";".join(parts), cur


FACE_HOLD_FRAMES = 8     # keep blurring a face box this many frames after it was last detected
FACE_THRESHOLD = 0.5     # lower than the analytics default: over-blurring is safer than missing a face
FACE_DETECT_WIDTH = 960


def _frame_rate(path: Path) -> str:
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries",
                          "stream=avg_frame_rate,width,height", "-of", "json", str(path)],
                         capture_output=True, text=True, timeout=60, check=True).stdout
    s = json.loads(out)["streams"][0]
    rate = s.get("avg_frame_rate") or "25/1"
    num, _, den = rate.partition("/")
    if not num.isdigit() or not (den or "1").isdigit() or int(num) == 0 or int(den or 1) == 0:
        rate = "25/1"
    return rate


def _encode_with_faces(src: Path, out: Path, graph: str | None, label: str | None, timeout: int) -> dict:
    """Decode (with any manual regions applied), blur detected faces frame by frame, encode H.264 without audio."""
    import numpy as np
    from app.services.vision import MODELS, blur_boxes, get_face_detector, model_path, probe_size
    faces = get_face_detector()
    faces.det.setScoreThreshold(FACE_THRESHOLD)
    w, h = probe_size(src)
    rate = _frame_rate(src)
    dec = ["ffmpeg", "-nostdin", "-v", "error", "-i", str(src.resolve())]
    dec += (["-filter_complex", graph, "-map", f"[{label}]"] if graph else ["-map", "0:v:0"])
    dec += ["-an", "-fps_mode", "cfr", "-r", rate, "-f", "rawvideo", "-pix_fmt", "bgr24", "-"]
    enc = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-f", "rawvideo", "-pix_fmt", "bgr24", "-s", f"{w}x{h}",
           "-r", rate, "-i", "-", "-an", "-c:v", ENCODER["codec"], "-preset", ENCODER["preset"], "-crf", str(ENCODER["crf"]),
           "-pix_fmt", ENCODER["pix_fmt"], "-movflags", "+faststart", str(out.resolve())]
    import cv2
    pd = subprocess.Popen(dec, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    pe = subprocess.Popen(enc, stdin=subprocess.PIPE, stderr=subprocess.DEVNULL)
    scale = min(1.0, FACE_DETECT_WIDTH / w)
    held: list[list] = []  # [box, frames_left]
    frames = with_faces = detections = 0
    try:
        size = w * h * 3
        while True:
            buf = pd.stdout.read(size)
            if len(buf) < size:
                break
            frame = np.frombuffer(buf, np.uint8).reshape(h, w, 3).copy()
            small = cv2.resize(frame, (int(w * scale), int(h * scale))) if scale < 1 else frame
            found = [(int(x / scale), int(y / scale), int(bw / scale), int(bh / scale)) for x, y, bw, bh in faces.detect(small)]
            held = [[b, n - 1] for b, n in held if n > 1] + [[b, FACE_HOLD_FRAMES] for b in found]
            frames += 1
            detections += len(found)
            if found:
                with_faces += 1
            pe.stdin.write(blur_boxes(frame, [b for b, _ in held]).tobytes())
        pe.stdin.close()
        rc_e = pe.wait(timeout=timeout)
        rc_d = pd.wait(timeout=30)
    except Exception:
        pd.kill()
        pe.kill()
        raise
    if rc_e != 0 or rc_d not in (0, None) or frames == 0:
        raise ValueError("redaction failed")
    return {"model": "YuNet face detection (opencv_zoo 2023mar, MIT)", "model_sha256": MODELS["yunet"]["sha256"],
            "model_verified": model_path("yunet") is not None, "threshold": FACE_THRESHOLD,
            "hold_frames": FACE_HOLD_FRAMES, "frames": frames, "frames_with_faces": with_faces,
            "face_detections": detections, "frame_rate": rate,
            "note": "Faces were found by an automatic detector, which can miss faces that are small, turned away, "
                    "blurred or partly hidden. Review this copy before sharing it."}


def redact_clip(original: SavedClip, regions: list[Region], mode: str, *, user_id: int, reason: str,
                title: str | None = None, auto_faces: bool = False) -> SavedClip:
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}")
    if not (0 if auto_faces else 1) <= len(regions) <= 20:
        raise ValueError("between 1 and 20 regions" if not auto_faces else "at most 20 regions")
    for r in regions:
        r.validate(original.duration_seconds)
    if original.status != "ready" or not original.file_path or not Path(original.file_path).exists():
        raise ValueError("original clip is not available")
    if sha256_file(Path(original.file_path)) != original.sha256:
        raise ValueError("original clip no longer matches its recorded SHA-256")
    out_dir = Path(original.file_path).parent
    stem = f"clip-{original.id}-redacted-{uuid.uuid4().hex[:8]}"
    out = out_dir / f"{stem}.mp4"
    graph, label = filter_graph(regions, mode) if regions else (None, None)
    timeout = max(120, int((original.duration_seconds or 60) * 4))
    faces_info = None
    if auto_faces:
        try:
            faces_info = _encode_with_faces(Path(original.file_path), out, graph, label, timeout * 3)
        except Exception as exc:
            out.unlink(missing_ok=True)
            from app.services.vision import AnalyticsUnavailable
            if isinstance(exc, AnalyticsUnavailable):
                raise ValueError("automatic face blurring is unavailable: the face detection model is not installed") from None
            raise ValueError("redaction failed") from None
    else:
        _encode(original, out, graph, label, timeout)
    derivation = {"kind": "redaction", "mode": mode, "reason": reason,
                  "regions": [r.__dict__ for r in regions], "coordinates": "fractions of frame width/height",
                  "auto_faces": faces_info,
                  "encoder": ENCODER, "audio": "removed", "original_clip_id": original.id,
                  "original_sha256": original.sha256, "created_at_utc": utcnow().isoformat()}
    return _finish(original, out, stem, out_dir, derivation, user_id=user_id, title=title)


def _encode(original: SavedClip, out: Path, graph: str, label: str, timeout: int) -> None:
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(Path(original.file_path).resolve()),
           "-filter_complex", graph, "-map", f"[{label}]", "-an", "-c:v", ENCODER["codec"], "-preset", ENCODER["preset"],
           "-crf", str(ENCODER["crf"]), "-pix_fmt", ENCODER["pix_fmt"], "-movflags", "+faststart", str(out.resolve())]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
    if r.returncode != 0 or not out.exists():
        out.unlink(missing_ok=True)
        raise ValueError("redaction failed")


def _finish(original: SavedClip, out: Path, stem: str, out_dir: Path, derivation: dict, *, user_id: int,
            title: str | None) -> SavedClip:
    clip = SavedClip(organisation_id=original.organisation_id, camera_id=original.camera_id, start_at=original.start_at,
                     end_at=original.end_at, file_path=str(out), sha256=sha256_file(out), size_bytes=out.stat().st_size,
                     status="ready", derived_from_clip_id=original.id, is_redacted=True, derivation=derivation,
                     duration_seconds=original.duration_seconds, transaction_id=original.transaction_id,
                     exception_event_id=original.exception_event_id,
                     title=title or f"REDACTED copy of {original.title or f'clip {original.id}'}",
                     retain_until=original.retain_until, created_by=user_id)
    manifest = {"manifest_version": 1, "derivative": True,
                "warning": "REDACTED DERIVATIVE - re-encoded with regions obscured. This is NOT original footage."
                           + (" Faces were blurred by an automatic detector, which can miss faces; review before sharing."
                              if derivation.get("auto_faces") else ""),
                "file": out.name, "sha256": clip.sha256, "size_bytes": clip.size_bytes, "derivation": derivation,
                "window": {"start_utc": original.start_at.isoformat(), "end_utc": original.end_at.isoformat()}}
    man = out_dir / f"{stem}.manifest.json"
    man.write_text(json.dumps(manifest, indent=2, sort_keys=True))
    clip.manifest_path, clip.manifest_sha256 = str(man), sha256_file(man)
    return clip
