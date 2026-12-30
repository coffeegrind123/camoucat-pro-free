r"""
A page that closes during a click does not hold up the input of other pages.

Juggler gives every input command a turn on one chain for the whole browser
(`activateAndRun()`, additions/juggler/TargetRegistry.js). A command of a page
that had closed kept its turn: it waited for a tab that could no longer come to
the front until the 30 s budget ran out, or 5 s for an answer from the page.
One click is three commands, so a click in another context took up to 120 s.

In a window of three tabs, a click brings a background tab to the front. 0 to
80 ms later that tab, the tab in front, every tab of the window, or the context
is closed. Each time:

  - a click in another context arrives within 3 s;
  - the first click ends within 3 s too, done or refused.

    python browser/tests/playwright/patches/input-after-page-close.py
"""

import asyncio
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import launch_kwargs  # noqa: E402

DELAYS_MS = (0, 0, 3, 10, 20, 40, 80)
SLOWEST_S = 3
GIVE_UP_S = 10  # a hang is reported by then, not after the 30 s budget
PAGE = "<!doctype html><title>t</title><body style='height:900px'>"
LISTEN = """() => {
  document.documentElement.dataset.clicks = 0;
  addEventListener('click', () => document.documentElement.dataset.clicks++, true);
}"""


async def three_tabs(browser) -> tuple:
    context = await browser.new_context()
    tabs = [await context.new_page()]
    for _ in range(2):
        async with context.expect_page() as opened:
            await tabs[0].evaluate("() => { window.open('about:blank', '_blank'); }")
        tabs.append(await opened.value)
    return context, tabs


async def one(browser, other, what: str, delay_ms: int) -> list:
    context, tabs = await three_tabs(browser)
    before = int(await other.evaluate("() => document.documentElement.dataset.clicks"))
    clicking = asyncio.ensure_future(tabs[0].mouse.click(50, 50))
    await asyncio.sleep(delay_ms / 1000)
    start = time.monotonic()
    closing = [asyncio.ensure_future(close()) for close in {
        "its tab": [tabs[0].close],
        "the tab in front": [tabs[2].close],
        "every tab": [tab.close for tab in tabs],
        "its context": [context.close],
    }[what]]
    wrong = []
    try:
        await asyncio.wait_for(other.mouse.click(60, 60), GIVE_UP_S)
        if (took := time.monotonic() - start) > SLOWEST_S:
            wrong.append(f"{delay_ms} ms: the other context's click took {took:.1f} s")
        if int(await other.evaluate("() => document.documentElement.dataset.clicks")) != before + 1:
            wrong.append(f"{delay_ms} ms: the other context's click did not arrive")
    except asyncio.TimeoutError:
        wrong.append(f"{delay_ms} ms: the other context's click is not done after {GIVE_UP_S} s")
    await asyncio.wait([clicking], timeout=max(0.1, start + SLOWEST_S - time.monotonic()))
    if not clicking.done():
        wrong.append(f"{delay_ms} ms: the click itself does not end")
        clicking.cancel()
    elif clicking.exception() and what == "the tab in front":
        wrong.append(f"{delay_ms} ms: the click failed: {clicking.exception()}".split("\n")[0])
    await asyncio.wait(closing, timeout=GIVE_UP_S)
    await asyncio.wait([asyncio.ensure_future(context.close())], timeout=GIVE_UP_S)
    return wrong


async def main() -> int:
    from camoucat.async_api import AsyncCamoucat

    failed = 0
    for what in ("its tab", "the tab in front", "every tab", "its context"):
        # A browser each: what one leaves queued would slow the next.
        async with AsyncCamoucat(**launch_kwargs(humanize=False)) as browser:
            other = await (await browser.new_context()).new_page()
            await other.set_content(PAGE)
            await other.evaluate(LISTEN)
            wrong = []
            for delay_ms in DELAYS_MS:
                wrong += await one(browser, other, what, delay_ms)
                if wrong:
                    break
        failed += bool(wrong)
        print(f"  {'FAIL' if wrong else 'PASS'}  a click cut short by closing {what}" + (f": {wrong}" if wrong else ""), flush=True)
    print(f"{4 - failed}/4 checks passed")
    return 1 if failed else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
