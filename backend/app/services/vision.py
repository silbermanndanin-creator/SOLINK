"""On-premises video analytics: motion index, anonymous person/vehicle detection, zone counts and alerts.

Everything runs locally on recorded segments; no video leaves the host. The analysis is deliberately anonymous:
- detections are kept only as counts per zone and minute, presence episodes, and line-crossing totals;
- the short-lived tracker that counts line crossings keeps positions in memory for a few seconds within one segment and
  stores nothing about individuals;
- no faces are recognised, no appearance features or embeddings are computed, and nothing links people across cameras.
Faces are only *detected* (YuNet) so they can be blurred in thumbnails and redacted clips.
"""
from __future__ import annotations

import hashlib
import json
import logging
import subprocess
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from zoneinfo import ZoneInfo

import numpy as np
from sqlalchemy import and_, or_, select, update
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.core.timeutil import utcnow
from app.models import (AnalyticsSample, Camera, CameraZone, Location, MotionIndex, VideoEvent, VideoSegment)

log = logging.getLogger(__name__)

ANALYSIS_VERSION = 1
CLAIMED = -1                # analysis_version while a worker holds the segment
CLAIM_TIMEOUT = timedelta(minutes=30)
GRID_W, GRID_H = 16, 9      # motion grid cells
MOTION_W, MOTION_H = 160, 90
MOTION_PIXEL_DELTA = 18     # grey-level change counted as motion
MOTION_CELL_FRACTION = 0.02 # fraction of a cell's pixels that must change
EPISODE_GAP_S = 10          # presence gaps shorter than this are merged
DETECT_HEARTBEAT_S = 30     # run the detector at least this often even without motion
TRACK_TTL_S = 3.0
PERSON = 0
VEHICLES = {2: "car", 3: "motorcycle", 5: "bus", 7: "truck"}
ZONE_TYPES = ("occupancy", "queue", "after_hours", "counting_line", "table", "bin")
# Dirty-table timing (experimental). A table zone is compared with a reference picture of it clean, only while nobody is
# at it. Nothing about people is stored: a person only makes the table "busy" (not judged) for that moment.
TABLE_W = 128                  # reference/compare width in pixels (height follows the table's shape)
TABLE_PIXEL_DELTA = 30         # grey-level difference (after brightness normalisation) that counts as changed
TABLE_DIRTY_FRACTION = 0.04    # share of the table that must differ from the clean picture to count as not clean
TABLE_MIN_DIRTY_S = 20         # not clean this long, with nobody at the table, before an episode starts
TABLE_MIN_CLEAN_S = 10         # back to clean this long before the episode ends as "cleared"
TABLE_REOCCUPIED_S = 120       # people at a not-cleaned table this long: the episode ends as "reoccupied"
TABLE_CONTINUE_S = 300         # an open episode continues into the next recording if that starts within this gap
# Bin (experimental): the zone is the bin's lid and the floor just around it, compared with a picture of it tidy.
# A lidded bin's fill level can't be seen; rubbish on or around it, or the lid pushed open, can.
BIN_CHANGED_FRACTION = 0.05    # share of the bin area that must differ from the tidy picture
BIN_MIN_S = 180                # not tidy this long, with nobody at the bin, before it counts as overflowing
BIN_MIN_TIDY_S = 15            # tidy again this long before the episode ends as "tidied"
BIN_SERVICE_S = 30             # someone at the bin at least this long counts as a likely bag change
BIN_SERVICE_OVERLAP = 0.25     # ...when their box covers at least this share of the bin area (passers-by cover less)
BIN_SERVICE_GAP_S = 5          # missed detections shorter than this don't split a visit

# Pinned models. Fetched by scripts/fetch-models.sh; verified by SHA-256 before use.
MODELS: dict[str, dict] = {
    "yolox_nano": {"file": "yolox_nano.onnx", "input": 416, "licence": "Apache-2.0",
                   "sha256": "c789161ed43c8269fcd4e67c67eeeb4e80c622da2eb296a20bc6007bd18a0b7d",
                   "url": "https://github.com/Megvii-BaseDetection/YOLOX/releases/download/0.1.1rc0/yolox_nano.onnx"},
    "yolox_tiny": {"file": "yolox_tiny.onnx", "input": 416, "licence": "Apache-2.0",
                   "sha256": "427cc366d34e27ff7a03e2899b5e3671425c262ea2291f88bb942bc1cc70b0f7",
                   "url": "https://github.com/Megvii-BaseDetection/YOLOX/releases/download/0.1.1rc0/yolox_tiny.onnx"},
    "yolox_s": {"file": "yolox_s.onnx", "input": 640, "licence": "Apache-2.0",
                "sha256": "c5c2d13e59ae883e6af3b45daea64af4833a4951c92d116ec270d9ddbe998063",
                "url": "https://github.com/Megvii-BaseDetection/YOLOX/releases/download/0.1.1rc0/yolox_s.onnx"},
    "yunet": {"file": "face_detection_yunet_2023mar.onnx", "licence": "MIT",
              "sha256": "8f2383e4dd3cfbb4553ea8718107fc0423210dc964f9f4280604804ed2552fa4",
              "url": "https://media.githubusercontent.com/media/opencv/opencv_zoo/main/models/face_detection_yunet/"
                     "face_detection_yunet_2023mar.onnx"},
}

# Test-only asset: a sample photo from the OpenCV repository, used by tests/test_analytics.py. Never shipped.
TEST_ASSETS: dict[str, dict] = {
    "test_image": {"file": "test_person.jpg", "licence": "test use only (OpenCV sample data)",
                   "sha256": "1d570e49654e84c7a943918537bd9e5e1ef82920152e147c834006e235be97c9",
                   "url": "https://raw.githubusercontent.com/opencv/opencv/4.x/samples/data/messi5.jpg"},
}
DEFAULT_FETCH = ("yolox_tiny", "yunet")

_verified: dict[str, tuple[float, int]] = {}


def fetch_models(names: list[str] | None = None, *, directory: Path | None = None) -> dict[str, str]:
    """Download pinned models (and optional test assets), verifying SHA-256 before installing them."""
    import httpx
    d = (directory or get_settings().models_dir).resolve()
    d.mkdir(parents=True, exist_ok=True)
    out: dict[str, str] = {}
    for name in names or DEFAULT_FETCH:
        spec = MODELS.get(name) or TEST_ASSETS.get(name)
        if spec is None:
            raise ValueError(f"unknown model {name}")
        target = d / spec["file"]
        if target.is_file() and hashlib.sha256(target.read_bytes()).hexdigest() == spec["sha256"]:
            out[name] = "present"
            continue
        part = target.with_suffix(target.suffix + ".part")
        h = hashlib.sha256()
        with httpx.stream("GET", spec["url"], follow_redirects=True, timeout=httpx.Timeout(30, read=300)) as r:
            r.raise_for_status()
            with part.open("wb") as f:
                for chunk in r.iter_bytes(1 << 20):
                    h.update(chunk)
                    f.write(chunk)
        if h.hexdigest() != spec["sha256"]:
            part.unlink(missing_ok=True)
            raise ValueError(f"{name}: SHA-256 mismatch, not installed")
        part.replace(target)
        out[name] = "downloaded"
    return out


class AnalyticsUnavailable(RuntimeError):
    pass


def model_path(name: str) -> Path | None:
    """Path of a model whose file matches its pinned SHA-256, else None."""
    spec = MODELS[name]
    p = (get_settings().models_dir / spec["file"]).resolve()
    if not p.is_file():
        return None
    st = p.stat()
    key = (st.st_mtime, st.st_size)
    if _verified.get(str(p)) != key:
        h = hashlib.sha256()
        with p.open("rb") as f:
            for chunk in iter(lambda: f.read(1 << 20), b""):
                h.update(chunk)
        if h.hexdigest() != spec["sha256"]:
            log.error("model %s failed its SHA-256 check; ignoring it", spec["file"])
            return None
        _verified[str(p)] = key
    return p


def runtime_status() -> dict:
    try:
        import cv2  # noqa: F401
        import onnxruntime  # noqa: F401
        libs = True
    except ImportError:
        libs = False
    det = get_settings().analytics_detector
    return {"libraries": libs, "detector": det, "detector_ready": libs and det in MODELS and model_path(det) is not None,
            "face_detector_ready": libs and model_path("yunet") is not None,
            "sample_fps": get_settings().analytics_sample_fps,
            "models": {k: {"licence": v["licence"], "present": model_path(k) is not None} for k, v in MODELS.items()}}


# ---------------------------------------------------------------- geometry

def point_in_polygon(x: float, y: float, poly: list[list[float]]) -> bool:
    inside = False
    n = len(poly)
    for i in range(n):
        x1, y1 = poly[i]
        x2, y2 = poly[(i + 1) % n]
        if (y1 > y) != (y2 > y) and x < (x2 - x1) * (y - y1) / (y2 - y1) + x1:
            inside = not inside
    return inside


def _cross(ax, ay, bx, by, px, py) -> float:
    return (bx - ax) * (py - ay) - (by - ay) * (px - ax)


def segments_intersect(p1, p2, a, b) -> bool:
    d1 = _cross(*a, *b, *p1)
    d2 = _cross(*a, *b, *p2)
    d3 = _cross(*p1, *p2, *a)
    d4 = _cross(*p1, *p2, *b)
    return (d1 > 0) != (d2 > 0) and d1 != 0 and d2 != 0 and (d3 > 0) != (d4 > 0)


def line_side(a, b, p) -> str:
    """'left' or 'right' of the arrow a→b as seen on screen (y grows downward)."""
    return "left" if _cross(*a, *b, *p) < 0 else "right"


# ---------------------------------------------------------------- detection

@dataclass
class Det:
    kind: str           # person | vehicle
    label: str
    conf: float
    box: tuple[float, float, float, float]  # x1, y1, x2, y2 normalised 0..1

    @property
    def foot(self) -> tuple[float, float]:
        return ((self.box[0] + self.box[2]) / 2, self.box[3])


class Detector:
    """YOLOX (Apache-2.0) via ONNX Runtime on CPU. Returns persons and vehicles only."""

    def __init__(self, name: str):
        import onnxruntime as ort
        path = model_path(name)
        if path is None:
            raise AnalyticsUnavailable(f"detector model {name} is missing or failed verification")
        opts = ort.SessionOptions()
        opts.intra_op_num_threads = max(1, get_settings().analytics_threads)
        self.session = ort.InferenceSession(str(path), sess_options=opts, providers=["CPUExecutionProvider"])
        self.input = self.session.get_inputs()[0].name
        self.size = MODELS[name]["input"]
        self.name = name
        grids, strides = [], []
        for s in (8, 16, 32):
            n = self.size // s
            xv, yv = np.meshgrid(np.arange(n), np.arange(n))
            grids.append(np.stack((xv, yv), 2).reshape(-1, 2))
            strides.append(np.full((n * n, 1), s))
        self.grid = np.concatenate(grids).astype(np.float32)
        self.stride = np.concatenate(strides).astype(np.float32)

    def detect(self, frame: np.ndarray, min_conf: float = 0.4, vehicles: bool = True) -> list[Det]:
        import cv2
        h, w = frame.shape[:2]
        r = min(self.size / h, self.size / w)
        pad = np.full((self.size, self.size, 3), 114, np.uint8)
        nh, nw = int(round(h * r)), int(round(w * r))
        pad[:nh, :nw] = cv2.resize(frame, (nw, nh), interpolation=cv2.INTER_LINEAR)
        out = self.session.run(None, {self.input: pad.transpose(2, 0, 1)[None].astype(np.float32)})[0][0]
        xy = (out[:, :2] + self.grid) * self.stride
        wh = np.exp(out[:, 2:4]) * self.stride
        scores = out[:, 4:5] * out[:, 5:]
        cls = scores.argmax(1)
        conf = scores.max(1)
        wanted = (cls == PERSON) | (np.isin(cls, list(VEHICLES)) if vehicles else False)
        keep = (conf >= min_conf) & wanted
        if not keep.any():
            return []
        xy, wh, cls, conf = xy[keep] / r, wh[keep] / r, cls[keep], conf[keep]
        boxes = np.concatenate([xy - wh / 2, wh], 1)
        out_dets: list[Det] = []
        for group in ("person", "vehicle"):
            m = (cls == PERSON) if group == "person" else (cls != PERSON)
            if not m.any():
                continue
            idx = cv2.dnn.NMSBoxes(boxes[m].tolist(), conf[m].tolist(), min_conf, 0.45)
            for i in np.array(idx).reshape(-1):
                x, y, bw, bh = boxes[m][i]
                c = int(cls[m][i])
                out_dets.append(Det(group, "person" if c == PERSON else VEHICLES[c], float(conf[m][i]),
                                    (max(0.0, x / w), max(0.0, y / h), min(1.0, (x + bw) / w), min(1.0, (y + bh) / h))))
        return out_dets


class FaceDetector:
    """YuNet (MIT) face *detection* for blurring. It finds face boxes; it does not identify anyone."""

    def __init__(self, threshold: float = 0.6):
        import cv2
        try:
            cv2.utils.logging.setLogLevel(cv2.utils.logging.LOG_LEVEL_ERROR)
        except AttributeError:
            pass
        path = model_path("yunet")
        if path is None:
            raise AnalyticsUnavailable("face detection model is missing or failed verification")
        self.det = cv2.FaceDetectorYN.create(str(path), "", (320, 320), threshold, 0.3, 5000)
        self.threshold = threshold

    def detect(self, frame: np.ndarray) -> list[tuple[int, int, int, int]]:
        h, w = frame.shape[:2]
        self.det.setInputSize((w, h))
        _, faces = self.det.detect(frame)
        if faces is None:
            return []
        return [(int(f[0]), int(f[1]), int(f[2]), int(f[3])) for f in faces]


_cache: dict[str, object] = {}


def get_detector() -> Detector:
    name = get_settings().analytics_detector
    if name not in MODELS or name == "yunet":
        raise AnalyticsUnavailable(f"unknown detector {name}")
    if name not in _cache:
        _cache[name] = Detector(name)
    return _cache[name]  # type: ignore[return-value]


def get_face_detector() -> FaceDetector:
    if "yunet" not in _cache:
        _cache["yunet"] = FaceDetector()
    return _cache["yunet"]  # type: ignore[return-value]


def blur_boxes(frame: np.ndarray, boxes: list[tuple[int, int, int, int]], grow: float = 0.25) -> np.ndarray:
    """Heavy pixelate + blur inside each (x, y, w, h) box, enlarged by `grow` on each side."""
    import cv2
    h, w = frame.shape[:2]
    for x, y, bw, bh in boxes:
        x1, y1 = max(0, int(x - bw * grow)), max(0, int(y - bh * grow))
        x2, y2 = min(w, int(x + bw * (1 + grow))), min(h, int(y + bh * (1 + grow)))
        if x2 - x1 < 2 or y2 - y1 < 2:
            continue
        roi = frame[y1:y2, x1:x2]
        small = cv2.resize(roi, (max(1, (x2 - x1) // 12), max(1, (y2 - y1) // 12)), interpolation=cv2.INTER_AREA)
        frame[y1:y2, x1:x2] = cv2.GaussianBlur(cv2.resize(small, (x2 - x1, y2 - y1), interpolation=cv2.INTER_NEAREST),
                                               (0, 0), 3)
    return frame


# ---------------------------------------------------------------- frames

def probe_size(path: Path) -> tuple[int, int]:
    out = subprocess.run(["ffprobe", "-v", "error", "-select_streams", "v:0", "-show_entries", "stream=width,height",
                          "-of", "json", str(path)], capture_output=True, text=True, timeout=60, check=True).stdout
    s = json.loads(out)["streams"][0]
    return int(s["width"]), int(s["height"])


def sample_frames(path: Path, fps: float, width: int = 640):
    """Yield (offset_seconds, BGR frame) sampled at `fps` from a recording (scaled to `width`)."""
    sw, sh = probe_size(path)
    w = min(width, sw) // 2 * 2
    h = max(2, int(round(sh * w / sw / 2)) * 2)
    proc = subprocess.Popen(["ffmpeg", "-nostdin", "-v", "error", "-i", str(path), "-an", "-vf",
                             f"fps={fps},scale={w}:{h}", "-f", "rawvideo", "-pix_fmt", "bgr24", "-"],
                            stdout=subprocess.PIPE, stderr=subprocess.DEVNULL)
    size = w * h * 3
    i = 0
    try:
        while True:
            buf = proc.stdout.read(size)
            if len(buf) < size:
                break
            yield i / fps, np.frombuffer(buf, np.uint8).reshape(h, w, 3).copy()
            i += 1
    finally:
        proc.stdout.close()
        proc.kill()
        proc.wait()


class MotionGrid:
    def __init__(self):
        self.prev: np.ndarray | None = None

    def update(self, frame: np.ndarray) -> np.ndarray:
        import cv2
        g = cv2.GaussianBlur(cv2.resize(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY), (MOTION_W, MOTION_H),
                                        interpolation=cv2.INTER_AREA), (5, 5), 0)
        if self.prev is None:
            self.prev = g
            return np.zeros((GRID_H, GRID_W), bool)
        mask = cv2.absdiff(g, self.prev) > MOTION_PIXEL_DELTA
        self.prev = g
        cells = mask.reshape(GRID_H, MOTION_H // GRID_H, GRID_W, MOTION_W // GRID_W).mean(axis=(1, 3))
        return cells > MOTION_CELL_FRACTION


def region_cells(region: dict) -> np.ndarray:
    """Boolean grid of the cells a normalised rectangle {x, y, w, h} touches."""
    m = np.zeros((GRID_H, GRID_W), bool)
    x1 = int(np.floor(region["x"] * GRID_W))
    y1 = int(np.floor(region["y"] * GRID_H))
    x2 = int(np.ceil((region["x"] + region["w"]) * GRID_W))
    y2 = int(np.ceil((region["y"] + region["h"]) * GRID_H))
    m[max(0, y1):min(GRID_H, y2), max(0, x1):min(GRID_W, x2)] = True
    return m


def motion_bits(row: MotionIndex) -> np.ndarray:
    n = len(row.sample_offsets_ms)
    return np.unpackbits(np.frombuffer(row.bits, np.uint8), count=n * row.grid_h * row.grid_w).astype(bool) \
        .reshape(n, row.grid_h, row.grid_w)


# ---------------------------------------------------------------- tracking (ephemeral, single camera)

@dataclass
class _Track:
    x: float
    y: float
    h: float
    t: float


class LineCounter:
    """Counts people crossing counting lines with a greedy nearest-neighbour tracker.

    Track positions live only in memory for TRACK_TTL_S seconds; nothing about a track is stored."""

    def __init__(self, lines: dict[int, dict]):
        self.lines = lines  # zone_id -> {"a": (x,y), "b": (x,y), "in_side": "left"|"right"}
        self.tracks: list[_Track] = []

    def update(self, t: float, people: list[Det]) -> list[tuple[int, str]]:
        self.tracks = [tr for tr in self.tracks if t - tr.t <= TRACK_TTL_S]
        crossings: list[tuple[int, str]] = []
        free = list(range(len(self.tracks)))
        new: list[_Track] = []
        for d in sorted(people, key=lambda d: -d.conf):
            fx, fy = d.foot
            bh = max(0.02, d.box[3] - d.box[1])
            best, best_d = None, None
            for i in free:
                tr = self.tracks[i]
                dist = ((tr.x - fx) ** 2 + (tr.y - fy) ** 2) ** 0.5
                if dist <= 0.8 * max(bh, tr.h) and (best_d is None or dist < best_d):
                    best, best_d = i, dist
            if best is not None:
                free.remove(best)
                tr = self.tracks[best]
                for zid, ln in self.lines.items():
                    if segments_intersect((tr.x, tr.y), (fx, fy), ln["a"], ln["b"]):
                        side = line_side(ln["a"], ln["b"], (fx, fy))
                        crossings.append((zid, "entry" if side == ln.get("in_side", "right") else "exit"))
                tr.x, tr.y, tr.h, tr.t = fx, fy, bh, t
            else:
                new.append(_Track(fx, fy, bh, t))
        self.tracks.extend(new)
        return crossings


# ---------------------------------------------------------------- dirty tables (experimental)

def _poly_px(poly: list[list[float]], w: int, h: int) -> tuple[int, int, int, int]:
    xs = [p[0] * w for p in poly]
    ys = [p[1] * h for p in poly]
    x1, y1 = max(0, int(min(xs))), max(0, int(min(ys)))
    x2, y2 = min(w, int(np.ceil(max(xs)))), min(h, int(np.ceil(max(ys))))
    return x1, y1, max(x1 + 2, x2), max(y1 + 2, y2)


def table_crop(frame: np.ndarray, poly: list[list[float]]) -> tuple[np.ndarray, np.ndarray]:
    """The table's bounding box as a small grey image, and a mask of the table polygon inside it."""
    import cv2
    h, w = frame.shape[:2]
    x1, y1, x2, y2 = _poly_px(poly, w, h)
    th = max(8, int(round(TABLE_W * (y2 - y1) / max(1, x2 - x1))))
    grey = cv2.resize(cv2.cvtColor(frame[y1:y2, x1:x2], cv2.COLOR_BGR2GRAY), (TABLE_W, th), interpolation=cv2.INTER_AREA)
    mask = np.zeros((th, TABLE_W), np.uint8)
    pts = np.array([[(p[0] * w - x1) / max(1, x2 - x1) * TABLE_W, (p[1] * h - y1) / max(1, y2 - y1) * th] for p in poly],
                   np.int32)
    cv2.fillPoly(mask, [pts], 1)
    return grey, mask.astype(bool)


def table_changed_fraction(grey: np.ndarray, ref: np.ndarray, mask: np.ndarray) -> float:
    """Share of the table that differs from its clean reference, after evening out overall brightness."""
    import cv2
    if grey.shape != ref.shape or not mask.any():
        return 1.0
    a = cv2.GaussianBlur(grey, (5, 5), 0).astype(np.float32)
    b = cv2.GaussianBlur(ref, (5, 5), 0).astype(np.float32)
    a -= a[mask].mean()
    b -= b[mask].mean()
    return float((np.abs(a - b)[mask] > TABLE_PIXEL_DELTA).mean())


def person_at_table(people: list["Det"], poly: list[list[float]]) -> bool:
    """Someone overlaps the table (sitting, standing at it or clearing it): the table is not judged at that moment."""
    xs, ys = [p[0] for p in poly], [p[1] for p in poly]
    tx1, ty1, tx2, ty2 = min(xs), min(ys), max(xs), max(ys)
    area = max(1e-6, (tx2 - tx1) * (ty2 - ty1))
    for d in people:
        ix = max(0.0, min(tx2, d.box[2]) - max(tx1, d.box[0]))
        iy = max(0.0, min(ty2, d.box[3]) - max(ty1, d.box[1]))
        if ix * iy >= 0.05 * area:
            return True
    return False


@dataclass
class TableEpisode:
    start: float
    end: float
    outcome: str            # cleared | reoccupied | open (still not clean at the end of the recording)
    continues: bool = False  # carried over from an open episode of the previous recording
    max_changed: float = 0.0


class TableWatcher:
    """Times how long a table stays not clean after people leave it, until it is cleared (or people sit down again).

    Inputs per sample: whether someone is at the table, and (when nobody is) whether it differs from the clean picture."""

    def __init__(self, open_episode: bool = False, *, threshold: float | None = None, min_dirty_s: float | None = None,
                 min_clean_s: float | None = None, reoccupied_s: float | None = -1.0):
        self.threshold = TABLE_DIRTY_FRACTION if threshold is None else threshold
        self.min_dirty_s = TABLE_MIN_DIRTY_S if min_dirty_s is None else min_dirty_s
        self.min_clean_s = TABLE_MIN_CLEAN_S if min_clean_s is None else min_clean_s
        self.reoccupied_s = TABLE_REOCCUPIED_S if reoccupied_s == -1.0 else reoccupied_s  # None: never
        self.episodes: list[TableEpisode] = []
        self.cur: TableEpisode | None = TableEpisode(0.0, 0.0, "open", continues=True) if open_episode else None
        self.dirty_since: float | None = None
        self.clean_since: float | None = None
        self.busy_since: float | None = None
        self.cleared_label = "cleared"

    def update(self, t: float, busy: bool, changed: float | None) -> None:
        dirty = changed is not None and changed >= self.threshold
        if busy:
            self.busy_since = t if self.busy_since is None else self.busy_since
            self.clean_since = None
            if self.cur is None:
                self.dirty_since = None  # a table in use is not "left dirty"
            elif self.reoccupied_s is not None and t - self.busy_since >= self.reoccupied_s:
                self._close(self.busy_since, "reoccupied")
            return
        self.busy_since = None
        if self.cur is None:
            if dirty:
                self.dirty_since = t if self.dirty_since is None else self.dirty_since
                if t - self.dirty_since >= self.min_dirty_s:
                    self.cur = TableEpisode(self.dirty_since, t, "open", max_changed=changed or 0.0)
            else:
                self.dirty_since = None
            return
        self.cur.end = t
        if dirty:
            self.clean_since = None
            self.cur.max_changed = max(self.cur.max_changed, changed or 0.0)
        else:
            self.clean_since = t if self.clean_since is None else self.clean_since
            if t - self.clean_since >= self.min_clean_s:
                self._close(self.clean_since, self.cleared_label)

    def _close(self, at: float, outcome: str) -> None:
        self.cur.end, self.cur.outcome = max(self.cur.start, at), outcome
        self.episodes.append(self.cur)
        self.cur, self.dirty_since, self.clean_since, self.busy_since = None, None, None, None

    def finish(self, t: float) -> list[TableEpisode]:
        if self.cur is not None:
            self.cur.end = max(self.cur.end, t)
            self.episodes.append(self.cur)
            self.cur = None
        return self.episodes


def overlap_share(people: list["Det"], poly: list[list[float]]) -> float:
    """The largest share of the zone's bounding box covered by one person's box."""
    xs, ys = [p[0] for p in poly], [p[1] for p in poly]
    tx1, ty1, tx2, ty2 = min(xs), min(ys), max(xs), max(ys)
    area = max(1e-6, (tx2 - tx1) * (ty2 - ty1))
    best = 0.0
    for d in people:
        ix = max(0.0, min(tx2, d.box[2]) - max(tx1, d.box[0]))
        iy = max(0.0, min(ty2, d.box[3]) - max(ty1, d.box[1]))
        best = max(best, ix * iy / area)
    return best


@dataclass
class BinVisit:
    start: float
    end: float


class BinWatcher:
    """Overflow episodes (not tidy for a while with nobody there, until tidied) and likely bag changes (someone at the
    bin for at least BIN_SERVICE_S). Visits are anonymous time spans; nothing about the person is kept."""

    def __init__(self, open_episode: bool = False):
        self.tidy = TableWatcher(open_episode, threshold=BIN_CHANGED_FRACTION, min_dirty_s=BIN_MIN_S,
                                 min_clean_s=BIN_MIN_TIDY_S, reoccupied_s=None)
        self.tidy.cleared_label = "tidied"
        self.visits: list[BinVisit] = []
        self.v_start: float | None = None
        self.v_last: float | None = None

    def update(self, t: float, near: bool, at: bool, changed: float | None) -> None:
        self.tidy.update(t, near, changed)
        if at:
            if self.v_start is None or t - self.v_last > BIN_SERVICE_GAP_S:
                self._end_visit()
                self.v_start = t
            self.v_last = t
        elif self.v_start is not None and t - self.v_last > BIN_SERVICE_GAP_S:
            self._end_visit()

    def _end_visit(self) -> None:
        if self.v_start is not None and self.v_last - self.v_start >= BIN_SERVICE_S:
            self.visits.append(BinVisit(self.v_start, self.v_last))
        self.v_start = self.v_last = None

    def finish(self, t: float) -> tuple[list[TableEpisode], list[BinVisit]]:
        self._end_visit()
        return self.tidy.finish(t), self.visits


# ---------------------------------------------------------------- trading hours

WEEKDAYS = ("mon", "tue", "wed", "thu", "fri", "sat", "sun")


def outside_hours(loc: Location, at: datetime) -> bool:
    """True when the location is closed at `at` per its trading hours. No hours configured → never 'after hours'."""
    hours = loc.trading_hours or {}
    if not hours:
        return False
    local = at.astimezone(ZoneInfo(loc.timezone))
    hm = local.strftime("%H:%M")
    for start, end in hours.get(WEEKDAYS[local.weekday()], []):
        if end > start and start <= hm < end:
            return False
        if end <= start and (hm >= start or hm < end):
            return False
    # a span from yesterday that runs past midnight
    for start, end in hours.get(WEEKDAYS[(local.weekday() - 1) % 7], []):
        if end <= start and hm < end:
            return False
    return True


# ---------------------------------------------------------------- segment analysis

@dataclass
class _Episode:
    start: float
    end: float
    max_count: int
    conf: float
    thumb: str | None = None


@dataclass
class _Acc:
    buckets: dict = field(default_factory=dict)  # (zone_key, minute) -> dict
    episodes: dict = field(default_factory=dict)  # (type, zone_key) -> list[_Episode]


def camera_settings(cam: Camera) -> dict:
    c = cam.analytics_config or {}
    return {"detect_people": c.get("detect_people", True), "detect_vehicles": c.get("detect_vehicles", False),
            "min_confidence": float(c.get("min_confidence", 0.45)), "motion": c.get("motion", True),
            "after_hours_alerts": c.get("after_hours_alerts", True)}


def _zone_dict(z: CameraZone) -> dict:
    return {"id": z.id, "type": z.zone_type, "polygon": z.polygon, "config": z.config or {}}


def analyse_file(path: Path, *, start_at: datetime, zones: list[dict], settings: dict, loc: Location | None,
                 detector: Detector | None, faces: FaceDetector | None = None, thumb_dir: Path | None = None,
                 open_tables: set[int] | None = None) -> dict:
    """Pure analysis of one recording. Returns motion grid, per-minute buckets and presence episodes."""
    import cv2
    fps = get_settings().analytics_sample_fps
    polys = {z["id"]: z for z in zones if z["type"] in ("occupancy", "queue", "after_hours") and len(z["polygon"]) >= 3}
    lines = {z["id"]: {"a": tuple(z["polygon"][0]), "b": tuple(z["polygon"][1]),
                       "in_side": z["config"].get("in_side", "right")}
             for z in zones if z["type"] == "counting_line" and len(z["polygon"]) == 2}
    ah_zones = [zid for zid, z in polys.items() if z["type"] == "after_hours"]
    tables = {z["id"]: z for z in zones if z["type"] == "table" and len(z["polygon"]) >= 3
              and z.get("reference") is not None and detector is not None and settings["detect_people"]}
    watchers = {zid: TableWatcher(zid in (open_tables or set())) for zid in tables}
    bins = {z["id"]: z for z in zones if z["type"] == "bin" and len(z["polygon"]) >= 3
            and z.get("reference") is not None and detector is not None and settings["detect_people"]}
    bin_watchers = {zid: BinWatcher(zid in (open_tables or set())) for zid in bins}
    last_people: list[Det] = []
    counter = LineCounter(lines)
    motion = MotionGrid()
    grids: list[np.ndarray] = []
    offsets: list[int] = []
    acc = _Acc()
    last_det_t = -1e9
    last_people_t = -1e9
    use_det = detector is not None and (settings["detect_people"] or settings["detect_vehicles"])

    def bucket(key: int, t: float) -> dict:
        minute = (start_at + timedelta(seconds=t)).replace(second=0, microsecond=0)
        return acc.buckets.setdefault((key, minute), {"samples": 0, "people_sum": 0, "people_max": 0,
                                                      "vehicles_max": 0, "entries": 0, "exits": 0})

    def presence(kind: str, key: int, t: float, count: int, conf: float, frame=None, people=None) -> None:
        eps = acc.episodes.setdefault((kind, key), [])
        if count <= 0:
            return
        if eps and t - eps[-1].end <= EPISODE_GAP_S:
            e = eps[-1]
            e.end, e.max_count, e.conf = t, max(e.max_count, count), max(e.conf, conf)
        else:
            e = _Episode(t, t, count, conf)
            eps.append(e)
            if kind == "after_hours_person" and frame is not None and thumb_dir is not None:
                e.thumb = _thumbnail(frame, people or [], faces, thumb_dir)

    for t, frame in sample_frames(path, fps):
        cells = motion.update(frame)
        grids.append(cells)
        offsets.append(int(round(t * 1000)))
        dets: list[Det] = []
        if use_det and (cells.any() or t - last_people_t <= EPISODE_GAP_S or t - last_det_t >= DETECT_HEARTBEAT_S):
            dets = detector.detect(frame, settings["min_confidence"], vehicles=settings["detect_vehicles"])
            last_det_t = t
        ran = bool(dets) or (use_det and last_det_t == t)
        people = [d for d in dets if d.kind == "person" and settings["detect_people"]]
        vehicles = [d for d in dets if d.kind == "vehicle"]
        if ran:
            last_people = people
        for zid, z in tables.items():
            # without a fresh detection, the last people seen stand in (the detector re-runs on any motion)
            busy = person_at_table(people if ran else last_people, z["polygon"])
            changed = None if busy else table_changed_fraction(*_table_pair(frame, z))
            watchers[zid].update(t, busy, changed)
        for zid, z in bins.items():
            seen = people if ran else last_people
            near = person_at_table(seen, z["polygon"])
            at = overlap_share(seen, z["polygon"]) >= BIN_SERVICE_OVERLAP
            changed = None if near else table_changed_fraction(*_table_pair(frame, z))
            bin_watchers[zid].update(t, near, at, changed)
        if people:
            last_people_t = t
        pconf = max((d.conf for d in people), default=0.0)
        whole = bucket(0, t)
        whole["samples"] += 1
        whole["people_sum"] += len(people)
        whole["people_max"] = max(whole["people_max"], len(people))
        whole["vehicles_max"] = max(whole["vehicles_max"], len(vehicles))
        presence("person", 0, t, len(people), pconf)
        presence("vehicle", 0, t, len(vehicles), max((d.conf for d in vehicles), default=0.0))
        closed = loc is not None and settings["after_hours_alerts"] and outside_hours(loc, start_at + timedelta(seconds=t))
        for zid, z in polys.items():
            inside = [d for d in people if point_in_polygon(*d.foot, z["polygon"])]
            b = bucket(zid, t)
            b["samples"] += 1
            b["people_sum"] += len(inside)
            b["people_max"] = max(b["people_max"], len(inside))
            b["vehicles_max"] = max(b["vehicles_max"], sum(point_in_polygon(*d.foot, z["polygon"]) for d in vehicles))
            presence("person", zid, t, len(inside), max((d.conf for d in inside), default=0.0))
            if closed and zid in ah_zones:
                presence("after_hours_person", zid, t, len(inside), max((d.conf for d in inside), default=0.0),
                         frame, people)
        if closed and not ah_zones:  # no after-hours zone drawn: the whole frame counts
            presence("after_hours_person", 0, t, len(people), pconf, frame, people)
        for zid, direction in counter.update(t, people):
            bucket(zid, t)["entries" if direction == "entry" else "exits"] += 1
    if lines:  # make sure line zones have rows even without crossings
        for zid in lines:
            for (key, minute), b in list(acc.buckets.items()):
                if key == 0:
                    acc.buckets.setdefault((zid, minute), {"samples": b["samples"], "people_sum": 0, "people_max": 0,
                                                           "vehicles_max": 0, "entries": 0, "exits": 0})
    grid = np.array(grids, bool) if grids else np.zeros((0, GRID_H, GRID_W), bool)
    last_t = offsets[-1] / 1000 if offsets else 0.0
    return {"offsets_ms": offsets, "grid": grid, "buckets": acc.buckets, "episodes": acc.episodes,
            "frames": len(offsets), "detector": detector.name if detector else None,
            "tables": {zid: w.finish(last_t) for zid, w in watchers.items()},
            "bins": {zid: w.finish(last_t) for zid, w in bin_watchers.items()}}


def _table_pair(frame: np.ndarray, z: dict) -> tuple[np.ndarray, np.ndarray, np.ndarray]:
    grey, mask = table_crop(frame, z["polygon"])
    return grey, z["reference"], mask


def table_reference_path(cam: Camera, zone_id: int) -> Path:
    return get_settings().data_dir.resolve() / "analytics" / str(cam.organisation_id) / str(cam.id) / f"table_{zone_id}.png"


def load_table_reference(path: str | None) -> np.ndarray | None:
    import cv2
    if not path or not Path(path).is_file():
        return None
    return cv2.imread(path, cv2.IMREAD_GRAYSCALE)


def latest_frame(path: Path) -> np.ndarray | None:
    """The last sampled frame of a recording, at analysis size."""
    frame = None
    for _, f in sample_frames(path, 1.0):
        frame = f
    return frame


def _thumbnail(frame: np.ndarray, people: list[Det], faces: FaceDetector | None, thumb_dir: Path) -> str:
    """Save a small JPEG for verifying an alert, with faces and heads blurred."""
    import cv2
    img = frame.copy()
    h, w = img.shape[:2]
    boxes = faces.detect(img) if faces else []
    # also blur the top of every person box, so a missed face is still obscured
    for d in people:
        x1, y1, x2, y2 = d.box[0] * w, d.box[1] * h, d.box[2] * w, d.box[3] * h
        boxes.append((int(x1), int(y1), int(x2 - x1), int((y2 - y1) * 0.28)))
    img = blur_boxes(img, boxes, grow=0.1)
    for d in people:
        cv2.rectangle(img, (int(d.box[0] * w), int(d.box[1] * h)), (int(d.box[2] * w), int(d.box[3] * h)), (0, 200, 255), 2)
    thumb_dir.mkdir(parents=True, exist_ok=True)
    name = f"{utcnow():%Y%m%dT%H%M%S%f}.jpg"
    cv2.imwrite(str(thumb_dir / name), cv2.resize(img, (min(480, w), int(h * min(480, w) / w))),
                [cv2.IMWRITE_JPEG_QUALITY, 80])
    return str((thumb_dir / name).resolve())


def _store(db: Session, seg: VideoSegment, cam: Camera, res: dict) -> dict:
    loc_id = cam.location_id
    if res["frames"]:
        g = res["grid"]
        db.add(MotionIndex(organisation_id=seg.organisation_id, camera_id=cam.id, segment_id=seg.id,
                           start_at=seg.start_at, end_at=seg.end_at, sample_offsets_ms=res["offsets_ms"],
                           grid_w=GRID_W, grid_h=GRID_H, bits=np.packbits(g.reshape(-1)).tobytes(),
                           active_fraction=float(g.any(axis=(1, 2)).mean())))
    for (key, minute), b in res["buckets"].items():
        stmt = pg_insert(AnalyticsSample).values(organisation_id=seg.organisation_id, location_id=loc_id, camera_id=cam.id,
                                                 zone_id=key or None, zone_key=key, bucket_start=minute, **b)
        ex = stmt.excluded
        db.execute(stmt.on_conflict_do_update(
            constraint="uq_asample_bucket",
            set_={"samples": AnalyticsSample.samples + ex.samples, "people_sum": AnalyticsSample.people_sum + ex.people_sum,
                  "people_max": _greatest(AnalyticsSample.people_max, ex.people_max),
                  "vehicles_max": _greatest(AnalyticsSample.vehicles_max, ex.vehicles_max),
                  "entries": AnalyticsSample.entries + ex.entries, "exits": AnalyticsSample.exits + ex.exits}))
    events = 0
    alerts: list[VideoEvent] = []
    step = 1 / get_settings().analytics_sample_fps
    for (kind, key), eps in res["episodes"].items():
        for e in eps:
            start = seg.start_at + timedelta(seconds=e.start)
            end = seg.start_at + timedelta(seconds=e.end + step)
            prev = db.scalar(select(VideoEvent).where(
                VideoEvent.camera_id == cam.id, VideoEvent.event_type == kind,
                (VideoEvent.zone_id == key) if key else VideoEvent.zone_id.is_(None),
                VideoEvent.end_at >= start - timedelta(seconds=EPISODE_GAP_S), VideoEvent.start_at <= start)
                .order_by(VideoEvent.end_at.desc()).limit(1))
            if prev is not None:  # continues an episode from the previous segment
                prev.end_at = max(prev.end_at, end)
                prev.confidence = max(prev.confidence or 0, e.conf)
                prev.details = {**prev.details, "max_count": max(prev.details.get("max_count", 0), e.max_count)}
                continue
            ev = VideoEvent(organisation_id=seg.organisation_id, camera_id=cam.id, zone_id=key or None, segment_id=seg.id,
                            event_type=kind, start_at=start, end_at=end, confidence=round(e.conf, 3),
                            thumbnail_path=e.thumb, details={"max_count": e.max_count, "detector": res["detector"],
                                                             "analysis_version": ANALYSIS_VERSION})
            db.add(ev)
            events += 1
            if kind == "after_hours_person":
                alerts.append(ev)
    for zid, eps in (res.get("tables") or {}).items():
        for e in eps:
            start = seg.start_at + timedelta(seconds=e.start)
            end = seg.start_at + timedelta(seconds=e.end + step)
            prev = _open_table_event(db, cam.id, zid, seg.start_at, "table_dirty") if e.continues else None
            if prev is not None:  # the table was still not clean at the end of the previous recording
                prev.end_at = max(prev.end_at, end)
                prev.details = {**prev.details, "outcome": e.outcome,
                                "max_changed": round(max(prev.details.get("max_changed", 0), e.max_changed), 3)}
                continue
            db.add(VideoEvent(organisation_id=seg.organisation_id, camera_id=cam.id, zone_id=zid, segment_id=seg.id,
                              event_type="table_dirty", start_at=start, end_at=end, confidence=None,
                              details={"outcome": e.outcome, "max_changed": round(e.max_changed, 3), "experimental": True,
                                       "analysis_version": ANALYSIS_VERSION}))
            events += 1
    for zid, (eps, visits) in (res.get("bins") or {}).items():
        for e in eps:
            start = seg.start_at + timedelta(seconds=e.start)
            end = seg.start_at + timedelta(seconds=e.end + step)
            prev = _open_table_event(db, cam.id, zid, seg.start_at, "bin_overflow") if e.continues else None
            if prev is not None:
                prev.end_at = max(prev.end_at, end)
                prev.details = {**prev.details, "outcome": e.outcome}
                continue
            db.add(VideoEvent(organisation_id=seg.organisation_id, camera_id=cam.id, zone_id=zid, segment_id=seg.id,
                              event_type="bin_overflow", start_at=start, end_at=end,
                              details={"outcome": e.outcome, "max_changed": round(e.max_changed, 3), "experimental": True,
                                       "analysis_version": ANALYSIS_VERSION}))
            events += 1
        for v in visits:
            db.add(VideoEvent(organisation_id=seg.organisation_id, camera_id=cam.id, zone_id=zid, segment_id=seg.id,
                              event_type="bin_service", start_at=seg.start_at + timedelta(seconds=v.start),
                              end_at=seg.start_at + timedelta(seconds=v.end + step),
                              details={"duration_s": round(v.end - v.start + step), "experimental": True,
                                       "analysis_version": ANALYSIS_VERSION}))
            events += 1
    db.flush()
    for ev in alerts:
        _alert_after_hours(db, cam, ev)
    return {"frames": res["frames"], "events": events, "alerts": len(alerts)}


def _open_table_event(db: Session, camera_id: int, zone_id: int, seg_start: datetime,
                      event_type: str = "table_dirty") -> VideoEvent | None:
    """A table (or bin) episode still open at the end of the recording just before this one."""
    ev = db.scalar(select(VideoEvent).where(
        VideoEvent.camera_id == camera_id, VideoEvent.zone_id == zone_id, VideoEvent.event_type == event_type,
        VideoEvent.end_at >= seg_start - timedelta(seconds=TABLE_CONTINUE_S), VideoEvent.start_at <= seg_start)
        .order_by(VideoEvent.end_at.desc()).limit(1))
    return ev if ev is not None and (ev.details or {}).get("outcome") == "open" else None


def _greatest(a, b):
    from sqlalchemy import func
    return func.greatest(a, b)


def _alert_after_hours(db: Session, cam: Camera, ev: VideoEvent) -> None:
    from app.services.notifications import notify_location
    loc = db.get(Location, cam.location_id)
    local = ev.start_at.astimezone(ZoneInfo(loc.timezone))
    notify_location(db, org_id=cam.organisation_id, location_id=cam.location_id, kind="after_hours",
                    title=f"Possible person after hours - {cam.name}",
                    body=f"The detector reported a possible person at {loc.name} ({cam.name}) at "
                         f"{local:%d/%m/%Y %H:%M}, outside trading hours. Check the footage; detections can be wrong.",
                    link=f"/analytics?event={ev.id}", dedupe_key=f"afterhours:{cam.id}:{int(ev.start_at.timestamp() // 900)}",
                    severity="high", permission="analytics.view")


def analyse_segment(db: Session, seg: VideoSegment) -> dict:
    cam = db.get(Camera, seg.camera_id)
    loc = db.get(Location, cam.location_id)
    settings = camera_settings(cam)
    zones = [_zone_dict(z) for z in db.scalars(select(CameraZone).where(CameraZone.camera_id == cam.id,
                                                                        CameraZone.enabled.is_(True)))]
    open_tables = set()
    for z in zones:
        if z["type"] in ("table", "bin"):
            z["reference"] = load_table_reference(z["config"].get("reference"))
            kind = "table_dirty" if z["type"] == "table" else "bin_overflow"
            if z["reference"] is not None and _open_table_event(db, cam.id, z["id"], seg.start_at, kind) is not None:
                open_tables.add(z["id"])
    detector = None
    if settings["detect_people"] or settings["detect_vehicles"]:
        detector = get_detector()
    faces = None
    try:
        faces = get_face_detector()
    except AnalyticsUnavailable:
        pass
    thumb_dir = get_settings().data_dir.resolve() / "analytics" / str(cam.organisation_id) / str(cam.id)
    res = analyse_file(Path(seg.file_path), start_at=seg.start_at, zones=zones, settings=settings, loc=loc,
                       detector=detector, faces=faces, thumb_dir=thumb_dir, open_tables=open_tables)
    return _store(db, seg, cam, res)


def _claim(db: Session) -> VideoSegment | None:
    now = utcnow()
    sub = (select(VideoSegment.id).join(Camera, Camera.id == VideoSegment.camera_id)
           .where(Camera.analytics_enabled.is_(True), Camera.analytics_ack_at.is_not(None),
                  VideoSegment.complete.is_(True), VideoSegment.start_at >= Camera.analytics_ack_at,
                  or_(VideoSegment.analysed_at.is_(None),
                      and_(VideoSegment.analysis_version == CLAIMED, VideoSegment.analysed_at < now - CLAIM_TIMEOUT)))
           .order_by(VideoSegment.start_at).limit(1).with_for_update(of=VideoSegment, skip_locked=True))
    sid = db.scalar(sub)
    if sid is None:
        return None
    db.execute(update(VideoSegment).where(VideoSegment.id == sid).values(analysed_at=now, analysis_version=CLAIMED))
    db.commit()
    return db.get(VideoSegment, sid)


def run_analysis(db: Session, *, max_segments: int | None = None) -> dict:
    """Analyse pending recordings of cameras that have analytics enabled (only footage recorded after opt-in)."""
    status = runtime_status()
    if not status["libraries"]:
        return {"enabled": False, "reason": "onnxruntime/opencv not installed"}
    done, errors, events, alerts = 0, 0, 0, 0
    for _ in range(max_segments or get_settings().analytics_batch_segments):
        seg = _claim(db)
        if seg is None:
            break
        try:
            if not Path(seg.file_path).is_file():
                raise FileNotFoundError("recording file missing")
            r = analyse_segment(db, seg)
            seg.analysed_at, seg.analysis_version, seg.analysis_error = utcnow(), ANALYSIS_VERSION, None
            db.commit()
            done += 1
            events += r["events"]
            alerts += r["alerts"]
        except Exception as exc:  # keep going with other segments; record why this one failed
            db.rollback()
            log.warning("analysis failed for segment %s: %s", seg.id, exc)
            db.execute(update(VideoSegment).where(VideoSegment.id == seg.id).values(
                analysed_at=utcnow(), analysis_version=0, analysis_error=str(exc)[:500]))
            db.commit()
            errors += 1
    return {"enabled": True, "analysed": done, "errors": errors, "events": events, "alerts": alerts}
