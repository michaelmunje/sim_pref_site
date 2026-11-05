"""Import a validated manifest into the database."""
from __future__ import annotations

from pathlib import Path

from sqlalchemy import select
from sqlalchemy.orm import Session

from .db import Clip, MediaSet, Scenario
from .manifest import ValidationReport, validate_manifest


class ImportError_(Exception):
    def __init__(self, report: dict, message: str):
        super().__init__(message)
        self.report = report
        self.message = message


def import_manifest(
    db: Session, manifest_path: str | Path, *, allow_partial: bool = False, probe=None
) -> tuple[MediaSet, dict]:
    rep: ValidationReport = validate_manifest(manifest_path, probe=probe)
    d = rep.as_dict()
    if rep.fatal:
        raise ImportError_(d, "manifest rejected: manifest-level errors")
    if rep.has_item_errors and not allow_partial:
        raise ImportError_(
            d, "manifest has invalid clips/scenarios; fix them or import with allow_partial=true"
        )
    if not rep.usable_scenarios():
        raise ImportError_(d, "manifest has no usable scenarios")
    existing = db.scalar(select(MediaSet).where(MediaSet.manifest_sha256 == rep.manifest_sha256))
    if existing:
        raise ImportError_(d | {"existing_media_set_id": existing.id}, "manifest already imported")
    m = rep.manifest
    usable = rep.usable_scenarios()
    clip_ids = [c["clip_id"] for s in usable for c in s["clips"] if c["clip_id"] not in rep.invalid_clips]
    clash = db.scalars(select(Clip.clip_id).where(Clip.clip_id.in_(clip_ids))).all()
    if clash:
        raise ImportError_(d, f"clip_ids already present from another manifest: {sorted(clash)[:10]}")

    base = Path(rep.manifest_path).parent
    ms = MediaSet(
        benchmark_run_id=m["benchmark_run_id"],
        schema_version=m["schema_version"],
        study_type=m["study_type"],
        manifest_path=rep.manifest_path,
        manifest_sha256=rep.manifest_sha256,
        render_config_hash=m["render"]["render_config_hash"],
        render=m["render"],
        is_demo=bool(m.get("demo", False)),
        validation_report=d,
    )
    db.add(ms)
    db.flush()
    for s in usable:
        sc = Scenario(
            media_set_id=ms.id,
            scenario_id=s["scenario_id"],
            dataset=s.get("dataset", ""),
            recording=s.get("recording"),
            num_pedestrians=s.get("num_pedestrians"),
            horizon_s=s.get("horizon_s"),
            init_hash=s["init_hash"],
            counterfactual=s.get("counterfactual"),
            meta={k: v for k, v in s.items() if k not in ("clips",)},
        )
        db.add(sc)
        db.flush()
        for c in s["clips"]:
            if c["clip_id"] in rep.invalid_clips:
                continue
            db.add(
                Clip(
                    clip_id=c["clip_id"], scenario_pk=sc.id, model=c["model"], seed=c.get("seed"),
                    mp4_path=str((base / c["mp4"]).resolve()), duration_s=float(c["duration_s"]),
                    fps=float(c["fps"]), valid=True,
                )
            )
    db.commit()
    return ms, d


def revalidate_media_set(db: Session, ms: MediaSet) -> dict:
    """Re-check that every imported clip file still exists; mark missing clips invalid."""
    missing = []
    n = 0
    for sc in ms.scenarios:
        for c in sc.clips:
            n += 1
            ok = Path(c.mp4_path).is_file() and Path(c.mp4_path).stat().st_size > 0
            if not ok:
                missing.append(c.clip_id)
            c.valid = ok
    db.commit()
    return {"media_set_id": ms.id, "n_clips": n, "missing_clips": missing, "ok": not missing}
