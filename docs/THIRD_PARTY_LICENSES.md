# Third-party licences

Licences below were read from installed package metadata (`importlib.metadata`, `package.json`, `license-checker`) on
2026-12-15 (analytics packages and models on 2026-12-16). Re-check when upgrading. No dependency is copyleft-incompatible with self-hosted use; LGPL items are noted.

## Backend (Python, `backend/requirements.txt`)

| Package | Version | Licence |
|---|---|---|
| fastapi | 0.115.6 | MIT |
| uvicorn | 0.32.1 | BSD-3-Clause |
| sqlalchemy | 2.0.36 | MIT |
| alembic | 1.14.0 | MIT |
| psycopg (binary) | 3.2.3 | **LGPL-3.0** — used unmodified as a dynamically imported library; bundles libpq (PostgreSQL licence) |
| pydantic / pydantic-settings | 2.10.3 / 2.6.1 | MIT |
| argon2-cffi | 23.1.0 | MIT |
| pyotp | 2.9.0 | MIT |
| pyjwt | 2.10.1 | MIT |
| cryptography | 44.0.0 | Apache-2.0 OR BSD-3-Clause |
| python-multipart | 0.0.19 | Apache-2.0 |
| redis (redis-py) | 5.2.1 | MIT |
| celery | 5.4.0 | BSD-3-Clause |
| httpx | 0.28.1 | BSD-3-Clause |
| tzdata | 2026.6 | Apache-2.0 |
| email-validator | 2.2.0 | Unlicense |
| numpy | 2.5.5 | BSD-3-Clause (bundled parts: 0BSD, MIT, Zlib, CC0-1.0) |
| onnxruntime (CPU) | 1.32.0 | MIT (package metadata) |
| opencv-python-headless | 5.1.0.95 | Apache-2.0; the wheel bundles FFmpeg libraries under **LGPL-2.1+**, unmodified and dynamically loaded |
| pytest (dev) | 8.3.4 | MIT |

## Frontend (npm, `frontend/package.json`, direct dependencies)

| Package | Version | Licence |
|---|---|---|
| next | 15.5.29 | MIT |
| react / react-dom | 19.0.0 | MIT |
| recharts | 2.15.0 | MIT |
| @radix-ui/react-dialog / react-slot | 1.1.4 / 1.1.1 | MIT |
| lucide-react | 0.468.0 | ISC |
| next-themes | 0.4.4 | MIT |
| class-variance-authority | 0.7.1 | Apache-2.0 |
| clsx / tailwind-merge | 2.1.1 / 2.6.0 | MIT |
| tailwindcss / postcss / autoprefixer (dev) | 3.4.17 / 8.4.49 / 10.4.20 | MIT |
| typescript (dev) | 5.7.2 | Apache-2.0 |
| hls.js | 1.7.5 | Apache-2.0 (read from the package's `package.json` and LICENSE) |

Transitive npm summary (license-checker): MIT 136, ISC 20, Apache-2.0 9, BSD-3-Clause 3, 0BSD 1, CC-BY-4.0 1 (`caniuse-lite`, data),
LGPL-3.0-or-later 2 (`@img/sharp-libvips-*`, `@img/sharp-wasm32`: optional prebuilt libvips binaries used by Next.js image
optimisation, distributed unmodified). UI components in `frontend/components/ui` are written for this project in the style of
shadcn/ui (MIT); no shadcn source was vendored.

## Test-only tools (not shipped)

| Component | Licence | Notes |
|---|---|---|
| pymap | MIT | In-memory IMAP server for `test_email_import.py` and `e2e/email.js`; licence read from the installed package |

## Runtime services (containers, not bundled)

| Component | Licence | Notes |
|---|---|---|
| PostgreSQL 16 | PostgreSQL Licence | Official image |
| Valkey 8 (Redis-compatible broker/cache) | BSD-3-Clause | Used instead of Redis ≥ 7.4, which moved to RSALv2/SSPLv1/AGPLv3. The app speaks the Redis protocol, so either works. |
| MediaMTX v1.22.1 | MIT | LICENSE read from the project repository at tag v1.22.1. Compose uses the upstream `bluenviron/mediamtx:1.22.1-ffmpeg` image; development tests used a binary built from that tag |
| FFmpeg | LGPL-2.1+ (GPL when built with libx264, as in the relay image and Debian) | Invoked only as separate processes: Debian package in the API image (ffprobe, clip joining), Alpine package in the relay image (audio stripping, simulated streams via libx264). Not linked into StoreVision |
| Frigate (optional, not integrated yet) | MIT | Verified from the project repository; integration deferred |

## Analytics models (Phase 4, downloaded at install time, not in the repository)

`scripts/fetch-models.sh` downloads these and checks pinned SHA-256 hashes (URLs and hashes in `backend/app/services/vision.py`).

| Model | Source | Licence | Use |
|---|---|---|---|
| YOLOX nano / tiny (default) / s, ONNX | Megvii-BaseDetection/YOLOX GitHub release 0.1.1rc0 | Apache-2.0 (code and released weights) | Anonymous person/vehicle boxes |
| YuNet `face_detection_yunet_2023mar.onnx` | opencv/opencv_zoo | MIT | Face *detection* only, to blur faces in redactions and after-hours snapshots. No recognition, no embeddings |
| `test_person.jpg` (OpenCV sample `messi5.jpg`) | opencv/opencv samples | Sample data, **test use only** | Backend tests and the analytics E2E; never shipped or bundled in images |

The YOLOX weights were trained on COCO (annotations CC-BY-4.0; images under their own Flickr terms). The weights are
released under Apache-2.0. Ultralytics YOLOv5/v8/11 weights were **not** used: they are AGPL-3.0.
