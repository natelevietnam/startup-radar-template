"""Startup Radar — pipeline entry point.

Runs enabled sources from config.yaml, filters results by user criteria,
and writes matches to SQLite (and optionally Google Sheets).
"""

import re
import sys
from datetime import datetime

from config_loader import load_config
from filters import StartupFilter
from models import Startup
import database


def _dedup(startups: list[Startup]) -> list[Startup]:
    seen: set[str] = set()
    out: list[Startup] = []
    for s in startups:
        key = re.sub(r"[\s.\-]+", "", s.company_name.lower())
        if key and key not in seen:
            seen.add(key)
            out.append(s)
    return out


def _record(failures: list, label: str, exc: Exception) -> None:
    """Print a source failure and remember it so run() can exit non-zero.

    Sources are deliberately isolated — one dead feed must not stop the others
    — but a caught exception used to leave the exit code at 0. That meant the
    GitHub Actions cron reported success for eight consecutive days while every
    Gmail-backed source was failing on an expired OAuth token, and nothing
    surfaced it. Collect failures here and fail the run at the end instead, so
    the scheduler emails on the first bad day rather than the thirtieth.
    """
    print(f"  {label} failed: {exc}")
    failures.append((label, str(exc)))


def enrich_postings(cfg: dict) -> None:
    """Read each undecided posting, store its text, then score what was read.

    Both passes existed only as scripts a human ran by hand, which meant the cloud
    produced rows nobody had read. On 2026-10-16 its database held 1,916 job rows
    and exactly 4 posting bodies — all 4 from the board poller, which stores
    descriptions at ingest. Every other row reached the board with description_text
    empty, so job_lens scored a title and a city and said so: "No posting body
    stored — signals could not be read" on 80 of 83 undecided rows, 40 of them
    landing on the identical score of 20.

    Order matters. The enricher stores each body and clears lens_score on the rows
    it filled; score_lens then scores exactly those, because by default it reads
    WHERE lens_score IS NULL. Running them the other way round scores the rows
    before their text exists.

    Capped, because this is the only step in the run that fetches one URL per row.
    At 4 workers and a 15-second timeout, 60 postings sits well inside daily_run's
    15-minute limit; raise `enrichment.max_postings_per_run` to clear a backlog
    faster.

    Neither pass joins `failures`: both read postings over the network, and a board
    that scored nothing today is not a broken run. They warn, like the duplicate
    report.
    """
    enrich_cfg = cfg.get("enrichment") or {}
    if not enrich_cfg.get("enabled", True):
        return
    cap = int(enrich_cfg.get("max_postings_per_run", 60))
    argv = ["--missing-text", "--limit", str(cap), "--chained"]
    # Off by default: filing a refusal sets status on the user's board, and an
    # unattended run should surface that decision rather than take it.
    if enrich_cfg.get("file_refusals"):
        argv.append("--apply")
    print("\n[Postings] Reading bodies and sponsorship stances...")
    try:
        import enrich_sponsorship
        enrich_sponsorship.main(argv)
    except Exception as e:
        print(f"  Posting enrichment skipped: {e}")
    if not (cfg.get("job_matching") or {}).get("enabled"):
        return
    try:
        import score_lens
        score_lens.main([])
    except Exception as e:
        print(f"  Lens scoring skipped: {e}")


def run() -> int:
    print("=" * 60)
    print("Startup Radar")
    print(f"Run time: {datetime.now().strftime('%Y-%m-%d %H:%M:%S')}")
    print("=" * 60)

    cfg = load_config()

    output_cfg = cfg.get("output", {})
    sqlite_cfg = output_cfg.get("sqlite", {})
    if sqlite_cfg.get("enabled", True) and sqlite_cfg.get("path"):
        database.set_db_path(sqlite_cfg["path"])

    database.init_db()

    all_startups: list[Startup] = []
    failures: list = []
    sources_cfg = cfg.get("sources", {})

    # --- RSS ---
    rss_cfg = sources_cfg.get("rss", {})
    if rss_cfg.get("enabled"):
        print("\n[RSS] Fetching...")
        from sources import rss
        found = rss.fetch_all(rss_cfg.get("feeds", []))
        print(f"  {len(found)} candidate(s)")
        all_startups.extend(found)

    # --- Hacker News ---
    hn_cfg = sources_cfg.get("hackernews", {})
    if hn_cfg.get("enabled"):
        print("\n[HN] Fetching...")
        from sources import hackernews
        found = hackernews.fetch(
            hn_cfg.get("queries", []),
            lookback_hours=int(hn_cfg.get("lookback_hours", 48)),
        )
        print(f"  {len(found)} candidate(s)")
        all_startups.extend(found)

    # --- SEC EDGAR ---
    edgar_cfg = sources_cfg.get("sec_edgar", {})
    if edgar_cfg.get("enabled"):
        print("\n[EDGAR] Fetching Form D filings...")
        from sources import sec_edgar
        user_cfg = cfg.get("user", {})
        ua_name = user_cfg.get("name") or "Startup Radar"
        ua_email = user_cfg.get("email") or ""
        user_agent = f"{ua_name} {ua_email}".strip() if ua_email else None
        found = sec_edgar.fetch(
            lookback_days=int(edgar_cfg.get("lookback_days", 7)),
            min_amount_musd=float(edgar_cfg.get("min_amount_musd", 5)),
            sic_codes=edgar_cfg.get("industry_sic_codes") or None,
            user_agent=user_agent,
        )
        print(f"  {len(found)} candidate(s)")
        all_startups.extend(found)

    # --- Optional: Gmail ---
    gmail_cfg = sources_cfg.get("gmail", {})
    if gmail_cfg.get("enabled"):
        print("\n[Gmail] Fetching...")
        try:
            from sources import gmail as gmail_src
            found = gmail_src.fetch(gmail_cfg)
            print(f"  {len(found)} candidate(s)")
            all_startups.extend(found)
        except Exception as e:
            _record(failures, "Gmail source", e)

    # --- Optional: ApplyFYI (curated company directory -> startups watchlist) ---
    afy_cfg = sources_cfg.get("applyfyi", {})
    if afy_cfg.get("enabled"):
        print("\n[ApplyFYI] Fetching...")
        try:
            from sources import applyfyi
            from filters import JobFilter
            companies = applyfyi.fetch(afy_cfg)
            print(f"  {len(companies)} curated company(ies)")
            if companies:
                flt = JobFilter(cfg)  # reuse excluded_companies patterns
                existing = database.get_existing_companies()
                rejected = database.get_rejected_companies()
                fresh = [
                    c for c in companies
                    if not flt.company_excluded(c.company_name)
                    and c.company_name.lower().strip() not in existing
                    and c.company_name.lower().strip() not in rejected
                ]
                if fresh:
                    added = database.insert_startups(fresh)
                    print(f"  Added {added} new company(ies) to watchlist")
                    for c in fresh[:10]:
                        stage = f" | {c.funding_stage}" if c.funding_stage else ""
                        print(f"    {c.company_name}{stage}  [{c.location}]")
                    if len(fresh) > 10:
                        print(f"    ... and {len(fresh) - 10} more")
                else:
                    print("  No new companies to add")
        except Exception as e:
            _record(failures, "ApplyFYI source", e)

    # --- Optional: Ali Rohde Jobs (newsletter companies -> startups watchlist) ---
    alr_cfg = sources_cfg.get("alirohde", {})
    if alr_cfg.get("enabled"):
        print("\n[Ali Rohde] Fetching...")
        try:
            from sources import alirohde
            from filters import JobFilter
            companies = alirohde.fetch(alr_cfg)
            print(f"  {len(companies)} tagged company(ies)")
            if companies:
                flt = JobFilter(cfg)  # reuse excluded_companies patterns
                existing = database.get_existing_companies()
                rejected = database.get_rejected_companies()
                fresh = [
                    c for c in companies
                    if not flt.company_excluded(c.company_name)
                    and c.company_name.lower().strip() not in existing
                    and c.company_name.lower().strip() not in rejected
                ]
                if fresh:
                    added = database.insert_startups(fresh)
                    print(f"  Added {added} new company(ies) to watchlist")
                    for c in fresh[:10]:
                        stage = f" | {c.funding_stage}" if c.funding_stage else ""
                        print(f"    {c.company_name}{stage}  [{c.location}]")
                    if len(fresh) > 10:
                        print(f"    ... and {len(fresh) - 10} more")
                else:
                    print("  No new companies to add")
        except Exception as e:
            _record(failures, "Ali Rohde source", e)

    # --- Optional: startups.gallery newsletter -> startups watchlist ---
    sg_cfg = sources_cfg.get("startups_gallery", {})
    if sg_cfg.get("enabled"):
        print("\n[Startups Gallery] Fetching...")
        try:
            from sources import startups_gallery
            from filters import JobFilter
            companies = startups_gallery.fetch(sg_cfg)
            print(f"  {len(companies)} funded company(ies)")
            if companies:
                flt = JobFilter(cfg)  # reuse excluded_companies patterns
                existing = database.get_existing_companies()
                rejected = database.get_rejected_companies()
                fresh = [
                    c for c in companies
                    if not flt.company_excluded(c.company_name)
                    and c.company_name.lower().strip() not in existing
                    and c.company_name.lower().strip() not in rejected
                ]
                if fresh:
                    added = database.insert_startups(fresh)
                    print(f"  Added {added} new company(ies) to watchlist")
                    for c in fresh[:10]:
                        stage = f" | {c.funding_stage}" if c.funding_stage else ""
                        amt = f" | {c.amount_raised}" if c.amount_raised else ""
                        print(f"    {c.company_name}{stage}{amt}")
                    if len(fresh) > 10:
                        print(f"    ... and {len(fresh) - 10} more")
                else:
                    print("  No new companies to add")
        except Exception as e:
            _record(failures, "Startups Gallery source", e)

    # --- Optional: NewPMJobs.com (public PM job board API -> job_matches) ---
    npj_cfg = sources_cfg.get("newpmjobs", {})
    if npj_cfg.get("enabled"):
        print("\n[NewPMJobs] Fetching...")
        try:
            from sources import newpmjobs
            from filters import JobFilter
            jobs = newpmjobs.fetch(npj_cfg)
            print(f"  {len(jobs)} active PM role(s)")
            flt = JobFilter(cfg)
            # Hard gate — `excluded_companies` applies to job listings too,
            # not just the startups watchlist. Without this a blacklisted
            # company's roles still land in job_matches.
            _n = len(jobs)
            jobs = [j for j in jobs if not flt.company_excluded(j.get("company_name", ""))]
            if len(jobs) != _n:
                print(f"  {len(jobs)} after company exclusion ({_n - len(jobs)} dropped)")
            _n = len(jobs)
            jobs = [
                j for j in jobs
                if not flt.seniority_excluded(
                    j.get("role_title", ""), j.get("company_description", "")
                )
            ]
            if len(jobs) != _n:
                print(f"  {len(jobs)} after seniority exclusion ({_n - len(jobs)} dropped)")
            # Hard gate — targets.roles is a POSITIVE requirement, and nothing was
            # enforcing it. seniority_excluded only rejects listed shapes, so any
            # title it does not name sailed through however far it sat from the
            # target: "Product Lead" matches neither "product manager" nor
            # "product management", is not in seniority_exclusions (which names
            # "lead product manager", a different string), and matches none of the
            # title_exclusion_patterns, so it landed as a normal row. 57 rows on
            # the board fail this gate, 14 of them arriving after the 2026-09-09
            # narrowing that was meant to drop exactly that shape.
            #
            # JobFilter.passes() has always applied role_matches, but nothing calls
            # it for jobs — the gate existed and never ran, the same way
            # same_company_candidates never ran before #31.
            _n = len(jobs)
            jobs = [j for j in jobs if flt.role_matches(j.get("role_title", ""))]
            if len(jobs) != _n:
                print(f"  {len(jobs)} after role gate ({_n - len(jobs)} dropped)")
            # Hard gate — applies even to sources that skip location filtering.
            _n = len(jobs)
            jobs = [j for j in jobs if not flt.location_excluded(j.get("location", ""))]
            if len(jobs) != _n:
                print(f"  {len(jobs)} after non-US remote exclusion ({_n - len(jobs)} dropped)")
            if jobs and npj_cfg.get("location_filter", True):
                jobs = [j for j in jobs if flt.location_matches(j["location"])]
                print(f"  {len(jobs)} after location filter")
            if jobs:
                existing_keys = database.get_existing_job_keys()
                fresh = [
                    j for j in jobs
                    if f"{j['company_name'].lower().strip()}|{j['role_title'].lower().strip()}" not in existing_keys
                ]
                if fresh:
                    added = database.insert_job_matches(fresh)
                    print(f"  Added {added} new job(s) to SQLite")
                    for j in fresh[:10]:
                        loc = f" | {j['location'][:30]}" if j.get("location") else ""
                        print(f"    {j['company_name']} | {j['role_title'][:50]}{loc}")
                    if len(fresh) > 10:
                        print(f"    ... and {len(fresh) - 10} more")
                else:
                    print("  No new jobs to add")
        except Exception as e:
            _record(failures, "NewPMJobs source", e)

    # --- Optional: Remote OK (public remote job board API -> job_matches) ---
    rok_cfg = sources_cfg.get("remoteok", {})
    if rok_cfg.get("enabled"):
        print("\n[Remote OK] Fetching...")
        try:
            from sources import remoteok
            from filters import JobFilter
            jobs = remoteok.fetch(rok_cfg)
            print(f"  {len(jobs)} matching role(s)")
            flt = JobFilter(cfg)
            # Hard gate — `excluded_companies` applies to job listings too,
            # not just the startups watchlist. Without this a blacklisted
            # company's roles still land in job_matches.
            _n = len(jobs)
            jobs = [j for j in jobs if not flt.company_excluded(j.get("company_name", ""))]
            if len(jobs) != _n:
                print(f"  {len(jobs)} after company exclusion ({_n - len(jobs)} dropped)")
            _n = len(jobs)
            jobs = [
                j for j in jobs
                if not flt.seniority_excluded(
                    j.get("role_title", ""), j.get("company_description", "")
                )
            ]
            if len(jobs) != _n:
                print(f"  {len(jobs)} after seniority exclusion ({_n - len(jobs)} dropped)")
            # Hard gate — targets.roles is a POSITIVE requirement, and nothing was
            # enforcing it. seniority_excluded only rejects listed shapes, so any
            # title it does not name sailed through however far it sat from the
            # target: "Product Lead" matches neither "product manager" nor
            # "product management", is not in seniority_exclusions (which names
            # "lead product manager", a different string), and matches none of the
            # title_exclusion_patterns, so it landed as a normal row. 57 rows on
            # the board fail this gate, 14 of them arriving after the 2026-09-09
            # narrowing that was meant to drop exactly that shape.
            #
            # JobFilter.passes() has always applied role_matches, but nothing calls
            # it for jobs — the gate existed and never ran, the same way
            # same_company_candidates never ran before #31.
            _n = len(jobs)
            jobs = [j for j in jobs if flt.role_matches(j.get("role_title", ""))]
            if len(jobs) != _n:
                print(f"  {len(jobs)} after role gate ({_n - len(jobs)} dropped)")
            # Hard gate — applies even to sources that skip location filtering.
            _n = len(jobs)
            jobs = [j for j in jobs if not flt.location_excluded(j.get("location", ""))]
            if len(jobs) != _n:
                print(f"  {len(jobs)} after non-US remote exclusion ({_n - len(jobs)} dropped)")
            if jobs and rok_cfg.get("location_filter", True):
                jobs = [j for j in jobs if flt.location_matches(j["location"])]
                print(f"  {len(jobs)} after location filter")
            if jobs:
                existing_keys = database.get_existing_job_keys()
                fresh = [
                    j for j in jobs
                    if f"{j['company_name'].lower().strip()}|{j['role_title'].lower().strip()}" not in existing_keys
                ]
                if fresh:
                    added = database.insert_job_matches(fresh)
                    print(f"  Added {added} new job(s) to SQLite")
                    for j in fresh[:10]:
                        loc = f" | {j['location'][:30]}" if j.get("location") else ""
                        print(f"    {j['company_name']} | {j['role_title'][:50]}{loc}")
                    if len(fresh) > 10:
                        print(f"    ... and {len(fresh) - 10} more")
                else:
                    print("  No new jobs to add")
        except Exception as e:
            _record(failures, "Remote OK source", e)

    # --- Optional: Work at a Startup / YC (authenticated -> job_matches) ---
    waas_cfg = sources_cfg.get("workatastartup", {})
    if waas_cfg.get("enabled"):
        print("\n[WaaS] Fetching...")
        try:
            from sources import workatastartup
            from filters import JobFilter
            jobs = workatastartup.fetch(waas_cfg)
            print(f"  {len(jobs)} PM role(s)")
            flt = JobFilter(cfg)
            # Hard gate — `excluded_companies` applies to job listings too,
            # not just the startups watchlist. Without this a blacklisted
            # company's roles still land in job_matches.
            _n = len(jobs)
            jobs = [j for j in jobs if not flt.company_excluded(j.get("company_name", ""))]
            if len(jobs) != _n:
                print(f"  {len(jobs)} after company exclusion ({_n - len(jobs)} dropped)")
            _n = len(jobs)
            jobs = [
                j for j in jobs
                if not flt.seniority_excluded(
                    j.get("role_title", ""), j.get("company_description", "")
                )
            ]
            if len(jobs) != _n:
                print(f"  {len(jobs)} after seniority exclusion ({_n - len(jobs)} dropped)")
            # Hard gate — targets.roles is a POSITIVE requirement, and nothing was
            # enforcing it. seniority_excluded only rejects listed shapes, so any
            # title it does not name sailed through however far it sat from the
            # target: "Product Lead" matches neither "product manager" nor
            # "product management", is not in seniority_exclusions (which names
            # "lead product manager", a different string), and matches none of the
            # title_exclusion_patterns, so it landed as a normal row. 57 rows on
            # the board fail this gate, 14 of them arriving after the 2026-09-09
            # narrowing that was meant to drop exactly that shape.
            #
            # JobFilter.passes() has always applied role_matches, but nothing calls
            # it for jobs — the gate existed and never ran, the same way
            # same_company_candidates never ran before #31.
            _n = len(jobs)
            jobs = [j for j in jobs if flt.role_matches(j.get("role_title", ""))]
            if len(jobs) != _n:
                print(f"  {len(jobs)} after role gate ({_n - len(jobs)} dropped)")
            # Hard gate — applies even to sources that skip location filtering.
            _n = len(jobs)
            jobs = [j for j in jobs if not flt.location_excluded(j.get("location", ""))]
            if len(jobs) != _n:
                print(f"  {len(jobs)} after non-US remote exclusion ({_n - len(jobs)} dropped)")
            if jobs and waas_cfg.get("location_filter", False):
                jobs = [j for j in jobs if flt.location_matches(j["location"])]
                print(f"  {len(jobs)} after location filter")
            if jobs:
                existing_keys = database.get_existing_job_keys()
                fresh = [
                    j for j in jobs
                    if f"{j['company_name'].lower().strip()}|{j['role_title'].lower().strip()}" not in existing_keys
                ]
                if fresh:
                    added = database.insert_job_matches(fresh)
                    print(f"  Added {added} new job(s) to SQLite")
                    for j in fresh[:10]:
                        loc = f" | {j['location'][:30]}" if j.get("location") else ""
                        print(f"    {j['company_name']} | {j['role_title'][:50]}{loc}")
                    if len(fresh) > 10:
                        print(f"    ... and {len(fresh) - 10} more")
                else:
                    print("  No new jobs to add")
        except Exception as e:
            _record(failures, "WaaS source", e)

    # --- Optional: Gmail jobs (recruiter emails -> job_matches) ---
    jobs_cfg = sources_cfg.get("gmail_jobs", {})
    if jobs_cfg.get("enabled"):
        print("\n[Gmail Jobs] Fetching...")
        try:
            from sources import gmail_jobs
            from filters import JobFilter
            jobs = gmail_jobs.fetch(jobs_cfg)
            print(f"  {len(jobs)} role candidate(s)")
            flt = JobFilter(cfg)
            # Hard gate — `excluded_companies` applies to job listings too,
            # not just the startups watchlist. Without this a blacklisted
            # company's roles still land in job_matches.
            _n = len(jobs)
            jobs = [j for j in jobs if not flt.company_excluded(j.get("company_name", ""))]
            if len(jobs) != _n:
                print(f"  {len(jobs)} after company exclusion ({_n - len(jobs)} dropped)")
            _n = len(jobs)
            jobs = [
                j for j in jobs
                if not flt.seniority_excluded(
                    j.get("role_title", ""), j.get("company_description", "")
                )
            ]
            if len(jobs) != _n:
                print(f"  {len(jobs)} after seniority exclusion ({_n - len(jobs)} dropped)")
            # Hard gate — targets.roles is a POSITIVE requirement, and nothing was
            # enforcing it. seniority_excluded only rejects listed shapes, so any
            # title it does not name sailed through however far it sat from the
            # target: "Product Lead" matches neither "product manager" nor
            # "product management", is not in seniority_exclusions (which names
            # "lead product manager", a different string), and matches none of the
            # title_exclusion_patterns, so it landed as a normal row. 57 rows on
            # the board fail this gate, 14 of them arriving after the 2026-09-09
            # narrowing that was meant to drop exactly that shape.
            #
            # JobFilter.passes() has always applied role_matches, but nothing calls
            # it for jobs — the gate existed and never ran, the same way
            # same_company_candidates never ran before #31.
            _n = len(jobs)
            jobs = [j for j in jobs if flt.role_matches(j.get("role_title", ""))]
            if len(jobs) != _n:
                print(f"  {len(jobs)} after role gate ({_n - len(jobs)} dropped)")
            # Hard gate — applies even to sources that skip location filtering.
            _n = len(jobs)
            jobs = [j for j in jobs if not flt.location_excluded(j.get("location", ""))]
            if len(jobs) != _n:
                print(f"  {len(jobs)} after non-US remote exclusion ({_n - len(jobs)} dropped)")
            # Location-gate only the sources listed in config. Broad feeds
            # (LinkedIn alerts) need it; curated recruiter mail does not.
            _gated = set(jobs_cfg.get("location_filtered_sources", []) or [])
            if jobs and _gated:
                _n = len(jobs)
                jobs = [
                    j for j in jobs
                    if j.get("source") not in _gated
                    or flt.location_matches(j.get("location", ""))
                ]
                if len(jobs) != _n:
                    print(f"  {len(jobs)} after location filter ({_n - len(jobs)} dropped)")
            if jobs:
                existing_keys = database.get_existing_job_keys()
                fresh = [
                    j for j in jobs
                    if f"{j['company_name'].lower().strip()}|{j['role_title'].lower().strip()}" not in existing_keys
                ]
                if fresh:
                    added = database.insert_job_matches(fresh)
                    print(f"  Added {added} new job(s) to SQLite")
                    for j in fresh:
                        loc = f" | {j['location']}" if j.get("location") else ""
                        print(f"    {j['company_name']} | {j['role_title']}{loc}")
                else:
                    print("  No new jobs to add")
        except Exception as e:
            _record(failures, "Gmail jobs source", e)

    # --- Optional: WaaS inbound messages (company DMs -> tracker leads) ---
    waasmsg_cfg = sources_cfg.get("waas_messages", {})
    if waasmsg_cfg.get("enabled"):
        print("\n[WaaS Inbound] Fetching...")
        try:
            from sources import waas_messages
            leads = waas_messages.fetch(waasmsg_cfg)
            if leads:
                print(f"  Logged {len(leads)} inbound lead(s) to the tracker:")
                for l in leads:
                    who = f"{l['contact_name']}" + (f" ({l['contact_title']})" if l['contact_title'] else "")
                    print(f"    {l['company_name']} — {who}")
            else:
                print("  No new inbound messages")
        except Exception as e:
            _record(failures, "WaaS Inbound source", e)

    # --- Optional: ATS board polling (tracked companies -> job_matches) ---
    # Runs after company discovery because it depends on the company list, per
    # the spec. Resolution and polling are both capped and both cached, so this
    # block has a bounded cost even on a 460-company watchlist.
    jm_cfg = cfg.get("job_matching") or {}
    if jm_cfg.get("enabled"):
        print("\n[ATS boards] Resolving and polling...")
        try:
            import job_lens
            import score_lens
            from filters import JobFilter
            from sources.jobs import resolve as board_resolve

            flt = JobFilter(cfg)
            dossiers = score_lens._dossiers()
            rank = {k: d.get("score") for k, d in dossiers.items()
                    if isinstance(d.get("score"), (int, float))}

            cap = int(jm_cfg.get("max_resolutions_per_run", 35))
            attempts = board_resolve.resolve_pending(limit=cap, rank=rank)
            ok = [a for a in attempts if a.get("ok")]
            print(f"  resolved {len(ok)}/{len(attempts)} attempted "
                  f"(cap {cap}) · {len(database.resolved_boards())} boards known")

            jobs = board_resolve.poll_resolved()
            print(f"  {len(jobs)} posting(s) across all resolved boards")

            # Stamped from the UNFILTERED list, and before the gates below: the
            # fact being recorded is "the board still lists this req", which is
            # true whether or not the row clears the lens floor or the location
            # gate. Stored rows the poll re-saw are the whole point, and
            # insert_job_matches skips exactly those.
            seen = database.mark_seen(jobs)
            print(f"  {seen} stored row(s) confirmed still on their board")

            # The same hard gates every feed goes through. A board hands over
            # everything a company has open, most of which is not a PM role.
            _n = len(jobs)
            jobs = [j for j in jobs if not flt.company_excluded(j.get("company_name", ""))]
            jobs = [j for j in jobs if not flt.seniority_excluded(
                j.get("role_title", ""), j.get("company_description", ""))]
            # location_matches, not location_excluded. The latter reads like a
            # location gate and is not one: its own docstring calls it a hard
            # gate against non-US *remote* roles, so "JP-Tokyo" passes it —
            # there is no "remote" in the string for is_non_us_remote to catch.
            # A board hands over every office a company has, which is exactly
            # the input that needs the positive "is this one of my cities?"
            # test every other source opts into. Tokyo, Washington D.C. and a
            # five-city Databricks posting all reached the board before this.
            jobs = [j for j in jobs if flt.location_matches(j.get("location", ""))]
            jobs = [j for j in jobs if flt.role_matches(j.get("role_title", ""))]
            if len(jobs) != _n:
                print(f"  {len(jobs)} after the standard filter chain ({_n - len(jobs)} dropped)")

            # And then the lens threshold, which is what keeps polling a whole
            # board from flooding triage. Scored here rather than after insert so
            # a below-threshold posting is never written at all.
            floor = int(jm_cfg.get("board_ingest_min_score", 60))
            locs = (cfg.get("targets") or {}).get("locations") or []
            kept = []
            for j in jobs:
                verdict = job_lens.score_posting(
                    j, jm_cfg,
                    company=dossiers.get(database.canon_company(j["company_name"])),
                    target_locations=locs)
                if verdict.score >= floor:
                    j.update(verdict.as_row())
                    kept.append(j)
            print(f"  {len(kept)} at or above the lens floor of {floor} "
                  f"({len(jobs) - len(kept)} held back)")

            if kept:
                added = database.insert_job_matches(kept)
                print(f"  Added {added} new job(s) to SQLite")
                for j in kept[:10]:
                    print(f"    {j['company_name']} | {j['role_title'][:46]} "
                          f"| lens {j['lens_score']}")
            else:
                print("  No new jobs to add")
        except Exception as e:
            _record(failures, "ATS board polling", e)

    print(f"\nTotal extracted: {len(all_startups)}")

    # --- Filter ---
    flt = StartupFilter(cfg)
    filtered = flt.filter(all_startups)
    print(f"After filter: {len(filtered)}")

    # --- Dedup ---
    deduped = _dedup(filtered)
    if len(deduped) < len(filtered):
        print(f"After dedup: {len(deduped)}")

    # --- Write ---
    existing = database.get_existing_companies()
    rejected = database.get_rejected_companies()
    fresh = [
        s for s in deduped
        if s.company_name.lower().strip() not in existing
        and s.company_name.lower().strip() not in rejected
    ]
    skipped = len(deduped) - len(fresh)
    if skipped:
        print(f"Skipped {skipped} already-seen or rejected")

    if fresh:
        added = database.insert_startups(fresh)
        print(f"Added {added} new startup(s) to SQLite")
        for s in fresh:
            amount = f" | {s.amount_raised}" if s.amount_raised else ""
            stage = f" | {s.funding_stage}" if s.funding_stage else ""
            print(f"  {s.company_name}{stage}{amount}  [{s.source}]")
    else:
        print("No new startups to add")

    # --- Optional: Google Sheets sink ---
    sheets_cfg = output_cfg.get("google_sheets", {})
    if sheets_cfg.get("enabled") and fresh:
        try:
            from sinks import google_sheets
            google_sheets.append_startups(sheets_cfg["sheet_id"], fresh)
            print(f"Wrote {len(fresh)} to Google Sheet")
        except Exception as e:
            _record(failures, "Google Sheets write", e)

    # --- Posting text, sponsorship stance and the lens score ---
    enrich_postings(cfg)

    # --- Duplicates: one posting on the board twice ---
    # Two shapes, one report: an employer renamed between feeds (Vitalize /
    # Vitalize Care) and one employer's posting retitled by a job board (Revel's
    # "Product Manager" and "Product Manager (Mid-Senior)"). Neither is
    # catchable at ingest — the names differ, or the titles do, and the
    # requisition ids come from different hosts. Reported, never merged. A
    # report failing must not fail the ingest run, so this warns rather than
    # joining `failures`.
    try:
        dupes = database.duplicate_employer_pairs()
    except Exception as e:
        print(f"  Duplicate report skipped: {e}")
        dupes = {"settled": [], "open": []}

    if dupes["settled"] or dupes["open"]:
        print("\nPossible duplicates — one posting, two rows:")
        for pair in dupes["settled"]:
            cut, other = pair["cut"], pair["other"]
            how = ("a second company name" if pair["kind"] == "rename"
                   else "a retitled repost")
            print(f"  #{cut['id']} {cut['company_name']} — {cut['role_title']} is "
                  f"{other['status'].lower()} as #{other['id']} {other['company_name']} "
                  f"({how}). Remove the undecided copy.")
        for pair in dupes["open"]:
            a, b = pair["a"], pair["b"]
            how = ("two company names" if pair["kind"] == "rename"
                   else "one employer, two titles")
            print(f"  #{a['id']} {a['company_name']} \u2014 {a['role_title']} / "
                  f"#{b['id']} {b['company_name']} \u2014 {b['role_title']} "
                  f"({how}). Keep one.")

    if failures:
        print(f"\n{len(failures)} source(s) failed this run:")
        for label, msg in failures:
            print(f"  x {label}: {msg}")
        print("Exiting non-zero so a scheduled run is reported as failed.")
        return 1

    print("\nDone.")
    return 0


if __name__ == "__main__":
    sys.exit(run())
