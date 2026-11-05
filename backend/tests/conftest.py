import copy
import json
import sys
from pathlib import Path

import pytest

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.config import Settings  # noqa: E402
from app.main import create_app  # noqa: E402

MODELS = ["ground_truth", "stars_steps", "stars_pooled", "cv", "goal_straight", "sfm", "orca"]
ALL_MODEL_NAMES = MODELS + ["stars_steps_goal", "stars_pooled_goal"]
ADMIN = "test-admin-token"


def make_manifest(tmp: Path, n_scen=6, models=MODELS, study_type="factual", name="manifest.json"):
    """Small valid v1.0 manifest with dummy (non-video) mp4 files; validate with probe=False."""
    (tmp / "clips").mkdir(parents=True, exist_ok=True)
    rch = "sha256:render"
    scen = []
    k = 0
    for i in range(n_scen):
        ih = f"sha256:init{i}"
        clips = []
        for m in models:
            k += 1
            cid = f"c_{(k * 7919) % 0xFFFFFF:06x}{study_type[0]}"
            (tmp / "clips" / f"{cid}.mp4").write_bytes(b"\x00\x00\x00\x18ftypmp42fake" + cid.encode())
            clips.append({"clip_id": cid, "model": m, "seed": 0, "mp4": f"clips/{cid}.mp4",
                          "gif": None, "duration_s": 8.0, "fps": 12, "init_hash": ih,
                          "render_config_hash": rch})
        scen.append({"scenario_id": f"{['eth','hotel','univ'][i % 3]}-{i:04d}",
                     "dataset": ["eth", "hotel", "univ"][i % 3], "recording": "r",
                     "start_frame": i, "start_time_s": float(i), "num_pedestrians": 5,
                     "horizon_s": 8.0, "sim_dt": 0.4, "goal_rule": "x",
                     "bounds_m": [0, 0, 10, 10], "init_hash": ih,
                     "counterfactual": {"removed_agent_ids": [1]} if study_type == "counterfactual" else None,
                     "clips": clips})
    m = {"schema_version": "1.0", "benchmark_run_id": f"test_{study_type}",
         "created_utc": "2026-11-05T00:00:00Z", "study_type": study_type,
         "render": {"width": 960, "height": 720, "fps": 12, "trail_s": 2.0, "show_goals": False,
                    "show_ids": False, "background": "#ffffff", "render_config_hash": rch},
         "scenarios": scen}
    p = tmp / name
    p.write_text(json.dumps(m))
    return p, m


def write(tmp: Path, m: dict, name="manifest.json"):
    p = tmp / name
    p.write_text(json.dumps(m))
    return p


@pytest.fixture
def manifest(tmp_path):
    return make_manifest(tmp_path / "media")


@pytest.fixture
def client(tmp_path):
    from fastapi.testclient import TestClient
    s = Settings(database_url=f"sqlite:///{tmp_path/'t.db'}", admin_token=ADMIN,
                 frontend_dist=Path(__file__).resolve().parents[2] / "frontend" / "dist")
    with TestClient(create_app(s)) as c:
        yield c


def H():
    return {"X-Admin-Token": ADMIN}


@pytest.fixture
def study(client, manifest):
    path, _ = manifest
    r = client.post("/api/admin/manifests/import", json={"manifest_path": str(path), "probe": False}, headers=H())
    assert r.status_code == 200, r.text
    ms = r.json()["media_set_id"]
    r = client.post("/api/admin/studies", headers=H(), json={
        "study_id": "s1", "title": "Test", "media_set_id": ms, "trials_per_participant": 8,
        "enabled": True})
    assert r.status_code == 200, r.text
    return "s1"
