"""Schema 14: bundles by name, keys by entitlement, no dates or order links.

Each test builds a catalog in the shape every build before the library
harvest wrote (user_version 13), from invented data, and opens it with
db.connect -- the one path that migrates.
"""
import json
import sqlite3

import pytest

from humble_catalog import backup, db, game_match

from schema13 import SCHEMA as OLD_SCHEMA

BOOKS = "Humble Book Bundle: The World of Examplia"
GAMES = "Humble Game Bundle: Key Vault"


def _old_catalog(path):
    conn = sqlite3.connect(path)
    conn.executescript(OLD_SCHEMA)
    conn.executemany("INSERT INTO bundles VALUES (?,?,?,?)", [
        ("abc123", BOOKS, "https://www.humblebundle.com/downloads?key=abc123",
         "2024-01-02T00:00:00"),
        # A second order of the same bundle name: collapses into one row.
        ("def456", BOOKS, "https://www.humblebundle.com/downloads?key=def456",
         "2025-03-04T00:00:00"),
        ("key789", GAMES, "https://www.humblebundle.com/downloads?key=key789",
         "2023-05-06T00:00:00"),
    ])
    conn.executemany(
        "INSERT INTO items (id, machine_name, name, type, my_rating, user_tags, "
        "read_status) VALUES (?,?,?,?,?,?,?)", [
            (1, "quietharbor_examplepress", "The Quiet Harbor: A Novel",
             "ebook", 4, '["cosy"]', "read"),
            (2, "copperalmanac_examplepress", "The Copper Almanac", "ebook",
             None, None, "unread"),
        ])
    conn.executemany("INSERT INTO enrichment (item_id) VALUES (?)", [(1,), (2,)])
    conn.executemany("INSERT INTO item_bundles VALUES (?,?)",
                     [(1, "abc123"), (1, "def456"), (2, "def456")])
    conn.executemany(
        "INSERT INTO downloads (item_id, kind, url, formats) VALUES (?,?,?,?)", [
            (1, "humble", "https://www.humblebundle.com/downloads?key=abc123",
             "epub,pdf"),
            (1, "humble", "https://www.humblebundle.com/downloads?key=def456",
             "mobi,pdf"),
            (2, "humble", "https://www.humblebundle.com/downloads?key=def456", ""),
        ])
    conn.execute("INSERT INTO merges VALUES (?,?)",
                 ("quietharbor_reissue_examplepress", 1))
    conn.execute("INSERT INTO external_keys VALUES (?,?,?,?,?)", (
        "key789", "widgetquest_steam", "Widget Quest", "steam",
        json.dumps({"machine_name": "widgetquest_steam"})))
    conn.execute("INSERT INTO hidden_keys VALUES (?,?,?)",
                 ("key789", "widgetquest_steam", "2026-01-01T00:00:00"))
    conn.execute("INSERT INTO raw_orders VALUES (?,?,?)",
                 ("abc123", "2026-01-01", "{}"))
    conn.execute("PRAGMA user_version = 13")
    conn.commit()
    conn.close()
    return path


@pytest.fixture
def old(tmp_path):
    return _old_catalog(tmp_path / "catalog.db")


def _columns(conn, table):
    return [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]


def _migrated(path):
    conn = db.connect(path)
    return conn


def test_the_migration_backs_up_first(old, capsys):
    _migrated(old).close()
    snapshots = list((old.parent / "backups").glob("catalog-*.db"))
    assert len(snapshots) == 1
    snap = sqlite3.connect(snapshots[0])
    try:
        assert "gamekey" in _columns(snap, "bundles")
    finally:
        snap.close()
    assert str(snapshots[0]) in capsys.readouterr().out


def test_the_migration_sets_schema_14(old):
    conn = _migrated(old)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 14


def test_bundles_are_names_only(old):
    conn = _migrated(old)
    assert _columns(conn, "bundles") == ["name"]
    assert sorted(r[0] for r in conn.execute("SELECT name FROM bundles")) == [
        BOOKS, GAMES]


def test_item_bundles_follow_the_names(old):
    conn = _migrated(old)
    assert _columns(conn, "item_bundles") == ["item_id", "bundle_name"]
    assert sorted(tuple(r) for r in conn.execute(
        "SELECT item_id, bundle_name FROM item_bundles")) == [(1, BOOKS), (2, BOOKS)]


def test_owner_data_and_merges_survive(old):
    conn = _migrated(old)
    row = conn.execute("SELECT my_rating, user_tags, read_status FROM items "
                       "WHERE id=1").fetchone()
    assert tuple(row) == (4, '["cosy"]', "read")
    assert [tuple(r) for r in conn.execute("SELECT * FROM merges")] == [
        ("quietharbor_reissue_examplepress", 1)]


def test_old_keys_move_to_the_legacy_table_with_their_bundle_name(old):
    conn = _migrated(old)
    rows = conn.execute("SELECT gamekey, machine_name, bundle_name, human_name, "
                        "key_type FROM external_keys_legacy").fetchall()
    assert [tuple(r) for r in rows] == [
        ("key789", "widgetquest_steam", GAMES, "Widget Quest", "steam")]
    assert _columns(conn, "external_keys") == [
        "entitlement_id", "machine_name", "bundle_name", "human_name",
        "key_type", "game_key", "raw"]
    assert conn.execute("SELECT COUNT(*) FROM external_keys").fetchone()[0] == 0


def test_hidden_keys_and_raw_orders_are_untouched(old):
    conn = _migrated(old)
    assert [tuple(r) for r in conn.execute("SELECT * FROM hidden_keys")] == [
        ("key789", "widgetquest_steam", "2026-01-01T00:00:00")]
    assert conn.execute("SELECT COUNT(*) FROM raw_orders").fetchone()[0] == 1


def test_raw_library_exists(old):
    conn = _migrated(old)
    assert _columns(conn, "raw_library") == ["entitlement_id", "fetched_at", "json"]


def test_humble_downloads_become_one_library_link_keeping_formats(old):
    conn = _migrated(old)
    rows = conn.execute("SELECT item_id, url, formats FROM downloads "
                        "WHERE kind='humble' ORDER BY item_id").fetchall()
    assert [tuple(r) for r in rows] == [
        (1, db.LIBRARY_URL, "epub,mobi,pdf"), (2, db.LIBRARY_URL, "")]


def test_the_migrated_catalog_passes_the_foreign_key_check(old):
    conn = _migrated(old)
    assert conn.execute("PRAGMA foreign_key_check").fetchall() == []


def test_fetch_items_lists_bundle_names_only(old):
    conn = _migrated(old)
    item = next(i for i in db.fetch_items(conn) if i["id"] == 1)
    assert item["bundles"] == [{"name": BOOKS}]
    assert item["formats"] == ["epub", "mobi", "pdf"]


def test_merge_items_moves_bundle_links_by_name(old):
    conn = _migrated(old)
    conn.execute("INSERT INTO bundles VALUES ('Bundle One')")
    conn.execute("INSERT INTO item_bundles VALUES (2, 'Bundle One')")
    assert db.merge_items(conn, 1, 2)
    assert sorted(r[0] for r in conn.execute(
        "SELECT bundle_name FROM item_bundles WHERE item_id=1")) == [
        "Bundle One", BOOKS]


def test_a_second_connect_is_a_no_op(old):
    _migrated(old).close()
    conn = _migrated(old)
    assert conn.execute("SELECT COUNT(*) FROM bundles").fetchone()[0] == 2
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 14
    assert len(list((old.parent / "backups").glob("catalog-*.db"))) == 1


def _still_old(path):
    conn = sqlite3.connect(path)
    try:
        assert "gamekey" in _columns(conn, "bundles")
        assert conn.execute("PRAGMA user_version").fetchone()[0] == 13
        assert conn.execute("SELECT COUNT(*) FROM downloads").fetchone()[0] == 3
    finally:
        conn.close()


def test_a_failed_backup_changes_nothing(old, monkeypatch):
    monkeypatch.setattr(backup, "run", lambda **kw: None)
    with pytest.raises(RuntimeError, match="backup failed"):
        db.connect(old)
    _still_old(old)


def test_a_failure_mid_migration_rolls_back(old, monkeypatch):
    def boom(conn):
        raise RuntimeError("disk on fire")
    monkeypatch.setattr(db, "_library_downloads", boom)
    with pytest.raises(RuntimeError, match="disk on fire"):
        db.connect(old)
    _still_old(old)


def test_a_new_database_needs_no_migration(tmp_path):
    conn = db.connect(tmp_path / "new.db")
    assert _columns(conn, "bundles") == ["name"]
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 14
    assert not (tmp_path / "backups").exists()


def test_an_in_memory_database_migrates_without_a_backup(tmp_path):
    conn = db.connect(":memory:")
    assert _columns(conn, "item_bundles") == ["item_id", "bundle_name"]


def test_keyed_games_read_the_legacy_keys_until_the_first_harvest(old):
    conn = _migrated(old)
    assert db.keys_table(conn) == "external_keys_legacy"
    assert [(t[1], t[2], t[3]) for t in game_match.keyed_games(conn)] == [
        ("Widget Quest", "steam", GAMES)]


def test_keyed_games_read_the_library_keys_after_it(tmp_path):
    conn = db.connect(tmp_path / "new.db")
    conn.execute("INSERT INTO external_keys (entitlement_id, machine_name, "
                 "bundle_name, human_name, key_type) VALUES "
                 "('ent-1', 'widgetquest', ?, 'Widget Quest', 'steam')", (GAMES,))
    assert [(t[1], t[2], t[3]) for t in game_match.keyed_games(conn)] == [
        ("Widget Quest", "steam", GAMES)]
