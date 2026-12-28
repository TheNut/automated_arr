"""Tests for Chaptarr and its link to an existing Audiobookshelf."""

from __future__ import annotations

import io
import json
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import yaml
from rich.console import Console

from arr_installer.configurators import audiobookshelf
from arr_installer.configurators.audiobookshelf import Audiobookshelf, link_audiobookshelf
from arr_installer.configurators.chaptarr import configure_chaptarr
from arr_installer.configurators.homepage import configure_homepage
from arr_installer.configurators.prowlarr import configure_prowlarr
from arr_installer.docker.compose import write_stack_files
from arr_installer.models import StackState, StorageConfig
from arr_installer.system.storage import access_pairs, media_subdirs
from arr_installer.ui import wizard

QUIET = Console(quiet=True)
STORAGE = StorageConfig(
    local_path="/mnt/media_all", books_dir="Books", audiobooks_dir="AudioBooks/Other", downloads_dir="downloads"
)


def _console() -> tuple[Console, io.StringIO]:
    out = io.StringIO()
    return Console(file=out, width=400), out


def _config(root: Path, app: str) -> None:
    folder = root / app / "config"
    folder.mkdir(parents=True)
    (folder / "config.xml").write_text("<Config><ApiKey>ckey</ApiKey></Config>")


class FakeChaptarr:
    """Applies the rules found in Chaptarr's own source code."""

    def __init__(self, config_xml: Path | None = None) -> None:
        self.key, self.config_xml = "ckey", config_xml
        self.data: dict[str, list[dict]] = {
            "rootfolder": [],
            "notification": [],
            "downloadclient": [],
            "metadataprofile": [
                {"id": 1, "name": "Standard", "profileType": 0},
                {"id": 2, "name": "None", "profileType": 0},
            ],
            "qualityprofile": [
                {"id": 1, "name": "eBook", "profileType": "ebook", "upgradeAllowed": True, "formatItems": [1, 2]},
                {"id": 2, "name": "Spoken", "profileType": "audiobook", "upgradeAllowed": True, "formatItems": [1, 2]},
            ],
        }
        self.config = {
            "host": {"id": 1, "authenticationMethod": "none", "authenticationRequired": "enabled",
                     "username": "", "password": "", "passwordConfirmation": ""},
            "mediamanagement": {"id": 1, "copyUsingHardlinks": False, "deleteEmptyFolders": True},
            "naming": {"id": 1, "renameBooks": False, "ebookRenameBooks": False, "standardBookFormat": "keep"},
        }
        self.order: list[str] = []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        if request.headers["X-Api-Key"] != self.key:
            return httpx.Response(401)
        parts = request.url.path.removeprefix("/api/v1/").split("/")
        body = json.loads(request.content) if request.content else None
        name = parts[0]
        if name == "config":
            if request.method == "PUT":
                first_login = parts[1] == "host" and self.config["host"]["authenticationMethod"] == "none"
                self.config[parts[1]] = body
                if first_login and self.config_xml:  # the real app replaces its key here
                    self.key = "newkey"
                    self.config_xml.write_text("<Config><ApiKey>newkey</ApiKey></Config>")
            return httpx.Response(200, json=self.config[parts[1]])
        if parts[-1] == "schema":
            fields = {
                "downloadclient": ["host", "port", "username", "password", "apiKey", "musicCategory"],
                "notification": ["host", "port", "useSsl", "apiKey", "libraryMappingsJson"],
            }[name]
            kinds = {"downloadclient": ("Sabnzbd", "QBittorrent"), "notification": ("Discord", "AudioBookShelf")}
            return httpx.Response(
                200, json=[{"implementation": k, "fields": [{"name": f} for f in fields]} for k in kinds[name]]
            )
        if request.method == "GET":
            if len(parts) == 2:  # one profile only lists the formats that fit it
                item = next(i for i in self.data[name] if i["id"] == int(parts[1]))
                return httpx.Response(200, json={**item, "formatItems": [1]})
            return httpx.Response(200, json=self.data[name])
        if name == "qualityprofile" and body["formatItems"] != [1]:
            return httpx.Response(400, json=[{"errorMessage": "incompatible Custom Formats"}])
        if name == "rootfolder":
            media, other = {1: ("audiobook", "ebook"), 2: ("ebook", "audiobook")}[body["folderType"]]
            assert body["name"] and not any(k.startswith(other) for k in body)
            wanted = {"ebook": 1, "audiobook": 2}[media]
            if body[f"{media}QualityProfileId"] != wanted or body[f"{media}MetadataProfileId"] != 1:
                return httpx.Response(400, json=[{"errorMessage": "bad profile"}])
        self.order.append(name)
        if request.method == "PUT":
            self.data[name] = [body if i["id"] == body["id"] else i for i in self.data[name]]
            return httpx.Response(202, json=body)
        body = {**body, "id": len(self.data[name]) + 1}
        self.data[name].append(body)
        return httpx.Response(201, json=body)

    def client(self) -> httpx.Client:
        return httpx.Client(transport=httpx.MockTransport(self))


def _configure(root: Path, fake, console: Console = QUIET, **extra) -> str:
    return configure_chaptarr(
        sabnzbd_api_key="sab",
        qbittorrent_creds=("me", "secret1"),
        qbittorrent_host="vpngateway",
        admin_creds=("me", "secret1"),
        books_folder="/data/Books",
        audiobooks_folder="/data/AudioBooks/Other",
        console=console,
        stacks_dir=root,
        client=httpx.Client(transport=httpx.MockTransport(fake)),
        skip_wait=True,
        **extra,
    )


def test_configures_everything_once(tmp_path: Path) -> None:
    _config(tmp_path, "chaptarr")
    fake = FakeChaptarr(tmp_path / "chaptarr/config/config.xml")
    console, out = _console()
    for _ in range(2):  # a re-run must not add anything twice
        assert _configure(tmp_path, fake, console, library_readonly=True) == "newkey"
    assert "[!]" not in out.getvalue() and "didn't accept" not in out.getvalue(), out.getvalue()
    assert [(r["path"], r["folderType"]) for r in fake.data["rootfolder"]] == [
        ("/data/Books", 2),
        ("/data/AudioBooks/Other", 1),
    ]
    assert not any("onitor" in key for root in fake.data["rootfolder"] for key in root)
    assert all(not p["upgradeAllowed"] for p in fake.data["qualityprofile"])
    assert fake.config["host"]["authenticationMethod"] == "forms"
    assert fake.config["mediamanagement"] == {"id": 1, "copyUsingHardlinks": True, "deleteEmptyFolders": False}
    assert fake.config["naming"]["ebookRenameBooks"] and fake.config["naming"]["standardBookFormat"] == "keep"
    clients = {c["name"]: {f["name"]: f.get("value") for f in c["fields"]} for c in fake.data["downloadclient"]}
    assert clients["qBittorrent"]["musicCategory"] == clients["SABnzbd"]["musicCategory"] == "books"
    assert clients["qBittorrent"]["host"] == "vpngateway"


def test_rejected_setting_does_not_stop_the_rest(tmp_path: Path) -> None:
    _config(tmp_path, "chaptarr")
    fake = FakeChaptarr()

    def broken(request: httpx.Request) -> httpx.Response:
        if request.url.path.endswith("/naming") or request.url.path.endswith("/host"):
            return httpx.Response(500, text="oops")
        return fake(request)

    console, out = _console()
    assert _configure(tmp_path, broken, console) == "ckey"
    assert "Naming: HTTP 500" in out.getvalue() and "Web login: HTTP 500" in out.getvalue()
    assert "secret1" not in out.getvalue()
    assert len(fake.data["rootfolder"]) == 2 and len(fake.data["downloadclient"]) == 2


def test_prowlarr_uses_readarr_entry_and_keeps_a_real_readarr(tmp_path: Path) -> None:
    _config(tmp_path, "prowlarr")
    apps = [{"id": 5, "implementation": "Readarr", "name": "Readarr", "fields": []}]
    deleted, commands = [], []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path.removeprefix("/api/v1/")
        if path == "applications/schema":
            fields = [{"name": n} for n in ("prowlarrUrl", "baseUrl", "apiKey")]
            return httpx.Response(200, json=[{"implementation": "Readarr", "name": "", "fields": fields}])
        if request.method == "GET":
            return httpx.Response(200, json=apps)
        if request.method == "DELETE":
            deleted.append(path)
            return httpx.Response(200)
        body = json.loads(request.content)
        if path == "command":
            commands.append(body["name"])
        elif request.method == "POST":
            apps.append({**body, "id": 6})
        else:
            assert path == "applications/6"
        return httpx.Response(200, json=body)

    def run(**kwargs) -> None:
        configure_prowlarr(
            console=QUIET, stacks_dir=tmp_path, skip_wait=True,
            client=httpx.Client(transport=httpx.MockTransport(handler)), **kwargs,
        )

    for _ in range(2):
        run(arr_api_keys={"chaptarr": "k"}, app_hosts={"chaptarr": "10.1.0.5"}, app_ports={"chaptarr": 8790})
    assert [a["name"] for a in apps] == ["Readarr", "Chaptarr"]
    assert {f["name"]: f["value"] for f in apps[1]["fields"]}["baseUrl"] == "http://10.1.0.5:8790"
    assert commands == ["ApplicationIndexerSync"]  # existing indexers reach the new app straight away
    run(arr_api_keys={}, removed_apps=["chaptarr"])
    assert deleted == ["applications/6"]


def test_stack_folders_and_homepage(tmp_path: Path) -> None:
    state = StackState(apps=["chaptarr", "qbittorrent", "homepage"], storage=STORAGE, ports={"chaptarr": 8790})
    assert StackState.from_dict(state.to_dict()) == state
    assert STORAGE.books_dir in media_subdirs(state) and "AudioBooks/Other" in media_subdirs(state)
    assert media_subdirs(state).count("downloads/books") == 1
    assert [str(t) for _, t in access_pairs(state)] == ["/mnt/media_all/Books", "/mnt/media_all/AudioBooks/Other"]

    write_stack_files(state, QUIET, stacks_dir=tmp_path, qbittorrent_login=("me", "pw"))
    service = yaml.safe_load((tmp_path / "chaptarr/compose.yaml").read_text())["services"]["chaptarr"]
    assert service["image"] == "chaptarr/chaptarr:latest"
    assert service["ports"] == ["8790:8789"]
    assert service["volumes"] == ["./config:/config", "${MEDIA_ROOT}:/data"]

    configure_homepage(
        state, primary_ip="10.1.0.5", arr_api_keys={"chaptarr": "k"}, sabnzbd_api_key=None,
        qbittorrent_creds=None, bazarr_api_key=None, console=QUIET, stacks_dir=tmp_path,
    )
    services = (tmp_path / "homepage/config/services.yaml").read_text()
    assert "type: readarr" in services and "http://10.1.0.5:8790" in services


def _ask_folders(monkeypatch, root: Path, storage: StorageConfig) -> dict[str, object]:
    asked: dict[str, object] = {}

    def text(message, default="", validate=None, **_):
        asked[message.split(",")[0]] = (default, validate(default))
        return SimpleNamespace(ask=lambda: default)

    monkeypatch.setattr(wizard.questionary, "text", text)
    monkeypatch.setattr(wizard.questionary, "confirm", lambda *a, **k: SimpleNamespace(ask=lambda: True))
    storage.local_path = str(root)
    wizard._prompt_media_folders(storage, ["chaptarr"], rerun=False)
    return asked


def test_wizard_suggests_existing_folders(monkeypatch, tmp_path: Path) -> None:
    (tmp_path / "Books").mkdir()
    (tmp_path / "AudioBooks").mkdir()
    storage = StorageConfig()
    asked = _ask_folders(monkeypatch, tmp_path, storage)
    assert asked["Folder for ebooks"] == ("Books", True)
    assert asked["Folder for new audiobooks"] == ("AudioBooks/Other", True)
    storage.audiobooks_dir = "Spoken"  # a saved choice wins
    assert _ask_folders(monkeypatch, tmp_path, storage)["Folder for new audiobooks"] == ("Spoken", True)
    assert wizard._validate_audiobooks_folder("Books", "Books/Audio") is not True


def test_wizard_defaults_without_existing_folders(monkeypatch, tmp_path: Path) -> None:
    asked = _ask_folders(monkeypatch, tmp_path, StorageConfig())
    assert [v[0] for v in asked.values()] == ["media/books", "media/audiobooks"]


def test_finds_running_audiobookshelf(monkeypatch) -> None:
    info = [{
        "NetworkSettings": {"Ports": {"443/tcp": None, "80/tcp": [{"HostIp": "0.0.0.0", "HostPort": "13378"}]}},
        "Mounts": [{"Source": "/mnt/media_all/AudioBooks", "Destination": "/audiobooks"}],
    }]
    answers = {"ps": "aa lscr.io/linuxserver/radarr\nbb ghcr.io/advplyr/audiobookshelf:latest\n", "inspect": json.dumps(info)}
    monkeypatch.setattr(audiobookshelf, "run_cmd", lambda cmd, **_: SimpleNamespace(stdout=answers[cmd[1]]))
    found = audiobookshelf.find_audiobookshelf()
    assert found.port == 13378
    assert found.inside_path("/mnt/media_all/AudioBooks/Other") == "/audiobooks/Other"
    assert found.inside_path("/mnt/media_all/Books") is None


class FakeAbs:
    def __init__(self, folders: list[str], *, admin: bool = True) -> None:
        self.folders, self.admin, self.keys = folders, admin, []

    def __call__(self, request: httpx.Request) -> httpx.Response:
        path = request.url.path
        if path == "/login":
            if json.loads(request.content)["password"] != "secret1":
                return httpx.Response(401, text="Unauthorized")
            return httpx.Response(200, json={"user": {"id": "u1", "accessToken": "t"}})
        assert request.headers["Authorization"] == "Bearer t"
        if path == "/api/libraries":
            libraries = [
                {"id": f"lib{i}", "mediaType": "book", "folders": [{"id": f"f{i}", "fullPath": f}]}
                for i, f in enumerate(self.folders)
            ]
            return httpx.Response(200, json={"libraries": libraries})
        if request.method == "DELETE":
            self.keys.clear()
            return httpx.Response(200)
        if not self.admin:
            return httpx.Response(403, text="Forbidden")
        self.keys.append(json.loads(request.content))
        return httpx.Response(200, json={"apiKey": {"id": "k1", "apiKey": "abs-key"}})


def _link(fake: FakeChaptarr, abs_fake, login=("mediaApp", "secret1")) -> tuple[bool, str]:
    fake.data["rootfolder"] = [{"id": 1, "path": "/data/Books"}, {"id": 2, "path": "/data/AudioBooks/Other/"}]
    console, out = _console()
    linked = link_audiobookshelf(
        Audiobookshelf(13378, (("/mnt/media_all/AudioBooks", "/audiobooks"),)),
        chaptarr_url="http://127.0.0.1:8789",
        chaptarr_api_key="ckey",
        lan_ip="10.1.0.5",
        media_root="/mnt/media_all",
        folders={"ebook": "Books", "audiobook": "AudioBooks/Other"},
        login=login,
        console=console,
        abs_client=httpx.Client(transport=httpx.MockTransport(abs_fake)),
        chaptarr_client=fake.client(),
    )
    return linked, out.getvalue()


def test_links_audiobookshelf_once() -> None:
    fake, abs_fake = FakeChaptarr(), FakeAbs(["/audiobooks/Fantasy", "/audiobooks/Other"])
    assert _link(fake, abs_fake)[0] and _link(fake, abs_fake, None)[0]
    assert len(fake.data["notification"]) == len(abs_fake.keys) == 1
    saved = fake.data["notification"][0]
    assert saved["audioBookShelfLibraryMappings"] == [{
        "rootFolderId": 2, "mediaType": "audiobook", "libraryId": "lib1",
        "libraryFolderId": "f1", "libraryFolderPath": "/audiobooks/Other",
    }]
    assert {f["name"]: f.get("value") for f in saved["fields"]}["apiKey"] == "abs-key"


@pytest.mark.parametrize(
    ("abs_fake", "login", "expected"),
    [
        (FakeAbs(["/audiobooks/Fantasy"]), ("mediaApp", "secret1"), "none of its libraries include /audiobooks/Other"),
        (FakeAbs(["/audiobooks"], admin=False), ("mediaApp", "secret1"), "not an administrator"),
        (FakeAbs(["/audiobooks"]), ("mediaApp", "wrongpw"), "doesn't accept the login"),
        (FakeAbs(["/audiobooks"]), None, "re-run the installer"),
    ],
)
def test_explains_why_audiobookshelf_was_not_linked(abs_fake, login, expected) -> None:
    fake = FakeChaptarr()
    linked, output = _link(fake, abs_fake, login)
    assert not linked and expected in output and "wrongpw" not in output
    assert not fake.data["notification"] and not abs_fake.keys


def test_unused_key_is_removed_if_chaptarr_refuses() -> None:
    abs_fake = FakeAbs(["/audiobooks"])
    original = FakeChaptarr.__call__

    class Refusing(FakeChaptarr):
        def __call__(self, request):
            if request.method == "POST":
                return httpx.Response(400, json=[{"errorMessage": "Unable to connect to AudioBookShelf"}])
            return original(self, request)

    linked, output = _link(Refusing(), abs_fake)
    assert not linked and "Unable to connect" in output and not abs_fake.keys


def test_qbittorrent_that_removes_torrents_is_explained(tmp_path: Path) -> None:
    _config(tmp_path, "chaptarr")
    fake = FakeChaptarr()

    def refusing(request: httpx.Request) -> httpx.Response:
        if request.method == "POST" and b"QBittorrent" in request.content:
            message = "qBittorrent is configured to remove torrents when they reach their Share Ratio Limit"
            return httpx.Response(400, json=[{"errorMessage": message}])
        return fake(request)

    console, out = _console()
    _configure(tmp_path, refusing, console)
    assert "Seeding Limits" in out.getvalue()
