#!/usr/bin/env bash
# One-command local launcher (no Docker): builds the frontend if needed, generates + imports the
# synthetic DEMO media on first run, and serves everything from FastAPI/uvicorn.
#
#   ./run_local.sh                 # build (if needed), seed demo, serve on $HOST:$PORT
#   ./run_local.sh --no-demo       # do not create the demo studies
#   ./run_local.sh --rebuild       # force frontend rebuild
#
# Environment: PREFSTUDY_ENV (conda env prefix with python/node/ffmpeg; default below),
# PREFSTUDY_ADMIN_TOKEN, PREFSTUDY_DATABASE_URL, HOST, PORT. A ./.env file is sourced if present.
set -euo pipefail
cd "$(dirname "$0")"
ROOT=$(pwd)
[ -f .env ] && set -a && . ./.env && set +a
ENV_PREFIX=${PREFSTUDY_ENV:-/scratch/09865/mmunje/.cache/prefstudy-env}
if [ -x "$ENV_PREFIX/bin/python" ]; then export PATH="$ENV_PREFIX/bin:$PATH"; fi
HOST=${HOST:-127.0.0.1}
PORT=${PORT:-8000}
DEMO=1; REBUILD=0
for a in "$@"; do
  case $a in --no-demo) DEMO=0;; --rebuild) REBUILD=1;; *) echo "unknown option $a"; exit 2;; esac
done
command -v python >/dev/null || { echo "python not found; see README (conda env)"; exit 1; }

if [ ! -f frontend/dist/index.html ] || [ $REBUILD = 1 ]; then
  command -v npm >/dev/null || { echo "npm not found; see README"; exit 1; }
  (cd frontend && { [ -d node_modules ] || npm ci --no-audit --no-fund; } && npm run build)
fi

if [ $DEMO = 1 ]; then
  if [ ! -f demo/media/factual/manifest.json ]; then
    python scripts/make_demo_media.py --out demo/media
  fi
  python scripts/seed_demo.py
fi

echo "Serving on http://$HOST:$PORT  (participant: /study/demo-factual, admin: /admin)"
cd backend
exec python -m uvicorn app.main:get_app --factory --host "$HOST" --port "$PORT"
