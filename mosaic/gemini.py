"""Ask Gemini for a JSON answer. Callers must cope with AIError: the free tier can fail at any time."""

import json
import time

import requests

from mosaic.config import setting

API = "https://generativelanguage.googleapis.com/v1beta/models"
DEFAULT_MODEL = "gemini-3.5-flash-lite"
RETRY_WAITS = (5, 20)


class AIError(Exception):
    pass


def available() -> bool:
    return setting("GEMINI_API_KEY") is not None


def ask(prompt: str, properties: dict) -> dict:
    """Send a prompt and return an object with exactly the requested properties."""
    model = setting("GEMINI_MODEL") or DEFAULT_MODEL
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
                f"{API}/{model}:generateContent",
                headers={"x-goog-api-key": setting("GEMINI_API_KEY") or ""},
                json=body,
                timeout=120,
            )
            if response.ok:
                break
            problem = f"HTTP {response.status_code}"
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
