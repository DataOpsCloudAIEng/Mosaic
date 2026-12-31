"""The daily run: python -m mosaic.daily

Runs every agent, retries temporary failures once, checks the result, and writes
run-report.json for the Inspector and the Healer. A failing agent never stops the others.
"""

import subprocess
import time
from collections.abc import Callable
from datetime import datetime, timezone
from pathlib import Path

from mosaic import gemini, linkedin_profile, quotes, summary, verifier
from mosaic.build import build
from mosaic.config import setting
from mosaic.health import BUG, OWNER, REPORT, ROOT, TEMPORARY, Problem, Status, from_exception, save_report
from mosaic.updates import agent as updates

RETRY_WAIT = 60
DEPLOY_TIME = 3600  # seconds a new commit gets to reach the live site


def run_agent(name: str, action: Callable[[], list[Problem]]) -> list[Problem]:
    """Agents skip finished work, so running one again is safe."""
    print(f"{name}:", flush=True)
    for attempt in (1, 2):
        try:
            problems = action()
        except Exception as error:
            problems = [from_exception(name, error)]
        if attempt == 1 and any(problem.kind == TEMPORARY for problem in problems):
            print(f"  temporary failure; trying again in {RETRY_WAIT} seconds", flush=True)
            time.sleep(RETRY_WAIT)
            continue
        break
    for problem in problems:
        print(f"  {problem.kind}: {problem.message}")
    return problems


def run_updates(content: Path, statuses: dict[str, Status]) -> list[Problem]:
    """Run the Updates agent, and again a little later if you were still adding files."""

    def action() -> list[Problem]:
        return updates.run(content, datetime.now(timezone.utc), statuses)

    problems = run_agent("updates", action)
    if any(status.state == "settling" for status in statuses.values()):
        print("  files were just added; waiting for the upload to finish", flush=True)
        time.sleep(updates.UPLOAD_SETTLE.total_seconds())
        problems = run_agent("updates", action)
    return problems


def check_ai(statuses: dict[str, Status]) -> list[Problem]:
    """Say whether the AI really wrote today's text, so a missing or broken key is never silent."""
    state, message = gemini.status()
    statuses["ai"] = Status("ai", "AI writing (Gemini)", state, message)
    return [] if state == "ai_on" else [Problem("ai", OWNER, message)]


def check_live_site() -> list[Problem]:
    url = setting("SITE_URL")
    if not url:
        print("  no SITE_URL yet; skipped")
        return []
    version, committed = subprocess.run(
        ["git", "log", "-1", "--format=%H %ct"], cwd=ROOT, capture_output=True, text=True, check=True
    ).stdout.split()
    settled = time.time() - int(committed) > DEPLOY_TIME
    return [Problem("live site", OWNER, text) for text in verifier.check_live(url, version if settled else None)]


def check_new_site(content: Path, dist: Path) -> tuple[list[Problem], bool]:
    """Build and check the site. Returns problems, and whether it is safe to publish."""
    try:
        skipped = [Problem("content", OWNER, f"skipped {text}") for text in build(content, dist)]
        faults = [Problem("verifier", BUG, text) for text in verifier.check_build(dist)]
    except Exception as error:
        return [from_exception("build", error)], False
    return skipped + faults, not faults


def main() -> None:
    content = ROOT / "content"
    statuses: dict[str, Status] = {}
    problems = run_agent("live site", check_live_site)
    problems += run_agent("profile", lambda: linkedin_profile.run(content, statuses))
    problems += run_updates(content, statuses)
    problems += run_agent("summary", lambda: summary.run(content, statuses))
    problems += run_agent("quotes", lambda: quotes.run(content, datetime.now(timezone.utc), statuses))
    problems += check_ai(statuses)
    found, publish = check_new_site(content, ROOT / "dist")
    for problem in found:
        print(f"{problem.agent}: {problem.message}")
    save_report(REPORT, problems + found, list(statuses.values()))
    print("Safe to publish" if publish else "NOT publishing: the new site failed its checks")
    print(f"##vso[task.setvariable variable=publish]{str(publish).lower()}")


if __name__ == "__main__":
    main()
