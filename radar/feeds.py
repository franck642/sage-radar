"""Découverte et test de flux RSS/Atom d'un site d'emploi (à lancer depuis votre ordinateur)."""
from __future__ import annotations

import re
from html.parser import HTMLParser
from urllib.parse import urljoin, urlsplit

from radar.classify import matches_profile
from radar.connectors.rss import parse_feed

COMMON_PATHS = ["/feed", "/feed/", "/rss", "/rss.xml", "/feed.xml", "/atom.xml", "/index.xml", "/?feed=rss2",
                "/jobs/feed", "/emplois/feed", "/offres/feed", "/rss/jobs"]
_FEED_TYPES = ("application/rss+xml", "application/atom+xml", "application/xml", "text/xml")
_HINT = re.compile(r"(rss|feed|atom|flux)", re.I)


class _LinkParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.declared: list[str] = []     # <link rel="alternate" type="application/rss+xml">
        self.hinted: list[str] = []       # <a href="…rss…"> (ex. le bouton RSS de la page)

    def handle_starttag(self, tag, attrs):
        a = dict(attrs)
        href = a.get("href")
        if not href:
            return
        if tag == "link" and "alternate" in (a.get("rel") or "").lower() and (a.get("type") or "").lower() in _FEED_TYPES:
            self.declared.append(href)
        elif tag == "a" and (_HINT.search(href) or _HINT.search(a.get("title") or "") or _HINT.search(a.get("class") or "")):
            self.hinted.append(href)


def candidate_urls(html: str, base_url: str) -> list[str]:
    p = _LinkParser()
    p.feed(html or "")
    root = "{0.scheme}://{0.netloc}".format(urlsplit(base_url))
    ordered = [urljoin(base_url, h) for h in p.declared + p.hinted] + [root + path for path in COMMON_PATHS]
    seen, out = set(), []
    for u in ordered:
        if u.startswith("http") and u not in seen:
            seen.add(u)
            out.append(u)
    return out[:14]


def probe(session, robots, url: str, profile: dict, timeout: int = 10) -> dict:
    res = {"url": url, "ok": False, "items": 0, "relevant": 0, "note": ""}
    if robots is not None and not robots.allowed(url):
        res["note"] = "interdit par robots.txt"
        return res
    try:
        r = session.get(url, timeout=timeout)
    except Exception as exc:
        res["note"] = f"injoignable ({type(exc).__name__})"
        return res
    if r.status_code != 200:
        res["note"] = f"HTTP {r.status_code}"
        return res
    try:
        items = parse_feed(r.text)
    except Exception:
        res["note"] = "ce n'est pas un flux RSS/Atom"
        return res
    if not items:
        res["note"] = "flux vide"
        return res
    res.update(ok=True, items=len(items), note="flux valide",
               relevant=sum(1 for it in items if matches_profile(f"{it['title']} {it['summary']}", profile)))
    return res


def discover(session, robots, site_url: str, profile: dict, timeout: int = 10) -> list[dict]:
    html = ""
    if robots is None or robots.allowed(site_url):
        try:
            r = session.get(site_url, timeout=timeout)
            html = r.text if r.status_code == 200 else ""
        except Exception:
            html = ""
    return [probe(session, robots, u, profile, timeout) for u in candidate_urls(html, site_url)]


def yaml_snippet(url: str, country: str) -> str:
    return f'      - {{url: "{url}", country: "{country}", default_category: other}}'
