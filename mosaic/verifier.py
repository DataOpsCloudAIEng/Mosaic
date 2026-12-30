"""Verifier agent: checks the built site before publishing and the live site afterwards.

python -m mosaic.verifier                               # check dist/
python -m mosaic.verifier --url https://... --version X # check the live site
"""

import argparse
import sys
import time
from html.parser import HTMLParser
from pathlib import Path
from urllib.parse import unquote, urljoin, urlparse

import requests

from mosaic.build import PAGES
from mosaic.health import ROOT

MAX_BYTES = 230 * 1024 * 1024  # Azure's free limit is 250 MB
MAX_FILES = 14_000  # and 15,000 files
LIVE_WAITS = (10, 20, 30, 60)  # a new version can take a moment to appear
IMAGES_TO_SAMPLE = 5


class Page(HTMLParser):
    def __init__(self, text: str):
        super().__init__()
        self.links: list[str] = []
        self.images: list[str] = []
        self.problems: list[str] = []
        self.has_main = False
        self.feed(text)

    def handle_starttag(self, tag, attrs):
        attributes = dict(attrs)
        if tag == "main":
            self.has_main = True
        if tag == "img":
            self.images.append(attributes.get("src") or "")
            if not attributes.get("alt"):
                self.problems.append("an image has no description")
        if tag in ("a", "link"):
            self.links.append(attributes.get("href") or "")


def check_build(dist: Path) -> list[str]:
    problems = [f"{name} is missing" for name in (*PAGES, "404.html") if not (dist / name).is_file()]
    for path in sorted(dist.rglob("*.html")):
        name = path.relative_to(dist).as_posix()
        page = Page(path.read_text(encoding="utf-8"))
        found = list(page.problems)
        if not page.has_main:
            found.append("the page has no content")
        for link in page.links + page.images:
            target = urlparse(link)
            if target.scheme or target.netloc:
                continue
            file = dist / unquote(target.path).lstrip("/")
            if not link or not (file.is_file() or (file / "index.html").is_file()):
                found.append(f"broken link to {link or 'nothing'}")
        problems += [f"{name}: {problem}" for problem in dict.fromkeys(found)]
    files = [path for path in dist.rglob("*") if path.is_file()]
    size = sum(path.stat().st_size for path in files)
    if size > MAX_BYTES or len(files) > MAX_FILES:
        problems.append(f"the site is too big for the free plan ({size >> 20} MB, {len(files)} files)")
    return problems


def check_live_once(url: str, version: str | None) -> list[str]:
    problems, images = [], []

    def get(path: str) -> requests.Response | None:
        try:
            response = requests.get(urljoin(url, path), timeout=30, headers={"Cache-Control": "no-cache"})
        except requests.RequestException as error:
            problems.append(f"{path}: {type(error).__name__}")
            return None
        if response.status_code != 200:
            problems.append(f"{path}: HTTP {response.status_code}")
            return None
        return response

    for name in PAGES:
        if response := get("/" if name == "index.html" else f"/{name}"):
            response.encoding = "utf-8"
            page = Page(response.text)
            images += page.images
            if not page.has_main:
                problems.append(f"{name}: the page has no content")
            if "Content-Security-Policy" not in response.headers:
                problems.append(f"{name}: security headers are missing")
    get("/style.css")
    for image in list(dict.fromkeys(images))[:IMAGES_TO_SAMPLE]:
        response = get(image)
        if response is not None and not response.headers.get("Content-Type", "").startswith("image/"):
            problems.append(f"{image}: not an image")
    if version and (response := get("/version.txt")) and response.text.strip() != version:
        problems.append("the live site is not the latest version, so its last deployment probably failed")
    return problems


def check_live(url: str, version: str | None = None) -> list[str]:
    for wait in (*LIVE_WAITS, None):
        problems = check_live_once(url, version)
        if not problems or wait is None:
            return problems
        time.sleep(wait)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--url")
    parser.add_argument("--version")
    args = parser.parse_args()
    found = check_live(args.url, args.version) if args.url else check_build(ROOT / "dist")
    for line in found:
        print(line, file=sys.stderr)
    if found:
        sys.exit(f"{len(found)} problem(s) found")
    print("Site verified")
