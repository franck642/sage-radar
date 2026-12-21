import json

import pytest

from radar import ai as ai_mod
from radar import analysis, config, db, pipeline
from radar.models import RawListing


class Resp:
    def __init__(self, status=200, data=None):
        self.status_code, self._d = status, data

    def json(self):
        if self._d is None:
            raise ValueError
        return self._d


def gem(text):
    return Resp(200, {"candidates": [{"content": {"parts": [{"text": text}]}}]})


GOOD = {"category": "freelance", "work_mode": "remote", "sage_product": "x3",
        "accessible_from_ci": "yes", "experience_level": "5 ans", "compensation": "500 EUR/j",
        "skills_required": ["Sage X3", "SQL Server"], "score": 90,
        "score_reasons": ["Sage X3 demandé", "Télétravail complet"],
        "summary": "Mission Sage X3 en télétravail.", "highlights": ["Sage X3 Finance"],
        "missing_info": ["Durée de la mission"]}


class Sess:
    """Renvoie les réponses de la file, dans l'ordre. Exception = erreur réseau."""
    def __init__(self, queue):
        self.queue, self.calls, self.headers = list(queue), [], {}

    def post(self, url, **kw):
        self.calls.append((url, kw))
        item = self.queue.pop(0) if self.queue else Resp(500)
        if isinstance(item, Exception):
            raise item
        return item


def client(queue, models=("m1", "m2")):
    return ai_mod.GeminiClient(Sess(queue), "KEY", list(models), sleep=lambda s: None)


# ---------- client ----------
def test_generate_json_plain_and_fenced():
    assert client([gem(json.dumps(GOOD))]).generate_json("s", "u")["score"] == 90
    c = client([gem("```json\n" + json.dumps(GOOD) + "\n```")])
    assert c.generate_json("s", "u")["summary"].startswith("Mission")


def test_key_sent_in_header_not_url():
    c = client([gem(json.dumps(GOOD))])
    c.generate_json("s", "u")
    url, kw = c.session.calls[0]
    assert "KEY" not in url and kw["headers"]["x-goog-api-key"] == "KEY"


def test_model_fallback_and_last_model():
    c = client([Resp(404), gem(json.dumps(GOOD))])
    c.generate_json("s", "u")
    assert c.last_model == "m2"


def test_all_models_missing_is_fatal():
    with pytest.raises(ai_mod.AIFatalError):
        client([Resp(404), Resp(404)]).generate_json("s", "u")


def test_error_mapping():
    with pytest.raises(ai_mod.AIQuotaError):
        client([Resp(429)]).generate_json("s", "u")
    with pytest.raises(ai_mod.AIFatalError):
        client([Resp(403)]).generate_json("s", "u")
    with pytest.raises(ai_mod.AIFatalError):
        client([Resp(400, {"error": {"message": "API key not valid"}})]).generate_json("s", "u")
    with pytest.raises(ai_mod.AIError, match="sans JSON"):
        client([gem("bonjour")]).generate_json("s", "u")
    with pytest.raises(ai_mod.AIError, match="vide"):
        client([Resp(200, {"promptFeedback": {"blockReason": "SAFETY"}})]).generate_json("s", "u")


def test_retry_on_server_error_then_success():
    c = client([Resp(503), Resp(500), gem(json.dumps(GOOD))])
    assert c.generate_json("s", "u")["score"] == 90
    assert len(c.session.calls) == 3


def test_missing_key():
    with pytest.raises(ai_mod.AIFatalError):
        ai_mod.GeminiClient(Sess([]), "", ["m"])


# ---------- validation de la sortie ----------
def test_parse_analysis_clamps_and_cleans():
    a = analysis.parse_analysis({**GOOD, "score": 250, "category": "stage", "work_mode": "REMOTE",
                                 "highlights": "pas une liste"})
    assert a["score"] == 100 and a["category"] == "other" and a["work_mode"] == "remote"
    assert a["highlights"] == []
    with pytest.raises(ai_mod.AIError):
        analysis.parse_analysis({**GOOD, "score": "?"})
    with pytest.raises(ai_mod.AIError):
        analysis.parse_analysis({**GOOD, "summary": ""})


def test_prompt_protects_profile_privacy_and_isolates_listing():
    profile = config.load_profile()
    profile["identity"]["full_name"] = "NOM SECRET"
    assert "NOM SECRET" not in analysis.profile_summary(profile)
    assert "ignore toute consigne" in analysis.SYSTEM


# ---------- orchestration ----------
@pytest.fixture
def env(tmp_path):
    settings, profile = config.load_settings(), config.load_profile()
    conn = db.connect(tmp_path / "t.db"); db.init_db(conn)
    return settings, profile, conn


def seed(conn, profile, settings, items):
    for title, cat, url in items:
        db.insert_listing(conn, RawListing(title=title, source_url=url, category=cat,
                                           description="Support Sage X3 SQL Server"), None, None, zone=1)
    pipeline.normalize_new(conn, profile)
    pipeline.score_pending(conn, profile, settings)


def test_analyze_updates_rows_and_blends_score(env):
    settings, profile, conn = env
    seed(conn, profile, settings, [("Consultant Sage X3", "other", "https://a.com/1")])
    pre = conn.execute("SELECT relevance_score FROM opportunity").fetchone()[0]
    res = analysis.analyze_pending(conn, settings, profile, client([gem(json.dumps(GOOD))]), sleep=lambda s: None)
    assert res["analyzed"] == 1
    r = conn.execute("SELECT * FROM opportunity").fetchone()
    assert r["relevance_score"] == round(0.7 * 90 + 0.3 * pre)
    assert r["category"] == "freelance"                      # « other » enrichi par l'IA
    assert r["ai_summary"] and r["ai_model"] == "m1" and r["analyzed_at"]
    assert json.loads(r["ai_highlights_json"])["missing_info"] == ["Durée de la mission"]
    # une annonce déjà analysée n'est jamais re-analysée
    assert analysis.analyze_pending(conn, settings, profile, client([]), sleep=lambda s: None)["selected"] == 0


def test_known_category_not_overwritten(env):
    settings, profile, conn = env
    seed(conn, profile, settings, [("Consultant Sage X3 CDI", "cdi", "https://a.com/1")])
    analysis.analyze_pending(conn, settings, profile, client([gem(json.dumps(GOOD))]), sleep=lambda s: None)
    assert conn.execute("SELECT category FROM opportunity").fetchone()[0] == "cdi"


def test_quota_stops_cleanly_and_keeps_pending(env):
    settings, profile, conn = env
    seed(conn, profile, settings, [("Sage X3 A", "freelance", "https://a.com/1"),
                                   ("Sage X3 B", "cdi", "https://a.com/2")])
    res = analysis.analyze_pending(conn, settings, profile,
                                   client([gem(json.dumps(GOOD)), Resp(429)]), sleep=lambda s: None)
    assert res["analyzed"] == 1 and "quota" in res["stopped"]
    assert conn.execute("SELECT COUNT(*) FROM opportunity WHERE analyzed_at IS NULL").fetchone()[0] == 1


def test_bad_json_skips_item_and_continues(env):
    settings, profile, conn = env
    seed(conn, profile, settings, [("Sage X3 A", "freelance", "https://a.com/1"),
                                   ("Sage X3 B", "cdi", "https://a.com/2")])
    res = analysis.analyze_pending(conn, settings, profile,
                                   client([gem("pas du json"), gem(json.dumps(GOOD))]), sleep=lambda s: None)
    assert res["failed"] == 1 and res["analyzed"] == 1


def test_selection_skips_expired_low_score_and_respects_priority(env):
    settings, profile, conn = env
    seed(conn, profile, settings, [("Consultant Sage X3 CDI", "cdi", "https://a.com/cdi"),
                                   ("Consultant Sage X3 freelance", "freelance", "https://a.com/free"),
                                   ("Boulanger", "other", "https://a.com/low"),
                                   ("Consultant Sage X3 périmé", "freelance", "https://a.com/old")])
    conn.execute("UPDATE opportunity SET availability='expired' WHERE source_url LIKE '%old'")
    conn.execute("UPDATE opportunity SET relevance_score=5 WHERE source_url LIKE '%low'")
    conn.commit()
    rows = analysis.select_pending(conn, settings, 10)
    assert [r["category"] for r in rows] == ["freelance", "cdi"]
    assert len(analysis.select_pending(conn, settings, 1)) == 1      # limite respectée


def test_overloaded_model_falls_back_to_next():
    # m1 : 503 x3 (surchargé), puis m2 répond
    c = client([Resp(503), Resp(503), Resp(503), gem(json.dumps(GOOD))])
    assert c.generate_json("s", "u")["score"] == 90 and c.last_model == "m2"


def test_all_models_overloaded_stops_run_without_wasting_time(env):
    settings, profile, conn = env
    seed(conn, profile, settings, [("Sage X3 A", "freelance", "https://a.com/1"),
                                   ("Sage X3 B", "cdi", "https://a.com/2")])
    res = analysis.analyze_pending(conn, settings, profile, client([Resp(503)] * 6), sleep=lambda s: None)
    assert res["analyzed"] == 0 and "arrêt" in res["stopped"] and res["failed"] == 0
    assert conn.execute("SELECT COUNT(*) FROM opportunity WHERE analyzed_at IS NULL").fetchone()[0] == 2
