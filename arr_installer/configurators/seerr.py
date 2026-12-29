"""Keep Seerr's (or its fork SeerrNG's) saved Jellyfin address in step with Jellyfin's port."""

from __future__ import annotations

import json
import time
from pathlib import Path

import httpx
from rich.console import Console

from arr_installer.constants import STACKS_DIR, app_config_dir
from arr_installer.docker.registry import APP_REGISTRY


def read_seerr_api_key(stacks_dir: Path = STACKS_DIR, app: str = "seerr") -> str:
    """Return Seerr API key only after its initial Jellyfin setup is completed."""
    settings_file = app_config_dir(app, stacks_dir) / "settings.json"
    if not settings_file.exists():
        return ""
    try:
        raw = json.loads(settings_file.read_text(encoding="utf-8"))
        if not raw.get("public", {}).get("initialized", False):
            return ""
        return str(raw.get("main", {}).get("apiKey", "")).strip()
    except (ValueError, OSError):
        return ""


def update_seerr_jellyfin_port(
    *,
    jellyfin_port: int,
    server_names: set[str],
    base_url: str,
    console: Console,
    stacks_dir: Path = STACKS_DIR,
    client: httpx.Client | None = None,
    attempts: int = 12,
    app: str = "seerr",
) -> bool:
    """Point Seerr at Jellyfin's current port. Returns True if it was changed.

    Only touches a connection that goes through this server's own address. Seerr tests the new
    address before saving it, so a failure leaves the old setting in place.
    """
    name = APP_REGISTRY[app].name
    api_key = read_seerr_api_key(stacks_dir, app)
    if not api_key:
        return False  # not connected to Jellyfin yet

    own_client = client is None
    http = client or httpx.Client(timeout=30.0)
    url = f"{base_url}/api/v1/settings/jellyfin"
    headers = {"X-Api-Key": api_key}
    try:
        resp = http.get(url, headers=headers)
        resp.raise_for_status()
        current = resp.json()
        host, old_port = str(current.get("ip", "")), current.get("port")
        if host.lower() not in server_names or str(old_port) == str(jellyfin_port):
            return False

        payload = {
            "ip": host,
            "port": jellyfin_port,
            "useSsl": bool(current.get("useSsl", False)),
            "urlBase": current.get("urlBase") or "",
        }
        external = str(current.get("externalHostname") or "")
        if external.rstrip("/").endswith(f":{old_port}"):
            payload["externalHostname"] = external.rstrip("/").removesuffix(str(old_port)) + str(
                jellyfin_port
            )

        for attempt in range(attempts):  # Jellyfin may still be starting
            resp = http.post(url, json=payload, headers=headers)
            if resp.is_success:
                console.print(
                    f"[green]✓[/green] {name} now uses Jellyfin on port [cyan]{jellyfin_port}[/cyan] "
                    f"(was {old_port})."
                )
                return True
            if attempt < attempts - 1:
                time.sleep(5)
        reason = f"HTTP {resp.status_code}"
    except (httpx.HTTPError, ValueError) as exc:
        reason = type(exc).__name__
    finally:
        if own_client:
            http.close()
    console.print(
        f"[yellow]![/yellow] Could not update Jellyfin's address in {name} ({reason}). "
        f"Set the port to {jellyfin_port} under Settings > Jellyfin in {name}."
    )
    return False
