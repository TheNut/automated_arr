"""Link Chaptarr and SeerrNG to an Audiobookshelf the user already runs.

Audiobookshelf's own compose file, libraries and settings are never changed. The only thing added
there is an API key named after each app that connects to it.
"""

from __future__ import annotations

import json
from dataclasses import dataclass
from pathlib import PurePosixPath

import httpx
from rich.console import Console

from arr_installer.configurators.arr_common import ArrApiClient, _validation_message
from arr_installer.system.ubuntu import run_cmd


@dataclass(frozen=True)
class Audiobookshelf:
    """A running Audiobookshelf container."""

    port: int
    mounts: tuple[tuple[str, str], ...]  # (folder on the server, folder inside the container)

    def inside_path(self, path: str) -> str | None:
        """Where Audiobookshelf sees a folder on the server, or None if it can't."""
        target = PurePosixPath(path)
        matches = [m for m in self.mounts if target.is_relative_to(m[0])]
        if not matches:
            return None
        source, destination = max(matches, key=lambda m: len(m[0]))
        return str(PurePosixPath(destination) / target.relative_to(source))


def find_audiobookshelf() -> Audiobookshelf | None:
    """Find a running Audiobookshelf container by its image name."""
    listed = run_cmd(
        ["docker", "ps", "--format", "{{.ID}} {{.Image}}"], check=False, capture=True, timeout=15
    )
    for line in (listed.stdout or "").splitlines():
        container_id, _, image = line.partition(" ")
        if "audiobookshelf" not in image.lower():
            continue
        result = run_cmd(
            ["docker", "inspect", container_id], check=False, capture=True, timeout=15
        )
        try:
            info = json.loads(result.stdout)[0]
        except (ValueError, IndexError):
            continue
        ports = (info.get("NetworkSettings") or {}).get("Ports") or {}
        published = [b["HostPort"] for bindings in ports.values() for b in bindings or []]
        if published:
            mounts = tuple(
                (m["Source"], m["Destination"]) for m in info.get("Mounts") or [] if m.get("Source")
            )
            return Audiobookshelf(port=int(published[0]), mounts=mounts)
    return None


class AbsSession:
    """A signed-in Audiobookshelf session. An API key it creates is removed again unless kept."""

    def __init__(
        self, server: Audiobookshelf, lan_ip: str, login: tuple[str, str], client: httpx.Client
    ) -> None:
        self.base = f"http://{lan_ip}:{server.port}"
        self.http = client
        self._created: str | None = None
        self.login_name = login[0]
        resp = client.post(f"{self.base}/login", json={"username": login[0], "password": login[1]})
        if resp.status_code == 401:
            raise RuntimeError(f"it doesn't accept the login for {login[0]}.")
        resp.raise_for_status()
        self.user = resp.json()["user"]
        token = self.user.get("accessToken") or self.user["token"]
        self.headers = {"Authorization": f"Bearer {token}"}
        resp = client.get(f"{self.base}/api/libraries", headers=self.headers)
        resp.raise_for_status()
        self.libraries: list[dict] = resp.json()["libraries"]

    def __enter__(self) -> AbsSession:
        return self

    def __exit__(self, *_: object) -> None:
        if self._created:
            try:
                self.http.delete(f"{self.base}/api/api-keys/{self._created}", headers=self.headers)
            except httpx.HTTPError:
                pass

    def library_for(self, path: str) -> tuple[dict, dict] | None:
        """The book library and library folder that cover `path`."""
        for library in self.libraries:
            if library.get("mediaType") != "book":
                continue
            for folder in library.get("folders") or []:
                if PurePosixPath(path).is_relative_to(folder["fullPath"]):
                    return library, folder
        return None

    def create_key(self, name: str) -> str:
        resp = self.http.post(
            f"{self.base}/api/api-keys",
            headers=self.headers,
            json={"name": name, "userId": self.user["id"], "isActive": True},
        )
        if resp.status_code == 403:
            raise RuntimeError(f"{self.login_name} is not an administrator there, which this needs.")
        if resp.status_code == 404 and self.user.get("token"):
            return self.user["token"]  # versions before 2.26 have one permanent token per user
        resp.raise_for_status()
        created = resp.json()["apiKey"]
        self._created = created["id"]
        return created["apiKey"]

    def keep_key(self) -> None:
        self._created = None


def link_audiobookshelf(
    abs_server: Audiobookshelf,
    *,
    chaptarr_url: str,
    chaptarr_api_key: str,
    lan_ip: str,
    media_root: str,
    folders: dict[str, str],
    login: tuple[str, str] | None,
    console: Console,
    abs_client: httpx.Client | None = None,
    chaptarr_client: httpx.Client | None = None,
) -> bool:
    """Make Chaptarr tell Audiobookshelf about new books. Returns True if they are linked.

    `folders` maps "ebook"/"audiobook" to folders relative to the media root.
    """

    def warn(message: str) -> bool:
        console.print(f"[yellow]![/yellow] Audiobookshelf was not linked to Chaptarr: {message}")
        return False

    http = abs_client or httpx.Client(timeout=30.0)
    try:
        with ArrApiClient(chaptarr_url, chaptarr_api_key, api_version="v1", client=chaptarr_client) as api:
            if any(n.get("implementation") == "AudioBookShelf" for n in api.get("notification")):
                return True  # linked before, or set up by the user
            if not login or not login[1]:
                return warn("re-run the installer and choose to set the Web UI login to link them.")

            with AbsSession(abs_server, lan_ip, login, http) as session:
                roots = {str(r["path"]).rstrip("/"): r["id"] for r in api.get("rootfolder")}
                mappings = []
                for media, folder in folders.items():
                    inside = abs_server.inside_path(f"{media_root.rstrip('/')}/{folder}")
                    root_id = roots.get(f"/data/{folder}")
                    found = session.library_for(inside) if inside else None
                    if found and root_id:
                        mappings.append(
                            {
                                "rootFolderId": root_id,
                                "mediaType": media,
                                "libraryId": found[0]["id"],
                                "libraryFolderId": found[1]["id"],
                                "libraryFolderPath": found[1]["fullPath"],
                            }
                        )
                    elif media == "audiobook" and root_id:
                        warn(
                            f"none of its libraries include {inside}. Add that folder to a library in "
                            "Audiobookshelf, then re-run the installer."
                            if inside
                            else f"it can't see {folder}. Add that folder to its compose file first."
                        )
                if not mappings:
                    return False

                key = session.create_key("Chaptarr")
                schema = next(
                    (
                        s
                        for s in api.get("notification/schema")
                        if s.get("implementation") == "AudioBookShelf"
                    ),
                    None,
                )
                if schema is None:
                    raise RuntimeError("this version of Chaptarr has no Audiobookshelf connection")
                values = {"host": lan_ip, "port": abs_server.port, "useSsl": False, "apiKey": key}
                api.post(
                    "notification",
                    {
                        **schema,
                        "name": "Audiobookshelf",
                        "enable": True,
                        "onReleaseImport": True,
                        "onUpgrade": True,
                        "onRename": True,
                        "onBookFileDelete": True,
                        "fields": [
                            {**f, "value": values[f["name"]]} if f.get("name") in values else f
                            for f in schema.get("fields", [])
                        ],
                        "audioBookShelfLibraryMappings": mappings,
                    },
                )
                session.keep_key()
    except httpx.HTTPStatusError as exc:
        return warn(_validation_message(exc.response))
    except (httpx.HTTPError, RuntimeError, ValueError, KeyError) as exc:
        return warn(str(exc) or type(exc).__name__)
    finally:
        if abs_client is None:
            http.close()
    names = ", ".join(m["mediaType"] + "s" for m in mappings)
    console.print(f"[green]✓[/green] Chaptarr linked to your Audiobookshelf ({names}).")
    return True
