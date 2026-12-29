"""
Verify the proxy headers of a request that a route resumed.

Interception rebuilds a request's channel. Necko sets the new channel's proxy
headers when it connects, as for any other request. A route that overrode the
headers dropped them again, so a request that had to log in to the proxy never
got through.

What PASS means, with an HTTP proxy that wants a login, on the launch and on
the context, when the route continues the request with and without headers:
    * the first request is answered 407 once and then loads;
    * no later request is answered 407, for http and https sites;
    * the proxy gets a resumed request's headers in the order of one that was
      not intercepted;
and without a proxy:
    * a Proxy-Authorization the client set is sent, and is in request.headers.

    python browser/tests/playwright/patches/intercepted-request-headers.py
"""

import asyncio
import base64
import re
import ssl
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import resolve_binary  # noqa: E402

HOST = "site.test"
USER, PASSWORD = "proxy-user", "proxy-password"
LOGIN = "Basic " + base64.b64encode(f"{USER}:{PASSWORD}".encode()).decode()
OWN = "Basic " + base64.b64encode(b"client:own").decode()
HEADER = "proxy-authorization"
EXTRA = {"x-client": "1"}


def fields(head: str) -> list:
    return [tuple(line.split(": ", 1)) for line in head.split("\r\n")[1:] if ": " in line]


def values(head: str) -> list:
    return [value for name, value in fields(head) if name.lower() == HEADER]


def order(heads: list) -> set:
    """The header orders seen, less the route's own header. As a set: a
    navigation can open a second tunnel ahead of its request. In lower case, as
    Playwright gives a route the names."""
    names = [[name.lower() for name, _ in fields(head)] for head in heads]
    return {" ".join(name for name in each if name not in EXTRA) for each in names}


async def read_head(reader) -> str:
    return (await reader.readuntil(b"\r\n\r\n")).decode("latin1")


async def pipe(reader, writer) -> None:
    try:
        while data := await reader.read(65536):
            writer.write(data)
            await writer.drain()
    except (ConnectionError, ssl.SSLError):
        pass
    finally:
        writer.close()


class Servers:
    """A site over http and https, and the proxy to it. Every connection is
    used once, so each request to the https site has its own CONNECT."""

    def __init__(self, tls) -> None:
        self.tls = tls
        self.arrived = []  # request heads at the site
        self.asked = []  # request heads at the proxy
        self.port = {}
        self.servers = []

    async def start(self) -> None:
        for name, serve, tls in (("proxy", self.proxy, None), ("http", self.site, None), ("https", self.site, self.tls)):
            server = await asyncio.start_server(serve, "127.0.0.1", 0, ssl=tls)
            self.port[name] = server.sockets[0].getsockname()[1]
            self.servers.append(server)

    def close(self) -> None:
        for server in self.servers:
            server.close()

    async def site(self, reader, writer) -> None:
        try:
            self.arrived.append(await read_head(reader))
            body = b"<!doctype html><title>ok</title>"
            writer.write(b"HTTP/1.1 200 OK\r\nContent-Type: text/html\r\nCache-Control: no-store\r\n"
                         b"Connection: close\r\nContent-Length: %d\r\n\r\n%s" % (len(body), body))
            await writer.drain()
        except (asyncio.IncompleteReadError, ConnectionError, ssl.SSLError):
            pass
        finally:
            writer.close()

    async def proxy(self, reader, writer) -> None:
        try:
            while True:
                head = await read_head(reader)
                self.asked.append(head)
                if values(head)[:1] == [LOGIN]:
                    break
                writer.write(b"HTTP/1.1 407 Proxy Authentication Required\r\n"
                             b'Proxy-Authenticate: Basic realm="proxy"\r\nContent-Length: 0\r\n\r\n')
            method, target, _ = head.split("\r\n")[0].split(" ")
            port, path = re.search(r":(\d+)(/.*)?$", target).groups()
            upstream = await asyncio.open_connection("127.0.0.1", int(port))
            if method == "CONNECT":
                writer.write(b"HTTP/1.1 200 OK\r\n\r\n")
            else:
                kept = "".join(f"{name}: {value}\r\n" for name, value in fields(head) if name.lower() != HEADER)
                upstream[1].write(f"{method} {path} HTTP/1.1\r\n{kept}\r\n".encode("latin1"))
            await asyncio.gather(pipe(reader, upstream[1]), pipe(upstream[0], writer))
        except (asyncio.IncompleteReadError, ConnectionError):
            pass
        finally:
            writer.close()


def launch(**options):
    from camoucat.async_api import AsyncCamoucat

    return AsyncCamoucat(headless=True, executable_path=str(resolve_binary()), geoip=False,
                         i_know_what_im_doing=True, os="linux", **options)


async def visit(context, url: str, handler=None) -> bool:
    """Whether `url` loads in a new page, with `handler` as its route."""
    from playwright.async_api import Error

    page = await context.new_page()
    try:
        if handler:
            await page.route("**/case", handler)
        response = await page.goto(url)
        return bool(response) and response.status == 200
    except Error:
        return False
    finally:
        await page.close()


async def resume(route) -> None:
    await route.continue_()


async def resume_with_headers(route) -> None:
    await route.continue_(headers={**route.request.headers, **EXTRA})


async def behind_proxy(servers, where: str, resuming) -> list:
    """(what, whether it held, what was seen) with the proxy on `where`."""
    proxy = {"proxy": {"server": f"http://127.0.0.1:{servers.port['proxy']}", "username": USER, "password": PASSWORD}}
    checks = []

    def seen_since(asked: int) -> list:
        return [head for head in servers.asked[asked:] if "favicon" not in head.split("\r\n")[0]]

    async with launch(**(proxy if where == "launch" else {})) as browser:
        context = await browser.new_context(ignore_https_errors=True, **(proxy if where == "context" else {}))
        asked = len(servers.asked)
        loaded = await visit(context, f"http://{HOST}:{servers.port['http']}/case", resuming)
        sent = ["login" if values(head) == [LOGIN] else "none" for head in seen_since(asked)]
        checks.append(("the first request is answered 407 once, then loads",
                       loaded and sent == ["none", "login"], f"loaded={loaded}, {sent}"))
        await visit(context, f"http://{HOST}:{servers.port['http']}/again")
        for scheme in ("http", "https"):
            url = f"{scheme}://{HOST}:{servers.port[scheme]}/case"
            orders = []
            for what, handler in (("not intercepted", None), ("resumed", resuming)):
                asked, arrived = len(servers.asked), len(servers.arrived)
                loaded = await visit(context, url, handler)
                heads = seen_since(asked)
                again = sum(values(head) != [LOGIN] for head in heads)
                checks.append((f"{scheme}, {what}: loads without another 407",
                               loaded and heads and not again, f"loaded={loaded}, {again} of {len(heads)}"))
                site = [head for head in servers.arrived[arrived:] if "favicon" not in head.split("\r\n")[0]]
                orders.append((order(heads), order(site)))
            checks.append((f"{scheme}: header order as when not intercepted", orders[0] == orders[1],
                           "same" if orders[0] == orders[1] else orders))
    return checks


async def client_header(servers) -> list:
    """The same for a Proxy-Authorization of the client's, with no proxy."""
    checks, reported = [], []

    async def report(route):
        reported.append(route.request.headers.get(HEADER))
        await resume_with_headers(route)

    async with launch() as browser:
        context = await browser.new_context(extra_http_headers={"Proxy-Authorization": OWN})
        url = f"http://localhost:{servers.port['http']}/case"
        for what, handler in (("not intercepted", None), ("resumed", resume), ("resumed with headers", report)):
            arrived = len(servers.arrived)
            await visit(context, url, handler)
            seen = [values(head) for head in servers.arrived[arrived:] if "favicon" not in head.split("\r\n")[0]]
            checks.append((f"{what}: the client's header is sent", seen == [[OWN]], seen))
        checks.append(("the client's header is in request.headers", reported == [OWN], reported))
    return checks


async def main() -> int:
    passed = True

    def report(title: str, checks: list) -> None:
        nonlocal passed
        print(title)
        for what, held, seen in checks:
            print(f"  {'PASS' if held else 'FAIL'} {what}: {seen}")
            passed &= bool(held)

    with tempfile.TemporaryDirectory() as tmp:
        cert, key = f"{tmp}/cert.pem", f"{tmp}/key.pem"
        subprocess.run(["openssl", "req", "-x509", "-newkey", "rsa:2048", "-nodes", "-keyout", key, "-out", cert,
                        "-days", "2", "-subj", "/CN=site", "-addext", f"subjectAltName=DNS:{HOST}"],
                       check=True, capture_output=True)
        tls = ssl.SSLContext(ssl.PROTOCOL_TLS_SERVER)
        tls.load_cert_chain(cert, key)
        servers = Servers(tls)
        await servers.start()
        try:
            for where in ("launch", "context"):
                for title, resuming in (("continue_()", resume), ("continue_(headers)", resume_with_headers)):
                    report(f"proxy on the {where}, {title}", await behind_proxy(servers, where, resuming))
            report("no proxy", await client_header(servers))
        finally:
            servers.close()
    print("PASS" if passed else "FAIL")
    return 0 if passed else 1


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
