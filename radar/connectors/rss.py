"""Flux RSS / Atom : sources déclarées dans sources.yaml (config.feeds)."""
from __future__ import annotations

import html as htmllib
import re
import xml.etree.ElementTree as ET
from email.utils import parsedate_to_datetime

from radar.classify import classify_category, detect_work_mode, matches_profile
from radar.connectors.base import BaseConnector, ConnectorError
from radar.models import RawListing

_ATOM = "{http://www.w3.org/2005/Atom}"


def _text(el) -> str:
    return (el.text or "").strip() if el is not None else ""


def _clean(s: str) -> str:
    return re.sub(r"\s+", " ", htmllib.unescape(re.sub(r"<[^>]+>", " ", s))).strip()


def _date(s: str) -> str | None:
    if not s:
        return None
    try:
        return parsedate_to_datetime(s).isoformat()
    except (TypeError, ValueError):
        return s  # Atom : déjà en ISO 8601


def parse_feed(xml_text: str) -> list[dict]:
    try:
        root = ET.fromstring(xml_text)
    except ET.ParseError as exc:
        raise ConnectorError(f"Flux RSS illisible : {exc}") from exc
    items = []
    for it in root.iter("item"):
        items.append({"title": _text(it.find("title")), "link": _text(it.find("link")),
                      "summary": _text(it.find("description")),
                      "date": _date(_text(it.find("pubDate")))})
    for en in root.iter(_ATOM + "entry"):
        link = en.find(_ATOM + "link")
        items.append({"title": _text(en.find(_ATOM + "title")),
                      "link": (link.get("href") if link is not None else "") or "",
                      "summary": _text(en.find(_ATOM + "summary")) or _text(en.find(_ATOM + "content")),
                      "date": _text(en.find(_ATOM + "updated")) or _text(en.find(_ATOM + "published")) or None})
    return items


class RssConnector(BaseConnector):
    def fetch(self) -> list[RawListing]:
        feeds = self.cfg.get("feeds", [])
        if not feeds:
            raise ConnectorError("Aucun flux dans config.feeds de cette source.")
        out: list[RawListing] = []
        failures = 0
        for feed in feeds:
            try:
                r = self.session.get(feed["url"], timeout=self.timeout)
                if r.status_code >= 400:
                    raise ConnectorError(f"HTTP {r.status_code}")
                items = parse_feed(r.text)
            except Exception as exc:
                failures += 1
                self.last_stats.setdefault("errors", []).append(f"{feed.get('url')}: {exc}")
                continue
            for it in items:
                text = f"{it['title']} {_clean(it['summary'])}"
                if not it["title"] or not it["link"] or not matches_profile(text, self.profile):
                    continue
                desc = _clean(it["summary"]) or None
                category = classify_category(text)
                if category == "other" and feed.get("default_category"):
                    category = feed["default_category"]
                out.append(RawListing(
                    title=_clean(it["title"]), source_url=it["link"], description=desc,
                    category=category, country=feed.get("country"),
                    work_mode=detect_work_mode(text), published_at=it["date"]))
            self.pause()
        if failures == len(feeds):
            raise ConnectorError("Tous les flux ont échoué : " + "; ".join(self.last_stats["errors"]))
        self.last_stats["listings"] = len(out)
        return out
