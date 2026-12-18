import json
from datetime import date, timedelta

import pytest

from radar import config, db, pipeline
from radar.models import RawListing
from radar.normalize import detect_sage_product, extract_terms, resolve_location
from radar.prefilter import score_row
from radar.verify import check_url

TODAY = date(2026, 12, 17)


class Resp:
    def __init__(self, status=200, text="", url=None):
        self.status_code, self.text, self.url = status, text, url


class Sess:
    def __init__(self, routes, default=None):
        self.routes, self.default, self.calls, self.headers = routes, default, [], {"User-Agent": "t"}

    def get(self, url, **kw):
        self.calls.append(url)
        for frag, r in self.routes.items():
            if frag in url:
                if isinstance(r, Exception):
                    raise r
                return r
        return self.default or Resp(404)


class AllowAll:
    def allowed(self, url): return True


@pytest.fixture
def cfg():
    return config.load_settings(), config.load_profile()


# ---------- normalisation ----------
def test_sage_product():
    assert detect_sage_product("Consultant Sage X3") == "x3"
    assert detect_sage_product("Sage 100c Compta") == "sage100"
    assert detect_sage_product("Migration Sage X3 et Sage 100") == "both"
    assert detect_sage_product("Développeur Java") == "none"


def test_extract_terms(cfg):
    skills, techs = extract_terms(cfg[1], "Consultant Sage X3 Finance", "SQL Server, Python et API REST")
    assert "Sage X3" in skills and "Sage X3 Finance" in skills and "SQL Server" in skills
    assert {"SQL Server", "Python", "API REST"} <= set(techs)


def test_resolve_location():
    assert resolve_location("France", None, "x") == ("France", 4)
    assert resolve_location("CI", None, "x") == ("Côte d'Ivoire", 1)
    assert resolve_location(None, None, "Développeur (Abidjan)") == ("Côte d'Ivoire", 1)
    assert resolve_location("Sénégal", "Dakar", None)[1] == 2
    assert resolve_location(None, None, "Consultant") == (None, None)


# ---------- vérification ----------
def test_check_url_cases():
    r = AllowAll()
    ok = check_url(Sess({"/ok": Resp(200, "<html>Offre ouverte</html>")}), r, "https://s.com/ok", today=TODAY)
    assert ok["availability"] == "active"
    assert check_url(Sess({}), r, "https://s.com/x", today=TODAY)["availability"] == "expired"
    assert check_url(Sess({"/x": Resp(403)}), r, "https://s.com/x", today=TODAY)["availability"] == "unverified"
    assert check_url(Sess({"/x": Resp(503)}), r, "https://s.com/x", today=TODAY)["availability"] == "unreachable"
    assert check_url(Sess({"/x": TimeoutError("t")}), r, "https://s.com/x", today=TODAY)["availability"] == "unreachable"
    txt = Resp(200, "<p>Cette offre est pourvue</p>")
    assert check_url(Sess({"/x": txt}), r, "https://s.com/x", today=TODAY)["availability"] == "expired"
    home = Resp(200, "<html>accueil</html>", url="https://s.com/")
    assert check_url(Sess({"/job/9": home}), r, "https://s.com/job/9", today=TODAY)["note"] == "redirigée vers l'accueil"


def test_check_url_deadline_and_robots():
    past = '<script type="application/ld+json">{"@type":"JobPosting","title":"x","validThrough":"2026-12-01"}</script>'
    res = check_url(Sess({"/j": Resp(200, past)}), AllowAll(), "https://s.com/j", today=TODAY)
    assert res["availability"] == "expired" and res["note"] == "date limite dépassée"

    class Deny:
        def allowed(self, url): return False
    s = Sess({"/j": Resp(200, "ok")})
    res = check_url(s, Deny(), "https://s.com/j", today=TODAY)
    assert res["availability"] == "unverified" and s.calls == []   # aucune requête envoyée


# ---------- pré-filtre ----------
@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "t.db"); db.init_db(c); yield c; c.close()


def add(conn, cfg, **kw):
    base = dict(title="Consultant", source_url=f"https://x.com/{kw.get('title','a')}-{id(kw)}", category="other")
    base.update(kw)
    zone = base.pop("zone", 4)
    oid, _ = db.insert_listing(conn, RawListing(**base), None, None, zone=zone)
    return oid


def test_scoring_orders_sensibly(conn, cfg):
    settings, profile = cfg
    good = add(conn, cfg, title="Mission freelance Consultant Sage X3 Achats Ventes", category="freelance",
               description="Support Sage X3, SQL Server", work_mode="remote", published_at="2026-12-15")
    weak = add(conn, cfg, title="Développeur Java senior", category="cdi", work_mode="onsite", country="France")
    pipeline.normalize_new(conn, profile)
    pipeline.score_pending(conn, profile, settings, TODAY)
    sg = conn.execute("SELECT relevance_score FROM opportunity WHERE id=?", (good,)).fetchone()[0]
    sw = conn.execute("SELECT relevance_score FROM opportunity WHERE id=?", (weak,)).fetchone()[0]
    assert sg >= 75 and sw < 25 and sg > sw


def test_expired_scores_zero(conn, cfg):
    settings, profile = cfg
    oid = add(conn, cfg, title="Consultant Sage X3", category="freelance")
    pipeline.normalize_new(conn, profile)
    conn.execute("UPDATE opportunity SET availability='expired' WHERE id=?", (oid,)); conn.commit()
    pipeline.score_pending(conn, profile, settings, TODAY)
    assert conn.execute("SELECT relevance_score FROM opportunity WHERE id=?", (oid,)).fetchone()[0] == 0


# ---------- pipeline complet + classement ----------
def test_full_pipeline_and_ranking(conn, cfg):
    settings, profile = cfg
    add(conn, cfg, title="Technicien support ERP Sage 100", category="cdi", source_url="https://a.com/cdi")
    add(conn, cfg, title="Freelance Sage X3 finance TJM 500", category="freelance", source_url="https://a.com/free")
    add(conn, cfg, title="Boulanger", category="other", source_url="https://a.com/dead")
    sess = Sess({"a.com/cdi": Resp(200, "ok"), "a.com/free": Resp(200, "ok")})
    sess.routes["robots.txt"] = Resp(404)
    res = pipeline.run_pipeline(conn, settings, profile, session=sess, today=TODAY, sleep=lambda s: None)
    assert res["normalized"] == 3 and res["verification"]["checked"] == 3
    assert res["verification"]["expired"] == 1
    rows = pipeline.ranked(conn, settings)
    assert [r["category"] for r in rows] == ["freelance", "cdi"]          # priorité absolue
    assert all(r["availability"] == "active" for r in rows)
    # relance : rien à revérifier avant recheck_days
    res2 = pipeline.run_pipeline(conn, settings, profile, session=sess, today=TODAY, sleep=lambda s: None)
    assert res2["verification"]["checked"] == 0 and res2["normalized"] == 0
