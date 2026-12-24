"""Suivi personnel (statuts, favoris, notes, notifications lues) dans data/tracking.db.

Fichier SÉPARÉ de radar.db : le cycle GitHub réécrit radar.db, ce qui créerait des conflits avec vos
modifications locales. Le suivi est lié aux annonces par leur URL canonique (stable d'une base à l'autre).
"""
from __future__ import annotations

import sqlite3
from pathlib import Path

from radar.utils import utcnow_iso

STATUSES = ["to_review", "interesting", "preparing", "sent", "interview", "accepted", "rejected", "archived"]
SENT_LIKE = ("sent", "interview", "accepted", "rejected")

SCHEMA = """
CREATE TABLE IF NOT EXISTS tracking (
    canonical_url TEXT PRIMARY KEY,
    status      TEXT NOT NULL DEFAULT 'to_review',
    is_favorite INTEGER NOT NULL DEFAULT 0,
    is_read     INTEGER NOT NULL DEFAULT 0,
    sent_at     TEXT,
    updated_at  TEXT NOT NULL
);
CREATE TABLE IF NOT EXISTS note (
    id INTEGER PRIMARY KEY, canonical_url TEXT NOT NULL, body TEXT NOT NULL, created_at TEXT NOT NULL
);
CREATE INDEX IF NOT EXISTS idx_note_url ON note(canonical_url);
CREATE TABLE IF NOT EXISTS notif_read (notification_id INTEGER PRIMARY KEY, read_at TEXT NOT NULL);
"""


def open_store(path: str | Path) -> sqlite3.Connection:
    path = Path(path)
    if str(path) != ":memory:":
        path.parent.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(str(path), check_same_thread=False)
    conn.row_factory = sqlite3.Row
    conn.executescript(SCHEMA)
    return conn


def all_tracking(conn) -> dict:
    return {r["canonical_url"]: dict(r) for r in conn.execute("SELECT * FROM tracking")}


def get_tracking(conn, url: str) -> dict:
    r = conn.execute("SELECT * FROM tracking WHERE canonical_url=?", (url,)).fetchone()
    return dict(r) if r else {"canonical_url": url, "status": "to_review", "is_favorite": 0,
                              "is_read": 0, "sent_at": None, "updated_at": None}


def update_tracking(conn, url: str, status=None, is_favorite=None, is_read=None) -> dict:
    cur = get_tracking(conn, url)
    if status is not None:
        if status not in STATUSES:
            raise ValueError(f"Statut invalide : {status!r}")
        if status in SENT_LIKE and not cur["sent_at"]:
            cur["sent_at"] = utcnow_iso()
        cur["status"] = status
    if is_favorite is not None:
        cur["is_favorite"] = 1 if is_favorite else 0
    if is_read is not None:
        cur["is_read"] = 1 if is_read else 0
    cur["updated_at"] = utcnow_iso()
    conn.execute(
        "INSERT INTO tracking(canonical_url,status,is_favorite,is_read,sent_at,updated_at) VALUES(?,?,?,?,?,?) "
        "ON CONFLICT(canonical_url) DO UPDATE SET status=excluded.status, is_favorite=excluded.is_favorite, "
        "is_read=excluded.is_read, sent_at=excluded.sent_at, updated_at=excluded.updated_at",
        (url, cur["status"], cur["is_favorite"], cur["is_read"], cur["sent_at"], cur["updated_at"]))
    conn.commit()
    return cur


def list_notes(conn, url: str) -> list[dict]:
    return [dict(r) for r in conn.execute(
        "SELECT id, body, created_at FROM note WHERE canonical_url=? ORDER BY id DESC", (url,))]


def add_note(conn, url: str, body: str) -> None:
    body = (body or "").strip()
    if not body:
        raise ValueError("La note est vide.")
    conn.execute("INSERT INTO note(canonical_url, body, created_at) VALUES(?,?,?)",
                 (url, body[:4000], utcnow_iso()))
    conn.commit()


def delete_note(conn, note_id: int) -> None:
    conn.execute("DELETE FROM note WHERE id=?", (note_id,))
    conn.commit()


def read_notifications(conn) -> set[int]:
    return {r[0] for r in conn.execute("SELECT notification_id FROM notif_read")}


def mark_notification_read(conn, nid: int) -> None:
    conn.execute("INSERT OR IGNORE INTO notif_read(notification_id, read_at) VALUES(?,?)", (nid, utcnow_iso()))
    conn.commit()
