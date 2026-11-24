import subprocess
import time
from dataclasses import dataclass
from email import policy
from email.parser import BytesParser
from pathlib import Path
from urllib.parse import urlsplit

import requests

from humble_catalog import rsc
from humble_catalog.library import MalformedLibrary
from humble_catalog.shapes import as_list, as_mapping, as_text

BASE = "https://www.humblebundle.com"
LIBRARY = f"{BASE}/home/library"
_AUTH_HOST = "auth.humblebundle.com"
UA = {"User-Agent": "HumbleCatalog/1.0"}

class NotLoggedIn(Exception):
    pass

class HumbleClient:
    def __init__(self, cookies, delay=4.0, http=None):
        self.delay = delay
        self._last = None
        if http is None:
            http = requests.Session()
            http.headers.update(UA)
            for name, value in cookies.items():
                http.cookies.set(name, value, domain="www.humblebundle.com")
        self.http = http

    def _wait(self):
        """Hold off until `delay` has passed since the last request.

        Shared by _get and get_page so politeness toward Humble is a
        property of the client rather than something each caller
        remembers.
        """
        if self._last is not None:
            wait = self._last + self.delay - time.monotonic()
            if wait > 0:
                time.sleep(wait)

    def _get(self, path, **kwargs):
        self._wait()
        resp = self.http.get(f"{BASE}{path}", timeout=30, **kwargs)
        self._last = time.monotonic()
        if resp.status_code != 200 or "json" not in resp.headers.get("Content-Type", ""):
            raise NotLoggedIn(f"GET {path} -> {resp.status_code}")
        return resp.json()

    def get_page(self, path):
        """The HTML body of a page on the Humble site.

        The HTML sibling of _get, for the one page whose data is embedded
        in markup rather than served as JSON. It cannot check the content
        type the way _get does -- HTML is the expected answer -- so a
        non-200 is the only signal available here; a signed-out session is
        caught by logged_in() before this is ever called.
        """
        self._wait()
        resp = self.http.get(f"{BASE}{path}", timeout=30)
        self._last = time.monotonic()
        if resp.status_code != 200:
            raise NotLoggedIn(f"GET {path} -> {resp.status_code}")
        return resp.text

    def logged_in(self):
        """True when Humble's session check names a signed-in session.

        Anything it cannot read -- a non-200, HTML, a missing or non-text
        status -- counts as signed out: a login window is a cheaper
        mistake than a harvest started on a dead session.
        """
        try:
            answer = self._get("/api/auth/session-status")
        except (NotLoggedIn, ValueError):
            return False
        status = as_text(as_mapping(answer).get("status"))
        return status is not None and status != "anonymous"

@dataclass(frozen=True)
class LibraryFetch:
    entitlements: list         # resolved result dicts, in page order
    total_docs: object         # pagination.totalDocs as Humble sent it


# Runs inside the Library page, so the request carries the page's own
# cookies, origin and Server Action id. Only the page number and size
# change from the request the page made itself.
_REPLAY_JS = """async ({url, headers, fields, page, limit}) => {
  const body = new FormData();
  for (const [name, value] of fields) body.append(name, value);
  body.set("_1_page", String(page));
  body.set("_1_limit", String(limit));
  const r = await fetch(url, {method: "POST", headers, body,
                              credentials: "same-origin"});
  return {status: r.status, url: r.url, text: await r.text()};
}"""

# Headers the replay carries over. The browser sets the rest itself, the
# multipart boundary included, which must match the body it builds.
_REPLAYED = ("accept", "next-action", "next-router-state-tree")


def _signed_out(url):
    return urlsplit(url or "").hostname == _AUTH_HOST


def _library_request(request):
    return (request.method == "POST"
            and urlsplit(request.url).path == "/home/library"
            and "next-action" in request.headers)


def _form_fields(request):
    """The captured request's form fields, as [name, value] pairs."""
    ctype = request.headers.get("content-type", "")
    if not ctype.startswith("multipart/form-data"):
        raise MalformedLibrary(
            "the library request is not a form; Humble may have changed the page")
    message = BytesParser(policy=policy.HTTP).parsebytes(
        b"Content-Type: " + ctype.encode("latin-1") + b"\r\n\r\n"
        + (request.post_data_buffer or b""))
    fields = []
    for part in message.iter_parts():
        name = part.get_param("name", header="content-disposition")
        if name is None or part.get_filename() is not None:
            raise MalformedLibrary(
                "the library request holds a field this client cannot replay")
        fields.append([name, part.get_content()])
    if not fields:
        raise MalformedLibrary(
            "the library request is an empty form; Humble may have changed the page")
    return fields


def _capture(page, wait_ms=30_000, step_ms=250):
    """Open the Library and return the Server Action request it makes."""
    seen = []
    page.on("request", lambda r: seen.append(r) if _library_request(r) else None)
    page.goto(LIBRARY, wait_until="domcontentloaded")
    for _ in range(wait_ms // step_ms):
        # Checked on every step, not once after goto: an expired session
        # loads the Library first and the app itself then redirects to the
        # auth host a few seconds later (measured 2026-11-24).
        if _signed_out(page.url):
            raise NotLoggedIn("HumbleBundle session missing or expired")
        if seen:
            break
        page.wait_for_timeout(step_ms)
    if _signed_out(page.url):
        raise NotLoggedIn("HumbleBundle session missing or expired")
    if not seen:
        raise MalformedLibrary(
            "the library page made no library request; Humble may have changed the page")
    return seen[0]


def _library_page(text):
    """The results and pagination in one Server Action answer."""
    for found in rsc.resolved_dicts(text):
        if isinstance(found.get("results"), list):
            return found["results"], as_mapping(found.get("pagination"))
    raise MalformedLibrary(
        "a library page held no library results; Humble may have changed the page")


def _fetch_pages(page, delay, page_size):
    request = _capture(page)
    arg = {"url": request.url,
           "headers": {k: v for k, v in request.headers.items() if k in _REPLAYED},
           "fields": _form_fields(request), "limit": page_size}
    entitlements, ids, total_docs = [], set(), None
    number = 1
    while True:
        if number > 1:
            time.sleep(delay)
        answer = as_mapping(page.evaluate(_REPLAY_JS, {**arg, "page": number}))
        if answer.get("status") != 200 or _signed_out(as_text(answer.get("url"))):
            raise NotLoggedIn(
                f"library page {number} -> {answer.get('status')}; "
                "the HumbleBundle session may have expired")
        results, pagination = _library_page(as_text(answer.get("text")) or "")
        total_docs = pagination.get("totalDocs", total_docs)
        new = [r for r in as_list(results)
               if as_mapping(r).get("id") not in ids]
        ids.update(as_mapping(r).get("id") for r in new)
        entitlements.extend(new)
        total_pages = pagination.get("totalPages")
        # A page that adds nothing ends the walk as surely as an empty
        # one: a server ignoring the page number would loop forever.
        # check_complete then says whether anything is missing.
        if not new or (isinstance(total_pages, int) and number >= total_pages):
            break
        number += 1
    return LibraryFetch(entitlements=entitlements, total_docs=total_docs)


def fetch_library(profile_dir=".playwright-profile", delay=4.0, page_size=100,
                  _page=None):
    """Every library entitlement, fetched through the Library page itself.

    The Server Action id is a build hash that changes on Humble deploys,
    so nothing here knows it: the page makes its own request, and that
    request is replayed in the page with a larger page size. Completeness
    is the caller's check (library.check_complete) against total_docs.
    """
    if _page is not None:
        return _fetch_pages(_page, delay, page_size)
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(profile_dir, headless=True)
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            return _fetch_pages(page, delay, page_size)
        finally:
            ctx.close()


def get_cookies(profile_dir=".playwright-profile"):
    """Read the saved session cookies from the persistent profile (headless)."""
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        ctx = p.chromium.launch_persistent_context(profile_dir, headless=True)
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            page.goto(f"{BASE}/home/library", wait_until="domcontentloaded")
            return {c["name"]: c["value"] for c in ctx.cookies()}
        finally:
            ctx.close()

def manual_login(profile_dir=".playwright-profile"):
    """Open a plain, NON-automated browser for the user to log in.

    Google refuses sign-in inside automation-controlled browsers ("This
    browser or app may not be secure"), so the login window must be a normal
    subprocess launch of the same Chromium binary on the same profile - no
    DevTools connection, nothing for Google to detect. The session it saves
    is then reused by the automated headless runs."""
    exe = _chromium_path()
    print("A normal (non-automated) browser window is opening.")
    print("  1. Log in to HumbleBundle there - Google + TFA works normally.")
    print("  2. When you can see your Humble library, CLOSE the browser window.")
    proc = subprocess.Popen(
        [exe, f"--user-data-dir={Path(profile_dir).resolve()}",
         "--no-first-run", "--no-default-browser-check",
         LIBRARY])
    proc.wait()


def _chromium_path():
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        return p.chromium.executable_path

def ensure_login(profile_dir=".playwright-profile", allow_login=True):
    client = HumbleClient(get_cookies(profile_dir))
    if client.logged_in():
        return client
    if not allow_login:
        # The viewer's job runner passes allow_login=False. manual_login
        # opens a browser window and then blocks on proc.wait(), which a
        # background child process can neither show nor explain -- it would
        # read as a slow fetch that never ends. Failing here lets the page
        # say "session expired" and offer the terminal handoff instead.
        # Same rule /api/choice-preview already follows.
        raise NotLoggedIn("HumbleBundle session missing or expired")
    print("HumbleBundle session missing or expired.")
    manual_login(profile_dir)
    client = HumbleClient(get_cookies(profile_dir))
    if not client.logged_in():
        raise SystemExit(
            "Still not logged in. Re-run this command and make sure you reach "
            "your Humble library page before closing the browser window.")
    print("Login saved. Future runs will not need this step.")
    return client


def login(profile_dir=".playwright-profile"):
    """The `login` command: ensure_login, but never silent.

    With a live session ensure_login returns without a word, which after
    a viewer handoff reads as "the promised window never opened".
    """
    if HumbleClient(get_cookies(profile_dir)).logged_in():
        print("Already logged in to HumbleBundle; nothing to do.")
        return
    ensure_login(profile_dir)
