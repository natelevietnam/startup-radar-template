"""Rules the cut-list screen has to obey, in a place the screen cannot lose.

The screen itself is rebuilt from scratch each round in a scratchpad, and that
scratchpad has been pruned empty four times. Anything the review record has
settled therefore belongs here, imported by the round's verify step, rather
than in a comment in a script that will not exist next week.

One rule so far.

A STATED EXPERIENCE BAR BELOW THE TARGET BAND IS NOT A CUT REASON.

`targets.max_years_experience` and `targets.soft_years_experience` are not
symmetric, and the review record is unambiguous about which way each one cuts:

  above the cap   46 of 46 cuts accepted across every round, including 19 on
                  2026-11-28 and 19 on 2026-12-07 (eight of them Google Senior
                  rows stating "8 years of experience in product management").
                  A bar above the cap is the most reliable cut on the board.

  below the band  2 of 7 accepted on 2026-12-07, and the five he restored were
                  the five whose only objection was the number: 3015 TikTok
                  ("2+ years of experience in Product"), 3022 InComm ("3+
                  years"), 3036 Newfold ("3+ years"), 3047 Pipe ("2-4 years")
                  and 3096 Hyperproof ("3+ years", Product Manager II). Two of
                  those were unmarked clean cuts, which is the first time an
                  unmarked cut came back since 2026-11-11.

The two he did take, 2910 The RealReal and 3102 Google Hiring and Onboarding,
each carried a second objection that stood on its own — a surface he had
already settled by hand at that employer, and internal hiring systems, the
Smartsheet People Systems call. Both were filed under `level` anyway, which is
what this rule corrects: a row whose real objection is the surface should be
cut on the surface, with the number as context, and a row whose only objection
is the number should not be cut at all.

So the `level` bucket is retired. The figure still belongs in the flag, the way
a compensation band does under the older rule ("never cut on comp alone") —
reported, not acted on.
"""

from __future__ import annotations

from config_loader import load_config

# Buckets the screen may no longer publish a cut under, with the reason given
# to whoever trips over it.
RETIRED_BUCKETS = {
    "level": (
        "a stated bar below targets.soft_years_experience is not a cut reason "
        "(5 of 7 restored on 2026-12-07, 2 of them unmarked). Name the figure "
        "in the flag and cut on the independent objection, or let the row stand"
    ),
}


def band_floor(cfg: dict | None = None) -> int | None:
    """The bottom of the target band — the bar this rule is about."""
    targets = (cfg or load_config()).get("targets", {}) or {}
    v = targets.get("soft_years_experience")
    return v if isinstance(v, int) else None


def violations(cuts) -> list[str]:
    """Return one message per cut that breaks a rule here.

    `cuts` is any iterable of mappings carrying at least `id` and `bucket`;
    the round's own row table is passed straight in.
    """
    out = []
    for cut in cuts:
        bucket = str(cut.get("bucket") or "")
        if bucket in RETIRED_BUCKETS:
            out.append("%s: bucket %r is retired — %s" % (
                cut.get("id"), bucket, RETIRED_BUCKETS[bucket]))
    return out


def check(cuts) -> None:
    """Raise if any cut breaks a rule. Called by the round's verify step."""
    bad = violations(cuts)
    if bad:
        raise AssertionError("cut list rules broken:\n  " + "\n  ".join(bad))
