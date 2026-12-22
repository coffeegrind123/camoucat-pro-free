r"""
A context's font list replaces the launch's, on the names a page asks for.

A context presents its own identity, so its list alone decides which fonts its
pages find. MaskedFontListBlocks (font-hijacker.patch) held a context's lookup
to the launch's list as well, so a context lost every font it claims and the
launch does not: a page could read a list no device has. It showed when the
check moved to the name the page asked for: a macOS context in a Windows
launch whose list has no Helvetica lost Helvetica.

The launch lists a few fonts; the contexts draw a whole recorded Windows list.

    control    the launch's page does not find the extra fonts, and finds its own
    replaces   a Windows context finds every one of them, an alias (Helvetica ->
               Arial) included
    holds      a name neither lists stays missing in the context

    python browser/tests/playwright/patches/context-font-list-replaces.py
"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import launch_kwargs  # noqa: E402

LAUNCH = ["Arial", "Courier New", "Segoe UI", "Times New Roman"]
# In every recorded Windows list, and with metrics unlike the fallbacks'.
EXTRA = ["Comic Sans MS", "Consolas", "Georgia", "Impact", "Verdana"]
ALIAS = "Helvetica"
ABSENT = "Camoucat Absent Family"

FOUND = """(names) => {
  const c = document.createElement('canvas').getContext('2d');
  const width = font => { c.font = font; return c.measureText('mmmmmmmmmmlliWQ@&0123').width; };
  const bases = ['monospace', 'serif', 'sans-serif'];
  return names.filter(n => bases.some(b => width(`72px "${n}", ${b}`) !== width(`72px ${b}`)));
}"""


async def main() -> int:
    from camoucat.async_api import AsyncCamoucat, AsyncNewContext

    failures = []
    names = [*LAUNCH, *EXTRA, ALIAS, ABSENT]
    async with AsyncCamoucat(**launch_kwargs(os="windows", fonts=LAUNCH, i_know_what_im_doing=True)) as browser:
        page = await browser.new_page()
        await page.goto("about:blank")
        launch = set(await page.evaluate(FOUND, names))
        # The recorded lists without Helvetica are 3% of draws: take one that has it.
        from camoucat.fingerprints import generate_context_fingerprint
        for _ in range(20):
            drawn = generate_context_fingerprint(os="windows", ff_version=browser.version.split(".")[0])
            if ALIAS in (drawn["config"].get("fonts") or []):
                break
        context = await browser.new_context(no_viewport=True)
        await context.add_init_script(drawn["init_script"])
        page = await context.new_page()
        await page.goto("about:blank")
        found = set(await page.evaluate(FOUND, names))
    print(f"  launch  {sorted(launch)}\n  context {sorted(found)}")
    if not set(LAUNCH) - {"Arial", "Times New Roman", "Courier New"} <= launch or set(EXTRA) & launch:
        failures.append("the launch's page does not match its own list, so the contexts prove nothing")
    missing = [n for n in [*EXTRA, ALIAS] if n not in found]
    if missing:
        failures.append(f"the context lists {missing} and its page does not find them")
    if ABSENT in found:
        failures.append("a name no list holds is found")
    for failure in failures:
        print(f"FAIL: {failure}")
    if failures:
        return 1
    print("PASS: a context finds the fonts its own list names, whatever the launch lists")
    return 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
