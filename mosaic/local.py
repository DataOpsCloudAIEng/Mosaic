"""Run everything on this computer. Nothing is published and GitHub is never contacted.

python -m mosaic.local --demo              # made-up content that exercises every agent
python -m mosaic.local --folder ~/Mosaic   # your own folder, laid out like the one in Drive
python -m mosaic.local --drive             # your real Drive folder, read-only (needs .env)

Add --as-live to apply the waiting times of the real site, or --check to exit without serving.
The same agents run here as in Azure; only the source of the files differs.
"""

import argparse
import csv
import io
import json
import os
import shutil
import sys
import tempfile
import threading
import zipfile
from collections.abc import Iterator
from datetime import datetime, timedelta, timezone
from functools import partial
from http.server import SimpleHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from PIL import Image, ImageDraw, ImageFilter

from mosaic import daily, gemini, linkedin_profile, quotes, summary, verifier
from mosaic.config import setting
from mosaic.health import ROOT, Problem, Status
from mosaic.healer import describe
from mosaic.inspector import MEANING
from mosaic.updates import agent as updates
from mosaic.updates.drive import FOLDER, Drive

CONTENT, SITE = ROOT / "preview", ROOT / "dist"
PORT = 8000
SETTINGS = ("GEMINI_API_KEY", "GEMINI_MODEL", "GOOGLE_KEY_FILE", "DRIVE_FOLDER_ID")
# What the agents should make of the demo folders, without AI.
DEMO_RESULT = {
    "LinkedIn profile": "published",
    "Professional - Cloud talk": "published",
    "2026-11 Personal - Weekend in the hills": "published",
    "LinkedIn download": "download",
    "Team day": "problem",
    "Personal - Not for the site": "held",
    "Nothing in here": "empty",
}


class LocalDrive:
    """Stands in for Google Drive, using a folder on this computer."""

    def __init__(self, root: Path):
        self.root = root

    def children(self, folder_id: str) -> Iterator[dict]:
        for path in sorted((self.root / folder_id).iterdir()):
            if path.name.startswith(".") or path.is_symlink():
                continue
            changed = datetime.fromtimestamp(path.stat().st_mtime, timezone.utc).isoformat()
            yield {
                "id": path.relative_to(self.root).as_posix(),
                "name": path.name,
                "mimeType": FOLDER if path.is_dir() else "file",
                "createdTime": changed,
                "modifiedTime": changed,
            }

    def download(self, file: dict, target: Path) -> None:
        shutil.copyfile(self.root / file["id"], target)

    def read_text(self, file: dict) -> str:
        return (self.root / file["id"]).read_text(encoding="utf-8-sig", errors="replace")


class SiteHandler(SimpleHTTPRequestHandler):
    """Serves the site with the same headers and 404 page as Azure Static Web Apps."""

    headers_to_add = json.loads((ROOT / "static/staticwebapp.config.json").read_text())["globalHeaders"]

    def end_headers(self) -> None:
        for name, value in self.headers_to_add.items():
            self.send_header(name, value)
        self.send_header("Cache-Control", "no-store")
        super().end_headers()

    def send_error(self, code, message=None, explain=None) -> None:
        if code != 404:
            return super().send_error(code, message, explain)
        page = (Path(self.directory) / "404.html").read_bytes()
        self.send_response(404)
        self.send_header("Content-Type", "text/html; charset=utf-8")
        self.send_header("Content-Length", str(len(page)))
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(page)

    def log_message(self, *_) -> None:
        pass


def load_env(path: Path) -> None:
    """Read the known settings from .env, which Git ignores. Real environment variables win."""
    if not path.is_file():
        return
    for line in path.read_text(encoding="utf-8").splitlines():
        name, separator, value = line.partition("=")
        if separator and name.strip() in SETTINGS:
            os.environ.setdefault(name.strip(), value.strip().strip("\"'"))


def demo_photo(number: int) -> Image.Image:
    """A small made-up landscape, different for each number."""
    image = Image.new("RGB", (1600, 1200), (240 - number * 12, 190, 120 + number * 20))
    draw = ImageDraw.Draw(image)
    sun = 200 + number * 230
    draw.ellipse((sun, 200 + number * 40, sun + 220, 420 + number * 40), fill=(220, 105, 70))
    for layer, colour in enumerate(((91, 125, 107), (41, 74, 66))):
        top = 620 + layer * 220
        peaks = [(x, top + ((x // 200 * (number * 7 + 3 + layer)) % 5) * 45) for x in range(0, 1801, 200)]
        draw.polygon([(0, 1200), *peaks, (1800, 1200)], fill=colour)
    return image


def make_demo(root: Path) -> None:
    for name in list(DEMO_RESULT)[1:]:  # the first is the profile itself, not a folder
        (root / name).mkdir()
    (root / "Professional - Cloud talk/note.txt").write_text(
        "This is made-up demo text.\n\nI gave a talk about switching off cloud services nobody uses."
    )
    (root / "Team day/note.txt").write_text("Made-up note that doesn't say if this is professional or personal.")
    (root / "Personal - Not for the site/note.txt").write_text("Made-up private note. #nosite")
    trip = root / "2026-11 Personal - Weekend in the hills"
    (trip / "note.txt").write_text("This is made-up demo text. We walked all day and watched the sun go down.")
    (trip / "more photos").mkdir()  # photos in an inner folder are found too
    for number in range(4):
        exif = Image.Exif()
        exif[0x010F] = "Demo camera"
        exif.get_ifd(0x8769)[0x9003] = f"2026:11:{14 + number // 2} {9 + number}:00:00"
        demo_photo(number).save(trip / ("more photos" if number == 3 else "") / f"photo-{number}.jpg", exif=exif)
    demo_photo(0).resize((1200, 900)).save(trip / "copy-of-photo-0.jpg")
    demo_photo(5).filter(ImageFilter.GaussianBlur(40)).save(trip / "blurry.jpg")

    tables = {
        "Profile.csv": [["First Name", "Last Name", "Address", "Headline", "Summary"],
                        ["Sample", "Person", "1 Private Street", "Made-up cloud engineer", "Made-up summary for the demo."]],
        "Positions.csv": [["Company Name", "Title", "Description", "Location", "Started On", "Finished On"],
                          ["Example Cloud Co", "Lead Engineer", "Runs the made-up platform.", "Sample City", "Mar 2023", ""],
                          ["Example Data Ltd", "Data Engineer", "", "Sample City", "Jun 2019", "Feb 2023"]],
        "Skills.csv": [["Name"], ["Azure"], ["Python"]],
    }  # fmt: skip
    with zipfile.ZipFile(root / "LinkedIn download/demo.zip", "w") as archive:
        for name, rows in tables.items():
            text = io.StringIO()
            csv.writer(text).writerows(rows)
            archive.writestr(name, text.getvalue())
    old = (datetime.now() - timedelta(days=30)).timestamp()
    for path in root.rglob("*"):
        os.utime(path, (old, old))


def run_agents(
    drive: Drive | LocalDrive, root_id: str, wait: bool, daily_quote: bool = False
) -> tuple[list[Problem], list[Status]]:
    """The daily run, writing to preview/ and dist/ only."""
    if CONTENT.exists():
        shutil.rmtree(CONTENT)
    statuses: dict[str, Status] = {}
    now = datetime.now(timezone.utc)
    problems = daily.run_agent("profile", lambda: linkedin_profile.run_drive(drive, root_id, CONTENT, statuses))
    problems += daily.run_agent(
        "updates", lambda: updates.run_drive(drive, root_id, CONTENT, now, statuses, wait=wait)
    )
    problems += daily.run_agent("summary", lambda: summary.run(CONTENT, statuses))
    if daily_quote:
        problems += daily.run_agent("quotes", lambda: quotes.run(CONTENT, now, statuses))
    else:
        CONTENT.mkdir(parents=True, exist_ok=True)
        shutil.copyfile(ROOT / "samples/quote.json", CONTENT / "quote.json")  # a made-up stand-in
    found, _ = daily.check_new_site(CONTENT, SITE)
    return problems + found, list(statuses.values())


def show(problems: list[Problem], statuses: list[Status]) -> None:
    print(f"\nAI writing: {gemini.status()[1]}")
    print("\nInspector\n---------")
    for status in statuses:
        meaning, action = MEANING[status.state]
        print(f"{status.name}\n    {meaning}{f' ({status.message})' if status.message else ''}")
        if action != "Nothing":
            print(f"    To do: {action}")
    print("\nHealer\n------")
    print(f"On the real site it would open this issue:\n\n{describe(problems, {})}" if problems else "Nothing to report")


def start_server(port: int) -> ThreadingHTTPServer:
    server = ThreadingHTTPServer(("127.0.0.1", port), partial(SiteHandler, directory=str(SITE)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    return server


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--demo", action="store_true", help="use made-up content")
    source.add_argument("--folder", type=Path, help="a folder holding one folder per update")
    source.add_argument("--drive", action="store_true", help="read your real Google Drive folder")
    parser.add_argument("--as-live", action="store_true", help="apply the real waiting times")
    parser.add_argument("--check", action="store_true", help="check and exit, without serving the site")
    parser.add_argument("--port", type=int, default=PORT)
    args = parser.parse_args()

    if args.demo:
        os.environ.pop("GEMINI_API_KEY", None)  # so the result is the same every time
        with tempfile.TemporaryDirectory() as temp:
            make_demo(Path(temp))
            problems, statuses = run_agents(LocalDrive(Path(temp)), "", wait=True)
    else:
        load_env(ROOT / ".env")
        if args.folder:
            folder = args.folder.expanduser().resolve()
            if not folder.is_dir():
                sys.exit(f"No such folder: {folder}")
            if folder == ROOT or folder in ROOT.parents:
                sys.exit("Choose the folder that holds your updates, not the project folder")
            drive, root_id = LocalDrive(folder), ""
        else:
            key_file, root_id = setting("GOOGLE_KEY_FILE"), setting("DRIVE_FOLDER_ID")
            if not key_file or not root_id or not Path(key_file).expanduser().is_file():
                sys.exit("Set GOOGLE_KEY_FILE and DRIVE_FOLDER_ID in .env first; the README explains how")
            drive = Drive(Path(key_file).expanduser())
        print("AI text: on" if setting("GEMINI_API_KEY") else "AI text: off (no GEMINI_API_KEY in .env)")
        problems, statuses = run_agents(drive, root_id, wait=args.as_live, daily_quote=True)
    show(problems, statuses)

    try:
        server = start_server(0 if args.check else args.port)
    except OSError:
        sys.exit(f"Port {args.port} is in use; add --port 8001")
    url = f"http://127.0.0.1:{server.server_port}"
    faults = verifier.check_live_once(url, os.environ.get("BUILD_SOURCEVERSION", "local"))
    print("\nVerifier\n--------")
    print("\n".join(faults) if faults else "The site works, checked the same way as the live one")
    if args.check:
        server.shutdown()
        if args.demo:
            actual = {status.name: status.state for status in statuses}
            faults += [f"{n}: expected {s}, got {actual.get(n)}" for n, s in DEMO_RESULT.items() if actual.get(n) != s]
            faults += [] if len(problems) == 1 else [f"expected 1 problem, got {len(problems)}"]
        elif problems:
            faults.append(f"{len(problems)} problem(s) listed above")
        if faults:
            sys.exit("\nCHECK FAILED\n" + "\n".join(faults))
        print("\nCHECK PASSED")
        return
    print(f"\nOpen {url}  (press Ctrl+C to stop)", flush=True)
    try:
        threading.Event().wait()
    except KeyboardInterrupt:
        print("\nStopped")


if __name__ == "__main__":
    main()
