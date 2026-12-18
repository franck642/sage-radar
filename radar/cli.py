"""Commandes : python -m radar <commande>"""
from __future__ import annotations

import argparse
import json
import logging
import sys

from radar import __version__, analysis, collector, config, db, pipeline
from radar import ai as ai_mod
from radar.http import make_session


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


def cmd_collect(args: argparse.Namespace) -> int:
    config.load_env()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    settings = config.load_settings()
    profile = config.load_profile()
    sources = config.load_sources()
    conn = db.connect(config.db_path(settings))
    db.init_db(conn)
    db.sync_sources(conn, sources)
    try:
        result = collector.run_collection(conn, settings, profile, sources, only=args.source)
    except Exception as exc:
        print(f"ERREUR : {exc}", file=sys.stderr)
        return 1
    finally:
        pass
    print(f"\nCycle #{result['run_id']} : {result['status']}")
    print(f"  Annonces trouvées : {result['found']} (nouvelles {result['new']}, "
          f"déjà vues {result['seen']}, doublons {result['duplicate']})")
    for name, st in result["sources"].items():
        line = f"  - {name}: {st['status']} ({st['found']} trouvées, {st['new']} nouvelles)"
        if st["error"]:
            line += f" -> {st['error']}"
        print(line)
    if result["error"]:
        print(f"  Remarque : {result['error']}")
    conn.close()
    return 0 if result["status"] in ("success", "partial") else 2


def _open(config_only: bool = False):
    config.load_env()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(message)s")
    settings = config.load_settings()
    profile = config.load_profile()
    conn = db.connect(config.db_path(settings))
    db.init_db(conn)
    return settings, profile, conn


def cmd_process(_: argparse.Namespace) -> int:
    settings, profile, conn = _open()
    res = pipeline.run_pipeline(conn, settings, profile)
    v = res["verification"]
    print(f"Normalisées : {res['normalized']} | Pré-scorées : {res['scored']}")
    print(f"Vérifiées : {v['checked']} (actives {v['active']}, expirées {v['expired']}, "
          f"injoignables {v['unreachable']}, non vérifiables {v['unverified']})")
    conn.close()
    return 0


def cmd_list(args: argparse.Namespace) -> int:
    settings, _, conn = _open()
    rows = pipeline.ranked(conn, settings, limit=args.limit, min_score=args.min_score,
                           include_expired=args.all)
    if not rows:
        print("Aucune annonce. Lancez d'abord : python -m radar collect puis python -m radar process")
        return 0
    labels = {"active": "ACTIVE", "unverified": "non vérifiée", "unreachable": "injoignable",
              "expired": "EXPIRÉE"}
    for r in rows:
        score = r["relevance_score"] if r["relevance_score"] is not None else "-"
        where = ", ".join(x for x in [r["city"], r["country"]] if x) or "lieu inconnu"
        print(f"#{r['id']:<3}[{r['category'].upper():9}] {score:>3}/100 | {labels[r['availability']]:12} | "
              f"{r['work_mode']:7} | {r['title'][:70]}")
        print(f"      {where} | Sage: {r['sage_product']}" + (" | analysée par IA" if r["analyzed_at"] else ""))
        if r["ai_summary"]:
            print(f"      IA : {r['ai_summary'][:200]}")
    conn.close()
    return 0


def cmd_analyze(args: argparse.Namespace) -> int:
    settings, profile, conn = _open()
    pipeline.normalize_new(conn, profile)
    pipeline.score_pending(conn, profile, settings)
    cfg = settings.get("ai", {})
    models = [cfg.get("model", "gemini-4-hydrogen")] + list(cfg.get("fallback_models", []))
    try:
        client = ai_mod.GeminiClient(make_session(), config.secret("GEMINI_API_KEY"), models,
                                     temperature=float(cfg.get("temperature", 0.2)))
    except ai_mod.AIFatalError as exc:
        print(f"ERREUR : {exc}", file=sys.stderr)
        return 1
    res = analysis.analyze_pending(conn, settings, profile, client, limit=args.limit)
    print(f"Sélectionnées : {res['selected']} | Analysées : {res['analyzed']} | Échecs : {res['failed']}")
    if client.last_model:
        print(f"Modèle utilisé : {client.last_model}")
    for e in res["errors"][:5]:
        print(f"  - {e}")
    if res["stopped"]:
        print(f"Arrêt anticipé : {res['stopped']}")
    conn.close()
    return 0 if not (res["stopped"] and res["analyzed"] == 0 and res["selected"]) else 2


def cmd_show(args: argparse.Namespace) -> int:
    settings, _, conn = _open()
    r = conn.execute("SELECT * FROM opportunity WHERE id=?", (args.id,)).fetchone()
    if not r:
        print(f"Aucune annonce #{args.id}.")
        return 1
    hl = json.loads(r["ai_highlights_json"] or "{}")
    br = json.loads(r["score_breakdown_json"] or "{}")
    rows = [("Titre", r["title"]), ("Entreprise", r["company"]), ("Type", r["category"]),
            ("Contrat", r["contract_type"]), ("Lieu", ", ".join(x for x in [r["city"], r["country"]] if x)),
            ("Mode de travail", r["work_mode"]), ("Produit Sage", r["sage_product"]),
            ("Rémunération", r["salary_text"] or hl.get("compensation")),
            ("Publiée le", r["published_at"]), ("Date limite", r["deadline_at"]),
            ("Disponibilité", r["availability"] + (f" (vérifiée le {r['last_verified_at'][:10]})" if r["last_verified_at"] else " (jamais vérifiée)")),
            ("Score", f"{r['relevance_score']}/100 {br.get('band', '')}".strip()),
            ("Accessible depuis la CI", hl.get("accessible_from_ci")),
            ("Niveau demandé", hl.get("experience_level")),
            ("Compétences demandées", ", ".join(hl.get("skills_required", [])) or None),
            ("Lien", r["source_url"])]
    for k, v in rows:
        if v:
            print(f"{k:24}: {v}")
    if r["ai_summary"]:
        print(f"\nRésumé IA ({r['ai_model']}) :\n  {r['ai_summary']}")
        for title, key in (("À mettre en avant", "highlights"), ("Informations absentes", "missing_info")):
            if hl.get(key):
                print(f"\n{title} :")
                for item in hl[key]:
                    print(f"  - {item}")
    if br.get("reasons"):
        print("\nJustification du score :")
        for item in br["reasons"]:
            print(f"  - {item}")
    elif not r["ai_summary"]:
        print("\n(Pas encore analysée par l'IA : python -m radar analyze)")
    conn.close()
    return 0


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(prog="radar", description="Sage Opportunity Radar")
    parser.add_argument("--version", action="version", version=__version__)
    sub = parser.add_subparsers(dest="command", required=True)
    sub.add_parser("check-config", help="Valider les fichiers de configuration").set_defaults(func=cmd_check_config)
    sub.add_parser("init-db", help="Créer la base SQLite et synchroniser les sources").set_defaults(func=cmd_init_db)
    sub.add_parser("stats", help="Afficher les compteurs de la base").set_defaults(func=cmd_stats)
    pc = sub.add_parser("collect", help="Lancer une collecte maintenant")
    pc.add_argument("--source", help="Ne lancer que cette source (même si elle est désactivée)")
    pc.set_defaults(func=cmd_collect)
    sub.add_parser("process", help="Normaliser, vérifier les liens/dates et pré-scorer").set_defaults(func=cmd_process)
    pa = sub.add_parser("analyze", help="Analyse IA (résumé + score) des meilleures annonces non analysées")
    pa.add_argument("--limit", type=int, default=None, help="Nombre maximum d'annonces à analyser")
    pa.set_defaults(func=cmd_analyze)
    ps = sub.add_parser("show", help="Fiche détaillée d'une annonce")
    ps.add_argument("id", type=int)
    ps.set_defaults(func=cmd_show)
    pl = sub.add_parser("list", help="Afficher les annonces classées (freelance > CDI > CDD > autres)")
    pl.add_argument("--limit", type=int, default=30)
    pl.add_argument("--min-score", type=int, default=0)
    pl.add_argument("--all", action="store_true", help="Inclure les annonces expirées")
    pl.set_defaults(func=cmd_list)
    args = parser.parse_args(argv)
    return args.func(args)


if __name__ == "__main__":
    raise SystemExit(main())
