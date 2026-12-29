"""Which servers to scan: the curated Masto list, plus joinmastodon.org with --wide."""

from __future__ import annotations

import json
import os
import sys
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from .models import host_of
from .net import Client

LIST_URL = "https://raw.githubusercontent.com/C3n7ral051nt4g3ncy/Masto/master/fediverse_instances.json"
DIRECTORY_URL = "https://api.joinmastodon.org/servers"
MAX_AGE = 24 * 3600


@dataclass(slots=True, frozen=True)
class Server:
    domain: str
    page: str = ""  # profile page pattern, with {account}
    marker: str = ""  # text that only appears on an existing profile page
    known: tuple[str, ...] = ()  # accounts that should exist there
    handle_domain: str = ""  # when handles use another domain: @user@example.org on social.example.org


def cache_dir() -> Path:
    if sys.platform == "darwin":
        base = Path.home() / "Library" / "Caches"
    elif os.name == "nt":
        base = Path(os.environ.get("LOCALAPPDATA") or Path.home() / "AppData" / "Local")
    else:
        base = Path(os.environ.get("XDG_CACHE_HOME") or Path.home() / ".cache")
    return base / "masto"


def bundled_file() -> Path:
    """The list shipped with Masto: inside the installed package, or at the root of a clone."""
    here = Path(__file__).resolve().parent
    installed = here / "fediverse_instances.json"
    return installed if installed.exists() else here.parent / "fediverse_instances.json"


def parse_list(data: Any) -> list[Server]:
    """Read the fediverse_instances.json format (unchanged since v2)."""
    servers: dict[str, Server] = {}
    for site in data["sites"]:
        page = site.get("uri_check", "")
        domain = host_of(page.replace("{account}", "x"))
        if domain and site.get("valid", True) and domain not in servers:
            servers[domain] = Server(domain, page, site.get("e_string", ""), tuple(site.get("known") or ()))
    if not servers:
        raise ValueError("no servers in the list")
    return list(servers.values())


def parse_directory(data: Any) -> list[Server]:
    servers = [
        Server(entry["domain"].lower())
        for entry in data
        if isinstance(entry, dict) and host_of(f"https://{entry.get('domain')}/")
    ]
    if not servers:
        raise ValueError("no servers in the directory")
    return servers


async def _load(client: Client, url: str, name: str, parse, refresh: bool) -> list[Server] | None:
    """Today's cached copy, else a fresh download, else an older cached copy."""
    cached = cache_dir() / name
    try:
        if not refresh and time.time() - cached.stat().st_mtime < MAX_AGE:
            return parse(json.loads(cached.read_bytes()))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        pass
    reply = await client.get(url)
    if reply.status == 200:
        try:
            servers = parse(reply.json())
        except (ValueError, KeyError, TypeError, AttributeError):
            pass
        else:
            try:
                cached.parent.mkdir(parents=True, exist_ok=True)
                cached.write_bytes(reply.body)
            except OSError:
                pass  # a read-only home folder is no reason to stop
            return servers
    try:
        return parse(json.loads(cached.read_bytes()))
    except (OSError, ValueError, KeyError, TypeError, AttributeError):
        return None


async def load_servers(
    client: Client, *, wide: bool = False, refresh: bool = False, file: str | None = None
) -> tuple[list[Server], list[str]]:
    """Return the servers to scan and any warnings worth showing."""
    warnings: list[str] = []
    if file:
        servers = parse_list(json.loads(Path(file).read_bytes()))
    else:
        servers = await _load(client, LIST_URL, "servers.json", parse_list, refresh)
        if servers is None:
            servers = parse_list(json.loads(bundled_file().read_bytes()))
    if wide:
        extra = await _load(client, DIRECTORY_URL, "directory.json", parse_directory, refresh)
        if extra is None:
            warnings.append("Could not read the joinmastodon.org directory: scanning the Masto list only.")
        known = {server.domain for server in servers}
        servers += [server for server in extra or [] if server.domain not in known]
    return servers, warnings
