r"""
A drawn identity's window fits the screen it claims, on every OS, headless.

No real window reaches past the screen's available area, except the one way
stock Windows does: a maximized window's resize borders hang off the work
area's edges (at 1x it sits at -8,-8 and is 16 px wider and taller; at 1.25x
the borders are 7 px), as camoucore's recorded frame for that scale says. Headless draws the
window frame itself now (window-frame-headless.patch): GNOME's for a Linux
identity, while the launcher sizes the window from its own recorded chrome. A
frame the launcher did not count would make outerWidth exceed availWidth, which
a page reads in one line.

Several fresh launches per OS, each a new drawn identity:

    fits      outerWidth <= availWidth and outerHeight <= availHeight
    windows   or exactly the maximized form for the display scale: at the
              work area's origin less the left and top borders, the work
              area plus the borders in size

    python browser/tests/playwright/patches/window-fits-screen.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import launch_kwargs  # noqa: E402

LAUNCHES = 6
READ = """() => ({outer: [outerWidth, outerHeight], inner: [innerWidth, innerHeight],
  avail: [screen.availWidth, screen.availHeight], at: [screenX, screenY],
  origin: [screen.availLeft, screen.availTop], dpr: devicePixelRatio})"""


def maximized_windows(got: dict) -> bool:
    from camoucat.fingerprints import WINDOW_FRAME

    table = WINDOW_FRAME["win"]
    frame = table[min(table, key=lambda scale: abs(float(scale) - got["dpr"]))]
    (ow, oh), (aw, ah), (x, y), (left, top) = got["outer"], got["avail"], got["at"], got["origin"]
    return (x, y) == (left - frame["left"], top - frame["borderTop"]) and (ow, oh) == (
        aw + frame["left"] + frame["right"],
        ah + frame["borderTop"] + frame["bottom"],
    )


def main() -> int:
    from camoucat.sync_api import Camoucat

    failures = []
    for os_name in ("linux", "windows", "macos"):
        for _ in range(LAUNCHES):
            with Camoucat(**launch_kwargs(os=os_name, headless=True, i_know_what_im_doing=True)) as browser:
                page = browser.new_page()
                page.goto("about:blank")
                got = page.evaluate(READ)
            (ow, oh), (aw, ah) = got["outer"], got["avail"]
            fits = ow <= aw and oh <= ah
            ok = fits or (os_name == "windows" and maximized_windows(got))
            print(f"  {os_name:7} {got}{'' if ok else '  <- past the screen'}")
            if not ok:
                failures.append(f"{os_name}: window {ow}x{oh} at {got['at']} in an available {aw}x{ah}")
    print()
    for failure in failures:
        print(f"FAIL: {failure}")
    if failures:
        return 1
    print(f"PASS: every window fits its claimed screen ({LAUNCHES} launches per OS).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
