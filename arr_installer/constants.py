"""Constants, paths, and TRaSH Guides templates."""

from pathlib import Path

STACK_DIR = Path("/opt/arr-stack")
CONFIG_DIR = STACK_DIR / "config"
STATE_FILE = STACK_DIR / "state.json"
# Single combined stack written by installer versions before 2.2 (shut down on upgrade)
LEGACY_COMPOSE_FILE = STACK_DIR / "docker-compose.yml"

# One Dockge-compatible folder per app: <STACKS_DIR>/<name>/{compose.yaml,.env}
STACKS_DIR = Path("/opt/stacks")
VPN_CONTAINER = "vpngateway"
VPN_CONTROL_PORT = 8001  # host port for Gluetun's control server (container port 8000)
GATEWAY_DIR = STACKS_DIR / VPN_CONTAINER
DEFAULT_LOCAL_INCOMPLETE_DIR = STACK_DIR / "incomplete"
DEFAULT_LOCAL_MEDIA_DIR = Path("/srv/media")
DEFAULT_NAS_MOUNT_POINT = Path("/mnt/media")

SMB_CREDENTIALS_DIR = Path("/etc/arr-stack")
SMB_CREDENTIALS_FILE = SMB_CREDENTIALS_DIR / ".smbcredentials"
JELLYFIN_API_KEY_FILE = SMB_CREDENTIALS_DIR / ".jellyfin_apikey"
LEGACY_GLUETUN_ENV_FILE = SMB_CREDENTIALS_DIR / ".gluetun.env"

FSTAB_PATH = Path("/etc/fstab")
FSTAB_BEGIN_MARKER = "# BEGIN ARR-STACK MANAGED MOUNT"
FSTAB_END_MARKER = "# END ARR-STACK MANAGED MOUNT"

DOCKER_DROPIN_DIR = Path("/etc/systemd/system/docker.service.d")
DOCKER_MOUNT_DROPIN = DOCKER_DROPIN_DIR / "arr-mounts.conf"

DOCKER_NETWORK = "arr_net"

# TRaSH Guides recommended sub-directories under the unified /data root
TRASH_SUBDIRS = [
    "usenet/incomplete",
    "usenet/complete",
    "usenet/complete/movies",
    "usenet/complete/tv",
    "usenet/complete/music",
    "torrents/incomplete",
    "torrents/complete",
    "torrents/complete/movies",
    "torrents/complete/tv",
    "torrents/complete/music",
    "media/movies",
    "media/tv",
    "media/music",
]

# TRaSH Guides Jellyfin-compatible naming schemes
# Reference: https://trash-guides.info/Radarr/Radarr-recommended-naming-scheme/
RADARR_TRASH_NAMING = {
    "renameMovies": True,
    "replaceIllegalCharacters": True,
    "colonReplacementFormat": "smart",
    "standardMovieFormat": (
        "{Movie CleanTitle} {(Release Year)} [imdbid-{ImdbId}] - "
        "{[Edition Tags]}{[Custom Formats]}{[Quality Full]}{[MediaInfo 3D]}"
        "{[MediaInfo VideoDynamicRangeType]}{[Mediainfo AudioCodec}"
        "{ Mediainfo AudioChannels]}{[Mediainfo VideoCodec]}{-Release Group}"
    ),
    "movieFolderFormat": "{Movie CleanTitle} ({Release Year}) [imdbid-{ImdbId}]",
}

# Reference: https://trash-guides.info/Sonarr/Sonarr-recommended-naming-scheme/
SONARR_TRASH_NAMING = {
    "renameEpisodes": True,
    "replaceIllegalCharacters": True,
    "multiEpisodeStyle": 5,  # Prefixed Range (S01E01-E03)
    "standardEpisodeFormat": (
        "{Series TitleYear} - S{season:00}E{episode:00} - {Episode CleanTitle} "
        "{[Custom Formats]}{[Quality Full]}{[Mediainfo VideoDynamicRangeType]}"
        "{[Mediainfo AudioCodec}{ Mediainfo AudioChannels]}"
        "{[MediaInfo VideoCodec]}{-Release Group}"
    ),
    "dailyEpisodeFormat": (
        "{Series TitleYear} - {Air-Date} - {Episode CleanTitle} "
        "{[Custom Formats]}{[Quality Full]}{[Mediainfo VideoDynamicRangeType]}"
        "{[Mediainfo AudioCodec}{ Mediainfo AudioChannels]}"
        "{[MediaInfo VideoCodec]}{-Release Group}"
    ),
    "animeEpisodeFormat": (
        "{Series TitleYear} - S{season:00}E{episode:00} - {absolute:000} - "
        "{Episode CleanTitle} {[Custom Formats]}{[Quality Full]}"
        "{[Mediainfo VideoDynamicRangeType]}{[Mediainfo AudioCodec}"
        "{ Mediainfo AudioChannels]}{[MediaInfo VideoCodec]}{-Release Group}"
    ),
    "seriesFolderFormat": "{Series TitleYear} [tvdbid-{TvdbId}]",
    "seasonFolderFormat": "Season {season:00}",
    "specialsFolderFormat": "Specials",
}

# Clean Jellyfin-compatible Lidarr naming
LIDARR_TRASH_NAMING = {
    "renameTracks": True,
    "replaceIllegalCharacters": True,
    "standardTrackFormat": (
        "{Album Title} ({Release Year})/{Artist Name} - {Album Title} - "
        "{track:00} - {Track Title}"
    ),
    "multiDiscTrackFormat": (
        "{Album Title} ({Release Year})/Disc {medium:00}/{Artist Name} - "
        "{Album Title} - {medium:00}-{track:00} - {Track Title}"
    ),
    "artistFolderFormat": "{Artist Name}",
}

# TRaSH Guides SABnzbd unwanted extensions
SABNZBD_UNWANTED_EXTENSIONS = [
    "exe",
    "com",
    "bat",
    "cmd",
    "scr",
    "vbs",
    "js",
    "lnk",
    "url",
    "pif",
    "reg",
    "msi",
    "dll",
]

RECYCLARR_PRESETS = {
    "hd_1080p": "1080p HD Bluray + WEB (Recommended for most setups)",
    "uhd_4k": "4K UHD Bluray + WEB (2160p HDR/DV)",
    "both": "Both 1080p & 4K Profiles (HD Bluray + WEB and UHD Bluray + WEB)",
}
