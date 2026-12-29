"""The network layer: one shared async client that never raises on a bad server."""

from __future__ import annotations

import asyncio
import json
import socket
import ssl
import threading
from dataclasses import dataclass
from typing import Any

import aiohttp
import certifi
from aiohttp.abc import AbstractResolver

USER_AGENT = "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:140.0) Gecko/20100101 Firefox/140.0"
MAX_BODY = 5 * 1024 * 1024  # a server cannot make us download more than this


@dataclass(slots=True)
class Reply:
    """What a server answered, or why it did not."""

    url: str
    status: int = 0
    body: bytes = b""
    error: str = ""
    content_type: str = ""
    final_url: str = ""  # differs from url after a redirect

    @property
    def reached(self) -> bool:
        return self.status > 0

    @property
    def text(self) -> str:
        return self.body.decode("utf-8", "replace")

    def json(self) -> Any:
        """The decoded JSON body, or None when the body is not JSON."""
        try:
            return json.loads(self.body)
        except (ValueError, RecursionError):  # RecursionError: a million nested brackets
            return None

    @property
    def problem(self) -> str:
        """A short reason why this reply cannot be used."""
        if self.error:
            return self.error
        if self.status == 429:
            return "rate limited (HTTP 429)"
        if self.status in (401, 403):
            return f"access refused (HTTP {self.status})"
        if self.status >= 500:
            return f"server error (HTTP {self.status})"
        if self.status == 200:
            return "answers, but not with fediverse data"
        return f"unexpected answer (HTTP {self.status})"


class ThreadResolver(AbstractResolver):
    """DNS lookups in short-lived daemon threads.

    asyncio's default pool holds a few dozen threads at most and Python waits
    for them on exit, so a handful of dead domains can hold up a whole scan.
    """

    async def resolve(self, host: str, port: int = 0, family: int = socket.AF_INET) -> list[dict]:
        loop = asyncio.get_running_loop()
        future: asyncio.Future = loop.create_future()

        def finish(result, error):
            if not future.done():
                if error:
                    future.set_exception(error)
                else:
                    future.set_result(result)

        def work():
            result = error = None
            try:
                result = socket.getaddrinfo(
                    host, port, type=socket.SOCK_STREAM, family=family, flags=socket.AI_ADDRCONFIG
                )
            except OSError as exc:
                error = exc
            except UnicodeError as exc:
                error = OSError(str(exc))
            try:
                loop.call_soon_threadsafe(finish, result, error)
            except RuntimeError:
                pass  # the scan ended while this lookup was still hanging

        threading.Thread(target=work, daemon=True).start()
        return [
            {
                "hostname": host,
                "host": address[0],
                "port": address[1],
                "family": fam,
                "proto": proto,
                "flags": socket.AI_NUMERICHOST,
            }
            for fam, _, proto, _, address in await future
        ]

    async def close(self) -> None:
        return None


def tls_context() -> ssl.SSLContext:
    """System certificates plus certifi's.

    Python from python.org ships without certificates on macOS. Without this,
    every request fails there and every account looks "not found".
    """
    context = ssl.create_default_context()
    context.load_verify_locations(certifi.where())
    return context


def explain(exc: BaseException) -> str:
    """Turn a network exception into words a person can use."""
    if isinstance(exc, (asyncio.TimeoutError, TimeoutError)):
        return "no answer in time"
    if isinstance(exc, aiohttp.ClientConnectorDNSError):
        return "domain does not resolve"
    if isinstance(exc, (aiohttp.ClientSSLError, ssl.SSLError)):
        return "TLS certificate problem"
    if type(exc).__module__.startswith(("python_socks", "aiohttp_socks")):
        return f"proxy: {exc}"
    if isinstance(exc, aiohttp.ClientConnectorError):
        return "connection refused"
    if isinstance(exc, aiohttp.TooManyRedirects):
        return "redirect loop"
    if isinstance(exc, (aiohttp.ServerDisconnectedError, aiohttp.ClientOSError)):
        return "connection dropped"
    return type(exc).__name__


class Client:
    """A small HTTP client: shared connections, one timeout, readable errors."""

    def __init__(
        self,
        *,
        timeout: float = 8.0,
        concurrency: int = 150,
        proxy: str | None = None,
        user_agent: str = USER_AGENT,
        resolver: AbstractResolver | None = None,
        tls: ssl.SSLContext | None = None,
    ) -> None:
        self.timeout = timeout
        self.proxy = proxy
        self.requests = 0
        self._slots = asyncio.Semaphore(concurrency)
        self._resolver = resolver
        self._tls = tls
        self._headers = {"User-Agent": user_agent, "Accept-Language": "en-US,en;q=0.8"}
        self._session: aiohttp.ClientSession | None = None

    async def __aenter__(self) -> Client:
        tls = self._tls or tls_context()
        # limit=0: our own semaphore does the queueing, so that time spent
        # waiting for a turn never counts against a server's timeout.
        if self.proxy:
            from aiohttp_socks import ProxyConnector

            # rdns: the proxy resolves names, so no DNS query leaves this machine
            connector = ProxyConnector.from_url(self.proxy, rdns=True, ssl=tls, limit=0)
        else:
            connector = aiohttp.TCPConnector(
                ssl=tls, limit=0, ttl_dns_cache=300, resolver=self._resolver or ThreadResolver()
            )
        self._session = aiohttp.ClientSession(
            connector=connector,
            headers=self._headers,
            cookie_jar=aiohttp.DummyCookieJar(),
            timeout=aiohttp.ClientTimeout(
                total=self.timeout, sock_connect=min(self.timeout, max(4.0, self.timeout * 0.6))
            ),
        )
        return self

    async def __aexit__(self, *_: object) -> None:
        if self._session:
            await self._session.close()

    async def get(
        self,
        url: str,
        params: dict[str, str] | None = None,
        accept: str = "application/json",
        max_body: int = MAX_BODY,
    ) -> Reply:
        """GET a URL. Always returns a Reply; problems end up in Reply.error."""
        assert self._session, "use 'async with Client()'"
        async with self._slots:
            for attempt in (1, 2):
                self.requests += 1
                try:
                    async with self._session.get(
                        url, params=params, headers={"Accept": accept}, max_redirects=5
                    ) as response:
                        body = bytearray()
                        async for chunk in response.content.iter_chunked(65536):
                            body += chunk
                            if len(body) > max_body:
                                return Reply(url, error="answer too large")
                        return Reply(url, response.status, bytes(body), "", response.content_type, str(response.url))
                except (aiohttp.ServerDisconnectedError, aiohttp.ClientConnectionResetError) as exc:
                    if attempt == 2:  # a dropped connection deserves one more try
                        return Reply(url, error=explain(exc))
                except asyncio.CancelledError:
                    raise
                except Exception as exc:  # any other failure is one server's problem, not ours
                    return Reply(url, error=explain(exc))
        raise AssertionError("unreachable")
