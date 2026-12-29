"""The command line and the interactive prompt."""

from __future__ import annotations

import argparse
import asyncio
import os
import re
import sys
from dataclasses import dataclass
from pathlib import Path
from urllib.parse import urlsplit

from rich.console import Console
from rich.progress import BarColumn, Progress, TextColumn
from rich.text import Text

from . import __version__, report
from .insight import Comparison, compare, read_activity
from .lookup import Profile, Scan, ServerInfo, check_health, get_profile, get_server, scan_username
from .models import DOMAIN, USERNAME, Account, Status
from .net import USER_AGENT, Client
from .servers import load_servers
from .terminal import LOGO, plain, show
from .view import health_view, profile_view, scan_view, server_view

TOR = "socks5://127.0.0.1:9050"

EXAMPLES = """\
examples:
  masto Gargron                          a username, on every server at once
  masto @Gargron@mastodon.social         one account in depth (a profile URL works too)
  masto infosec.exchange                 a server: admin, contact, size, block list
  masto Gargron --wide                   scan hundreds more servers
  masto Gargron -o case42.html -o case42.json
  masto Gargron --tor                    through Tor
  masto                                  interactive mode
"""


@dataclass(slots=True, frozen=True)
class Target:
    kind: str  # "username", "profile" or "server"
    name: str = ""
    domain: str = ""


class BadTarget(ValueError):
    pass


def read_target(text: str) -> Target:
    """Work out what the user typed: a username, a handle, a profile URL or a server."""
    text = text.strip().removeprefix("acct:")
    if re.match(r"https?://", text, re.I):
        parts = urlsplit(text)
        host, path = (parts.hostname or "").lower(), [piece for piece in parts.path.split("/") if piece]
        if not DOMAIN.fullmatch(host):
            raise BadTarget(f"not a valid address: {text}")
        if path and path[0] == "users" and len(path) > 1:
            path = path[1:]
        name = path[0].lstrip("@") if path else ""
        if "@" in name:  # https://mastodon.social/@user@other.server is a remote profile
            return read_target(name)
        if name and (path[0].startswith("@") or len(path) == 1) and name not in ("about", "explore", "public"):
            text = f"{name}@{host}"
        else:
            return Target("server", domain=host)
    bare = text.lstrip("@")
    if "@" in bare:
        name, _, domain = bare.partition("@")
        if USERNAME.fullmatch(name) and DOMAIN.fullmatch(domain):
            return Target("profile", name, domain.lower())
        raise BadTarget(f"not a valid handle: {text}  (expected user@server)")
    if not text.startswith("@") and DOMAIN.fullmatch(bare):
        return Target("server", domain=bare.lower())
    if USERNAME.fullmatch(bare):
        return Target("username", bare)
    raise BadTarget(f"not a username, handle or server: {text or '(empty)'}")


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="masto",
        description="OSINT on Mastodon and fediverse accounts and servers. No account or API key needed.",
        epilog=EXAMPLES,
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    parser.add_argument("target", nargs="*", help="username, user@server, profile URL or server")
    what = parser.add_argument_group("say what the target is (only needed when Masto guesses wrong)")
    what.add_argument("-u", "--username", "-user", metavar="NAME", help="search a username on every server")
    what.add_argument("-i", "--instance", "-instance", metavar="SERVER", help="look at one server")

    scan = parser.add_argument_group("scan")
    scan.add_argument("-w", "--wide", action="store_true", help="also scan the joinmastodon.org directory")
    scan.add_argument("--servers", metavar="FILE", help="your own list, in the fediverse_instances.json format")
    scan.add_argument("--refresh", action="store_true", help="download the server lists again now")
    scan.add_argument("--posts", type=int, default=40, metavar="N", help="posts to read on a profile (default 40)")
    scan.add_argument("--check-servers", action="store_true", help="find dead servers in the list")

    out = parser.add_argument_group("output")
    out.add_argument(
        "-o",
        "--output",
        action="append",
        default=[],
        metavar="FILE",
        help="save to .html, .json or .csv (can be repeated)",
    )
    out.add_argument("--json", action="store_true", help="print JSON instead of tables")
    out.add_argument("--avatars", action="store_true", help="download avatars into the HTML report")
    out.add_argument("-q", "--quiet", action="store_true", help="no banner")
    out.add_argument("-e", "--explain", action="store_true", help="say what each piece of data reveals")

    net = parser.add_argument_group("network")
    net.add_argument("--tor", action="store_true", help=f"use Tor ({TOR})")
    net.add_argument("--proxy", metavar="URL", help="socks5://host:port or http://host:port")
    net.add_argument(
        "-t",
        "--timeout",
        type=float,
        metavar="SEC",
        help="wait this long for every server (default: up to 8, or 25 with a proxy, less for the last few)",
    )
    net.add_argument("--user-agent", default=USER_AGENT, metavar="TEXT", help="browser to present as")
    parser.add_argument("-V", "--version", action="version", version=f"Masto {__version__}")
    return parser


class App:
    """Runs targets and shows, saves or prints what comes back."""

    def __init__(self, options: argparse.Namespace) -> None:
        self.options = options
        self.out = Console(highlight=False)
        self.err = Console(stderr=True, highlight=False)
        self.fancy = self.out.is_terminal and not options.json
        self.last: tuple[object, Comparison, object] | None = None  # what "save" refers to
        self.hits: list[Account] = []  # what "3" refers to
        env = os.environ
        self.proxy = (
            TOR
            if options.tor
            else options.proxy
            or next(
                (env[key] for key in ("ALL_PROXY", "all_proxy", "HTTPS_PROXY", "https_proxy") if env.get(key)), None
            )
        )
        if self.proxy:
            self.proxy = self.proxy.replace("socks5h://", "socks5://")

    def client(self) -> Client:
        timeout = self.options.timeout or (25 if self.proxy else 8)
        return Client(timeout=timeout, proxy=self.proxy, user_agent=self.options.user_agent)

    async def check_proxy(self) -> None:
        """Stop before scanning when the proxy is down. Never fall back to a direct connection."""
        parts = urlsplit(self.proxy or "")
        try:
            port = parts.port
        except ValueError:
            port = None
        if parts.scheme not in ("socks5", "socks4", "http") or not parts.hostname or not port:
            raise SystemExit(f"Not a valid proxy: {self.proxy}  (expected socks5://host:port or http://host:port)")
        try:
            _, writer = await asyncio.wait_for(asyncio.open_connection(parts.hostname, port), 5)
            writer.close()
        except (OSError, asyncio.TimeoutError):
            hint = (
                "\nStart Tor first, or use --proxy socks5://127.0.0.1:9150 with Tor Browser."
                if self.options.tor
                else ""
            )
            raise SystemExit(f"Nothing is listening at {parts.hostname}:{port}, so nothing was sent.{hint}") from None

    async def run(self, target: Target) -> bool:
        """Answer one target. True when something was found."""
        async with self.client() as client:
            links, activity = Comparison(), None
            if target.kind == "username":
                result = await self.scan(client, target.name)
                links = compare(result.found)
            elif target.kind == "profile":
                with self.err.status(f"Reading {target.name}@{target.domain}"):
                    result = await get_profile(client, target.name, target.domain, posts=max(0, self.options.posts))
                activity = read_activity(result.posts, result.account)
            else:
                with self.err.status(f"Reading {target.domain}"):
                    result = await get_server(client, target.domain)
            self.last = (result, links, activity)
            if isinstance(result, Scan):
                self.hits = result.found
            self.display(result, links, activity)
            if self.options.output:
                await self.save(client, self.options.output)
        if isinstance(result, Scan):
            return bool(result.found)
        return result.reachable if isinstance(result, ServerInfo) else result.account.status is Status.FOUND

    async def scan(self, client: Client, username: str) -> Scan:
        servers, warnings = await load_servers(
            client, wide=self.options.wide, refresh=self.options.refresh, file=self.options.servers
        )
        self.options.refresh = False
        columns = (
            TextColumn("{task.description}"),
            BarColumn(40, complete_style="blue", finished_style="blue"),
            TextColumn("{task.completed}/{task.total} servers"),
            TextColumn("[green]{task.fields[found]} found"),
        )
        with Progress(*columns, console=self.err, transient=True, disable=not self.err.is_terminal) as progress:
            task = progress.add_task(f"Looking for {username}", total=len(servers), found=0)
            found = 0

            def update(done: int, total: int, account: Account | None) -> None:
                nonlocal found
                found += bool(account and account.status is Status.FOUND)
                progress.update(task, completed=done, total=total, found=found)

            result = await scan_username(
                client, username, servers, patient=bool(self.options.timeout), on_progress=update
            )
        result.warnings = warnings + result.warnings
        return result

    async def check_servers(self) -> bool:
        async with self.client() as client:
            servers, _ = await load_servers(client, refresh=self.options.refresh, file=self.options.servers)
            with self.err.status(f"Testing {len(servers)} servers with accounts known to exist"):
                results = await check_health(client, servers)
            self.last = (results, Comparison(), None)
            self.display(results, Comparison(), None)
            if self.options.output:
                await self.save(client, self.options.output)
        return all(row.state == "ok" for row in results)

    def view(self, result, links, activity, *, full: bool = False):
        if isinstance(result, Scan):
            return scan_view(result, links, full=full)
        if isinstance(result, Profile):
            return profile_view(result, activity)
        return server_view(result) if isinstance(result, ServerInfo) else health_view(result)

    def display(self, result, links, activity) -> None:
        if self.options.json:
            sys.stdout.write(report.to_json(report.to_data(result, links, activity)))
            return
        view = self.view(result, links, activity)
        if self.fancy:
            show(self.out, view, explain=self.options.explain)
        else:
            sys.stdout.write(plain(view, explain=self.options.explain))

    async def save(self, client: Client, names: list[str]) -> None:
        result, links, activity = self.last
        for name in names:
            path = Path(name).expanduser()
            kind = path.suffix.lower()
            if kind == ".json":
                content = report.to_json(report.to_data(result, links, activity))
            elif kind == ".csv":
                content = report.to_csv(result)
            else:
                accounts = (
                    result.found
                    if isinstance(result, Scan)
                    else [result.account]
                    if isinstance(result, Profile)
                    else []
                )
                faces = await report.fetch_faces(client, accounts) if self.options.avatars else []
                content = report.to_html(self.view(result, links, activity, full=True), faces)
            try:
                digest = report.save(path, content)
            except OSError as error:
                self.err.print(Text(f"Could not save {path}: {error.strerror}", "bold red"))
                continue
            self.err.print(Text(f"Saved {path}  SHA-256 {digest}", "dim"), soft_wrap=True)

    # ----------------------------------------------------------------- interactive mode

    def banner(self) -> None:
        self.out.print(Text(LOGO, "blue"), Text(f"v{__version__}", "blue"))
        self.out.print(Text("Mastodon OSINT Tool", "bold blue"), "by @C3n7ral051nt4g3ncy")
        self.out.print("https://ko-fi.com/tacticalintelanalyst")
        self.out.print("BTC: bc1q66awg48m2hvdsrf62pvev78z3vkamav7chusde")

    def prompt(self) -> None:
        try:
            import readline  # noqa: F401  (arrow keys and history in input())
        except ImportError:
            pass
        self.out.print()
        self.help()
        while True:
            try:
                line = input("\nmasto > ").strip()
            except EOFError:
                break
            if not line:
                continue
            word, _, rest = line.partition(" ")
            if word.lower() in ("q", "quit", "exit"):
                break
            try:
                if word.lower() in ("h", "help", "?"):
                    self.help()
                elif word.lower() in ("wide", "explain") and not rest:
                    setattr(self.options, word.lower(), not getattr(self.options, word.lower()))
                    self.out.print(f"{word.lower()} is now {'on' if getattr(self.options, word.lower()) else 'off'}")
                elif word.lower() == "save" and rest:
                    self.save_last(rest.strip())
                elif line.isdigit() and 0 < int(line) <= len(self.hits):
                    account = self.hits[int(line) - 1]
                    asyncio.run(self.run(Target("profile", account.username, account.server)))
                else:
                    asyncio.run(self.run(read_target(line)))
            except BadTarget as error:
                self.out.print(Text(str(error), "yellow"))
            except KeyboardInterrupt:
                self.out.print(Text("Stopped.", "yellow"))

    def help(self) -> None:
        for command, meaning in (
            ("Gargron", "a username, on every server"),
            ("Gargron@mastodon.social", "one account in depth"),
            ("infosec.exchange", "a server"),
            ("3", "open account number 3 of the last scan"),
            ("save case42.html", "save the last result (.html, .json or .csv)"),
            ("wide", f"scan hundreds more servers ({'on' if self.options.wide else 'off'})"),
            ("explain", f"say what each piece of data reveals ({'on' if self.options.explain else 'off'})"),
            ("q", "quit"),
        ):
            self.out.print(Text(f"  {command:<26}", "green"), Text(meaning, "dim"), sep="")

    def save_last(self, name: str) -> None:
        if not self.last:
            self.out.print(Text("Nothing to save yet.", "yellow"))
        elif Path(name).suffix.lower() not in report.FORMATS:
            self.out.print(Text("Use a name that ends in .html, .json or .csv", "yellow"))
        else:

            async def go() -> None:
                async with self.client() as client:
                    await self.save(client, [name])

            asyncio.run(go())


def main(argv: list[str] | None = None) -> None:
    for stream in (sys.stdout, sys.stderr):
        # Names use every alphabet. Pipes and files get UTF-8, even on Windows, and a
        # terminal that lacks a character shows ? instead of stopping the program.
        if hasattr(stream, "reconfigure"):
            stream.reconfigure(errors="replace", **({} if stream.isatty() else {"encoding": "utf-8"}))
    parser = build_parser()
    options = parser.parse_args(argv)
    if options.tor and options.proxy:
        parser.error("use --tor or --proxy, not both")
    for name in options.output:
        if Path(name).suffix.lower() not in report.FORMATS:
            parser.error(f"cannot save to {name}: use a name that ends in .html, .json or .csv")
    if options.servers and not Path(options.servers).is_file():
        parser.error(f"no such file: {options.servers}")
    try:
        targets = [read_target(text) for text in options.target]
        if options.username:
            name = options.username.strip().lstrip("@")
            if not USERNAME.fullmatch(name):
                raise BadTarget(f"not a valid username: {options.username}")
            targets.append(Target("username", name))
        if options.instance:
            domain = re.sub(r"^https?://", "", options.instance.strip(), flags=re.I).split("/")[0].lower()
            if not DOMAIN.fullmatch(domain):
                raise BadTarget(f"not a valid server: {options.instance}")
            targets.append(Target("server", domain=domain))
    except BadTarget as error:
        parser.error(str(error))
    if options.output and len(targets) > 1:
        parser.error("-o saves one result: run one target at a time")

    app = App(options)
    if app.fancy and not options.quiet and (targets or options.check_servers or sys.stdin.isatty()):
        app.banner()  # never in a pipe or a file, where it would get mixed with the results
    try:
        if app.proxy:
            asyncio.run(app.check_proxy())
        if options.check_servers:
            raise SystemExit(0 if asyncio.run(app.check_servers()) else 1)
        if targets:
            results = [asyncio.run(app.run(target)) for target in targets]
            raise SystemExit(0 if any(results) else 1)
        if not (sys.stdin.isatty() and app.fancy):
            parser.print_help()
            raise SystemExit(2)
        app.prompt()
    except KeyboardInterrupt:
        app.err.print("\nStopped.")
        raise SystemExit(130) from None
    except BrokenPipeError:  # e.g. masto Gargron | head
        os.dup2(os.open(os.devnull, os.O_WRONLY), sys.stdout.fileno())
        raise SystemExit(0) from None
