# -*- coding: utf-8 -*-
"""Readers for the three blobs a page carries that `_strip_html` deletes.

Each is a board whose posting text never survived the whole-page strip, found by
reading postings by hand across the December cut-list screens. All three take
HTML `_fetch` already holds, so none of them costs a request.
"""

from __future__ import annotations

import json

import enrich_sponsorship as es

LONG = "Own the roadmap for the admin persona and ship it. " * 12


# --- __NEXT_DATA__ ----------------------------------------------------------

def test_next_data_description():
    page = ('<script id="__NEXT_DATA__" type="application/json">%s</script>'
            % json.dumps({"props": {"pageProps": {"job": {"description": LONG}}}}))
    via, text = es._text_next_data(page)
    assert via == "next-data"
    assert text.startswith("Own the roadmap")


def test_next_data_takes_the_longest_candidate():
    page = ('<script id="__NEXT_DATA__">%s</script>'
            % json.dumps({"a": {"description": "Apply now"},
                          "b": {"jobDescription": LONG}}))
    assert es._text_next_data(page)[1].startswith("Own the roadmap")


def test_next_data_strips_markup():
    page = ('<script id="__NEXT_DATA__">%s</script>'
            % json.dumps({"description": "<p>" + LONG + "</p>"}))
    assert "<p>" not in es._text_next_data(page)[1]


def test_next_data_malformed_reads_as_nothing():
    assert es._text_next_data('<script id="__NEXT_DATA__">{oops</script>') is None


def test_no_next_data_reads_as_nothing():
    assert es._text_next_data("<html><body>hi</body></html>") is None


# --- phApp.ddo --------------------------------------------------------------

def test_phenom_ddo():
    blob = json.dumps({"jobDetail": {"data": {"job": {"description": LONG}}}})
    page = "<script>phApp.ddo = %s; phApp.sessionParams = {};</script>" % blob
    via, text = es._text_phenom(page)
    assert via == "phenom-ddo"
    assert text.startswith("Own the roadmap")


def test_phenom_terminated_by_the_end_of_the_script():
    blob = json.dumps({"job": {"description": LONG}})
    page = "<script>phApp.ddo = %s;</script>" % blob
    assert es._text_phenom(page) is not None


def test_a_page_without_the_global_reads_as_nothing():
    assert es._text_phenom("<script>var x = {description: 1};</script>") is None


def test_phenom_malformed_reads_as_nothing():
    assert es._text_phenom("<script>phApp.ddo = {not json;</script>") is None


# --- LinkedIn ---------------------------------------------------------------

def test_linkedin_markup_div():
    page = ('<section><div class="description__text show-more-less-html__markup '
            'relative overflow-hidden"><p>' + LONG + "</p></div></section>")
    via, text = es._text_linkedin(page)
    assert via == "linkedin-markup"
    assert text.startswith("Own the roadmap")
    assert "<p>" not in text


def test_a_linkedin_page_without_the_div_reads_as_nothing():
    assert es._text_linkedin('<div class="jobs-box">nothing here</div>') is None


# --- ordering and integration ----------------------------------------------

def _resp(text):
    class R:
        status_code = 200
        headers = {"content-type": "text/html; charset=utf-8"}
    R.text = text
    return R()


def test_structured_data_wins_over_a_vendor_blob(monkeypatch):
    """JSON-LD is a standard; the others are one vendor's private shape each."""
    page = ('<script type="application/ld+json">%s</script>'
            '<script id="__NEXT_DATA__">%s</script>'
            % (json.dumps({"@type": "JobPosting", "description": LONG + "from ld."}),
               json.dumps({"description": LONG + "from next."})))
    monkeypatch.setattr(es, "_TEXT_SOURCES", ())
    monkeypatch.setattr(es.requests, "get", lambda *a, **k: _resp(page))
    _row, _stance, _ev, via, text = es._fetch({"url": "https://example.com/j/1"})
    assert via == "ld+json" and text.endswith("from ld.")


def test_a_thin_blob_falls_through_to_the_next_reader(monkeypatch):
    """A 20-character `__NEXT_DATA__` description must not beat the real page."""
    page = ('<script id="__NEXT_DATA__">%s</script><body><p>%s</p></body>'
            % (json.dumps({"description": "Apply now"}), LONG))
    monkeypatch.setattr(es, "_TEXT_SOURCES", ())
    monkeypatch.setattr(es.requests, "get", lambda *a, **k: _resp(page))
    _row, _stance, _ev, via, text = es._fetch({"url": "https://example.com/j/1"})
    assert via == "html" and "Own the roadmap" in text


def test_a_linkedin_page_reads_end_to_end(monkeypatch):
    """The shape that was called unreadable for weeks: no JSON-LD anywhere."""
    page = ('<div class="show-more-less-html__markup"><p>' + LONG
            + " Visa sponsorship is not available for this position.</p></div>")
    monkeypatch.setattr(es, "_TEXT_SOURCES", ())
    monkeypatch.setattr(es.requests, "get", lambda *a, **k: _resp(page))
    _row, stance, evidence, via, _text = es._fetch(
        {"url": "https://www.linkedin.com/jobs/view/4476117960/"})
    assert via == "linkedin-markup"
    assert stance == es.REFUSED and "not available" in evidence
