"""Socle des connecteurs : un connecteur = une source, renvoie des RawListing."""
from __future__ import annotations

import logging
import time
from typing import Any, Optional

from radar import config
from radar.http import DEFAULT_UA, make_session
from radar.models import RawListing

log = logging.getLogger("radar.connectors")


class ConnectorError(Exception):
    """Erreur propre à une source : isolée, elle n'arrête pas les autres sources."""


class BaseConnector:
    def __init__(self, source: dict, profile: dict, settings: dict, session=None):
        self.source = source
        self.name = source["name"]
        self.cfg: dict = source.get("config", {}) or {}
        self.profile = profile
        self.settings = settings
        ua = settings.get("verification", {}).get("user_agent", DEFAULT_UA)
        self.timeout = int(settings.get("verification", {}).get("timeout_seconds", 10))
        self.session = session or make_session(ua)
        self.sleep = time.sleep          # remplacé par un faux dans les tests
        self.last_stats: dict[str, Any] = {}

    # --- à surcharger -------------------------------------------------
    def fetch(self) -> list[RawListing]:
        raise NotImplementedError

    # --- aides communes -----------------------------------------------
    def queries(self, limit: Optional[int] = None) -> list[dict]:
        kws = sorted(self.profile["keywords"], key=lambda k: k.get("priority", 5))
        limit = limit or int(self.cfg.get("max_queries", 8))
        return kws[:limit]

    def require_secret(self, name: str) -> str:
        value = config.secret(name)
        if not value:
            raise ConnectorError(f"Secret manquant : {name} (à définir dans .env ou GitHub Secrets).")
        return value

    def pause(self) -> None:
        self.sleep(float(self.cfg.get("rate_limit_seconds", 1)))

    def get_json(self, url: str, **kwargs) -> Any:
        try:
            r = self.session.get(url, timeout=self.timeout, **kwargs)
        except Exception as exc:
            raise ConnectorError(f"Appel impossible ({url.split('?')[0]}) : {exc}") from exc
        if r.status_code == 204:
            return {}
        if r.status_code >= 400:
            raise ConnectorError(f"HTTP {r.status_code} sur {url.split('?')[0]}")
        try:
            return r.json()
        except ValueError as exc:
            raise ConnectorError(f"Réponse non JSON de {url.split('?')[0]}") from exc
