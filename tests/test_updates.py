import json
import random
from datetime import datetime, timedelta, timezone

import pytest
from PIL import Image, ImageDraw, ImageFilter

from mosaic import gemini, verifier
from mosaic.build import build
from mosaic.updates import agent, story
from mosaic.updates.drive import FOLDER
from mosaic.updates.photos import choose, read_photo, save_for_web

NOW = datetime(2026, 12, 30, tzinfo=timezone.utc)
OLD = datetime(2026, 12, 10, 9, tzinfo=timezone.utc)
GOA = agent.parse_folder_name("2026-12 Goa personal", "k")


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


def test_choice_is_limited_and_covers_the_whole_period(tmp_path):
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
    "name, title, section, day",
    [
        ("2026-12 Goa", "Goa", None, None),
        ("Professional - Azure certification", "Azure certification", "professional", None),
        ("2026-12-05_New  York (personal)", "New York", "personal", 5),
        ("São Paulo", "São Paulo", None, None),
        ("Personal and professional growth", "Personal and professional growth", None, None),
    ],
)
def test_folder_names(name, title, section, day):
    update = agent.parse_folder_name(name, "k")
    assert (update.title, update.section) == (title, section)
    assert (update.date.day if update.exact_day else None) == day


@pytest.mark.parametrize("name", ["2026-13 Goa", "2026-02-31 Goa", "2026-12", "personal"])
def test_bad_folder_names(name):
    with pytest.raises(agent.FolderError):
        agent.parse_folder_name(name, "k")


def test_every_name_gives_a_safe_id():
    assert agent.parse_folder_name("गोवा", "abc").id == "abc"
    assert agent.parse_folder_name("../São Paulo", "abc").id == "sao-paulo-abc"


def test_personal_waits_seven_days_but_professional_does_not(tmp_path):
    files = [(save(scene(n), tmp_path / f"{n}.jpg"), NOW) for n in range(3)]
    content = tmp_path / "content"
    with pytest.raises(agent.NotYet):
        agent.publish(GOA, files, "", NOW, content, OLD + timedelta(days=6))
    assert not content.exists()
    agent.publish(GOA, files, "We swam every day.", NOW, content, OLD + timedelta(days=8))
    talk = agent.parse_folder_name("Professional talk", "t")
    agent.publish(talk, files[:1], "I gave a talk.", NOW, content, OLD + timedelta(hours=2))
    assert build(content, tmp_path / "out") == [] and verifier.check_build(tmp_path / "out") == []
    page = (tmp_path / "out/updates/goa-k.html").read_text()
    assert "We swam every day." in page and page.count("<img") == 3 and "gallery" in page
    assert "I gave a talk." in (tmp_path / "out/professional.html").read_text()
    assert "feature" in (tmp_path / "out/updates/talk-t.html").read_text()


def test_broken_photo_does_not_stop_the_update(tmp_path):
    (tmp_path / "bad.jpg").write_bytes(b"not a photo")
    files = [(tmp_path / "bad.jpg", OLD), (save(scene(1), tmp_path / "ok.jpg"), OLD)]
    agent.publish(GOA, files, "", OLD, tmp_path / "content", NOW)
    assert len(list((tmp_path / "content/media").iterdir())) == 1


class Reply:
    def __init__(self, status, answer=None):
        self.status_code, self.ok, self.answer = status, status == 200, answer

    def json(self):
        return {"candidates": [{"content": {"parts": [{"text": json.dumps(self.answer)}]}}]}


def use_replies(monkeypatch, *replies):
    calls, queue = [], list(replies)
    monkeypatch.setenv("GEMINI_API_KEY", "test-key")
    monkeypatch.setattr(gemini.requests, "post", lambda *args, **kwargs: calls.append(kwargs) or queue.pop(0))
    return calls


ANSWER = Reply(200, {"title": "Goa days", "summary": "Swimming.", "text": "We swam."})


def write(note):
    return story.write_story("personal", "Goa", "December 2026", note)


def test_ai_text_retries_a_temporary_failure(monkeypatch):
    calls = use_replies(monkeypatch, Reply(503), ANSWER)
    assert write("swam").text == "We swam." and len(calls) == 2


@pytest.mark.parametrize("replies", [[Reply(400)], [Reply(429)] * 3, [Reply(200, "nonsense")], [Reply(200, [])]])
def test_ai_failure_falls_back_to_the_note(monkeypatch, replies):
    use_replies(monkeypatch, *replies)
    assert write("My note").text == "My note"


def test_a_long_note_is_kept_word_for_word(monkeypatch):
    use_replies(monkeypatch, ANSWER)
    note = "word " * 400
    assert write(note) == story.Story("Goa days", "Swimming.", note, ai=True)


def test_without_a_note_the_ai_writes_from_the_folder_name_alone(monkeypatch):
    calls = use_replies(monkeypatch, ANSWER)
    assert write("") == story.Story("Goa days", "Swimming.", "We swam.", ai=True)
    prompt = calls[0]["json"]["contents"][0]["parts"][0]["text"]
    assert '"note": ""' in prompt and "If there is no note" in prompt and '"topic": "Goa"' in prompt


def test_without_ai_and_without_a_note_there_is_only_a_caption(monkeypatch):
    use_replies(monkeypatch, *[Reply(503)] * 3)
    assert write("") == story.Story("Goa", "", "Photos from December 2026.")


def test_you_decide_the_section_before_the_ai_does(monkeypatch):
    calls = use_replies(monkeypatch, Reply(200, {"section": "professional"}), Reply(200, {"section": "unsure"}))
    plain = agent.parse_folder_name("Team day", "k")
    assert agent.decide_section(GOA, "note #professional", "personal") == "professional"
    assert agent.decide_section(GOA, "my professional life", None) == "personal"
    assert agent.decide_section(plain, "", "personal") == "personal"
    assert calls == []
    assert agent.decide_section(plain, "", None) == "professional"
    with pytest.raises(agent.FolderError):
        agent.decide_section(plain, "", None)


def test_sorting_waits_a_day_if_the_ai_is_down(monkeypatch):
    use_replies(monkeypatch, *[Reply(503)] * 3)
    with pytest.raises(agent.NotYet):
        agent.decide_section(agent.parse_folder_name("Team day", "k"), "", None)


class FakeDrive:
    def __init__(self, folders, photo):
        self.folders, self.photo, self.downloads = folders, photo, 0

    def children(self, folder_id):
        if folder_id == "root":
            made = "2026-12-01T10:00:00.000Z"
            return iter([{"id": n, "name": n, "mimeType": FOLDER, "createdTime": made} for n in self.folders])
        return iter(self.folders[folder_id])

    def download(self, file, target):
        self.downloads += 1
        target.write_bytes(self.photo.read_bytes())

    def read_text(self, file):
        return file["text"]


def drive_file(name, text="", added="2026-12-12T10:00:00.000Z", changed=None):
    return {"id": name, "name": name, "mimeType": "x", "createdTime": added, "modifiedTime": changed or added, "text": text}


def test_drive_run_isolates_failures_and_never_publishes_twice(tmp_path, capsys):
    photo = save(scene(1), tmp_path / "p.jpg")
    drive = FakeDrive(
        {
            "Secret plan": [drive_file("a.jpg")],
            "Goa personal": [drive_file("../../escape.jpg"), drive_file("note.txt", "Lovely.")],
            "Pune personal": [drive_file("a.jpg"), drive_file("note.txt", "not this one #NoSite")],
            "Delhi personal": [drive_file("a.jpg", added="2026-12-29T23:55:00.000Z")],
            "Empty": [],
        },
        photo,
    )
    content = tmp_path / "content"
    statuses = {}
    problems = agent.run_drive(drive, "root", content, NOW, statuses)
    assert [problem.kind for problem in problems] == ["owner"]
    assert [status.state for status in statuses.values()] == ["problem", "published", "held", "settling", "empty"]
    [post] = (content / "posts").iterdir()
    assert post.name.startswith("goa-")
    output = "".join(capsys.readouterr()) + str(problems)
    assert not any(name in output for name in ("Secret", "Goa", "Pune", "Delhi"))
    before = drive.downloads
    del drive.folders["Secret plan"]
    agent.run_drive(drive, "root", content, NOW)
    assert drive.downloads == before


def test_changed_folder_is_updated_and_nosite_removes_it(tmp_path):
    drive = FakeDrive({"Goa personal": [drive_file("a.jpg"), drive_file("n.txt", "First.")]}, save(scene(1), tmp_path / "p.jpg"))
    content = tmp_path / "content"
    agent.run_drive(drive, "root", content, NOW)
    drive.folders["Goa personal"][1] = drive_file("n.txt", "Second.", changed="2026-12-20T10:00:00.000Z")
    agent.run_drive(drive, "root", content, NOW)
    [post] = (content / "posts").iterdir()
    assert json.loads(post.read_text())["text"] == "Second."
    drive.folders["Goa personal"][1] = drive_file("n.txt", "#nosite", changed="2026-12-21T10:00:00.000Z")
    assert agent.run_drive(drive, "root", content, NOW) == []
    assert not list((content / "posts").iterdir()) and not list((content / "media").iterdir())


def test_photos_in_an_inner_folder_are_found_and_loose_files_reported(tmp_path):
    drive = FakeDrive({"Goa personal": [{**drive_file("inner"), "mimeType": FOLDER}], "inner": [drive_file("a.jpg")]},
                      save(scene(1), tmp_path / "p.jpg"))
    root = list(drive.children("root"))[:1] + [drive_file("loose.jpg")]
    children = drive.children
    drive.children = lambda folder_id: iter(root) if folder_id == "root" else children(folder_id)
    [problem] = agent.run_drive(drive, "root", tmp_path / "content", NOW)
    assert "directly in the shared folder" in problem.message
    assert len(list((tmp_path / "content/posts").iterdir())) == 1


def test_a_long_ai_outage_asks_you_to_choose(tmp_path, monkeypatch):
    use_replies(monkeypatch, *[Reply(503)] * 6)
    plain = agent.parse_folder_name("Team day", "k")
    with pytest.raises(agent.NotYet):
        agent.publish(plain, [], "note", NOW - timedelta(days=1), tmp_path, NOW)
    with pytest.raises(agent.FolderError):
        agent.publish(plain, [], "note", NOW - timedelta(days=4), tmp_path, NOW)


def test_an_update_the_ai_has_not_written_is_tried_again(tmp_path, monkeypatch):
    drive = FakeDrive({"Goa personal": [drive_file("a.jpg")]}, save(scene(1), tmp_path / "p.jpg"))
    content = tmp_path / "content"
    agent.run_drive(drive, "root", content, NOW)
    [post] = (content / "posts").iterdir()
    assert json.loads(post.read_text())["text"] == "Photos from December 2026."
    calls = use_replies(monkeypatch, ANSWER)
    agent.run_drive(drive, "root", content, NOW)
    saved = json.loads(post.read_text())
    assert saved["text"] == "We swam." and saved["ai"] is True
    agent.run_drive(drive, "root", content, NOW)
    assert len(calls) == 1 and drive.downloads == 2
