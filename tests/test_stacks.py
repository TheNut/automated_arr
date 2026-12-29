"""Tests for the one-stack-per-app layout: files, credentials, start order and addresses."""

from __future__ import annotations

import base64
import hashlib
import os
import shutil
import stat
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
import yaml
from rich.console import Console

from arr_installer.docker import compose
from arr_installer.docker.compose import render_compose_yaml, stack_apps, write_stack_files
from arr_installer.docker.envfile import read_env_file, update_env_file
from arr_installer.docker.registry import APP_ORDER
from arr_installer.docker.vpn import import_gateway_config, pia_region_lacks_port_forwarding
from arr_installer.models import StackState, VpnConfig, app_host

QUIET = Console(quiet=True)
USER_GATEWAY = """\
services:
  vpngateway:
    image: qmcgaw/gluetun:latest
    container_name: vpngateway
    environment:
      - VPN_SERVICE_PROVIDER=private internet access
      - VPN_TYPE=openvpn
      - OPENVPN_USER=${PIA_USER}
      - OPENVPN_PASSWORD=${PIA_PWD}
      - SERVER_REGIONS=US Denver,US Silicon Valley
      - TZ=America/Denver
      - FIREWALL_OUTBOUND_SUBNETS=10.1.0.0/21
      - LOG_LEVEL=debug
    ports:
      - 8001:8000
      - 8005:8005
      - 7000:7001
"""


def _pia(**kw) -> VpnConfig:
    return VpnConfig(
        enabled=True,
        provider="private internet access",
        vpn_type="openvpn",
        server_regions="US Denver,US Silicon Valley",
        outbound_subnets="10.1.0.0/21",
        **kw,
    )


def _write(state: StackState, root: Path, **kw) -> None:
    write_stack_files(state, QUIET, stacks_dir=root, legacy_vpn_env=root / "none", **kw)


def test_existing_gateway_is_imported_and_kept(tmp_path: Path) -> None:
    gw = tmp_path / "vpngateway"
    gw.mkdir()
    (gw / "compose.yaml").write_text(USER_GATEWAY)
    (gw / ".env").write_text("# mine\nPIA_USER=p123\nPIA_PWD=se$cret\nOTHER=1\n")

    vpn = import_gateway_config(gw)
    assert vpn == _pia()
    _write(StackState(apps=["qbittorrent"], vpn=vpn), tmp_path, qbittorrent_login=("me", "pa$s 'x"))

    svc = yaml.safe_load((gw / "compose.yaml").read_text())["services"]["vpngateway"]
    assert "OPENVPN_USER=${PIA_USER}" in svc["environment"]
    assert "OPENVPN_PASSWORD=${PIA_PWD}" in svc["environment"]
    assert "LOG_LEVEL=debug" in svc["environment"]  # user's own additions survive
    assert svc["ports"] == ["8001:8000", "8005:8005", "7000:7001"]
    env = (gw / ".env").read_text()
    assert "# mine\nPIA_USER=p123\nPIA_PWD=se$cret\nOTHER=1\n" in env  # untouched
    assert len(list(gw.glob("compose.yaml.bak-*"))) == 1
    assert read_env_file(tmp_path / "qbittorrent" / ".env")["QBT_PASS"] == "pa$s 'x"
    assert stat.S_IMODE((tmp_path / "qbittorrent" / ".env").stat().st_mode) == 0o600

    # Re-run without entering anything: nothing lost, no needless backup
    _write(StackState(apps=["qbittorrent"], vpn=vpn), tmp_path)
    assert read_env_file(tmp_path / "qbittorrent" / ".env")["QBT_USER"] == "me"
    assert len(list(gw.glob("compose.yaml.bak-*"))) == 1


def test_missing_credentials_stop_before_writing(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="PIA_USER, PIA_PWD"):
        _write(StackState(apps=["qbittorrent"], vpn=_pia()), tmp_path)
    with pytest.raises(RuntimeError, match="QBT_USER"):
        _write(StackState(apps=["qbittorrent"]), tmp_path)
    assert not list(tmp_path.iterdir())


def test_switching_provider_drops_old_credentials(tmp_path: Path) -> None:
    update_env_file(tmp_path / "vpngateway" / ".env", {"WIREGUARD_PRESHARED_KEY": "old"})
    vpn = VpnConfig(enabled=True, provider="mullvad", vpn_type="wireguard")
    _write(
        StackState(apps=["radarr"], vpn=vpn),
        tmp_path,
        vpn_secrets={"WIREGUARD_PRIVATE_KEY": "k", "WIREGUARD_ADDRESSES": "10.0.0.2/32"},
    )
    assert "PRESHARED" not in (tmp_path / "vpngateway" / "compose.yaml").read_text()
    assert "PRESHARED" not in (tmp_path / "vpngateway" / ".env").read_text()


def test_app_addresses() -> None:
    vpn = _pia(routed_apps=["qbittorrent", "prowlarr"])
    assert app_host(vpn, "radarr", "qbittorrent", "10.1.0.5") == "vpngateway"
    assert app_host(vpn, "prowlarr", "radarr", "10.1.0.5") == "10.1.0.5"
    assert app_host(vpn, "prowlarr", "qbittorrent", "10.1.0.5") == "127.0.0.1"
    assert app_host(vpn, "radarr", "sabnzbd", "10.1.0.5") == "sabnzbd"


def test_pia_us_regions() -> None:
    assert pia_region_lacks_port_forwarding("private internet access", "US Denver")
    assert not pia_region_lacks_port_forwarding("private internet access", "CA Toronto")
    assert not pia_region_lacks_port_forwarding("protonvpn", "US Denver")


def test_start_order_and_recreate_when_gateway_replaced(monkeypatch, tmp_path: Path) -> None:
    calls: list[list[str]] = []
    ids = iter(["old t1", "new t2"])

    def fake(cmd, **kw):
        calls.append(cmd)
        out = ""
        if "{{.Id}} {{.State.StartedAt}}" in cmd:
            out = next(ids)
        elif cmd[:3] == ["docker", "ps", "-aq"]:
            out = "1 2"
        elif any("NetworkMode" in c for c in cmd):
            out = "/qbittorrent container:old\n/other container:old\n/x bridge\n"
        return SimpleNamespace(returncode=1 if "network" in cmd and "inspect" in cmd else 0, stdout=out)

    monkeypatch.setattr(compose, "run_cmd", fake)
    console = Console(record=True, width=300, file=open(os.devnull, "w"))
    compose.stacks_up(StackState(apps=["radarr", "qbittorrent"], vpn=_pia()), console, stacks_dir=tmp_path)
    assert ["docker", "network", "create", "arr_net"] in calls
    ups = [c for c in calls if "up" in c]
    assert [Path(c[3]).parent.name for c in ups] == ["vpngateway", "radarr", "qbittorrent"]
    assert "--force-recreate" not in ups[1] and "--force-recreate" in ups[2]
    text = console.export_text()
    assert "other" in text


def test_settings_move_into_stack_folders(monkeypatch, tmp_path: Path) -> None:
    monkeypatch.setattr(compose, "run_cmd", lambda *a, **k: SimpleNamespace(returncode=0, stdout=""))
    old, stacks = tmp_path / "old", tmp_path / "stacks"
    for app in ("radarr", "qbittorrent", "sonarr"):
        (old / app).mkdir(parents=True)
        (old / app / "db").write_text(app)
    (stacks / "sonarr" / "config").mkdir(parents=True)  # already has settings: keep both
    compose.migrate_app_configs(
        ["radarr", "qbittorrent", "sonarr"], QUIET, legacy_dir=old, stacks_dir=stacks
    )
    assert (stacks / "radarr" / "config" / "db").read_text() == "radarr"
    assert (stacks / "qbittorrent" / "qbittorrent" / "config" / "db").read_text() == "qbittorrent"
    assert [p.name for p in old.iterdir()] == ["sonarr"]


def test_container_conflicts(monkeypatch, tmp_path: Path) -> None:
    owner = str(tmp_path / "radarr")
    monkeypatch.setattr(
        compose,
        "run_cmd",
        lambda *a, **k: SimpleNamespace(
            returncode=0, stdout=f'{{"com.docker.compose.project.working_dir":"{owner}"}}'
        ),
    )
    compose.check_container_conflicts(StackState(apps=["radarr"]), stacks_dir=tmp_path)
    with pytest.raises(RuntimeError, match="sonarr"):
        compose.check_container_conflicts(StackState(apps=["sonarr"]), stacks_dir=tmp_path)


@pytest.mark.skipif(not shutil.which("docker"), reason="needs the docker CLI")
@pytest.mark.parametrize("routed", [[], ["qbittorrent"], ["qbittorrent", "prowlarr", "flaresolverr", "sabnzbd", "radarr", "sonarr", "lidarr", "bazarr"]])
def test_docker_compose_accepts_every_stack(tmp_path: Path, routed: list[str]) -> None:
    vpn = _pia(routed_apps=routed, port_forwarding=True) if routed else VpnConfig()
    state = StackState(apps=list(APP_ORDER), ports={"seerrng": 5056}, vpn=vpn, render_gid=990, docker_gid=980)
    _write(
        state,
        tmp_path,
        vpn_secrets={"OPENVPN_USER": "p1", "OPENVPN_PASSWORD": "a$b #c"} if routed else None,
        qbittorrent_login=("admin", "it's $5"),
    )
    for app in stack_apps(state):
        path = compose.stack_file(app, tmp_path)
        res = subprocess.run(
            ["docker", "compose", "-f", str(path), "config"], capture_output=True, text=True, check=False
        )
        assert res.returncode == 0, f"{app}: {res.stderr}"
        assert "level=warning" not in res.stderr, f"{app}: {res.stderr}"
        if app == "gluetun":
            assert "a$$b #c" in res.stdout
        if app == "qbittorrent":
            assert "it's $$5" in res.stdout.replace("''", "'")


@pytest.mark.parametrize(
    "conf",
    [
        None,
        '[Preferences]\nWebUI\\Port=8005\nWebUI\\Username=old\nWebUI\\Password_PBKDF2="x"\n',
        "[BitTorrent]\nA=1\n",
        # qBittorrent 5.3+: login moved to [WebUI], older entries are ignored
        '[Meta]\nMigrationVersion=12\n\n[WebUI]\nPort=8005\nUsername=old\nPassword_PBKDF2="x"\n\n[Z]\nUsername=keep\n',
    ],
)
def test_qbittorrent_login_script_sets_password(tmp_path: Path, conf: str | None) -> None:
    doc = yaml.safe_load(render_compose_yaml(StackState(apps=["qbittorrent"]), "qbittorrent"))
    assert doc["services"]["qbittorrent"]["configs"][0]["mode"] == 0o755
    content = doc["configs"]["qbt-init"]["content"]
    assert "$" not in content  # nothing for Compose to substitute
    script = tmp_path / "10-webui-auth.sh"
    script.write_text(
        content.replace("/config/", f"{tmp_path}/").replace('shutil.chown(conf, "abc", "abc")', "")
    )
    target = tmp_path / "qBittorrent" / "qBittorrent.conf"
    if conf:
        target.parent.mkdir()
        target.write_text(conf)
    for _ in range(2):  # container restarts must not pile up entries
        # The LinuxServer image runs custom scripts with bash
        env = {**os.environ, "QBT_USER": "me", "QBT_PASS": "pa$s 'x"}
        subprocess.run(["/bin/bash", str(script)], check=True, env=env)

    sections: dict[str, list[str]] = {}
    for line in target.read_text().splitlines():
        if line.startswith("["):
            assert line not in sections
            current = sections.setdefault(line, [])
        elif line:
            current.append(line)
    for section, prefix in (("[WebUI]", ""), ("[Preferences]", "WebUI\\")):
        assert [ln for ln in sections[section] if ln.startswith(prefix + "Username=")] == [
            prefix + "Username=me"
        ]
        hashes = [ln for ln in sections[section] if ln.startswith(prefix + "Password_PBKDF2=")]
        assert len(hashes) == 1
        salt, digest = hashes[0].split('"@ByteArray(')[1].removesuffix(')"').split(":")
        expected = hashlib.pbkdf2_hmac("sha512", b"pa$s 'x", base64.b64decode(salt), 100_000)
        assert base64.b64decode(digest) == expected
    if conf and "[Z]" in conf:
        assert sections["[Z]"] == ["Username=keep"]
        assert "Port=8005" in sections["[WebUI]"]


def test_qbittorrent_is_recreated_when_login_script_changes(monkeypatch) -> None:
    state = StackState(apps=["qbittorrent"])

    def label() -> str:
        doc = yaml.safe_load(render_compose_yaml(state, "qbittorrent"))
        return doc["services"]["qbittorrent"]["labels"][0]

    before = label()
    assert before == label() and "@" not in before
    source, _, _ = compose._JINJA_ENV.loader.get_source(compose._JINJA_ENV, "docker-compose.yml.j2")
    changed = compose._JINJA_ENV.from_string(source.replace("Web UI login set for", "Login set for"))
    monkeypatch.setattr(compose._JINJA_ENV, "get_template", lambda _name: changed)
    assert label() != before
