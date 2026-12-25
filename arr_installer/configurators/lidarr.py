"""Lidarr auto-configurator (TRaSH folder structure & hardlinks)."""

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
from arr_installer.constants import CONFIG_DIR, LIDARR_TRASH_NAMING


def configure_lidarr(
    *,
    sabnzbd_api_key: str | None,
    qbittorrent_creds: tuple[str, str] | None = None,
    qbittorrent_host: str = "qbittorrent",
    sabnzbd_host: str = "sabnzbd",
    admin_creds: tuple[str, str] | None = None,
    console: Console,
    config_dir: Path = CONFIG_DIR,
    base_url: str = "http://127.0.0.1:8686",
    client: httpx.Client | None = None,
    skip_wait: bool = False,
) -> str:
    """Configure Lidarr root folder, naming, hardlinks, auth, and download clients."""
    xml_path = config_dir / "lidarr" / "config.xml"
    if not skip_wait:
        wait_for_file(xml_path, timeout=90.0)
        wait_for_http(f"{base_url}/ping", timeout=120.0)

    api_key = read_arr_api_key(xml_path)
    linked: list[str] = []
    with ArrApiClient(base_url, api_key, api_version="v1", client=client) as api:
        if admin_creds and admin_creds[1]:
            api.configure_host_auth(admin_creds[0], admin_creds[1])
        api.ensure_root_folder("/data/media/music", is_lidarr=True)
        api.update_config_resource(
            "mediamanagement",
            {
                "copyUsingHardlinks": True,
                "downloadPropersAndRepacks": "doNotPrefer",
                "createEmptyArtistFolders": False,
                "deleteEmptyFolders": True,
            },
        )
        api.update_config_resource("naming", LIDARR_TRASH_NAMING)
        if sabnzbd_api_key:
            api.ensure_sabnzbd_client(
                sabnzbd_api_key,
                host=sabnzbd_host,
                category_field="musicCategory",
                category_value="music",
            )
            linked.append("SABnzbd")
        if qbittorrent_creds:
            api.ensure_qbittorrent_client(
                username=qbittorrent_creds[0],
                password=qbittorrent_creds[1],
                category_field="musicCategory",
                category_value="music",
                host=qbittorrent_host,
            )
            linked.append("qBittorrent")

    console.print(
        "[green]✓[/green] Lidarr configured "
        "(root=[cyan]/data/media/music[/cyan], Jellyfin naming, hardlinks=on"
        + (f", clients={', '.join(linked)}" if linked else "")
        + ")."
    )
    return api_key
