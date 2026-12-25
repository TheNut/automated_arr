"""Ubuntu Server provisioning: packages, Docker Engine, user/GID & GPU detection."""

from __future__ import annotations

import grp
import ipaddress
import os
import pwd
import shutil
import socket
import subprocess
from dataclasses import dataclass
from pathlib import Path

from rich.console import Console


@dataclass
class SystemInfo:
    """Detected host system capabilities and defaults."""

    os_pretty_name: str
    codename: str
    default_user: str
    default_uid: int
    default_gid: int
    timezone: str
    has_dri: bool
    render_gid: int | None
    video_gid: int | None
    primary_ip: str
    hostname: str
    docker_gid: int | None = None
    lan_subnet: str = ""


def run_cmd(
    cmd: list[str],
    *,
    check: bool = True,
    capture: bool = False,
    timeout: int | None = None,
    env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess[str]:
    """Run a subprocess command cleanly with consistent defaults."""
    merged_env = os.environ.copy()
    if env:
        merged_env.update(env)
    return subprocess.run(
        cmd,
        check=check,
        capture_output=capture,
        text=True,
        timeout=timeout,
        env=merged_env,
    )


def _read_os_release() -> dict[str, str]:
    info: dict[str, str] = {}
    path = Path("/etc/os-release")
    if not path.exists():
        return info
    for line in path.read_text(encoding="utf-8").splitlines():
        if "=" in line and not line.startswith("#"):
            k, v = line.split("=", 1)
            info[k.strip()] = v.strip().strip('"')
    return info


def lan_subnet_for_ip(ip: str) -> str:
    """Return a /24 CIDR for a private IPv4 LAN address without conflicting with 10.2.0.1 VPN gateways."""
    try:
        addr = ipaddress.IPv4Address(ip)
        if not addr.is_loopback:
            return str(ipaddress.ip_network(f"{ip}/24", strict=False))
    except ValueError:
        pass
    return "192.168.0.0/16"


def detect_lan_subnet(ip: str) -> str:
    """Return the real LAN subnet of `ip` from its interface (falls back to a /24)."""
    try:
        res = run_cmd(["ip", "-o", "-4", "addr", "show"], check=False, capture=True, timeout=5)
        for token in res.stdout.split():
            if token.startswith(f"{ip}/"):
                network = ipaddress.ip_interface(token).network
                if network.prefixlen < 32:
                    return str(network)
    except (OSError, ValueError, subprocess.SubprocessError):
        pass
    return lan_subnet_for_ip(ip)


def _detect_primary_ip() -> str:
    try:
        with socket.socket(socket.AF_INET, socket.SOCK_DGRAM) as s:
            s.connect(("8.8.8.8", 80))
            return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"


def _detect_timezone() -> str:
    tz_file = Path("/etc/timezone")
    if tz_file.exists():
        val = tz_file.read_text(encoding="utf-8").strip()
        if val:
            return val
    try:
        res = run_cmd(
            ["timedatectl", "show", "-p", "Timezone", "--value"],
            check=False,
            capture=True,
            timeout=5,
        )
        if res.returncode == 0 and res.stdout.strip():
            return res.stdout.strip()
    except OSError:
        pass
    return "Etc/UTC"


def _get_group_gid(name: str) -> int | None:
    try:
        return grp.getgrnam(name).gr_gid
    except KeyError:
        return None


def get_docker_gid() -> int | None:
    """Return the host `docker` group GID if present."""
    return _get_group_gid("docker")


def detect_system_info() -> SystemInfo:
    """Inspect host OS, invoking user, timezone, GPU devices, and IP address."""
    os_rel = _read_os_release()
    sudo_user = os.environ.get("SUDO_USER") or os.environ.get("USER") or "root"
    try:
        pw = pwd.getpwnam(sudo_user)
        uid, gid = pw.pw_uid, pw.pw_gid
    except KeyError:
        uid, gid = 1000, 1000

    # If invoked directly as root without SUDO_USER, prefer first regular UID 1000 user if present
    if uid == 0:
        try:
            pw1000 = pwd.getpwuid(1000)
            sudo_user, uid, gid = pw1000.pw_name, pw1000.pw_uid, pw1000.pw_gid
        except KeyError:
            uid, gid = 1000, 1000

    has_dri = Path("/dev/dri/renderD128").exists() or Path("/dev/dri/card0").exists()
    render_gid = _get_group_gid("render") if has_dri else None
    video_gid = _get_group_gid("video") if has_dri else None

    primary_ip = _detect_primary_ip()
    return SystemInfo(
        os_pretty_name=os_rel.get("PRETTY_NAME", "Ubuntu Server"),
        codename=os_rel.get("VERSION_CODENAME", "resolute"),
        default_user=sudo_user,
        default_uid=uid,
        default_gid=gid,
        timezone=_detect_timezone(),
        has_dri=has_dri,
        render_gid=render_gid,
        video_gid=video_gid,
        primary_ip=primary_ip,
        lan_subnet=detect_lan_subnet(primary_ip),
        hostname=socket.gethostname(),
        docker_gid=get_docker_gid(),
    )


def ensure_system_packages(console: Console, *, dry_run: bool = False) -> None:
    """Install prerequisite apt packages (NFS, SMB, rsync, curl, ca-certificates)."""
    packages = [
        "ca-certificates",
        "curl",
        "gnupg",
        "nfs-common",
        "smbclient",
        "cifs-utils",
        "rsync",
        "acl",
    ]
    missing = []
    for pkg in packages:
        res = run_cmd(["dpkg", "-s", pkg], check=False, capture=True)
        if res.returncode != 0:
            missing.append(pkg)

    if not missing:
        console.print("[green]✓[/green] System prerequisites already installed.")
        return

    console.print(f"Installing system packages: {', '.join(missing)}")
    if dry_run:
        console.print("[dim](dry-run) Skipping apt-get install.[/dim]")
        return

    env = {"DEBIAN_FRONTEND": "noninteractive"}
    run_cmd(["apt-get", "update", "-qq"], env=env)
    run_cmd(["apt-get", "install", "-y", "-qq", *missing], env=env)
    console.print("[green]✓[/green] System prerequisites installed.")


def is_docker_installed() -> bool:
    """Return True if Docker Engine and Docker Compose v2 are both available."""
    if not shutil.which("docker"):
        return False
    res = run_cmd(["docker", "compose", "version"], check=False, capture=True)
    return res.returncode == 0


def ensure_docker_installed(
    console: Console,
    *,
    codename: str = "resolute",
    username: str | None = None,
    dry_run: bool = False,
) -> None:
    """Install Docker Engine & Compose v2 (official repo with Ubuntu fallback)."""
    if is_docker_installed():
        console.print("[green]✓[/green] Docker Engine & Compose v2 already installed.")
        _ensure_docker_service_and_group(console, username=username, dry_run=dry_run)
        return

    console.print("Installing Docker Engine and Docker Compose v2...")
    if dry_run:
        console.print("[dim](dry-run) Skipping Docker installation.[/dim]")
        return

    env = {"DEBIAN_FRONTEND": "noninteractive"}
    official_ok = _try_install_official_docker(codename, env)
    if not official_ok:
        console.print(
            "[yellow]![/yellow] Official Docker repo unavailable for this codename; "
            "falling back to Ubuntu's docker.io + docker-compose-v2."
        )
        run_cmd(["apt-get", "update", "-qq"], env=env)
        run_cmd(
            ["apt-get", "install", "-y", "-qq", "docker.io", "docker-compose-v2"],
            env=env,
        )

    _ensure_docker_service_and_group(console, username=username, dry_run=dry_run)
    console.print("[green]✓[/green] Docker Engine & Compose v2 ready.")


def _try_install_official_docker(codename: str, env: dict[str, str]) -> bool:
    """Attempt installing docker-ce from download.docker.com for Ubuntu codename."""
    try:
        probe = run_cmd(
            [
                "curl",
                "-fsSI",
                f"https://download.docker.com/linux/ubuntu/dists/{codename}/Release",
            ],
            check=False,
            capture=True,
            timeout=10,
        )
        if probe.returncode != 0:
            return False

        keyrings_dir = Path("/etc/apt/keyrings")
        keyrings_dir.mkdir(parents=True, exist_ok=True)
        gpg_path = keyrings_dir / "docker.asc"
        run_cmd(
            [
                "curl",
                "-fsSL",
                "https://download.docker.com/linux/ubuntu/gpg",
                "-o",
                str(gpg_path),
            ]
        )
        gpg_path.chmod(0o644)

        arch = run_cmd(["dpkg", "--print-architecture"], capture=True).stdout.strip()
        sources_file = Path("/etc/apt/sources.list.d/docker.sources")
        sources_file.write_text(
            "Types: deb\n"
            "URIs: https://download.docker.com/linux/ubuntu\n"
            f"Suites: {codename}\n"
            "Components: stable\n"
            f"Architectures: {arch}\n"
            f"Signed-By: {gpg_path}\n",
            encoding="utf-8",
        )
        run_cmd(["apt-get", "update", "-qq"], env=env)
        run_cmd(
            [
                "apt-get",
                "install",
                "-y",
                "-qq",
                "docker-ce",
                "docker-ce-cli",
                "containerd.io",
                "docker-buildx-plugin",
                "docker-compose-plugin",
            ],
            env=env,
        )
        return True
    except (subprocess.SubprocessError, OSError):
        return False


def _ensure_docker_service_and_group(
    console: Console, *, username: str | None, dry_run: bool
) -> None:
    if dry_run:
        return
    run_cmd(["systemctl", "enable", "--now", "docker"], check=False, capture=True)
    if username and username != "root":
        try:
            pwd.getpwnam(username)
            run_cmd(["usermod", "-aG", "docker", username], check=False, capture=True)
        except KeyError:
            console.print(
                f"[yellow]![/yellow] User '{username}' not found; skipping docker group add."
            )
