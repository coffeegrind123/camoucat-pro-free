r"""
Headless Camoucat on Windows needs no logged-in desktop for its GPU process.

A Windows service, a scheduled task, a CI job or an SSH login has a window
station of its own. Windows labels the interactive one low integrity, so a
sandboxed process may create its windows there, and labels no other. The GPU
process, which starts at low integrity and first creates its event window,
crashed there three times ("CreateWindowW for EventWindow failed"), and with it
went WebGL, WebGPU, accelerated canvas and hardware decoding. Stock headless
starts no GPU process and keeps WebGL. headless-gpu-webrender.patch starts it
at medium integrity there, and the sandbox lowers it to low once it has the window.

A GPU process that keeps dying must not cost WebGL either: headless then draws
it in the parent process, as stock headless always does.

The two checks:

  a service's window station   the GPU process runs, at low integrity, and WebGL
                               draws. The browser is started on a station made
                               here, so a desktop proves the same as a service.
  a GPU process that dies      killed until the browser gives it up, WebGL draws

A host with no GPU draws WebGL with WARP. Off Windows there is nothing to check.

    python browser/tests/playwright/patches/windows-service-gpu-process.py
"""

import ctypes
import ctypes.wintypes
import json
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time
from contextlib import contextmanager
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from helpers import Marionette, free_port, marionette_args, marionette_env, resolve_binary  # noqa: E402

LOW_INTEGRITY = 0x1000
# Each death takes one step down: software compositing, then no D3D11, then no
# accelerated canvas, then no GPU process. A browser that never gives up is a loop.
MAX_DEATHS = 12

STARTED = """
return new Promise(resolve => {
  const check = () => gBrowserInit?.delayedStartupFinished ? resolve(true) : setTimeout(check, 50);
  check();
});
"""
WEBGL = """
const gl = document.createElement("canvas");
let error = "";
gl.addEventListener("webglcontextcreationerror", e => { error = e.statusMessage; });
const context = gl.getContext("webgl");
if (!context) return {error};
context.clearColor(1, 0, 0, 1);
context.clear(context.COLOR_BUFFER_BIT);
const pixel = new Uint8Array(4);
context.readPixels(0, 0, 1, 1, context.RGBA, context.UNSIGNED_BYTE, pixel);
return {pixel: [...pixel], renderer: context.getParameter(context.RENDERER)};
"""
GRAPHICS = """
return (async () => {
  const {Troubleshoot} = ChromeUtils.importESModule("resource://gre/modules/Troubleshoot.sys.mjs");
  const g = (await Troubleshoot.snapshot()).graphics, features = {};
  for (const f of g.featureLog?.features ?? []) features[f.name] = f.status;
  const {children} = await ChromeUtils.requestProcInfo();
  const {ctypes} = ChromeUtils.importESModule("resource://gre/modules/ctypes.sys.mjs");
  const user32 = ctypes.open("user32.dll");
  const api = (name, ...types) => user32.declare(name, ctypes.winapi_abi, ...types);
  const station = api("GetProcessWindowStation", ctypes.voidptr_t)();
  // UOI_FLAGS: fInherit, fReserved, dwFlags, whose bit 1 is WSF_VISIBLE.
  const flags = ctypes.uint32_t.array(3)();
  const told = api("GetUserObjectInformationW", ctypes.int32_t, ctypes.voidptr_t, ctypes.int32_t, ctypes.voidptr_t,
                   ctypes.uint32_t, ctypes.voidptr_t)(station, 1, flags.address(), 12, null);
  user32.close();
  return {onDesktop: told ? !!(flags[2] & 1) : null, features, gpuPid: children.find(c => c.type == "gpu")?.pid ?? null, failures: g.failures ?? []};
})();
"""


def _call(function, *args):
    """A Win32 call that returns 0 on failure."""
    result = function(*args)
    if not result:
        raise ctypes.WinError(ctypes.get_last_error())
    return result


@contextmanager
def window_station():
    """A window station that is no desktop's, as a service has: the name of its desktop."""
    user32 = ctypes.WinDLL("user32", use_last_error=True)
    handle, access = ctypes.c_void_p, 0x02000000  # MAXIMUM_ALLOWED
    for name in ("GetProcessWindowStation", "CreateWindowStationW", "CreateDesktopW"):
        getattr(user32, name).restype = handle

    # Unnamed: the logon session's own station, which a service is already on.
    station = _call(user32.CreateWindowStationW, None, 0, access, None)
    desktop = None
    try:
        # A desktop is made on the station of the process that makes it.
        before = user32.GetProcessWindowStation()
        _call(user32.SetProcessWindowStation, handle(station))
        try:
            desktop = _call(user32.CreateDesktopW, "Default", None, None, 0, access, None)
        finally:
            _call(user32.SetProcessWindowStation, handle(before))
        name = ctypes.create_unicode_buffer(256)
        _call(user32.GetUserObjectInformationW, handle(station), 2, name, ctypes.sizeof(name), None)  # UOI_NAME
        yield name.value + "\\Default"
    finally:
        if desktop:
            user32.CloseDesktop(handle(desktop))
        user32.CloseWindowStation(handle(station))


class StartupInfo(ctypes.Structure):
    _fields_ = [("cb", ctypes.wintypes.DWORD), ("reserved", ctypes.wintypes.LPWSTR),
                ("desktop", ctypes.wintypes.LPWSTR), ("title", ctypes.wintypes.LPWSTR),
                ("geometry", ctypes.wintypes.DWORD * 8), ("show", ctypes.wintypes.WORD),
                ("reserved_size", ctypes.wintypes.WORD), ("handles", ctypes.c_void_p * 4)]


class ProcessInformation(ctypes.Structure):
    _fields_ = [("process", ctypes.c_void_p), ("thread", ctypes.c_void_p),
                ("pid", ctypes.wintypes.DWORD), ("tid", ctypes.wintypes.DWORD)]


@contextmanager
def started(command, desktop):
    """Runs command on the named desktop, or on this process's when it is None.

    subprocess cannot name one, and a child does not follow its parent's
    SetProcessWindowStation: it goes where the parent was started."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    os.environ.update(marionette_env())
    startup, process = StartupInfo(), ProcessInformation()
    startup.cb, startup.desktop = ctypes.sizeof(startup), desktop
    _call(kernel32.CreateProcessW, None, ctypes.create_unicode_buffer(subprocess.list2cmdline(command)), None, None,
          False, 0, None, None, ctypes.byref(startup), ctypes.byref(process))
    try:
        yield
        kernel32.WaitForSingleObject(ctypes.c_void_p(process.process), 30000)
    finally:
        # Nothing is left to end after a clean quit.
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(process.pid)], capture_output=True)
        kernel32.CloseHandle(ctypes.c_void_p(process.thread))
        kernel32.CloseHandle(ctypes.c_void_p(process.process))


def integrity(pid):
    """The integrity level a process runs at (0x1000 low, 0x2000 medium)."""
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
    kernel32.OpenProcess.restype = ctypes.c_void_p
    advapi32.GetSidSubAuthorityCount.restype = ctypes.POINTER(ctypes.c_ubyte)
    advapi32.GetSidSubAuthority.restype = ctypes.POINTER(ctypes.c_uint32)
    process = ctypes.c_void_p(_call(kernel32.OpenProcess, 0x1000, False, pid))  # PROCESS_QUERY_LIMITED_INFORMATION
    token = ctypes.c_void_p()
    try:
        _call(advapi32.OpenProcessToken, process, 8, ctypes.byref(token))  # TOKEN_QUERY
        info, size = ctypes.create_string_buffer(256), ctypes.c_uint32()
        _call(advapi32.GetTokenInformation, token, 25, info, 256, ctypes.byref(size))  # TokenIntegrityLevel
        sid = ctypes.c_void_p.from_buffer(info)
        return advapi32.GetSidSubAuthority(sid, advapi32.GetSidSubAuthorityCount(sid)[0] - 1)[0]
    finally:
        if token:
            kernel32.CloseHandle(token)
        kernel32.CloseHandle(process)


@contextmanager
def headless(binary, desktop=None):
    port = free_port()
    profile = tempfile.mkdtemp(prefix="service-gpu-")
    Path(profile, "user.js").write_text(f'user_pref("marionette.port", {port});\n'
                                        'user_pref("browser.shell.checkDefaultBrowser", false);\n'
                                        'user_pref("layers.gpu-process.max_restarts", 0);\n')
    command = [str(binary), "-headless", "-no-remote", "-profile", profile, *marionette_args(), "about:blank"]
    try:
        with started(command, desktop):
            browser = Marionette(port)
            browser.js(STARTED)
            # The window's first tab changes process while it starts; a new one does not.
            tab = browser.call("WebDriver:NewWindow", {"type": "tab"})["handle"]
            browser.call("WebDriver:SwitchToWindow", {"handle": tab})
            yield browser
            browser.call("Marionette:Quit", {"flags": ["eForceQuit"]})
            browser.close()
    finally:
        shutil.rmtree(profile, ignore_errors=True)


def look(browser):
    browser.call("Marionette:SetContext", {"value": "content"})
    webgl = browser.js(WEBGL)
    browser.call("Marionette:SetContext", {"value": "chrome"})
    seen = {"webgl": webgl, **browser.js(GRAPHICS)}
    seen["integrity"] = integrity(seen["gpuPid"]) if seen["gpuPid"] else None
    return seen


def kill_until_given_up(browser):
    """Ends each GPU process the browser starts, until it starts no more."""
    killed = set()
    deadline = time.monotonic() + 60
    while time.monotonic() < deadline and len(killed) < MAX_DEATHS:
        seen = browser.js(GRAPHICS)
        if seen["features"]["GPU_PROCESS"] != "available":
            break
        if seen["gpuPid"] and seen["gpuPid"] not in killed:
            killed.add(seen["gpuPid"])
            os.kill(seen["gpuPid"], signal.SIGTERM)
        time.sleep(0.2)
    return len(killed)


def problems(seen, gpu_process):
    found = []
    status = seen["features"].get("GPU_PROCESS")
    if (status == "available" and seen["gpuPid"] is not None) != gpu_process:
        found.append(f"the GPU process is {status!r}, pid {seen['gpuPid']}")
    if gpu_process and seen["integrity"] != LOW_INTEGRITY:
        found.append(f"the GPU process runs at integrity {seen['integrity']}, not low ({LOW_INTEGRITY})")
    if seen["features"].get("WEBGL") != "available" or seen["webgl"].get("pixel") != [255, 0, 0, 255]:
        found.append(f"WebGL is {seen['features'].get('WEBGL')!r} and a page got {seen['webgl']}")
    return found


def report(name, seen):
    features = {f: seen["features"].get(f) for f in ("GPU_PROCESS", "WEBGL", "WEBGPU", "ACCELERATED_CANVAS2D")}
    print(f"  {name}: {json.dumps({**seen, 'features': features})}")


def main():
    if sys.platform != "win32":
        print("NOTE: not checked: only Windows has window stations, and this fork builds no Windows package")
        return 0
    binary = resolve_binary()
    failures = []
    with window_station() as desktop, headless(binary, desktop) as browser:
        seen = look(browser)
    report("a service's window station", seen)
    if seen["onDesktop"] is not False:
        failures.append(f"the browser is not on a service's window station (onDesktop: {seen['onDesktop']})")
    failures += [f"on a service's window station, {problem}" for problem in problems(seen, True)]
    with headless(binary) as browser:
        browser.call("Marionette:SetContext", {"value": "chrome"})
        deaths = kill_until_given_up(browser)
        seen = look(browser)
    report(f"a GPU process that died {deaths} times", seen)
    failures += [f"after {deaths} GPU process deaths, {problem}" for problem in problems(seen, False)]
    for failure in failures:
        print(f"FAIL: {failure}")
    if failures:
        return 1
    print("PASS: headless has its GPU process and WebGL with no desktop, and keeps WebGL when that process dies")
    return 0


if __name__ == "__main__":
    sys.exit(main())
