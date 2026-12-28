"""Data models for installer configuration, state, and migration diffs."""

from __future__ import annotations

from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Literal

StorageMode = Literal["local", "nas"]
NasProtocol = Literal["nfs", "smb"]
IncompleteMode = Literal["media_root", "local_ssd"]
MigrationAction = Literal["copy_keep", "move", "skip"]
VpnType = Literal["wireguard", "openvpn"]


@dataclass
class NasShare:
    """A single discovered share on a NAS server."""

    protocol: NasProtocol
    host: str
    share_path: str  # e.g. "/export/media" for NFS or "media" for SMB
    description: str = ""

    @property
    def display_label(self) -> str:
        proto = self.protocol.upper()
        hint = " (Recommended for hardlinks)" if self.protocol == "nfs" else ""
        desc = f" — {self.description}" if self.description else ""
        return f"[{proto}] {self.share_path}{desc}{hint}"


@dataclass
class NasConfig:
    """Persisted NAS mount settings (never stores plaintext passwords)."""

    protocol: NasProtocol
    host: str
    share_path: str
    mount_point: str = "/mnt/media"
    subfolder: str = ""
    smb_username: str = ""
    smb_guest: bool = False

    def media_root(self) -> str:
        base = Path(self.mount_point)
        sub = self.subfolder.strip().strip("/")
        return str(base / sub) if sub else str(base)


@dataclass
class StorageConfig:
    """Storage configuration for both local and NAS setups."""

    mode: StorageMode = "local"
    local_path: str = "/srv/media"
    nas: NasConfig | None = None
    sabnzbd_incomplete_mode: IncompleteMode = "media_root"
    sabnzbd_local_incomplete_path: str = "/opt/arr-stack/incomplete"
    # Folders relative to the media root (defaults follow the TRaSH Guides layout)
    movies_dir: str = "media/movies"
    tv_dir: str = "media/tv"
    music_dir: str = "media/music"
    books_dir: str = "media/books"
    audiobooks_dir: str = "media/audiobooks"
    downloads_dir: str = "torrents/complete"
    # Part of the existing library can't be changed, so replacing old files would fail
    library_readonly: bool = False

    @property
    def incomplete_dir(self) -> str:
        """Folder for unfinished torrents."""
        if self.downloads_dir == "torrents/complete":
            return "torrents/incomplete"
        return f"{self.downloads_dir}/incomplete"

    @property
    def standard_layout(self) -> bool:
        """True if Jellyfin's and Bazarr's folders sit under `media/`, so only that needs mounting."""
        return all(d.startswith("media/") for d in (self.movies_dir, self.tv_dir, self.music_dir))

    @property
    def media_root(self) -> str:
        if self.mode == "nas" and self.nas is not None:
            return self.nas.media_root()
        return self.local_path

    @property
    def mount_point(self) -> str | None:
        if self.mode == "nas" and self.nas is not None:
            return self.nas.mount_point
        return None

    @property
    def sabnzbd_download_dir_container(self) -> str:
        if self.mode == "nas" and self.sabnzbd_incomplete_mode == "local_ssd":
            return "/incomplete"
        return "/data/usenet/incomplete"


@dataclass
class VpnConfig:
    """Persisted Gluetun VPN settings (never stores private keys or passwords)."""

    enabled: bool = False
    provider: str = "protonvpn"  # Gluetun VPN_SERVICE_PROVIDER value
    vpn_type: VpnType = "wireguard"
    server_countries: str = ""
    server_regions: str = ""
    port_forwarding: bool = False
    free_only: bool = False
    firewall_vpn_input_ports: str = ""
    routed_apps: list[str] = field(default_factory=lambda: ["qbittorrent"])
    outbound_subnets: str = "192.168.0.0/16"
    custom_openvpn_config_path: str = ""

    def routes_app(self, app_id: str) -> bool:
        return self.enabled and app_id in self.routed_apps


def app_host(vpn: VpnConfig, source: str, target: str, lan_ip: str, *, gateway: str = "vpngateway") -> str:
    """Hostname that `source` must use to reach `target`.

    Apps behind the VPN share the gateway's network, so they see each other on 127.0.0.1 and
    are seen by everyone else under the gateway's name. Container names may not resolve from
    behind the VPN, so those apps reach the normal network through the server's LAN address.
    """
    if vpn.routes_app(target):
        return "127.0.0.1" if vpn.routes_app(source) else gateway
    return lan_ip if vpn.routes_app(source) else target


@dataclass
class IndexerSpec:
    """Ephemeral Prowlarr indexer specification (API keys are never saved to state.json)."""

    schema_name: str  # e.g. "NZBgeek", "YTS", "Generic Newznab", "Generic Torznab"
    display_name: str
    protocol: Literal["usenet", "torrent"]
    api_key: str = ""
    base_url: str = ""


@dataclass
class RuntimeSecrets:
    """Ephemeral credentials held in memory only for the current execution."""

    admin_username: str = "admin"
    admin_password: str = ""
    smb_password: str = ""
    jellyfin_username: str = ""
    jellyfin_password: str = ""
    usenet_host: str = ""
    usenet_port: int = 563
    usenet_ssl: bool = True
    usenet_username: str = ""
    usenet_password: str = ""
    usenet_connections: int = 20
    indexers: list[IndexerSpec] = field(default_factory=list)
    vpn_wireguard_private_key: str = ""
    vpn_wireguard_addresses: str = ""
    vpn_wireguard_public_key: str = ""
    vpn_wireguard_endpoint_ip: str = ""
    vpn_wireguard_endpoint_port: str = ""
    vpn_wireguard_preshared_key: str = ""
    vpn_openvpn_user: str = ""
    vpn_openvpn_password: str = ""
    vpn_custom_openvpn_src: str = ""

    @property
    def has_vpn_secrets(self) -> bool:
        return any(
            [
                self.vpn_wireguard_private_key,
                self.vpn_openvpn_user,
                self.vpn_openvpn_password,
                self.vpn_custom_openvpn_src,
            ]
        )

    @property
    def effective_jellyfin_username(self) -> str:
        return self.jellyfin_username or self.admin_username or "admin"

    @property
    def effective_jellyfin_password(self) -> str:
        return self.jellyfin_password or self.admin_password


@dataclass
class StackState:
    """Full persisted configuration of the *arr stack."""

    apps: list[str] = field(
        default_factory=lambda: [
            "radarr",
            "sonarr",
            "prowlarr",
            "sabnzbd",
            "jellyfin",
            "recyclarr",
        ]
    )
    storage: StorageConfig = field(default_factory=StorageConfig)
    vpn: VpnConfig = field(default_factory=VpnConfig)
    puid: int = 1000
    pgid: int = 1000
    username: str = "ubuntu"
    admin_username: str = "admin"
    timezone: str = "Etc/UTC"
    recyclarr_preset: str = "hd_1080p"
    jellyfin_hw_transcoding: bool = True
    jellyfin_media_readonly: bool = False
    render_gid: int | None = None
    video_gid: int | None = None
    docker_gid: int | None = None
    # Web UI ports that differ from the defaults (app id -> port; "gluetun" is the control server)
    ports: dict[str, int] = field(default_factory=dict)
    schema_version: int = 1

    def to_dict(self) -> dict[str, Any]:
        return asdict(self)

    @classmethod
    def from_dict(cls, data: dict[str, Any]) -> StackState:
        storage_raw = data.get("storage", {})
        nas_raw = storage_raw.get("nas")
        nas_cfg = NasConfig(**nas_raw) if isinstance(nas_raw, dict) else None
        storage_cfg = StorageConfig(
            mode=storage_raw.get("mode", "local"),
            local_path=storage_raw.get("local_path", "/srv/media"),
            nas=nas_cfg,
            sabnzbd_incomplete_mode=storage_raw.get(
                "sabnzbd_incomplete_mode", "media_root"
            ),
            sabnzbd_local_incomplete_path=storage_raw.get(
                "sabnzbd_local_incomplete_path", "/opt/arr-stack/incomplete"
            ),
            movies_dir=storage_raw.get("movies_dir", "media/movies"),
            tv_dir=storage_raw.get("tv_dir", "media/tv"),
            music_dir=storage_raw.get("music_dir", "media/music"),
            books_dir=storage_raw.get("books_dir", "media/books"),
            audiobooks_dir=storage_raw.get("audiobooks_dir", "media/audiobooks"),
            downloads_dir=storage_raw.get("downloads_dir", "torrents/complete"),
            library_readonly=bool(storage_raw.get("library_readonly", False)),
        )
        vpn_raw = data.get("vpn")
        if isinstance(vpn_raw, dict):
            vpn_cfg = VpnConfig(
                enabled=bool(vpn_raw.get("enabled", False)),
                provider=str(vpn_raw.get("provider", "protonvpn")),
                vpn_type=vpn_raw.get("vpn_type", "wireguard"),
                server_countries=str(vpn_raw.get("server_countries", "")),
                server_regions=str(vpn_raw.get("server_regions", "")),
                port_forwarding=bool(vpn_raw.get("port_forwarding", False)),
                free_only=bool(vpn_raw.get("free_only", False)),
                firewall_vpn_input_ports=str(
                    vpn_raw.get("firewall_vpn_input_ports", "")
                ),
                routed_apps=list(vpn_raw.get("routed_apps", ["qbittorrent"])),
                outbound_subnets=str(
                    vpn_raw.get("outbound_subnets", "192.168.0.0/16")
                ),
                custom_openvpn_config_path=str(
                    vpn_raw.get("custom_openvpn_config_path", "")
                ),
            )
        else:
            vpn_cfg = VpnConfig()
        raw_apps = ["seerr" if a == "jellyseerr" else a for a in data.get("apps", [])]
        apps = list(dict.fromkeys(raw_apps))
        return cls(
            apps=apps,
            storage=storage_cfg,
            vpn=vpn_cfg,
            puid=int(data.get("puid", 1000)),
            pgid=int(data.get("pgid", 1000)),
            username=str(data.get("username", "ubuntu")),
            admin_username=str(data.get("admin_username", "admin")),
            timezone=str(data.get("timezone", "Etc/UTC")),
            recyclarr_preset=str(data.get("recyclarr_preset", "hd_1080p")),
            jellyfin_hw_transcoding=bool(data.get("jellyfin_hw_transcoding", True)),
            jellyfin_media_readonly=bool(data.get("jellyfin_media_readonly", False)),
            render_gid=data.get("render_gid"),
            video_gid=data.get("video_gid"),
            docker_gid=data.get("docker_gid"),
            ports={str(k): int(v) for k, v in (data.get("ports") or {}).items()},
            schema_version=int(data.get("schema_version", 1)),
        )


@dataclass
class StateDiff:
    """Differences between a previously installed StackState and a new desired state."""

    is_first_install: bool
    added_apps: list[str] = field(default_factory=list)
    removed_apps: list[str] = field(default_factory=list)
    storage_changed: bool = False
    old_media_root: str | None = None
    new_media_root: str = ""
    nas_mount_changed: bool = False
    incomplete_mode_changed: bool = False
    recyclarr_preset_changed: bool = False
    vpn_changed: bool = False

    @property
    def needs_stack_stop_before_storage(self) -> bool:
        return (not self.is_first_install) and (
            self.storage_changed
            or self.nas_mount_changed
            or self.incomplete_mode_changed
        )

    @property
    def has_any_changes(self) -> bool:
        return any(
            [
                self.is_first_install,
                self.added_apps,
                self.removed_apps,
                self.storage_changed,
                self.nas_mount_changed,
                self.incomplete_mode_changed,
                self.recyclarr_preset_changed,
                self.vpn_changed,
            ]
        )
