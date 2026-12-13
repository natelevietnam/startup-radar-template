# -*- coding: utf-8 -*-
"""Stamping the rows a board poll re-saw.

`last_seen_at` has been declared since the board columns landed and nothing ever
wrote to it — 0 of 2,337 rows — which left its documented purpose unserved. A
poll is the only thing that knows a posting is still on its board, and
`insert_job_matches` cannot record it: that function skips a row already stored,
which is precisely the row whose continued presence is the news.
"""

from __future__ import annotations

import sqlite3

import pytest

import database as db


@pytest.fixture()
def seeded(tmp_path, monkeypatch):
    path = tmp_path / "t.db"
    monkeypatch.setattr(db, "DB_PATH", path)
    db.init_db()
    con = sqlite3.connect(str(path))
    con.executemany(
        "INSERT INTO job_matches (company_name, role_title, url, status, "
        "provider, provider_job_id) VALUES (?,?,?,?,?,?)",
        [("Acme", "Senior Product Manager", "https://boards.greenhouse.io/acme/jobs/1",
          "", "greenhouse", "1"),
         ("Globex", "Product Manager", "https://jobs.ashbyhq.com/globex/abc", "",
          "ashby", "abc"),
         ("Initech", "Staff Product Manager", "https://boards.greenhouse.io/initech/jobs/9",
          "Applied", None, None)])
    con.commit()
    con.close()
    return path


def seen_at(path, company):
    con = sqlite3.connect(str(path))
    try:
        return con.execute("SELECT last_seen_at FROM job_matches WHERE company_name = ?",
                           (company,)).fetchone()[0]
    finally:
        con.close()


def test_nothing_is_stamped_before_a_poll(seeded):
    assert seen_at(seeded, "Acme") is None


def test_a_poll_stamps_the_row_it_re_saw(seeded):
    n = db.mark_seen([{"company_name": "Acme", "provider": "greenhouse",
                       "provider_job_id": "1", "url": "x"}], when="2026-12-13 09:00:00")
    assert n == 1
    assert seen_at(seeded, "Acme") == "2026-12-13 09:00:00"
    assert seen_at(seeded, "Globex") is None


def test_the_board_identity_is_matched_whatever_the_url_says(seeded):
    """A board re-publishing a req under a new slug is still the same req."""
    db.mark_seen([{"provider": "greenhouse", "provider_job_id": "1",
                   "url": "https://acme.com/careers/brand-new-slug"}],
                 when="2026-12-13 09:00:00")
    assert seen_at(seeded, "Acme") == "2026-12-13 09:00:00"


def test_a_row_without_board_fields_is_matched_by_url(seeded):
    """Initech arrived from a feed, so it has no provider id of its own."""
    db.mark_seen([{"url": "https://boards.greenhouse.io/initech/jobs/9"}],
                 when="2026-12-13 10:00:00")
    assert seen_at(seeded, "Initech") == "2026-12-13 10:00:00"


def test_a_decided_row_is_stamped_too(seeded):
    """Whether the posting is open is a fact about the posting, not about the
    decision — and prune_dead_jobs reads it for every row."""
    db.mark_seen([{"url": "https://boards.greenhouse.io/initech/jobs/9"}],
                 when="2026-12-13 10:00:00")
    assert seen_at(seeded, "Initech") is not None


def test_a_posting_the_board_no_longer_lists_is_left_alone(seeded):
    db.mark_seen([{"provider": "greenhouse", "provider_job_id": "1", "url": "x"}],
                 when="2026-12-13 09:00:00")
    assert seen_at(seeded, "Globex") is None


def test_a_second_poll_moves_the_stamp_forward(seeded):
    row = [{"provider": "greenhouse", "provider_job_id": "1", "url": "x"}]
    db.mark_seen(row, when="2026-12-13 09:00:00")
    db.mark_seen(row, when="2026-12-14 09:00:00")
    assert seen_at(seeded, "Acme") == "2026-12-14 09:00:00"


def test_an_empty_poll_writes_nothing(seeded):
    assert db.mark_seen([]) == 0


def test_rows_with_no_identity_at_all_write_nothing(seeded):
    assert db.mark_seen([{"company_name": "Acme"}]) == 0


def test_a_jobmatch_object_is_skipped(seeded):
    """JobMatch carries no board fields; only dict rows come from a poll."""
    from models import JobMatch
    assert db.mark_seen([JobMatch(company_name="Acme", role_title="x", url="y")]) == 0


def test_a_large_poll_is_chunked(seeded):
    """SQLite caps variables per statement; 400 pairs is 800 of them."""
    rows = [{"provider": "greenhouse", "provider_job_id": str(i), "url": ""}
            for i in range(900)]
    rows.append({"provider": "greenhouse", "provider_job_id": "1", "url": ""})
    assert db.mark_seen(rows, when="2026-12-13 11:00:00") == 1
    assert seen_at(seeded, "Acme") == "2026-12-13 11:00:00"


# --- and the sweep reads it -------------------------------------------------

def test_the_sweep_skips_a_posting_a_poll_just_saw(seeded, monkeypatch, capsys):
    """The column's documented purpose: a board that still lists the req has
    answered the question more authoritatively than a fetch of the page can."""
    import prune_dead_jobs as pdj

    db.mark_seen([{"provider": "greenhouse", "provider_job_id": "1", "url": ""}])
    monkeypatch.setattr(pdj, "_db_path", lambda: str(seeded))

    asked = []

    def _classify(row):
        asked.append(row["id"])
        return row, False, "HTTP 200"

    monkeypatch.setattr(pdj, "_classify", _classify)
    pdj.main(dry_run=True)
    out = capsys.readouterr().out
    acme = sqlite3.connect(str(seeded)).execute(
        "SELECT id FROM job_matches WHERE company_name='Acme'").fetchone()[0]
    assert acme not in asked, "fetched a posting a poll had just confirmed"
    assert "1 skipped" in out


def test_a_stale_stamp_does_not_excuse_a_posting(seeded, monkeypatch):
    import prune_dead_jobs as pdj

    db.mark_seen([{"provider": "greenhouse", "provider_job_id": "1", "url": ""}],
                 when="2026-11-01 09:00:00")
    monkeypatch.setattr(pdj, "_db_path", lambda: str(seeded))
    asked = []
    monkeypatch.setattr(pdj, "_classify",
                        lambda row: (asked.append(row["id"]), (row, False, "HTTP 200"))[1])
    pdj.main(dry_run=True)
    acme = sqlite3.connect(str(seeded)).execute(
        "SELECT id FROM job_matches WHERE company_name='Acme'").fetchone()[0]
    assert acme in asked, "a stamp from six weeks ago is not evidence the req is open"
