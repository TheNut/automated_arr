"""Chaptarr auto-configurator (ebooks and audiobooks, hardlinks).

Chaptarr is a Readarr fork that keeps ebooks and audiobooks apart: each has its own root folder,
quality profile and naming. It is beta software, so a setting it rejects is reported and skipped
instead of stopping the installer.
"""

from __future__ import annotations

from collections.abc import Callable
from pathlib import Path
from typing import Any

import httpx
from rich.console import Console

from arr_installer.configurators.arr_common import ArrApiClient, _validation_message
from arr_installer.configurators.base import (
    read_arr_api_key,
    wait_for_file,
    wait_for_http,
)
from arr_installer.constants import STACKS_DIR, app_config_dir

# media type -> number used for root folders and profiles
_TYPE_IDS = {"audiobook": 1, "ebook": 2}


def _is_type(profile: dict[str, Any], media: str) -> bool:
    return str(profile.get("profileType")).lower() in (media, str(_TYPE_IDS[media]))


def _profile_ids(api: ArrApiClient, media: str) -> tuple[int, int]:
    """Return the (quality, metadata) profile IDs to use for ebooks or audiobooks."""
    quality = next((p for p in api.get("qualityprofile") if _is_type(p, media)), None)
    usable = [p for p in api.get("metadataprofile") if p.get("name") != "None"]
    # Profiles of type 0 work for both
    metadata = next((p for p in usable if _is_type(p, media)), None) or next(
        (p for p in usable if str(p.get("profileType", 0)).lower() in ("0", "general")), None
    )
    if quality is None or metadata is None:
        raise RuntimeError(f"no {media} profile found")
    return quality["id"], metadata["id"]


def _ensure_root_folder(api: ArrApiClient, media: str, path: str) -> None:
    if any(str(f.get("path", "")).rstrip("/") == path for f in api.get("rootfolder")):
        return
    quality_id, metadata_id = _profile_ids(api, media)
    # Monitoring is left out on purpose: Chaptarr then adds authors it finds in the folder
    # without marking any of their other books as wanted.
    api.post(
        "rootfolder",
        {
            "name": f"{media.capitalize()}s",
            "path": path,
            "folderType": _TYPE_IDS[media],
            f"{media}QualityProfileId": quality_id,
            f"{media}MetadataProfileId": metadata_id,
        },
    )


def _turn_off_upgrades(api: ArrApiClient) -> None:
    for media in _TYPE_IDS:
        # Fetched one by one, because the full list includes entries Chaptarr refuses to save
        profile = api.get(f"qualityprofile/{_profile_ids(api, media)[0]}")
        if profile.get("upgradeAllowed"):
            api.put(f"qualityprofile/{profile['id']}", {**profile, "upgradeAllowed": False})


def configure_chaptarr(
    *,
    sabnzbd_api_key: str | None,
    qbittorrent_creds: tuple[str, str] | None = None,
    qbittorrent_host: str = "qbittorrent",
    sabnzbd_host: str = "sabnzbd",
    qbittorrent_port: int = 8005,
    sabnzbd_port: int = 8080,
    admin_creds: tuple[str, str] | None = None,
    books_folder: str = "/data/media/books",
    audiobooks_folder: str = "/data/media/audiobooks",
    library_readonly: bool = False,
    console: Console,
    stacks_dir: Path = STACKS_DIR,
    base_url: str = "http://127.0.0.1:8789",
    client: httpx.Client | None = None,
    skip_wait: bool = False,
) -> str:
    """Configure Chaptarr's login, root folders, naming, hardlinks and download clients."""
    xml_path = app_config_dir("chaptarr", stacks_dir) / "config.xml"
    if not skip_wait:
        wait_for_file(xml_path, timeout=90.0)
        wait_for_http(f"{base_url}/ping", timeout=180.0)

    api_key = read_arr_api_key(xml_path)
    login = admin_creds if admin_creds and admin_creds[1] else None
    problems: list[str] = []

    def step(label: str, action: Callable[[], Any]) -> None:
        try:
            error = action()
        except httpx.HTTPStatusError as exc:
            error = _validation_message(exc.response)
        except (httpx.HTTPError, RuntimeError, ValueError, KeyError) as exc:
            error = str(exc) or type(exc).__name__
        if isinstance(error, str):
            problems.append(f"{label}: {error}")

    if login:
        with ArrApiClient(base_url, api_key, api_version="v1", client=client) as api:
            step("Web login", lambda: api.configure_host_auth(*login))
        # Chaptarr replaces its API key the first time a login is set
        api_key = read_arr_api_key(xml_path)

    with ArrApiClient(base_url, api_key, api_version="v1", client=client) as api:
        # Set before the folders are added, because adding one starts a scan
        step(
            "Hardlink settings",
            lambda: api.update_config_resource(
                "mediamanagement",
                {
                    "copyUsingHardlinks": True,
                    "downloadPropersAndRepacks": "doNotPrefer",
                    "createEmptyAuthorFolders": False,
                    "createEmptyEbookAuthorFolders": False,
                    "deleteEmptyFolders": not library_readonly,
                },
            ),
        )
        # Chaptarr's own folder and file formats suit Audiobookshelf, so they are kept
        step(
            "Naming",
            lambda: api.update_config_resource(
                "naming", {"renameBooks": True, "ebookRenameBooks": True}
            ),
        )
        if library_readonly:
            step("Turning off quality upgrades", lambda: _turn_off_upgrades(api))
        step(f"Ebook folder {books_folder}", lambda: _ensure_root_folder(api, "ebook", books_folder))
        step(
            f"Audiobook folder {audiobooks_folder}",
            lambda: _ensure_root_folder(api, "audiobook", audiobooks_folder),
        )
        if sabnzbd_api_key:
            step(
                "SABnzbd",
                lambda: api.ensure_sabnzbd_client(
                    sabnzbd_api_key,
                    host=sabnzbd_host,
                    port=sabnzbd_port,
                    category_field="musicCategory",  # the name Chaptarr still uses internally
                    category_value="books",
                ),
            )
        if qbittorrent_creds:
            step(
                "qBittorrent",
                lambda: api.ensure_qbittorrent_client(
                    username=qbittorrent_creds[0],
                    password=qbittorrent_creds[1],
                    category_field="musicCategory",
                    category_value="books",
                    host=qbittorrent_host,
                    port=qbittorrent_port,
                ),
            )

    for problem in problems:
        console.print(f"[yellow]![/yellow] Chaptarr didn't accept a setting. {problem}")
    if problems:
        console.print("  Set these in Chaptarr under Settings, or re-run the installer.")
    else:
        console.print(
            f"[green]✓[/green] Chaptarr configured (ebooks=[cyan]{books_folder}[/cyan], "
            f"audiobooks=[cyan]{audiobooks_folder}[/cyan], hardlinks=on)."
        )
    return api_key
