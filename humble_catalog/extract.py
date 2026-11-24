import json
import time
from datetime import datetime, timezone
from pathlib import Path

import requests

from humble_catalog import covers, db, humble_api, library, outbound, store
from humble_catalog.progress import Progress
from humble_catalog.shapes import as_list, as_mapping, as_text

# Generous for cover art - the icons Humble serves run well under a
# megabyte - and small enough that a hostile endpoint cannot spend the
# machine's memory on one item.
MAX_COVER_BYTES = 8 * 1024 * 1024

# Download platforms in the old order cache that made a subproduct an item.
_ITEM_PLATFORMS = {"ebook", "audio", "android"}

def run(db_path="catalog.db", covers_dir="covers", fetch=None, refetch=False,
        allow_login=True, _http=None):
    """Fetch the whole library, store it, then fetch any missing covers.

    `refetch` is accepted and ignored: every run is a full fetch now, and
    jobs.py still passes it. Nothing is written until the fetched set is
    known complete, so a session that dies on page 9 costs nothing.
    """
    # try/finally, not a bare close at the end: an exception raised while a
    # write is still uncommitted otherwise leaves the connection open, and
    # on Windows the next open of the same file fails with "database is
    # locked". Closing rolls the pending transaction back.
    conn = db.connect(db_path)
    try:
        fetched = _fetch(fetch or humble_api.fetch_library, allow_login)
        entitlements = fetched.entitlements
        library.check_complete(entitlements, fetched.total_docs)
        parsed = library.parse_library(entitlements, _known(conn))
        result = store.store_library(conn, parsed, entitlements,
                                     datetime.now(timezone.utc).isoformat())
        http = _http if _http is not None else _cover_session()
        downloaded = _download_covers(conn, http, covers_dir)
        print(f"Fetched {len(entitlements)} library entries: {result.new_items} "
              f"new items, {result.keys} keys. Left out: "
              f"{_left_out_summary(parsed.left_out)}. Covers downloaded: {downloaded}.")
        if result.unmapped_hides:
            print(f"{result.unmapped_hides} hidden keys could not be matched; "
                  "see the Keys tab.")
    finally:
        conn.close()


def _fetch(fetch, allow_login):
    """The library, logging in once if the session has expired."""
    try:
        return fetch()
    except humble_api.NotLoggedIn:
        if not allow_login:
            # The viewer's job runner passes allow_login=False: a login
            # window from a background child process could neither show
            # nor explain itself.
            raise
    print("HumbleBundle session missing or expired.")
    humble_api.manual_login()
    return fetch()


def _left_out_summary(left_out):
    """Counts by entitlement type, never names: "none" or "steam 2, ..."."""
    if not left_out:
        return "none"
    return ", ".join(f"{kind} {n}" for kind, n in sorted(left_out.items()))


def _known(conn):
    """Every machine_name the catalog already accounts for as an item.

    Items and merges first. After a `reset` both are empty, so the owner's
    own data (user_item_data) and the old order cache's book, audio and
    app subproducts count too: they survive a reset, and without them a
    rebuild would drop every book whose bundle and title carry no hint.
    """
    known = {r[0] for r in conn.execute(
        "SELECT machine_name FROM items "
        "UNION SELECT dropped_machine_name FROM merges "
        "UNION SELECT machine_name FROM user_item_data")}
    for (raw,) in conn.execute("SELECT json FROM raw_orders"):
        try:
            order = json.loads(raw)
        except ValueError:
            continue
        for sub in as_list(as_mapping(order).get("subproducts")):
            sub = as_mapping(sub)
            name = as_text(sub.get("machine_name"))
            platforms = {as_text(as_mapping(d).get("platform"))
                         for d in as_list(sub.get("downloads"))}
            if name and platforms & _ITEM_PLATFORMS:
                known.add(name)
    return frozenset(known)


def _cover_session():
    http = requests.Session()
    http.headers.update(humble_api.UA)
    return http


def reparse(db_path="catalog.db", covers_dir="covers"):
    """Re-run parsing and classification over the cached library.

    Purely local (no HumbleBundle requests); owner data is preserved by
    store_library's usual rules. Also re-links any cover files already on
    disk, so a post-reset reparse recovers covers without downloading."""
    conn = db.connect(db_path)
    try:
        _reparse_cached(conn)
        covers.relink(conn, covers_dir)
    finally:
        conn.close()


def _reparse_cached(conn):
    entitlements = [json.loads(r[0]) for r in conn.execute(
        "SELECT json FROM raw_library ORDER BY entitlement_id")]
    if not entitlements:
        return  # fresh database: nothing cached, keep first-run output clean
    parsed = library.parse_library(entitlements, _known(conn))
    store.store_library(conn, parsed, entitlements,
                        datetime.now(timezone.utc).isoformat())
    print(f"Re-parsed {len(entitlements)} cached library entries.")


def _download_covers(conn, http, covers_dir):
    covers_dir = Path(covers_dir)
    covers_dir.mkdir(parents=True, exist_ok=True)
    # Re-link anything already on disk first, so a rebuild never re-fetches
    # covers it still has.
    covers.relink(conn, covers_dir)
    rows = conn.execute(
        "SELECT id, machine_name, name, cover_url FROM items "
        "WHERE cover_url IS NOT NULL AND cover_path IS NULL").fetchall()
    prog = Progress(conn, "extract", total=len(rows), phase="Cover",
                    tallies=("saved", "missing", "failed"))
    count = 0
    for row in rows:
        prog.step(row["name"])
        fname = covers.cover_filename(row["machine_name"])
        try:
            # cover_url came out of the old order JSON, which the envelope
            # classifies adversarial: it names a URL this project then
            # requests, so it goes through the outbound guard rather than
            # straight into the session. A refusal raises ValueError and is
            # counted as a failed cover below, never fatal to the harvest.
            #
            # stream=True with a capped read, not resp.content: the body is
            # third-party, and buffering it whole would let one hostile or
            # broken response balloon memory. Over the cap the cover is
            # refused outright rather than truncated - half a JPEG on disk
            # looks like a real cover and would never be re-fetched.
            with outbound.get(http, row["cover_url"], timeout=30,
                              stream=True) as resp:
                if resp.status_code != 200:
                    prog.count("missing")
                    continue
                body = outbound.read_capped(resp, MAX_COVER_BYTES)
            (covers_dir / fname).write_bytes(body)
            conn.execute("UPDATE items SET cover_path=? WHERE id=?",
                         (f"covers/{fname}", row["id"]))
            conn.commit()
            count += 1
            prog.count("saved")
        except Exception as exc:
            prog.count("failed")
            prog.log(f"  cover failed for item {row['id']}: {exc}")
        time.sleep(1.0)
    return count
