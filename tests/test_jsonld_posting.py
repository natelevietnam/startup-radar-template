"""The posting body read from the page's own schema.org/JobPosting block.

`_strip_html` deletes every `<script>` block before anything looks inside it, so
for months the HTML fallback stored page chrome for boards that publish their
posting as structured data. These cover the shapes really seen on this board:
a bare object, a list, a `@graph`, a malformed block beside a good one, and a
page whose JSON-LD carries no posting at all.
"""

from __future__ import annotations

import json

import enrich_sponsorship as es


def _page(*blobs: object, body: str = "") -> str:
    scripts = "".join(
        '<script type="application/ld+json">%s</script>'
        % (b if isinstance(b, str) else json.dumps(b))
        for b in blobs
    )
    return f"<html><head>{scripts}</head><body>{body}</body></html>"


def _posting(description: str, **extra) -> dict:
    return {"@context": "https://schema.org", "@type": "JobPosting",
            "title": "Senior Product Manager", "description": description, **extra}


LONG = ("We are hiring a product manager to own the roadmap. " * 12
        + "Visa sponsorship is not available for this position.")


def test_reads_the_description_out_of_a_bare_posting():
    via, text = es._text_jsonld(_page(_posting(f"<p>{LONG}</p>")))
    assert via == "ld+json"
    assert "own the roadmap" in text
    assert "<p>" not in text


def test_reads_a_posting_nested_in_a_graph():
    page = _page({"@context": "https://schema.org", "@graph": [
        {"@type": "Organization", "name": "Acme"},
        {"@type": "BreadcrumbList", "itemListElement": []},
        _posting(LONG),
    ]})
    assert es._text_jsonld(page)[1].startswith("We are hiring")


def test_reads_a_posting_from_a_list_at_the_top_level():
    page = _page([{"@type": "WebSite", "name": "Jobs"}, _posting(LONG)])
    assert "own the roadmap" in es._text_jsonld(page)[1]


def test_a_type_given_as_a_list_still_counts():
    page = _page(_posting(LONG, **{"@type": ["JobPosting", "Thing"]}))
    # the explicit @type in extra overrides the default, which is the point
    assert es._text_jsonld(page) is not None


def test_the_longest_description_wins():
    page = _page([_posting("Apply now."), _posting(LONG)])
    assert es._text_jsonld(page)[1].startswith("We are hiring")


def test_a_malformed_block_does_not_lose_a_good_one():
    page = _page("{not json at all", _posting(LONG))
    assert "own the roadmap" in es._text_jsonld(page)[1]


def test_html_escaped_json_is_still_read():
    """Some boards HTML-escape the whole block, quotes included."""
    import html as _html
    page = _page(_html.escape(json.dumps(_posting(LONG))))
    assert es._text_jsonld(page) is not None


def test_no_posting_in_the_json_ld_reads_as_nothing():
    page = _page({"@type": "Organization", "name": "Acme"})
    assert es._text_jsonld(page) is None


def test_no_json_ld_at_all_reads_as_nothing():
    assert es._text_jsonld("<html><body>Senior Product Manager</body></html>") is None


def test_an_empty_description_reads_as_nothing():
    assert es._text_jsonld(_page(_posting(""))) is None


def test_fetch_prefers_json_ld_over_stripping_the_page(monkeypatch):
    """The whole point: the body stored is the posting, not the page."""
    page = _page(_posting(LONG), body="Back to jobs search. Similar jobs. Careers. Privacy.")

    class Resp:
        status_code = 200
        headers = {"content-type": "text/html; charset=utf-8"}
        text = page

    monkeypatch.setattr(es.requests, "get", lambda *a, **k: Resp())
    monkeypatch.setattr(es, "_TEXT_SOURCES", ())
    _row, stance, evidence, via, text = es._fetch({"url": "https://example.com/jobs/1"})
    assert via == "ld+json"
    assert "own the roadmap" in text
    assert "Similar jobs" not in text
    assert stance == es.REFUSED            # the refusal is in the posting, and read
    assert "not available" in evidence


def test_fetch_falls_back_to_the_page_when_the_posting_block_is_thin(monkeypatch):
    """A 60-character JSON-LD description must not beat the real page text."""
    page = _page(_posting("Great role!"), body="<p>" + LONG + "</p>")

    class Resp:
        status_code = 200
        headers = {"content-type": "text/html; charset=utf-8"}
        text = page

    monkeypatch.setattr(es.requests, "get", lambda *a, **k: Resp())
    monkeypatch.setattr(es, "_TEXT_SOURCES", ())
    _row, _stance, _evidence, via, text = es._fetch({"url": "https://example.com/jobs/1"})
    assert via == "html"
    assert "own the roadmap" in text


def test_an_ats_reader_still_wins_over_json_ld(monkeypatch):
    """Host-specific readers are authoritative; this only fills the gap."""
    monkeypatch.setattr(es, "_TEXT_SOURCES",
                        (lambda url: ("greenhouse-api", LONG + " from the API."),))

    def _boom(*a, **k):                      # nothing should reach the network
        raise AssertionError("fetched the page when an ATS reader had the text")

    monkeypatch.setattr(es.requests, "get", _boom)
    _row, _stance, _evidence, via, text = es._fetch({"url": "https://boards.greenhouse.io/x/jobs/1"})
    assert via == "greenhouse-api"
    assert text.endswith("from the API.")
