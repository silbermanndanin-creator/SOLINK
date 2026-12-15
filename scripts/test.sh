#!/usr/bin/env bash
# Backend tests run against a real PostgreSQL test database (storevision_test), which is recreated.
set -euo pipefail
cd "$(dirname "$0")/.."
(cd backend && .venv/bin/pytest -q "$@")
(cd frontend && npx tsc --noEmit && echo "frontend typecheck ok")
