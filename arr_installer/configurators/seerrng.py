"""Connect SeerrNG to the apps this installer manages.

SeerrNG is a Seerr fork that also takes music, ebook and audiobook requests. Its settings can only
be changed once an administrator exists, so nothing happens until the first sign-in is done.
Connections the user added are never changed.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
from rich.console import Console

from arr_installer.configurators.arr_common import _validation_message
from arr_installer.configurators.audiobookshelf import AbsSession, Audiobookshelf
from arr_installer.configurators.seerr import read_seerr_api_key
from arr_installer.constants import STACKS_DIR
from arr_installer.docker.registry import app_address, host_port
from arr_installer.models import StackState

# Quality profiles created by Recyclarr, in the order they are preferred
_PROFILES = {
    "radarr": {"uhd_4k": ("UHD Bluray + WEB",), "": ("HD Bluray + WEB",)},
    "sonarr": {"uhd_4k": ("WEB-2160p",), "": ("WEB-1080p",)},
}


@dataclass
class _Service:
    app: str
    endpoint: str
    name: str
    folder: str
    extra: dict[str, Any] = field(default_factory=dict)


def _services(state: StackState) -> list[_Service]:
    storage = state.storage
    return [
        _Service("radarr", "radarr", "Radarr", storage.movies_dir, {"minimumAvailability": "released"}),
        _Service(
            "sonarr",
            "sonarr",
            "Sonarr",
            storage.tv_dir,
            {
                "seriesType": "standard",
                "animeSeriesType": "anime",
                "animeTags": [],
                "enableSeasonFolders": True,
                "monitorNewItems": "all",
            },
        ),
        _Service("lidarr", "lidarr", "Lidarr", storage.music_dir),
        # One Chaptarr handles both, but SeerrNG wants a connection for each
        _Service("chaptarr", "readarr", "Chaptarr ebooks", storage.books_dir, {"serviceType": "ebook"}),
        _Service(
            "chaptarr", "readarr", "Chaptarr audiobooks", storage.audiobooks_dir, {"serviceType": "audiobook"}
        ),
    ]


def _first(items: list[dict[str, Any]], what: str, preferred: tuple[str, ...] = ()) -> dict[str, Any]:
    usable = [i for i in items if i.get("name") != "None"]
    for name in preferred:
        if match := next((i for i in usable if i.get("name") == name), None):
            return match
    if not usable:
        raise RuntimeError(f"it has no {what} yet")
    return usable[0]


class _Api:
    def __init__(self, base_url: str, api_key: str, client: httpx.Client) -> None:
        self.base, self.http = f"{base_url}/api/v1/", client
        self.headers = {"X-Api-Key": api_key}

    def __call__(self, method: str, path: str, body: Any = None) -> Any:
        # Without a body, SeerrNG still expects valid JSON on changes
        kwargs = {} if method == "GET" else {"json": {} if body is None else body}
        resp = self.http.request(method, self.base + path, headers=self.headers, **kwargs)
        resp.raise_for_status()
        return resp.json() if resp.content else None


def _connect(
    api: _Api,
    service: _Service,
    current: list[dict[str, Any]],
    *,
    address: tuple[str, int],
    lan_url: str,
    lan_ip: str,
    api_key: str,
    preset: str,
) -> bool:
    """Add or refresh one connection. Returns True if something changed."""
    host, port = address
    kind = service.extra.get("serviceType")
    same_kind = [c for c in current if c.get("serviceType") == kind]
    ours = next((c for c in same_kind if c.get("name") == service.name), None)
    if ours:
        wanted = {"hostname": host, "port": port}
        # A link the user replaced, for example with a domain name, is kept
        if str(ours.get("externalUrl") or "").startswith(f"http://{lan_ip}:"):
            wanted["externalUrl"] = lan_url
        if all(ours.get(k) == v for k, v in wanted.items()):
            return False
        body = {k: v for k, v in ours.items() if k != "id"}  # SeerrNG refuses the ID in the body
        api("PUT", f"settings/{service.endpoint}/{ours['id']}", {**body, **wanted, "apiKey": api_key})
        return True
    if any((c.get("hostname"), c.get("port")) in ((host, port), (lan_ip, port)) for c in same_kind):
        return False  # already added by the user

    connection = {"hostname": host, "port": port, "apiKey": api_key, "useSsl": False, "baseUrl": ""}
    if kind:
        connection["serviceType"] = kind
    found = api("POST", f"settings/{service.endpoint}/test", connection)
    directory = f"/data/{service.folder}"
    if directory not in {str(f.get("path", "")).rstrip("/") for f in found.get("rootFolders", [])}:
        raise RuntimeError(f"its folder {directory} isn't set up yet")
    choices = _PROFILES.get(service.app, {})
    profile = _first(found.get("profiles", []), "quality profile", choices.get(preset) or choices.get("", ()))
    body = {
        **connection,
        **service.extra,
        "name": service.name,
        "activeProfileId": profile["id"],
        "activeProfileName": profile["name"],
        "activeDirectory": directory,
        "tags": [],
        "overrideRule": [],
        "is4k": False,
        "isDefault": not any(c.get("isDefault") and not c.get("is4k") for c in same_kind),
        "externalUrl": lan_url,
        "syncEnabled": True,
        "preventSearch": False,
        "tagRequests": False,
    }
    if "metadataProfiles" in found:
        metadata = _first(found["metadataProfiles"], "metadata profile")
        body |= {"activeMetadataProfileId": metadata["id"], "activeMetadataProfileName": metadata["name"]}
    api("POST", f"settings/{service.endpoint}", body)
    return True


def _connect_audiobookshelf(
    api: _Api,
    server: Audiobookshelf,
    *,
    lan_ip: str,
    folder: str,
    login: tuple[str, str] | None,
    client: httpx.Client,
) -> bool:
    """Let SeerrNG see which audiobooks are already there. Returns True if it was added."""
    if api("GET", "settings/audiobookshelf"):
        return False
    if not login or not login[1]:
        raise RuntimeError("re-run the installer and choose to set the Web UI login")
    with AbsSession(server, lan_ip, login, client) as session:
        inside = server.inside_path(folder)
        found = session.library_for(inside) if inside else None
        if not found:
            raise RuntimeError(f"none of its libraries include {inside or folder}")
        library = found[0]
        api(
            "PUT",
            "settings/audiobookshelf",
            {
                "name": "Audiobookshelf",
                "hostname": lan_ip,
                "port": server.port,
                "useSsl": False,
                "apiKey": session.create_key("SeerrNG"),
                "libraryId": library["id"],
                "libraryName": library["name"],
                "externalUrl": f"http://{lan_ip}:{server.port}",
                "syncEnabled": True,
            },
        )
        session.keep_key()
    return True


def connect_seerrng(
    state: StackState,
    *,
    arr_api_keys: dict[str, str],
    lan_ip: str,
    base_url: str,
    console: Console,
    abs_server: Audiobookshelf | None = None,
    login: tuple[str, str] | None = None,
    stacks_dir: Path = STACKS_DIR,
    client: httpx.Client | None = None,
    abs_client: httpx.Client | None = None,
) -> bool:
    """Connect SeerrNG to every managed app. Returns False if its first sign-in isn't done."""
    key = read_seerr_api_key(stacks_dir, "seerrng")
    if not key:
        console.print(
            "[yellow]![/yellow] SeerrNG isn't connected to your apps yet. Finish its setup page "
            f"([cyan]http://{lan_ip}:{host_port(state, 'seerrng')}[/cyan]), skipping the services step, "
            "then re-run the installer."
        )
        return False

    own_client = client is None
    # Chaptarr can take a while to answer SeerrNG's connection test
    http = client or httpx.Client(timeout=90.0)
    abs_http = abs_client or http
    api = _Api(base_url, key, http)
    connected: list[str] = []
    scans: list[str] = []

    def attempt(name: str, action: Any) -> bool:
        try:
            changed = action()
        except httpx.HTTPStatusError as exc:
            error = _validation_message(exc.response)
        except (httpx.HTTPError, RuntimeError, ValueError, KeyError) as exc:
            error = str(exc) or type(exc).__name__
        else:
            connected.append(name)
            return bool(changed)
        console.print(f"[yellow]![/yellow] SeerrNG was not connected to {name}: {error}")
        return False

    try:
        for service in _services(state):
            if service.app not in arr_api_keys:
                continue

            def connect(service: _Service = service) -> bool:
                return _connect(
                    api,
                    service,
                    api("GET", f"settings/{service.endpoint}") or [],
                    address=app_address(state, "seerrng", service.app, lan_ip),
                    lan_url=f"http://{lan_ip}:{host_port(state, service.app)}",
                    lan_ip=lan_ip,
                    api_key=arr_api_keys[service.app],
                    preset=state.recyclarr_preset if "recyclarr" in state.apps else "",
                )

            if attempt(service.name, connect):
                scans.append(f"{service.endpoint}-scan")
        if abs_server and "chaptarr" in arr_api_keys:
            attempt(
                "Audiobookshelf",
                lambda: _connect_audiobookshelf(
                    api,
                    abs_server,
                    lan_ip=lan_ip,
                    folder=f"{state.storage.media_root.rstrip('/')}/{state.storage.audiobooks_dir}",
                    login=login,
                    client=abs_http,
                ),
            )
        for job in dict.fromkeys(scans):  # otherwise existing titles only appear after a nightly scan
            try:
                api("POST", f"settings/jobs/{job}/run")
            except httpx.HTTPError:
                pass
    finally:
        if own_client:
            http.close()
    if connected:
        console.print(f"[green]✓[/green] SeerrNG connected to {', '.join(connected)}.")
    return True
