"""One queue per sensitive site, shared by all agent-web-renderer processes of the user (every agent starts its own): one page at a time, and a pause between any two actions. On 2026-12-25 a handful of simultaneous requests earned the whole connection a temporary ban from Geizhals (HTTP 429 "Too Fast").

The queue is a lock on a file, which the system releases even if a process dies; the file's modification time says when the last action ended."""

import asyncio
import contextlib
import os
import re
import time
import urllib.parse
from dataclasses import dataclass

from .folders import CACHE

POLL_SECONDS = 0.1


@dataclass(frozen=True)
class Site:
    name: str
    hosts: re.Pattern
    pause: float


# Geizhals' country sites belong together: a ban applies to the connection, not to one address.
SITES = [Site("geizhals", re.compile(r"(^|\.)(geizhals\.(de|at|eu)|skinflint\.co\.uk|cenowarka\.pl)$"), 1.0)]


class Banned(Exception):
    pass


def paced_site(url):
    """The Site whose queue url belongs to, or None."""
    host = urllib.parse.urlsplit(url or "").hostname or ""
    return next((s for s in SITES if s.hosts.search(host)), None)


def check_ban(url, status):
    """Raise Banned if a paced site answered that there were too many requests, so that agents stop instead of trying again."""
    site = paced_site(url)
    if site and status == 429:
        raise Banned(f"{site.name} has temporarily banned this connection (HTTP 429, too many requests). Do not retry now, in no tool: tell the user and go on without this site")


def try_lock(fd):
    """True if the lock on the open file fd was free and is now held."""
    try:
        if os.name == "nt":
            import msvcrt
            os.lseek(fd, 0, os.SEEK_SET)
            msvcrt.locking(fd, msvcrt.LK_NBLCK, 1)
        else:
            import fcntl
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        return True
    except OSError:
        return False


class _Queue:
    """A place in the queue of a site. Call wait() and sleep that long until it returns 0; leaving starts the pause for the next one."""

    def __init__(self, site):
        self.site, self.held = site, False
        os.makedirs(CACHE, exist_ok=True)
        self.fd = os.open(CACHE / f"{site.name}.queue", os.O_RDWR | os.O_CREAT, 0o600)

    def __enter__(self):
        return self

    def wait(self):
        """Seconds until it is worth asking again, 0 when it is this caller's turn."""
        if not self.held:
            if not try_lock(self.fd):
                return POLL_SECONDS
            self.held = True
        rest = self.site.pause - (time.time() - os.fstat(self.fd).st_mtime)
        # Longer than the pause means that the clock was set back.
        return max(rest, 0) if rest <= self.site.pause else 0

    def __exit__(self, *_):
        if self.held:
            # Writing sets the modification time, on Windows too.
            os.lseek(self.fd, 0, os.SEEK_SET)
            os.write(self.fd, b".")
        os.close(self.fd)


@contextlib.asynccontextmanager
async def turn(url):
    """Hold the site's queue while url is loaded and read; nothing for other sites. Do not nest."""
    site = paced_site(url)
    if site is None:
        yield
        return
    with _Queue(site) as queue:
        while seconds := queue.wait():
            await asyncio.sleep(seconds)
        yield


@contextlib.contextmanager
def blocking_turn(url):
    """The same for code that runs in a thread."""
    site = paced_site(url)
    if site is None:
        yield
        return
    with _Queue(site) as queue:
        while seconds := queue.wait():
            time.sleep(seconds)
        yield


async def pause(url):
    """Before a further action (click, next page) on url within a turn."""
    site = paced_site(url)
    if site:
        await asyncio.sleep(site.pause)
