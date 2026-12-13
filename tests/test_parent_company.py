# -*- coding: utf-8 -*-
"""The parent company a posting names in its own text.

One Helix monetization requisition reached the board twice on 2026-12-10, once
under Coursera and once under Udemy. There is no name prefix and no shared ATS
slug between those two, so `same_company_signals` returned 0 and the duplicate
sweep never looked at the pair. The relationship exists in exactly one place:
a sentence in the posting.
"""

from __future__ import annotations

import pytest

import database as db
import posting_page as pp


@pytest.mark.parametrize("text,expected", [
    ("Udemy is an online learning platform that helps students, companies, and "
     "governments gain the skills they need. It is a sub-organization of Coursera. "
     "It was founded in 2010.", "Coursera"),
    ("Acme is a subsidiary of Globex Industries, headquartered in Omaha.",
     "Globex Industries"),
    ("It is a sub organization of Coursera.", "Coursera"),
    # A trailing clause is not part of the name.
    ("It is a sub-organization of Coursera and operates independently.", "Coursera"),
])
def test_the_parent_is_read(text, expected):
    assert pp.parent_organization(text) == expected


@pytest.mark.parametrize("text", [
    "Coursera is an online education platform that offers classes for students.",
    "We partner with many sub-organizations of large firms.",
    "",
])
def test_no_parent_named_reads_as_nothing(text):
    assert pp.parent_organization(text) == ""


def test_the_pattern_is_narrow_on_purpose():
    """"acquired by" and "a Meta company" appear in prose about customers and
    investors as often as about the employer, so neither is read."""
    assert pp.parent_organization("Acme was acquired by Globex in 2024.") == ""
    assert pp.parent_organization("Acme, a Meta company, is hiring.") == ""


# --- the signal -------------------------------------------------------------

def _row(name, parent=None, slug="a"):
    return {"company_name": name, "parent_company": parent,
            "role_title": "Senior Product Manager, Monetization",
            "location": "Remote", "url": f"https://jobright.ai/jobs/info/{slug}"}


def test_a_parent_relation_links_two_names():
    assert db.same_company_signals(_row("Udemy", "Coursera"),
                                   _row("Coursera", slug="b")) >= 3


def test_it_links_in_either_direction():
    assert db.same_company_signals(_row("Coursera", slug="b"),
                                   _row("Udemy", "Coursera")) >= 3


def test_without_the_parent_there_is_no_link_at_all():
    """The state before this change, and the reason the pair was invisible."""
    assert db.same_company_signals(_row("Udemy"), _row("Coursera", slug="b")) == 0


def test_an_unrelated_parent_does_not_link():
    assert db.same_company_signals(_row("Udemy", "Globex"),
                                   _row("Coursera", slug="b")) == 0


def test_the_parent_name_is_canonicalised_before_comparing():
    """"Coursera, Inc." and "Coursera" are one company."""
    assert db.same_company_signals(_row("Udemy", "Coursera, Inc."),
                                   _row("Coursera", slug="b")) >= 3


def test_a_name_prefix_link_still_works_without_a_parent():
    assert db.same_company_signals(
        _row("Vitalize"), _row("Vitalize Care", slug="b")) >= 2


def test_the_column_exists_after_migration(tmp_path, monkeypatch):
    import sqlite3
    path = tmp_path / "t.db"
    monkeypatch.setattr(db, "DB_PATH", str(path))
    db.init_db()
    cols = {r[1] for r in sqlite3.connect(path).execute("pragma table_info(job_matches)")}
    assert "parent_company" in cols


# --- the enricher stores it alongside the body ------------------------------

def test_main_stores_the_parent_with_the_body(tmp_path, monkeypatch):
    """End to end, because the body write is a tuple whose shape has two
    consumers — and changing it broke the second one, which only an existing
    test caught."""
    import sqlite3

    import config_loader
    import database
    import enrich_sponsorship as es

    path = tmp_path / "t.db"
    monkeypatch.setattr(database, "DB_PATH", path)
    database.init_db()
    monkeypatch.setattr(es, "DB", path)

    body = ("Senior Product Manager, Monetization. " * 12
            + "Company Overview. Udemy is an online learning platform. "
            + "It is a sub-organization of Coursera. It was founded in 2010.")
    con = sqlite3.connect(str(path))
    con.execute("INSERT INTO job_matches (company_name, role_title, url, status) "
                "VALUES ('Udemy','Senior Product Manager, Monetization','u1','')")
    con.commit()
    con.close()

    monkeypatch.setattr(es, "_TEXT_SOURCES", (lambda url: ("fake-api", body),))
    monkeypatch.setattr(es.requests, "get",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("fetched")))
    monkeypatch.setattr(config_loader, "load_config",
                        lambda *a, **k: {"targets": {"require_visa_sponsorship": True}})
    monkeypatch.setattr(es, "load_config",
                        lambda *a, **k: {"targets": {"require_visa_sponsorship": True}})
    es.main([])

    con = sqlite3.connect(str(path))
    con.row_factory = sqlite3.Row
    row = dict(con.execute("SELECT * FROM job_matches WHERE url='u1'").fetchone())
    con.close()
    assert row["parent_company"] == "Coursera"
    assert "Monetization" in row["description_text"]


def test_a_posting_that_names_no_parent_leaves_the_column_alone(tmp_path, monkeypatch):
    import sqlite3

    import config_loader
    import database
    import enrich_sponsorship as es

    path = tmp_path / "t.db"
    monkeypatch.setattr(database, "DB_PATH", path)
    database.init_db()
    monkeypatch.setattr(es, "DB", path)
    con = sqlite3.connect(str(path))
    con.execute("INSERT INTO job_matches (company_name, role_title, url, status, "
                "parent_company) VALUES ('Acme','Senior Product Manager','u1','','Globex')")
    con.commit()
    con.close()

    monkeypatch.setattr(es, "_TEXT_SOURCES",
                        (lambda url: ("fake-api", "Own the roadmap. " * 40),))
    monkeypatch.setattr(es.requests, "get",
                        lambda *a, **k: (_ for _ in ()).throw(AssertionError("fetched")))
    monkeypatch.setattr(es, "load_config",
                        lambda *a, **k: {"targets": {"require_visa_sponsorship": True}})
    es.main([])

    con = sqlite3.connect(str(path))
    got = con.execute("SELECT parent_company FROM job_matches WHERE url='u1'").fetchone()[0]
    con.close()
    assert got == "Globex", "a silent posting must not erase a parent already known"
