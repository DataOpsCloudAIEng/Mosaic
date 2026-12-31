"""How agents report problems. Reports may become public, so they hold no private content."""

import json
import traceback
from dataclasses import asdict, dataclass, field
from pathlib import Path

import requests
from google.auth.exceptions import GoogleAuthError

ROOT = Path(__file__).resolve().parent.parent
REPORT = ROOT / "run-report.json"

OWNER = "owner"  # you need to fix something, such as a form or a key
TEMPORARY = "temporary"  # likely to pass by itself
BUG = "bug"  # the code needs changing

# Messages of these errors name code, not content, so they are safe to report.
CODE_ERRORS = (KeyError, AttributeError, ImportError, NameError, TypeError)


@dataclass(frozen=True)
class Problem:
    agent: str
    kind: str
    message: str
    trace: str = ""
    files: list[str] = field(default_factory=list)


@dataclass(frozen=True)
class Status:
    """What happened to one item. The name and message are private: never put them on GitHub."""

    agent: str
    name: str
    state: str
    message: str = ""


def save_report(path: Path, problems: list[Problem], statuses: list[Status]) -> None:
    report = {"problems": [asdict(p) for p in problems], "statuses": [asdict(s) for s in statuses]}
    path.write_text(json.dumps(report, indent=2), encoding="utf-8")


def load_report(path: Path) -> tuple[list[Problem], list[Status]]:
    try:
        report = json.loads(path.read_text(encoding="utf-8"))
        return [Problem(**item) for item in report["problems"]], [Status(**item) for item in report["statuses"]]
    except (OSError, ValueError, TypeError, KeyError):
        return [Problem("daily run", OWNER, "stopped before finishing; see the log in Azure DevOps")], []


def from_exception(agent: str, error: Exception, subject: str = "") -> Problem:
    prefix = f"{subject}: " if subject else ""
    name = type(error).__name__
    if isinstance(error, requests.HTTPError) and error.response is not None:
        status = error.response.status_code
        if status in (401, 403, 404):
            return Problem(agent, OWNER, f"{prefix}access refused (HTTP {status}); check the key and its permissions")
        if status == 429 or status >= 500:
            return Problem(agent, TEMPORARY, f"{prefix}service unavailable (HTTP {status})")
        name = f"HTTP {status}"
    elif isinstance(error, (requests.RequestException, GoogleAuthError, ConnectionError, TimeoutError)):
        return Problem(agent, TEMPORARY, f"{prefix}{name}")

    lines, files = [], []
    for frame in traceback.extract_tb(error.__traceback__):
        path = Path(frame.filename)
        if path.is_relative_to(ROOT / "mosaic"):
            relative = path.relative_to(ROOT).as_posix()
            lines.append(f"{relative}:{frame.lineno} in {frame.name}: {frame.line}")
            files = [file for file in files if file != relative] + [relative]
    detail = f": {error}" if isinstance(error, CODE_ERRORS) else ""
    lines.append(f"{name}{detail}"[:300])
    return Problem(agent, BUG, f"{prefix}unexpected {name}", "\n".join(lines), files)
