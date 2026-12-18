"""France Travail : API « Offres d'emploi v2 » (OAuth2 client credentials)."""
from __future__ import annotations

import re

from radar.classify import classify_category, detect_work_mode
from radar.connectors.base import BaseConnector, ConnectorError
from radar.models import RawListing

TOKEN_URL = "https://entreprise.francetravail.fr/connexion/oauth2/access_token?realm=%2Fpartenaire"
SEARCH_URL = "https://api.francetravail.io/partenaire/offresdemploi/v2/offres/search"
SCOPE = "api_offresdemploiv2 o2dsoffre"


def map_offer(o: dict) -> RawListing | None:
    title = o.get("intitule")
    offer_id = o.get("id")
    url = (o.get("origineOffre") or {}).get("urlOrigine") or (
        f"https://candidat.francetravail.fr/offres/recherche/detail/{offer_id}" if offer_id else None)
    if not title or not url:
        return None
    ctype = (o.get("typeContrat") or "").upper()
    desc = o.get("description") or ""
    if ctype == "CDI":
        category = "cdi"
    elif ctype == "CDD":
        category = "cdd"
    elif ctype == "LIB":
        category = "freelance"
    else:
        category = classify_category(title, desc)
    lieu = (o.get("lieuTravail") or {}).get("libelle") or ""
    city = re.sub(r"^\d+\s*-\s*", "", lieu).strip() or None
    return RawListing(
        title=title, source_url=url, company=(o.get("entreprise") or {}).get("nom"),
        description=desc or None, category=category,
        contract_type=o.get("typeContratLibelle") or ctype or None,
        country="France", city=city, work_mode=detect_work_mode(title, desc),
        salary_text=(o.get("salaire") or {}).get("libelle"),
        currency="EUR", published_at=o.get("dateCreation"), external_id=str(offer_id) if offer_id else None,
    )


class FranceTravailConnector(BaseConnector):
    def _token(self) -> str:
        cid = self.require_secret("FT_CLIENT_ID")
        secret = self.require_secret("FT_CLIENT_SECRET")
        try:
            r = self.session.post(
                TOKEN_URL, timeout=self.timeout,
                data={"grant_type": "client_credentials", "client_id": cid,
                      "client_secret": secret, "scope": SCOPE})
        except Exception as exc:
            raise ConnectorError(f"France Travail : authentification impossible : {exc}") from exc
        if r.status_code != 200:
            raise ConnectorError(f"France Travail : authentification refusée (HTTP {r.status_code}).")
        token = r.json().get("access_token")
        if not token:
            raise ConnectorError("France Travail : jeton absent de la réponse.")
        return token

    def fetch(self) -> list[RawListing]:
        headers = {"Authorization": f"Bearer {self._token()}", "Accept": "application/json"}
        out: list[RawListing] = []
        for kw in self.queries():
            params = {"motsCles": kw["phrase"], "range": "0-49", "sort": 1}
            data = self.get_json(SEARCH_URL, params=params, headers=headers)
            for offer in data.get("resultats", []):
                listing = map_offer(offer)
                if listing:
                    if kw["category"] == "freelance" and listing.category == "other":
                        listing.category = "freelance" if classify_category(
                            listing.title, listing.description) == "freelance" else "other"
                    out.append(listing)
            self.pause()
        self.last_stats = {"queries": len(self.queries()), "listings": len(out)}
        return out
