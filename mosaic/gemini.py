"""Ask Gemini for a JSON answer. Callers must cope with AIError: the free tier can fail at any time."""

import json
import time

import requests

from mosaic.config import setting

API = "https://generativelanguage.googleapis.com/v1beta/models"
DEFAULT_MODEL = "gemini-3.5-flash-lite"
RETRY_WAITS = (5, 20)
HINTS = {
    400: "check GEMINI_API_KEY and GEMINI_MODEL",
    401: "the key was refused; check GEMINI_API_KEY",
    403: "the key was refused; check GEMINI_API_KEY",
    404: "the model was not found; check GEMINI_MODEL",
    429: "the free limit was reached",
}


class AIError(Exception):
    pass


usage = {"ok": 0, "failed": 0, "error": ""}  # what happened in this run, for the Inspector


def model() -> str:
    """The model to use: the GEMINI_MODEL setting, or the default."""
    return setting("GEMINI_MODEL") or DEFAULT_MODEL


def available() -> bool:
    return setting("GEMINI_API_KEY") is not None


def status() -> tuple[str, str]:
    """Whether the AI worked in this run: a state the Inspector explains, and the detail."""
    if not available():
        return "ai_off", "GEMINI_API_KEY is not set, so nothing is written by AI"
    if usage["failed"] and not usage["ok"]:
        return "ai_failing", f"{model()}: all {usage['failed']} request(s) failed ({usage['error']})"
    if usage["failed"]:
        return "ai_on", f"{model()}: {usage['ok']} request(s) answered, {usage['failed']} failed ({usage['error']})"
    return "ai_on", f"{model()}: " + (f"{usage['ok']} request(s) answered" if usage["ok"] else "nothing needed writing")


def ask(prompt: str, properties: dict) -> dict:
    """Send a prompt and return an object with exactly the requested properties."""
    try:
        answer = request(prompt, properties)
    except AIError as error:
        usage["failed"] += 1
        usage["error"] = str(error)
        raise
    usage["ok"] += 1
    return answer


def request(prompt: str, properties: dict) -> dict:
    body = {
        "contents": [{"parts": [{"text": prompt}]}],
        "generationConfig": {
            "responseMimeType": "application/json",
            "responseSchema": {"type": "OBJECT", "properties": properties, "required": list(properties)},
        },
    }
    for wait in (*RETRY_WAITS, None):
        try:
            response = requests.post(
                f"{API}/{model()}:generateContent",
                headers={"x-goog-api-key": setting("GEMINI_API_KEY") or ""},
                json=body,
                timeout=120,
            )
            if response.ok:
                break
            code = response.status_code
            problem = f"HTTP {code}" + (f", {HINTS[code]}" if code in HINTS else "")
            temporary = response.status_code == 429 or response.status_code >= 500
        except requests.RequestException as error:
            problem, temporary = type(error).__name__, True
        if wait is None or not temporary:
            raise AIError(problem)
        time.sleep(wait)
    try:
        parts = response.json()["candidates"][0]["content"]["parts"]
        answer = json.loads("".join(part.get("text", "") for part in parts if not part.get("thought")))
        return {name: answer[name] for name in properties}
    except (KeyError, IndexError, TypeError, AttributeError, ValueError) as error:
        raise AIError("unexpected answer format") from error
