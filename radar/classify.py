"""Classification légère (règles) : catégorie, mode de travail, pertinence de base."""
from __future__ import annotations

import re

_FREELANCE = re.compile(
    r"\b(freelance|free-lance|ind[ée]pendant|tjm|taux journalier|portage salarial|contractor|"
    r"mission freelance|prestation de service)\b", re.I)
_CDI = re.compile(r"\b(cdi|permanent|contrat [àa] dur[ée]e ind[ée]termin[ée]e)\b", re.I)
_CDD = re.compile(
    r"\b(cdd|int[ée]rim|temporary|fixed[- ]term|contrat [àa] dur[ée]e d[ée]termin[ée]e)\b", re.I)
_HYBRID = re.compile(r"\b(hybride|hybrid|t[ée]l[ée]travail partiel)\b", re.I)
_REMOTE = re.compile(
    r"\b(full[- ]remote|100 ?% remote|remote|t[ée]l[ée]travail|[àa] distance|teletravail)\b", re.I)
_ONSITE = re.compile(r"\b(sur site|pr[ée]sentiel|on[- ]?site)\b", re.I)


def classify_category(*texts: str | None) -> str:
    text = " ".join(t for t in texts if t)
    if _FREELANCE.search(text):
        return "freelance"
    if _CDI.search(text):
        return "cdi"
    if _CDD.search(text):
        return "cdd"
    return "other"


def detect_work_mode(*texts: str | None) -> str:
    text = " ".join(t for t in texts if t)
    if _HYBRID.search(text):
        return "hybrid"
    if _REMOTE.search(text):
        return "remote"
    if _ONSITE.search(text):
        return "onsite"
    return "unknown"


def profile_terms(profile: dict) -> list[str]:
    """Termes qui rendent une annonce potentiellement pertinente (compétences fortes + Sage/ERP)."""
    terms = {"sage", "erp", "x3"}
    for sk in profile.get("skills", []):
        if int(sk.get("weight", 0)) >= 6:
            terms.add(sk["name"].lower())
    return sorted(terms)


def matches_profile(text: str, profile: dict) -> bool:
    low = text.lower()
    return any(re.search(r"(?<!\w)" + re.escape(t) + r"(?!\w)", low) for t in profile_terms(profile))
