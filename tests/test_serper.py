import shutil
import pytest

from radar import config, sources_edit
from radar.connectors import REGISTRY, ConnectorError
from radar.connectors.imap_alerts import DEFAULT_AFRICA_SENDERS, ImapAlertsConnector
from radar.connectors.serper import SerperConnector
from radar.normalize import country_from_url


class Resp:
    def __init__(self, status=200, data=None):
        self.status_code, self._d = status, data

    def json(self):
        if self._d is None:
            raise ValueError
        return self._d


class Sess:
    def __init__(self, queue):
        self.queue, self.calls, self.headers = list(queue), [], {"User-Agent": "t"}

    def post(self, url, json=None, headers=None, timeout=None):
        self.calls.append((url, json, headers))
        item = self.queue.pop(0) if self.queue else Resp(200, {"organic": []})
        if isinstance(item, Exception):
            raise item
        return item


def make(session, cfg=None):
    c = SerperConnector({"name": "serper", "kind": "websearch", "zone": 4, "config": cfg or {"max_queries": 3}},
                        config.load_profile(), config.load_settings(), session=session)
    c.sleep = lambda s: None
    return c


ORGANIC = {"organic": [
    {"title": "Consultant Sage X3 freelance - Abidjan", "link": "https://www.emploi.ci/offre/123", "snippet": "Mission freelance, TJM"},
    {"title": "Support ERP", "link": "https://www.goafricaonline.com/ci/emploi/456", "snippet": "CDI à Abidjan"},
    {"title": "Sans lien", "snippet": "x"}]}


def test_serper_results_become_listings_with_country_and_category(monkeypatch):
    monkeypatch.setenv("SERPER_API_KEY", "SECRETKEY")
    s = Sess([Resp(200, ORGANIC)] * 3)
    out = make(s).fetch()
    assert len(s.calls) == 3 and len(out) == 6                       # 2 résultats valides x 3 requêtes
    assert out[0].category == "freelance" and out[0].country == "Côte d'Ivoire"
    assert out[1].category == "cdi" and out[1].country == "Côte d'Ivoire"
    url, body, headers = s.calls[0]
    assert "SECRETKEY" not in url and headers["X-API-KEY"] == "SECRETKEY"
    assert body["gl"] == "ci" and body["hl"] == "fr" and "site:emploi.ci" in body["q"]   # Afrique d'abord


def test_serper_errors_are_clear_and_do_not_leak_key(monkeypatch):
    monkeypatch.setenv("SERPER_API_KEY", "SECRETKEY")
    for status, word in [(403, "clé refusée"), (429, "crédits épuisés"), (402, "crédits épuisés"), (500, "HTTP 500")]:
        with pytest.raises(ConnectorError, match=word):
            make(Sess([Resp(status)])).fetch()
    with pytest.raises(ConnectorError) as e:
        make(Sess([RuntimeError("boom SECRETKEY")])).fetch()
    assert "SECRETKEY" not in str(e.value)
    monkeypatch.delenv("SERPER_API_KEY")
    with pytest.raises(ConnectorError, match="SERPER_API_KEY"):
        make(Sess([])).fetch()


def test_serper_registered():
    assert REGISTRY["serper"] is SerperConnector


# ---------- pays déduit de l'adresse ----------
@pytest.mark.parametrize("url,expected", [
    ("https://www.emploi.ci/offre/1", "Côte d'Ivoire"), ("https://www.goafricaonline.com/ci/emploi/2", "Côte d'Ivoire"),
    ("https://www.goafricaonline.com/sn/emploi/2", "Sénégal"), ("https://ci.indeed.com/viewjob?jk=1", "Côte d'Ivoire"),
    ("https://www.linkedin.com/jobs/view/1", None), ("https://www.michaelpageafrica.com/job/1", None),
    ("https://monsite.ma/emplois", "Maroc"), ("https://adzuna.fr/details/1", None)])
def test_country_from_url(url, expected):
    assert country_from_url(url) == expected


# ---------- alertes e-mail : sites africains toujours surveillés ----------
def test_imap_always_watches_african_senders(monkeypatch):
    monkeypatch.setenv("GMAIL_ADDRESS", "a@gmail.com"); monkeypatch.setenv("GMAIL_APP_PASSWORD", "p")
    searched = []

    class Imap:
        def login(self, *a): pass
        def select(self, *a, **k): return "OK", [b"1"]
        def search(self, charset, crit): searched.append(crit); return "OK", [b""]
        def logout(self): pass

    c = ImapAlertsConnector({"name": "gmail_alerts", "kind": "imap", "zone": 4, "config": {"senders": ["linkedin.com"]}},
                            config.load_profile(), config.load_settings(), session=None, imap_factory=Imap)
    c.fetch()
    joined = " ".join(searched)
    assert "linkedin.com" in joined and all(d in joined for d in DEFAULT_AFRICA_SENDERS)


# ---------- activation d'une source ----------
def test_enable_source_edits_only_that_block_and_keeps_comments(tmp_path):
    path = tmp_path / "sources.yaml"
    shutil.copy(config.CONFIG_DIR / "sources.yaml", path)
    before = path.read_text(encoding="utf-8")
    assert sources_edit.set_enabled(path, "adzuna") == "activée"
    after = path.read_text(encoding="utf-8")
    assert "# Sources de collecte" in after and after.count("enabled: true") == before.count("enabled: true") + 1
    assert (tmp_path / "sources.yaml.bak").read_text(encoding="utf-8") == before


def test_enable_source_adds_serper_template_when_missing(tmp_path):
    path = tmp_path / "sources.yaml"
    shutil.copy(config.CONFIG_DIR / "sources.yaml", path)
    assert "name: serper" not in path.read_text(encoding="utf-8")
    sources_edit.set_enabled(path, "serper")
    names = {s["name"]: s for s in config.load_sources(tmp_path)}
    assert names["serper"]["enabled"] is True and names["serper"]["config"]["gl"] == "ci"
    sources_edit.set_enabled(path, "serper", enabled=False)
    assert {s["name"]: s for s in config.load_sources(tmp_path)}["serper"]["enabled"] is False
    with pytest.raises(sources_edit.SourceEditError, match="inconnue"):
        sources_edit.set_enabled(path, "nexistepas")
