"""Commandes : python -m radar <commande>"""
from __future__ import annotations

import argparse
import json
import sys

from radar import __version__, config, db


def cmd_check_config(_: argparse.Namespace) -> int:
    config.load_env()
    try:
        settings = config.load_settings()
        profile = config.load_profile()
        sources = config.load_sources()
    except config.ConfigError as exc:
        print(f"ERREUR de configuration : {exc}", file=sys.stderr)
        return 1
    active = [s["name"] for s in sources if s.get("enabled")]
    print("Configuration valide.")
    print(f"  Fuseau          : {settings['schedule']['timezone']}")
    print(f"  Fréquence       : toutes les {settings['schedule']['interval_hours']} h")
    print(f"  Compétences     : {len(profile['skills'])}")
    print(f"  Mots-clés       : {len(profile['keywords'])}")
    print(f"  Sources         : {len(sources)} ({len(active)} activées)")
    for name in ("GEMINI_API_KEY", "TELEGRAM_BOT_TOKEN", "TELEGRAM_CHAT_ID"):
        print(f"  Secret {name:<18}: {'présent' if config.secret(name) else 'absent'}")
    return 0


def cmd_init_db(_: argparse.Namespace) -> int:
    config.load_env()
    settings = config.load_settings()
    sources = config.load_sources()
    path = config.db_path(settings)
    conn = db.connect(path)
    db.init_db(conn)
    db.sync_sources(conn, sources)
    print(f"Base initialisée : {path}")
    print(f"Sources synchronisées : {len(sources)}")
    conn.close()
    return 0


def cmd_stats(_: argparse.Namespace) -> int:
    settings = config.load_settings()
    conn = db.connect(config.db_path(settings))
    print(json.dumps(db.counts(conn), indent=2, ensure_ascii=False))
    conn.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="radar", description="Sage Opportunity Radar")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check-config", help="Valider les fichiers de configuration").set_defaults(func=cmd_check_config)
    sub.add_parser("init-db", help="Créer la base SQLite et synchroniser les sources").set_defaults(func=cmd_init_db)
    sub.add_parser("stats", help="Afficher les compteurs de la base").set_defaults(func=cmd_stats)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
