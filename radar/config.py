"""Chargement et validation de la configuration (YAML) et des secrets (.env)."""
from __future__ import annotations

import os
from pathlib import Path
from zoneinfo import ZoneInfo

import yaml

try:  # .env facultatif : sur GitHub Actions, les secrets sont déjà dans l'environnement
    from dotenv import load_dotenv
except ImportError:  # pragma: no cover
    load_dotenv = None

ROOT = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT / "config"

VALID_KINDS = {"api", "rss", "imap", "websearch", "html"}
VALID_CATEGORIES = {"freelance", "cdi", "cdd", "other"}


class ConfigError(ValueError):
    """Configuration invalide : le message dit précisément quoi corriger."""


def _load_yaml(name: str, config_dir: Path | None = None) -> dict:
    path = (config_dir or CONFIG_DIR) / name
    if not path.exists():
        raise ConfigError(f"Fichier de configuration introuvable : {path}")
    with path.open(encoding="utf-8") as fh:
        data = yaml.safe_load(fh) or {}
    if not isinstance(data, dict):
        raise ConfigError(f"{name} doit contenir un dictionnaire YAML.")
    return data


def load_env() -> None:
    if load_dotenv is not None:
        load_dotenv(ROOT / ".env")


def secret(name: str, required: bool = False) -> str | None:
    value = os.environ.get(name) or None
    if required and not value:
        raise ConfigError(f"Secret manquant : {name} (voir .env.example).")
    return value


def load_settings(config_dir: Path | None = None) -> dict:
    s = _load_yaml("settings.yaml", config_dir)
    sched = s.get("schedule", {})
    try:
        ZoneInfo(sched.get("timezone", "Africa/Abidjan"))
    except Exception as exc:
        raise ConfigError(f"Fuseau horaire invalide : {sched.get('timezone')!r}") from exc
    if int(sched.get("interval_hours", 48)) < 1:
        raise ConfigError("schedule.interval_hours doit être >= 1.")
    hhmm = str(sched.get("send_time", "08:00"))
    try:
        hh, mm = hhmm.split(":")
        assert 0 <= int(hh) < 24 and 0 <= int(mm) < 60
    except Exception as exc:
        raise ConfigError(f"schedule.send_time invalide : {hhmm!r} (format HH:MM)") from exc
    prio = s.get("category_priority", [])
    if set(prio) != VALID_CATEGORIES:
        raise ConfigError(f"category_priority doit contenir exactement : {sorted(VALID_CATEGORIES)}")
    return s


def validate_profile(p: dict) -> dict:
    for key in ("identity", "skills", "keywords"):
        if key not in p:
            raise ConfigError(f"profile.yaml : section manquante « {key} ».")
    for sk in p["skills"]:
        try:
            ok = bool(sk.get("name")) and 1 <= int(sk.get("weight", 0)) <= 10
        except (TypeError, ValueError):
            ok = False
        if not ok:
            raise ConfigError(f"Compétence invalide (nom requis, poids 1-10) : {sk}")
        sk["weight"] = int(sk["weight"])
    for kw in p["keywords"]:
        if not kw.get("phrase"):
            raise ConfigError(f"Mot-clé sans phrase : {kw}")
        if kw.get("category") not in VALID_CATEGORIES:
            raise ConfigError(f"Catégorie de mot-clé invalide : {kw}")
        kw["priority"] = int(kw.get("priority", 5))
    p.setdefault("experiences", [])
    p.setdefault("certifications", [])
    return p


def load_profile(config_dir: Path | None = None) -> dict:
    return validate_profile(_load_yaml("profile.yaml", config_dir))


def save_profile(profile: dict, config_dir: Path | None = None) -> None:
    """Valide puis enregistre le profil (une copie .bak de l'ancienne version est conservée)."""
    profile = validate_profile(profile)
    path = (config_dir or CONFIG_DIR) / "profile.yaml"
    if path.exists():
        path.with_suffix(".yaml.bak").write_bytes(path.read_bytes())
    tmp = path.with_suffix(".yaml.tmp")
    with tmp.open("w", encoding="utf-8") as fh:
        yaml.safe_dump(profile, fh, allow_unicode=True, sort_keys=False, width=100)
    tmp.replace(path)


def load_sources(config_dir: Path | None = None) -> list[dict]:
    data = _load_yaml("sources.yaml", config_dir)
    sources = data.get("sources", [])
    names = set()
    for src in sources:
        name = src.get("name")
        if not name:
            raise ConfigError(f"Source sans nom : {src}")
        if name in names:
            raise ConfigError(f"Source en double : {name}")
        names.add(name)
        if src.get("kind") not in VALID_KINDS:
            raise ConfigError(f"Source {name} : kind invalide ({src.get('kind')!r}).")
        if src.get("zone") not in (1, 2, 3, 4):
            raise ConfigError(f"Source {name} : zone doit valoir 1, 2, 3 ou 4.")
    return sources


def db_path(settings: dict) -> Path:
    p = Path(settings.get("database", {}).get("path", "data/radar.db"))
    return p if p.is_absolute() else ROOT / p
