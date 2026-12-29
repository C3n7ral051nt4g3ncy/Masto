"""The questions Masto asks: username everywhere, one profile, one server."""

from __future__ import annotations

import asyncio
from collections.abc import Callable, Iterable
from dataclasses import dataclass, field, replace
from typing import Any
from urllib.parse import quote

from .models import (
    USERNAME,
    Account,
    Status,
    account_from_api,
    as_list,
    host_of,
    now,
    read_html,
    web_url,
)
from .net import Client, Reply
from .servers import Server

# Big servers whose public search is open. Each one has met a different part of
# the fediverse, so together they reveal accounts on servers nobody listed.
HUBS = ("mastodon.social", "mstdn.social", "mastodon.online", "infosec.exchange")

ACTIVITY_JSON = 'application/activity+json, application/ld+json; profile="https://www.w3.org/ns/activitystreams"'


# --------------------------------------------------------------------------- one account


async def ask_profile_api(client: Client, server: str, username: str) -> tuple[Account | None, Reply]:
    """GET /api/v1/accounts/lookup: the whole public profile in one small answer."""
    url = f"https://{server}/api/v1/accounts/lookup"
    reply = await client.get(url, {"acct": username})
    data = reply.json() if reply.status == 200 else None
    if isinstance(data, dict) and data.get("id"):
        account = account_from_api(data, server, "profile API", f"{url}?acct={quote(username)}")
        if account.username.lower() == username.lower():
            return account, reply
    return None, reply


async def ask_webfinger(
    client: Client, server: str, username: str, handle_domain: str = ""
) -> tuple[Account | None, Reply]:
    """GET /.well-known/webfinger: spoken by all fediverse software, open almost everywhere."""
    url = f"https://{server}/.well-known/webfinger"
    resource = f"acct:{username}@{handle_domain or server}"
    reply = await client.get(url, {"resource": resource}, accept="application/jrd+json, application/json")
    evidence = f"{url}?resource={resource}"
    account = Account(
        username,
        server,
        f"https://{server}/@{username}",
        Status.ABSENT,
        source="WebFinger",
        checked_at=now(),
        evidence_url=evidence,
    )
    if reply.status == 410:
        account.status, account.reason = Status.GONE, "deleted or suspended"
        return account, reply
    if reply.status == 200:
        data = reply.json()
        if isinstance(data, dict) and isinstance(data.get("links"), list) and data["links"]:
            account.status, account.raw = Status.FOUND, data
            links = [link for link in data["links"] if isinstance(link, dict)]
            for rel in ("http://webfinger.net/rel/profile-page", "self"):
                page = next((web_url(link.get("href")) for link in links if link.get("rel") == rel), "")
                if page:
                    account.url = page
                    break
            return account, reply
    if reply.status in (400, 404):
        return account, reply
    return None, reply


async def ask_web_page(client: Client, server: Server, username: str) -> Account | None:
    """Last resort, and the only method v2 had: load the page and look for a marker."""
    if not (server.page and server.marker):
        return None
    url = server.page.replace("{account}", quote(username))
    reply = await client.get(url, accept="text/html")
    statuses = {404: Status.ABSENT, 410: Status.GONE}
    if reply.status == 200 and server.marker in reply.text:
        status = Status.FOUND
    elif reply.status in statuses:
        status = statuses[reply.status]
    else:
        return None
    return Account(
        username,
        server.domain,
        url,
        status,
        source="web page",
        checked_at=now(),
        evidence_url=url,
        reason="deleted or suspended" if status is Status.GONE else "",
    )


async def speaks_fediverse(client: Client, domain: str) -> bool:
    """NodeInfo: how fediverse software of any kind introduces itself."""
    data = (await client.get(f"https://{domain}/.well-known/nodeinfo")).json()
    return isinstance(data, dict) and isinstance(data.get("links"), list)


async def check_account(client: Client, server: Server, username: str) -> Account:
    """Does this username exist on this server? Never guesses: may answer UNKNOWN.

    Both questions leave together because most servers need both. WebFinger is how
    a server admits that an account was deleted (410), and the only answer that
    software other than Mastodon gives.
    """
    second = asyncio.create_task(ask_webfinger(client, server.domain, username, server.handle_domain))
    try:
        account, api = await ask_profile_api(client, server.domain, username)
        if account:
            return account
        account, finger = await second
    finally:
        second.cancel()
    if account and account.status is not Status.ABSENT:
        return account
    absent = Account(
        username,
        server.domain,
        f"https://{server.domain}/@{username}",
        Status.ABSENT,
        source="profile API",
        checked_at=now(),
        evidence_url=api.url,
    )
    unknown = replace(
        absent,
        status=Status.UNKNOWN,
        source="",
        reason=(api if api.reached or not finger.reached else finger).problem,
        http_status=api.status or finger.status,
    )
    answer = api.json()
    if api.status == 404 and isinstance(answer, dict) and "error" in answer:
        return absent
    if 404 in (api.status, finger.status):
        # Any web server says 404 to a page it never heard of. An expired domain
        # does too, so a bare 404 only counts when a fediverse server says it.
        if await speaks_fediverse(client, server.domain):
            return account or absent
        elsewhere = host_of(api.final_url)
        if elsewhere and elsewhere != server.domain:
            unknown.reason = f"now redirects to {elsewhere}"
            return unknown
        unknown.reason = "not a fediverse server any more"
    if (api.reached or finger.reached) and (account := await ask_web_page(client, server, username)):
        return account
    return unknown


# --------------------------------------------------------------------------- username scan


@dataclass(slots=True)
class Scan:
    username: str
    accounts: list[Account] = field(default_factory=list)
    checked: int = 0
    seconds: float = 0.0
    requests: int = 0
    started_at: str = field(default_factory=now)
    warnings: list[str] = field(default_factory=list)

    @property
    def not_checked(self) -> list[Account]:
        """Accounts whose own server gave no usable answer, copies found elsewhere included."""
        return [account for account in self.accounts if account.status is Status.UNKNOWN or account.copy_only]

    def having(self, status: Status) -> list[Account]:
        return [account for account in self.accounts if account.status is status]

    @property
    def found(self) -> list[Account]:
        return self.having(Status.FOUND)


async def search_hub(client: Client, hub: str, username: str) -> tuple[list[Account], str]:
    """Copies of matching accounts that a big server has collected from elsewhere, and any problem."""
    url = f"https://{hub}/api/v2/search"
    reply = await client.get(url, {"q": username, "type": "accounts", "limit": "40"})
    data = reply.json() if reply.status == 200 else None
    if not isinstance(data, dict) or not isinstance(data.get("accounts"), list):
        return [], reply.problem
    copies = []
    for entry in data["accounts"]:
        if not isinstance(entry, dict):
            continue
        home = host_of(str(entry.get("url") or ""))
        if not home:
            continue
        copy = account_from_api(entry, home, f"copy on {hub}", f"{url}?q={quote(username)}&type=accounts")
        copy.registered_at = ""  # the ID belongs to the hub, not to the home server
        if copy.username.lower() == username.lower():
            copies.append(copy)
    return copies, ""


def _fill_from_copy(account: Account, copy: Account) -> Account:
    """Complete a bare answer with what another server remembers of the account."""
    if account.status is Status.FOUND and account.source != "profile API":
        copy.source = f"{account.source} + {copy.source}"
        return copy
    if account.status is Status.UNKNOWN:
        copy.copy_only, copy.reason, copy.http_status = True, account.reason, account.http_status
        return copy
    if account.status is Status.ABSENT:
        # Another server has met this account, but its own server says it does not exist
        copy.status, copy.reason = Status.GONE, f"no longer on its server, details from a {copy.source}"
        return copy
    if account.status is Status.GONE and not account.display_name:
        # The home server erased it, the copy has not been erased yet
        copy.status, copy.reason = Status.GONE, f"{account.reason}, details from a {copy.source}"
        return copy
    return account


def _not_checked(username: str, domain: str, reason: str) -> Account:
    url = f"https://{domain}/@{username}"
    return Account(username, domain, url, Status.UNKNOWN, reason=reason, checked_at=now())


async def scan_username(
    client: Client,
    username: str,
    servers: Iterable[Server],
    *,
    hubs: Iterable[str] = HUBS,
    patient: bool = False,
    on_progress: Callable[[int, int, Account | None], None] = lambda done, total, account: None,
) -> Scan:
    """Look for a username on every server at once.

    Once 80% of the servers have answered, the others get a little longer (at
    least 3 s) and are then reported as not checked. A list always has a few dead
    servers, and nobody should wait for those. patient=True waits for all of them.
    """
    scan = Scan(username)
    loop = asyncio.get_running_loop()
    start, before = loop.time(), client.requests
    copies: dict[str, Account] = {}
    checks: dict[str, asyncio.Task[Account]] = {}
    tasks: set[asyncio.Task] = set()
    done = 0

    async def check(server: Server) -> Account:
        nonlocal done
        try:
            account = await check_account(client, server, username)
        except Exception as error:  # whatever one server sends, the others still count
            account = _not_checked(username, server.domain, f"unreadable answer ({type(error).__name__})")
        done += 1
        on_progress(done, len(checks), account)
        return account

    def enqueue(server: Server) -> None:
        if server.domain not in checks:
            checks[server.domain] = asyncio.create_task(check(server))
            tasks.add(checks[server.domain])

    async def ask_hub(hub: str) -> None:
        try:
            found, problem = await search_hub(client, hub, username)
        except Exception as error:
            found, problem = [], f"unreadable answer ({type(error).__name__})"
        if problem:
            scan.warnings.append(f"Search on {hub} is not available: {problem}.")
        for copy in found:
            copies.setdefault(copy.server, copy)
            handle_domain = str((copy.raw or {}).get("acct")).partition("@")[2].lower()
            enqueue(Server(copy.server, handle_domain=handle_domain))  # verified at the source straight away

    for server in servers:
        enqueue(server)
    tasks |= {asyncio.create_task(ask_hub(hub)) for hub in hubs}
    on_progress(0, len(checks), None)
    deadline = None
    try:
        while pending := {task for task in tasks if not task.done()}:
            now_ = loop.time()
            if deadline is None and not patient and len(pending) <= len(tasks) * 0.2:
                deadline = now_ + max(3.0, 2.5 * (now_ - start))
            if deadline is not None and now_ >= deadline:
                break
            wait = None if deadline is None else deadline - now_
            await asyncio.wait(pending, timeout=wait, return_when=asyncio.FIRST_COMPLETED)
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)

    results = [
        _not_checked(username, domain, "no answer in time") if task.cancelled() else task.result()
        for domain, task in checks.items()
    ]
    for account in results:
        copy = copies.get(account.server)
        scan.accounts.append(_fill_from_copy(account, copy) if copy else account)
    # A move only counts once the new account confirms it, so ask the new accounts
    destinations = {account.moved_to.lower() for account in scan.found if account.moved_to}
    targets = [account for account in scan.found if account.id and account.url.lower() in destinations]
    for account, answer in zip(targets, await asyncio.gather(*(get_aliases(client, a) for a in targets)), strict=True):
        account.aliases, account.aliases_note = answer
    for account in scan.accounts:
        # mastodon.social.example.link is not mastodon.social
        account.lookalike_of = next((name for name in checks if account.server.startswith(f"{name}.")), "")
    scan.accounts.sort(key=lambda a: (-(a.followers or 0), a.server))
    scan.checked = len(results)
    scan.seconds = loop.time() - start
    scan.requests = client.requests - before
    return scan


# --------------------------------------------------------------------------- one profile


@dataclass(slots=True)
class Profile:
    account: Account
    posts: list[dict[str, Any]] = field(default_factory=list)
    posts_note: str = ""
    featured_tags: list[str] = field(default_factory=list)
    started_at: str = field(default_factory=now)


async def get_posts(client: Client, account: Account, wanted: int) -> tuple[list[dict[str, Any]], str]:
    url = f"https://{account.server}/api/v1/accounts/{quote(account.id)}/statuses"
    posts: list[dict[str, Any]] = []
    while len(posts) < wanted:
        params = {"limit": str(min(40, wanted - len(posts)))}
        if posts:
            params["max_id"] = str(posts[-1]["id"])
        reply = await client.get(url, params)
        page = reply.json() if reply.status == 200 else None
        if not isinstance(page, list):
            return posts, f"posts not readable: {reply.problem}"
        page = [post for post in page if isinstance(post, dict) and post.get("id") and post.get("created_at")]
        if not page or (posts and page[0]["id"] == posts[-1]["id"]):
            break
        posts += page
    return posts, ""


async def get_aliases(client: Client, account: Account) -> tuple[list[str], str]:
    """alsoKnownAs: other accounts the owner declared as their own, before or after a move."""
    raw = account.raw or {}
    url = web_url(raw.get("uri")) or f"https://{account.server}/users/{quote(account.username)}"
    if host_of(url) != account.server:
        return [], ""
    reply = await client.get(url, accept=ACTIVITY_JSON)
    data = reply.json() if reply.status == 200 else None
    if not isinstance(data, dict):
        return [], f"not readable: {reply.problem}" if reply.status != 200 else "not published"
    names = data.get("alsoKnownAs")
    return [url for name in ([names] if isinstance(names, str) else as_list(names)) if (url := web_url(name))], ""


async def get_profile(client: Client, username: str, domain: str, *, posts: int = 40) -> Profile:
    """Everything public about one account."""
    account = await check_account(client, Server(domain), username)
    home = host_of(account.url)
    if account.status is Status.FOUND and not account.id and home and home != domain:
        # @user@example.org may live on social.example.org: WebFinger tells us
        account = await check_account(client, Server(home), username)
    profile = Profile(account)
    if account.status is not Status.FOUND or not account.id:
        for copy in (await search_hub(client, HUBS[0], username))[0]:
            if copy.server == account.server:
                profile.account = _fill_from_copy(account, copy)
        return profile

    async def tags() -> list[str]:
        reply = await client.get(f"https://{account.server}/api/v1/accounts/{quote(account.id)}/featured_tags")
        data = reply.json() if reply.status == 200 else None
        return [str(tag["name"]) for tag in as_list(data) if isinstance(tag, dict) and tag.get("name")]

    (
        (profile.posts, profile.posts_note),
        (account.aliases, account.aliases_note),
        profile.featured_tags,
    ) = await asyncio.gather(get_posts(client, account, posts), get_aliases(client, account), tags())
    return profile


# --------------------------------------------------------------------------- one server


@dataclass(slots=True)
class ServerInfo:
    domain: str
    reachable: bool = False
    reason: str = ""
    title: str = ""
    software: str = ""
    version: str = ""
    description: str = ""
    email: str = ""
    admin: Account | None = None
    languages: list[str] = field(default_factory=list)
    registrations: str = ""
    minimum_age: int | None = None
    users: int | None = None
    active_month: int | None = None
    posts: int | None = None
    known_servers: int | None = None
    thumbnail: str = ""
    rules: list[str] = field(default_factory=list)
    blocks: list[dict[str, Any]] | None = None  # None: the server does not publish them
    checked_at: str = field(default_factory=now)
    raw: dict[str, Any] = field(default_factory=dict)


async def get_server(client: Client, domain: str) -> ServerInfo:
    """Who runs this server, on what, how big it is, and which servers it blocks."""

    async def fetch(path: str) -> Any:
        reply = await client.get(f"https://{domain}{path}")
        replies.append(reply)
        return reply.json() if reply.status == 200 else None

    async def fetch_nodeinfo() -> Any:
        index = await fetch("/.well-known/nodeinfo")
        links = index.get("links") if isinstance(index, dict) else None
        urls = [web_url(link.get("href")) for link in as_list(links) if isinstance(link, dict)]
        if not (urls := [url for url in urls if host_of(url)]):
            return None
        reply = await client.get(urls[-1])
        return reply.json() if reply.status == 200 else None

    replies: list[Reply] = []
    v2, v1, node, blocks = await asyncio.gather(
        fetch("/api/v2/instance"),
        fetch("/api/v1/instance"),
        fetch_nodeinfo(),
        fetch("/api/v1/instance/domain_blocks"),
    )
    info = ServerInfo(domain)
    v2, v1, node = (part if isinstance(part, dict) else {} for part in (v2, v1, node))
    if not (v2 or v1 or node):
        reached = [reply for reply in replies if reply.reached]
        info.reason = (reached or replies)[0].problem
        if reached and reached[0].status in (200, 404):
            info.reason = "online, but it does not answer like a fediverse server"
        return info

    def pick(data: Any, *path: str) -> Any:
        for key in path:
            data = data.get(key) if isinstance(data, dict) else None
        return data

    def number(*values: Any) -> int | None:
        return next((v for v in values if isinstance(v, int) and not isinstance(v, bool)), None)

    info.reachable = True
    info.raw = {"instance_v2": v2, "instance_v1": v1, "nodeinfo": node}
    info.title = str(v2.get("title") or v1.get("title") or pick(node, "metadata", "nodeName") or domain)
    info.software = str(pick(node, "software", "name") or ("mastodon" if v2 or v1 else ""))
    info.version = str(pick(node, "software", "version") or v2.get("version") or v1.get("version") or "")
    info.description = read_html(
        v2.get("description")
        or v1.get("short_description")
        or v1.get("description")
        or pick(node, "metadata", "nodeDescription")
    )[0]
    info.email = str(pick(v2, "contact", "email") or v1.get("email") or "")
    admin = pick(v2, "contact", "account") or v1.get("contact_account")
    if isinstance(admin, dict) and admin.get("username"):
        info.admin = account_from_api(admin, domain, "server API", f"https://{domain}/api/v2/instance")
    info.languages = [str(code) for code in as_list(v2.get("languages") or v1.get("languages"))]

    signup = v2.get("registrations")
    is_open = signup.get("enabled") if isinstance(signup, dict) else v1.get("registrations")
    approval = signup.get("approval_required") if isinstance(signup, dict) else v1.get("approval_required")
    if is_open is None:
        is_open = node.get("openRegistrations")
    if is_open is not None:
        info.registrations = ("open, an admin approves each request" if approval else "open") if is_open else "closed"
    info.minimum_age = number(pick(signup, "min_age"))
    info.users = number(pick(node, "usage", "users", "total"), pick(v1, "stats", "user_count"))
    info.active_month = number(pick(node, "usage", "users", "activeMonth"), pick(v2, "usage", "users", "active_month"))
    info.posts = number(pick(node, "usage", "localPosts"), pick(v1, "stats", "status_count"))
    info.known_servers = number(pick(v1, "stats", "domain_count"))
    thumbnail = pick(v2, "thumbnail", "url") or v1.get("thumbnail")
    info.thumbnail = web_url(thumbnail)
    info.rules = [
        str(rule["text"])
        for rule in as_list(v2.get("rules") or v1.get("rules"))
        if isinstance(rule, dict) and rule.get("text")
    ]
    if isinstance(blocks, list):
        info.blocks = [block for block in blocks if isinstance(block, dict) and block.get("domain")]
    return info


# --------------------------------------------------------------------------- list health


@dataclass(slots=True)
class Health:
    domain: str
    state: str  # "ok", "review", "refused" or "down"
    detail: str


async def check_health(
    client: Client,
    servers: Iterable[Server],
    on_progress: Callable[[int, int, Account | None], None] = lambda done, total, account: None,
) -> list[Health]:
    """Test every server with accounts that are known to exist there."""
    servers = list(servers)
    done = 0

    async def check(server: Server) -> Health:
        nonlocal done
        names = [name for name in server.known if USERNAME.fullmatch(name)] or ["admin"]
        answers = []
        for name in names[:2]:
            account = await check_account(client, server, name)
            answers.append(account)
            if account.status in (Status.FOUND, Status.UNKNOWN):
                break
        done += 1
        on_progress(done, len(servers), None)
        last = answers[-1]
        if last.status is Status.FOUND:
            return Health(server.domain, "ok", f"found {last.username} by {last.source}")
        if last.status is Status.UNKNOWN:
            state = "refused" if last.http_status in (401, 403, 429) else "review" if last.http_status else "down"
            return Health(server.domain, state, last.reason)
        return Health(server.domain, "review", f"works, but no longer has {' or '.join(names[:2])}")

    return await asyncio.gather(*(check(server) for server in servers))
