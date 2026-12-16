#!/usr/bin/env bash
# Download the on-premises analytics models into $SV_MODELS_DIR (default backend/data/models), verifying pinned SHA-256s.
# Licences (reviewed): YOLOX code and released weights Apache-2.0 (Megvii-BaseDetection/YOLOX); YuNet face detector MIT
# (opencv/opencv_zoo). See docs/THIRD_PARTY_LICENSES.md. URLs and hashes live in backend/app/services/vision.py.
# Usage: scripts/fetch-models.sh [yolox_tiny] [yolox_nano] [yolox_s] [yunet] [test_image]   (default: yolox_tiny yunet)
# test_image is a sample photo from the OpenCV repository used only by the backend tests; it is never shipped.
set -euo pipefail
cd "$(dirname "$0")/../backend"
exec .venv/bin/python -m app.cli fetch-models "$@"
