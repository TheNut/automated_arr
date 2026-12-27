"""Tests for adopting an existing library, NAS mount, user IDs and Jellyfin stack."""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from rich.console import Console

from arr_installer.docker import compose
from arr_installer.docker.compose import (
    existing_jellyfin_port,
    render_compose_yaml,
    render_recyclarr_yaml,
    stack_apps,
)
from arr_installer.models import StackState, StorageConfig
from arr_installer.state import load_state, save_state
from arr_installer.system import storage as storage_mod
from arr_installer.system.storage import (
    check_folder_access,
    check_media_access,
    ensure_media_directories,
    media_subdirs,
)
from arr_installer.ui.wizard import _suggest_folder, _validate_folder

QUIET = Console(quiet=True)
UID, GID = 10000, 1001
needs_root = pytest.mark.skipif(
    os.geteuid() != 0 or not shutil.which("setpriv"), reason="needs root and setpriv"
)
JELLYFIN = """\
services:
  jellyfin:
    image: jellyfin/jellyfin:latest
    user: 10000:1001
    ports:
      - 8010:8096
    volumes:
      - ./config:/config
      - /mnt/media_all:/media:ro
"""


def _library(root: Path | str = "/mnt/media_all", apps: tuple[str, ...] = ("radarr", "sonarr", "qbittorrent")):
    return StackState(
        apps=list(apps),
        storage=StorageConfig(
            local_path=str(root),
            movies_dir="Movie",
            tv_dir="TV",
            downloads_dir="downloads",
            library_readonly=True,
        ),
        puid=UID,
        pgid=GID,
    )


@pytest.fixture
def media() -> Iterator[Path]:
    root = Path(tempfile.mkdtemp(prefix="arrmedia"))
    root.chmod(0o755)
    yield root
    shutil.rmtree(root)


def test_custom_folders_round_trip_and_mounts(tmp_path: Path) -> None:
    state = _library(apps=("radarr", "sonarr", "bazarr", "qbittorrent"))
    save_state(state, tmp_path / "s.json")
    assert load_state(tmp_path / "s.json") == state
    assert media_subdirs(state) == [
        "Movie", "TV", "downloads", "downloads/incomplete", "downloads/movies", "downloads/tv",
    ]
    bazarr = yaml.safe_load(render_compose_yaml(state, "bazarr"))["services"]["bazarr"]
    assert "${MEDIA_ROOT}:/data" in bazarr["volumes"]  # same paths as Radarr and Sonarr


def test_upgrades_can_be_turned_off() -> None:
    state = _library(apps=("radarr", "sonarr", "recyclarr"))
    doc = yaml.load(render_recyclarr_yaml(state).replace("!secret ", ""), yaml.SafeLoader)
    for app, name in (("radarr", "movies"), ("sonarr", "series")):
        assert all(p["upgrade"] == {"allowed": False} for p in doc[app][name]["quality_profiles"])
    state.storage.library_readonly = False
    assert "upgrade" not in render_recyclarr_yaml(state)


def test_own_jellyfin_is_left_alone(monkeypatch, tmp_path: Path) -> None:
    folder = tmp_path / "jellyfin"
    folder.mkdir()
    assert existing_jellyfin_port(tmp_path) is None
    (folder / "compose.yaml").write_text(JELLYFIN)
    assert existing_jellyfin_port(tmp_path) == 8010
    state = StackState(apps=["jellyfin", "radarr"])
    assert stack_apps(state, tmp_path) == ["radarr"]

    calls: list[list[str]] = []
    monkeypatch.setattr(
        compose, "run_cmd", lambda c, **k: calls.append(c) or SimpleNamespace(returncode=0, stdout="")
    )
    compose.write_stack_files(state, QUIET, stacks_dir=tmp_path)
    compose.stacks_down(["jellyfin", "radarr"], QUIET, stacks_dir=tmp_path)
    compose.stacks_up(state, QUIET, stacks_dir=tmp_path)
    assert (folder / "compose.yaml").read_text() == JELLYFIN
    assert not any("/jellyfin/" in part for call in calls for part in call)

    # One we generated ourselves is still managed
    (folder / "compose.yaml").write_text(render_compose_yaml(StackState(), "jellyfin"))
    assert existing_jellyfin_port(tmp_path) is None


def test_folder_suggestions(tmp_path: Path) -> None:
    (tmp_path / "Movie").mkdir()
    names = ("Movies", "Movie")
    assert _suggest_folder(tmp_path, "media/movies", "media/movies", names) == "Movie"
    assert _suggest_folder(tmp_path, "Films", "media/movies", names) == "Films"
    assert _suggest_folder(tmp_path / "x", "media/movies", "media/movies", names) == "media/movies"
    assert _validate_folder("media/movies") is True and _validate_folder("TV Shows") is True
    assert _validate_folder("../etc") is not True and _validate_folder("") is not True


@needs_root
def test_existing_folders_keep_their_owner(media: Path) -> None:
    (media / "Movie").mkdir(mode=0o750)
    (media / "downloads").mkdir()
    os.chown(media / "downloads", UID, GID)
    ensure_media_directories(_library(media), QUIET)
    assert (media / "Movie").stat().st_uid == 0 and (media / "Movie").stat().st_mode & 0o777 == 0o750
    assert media.stat().st_uid == 0
    for new in ("TV", "downloads/movies", "downloads/incomplete"):
        st = (media / new).stat()
        assert (st.st_uid, st.st_gid, st.st_mode & 0o777) == (UID, GID, 0o775)


@needs_root
def test_access_check(media: Path) -> None:
    state = _library(media, apps=("radarr", "qbittorrent"))
    ensure_media_directories(state, QUIET)
    assert check_folder_access(media / "downloads", media / "Movie", UID, GID) == (True, True, None)
    check_media_access(state, QUIET)
    os.chown(media / "Movie", 0, 0)
    with pytest.raises(RuntimeError, match="10000:1001 can't write to .*Movie.*No containers"):
        check_media_access(state, QUIET)
    leftovers = [p.name for p in media.rglob("*") if "arr_verify" in p.name]
    assert leftovers == []


@needs_root
def test_warns_about_old_folders_that_cannot_take_new_files(media: Path) -> None:
    state = _library(media, apps=("sonarr", "qbittorrent"))
    ensure_media_directories(state, QUIET)
    (media / "TV" / "Old Show" / "Season 01").mkdir(parents=True)
    console = Console(record=True, width=400, file=open(os.devnull, "w"))
    check_media_access(state, console)
    assert "2 existing folders" in console.export_text()


def test_docker_waits_for_separate_mount(monkeypatch, tmp_path: Path) -> None:
    script, dropin = tmp_path / "wait.sh", tmp_path / "d" / "wait.conf"
    monkeypatch.setattr(storage_mod, "MEDIA_WAIT_SCRIPT", script)
    monkeypatch.setattr(storage_mod, "DOCKER_WAIT_DROPIN", dropin)
    monkeypatch.setattr(storage_mod, "run_cmd", lambda *a, **k: SimpleNamespace(returncode=0))
    monkeypatch.setattr(storage_mod, "find_mount_point", lambda p: Path(p))
    root = tmp_path / "it's media"
    (root / "Movie").mkdir(parents=True)
    storage_mod.configure_media_wait(_library(root), QUIET)
    assert f"ExecStartPre=-{script}" in dropin.read_text()
    subprocess.run([str(script)], check=True, timeout=5)

    # Gives up instead of blocking Docker for good
    (root / "Movie").rmdir()
    script.write_text(script.read_text().replace("sleep 10", "sleep 0"))
    res = subprocess.run([str(script)], check=True, timeout=10, capture_output=True, text=True)
    assert "starting Docker anyway" in res.stdout

    monkeypatch.setattr(storage_mod, "find_mount_point", lambda p: Path("/"))
    storage_mod.configure_media_wait(_library(root), QUIET)
    assert not dropin.exists()
