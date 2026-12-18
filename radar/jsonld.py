"""Extraction du balisage schema.org JobPosting (JSON-LD) d'une page d'offre."""
from __future__ import annotations

import html as htmllib
import json
import re
from typing import Optional

_LD_RE = re.compile(
    r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', re.S | re.I)


def _nodes(obj):
    if isinstance(obj, list):
        for o in obj:
            yield from _nodes(o)
    elif isinstance(obj, dict):
        yield obj
        if "@graph" in obj:
            yield from _nodes(obj["@graph"])


def _is_job(node: dict) -> bool:
    t = node.get("@type")
    return t == "JobPosting" or (isinstance(t, list) and "JobPosting" in t)


def _strip_html(text: str) -> str:
    text = re.sub(r"<[^>]+>", " ", text or "")
    return re.sub(r"\s+", " ", htmllib.unescape(text)).strip()


def _salary(node: dict) -> Optional[str]:
    sal = node.get("baseSalary")
    if not isinstance(sal, dict):
        return None
    cur = sal.get("currency")
    val = sal.get("value")
    if isinstance(val, dict):
        lo, hi, unit = val.get("minValue"), val.get("maxValue"), val.get("unitText")
        v = f"{lo}-{hi}" if lo is not None and hi is not None else str(lo or hi or val.get("value") or "")
        return " ".join(x for x in [v, cur, f"/{unit}" if unit else ""] if x) or None
    return " ".join(x for x in [str(val) if val else "", cur] if x) or None


def parse_jobposting(html: str) -> Optional[dict]:
    for raw in _LD_RE.findall(html or ""):
        try:
            data = json.loads(raw.strip())
        except (json.JSONDecodeError, ValueError):
            continue
        for node in _nodes(data):
            if not _is_job(node):
                continue
            org = node.get("hiringOrganization")
            loc = node.get("jobLocation")
            if isinstance(loc, list) and loc:
                loc = loc[0]
            addr = loc.get("address", {}) if isinstance(loc, dict) else {}
            emp = node.get("employmentType")
            emp_list = emp if isinstance(emp, list) else ([emp] if emp else [])
            category = None
            if "CONTRACTOR" in emp_list:
                category = "freelance"
            elif "TEMPORARY" in emp_list:
                category = "cdd"
            return {
                "title": node.get("title"),
                "company": org.get("name") if isinstance(org, dict) else None,
                "description": _strip_html(node.get("description", "")) or None,
                "published_at": node.get("datePosted"),
                "deadline_at": node.get("validThrough"),
                "country": addr.get("addressCountry") if isinstance(addr, dict) else None,
                "city": addr.get("addressLocality") if isinstance(addr, dict) else None,
                "contract_type": ", ".join(emp_list) or None,
                "category": category,
                "salary_text": _salary(node),
                "work_mode": "remote" if node.get("jobLocationType") == "TELECOMMUTE" else None,
            }
    return None
