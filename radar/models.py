"""Structures de données communes à tous les connecteurs."""
from __future__ import annotations

from dataclasses import dataclass, field
from typing import Optional

CATEGORIES = ("freelance", "cdi", "cdd", "other")
WORK_MODES = ("remote", "onsite", "hybrid", "unknown")


@dataclass
class RawListing:
    """Annonce brute renvoyée par un connecteur, avant analyse."""

    title: str
    source_url: str
    company: Optional[str] = None
    description: Optional[str] = None
    category: str = "other"            # freelance | cdi | cdd | other
    contract_type: Optional[str] = None
    country: Optional[str] = None
    city: Optional[str] = None
    work_mode: str = "unknown"         # remote | onsite | hybrid | unknown
    salary_text: Optional[str] = None
    tjm_min: Optional[float] = None
    tjm_max: Optional[float] = None
    currency: Optional[str] = None
    published_at: Optional[str] = None  # ISO 8601
    deadline_at: Optional[str] = None   # ISO 8601
    external_id: Optional[str] = None
    skills: list[str] = field(default_factory=list)
    technologies: list[str] = field(default_factory=list)

    def __post_init__(self) -> None:
        if not self.title or not self.title.strip():
            raise ValueError("Une annonce doit avoir un titre.")
        if not self.source_url or not self.source_url.strip():
            raise ValueError("Une annonce doit avoir un lien source.")
        if self.category not in CATEGORIES:
            raise ValueError(f"Catégorie invalide : {self.category!r}")
        if self.work_mode not in WORK_MODES:
            raise ValueError(f"Mode de travail invalide : {self.work_mode!r}")
