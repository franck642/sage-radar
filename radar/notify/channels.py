"""Canaux d'envoi : Telegram et e-mail (SMTP Gmail). Les secrets n'apparaissent jamais dans les erreurs."""
from __future__ import annotations

import html as htmllib
import re
import smtplib
import time
from email.message import EmailMessage
from typing import Callable, Optional


class NotifyError(Exception):
    pass


def scrub(text: str, secrets: list[Optional[str]]) -> str:
    """Retire les secrets d'un message d'erreur (il finit dans la base, donc dans le dépôt)."""
    for s in secrets:
        if s:
            text = text.replace(s, "***")
    return text


def strip_tags(text: str) -> str:
    return htmllib.unescape(re.sub(r"<[^>]+>", "", text))


class TelegramChannel:
    name = "telegram"

    def __init__(self, token: str, chat_id: str, session, sleep: Callable = time.sleep):
        self.token, self.chat_id, self.session, self.sleep = token, str(chat_id), session, sleep

    def _post(self, text: str, html: bool = True) -> None:
        body = {"chat_id": self.chat_id, "text": text, "disable_web_page_preview": True}
        if html:
            body["parse_mode"] = "HTML"
        url = f"https://api.telegram.org/bot{self.token}/sendMessage"
        last = "erreur réseau"
        for attempt in range(3):
            try:
                r = self.session.post(url, json=body, timeout=20)
            except Exception as exc:
                last = scrub(f"réseau : {exc}", [self.token])
                self.sleep(2 * (attempt + 1))
                continue
            try:
                data = r.json()
            except Exception:
                data = {}
            if r.status_code == 200 and data.get("ok"):
                return
            desc = str(data.get("description", ""))
            if r.status_code == 429:
                self.sleep(min(int((data.get("parameters") or {}).get("retry_after", 5)), 30))
                last = "limite de débit Telegram"
                continue
            if r.status_code == 400 and html and "parse" in desc.lower():
                return self._post(strip_tags(text), html=False)      # mise en forme refusée : texte brut
            if 400 <= r.status_code < 500:
                raise NotifyError(f"Telegram refuse l'envoi (HTTP {r.status_code}) : {scrub(desc, [self.token])}")
            last = f"HTTP {r.status_code}"
            self.sleep(2 * (attempt + 1))
        raise NotifyError(f"Telegram indisponible : {last}")

    def send(self, chunks: list[str]) -> None:
        for c in chunks:
            self._post(c)
            self.sleep(1)


class EmailChannel:
    name = "email"

    def __init__(self, user: str, password: str, to_addrs: list[str], smtp_factory: Optional[Callable] = None):
        self.user, self.password, self.to = user, password, to_addrs
        self.smtp_factory = smtp_factory or (lambda: smtplib.SMTP_SSL("smtp.gmail.com", 465, timeout=30))

    def send(self, subject: str, text: str, html: str) -> None:
        msg = EmailMessage()
        msg["From"], msg["To"], msg["Subject"] = self.user, ", ".join(self.to), subject
        msg.set_content(text)
        msg.add_alternative(html, subtype="html")
        try:
            with self.smtp_factory() as smtp:
                smtp.login(self.user, self.password)
                smtp.send_message(msg)
        except Exception as exc:
            raise NotifyError(scrub(f"Envoi e-mail impossible : {exc}", [self.password])) from exc
