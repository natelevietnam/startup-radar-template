# -*- coding: utf-8 -*-
"""Shapes of a stated experience bar, taken from real postings.

Five apparent over-cap bars across the December cut-list screens turned out not
to be bars at all. Three of the five the parser already handled. These pin all
five, so a later change cannot quietly reintroduce one, and fix the two it got
wrong.
"""

from __future__ import annotations

import pytest

import enrich_experience as ee


def prod(text: str):
    return ee.extract(text)[0]


# --- the two it got wrong ---------------------------------------------------

def test_the_lower_degree_branch_is_the_bar():
    """Expedia. The master's branch does not repeat the phrase, so the product
    matcher only ever saw the eight — a cut on a bar that is really six."""
    assert prod("Bachelor's degree with 8+ years of industry product management "
                "experience, or a master's degree with 6+ years.") == 6


def test_a_branch_that_repeats_the_phrase_already_worked():
    assert prod("Bachelor's degree with 8+ years of industry product management "
                "experience, or a master's degree with 6+ years of industry "
                "product management experience.") == 6


def test_a_bar_written_in_words():
    """Novant Health. A digits-only pattern cannot see this at all."""
    assert prod("Minimum two years Technology Product Management.") == 2


def test_plain_product_experience_is_a_product_bar():
    """Charles Schwab states a total-experience bar and a product one; the
    product one is lower and is the one that matters."""
    assert prod("Required Qualifications: 7-10+ years of professional IT or "
                "Product development experience. 5+ years of direct product "
                "experience.") == 5


# --- the three it already handled, pinned -----------------------------------

def test_a_preferred_bar_is_not_the_bar():
    """Anthropic. Cutting this row would have been the worst error of the week:
    an API and model-launch brief at an employer holding nine applications."""
    assert prod("Minimum qualifications: Have owned a developer platform or API "
                "product end to end. Preferred qualifications: 8+ years of "
                "product management experience.") is None


def test_an_either_or_domain_bar_is_not_a_product_bar():
    """Amplify. "product development" is not a product-practitioner phrase."""
    assert prod("8+ years of experience with curriculum, product development, "
                "or district leadership in 6-12 mathematics.") is None


def test_a_company_age_is_not_a_bar():
    assert prod("PayPal has been revolutionizing commerce globally for more than "
                "25 years. We are seeking a seasoned product manager.") is None


# --- and the ordinary case keeps working ------------------------------------

def test_a_plain_bar_is_read():
    assert prod("Requirements: 8+ years of product management experience.") == 8


def test_a_range_means_its_lower_bound():
    assert prod("3-5+ years of product management experience.") == 3


@pytest.mark.parametrize("word,expected", list(ee._WORD_NUM.items()))
def test_every_spelled_number_converts(word, expected):
    assert ee._as_years(word) == expected


def test_a_non_number_converts_to_nothing():
    assert ee._as_years("several") is None
    assert ee._as_years("") is None


def test_an_unrelated_or_later_in_the_posting_cannot_pull_the_bar_down():
    """The branch is only looked for just after the product phrase."""
    text = ("8+ years of product management experience. " + "Filler. " * 40
            + "Or a master's degree with 2 years of something else.")
    assert prod(text) == 8


def test_a_higher_branch_does_not_raise_the_bar():
    assert prod("Bachelor's degree with 5+ years of product management "
                "experience, or a master's degree with 9+ years.") == 5


# --- the stored body is read before the network -----------------------------

def test_a_stored_body_is_used_instead_of_a_fetch(monkeypatch):
    """`enrich_sponsorship` stores every posting it reads, through a reader chain
    that asks the ATS API first. That text is both free and better than a bare
    fetch of the page."""
    def _boom(*a, **k):
        raise AssertionError("fetched a posting whose body was already stored")

    monkeypatch.setattr(ee.requests, "get", _boom)
    body = "Filler. " * 60 + "Requirements: 8+ years of product management experience."
    row = {"url": "https://example.com/j/1", "description_text": body}
    _row, years, _evidence, note = ee._fetch(row)
    assert years == 8 and note == "stored"


def test_a_thin_stored_body_still_goes_to_the_network(monkeypatch):
    class Resp:
        status_code = 200
        text = "Requirements: 6+ years of product management experience."

    monkeypatch.setattr(ee.requests, "get", lambda *a, **k: Resp())
    _row, years, _evidence, note = ee._fetch(
        {"url": "https://example.com/j/1", "description_text": "Loading..."})
    assert years == 6 and note == "ok"


def test_no_stored_body_at_all_still_goes_to_the_network(monkeypatch):
    class Resp:
        status_code = 200
        text = "Requirements: 7+ years of product management experience."

    monkeypatch.setattr(ee.requests, "get", lambda *a, **k: Resp())
    _row, years, _evidence, note = ee._fetch({"url": "https://example.com/j/1"})
    assert years == 7 and note == "ok"


def test_a_stored_body_with_no_requirement_is_reported_as_such(monkeypatch):
    def _boom(*a, **k):
        raise AssertionError("fetched after reading the stored body")

    monkeypatch.setattr(ee.requests, "get", _boom)
    row = {"url": "https://example.com/j/1",
           "description_text": "Own the roadmap and ship it. " * 30}
    _row, years, _evidence, note = ee._fetch(row)
    assert years is None and note == "stored, no requirement found"
