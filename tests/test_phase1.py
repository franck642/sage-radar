import pytest

from radar import config, db
from radar.models import RawListing
from radar.utils import canonicalize_url, content_hash


def test_canonicalize_url_removes_tracking_and_noise():
    a = canonicalize_url("https://WWW.Example.com/jobs/123/?utm_source=x&b=2&a=1#top")
    b = canonicalize_url("https://example.com/jobs/123?a=1&b=2")
    assert a == b == "https://example.com/jobs/123?a=1&b=2"


def test_content_hash_ignores_accents_case_and_punctuation():
    h1 = content_hash("Consultant Sage X3 (H/F)", "Société Générale", "France")
    h2 = content_hash("consultant sage x3 h f", "Societe Generale", "france")
    assert h1 == h2
    assert h1 != content_hash("Consultant Sage 100", "Societe Generale", "france")


def test_listing_validation():
    with pytest.raises(ValueError):
        RawListing(title="", source_url="https://a.b/c")
    with pytest.raises(ValueError):
        RawListing(title="X", source_url="https://a.b/c", category="stage")


@pytest.fixture
def conn(tmp_path):
    c = db.connect(tmp_path / "t.db")
    db.init_db(c)
    db.sync_sources(c, config.load_sources())
    yield c
    c.close()


def test_init_db_is_idempotent(conn):
    db.init_db(conn)
    db.init_db(conn)
    assert conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0] == "1"


def test_insert_new_seen_and_duplicate(conn):
    sid = db.source_id(conn, "gmail_alerts")
    run = db.start_run(conn, "manual")
    l1 = RawListing(title="Consultant Sage X3", company="ACME", country="France",
                    source_url="https://site-a.com/job/1?utm_source=mail", category="freelance")
    id1, st1 = db.insert_listing(conn, l1, sid, run, zone=4)
    assert st1 == "new"

    # même URL (avec paramètres de suivi différents) -> déjà vue
    l1b = RawListing(title="Consultant Sage X3", company="ACME", country="France",
                     source_url="https://www.site-a.com/job/1/", category="freelance")
    id1b, st1b = db.insert_listing(conn, l1b, sid, run, zone=4)
    assert (id1b, st1b) == (id1, "seen")

    # même annonce sur un autre site -> doublon rattaché à l'original
    l2 = RawListing(title="consultant sage x3", company="Acme", country="france",
                    source_url="https://site-b.com/offre/99", category="freelance")
    id2, st2 = db.insert_listing(conn, l2, sid, run, zone=4)
    assert st2 == "duplicate"
    dup = conn.execute("SELECT duplicate_of FROM opportunity WHERE id=?", (id2,)).fetchone()
    assert dup["duplicate_of"] == id1

    c = db.counts(conn)
    assert c["opportunities"] == 1 and c["duplicates"] == 1 and c["freelance"] == 1


def test_new_listing_gets_application_row_and_unverified_status(conn):
    l = RawListing(title="Support Sage 100", source_url="https://x.io/1", category="cdi")
    oid, _ = db.insert_listing(conn, l, None, None)
    app = conn.execute("SELECT status FROM application WHERE opportunity_id=?", (oid,)).fetchone()
    assert app["status"] == "to_review"
    opp = conn.execute("SELECT availability FROM opportunity WHERE id=?", (oid,)).fetchone()
    assert opp["availability"] == "unverified"   # jamais « active » sans vérification


def test_run_lifecycle(conn):
    assert db.last_successful_run_at(conn) is None
    rid = db.start_run(conn, "scheduled")
    db.finish_run(conn, rid, "success", {"found": 0})
    assert db.last_successful_run_at(conn) is not None


def test_config_files_are_valid():
    s = config.load_settings()
    assert s["schedule"]["timezone"] == "Africa/Abidjan"
    assert s["category_priority"][0] == "freelance"
    p = config.load_profile()
    assert any(k["category"] == "freelance" for k in p["keywords"])
    assert len(config.load_sources()) >= 4


def test_invalid_config_is_rejected(tmp_path):
    (tmp_path / "settings.yaml").write_text(
        "schedule: {timezone: Mars/Olympus, interval_hours: 48}\ncategory_priority: [freelance, cdi, cdd, other]\n")
    with pytest.raises(config.ConfigError):
        config.load_settings(tmp_path)
