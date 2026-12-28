"""Prowlarr auto-configurator: syncs Radarr, Sonarr, Lidarr and Chaptarr automatically."""

from __future__ import annotations

from pathlib import Path
from typing import Any

import httpx
from rich.console import Console

from arr_installer.configurators.arr_common import ArrApiClient
from arr_installer.configurators.base import (
    read_arr_api_key,
    wait_for_file,
    wait_for_http,
)
from arr_installer.constants import STACKS_DIR, app_config_dir
from arr_installer.models import IndexerSpec

_PROWLARR_APP_SPECS: dict[str, tuple[str, str, int]] = {
    # app_id -> (implementation_name, display_name, port)
    "radarr": ("Radarr", "Radarr", 7878),
    "sonarr": ("Sonarr", "Sonarr", 8989),
    "lidarr": ("Lidarr", "Lidarr", 8686),
    # Chaptarr is a Readarr fork, and Prowlarr has no entry of its own for it
    "chaptarr": ("Readarr", "Chaptarr", 8789),
}


def _is_app(entry: dict[str, Any], app_id: str) -> bool:
    """True if a Prowlarr application entry belongs to `app_id`."""
    impl_name, display_name, _ = _PROWLARR_APP_SPECS[app_id]
    if entry.get("implementation") != impl_name:
        return False
    # A real Readarr may be set up as well, so Chaptarr is also recognised by name
    return app_id != "chaptarr" or str(entry.get("name", "")).lower() == display_name.lower()


def _extract_prowlarr_error(resp: httpx.Response) -> str:
    """Extract human-readable validation error(s) from a Prowlarr 400 response."""
    try:
        data = resp.json()
        if isinstance(data, list):
            msgs = [str(item.get("errorMessage", "")).strip() for item in data if isinstance(item, dict)]
            msgs = [m for m in msgs if m]
            if msgs:
                return "; ".join(msgs)
        elif isinstance(data, dict) and data.get("message"):
            return str(data["message"])
    except ValueError:
        pass
    return f"HTTP {resp.status_code}"


def _upsert_indexers(
    api: ArrApiClient,
    indexers: list[IndexerSpec],
    console: Console,
    *,
    flaresolverr_tag_id: int | None = None,
) -> list[str]:
    """Register or update user-selected Usenet/Torrent indexers in Prowlarr."""
    if not indexers:
        return []

    existing_indexers: list[dict[str, Any]] = api.get("indexer")
    schemas: list[dict[str, Any]] = api.get("indexer/schema")
    app_profiles: list[dict[str, Any]] = api.get("appprofile")
    default_profile_id = int(app_profiles[0]["id"]) if app_profiles else 1

    configured: list[str] = []
    for spec in indexers:
        existing = next(
            (
                idx
                for idx in existing_indexers
                if str(idx.get("name", "")).lower() == spec.display_name.lower()
            ),
            None,
        )

        if existing is not None:
            payload = dict(existing)
        else:
            schema = next(
                (
                    s
                    for s in schemas
                    if str(s.get("name", "")).lower() == spec.schema_name.lower()
                ),
                None,
            )
            if schema is None:
                console.print(
                    f"[yellow]![/yellow] Prowlarr indexer schema '{spec.schema_name}' not found; skipping."
                )
                continue
            payload = dict(schema)

        payload["name"] = spec.display_name
        payload["enable"] = True
        if not payload.get("appProfileId"):
            payload["appProfileId"] = default_profile_id

        # Auto-tag Cloudflare-protected indexers with FlareSolverr if installed
        field_names = {str(f.get("name", "")) for f in payload.get("fields", [])}
        if flaresolverr_tag_id is not None and "info_flaresolverr" in field_names:
            tags = set(payload.get("tags") or [])
            tags.add(flaresolverr_tag_id)
            payload["tags"] = sorted(tags)

        # Populate baseUrl (for custom Newznab/Torznab or Cardigann public sites) and apiKey
        default_urls = payload.get("indexerUrls") or []
        updated_fields = []
        for field_obj in payload.get("fields", []):
            item = dict(field_obj)
            fname = item.get("name")
            if fname == "apiKey" and spec.api_key:
                item["value"] = spec.api_key
            elif fname == "baseUrl":
                if spec.base_url:
                    item["value"] = spec.base_url
                elif not item.get("value") and default_urls and default_urls[0]:
                    item["value"] = default_urls[0]
            updated_fields.append(item)
        payload["fields"] = updated_fields

        endpoint = (
            f"indexer/{existing['id']}" if existing is not None else "indexer"
        )
        try:
            if existing is not None:
                api.put(endpoint, payload)
            else:
                api.post(endpoint, payload)
            configured.append(spec.display_name)
        except httpx.HTTPStatusError as exc:
            # Retry with forceSave=true if live indexer test failed (e.g. mirror/Cloudflare hiccup)
            if exc.response.status_code == 400:
                force_ep = f"{endpoint}?forceSave=true"
                try:
                    if existing is not None:
                        api.put(force_ep, payload)
                    else:
                        api.post(force_ep, payload)
                    configured.append(f"{spec.display_name} (saved; check key/mirror)")
                except httpx.HTTPStatusError as exc2:
                    if exc2.response.status_code == 400:
                        reason = _extract_prowlarr_error(exc2.response)
                        console.print(
                            f"[yellow]![/yellow] Could not auto-add indexer [bold]{spec.display_name}[/bold]: "
                            f"{reason} (you can add/select another mirror manually in Prowlarr)."
                        )
                    else:
                        raise
                except httpx.TimeoutException:
                    console.print(
                        f"[yellow]![/yellow] Timed out saving indexer [bold]{spec.display_name}[/bold] "
                        "(you can add it manually in Prowlarr)."
                    )
            else:
                raise
        except httpx.TimeoutException:
            console.print(
                f"[yellow]![/yellow] Timed out testing indexer [bold]{spec.display_name}[/bold] "
                "(mirror or Cloudflare challenge slow; you can add it manually in Prowlarr)."
            )

    return configured


def _ensure_flaresolverr_proxy(
    api: ArrApiClient,
    *,
    flaresolverr_url: str,
    console: Console,
) -> int | None:
    """Create/update FlareSolverr indexer proxy in Prowlarr and return its tag ID."""
    tags: list[dict[str, Any]] = api.get("tag")
    tag = next((t for t in tags if str(t.get("label", "")).lower() == "flaresolverr"), None)
    if tag is None:
        tag = api.post("tag", {"label": "flaresolverr"})
    tag_id = int(tag["id"])

    existing_proxies: list[dict[str, Any]] = api.get("indexerproxy")
    existing = next(
        (p for p in existing_proxies if p.get("implementation") == "FlareSolverr"),
        None,
    )
    if existing is not None:
        payload = dict(existing)
    else:
        schemas: list[dict[str, Any]] = api.get("indexerproxy/schema")
        schema = next(
            (s for s in schemas if s.get("implementation") == "FlareSolverr"),
            None,
        )
        if schema is None:
            console.print(
                "[yellow]![/yellow] Prowlarr FlareSolverr proxy schema not found; skipping."
            )
            return None
        payload = dict(schema)

    payload["name"] = "FlareSolverr"
    existing_tags = set(payload.get("tags") or [])
    existing_tags.add(tag_id)
    payload["tags"] = sorted(existing_tags)

    overrides = {
        "host": flaresolverr_url,
        "requestTimeout": 60,
    }
    new_fields = []
    for field_obj in payload.get("fields", []):
        item = dict(field_obj)
        if item.get("name") in overrides:
            item["value"] = overrides[item["name"]]
        new_fields.append(item)
    payload["fields"] = new_fields

    if existing is not None:
        api.put(f"indexerproxy/{existing['id']}", payload)
    else:
        api.post("indexerproxy", payload)
    return tag_id


def configure_prowlarr(
    *,
    arr_api_keys: dict[str, str],
    removed_apps: list[str] | None = None,
    admin_creds: tuple[str, str] | None = None,
    indexers: list[IndexerSpec] | None = None,
    app_hosts: dict[str, str] | None = None,
    app_ports: dict[str, int] | None = None,
    prowlarr_ports: dict[str, int] | None = None,
    prowlarr_hosts: dict[str, str] | None = None,
    flaresolverr_url: str | None = None,
    console: Console,
    stacks_dir: Path = STACKS_DIR,
    base_url: str = "http://127.0.0.1:9696",
    client: httpx.Client | None = None,
    skip_wait: bool = False,
) -> str:
    """Sync enabled *arr applications into Prowlarr (and remove disabled ones).

    `app_hosts`/`app_ports` are how Prowlarr reaches each app; `prowlarr_hosts`/`prowlarr_ports`
    are how each app reaches Prowlarr.
    """
    xml_path = app_config_dir("prowlarr", stacks_dir) / "config.xml"
    if not skip_wait:
        wait_for_file(xml_path, timeout=90.0)
        wait_for_http(f"{base_url}/ping", timeout=120.0)

    api_key = read_arr_api_key(xml_path)
    synced: list[str] = []
    added_apps = False

    with ArrApiClient(base_url, api_key, api_version="v1", client=client) as api:
        if admin_creds and admin_creds[1]:
            api.configure_host_auth(admin_creds[0], admin_creds[1])
        existing_apps: list[dict[str, Any]] = api.get("applications")
        schemas: list[dict[str, Any]] | None = None

        # Remove stale sync entries for apps that were unticked
        for removed_id in removed_apps or []:
            if removed_id not in _PROWLARR_APP_SPECS:
                continue
            for existing in existing_apps:
                if _is_app(existing, removed_id):
                    api.delete(f"applications/{existing['id']}")

        # Upsert each enabled *arr app
        for app_id, app_key in arr_api_keys.items():
            if app_id not in _PROWLARR_APP_SPECS or not app_key:
                continue
            impl_name, display_name, port = _PROWLARR_APP_SPECS[app_id]
            port = (app_ports or {}).get(app_id, port)
            app_url = f"http://{(app_hosts or {}).get(app_id, app_id)}:{port}"
            own_port = (prowlarr_ports or {}).get(app_id, 9696)
            prowlarr_url = f"http://{(prowlarr_hosts or {}).get(app_id, 'prowlarr')}:{own_port}"
            existing = next(
                (a for a in existing_apps if _is_app(a, app_id)),
                None,
            )
            if existing is not None:
                payload = dict(existing)
            else:
                if schemas is None:
                    schemas = api.get("applications/schema")
                schema = next(
                    (s for s in schemas if s.get("implementation") == impl_name),
                    None,
                )
                if schema is None:
                    console.print(
                        f"[yellow]![/yellow] Prowlarr schema for {impl_name} not found; skipping."
                    )
                    continue
                payload = dict(schema)

            payload["name"] = display_name
            payload["syncLevel"] = "fullSync"

            overrides = {
                "prowlarrUrl": prowlarr_url,
                "baseUrl": app_url,
                "apiKey": app_key,
            }
            new_fields = []
            for field_obj in payload.get("fields", []):
                item = dict(field_obj)
                if item.get("name") in overrides:
                    item["value"] = overrides[item["name"]]
                new_fields.append(item)
            payload["fields"] = new_fields

            try:
                if existing is not None:
                    api.put(f"applications/{existing['id']}", payload)
                else:
                    api.post("applications", payload)
                    added_apps = True
            except httpx.HTTPStatusError as exc:
                if app_id != "chaptarr" or exc.response.status_code != 400:
                    raise
                console.print(
                    f"[yellow]![/yellow] Prowlarr could not connect to {display_name}: "
                    f"{_extract_prowlarr_error(exc.response)}. Re-run the installer, or add it in "
                    f"Prowlarr under Settings > Apps as a Readarr app ({app_url})."
                )
                continue
            synced.append(display_name)

        flaresolverr_tag_id: int | None = None
        if flaresolverr_url:
            flaresolverr_tag_id = _ensure_flaresolverr_proxy(
                api, flaresolverr_url=flaresolverr_url, console=console
            )

        added_indexers = _upsert_indexers(
            api,
            indexers or [],
            console,
            flaresolverr_tag_id=flaresolverr_tag_id,
        )
        if synced and (added_indexers or added_apps):
            try:
                api.post("command", {"name": "ApplicationIndexerSync"})
            except httpx.HTTPError:
                pass

    details: list[str] = []
    if synced:
        details.append(f"synced: {', '.join(synced)}")
    if flaresolverr_tag_id is not None:
        details.append("FlareSolverr proxy linked (tag: flaresolverr)")
    if added_indexers:
        details.append(f"indexers: {', '.join(added_indexers)}")
    console.print(
        "[green]✓[/green] Prowlarr configured"
        + (f" ({'; '.join(details)})." if details else ".")
    )
    return api_key
