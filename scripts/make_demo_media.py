#!/usr/bin/env python3
"""Generate SYNTHETIC DEMO clips + schema-v1.0 manifests (one factual, one counterfactual).

These are NOT results of any model: trajectories come from toy rules so the app can be exercised
before the real STARS export exists. Every manifest is marked "demo": true and its
benchmark_run_id starts with "DEMO_SYNTHETIC". Requires numpy and ffmpeg (libx264).

    python scripts/make_demo_media.py --out demo/media
"""
from __future__ import annotations

import argparse
import hashlib
import json
import random
import shutil
import subprocess
from datetime import datetime, timezone
from pathlib import Path

import numpy as np

RENDER = {"width": 480, "height": 360, "fps": 12, "trail_s": 2.0,
          "show_goals": False, "show_ids": False, "background": "#ffffff"}
HORIZON_S = 8.0
DATASETS = ["eth", "hotel", "univ", "zara1", "zara2"]
FACTUAL_MODELS = ["ground_truth", "stars_steps", "stars_pooled", "cv", "goal_straight", "sfm", "orca"]
CF_MODELS = ["stars_steps", "stars_pooled", "cv", "goal_straight", "sfm", "orca"]
PALETTE = np.array([
    [31, 119, 180], [255, 127, 14], [44, 160, 44], [214, 39, 40], [148, 103, 189],
    [140, 86, 75], [227, 119, 194], [23, 190, 207], [188, 189, 34], [127, 127, 127],
], dtype=np.uint8)


def sha(obj) -> str:
    return "sha256:" + hashlib.sha256(json.dumps(obj, sort_keys=True).encode()).hexdigest()


def make_scene(rng: np.random.Generator, n: int, bounds):
    xmin, ymin, xmax, ymax = bounds
    pos = np.c_[rng.uniform(xmin + 1, xmax - 1, n), rng.uniform(ymin + 1, ymax - 1, n)]
    side = rng.integers(0, 2, n)
    goals = pos.copy()
    goals[:, 0] = np.where(side == 0, xmax - 0.5, xmin + 0.5)
    goals[:, 1] = np.clip(pos[:, 1] + rng.normal(0, 2.0, n), ymin + 0.5, ymax - 0.5)
    d = goals - pos
    vel = 1.2 * d / np.linalg.norm(d, axis=1, keepdims=True)
    vel += rng.normal(0, 0.15, vel.shape)
    return pos, vel, goals


def simulate(model: str, pos0, vel0, goals, rng: np.random.Generator, steps: int, dt: float):
    """Toy dynamics per 'model' name; returns array [steps+1, n, 2]."""
    n = len(pos0)
    p, v = pos0.copy(), vel0.copy()
    out = [p.copy()]
    pref = rng.uniform(1.0, 1.5, n)
    params = {
        "ground_truth": dict(tau=0.8, rep=2.0, wobble=0.25, rnd=0.20),
        "stars_steps": dict(tau=0.8, rep=1.8, wobble=0.22, rnd=0.25),
        "stars_pooled": dict(tau=0.7, rep=2.0, wobble=0.20, rnd=0.18),
        "sfm": dict(tau=0.5, rep=4.0, wobble=0.0, rnd=0.02),
        "orca": dict(tau=0.3, rep=3.0, wobble=0.0, rnd=0.0),
    }
    phase = rng.uniform(0, 2 * np.pi, n)
    for k in range(steps):
        t = k * dt
        if model == "cv":
            p = p + v * dt
        elif model == "goal_straight":
            d = goals - p
            dist = np.linalg.norm(d, axis=1, keepdims=True) + 1e-9
            p = p + np.minimum(pref[:, None] * dt, dist) * d / dist
        else:
            pr = params[model]
            d = goals - p
            dist = np.linalg.norm(d, axis=1, keepdims=True) + 1e-9
            desired = pref[:, None] * d / dist
            f = (desired - v) / pr["tau"]
            diff = p[:, None, :] - p[None, :, :]
            r = np.linalg.norm(diff, axis=2) + np.eye(n) * 1e6
            f += (pr["rep"] * np.exp(-(r - 0.6) / 0.4)[:, :, None] * diff / r[:, :, None]).sum(1)
            perp = np.c_[-d[:, 1], d[:, 0]] / dist
            f += pr["wobble"] * np.sin(2.1 * t + phase)[:, None] * perp
            f += rng.normal(0, pr["rnd"], f.shape)
            v = v + f * dt
            sp = np.linalg.norm(v, axis=1, keepdims=True) + 1e-9
            v = v * np.minimum(1.0, 2.0 / sp)
            p = p + v * dt
        out.append(p.copy())
    return np.stack(out)


def render_clip(traj, bounds, path: Path, ffmpeg: str):
    W, H, fps = RENDER["width"], RENDER["height"], RENDER["fps"]
    xmin, ymin, xmax, ymax = bounds
    scale = min(W / (xmax - xmin), H / (ymax - ymin))
    px = (traj[..., 0] - xmin) * scale
    py = H - (traj[..., 1] - ymin) * scale
    yy, xx = np.mgrid[0:H, 0:W]
    trail = int(RENDER["trail_s"] * fps)
    rad = max(4, int(0.25 * scale))
    proc = subprocess.Popen(
        [ffmpeg, "-y", "-loglevel", "error", "-f", "rawvideo", "-pix_fmt", "rgb24",
         "-s", f"{W}x{H}", "-r", str(fps), "-i", "-", "-c:v", "libx264", "-preset", "veryfast",
         "-crf", "26", "-pix_fmt", "yuv420p", "-movflags", "+faststart", str(path)],
        stdin=subprocess.PIPE,
    )
    n_frames = traj.shape[0] - 1  # frames 0..steps-1  => duration = steps / fps
    for f in range(n_frames):
        img = np.full((H, W, 3), 255, np.uint8)
        for i in range(traj.shape[1]):
            col = PALETTE[i % len(PALETTE)]
            light = (255 - (255 - col.astype(int)) * 0.35).astype(np.uint8)
            for g in range(max(0, f - trail), f):
                cx, cy = int(px[g, i]), int(py[g, i])
                img[max(cy - 1, 0):cy + 2, max(cx - 1, 0):cx + 2] = light
            cx, cy = px[f, i], py[f, i]
            x0, x1 = int(max(cx - rad - 1, 0)), int(min(cx + rad + 2, W))
            y0, y1 = int(max(cy - rad - 1, 0)), int(min(cy + rad + 2, H))
            if x0 >= x1 or y0 >= y1:
                continue
            m = (xx[y0:y1, x0:x1] - cx) ** 2 + (yy[y0:y1, x0:x1] - cy) ** 2 <= rad * rad
            img[y0:y1, x0:x1][m] = col
        proc.stdin.write(img.tobytes())
    proc.stdin.close()
    if proc.wait() != 0:
        raise RuntimeError(f"ffmpeg failed for {path}")


def build(out: Path, study_type: str, n_scen: int, models: list[str], seed: int, ffmpeg: str):
    out.mkdir(parents=True, exist_ok=True)
    (out / "clips").mkdir(exist_ok=True)
    rnd = random.Random(seed)
    render = dict(RENDER)
    render["render_config_hash"] = sha(RENDER)
    fps = RENDER["fps"]
    steps = int(HORIZON_S * fps)
    scenarios = []
    for si in range(n_scen):
        rng = np.random.default_rng(seed * 1000 + si)
        ds = DATASETS[si % len(DATASETS)]
        bounds = [-2.0, -1.5, 14.0, 10.5]
        n = int(rng.integers(5, 10))
        pos, vel, goals = make_scene(rng, n, bounds)
        cf = None
        if study_type == "counterfactual":
            removed = [int(rng.integers(0, n))]
            keep = [i for i in range(n) if i not in removed]
            pos, vel, goals = pos[keep], vel[keep], goals[keep]
            cf = {"removed_agent_ids": removed}
        init = {"pos": np.round(pos, 4).tolist(), "vel": np.round(vel, 4).tolist(),
                "goals": np.round(goals, 4).tolist(), "ids": list(range(len(pos)))}
        ih = sha(init)
        sid = f"demo-{ds}-{si:03d}" + ("-cf" if cf else "")
        clips = []
        for model in models:
            cid = "c_%06x" % rnd.getrandbits(24)
            traj = simulate(model, pos, vel, goals, np.random.default_rng(rnd.getrandbits(32)),
                            steps, 1.0 / fps)
            mp4 = out / "clips" / f"{cid}.mp4"
            render_clip(traj, bounds, mp4, ffmpeg)
            clips.append({
                "clip_id": cid, "model": model, "seed": 0, "mp4": f"clips/{cid}.mp4", "gif": None,
                "duration_s": HORIZON_S, "fps": fps, "init_hash": ih,
                "render_config_hash": render["render_config_hash"],
            })
        rnd.shuffle(clips)
        scenarios.append({
            "scenario_id": sid, "dataset": ds, "recording": f"demo_{ds}",
            "start_frame": 100 * si, "start_time_s": 4.0 * si, "num_pedestrians": len(pos),
            "horizon_s": HORIZON_S, "sim_dt": 0.4,
            "goal_rule": "DEMO: synthetic goals", "bounds_m": bounds, "init_hash": ih,
            "counterfactual": cf, "clips": clips,
        })
    manifest = {
        "schema_version": "1.0",
        "demo": True,
        "demo_note": "SYNTHETIC DEMO DATA generated by scripts/make_demo_media.py; not model output",
        "benchmark_run_id": f"DEMO_SYNTHETIC_{study_type}",
        "created_utc": datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        "study_type": study_type,
        "render": render,
        "scenarios": scenarios,
    }
    (out / "manifest.json").write_text(json.dumps(manifest, indent=1))
    print(f"wrote {out/'manifest.json'}: {n_scen} scenarios x {len(models)} clips")


def main():
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--out", default="demo/media")
    ap.add_argument("--n-factual", type=int, default=6)
    ap.add_argument("--n-counterfactual", type=int, default=3)
    ap.add_argument("--seed", type=int, default=7)
    a = ap.parse_args()
    ffmpeg = shutil.which("ffmpeg")
    if not ffmpeg:
        raise SystemExit("ffmpeg not found on PATH")
    out = Path(a.out)
    build(out / "factual", "factual", a.n_factual, FACTUAL_MODELS, a.seed, ffmpeg)
    build(out / "counterfactual", "counterfactual", a.n_counterfactual, CF_MODELS, a.seed + 1, ffmpeg)


if __name__ == "__main__":
    main()
