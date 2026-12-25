"""The end of the agent browser: it closes by itself after 5 minutes in which no page was open in it and nobody asked for it. Agents therefore never have to close it.

A small program of its own watches it (`python -m web_renderer.ending`), started together with the browser and gone with it, since every agent may end earlier. Sign-ins survive the end, see `--restore-last-session` in browser.py.

The file `browser.state` in the cache folder connects both: its modification time says when somebody asked for the browser last, its content is one of the states below. Uses the standard library only until the browser is closed.
"""

import asyncio
import json
import os
import re
import shutil
import subprocess
import sys
import time
import urllib.error
import urllib.request
from pathlib import Path

from .folders import CACHE

IDLE_SECONDS = 300
POLL_SECONDS = 15
# A download that has not grown for so long has stopped.
DOWNLOAD_SECONDS = 60
# How long the browser may take to close; Vivaldi needs up to 4 seconds.
CLOSE_SECONDS = 30
STATE = CACHE / "browser.state"
# Only agents have used it since its start.
HIDDEN = "hidden"
# It has been brought to the front for the user.
SHOWN = "shown"
# It closes at the moment, so nobody may rely on it any more.
ENDING = "ending"
# Start pages and empty tabs, under the names of the different browsers.
EMPTY_PAGE = re.compile(r"$|about:blank|(chrome|edge|brave|vivaldi)://(newtab|new-tab-page|vivaldi-webui/startpage|startpage)\b|https://ntp\.msn\.com/")


def state():
    try:
        return STATE.read_text(encoding="utf-8")
    except OSError:
        return ""


def set_state(name):
    CACHE.mkdir(parents=True, exist_ok=True)
    STATE.write_text(name, encoding="utf-8")


def note_use():
    """Somebody needs the browser now."""
    CACHE.mkdir(parents=True, exist_ok=True)
    STATE.touch()


def last_use():
    try:
        return STATE.stat().st_mtime
    except OSError:
        return 0


def open_pages(port):
    """The open tabs with a page in them, as a set of (DevTools ID, address)."""
    with urllib.request.urlopen(f"http://127.0.0.1:{port}/json/list", timeout=10) as answer:
        return {(tab["id"], tab["url"]) for tab in json.load(answer) if tab["type"] == "page" and not EMPTY_PAGE.match(tab["url"])}


def download_folders(profile):
    """The folders in which the browser puts downloads: the one from its settings, the one in which the user saved last, and the user's usual one."""
    folders = {Path.home() / "Downloads"}
    if shutil.which("xdg-user-dir"):
        named = subprocess.run(["xdg-user-dir", "DOWNLOAD"], stdin=subprocess.DEVNULL, capture_output=True, text=True).stdout.strip()
        folders |= {Path(named)} if named else set()
    for preferences in Path(profile).glob("*/Preferences"):
        try:
            settings = json.loads(preferences.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            continue
        folders |= {Path(settings[part]["default_directory"]) for part in ("download", "savefile") if settings.get(part, {}).get("default_directory")}
    return folders


def downloads(profile):
    """Whether a file is being downloaded, which the end of the browser would cut off. The browser's own list is no help: a download enters it late."""
    for folder in download_folders(profile):
        for file in folder.glob("*.crdownload"):
            try:
                if time.time() - file.stat().st_mtime < DOWNLOAD_SECONDS:
                    return True
            except OSError:
                # Just finished.
                continue
    return False


def watch(port, profile, left_over):
    """Return once the browser has ended, by itself or closed from here. Pages in left_over are from an earlier time and come back with every start: they do not count as long as nobody has touched them or looked at the browser."""
    page_seen = 0
    while True:
        time.sleep(POLL_SECONDS)
        if state() == SHOWN:
            left_over = set()
        try:
            if open_pages(port) - left_over:
                page_seen = time.time()
            if time.time() - max(page_seen, last_use()) >= IDLE_SECONDS and not downloads(profile) and end(port, profile, left_over):
                return
        except TimeoutError:
            continue
        except urllib.error.URLError as error:
            if not isinstance(error.reason, TimeoutError):
                return


def end(port, profile, left_over):
    """Close the browser, unless somebody has begun to use it in this moment. Returns whether it was closed."""
    from .browser import running_url, start_lock

    with start_lock():
        if time.time() - last_use() < IDLE_SECONDS or open_pages(port) - left_over:
            return False
        url = running_url()
        # Vivaldi goes on for seconds after its DevTools port has closed.
        process = _process(profile)
        set_state(ENDING)
        try:
            if url:
                asyncio.run(_close(url))
            deadline = time.monotonic() + CLOSE_SECONDS
            while (running_url() or _runs(process, profile)) and time.monotonic() < deadline:
                time.sleep(0.1)
        finally:
            set_state(HIDDEN)
    return True


def _process(profile):
    """The process number of the browser that uses the profile, from its lock, a link to "host-number"; None on Windows and without a browser."""
    try:
        return int(os.readlink(Path(profile) / "SingletonLock").rpartition("-")[2])
    except (OSError, ValueError):
        return None


def _runs(process, profile):
    if process is None:
        # Windows: the browser removes this file at its end.
        return (Path(profile) / "lockfile").exists()
    try:
        os.kill(process, 0)
    except ProcessLookupError:
        return False
    return True


async def _close(devtools_url):
    import websockets

    try:
        async with websockets.connect(devtools_url, open_timeout=5) as ws:
            await ws.send(json.dumps({"id": 1, "method": "Browser.close"}))
            await asyncio.wait_for(ws.recv(), 5)
    except (OSError, asyncio.TimeoutError, websockets.exceptions.WebSocketException):
        # The connection may end before the answer comes.
        pass


def start_watching(port, profile, detached):
    """Start the program that watches the browser, which has just been started; detached are the options with which it outlives this one."""
    left_over = sorted(open_pages(port))
    # The search path of this program, since it may run under an interpreter that does not know the package (see environment.py).
    run = "import json, sys; path, *arguments = json.load(sys.stdin); sys.path[:] = path; from web_renderer.ending import watch; port, profile, left_over = arguments; watch(port, profile, {tuple(page) for page in left_over})"
    process = subprocess.Popen([sys.executable, "-I", "-c", run], cwd=CACHE, stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **detached)
    with process.stdin as given:
        given.write(json.dumps([sys.path, port, str(profile), left_over]).encode())
