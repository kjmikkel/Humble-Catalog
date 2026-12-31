import json
from unittest.mock import Mock

import pytest

from humble_catalog import humble_api
from humble_catalog.humble_api import HumbleClient, LibraryFetch, NotLoggedIn
from humble_catalog.library import MalformedLibrary

LIB = "https://www.humblebundle.com/home/library"
AUTH = "https://auth.humblebundle.com/login?goto=%2Fhome%2Flibrary"
BOUNDARY = "----ExampleFormBoundary7x"
FIELDS = [("_1_requestId", "req-0001"), ("_1_query", ""), ("_1_sort", "mostRecent"),
          ("_1_cursor", ""), ("_1_page", "1"), ("_1_limit", "24"),
          ("0", '["$K1","bound-argument-example"]')]


def _resp(payload, status=200, ctype="application/json"):
    r = Mock()
    r.status_code = status
    r.headers = {"Content-Type": ctype}
    r.json = Mock(return_value=payload)
    return r


# --- the session check ------------------------------------------------

def _client(resp):
    http = Mock()
    http.get.return_value = resp
    return HumbleClient({}, delay=0, http=http), http


def test_logged_in_is_false_for_anonymous():
    client, http = _client(_resp({"status": "anonymous"}))
    assert client.logged_in() is False
    assert http.get.call_args.args[0].endswith("/api/auth/session-status")


def test_logged_in_is_true_for_the_signed_in_status():
    client, _ = _client(_resp({"status": "authenticated"}))
    assert client.logged_in() is True


def test_logged_in_is_false_for_a_non_json_answer():
    client, _ = _client(_resp(None, ctype="text/html"))
    assert client.logged_in() is False


@pytest.mark.parametrize("payload", [{}, {"status": None}, ["anonymous"], None])
def test_logged_in_is_false_for_a_status_it_cannot_read(payload):
    client, _ = _client(_resp(payload))
    assert client.logged_in() is False


def test_throttle_sleeps_between_requests(monkeypatch):
    sleeps = []
    monkeypatch.setattr("time.sleep", lambda s: sleeps.append(s))
    monkeypatch.setattr("time.monotonic", lambda: 100.0)
    http = Mock()
    http.get.return_value = _resp({"status": "anonymous"})
    client = HumbleClient({}, delay=4.0, http=http)
    client.logged_in()
    client.logged_in()
    assert sleeps and abs(sleeps[0] - 4.0) < 0.01


# --- the browser-side library fetch -----------------------------------

def _form(fields=FIELDS):
    parts = [f'--{BOUNDARY}\r\nContent-Disposition: form-data; name="{k}"\r\n\r\n'
             f"{v}\r\n" for k, v in fields]
    return ("".join(parts) + f"--{BOUNDARY}--\r\n").encode()


class FakeRequest:
    def __init__(self, url=LIB, method="POST", action=True,
                 ctype=f"multipart/form-data; boundary={BOUNDARY}", body=None):
        self.url, self.method = url, method
        self.headers = {"accept": "text/x-component", "content-type": ctype,
                        "next-router-state-tree": "%5B%22%22%5D"}
        if action:
            self.headers["next-action"] = "7f00example"
        self.post_data_buffer = _form() if body is None else body


class FakePage:
    """What fetch_library uses of a Playwright page, and nothing else."""

    def __init__(self, answers, final_url=LIB, requests=None, later_url=None,
                 order_answers=None, file_answers=()):
        self.url = "about:blank"
        self.final_url = final_url
        self.later_url = later_url      # where the app's own redirect lands
        self.answers = list(answers)
        # Measured 2026-11-24: the page makes two small plain-text Server
        # Action calls before the library's form request.
        self.requests = [FakeRequest(method="GET", action=False),
                         FakeRequest(ctype="text/plain;charset=UTF-8", body=b"[]"),
                         FakeRequest()] if requests is None else requests
        self.handlers = []
        self.args = []
        self.waited = 0
        self.order_answers = ([_orders_answer(["o1"])] if order_answers is None
                              else list(order_answers))
        self.order_pages = []
        self.file_answers = list(file_answers)
        self.file_pages = []

    def on(self, event, handler):
        assert event == "request"
        self.handlers.append(handler)

    def goto(self, url, **_):
        assert url == LIB
        self.url = self.final_url
        for request in self.requests:
            for handler in self.handlers:
                handler(request)

    def wait_for_timeout(self, ms):
        self.waited += ms
        if self.later_url:
            self.url = self.later_url

    def evaluate(self, script, arg):
        if script == humble_api._ORDERS_JS:
            self.order_pages.append(arg)
            answer = self.order_answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer
        if script == humble_api._FILES_JS:
            self.file_pages.append(arg)
            answer = self.file_answers.pop(0)
            if isinstance(answer, Exception):
                raise answer
            return answer
        assert script == humble_api._REPLAY_JS
        self.args.append(arg)
        return self.answers.pop(0)


ORDERS = "https://www.humblebundle.com/home/purchases"


def _orders_answer(ids, total_pages=1, status=200, url=ORDERS, unfinished=()):
    """One order history page; ids in `unfinished` are cancelled orders."""
    orders = [{"id": i, "orderState": "Cancelled" if i in unfinished else "Complete",
               "completedAt": "2026-12-02T10:00:00.000Z",
               "lineItems": [{"name": {"en": f"Example Bundle {i}"}}]} for i in ids]
    text = "0:" + json.dumps({"orders": orders, "pagination": {
        "page": 1, "totalPages": total_pages, "totalDocs": 9}}) + "\n"
    return {"status": status, "url": url, "text": text}


def _entry(n):
    return {"id": f"ent-{n}", "contentId": f"example_{n}", "title": f"Example {n}",
            "subTitle": "$undefined", "type": "download_drm_free"}


def _answer(ids, total_pages=5, total_docs=3, status=200, url=LIB):
    # The results list sits in a row of its own, as Humble sends it, so
    # the page has to resolve a reference to find it.
    text = ("0:" + json.dumps({"results": "$1", "success": True,
                               "pagination": {"page": 1, "totalPages": total_pages,
                                              "totalDocs": total_docs}}) + "\n"
            + "1:" + json.dumps([_entry(n) for n in ids]) + "\n")
    return {"status": status, "url": url, "text": text}


def _fetch(page, **kw):
    kw.setdefault("delay", 0)
    return humble_api.fetch_library(_page=page, **kw)


def test_fetch_library_pages_until_an_empty_page():
    page = FakePage([_answer([1, 2]), _answer([3]), _answer([])])
    got = _fetch(page)
    assert isinstance(got, LibraryFetch)
    assert [e["id"] for e in got.entitlements] == ["ent-1", "ent-2", "ent-3"]
    assert got.entitlements[0]["subTitle"] is None       # resolved, not "$undefined"
    assert got.total_docs == 3
    assert [(a["page"], a["limit"]) for a in page.args] == [(1, 1000), (2, 1000), (3, 1000)]
    sent = page.args[0]
    assert sent["url"] == LIB
    assert ["0", '["$K1","bound-argument-example"]'] in sent["fields"]
    assert sent["headers"]["next-action"] == "7f00example"
    assert "content-type" not in sent["headers"]


def test_a_full_page_stays_well_inside_the_payload_budget():
    # A page ten times larger must not trip rsc.BUDGET, which refuses the
    # whole harvest. Entries here are padded past any real one's size.
    ids = list(range(1000))
    answer = _answer(ids, total_pages=1, total_docs=1000)
    padded = [{**_entry(n), "entitlements": {"keys": [], "downloads": [
        {f"field{i}": None for i in range(100)}]}} for n in ids]
    head = answer["text"].split("\n")[0]
    answer["text"] = head + "\n1:" + json.dumps(padded) + "\n"
    assert len(_fetch(FakePage([answer])).entitlements) == 1000


def test_fetch_library_stops_at_total_pages():
    page = FakePage([_answer([1, 2], total_pages=2), _answer([3], total_pages=2)])
    assert len(_fetch(page).entitlements) == 3
    assert len(page.args) == 2


def test_fetch_library_stops_when_a_page_brings_nothing_new():
    # A server that ignores the page number would otherwise be paged forever.
    page = FakePage([_answer([1, 2]), _answer([1, 2])])
    assert len(_fetch(page).entitlements) == 2
    assert len(page.args) == 2


def test_fetch_library_raises_not_logged_in_on_the_auth_host():
    page = FakePage([], final_url=AUTH, requests=[])
    with pytest.raises(NotLoggedIn):
        _fetch(page)
    assert page.args == []


def test_fetch_library_raises_not_logged_in_when_the_app_redirects_after_loading():
    # Measured 2026-11-24: an expired session loads /home/library, then
    # the client app sends the page to the auth host a few seconds later.
    page = FakePage([], requests=[], later_url=AUTH)
    with pytest.raises(NotLoggedIn):
        _fetch(page)
    assert page.waited < 30_000


@pytest.mark.parametrize("bad", [
    {"status": 200, "url": AUTH, "text": "<html>sign in</html>"},
    {"status": 401, "url": LIB, "text": ""},
    {"status": 302, "url": LIB, "text": ""},
])
def test_fetch_library_raises_not_logged_in_when_a_later_page_redirects(bad):
    page = FakePage([_answer([1, 2]), bad])
    with pytest.raises(NotLoggedIn):
        _fetch(page)


def test_fetch_library_refuses_a_page_with_no_library_request():
    page = FakePage([], requests=[FakeRequest(method="GET", action=False),
                                  FakeRequest(action=False)])
    with pytest.raises(MalformedLibrary, match="made no library request"):
        _fetch(page)
    assert page.waited >= 30_000


def test_fetch_library_skips_server_actions_that_are_not_the_library_form():
    page = FakePage([], requests=[FakeRequest(ctype="text/plain;charset=UTF-8",
                                              body=b'["x"]')])
    with pytest.raises(MalformedLibrary, match="made no library request"):
        _fetch(page)


def test_fetch_library_refuses_a_page_with_no_results():
    page = FakePage([{"status": 200, "url": LIB, "text": '0:{"success":false}\n'}])
    with pytest.raises(MalformedLibrary, match="no library results"):
        _fetch(page)


def test_fetch_library_waits_between_pages(monkeypatch):
    sleeps = []
    monkeypatch.setattr(humble_api.time, "sleep", sleeps.append)
    page = FakePage([_answer([1, 2]), _answer([3]), _answer([])])
    _fetch(page, delay=4.0)
    assert sleeps == [4.0, 4.0, 4.0]     # two library pages, one of orders


def test_the_login_window_opens_on_the_library_with_a_local_debug_port(monkeypatch):
    launched, watched = [], []

    class Proc:
        def wait(self):
            pass

    monkeypatch.setattr(humble_api.subprocess, "Popen",
                        lambda args: launched.append(args) or Proc())
    monkeypatch.setattr(humble_api, "_chromium_path", lambda: "chromium.exe")
    monkeypatch.setattr(humble_api, "_keep_sign_in",
                        lambda port, proc: watched.append(port))
    humble_api.manual_login("profile")
    args = launched[0]
    assert args[-1] == LIB
    assert f"--remote-debugging-port={watched[0]}" in args
    # Nothing in the window is automated: Google refuses sign-in there.
    assert not any(a.startswith("--enable-automation") for a in args)


NOW = 1_800_000_000


def _cookie(name, domain=".humblebundle.com", expires=-1):
    return {"name": name, "value": "v", "domain": domain, "path": "/",
            "expires": expires, "httpOnly": True, "secure": True, "sameSite": "Lax"}


def test_only_humbles_session_cookies_are_kept_and_for_thirty_days():
    kept = humble_api._cookies_to_keep([
        _cookie("ory_session_example"),
        _cookie("csrf_cookie", expires=NOW + 100),
        _cookie("SID", domain=".google.com"),
    ], NOW)
    assert [c["name"] for c in kept] == ["ory_session_example"]
    assert kept[0]["expires"] == NOW + 30 * 24 * 3600
    assert kept[0]["httpOnly"] is True and kept[0]["domain"] == ".humblebundle.com"


class _Answer:
    def __init__(self, status):
        self.ok = status is not None
        self.payload = {"status": status}

    def json(self):
        return self.payload


class _FakeContext:
    def __init__(self, statuses):
        self.statuses = list(statuses)
        self.request = self
        self.added = []

    def get(self, url):
        assert url.endswith("/api/auth/session-status")
        return _Answer(self.statuses.pop(0))

    def cookies(self):
        return [_cookie("ory_session_example"), _cookie("csrf_cookie", expires=NOW + 9)]

    def add_cookies(self, cookies):
        self.added.extend(cookies)


class _Running:
    def __init__(self, exits_after=None):
        self.polls = 0
        self.exits_after = exits_after

    def poll(self):
        self.polls += 1
        return 0 if self.exits_after and self.polls > self.exits_after else None


def test_the_sign_in_is_kept_once_humble_reports_it():
    ctx = _FakeContext(["anonymous", None, "authenticated"])
    naps = []
    assert humble_api._wait_and_keep(ctx, _Running(), naps.append, lambda: NOW) is True
    assert [c["name"] for c in ctx.added] == ["ory_session_example"]
    assert len(naps) == 2


def test_closing_the_window_before_signing_in_keeps_nothing():
    ctx = _FakeContext(["anonymous"] * 5)
    assert humble_api._wait_and_keep(ctx, _Running(exits_after=2),
                                     lambda s: None, lambda: NOW) is False
    assert ctx.added == []


class _FakePlaywright:
    def __init__(self, launches):
        self.chromium = self
        self.launches = launches
        self.executable_path = "chromium.exe"

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def launch_persistent_context(self, profile_dir, **kw):
        self.launches.append(kw)
        ctx = Mock()
        ctx.pages = []
        ctx.cookies.return_value = []
        return ctx


def test_the_library_is_fetched_in_a_visible_window(monkeypatch):
    # Measured 2026-11-24: Humble answers every Library Server Action from
    # headless Chromium with 403, the page's own calls included.
    import playwright.sync_api
    launches = []
    monkeypatch.setattr(playwright.sync_api, "sync_playwright",
                        lambda: _FakePlaywright(launches))
    monkeypatch.setattr(humble_api, "_fetch_pages",
                        lambda *a: LibraryFetch(entitlements=[], total_docs=0))
    humble_api.fetch_library("profile", delay=0)
    assert launches[0]["headless"] is False


def test_ensure_login_refuses_to_open_a_browser_when_not_allowed(monkeypatch):
    from humble_catalog import humble_api

    opened = []
    monkeypatch.setattr(humble_api, "get_cookies", lambda profile_dir=None: {})
    monkeypatch.setattr(humble_api.HumbleClient, "logged_in", lambda self: False)
    monkeypatch.setattr(humble_api, "manual_login",
                        lambda profile_dir=None: opened.append(profile_dir))

    with pytest.raises(humble_api.NotLoggedIn):
        humble_api.ensure_login(allow_login=False)
    assert opened == []   # the whole point: no window was opened


def test_login_with_a_live_session_says_so(monkeypatch, capsys):
    from humble_catalog import humble_api

    monkeypatch.setattr(humble_api, "get_cookies", lambda profile_dir=None: {})
    monkeypatch.setattr(humble_api.HumbleClient, "logged_in", lambda self: True)
    opened = []
    monkeypatch.setattr(humble_api, "manual_login",
                        lambda profile_dir=None: opened.append(profile_dir))
    humble_api.login()
    assert opened == []
    # Silence here read, after a viewer handoff, as "the promised window
    # never opened".
    assert "already logged in" in capsys.readouterr().out.lower()


def test_login_with_an_expired_session_opens_the_window(monkeypatch):
    from humble_catalog import humble_api

    monkeypatch.setattr(humble_api, "get_cookies", lambda profile_dir=None: {})
    states = iter([False, False, True])
    monkeypatch.setattr(humble_api.HumbleClient, "logged_in",
                        lambda self: next(states))
    opened = []
    monkeypatch.setattr(humble_api, "manual_login",
                        lambda profile_dir=None: opened.append(profile_dir))
    humble_api.login()
    assert opened == [".playwright-profile"]


class _Proc:
    def __init__(self):
        self.terminated = False

    def poll(self):
        return 0 if self.terminated else None

    def terminate(self):
        self.terminated = True


class _NoCdp:
    def __init__(self):
        self.chromium = self

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def connect_over_cdp(self, url):
        assert url.startswith("http://127.0.0.1:")
        raise ConnectionError("no debugger answering")


def test_an_abandoned_sign_in_never_leaves_the_debug_port_open(monkeypatch):
    # Security review of f7fe3ee: if the connection fails or the sign-in
    # never comes, the window must not stay open with its port listening.
    import playwright.sync_api
    monkeypatch.setattr(playwright.sync_api, "sync_playwright", lambda: _NoCdp())
    monkeypatch.setattr(humble_api.time, "sleep", lambda s: None)
    proc = _Proc()
    humble_api._keep_sign_in(4321, proc)
    assert proc.terminated


def test_the_debug_port_listens_on_loopback_only(monkeypatch):
    launched = []

    class Proc:
        def wait(self):
            pass

    monkeypatch.setattr(humble_api.subprocess, "Popen",
                        lambda args: launched.append(args) or Proc())
    monkeypatch.setattr(humble_api, "_chromium_path", lambda: "chromium.exe")
    monkeypatch.setattr(humble_api, "_keep_sign_in", lambda port, proc: None)
    humble_api.manual_login("profile")
    assert "--remote-debugging-address=127.0.0.1" in launched[0]


def test_a_page_that_does_not_report_success_is_refused():
    # Final review: an empty or failed answer must not pass as a library.
    bad = _answer([])
    bad["text"] = bad["text"].replace('"success": true', '"success": false')
    with pytest.raises(MalformedLibrary, match="did not report success"):
        _fetch(FakePage([bad]))


def test_the_replay_clears_any_filter_the_page_was_showing():
    # Final review: the harvest window is visible and the Library may
    # remember a search or "hide revealed"; replaying that would store a
    # filtered view as the whole library. Neutral values measured 2026-11-24.
    filtered = [("_1_query", "harbor"), ("_1_sort", "alphabetical"),
                ("_1_cursor", "5"), ("_1_page", "1"), ("_1_limit", "5"),
                ("_1_hideRevealed", "true"), ("_1_hideExpired", "true"),
                ("_1_dateExpires", "2026-12-01"), ("0", '["$K1"]')]
    page = FakePage([_answer([1, 2], total_pages=1)],
                    requests=[FakeRequest(body=_form(filtered))])
    _fetch(page)
    sent = dict(page.args[0]["fields"])
    assert (sent["_1_query"], sent["_1_sort"], sent["_1_hideRevealed"],
            sent["_1_hideExpired"], sent["_1_dateExpires"]) == (
        "", "mostRecent", "false", "false", "")
    assert sent["0"] == '["$K1"]' and sent["_1_cursor"] == "5"


class _Cdp:
    def __init__(self, fail_send):
        self.fail_send = fail_send

    def send(self, method):
        assert method == "Browser.close"
        if self.fail_send:
            raise ConnectionError("connection closed while Chromium shut down")


class _Browser:
    def __init__(self, fail_send):
        self.contexts = [object()]
        self.cdp = _Cdp(fail_send)

    def new_browser_cdp_session(self):
        return self.cdp


class _Cdped:
    def __init__(self, browser):
        self.chromium = self
        self.browser = browser

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def connect_over_cdp(self, url):
        return self.browser


class _Closing:
    """A window that exits once asked to close."""
    def __init__(self):
        self.terminated = False
        self.waited = None

    def poll(self):
        return None

    def wait(self, timeout=None):
        self.waited = timeout
        return 0

    def terminate(self):
        self.terminated = True


def test_a_kept_sign_in_survives_the_connection_dropping_on_close(monkeypatch):
    # Final review: the protocol connection may drop as Chromium shuts
    # down; that must not turn into a hard kill before cookies are written.
    import playwright.sync_api
    monkeypatch.setattr(playwright.sync_api, "sync_playwright",
                        lambda: _Cdped(_Browser(fail_send=True)))
    monkeypatch.setattr(humble_api, "_wait_and_keep", lambda ctx, proc: True)
    proc = _Closing()
    humble_api._keep_sign_in(4321, proc)
    assert not proc.terminated
    assert proc.waited == 15


def _with_orders(*order_answers, **kw):
    page = FakePage([_answer([1, 2, 3], total_pages=1)], order_answers=order_answers)
    return page, _fetch(page, **kw)


def test_the_order_history_is_read_to_the_last_page():
    page, got = _with_orders(_orders_answer(["o1", "o2"], 2), _orders_answer(["o3"], 2))
    assert page.order_pages == [1, 2]
    assert [line.order_id for line in got.purchases] == ["o1", "o2", "o3"]
    assert got.purchases[0].name_key == "example bundle o1"
    assert got.purchases_error is None


def test_reading_stops_after_a_page_of_known_orders():
    page, got = _with_orders(_orders_answer(["o1", "o2"], 5),
                             known_orders=frozenset({"o1", "o2"}))
    assert page.order_pages == [1]
    assert got.purchases == []


def test_a_page_with_one_new_order_reads_on():
    page, got = _with_orders(_orders_answer(["o3", "o2"], 5), _orders_answer(["o1"], 5),
                             known_orders=frozenset({"o1", "o2"}))
    assert page.order_pages == [1, 2]
    assert [line.order_id for line in got.purchases] == ["o3"]


def test_an_unfinished_order_does_not_keep_the_reading_going():
    page, _ = _with_orders(_orders_answer(["o2", "o1"], 5, unfinished=["o2"]),
                           known_orders=frozenset({"o1"}))
    assert page.order_pages == [1]


def test_a_page_of_only_unfinished_orders_does_not_end_the_reading():
    page, got = _with_orders(_orders_answer(["o2"], 2, unfinished=["o2"]),
                             _orders_answer(["o1"], 2))
    assert page.order_pages == [1, 2]
    assert [line.order_id for line in got.purchases] == ["o1"]


@pytest.mark.parametrize("bad", [
    _orders_answer([], 2, status=500),
    _orders_answer(["o2"], 2, url="https://auth.humblebundle.com/login")])
def test_a_failed_order_page_keeps_the_library_and_no_dates(bad):
    _, got = _with_orders(_orders_answer(["o1"], 2), bad)
    assert len(got.entitlements) == 3
    assert got.purchases is None
    assert "order page 2" in got.purchases_error


def test_an_order_history_without_orders_is_an_error():
    _, got = _with_orders({"status": 200, "url": ORDERS, "text": '0:{"a":1}\n'})
    assert got.purchases is None
    assert "no orders" in got.purchases_error


def test_an_account_with_no_orders_is_not_an_error():
    text = '0:{"orders":[],"pagination":{"totalPages":0,"totalDocs":0}}\n'
    _, got = _with_orders({"status": 200, "url": ORDERS, "text": text})
    assert (got.purchases, got.purchases_error) == ([], None)


def test_an_order_history_without_a_page_count_is_an_error():
    # Reading one page and calling it all would look like success.
    answer = _orders_answer(["o1"])
    answer["text"] = answer["text"].replace("totalPages", "pages")
    _, got = _with_orders(answer)
    assert got.purchases is None
    assert "page count" in got.purchases_error


def test_a_browser_error_is_reported_by_type_only():
    _, got = _with_orders(RuntimeError("secret"))
    assert got.purchases is None
    assert "RuntimeError" in got.purchases_error
    assert "secret" not in got.purchases_error


@pytest.mark.parametrize("change", [("Complete", "COMPLETE"),
                                    ('"lineItems": [{', '"lineItems": [], "x": [{')])
def test_a_history_where_no_order_can_be_read_is_an_error(change):
    # Final review: a renamed state read as "0 new orders" while dating
    # was broken, and every run walked the whole history.
    answers = [_orders_answer(["o1"], 2), _orders_answer(["o2"], 2)]
    for answer in answers:
        assert change[0] in answer["text"]
        answer["text"] = answer["text"].replace(*change)
    _, got = _with_orders(*answers)
    assert got.purchases is None
    assert "no completed order" in got.purchases_error


PRODUCT = "0a1b2c3d-0000-4000-8000-0000000000{:02d}"


def _files_answer(*ids, status=200):
    downloads = [{"id": i, "title": "Example", "redeemable": True, "downloads": [
        {"platform": "other", "downloadStruct": [{"name": "EPUB"}, {"name": None}]}]}
        for i in ids]
    return {"status": status, "url": LIB + "/x",
            "text": "0:" + json.dumps({"keys": [], "downloads": downloads}) + "\n"}


def _with_files(products, *answers):
    page = FakePage([_answer([1, 2, 3], total_pages=1)], file_answers=answers)
    return page, _fetch(page, wanted=lambda entitlements: products)


def test_the_files_of_wanted_purchases_are_read():
    one, two = PRODUCT.format(1), PRODUCT.format(2)
    page, got = _with_files([one, two], _files_answer("d1", "d2"), _files_answer("d3"))
    assert page.file_pages == [one, two]
    assert got.files == {i: (("other",), ("epub",)) for i in ("d1", "d2", "d3")}
    assert got.files_error is None
    assert got.purchases is not None


@pytest.mark.parametrize("bad", [
    _files_answer(status=500), _files_answer(), RuntimeError("secret")])
def test_a_failed_purchase_page_keeps_what_was_read_before_it(bad):
    _, got = _with_files([PRODUCT.format(1), PRODUCT.format(2)],
                         _files_answer("d1"), bad)
    assert set(got.files) == {"d1"}
    assert got.files_error and "secret" not in got.files_error
    assert len(got.entitlements) == 3 and got.purchases is not None


def test_a_purchase_id_that_is_not_an_id_is_never_asked_for():
    page, got = _with_files(["../account"])
    assert page.file_pages == []
    assert got.files == {}


def test_a_purchase_listing_no_files_is_read_and_does_not_stop_the_rest():
    # Found 2026-12-31 on the real library: some downloads come with a
    # null file list, and one such page ended the reading of 65 more.
    empty = _files_answer("d1")
    entry = json.loads(empty["text"][2:])
    entry["downloads"][0]["downloads"] = None
    empty["text"] = "0:" + json.dumps(entry) + "\n"
    _, got = _with_files([PRODUCT.format(1), PRODUCT.format(2)],
                         empty, _files_answer("d2"))
    assert got.files == {"d1": ((), ()), "d2": (("other",), ("epub",))}
    assert got.files_error is None
