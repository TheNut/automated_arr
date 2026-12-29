"""Interactive guided TUI wizard with checkboxes, NAS discovery, and migration prompts."""

from __future__ import annotations

import ipaddress
import re
import socket
from dataclasses import dataclass
from functools import partial
from pathlib import Path

import questionary
import questionary.prompts.common as _q_common
from questionary import Choice, Separator, Style
from rich.console import Console
from rich.panel import Panel
from rich.table import Table

from arr_installer.constants import (
    DEFAULT_LOCAL_INCOMPLETE_DIR,
    DEFAULT_LOCAL_MEDIA_DIR,
    DEFAULT_NAS_MOUNT_POINT,
    GATEWAY_DIR,
    RECYCLARR_PRESETS,
)
from arr_installer.docker.compose import can_change_jellyfin_port, current_port, existing_jellyfin_port, read_qbittorrent_login
from arr_installer.docker.registry import APP_ORDER, APP_REGISTRY, VPN_ROUTABLE_APPS, host_port, port_error
from arr_installer.docker.vpn import (
    VPN_PROVIDER_ORDER,
    VPN_PROVIDERS,
    fetch_nordvpn_wireguard_key,
    import_gateway_config,
    missing_credentials,
    parse_wireguard_conf,
    pia_region_lacks_port_forwarding,
    read_gateway_env,
)
from arr_installer.models import (
    IndexerSpec,
    MigrationAction,
    NasConfig,
    NasShare,
    RuntimeSecrets,
    StackState,
    StateDiff,
    StorageConfig,
    VpnConfig,
)
from arr_installer.state import diff_states
from arr_installer.system.nas import (
    check_nas_reachable,
    discover_nfs_shares,
    discover_smb_shares,
)
from arr_installer.system.storage import directory_has_files
from arr_installer.system.ubuntu import SystemInfo

# Render unmistakable [✓] / [ ] ticks instead of ● / ○ dots
_q_common.INDICATOR_SELECTED = "[✓]"
_q_common.INDICATOR_UNSELECTED = "[ ]"

# Explicit `noreverse` prevents prompt_toolkit's default solid-block highlight on ticked items
_STYLE = Style(
    [
        ("qmark", "fg:#00d7af bold"),
        ("question", "bold"),
        ("answer", "fg:#5fd7ff bold"),
        ("pointer", "fg:#00d7ff bold"),
        ("highlighted", "fg:#00d7ff bold noreverse"),
        ("selected", "fg:#5fd787 noreverse"),
        ("text", "noreverse"),
        ("separator", "fg:#808080 bold"),
        ("instruction", "fg:#808080"),
    ]
)

_INDEXER_PRESETS: list[tuple[str, str, str, bool, str]] = [
    # (schema_name, display_name, protocol, needs_api_key, description)
    ("NZBgeek", "NZBgeek", "usenet", True, "Popular Usenet indexer (API key)"),
    ("NzbPlanet", "NzbPlanet", "usenet", True, "Usenet indexer (API key)"),
    ("DrunkenSlug", "DrunkenSlug", "usenet", True, "Usenet indexer (API key)"),
    ("NZBFinder", "NZBFinder", "usenet", True, "Usenet indexer (API key)"),
    ("DOGnzb", "DOGnzb", "usenet", True, "Usenet indexer (API key)"),
    ("altHUB", "altHUB", "usenet", True, "Usenet indexer (API key)"),
    ("Generic Newznab", "Custom Newznab", "usenet", True, "Any other Newznab Usenet indexer (URL + API key)"),
    ("YTS", "YTS", "torrent", False, "Public movie torrent indexer (no API key needed)"),
    ("EZTV", "EZTV", "torrent", False, "Public TV torrent indexer (no API key needed)"),
    ("1337x", "1337x", "torrent", False, "Public general torrent indexer (no API key needed)"),
    ("Nyaa.si", "Nyaa.si", "torrent", False, "Public anime torrent indexer (no API key needed)"),
    ("Generic Torznab", "Custom Torznab", "torrent", True, "Any private/custom Torznab indexer (URL + API key)"),
]


@dataclass
class WizardResult:
    """Output collected from the interactive wizard."""

    state: StackState
    secrets: RuntimeSecrets
    diff: StateDiff
    migration_action: MigrationAction = "skip"
    purge_removed_configs: bool = False


def _ask(question: questionary.Question):
    """Execute a questionary prompt and exit cleanly on Ctrl+C."""
    answer = question.ask()
    if answer is None:
        raise KeyboardInterrupt("Wizard cancelled by user.")
    return answer


def _prompt_vpn_mode(existing: StackState | None) -> bool:
    """Ask upfront whether to deploy standard stack or Gluetun VPN-protected stack."""
    has_vpn = existing.vpn.enabled if existing else import_gateway_config() is not None
    default_mode = "vpn" if has_vpn else "standard"
    mode = _ask(
        questionary.select(
            "Choose your installation mode:",
            choices=[
                Choice(
                    "Standard *arr Stack (No VPN — classic setup)",
                    value="standard",
                ),
                Choice(
                    "VPN-Protected *arr Stack with Gluetun kill-switch (routes the apps you pick through a VPN)",
                    value="vpn",
                ),
            ],
            default=default_mode,
            style=_STYLE,
        )
    )
    return mode == "vpn"


def _validate_apps(apps: list[str]) -> bool | str:
    if "seerr" in apps and "seerrng" in apps:
        return "Choose either Seerr or SeerrNG, not both"
    return True


def _prompt_apps(existing: StackState | None, *, vpn_enabled: bool = False) -> list[str]:
    selected_defaults = set(existing.apps) if existing else None
    choices: list[Choice] = []
    for app_id in APP_ORDER:
        app = APP_REGISTRY[app_id]
        port_tag = f"[:{app.port}]" if app.port else "[cron]"
        if selected_defaults is not None:
            checked = app_id in selected_defaults
        else:
            checked = app.default_selected or (vpn_enabled and app_id == "qbittorrent")
        choices.append(
            Choice(
                title=f"{app.name:<11} {port_tag:<8} {app.description}",
                value=app_id,
                checked=checked,
            )
        )

    while True:
        apps: list[str] = _ask(
            questionary.checkbox(
                "Select the programs to install:",
                choices=choices,
                instruction="(↑/↓ move, SPACE to tick [✓] / untick [ ], ENTER to confirm)",
                validate=_validate_apps,
                style=_STYLE,
            )
        )
        if apps:
            return apps
        print("Please select at least one program.")


def _validate_subnets(value: str) -> bool | str:
    try:
        for part in value.split(","):
            ipaddress.ip_network(part.strip())
    except ValueError:
        return "Enter a subnet such as 192.168.1.0/24 (separate several with commas)"
    return True


def _prompt_vpn_config(
    existing: StackState | None,
    apps: list[str],
    secrets: RuntimeSecrets,
    sys_info: SystemInfo,
    console: Console,
) -> VpnConfig:
    """Collect Gluetun VPN provider, protocol, routing, and credentials."""
    imported = None if (existing and existing.vpn.enabled) else import_gateway_config()
    prev = imported or (existing.vpn if existing else VpnConfig())
    if imported:
        console.print(f"[green]✓[/green] Found your existing VPN gateway in {GATEWAY_DIR}; using its settings as defaults.")

    console.print(
        Panel.fit(
            "[bold cyan]Gluetun VPN Kill-Switch Configuration[/bold cyan]\n"
            "Routed apps share the [bold]vpngateway[/bold] container's network — if the VPN tunnel drops, "
            "all torrent traffic is blocked automatically.\n"
            "• Routed apps keep their usual ports, published on vpngateway; "
            "host torrent port [bold]6881[/bold] is closed so peers only connect via VPN.\n"
            "• Each app is given the right address for the others automatically.",
            border_style="cyan",
        )
    )

    # Which apps to route through Gluetun
    routable = [a for a in VPN_ROUTABLE_APPS if a in apps]
    routed_apps: list[str] = []
    if routable:
        routed_apps = _ask(
            questionary.checkbox(
                "Which apps should go through the VPN? (qBittorrent is the one that needs it)",
                choices=[
                    Choice(title=APP_REGISTRY[a].name, value=a, checked=a in prev.routed_apps)
                    for a in routable
                ],
                instruction="(SPACE to tick [✓] / untick [ ], ENTER to confirm)",
                style=_STYLE,
            )
        )
    if "prowlarr" in routed_apps and "flaresolverr" in apps and "flaresolverr" not in routed_apps:
        routed_apps.append("flaresolverr")
        console.print("[dim]FlareSolverr will use the VPN too, so it shares Prowlarr's IP address.[/dim]")

    # Provider selection
    prev_spec_id = prev.provider
    if prev.provider == "custom":
        prev_spec_id = "custom_wg" if prev.vpn_type == "wireguard" else "custom_ovpn"
    if prev_spec_id not in VPN_PROVIDERS:
        prev_spec_id = "protonvpn"

    spec_id: str = _ask(
        questionary.select(
            "Select your VPN provider:",
            choices=[
                Choice(title=VPN_PROVIDERS[pid].display_name, value=pid)
                for pid in VPN_PROVIDER_ORDER
            ],
            default=prev_spec_id,
            style=_STYLE,
        )
    )
    spec = VPN_PROVIDERS[spec_id]
    console.print(f"[dim]Tip: {spec.credential_hint}[/dim]")

    # Protocol selection
    if len(spec.protocols) > 1:
        default_proto = prev.vpn_type if prev.vpn_type in spec.protocols else spec.protocols[0]
        vpn_type = _ask(
            questionary.select(
                f"Select VPN protocol for {spec.gluetun_provider.title()}:",
                choices=[
                    Choice(
                        f"{p.upper()}"
                        + (" (Recommended)" if idx == 0 else ""),
                        value=p,
                    )
                    for idx, p in enumerate(spec.protocols)
                ],
                default=default_proto,
                style=_STYLE,
            )
        )
    else:
        vpn_type = spec.protocols[0]

    # ProtonVPN Free vs Paid + Port Forwarding options
    free_only = False
    port_forwarding = False
    firewall_vpn_input_ports = prev.firewall_vpn_input_ports

    if spec.supports_free_only:
        tier = _ask(
            questionary.select(
                "Which ProtonVPN plan are you using?",
                choices=[
                    Choice("Paid plan (Proton VPN Plus / Unlimited — supports P2P & Port Forwarding)", value="paid"),
                    Choice("Free tier (FREE_ONLY=on — no P2P/torrenting or port forwarding)", value="free"),
                ],
                default="free" if prev.free_only else "paid",
                style=_STYLE,
            )
        )
        free_only = tier == "free"

    if spec.supports_static_input_port:
        firewall_vpn_input_ports = _ask(
            questionary.text(
                "Optional static forwarded port (e.g. AirVPN reserved port; leave empty if none):",
                default=prev.firewall_vpn_input_ports,
                validate=lambda v: (
                    True
                    if not v.strip() or all(p.strip().isdigit() for p in v.split(","))
                    else "Enter numeric port(s) separated by commas, or leave empty"
                ),
                style=_STYLE,
            )
        ).strip()

    # Offer to keep credentials already saved in the gateway's .env
    reuse_creds = False
    if prev.enabled and prev.provider == spec.gluetun_provider and prev.vpn_type == vpn_type:
        candidate = VpnConfig(enabled=True, provider=spec.gluetun_provider, vpn_type=vpn_type)
        missing = missing_credentials(candidate, read_gateway_env(vpn=candidate))
        if spec.id == "custom_ovpn" and not (GATEWAY_DIR / "gluetun" / "custom.conf").exists():
            missing.append("custom.conf")
        if missing:
            console.print(f"[dim]Not set yet in {GATEWAY_DIR / '.env'}: {', '.join(missing)}[/dim]")
        else:
            reuse_creds = _ask(
                questionary.confirm(
                    f"Keep the VPN credentials already saved in {GATEWAY_DIR / '.env'}?",
                    default=True,
                    style=_STYLE,
                )
            )

    custom_ovpn_path = prev.custom_openvpn_config_path
    if not reuse_creds:
        if vpn_type == "wireguard":
            _prompt_wireguard_credentials(spec, secrets, console)
        else:
            if spec.id == "custom_ovpn":
                src = _ask(
                    questionary.text(
                        "Path to your custom .ovpn / .conf file on this server:",
                        default=custom_ovpn_path,
                        validate=lambda v: (
                            True
                            if v.strip() and Path(v.strip()).expanduser().is_file()
                            else "File not found — enter a valid .ovpn file path"
                        ),
                        style=_STYLE,
                    )
                ).strip()
                resolved = str(Path(src).expanduser())
                secrets.vpn_custom_openvpn_src = resolved
                custom_ovpn_path = resolved
                secrets.vpn_openvpn_user = _ask(
                    questionary.text(
                        "OpenVPN username (leave empty if embedded in .ovpn):",
                        style=_STYLE,
                    )
                ).strip()
                if secrets.vpn_openvpn_user:
                    secrets.vpn_openvpn_password = _ask(
                        questionary.password("OpenVPN password:", style=_STYLE)
                    )
            else:
                secrets.vpn_openvpn_user = _ask(
                    questionary.text(
                        f"{spec.gluetun_provider.title()} OpenVPN service username:",
                        validate=lambda v: True if v.strip() else "Username cannot be empty",
                        style=_STYLE,
                    )
                ).strip()
                secrets.vpn_openvpn_password = _ask(
                    questionary.password(
                        f"{spec.gluetun_provider.title()} OpenVPN service password:",
                        validate=lambda v: True if v.strip() else "Password cannot be empty",
                        style=_STYLE,
                    )
                )

    # Server location filter (not needed for custom configs)
    server_countries = ""
    server_regions = ""
    if spec.gluetun_provider != "custom":
        if spec.uses_regions:
            server_regions = _ask(
                questionary.text(
                    "VPN Server Region (e.g. CA Toronto, Netherlands — leave empty for auto):",
                    default=prev.server_regions,
                    style=_STYLE,
                )
            ).strip()
        else:
            server_countries = _ask(
                questionary.text(
                    "VPN Server Country (e.g. Netherlands, Switzerland, United States — leave empty for auto):",
                    default=prev.server_countries,
                    style=_STYLE,
                )
            ).strip()

    if pia_region_lacks_port_forwarding(spec.gluetun_provider, server_regions):
        console.print("[dim]Port forwarding left off: PIA doesn't offer it on US servers.[/dim]")
    elif spec.supports_port_forwarding and vpn_type in spec.port_forwarding_protocols and not free_only:
        port_forwarding = _ask(
            questionary.confirm(
                "Enable VPN Port Forwarding (auto-updates qBittorrent listen port)?",
                default=prev.port_forwarding if prev.enabled else True,
                style=_STYLE,
            )
        )

    default_subnet = sys_info.lan_subnet
    prev_subnet = prev.outbound_subnets
    if (
        not prev.enabled
        or not prev_subnet
        or prev_subnet == "192.168.0.0/16,10.0.0.0/8,172.16.0.0/12"
    ):
        prev_subnet = default_subnet
    outbound_subnets = _ask(
        questionary.text(
            "Your LAN subnet (devices allowed to reach the VPN-routed apps):",
            default=prev_subnet,
            validate=_validate_subnets,
            style=_STYLE,
        )
    ).replace(" ", "")

    return VpnConfig(
        enabled=True,
        provider=spec.gluetun_provider,
        vpn_type=vpn_type,
        server_countries=server_countries,
        server_regions=server_regions,
        port_forwarding=port_forwarding,
        free_only=free_only,
        firewall_vpn_input_ports=firewall_vpn_input_ports,
        routed_apps=routed_apps,
        outbound_subnets=outbound_subnets,
        custom_openvpn_config_path=custom_ovpn_path,
    )


def _prompt_wireguard_credentials(
    spec,
    secrets: RuntimeSecrets,
    console: Console,
) -> None:
    """Prompt for WireGuard credentials, with .conf file import & NordVPN token exchange."""
    if spec.supports_nord_token_exchange:
        method = _ask(
            questionary.select(
                "How would you like to provide your NordVPN WireGuard private key?",
                choices=[
                    Choice("Fetch automatically from a NordVPN Access Token (easiest)", value="token"),
                    Choice("Paste WIREGUARD_PRIVATE_KEY directly", value="manual"),
                ],
                style=_STYLE,
            )
        )
        if method == "token":
            while True:
                token = _ask(
                    questionary.password(
                        "Paste your NordVPN Access Token:",
                        validate=lambda v: True if v.strip() else "Token cannot be empty",
                        style=_STYLE,
                    )
                ).strip()
                try:
                    with console.status("Exchanging NordVPN token for WireGuard private key..."):
                        secrets.vpn_wireguard_private_key = fetch_nordvpn_wireguard_key(token)
                    console.print("[green]✓[/green] Retrieved NordVPN WireGuard private key.")
                    return
                except Exception as exc:
                    console.print(f"[red]Failed to fetch key from NordVPN API:[/red] {exc}")
                    retry = _ask(
                        questionary.confirm("Try again?", default=True, style=_STYLE)
                    )
                    if not retry:
                        break

    parsed: dict[str, str] = {}
    if spec.wg_needs_addresses or spec.wg_needs_endpoint or spec.id == "protonvpn":
        input_method = _ask(
            questionary.select(
                "How would you like to enter WireGuard settings?",
                choices=[
                    Choice("Paste Private Key / fields manually", value="manual"),
                    Choice("Import from a downloaded WireGuard .conf file on this server", value="file"),
                ],
                default="file" if spec.wg_needs_endpoint else "manual",
                style=_STYLE,
            )
        )
        if input_method == "file":
            conf_path = _ask(
                questionary.text(
                    "Path to WireGuard .conf file:",
                    validate=lambda v: (
                        True
                        if v.strip() and Path(v.strip()).expanduser().is_file()
                        else "File not found — enter a valid .conf path"
                    ),
                    style=_STYLE,
                )
            ).strip()
            parsed = parse_wireguard_conf(
                Path(conf_path).expanduser().read_text(encoding="utf-8", errors="ignore")
            )
            if parsed.get("private_key"):
                console.print("[green]✓[/green] Imported WireGuard fields from .conf file.")

    if parsed.get("private_key"):
        secrets.vpn_wireguard_private_key = parsed["private_key"]
    else:
        secrets.vpn_wireguard_private_key = _ask(
            questionary.password(
                "WireGuard Private Key (PrivateKey from your provider config):",
                validate=lambda v: True if v.strip() else "Private key cannot be empty",
                style=_STYLE,
            )
        ).strip()

    if spec.wg_needs_addresses:
        if parsed.get("addresses"):
            secrets.vpn_wireguard_addresses = parsed["addresses"]
        else:
            secrets.vpn_wireguard_addresses = _ask(
                questionary.text(
                    "WireGuard Address CIDR (e.g. 10.64.0.2/32 from your .conf):",
                    validate=lambda v: True if "/" in v.strip() else "Include CIDR mask (e.g. 10.64.0.2/32)",
                    style=_STYLE,
                )
            ).strip()

    if spec.wg_needs_endpoint:
        secrets.vpn_wireguard_public_key = parsed.get("public_key") or _ask(
            questionary.text(
                "WireGuard Server Public Key:",
                validate=lambda v: True if v.strip() else "Public key cannot be empty",
                style=_STYLE,
            )
        ).strip()
        secrets.vpn_wireguard_endpoint_ip = parsed.get("endpoint_ip") or _ask(
            questionary.text(
                "WireGuard Server Endpoint IP (numeric IP, e.g. 198.51.100.1):",
                validate=lambda v: True if v.strip() else "Endpoint IP cannot be empty",
                style=_STYLE,
            )
        ).strip()
        secrets.vpn_wireguard_endpoint_port = parsed.get("endpoint_port") or _ask(
            questionary.text(
                "WireGuard Server Endpoint Port:",
                default="51820",
                validate=lambda v: True if v.strip().isdigit() else "Enter a numeric port",
                style=_STYLE,
            )
        ).strip()

    if spec.wg_optional_preshared_key:
        if parsed.get("preshared_key"):
            secrets.vpn_wireguard_preshared_key = parsed["preshared_key"]
        elif not parsed:
            secrets.vpn_wireguard_preshared_key = _ask(
                questionary.password(
                    "Optional WireGuard Preshared Key (press Enter to skip):",
                    style=_STYLE,
                )
            ).strip()


def _prompt_nas_storage(
    existing_nas: NasConfig | None,
    secrets: RuntimeSecrets,
    console: Console,
) -> NasConfig:
    default_host = existing_nas.host if existing_nas else ""
    while True:
        host: str = _ask(
            questionary.text(
                "Enter your NAS IP address or hostname:",
                default=default_host,
                validate=lambda v: True if v.strip() else "Host/IP cannot be empty",
                style=_STYLE,
            )
        ).strip()

        with console.status(f"Checking connectivity to {host}..."):
            reachable = check_nas_reachable(host)

        if not reachable:
            retry = _ask(
                questionary.confirm(
                    f"Could not reach {host} on NFS/SMB/ICMP. Try a different IP?",
                    default=True,
                    style=_STYLE,
                )
            )
            if retry:
                continue

        discovered: list[NasShare] = []

        # 1. Discover NFS shares
        with console.status(f"Scanning NFS exports on {host}..."):
            nfs_shares, nfs_err = discover_nfs_shares(host)
        if nfs_shares:
            console.print(f"[green]✓[/green] Found {len(nfs_shares)} NFS export(s).")
            discovered.extend(nfs_shares)
        elif nfs_err:
            console.print(f"[dim]NFS scan: {nfs_err}[/dim]")

        # 2. Discover SMB shares (guest first, then optionally with credentials)
        smb_username = existing_nas.smb_username if existing_nas else ""
        smb_guest = True
        with console.status(f"Scanning SMB shares on {host} (guest)..."):
            smb_shares, smb_err = discover_smb_shares(host, guest=True)

        if smb_shares:
            console.print(f"[green]✓[/green] Found {len(smb_shares)} SMB share(s) via guest.")
            discovered.extend(smb_shares)
        else:
            try_auth = _ask(
                questionary.confirm(
                    "Probe SMB shares with a username & password?",
                    default=(not bool(discovered)),
                    style=_STYLE,
                )
            )
            if try_auth:
                smb_guest = False
                smb_username = _ask(
                    questionary.text(
                        "SMB username:",
                        default=smb_username,
                        validate=lambda v: True if v.strip() else "Username required",
                        style=_STYLE,
                    )
                ).strip()
                secrets.smb_password = _ask(
                    questionary.password("SMB password:", style=_STYLE)
                )
                with console.status(f"Scanning SMB shares on {host} as {smb_username}..."):
                    smb_shares, smb_err = discover_smb_shares(
                        host,
                        username=smb_username,
                        password=secrets.smb_password,
                        guest=False,
                    )
                if smb_shares:
                    console.print(
                        f"[green]✓[/green] Found {len(smb_shares)} SMB share(s) as {smb_username}."
                    )
                    discovered.extend(smb_shares)
                elif smb_err:
                    console.print(f"[yellow]![/yellow] SMB scan failed: {smb_err}")

        # Let user choose from discovered shares OR enter manually
        share_choices: list[Choice] = [
            Choice(title=s.display_label, value=s) for s in discovered
        ]
        share_choices.append(
            Choice(title="Enter share path manually...", value="MANUAL")
        )
        share_choices.append(
            Choice(title="Re-scan / enter a different NAS IP", value="RESCAN")
        )

        picked = _ask(
            questionary.select(
                f"Select the shared folder on {host} to use for your *arr stack:",
                choices=share_choices,
                style=_STYLE,
            )
        )

        if picked == "RESCAN":
            continue

        if picked == "MANUAL":
            proto = _ask(
                questionary.select(
                    "Protocol:",
                    choices=[
                        Choice("NFS (Recommended for Linux hardlinks)", "nfs"),
                        Choice("SMB / CIFS", "smb"),
                    ],
                    style=_STYLE,
                )
            )
            share_path = _ask(
                questionary.text(
                    "Share path (e.g. /volume1/media for NFS or media for SMB):",
                    validate=lambda v: True if v.strip() else "Share path required",
                    style=_STYLE,
                )
            ).strip()
            selected_share = NasShare(protocol=proto, host=host, share_path=share_path)
        else:
            selected_share = picked

        # If SMB was chosen via guest scan, ask if mount requires auth credentials
        if selected_share.protocol == "smb" and smb_guest:
            needs_creds = _ask(
                questionary.confirm(
                    "Does mounting this SMB share require a username and password?",
                    default=True,
                    style=_STYLE,
                )
            )
            if needs_creds:
                smb_guest = False
                smb_username = _ask(
                    questionary.text(
                        "SMB username:",
                        default=smb_username,
                        validate=lambda v: True if v.strip() else "Username required",
                        style=_STYLE,
                    )
                ).strip()
                secrets.smb_password = _ask(
                    questionary.password("SMB password:", style=_STYLE)
                )

        default_mp = (
            existing_nas.mount_point if existing_nas else str(DEFAULT_NAS_MOUNT_POINT)
        )
        mount_point = _ask(
            questionary.text(
                "Local mount point on this Ubuntu server:",
                default=default_mp,
                validate=lambda v: True if v.strip().startswith("/") else "Use an absolute path",
                style=_STYLE,
            )
        ).strip()

        default_sub = existing_nas.subfolder if existing_nas else ""
        subfolder = _ask(
            questionary.text(
                "Optional subfolder inside the NAS share (leave empty to use share root):",
                default=default_sub,
                style=_STYLE,
            )
        ).strip().strip("/")

        return NasConfig(
            protocol=selected_share.protocol,
            host=host,
            share_path=selected_share.share_path,
            mount_point=mount_point,
            subfolder=subfolder,
            smb_username=smb_username if selected_share.protocol == "smb" else "",
            smb_guest=smb_guest if selected_share.protocol == "smb" else False,
        )


def _prompt_storage(
    existing: StackState | None,
    apps: list[str],
    secrets: RuntimeSecrets,
    console: Console,
) -> StorageConfig:
    prev = existing.storage if existing else StorageConfig()

    mode = _ask(
        questionary.select(
            "Where do you want to store your media & downloads?",
            choices=[
                Choice(
                    "Folder on this server (including a NAS share that is already mounted)",
                    value="local",
                ),
                Choice(
                    "NAS server (auto-discover NFS & SMB shared folders)",
                    value="nas",
                ),
            ],
            default=prev.mode,
            style=_STYLE,
        )
    )

    if mode == "local":
        default_local = prev.local_path or str(DEFAULT_LOCAL_MEDIA_DIR)
        local_path = _ask(
            questionary.text(
                "Enter the local folder path for media & downloads:",
                default=default_local,
                validate=lambda v: True if v.strip().startswith("/") else "Use an absolute path",
                style=_STYLE,
            )
        ).strip()
        return StorageConfig(
            mode="local",
            local_path=local_path,
            nas=None,
            sabnzbd_incomplete_mode="media_root",
            sabnzbd_local_incomplete_path=prev.sabnzbd_local_incomplete_path,
        )

    # NAS mode
    nas_cfg = _prompt_nas_storage(prev.nas, secrets, console)

    incomplete_mode = prev.sabnzbd_incomplete_mode
    local_inc_path = prev.sabnzbd_local_incomplete_path or str(
        DEFAULT_LOCAL_INCOMPLETE_DIR
    )
    if "sabnzbd" in apps:
        incomplete_mode = _ask(
            questionary.select(
                "Where should SABnzbd store its 'incomplete' downloads while unpacking?",
                choices=[
                    Choice(
                        "Mini PC local SSD (faster RAR repair/unpack; completed files move to NAS)",
                        value="local_ssd",
                    ),
                    Choice(
                        "NAS share (/data/usenet/incomplete — keeps all download I/O on the NAS)",
                        value="media_root",
                    ),
                ],
                default=incomplete_mode,
                style=_STYLE,
            )
        )
        if incomplete_mode == "local_ssd":
            local_inc_path = _ask(
                questionary.text(
                    "Local SSD folder for SABnzbd incomplete downloads:",
                    default=local_inc_path,
                    validate=lambda v: True if v.strip().startswith("/") else "Use an absolute path",
                    style=_STYLE,
                )
            ).strip()

    return StorageConfig(
        mode="nas",
        local_path=prev.local_path,
        nas=nas_cfg,
        sabnzbd_incomplete_mode=incomplete_mode,
        sabnzbd_local_incomplete_path=local_inc_path,
    )


_FOLDER_RE = re.compile(r"[A-Za-z0-9][A-Za-z0-9 ._-]*(/[A-Za-z0-9][A-Za-z0-9 ._-]*)*")


def _validate_folder(value: str) -> bool | str:
    if _FOLDER_RE.fullmatch(value.strip().strip("/")):
        return True
    return "Enter a folder inside the media folder, such as Movies or media/movies"


def _validate_audiobooks_folder(books: str, value: str) -> bool | str:
    folder = value.strip().strip("/")
    if f"{folder}/".startswith(f"{books}/") or f"{books}/".startswith(f"{folder}/"):
        return "Ebooks and audiobooks need separate folders, not one inside the other"
    return _validate_folder(value)


def _suggest_folder(root: Path, saved: str, default: str, candidates: tuple[str, ...]) -> str:
    """Prefer a saved choice, then a folder that already exists, then the TRaSH default."""
    if saved != default:
        return saved
    return next((c for c in (default, *candidates) if (root / c).is_dir()), default)


def _prompt_media_folders(storage: StorageConfig, apps: list[str], *, rerun: bool) -> None:
    """Ask which folders inside the media root hold movies, TV, music, books and downloads."""
    root = Path(storage.media_root)
    # New audiobooks get their own subfolder, so an existing collection stays as it is
    audiobooks = [
        f"{name}/Other" for name in ("AudioBooks", "Audiobooks", "audiobooks") if (root / name).is_dir()
    ]
    questions = (
        ("radarr", "movies_dir", "movies", ("Movies", "Movie", "movies", "movie")),
        ("sonarr", "tv_dir", "TV series", ("TV", "Tv", "tv", "Shows", "Series")),
        ("lidarr", "music_dir", "music", ("Music", "music")),
        ("chaptarr", "books_dir", "ebooks", ("Books", "books", "Ebooks", "eBooks", "ebooks")),
        ("chaptarr", "audiobooks_dir", "new audiobooks", ()),
        ("qbittorrent", "downloads_dir", "torrent downloads", ("downloads", "Downloads")),
    )
    defaults = StorageConfig()
    library_exists = False
    for app, attribute, label, candidates in questions:
        if app not in apps:
            continue
        default = _suggest_folder(
            root, getattr(storage, attribute), getattr(defaults, attribute), candidates
        )
        validate = _validate_folder
        if attribute == "audiobooks_dir":
            if default == defaults.audiobooks_dir and audiobooks and not (root / default).is_dir():
                default = audiobooks[0]
            validate = partial(_validate_audiobooks_folder, storage.books_dir)
        answer = _ask(
            questionary.text(
                f"Folder for {label}, inside {root}:",
                default=default,
                validate=validate,
                style=_STYLE,
            )
        )
        folder = answer.strip().strip("/")
        setattr(storage, attribute, folder)
        if app != "qbittorrent" and (root / folder).is_dir():
            library_exists = True

    if library_exists or rerun:
        storage.library_readonly = _ask(
            questionary.confirm(
                "Is part of your existing library read-only? "
                "(Yes turns off quality upgrades, which have to delete the old file)",
                default=storage.library_readonly,
                style=_STYLE,
            )
        )


def _port_in_use(port: int) -> bool:
    with socket.socket() as sock:
        sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
        try:
            sock.bind(("0.0.0.0", port))
        except OSError:
            return True
    return False


def _prompt_ports(
    existing: StackState | None, apps: list[str], vpn: VpnConfig, console: Console
) -> dict[str, int]:
    """Ask for Web UI ports. Returns only the ports that differ from the defaults."""
    fixed_jellyfin = "jellyfin" in apps and not can_change_jellyfin_port()
    reserved = {existing_jellyfin_port() or 8096: "your Jellyfin"} if fixed_jellyfin else {}
    labels = {
        app: APP_REGISTRY[app].name
        for app in apps
        if APP_REGISTRY[app].port and not (app == "jellyfin" and fixed_jellyfin)
    }
    if vpn.enabled:
        labels["gluetun"] = "VPN gateway control"

    trial = StackState(apps=[a for a in labels if a != "gluetun"], vpn=vpn)
    defaults = {app: host_port(trial, app) for app in labels}
    installed = {app: port for app in labels if (port := current_port(app))}
    # Apps being removed are stopped before the new ones start
    leaving = [app for app in (existing.apps if existing else []) if app not in apps]
    freed = {current_port(app) for app in leaving}
    inherited: dict[str, int] = {}
    for new, old in (("seerrng", "seerr"), ("seerr", "seerrng")):
        if new in apps and old in leaving and new not in installed and (port := current_port(old)):
            inherited[new] = port  # one replaces the other, so its address stays the same
    # What is in place now wins, so changes made in Dockge are kept
    ports = defaults | (existing.ports if existing else {}) | inherited | installed
    ports = {app: ports[app] for app in labels}

    def problem(app: str, port: int) -> str | None:
        if port not in installed.values() and port not in freed and _port_in_use(port):
            return f"Port {port} is already used by something else on this server"
        trial.ports = ports | {app: port}
        return port_error(trial, reserved=reserved)

    customize = _ask(
        questionary.confirm(
            "Customize ports? (now: "
            + ", ".join(f"{labels[app]} {port}" for app, port in ports.items())
            + ")",
            default=False,
            style=_STYLE,
        )
    )
    if customize and fixed_jellyfin:
        console.print(
            "[yellow]![/yellow] Jellyfin's port can't be changed here, because its compose file "
            "doesn't set it as a plain port number. Change it in Dockge instead."
        )
    while customize:
        for app, label in labels.items():
            ports[app] = int(
                _ask(
                    questionary.text(
                        f"{label} port:",
                        default=str(ports[app]),
                        validate=lambda v: (
                            True
                            if v.strip().isdigit() and 1 <= int(v) <= 65535
                            else "Enter a number from 1 to 65535"
                        ),
                        style=_STYLE,
                    )
                )
            )
        # Checked together at the end, so two apps can swap ports
        errors = list(dict.fromkeys(filter(None, (problem(a, ports[a]) for a in labels))))
        if not errors:
            break
        for error in errors:
            console.print(f"[red]{error}. Please choose again.[/red]")

    while not customize and (bad := [a for a in labels if problem(a, ports[a])]):
        app = bad[0]
        console.print(f"[yellow]![/yellow] {problem(app, ports[app])}.")
        ports[app] = int(
            _ask(
                questionary.text(
                    f"Choose another port for {labels[app]}:",
                    validate=lambda v, app=app: (
                        (problem(app, int(v)) or True) if v.strip().isdigit() else "Enter a number"
                    ),
                    style=_STYLE,
                )
            )
        )
    return {app: port for app, port in ports.items() if port != defaults[app]}


def _prompt_owner_ids(
    existing: StackState | None, storage: StorageConfig, sys_info: SystemInfo
) -> tuple[int, int]:
    """Ask which user and group IDs the apps should run as."""
    if existing:
        uid, gid = existing.puid, existing.pgid
    else:
        uid, gid = sys_info.default_uid, sys_info.default_gid
        try:
            owner = (Path(storage.media_root) / storage.downloads_dir).stat()
            if owner.st_uid != 0:
                uid, gid = owner.st_uid, owner.st_gid
        except OSError:
            pass

    def valid(value: str) -> bool | str:
        return True if value.strip().isdigit() and int(value) > 0 else "Enter a number above 0"

    answers = [
        _ask(
            questionary.text(
                f"{label} the apps run as (must be able to write to your media folders):",
                default=str(default),
                validate=valid,
                style=_STYLE,
            )
        )
        for label, default in (("User ID (PUID)", uid), ("Group ID (PGID)", gid))
    ]
    return int(answers[0]), int(answers[1])


def _render_summary(
    result: WizardResult,
    sys_info: SystemInfo,
    console: Console,
) -> None:
    state = result.state
    diff = result.diff

    table = Table(title="Deployment Plan Summary", show_header=True, header_style="bold cyan")
    table.add_column("Setting", style="bold")
    table.add_column("Value")

    table.add_row("Host", f"{sys_info.os_pretty_name} ({sys_info.primary_ip})")
    table.add_row("Selected Apps", ", ".join(APP_REGISTRY[a].name for a in state.apps))
    if state.vpn.enabled:
        routed = ", ".join(APP_REGISTRY[a].name for a in state.vpn.routed_apps if a in state.apps) or "None"
        loc = state.vpn.server_countries or state.vpn.server_regions or "Auto"
        pf_note = ", Port Forwarding=ON" if state.vpn.port_forwarding else ""
        free_note = ", Free tier" if state.vpn.free_only else ""
        table.add_row(
            "VPN Kill-Switch (Gluetun)",
            f"{state.vpn.provider} ({state.vpn.vpn_type.upper()}, location={loc}{pf_note}{free_note}) "
            f"→ routing: {routed}",
        )
    else:
        table.add_row("VPN Kill-Switch (Gluetun)", "Disabled (Standard mode)")
    if diff.added_apps and not diff.is_first_install:
        table.add_row("Apps to Add", f"[green]{', '.join(diff.added_apps)}[/green]")
    if diff.removed_apps:
        table.add_row("Apps to Remove", f"[red]{', '.join(diff.removed_apps)}[/red]")

    if state.storage.mode == "nas" and state.storage.nas:
        nas = state.storage.nas
        table.add_row(
            "Storage (NAS)",
            f"{nas.protocol.upper()}://{nas.host}{':' if nas.protocol == 'nfs' else '/'}"
            f"{nas.share_path} → {state.storage.media_root}",
        )
    else:
        table.add_row("Storage (Local)", state.storage.media_root)

    folders = {
        "radarr": ("Movies", state.storage.movies_dir),
        "sonarr": ("TV", state.storage.tv_dir),
        "lidarr": ("Music", state.storage.music_dir),
        "chaptarr": ("Ebooks", f"{state.storage.books_dir}, Audiobooks={state.storage.audiobooks_dir}"),
        "qbittorrent": ("Downloads", state.storage.downloads_dir),
    }
    used = [f"{label}={folder}" for app, (label, folder) in folders.items() if app in state.apps]
    if used:
        table.add_row("Media Folders", ", ".join(used))
    if state.storage.library_readonly:
        table.add_row("Quality Upgrades", "Off (existing library is read-only)")

    if "sabnzbd" in state.apps:
        inc_desc = (
            f"Mini PC SSD ({state.storage.sabnzbd_local_incomplete_path} → /incomplete)"
            if state.storage.sabnzbd_download_dir_container == "/incomplete"
            else f"Unified storage ({state.storage.media_root}/usenet/incomplete → /data/usenet/incomplete)"
        )
        table.add_row("SABnzbd Incomplete", inc_desc)

    if diff.storage_changed and diff.old_media_root:
        table.add_row(
            "Storage Migration",
            f"{diff.old_media_root} → {diff.new_media_root} (action: {result.migration_action})",
        )

    if state.ports:
        custom = [
            f"{'VPN gateway control' if app == 'gluetun' else APP_REGISTRY[app].name}={port}"
            for app, port in state.ports.items()
        ]
        table.add_row("Custom Ports", ", ".join(custom))

    table.add_row("User / Permissions", f"PUID={state.puid}, PGID={state.pgid}, UMASK=002")
    auth_desc = (
        f"{state.admin_username} / •••••••• (applied to all selected web apps)"
        if result.secrets.admin_password
        else f"{state.admin_username} (preserving existing passwords)"
    )
    table.add_row("Web UI Login", auth_desc)
    table.add_row("Timezone", state.timezone)
    if "recyclarr" in state.apps and ("radarr" in state.apps or "sonarr" in state.apps):
        table.add_row("TRaSH Preset (Recyclarr)", RECYCLARR_PRESETS.get(state.recyclarr_preset, state.recyclarr_preset))
    own_jellyfin_port = existing_jellyfin_port() if "jellyfin" in state.apps else None
    if own_jellyfin_port:
        new_port = state.ports.get("jellyfin", own_jellyfin_port)
        table.add_row(
            "Jellyfin",
            f"Existing stack on port {own_jellyfin_port}, "
            + ("left unchanged" if new_port == own_jellyfin_port else f"port changes to {new_port}"),
        )
    elif "jellyfin" in state.apps:
        hw = "Enabled (/dev/dri)" if state.jellyfin_hw_transcoding and sys_info.has_dri else "Disabled"
        table.add_row("Jellyfin HW Transcoding", hw)
    if result.secrets.usenet_host:
        ssl_tag = "SSL" if result.secrets.usenet_ssl else "plain"
        table.add_row(
            "SABnzbd Usenet Server",
            f"{result.secrets.usenet_host}:{result.secrets.usenet_port} "
            f"({ssl_tag}, {result.secrets.usenet_connections} connections)",
        )
    if result.secrets.indexers:
        table.add_row(
            "Prowlarr Indexers",
            ", ".join(f"{idx.display_name} ({idx.protocol})" for idx in result.secrets.indexers),
        )

    console.print()
    console.print(table)
    console.print()


def _prompt_indexers(apps: list[str], secrets: RuntimeSecrets) -> None:
    """Optionally prompt for Usenet (SABnzbd) & Torrent (qBittorrent) indexers in Prowlarr."""
    if "prowlarr" not in apps:
        return

    add_idx = _ask(
        questionary.confirm(
            "Configure Usenet / Torrent indexers in Prowlarr now? "
            "(Auto-syncs to Radarr, Sonarr, Lidarr & Chaptarr)",
            default=False,
            style=_STYLE,
        )
    )
    if not add_idx:
        return

    usenet_presets = [p for p in _INDEXER_PRESETS if p[2] == "usenet"]
    torrent_presets = [p for p in _INDEXER_PRESETS if p[2] == "torrent"]

    choices: list[Choice | Separator] = []
    choices.append(Separator("── Usenet Indexers (for SABnzbd) ──"))
    for schema_name, display, proto, needs_key, desc in usenet_presets:
        choices.append(
            Choice(
                title=f"{display:<16} {desc}",
                value=(schema_name, display, proto, needs_key),
                checked=False,
            )
        )
    choices.append(Separator("── Torrent Indexers (for qBittorrent) ──"))
    for schema_name, display, proto, needs_key, desc in torrent_presets:
        choices.append(
            Choice(
                title=f"{display:<16} {desc}",
                value=(schema_name, display, proto, needs_key),
                checked=False,
            )
        )

    picked = _ask(
        questionary.checkbox(
            "Select indexers to add to Prowlarr:",
            choices=choices,
            instruction="(↑/↓ move, SPACE to tick [✓] / untick [ ], ENTER to confirm)",
            style=_STYLE,
        )
    )
    for schema_name, display, proto, needs_key in picked:
        custom = schema_name in ("Generic Newznab", "Generic Torznab")
        if custom:
            custom_name = _ask(
                questionary.text(
                    f"Display name for {display}:",
                    validate=lambda v: True if v.strip() else "Name cannot be empty",
                    style=_STYLE,
                )
            ).strip()
            base_url = _ask(
                questionary.text(
                    f"Base URL for {custom_name} (e.g. https://api.example.com):",
                    validate=lambda v: True if v.strip().startswith("http") else "Enter a valid http(s) URL",
                    style=_STYLE,
                )
            ).strip()
            api_key = _ask(
                questionary.password(
                    f"API key for {custom_name}:",
                    validate=lambda v: True if v.strip() else "API key cannot be empty",
                    style=_STYLE,
                )
            ).strip()
            secrets.indexers.append(
                IndexerSpec(
                    schema_name=schema_name,
                    display_name=custom_name,
                    protocol=proto,
                    api_key=api_key,
                    base_url=base_url,
                )
            )
        elif needs_key:
            api_key = _ask(
                questionary.password(
                    f"Enter your {display} API key:",
                    validate=lambda v: True if v.strip() else "API key cannot be empty",
                    style=_STYLE,
                )
            ).strip()
            secrets.indexers.append(
                IndexerSpec(
                    schema_name=schema_name,
                    display_name=display,
                    protocol=proto,
                    api_key=api_key,
                )
            )
        else:
            secrets.indexers.append(
                IndexerSpec(
                    schema_name=schema_name,
                    display_name=display,
                    protocol=proto,
                )
            )


def _prompt_unified_credentials(
    existing: StackState | None,
    apps: list[str],
    secrets: RuntimeSecrets,
) -> str:
    """Prompt once upfront for unified admin username & password across all apps."""
    qbit_login = read_qbittorrent_login()
    default_user = existing.admin_username if existing else (qbit_login[0] if qbit_login else "admin")
    secrets.admin_username = default_user

    auth_apps = {
        "radarr",
        "sonarr",
        "lidarr",
        "chaptarr",
        "prowlarr",
        "bazarr",
        "sabnzbd",
        "qbittorrent",
        "jellyfin",
    }
    selected_auth_apps = [a for a in apps if a in auth_apps]
    if not selected_auth_apps:
        return default_user

    newly_added_auth = (
        [a for a in selected_auth_apps if a not in existing.apps]
        if existing
        else selected_auth_apps
    )

    # qBittorrent can't start without a login, so only offer to skip when one is saved
    login_required = "qbittorrent" in apps and qbit_login is None
    if existing is not None and not login_required:
        update_creds = _ask(
            questionary.confirm(
                "Set or update the unified Web UI username & password for your apps?"
                + (
                    f" (Recommended: newly added {', '.join(newly_added_auth)})"
                    if newly_added_auth
                    else " (No keeps your existing passwords)"
                ),
                default=bool(newly_added_auth),
                style=_STYLE,
            )
        )
        if not update_creds:
            return default_user

    username = _ask(
        questionary.text(
            "Choose a Web UI admin username (used across all selected apps):",
            default=default_user,
            validate=lambda v: True if v.strip() else "Username cannot be empty",
            style=_STYLE,
        )
    ).strip()

    while True:
        password = _ask(
            questionary.password(
                "Choose a Web UI admin password (used across all selected apps):",
                validate=lambda v: True if len(v) >= 6 else "Use at least 6 characters",
                style=_STYLE,
            )
        )
        confirm = _ask(
            questionary.password(
                "Confirm Web UI admin password:",
                style=_STYLE,
            )
        )
        if password == confirm:
            secrets.admin_username = username
            secrets.admin_password = password
            return username
        print("Passwords did not match. Please try again.")


def run_wizard(
    sys_info: SystemInfo,
    existing: StackState | None,
    console: Console,
) -> WizardResult:
    """Execute the full interactive TUI wizard and return desired state + actions."""
    mode_banner = (
        "[bold yellow]Existing installation detected[/bold yellow] — "
        "your current settings are pre-selected. Any changes (including Local ↔ NAS storage) "
        "will be applied cleanly."
        if existing
        else "Fresh setup wizard — configures Docker Compose & TRaSH Guides best practices."
    )
    console.print(
        Panel.fit(
            f"[bold cyan]Automated *arr Stack Installer[/bold cyan]\n{mode_banner}",
            border_style="cyan",
        )
    )

    secrets = RuntimeSecrets()

    # 1. Installation mode: Standard vs Gluetun VPN kill-switch
    vpn_enabled = _prompt_vpn_mode(existing)

    # 2. Apps checklist
    apps = _prompt_apps(existing, vpn_enabled=vpn_enabled)

    # 3. Gluetun VPN setup (if VPN mode selected)
    vpn_cfg = (
        _prompt_vpn_config(existing, apps, secrets, sys_info, console)
        if vpn_enabled
        else VpnConfig(enabled=False)
    )

    # 4. Unified Web UI credentials upfront for ALL selected apps
    admin_username = _prompt_unified_credentials(existing, apps, secrets)

    # 5. Storage & NAS discovery
    storage = _prompt_storage(existing, apps, secrets, console)
    if existing:
        for name in (
            "movies_dir",
            "tv_dir",
            "music_dir",
            "books_dir",
            "audiobooks_dir",
            "downloads_dir",
            "library_readonly",
        ):
            setattr(storage, name, getattr(existing.storage, name))
    _prompt_media_folders(storage, apps, rerun=existing is not None)
    puid, pgid = _prompt_owner_ids(existing, storage, sys_info)
    own_jellyfin_port = existing_jellyfin_port() if "jellyfin" in apps else None
    ports = _prompt_ports(existing, apps, vpn_cfg, console)

    # 4. TRaSH / Recyclarr preset
    recyclarr_preset = existing.recyclarr_preset if existing else "hd_1080p"
    if "recyclarr" in apps and ("radarr" in apps or "sonarr" in apps):
        recyclarr_preset = _ask(
            questionary.select(
                "Choose a TRaSH Guides quality profile preset for Recyclarr:",
                choices=[
                    Choice(title=label, value=key)
                    for key, label in RECYCLARR_PRESETS.items()
                ],
                default=recyclarr_preset,
                style=_STYLE,
            )
        )

    # 5. System preferences
    default_tz = existing.timezone if existing else sys_info.timezone
    timezone = _ask(
        questionary.text(
            "Timezone (e.g. Europe/London, America/New_York, Etc/UTC):",
            default=default_tz,
            style=_STYLE,
        )
    ).strip() or "Etc/UTC"

    hw_transcoding = existing.jellyfin_hw_transcoding if existing else sys_info.has_dri
    if "jellyfin" in apps and sys_info.has_dri and not own_jellyfin_port:
        hw_transcoding = _ask(
            questionary.confirm(
                "GPU detected (/dev/dri). Enable hardware transcoding in Jellyfin?",
                default=hw_transcoding,
                style=_STYLE,
            )
        )

    # 6. Optional SABnzbd Usenet server setup (available on both fresh installs & re-runs)
    if "sabnzbd" in apps:
        add_usenet = _ask(
            questionary.confirm(
                "Configure/add a Usenet provider server in SABnzbd now? "
                "(You can also skip and add it later in SABnzbd Web UI)",
                default=False,
                style=_STYLE,
            )
        )
        if add_usenet:
            secrets.usenet_host = _ask(
                questionary.text(
                    "Usenet server host (e.g. news.newshosting.com, news.eweka.nl):",
                    validate=lambda v: True if v.strip() else "Host cannot be empty",
                    style=_STYLE,
                )
            ).strip()
            port_str = _ask(
                questionary.text("Usenet server port:", default="563", style=_STYLE)
            ).strip()
            secrets.usenet_port = int(port_str) if port_str.isdigit() else 563
            secrets.usenet_ssl = _ask(
                questionary.confirm("Use SSL/TLS?", default=True, style=_STYLE)
            )
            secrets.usenet_username = _ask(
                questionary.text("Usenet username:", style=_STYLE)
            ).strip()
            secrets.usenet_password = _ask(
                questionary.password("Usenet password:", style=_STYLE)
            )
            conn_str = _ask(
                questionary.text("Max connections:", default="20", style=_STYLE)
            ).strip()
            secrets.usenet_connections = int(conn_str) if conn_str.isdigit() else 20

    # 7. Optional Prowlarr Usenet & Torrent indexers (e.g. NZBgeek, YTS, etc.)
    _prompt_indexers(apps, secrets)

    new_state = StackState(
        apps=apps,
        storage=storage,
        vpn=vpn_cfg,
        puid=puid,
        pgid=pgid,
        ports=ports,
        username=existing.username if existing else sys_info.default_user,
        admin_username=admin_username,
        timezone=timezone,
        recyclarr_preset=recyclarr_preset,
        jellyfin_hw_transcoding=hw_transcoding and sys_info.has_dri,
        render_gid=sys_info.render_gid,
        video_gid=sys_info.video_gid,
        docker_gid=sys_info.docker_gid,
    )

    diff = diff_states(existing, new_state)

    # 7. Storage migration prompt if moving from one storage location to another
    migration_action: MigrationAction = "skip"
    if diff.storage_changed and diff.old_media_root:
        has_data = directory_has_files(Path(diff.old_media_root))
        if has_data:
            console.print(
                f"\n[bold yellow]Storage location changed:[/bold yellow] "
                f"[cyan]{diff.old_media_root}[/cyan] → [cyan]{diff.new_media_root}[/cyan]"
            )
            migration_action = _ask(
                questionary.select(
                    "Existing files were found in the previous storage folder. How should we migrate them?",
                    choices=[
                        Choice(
                            "Copy with rsync (preserves hardlinks; keeps old copy as backup)",
                            value="copy_keep",
                        ),
                        Choice(
                            "Move with rsync (preserves hardlinks; removes old copy after transfer)",
                            value="move",
                        ),
                        Choice(
                            "Skip copying (start fresh or use media already on the new storage)",
                            value="skip",
                        ),
                    ],
                    default="copy_keep",
                    style=_STYLE,
                )
            )

    # 8. Confirm handling of removed apps
    purge_removed = False
    if diff.removed_apps:
        purge_removed = _ask(
            questionary.confirm(
                f"Also delete config folders for removed apps ({', '.join(diff.removed_apps)})? "
                "(No keeps them safe as backups)",
                default=False,
                style=_STYLE,
            )
        )

    result = WizardResult(
        state=new_state,
        secrets=secrets,
        diff=diff,
        migration_action=migration_action,
        purge_removed_configs=purge_removed,
    )

    _render_summary(result, sys_info, console)

    confirmed = _ask(
        questionary.confirm(
            "Proceed with installation and configuration?",
            default=True,
            style=_STYLE,
        )
    )
    if not confirmed:
        raise KeyboardInterrupt("Aborted at confirmation step.")

    return result
