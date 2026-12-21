"""Client Gemini (API REST) : génération de JSON, gestion des quotas et des erreurs."""
from __future__ import annotations

import json
import re
import time
from typing import Any, Optional

API = "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"


class AIError(Exception):
    """Erreur sur UNE annonce : on passe à la suivante."""


class AIQuotaError(AIError):
    """Quota atteint : on s'arrête proprement, reprise au prochain cycle."""


class AIFatalError(AIError):
    """Clé refusée ou accès interdit : inutile de continuer."""


class AIModelNotFound(AIError):
    """Modèle indisponible : on tente le suivant."""


def _extract_json(text: str) -> dict:
    text = text.strip()
    text = re.sub(r"^```(?:json)?\s*|\s*```$", "", text, flags=re.I)
    try:
        data = json.loads(text)
    except ValueError:
        m = re.search(r"\{.*\}", text, re.S)
        if not m:
            raise AIError("réponse IA sans JSON")
        try:
            data = json.loads(m.group(0))
        except ValueError as exc:
            raise AIError("JSON de l'IA invalide") from exc
    if not isinstance(data, dict):
        raise AIError("la réponse IA n'est pas un objet JSON")
    return data


class GeminiClient:
    def __init__(self, session, api_key: str, models: list[str], timeout: int = 60,
                 temperature: float = 0.2, sleep=time.sleep):
        if not api_key:
            raise AIFatalError("GEMINI_API_KEY manquante (voir .env).")
        self.session, self.api_key, self.models = session, api_key, [m for m in models if m]
        self.timeout, self.temperature, self.sleep = timeout, temperature, sleep
        self.last_model: Optional[str] = None

    def _call(self, model: str, system: str, user: str) -> dict:
        body = {
            "systemInstruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": user}]}],
            "generationConfig": {"temperature": self.temperature,
                                 "responseMimeType": "application/json"},
        }
        last = "erreur réseau"
        for attempt in range(3):                      # nouvelles tentatives sur 5xx / réseau
            try:
                r = self.session.post(API.format(model=model), json=body, timeout=self.timeout,
                                      headers={"x-goog-api-key": self.api_key,
                                               "Content-Type": "application/json"})
            except Exception as exc:
                last = f"réseau : {exc}"
                self.sleep(2 * (attempt + 1))
                continue
            code = r.status_code
            if code == 200:
                return r.json()
            msg = ""
            try:
                msg = (r.json().get("error") or {}).get("message", "")[:160]
            except Exception:
                pass
            if code == 404:
                raise AIModelNotFound(f"modèle {model} introuvable ou indisponible")
            if code == 429:
                raise AIQuotaError(f"quota atteint pour {model}")
            if code in (401, 403) or (code == 400 and "api key" in msg.lower()):
                raise AIFatalError(f"clé refusée ou accès interdit (HTTP {code}) {msg}")
            if code >= 500:
                last = f"HTTP {code}"
                self.sleep(3 * (attempt + 1))
                continue
            raise AIError(f"requête refusée (HTTP {code}) {msg}")
        raise AIModelNotFound(f"modèle {model} indisponible ({last})")

    def generate_json(self, system: str, user: str) -> dict:
        last_exc: Optional[Exception] = None
        for model in self.models:
            try:
                payload = self._call(model, system, user)
            except AIModelNotFound as exc:
                last_exc = exc
                continue
            self.last_model = model
            cands = payload.get("candidates") or []
            if not cands:
                reason = (payload.get("promptFeedback") or {}).get("blockReason", "aucune réponse")
                raise AIError(f"réponse vide ({reason})")
            parts = (cands[0].get("content") or {}).get("parts") or []
            text = "".join(p.get("text", "") for p in parts if not p.get("thought"))
            return _extract_json(text)
        raise AIFatalError(f"aucun modèle disponible : {last_exc}")
