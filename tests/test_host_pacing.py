# -*- coding: utf-8 -*-
"""Pacing a host by what the session has already spent on it.

Two boards answer a spent request budget with a 200: jobright.ai serves a bot
interstitial, LinkedIn answers 429 to volume. A constant gap cannot be right for
both a 17-row run and a 27-row one, because the budget is per session.
"""

from __future__ import annotations

import enrich_sponsorship as es


class _Clock:
    """A monotonic clock that only moves when something sleeps."""

    def __init__(self):
        self.now = 1000.0
        self.slept = []

    def sleep(self, seconds):
        self.slept.append(round(seconds, 3))
        self.now += seconds

    def __call__(self):
        return self.now


def _paced(monkeypatch):
    clock = _Clock()
    monkeypatch.setattr(es, "_clock", clock)
    monkeypatch.setattr(es, "_sleep", clock.sleep)
    return es._Pacer(), clock


def test_an_unlisted_host_is_not_paced_at_all(monkeypatch):
    pacer, clock = _paced(monkeypatch)
    for _ in range(50):
        pacer.wait("boards.greenhouse.io")
    assert clock.slept == []


def test_the_first_request_to_a_paced_host_does_not_wait(monkeypatch):
    pacer, clock = _paced(monkeypatch)
    pacer.wait("jobright.ai")
    assert clock.slept == []


def test_the_first_request_does_not_wait_on_a_clock_that_starts_near_zero(monkeypatch):
    """A monotonic clock's origin is arbitrary. Comparing "never asked" against
    a zero timestamp made the first request of every run sleep the whole gap on
    a machine whose clock had just started — 11.8 seconds, on this one."""
    pacer, clock = _paced(monkeypatch)
    clock.now = 0.16
    pacer.wait("jobright.ai")
    assert clock.slept == []


def test_the_second_request_waits_the_base_gap(monkeypatch):
    pacer, clock = _paced(monkeypatch)
    pacer.wait("jobright.ai")
    pacer.wait("jobright.ai")
    assert clock.slept == [12.0]


def test_the_gap_widens_once_the_session_has_spent_a_step(monkeypatch):
    """Ten requests at 12s, then 24s — the 13 December failure, fixed."""
    pacer, clock = _paced(monkeypatch)
    for _ in range(es._PACE_STEP + 2):
        pacer.wait("jobright.ai")
    assert clock.slept[:3] == [12.0, 12.0, 12.0]
    assert clock.slept[-1] == 24.0


def test_a_block_doubles_the_gap_for_the_rest_of_the_session(monkeypatch):
    pacer, clock = _paced(monkeypatch)
    pacer.wait("jobright.ai")
    pacer.penalise("jobright.ai")
    pacer.wait("jobright.ai")
    assert clock.slept == [24.0]


def test_the_penalty_is_capped(monkeypatch):
    pacer, _clock = _paced(monkeypatch)
    for _ in range(20):
        pacer.penalise("jobright.ai")
    assert pacer.gap("jobright.ai") == es._MAX_GAP


def test_the_widened_gap_is_capped(monkeypatch):
    """Past a point a host is refusing, not rate-limiting, and more waiting buys
    nothing. Without the cap the 106-row Jobright backlog prices at 2.2 hours."""
    pacer, _clock = _paced(monkeypatch)
    pacer._count["jobright.ai"] = 1000
    assert pacer.gap("jobright.ai") == es._MAX_GAP


def test_the_cap_does_not_shorten_a_gap_below_it(monkeypatch):
    pacer, _clock = _paced(monkeypatch)
    pacer._count["jobright.ai"] = es._PACE_STEP        # one widening
    assert pacer.gap("jobright.ai") == 24.0


def test_hosts_are_paced_independently(monkeypatch):
    pacer, clock = _paced(monkeypatch)
    pacer.wait("jobright.ai")
    pacer.wait("www.linkedin.com")
    assert clock.slept == []            # different budgets, neither waits


def test_subdomains_share_one_budget(monkeypatch):
    """www.linkedin.com and linkedin.com are one host as far as the budget goes."""
    pacer, clock = _paced(monkeypatch)
    pacer.wait("www.linkedin.com")
    pacer.wait("linkedin.com")
    assert clock.slept == [20.0]


# --- the interstitial -------------------------------------------------------

def _resp(text, status=200):
    class R:
        status_code = status
        headers = {"content-type": "text/html; charset=utf-8"}
    R.text = text
    return R()


def test_an_interstitial_is_reported_as_itself_not_as_a_thin_page(monkeypatch):
    monkeypatch.setattr(es, "_TEXT_SOURCES", ())
    monkeypatch.setattr(es, "_PACER", es._Pacer())
    monkeypatch.setattr(es.requests, "get", lambda *a, **k: _resp(
        "<html><head><title>Security check | Jobright</title></head><body></body></html>"))
    _row, stance, _ev, note, text = es._fetch({"url": "https://jobright.ai/jobs/info/x"})
    assert note == "bot interstitial"
    assert stance is None and text == ""


def test_an_interstitial_penalises_the_host(monkeypatch):
    pacer = es._Pacer()
    monkeypatch.setattr(es, "_TEXT_SOURCES", ())
    monkeypatch.setattr(es, "_PACER", pacer)
    monkeypatch.setattr(es, "_sleep", lambda s: None)
    monkeypatch.setattr(es.requests, "get", lambda *a, **k: _resp(
        "<title>Security check | Jobright</title>"))
    before = pacer.gap("jobright.ai")
    es._fetch({"url": "https://jobright.ai/jobs/info/x"})
    assert pacer.gap("jobright.ai") == before * 2


def test_a_429_penalises_the_host(monkeypatch):
    pacer = es._Pacer()
    monkeypatch.setattr(es, "_TEXT_SOURCES", ())
    monkeypatch.setattr(es, "_PACER", pacer)
    monkeypatch.setattr(es, "_sleep", lambda s: None)
    monkeypatch.setattr(es.requests, "get", lambda *a, **k: _resp("", status=429))
    _row, _stance, _ev, note, _text = es._fetch(
        {"url": "https://www.linkedin.com/jobs/view/1/"})
    assert note == "HTTP 429"
    assert pacer.gap("linkedin.com") == 40.0


def test_an_ordinary_404_does_not_penalise(monkeypatch):
    pacer = es._Pacer()
    monkeypatch.setattr(es, "_TEXT_SOURCES", ())
    monkeypatch.setattr(es, "_PACER", pacer)
    monkeypatch.setattr(es, "_sleep", lambda s: None)
    monkeypatch.setattr(es.requests, "get", lambda *a, **k: _resp("", status=404))
    es._fetch({"url": "https://jobright.ai/jobs/info/x"})
    assert pacer.gap("jobright.ai") == 12.0


def test_a_login_wall_is_not_read_as_an_interstitial(monkeypatch):
    """The check is on the title, so a page that merely mentions a security
    check in its body is still read."""
    body = ("<title>Senior Product Manager</title><p>"
            + "Own the roadmap. " * 40 + "We run a security check on hire.</p>")
    monkeypatch.setattr(es, "_TEXT_SOURCES", ())
    monkeypatch.setattr(es, "_PACER", es._Pacer())
    monkeypatch.setattr(es.requests, "get", lambda *a, **k: _resp(body))
    _row, _stance, _ev, via, text = es._fetch({"url": "https://example.com/j/1"})
    assert via == "html" and "Own the roadmap" in text
