"""Socle des moteurs de recherche web (Serper, Google CSE) : plan de requêtes orienté Afrique."""
from __future__ import annotations

from radar.classify import classify_category, detect_work_mode
from radar.connectors.base import BaseConnector
from radar.http import RobotsCache
from radar.jsonld import parse_jobposting
from radar.models import RawListing
from radar.normalize import country_from_url

DEFAULT_SITES = ["emploi.ci", "goafricaonline.com", "michaelpageafrica.com"]
DEFAULT_REGIONS = ["Abidjan", "Côte d'Ivoire"]
SITE_QUERY = '("Sage X3" OR "Sage 100" OR ERP OR "SQL Server" OR "support applicatif") site:{site}'


class WebSearchConnector(BaseConnector):
    def prepare(self) -> None:
        """Vérifie les secrets avant toute requête."""

    def search(self, phrase: str) -> list[dict]:
        """Renvoie [{title, link, snippet}]."""
        raise NotImplementedError

    def plan(self, limit: int) -> list[dict]:
        """Afrique d'abord : 1) sites d'emploi ciblés, 2) mots-clés + Abidjan/Côte d'Ivoire, 3) mots-clés seuls."""
        sites = self.cfg.get("sites", DEFAULT_SITES)
        regions = self.cfg.get("region_suffixes", DEFAULT_REGIONS)
        n_kw = int(self.cfg.get("region_keywords", 6))
        base = sorted(self.profile["keywords"], key=lambda k: k.get("priority", 5))
        out = [{"phrase": SITE_QUERY.format(site=site), "category": "other"} for site in sites]
        out += [{"phrase": f"{k['phrase']} {reg}", "category": k["category"]} for reg in regions for k in base[:n_kw]]
        out += base
        seen, plan = set(), []
        for q in out:
            if q["phrase"] not in seen:
                seen.add(q["phrase"])
                plan.append(q)
        return plan[:limit]

    def fetch(self) -> list[RawListing]:
        self.prepare()
        fetch_pages = bool(self.cfg.get("fetch_pages", False))
        robots = RobotsCache(self.session, self.session.headers.get("User-Agent", ""), self.timeout) \
            if fetch_pages else None
        plan = self.plan(int(self.cfg.get("max_queries", 30)))
        out: list[RawListing] = []
        for kw in plan:
            for item in self.search(kw["phrase"]):
                title, link = item.get("title"), item.get("link")
                if not title or not link:
                    continue
                snippet = item.get("snippet") or ""
                category = classify_category(title, snippet)
                listing = RawListing(
                    title=title, source_url=link, description=snippet or None,
                    category=category if category != "other" else kw["category"],
                    country=country_from_url(link), work_mode=detect_work_mode(title, snippet))
                if fetch_pages and robots and robots.allowed(link):
                    self._enrich(listing)
                    self.pause()
                out.append(listing)
            self.pause()
        self.last_stats = {"queries": len(plan), "listings": len(out)}
        return out

    def _enrich(self, listing: RawListing) -> None:
        try:
            r = self.session.get(listing.source_url, timeout=self.timeout)
            if r.status_code != 200:
                return
            info = parse_jobposting(r.text)
        except Exception:
            return
        if not info:
            return
        for name in ("company", "description", "published_at", "deadline_at", "country", "city",
                     "contract_type", "salary_text"):
            if info.get(name):
                setattr(listing, name, info[name])
        if info.get("category"):
            listing.category = info["category"]
        if info.get("work_mode"):
            listing.work_mode = info["work_mode"]
