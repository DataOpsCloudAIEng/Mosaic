"""Publish trips from Google Drive as part of the daily run, or preview one from this computer.

python -m mosaic.travel.agent --folder "2026-12 Goa"   # local preview, never published
"""

import argparse
import hashlib
import json
import re
import shutil
import sys
import tempfile
import unicodedata
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path

from mosaic.config import setting
from mosaic.health import OWNER, ROOT, Problem, from_exception
from mosaic.travel.drive import FOLDER, PROFILE_FOLDER, Drive, created
from mosaic.travel.photos import EXTENSIONS, choose, read_photo, save_for_web
from mosaic.travel.story import write_story

QUIET_PERIOD = timedelta(days=7)  # don't reveal that you are away from home
UPLOAD_SETTLE = timedelta(hours=1)  # the folder may still be uploading
MAX_PHOTOS = 200
OPT_OUT = "#nosite"


class TripError(Exception):
    """Something you can fix in the trip folder."""


class NotYet(Exception):
    """Nothing is wrong; try again on a later run."""


@dataclass(frozen=True)
class Trip:
    id: str
    place: str
    month: datetime


def parse_folder_name(name: str) -> Trip:
    match = re.fullmatch(r"\s*(\d{4})-(0[1-9]|1[0-2])[\s_-]+(\S.*?)\s*", name)
    if not match:
        raise TripError('name the folder like "2026-12 Goa"')
    year, month, place = match.groups()
    latin = unicodedata.normalize("NFKD", place).encode("ascii", "ignore").decode().lower()
    slug = re.sub(r"[^a-z0-9]+", "-", latin).strip("-") or hashlib.sha256(place.encode()).hexdigest()[:8]
    return Trip(f"trip-{year}-{month}-{slug}", place, datetime(int(year), int(month), 1, tzinfo=timezone.utc))


def is_note(name: str) -> bool:
    return name.lower() in ("note", "note.txt", "notes", "notes.txt")


def publish(
    trip: Trip, files: list[tuple[Path, datetime]], note: str, content: Path, now: datetime, wait: bool = True
) -> None:
    """Choose photos, write the story and save both to the content folder."""
    note = note.strip()
    if OPT_OUT in note.lower():
        raise NotYet(f"the note contains {OPT_OUT}")
    photos = []
    for number, (path, added) in enumerate(files, 1):
        try:
            photo = read_photo(path, added)
        except Exception as error:  # image decoders raise many types; one bad file must not stop a trip
            print(f"  photo {number} of {len(files)} is unreadable ({type(error).__name__}); skipped", file=sys.stderr)
            continue
        if photo:
            photos.append(photo)
    if not photos:
        raise TripError("no usable photos (they need to be at least 800 pixels on the long side)")
    last = max(photo.taken for photo in photos)
    if wait and now < last + QUIET_PERIOD:
        raise NotYet(f"waiting until {(last + QUIET_PERIOD).date()}, 7 days after the last photo")

    chosen = choose(photos)
    dated = [photo.taken for photo in photos if photo.has_exif_date]
    published_at = max(dated) if dated else trip.month
    days = (max(dated).date() - min(dated).date()).days + 1 if dated else None
    month = trip.month.strftime("%B %Y")
    story = write_story(trip.place, month, days, note)

    (content / "media").mkdir(parents=True, exist_ok=True)
    (content / "posts").mkdir(parents=True, exist_ok=True)
    images = []
    for number, photo in enumerate(chosen, 1):
        name = f"{trip.id}-{number:02}.jpg"
        save_for_web(photo.path, content / "media" / name)
        images.append({"file": name, "alt": f"Photo {number} of {len(chosen)} from {trip.place}, {month}"})
    post = {
        "id": trip.id,
        "source": "travel",
        "published_at": published_at.isoformat(),
        "title": story.title,
        "summary": story.summary,
        "text": story.text,
        "images": images,
    }
    # Written last: this file marks the trip as done, so a failed run is simply repeated.
    (content / "posts" / f"{trip.id}.json").write_text(
        json.dumps(post, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print(f"  story ready: {len(chosen)} of {len(files)} photos chosen")


def publish_from_drive(drive: Drive, folder: dict, content: Path, now: datetime) -> None:
    trip = parse_folder_name(folder["name"])
    if (content / "posts" / f"{trip.id}.json").exists():
        raise NotYet("already published")
    children = list(drive.children(folder["id"]))
    photos = [file for file in children if Path(file["name"]).suffix.lower() in EXTENSIONS]
    if not photos:
        raise TripError("no photos in the folder")
    if len(photos) > MAX_PHOTOS:
        raise TripError(f"{len(photos)} photos is too many; keep it to {MAX_PHOTOS}")
    if now < max(map(created, children)) + UPLOAD_SETTLE:
        raise NotYet("files were added in the last hour")
    note = "\n\n".join(drive.read_text(file) for file in children if is_note(file["name"]))
    if OPT_OUT in note.lower():
        raise NotYet(f"the note contains {OPT_OUT}")
    with tempfile.TemporaryDirectory() as temp:
        files = []
        for number, file in enumerate(photos):
            # Never use a name from Drive as a path.
            path = Path(temp) / f"{number:04}{Path(file['name']).suffix.lower()}"
            drive.download(file, path)
            files.append((path, created(file)))
        publish(trip, files, note, content, now)


def run_drive(drive: Drive, root_id: str, content: Path, now: datetime) -> list[Problem]:
    """Handle every trip folder. One bad trip never blocks the others."""
    problems = []
    folders = [
        file
        for file in drive.children(root_id)
        if file["mimeType"] == FOLDER and file["name"].strip().lower() != PROFILE_FOLDER
    ]
    print(f"  {len(folders)} trip folder(s) found")
    for number, folder in enumerate(folders, 1):
        # Logs and reports may be public, so refer to unpublished trips by number only.
        subject = f"trip folder {number} of {len(folders)}"
        try:
            publish_from_drive(drive, folder, content, now)
        except NotYet as reason:
            print(f"  {subject} skipped: {reason}")
        except TripError as error:
            problems.append(Problem("travel", OWNER, f"{subject}: {error}"))
        except Exception as error:
            problems.append(from_exception("travel", error, subject))
    return problems


def run(content: Path, now: datetime) -> list[Problem]:
    key_file, root_id = setting("GOOGLE_KEY_FILE"), setting("DRIVE_FOLDER_ID")
    if not root_id:
        print("  not connected yet; skipped")
        return []
    if not key_file or not Path(key_file).is_file():
        return [Problem("travel", OWNER, "the Google key file is missing from Azure DevOps")]
    return run_drive(Drive(Path(key_file)), root_id, content, now)


def preview(folder: Path, now: datetime) -> None:
    trip = parse_folder_name(folder.resolve().name)
    files, note = [], ""
    for path in sorted(folder.iterdir()):
        if path.suffix.lower() in EXTENSIONS:
            files.append((path, datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)))
        elif is_note(path.name):
            note = path.read_text(encoding="utf-8-sig", errors="replace")
    target = ROOT / "preview"
    if target.exists():
        shutil.rmtree(target)
    publish(trip, files, note, target, now, wait=False)
    print("See it with: python -m mosaic.build --preview")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--folder", type=Path, required=True, help="a trip folder on this computer")
    folder = parser.parse_args().folder
    if not folder.is_dir():
        sys.exit(f"No such folder: {folder}")
    try:
        preview(folder, datetime.now(timezone.utc))
    except (TripError, NotYet) as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
