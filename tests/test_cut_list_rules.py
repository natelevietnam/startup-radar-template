"""The retired `level` bucket stays retired.

Written the day the rule was learned (2026-12-07), because the screen that has
to obey it is rebuilt from scratch every round and has lost its own scripts
four times. If someone revives the bucket, this fails rather than another five
rows reaching him as cuts.
"""

from __future__ import annotations

import pytest

import cut_list_rules as rules


def test_level_is_retired():
    assert "level" in rules.RETIRED_BUCKETS


def test_a_level_cut_is_refused_and_says_why():
    bad = rules.violations([{"id": 3047, "bucket": "level"}])
    assert len(bad) == 1
    assert "3047" in bad[0]
    assert "soft_years_experience" in bad[0]
    with pytest.raises(AssertionError) as err:
        rules.check([{"id": 3047, "bucket": "level"}])
    assert "retired" in str(err.value)


def test_the_five_rows_that_taught_the_rule_would_all_be_refused():
    restored = (3015, 3022, 3036, 3047, 3096)
    bad = rules.violations([{"id": i, "bucket": "level"} for i in restored])
    assert len(bad) == len(restored)


def test_every_other_bucket_still_passes():
    buckets = ("years", "sponsor", "gone", "dup", "notrole", "notpm",
               "device", "location", "surface", "industry")
    cuts = [{"id": 1000 + n, "bucket": b} for n, b in enumerate(buckets)]
    assert rules.violations(cuts) == []
    rules.check(cuts)


def test_the_band_floor_comes_from_config():
    floor = rules.band_floor()
    assert isinstance(floor, int) and floor > 0
    cap = (rules.load_config().get("targets", {}) or {}).get("max_years_experience")
    assert floor <= cap, "the floor this rule protects must sit under the cap"


# --- settled lines ----------------------------------------------------------

def test_the_consultancy_line_is_settled():
    assert "consultancy" in rules.SETTLED_LINES
    assert "2026-12-13" in rules.SETTLED_LINES["consultancy"]


def test_a_settled_line_may_not_carry_a_judgement_mark():
    bad = rules.violations(
        [{"id": 3197, "bucket": "surface", "line": "consultancy", "judgment": 1}])
    assert len(bad) == 1
    assert "must not carry a judgement mark" in bad[0]
    assert "3197" in bad[0]


def test_a_settled_line_unmarked_is_fine():
    assert rules.violations(
        [{"id": 3198, "bucket": "surface", "line": "consultancy", "judgment": 0}]) == []


def test_a_line_a_round_invented_is_refused():
    """The record settles a line; a round does not get to declare one."""
    bad = rules.violations(
        [{"id": 1, "bucket": "surface", "line": "vibes", "judgment": 0}])
    assert len(bad) == 1 and "not a settled line" in bad[0]


def test_an_unmarked_cut_with_no_line_is_still_fine():
    """Most cuts name no line at all, and the key is optional."""
    assert rules.violations([{"id": 1, "bucket": "surface"}]) == []


def test_a_marked_cut_with_no_line_is_still_fine():
    """A genuine judgement call is exactly what the mark is for."""
    assert rules.violations(
        [{"id": 1, "bucket": "surface", "judgment": 1}]) == []


def test_check_raises_on_a_marked_settled_line():
    with pytest.raises(AssertionError, match="judgement mark"):
        rules.check(
            [{"id": 3197, "bucket": "surface", "line": "consultancy", "judgment": 1}])


# --- an AI Product Manager title needs a second objection (2026-12-16) -----
#
# He kept 3237 BCG X, cut unmarked on the settled consultancy line, and said
# the title made it eligible. He took 3252 Infinite Computer Solutions in the
# same review, so the title is not a blanket exemption: it raises the bar from
# one objection to two.
def test_the_title_bcg_x_was_kept_on_is_protected():
    assert rules.protected_title("Senior AI Product Manager, United States - BCG X")
    assert rules.protected_title("AI Product Manager")
    assert rules.protected_title("AI Product Manager (Healthcare of VA / VBA experience)")
    assert rules.protected_title("Legal AI Product Manager II")


def test_an_ordinary_product_title_is_not_protected():
    for role in ("Senior Product Manager", "Technical Product Manager",
                 "Product Manager, Payments", "AI Engineer", "Head of AI", None):
        assert not rules.protected_title(role)


def test_a_settled_line_may_not_cut_an_ai_pm_title_alone():
    bad = rules.violations([{"id": 3237, "bucket": "surface", "line": "consultancy",
                             "role": "Senior AI Product Manager, United States - BCG X"}])
    assert len(bad) == 1
    assert "3237" in bad[0] and "cannot cut it on its own" in bad[0]
    with pytest.raises(AssertionError):
        rules.check([{"id": 3237, "bucket": "surface", "line": "consultancy",
                      "role": "Senior AI Product Manager"}])


def test_a_named_second_objection_lets_the_cut_through():
    # 3252 Infinite: the bar names the craft as interchangeable with a BA's.
    assert rules.violations([{
        "id": 3252, "bucket": "surface", "line": "consultancy",
        "role": "AI Product Manager (Healthcare of VA / VBA experience)",
        "second": '"5+ years of experience as a Business Analyst, Product '
                  'Manager, or similar role" — the bar does not distinguish the craft',
    }]) == []


def test_a_blank_second_objection_does_not_count():
    for blank in ("", "   ", None):
        bad = rules.violations([{"id": 3237, "bucket": "surface", "line": "consultancy",
                                 "role": "AI Product Manager", "second": blank}])
        assert len(bad) == 1, blank


def test_the_exemption_needs_a_settled_line_to_bite():
    # A years cut on the same title is untouched: this rule is about the line.
    assert rules.violations([{"id": 3237, "bucket": "years",
                              "role": "Senior AI Product Manager"}]) == []


def test_an_ordinary_title_on_a_settled_line_still_cuts_unmarked():
    assert rules.violations([{"id": 3250, "bucket": "surface", "line": "consultancy",
                              "role": "Technical Product Manager"}]) == []
