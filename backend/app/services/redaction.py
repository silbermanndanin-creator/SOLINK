"""Manual redaction: produce a re-encoded derivative of a clip with rectangular regions blurred or blacked out.

The original clip is never modified. The derivative is a new SavedClip (is_redacted, derived_from_clip_id) with its
own SHA-256 and a manifest that names the original and lists every region, so it is never mistaken for original
footage. Audio is always dropped from redacted copies. Automatic face blurring is not implemented (it needs an on-premises
detector; see ROADMAP Phase 4); regions are drawn by a person.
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


def redact_clip(original: SavedClip, regions: list[Region], mode: str, *, user_id: int, reason: str,
                title: str | None = None) -> SavedClip:
    if mode not in MODES:
        raise ValueError(f"mode must be one of {MODES}")
    if not 1 <= len(regions) <= 20:
        raise ValueError("between 1 and 20 regions")
    for r in regions:
        r.validate(original.duration_seconds)
    if original.status != "ready" or not original.file_path or not Path(original.file_path).exists():
        raise ValueError("original clip is not available")
    if sha256_file(Path(original.file_path)) != original.sha256:
        raise ValueError("original clip no longer matches its recorded SHA-256")
    out_dir = Path(original.file_path).parent
    stem = f"clip-{original.id}-redacted-{uuid.uuid4().hex[:8]}"
    out = out_dir / f"{stem}.mp4"
    graph, label = filter_graph(regions, mode)
    cmd = ["ffmpeg", "-nostdin", "-v", "error", "-y", "-i", str(Path(original.file_path).resolve()),
           "-filter_complex", graph, "-map", f"[{label}]", "-an", "-c:v", ENCODER["codec"], "-preset", ENCODER["preset"],
           "-crf", str(ENCODER["crf"]), "-pix_fmt", ENCODER["pix_fmt"], "-movflags", "+faststart", str(out.resolve())]
    r = subprocess.run(cmd, capture_output=True, text=True, timeout=max(120, int((original.duration_seconds or 60) * 4)))
    if r.returncode != 0 or not out.exists():
        out.unlink(missing_ok=True)
        raise ValueError("redaction failed")
    derivation = {"kind": "redaction", "mode": mode, "reason": reason,
                  "regions": [r.__dict__ for r in regions], "coordinates": "fractions of frame width/height",
                  "encoder": ENCODER, "audio": "removed", "original_clip_id": original.id,
                  "original_sha256": original.sha256, "created_at_utc": utcnow().isoformat()}
    clip = SavedClip(organisation_id=original.organisation_id, camera_id=original.camera_id, start_at=original.start_at,
                     end_at=original.end_at, file_path=str(out), sha256=sha256_file(out), size_bytes=out.stat().st_size,
                     status="ready", derived_from_clip_id=original.id, is_redacted=True, derivation=derivation,
                     duration_seconds=original.duration_seconds, transaction_id=original.transaction_id,
                     exception_event_id=original.exception_event_id,
                     title=title or f"REDACTED copy of {original.title or f'clip {original.id}'}",
                     retain_until=original.retain_until, created_by=user_id)
    manifest = {"manifest_version": 1, "derivative": True,
                "warning": "REDACTED DERIVATIVE - re-encoded with regions obscured. This is NOT original footage.",
                "file": out.name, "sha256": clip.sha256, "size_bytes": clip.size_bytes, "derivation": derivation,
                "window": {"start_utc": original.start_at.isoformat(), "end_utc": original.end_at.isoformat()}}
    man = out_dir / f"{stem}.manifest.json"
    man.write_text(json.dumps(manifest, indent=2, sort_keys=True))
    clip.manifest_path, clip.manifest_sha256 = str(man), sha256_file(man)
    return clip
