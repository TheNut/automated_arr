"""Media folder checks, app folders and rsync-based storage migration."""

from __future__ import annotations

import os
import shlex
from pathlib import Path

from rich.console import Console

from arr_installer.constants import (
    DOCKER_WAIT_DROPIN,
    MEDIA_WAIT_SCRIPT,
    STACK_DIR,
    STACKS_DIR,
    app_config_dir,
)
from arr_installer.models import MigrationAction, StackState
from arr_installer.system.ubuntu import run_cmd


def _safe_chown(path: Path, uid: int, gid: int) -> None:
    """Set ownership, tolerating NFS root-squash or CIFS mount-enforced ownership."""
    try:
        os.chown(path, uid, gid)
    except PermissionError:
        pass


def _safe_chmod(path: Path, mode: int) -> None:
    try:
        os.chmod(path, mode)
    except PermissionError:
        pass


def media_subdirs(state: StackState) -> list[str]:
    """Media and download folders the selected apps need, relative to the media root."""
    apps, storage = set(state.apps), state.storage
    dirs: list[str] = []
    categories: list[str] = []
    for app, folder, category in (
        ("radarr", storage.movies_dir, "movies"),
        ("sonarr", storage.tv_dir, "tv"),
        ("lidarr", storage.music_dir, "music"),
        ("chaptarr", storage.books_dir, "books"),
        ("chaptarr", storage.audiobooks_dir, "books"),
    ):
        if app in apps:
            dirs.append(folder)
            if category not in categories:
                categories.append(category)
    if "qbittorrent" in apps:
        dirs += [storage.downloads_dir, storage.incomplete_dir]
        dirs += [f"{storage.downloads_dir}/{c}" for c in categories]
    if "sabnzbd" in apps:
        dirs += ["usenet/incomplete", "usenet/complete"]
        dirs += [f"usenet/complete/{c}" for c in categories]
    return dirs


def run_as(uid: int, gid: int, script: str, *args: str):
    """Run a shell script as the user the containers run as (root may be blocked on a NAS)."""
    return run_cmd(
        ["setpriv", f"--reuid={uid}", f"--regid={gid}", "--clear-groups", "--"]
        + ["sh", "-c", script, "sh", *args],
        check=False,
        capture=True,
        timeout=120,
    )


def _create_owned_directory(path: Path, uid: int, gid: int) -> None:
    """Create a folder owned by uid:gid. Folders that already exist are never changed."""
    missing = [p for p in (path, *path.parents) if not p.exists()]
    if not missing:
        return
    if run_as(uid, gid, 'umask 002; mkdir -p -- "$1"', str(path)).returncode == 0:
        return
    path.mkdir(parents=True, exist_ok=True)
    for created in missing:
        _safe_chown(created, uid, gid)
        _safe_chmod(created, 0o775)


def ensure_media_directories(
    state: StackState, console: Console, *, dry_run: bool = False
) -> None:
    """Create any missing media and download folders, leaving existing ones untouched."""
    root = Path(state.storage.media_root)
    wanted = [root, *(root / rel for rel in media_subdirs(state))]
    missing = [p for p in wanted if not p.exists()]
    if dry_run:
        for path in missing:
            console.print(f"[dim](dry-run) Would create {path}[/dim]")
        return
    for path in missing:
        _create_owned_directory(path, state.puid, state.pgid)
    console.print(
        f"[green]✓[/green] Media folders ready in [cyan]{root}[/cyan] "
        f"({len(missing)} created, existing folders unchanged)."
    )


_ACCESS_SCRIPT = """
umask 002
src="$1/.arr_verify_$$"
link="$2/.arr_verify_hl_$$"
moved="$2/.arr_verify_mv_$$"
trap 'rm -f -- "$src" "$link" "$moved"' EXIT
echo test > "$src" || exit 10
touch -- "$moved" && rm -f -- "$moved" || exit 11
if ln -- "$src" "$link" 2>/dev/null; then echo hardlink; fi
inode=$(stat -c %i -- "$src")
mv -- "$src" "$moved" || exit 12
if [ "$(stat -c %i -- "$moved")" = "$inode" ]; then echo move; fi
"""


def check_folder_access(
    source: str | Path, target: str | Path, uid: int, gid: int
) -> tuple[bool, bool, str | None]:
    """Test writing, hardlinking and moving from `source` to `target` as the apps' user.

    Returns `(hardlinks_ok, instant_moves_ok, error)`; `error` is set if a folder isn't writable.
    """
    res = run_as(uid, gid, _ACCESS_SCRIPT, str(source), str(target))
    if res.returncode != 0:
        where = {10: source, 11: target, 12: target}.get(res.returncode, f"{source} and {target}")
        detail = (res.stderr or "").strip().splitlines()
        reason = f" ({detail[-1]})" if detail else ""
        return False, False, f"User {uid}:{gid} can't write to {where}{reason}"
    results = res.stdout.split()
    return "hardlink" in results, "move" in results, None


def access_pairs(state: StackState) -> list[tuple[Path, Path]]:
    """Download folder -> library folder pairs that the selected apps move files between."""
    root, storage = Path(state.storage.media_root), state.storage
    if "qbittorrent" in state.apps:
        source = root / storage.downloads_dir
    elif "sabnzbd" in state.apps:
        source = root / "usenet/complete"
    else:
        return []
    return [
        (source, root / folder)
        for app, folder in (
            ("radarr", storage.movies_dir),
            ("sonarr", storage.tv_dir),
            ("lidarr", storage.music_dir),
            ("chaptarr", storage.books_dir),
            ("chaptarr", storage.audiobooks_dir),
        )
        if app in state.apps
    ]


def find_unwritable_folders(library: Path, uid: int, gid: int) -> list[str]:
    """Existing title/season folders where the apps' user can't add files."""
    res = run_as(
        uid, gid, 'find "$1" -mindepth 1 -maxdepth 2 -type d ! -writable -print', str(library)
    )
    return res.stdout.splitlines()


def check_media_access(state: StackState, console: Console) -> None:
    """Stop before any container is changed if the apps' user can't use the media folders."""
    for source, target in access_pairs(state):
        hardlinks, _, error = check_folder_access(source, target, state.puid, state.pgid)
        if error:
            raise RuntimeError(f"{error}. No containers were changed.")
        if hardlinks:
            console.print(f"[green]✓[/green] Write and hardlink test passed: {source} → {target}")
        else:
            console.print(
                f"[yellow]![/yellow] Writing works but hardlinks don't: {source} → {target}. "
                "Torrents that keep seeding will take up space twice."
            )
        blocked = find_unwritable_folders(target, state.puid, state.pgid)
        if blocked:
            console.print(
                f"[yellow]![/yellow] {len(blocked)} existing folders in {target} can't be written to by "
                f"{state.puid}:{state.pgid} (e.g. {blocked[0]}). New files for those titles will fail to "
                "import until the folder owner or permissions are changed where the files are stored."
            )


def ensure_config_directories(
    state: StackState, console: Console, *, skip: set[str] | None = None, dry_run: bool = False
) -> None:
    """Create app settings folders on the server's own disk."""
    if dry_run:
        console.print(f"[dim](dry-run) Would create app settings folders under {STACKS_DIR}[/dim]")
        return
    STACK_DIR.mkdir(parents=True, exist_ok=True)
    for app in state.apps:
        if skip and app in skip:
            continue
        app_cfg = app_config_dir(app)
        app_cfg.mkdir(parents=True, exist_ok=True)
        _safe_chown(app_cfg, state.puid, state.pgid)
        _safe_chmod(app_cfg, 0o775)

    # Optional local SSD incomplete directory for SABnzbd on NAS setups
    if state.storage.mode == "nas" and state.storage.sabnzbd_incomplete_mode == "local_ssd":
        inc = Path(state.storage.sabnzbd_local_incomplete_path)
        inc.mkdir(parents=True, exist_ok=True)
        _safe_chown(inc, state.puid, state.pgid)
        _safe_chmod(inc, 0o775)


def find_mount_point(path: str | Path) -> Path:
    """Return the mount that holds `path` ("/" if it is on the system disk)."""
    current = Path(path)
    while not os.path.ismount(current) and current != current.parent:
        current = current.parent
    return current


def configure_media_wait(state: StackState, console: Console, *, dry_run: bool = False) -> None:
    """Make Docker wait at boot for a media folder that is on a separate mount.

    Docker still starts if the mount never appears, so unrelated containers keep working.
    Mounts created by the installer itself (NAS mode) have their own systemd dependency.
    """
    subdirs = media_subdirs(state)
    needed = (
        state.storage.mode == "local"
        and bool(subdirs)
        and find_mount_point(state.storage.media_root) != Path("/")
    )
    if dry_run:
        if needed:
            console.print(f"[dim](dry-run) Would make Docker wait for {state.storage.media_root}[/dim]")
        return
    if not needed:
        if DOCKER_WAIT_DROPIN.exists():
            DOCKER_WAIT_DROPIN.unlink()
            run_cmd(["systemctl", "daemon-reload"], check=False, capture=True)
        return

    # Look for a folder inside the mount: the empty mount point itself always exists
    probe = Path(state.storage.media_root) / subdirs[0]
    MEDIA_WAIT_SCRIPT.write_text(
        "#!/bin/sh\n"
        "# Written by arr-installer: wait up to 3 minutes for the media mount before Docker starts\n"
        f"probe={shlex.quote(str(probe))}\n"
        "tries=0\n"
        'until timeout -s KILL 10 test -d "$probe"; do\n'
        "    tries=$((tries + 1))\n"
        '    if [ "$tries" -ge 18 ]; then\n'
        '        echo "Media folder $probe is not available; starting Docker anyway"\n'
        "        exit 0\n"
        "    fi\n"
        "    sleep 10\n"
        "done\n",
        encoding="utf-8",
    )
    MEDIA_WAIT_SCRIPT.chmod(0o755)
    DOCKER_WAIT_DROPIN.parent.mkdir(parents=True, exist_ok=True)
    DOCKER_WAIT_DROPIN.write_text(
        "[Unit]\nWants=network-online.target\nAfter=network-online.target\n\n"
        f"[Service]\nExecStartPre=-{MEDIA_WAIT_SCRIPT}\nTimeoutStartSec=infinity\n",
        encoding="utf-8",
    )
    run_cmd(["systemctl", "daemon-reload"], check=False, capture=True)
    console.print(
        f"[green]✓[/green] Docker will wait for [cyan]{state.storage.media_root}[/cyan] after a reboot."
    )


def directory_has_files(path: str | Path) -> bool:
    """Return True if any non-directory file exists anywhere under `path`."""
    root = Path(path)
    if not root.exists():
        return False
    for _, _, files in os.walk(root):
        if files:
            return True
    return False


def migrate_storage_data(
    old_root: str | Path,
    new_root: str | Path,
    action: MigrationAction,
    console: Console,
    *,
    dry_run: bool = False,
) -> None:
    """Migrate existing media/downloads between storage locations preserving hardlinks."""
    src = Path(old_root)
    dst = Path(new_root)

    if action == "skip":
        console.print("[dim]Skipping data migration as requested.[/dim]")
        return

    if src.resolve() == dst.resolve():
        return

    if not src.exists() or not directory_has_files(src):
        console.print(f"[dim]No files found in {src}; nothing to migrate.[/dim]")
        return

    cmd = [
        "rsync",
        "-aH",  # archive + preserve hardlinks
        "--info=progress2",
        "--no-inc-recursive",
    ]
    if action == "move":
        cmd.append("--remove-source-files")

    cmd.extend([f"{src}/", f"{dst}/"])

    verb = "Moving" if action == "move" else "Copying"
    console.print(f"{verb} existing data from [cyan]{src}[/cyan] → [cyan]{dst}[/cyan]...")

    if dry_run:
        console.print(f"[dim](dry-run) Would run: {' '.join(cmd)}[/dim]")
        return

    dst.mkdir(parents=True, exist_ok=True)
    res = run_cmd(cmd, check=False)
    if res.returncode not in (0, 23):
        # Exit 23 can occur on CIFS/NFS when chmod/chown of some attributes isn't supported
        raise RuntimeError(f"rsync migration failed with exit code {res.returncode}")

    if action == "move":
        # Remove empty directories left behind under src (keep src itself)
        for root, dirs, files in os.walk(src, topdown=False):
            p = Path(root)
            if p == src:
                continue
            if not files and not any(p.iterdir()):
                try:
                    p.rmdir()
                except OSError:
                    pass

    console.print(f"[green]✓[/green] Data migration ({action}) complete.")
