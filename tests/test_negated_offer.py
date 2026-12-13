# -*- coding: utf-8 -*-
"""An offer pattern with a negation in front of it is a refusal.

`classify` matches the offer list before the refusal list, deliberately: it is
what keeps Anthropic's "we aren't able to sponsor every role" hedge from reading
as a refusal. That ordering made every negated offer a false positive, and the
refusals that happened to work did so by luck — "unable to sponsor" and "will not
sponsor" simply do not match any offer pattern.
"""

from __future__ import annotations

import pytest

import enrich_sponsorship as es

REFUSALS = [
    # Roblox, the row that exposed it: read as OFFERED before this.
    "Roblox is not able to sponsor or take over sponsorship of an employment "
    "visa at this time for this role.",
    "We are not able to sponsor visas for this role.",
    "We are not able to offer visa sponsorship for this position.",
    # Document level, which is the dangerous one: a `_DOC_OFFER` match overrides
    # every refusal sentence in the body.
    "There is no visa sponsorship available for this position.",
    "Unfortunately no green card sponsorship available.",
    # These already worked, and must keep working.
    "At this time we are unable to sponsor candidates.",
    "We will not sponsor applicants for work visas.",
    "Visa Sponsorship Not Available",
    "Visa sponsorship through PayPal is not available for this position.",
    "This position is not eligible for immigration sponsorship.",
]

OFFERS = [
    "Visa sponsorship: We do sponsor visas!",
    "Visa Sponsorship Available",
    "We offer visa sponsorship.",
    "We are willing to sponsor the right candidate.",
    # The negation belongs to a different sentence and must not carry over.
    "We do not require a degree. We do sponsor visas.",
    "No prior experience is required; sponsorship is available.",
]


@pytest.mark.parametrize("text", REFUSALS)
def test_a_negated_offer_is_a_refusal(text):
    assert es.classify(text)[0] == es.REFUSED, es.classify(text)


@pytest.mark.parametrize("text", OFFERS)
def test_a_real_offer_still_reads_as_an_offer(text):
    assert es.classify(text)[0] == es.OFFERED, es.classify(text)


def test_the_hedge_still_reads_as_an_offer():
    """The reason offers are matched first in the first place."""
    body = ("Visa sponsorship: We do sponsor visas! That said, we aren't able to "
            "successfully sponsor visas for every role and every candidate.")
    assert es.classify(body)[0] == es.OFFERED


def test_a_negation_more_than_a_sentence_away_does_not_reach(monkeypatch):
    body = ("We cannot consider agency submissions. " * 2) + "Sponsorship is available."
    assert es.classify(body)[0] == es.OFFERED


def test_the_aggregator_claim_is_still_neither():
    claim = ("Acme has a track record of offering H1B sponsorships, with 16 in 2026, "
             "2 in 2025. Please note that this does not guarantee sponsorship for "
             "this specific role.")
    assert es.classify(claim)[0] is None


# --- the verbless offer -----------------------------------------------------

def test_a_benefits_bullet_with_no_verb_is_an_offer():
    """David AI's wording, read as silence at an employer holding three
    applications."""
    bullet = ("Visa sponsorship for international candidates across several visa "
              "types, including H-1B transfers, H-1B1, O-1, E-3, and TN")
    assert es.classify(bullet)[0] == es.OFFERED


def test_the_same_shape_negated_is_still_a_refusal():
    assert es.classify(
        "No visa sponsorship for international candidates.")[0] == es.REFUSED


def test_a_topic_heading_is_not_an_offer():
    """"Company H1B Sponsorship" as a section title says nothing."""
    assert es.classify("Company H1B Sponsorship")[0] is None
