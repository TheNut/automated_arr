"""CLI entrypoint and end-to-end orchestration for arr-installer."""

from __future__ import annotations

import argparse
import json
import shutil
import sys
from pathlib import Path

from rich.console import Console

from arr_installer.configurators.audiobookshelf import find_audiobookshelf, link_audiobookshelf
from arr_installer.configurators.base import wait_for_http
from arr_installer.configurators.bazarr import configure_bazarr
from arr_installer.configurators.chaptarr import configure_chaptarr
from arr_installer.configurators.homepage import configure_homepage
from arr_installer.configurators.jellyfin import configure_jellyfin
from arr_installer.configurators.lidarr import configure_lidarr
from arr_installer.configurators.prowlarr import configure_prowlarr
from arr_installer.configurators.qbittorrent import configure_qbittorrent
from arr_installer.configurators.radarr import configure_radarr
from arr_installer.configurators.recyclarr import configure_recyclarr
from arr_installer.configurators.sabnzbd import configure_sabnzbd
from arr_installer.configurators.seerr import update_seerr_jellyfin_port
from arr_installer.configurators.seerrng import connect_seerrng
from arr_installer.configurators.sonarr import configure_sonarr
from arr_installer.constants import LEGACY_CONFIG_DIR, STACKS_DIR
from arr_installer.docker.compose import (
    apps_changing_port,
    change_own_jellyfin_port,
    check_container_conflicts,
    existing_jellyfin_port,
    jellyfin_url,
    migrate_app_configs,
    migrate_legacy_stack,
    read_qbittorrent_login,
    stack_name,
    stacks_down,
    stacks_up,
    start_own_jellyfin,
    write_stack_files,
)
from arr_installer.docker.registry import app_address, host_port
from arr_installer.docker.vpn import (
    build_gluetun_secret_env,
    install_custom_openvpn_config,
)
from arr_installer.models import IndexerSpec, MigrationAction, RuntimeSecrets, StackState
from arr_installer.state import diff_states, load_state, save_state
from arr_installer.system.nas import apply_nas_mount
from arr_installer.system.storage import (
    check_media_access,
    configure_media_wait,
    ensure_config_directories,
    ensure_media_directories,
    migrate_storage_data,
)
from arr_installer.system.ubuntu import (
    detect_system_info,
    ensure_docker_installed,
    ensure_system_packages,
    get_docker_gid,
)
from arr_installer.system.vpn_watch import vpn_watch_paused
from arr_installer.ui.wizard import WizardResult, run_wizard
from arr_installer.verify import run_verification


def _load_non_interactive(
    config_path: Path,
    existing: StackState | None,
    sys_info,
) -> WizardResult:
    """Load desired configuration from a JSON file for unattended/CI runs."""
    raw = json.loads(config_path.read_text(encoding="utf-8"))
    state = StackState.from_dict(raw)
    # Fill detected host defaults if omitted
    if "puid" not in raw:
        state.puid = sys_info.default_uid
    if "pgid" not in raw:
        state.pgid = sys_info.default_gid
    if "username" not in raw:
        state.username = sys_info.default_user
    if "render_gid" not in raw:
        state.render_gid = sys_info.render_gid
    if "video_gid" not in raw:
        state.video_gid = sys_info.video_gid
    if state.vpn.enabled and (
        "vpn" not in raw
        or "outbound_subnets" not in raw.get("vpn", {})
        or state.vpn.outbound_subnets == "192.168.0.0/16,10.0.0.0/8,172.16.0.0/12"
    ):
        state.vpn.outbound_subnets = sys_info.lan_subnet

    secrets_raw = raw.get("secrets", {})
    admin_user = secrets_raw.get("admin_username") or state.admin_username or "admin"
    state.admin_username = admin_user
    indexers = [
        IndexerSpec(
            schema_name=item["schema_name"],
            display_name=item.get("display_name") or item["schema_name"],
            protocol=item.get("protocol", "usenet"),
            api_key=item.get("api_key", ""),
            base_url=item.get("base_url", ""),
        )
        for item in secrets_raw.get("indexers", [])
    ]
    secrets = RuntimeSecrets(
        admin_username=admin_user,
        admin_password=secrets_raw.get("admin_password", ""),
        smb_password=secrets_raw.get("smb_password", ""),
        jellyfin_username=secrets_raw.get("jellyfin_username", ""),
        jellyfin_password=secrets_raw.get("jellyfin_password", ""),
        usenet_host=secrets_raw.get("usenet_host", ""),
        usenet_port=int(secrets_raw.get("usenet_port", 563)),
        usenet_ssl=bool(secrets_raw.get("usenet_ssl", True)),
        usenet_username=secrets_raw.get("usenet_username", ""),
        usenet_password=secrets_raw.get("usenet_password", ""),
        usenet_connections=int(secrets_raw.get("usenet_connections", 20)),
        indexers=indexers,
        vpn_wireguard_private_key=secrets_raw.get("vpn_wireguard_private_key", ""),
        vpn_wireguard_addresses=secrets_raw.get("vpn_wireguard_addresses", ""),
        vpn_wireguard_public_key=secrets_raw.get("vpn_wireguard_public_key", ""),
        vpn_wireguard_endpoint_ip=secrets_raw.get("vpn_wireguard_endpoint_ip", ""),
        vpn_wireguard_endpoint_port=str(secrets_raw.get("vpn_wireguard_endpoint_port", "")),
        vpn_wireguard_preshared_key=secrets_raw.get("vpn_wireguard_preshared_key", ""),
        vpn_openvpn_user=secrets_raw.get("vpn_openvpn_user", ""),
        vpn_openvpn_password=secrets_raw.get("vpn_openvpn_password", ""),
        vpn_custom_openvpn_src=secrets_raw.get("vpn_custom_openvpn_src", ""),
    )
    migration_action: MigrationAction = raw.get("migration_action", "copy_keep")
    purge_removed = bool(raw.get("purge_removed_configs", False))
    diff = diff_states(existing, state)
    return WizardResult(
        state=state,
        secrets=secrets,
        diff=diff,
        migration_action=migration_action,
        purge_removed_configs=purge_removed,
    )


def execute_deployment(
    result: WizardResult,
    existing: StackState | None,
    sys_info,
    console: Console,
    *,
    dry_run: bool = False,
) -> int:
    """Run all provisioning, storage/migration, compose, and TRaSH API steps."""
    state = result.state
    diff = result.diff

    console.rule("[bold cyan]Phase 1: System Prerequisites & Docker[/bold cyan]")
    ensure_system_packages(console, dry_run=dry_run)
    ensure_docker_installed(
        console,
        codename=sys_info.codename,
        username=state.username,
        dry_run=dry_run,
    )
    if state.docker_gid is None:
        state.docker_gid = get_docker_gid()
    if not dry_run:
        check_container_conflicts(state)

    console.rule("[bold cyan]Phase 2: Storage, NAS Mounts & Media Folders[/bold cyan]")
    own_jellyfin_port = existing_jellyfin_port() if "jellyfin" in state.apps else None

    def prepare_media() -> None:
        ensure_media_directories(state, console, dry_run=dry_run)
        if not dry_run:
            check_media_access(state, console)

    # Test a local path before stopping anything; a NAS share has to be mounted first
    if state.storage.mode == "local":
        prepare_media()

    if diff.needs_stack_stop_before_storage or (not diff.is_first_install and diff.vpn_changed):
        # The VPN gateway stays up: other containers of yours may be using it
        stacks_down(existing.apps if existing else [], console, dry_run=dry_run)
    else:
        stacks_down(diff.removed_apps, console, dry_run=dry_run)
    if existing and existing.vpn.enabled and not state.vpn.enabled:
        stacks_down(["gluetun"], console, dry_run=dry_run)
    migrate_legacy_stack(console, dry_run=dry_run)
    migrate_app_configs(existing.apps if existing else [], console, dry_run=dry_run)

    old_mount_point = existing.storage.mount_point if existing else None
    if diff.nas_mount_changed or state.storage.mode == "nas":
        apply_nas_mount(
            state.storage.nas if state.storage.mode == "nas" else None,
            old_mount_point=old_mount_point,
            puid=state.puid,
            pgid=state.pgid,
            smb_password=result.secrets.smb_password,
            console=console,
            dry_run=dry_run,
        )

    if state.storage.mode == "nas":
        prepare_media()
    configure_media_wait(state, console, dry_run=dry_run)
    ensure_config_directories(
        state, console, skip={"jellyfin"} if own_jellyfin_port else None, dry_run=dry_run
    )

    if diff.storage_changed and diff.old_media_root:
        migrate_storage_data(
            diff.old_media_root,
            diff.new_media_root,
            result.migration_action,
            console,
            dry_run=dry_run,
        )

    console.rule("[bold cyan]Phase 3: Docker Compose Stack[/bold cyan]")
    if state.vpn.enabled and result.secrets.vpn_custom_openvpn_src:
        install_custom_openvpn_config(
            Path(result.secrets.vpn_custom_openvpn_src),
            dry_run=dry_run,
        )
    new_login = (
        (result.secrets.admin_username, result.secrets.admin_password)
        if result.secrets.admin_password
        else None
    )
    with vpn_watch_paused(state.vpn.enabled, console, dry_run=dry_run):
        stacks_down(apps_changing_port(state), console, dry_run=dry_run)
        restart_jellyfin = change_own_jellyfin_port(state, console, dry_run=dry_run)
        write_stack_files(
            state,
            console,
            vpn_secrets=build_gluetun_secret_env(state.vpn, result.secrets) if state.vpn.enabled else None,
            qbittorrent_login=new_login,
            dry_run=dry_run,
        )
        stacks_up(state, console, dry_run=dry_run)
    if restart_jellyfin:
        start_own_jellyfin(console)
        own_jellyfin_port = existing_jellyfin_port()

    # Optionally purge removed app configs only after their containers are gone
    if result.purge_removed_configs and diff.removed_apps and not dry_run:
        for app_id in diff.removed_apps:
            folders = [LEGACY_CONFIG_DIR / app_id]
            if app_id != "jellyfin" or existing_jellyfin_port() is None:
                folders.append(STACKS_DIR / stack_name(app_id))
            for folder in folders:
                if folder.exists():
                    shutil.rmtree(folder)
                    console.print(f"[dim]Removed {folder}[/dim]")

    if dry_run:
        console.print("\n[bold green]Dry-run completed without making system changes.[/bold green]")
        return 0

    console.rule("[bold cyan]Phase 4: TRaSH Guides Auto-Configuration[/bold cyan]")

    def local_url(app: str) -> str:
        return f"http://127.0.0.1:{host_port(state, app)}"

    sab_key: str | None = None
    qbit_creds = read_qbittorrent_login() if "qbittorrent" in state.apps else None
    admin_creds = new_login
    arr_keys: dict[str, str] = {}

    if "sabnzbd" in state.apps:
        sab_key = configure_sabnzbd(
            state,
            result.secrets,
            hostname=sys_info.hostname,
            primary_ip=sys_info.primary_ip,
            base_url=local_url("sabnzbd"),
            console=console,
        )

    def host(source: str, target: str) -> str:
        return app_address(state, source, target, sys_info.primary_ip)[0]

    def port(source: str, target: str) -> int:
        return app_address(state, source, target, sys_info.primary_ip)[1]

    static_qbit_port: int | None = None
    if state.vpn.firewall_vpn_input_ports:
        first_port = state.vpn.firewall_vpn_input_ports.split(",")[0].strip()
        if first_port.isdigit():
            static_qbit_port = int(first_port)

    if qbit_creds:
        if (
            existing is not None
            and "qbittorrent" in existing.apps
            and not result.secrets.admin_password
            and not diff.vpn_changed
        ):
            console.print(
                "[green]✓[/green] qBittorrent already configured "
                "(preserving existing settings & credentials)."
            )
        else:
            configure_qbittorrent(
                *qbit_creds,
                base_url=local_url("qbittorrent"),
                console=console,
                via_vpn=state.vpn.routes_app("qbittorrent"),
                vpn_port_forwarding=state.vpn.port_forwarding,
                static_listen_port=static_qbit_port,
                save_path=f"/data/{state.storage.downloads_dir}",
                incomplete_path=f"/data/{state.storage.incomplete_dir}",
            )

    if "radarr" in state.apps:
        arr_keys["radarr"] = configure_radarr(
            sabnzbd_api_key=sab_key,
            qbittorrent_creds=qbit_creds,
            qbittorrent_host=host("radarr", "qbittorrent"),
            sabnzbd_host=host("radarr", "sabnzbd"),
            qbittorrent_port=port("radarr", "qbittorrent"),
            sabnzbd_port=port("radarr", "sabnzbd"),
            base_url=local_url("radarr"),
            root_folder=f"/data/{state.storage.movies_dir}",
            library_readonly=state.storage.library_readonly,
            admin_creds=admin_creds,
            console=console,
        )

    if "sonarr" in state.apps:
        arr_keys["sonarr"] = configure_sonarr(
            sabnzbd_api_key=sab_key,
            qbittorrent_creds=qbit_creds,
            qbittorrent_host=host("sonarr", "qbittorrent"),
            sabnzbd_host=host("sonarr", "sabnzbd"),
            qbittorrent_port=port("sonarr", "qbittorrent"),
            sabnzbd_port=port("sonarr", "sabnzbd"),
            base_url=local_url("sonarr"),
            root_folder=f"/data/{state.storage.tv_dir}",
            library_readonly=state.storage.library_readonly,
            admin_creds=admin_creds,
            console=console,
        )

    if "lidarr" in state.apps:
        arr_keys["lidarr"] = configure_lidarr(
            sabnzbd_api_key=sab_key,
            qbittorrent_creds=qbit_creds,
            qbittorrent_host=host("lidarr", "qbittorrent"),
            sabnzbd_host=host("lidarr", "sabnzbd"),
            qbittorrent_port=port("lidarr", "qbittorrent"),
            sabnzbd_port=port("lidarr", "sabnzbd"),
            base_url=local_url("lidarr"),
            root_folder=f"/data/{state.storage.music_dir}",
            library_readonly=state.storage.library_readonly,
            admin_creds=admin_creds,
            console=console,
        )

    if "chaptarr" in state.apps:
        try:
            arr_keys["chaptarr"] = configure_chaptarr(
                sabnzbd_api_key=sab_key,
                qbittorrent_creds=qbit_creds,
                qbittorrent_host=host("chaptarr", "qbittorrent"),
                sabnzbd_host=host("chaptarr", "sabnzbd"),
                qbittorrent_port=port("chaptarr", "qbittorrent"),
                sabnzbd_port=port("chaptarr", "sabnzbd"),
                base_url=local_url("chaptarr"),
                books_folder=f"/data/{state.storage.books_dir}",
                audiobooks_folder=f"/data/{state.storage.audiobooks_dir}",
                library_readonly=state.storage.library_readonly,
                admin_creds=admin_creds,
                console=console,
            )
        except Exception as exc:  # beta software: never let it stop the other apps
            console.print(
                f"[yellow]![/yellow] Chaptarr was skipped: {exc}. Check `docker logs chaptarr`, "
                "then re-run the installer."
            )
        abs_server = find_audiobookshelf() if "chaptarr" in arr_keys else None
        if abs_server:
            link_audiobookshelf(
                abs_server,
                chaptarr_url=local_url("chaptarr"),
                chaptarr_api_key=arr_keys["chaptarr"],
                lan_ip=sys_info.primary_ip,
                media_root=state.storage.media_root,
                folders={
                    "ebook": state.storage.books_dir,
                    "audiobook": state.storage.audiobooks_dir,
                },
                login=admin_creds,
                console=console,
            )

    if "flaresolverr" in state.apps:
        wait_for_http(f"{local_url('flaresolverr')}/health", timeout=60.0)
        console.print("[green]✓[/green] FlareSolverr ready.")

    if "prowlarr" in state.apps:
        arr_keys["prowlarr"] = configure_prowlarr(
            arr_api_keys=arr_keys,
            removed_apps=diff.removed_apps,
            admin_creds=admin_creds,
            indexers=result.secrets.indexers,
            base_url=local_url("prowlarr"),
            app_ports={a: port("prowlarr", a) for a in arr_keys},
            prowlarr_ports={a: port(a, "prowlarr") for a in arr_keys},
            app_hosts={a: host("prowlarr", a) for a in arr_keys},
            prowlarr_hosts={a: host(a, "prowlarr") for a in arr_keys},
            flaresolverr_url=(
                f"http://{host('prowlarr', 'flaresolverr')}:{port('prowlarr', 'flaresolverr')}"
                if "flaresolverr" in state.apps
                else None
            ),
            console=console,
        )

    bazarr_key: str | None = None
    if "bazarr" in state.apps:
        bazarr_key = configure_bazarr(
            radarr_api_key=arr_keys.get("radarr"),
            sonarr_api_key=arr_keys.get("sonarr"),
            radarr_host=host("bazarr", "radarr"),
            sonarr_host=host("bazarr", "sonarr"),
            radarr_port=port("bazarr", "radarr"),
            sonarr_port=port("bazarr", "sonarr"),
            base_url=local_url("bazarr"),
            admin_creds=admin_creds,
            console=console,
        )

    if "recyclarr" in state.apps and ("radarr" in state.apps or "sonarr" in state.apps):
        configure_recyclarr(
            state,
            radarr_api_key=arr_keys.get("radarr"),
            sonarr_api_key=arr_keys.get("sonarr"),
            console=console,
        )

    if own_jellyfin_port:
        console.print(
            "[green]✓[/green] Using your existing Jellyfin on port "
            f"[cyan]{own_jellyfin_port}[/cyan] (its settings and libraries are unchanged)."
        )
    elif "jellyfin" in state.apps:
        configure_jellyfin(
            state,
            result.secrets,
            base_url=local_url("jellyfin"),
            console=console,
        )

    if "seerr" in state.apps:
        wait_for_http(f"{local_url('seerr')}/api/v1/status", timeout=90.0)
        console.print(
            "[green]✓[/green] Seerr ready (sign in with Jellyfin at "
            f"[cyan]http://{sys_info.primary_ip}:{host_port(state, 'seerr')}[/cyan] using [bold]{jellyfin_url(sys_info.primary_ip)}[/bold])."
        )
        if "jellyfin" in state.apps:
            update_seerr_jellyfin_port(
                jellyfin_port=own_jellyfin_port or host_port(state, "jellyfin"),
                server_names={sys_info.primary_ip, sys_info.hostname.lower()},
                base_url=local_url("seerr"),
                console=console,
            )

    if "seerrng" in state.apps:
        try:
            # The first start also creates its database
            wait_for_http(f"{local_url('seerrng')}/api/v1/status", timeout=180.0)
            if "jellyfin" in state.apps:
                update_seerr_jellyfin_port(
                    jellyfin_port=own_jellyfin_port or host_port(state, "jellyfin"),
                    server_names={sys_info.primary_ip, sys_info.hostname.lower()},
                    base_url=local_url("seerrng"),
                    console=console,
                    app="seerrng",
                )
            connect_seerrng(
                state,
                arr_api_keys=arr_keys,
                lan_ip=sys_info.primary_ip,
                base_url=local_url("seerrng"),
                abs_server=find_audiobookshelf(),
                login=admin_creds,
                console=console,
            )
        except Exception as exc:  # it changes quickly, so never let it stop the install
            console.print(
                f"[yellow]![/yellow] SeerrNG was skipped: {exc}. Check `docker logs seerrng`, "
                "then re-run the installer."
            )

    if "homepage" in state.apps:
        configure_homepage(
            state,
            primary_ip=sys_info.primary_ip,
            arr_api_keys=arr_keys,
            sabnzbd_api_key=sab_key,
            qbittorrent_creds=qbit_creds,
            bazarr_api_key=bazarr_key,
            console=console,
        )

    save_state(state)

    console.rule("[bold cyan]Phase 5: Verification[/bold cyan]")
    report = run_verification(state, primary_ip=sys_info.primary_ip, console=console)
    return 0 if report.all_critical_ok else 1


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(
        prog="arr-installer",
        description="Guided TRaSH-Guides *arr stack installer & configurator for Ubuntu Server",
    )
    parser.add_argument(
        "--dry-run",
        action="store_true",
        help="Preview all changes without modifying the system or starting containers",
    )
    parser.add_argument(
        "--config",
        type=Path,
        default=None,
        help="Run non-interactively using a JSON configuration file",
    )
    args = parser.parse_args(argv)

    # Rich colors paths magenta by default. The classic PowerShell window maps magenta to its
    # own background color, which makes that text invisible.
    console = Console(highlight=False)
    try:
        sys_info = detect_system_info()
        existing = load_state()

        if args.config:
            result = _load_non_interactive(args.config, existing, sys_info)
        else:
            # Ensure NFS/SMB tools exist before interactive NAS discovery runs
            ensure_system_packages(console, dry_run=args.dry_run)
            result = run_wizard(sys_info, existing, console)

        return execute_deployment(
            result,
            existing,
            sys_info,
            console,
            dry_run=args.dry_run,
        )
    except KeyboardInterrupt:
        console.print("\n[yellow]Cancelled by user.[/yellow]")
        return 130
    except Exception as exc:
        console.print(f"\n[bold red]Error:[/bold red] {exc}")
        return 1


if __name__ == "__main__":
    sys.exit(main())
