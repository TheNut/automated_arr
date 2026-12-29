"""Tests for the service that recreates VPN apps after the gateway restarts."""

from __future__ import annotations

import io
import os
import shutil
import subprocess
from pathlib import Path
from types import SimpleNamespace

import pytest
from rich.console import Console

from arr_installer.system import vpn_watch

FAKE_DOCKER = """#!/bin/bash
D=@ROOT@/state
case "$1" in
  inspect) [ -f "$D/$4" ] || exit 1; . "$D/$4"
    case "$3" in
      *StartedAt*) echo $S ;; *Health*) echo $H ;; *Running*) echo $R ;;
      *NetworkMode*) echo $N ;; *Labels*) echo ${4#id-} ;;
    esac ;;
  compose) app=$(basename "$(dirname "$3")")
    if [ "$4" = ps ]; then [ -f "$D/id-$app" ] && echo "id-$app"; exit 0; fi
    echo "${*:4}" >> @ROOT@/calls ;;
esac
"""


@pytest.fixture
def service(monkeypatch, tmp_path: Path) -> SimpleNamespace:
    calls: list[str] = []
    result = SimpleNamespace(returncode=0)

    def run(cmd, **_):
        calls.append(" ".join(cmd[1:]))
        return result

    script, unit = tmp_path / "bin/vpngateway-watch", tmp_path / "etc/vpngateway-watch.service"
    monkeypatch.setattr(vpn_watch, "run_cmd", run)
    monkeypatch.setattr(vpn_watch, "VPN_WATCH_SCRIPT", script)
    monkeypatch.setattr(vpn_watch, "VPN_WATCH_UNIT", unit)
    monkeypatch.setattr(vpn_watch, "STACKS_DIR", tmp_path / "stacks")
    out = io.StringIO()
    return SimpleNamespace(
        calls=calls, result=result, script=script, unit=unit, out=out, console=Console(file=out, width=300)
    )


def test_installs_then_pauses_on_rerun(service) -> None:
    with vpn_watch.vpn_watch_paused(True, service.console):
        assert service.calls == []  # nothing to pause the first time
    assert os.access(service.script, os.X_OK) and "@" not in service.unit.read_text()
    assert f"ExecStart={service.script}" in service.unit.read_text()
    name = service.unit.name
    assert service.calls == ["daemon-reload", f"enable {name}", f"restart {name}"]
    service.calls.clear()
    with vpn_watch.vpn_watch_paused(True, service.console):
        assert service.calls == [f"stop {name}"]
    assert service.calls[-1] == f"restart {name}"


def test_resumes_if_the_install_fails(service) -> None:
    with vpn_watch.vpn_watch_paused(True, service.console):
        pass
    service.calls.clear()
    with pytest.raises(RuntimeError), vpn_watch.vpn_watch_paused(True, service.console):
        raise RuntimeError("gateway did not connect")
    assert service.calls == [f"stop {service.unit.name}", f"start {service.unit.name}"]


def test_removed_when_vpn_is_turned_off(service) -> None:
    with vpn_watch.vpn_watch_paused(False, service.console):
        pass
    assert service.calls == [] and service.out.getvalue() == ""
    with vpn_watch.vpn_watch_paused(True, service.console):
        pass
    with vpn_watch.vpn_watch_paused(False, service.console):
        pass
    assert not service.unit.exists() and not service.script.exists()


def test_dry_run_and_missing_systemd(service) -> None:
    with vpn_watch.vpn_watch_paused(True, service.console, dry_run=True):
        pass
    assert not service.unit.exists() and not service.calls
    service.result.returncode = 1
    with vpn_watch.vpn_watch_paused(True, service.console):
        pass
    assert "could not be started" in service.out.getvalue()


@pytest.mark.skipif(not shutil.which("bash"), reason="needs bash")
def test_script_recreates_only_apps_that_lost_their_network(service, tmp_path: Path) -> None:
    with vpn_watch.vpn_watch_paused(True, service.console):
        pass
    before, after = "2026-12-29T09:00:00.123456789Z", "2026-12-29T11:00:00Z"
    shared = "container:vpngateway"
    stacks = {
        # name: (network_mode line, container state)
        "qbittorrent": (f"network_mode: {shared}", f"S={before} R=true N=container:x"),
        "flaresolverr": (f'network_mode: "{shared}" # vpn', f"S={before} R=false N=container:x"),
        "prowlarr": (f"network_mode: {shared}", f"S={after} R=true N=container:x"),
        "down": (f"network_mode: {shared}", None),
        "commented": (f"# network_mode: {shared}", f"S={before} R=true N=container:x"),
        "othergateway": (f"network_mode: {shared}2", f"S={before} R=true N=container:x"),
    }
    state = tmp_path / "state"
    state.mkdir()
    (state / "vpngateway").write_text("S=2026-12-29T10:00:00.5Z H=healthy R=true")
    for name, (line, container) in stacks.items():
        folder = tmp_path / "stacks" / name
        folder.mkdir(parents=True)
        (folder / "compose.yaml").write_text(f"services:\n  {name}:\n    {line}\n")
        if container:
            (state / f"id-{name}").write_text(container)
    docker = tmp_path / "bin/docker"
    docker.write_text(FAKE_DOCKER.replace("@ROOT@", str(tmp_path)))
    docker.chmod(0o755)
    quick = service.script.read_text().replace("sleep 30", "sleep 0")
    env = {**os.environ, "PATH": f"{docker.parent}:{os.environ['PATH']}"}
    done = subprocess.run(["bash", "-c", quick], env=env, capture_output=True, text=True, timeout=30)
    assert done.stderr == ""
    recreated = [line.split()[-1] for line in (tmp_path / "calls").read_text().splitlines()]
    assert sorted(recreated) == ["flaresolverr", "qbittorrent"]
