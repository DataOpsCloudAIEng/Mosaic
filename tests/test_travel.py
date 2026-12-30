import json
import random
from datetime import datetime, timedelta, timezone

import pytest
from PIL import Image, ImageDraw, ImageFilter

from mosaic import gemini
from mosaic.build import build
from mosaic.travel import agent, story
from mosaic.travel.drive import FOLDER
from mosaic.travel.photos import choose, read_photo, save_for_web

NOW = datetime(2026, 12, 30, tzinfo=timezone.utc)
OLD = datetime(2026, 12, 10, 9, tzinfo=timezone.utc)
GOA = agent.Trip("trip-2026-12-goa", "Goa", datetime(2026, 12, 1, tzinfo=timezone.utc))


@pytest.fixture(autouse=True)
def no_real_ai(monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr(gemini, "RETRY_WAITS", (0, 0))


def scene(seed, size=(1200, 900)):
    rng = random.Random(seed)
    image = Image.new("RGB", size, "grey")
    draw = ImageDraw.Draw(image)
    for _ in range(60):
        x, y = rng.randrange(size[0]), rng.randrange(size[1])
        colour = tuple(rng.randrange(20, 235) for _ in range(3))
        draw.rectangle((x, y, x + rng.randrange(40, 300), y + rng.randrange(40, 300)), fill=colour)
    return image


def save(image, path, taken=OLD, gps=False):
    exif = Image.Exif()
    exif[0x010F] = "Test camera"  # Pillow skips metadata that has only nested sections
    if taken:
        exif.get_ifd(0x8769)[0x9003] = taken.strftime("%Y:%m:%d %H:%M:%S")
    if gps:
        exif.get_ifd(0x8825).update({1: "N", 2: (15.0, 30.0, 0.0), 3: "E", 4: (73.0, 50.0, 0.0)})
    image.save(path, exif=exif)
    return path


def test_blurry_and_duplicate_photos_are_dropped(tmp_path):
    first = scene(1)
    paths = [
        save(first, tmp_path / "a.jpg"),
        save(first.resize((1000, 750)), tmp_path / "a-copy.jpg"),
        save(scene(2), tmp_path / "b.jpg"),
        save(scene(3), tmp_path / "c.jpg"),
        save(scene(4).filter(ImageFilter.GaussianBlur(25)), tmp_path / "blurry.jpg"),
    ]
    names = {photo.path.name for photo in choose([read_photo(path, NOW) for path in paths])}
    assert "blurry.jpg" not in names
    assert {"b.jpg", "c.jpg"} <= names
    assert len(names & {"a.jpg", "a-copy.jpg"}) == 1


def test_choice_is_limited_and_covers_the_whole_trip(tmp_path):
    photos = [
        read_photo(save(scene(n), tmp_path / f"{n:02}.jpg", OLD + timedelta(hours=n)), NOW) for n in range(15)
    ]
    chosen = choose(photos, limit=5)
    assert [int(photo.path.stem) // 3 for photo in chosen] == [0, 1, 2, 3, 4]


@pytest.mark.parametrize("extension", ["jpg", "heic", "png"])
def test_published_copy_has_no_hidden_data(tmp_path, extension):
    source = save(scene(1, (2400, 1800)), tmp_path / f"in.{extension}", gps=True)
    with Image.open(source) as image:
        assert image.getexif().get_ifd(0x8825), "the test photo should start with GPS data"
    save_for_web(source, tmp_path / "out.jpg")
    with Image.open(tmp_path / "out.jpg") as image:
        assert image.size == (1600, 1200)
        assert not image.getexif() and "xmp" not in image.info
    assert b"Exif" not in (tmp_path / "out.jpg").read_bytes()


def test_small_photo_and_wrong_camera_clock(tmp_path):
    assert read_photo(save(scene(1, (640, 480)), tmp_path / "small.jpg"), NOW) is None
    photo = read_photo(save(scene(1), tmp_path / "future.jpg", NOW + timedelta(days=900)), NOW)
    assert photo.taken == NOW and not photo.has_exif_date


@pytest.mark.parametrize(
    "name, expected",
    [("2026-12 Goa", "trip-2026-12-goa"), ("2025-03_New  York", "trip-2025-03-new-york"), ("2026-01 São Paulo", "trip-2026-01-sao-paulo")],
)
def test_folder_names(name, expected):
    assert agent.parse_folder_name(name).id == expected


@pytest.mark.parametrize("name", ["Goa", "2026-13 Goa", "2026-12", "2026-12 "])
def test_bad_folder_names(name):
    with pytest.raises(agent.TripError):
        agent.parse_folder_name(name)


def test_non_latin_place_gets_a_safe_id():
    assert agent.parse_folder_name("2026-12 गोवा").id.isascii()


def test_story_waits_seven_days_then_builds_a_page(tmp_path):
    files = [(save(scene(n), tmp_path / f"{n}.jpg"), NOW) for n in range(3)]
    content = tmp_path / "content"
    with pytest.raises(agent.NotYet):
        agent.publish(GOA, files, "", content, OLD + timedelta(days=6))
    assert not content.exists()
    agent.publish(GOA, files, "We swam every day.", content, OLD + timedelta(days=8))
    assert build(content, tmp_path / "out") == []
    page = (tmp_path / "out/stories/trip-2026-12-goa.html").read_text()
    assert "We swam every day." in page and page.count("<img") == 3


def test_broken_photo_does_not_stop_the_trip(tmp_path):
    (tmp_path / "bad.jpg").write_bytes(b"not a photo")
    files = [(tmp_path / "bad.jpg", OLD), (save(scene(1), tmp_path / "ok.jpg"), OLD)]
    agent.publish(GOA, files, "", tmp_path / "content", NOW)
    assert len(list((tmp_path / "content/media").iterdir())) == 1


class Reply:
    def __init__(self, status, answer=None):
        self.status_code, self.ok, self.answer = status, status == 200, answer

    def json(self):
        return {"candidates": [{"content": {"parts": [{"text": self.answer}]}}]}


def use_replies(monkeypatch, *replies):
    calls, queue = [], list(replies)
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(gemini.requests, "post", lambda *args, **kwargs: calls.append(kwargs) or queue.pop(0))
    return calls


def test_ai_story_retries_a_temporary_failure(monkeypatch):
    good = json.dumps({"title": "Goa days", "summary": "Swimming.", "text": "We swam."})
    calls = use_replies(monkeypatch, Reply(503), Reply(200, good))
    assert story.write_story("Goa", "December 2026", 3, "swam").title == "Goa days"
    assert len(calls) == 2


@pytest.mark.parametrize("replies", [[Reply(400)], [Reply(429)] * 3, [Reply(200, "nonsense")], [Reply(200, "[]")]])
def test_ai_failure_falls_back_to_the_note(monkeypatch, replies):
    use_replies(monkeypatch, *replies)
    assert story.write_story("Goa", "December 2026", 3, "My note").text == "My note"


def test_ai_is_not_asked_to_invent_a_story_without_a_note(monkeypatch):
    calls = use_replies(monkeypatch)
    assert story.write_story("Goa", "December 2026", 3, "").text == "Photos from Goa, December 2026."
    assert calls == []


class FakeDrive:
    def __init__(self, folders, photo):
        self.folders, self.photo, self.downloads = folders, photo, 0

    def children(self, folder_id):
        if folder_id == "root":
            return iter([{"id": name, "name": name, "mimeType": FOLDER} for name in self.folders])
        return iter(self.folders[folder_id])

    def download(self, file, target):
        self.downloads += 1
        target.write_bytes(self.photo.read_bytes())

    def read_text(self, file):
        return file["text"]


def drive_file(name, text="", added="2026-12-12T10:00:00.000Z"):
    return {"id": name, "name": name, "mimeType": "x", "createdTime": added, "text": text}


def test_drive_run_isolates_failures_and_never_publishes_twice(tmp_path, capsys):
    photo = save(scene(1), tmp_path / "p.jpg")
    drive = FakeDrive(
        {
            "Secret place": [drive_file("a.jpg")],
            "2026-12 Goa": [drive_file("../../escape.jpg"), drive_file("note", "Lovely.")],
            "2026-11 Pune": [drive_file("a.jpg"), drive_file("note.txt", "not this one #NoSite")],
            "2026-10 Delhi": [drive_file("a.jpg", added="2026-12-29T23:30:00.000Z")],
        },
        photo,
    )
    content = tmp_path / "content"
    problems = agent.run_drive(drive, "root", content, NOW)
    assert [problem.kind for problem in problems] == ["owner"]
    assert [path.name for path in (content / "posts").iterdir()] == ["trip-2026-12-goa.json"]
    assert drive.downloads == 1
    output = "".join(capsys.readouterr()) + str(problems)
    assert not any(name in output for name in ("Secret", "Pune", "Delhi"))
    agent.run_drive(drive, "root", content, NOW)
    assert drive.downloads == 1
