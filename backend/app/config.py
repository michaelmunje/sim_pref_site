"""Runtime configuration, read from environment variables (or a .env-style shell export).

PREFSTUDY_DATABASE_URL   SQLAlchemy URL. Default: sqlite:///<repo>/data/prefstudy.db
                         Postgres works unchanged, e.g. postgresql+psycopg://user:pw@host/db
PREFSTUDY_ADMIN_TOKEN    Token required for every /api/admin call (header X-Admin-Token).
                         If unset, a development token "dev-admin-token" is used and a warning
                         is logged; never deploy without setting it.
PREFSTUDY_FRONTEND_DIST  Directory with the built frontend (default <repo>/frontend/dist).
PREFSTUDY_MANIFEST_ROOTS Optional ':'-separated list of directories manifests may be imported
                         from (default: no restriction; admin-only endpoint anyway).
"""
from __future__ import annotations

import logging
import os
from dataclasses import dataclass, field
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[2]
log = logging.getLogger("prefstudy")

DEV_ADMIN_TOKEN = "dev-admin-token"


@dataclass
class Settings:
    database_url: str = field(
        default_factory=lambda: os.environ.get(
            "PREFSTUDY_DATABASE_URL", f"sqlite:///{REPO_ROOT / 'data' / 'prefstudy.db'}"
        )
    )
    admin_token: str = field(
        default_factory=lambda: os.environ.get("PREFSTUDY_ADMIN_TOKEN", "")
    )
    frontend_dist: Path = field(
        default_factory=lambda: Path(
            os.environ.get("PREFSTUDY_FRONTEND_DIST", REPO_ROOT / "frontend" / "dist")
        )
    )
    manifest_roots: list[Path] = field(
        default_factory=lambda: [
            Path(p) for p in os.environ.get("PREFSTUDY_MANIFEST_ROOTS", "").split(":") if p
        ]
    )

    def __post_init__(self) -> None:
        if not self.admin_token:
            log.warning(
                "PREFSTUDY_ADMIN_TOKEN not set; using development token %r", DEV_ADMIN_TOKEN
            )
            self.admin_token = DEV_ADMIN_TOKEN
