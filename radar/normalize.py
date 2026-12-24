"""Normalisation : produit Sage, compétences, technologies, pays et zone géographique."""
from __future__ import annotations

import re
from typing import Optional

from radar.utils import _normalize_text

_X3 = re.compile(r"\bsage\s*x\s*3\b|\bx3\b", re.I)
_S100 = re.compile(r"\bsage\s*100c?\b", re.I)

TECH_TERMS = ["SQL Server", "SQL", "Python", "Odoo", "API REST", "REST", "JSON", "JavaScript",
              "Power BI", "PostgreSQL", "Oracle", "Java", ".NET", "Transact-SQL", "T-SQL"]

# zone 1 Côte d'Ivoire | 2 Afrique de l'Ouest | 3 Afrique francophone | 4 International
_COUNTRIES = {
    "Côte d'Ivoire": (1, ["cote d ivoire", "cote divoire", "ivory coast", "ci", "civ"]),
    "Sénégal": (2, ["senegal", "sn"]), "Bénin": (2, ["benin", "bj"]), "Togo": (2, ["tg"]),
    "Burkina Faso": (2, ["bf"]), "Mali": (2, ["ml"]), "Ghana": (2, ["gh"]),
    "Niger": (2, ["ne"]), "Guinée": (2, ["guinee", "guinea", "gn"]),
    "Cameroun": (3, ["cameroon", "cm"]), "Gabon": (3, ["ga"]), "Congo": (3, ["cg", "congo brazzaville"]),
    "Maroc": (3, ["morocco", "ma"]), "Tunisie": (3, ["tunisia", "tn"]), "Algérie": (3, ["algeria", "dz", "algerie"]),
    "Madagascar": (3, ["mg"]), "Tchad": (3, ["chad", "td"]), "Mauritanie": (3, ["mr"]), "Rwanda": (3, ["rw"]),
    "Nigeria": (3, ["ng"]), "Kenya": (3, ["ke"]), "Afrique du Sud": (3, ["south africa", "za"]), "Maurice": (3, ["mauritius", "mu"]),
    "Égypte": (3, ["egypt", "egypte", "eg"]),
    "République démocratique du Congo": (3, ["rdc", "rd congo", "drc", "cd", "republique democratique du congo"]),
    "France": (4, ["fr", "fra"]), "Belgique": (4, ["belgium", "be"]), "Suisse": (4, ["switzerland", "ch"]),
    "Canada": (4, ["ca"]), "Luxembourg": (4, ["lu"]),
}
_ALIAS: dict[str, tuple[str, int]] = {}
for _name, (_zone, _aliases) in _COUNTRIES.items():
    _ALIAS[_normalize_text(_name)] = (_name, _zone)
    for _a in _aliases:
        _ALIAS[_a] = (_name, _zone)

_CITIES = {
    "abidjan": "Côte d'Ivoire", "bouake": "Côte d'Ivoire", "yamoussoukro": "Côte d'Ivoire",
    "san pedro": "Côte d'Ivoire", "korhogo": "Côte d'Ivoire", "daloa": "Côte d'Ivoire", "grand bassam": "Côte d'Ivoire",
    "cocody": "Côte d'Ivoire", "marcory": "Côte d'Ivoire", "yopougon": "Côte d'Ivoire", "treichville": "Côte d'Ivoire",
    "koumassi": "Côte d'Ivoire", "abobo": "Côte d'Ivoire", "adjame": "Côte d'Ivoire", "bingerville": "Côte d'Ivoire",
    "port bouet": "Côte d'Ivoire", "riviera": "Côte d'Ivoire", "casablanca": "Maroc", "rabat": "Maroc", "tunis": "Tunisie",
    "alger": "Algérie", "lagos": "Nigeria", "nairobi": "Kenya", "johannesburg": "Afrique du Sud", "kigali": "Rwanda",
    "antananarivo": "Madagascar", "port louis": "Maurice", "le caire": "Égypte", "dakar": "Sénégal", "cotonou": "Bénin", "lome": "Togo",
    "ouagadougou": "Burkina Faso", "bamako": "Mali", "accra": "Ghana", "niamey": "Niger",
    "conakry": "Guinée", "douala": "Cameroun", "yaounde": "Cameroun", "libreville": "Gabon",
    "brazzaville": "Congo", "kinshasa": "République démocratique du Congo",
    "paris": "France", "lyon": "France", "marseille": "France", "toulouse": "France", "nantes": "France",
    "lille": "France", "bordeaux": "France", "bruxelles": "Belgique", "geneve": "Suisse",
    "lausanne": "Suisse", "zurich": "Suisse", "montreal": "Canada", "quebec": "Canada",
}


def detect_sage_product(*texts: Optional[str]) -> str:
    text = " ".join(t for t in texts if t)
    x3, s100 = bool(_X3.search(text)), bool(_S100.search(text))
    return "both" if x3 and s100 else "x3" if x3 else "sage100" if s100 else "none"


def _has_term(norm_text: str, term: str) -> bool:
    t = _normalize_text(term)
    return bool(t) and f" {t} " in f" {norm_text} "


def extract_terms(profile: dict, *texts: Optional[str]) -> tuple[list[str], list[str]]:
    """(compétences du profil trouvées, technologies trouvées)."""
    norm = _normalize_text(" ".join(t for t in texts if t))
    sage = detect_sage_product(*texts)
    skills = []
    for sk in profile.get("skills", []):
        n = sk["name"]
        if n == "Sage X3" and sage in ("x3", "both"):
            skills.append(n)
        elif n == "Sage 100" and sage in ("sage100", "both"):
            skills.append(n)
        elif _has_term(norm, n):
            skills.append(n)
    techs = [t for t in TECH_TERMS if _has_term(norm, t)]
    return skills, techs


def resolve_location(country: Optional[str], city: Optional[str], title: Optional[str]):
    """Renvoie (pays canonique ou None, zone ou None). Le pays déclaré prime sur la déduction."""
    if country:
        hit = _ALIAS.get(_normalize_text(country))
        if hit:
            return hit
    blob = f" {_normalize_text(' '.join(x for x in [city, title] if x))} "
    for city_name, ctry in _CITIES.items():
        if f" {city_name} " in blob:
            return ctry, _ALIAS[_normalize_text(ctry)][1]
    return (country, None) if country else (None, None)


_CC = {"ci": "Côte d'Ivoire", "sn": "Sénégal", "bj": "Bénin", "tg": "Togo", "bf": "Burkina Faso", "ml": "Mali",
       "gh": "Ghana", "ne": "Niger", "gn": "Guinée", "cm": "Cameroun", "ga": "Gabon", "cg": "Congo",
       "cd": "République démocratique du Congo", "ma": "Maroc", "tn": "Tunisie", "dz": "Algérie", "ng": "Nigeria",
       "ke": "Kenya", "za": "Afrique du Sud", "rw": "Rwanda", "mg": "Madagascar"}


def country_from_url(url: str) -> Optional[str]:
    """Pays africain déduit de l'adresse : emploi.ci, ci.indeed.com, goafricaonline.com/ci/emploi…"""
    from urllib.parse import urlsplit
    u = urlsplit(url or "")
    host = u.netloc.lower().split(":")[0]
    labels = host.split(".")
    if len(labels) >= 2 and labels[-1] in _CC:
        return _CC[labels[-1]]
    if len(labels) >= 3 and labels[0] in _CC:
        return _CC[labels[0]]
    first = u.path.strip("/").split("/")[0].lower()
    if first in _CC and len(labels) >= 2:
        return _CC[first]
    return None
