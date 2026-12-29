"""Reading between the lines: do accounts belong together, and when does someone post?"""

from __future__ import annotations

import re
from collections import Counter, defaultdict
from dataclasses import dataclass, field
from datetime import datetime, timezone
from itertools import combinations
from typing import Any
from urllib.parse import urlsplit

from .models import Account, host_of

HANDLE = re.compile(r"(?<![\w.-])@?([\w.-]+)@((?:[\w-]+\.)+[a-z][\w-]+)", re.I)


# --------------------------------------------------------------------------- same person?


@dataclass(slots=True)
class Evidence:
    text: str
    kind: str  # "proof": both sides had to act. "hint": can be copied. "claim": only one side says so.
    accounts: list[str]


@dataclass(slots=True)
class Group:
    accounts: list[str]
    evidence: list[Evidence]


@dataclass(slots=True)
class Comparison:
    groups: list[Group] = field(default_factory=list)
    claims: list[Evidence] = field(default_factory=list)  # one-sided, between accounts that nothing else links


def fedi_key(url: str) -> str:
    """'https://host/@User' and 'https://host/users/user' both become 'user@host'."""
    match = re.fullmatch(r"/(?:@|users/)?([\w.-]+)/?", urlsplit(url).path) if host_of(url) else None
    return f"{match[1].lower()}@{host_of(url)}" if match else ""


def tidy_url(url: str) -> str:
    try:
        parts = urlsplit(url)
    except ValueError:  # such as https://[
        return url
    host = (parts.hostname or "").removeprefix("www.")
    return f"{host}{parts.path.rstrip('/')}" + (f"?{parts.query}" if parts.query else "")


def _words(text: str) -> frozenset[str]:
    return frozenset(re.findall(r"\w{2,}", text.lower()))


def _similar(a: frozenset[str], b: frozenset[str]) -> bool:
    return len(a) >= 5 and len(b) >= 5 and len(a & b) / len(a | b) >= 0.7


def compare(accounts: list[Account]) -> Comparison:
    """Group accounts that look like one owner, and say why.

    The same username proves nothing. Proof needs both sides: a move that the new
    account confirms, a link verified on both profiles, or profiles that point at
    each other. An impersonator can copy the rest, so it is only a hint. A profile
    that points at another without an answer is a claim, and never enough to group
    them: parodies and impersonators point at the real account all the time.
    """
    people = {account.handle.lower(): account for account in accounts}
    if len(people) < 2:
        return Comparison()
    points: Counter[tuple[str, str]] = Counter()
    evidence: list[Evidence] = []

    def add(text: str, kind: str, weight: int, *keys: str) -> None:
        evidence.append(Evidence(text, kind, sorted(keys)))
        for pair in combinations(sorted(keys), 2):
            points[pair] += weight

    # 1. Profiles that point at each other
    by_uri = {str((account.raw or {}).get("uri")): key for key, account in people.items()}

    def resolve(url: str) -> str:
        return by_uri.get(url) or fedi_key(url)

    points_to: dict[str, set[str]] = {}
    for key, account in people.items():
        written = " ".join([account.bio, *(row.text for row in account.links if not row.url)])
        targets = {resolve(url) for url in (*account.bio_links, *account.mentions, *account.aliases)}
        targets |= {resolve(row.url) for row in account.links}
        targets |= {f"{user}@{host}".lower() for user, host in HANDLE.findall(written)}
        points_to[key] = {target for target in targets if target in people and target != key}
    settled = set()
    for key, account in people.items():
        moved = resolve(account.moved_to)
        if moved in people and moved != key:
            # Mastodon lets anyone set a redirect: only the new account can confirm it
            if key in points_to[moved]:
                add(f"{key} moved to {moved}, which confirms it", "proof", 5, key, moved)
            elif people[moved].aliases_note:
                add(f"{key} says it moved to {moved}, whose server does not let Masto check", "claim", 1, key, moved)
            else:
                add(f"{key} says it moved to {moved}, which does not confirm it", "claim", 1, key, moved)
            settled.add(frozenset((key, moved)))
        for row in account.verified_links:
            target = resolve(row.url)
            if target in points_to[key] and frozenset((key, target)) not in settled:
                add(f"{key} has a verified link to {target}", "proof", 5, key, target)
                settled.add(frozenset((key, target)))
    for a, b in combinations(sorted(people), 2):
        if frozenset((a, b)) in settled:
            continue
        if b in points_to[a] and a in points_to[b]:
            add(f"{a} and {b} point at each other", "proof", 5, a, b)
        elif b in points_to[a] or a in points_to[b]:
            source, target = (a, b) if b in points_to[a] else (b, a)
            add(f"{source} points at {target}, which does not point back", "claim", 1, a, b)

    # 2. The same thing on several profiles
    verified, linked, named, written_ids, described = (defaultdict(set) for _ in range(5))
    for key, account in people.items():
        for row in account.verified_links:
            verified[tidy_url(row.url)].add(key)
        for url in (*(row.url for row in account.links if row.url), *account.bio_links):
            if resolve(url) not in people:
                linked[tidy_url(url)].add(key)
        name = account.display_name.casefold().strip()
        if name and name != account.username.lower():
            named[name].add(key)
        for values in account.identifiers.values():
            for value in values:
                written_ids[value.lower()].add(key)
        if account.avatar_description:
            described[account.avatar_description].add(key)
    for url, keys in verified.items():
        if len(keys) > 1:
            add(f"same verified link: {url}", "proof", 5, *keys)
    for url, keys in linked.items():
        if len(keys) > 1 and keys != verified.get(url):
            add(f"same link: {url}", "hint", 3, *keys)
    for value, keys in written_ids.items():
        if len(keys) > 1:
            add(f"same identifier: {value}", "hint", 3, *keys)
    for keys in named.values():
        if len(keys) > 1:
            shown = people[min(keys)].display_name
            add(f"same display name: {shown}", "hint", 1, *keys)
    for keys in described.values():
        if len(keys) > 1:
            add("same avatar description", "hint", 2, *keys)
    words = {key: _words(account.bio) for key, account in people.items()}
    for a, b in combinations(sorted(people), 2):
        if _similar(words[a], words[b]):
            add("nearly the same bio", "hint", 2, a, b)

    # 3. Join accounts whose shared evidence is worth at least one real hint
    parent = {key: key for key in people}

    def root(key: str) -> str:
        while parent[key] != key:
            parent[key] = key = parent[parent[key]]
        return key

    for (a, b), score in points.items():
        if score >= 3:
            parent[root(a)] = root(b)
    members = defaultdict(list)
    for key in people:
        members[root(key)].append(key)
    groups = []
    for keys in members.values():
        if len(keys) > 1:
            inside = [item for item in evidence if set(item.accounts) <= set(keys)]
            inside.sort(key=lambda item: ("proof", "hint", "claim").index(item.kind))
            groups.append(Group(sorted(keys), inside))
    groups.sort(key=lambda group: -len(group.accounts))
    grouped = [set(group.accounts) for group in groups]
    claims = [
        item
        for item in evidence
        if item.kind == "claim" and not any(set(item.accounts) <= members for members in grouped)
    ]
    return Comparison(groups, claims)


# --------------------------------------------------------------------------- posting habits


@dataclass(slots=True)
class Activity:
    total: int
    first: str
    last: str
    per_day: float
    hours: list[int]  # 24 values, UTC
    weekdays: list[int]  # Monday first
    originals: int = 0
    replies: int = 0
    boosts: int = 0
    quiet: str = ""
    languages: list[tuple[str, int]] = field(default_factory=list)
    apps: list[tuple[str, int]] = field(default_factory=list)
    hashtags: list[tuple[str, int]] = field(default_factory=list)
    talks_to: list[tuple[str, int]] = field(default_factory=list)
    boosted: list[tuple[str, int]] = field(default_factory=list)


def _dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def _names(items: Any, key: str) -> list[str]:
    """The text found under this key in a list of objects, whatever else a server put there."""
    names = [_dict(item).get(key) for item in items] if isinstance(items, list) else []
    return [name for name in names if isinstance(name, str) and name]


def _full_handle(acct: str, server: str) -> str:
    return acct if "@" in acct else f"{acct}@{server}"


def quiet_hours(hours: list[int]) -> str:
    """The longest stretch of the day with almost no posts, in UTC.

    Empty when there are too few posts, or no clear daily rhythm.
    """
    if sum(hours) < 30:
        return ""
    limit = max(hours) * 0.1
    best_start = best = 0
    for start in range(24):
        length = 0
        while length < 24 and hours[(start + length) % 24] <= limit:
            length += 1
        if length > best:
            best_start, best = start, length
    if not 4 <= best <= 14:
        return ""
    return f"{best_start:02d}:00-{(best_start + best) % 24:02d}:00 UTC"


def read_activity(posts: list[dict[str, Any]], account: Account) -> Activity | None:
    moments = []
    languages, apps, hashtags, talks_to, boosted = (Counter() for _ in range(5))
    replies = boosts = 0
    for post in posts:
        try:
            moment = datetime.fromisoformat(str(post["created_at"]).replace("Z", "+00:00"))
        except ValueError:
            continue
        moments.append(moment.astimezone(timezone.utc))
        if isinstance(post.get("reblog"), dict):
            boosts += 1
            boosted.update(
                _full_handle(acct, account.server) for acct in _names([post["reblog"].get("account")], "acct")
            )
            continue
        if post.get("in_reply_to_id"):
            replies += 1
        languages.update(_names([post], "language"))
        apps.update(_names([post.get("application")], "name"))
        hashtags.update(name.lower() for name in _names(post.get("tags"), "name"))
        for acct in _names(post.get("mentions"), "acct"):
            handle = _full_handle(acct, account.server)
            if handle.lower() != account.handle.lower():
                talks_to[handle] += 1
    if not moments:
        return None
    first, last = min(moments), max(moments)
    hours, weekdays = [0] * 24, [0] * 7
    for moment in moments:
        hours[moment.hour] += 1
        weekdays[moment.weekday()] += 1
    return Activity(
        total=len(moments),
        first=f"{first:%Y-%m-%d}",
        last=f"{last:%Y-%m-%d}",
        per_day=round(len(moments) / max((last - first).total_seconds() / 86400, 1), 1),
        hours=hours,
        weekdays=weekdays,
        originals=len(moments) - replies - boosts,
        replies=replies,
        boosts=boosts,
        quiet=quiet_hours(hours),
        languages=languages.most_common(5),
        apps=apps.most_common(5),
        hashtags=hashtags.most_common(12),
        talks_to=talks_to.most_common(8),
        boosted=boosted.most_common(8),
    )
