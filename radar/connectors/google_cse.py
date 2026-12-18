"""Google Programmable Search : découverte de pages d'offres (optionnel)."""
from __future__ import annotations

from radar.classify import classify_category, detect_work_mode
from radar.connectors.base import BaseConnector
from radar.http import RobotsCache
from radar.jsonld import parse_jobposting
from radar.models import RawListing

API = "https://www.googleapis.com/customsearch/v1"


class GoogleCseConnector(BaseConnector):
    def fetch(self) -> list[RawListing]:
        key = self.require_secret("GOOGLE_CSE_KEY")
        cx = self.require_secret("GOOGLE_CSE_CX")
        fetch_pages = bool(self.cfg.get("fetch_pages", False))
        robots = RobotsCache(self.session, self.session.headers.get("User-Agent", ""), self.timeout) \
            if fetch_pages else None
        per_day = int(self.cfg.get("max_queries", 6))   # quota gratuit ~100 requêtes/jour
        out: list[RawListing] = []
        for kw in self.queries(per_day):
            data = self.get_json(API, params={"key": key, "cx": cx, "q": kw["phrase"],
                                              "num": int(self.cfg.get("max_results_per_query", 10))})
            for item in data.get("items", []):
                title, link = item.get("title"), item.get("link")
                if not title or not link:
                    continue
                snippet = item.get("snippet") or ""
                listing = RawListing(
                    title=title, source_url=link, description=snippet or None,
                    category=classify_category(title, snippet) if classify_category(title, snippet) != "other"
                    else kw["category"],
                    work_mode=detect_work_mode(title, snippet))
                if fetch_pages and robots and robots.allowed(link):
                    self._enrich(listing)
                    self.pause()
                out.append(listing)
            self.pause()
        self.last_stats = {"queries": len(self.queries(per_day)), "listings": len(out)}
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
        for field_name in ("company", "description", "published_at", "deadline_at",
                           "country", "city", "contract_type", "salary_text"):
            if info.get(field_name):
                setattr(listing, field_name, info[field_name])
        if info.get("category"):
            listing.category = info["category"]
        if info.get("work_mode"):
            listing.work_mode = info["work_mode"]
