import functools
import json
import time
from dataclasses import replace
from datetime import datetime, timezone
from pathlib import Path

import requests

from humble_catalog import (covers, db, humble_api, library, old_orders,
                            outbound, purchases, store)
from humble_catalog.progress import Progress
from humble_catalog.shapes import as_mapping, as_text

# Generous for cover art - the icons Humble serves run well under a
# megabyte - and small enough that a hostile endpoint cannot spend the
# machine's memory on one item.
MAX_COVER_BYTES = 8 * 1024 * 1024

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
        old = old_orders.read(conn)
        fetched = _fetch(functools.partial(
            fetch or humble_api.fetch_library,
            known_orders=purchases.known_orders(conn),
            wanted=functools.partial(_purchases_to_read, conn, old)), allow_login)
        entitlements = fetched.entitlements
        library.check_complete(entitlements, fetched.total_docs)
        # Kept whatever happens next: true of the download either way, and
        # a page read once need not be asked for again.
        conn.executemany(
            "INSERT OR REPLACE INTO library_files VALUES (?,?,?)",
            [(i, ",".join(platforms), ",".join(formats))
             for i, (platforms, formats) in fetched.files.items()])
        conn.commit()
        parsed = _parse(conn, old, entitlements)
        _refuse_an_emptied_catalog(conn, entitlements, parsed)
        result = _store(conn, old, entitlements, parsed)
        new_orders = purchases.store_lines(conn, fetched.purchases or [])
        conn.commit()
        http = _http if _http is not None else _cover_session()
        downloaded = _download_covers(conn, http, covers_dir)
        print(f"Fetched {len(entitlements)} library entries: {result.new_items} "
              f"new items, {result.keys} keys. Left out: "
              f"{_left_out_summary(parsed.left_out)}. Covers downloaded: {downloaded}.")
        unidentified = parsed.left_out.get(library.UNIDENTIFIED, 0)
        if fetched.files_error:
            print(f"Not every new purchase could be read: {fetched.files_error}.")
        if unidentified:
            print(f"{unidentified} download{'' if unidentified == 1 else 's'} could "
                  f"not be identified and {'was' if unidentified == 1 else 'were'} "
                  "left out" + ("; the next extract tries again."
                                if fetched.files_error else
                                ": neither its files nor its names say what it is."
                                if unidentified == 1 else
                                ": neither their files nor their names say "
                                "what they are."))
        if fetched.purchases_error:
            print("Purchase dates were not updated: "
                  f"{fetched.purchases_error}.")
        elif fetched.purchases is not None:
            print(f"Purchase dates: {new_orders} new "
                  f"order{'' if new_orders == 1 else 's'}.")
        if result.unmapped_hides:
            print(f"{result.unmapped_hides} hidden keys could not be matched; "
                  "see the Keys tab.")
    finally:
        conn.close()


def _refuse_an_emptied_catalog(conn, entitlements, parsed):
    """Stop a harvest that would empty a catalog that is not empty.

    A failed answer can arrive complete by its own count (0 of 0), and a
    renamed field can drop every key; either would otherwise be stored as
    the truth, wiping the Keys tab. Keys left out because Humble says they
    were given away are still keys, so they do not trip it.
    """
    has_items = conn.execute("SELECT 1 FROM items LIMIT 1").fetchone()
    has_keys = conn.execute(
        f"SELECT 1 FROM {db.keys_table(conn)} LIMIT 1").fetchone()
    if has_items and not entitlements:
        raise library.MalformedLibrary(
            "Humble returned no library entries but the catalog has items; "
            "nothing was written")
    if (has_keys and not parsed.keys
            and not parsed.left_out.get(library.GIFTED_KEY)):
        raise library.MalformedLibrary(
            "Humble's library held no keys but the catalog has keys; "
            "Humble may have changed the page; nothing was written")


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


def _known(conn, old):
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
    return frozenset(known | set(old.items))


def _read_files(conn):
    """{download id: (platforms, formats)} from every purchase page read."""
    return {r[0]: (set(filter(None, r[1].split(","))), set(filter(None, r[2].split(","))))
            for r in conn.execute(
                "SELECT download_id, platforms, formats FROM library_files")}


def _files_by_product(conn, old, entitlements):
    """{contentId: (platforms, formats)}, from the old orders or a page."""
    read, files = _read_files(conn), {}
    for entry in entitlements:
        found = [read[i] for i in library.download_ids(entry) if i in read]
        name = as_text(as_mapping(entry).get("contentId"))
        if name is None or name in old.files or not found:
            continue
        platforms, formats = files.setdefault(name, (set(), set()))
        for some_platforms, some_formats in found:
            platforms |= some_platforms
            formats |= some_formats
    # A download Humble lists no files for stays unidentified, so it is
    # counted as that rather than passed off as a game.
    files = {name: found for name, found in files.items() if any(found)}
    return {**files, **old.files}


def _purchases_to_read(conn, old, entitlements):
    """The purchase pages holding a download nothing describes yet."""
    read = _read_files(conn)
    wanted = {as_text(as_mapping(e).get("productEntitlementId")): None
              for e in entitlements
              if library.is_product(e)
              and as_text(as_mapping(e).get("contentId")) not in old.files
              and not all(i in read for i in library.download_ids(e))}
    return [product for product in wanted if product]


def _parse(conn, old, entitlements):
    return library.parse_library(entitlements, _known(conn, old),
                                 _files_by_product(conn, old, entitlements))


def _store(conn, old, entitlements, parsed):
    """Store the library plus what only the old orders still list."""
    items, keys = old_orders.delisted(old, entitlements, parsed)
    parsed = replace(parsed, items=parsed.items + items, keys=parsed.keys + keys)
    return store.store_library(conn, parsed, entitlements,
                               datetime.now(timezone.utc).isoformat(),
                               details=old.items)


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
        print("Nothing cached to rebuild from; run extract first.")
        return
    old = old_orders.read(conn)
    _store(conn, old, entitlements, _parse(conn, old, entitlements))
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
