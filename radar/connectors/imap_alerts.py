"""Alertes e-mail (LinkedIn, Indeed, Malt, Free-Work...) lues dans un Gmail dédié.

La boîte est ouverte en LECTURE SEULE : aucun message n'est marqué lu ni modifié.
"""
from __future__ import annotations

import email
import imaplib
import re
from datetime import date, timedelta
from email.header import decode_header, make_header
from email.utils import parsedate_to_datetime
from html.parser import HTMLParser
from urllib.parse import urlsplit

from radar.classify import classify_category, detect_work_mode
from radar.connectors.base import BaseConnector, ConnectorError
from radar.models import RawListing
from radar.normalize import country_from_url
from radar.utils import canonicalize_url

_MONTHS = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"]
_JOB_PATH = re.compile(
    r"(/comm/jobs/view/|/jobs?/view|/viewjob|/rc/clk|/pagead/clk|/job-mission|/offre|/emploi|"
    r"/mission|/projects?/|/jobs?/)", re.I)
_NOISE = re.compile(
    r"(d[ée]sabonner|unsubscribe|pr[ée]f[ée]rences|voir plus|see more|afficher|manage|param[èe]tres|"
    r"modifier|alerte|settings|help|aide|confidentialit|privacy)", re.I)
# Boutons de navigation (« Voir les offres », « Postuler »...) et pages de résultats (« Offres d'emploi : X »)
_NAV = re.compile(
    r"^(voir|see|view|afficher|consulter|d[ée]couvrir|postuler|apply|plus d)\b|"
    r"^offres? d'emploi\s*:|^jobs?\s+in\b|^emplois?\s*:", re.I)


def _norm(text: str) -> str:
    return text.replace("\u2019", "'").replace("\u2018", "'").replace("\u00a0", " ")
DEFAULT_AFRICA_SENDERS = ["emploi.ci", "goafricaonline.com", "michaelpageafrica.com"]
_FREELANCE_SENDERS = ("malt.", "freelance", "comet", "crème", "creme")


class _AnchorParser(HTMLParser):
    def __init__(self):
        super().__init__()
        self.anchors: list[tuple[str, str]] = []
        self._href: str | None = None
        self._buf: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag == "a":
            self._href = dict(attrs).get("href")
            self._buf = []

    def handle_data(self, data):
        if self._href is not None:
            self._buf.append(data)

    def handle_endtag(self, tag):
        if tag == "a" and self._href is not None:
            self.anchors.append((self._href, re.sub(r"\s+", " ", "".join(self._buf)).strip()))
            self._href = None


def _decode(value: str | None) -> str:
    return str(make_header(decode_header(value or "")))


def _body_html(msg: email.message.Message) -> str:
    html, plain = "", ""
    for part in msg.walk():
        ctype = part.get_content_type()
        if ctype not in ("text/html", "text/plain"):
            continue
        payload = part.get_payload(decode=True)
        if payload is None:
            continue
        text = payload.decode(part.get_content_charset() or "utf-8", errors="replace")
        if ctype == "text/html":
            html += text
        else:
            plain += text
    return html or plain


def parse_alert_email(raw: bytes, allowed_domains: list[str]) -> list[RawListing]:
    msg = email.message_from_bytes(raw)
    subject = _decode(msg.get("Subject"))
    sender = _decode(msg.get("From")).lower()
    try:
        published = parsedate_to_datetime(msg.get("Date")).isoformat() if msg.get("Date") else None
    except (TypeError, ValueError):
        published = None
    parser = _AnchorParser()
    parser.feed(_body_html(msg))
    best: dict[str, tuple[str, str]] = {}
    for href, text in parser.anchors:
        text = _norm(text)
        if not href or not href.startswith("http") or len(text) < 6 \
                or _NOISE.search(text) or _NAV.search(text):
            continue
        host = urlsplit(href).netloc.lower()
        if not any(host.endswith(d) for d in allowed_domains) or not _JOB_PATH.search(urlsplit(href).path):
            continue
        key = canonicalize_url(href)
        if key not in best or len(text) > len(best[key][1]):
            best[key] = (href, text)
    freelance_hint = any(s in sender for s in _FREELANCE_SENDERS)
    out = []
    for href, title in best.values():
        category = classify_category(title, subject)
        if category == "other" and freelance_hint:
            category = "freelance"
        out.append(RawListing(title=title, source_url=href, category=category, country=country_from_url(href),
                              work_mode=detect_work_mode(title, subject), published_at=published))
    return out


class ImapAlertsConnector(BaseConnector):
    def __init__(self, *args, imap_factory=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._imap_factory = imap_factory or (lambda: imaplib.IMAP4_SSL("imap.gmail.com"))

    def fetch(self) -> list[RawListing]:
        user = self.require_secret("GMAIL_ADDRESS")
        pwd = self.require_secret("GMAIL_APP_PASSWORD")
        senders = list(self.cfg.get("senders", []))
        if senders:                                   # alertes des sites africains toujours surveillées
            senders += [d for d in DEFAULT_AFRICA_SENDERS if d not in senders]
        if not senders:
            raise ConnectorError("config.senders est vide : indiquez les domaines expéditeurs.")
        since_d = date.today() - timedelta(days=int(self.cfg.get("lookback_days", 7)))
        since = f"{since_d.day:02d}-{_MONTHS[since_d.month - 1]}-{since_d.year}"
        try:
            conn = self._imap_factory()
            conn.login(user, pwd)
            conn.select(self.cfg.get("mailbox", "INBOX"), readonly=True)
        except Exception as exc:
            raise ConnectorError(f"Connexion IMAP impossible : {exc}") from exc
        out: list[RawListing] = []
        scanned = 0
        seen_nums: set = set()
        try:
            for sender in senders:
                typ, data = conn.search(None, f'(FROM "{sender}" SINCE {since})')
                if typ != "OK" or not data or not data[0]:
                    continue
                for num in data[0].split():
                    if num in seen_nums:
                        continue
                    seen_nums.add(num)
                    typ, msgdata = conn.fetch(num, "(BODY.PEEK[])")
                    if typ != "OK" or not msgdata or not msgdata[0]:
                        continue
                    scanned += 1
                    out.extend(parse_alert_email(msgdata[0][1], senders))
        finally:
            try:
                conn.logout()
            except Exception:
                pass
        self.last_stats = {"emails_scanned": scanned, "listings": len(out)}
        return out
