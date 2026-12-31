"""Write a parsed Humble library into the catalog.

Owner data rules, unchanged from the order-API harvest: a new
machine_name inserts an item and restores what user_item_data preserved
across a reset; an existing item's name, owner fields and enrichment are
never written; a merged-away machine_name links its bundle to the item it
was merged into rather than coming back; items missing from the library
are not deleted.

An existing item's type is recomputed only from its files. Names alone
can promote nothing and demote an audiobook or comic to an ebook, so a
type guessed from names is never written over one already there. Nor is
one the old orders settled, nor one the owner set by hand.
"""
import json
from dataclasses import dataclass

from humble_catalog import db, library, shapes


@dataclass(frozen=True)
class StoreResult:
    new_items: int
    keys: int
    unmapped_hides: int


def _store_item(conn, item, old=None):
    """Write one LibraryItem; returns 1 if it inserted a new item.

    `old` is what the retired order cache knew about it (see
    old_orders.read); written only when the item is (re)created.
    """
    tomb = conn.execute("SELECT kept_item_id FROM merges WHERE dropped_machine_name=?",
                        (item.machine_name,)).fetchone()
    row = conn.execute("SELECT id FROM items WHERE machine_name=?",
                       (item.machine_name,)).fetchone()
    new = 0
    if tomb is not None:
        item_id = tomb["kept_item_id"]
    elif row is not None:
        item_id = row["id"]
        if item.from_files and not old:
            conn.execute(
                "UPDATE items SET type=? WHERE id=? AND type_overridden=0 "
                "AND NOT (type='comic' AND ?='ebook')", (item.type, item_id, item.type))
    else:
        new = 1
        old = old or {}
        # A rebuild after `reset` recreates items the old order data had
        # classified; its type, publisher and cover beat a guess from names.
        item_id = conn.execute(
            "INSERT INTO items (machine_name, name, type, publisher, cover_url) "
            "VALUES (?,?,?,?,?)",
            (item.machine_name, old.get("title") or item.name, old.get("type") or item.type,
             old.get("publisher"), old.get("cover_url"))).lastrowid
        conn.execute("INSERT INTO enrichment (item_id) VALUES (?)", (item_id,))
        # Only on re-creation (a rebuild after reset): a live item takes the
        # branch above, so a stale snapshot never overwrites a live edit.
        saved = conn.execute(
            "SELECT my_rating, user_tags, user_comment, read_status "
            "FROM user_item_data WHERE machine_name=?", (item.machine_name,)).fetchone()
        if saved is not None:
            # COALESCE: a pre-read_status snapshot holds NULL, the column not.
            conn.execute(
                "UPDATE items SET my_rating=?, user_tags=?, user_comment=?, "
                "read_status=COALESCE(?, 'unread') WHERE id=?",
                (saved["my_rating"], saved["user_tags"], saved["user_comment"],
                 saved["read_status"], item_id))
    if tomb is None:
        formats = (old or {}).get("formats") or item.formats
        if not conn.execute("SELECT 1 FROM downloads WHERE item_id=? AND kind='humble'",
                            (item_id,)).fetchone():
            conn.execute("INSERT INTO downloads (item_id, kind, url, formats) "
                         "VALUES (?, 'humble', ?, ?)", (item_id, db.LIBRARY_URL, formats))
        elif formats:
            # Only where nothing was known: the files are read after the
            # item in a catalog that predates library_files.
            conn.execute("UPDATE downloads SET formats=? WHERE item_id=? "
                         "AND kind='humble' AND COALESCE(formats, '')=''",
                         (formats, item_id))
    # The old orders name bundles the library no longer does; they are
    # added only with the item, like the rest of what those orders knew.
    for name in sorted(set(item.bundles) | (set((old or {}).get("bundles", ()))
                                            if new else set())):
        conn.execute("INSERT OR IGNORE INTO bundles (name) VALUES (?)", (name,))
        conn.execute("INSERT OR IGNORE INTO item_bundles (item_id, bundle_name) "
                     "VALUES (?,?)", (item_id, name))
    return new


def _hide_target(keys, gamekey, machine_name):
    """The entitlement id an old (gamekey, machine_name) hide names, or None.

    The old key's order gamekey reappears as the key entitlement's
    gameKey, so that pair names one key exactly. Failing that, a
    machine_name only one key carries still names it; a game keyed in two
    bundles does not, and guessing would hide the wrong one.
    """
    exact = [k.entitlement_id for k in keys
             if k.game_key == gamekey and k.machine_name == machine_name]
    if len(exact) == 1:
        return exact[0]
    by_name = [k.entitlement_id for k in keys if k.machine_name == machine_name]
    return by_name[0] if len(by_name) == 1 else None


def _swap_hides(conn, keys=()):
    """Move order-API hides onto entitlement ids; returns how many could not.

    Runs once, on the first harvest after schema 14: while hidden_keys
    still has a gamekey column. A hide that names no key is kept in
    hidden_keys_unmapped rather than dropped -- it records something no
    harvest can recover -- and keys.stale_hides reports it.
    """
    if "gamekey" not in {r[1] for r in conn.execute("PRAGMA table_info(hidden_keys)")}:
        return 0
    conn.execute("CREATE TABLE IF NOT EXISTS hidden_keys_unmapped ("
                 "gamekey TEXT NOT NULL, machine_name TEXT NOT NULL, "
                 "hidden_at TEXT NOT NULL, PRIMARY KEY (gamekey, machine_name))")
    conn.execute("CREATE TABLE hidden_keys_v14 ("
                 "entitlement_id TEXT PRIMARY KEY, hidden_at TEXT NOT NULL)")
    unmapped = 0
    for row in conn.execute("SELECT gamekey, machine_name, hidden_at FROM hidden_keys "
                            "ORDER BY hidden_at").fetchall():
        target = _hide_target(keys, row[0], row[1])
        if target is None:
            unmapped += 1
            conn.execute("INSERT OR IGNORE INTO hidden_keys_unmapped VALUES (?,?,?)",
                         tuple(row))
        else:
            conn.execute("INSERT OR IGNORE INTO hidden_keys_v14 VALUES (?,?)",
                         (target, row[2]))
    conn.execute("DROP TABLE hidden_keys")
    conn.execute("ALTER TABLE hidden_keys_v14 RENAME TO hidden_keys")
    return unmapped


def _forget_departed_keys(conn, fetched_ids):
    """Empty the keys of cached entries this library no longer has.

    Otherwise a reparse would bring them back. The entry itself stays: an
    item is never removed when its download goes, so a rebuild after a
    reset must still find it.
    """
    for entry_id, raw in conn.execute(
            "SELECT entitlement_id, json FROM raw_library").fetchall():
        if entry_id in fetched_ids:
            continue
        entry = json.loads(raw)
        holds = shapes.as_mapping(entry.get("entitlements"))
        if holds.get("keys"):
            entry["entitlements"] = {**holds, "keys": []}
            conn.execute("UPDATE raw_library SET json=? WHERE entitlement_id=?",
                         (json.dumps(entry, sort_keys=True), entry_id))


def store_library(conn, parsed, entitlements, fetched_at, details=None):
    """Write a parsed library and its raw entitlements, in one transaction.

    `parsed` is library.parse_library(entitlements, ...), plus what only
    the old orders still list. Keys are replaced wholesale, so one in
    neither is gone. On the first harvest after schema 14 the
    order-API keys and hides are retired here (see _swap_hides).
    """
    conn.commit()
    try:
        conn.execute("BEGIN")
        fetched_ids = set()
        for entry in shapes.as_list(entitlements):
            entry = library.strip_entitlement(entry)
            fetched_ids.add(shapes.as_text(entry.get("id")))
            conn.execute(
                "INSERT OR REPLACE INTO raw_library (entitlement_id, fetched_at, json) "
                "VALUES (?,?,?)",
                (shapes.as_text(entry.get("id")), fetched_at,
                 json.dumps(entry, sort_keys=True)))
        _forget_departed_keys(conn, fetched_ids)
        details = details or {}
        new_items = sum(_store_item(conn, item, details.get(item.machine_name))
                        for item in parsed.items)
        conn.execute("DELETE FROM external_keys")
        conn.executemany(
            "INSERT OR REPLACE INTO external_keys (entitlement_id, machine_name, "
            "bundle_name, human_name, key_type, game_key, raw) VALUES (?,?,?,?,?,?,?)",
            [(k.entitlement_id, k.machine_name, k.bundle_name, k.human_name,
              k.key_type, k.game_key, k.raw) for k in parsed.keys])
        unmapped = _swap_hides(conn, parsed.keys)
        conn.execute("DROP TABLE IF EXISTS external_keys_legacy")
        conn.commit()
    except BaseException:
        conn.rollback()
        raise
    return StoreResult(new_items=new_items, keys=len(parsed.keys),
                       unmapped_hides=unmapped)
