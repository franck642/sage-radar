"""Vérification d'une annonce : lien accessible ? expirée ? Jamais « active » sans preuve."""
from __future__ import annotations

import re
from datetime import date
from urllib.parse import urlsplit

from radar.jsonld import parse_jobposting
from radar.utils import parse_date

EXPIRED_RE = re.compile(
    r"(offre (est )?(expir[ée]e|pourvue|cl[oô]tur[ée]e)|n'est plus disponible|plus d'offre|"
    r"no longer (available|accepting)|job (has )?(expired|been filled|is closed)|position (has been )?filled|"
    r"cette annonce a expir[ée]|poste pourvu)", re.I)


def check_url(session, robots, url: str, timeout: int = 10, today: date | None = None) -> dict:
    """Renvoie {availability, http_status, note, info}. info = données JSON-LD éventuelles."""
    today = today or date.today()
    if robots is not None and not robots.allowed(url):
        return {"availability": "unverified", "http_status": None,
                "note": "lecture interdite par robots.txt", "info": None}
    try:
        r = session.get(url, timeout=timeout, allow_redirects=True)
    except Exception as exc:
        return {"availability": "unreachable", "http_status": None, "note": f"échec : {exc}", "info": None}
    code = r.status_code
    if code in (404, 410):
        return {"availability": "expired", "http_status": code, "note": "page introuvable", "info": None}
    if code in (401, 403, 429, 999):
        return {"availability": "unverified", "http_status": code,
                "note": "accès refusé aux robots", "info": None}
    if code >= 400:
        return {"availability": "unreachable", "http_status": code, "note": f"HTTP {code}", "info": None}
    final = urlsplit(getattr(r, "url", url) or url)
    if final.path in ("", "/") and urlsplit(url).path not in ("", "/"):
        return {"availability": "expired", "http_status": code,
                "note": "redirigée vers l'accueil", "info": None}
    html = r.text or ""
    info = parse_jobposting(html)
    if EXPIRED_RE.search(html):
        return {"availability": "expired", "http_status": code, "note": "mention d'expiration", "info": info}
    deadline = parse_date(info.get("deadline_at")) if info else None
    if deadline and deadline < today:
        return {"availability": "expired", "http_status": code, "note": "date limite dépassée", "info": info}
    return {"availability": "active", "http_status": code, "note": "page accessible", "info": info}
