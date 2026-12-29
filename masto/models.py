"""What Masto knows about an account, and how to read it from Mastodon's JSON."""

from __future__ import annotations

import re
from dataclasses import asdict, dataclass, field
from datetime import datetime, timezone
from enum import Enum
from html.parser import HTMLParser
from typing import Any
from urllib.parse import urlsplit

USERNAME = re.compile(r"[a-z0-9_]+(?:[.-]+[a-z0-9_]+)*", re.I)
DOMAIN = re.compile(r"(?=.{4,253}$)(?:[\w](?:[\w-]{0,61}[\w])?\.)+[^\W\d_][\w-]{0,61}[^\W_]", re.I)


# Longer than any real profile. Everything below is written by strangers, and a
# hostile server could send megabytes of text to keep us busy.
MAX_HTML, MAX_TEXT, MAX_ROWS = 50_000, 2_000, 50


class Status(str, Enum):
    FOUND = "found"
    GONE = "gone"  # the server says there was an account, now deleted or suspended
    ABSENT = "absent"  # the server says there is no such account
    UNKNOWN = "unknown"  # no usable answer: this is NOT the same as absent


@dataclass(slots=True)
class Link:
    """One row of the table on a profile. url is empty when the row is plain text."""

    name: str
    text: str
    url: str = ""
    verified_at: str = ""  # set when the linked page links back with rel="me"


@dataclass(slots=True)
class Account:
    username: str
    server: str
    url: str
    status: Status
    source: str = ""  # "profile API", "WebFinger", "web page" or "copy on <server>"
    reason: str = ""  # why the status is unknown or gone
    display_name: str = ""
    id: str = ""
    created_at: str = ""
    registered_at: str = ""  # to the second, decoded from the account ID
    last_post: str = ""
    followers: int | None = None
    following: int | None = None
    posts: int | None = None
    locked: bool | None = None
    bot: bool | None = None
    group: bool | None = None
    discoverable: bool | None = None
    memorial: bool = False
    limited: bool = False
    bio: str = ""
    links: list[Link] = field(default_factory=list)
    bio_links: list[str] = field(default_factory=list)
    mentions: list[str] = field(default_factory=list)
    identifiers: dict[str, list[str]] = field(default_factory=dict)
    avatar: str = ""
    avatar_description: str = ""
    header: str = ""
    moved_to: str = ""
    aliases: list[str] = field(default_factory=list)
    aliases_note: str = ""  # set when the aliases could not be read
    copy_only: bool = False  # known from another server's copy, its own server did not answer
    lookalike_of: str = ""  # a real server whose name this server's domain imitates
    http_status: int = 0  # what an unusable answer was, 0 when there was none
    checked_at: str = ""
    evidence_url: str = ""
    raw: dict[str, Any] | None = None

    @property
    def handle(self) -> str:
        return f"{self.username}@{self.server}"

    @property
    def verified_links(self) -> list[Link]:
        return [link for link in self.links if link.verified_at]

    def to_dict(self) -> dict[str, Any]:
        data = asdict(self)
        data["status"] = self.status.value
        data["handle"] = self.handle
        return data


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def host_of(url: str) -> str:
    """The host of an http(s) URL, or '' when the URL is not a normal public one."""
    try:
        parts = urlsplit(url)
        host = (parts.hostname or "").lower()
        if parts.scheme in ("http", "https") and not parts.port and DOMAIN.fullmatch(host):
            return host
    except ValueError:
        pass
    return ""


def web_url(value: Any) -> str:
    """Keep http(s) URLs only: profile content is written by strangers."""
    text = value.strip() if isinstance(value, str) and len(value) <= MAX_TEXT else ""
    return text if re.fullmatch("https?://[^\\s\x00-\x1f\ud800-\udfff]+", text, re.I) else ""


class _Text(HTMLParser):
    """Turns a bio's HTML into text and collects its links."""

    def __init__(self) -> None:
        super().__init__(convert_charrefs=True)
        self.parts: list[str] = []
        self.links: list[tuple[str, str]] = []  # (url, css classes)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "br":
            self.parts.append("\n")
        elif tag == "p" and self.parts:
            self.parts.append("\n")
        elif tag == "a":
            found = {key: value or "" for key, value in attrs}
            if url := web_url(found.get("href")):
                self.links.append((url, found.get("class", "")))

    def handle_data(self, data: str) -> None:
        self.parts.append(data)


def read_html(html: Any) -> tuple[str, list[tuple[str, str]]]:
    if not isinstance(html, str) or not html:
        return "", []
    parser = _Text()
    parser.feed(html[:MAX_HTML])
    parser.close()
    return "".join(parser.parts).strip(), parser.links


def exact_time_from_id(account_id: str, created_at: str) -> str:
    """Decode the signup second hidden in an account ID.

    Mastodon rounds created_at down to midnight, but the ID is a "snowflake":
    everything above its lowest 16 bits is a millisecond timestamp. The result
    is only trusted when it falls on the published day, which rules out old
    sequential IDs and servers that number accounts differently.
    """
    if not (account_id.isdigit() and created_at):
        return ""
    try:
        moment = datetime.fromtimestamp((int(account_id) >> 16) / 1000, timezone.utc)
    except (ValueError, OverflowError, OSError):
        return ""
    return moment.strftime("%Y-%m-%dT%H:%M:%SZ") if f"{moment:%Y-%m-%d}" == created_at[:10] else ""


IDENTIFIERS = {
    "email": re.compile(r"(?<![\w.+@-])[\w.+-]+@[\w-]+(?:\.[\w-]+)*\.[a-z]{2,}(?![\w@-])", re.I),
    "matrix": re.compile(r"(?<!\w)@[\w.=/-]+:[\w-]+(?:\.[\w-]+)+", re.I),
    "pgp": re.compile(r"\b(?:[0-9A-F]{4}[ \xa0]*){9}[0-9A-F]{4}\b", re.I),
}


def find_identifiers(*texts: str) -> dict[str, list[str]]:
    """Emails, Matrix IDs and PGP fingerprints written in a profile."""
    joined = "\n".join(texts)
    found: dict[str, list[str]] = {}
    for kind, pattern in IDENTIFIERS.items():
        if hits := list(dict.fromkeys(match.strip() for match in pattern.findall(joined))):
            found[kind] = hits
    return found


def as_list(value: Any) -> list[Any]:
    """A server's answer where a list belongs, whatever it really sent."""
    return value if isinstance(value, list) else []


def _str(value: Any) -> str:
    return value[:MAX_TEXT].strip() if isinstance(value, str) else ""


def _int(value: Any) -> int | None:
    return value if isinstance(value, int) and not isinstance(value, bool) and value >= 0 else None


def _bool(value: Any) -> bool | None:
    return value if isinstance(value, bool) else None


def account_from_api(data: dict[str, Any], server: str, source: str, evidence_url: str) -> Account:
    """Build an Account from a Mastodon API account object. Every field is optional."""
    bio, bio_urls = read_html(data.get("note"))
    rows = []
    for row in as_list(data.get("fields"))[:MAX_ROWS]:
        if not isinstance(row, dict):
            continue
        text, urls = read_html(row.get("value"))
        name = read_html(row.get("name"))[0]
        rows.append(Link(name, text, urls[0][0] if urls else "", _str(row.get("verified_at"))))
    moved = data.get("moved")
    account_id, created = str(data.get("id") or ""), _str(data.get("created_at"))
    if not re.fullmatch(r"[\w-]{1,64}", account_id, re.ASCII):  # it goes into later requests
        account_id = ""
    # Bots, Lemmy communities and the like may write names as user@domain
    username = _str(data.get("username")).split("@")[0]
    gone = data.get("suspended") is True
    return Account(
        username=username,
        server=server,
        url=web_url(data.get("url")) or f"https://{server}/@{username}",
        status=Status.GONE if gone else Status.FOUND,
        source=source,
        reason="deleted or suspended" if gone else "",
        display_name=_str(data.get("display_name")),
        id=account_id,
        created_at=created[:10],
        registered_at=exact_time_from_id(account_id, created),
        last_post=_str(data.get("last_status_at"))[:10],
        followers=_int(data.get("followers_count")),
        following=_int(data.get("following_count")),
        posts=_int(data.get("statuses_count")),
        locked=_bool(data.get("locked")),
        bot=_bool(data.get("bot")),
        group=_bool(data.get("group")),
        discoverable=_bool(data.get("discoverable")),
        memorial=data.get("memorial") is True,
        limited=data.get("limited") is True,
        bio=bio,
        links=rows,
        bio_links=[url for url, css in bio_urls if "mention" not in css and "hashtag" not in css],
        mentions=[url for url, css in bio_urls if "mention" in css and "hashtag" not in css],
        identifiers=find_identifiers(bio, *(row.text for row in rows)),
        avatar=web_url(data.get("avatar")),
        avatar_description=_str(data.get("avatar_description")),
        header=web_url(data.get("header")),
        moved_to=web_url(moved.get("url")) if isinstance(moved, dict) else "",
        checked_at=now(),
        evidence_url=evidence_url,
        raw=data,
    )
