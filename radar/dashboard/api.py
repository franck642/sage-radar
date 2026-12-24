"""Logique du tableau de bord (sans HTTP) : lecture seule de radar.db + suivi personnel."""
from __future__ import annotations

import json
import sqlite3
from collections import Counter
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit

from radar import config, cycle
from radar.dashboard import store
from radar.prefilter import band
from radar.utils import _normalize_text, parse_date


def open_radar_ro(path: str | Path) -> Optional[sqlite3.Connection]:
    path = Path(path)
    if not path.exists():
        return None
    conn = sqlite3.connect(f"{path.resolve().as_uri()}?mode=ro", uri=True)   # lecture seule : jamais d'écriture
    conn.row_factory = sqlite3.Row
    return conn


def _domain(url: str) -> str:
    host = urlsplit(url or "").netloc.lower()
    return host[4:] if host.startswith("www.") else host or "inconnu"


def _json(value, default):
    try:
        return json.loads(value) if value else default
    except ValueError:
        return default


class Api:
    def __init__(self, radar_path, store_conn, settings: dict, config_dir: Optional[Path] = None):
        self.radar_path, self.store, self.settings, self.config_dir = radar_path, store_conn, settings, config_dir

    # ---------- accès ----------
    def _radar(self) -> Optional[sqlite3.Connection]:
        return open_radar_ro(self.radar_path)

    def _item(self, r, trk: dict) -> dict:
        bands = self.settings.get("scoring", {}).get("bands", {})
        score = r["relevance_score"]
        return {
            "id": r["id"], "title": r["title"], "company": r["company"], "category": r["category"],
            "contract_type": r["contract_type"], "country": r["country"], "city": r["city"], "zone": r["zone"],
            "location": ", ".join(x for x in [r["city"], r["country"]] if x) or None,
            "work_mode": r["work_mode"], "sage_product": r["sage_product"],
            "skills": _json(r["skills_json"], []), "technologies": _json(r["technologies_json"], []),
            "salary": r["salary_text"], "published_at": r["published_at"], "deadline_at": r["deadline_at"],
            "url": r["source_url"], "canonical_url": r["canonical_url"], "domain": _domain(r["source_url"]),
            "availability": r["availability"], "verified_at": r["last_verified_at"],
            "score": score, "band": band(score, bands) if score is not None else None,
            "summary": r["ai_summary"], "analyzed": bool(r["analyzed_at"]), "first_seen_at": r["first_seen_at"],
            "status": trk["status"], "favorite": bool(trk["is_favorite"]), "read": bool(trk["is_read"]),
            "sent_at": trk["sent_at"],
        }

    def _all_items(self, include_expired: bool = False) -> list[dict]:
        conn = self._radar()
        if conn is None:
            return []
        try:
            where = "duplicate_of IS NULL" + ("" if include_expired else " AND availability != 'expired'")
            rows = conn.execute(f"SELECT * FROM opportunity WHERE {where}").fetchall()
        finally:
            conn.close()
        trk = store.all_tracking(self.store)
        default = {"status": "to_review", "is_favorite": 0, "is_read": 0, "sent_at": None}
        return [self._item(r, trk.get(r["canonical_url"], default)) for r in rows]

    # ---------- liste filtrée ----------
    def opportunities(self, q: dict) -> dict:
        g = lambda k: (q.get(k) or "").strip() if isinstance(q.get(k), str) else q.get(k)
        show_expired = g("availability") == "expired" or g("include_expired") == "1"
        items = self._all_items(include_expired=show_expired)
        facets = {
            "countries": sorted({i["country"] for i in items if i["country"]}),
            "sources": sorted({i["domain"] for i in items}),
            "techs": sorted({t for i in items for t in i["technologies"]}),
        }
        text = _normalize_text(g("q") or "")

        def keep(i: dict) -> bool:
            if text:
                blob = _normalize_text(" ".join(str(x) for x in [i["title"], i["company"], i["location"],
                                                                   " ".join(i["skills"]), i["summary"]] if x))
                if text not in blob:
                    return False
            if g("category") and i["category"] != g("category"):
                return False
            sage = g("sage")
            if sage == "x3" and i["sage_product"] not in ("x3", "both"):
                return False
            if sage == "sage100" and i["sage_product"] not in ("sage100", "both"):
                return False
            if sage == "other" and i["sage_product"] not in (None, "none"):
                return False
            if g("tech") and g("tech") not in i["technologies"]:
                return False
            zone = g("zone")
            if zone == "africa" and i["zone"] not in (1, 2, 3):
                return False
            if zone in ("1", "2", "3", "4") and i["zone"] != int(zone):
                return False
            if g("country") and i["country"] != g("country"):
                return False
            if g("mode") and i["work_mode"] != g("mode"):
                return False
            if g("status"):
                if i["status"] != g("status"):
                    return False
            elif g("include_archived") != "1" and i["status"] == "archived":
                return False
            if g("source") and i["domain"] != g("source"):
                return False
            if g("availability") and i["availability"] != g("availability"):
                return False
            if g("min_score") and (i["score"] or 0) < int(g("min_score")):
                return False
            if g("since"):
                d, since = parse_date(i["published_at"] or i["first_seen_at"]), parse_date(g("since"))
                if since and (not d or d < since):
                    return False
            if g("until"):
                d, until = parse_date(i["published_at"] or i["first_seen_at"]), parse_date(g("until"))
                if until and (not d or d > until):
                    return False
            if g("favorites") == "1" and not i["favorite"]:
                return False
            if g("unread") == "1" and i["read"]:
                return False
            return True

        items = [i for i in items if keep(i)]
        order = self.settings.get("category_priority", ["freelance", "cdi", "cdd", "other"])
        rank = {c: n for n, c in enumerate(order)}
        sort = g("sort") or "priority"
        items.sort(key=lambda i: i["first_seen_at"] or "", reverse=True)          # 2e critère : récence
        if sort == "score":
            items.sort(key=lambda i: i["score"] or 0, reverse=True)
        elif sort == "priority":
            items.sort(key=lambda i: (rank.get(i["category"], 99), -(i["score"] or 0)))
        total = len(items)
        limit = max(1, min(int(g("limit") or 50), 200))
        offset = max(0, int(g("offset") or 0))
        return {"total": total, "items": items[offset:offset + limit], "facets": facets}

    def opportunity(self, oid: int) -> Optional[dict]:
        conn = self._radar()
        if conn is None:
            return None
        try:
            r = conn.execute("SELECT * FROM opportunity WHERE id=?", (oid,)).fetchone()
            if not r:
                return None
            dups = conn.execute("SELECT source_url FROM opportunity WHERE duplicate_of=?", (oid,)).fetchall()
        finally:
            conn.close()
        item = self._item(r, store.get_tracking(self.store, r["canonical_url"]))
        hl = _json(r["ai_highlights_json"], {})
        br = _json(r["score_breakdown_json"], {})
        item.update({"description": r["description"], "highlights": hl.get("highlights", []),
                     "skills_required": hl.get("skills_required", []), "missing_info": hl.get("missing_info", []),
                     "accessible_from_ci": hl.get("accessible_from_ci"), "experience_level": hl.get("experience_level"),
                     "reasons": br.get("reasons", []), "breakdown": br, "ai_model": r["ai_model"],
                     "also_published_at": [d["source_url"] for d in dups],
                     "notes": store.list_notes(self.store, r["canonical_url"])})
        return item

    def _canon(self, oid: int) -> str:
        item = self.opportunity(oid)
        if not item:
            raise LookupError(f"Annonce #{oid} introuvable.")
        return item["canonical_url"]

    def track(self, oid: int, body: dict) -> dict:
        return store.update_tracking(self.store, self._canon(oid), status=body.get("status"),
                                     is_favorite=body.get("favorite"), is_read=body.get("read"))

    def add_note(self, oid: int, body: dict) -> None:
        store.add_note(self.store, self._canon(oid), body.get("body", ""))

    def delete_note(self, note_id: int) -> None:
        store.delete_note(self.store, note_id)

    # ---------- indicateurs ----------
    def stats(self, now: Optional[datetime] = None) -> dict:
        now = now or datetime.now(timezone.utc)
        items = self._all_items()
        conn = self._radar()
        expired = 0
        if conn is not None:
            expired = conn.execute("SELECT COUNT(*) FROM opportunity WHERE duplicate_of IS NULL "
                                   "AND availability='expired'").fetchone()[0]
            conn.close()
        cutoff = (now - timedelta(hours=48)).isoformat()
        kpi = {
            "total": len(items), "expired": expired,
            "new_48h": sum(1 for i in items if (i["first_seen_at"] or "") >= cutoff),
            "freelance": sum(1 for i in items if i["category"] == "freelance"),
            "cdi": sum(1 for i in items if i["category"] == "cdi"),
            "cdd": sum(1 for i in items if i["category"] == "cdd"),
            "sage100": sum(1 for i in items if i["sage_product"] in ("sage100", "both")),
            "x3": sum(1 for i in items if i["sage_product"] in ("x3", "both")),
            "remote": sum(1 for i in items if i["work_mode"] == "remote"),
            "very_relevant": sum(1 for i in items if (i["score"] or 0) >= 75),
            "saved": sum(1 for i in items if i["favorite"]),
            "applications_sent": sum(1 for i in items if i["status"] in store.SENT_LIKE),
            "africa": sum(1 for i in items if i["zone"] in (1, 2, 3)),
            "cote_ivoire": sum(1 for i in items if i["zone"] == 1),
            "unread": sum(1 for i in items if not i["read"] and i["status"] != "archived"),
        }
        days = [(now - timedelta(days=n)).date().isoformat() for n in range(29, -1, -1)]
        per_day = Counter((i["first_seen_at"] or "")[:10] for i in items)
        top = lambda c, n: [{"label": k, "count": v} for k, v in c.most_common(n)]
        techs = Counter()
        for i in items:
            techs.update(i["technologies"])
            if i["sage_product"] in ("x3", "both"):
                techs["Sage X3"] += 1
            if i["sage_product"] in ("sage100", "both"):
                techs["Sage 100"] += 1
        return {
            "kpi": kpi,
            "evolution": [{"label": d, "count": per_day.get(d, 0)} for d in days],
            "by_contract": top(Counter(i["category"] for i in items), 4),
            "by_country": top(Counter(i["country"] or "Inconnu" for i in items), 8),
            "by_tech": top(techs, 10),
            "by_platform": top(Counter(i["domain"] for i in items), 8),
        }

    # ---------- notifications, historique, santé ----------
    def notifications(self) -> list[dict]:
        conn = self._radar()
        if conn is None:
            return []
        try:
            rows = conn.execute("SELECT * FROM notification WHERE channel='in_app' ORDER BY id DESC LIMIT 50").fetchall()
        finally:
            conn.close()
        read = store.read_notifications(self.store)
        out = []
        for r in rows:
            p = _json(r["payload_json"], {})
            flat = [{"id": i.get("id"), "title": i.get("title"), "category": i.get("category"),
                     "score": i.get("score")} for c in p.get("order", []) for i in (p.get("items", {}).get(c) or [])][:15]
            out.append({"id": r["id"], "run_id": r["search_run_id"], "created_at": r["created_at"],
                        "read": r["id"] in read, "date": p.get("date"), "status": p.get("status"),
                        "total": p.get("total", 0), "counts": p.get("counts", {}), "error": p.get("error"),
                        "found": p.get("found"), "items": flat})
        return out

    def mark_notification(self, nid: int) -> None:
        store.mark_notification_read(self.store, nid)

    def runs(self) -> list[dict]:
        conn = self._radar()
        if conn is None:
            return []
        try:
            rows = conn.execute("SELECT * FROM search_run ORDER BY id DESC LIMIT 60").fetchall()
        finally:
            conn.close()
        out = []
        for r in rows:
            s = _json(r["stats_json"], {})
            srcs = (s.get("collection") or {}).get("sources", {})
            out.append({"id": r["id"], "trigger": r["trigger"], "attempt": r["attempt"], "status": r["status"],
                        "started_at": r["started_at"], "finished_at": r["finished_at"], "error": r["error"],
                        "found": s.get("found", 0), "new": s.get("new", 0), "duration_s": s.get("duration_s"),
                        "sources": {k: {"status": v.get("status"), "found": v.get("found", 0),
                                        "error": v.get("error")} for k, v in srcs.items()},
                        "ai": s.get("ai") or {}})
        return out

    def health(self) -> dict:
        conn = self._radar()
        if conn is None:
            return {"state": "never", "message": "Aucune base trouvée : lancez un cycle ou faites « git pull »."}
        try:
            return cycle.health(conn, self.settings)
        finally:
            conn.close()

    # ---------- profil ----------
    def get_profile(self) -> dict:
        return config.load_profile(self.config_dir)

    def put_profile(self, body: dict) -> dict:
        config.save_profile(body, self.config_dir)
        return config.load_profile(self.config_dir)
