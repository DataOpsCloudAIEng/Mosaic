"""Quotes agent: picks one quote a day by B. R. Ambedkar or Osho from Wikiquote for the home page.

Only quotes that Wikiquote lists with a source are used. If Wikiquote can't be reached,
the last quote stays.
"""

import hashlib
import html
import json
import re
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import requests

from mosaic.health import BUG, TEMPORARY, Problem, Status

API = "https://en.wikiquote.org/w/api.php"
CLIENT = "MosaicSiteBot/1.0 (personal website; one daily quote)"
AUTHORS = {"ambedkar": ("B. R. Ambedkar", "B._R._Ambedkar"), "osho": ("Osho", "Rajneesh")}  # key: (name, page)
INDIA = timezone(timedelta(hours=5, minutes=30))
MIN_LENGTH, MAX_LENGTH = 40, 280
MAX_AGE = timedelta(days=3)  # how long an old quote may stay before you are told
SKIPPED_SECTIONS = ("quotes about", "misattributed", "disputed", "attributed", "see also", "external links")
# The home page is for reflection, so quotes about communities, politics and sex, and crude ones, are left out.
AVOID = re.compile(
    r"\b(muslim|hindu|islam|christian|pakistan|caste|brahm|negro|communis|jew|sex|celiba|untouchab|shudra|aryan"
    r"|slave|government|democra|politic|vote|r\.s\.s|akali|retard|fuck|shit|damn)",
    re.IGNORECASE,
)


def fetch_wikitext(page: str) -> str:
    params = {"action": "parse", "page": page, "prop": "wikitext", "redirects": 1, "format": "json", "formatversion": 2}
    response = requests.get(API, params=params, headers={"User-Agent": CLIENT}, timeout=30)
    response.raise_for_status()
    return response.json()["parse"]["wikitext"]


def clean(text: str) -> str:
    """Turn wiki markup into plain text."""
    text = re.sub(r"<!--.*?-->|<ref[^>]*/>|<ref[^>]*>.*?</ref>", "", text, flags=re.DOTALL)
    text = re.sub(r"<br\s*/?>", " ", text, flags=re.IGNORECASE)
    text = re.sub(r"<[^>]+>", "", text)
    while re.search(r"\{\{[^{}]*\}\}", text):
        text = re.sub(r"\{\{[^{}]*\}\}", "", text)
    text = re.sub(r"\[\[(?:File|Image):[^\]]*\]\]", "", text, flags=re.IGNORECASE)
    text = re.sub(r"\[\[(?:[^\]|]*\|)?([^\]]*)\]\]", r"\1", text)
    text = re.sub(r"\[https?://\S+\s+([^\]]+)\]", r"\1", text)
    text = re.sub(r"\[https?://[^\]]*\]", "", text)
    text = text.replace("'''''", "").replace("'''", "").replace("''", "")
    return " ".join(html.unescape(text).split()).strip("“”\"")


def usable(text: str) -> bool:
    return (
        MIN_LENGTH <= len(text) <= MAX_LENGTH
        and text[-1] in ".!?\"”'’…"
        and not AVOID.search(text)
        and not re.search(r"[\[\]{}<>|]", text)
    )


def extract_quotes(wikitext: str) -> list[str]:
    """The person's own quotes that have a source listed beneath them."""
    quotes, skipping, lines = [], False, wikitext.splitlines()
    for number, line in enumerate(lines):
        if heading := re.match(r"==([^=].*?)==\s*$", line):
            skipping = clean(heading.group(1)).lower().startswith(SKIPPED_SECTIONS)
            continue
        sourced = number + 1 < len(lines) and lines[number + 1].startswith("**")
        if skipping or not sourced or not re.match(r"\*[^*]", line):
            continue
        text = clean(line[1:])
        if len(text) > MAX_LENGTH:
            # Wikiquote's editors put the heart of a long quote in bold.
            text = next(filter(usable, map(clean, re.findall(r"'''(.+?)'''", line))), "")
        if text and usable(text):
            quotes.append(text)
    return list(dict.fromkeys(quotes))


def pick(found: dict[str, list[str]], day: date) -> dict | None:
    """The same quote all day, alternating between the authors."""
    keys = [key for key in AUTHORS if found.get(key)]
    if not keys:
        return None
    key = keys[day.toordinal() % len(keys)]
    index = int(hashlib.sha256(day.isoformat().encode()).hexdigest(), 16) % len(found[key])
    name, page = AUTHORS[key]
    return {
        "date": day.isoformat(),
        "key": key,
        "author": name,
        "text": found[key][index],
        "url": f"https://en.wikiquote.org/wiki/{page}",
    }


def load_quote(content: Path) -> tuple[dict | None, list[str]]:
    """Read the saved quote for the site. A damaged file must not take the site down."""
    path = content / "quote.json"
    if not path.exists():
        return None, []
    try:
        quote = json.loads(path.read_text(encoding="utf-8"))
        date.fromisoformat(quote["date"])
        if not (quote["text"] and quote["author"] and quote["key"].isalnum() and quote["url"].startswith("https://")):
            raise ValueError("incomplete")
        return quote, []
    except (KeyError, TypeError, ValueError, AttributeError):
        return None, ["quote.json is damaged"]


def run(content: Path, now: datetime, statuses: dict[str, Status] | None = None) -> list[Problem]:
    day = now.astimezone(INDIA).date()
    current = load_quote(content)[0]
    if current and current["date"] == day.isoformat():
        print("  today's quote is already saved")
        return []
    found, unreachable = {}, 0
    for key, (_, page) in AUTHORS.items():
        try:
            found[key] = extract_quotes(fetch_wikitext(page))
        except (requests.RequestException, KeyError, TypeError, ValueError) as error:
            unreachable += 1
            print(f"  could not read the {key} page ({type(error).__name__})")
    quote = pick(found, day)
    if quote:
        content.mkdir(parents=True, exist_ok=True)
        text = json.dumps(quote, indent=2, ensure_ascii=False) + "\n"
        (content / "quote.json").write_text(text, encoding="utf-8")
        if statuses is not None:
            statuses["quote"] = Status("quotes", "Daily quote", "published", quote["author"])
        print(f"  today's quote is by {quote['author']}")
        return []
    if unreachable < len(AUTHORS):
        return [Problem("quotes", BUG, "no quotes could be read; Wikiquote's page format may have changed")]
    if current and day - date.fromisoformat(current["date"]) <= MAX_AGE:
        print("  Wikiquote could not be reached; the last quote stays")
        return []
    return [Problem("quotes", TEMPORARY, "Wikiquote could not be reached for several days")]
