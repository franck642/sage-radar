import json
import shutil
from datetime import datetime, timezone

import pytest

from radar import config, db, feeds, pipeline
from radar.connectors.google_cse import GoogleCseConnector
from radar.dashboard import store
from radar.dashboard.api import Api
from radar.models import RawListing
from radar.normalize import resolve_location
from radar.notify import report as R


# ---------- localisation ----------
def test_more_african_places_resolve():
    assert resolve_location(None, "Cocody", "Consultant Sage") == ("Côte d'Ivoire", 1)
    assert resolve_location(None, None, "Support ERP - Yopougon") == ("Côte d'Ivoire", 1)
    assert resolve_location("Maroc", None, None) == ("Maroc", 3)
    assert resolve_location(None, "Casablanca", None) == ("Maroc", 3)
    assert resolve_location("NG", None, None) == ("Nigeria", 3)
    assert resolve_location("France", None, None) == ("France", 4)


# ---------- score : la Côte d'Ivoire passe devant ----------
@pytest.fixture
def env(tmp_path):
    settings, profile = config.load_settings(), config.load_profile()
    conn = db.connect(tmp_path / "t.db"); db.init_db(conn)
    return settings, profile, conn


def score_of(env, title, **kw):
    settings, profile, conn = env
    oid, _ = db.insert_listing(conn, RawListing(title=title, source_url=f"https://x.com/{abs(hash(title + str(kw)))}",
                                                category="freelance", description="Support Sage X3 SQL Server", **kw),
                               None, None)
    pipeline.normalize_new(conn, profile)
    pipeline.score_pending(conn, profile, settings)
    return conn.execute("SELECT relevance_score FROM opportunity WHERE id=?", (oid,)).fetchone()[0]


def test_ivory_coast_outranks_europe_onsite_and_africa_beats_unknown(env):
    abj = score_of(env, "Consultant Sage X3 Abidjan", city="Abidjan", work_mode="onsite")
    dakar = score_of(env, "Consultant Sage X3 Dakar", city="Dakar", work_mode="onsite")
    remote_fr = score_of(env, "Consultant Sage X3 remote", country="France", work_mode="remote")
    onsite_fr = score_of(env, "Consultant Sage X3 Lyon", country="France", work_mode="onsite")
    assert abj > dakar > remote_fr > onsite_fr
    assert abj - onsite_fr >= 35                     # écart net en faveur de la Côte d'Ivoire


def test_location_points_are_configurable(env):
    settings, profile, conn = env
    settings.setdefault("scoring", {})["location_points"] = {"zone1": 0}
    flat = score_of(env, "Consultant Sage X3 Abidjan", city="Abidjan", work_mode="onsite")
    settings["scoring"]["location_points"] = {}
    boosted = score_of(env, "Consultant Sage X3 Abidjan 2", city="Abidjan", work_mode="onsite")
    assert boosted - flat == 25


# ---------- recherche web orientée Afrique ----------
def test_cse_plan_is_africa_first_and_bounded():
    c = GoogleCseConnector({"name": "google_cse", "kind": "websearch", "zone": 4, "config": {}},
                           config.load_profile(), config.load_settings(), session=object())
    plan = c.plan(30)
    assert len(plan) == 29 and plan[0]["phrase"].endswith("site:emploi.ci")
    assert any("goafricaonline.com" in q["phrase"] for q in plan[:3])
    assert any("Abidjan" in q["phrase"] for q in plan[:12]) and any("Côte d'Ivoire" in q["phrase"] for q in plan[:12])
    assert len({q["phrase"] for q in plan}) == len(plan)            # pas de requête en double (quota gratuit)
    assert len(c.plan(5)) == 5


# ---------- découverte de flux ----------
HOME = """<html><head><link rel="alternate" type="application/rss+xml" href="/flux/emplois.xml">
<link rel="stylesheet" href="/a.css"></head><body><a class="rss-btn" href="/rss-jobs">RSS</a><a href="/contact">Contact</a></body></html>"""
RSS = """<rss><channel><item><title>Consultant Sage X3</title><link>https://e.ci/1</link><description>ERP</description></item>
<item><title>Boulanger</title><link>https://e.ci/2</link><description>pain</description></item></channel></rss>"""


class Resp:
    def __init__(self, status=200, text=""):
        self.status_code, self.text = status, text


class Sess:
    def __init__(self, routes):
        self.routes, self.headers, self.calls = routes, {"User-Agent": "t"}, []

    def get(self, url, **kw):
        self.calls.append(url)
        for frag, r in self.routes.items():
            if url.endswith(frag):
                return r
        return Resp(404)


class Allow:
    def allowed(self, url): return "interdit" not in url


def test_candidates_declared_first_then_hinted_then_common():
    urls = feeds.candidate_urls(HOME, "https://www.e.ci/")
    assert urls[0] == "https://www.e.ci/flux/emplois.xml" and urls[1] == "https://www.e.ci/rss-jobs"
    assert "https://www.e.ci/feed" in urls and not any("contact" in u or "a.css" in u for u in urls)


def test_discover_finds_and_scores_valid_feed():
    s = Sess({"/": Resp(200, HOME), "/flux/emplois.xml": Resp(200, RSS), "/rss-jobs": Resp(200, "<html>pas un flux</html>")})
    res = feeds.discover(s, Allow(), "https://www.e.ci/", config.load_profile())
    ok = [r for r in res if r["ok"]]
    assert len(ok) == 1 and ok[0]["url"].endswith("/flux/emplois.xml") and ok[0]["items"] == 2 and ok[0]["relevant"] == 1
    assert any(r["note"] == "ce n'est pas un flux RSS/Atom" for r in res)
    assert 'country: "Côte d\'Ivoire"' in feeds.yaml_snippet(ok[0]["url"], "Côte d'Ivoire")


def test_discover_respects_robots():
    class Deny:
        def allowed(self, url): return False
    s = Sess({"/": Resp(200, HOME)})
    res = feeds.discover(s, Deny(), "https://www.e.ci/", config.load_profile())
    assert s.calls == [] and all(r["note"] == "interdit par robots.txt" for r in res)


# ---------- tableau de bord et rapport ----------
def test_dashboard_zone_filter_and_kpis(tmp_path, env):
    settings, profile, conn = env
    path = tmp_path / "radar.db"
    big = db.connect(path); db.init_db(big)
    for t, ctry, city in [("Sage X3 Abidjan", None, "Abidjan"), ("Sage X3 Dakar", None, "Dakar"), ("Sage X3 Lyon", "France", None)]:
        db.insert_listing(big, RawListing(title=t, source_url=f"https://x.com/{t}", category="freelance", country=ctry, city=city), None, None)
    pipeline.normalize_new(big, profile); pipeline.score_pending(big, profile, settings); big.close()
    api = Api(path, store.open_store(tmp_path / "tr.db"), settings)
    names = lambda q: [i["title"] for i in api.opportunities(q)["items"]]
    assert names({"zone": "1"}) == ["Sage X3 Abidjan"]
    assert sorted(names({"zone": "africa"})) == ["Sage X3 Abidjan", "Sage X3 Dakar"]
    assert names({"zone": "4"}) == ["Sage X3 Lyon"]
    k = api.stats(datetime.now(timezone.utc))["kpi"]
    assert k["cote_ivoire"] == 1 and k["africa"] == 2


def test_report_mentions_ivory_coast_and_africa(env):
    settings, profile, conn = env
    oid, _ = db.insert_listing(conn, RawListing(title="Sage X3 Abidjan", source_url="https://x.com/a", category="freelance", city="Abidjan"), None, None)
    pipeline.normalize_new(conn, profile)
    conn.execute("UPDATE opportunity SET relevance_score=90"); conn.commit()
    rep = R.build_report(conn, settings, {"status": "success", "run_id": None})
    assert rep["ci"] == 1 and rep["africa"] == 1
    assert "Côte d'Ivoire : 1 · Afrique (total) : 1" in "\n".join(R.format_telegram(rep))
    assert "Côte d'Ivoire : 1" in R.format_email(rep)[1]
