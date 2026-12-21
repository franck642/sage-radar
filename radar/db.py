"""Base de données SQLite : schéma, connexion et opérations de base."""
from __future__ import annotations

import json
import sqlite3
from pathlib import Path
from typing import Optional

from radar.models import RawListing
from radar.utils import canonicalize_url, content_hash, utcnow_iso

SCHEMA = """
CREATE TABLE IF NOT EXISTS meta (
    key   TEXT PRIMARY KEY,
    value TEXT
);

CREATE TABLE IF NOT EXISTS source (
    id            INTEGER PRIMARY KEY,
    name          TEXT NOT NULL UNIQUE,
    kind          TEXT NOT NULL,
    zone          INTEGER NOT NULL,
    priority      INTEGER NOT NULL DEFAULT 5,
    is_active     INTEGER NOT NULL DEFAULT 1,
    config_json   TEXT,
    last_success_at TEXT,
    last_error    TEXT
);

CREATE TABLE IF NOT EXISTS search_run (
    id          INTEGER PRIMARY KEY,
    trigger     TEXT NOT NULL CHECK (trigger IN ('scheduled','manual','retry')),
    started_at  TEXT NOT NULL,
    finished_at TEXT,
    status      TEXT NOT NULL DEFAULT 'running'
                CHECK (status IN ('running','success','partial','failed')),
    attempt     INTEGER NOT NULL DEFAULT 1,
    stats_json  TEXT,
    error       TEXT
);

CREATE TABLE IF NOT EXISTS source_run (
    id           INTEGER PRIMARY KEY,
    search_run_id INTEGER NOT NULL REFERENCES search_run(id) ON DELETE CASCADE,
    source_id    INTEGER NOT NULL REFERENCES source(id),
    started_at   TEXT NOT NULL,
    finished_at  TEXT,
    status       TEXT NOT NULL DEFAULT 'running',
    items_found  INTEGER NOT NULL DEFAULT 0,
    items_new    INTEGER NOT NULL DEFAULT 0,
    error        TEXT
);

CREATE TABLE IF NOT EXISTS opportunity (
    id             INTEGER PRIMARY KEY,
    title          TEXT NOT NULL,
    company        TEXT,
    description    TEXT,
    category       TEXT NOT NULL CHECK (category IN ('freelance','cdi','cdd','other')),
    contract_type  TEXT,
    skills_json    TEXT NOT NULL DEFAULT '[]',
    technologies_json TEXT NOT NULL DEFAULT '[]',
    sage_product   TEXT CHECK (sage_product IN ('x3','sage100','both','none')),
    country        TEXT,
    city           TEXT,
    zone           INTEGER,
    work_mode      TEXT NOT NULL DEFAULT 'unknown'
                   CHECK (work_mode IN ('remote','onsite','hybrid','unknown')),
    salary_text    TEXT,
    tjm_min        REAL,
    tjm_max        REAL,
    currency       TEXT,
    published_at   TEXT,
    deadline_at    TEXT,
    source_id      INTEGER REFERENCES source(id),
    source_url     TEXT NOT NULL,
    canonical_url  TEXT NOT NULL UNIQUE,
    external_id    TEXT,
    content_hash   TEXT NOT NULL,
    duplicate_of   INTEGER REFERENCES opportunity(id),
    first_seen_at  TEXT NOT NULL,
    last_seen_at   TEXT NOT NULL,
    availability   TEXT NOT NULL DEFAULT 'unverified'
                   CHECK (availability IN ('active','expired','unreachable','unverified')),
    last_verified_at TEXT,
    http_status    INTEGER,
    relevance_score INTEGER CHECK (relevance_score BETWEEN 0 AND 100),
    score_breakdown_json TEXT,
    ai_summary     TEXT,
    ai_highlights_json TEXT,
    ai_model       TEXT,
    analyzed_at    TEXT,
    search_run_id  INTEGER REFERENCES search_run(id),
    notified_at    TEXT
);
CREATE INDEX IF NOT EXISTS idx_opp_hash      ON opportunity(content_hash);
CREATE INDEX IF NOT EXISTS idx_opp_category  ON opportunity(category);
CREATE INDEX IF NOT EXISTS idx_opp_score     ON opportunity(relevance_score);
CREATE INDEX IF NOT EXISTS idx_opp_first     ON opportunity(first_seen_at);
CREATE INDEX IF NOT EXISTS idx_opp_notified  ON opportunity(notified_at);

CREATE TABLE IF NOT EXISTS application (
    opportunity_id INTEGER PRIMARY KEY REFERENCES opportunity(id) ON DELETE CASCADE,
    status      TEXT NOT NULL DEFAULT 'to_review'
                CHECK (status IN ('to_review','interesting','preparing','sent',
                                  'interview','accepted','rejected','archived')),
    is_favorite INTEGER NOT NULL DEFAULT 0,
    is_read     INTEGER NOT NULL DEFAULT 0,
    sent_at     TEXT,
    updated_at  TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS note (
    id             INTEGER PRIMARY KEY,
    opportunity_id INTEGER NOT NULL REFERENCES opportunity(id) ON DELETE CASCADE,
    body           TEXT NOT NULL,
    created_at     TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS notification (
    id            INTEGER PRIMARY KEY,
    search_run_id INTEGER REFERENCES search_run(id),
    channel       TEXT NOT NULL CHECK (channel IN ('email','telegram','in_app')),
    payload_json  TEXT,
    status        TEXT NOT NULL DEFAULT 'pending'
                  CHECK (status IN ('pending','sent','failed')),
    sent_at       TEXT,
    error         TEXT,
    is_read       INTEGER NOT NULL DEFAULT 0,
    created_at    TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS audit_log (
    id         INTEGER PRIMARY KEY,
    action     TEXT NOT NULL,
    entity     TEXT,
    entity_id  INTEGER,
    meta_json  TEXT,
    created_at TEXT NOT NULL
);
"""

SCHEMA_VERSION = "1"


def connect(path: str | Path) -> sqlite3.Connection:
    path = Path(path)
    if str(path) != ":memory:":
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path))
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA foreign_keys = ON")
    conn.execute("PRAGMA journal_mode = DELETE")  # un seul fichier, facile à versionner
    return conn


def init_db(conn: sqlite3.Connection) -> None:
    conn.executescript(SCHEMA)
    conn.execute(
        "INSERT INTO meta(key, value) VALUES('schema_version', ?) "
        "ON CONFLICT(key) DO UPDATE SET value = excluded.value",
        (SCHEMA_VERSION,),
    )
    conn.commit()


def sync_sources(conn: sqlite3.Connection, sources: list[dict]) -> None:
    """Aligne la table source sur config/sources.yaml."""
    for s in sources:
        conn.execute(
            """INSERT INTO source(name, kind, zone, priority, is_active, config_json)
               VALUES(?,?,?,?,?,?)
               ON CONFLICT(name) DO UPDATE SET
                 kind = excluded.kind, zone = excluded.zone,
                 priority = excluded.priority, is_active = excluded.is_active,
                 config_json = excluded.config_json""",
            (
                s["name"], s["kind"], s["zone"], s.get("priority", 5),
                1 if s.get("enabled", False) else 0,
                json.dumps(s.get("config", {}), ensure_ascii=False),
            ),
        )
    conn.commit()


def source_id(conn: sqlite3.Connection, name: str) -> Optional[int]:
    row = conn.execute("SELECT id FROM source WHERE name = ?", (name,)).fetchone()
    return row["id"] if row else None


def start_run(conn: sqlite3.Connection, trigger: str = "manual", attempt: int = 1) -> int:
    cur = conn.execute(
        "INSERT INTO search_run(trigger, started_at, attempt) VALUES(?,?,?)",
        (trigger, utcnow_iso(), attempt),
    )
    conn.commit()
    return cur.lastrowid


def finish_run(conn: sqlite3.Connection, run_id: int, status: str,
               stats: dict | None = None, error: str | None = None) -> None:
    conn.execute(
        "UPDATE search_run SET finished_at = ?, status = ?, stats_json = ?, error = ? WHERE id = ?",
        (utcnow_iso(), status, json.dumps(stats or {}, ensure_ascii=False), error, run_id),
    )
    conn.commit()


def last_successful_run_at(conn: sqlite3.Connection) -> Optional[str]:
    row = conn.execute(
        "SELECT started_at FROM search_run WHERE status IN ('success','partial') "
        "ORDER BY started_at DESC LIMIT 1"
    ).fetchone()
    return row["started_at"] if row else None


def insert_listing(conn: sqlite3.Connection, listing: RawListing,
                   src_id: Optional[int], run_id: Optional[int],
                   zone: Optional[int] = None) -> tuple[int, str]:
    """Enregistre une annonce. Renvoie (id, état) où état ∈ new | seen | duplicate.

    - seen      : même URL canonique déjà connue (on met à jour last_seen_at)
    - duplicate : même annonce (titre + entreprise + pays) trouvée sous une autre URL
    - new       : annonce inédite
    """
    now = utcnow_iso()
    canon = canonicalize_url(listing.source_url)
    chash = content_hash(listing.title, listing.company, listing.country)

    row = conn.execute("SELECT id FROM opportunity WHERE canonical_url = ?", (canon,)).fetchone()
    if row:
        conn.execute("UPDATE opportunity SET last_seen_at = ? WHERE id = ?", (now, row["id"]))
        conn.commit()
        return row["id"], "seen"

    original = conn.execute(
        "SELECT id FROM opportunity WHERE content_hash = ? AND duplicate_of IS NULL "
        "ORDER BY id LIMIT 1", (chash,)
    ).fetchone()
    duplicate_of = original["id"] if original else None

    cur = conn.execute(
        """INSERT INTO opportunity(
              title, company, description, category, contract_type,
              skills_json, technologies_json, country, city, zone, work_mode,
              salary_text, tjm_min, tjm_max, currency, published_at, deadline_at,
              source_id, source_url, canonical_url, external_id, content_hash,
              duplicate_of, first_seen_at, last_seen_at, search_run_id)
           VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)""",
        (
            listing.title.strip(), listing.company, listing.description, listing.category,
            listing.contract_type,
            json.dumps(listing.skills, ensure_ascii=False),
            json.dumps(listing.technologies, ensure_ascii=False),
            listing.country, listing.city, zone, listing.work_mode,
            listing.salary_text, listing.tjm_min, listing.tjm_max, listing.currency,
            listing.published_at, listing.deadline_at,
            src_id, listing.source_url, canon, listing.external_id, chash,
            duplicate_of, now, now, run_id,
        ),
    )
    new_id = cur.lastrowid
    conn.execute(
        "INSERT INTO application(opportunity_id, updated_at) VALUES(?, ?)", (new_id, now)
    )
    conn.commit()
    return new_id, ("duplicate" if duplicate_of else "new")


def counts(conn: sqlite3.Connection) -> dict:
    """Indicateurs de base (le tableau de bord complet viendra en Phase 7)."""
    def one(sql: str, *args) -> int:
        return conn.execute(sql, args).fetchone()[0]

    return {
        "opportunities": one("SELECT COUNT(*) FROM opportunity WHERE duplicate_of IS NULL"),
        "duplicates": one("SELECT COUNT(*) FROM opportunity WHERE duplicate_of IS NOT NULL"),
        "freelance": one("SELECT COUNT(*) FROM opportunity WHERE category='freelance' AND duplicate_of IS NULL"),
        "cdi": one("SELECT COUNT(*) FROM opportunity WHERE category='cdi' AND duplicate_of IS NULL"),
        "cdd": one("SELECT COUNT(*) FROM opportunity WHERE category='cdd' AND duplicate_of IS NULL"),
        "runs": one("SELECT COUNT(*) FROM search_run"),
        "sources_active": one("SELECT COUNT(*) FROM source WHERE is_active = 1"),
    }


def close_stale_runs(conn: sqlite3.Connection, hours: int = 3) -> int:
    """Clôture les cycles « running » trop anciens (interrompus) pour ne jamais bloquer le suivant."""
    from datetime import datetime, timedelta, timezone
    cutoff = (datetime.now(timezone.utc) - timedelta(hours=hours)).replace(microsecond=0).isoformat()
    cur = conn.execute(
        "UPDATE search_run SET status='failed', finished_at=?, error='Cycle interrompu (jamais terminé)' "
        "WHERE status='running' AND started_at < ?", (utcnow_iso(), cutoff))
    conn.commit()
    return cur.rowcount


def running_run(conn: sqlite3.Connection):
    return conn.execute("SELECT id, started_at FROM search_run WHERE status='running' "
                        "ORDER BY started_at DESC LIMIT 1").fetchone()


def latest_run(conn: sqlite3.Connection):
    return conn.execute("SELECT * FROM search_run ORDER BY started_at DESC, id DESC LIMIT 1").fetchone()
