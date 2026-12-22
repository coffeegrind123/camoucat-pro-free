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

Then recorded Windows devices at 175%, where a page reads two scales: screen and
inner sizes divide device pixels by 60/34 (devicePixelRatio there, a whole number
of app units per device pixel), outer sizes by 1.75. Drawn identities rarely hit
it, and a 3840 px display read screen.width 2194 for 2176 with the window past it:

    recorded  the launch reports the device's screen, avail, outer and inner width
              and position, as recorded
    normal    a window that is not maximized reads outer = (content + 24) / 1.75,
              and its content where the window and its border put it

    python browser/tests/playwright/patches/window-fits-screen.py
"""

import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import launch_kwargs  # noqa: E402

LAUNCHES = 6
SCALE, RATIO = 1.75, 60 / 34
BORDER = 12  # device px a side at 175%
# (screen, avail, maximized outer): 3840x2160, 2880x1800, 1920x1080. Recorded widths and
# screens; a height where the record had its taskbar hidden is worked out the same way.
RECORDED = (
    ((2176, 1224), (2176, 1176), (2208, 1200)),
    ((1632, 1020), (1632, 972), (1659, 994)),
    ((1088, 612), (1088, 564), (1111, 583)),
)
READ = """() => ({outer: [outerWidth, outerHeight], inner: [innerWidth, innerHeight],
  avail: [screen.availWidth, screen.availHeight], at: [screenX, screenY],
  origin: [screen.availLeft, screen.availTop], dpr: devicePixelRatio,
  screen: [screen.width, screen.height], content: [mozInnerScreenX, mozInnerScreenY]})"""


def fingerprint_at_175(screen, avail, outer, at):
    """A drawn Windows identity on that display, as fpgen records one."""
    from camoucat.fingerprints import generate_fingerprint

    fp = generate_fingerprint(os="windows")
    fp["screen"].update(width=screen[0], height=screen[1], availWidth=avail[0], availHeight=avail[1],
                        availLeft=0, availTop=0)
    fp["window"].update(devicePixelRatio=RATIO, outerWidth=outer[0], outerHeight=outer[1],
                        screenX=at[0], screenY=at[1])
    return fp


def read_at_175(screen, avail, outer, at) -> dict:
    from camoucat.sync_api import Camoucat

    fp = fingerprint_at_175(screen, avail, outer, at)
    with Camoucat(**launch_kwargs(os="windows", headless=True, fingerprint=fp,
                                  i_know_what_im_doing=True)) as browser:
        page = browser.new_page(no_viewport=True)
        page.goto("about:blank")
        # The window is held at the identity's size through startup.
        page.wait_for_timeout(1000)
        return page.evaluate(READ)


def check_175() -> list:
    failures = []
    for screen, avail, outer in RECORDED:
        got = read_at_175(screen, avail, outer, (-7, -7))
        want = {"screen": list(screen), "avail": list(avail), "outer": list(outer), "at": [-7, -7]}
        wrong = {key: (got[key], value) for key, value in want.items() if got[key] != value}
        if got["inner"][0] != avail[0]:
            wrong["innerWidth"] = (got["inner"][0], avail[0])
        if abs(got["dpr"] - RATIO) > 1e-6:
            wrong["devicePixelRatio"] = (got["dpr"], RATIO)
        print(f"  175%    {got}{f'  <- (got, want) {wrong}' if wrong else ''}")
        if wrong:
            failures.append(f"recorded {screen[0]}x{screen[1]} at 175%: (got, want) {wrong}")

    at = (400, 100)
    got = read_at_175(*RECORDED[0][:2], (1400, 900), at)
    # The content is whole device pixels; innerWidth is one of the two or so it rounds to.
    content = [n for n in range(int(got["inner"][0] * RATIO) - 2, int(got["inner"][0] * RATIO) + 3)
               if round(n / RATIO) == got["inner"][0]]
    left = (at[0] * SCALE + BORDER) / RATIO
    ok = (
        got["outer"] == [1400, 900]
        and got["at"] == list(at)
        and any(round((n + 2 * BORDER) / SCALE) == got["outer"][0] for n in content)
        and abs(got["content"][0] - left) <= 1
    )
    print(f"  normal  {got}{'' if ok else f'  <- wants outer 1400x900 at {at}, content at x {left:.1f}'}")
    if not ok:
        failures.append(f"normal window at 175%: {got}, wants outer 1400x900 at {at}, content at x {left:.1f}")
    return failures


def maximized_windows(got: dict) -> bool:
    if abs(got["dpr"] - RATIO) < 1e-6:
        # No fixed frame there: the borders go on in device pixels.
        borders = [(o * SCALE) - (a * RATIO) for o, a in zip(got["outer"], got["avail"])]
        return got["at"] == [n - 7 for n in got["origin"]] and all(abs(b - 2 * BORDER) < 2 for b in borders)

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

    failures = check_175()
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
    print(f"PASS: every window fits its claimed screen ({LAUNCHES} launches per OS), at 175% as recorded.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
