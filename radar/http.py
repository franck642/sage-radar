"""Accès HTTP poli : session identifiée, respect de robots.txt."""
from __future__ import annotations

from urllib.parse import urlsplit
from urllib.robotparser import RobotFileParser

import requests

DEFAULT_UA = "SageOpportunityRadar/0.1 (veille personnelle)"


def make_session(user_agent: str = DEFAULT_UA) -> requests.Session:
    s = requests.Session()
    s.headers.update({"User-Agent": user_agent, "Accept-Language": "fr,en;q=0.8"})
    return s


class RobotsCache:
    """Vérifie robots.txt avant de lire une page. En cas de doute : on s'abstient."""

    def __init__(self, session, user_agent: str = DEFAULT_UA, timeout: int = 10):
        self.session = session
        self.user_agent = user_agent
        self.timeout = timeout
        self._cache: dict[str, RobotFileParser] = {}

    def allowed(self, url: str) -> bool:
        parts = urlsplit(url)
        base = f"{parts.scheme}://{parts.netloc}"
        if base not in self._cache:
            rp = RobotFileParser()
            try:
                r = self.session.get(base + "/robots.txt", timeout=self.timeout)
                if r.status_code == 200:
                    rp.parse(r.text.splitlines())
                elif r.status_code in (401, 403):
                    rp.disallow_all = True
                else:
                    rp.allow_all = True
            except Exception:
                rp.disallow_all = True
            self._cache[base] = rp
        return self._cache[base].can_fetch(self.user_agent, url)
