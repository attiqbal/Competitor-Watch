#!/usr/bin/env sh
# Start the app on your computer: ./run.sh  then open http://localhost:8000
set -e
cd "$(dirname "$0")"
[ -d .venv ] || python3 -m venv .venv
. .venv/bin/activate
pip install -q -r requirements-dev.txt
[ -f .env ] || cp .env.example .env
exec uvicorn app.main:app --reload --port 8000
