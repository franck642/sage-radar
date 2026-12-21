"""Envoi du rapport sur tous les canaux configurés, suivi en base, relance des envois ratés."""
from __future__ import annotations

import json
import time
from typing import Callable, Optional

from radar import config
from radar.http import make_session
from radar.notify import report as R
from radar.notify.channels import EmailChannel, NotifyError, TelegramChannel
from radar.utils import utcnow_iso


def _recipients() -> list[str]:
    raw = config.secret("NOTIFY_EMAIL_TO") or config.secret("GMAIL_ADDRESS") or ""
    return [a.strip() for a in raw.replace(";", ",").split(",") if a.strip()]


def external_channels(settings: dict, session=None, smtp_factory=None, sleep=time.sleep) -> dict:
    """Canaux externes réellement utilisables (activés ET secrets présents)."""
    flags = settings.get("notifications", {}).get("channels", {})
    out = {}
    tok, chat = config.secret("TELEGRAM_BOT_TOKEN"), config.secret("TELEGRAM_CHAT_ID")
    if flags.get("telegram", True) and tok and chat:
        out["telegram"] = TelegramChannel(tok, chat, session or make_session(), sleep)
    user, pwd = config.secret("GMAIL_ADDRESS"), config.secret("GMAIL_APP_PASSWORD")
    if flags.get("email", True) and user and pwd and _recipients():
        out["email"] = EmailChannel(user, pwd, _recipients(), smtp_factory)
    return out


def _record(conn, run_id, channel, status, payload=None, error=None) -> None:
    now = utcnow_iso()
    conn.execute(
        "INSERT INTO notification(search_run_id, channel, payload_json, status, sent_at, error, created_at) "
        "VALUES(?,?,?,?,?,?,?)",
        (run_id, channel, json.dumps(payload or {}, ensure_ascii=False), status,
         now if status == "sent" else None, error, now))
    conn.commit()


def send_report(conn, settings: dict, summary: dict, session=None, smtp_factory=None,
                sleep: Callable = time.sleep) -> dict:
    ncfg = settings.get("notifications", {})
    rep = R.build_report(conn, settings, summary)
    if rep["total"] == 0 and rep["status"] == "success" and not ncfg.get("always_send_report", True):
        return {"skipped": "rien à signaler"}
    run_id = summary.get("run_id")
    results: dict[str, str] = {}
    chans = external_channels(settings, session, smtp_factory, sleep)
    light = {"total": rep["total"], "counts": rep["counts"], "date": rep["date"]}
    for name, ch in chans.items():
        try:
            if name == "telegram":
                ch.send(R.format_telegram(rep, int(ncfg.get("max_per_category_telegram", 5))))
            else:
                ch.send(*R.format_email(rep, int(ncfg.get("max_per_category_email", 10))))
            _record(conn, run_id, name, "sent", light)
            results[name] = "envoyé"
        except NotifyError as exc:
            _record(conn, run_id, name, "failed", light, str(exc))
            results[name] = f"ÉCHEC : {exc}"
    for name, enabled in (("telegram", ncfg.get("channels", {}).get("telegram", True)),
                          ("email", ncfg.get("channels", {}).get("email", True))):
        if name not in chans:
            results[name] = "ignoré" if not enabled else "ignoré (secrets absents)"
    attempted = [n for n in chans]
    all_failed = attempted and not any(results[n] == "envoyé" for n in attempted)
    if not all_failed:
        if ncfg.get("channels", {}).get("in_app", True):
            _record(conn, run_id, "in_app", "sent", rep)
            results["in_app"] = "enregistré"
        now = utcnow_iso()
        for i in range(0, len(rep["ids"]), 500):
            part = rep["ids"][i:i + 500]
            conn.execute(f"UPDATE opportunity SET notified_at=? WHERE id IN ({','.join('?' * len(part))})",
                         [now, *part])
        conn.commit()
    results["opportunities"] = rep["total"]
    return results


def summary_from_run(row) -> dict:
    stats = json.loads(row["stats_json"] or "{}")
    return {"run_id": row["id"], "status": row["status"], "error": row["error"],
            "found": stats.get("found", 0), "new": stats.get("new", 0),
            "collection": stats.get("collection") or {}, "ai": stats.get("ai") or {}}


def retry_pending(conn, settings: dict, session=None, smtp_factory=None, sleep=time.sleep) -> Optional[dict]:
    """Renvoie le rapport du dernier cycle s'il n'a été envoyé sur aucun canal externe."""
    chans = external_channels(settings, session, smtp_factory, sleep)
    if not chans:
        return None
    row = conn.execute("SELECT * FROM search_run WHERE status IN ('success','partial','failed') "
                       "AND finished_at IS NOT NULL ORDER BY started_at DESC, id DESC LIMIT 1").fetchone()
    if not row:
        return None
    sent = conn.execute("SELECT COUNT(*) FROM notification WHERE search_run_id=? AND status='sent' "
                        "AND channel IN ('telegram','email')", (row["id"],)).fetchone()[0]
    if sent:
        return None
    return send_report(conn, settings, summary_from_run(row), session, smtp_factory, sleep)
