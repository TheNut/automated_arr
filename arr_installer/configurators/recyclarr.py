"""Recyclarr TRaSH Guides sync configurator."""

from __future__ import annotations

import os
from pathlib import Path

from rich.console import Console

from arr_installer.constants import STACKS_DIR, app_config_dir
from arr_installer.docker.compose import render_recyclarr_yaml, stack_file
from arr_installer.models import StackState
from arr_installer.system.ubuntu import run_cmd


def configure_recyclarr(
    state: StackState,
    *,
    radarr_api_key: str | None,
    sonarr_api_key: str | None,
    console: Console,
    stacks_dir: Path = STACKS_DIR,
    run_sync: bool = True,
) -> bool:
    """Generate recyclarr.yml & secrets.yml and execute immediate TRaSH sync."""
    if not radarr_api_key and not sonarr_api_key:
        console.print(
            "[dim]Skipping Recyclarr (requires Radarr and/or Sonarr).[/dim]"
        )
        return False

    recyclarr_dir = app_config_dir("recyclarr", stacks_dir)
    recyclarr_dir.mkdir(parents=True, exist_ok=True)

    config_yaml = render_recyclarr_yaml(state)
    config_path = recyclarr_dir / "recyclarr.yml"
    config_path.write_text(config_yaml, encoding="utf-8")

    secrets_lines: list[str] = []
    if radarr_api_key:
        secrets_lines.append(f"radarr_api_key: {radarr_api_key}")
    if sonarr_api_key:
        secrets_lines.append(f"sonarr_api_key: {sonarr_api_key}")

    secrets_path = recyclarr_dir / "secrets.yml"
    secrets_path.write_text("\n".join(secrets_lines) + "\n", encoding="utf-8")

    for target in (recyclarr_dir, config_path, secrets_path):
        try:
            os.chown(target, state.puid, state.pgid)
        except PermissionError:
            pass
    try:
        secrets_path.chmod(0o600)
    except PermissionError:
        pass

    if not run_sync:
        return True

    console.print(
        f"Running Recyclarr sync (preset: [cyan]{state.recyclarr_preset}[/cyan])..."
    )
    res = run_cmd(
        [
            "docker",
            "compose",
            "-f",
            str(stack_file("recyclarr")),
            "exec",
            "-T",
            "recyclarr",
            "recyclarr",
            "sync",
        ],
        check=False,
        capture=True,
        timeout=180,
    )
    if res.returncode == 0:
        console.print(
            "[green]✓[/green] Recyclarr synced TRaSH Quality Profiles & Custom Formats."
        )
        return True

    console.print(
        "[yellow]![/yellow] Recyclarr sync returned a warning/error:\n"
        f"{(res.stdout + res.stderr).strip()}"
    )
    return False
