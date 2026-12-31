import re
import urllib.error
import urllib.request

import pytest
import yaml

from mosaic import daily, linkedin_profile, local
from mosaic.build import build
from mosaic.health import ROOT
from mosaic.updates import agent


@pytest.fixture(autouse=True)
def isolated(tmp_path, monkeypatch):
    monkeypatch.delenv("GEMINI_API_KEY", raising=False)
    monkeypatch.setattr(local, "CONTENT", tmp_path / "preview")
    monkeypatch.setattr(local, "SITE", tmp_path / "dist")


def test_demo_covers_every_outcome(tmp_path):
    (tmp_path / "in").mkdir()
    local.make_demo(tmp_path / "in")
    problems, statuses = local.run_agents(local.LocalDrive(tmp_path / "in"), "", wait=True)
    assert {status.name: status.state for status in statuses} == local.DEMO_RESULT
    assert len(problems) == 1
    assert len(list((tmp_path / "preview/media").iterdir())) == 4, "the copy and the blurry photo are dropped"
    assert not any("Private Street" in page.read_text() for page in (tmp_path / "dist").rglob("*.html"))


def test_waiting_times_only_apply_when_asked(tmp_path):
    folder = tmp_path / "in/Personal - Today"
    folder.mkdir(parents=True)
    (folder / "note.txt").write_text("Just now.")
    drive = local.LocalDrive(tmp_path / "in")
    assert local.run_agents(drive, "", wait=True)[1][-1].state == "settling"
    assert local.run_agents(drive, "", wait=False)[1][-1].state == "published"


def test_local_site_behaves_like_azure(tmp_path):
    build(ROOT / "samples", tmp_path / "dist")
    server = local.start_server(0)
    try:
        with pytest.raises(urllib.error.HTTPError) as missing:
            urllib.request.urlopen(f"http://127.0.0.1:{server.server_port}/nope")
        assert missing.value.code == 404 and b"doesn't exist" in missing.value.read()
        assert "Content-Security-Policy" in missing.value.headers
    finally:
        server.shutdown()
        server.server_close()


def test_env_file_sets_only_known_settings(tmp_path, monkeypatch):
    monkeypatch.setenv("GEMINI_MODEL", "from-shell")
    monkeypatch.setenv("GEMINI_API_KEY", "x")  # so monkeypatch restores it afterwards
    monkeypatch.delenv("GEMINI_API_KEY")
    (tmp_path / ".env").write_text("# note\nGEMINI_API_KEY='abc'\nGEMINI_MODEL=other\nPATH=/bad\n")
    local.load_env(tmp_path / ".env")
    assert local.setting("GEMINI_API_KEY") == "abc" and local.setting("GEMINI_MODEL") == "from-shell"
    assert local.os.environ["PATH"] != "/bad"


PIPELINES = ("azure-pipelines.yml", "azure-pipelines-daily.yml", ".github/workflows/watchdog.yml")


@pytest.mark.parametrize("name", PIPELINES)
def test_pipelines_are_valid_and_only_run_modules_that_exist(name):
    text = (ROOT / name).read_text()
    assert yaml.safe_load(text)
    modules = re.findall(r"python -m (mosaic[\w.]*)", text)
    assert modules
    for module in modules:
        assert (ROOT / f"{module.replace('.', '/')}.py").is_file(), module


def test_every_pipeline_variable_is_explained_in_the_readme():
    text = "".join((ROOT / name).read_text() for name in PIPELINES[:2])
    readme = (ROOT / "README.md").read_text()
    for name in set(re.findall(r"\$\(([A-Z][A-Z_]+)\)", text)):
        assert f"`{name}`" in readme, name


def test_the_real_run_and_the_local_run_use_the_same_agents():
    assert daily.updates is agent is local.updates
    assert daily.linkedin_profile is linkedin_profile is local.linkedin_profile


def test_the_documentation_only_names_files_and_settings_that_exist():
    text = (ROOT / "docs/how-it-works.md").read_text()
    paths = set(re.findall(r"`((?:mosaic|templates|static|infra|tests|\.github)/[\w./-]*\w|[\w-]+\.(?:yml|json))`", text))
    assert len(paths) > 20
    for path in paths:
        assert (ROOT / path).exists(), path
    for name in ("photos.py", "story.py", "drive.py"):
        assert (ROOT / "mosaic/updates" / name).is_file()
    code = "".join(path.read_text() for path in (ROOT / "mosaic").rglob("*.py"))
    for setting in set(re.findall(r"`([A-Z][A-Z_]{3,})`", text)):
        assert setting in code, setting
