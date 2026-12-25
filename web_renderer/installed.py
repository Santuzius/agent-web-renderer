"""Reading pages with a browser the user has installed instead of Playwright's Chromium: invisible, with a throwaway profile, so without the user's sign-ins. Playwright starts and drives it like its own.

Not with Vivaldi (tried with 8.3 on 2026-12-25). Its tabs belong to its own interface: a new tab does not answer until it has been used, tabs behind others are not drawn, so that endless lists stop after their first entries without any error, and it crashes when several private sessions close at once.
"""

import contextlib
import sys
import weakref

from .browser import NoBrowser, installed_browsers, program

ARGUMENTS = ["--disable-gpu", "--disable-dev-shm-usage"]

PLATFORMS = {"win32": "Windows NT 10.0; Win64; x64", "darwin": "Macintosh; Intel Mac OS X 10_15_7"}

# The user agent of each browser started here: its real version, without the word "Headless". Playwright's Chromium is not among them.
_user_agents = weakref.WeakKeyDictionary()


def reading_browsers():
    """The installed browsers that can read pages, in the order in which they are tried."""
    return [browser for browser in installed_browsers() if browser.key != "vivaldi"]


async def launch(playwright):
    """Start an installed browser for reading. Raises NoBrowser if there is none or none of them starts."""
    failures = []
    for browser in reading_browsers():
        try:
            chromium = await playwright.chromium.launch(executable_path=program(browser), args=ARGUMENTS)
        except Exception as error:  # noqa: BLE001 - any failure means the next browser
            failures.append(f"{browser.name}: {str(error).splitlines()[0]}")
            continue
        major = chromium.version.split(".")[0]
        platform = PLATFORMS.get(sys.platform, "X11; Linux x86_64")
        _user_agents[chromium] = f"Mozilla/5.0 ({platform}) AppleWebKit/537.36 (KHTML, like Gecko) Chrome/{major}.0.0.0 Safari/537.36"
        return chromium
    raise NoBrowser("; ".join(failures) or "neither Chrome, Edge, Brave nor Chromium is installed")


def crashed(chromium):
    """Whether this is an installed browser that has ended."""
    return chromium in _user_agents and not chromium.is_connected()


@contextlib.asynccontextmanager
async def private_page(chromium, user_agent, prepare=None, **options):
    """A page in a private session of its own, with the options of Playwright's new_context; user_agent is for Playwright's Chromium, installed browsers have their own. prepare is awaited with the session before the page opens."""
    context = await chromium.new_context(user_agent=_user_agents.get(chromium, user_agent), **options)
    try:
        if prepare:
            await prepare(context)
        yield await context.new_page()
    finally:
        await context.close()
