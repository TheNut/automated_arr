"""Homepage dashboard auto-configurator with live *arr, downloader, Jellyfin & system widgets."""

from __future__ import annotations

import json
import os
from pathlib import Path
from typing import Any

import yaml
from rich.console import Console

from arr_installer.constants import JELLYFIN_API_KEY_FILE, STACKS_DIR, VPN_CONTAINER, app_config_dir
from arr_installer.docker.compose import existing_jellyfin_port
from arr_installer.models import StackState, app_host


def _read_optional_text(path: Path) -> str:
    if not path.exists():
        return ""
    return path.read_text(encoding="utf-8", errors="ignore").strip()


def _read_seerr_api_key(stacks_dir: Path) -> str:
    """Return Seerr API key only after its initial Jellyfin setup is completed."""
    settings_file = app_config_dir("seerr", stacks_dir) / "settings.json"
    if not settings_file.exists():
        return ""
    try:
        raw = json.loads(settings_file.read_text(encoding="utf-8"))
        if not raw.get("public", {}).get("initialized", False):
            return ""
        return str(raw.get("main", {}).get("apiKey", "")).strip()
    except (ValueError, OSError):
        return ""


def build_homepage_configs(
    state: StackState,
    *,
    primary_ip: str,
    arr_api_keys: dict[str, str],
    sabnzbd_api_key: str | None = None,
    qbittorrent_creds: tuple[str, str] | None = None,
    bazarr_api_key: str | None = None,
    jellyfin_api_key: str | None = None,
    seerr_api_key: str | None = None,
) -> dict[str, Any]:
    """Build Homepage YAML structures (`settings`, `widgets`, `docker`, `services`, `bookmarks`)."""
    settings = {
        "title": "Automated *arr Stack",
        "theme": "dark",
        "color": "slate",
        "headerStyle": "clean",
        "layout": {
            "Media & Requests": {"style": "row", "columns": 3},
            "Arr Automation": {"style": "row", "columns": 3},
            "Downloads & Network": {"style": "row", "columns": 3},
        },
    }

    disk_targets: str | list[str] = ["/", "/data"] if state.storage.mode == "nas" else "/"
    widgets = [
        {
            "resources": {
                "cpu": True,
                "memory": True,
                "disk": disk_targets,
                "cputemp": True,
                "uptime": True,
            }
        },
        {
            "datetime": {
                "text_size": "lg",
                "format": {"dateStyle": "medium", "timeStyle": "short"},
            }
        },
    ]

    docker_cfg = {
        "my-docker": {
            "socket": "/var/run/docker.sock",
        }
    }

    media_group: list[dict[str, Any]] = []
    arr_group: list[dict[str, Any]] = []
    dl_group: list[dict[str, Any]] = []

    own_jellyfin_port = existing_jellyfin_port()
    jellyfin_port = own_jellyfin_port or 8096
    # A Jellyfin stack the user made isn't on our Docker network, so use the LAN address
    jellyfin_host = primary_ip if own_jellyfin_port else "jellyfin"

    def host(app_id: str) -> str:
        return app_host(state.vpn, "homepage", app_id, primary_ip)

    # Media & Requests
    if "jellyfin" in state.apps:
        entry: dict[str, Any] = {
            "icon": "jellyfin.png",
            "href": f"http://{primary_ip}:{jellyfin_port}",
            "description": "Media Server",
            "server": "my-docker",
            "container": "jellyfin",
        }
        if jellyfin_api_key:
            entry["widget"] = {
                "type": "jellyfin",
                "url": f"http://{jellyfin_host}:{jellyfin_port}",
                "key": jellyfin_api_key,
                "version": 2,
                "enableBlocks": True,
                "enableNowPlaying": True,
            }
        media_group.append({"Jellyfin": entry})

    if "seerr" in state.apps:
        entry = {
            "icon": "seerr.png",
            "href": f"http://{primary_ip}:5055",
            "description": "Media Requests",
            "server": "my-docker",
            "container": "seerr",
        }
        if seerr_api_key:
            entry["widget"] = {
                "type": "seerr",
                "url": "http://seerr:5055",
                "key": seerr_api_key,
            }
        media_group.append({"Seerr": entry})

    if "bazarr" in state.apps:
        entry = {
            "icon": "bazarr.png",
            "href": f"http://{primary_ip}:6767",
            "description": "Subtitles",
            "server": "my-docker",
            "container": "bazarr",
        }
        if bazarr_api_key:
            entry["widget"] = {
                "type": "bazarr",
                "url": f"http://{host('bazarr')}:6767",
                "key": bazarr_api_key,
            }
        media_group.append({"Bazarr": entry})

    # Arr Automation
    for app_id, label, icon, port, desc in (
        ("radarr", "Radarr", "radarr.png", 7878, "Movies"),
        ("sonarr", "Sonarr", "sonarr.png", 8989, "TV Shows"),
        ("lidarr", "Lidarr", "lidarr.png", 8686, "Music"),
    ):
        if app_id in state.apps:
            entry = {
                "icon": icon,
                "href": f"http://{primary_ip}:{port}",
                "description": desc,
                "server": "my-docker",
                "container": app_id,
            }
            if arr_api_keys.get(app_id):
                entry["widget"] = {
                    "type": app_id,
                    "url": f"http://{host(app_id)}:{port}",
                    "key": arr_api_keys[app_id],
                }
            arr_group.append({label: entry})

    if "prowlarr" in state.apps:
        entry = {
            "icon": "prowlarr.png",
            "href": f"http://{primary_ip}:9696",
            "description": "Indexers" + (" (via VPN)" if state.vpn.routes_app("prowlarr") else ""),
            "server": "my-docker",
            "container": "prowlarr",
        }
        if arr_api_keys.get("prowlarr"):
            entry["widget"] = {
                "type": "prowlarr",
                "url": f"http://{host('prowlarr')}:9696",
                "key": arr_api_keys["prowlarr"],
            }
        arr_group.append({"Prowlarr": entry})

    if "flaresolverr" in state.apps:
        arr_group.append(
            {
                "FlareSolverr": {
                    "icon": "flaresolverr.png",
                    "description": "Cloudflare Proxy",
                    "server": "my-docker",
                    "container": "flaresolverr",
                }
            }
        )

    if "recyclarr" in state.apps and ("radarr" in state.apps or "sonarr" in state.apps):
        arr_group.append(
            {
                "Recyclarr": {
                    "icon": "recyclarr.png",
                    "description": "TRaSH Guides Sync",
                    "server": "my-docker",
                    "container": "recyclarr",
                }
            }
        )

    # Downloads & Network
    if "sabnzbd" in state.apps:
        entry = {
            "icon": "sabnzbd.png",
            "href": f"http://{primary_ip}:8080",
            "description": "Usenet Downloader",
            "server": "my-docker",
            "container": "sabnzbd",
        }
        if sabnzbd_api_key:
            entry["widget"] = {
                "type": "sabnzbd",
                "url": f"http://{host('sabnzbd')}:8080",
                "key": sabnzbd_api_key,
            }
        dl_group.append({"SABnzbd": entry})

    if "qbittorrent" in state.apps:
        entry = {
            "icon": "qbittorrent.png",
            "href": f"http://{primary_ip}:8005",
            "description": "Torrents" + (" (via Gluetun VPN)" if state.vpn.routes_app("qbittorrent") else ""),
            "server": "my-docker",
            "container": "qbittorrent",
        }
        if qbittorrent_creds and qbittorrent_creds[1]:
            entry["widget"] = {
                "type": "qbittorrent",
                "url": f"http://{host('qbittorrent')}:8005",
                "username": qbittorrent_creds[0],
                "password": qbittorrent_creds[1],
            }
        dl_group.append({"qBittorrent": entry})

    if state.vpn.enabled:
        dl_group.append(
            {
                "VPN Gateway": {
                    "icon": "gluetun.png",
                    "description": f"{state.vpn.provider} ({state.vpn.vpn_type.upper()} kill-switch)",
                    "server": "my-docker",
                    "container": VPN_CONTAINER,
                    "showStats": True,
                }
            }
        )

    services: list[dict[str, Any]] = []
    if media_group:
        services.append({"Media & Requests": media_group})
    if arr_group:
        services.append({"Arr Automation": arr_group})
    if dl_group:
        services.append({"Downloads & Network": dl_group})

    bookmarks = [
        {
            "Resources": [
                {
                    "TRaSH Guides": [
                        {"abbr": "TG", "href": "https://trash-guides.info/"}
                    ]
                },
                {
                    "IPLeak Check": [
                        {"abbr": "IP", "href": "https://ipleak.net/"}
                    ]
                },
            ]
        }
    ]

    return {
        "settings.yaml": settings,
        "widgets.yaml": widgets,
        "docker.yaml": docker_cfg,
        "services.yaml": services,
        "bookmarks.yaml": bookmarks,
    }


def configure_homepage(
    state: StackState,
    *,
    primary_ip: str,
    arr_api_keys: dict[str, str],
    sabnzbd_api_key: str | None = None,
    qbittorrent_creds: tuple[str, str] | None = None,
    bazarr_api_key: str | None = None,
    console: Console,
    stacks_dir: Path = STACKS_DIR,
    jellyfin_api_key_file: Path = JELLYFIN_API_KEY_FILE,
) -> Path:
    """Write Homepage configuration files wired with live API keys & Docker stats."""
    hp_dir = app_config_dir("homepage", stacks_dir)
    hp_dir.mkdir(parents=True, exist_ok=True)

    jf_key = _read_optional_text(jellyfin_api_key_file)
    seerr_key = _read_seerr_api_key(stacks_dir)

    configs = build_homepage_configs(
        state,
        primary_ip=primary_ip,
        arr_api_keys=arr_api_keys,
        sabnzbd_api_key=sabnzbd_api_key,
        qbittorrent_creds=qbittorrent_creds,
        bazarr_api_key=bazarr_api_key,
        jellyfin_api_key=jf_key or None,
        seerr_api_key=seerr_key or None,
    )

    for filename, payload in configs.items():
        target = hp_dir / filename
        target.write_text(
            yaml.safe_dump(payload, sort_keys=False, allow_unicode=True),
            encoding="utf-8",
        )
        try:
            os.chown(target, state.puid, state.pgid)
        except PermissionError:
            pass
        if filename == "services.yaml":
            try:
                target.chmod(0o600)
            except PermissionError:
                pass

    console.print(
        f"[green]✓[/green] Homepage dashboard configured at "
        f"[cyan]http://{primary_ip}:3000[/cyan] (live widgets & Docker stats enabled)."
    )
    return hp_dir
