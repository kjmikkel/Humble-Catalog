import json

import pytest

from humble_catalog import db, library, store

from test_migrate_library_harvest import BOOKS, GAMES, _old_catalog

KEY_TEXT = "EXMPL-KEY00-TEXT0"
NOW = "2026-11-22T12:00:00+00:00"


def _download(content_id, title, sub_title=BOOKS):
    return {"id": f"ent-{content_id}-{sub_title}", "contentId": content_id,
            "title": title, "subTitle": sub_title, "type": "download_drm_free",
            "entitlements": {"keys": [], "downloads": []}}


def _key(key_id, game_key="key789", revealed=True):
    redemption = {"keyFormatted": KEY_TEXT} if revealed else {}
    return {"id": key_id, "title": "Widget Quest", "type": "steam",
            "gameKey": game_key, "redemptionData": redemption}


def _keyed(content_id="widgetquest_steam", sub_title=GAMES, keys=None,
           entry_id=None):
    return {"id": entry_id or f"ent-{content_id}-{sub_title}",
            "contentId": content_id, "title": "Widget Quest",
            "subTitle": sub_title, "type": "steam",
            "entitlements": {"keys": keys if keys is not None
                             else [_key("key-ent-1")], "downloads": []}}


def _known(conn):
    return frozenset(r[0] for r in conn.execute(
        "SELECT machine_name FROM items "
        "UNION SELECT dropped_machine_name FROM merges"))


def _store(conn, entries):
    parsed = library.parse_library(entries, _known(conn))
    return store.store_library(conn, parsed, entries, NOW)


@pytest.fixture
def conn(tmp_path):
    c = db.connect(_old_catalog(tmp_path / "catalog.db"))
    yield c
    c.close()


def _row(conn, sql, *args):
    row = conn.execute(sql, args).fetchone()
    return tuple(row) if row is not None else None


def test_new_items_get_a_library_download_and_an_enrichment_row(conn):
    result = _store(conn, [_download("saltandsextant_examplepress",
                                     "Salt and Sextant")])
    item_id, kind = _row(conn, "SELECT id, type FROM items WHERE machine_name=?",
                         "saltandsextant_examplepress")
    assert kind == "ebook"
    assert _row(conn, "SELECT url, formats FROM downloads WHERE item_id=?",
                item_id) == (db.LIBRARY_URL, "")
    assert _row(conn, "SELECT status FROM enrichment WHERE item_id=?",
                item_id) == ("pending",)
    assert _row(conn, "SELECT bundle_name FROM item_bundles WHERE item_id=?",
                item_id) == (BOOKS,)
    assert result.new_items == 1


def test_an_existing_items_name_type_and_owner_fields_are_untouched(conn):
    conn.execute("UPDATE items SET type='audiobook' WHERE id=1")
    conn.commit()
    result = _store(conn, [_download("quietharbor_examplepress",
                                     "A Renamed Harbor", sub_title="Bundle One")])
    assert _row(conn, "SELECT name, type, my_rating, user_tags, read_status "
                "FROM items WHERE id=1") == (
        "The Quiet Harbor: A Novel", "audiobook", 4, '["cosy"]', "read")
    assert sorted(r[0] for r in conn.execute(
        "SELECT bundle_name FROM item_bundles WHERE item_id=1")) == [
        "Bundle One", BOOKS]
    assert result.new_items == 0


def test_an_existing_item_keeps_its_formats(conn):
    _store(conn, [_download("quietharbor_examplepress", "The Quiet Harbor: A Novel")])
    assert [tuple(r) for r in conn.execute(
        "SELECT url, formats FROM downloads WHERE item_id=1")] == [
        (db.LIBRARY_URL, "epub,mobi,pdf")]


def test_a_merged_away_item_links_its_bundle_to_the_survivor(conn):
    _store(conn, [_download("quietharbor_reissue_examplepress",
                            "The Quiet Harbor: A Novel", sub_title="Bundle One")])
    assert _row(conn, "SELECT COUNT(*) FROM items WHERE machine_name=?",
                "quietharbor_reissue_examplepress") == (0,)
    assert ("Bundle One",) in [tuple(r) for r in conn.execute(
        "SELECT bundle_name FROM item_bundles WHERE item_id=1")]


def test_user_item_data_is_restored_for_a_recreated_item(conn):
    conn.execute("INSERT INTO user_item_data (machine_name, my_rating, "
                 "read_status) VALUES ('saltandsextant_examplepress', 5, 'reading')")
    conn.commit()
    _store(conn, [_download("saltandsextant_examplepress", "Salt and Sextant")])
    assert _row(conn, "SELECT my_rating, read_status FROM items "
                "WHERE machine_name='saltandsextant_examplepress'") == (5, "reading")


def test_the_raw_cache_never_holds_key_text(conn):
    _store(conn, [_keyed()])
    for (table,) in conn.execute(
            "SELECT name FROM sqlite_master WHERE type='table'").fetchall():
        cols = [r[1] for r in conn.execute(f"PRAGMA table_info({table})")]
        for col in cols:
            hit = conn.execute(
                f"SELECT 1 FROM {table} WHERE CAST({col} AS TEXT) LIKE ?",
                (f"%{KEY_TEXT}%",)).fetchone()
            assert hit is None, (table, col)
    cached = json.loads(_row(conn, "SELECT json FROM raw_library")[0])
    assert cached["entitlements"]["keys"][0]["revealed"] is True


def test_every_entitlement_is_cached(conn):
    _store(conn, [_keyed(), _download("hollowcrypt_examplegames", "The Hollow Crypt",
                                      sub_title="Humble Game Bundle: Samples")])
    assert _row(conn, "SELECT COUNT(*) FROM raw_library") == (2,)


def test_keys_are_replaced_wholesale(conn):
    _store(conn, [_keyed(keys=[_key("key-ent-1"), _key("key-ent-2")])])
    _store(conn, [_keyed(keys=[_key("key-ent-2")])])
    assert [r[0] for r in conn.execute("SELECT entitlement_id FROM external_keys")] \
        == ["key-ent-2"]


def test_keys_carry_their_bundle_name(conn):
    result = _store(conn, [_keyed()])
    assert _row(conn, "SELECT machine_name, bundle_name, key_type, game_key "
                "FROM external_keys") == ("widgetquest_steam", GAMES, "steam", "key789")
    assert result.keys == 1


def test_first_harvest_maps_legacy_hides_by_game_key(conn):
    result = _store(conn, [_keyed()])
    assert [tuple(r) for r in conn.execute("SELECT * FROM hidden_keys")] == [
        ("key-ent-1", "2026-01-01T00:00:00")]
    assert result.unmapped_hides == 0


def test_a_game_keyed_in_two_bundles_maps_each_hide_to_its_own_key(conn):
    conn.execute("INSERT INTO hidden_keys VALUES ('other42', 'widgetquest_steam', "
                 "'2026-02-02T00:00:00')")
    conn.commit()
    _store(conn, [
        _keyed(keys=[_key("key-ent-1", game_key="key789")]),
        _keyed(sub_title="Bundle One", keys=[_key("key-ent-2", game_key="other42")])])
    assert sorted(tuple(r) for r in conn.execute("SELECT * FROM hidden_keys")) == [
        ("key-ent-1", "2026-01-01T00:00:00"), ("key-ent-2", "2026-02-02T00:00:00")]


def test_a_hide_falls_back_to_a_machine_name_that_names_one_key(conn):
    result = _store(conn, [_keyed(keys=[_key("key-ent-1", game_key=None)])])
    assert [r[0] for r in conn.execute("SELECT entitlement_id FROM hidden_keys")] \
        == ["key-ent-1"]
    assert result.unmapped_hides == 0


def test_an_ambiguous_hide_is_kept_and_counted(conn):
    result = _store(conn, [
        _keyed(keys=[_key("key-ent-1", game_key=None)]),
        _keyed(sub_title="Bundle One", keys=[_key("key-ent-2", game_key=None)])])
    assert result.unmapped_hides == 1
    assert [tuple(r) for r in conn.execute("SELECT * FROM hidden_keys_unmapped")] \
        == [("key789", "widgetquest_steam", "2026-01-01T00:00:00")]
    assert conn.execute("SELECT COUNT(*) FROM hidden_keys").fetchone()[0] == 0


def test_the_legacy_table_is_gone_after_the_first_harvest(conn):
    _store(conn, [_keyed()])
    assert db.keys_table(conn) == "external_keys"
    assert [r[1] for r in conn.execute("PRAGMA table_info(hidden_keys)")] == [
        "entitlement_id", "hidden_at"]


def test_a_second_harvest_keeps_the_mapped_hides(conn):
    _store(conn, [_keyed()])
    result = _store(conn, [_keyed()])
    assert [r[0] for r in conn.execute("SELECT entitlement_id FROM hidden_keys")] \
        == ["key-ent-1"]
    assert result.unmapped_hides == 0


def test_a_failed_store_writes_nothing(conn, monkeypatch):
    entries = [_keyed(), _download("saltandsextant_examplepress", "Salt and Sextant")]
    parsed = library.parse_library(entries, _known(conn))
    real = store._swap_hides

    def boom(c, keys=()):
        real(c, keys)
        raise RuntimeError("disk on fire")
    monkeypatch.setattr(store, "_swap_hides", boom)
    with pytest.raises(RuntimeError):
        store.store_library(conn, parsed, entries, NOW)
    assert db.keys_table(conn) == "external_keys_legacy"
    assert conn.execute("SELECT COUNT(*) FROM raw_library").fetchone()[0] == 0
    assert conn.execute("SELECT COUNT(*) FROM items WHERE machine_name="
                        "'saltandsextant_examplepress'").fetchone()[0] == 0
