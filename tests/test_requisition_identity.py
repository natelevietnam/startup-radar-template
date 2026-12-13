# -*- coding: utf-8 -*-
"""The requisition id a URL carries, and how far it identifies a posting.

Two defects, both found by reading real URLs on the board:

  * A Greenhouse job id is global, and was being keyed to the host it was
    reached through. The same requisition is published at
    boards.greenhouse.io/<token>/jobs/<id>, at job-boards.greenhouse.io, and at
    the employer's own careers page as ?gh_jid=<id> — and 83 rows arrived by
    that last route, each keyed to its employer's hostname and therefore unable
    to collide with the same req arriving any other way.
  * Workday req ids that carry letters — Visa's "_REF091280W" — matched nothing,
    so 13 rows on this board had no requisition identity at all.
"""

from __future__ import annotations

import pytest

import database as db


# --- a Greenhouse id is global ---------------------------------------------

GH_PAIRS = [
    ("https://www.pinterestcareers.com/jobs/?gh_jid=7901910",
     "https://boards.greenhouse.io/pinterest/jobs/7901910"),
    ("https://job-boards.greenhouse.io/oura/jobs/4535557009",
     "https://boards.greenhouse.io/oura/jobs/4535557009"),
    ("https://seatgeek.com/jobs/8469078?gh_jid=8469078",
     "https://job-boards.greenhouse.io/seatgeek/jobs/8469078"),
]


@pytest.mark.parametrize("a,b", GH_PAIRS)
def test_two_spellings_of_one_greenhouse_req_share_a_key(a, b):
    assert db.requisition_key(a) == db.requisition_key(b)
    assert db.requisition_key(a)[0] == "greenhouse"


def test_two_different_greenhouse_reqs_do_not_share_a_key():
    assert (db.requisition_key("https://acme.com/jobs?gh_jid=111111")
            != db.requisition_key("https://acme.com/jobs?gh_jid=222222"))


# --- every other board keeps its host in the key ---------------------------

def test_a_non_greenhouse_id_stays_scoped_to_its_host():
    """A req id means nothing outside the board that issued it: Workday's
    "R-101625" at one tenant is unrelated to "R-101625" at another."""
    a = db.requisition_key(
        "https://gh.wd1.myworkdayjobs.com/gh/job/Remote/Partnership_R-101625")
    b = db.requisition_key(
        "https://visa.wd5.myworkdayjobs.com/visa/job/SF/Something_R-101625")
    assert a[1] == b[1] and a[0] != b[0] and a != b


def test_linkedin_keeps_its_host():
    scope, req = db.requisition_key("https://www.linkedin.com/jobs/view/4476117960/")
    assert scope == "linkedin.com" and req == "4476117960"


# --- Workday ids that carry letters ----------------------------------------

@pytest.mark.parametrize("path,expected", [
    ("Product-Manager--GTM---Personalization_REF091280W", "REF091280W"),
    ("Senior-Product-Manager_REQ1715", "REQ1715"),
    ("Partnership-Integration-Sr-Product-Manager_R-101625-1", "R101625"),
    ("Sr-Product-Manager_R-10400472", "R10400472"),
    ("Analyst_R10400473", "R10400473"),
])
def test_workday_requisition_forms(path, expected):
    url = f"https://acme.wd5.myworkdayjobs.com/acme/job/City/{path}"
    assert db.requisition_id(url) == expected


def test_the_repost_suffix_is_not_part_of_the_id():
    """"_R-101625" and "_R-101625-1" are one requisition re-posted."""
    base = "https://acme.wd1.myworkdayjobs.com/acme/job/Remote/Role_R-101625"
    assert db.requisition_id(base) == db.requisition_id(base + "-1")


# --- and the cases that must keep working ----------------------------------

def test_a_url_with_no_id_has_no_key():
    assert db.requisition_key("https://acme.com/careers") == ("", "")
    assert db.requisition_key("") == ("", "")


def test_an_ashby_uuid_is_still_read():
    url = "https://jobs.ashbyhq.com/wrapbook/045e722c-082d-4cec-8b91-4476c2e5f56b"
    scope, req = db.requisition_key(url)
    assert scope == "jobs.ashbyhq.com"
    assert req == "045e722c-082d-4cec-8b91-4476c2e5f56b"


def test_a_wellfound_slug_is_still_read():
    url = "https://wellfound.com/jobs?job_listing_slug=senior-pm-123"
    assert db.requisition_key(url)[1] == "senior-pm-123"


def test_the_linkedin_slug_form_still_resolves():
    """Two slugs for one LinkedIn posting, which is what this guard exists for."""
    a = "https://www.linkedin.com/jobs/view/senior-pm-ai-developer-platform-at-tiktok-4449799035"
    b = "https://www.linkedin.com/jobs/view/senior-pm-api-developer-platform-at-tiktok-4449799035"
    assert db.requisition_key(a) == db.requisition_key(b)
