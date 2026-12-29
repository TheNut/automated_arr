"""Homepage dashboard auto-configurator with live *arr, downloader, Jellyfin & system widgets."""

from __future__ import annotations

import os
from pathlib import Path
from typing import Any

import yaml
from rich.console import Console

from arr_installer.configurators.seerr import read_seerr_api_key
from arr_installer.constants import JELLYFIN_API_KEY_FILE, STACKS_DIR, VPN_CONTAINER, app_config_dir
from arr_installer.docker.compose import existing_jellyfin_port, jellyfin_url
from arr_installer.docker.registry import APP_REGISTRY, app_address, host_port
from arr_installer.models import StackState


def _read_optional_text(path: Path) -> str:
    if not path.exists():
        return ""
    return path.read_text(encoding="utf-8", errors="ignore").strip()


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
    jellyfin_port = own_jellyfin_port or host_port(state, "jellyfin")

    def link(app_id: str) -> str:
        return f"http://{primary_ip}:{host_port(state, app_id)}"

    def internal(app_id: str) -> str:
        address, port = app_address(state, "homepage", app_id, primary_ip)
        return f"http://{address}:{port}"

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
                "url": jellyfin_url(primary_ip),
                "key": jellyfin_api_key,
                "version": 2,
                "enableBlocks": True,
                "enableNowPlaying": True,
            }
        media_group.append({"Jellyfin": entry})

    for seerr in (a for a in ("seerr", "seerrng") if a in state.apps):
        entry = {
            "icon": "seerr.png",
            "href": link(seerr),
            "description": "Media Requests",
            "server": "my-docker",
            "container": seerr,
        }
        if seerr_api_key:
            entry["widget"] = {
                "type": "seerr",
                "url": internal(seerr),
                "key": seerr_api_key,
            }
        media_group.append({APP_REGISTRY[seerr].name: entry})

    if "bazarr" in state.apps:
        entry = {
            "icon": "bazarr.png",
            "href": link("bazarr"),
            "description": "Subtitles",
            "server": "my-docker",
            "container": "bazarr",
        }
        if bazarr_api_key:
            entry["widget"] = {
                "type": "bazarr",
                "url": internal("bazarr"),
                "key": bazarr_api_key,
            }
        media_group.append({"Bazarr": entry})

    # Arr Automation
    for app_id, label, icon, desc in (
        ("radarr", "Radarr", "radarr.png", "Movies"),
        ("sonarr", "Sonarr", "sonarr.png", "TV Shows"),
        ("lidarr", "Lidarr", "lidarr.png", "Music"),
        ("chaptarr", "Chaptarr", "chaptarr.png", "Books & Audiobooks"),
    ):
        if app_id in state.apps:
            entry = {
                "icon": icon,
                "href": link(app_id),
                "description": desc,
                "server": "my-docker",
                "container": app_id,
            }
            if arr_api_keys.get(app_id):
                entry["widget"] = {
                    # Homepage has no Chaptarr widget, but Chaptarr answers like Readarr
                    "type": "readarr" if app_id == "chaptarr" else app_id,
                    "url": internal(app_id),
                    "key": arr_api_keys[app_id],
                }
            arr_group.append({label: entry})

    if "prowlarr" in state.apps:
        entry = {
            "icon": "prowlarr.png",
            "href": link("prowlarr"),
            "description": "Indexers" + (" (via VPN)" if state.vpn.routes_app("prowlarr") else ""),
            "server": "my-docker",
            "container": "prowlarr",
        }
        if arr_api_keys.get("prowlarr"):
            entry["widget"] = {
                "type": "prowlarr",
                "url": internal("prowlarr"),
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
            "href": link("sabnzbd"),
            "description": "Usenet Downloader",
            "server": "my-docker",
            "container": "sabnzbd",
        }
        if sabnzbd_api_key:
            entry["widget"] = {
                "type": "sabnzbd",
                "url": internal("sabnzbd"),
                "key": sabnzbd_api_key,
            }
        dl_group.append({"SABnzbd": entry})

    if "qbittorrent" in state.apps:
        entry = {
            "icon": "qbittorrent.png",
            "href": link("qbittorrent"),
            "description": "Torrents" + (" (via Gluetun VPN)" if state.vpn.routes_app("qbittorrent") else ""),
            "server": "my-docker",
            "container": "qbittorrent",
        }
        if qbittorrent_creds and qbittorrent_creds[1]:
            entry["widget"] = {
                "type": "qbittorrent",
                "url": internal("qbittorrent"),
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
    seerr_key = read_seerr_api_key(stacks_dir, "seerrng" if "seerrng" in state.apps else "seerr")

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
        f"[cyan]http://{primary_ip}:{host_port(state, 'homepage')}[/cyan] (live widgets & Docker stats enabled)."
    )
    return hp_dir
