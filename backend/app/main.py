"""FastAPI application: participant API, admin API, media and the built SPA.

Participant-facing responses NEVER include model names, file paths or pair types; clips are
addressed only by their opaque clip_id (/media/<clip_id>.mp4).
"""
from __future__ import annotations

import csv
import io
import json
import secrets
from collections import Counter, defaultdict
from datetime import datetime
from pathlib import Path
from typing import Literal, Optional

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import FileResponse, HTMLResponse, JSONResponse, Response as FResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from .assignment import ASSIGNMENT_VERSION, focal_and_other, ClipRef, ScenarioRef, assign_trials, derive_seed
from .config import Settings
from .db import (
    Clip, MediaSet, Participant, Response, Scenario, Study, StudySession, Trial,
    make_engine, make_sessionmaker, utcnow,
)
from .importer import ImportError_, import_manifest, revalidate_media_set
from .manifest import is_stars, validate_manifest

CHOICES = ("A", "B", "equal", "neither")
QUESTION = (
    "Which simulation more realistically represents how pedestrians would move in this situation?"
)
DEFAULT_INFO = (
    "In this study you will watch pairs of short top-down animations of pedestrians walking. "
    "Each pair starts from exactly the same situation. Watch both, then choose which one looks "
    "more like how real pedestrians would move. There are no right or wrong answers."
)
DEFAULT_CONSENT = (
    "Participation is voluntary and anonymous. We record only your choices and timing "
    "information, linked to a random identifier. No names, emails or IP addresses are stored. "
    "You may stop at any time."
)


# ----------------------------------------------------------------------------- schemas
class StartSessionIn(BaseModel):
    study_id: str
    consent: bool


class ResponseIn(BaseModel):
    choice: Optional[Literal["A", "B", "equal", "neither"]] = None
    skipped: bool = False
    skip_reason: Optional[str] = Field(default=None, max_length=200)
    replay_count: int = Field(default=0, ge=0, le=10000)
    client_duration_ms: Optional[int] = Field(default=None, ge=0)
    played_a: bool = False
    played_b: bool = False


class ImportIn(BaseModel):
    manifest_path: str
    allow_partial: bool = False
    probe: Optional[bool] = None


class StudyIn(BaseModel):
    study_id: str = Field(pattern=r"^[A-Za-z0-9_\-]{1,100}$")
    title: str
    version: str = "1"
    media_set_id: int
    trials_per_participant: int = Field(default=12, ge=1, le=500)
    include_ground_truth: bool = False
    max_repeats_per_scenario: int = Field(default=2, ge=1, le=100)
    study_seed: Optional[int] = None
    info_text: str = DEFAULT_INFO
    consent_text: str = DEFAULT_CONSENT
    enabled: bool = False


class StudyPatch(BaseModel):
    title: Optional[str] = None
    trials_per_participant: Optional[int] = Field(default=None, ge=1, le=500)
    include_ground_truth: Optional[bool] = None
    max_repeats_per_scenario: Optional[int] = Field(default=None, ge=1, le=100)
    info_text: Optional[str] = None
    consent_text: Optional[str] = None
    enabled: Optional[bool] = None


def iso(dt: Optional[datetime]) -> Optional[str]:
    return dt.isoformat() + "Z" if dt else None


def create_app(settings: Optional[Settings] = None) -> FastAPI:
    settings = settings or Settings()
    engine = make_engine(settings.database_url)
    SessionLocal = make_sessionmaker(engine)
    app = FastAPI(title="STARS simulator preference study", docs_url="/api/admin/docs",
                  openapi_url="/api/admin/openapi.json")
    app.state.settings = settings
    app.state.SessionLocal = SessionLocal

    def get_db():
        db = SessionLocal()
        try:
            yield db
        finally:
            db.close()

    def require_admin(
        x_admin_token: Optional[str] = Header(default=None),
        token: Optional[str] = Query(default=None),
    ):
        supplied = x_admin_token or token or ""
        if not secrets.compare_digest(supplied, settings.admin_token):
            raise HTTPException(401, "admin token required")

    # ------------------------------------------------------------------ helpers
    def scenario_refs(db: Session, media_set_id: int) -> list[ScenarioRef]:
        rows = db.execute(
            select(Scenario, Clip).join(Clip, Clip.scenario_pk == Scenario.id)
            .where(Scenario.media_set_id == media_set_id, Clip.valid.is_(True))
        ).all()
        by: dict[int, list] = defaultdict(list)
        sid = {}
        for sc, c in rows:
            by[sc.id].append(ClipRef(c.id, c.model, c.seed))
            sid[sc.id] = sc.scenario_id
        return [ScenarioRef(k, sid[k], tuple(v)) for k, v in sorted(by.items())]

    def session_state(db: Session, sess: StudySession) -> dict:
        trials = sess.trials
        done = sum(1 for t in trials if t.response is not None)
        nxt = next((t for t in trials if t.response is None), None)
        if nxt is None and sess.completed_at is None:
            sess.completed_at = utcnow()
            db.commit()
        study = db.get(Study, sess.study_id)
        out = {
            "session_id": sess.id,
            "study_id": sess.study_id,
            "n_trials": len(trials),
            "n_done": done,
            "completed": nxt is None,
            "question": QUESTION,
            "study_title": study.title,
            "trial": None,
        }
        if nxt is not None:
            if nxt.first_shown_at is None:
                nxt.first_shown_at = utcnow()
                db.commit()
            out["trial"] = {
                "trial_id": nxt.id,
                "index": nxt.position,
                "clip_a": {"clip_id": nxt.clip_a.clip_id, "url": f"/media/{nxt.clip_a.clip_id}.mp4"},
                "clip_b": {"clip_id": nxt.clip_b.clip_id, "url": f"/media/{nxt.clip_b.clip_id}.mp4"},
                "duration_s": nxt.clip_a.duration_s,
            }
        return out

    def get_session(db: Session, session_id: str) -> StudySession:
        sess = db.get(StudySession, session_id)
        if sess is None:
            raise HTTPException(404, "session not found")
        sess.last_seen_at = utcnow()
        return sess

    # ------------------------------------------------------------------ participant API
    @app.get("/api/health")
    def health():
        return {"ok": True}

    @app.get("/api/studies/{study_id}")
    def public_study(study_id: str, db: Session = Depends(get_db)):
        st = db.get(Study, study_id)
        if st is None:
            raise HTTPException(404, "study not found")
        return {
            "study_id": st.id, "title": st.title, "enabled": st.enabled,
            "info_text": st.info_text, "consent_text": st.consent_text,
            "trials_per_participant": st.trials_per_participant, "question": QUESTION,
        }

    @app.post("/api/sessions")
    def start_session(body: StartSessionIn, db: Session = Depends(get_db)):
        if not body.consent:
            raise HTTPException(400, "consent is required to participate")
        st = db.get(Study, body.study_id)
        if st is None:
            raise HTTPException(404, "study not found")
        if not st.enabled:
            raise HTTPException(403, "study is not currently open")
        refs = scenario_refs(db, st.media_set_id)
        for attempt in range(5):
            last = db.scalar(
                select(func.max(StudySession.ordinal)).where(StudySession.study_id == st.id)
            )
            ordinal = 0 if last is None else last + 1
            try:
                plan = assign_trials(
                    refs, study_seed=st.study_seed, ordinal=ordinal,
                    n_trials=st.trials_per_participant,
                    include_ground_truth=st.include_ground_truth,
                    max_repeats_per_scenario=st.max_repeats_per_scenario,
                )
            except ValueError as exc:
                raise HTTPException(409, f"study cannot assign trials: {exc}")
            p = Participant(id="p_" + secrets.token_hex(8))
            sess = StudySession(
                id=secrets.token_urlsafe(24), participant_id=p.id, study_id=st.id,
                study_version=st.version, ordinal=ordinal,
                assignment_seed=derive_seed("participant", st.study_seed, ordinal),
                assignment_version=ASSIGNMENT_VERSION,
            )
            db.add_all([p, sess])
            for pt in plan:
                db.add(Trial(
                    id="t_" + secrets.token_hex(8), session_id=sess.id, position=pt.position,
                    scenario_pk=pt.scenario_pk, clip_a_pk=pt.clip_a_pk, clip_b_pk=pt.clip_b_pk,
                    pair_type=pt.pair_type,
                ))
            try:
                db.commit()
                break
            except IntegrityError:  # concurrent ordinal race -> retry
                db.rollback()
        else:
            raise HTTPException(503, "could not create session, please retry")
        db.refresh(sess)
        return session_state(db, sess)

    @app.get("/api/sessions/{session_id}")
    def resume_session(session_id: str, db: Session = Depends(get_db)):
        return session_state(db, get_session(db, session_id))

    @app.post("/api/sessions/{session_id}/trials/{trial_id}/response")
    def submit(session_id: str, trial_id: str, body: ResponseIn, db: Session = Depends(get_db)):
        sess = get_session(db, session_id)
        trial = db.get(Trial, trial_id)
        if trial is None or trial.session_id != sess.id:
            raise HTTPException(404, "trial not found in this session")
        if trial.response is not None:
            return JSONResponse(
                status_code=409,
                content={"detail": "response already recorded for this trial",
                         "state": session_state(db, sess)},
            )
        nxt = next((t for t in sess.trials if t.response is None), None)
        if nxt is not None and nxt.id != trial.id:
            raise HTTPException(409, "trials must be answered in order")
        if body.skipped:
            status, choice = "skipped", None
        else:
            if body.choice not in CHOICES:
                raise HTTPException(422, "choice required")
            if not (body.played_a and body.played_b):
                raise HTTPException(422, "both clips must be played in full before responding")
            status, choice = "completed", body.choice
        now = utcnow()
        server_ms = (
            int((now - trial.first_shown_at).total_seconds() * 1000) if trial.first_shown_at else None
        )
        db.add(Response(
            trial_id=trial.id, status=status, choice=choice, replay_count=body.replay_count,
            client_duration_ms=body.client_duration_ms, server_duration_ms=server_ms,
            skip_reason=body.skip_reason if body.skipped else None, submitted_at=now,
        ))
        try:
            db.commit()
        except IntegrityError:
            db.rollback()
            db.expire_all()
            return JSONResponse(
                status_code=409,
                content={"detail": "response already recorded for this trial",
                         "state": session_state(db, get_session(db, session_id))},
            )
        db.expire_all()
        return session_state(db, get_session(db, session_id))

    @app.get("/media/{clip_file}")
    def media(clip_file: str, db: Session = Depends(get_db)):
        if not clip_file.endswith(".mp4"):
            raise HTTPException(404)
        clip = db.scalar(select(Clip).where(Clip.clip_id == clip_file[:-4]))
        if clip is None or not clip.valid or not Path(clip.mp4_path).is_file():
            raise HTTPException(404, "clip not found")
        # No filename / content-disposition: the on-disk path is private.
        return FileResponse(clip.mp4_path, media_type="video/mp4",
                            headers={"Cache-Control": "private, max-age=3600"})

    # ------------------------------------------------------------------ admin API
    admin = [Depends(require_admin)]

    @app.post("/api/admin/manifests/validate", dependencies=admin)
    def admin_validate(body: ImportIn):
        return validate_manifest(body.manifest_path, probe=body.probe).as_dict()

    @app.post("/api/admin/manifests/import", dependencies=admin)
    def admin_import(body: ImportIn, db: Session = Depends(get_db)):
        try:
            ms, rep = import_manifest(db, body.manifest_path, allow_partial=body.allow_partial,
                                      probe=body.probe)
        except ImportError_ as exc:
            db.rollback()
            return JSONResponse(status_code=422, content={"detail": exc.message, "report": exc.report})
        return {"media_set_id": ms.id, "report": rep}

    def media_set_summary(db: Session, ms: MediaSet) -> dict:
        n_clips = Counter()
        datasets = Counter()
        for sc in ms.scenarios:
            datasets[sc.dataset] += 1
            for c in sc.clips:
                n_clips[c.model] += 1
        return {
            "media_set_id": ms.id, "benchmark_run_id": ms.benchmark_run_id,
            "study_type": ms.study_type, "schema_version": ms.schema_version,
            "manifest_path": ms.manifest_path, "is_demo": ms.is_demo,
            "imported_at": iso(ms.imported_at), "n_scenarios": len(ms.scenarios),
            "clips_per_model": dict(n_clips), "scenarios_per_dataset": dict(datasets),
            "n_warnings": len(ms.validation_report.get("warnings", [])),
            "invalid_clips": ms.validation_report.get("invalid_clips", []),
        }

    @app.get("/api/admin/media_sets", dependencies=admin)
    def admin_media_sets(db: Session = Depends(get_db)):
        return [media_set_summary(db, ms) for ms in db.scalars(select(MediaSet)).all()]

    @app.post("/api/admin/media_sets/{ms_id}/revalidate", dependencies=admin)
    def admin_revalidate(ms_id: int, db: Session = Depends(get_db)):
        ms = db.get(MediaSet, ms_id)
        if ms is None:
            raise HTTPException(404)
        return revalidate_media_set(db, ms)

    def study_dict(st: Study) -> dict:
        return {
            "study_id": st.id, "title": st.title, "version": st.version,
            "study_type": st.study_type, "media_set_id": st.media_set_id,
            "trials_per_participant": st.trials_per_participant,
            "include_ground_truth": st.include_ground_truth,
            "max_repeats_per_scenario": st.max_repeats_per_scenario,
            "study_seed": st.study_seed, "assignment_version": st.assignment_version,
            "info_text": st.info_text, "consent_text": st.consent_text,
            "enabled": st.enabled, "created_at": iso(st.created_at),
        }

    @app.post("/api/admin/studies", dependencies=admin)
    def admin_create_study(body: StudyIn, db: Session = Depends(get_db)):
        if db.get(Study, body.study_id):
            raise HTTPException(409, "study_id already exists (create a new id for a new batch)")
        ms = db.get(MediaSet, body.media_set_id)
        if ms is None:
            raise HTTPException(404, "media set not found")
        refs = scenario_refs(db, ms.id)
        try:  # make sure the configuration can produce trials at all
            assign_trials(refs, study_seed=0, ordinal=0, n_trials=body.trials_per_participant,
                          include_ground_truth=body.include_ground_truth,
                          max_repeats_per_scenario=body.max_repeats_per_scenario)
        except ValueError as exc:
            raise HTTPException(422, str(exc))
        st = Study(
            id=body.study_id, title=body.title, version=body.version, study_type=ms.study_type,
            media_set_id=ms.id, trials_per_participant=body.trials_per_participant,
            include_ground_truth=body.include_ground_truth,
            max_repeats_per_scenario=body.max_repeats_per_scenario,
            study_seed=body.study_seed if body.study_seed is not None else derive_seed("study", body.study_id),
            assignment_version=ASSIGNMENT_VERSION, info_text=body.info_text,
            consent_text=body.consent_text, enabled=body.enabled,
        )
        db.add(st)
        db.commit()
        return study_dict(st)

    @app.get("/api/admin/studies", dependencies=admin)
    def admin_studies(db: Session = Depends(get_db)):
        return [study_dict(s) for s in db.scalars(select(Study)).all()]

    @app.patch("/api/admin/studies/{study_id}", dependencies=admin)
    def admin_patch_study(study_id: str, body: StudyPatch, db: Session = Depends(get_db)):
        st = db.get(Study, study_id)
        if st is None:
            raise HTTPException(404)
        for k, v in body.model_dump(exclude_none=True).items():
            setattr(st, k, v)  # changes apply to NEW sessions only; existing plans are stored
        db.commit()
        return study_dict(st)

    def response_rows(db: Session, study_id: str, include_pending: bool = False) -> list[dict]:
        st = db.get(Study, study_id)
        if st is None:
            raise HTTPException(404, "study not found")
        q = (
            select(Trial, StudySession)
            .join(StudySession, Trial.session_id == StudySession.id)
            .where(StudySession.study_id == study_id)
            .order_by(StudySession.ordinal, Trial.position)
        )
        rows = []
        for t, s in db.execute(q).all():
            r = t.response
            if r is None and not include_pending:
                continue
            ma, mb = t.clip_a.model, t.clip_b.model
            choice = r.choice if r else None
            chosen_model = {"A": ma, "B": mb}.get(choice) if choice else None
            stars = ma if is_stars(ma) else (mb if is_stars(mb) else None)
            stars_side = ("A" if is_stars(ma) else "B") if stars else None
            if stars and choice in ("A", "B"):
                stars_outcome = "win" if choice == stars_side else "loss"
            elif stars and choice == "equal":
                stars_outcome = "tie"
            elif stars and choice == "neither":
                stars_outcome = "neither"
            else:
                stars_outcome = None
            rows.append({
                "study_id": st.id, "study_version": s.study_version, "study_type": st.study_type,
                "benchmark_run_id": st.media_set.benchmark_run_id,
                "participant_id": s.participant_id, "session_id": s.id[:12],
                "session_ordinal": s.ordinal, "assignment_seed": s.assignment_seed,
                "assignment_version": s.assignment_version,
                "trial_id": t.id, "trial_position": t.position,
                "scenario_id": t.scenario.scenario_id, "dataset": t.scenario.dataset,
                "pair_type": t.pair_type,
                "clip_a_id": t.clip_a.clip_id, "clip_b_id": t.clip_b.clip_id,
                "model_a": ma, "model_b": mb, "seed_a": t.clip_a.seed, "seed_b": t.clip_b.seed,
                "left_model": ma, "right_model": mb,
                "stars_model": stars, "stars_side": stars_side,
                "opponent_model": (mb if stars_side == "A" else ma) if stars else None,
                "status": r.status if r else "pending",
                "choice": choice, "chosen_model": chosen_model, "stars_outcome": stars_outcome,
                "replay_count": r.replay_count if r else None,
                "client_duration_ms": r.client_duration_ms if r else None,
                "server_duration_ms": r.server_duration_ms if r else None,
                "skip_reason": r.skip_reason if r else None,
                "trial_first_shown_at": iso(t.first_shown_at),
                "submitted_at": iso(r.submitted_at) if r else None,
                "session_started_at": iso(s.started_at),
                "session_completed_at": iso(s.completed_at),
            })
        return rows

    @app.get("/api/admin/studies/{study_id}/stats", dependencies=admin)
    def admin_stats(study_id: str, db: Session = Depends(get_db)):
        st = db.get(Study, study_id)
        if st is None:
            raise HTTPException(404)
        sessions = db.scalars(select(StudySession).where(StudySession.study_id == study_id)).all()
        completed = [s for s in sessions if s.completed_at is not None]
        incomplete = []
        for s in sessions:
            if s.completed_at is None:
                n_done = sum(1 for t in s.trials if t.response is not None)
                incomplete.append({
                    "session": s.id[:12], "participant_id": s.participant_id,
                    "n_done": n_done, "n_trials": len(s.trials),
                    "started_at": iso(s.started_at), "last_seen_at": iso(s.last_seen_at),
                })
        rows = response_rows(db, study_id, include_pending=True)
        side = Counter()  # side ("A"=left) of the focal model: STARS, or the baseline vs GT
        for r in rows:
            focal, _ = focal_and_other(r["model_a"], r["model_b"])
            side["A" if r["model_a"] == focal else "B"] += 1
        choices_by_side = Counter(r["choice"] for r in rows if r["choice"])
        prefs: dict = defaultdict(Counter)
        scen_counts = Counter(r["scenario_id"] for r in rows)
        pair_counts = Counter(f"{r['model_a']} | {r['model_b']}" for r in rows)
        for r in rows:
            if r["stars_outcome"]:
                prefs[f"{r['stars_model']} vs {r['opponent_model']}"][r["stars_outcome"]] += 1
            elif r["pair_type"] == "baseline_vs_gt" and r["choice"]:
                bl = r["model_a"] if r["model_b"] == "ground_truth" else r["model_b"]
                o = {"equal": "tie", "neither": "neither"}.get(r["choice"])
                if o is None:
                    o = "win" if r["chosen_model"] == bl else "loss"
                prefs[f"{bl} vs ground_truth"][o] += 1
        return {
            "study": study_dict(st),
            "n_sessions": len(sessions), "n_completed": len(completed),
            "n_incomplete": len(incomplete), "incomplete_sessions": incomplete,
            "n_responses": sum(1 for r in rows if r["status"] != "pending"),
            "n_skipped": sum(1 for r in rows if r["status"] == "skipped"),
            "focal_side_balance": dict(side),
            "choice_counts": dict(choices_by_side),
            "trials_per_scenario": dict(scen_counts),
            "trials_per_model_pair_left_right": dict(pair_counts),
            "aggregate_preferences": {k: dict(v) for k, v in sorted(prefs.items())},
        }

    @app.get("/api/admin/studies/{study_id}/export.json", dependencies=admin)
    def export_json(study_id: str, include_pending: bool = False, db: Session = Depends(get_db)):
        st = db.get(Study, study_id)
        rows = response_rows(db, study_id, include_pending)
        payload = {"study": study_dict(st), "exported_utc": iso(utcnow()),
                   "n_rows": len(rows), "responses": rows}
        return FResponse(
            json.dumps(payload, indent=1), media_type="application/json",
            headers={"Content-Disposition": f'attachment; filename="{study_id}_responses.json"'},
        )

    @app.get("/api/admin/studies/{study_id}/export.csv", dependencies=admin)
    def export_csv(study_id: str, include_pending: bool = False, db: Session = Depends(get_db)):
        rows = response_rows(db, study_id, include_pending)
        buf = io.StringIO()
        fields = list(rows[0].keys()) if rows else ["study_id"]
        w = csv.DictWriter(buf, fieldnames=fields)
        w.writeheader()
        w.writerows(rows)
        return FResponse(
            buf.getvalue(), media_type="text/csv",
            headers={"Content-Disposition": f'attachment; filename="{study_id}_responses.csv"'},
        )

    # ------------------------------------------------------------------ SPA
    dist = settings.frontend_dist

    @app.get("/{full_path:path}", include_in_schema=False)
    def spa(full_path: str, request: Request):
        if full_path.startswith(("api/", "media/")):
            raise HTTPException(404)
        if dist.is_dir():
            f = (dist / full_path).resolve()
            if full_path and dist.resolve() in f.parents and f.is_file():
                return FileResponse(f)
            index = dist / "index.html"
            if index.is_file():
                return FileResponse(index, headers={"Cache-Control": "no-cache"})
        return HTMLResponse(
            "<h1>Frontend not built</h1><p>Run <code>./run_local.sh</code> or "
            "<code>make build</code>.</p>", status_code=503,
        )

    return app


app = None


def get_app() -> FastAPI:  # uvicorn --factory app.main:get_app
    return create_app()
