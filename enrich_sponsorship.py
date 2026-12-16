"""Read each posting's visa-sponsorship stance and store it.

No feed supplies this. `company_description` is a metadata blurb the source
adapters assemble from industry, level and comp — a sponsorship statement
exists only in the posting body, so it has to be fetched. A scan of the whole
Uncategorized queue on 2026-09-07 found the stance stored on exactly zero rows.

Coverage is partial by nature: roughly a third of postings are client-rendered
shells or bot-blocked boards whose requirements never appear in the fetched
HTML. That is fine, and it is the reason for the central rule here:

    a stance that could not be read is NOT a refusal

Rows we cannot parse keep `sponsorship = NULL` and are never excluded. Silence
is likewise never a refusal: most employers who happily sponsor say nothing at
all, so only an explicit statement counts.

Four things the classifier is careful about, each learned from a real posting:

  * Anthropic writes "Visa sponsorship: We do sponsor visas!" and then hedges,
    "we aren't able to successfully sponsor visas for every role and every
    candidate". Read alone that second sentence looks like a refusal, so a
    clear offer ANYWHERE in the document overrides a sentence-level match.
  * IntegriChain phrases it as a property of the candidate, not the employer:
    "must have valid work authorization that does not now and/or will not in
    the future require sponsorship". No "we don't sponsor" appears at all.
  * C3.ai does the same in the negative: "authorized to work in the United
    States without the need for current or future company sponsorship".
  * Job boards inject their own guesses — "Stedi has a track record of offering
    H1B sponsorships" is the aggregator talking, not the employer. It is read
    as neither a refusal nor an offer: it says what the company has filed in
    past years, which is not a statement about this role. Treating it as an
    offer was wrong in both directions, and one row proved both at once on
    2026-12-07: Jobright's page for a Venmo req claimed the track record while
    PayPal's own posting for its sibling req said "Visa Sponsorship through
    PayPal is not available for this position now or any time in the future".
    As a document-level offer the claim also masked any real refusal in the
    same body, because a document-level match beats sentence-level reading.

Where an ATS publishes a job-board API, ask it instead of reading HTML: the
answer is the authoritative posting text and is immune to client rendering.

Usage:
    python enrich_sponsorship.py [--dry-run] [--apply] [--limit N] [--recheck]
                                 [--missing-text]

    (default)       fetch and store the stance for rows that lack one
    --dry-run       report what would be stored, write nothing
    --apply         additionally file explicit refusals as Not Interested
    --recheck       re-fetch rows already carrying a value
    --missing-text  also read rows whose stance is stored but whose body is not
    --chained       a caller scores immediately after; drop the follow-up hint

The body of every posting it reads is stored on job_matches.description_text,
because the lens needs it and this is the only pass that fetches it. Scoring a
posting on its title and its city is what produced 23 identical scores of 20 on
the 11 Oct screen; the rows this pass fills are handed back to score_lens.py.
"""

from __future__ import annotations

import concurrent.futures as cf
import html
import json
import re
import sqlite3
import sys
import threading
import time
from pathlib import Path
from urllib.parse import parse_qs, urlparse

import requests

import filters
from config_loader import load_config
from posting_page import closed_marker, decoded_text

ROOT = Path(__file__).resolve().parent
DB = ROOT / "startup_radar.db"

_UA = {
    "User-Agent": ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                   "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"),
    "Accept-Language": "en-US,en;q=0.9",
}
_TIMEOUT = 15
_WORKERS = 4          # low: LinkedIn 429s aggressively above this

# Stored in job_matches.sponsorship. SILENT is recorded rather than left NULL so
# a posting we read and found nothing in is not re-fetched on every subsequent
# run; NULL then means only "never successfully read". Use --recheck to re-read
# a stored row after a posting changes.
REFUSED = "refused"
OFFERED = "offered"
SILENT = "silent"

# --- explicit refusal ------------------------------------------------------
# Each pattern must express that sponsorship will NOT be provided. Matched
# against whitespace-collapsed lowercase text, one sentence at a time.
_REFUSE = [
    # `(not\s+|un)able`, not `(not|un)able`: the original matched "unable" and
    # never "not able", so Roblox's "is not able to sponsor or take over
    # sponsorship of an employment visa" matched no refusal pattern at all —
    # and, until the negation guard below, matched an OFFER instead.
    r"\b(are|is|am)?\s*(not\s+|un)able to (provide|offer|sponsor|support)[^.]{0,40}(sponsor|visa)",
    r"\b(do|does|will|can)\s*n[o']?t\s+(provide|offer|sponsor|support)[^.]{0,40}(sponsor|visa)",
    r"\bwill not sponsor\b",
    r"\bcannot sponsor\b",
    # The qualifiers this list uses everywhere else. "no green card sponsorship"
    # was read as silence while "no visa sponsorship" was a refusal.
    r"\bno (visa |work |employment |immigration |green.?card )?sponsorship\b",
    r"\bsponsorship is not (available|offered|provided|possible)\b",
    # The same sentence with the employer's name wedged into it. PayPal writes
    # "Visa Sponsorship through PayPal is not available for this position now
    # or any time in the future", and the pattern above needs "sponsorship is"
    # adjacent, so the flattest refusal on the board read as silence. It only
    # ever read as an OFFER before 2026-12-07, because Jobright's H1B filing
    # history sat in `_DOC_OFFER` and outranked every sentence in the body.
    # Checked against every stored body and the 100 read on 2026-12-07: this
    # matches PayPal's row and Affirm's (already caught) and nothing else.
    r"\bsponsorship\b[^.]{0,40}\bis not (available|offered|provided|possible)\b",
    # Label form, no verb: Wellfound renders a structured field as
    # "Visa Sponsorship Not Available". The pattern above needs the "is" and
    # missed it, while the OFFER list already matched the positive label
    # "Visa Sponsorship Available" — so a board that states the refusal
    # plainly was read as silent while its sponsoring twin was read as an
    # offer. That asymmetry kept non-sponsoring roles on the board.
    r"\bsponsorship:?\s+not\s+(available|offered|provided)\b",
    # "immigration" belongs in this list alongside visa/work/employment:
    # Accordion's AI PM posting (row 2351) ends "This position is not eligible
    # for immigration sponsorship." and was read as silent, which is how a
    # flat refusal — the one stance that excludes a row outright — reached the
    # artifact as an open question.
    r"\bnot eligible for (visa |work |employment |immigration )?sponsorship\b",
    r"\b(unable|not able) to sponsor\b",
    r"\bwho do not require (visa |work |employment |immigration )?sponsorship\b",
    r"\bmust not require (visa |work |employment |immigration )?sponsorship\b",
    r"\bwe are unable to (provide|offer) (immigration|visa|work) ",
    r"\bunable to (provide|offer) (immigration|visa) (support|sponsorship|assistance)\b",
    # Phrased as a property of the candidate rather than the employer:
    r"\b(does|do|will|shall|can)\s*n[o']?t\b[^.]{0,90}\brequires?\b[^.]{0,40}\bsponsorship\b",
    r"\bwithout the need for\b[^.]{0,70}\bsponsorship\b",
    r"\bwithout\b[^.]{0,50}\b(company|employer|employment|visa|immigration) sponsorship\b",
    r"\bwork authorization\b[^.]{0,90}\bnot\b[^.]{0,60}\bsponsorship\b",
]

# Within one sentence, these make it an offer rather than a refusal.
_OFFER = [
    r"\b(we|do|will|can|happy to|able to|glad to)\s*(do\s*)?sponsor\b",
    r"\bsponsorship (is )?(available|offered|provided|supported)\b",
    r"\bwe (offer|provide|support) (visa |work )?sponsorship\b",
    r"\bvisa sponsorship:?\s*(yes|available)\b",
    r"\bwilling to sponsor\b",
    # A benefits bullet with no verb in it at all. David AI lists "Visa
    # sponsorship for international candidates across several visa types,
    # including H-1B transfers, H-1B1, O-1, E-3, and TN" — about as explicit as
    # an offer gets, and every pattern above wanted either "we <verb>" or the
    # word "available", so it read as silence at an employer holding three
    # applications. Anchored on who the sponsorship is for, which is what makes
    # it an offer rather than a topic heading.
    r"\b(visa|work|employment|immigration) sponsorship (is )?(offered |available )?"
    r"for\b[^.]{0,60}\b(international|foreign|non-us|eligible|qualified) (candidates|applicants|hires|employees)\b",
]

# A clear offer ANYWHERE in the document beats a sentence-level refusal match.
# This is what keeps Anthropic's "we aren't able to sponsor every role" hedge
# from reading as a refusal.
#
# Every pattern here must be the EMPLOYER speaking about THIS role, because a
# document-level match is the strongest signal in this module: it overrides
# every refusal sentence in the body. An aggregator's H1B filing history does
# not qualify. "<Company> has a track record of offering H1B sponsorships,
# with 1192 in 2026" was in this list until 2026-12-07 and was carrying 168 of
# the board's 187 `offered` verdicts on its own — against 19 that were an
# employer's own words — including rows whose postings refuse sponsorship
# outright. The sentence now falls through to `classify`, matches nothing, and
# the row reads as silent, which is what an aggregator's guess is worth.
_DOC_OFFER = [
    r"\bvisa sponsorship:?\s*we do sponsor\b",
    r"\bwe do sponsor visas\b",
    r"\b(visa|green.card)[^.]{0,30}sponsorship available\b",
]

_REFUSE_RE = [re.compile(p) for p in _REFUSE]
_OFFER_RE = [re.compile(p) for p in _OFFER]
_DOC_OFFER_RE = [re.compile(p) for p in _DOC_OFFER]


# --- per-host pacing --------------------------------------------------------
#
# The pool below runs four workers against whatever mix of hosts a run happens
# to contain, with no gap between requests to the same one. Most boards do not
# care. Two do, and they answer a spent budget with a 200:
#
#   * jobright.ai serves a bot interstitial — "Security check | Jobright" — once
#     a rolling request budget is gone. A 12-second gap read every Jobright row
#     on 9 and 11 December (38 rows, then 17). On 13 December it failed at 27
#     rows, because that run had already spent the budget re-reading eight
#     carried rows before it reached the new ones. The gap that cleared it was
#     45 seconds. So the budget is per session, not per run, and a constant gap
#     cannot be right for both.
#   * LinkedIn answers 429 to volume rather than to the request: one paced fetch
#     reads a job view in full, and a handful in a row do not.
#
# Hence a gap that widens as a host's share of the session grows, and doubles
# the moment a host actually blocks us. Nothing here is clever; it only has to
# stop a long run from poisoning its own tail.
_HOST_GAP = {           # seconds between requests to one host, before widening
    "jobright.ai": 12.0,
    "linkedin.com": 20.0,
}
_DEFAULT_GAP = 0.0      # every other host: unchanged behaviour
_PACE_STEP = 10         # requests to one host before the gap widens by one base
# Past some gap a host is simply refusing, and more waiting buys nothing. The
# cap is what makes a backlog run finishable: the first pass over the 181 rows
# with no stored verdict is 106 Jobright rows, and unbounded widening prices
# that at 2.2 hours against 1.4 with a ceiling. Calibrated against what has
# actually worked — 12s read 38 rows on 9 December, 45s cleared the run that
# failed at 27 — so a minute is comfortably past the observed need.
_MAX_GAP = 60.0

# Injected so tests do not sleep.
_sleep = time.sleep
_clock = time.monotonic


class _Pacer:
    """Minimum gap between requests to one host, widening with the session."""

    def __init__(self):
        self._lock = threading.Lock()
        self._last: dict = {}
        self._count: dict = {}
        self._penalty: dict = {}

    @staticmethod
    def _key(host: str) -> str:
        host = (host or "").removeprefix("www.")
        parts = host.split(".")
        return ".".join(parts[-2:]) if len(parts) > 2 else host

    def gap(self, host: str) -> float:
        key = self._key(host)
        base = _HOST_GAP.get(key, _DEFAULT_GAP)
        if not base:
            return 0.0
        widened = base * (1 + self._count.get(key, 0) // _PACE_STEP)
        return min(widened * (2 ** self._penalty.get(key, 0)), _MAX_GAP)

    def wait(self, host: str) -> None:
        """Block until this host may be asked again, then record the request."""
        key = self._key(host)
        with self._lock:
            gap = self.gap(host)
            self._count[key] = self._count.get(key, 0) + 1
            now = _clock()
            last = self._last.get(key)
            if not gap or last is None:
                # Never asked, so nothing to wait for. Recorded as "asked now"
                # rather than compared against a zero sentinel: a monotonic
                # clock's origin is arbitrary, and on one whose origin is recent
                # `0.0 + gap` reads as overdue and the first request of the run
                # sleeps for the whole gap.
                self._last[key] = now
                return
            due = last + gap
            self._last[key] = max(now, due)
            delay = due - now
        if delay > 0:
            _sleep(delay)

    def penalise(self, host: str) -> None:
        """This host just blocked us: double its gap for the rest of the session."""
        key = self._key(host)
        with self._lock:
            self._penalty[key] = min(self._penalty.get(key, 0) + 1, 4)


_PACER = _Pacer()

# A 200 that is not the posting but the board telling us to go away. Jobright
# titles it; checking the title avoids reading a login wall as an interstitial.
_INTERSTITIAL = re.compile(r"(?i)<title[^>]*>[^<]*security check")


def _strip_html(raw: str) -> str:
    # Unescape FIRST. Greenhouse's `content` field arrives HTML-escaped, so
    # stripping tags before unescaping leaves literal "<br>" in the text — which
    # both pollutes the stored evidence and destroys the sentence boundaries the
    # classifier splits on. Twice, because some boards double-escape.
    text = html.unescape(html.unescape(raw or ""))
    text = re.sub(r"(?is)<(script|style)[^>]*>.*?</\1>", " ", text)
    text = re.sub(r"(?i)<br\s*/?>|</p>|</li>|</div>", ". ", text)
    text = re.sub(r"<[^>]+>", " ", text)
    return re.sub(r"\s+", " ", text).strip()


# Words that turn an offer pattern into its opposite when they sit just before
# it. The offer list is matched first — a deliberate choice, because it is what
# keeps a hedge from reading as a refusal — and that made every negated offer a
# false positive:
#
#   "Roblox is not able to sponsor or take over sponsorship of an employment
#    visa at this time"            read as OFFERED, because "able to sponsor"
#                                  matched inside "not able to sponsor"
#   "There is no visa sponsorship available for this position"
#                                  read as OFFERED at DOCUMENT level, which
#                                  overrides every refusal sentence in the body
#
# "unable to sponsor" and "will not sponsor" were caught only because the offer
# patterns happen not to match them. That is luck, not design.
_NEGATION = re.compile(r"\b(not|never|no|cannot|can't|unable|without)\b|n't\b")
_LOOKBACK = 40


def _negated(low: str, start: int) -> bool:
    """Whether the offer matched at `start` is negated by what precedes it.

    The window stops at the previous sentence boundary, so "We do not require a
    degree. We do sponsor visas." is still an offer.
    """
    window = low[max(0, start - _LOOKBACK):start]
    cut = max(window.rfind("."), window.rfind("!"), window.rfind("?"),
              window.rfind(";"), window.rfind("\u2022"))
    if cut != -1:
        window = window[cut + 1:]
    return bool(_NEGATION.search(window))


def classify(text: str) -> tuple[str | None, str]:
    """Return (stance, evidence). stance is REFUSED, OFFERED or None."""
    low = re.sub(r"\s+", " ", text or "").lower()
    if "sponsor" not in low:
        return None, ""
    for rx in _DOC_OFFER_RE:
        for m in rx.finditer(low):
            if _negated(low, m.start()):
                continue
            return OFFERED, low[max(0, m.start() - 60):m.end() + 60].strip()
    for sentence in re.split(r"(?<=[.!?;])\s+|•", low):
        if "sponsor" not in sentence:
            continue
        offer = next((m for rx in _OFFER_RE for m in rx.finditer(sentence)
                      if not _negated(sentence, m.start())), None)
        if offer is not None:
            return OFFERED, sentence.strip()[:300]
        for rx in _REFUSE_RE:
            if rx.search(sentence):
                return REFUSED, sentence.strip()[:300]
    return None, ""


# --- stripping a whole web page down to the posting on it ------------------
# The HTML fallback strips an entire careers page, so the text it produces
# carries the posting AND every other job title on the page. The lens then
# keyword-matches its signals across all of it and cannot tell the job from the
# furniture: Google's row 2209 scored 33 on "agent, forward deployed, guardrails,
# llm" when two of the four came out of neighbouring listings —
#
#     "AI Outcome Engineer, Forward Deployed Engineering  Milan, Italy"
#     "Group Product Manager, Finance Agent, AI Workflows  San Jose, CA"
#
# Two shapes, and they sit in opposite places, which is why this excises regions
# rather than truncating at the first marker it finds:
#
#   * Google's careers pages put a jobs-SEARCH LIST at the top, before the
#     posting — 20 of 3,411 rows, at 6% of the text, with the real requirements
#     starting around 33%. Truncating at that marker would have thrown the
#     posting away and kept only the list. The block is delimited, though: it
#     runs from "Jobs search results" to the pagination line that closes it.
#   * LinkedIn puts a "Similar jobs" / "People also viewed" rail at the END,
#     after the requirements and after the EEO and sponsorship text (checked on
#     six rows: the rail sits at 37-55% and every sponsorship sentence precedes
#     it). Everything from there on goes.
#
# Applied only to the fallback. The ATS readers return one posting's own
# description, and running this over them could only do harm.
_JOB_LIST_BLOCK = re.compile(
    r"(?is)(?:back to jobs search|jobs search results)"
    r".*?showing\s+\d+\s+to\s+\d+\s+of\s+[\d,]+\s+rows")
_TAIL_RAIL = re.compile(
    r"(?is)\b(?:similar jobs|people also viewed|related jobs"
    r"|jobs you might like|more jobs at)\b.*$")


def _strip_chrome(text: str) -> str:
    """Remove the other jobs listed around a posting on the same page.

    Nothing here guesses where the posting starts: both patterns are anchored on
    text the page uses to label a list of OTHER jobs. If the result comes out
    under the 400-character guard in `_fetch`, the page was chrome almost all the
    way down and that guard already treats it as unread rather than silent.
    """
    text = _JOB_LIST_BLOCK.sub(" ", text or "")
    return _TAIL_RAIL.sub(" ", text).strip()


# --- posting text, authoritative source first ------------------------------
def _greenhouse_body(token: str, job_id: str):
    try:
        resp = requests.get(
            f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs/{job_id}",
            headers=_UA, timeout=_TIMEOUT)
    except requests.RequestException:
        return None
    if resp.status_code != 200:
        return None
    try:
        content = resp.json().get("content", "")
    except ValueError:
        return None
    body = _strip_html(content)
    return body or None


def _text_greenhouse(url: str):
    """Greenhouse's board API, for a URL that names the board.

    Two shapes reach this: a boards.greenhouse.io URL, and an employer's own
    careers page carrying `gh_jid`. The second is the one that needed work —
    seatgeek.com/jobs/8469078?gh_jid=8469078 answers HTTP 403 to a plain fetch
    while the API returns the requisition in full, and the board token turns out
    to be nothing more than the host's own name.

    The token is therefore guessed, in a fixed order, and the first that answers
    200 wins: an explicit `board=` parameter, then the host's first label, then
    that label with "systems" appended — SambaNova publishes as
    `sambanovasystems`, which is the only exception the board has produced in
    four months. A wrong guess costs one 404 and nothing else.
    """
    m = re.search(r"greenhouse\.io/(?:embed/job_app\?for=)?([^/?#]+)/jobs/(\d+)", url)
    if m:
        body = _greenhouse_body(*m.groups())
        return ("greenhouse-api", body) if body else None

    query = parse_qs(urlparse(url).query)
    job_id = (query.get("gh_jid") or [None])[0]
    if not job_id or not job_id.isdigit():
        return None
    host = (urlparse(url).hostname or "").removeprefix("www.")
    label = host.split(".")[0]
    seen = []
    for token in ((query.get("board") or [None])[0], label, label + "systems"):
        if not token or token in seen:
            continue
        seen.append(token)
        body = _greenhouse_body(token, job_id)
        if body:
            return f"greenhouse-jid/{token}", body
    return None


def _text_ashby(url: str):
    m = re.search(r"jobs\.ashbyhq\.com/([^/?#]+)/([0-9a-f-]{36})", url)
    if not m:
        return None
    org, job_id = m.groups()
    resp = requests.get(f"https://api.ashbyhq.com/posting-api/job-board/{org}",
                        headers=_UA, timeout=_TIMEOUT)
    if resp.status_code != 200:
        return None
    for job in resp.json().get("jobs", []):
        if job_id in json.dumps(job):
            return "ashby-api", _strip_html(
                job.get("descriptionHtml") or job.get("descriptionPlain") or "")
    return None


def _text_smartrecruiters(url: str):
    m = re.search(r"jobs\.smartrecruiters\.com/([^/?#]+)/(\d+)", url)
    if not m:
        return None
    company, posting_id = m.groups()
    resp = requests.get(
        f"https://api.smartrecruiters.com/v1/companies/{company}/postings/{posting_id}",
        headers=_UA, timeout=_TIMEOUT)
    if resp.status_code != 200:
        return None
    return "smartrecruiters-api", _strip_html(json.dumps(resp.json().get("jobAd", {})))


def _text_wellfound(url: str):
    """Wellfound's posting text, via the canonical /jobs/<slug> path.

    The `?job_listing_slug=` form the feeds hand us is a client-rendered
    shell: it returns HTTP 200 and a byte-identical 239KB body for EVERY
    slug, carrying site navigation and nothing else. That body strips to
    ~10,500 characters, so it sails past the short-body guard in `_fetch`
    and gets classified as `silent` — read, said nothing — when in truth it
    was never read at all. Wellfound rows were therefore never excluded no
    matter what the posting said.

    The canonical path does serve the posting: a JSON-LD JobPosting plus a
    structured "Visa Sponsorship: Available / Not Available" field, which is
    the most reliable sponsorship signal any source on this board publishes.
    Both are returned, the label first so a sentence in the description
    cannot outvote the employer's own structured answer.
    """
    m = re.search(r"wellfound\.com/(?:jobs\?job_listing_slug=|jobs/)([\w-]+)", url)
    if not m:
        return None
    resp = requests.get(f"https://wellfound.com/jobs/{m.group(1)}",
                        headers=_UA, timeout=_TIMEOUT, allow_redirects=True)
    if resp.status_code != 200:
        return None
    body = decoded_text(resp)
    parts = []
    label = re.search(r"Visa\s+Sponsorship\s*:?\s*(Not\s+Available|Available)",
                      _strip_html(body), re.IGNORECASE)
    if label:
        parts.append(f"Visa Sponsorship {label.group(1)}.")
    for blk in re.findall(r"<script[^>]+application/ld\+json[^>]*>(.*?)</script>",
                          body, re.S):
        try:
            doc = json.loads(blk)
        except Exception:
            continue
        if isinstance(doc, dict) and doc.get("@type") == "JobPosting":
            parts.append(_strip_html(doc.get("description", "")))
    if not parts:
        return None
    return "wellfound-canonical", " ".join(parts)


def _text_workday(url: str):
    """Workday's own CXS JSON API, which serves the text the page never does.

    Workday renders the posting client-side, so a plain fetch of the page
    returns a shell with no requirements in it. For weeks that made every
    Workday employer a blind spot: the stance came back NULL, meaning only
    "never successfully read", and `require_visa_sponsorship` had nothing to act
    on. PNC, General Motors, Capital One and USAA all reached the board that
    way, and two of them were caught only because a human opened the posting in
    a browser.

    The text is behind the same host at a documented path:

        /wday/cxs/{tenant}/{site}/job/{everything-after-/job/}

    Capital One's req R246457 carries "At this time, Capital One will not
    sponsor a new applicant for employment authorization for this position",
    and USAA's carries "USAA does not provide visa sponsorship for this role" —
    neither of which the rendered page would ever have given us.

    The whole payload is searched, not just jobDescription: employers put this
    sentence in the description, in a legal block, or in a separate field
    depending on how their tenant is configured, and missing it is the failure
    that matters here.
    """
    m = re.match(r"https://([^.]+)\.(wd\d+)\.myworkdayjobs\.com/([^/]+)/job/(.+)$",
                 url or "")
    if not m:
        return None
    tenant, wd, site, path = m.groups()
    api = (f"https://{tenant}.{wd}.myworkdayjobs.com"
           f"/wday/cxs/{tenant}/{site}/job/{path}")
    try:
        resp = requests.get(api, headers={**_UA, "Accept": "application/json"},
                            timeout=_TIMEOUT)
    except requests.RequestException:
        return None
    if resp.status_code != 200:
        return None
    try:
        payload = resp.json()
    except ValueError:
        return None
    return "workday-cxs", _strip_html(json.dumps(payload))


# --- schema.org/JobPosting, which most boards publish and none of them mention -
#
# A posting page usually carries its own description in a
# `<script type="application/ld+json">` block, as `schema.org/JobPosting`. That
# is the employer's text, already separated from the page furniture, and it is
# the single most productive source on this board: across five cut-list screens
# it carried 51 of 90 rows on 7 Dec, 26 of 38 on 9 Dec and 12 of 17 on 11 Dec —
# rows that otherwise stored a nav shell or nothing.
#
# `_strip_html` deletes every `<script>` block, so until now the fallback threw
# this away before looking at it, and PayPal, Jobright, Ericsson and Applied
# Materials all stored page chrome instead of their postings.
#
# Read from HTML already in hand rather than fetching again: `_fetch` has the
# response, and a second request here would double the traffic on every row no
# ATS reader claims.
_LD_BLOCK = re.compile(
    r'(?is)<script[^>]*type=["\']application/ld\+json["\'][^>]*>(.*?)</script>')


def _jsonld_postings(raw: str) -> list:
    """Every JobPosting object in the page's JSON-LD, however it is nested.

    Boards differ in shape: a bare object, a list of them, or a `@graph` with
    the posting beside Organization and BreadcrumbList nodes. Walk rather than
    index, and tolerate a block that does not parse — a page with three blocks,
    one of them malformed, should still yield the other two.
    """
    out = []

    def walk(node):
        if isinstance(node, dict):
            kinds = node.get("@type", "")
            kinds = kinds if isinstance(kinds, list) else [kinds]
            if any(str(k).lower() == "jobposting" for k in kinds):
                out.append(node)
            for value in node.values():
                walk(value)
        elif isinstance(node, list):
            for value in node:
                walk(value)

    for block in _LD_BLOCK.findall(raw or ""):
        body = block.strip()
        for candidate in (html.unescape(body), body):
            try:
                walk(json.loads(candidate))
                break
            except ValueError:
                continue
    return out


def _text_jsonld(raw: str):
    """(via, text) from the page's own structured data, or None.

    Takes HTML, not a URL, so it is testable without the network and costs no
    extra request. The longest description wins: a page that carries both the
    posting and a related-jobs node has the posting as the longer of the two.
    """
    postings = _jsonld_postings(raw)
    if not postings:
        return None
    best = max((_strip_html(str(p.get("description") or "")) for p in postings),
               key=len, default="")
    return ("ld+json", best) if best else None


# --- three more blobs a page carries, read the same way ----------------------
#
# Same principle as the JSON-LD block above and the same cost — nothing — because
# `_fetch` already holds the HTML. Each of these is a board whose posting text
# never survives `_strip_html`, found by reading postings by hand across the
# December screens.

_NEXT_DATA = re.compile(r'(?is)<script[^>]*id="__NEXT_DATA__"[^>]*>(.*?)</script>')
# Phenom-hosted career sites (schwabjobs.com and many other large employers)
# assign the whole requisition to a JS global. The assignment is terminated by a
# semicolon followed by either another `phApp` statement or the end of the block.
_PHENOM_DDO = re.compile(r"(?s)phApp\.ddo\s*=\s*(\{.*?\})\s*;\s*(?:phApp|window|</script>)")
# LinkedIn's guest job view carries no JSON-LD at all. The posting prose is in
# one div, and nothing else on the page uses that class.
_LINKEDIN_MARKUP = re.compile(
    r'(?is)<div class="[^"]*show-more-less-html__markup[^"]*"[^>]*>(.*?)</div>')


def _deep_longest_string(node, keys: tuple) -> str:
    """The longest string under any of `keys`, anywhere in a nested structure.

    These blobs are large and their shape is not documented by either vendor, so
    walking for the longest description beats indexing a path that will move.
    """
    best = ""

    def walk(value):
        nonlocal best
        if isinstance(value, dict):
            for key, child in value.items():
                if isinstance(child, str) and key.lower() in keys and len(child) > len(best):
                    best = child
                else:
                    walk(child)
        elif isinstance(value, list):
            for child in value:
                walk(child)

    walk(node)
    return best


def _text_next_data(raw: str):
    """Next.js pages keep the posting in `__NEXT_DATA__` — Jobright's, when it
    serves a page with no JSON-LD on it."""
    m = _NEXT_DATA.search(raw or "")
    if not m:
        return None
    try:
        data = json.loads(m.group(1))
    except ValueError:
        return None
    body = _strip_html(_deep_longest_string(
        data, ("description", "jobdescription", "content", "body", "text")))
    return ("next-data", body) if body else None


def _text_phenom(raw: str):
    """Phenom career sites assign the requisition to `phApp.ddo`."""
    if "phApp.ddo" not in (raw or ""):
        return None
    m = _PHENOM_DDO.search(raw)
    if not m:
        return None
    try:
        data = json.loads(m.group(1))
    except ValueError:
        return None
    body = _strip_html(_deep_longest_string(
        data, ("description", "jobdescription", "descriptionteaser")))
    return ("phenom-ddo", body) if body else None


def _text_linkedin(raw: str):
    """LinkedIn's guest job view.

    The field notes said for weeks to treat LinkedIn rows as unreadable, because
    the job view answers 429. It does — but to volume, not to the request: one
    paced fetch on 2026-12-11 returned a Factory posting in full, 4,130
    characters, from a page carrying no JSON-LD whatsoever. A 429 is "come back
    later", and `_fetch` already reports it as HTTP 429 and leaves the row NULL
    for the next run. This reads the page when one does come back.
    """
    m = _LINKEDIN_MARKUP.search(raw or "")
    if not m:
        return None
    body = _strip_html(m.group(1))
    return ("linkedin-markup", body) if body else None


# Tried in order against HTML already fetched, before the whole-page strip.
# Structured data first because it is a standard; the rest are one vendor's
# private shape each and are keyed to a marker only that vendor emits.
_HTML_SOURCES = (_text_jsonld, _text_next_data, _text_phenom, _text_linkedin)


def _text_oracle(url: str):
    """Oracle Cloud HCM's recruiting REST API.

    The careers page strips to about twenty characters — it is a client-rendered
    shell like Workday's — but the requisition is readable without a key.

    The prose is split across three fields and all three are needed: a posting
    whose years bar lives in `ExternalQualificationsStr` reads as a description
    with no requirements if only the first is taken.
    """
    m = re.search(r"https?://([^./]+)\.fa\.(?:ocs|oraclecloud)[^/]*\.com/.*?/job/(\d+)", url)
    if not m:
        return None
    tenant, req_id = m.groups()
    api = (f"https://{tenant}.fa.ocs.oraclecloud.com/hcmRestApi/resources/latest/"
           f"recruitingCEJobRequisitionDetails?expand=all"
           f"&finder=ById;Id=%22{req_id}%22,siteNumber=CX_1")
    try:
        resp = requests.get(api, headers={**_UA, "Accept": "application/json"},
                            timeout=_TIMEOUT)
    except requests.RequestException:
        return None
    if resp.status_code != 200:
        return None
    try:
        items = resp.json().get("items") or []
    except ValueError:
        return None
    parts = []
    for item in items:
        for field in ("ExternalDescriptionStr", "ExternalResponsibilitiesStr",
                      "ExternalQualificationsStr"):
            value = item.get(field)
            if value:
                parts.append(_strip_html(str(value)))
    body = " ".join(p for p in parts if p)
    return ("oracle-hcm", body) if body else None


_TEXT_SOURCES = (_text_greenhouse, _text_ashby, _text_smartrecruiters,
                 _text_wellfound, _text_workday, _text_oracle)


# The posting body, as stored on job_matches.description_text. Capped because
# the Workday reader hands over its entire CXS payload and a few of those run
# past 100KB; the lens only ever keyword-matches this text, so the tail is
# weight without value.
_TEXT_CAP = 20_000


def _fetch(row: dict) -> tuple[dict, str | None, str, str, str]:
    """Return (row, stance, evidence, note, text). stance None means 'unreadable'.

    `text` is the posting body this pass read, returned so the caller can store
    it. It was always being fetched — every reader below, and the HTML fallback,
    produce the whole body, and until now all of it but one sentence of evidence
    was discarded at the end of this function. That is why 48 rows reached the
    11 Oct screen scored "No posting body stored — signals could not be read":
    not because the text was unavailable, but because nothing kept it.
    """
    url = (row.get("url") or "").strip()
    if not url:
        return row, None, "", "no url", ""
    host = urlparse(url).hostname or ""
    _PACER.wait(host)
    try:
        via, text = "", ""
        for source in _TEXT_SOURCES:
            got = source(url)
            if got:
                via, text = got
                break
        if not text:
            resp = requests.get(url, headers=_UA, timeout=_TIMEOUT, allow_redirects=True)
            if resp.status_code != 200:
                if resp.status_code in (403, 429):
                    _PACER.penalise(host)
                return row, None, "", f"HTTP {resp.status_code}", ""
            raw = decoded_text(resp)
            # A 200 that is the board refusing us, not the posting. Reported as
            # itself rather than as "too thin", and the host's gap doubles so
            # the rest of the run does not keep walking into it.
            if _INTERSTITIAL.search(raw[:4000]):
                _PACER.penalise(host)
                return row, None, "", "bot interstitial", ""
            # Structured data first, page-stripping second. `_strip_chrome`
            # excises neighbouring listings out of a whole careers page; a
            # JSON-LD description is one posting's own text, so running it
            # through that could only do harm — the same reason the ATS
            # readers skip it.
            for source in _HTML_SOURCES:
                got = source(raw)
                if got and len(got[1]) >= 400:
                    via, text = got
                    break
            else:
                via, text = "html", _strip_chrome(_strip_html(raw))
    except Exception as exc:                       # timeout, DNS, TLS — unreadable
        return row, None, "", type(exc).__name__, ""

    # A body this short is a client-rendered shell, not the posting — unread,
    # not silent, so it stays NULL and gets retried on the next run. The text is
    # dropped rather than returned: a few hundred characters of site navigation
    # stored as description_text would read, to the lens, exactly like a posting
    # that mentions none of its signals.
    if len(text) < 400:
        # A stub page that says the posting has closed is not a failed read, and
        # calling it "too thin" sends the row back for another fetch on every
        # subsequent run. Twelve rows across three December screens were closed
        # postings reported this way. The marker is only trusted on a page this
        # short: a full posting can mention "applications are now closed" about
        # something else entirely, and at 5,000 characters there is no reason to
        # guess.
        gone = closed_marker(text)
        if gone:
            return row, None, "", f"closed: {gone}", ""
        return row, None, "", f"{via} too thin", ""
    stance, evidence = classify(text)
    if stance is None:
        return row, SILENT, "", via, text
    return row, stance, evidence, via, text


def main(argv: list[str]) -> int:
    dry = "--dry-run" in argv
    apply_cuts = "--apply" in argv
    recheck = "--recheck" in argv
    missing_text = "--missing-text" in argv
    chained = "--chained" in argv          # a caller runs score_lens next
    limit = 0
    if "--limit" in argv:
        limit = int(argv[argv.index("--limit") + 1])

    flt = filters.JobFilter(load_config())
    if not flt.require_visa_sponsorship:
        print("targets.require_visa_sponsorship is not set — nothing to enforce.")
        return 0

    con = sqlite3.connect(str(DB))
    con.row_factory = sqlite3.Row
    # --missing-text widens the selection to rows whose stance is already
    # stored but whose body is not. Those rows were read before this pass kept
    # the text, so their stance is settled and only description_text is missing;
    # re-reading them is how the backlog gets filled without --recheck's
    # rewrite of every stance on the board.
    if recheck:
        where = ""
    elif missing_text:
        where = " AND (sponsorship IS NULL OR TRIM(COALESCE(description_text,'')) = '')"
    else:
        where = " AND sponsorship IS NULL"
    rows = [dict(r) for r in con.execute(
        "SELECT id, company_name, role_title, url FROM job_matches "
        "WHERE TRIM(COALESCE(status,'')) = '' AND TRIM(COALESCE(url,'')) <> ''" + where
        # Newest first. Oldest-first let a run's whole --limit go to the same
        # stale rows every time: on 16 December all 60 of the oldest were
        # closed Jobright postings, so the run read nothing and the week's new
        # rows were never reached.
        + " ORDER BY id DESC" + (f" LIMIT {limit}" if limit else ""))]
    print(f"reading {len(rows)} posting(s){' (dry-run)' if dry else ''}")

    found, refused, bodies, closed, unread = [], [], [], [], 0
    with cf.ThreadPoolExecutor(max_workers=_WORKERS) as ex:
        for row, stance, evidence, note, text in ex.map(_fetch, rows):
            # Kept whenever a body was actually read, independently of what the
            # stance turned out to be: a posting that says nothing about visas
            # still says everything else, and that is the half the lens reads.
            if text:
                bodies.append((text[:_TEXT_CAP], row["id"]))
            if stance is None:
                if note.startswith("closed:"):
                    closed.append(row)
                else:
                    unread += 1
                continue
            found.append((row, stance, evidence))
            if flt.sponsorship_excluded(stance):
                refused.append((row, evidence))

    silent = sum(1 for _, s, _ in found if s == SILENT)
    print(f"  read: {len(found)} ({silent} said nothing) · unreadable: {unread} · "
          f"closed: {len(closed)} · explicit refusals: {len(refused)}")
    # A closed posting is not a failed read, and it is not this pass's to
    # delete: removing rows from the board stays a reviewed step.
    if closed:
        print("  closed postings still on the board (remove after review):")
        for row in closed:
            print(f"    #{row['id']} {row['company_name'][:22]:<22} {row['role_title'][:40]}")
    print(f"  bodies read: {len(bodies)}"
          + (" (not stored — dry-run)" if dry else ""))
    for row, evidence in refused:
        print(f"    #{row['id']} {row['company_name'][:22]:<22} {row['role_title'][:40]}")
        print(f"        \"{evidence[:120]}\"")

    if dry:
        con.close()
        return len(refused)

    con.executemany(
        "UPDATE job_matches SET sponsorship = ?, sponsorship_evidence = ? WHERE id = ?",
        [(s, e[:400], r["id"]) for r, s, e in found])
    con.commit()
    print(f"  stored {len(found)} stance(s)")

    if bodies:
        con.executemany(
            "UPDATE job_matches SET description_text = ? WHERE id = ?", bodies)
        # A row that was scored without a body was scored on its title and its
        # city. Clearing the score — and only for the rows whose body this run
        # stored — hands them back to score_lens.py, which by default scores
        # exactly the rows where lens_score IS NULL. Nothing else on the board
        # is disturbed, and re-running this pass is idempotent.
        cur = con.execute(
            "UPDATE job_matches SET lens_tier = NULL, lens_score = NULL, "
            "lens_reasons = '' WHERE id IN (%s)"
            % ",".join("?" * len(bodies)), [i for _, i in bodies])
        con.commit()
        print(f"  stored {len(bodies)} posting body(ies) · "
              f"{cur.rowcount} row(s) reopened for scoring")
        if not chained:
            # Suppressed when a caller scores immediately after — main.py's
            # pipeline step does, and printing an instruction the log has
            # already carried out is worse than printing nothing.
            print("  next: python score_lens.py   (scores the reopened rows)")

    if apply_cuts:
        # Every undecided refusal, not only the ones read on this run — the
        # default pass reads only rows lacking a value, which is most of them.
        cur = con.execute(
            "UPDATE job_matches SET status = 'Not Interested', "
            "notes = TRIM(COALESCE(notes,'') || ' [no visa sponsorship]') "
            "WHERE TRIM(COALESCE(status,'')) = '' AND sponsorship = ?", (REFUSED,))
        con.commit()
        print(f"  filed {cur.rowcount} row(s) as Not Interested")
    elif refused:
        print("  (not filed — pass --apply to act on them)")
    con.close()
    return len(refused)


if __name__ == "__main__":
    sys.exit(0 if main(sys.argv[1:]) >= 0 else 1)
