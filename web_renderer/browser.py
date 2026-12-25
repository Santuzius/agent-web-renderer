"""The agent browser: an installed Chromium-based browser with a profile of its own and a DevTools port on 127.0.0.1, started when it is needed. `agent-web-renderer browser --help` describes the command.

The profile lives in a folder of its own because Chromium-based browsers refuse a DevTools port on their default folder. The port only listens on 127.0.0.1, but any local program can drive this browser and use its sign-ins.

Uses the standard library only, so that it starts at once and without Playwright.
"""

import argparse
import contextlib
import json
import os
import shutil
import subprocess
import sys
import time
import urllib.request
from dataclasses import dataclass
from pathlib import Path

from .folders import CACHE, CONFIG, NAME
from .pacing import try_lock

DEFAULT_PORT = 9333
START_SECONDS = 20
SETTINGS = CONFIG / "settings.json"
STORE = "https://chromewebstore.google.com/detail/"
UPDATE_URL = "https://clients2.google.com/service/update2/crx"

EXTENSIONS = {
    "bjfgambnhccakkhmkepdoekmckoijdlc": "Browser MCP",
}


@dataclass(frozen=True)
class Browser:
    """A Chromium-based browser. `commands` are looked up in PATH (Linux), `windows` below the program folders, `mac` below the application folders."""
    key: str
    name: str
    commands: tuple
    windows: str
    mac: str
    # Whether the browser on Linux reads "External Extensions" in the profile folder. In Chromium's chrome_paths.cc only builds with Chromium's own branding do, so Google Chrome does not; Edge is closed source and counted as not.
    linux_extensions: bool


# In the order in which they are taken if the user has not chosen one.
BROWSERS = [
    Browser("vivaldi", "Vivaldi", ("vivaldi", "vivaldi-stable"), r"Vivaldi\Application\vivaldi.exe", "Vivaldi.app/Contents/MacOS/Vivaldi", True),
    Browser("chrome", "Google Chrome", ("google-chrome", "google-chrome-stable"), r"Google\Chrome\Application\chrome.exe", "Google Chrome.app/Contents/MacOS/Google Chrome", False),
    Browser("edge", "Microsoft Edge", ("microsoft-edge", "microsoft-edge-stable"), r"Microsoft\Edge\Application\msedge.exe", "Microsoft Edge.app/Contents/MacOS/Microsoft Edge", False),
    Browser("brave", "Brave", ("brave", "brave-browser", "brave-browser-stable"), r"BraveSoftware\Brave-Browser\Application\brave.exe", "Brave Browser.app/Contents/MacOS/Brave Browser", True),
    Browser("chromium", "Chromium", ("chromium", "chromium-browser"), r"Chromium\Application\chrome.exe", "Chromium.app/Contents/MacOS/Chromium", True),
]


class NoBrowser(RuntimeError):
    """There is no browser to start, or it did not start."""


def program(browser):
    """Path of the installed browser's program, or None."""
    if sys.platform == "win32":
        roots = [os.environ.get(name) for name in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA")]
        paths = [Path(root) / browser.windows for root in roots if root]
    elif sys.platform == "darwin":
        paths = [root / browser.mac for root in (Path("/Applications"), Path.home() / "Applications")]
    else:
        return next((path for path in map(shutil.which, browser.commands) if path), None)
    return next((str(path) for path in paths if path.is_file()), None)


def installed_browsers():
    """The installed browsers in the order of BROWSERS."""
    return [browser for browser in BROWSERS if program(browser)]


def settings():
    """The user's settings as a dict, empty if there are none."""
    try:
        return json.loads(SETTINGS.read_text(encoding="utf-8"))
    except FileNotFoundError:
        return {}
    except ValueError as error:
        raise NoBrowser(f"{SETTINGS} is not valid JSON: {error}") from None


def save_setting(name, value):
    CONFIG.mkdir(parents=True, exist_ok=True)
    SETTINGS.write_text(json.dumps({**settings(), name: value}, indent=2) + "\n", encoding="utf-8")


def port():
    return int(os.environ.get("AGENT_WEB_RENDERER_PORT") or settings().get("port") or DEFAULT_PORT)


def chosen_browser():
    """The browser from the settings, else the first installed one."""
    key = settings().get("browser")
    installed = installed_browsers()
    if key:
        browser = next((browser for browser in BROWSERS if browser.key == key), None)
        if browser is None:
            raise NoBrowser(f"unknown browser {key!r} in {SETTINGS}; possible are {', '.join(b.key for b in BROWSERS)}")
        if browser not in installed:
            raise NoBrowser(f"{browser.name}, chosen as the agent browser, is not installed; `{NAME} browser list` shows the installed ones")
        return browser
    if not installed:
        raise NoBrowser(f"no agent browser: none of {', '.join(b.name for b in BROWSERS)} is installed")
    return installed[0]


def profile(browser):
    """The folder with the browser's agent profile. Each browser has its own, since they cannot read each other's."""
    return CONFIG / browser.key


def running_url():
    """DevTools WebSocket URL of the running agent browser, or None."""
    try:
        with urllib.request.urlopen(f"http://127.0.0.1:{port()}/json/version", timeout=2) as answer:
            return json.load(answer)["webSocketDebuggerUrl"]
    except (OSError, ValueError, KeyError):
        return None


def extensions_by_file(browser):
    """Whether the browser installs extensions named in files of the profile folder. On Windows only the registry does this, which would reach the user's own profile too."""
    return browser.linux_extensions if sys.platform.startswith("linux") else sys.platform == "darwin"


def prepare_profile(browser):
    """Create the profile folder if needed and name the extensions in it. Returns the store pages the user has to open for the ones the browser does not install by itself; only for a new profile."""
    folder = profile(browser)
    new = not (folder / "First Run").exists()
    folder.mkdir(parents=True, exist_ok=True)
    (folder / "First Run").touch()
    if not extensions_by_file(browser):
        return [STORE + key for key in EXTENSIONS] if new else []
    for key in EXTENSIONS:
        entry = folder / "External Extensions" / f"{key}.json"
        if not entry.exists():
            entry.parent.mkdir(exist_ok=True)
            entry.write_text(json.dumps({"external_update_url": UPDATE_URL}), encoding="utf-8")
    return []


@contextlib.contextmanager
def _start_lock():
    """Held while the browser starts, so that two agents never start it twice."""
    CACHE.mkdir(parents=True, exist_ok=True)
    fd = os.open(CACHE / "browser.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        while not try_lock(fd):
            time.sleep(0.1)
        yield
    finally:
        os.close(fd)


def start():
    """DevTools WebSocket URL of the agent browser, which is started first if it is not running."""
    if url := running_url():
        return url
    with _start_lock():
        if url := running_url():
            return url
        browser = chosen_browser()
        pages = prepare_profile(browser)
        command = [
            program(browser),
            f"--user-data-dir={profile(browser)}",
            f"--remote-debugging-port={port()}",
            "--remote-debugging-address=127.0.0.1",
            "--no-first-run",
            "--no-default-browser-check",
            # Wayland app id (X11: WM_CLASS), by which a window manager can tell this window from the user's own browser.
            f"--class={NAME}",
            *pages,
        ]
        env = dict(os.environ)
        # Without GTK_PATH, GTK 3 finds no modules from the profiles: Vivaldi 8.3 unloads GTK modules after start, and KDE's colorreload-gtk-module leaves a file monitor behind whose callback then points into unmapped code. The next colour change in Plasma crashed Vivaldi.
        env.pop("GTK_PATH", None)
        detached = {"creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP} if sys.platform == "win32" else {"start_new_session": True}
        subprocess.Popen(command, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **detached)
        deadline = time.monotonic() + START_SECONDS
        while time.monotonic() < deadline:
            if url := running_url():
                return url
            time.sleep(0.25)
        raise NoBrowser(f"{browser.name} did not open its DevTools port {port()} within {START_SECONDS} s")


def menu_entry():
    """Path of the entry in the application menu (Linux)."""
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "applications" / f"{NAME}.desktop"


def add_menu_entry():
    if not sys.platform.startswith("linux"):
        raise NoBrowser("the entry in the application menu is only available on Linux so far")
    # The absolute path, since the menu may have another PATH.
    command = shutil.which(NAME)
    if command is None:
        raise NoBrowser(f"{NAME} is not in PATH; install it first (see the README)")
    icon = Path(__file__).with_name("robot-badge.svg")
    entry = menu_entry()
    entry.parent.mkdir(parents=True, exist_ok=True)
    # Copied, because the package's own folder changes with every update.
    CONFIG.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(icon, CONFIG / "icon.svg")
    entry.write_text(f"""[Desktop Entry]
Type=Application
Name=Agent browser
Comment=Browser profile used by AI agents
Exec="{command}" browser
Icon={CONFIG / "icon.svg"}
StartupWMClass={NAME}
Categories=Network;WebBrowser;
""", encoding="utf-8")
    return entry


def choose(key):
    """Make the installed browser called key the agent browser."""
    if key not in [browser.key for browser in installed_browsers()]:
        raise NoBrowser(f"{key} is not installed; `{NAME} browser list` shows the installed browsers")
    save_setting("browser", key)


def browser_list():
    """The installed browsers as text, the one in use marked with an asterisk."""
    installed = installed_browsers()
    if not installed:
        return "no Chromium-based browser found"
    current = chosen_browser()
    return "\n".join(f"{'*' if browser == current else ' '} {browser.key:<9} {browser.name}: {program(browser)}" for browser in installed)


def run_with_browser(command):
    """Start the agent browser if needed, then become the command; on Windows, which cannot replace a process, wait for it."""
    start()
    path = shutil.which(command[0])
    if path is None:
        raise NoBrowser(f"{command[0]}: command not found")
    if sys.platform == "win32":
        sys.exit(subprocess.run([path, *command[1:]]).returncode)
    os.execv(path, command)


def main(arguments):
    parser = argparse.ArgumentParser(prog=f"{NAME} browser", description="Start the agent browser if it is not running, and print its DevTools URL. It is an installed Chromium-based browser with a profile of its own, in which the user can sign in for the agents.")
    actions = parser.add_subparsers(dest="action", metavar="ACTION")
    actions.add_parser("list", help="show the installed browsers; * marks the one in use")
    use = actions.add_parser("use", help="choose the browser; without a choice the first of the list is taken")
    use.add_argument("name", choices=[browser.key for browser in BROWSERS])
    run = actions.add_parser("exec", help="start the agent browser if needed, then run COMMAND, e.g. the Browser MCP server")
    run.add_argument("command", nargs=argparse.REMAINDER, metavar="COMMAND")
    menu = actions.add_parser("menu", help="add the agent browser to the application menu, or remove it (Linux)")
    menu.add_argument("change", choices=["add", "remove"])
    args = parser.parse_args(arguments)

    try:
        if args.action == "list":
            print(browser_list())
        elif args.action == "use":
            choose(args.name)
            print(browser_list())
        elif args.action == "menu" and args.change == "add":
            print(add_menu_entry())
        elif args.action == "menu":
            menu_entry().unlink(missing_ok=True)
        elif args.action == "exec":
            if not args.command:
                run.error("give a command to run")
            run_with_browser(args.command)
        else:
            print(start())
    except NoBrowser as error:
        sys.exit(f"{NAME}: {error}")
