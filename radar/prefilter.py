"""Pré-filtre déterministe (gratuit) : score provisoire 0-100 avant l'analyse IA."""
from __future__ import annotations

import json
from datetime import date

from radar.normalize import detect_sage_product
from radar.utils import _normalize_text, parse_date

CATEGORY_POINTS = {"freelance": 10, "cdi": 7, "cdd": 5, "other": 0}
# Points de localisation (modifiables dans settings.yaml : scoring.location_points)
LOCATION_DEFAULTS = {"zone1": 25, "zone2": 18, "zone3": 14, "remote": 12, "hybrid": 2, "unknown": 3, "onsite": -12}


def band(score: int, bands: dict) -> str:
    if score >= bands.get("very_strong", 90):
        return "très forte"
    if score >= bands.get("strong", 75):
        return "forte"
    if score >= bands.get("medium", 60):
        return "moyenne"
    return "faible"


def score_row(row, profile: dict, settings: dict, today: date | None = None) -> tuple[int, dict]:
    today = today or date.today()
    title = _normalize_text(row["title"])
    body = _normalize_text(row["description"] or "")
    skills = json.loads(row["skills_json"] or "[]")
    weights = {s["name"]: int(s["weight"]) for s in profile["skills"]}
    br: dict = {"stage": "prefilter"}

    # compétences : un terme présent dans le titre compte 1,5 fois
    raw = 0.0
    for name in skills:
        w = weights.get(name, 0)
        norm_name = _normalize_text(name)
        in_title = f" {norm_name} " in f" {title} "
        raw += w * (1.5 if in_title else 1.0)
    br["skills"] = min(50, round(50 * raw / 20))

    sage = row["sage_product"] or detect_sage_product(row["title"], row["description"])
    br["sage"] = 15 if sage in ("x3", "sage100", "both") else 0
    br["category"] = CATEGORY_POINTS.get(row["category"], 0)

    zone, mode = row["zone"], row["work_mode"]
    pts = {**LOCATION_DEFAULTS, **(settings.get("scoring", {}).get("location_points") or {})}
    if zone == 1:
        loc = pts["zone1"]
    elif zone == 2:
        loc = pts["zone2"]
    elif zone == 3:
        loc = pts["zone3"]
    elif zone == 4:
        loc = pts.get(mode, 0)
    else:
        loc = 3 if mode == "remote" else 0
    br["location"] = loc

    fresh = 0
    pub = parse_date(row["published_at"])
    if pub:
        age = (today - pub).days
        fresh = 5 if age <= 14 else -10 if age > 90 else 0
    br["freshness"] = fresh

    total = br["skills"] + br["sage"] + br["category"] + br["location"] + br["freshness"]
    if row["availability"] == "expired":
        total, br["note"] = 0, "annonce expirée"
    score = max(0, min(100, total))
    br["total"] = score
    br["band"] = band(score, settings.get("scoring", {}).get("bands", {}))
    return score, br
