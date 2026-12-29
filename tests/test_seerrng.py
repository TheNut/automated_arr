"""Tests for SeerrNG: choosing it, taking over Seerr's port, and connecting the apps."""

from __future__ import annotations

import io
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import yaml
from rich.console import Console

from arr_installer.configurators.audiobookshelf import Audiobookshelf
from arr_installer.configurators.homepage import configure_homepage
from arr_installer.configurators.seerr import update_seerr_jellyfin_port
from arr_installer.configurators.seerrng import connect_seerrng
from arr_installer.docker.compose import write_stack_files
from arr_installer.models import StackState, StorageConfig, VpnConfig
from arr_installer.ui import wizard

LAN = "10.1.0.5"
QUIET = Console(quiet=True)
KEYS = {"radarr": "r", "sonarr": "s", "lidarr": "l", "chaptarr": "c"}
ABS = Audiobookshelf(13378, (("/mnt/media_all/AudioBooks", "/audiobooks"),))


def _state(**kwargs) -> StackState:
    storage = StorageConfig(
        local_path="/mnt/media_all", movies_dir="Movie", tv_dir="TV", music_dir="Music",
        books_dir="Books", audiobooks_dir="AudioBooks/Other", downloads_dir="downloads",
    )
    apps = [*KEYS, "recyclarr", "seerrng"]
    return StackState(**{"apps": apps, "storage": storage, "ports": {"radarr": 8111}, **kwargs})


class FakeSeerrNG:
    """Follows the behaviour seen from a real SeerrNG 3.72.80."""

    def __init__(self) -> None:
        self.services: dict[str, list[dict]] = {k: [] for k in ("radarr", "sonarr", "lidarr", "readarr")}
        self.abs: dict | None = None
        self.jobs: list[str] = []
        self.down: set[str] = set()

    def __call__(self, request: httpx.Request) -> httpx.Response:
        assert request.headers["X-Api-Key"] == "ngkey"
        parts = request.url.path.removeprefix("/api/v1/settings/").split("/")
        body = json.loads(request.content) if request.content else None
        if parts[0] == "jobs":
            self.jobs.append(parts[1])
            return httpx.Response(200, json={})
        if parts[0] == "audiobookshelf":
            if request.method == "PUT":
                self.abs = body
            return httpx.Response(200, json=self.abs)
        saved = self.services[parts[0]]
        if request.method == "GET":
            return httpx.Response(200, json=[{**s, "apiKey": "[REDACTED]"} for s in saved])
        if parts[-1] == "test":
            if parts[0] in self.down:
                return httpx.Response(500, json={"message": f"Failed to connect to {parts[0]}"})
            kind = body.get("serviceType")
            profiles = {
                "radarr": ["Any", "HD Bluray + WEB", "UHD Bluray + WEB"], "sonarr": ["Any", "WEB-1080p"],
                "lidarr": ["Any"], "readarr": ["eBook" if kind == "ebook" else "Spoken"],
            }[parts[0]]
            found = {
                "profiles": [{"id": i, "name": n} for i, n in enumerate(profiles, 1)],
                "rootFolders": [
                    {"path": p} for p in ("/data/Movie", "/data/TV", "/data/Music", "/data/Books", "/data/AudioBooks/Other/")
                ],
            }
            if parts[0] in ("lidarr", "readarr"):
                found["metadataProfiles"] = [{"id": 1, "name": "None"}, {"id": 2, "name": "Standard"}]
            return httpx.Response(200, json=found)
        if "id" in body:
            return httpx.Response(400, json={"message": "request/body/id is read-only"})
        assert body["apiKey"] != "[REDACTED]"
        if request.method == "PUT":
            index = next(i for i, s in enumerate(saved) if s["id"] == int(parts[1]))
            saved[index] = {**body, "id": int(parts[1])}
            return httpx.Response(200, json=saved[index])
        saved.append({**body, "id": len(saved)})
        return httpx.Response(201, json=saved[-1])


def _abs(folders: list[str], keys: list[str]):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/login":
            return httpx.Response(200, json={"user": {"id": "u", "accessToken": "t"}})
        if request.url.path == "/api/libraries":
            library = {"id": "lib", "name": "Audio", "mediaType": "book", "folders": [{"id": "f", "fullPath": f} for f in folders]}
            return httpx.Response(200, json={"libraries": [library]})
        keys.append(json.loads(request.content)["name"])
        return httpx.Response(200, json={"apiKey": {"id": "k", "apiKey": "abskey"}})

    return httpx.Client(transport=httpx.MockTransport(handler))


def _connect(tmp_path: Path, fake: FakeSeerrNG, state: StackState | None = None, *, initialized: bool = True, **kwargs):
    folder = tmp_path / "seerrng/config"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "settings.json").write_text(json.dumps({"public": {"initialized": initialized}, "main": {"apiKey": "ngkey"}}))
    out = io.StringIO()
    done = connect_seerrng(
        state or _state(), arr_api_keys=KEYS, lan_ip=LAN, base_url="http://ng", console=Console(file=out, width=400),
        stacks_dir=tmp_path, client=httpx.Client(transport=httpx.MockTransport(fake)), **kwargs,
    )
    return done, out.getvalue()


def test_connects_every_app_once(tmp_path: Path) -> None:
    fake, keys = FakeSeerrNG(), []
    for _ in range(2):
        done, output = _connect(
            tmp_path, fake, abs_server=ABS, login=("mediaApp", "pw"), abs_client=_abs(["/audiobooks/Other"], keys)
        )
        assert done and "[!]" not in output and "not connected" not in output
    radarr = fake.services["radarr"][0]
    assert (radarr["hostname"], radarr["port"], radarr["externalUrl"]) == ("radarr", 7878, f"http://{LAN}:8111")
    assert radarr["activeProfileName"] == "HD Bluray + WEB" and radarr["activeDirectory"] == "/data/Movie"
    assert fake.services["sonarr"][0]["activeProfileName"] == "WEB-1080p"
    assert fake.services["lidarr"][0]["activeMetadataProfileName"] == "Standard"
    assert [
        (s["serviceType"], s["activeDirectory"], s["activeProfileName"], s["isDefault"]) for s in fake.services["readarr"]
    ] == [("ebook", "/data/Books", "eBook", True), ("audiobook", "/data/AudioBooks/Other", "Spoken", True)]
    assert fake.abs["libraryId"] == "lib" and fake.abs["apiKey"] == "abskey"
    assert keys == ["SeerrNG"]
    assert fake.jobs == ["radarr-scan", "sonarr-scan", "lidarr-scan", "readarr-scan"]


def test_waits_for_first_sign_in(tmp_path: Path) -> None:
    fake = FakeSeerrNG()
    done, output = _connect(tmp_path, fake, initialized=False)
    assert not done and "re-run the installer" in output
    assert not any(fake.services.values())


def test_follows_a_changed_address_and_keeps_user_choices(tmp_path: Path) -> None:
    fake = FakeSeerrNG()
    _connect(tmp_path, fake)
    fake.services["radarr"][0] |= {"activeProfileName": "Any", "externalUrl": "https://movies.example.com"}
    vpn = VpnConfig(enabled=True, routed_apps=["radarr"])
    _connect(tmp_path, fake, _state(vpn=vpn, ports={"radarr": 8111, "sonarr": 8222}))
    radarr, sonarr = fake.services["radarr"][0], fake.services["sonarr"][0]
    assert radarr["hostname"] == "vpngateway" and radarr["apiKey"] == "r"
    assert radarr["activeProfileName"] == "Any" and radarr["externalUrl"] == "https://movies.example.com"
    assert sonarr["externalUrl"] == f"http://{LAN}:8222"
    assert all(len(v) == (2 if k == "readarr" else 1) for k, v in fake.services.items())


def test_leaves_the_users_own_connections(tmp_path: Path) -> None:
    fake = FakeSeerrNG()
    mine = {"id": 0, "name": "My movies", "hostname": "radarr", "port": 7878, "isDefault": True}
    other = {"id": 0, "name": "Anime box", "hostname": "10.1.0.9", "port": 8989, "isDefault": True, "is4k": False}
    fake.services["radarr"].append(dict(mine))
    fake.services["sonarr"].append(dict(other))
    _connect(tmp_path, fake)
    assert fake.services["radarr"] == [mine]
    assert fake.services["sonarr"][0] == other and fake.services["sonarr"][1]["isDefault"] is False


def test_one_failure_does_not_stop_the_others(tmp_path: Path) -> None:
    fake = FakeSeerrNG()
    fake.down = {"readarr"}
    _, output = _connect(tmp_path, fake, abs_server=ABS, login=None, abs_client=_abs([], []))
    assert "Chaptarr ebooks: Failed to connect to readarr" in output
    assert "Audiobookshelf: re-run the installer" in output
    assert "SeerrNG connected to Radarr, Sonarr, Lidarr." in output


def test_stack_and_homepage(tmp_path: Path) -> None:
    state = _state(apps=["seerrng", "homepage"], ports={"seerrng": 8130})
    write_stack_files(state, QUIET, stacks_dir=tmp_path)
    service = yaml.safe_load((tmp_path / "seerrng/compose.yaml").read_text())["services"]["seerrng"]
    assert service["image"] == "ghcr.io/snapetech-org/seerrng:latest"
    assert service["ports"] == ["8130:5055"] and service["init"] is True
    folder = tmp_path / "seerrng/config"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "settings.json").write_text(json.dumps({"public": {"initialized": True}, "main": {"apiKey": "ngkey"}}))
    configure_homepage(state, primary_ip=LAN, arr_api_keys={}, console=QUIET, stacks_dir=tmp_path)
    text = (tmp_path / "homepage/config/services.yaml").read_text()
    assert "SeerrNG:" in text and "http://seerrng:5055" in text and "ngkey" in text


def test_only_one_of_the_two() -> None:
    assert wizard._validate_apps(["seerr", "radarr"]) is True
    assert wizard._validate_apps(["seerr", "seerrng"]) is not True


def test_takes_over_seerrs_port(monkeypatch) -> None:
    monkeypatch.setattr(wizard, "current_port", lambda app: 8130 if app == "seerr" else None)
    monkeypatch.setattr(wizard, "_port_in_use", lambda port: port == 8130)  # Seerr is still running
    asked: list[str] = []

    def confirm(message, **_):
        asked.append(message)
        return SimpleNamespace(ask=lambda: False)

    monkeypatch.setattr(wizard.questionary, "confirm", confirm)
    ports = wizard._prompt_ports(StackState(apps=["seerr"]), ["seerrng"], VpnConfig(), QUIET)
    assert ports == {"seerrng": 8130} and "SeerrNG 8130" in asked[0]


def test_port_saved_as_text_is_not_a_change(tmp_path: Path) -> None:
    folder = tmp_path / "seerr/config"
    folder.mkdir(parents=True)
    (folder / "settings.json").write_text(json.dumps({"public": {"initialized": True}, "main": {"apiKey": "k"}}))
    client = httpx.Client(transport=httpx.MockTransport(lambda r: httpx.Response(200, json={"ip": LAN, "port": "9010"})))
    assert not update_seerr_jellyfin_port(
        jellyfin_port=9010, server_names={LAN}, base_url="http://s", console=QUIET, stacks_dir=tmp_path, client=client
    )
