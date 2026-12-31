"""Inspector agent: python -m mosaic.inspector, after the daily run and before the Healer.

Explains what happened to every folder and what, if anything, you should do:
- in Azure DevOps, on the run's summary page, with folder names (only you can see it)
- on GitHub, in the "Mosaic status" issue, as totals only (anyone may see it)

The GitHub issue also tells the Watchdog that the daily run is alive.
"""

import json
import sys
from datetime import datetime, timedelta, timezone

import requests

from mosaic.config import setting
from mosaic.github import GitHub, connect
from mosaic.health import OWNER, REPORT, ROOT, Problem, Status, load_report, save_report

SUMMARY = ROOT / "run-summary.md"
LABEL, TITLE = "mosaic-status", "Mosaic status"
MARKER = "<!-- mosaic-heartbeat "
INDIA = timezone(timedelta(hours=5, minutes=30))

# state: (what it means, what to do)
MEANING = {
    "published": ("On the site", "Nothing"),
    "waiting": ("Waiting, so the site doesn't show you are away", "Nothing; it publishes by itself"),
    "settling": ("Files were still being added", "Nothing; the next run picks it up"),
    "ai": ("The AI could not sort it", "Nothing yet, or add professional or personal to the folder name"),
    "held": ("Kept off the site by #nosite", "Remove #nosite from the note to publish it"),
    "empty": ("The folder is empty", "Add photos or a note"),
    "download": ("Holds a LinkedIn download", "Nothing"),
    "missing": ("Nothing found", "Add it when you are ready"),
    "problem": ("Needs fixing", "See the reason"),
    "ai_wait": ("Waiting for the AI", "Nothing; it is tried again on the next run"),
    "ai_on": ("Working", "Nothing"),
    "ai_off": ("Not set up", "Add GEMINI_API_KEY to the daily pipeline's variables"),
    "ai_failing": ("Failing", "Check the key at aistudio.google.com; if the free limit was reached, it works again tomorrow"),
}


def cell(text: str) -> str:
    """Keep folder names from breaking the table or adding links."""
    for character in "\\`*_[]<>|#":
        text = text.replace(character, f"\\{character}")
    return " ".join(text.split())


def private_summary(problems: list[Problem], statuses: list[Status]) -> str:
    lines = ["# Mosaic daily run", "", f"{len(problems)} problem(s)" if problems else "Everything is working.", ""]
    if statuses:
        lines += ["| Item | Status | Reason | What to do |", "|---|---|---|---|"]
        for status in statuses:
            meaning, action = MEANING[status.state]
            lines.append(f"| {cell(status.name)} | {meaning} | {cell(status.message)} | {action} |")
    if problems:
        lines += ["", "## Problems", ""]
        lines += [f"- **{cell(problem.agent)}**: {cell(problem.message)}" for problem in problems]
    return "\n".join(lines) + "\n"


def public_status(problems: list[Problem], statuses: list[Status], site: str | None, now: datetime) -> str:
    """Totals only: names, dates or even "waiting" could reveal that you are away from home."""
    states = [status.state for status in statuses if status.agent == "updates"]
    heartbeat = json.dumps({"ran": now.isoformat(), "site": site})
    lines = [
        "Updated by the Inspector after every daily run. Keep this issue open: the Watchdog reads it.",
        "",
        f"- **Last run:** {now.astimezone(INDIA):%d %b %Y, %H:%M} India time",
        f"- **Result:** {f'{len(problems)} problem(s)' if problems else 'everything is working'}",
        f"- **AI writing:** {next((MEANING[s.state][0].lower() for s in statuses if s.agent == 'ai'), 'not checked')}",
        f"- **Folders on the site:** {states.count('published')} of {len(states)}",
        "",
        "Folder names and reasons are on the run's summary page in Azure DevOps.",
        "",
        f"{MARKER}{heartbeat} -->",
    ]
    return "\n".join(lines)


def update_status_issue(github: GitHub, body: str) -> None:
    issue = next(github.open_issues(LABEL), None)
    if issue:
        github.call("PATCH", f"/issues/{issue['number']}", json={"body": body})
    else:
        github.call("POST", "/issues", json={"title": TITLE, "body": body, "labels": [LABEL]})


def check_watchdog(repo: str | None) -> list[Problem]:
    """GitHub pauses scheduled workflows in public repositories after 60 quiet days."""
    if not repo:
        return []
    url = f"https://api.github.com/repos/{repo}/actions/workflows/watchdog.yml"
    try:
        response = requests.get(url, timeout=30)
        state = response.json().get("state", "") if response.ok else ""
    except (requests.RequestException, ValueError):
        return []  # not worth an alarm; it is checked again tomorrow
    if state.startswith("disabled"):
        return [Problem("watchdog", OWNER, "is paused; on GitHub open Actions > Watchdog and choose Enable workflow")]
    return []


def main() -> None:
    problems, statuses = load_report(REPORT)
    problems += check_watchdog(setting("GITHUB_REPO"))
    save_report(REPORT, problems, statuses)
    SUMMARY.write_text(private_summary(problems, statuses), encoding="utf-8")
    print(f"##vso[task.uploadsummary]{SUMMARY}")
    print(f"{len(statuses)} item(s) inspected; see the run's summary page")
    github = connect()
    if not github:
        print("GitHub is not connected yet, so the status issue was not updated")
        return
    try:
        update_status_issue(github, public_status(problems, statuses, setting("SITE_URL"), datetime.now(timezone.utc)))
    except requests.RequestException as error:
        # The Watchdog raises the alarm if this keeps happening.
        print(f"could not update the status issue: {type(error).__name__}", file=sys.stderr)


if __name__ == "__main__":
    main()
