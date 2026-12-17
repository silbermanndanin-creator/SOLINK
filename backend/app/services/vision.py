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
ZONE_TYPES = ("occupancy", "queue", "after_hours", "counting_line", "cash_drawer")
# Cash drawer (experimental). A cash_drawer zone outlines one register's drawer on the POS camera. It is compared with a
# picture of the drawer shut; a large change that lasts is recorded as the drawer being open (VideoEvent drawer_open).
# Rule R then looks for a sale on that register around each opening. Nothing about people is used or stored.
REF_W = 128                    # reference/compare width in pixels (height follows the zone's shape)
REF_PIXEL_DELTA = 30           # grey-level difference (after brightness normalisation) that counts as changed
REF_PAD = 0.3                  # margin of surroundings kept around the zone, to judge lighting changes
DRAWER_OPEN_FRACTION = 0.25    # share of the drawer area that must differ from the shut picture
DRAWER_MIN_OPEN_SAMPLES = 2    # consecutive samples that must look open (at 2 fps: about a second)
DRAWER_MIN_SHUT_S = 2.0        # back to shut this long before the opening ends
DRAWER_CONTINUE_S = 10         # an opening still open at the end of a recording continues into the next one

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


# ---------------------------------------------------------------- cash drawer (experimental)

def _poly_px(poly: list[list[float]], w: int, h: int) -> tuple[int, int, int, int]:
    xs = [p[0] * w for p in poly]
    ys = [p[1] * h for p in poly]
    x1, y1 = max(0, int(min(xs))), max(0, int(min(ys)))
    x2, y2 = min(w, int(np.ceil(max(xs)))), min(h, int(np.ceil(max(ys))))
    return x1, y1, max(x1 + 2, x2), max(y1 + 2, y2)


def zone_crop(frame: np.ndarray, poly: list[list[float]]) -> tuple[np.ndarray, np.ndarray]:
    """The zone plus a margin of its surroundings (REF_PAD of its size on each side) as a small grey image, and a mask
    of the polygon inside it. The margin is used to tell a lighting change (everything shifts) from the zone changing."""
    import cv2
    h, w = frame.shape[:2]
    x1, y1, x2, y2 = _poly_px(poly, w, h)
    px, py = int((x2 - x1) * REF_PAD), int((y2 - y1) * REF_PAD)
    x1, y1, x2, y2 = max(0, x1 - px), max(0, y1 - py), min(w, x2 + px), min(h, y2 + py)
    th = max(8, int(round(REF_W * (y2 - y1) / max(1, x2 - x1))))
    grey = cv2.resize(cv2.cvtColor(frame[y1:y2, x1:x2], cv2.COLOR_BGR2GRAY), (REF_W, th), interpolation=cv2.INTER_AREA)
    mask = np.zeros((th, REF_W), np.uint8)
    pts = np.array([[(p[0] * w - x1) / max(1, x2 - x1) * REF_W, (p[1] * h - y1) / max(1, y2 - y1) * th] for p in poly],
                   np.int32)
    cv2.fillPoly(mask, [pts], 1)
    return grey, mask.astype(bool)


def changed_fraction(grey: np.ndarray, ref: np.ndarray, mask: np.ndarray) -> float:
    """Share of the zone that differs from its reference picture. The overall brightness shift is taken from the
    surroundings (median, so a hand or body passing through the margin barely moves it) and removed first."""
    import cv2
    if grey.shape != ref.shape or not mask.any():
        return 1.0
    a = cv2.GaussianBlur(grey, (5, 5), 0).astype(np.float32)
    b = cv2.GaussianBlur(ref, (5, 5), 0).astype(np.float32)
    ring = ~mask
    shift = float(np.median((a - b)[ring])) if ring.sum() >= 50 else float(a[mask].mean() - b[mask].mean())
    return float((np.abs(a - b - shift)[mask] > REF_PIXEL_DELTA).mean())


# Optional trained drawer model (data/models/drawer_model.pkl): three small numpy networks, averaged, that score a drawer
# crop (the zone's box resized to 144x128 RGB) as open/shut. When present it replaces the shut-picture comparison.
DRAWER_MODEL_FILE = "drawer_model.pkl"
DRAWER_MODEL_W, DRAWER_MODEL_H = 144, 128
DRAWER_MODEL_THRESHOLD = 0.5
_drawer_model_cache: dict = {}
_ALLOWED_PICKLE = {("numpy._core.multiarray", "_reconstruct"), ("numpy.core.multiarray", "_reconstruct"),
                   ("numpy", "ndarray"), ("numpy", "dtype"), ("numpy._core.multiarray", "scalar"),
                   ("numpy.core.multiarray", "scalar")}


def load_drawer_model(path: Path | None = None) -> list | None:
    """The trained drawer model, or None. Loaded with an unpickler that only builds numpy arrays, so a tampered file
    cannot run code. The shapes are checked against the features below."""
    import pickle
    if path is None:  # the data volume survives image rebuilds; the image's models folder does not
        candidates = [get_settings().data_dir / "models" / DRAWER_MODEL_FILE, get_settings().models_dir / DRAWER_MODEL_FILE]
        path = next((p for p in candidates if p.is_file()), candidates[0])
    if not path.is_file():
        return None
    key = (str(path), path.stat().st_mtime)
    if key in _drawer_model_cache:
        return _drawer_model_cache[key]

    class _NumpyOnly(pickle.Unpickler):
        def find_class(self, module, name):
            if (module, name) in _ALLOWED_PICKLE:
                return super().find_class(module, name)
            raise pickle.UnpicklingError(f"{module}.{name} is not allowed in a drawer model")
    with path.open("rb") as f:
        models = _NumpyOnly(f).load()
    n = 32 * 36 * 3 + 4 * 8 * 9
    for mu, sd, (w1, b1, w2, b2) in models:
        if mu.shape != (n,) or sd.shape != (n,) or w1.shape[0] != n or w1.shape[1] != b1.shape[0] or w2.shape != b1.shape:
            raise AnalyticsUnavailable(f"{path.name} does not have the expected shape")
    _drawer_model_cache.clear()
    _drawer_model_cache[key] = models
    return models


def drawer_model_available() -> bool:
    try:
        return load_drawer_model() is not None
    except Exception:
        return False


def drawer_features(img: np.ndarray) -> np.ndarray:
    """Features of a 128x144 RGB drawer crop. Must stay identical to those the model was trained on."""
    a = img.astype(np.float32) / 255.0
    small = a.reshape(32, 4, 36, 4, 3).mean(axis=(1, 3))
    r, g, b = a[..., 0], a[..., 1], a[..., 2]
    mx, mn = a.max(-1), a.min(-1)
    dark = (mx < 0.22).astype(np.float32)
    gold = ((r > 0.28) & (g > 0.20) & (b < 0.75 * g) & (mx < 0.85)).astype(np.float32)
    colour = ((mx - mn > 0.15) & (mx > 0.3)).astype(np.float32)
    gy = np.abs(np.diff(a.mean(-1), axis=0, prepend=0)) + np.abs(np.diff(a.mean(-1), axis=1, prepend=0))
    maps = [dark, gold, colour, (gy > 0.12).astype(np.float32)]
    coarse = [m.reshape(8, 16, 9, 16).mean(axis=(1, 3)).ravel() for m in maps]
    return np.concatenate([small.ravel(), np.concatenate(coarse) * 2])


def drawer_model_score(models: list, frame: np.ndarray, poly: list[list[float]]) -> float:
    """Probability that the drawer in the zone's box is open (frame is BGR, as decoded)."""
    import cv2
    h, w = frame.shape[:2]
    x1, y1, x2, y2 = _poly_px(poly, w, h)
    crop = cv2.resize(frame[y1:y2, x1:x2], (DRAWER_MODEL_W, DRAWER_MODEL_H), interpolation=cv2.INTER_AREA)
    x = drawer_features(cv2.cvtColor(crop, cv2.COLOR_BGR2RGB))[None, :]
    out = []
    for mu, sd, (w1, b1, w2, b2) in models:
        hid = np.maximum((x - mu) / sd @ w1 + b1, 0)
        out.append(1 / (1 + np.exp(-np.clip(hid @ w2 + b2, -30, 30))))
    return float(np.mean(out))


def drawer_registers(config: dict | None) -> list[int]:
    """The tills a cash drawer zone serves (older zones stored one register_id)."""
    c = config or {}
    ids = list(c.get("register_ids") or [])
    if c.get("register_id") and c["register_id"] not in ids:
        ids.append(c["register_id"])
    return ids


@dataclass
class DrawerOpening:
    start: float
    end: float
    still_open: bool      # open at the end of the recording
    continues: bool       # was already open at the start (continues the previous recording's opening)
    max_changed: float


class DrawerWatcher:
    """Turns per-sample "how different from shut" values into drawer openings."""

    def __init__(self, open_at_start: bool = False, *, threshold: float | None = None):
        self.threshold = DRAWER_OPEN_FRACTION if threshold is None else threshold
        self.out: list[DrawerOpening] = []
        self.run: list[float] = []            # consecutive open-looking sample times not yet an opening
        self.cur: DrawerOpening | None = DrawerOpening(0.0, 0.0, True, True, 0.0) if open_at_start else None
        self.shut_since: float | None = None
        self.max_run = 0.0

    def update(self, t: float, changed: float) -> None:
        if changed >= self.threshold:
            self.shut_since = None
            if self.cur is not None:
                self.cur.end, self.cur.max_changed = t, max(self.cur.max_changed, changed)
                return
            self.run.append(t)
            self.max_run = max(self.max_run, changed)
            if len(self.run) >= DRAWER_MIN_OPEN_SAMPLES:
                self.cur = DrawerOpening(self.run[0], t, True, False, self.max_run)
                self.run, self.max_run = [], 0.0
            return
        self.run, self.max_run = [], 0.0
        if self.cur is None:
            return
        if self.shut_since is None:
            self.shut_since = t
        if t - self.shut_since >= DRAWER_MIN_SHUT_S:
            self.cur.still_open = False
            self.out.append(self.cur)
            self.cur, self.shut_since = None, None

    def finish(self, last_t: float) -> list[DrawerOpening]:
        if self.cur is not None:
            if self.shut_since is not None:  # it had shut, just not for long enough to be sure
                self.cur.still_open = False
            else:
                self.cur.end = last_t
            self.out.append(self.cur)
            self.cur = None
        return self.out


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
                 open_drawers: set[int] | None = None, drawer_model: list | None = None) -> dict:
    """Pure analysis of one recording. Returns motion grid, per-minute buckets and presence episodes."""
    import cv2
    fps = get_settings().analytics_sample_fps
    polys = {z["id"]: z for z in zones if z["type"] in ("occupancy", "queue", "after_hours") and len(z["polygon"]) >= 3}
    lines = {z["id"]: {"a": tuple(z["polygon"][0]), "b": tuple(z["polygon"][1]),
                       "in_side": z["config"].get("in_side", "right")}
             for z in zones if z["type"] == "counting_line" and len(z["polygon"]) == 2}
    ah_zones = [zid for zid, z in polys.items() if z["type"] == "after_hours"]
    drawers = {z["id"]: z for z in zones if z["type"] == "cash_drawer" and len(z["polygon"]) >= 3
               and (drawer_model is not None or z.get("reference") is not None)}
    drawer_watchers = {zid: DrawerWatcher(zid in (open_drawers or set()),
                                          threshold=DRAWER_MODEL_THRESHOLD if drawer_model is not None else None)
                       for zid in drawers}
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
        for zid, z in drawers.items():
            if drawer_model is not None:
                drawer_watchers[zid].update(t, drawer_model_score(drawer_model, frame, z["polygon"]))
            else:
                grey, mask = zone_crop(frame, z["polygon"])
                drawer_watchers[zid].update(t, changed_fraction(grey, z["reference"], mask))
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
            "drawers": {zid: w.finish(last_t) for zid, w in drawer_watchers.items()},
            "drawer_method": "model" if drawer_model is not None else "shut_picture"}


def reference_path(cam: Camera, zone_id: int) -> Path:
    return get_settings().data_dir.resolve() / "analytics" / str(cam.organisation_id) / str(cam.id) / f"zone_{zone_id}.png"


def load_reference(path: str | None) -> np.ndarray | None:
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
    for zid, opens in (res.get("drawers") or {}).items():
        for o in opens:
            start = seg.start_at + timedelta(seconds=o.start)
            end = seg.start_at + timedelta(seconds=o.end + step)
            prev = _open_drawer_event(db, cam.id, zid, seg.start_at) if o.continues else None
            if prev is not None:  # the drawer was still open at the end of the previous recording
                prev.end_at = max(prev.end_at, end)
                prev.details = {**prev.details, "still_open": o.still_open,
                                "max_changed": round(max(prev.details.get("max_changed", 0), o.max_changed), 3)}
                continue
            db.add(VideoEvent(organisation_id=seg.organisation_id, camera_id=cam.id, zone_id=zid, segment_id=seg.id,
                              event_type="drawer_open", start_at=start, end_at=end, confidence=None,
                              details={"still_open": o.still_open, "max_changed": round(o.max_changed, 3),
                                       "method": res.get("drawer_method"),
                                       "experimental": True, "analysis_version": ANALYSIS_VERSION}))
            events += 1
    db.flush()
    for ev in alerts:
        _alert_after_hours(db, cam, ev)
    return {"frames": res["frames"], "events": events, "alerts": len(alerts)}


def _open_drawer_event(db: Session, camera_id: int, zone_id: int, seg_start: datetime) -> VideoEvent | None:
    """A drawer opening still open at the end of the recording just before this one."""
    ev = db.scalar(select(VideoEvent).where(
        VideoEvent.camera_id == camera_id, VideoEvent.zone_id == zone_id, VideoEvent.event_type == "drawer_open",
        VideoEvent.end_at >= seg_start - timedelta(seconds=DRAWER_CONTINUE_S), VideoEvent.start_at <= seg_start)
        .order_by(VideoEvent.end_at.desc()).limit(1))
    return ev if ev is not None and (ev.details or {}).get("still_open") else None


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
    open_drawers = set()
    drawer_model = None
    if any(z["type"] == "cash_drawer" for z in zones):
        try:
            drawer_model = load_drawer_model()
        except Exception as exc:  # a broken model file must not stop the shut-picture check
            log.warning("drawer model not used: %s", exc)
    for z in zones:
        if z["type"] == "cash_drawer":
            z["reference"] = load_reference(z["config"].get("reference"))
            if (z["reference"] is not None or drawer_model is not None) and \
                    _open_drawer_event(db, cam.id, z["id"], seg.start_at) is not None:
                open_drawers.add(z["id"])
    detector = None
    if settings["detect_people"] or settings["detect_vehicles"]:
        try:
            detector = get_detector()
        except AnalyticsUnavailable:
            if not any(z["type"] == "cash_drawer" for z in zones):
                raise  # drawer checks need no detector; everything else does
    faces = None
    try:
        faces = get_face_detector()
    except AnalyticsUnavailable:
        pass
    thumb_dir = get_settings().data_dir.resolve() / "analytics" / str(cam.organisation_id) / str(cam.id)
    res = analyse_file(Path(seg.file_path), start_at=seg.start_at, zones=zones, settings=settings, loc=loc,
                       detector=detector, faces=faces, thumb_dir=thumb_dir, open_drawers=open_drawers,
                       drawer_model=drawer_model)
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
    flagged = 0
    if done:  # judge new drawer openings against the POS sales already imported
        from app.rules.engine import evaluate_drawers
        flagged = evaluate_drawers(db)
        db.commit()
    return {"enabled": True, "analysed": done, "errors": errors, "events": events, "alerts": alerts,
            "drawer_flags": flagged}


def keep_analytics_only(db: Session, camera_name: str, org_id: int | None = None) -> dict:
    """Keep video analytics on one camera (by name, e.g. the POS camera) and remove them everywhere else: analytics are
    turned off on every other camera and their zones, detections, counts and motion index are deleted. On the kept
    camera only cash drawer zones stay. Recordings are not touched."""
    from sqlalchemy import delete, func

    from app.services.audit import audit
    q = select(Camera).where(Camera.is_demo.is_(False))
    cams = list(db.scalars(q.where(Camera.organisation_id == org_id) if org_id is not None else q))
    keep = [c for c in cams if c.name.strip().lower() == camera_name.strip().lower()]
    if not keep:
        raise ValueError(f"no camera named {camera_name!r}; cameras: {', '.join(sorted(c.name for c in cams)) or 'none'}")
    keep_ids = {c.id for c in keep}
    others = [c.id for c in cams if c.id not in keep_ids]
    zones = list(db.scalars(select(CameraZone).where(CameraZone.camera_id.in_([c.id for c in cams] or [0]))))
    drop = [z for z in zones if z.camera_id not in keep_ids or z.zone_type != "cash_drawer"]
    for z in drop:
        if (z.config or {}).get("reference"):
            Path(z.config["reference"]).unlink(missing_ok=True)
    drop_ids = [z.id for z in drop] or [0]
    n_events = db.execute(delete(VideoEvent).where(
        (VideoEvent.camera_id.in_(others or [0])) | VideoEvent.zone_id.in_(drop_ids) |
        VideoEvent.event_type.in_(("table_dirty", "bin_overflow", "bin_service")))).rowcount
    n_samples = db.execute(delete(AnalyticsSample).where(
        AnalyticsSample.camera_id.in_(others or [0]) | AnalyticsSample.zone_id.in_(drop_ids))).rowcount
    db.execute(delete(MotionIndex).where(MotionIndex.camera_id.in_(others or [0])))
    for z in drop:
        db.delete(z)
    turned_off = []
    for c in cams:
        if c.id not in keep_ids and c.analytics_enabled:
            c.analytics_enabled = False
            turned_off.append(c.name)
    for c in cams:  # leftover reference pictures of zones that no longer exist
        d = get_settings().data_dir.resolve() / "analytics" / str(c.organisation_id) / str(c.id)
        if d.is_dir():
            live = {f"zone_{z.id}.png" for z in zones if z not in drop}
            for f in d.glob("*.png"):
                if f.name not in live:
                    f.unlink(missing_ok=True)
    for org_id in {c.organisation_id for c in keep}:
        audit(db, action="analytics.kept_only", org_id=org_id, entity_type="camera", entity_id=keep[0].id,
              details={"kept": [c.name for c in keep], "turned_off": turned_off, "zones_deleted": len(drop),
                       "detections_deleted": n_events})
    db.flush()
    left = db.scalar(select(func.count()).select_from(CameraZone).where(CameraZone.camera_id.in_(keep_ids)))
    return {"kept": [c.name for c in keep], "analytics_turned_off": turned_off, "zones_deleted": len(drop),
            "detections_deleted": n_events, "count_rows_deleted": n_samples, "drawer_zones_left": left}


def set_drawer_zone(db: Session, *, camera_name: str, name: str, box_1080: tuple[int, int, int, int],
                    register_names: list[str], org_id: int | None = None) -> dict:
    """Create (or move) a cash drawer zone from a box given in pixels of the frame scaled to 1920x1080 (x, y, w, h), so
    it matches crops worked out by hand or a trained drawer model exactly. Replaces a zone of the same name."""
    from app.models import Register
    from app.services.audit import audit
    q = select(Camera).where(Camera.is_demo.is_(False), Camera.name.ilike(camera_name.strip()))
    cams = list(db.scalars(q.where(Camera.organisation_id == org_id) if org_id is not None else q))
    if len(cams) != 1:
        raise ValueError(f"expected one camera named {camera_name!r}, found {len(cams)}")
    cam = cams[0]
    x, y, w, h = box_1080
    if w <= 0 or h <= 0 or x < 0 or y < 0 or x + w > 1920 or y + h > 1080:
        raise ValueError("the box must lie inside a 1920x1080 frame")
    regs = []
    for rn in register_names:
        r = db.scalar(select(Register).where(Register.location_id == cam.location_id,
                                             (Register.name.ilike(rn.strip())) | (Register.code.ilike(rn.strip()))))
        if r is None:
            raise ValueError(f"no register {rn!r} at this camera's location")
        regs.append(r.id)
    poly = [[round(x / 1920, 4), round(y / 1080, 4)], [round((x + w) / 1920, 4), round(y / 1080, 4)],
            [round((x + w) / 1920, 4), round((y + h) / 1080, 4)], [round(x / 1920, 4), round((y + h) / 1080, 4)]]
    z = db.scalar(select(CameraZone).where(CameraZone.camera_id == cam.id, CameraZone.name == name))
    if z is not None and (z.config or {}).get("reference") and z.polygon != poly:
        Path(z.config["reference"]).unlink(missing_ok=True)
    keep = {k: v for k, v in ((z.config or {}) if z is not None and z.polygon == poly else {}).items()
            if k in ("reference", "reference_at")}
    if z is None:
        z = CameraZone(camera_id=cam.id, name=name, zone_type="cash_drawer", polygon=poly, config={}, enabled=True)
        db.add(z)
    z.zone_type, z.polygon, z.enabled = "cash_drawer", poly, True
    z.config = {"register_ids": sorted(set(regs)), **keep}
    db.flush()
    audit(db, action="analytics.zone_set_cli", org_id=cam.organisation_id, entity_type="camera", entity_id=cam.id,
          details={"zone_id": z.id, "name": name, "type": "cash_drawer", "registers": register_names})
    return {"zone_id": z.id, "camera": cam.name, "name": name, "polygon": poly, "register_ids": z.config["register_ids"],
            "analytics_enabled": cam.analytics_enabled, "drawer_model": drawer_model_available()}
