"""Adzuna : API de recherche d'offres (France, Belgique, Suisse, Canada...)."""
from __future__ import annotations

from radar.classify import classify_category, detect_work_mode
from radar.connectors.base import BaseConnector
from radar.models import RawListing

API = "https://api.adzuna.com/v1/api/jobs/{country}/search/1"
COUNTRY_NAMES = {"fr": "France", "be": "Belgique", "ch": "Suisse", "ca": "Canada",
                 "gb": "Royaume-Uni", "de": "Allemagne", "nl": "Pays-Bas"}


def map_result(r: dict, country_code: str) -> RawListing | None:
    title, url = r.get("title"), r.get("redirect_url")
    if not title or not url:
        return None
    desc = r.get("description") or ""
    category = classify_category(title, desc)
    if category == "other":
        if r.get("contract_type") == "permanent":
            category = "cdi"
        elif r.get("contract_type") == "contract":
            category = "cdd"
    lo, hi = r.get("salary_min"), r.get("salary_max")
    return RawListing(
        title=title, source_url=url, company=(r.get("company") or {}).get("display_name"),
        description=desc or None, category=category, contract_type=r.get("contract_type"),
        country=COUNTRY_NAMES.get(country_code, country_code.upper()),
        city=(r.get("location") or {}).get("display_name"),
        work_mode=detect_work_mode(title, desc),
        salary_text=f"{lo}-{hi}" if lo and hi else None,
        published_at=r.get("created"), external_id=str(r.get("id")) if r.get("id") else None,
    )


class AdzunaConnector(BaseConnector):
    def fetch(self) -> list[RawListing]:
        app_id = self.require_secret("ADZUNA_APP_ID")
        app_key = self.require_secret("ADZUNA_APP_KEY")
        countries = self.cfg.get("countries", ["fr"])
        out: list[RawListing] = []
        queries = self.queries(int(self.cfg.get("max_queries", 6)))
        for cc in countries:
            for kw in queries:
                params = {"app_id": app_id, "app_key": app_key, "what": kw["phrase"],
                          "results_per_page": 50, "sort_by": "date"}
                data = self.get_json(API.format(country=cc), params=params,
                                     headers={"Accept": "application/json"})
                for r in data.get("results", []):
                    listing = map_result(r, cc)
                    if listing:
                        out.append(listing)
                self.pause()
        self.last_stats = {"countries": len(countries), "queries": len(queries), "listings": len(out)}
        return out
