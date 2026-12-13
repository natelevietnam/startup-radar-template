"""An aggregator's H1B filing history is not the employer's offer.

Jobright appends a block of its own to every posting it republishes:

    Company H1B Sponsorship. Venmo has a track record of offering H1B
    sponsorships, with 1192 in 2026, 1113 in 2025, 913 in 2024 ... Please note
    that this does not guarantee sponsorship for this specific position.

That sentence was in `_DOC_OFFER`, the list whose matches override every
refusal sentence in the same body. Two things followed. The lens paid
`visa_points_positive` to rows nobody had checked — 168 of the board's 187
`offered` verdicts came from this one pattern, against 19 that were an
employer's own words — and a real refusal inside a Jobright body could not be
read at all, because the document-level match won first.

The second half is what this test is really for: the Venmo row and the PayPal
row below are two reqs at one company, and the aggregator claimed the track
record while the employer wrote the refusal.
"""

from __future__ import annotations

import enrich_sponsorship as es


JOBRIGHT_BLOCK = (
    "Company Overview. Venmo is a mobile app that lets you move money between "
    "friends for a variety of services. It is a sub-organization of PayPal. "
    "Company H1B Sponsorship. Venmo has a track record of offering H1B "
    "sponsorships, with 1192 in 2026, 1113 in 2025, 913 in 2024, 775 in 2023. "
    "Please note that this does not guarantee sponsorship for this specific "
    "position."
)

EMPLOYER_REFUSAL = (
    "Subsidiary: Venmo Travel Percent: 0 Visa Sponsorship through PayPal is "
    "not available for this position now or any time in the future."
)


def test_aggregator_filing_history_is_not_an_offer():
    stance, evidence = es.classify(JOBRIGHT_BLOCK)
    assert stance == es.SILENT or stance is None, f"read as {stance!r}"
    assert stance != es.OFFERED, "an aggregator's H1B history is not an offer"
    assert not evidence, "nothing to quote: the employer said nothing"


def test_aggregator_claim_does_not_mask_the_employer_refusal():
    """The whole point: both sentences in one body still reads as refused."""
    stance, evidence = es.classify(JOBRIGHT_BLOCK + " " + EMPLOYER_REFUSAL)
    assert stance == es.REFUSED, f"read as {stance!r}"
    assert "not available for this position" in evidence

    # and in the other order, since a document-level match ignores position
    stance, _ = es.classify(EMPLOYER_REFUSAL + " " + JOBRIGHT_BLOCK)
    assert stance == es.REFUSED, f"read as {stance!r} with the refusal first"


def test_the_pattern_is_gone_from_the_document_level_list():
    joined = " ".join(es._DOC_OFFER)
    assert "track record" not in joined
    assert "h1b" not in joined.lower()


def test_a_real_document_level_offer_still_wins():
    """Anthropic's hedge must still read as an offer, not a refusal."""
    body = ("Visa sponsorship: We do sponsor visas! However, we aren't able to "
            "successfully sponsor visas for every role and every candidate.")
    stance, _ = es.classify(body)
    assert stance == es.OFFERED
