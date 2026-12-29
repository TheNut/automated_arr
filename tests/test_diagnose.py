"""Tests for the stand-alone diagnostics tool."""

from __future__ import annotations

import importlib.util
import os
import socket
import struct
import threading
from pathlib import Path

import pytest

SPEC = importlib.util.spec_from_file_location("diagnose", Path(__file__).parents[1] / "tools/diagnose.py")
diagnose = importlib.util.module_from_spec(SPEC)
SPEC.loader.exec_module(diagnose)


@pytest.fixture
def clean(tmp_path: Path):
    (tmp_path / "qbittorrent").mkdir()
    (tmp_path / "qbittorrent/.env").write_text("QBT_PASS=Sup3rSecretPw\nTZ=America/Denver\n")
    (tmp_path / "radarr/config").mkdir(parents=True)
    (tmp_path / "radarr/config/config.xml").write_text("<Config><ApiKey>radarr-key-1</ApiKey></Config>")
    return diagnose.Redactor(tmp_path)


@pytest.mark.parametrize(
    ("line", "secret"),
    [
        ("temporary password is Sup3rSecretPw", "Sup3rSecretPw"),
        ("using radarr-key-1 now", "radarr-key-1"),
        ("GET /api?t=search&apikey=zz99&q=dune", "zz99"),
        ('{"password":"hunter2"}', "hunter2"),
        ("Authorization: Bearer abc.def", "abc.def"),
        ("https://tr.example/aaaabbbbccccddddeeeeffff00001111/announce", "aaaabbbb"),
        ("http://me:pw99@host/", "pw99"),
        ("from alan@example.com", "alan@"),
        ("exit address 40.27.55.147", "40.27"),
    ],
)
def test_secrets_are_removed(clean, line: str, secret: str) -> None:
    assert secret not in clean(line)


def test_useful_details_are_kept(clean) -> None:
    clean.keep.add("8.8.8.8")
    for line in ("10.1.0.5:8111 timed out", "DNS server 8.8.8.8 was slow", "America/Denver", "GET /api?t=search&q=dune"):
        assert clean(line) == line


def test_dns_answer_is_read(monkeypatch) -> None:
    server = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    server.bind(("127.0.0.1", 0))

    def answer() -> None:
        data, peer = server.recvfrom(512)
        record = b"\xc0\x0c" + struct.pack(">2HIH", 1, 1, 60, 4) + socket.inet_aton("192.0.2.7")
        server.sendto(data[:2] + b"\x81\x80" + struct.pack(">4H", 1, 1, 0, 0) + data[12:] + record, peer)

    threading.Thread(target=answer, daemon=True).start()
    real = socket.socket.connect
    monkeypatch.setattr(
        diagnose.socket.socket, "connect", lambda s, a: real(s, server.getsockname()), raising=False
    )
    assert diagnose.dns_query("127.0.0.1", "image.tmdb.org")[1:] == ("192.0.2.7", "")


def test_dead_and_slow_dns_servers_come_first() -> None:
    report = diagnose.Report()
    diagnose.judge_dns(
        report, "here",
        {"10.1.0.1": [[0.02, ""]] * 6, "10.1.0.2": [[6.0, "no answer"]] * 4, "10.1.0.3": [[0.1, ""], [3.0, ""]],
         "1.1.1.1": [[6.0, "no answer"]]},
        compare="1.1.1.1",
    )
    assert [f[1].split()[2] for f in sorted(report.findings, reverse=True)] == ["10.1.0.2", "10.1.0.3"]


def test_results_are_open_to_the_group_only(tmp_path: Path) -> None:
    folder = tmp_path / "arr-diagnostics"
    (folder / "logs").mkdir(parents=True, mode=0o700)
    (folder / "logs/radarr.log").write_text("x")
    diagnose.share(folder, os.getuid(), os.getgid())
    modes = [oct(p.stat().st_mode & 0o777) for p in (folder, folder / "logs", folder / "logs/radarr.log")]
    assert modes == ["0o770", "0o770", "0o660"]
