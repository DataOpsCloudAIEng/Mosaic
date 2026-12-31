"""The daily run: python -m mosaic.daily

Runs every agent, retries temporary failures once, checks the result, and writes
run-report.json for the Healer. A failing agent never stops the others.
"""

import json
import subprocess
import time
from collections.abc import Callable
from dataclasses import asdict
from datetime import datetime, timezone
from pathlib import Path

from mosaic import linkedin_profile, verifier
from mosaic.build import build
from mosaic.config import setting
from mosaic.health import BUG, OWNER, ROOT, TEMPORARY, Problem, from_exception
from mosaic.updates import agent as updates

REPORT = ROOT / "run-report.json"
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
    now, content = datetime.now(timezone.utc), ROOT / "content"
    problems = run_agent("live site", check_live_site)
    problems += run_agent("profile", lambda: linkedin_profile.run(content, now))
    problems += run_agent("updates", lambda: updates.run(content, now))
    found, publish = check_new_site(content, ROOT / "dist")
    for problem in found:
        print(f"{problem.agent}: {problem.message}")
    REPORT.write_text(json.dumps([asdict(problem) for problem in problems + found], indent=2), encoding="utf-8")
    print("Safe to publish" if publish else "NOT publishing: the new site failed its checks")
    print(f"##vso[task.setvariable variable=publish]{str(publish).lower()}")


if __name__ == "__main__":
    main()
