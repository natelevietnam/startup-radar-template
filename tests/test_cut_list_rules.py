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
