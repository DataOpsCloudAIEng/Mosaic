"""Watchdog: python -m mosaic.watchdog, once a day on GitHub Actions.

Runs apart from Azure DevOps, so it notices when the daily run itself has stopped.
It opens an issue as GitHub's own bot, which means GitHub can email you about it.
"""

import json
import sys
from datetime import datetime, timedelta, timezone

import requests

from mosaic import verifier
from mosaic.github import GitHub, connect
from mosaic.inspector import LABEL as STATUS_LABEL
from mosaic.inspector import MARKER

LABEL, TITLE = "mosaic-watchdog", "Mosaic has stopped or the site is down"
MAX_SILENCE = timedelta(hours=36)  # one missed daily run, with some slack


def read_heartbeat(body: str) -> tuple[datetime, str | None] | None:
    try:
        data = json.loads(body.split(MARKER, 1)[1].split(" -->", 1)[0])
        return datetime.fromisoformat(data["ran"]), data.get("site")
    except (IndexError, KeyError, TypeError, ValueError):
        return None


def find_problems(github: GitHub, now: datetime) -> list[str]:
    issue = next(github.open_issues(STATUS_LABEL), None)
    heartbeat = read_heartbeat(issue.get("body") or "") if issue else None
    if not heartbeat:
        return [
            "The daily run has not reported in. Check that the daily pipeline in Azure DevOps runs, "
            "and that `GITHUB_TOKEN` has not expired."
        ]
    ran, site = heartbeat
    problems = []
    if now - ran > MAX_SILENCE:
        problems.append(
            f"The daily run last reported on {ran:%d %b %Y}. In Azure DevOps, check that the daily pipeline is "
            "enabled and has free minutes left, and that `GITHUB_TOKEN` has not expired."
        )
    if site and site.startswith("https://"):
        problems += [f"Live site: {problem}" for problem in verifier.check_live(site)]
    return problems


def report(github: GitHub, problems: list[str]) -> None:
    issues = list(github.open_issues(LABEL))
    if not problems:
        for issue in issues:
            github.comment(issue["number"], "Everything is working again.")
            github.close(issue["number"])
        return
    body = "\n".join(["This issue closes by itself once these are fixed.", "", *(f"- {line}" for line in problems)])
    if not issues:
        issue = github.call("POST", "/issues", json={"title": TITLE, "body": body, "labels": [LABEL]})
        show("notice", f"Opened issue #{issue['number']}")
    elif issues[0].get("body") != body:
        github.call("PATCH", f"/issues/{issues[0]['number']}", json={"body": body})


def show(level: str, message: str) -> None:
    """Print a message that GitHub also displays on the run's own page."""
    text = message.replace("%", "%25").replace("\r", "%0D").replace("\n", "%0A")
    print(f"::{level} title=Watchdog::{text}", flush=True)


def explain(error: requests.RequestException) -> str:
    """Say why GitHub refused, in its own words."""
    if error.response is None:
        return type(error).__name__
    try:
        reason = error.response.json().get("message", "")
    except (ValueError, AttributeError):
        reason = ""
    return f"HTTP {error.response.status_code} {reason}".strip()


def main() -> None:
    github = connect()
    if not github:
        sys.exit("Set GITHUB_REPO and GITHUB_TOKEN")
    try:
        problems = find_problems(github, datetime.now(timezone.utc))
    except requests.RequestException as error:
        show("error", f"Could not read the status issue: {explain(error)}")
        sys.exit(1)
    for problem in problems:
        show("error", problem)
    try:
        report(github, problems)
    except requests.RequestException as error:
        show("error", f"Could not update the alert issue: {explain(error)}")
        sys.exit(1)
    if problems:
        sys.exit(1)
    print("The daily run and the live site are fine")


if __name__ == "__main__":
    main()
