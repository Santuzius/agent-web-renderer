"""`agent-web-renderer compare`: reads the same pages with Playwright's Chromium and with an installed browser and compares the text, to find out whether the installed browser can replace it. The texts are kept, so that differences can be looked at."""

import argparse
import asyncio
import difflib
import re
import tempfile
import time
from pathlib import Path

from .folders import NAME
from .render import Renderer

# Name, address and render options; one page for each thing the reading can do.
PAGES = [
    ("plain page", "https://example.com/", {}),
    ("long article", "https://de.wikipedia.org/wiki/Freiburg_im_Breisgau", {}),
    ("news portal", "https://www.heise.de/", {}),
    ("built by script", "https://quotes.toscrape.com/js/", {}),
    ("endless scrolling", "https://quotes.toscrape.com/scroll", {"scroll": 3}),
    ("pagination", "https://quotes.toscrape.com/js/", {"pages": 3}),
    ("search form", "https://de.wikipedia.org/wiki/Spezial:Suche", {"fill": {"#searchText input, input[name=search]": "Drehstrommotor"}, "submit": True}),
    ("drop-down list", "https://the-internet.herokuapp.com/dropdown", {"select": {"#dropdown": "Option 2"}, "mode": "html"}),
    ("rows opening a window", "https://the-internet.herokuapp.com/windows", {"click_rows": ".example a"}),
    ("frames", "https://the-internet.herokuapp.com/nested_frames", {}),
    ("frame of another site", "https://www.w3schools.com/html/html_iframe.asp", {}),
    ("web components", "https://the-internet.herokuapp.com/shadowdom", {}),
    ("loaded after a click", "https://the-internet.herokuapp.com/dynamic_loading/2", {"expand_pattern": "Start"}),
    ("PDF", "https://www.w3.org/WAI/ER/tests/xhtml/testfiles/resources/pdf/dummy.pdf", {}),
    ("PDF without .pdf in the address", "https://arxiv.org/pdf/1209.3963", {"max_length": 5000}),
    ("broken certificate", "https://self-signed.badssl.com/", {}),
    ("missing page", "https://the-internet.herokuapp.com/status_codes/404-missing", {}),
]
# From this similarity on, the two texts count as equal: portals change between two visits.
SAME = 0.95


def similarity(old, new):
    """Share of the words that both texts have in the same order, from 0 to 1."""
    words = [re.findall(r"\w+", text) for text in (old, new)]
    return difflib.SequenceMatcher(None, *words, autojunk=False).ratio() if max(map(len, words)) < 4000 else difflib.SequenceMatcher(None, *(text.splitlines() for text in (old, new)), autojunk=False).ratio()


async def read(renderer, url, options):
    """The text read, with rows and errors as part of it, and the seconds it took."""
    start = time.monotonic()
    try:
        # Without the agent browser, which would hide a bot check.
        result = await renderer.render(url, **{"browser": "headless", "max_length": 0, **options})
        text = "\n".join([f"# {result['title']}", result["content"], *(" -> ".join(row) for row in result["rows"]), "", "Notes:", *result["notes"]])
    except Exception as error:  # noqa: BLE001 - an error is a result here
        text = f"ERROR {str(error).splitlines()[0]}"
    return text, time.monotonic() - start


async def compare(pages, folder):
    ways = [Renderer(installed_browser=False), Renderer(installed_browser=True)]
    differences = 0

    async def one(number, name, url, options):
        nonlocal differences
        (old, old_seconds), (new, new_seconds) = [await read(way, url, options) for way in ways]
        for way, text in (("old", old), ("new", new)):
            (folder / f"{number:02}-{way}.md").write_text(text, encoding="utf-8")
        same = similarity(old, new)
        differences += same < SAME
        print(f"{'same     ' if same >= SAME else 'DIFFERENT'} {number:02} {name[:32]:<32} {same:4.0%}  {len(old):>7} {len(new):>7} characters  {old_seconds:5.1f} {new_seconds:5.1f} s", flush=True)

    try:
        started = time.monotonic()
        for name, way in (("old", ways[0]), ("new", ways[1])):
            print(f"{name}: Chromium {(await way.get()).version}{f', {way.fallback}' if way.fallback else ''}, started in {time.monotonic() - started:.1f} s", flush=True)
            started = time.monotonic()
        await asyncio.gather(*(one(number, *page) for number, page in enumerate(pages, 1)))
    finally:
        for way in ways:
            await way.close()
    print(f"\n{len(pages) - differences} of {len(pages)} pages the same; texts in {folder}")


def main(arguments):
    parser = argparse.ArgumentParser(prog=f"{NAME} compare", description="Read pages with Playwright's Chromium (old) and with an installed browser (new) and compare the text.")
    parser.add_argument("url", nargs="*", help="pages to compare instead of the built-in test pages")
    parser.add_argument("--out", metavar="FOLDER", help="where the texts go (default: a new temporary folder)")
    args = parser.parse_args(arguments)
    folder = Path(args.out or tempfile.mkdtemp(prefix=f"{NAME}-compare-"))
    folder.mkdir(parents=True, exist_ok=True)
    pages = [(url.split("//")[-1], url, {}) for url in args.url] or PAGES
    asyncio.run(compare(pages, folder))
