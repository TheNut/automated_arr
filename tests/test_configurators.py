"""Mocked API tests for SABnzbd, Radarr, Sonarr, Lidarr, Prowlarr, Jellyfin & hardlinks."""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import httpx
import pytest
from rich.console import Console

from arr_installer.configurators.jellyfin import configure_jellyfin
from arr_installer.configurators.lidarr import configure_lidarr
from arr_installer.configurators.prowlarr import configure_prowlarr
from arr_installer.configurators.qbittorrent import (
    configure_qbittorrent,
)
from arr_installer.configurators.radarr import configure_radarr
from arr_installer.configurators.sabnzbd import configure_sabnzbd
from arr_installer.configurators.sonarr import configure_sonarr
from arr_installer.models import IndexerSpec, RuntimeSecrets, StackState, StorageConfig


def _write_arr_xml(config_dir: Path, app: str, key: str) -> None:
    d = config_dir / app / "config"
    d.mkdir(parents=True, exist_ok=True)
    (d / "config.xml").write_text(
        f"<Config><ApiKey>{key}</ApiKey></Config>\n", encoding="utf-8"
    )


def test_sabnzbd_configurator(tmp_path: Path) -> None:
    sab_dir = tmp_path / "sabnzbd" / "config"
    sab_dir.mkdir(parents=True)
    (sab_dir / "sabnzbd.ini").write_text(
        "__version__ = 19\n[misc]\napi_key = sab_secret_123\n", encoding="utf-8"
    )

    calls: list[dict[str, str]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        calls.append(dict(request.url.params))
        return httpx.Response(200, json={"status": True})

    state = StackState(storage=StorageConfig(mode="local", local_path="/home/testuser/ARR"))
    client = httpx.Client(transport=httpx.MockTransport(handler))
    key = configure_sabnzbd(
        state,
        RuntimeSecrets(admin_username="testuser", admin_password="SuperPassword123"),
        hostname="ubuntu26",
        primary_ip="192.168.1.100",
        console=Console(quiet=True),
        stacks_dir=tmp_path,
        client=client,
        skip_wait=True,
    )
    assert key == "sab_secret_123"
    misc_calls = {c["keyword"]: c["value"] for c in calls if c.get("section") == "misc"}
    assert misc_calls["download_dir"] == "/data/usenet/incomplete"
    assert misc_calls["complete_dir"] == "/data/usenet/complete"
    assert misc_calls["direct_unpack"] == "1"
    assert misc_calls["username"] == "testuser"
    assert misc_calls["password"] == "SuperPassword123"
    assert "sabnzbd" in misc_calls["host_whitelist"]
    assert "192.168.1.100" in misc_calls["host_whitelist"]

    cat_calls = {c["name"]: c["dir"] for c in calls if c.get("section") == "categories"}
    assert cat_calls == {
        "movies": "/data/usenet/complete/movies",
        "tv": "/data/usenet/complete/tv",
        "music": "/data/usenet/complete/music",
        "books": "/data/usenet/complete/books",
    }


def test_radarr_sonarr_lidarr_and_prowlarr_configurators(tmp_path: Path) -> None:
    _write_arr_xml(tmp_path, "radarr", "radarr_key")
    _write_arr_xml(tmp_path, "sonarr", "sonarr_key")
    _write_arr_xml(tmp_path, "lidarr", "lidarr_key")
    _write_arr_xml(tmp_path, "prowlarr", "prowlarr_key")

    recorded: list[tuple[str, str, Any]] = []

    def arr_handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        method = request.method
        body = json.loads(request.content.decode()) if request.content else None
        recorded.append((method, path, body))

        if path.endswith("/rootfolder") and method == "GET":
            return httpx.Response(200, json=[])
        if path.endswith("/qualityprofile") and method == "GET":
            return httpx.Response(200, json=[{"id": 1, "name": "Standard"}])
        if path.endswith("/metadataprofile") and method == "GET":
            return httpx.Response(200, json=[{"id": 1, "name": "Standard"}])
        if path.endswith("/config/host") and method == "GET":
            return httpx.Response(
                200,
                json={
                    "id": 1,
                    "authenticationMethod": "none",
                    "authenticationRequired": "enabled",
                    "username": "",
                    "password": "",
                    "passwordConfirmation": "",
                },
            )
        if path.endswith("/config/mediamanagement") and method == "GET":
            return httpx.Response(
                200,
                json={
                    "id": 1,
                    "copyUsingHardlinks": False,
                    "downloadPropersAndRepacks": "preferAndUpgrade",
                    "enableMediaInfo": False,
                    "createEmptyMovieFolders": True,
                    "createEmptySeriesFolders": True,
                    "createEmptyArtistFolders": True,
                    "deleteEmptyFolders": False,
                },
            )
        if path.endswith("/config/naming") and method == "GET":
            return httpx.Response(
                200,
                json={
                    "id": 1,
                    "renameMovies": False,
                    "renameEpisodes": False,
                    "renameTracks": False,
                    "replaceIllegalCharacters": False,
                    "colonReplacementFormat": "delete",
                    "multiEpisodeStyle": 0,
                    "standardMovieFormat": "",
                    "movieFolderFormat": "",
                    "standardEpisodeFormat": "",
                    "dailyEpisodeFormat": "",
                    "animeEpisodeFormat": "",
                    "seriesFolderFormat": "",
                    "seasonFolderFormat": "",
                    "specialsFolderFormat": "",
                    "standardTrackFormat": "",
                    "multiDiscTrackFormat": "",
                    "artistFolderFormat": "",
                },
            )
        if path.endswith("/downloadclient") and method == "GET":
            return httpx.Response(200, json=[])
        if path.endswith("/downloadclient/schema") and method == "GET":
            return httpx.Response(
                200,
                json=[
                    {
                        "implementation": "Sabnzbd",
                        "name": "",
                        "fields": [
                            {"name": "host", "value": "localhost"},
                            {"name": "port", "value": 8080},
                            {"name": "useSsl", "value": False},
                            {"name": "apiKey", "value": ""},
                            {"name": "movieCategory", "value": ""},
                            {"name": "tvCategory", "value": ""},
                            {"name": "musicCategory", "value": ""},
                        ],
                    },
                    {
                        "implementation": "QBittorrent",
                        "name": "",
                        "fields": [
                            {"name": "host", "value": "localhost"},
                            {"name": "port", "value": 8080},
                            {"name": "useSsl", "value": False},
                            {"name": "username", "value": ""},
                            {"name": "password", "value": ""},
                            {"name": "movieCategory", "value": ""},
                            {"name": "tvCategory", "value": ""},
                            {"name": "musicCategory", "value": ""},
                        ],
                    },
                ],
            )
        if path.endswith("/appprofile") and method == "GET":
            return httpx.Response(200, json=[{"id": 1, "name": "Standard"}])
        if path.endswith("/indexer") and method == "GET":
            return httpx.Response(200, json=[])
        if path.endswith("/indexer/schema") and method == "GET":
            return httpx.Response(
                200,
                json=[
                    {
                        "name": "NZBgeek",
                        "implementation": "Newznab",
                        "protocol": "usenet",
                        "appProfileId": 0,
                        "indexerUrls": [""],
                        "fields": [
                            {"name": "baseUrl", "value": "https://api.nzbgeek.info"},
                            {"name": "apiPath", "value": "/api"},
                            {"name": "apiKey", "value": None},
                        ],
                    },
                    {
                        "name": "YTS",
                        "implementation": "Cardigann",
                        "protocol": "torrent",
                        "appProfileId": 0,
                        "indexerUrls": ["https://yts.pw/"],
                        "fields": [
                            {"name": "baseUrl", "value": None},
                        ],
                    },
                ],
            )
        if path.endswith("/applications") and method == "GET":
            return httpx.Response(
                200,
                json=[{"id": 99, "implementation": "Lidarr", "name": "Lidarr"}],
            )
        if path.endswith("/applications/schema") and method == "GET":
            return httpx.Response(
                200,
                json=[
                    {
                        "implementation": impl,
                        "name": impl,
                        "fields": [
                            {"name": "prowlarrUrl", "value": ""},
                            {"name": "baseUrl", "value": ""},
                            {"name": "apiKey", "value": ""},
                        ],
                    }
                    for impl in ("Radarr", "Sonarr", "Lidarr")
                ],
            )
        return httpx.Response(200, json=body or {"id": 1})

    client = httpx.Client(transport=httpx.MockTransport(arr_handler))
    console = Console(quiet=True)

    r_key = configure_radarr(
        sabnzbd_api_key="sab_k",
        qbittorrent_creds=("testuser", "SuperPassword123"),
        admin_creds=("testuser", "SuperPassword123"),
        console=console,
        stacks_dir=tmp_path,
        client=client,
        skip_wait=True,
    )
    s_key = configure_sonarr(
        sabnzbd_api_key="sab_k",
        qbittorrent_creds=("testuser", "SuperPassword123"),
        admin_creds=("testuser", "SuperPassword123"),
        console=console,
        stacks_dir=tmp_path,
        client=client,
        skip_wait=True,
    )
    l_key = configure_lidarr(
        sabnzbd_api_key="sab_k",
        qbittorrent_creds=("testuser", "SuperPassword123"),
        admin_creds=("testuser", "SuperPassword123"),
        console=console,
        stacks_dir=tmp_path,
        client=client,
        skip_wait=True,
    )
    assert (r_key, s_key, l_key) == ("radarr_key", "sonarr_key", "lidarr_key")

    configure_prowlarr(
        arr_api_keys={"radarr": r_key, "sonarr": s_key},
        removed_apps=["lidarr"],
        admin_creds=("testuser", "SuperPassword123"),
        indexers=[
            IndexerSpec(
                schema_name="NZBgeek",
                display_name="NZBgeek",
                protocol="usenet",
                api_key="geek_api_key_xyz",
            ),
            IndexerSpec(
                schema_name="YTS",
                display_name="YTS",
                protocol="torrent",
            ),
        ],
        console=console,
        stacks_dir=tmp_path,
        client=client,
        skip_wait=True,
    )

    # Verify indexers were registered with appProfileId=1, API key, default URL & sync triggered
    idx_posts = [b for m, p, b in recorded if m == "POST" and p.endswith("/indexer")]
    assert len(idx_posts) == 2
    geek_post = next(b for b in idx_posts if b["name"] == "NZBgeek")
    assert geek_post["appProfileId"] == 1
    assert any(f["name"] == "apiKey" and f["value"] == "geek_api_key_xyz" for f in geek_post["fields"])
    yts_post = next(b for b in idx_posts if b["name"] == "YTS")
    assert any(f["name"] == "baseUrl" and f["value"] == "https://yts.pw/" for f in yts_post["fields"])
    assert any(
        m == "POST" and p.endswith("/command") and b.get("name") == "ApplicationIndexerSync"
        for m, p, b in recorded
    )

    # Verify host forms auth was enabled across all 4 Servarr apps
    host_puts = [b for m, p, b in recorded if m == "PUT" and "/config/host/" in p]
    assert len(host_puts) == 4
    assert all(
        h["authenticationMethod"] == "forms" and h["username"] == "testuser"
        for h in host_puts
    )

    # Verify both SABnzbd and qBittorrent (port 8005) were registered
    dc_posts = [b for m, p, b in recorded if m == "POST" and p.endswith("/downloadclient")]
    assert sum(1 for d in dc_posts if d["implementation"] == "Sabnzbd") == 3
    assert sum(1 for d in dc_posts if d["implementation"] == "QBittorrent") == 3

    # Verify Lidarr rootfolder included default profiles and Prowlarr deleted removed Lidarr
    root_posts = [b for m, p, b in recorded if m == "POST" and p.endswith("/rootfolder")]
    assert any(b["path"] == "/data/media/movies" for b in root_posts)
    assert any(b["path"] == "/data/media/tv" for b in root_posts)
    assert any(
        b["path"] == "/data/media/music" and b["defaultMetadataProfileId"] == 1
        for b in root_posts
    )
    assert any(m == "DELETE" and p.endswith("/applications/99") for m, p, _ in recorded)


def test_qbittorrent_configurator() -> None:
    prefs_written: dict[str, Any] = {}
    cats_created: dict[str, str] = {}

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body = request.content.decode()
        if path == "/api/v2/auth/login":
            if "password=SuperPassword123" in body:
                return httpx.Response(200, text="Ok.")
            return httpx.Response(200, text="Fails.")
        if path == "/api/v2/app/setPreferences":
            from urllib.parse import parse_qs

            parsed = parse_qs(body)
            prefs_written.update(json.loads(parsed["json"][0]))
            return httpx.Response(200)
        if path == "/api/v2/torrents/categories":
            return httpx.Response(200, json={})
        if path == "/api/v2/torrents/createCategory":
            from urllib.parse import parse_qs

            parsed = parse_qs(body)
            cats_created[parsed["category"][0]] = parsed["savePath"][0]
            return httpx.Response(200)
        return httpx.Response(200)

    client = httpx.Client(transport=httpx.MockTransport(handler))
    configure_qbittorrent(
        "testuser",
        "SuperPassword123",
        console=Console(quiet=True),
        client=client,
        skip_wait=True,
    )
    assert prefs_written["save_path"] == "/data/torrents/complete"
    assert prefs_written["temp_path"] == "/data/torrents/incomplete"
    assert prefs_written["auto_tmm_enabled"] is True
    assert cats_created == {
        "movies": "/data/torrents/complete/movies",
        "tv": "/data/torrents/complete/tv",
        "music": "/data/torrents/complete/music",
        "books": "/data/torrents/complete/books",
    }


def test_jellyfin_wizard_and_libraries(tmp_path: Path) -> None:
    created_libs: list[str] = []
    keys_items: list[dict[str, str]] = []
    pw_updates: list[dict[str, Any]] = []
    wizard_done = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal wizard_done
        path = request.url.path
        if path == "/System/Info/Public":
            return httpx.Response(200, json={"StartupWizardCompleted": wizard_done})
        if path == "/Startup/Complete":
            wizard_done = True
            return httpx.Response(204)
        if path == "/Users/AuthenticateByName":
            return httpx.Response(200, json={"AccessToken": "tok123"})
        if path == "/Auth/Keys" and request.method == "POST":
            keys_items.append({"AppName": "arr-installer", "AccessToken": "jf_api_key_abc"})
            return httpx.Response(204)
        if path == "/Auth/Keys" and request.method == "GET":
            return httpx.Response(200, json={"Items": keys_items})
        if path == "/Users" and request.method == "GET":
            return httpx.Response(
                200,
                json=[{"Id": "u1", "Name": "admin", "Policy": {"IsAdministrator": True}}],
            )
        if path == "/Users/Password" and request.method == "POST":
            pw_updates.append(json.loads(request.content.decode()))
            return httpx.Response(204)
        if path == "/Library/VirtualFolders" and request.method == "GET":
            return httpx.Response(200, json=[])
        if path == "/Library/VirtualFolders" and request.method == "POST":
            created_libs.append(request.url.params["name"])
            return httpx.Response(204)
        return httpx.Response(204)

    api_key_file = tmp_path / ".jellyfin_apikey"
    client = httpx.Client(transport=httpx.MockTransport(handler))
    state = StackState(apps=["radarr", "sonarr", "lidarr", "jellyfin"])

    # 1. First install completes wizard, saves persistent API key, adds libraries
    ok = configure_jellyfin(
        state,
        RuntimeSecrets(admin_username="admin", admin_password="InitialPassword!"),
        console=Console(quiet=True),
        api_key_file=api_key_file,
        client=client,
        skip_wait=True,
    )
    assert ok is True
    assert created_libs == ["Movies", "TV Shows", "Music"]
    assert api_key_file.read_text(encoding="utf-8").strip() == "jf_api_key_abc"

    # 2. Re-run with a NEW password updates Jellyfin's password via the saved API key
    ok2 = configure_jellyfin(
        state,
        RuntimeSecrets(admin_username="admin", admin_password="NewPassword999!"),
        console=Console(quiet=True),
        api_key_file=api_key_file,
        client=client,
        skip_wait=True,
    )
    assert ok2 is True
    assert pw_updates == [{"NewPw": "NewPassword999!"}]


def test_rejected_download_client_is_reported_not_fatal(monkeypatch: pytest.MonkeyPatch) -> None:
    from arr_installer.configurators import arr_common

    monkeypatch.setattr(arr_common.time, "sleep", lambda _s: None)

    def handler(request: httpx.Request) -> httpx.Response:
        if request.method == "POST":
            return httpx.Response(400, json=[{"errorMessage": "Authentication failure"}])
        if request.url.path.endswith("/schema"):
            return httpx.Response(200, json=[{"implementation": "QBittorrent", "fields": []}])
        return httpx.Response(200, json=[])

    client = httpx.Client(transport=httpx.MockTransport(handler))
    api = arr_common.ArrApiClient("http://x", "k", client=client)
    error = api.ensure_qbittorrent_client(
        username="a", password="b", category_field="movieCategory", category_value="movies"
    )
    assert error == "Authentication failure"
