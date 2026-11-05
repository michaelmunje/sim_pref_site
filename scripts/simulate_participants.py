#!/usr/bin/env python3
"""Drive scripted participants through a RUNNING server over HTTP (end-to-end smoke test).

Each simulated participant: loads the study page + public info, consents, fetches both clips of
every trial (as a browser would), answers, and occasionally "refreshes" (resumes by session id),
double-submits, or abandons mid-way. Answers are synthetic: a per-participant bias toward the
clip that the *server-side export* later reveals is irrelevant - the simulator never sees model
identities; it answers randomly with a fixed left-side bias so analysis has something to show.

Also verifies that no participant-facing payload contains a model name, then downloads the
CSV/JSON export with the admin token.

    python scripts/simulate_participants.py --base http://127.0.0.1:8000 --study demo-factual -n 30 \
        --admin-token $PREFSTUDY_ADMIN_TOKEN --export-dir runs
"""
from __future__ import annotations

import argparse
import json
import os
import random
import sys
from pathlib import Path

import httpx

MODEL_NAMES = ["ground_truth", "stars_steps", "stars_pooled", "stars_steps_goal",
               "stars_pooled_goal", "cv", "goal_straight", "sfm", "orca"]


def check_blind(text: str, where: str):
    try:
        obj = json.loads(text)
    except json.JSONDecodeError:
        obj = text
    vals = []

    def walk(o):
        if isinstance(o, dict):
            for k, v in o.items():
                vals.append(k); walk(v)
        elif isinstance(o, list):
            for v in o:
                walk(v)
        elif isinstance(o, str):
            vals.append(o)
    walk(obj)
    for v in vals:
        if v in MODEL_NAMES or "stars_" in v or v in ("model", "model_a", "model_b", "mp4_path"):
            raise SystemExit(f"BLINDING VIOLATION in {where}: {v!r}")


def run_participant(c: httpx.Client, study: str, rng: random.Random, stats: dict):
    r = c.get(f"/study/{study}")
    assert r.status_code == 200 and "root" in r.text, r.status_code
    check_blind(r.text, "html")
    r = c.get(f"/api/studies/{study}")
    r.raise_for_status(); check_blind(r.text, "study info")
    r = c.post("/api/sessions", json={"study_id": study, "consent": True})
    r.raise_for_status(); check_blind(r.text, "start")
    st = r.json()
    sid = st["session_id"]
    abandon_at = rng.randint(1, st["n_trials"] - 1) if rng.random() < 0.1 else None
    while not st["completed"]:
        t = st["trial"]
        for side in ("clip_a", "clip_b"):
            m = c.get(t[side]["url"], headers={"Range": "bytes=0-"})
            assert m.status_code in (200, 206) and m.headers["content-type"] == "video/mp4"
            assert len(m.content) > 1000
            stats["bytes"] += len(m.content)
        if abandon_at is not None and st["n_done"] == abandon_at:
            stats["abandoned"] += 1
            return
        if rng.random() < 0.15:  # simulated page refresh -> resume
            r = c.get(f"/api/sessions/{sid}")
            r.raise_for_status(); check_blind(r.text, "resume")
            assert r.json()["trial"]["trial_id"] == t["trial_id"], "resume returned a different trial"
            stats["resumes"] += 1
        u = rng.random()
        choice = "A" if u < 0.45 else "B" if u < 0.8 else "equal" if u < 0.93 else "neither"
        body = {"choice": choice, "played_a": True, "played_b": True,
                "replay_count": rng.choice([0, 0, 0, 1, 2]), "client_duration_ms": rng.randint(8500, 30000)}
        url = f"/api/sessions/{sid}/trials/{t['trial_id']}/response"
        r = c.post(url, json=body)
        r.raise_for_status(); check_blind(r.text, "submit")
        if rng.random() < 0.1:  # double click / network retry
            r2 = c.post(url, json=body)
            assert r2.status_code == 409, r2.status_code
            stats["dup_rejected"] += 1
        st = r.json()
        stats["responses"] += 1
    stats["completed"] += 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--base", default="http://127.0.0.1:8000")
    ap.add_argument("--study", default="demo-factual")
    ap.add_argument("-n", type=int, default=20)
    ap.add_argument("--seed", type=int, default=0)
    ap.add_argument("--admin-token", default=os.environ.get("PREFSTUDY_ADMIN_TOKEN"))
    ap.add_argument("--export-dir", default="runs")
    a = ap.parse_args()
    rng = random.Random(a.seed)
    stats = dict(completed=0, abandoned=0, responses=0, resumes=0, dup_rejected=0, bytes=0)
    with httpx.Client(base_url=a.base, timeout=30) as c:
        for _ in range(a.n):
            run_participant(c, a.study, rng, stats)
        print("participants:", json.dumps(stats))
        if a.admin_token:
            h = {"X-Admin-Token": a.admin_token}
            out = Path(a.export_dir); out.mkdir(parents=True, exist_ok=True)
            for ext in ("csv", "json"):
                r = c.get(f"/api/admin/studies/{a.study}/export.{ext}", headers=h)
                r.raise_for_status()
                (out / f"export_{a.study}.{ext}").write_bytes(r.content)
            s = c.get(f"/api/admin/studies/{a.study}/stats", headers=h).json()
            print("admin stats:", json.dumps({k: s[k] for k in (
                "n_sessions", "n_completed", "n_incomplete", "n_responses", "focal_side_balance",
                "aggregate_preferences")}, indent=1))
            print(f"exports written to {out}/export_{a.study}.csv/.json")
    return 0


if __name__ == "__main__":
    sys.exit(main())
