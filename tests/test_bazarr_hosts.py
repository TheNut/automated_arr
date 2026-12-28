"""Bazarr 1.6 can be limited to a list of host names, which refuses 127.0.0.1."""

from __future__ import annotations

import io
from pathlib import Path

import httpx
import pytest
import yaml
from rich.console import Console

from arr_installer.configurators.bazarr import configure_bazarr


def _run(root: Path, allowed: list[str], status: int = 204) -> tuple[str, str]:
    folder = root / "bazarr/config/config"
    folder.mkdir(parents=True)
    config = {"auth": {"apikey": "bkey"}, "general": {"allowed_hosts": allowed}}
    (folder / "config.yaml").write_text(yaml.safe_dump(config))
    hosts, out = [], io.StringIO()

    def handler(request: httpx.Request) -> httpx.Response:
        hosts.append(request.headers["host"])
        return httpx.Response(status, text="" if status == 204 else "Bad Request: host not allowed")

    key = configure_bazarr(
        radarr_api_key="r", console=Console(file=out, width=300), stacks_dir=root, skip_wait=True,
        client=httpx.Client(transport=httpx.MockTransport(handler)),
    )
    assert key == "bkey"
    return hosts[0], out.getvalue()


@pytest.mark.parametrize(
    ("allowed", "expected"),
    [
        ([], "127.0.0.1:6767"),
        (["*"], "127.0.0.1:6767"),
        (["10.1.0.5", "127.0.0.1"], "127.0.0.1:6767"),
        (["10.1.0.5"], "10.1.0.5"),
        ([".example.lan"], "example.lan"),
    ],
)
def test_uses_an_allowed_host_name(tmp_path: Path, allowed: list[str], expected: str) -> None:
    host, output = _run(tmp_path, allowed)
    assert host == expected and "Bazarr configured" in output


def test_refusal_is_reported_without_stopping_the_install(tmp_path: Path) -> None:
    _, output = _run(tmp_path, [], status=400)
    assert "host not allowed" in output and "Bazarr configured" not in output
