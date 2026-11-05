#!/usr/bin/env python3
"""Idempotently import the synthetic DEMO manifests and create two enabled demo studies:
demo-factual and demo-counterfactual. Uses the same DB settings as the server."""
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from sqlalchemy import select  # noqa: E402

from app.assignment import ASSIGNMENT_VERSION, derive_seed  # noqa: E402
from app.config import Settings  # noqa: E402
from app.db import MediaSet, Study, make_engine, make_sessionmaker  # noqa: E402
from app.importer import ImportError_, import_manifest  # noqa: E402
from app.main import DEFAULT_CONSENT, DEFAULT_INFO  # noqa: E402

DEMO_NOTE = ("\n\n[DEMO] These animations are SYNTHETIC demo data used to test the study software; "
             "they are not outputs of the models under evaluation.")


def main():
    s = Settings()
    db = make_sessionmaker(make_engine(s.database_url))()
    for kind, n in (("factual", 8), ("counterfactual", 6)):
        mpath = (ROOT / "demo" / "media" / kind / "manifest.json").resolve()
        ms = db.scalar(select(MediaSet).where(MediaSet.manifest_path == str(mpath)))
        if ms is None:
            try:
                ms, rep = import_manifest(db, mpath)
                print(f"imported {mpath} -> media set {ms.id} ({len(rep['warnings'])} warnings)")
            except ImportError_ as e:
                print("IMPORT FAILED:", e.message, e.report.get("errors", [])[:5])
                sys.exit(1)
        sid = f"demo-{kind}"
        if db.get(Study, sid) is None:
            db.add(Study(id=sid, title=f"Pedestrian simulation realism (DEMO, {kind})", version="demo-1",
                         study_type=ms.study_type, media_set_id=ms.id, trials_per_participant=n,
                         include_ground_truth=(kind == "factual"), max_repeats_per_scenario=2,
                         study_seed=derive_seed("study", sid), assignment_version=ASSIGNMENT_VERSION,
                         info_text=DEFAULT_INFO + DEMO_NOTE, consent_text=DEFAULT_CONSENT, enabled=True))
            db.commit()
            print(f"created study {sid}")
    print("demo ready")


if __name__ == "__main__":
    main()
