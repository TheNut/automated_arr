"""Gluetun VPN provider specs, WireGuard .conf parser, and root-only secret management."""

from __future__ import annotations

import shutil
from dataclasses import dataclass
from pathlib import Path

import httpx
import yaml

from arr_installer.constants import GATEWAY_DIR, LEGACY_GLUETUN_ENV_FILE, VPN_CONTAINER
from arr_installer.docker.envfile import read_env_file
from arr_installer.models import RuntimeSecrets, VpnConfig


@dataclass(frozen=True)
class VpnProviderSpec:
    """Declarative metadata for a Gluetun-supported VPN provider."""

    id: str  # Exact Gluetun VPN_SERVICE_PROVIDER value (or "custom_wg"/"custom_ovpn")
    gluetun_provider: str  # Value written to VPN_SERVICE_PROVIDER
    display_name: str
    protocols: tuple[str, ...]  # Allowed VPN_TYPE values, preferred first
    wg_needs_addresses: bool = False
    wg_needs_endpoint: bool = False
    wg_optional_preshared_key: bool = False
    supports_port_forwarding: bool = False
    port_forwarding_protocols: tuple[str, ...] = ()
    supports_free_only: bool = False
    supports_static_input_port: bool = False
    uses_regions: bool = False
    supports_nord_token_exchange: bool = False
    credential_hint: str = ""


VPN_PROVIDERS: dict[str, VpnProviderSpec] = {
    "protonvpn": VpnProviderSpec(
        id="protonvpn",
        gluetun_provider="protonvpn",
        display_name="ProtonVPN (WireGuard / OpenVPN, native NAT-PMP port forwarding)",
        protocols=("wireguard", "openvpn"),
        supports_port_forwarding=True,
        port_forwarding_protocols=("wireguard", "openvpn"),
        supports_free_only=True,
        credential_hint=(
            "ProtonVPN Dashboard → Downloads → WireGuard configuration "
            "(enable NAT-PMP for port forwarding on Plus/Unlimited)."
        ),
    ),
    "nordvpn": VpnProviderSpec(
        id="nordvpn",
        gluetun_provider="nordvpn",
        display_name="NordVPN (OpenVPN Service Credentials or WireGuard/NordLynx)",
        protocols=("openvpn", "wireguard"),
        supports_nord_token_exchange=True,
        credential_hint=(
            "Nord Account → NordVPN → Manual setup → Service credentials "
            "(not your account email/password), or generate an Access Token for WireGuard."
        ),
    ),
    "surfshark": VpnProviderSpec(
        id="surfshark",
        gluetun_provider="surfshark",
        display_name="Surfshark (WireGuard or OpenVPN)",
        protocols=("wireguard", "openvpn"),
        wg_needs_addresses=True,
        credential_hint=(
            "Surfshark → VPN → Manual setup → WireGuard (PrivateKey + Address) "
            "or OpenVPN service credentials."
        ),
    ),
    "mullvad": VpnProviderSpec(
        id="mullvad",
        gluetun_provider="mullvad",
        display_name="Mullvad (WireGuard)",
        protocols=("wireguard",),
        wg_needs_addresses=True,
        credential_hint=(
            "Mullvad Account → Downloads → WireGuard configuration "
            "(PrivateKey + IPv4 Address from downloaded .conf)."
        ),
    ),
    "private internet access": VpnProviderSpec(
        id="private internet access",
        gluetun_provider="private internet access",
        display_name="Private Internet Access / PIA (OpenVPN + native port forwarding)",
        protocols=("openvpn",),
        supports_port_forwarding=True,
        port_forwarding_protocols=("openvpn",),
        uses_regions=True,
        credential_hint="PIA Account username (p1234567) and password.",
    ),
    "airvpn": VpnProviderSpec(
        id="airvpn",
        gluetun_provider="airvpn",
        display_name="AirVPN (WireGuard or OpenVPN + static port forwarding)",
        protocols=("wireguard", "openvpn"),
        wg_needs_addresses=True,
        wg_optional_preshared_key=True,
        supports_static_input_port=True,
        credential_hint=(
            "AirVPN Client Area → Config Generator (WireGuard .conf or OpenVPN credentials) "
            "and optionally a forwarded port from airvpn.org/ports."
        ),
    ),
    "custom_wg": VpnProviderSpec(
        id="custom_wg",
        gluetun_provider="custom",
        display_name="Custom WireGuard (any other provider or .conf file)",
        protocols=("wireguard",),
        wg_needs_addresses=True,
        wg_needs_endpoint=True,
        wg_optional_preshared_key=True,
        supports_static_input_port=True,
        credential_hint="Path to a WireGuard .conf file or manual PrivateKey, Address, PublicKey & Endpoint.",
    ),
    "custom_ovpn": VpnProviderSpec(
        id="custom_ovpn",
        gluetun_provider="custom",
        display_name="Custom OpenVPN (any other provider .ovpn file)",
        protocols=("openvpn",),
        supports_static_input_port=True,
        credential_hint="Path to an .ovpn config file (with IP remote) + optional username/password.",
    ),
}

VPN_PROVIDER_ORDER: list[str] = list(VPN_PROVIDERS.keys())


def get_provider_spec(provider: str, vpn_type: str = "wireguard") -> VpnProviderSpec:
    """Look up a VpnProviderSpec by provider id or Gluetun provider name."""
    if provider in VPN_PROVIDERS:
        return VPN_PROVIDERS[provider]
    if provider == "custom":
        return VPN_PROVIDERS["custom_wg" if vpn_type == "wireguard" else "custom_ovpn"]
    return VPN_PROVIDERS["custom_wg"]


def parse_wireguard_conf(conf_text: str) -> dict[str, str]:
    """Parse key fields from a standard WireGuard `.conf` file."""
    parsed: dict[str, str] = {}
    for raw_line in conf_text.splitlines():
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("#"):
            low = line.lower()
            if "nat-pmp" in low and "on" in low:
                parsed["nat_pmp_hint"] = "on"
            if "-free#" in low or "free#" in low:
                parsed["free_hint"] = "on"
            continue
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        k = key.strip().lower()
        v = val.strip()
        if k == "privatekey":
            parsed["private_key"] = v
        elif k == "address":
            # Prefer IPv4 CIDR(s) if IPv6 is also present; Gluetun accepts IPv4 cleanly
            parts = [p.strip() for p in v.split(",") if p.strip()]
            ipv4 = [p for p in parts if ":" not in p]
            parsed["addresses"] = ",".join(ipv4) if ipv4 else ",".join(parts)
        elif k == "publickey":
            parsed["public_key"] = v
        elif k == "presharedkey":
            parsed["preshared_key"] = v
        elif k == "endpoint":
            if ":" in v:
                host_part, port_part = v.rsplit(":", 1)
                parsed["endpoint_ip"] = host_part.strip("[]")
                parsed["endpoint_port"] = port_part.strip()
            else:
                parsed["endpoint_ip"] = v
    return parsed


def fetch_nordvpn_wireguard_key(
    access_token: str,
    *,
    client: httpx.Client | None = None,
) -> str:
    """Exchange a NordVPN Access Token for a NordLynx (WireGuard) private key."""
    own_client = client is None
    http = client or httpx.Client(timeout=15.0)
    try:
        resp = http.get(
            "https://api.nordvpn.com/v1/users/credentials",
            auth=("token", access_token.strip()),
        )
        resp.raise_for_status()
        data = resp.json()
        key = str(data.get("nordlynx_private_key", "")).strip()
        if not key:
            raise ValueError("NordVPN API did not return a nordlynx_private_key.")
        return key
    finally:
        if own_client:
            http.close()


def build_gluetun_secret_env(
    vpn: VpnConfig,
    secrets: RuntimeSecrets,
) -> dict[str, str]:
    """Build secret-only environment variables for the gateway stack (Gluetun variable -> value)."""
    env: dict[str, str] = {}
    if vpn.vpn_type == "wireguard":
        if secrets.vpn_wireguard_private_key:
            env["WIREGUARD_PRIVATE_KEY"] = secrets.vpn_wireguard_private_key.strip()
        if secrets.vpn_wireguard_addresses:
            env["WIREGUARD_ADDRESSES"] = secrets.vpn_wireguard_addresses.strip()
        if secrets.vpn_wireguard_public_key:
            env["WIREGUARD_PUBLIC_KEY"] = secrets.vpn_wireguard_public_key.strip()
        if secrets.vpn_wireguard_endpoint_ip:
            env["WIREGUARD_ENDPOINT_IP"] = secrets.vpn_wireguard_endpoint_ip.strip()
        if secrets.vpn_wireguard_endpoint_port:
            env["WIREGUARD_ENDPOINT_PORT"] = secrets.vpn_wireguard_endpoint_port.strip()
        if secrets.vpn_wireguard_preshared_key:
            env["WIREGUARD_PRESHARED_KEY"] = secrets.vpn_wireguard_preshared_key.strip()
    else:
        if secrets.vpn_openvpn_user:
            user = secrets.vpn_openvpn_user.strip()
            # ProtonVPN OpenVPN requires +pmp suffix for NAT-PMP port forwarding
            if (
                vpn.provider == "protonvpn"
                and vpn.port_forwarding
                and not user.endswith("+pmp")
            ):
                user = f"{user}+pmp"
            env["OPENVPN_USER"] = user
        if secrets.vpn_openvpn_password:
            env["OPENVPN_PASSWORD"] = secrets.vpn_openvpn_password
    return env


CREDENTIAL_VARS: tuple[str, ...] = (
    "OPENVPN_USER",
    "OPENVPN_PASSWORD",
    "WIREGUARD_PRIVATE_KEY",
    "WIREGUARD_ADDRESSES",
    "WIREGUARD_PUBLIC_KEY",
    "WIREGUARD_ENDPOINT_IP",
    "WIREGUARD_ENDPOINT_PORT",
    "WIREGUARD_PRESHARED_KEY",
)
_PIA_ENV_NAMES = {"OPENVPN_USER": "PIA_USER", "OPENVPN_PASSWORD": "PIA_PWD"}


def credential_env_name(vpn: VpnConfig, var: str) -> str:
    """Name used in the gateway's `.env` for a Gluetun credential variable."""
    if vpn.provider == "private internet access":
        return _PIA_ENV_NAMES.get(var, var)
    return var


def stored_credentials(vpn: VpnConfig, env: dict[str, str]) -> dict[str, str]:
    """Map Gluetun credential variables to the non-empty `.env` names that supply them."""
    prefix = "WIREGUARD_" if vpn.vpn_type == "wireguard" else "OPENVPN_"
    return {
        var: credential_env_name(vpn, var)
        for var in CREDENTIAL_VARS
        if var.startswith(prefix) and env.get(credential_env_name(vpn, var))
    }


def missing_credentials(vpn: VpnConfig, env: dict[str, str]) -> list[str]:
    """Return the `.env` names still needed before the gateway can connect."""
    spec = get_provider_spec(vpn.provider, vpn.vpn_type)
    if vpn.vpn_type == "wireguard":
        needed = ["WIREGUARD_PRIVATE_KEY"]
        if spec.wg_needs_addresses:
            needed.append("WIREGUARD_ADDRESSES")
        if spec.wg_needs_endpoint:
            needed += ["WIREGUARD_PUBLIC_KEY", "WIREGUARD_ENDPOINT_IP", "WIREGUARD_ENDPOINT_PORT"]
    elif vpn.provider == "custom":
        needed = []  # may be embedded in the .ovpn file
    else:
        needed = ["OPENVPN_USER", "OPENVPN_PASSWORD"]
    names = [credential_env_name(vpn, var) for var in needed]
    return [name for name in names if not env.get(name)]


def read_gateway_env(
    gateway_dir: Path = GATEWAY_DIR,
    *,
    legacy_file: Path = LEGACY_GLUETUN_ENV_FILE,
    vpn: VpnConfig | None = None,
) -> dict[str, str]:
    """Read the gateway's `.env`, falling back to credentials saved by older versions."""
    env = read_env_file(gateway_dir / ".env")
    if vpn is not None and legacy_file.is_file():
        for line in legacy_file.read_text(encoding="utf-8").splitlines():
            var, sep, value = line.partition("=")
            if sep and var in CREDENTIAL_VARS and value:
                env.setdefault(credential_env_name(vpn, var), value)
    return env


def read_compose_environment(service: dict) -> dict[str, str]:
    """Normalise a Compose service's `environment` (list or mapping) to a dict."""
    raw = service.get("environment") or {}
    if isinstance(raw, dict):
        return {str(k): "" if v is None else str(v) for k, v in raw.items()}
    pairs = (str(item).partition("=") for item in raw)
    return {key: value for key, _, value in pairs}


def load_gateway_service(gateway_dir: Path = GATEWAY_DIR) -> dict:
    """Return the service in an existing gateway compose.yaml ({} if absent or unreadable)."""
    path = gateway_dir / "compose.yaml"
    if not path.is_file():
        return {}
    try:
        services = (yaml.safe_load(path.read_text(encoding="utf-8")) or {}).get("services") or {}
    except (yaml.YAMLError, AttributeError):
        return {}
    service = services.get(VPN_CONTAINER)
    return service if isinstance(service, dict) else {}


def import_gateway_config(gateway_dir: Path = GATEWAY_DIR) -> VpnConfig | None:
    """Read wizard defaults from a vpngateway stack that already exists (e.g. made in Dockge)."""
    env = read_compose_environment(load_gateway_service(gateway_dir))
    provider = env.get("VPN_SERVICE_PROVIDER", "")
    if not provider or "$" in provider:
        return None

    def literal(key: str) -> str:
        value = env.get(key, "")
        return "" if "$" in value else value

    return VpnConfig(
        enabled=True,
        provider=provider,
        vpn_type="wireguard" if env.get("VPN_TYPE", "openvpn").lower() == "wireguard" else "openvpn",
        server_countries=literal("SERVER_COUNTRIES"),
        server_regions=literal("SERVER_REGIONS"),
        port_forwarding=env.get("VPN_PORT_FORWARDING", "").lower() in ("on", "true"),
        free_only=env.get("FREE_ONLY", "").lower() in ("on", "true"),
        firewall_vpn_input_ports=literal("FIREWALL_VPN_INPUT_PORTS"),
        outbound_subnets=literal("FIREWALL_OUTBOUND_SUBNETS"),
    )


def pia_region_lacks_port_forwarding(vpn_provider: str, regions: str) -> bool:
    """PIA does not offer port forwarding on its US servers."""
    names = [r.strip().upper() for r in regions.split(",") if r.strip()]
    return vpn_provider == "private internet access" and any(
        n == "US" or n.startswith("US ") for n in names
    )


def install_custom_openvpn_config(
    src_path: Path,
    *,
    gateway_dir: Path = GATEWAY_DIR,
    dry_run: bool = False,
) -> Path:
    """Copy a custom .ovpn/.conf file into `<gateway_dir>/gluetun/custom.conf`."""
    dst = gateway_dir / "gluetun" / "custom.conf"
    if dry_run:
        return dst
    if not src_path.exists():
        raise FileNotFoundError(f"Custom OpenVPN config not found: {src_path}")
    dst.parent.mkdir(parents=True, exist_ok=True)
    shutil.copy2(src_path, dst)
    try:
        dst.chmod(0o600)
    except PermissionError:
        pass
    return dst


def read_gluetun_forwarded_port(gateway_dir: Path = GATEWAY_DIR) -> int | None:
    """Read Gluetun's active NAT-PMP / PIA forwarded port if written to disk."""
    pf_file = gateway_dir / "gluetun" / "forwarded_port"
    if not pf_file.exists():
        return None
    raw = pf_file.read_text(encoding="utf-8", errors="ignore").strip()
    return int(raw) if raw.isdigit() and int(raw) > 0 else None
