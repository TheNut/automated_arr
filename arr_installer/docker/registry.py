"""Modular registry of supported *arr stack applications."""

from __future__ import annotations

from dataclasses import dataclass

from arr_installer.constants import VPN_CONTROL_PORT
from arr_installer.models import StackState, app_host


@dataclass(frozen=True)
class AppDefinition:
    """Declarative metadata for a containerised app in the *arr stack."""

    id: str
    name: str
    description: str
    image: str
    port: int | None
    default_selected: bool = True
    category: str = "media"
    health_path: str = "/ping"
    internal_url: str = ""


APP_REGISTRY: dict[str, AppDefinition] = {
    "radarr": AppDefinition(
        id="radarr",
        name="Radarr",
        description="Movie collection manager & downloader automation",
        image="lscr.io/linuxserver/radarr:latest",
        port=7878,
        default_selected=True,
        category="arr",
        health_path="/ping",
        internal_url="http://radarr:7878",
    ),
    "sonarr": AppDefinition(
        id="sonarr",
        name="Sonarr",
        description="TV series collection manager & downloader automation",
        image="lscr.io/linuxserver/sonarr:latest",
        port=8989,
        default_selected=True,
        category="arr",
        health_path="/ping",
        internal_url="http://sonarr:8989",
    ),
    "lidarr": AppDefinition(
        id="lidarr",
        name="Lidarr",
        description="Music collection manager & downloader automation",
        image="lscr.io/linuxserver/lidarr:latest",
        port=8686,
        default_selected=False,
        category="arr",
        health_path="/ping",
        internal_url="http://lidarr:8686",
    ),
    "chaptarr": AppDefinition(
        id="chaptarr",
        name="Chaptarr",
        description="Ebook & audiobook manager & downloader automation (beta)",
        image="chaptarr/chaptarr:latest",
        port=8789,
        default_selected=False,
        category="arr",
        health_path="/ping",
        internal_url="http://chaptarr:8789",
    ),
    "prowlarr": AppDefinition(
        id="prowlarr",
        name="Prowlarr",
        description="Central indexer manager syncing to Radarr, Sonarr, Lidarr & Chaptarr",
        image="lscr.io/linuxserver/prowlarr:latest",
        port=9696,
        default_selected=True,
        category="indexer",
        health_path="/ping",
        internal_url="http://prowlarr:9696",
    ),
    "sabnzbd": AppDefinition(
        id="sabnzbd",
        name="SABnzbd",
        description="Usenet download client with TRaSH categories & unpack rules",
        image="lscr.io/linuxserver/sabnzbd:latest",
        port=8080,
        default_selected=True,
        category="downloader",
        health_path="/api?mode=version&output=json",
        internal_url="http://sabnzbd:8080",
    ),
    "qbittorrent": AppDefinition(
        id="qbittorrent",
        name="qBittorrent",
        description="Torrent download client (port 8005 — runs alongside SABnzbd)",
        image="lscr.io/linuxserver/qbittorrent:latest",
        port=8005,
        default_selected=False,
        category="downloader",
        health_path="/",
        internal_url="http://qbittorrent:8005",
    ),
    "jellyfin": AppDefinition(
        id="jellyfin",
        name="Jellyfin",
        description="Open-source media server with hardware transcoding (/dev/dri)",
        image="lscr.io/linuxserver/jellyfin:latest",
        port=8096,
        default_selected=True,
        category="player",
        health_path="/health",
        internal_url="http://jellyfin:8096",
    ),
    "recyclarr": AppDefinition(
        id="recyclarr",
        name="Recyclarr",
        description="Official TRaSH Guides sync tool (Quality Profiles & Custom Formats)",
        image="ghcr.io/recyclarr/recyclarr:8",
        port=None,
        default_selected=True,
        category="utility",
        health_path="",
        internal_url="",
    ),
    "bazarr": AppDefinition(
        id="bazarr",
        name="Bazarr",
        description="Automatic subtitle downloader synced to Radarr & Sonarr",
        image="lscr.io/linuxserver/bazarr:latest",
        port=6767,
        default_selected=False,
        category="arr",
        health_path="/",
        internal_url="http://bazarr:6767",
    ),
    "seerr": AppDefinition(
        id="seerr",
        name="Seerr",
        description="Netflix-style media request portal (Jellyseerr successor) for Jellyfin & *arr",
        image="ghcr.io/seerr-team/seerr:latest",
        port=5055,
        default_selected=False,
        category="player",
        health_path="/api/v1/status",
        internal_url="http://seerr:5055",
    ),
    "seerrng": AppDefinition(
        id="seerrng",
        name="SeerrNG",
        description="Seerr fork that adds music, ebook & audiobook requests (use instead of Seerr)",
        image="ghcr.io/snapetech-org/seerrng:latest",
        port=5055,
        default_selected=False,
        category="player",
        health_path="/api/v1/status",
        internal_url="http://seerrng:5055",
    ),
    "flaresolverr": AppDefinition(
        id="flaresolverr",
        name="FlareSolverr",
        description="Cloudflare challenge proxy auto-linked to Prowlarr indexers",
        image="ghcr.io/flaresolverr/flaresolverr:latest",
        port=8191,
        default_selected=False,
        category="indexer",
        health_path="/health",
        internal_url="http://flaresolverr:8191",
    ),
    "homepage": AppDefinition(
        id="homepage",
        name="Homepage",
        description="Auto-wired *arr dashboard with live queues, library & system stats",
        image="ghcr.io/gethomepage/homepage:latest",
        port=3000,
        default_selected=False,
        category="dashboard",
        health_path="/",
        internal_url="http://homepage:3000",
    ),
    "gluetun": AppDefinition(
        id="gluetun",
        name="Gluetun VPN",
        description="VPN client & firewall kill-switch container (WireGuard / OpenVPN)",
        image="qmcgaw/gluetun:latest",
        port=None,
        default_selected=False,
        category="vpn",
        health_path="",
        internal_url="",
    ),
}

# Apps that can use the VPN gateway. Jellyfin, Seerr, SeerrNG, Homepage and Recyclarr stay on the normal network.
VPN_ROUTABLE_APPS: list[str] = [
    "qbittorrent",
    "prowlarr",
    "flaresolverr",
    "sabnzbd",
    "radarr",
    "sonarr",
    "lidarr",
    "chaptarr",
    "bazarr",
]

APP_ORDER: list[str] = [k for k, v in APP_REGISTRY.items() if v.category != "vpn"]


def host_port(state: StackState, app: str) -> int:
    """Port used to open an app from the LAN."""
    default = VPN_CONTROL_PORT if app == "gluetun" else APP_REGISTRY[app].port
    return state.ports.get(app, default)


def container_port(state: StackState, app: str) -> int:
    """Port an app listens on inside its container."""
    if app == "gluetun":
        return 8000
    if app == "qbittorrent":
        # qBittorrent rejects requests whose port differs from the one it listens on
        return host_port(state, app)
    return APP_REGISTRY[app].port


def app_address(state: StackState, source: str, target: str, lan_ip: str) -> tuple[str, int]:
    """Host and port that `source` must use to reach `target`."""
    host = app_host(state.vpn, source, target, lan_ip)
    via_lan = state.vpn.routes_app(source) and not state.vpn.routes_app(target)
    return host, host_port(state, target) if via_lan else container_port(state, target)


def port_error(state: StackState, *, reserved: dict[int, str] | None = None) -> str | None:
    """Explain what is wrong with the chosen ports, or return None."""
    seen = dict(reserved or {})
    apps = [a for a in state.apps if APP_REGISTRY[a].port]
    if state.vpn.enabled:
        apps.append("gluetun")
    for app in apps:
        name = "VPN gateway control" if app == "gluetun" else APP_REGISTRY[app].name
        port = host_port(state, app)
        if not 1 <= port <= 65535:
            return f"{name}: {port} is not a valid port"
        if port in seen:
            return f"{name} and {seen[port]} can't both use port {port}"
        seen[port] = name
    if "qbittorrent" in state.apps and state.vpn.routes_app("qbittorrent"):
        # Everything behind the VPN shares one network, including Gluetun's own services
        inside = {53, 8000, 8388, 8888, 9999} | {
            container_port(state, a) for a in apps if a != "qbittorrent" and state.vpn.routes_app(a)
        }
        if host_port(state, "qbittorrent") in inside:
            return f"qBittorrent: port {host_port(state, 'qbittorrent')} is already used inside the VPN"
    return None
