#!/usr/bin/env bash
# Local development without Docker (Linux / WSL2). Requires PostgreSQL 16, Redis, Python 3.12+, Node 22.
set -euo pipefail
cd "$(dirname "$0")/.."
python3 -m venv backend/.venv
backend/.venv/bin/pip install -r backend/requirements-dev.txt
(cd frontend && npm ci)
echo "Create the database (once):"
echo "  sudo -u postgres psql -c \"CREATE USER storevision WITH PASSWORD 'storevision' CREATEDB;\""
echo "  sudo -u postgres psql -c \"CREATE DATABASE storevision OWNER storevision;\""
echo "  sudo -u postgres psql -c \"CREATE DATABASE storevision_test OWNER storevision;\""
echo "Then: scripts/dev-run.sh"
