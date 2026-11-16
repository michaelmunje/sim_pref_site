# sim_pref_site

A blinded pairwise human preference study of pedestrian-simulation realism for the **STARS**
simulator. Participants watch two synchronised top-down clips of the same scenario, labelled
"Simulation A" (left) and "Simulation B" (right), and answer:

> *Which simulation more realistically represents how pedestrians would move in this situation?*
> Simulation A / Simulation B / Equally realistic / Neither appears realistic

The stack is FastAPI, SQLAlchemy (SQLite by default; Postgres works by URL), React + TypeScript +
Vite, and local static media. The media come from the STARS evaluation pipeline through a fixed
manifest, **schema v1.0** ([docs/preference_manifest_schema_v1.md](docs/preference_manifest_schema_v1.md)).

> **Demo data:** `scripts/make_demo_media.py` generates **synthetic** clips from toy dynamics so you
> can exercise the app before the real export exists. These manifests carry `"demo": true` and
> `benchmark_run_id = DEMO_SYNTHETIC_*`, and the demo studies say so on their consent page. They are
> not model outputs. Generated media is git-ignored.

## Layout

| Path | Contents |
|---|---|
| `backend/app/manifest.py` | v1.0 manifest validation (errors and warnings) |
| `backend/app/importer.py` | import of a validated manifest; re-check of files |
| `backend/app/assignment.py` | deterministic, balanced trial assignment (`as-v1`) |
| `backend/app/main.py` | participant API, admin API, media, SPA serving |
| `backend/app/db.py` | SQLAlchemy models |
| `frontend/src/` | participant UI (`StudyPage`, `DualPlayer`) and admin UI (`AdminPage`) |
| `analysis/analyze.py` | analysis: rates, cluster-bootstrap CIs, Bradley–Terry, figures, ADE correlation |
| `scripts/` | demo media generator, demo seeding, scripted HTTP participants |
| `backend/tests`, `analysis/tests`, `frontend/src/*.test.ts` | tests |

## Install (no Docker, no sudo)

```bash
# Python 3.12 + Node 20 + ffmpeg + Python deps in one conda env (about 3 minutes)
make env            # = ~/miniforge3/bin/conda create -p /scratch/09865/mmunje/.cache/prefstudy-env ...
# or use any Python ≥3.10 with `pip install -r backend/requirements.txt`, plus Node ≥18 and ffmpeg
```

`run_local.sh` and the `Makefile` put `$PREFSTUDY_ENV/bin` on `PATH`. The default is
`/scratch/09865/mmunje/.cache/prefstudy-env`; override it with `PREFSTUDY_ENV=/path` or `make ENV=/path`.

## Configure

Copy `.env.example` to `.env`. The `.env` file is git-ignored, so never commit a real token.

| Variable | Meaning |
|---|---|
| `PREFSTUDY_ADMIN_TOKEN` | **Required in deployment.** Sent as the `X-Admin-Token` header (or `?token=` on export links). If unset, the app falls back to `dev-admin-token` and logs a warning. |
| `PREFSTUDY_DATABASE_URL` | Default `sqlite:///<repo>/data/prefstudy.db`. For Postgres use `postgresql+psycopg://user:pw@host/db` (`pip install "psycopg[binary]"`). |
| `PREFSTUDY_FRONTEND_DIST` | Built SPA directory (default `frontend/dist`). |
| `HOST`, `PORT` | Used by `run_local.sh` (default `127.0.0.1:8000`). |

## Launch

**Without Docker (one command):**

```bash
./run_local.sh              # builds the frontend if needed, generates and imports demo media, serves on :8000
./run_local.sh --no-demo    # serve only
make dev                    # same thing
```

- Participant: `http://127.0.0.1:8000/study/demo-factual` (also `/study/demo-counterfactual`)
- Admin: `http://127.0.0.1:8000/admin` (enter the token). API docs: `/api/admin/docs`.
- On a cluster login node, forward the port: `ssh -L 8000:127.0.0.1:8000 <login-node>`.
- Frontend development with hot reload: run `./run_local.sh` in one shell and
  `cd frontend && npm run dev` (port 5173, proxies `/api` and `/media`) in another.

**Pilot with real clips (2 questions):** `pilot/` holds 2 ETH/UCY scenarios x 2 clips rendered by the STARS
benchmark (closed-loop STARS, ORCA and the real recording). Import it and create the study `pilot`:

```bash
./run_local.sh --no-demo &        # or ./run_local.sh to also load the synthetic demo
python scripts/seed_pilot.py      # same DB as the server
# open http://127.0.0.1:8000/study/pilot
```

Note: `pilot/manifest.json` names the model behind each clip, so this pilot is for testing the site only.

**With Docker:**

```bash
cp .env.example .env && $EDITOR .env
MEDIA_DIR=/path/to/results/<run> docker compose up --build
# The media dir is mounted read-only at /media-in. Import /media-in/preference_export/manifest.json from /admin.
```

The compose file contains a commented-out Postgres service.

## Import the real manifest

The STARS export appears at `stars-forecasting/results/<run>/preference_export/manifest.json`. Clip
paths in the manifest are relative to that file, and the app serves the files in place.

1. Go to **Admin → Import manifest**, paste the absolute path, and click **Validate**, then **Import**.
   You can also call the API directly:
   ```bash
   curl -H "X-Admin-Token: $PREFSTUDY_ADMIN_TOKEN" -H 'Content-Type: application/json' \
        -d '{"manifest_path": "/abs/.../manifest.json"}' http://127.0.0.1:8000/api/admin/manifests/import
   ```
2. Validation rejects these at manifest level: a `schema_version` other than 1.x; a `study_type`
   other than factual/counterfactual; a missing render hash, scenarios or required fields.
   It rejects these per clip or per scenario: `init_hash` ≠ scenario's; `render_config_hash` ≠
   `render.render_config_hash`; fps ≠ `render.fps`; duration or fps differing within a scenario;
   a missing or empty mp4; a path that escapes the manifest directory; a model name inside a
   `clip_id` or file name; a duplicate `clip_id` or (model, seed); a counterfactual scenario in a
   factual manifest or the reverse; a scenario with fewer than 2 models. If `ffprobe` is
   available, the actual fps and duration are also checked, and a codec other than h264/yuv420p
   produces a warning.
   Any error rejects the import with a list of `{where, message}` items. Tick **allow partial** to
   import anyway, excluding the invalid clips and scenarios. The same manifest cannot be imported
   twice. **Re-check files** confirms that the imported clips still exist on disk.
3. **Create study / batch.** Choose a URL slug, version label, media set, trials per participant,
   maximum repeats of one scenario per participant, and whether to include ground-truth pairs. The
   study type comes from the manifest, so factual and counterfactual are always separate studies.
   A new batch is a new study id (for example `factual-b2`) on the same media set.
4. Click **Enable** and share `/study/<study_id>`. Changing the number of trials only affects new
   sessions, because each session's plan is stored when it is created.

## Blinding

Model identities, file paths and pair types exist only in the database and admin endpoints.
Participant JSON contains opaque `trial_id`s and `clip_id`s. Media is served as
`/media/<clip_id>.mp4`, without a `Content-Disposition` filename. The JS bundle hard-codes no
model names; a test checks this. Videos have no native controls, which prevents scrubbing one
side on its own.

## Trial assignment (`as-v1`, see `backend/app/assignment.py`)

- Pairs are always within one scenario. The main pairs are every `stars_*` model × {cv,
  goal_straight, sfm, orca}. With the ground-truth option, the study adds STARS × ground_truth
  and baseline × ground_truth pairs at half the frequency.
- A study-level seeded key cycle and scenario permutation are used. Participant *k* reads both
  from offset *k·T*, so consecutive participants tile the design. This keeps comparison keys
  and scenarios balanced study-wide: in tests, 60 participants × 12 trials produced exactly 90
  per key and 120 per scenario.
- Each participant sees each (scenario, comparison) at most once and each scenario at most
  `max_repeats_per_scenario` times. The trial order is shuffled.
- The A/B side of the focal model (STARS, or the baseline when paired with ground truth) is
  split exactly half-and-half within a participant. With an odd number of trials, the extra
  trial alternates by participant parity.
- Everything is seeded by `(study_seed, ordinal)`. Each session stores its `assignment_seed`
  and `assignment_version`.

## Participant flow

1. **Consent and instructions page.** Shows the study's configurable `info_text` and
   `consent_text`; participation needs explicit consent. No PII is collected: participants get
   a random `p_…` id, and no IP address or user agent is stored.
2. **Trial page.**
   - Two videos side by side, with joint Play/Pause (<kbd>Space</kbd>) and **Restart both**
     (<kbd>R</kbd>). Drift between the two is corrected continuously.
   - The choice and submit buttons stay disabled until both clips have loaded and each has
     played to the end once.
   - Shortcuts: <kbd>1</kbd>–<kbd>4</kbd> (or A/B/E/N) choose an answer, <kbd>Enter</kbd> submits.
   - A progress bar is shown. If a video fails to load, a skip button appears and the trial is
     recorded as `skipped`.
3. **Refresh-safe.** The session id is kept in `localStorage`, and `GET /api/sessions/<id>`
   returns the first unanswered trial, so a reload resumes in place. The replay count survives
   reloads.
4. **Duplicate protection.** Submissions are guarded client-side, and the database enforces one
   response per trial. A second POST returns `409` with the current state. Out-of-order answers
   are refused, and answers require `played_a` and `played_b`.

## Export

**Admin → Export CSV / JSON**, or `GET /api/admin/studies/<id>/export.{csv,json}` with the token.
`?include_pending=true` adds trials that were assigned but not answered.

Each row has:

| Group | Fields |
|---|---|
| Study | study id, version, type, benchmark run |
| Participant and session | participant id, session (a 12-character prefix, never the full resume token), session ordinal |
| Assignment | assignment seed and version |
| Trial | trial id and position, scenario, dataset, pair type |
| Clips | clip A/B ids, private models A/B and seeds, left/right model, STARS model, side and opponent |
| Response | status (`completed`/`skipped`), choice, chosen model, STARS outcome, replay count |
| Timing | client duration (both videos loaded → submit), server duration (first shown → submit), first-shown, submitted, session start and completion timestamps |

The admin stats panel shows:
- sessions, completed and incomplete sessions (with progress)
- focal-model left/right balance
- choice counts and trials per scenario
- trials per left|right model pair
- aggregate win/loss/tie/neither per comparison

## Analyse

```bash
python analysis/analyze.py runs/export_<study>.csv --out analysis_out --bt [--metrics-csv metrics.csv]
```

- All results are split by `study_type` (factual and counterfactual are never pooled).
- **Rates:** STARS win, loss, tie and neither rates vs each opponent. They are reported overall,
  per dataset, per scenario and per participant, plus a version pooled across STARS variants.
- **Summary scores:**
  - `decisive_win_rate = win/(win+loss)`
  - `pref_score = (win + ½ tie)/(win+loss+tie)`, where "neither" is excluded and 0.5 means
    no preference
- **CIs:** 95% percentile cluster bootstrap that resamples
  - participants,
  - scenarios,
  - or both (**two-way**, the headline CI).
- **Bradley–Terry** (`--bt`): an MM fit over all models.
  - "Equally realistic" counts as half a win for each side.
  - "Neither appears realistic" is **excluded**, because it is not a comparative judgement.
  - A 0.5 pseudo-count per observed direction regularises the fit.
  - CIs come from a participant bootstrap.
- **Figures (PNG):** outcome shares, preference forest plot, Bradley–Terry strengths.
- **Optional ADE correlation** (`--metrics-csv` with `scenario_id,model,ade[,study_type]`): for
  each scenario, the STARS preference score is correlated (Spearman and Pearson) with
  ADE(opponent) − ADE(STARS). This is a secondary, exploratory analysis.

## Run a study locally, end to end

```bash
export PREFSTUDY_ADMIN_TOKEN=$(python -c 'import secrets;print(secrets.token_urlsafe(24))')
PORT=8000 ./run_local.sh &                         # demo studies are enabled
python scripts/simulate_participants.py --base http://127.0.0.1:8000 --study demo-factual -n 40 \
       --admin-token "$PREFSTUDY_ADMIN_TOKEN" --export-dir runs
python analysis/analyze.py runs/export_demo-factual.csv --out analysis_out --bt
```

The simulator plays scripted participants over HTTP:
- loads the page, gives consent, fetches both mp4s of every trial (including Range requests)
- refreshes and resumes, double-submits, abandons partway through
- checks every participant payload for model names, then downloads the exports

## Tests

```bash
make test        # pytest for the backend and analysis, then vitest for the frontend logic
```

- **Backend:** manifest validation (all rules above), matched-scenario checks, determinism and
  balance of the assignment, A/B counterbalancing, response persistence, no model identity in
  participant responses or the built bundle, export correctness against the manifest, the
  completion flow, refresh/resume, duplicate and out-of-order submissions, admin auth, and the
  separation of study types.
- **Analysis:** outcome mapping, CI coverage and clustering behaviour, Bradley–Terry ordering
  and exclusion of "neither", and the end-to-end outputs.
- **Frontend:** keyboard map, submit gating, and sync logic.
