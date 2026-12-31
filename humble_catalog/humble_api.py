import re
import socket
import subprocess
import time
from dataclasses import dataclass, field, replace
from email import policy
from email.parser import BytesParser
from pathlib import Path
from urllib.parse import urlsplit

import requests

from humble_catalog import rsc
from humble_catalog.library import MalformedLibrary
from humble_catalog.purchases import MalformedOrders, parse_orders
from humble_catalog.shapes import as_list, as_mapping, as_text

BASE = "https://www.humblebundle.com"
LIBRARY = f"{BASE}/home/library"
_AUTH_HOST = "auth.humblebundle.com"
# Humble's sign-in (auth.humblebundle.com) sets its session cookie with no
# expiry, and Chromium drops such cookies when the browser closes, so a
# sign-in was gone before any harvest could use it (measured 2026-11-24).
# The login window re-saves those cookies with this lifetime once Humble
# reports the sign-in; the server's own session limit still applies.
_KEEP_FOR = 30 * 24 * 3600
_LOGIN_WAIT = 15 * 60          # seconds the login window waits for a sign-in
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

        Politeness toward Humble is a property of the client rather than
        something each caller remembers.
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
    purchases: object = None   # [PurchaseLine] of orders not known yet, or
                               # None when the order history was not read
    purchases_error: object = None   # why not; safe to print
    files: dict = field(default_factory=dict)   # download id -> (platforms,
                                                # formats), sorted, lowercase
    files_error: object = None       # why some are missing; safe to print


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

# The order history is a plain page, asked for as its flight payload.
_ORDERS_JS = """async (page) => {
  const r = await fetch("/home/purchases?page=" + page,
                        {headers: {RSC: "1"}, credentials: "same-origin"});
  return {status: r.status, url: r.url, text: await r.text()};
}"""
# One purchase's own page: the only place that says what each file is.
_FILES_JS = """async (id) => {
  const r = await fetch("/home/library/" + encodeURIComponent(id),
                        {headers: {RSC: "1"}, credentials: "same-origin"});
  return {status: r.status, url: r.url, text: await r.text()};
}"""
_PRODUCT_ID = re.compile(r"[0-9a-f]{8}(-[0-9a-f]{4}){3}-[0-9a-f]{12}")
_MAX_ORDER_PAGES = 200         # six orders each; ends a count gone wrong

# Headers the replay carries over. The browser sets the rest itself, the
# multipart boundary included, which must match the body it builds.
_REPLAYED = ("accept", "next-action", "next-router-state-tree")

# The Library's filters at their neutral values (measured 2026-11-24). The
# harvest window is visible and the page may remember a search or "hide
# revealed"; replaying that would store a filtered view as the whole
# library, and its total would still pass check_complete.
_UNFILTERED = {"_1_query": "", "_1_sort": "mostRecent", "_1_hideRevealed": "false",
               "_1_hideExpired": "false", "_1_dateExpires": ""}


# Entries asked for per page. Large on purpose: Humble's "most recent"
# order is not stable between requests, so an entry can be served twice at
# a page boundary while another is never served, and check_complete then
# refuses the whole harvest. Fewer boundaries, fewer misses. Published
# measurements of an 8,235-entry library (2026-11, docs of
# github.com/GalacticHamster/Humble-Comic-Library): 250 per page lost one
# entry, 1,000 lost none, and 1,000 was the largest size tried.
_PAGE_SIZE = 1000


def _signed_out(url):
    return urlsplit(url or "").hostname == _AUTH_HOST


def _library_request(request):
    # The Library page makes other Server Action calls first, small
    # plain-text ones (measured 2026-11-24); the list call is the one whose
    # body is a form.
    return (request.method == "POST"
            and urlsplit(request.url).path == "/home/library"
            and "next-action" in request.headers
            and request.headers.get("content-type", "").startswith("multipart/form-data"))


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
            # An empty, failed answer can carry a total of 0 and so pass
            # check_complete; the page's own flag is the only tell.
            if found.get("success") is not True:
                raise MalformedLibrary(
                    "a library page did not report success; Humble may have "
                    "changed the page")
            return found["results"], as_mapping(found.get("pagination"))
    raise MalformedLibrary(
        "a library page held no library results; Humble may have changed the page")


def _fetch_pages(page, delay, page_size):
    request = _capture(page)
    arg = {"url": request.url,
           "headers": {k: v for k, v in request.headers.items() if k in _REPLAYED},
           "fields": [[name, _UNFILTERED.get(name, value)]
                      for name, value in _form_fields(request)],
           "limit": page_size}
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


def _orders_page(text):
    """(orders, page count) in one order history answer."""
    orders, pagination = {}, {}
    for found in rsc.resolved_dicts(text):
        if isinstance(found.get("lineItems"), list):
            # By id, as the payload may hold one order twice; one without
            # an id is kept for parse_orders to refuse by position.
            orders.setdefault(as_text(found.get("id")) or len(orders), found)
        elif "totalDocs" in found and not pagination:
            pagination = found
    if not orders and pagination.get("totalDocs") != 0:
        raise MalformedOrders("the page held no orders; Humble may have changed it")
    pages = pagination.get("totalPages")
    if not isinstance(pages, int) or isinstance(pages, bool):
        raise MalformedOrders("no page count; Humble may have changed the page")
    return list(orders.values()), pages


def _fetch_orders(page, delay, known):
    """The lines of every order not in `known`, newest order first.

    All or nothing: a caller storing half a first read would find the
    newest page known next time and never read the rest. Stops after a
    page that brings no new order, as the history lists the newest first
    and an order moved over from the old site arrives as a new one.
    """
    lines, seen, unread = [], set(), False
    for number in range(1, _MAX_ORDER_PAGES + 1):
        time.sleep(delay)
        answer = as_mapping(page.evaluate(_ORDERS_JS, number))
        if answer.get("status") != 200 or _signed_out(as_text(answer.get("url"))):
            raise MalformedOrders(f"order page {number} -> {answer.get('status')}")
        try:
            orders, pages = _orders_page(as_text(answer.get("text")) or "")
            found = parse_orders(orders)
        except MalformedOrders as exc:
            raise MalformedOrders(f"order page {number}: {exc}") from None
        ids = {line.order_id for line in found}
        lines.extend(line for line in found if line.order_id not in known | seen)
        # An empty set is a page of unfinished orders, which says nothing
        # about the pages after it.
        if ids and ids <= known:
            return lines
        seen |= ids
        unread = unread or bool(orders)
        if number >= pages:
            # Orders, but not one completed with a line: a renamed state
            # looks like this, and must not read as "nothing new".
            if unread and not seen:
                raise MalformedOrders("no completed order with a line; "
                                      "Humble may have changed the page")
            return lines
    raise MalformedOrders(f"more than {_MAX_ORDER_PAGES} order pages")


def _files_on(text):
    """{download id: (platforms, formats)} on one purchase's page."""
    files = {}
    for found in rsc.resolved_dicts(text):
        download_id = as_text(found.get("id"))
        # Only the entitlement itself carries both of these. Its file list
        # can be null (15 of 1,038, measured 2026-12-31): read, and empty.
        if (not download_id or "redeemable" not in found
                or not isinstance(found.get("downloads", ""), (list, type(None)))):
            continue
        platforms, formats = set(), set()
        for download in as_list(found.get("downloads")):
            download = as_mapping(download)
            platforms.add((as_text(download.get("platform")) or "").lower())
            for struct in as_list(download.get("downloadStruct")):
                formats.add((as_text(as_mapping(struct).get("name")) or "").lower())
        files[download_id] = (tuple(sorted(platforms - {""})),
                              tuple(sorted(formats - {""})))
    return files


def _fetch_files(page, delay, products):
    """(files, error): what each purchase in `products` holds.

    Stops at the first failure and keeps what it has: each page stands
    alone, and the next harvest asks again for the ones not read.
    """
    files = {}
    products = [p for p in products if _PRODUCT_ID.fullmatch(p)]
    if products:
        print(f"Reading what is in {len(products)} "
              f"purchase{'' if len(products) == 1 else 's'} not seen before...")
    for number, product in enumerate(products, 1):
        time.sleep(delay)
        try:
            answer = as_mapping(page.evaluate(_FILES_JS, product))
            if answer.get("status") != 200 or _signed_out(as_text(answer.get("url"))):
                return files, f"purchase page {number} -> {answer.get('status')}"
            found = _files_on(as_text(answer.get("text")) or "")
        except Exception as exc:      # by type alone: its text could quote a title
            return files, f"purchase page {number}: {type(exc).__name__}"
        if not found:
            return files, (f"purchase page {number} held no downloads; "
                           "Humble may have changed the page")
        files.update(found)
    return files, None


def _fetch_all(page, delay, page_size, known_orders, wanted=None):
    """The library, then what can only fail quietly: files and dates.

    Both are extras: losing them must not cost the harvest. An error this
    module wrote is safe to show; any other is named by its type alone,
    since its text could quote an order. `wanted(entitlements)` names the
    purchases whose files the caller does not know yet.
    """
    fetched = _fetch_pages(page, delay, page_size)
    if wanted is not None:
        files, error = _fetch_files(page, delay, wanted(fetched.entitlements))
        fetched = replace(fetched, files=files, files_error=error)
    try:
        return replace(fetched, purchases=_fetch_orders(page, delay, known_orders))
    except MalformedOrders as exc:
        return replace(fetched, purchases_error=str(exc))
    except Exception as exc:
        return replace(fetched, purchases_error=type(exc).__name__)


def fetch_library(profile_dir=".playwright-profile", delay=4.0, page_size=_PAGE_SIZE,
                  known_orders=frozenset(), wanted=None, _page=None):
    """Every library entitlement, fetched through the Library page itself.

    The Server Action id is a build hash that changes on Humble deploys,
    so nothing here knows it: the page makes its own request, and that
    request is replayed in the page with a larger page size. Completeness
    is the caller's check (library.check_complete) against total_docs.

    The same window then reads the pages of the purchases `wanted` names,
    and the order history for purchase dates, up to the orders in
    `known_orders`.
    """
    if _page is not None:
        return _fetch_all(_page, delay, page_size, known_orders, wanted)
    from playwright.sync_api import sync_playwright
    with sync_playwright() as p:
        # Visible, not headless: Humble answers every Library Server Action
        # from headless Chromium with 403, the page's own calls included
        # (measured 2026-11-24). The window closes when the fetch is done.
        ctx = p.chromium.launch_persistent_context(profile_dir, headless=False)
        try:
            page = ctx.pages[0] if ctx.pages else ctx.new_page()
            return _fetch_all(page, delay, page_size, known_orders, wanted)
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
    """Open a plain browser window for the user to sign in, and keep it.

    Google refuses sign-in inside automation-controlled browsers ("This
    browser or app may not be secure"), so the window is a normal launch
    of the same Chromium on the same profile, with nothing automated in
    it. It only listens on a local debugging port: once Humble's session
    check reports the sign-in, _keep_sign_in connects, re-saves Humble's
    browser-session cookies with an expiry, and closes the window."""
    exe = _chromium_path()
    port = _free_port()
    print("A normal browser window is opening.")
    print("  1. Sign in to HumbleBundle there - Google + TFA works normally.")
    print("  2. Wait: the window closes by itself once your sign-in is saved.")
    proc = subprocess.Popen(
        [exe, f"--user-data-dir={Path(profile_dir).resolve()}",
         f"--remote-debugging-port={port}", "--remote-debugging-address=127.0.0.1",
         "--no-first-run", "--no-default-browser-check", LIBRARY])
    _keep_sign_in(port, proc)
    proc.wait()


def _free_port():
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


def _cookies_to_keep(cookies, now):
    """Humble's browser-session cookies, re-dated to last _KEEP_FOR."""
    return [{**c, "expires": int(now) + _KEEP_FOR} for c in cookies
            if "humblebundle.com" in c.get("domain", "")
            and c.get("expires", -1) < 0]


def _wait_and_keep(ctx, proc, sleep=time.sleep, now=time.time, interval=3,
                   limit=_LOGIN_WAIT):
    """Poll the session check until signed in; then keep the sign-in.

    False when the user closes the window first, or after `limit` seconds.
    """
    for _ in range(int(limit / interval) + 1):
        if proc.poll() is not None:
            return False
        try:
            answer = ctx.request.get(f"{BASE}/api/auth/session-status")
            status = as_text(as_mapping(answer.json()).get("status")) if answer.ok else None
        except Exception:      # the window is mid-navigation or closing
            status = None
        if status is not None and status != "anonymous":
            ctx.add_cookies(_cookies_to_keep(ctx.cookies(), now()))
            return True
        sleep(interval)
    return False


def _keep_sign_in(port, proc):
    """Keep the sign-in, and never leave the debugging port behind.

    The window listens on a loopback debugging port only while this
    runs. Every path that does not end in a kept sign-in -- no connection,
    the 15-minute wait running out, an error -- closes the window, so the
    port never outlives the login.
    """
    from playwright.sync_api import sync_playwright
    kept = False
    try:
        with sync_playwright() as p:
            browser = None
            for _ in range(30):
                if proc.poll() is not None:
                    return
                try:
                    browser = p.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
                    break
                except Exception:
                    time.sleep(1)
            if browser is not None and _wait_and_keep(browser.contexts[0], proc):
                kept = True
                # browser.close() on a connected browser only disconnects;
                # this shuts Chromium down normally, so the cookies reach
                # the disk. The connection may drop mid-shutdown, which is
                # not a failure.
                try:
                    browser.new_browser_cdp_session().send("Browser.close")
                except Exception:
                    pass
    finally:
        if not kept and proc.poll() is None:
            proc.terminate()
    if kept:
        try:
            proc.wait(timeout=15)
        except subprocess.TimeoutExpired:
            proc.terminate()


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
