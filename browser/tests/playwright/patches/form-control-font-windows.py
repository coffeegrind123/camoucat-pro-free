r"""
A Windows identity draws its form controls in Tahoma, as stock Windows does.

Firefox asks for the dialog font "MS Shell Dlg 2" to draw a button, input or
select on Windows, and Windows maps that name to Tahoma. The bundle's fonts.conf
maps it too, but font-hijacker.patch checks the name asked for against the font
list first, and recorded lists hold installed families only. Once the list was
checked before the mapping (cg.24), every Windows identity's controls were drawn
in the default font: "Button" at 13.33px measured 36.30 px, where stock Windows
Firefox measures 38.82. The driver now claims the name on every Windows list.

What PASS means: in the launch and in a NewContext() of its own, a button's
label is as wide as the same text in Tahoma. Tahoma has to differ from the
default sans, or the probe proves nothing.

    python browser/tests/playwright/patches/form-control-font-windows.py
"""

import asyncio
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import check, launch_kwargs  # noqa: E402

PROBE = """() => {
  const button = document.body.appendChild(document.createElement('button'));
  const {fontFamily, fontSize} = getComputedStyle(button);
  const width = family => {
    const span = document.body.appendChild(document.createElement('span'));
    span.textContent = 'Button';
    span.style.fontFamily = family;
    span.style.fontSize = fontSize;
    // In app units: a rect's width is right minus left, and where the span
    // starts on the line changes that difference's last float digit.
    return Math.round(span.getBoundingClientRect().width * 60);
  };
  return {family: fontFamily, control: width(fontFamily), tahoma: width('Tahoma'), sans: width('sans-serif')};
}"""


async def main() -> int:
    from camoucat.async_api import AsyncCamoucat, AsyncNewContext

    failures = []
    # canvas_noise: without it a second identity in one browser is refused.
    async with AsyncCamoucat(**launch_kwargs(os="windows", canvas_noise=True, i_know_what_im_doing=True)) as browser:
        for label, context in (("launch", await browser.new_context()),
                               ("context", await AsyncNewContext(browser, os="windows"))):
            page = await context.new_page()
            await page.set_content("<body></body>")
            got = await page.evaluate(PROBE)
            print(f"  {label}: {got}")
            check(failures, f"{label}: the probe tells Tahoma from the default sans", got["tahoma"] != got["sans"], True)
            check(failures, f"{label}: a button's label is drawn in Tahoma", got["control"], got["tahoma"])
    print("FAIL" if failures else "PASS")
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(asyncio.run(main()))
