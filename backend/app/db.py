"""Database models (SQLAlchemy 2.0). Portable SQL only: SQLite by default, Postgres by URL."""
from __future__ import annotations

from datetime import datetime, timezone
from pathlib import Path
from typing import Optional

from sqlalchemy import (
    JSON,
    Boolean,
    DateTime,
    Float,
    ForeignKey,
    Integer,
    String,
    Text,
    UniqueConstraint,
    create_engine,
    event,
)
from sqlalchemy.orm import DeclarativeBase, Mapped, mapped_column, relationship, sessionmaker


def utcnow() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


class Base(DeclarativeBase):
    pass


class MediaSet(Base):
    """One imported manifest (one benchmark run, one study_type)."""

    __tablename__ = "media_sets"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    benchmark_run_id: Mapped[str] = mapped_column(String(200))
    schema_version: Mapped[str] = mapped_column(String(20))
    study_type: Mapped[str] = mapped_column(String(20))
    manifest_path: Mapped[str] = mapped_column(Text)
    manifest_sha256: Mapped[str] = mapped_column(String(64), unique=True)
    render_config_hash: Mapped[str] = mapped_column(String(200))
    render: Mapped[dict] = mapped_column(JSON)
    is_demo: Mapped[bool] = mapped_column(Boolean, default=False)
    validation_report: Mapped[dict] = mapped_column(JSON)
    imported_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    scenarios: Mapped[list["Scenario"]] = relationship(back_populates="media_set")


class Scenario(Base):
    __tablename__ = "scenarios"
    __table_args__ = (UniqueConstraint("media_set_id", "scenario_id"),)
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    media_set_id: Mapped[int] = mapped_column(ForeignKey("media_sets.id"))
    scenario_id: Mapped[str] = mapped_column(String(200))
    dataset: Mapped[str] = mapped_column(String(50))
    recording: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    num_pedestrians: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    horizon_s: Mapped[Optional[float]] = mapped_column(Float, nullable=True)
    init_hash: Mapped[str] = mapped_column(String(200))
    counterfactual: Mapped[Optional[dict]] = mapped_column(JSON, nullable=True)
    meta: Mapped[dict] = mapped_column(JSON, default=dict)
    media_set: Mapped[MediaSet] = relationship(back_populates="scenarios")
    clips: Mapped[list["Clip"]] = relationship(back_populates="scenario")


class Clip(Base):
    __tablename__ = "clips"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    clip_id: Mapped[str] = mapped_column(String(100), unique=True, index=True)  # opaque, public
    scenario_pk: Mapped[int] = mapped_column(ForeignKey("scenarios.id"))
    model: Mapped[str] = mapped_column(String(100))  # PRIVATE
    seed: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    mp4_path: Mapped[str] = mapped_column(Text)  # absolute, PRIVATE
    duration_s: Mapped[float] = mapped_column(Float)
    fps: Mapped[float] = mapped_column(Float)
    valid: Mapped[bool] = mapped_column(Boolean, default=True)
    scenario: Mapped[Scenario] = relationship(back_populates="clips")


class Study(Base):
    """A study (= one batch/version). factual and counterfactual are always separate studies."""

    __tablename__ = "studies"
    id: Mapped[str] = mapped_column(String(100), primary_key=True)  # slug used in the URL
    title: Mapped[str] = mapped_column(String(300))
    version: Mapped[str] = mapped_column(String(50), default="1")
    study_type: Mapped[str] = mapped_column(String(20))
    media_set_id: Mapped[int] = mapped_column(ForeignKey("media_sets.id"))
    trials_per_participant: Mapped[int] = mapped_column(Integer, default=12)
    include_ground_truth: Mapped[bool] = mapped_column(Boolean, default=False)
    max_repeats_per_scenario: Mapped[int] = mapped_column(Integer, default=2)
    study_seed: Mapped[int] = mapped_column(Integer, default=0)
    assignment_version: Mapped[str] = mapped_column(String(20))
    info_text: Mapped[str] = mapped_column(Text, default="")
    consent_text: Mapped[str] = mapped_column(Text, default="")
    enabled: Mapped[bool] = mapped_column(Boolean, default=False)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    media_set: Mapped[MediaSet] = relationship()


class Participant(Base):
    """Pseudonymous participant: a random id only, no PII."""

    __tablename__ = "participants"
    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    created_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)


class StudySession(Base):
    __tablename__ = "sessions"
    __table_args__ = (UniqueConstraint("study_id", "ordinal"),)
    id: Mapped[str] = mapped_column(String(64), primary_key=True)  # secret resume token
    participant_id: Mapped[str] = mapped_column(ForeignKey("participants.id"))
    study_id: Mapped[str] = mapped_column(ForeignKey("studies.id"))
    study_version: Mapped[str] = mapped_column(String(50))
    ordinal: Mapped[int] = mapped_column(Integer)
    assignment_seed: Mapped[int] = mapped_column(Integer)
    assignment_version: Mapped[str] = mapped_column(String(20))
    consented_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    started_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    completed_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    last_seen_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    trials: Mapped[list["Trial"]] = relationship(
        back_populates="session", order_by="Trial.position"
    )


class Trial(Base):
    __tablename__ = "trials"
    __table_args__ = (UniqueConstraint("session_id", "position"),)
    id: Mapped[str] = mapped_column(String(64), primary_key=True)  # opaque public id
    session_id: Mapped[str] = mapped_column(ForeignKey("sessions.id"))
    position: Mapped[int] = mapped_column(Integer)
    scenario_pk: Mapped[int] = mapped_column(ForeignKey("scenarios.id"))
    clip_a_pk: Mapped[int] = mapped_column(ForeignKey("clips.id"))  # left = "Simulation A"
    clip_b_pk: Mapped[int] = mapped_column(ForeignKey("clips.id"))  # right = "Simulation B"
    pair_type: Mapped[str] = mapped_column(String(40))
    first_shown_at: Mapped[Optional[datetime]] = mapped_column(DateTime, nullable=True)
    session: Mapped[StudySession] = relationship(back_populates="trials")
    scenario: Mapped[Scenario] = relationship()
    clip_a: Mapped[Clip] = relationship(foreign_keys=[clip_a_pk])
    clip_b: Mapped[Clip] = relationship(foreign_keys=[clip_b_pk])
    response: Mapped[Optional["Response"]] = relationship(back_populates="trial", uselist=False)


class Response(Base):
    """At most one response per trial (unique trial_id => duplicate-submission protection)."""

    __tablename__ = "responses"
    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    trial_id: Mapped[str] = mapped_column(ForeignKey("trials.id"), unique=True)
    status: Mapped[str] = mapped_column(String(20))  # completed | skipped
    choice: Mapped[Optional[str]] = mapped_column(String(20), nullable=True)  # A|B|equal|neither
    replay_count: Mapped[int] = mapped_column(Integer, default=0)
    client_duration_ms: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    server_duration_ms: Mapped[Optional[int]] = mapped_column(Integer, nullable=True)
    skip_reason: Mapped[Optional[str]] = mapped_column(String(200), nullable=True)
    submitted_at: Mapped[datetime] = mapped_column(DateTime, default=utcnow)
    trial: Mapped[Trial] = relationship(back_populates="response")


def make_engine(url: str):
    kwargs = {}
    if url.startswith("sqlite"):
        if url.startswith("sqlite:///") and ":memory:" not in url:
            Path(url[len("sqlite:///"):]).parent.mkdir(parents=True, exist_ok=True)
        kwargs["connect_args"] = {"check_same_thread": False}
    engine = create_engine(url, future=True, **kwargs)
    if url.startswith("sqlite"):

        @event.listens_for(engine, "connect")
        def _fk_on(dbapi_conn, _):  # pragma: no cover - trivial
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA foreign_keys=ON")
            cur.execute("PRAGMA journal_mode=WAL")
            cur.close()

    return engine


def make_sessionmaker(engine):
    Base.metadata.create_all(engine)
    return sessionmaker(bind=engine, expire_on_commit=False, future=True)
