"""System service that recreates VPN-routed apps after the gateway restarts.

Containers that share the gateway's network lose it when the gateway restarts, and stay offline
until they are recreated. The service runs on the server itself, so the gateway container never
needs access to Docker.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager

from rich.console import Console

from arr_installer.constants import (
    STACKS_DIR,
    VPN_CONTAINER,
    VPN_WATCH_SCRIPT,
    VPN_WATCH_UNIT,
)
from arr_installer.system.ubuntu import run_cmd

_SCRIPT = r"""#!/bin/bash
# Written by arr-installer; re-running the installer rewrites it.
# Restarts the apps that share the gateway's network whenever the gateway has restarted.
GATEWAY=@GATEWAY@
STACKS=@STACKS@

# Lists the compose files that contain "network_mode: container:<gateway>"
vpn_stacks() {
  grep -lsE "^[[:space:]]*network_mode:[[:space:]]*[\"']?container:${GATEWAY}[\"']?[[:space:]]*(#.*)?\$" \
    "$STACKS"/*/{compose,docker-compose}.{yaml,yml}
}

info() { docker inspect -f "$1" "$2" 2>/dev/null; }
started() { date -d "$(info '{{.State.StartedAt}}' "$1")" +%s%N; }

check() {
  sleep 30   # lets a redeploy that is still running finish first
  [ "$(info '{{.State.Health.Status}}' "$GATEWAY")" = healthy ] || return
  vpn_stacks | while read -r file; do
    # Stacks that were taken down have no containers, so they are left alone
    for id in $(docker compose -f "$file" ps -aq </dev/null); do
      [[ "$(info '{{.HostConfig.NetworkMode}}' "$id")" == container:* ]] || continue
      if [ "$(info '{{.State.Running}}' "$id")" != true ] || [ "$(started "$id")" -lt "$(started "$GATEWAY")" ]; then
        service=$(info '{{index .Config.Labels "com.docker.compose.service"}}' "$id")
        echo "Recreating $service because $GATEWAY restarted"
        docker compose -f "$file" up -d --no-deps --force-recreate "$service" </dev/null
      fi
    done
  done
}

echo "Apps using $GATEWAY:" $(vpn_stacks | xargs -r -n1 dirname | xargs -r -n1 basename)
check
docker events --filter container="$GATEWAY" --filter event=health_status --format '{{.Action}}' |
  while read -r action; do
    case "$action" in *": healthy") check ;; esac
  done
"""

_UNIT = """[Unit]
Description=Recreate VPN apps after @GATEWAY@ restarts
Requires=docker.service
After=docker.service

[Service]
ExecStart=@SCRIPT@
Restart=always
RestartSec=10

[Install]
WantedBy=multi-user.target
"""


def _systemctl(*args: str) -> bool:
    try:
        return run_cmd(["systemctl", *args], check=False, capture=True, timeout=60).returncode == 0
    except Exception:  # no systemd here, or it doesn't answer
        return False


def _fill(template: str) -> str:
    return (
        template.replace("@GATEWAY@", VPN_CONTAINER)
        .replace("@STACKS@", str(STACKS_DIR))
        .replace("@SCRIPT@", str(VPN_WATCH_SCRIPT))
    )


def _install(console: Console) -> None:
    try:
        for path, template, mode in (
            (VPN_WATCH_SCRIPT, _SCRIPT, 0o755),
            (VPN_WATCH_UNIT, _UNIT, 0o644),
        ):
            path.parent.mkdir(parents=True, exist_ok=True)
            path.write_text(_fill(template), encoding="utf-8")
            path.chmod(mode)
        started = (
            _systemctl("daemon-reload")
            and _systemctl("enable", VPN_WATCH_UNIT.name)
            and _systemctl("restart", VPN_WATCH_UNIT.name)
        )
    except OSError:
        started = False
    if started:
        console.print(
            f"[green]✓[/green] VPN apps will be recreated automatically when {VPN_CONTAINER} restarts."
        )
    else:
        console.print(
            f"[yellow]![/yellow] The service that recreates VPN apps when {VPN_CONTAINER} restarts "
            f"could not be started. Check `systemctl status {VPN_WATCH_UNIT.stem}`."
        )


def _remove(console: Console) -> None:
    if not VPN_WATCH_UNIT.exists():
        return
    _systemctl("disable", "--now", VPN_WATCH_UNIT.name)
    VPN_WATCH_UNIT.unlink()
    VPN_WATCH_SCRIPT.unlink(missing_ok=True)
    _systemctl("daemon-reload")
    console.print("[dim]Removed the VPN restart service, because the VPN is off.[/dim]")


@contextmanager
def vpn_watch_paused(vpn_enabled: bool, console: Console, *, dry_run: bool = False) -> Iterator[None]:
    """Keep the service out of the way while containers change, then install or remove it."""
    if dry_run:
        yield
        if vpn_enabled:
            console.print("[dim](dry-run) Would set up the VPN restart service[/dim]")
        return
    paused = VPN_WATCH_UNIT.exists() and _systemctl("stop", VPN_WATCH_UNIT.name)
    try:
        yield
    except BaseException:
        if paused:
            _systemctl("start", VPN_WATCH_UNIT.name)
        raise
    if vpn_enabled:
        _install(console)
    else:
        _remove(console)
