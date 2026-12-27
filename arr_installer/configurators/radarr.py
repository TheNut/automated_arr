"""Radarr TRaSH Guides auto-configurator."""

from __future__ import annotations

from pathlib import Path

import httpx
from rich.console import Console

from arr_installer.configurators.arr_common import ArrApiClient
from arr_installer.configurators.base import (
    read_arr_api_key,
    wait_for_file,
    wait_for_http,
)
from arr_installer.constants import RADARR_TRASH_NAMING, STACKS_DIR, app_config_dir


def configure_radarr(
    *,
    sabnzbd_api_key: str | None,
    qbittorrent_creds: tuple[str, str] | None = None,
    qbittorrent_host: str = "qbittorrent",
    sabnzbd_host: str = "sabnzbd",
    qbittorrent_port: int = 8005,
    sabnzbd_port: int = 8080,
    admin_creds: tuple[str, str] | None = None,
    root_folder: str = "/data/media/movies",
    library_readonly: bool = False,
    console: Console,
    stacks_dir: Path = STACKS_DIR,
    base_url: str = "http://127.0.0.1:7878",
    client: httpx.Client | None = None,
    skip_wait: bool = False,
) -> str:
    """Configure Radarr root folder, TRaSH naming, hardlinks, auth, and download clients."""
    xml_path = app_config_dir("radarr", stacks_dir) / "config.xml"
    if not skip_wait:
        wait_for_file(xml_path, timeout=90.0)
        wait_for_http(f"{base_url}/ping", timeout=120.0)

    api_key = read_arr_api_key(xml_path)
    clients: dict[str, str | None] = {}
    with ArrApiClient(base_url, api_key, api_version="v3", client=client) as api:
        if admin_creds and admin_creds[1]:
            api.configure_host_auth(admin_creds[0], admin_creds[1])
        api.ensure_root_folder(root_folder)
        api.update_config_resource(
            "mediamanagement",
            {
                "copyUsingHardlinks": True,
                "downloadPropersAndRepacks": "doNotPrefer",
                "enableMediaInfo": True,
                "createEmptyMovieFolders": False,
                "deleteEmptyFolders": not library_readonly,
            },
        )
        api.update_config_resource("naming", RADARR_TRASH_NAMING)
        if sabnzbd_api_key:
            clients["SABnzbd"] = api.ensure_sabnzbd_client(
                sabnzbd_api_key,
                host=sabnzbd_host,
                port=sabnzbd_port,
                category_field="movieCategory",
                category_value="movies",
            )
        if qbittorrent_creds:
            clients["qBittorrent"] = api.ensure_qbittorrent_client(
                username=qbittorrent_creds[0],
                password=qbittorrent_creds[1],
                category_field="movieCategory",
                category_value="movies",
                host=qbittorrent_host,
                port=qbittorrent_port,
            )

    linked = [name for name, error in clients.items() if error is None]
    for name, error in clients.items():
        if error:
            console.print(
                f"[yellow]![/yellow] Radarr could not connect to {name}: {error}. "
                "Add it under Settings > Download Clients, or re-run the installer."
            )
    console.print(
        "[green]✓[/green] Radarr configured "
        f"(root=[cyan]{root_folder}[/cyan], TRaSH naming, hardlinks=on"
        + (f", clients={', '.join(linked)}" if linked else "")
        + ")."
    )
    return api_key
