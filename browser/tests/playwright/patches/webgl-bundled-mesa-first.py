"""
WebGL renders on the build's own Mesa on a host with OpenGL's development files.

libxul opens libEGL.so before libEGL.so.1. The bundle held only the second, so
where the host has the first (Debian and Ubuntu's libegl-dev), the host's libEGL
loaded, its Mesa opened the bundle's driver through LIBGL_DRIVERS_PATH, and the
browser crashed on its first WebGL context. The launcher's GPU probe is such a
context, so no launch survived it.

The development package is only those names, so this makes them, for the host's
own libraries, in a folder on the library path.

    python browser/tests/playwright/patches/webgl-bundled-mesa-first.py
"""

import os
import platform
import subprocess
import sys
import tempfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import launch_kwargs, resolve_binary  # noqa: E402

# A host may have no libGL or libGLESv2 (CI's runners lack the second). Without
# its libEGL the check would prove nothing.
SONAMES = ("libEGL.so.1", "libGL.so.1", "libGLESv2.so.2")
JS = """() => {
  const gl = document.createElement('canvas').getContext('webgl2');
  if (!gl) return null;
  gl.clearColor(0, 1, 0, 1);
  gl.clear(gl.COLOR_BUFFER_BIT);
  const pixel = new Uint8Array(4);
  gl.readPixels(0, 0, 1, 1, gl.RGBA, gl.UNSIGNED_BYTE, pixel);
  return [...pixel];
}"""


def host_library(soname: str) -> str:
    """The host's own library, where the dynamic loader finds it, or ""."""
    cache = subprocess.run(["ldconfig", "-p"], capture_output=True, text=True, check=True).stdout
    for line in cache.splitlines():
        name, _, path = line.strip().partition(" => ")
        if name.startswith(f"{soname} ") and "x86-64" in name:
            return path
    return ""


def egl_loaded(build: Path) -> list:
    """The libEGL files mapped by the processes of the browser in `build`."""
    paths = set()
    for maps in Path("/proc").glob("[0-9]*/maps"):
        try:
            text = maps.read_text()
        except OSError:
            continue  # a process that ended, or another user's
        if f"{build}/libxul.so" in text:
            paths |= {line.split()[-1] for line in text.splitlines() if "/libEGL" in line}
    return sorted(paths)


def main() -> int:
    if sys.platform != "linux" or platform.machine() != "x86_64":
        print("SKIP: only a Linux x86_64 build ships a Mesa")
        return 0
    from camoucat.sync_api import Camoucat

    build = resolve_binary().parent
    with tempfile.TemporaryDirectory() as folder:
        for soname in SONAMES:
            library = host_library(soname)
            if library:
                Path(folder, soname.rpartition(".")[0]).symlink_to(library)
        if not Path(folder, "libEGL.so").exists():
            print("FAIL: this host has no libEGL to load instead of the build's")
            return 1
        env = {**os.environ, "LD_LIBRARY_PATH": folder}
        with Camoucat(**launch_kwargs(os="linux", env=env)) as browser:
            pixel = browser.new_page().evaluate(JS)
            egl = egl_loaded(build)
    print(f"  a cleared pixel: {pixel}; libEGL: {egl}")
    failures = []
    if pixel != [0, 255, 0, 255]:
        failures.append(f"WebGL drew {pixel}, not green")
    if not egl or any(not path.startswith(f"{build}/mesa/") for path in egl):
        failures.append(f"libEGL came from {egl}, not from {build}/mesa")
    for failure in failures:
        print(f"FAIL: {failure}")
    if failures:
        return 1
    print("PASS: the build's own Mesa loads before the host's development files")
    return 0


if __name__ == "__main__":
    sys.exit(main())
