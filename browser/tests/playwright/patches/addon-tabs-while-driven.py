r"""
A page is driven as usual while an add-on opens tabs (allow_addon_new_tab=True).

An add-on that opened a tab in a window the driver had just asked for made
new_page() fail: "Unexpected number of tabs in the new window". One that opened
its tab in front of a page between a click's tab switch and its dispatch took
the click.

A fixture add-on opens a tab in the front window every 500 ms and closes it
soon after, while the driver clicks one page and opens others:

  - every click reaches the page, and returns within 3 s;
  - every new_page() is a page of its own.

Firefox takes a while to bring a busy page back to the front, and the page gets
no mouse input until it has. A click that did not wait for it was lost after
5 s. The add-on opens tabs in bursts, every 40 ms, over a page that is busy:

  - every click reaches the page, and returns within 3 s.

Firefox can show the add-on's page for an instant after the driven tab counts as
in front again. A press or a release sent just then went to the add-on's page,
about one click in 500 with a new tab every 120 ms. The add-on's page reports
every mouse event it gets:

  - it gets none.

runtime.openOptionsPage() has its own way to a tab: into a window that is still
starting, and into the selected tab when that is blank. The first left
new_page() waiting for good, the second replaced the page it had just returned.
A second add-on opens its options page over and over, as a tab of its own and
inside about:addons:

  - every new_page() returns within 10 s, stays blank, and then loads;
  - an options page still opens after windows were closed as they started.

Every call made while a window started, or while the page itself loaded, opened
one more tab. On a slow machine that kept the next window from starting, and
new_page() with it, until hundreds were open. The second add-on also asks 50
times at once:

  - it gets one options page.

The about:addons of a window that is closing still answers when Firefox looks
for an open one, and is then used: the call opens nothing. The last add-on asks
as such a window closes, in front or behind another:

  - its next call opens the options page.

    python browser/tests/playwright/patches/addon-tabs-while-driven.py
"""

import asyncio
import contextlib
import http.server
import json
import sys
import tempfile
import threading
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import Marionette, free_port, marionette_args, marionette_env, resolve_binary  # noqa: E402

CLICKS, BUSY_CLICKS, FAST_CLICKS, PAGES = 300, 15, 100, 25
SLOWEST_S = 3
OPTIONS_PAGES = 40
CALLS = 50
STARTING = 12
MIN_TABS = 10  # with fewer than this from the add-on a check says nothing
NEW_PAGE_S = 10
START_S = 5  # the add-on's first tab, after the page to click is there
MANIFEST = {
    "manifest_version": 2,
    "name": "Tab opener",
    "version": "1",
    "browser_specific_settings": {"gecko": {"id": "tab-opener@camoucat.test"}},
    "permissions": ["tabs"],
    "background": {"scripts": ["background.js"]},
}
BACKGROUND = """setTimeout(() => setInterval(() => browser.tabs.create({url: 'tab.html', active: true})
  .then(tab => {
    fetch('%s' + 'opened').catch(() => {});
    setTimeout(() => browser.tabs.remove(tab.id).catch(() => {}), 300);
  }, () => {}), 500), %d);"""
# A new tab in front every 150 ms, without a pause.
STEADY = """setTimeout(() => setInterval(() => browser.tabs.create({url: 'tab.html', active: true})
  .then(tab => {
    fetch('%s' + 'opened').catch(() => {});
    setTimeout(() => browser.tabs.remove(tab.id).catch(() => {}), 300);
  }, () => {}), 150), %d);"""
# A new tab in front every 120 ms, gone half that time later.
FAST = STEADY.replace("), 300)", "), 60)").replace("), 150)", "), 120)")
BURSTS = """let n = 0;
const open = () => browser.tabs.create({url: 'tab.html', active: !!(++n %% 2)})
  .then(tab => {
    fetch('%s' + 'opened').catch(() => {});
    setTimeout(() => browser.tabs.remove(tab.id).catch(() => {}), n * 37 %% 300);
  }, () => {});
const burst = left => { open(); setTimeout(() => burst(left > 1 ? left - 1 : 20), left > 1 ? 40 : 1000); };
setTimeout(() => burst(20), %d);"""
OPTIONS_BACKGROUND = """const shut = async () => {
  const tabs = (await browser.tabs.query({})).filter(tab => /options.html|about:addons/.test(tab.url));
  if (tabs.length) fetch('%s' + 'opened').catch(() => {});
  setTimeout(() => browser.tabs.remove(tabs.map(tab => tab.id)).catch(() => {}), 100);
};
setTimeout(() => setInterval(() => browser.runtime.openOptionsPage().then(shut, () => {}), 60), 3000);"""
AT_ONCE = """setTimeout(async () => {
  await Promise.race([Promise.all(Array.from({length: %d}, () => browser.runtime.openOptionsPage())),
                      new Promise(done => setTimeout(done, 5000))]);
  await new Promise(done => setTimeout(done, 2000));
  const tabs = (await browser.tabs.query({})).filter(tab => /options.html|about:addons/.test(tab.url));
  fetch('%s' + 'tabs?' + tabs.length).catch(() => {});
}, 3000);"""
# Asks in the same turn of the event loop as the window closes. Returns whether
# a call after that opens the page.
AS_A_WINDOW_CLOSES = """
const {ExtensionParent} = ChromeUtils.importESModule('resource://gre/modules/ExtensionParent.sys.mjs');
const {setTimeout} = ChromeUtils.importESModule('resource://gre/modules/Timer.sys.mjs');
const extension = WebExtensionPolicy.getByID('tab-opener@camoucat.test').extension;
const url = %r === 'tab' ? extension.optionsPageProperties.page : 'about:addons';
const openOptionsPage = () => ExtensionParent.apiManager.global.openOptionsPage(extension).catch(() => {});
const shown = win => win.gBrowser?.browsers.some(browser => browser.currentURI.spec === url);
const answers = () => {
  let answered = false;
  const observer = () => { answered = true; };
  Services.obs.addObserver(observer, 'EM-pong');
  Services.obs.notifyObservers(null, 'EM-ping');
  Services.obs.removeObserver(observer, 'EM-pong');
  return answered;
};
const until = async done => {
  for (const end = Date.now() + %d * 1000; !done() && Date.now() < end;) await new Promise(next => setTimeout(next, 20));
  return !!done();
};
return (async () => {
  const front = Services.wm.getMostRecentWindow('navigator:browser');
  const closing = front.OpenBrowserWindow();
  if (!await until(() => closing.gBrowserInit?.delayedStartupFinished)) return 'the window did not start';
  closing.gBrowser.selectedTab = closing.gBrowser.addTrustedTab(url);
  if (!await until(() => url === 'about:addons' ? answers() : shown(closing))) return 'the page did not load';
  if (%s) front.focus();
  const top = %s ? front : closing;
  if (!await until(() => Services.wm.getMostRecentWindow('navigator:browser') === top)) return 'the wrong window is in front';
  // With its last tab, as the add-on closes it: the page outlives this turn.
  while (closing.gBrowser.tabs.length > 1) closing.gBrowser.removeTab(closing.gBrowser.tabs[0]);
  closing.gBrowser.removeTab(closing.gBrowser.selectedTab);
  if (!closing.closed || url === 'about:addons' && !answers()) return 'the window is not just closing';
  openOptionsPage();
  await until(() => shown(front));
  openOptionsPage();
  return await until(() => shown(front)) ? '' : 'no options page opens any more';
})();"""
PAGE = b"""<!doctype html><title>page</title><body style="margin:0;height:900px"><script>
document.documentElement.dataset.clicks = 0;
addEventListener('click', () => document.documentElement.dataset.clicks++, true);
if (location.pathname === '/busy')
  setInterval(() => { const start = performance.now(); while (performance.now() - start < 120); }, 200);</script>"""


class Handler(http.server.BaseHTTPRequestHandler):
    opened = 0  # tabs the add-on opened
    stolen = []  # mouse events its page got
    tabs = None  # options pages it got for its calls at once

    def do_GET(self):
        Handler.opened += self.path == "/opened"
        if self.path.startswith("/got?"):
            Handler.stolen.append(self.path.split("?")[1])
        if self.path.startswith("/tabs?"):
            Handler.tabs = int(self.path.split("?")[1])
        self.send_response(200)
        self.send_header("Content-Type", "text/html")
        self.send_header("Content-Length", str(len(PAGE)))
        self.end_headers()
        with contextlib.suppress(ConnectionError):  # a tab closed as it loads
            self.wfile.write(PAGE)

    def log_message(self, *args):
        pass


TAB = """for (const type of ['mousemove', 'mousedown', 'mouseup', 'click', 'wheel'])
  addEventListener(type, event => { fetch('%sgot?' + type + ',' + event.clientX).catch(() => {}); }, true);"""


def add_on(root: Path, background: str, url: str = "", **manifest) -> None:
    root.joinpath("manifest.json").write_text(json.dumps({**MANIFEST, **manifest}))
    root.joinpath("background.js").write_text(background)
    root.joinpath("tab.js").write_text(TAB % url if url else "")
    for name in ("tab", "options"):
        root.joinpath(f"{name}.html").write_text(
            f"<!doctype html><title>{name}</title>" + "<body><script src=tab.js></script>" * (name == "tab"))


async def click(browser, url: str, clicks: int) -> tuple:
    """How many times a page was clicked, and what went wrong."""
    page, lost = await browser.new_page(), []
    await page.goto(url)
    await asyncio.sleep(START_S + 1)
    for i in range(clicks):
        start = time.monotonic()
        try:
            await asyncio.wait_for(page.mouse.click(100 + i, 100), 40)
        except Exception as e:
            lost.append(f"click {i}: {type(e).__name__} {e}".split("\n")[0])
            break
        took = time.monotonic() - start
        deadline = time.monotonic() + 1
        while (got := int(await page.evaluate("() => document.documentElement.dataset.clicks"))) == 0:
            if time.monotonic() > deadline:
                break
            await asyncio.sleep(0.02)
        await page.evaluate("() => { document.documentElement.dataset.clicks = 0; }")
        if got != 1 or took > SLOWEST_S:
            lost.append(f"click {i}: {got} arrived, {took:.1f} s")
        await asyncio.sleep(0.03)
        if len(lost) == 3:  # a lost click can take 15 s
            break
    return i + 1, lost


async def clicks_beside(browser, url: str, clicks: int) -> tuple:
    """click(), which says nothing if the add-on opened too few tabs."""
    Handler.opened, Handler.stolen = 0, []
    clicked, lost = await click(browser, url, clicks)
    if Handler.stolen:
        lost.append(f"the add-on's page got {Handler.stolen[:5]}")
    if Handler.opened < MIN_TABS:
        lost.append(f"the add-on opened only {Handler.opened} tabs")
    return clicked, lost


async def clicks_with(background: str, url: str, path: str, clicks: int) -> tuple:
    from camoucat.async_api import AsyncCamoucat

    with tempfile.TemporaryDirectory() as addon:
        add_on(Path(addon), background % (url, START_S * 1000), url, permissions=["tabs", "<all_urls>"])
        async with AsyncCamoucat(headless=True, os="linux", executable_path=str(resolve_binary()), geoip=False,
                                 addons=[addon], allow_addon_new_tab=True, i_know_what_im_doing=True) as browser:
            return await clicks_beside(browser, url + path, clicks)


async def at_once(url: str, in_tab: bool) -> list:
    """What went wrong with an add-on's calls for its options page, all at once."""
    from camoucat.async_api import AsyncCamoucat

    Handler.tabs = None
    with tempfile.TemporaryDirectory() as addon:
        add_on(Path(addon), AT_ONCE % (CALLS, url), permissions=["tabs", "<all_urls>"],
               options_ui={"page": "options.html", "open_in_tab": in_tab})
        async with AsyncCamoucat(headless=True, os="linux", executable_path=str(resolve_binary()), geoip=False,
                                 addons=[addon], allow_addon_new_tab=True, i_know_what_im_doing=True) as browser:
            await browser.new_page()
            deadline = time.monotonic() + 60
            while Handler.tabs is None and time.monotonic() < deadline:
                await asyncio.sleep(0.1)
    return [] if Handler.tabs == 1 else [f"{CALLS} calls opened {Handler.tabs}"]


async def as_a_window_closes(in_tab: bool, behind: bool) -> list:
    """What went wrong with a call made as a window with the options page closes."""
    from camoucat.async_api import AsyncCamoucat

    def ask(port: int) -> str:
        marionette = Marionette(port)
        try:
            return marionette.js(AS_A_WINDOW_CLOSES % (
                "tab" if in_tab else "about:addons", NEW_PAGE_S, *[json.dumps(behind)] * 2))
        finally:
            marionette.close()

    port = free_port()
    with tempfile.TemporaryDirectory() as addon:
        add_on(Path(addon), "", options_ui={"page": "options.html", "open_in_tab": in_tab})
        async with AsyncCamoucat(headless=True, os="linux", executable_path=str(resolve_binary()), geoip=False,
                                 addons=[addon], allow_addon_new_tab=True, i_know_what_im_doing=True,
                                 args=marionette_args(), env=marionette_env(),
                                 firefox_user_prefs={"marionette.port": port}) as browser:
            await browser.new_page()
            said = await asyncio.to_thread(ask, port)
    return [said] if said else []


async def beside_options(url: str, in_tab: bool) -> list:
    """What went wrong with pages opened while an add-on opens its options page."""
    from camoucat.async_api import AsyncCamoucat

    wrong, Handler.opened = [], 0
    with tempfile.TemporaryDirectory() as addon:
        add_on(Path(addon), OPTIONS_BACKGROUND % url, permissions=["tabs", "<all_urls>"],
               options_ui={"page": "options.html", "open_in_tab": in_tab})
        async with AsyncCamoucat(headless=True, os="linux", executable_path=str(resolve_binary()), geoip=False,
                                 addons=[addon], allow_addon_new_tab=True, i_know_what_im_doing=True) as browser:
            await browser.new_page()
            deadline = time.monotonic() + 30
            while not Handler.opened and time.monotonic() < deadline:
                await asyncio.sleep(0.1)
            for i in range(OPTIONS_PAGES):
                context = await browser.new_context()
                try:
                    page = await asyncio.wait_for(context.new_page(), NEW_PAGE_S)
                    await asyncio.sleep(0.3)
                    if page.is_closed() or page.url != "about:blank":
                        wrong.append(f"page {i}: closed" if page.is_closed() else f"page {i}: became {page.url}")
                    else:
                        await page.goto(url)
                except asyncio.TimeoutError:
                    wrong.append(f"page {i}: not open after {NEW_PAGE_S} s")
                except Exception as e:
                    wrong.append(f"page {i}: {e}".split("\n")[0])
                await context.close()
                if len(wrong) == 3:
                    break
            opened = Handler.opened
            for i in range(STARTING):
                context = await browser.new_context()
                opening = asyncio.ensure_future(context.new_page())
                await asyncio.sleep(i * 0.03)
                await context.close()
                # Its page is gone, whatever the call says of it.
                await asyncio.wait([opening], timeout=1)
                if not opening.cancel():
                    opening.exception()
            before, deadline = Handler.opened, time.monotonic() + NEW_PAGE_S
            while Handler.opened == before and time.monotonic() < deadline:
                await asyncio.sleep(0.1)
            if Handler.opened == before:
                wrong.append("no options page opens after windows closed as they started")
    if opened < MIN_TABS:
        wrong.append(f"the options page opened only {opened} times")
    return wrong


async def main() -> int:
    from camoucat.async_api import AsyncCamoucat

    server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), Handler)
    server.daemon_threads = True
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/"
    checks = []
    with tempfile.TemporaryDirectory() as addon:
        add_on(Path(addon), BACKGROUND % (url, START_S * 1000), url, permissions=["tabs", "<all_urls>"])
        async with AsyncCamoucat(headless=True, os="linux", executable_path=str(resolve_binary()), geoip=False,
                                 addons=[addon], allow_addon_new_tab=True, i_know_what_im_doing=True) as browser:
            clicked, lost = await clicks_beside(browser, url, CLICKS)
            checks.append((f"a click reaches the page, {clicked - len(lost)} of {clicked}", lost))

            refused, Handler.opened = [], 0
            for _ in range(PAGES):
                context = await browser.new_context()
                try:
                    page = await context.new_page()
                    await page.goto(url)
                    if await page.title() != "page":
                        refused.append(f"the page is {page.url}")
                except Exception as e:
                    refused.append(str(e).split("\n")[0])
                await context.close()
            # new_page() is quick, and the add-on opens two tabs a second.
            if not Handler.opened:
                refused.append("the add-on opened no tab")
            checks.append((f"new_page() works, {PAGES - len(refused)} of {PAGES}", refused))
    for background, page, clicks, what in (
            (BURSTS, "busy", BUSY_CLICKS, "a busy page under bursts of tabs"),
            (STEADY, "busy", BUSY_CLICKS, "a busy page while tabs open without a pause"),
            (FAST, "", FAST_CLICKS, "the page and not a tab that is gone at once")):
        clicked, lost = await clicks_with(background, url, page, clicks)
        checks.append((f"a click reaches {what}, {clicked - len(lost)} of {clicked}", lost))
    for in_tab in (True, False):
        wrong = await beside_options(url, in_tab)
        checks.append((f"new_page() works beside an options page {'in a tab' if in_tab else 'in about:addons'}", wrong))
        wrong = await at_once(url, in_tab)
        checks.append((f"{CALLS} calls at once open one options page {'in a tab' if in_tab else 'in about:addons'}", wrong))
        for behind in (False, True):
            wrong = await as_a_window_closes(in_tab, behind)
            checks.append((f"an options page {'in a tab' if in_tab else 'in about:addons'} opens after a window with it closed, "
                           f"{'behind another' if behind else 'in front'}", wrong))
    for what, wrong in checks:
        print(f"  {'FAIL' if wrong else 'PASS'}  {what}" + (f": {wrong[:3]}" if wrong else ""))
    failed = sum(bool(wrong) for _, wrong in checks)
    print(f"{len(checks) - failed}/{len(checks)} checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
