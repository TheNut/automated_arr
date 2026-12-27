"""Tests for customising Web UI ports."""

from __future__ import annotations

import json
import socket
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
import yaml
from rich.console import Console

from arr_installer.configurators.homepage import configure_homepage
from arr_installer.configurators.seerr import update_seerr_jellyfin_port
from arr_installer.docker import compose
from arr_installer.docker.compose import apps_changing_port, current_port, write_stack_files
from arr_installer.docker.registry import app_address, port_error
from arr_installer.models import StackState, VpnConfig
from arr_installer.ui import wizard

QUIET = Console(quiet=True)
LAN = "10.1.0.5"


def _state(ports: dict[str, int], apps: tuple[str, ...] = ("radarr", "sonarr", "prowlarr", "qbittorrent")):
    vpn = VpnConfig(
        enabled=True,
        provider="private internet access",
        vpn_type="openvpn",
        routed_apps=["qbittorrent", "prowlarr"],
    )
    return StackState(apps=list(apps), vpn=vpn, ports=ports)


def _write(state: StackState, root: Path) -> None:
    write_stack_files(
        state,
        QUIET,
        stacks_dir=root,
        legacy_vpn_env=root / "none",
        vpn_secrets={"OPENVPN_USER": "u", "OPENVPN_PASSWORD": "p"},
        qbittorrent_login=("me", "pw"),
    )


def _service(root: Path, name: str) -> dict:
    return yaml.safe_load((root / name / "compose.yaml").read_text())["services"][name]


def test_custom_ports_in_stacks_and_back(tmp_path: Path) -> None:
    custom = _state({"radarr": 7979, "prowlarr": 9797, "qbittorrent": 9005, "gluetun": 8100})
    _write(custom, tmp_path)
    assert _service(tmp_path, "radarr")["ports"] == ["7979:7878"]
    assert _service(tmp_path, "vpngateway")["ports"] == ["8100:8000", "9797:9696", "9005:9005"]
    assert "WEBUI_PORT=9005" in _service(tmp_path, "qbittorrent")["environment"]
    for app, port in (*custom.ports.items(), ("sonarr", 8989)):
        assert current_port(app, tmp_path) == port

    # Back to defaults: the old qBittorrent port must not linger on the gateway
    _write(_state({}), tmp_path)
    assert _service(tmp_path, "vpngateway")["ports"] == ["8001:8000", "9696:9696", "8005:8005"]


def test_addresses_follow_custom_ports() -> None:
    state = _state({"radarr": 7979, "prowlarr": 9797, "qbittorrent": 9005})
    assert app_address(state, "prowlarr", "radarr", LAN) == (LAN, 7979)  # through the server
    assert app_address(state, "radarr", "prowlarr", LAN) == ("vpngateway", 9696)
    assert app_address(state, "radarr", "qbittorrent", LAN) == ("vpngateway", 9005)
    assert app_address(state, "recyclarr", "radarr", LAN) == ("radarr", 7878)


def test_state_keeps_ports() -> None:
    state = _state({"radarr": 7979})
    assert StackState.from_dict(state.to_dict()) == state


def test_swapped_ports_stop_both_apps_first(tmp_path: Path) -> None:
    _write(_state({}), tmp_path)
    swapped = _state({"radarr": 8989, "sonarr": 7878})
    assert port_error(swapped) is None
    assert apps_changing_port(swapped, tmp_path) == ["radarr", "sonarr"]
    assert apps_changing_port(_state({}), tmp_path) == []


@pytest.mark.parametrize(
    ("ports", "message"),
    [
        ({"radarr": 8989}, "can't both use port 8989"),
        ({"radarr": 70000}, "not a valid port"),
        ({"prowlarr": 9797, "qbittorrent": 9696}, "already used inside the VPN"),
        ({"radarr": 8010}, "your Jellyfin"),
    ],
)
def test_bad_ports_are_explained(ports: dict[str, int], message: str) -> None:
    assert message in str(port_error(_state(ports), reserved={8010: "your Jellyfin"}))


def test_homepage_links_use_custom_ports(tmp_path: Path) -> None:
    configure_homepage(
        _state({"radarr": 7979, "qbittorrent": 9005}),
        primary_ip=LAN,
        arr_api_keys={"radarr": "k"},
        qbittorrent_creds=("me", "pw"),
        console=QUIET,
        stacks_dir=tmp_path,
    )
    text = next(tmp_path.rglob("services.yaml")).read_text()
    assert f"href: http://{LAN}:7979" in text and "url: http://radarr:7878" in text
    assert f"href: http://{LAN}:9005" in text and "url: http://vpngateway:9005" in text


def _own_jellyfin(root: Path, port_line: str = "      - 8010:8096 # web") -> Path:
    path = root / "jellyfin" / "compose.yaml"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(
        "# my stack\nservices:\n  jellyfin:\n    image: jellyfin/jellyfin:latest\n"
        f"    user: 10000:1001\n    ports:\n{port_line}\n    volumes:\n      - ./config:/config\n"
    )
    return path


@pytest.mark.parametrize(
    "line",
    [
        "      - 8010:8096 # web",
        '      - "10.1.0.5:8010:8096/tcp"',
        "      - target: 8096\n        published: 8010",
        '      - target: 8096\n        published: "8010"',
    ],
)
def test_own_jellyfin_only_changes_port(monkeypatch, tmp_path: Path, line: str) -> None:
    path = _own_jellyfin(tmp_path, line)
    before = path.read_text()
    calls: list[list[str]] = []
    monkeypatch.setattr(compose, "run_cmd", lambda cmd, **_k: calls.append(cmd))
    state = _state({"jellyfin": 8020}, ("radarr", "jellyfin"))
    assert compose.can_change_jellyfin_port(tmp_path)
    assert compose.change_own_jellyfin_port(state, QUIET, stacks_dir=tmp_path) is True
    assert path.read_text() == before.replace("8010", "8020")
    assert next(path.parent.glob("*.bak-*")).read_text() == before
    assert current_port("jellyfin", tmp_path) == 8020
    compose.start_own_jellyfin(QUIET, stacks_dir=tmp_path)
    assert [c[4] for c in calls] == ["stop", "up"]
    # Same port again: nothing happens
    assert compose.change_own_jellyfin_port(state, QUIET, stacks_dir=tmp_path) is False


def test_own_jellyfin_untouched_without_a_chosen_port(tmp_path: Path) -> None:
    path = _own_jellyfin(tmp_path)
    before = path.read_text()
    state = _state({}, ("radarr", "jellyfin"))
    assert compose.change_own_jellyfin_port(state, QUIET, stacks_dir=tmp_path) is False
    assert path.read_text() == before
    _own_jellyfin(tmp_path, '      - "${WEB_PORT}:8096"')
    assert not compose.can_change_jellyfin_port(tmp_path)


def _answers(monkeypatch: pytest.MonkeyPatch, customize: bool, *rounds: dict[str, str]) -> list[str]:
    """Answer prompts by their text; each prompt uses its next answer or its default."""
    asked: list[str] = []
    queue = {key: [r[key] for r in rounds if key in r] for r in rounds for key in r}

    def text(message: str, default: str = "", validate=None, **_kw):
        asked.append(message)
        answer = next((a.pop(0) for key, a in queue.items() if key in message and a), default)
        assert validate is None or validate(answer) is True, (message, answer)
        return SimpleNamespace(ask=lambda: answer)

    monkeypatch.setattr(wizard.questionary, "text", text)
    monkeypatch.setattr(
        wizard.questionary, "confirm", lambda *_a, **_k: SimpleNamespace(ask=lambda: customize)
    )
    return asked


def test_wizard_asks_again_and_includes_jellyfin(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    _write(_state({}), tmp_path)
    _own_jellyfin(tmp_path)
    monkeypatch.setattr(wizard, "current_port", lambda app: current_port(app, tmp_path))
    monkeypatch.setattr(wizard, "_port_in_use", lambda _port: False)
    asked = _answers(monkeypatch, True, {"Radarr": "8010"}, {"Radarr": "7979", "Jellyfin": "8020"})
    # First round: Jellyfin moves to 8020, so Radarr may take over 8010
    state = _state({}, ("radarr", "sonarr", "qbittorrent", "jellyfin"))
    ports = wizard._prompt_ports(None, state.apps, state.vpn, QUIET)
    assert ports == {"radarr": 8010, "jellyfin": 8020}
    assert any("Jellyfin" in message for message in asked)

    asked = _answers(monkeypatch, True, {"Radarr": "8989"}, {"Radarr": "7979"})
    assert wizard._prompt_ports(None, state.apps, state.vpn, QUIET) == {
        "radarr": 7979,
        "jellyfin": 8010,
    }
    assert sum("Radarr" in message for message in asked) == 2


def test_wizard_keeps_ports_changed_in_dockge(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    _write(_state({"sonarr": 8990}), tmp_path)
    monkeypatch.setattr(wizard, "current_port", lambda app: current_port(app, tmp_path))
    monkeypatch.setattr(wizard, "_port_in_use", lambda _port: True)  # by the apps themselves
    _answers(monkeypatch, False)
    state = _state({})
    assert wizard._prompt_ports(None, state.apps, state.vpn, QUIET) == {"sonarr": 8990}


def test_wizard_asks_only_about_a_taken_port(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(wizard, "current_port", lambda _app: None)
    with socket.socket() as sock:
        sock.bind(("0.0.0.0", 0))
        sock.listen()
        assert wizard._port_in_use(sock.getsockname()[1])
    monkeypatch.setattr(wizard, "_port_in_use", lambda port: port == 7878)
    asked = _answers(monkeypatch, False, {"Radarr": "7979"})
    state = _state({})
    assert wizard._prompt_ports(None, state.apps, state.vpn, QUIET) == {"radarr": 7979}
    assert len(asked) == 1


def _seerr(tmp_path: Path, monkeypatch, saved: dict, *, initialized: bool = True, fail: int = 0):
    """Run the update against a stand-in Seerr. Returns (changed, payloads sent)."""
    folder = tmp_path / "seerr" / "config"
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "settings.json").write_text(
        json.dumps({"public": {"initialized": initialized}, "main": {"apiKey": "k"}})
    )
    monkeypatch.setattr("arr_installer.configurators.seerr.time.sleep", lambda _s: None)
    sent: list[dict] = []

    def handler(request: httpx.Request) -> httpx.Response:
        assert request.url.path == "/api/v1/settings/jellyfin"
        assert request.headers["X-Api-Key"] == "k"
        if request.method == "GET":
            return httpx.Response(200, json=saved)
        sent.append(json.loads(request.content))
        return httpx.Response(500 if len(sent) <= fail else 200, json={})

    changed = update_seerr_jellyfin_port(
        jellyfin_port=8020,
        server_names={LAN, "dockerserver"},
        base_url="http://seerr",
        console=QUIET,
        stacks_dir=tmp_path,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        attempts=3,
    )
    return changed, sent


def test_seerr_follows_jellyfin_port(monkeypatch, tmp_path: Path) -> None:
    saved = {"ip": LAN, "port": 8010, "externalHostname": f"http://{LAN}:8010/", "apiKey": "x"}
    expected = {
        "ip": LAN,
        "port": 8020,
        "useSsl": False,
        "urlBase": "",
        "externalHostname": f"http://{LAN}:8020",
    }
    assert _seerr(tmp_path, monkeypatch, saved) == (True, [expected])
    # Jellyfin still starting up, then ready
    assert _seerr(tmp_path, monkeypatch, saved, fail=2) == (True, [expected] * 3)
    # Never reachable: reported, not fatal
    assert _seerr(tmp_path, monkeypatch, saved, fail=9)[0] is False


@pytest.mark.parametrize(
    ("saved", "initialized"),
    [
        ({"ip": LAN, "port": 8020}, True),  # already right
        ({"ip": "jellyfin", "port": 8096}, True),  # inside Docker, unaffected by the outside port
        ({"ip": "media.example.com", "port": 443}, True),  # somewhere else
        ({"ip": LAN, "port": 8010}, False),  # Seerr not set up yet
    ],
)
def test_seerr_left_alone(monkeypatch, tmp_path: Path, saved: dict, initialized: bool) -> None:
    assert _seerr(tmp_path, monkeypatch, saved, initialized=initialized) == (False, [])
