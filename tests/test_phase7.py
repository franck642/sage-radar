import hashlib
import shutil
import threading
from datetime import datetime, timezone
from pathlib import Path

import pytest
import requests

from radar import config, db
from radar.dashboard import store
from radar.dashboard.api import Api, open_radar_ro
from radar.dashboard.server import make_server
from radar.models import RawListing

NOW = datetime(2026, 12, 21, 12, 0, tzinfo=timezone.utc)


@pytest.fixture
def env(tmp_path):
    settings = config.load_settings()
    path = tmp_path / "radar.db"
    conn = db.connect(path); db.init_db(conn)
    rows = [("Mission Sage X3 Finance", "freelance", 85, "x3", "remote", "France", "https://adzuna.fr/1", "ACME", "2026-12-20"),
            ("Consultant Sage 100 Paie", "cdi", 70, "sage100", "onsite", "Côte d'Ivoire", "https://emploi.ci/2", "Société Générale", "2026-12-10"),
            ("Développeur Java", "cdi", 20, "none", "onsite", "France", "https://linkedin.com/jobs/view/3", None, "2026-11-01"),
            ("Offre périmée", "freelance", 90, "x3", "remote", "France", "https://adzuna.fr/4", None, "2026-11-01")]
    for t, cat, sc, sage, mode, ctry, url, comp, seen in rows:
        oid, _ = db.insert_listing(conn, RawListing(title=t, source_url=url, category=cat, company=comp, country=ctry),
                                   None, None, zone=4)
        conn.execute("UPDATE opportunity SET relevance_score=?, sage_product=?, work_mode=?, first_seen_at=?, "
                     "technologies_json=?, ai_summary=?, analyzed_at=?, availability=? WHERE id=?",
                     (sc, sage, mode, seen + "T08:00:00+00:00", '["SQL Server"]' if sage != "none" else '["Java"]',
                      "Résumé IA" if sc > 80 else None, "x" if sc > 80 else None,
                      "expired" if t == "Offre périmée" else "active", oid))
    conn.execute("INSERT INTO notification(search_run_id, channel, payload_json, status, created_at) VALUES(NULL,'in_app',?, 'sent','2026-12-21')",
                 ('{"date":"21/12/2026","total":1,"counts":{"freelance":1},"order":["freelance"],'
                  '"items":{"freelance":[{"id":1,"title":"Mission Sage X3 Finance","category":"freelance","score":85}]}}',))
    conn.commit(); conn.close()
    cfg = tmp_path / "config"; shutil.copytree(config.CONFIG_DIR, cfg)
    return Api(path, store.open_store(tmp_path / "tracking.db"), settings, cfg), path


def titles(r):
    return [i["title"] for i in r["items"]]


# ---------- filtres et tri ----------
def test_default_list_priority_order_hides_expired(env):
    api, _ = env
    r = api.opportunities({})
    assert titles(r) == ["Mission Sage X3 Finance", "Consultant Sage 100 Paie", "Développeur Java"]   # freelance, puis CDI
    assert "Offre périmée" not in titles(r) and r["total"] == 3
    assert "France" in r["facets"]["countries"] and "adzuna.fr" in r["facets"]["sources"]
    assert titles(api.opportunities({"availability": "expired"})) == ["Offre périmée"]


def test_filters(env):
    api, _ = env
    assert titles(api.opportunities({"category": "cdi"})) == ["Consultant Sage 100 Paie", "Développeur Java"]
    assert titles(api.opportunities({"sage": "x3"})) == ["Mission Sage X3 Finance"]
    assert titles(api.opportunities({"sage": "other"})) == ["Développeur Java"]
    assert titles(api.opportunities({"country": "Côte d'Ivoire"})) == ["Consultant Sage 100 Paie"]
    assert titles(api.opportunities({"mode": "remote"})) == ["Mission Sage X3 Finance"]
    assert titles(api.opportunities({"min_score": "60"})) == ["Mission Sage X3 Finance", "Consultant Sage 100 Paie"]
    assert titles(api.opportunities({"source": "emploi.ci"})) == ["Consultant Sage 100 Paie"]
    assert titles(api.opportunities({"tech": "Java"})) == ["Développeur Java"]
    assert titles(api.opportunities({"since": "2026-12-15"})) == ["Mission Sage X3 Finance"]
    assert titles(api.opportunities({"until": "2026-12-15"})) == ["Consultant Sage 100 Paie", "Développeur Java"]
    assert titles(api.opportunities({"since": "2026-12-01", "until": "2026-12-15"})) == ["Consultant Sage 100 Paie"]
    page2 = api.opportunities({"limit": "1", "offset": "1"})
    assert page2["total"] == 3 and titles(page2) == ["Consultant Sage 100 Paie"]


def test_search_ignores_accents_and_case(env):
    api, _ = env
    assert titles(api.opportunities({"q": "societe generale"})) == ["Consultant Sage 100 Paie"]
    assert titles(api.opportunities({"q": "COTE D'IVOIRE"})) == ["Consultant Sage 100 Paie"]
    assert api.opportunities({"q": "introuvable"})["total"] == 0


# ---------- suivi personnel ----------
def test_tracking_is_separate_and_never_touches_radar_db(env):
    api, path = env
    before = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    api.track(1, {"favorite": True, "status": "sent"})
    api.add_note(1, {"body": "Contact : Marie"})
    after = hashlib.sha256(Path(path).read_bytes()).hexdigest()
    assert before == after                                                   # radar.db intacte
    d = api.opportunity(1)
    assert d["favorite"] and d["status"] == "sent" and d["sent_at"] and d["notes"][0]["body"] == "Contact : Marie"
    assert titles(api.opportunities({"favorites": "1"})) == ["Mission Sage X3 Finance"]
    api.track(1, {"status": "archived"})
    assert "Mission Sage X3 Finance" not in titles(api.opportunities({}))      # archivées masquées
    assert titles(api.opportunities({"status": "archived"})) == ["Mission Sage X3 Finance"]
    api.delete_note(d["notes"][0]["id"])
    assert api.opportunity(1)["notes"] == []


def test_tracking_validation_and_unknown_ids(env):
    api, _ = env
    with pytest.raises(ValueError):
        api.track(1, {"status": "n'importe quoi"})
    with pytest.raises(ValueError):
        api.add_note(1, {"body": "   "})
    with pytest.raises(LookupError):
        api.track(999, {"read": True})
    assert api.opportunity(999) is None


def test_radar_connection_is_read_only(env):
    _, path = env
    conn = open_radar_ro(path)
    with pytest.raises(Exception):
        conn.execute("DELETE FROM opportunity")
    conn.close()
    assert open_radar_ro(path.parent / "absente.db") is None


# ---------- indicateurs ----------
def test_stats(env):
    api, _ = env
    api.track(1, {"favorite": True, "status": "interview"})
    s = api.stats(NOW)
    k = s["kpi"]
    assert k["total"] == 3 and k["expired"] == 1 and k["freelance"] == 1 and k["cdi"] == 2 and k["cdd"] == 0
    assert k["x3"] == 1 and k["sage100"] == 1 and k["remote"] == 1 and k["very_relevant"] == 1
    assert k["saved"] == 1 and k["applications_sent"] == 1 and k["new_48h"] == 1
    assert len(s["evolution"]) == 30 and sum(d["count"] for d in s["evolution"]) == 2   # 10 et 20 déc. (la 3e date de novembre)
    assert {"label": "France", "count": 2} in s["by_country"]
    assert any(t["label"] == "Sage X3" for t in s["by_tech"]) and s["by_platform"]


def test_empty_database_gives_friendly_empty_state(tmp_path):
    api = Api(tmp_path / "none.db", store.open_store(tmp_path / "t.db"), config.load_settings())
    assert api.stats()["kpi"]["total"] == 0 and api.opportunities({})["items"] == []
    assert api.notifications() == [] and api.runs() == [] and api.health()["state"] == "never"


def test_notifications_and_read_state(env):
    api, _ = env
    n = api.notifications()
    assert n[0]["total"] == 1 and n[0]["items"][0]["title"].startswith("Mission") and n[0]["read"] is False
    api.mark_notification(n[0]["id"])
    assert api.notifications()[0]["read"] is True


# ---------- profil ----------
def test_profile_roundtrip_backup_and_validation(env):
    api, _ = env
    p = api.get_profile()
    p["skills"].append({"name": "Power BI", "category": "data", "weight": "7"})
    saved = api.put_profile(p)
    assert saved["skills"][-1] == {"name": "Power BI", "category": "data", "weight": 7}
    assert (api.config_dir / "profile.yaml.bak").exists()
    p["skills"].append({"name": "", "weight": 5})
    with pytest.raises(config.ConfigError):
        api.put_profile(p)
    p["skills"].pop()
    p["keywords"].append({"phrase": "x", "category": "inconnue"})
    with pytest.raises(config.ConfigError):
        api.put_profile(p)
    assert any(s["name"] == "Power BI" for s in api.get_profile()["skills"])     # le fichier n'a pas été corrompu


# ---------- serveur HTTP ----------
@pytest.fixture
def server(env):
    api, _ = env
    srv = make_server(api, port=0, token="TOK")
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    yield f"http://127.0.0.1:{srv.server_address[1]}"
    srv.shutdown(); srv.server_close()


def test_http_page_api_and_security(server):
    page = requests.get(server + "/")
    assert page.status_code == 200 and 'const TOKEN = "TOK"' in page.text and "__TOKEN__" not in page.text
    assert "frame-ancestors 'none'" in page.headers["Content-Security-Policy"]
    assert requests.get(server + "/api/stats").json()["kpi"]["total"] == 3
    assert requests.get(server + "/api/opportunities?category=freelance").json()["total"] == 1
    assert requests.get(server + "/api/opportunities/1").json()["title"].startswith("Mission")
    # écriture : refusée sans jeton, acceptée avec
    assert requests.post(server + "/api/opportunities/1/track", json={"favorite": True}).status_code == 403
    ok = requests.post(server + "/api/opportunities/1/track", json={"favorite": True}, headers={"X-Radar-Token": "TOK"})
    assert ok.status_code == 200 and ok.json()["is_favorite"] == 1
    bad = requests.post(server + "/api/opportunities/1/track", json={"status": "zzz"}, headers={"X-Radar-Token": "TOK"})
    assert bad.status_code == 400 and "invalide" in bad.json()["error"]
    assert requests.get(server + "/api/opportunities/999").status_code == 404
    assert requests.get(server + "/api/inconnue").status_code == 404
    assert requests.put(server + "/api/profile", json={"identity": {}}, headers={"X-Radar-Token": "TOK"}).status_code == 400


def test_http_rejects_foreign_host_header(server):
    assert requests.get(server + "/api/stats", headers={"Host": "evil.example.com"}).status_code == 403


def test_server_binds_localhost_only(env):
    srv = make_server(env[0], port=0, token="T")
    assert srv.server_address[0] == "127.0.0.1"
    srv.server_close()
