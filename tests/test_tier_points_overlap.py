# -*- coding: utf-8 -*-
"""A title must not decide the ranking on its own.

With `tier_points.tier_1` at 40 the two score populations on the board did not
overlap: across 374 undecided rows, nothing without a taxonomy title had scored
above 35 and nothing with tier 1 had scored below 45. A tier-1 title therefore
outranked every other row whatever its posting said — the opposite of what the
description signals are documented to be for, "how a mislabelled posting gets
caught".
"""

from __future__ import annotations

import job_lens
from config_loader import load_config


def _cfg():
    return (load_config().get("job_matching") or {})


def test_a_tier_one_title_cannot_outscore_every_signal_by_itself():
    """The invariant. A tier bonus above the signal ceiling means a title is
    not one input among several, it is the answer."""
    cfg = _cfg()
    tier_1 = int((cfg.get("tier_points") or {}).get("tier_1", 0))
    assert tier_1 <= 35, (
        "a tier-1 title is worth more than the most a posting body can earn, "
        "so description signals can never overturn a title classification")


def test_tier_one_is_still_worth_substantially_more_than_tier_three():
    points = _cfg().get("tier_points") or {}
    assert int(points["tier_1"]) >= 3 * int(points["tier_3"])


def test_the_tier_bonus_is_still_the_largest_single_component():
    """Lowering it must not make the title irrelevant either."""
    cfg = _cfg()
    tier_1 = int((cfg.get("tier_points") or {}).get("tier_1", 0))
    assert tier_1 >= 25


def test_a_tier_one_row_still_scores_above_a_bare_row():
    """Nothing here demotes a tier-1 title below an unsignalled posting."""
    cfg = _cfg()
    tiered = job_lens.score_posting(
        {"role_title": "Forward Deployed Product Manager", "location": "Remote",
         "description_text": ""}, cfg)
    bare = job_lens.score_posting(
        {"role_title": "Operations Associate", "location": "Remote",
         "description_text": ""}, cfg)
    assert tiered.score > bare.score
