import json
from email.message import EmailMessage

import pytest

from radar import collector, config, db
from radar.classify import classify_category, detect_work_mode, matches_profile
from radar.connectors import REGISTRY, ConnectorError
from radar.connectors.adzuna import AdzunaConnector
from radar.connectors.france_travail import FranceTravailConnector, map_offer
from radar.connectors.google_cse import GoogleCseConnector
from radar.connectors.imap_alerts import ImapAlertsConnector, parse_alert_email
from radar.connectors.rss import RssConnector
from radar.http import RobotsCache
from radar.jsonld import parse_jobposting
from radar.models import RawListing


class FakeResp:
    def __init__(self, status=200, data=None, text=""):
        self.status_code, self._data, self.text = status, data, text or (json.dumps(data) if data is not None else "")

    def json(self):
        if self._data is None:
            raise ValueError("no json")
        return self._data


class FakeSession:
    """Répond selon une table {fragment d'URL: FakeResp}."""
    def __init__(self, routes):
        self.routes, self.calls, self.headers = routes, [], {"User-Agent": "test"}

    def _resp(self, url):
        self.calls.append(url)
        for frag, resp in self.routes.items():
            if frag in url:
                return resp
        return FakeResp(404)

    def get(self, url, **kw):
        return self._resp(url)

    def post(self, url, **kw):
        return self._resp(url)


@pytest.fixture
def ctx():
    return config.load_settings(), config.load_profile()


def make(cls, name, cfg, ctx, session, **kw):
    settings, profile = ctx
    c = cls({"name": name, "kind": "x", "zone": 4, "config": cfg}, profile, settings, session=session, **kw)
    c.sleep = lambda s: None
    return c


# ---------- classification ----------
def test_classify():
    assert classify_category("Mission freelance Sage X3 TJM 500") == "freelance"
    assert classify_category("Consultant Sage 100 en CDI") == "cdi"
    assert classify_category("CDD 6 mois technicien support") == "cdd"
    assert classify_category("Consultant ERP") == "other"
    assert detect_work_mode("full remote possible") == "remote"
    assert detect_work_mode("poste hybride") == "hybrid"
    assert detect_work_mode("rien") == "unknown"


def test_matches_profile(ctx):
    assert matches_profile("Consultant Sage X3 Finance", ctx[1])
    assert matches_profile("Support ERP", ctx[1])
    assert not matches_profile("Boulanger pâtissier", ctx[1])


# ---------- JSON-LD / robots ----------
JOB_HTML = """<html><script type="application/ld+json">{"@context":"https://schema.org",
"@type":"JobPosting","title":"Consultant Sage X3","datePosted":"2026-12-10","validThrough":"2027-01-10",
"employmentType":["CONTRACTOR"],"jobLocationType":"TELECOMMUTE",
"hiringOrganization":{"@type":"Organization","name":"ACME"},
"jobLocation":{"address":{"addressLocality":"Lyon","addressCountry":"FR"}},
"description":"<p>Support <b>Sage X3</b></p>"}</script></html>"""


def test_jsonld():
    info = parse_jobposting(JOB_HTML)
    assert info["company"] == "ACME" and info["category"] == "freelance"
    assert info["work_mode"] == "remote" and info["description"] == "Support Sage X3"
    assert parse_jobposting("<html>rien</html>") is None


def test_robots():
    s = FakeSession({"robots.txt": FakeResp(200, text="User-agent: *\nDisallow: /private\n")})
    r = RobotsCache(s, "test")
    assert r.allowed("https://x.com/jobs/1") and not r.allowed("https://x.com/private/1")
    s2 = FakeSession({"robots.txt": FakeResp(403)})
    assert not RobotsCache(s2, "test").allowed("https://y.com/a")
    s3 = FakeSession({"robots.txt": FakeResp(404)})
    assert RobotsCache(s3, "test").allowed("https://z.com/a")


# ---------- France Travail ----------
def test_france_travail(ctx, monkeypatch):
    monkeypatch.setenv("FT_CLIENT_ID", "id"); monkeypatch.setenv("FT_CLIENT_SECRET", "s")
    offer = {"id": "123", "intitule": "Consultant Sage X3", "description": "Poste en télétravail",
             "typeContrat": "CDI", "entreprise": {"nom": "ACME"}, "lieuTravail": {"libelle": "69 - LYON"},
             "dateCreation": "2026-12-10T10:00:00Z", "salaire": {"libelle": "45k"}}
    s = FakeSession({"access_token": FakeResp(200, {"access_token": "tok"}),
                     "offres/search": FakeResp(200, {"resultats": [offer]})})
    out = make(FranceTravailConnector, "france_travail", {"max_queries": 2}, ctx, s).fetch()
    assert out and out[0].category == "cdi" and out[0].city == "LYON"
    assert out[0].source_url.endswith("/123") and out[0].work_mode == "remote"
    assert map_offer({"intitule": "x"}) is None


def test_france_travail_missing_secret(ctx, monkeypatch):
    monkeypatch.delenv("FT_CLIENT_ID", raising=False)
    with pytest.raises(ConnectorError, match="FT_CLIENT_ID"):
        make(FranceTravailConnector, "france_travail", {}, ctx, FakeSession({})).fetch()


def test_france_travail_auth_refused(ctx, monkeypatch):
    monkeypatch.setenv("FT_CLIENT_ID", "id"); monkeypatch.setenv("FT_CLIENT_SECRET", "bad")
    s = FakeSession({"access_token": FakeResp(401)})
    with pytest.raises(ConnectorError, match="refusée"):
        make(FranceTravailConnector, "france_travail", {}, ctx, s).fetch()


# ---------- Adzuna ----------
def test_adzuna(ctx, monkeypatch):
    monkeypatch.setenv("ADZUNA_APP_ID", "a"); monkeypatch.setenv("ADZUNA_APP_KEY", "k")
    res = {"results": [{"id": 1, "title": "Freelance Sage 100", "redirect_url": "https://adzuna.fr/x",
                        "description": "TJM 450", "company": {"display_name": "Foo"},
                        "location": {"display_name": "Paris"}, "created": "2026-12-01T00:00:00Z"}]}
    s = FakeSession({"api.adzuna.com": FakeResp(200, res)})
    out = make(AdzunaConnector, "adzuna", {"countries": ["fr", "be"], "max_queries": 1}, ctx, s).fetch()
    assert len(out) == 2 and out[0].category == "freelance"
    assert {o.country for o in out} == {"France", "Belgique"}


def test_http_error_is_connector_error(ctx, monkeypatch):
    monkeypatch.setenv("ADZUNA_APP_ID", "a"); monkeypatch.setenv("ADZUNA_APP_KEY", "k")
    s = FakeSession({"api.adzuna.com": FakeResp(500)})
    with pytest.raises(ConnectorError, match="HTTP 500"):
        make(AdzunaConnector, "adzuna", {"countries": ["fr"]}, ctx, s).fetch()


# ---------- RSS ----------
RSS = """<?xml version="1.0"?><rss><channel>
<item><title>Consultant Sage X3 freelance</title><link>https://e.com/1</link>
<description>&lt;p&gt;Mission Sage X3 à distance&lt;/p&gt;</description><pubDate>Tue, 15 Dec 2026 10:00:00 +0000</pubDate></item>
<item><title>Boulanger</title><link>https://e.com/2</link><description>pain</description></item>
</channel></rss>"""


def test_rss(ctx):
    s = FakeSession({"flux.xml": FakeResp(200, text=RSS)})
    out = make(RssConnector, "rss_feeds", {"feeds": [{"url": "https://e.com/flux.xml", "country": "France"}]}, ctx, s).fetch()
    assert len(out) == 1 and out[0].category == "freelance" and out[0].work_mode == "remote"
    assert out[0].published_at.startswith("2026-12-15")


def test_rss_all_feeds_fail(ctx):
    s = FakeSession({})
    with pytest.raises(ConnectorError, match="Tous les flux"):
        make(RssConnector, "rss_feeds", {"feeds": [{"url": "https://e.com/x.xml"}]}, ctx, s).fetch()


# ---------- Google CSE ----------
def test_google_cse_with_enrichment(ctx, monkeypatch):
    monkeypatch.setenv("GOOGLE_CSE_KEY", "k"); monkeypatch.setenv("GOOGLE_CSE_CX", "c")
    s = FakeSession({"customsearch": FakeResp(200, {"items": [
        {"title": "Mission Sage X3", "link": "https://jobs.com/1", "snippet": "mission"}]}),
        "robots.txt": FakeResp(404), "jobs.com/1": FakeResp(200, text=JOB_HTML)})
    out = make(GoogleCseConnector, "google_cse", {"max_queries": 1, "fetch_pages": True}, ctx, s).fetch()
    assert out[0].company == "ACME" and out[0].category == "freelance" and out[0].city == "Lyon"


# ---------- Alertes e-mail ----------
def build_email(sender="jobs-noreply@linkedin.com"):
    m = EmailMessage()
    m["Subject"] = "Nouvelles offres : consultant Sage X3"
    m["From"] = sender
    m["Date"] = "Tue, 15 Dec 2026 08:00:00 +0000"
    m.set_content("texte")
    m.add_alternative("""<html><body>
      <a href="https://www.linkedin.com/comm/jobs/view/111?trk=x">Consultant Sage X3 freelance</a>
      <a href="https://www.linkedin.com/comm/jobs/view/111?trk=y">Voir l'offre</a>
      <a href="https://www.linkedin.com/comm/jobs/view/222">Technicien support ERP CDI</a>
      <a href="https://www.linkedin.com/psettings/email">Se désabonner des alertes</a>
      <a href="https://tracker.evil.com/jobs/view/9">Offre suspecte hors domaine</a>
    </body></html>""", subtype="html")
    return m.as_bytes()


def test_parse_alert_email():
    out = parse_alert_email(build_email(), ["linkedin.com"])
    titles = {o.title: o.category for o in out}
    assert titles == {"Consultant Sage X3 freelance": "freelance", "Technicien support ERP CDI": "cdi"}
    assert out[0].published_at.startswith("2026-12-15")


class FakeImap:
    def __init__(self, raw):
        self.raw, self.selected = raw, None
    def login(self, u, p): pass
    def select(self, box, readonly=False):
        self.selected = (box, readonly); return "OK", [b"1"]
    def search(self, charset, crit): return "OK", [b"1"]
    def fetch(self, num, what):
        assert "PEEK" in what          # ne marque jamais le message comme lu
        return "OK", [(b"1 (BODY[] {n}", self.raw)]
    def logout(self): pass


def test_imap_connector(ctx, monkeypatch):
    monkeypatch.setenv("GMAIL_ADDRESS", "a@gmail.com"); monkeypatch.setenv("GMAIL_APP_PASSWORD", "p")
    fake = FakeImap(build_email())
    c = make(ImapAlertsConnector, "gmail_alerts", {"senders": ["linkedin.com"]}, ctx, None,
             imap_factory=lambda: fake)
    out = c.fetch()
    assert len(out) == 2 and fake.selected[1] is True and c.last_stats["emails_scanned"] == 1


# ---------- orchestration ----------
@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "t.db"); db.init_db(c); yield c; c.close()


class GoodConnector:
    last_stats = {}
    def __init__(self, *a, **k): pass
    def fetch(self):
        return [RawListing(title="Mission Sage X3", source_url="https://a.com/1", category="freelance"),
                RawListing(title="Mission Sage X3", source_url="https://a.com/1?utm_source=z", category="freelance")]


class BadConnector:
    last_stats = {}
    def __init__(self, *a, **k): pass
    def fetch(self): raise ConnectorError("clé invalide")


def test_collection_isolates_failures(conn, ctx, monkeypatch):
    settings, profile = ctx
    monkeypatch.setitem(REGISTRY, "good", GoodConnector)
    monkeypatch.setitem(REGISTRY, "bad", BadConnector)
    sources = [{"name": "good", "kind": "api", "zone": 4, "enabled": True},
               {"name": "bad", "kind": "api", "zone": 4, "enabled": True},
               {"name": "off", "kind": "api", "zone": 4, "enabled": False}]
    db.sync_sources(conn, sources)
    res = collector.run_collection(conn, settings, profile, sources)
    assert res["status"] == "partial" and res["new"] == 1 and res["seen"] == 1
    assert res["sources"]["bad"]["error"] == "clé invalide" and "off" not in res["sources"]
    assert db.counts(conn)["freelance"] == 1


def test_collection_no_active_source_is_reported(conn, ctx):
    settings, profile = ctx
    sources = [{"name": "off", "kind": "api", "zone": 4, "enabled": False}]
    db.sync_sources(conn, sources)
    res = collector.run_collection(conn, settings, profile, sources)
    assert res["status"] == "failed" and "Aucune source" in res["error"]


def test_registry_covers_real_sources():
    names = {s.get("connector", s["name"]) for s in config.load_sources() if s["kind"] != "html"}
    assert names <= set(REGISTRY)


def test_navigation_links_are_not_jobs():
    m = EmailMessage()
    m["Subject"] = "Alerte"; m["From"] = "jobs@linkedin.com"
    m.set_content("x")
    m.add_alternative("""<html><body>
      <a href="https://www.linkedin.com/jobs/search?x=1">Voir les offres d\u2019emploi</a>
      <a href="https://www.linkedin.com/jobs/search?x=2">Voir toutes les offres d\u2019emploi</a>
      <a href="https://www.linkedin.com/jobs/search?x=3">Offres d\u2019emploi : D\u00e9veloppeur (Abidjan)</a>
      <a href="https://www.linkedin.com/comm/jobs/view/333">Consultant Sage X3 senior</a>
    </body></html>""", subtype="html")
    out = parse_alert_email(m.as_bytes(), ["linkedin.com"])
    assert [o.title for o in out] == ["Consultant Sage X3 senior"]
