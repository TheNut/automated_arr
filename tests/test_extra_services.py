"""Tests for Bazarr, Jellyseerr, FlareSolverr, and Homepage compose & configurators."""

from __future__ import annotations

import json
import stat
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs

import httpx
import yaml
from rich.console import Console

from arr_installer.configurators.bazarr import configure_bazarr
from arr_installer.configurators.homepage import configure_homepage
from arr_installer.configurators.prowlarr import configure_prowlarr
from arr_installer.docker.compose import render_compose_yaml
from arr_installer.models import IndexerSpec, StackState, VpnConfig


def test_compose_includes_extra_services() -> None:
    state = StackState(
        apps=[
            "radarr",
            "sonarr",
            "prowlarr",
            "jellyfin",
            "bazarr",
            "seerr",
            "flaresolverr",
            "homepage",
        ],
        docker_gid=983,
    )
    services = {
        app: yaml.safe_load(render_compose_yaml(state, app))["services"][app] for app in state.apps
    }

    assert "6767:6767" in services["bazarr"]["ports"]
    assert "${MEDIA_ROOT}/media:/data/media" in services["bazarr"]["volumes"]

    assert "5055:5055" in services["seerr"]["ports"]
    assert services["seerr"]["init"] is True
    assert "./config:/app/config" in services["seerr"]["volumes"]

    assert "8191:8191" in services["flaresolverr"]["ports"]

    assert "3000:3000" in services["homepage"]["ports"]
    assert services["homepage"]["user"] == "${PUID}:${PGID}"
    assert "983" in services["homepage"]["group_add"]
    assert "HOMEPAGE_ALLOWED_HOSTS=*" in services["homepage"]["environment"]
    assert "/var/run/docker.sock:/var/run/docker.sock:ro" in services["homepage"]["volumes"]
    assert "${MEDIA_ROOT}:/data:ro" in services["homepage"]["volumes"]


def test_bazarr_configurator(tmp_path: Path) -> None:
    cfg_dir = tmp_path / "bazarr" / "config" / "config"
    cfg_dir.mkdir(parents=True)
    (cfg_dir / "config.yaml").write_text(
        "auth:\n  apikey: bazarr_key_123\n  type: None\n",
        encoding="utf-8",
    )

    posted_forms: list[dict[str, list[str]]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.headers["X-API-KEY"] == "bazarr_key_123"
        posted_forms.append(parse_qs(request.content.decode()))
        return httpx.Response(204)

    key = configure_bazarr(
        radarr_api_key="rad_k",
        sonarr_api_key="son_k",
        admin_creds=("admin", "SuperPass123!"),
        console=Console(quiet=True),
        stacks_dir=tmp_path,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        skip_wait=True,
    )
    assert key == "bazarr_key_123"
    assert len(posted_forms) == 1
    form = posted_forms[0]
    assert form["settings-general-use_radarr"] == ["true"]
    assert form["settings-radarr-ip"] == ["radarr"]
    assert form["settings-radarr-apikey"] == ["rad_k"]
    assert form["settings-general-use_sonarr"] == ["true"]
    assert form["settings-sonarr-ip"] == ["sonarr"]
    assert form["settings-sonarr-apikey"] == ["son_k"]
    assert form["settings-auth-type"] == ["form"]
    assert form["settings-auth-username"] == ["admin"]


def test_prowlarr_links_flaresolverr_proxy(tmp_path: Path) -> None:
    p_dir = tmp_path / "prowlarr" / "config"
    p_dir.mkdir(parents=True)
    (p_dir / "config.xml").write_text("<Config><ApiKey>p_key</ApiKey></Config>", encoding="utf-8")

    posted: list[tuple[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body = json.loads(request.content.decode()) if request.content else None
        if request.method == "POST":
            posted.append((path, body))
        if path.endswith("/applications") or path.endswith("/indexerproxy") or path.endswith("/tag"):
            if request.method == "GET":
                return httpx.Response(200, json=[])
            if path.endswith("/tag"):
                return httpx.Response(201, json={"id": 7, "label": "flaresolverr"})
        if path.endswith("/indexerproxy/schema"):
            return httpx.Response(
                200,
                json=[
                    {
                        "implementation": "FlareSolverr",
                        "name": "",
                        "tags": [],
                        "fields": [
                            {"name": "host", "value": "http://localhost:8191/"},
                            {"name": "requestTimeout", "value": 60},
                        ],
                    }
                ],
            )
        return httpx.Response(200, json=body or {"id": 1})

    configure_prowlarr(
        arr_api_keys={},
        flaresolverr_url="http://flaresolverr:8191",
        console=Console(quiet=True),
        stacks_dir=tmp_path,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        skip_wait=True,
    )

    proxy_posts = [b for p, b in posted if p.endswith("/indexerproxy")]
    assert len(proxy_posts) == 1
    assert proxy_posts[0]["tags"] == [7]
    assert any(
        f["name"] == "host" and f["value"] == "http://flaresolverr:8191"
        for f in proxy_posts[0]["fields"]
    )


def test_homepage_configurator_generates_wired_dashboard(tmp_path: Path) -> None:
    jf_key_file = tmp_path / ".jellyfin_apikey"
    jf_key_file.write_text("jf_live_key\n", encoding="utf-8")
    seerr_dir = tmp_path / "seerr" / "config"
    seerr_dir.mkdir(parents=True)
    (seerr_dir / "settings.json").write_text(
        json.dumps({"public": {"initialized": True}, "main": {"apiKey": "seerr_live_key"}}),
        encoding="utf-8",
    )

    state = StackState(
        apps=[
            "radarr",
            "sonarr",
            "prowlarr",
            "qbittorrent",
            "jellyfin",
            "bazarr",
            "seerr",
            "flaresolverr",
            "homepage",
        ],
        vpn=VpnConfig(enabled=True, provider="protonvpn", vpn_type="wireguard"),
    )

    hp_dir = configure_homepage(
        state,
        primary_ip="192.168.1.98",
        arr_api_keys={"radarr": "rk", "sonarr": "sk", "prowlarr": "pk"},
        qbittorrent_creds=("admin", "secret"),
        bazarr_api_key="bk",
        console=Console(quiet=True),
        stacks_dir=tmp_path,
        jellyfin_api_key_file=jf_key_file,
    )

    services_file = hp_dir / "services.yaml"
    assert services_file.exists()
    assert stat.S_IMODE(services_file.stat().st_mode) == 0o600

    services_doc = yaml.safe_load(services_file.read_text(encoding="utf-8"))
    flat = {}
    for group in services_doc:
        for items in group.values():
            for item in items:
                flat.update(item)

    assert flat["Radarr"]["widget"]["key"] == "rk"
    assert flat["Bazarr"]["widget"]["key"] == "bk"
    assert flat["Jellyfin"]["widget"]["key"] == "jf_live_key"
    assert flat["Jellyfin"]["widget"]["version"] == 2
    assert flat["Seerr"]["widget"]["key"] == "seerr_live_key"
    assert flat["Seerr"]["widget"]["type"] == "seerr"
    # qBittorrent routed through Gluetun uses vpngateway:8005 internally
    assert flat["qBittorrent"]["widget"]["url"] == "http://vpngateway:8005"
    assert "VPN Gateway" in flat
    assert "FlareSolverr" in flat


def test_prowlarr_auto_tags_cloudflare_indexers_and_handles_400(tmp_path: Path) -> None:
    p_dir = tmp_path / "prowlarr" / "config"
    p_dir.mkdir(parents=True)
    (p_dir / "config.xml").write_text("<Config><ApiKey>p_key</ApiKey></Config>", encoding="utf-8")

    indexer_posts: list[dict[str, Any]] = []

    def handler(request: httpx.Request) -> httpx.Response:
        path = request.url.path
        body = json.loads(request.content.decode()) if request.content else None
        if path.endswith("/applications") or path.endswith("/indexerproxy") or path.endswith("/indexer"):
            if request.method == "GET":
                return httpx.Response(200, json=[])
        if path.endswith("/tag"):
            if request.method == "GET":
                return httpx.Response(200, json=[])
            return httpx.Response(201, json={"id": 9, "label": "flaresolverr"})
        if path.endswith("/appprofile"):
            return httpx.Response(200, json=[{"id": 1, "name": "Standard"}])
        if path.endswith("/indexerproxy/schema"):
            return httpx.Response(
                200,
                json=[
                    {
                        "implementation": "FlareSolverr",
                        "name": "",
                        "tags": [],
                        "fields": [{"name": "host", "value": ""}],
                    }
                ],
            )
        if path.endswith("/indexer/schema"):
            return httpx.Response(
                200,
                json=[
                    {
                        "name": "EZTV",
                        "implementation": "Cardigann",
                        "indexerUrls": ["https://eztvx.to/"],
                        "tags": [],
                        "fields": [
                            {"name": "baseUrl", "value": None},
                            {"name": "info_flaresolverr", "value": "Uses Cloudflare"},
                        ],
                    },
                    {
                        "name": "BlockedSite",
                        "implementation": "Cardigann",
                        "indexerUrls": ["https://blocked.example/"],
                        "tags": [],
                        "fields": [{"name": "baseUrl", "value": None}],
                    },
                ],
            )
        if path.endswith("/indexer") and request.method == "POST":
            indexer_posts.append(body)
            if body["name"] == "BlockedSite":
                return httpx.Response(
                    400,
                    json=[{"errorMessage": "Unable to access site, blocked by CloudFlare Protection."}],
                )
            return httpx.Response(201, json=body)
        return httpx.Response(200, json=body or {"id": 1})

    configure_prowlarr(
        arr_api_keys={},
        flaresolverr_url="http://flaresolverr:8191",
        indexers=[
            IndexerSpec(schema_name="EZTV", display_name="EZTV", protocol="torrent"),
            IndexerSpec(schema_name="BlockedSite", display_name="BlockedSite", protocol="torrent"),
        ],
        console=Console(quiet=True),
        stacks_dir=tmp_path,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        skip_wait=True,
    )

    eztv = next(b for b in indexer_posts if b["name"] == "EZTV")
    assert eztv["tags"] == [9]



def test_indexer_timeouts_do_not_stop_the_install() -> None:
    from arr_installer.configurators.prowlarr import _upsert_indexers

    calls: list[str] = []

    class Api:
        def get(self, path: str) -> list[dict[str, object]]:
            return [{"name": "1337x", "fields": []}] if path == "indexer/schema" else []

        def post(self, path: str, payload: object) -> None:
            calls.append(path)
            if "forceSave" in path:
                raise httpx.ReadTimeout("slow")
            request = httpx.Request("POST", "http://prowlarr")
            raise httpx.HTTPStatusError("bad", request=request, response=httpx.Response(400, request=request))

    spec = IndexerSpec(schema_name="1337x", display_name="1337x", protocol="torrent")
    assert _upsert_indexers(Api(), [spec], Console(quiet=True)) == []
    assert calls == ["indexer", "indexer?forceSave=true"]
