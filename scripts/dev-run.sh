#!/usr/bin/env bash
# Runs migrations, seeds demo data if absent, starts API (:8000) and web (:3000).
set -euo pipefail
cd "$(dirname "$0")/.."
export SV_DEMO_MODE=true SV_TASKS_EAGER=true SV_COOKIE_SECURE=false
(cd backend && .venv/bin/alembic upgrade head && .venv/bin/python -m app.cli init-reference)
if [[ "${SEED:-auto}" == "always" ]] || ! PGPASSWORD=storevision psql -h localhost -U storevision -tAc \
     "select 1 from organisations where is_demo limit 1" storevision | grep -q 1; then
  (cd backend && .venv/bin/python -m app.cli seed-demo)
fi
(cd backend && .venv/bin/uvicorn app.main:app --port 8000) &
API=$!
trap 'kill $API' EXIT
(cd frontend && SV_API_URL=http://localhost:8000 npm run dev)
