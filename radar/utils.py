"""Fonctions utilitaires : dates, normalisation d'URL, empreinte de dédoublonnage."""
from __future__ import annotations

import hashlib
import re
import unicodedata
from datetime import datetime, timezone
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

_TRACKING_PARAMS = {
    "gclid", "fbclid", "msclkid", "mc_cid", "mc_eid", "ref", "refid",
    "trk", "trackingid", "origin", "source", "campaign", "cmpid", "tracking",
}


def utcnow_iso() -> str:
    return datetime.now(timezone.utc).replace(microsecond=0).isoformat()


def canonicalize_url(url: str) -> str:
    """Normalise une URL : minuscules, sans fragment ni paramètres de suivi."""
    parts = urlsplit(url.strip())
    scheme = (parts.scheme or "https").lower()
    host = parts.netloc.lower()
    if host.startswith("www."):
        host = host[4:]
    query = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=True)
        if not k.lower().startswith("utm_") and k.lower() not in _TRACKING_PARAMS
    ]
    query.sort()
    path = parts.path.rstrip("/") or "/"
    return urlunsplit((scheme, host, path, urlencode(query), ""))


def _normalize_text(text: str | None) -> str:
    if not text:
        return ""
    text = unicodedata.normalize("NFKD", text)
    text = "".join(c for c in text if not unicodedata.combining(c))
    text = re.sub(r"[^a-z0-9]+", " ", text.lower())
    return text.strip()


def content_hash(title: str, company: str | None, country: str | None) -> str:
    """Empreinte stable pour repérer la même annonce publiée sur plusieurs sites."""
    base = "|".join([_normalize_text(title), _normalize_text(company), _normalize_text(country)])
    return hashlib.sha256(base.encode("utf-8")).hexdigest()


def parse_date(value) -> "date | None":
    """Lit une date ISO (avec ou sans heure). Renvoie None si illisible."""
    from datetime import date, datetime
    if not value:
        return None
    s = str(value).strip().replace("Z", "+00:00")
    try:
        return datetime.fromisoformat(s).date()
    except ValueError:
        try:
            return date.fromisoformat(s[:10])
        except ValueError:
            return None
