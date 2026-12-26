"""The agent browser: an installed Chromium-based browser with a profile of its own and a DevTools port on 127.0.0.1, started when it is needed. `agent-web-renderer browser --help` describes the command.

The profile lives in a folder of its own because Chromium-based browsers refuse a DevTools port on their default folder. The port only listens on 127.0.0.1, but any local program can drive this browser and use its sign-ins.

It ends by itself when nobody needs it, see ending.py. Uses the standard library only, so that it starts at once and without Playwright.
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

from . import ending
from .folders import CACHE, CONFIG, NAME
from .pacing import try_lock
from .window import can_hide, hide, minimised, show

DEFAULT_PORT = 9333
# The choice of a user who wants no agent browser.
NO_BROWSER = "none"
START_SECONDS = 20
SETTINGS = CONFIG / "settings.json"
STORE = "https://chromewebstore.google.com/detail/"
UPDATE_URL = "https://clients2.google.com/service/update2/crx"


@dataclass(frozen=True)
class Extension:
    """An extension of the agent profile. `key` is its name in the settings and on the command line, `store_id` its ID in the Chrome Web Store."""
    key: str
    name: str
    store_id: str
    purpose: str


# All of them are installed unless the user turns one off.
EXTENSIONS = [
    Extension("browser-mcp", "Browser MCP", "bjfgambnhccakkhmkepdoekmckoijdlc", "lets agents click and type in this browser"),
    Extension("consent-o-matic", "Consent-O-Matic", "mdjildafknihdffpkfmmpnpoiajfjnjd", "answers cookie banners"),
    Extension("fingerprint-spoofer", "Fingerprint Spoofer", "facgnnelgcipeopfbjcajpaibhhdjgcp", "makes it harder to recognise this browser"),
]


@dataclass(frozen=True)
class Browser:
    """A Chromium-based browser. `commands` are looked up in PATH (Linux), `windows` below the program folders, `mac` below the application folders."""
    key: str
    name: str
    commands: tuple
    windows: str
    mac: str
    # Whether the browser on Linux reads "External Extensions" in the profile folder. In Chromium's chrome_paths.cc only builds with Chromium's own branding do, so Google Chrome does not. Edge is closed source, but does (tested with version 159).
    linux_extensions: bool


# In the order in which they are taken if the user has not chosen one.
BROWSERS = [
    Browser("vivaldi", "Vivaldi", ("vivaldi", "vivaldi-stable"), r"Vivaldi\Application\vivaldi.exe", "Vivaldi.app/Contents/MacOS/Vivaldi", True),
    Browser("chrome", "Google Chrome", ("google-chrome", "google-chrome-stable"), r"Google\Chrome\Application\chrome.exe", "Google Chrome.app/Contents/MacOS/Google Chrome", False),
    Browser("edge", "Microsoft Edge", ("microsoft-edge", "microsoft-edge-stable"), r"Microsoft\Edge\Application\msedge.exe", "Microsoft Edge.app/Contents/MacOS/Microsoft Edge", True),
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


def reads_with_installed():
    """Whether pages are read with an installed browser (see installed.py) instead of Playwright's Chromium."""
    return (os.environ.get("AGENT_WEB_RENDERER_READING") or settings().get("reading")) == "installed"


def is_hidden():
    """Whether the user wants the agent browser out of the taskbar."""
    return bool(settings().get("hidden_from_taskbar"))


def chosen_browser():
    """The browser from the settings, else the first installed one."""
    key = settings().get("browser")
    if key == NO_BROWSER:
        raise NoBrowser(f"the user has chosen to have no agent browser; only they should change that (`{NAME} browser use KEY`)")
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


def wanted_extensions():
    """The extensions the user has not turned off."""
    off = settings().get("extensions_off", [])
    return [extension for extension in EXTENSIONS if extension.key not in off]


def prepare_profile(browser):
    """Create the profile folder if needed and name the wanted extensions in it. Returns the store pages of newly named ones if the browser does not install them by itself, so that the user can add them there.

    The files are written for every browser: where they are not read, they record which store pages have been shown, so that an extension the user did not add is not offered at every start."""
    folder = profile(browser)
    named = folder / "External Extensions"
    named.mkdir(parents=True, exist_ok=True)
    (folder / "First Run").touch()
    wanted = wanted_extensions()
    added = []
    for extension in EXTENSIONS:
        entry = named / f"{extension.store_id}.json"
        if extension not in wanted:
            entry.unlink(missing_ok=True)
        elif not entry.exists():
            entry.write_text(json.dumps({"external_update_url": UPDATE_URL}), encoding="utf-8")
            added.append(extension)
    return [] if extensions_by_file(browser) else [STORE + extension.store_id for extension in added]


@contextlib.contextmanager
def start_lock():
    """Held while the browser starts or ends, so that two agents never start it twice and nobody uses it while it closes."""
    CACHE.mkdir(parents=True, exist_ok=True)
    fd = os.open(CACHE / "browser.lock", os.O_RDWR | os.O_CREAT, 0o600)
    try:
        while not try_lock(fd):
            time.sleep(0.1)
        yield
    finally:
        os.close(fd)


def start(in_front=False):
    """DevTools WebSocket URL of the agent browser, which is started first if it is not running: minimised, unless in_front is set or the user has to add extensions."""
    ending.note_use()
    if ending.state() != ending.ENDING and (url := running_url()):
        return url
    with start_lock():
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
            # Keeps the sign-ins without "stay signed in": Chromium drops their cookies at its end unless the next start brings back the last session. Vivaldi does so by default.
            "--restore-last-session",
            # Wayland app id (X11: WM_CLASS), by which a window manager can tell this window from the user's own browser.
            f"--class={NAME}",
            *pages,
        ]
        env = dict(os.environ)
        # Without GTK_PATH, GTK 3 finds no modules from the profiles: Vivaldi 8.3 unloads GTK modules after start, and KDE's colorreload-gtk-module leaves a file monitor behind whose callback then points into unmapped code. The next colour change in Plasma crashed Vivaldi.
        env.pop("GTK_PATH", None)
        detached = {"creationflags": subprocess.DETACHED_PROCESS | subprocess.CREATE_NEW_PROCESS_GROUP} if sys.platform == "win32" else {"start_new_session": True}
        with contextlib.nullcontext() if in_front or pages else minimised(is_hidden()) as settle:
            subprocess.Popen(command, env=env, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL, **detached)
            deadline = time.monotonic() + START_SECONDS
            while time.monotonic() < deadline:
                if url := running_url():
                    if settle:
                        settle(port(), url)
                    ending.set_state(ending.HIDDEN if settle else ending.SHOWN)
                    ending.start_watching(port(), profile(browser), detached)
                    return url
                time.sleep(0.1)
        raise NoBrowser(f"{browser.name} did not open its DevTools port {port()} within {START_SECONDS} s")


def menu_entry():
    """Path of the entry in the application menu (Linux) or start menu (Windows)."""
    if sys.platform == "win32":
        return Path(os.environ["APPDATA"]) / "Microsoft" / "Windows" / "Start Menu" / "Programs" / "Agent browser.lnk"
    return Path(os.environ.get("XDG_DATA_HOME") or Path.home() / ".local" / "share") / "applications" / f"{NAME}.desktop"


def add_menu_entry():
    if sys.platform == "darwin":
        raise NoBrowser("the entry in the application menu is not available on macOS")
    # The absolute path, since the menu may have another PATH.
    command = shutil.which(NAME)
    if command is None:
        raise NoBrowser(f"{NAME} is not in PATH; install it first (see the README)")
    entry = menu_entry()
    entry.parent.mkdir(parents=True, exist_ok=True)
    if sys.platform == "win32":
        write_shortcut(entry, command, program(chosen_browser()))
    else:
        write_desktop_file(entry, command)
    return entry


def write_shortcut(entry, command, icon):
    """A Windows shortcut that runs `COMMAND browser show` with a minimised console window and the browser's own icon."""
    # Windows has no program of its own for this besides its scripting object. The values come as environment variables, so that no path has to be quoted.
    script = "$s = (New-Object -ComObject WScript.Shell).CreateShortcut($env:ENTRY); $s.TargetPath = $env:TARGET; $s.Arguments = 'browser show'; $s.IconLocation = $env:ICON + ',0'; $s.WindowStyle = 7; $s.Description = 'Browser profile used by AI agents'; $s.Save()"
    env = {**os.environ, "ENTRY": str(entry), "TARGET": command, "ICON": icon}
    result = subprocess.run(["powershell", "-NoProfile", "-NonInteractive", "-Command", script], env=env, stdin=subprocess.DEVNULL, capture_output=True, text=True)
    if result.returncode or not entry.exists():
        raise NoBrowser(f"could not write {entry}: {result.stderr.strip()}")


def write_desktop_file(entry, command):
    # The icon is copied, because the package's own folder changes with every update.
    CONFIG.mkdir(parents=True, exist_ok=True)
    shutil.copyfile(Path(__file__).with_name("robot-badge.svg"), CONFIG / "icon.svg")
    entry.write_text(f"""[Desktop Entry]
Type=Application
Name=Agent browser
Comment=Browser profile used by AI agents
Exec="{command}" browser show
Icon={CONFIG / "icon.svg"}
StartupWMClass={NAME}
Categories=Network;WebBrowser;
""", encoding="utf-8")


def choose(key):
    """Make the installed browser called key the agent browser, or have none."""
    if key != NO_BROWSER and key not in [browser.key for browser in installed_browsers()]:
        raise NoBrowser(f"{key} is not installed; `{NAME} browser list` shows the installed browsers")
    save_setting("browser", key)


def switch_extension(key, on):
    """Turn an extension of the agent profile on or off, from the browser's next start."""
    off = {name for name in settings().get("extensions_off", []) if name != key}
    save_setting("extensions_off", sorted(off if on else off | {key}))


def extension_list():
    """The extensions as text, those turned on marked with an asterisk."""
    wanted = wanted_extensions()
    return "\n".join(f"{'*' if extension in wanted else ' '} {extension.key:<20} {extension.purpose}" for extension in EXTENSIONS)


def set_hidden(on):
    """Keep the window of the agent browser out of the taskbar, or in it, at once."""
    if on and not can_hide():
        raise NoBrowser("hiding from the taskbar works on KDE Plasma only")
    save_setting("hidden_from_taskbar", on)
    if can_hide():
        hide(on)


def overview():
    """The settings and what can be chosen, for programs such as Riggy. `browser` is null while the first of `browsers` is taken without a choice, `hidden_from_taskbar` where that is not possible."""
    wanted = wanted_extensions()
    return {
        "browsers": [{"key": browser.key, "name": browser.name} for browser in installed_browsers()],
        "browser": settings().get("browser"),
        "extensions": [
            {"key": extension.key, "name": extension.name, "purpose": extension.purpose, "on": extension in wanted}
            for extension in EXTENSIONS
        ],
        "hidden_from_taskbar": is_hidden() if can_hide() else None,
    }


def browser_list():
    """The installed browsers as text, the one in use marked with an asterisk."""
    installed = installed_browsers()
    if not installed:
        return "no Chromium-based browser found"
    current = None if settings().get("browser") == NO_BROWSER else chosen_browser()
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
    parser = argparse.ArgumentParser(prog=f"{NAME} browser", description="Start the agent browser minimised if it is not running, and print its DevTools URL. It is an installed Chromium-based browser with a profile of its own, in which the user can sign in for the agents.")
    actions = parser.add_subparsers(dest="action", metavar="ACTION")
    front = actions.add_parser("show", help="bring the agent browser to the front, started if needed, with URL in a new tab if given")
    front.add_argument("url", nargs="?", metavar="URL")
    actions.add_parser("list", help="show the installed browsers; * marks the one in use")
    use = actions.add_parser("use", help="choose the browser, or `none`; without a choice the first of the list is taken")
    use.add_argument("name", choices=[*(browser.key for browser in BROWSERS), NO_BROWSER])
    run = actions.add_parser("exec", help="start the agent browser if needed, then run COMMAND, e.g. the Browser MCP server")
    run.add_argument("command", nargs=argparse.REMAINDER, metavar="COMMAND")
    extensions = actions.add_parser("extensions", help="show the extensions of the agent profile, * marks those turned on; `extensions off NAME` turns one off from the next start")
    extensions.add_argument("change", nargs="?", choices=["on", "off"])
    extensions.add_argument("name", nargs="?", choices=[extension.key for extension in EXTENSIONS])
    taskbar = actions.add_parser("taskbar", help="`hide` keeps the window out of the taskbar, `show` brings it back there (KDE Plasma only)")
    taskbar.add_argument("change", choices=["hide", "show"])
    actions.add_parser("settings", help="print the settings and what can be chosen as JSON, for other programs")
    reading = actions.add_parser("reading", help="choose what reads pages invisibly: `playwright` (its own Chromium, the default) or `installed` (Chrome, Edge, Brave or Chromium)")
    reading.add_argument("way", nargs="?", choices=["playwright", "installed"])
    menu = actions.add_parser("menu", help="add the agent browser to the application menu, or remove it (Linux, Windows)")
    menu.add_argument("change", choices=["add", "remove"])
    args = parser.parse_args(arguments)

    try:
        if args.action == "list":
            print(browser_list())
        elif args.action == "use":
            choose(args.name)
            print(browser_list())
        elif args.action == "extensions":
            if args.change:
                if not args.name:
                    extensions.error("give the name of an extension")
                switch_extension(args.name, args.change == "on")
            print(extension_list())
        elif args.action == "taskbar":
            set_hidden(args.change == "hide")
        elif args.action == "settings":
            print(json.dumps(overview()))
        elif args.action == "reading":
            if args.way:
                save_setting("reading", args.way)
            print("installed" if reads_with_installed() else "playwright")
        elif args.action == "menu" and args.change == "add":
            print(add_menu_entry())
        elif args.action == "menu":
            menu_entry().unlink(missing_ok=True)
        elif args.action == "show":
            url = start(in_front=True)
            ending.set_state(ending.SHOWN)
            show(port(), url, args.url, is_hidden())
        elif args.action == "exec":
            if not args.command:
                run.error("give a command to run")
            run_with_browser(args.command)
        else:
            print(start())
    except (NoBrowser, OSError) as error:
        sys.exit(f"{NAME}: {error}")
