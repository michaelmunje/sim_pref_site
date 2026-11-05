ENV ?= /scratch/09865/mmunje/.cache/prefstudy-env
export PATH := $(ENV)/bin:$(PATH)

.PHONY: env build demo dev test test-backend test-frontend simulate analyse

env:            ## create the conda env (python, node, ffmpeg + python deps)
	~/miniforge3/bin/conda create -p $(ENV) -c conda-forge python=3.12 nodejs=20 ffmpeg \
	  fastapi uvicorn sqlalchemy pydantic pytest httpx numpy pandas matplotlib scipy -y

build:          ## build the React frontend into frontend/dist
	cd frontend && (test -d node_modules || npm ci --no-audit --no-fund) && npm run build

demo:           ## generate synthetic demo clips + manifests
	python scripts/make_demo_media.py --out demo/media

dev:            ## build + seed demo + serve (same as ./run_local.sh)
	./run_local.sh

test: test-backend test-frontend

test-backend:
	cd backend && python -m pytest -q tests ../analysis/tests

test-frontend:
	cd frontend && npm test

simulate:       ## drive N scripted participants through a running server
	python scripts/simulate_participants.py --base http://127.0.0.1:8000 --study demo-factual -n 30

analyse:
	python analysis/analyze.py runs/export_demo-factual.csv --out analysis_out --bt
