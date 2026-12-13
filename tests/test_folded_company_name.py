# -*- coding: utf-8 -*-
"""A diacritic in a company name made it a different company.

Both `_despace` and `canon_company` squash anything outside [a-z0-9] to nothing,
so "ŌURA" normalised to "ura" against Oura's "oura". Every name comparison in the
module failed on that pair: `_boundary_prefix` both ways, `same_company_signals`,
the decided-job-key set, and so the duplicate sweep never looked at it. Three
rows across two weeks in December were one Oura requisition.
"""

from __future__ import annotations

import pytest

import database as db


def test_a_macron_is_folded():
    assert db.canon_company("ŌURA") == db.canon_company("Oura") == "oura"


def test_a_decision_on_one_spelling_covers_the_other():
    """The payoff. Cutting the ŌURA row did nothing to stop the identically
    titled Oura row reaching the board the next day, because the decided-key set
    held two different keys."""
    assert (db._canon_job_key("ŌURA", "Senior Product Manager, Health Services Experience")
            == db._canon_job_key("Oura", "Senior Product Manager, Health Services Experience"))


@pytest.mark.parametrize("name,expected", [
    ("Nestlé", "nestle"),
    ("Häagen Dazs", "haagen dazs"),
    ("Saïd Partners", "said partners"),
    ("Élan Health", "elan health"),
])
def test_ordinary_accents_fold(name, expected):
    assert db.canon_company(name) == expected


@pytest.mark.parametrize("name,expected", [
    # NFKD does not decompose these: they are their own letters, and folding
    # without the table would drop them and leave "rsted".
    ("Ørsted", "orsted"),
    ("Łukasiewicz", "lukasiewicz"),
    ("Strøm AI", "strom ai"),
])
def test_letters_that_do_not_decompose_are_mapped_not_dropped(name, expected):
    assert db.canon_company(name) == expected


def test_folding_does_not_merge_genuinely_different_names():
    assert db.canon_company("Mercury") != db.canon_company("Mercury Insurance")
    assert db.canon_company("Oura") != db.canon_company("Aura")


def test_an_ascii_name_is_untouched():
    assert db.canon_company("Charles Schwab") == "charles schwab"
    assert db.canon_company("C3.ai") == db.canon_company("C3 AI")


def test_the_slug_link_sees_through_it():
    """Oura's Greenhouse slug is "oura"; the row's name carries the macron."""
    signals = db.same_company_signals(
        {"company_name": "ŌURA", "role_title": "Senior Product Manager, Oura 360",
         "location": "Remote", "url": "https://jobright.ai/jobs/info/x"},
        {"company_name": "Oura", "role_title": "Senior Product Manager, Oura 360",
         "location": "Remote - United States",
         "url": "https://job-boards.greenhouse.io/oura/jobs/4535557009"})
    assert signals >= 2


def test_fold_latin_leaves_plain_text_alone():
    assert db.fold_latin("Senior Product Manager") == "Senior Product Manager"
    assert db.fold_latin("") == ""
    assert db.fold_latin(None) == ""
