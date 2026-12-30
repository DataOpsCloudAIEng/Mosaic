"""Healer agent: python -m mosaic.healer, after the daily run.

- Keeps one GitHub issue listing current problems, and closes it when all is well.
- For a bug in the code, asks the AI for a fix, tests it, and opens a pull request.
  It never merges: a person decides what runs on the live site.
"""

import ast
import base64
import hashlib
import json
import os
import shutil
import subprocess
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

import requests

from mosaic import gemini
from mosaic.daily import REPORT
from mosaic.github import GitHub, connect
from mosaic.health import BUG, OWNER, ROOT, TEMPORARY, Problem

LABEL = "mosaic-health"
TITLE = "Mosaic needs attention"
PROTECTED = {"mosaic/healer.py", "mosaic/health.py", "mosaic/github.py"}  # the Healer can't loosen its own rules
MAX_FILES, MAX_EDITS, MAX_NEW_TEXT = 3, 5, 8000
TEST_TIMEOUT = 300
NEEDED_FOR_TESTS = ("mosaic", "templates", "static", "samples", "tests", "site.json")

HEADINGS = {
    OWNER: "Needs you",
    BUG: "Problem in the code",
    TEMPORARY: "Probably temporary (will be tried again tomorrow)",
}

PROMPT = """A Python program failed. Propose the smallest fix for the cause of this error.

Rules:
- Edit only the files shown. Each edit replaces "old", copied exactly and occurring once in
  the file, with "new".
- Do not hide the error with a broad except, and do not remove checks or privacy safeguards.
- If you are not confident about the cause, return an empty list of edits.
- explanation: at most 3 plain sentences on the cause and the fix.

"""
PROPERTIES = {
    "explanation": {"type": "STRING"},
    "edits": {
        "type": "ARRAY",
        "items": {
            "type": "OBJECT",
            "properties": {name: {"type": "STRING"} for name in ("path", "old", "new")},
            "required": ["path", "old", "new"],
        },
    },
}


class NoFix(Exception):
    pass


@dataclass(frozen=True)
class Fix:
    explanation: str
    files: dict[str, str]


def signature(text: str) -> str:
    return hashlib.sha256(text.encode()).hexdigest()[:10]


def apply_edits(sources: dict[str, str], edits) -> dict[str, str]:
    """Apply the AI's edits in memory, refusing anything outside the files it was shown."""
    if not isinstance(edits, list) or not edits:
        raise NoFix("the AI was not confident about a fix")
    if len(edits) > MAX_EDITS or sum(len(str(edit.get("new", ""))) for edit in edits) > MAX_NEW_TEXT:
        raise NoFix("the suggested fix was too large")
    changed = {}
    for edit in edits:
        path, old, new = edit.get("path"), edit.get("old"), edit.get("new")
        if path not in sources or not old or not isinstance(new, str):
            raise NoFix("the suggested fix touched a file it may not change")
        text = changed.get(path, sources[path])
        if text.count(old) != 1:
            raise NoFix("the suggested fix did not match the code")
        changed[path] = text.replace(old, new)
    for path, text in changed.items():
        try:
            ast.parse(text)
        except SyntaxError as error:
            raise NoFix("the suggested fix was not valid Python") from error
    return changed


def passes_tests(files: dict[str, str]) -> bool:
    """Run the tests on a copy, without giving the changed code any keys."""
    with tempfile.TemporaryDirectory() as temp:
        copy = Path(temp) / "copy"
        copy.mkdir()
        for name in NEEDED_FOR_TESTS:
            source = ROOT / name
            if source.is_dir():
                shutil.copytree(source, copy / name, ignore=shutil.ignore_patterns("__pycache__"))
            else:
                shutil.copy2(source, copy / name)
        for path, text in files.items():
            (copy / path).write_text(text, encoding="utf-8")
        try:
            result = subprocess.run(
                [sys.executable, "-m", "pytest", "-q", "-x", "-p", "no:cacheprovider"],
                cwd=copy,
                env={"PATH": os.environ.get("PATH", ""), "HOME": temp, "MOSAIC_NESTED": "1"},
                capture_output=True,
                timeout=TEST_TIMEOUT,
            )
        except subprocess.TimeoutExpired:
            return False
        return result.returncode == 0


def propose_fix(problem: Problem) -> Fix:
    if not gemini.available():
        raise NoFix("no AI key is set")
    paths = [path for path in problem.files if path not in PROTECTED][-MAX_FILES:]
    if not paths:
        raise NoFix("the problem is not in a file the Healer may change")
    sources = {path: (ROOT / path).read_text(encoding="utf-8") for path in paths}
    shown = "\n\n".join(f"File {path}:\n{text}" for path, text in sources.items())
    try:
        answer = gemini.ask(f"{PROMPT}Error:\n{problem.trace}\n\n{shown}", PROPERTIES)
    except gemini.AIError as error:
        raise NoFix(f"the AI was unavailable ({error})") from error
    files = apply_edits(sources, answer["edits"])
    if not passes_tests(files):
        raise NoFix("the suggested fix did not pass the tests")
    return Fix(str(answer["explanation"])[:1000], files)


def open_pull_request(github: GitHub, problem: Problem, fix: Fix, branch: str) -> str:
    main = github.call("GET", "/git/ref/heads/main")["object"]["sha"]
    github.call("POST", "/git/refs", json={"ref": f"refs/heads/{branch}", "sha": main})
    for path, text in fix.files.items():
        current = github.call("GET", f"/contents/{path}", params={"ref": branch})
        github.call(
            "PUT",
            f"/contents/{path}",
            json={
                "message": f"Fix {problem.message} in {problem.agent}",
                "content": base64.b64encode(text.encode()).decode(),
                "sha": current["sha"],
                "branch": branch,
            },
        )
    explanation = fix.explanation.replace("@", "(at)")  # never notify a stranger
    body = (
        f"**This fix was written by AI. Read it before merging.** The existing tests pass, "
        f"but they may not cover this problem.\n\n{explanation}\n\n"
        f"```\n{problem.trace}\n```\n\nMerging deploys it. To reject it, close this and keep the branch, "
        f"so the same fix isn't suggested again."
    )
    pull = github.call(
        "POST",
        "/pulls",
        json={"title": f"Healer: {problem.message} in {problem.agent}", "head": branch, "base": "main", "body": body},
    )
    return pull["html_url"]


def heal_bug(github: GitHub, problem: Problem) -> str:
    """Try to fix one bug and describe the outcome for the issue."""
    branch = f"healer/{signature(problem.trace)}"
    try:
        github.call("GET", f"/git/ref/heads/{branch}")
        return f"A fix was already suggested on branch `{branch}`."
    except requests.HTTPError as error:
        if error.response is None or error.response.status_code != 404:
            raise
    try:
        return f"Suggested fix, for you to review: {open_pull_request(github, problem, propose_fix(problem), branch)}"
    except NoFix as reason:
        return f"No automatic fix: {reason}."


def describe(problems: list[Problem], outcomes: dict[str, str]) -> str:
    lines = ["The daily run found problems. This issue closes by itself once they are gone."]
    for kind, heading in HEADINGS.items():
        group = [problem for problem in problems if problem.kind == kind]
        if group:
            lines += ["", f"### {heading}"]
        for problem in group:
            lines.append(f"- **{problem.agent}**: {problem.message}")
            if problem.trace:
                lines += ["", "  ```", *(f"  {line}" for line in problem.trace.splitlines()), "  ```", ""]
            if outcome := outcomes.get(problem.trace):
                lines.append(f"  {outcome}")
    return "\n".join(lines)


def update_issue(github: GitHub, problems: list[Problem], outcomes: dict[str, str]) -> None:
    issues = list(github.open_issues(LABEL))
    if not problems:
        for issue in issues:
            github.comment(issue["number"], "Everything is working again.")
            github.close(issue["number"])
        return
    body = describe(problems, outcomes)
    if not issues:
        github.call("POST", "/issues", json={"title": TITLE, "body": body, "labels": [LABEL]})
    elif (issues[0].get("body") or "").replace("\r\n", "\n") != body:
        github.call("PATCH", f"/issues/{issues[0]['number']}", json={"body": body})


def load_report(path: Path) -> list[Problem]:
    try:
        return [Problem(**item) for item in json.loads(path.read_text(encoding="utf-8"))]
    except (OSError, ValueError, TypeError):
        return [Problem("daily run", OWNER, "stopped before finishing; see the log in Azure DevOps")]


def heal(github: GitHub | None, problems: list[Problem]) -> None:
    if not github:
        print("GitHub is not connected yet, so problems are only listed here")
        return
    outcomes: dict[str, str] = {}
    for problem in problems:
        if problem.kind == BUG and problem.trace and problem.trace not in outcomes:
            try:
                outcomes[problem.trace] = heal_bug(github, problem)
            except requests.RequestException as error:
                outcomes[problem.trace] = f"No automatic fix: GitHub refused the request ({type(error).__name__})."
            print(outcomes[problem.trace])
    update_issue(github, problems, outcomes)


def main() -> None:
    problems = load_report(REPORT)
    for problem in problems:
        print(f"{problem.kind}: {problem.agent}: {problem.message}")
    try:
        heal(connect(), problems)
    except requests.RequestException as error:
        sys.exit(f"Could not update GitHub: {type(error).__name__}")
    if problems:
        sys.exit(f"{len(problems)} problem(s) need attention")  # a failed run makes Azure DevOps notify you
    print("Healthy")


if __name__ == "__main__":
    main()
