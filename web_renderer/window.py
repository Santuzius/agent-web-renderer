"""The window of the agent browser: it starts minimised and comes to the front only when the user is to see a page.

DevTools can minimise the window everywhere, but not before it has appeared in front once, and on KDE Plasma it cannot bring it back: KWin refuses that to a program the user is not working with. There a script in KWin does both. It is loaded for the session and never installed.
"""

import asyncio
import contextlib
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.parse
import urllib.request

from .folders import CACHE, NAME

# Vivaldi asks for attention with every new tab, also with those in the background, and the taskbar would highlight it each time an agent opens a page.
KWIN_SCRIPT = """const own = window => String(window.resourceClass) === "%(name)s";
const calm = window => window.demandsAttentionChanged.connect(() => {
    if (window.minimized && window.demandsAttention) window.demandsAttention = false;
});
const prepare = window => {
    calm(window);
    window.skipTaskbar = %(hidden)s;
};
let toMinimise = %(minimise)s;
workspace.windowAdded.connect(window => {
    if (!own(window)) return;
    prepare(window);
    if (toMinimise) window.minimized = true;
    toMinimise = false;
});
for (const window of workspace.windowList().filter(own)) {
    prepare(window);
    if (%(show)s) {
        if (!window.onAllDesktops) window.desktops = [workspace.currentDesktop];
        window.minimized = false;
        workspace.activeWindow = window;
    }
}
"""
# How long the first window of a started browser may take, in seconds.
WINDOW_SECONDS = 5


def _kwin(method, *arguments):
    """Call a method of KWin's scripting. Raises OSError or SubprocessError where KWin or busctl is missing."""
    command = ["busctl", "--user", "--timeout=5", "call", "org.kde.KWin", "/Scripting", "org.kde.kwin.Scripting", method, *arguments]
    subprocess.run(command, stdin=subprocess.DEVNULL, capture_output=True, check=True, timeout=10)


def _in_kwin(hidden, minimise=False, show=False):
    """Load the script in place of the one before, which minimises the next window or shows the present ones, and keeps them out of the taskbar if hidden is set. Returns whether KWin runs it."""
    if not sys.platform.startswith("linux"):
        return False
    CACHE.mkdir(parents=True, exist_ok=True)
    script = CACHE / "window.js"
    script.write_text(KWIN_SCRIPT % {"name": NAME, "hidden": json.dumps(hidden), "minimise": json.dumps(minimise), "show": json.dumps(show)}, encoding="utf-8")
    try:
        _kwin("unloadScript", "s", NAME)
        _kwin("loadScript", "ss", str(script), NAME)
        # Runs every loaded script that does not run yet. Not the script's own `run`: KWin numbers scripts by how many are loaded, so after one has been unloaded two can have the same number, and the wrong one would be asked.
        _kwin("start")
    except (OSError, subprocess.SubprocessError):
        return False
    return True


def can_hide():
    """Whether the window can be kept out of the taskbar, which only the script in KWin does."""
    return sys.platform.startswith("linux") and "KDE" in os.environ.get("XDG_CURRENT_DESKTOP", "").split(":") and shutil.which("busctl") is not None


def hide(on):
    """Take the window out of the taskbar, or put it back."""
    _in_kwin(on)


def _pages(port):
    """The open tabs as DevTools lists them."""
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=5) as answer:
        return [target for target in json.load(answer) if target["type"] == "page"]


async def _set_state(devtools_url, tab, state):
    """Minimise the window of a tab ("minimized") or bring it back ("normal")."""
    # Not at the top: the rest of the command works with the standard library alone.
    import websockets

    async with websockets.connect(devtools_url, max_size=None, open_timeout=5) as ws:
        async def result(number, method, **params):
            await ws.send(json.dumps({"id": number, "method": method, "params": params}))
            while True:
                answer = json.loads(await asyncio.wait_for(ws.recv(), 5))
                if answer.get("id") == number:
                    return answer.get("result", {})

        window = await result(1, "Browser.getWindowForTarget", targetId=tab)
        # A maximised window would shrink with "normal".
        if "windowId" in window and (state == "minimized") != (window["bounds"].get("windowState") == "minimized"):
            await result(2, "Browser.setWindowBounds", windowId=window["windowId"], bounds={"windowState": state})


def _set_state_if_possible(devtools_url, tab, state):
    # A window that stays where it is does no harm.
    with contextlib.suppress(ImportError, OSError, ValueError, RuntimeError, asyncio.TimeoutError):
        asyncio.run(_set_state(devtools_url, tab, state))


@contextlib.contextmanager
def minimised(hidden=False):
    """Around the start of the browser: its first window appears minimised or is minimised at once. Yields a function to call with the port and the DevTools URL as soon as DevTools answers; it returns when the window is there."""
    by_kwin = _in_kwin(hidden, minimise=True)

    def settle(port, devtools_url):
        deadline = time.monotonic() + WINDOW_SECONDS
        while not (pages := _pages(port)) and time.monotonic() < deadline:
            time.sleep(0.05)
        # DevTools lists the tab a moment before its window appears, and a window cannot be minimised before.
        time.sleep(0.3)
        if pages and not by_kwin:
            _set_state_if_possible(devtools_url, pages[0]["id"], "minimized")

    yield settle


def show(port, devtools_url, url=None, hidden=False):
    """Bring the browser to the front, with url in a new tab if given. It stays out of the taskbar if hidden is set."""
    if url and "://" not in url and not url.startswith("about:"):
        url = ("http://" if url.startswith(("localhost", "127.")) else "https://") + url
    if url or not _pages(port):
        address = f"http://127.0.0.1:{port}/json/new?{urllib.parse.quote(url or 'about:blank', safe=':/')}"
        with urllib.request.urlopen(urllib.request.Request(address, method="PUT"), timeout=10) as answer:
            tab = json.load(answer)["id"]
    else:
        tab = _pages(port)[0]["id"]
    if not _in_kwin(hidden, show=True):
        _set_state_if_possible(devtools_url, tab, "normal")
        urllib.request.urlopen(f"http://127.0.0.1:{port}/json/activate/{tab}", timeout=5).close()
