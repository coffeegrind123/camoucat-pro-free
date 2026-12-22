# Bundled fonts: what ships, what is reported, how to verify

Camoucat ships its own fonts so that font enumeration and text rendering are a
property of the *claimed* OS rather than of the host. There are two halves: a
font bundle (`browser/bundle/fonts/`) and one fontconfig per OS
(`browser/bundle/fontconfig/<os>/fonts.conf`). The data the launcher draws from
(`fonts.json`, `font-lists.json`, `font-bases.json` and `essential-fonts.json`
in the driver's [`camoucore/camoucat/`](https://github.com/coffeegrind123/camoucore/blob/main/python/camoucat/src), in
camoucore) is generated against that bundle and must be regenerated
with it. The marker fonts and Windows 11 marker fonts, in `markerFonts` and
`windows11MarkerFonts` of the driver's `launcher-constants.json`, are
kept by hand and must name fonts the bundle has.

## Getting the bundle

The bundle is **a release asset, not repo content**: 1624 faces, 2.6 GB
extracted. It cannot live in git: GitHub caps a tracked
file at 100 MiB (`Apple Color Emoji.ttc` alone is 183 MiB) and an `.xz` archive
cannot be delta-compressed, so every font update would append another archive
to history forever. Release assets allow 2 GB per file, which fits the
whole bundle with no splitting and no LFS. It is the same trust model the build
already uses for the Firefox source itself.

```
make -C browser fetch-fonts     # download + verify the archive (browser/bundle/fonts-bundle-*.tar.xz)
make -C browser fonts-extract   # ...and unpack it to browser/bundle/fonts/   (gitignored)
make -C browser fonts-check     # verify the archive against the pin; non-zero if absent
make -C browser fonts-clean     # drop the extracted tree
```

`browser/scripts/data/font-bundle.json` pins the tag, asset name, size and **sha256**,
so a given commit expects one exact bundle and a truncated or substituted
download fails loudly instead of silently producing a browser that reports fonts
it cannot draw. `make fonts-extract` stamps the unpacked tree with that sha256
(`browser/bundle/fonts/.bundle-sha256`), so re-running it is free — which is what lets
`package-*` and `stage-fonts` depend on it unconditionally.

This fork hosts its own asset, so a build never depends on another repository
keeping a release.

Publishing a new bundle: rebuild the archive, `python3 browser/scripts/fetch-fonts.py
--write-spec <archive> --tag font-bundle-cfN`, then upload it under that tag.
Font-bundle tags are excluded from `build.yml`, so they do not trigger a browser
build or appear among the browser downloads.

## Layout: each face stored once

A face used by several OSes is stored **once**, in a directory named for the set
of OSes that use it. `browser/bundle/fonts/groups.json` records which groups each OS
reads.

| group | faces | read by |
|-------|------:|---------|
| `LMW` | 326 | all three |
| `LM`  |  92 | Linux + macOS |
| `LW`  |  81 | Linux + Windows |
| `MW`  |  53 | macOS + Windows |
| `L`   | 352 | Linux only |
| `M`   | 353 | macOS only |
| `W`   | 367 | Windows only |

An OS reads the four groups its letter appears in: Linux `L+LM+LMW+LW` (851
faces), macOS `LM+LMW+M+MW` (824), Windows `LMW+LW+MW+W` (827). Storing a full
copy per OS instead made 41% of the bundle byte-identical duplicates (2955 files
/ 3.96 GB became 1513 / 2.16 GB in the first bundle) while leaving every OS's
set unchanged.

This fork builds with `font-bundle-cf2`: upstream's `font-bundle-v2` plus Ubuntu
24.04's eight `xfonts-scalable` Type 1 faces. `font-bundle-v2` added the families
real Firefox devices report that the first could not draw: the Office and optional-feature fonts of
Windows 11, the fonts macOS downloads on demand (Hei, Kaiti, Yu Gothic, Osaka,
Toppan, Nanum and others) taken from macOS 27, and on Linux Bitstream Vera,
Adwaita, the Noto CJK extra weights, the static Open Sans and STIX Two faces,
Droid Sans Mono and Syriac Edessa, from their Debian and GNOME packages.

Every package ships **all seven groups**, so the fingerprint is built from the
fonts actually available. What differs is how they are gated:

- **Linux packages** keep the group subdirectories and `groups.json`.
  `utils._generate_fontconfig` reads it at launch and hands fontconfig one
  `<dir>` per group the claimed OS reads. The parent is never named, because
  fontconfig scans `<dir>` **recursively** — naming it would put every other
  OS's faces on the search path. The browser holds the same line:
  `gfxFcPlatformFontList::ActivateBundledFonts` adds only the files directly in
  `fonts/` (Firefox's own), never the directory
  (`font-hijacker.patch`). Firefox added the directory, which made
  a Linux identity's `Helvetica` draw Apple's face from `fonts/M/`
  (`bundled-font-groups.py`).
- **macOS and Windows packages** flatten the groups into one directory: CoreText
  and DirectWrite activate a single directory and cannot read subfolders. There
  is no directory gate on those hosts; the allowlist in
  `browser/patches/font-hijacker.patch` is what restricts a lookup. Basenames therefore
  must not collide within a package's group set, which `verify-fonts.py` checks.
- **On Linux, a launch without the launcher's config gets the host's fonts.**
  It claims no OS, fontconfig uses the host's own configuration, and
  `font-hijacker.patch` adds only the files directly in `fonts/` (Firefox's
  `TwemojiMozilla.ttf`), as stock does, never the group subdirectories.
  `browser/tests/playwright/patches/bare-launch-host-fonts.py` checks it.
- **On Windows, a launch without the launcher's config gets the host's fonts
  too.** It claims no OS, so it is treated as a native Windows identity: of
  `fonts/`, DirectWrite registers `TwemojiMozilla.ttf` alone (#1045).
- **On a macOS host, a file holding a hidden system face (a PostScript name
  starting with `.`) is never activated.** WebRender loads those by name and gets
  the host's copy, so the UI drew wrong glyphs (#918). Check it on a Mac with
  `browser/scripts/check-macos-hidden-fonts.py`.

This replaced the 455 `<glob>` duplicate-face rejects the Windows fontconfig used
to carry. They were redundant under grouping and also unsound: 114 bundled
filenames contain `[ ]` (e.g. `ReemKufi[wght].ttf`), which fontconfig parses as a
character class, so those rejects silently matched nothing.

## The two invariants

**1. Everything reported must be renderable.** Every family the launcher may
report for an OS must be one the packaged browser can draw under that OS's
bundled fontconfig. `font-hijacker.patch` prunes lookups by family name both
before and after fontconfig substitution, so a reported name fontconfig cannot
resolve measures as the fallback (a **reverse leak**), and an alias renders only
when the list claims the alias itself. An early `fonts.json[mac]` carried 70
names of the first kind (Hiragino etc.); the current lists carry none.

**2. Nothing outside an OS's groups may be reachable.** The converse, and the
one the group layout exists to enforce: a Windows identity must not be able to
render a macOS-only face, or an emoji/CJK glyph can fall back to Segoe UI Emoji
or PingFang on a machine claiming Linux. No reported name reveals this, and no
draw test can see it — it is checked directly, by asking fontconfig for every
file it can reach under each OS's conf and requiring all of them to sit inside
that OS's own groups (827 / 824 / 851 faces).

The reverse direction of invariant 1 is deliberately loose: an OS renders more
families than it ever reports (546 renderable vs 292 reportable on Windows,
1065 vs 562 on macOS, 671 vs 368 on Linux; `gen-fonts-json.py --dump-union`
lists the gap). Those are names a real OS never presents as a family — weight-variant
subfamilies DirectWrite folds into their parent ("Barlow Black"), and CJK
families a stock install does not report. They stay renderable but unreported.

## How `fonts.json` is derived (`browser/scripts/gen-fonts-json.py`)

```
reportable[os] = fc-scan(the groups <os> reads)          families fontconfig publishes
               + SCAN_FAMILIES                           Sitka * / Segoe UI Variable * (scan-time matches)
               + ALIASES                                 names fonts.conf rewrites to a bundled target
               + SHIPPED_BY_BROWSER                      Twemoji Mozilla (from the Firefox build)
               ∩ names(browser/scripts/data/font-manifests.json  OS-version bases, marker fonts and
                       + BrowserForge's Firefox font lists)  every family BrowserForge records for that OS
               + ALIASES, REPORTABLE_EXTRA               forced in
```

Matching is case-insensitive, as Gecko's lookup is. The same run writes
`font-lists.json`: every Firefox font list BrowserForge records for the OS whose
families all render, with its probability, renormalised over those lists. It
prints the families BrowserForge records that the bundle cannot render, and the
share of real lists that are drawable.

The committed `fonts.json[mac]` holds 29 names more than the generator writes:
the localized names of macOS's system font (`Systemschrift`, `Police système`,
...), which render on a macOS identity. Put them back after a regeneration; the
driver's `test_font_data_renders.py` fails without them.

Namespace matters here and is easy to get wrong: Windows and macOS enumerate the
**legacy family** (nameID 1), while Linux enumerates through **fontconfig**.
`system_profiler` and WPF report *typographic* families (nameID 16), a different
namespace — a list gathered that way will disagree with what a browser sees.

`--print-bases` prints the OS base lists intersected with the result and writes
them to `essential-fonts.json`. Each OS's list there is the
**intersection** of an OS's bases, never a superset: a name present in only one
version's base must not be forced onto every identity, or that version's base
becomes a no-op.

Regenerate together whenever the bundle changes:

```
python3 browser/scripts/gen-fonts-json.py           # fonts.json + font-lists.json
python3 browser/scripts/gen-font-bases.py           # font-bases.json
python3 browser/scripts/gen-fonts-json.py --print-bases   # essential-fonts.json
python3 browser/scripts/verify-fonts.py             # must pass before committing
```

Deliberate choices:

- **Windows aliases are unconditional.** The GDI-substitution and
  Light/Semilight rules (`Courier -> Courier New`, `Helvetica -> Arial`,
  `Calibri Light -> Calibri`, ...) and the families Windows has as `.fon` files
  FreeType cannot read (`Script -> Segoe Script`) are unconditional in
  `browser/bundle/fontconfig/windows/fonts.conf`, because there is no per-launch
  fontconfig hook. The identity's list decides which of them a page sees: stock
  Firefox on Windows 11 answers `Roman` and `Franklin Gothic` but not `Script`,
  so `Script` is in some recorded lists and not in the Windows base.
- **macOS TTC weight names are reported where the version has them.** The
  confs rewrite `American Typewriter Semibold`, `Futura Bold`, `STIX Two Math
  Regular`, ... to their base family. A real Mac registers those as families but
  `fc-scan` cannot see them, so the ones whose target is bundled are forced into
  `fonts.json`. Only Sonoma's base lists all of them; `Kohinoor Devanagari
  Medium` is one of the names whose absence identifies macOS 27. A base carries
  an alias only when it lists the name (`base_has_alias` in
  `browser/scripts/_font_bundle.py`), and `essential-fonts.json` holds only the
  aliases every base of the OS carries.
- **An alias renders only when the list claims it.** fontconfig's `binding="same"`
  aliases (`Century -> C059`, `Calibri -> Carlito`) are followed by Gecko, and
  `font-hijacker.patch` checks the name the page asked for before the
  substitution, so a Linux list with `C059` and without `Century` measures
  `Century` as missing, as real Firefox on Linux does.
  `browser/tests/playwright/patches/font-alias-allowlist.py` checks it.
- **`Twemoji Mozilla` is reportable on Linux and Windows**: Firefox exposes its
  bundled font to content there, and every recorded list has it. Not reported on
  macOS.

## The per-launch draw (`fingerprints._generate_random_font_subset`)

An identity reports one font list a real Firefox device of its OS reported,
drawn from `font-lists.json` by how common it is. A list put together from
parts, a base plus independent additions, is a combination no device may have,
and a page that compares an identity's fonts with real devices of its kind can
tell. Stock Firefox 162 on Windows 11 answers `Sitka`, `Sitka Text`,
`Segoe UI Variable` and `Segoe UI Variable Text`, and none of the other optical
sizes; the drawn lists used to claim all of them, and no recorded list does.

| OS | real lists | drawable | share of real devices drawable |
|----|-----------:|---------:|-------------------------------:|
| Windows | 55 | 54 | 98.9% |
| macOS | 12 | 10 | 96.1% |
| Linux | 67 | 61 | 88.1% |

A list with a family the bundle cannot render is never drawn: claiming it
would report a font that measures as the fallback. Nor is a list whose only
family is the browser's own Twemoji Mozilla (one Linux list): the page would
have no text face.

For a **native** identity (the host's own OS) on macOS and Windows the draw
claims the OS base only (`essential-fonts.json`), because the real system fonts
are the right ones there and `font-hijacker.patch` does not activate the bundle.
On a Windows host the Windows 11 marker families are *subtracted* when the host
cannot render them, rather than added when it can; claiming a marker the host
lacks is the leak.

`font-bases.json` (the OS-version bases with their weights) is also what a
Linux identity's voices follow: one Ubuntu release, drawn by weight.

The driver's `tests/test_font_distribution.py` covers the draw: every draw is a
recorded list, each list is drawn at its recorded rate (binomial tolerance at
5σ), every recorded list renders, and one identity always draws the same list.

`ubuntu2404` includes Bitstream Charter and Courier 10 Pitch: Ubuntu 24.04's
desktop installs `xfonts-scalable` (through `xorg`), whose eight Type 1 faces
are bundled in `L`. No recorded list names them, so no drawn identity claims
them; they render for a caller that lists them. Firefox 161 stops reading
Type 1 fonts, so at the move to 161 both names leave the base and
`gen-fonts-json.py` stops scanning `.pfb` (daijro/camoufox#1148).

## fontconfig parity

Linux: generics resolve as a stock Ubuntu does (`sans-serif` → Noto Sans,
`serif` → Noto Serif, `monospace` → DejaVu Sans Mono, `cursive` → Z003),
`hintstyle` is `hintslight`, and the stock metric aliases (30-metric-aliases),
49-sansserif, urw-base35 and the non-Latin rule files are merged in stock
`conf.d` order. Windows: `sans-serif` → Arial, `serif` → Times New Roman,
`monospace` → Consolas, `cursive` → Comic Sans MS, plus `MS Shell Dlg 2 ->
Tahoma`, the `Sitka` / `Segoe UI Variable` scan-time instance families and the
alias block above. macOS: Helvetica / Times / Menlo / Apple Chancery / Zapfino. All three
carry stock's 49-sansserif rule, so a family the bundle lacks (the desktop's
UI font, which the browser chrome asks for) resolves to the default sans, not
to whichever face fontconfig scores best (Cascadia Code).
`system-ui` is left to Gecko, which resolves it itself. The
`<dir prefix="cwd">fonts</dir>` line that `utils.py` rewrites is kept in all
three — `verify-fonts.py` fails if it is missing. Windows hints `hintslight`
and macOS not at all: DirectWrite and CoreText keep advances at design units,
where full hinting rounded every advance to a whole pixel.

## Another OS's identity on a Linux host

A Linux build compiles only Linux's font defaults, so without help a Windows
identity resolved generics and scripts the Linux way (75 of 168 per-script
widths matched stock Windows). When the claimed OS is not the host's:

- the launcher sets that OS's `font.*` defaults from the driver's
  `font-prefs.json` (in camoucore), which
  `browser/scripts/gen-font-prefs.py` reads out of `all.js` (regenerate it on
  a Firefox bump, into a camoucore checkout), and turns async fallback off on
  any Linux host;
- `fallback-fonts-claimed-os.patch` makes `gfxPlatformGtk` use stock's
  Windows or macOS per-script fallback table, by the launch's
  `navigator.platform`;
- a Windows identity gets `fonts:metrics: "windows"`, and
  `font-metrics-windows.patch` lays text out with the ascent, descent, line
  gap and em height DirectWrite derives from the same font tables (OS/2
  `usWin*`, GDI's external-leading rule, Arial Black measured as Arial Bold)
  instead of FreeType's pixel-rounded `hhea` values: Arial 16px is 17/18 px
  as on Windows, not 19/19.
- with `fonts:raster: "windows"`, `font-raster-windows.patch` renders a
  Windows identity's canvas glyphs as DirectWrite does: grayscale NATURAL
  (8x1 samples) or NATURAL_SYMMETRIC (4x4) by `SkScalerContext_DW`'s size
  and `gasp` rules, the font's TrueType instructions run with DirectWrite's
  interpreter rules (a private FreeType copy with
  `freetype-directwrite-interpreter.patch`), DirectWrite's scan converter
  with its dropout control (`dwscan.c`), and Skia's mask gamma with
  DirectWrite's contrast 1.0 and gamma 1.8. Upright, unstretched, hinted
  text in static TrueType fonts; LCD masks, rotation, synthetic bold,
  variable and bitmap or colour fonts keep FreeType.
  `browser/tests/playwright/patches/canvas-glyphs-as-windows.py` compares
  29440 glyph cells with stock Windows Firefox's.
- a Windows or macOS identity gets `gfx.text.subpixel-position.force-enabled`:
  DirectWrite and CoreText place glyphs at subpixel offsets, so text widths
  are fractional (`sans-serif` 953.0667 px on Windows), where hinted FreeType
  rounds each advance to a whole pixel (953). Form controls take their
  default widths from the same advances.

`browser/tests/playwright/patches/font-fallback-windows.py` measures 28
scripts in three generics against stock Windows (at least 160 of 168 match).

## Verifying

```
python3 browser/scripts/verify-fonts.py          # full: builds a fontconfig cache over the bundle, minutes on first run
python3 browser/scripts/verify-fonts.py --quick  # constants, draws and layout only
(cd ../camoucore/python && python3 -m pytest camoucat/tests -q -k "font or launch_environment")
```

The full run checks, per OS: `fonts.json[os]` ⊆ what `fc-list` publishes (aliases
resolved via `fc-match`), no file reachable outside that OS's groups, generics
resolve to a reportable family, an unknown family resolves to the default sans, essential / variant / marker ⊆ `fonts.json`,
every list `font-lists.json` draws from and 20 draws stay inside `fonts.json`, each face stored exactly once, no subfolders, and no
basename collisions within a package's group set. The release runs the full
check; every pull request runs `--quick` on the fonts its build carries,
which skips fc-list but still checks that an unknown family resolves to the
default sans.

## Known residue

- **Some real lists are not drawable.** The bundle cannot render `ZWAdobeF`
  (Windows, 1% of lists), `BIZ UDGothic` and `BIZ UDMincho` (macOS, 3.9%), or,
  on Linux, the Japanese Windows fonts a few devices carry (Meiryo UI and its
  set) and a tail of families single devices report. Those lists are never
  drawn, so the identities under-represent them.
- **The macOS base weights (0.20 / 0.65 / 0.15) are estimates.** They decide
  only a native macOS identity's base. There is no version-share data source
  behind them.
- **Some rendering is still FreeType's.** On a Linux host a Windows identity's
  canvas text follows DirectWrite only where "Another OS's identity on a Linux
  host" says so, and a macOS identity's is rasterised by FreeType, not CoreText.
