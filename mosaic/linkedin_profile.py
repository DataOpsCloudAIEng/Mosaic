"""Profile agent: keeps the Professional page in step with your LinkedIn profile.

LinkedIn has no profile API for most countries, but lets every member download
their own data. Put that file in any folder you share and this agent does the rest.

python -m mosaic.linkedin_profile --file export.zip   # local preview, never published

A LinkedIn download can also hold messages, contacts, your address and birth date.
Only the files and columns named here are ever read, and nothing is sent to an AI service.
"""

import argparse
import csv
import io
import json
import re
import shutil
import sys
import tempfile
import zipfile
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlparse

from mosaic.config import setting
from mosaic.health import OWNER, ROOT, Problem, Status
from mosaic.updates.drive import FOLDER, Drive, created, files_in

# file: (section, {column: our name}, columns that must exist)
FILES = {
    "profile.csv": (
        "about",
        {"first name": "first_name", "last name": "last_name", "headline": "headline", "summary": "summary"},
        {"first name", "last name", "headline"},
    ),
    "positions.csv": (
        "experience",
        {"company name": "company", "title": "title", "description": "description", "location": "location",
         "started on": "start", "finished on": "end"},
        {"company name", "title", "started on"},
    ),
    "education.csv": (
        "education",
        {"school name": "school", "degree name": "degree", "start date": "start", "end date": "end"},
        {"school name"},
    ),
    "certifications.csv": (
        "certifications",
        {"name": "name", "authority": "authority", "url": "url", "started on": "start"},
        {"name"},
    ),
    "skills.csv": ("skills", {"name": "name"}, {"name"}),
}  # fmt: skip
MAX_FILE_BYTES = 5 * 1024 * 1024
MONTHS = ("jan", "feb", "mar", "apr", "may", "jun", "jul", "aug", "sep", "oct", "nov", "dec")


class ExportError(Exception):
    """The download is missing something. You may need to request it again."""


def read_csv(name: str, data: bytes) -> list[dict[str, str]]:
    _, columns, required = FILES[name]
    reader = csv.DictReader(io.StringIO(data.decode("utf-8-sig", errors="replace")))
    headers = {(header or "").strip().lower(): header for header in reader.fieldnames or ()}
    if missing := sorted(required - headers.keys()):
        raise ExportError(f"{name} has no column called {', '.join(missing)}; LinkedIn may have changed its format")
    rows = []
    for row in reader:
        kept = {ours: (row.get(headers.get(theirs)) or "").strip() for theirs, ours in columns.items()}
        if any(kept.values()):
            rows.append(kept)
    return rows


def date_order(text: str) -> tuple[int, int]:
    """Turn "Mar 2021" or "2021" into something sortable."""
    year = re.search(r"\b(?:19|20)\d\d\b", text)
    month = next((number for number, name in enumerate(MONTHS, 1) if name in text.lower()), 0)
    return (int(year.group()) if year else 0, month)


def parse_export(files: dict[str, bytes], updated: datetime) -> dict:
    """Build the profile from the CSV files, keyed by lowercase file name."""
    if "profile.csv" not in files or "positions.csv" not in files:
        raise ExportError("the download needs both Profile and Positions; request them from LinkedIn")
    data = {section: [] for section, _, _ in FILES.values()}
    for name in FILES.keys() & files.keys():
        data[FILES[name][0]] = read_csv(name, files[name])
    if not data["about"]:
        raise ExportError("profile.csv is empty")
    about = data.pop("about")[0]
    data["experience"].sort(key=lambda job: (not job["end"], date_order(job["start"])), reverse=True)
    data["education"].sort(key=lambda school: date_order(school["end"] or school["start"]), reverse=True)
    data["certifications"].sort(key=lambda item: date_order(item["start"]), reverse=True)
    for item in data["certifications"]:
        url = urlparse(item["url"])
        if url.scheme != "https" or not url.netloc:
            item["url"] = ""
    return {
        "updated": updated.date().isoformat(),
        "name": f"{about['first_name']} {about['last_name']}".strip(),
        "headline": about["headline"],
        "summary": about["summary"],
        **data,
        "skills": list(dict.fromkeys(skill["name"] for skill in data["skills"])),
    }


def read_archive(path: Path) -> dict[str, bytes]:
    try:
        with zipfile.ZipFile(path) as archive:
            files = {}
            for entry in archive.infolist():
                name = Path(entry.filename).name.lower()
                if name in FILES:
                    if entry.file_size > MAX_FILE_BYTES:
                        raise ExportError(f"{name} is unexpectedly large")
                    files[name] = archive.read(entry)
            return files
    except (zipfile.BadZipFile, RuntimeError, NotImplementedError) as error:
        raise ExportError("the zip file could not be opened; download it again") from error


def save(profile: dict, content: Path) -> None:
    content.mkdir(parents=True, exist_ok=True)
    text = json.dumps(profile, indent=2, ensure_ascii=False) + "\n"
    (content / "profile.json").write_text(text, encoding="utf-8")


def load_profile(content: Path) -> tuple[dict | None, list[str]]:
    """Read the saved profile for the site. A damaged file must not take the site down."""
    path = content / "profile.json"
    if not path.exists():
        return None, []
    try:
        profile = json.loads(path.read_text(encoding="utf-8"))
        datetime.fromisoformat(profile["updated"])
        if not profile["name"] or not all(isinstance(profile[s], list) for s, _, _ in FILES.values() if s != "about"):
            raise ValueError("incomplete")
        return profile, []
    except (KeyError, TypeError, ValueError):
        return None, ["profile.json is damaged"]


def newest_export(drive: Drive, root_id: str) -> tuple[dict[str, bytes], datetime] | None:
    """Fetch the latest download from any folder: a zip file, or the CSV files themselves."""
    downloads = []
    for folder in drive.children(root_id):
        if folder["mimeType"] != FOLDER:
            continue
        loose = {}
        for file in sorted(files_in(drive, folder["id"]), key=created):
            name = file["name"].lower()
            if name.endswith(".zip"):
                downloads.append((created(file), file, None))
            elif name in FILES:
                loose[name] = file
        if loose:
            downloads.append((max(map(created, loose.values())), None, loose))
    if not downloads:
        return None
    added, archive, loose = max(downloads, key=lambda download: download[0])
    if archive is None:
        return {name: drive.read_text(file).encode() for name, file in loose.items()}, added
    with tempfile.TemporaryDirectory() as temp:
        path = Path(temp) / "export.zip"
        drive.download(archive, path)
        return read_archive(path), added


def run(content: Path, statuses: dict[str, Status]) -> list[Problem]:
    key_file, root_id = setting("GOOGLE_KEY_FILE"), setting("DRIVE_FOLDER_ID")
    if not root_id:
        print("  not connected yet; skipped")
        return []
    if not key_file or not Path(key_file).is_file():
        return [Problem("profile", OWNER, "the Google key file is missing from Azure DevOps")]
    return run_drive(Drive(Path(key_file)), root_id, content, statuses)


def run_drive(
    drive: Drive, root_id: str, content: Path, statuses: dict[str, Status] | None = None
) -> list[Problem]:
    statuses = {} if statuses is None else statuses

    def note(state: str, message: str) -> None:
        statuses["profile"] = Status("profile", "LinkedIn profile", state, message)

    try:
        found = newest_export(drive, root_id)
        if not found:
            note("missing", "no LinkedIn download in Drive")
            print("  no LinkedIn download in Drive; the current profile stays")
            return []
        save(parse_export(*found), content)
    except ExportError as error:
        note("problem", str(error))
        return [Problem("profile", OWNER, str(error))]
    note("published", f"from the download added on {found[1]:%d %b %Y}")
    print("  profile is up to date with the latest download")
    return []


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--file", type=Path, required=True, help="the zip file downloaded from LinkedIn")
    path = parser.parse_args().file
    if not path.is_file():
        sys.exit(f"No such file: {path}")
    try:
        profile = parse_export(read_archive(path), datetime.now(timezone.utc))
    except ExportError as error:
        sys.exit(str(error))
    target = ROOT / "preview"
    if target.exists():
        shutil.rmtree(target)
    save(profile, target)
    counts = ", ".join(f"{len(profile[s])} {s}" for s in ("experience", "education", "certifications", "skills"))
    print(f"Profile read: {counts}\nSee it with: python -m mosaic.build --preview")


if __name__ == "__main__":
    main()
