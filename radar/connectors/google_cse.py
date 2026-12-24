"""Google Programmable Search : OBSOLÈTE. L'API est fermée aux nouveaux clients et s'arrête le 1er janvier 2027.
Conservé pour les anciens utilisateurs ; utilisez `serper` à la place."""
from __future__ import annotations

from radar.connectors.websearch import WebSearchConnector

API = "https://www.googleapis.com/customsearch/v1"


class GoogleCseConnector(WebSearchConnector):
    def prepare(self) -> None:
        self.key = self.require_secret("GOOGLE_CSE_KEY")
        self.cx = self.require_secret("GOOGLE_CSE_CX")

    def search(self, phrase: str) -> list[dict]:
        data = self.get_json(API, params={"key": self.key, "cx": self.cx, "q": phrase,
                                          "num": int(self.cfg.get("max_results_per_query", 10))})
        return data.get("items", [])
