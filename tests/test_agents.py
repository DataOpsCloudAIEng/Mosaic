import csv
import io
import json
import os
import zipfile
from datetime import datetime, timedelta, timezone

import pytest
import requests

from mosaic import daily, gemini, healer, inspector, linkedin_profile, verifier, watchdog
from mosaic.build import ROOT, build
from mosaic.config import setting
from mosaic.health import BUG, OWNER, TEMPORARY, Problem, Status, from_exception, load_report, save_report
from mosaic.updates import agent as updates
from mosaic.updates.drive import FOLDER

NOW = datetime(2026, 12, 30, 6, tzinfo=timezone.utc)


@pytest.fixture(autouse=True)
def isolated(monkeypatch):
    for name in ("GEMINI_API_KEY", "GITHUB_TOKEN", "GITHUB_REPO", "SITE_URL", "DRIVE_FOLDER_ID"):
        monkeypatch.delenv(name, raising=False)
    monkeypatch.setattr(daily, "RETRY_WAIT", 0)
    monkeypatch.setattr(verifier, "LIVE_WAITS", ())


def http_error(status):
    response = requests.Response()
    response.status_code = status
    return requests.HTTPError(response=response)


class FakeGitHub:
    def __init__(self, issues=(), refs=()):
        self.issues, self.refs, self.calls, self.comments, self.closed = list(issues), set(refs), [], [], []

    def open_issues(self, label):
        return iter([issue for issue in self.issues if issue["number"] not in self.closed])

    def comment(self, number, text):
        self.comments.append((number, text))

    def close(self, number):
        self.closed.append(number)

    def call(self, method, path, **options):
        self.calls.append((method, path, options.get("json")))
        if path.startswith("/git/ref/heads/healer/") and path not in self.refs:
            raise http_error(404)
        return {"number": 9, "object": {"sha": "abc"}, "sha": "def", "html_url": "https://github.com/pull/1"}

    def sent(self, method, path):
        return [body for m, p, body in self.calls if (m, p) == (method, path)]


# LinkedIn profile

PRIVATE = ("1 Hidden Street", "Jan 1", "hidden message", "me@private.example")


def table(*rows):
    out = io.StringIO()
    csv.writer(out).writerows(rows)
    return "\ufeff" + out.getvalue()


def export(**changes):
    files = {
        "Profile.csv": table(["First Name", "Last Name", "Address", "Birth Date", "Headline", "Summary"],
                             ["Asha", "Example", PRIVATE[0], PRIVATE[1], "Engineer <b>", "Line one\nLine two"]),
        "Positions.csv": table(["Company Name", "Title", "Description", "Location", "Started On", "Finished On"],
                               ["Old Co", "Junior", "", "", "Dec 2015", "Jan 2019"],
                               ["New Co", "Lead", "Runs things", "Pune", "Feb 2019", ""],
                               ["Mid Co", "Senior", "", "", "Mar 2016", "Jan 2019"]),
        "Certifications.csv": table(["Name", "Url", "Authority", "Started On"], ["Cert", "javascript:alert(1)", "A", "2020"]),
        "Skills.csv": table(["Name"], ["Python"], ["Azure"], ["Python"]),
        "messages.csv": table(["CONTENT"], [PRIVATE[2]]),
        "Email Addresses.csv": table(["Email Address"], [PRIVATE[3]]),
        **changes,
    }
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as archive:
        for name, text in files.items():
            if text is not None:
                archive.writestr(f"Basic_Export/{name}", text)
    return data.getvalue()


class ProfileDrive:
    """A shared folder holding a profile folder with the given files, oldest first."""

    def __init__(self, *files, folder="Any name"):
        self.folder, self.files = folder, files

    def children(self, folder_id):
        if folder_id == "root":
            return iter([{"id": "p", "name": self.folder, "mimeType": FOLDER, "createdTime": "2026-12-01T10:00:00.000Z"}])
        return iter([{"id": str(day), "name": name, "mimeType": "x", "data": data,
                      "createdTime": f"2026-12-{day:02}T10:00:00.000Z"} for day, (name, data) in enumerate(self.files, 1)])

    def download(self, file, target):
        target.write_bytes(file["data"])

    def read_text(self, file):
        return file["data"]


def test_profile_is_published_without_private_data(tmp_path):
    drive = ProfileDrive(("old.zip", b"not a zip"), ("new.zip", export()))
    assert linkedin_profile.run_drive(drive, "root", tmp_path / "content") == []
    assert build(tmp_path / "content", tmp_path / "out") == []
    assert verifier.check_build(tmp_path / "out") == []
    page = (tmp_path / "out/professional.html").read_text()
    assert page.index("New Co") < page.index("Mid Co") < page.index("Old Co")
    assert "Present" in page and "Engineer &lt;b&gt;" in page and "javascript" not in page
    everything = page + (tmp_path / "out/index.html").read_text() + (tmp_path / "content/profile.json").read_text()
    assert not any(secret in everything for secret in PRIVATE)
    assert linkedin_profile.load_profile(tmp_path / "content")[0]["skills"] == ["Python", "Azure"]


def test_loose_csv_files_also_work(tmp_path):
    with zipfile.ZipFile(io.BytesIO(export())) as archive:
        files = [(name, archive.read(f"Basic_Export/{name}").decode()) for name in ("Profile.csv", "Positions.csv")]
    assert linkedin_profile.run_drive(ProfileDrive(*files), "root", tmp_path) == []
    assert linkedin_profile.load_profile(tmp_path)[0]["name"] == "Asha Example"


@pytest.mark.parametrize("data", [
    b"not a zip", export(**{"Positions.csv": None}), export(**{"Positions.csv": table(["Employer"], ["X"])}),
])
def test_bad_download_keeps_the_current_profile(tmp_path, data):
    (tmp_path / "profile.json").write_text("current")
    [problem] = linkedin_profile.run_drive(ProfileDrive(("a.zip", data)), "root", tmp_path)
    assert problem.kind == OWNER and (tmp_path / "profile.json").read_text() == "current"


def test_no_download_changes_nothing_and_a_download_is_not_an_update(tmp_path):
    assert linkedin_profile.run_drive(ProfileDrive(), "root", tmp_path) == []
    assert updates.run_drive(ProfileDrive(("a.zip", export())), "root", tmp_path, NOW) == []
    assert not (tmp_path / "posts").exists()
    assert not (tmp_path / "profile.json").exists()


def test_damaged_profile_does_not_take_the_site_down(tmp_path):
    (tmp_path / "content/posts").mkdir(parents=True)
    (tmp_path / "content/profile.json").write_text("{}")
    assert build(tmp_path / "content", tmp_path / "out") == ["profile.json is damaged"]
    assert verifier.check_build(tmp_path / "out") == []


PDF_TEXT = """Contact
me@private.example
www.linkedin.com/in/asha-
example (LinkedIn)
Top Skills
Python
Certifications
Fabric Data Engineer
Asha Example
Senior Engineer | Data &amp; AI
Experience
New Co
Lead Engineer
March 2023 - Present (2 years)
• Built the lakehouse for
ten teams.
  Page 1 of 2
Old Co
Engineer
June 2019 - February 2023 (3 years)
Education
Example University
"""
PDF_ANSWER = {
    "name": "Asha Example", "headline": "Senior Engineer | Data & AI", "summary": "A summary the AI made up.",
    "experience": [
        {"company": "Old  Co", "title": "Engineer", "start": "June 2019", "end": "February 2023", "description": ""},
        {"company": "New Co", "title": "Lead Engineer", "start": "March 2023", "end": "",
         "description": "• Built the lakehouse for ten teams.", "location": "Mars"},
        {"company": "Invented Co", "title": "Chief", "start": "", "end": ""},
    ],
    "education": [{"school": "Example University", "degree": "PhD"}],
    "certifications": ["Fabric Data Engineer", "Invented Certificate"],
    "skills": ["Python", "Juggling"],
}  # fmt: skip


def use_pdf(monkeypatch, answer=PDF_ANSWER, text=PDF_TEXT):
    prompts = []

    def ask(prompt, properties):
        prompts.append(prompt)
        if isinstance(answer, Exception):
            raise answer
        return answer

    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.setattr(gemini, "ask", ask)
    monkeypatch.setattr(linkedin_profile, "pdf_text", lambda data: text)
    return prompts


def test_pdf_profile_keeps_only_what_is_really_in_the_pdf(tmp_path, monkeypatch):
    prompts = use_pdf(monkeypatch)
    drive = ProfileDrive(("Profile.pdf", b"pdf"))
    assert linkedin_profile.run_drive(drive, "root", tmp_path) == []
    profile = linkedin_profile.load_profile(tmp_path)[0]
    assert [job["company"] for job in profile["experience"]] == ["New Co", "Old Co"]
    assert profile["experience"][0]["description"] == "• Built the lakehouse for ten teams."
    assert profile["experience"][0]["location"] == "" and profile["summary"] == ""
    assert profile["headline"] == "Senior Engineer | Data & AI"
    assert profile["education"] == [{"school": "Example University", "degree": "", "start": "", "end": ""}]
    assert [item["name"] for item in profile["certifications"]] == ["Fabric Data Engineer"]
    assert profile["skills"] == ["Python"]
    assert "private.example" not in prompts[0]
    assert build(tmp_path, tmp_path / "out") == [] and verifier.check_build(tmp_path / "out") == []
    linkedin_profile.run_drive(drive, "root", tmp_path)
    assert len(prompts) == 1, "the same PDF is not sent to the AI twice"


@pytest.mark.parametrize("answer, text, kind", [
    (gemini.AIError("HTTP 429"), PDF_TEXT, None),
    ({**PDF_ANSWER, "name": "Someone Else"}, PDF_TEXT, None),
    (PDF_ANSWER, "A certificate, not a profile", OWNER),
])
def test_pdf_trouble_keeps_the_current_profile(tmp_path, monkeypatch, answer, text, kind):
    (tmp_path / "profile.json").write_text("current")
    use_pdf(monkeypatch, answer, text)
    problems = linkedin_profile.run_drive(ProfileDrive(("Profile.pdf", b"pdf")), "root", tmp_path)
    assert [problem.kind for problem in problems] == ([kind] if kind else [])
    assert (tmp_path / "profile.json").read_text() == "current"


def test_a_pdf_needs_the_ai_and_a_broken_pdf_is_reported(tmp_path):
    drive = ProfileDrive(("LinkedIn.pdf", b"not a pdf"))
    assert "needs the AI" in linkedin_profile.run_drive(drive, "root", tmp_path)[0].message
    with pytest.raises(linkedin_profile.ExportError):
        linkedin_profile.pdf_text(b"not a pdf")
    assert updates.run_drive(drive, "root", tmp_path, NOW) == []


# Verifier

def test_verifier_accepts_a_good_build_and_catches_a_broken_one(tmp_path):
    out = tmp_path / "out"
    build(ROOT / "samples", out)
    assert verifier.check_build(out) == []
    (out / "media/hills.svg").unlink()
    (out / "personal.html").unlink()
    problems = " ".join(verifier.check_build(out))
    assert "hills.svg" in problems and "personal.html is missing" in problems


def serve(monkeypatch, folder, broken=()):
    def get(url, **_):
        path = url.removeprefix("https://site.example") or "/"
        file = folder / ("index.html" if path == "/" else path[1:])
        response = requests.Response()
        response.status_code = 200 if file.is_file() and path not in broken else 404
        response._content = file.read_bytes() if response.ok else b""
        response.headers["Content-Security-Policy"] = "x"
        response.headers["Content-Type"] = "image/svg+xml" if path.endswith(".svg") else "text/html"
        return response

    monkeypatch.setattr(verifier.requests, "get", get)


def test_live_check(tmp_path, monkeypatch):
    monkeypatch.setenv("BUILD_SOURCEVERSION", "v2")
    build(ROOT / "samples", tmp_path / "out")
    serve(monkeypatch, tmp_path / "out")
    assert verifier.check_live("https://site.example", "v2") == []
    assert "not the latest version" in verifier.check_live("https://site.example", "v3")[0]
    serve(monkeypatch, tmp_path / "out", broken=["/media/hills.svg"])
    assert verifier.check_live("https://site.example") == ["/media/hills.svg: HTTP 404"]


# Daily run and health

def test_undefined_azure_variable_counts_as_missing(monkeypatch):
    monkeypatch.setenv("SITE_URL", "$(SITE_URL)")
    assert setting("SITE_URL") is None


def test_temporary_failure_is_retried_and_heals():
    results = [[Problem("x", TEMPORARY, "down")], []]
    assert daily.run_agent("x", lambda: results.pop(0)) == []


def test_crashing_agent_is_reported_without_private_content():
    def crash():
        raise ValueError("private note text")

    [problem] = daily.run_agent("x", crash)
    assert problem.kind == BUG and "private" not in str(problem)


@pytest.mark.parametrize("error, kind", [
    (http_error(401), OWNER), (http_error(503), TEMPORARY), (requests.ConnectionError(), TEMPORARY), (KeyError("a"), BUG),
])
def test_errors_are_classified(error, kind):
    assert from_exception("x", error).kind == kind


# Healer

BUGGY = Problem("build", BUG, "unexpected KeyError", "mosaic/build.py:1\nKeyError: 'x'", ["mosaic/build.py"])


def suggest(monkeypatch, *edits, passes=True):
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.setattr(gemini, "ask", lambda *_: {"explanation": "Thanks @someone", "edits": list(edits)})
    monkeypatch.setattr(healer, "passes_tests", lambda files: passes)


GOOD_EDIT = {"path": "mosaic/build.py", "old": "MAX_POSTS = 200", "new": "MAX_POSTS = 100"}


def test_healer_opens_a_pull_request_and_never_touches_main(monkeypatch):
    suggest(monkeypatch, GOOD_EDIT)
    github = FakeGitHub()
    healer.heal(github, [BUGGY])
    [pull] = github.sent("POST", "/pulls")
    [change] = github.sent("PUT", "/contents/mosaic/build.py")
    assert pull["head"] == change["branch"] and pull["head"].startswith("healer/")
    assert "@someone" not in pull["body"] and "written by AI" in pull["body"]
    assert not any("merge" in path for _, path, _ in github.calls)
    [issue] = github.sent("POST", "/issues")
    assert "https://github.com/pull/1" in issue["body"]


@pytest.mark.parametrize("edits, passes", [
    ([], True),
    ([{**GOOD_EDIT, "path": "mosaic/healer.py"}], True),
    ([{**GOOD_EDIT, "path": "../outside.py"}], True),
    ([{**GOOD_EDIT, "old": "not in the file"}], True),
    ([{**GOOD_EDIT, "new": "def ("}], True),
    ([GOOD_EDIT], False),
])
def test_unsafe_or_failing_fixes_are_only_reported(monkeypatch, edits, passes):
    suggest(monkeypatch, *edits, passes=passes)
    github = FakeGitHub()
    healer.heal(github, [BUGGY])
    assert not github.sent("POST", "/pulls") and not github.sent("POST", "/git/refs")
    assert "No automatic fix" in github.sent("POST", "/issues")[0]["body"]


def test_healer_does_not_repeat_itself(monkeypatch):
    suggest(monkeypatch, GOOD_EDIT)
    github = FakeGitHub(refs=[f"/git/ref/heads/healer/{healer.signature(BUGGY.trace)}"])
    healer.heal(github, [BUGGY])
    body = github.sent("POST", "/issues")[0]["body"]
    assert "already suggested" in body and not github.sent("POST", "/pulls")
    again = FakeGitHub([{"number": 1, "body": body}], github.refs)
    healer.heal(again, [BUGGY])
    assert {method for method, _, _ in again.calls} == {"GET"}


def test_healer_closes_the_issue_when_healthy():
    github = FakeGitHub([{"number": 5, "body": "old"}])
    healer.heal(github, [])
    assert github.closed == [5]


def test_missing_report_means_the_run_crashed(tmp_path):
    assert "stopped before finishing" in load_report(tmp_path / "none.json")[0][0].message


@pytest.mark.skipif("MOSAIC_NESTED" in os.environ, reason="this test runs the tests, so don't nest it")
def test_fixes_are_really_tested():
    source = (ROOT / "mosaic/build.py").read_text()
    assert healer.passes_tests({"mosaic/build.py": source})
    assert not healer.passes_tests({"mosaic/build.py": source.replace("def build(", "def broken(")})


# Inspector and Watchdog

STATUSES = [
    Status("updates", "Secret | [trip](x)", "waiting", "personal, so waiting until 2027-01-09"),
    Status("updates", "Talk", "published"),
    Status("profile", "LinkedIn profile", "missing", "none"),
]


def test_every_state_the_agents_use_is_explained():
    import re

    code = "".join((ROOT / "mosaic" / name).read_text() for name in ("updates/agent.py", "linkedin_profile.py"))
    used = set(re.findall(r'note\("(\w+)"', code)) | set(re.findall(r'NotYet\([^\n]*, "(\w+)"\)', code)) | {"waiting"}
    assert {"published", "settling", "ai", "held", "empty", "download", "problem", "missing"} <= used
    assert used <= inspector.MEANING.keys()


def test_names_and_dates_stay_out_of_the_public_status():
    private = inspector.private_summary([], STATUSES)
    public = inspector.public_status([], STATUSES, "https://site.example", NOW)
    assert "Secret \\| \\[trip\\]" in private and "2027-01-09" in private
    assert not any(word in public for word in ("Secret", "Talk", "2027-01-09", "aiting", "away"))
    assert "1 of 2" in public


def test_report_survives_a_round_trip(tmp_path):
    save_report(tmp_path / "r.json", [BUGGY], STATUSES)
    assert load_report(tmp_path / "r.json") == ([BUGGY], STATUSES)


def test_status_issue_is_reused():
    github = FakeGitHub()
    inspector.update_status_issue(github, "x")
    assert github.sent("POST", "/issues")
    github = FakeGitHub([{"number": 3}])
    inspector.update_status_issue(github, "x")
    assert github.sent("PATCH", "/issues/3") and not github.sent("POST", "/issues")


def watch(monkeypatch, body, site_problems=()):
    monkeypatch.setattr(verifier, "check_live", lambda url: list(site_problems))
    return watchdog.find_problems(FakeGitHub([{"number": 1, "body": body}]), NOW)


def test_watchdog_notices_silence_and_a_broken_site(monkeypatch):
    fresh = inspector.public_status([], [], "https://site.example", NOW - timedelta(hours=3))
    old = inspector.public_status([], [], "https://site.example", NOW - timedelta(hours=40))
    assert watch(monkeypatch, fresh) == []
    assert "last reported on 28 Dec 2026" in watch(monkeypatch, old)[0]
    assert watch(monkeypatch, fresh, ["/: HTTP 500"]) == ["Live site: /: HTTP 500"]
    assert "has not reported in" in watch(monkeypatch, "edited by hand")[0]
    assert "has not reported in" in watchdog.find_problems(FakeGitHub(), NOW)[0]


def test_watchdog_opens_one_issue_and_closes_it():
    github = FakeGitHub()
    watchdog.report(github, ["down"])
    [issue] = github.sent("POST", "/issues")
    again = FakeGitHub([{"number": 1, "body": issue["body"]}])
    watchdog.report(again, ["down"])
    assert again.calls == []
    watchdog.report(again, [])
    assert again.closed == [1]


def test_paused_watchdog_is_reported(monkeypatch):
    reply = requests.Response()
    reply.status_code, reply._content = 200, b'{"state": "disabled_inactivity"}'
    monkeypatch.setattr(inspector.requests, "get", lambda *_, **__: reply)
    assert inspector.check_watchdog("a/b")[0].kind == OWNER
    reply._content = b'{"state": "active"}'
    assert inspector.check_watchdog("a/b") == []


def test_fresh_uploads_are_picked_up_in_the_same_run(tmp_path, monkeypatch):
    waits, states = [], ["settling", "published"]

    def fake_run(content, now, statuses):
        statuses["f"] = Status("updates", "f", states.pop(0))
        return []

    monkeypatch.setattr(daily.updates, "run", fake_run)
    monkeypatch.setattr(daily.time, "sleep", waits.append)
    statuses = {}
    assert daily.run_updates(tmp_path, statuses) == []
    assert waits == [600] and statuses["f"].state == "published"


def test_watchdog_shows_why_it_could_not_raise_the_alarm(monkeypatch, capsys):
    github = FakeGitHub()
    refused = http_error(403)
    refused.response._content = b'{"message": "Resource not accessible"}'

    def call(method, path, **_):
        raise refused

    github.call = call
    monkeypatch.setattr(watchdog, "connect", lambda: github)
    with pytest.raises(SystemExit) as stopped:
        watchdog.main()
    output = capsys.readouterr().out
    assert stopped.value.code == 1
    assert "has not reported in" in output and "HTTP 403 Resource not accessible" in output


def test_a_missing_or_broken_ai_key_is_never_silent(monkeypatch):
    statuses = {}
    [problem] = daily.check_ai(statuses)
    assert "GEMINI_API_KEY is not set" in problem.message and statuses["ai"].state == "ai_off"
    monkeypatch.setenv("GEMINI_API_KEY", "test")
    monkeypatch.setattr(gemini, "usage", {"ok": 0, "failed": 2, "error": "HTTP 403"})
    assert "HTTP 403" in daily.check_ai(statuses)[0].message and statuses["ai"].state == "ai_failing"
    monkeypatch.setattr(gemini, "usage", {"ok": 3, "failed": 0, "error": ""})
    assert daily.check_ai(statuses) == [] and statuses["ai"].state == "ai_on"
    assert "**AI writing:** working" in inspector.public_status([], list(statuses.values()), None, NOW)


def test_the_ai_model_and_key_come_from_settings(monkeypatch):
    sent = []

    def post(url, headers, **_):
        sent.append((url, headers["x-goog-api-key"]))
        return http_error(404).response

    monkeypatch.setattr(gemini.requests, "post", post)
    monkeypatch.setenv("GEMINI_API_KEY", "my-key")
    monkeypatch.setenv("GEMINI_MODEL", "my-model")
    with pytest.raises(gemini.AIError, match="check GEMINI_MODEL"):
        gemini.request("hello", {})
    monkeypatch.setenv("GEMINI_MODEL", "$(GEMINI_MODEL)")  # how Azure DevOps passes a variable that isn't set
    with pytest.raises(gemini.AIError):
        gemini.request("hello", {})
    assert sent == [(f"{gemini.API}/my-model:generateContent", "my-key"),
                    (f"{gemini.API}/{gemini.DEFAULT_MODEL}:generateContent", "my-key")]
    assert gemini.status()[1].startswith(gemini.DEFAULT_MODEL)
