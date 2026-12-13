# -*- coding: utf-8 -*-
"""Decoding a posting by what its bytes are, not by what the header omits.

`requests` falls back to ISO-8859-1 for a `text/*` response with no charset in
its Content-Type. Modern pages are UTF-8, so that fallback silently corrupts
every non-ASCII character — and it corrupted the JSON-LD block Guardant Health's
posting body is read from.
"""

from __future__ import annotations

import json

import requests

import enrich_sponsorship as es

# An en dash, a curly apostrophe and a registered mark: the three that showed up
# in real postings on 2026-12-11.
SENTENCE = ("Guardant’s range is $150,000–$190,000 and Guardant® "
            "sponsors visas. ")
BODY = SENTENCE * 8


class _Resp:
    """Just enough of requests.Response for the decode path."""

    def __init__(self, text: str, content_type: str):
        self._bytes = text.encode("utf-8")
        self.headers = {"content-type": content_type}
        self.status_code = 200
        self.encoding = requests.utils.get_encoding_from_headers(self.headers)
        self.apparent_encoding = "utf-8"

    @property
    def text(self) -> str:
        return self._bytes.decode(self.encoding or "utf-8", "replace")


def test_requests_really_does_mangle_a_header_without_a_charset():
    """The bug this guards against, stated as a test so it cannot be argued."""
    resp = _Resp(BODY, "text/html")
    assert resp.encoding == "ISO-8859-1"
    assert "â" in resp.text                      # mojibake is present
    assert "’" not in resp.text                  # the real character is gone


def test_a_silent_header_is_sniffed():
    assert "’" in es.decoded_text(_Resp(BODY, "text/html"))
    assert "â" not in es.decoded_text(_Resp(BODY, "text/html"))


def test_a_stated_charset_is_believed():
    resp = _Resp(BODY, "text/html; charset=utf-8")
    assert es.decoded_text(resp) == BODY
    assert resp.encoding.lower() == "utf-8"


def test_a_stated_legacy_charset_is_not_overridden():
    """A server that says Latin-1 knows what it encoded; do not second-guess it."""
    resp = _Resp(BODY, "text/html; charset=ISO-8859-1")
    es.decoded_text(resp)
    assert resp.encoding == "ISO-8859-1"


def test_no_apparent_encoding_falls_back_to_utf_8():
    resp = _Resp(BODY, "text/html")
    resp.apparent_encoding = None
    assert "’" in es.decoded_text(resp)


def test_the_json_ld_body_survives_the_fetch(monkeypatch):
    """End to end: the stored body keeps its characters.

    This is the shape that broke — the corruption was inside the JSON-LD block,
    so it reached `description_text` and the evidence string together.
    """
    posting = {"@type": "JobPosting", "description": "<p>" + BODY + "</p>"}
    page = ('<script type="application/ld+json">%s</script>' % json.dumps(posting))
    monkeypatch.setattr(es, "_TEXT_SOURCES", ())
    monkeypatch.setattr(es.requests, "get",
                        lambda *a, **k: _Resp(page, "text/html"))
    _row, _stance, _evidence, via, text = es._fetch({"url": "https://example.com/j/1"})
    assert via == "ld+json"
    assert "’" in text and "–" in text and "®" in text
    assert "â" not in text
