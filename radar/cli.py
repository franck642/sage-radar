"""Commandes : python -m radar <commande>"""
from __future__ import annotations

import argparse
import json
import logging
import sys

from radar import __version__, analysis, collector, config, cycle, db, notify, pipeline
from radar import ai as ai_mod
from radar.http import make_session
import radar.notify.channels  # noqa: F401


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


def _ai_client(settings):
    cfg = settings.get("ai", {})
    key = config.secret("GEMINI_API_KEY")
    if not key:
        return None
    models = [cfg.get("model", "gemini-4-hydrogen")] + list(cfg.get("fallback_models", []))
    return ai_mod.GeminiClient(make_session(), key, models, temperature=float(cfg.get("temperature", 0.2)))


def cmd_run_cycle(args: argparse.Namespace) -> int:
    settings, profile, conn = _open()
    sources = config.load_sources()
    db.sync_sources(conn, sources)
    if not args.force:
        due, reason = cycle.is_due(conn, settings)
        if not due:
            print(f"Pas de cycle maintenant : {reason}.")
            extra = cycle.run_pending_ai(conn, settings, profile, _ai_client(settings))
            if extra:
                print(f"Rattrapage IA : {extra['analyzed']} analysée(s), {extra['failed']} échec(s)"
                      + (f" | {extra['stopped']}" if extra["stopped"] else ""))
            late = notify.retry_pending(conn, settings)
            if late:
                _print_notify(late)
            conn.close()
            return 0
    trigger = "manual" if args.force else "scheduled"
    results = {}
    res = cycle.run_cycle(conn, settings, profile, sources, trigger=trigger, ai_client=_ai_client(settings),
                          notifier=lambda summ: results.update(notify.send_report(conn, settings, summ)))
    print(f"\nCycle #{res.get('run_id', '-')} : {res['status']} (tentative {res.get('attempt', 1)})")
    if res["status"] == "skipped":
        print(f"  {res['error']}")
        return 0
    print(f"  Annonces : {res.get('found', 0)} trouvées, {res.get('new', 0)} nouvelles")
    ai_s = res.get("ai", {})
    print(f"  IA : {ai_s.get('analyzed', 0)} analysées" + (f" ({ai_s['skipped']})" if ai_s.get("skipped") else "")
          + (f" | {ai_s['stopped']}" if ai_s.get("stopped") else ""))
    if res.get("error"):
        print(f"  Remarque : {res['error']}")
    _print_notify(results)
    conn.close()
    return 0 if res["status"] in ("success", "partial") else 2


def cmd_health(_: argparse.Namespace) -> int:
    settings, _, conn = _open()
    h = cycle.health(conn, settings)
    print(f"[{h['state'].upper()}] {h['message']}")
    conn.close()
    return 0 if h["state"] == "ok" else 1


def cmd_schedule_info(_: argparse.Namespace) -> int:
    settings = config.load_settings()
    s = settings["schedule"]
    print(f"Fuseau : {s['timezone']} | heure : {s['send_time']} | intervalle : {s['interval_hours']} h")
    print(f"Ligne cron (UTC) pour .github/workflows/radar.yml : \"{cycle.cron_for(settings)}\"")
    return 0


def cmd_ai_models(_: argparse.Namespace) -> int:
    settings = config.load_settings()
    config.load_env()
    key = config.secret("GEMINI_API_KEY")
    if not key:
        print("GEMINI_API_KEY absente de .env", file=sys.stderr)
        return 1
    r = make_session().get("https://generativelanguage.googleapis.com/v1beta/models",
                           params={"pageSize": 200}, headers={"x-goog-api-key": key}, timeout=30)
    if r.status_code != 200:
        print(f"ERREUR HTTP {r.status_code} : la clé est refusée ou le service est indisponible.")
        return 1
    names = sorted(m["name"].split("/", 1)[1] for m in r.json().get("models", [])
                   if "generateContent" in m.get("supportedGenerationMethods", []))
    wanted = [settings.get("ai", {}).get("model")] + list(settings.get("ai", {}).get("fallback_models", []))
    print(f"{len(names)} modèles disponibles pour votre clé :")
    for n in names:
        print(f"  {'*' if n in wanted else ' '} {n}")
    for w in wanted:
        if w and w not in names:
            print(f"ATTENTION : « {w} » (settings.yaml) n'est pas proposé pour votre clé.")
    return 0


def _print_notify(results: dict) -> None:
    if not results:
        return
    if "skipped" in results:
        print(f"  Notifications : {results['skipped']}")
        return
    print("  Notifications :")
    for k, v in results.items():
        if k != "opportunities":
            print(f"    - {k}: {v}")


def cmd_notify_test(_: argparse.Namespace) -> int:
    config.load_env()
    settings = config.load_settings()
    chans = notify.external_channels(settings)
    if not chans:
        print("Aucun canal utilisable : renseignez TELEGRAM_BOT_TOKEN + TELEGRAM_CHAT_ID et/ou "
              "GMAIL_ADDRESS + GMAIL_APP_PASSWORD dans .env.")
        return 1
    code = 0
    for name, ch in chans.items():
        try:
            if name == "telegram":
                ch.send(["📡 <b>Sage Radar</b> : test de notification réussi."])
            else:
                ch.send("Sage Radar : test de notification", "Sage Radar : test de notification réussi.",
                        "<p>Sage Radar : test de notification réussi.</p>")
            print(f"  {name}: envoyé")
        except notify.channels.NotifyError as exc:
            print(f"  {name}: ÉCHEC : {exc}")
            code = 2
    return code


def cmd_report(_: argparse.Namespace) -> int:
    """Aperçu du rapport qui serait envoyé (rien n'est envoyé ni marqué comme notifié)."""
    from radar.notify import report as R
    from radar.notify.channels import strip_tags
    settings, _, conn = _open()
    row = db.latest_run(conn)
    summary = notify.summary_from_run(row) if row else {"status": "success"}
    rep = R.build_report(conn, settings, summary)
    print("\n\n".join(strip_tags(c) for c in R.format_telegram(rep)))
    conn.close()
    return 0


def cmd_dashboard(args: argparse.Namespace) -> int:
    import webbrowser
    from radar.dashboard import api as dapi, server as dsrv, store as dstore
    config.load_env()
    settings = config.load_settings()
    path = config.db_path(settings)
    if not path.exists():
        print("Aucune base trouvée : faites « git pull » ou lancez « python -m radar run-cycle --force » d'abord.")
    api = dapi.Api(path, dstore.open_store(path.parent / "tracking.db"), settings)
    try:
        srv = dsrv.make_server(api, port=args.port)
    except OSError as exc:
        print(f"Impossible d'ouvrir le port {args.port} ({exc}). Essayez : python -m radar dashboard --port 8600",
              file=sys.stderr)
        return 1
    url = f"http://localhost:{args.port}/"
    print(f"Tableau de bord : {url}  (Ctrl+C pour arrêter)")
    print("Lecture seule sur la base du radar ; vos statuts et notes sont dans data/tracking.db.")
    if not args.no_browser:
        webbrowser.open(url)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        print("\nArrêt.")
    return 0


def cmd_discover_feeds(args: argparse.Namespace) -> int:
    from radar import feeds
    from radar.http import RobotsCache
    config.load_env()
    settings = config.load_settings()
    profile = config.load_profile()
    ua = settings.get("verification", {}).get("user_agent", "SageOpportunityRadar/0.1")
    session = make_session(ua)
    robots = RobotsCache(session, ua)
    url = args.url if args.url.startswith("http") else "https://" + args.url
    print(f"Recherche de flux sur {url} (robots.txt respecté)…")
    results = feeds.discover(session, robots, url, profile)
    good = [r for r in results if r["ok"]]
    for r in results:
        mark = "OK " if r["ok"] else "-- "
        extra = f" : {r['items']} annonces, {r['relevant']} proches de votre profil" if r["ok"] else f" : {r['note']}"
        print(f"  {mark}{r['url']}{extra}")
    if results and all(r["note"] == "HTTP 403" for r in results):
        print("\nCe site REFUSE les accès automatiques (HTTP 403 partout, page d'accueil comprise).")
        print("Le radar ne contourne jamais une telle protection. Alternatives légales : une alerte e-mail du site (lue par")
        print("le Gmail dédié) ou la recherche web (source « serper »).")
        return 1
    if not good:
        print("\nAucun flux trouvé. Sur le site, cherchez l'icône RSS, faites un clic droit > « Copier l'adresse du lien »,")
        print("puis relancez : python -m radar discover-feeds <adresse copiée>")
        return 1
    best = max(good, key=lambda r: r["items"])
    print("\nÀ coller dans config/sources.yaml, sous « rss_feeds » > « config » > « feeds » "
          "(remplacez « feeds: [] » et passez « enabled: true ») :\n")
    print("    feeds:")
    print(feeds.yaml_snippet(best["url"], args.country))
    return 0


def cmd_enable_source(args: argparse.Namespace) -> int:
    from radar import sources_edit
    try:
        res = sources_edit.set_enabled(config.CONFIG_DIR / "sources.yaml", args.name, not args.off)
    except sources_edit.SourceEditError as exc:
        print(f"ERREUR : {exc}", file=sys.stderr)
        return 1
    print(f"Source « {args.name} » {res}. (copie de sécurité : config/sources.yaml.bak)")
    config.load_sources()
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
    pr = sub.add_parser("run-cycle", help="Cycle complet (collecte, traitement, IA), seulement s'il est dû")
    pr.add_argument("--force", action="store_true", help="Lancer même si le dernier cycle est récent")
    pr.set_defaults(func=cmd_run_cycle)
    sub.add_parser("health", help="État du planificateur (code de sortie 1 si anormal)").set_defaults(func=cmd_health)
    sub.add_parser("schedule-info", help="Afficher la ligne cron correspondant à l'heure d'envoi").set_defaults(func=cmd_schedule_info)
    sub.add_parser("ai-models", help="Lister les modèles Gemini disponibles pour votre clé").set_defaults(func=cmd_ai_models)
    sub.add_parser("notify-test", help="Envoyer un message de test sur Telegram / e-mail").set_defaults(func=cmd_notify_test)
    sub.add_parser("report", help="Aperçu du rapport (sans rien envoyer)").set_defaults(func=cmd_report)
    pd = sub.add_parser("dashboard", help="Ouvrir le tableau de bord (serveur local)")
    pd.add_argument("--port", type=int, default=8501)
    pd.add_argument("--no-browser", action="store_true")
    pd.set_defaults(func=cmd_dashboard)
    pf = sub.add_parser("discover-feeds", help="Chercher et tester les flux RSS d'un site d'emploi")
    pf.add_argument("url", help="Adresse du site, ou directement du flux")
    pf.add_argument("--country", default="Côte d'Ivoire")
    pf.set_defaults(func=cmd_discover_feeds)
    pe = sub.add_parser("enable-source", help="Activer une source (ex. serper) dans config/sources.yaml")
    pe.add_argument("name")
    pe.add_argument("--off", action="store_true", help="Désactiver au lieu d'activer")
    pe.set_defaults(func=cmd_enable_source)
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
