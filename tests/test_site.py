import json
import re

import pytest

from mosaic.build import ROOT, build, headline_parts, points
from mosaic.posts import InvalidPost, parse_post

VALID = {
    "id": "1",
    "section": "personal",
    "title": "Trip",
    "published_at": "2026-12-28T09:00:00+05:30",
    "text": "Hello",
}


def write_posts(content, *posts):
    (content / "posts").mkdir(parents=True)
    (content / "media").mkdir()
    for number, post in enumerate(posts):
        (content / "posts" / f"{number}.json").write_text(json.dumps(post))


def test_samples_build_into_the_right_sections(tmp_path):
    assert build(ROOT / "samples", tmp_path / "out") == []
    professional = (tmp_path / "out/professional.html").read_text()
    personal = (tmp_path / "out/personal.html").read_text()
    assert "Example Cloud Co" in professional and "in the hills" not in professional
    assert "in the hills" in personal and "Example Cloud Co" not in personal
    assert (tmp_path / "out/media/hills.svg").is_file()
    assert "the light was going" in (tmp_path / "out/updates/sample-hills.html").read_text()
    assert "cloud costs" in professional and "cloud costs" not in personal


def test_empty_site_builds(tmp_path):
    write_posts(tmp_path / "content")
    assert build(tmp_path / "content", tmp_path / "out") == []
    assert "Nothing here yet" in (tmp_path / "out/index.html").read_text()


def test_bad_post_is_reported_and_skipped(tmp_path):
    write_posts(tmp_path / "content", VALID, {**VALID, "title": "Broken", "section": "unknown"})
    problems = build(tmp_path / "content", tmp_path / "out")
    page = (tmp_path / "out/index.html").read_text()
    assert len(problems) == 1
    assert "Trip" in page and "Broken" not in page


def test_post_text_is_escaped(tmp_path):
    write_posts(tmp_path / "content", {**VALID, "text": "<script>alert(1)</script>"})
    build(tmp_path / "content", tmp_path / "out")
    page = (tmp_path / "out/updates/1.html").read_text()
    assert "&lt;script&gt;" in page and "<script>" not in page


@pytest.mark.parametrize(
    "change",
    [
        {"id": "../index"},
        {"title": ""},
        {"images": [{"file": "../secret.png"}]},
        {"published_at": "yesterday"},
        {"published_at": "2026-12-28T09:00:00"},
    ],
)
def test_unsafe_or_malformed_fields_are_rejected(change):
    with pytest.raises(InvalidPost):
        parse_post({**VALID, **change})


def test_bundled_fonts_exist_and_are_allowed():
    css = (ROOT / "static/style.css").read_text()
    fonts = re.findall(r'url\("/(fonts/[^"]+)"\)', css)
    assert len(fonts) == 5 and all((ROOT / "static" / font).is_file() for font in fonts)
    assert "font-src 'self'" in (ROOT / "static/staticwebapp.config.json").read_text()


def test_descriptions_become_clean_bullet_points():
    wrapped = "• Built the lakehouse for\nten teams.\n• Cut costs."
    assert points(wrapped) == ["Built the lakehouse for ten teams.", "Cut costs."]
    assert points("One line.\nAnother line.") == ["One line.", "Another line."]
    assert headline_parts("Engineer | Python, SQL | M.Tech") == ("Engineer", ["Python", "SQL", "M.Tech"])
    assert headline_parts("") == ("", [])
