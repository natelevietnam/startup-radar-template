"""Read each posting's stated product-experience requirement and store it.

No feed supplies this. `company_description` is a metadata blurb the source
adapters assemble from industry, level and comp — the years requirement exists
only in the posting body, so it has to be fetched.

Coverage is partial by nature: roughly half of postings are client-rendered
shells whose requirements never appear in the fetched HTML. That is fine, and
it is the reason for the central rule here:

    a requirement that could not be read is NOT a requirement that was exceeded

Rows we cannot parse keep `years_required = NULL` and are never excluded.

Three things the parser is careful about, each learned from a real posting:

  * "3-5+ years of product management" is a RANGE — the bar is its lower bound
    (3), not 5. Taking the upper bound would over-exclude.
  * Visa states "8 or more years" as a basic qualification and "9 or more" as
    preferred. A "preferred" bar is not the requirement, so anything following
    preferred/nice-to-have/bonus wording is skipped.
  * "8+ years of relevant work experience" is not a claim about product
    experience. Generic years are recorded separately and never drive exclusion.

Usage:
    python enrich_experience.py [--dry-run] [--apply] [--limit N] [--recheck]

    (default)   fetch and store the requirement for rows that lack one
    --dry-run   report what would be stored, write nothing
    --apply     additionally file rows above the cap as Not Interested
    --recheck   re-fetch rows already carrying a value
"""

from __future__ import annotations

import concurrent.futures as cf
import re
import sqlite3
import sys
from pathlib import Path

import requests

import database
import filters
from config_loader import load_config

ROOT = Path(__file__).resolve().parent
DB = ROOT / "startup_radar.db"

_UA = {
    "User-Agent": ("Mozilla/5.0 (Macintosh; Intel Mac OS X 10_15_7) "
                   "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/124.0 Safari/537.36"),
    "Accept-Language": "en-US,en;q=0.9",
}
_TIMEOUT = 12
_WORKERS = 6

# "3-5+ years", "8 or more years", "minimum of 6 years", "at least 5 years"
_WORD_NUM = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6,
             "seven": 7, "eight": 8, "nine": 9, "ten": 10}
_NUM = re.compile(
    r"(?:minimum(?:\s+of)?\s+|at\s+least\s+)?"
    r"(?:(\d{1,2})\s*[-–to]{1,3}\s*)?(\d{1,2}|one|two|three|four|five|six|seven|eight|nine|ten)\s*(?:\+|or\s+more|plus)?\s*year",
    re.IGNORECASE,
)


def _as_years(token: str) -> "int | None":
    """A digit or a word. Novant Health asks for "Minimum two years
    Technology Product Management", which a digits-only pattern cannot see."""
    token = (token or "").lower()
    if token.isdigit():
        return int(token)
    return _WORD_NUM.get(token)
_PREFERRED = re.compile(r"(preferred|nice[- ]to[- ]have|bonus|desired|a plus)", re.IGNORECASE)
# The requirement must be ABOUT product work, not merely mention the word. Google
# writes "8 years of work experience using analytics to solve product or business
# problems" — there "product" modifies *problems*, and the bar is generic work
# experience. Salesforce writes "8+ years technical program management, product
# operations" — program management, not product management. Both were false
# positives until this demanded an actual product-practitioner phrase.
# "experience" belongs beside the practitioner nouns: Charles Schwab asks for
# "5+ years of direct product experience" alongside "7-10+ years of professional
# IT or Product development experience", and without it the real product bar read
# as generic while the IT one read as nothing. "product development experience"
# still does not match, because the words are not adjacent — which is the
# distinction that makes this safe.
_PRODUCT = re.compile(
    r"\bproduct\s+(?:management|manager|leadership|owner|strategy|experience)\b",
    re.IGNORECASE)
# The degree-conditional alternative. Expedia writes "Bachelor's degree with 8+
# years of industry product management experience, or a master's degree with 6+
# years" — the bar is six, and the second branch does not repeat the phrase, so
# the product matcher only ever saw the eight. Where a branch does repeat it, the
# existing minimum already wins; this is for where it does not.
_DEGREE_BRANCH = re.compile(
    r"\bor\b[^.]{0,60}?\b(?:master|mba|advanced|bachelor|phd|doctorate|graduate)"
    r"[^.]{0,40}?(\d{1,2})\s*(?:\+|or\s+more|plus)?\s*year",
    re.IGNORECASE)
# "PayPal has been revolutionizing commerce globally for more than 25 years" is
# a company-history sentence, not a requirement.
_COMPANY_AGE = re.compile(
    r"(has been|have been|for (over|more than|nearly)|founded|since\s+(19|20)\d\d"
    r"|our history|we have spent)", re.IGNORECASE)


def extract(html: str) -> tuple[int | None, int | None, str]:
    """(product_years, generic_years, evidence). None where nothing was read."""
    text = re.sub(r"<[^>]+>", " ", html or "")
    text = re.sub(r"\s+", " ", text)
    prod = gen = None
    evidence = ""
    for m in _NUM.finditer(text):
        lo, hi = m.group(1), m.group(2)
        years = _as_years(lo) or _as_years(hi)     # a range means its lower bound
        if years is None or not 1 <= years <= 25:
            continue
        before = text[max(0, m.start() - 170):m.start()]
        if _PREFERRED.search(before[-170:]):
            continue                               # a preferred bar is not the bar
        if _COMPANY_AGE.search(before[-60:]):
            continue                               # the company's age, not your bar
        # A tight window on purpose. At 90 characters PayPal's "has been
        # revolutionizing commerce for more than 25 years ... seeking a seasoned
        # product manager" read as a 25-year requirement: the company's age and
        # an unrelated later mention of "product manager". The requirement phrase
        # is always adjacent — "years of product management", "years as a product
        # manager" — so 45 characters is enough and 90 is not safe.
        after = text[m.end():m.end() + 45]
        if _PRODUCT.search(after):
            # "...8+ years of product management experience, or a master's degree
            # with 6+ years" states one bar twice, and the lower branch is the
            # bar. Looked for only once the product phrase has matched, and only
            # just after it, so an unrelated "or" later in the posting cannot
            # pull the number down.
            branch = _DEGREE_BRANCH.search(text[m.end():m.end() + 160])
            if branch:
                alt = _as_years(branch.group(1))
                if alt is not None and 1 <= alt < years:
                    years = alt
            if prod is None or years < prod:
                prod = years
                evidence = (before[-70:] + m.group(0) + after[:70]).strip()
        elif gen is None or years < gen:
            gen = years
    return prod, gen, evidence


def _fetch(row: dict) -> tuple[dict, int | None, str, str]:
    # The body is usually already here. `enrich_sponsorship` stores every
    # posting it reads on `description_text`, through a reader chain that asks
    # the ATS API first and falls back to structured data — so the stored text
    # is both free and better than anything a bare fetch of the page returns.
    # Re-fetching it spent a request per row and re-read a client-rendered shell
    # for the boards whose requirements only the API serves.
    stored = (row.get("description_text") or "").strip()
    if len(stored) >= 400:
        prod, gen, evidence = extract(stored)
        if prod is None:
            return row, None, "", ("stored, generic %dy only" % gen) if gen else "stored, no requirement found"
        return row, prod, evidence, "stored"
    try:
        resp = requests.get(row["url"], headers=_UA, timeout=_TIMEOUT)
    except Exception as exc:                       # timeout, DNS, TLS — unreadable
        return row, None, "", type(exc).__name__
    if resp.status_code != 200:
        return row, None, "", f"HTTP {resp.status_code}"
    prod, gen, evidence = extract(resp.text)
    if prod is None:
        return row, None, "", ("generic %dy only" % gen) if gen else "no requirement found"
    return row, prod, evidence, "ok"


def main(argv: list[str]) -> int:
    dry = "--dry-run" in argv
    apply_cuts = "--apply" in argv
    recheck = "--recheck" in argv
    limit = 0
    if "--limit" in argv:
        limit = int(argv[argv.index("--limit") + 1])

    flt = filters.JobFilter(load_config())
    if flt.max_years_experience is None:
        print("targets.max_years_experience is not set — nothing to enforce.")
        return 0

    con = sqlite3.connect(DB)
    con.row_factory = sqlite3.Row
    where = "" if recheck else " AND years_required IS NULL"
    rows = [dict(r) for r in con.execute(
        "SELECT id, company_name, role_title, url, description_text FROM job_matches "
        "WHERE TRIM(COALESCE(status,'')) = '' AND TRIM(COALESCE(url,'')) <> ''" + where
        + " ORDER BY id" + (f" LIMIT {limit}" if limit else ""))]
    print(f"reading {len(rows)} posting(s) · cap {flt.max_years_experience}y"
          f"{' (dry-run)' if dry else ''}")

    found, over, soft, cleared, unread = [], [], [], [], 0
    with cf.ThreadPoolExecutor(max_workers=_WORKERS) as ex:
        for row, years, evidence, note in ex.map(_fetch, rows):
            if years is None:
                unread += 1
                # On a recheck a row may already carry a value that the current
                # parser no longer produces — a tightened rule, or a posting that
                # changed. Leaving it would keep enforcing a figure nothing
                # supports, so the stale value is cleared. Only when the page was
                # actually readable: a timeout must not erase good data.
                if recheck and note.startswith(("no requirement", "generic")):
                    cleared.append(row)
                continue
            found.append((row, years, evidence))
            if flt.experience_excluded(years):
                over.append((row, years, evidence))
            elif flt.experience_deprioritized(years):
                soft.append((row, years, evidence))

    print(f"  requirement read: {len(found)} · unreadable: {unread} · "
          f"above the cap: {len(over)} · above the band: {len(soft)}"
          + (f" · stale values to clear: {len(cleared)}" if cleared else ""))
    for label, bucket in (("CUT ", over), ("LOW ", soft)):
        for row, years, _ in sorted(bucket, key=lambda t: -t[1]):
            print(f"    {label}{years:>2}y  #{row['id']} "
                  f"{row['company_name'][:22]:<22} {row['role_title'][:44]}")

    if dry:
        return len(over) + len(soft)

    con.executemany(
        "UPDATE job_matches SET years_required = ?, years_evidence = ? WHERE id = ?",
        [(y, e[:400], r["id"]) for r, y, e in found])
    if cleared:
        con.executemany(
            "UPDATE job_matches SET years_required = NULL, years_evidence = '' "
            "WHERE id = ?", [(r["id"],) for r in cleared])
    con.commit()
    print(f"  stored {len(found)} requirement(s)"
          + (f", cleared {len(cleared)}" if cleared else ""))

    if apply_cuts:
        # Every undecided row above the bar, not only the ones read on this run.
        # Without this, --apply silently skipped rows enriched earlier — which is
        # most of them, since the default pass only reads rows lacking a value.
        cur = con.execute(
            "UPDATE job_matches SET status = 'Not Interested', "
            "notes = TRIM(COALESCE(notes,'') || ' [over " + str(flt.max_years_experience)
            + "y product experience]') "
            "WHERE TRIM(COALESCE(status,'')) = '' AND years_required > ?",
            (flt.max_years_experience,))
        con.commit()
        print(f"  filed {cur.rowcount} row(s) as Not Interested")

        # The middle band is demoted, never filed. A 6-year req against a
        # 5-year band is a question to ask the hiring manager, not a reason to
        # take the row off the board — so it stays, marked Low, with the figure
        # in the notes. Rows already carrying a priority are left alone: those
        # marks are decisions, and this rule must not overwrite one.
        if flt.soft_years_experience is not None and \
                flt.soft_years_experience < (flt.max_years_experience or 0):
            cur = con.execute(
                "UPDATE job_matches SET priority = 'Low', "
                "notes = TRIM(COALESCE(notes,'') || ' [above the "
                + str(flt.soft_years_experience) + "y band]') "
                "WHERE TRIM(COALESCE(status,'')) = '' "
                "AND TRIM(COALESCE(priority,'')) <> 'Low' "
                "AND years_required > ? AND years_required <= ?",
                (flt.soft_years_experience, flt.max_years_experience))
            con.commit()
            print(f"  marked {cur.rowcount} row(s) Low (above the band, kept)")
    elif over or soft:
        print("  (nothing written — pass --apply to act on them)")
    con.close()
    return len(over)


if __name__ == "__main__":
    sys.exit(0 if main(sys.argv[1:]) >= 0 else 1)
