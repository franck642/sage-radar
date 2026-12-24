"""Construction et mise en forme du rapport (freelance toujours en premier)."""
from __future__ import annotations

import html as H
import json
from datetime import datetime
from typing import Optional
from zoneinfo import ZoneInfo

CAT_TITLES = {"freelance": "MISSIONS FREELANCE", "cdi": "OFFRES CDI", "cdd": "OFFRES CDD",
              "other": "AUTRES OPPORTUNITÉS"}
CAT_SHORT = {"freelance": "freelance", "cdi": "CDI", "cdd": "CDD", "other": "autres"}
LINK_LABEL = {"active": "lien vérifié", "unverified": "lien non vérifiable",
              "unreachable": "lien injoignable", "expired": "expirée"}
MODE_LABEL = {"remote": "télétravail", "hybrid": "hybride", "onsite": "présentiel", "unknown": ""}


def _item(r) -> dict:
    return {"id": r["id"], "title": r["title"], "company": r["company"],
            "location": ", ".join(x for x in [r["city"], r["country"]] if x) or None,
            "score": r["relevance_score"], "summary": r["ai_summary"], "analyzed": bool(r["analyzed_at"]),
            "url": r["source_url"], "availability": r["availability"], "work_mode": r["work_mode"],
            "sage": r["sage_product"], "zone": r["zone"], "category": r["category"], "deadline": r["deadline_at"]}


def build_report(conn, settings: dict, summary: dict, now: Optional[datetime] = None) -> dict:
    order = settings.get("category_priority", ["freelance", "cdi", "cdd", "other"])
    min_score = int(settings.get("notifications", {}).get("min_score_notify", 60))
    tz = ZoneInfo(settings["schedule"].get("timezone", "Africa/Abidjan"))
    now = (now or datetime.now(tz)).astimezone(tz)
    rows = conn.execute(
        "SELECT * FROM opportunity WHERE duplicate_of IS NULL AND notified_at IS NULL "
        "AND availability != 'expired' AND COALESCE(relevance_score,0) >= ? "
        "ORDER BY relevance_score DESC, first_seen_at DESC", (min_score,)).fetchall()
    items = {c: [] for c in order}
    for r in rows:
        items.setdefault(r["category"], []).append(_item(r))
    below = conn.execute(
        "SELECT COUNT(*) FROM opportunity WHERE duplicate_of IS NULL AND notified_at IS NULL "
        "AND availability != 'expired' AND COALESCE(relevance_score,0) < ?", (min_score,)).fetchone()[0]
    flat = [i for c in order for i in items.get(c, [])]
    col = (summary.get("collection") or {})
    return {
        "date": now.strftime("%d/%m/%Y"), "time": now.strftime("%H:%M"),
        "run_id": summary.get("run_id"), "status": summary.get("status", "success"),
        "error": summary.get("error"), "found": summary.get("found", col.get("found", 0)),
        "order": order, "items": items, "total": len(flat), "below_threshold": below,
        "counts": {c: len(items.get(c, [])) for c in order},
        "x3": sum(1 for i in flat if i["sage"] in ("x3", "both")),
        "s100": sum(1 for i in flat if i["sage"] in ("sage100", "both")),
        "remote": sum(1 for i in flat if i["work_mode"] == "remote"),
        "ci": sum(1 for i in flat if i["zone"] == 1), "africa": sum(1 for i in flat if i["zone"] in (1, 2, 3)),
        "sources": col.get("sources", {}), "ai": summary.get("ai") or {},
        "ids": [i["id"] for i in flat],
        "base_total": conn.execute("SELECT COUNT(*) FROM opportunity WHERE duplicate_of IS NULL").fetchone()[0],
    }


def _status_line(rep: dict) -> str:
    if rep["status"] == "failed":
        return f"❌ Échec du cycle : {rep['error'] or 'cause inconnue'}"
    if rep["status"] == "partial":
        return f"⚠️ Recherche effectuée avec réserves : {rep['error'] or ''}".strip()
    return "✅ Recherche effectuée"


def _sources_line(rep: dict) -> str:
    if not rep["sources"]:
        return ""
    parts = []
    for name, s in rep["sources"].items():
        parts.append(f"{name} {s.get('found', 0)}" if s.get("status") == "success" else f"{name} ✗")
    return "Sources : " + ", ".join(parts)


def _ai_line(rep: dict) -> str:
    ai = rep["ai"]
    if not ai:
        return ""
    if ai.get("skipped"):
        return "IA : désactivée (clé absente)"
    if ai.get("stopped"):
        return f"IA : {ai.get('analyzed', 0)} analysée(s), puis arrêt ({ai['stopped']})"
    return f"IA : {ai.get('analyzed', 0)} annonce(s) analysée(s)"


def _headline(rep: dict) -> str:
    if rep["total"] == 0:
        extra = f" {rep['below_threshold']} annonce(s) récente(s) sous le seuil de pertinence." if rep["below_threshold"] else ""
        return f"Aucune nouvelle opportunité pertinente cette fois.{extra}"
    cats = " · ".join(f"{rep['counts'][c]} {CAT_SHORT[c]}" for c in rep["order"] if rep["counts"].get(c))
    return f"{rep['total']} nouvelle(s) opportunité(s) : {cats}"


def _meta(it: dict) -> str:
    bits = [it["company"], it["location"], MODE_LABEL.get(it["work_mode"]),
            f"{it['score']}/100" + ("" if it["analyzed"] else " (pré-score)"), LINK_LABEL.get(it["availability"])]
    return " · ".join(b for b in bits if b)


def format_telegram(rep: dict, max_per_cat: int = 5, limit: int = 3800) -> list[str]:
    esc = lambda s: H.escape(str(s), quote=False)
    head = [f"📡 <b>Sage Radar</b> · {rep['date']}", esc(_status_line(rep)),
            f"<b>{esc(_headline(rep))}</b>"]
    if rep["total"]:
        head.append(f"Sage X3 : {rep['x3']} · Sage 100 : {rep['s100']} · Télétravail : {rep['remote']}")
        head.append(f"🌍 Côte d'Ivoire : {rep['ci']} · Afrique (total) : {rep['africa']}")
    for line in (_sources_line(rep), _ai_line(rep)):
        if line:
            head.append(esc(line))
    blocks = ["\n".join(head)]
    for cat in rep["order"]:
        its = rep["items"].get(cat, [])
        if not its:
            continue
        lines = [f"\n<b>{CAT_TITLES[cat]}</b>"]
        for n, it in enumerate(its[:max_per_cat], 1):
            lines.append(f"{n}. <b>{esc(it['title'])}</b>\n{esc(_meta(it))}")
            if it["summary"]:
                lines.append(esc(it["summary"][:220]))
            lines.append(f'<a href="{H.escape(it["url"], quote=True)}">Voir l\'annonce</a>\n')
        if len(its) > max_per_cat:
            lines.append(f"… et {len(its) - max_per_cat} autre(s) dans l'application.")
        blocks.append("\n".join(lines))
    chunks, cur = [], ""
    for b in blocks:                                      # découpe sans couper une annonce en deux
        if cur and len(cur) + len(b) + 1 > limit:
            chunks.append(cur); cur = b
        else:
            cur = f"{cur}\n{b}" if cur else b
    chunks.append(cur)
    return [c[:4000] for c in chunks]


def format_email(rep: dict, max_per_cat: int = 10) -> tuple[str, str, str]:
    esc = H.escape
    subject = ("Sage Radar : " + (f"{rep['total']} nouvelle(s) opportunité(s)"
                                  + (f" dont {rep['counts'].get('freelance', 0)} freelance" if rep["counts"].get("freelance") else "")
                                  if rep["total"] else "recherche effectuée, aucune nouveauté")
               + f" ({rep['date']})")
    if rep["status"] == "failed":
        subject = f"Sage Radar : ÉCHEC du cycle ({rep['date']})"
    text = [f"Sage Radar - {rep['date']}", _status_line(rep), _headline(rep)]
    h = [f"<h2 style='margin:0 0 8px'>Sage Radar · {esc(rep['date'])}</h2>",
         f"<p>{esc(_status_line(rep))}</p><p><b>{esc(_headline(rep))}</b></p>"]
    if rep["total"]:
        stat = (f"Sage X3 : {rep['x3']} · Sage 100 : {rep['s100']} · Télétravail : {rep['remote']}"
                f" · Côte d'Ivoire : {rep['ci']} · Afrique (total) : {rep['africa']}")
        text.append(stat); h.append(f"<p>{esc(stat)}</p>")
    for line in (_sources_line(rep), _ai_line(rep)):
        if line:
            text.append(line); h.append(f"<p style='color:#555'>{esc(line)}</p>")
    for cat in rep["order"]:
        its = rep["items"].get(cat, [])
        if not its:
            continue
        text.append(f"\n== {CAT_TITLES[cat]} ==")
        h.append(f"<h3 style='border-bottom:1px solid #ddd;padding-bottom:4px'>{CAT_TITLES[cat]}</h3>")
        for n, it in enumerate(its[:max_per_cat], 1):
            text.append(f"{n}. {it['title']}\n   {_meta(it)}" + (f"\n   {it['summary']}" if it["summary"] else "")
                        + f"\n   {it['url']}")
            h.append(f"<p style='margin:10px 0'><b>{n}. {esc(it['title'])}</b><br>"
                     f"<span style='color:#555'>{esc(_meta(it))}</span><br>"
                     + (f"{esc(it['summary'])}<br>" if it["summary"] else "")
                     + f"<a href=\"{esc(it['url'], quote=True)}\">Voir l'annonce</a></p>")
        if len(its) > max_per_cat:
            more = f"… et {len(its) - max_per_cat} autre(s) dans l'application."
            text.append(more); h.append(f"<p>{esc(more)}</p>")
    body = "<div style='font-family:Arial,sans-serif;max-width:680px;line-height:1.4'>" + "".join(h) + "</div>"
    return subject, "\n".join(text), body
