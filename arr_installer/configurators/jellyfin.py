"""Jellyfin startup wizard, persistent API key, password sync & media library auto-configurator."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
from rich.console import Console

from arr_installer.configurators.base import wait_for_http
from arr_installer.constants import JELLYFIN_API_KEY_FILE
from arr_installer.models import RuntimeSecrets, StackState

_EMBY_AUTH_BASE = (
    'MediaBrowser Client="arr-installer", Device="UbuntuServer", '
    'DeviceId="arr-installer-01", Version="1.0.0"'
)
_API_KEY_APP_NAME = "arr-installer"


def _auth_header(token: str | None = None) -> dict[str, str]:
    if token:
        return {"Authorization": f'{_EMBY_AUTH_BASE}, Token="{token}"'}
    return {"Authorization": _EMBY_AUTH_BASE}


def _desired_libraries(state: StackState) -> list[tuple[str, str, str]]:
    """Return list of (LibraryName, CollectionType, ContainerPath) for enabled apps."""
    apps, storage = state.apps, state.storage
    libs: list[tuple[str, str, str]] = []
    if "radarr" in apps:
        libs.append(("Movies", "movies", f"/data/{storage.movies_dir}"))
    if "sonarr" in apps:
        libs.append(("TV Shows", "tvshows", f"/data/{storage.tv_dir}"))
    if "lidarr" in apps:
        libs.append(("Music", "music", f"/data/{storage.music_dir}"))
    # If Jellyfin was installed standalone without *arr apps, still add Movies & TV
    if not libs:
        libs.extend(
            [
                ("Movies", "movies", f"/data/{storage.movies_dir}"),
                ("TV Shows", "tvshows", f"/data/{storage.tv_dir}"),
            ]
        )
    return libs


def _save_api_key(key: str, path: Path) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    try:
        path.parent.chmod(0o700)
    except PermissionError:
        pass
    tmp = path.with_suffix(".tmp")
    tmp.write_text(key.strip() + "\n", encoding="utf-8")
    try:
        tmp.chmod(0o600)
    except PermissionError:
        pass
    tmp.replace(path)
    try:
        path.chmod(0o600)
    except PermissionError:
        pass


def _load_api_key(path: Path) -> str | None:
    if not path.exists():
        return None
    val = path.read_text(encoding="utf-8").strip()
    return val or None


def _ensure_persistent_api_key(
    http: httpx.Client,
    base_url: str,
    session_headers: dict[str, str],
    api_key_file: Path,
) -> str | None:
    """Create (or reuse) a dedicated Jellyfin API key and persist it root-only (0600)."""
    keys_resp = http.get(f"{base_url}/Auth/Keys", headers=session_headers)
    if keys_resp.status_code != 200:
        return None
    items: list[dict[str, Any]] = keys_resp.json().get("Items", [])
    existing = next((k for k in items if k.get("AppName") == _API_KEY_APP_NAME), None)

    if existing is None:
        create_resp = http.post(
            f"{base_url}/Auth/Keys",
            params={"app": _API_KEY_APP_NAME},
            headers=session_headers,
        )
        if create_resp.status_code not in (200, 204):
            return None
        keys_resp = http.get(f"{base_url}/Auth/Keys", headers=session_headers)
        if keys_resp.status_code != 200:
            return None
        items = keys_resp.json().get("Items", [])
        existing = next((k for k in items if k.get("AppName") == _API_KEY_APP_NAME), None)

    if existing and existing.get("AccessToken"):
        token = str(existing["AccessToken"])
        _save_api_key(token, api_key_file)
        return token
    return None


def _update_password_with_api_key(
    http: httpx.Client,
    base_url: str,
    headers: dict[str, str],
    username: str,
    new_password: str,
) -> bool:
    """Update the matching (or primary admin) Jellyfin user's password via API key."""
    users_resp = http.get(f"{base_url}/Users", headers=headers)
    if users_resp.status_code != 200:
        return False
    users: list[dict[str, Any]] = users_resp.json()
    if not users:
        return False

    target = next(
        (u for u in users if str(u.get("Name", "")).lower() == username.lower()),
        None,
    )
    if target is None:
        target = next(
            (u for u in users if u.get("Policy", {}).get("IsAdministrator")),
            users[0],
        )

    uid = target["Id"]
    pw_resp = http.post(
        f"{base_url}/Users/Password",
        params={"userId": uid},
        headers=headers,
        json={"NewPw": new_password},
    )
    return pw_resp.status_code in (200, 204)


def configure_jellyfin(
    state: StackState,
    secrets: RuntimeSecrets,
    *,
    console: Console,
    base_url: str = "http://127.0.0.1:8096",
    api_key_file: Path = JELLYFIN_API_KEY_FILE,
    client: httpx.Client | None = None,
    skip_wait: bool = False,
) -> bool:
    """Complete Jellyfin wizard, sync password via API key, and register TRaSH libraries."""
    if not skip_wait:
        wait_for_http(f"{base_url}/health", timeout=120.0)

    own_client = client is None
    http = client or httpx.Client(timeout=20.0)
    try:
        info_resp = http.get(f"{base_url}/System/Info/Public")
        info_resp.raise_for_status()
        public_info: dict[str, Any] = info_resp.json()
        wizard_done = bool(public_info.get("StartupWizardCompleted", False))

        jf_user = secrets.effective_jellyfin_username
        jf_pass = secrets.effective_jellyfin_password
        password_updated = False

        if not wizard_done:
            if not jf_pass:
                console.print(
                    "[yellow]![/yellow] Jellyfin initial password not provided; "
                    "complete the Jellyfin wizard in the web UI."
                )
                return False

            http.post(
                f"{base_url}/Startup/Configuration",
                json={
                    "UICulture": "en-US",
                    "MetadataCountryCode": "US",
                    "PreferredMetadataLanguage": "en",
                },
            ).raise_for_status()

            # Trigger initial user bootstrap required by Jellyfin 10.9+
            http.get(f"{base_url}/Startup/FirstUser")

            http.post(
                f"{base_url}/Startup/User",
                json={
                    "Name": jf_user,
                    "Password": jf_pass,
                },
            ).raise_for_status()

            http.post(
                f"{base_url}/Startup/RemoteAccess",
                json={
                    "EnableRemoteAccess": True,
                    "EnableAutomaticPortMapping": False,
                },
            ).raise_for_status()

            http.post(f"{base_url}/Startup/Complete").raise_for_status()

        # Acquire admin auth headers: prefer persistent API key (works across password changes)
        headers: dict[str, str] | None = None
        saved_key = _load_api_key(api_key_file)
        if saved_key:
            candidate = _auth_header(saved_key)
            check = http.get(f"{base_url}/Users", headers=candidate)
            if check.status_code == 200:
                headers = candidate
                if wizard_done and jf_pass:
                    password_updated = _update_password_with_api_key(
                        http, base_url, headers, jf_user, jf_pass
                    )

        if headers is None:
            if not jf_pass:
                console.print(
                    "[green]✓[/green] Jellyfin already initialized (preserving existing config)."
                )
                return True

            auth_resp = http.post(
                f"{base_url}/Users/AuthenticateByName",
                headers=_auth_header(),
                json={
                    "Username": jf_user,
                    "Pw": jf_pass,
                },
            )
            if auth_resp.status_code != 200:
                console.print(
                    "[yellow]![/yellow] Jellyfin already initialized with different credentials; "
                    "update password in Jellyfin Dashboard → Users."
                )
                return False

            token = auth_resp.json()["AccessToken"]
            headers = _auth_header(token)
            # Save a persistent API key so future re-runs can change passwords & add libraries
            _ensure_persistent_api_key(http, base_url, headers, api_key_file)

        vf_resp = http.get(f"{base_url}/Library/VirtualFolders", headers=headers)
        vf_resp.raise_for_status()
        existing_paths: set[str] = set()
        for folder in vf_resp.json():
            for loc in folder.get("Locations", []):
                existing_paths.add(str(loc).rstrip("/"))

        added: list[str] = []
        for lib_name, col_type, lib_path in _desired_libraries(state):
            if lib_path.rstrip("/") in existing_paths:
                continue
            add_resp = http.post(
                f"{base_url}/Library/VirtualFolders",
                headers=headers,
                params={
                    "name": lib_name,
                    "collectionType": col_type,
                    "refreshLibrary": "false",
                },
                json={
                    "LibraryOptions": {
                        "PathInfos": [{"Path": lib_path}],
                        "EnableRealtimeMonitor": True,
                    }
                },
            )
            add_resp.raise_for_status()
            added.append(lib_name)

        http.post(f"{base_url}/Library/Refresh", headers=headers)

        notes: list[str] = []
        if password_updated:
            notes.append("password updated")
        if added:
            notes.append(f"libraries added: {', '.join(added)}")
        else:
            notes.append("libraries verified")
        console.print(f"[green]✓[/green] Jellyfin configured ({'; '.join(notes)}).")
        return True
    finally:
        if own_client:
            http.close()
