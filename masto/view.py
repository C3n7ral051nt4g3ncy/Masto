"""What to show, independent of where: the terminal, a pipe and the HTML report all use this."""

from __future__ import annotations

from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime, timezone

from .insight import Activity, Comparison
from .lookup import Health, Profile, Scan, ServerInfo
from .models import Account, Status


@dataclass(slots=True)
class Cell:
    text: str
    url: str = ""
    tone: str = ""  # "", "strong", "good", "warn", "bad" or "dim"


@dataclass(slots=True)
class Facts:
    """Label and value rows. A label can be repeated by leaving it empty."""

    title: str
    rows: list[tuple[str, Cell]]


@dataclass(slots=True)
class Grid:
    title: str
    columns: list[str]
    rows: list[list[Cell]]
    numeric: tuple[int, ...] = ()
    optional: tuple[int, ...] = ()  # dropped in this order when the window is too narrow


@dataclass(slots=True)
class Bars:
    title: str
    values: list[tuple[str, int]]


@dataclass(slots=True)
class Note:
    text: str
    tone: str = "dim"


@dataclass(slots=True)
class View:
    title: str
    subtitle: str
    blocks: list[Facts | Grid | Bars | Note] = field(default_factory=list)


# Shown next to the matching row with --explain
MEANING = {
    "Account ID": "Unique on its server. The display name, bio and avatar can all change, this does not.",
    "Signed up": "Mastodon only publishes the day. The exact second is decoded from the account ID.",
    "Created": "Rounded to the day by Mastodon. On old accounts the ID holds no exact time.",
    "Last post": "Day of the latest post. A recent date means the account is worth monitoring.",
    "Followers": "Weighs influence. Compare with Following to spot follow-for-follow or bot accounts.",
    "Following": "Who someone follows often says more than who follows them. The list is on the profile page unless hidden.",
    "Directory": "Whether the owner agreed to be suggested to others and listed in the profile directory.",
    "Locked": "The owner approves each follower. Most posts may be visible to followers only.",
    "Moved to": "A claim by this account only. It is confirmed when the new account lists this one as an alias.",
    "Also known as": "Aliases the owner declared, usually to prepare a move. They often reveal older accounts.",
    "Verified link": "The linked page links back to this profile, so the same person very likely controls both.",
    "Link": "Typed by the owner and not confirmed by the other side. Anyone can write any link.",
    "Email": "Search it in breach data and account-lookup tools.",
    "Matrix ID": "A chat identity, often with the same name on a server the owner chose.",
    "PGP fingerprint": "Look it up on key servers: keys often carry a real name and email addresses.",
    "Avatar": "Reverse-search it: people reuse the same picture on other sites.",
    "Avatar text": "Alt text written by the owner. It often describes who or what is in the picture.",
    "RSS feed": "Follow new posts with a feed reader, without an account and without following the target.",
    "Archive": "Older versions of the profile: previous bio, links and avatar.",
    "Featured tags": "Topics the owner chose to highlight.",
    "Apps": "Posting software. Mobile apps give away the kind of phone.",
    "Quiet hours": "The longest stretch with almost no posts. Often the night where the owner lives, sometimes the working day.",
    "Languages": "Declared language of each post, taken from the app settings.",
    "Talks to": "Accounts mentioned most: a first look at the close circle.",
    "Boosts": "Accounts shared most: interests and communities.",
    "Hashtags": "Topics, events and places the owner writes about.",
    "Contact": "Public contact of the server. Legal requests usually start here.",
    "Admin": "The account that runs the server. Worth a full profile of its own.",
    "Software": "Tells which API and which kind of records the server can hold.",
    "Users": "Small servers are often run by one person who knows the members.",
    "Sign-ups": "With approval on, the admin reviews each request, often with a written reason.",
    "Blocks": "Servers this one refuses to talk to. The reasons describe the neighbourhood.",
}


def number(value: int | None) -> str:
    return "?" if value is None else f"{value:,}"


def ago(day: str) -> str:
    """'2026-12-20' becomes '9 days ago'."""
    try:
        days = (datetime.now(timezone.utc).date() - datetime.fromisoformat(day).date()).days
    except ValueError:
        return ""
    if days <= 0:
        return "today"
    if days == 1:
        return "yesterday"
    if days < 60:
        return f"{days} days ago"
    return f"{days // 30} months ago" if days < 730 else f"{days // 365} years ago"


def shorten(text: str, limit: int) -> str:
    text = " ".join(text.split())
    return text if len(text) <= limit else text[: limit - 1].rstrip() + "…"


def account_notes(account: Account) -> Cell:
    notes = []
    if account.lookalike_of:
        notes.append(f"imitates {account.lookalike_of}")
    if account.moved_to:
        notes.append("moved")
    if account.verified_links:
        notes.append(f"{len(account.verified_links)} verified link{'s' * (len(account.verified_links) != 1)}")
    notes += [
        word
        for word, on in (
            ("locked", account.locked),
            ("bot", account.bot),
            ("group", account.group),
            ("memorial", account.memorial),
            ("limited", account.limited),
            ("not in directory", account.discoverable is False),
            ("no posts", account.posts == 0 and not account.last_post),
            ("posted before, 0 posts left", account.posts == 0 and account.last_post),
        )
        if on
    ]
    if account.copy_only:
        return Cell(", ".join([*notes, account.source]), tone="warn")
    if account.lookalike_of:
        return Cell(", ".join(notes), tone="warn")
    if account.source in ("WebFinger", "web page"):
        return Cell("exists, no details", tone="dim")
    return Cell(", ".join(notes), tone="good" if account.verified_links else "")


def scan_view(scan: Scan, links: Comparison, *, full: bool = False) -> View:
    found, gone, unknown = scan.found, scan.having(Status.GONE), scan.not_checked
    answered = scan.checked - len(unknown)
    view = View(
        scan.username,
        f"{len(found)} account{'s' * (len(found) != 1)} found, "
        f"{answered} of {scan.checked} servers answered, {scan.seconds:.1f} s",
    )
    add = view.blocks.append
    for warning in scan.warnings:
        add(Note(warning, "warn"))
    if scan.checked and answered < scan.checked * 0.3:
        add(
            Note(
                "Most servers did not answer, so this result is not reliable. "
                "Check your connection, VPN or proxy, then try again.",
                "bad",
            )
        )

    if found:
        rows = []
        for index, account in enumerate(found, 1):
            rows.append(
                [
                    Cell(str(index), tone="dim"),
                    Cell(account.url, account.url, "strong"),
                    Cell(account.display_name),
                    Cell(account.created_at),
                    Cell(account.last_post),
                    Cell(number(account.posts) if account.posts is not None else ""),
                    Cell(number(account.followers) if account.followers is not None else ""),
                    account_notes(account),
                ]
            )
        columns = ["#", "Profile", "Name", "Created", "Last post", "Posts", "Followers", "Notes"]
        add(Grid("Accounts", columns, rows, numeric=(0, 5, 6), optional=(5, 3, 6, 4)))
        about = []
        for account in found:
            label = account.server
            if account.bio:
                about.append((label, Cell(account.bio if full else shorten(account.bio, 160))))
                label = ""
            for link in account.links:
                if link.url:
                    shown = f"{link.name}: {link.url}" + (" (verified)" if link.verified_at else "")
                    about.append((label, Cell(shown, link.url, "good" if link.verified_at else "")))
                else:
                    about.append((label, Cell(f"{link.name}: {shorten(link.text, 160)}")))
                label = ""
            for kind, values in account.identifiers.items():
                about.append((label, Cell(f"{kind}: {', '.join(values)}", tone="strong")))
                label = ""
        if about:
            add(Facts("Bios and links", about))
    else:
        text = f"No account named {scan.username} on the {answered} servers that answered."
        add(Note(text, "warn"))

    if gone:
        rows = []
        for account in gone:
            details = [
                f'was "{account.display_name}"' if account.display_name else "",
                f"created {account.created_at}" if account.created_at else "",
                account.reason,
            ]
            text = f"{account.url}  {', '.join(part for part in details if part)}"
            rows.append((account.server, Cell(text, account.url, "warn")))
        add(Facts("Existed before", rows))
    if links.groups:
        rows = []
        for group in links.groups:
            rows.append(("Accounts", Cell(", ".join(group.accounts), tone="strong")))
            for item in group.evidence:
                text = item.text
                if len(group.accounts) > 2 and item.text.startswith(("same ", "nearly ")):
                    text += f"  ({', '.join(key.split('@')[1] for key in item.accounts)})"
                rows.append((item.kind.capitalize(), Cell(text, tone="good" if item.kind == "proof" else "")))
        add(Facts("Same owner?", rows))
    if links.claims:
        add(Facts("Claims that the other account does not confirm", [("Claim", Cell(c.text)) for c in links.claims]))
    if unknown:
        reasons: dict[str, list[str]] = {}
        for account in unknown:
            reasons.setdefault(account.reason, []).append(account.server)
        rows = [(reason, Cell(", ".join(sorted(hosts)), tone="dim")) for reason, hosts in sorted(reasons.items())]
        add(Facts(f"Could not check {len(unknown)} servers (the account may exist there)", rows))
    return view


def _account_rows(account: Account) -> list[tuple[str, Cell]]:
    rows: list[tuple[str, Cell]] = [("Profile", Cell(account.url, account.url, "strong"))]

    def add(label: str, text: str, url: str = "", tone: str = "") -> None:
        if text:
            rows.append((label, Cell(text, url, tone)))

    add("Name", account.display_name, tone="strong")
    if account.status is not Status.FOUND:
        add("Status", account.reason or account.status.value, tone="warn")
    if account.moved_to:
        add("Moved to", account.moved_to, account.moved_to, "good")
    add("Account ID", account.id)
    if account.registered_at:
        add("Signed up", account.registered_at.replace("T", " ").replace("Z", " UTC"), tone="strong")
    else:
        add("Created", account.created_at)
    if account.last_post:
        add("Last post", f"{account.last_post} ({ago(account.last_post)})")
    if account.posts is not None:
        add("Posts", number(account.posts))
    if account.followers is not None:
        add("Followers", number(account.followers))
    if account.following is not None:
        add("Following", number(account.following))
    if account.locked:
        add("Locked", "yes, followers need approval")
    if account.discoverable is not None:
        add("Directory", "listed" if account.discoverable else "opted out")
    kinds = [
        word
        for word, on in (
            ("bot", account.bot),
            ("group", account.group),
            ("memorial", account.memorial),
            ("limited by the server", account.limited),
        )
        if on
    ]
    add("Type", ", ".join(kinds))
    add("Bio", account.bio)
    for link in account.links:
        if link.url:
            verified = f"  verified {link.verified_at[:10]}" if link.verified_at else ""
            add(
                "Verified link" if verified else "Link",
                f"{link.name}: {link.url}{verified}",
                link.url,
                "good" if verified else "",
            )
        else:
            add("Field", f"{link.name}: {link.text}")
    for url in account.bio_links:
        add("Link", f"in bio: {url}", url)
    for url in account.mentions:
        add("Mentions", url, url)
    for kind, label in (("email", "Email"), ("matrix", "Matrix ID"), ("pgp", "PGP fingerprint")):
        add(label, ", ".join(account.identifiers.get(kind, [])), tone="strong")
    for url in account.aliases:
        add("Also known as", url, url, "good")
    if account.aliases_note:
        add("Also known as", account.aliases_note, tone="dim")
    if account.avatar.endswith("/missing.png"):
        add("Avatar", "none, still the default picture", tone="dim")
    else:
        add("Avatar", account.avatar, account.avatar)
    add("Avatar text", account.avatar_description)
    if not account.header.endswith("/missing.png"):
        add("Header", account.header, account.header)
    return rows


def _top(items: list[tuple[str, int]], prefix: str = "") -> str:
    return ", ".join(f"{prefix}{name} ({count})" for name, count in items)


def profile_view(profile: Profile, activity: Activity | None) -> View:
    account = profile.account
    view = View(account.handle, f"source: {account.source or 'no answer'}")
    if account.status in (Status.ABSENT, Status.UNKNOWN):
        text = (
            f"{account.server} says there is no account named {account.username}."
            if account.status is Status.ABSENT
            else f"Could not check {account.server}: {account.reason}. The account may still exist."
        )
        view.blocks.append(Note(text, "warn"))
        return view
    rows = _account_rows(account)
    if profile.featured_tags:
        rows.append(("Featured tags", Cell(" ".join(f"#{tag}" for tag in profile.featured_tags))))
    if account.source == "profile API":
        feed = f"https://{account.server}/@{account.username}.rss"
        rows.append(("RSS feed", Cell(feed, feed)))
    archive = f"https://web.archive.org/web/*/{account.url}"
    rows.append(("Archive", Cell(archive, archive)))
    view.blocks.append(Facts("Profile", rows))
    if profile.posts_note:
        view.blocks.append(Note(profile.posts_note, "warn"))
    if activity:
        facts = [
            (
                "Sample",
                Cell(
                    f"{activity.total} posts from {activity.first} to {activity.last}, about {activity.per_day:g} a day"
                ),
            ),
            ("Mix", Cell(f"{activity.originals} own posts, {activity.replies} replies, {activity.boosts} boosts")),
            ("Quiet hours", Cell(activity.quiet)),
            ("Languages", Cell(_top(activity.languages))),
            ("Apps", Cell(_top(activity.apps))),
            ("Hashtags", Cell(_top(activity.hashtags, "#"))),
            ("Talks to", Cell(_top(activity.talks_to))),
            ("Boosts", Cell(_top(activity.boosted))),
        ]
        view.blocks.append(Facts("Recent activity", [row for row in facts if row[1].text]))
        view.blocks.append(Bars("Posts by hour (UTC)", [(f"{h:02d}", n) for h, n in enumerate(activity.hours)]))
        days = ("Mon", "Tue", "Wed", "Thu", "Fri", "Sat", "Sun")
        view.blocks.append(Bars("Posts by weekday (UTC)", list(zip(days, activity.weekdays, strict=True))))
    elif not profile.posts_note and account.id and account.status is Status.FOUND:
        view.blocks.append(Note("No public posts."))
    return view


def server_view(info: ServerInfo) -> View:
    view = View(info.domain, f"{info.software} {info.version}".strip())
    if not info.reachable:
        view.blocks.append(Note(f"Could not read {info.domain}: {info.reason}.", "warn"))
        return view
    rows = [
        ("Title", Cell(info.title, tone="strong")),
        ("Software", Cell(f"{info.software} {info.version}".strip())),
        ("About", Cell(info.description)),
        ("Contact", Cell(info.email, tone="strong")),
        ("Sign-ups", Cell(info.registrations)),
        ("Minimum age", Cell(str(info.minimum_age or ""))),
        (
            "Users",
            Cell(
                f"{number(info.users)} in total, {number(info.active_month)} active in the last month"
                if info.users is not None or info.active_month is not None
                else ""
            ),
        ),
        ("Posts", Cell(number(info.posts) if info.posts is not None else "")),
        ("Known servers", Cell(number(info.known_servers) if info.known_servers is not None else "")),
        ("Languages", Cell(", ".join(info.languages))),
        ("Thumbnail", Cell(info.thumbnail, info.thumbnail)),
    ]
    if info.blocks is None:
        rows.append(("Blocks", Cell("list not published", tone="dim")))
    else:
        kinds = Counter(str(block.get("severity") or "blocked") for block in info.blocks)
        rows.append(("Blocks", Cell(_top(kinds.most_common()) or "none")))
    view.blocks.append(Facts("Server", [row for row in rows if row[1].text]))
    if info.admin:
        rows = _account_rows(info.admin)
        view.blocks.append(Facts("Admin", [("Admin", Cell(info.admin.handle, tone="strong")), *rows]))
    if info.rules:
        view.blocks.append(Facts("Rules", [(str(i), Cell(rule)) for i, rule in enumerate(info.rules, 1)]))
    return view


def health_view(results: list[Health]) -> View:
    count = Counter(result.state for result in results)
    view = View(
        "Server list check",
        f"{count['ok']} working, {count['review']} to review, {count['refused']} refusing Masto, "
        f"{count['down']} not answering",
    )
    order = {"down": 0, "review": 1, "refused": 2}
    tones = {"down": "bad", "review": "warn", "refused": "warn"}
    problems = sorted((r for r in results if r.state != "ok"), key=lambda r: (order[r.state], r.domain))
    working = sorted(result.domain for result in results if result.state == "ok")
    if working:
        view.blocks.append(Facts("Working", [("Servers", Cell(", ".join(working), tone="dim"))]))
    if problems:
        rows = [[Cell(r.state, tone=tones[r.state]), Cell(r.domain, tone="strong"), Cell(r.detail)] for r in problems]
        view.blocks.append(Grid("Problems", ["State", "Server", "Detail"], rows))
        view.blocks.append(
            Note("Before removing a server, test it again later or from another network: it may only be blocking you.")
        )
    return view
