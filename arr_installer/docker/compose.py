"""Render and run one Dockge-compatible Compose stack per app under /opt/stacks."""

from __future__ import annotations

import hashlib
import json
import re
import shutil
from datetime import datetime
from pathlib import Path

import yaml
from jinja2 import Environment, PackageLoader
from rich.console import Console

from arr_installer.constants import (
    DOCKER_NETWORK,
    LEGACY_COMPOSE_FILE,
    LEGACY_CONFIG_DIR,
    LEGACY_GLUETUN_ENV_FILE,
    STACKS_DIR,
    VPN_CONTAINER,
    app_config_dir,
)
from arr_installer.docker.envfile import read_env_file, update_env_file
from arr_installer.docker.registry import APP_REGISTRY, container_port, host_port, port_error
from arr_installer.docker.vpn import (
    CREDENTIAL_VARS,
    credential_env_name,
    load_gateway_service,
    missing_credentials,
    read_compose_environment,
    read_gateway_env,
    stored_credentials,
)
from arr_installer.models import StackState, app_host
from arr_installer.system.ubuntu import run_cmd

_JINJA_ENV = Environment(
    loader=PackageLoader("arr_installer.docker", "templates"),
    trim_blocks=True,
    lstrip_blocks=True,
    keep_trailing_newline=True,
)

# `${NAME}` references, ignoring the escaped `$${NAME}` / `$$NAME` form
_VAR_RE = re.compile(r"(?<!\$)\$\{([A-Z0-9_]+)\}")

_MANAGED_GATEWAY_ENV = {
    "VPN_SERVICE_PROVIDER",
    "VPN_TYPE",
    "SERVER_COUNTRIES",
    "SERVER_REGIONS",
    "TZ",
    "FIREWALL_OUTBOUND_SUBNETS",
    "UPDATER_PERIOD",
    "FREE_ONLY",
    "VPN_PORT_FORWARDING",
    "VPN_PORT_FORWARDING_STATUS_FILE",
    "VPN_PORT_FORWARDING_UP_COMMAND",
    "PORT_FORWARD_ONLY",
    "FIREWALL_VPN_INPUT_PORTS",
    "OPENVPN_CUSTOM_CONFIG",
    *CREDENTIAL_VARS,
}


MANAGED_MARKER = "managed by arr-installer"
_COMPOSE_NAMES = ("compose.yaml", "docker-compose.yaml", "docker-compose.yml", "compose.yml")


def _own_jellyfin_file(stacks_dir: Path) -> Path | None:
    """Compose file of a Jellyfin stack the user made, or None if there isn't one."""
    for name in _COMPOSE_NAMES:
        path = stacks_dir / "jellyfin" / name
        if path.is_file():
            return None if MANAGED_MARKER in path.read_text(encoding="utf-8") else path
    return None


def _jellyfin_port_in(text: str) -> int | None:
    try:
        services = (yaml.safe_load(text) or {}).get("services") or {}
        entries = [e for svc in services.values() for e in (svc or {}).get("ports") or []]
    except (yaml.YAMLError, AttributeError):
        return None
    return _published_port(entries, 8096)


def existing_jellyfin_port(stacks_dir: Path = STACKS_DIR) -> int | None:
    """Host port of a Jellyfin stack the user made themselves, or None if there isn't one.

    Apart from its port, such a stack is left alone: its library and watch history live in
    the user's own folders.
    """
    path = _own_jellyfin_file(stacks_dir)
    if path is None:
        return None
    return _jellyfin_port_in(path.read_text(encoding="utf-8")) or 8096


def _with_jellyfin_port(text: str, port: int) -> str | None:
    """Return the user's compose file with only the published port changed, or None."""
    old = _jellyfin_port_in(text)
    if old is None:
        return None
    for pattern in (rf"(?<![\d.]){old}(?=:8096(?!\d))", rf"(?<=published: ){old}\b", rf"(?<=published: [\"']){old}\b"):
        changed, count = re.subn(pattern, str(port), text)
        if count == 1 and _jellyfin_port_in(changed) == port:
            return changed
    return None


def can_change_jellyfin_port(stacks_dir: Path = STACKS_DIR) -> bool:
    """False if the user's own Jellyfin stack sets its port in a way we can't edit safely."""
    path = _own_jellyfin_file(stacks_dir)
    return path is None or _with_jellyfin_port(path.read_text(encoding="utf-8"), 1) is not None


def change_own_jellyfin_port(
    state: StackState, console: Console, *, stacks_dir: Path = STACKS_DIR, dry_run: bool = False
) -> bool:
    """Apply a newly chosen port to the user's own Jellyfin stack and stop it.

    Returns True if it has to be started again (once other apps have released their ports).
    """
    path = _own_jellyfin_file(stacks_dir)
    wanted = state.ports.get("jellyfin")
    if "jellyfin" not in state.apps or path is None or wanted is None:
        return False
    old = existing_jellyfin_port(stacks_dir)
    if wanted == old:
        return False
    if dry_run:
        console.print(f"[dim](dry-run) Would change Jellyfin's port from {old} to {wanted} in {path}[/dim]")
        return False
    text = path.read_text(encoding="utf-8")
    changed = _with_jellyfin_port(text, wanted)
    if changed is None:
        raise RuntimeError(f"Could not change Jellyfin's port in {path}. Edit it there and re-run.")
    backup = path.with_name(f"{path.name}.bak-{datetime.now():%Y%m%d-%H%M%S}")
    shutil.copy2(path, backup)
    run_cmd(_compose(path, "stop"))
    path.write_text(changed, encoding="utf-8")
    console.print(
        f"[green]✓[/green] Jellyfin's port changed from {old} to {wanted} "
        f"(nothing else in {path} was touched; previous file saved as {backup.name})."
    )
    if re.search(rf"(?<!\d){old}(?!\d)", changed):
        console.print(f"[yellow]![/yellow] {path} still mentions {old}. Check whether that needs changing too.")
    return True


def start_own_jellyfin(console: Console, *, stacks_dir: Path = STACKS_DIR) -> None:
    path = _own_jellyfin_file(stacks_dir)
    if path is not None:
        console.print("Starting jellyfin...")
        run_cmd(_compose(path, "up", "-d"))


def jellyfin_url(primary_ip: str, stacks_dir: Path = STACKS_DIR) -> str:
    """Address other apps should use for Jellyfin."""
    port = existing_jellyfin_port(stacks_dir)
    return f"http://{primary_ip}:{port}" if port else "http://jellyfin:8096"


def stack_name(app: str) -> str:
    """Folder, Dockge entry and container name for an app."""
    return VPN_CONTAINER if app == "gluetun" else app


def stack_file(app: str, stacks_dir: Path = STACKS_DIR) -> Path:
    return stacks_dir / stack_name(app) / "compose.yaml"


def stack_apps(state: StackState, stacks_dir: Path = STACKS_DIR) -> list[str]:
    """Apps whose stack we manage, in start order (the VPN gateway first)."""
    own_jellyfin = existing_jellyfin_port(stacks_dir) is not None
    apps = [
        app
        for app in state.apps
        if (app != "recyclarr" or "radarr" in state.apps or "sonarr" in state.apps)
        and not (app == "jellyfin" and own_jellyfin)
    ]
    return (["gluetun"] if state.vpn.enabled else []) + apps


def _container_port(entry: object) -> str:
    """Container-side port of a Compose `ports` entry."""
    if isinstance(entry, dict):
        return str(entry.get("target", ""))
    return str(entry).split("/")[0].rsplit(":", 1)[-1]


def _published_port(entries: list, inside: int) -> int | None:
    for entry in entries:
        if _container_port(entry) != str(inside):
            continue
        if isinstance(entry, dict):
            published = str(entry.get("published", ""))
        else:
            parts = str(entry).split("/")[0].split(":")
            published = parts[-2] if len(parts) > 1 else ""
        if published.isdigit():
            return int(published)
    return None


def _load_service(path: Path, name: str) -> dict:
    try:
        service = (yaml.safe_load(path.read_text(encoding="utf-8")) or {})["services"][name]
    except (OSError, yaml.YAMLError, KeyError, TypeError):
        return {}
    return service if isinstance(service, dict) else {}


def _qbittorrent_port_on_disk(stacks_dir: Path) -> int | None:
    service = _load_service(stack_file("qbittorrent", stacks_dir), "qbittorrent")
    port = read_compose_environment(service).get("WEBUI_PORT", "")
    return int(port) if port.isdigit() else None


def current_port(app: str, stacks_dir: Path = STACKS_DIR) -> int | None:
    """Port an installed app uses now, including one changed by hand in Dockge."""
    if app == "jellyfin" and (own := existing_jellyfin_port(stacks_dir)):
        return own
    if app == "gluetun":
        inside = 8000
    elif app == "qbittorrent":
        return _qbittorrent_port_on_disk(stacks_dir)
    else:
        inside = APP_REGISTRY[app].port
    own = _load_service(stack_file(app, stacks_dir), stack_name(app)).get("ports") or []
    gateway = load_gateway_service(stacks_dir / VPN_CONTAINER).get("ports") or []
    return _published_port(own, inside) or _published_port(gateway, inside)


def apps_changing_port(state: StackState, stacks_dir: Path = STACKS_DIR) -> list[str]:
    """Running apps to stop first so that ports can be swapped between them."""
    return [
        app
        for app in stack_apps(state, stacks_dir)
        if app != "gluetun"
        and APP_REGISTRY[app].port
        and current_port(app, stacks_dir) not in (None, host_port(state, app))
    ]


def _gateway_extras(service: dict, qbittorrent_ports: set[int]) -> tuple[list[str], list[str]]:
    """Ports and variables the user added to the gateway for things we don't manage."""
    ours = {str(a.port) for a in APP_REGISTRY.values() if a.port} | {"8000"}
    ours |= {str(port) for port in qbittorrent_ports}
    ports = [
        str(entry)
        for entry in service.get("ports") or []
        if not isinstance(entry, dict) and _container_port(entry) not in ours
    ]
    env = [
        f"{key}={value}"
        for key, value in read_compose_environment(service).items()
        if key not in _MANAGED_GATEWAY_ENV
    ]
    return ports, env


def render_compose_yaml(
    state: StackState,
    app: str,
    *,
    credentials: dict[str, str] | None = None,
    existing_gateway: dict | None = None,
    previous_qbittorrent_port: int | None = None,
) -> str:
    """Render compose.yaml for one app ("gluetun" renders the VPN gateway)."""
    dri_groups: list[int] = []
    if state.render_gid is not None:
        dri_groups.append(state.render_gid)
    if state.video_gid is not None and state.video_gid not in dri_groups:
        dri_groups.append(state.video_gid)

    routed_apps = [a for a in state.apps if state.vpn.routes_app(a)]
    extra_ports, extra_env = _gateway_extras(
        existing_gateway or {},
        {previous_qbittorrent_port or 0, container_port(state, "qbittorrent")},
    )
    gateway_ports = [
        (f"{host_port(state, a)}:{container_port(state, a)}", APP_REGISTRY[a].name) for a in routed_apps
    ] + [(port, "added by you") for port in extra_ports]

    text = _JINJA_ENV.get_template("docker-compose.yml.j2").render(
        app=app,
        container=stack_name(app),
        registry=APP_REGISTRY,
        network=DOCKER_NETWORK,
        gateway=VPN_CONTAINER,
        control_port=host_port(state, "gluetun"),
        port_map=f"{host_port(state, app)}:{container_port(state, app)}",
        qbit_port=container_port(state, "qbittorrent"),
        routed=app in routed_apps,
        qbit_routed="qbittorrent" in routed_apps,
        gateway_ports=gateway_ports,
        extra_env=extra_env,
        credentials=credentials or {},
        sabnzbd_local_incomplete=(
            state.storage.mode == "nas" and state.storage.sabnzbd_incomplete_mode == "local_ssd"
        ),
        jellyfin_hw_transcoding=state.jellyfin_hw_transcoding,
        standard_layout=state.storage.standard_layout,
        jellyfin_media_readonly=state.jellyfin_media_readonly,
        dri_groups=dri_groups,
        docker_gid=state.docker_gid,
        vpn=state.vpn,
    )
    if app == "qbittorrent":
        # Compose ignores changes inside inline `configs`, but does notice changed labels
        script = text.split("\nconfigs:\n", 1)[1]
        digest = hashlib.sha256(script.encode()).hexdigest()[:12]
        text = text.replace("@LOGIN_SCRIPT_HASH@", digest)
    return text


def stack_env_values(state: StackState, compose_text: str) -> dict[str, str]:
    """Return the non-secret `.env` values that a rendered compose.yaml refers to."""
    values = {
        "PUID": str(state.puid),
        "PGID": str(state.pgid),
        "TZ": state.timezone,
        "MEDIA_ROOT": state.storage.media_root,
        "SABNZBD_INCOMPLETE_DIR": state.storage.sabnzbd_local_incomplete_path,
    }
    used = set(_VAR_RE.findall(compose_text))
    return {key: value for key, value in values.items() if key in used}


def render_recyclarr_yaml(state: StackState) -> str:
    """Render Recyclarr TRaSH Guides sync config for enabled Radarr/Sonarr apps."""
    template = _JINJA_ENV.get_template("recyclarr.yml.j2")
    return template.render(
        has_radarr="radarr" in state.apps,
        has_sonarr="sonarr" in state.apps,
        radarr_host=app_host(state.vpn, "recyclarr", "radarr", ""),
        sonarr_host=app_host(state.vpn, "recyclarr", "sonarr", ""),
        preset=state.recyclarr_preset,
        allow_upgrades=not state.storage.library_readonly,
    )


def read_qbittorrent_login(stacks_dir: Path = STACKS_DIR) -> tuple[str, str] | None:
    """Return the Web UI login stored in qBittorrent's `.env`, if both values are set."""
    env = read_env_file(stacks_dir / "qbittorrent" / ".env")
    user, password = env.get("QBT_USER", ""), env.get("QBT_PASS", "")
    return (user, password) if user and password else None


def write_stack_files(
    state: StackState,
    console: Console,
    *,
    vpn_secrets: dict[str, str] | None = None,
    qbittorrent_login: tuple[str, str] | None = None,
    stacks_dir: Path = STACKS_DIR,
    legacy_vpn_env: Path = LEGACY_GLUETUN_ENV_FILE,
    dry_run: bool = False,
) -> None:
    """Write `<stacks_dir>/<app>/{compose.yaml,.env}` for every selected app.

    `vpn_secrets` maps Gluetun variables to newly entered values. Anything not supplied is
    kept from the existing `.env` files. Nothing is written if a required secret is missing.
    """
    apps = stack_apps(state, stacks_dir)
    if dry_run:
        for app in apps:
            console.print(f"[dim](dry-run) Would write {stack_file(app, stacks_dir)} and .env[/dim]")
        return

    error = port_error(state)
    if error:
        raise RuntimeError(f"{error}. Choose different ports and re-run.")

    secret_updates: dict[str, dict[str, str]] = {}
    secret_removals: dict[str, set[str]] = {}
    credentials: dict[str, str] = {}
    gateway_dir = stacks_dir / VPN_CONTAINER
    if state.vpn.enabled:
        env = read_gateway_env(gateway_dir, legacy_file=legacy_vpn_env, vpn=state.vpn)
        if vpn_secrets:
            new = {credential_env_name(state.vpn, k): v for k, v in vpn_secrets.items()}
            # Drop leftovers from a previous provider so they can't be mixed in
            stale = set(CREDENTIAL_VARS) - set(new)
            env = {k: v for k, v in env.items() if k not in stale} | new
            secret_removals["gluetun"] = stale
        missing = missing_credentials(state.vpn, env)
        if missing:
            raise RuntimeError(
                f"VPN credentials missing: set {', '.join(missing)} in {gateway_dir / '.env'} "
                "or re-run and enter them."
            )
        credentials = stored_credentials(state.vpn, env)
        secret_updates["gluetun"] = {name: env[name] for name in credentials.values()}

    if "qbittorrent" in apps:
        login = qbittorrent_login or read_qbittorrent_login(stacks_dir)
        if login is None:
            raise RuntimeError(
                "qBittorrent needs a Web UI username and password. Re-run and choose them, or set "
                f"QBT_USER and QBT_PASS in {stacks_dir / 'qbittorrent' / '.env'}."
            )
        secret_updates["qbittorrent"] = {"QBT_USER": login[0], "QBT_PASS": login[1]}

    for app in apps:
        path = stack_file(app, stacks_dir)
        text = render_compose_yaml(
            state,
            app,
            credentials=credentials,
            existing_gateway=load_gateway_service(gateway_dir) if app == "gluetun" else None,
            previous_qbittorrent_port=_qbittorrent_port_on_disk(stacks_dir),
        )
        path.parent.mkdir(parents=True, exist_ok=True)
        if path.exists() and path.read_text(encoding="utf-8") != text:
            backup = path.with_name(f"compose.yaml.bak-{datetime.now():%Y%m%d-%H%M%S}")
            shutil.copy2(path, backup)
            console.print(f"[dim]Saved previous {path} as {backup.name}[/dim]")
        path.write_text(text, encoding="utf-8")
        update_env_file(
            path.with_name(".env"),
            stack_env_values(state, text) | secret_updates.get(app, {}),
            remove=secret_removals.get(app),
        )
    console.print(f"[green]✓[/green] Wrote {len(apps)} stacks to [cyan]{stacks_dir}[/cyan].")


def _compose(path: Path, *args: str) -> list[str]:
    return ["docker", "compose", "-f", str(path), *args]


def check_container_conflicts(state: StackState, *, stacks_dir: Path = STACKS_DIR) -> None:
    """Stop early if a container we need to create already belongs to something else."""
    conflicts: list[str] = []
    for app in stack_apps(state, stacks_dir):
        name = stack_name(app)
        res = run_cmd(
            ["docker", "inspect", "--type", "container", "--format", "{{json .Config.Labels}}", name],
            check=False,
            capture=True,
        )
        if res.returncode != 0:
            continue
        labels = json.loads(res.stdout.strip() or "null") or {}
        owner = labels.get("com.docker.compose.project.working_dir", "")
        if owner not in (str(stacks_dir / name), str(LEGACY_COMPOSE_FILE.parent)):
            conflicts.append(f"{name} (from {owner or 'docker run'})")
    if conflicts:
        raise RuntimeError(
            "These containers already exist outside the folders this installer uses: "
            f"{', '.join(conflicts)}. Move each one's compose.yaml, .env and data to "
            f"{stacks_dir}/<name>, or remove the container, then re-run."
        )


def migrate_legacy_stack(console: Console, *, dry_run: bool = False) -> None:
    """Shut down the single combined stack from older versions so its names are free."""
    if not LEGACY_COMPOSE_FILE.exists():
        return
    console.print("Replacing the old combined stack with one stack per app...")
    if dry_run:
        console.print("[dim](dry-run) Would stop the old stack and keep its settings.[/dim]")
        return
    run_cmd(_compose(LEGACY_COMPOSE_FILE, "down"))
    LEGACY_COMPOSE_FILE.rename(LEGACY_COMPOSE_FILE.with_name("docker-compose.yml.migrated"))


def migrate_app_configs(
    apps: list[str],
    console: Console,
    *,
    legacy_dir: Path = LEGACY_CONFIG_DIR,
    stacks_dir: Path = STACKS_DIR,
    dry_run: bool = False,
) -> None:
    """Move app settings from the old shared folder into each app's stack folder."""
    for app in apps:
        old, new = legacy_dir / app, app_config_dir(app, stacks_dir)
        if not old.is_dir() or new.exists():
            continue
        if app == "jellyfin" and existing_jellyfin_port(stacks_dir) is not None:
            continue
        console.print(f"Moving {app} settings: {old} → {new}")
        if dry_run:
            continue
        stacks_down([app], console, stacks_dir=stacks_dir)
        new.parent.mkdir(parents=True, exist_ok=True)
        old.rename(new)
    if not dry_run and legacy_dir.is_dir() and not any(legacy_dir.iterdir()):
        legacy_dir.rmdir()


def stacks_down(
    apps: list[str], console: Console, *, stacks_dir: Path = STACKS_DIR, dry_run: bool = False
) -> None:
    """Stop and remove the containers of the given apps (files and settings stay)."""
    for app in apps:
        path = stack_file(app, stacks_dir)
        if app == "jellyfin" and existing_jellyfin_port(stacks_dir) is not None:
            continue  # the user's own stack
        if not path.exists():
            continue
        if dry_run:
            console.print(f"[dim](dry-run) Would stop {stack_name(app)}[/dim]")
            continue
        console.print(f"Stopping {stack_name(app)}...")
        run_cmd(_compose(path, "down"), check=False)


def _gateway_run_id() -> str:
    res = run_cmd(
        ["docker", "inspect", "--format", "{{.Id}} {{.State.StartedAt}}", VPN_CONTAINER],
        check=False,
        capture=True,
    )
    return res.stdout.strip() if res.returncode == 0 else ""


def _containers_using(gateway_id: str) -> list[str]:
    """Names of all containers attached to the gateway's network."""
    if not gateway_id:
        return []
    ids = run_cmd(["docker", "ps", "-aq"], check=False, capture=True).stdout.split()
    if not ids:
        return []
    res = run_cmd(
        ["docker", "inspect", "--format", "{{.Name}} {{.HostConfig.NetworkMode}}", *ids],
        check=False,
        capture=True,
    )
    rows = (line.split(" ", 1) for line in res.stdout.splitlines() if " " in line)
    return [name.lstrip("/") for name, mode in rows if mode == f"container:{gateway_id}"]


def stacks_up(
    state: StackState, console: Console, *, stacks_dir: Path = STACKS_DIR, dry_run: bool = False
) -> None:
    """Start every stack: the VPN gateway first, then the apps that depend on it."""
    apps = stack_apps(state, stacks_dir)
    if dry_run:
        console.print(f"[dim](dry-run) Would start: {', '.join(map(stack_name, apps))}[/dim]")
        return

    exists = run_cmd(["docker", "network", "inspect", DOCKER_NETWORK], check=False, capture=True)
    if exists.returncode != 0:
        run_cmd(["docker", "network", "create", DOCKER_NETWORK], capture=True)

    console.print("Pulling container images (this may take a moment on first run)...")
    for app in apps:
        run_cmd(_compose(stack_file(app, stacks_dir), "pull", "--quiet"))

    gateway_changed = False
    if state.vpn.enabled:
        before = _gateway_run_id()
        attached = _containers_using(before.split(" ")[0])
        console.print("Starting the VPN gateway and waiting for it to connect...")
        res = run_cmd(
            _compose(stack_file("gluetun", stacks_dir), "up", "-d", "--wait", "--wait-timeout", "180"),
            check=False,
        )
        if res.returncode != 0:
            raise RuntimeError(
                f"The VPN gateway did not connect. Check `docker logs {VPN_CONTAINER}`."
            )
        gateway_changed = _gateway_run_id() != before
        others = [name for name in attached if name not in state.apps]
        if gateway_changed and others:
            console.print(
                f"[yellow]![/yellow] {VPN_CONTAINER} was replaced. Redeploy these containers that also "
                f"use it: [bold]{', '.join(others)}[/bold]"
            )

    for app in apps:
        if app == "gluetun":
            continue
        args = ["up", "-d", "--remove-orphans"]
        if gateway_changed and state.vpn.routes_app(app):
            # Containers sharing the gateway's network lose it when the gateway is replaced
            args.append("--force-recreate")
        console.print(f"Starting {stack_name(app)}...")
        run_cmd(_compose(stack_file(app, stacks_dir), *args))
    console.print("[green]✓[/green] Containers are up.")
