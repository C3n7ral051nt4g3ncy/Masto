"""A fake fediverse on localhost: many servers behind one HTTPS port.

Each server answers the way the real software does (checked against the
Mastodon source), so the tests exercise the real network code, TLS included.
"""

from __future__ import annotations

import asyncio
import socket
import ssl
from dataclasses import dataclass, field

import trustme
from aiohttp import web
from aiohttp.abc import AbstractResolver

from masto.net import Client


def snowflake(iso: str) -> str:
    from datetime import datetime

    return str(int(datetime.fromisoformat(iso).timestamp() * 1000) << 16 | 0x1234)


def account(server: str, username: str, **extra) -> dict:
    signed_up = extra.pop("signed_up", "2022-11-07T18:42:13+00:00")
    base = {
        "id": snowflake(signed_up),
        "username": username,
        "acct": username,
        "display_name": username.title(),
        "locked": False,
        "bot": False,
        "discoverable": True,
        "group": False,
        "created_at": f"{signed_up[:10]}T00:00:00.000Z",
        "note": "<p>Hello</p>",
        "url": f"https://{server}/@{username}",
        "uri": f"https://{server}/users/{username}",
        "avatar": f"https://{server}/avatars/original/missing.png",
        "header": f"https://{server}/headers/original/missing.png",
        "followers_count": 10,
        "following_count": 5,
        "statuses_count": 3,
        "last_status_at": "2026-12-20",
        "fields": [],
    }
    return base | extra


@dataclass
class Host:
    kind: str = "mastodon"  # mastodon, closed, misskey, webpage, blocked, limited, broken, parked, expired, website, dead, mute, badcert
    accounts: dict[str, dict] = field(default_factory=dict)
    gone: set[str] = field(default_factory=set)
    known: list[dict] = field(default_factory=list)  # remote accounts this server has met
    posts: dict[str, list] = field(default_factory=dict)
    aliases: dict[str, list] = field(default_factory=dict)
    web_domain: str = ""  # where the profiles live when it is not this domain
    delay: float = 0.0
    page_size: int = 0


class Fediverse:
    def __init__(self) -> None:
        self.hosts: dict[str, Host] = {}
        self.files: dict[str, object] = {}  # "host/path" -> JSON
        self.log: list[str] = []
        self.port = 0

    def add(self, domain: str, *accounts: dict, **options) -> Host:
        host = Host(accounts={a["username"].lower(): a for a in accounts}, **options)
        self.hosts[domain] = host
        return host

    # ------------------------------------------------------------- the server

    async def handle(self, request: web.Request) -> web.StreamResponse:
        name = request.host.split(":")[0]
        self.log.append(f"{name}{request.path_qs}")
        if (key := f"{name}{request.path}") in self.files:
            return web.json_response(self.files[key])
        host = self.hosts.get(name)
        if host is None:
            return web.Response(status=404)
        if host.delay:
            await asyncio.sleep(host.delay)
        if host.kind == "mute":
            await asyncio.sleep(3600)
        if host.kind == "blocked":
            return web.Response(status=403, text="<title>Just a moment...</title>", content_type="text/html")
        if host.kind == "limited":
            return web.json_response({"error": "Too many requests"}, status=429)
        if host.kind == "broken":
            return web.Response(status=502, text="Bad gateway")
        if host.kind == "expired":  # what awscommunity.social became
            raise web.HTTPFound("https://domains-for-sale.test/buy")
        if host.kind == "website":
            return web.Response(status=404, text="<h1>Not found</h1>", content_type="text/html")
        if host.kind == "parked":
            return web.Response(text="<h1>This domain is for sale</h1>", content_type="text/html")
        path = request.path
        if path == "/api/v1/accounts/lookup":
            return self.lookup(host, request.query["acct"].lower())
        if path == "/.well-known/webfinger":
            return self.webfinger(name, host, request.query["resource"])
        if path == "/.well-known/nodeinfo":
            return web.json_response({"links": [{"rel": "x", "href": f"https://{name}/nodeinfo/2.0"}]})
        if path == "/api/v2/search":
            if request.query.get("offset") or request.query.get("resolve"):
                return web.json_response({"error": "not supported without authentication"}, status=401)
            return web.json_response(
                {"accounts": [*host.known, *host.accounts.values()], "statuses": [], "hashtags": []}
            )
        if path.startswith("/api/v1/accounts/"):
            return self.account_resource(host, request)
        if path.startswith("/users/") and "activity+json" in request.headers.get("Accept", ""):
            username = path.split("/")[2].lower()
            if username in host.accounts and username in host.aliases:
                return web.json_response({"id": path, "type": "Person", "alsoKnownAs": host.aliases[username]})
            return web.json_response({"error": "Request not signed"}, status=401)
        if path.startswith("/@"):
            return self.page(name, host, path[2:].lower())
        return web.json_response({"error": "Record not found"}, status=404)

    def lookup(self, host: Host, username: str) -> web.Response:
        if host.kind in ("closed", "webpage"):
            return web.json_response({"error": "This method requires an authenticated user"}, status=401)
        if host.kind == "misskey" or host.web_domain:
            return web.Response(status=404, text="<html>Not found</html>", content_type="text/html")
        if username in host.accounts:
            return web.json_response(host.accounts[username])
        return web.json_response({"error": "Record not found"}, status=404)

    def webfinger(self, name: str, host: Host, resource: str) -> web.Response:
        if host.kind == "webpage":
            return web.Response(status=403)
        username, _, domain = resource.removeprefix("acct:").partition("@")
        username = username.lower()
        if username in host.gone:
            return web.Response(status=410)
        if username not in host.accounts or domain != name:
            return web.Response(status=404)
        home = host.web_domain or name
        links = [
            {
                "rel": "http://webfinger.net/rel/profile-page",
                "type": "text/html",
                "href": f"https://{home}/@{username}",
            },
            {"rel": "self", "type": "application/activity+json", "href": f"https://{home}/users/{username}"},
        ]
        return web.json_response({"subject": resource, "links": links})

    def account_resource(self, host: Host, request: web.Request) -> web.Response:
        _, _, _, _, account_id, what = request.path.split("/")
        username = next((n for n, a in host.accounts.items() if a["id"] == account_id), "")
        if what == "featured_tags":
            return web.json_response([{"name": "osint"}, {"name": "ctf"}] if username else [])
        posts = host.posts.get(username, [])
        if max_id := request.query.get("max_id"):
            posts = [post for post in posts if int(post["id"]) < int(max_id)]
        return web.json_response(posts[: int(request.query.get("limit", 20))])

    def page(self, name: str, host: Host, username: str) -> web.Response:
        padding = "<!-- " + "x" * host.page_size + " -->"
        if username in host.gone:
            return web.Response(status=410, text="gone")
        if username in host.accounts:
            html = f"<title>{username} (@{username}@{name}) - {name}</title>{padding}"
            return web.Response(text=html, content_type="text/html")
        return web.Response(status=404, text=f"<title>The page isn't here</title>{padding}", content_type="text/html")

    # ------------------------------------------------------------- plumbing

    async def __aenter__(self) -> Fediverse:
        ca = trustme.CA()
        server_tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        good = [name for name, host in self.hosts.items() if host.kind != "badcert"]
        good += [key.split("/")[0] for key in self.files]
        ca.issue_cert(*dict.fromkeys(good or ["example.test"])).configure_cert(server_tls)
        self.tls = ssl.create_default_context()
        ca.configure_trust(self.tls)
        app = web.Application()
        app.router.add_get("/{tail:.*}", self.handle)
        self.runner = web.AppRunner(app, shutdown_timeout=0.1)
        await self.runner.setup()
        site = web.TCPSite(self.runner, "127.0.0.1", 0, ssl_context=server_tls)
        await site.start()
        self.port = site._server.sockets[0].getsockname()[1]
        return self

    async def __aexit__(self, *_) -> None:
        await self.runner.cleanup()

    def client(self, **options) -> Client:
        options.setdefault("timeout", 2)
        return Client(resolver=FakeDNS(self), tls=self.tls, **options)


class FakeDNS(AbstractResolver):
    def __init__(self, fediverse: Fediverse) -> None:
        self.fediverse = fediverse

    async def resolve(self, host, port=0, family=socket.AF_INET):
        entry = self.fediverse.hosts.get(host)
        if (entry is None or entry.kind == "dead") and not any(
            key.startswith(f"{host}/") for key in self.fediverse.files
        ):
            raise OSError("Name or service not known")
        return [
            {
                "hostname": host,
                "host": "127.0.0.1",
                "port": self.fediverse.port,
                "family": socket.AF_INET,
                "proto": 0,
                "flags": 0,
            }
        ]

    async def close(self) -> None:
        return None
