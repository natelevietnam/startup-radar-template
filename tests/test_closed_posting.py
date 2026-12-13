# -*- coding: utf-8 -*-
"""Recognising a page that says the posting has closed.

Twelve rows across the 7, 9 and 11 December cut-list screens were closed
postings that the pruner kept and the enricher reported as a failed read. Two
wordings were missing and one class of page could never match: a board that
renders a curly apostrophe.
"""

from __future__ import annotations

import enrich_sponsorship as es
import posting_page as pp
import prune_dead_jobs as pdj


# --- the wordings that were missing ----------------------------------------

def test_jobright_closed_stub():
    assert pp.closed_marker("This job has closed") == "this job has closed"


def test_thermo_fisher_no_longer_posted():
    page = "We’re sorry; the job you are trying to view is no longer posted."
    assert pp.closed_marker(page) == "no longer posted"


def test_this_job_is_closed():
    assert pp.closed_marker("Sorry, this job is closed.") == "this job is closed"


def test_a_typographic_apostrophe_still_matches():
    """`oops! we can't find` never matched a page rendering the real character."""
    assert pp.closed_marker("Oops! we can’t find that page") == "oops! we can't find"


def test_an_en_dash_still_matches():
    assert pp.closed_marker("404 – Not Found") == "404 - not found"


# --- and the things that must not match ------------------------------------

def test_a_login_wall_is_not_a_dead_posting():
    assert pp.closed_marker("Your session has expired. Please sign in again.") is None


def test_a_live_posting_is_not_a_dead_posting():
    body = ("Senior Product Manager. Responsibilities: own the roadmap. "
            "We are accepting applications on a rolling basis.")
    assert pp.closed_marker(body) is None


def test_fold_leaves_ordinary_text_alone():
    assert pp.fold("Senior Product Manager") == "senior product manager"


# --- the enricher stops calling a closed stub a failed read -----------------

def _resp(text):
    class R:
        status_code = 200
        headers = {"content-type": "text/html; charset=utf-8"}
    R.text = text
    return R()


def test_a_closed_stub_reads_as_closed_not_thin(monkeypatch):
    monkeypatch.setattr(es, "_TEXT_SOURCES", ())
    monkeypatch.setattr(es.requests, "get",
                        lambda *a, **k: _resp("<p>This job has closed</p>"))
    _row, stance, _ev, note, text = es._fetch({"url": "https://jobright.ai/jobs/info/x"})
    assert note == "closed: this job has closed"
    assert stance is None and text == ""


def test_a_genuinely_thin_page_still_reads_as_thin(monkeypatch):
    monkeypatch.setattr(es, "_TEXT_SOURCES", ())
    monkeypatch.setattr(es.requests, "get", lambda *a, **k: _resp("<p>Loading...</p>"))
    _row, _stance, _ev, note, _text = es._fetch({"url": "https://example.com/j/1"})
    assert note.endswith("too thin")


def test_a_full_posting_mentioning_closed_applications_is_not_closed(monkeypatch):
    """The marker is only trusted on a stub. A long posting gets the benefit of
    the doubt, because "applications are now closed" can be about anything."""
    body = ("<p>" + "Own the roadmap for the admin persona. " * 20
            + "Applications are now closed for our winter internship.</p>")
    monkeypatch.setattr(es, "_TEXT_SOURCES", ())
    monkeypatch.setattr(es.requests, "get", lambda *a, **k: _resp(body))
    _row, stance, _ev, _note, text = es._fetch({"url": "https://example.com/j/1"})
    assert len(text) > 400 and stance == es.SILENT


# --- the pruner reads the same list ----------------------------------------

def test_the_pruner_and_the_enricher_share_one_list():
    assert pdj.closed_marker is pp.closed_marker


def test_the_pruner_decodes_before_matching():
    """A charset-less page served as UTF-8 must still match its own marker."""
    sentence = "We’re sorry; the job you are trying to view is no longer posted."

    class R:
        headers = {"content-type": "text/html"}
        apparent_encoding = "utf-8"
        status_code = 200

        def __init__(self):
            self._b = sentence.encode("utf-8")
            self.encoding = "ISO-8859-1"

        @property
        def text(self):
            return self._b.decode(self.encoding, "replace")

    assert pp.closed_marker(pp.decoded_text(R())) == "no longer posted"
