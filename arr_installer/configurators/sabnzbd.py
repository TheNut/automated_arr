"""SABnzbd TRaSH Guides auto-configurator."""

from __future__ import annotations

from pathlib import Path

import httpx
from rich.console import Console

from arr_installer.configurators.base import (
    read_sabnzbd_api_key,
    wait_for_file,
    wait_for_http,
)
from arr_installer.constants import SABNZBD_UNWANTED_EXTENSIONS, STACKS_DIR, VPN_CONTAINER, app_config_dir
from arr_installer.models import RuntimeSecrets, StackState


def configure_sabnzbd(
    state: StackState,
    secrets: RuntimeSecrets,
    *,
    hostname: str,
    primary_ip: str,
    console: Console,
    stacks_dir: Path = STACKS_DIR,
    base_url: str = "http://127.0.0.1:8080",
    client: httpx.Client | None = None,
    skip_wait: bool = False,
) -> str:
    """Configure SABnzbd per TRaSH Guides and return its API key."""
    ini_path = app_config_dir("sabnzbd", stacks_dir) / "sabnzbd.ini"
    if not skip_wait:
        wait_for_file(ini_path, timeout=90.0)
        wait_for_http(f"{base_url}/api?mode=version&output=json", timeout=90.0)

    api_key = read_sabnzbd_api_key(ini_path)

    whitelist_hosts = sorted(
        {
            "sabnzbd",
            VPN_CONTAINER,
            "localhost",
            "127.0.0.1",
            hostname,
            primary_ip,
        }
        - {""}
    )

    misc_settings: dict[str, str] = {
        "download_dir": state.storage.sabnzbd_download_dir_container,
        "complete_dir": "/data/usenet/complete",
        "permissions": "775",
        "direct_unpack": "1",
        "deobfuscate_final_filenames": "1",
        "ignore_samples": "1",
        "pause_on_post_processing": "0",
        "unwanted_extensions": ", ".join(SABNZBD_UNWANTED_EXTENSIONS),
        "action_on_unwanted_extensions": "2",
        "host_whitelist": ", ".join(whitelist_hosts),
    }
    if secrets.admin_password:
        misc_settings["username"] = secrets.admin_username or "admin"
        misc_settings["password"] = secrets.admin_password

    categories = [
        ("movies", "/data/usenet/complete/movies"),
        ("tv", "/data/usenet/complete/tv"),
        ("music", "/data/usenet/complete/music"),
        ("books", "/data/usenet/complete/books"),
    ]

    own_client = client is None
    http = client or httpx.Client(timeout=15.0)
    try:
        for keyword, value in misc_settings.items():
            resp = http.get(
                f"{base_url}/api",
                params={
                    "mode": "set_config",
                    "section": "misc",
                    "keyword": keyword,
                    "value": value,
                    "apikey": api_key,
                    "output": "json",
                },
            )
            resp.raise_for_status()

        for cat_name, cat_dir in categories:
            resp = http.get(
                f"{base_url}/api",
                params={
                    "mode": "set_config",
                    "section": "categories",
                    "keyword": cat_name,
                    "name": cat_name,
                    "dir": cat_dir,
                    "pp": "",
                    "script": "Default",
                    "priority": "-100",
                    "apikey": api_key,
                    "output": "json",
                },
            )
            resp.raise_for_status()

        # Optionally configure user's Usenet provider if supplied in wizard
        if secrets.usenet_host:
            resp = http.get(
                f"{base_url}/api",
                params={
                    "mode": "set_config",
                    "section": "servers",
                    "keyword": secrets.usenet_host,
                    "name": secrets.usenet_host,
                    "displayname": secrets.usenet_host,
                    "host": secrets.usenet_host,
                    "port": str(secrets.usenet_port),
                    "ssl": "1" if secrets.usenet_ssl else "0",
                    "username": secrets.usenet_username,
                    "password": secrets.usenet_password,
                    "connections": str(secrets.usenet_connections),
                    "enable": "1",
                    "apikey": api_key,
                    "output": "json",
                },
            )
            resp.raise_for_status()

        console.print(
            "[green]✓[/green] SABnzbd configured "
            f"(incomplete=[cyan]{state.storage.sabnzbd_download_dir_container}[/cyan], "
            "complete=[cyan]/data/usenet/complete[/cyan], categories: movies/tv/music/books"
            + (f", server=[cyan]{secrets.usenet_host}[/cyan]" if secrets.usenet_host else "")
            + ")."
        )
        return api_key
    finally:
        if own_client:
            http.close()
