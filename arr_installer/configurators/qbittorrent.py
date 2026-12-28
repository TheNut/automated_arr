"""qBittorrent TRaSH Guides auto-configurator (port 8005, Auto TMM, categories & auth)."""

from __future__ import annotations

import json
from pathlib import Path

import httpx
from rich.console import Console

from arr_installer.configurators.base import wait_for_http
from arr_installer.constants import GATEWAY_DIR
from arr_installer.docker.vpn import read_gluetun_forwarded_port


def _qbt_headers(base_url: str) -> dict[str, str]:
    return {"Origin": base_url, "Referer": f"{base_url}/"}


def _try_login(
    client: httpx.Client,
    base_url: str,
    username: str,
    password: str,
) -> bool:
    resp = client.post(
        f"{base_url}/api/v2/auth/login",
        data={"username": username, "password": password},
        headers=_qbt_headers(base_url),
    )
    # qBittorrent 5.x returns 204 No Content with session cookie; 4.x returns 200 "Ok."
    if resp.status_code == 204:
        return True
    return resp.status_code == 200 and resp.text.strip().lower() == "ok."


def configure_qbittorrent(
    username: str,
    password: str,
    *,
    console: Console,
    gateway_dir: Path = GATEWAY_DIR,
    base_url: str = "http://127.0.0.1:8005",
    client: httpx.Client | None = None,
    skip_wait: bool = False,
    via_vpn: bool = False,
    vpn_port_forwarding: bool = False,
    static_listen_port: int | None = None,
    save_path: str = "/data/torrents/complete",
    incomplete_path: str = "/data/torrents/incomplete",
) -> None:
    """Configure qBittorrent per TRaSH Guides.

    The login itself comes from QBT_USER / QBT_PASS: the container applies it on every start.
    """
    if not skip_wait:
        wait_for_http(f"{base_url}/", timeout=120.0)

    own_client = client is None
    http = client or httpx.Client(timeout=15.0)
    try:
        if not _try_login(http, base_url, username, password):
            raise RuntimeError(
                "Could not log in to qBittorrent with QBT_USER / QBT_PASS from its .env, so the "
                "remaining apps were not configured. "
                "Check `docker logs qbittorrent`."
            )

        # Apply TRaSH Guides recommended preferences
        prefs: dict[str, object] = {
            "save_path": save_path,
            "temp_path_enabled": True,
            "temp_path": incomplete_path,
            "auto_tmm_enabled": True,
            "torrent_changed_tmm_enabled": True,
            "save_path_changed_tmm_enabled": True,
            "category_changed_tmm_enabled": True,
            "torrent_content_layout": "Original",
            "incomplete_files_ext": True,
            "preallocate_all": False,
        }
        if via_vpn:
            prefs["upnp"] = False
            if vpn_port_forwarding:
                # Allow Gluetun (sharing 127.0.0.1 in the same network namespace) to update listen_port
                prefs["bypass_local_auth"] = True
                prefs["random_port"] = False
                pf_port = read_gluetun_forwarded_port(gateway_dir)
                if pf_port:
                    prefs["listen_port"] = pf_port
            elif static_listen_port:
                prefs["random_port"] = False
                prefs["listen_port"] = static_listen_port

        pref_resp = http.post(
            f"{base_url}/api/v2/app/setPreferences",
            data={"json": json.dumps(prefs)},
            headers=_qbt_headers(base_url),
        )
        pref_resp.raise_for_status()

        # Upsert TRaSH categories for movies, tv, music and books
        cats_resp = http.get(
            f"{base_url}/api/v2/torrents/categories",
            headers=_qbt_headers(base_url),
        )
        cats_resp.raise_for_status()
        existing_cats = cats_resp.json() if cats_resp.content else {}

        desired_cats = {
            "movies": f"{save_path}/movies",
            "tv": f"{save_path}/tv",
            "music": f"{save_path}/music",
            "books": f"{save_path}/books",
        }
        for cat_name, cat_path in desired_cats.items():
            endpoint = (
                "/api/v2/torrents/editCategory"
                if cat_name in existing_cats
                else "/api/v2/torrents/createCategory"
            )
            cat_resp = http.post(
                f"{base_url}{endpoint}",
                data={"category": cat_name, "savePath": cat_path},
                headers=_qbt_headers(base_url),
            )
            # qBittorrent answers 409 when an existing category already has these settings
            if not (cat_name in existing_cats and cat_resp.status_code == 409):
                cat_resp.raise_for_status()

        console.print(
            "[green]✓[/green] qBittorrent configured "
            f"(port=[cyan]{base_url.rsplit(':', 1)[-1]}[/cyan], save=[cyan]{save_path}[/cyan], "
            "Auto TMM=on, categories: movies/tv/music/books"
            + f", user={username}"
            + ")."
        )
    finally:
        if own_client:
            http.close()
