"""How agents report problems. Reports may become public, so they hold no post or trip content."""

import traceback
from dataclasses import dataclass, field
from pathlib import Path

import requests
from google.auth.exceptions import GoogleAuthError

ROOT = Path(__file__).resolve().parent.parent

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
