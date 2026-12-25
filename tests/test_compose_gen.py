"""Tests for Docker Compose & Recyclarr Jinja2 template rendering."""

import yaml

from arr_installer.docker.compose import (
    render_compose_yaml,
    render_recyclarr_yaml,
    stack_apps,
    stack_env_values,
)
from arr_installer.models import NasConfig, StackState, StorageConfig


def test_compose_unified_mounts_and_gpu_passthrough() -> None:
    state = StackState(
        apps=[
            "radarr",
            "sonarr",
            "lidarr",
            "prowlarr",
            "sabnzbd",
            "qbittorrent",
            "jellyfin",
            "recyclarr",
        ],
        storage=StorageConfig(mode="local", local_path="/home/testuser/ARR"),
        puid=1000,
        pgid=1000,
        timezone="Etc/UTC",
        jellyfin_hw_transcoding=True,
        render_gid=991,
        video_gid=44,
    )
    services = {}
    for app in stack_apps(state):
        doc = yaml.safe_load(render_compose_yaml(state, app))
        assert list(doc["services"]) == [app]  # one app per stack
        assert doc["networks"] == {"arr_net": {"external": True}}
        services.update(doc["services"])
    assert set(services.keys()) == {
        "radarr",
        "sonarr",
        "lidarr",
        "prowlarr",
        "sabnzbd",
        "qbittorrent",
        "jellyfin",
        "recyclarr",
    }
    # Unified /data mount enforced on all media/download containers
    for name in ("radarr", "sonarr", "lidarr", "sabnzbd", "qbittorrent"):
        assert "${MEDIA_ROOT}:/data" in services[name]["volumes"]
    # SABnzbd on 8080 and qBittorrent cleanly separated on 8005
    assert "8080:8080" in services["sabnzbd"]["ports"]
    assert "8005:8005" in services["qbittorrent"]["ports"]
    assert "WEBUI_PORT=8005" in services["qbittorrent"]["environment"]
    assert "${SABNZBD_INCOMPLETE_DIR}:/incomplete" not in services["sabnzbd"]["volumes"]
    assert "${MEDIA_ROOT}/media:/data/media" in services["jellyfin"]["volumes"]
    assert "8096:8096" in services["jellyfin"]["ports"]
    assert "/dev/dri:/dev/dri" in services["jellyfin"]["devices"]
    assert "991" in services["jellyfin"]["group_add"]
    assert "44" in services["jellyfin"]["group_add"]

    env = stack_env_values(state, render_compose_yaml(state, "radarr"))
    assert env["MEDIA_ROOT"] == "/home/testuser/ARR"
    assert "SABNZBD_INCOMPLETE_DIR" not in env  # only what the file uses


def test_compose_sabnzbd_local_incomplete_on_nas() -> None:
    state = StackState(
        apps=["radarr", "sabnzbd"],
        storage=StorageConfig(
            mode="nas",
            nas=NasConfig(protocol="nfs", host="192.168.1.50", share_path="/media"),
            sabnzbd_incomplete_mode="local_ssd",
            sabnzbd_local_incomplete_path="/opt/arr-stack/incomplete",
        ),
    )
    doc = yaml.safe_load(render_compose_yaml(state, "sabnzbd"))
    assert "${SABNZBD_INCOMPLETE_DIR}:/incomplete" in doc["services"]["sabnzbd"]["volumes"]
    assert stack_apps(state) == ["radarr", "sabnzbd"]


def test_recyclarr_yaml_presets() -> None:
    state = StackState(
        apps=["radarr", "sonarr", "recyclarr"],
        recyclarr_preset="both",
    )
    text = render_recyclarr_yaml(state)
    assert "d1d67249d3890e49bc12e275d989a7e9" in text  # Radarr HD Bluray + WEB
    assert "64fb5f9858489bdac2af690e27c8f42f" in text  # Radarr UHD Bluray + WEB
    assert "72dae194fc92bf828f32cde7744e51a1" in text  # Sonarr WEB-1080p
    assert "d1498e7d189fbe6c7110ceaabb7473e6" in text  # Sonarr WEB-2160p
    assert "!secret radarr_api_key" in text
    assert "!secret sonarr_api_key" in text
