"""Bazarr subtitle manager auto-configurator (links Radarr, Sonarr & unified auth)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
import yaml
from rich.console import Console

from arr_installer.configurators.base import wait_for_file, wait_for_http
from arr_installer.constants import STACKS_DIR, app_config_dir


def read_bazarr_api_key(config_yaml: Path) -> str:
    """Extract `auth.apikey` from Bazarr's `config/config.yaml`."""
    raw = yaml.safe_load(config_yaml.read_text(encoding="utf-8")) or {}
    auth = raw.get("auth") or {}
    key = str(auth.get("apikey", "")).strip()
    if not key:
        raise ValueError(f"Could not find auth.apikey in {config_yaml}")
    return key


def allowed_host_header(config_yaml: Path) -> dict[str, str]:
    """Return the Host header to send if Bazarr only answers to a list of host names.

    Bazarr answers 400 to any other name, including the 127.0.0.1 this script connects to.
    The list itself is left as the user set it.
    """
    general = (yaml.safe_load(config_yaml.read_text(encoding="utf-8")) or {}).get("general") or {}
    names = [str(n).strip().lstrip(".") for n in general.get("allowed_hosts") or []]
    names = [n for n in names if n]
    if not names or "*" in names or "127.0.0.1" in names:
        return {}
    return {"Host": names[0]}


def configure_bazarr(
    *,
    radarr_api_key: str | None = None,
    sonarr_api_key: str | None = None,
    radarr_host: str = "radarr",
    sonarr_host: str = "sonarr",
    radarr_port: int = 7878,
    sonarr_port: int = 8989,
    admin_creds: tuple[str, str] | None = None,
    console: Console,
    stacks_dir: Path = STACKS_DIR,
    base_url: str = "http://127.0.0.1:6767",
    client: httpx.Client | None = None,
    skip_wait: bool = False,
) -> str:
    """Configure Bazarr to connect to Radarr/Sonarr and apply unified Web UI auth."""
    cfg_path = app_config_dir("bazarr", stacks_dir) / "config" / "config.yaml"
    if not skip_wait:
        wait_for_file(cfg_path, timeout=90.0)
        wait_for_http(f"{base_url}/", timeout=120.0)

    api_key = read_bazarr_api_key(cfg_path)
    headers = {"X-API-KEY": api_key, **allowed_host_header(cfg_path)}

    form: dict[str, Any] = {}
    linked: list[str] = []

    if radarr_api_key:
        form.update(
            {
                "settings-general-use_radarr": "true",
                "settings-radarr-ip": radarr_host,
                "settings-radarr-port": str(radarr_port),
                "settings-radarr-base_url": "",
                "settings-radarr-ssl": "false",
                "settings-radarr-apikey": radarr_api_key,
            }
        )
        linked.append("Radarr")

    if sonarr_api_key:
        form.update(
            {
                "settings-general-use_sonarr": "true",
                "settings-sonarr-ip": sonarr_host,
                "settings-sonarr-port": str(sonarr_port),
                "settings-sonarr-base_url": "",
                "settings-sonarr-ssl": "false",
                "settings-sonarr-apikey": sonarr_api_key,
            }
        )
        linked.append("Sonarr")

    if admin_creds and admin_creds[1]:
        form.update(
            {
                "settings-auth-type": "form",
                "settings-auth-username": admin_creds[0],
                "settings-auth-password": admin_creds[1],
            }
        )

    own_client = client is None
    http = client or httpx.Client(timeout=60.0)
    try:
        if form:
            try:
                resp = http.post(f"{base_url}/api/system/settings", headers=headers, data=form)
                error = f"HTTP {resp.status_code}: {resp.text.strip()[:200]}" if resp.is_error else ""
            except httpx.HTTPError as exc:
                error = str(exc) or type(exc).__name__
            if error:
                console.print(
                    f"[yellow]![/yellow] Bazarr didn't accept its settings ({error}). Connect Radarr and "
                    "Sonarr in Bazarr's own settings, or re-run the installer."
                )
                return api_key
    finally:
        if own_client:
            http.close()

    console.print(
        "[green]✓[/green] Bazarr configured"
        + (f" (linked: {', '.join(linked)})." if linked else ".")
    )
    return api_key
