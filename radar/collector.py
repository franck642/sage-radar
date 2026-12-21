"""Orchestration de la collecte : exécute les sources, isole les erreurs, enregistre."""
from __future__ import annotations

import logging
from typing import Optional

from radar import db
from radar.connectors import REGISTRY, ConnectorError
from radar.utils import utcnow_iso

log = logging.getLogger("radar.collector")


def run_collection(conn, settings: dict, profile: dict, sources: list[dict],
                   only: Optional[str] = None, trigger: str = "manual",
                   session=None, run_id: Optional[int] = None, finish: bool = True) -> dict:
    """Collecte sur toutes les sources activées (ou sur `only`, même désactivée)."""
    selected = [s for s in sources if (s["name"] == only if only else s.get("enabled"))]
    if only and not selected:
        raise ConnectorError(f"Source inconnue : {only}")
    run_id = run_id or db.start_run(conn, trigger)
    totals = {"found": 0, "new": 0, "seen": 0, "duplicate": 0}
    per_source: dict[str, dict] = {}
    failed = 0

    for src in selected:
        name = src["name"]
        sid = db.source_id(conn, name)
        cur = conn.execute(
            "INSERT INTO source_run(search_run_id, source_id, started_at) VALUES(?,?,?)",
            (run_id, sid, utcnow_iso()))
        sr_id = cur.lastrowid
        conn.commit()
        counts = {"found": 0, "new": 0, "seen": 0, "duplicate": 0}
        details: dict = {}
        try:
            cls = REGISTRY.get(src.get("connector", name))
            if cls is None:
                raise ConnectorError(f"Aucun connecteur disponible pour « {name} » (Phase 2b).")
            connector = cls(src, profile, settings, session=session)
            listings = connector.fetch()
            for listing in listings:
                _, state = db.insert_listing(conn, listing, sid, run_id, zone=src["zone"])
                counts["found"] += 1
                counts[state] += 1
            details = dict(connector.last_stats or {})
            status, error = "success", None
            conn.execute("UPDATE source SET last_success_at=?, last_error=NULL WHERE id=?",
                         (utcnow_iso(), sid))
            log.info("%s : %s | %s", name, counts, connector.last_stats)
        except ConnectorError as exc:
            status, error = "failed", str(exc)
            failed += 1
            conn.execute("UPDATE source SET last_error=? WHERE id=?", (error, sid))
            log.warning("%s : ÉCHEC : %s", name, error)
        except Exception as exc:  # une source défaillante ne doit jamais bloquer les autres
            status, error = "failed", f"Erreur inattendue : {exc!r}"
            failed += 1
            conn.execute("UPDATE source SET last_error=? WHERE id=?", (error, sid))
            log.exception("%s : erreur inattendue", name)
        conn.execute(
            "UPDATE source_run SET finished_at=?, status=?, items_found=?, items_new=?, error=? WHERE id=?",
            (utcnow_iso(), status, counts["found"], counts["new"], error, sr_id))
        conn.commit()
        for k in totals:
            totals[k] += counts[k]
        per_source[name] = {**counts, "status": status, "error": error, "details": details}

    if not selected:
        overall, error = "failed", "Aucune source activée (voir config/sources.yaml)."
    elif failed == len(selected):
        overall, error = "failed", "Toutes les sources ont échoué."
    elif failed:
        overall, error = "partial", f"{failed} source(s) en échec."
    else:
        overall, error = "success", None
    stats = {**totals, "sources": per_source}
    if finish:
        db.finish_run(conn, run_id, overall, stats, error)
    return {"run_id": run_id, "status": overall, "error": error, **stats}
