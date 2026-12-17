"""What a fetched posting page tells you, before anyone reads the posting.

Two modules fetch the same pages for different reasons — `enrich_sponsorship`
wants the body, `prune_dead_jobs` wants to know whether the req is gone — and
both need the same two primitives first: decode the bytes correctly, and
recognise a page that says the posting has closed. Neither can own them without
importing the other, so they live here.
"""

from __future__ import annotations

import html
import re

# --- decoding ---------------------------------------------------------------


def decoded_text(resp) -> str:
    """The response body, decoded by what the bytes are rather than what the
    header omits.

    `requests` falls back to ISO-8859-1 for any `text/*` response whose
    Content-Type carries no charset, because RFC 2616 said to. Modern pages are
    UTF-8, so that fallback turns every non-ASCII character into mojibake: an
    en dash becomes "â€“", a curly apostrophe "â€™",
    a registered mark "Â®".

    Guardant Health's Workday page produced 78 such characters on 2026-12-11,
    inside the JSON-LD block the posting body is read from, and Visa and Samsung
    were affected the same day. Five bodies already stored in job_matches carry
    the damage. It matters twice over: the stored text is what the lens reads,
    and a sponsorship or years sentence with a dash in it is evidence quoted
    back to a human.

    Only sniff when the header is silent. A server that states a charset is
    believed: it knows what it encoded, and overriding a declared legacy
    encoding would break the handful of pages that really are Latin-1.
    """
    content_type = (resp.headers.get("content-type") or "").lower()
    if "charset" not in content_type:
        resp.encoding = resp.apparent_encoding or "utf-8"
    return resp.text


# --- what a reader of the page would see --------------------------------------

_UNSEEN = re.compile(
    r"(?is)<!--.*?-->|<(script|style|template|noscript)\b[^>]*>.*?(?:</\1\s*>|\Z)")


def visible_text(raw: str) -> str:
    """Page text with scripts, styles, templates and comments removed.

    Instacart's careers pages ship every UI string the site can show, so a live
    posting carries `"pageNotFound":"Page not found"` inside a script. Matching
    closed markers on raw HTML read that as a dead posting (2026-12-17).

    Blocks go before entities are decoded: an escaped "&lt;script&gt;" in a
    posting is prose, and decoding first would turn it into a tag to remove.
    """
    text = re.sub(r"<[^>]+>", " ", _UNSEEN.sub(" ", raw or ""))
    return re.sub(r"\s+", " ", html.unescape(text)).strip()


# --- a page that says the posting is gone ------------------------------------
#
# Strong "this posting is gone" markers on a 200 page (lowercased substring
# match, after folding typographic punctuation to ASCII).
#
# Every entry must be a phrase that can only mean the posting itself is gone.
# Bare "expired" is deliberately NOT here: it also appears in "your session has
# expired" on a login wall and in unrelated body copy, and a login wall is the
# one thing we must never read as a dead posting.
DEAD_MARKERS = (
    "no longer available", "no longer accepting", "position has been filled",
    "this job is no longer", "posting is closed", "job not found", "req is closed",
    "this role is no longer", "not currently accepting", "position is no longer",
    "this position is closed", "opening is no longer", "404 - not found",
    "page not found", "oops! we can't find",
    # Expiry wording (added 2026-09-11). Boards that keep an expired req
    # reachable say so in the body and still return 200, so nothing above
    # catches them.
    "this job post has expired", "this job posting has expired",
    "this posting has expired", "this job has expired",
    "this position has expired", "this listing has expired",
    "this job ad has expired", "job posting has expired",
    "posting has now expired", "this vacancy has expired",
    "the application deadline has passed", "applications are now closed",
    # Added 2026-12-13, from five cut-list screens that read closures by hand
    # while the pruner kept the rows. Neither shape matched anything above:
    # "closed" was only ever matched in "posting is closed" / "req is closed" /
    # "this position is closed", and Thermo Fisher says "posted", not
    # "available". Twelve rows across 7, 9 and 11 December.
    "this job has closed",        # Jobright, 9 rows
    "this job is closed",
    "no longer posted",           # "we're sorry; the job you are trying to view
                                  #  is no longer posted" — Thermo Fisher
)

# Typographic punctuation, folded so a marker written with ASCII still matches a
# page that uses the real characters. "oops! we can't find" never matched a page
# rendering "we can’t find", and Thermo Fisher's sentence opens "we’re
# sorry". Only the characters that appear in prose this list cares about.
_FOLD = {
    "‘": "'", "’": "'", "‛": "'", "′": "'",
    "“": '"', "”": '"',
    "–": "-", "—": "-", "−": "-",
    " ": " ",
}
_FOLD_RE = re.compile("|".join(map(re.escape, _FOLD)))


def fold(text: str) -> str:
    """Lowercase, with typographic punctuation folded to its ASCII equivalent."""
    return _FOLD_RE.sub(lambda m: _FOLD[m.group(0)], (text or "")).lower()


def closed_marker(text: str) -> str | None:
    """The first dead-posting phrase the text carries, or None.

    Returns the phrase rather than a boolean so callers can say which words
    convinced them — every prune is reported with its reason, and a marker that
    starts firing wrongly has to be identifiable from the log.
    """
    low = fold(text)
    for marker in DEAD_MARKERS:
        if marker in low:
            return marker
    return None
