"""TRaSH Guides directory tree provisioning and rsync-based storage migration."""

from __future__ import annotations

import os
from pathlib import Path

from rich.console import Console

from arr_installer.constants import CONFIG_DIR, STACK_DIR, STACKS_DIR, TRASH_SUBDIRS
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


def ensure_trash_directories(
    state: StackState,
    console: Console,
    *,
    dry_run: bool = False,
) -> None:
    """Create stack config dirs and TRaSH-compliant /data directory hierarchy."""
    media_root = Path(state.storage.media_root)
    console.print(f"Ensuring TRaSH directory layout under [cyan]{media_root}[/cyan]...")

    if dry_run:
        console.print(
            f"[dim](dry-run) Would create {len(TRASH_SUBDIRS)} TRaSH subdirs under {media_root} "
            f"and app configs under {CONFIG_DIR}.[/dim]"
        )
        return

    # 1. Stack & app config directories (always local SSD)
    STACK_DIR.mkdir(parents=True, exist_ok=True)
    CONFIG_DIR.mkdir(parents=True, exist_ok=True)
    _safe_chown(CONFIG_DIR, state.puid, state.pgid)
    # qBittorrent keeps its settings inside its own stack folder
    for app in state.apps:
        app_cfg = (
            STACKS_DIR / "qbittorrent" / "qbittorrent" / "config"
            if app == "qbittorrent"
            else CONFIG_DIR / app
        )
        app_cfg.mkdir(parents=True, exist_ok=True)
        _safe_chown(app_cfg, state.puid, state.pgid)
        _safe_chmod(app_cfg, 0o775)

    # 2. Optional local SSD incomplete directory for SABnzbd on NAS setups
    if (
        state.storage.mode == "nas"
        and state.storage.sabnzbd_incomplete_mode == "local_ssd"
    ):
        inc = Path(state.storage.sabnzbd_local_incomplete_path)
        inc.mkdir(parents=True, exist_ok=True)
        _safe_chown(inc, state.puid, state.pgid)
        _safe_chmod(inc, 0o775)

    # 3. Unified media root + TRaSH sub-directories
    media_root.mkdir(parents=True, exist_ok=True)
    _safe_chown(media_root, state.puid, state.pgid)
    _safe_chmod(media_root, 0o775)

    for rel in TRASH_SUBDIRS:
        target = media_root / rel
        target.mkdir(parents=True, exist_ok=True)
        _safe_chown(target, state.puid, state.pgid)
        _safe_chmod(target, 0o775)

    console.print(
        f"[green]✓[/green] TRaSH folder structure ready at [cyan]{media_root}[/cyan] "
        f"(owner {state.puid}:{state.pgid}, mode 775)."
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
