"""Serper.dev : résultats Google en JSON (2 500 requêtes gratuites à l'inscription), ciblage par pays."""
from __future__ import annotations

from radar.connectors.base import ConnectorError
from radar.connectors.websearch import WebSearchConnector

API = "https://google.serper.dev/search"


class SerperConnector(WebSearchConnector):
    def prepare(self) -> None:
        self.key = self.require_secret("SERPER_API_KEY")

    def search(self, phrase: str) -> list[dict]:
        body = {"q": phrase, "gl": self.cfg.get("gl", "ci"), "hl": self.cfg.get("hl", "fr"),
                "num": int(self.cfg.get("max_results_per_query", 10))}
        try:
            r = self.session.post(API, json=body, timeout=self.timeout,
                                  headers={"X-API-KEY": self.key, "Content-Type": "application/json"})
        except Exception as exc:
            raise ConnectorError(f"Serper injoignable : {type(exc).__name__}") from exc
        if r.status_code in (401, 403):
            raise ConnectorError("Serper : clé refusée (vérifiez SERPER_API_KEY).")
        if r.status_code in (402, 429):
            raise ConnectorError("Serper : crédits épuisés ou limite atteinte.")
        if r.status_code >= 400:
            raise ConnectorError(f"Serper : HTTP {r.status_code}")
        try:
            data = r.json()
        except ValueError as exc:
            raise ConnectorError("Serper : réponse illisible") from exc
        return [{"title": o.get("title"), "link": o.get("link"), "snippet": o.get("snippet")}
                for o in data.get("organic", [])]
