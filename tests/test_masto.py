import asyncio
import csv
import io
import json
import random
import re
import socket
import time
from urllib.parse import urlsplit

import pytest
from rich.console import Console

from masto import cli, report
from masto.insight import Comparison, compare, quiet_hours, read_activity
from masto.lookup import check_account, check_health, get_profile, get_server, scan_username
from masto.models import Status, account_from_api, exact_time_from_id, find_identifiers, host_of, read_html
from masto.net import Client, Reply, ThreadResolver
from masto.servers import Server, bundled_file, load_servers, parse_list
from masto.terminal import clean, plain, show
from masto.view import profile_view, scan_view, server_view

from .fedi import Fediverse, account, snowflake


def run(coroutine):
    return asyncio.run(coroutine)


async def ask(fediverse, domain, username="alice", server=None):
    async with fediverse, fediverse.client(timeout=0.6) as client:
        return await check_account(client, server or Server(domain), username)


# ------------------------------------------------------------------ one server at a time


@pytest.mark.parametrize(
    ("kind", "status", "source"),
    [
        ("mastodon", Status.FOUND, "profile API"),
        ("closed", Status.FOUND, "WebFinger"),
        ("misskey", Status.FOUND, "WebFinger"),
    ],
)
def test_finds_an_account_on_every_kind_of_server(kind, status, source):
    fediverse = Fediverse()
    fediverse.add("a.test", account("a.test", "Alice"), kind=kind)
    found = run(ask(fediverse, "a.test"))
    assert (found.status, found.source) == (status, source)


@pytest.mark.parametrize("kind", ["mastodon", "closed", "misskey"])
def test_absent_when_the_server_says_so(kind):
    fediverse = Fediverse()
    fediverse.add("a.test", kind=kind)
    assert run(ask(fediverse, "a.test")).status is Status.ABSENT


@pytest.mark.parametrize(
    ("kind", "reason"),
    [
        ("dead", "does not resolve"),
        ("mute", "no answer in time"),
        ("blocked", "403"),
        ("limited", "429"),
        ("broken", "502"),
        ("parked", "not with fediverse data"),
        ("expired", "now redirects to domains-for-sale.test"),
        ("website", "not a fediverse server any more"),
        ("badcert", "TLS"),
    ],
)
def test_no_usable_answer_is_never_reported_as_absent(kind, reason):
    fediverse = Fediverse()
    fediverse.add("a.test", kind=kind)
    if kind == "expired":
        fediverse.add("domains-for-sale.test", kind="website")
    answer = run(ask(fediverse, "a.test"))
    assert answer.status is Status.UNKNOWN
    assert reason in answer.reason


def test_deleted_account_is_reported_as_gone():
    fediverse = Fediverse()
    fediverse.add("a.test", gone={"alice"})
    assert run(ask(fediverse, "a.test")).status is Status.GONE


def test_suspended_account_is_reported_as_gone():
    fediverse = Fediverse()
    fediverse.add("a.test", account("a.test", "alice", suspended=True, display_name="", note=""))
    assert run(ask(fediverse, "a.test")).status is Status.GONE


def test_falls_back_to_the_v2_page_check():
    fediverse = Fediverse()
    fediverse.add("a.test", account("a.test", "alice"), kind="webpage")
    server = Server("a.test", "https://a.test/@{account}", "@a.test) - a.test</title>")
    found = run(ask(fediverse, "a.test", server=server))
    assert (found.status, found.source) == (Status.FOUND, "web page")
    fediverse = Fediverse()
    fediverse.add("a.test", kind="webpage")
    assert run(ask(fediverse, "a.test", server=server)).status is Status.ABSENT


def test_an_answer_about_somebody_else_is_ignored():
    fediverse = Fediverse()
    fediverse.add("a.test", account("a.test", "alice"))
    fediverse.hosts["a.test"].accounts["alice"]["username"] = "admin"
    assert run(ask(fediverse, "a.test")).source == "WebFinger"


# ------------------------------------------------------------------ the scan


def scan(fediverse, domains, username="alice", hubs=(), **options):
    async def go():
        async with fediverse, fediverse.client(**options) as client:
            return await scan_username(client, username, [Server(d) for d in domains], hubs=hubs)

    return run(go())


def test_hubs_reveal_servers_missing_from_the_list():
    fediverse = Fediverse()
    fediverse.add("hub.test", known=[account("tiny.test", "Alice"), account("tiny.test", "alice_fan")])
    fediverse.add("tiny.test", account("tiny.test", "Alice", followers_count=77))
    result = scan(fediverse, ["hub.test"], hubs=["hub.test"])
    assert [(a.server, a.followers, a.source) for a in result.found] == [("tiny.test", 77, "profile API")]


def test_a_copy_survives_when_the_home_server_is_dead():
    fediverse = Fediverse()
    fediverse.add("hub.test", known=[account("closed-down.test", "alice", note="<p>old bio</p>")])
    fediverse.add("closed-down.test", kind="dead")
    result = scan(fediverse, ["hub.test"], hubs=["hub.test"])
    found = result.found
    assert found[0].bio == "old bio"
    assert found[0].copy_only and found[0].source == "copy on hub.test"
    assert "1 of 2 servers answered" in scan_view(result, Comparison()).subtitle
    assert "domain does not resolve\tclosed-down.test" in plain(scan_view(result, Comparison()))
    assert found[0].registered_at == ""  # that ID was issued by the hub


def test_a_copy_fills_in_a_deleted_account():
    fediverse = Fediverse()
    fediverse.add("hub.test", known=[account("a.test", "alice", display_name="Alice A.")])
    fediverse.add("a.test", gone={"alice"})
    result = scan(fediverse, ["a.test", "hub.test"], hubs=["hub.test"])
    assert not result.found
    assert result.having(Status.GONE)[0].display_name == "Alice A."


def test_an_account_that_only_other_servers_remember():
    fediverse = Fediverse()
    fediverse.add("hub.test", known=[account("a.test", "alice", display_name="Alice A.")])
    fediverse.add("a.test")
    result = scan(fediverse, ["a.test", "hub.test"], hubs=["hub.test"])
    assert not result.found and "no longer on its server" in result.having(Status.GONE)[0].reason


def test_a_hub_handle_on_another_domain_is_checked_with_that_domain():
    fediverse = Fediverse()
    copy = account("social.example.test", "alice", acct="alice@example.test")
    fediverse.add("hub.test", known=[copy])
    fediverse.add("social.example.test", kind="handles")
    fediverse.files["social.example.test/.well-known/webfinger"] = {
        "links": [{"rel": "self", "href": "https://social.example.test/users/alice"}]
    }
    assert len(scan(fediverse, ["hub.test"], hubs=["hub.test"]).found) == 1
    assert any("webfinger?resource=acct:alice@example.test" in line for line in fediverse.log)


def test_suspended_account_without_a_name_reads_well():
    fediverse = Fediverse()
    fediverse.add("a.test", account("a.test", "alice", suspended=True, display_name="", note=""))
    text = plain(scan_view(scan(fediverse, ["a.test"]), Comparison()))
    assert "https://a.test/@alice created 2022-11-07, deleted or suspended" in text and "was" not in text


def test_an_emptied_account_is_not_called_unused():
    fediverse = Fediverse()
    fediverse.add("emptied.test", account("emptied.test", "alice", statuses_count=0))
    fediverse.add("unused.test", account("unused.test", "alice", statuses_count=0, last_status_at=None))
    text = plain(scan_view(scan(fediverse, ["emptied.test", "unused.test"]), Comparison()))
    assert text.count("posted before, 0 posts left") == 1 and text.count("no posts") == 1


def test_look_alike_domains_are_flagged():
    fediverse = Fediverse()
    fediverse.add("a.test", account("a.test", "alice"))
    fediverse.add("a.test.evil.test", account("a.test.evil.test", "alice"))
    text = plain(scan_view(scan(fediverse, ["a.test", "a.test.evil.test"]), Comparison()))
    assert text.count("imitates") == 1 and "imitates a.test" in text


def test_hub_cannot_send_masto_to_internal_addresses():
    fediverse = Fediverse()
    evil = [account("x.test", "alice", url=url) for url in ("http://127.0.0.1/@alice", "http://localhost/@alice", "https://a.test:8443/@alice", "file:///etc/passwd", "https://192.168.1.1/@alice")]  # fmt: skip
    fediverse.add("hub.test", known=evil)
    assert scan(fediverse, [], hubs=["hub.test"]).checked == 0


def test_slow_servers_do_not_hold_up_the_scan():
    fediverse = Fediverse()
    for i in range(60):
        fediverse.add(f"s{i}.test", account(f"s{i}.test", "alice"), delay=0.2)
    fediverse.add("mute.test", kind="mute")
    result = scan(fediverse, fediverse.hosts, timeout=1)
    assert len(result.found) == 60
    assert len(result.having(Status.UNKNOWN)) == 1
    assert result.seconds < 2.5


def test_stragglers_are_cut_short_unless_asked_to_be_patient():
    def world():
        fediverse = Fediverse()
        for i in range(20):
            fediverse.add(f"s{i}.test", account(f"s{i}.test", "alice"))
        fediverse.add("slow.test", account("slow.test", "alice"), delay=4)
        return fediverse

    quick = scan(world(), [*(f"s{i}.test" for i in range(20)), "slow.test"], timeout=9)
    assert quick.seconds < 3.8
    assert [(a.server, a.reason) for a in quick.having(Status.UNKNOWN)] == [("slow.test", "no answer in time")]


def test_patient_scan_waits():
    fediverse = Fediverse()
    for i in range(20):
        fediverse.add(f"s{i}.test", account(f"s{i}.test", "alice"))
    fediverse.add("slow.test", account("slow.test", "alice"), delay=4)

    async def go():
        async with fediverse, fediverse.client(timeout=9) as client:
            return await scan_username(client, "alice", [Server(d) for d in fediverse.hosts], hubs=(), patient=True)

    assert len(run(go()).found) == 21


def test_a_closed_hub_is_mentioned():
    fediverse = Fediverse()
    fediverse.add("hub.test", kind="limited")
    assert "429" in scan(fediverse, ["hub.test"], hubs=["hub.test"]).warnings[0]


def test_waiting_for_a_turn_does_not_count_as_a_timeout():
    fediverse = Fediverse()
    for i in range(12):
        fediverse.add(f"s{i}.test", account(f"s{i}.test", "alice"), delay=0.2)
    assert len(scan(fediverse, fediverse.hosts, timeout=0.8, concurrency=1).found) == 12


def test_hanging_dns_does_not_hold_up_the_exit(monkeypatch):
    def getaddrinfo(host, *args, **kwargs):
        time.sleep(4)
        raise socket.gaierror("never")

    monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)

    async def go():
        async with Client(timeout=0.3, resolver=ThreadResolver()) as client:
            replies = await asyncio.gather(*(client.get(f"https://h{i}.test/") for i in range(80)))
            return {reply.error for reply in replies}

    start = time.monotonic()
    assert run(go()) == {"no answer in time"}
    assert time.monotonic() - start < 1.5


# ------------------------------------------------------------------ profile and server


def post(when, **extra):
    return {"id": snowflake(when), "created_at": when, "language": "en", "in_reply_to_id": None, "reblog": None, "mentions": [], "tags": [], "application": {"name": "Ivory for iOS"}} | extra  # fmt: skip


def test_profile_reads_posts_aliases_and_tags():
    fediverse = Fediverse()
    host = fediverse.add("a.test", account("a.test", "alice"))
    host.posts["alice"] = [
        post(f"2026-12-{28 - i // 4:02d}T{20 - i % 4:02d}:00:00+00:00", tags=[{"name": "OSINT"}], mentions=[{"acct": "bob@b.test"}])
        for i in range(90)
    ]  # fmt: skip
    host.aliases["alice"] = ["https://old.test/users/alice"]

    async def go():
        async with fediverse, fediverse.client() as client:
            return await get_profile(client, "alice", "a.test", posts=60)

    profile = run(go())
    assert len(profile.posts) == 60 == len({p["id"] for p in profile.posts})
    assert profile.account.aliases == ["https://old.test/users/alice"]
    assert profile.account.registered_at == "2022-11-07T18:42:13Z"
    activity = read_activity(profile.posts, profile.account)
    assert activity.apps == [("Ivory for iOS", 60)]
    assert activity.talks_to == [("bob@b.test", 60)]
    assert sum(activity.hours) == 60
    text = plain(profile_view(profile, activity), explain=True)
    assert "2022-11-07 18:42:13 UTC" in text and "decoded from the account ID" in text


def test_profile_follows_a_handle_to_the_server_behind_it():
    fediverse = Fediverse()
    fediverse.add("example.test", account("social.example.test", "alice"), web_domain="social.example.test")
    fediverse.add("social.example.test", account("social.example.test", "alice"))

    async def go():
        async with fediverse, fediverse.client() as client:
            return await get_profile(client, "alice", "example.test")

    assert run(go()).account.source == "profile API"


def server_info(domain, fediverse):
    async def go():
        async with fediverse, fediverse.client() as client:
            return await get_server(client, domain)

    return run(go())


def test_server_details():
    fediverse = Fediverse()
    fediverse.add("a.test")
    fediverse.files |= {
        "a.test/api/v2/instance": {"title": "A", "version": "5.0.4", "description": "d", "registrations": {"enabled": True, "approval_required": True}, "contact": {"email": "admin@a.test", "account": account("a.test", "boss")}, "rules": [{"text": "Be nice"}]},
        "a.test/api/v1/instance": {"stats": {"user_count": 12, "status_count": 99, "domain_count": 1000}},
        "a.test/api/v1/instance/domain_blocks": [{"domain": "bad.test", "severity": "suspend"}],
    }  # fmt: skip
    info = server_info("a.test", fediverse)
    assert (info.users, info.known_servers, info.email, info.admin.username) == (12, 1000, "admin@a.test", "boss")
    text = plain(server_view(info))
    assert "open, an admin approves each request" in text and "suspend (1)" in text


def test_server_without_contact_account_does_not_crash():  # v2 crashed here
    fediverse = Fediverse()
    fediverse.add("a.test")
    fediverse.files["a.test/api/v1/instance"] = {"uri": "a.test", "title": "A", "contact_account": None}
    assert server_info("a.test", fediverse).reachable


def test_dead_server_gives_a_reason():
    fediverse = Fediverse()
    fediverse.add("ok.test")
    info = server_info("nowhere.test", fediverse)
    assert not info.reachable and "does not resolve" in info.reason


def test_check_servers():
    fediverse = Fediverse()
    fediverse.add("ok.test", account("ok.test", "alice"))
    fediverse.add("changed.test")
    fediverse.add("strict.test", kind="blocked")
    fediverse.add("dead.test", kind="dead")

    async def go():
        async with fediverse, fediverse.client() as client:
            return await check_health(client, [Server(d, known=("alice", "bob")) for d in fediverse.hosts])

    assert [row.state for row in run(go())] == ["ok", "review", "refused", "down"]


# ------------------------------------------------------------------ same owner?


def compare_groups(accounts):
    return compare(accounts).groups


def people(*data):
    return [account_from_api(entry, host_of(entry["url"]), "profile API", "") for entry in data]


def field(name, url, verified=None):
    return {"name": name, "value": f'<a href="{url}">{url}</a>', "verified_at": verified}


def test_same_username_alone_is_not_evidence():
    assert compare(people(account("a.test", "alice"), account("b.test", "alice"))) == Comparison()


def test_same_verified_link_is_proof():
    site = field("Web", "https://alice.example/", "2023-01-01T00:00:00Z")
    [group] = compare_groups(
        people(*(account(s, "alice", fields=[site]) for s in ("a.test", "b.test")), account("c.test", "alice"))
    )
    assert group.accounts == ["alice@a.test", "alice@b.test"]
    assert [item.kind for item in group.evidence if "verified" in item.text] == ["proof"]


def test_a_copied_link_is_only_a_hint():
    real = account("a.test", "alice", fields=[field("Web", "https://alice.example", "2023-01-01T00:00:00Z")])
    fake = account("b.test", "alice", fields=[field("Web", "https://alice.example")])
    [group] = compare_groups(people(real, fake))
    assert not any(item.kind == "proof" for item in group.evidence)


def test_a_claimed_move_is_not_proof_until_confirmed():
    new = account("b.test", "alice")
    old_account, new_account = people(account("a.test", "alice", moved=new), new)
    result = compare([old_account, new_account])
    assert not result.groups and "does not confirm" in result.claims[0].text
    new_account.aliases_note = "not readable: access refused (HTTP 401)"
    assert "does not let Masto check" in compare([old_account, new_account]).claims[0].text
    new_account.aliases, new_account.aliases_note = ["https://a.test/users/alice"], ""
    [group] = compare([old_account, new_account]).groups
    assert [item.kind for item in group.evidence] == ["proof"]


def test_a_parody_that_links_to_the_original_is_not_the_same_owner():
    original = account("a.test", "alice", display_name="Alice Real")
    parody = account("b.test", "alice", note="<p>satire</p>", fields=[field("the real one", "https://a.test/@alice")])
    result = compare(people(original, parody))
    assert not result.groups
    assert [item.text for item in result.claims] == ["alice@b.test points at alice@a.test, which does not point back"]


def test_profiles_that_point_at_each_other_are_proof():
    one = account("a.test", "alice", fields=[field("Private", "https://b.test/@alice")])
    two = account("b.test", "alice", fields=[field("Work", "https://a.test/@alice")])
    result = compare(people(one, two))
    assert [item.kind for item in result.groups[0].evidence] == ["proof"] and not result.claims


def test_scan_asks_the_new_account_to_confirm_a_move():
    new = account("b.test", "alice")
    fediverse = Fediverse()
    fediverse.add("a.test", account("a.test", "alice", moved=new))
    fediverse.add("b.test", new).aliases["alice"] = ["https://a.test/users/alice"]
    [group] = compare_groups(scan(fediverse, ["a.test", "b.test"]).found)
    assert "which confirms it" in group.evidence[0].text


def test_grouping_stays_fast_with_many_accounts():
    crowd = people(
        *(
            account(f"s{i}.test", "admin", note=f"<p>I run server {i} with love and coffee every day</p>")
            for i in range(400)
        )
    )
    start = time.monotonic()
    compare(crowd)
    assert time.monotonic() - start < 3


# ------------------------------------------------------------------ reading data


def test_exact_time_from_id():
    # A public post by the founder of Mastodon: published at 16:43:01.277, and the ID says so too
    assert exact_time_from_id("117864935016152076", "2026-12-28T00:00:00.000Z") == "2026-12-28T16:43:01Z"
    assert exact_time_from_id("345678", "2019-08-06T00:00:00.000Z") == ""  # old sequential ID
    assert exact_time_from_id("1", "2016-03-16T00:00:00.000Z") == ""


def test_html_and_identifiers():
    text, links = read_html(
        '<p>Hi &amp; bye<br>x</p><p>@bob <a class="u-url mention" href="https://b.test/@bob">@bob</a><a href="javascript:alert(1)">z</a></p>'
    )
    assert text.startswith("Hi & bye\nx\n") and links == [("https://b.test/@bob", "u-url mention")]
    found = find_identifiers("mail al.ice@mail.example, not @bob@b.test, matrix @alice:matrix.example")
    assert found == {"email": ["al.ice@mail.example"], "matrix": ["@alice:matrix.example"]}


@pytest.mark.parametrize(
    "junk", [{}, {"id": 1}, {"id": "1", "username": None, "fields": [None, {"value": None}], "note": 5, "moved": "x"}]
)
def test_strange_account_data_does_not_crash(junk):
    account_from_api(junk, "a.test", "x", "")


def test_quiet_hours():
    assert quiet_hours([10 if 7 <= h < 23 else 0 for h in range(24)]) == "23:00-07:00 UTC"
    assert quiet_hours([1] * 24) == ""
    assert quiet_hours([10] * 24) == ""


# ------------------------------------------------------------------ hostile content


def hostile_scan():
    fediverse = Fediverse()
    nasty = account(
        "a.test", "alice", display_name="\x1b[2J\x1b]0;owned\x07=HYPERLINK(1)[bold]\u202eevil",
        note="<p><script>alert(1)</script>&lt;img src=x onerror=alert(1)&gt;</p>",
        fields=[{"name": '"><script>', "value": '<a href="javascript:alert(1)">x</a>', "verified_at": None},
                field("ok", 'https://x.example/"onmouseover="alert(1)')],
    )  # fmt: skip
    fediverse.add("a.test", nasty)
    return scan(fediverse, ["a.test"])


def test_terminal_output_is_safe():
    console = Console(file=io.StringIO(), width=250, force_terminal=False)
    view = scan_view(hostile_scan(), Comparison())
    show(console, view)
    for text in (console.file.getvalue(), plain(view)):
        assert "\x1b" not in text and "\x07" not in text and "\u202e" not in text
        assert "[bold]" in text  # shown as typed, not interpreted
    assert clean("a\nb") == "a\nb"


def test_html_report_is_safe_and_loads_nothing():
    page = report.to_html(scan_view(hostile_scan(), Comparison(), full=True))
    assert "<script" not in page and "<img" not in page
    assert 'href="javascript' not in page and '"onmouseover' not in page
    assert "default-src 'none'" in page
    assert not re.search(r'(?:src|<link[^>]*href)="http', page)


BROKEN = [None, True, -1, 3.5, 10**30, "", [], {}, "\ud800", "\x1b[2J\x00", "https://[", "https://a\ud800b/", "9" * 5000,
          "2026-13-45T00:00:00Z", ["x"], {"a": 1}, [None], "<a href='https://['>x</a>", "&#xD800;",
          {"acct": 5}, {"account": "x"}]  # fmt: skip


def damage(value, dice):
    """Replace random parts of a server's answer with things no real server should send."""
    if dice.random() < 0.1:
        return dice.choice(BROKEN)
    if isinstance(value, dict):
        return {key: damage(item, dice) for key, item in value.items()}
    return [damage(item, dice) for item in value] if isinstance(value, list) else value


@pytest.mark.parametrize("seed", range(150))
def test_no_answer_can_crash_masto(seed):
    """Scan, profile and server pages, in every output format, from servers that send garbage."""
    dice = random.Random(seed)
    site = field("Web", "https://alice.example", "2023-01-01T00:00:00Z")
    person = account(
        "a.test", "alice", note='<p>me@mail.example <a href="https://b.test/@alice">b</a></p>', fields=[site]
    )
    posts = [
        post(f"2026-12-{day:02d}T10:00:00+00:00", mentions=[{"acct": "x"}], tags=[{"name": "T"}])
        for day in range(1, 20)
    ]
    posts[3]["reblog"] = {"account": {"acct": "y@z.test"}}
    answers = {
        "/api/v1/accounts/lookup": person,
        "/api/v2/search": {"accounts": [person]},
        f"/api/v1/accounts/{person['id']}/statuses": posts,
        f"/api/v1/accounts/{person['id']}/featured_tags": [{"name": "osint"}],
        "/users/alice": {"alsoKnownAs": ["https://b.test/users/alice"]},
        "/.well-known/webfinger": {"links": [{"rel": "self", "href": "https://a.test/users/alice"}]},
        "/.well-known/nodeinfo": {"links": [{"href": "https://a.test/nodeinfo/2.0"}]},
        "/nodeinfo/2.0": {"software": {"name": "x", "version": "1"}, "usage": {"users": {"total": 5}}},
        "/api/v2/instance": {
            "title": "A",
            "contact": {"email": "a@a.test", "account": person},
            "rules": [{"text": "r"}],
        },
        "/api/v1/instance": {"stats": {"user_count": 1}, "languages": ["en"]},
        "/api/v1/instance/domain_blocks": [{"domain": "x.test", "severity": "suspend"}],
    }

    class Garbage:
        requests = 0

        async def get(self, url, *args, **kwargs):
            answer = answers.get(urlsplit(url).path)
            return Reply(url, 200 if answer else 404, json.dumps(damage(answer, dice)).encode())

    async def go():
        client = Garbage()
        servers = [Server("a.test"), Server("b.test")]
        return (
            await scan_username(client, "alice", servers, hubs=["a.test"]),
            await get_profile(client, "alice", "a.test"),
            await get_server(client, "a.test"),
        )

    found, profile, server = run(go())
    links = compare(found.found)
    activity = read_activity(profile.posts, profile.account)
    for result, view in (
        (found, scan_view(found, links, full=True)),
        (profile, profile_view(profile, activity)),
        (server, server_view(server)),
    ):
        show(Console(file=io.StringIO(), width=90), view)
        json.loads(report.to_json(report.to_data(result, links, activity)))
        for text in (
            plain(view),
            report.to_html(view),
            report.to_csv(result),
            report.to_json(report.to_data(result, links, activity)),
        ):
            text.encode()


def test_one_broken_server_does_not_stop_the_others(monkeypatch):
    from masto import lookup

    real = lookup.ask_profile_api

    async def explode(client, server, username):
        if server == "bad.test":
            raise RuntimeError("anything")
        return await real(client, server, username)

    monkeypatch.setattr(lookup, "ask_profile_api", explode)
    fediverse = Fediverse()
    fediverse.add("bad.test")
    fediverse.add("a.test", account("a.test", "alice"))
    result = scan(fediverse, ["bad.test", "a.test"])
    assert len(result.found) == 1
    assert "unreadable answer" in result.having(Status.UNKNOWN)[0].reason


def test_deep_nesting_and_endless_text_do_not_hang():
    assert Reply("", 200, b"[" * 500_000).json() is None
    start = time.monotonic()
    for text in ("a" * 3_000_000, "a." * 1_000_000, "a@" + "b." * 1_000_000, "ABCD " * 500_000, "<a " * 1_000_000):
        compare(people(*(account(server, "alice", note=text, display_name=text) for server in ("a.test", "b.test"))))
    assert time.monotonic() - start < 5


def test_broken_characters_stay_in_the_evidence():
    text = report.to_json({"name": "bad \ud800 name"})
    assert text.encode() and json.loads(text)["name"] == "bad \ud800 name"


def test_csv_cells_cannot_become_formulas():
    rows = list(csv.reader(io.StringIO(report.to_csv(hostile_scan()))))
    record = dict(zip(rows[0], rows[1], strict=True))
    assert record["handle"] == "alice@a.test"
    assert all(cell[:1] not in ("=", "+", "-", "@") for cell in rows[1])


def test_json_keeps_the_raw_answer():
    data = json.loads(report.to_json(report.to_data(hostile_scan(), Comparison(), None)))
    assert data["found"][0]["raw"]["display_name"].startswith("\x1b[2J")


# ------------------------------------------------------------------ server lists


def test_bundled_list_is_valid():
    servers = parse_list(json.loads(bundled_file().read_bytes()))
    assert len(servers) == len({s.domain for s in servers}) >= 80
    assert all(s.page and s.marker and s.known for s in servers)


def test_lists_are_cached_and_survive_being_offline(monkeypatch, tmp_path):
    monkeypatch.setattr("masto.servers.cache_dir", lambda: tmp_path)
    fediverse = Fediverse()
    site = {"uri_check": "https://one.test/@{account}", "e_string": "x", "valid": True}
    path = "raw.githubusercontent.com/C3n7ral051nt4g3ncy/Masto/master/fediverse_instances.json"
    fediverse.files = {
        path: {"sites": [site]},
        "api.joinmastodon.org/servers": [{"domain": "one.test"}, {"domain": "Two.test"}],
    }

    async def go():
        async with fediverse:
            async with fediverse.client() as client:
                online = await load_servers(client, wide=True)
                await load_servers(client, wide=True)
                requests = client.requests
            fediverse.files = {}
            async with fediverse.client() as client:
                offline = await load_servers(client, wide=True, refresh=True)
            for file in tmp_path.iterdir():
                file.write_text("{broken")
            async with fediverse.client() as client:
                nothing = await load_servers(client, wide=True)
            return online, requests, offline, nothing

    online, requests, offline, nothing = run(go())
    assert [s.domain for s in online[0]] == ["one.test", "two.test"] == [s.domain for s in offline[0]]
    assert requests == 2
    assert len(nothing[0]) >= 80 and "joinmastodon" in nothing[1][0]


# ------------------------------------------------------------------ command line


@pytest.mark.parametrize(
    ("text", "expected"),
    [
        ("Gargron", ("username", "Gargron", "")),
        ("@Gargron", ("username", "Gargron", "")),
        ("@Gargron@Mastodon.Social", ("profile", "Gargron", "mastodon.social")),
        ("acct:a.b@c.test", ("profile", "a.b", "c.test")),
        ("https://mastodon.social/@Gargron", ("profile", "Gargron", "mastodon.social")),
        ("https://mastodon.social/@Gargron/109", ("profile", "Gargron", "mastodon.social")),
        ("https://mastodon.social/@bob@b.test", ("profile", "bob", "b.test")),
        ("https://mastodon.social/users/Gargron", ("profile", "Gargron", "mastodon.social")),
        ("https://pixelfed.social/dansup", ("profile", "dansup", "pixelfed.social")),
        ("infosec.exchange", ("server", "", "infosec.exchange")),
        ("https://infosec.exchange/about", ("server", "", "infosec.exchange")),
    ],
)
def test_targets(text, expected):
    target = cli.read_target(text)
    assert (target.kind, target.name, target.domain) == expected


@pytest.mark.parametrize("text", ["", "a b", "x@", "@", "al/ice", "https:///x", "a@b@c", "é"])
def test_bad_targets(text):
    with pytest.raises(cli.BadTarget):
        cli.read_target(text)


@pytest.fixture
def online(monkeypatch, tmp_path):
    """Run the real command line against a fake fediverse."""
    monkeypatch.setattr("masto.servers.cache_dir", lambda: tmp_path / "cache")
    monkeypatch.setattr("masto.lookup.HUBS", ())
    for key in ("ALL_PROXY", "all_proxy", "HTTPS_PROXY", "https_proxy"):
        monkeypatch.delenv(key, raising=False)
    fediverse = Fediverse()
    fediverse.add("a.test", account("a.test", "alice", fields=[field("Web", "https://alice.example")]))
    fediverse.add("mastodon.social")
    sites = {"sites": [{"uri_check": "https://a.test/@{account}", "e_string": "x"}]}
    listing = tmp_path / "list.json"
    listing.write_text(json.dumps(sites))

    def go(*argv):
        real_run = asyncio.run

        def patched(coroutine):
            async def inside():
                async with fediverse:
                    monkeypatch.setattr(cli.App, "client", lambda app: fediverse.client())
                    return await coroutine

            return real_run(inside())

        monkeypatch.setattr(cli.asyncio, "run", patched)
        with pytest.raises(SystemExit) as stopped:
            cli.main([*argv, "--servers", str(listing)])
        return stopped.value.code

    return go


@pytest.mark.parametrize("argv", [["-u", "alice"], ["-user", "alice"], ["--username", "@alice"], ["alice"]])
def test_v2_options_still_work_and_the_maltego_transform_still_finds_urls(online, capsys, argv):
    assert online(*argv) == 0
    out = capsys.readouterr().out
    urls = {url for line in out.splitlines() for url in re.findall(r"https?://\S+", line)}  # what the transform does
    assert urls == {"https://a.test/@alice", "https://alice.example"}


@pytest.mark.parametrize(("argv", "shown"), [([], True), (["-q"], False), (["--json"], False)])
def test_banner_for_people_only(online, capsys, monkeypatch, argv, shown):
    monkeypatch.setenv("FORCE_COLOR", "1")  # makes Rich believe it draws on a terminal
    online("-u", "alice", *argv)
    out = capsys.readouterr().out
    assert ("Mastodon OSINT Tool" in out) is shown
    assert "a.test/@alice" in out


def test_exit_code_and_files(online, capsys, tmp_path):
    assert online("nobody") == 1
    names = [str(tmp_path / "out" / f"case.{kind}") for kind in ("html", "json", "csv")]
    assert online("alice", *(part for name in names for part in ("-o", name))) == 0
    assert "SHA-256" in capsys.readouterr().err
    assert json.loads(open(names[1]).read())["found"][0]["handle"] == "alice@a.test"
    assert online("-i", "https://a.test/about") == 1  # the fake server has no server API


def test_json_on_stdout_is_valid(online, capsys):
    online("alice", "--json")
    assert json.loads(capsys.readouterr().out)["type"] == "username"


@pytest.mark.parametrize("argv", [["a b"], ["alice", "-o", "x.pdf"], ["alice", "--tor", "--proxy", "socks5://h:1"]])
def test_usage_errors(argv, capsys):
    with pytest.raises(SystemExit) as stopped:
        cli.main(argv)
    assert stopped.value.code == 2


def test_a_dead_proxy_stops_everything(monkeypatch):
    monkeypatch.setattr(Client, "get", lambda *a, **k: pytest.fail("a request was sent"))
    with socket.socket() as free:
        free.bind(("127.0.0.1", 0))
        port = free.getsockname()[1]
    with pytest.raises(SystemExit, match="nothing was sent"):
        cli.main(["alice", "--proxy", f"socks5h://127.0.0.1:{port}"])


def test_the_proxy_resolves_names_not_this_machine(monkeypatch):
    """A minimal SOCKS5 server: it must receive the hostname, never an address."""
    asked = []
    fediverse = Fediverse()
    fediverse.add("a.test", account("a.test", "alice"))
    local = socket.getaddrinfo

    def getaddrinfo(host, *args, **kwargs):
        assert host in ("127.0.0.1", b"127.0.0.1"), f"local DNS lookup for {host}"
        return local(host, *args, **kwargs)

    async def socks(reader, writer):
        await reader.readexactly(2)
        await reader.readexactly(1)
        writer.write(b"\x05\x00")
        head = await reader.readexactly(4)
        name = await reader.readexactly((await reader.readexactly(1))[0]) if head[3] == 3 else b"<address>"
        await reader.readexactly(2)
        asked.append(name.decode())
        up_reader, up_writer = await asyncio.open_connection("127.0.0.1", fediverse.port)
        writer.write(b"\x05\x00\x00\x01" + bytes(6))

        async def pipe(source, sink):
            try:
                while data := await source.read(65536):
                    sink.write(data)
                    await sink.drain()
            except (ConnectionError, OSError):
                pass
            finally:
                sink.close()

        await asyncio.gather(pipe(reader, up_writer), pipe(up_reader, writer))

    async def go():
        async with fediverse:
            proxy = await asyncio.start_server(socks, "127.0.0.1", 0)
            port = proxy.sockets[0].getsockname()[1]
            monkeypatch.setattr(socket, "getaddrinfo", getaddrinfo)
            async with Client(timeout=3, tls=fediverse.tls, proxy=f"socks5://127.0.0.1:{port}") as client:
                found = await check_account(client, Server("a.test"), "alice")
            proxy.close()
            return found

    assert run(go()).status is Status.FOUND
    assert set(asked) == {"a.test"}
