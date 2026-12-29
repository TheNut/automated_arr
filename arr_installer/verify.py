"""Post-install verification: mounts, hardlinks, atomic moves, HTTP health & dashboard."""

from __future__ import annotations

import json
from dataclasses import dataclass

import httpx
from rich.console import Console
from rich.table import Table

from arr_installer.configurators.seerr import read_seerr_api_key
from arr_installer.constants import VPN_CONTAINER
from arr_installer.docker.compose import existing_jellyfin_port, jellyfin_url
from arr_installer.docker.registry import APP_REGISTRY, host_port
from arr_installer.docker.vpn import read_gluetun_forwarded_port
from arr_installer.models import StackState
from arr_installer.system.nas import is_mount_active
from arr_installer.system.storage import access_pairs, check_folder_access
from arr_installer.system.ubuntu import run_cmd


@dataclass
class VpnVerification:
    """Result of Gluetun VPN tunnel and IP-isolation verification."""

    healthy: bool
    tunnel_verified: bool
    vpn_ip: str = ""
    vpn_location: str = ""
    vpn_org: str = ""
    forwarded_port: int | None = None
    note: str = ""


@dataclass
class VerificationReport:
    """Results of post-deployment TRaSH Guides verification."""

    mount_ok: bool
    hardlink_ok: bool
    atomic_move_ok: bool
    app_health: dict[str, bool]
    warnings: list[str]
    vpn: VpnVerification | None = None

    @property
    def all_critical_ok(self) -> bool:
        vpn_ok = self.vpn is None or (self.vpn.healthy and self.vpn.tunnel_verified)
        return self.mount_ok and self.atomic_move_ok and all(self.app_health.values()) and vpn_ok


def _fetch_host_public_ip(client: httpx.Client) -> str:
    try:
        resp = client.get("https://ipinfo.io/json", timeout=8.0)
        if resp.status_code == 200:
            return str(resp.json().get("ip", "")).strip()
    except (httpx.HTTPError, ValueError):
        pass
    return ""


def check_vpn_tunnel(state: StackState) -> VpnVerification:
    """Verify Gluetun container health and confirm routed traffic exits via VPN IP != Host IP."""
    inspect = run_cmd(
        [
            "docker",
            "inspect",
            "--format",
            "{{if .State.Health}}{{.State.Health.Status}}{{else}}{{.State.Status}}{{end}}",
            VPN_CONTAINER,
        ],
        check=False,
        capture=True,
        timeout=10,
    )
    status = inspect.stdout.strip().lower()
    healthy = inspect.returncode == 0 and status in ("healthy", "running")

    # Query public IP from inside a routed container (proves end-to-end tunnel isolation)
    egress_json: dict[str, str] = {}
    probe_cmds: list[list[str]] = []
    for routed_app in state.vpn.routed_apps:
        if routed_app in state.apps:
            probe_cmds.append(
                ["docker", "exec", routed_app, "curl", "-fsS", "--max-time", "10", "https://ipinfo.io/json"]
            )
    probe_cmds.append(
        ["docker", "exec", VPN_CONTAINER, "wget", "-qO-", "-T", "10", "https://ipinfo.io/json"]
    )
    for cmd in probe_cmds:
        res = run_cmd(cmd, check=False, capture=True, timeout=15)
        if res.returncode == 0 and res.stdout.strip().startswith("{"):
            try:
                egress_json = json.loads(res.stdout)
                break
            except ValueError:
                continue

    vpn_ip = str(egress_json.get("ip", "")).strip()
    city = str(egress_json.get("city", "")).strip()
    country = str(egress_json.get("country", "")).strip()
    org = str(egress_json.get("org", "")).strip()
    loc = ", ".join(p for p in (city, country) if p)

    with httpx.Client(timeout=8.0) as client:
        host_ip = _fetch_host_public_ip(client)

    forwarded_port = read_gluetun_forwarded_port() if state.vpn.port_forwarding else None

    if not vpn_ip:
        return VpnVerification(
            healthy=healthy,
            tunnel_verified=False,
            forwarded_port=forwarded_port,
            note="Could not query public IP from inside the VPN gateway (check `docker logs vpngateway`).",
        )

    if host_ip and vpn_ip == host_ip:
        return VpnVerification(
            healthy=healthy,
            tunnel_verified=False,
            vpn_ip=vpn_ip,
            vpn_location=loc,
            vpn_org=org,
            forwarded_port=forwarded_port,
            note="WARNING: Container egress IP matches host public IP — VPN tunnel may not be active!",
        )

    return VpnVerification(
        healthy=healthy,
        tunnel_verified=True,
        vpn_ip=vpn_ip,
        vpn_location=loc,
        vpn_org=org,
        forwarded_port=forwarded_port,
    )


def run_verification(
    state: StackState,
    *,
    primary_ip: str,
    console: Console,
) -> VerificationReport:
    """Verify storage mount, hardlinks/atomic moves, VPN tunnel, and service health."""
    warnings: list[str] = []

    mount_ok = True
    if state.storage.mode == "nas" and state.storage.mount_point:
        mount_ok = is_mount_active(state.storage.mount_point)
        if not mount_ok:
            warnings.append(f"NAS mount point {state.storage.mount_point} is not mounted!")

    hardlink_ok = atomic_ok = True
    for source, target in access_pairs(state):
        links, moves, error = check_folder_access(source, target, state.puid, state.pgid)
        hardlink_ok, atomic_ok = hardlink_ok and links, atomic_ok and moves
        if error:
            warnings.append(error)

    vpn_report: VpnVerification | None = None
    if state.vpn.enabled:
        vpn_report = check_vpn_tunnel(state)
        if vpn_report.note:
            warnings.append(vpn_report.note)

    own_jellyfin_port = existing_jellyfin_port()
    ports = {app_id: host_port(state, app_id) for app_id in state.apps}
    if "jellyfin" in ports and own_jellyfin_port:
        ports["jellyfin"] = own_jellyfin_port

    app_health: dict[str, bool] = {}
    with httpx.Client(timeout=5.0, follow_redirects=True) as client:
        for app_id in state.apps:
            app = APP_REGISTRY[app_id]
            if not app.port or not app.health_path:
                continue
            url = f"http://127.0.0.1:{ports[app_id]}{app.health_path}"
            try:
                resp = client.get(url)
                app_health[app_id] = resp.status_code < 500
            except httpx.HTTPError:
                app_health[app_id] = False

    # Render clean verification & URL dashboard
    table = Table(title="Verification & Service Dashboard", header_style="bold green")
    table.add_column("Check / Service", style="bold")
    table.add_column("Status")
    table.add_column("URL / Details")

    table.add_row(
        "Storage Mount",
        "[green]PASS[/green]" if mount_ok else "[red]FAIL[/red]",
        state.storage.media_root,
    )
    table.add_row(
        "Atomic Moves",
        "[green]PASS[/green]" if atomic_ok else "[red]FAIL[/red]",
        "Instant move from downloads to the library",
    )
    table.add_row(
        "Hardlinks (Torrents)",
        "[green]PASS[/green]" if hardlink_ok else "[yellow]WARN[/yellow]",
        "Same inode verified" if hardlink_ok else "Not supported between downloads and the library",
    )
    if vpn_report is not None:
        vpn_ok = vpn_report.healthy and vpn_report.tunnel_verified
        details_parts = []
        if vpn_report.vpn_ip:
            geo = f" ({vpn_report.vpn_location})" if vpn_report.vpn_location else ""
            org = f" — {vpn_report.vpn_org}" if vpn_report.vpn_org else ""
            details_parts.append(f"VPN IP {vpn_report.vpn_ip}{geo}{org} ≠ Host IP")
        else:
            details_parts.append("Tunnel check failed")
        if vpn_report.forwarded_port:
            details_parts.append(f"Forwarded port: {vpn_report.forwarded_port}")
        table.add_row(
            f"VPN Tunnel ({state.vpn.provider})",
            "[green]PASS[/green]" if vpn_ok else "[red]FAIL[/red]",
            " | ".join(details_parts),
        )

    for app_id in state.apps:
        app = APP_REGISTRY[app_id]
        if app.port:
            ok = app_health.get(app_id, False)
            table.add_row(
                app.name,
                "[green]ONLINE[/green]" if ok else "[red]OFFLINE[/red]",
                f"http://{primary_ip}:{ports[app_id]}",
            )
        else:
            table.add_row(app.name, "[green]CONFIGURED[/green]", "Daily TRaSH sync (cron)")

    console.print()
    console.print(table)
    for w in warnings:
        console.print(f"[yellow]![/yellow] {w}")

    console.print("\n[bold cyan]Next Steps (only manual items left):[/bold cyan]")
    console.print(
        f"  • Web UI username across your apps: [bold]{state.admin_username}[/bold] "
        "(with the password you chose at startup)."
    )
    if "sabnzbd" in state.apps:
        console.print(
            f"  • Open SABnzbd ([cyan]http://{primary_ip}:{ports['sabnzbd']}[/cyan]) to add your Usenet provider (if skipped)."
        )
    if "qbittorrent" in state.apps:
        if state.vpn.routes_app("qbittorrent"):
            console.print(
                f"  • qBittorrent is running on [cyan]http://{primary_ip}:{ports['qbittorrent']}[/cyan] "
                "behind the [bold]VPN gateway[/bold] (verify torrent IP anytime at https://ipleak.net)."
            )
        else:
            console.print(
                f"  • qBittorrent is running on [cyan]http://{primary_ip}:{ports['qbittorrent']}[/cyan] "
                "(Auto TMM & hardlinks ready)."
            )
    if "homepage" in state.apps:
        console.print(
            f"  • Open your [bold]Homepage[/bold] dashboard at [cyan]http://{primary_ip}:{ports['homepage']}[/cyan] "
            "for live *arr queues, library counts, VPN & system stats!"
        )
    if "seerr" in state.apps:
        console.print(
            f"  • Open [bold]Seerr[/bold] ([cyan]http://{primary_ip}:{ports['seerr']}[/cyan]) and sign in with Jellyfin "
            f"(server URL: [bold]{jellyfin_url(primary_ip)}[/bold]) to enable movie/TV requests."
        )
    if "seerrng" in state.apps and not read_seerr_api_key(app="seerrng"):
        console.print(
            f"  • Open [bold]SeerrNG[/bold] ([cyan]http://{primary_ip}:{ports['seerrng']}[/cyan]), sign in with "
            f"Jellyfin (server URL: [bold]{jellyfin_url(primary_ip)}[/bold]) and finish its setup page. "
            "Skip the services step, then re-run this installer to connect your apps."
        )
    if "prowlarr" in state.apps:
        console.print(
            f"  • Open Prowlarr ([cyan]http://{primary_ip}:{ports['prowlarr']}[/cyan]) and add your indexers — "
            "they will automatically sync to Radarr/Sonarr/Lidarr/Chaptarr!"
        )
    console.print(
        "  • Re-run [bold]sudo ./install.sh[/bold] anytime to add/remove apps, toggle Gluetun VPN, or migrate Local ↔ NAS storage."
    )

    return VerificationReport(
        mount_ok=mount_ok,
        hardlink_ok=hardlink_ok,
        atomic_move_ok=atomic_ok,
        app_health=app_health,
        warnings=warnings,
        vpn=vpn_report,
    )
