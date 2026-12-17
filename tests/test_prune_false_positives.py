"""The pruner must not delete a live posting over text nobody can see.

On 2026-12-17 it called two live Instacart roles dead: their pages carry the
site's whole string table in a script, "Page not found" included. Both links
also held a Greenhouse job id the pruner never asked Greenhouse about.

No network: `requests.get` is replaced by a lookup table.
"""

from __future__ import annotations

import pytest

import posting_page as pp
import prune_dead_jobs as pdj

API = "https://boards-api.greenhouse.io/v1/boards"
STRINGS = r'<script>self.x.push("{\\"pageNotFound\\":\\"Page not found\\"}")</script>'


class Resp:
    headers = {"content-type": "text/html; charset=utf-8"}

    def __init__(self, status=200, text="", jobs=None, url=""):
        self.status_code, self.text, self._jobs, self.url = status, text, jobs, url

    def json(self):
        return {"jobs": self._jobs or []}


@pytest.fixture()
def web(monkeypatch):
    pages = {}
    monkeypatch.setattr(pdj.requests, "get",
                        lambda url, **kw: pages.get(url, Resp(404, url=url)))
    return pages


def verdict(url):
    _row, dead, reason = pdj._classify({"url": url})
    return dead, reason


# --- only visible text counts ----------------------------------------------

def test_a_marker_inside_a_script_is_ignored(web):
    web["https://example.com/j/1"] = Resp(text=f"<h1>Senior PM</h1>{STRINGS}")
    assert verdict("https://example.com/j/1") == (False, "HTTP 200")


def test_a_visible_marker_still_counts(web):
    web["https://example.com/j/1"] = Resp(text=f"{STRINGS}<h1>Page <b>not</b> found</h1>")
    assert verdict("https://example.com/j/1")[0] is True


def test_a_visible_marker_after_a_large_script_still_counts(web):
    big = "<script>" + "x" * 300_000 + "</script>"
    web["https://example.com/j/1"] = Resp(text=big + "<p>This job has closed</p>")
    assert verdict("https://example.com/j/1")[0] is True


def test_unseen_blocks_are_dropped_and_escaped_tags_are_kept():
    raw = "<!-- a --><style>b</style><p>Write &lt;script&gt; tags</p><script>c"
    assert pp.visible_text(raw) == "Write <script> tags"


# --- gh_jid on a company's own site ----------------------------------------

def test_a_live_gh_jid_is_live_whatever_the_page_says(web):
    web[f"{API}/instacart/jobs/8477619"] = Resp()
    assert verdict("https://instacart.careers/job/?gh_jid=8477619") == (
        False, "greenhouse-jid/instacart live")


def test_a_missing_gh_jid_on_the_companys_own_board_is_dead(web):
    web[f"{API}/airbnb/jobs"] = Resp(
        jobs=[{"absolute_url": "https://careers.airbnb.com/positions/1?gh_jid=1"}])
    assert verdict("https://careers.airbnb.com/positions/2?gh_jid=2") == (
        True, "greenhouse-jid/airbnb 404")


def test_a_404_from_another_companys_board_proves_nothing(web):
    web[f"{API}/acme/jobs"] = Resp(jobs=[{"absolute_url": "https://acme.org/jobs/1"}])
    web["https://acme.com/jobs?gh_jid=2"] = Resp(text="<h1>Senior PM</h1>")
    assert verdict("https://acme.com/jobs?gh_jid=2") == (False, "HTTP 200")


def test_a_generic_host_label_is_never_used_as_a_board(web):
    web[f"{API}/careers/jobs/2"] = Resp()
    web["https://careers.acme.com/?gh_jid=2"] = Resp(text="<h1>Senior PM</h1>")
    assert verdict("https://careers.acme.com/?gh_jid=2") == (False, "HTTP 200")


def test_the_board_parameter_is_tried_first(web):
    web[f"{API}/cw/jobs/2"] = Resp()
    assert verdict("https://coreweave.com/careers/job?2&board=cw&gh_jid=2") == (
        False, "greenhouse-jid/cw live")
