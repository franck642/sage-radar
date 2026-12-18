"""Diagnostic des alertes e-mail : montre ce que le radar voit, sans rien modifier."""
import email, imaplib, re
from collections import Counter
from datetime import date, timedelta
from urllib.parse import urlsplit

from radar import config
from radar.connectors.imap_alerts import (_MONTHS, _AnchorParser, _body_html, _decode,
                                          _norm, parse_alert_email)

config.load_env()
cfg = [s for s in config.load_sources() if s["name"] == "gmail_alerts"][0]["config"]
senders = cfg["senders"]
d = date.today() - timedelta(days=int(cfg.get("lookback_days", 7)))
since = f"{d.day:02d}-{_MONTHS[d.month - 1]}-{d.year}"
c = imaplib.IMAP4_SSL("imap.gmail.com")
c.login(config.secret("GMAIL_ADDRESS", True), config.secret("GMAIL_APP_PASSWORD", True))
c.select("INBOX", readonly=True)
shown = 0
for s in senders:
    typ, data = c.search(None, f'(FROM "{s}" SINCE {since})')
    for n in (data[0].split() if data and data[0] else []):
        typ, md = c.fetch(n, "(BODY.PEEK[])")
        raw = md[0][1]
        msg = email.message_from_bytes(raw)
        p = _AnchorParser(); p.feed(_body_html(msg))
        found = parse_alert_email(raw, senders)
        print(f"[{s}] {_decode(msg.get('Subject'))[:60]!r} liens={len(p.anchors)} offres={len(found)}")
        if shown < 6:          # détail des 6 premiers messages seulement
            shown += 1
            for href, text in p.anchors[:12]:
                u = urlsplit(href)
                path = re.sub(r"\d+", "N", u.path)[:50]
                print(f"      {u.netloc[:32]}{path}  <-  {_norm(text)[:45]!r}")
c.logout()
