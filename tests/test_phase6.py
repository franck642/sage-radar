import json

import pytest

from radar import config, db, notify
from radar.models import RawListing
from radar.notify import report as R
from radar.notify.channels import EmailChannel, NotifyError, TelegramChannel, scrub

TOKEN, CHAT = "123456:SECRET-TOKEN", "42"


class Resp:
    def __init__(self, status=200, data=None):
        self.status_code, self._d = status, data if data is not None else {}

    def json(self):
        return self._d


class TgSession:
    def __init__(self, queue):
        self.queue, self.calls = list(queue), []

    def post(self, url, json=None, timeout=None):
        self.calls.append((url, json))
        item = self.queue.pop(0) if self.queue else Resp(200, {"ok": True})
        if isinstance(item, Exception):
            raise item
        return item


class FakeSMTP:
    sent, fail = [], False
    def __enter__(self): return self
    def __exit__(self, *a): return False
    def login(self, u, p):
        if FakeSMTP.fail:
            raise RuntimeError(f"auth refusée pour {p}")
    def send_message(self, msg): FakeSMTP.sent.append(msg)


@pytest.fixture(autouse=True)
def secrets(monkeypatch):
    for k, v in {"TELEGRAM_BOT_TOKEN": TOKEN, "TELEGRAM_CHAT_ID": CHAT, "GMAIL_ADDRESS": "radar@gmail.com",
                 "GMAIL_APP_PASSWORD": "pwd-secret"}.items():
        monkeypatch.setenv(k, v)
    monkeypatch.delenv("NOTIFY_EMAIL_TO", raising=False)
    FakeSMTP.sent, FakeSMTP.fail = [], False


@pytest.fixture
def env(tmp_path):
    settings = config.load_settings()
    conn = db.connect(tmp_path / "t.db"); db.init_db(conn)
    rid = db.start_run(conn, "scheduled")    # run n°1, référencée par SUMMARY["run_id"]
    db.finish_run(conn, rid, "success")      # terminée : sinon un vrai cycle se croirait « occupé »
    return settings, conn


def add(conn, title, cat, score, url, **kw):
    oid, _ = db.insert_listing(conn, RawListing(title=title, source_url=url, category=cat,
                                                company=kw.get("company"), country=kw.get("country")),
                               None, None, zone=4)
    conn.execute("UPDATE opportunity SET relevance_score=?, sage_product=?, work_mode=?, availability=?, "
                 "ai_summary=?, analyzed_at=? WHERE id=?",
                 (score, kw.get("sage", "x3"), kw.get("mode", "remote"), kw.get("avail", "active"),
                  kw.get("summary"), "2026-12-20" if kw.get("summary") else None, oid))
    conn.commit()
    return oid


SUMMARY = {"run_id": 1, "status": "success", "error": None, "found": 5,
           "collection": {"sources": {"adzuna": {"status": "success", "found": 5},
                                      "gmail_alerts": {"status": "failed", "found": 0}}},
           "ai": {"analyzed": 2}}


# ---------- rapport ----------
def test_report_freelance_first_threshold_and_expired(env):
    settings, conn = env
    add(conn, "CDI Sage 100", "cdi", 90, "https://a.com/cdi")
    add(conn, "Freelance Sage X3 <b>&</b>", "freelance", 70, "https://a.com/f", summary="Mission à distance.")
    add(conn, "Trop faible", "freelance", 30, "https://a.com/low")
    add(conn, "Périmée", "freelance", 95, "https://a.com/old", avail="expired")
    rep = R.build_report(conn, settings, SUMMARY)
    assert rep["total"] == 2 and rep["below_threshold"] == 1
    assert rep["order"][0] == "freelance" and rep["counts"]["freelance"] == 1
    chunks = R.format_telegram(rep)
    text = "\n".join(chunks)
    assert text.index("MISSIONS FREELANCE") < text.index("OFFRES CDI")
    assert "&lt;b&gt;&amp;&lt;/b&gt;" in text and "Freelance Sage X3 <b>&" not in text   # HTML échappé
    assert "adzuna 5" in text and "gmail_alerts ✗" in text and "Mission à distance." in text
    assert 'href="https://a.com/f"' in text


def test_report_without_news_still_confirms_search(env):
    settings, conn = env
    rep = R.build_report(conn, settings, SUMMARY)
    text = "\n".join(R.format_telegram(rep))
    assert "Recherche effectuée" in text and "Aucune nouvelle opportunité" in text
    subject, plain, html = R.format_email(rep)
    assert "aucune nouveauté" in subject and "Recherche effectuée" in plain


def test_failed_cycle_is_reported(env):
    settings, conn = env
    rep = R.build_report(conn, settings, {**SUMMARY, "status": "failed", "error": "Toutes les sources ont échoué."})
    assert "Échec du cycle" in R.format_telegram(rep)[0]
    assert "ÉCHEC" in R.format_email(rep)[0]


def test_telegram_chunks_stay_under_limit(env):
    settings, conn = env
    for i in range(40):
        add(conn, f"Mission Sage X3 numéro {i} " + "x" * 100, "freelance", 80, f"https://a.com/{i}", summary="s" * 200)
    rep = R.build_report(conn, settings, SUMMARY)
    chunks = R.format_telegram(rep, max_per_cat=40)
    assert len(chunks) > 1 and all(len(c) <= 4096 for c in chunks)


# ---------- canaux ----------
def test_telegram_ok_and_token_scrubbed_from_errors():
    s = TgSession([Resp(200, {"ok": True})])
    TelegramChannel(TOKEN, CHAT, s, sleep=lambda x: None).send(["a", "b"])
    assert len(s.calls) == 2 and s.calls[0][1]["parse_mode"] == "HTML"
    boom = TgSession([RuntimeError(f"Connection error to https://api.telegram.org/bot{TOKEN}/sendMessage")] * 3)
    with pytest.raises(NotifyError) as e:
        TelegramChannel(TOKEN, CHAT, boom, sleep=lambda x: None).send(["a"])
    assert "SECRET-TOKEN" not in str(e.value) and "***" in str(e.value)
    assert scrub(f"x {TOKEN}", [TOKEN, None]) == "x ***"


def test_telegram_client_error_not_retried_and_html_fallback():
    s = TgSession([Resp(401, {"description": f"Unauthorized {TOKEN}"})])
    with pytest.raises(NotifyError, match="401") as e:
        TelegramChannel(TOKEN, CHAT, s, sleep=lambda x: None).send(["a"])
    assert len(s.calls) == 1 and "SECRET-TOKEN" not in str(e.value)
    s2 = TgSession([Resp(400, {"description": "Bad Request: can't parse entities"}), Resp(200, {"ok": True})])
    TelegramChannel(TOKEN, CHAT, s2, sleep=lambda x: None).send(["<b>gras</b>"])
    assert "parse_mode" not in s2.calls[1][1] and s2.calls[1][1]["text"] == "gras"


def test_telegram_retries_server_errors_and_rate_limit():
    s = TgSession([Resp(503), Resp(429, {"parameters": {"retry_after": 1}}), Resp(200, {"ok": True})])
    TelegramChannel(TOKEN, CHAT, s, sleep=lambda x: None).send(["a"])
    assert len(s.calls) == 3


def test_email_channel_and_password_scrub():
    EmailChannel("a@gmail.com", "pwd-secret", ["b@x.com"], FakeSMTP).send("Sujet", "texte", "<p>html</p>")
    m = FakeSMTP.sent[0]
    assert m["To"] == "b@x.com" and m["Subject"] == "Sujet" and m.get_body(("html",)) is not None
    FakeSMTP.fail = True
    with pytest.raises(NotifyError) as e:
        EmailChannel("a@gmail.com", "pwd-secret", ["b@x.com"], FakeSMTP).send("s", "t", "h")
    assert "pwd-secret" not in str(e.value)


# ---------- orchestration ----------
def test_send_report_marks_notified_and_never_resends(env):
    settings, conn = env
    add(conn, "Freelance Sage X3", "freelance", 80, "https://a.com/f")
    res = notify.send_report(conn, settings, SUMMARY, session=TgSession([]), smtp_factory=FakeSMTP,
                             sleep=lambda x: None)
    assert res["telegram"] == "envoyé" and res["email"] == "envoyé" and res["opportunities"] == 1
    assert conn.execute("SELECT notified_at FROM opportunity").fetchone()[0]
    assert FakeSMTP.sent[0]["To"] == "radar@gmail.com"                       # défaut : le Gmail dédié
    res2 = notify.send_report(conn, settings, SUMMARY, session=TgSession([]), smtp_factory=FakeSMTP,
                              sleep=lambda x: None)
    assert res2["opportunities"] == 0                                         # déjà notifiée : pas de doublon
    assert conn.execute("SELECT COUNT(*) FROM notification WHERE channel='in_app'").fetchone()[0] == 2


def test_recipient_override(env, monkeypatch):
    settings, conn = env
    monkeypatch.setenv("NOTIFY_EMAIL_TO", "moi@perso.com; autre@perso.com")
    notify.send_report(conn, settings, SUMMARY, session=TgSession([]), smtp_factory=FakeSMTP, sleep=lambda x: None)
    assert FakeSMTP.sent[0]["To"] == "moi@perso.com, autre@perso.com"


def test_failed_sending_keeps_opportunities_pending(env):
    settings, conn = env
    add(conn, "Freelance Sage X3", "freelance", 80, "https://a.com/f")
    FakeSMTP.fail = True
    res = notify.send_report(conn, settings, SUMMARY, session=TgSession([Resp(503)] * 9), smtp_factory=FakeSMTP,
                             sleep=lambda x: None)
    assert "ÉCHEC" in res["telegram"] and "ÉCHEC" in res["email"]
    assert conn.execute("SELECT notified_at FROM opportunity").fetchone()[0] is None   # sera renvoyée
    assert conn.execute("SELECT COUNT(*) FROM notification WHERE channel='in_app'").fetchone()[0] == 0
    err = conn.execute("SELECT error FROM notification WHERE channel='email'").fetchone()[0]
    assert "pwd-secret" not in err


def test_partial_channel_failure_still_marks(env):
    settings, conn = env
    add(conn, "Freelance Sage X3", "freelance", 80, "https://a.com/f")
    FakeSMTP.fail = True
    res = notify.send_report(conn, settings, SUMMARY, session=TgSession([]), smtp_factory=FakeSMTP, sleep=lambda x: None)
    assert res["telegram"] == "envoyé" and "ÉCHEC" in res["email"]
    assert conn.execute("SELECT notified_at FROM opportunity").fetchone()[0]


def test_no_secrets_means_in_app_only(env, monkeypatch):
    settings, conn = env
    for k in ("TELEGRAM_BOT_TOKEN", "GMAIL_APP_PASSWORD"):
        monkeypatch.delenv(k)
    add(conn, "Freelance Sage X3", "freelance", 80, "https://a.com/f")
    res = notify.send_report(conn, settings, SUMMARY)
    assert "secrets absents" in res["telegram"] and res["in_app"] == "enregistré"
    assert notify.retry_pending(conn, settings) is None


def test_always_send_report_flag(env):
    settings, conn = env
    settings["notifications"]["always_send_report"] = False
    assert notify.send_report(conn, settings, SUMMARY)["skipped"] == "rien à signaler"
    settings["notifications"]["always_send_report"] = True
    assert "telegram" in notify.send_report(conn, settings, SUMMARY, session=TgSession([]),
                                            smtp_factory=FakeSMTP, sleep=lambda x: None)


def test_retry_pending_resends_missed_report_once(env):
    settings, conn = env
    add(conn, "Freelance Sage X3", "freelance", 80, "https://a.com/f")
    rid = db.start_run(conn, "scheduled")
    db.finish_run(conn, rid, "success", {"found": 3, "new": 1, "collection": SUMMARY["collection"], "ai": {}})
    res = notify.retry_pending(conn, settings, session=TgSession([]), smtp_factory=FakeSMTP, sleep=lambda x: None)
    assert res["telegram"] == "envoyé" and res["opportunities"] == 1
    assert notify.retry_pending(conn, settings, session=TgSession([]), smtp_factory=FakeSMTP, sleep=lambda x: None) is None


def test_cycle_integration_sends_report(env, monkeypatch):
    from radar import cycle
    from radar.connectors import REGISTRY

    class Good:
        last_stats = {}
        def __init__(self, *a, **k): pass
        def fetch(self):
            return [RawListing(title="Mission freelance Sage X3 Finance", source_url="https://a.com/x",
                               category="freelance", description="Support Sage X3 SQL Server")]

    class NoNet:
        headers = {"User-Agent": "t"}
        def get(self, *a, **k): raise RuntimeError("pas de réseau")

    settings, conn = env
    profile = config.load_profile()
    monkeypatch.setitem(REGISTRY, "good", Good)
    sources = [{"name": "good", "kind": "api", "zone": 1, "enabled": True}]
    db.sync_sources(conn, sources)
    tg = TgSession([])
    out = {}
    cycle.run_cycle(conn, settings, profile, sources, session=NoNet(), sleep=lambda s: None,
                    notifier=lambda summ: out.update(notify.send_report(conn, settings, summ, session=tg,
                                                                        smtp_factory=FakeSMTP, sleep=lambda s: None)))
    assert out["telegram"] == "envoyé" and out["opportunities"] == 1
    assert "Mission freelance Sage X3 Finance" in tg.calls[0][1]["text"]
