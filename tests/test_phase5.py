from datetime import datetime, timedelta, timezone

import pytest

from radar import ai as ai_mod
from radar import config, cycle, db
from radar.connectors import REGISTRY, ConnectorError
from radar.models import RawListing

NOW = datetime(2026, 12, 20, 8, 0, tzinfo=timezone.utc)


@pytest.fixture
def env(tmp_path):
    settings, profile = config.load_settings(), config.load_profile()
    conn = db.connect(tmp_path / "t.db"); db.init_db(conn)
    return settings, profile, conn


def add_run(conn, hours_ago, status="success"):
    started = (NOW - timedelta(hours=hours_ago)).isoformat()
    conn.execute("INSERT INTO search_run(trigger, started_at, finished_at, status) VALUES('scheduled',?,?,?)",
                 (started, started, status))
    conn.commit()


# ---------- échéance ----------
def test_is_due(env):
    settings, _, conn = env
    assert cycle.is_due(conn, settings, NOW)[0] is True                   # jamais exécuté
    add_run(conn, 47.5)
    assert cycle.is_due(conn, settings, NOW)[0] is True                   # dans la tolérance de 90 min
    conn.execute("DELETE FROM search_run"); add_run(conn, 24)
    due, reason = cycle.is_due(conn, settings, NOW)
    assert due is False and "24.0 h" in reason
    conn.execute("DELETE FROM search_run"); add_run(conn, 60, "failed")
    assert cycle.is_due(conn, settings, NOW)[0] is True                   # un échec ne compte pas


def test_cron_line_matches_abidjan_utc(env):
    assert cycle.cron_for(env[0]) == "0 8 * * *"


# ---------- cycle ----------
class Good:
    last_stats = {}
    def __init__(self, *a, **k): pass
    def fetch(self):
        return [RawListing(title="Mission Sage X3", source_url="https://a.com/1", category="freelance")]


class Flaky:
    calls = 0
    last_stats = {}
    def __init__(self, *a, **k): pass
    def fetch(self):
        Flaky.calls += 1
        if Flaky.calls < 3:
            raise ConnectorError("site en panne")
        return [RawListing(title="Mission Sage X3", source_url="https://a.com/2", category="freelance")]


class Down:
    last_stats = {}
    def __init__(self, *a, **k): pass
    def fetch(self): raise ConnectorError("toujours en panne")


class NoNet:
    """Session factice : tout lien est « non vérifiable », aucun appel réseau réel."""
    headers = {"User-Agent": "t"}
    def get(self, *a, **k): raise RuntimeError("pas de réseau")


def src(name, enabled=True):
    return {"name": name, "kind": "api", "zone": 4, "enabled": enabled}


def test_cycle_success_without_ai_key(env, monkeypatch):
    settings, profile, conn = env
    monkeypatch.setitem(REGISTRY, "good", Good)
    sources = [src("good")]
    db.sync_sources(conn, sources)
    res = cycle.run_cycle(conn, settings, profile, sources, session=NoNet(), sleep=lambda s: None)
    assert res["status"] == "success" and res["new"] == 1
    assert res["ai"] == {"skipped": "GEMINI_API_KEY absente"}
    row = db.latest_run(conn)
    assert row["status"] == "success" and row["finished_at"]
    assert conn.execute("SELECT relevance_score FROM opportunity").fetchone()[0] is not None  # pré-scoré


def test_cycle_retries_then_succeeds(env, monkeypatch):
    settings, profile, conn = env
    Flaky.calls = 0
    monkeypatch.setitem(REGISTRY, "flaky", Flaky)
    sources = [src("flaky")]
    db.sync_sources(conn, sources)
    sleeps = []
    res = cycle.run_cycle(conn, settings, profile, sources, session=NoNet(), sleep=sleeps.append)
    assert res["status"] == "success" and res["attempt"] == 3
    triggers = [r["trigger"] for r in conn.execute("SELECT trigger FROM search_run ORDER BY id")]
    assert triggers == ["scheduled", "retry", "retry"]
    assert 1800 in sleeps                                             # attente de 30 min entre tentatives


def test_cycle_gives_up_after_max_retries(env, monkeypatch):
    settings, profile, conn = env
    monkeypatch.setitem(REGISTRY, "down", Down)
    sources = [src("down")]
    db.sync_sources(conn, sources)
    res = cycle.run_cycle(conn, settings, profile, sources, session=NoNet(), sleep=lambda s: None)
    assert res["status"] == "failed"
    assert conn.execute("SELECT COUNT(*) FROM search_run").fetchone()[0] == 3
    assert cycle.health(conn, settings, NOW)["state"] == "failing"


def test_no_active_source_is_not_retried(env):
    settings, profile, conn = env
    sources = [src("x", enabled=False)]
    db.sync_sources(conn, sources)
    res = cycle.run_cycle(conn, settings, profile, sources, session=NoNet(), sleep=lambda s: None)
    assert res["status"] == "failed" and conn.execute("SELECT COUNT(*) FROM search_run").fetchone()[0] == 1


def test_overlapping_cycle_is_skipped_and_stale_is_closed(env, monkeypatch):
    settings, profile, conn = env
    monkeypatch.setitem(REGISTRY, "good", Good)
    sources = [src("good")]
    db.sync_sources(conn, sources)
    db.start_run(conn, "scheduled")                                   # un cycle vient de démarrer
    assert cycle.run_cycle(conn, settings, profile, sources, session=NoNet())["status"] == "skipped"
    old = (datetime.now(timezone.utc) - timedelta(hours=5)).isoformat()
    conn.execute("UPDATE search_run SET started_at=?", (old,)); conn.commit()   # …mais il est resté bloqué
    res = cycle.run_cycle(conn, settings, profile, sources, session=NoNet(), sleep=lambda s: None)
    assert res["status"] == "success"
    assert conn.execute("SELECT error FROM search_run WHERE status='failed'").fetchone()[0].startswith("Cycle interrompu")


def test_ai_fatal_error_makes_cycle_partial_not_failed(env, monkeypatch):
    settings, profile, conn = env
    monkeypatch.setitem(REGISTRY, "good", Good)
    sources = [src("good")]
    db.sync_sources(conn, sources)

    class BadKeyClient:
        last_model = None
        def generate_json(self, *a): raise ai_mod.AIFatalError("clé refusée")

    res = cycle.run_cycle(conn, settings, profile, sources, session=NoNet(), ai_client=BadKeyClient(),
                          sleep=lambda s: None)
    assert res["status"] == "partial" and "clé refusée" in res["error"]


def test_notifier_called_and_its_failure_is_contained(env, monkeypatch):
    settings, profile, conn = env
    monkeypatch.setitem(REGISTRY, "good", Good)
    sources = [src("good")]
    db.sync_sources(conn, sources)
    got = []
    res = cycle.run_cycle(conn, settings, profile, sources, session=NoNet(), sleep=lambda s: None,
                          notifier=got.append)
    assert got and got[0]["run_id"] == res["run_id"]

    def boom(_): raise RuntimeError("telegram HS")
    cycle.run_cycle(conn, settings, profile, sources, session=NoNet(), sleep=lambda s: None, notifier=boom)


# ---------- surveillance ----------
def test_health_states(env):
    settings, _, conn = env
    assert cycle.health(conn, settings, NOW)["state"] == "never"
    add_run(conn, 10)
    assert cycle.health(conn, settings, NOW)["state"] == "ok"
    conn.execute("DELETE FROM search_run"); add_run(conn, 60)
    assert cycle.health(conn, settings, NOW)["state"] == "overdue"
    conn.execute("DELETE FROM search_run"); add_run(conn, 20); add_run(conn, 1, "failed")
    assert cycle.health(conn, settings, NOW)["state"] == "last_failed"


def test_cycle_partial_when_ai_unavailable_and_catch_up_later(env, monkeypatch):
    settings, profile, conn = env
    monkeypatch.setitem(REGISTRY, "good", Good)
    sources = [src("good")]
    db.sync_sources(conn, sources)

    class Down503:
        last_model = None
        def generate_json(self, *a): raise ai_mod.AIFatalError("aucun modèle disponible : 503")

    res = cycle.run_cycle(conn, settings, profile, sources, session=NoNet(), ai_client=Down503(),
                          sleep=lambda s: None)
    assert res["status"] == "partial"
    assert conn.execute("SELECT analyzed_at FROM opportunity").fetchone()[0] is None

    class Works:
        last_model = "m"
        def generate_json(self, *a):
            return {"category": "freelance", "work_mode": "remote", "sage_product": "x3", "score": 80,
                    "summary": "ok", "accessible_from_ci": "yes"}

    extra = cycle.run_pending_ai(conn, settings, profile, Works(), sleep=lambda s: None)
    assert extra["analyzed"] == 1
    assert cycle.run_pending_ai(conn, settings, profile, Works(), sleep=lambda s: None) is None
    assert cycle.run_pending_ai(conn, settings, profile, None) is None


def test_collection_keeps_connector_details(env, monkeypatch):
    settings, profile, conn = env

    class WithStats(Good):
        last_stats = {"emails_scanned": 29}
    monkeypatch.setitem(REGISTRY, "ws", WithStats)
    sources = [src("ws")]
    db.sync_sources(conn, sources)
    res = cycle.run_cycle(conn, settings, profile, sources, session=NoNet(), sleep=lambda s: None)
    assert res["collection"]["sources"]["ws"]["details"] == {"emails_scanned": 29}
