"""Pipeline de traitement : normalisation -> vérification -> pré-filtre (Phase 3)."""
from __future__ import annotations

import json
import logging
import time
from datetime import date, datetime, timedelta, timezone
from typing import Optional

from radar import db
from radar.http import RobotsCache, make_session
from radar.normalize import detect_sage_product, extract_terms, resolve_location
from radar.prefilter import score_row
from radar.utils import parse_date, utcnow_iso
from radar.verify import check_url

log = logging.getLogger("radar.pipeline")


def normalize_new(conn, profile: dict) -> int:
    rows = conn.execute("SELECT * FROM opportunity WHERE sage_product IS NULL").fetchall()
    for r in rows:
        sage = detect_sage_product(r["title"], r["description"])
        skills, techs = extract_terms(profile, r["title"], r["description"])
        country, zone = resolve_location(r["country"], r["city"], r["title"])
        conn.execute(
            "UPDATE opportunity SET sage_product=?, skills_json=?, technologies_json=?, "
            "country=?, zone=COALESCE(?, zone) WHERE id=?",
            (sage, json.dumps(skills, ensure_ascii=False), json.dumps(techs, ensure_ascii=False),
             country, zone, r["id"]))
    conn.commit()
    return len(rows)


def verify_pending(conn, settings: dict, session=None, today: Optional[date] = None,
                   sleep=time.sleep) -> dict:
    v = settings.get("verification", {})
    recheck = int(v.get("recheck_days", 4))
    limit = int(v.get("max_checks_per_run", 100))
    delay = float(v.get("request_delay_seconds", 1))
    timeout = int(v.get("timeout_seconds", 10))
    session = session or make_session(v.get("user_agent", "SageOpportunityRadar/0.1"))
    robots = RobotsCache(session, v.get("user_agent", "SageOpportunityRadar/0.1"), timeout) \
        if v.get("respect_robots_txt", True) else None
    cutoff = (datetime.now(timezone.utc) - timedelta(days=recheck)).replace(microsecond=0).isoformat()
    rows = conn.execute(
        "SELECT id, source_url, deadline_at, published_at, company, description FROM opportunity "
        "WHERE duplicate_of IS NULL AND availability != 'expired' "
        "AND (last_verified_at IS NULL OR last_verified_at < ?) ORDER BY first_seen_at DESC LIMIT ?",
        (cutoff, limit)).fetchall()
    stats = {"checked": 0, "active": 0, "expired": 0, "unreachable": 0, "unverified": 0}
    for r in rows:
        res = check_url(session, robots, r["source_url"], timeout, today)
        info = res["info"] or {}
        conn.execute(
            "UPDATE opportunity SET availability=?, http_status=?, last_verified_at=?, "
            "deadline_at=COALESCE(deadline_at, ?), published_at=COALESCE(published_at, ?), "
            "company=COALESCE(company, ?), description=COALESCE(description, ?) WHERE id=?",
            (res["availability"], res["http_status"], utcnow_iso(), info.get("deadline_at"),
             info.get("published_at"), info.get("company"), info.get("description"), r["id"]))
        stats["checked"] += 1
        stats[res["availability"]] += 1
        sleep(delay)
    conn.commit()
    return stats


def score_pending(conn, profile: dict, settings: dict, today: Optional[date] = None) -> int:
    """Pré-score toutes les annonces qui n'ont pas (encore) été analysées par l'IA."""
    rows = conn.execute(
        "SELECT * FROM opportunity WHERE duplicate_of IS NULL AND analyzed_at IS NULL").fetchall()
    for r in rows:
        score, br = score_row(r, profile, settings, today)
        conn.execute("UPDATE opportunity SET relevance_score=?, score_breakdown_json=? WHERE id=?",
                     (score, json.dumps(br, ensure_ascii=False), r["id"]))
    conn.commit()
    return len(rows)


def run_pipeline(conn, settings: dict, profile: dict, session=None,
                 today: Optional[date] = None, sleep=time.sleep) -> dict:
    n = normalize_new(conn, profile)
    ver = verify_pending(conn, settings, session=session, today=today, sleep=sleep)
    s = score_pending(conn, profile, settings, today)
    return {"normalized": n, "verification": ver, "scored": s}


def ranked(conn, settings: dict, limit: int = 30, min_score: int = 0, include_expired: bool = False):
    order = settings.get("category_priority", ["freelance", "cdi", "cdd", "other"])
    case = " ".join(f"WHEN '{c}' THEN {i}" for i, c in enumerate(order))
    where = "duplicate_of IS NULL AND COALESCE(relevance_score,0) >= ?"
    if not include_expired:
        where += " AND availability != 'expired'"
    return conn.execute(
        f"SELECT *, CASE category {case} ELSE 99 END AS prio FROM opportunity WHERE {where} "
        f"ORDER BY prio, COALESCE(relevance_score,0) DESC, first_seen_at DESC LIMIT ?",
        (min_score, limit)).fetchall()
