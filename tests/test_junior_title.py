# -*- coding: utf-8 -*-
"""A junior title is below the level bar, and a numbered one is not.

"Junior Product Manager" scored the full 25/25 as "Product Manager — exactly the
stated target", because `_ROLE_JUNIOR` listed "associate" and "graduate" but not
"junior", "jr", "entry level" or "grad". The disqualifying shapes are tested
before the ideal ones, so the words only had to be present to work.
"""

from __future__ import annotations

import pytest

import fit_criteria as fc

JUNIOR = [
    "Junior Product Manager",
    "Jr. Product Manager",
    "Jr Product Manager, Growth",
    "Entry Level Product Manager",
    "Entry-Level Product Manager",
    "Product Manager, University Grad",
    "Associate Product Manager",
    "Product Manager Intern",
]

NOT_JUNIOR = [
    "Product Manager",
    "Senior Product Manager",
    "Sr. Product Manager, Payments",
    # The board's own record: 14 rows carry a numbered level and nine are
    # applications, at Google, YouTube and Amazon. PM II is a mid-level IC seat,
    # and demoting it would be scoring a title convention rather than a level.
    "Product Manager I, Ads",
    "Product Manager II, Trust & Safety Tools",
    "Senior Product Manager I, Data Setup",
]


@pytest.mark.parametrize("title", JUNIOR)
def test_a_junior_title_scores_as_junior(title):
    part = fc.role_points(title, {})
    assert part.points == fc._ROLE_POINTS["junior"], part.reason
    assert "below your level" in part.reason


@pytest.mark.parametrize("title", NOT_JUNIOR)
def test_a_target_title_is_untouched(title):
    part = fc.role_points(title, {})
    assert part.points == fc.MAX_ROLE, part.reason


def test_the_level_word_still_beats_the_title_match():
    """The ordering this depends on: "Junior Product Manager" contains
    "product manager", and the junior check runs first."""
    assert fc.role_points("Junior Product Manager", {}).points < \
        fc.role_points("Product Manager", {}).points


def test_a_manager_level_title_still_outranks_the_junior_check():
    part = fc.role_points("Director of Product Management", {})
    assert part.points == fc._ROLE_POINTS["manager_level"]


def test_the_vocabulary_is_still_configurable():
    """A caller's own list replaces the default, which is how this is tuned."""
    cfg = {"fit_ranking": {"role_junior": ["bottle washer"]}}
    assert fc.role_points("Junior Product Manager", cfg).points == fc.MAX_ROLE
    assert fc.role_points("Bottle Washer", cfg).points == fc._ROLE_POINTS["junior"]
