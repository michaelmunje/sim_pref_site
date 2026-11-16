#!/usr/bin/env python3
"""Idempotently import the real-media PILOT manifest (pilot/manifest.json, 2 scenarios x 2 clips rendered by the
STARS ETH/UCY benchmark) and create the enabled study ``pilot`` with 2 trials per participant.
Uses the same DB settings as the server.

    python scripts/seed_pilot.py      # then open http://127.0.0.1:8000/study/pilot
"""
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

PILOT_NOTE = "\n\n[PILOT] Two practice questions to test the study site; responses are not part of the study."


def main():
    db = make_sessionmaker(make_engine(Settings().database_url))()
    mpath = (ROOT / "pilot" / "manifest.json").resolve()
    ms = db.scalar(select(MediaSet).where(MediaSet.manifest_path == str(mpath)))
    if ms is None:
        try:
            ms, rep = import_manifest(db, mpath)
            print(f"imported {mpath} -> media set {ms.id} ({len(rep['warnings'])} warnings)")
        except ImportError_ as e:
            print("IMPORT FAILED:", e.message, e.report.get("errors", [])[:5])
            sys.exit(1)
    if db.get(Study, "pilot") is None:
        db.add(Study(id="pilot", title="Pedestrian simulation realism (pilot)", version="pilot-1",
                     study_type=ms.study_type, media_set_id=ms.id, trials_per_participant=2,
                     include_ground_truth=True, max_repeats_per_scenario=1,
                     study_seed=derive_seed("study", "pilot"), assignment_version=ASSIGNMENT_VERSION,
                     info_text=DEFAULT_INFO + PILOT_NOTE, consent_text=DEFAULT_CONSENT, enabled=True))
        db.commit()
        print("created study pilot")
    print("pilot ready: /study/pilot")


if __name__ == "__main__":
    main()
