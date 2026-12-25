"""The Markdown version many documentation sites offer of their own pages, cleaner than anything extracted from the HTML: asked for with the header `Accept: text/markdown` while the browser loads the page, else read from the page's <link rel="alternate" type="text/markdown">.

It never replaces the rendered page unseen: such a version is often made from the HTML before any JavaScript has run and then lacks lists that load later, so missing_lines() compares the two."""

import re

from .pacing import paced_site

ACCEPT = "text/markdown, text/html;q=0.9, */*;q=0.8"
# Share of the shown text the own version may lack: button labels, texts of the frame around the page.
MAX_MISSING = 0.1
TIMEOUT = 8000
ALTERNATE = """() => { const l = document.querySelector('link[rel~=alternate][type="text/markdown"]'); return l && new URL(l.href).origin === location.origin ? l.href : null; }"""


def wanted(url, o):
    """Only for plain reading: whoever chooses an extractor, works on the page or asks for its menus means the page as the browser shows it. Paced sites get no additional request."""
    return o["mode"] == "auto" and o["menus"] != "only" and not (o["keep_nav"] or o["pages"] or o["fill"] or o["select"] or o["click_rows"]) and paced_site(url) is None


async def fetch(context, url):
    """The Markdown at url, or None. Never raises, since the rendered page is there anyway."""
    try:
        response = await context.request.get(url, headers={"Accept": ACCEPT}, timeout=TIMEOUT)
        if response.ok and response.headers.get("content-type", "").lower().startswith(("text/markdown", "text/x-markdown")):
            return (await response.text()).strip() or None
    except Exception:  # noqa: BLE001
        pass
    return None


def _letters(text):
    """Only letters and digits, without link targets, so that the same sentence is equal in both versions whatever its markup."""
    return re.sub(r"[\W_]+", "", re.sub(r"\]\([^)]*\)|&\w+;", "", text)).lower()


def missing_lines(markdown, shown):
    """The lines of the shown page (as extracted) that the site's own version lacks, or None if they are too many to use it. Headings do not count, since pages add anchor texts to them ("Navigate to header"), nor do lines under 20 letters: numbers of steps, 'Copy'."""
    own, total, missing = _letters(markdown), 0, []
    for line in shown.split("\n"):
        letters = _letters(line)
        if len(letters) < 20 or letters.startswith("rpnav") or line.startswith("#"):
            continue
        total += len(letters)
        # Either end is enough: buttons and labels often stand in the same line.
        if letters not in own and letters[:40] not in own and letters[-40:] not in own:
            missing.append((len(letters), re.sub(r"\]\([^)]*\)|[\[*`]", "", line).strip()))
    if not total or sum(size for size, _ in missing) > MAX_MISSING * total:
        return None
    return [line for _, line in missing]
