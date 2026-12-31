import json
from datetime import date, datetime, timedelta, timezone

import pytest
import requests

from mosaic import quotes
from mosaic.build import ROOT, build
from mosaic.health import BUG, TEMPORARY

NOW = datetime(2026, 12, 31, 6, tzinfo=timezone.utc)
LONG = "word " * 80
PAGE = f"""
== Quotes ==
* '''[[Mind|Cultivation]] of mind''' should be the <b>ultimate</b> aim of human existence.{{{{citation needed}}}}
** ''A book'', p. 1
* This one has no source listed beneath it, so it must be left out.
* Too short.
** Source
* '''The heart of a long quote is the part in bold type.''' {LONG}
** Source
* A perfectly reasonable sentence about the Hindu and Muslim communities.
** Source
* “A crude remark about how the people who vote are retarded, said loudly.”
** Source
* A fragment that trails off without ending properly
** Source
=== A book ===
* Life is a balance between rest and movement, [https://example.com said the teacher].
** Source
== Quotes about them ==
* Someone else said this about them, which is not their own quote.
** Source
"""
GOOD = [
    "Cultivation of mind should be the ultimate aim of human existence.",
    "The heart of a long quote is the part in bold type.",
    "Life is a balance between rest and movement, said the teacher.",
]


def use_pages(monkeypatch, pages):
    calls = []

    def fetch(page):
        calls.append(page)
        if isinstance(pages, Exception):
            raise pages
        return pages

    monkeypatch.setattr(quotes, "fetch_wikitext", fetch)
    return calls


def test_only_sourced_clean_reflective_quotes_are_used():
    assert quotes.extract_quotes(PAGE) == GOOD


def test_the_choice_is_steady_all_day_and_alternates_between_authors():
    found = {"ambedkar": GOOD, "osho": GOOD}
    day = date(2026, 12, 31)
    assert quotes.pick(found, day) == quotes.pick(found, day)
    assert quotes.pick(found, day)["key"] != quotes.pick(found, day + timedelta(days=1))["key"]
    assert quotes.pick({"ambedkar": [], "osho": GOOD}, day)["author"] == "Osho"
    assert quotes.pick({}, day) is None


def test_quote_is_saved_once_a_day_and_shown_on_the_home_page(tmp_path, monkeypatch):
    calls = use_pages(monkeypatch, PAGE)
    statuses = {}
    assert quotes.run(tmp_path, NOW, statuses) == [] and quotes.run(tmp_path, NOW) == []
    assert len(calls) == 2 and statuses["quote"].state == "published"
    saved = json.loads((tmp_path / "quote.json").read_text())
    assert saved["date"] == "2026-12-31" and saved["text"] in GOOD
    (tmp_path / "posts").mkdir()
    assert build(tmp_path, tmp_path / "out") == []
    home = (tmp_path / "out/index.html").read_text()
    assert saved["text"] in home and saved["url"] in home


def test_an_outage_keeps_the_last_quote_and_only_complains_after_days(tmp_path, monkeypatch):
    use_pages(monkeypatch, PAGE)
    quotes.run(tmp_path, NOW)
    before = (tmp_path / "quote.json").read_text()
    use_pages(monkeypatch, requests.ConnectionError())
    assert quotes.run(tmp_path, NOW + timedelta(days=2)) == []
    [problem] = quotes.run(tmp_path, NOW + timedelta(days=5))
    assert problem.kind == TEMPORARY and (tmp_path / "quote.json").read_text() == before


def test_a_changed_page_format_is_reported(tmp_path, monkeypatch):
    use_pages(monkeypatch, "nothing that looks like a quote")
    assert quotes.run(tmp_path, NOW)[0].kind == BUG


@pytest.mark.parametrize("text", ["{}", '{"date": "x"}', json.dumps({**json.loads((ROOT / "samples/quote.json").read_text()), "url": "javascript:x"})])
def test_a_damaged_quote_does_not_take_the_site_down(tmp_path, text):
    (tmp_path / "posts").mkdir()
    (tmp_path / "quote.json").write_text(text)
    assert build(tmp_path, tmp_path / "out") == ["quote.json is damaged"]
    assert "Thought for today" not in (tmp_path / "out/index.html").read_text()
