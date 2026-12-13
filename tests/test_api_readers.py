# -*- coding: utf-8 -*-
"""Readers that build an API URL out of a posting URL.

Two boards the fetcher went blind on: an employer's own careers page that
carries a `gh_jid` but blocks a plain fetch, and Oracle Cloud HCM, whose careers
page strips to about twenty characters.
"""

from __future__ import annotations

import json

import requests

import enrich_sponsorship as es

LONG = "Own the roadmap and ship it. " * 20


class _Api:
    """A stand-in for the network: maps URL substrings to (status, payload)."""

    def __init__(self, routes):
        self.routes = routes
        self.calls = []

    def __call__(self, url, **kwargs):
        self.calls.append(url)
        for fragment, (status, payload) in self.routes.items():
            if fragment in url:
                return _Resp(status, payload)
        return _Resp(404, {})


class _Resp:
    def __init__(self, status, payload):
        self.status_code = status
        self._payload = payload
        self.headers = {"content-type": "application/json"}
        self.text = json.dumps(payload)

    def json(self):
        if self._payload is None:
            raise ValueError("not json")
        return self._payload


# --- Greenhouse: a board URL still works -----------------------------------

def test_a_boards_greenhouse_url_is_unchanged(monkeypatch):
    api = _Api({"/boards/acme/jobs/123": (200, {"content": "<p>" + LONG + "</p>"})})
    monkeypatch.setattr(es.requests, "get", api)
    via, text = es._text_greenhouse("https://boards.greenhouse.io/acme/jobs/123")
    assert via == "greenhouse-api"
    assert text.startswith("Own the roadmap")


def test_an_embedded_board_url_is_unchanged(monkeypatch):
    api = _Api({"/boards/acme/jobs/9": (200, {"content": LONG})})
    monkeypatch.setattr(es.requests, "get", api)
    assert es._text_greenhouse(
        "https://boards.greenhouse.io/embed/job_app?for=acme/jobs/9") is not None


# --- Greenhouse: the gh_jid shape, which is the new part --------------------

def test_the_board_token_is_guessed_from_the_host(monkeypatch):
    """SeatGeek's own page answers 403; the API answers in full."""
    api = _Api({"/boards/seatgeek/jobs/8469078": (200, {"content": LONG})})
    monkeypatch.setattr(es.requests, "get", api)
    via, text = es._text_greenhouse("https://seatgeek.com/jobs/8469078?gh_jid=8469078")
    assert via == "greenhouse-jid/seatgeek"
    assert text.startswith("Own the roadmap")


def test_www_is_not_part_of_the_token(monkeypatch):
    api = _Api({"/boards/bitwarden/jobs/822": (200, {"content": LONG})})
    monkeypatch.setattr(es.requests, "get", api)
    assert es._text_greenhouse(
        "https://www.bitwarden.com/careers/822/?gh_jid=822")[0] == "greenhouse-jid/bitwarden"


def test_an_explicit_board_parameter_is_tried_first(monkeypatch):
    api = _Api({"/boards/realtoken/jobs/5": (200, {"content": LONG})})
    monkeypatch.setattr(es.requests, "get", api)
    via, _ = es._text_greenhouse("https://jobs.example.com/x?gh_jid=5&board=realtoken")
    assert via == "greenhouse-jid/realtoken"
    assert "realtoken" in api.calls[0]


def test_the_systems_suffix_is_the_documented_exception(monkeypatch):
    """SambaNova publishes as `sambanovasystems` — the only one in four months."""
    api = _Api({"/boards/sambanovasystems/jobs/7": (200, {"content": LONG})})
    monkeypatch.setattr(es.requests, "get", api)
    via, _ = es._text_greenhouse("https://sambanova.ai/careers/7?gh_jid=7")
    assert via == "greenhouse-jid/sambanovasystems"
    assert len(api.calls) == 2          # plain label first, then the suffix


def test_a_wrong_guess_costs_a_404_and_nothing_else(monkeypatch):
    api = _Api({})                       # every token 404s
    monkeypatch.setattr(es.requests, "get", api)
    assert es._text_greenhouse("https://example.com/jobs/1?gh_jid=1") is None
    assert len(api.calls) == 2


def test_a_url_with_no_job_id_is_not_my_shape(monkeypatch):
    def _boom(*a, **k):
        raise AssertionError("asked the API without a job id")
    monkeypatch.setattr(es.requests, "get", _boom)
    assert es._text_greenhouse("https://example.com/careers") is None


def test_a_non_numeric_gh_jid_is_refused(monkeypatch):
    def _boom(*a, **k):
        raise AssertionError("asked the API with a non-numeric id")
    monkeypatch.setattr(es.requests, "get", _boom)
    assert es._text_greenhouse("https://example.com/j?gh_jid=abc") is None


def test_a_network_error_is_not_fatal_to_the_chain(monkeypatch):
    """A Greenhouse hiccup must not stop the page itself being read."""
    def _raise(*a, **k):
        raise requests.ConnectionError("boom")
    monkeypatch.setattr(es.requests, "get", _raise)
    assert es._text_greenhouse("https://boards.greenhouse.io/acme/jobs/1") is None


# --- Oracle Cloud HCM -------------------------------------------------------

ORACLE_URL = ("https://ekmc.fa.ocs.oraclecloud.com/hcmUI/CandidateExperience/"
              "en/sites/CX_1/job/12345")


def test_oracle_concatenates_all_three_fields(monkeypatch):
    payload = {"items": [{
        "ExternalDescriptionStr": "<p>About the role.</p>",
        "ExternalResponsibilitiesStr": "<p>Own the roadmap.</p>",
        "ExternalQualificationsStr": "<p>8+ years of experience.</p>",
    }]}
    api = _Api({"recruitingCEJobRequisitionDetails": (200, payload)})
    monkeypatch.setattr(es.requests, "get", api)
    via, text = es._text_oracle(ORACLE_URL)
    assert via == "oracle-hcm"
    # the years bar lives in the third field; losing it is the bug this guards
    assert "About the role" in text and "Own the roadmap" in text
    assert "8+ years of experience" in text


def test_oracle_builds_the_api_url_from_the_tenant_and_req(monkeypatch):
    api = _Api({"recruitingCEJobRequisitionDetails": (200, {"items": []})})
    monkeypatch.setattr(es.requests, "get", api)
    es._text_oracle(ORACLE_URL)
    called = api.calls[0]
    assert called.startswith("https://ekmc.fa.ocs.oraclecloud.com/hcmRestApi/")
    assert "%2212345%22" in called and "siteNumber=CX_1" in called


def test_oracle_with_no_items_reads_as_nothing(monkeypatch):
    api = _Api({"recruitingCEJobRequisitionDetails": (200, {"items": []})})
    monkeypatch.setattr(es.requests, "get", api)
    assert es._text_oracle(ORACLE_URL) is None


def test_a_non_oracle_url_is_not_my_shape(monkeypatch):
    def _boom(*a, **k):
        raise AssertionError("asked Oracle about someone else's URL")
    monkeypatch.setattr(es.requests, "get", _boom)
    assert es._text_oracle("https://boards.greenhouse.io/acme/jobs/1") is None


def test_oracle_network_error_is_not_fatal(monkeypatch):
    def _raise(*a, **k):
        raise requests.Timeout("slow")
    monkeypatch.setattr(es.requests, "get", _raise)
    assert es._text_oracle(ORACLE_URL) is None
