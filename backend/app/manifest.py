"""Validation of preference-export manifests, schema v1.0
(see docs/preference_manifest_schema_v1.md).

Errors come in two levels:
  * manifest-level errors (bad schema version, unknown study_type, missing render hash, ...)
    -> the manifest is rejected outright;
  * clip/scenario-level errors (hash mismatch, fps/duration mismatch, missing file, model name in
    a filename, ...) -> those clips (or the whole scenario) are invalid. Import is rejected unless
    allow_partial=True, in which case invalid clips/scenarios are excluded and listed.
A scenario is only usable if, after exclusions, it still has at least two valid clips.
"""
from __future__ import annotations

import hashlib
import json
import shutil
import subprocess
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Optional

SUPPORTED_MAJOR = "1"
STUDY_TYPES = {"factual", "counterfactual"}
KNOWN_MODELS = {
    "ground_truth",
    "stars_steps",
    "stars_pooled",
    "stars_steps_goal",
    "stars_pooled_goal",
    "cv",
    "goal_straight",
    "sfm",
    "orca",
    "socialvae",
    "stars_stream_goal",
    "attention_cv",       # degraded attention-check clips
}
BASELINES = ("cv", "goal_straight", "sfm", "orca", "socialvae")
GROUND_TRUTH = "ground_truth"
DURATION_TOL_S = 0.05


def is_stars(model: str) -> bool:
    return model.startswith("stars_")


@dataclass
class Issue:
    level: str  # "error" | "warning"
    where: str  # JSON-ish location, e.g. scenarios[eth-0412].clips[c_7f3a91]
    message: str

    def as_dict(self) -> dict:
        return {"level": self.level, "where": self.where, "message": self.message}


@dataclass
class ValidationReport:
    manifest_path: str
    manifest_sha256: str = ""
    manifest: Optional[dict] = None
    manifest_errors: list[Issue] = field(default_factory=list)
    issues: list[Issue] = field(default_factory=list)
    invalid_clips: set[str] = field(default_factory=set)
    invalid_scenarios: set[str] = field(default_factory=set)
    n_scenarios: int = 0
    n_clips: int = 0

    @property
    def fatal(self) -> bool:
        return bool(self.manifest_errors)

    @property
    def has_item_errors(self) -> bool:
        return any(i.level == "error" for i in self.issues)

    @property
    def ok(self) -> bool:
        return not self.fatal and not self.has_item_errors

    def usable_scenarios(self) -> list[dict]:
        if self.manifest is None or self.fatal:
            return []
        return [
            s
            for s in self.manifest.get("scenarios", [])
            if s.get("scenario_id") not in self.invalid_scenarios
        ]

    def as_dict(self) -> dict:
        return {
            "manifest_path": self.manifest_path,
            "manifest_sha256": self.manifest_sha256,
            "ok": self.ok,
            "fatal": self.fatal,
            "n_scenarios": self.n_scenarios,
            "n_clips": self.n_clips,
            "n_usable_scenarios": len(self.usable_scenarios()),
            "invalid_scenarios": sorted(self.invalid_scenarios),
            "invalid_clips": sorted(self.invalid_clips),
            "errors": [i.as_dict() for i in self.manifest_errors]
            + [i.as_dict() for i in self.issues if i.level == "error"],
            "warnings": [i.as_dict() for i in self.issues if i.level == "warning"],
        }


def _is_num(x: Any) -> bool:
    return isinstance(x, (int, float)) and not isinstance(x, bool)


def _probe(path: Path) -> Optional[dict]:
    """Return {'duration_s', 'fps', 'codec', 'pix_fmt'} via ffprobe, or None if unavailable."""
    exe = shutil.which("ffprobe")
    if not exe:
        return None
    try:
        out = subprocess.run(
            [
                exe, "-v", "error", "-select_streams", "v:0",
                "-show_entries", "stream=codec_name,pix_fmt,r_frame_rate,nb_frames,duration",
                "-of", "json", str(path),
            ],
            capture_output=True, text=True, timeout=30, check=True,
        )
        st = json.loads(out.stdout)["streams"][0]
        num, den = st["r_frame_rate"].split("/")
        fps = float(num) / float(den)
        dur = float(st["duration"]) if st.get("duration") else None
        if dur is None and st.get("nb_frames"):
            dur = int(st["nb_frames"]) / fps
        return {"duration_s": dur, "fps": fps, "codec": st.get("codec_name"),
                "pix_fmt": st.get("pix_fmt")}
    except Exception as exc:  # pragma: no cover - depends on ffprobe
        return {"error": str(exc)}


def validate_manifest(manifest_path: str | Path, probe: Optional[bool] = None) -> ValidationReport:
    """Validate a manifest file. probe=None -> use ffprobe if available."""
    manifest_path = Path(manifest_path).resolve()
    rep = ValidationReport(manifest_path=str(manifest_path))
    E = lambda where, msg: rep.manifest_errors.append(Issue("error", where, msg))  # noqa: E731

    if not manifest_path.is_file():
        E("$", f"manifest file not found: {manifest_path}")
        return rep
    raw = manifest_path.read_bytes()
    rep.manifest_sha256 = hashlib.sha256(raw).hexdigest()
    try:
        m = json.loads(raw)
    except json.JSONDecodeError as exc:
        E("$", f"manifest is not valid JSON: {exc}")
        return rep
    if not isinstance(m, dict):
        E("$", "manifest root must be a JSON object")
        return rep
    rep.manifest = m
    base = manifest_path.parent
    if probe is None:
        probe = shutil.which("ffprobe") is not None

    # ---- manifest level -------------------------------------------------------------
    sv = m.get("schema_version")
    if not isinstance(sv, str) or sv.split(".")[0] != SUPPORTED_MAJOR:
        E("schema_version", f"unsupported schema_version {sv!r}; this app implements 1.x (1.0)")
    for key in ("benchmark_run_id", "created_utc"):
        if not isinstance(m.get(key), str) or not m.get(key):
            E(key, f"missing or non-string '{key}'")
    st = m.get("study_type")
    if st not in STUDY_TYPES:
        E("study_type", f"study_type must be one of {sorted(STUDY_TYPES)}, got {st!r}")
    render = m.get("render")
    rch = None
    if not isinstance(render, dict):
        E("render", "missing 'render' object")
        render = {}
    else:
        rch = render.get("render_config_hash")
        if not isinstance(rch, str) or not rch:
            E("render.render_config_hash", "missing render_config_hash")
        for k in ("width", "height", "fps"):
            if not _is_num(render.get(k)) or render.get(k) <= 0:
                E(f"render.{k}", f"render.{k} must be a positive number")
    scenarios = m.get("scenarios")
    if not isinstance(scenarios, list) or not scenarios:
        E("scenarios", "'scenarios' must be a non-empty list")
        return rep
    if rep.fatal:
        return rep

    # ---- scenario / clip level --------------------------------------------------------
    seen_scen: set[str] = set()
    seen_clip: set[str] = set()
    rep.n_scenarios = len(scenarios)
    for si, s in enumerate(scenarios):
        sid = s.get("scenario_id") if isinstance(s, dict) else None
        where = f"scenarios[{sid or si}]"
        def SE(msg, level="error"):
            rep.issues.append(Issue(level, where, msg))
            if level == "error":
                rep.invalid_scenarios.add(sid or f"#{si}")
        if not isinstance(s, dict):
            SE("scenario must be an object")
            continue
        if not isinstance(sid, str) or not sid:
            SE("missing scenario_id")
            continue
        if sid in seen_scen:
            SE(f"duplicate scenario_id {sid!r}")
            continue
        seen_scen.add(sid)
        if not isinstance(s.get("dataset"), str):
            SE("missing 'dataset'")
        ih = s.get("init_hash")
        if not isinstance(ih, str) or not ih:
            SE("missing init_hash")
        cf = s.get("counterfactual")
        if st == "factual" and cf is not None:
            SE("factual manifest contains a counterfactual scenario (study types must not be mixed)")
        if st == "counterfactual" and not (
            isinstance(cf, dict) and isinstance(cf.get("removed_agent_ids"), list)
        ):
            SE("counterfactual manifest: scenario lacks counterfactual.removed_agent_ids")
        bounds = s.get("bounds_m")
        if bounds is not None and not (
            isinstance(bounds, list) and len(bounds) == 4 and all(_is_num(b) for b in bounds)
        ):
            SE("bounds_m must be [xmin, ymin, xmax, ymax]", level="warning")
        clips = s.get("clips")
        if not isinstance(clips, list) or not clips:
            SE("scenario has no clips")
            continue

        valid_clips = []
        model_seed: set[tuple] = set()
        for ci, c in enumerate(clips):
            cid = c.get("clip_id") if isinstance(c, dict) else None
            cwhere = f"{where}.clips[{cid or ci}]"
            rep.n_clips += 1
            errs: list[str] = []
            warns: list[str] = []
            if not isinstance(c, dict):
                rep.issues.append(Issue("error", cwhere, "clip must be an object"))
                continue
            model = c.get("model")
            if not isinstance(cid, str) or not cid:
                errs.append("missing clip_id")
            elif cid in seen_clip:
                errs.append(f"duplicate clip_id {cid!r} (clip_ids must be unique in a manifest)")
            if not isinstance(model, str) or not model:
                errs.append("missing model")
            else:
                if model not in KNOWN_MODELS:
                    warns.append(f"unknown model name {model!r}")
                if isinstance(cid, str) and model.lower() in cid.lower():
                    errs.append("clip_id contains the model name (must be opaque)")
                if (model, c.get("seed")) in model_seed:
                    errs.append(f"duplicate (model, seed) = ({model}, {c.get('seed')}) in scenario")
                model_seed.add((model, c.get("seed")))
            if c.get("init_hash") != ih:
                errs.append(
                    f"init_hash {c.get('init_hash')!r} != scenario init_hash {ih!r} "
                    "(clip does not start from the same initial state)"
                )
            if c.get("render_config_hash") != rch:
                errs.append(
                    f"render_config_hash {c.get('render_config_hash')!r} != manifest "
                    f"render.render_config_hash {rch!r}"
                )
            if not _is_num(c.get("duration_s")) or c["duration_s"] <= 0:
                errs.append("duration_s must be a positive number")
            if not _is_num(c.get("fps")) or c["fps"] <= 0:
                errs.append("fps must be a positive number")
            elif _is_num(render.get("fps")) and abs(c["fps"] - render["fps"]) > 1e-6:
                errs.append(f"fps {c['fps']} != render.fps {render['fps']}")
            mp4 = c.get("mp4")
            if not isinstance(mp4, str) or not mp4:
                errs.append("missing mp4 path")
            else:
                p = (base / mp4).resolve()
                if base not in p.parents:
                    errs.append(f"mp4 path {mp4!r} escapes the manifest directory")
                elif not p.is_file() or p.stat().st_size == 0:
                    errs.append(f"mp4 file missing or empty: {mp4}")
                else:
                    if isinstance(model, str) and model and model.lower() in p.name.lower():
                        errs.append("mp4 filename contains the model name (media must be blind)")
                    if p.suffix.lower() != ".mp4":
                        warns.append("mp4 path does not end in .mp4")
                    if probe:
                        info = _probe(p)
                        if info and "error" in info:
                            errs.append(f"ffprobe failed: {info['error']}")
                        elif info:
                            if info.get("codec") != "h264":
                                warns.append(f"codec is {info.get('codec')}, expected h264")
                            if info.get("pix_fmt") != "yuv420p":
                                warns.append(f"pix_fmt is {info.get('pix_fmt')}, expected yuv420p")
                            if _is_num(c.get("fps")) and abs(info["fps"] - c["fps"]) > 0.01:
                                errs.append(f"actual fps {info['fps']:.3f} != declared {c['fps']}")
                            if (
                                info.get("duration_s") is not None
                                and _is_num(c.get("duration_s"))
                                and abs(info["duration_s"] - c["duration_s"]) > 1.0 / max(c.get("fps") or 1, 1) + DURATION_TOL_S
                            ):
                                errs.append(
                                    f"actual duration {info['duration_s']:.3f}s != declared "
                                    f"{c['duration_s']}s"
                                )
            gif = c.get("gif")
            if gif and not (base / gif).is_file():
                warns.append(f"gif file missing: {gif} (gif is not used by the study)")
            if isinstance(cid, str) and cid:
                seen_clip.add(cid)
            for w in warns:
                rep.issues.append(Issue("warning", cwhere, w))
            for e in errs:
                rep.issues.append(Issue("error", cwhere, e))
            if errs:
                if isinstance(cid, str):
                    rep.invalid_clips.add(cid)
            else:
                valid_clips.append(c)

        # all clips of a scenario must share duration and fps (matched comparison)
        durs = {round(float(c["duration_s"]), 3) for c in valid_clips}
        fpss = {float(c["fps"]) for c in valid_clips}
        if len(durs) > 1 or len(fpss) > 1:
            SE(f"clips in scenario differ in duration {sorted(durs)} or fps {sorted(fpss)}")
            for c in valid_clips:
                rep.invalid_clips.add(c["clip_id"])
            continue
        if _is_num(s.get("horizon_s")) and durs and abs(next(iter(durs)) - s["horizon_s"]) > DURATION_TOL_S:
            rep.issues.append(
                Issue("warning", where, f"clip duration {next(iter(durs))} != horizon_s {s['horizon_s']}")
            )
        if len({c["model"] for c in valid_clips}) < 2:
            SE("fewer than two valid clips of different models; no comparison possible")
    return rep


def file_sha256(path: Path) -> str:
    return hashlib.sha256(Path(path).read_bytes()).hexdigest()
