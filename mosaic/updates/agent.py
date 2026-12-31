"""Publish update folders from Google Drive as part of the daily run, or preview one from this computer.

python -m mosaic.updates.agent --folder "My update"   # local preview, never published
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

from mosaic import gemini
from mosaic.config import setting
from mosaic.health import OWNER, ROOT, Problem, Status, from_exception
from mosaic.updates.drive import DOCUMENT, FOLDER, PROFILE_FILES, Drive, created, files_in, is_profile_pdf
from mosaic.updates.photos import EXTENSIONS, choose, read_photo, save_for_web
from mosaic.updates.story import SECTIONS, choose_section, section_in, write_story

QUIET_PERIOD = timedelta(days=7)  # personal updates: don't reveal that you are away from home
UPLOAD_SETTLE = timedelta(minutes=10)  # the folder may still be uploading
AI_PATIENCE = timedelta(days=3)  # after this, ask you to choose the section
MAX_PHOTOS = 200
MAX_NOTE = 20_000  # characters
TEXT_FILES = {".txt", ".md"}
OPT_OUT = "#nosite"


class FolderError(Exception):
    """Something you can fix in the folder."""


class NotYet(Exception):
    """Nothing is wrong; there is nothing to publish now."""

    def __init__(self, message: str, state: str = "waiting"):
        super().__init__(message)
        self.state = state  # one of the states the Inspector explains


@dataclass(frozen=True)
class Update:
    id: str
    title: str
    section: str | None  # None: you didn't say, so the AI decides
    date: datetime | None
    exact_day: bool


def folder_key(drive_id: str) -> str:
    """Identifies a folder even after you rename it."""
    return hashlib.sha256(drive_id.encode()).hexdigest()[:8]


def parse_folder_name(name: str, key: str) -> Update:
    """Read an optional date and an optional "professional" or "personal" from the name."""
    section, date, day = section_in(name), None, None
    match = re.match(r"\s*(\d{4})-(\d\d)(?:-(\d\d))?(?!\d)", name)
    if match:
        year, month, day = match.groups()
        try:
            date = datetime(int(year), int(month), int(day or 1), tzinfo=timezone.utc)
        except ValueError:
            raise FolderError("the date in the folder name doesn't exist") from None
        name = name[match.end() :]
    if section:
        name = re.sub(rf"\b{section}\b", " ", name, flags=re.IGNORECASE)
    title = re.sub(r"\s+", " ", name.replace("_", " ")).strip(" -:,()[]")
    if not title:
        raise FolderError("give the folder a name that says what it is about")
    latin = unicodedata.normalize("NFKD", title).encode("ascii", "ignore").decode().lower()
    slug = re.sub(r"[^a-z0-9]+", "-", latin)[:50].strip("-")
    return Update(f"{slug}-{key}".lstrip("-"), title, section, date, bool(day))


def decide_section(update: Update, note: str, current: str | None) -> str:
    """Your own choice first, then what was decided before, then the AI."""
    tags = " ".join(re.findall(r"#\w+", note))
    if chosen := section_in(tags) or update.section or current:
        return chosen
    if gemini.available():
        try:
            if chosen := choose_section(update.title, note):
                return chosen
        except gemini.AIError as error:
            raise NotYet(f"the AI could not sort it today ({error})", "ai") from error
    raise FolderError('unclear if this is professional or personal; add one of those words to the folder name')


def read_photos(files: list[tuple[Path, datetime]]) -> list:
    photos = []
    for number, (path, added) in enumerate(files, 1):
        try:
            photo = read_photo(path, added)
        except Exception as error:  # image decoders raise many types; one bad file must not stop an update
            print(f"  photo {number} of {len(files)} is unreadable ({type(error).__name__}); skipped", file=sys.stderr)
            continue
        if photo:
            photos.append(photo)
    return photos


def publish(
    update: Update,
    files: list[tuple[Path, datetime]],
    note: str,
    added: datetime,
    content: Path,
    now: datetime,
    version: str = "",
    current: dict | None = None,
    wait: bool = True,
) -> None:
    """Choose photos, write the text and save both to the content folder."""
    if update.date and update.date > now + timedelta(days=1):
        raise FolderError("the date in the folder name is in the future")
    photos = read_photos(files)
    if not photos and not note:
        raise FolderError("nothing to publish; add a note, or photos at least 800 pixels on the long side")
    try:
        section = decide_section(update, note, (current or {}).get("section"))
    except NotYet as reason:
        if now < added + AI_PATIENCE:
            raise
        raise FolderError("the AI keeps failing to sort it; add professional or personal to the folder name") from reason
    last = max((photo.taken for photo in photos), default=added)
    if wait and section == "personal" and now < last + QUIET_PERIOD:
        raise NotYet(f"personal, so waiting until {(last + QUIET_PERIOD).date()}")

    note = re.sub(rf"#({'|'.join(SECTIONS)})\b", "", note, flags=re.IGNORECASE).strip()
    dated = [photo.taken for photo in photos if photo.has_exif_date]
    if update.exact_day:
        published_at = update.date
    else:
        published_at = max(dated) if dated else update.date or added
    chosen = choose(photos)
    story = write_story(section, update.title, published_at.strftime("%B %Y"), note)

    post_id = (current or {}).get("id") or update.id  # a renamed folder keeps its web address
    (content / "media").mkdir(parents=True, exist_ok=True)
    (content / "posts").mkdir(parents=True, exist_ok=True)
    for old in (content / "media").glob(f"{post_id}-*.jpg"):
        old.unlink()
    images = []
    for number, photo in enumerate(chosen, 1):
        name = f"{post_id}-{number:02}.jpg"
        save_for_web(photo.path, content / "media" / name)
        images.append({"file": name, "alt": f"Photo {number} of {len(chosen)}: {story.title}"})
    post = {
        "id": post_id,
        "section": section,
        "published_at": published_at.isoformat(),
        "title": story.title,
        "summary": story.summary,
        "text": story.text,
        "images": images,
        "version": version,
        "ai": story.ai,
    }
    # Written last: this file marks the folder as done, so a failed run is simply repeated.
    (content / "posts" / f"{post_id}.json").write_text(
        json.dumps(post, indent=2, ensure_ascii=False) + "\n", encoding="utf-8"
    )
    print(f"  {section} update ready: {len(chosen)} of {len(files)} photos chosen")


def is_text(file: dict) -> bool:
    return file["mimeType"] == DOCUMENT or Path(file["name"]).suffix.lower() in TEXT_FILES


def is_profile_file(name: str) -> bool:
    return name.lower().endswith(".zip") or name.lower() in PROFILE_FILES or is_profile_pdf(name)


def published_post(content: Path, key: str) -> dict | None:
    for path in (content / "posts").glob("*.json"):
        if path.stem == key or path.stem.endswith(f"-{key}"):
            return json.loads(path.read_text(encoding="utf-8"))
    return None


def unpublish(post: dict, content: Path) -> None:
    for image in (content / "media").glob(f"{post['id']}-*.jpg"):
        image.unlink()
    (content / "posts" / f"{post['id']}.json").unlink()


def publish_from_drive(drive: Drive, folder: dict, content: Path, now: datetime, wait: bool = True) -> None:
    children = sorted(files_in(drive, folder["id"]), key=lambda file: file["name"])
    photos = [file for file in children if Path(file["name"]).suffix.lower() in EXTENSIONS]
    texts = [file for file in children if is_text(file)]
    ignored = len(children) - len(photos) - len(texts) - sum(is_profile_file(file["name"]) for file in children)
    if not photos and not texts:
        if children and not ignored:
            raise NotYet("only holds a LinkedIn download, which the Profile agent handles", "download")
        if not children:
            raise NotYet("the folder is empty", "empty")
        raise FolderError("nothing usable; add photos (JPG, PNG, HEIC) or a note (Google Doc or .txt)")
    if len(photos) > MAX_PHOTOS:
        raise FolderError(f"{len(photos)} photos is too many; keep it to {MAX_PHOTOS}")
    if ignored:
        print(f"  {ignored} file(s) of other types ignored")

    key = folder_key(folder["id"])
    current = published_post(content, key)
    details = "\n".join([folder["name"], *sorted(f"{file['id']} {file['modifiedTime']}" for file in photos + texts)])
    version = hashlib.sha256(details.encode()).hexdigest()[:16]
    # An update the AI has not written yet is tried again, so it never stays a plain caption.
    if current and current.get("version") == version and (current.get("ai") or not gemini.available()):
        raise NotYet("already published", "published")
    added = max(map(created, photos + texts))
    if wait and now < added + UPLOAD_SETTLE:
        raise NotYet("files were added in the last 10 minutes", "settling")
    note = "\n\n".join(drive.read_text(file).strip() for file in texts).replace("\r\n", "\n").strip()
    if OPT_OUT in note.lower():
        if current:
            unpublish(current, content)
        raise NotYet(f"kept off the site by {OPT_OUT}", "held")
    if len(note) > MAX_NOTE:
        raise FolderError(f"the notes are too long; keep them under {MAX_NOTE:,} characters")
    update = parse_folder_name(folder["name"], key)
    with tempfile.TemporaryDirectory() as temp:
        files = []
        for number, file in enumerate(photos):
            # Never use a name from Drive as a path.
            path = Path(temp) / f"{number:04}{Path(file['name']).suffix.lower()}"
            drive.download(file, path)
            files.append((path, created(file)))
        publish(update, files, note, added, content, now, version, current, wait)


def run_drive(
    drive: Drive,
    root_id: str,
    content: Path,
    now: datetime,
    statuses: dict[str, Status] | None = None,
    wait: bool = True,
) -> list[Problem]:
    """Handle every folder. One bad folder never blocks the others."""
    problems, statuses = [], {} if statuses is None else statuses
    children = list(drive.children(root_id))
    folders = [file for file in children if file["mimeType"] == FOLDER]
    if len(folders) < len(children):
        message = "files are directly in the shared folder; put them in a folder of their own"
        problems.append(Problem("updates", OWNER, message))
        statuses["loose files"] = Status("updates", "Files outside any folder", "problem", message)
    folders.sort(key=created)
    print(f"  {len(folders)} folder(s) found")
    for number, folder in enumerate(folders, 1):
        # Logs and reports may be public, so refer to unpublished folders by number only.
        subject = f"folder {number} of {len(folders)} (oldest first)"

        def note(state: str, message: str, folder: dict = folder) -> None:
            statuses[folder["id"]] = Status("updates", folder["name"], state, message)

        try:
            publish_from_drive(drive, folder, content, now, wait)
            note("published", "new or changed in this run")
        except NotYet as reason:
            note(reason.state, str(reason))
            print(f"  {subject} skipped: {reason}")
        except FolderError as error:
            note("problem", str(error))
            problems.append(Problem("updates", OWNER, f"{subject}: {error}"))
        except Exception as error:
            problems.append(from_exception("updates", error, subject))
            note("problem", problems[-1].message)
    return problems


def run(content: Path, now: datetime, statuses: dict[str, Status]) -> list[Problem]:
    key_file, root_id = setting("GOOGLE_KEY_FILE"), setting("DRIVE_FOLDER_ID")
    if not root_id:
        print("  not connected yet; skipped")
        return []
    if not key_file or not Path(key_file).is_file():
        return [Problem("updates", OWNER, "the Google key file is missing from Azure DevOps")]
    return run_drive(Drive(Path(key_file)), root_id, content, now, statuses)


def preview(folder: Path, now: datetime) -> None:
    folder = folder.resolve()
    files, notes = [], []
    for path in sorted(folder.iterdir()):
        if path.suffix.lower() in EXTENSIONS:
            files.append((path, datetime.fromtimestamp(path.stat().st_mtime, timezone.utc)))
        elif path.suffix.lower() in TEXT_FILES:
            notes.append(path.read_text(encoding="utf-8-sig", errors="replace").strip())
    target = ROOT / "preview"
    if target.exists():
        shutil.rmtree(target)
    update = parse_folder_name(folder.name, folder_key(str(folder)))
    publish(update, files, "\n\n".join(notes), now, target, now, wait=False)
    print("See it with: python -m mosaic.build --preview")


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.add_argument("--folder", type=Path, required=True, help="an update folder on this computer")
    folder = parser.parse_args().folder
    if not folder.is_dir():
        sys.exit(f"No such folder: {folder}")
    try:
        preview(folder, datetime.now(timezone.utc))
    except (FolderError, NotYet) as error:
        sys.exit(str(error))


if __name__ == "__main__":
    main()
