import json

import pytest

from mosaic import gemini, summary
from mosaic.build import ROOT, build

PROFILE = json.loads((ROOT / "samples/profile.json").read_text())


def post(section, title, text="Some text."):
    return {"id": title.lower(), "section": section, "published_at": "2026-12-20T00:00:00+05:30", "title": title, "text": text}


def make(content, *posts, profile=True):
    (content / "posts").mkdir(parents=True, exist_ok=True)
    for item in posts:
        (content / "posts" / f"{item['id']}.json").write_text(json.dumps(item))
    if profile:
        (content / "profile.json").write_text(json.dumps(PROFILE))


def use_ai(monkeypatch, answer="I build data platforms and <b>recently</b> gave a talk."):
    prompts = []

    def ask(prompt, properties):
        prompts.append(prompt)
        if isinstance(answer, Exception):
            raise answer
        return {"summary": answer}

    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.setattr(gemini, "ask", ask)
    return prompts


def saved(content):
    return json.loads((content / "summaries.json").read_text())


def test_summaries_are_written_from_public_content_and_shown(tmp_path, monkeypatch):
    make(tmp_path, post("professional", "Talk"), post("personal", "Goa"))
    prompts = use_ai(monkeypatch)
    statuses = {}
    assert summary.run(tmp_path, statuses) == []
    assert len(prompts) == 2 and statuses["summary"].message == "professional, personal"
    assert "Example Cloud Co" in prompts[0] and "Talk" in prompts[0] and "Goa" not in prompts[0]
    assert "Goa" in prompts[1] and "Example Cloud Co" not in prompts[1]
    assert PROFILE["name"] not in "".join(prompts)
    assert build(tmp_path, tmp_path / "out") == []
    for page in ("professional.html", "personal.html"):
        assert "&lt;b&gt;recently&lt;/b&gt; gave a talk." in (tmp_path / "out" / page).read_text()


def test_a_summary_is_rewritten_only_when_its_content_changes(tmp_path, monkeypatch):
    make(tmp_path, post("professional", "Talk"), post("personal", "Goa"))
    prompts = use_ai(monkeypatch)
    summary.run(tmp_path)
    summary.run(tmp_path)
    assert len(prompts) == 2
    make(tmp_path, post("personal", "Pune"))
    summary.run(tmp_path)
    assert len(prompts) == 3 and "Pune" in prompts[2]


@pytest.mark.parametrize("answer", [gemini.AIError("HTTP 429"), "", "x" * 700])
def test_ai_trouble_keeps_the_last_summary(tmp_path, monkeypatch, answer):
    make(tmp_path, post("personal", "Goa"), profile=False)
    use_ai(monkeypatch)
    summary.run(tmp_path)
    before = saved(tmp_path)
    make(tmp_path, post("personal", "Pune"), profile=False)
    use_ai(monkeypatch, answer)
    assert summary.run(tmp_path) == [] and saved(tmp_path) == before


def test_no_ai_key_means_no_summary_and_no_error(tmp_path, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    make(tmp_path, post("personal", "Goa"))
    assert summary.run(tmp_path) == [] and not (tmp_path / "summaries.json").exists()


def test_a_summary_goes_when_its_content_goes(tmp_path, monkeypatch):
    make(tmp_path, post("personal", "Goa"), profile=False)
    use_ai(monkeypatch)
    summary.run(tmp_path)
    (tmp_path / "posts/goa.json").unlink()
    summary.run(tmp_path)
    assert not (tmp_path / "summaries.json").exists()


@pytest.mark.parametrize("text", ["[]", '{"personal": {}}', '{"personal": {"text": 5}}'])
def test_a_damaged_file_does_not_take_the_site_down(tmp_path, monkeypatch, text):
    make(tmp_path, post("personal", "Goa"), profile=False)
    (tmp_path / "summaries.json").write_text(text)
    assert build(tmp_path, tmp_path / "out") == ["summaries.json is damaged"]
    use_ai(monkeypatch)
    summary.run(tmp_path)
    assert build(tmp_path, tmp_path / "out") == []


def test_a_bare_caption_is_not_passed_on_as_a_fact(tmp_path, monkeypatch):
    make(tmp_path, post("personal", "Goa", "Photos from December 2026."), profile=False)
    prompts = use_ai(monkeypatch)
    summary.run(tmp_path)
    assert "Goa" in prompts[0] and "Photos from" not in prompts[0]
