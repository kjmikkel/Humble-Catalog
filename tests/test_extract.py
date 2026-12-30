import json
import sqlite3
from unittest.mock import Mock

import pytest

from humble_catalog import covers as covers_mod
from humble_catalog import db, extract, humble_api, purchases, store
from humble_catalog.humble_api import LibraryFetch, NotLoggedIn
from humble_catalog.library import MalformedLibrary

KEY_TEXT = "EXMPL-KEY00-TEXT0"
BOOKS = "Humble Book Bundle: The World of Examplia"
GAMES = "Humble Game Bundle: Key Vault"


@pytest.fixture(autouse=True)
def _routable(monkeypatch):
    """Treat the cover host as publicly routable and skip the politeness sleep.

    The cover downloader validates its destination, and that check
    resolves the hostname; without this the suite would depend on live
    DNS. The guard itself is tested in test_outbound.py.
    """
    monkeypatch.setattr("humble_catalog.outbound.publicly_routable",
                        lambda host: True)
    monkeypatch.setattr("time.sleep", lambda s: None)


class _Response:
    """A stand-in for a streamed requests response.

    The cover downloader reads the body in chunks inside a `with`, so the
    double is a context manager serving iter_content, and it reports the
    final URL, which outbound.get re-checks.
    """

    def __init__(self, body, status_code=200,
                 url="https://hb.imgix.net/cover.jpg"):
        self.body = body
        self.status_code = status_code
        self.headers = {}
        self.url = url

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        return False

    def iter_content(self, n):
        for i in range(0, len(self.body), n):
            yield self.body[i:i + n]


def _http(body=b"\xff\xd8fakejpg"):
    http = Mock()
    http.get.return_value = _Response(body)
    return http


def _download(content_id, title, sub_title=BOOKS):
    return {"id": f"ent-{content_id}-{sub_title}", "contentId": content_id,
            "title": title, "subTitle": sub_title, "type": "download_drm_free",
            "entitlements": {"keys": [], "downloads": []}}


def _keyed(keys=None, content_id="widgetquest_steam"):
    if keys is None:
        keys = [{"id": "key-ent-1", "title": "Widget Quest", "type": "steam",
                 "gameKey": "key789", "redemptionData": {"keyFormatted": KEY_TEXT}}]
    return {"id": f"ent-{content_id}", "contentId": content_id,
            "title": "Widget Quest", "subTitle": GAMES, "type": "steam",
            "entitlements": {"keys": keys, "downloads": []}}


LIBRARY = [_download("saltandsextant_examplepress", "Salt and Sextant"), _keyed()]


def _fetcher(entries=LIBRARY, total=None, lines=None, error=None):
    calls = []

    def fetch(**kw):
        calls.append(kw)
        return LibraryFetch(entitlements=[json.loads(json.dumps(e)) for e in entries],
                            total_docs=len(entries) if total is None else total,
                            purchases=lines, purchases_error=error)
    fetch.calls = calls
    return fetch


def _run(tmp_path, fetch=None, **kw):
    kw.setdefault("_http", _http())
    extract.run(db_path=tmp_path / "t.db", covers_dir=tmp_path / "covers",
                fetch=fetch or _fetcher(), **kw)


def _count(tmp_path, table):
    conn = db.connect(tmp_path / "t.db")
    try:
        return conn.execute(f"SELECT COUNT(*) FROM {table}").fetchone()[0]
    finally:
        conn.close()


def test_extract_stores_a_fetched_library(tmp_path, capsys):
    _run(tmp_path)
    assert _count(tmp_path, "items") == 1
    assert _count(tmp_path, "external_keys") == 1
    assert _count(tmp_path, "raw_library") == 2
    assert ("Fetched 2 library entries: 1 new items, 1 keys. Left out: none. "
            "Covers downloaded: 0.") in capsys.readouterr().out


def test_extract_writes_nothing_when_the_set_is_incomplete(tmp_path):
    with pytest.raises(MalformedLibrary, match="reported 3 library entries but 2"):
        _run(tmp_path, fetch=_fetcher(total=3))
    assert _count(tmp_path, "items") == 0
    assert _count(tmp_path, "raw_library") == 0


def test_extract_writes_nothing_when_a_later_page_fails(tmp_path):
    def fetch(**kw):
        raise NotLoggedIn("library page 3 -> 401")
    with pytest.raises(NotLoggedIn):
        _run(tmp_path, fetch=fetch, allow_login=False)
    assert _count(tmp_path, "items") == 0
    assert _count(tmp_path, "raw_library") == 0


def test_extract_logs_in_once_then_retries(tmp_path, monkeypatch):
    logins = []
    monkeypatch.setattr(humble_api, "manual_login", lambda *a, **k: logins.append(1))
    good = _fetcher()
    answers = [NotLoggedIn("expired"), None]

    def fetch(**kw):
        answer = answers.pop(0)
        if answer:
            raise answer
        return good(**kw)
    _run(tmp_path, fetch=fetch)
    assert logins == [1]
    assert _count(tmp_path, "items") == 1


def test_extract_gives_up_when_the_login_did_not_take(tmp_path, monkeypatch):
    logins = []
    monkeypatch.setattr(humble_api, "manual_login", lambda *a, **k: logins.append(1))

    def fetch(**kw):
        raise NotLoggedIn("expired")
    with pytest.raises(NotLoggedIn):
        _run(tmp_path, fetch=fetch)
    assert logins == [1]


def test_extract_with_allow_login_false_raises_not_logged_in(tmp_path, monkeypatch):
    logins = []
    monkeypatch.setattr(humble_api, "manual_login", lambda *a, **k: logins.append(1))

    def fetch(**kw):
        raise NotLoggedIn("expired")
    with pytest.raises(NotLoggedIn):
        _run(tmp_path, fetch=fetch, allow_login=False)
    assert logins == []


def test_extract_fetches_through_the_library_page_by_default(tmp_path, monkeypatch):
    monkeypatch.setattr(humble_api, "fetch_library", _fetcher())
    _run(tmp_path, fetch=None)
    assert _count(tmp_path, "items") == 1


def test_the_summary_counts_left_out_entries_by_type_without_names(tmp_path, capsys):
    entries = LIBRARY + [
        _download("hollowcrypt_examplegames", "The Hollow Crypt",
                  sub_title="Humble Game Bundle: Samples"),
        _keyed(keys=[], content_id="amberhollow_steam")]
    _run(tmp_path, fetch=_fetcher(entries))
    out = capsys.readouterr().out
    assert "Left out: download_drm_free 1, steam 1." in out
    assert "Hollow Crypt" not in out and "Samples" not in out


def test_giving_away_the_last_key_does_not_block_the_harvest(tmp_path, capsys):
    # The emptied-catalog guard reads "no keys" as a changed page; a key
    # Humble says was given away explains it.
    _run(tmp_path)
    given = [{"id": "key-ent-1", "title": "Widget Quest", "type": "steam",
              "giftStatus": "gifted"}]
    _run(tmp_path, fetch=_fetcher([LIBRARY[0], _keyed(keys=given)]))
    assert _count(tmp_path, "external_keys") == 0
    assert "Left out: gifted key 1." in capsys.readouterr().out


def test_progress_output_never_holds_key_text(tmp_path, capsys):
    _run(tmp_path)
    extract.reparse(db_path=tmp_path / "t.db", covers_dir=tmp_path / "covers")
    out, err = capsys.readouterr()
    assert KEY_TEXT not in out and KEY_TEXT not in err


def test_unmatched_hides_are_reported(tmp_path, monkeypatch, capsys):
    monkeypatch.setattr(store, "store_library",
                        lambda *a, **k: store.StoreResult(new_items=0, keys=0,
                                                          unmapped_hides=2))
    _run(tmp_path)
    assert ("2 hidden keys could not be matched; see the Keys tab."
            in capsys.readouterr().out)


def _wipe_items(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    for table in ("item_bundles", "downloads", "enrichment", "items",
                  "external_keys", "hidden_keys"):
        conn.execute(f"DELETE FROM {table}")
    conn.commit()
    conn.close()


def test_reparse_rebuilds_from_raw_library_without_network(tmp_path, monkeypatch):
    _run(tmp_path)
    _wipe_items(tmp_path)

    def no_network(*a, **k):
        raise AssertionError("reparse went to the network")
    monkeypatch.setattr(humble_api, "fetch_library", no_network)
    extract.reparse(db_path=tmp_path / "t.db", covers_dir=tmp_path / "covers")
    assert _count(tmp_path, "items") == 1
    assert _count(tmp_path, "external_keys") == 1


def test_reparse_keeps_a_revealed_key_revealed(tmp_path):
    _run(tmp_path)
    extract.reparse(db_path=tmp_path / "t.db", covers_dir=tmp_path / "covers")
    conn = db.connect(tmp_path / "t.db")
    raw = json.loads(conn.execute("SELECT raw FROM external_keys").fetchone()[0])
    conn.close()
    assert raw["revealed"] is True


def test_a_rebuild_keeps_books_known_only_to_the_owners_data(tmp_path):
    # After a reset the items and merges tables are empty. A book whose
    # bundle and title carry no hint is still known through the owner's
    # ratings (user_item_data) or the old order cache (raw_orders), and a
    # rebuild that forgot them would silently drop it.
    plain = [_download("tidewright_examplepress", "Tidewright", sub_title="Bundle One"),
             _download("lanternfall_examplepress", "Lanternfall", sub_title="Bundle One")]
    conn = db.connect(tmp_path / "t.db")
    conn.execute("INSERT INTO user_item_data (machine_name, my_rating) "
                 "VALUES ('tidewright_examplepress', 4)")
    conn.execute("INSERT INTO raw_orders (gamekey, fetched_at, json) VALUES "
                 "('key789', '2026-01-01T00:00:00', ?)", (json.dumps({
                     "subproducts": [{"machine_name": "lanternfall_examplepress",
                                      "downloads": [{"platform": "ebook"}]},
                                     {"machine_name": "hollowcrypt_examplegames",
                                      "downloads": [{"platform": "windows"}]}]}),))
    conn.commit()
    conn.close()
    _run(tmp_path, fetch=_fetcher(plain))
    conn = db.connect(tmp_path / "t.db")
    names = sorted(r[0] for r in conn.execute("SELECT machine_name FROM items"))
    conn.close()
    assert names == ["lanternfall_examplepress", "tidewright_examplepress"]


# --- covers: only items that still carry a cover_url from the old API ---

def _with_cover_url(tmp_path):
    _run(tmp_path)
    conn = db.connect(tmp_path / "t.db")
    conn.execute("UPDATE items SET cover_url='https://hb.imgix.net/cover.jpg'")
    conn.commit()
    conn.close()


def test_extract_downloads_a_cover_for_an_item_with_a_cover_url(tmp_path, capsys):
    _with_cover_url(tmp_path)
    _run(tmp_path)
    conn = db.connect(tmp_path / "t.db")
    item = conn.execute("SELECT * FROM items").fetchone()
    conn.close()
    fname = covers_mod.cover_filename(item["machine_name"])
    assert item["cover_path"] == f"covers/{fname}"
    assert (tmp_path / "covers" / fname).read_bytes().startswith(b"\xff\xd8")
    assert "Cover 1/1: Salt and Sextant" in capsys.readouterr().out


def test_extract_relinks_an_existing_cover_without_downloading(tmp_path):
    _with_cover_url(tmp_path)
    fname = covers_mod.cover_filename("saltandsextant_examplepress")
    (tmp_path / "covers" / fname).write_bytes(b"\xff\xd8already")
    http = _http()
    _run(tmp_path, _http=http)
    assert http.get.call_count == 0


def test_an_oversized_cover_is_refused_and_nothing_is_written(tmp_path):
    # Truncating would leave half a JPEG under a real cover's name, which
    # relink would then treat as already fetched.
    _with_cover_url(tmp_path)
    _run(tmp_path, _http=_http(b"\xff\xd8" + b"\x00" * extract.MAX_COVER_BYTES))
    conn = db.connect(tmp_path / "t.db")
    assert conn.execute("SELECT cover_path FROM items").fetchone()[0] is None
    conn.close()
    assert list((tmp_path / "covers").iterdir()) == []


# --- the connection is closed on the exception path (E2) -------------

def test_a_second_run_succeeds_after_one_raised_mid_write(tmp_path, monkeypatch):
    real = store._swap_hides

    def boom(conn, keys=()):
        real(conn, keys)
        raise RuntimeError("disk on fire")
    monkeypatch.setattr(store, "_swap_hides", boom)
    with pytest.raises(RuntimeError):
        _run(tmp_path)
    monkeypatch.setattr(store, "_swap_hides", real)
    # Without the try/finally this raises "database is locked" on Windows.
    _run(tmp_path)
    assert _count(tmp_path, "items") == 1


def _recording_connect(monkeypatch):
    opened = []
    real_connect = db.connect

    def recording_connect(path, *a, **kw):
        conn = real_connect(path, *a, **kw)
        opened.append(conn)
        return conn
    monkeypatch.setattr("humble_catalog.db.connect", recording_connect)
    return opened


def test_reparse_closes_its_connection_when_it_raises(tmp_path, monkeypatch):
    opened = _recording_connect(monkeypatch)
    monkeypatch.setattr("humble_catalog.covers.relink",
                        Mock(side_effect=RuntimeError("probe: relink failed")))
    with pytest.raises(RuntimeError):
        extract.reparse(db_path=tmp_path / "t.db", covers_dir=tmp_path / "covers")
    assert len(opened) == 1
    with pytest.raises(sqlite3.ProgrammingError):
        opened[0].execute("SELECT 1")


def test_run_closes_its_connection_when_it_raises(tmp_path, monkeypatch):
    opened = _recording_connect(monkeypatch)
    with pytest.raises(MalformedLibrary):
        _run(tmp_path, fetch=_fetcher(total=5))
    assert len(opened) == 1
    with pytest.raises(sqlite3.ProgrammingError):
        opened[0].execute("SELECT 1")


def test_an_empty_library_over_a_full_catalog_is_refused(tmp_path):
    # Final review: a 200 with no results and a total of 0 passes
    # check_complete; storing it would wipe every key.
    _run(tmp_path)
    with pytest.raises(MalformedLibrary, match="no library entries"):
        _run(tmp_path, fetch=_fetcher([]))
    assert _count(tmp_path, "external_keys") == 1


def test_a_library_with_no_keys_over_a_catalog_with_keys_is_refused(tmp_path):
    # E.g. Humble renames entitlements.keys: every key would vanish.
    _run(tmp_path)
    with pytest.raises(MalformedLibrary, match="no keys"):
        _run(tmp_path, fetch=_fetcher([LIBRARY[0]]))
    assert _count(tmp_path, "external_keys") == 1


def test_a_rebuild_after_reset_restores_what_the_old_orders_knew(tmp_path):
    # Final review: after a reset, items are recreated from raw_library,
    # which carries no type, formats, publisher or cover; the old order
    # cache does, and survives the reset.
    conn = db.connect(tmp_path / "t.db")
    conn.execute("INSERT INTO raw_orders (gamekey, fetched_at, json) VALUES "
                 "('apk456', '2026-01-01T00:00:00', ?)", (json.dumps({
                     "product": {"human_name": "Bundle One"},
                     "subproducts": [
                         {"machine_name": "lanternfall_examplepress",
                          "human_name": "Lanternfall",
                          "payee": {"human_name": "Example Press"},
                          "icon": "https://hb.imgix.net/lanternfall.jpg",
                          "downloads": [{"platform": "android",
                                         "download_struct": [{"name": "APK"}]}]},
                         {"machine_name": "tidewright_examplepress",
                          "human_name": "Tidewright",
                          "payee": {"human_name": "Example Press"},
                          "downloads": [{"platform": "ebook", "download_struct": [
                              {"name": "EPUB"}, {"name": "PDF"}]}]}]}),))
    conn.commit()
    conn.close()
    plain = [_download("lanternfall_examplepress", "Lanternfall", sub_title="Bundle One"),
             _download("tidewright_examplepress", "Tidewright", sub_title="Bundle One")]
    _run(tmp_path, fetch=_fetcher(plain))
    conn = db.connect(tmp_path / "t.db")
    rows = {r["machine_name"]: r for r in conn.execute(
        "SELECT i.machine_name, i.type, i.publisher, i.cover_url, d.formats "
        "FROM items i JOIN downloads d ON d.item_id = i.id")}
    conn.close()
    app, book = rows["lanternfall_examplepress"], rows["tidewright_examplepress"]
    assert (app["type"], app["publisher"], app["cover_url"]) == (
        "android", "Example Press", "https://hb.imgix.net/lanternfall.jpg")
    assert (book["type"], book["formats"]) == ("ebook", "epub,pdf")


LINE = purchases.PurchaseLine("o1", purchases.name_key(BOOKS), "2026-12-02")


def _date(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    try:
        return purchases.load(conn).first([BOOKS], None)
    finally:
        conn.close()


def test_extract_stores_the_dates_it_read(tmp_path, capsys):
    _run(tmp_path, fetch=_fetcher(lines=[LINE]))
    assert _date(tmp_path) == "2026-12-02"
    assert "Purchase dates: 1 new order.\n" in capsys.readouterr().out
    _run(tmp_path, fetch=_fetcher(lines=[]))
    assert "Purchase dates: 0 new orders.\n" in capsys.readouterr().out


def test_extract_passes_the_orders_it_already_knows(tmp_path):
    _run(tmp_path, fetch=_fetcher(lines=[LINE]))
    fetch = _fetcher(lines=[])
    _run(tmp_path, fetch=fetch)
    assert fetch.calls == [{"known_orders": frozenset({"o1"})}]


def test_the_retry_after_a_login_passes_the_known_orders_too(tmp_path, monkeypatch):
    monkeypatch.setattr(humble_api, "manual_login", lambda *a, **k: None)
    seen = []
    good = _fetcher(lines=[])

    def fetch(**kw):
        seen.append(kw)
        if len(seen) == 1:
            raise NotLoggedIn("expired")
        return good(**kw)
    _run(tmp_path, fetch=fetch)
    assert seen == [{"known_orders": frozenset()}] * 2


def test_a_failed_order_history_does_not_fail_the_harvest(tmp_path, capsys):
    _run(tmp_path, fetch=_fetcher(entries=LIBRARY[1:], lines=[LINE]))
    _run(tmp_path, fetch=_fetcher(error="order page 2 -> 500"))
    assert _count(tmp_path, "items") == 1
    assert _date(tmp_path) == "2026-12-02"
    out = capsys.readouterr().out
    assert "Purchase dates were not updated: order page 2 -> 500.\n" in out


def test_dates_are_not_stored_when_the_library_is_incomplete(tmp_path):
    with pytest.raises(MalformedLibrary):
        _run(tmp_path, fetch=_fetcher(total=3, lines=[LINE]))
    assert _count(tmp_path, "purchase_dates") == 0


def test_a_key_gone_from_the_library_stays_gone_after_a_reparse(tmp_path):
    # Final review: its cached entry brought it back.
    other = _keyed(keys=[{"id": "key-ent-2", "title": "Neon Drifter",
                          "type": "steam"}], content_id="neondrifter_steam")
    other["id"] = "ent-neon"
    # A download that has gone too must still be rebuilt after a reset.
    _run(tmp_path, fetch=_fetcher(LIBRARY + [other]))
    assert _count(tmp_path, "external_keys") == 2
    _run(tmp_path, fetch=_fetcher([LIBRARY[1]]))
    _wipe_items(tmp_path)
    extract.reparse(db_path=tmp_path / "t.db", covers_dir=tmp_path / "covers")
    assert _count(tmp_path, "external_keys") == 1
    assert _count(tmp_path, "items") == 1
