"""Cycle complet toutes les 48 h : collecte -> traitement -> IA -> (rapport en Phase 6)."""
from __future__ import annotations

import logging
import time
from datetime import datetime, timedelta, timezone
from typing import Callable, Optional

from radar import analysis, collector, db, pipeline
from radar import ai as ai_mod

log = logging.getLogger("radar.cycle")


def _now(now: Optional[datetime]) -> datetime:
    return now or datetime.now(timezone.utc)


def is_due(conn, settings: dict, now: Optional[datetime] = None, tolerance_minutes: int = 90):
    """(dû ?, raison). La tolérance évite qu'un retard de quelques minutes décale tout le rythme."""
    now = _now(now)
    interval = int(settings["schedule"]["interval_hours"])
    last = db.last_successful_run_at(conn)
    if not last:
        return True, "aucun cycle précédent"
    elapsed = now - datetime.fromisoformat(last)
    if elapsed >= timedelta(hours=interval) - timedelta(minutes=tolerance_minutes):
        return True, f"dernier cycle il y a {elapsed.total_seconds() / 3600:.1f} h"
    return False, (f"dernier cycle il y a {elapsed.total_seconds() / 3600:.1f} h "
                   f"(intervalle {interval} h)")


def _one_attempt(conn, settings, profile, sources, trigger, attempt, session, ai_client, sleep) -> dict:
    t0 = time.time()
    run_id = db.start_run(conn, trigger, attempt)
    summary: dict = {"run_id": run_id, "attempt": attempt, "trigger": trigger}
    try:
        col = collector.run_collection(conn, settings, profile, sources, trigger=trigger,
                                       session=session, run_id=run_id, finish=False)
        proc = pipeline.run_pipeline(conn, settings, profile, session=session, sleep=sleep)
        if ai_client is None:
            ai_stats = {"skipped": "GEMINI_API_KEY absente"}
        else:
            ai_stats = analysis.analyze_pending(conn, settings, profile, ai_client, sleep=sleep)
        status = col["status"]
        error = col["error"]
        if status == "success":
            if ai_stats.get("stopped") and "arrêt" in str(ai_stats["stopped"]):
                status, error = "partial", f"IA : {ai_stats['stopped']}"
            elif ai_stats.get("selected") and ai_stats.get("analyzed", 0) == 0 and ai_stats.get("failed"):
                status, error = "partial", f"IA : {ai_stats['failed']} annonce(s) non analysée(s)"
        summary.update(status=status, error=error, new=col["new"], found=col["found"],
                       collection=col, process=proc, ai=ai_stats,
                       no_sources=bool(error and error.startswith("Aucune source")))
    except Exception as exc:  # noqa: BLE001 - le cycle ne doit jamais s'arrêter net
        log.exception("cycle #%s : erreur inattendue", run_id)
        summary.update(status="failed", error=f"Erreur inattendue : {exc!r}", new=0, found=0,
                       no_sources=False)
    summary["duration_s"] = round(time.time() - t0, 1)
    db.finish_run(conn, run_id, summary["status"],
                  {k: summary.get(k) for k in ("found", "new", "collection", "process", "ai", "duration_s")},
                  summary.get("error"))
    return summary


def run_cycle(conn, settings: dict, profile: dict, sources: list[dict], trigger: str = "scheduled",
              session=None, ai_client=None, sleep: Callable = time.sleep,
              notifier: Optional[Callable[[dict], None]] = None) -> dict:
    """Exécute un cycle avec relances automatiques en cas d'échec."""
    db.close_stale_runs(conn)
    busy = db.running_run(conn)
    if busy:
        return {"status": "skipped", "error": f"Un cycle est déjà en cours (#{busy['id']}).", "new": 0}
    sched = settings["schedule"]
    max_attempts = max(1, int(sched.get("max_retries", 3)))
    delay = int(sched.get("retry_delay_minutes", 30)) * 60
    summary: dict = {}
    for attempt in range(1, max_attempts + 1):
        summary = _one_attempt(conn, settings, profile, sources,
                               trigger if attempt == 1 else "retry", attempt, session, ai_client, sleep)
        log.info("cycle #%s (tentative %s/%s) : %s", summary["run_id"], attempt, max_attempts, summary["status"])
        if summary["status"] != "failed" or summary.get("no_sources"):
            break
        if attempt < max_attempts:
            log.warning("échec : nouvelle tentative dans %s min", delay // 60)
            sleep(delay)
    if notifier:
        try:
            notifier(summary)
        except Exception:  # noqa: BLE001 - une notification ratée ne doit pas annuler le cycle
            log.exception("notification en échec")
    return summary


def health(conn, settings: dict, now: Optional[datetime] = None) -> dict:
    """État du planificateur : base de la surveillance (Phase 10)."""
    now = _now(now)
    interval = int(settings["schedule"]["interval_hours"])
    last = db.latest_run(conn)
    ok_at = db.last_successful_run_at(conn)
    if not last:
        return {"state": "never", "message": "Aucun cycle n'a encore été exécuté."}
    age_h = (now - datetime.fromisoformat(ok_at)).total_seconds() / 3600 if ok_at else None
    if ok_at is None:
        state, msg = "failing", "Aucun cycle réussi à ce jour."
    elif age_h > interval + 6:
        state, msg = "overdue", f"Dernier cycle réussi il y a {age_h:.1f} h : le planificateur est en retard."
    elif last["status"] == "failed":
        state, msg = "last_failed", f"Dernier cycle en échec ({last['error']}), dernier succès il y a {age_h:.1f} h."
    else:
        state, msg = "ok", f"Dernier cycle réussi il y a {age_h:.1f} h."
    return {"state": state, "message": msg, "last_status": last["status"], "age_hours": age_h}


def cron_for(settings: dict) -> str:
    """Ligne cron (UTC) correspondant à l'heure d'envoi, fuseau Africa/Abidjan (UTC+0)."""
    from zoneinfo import ZoneInfo
    sched = settings["schedule"]
    hh, mm = (int(x) for x in str(sched.get("send_time", "08:00")).split(":"))
    tz = ZoneInfo(sched.get("timezone", "Africa/Abidjan"))
    local = datetime.now(tz).replace(hour=hh, minute=mm, second=0, microsecond=0)
    utc = local.astimezone(timezone.utc)
    return f"{utc.minute} {utc.hour} * * *"


def run_pending_ai(conn, settings: dict, profile: dict, ai_client, sleep=time.sleep) -> Optional[dict]:
    """Rattrape l'analyse IA en attente entre deux cycles (ex. service Gemini indisponible)."""
    if ai_client is None:
        return None
    pipeline.normalize_new(conn, profile)
    pipeline.score_pending(conn, profile, settings)
    if not analysis.select_pending(conn, settings, 1):
        return None
    return analysis.analyze_pending(conn, settings, profile, ai_client, sleep=sleep)
