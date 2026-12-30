import datetime as dt
import json

from humble_catalog import db, import_games, keys, library, store, titles

from test_migrate_library_harvest import GAMES, _old_catalog

NOW = dt.datetime(2026, 7, 30, tzinfo=dt.timezone.utc)


def _key_id(product):
    return "ent-" + product.lower().replace(" ", "")


def _conn(tmp_path, rows, library=(("steam", "Widget Quest"),),
          imported=("steam",), hidden=()):
    """A catalog holding `rows` as keys and `library` as imported games.

    `rows` is [(product, key_type, raw_extra)]; raw_extra is merged into
    the stored blob, so a test names only the fields it cares about.
    Every key belongs to one invented bundle. `hidden` names the products
    the owner has marked resolved.
    """
    conn = db.connect(tmp_path / "catalog.db")
    for product, key_type, extra in rows:
        machine = product.lower().replace(" ", "") + "_ex"
        # The stored blob: a key entitlement after strip_key_text.
        raw = {"id": _key_id(product), "title": product, "type": key_type,
               "revealed": False}
        raw.update(extra or {})
        conn.execute(
            "INSERT INTO external_keys (entitlement_id, machine_name, "
            "bundle_name, human_name, key_type, raw) "
            "VALUES (?, ?, 'Humble Game Bundle: Key Vault', ?, ?, ?)",
            (_key_id(product), machine, product, key_type, json.dumps(raw)))
    for product in hidden:
        conn.execute(
            "INSERT INTO hidden_keys (entitlement_id, hidden_at) "
            "VALUES (?, '2026-07-31T00:00:00+00:00')", (_key_id(product),))
    conn.commit()
    for store in imported:
        games = [{"store_id": f"{store}-{n}", "title": title,
                  "normalized_title": titles.clean_game_title(title),
                  "source_timestamp": None}
                 for n, (owner, title) in enumerate(library) if owner == store]
        if games:
            import_games.store_games(conn, store, games, "test")
        else:
            # store_games refuses to write an empty import on purpose -- a
            # private Steam profile and a logged-out Heroic store both look
            # like "sold everything". So the one test that needs an imported
            # store with no games writes the game_imports row by hand.
            conn.execute("INSERT INTO game_imports (store, imported_at, "
                         "count, source) VALUES (?, ?, 0, 'test')",
                         (store, "2026-07-25T00:00:00+00:00"))
            conn.commit()
    return conn


def _states(tmp_path, rows, **kw):
    conn = _conn(tmp_path, rows, **kw)
    try:
        return keys.report(conn, now=NOW)["counts"]
    finally:
        conn.close()


def test_store_for_strips_the_keyless_suffix():
    assert keys.store_for("gog_keyless") == "gog"
    assert keys.store_for("epic_keyless") == "epic"
    assert keys.store_for("steam") == "steam"
    assert keys.store_for(None) is None


def test_a_key_whose_game_is_in_its_own_library_is_matched(tmp_path):
    counts = _states(tmp_path, [("Widget Quest", "steam", None)])
    assert counts["matched"] == 1
    assert counts["unredeemed"] == 0


def test_a_key_whose_game_is_in_no_library_is_unredeemed(tmp_path):
    counts = _states(tmp_path, [("Cinder Vale", "steam", None)])
    assert counts["unredeemed"] == 1


def test_a_key_for_a_store_with_no_importer_is_never_unredeemed(tmp_path):
    # The backlog's central limit: uplay has no importer, so "not in any
    # library" is unfalsifiable there. It is a third state, not a verdict.
    counts = _states(tmp_path, [("Verdant Reach", "uplay", None)])
    assert counts["uncheckable"] == 1
    assert counts["unredeemed"] == 0


def test_a_game_owned_only_on_another_store_still_reports_unredeemed(tmp_path):
    # THE design decision. A steam key is redeemed into steam; the game
    # sitting in the gog library says nothing about whether the key landed.
    # Do not "fix" this into pooling the libraries -- bundle_preview pools
    # them because it asks a different question.
    counts = _states(tmp_path, [("Pixel Harbor", "steam", None)],
                     library=(("gog", "Pixel Harbor"),),
                     imported=("steam", "gog"))
    assert counts["unredeemed"] == 1
    assert counts["matched"] == 0


def test_a_near_match_against_its_own_store_is_uncertain(tmp_path):
    # Starfall Rally Turbo against the owned Starfall Rally: the 80-92 band.
    counts = _states(tmp_path, [("Starfall Rally Turbo", "steam", None)],
                     library=(("steam", "Starfall Rally"),))
    assert counts["uncertain"] == 1


def test_the_four_states_partition_every_key(tmp_path):
    conn = _conn(tmp_path, [("Widget Quest", "steam", None),
                            ("Cinder Vale", "steam", None),
                            ("Verdant Reach", "uplay", None),
                            ("Starfall Rally Turbo", "steam", None)],
                 library=(("steam", "Widget Quest"),
                          ("steam", "Starfall Rally")))
    try:
        report = keys.report(conn, now=NOW)
    finally:
        conn.close()
    assert sum(report["counts"].values()) == report["total"] == 4
    assert report["reported"] == 3          # everything but `matched`


def test_an_imported_store_holding_no_games_still_checks(tmp_path):
    # An imported store with an empty library is not uncheckable: the
    # import happened and found nothing, so nothing there is redeemed.
    counts = _states(tmp_path, [("Cinder Vale", "steam", None)],
                     library=(), imported=("steam",))
    assert counts["unredeemed"] == 1
    assert counts["uncheckable"] == 0


def test_parse_expiry_normalizes_to_utc():
    assert keys.parse_expiry("2026-08-11T00:00:00") == dt.datetime(
        2026, 8, 11, tzinfo=dt.timezone.utc)
    assert keys.parse_expiry("2026-08-11T00:00:00Z") == dt.datetime(
        2026, 8, 11, tzinfo=dt.timezone.utc)
    assert keys.parse_expiry(None) is None
    assert keys.parse_expiry("not a date") is None


def _rows(tmp_path, rows, **kw):
    conn = _conn(tmp_path, rows, **kw)
    try:
        return keys.report(conn, now=NOW)["rows"]
    finally:
        conn.close()


def test_a_matched_key_is_counted_but_not_listed(tmp_path):
    # `matched` means "nothing to do here"; listing it would bury the rest.
    rows = _rows(tmp_path, [("Widget Quest", "steam", None),
                            ("Cinder Vale", "steam", None)])
    assert [r["product"] for r in rows] == ["Cinder Vale"]


def test_a_row_carries_its_bundle_machine_name_and_reveal_state(tmp_path):
    rows = _rows(tmp_path, [("Cinder Vale", "steam", {"revealed": True})])
    row = rows[0]
    assert row["bundle"] == "Humble Game Bundle: Key Vault"
    assert row["machine_name"] == "cindervale_ex"
    assert row["key_id"] == "ent-cindervale"
    assert row["store"] == "steam"
    # "revealed", never "redeemed": Humble sets this field the moment the
    # key's value is DISPLAYED, which says nothing about activation.
    assert row["revealed"] is True


def test_a_key_never_revealed_says_so(tmp_path):
    rows = _rows(tmp_path, [("Cinder Vale", "steam", None)])
    assert rows[0]["revealed"] is False


def test_an_uncertain_row_carries_what_it_nearly_matched(tmp_path):
    rows = _rows(tmp_path, [("Starfall Rally Turbo", "steam", None)],
                 library=(("steam", "Starfall Rally"),))
    assert rows[0]["state"] == "uncertain"
    assert rows[0]["near_match"]["owned_title"] == "Starfall Rally"
    assert 0.8 <= rows[0]["near_match"]["score"] < 0.92


def test_an_unredeemed_row_has_no_near_match(tmp_path):
    rows = _rows(tmp_path, [("Cinder Vale", "steam", None)])
    assert rows[0]["near_match"] is None


def test_an_expired_unmatched_key_is_still_listed(tmp_path):
    # Dropping it would hide that a key was lost, which is worth knowing
    # once even though nothing can be done about it.
    rows = _rows(tmp_path, [("Glass Meridian", "steam",
                             {"redemptionExpiryDate": "2026-07-01T00:00:00"})])
    assert [r["product"] for r in rows] == ["Glass Meridian"]
    assert rows[0]["expired"] is True
    assert rows[0]["days_left"] is None


def test_a_live_expiry_reports_the_days_left(tmp_path):
    rows = _rows(tmp_path, [("Amber Hollow", "steam",
                             {"redemptionExpiryDate": "2026-08-11T00:00:00"})])
    assert rows[0]["expired"] is False
    assert rows[0]["days_left"] == 12


def test_rows_sort_live_expiry_then_undated_then_expired(tmp_path):
    # Plain ascending would put the dead rows on top. Three groups, so the
    # rows that can still be lost come first -- what the backlog asked for.
    rows = _rows(tmp_path, [
        ("Glass Meridian", "steam", {"redemptionExpiryDate": "2026-07-01T00:00:00"}),
        ("Cinder Vale", "steam", None),
        ("Amber Hollow", "steam", {"redemptionExpiryDate": "2026-08-11T00:00:00"}),
    ])
    assert [r["product"] for r in rows] == [
        "Amber Hollow", "Cinder Vale", "Glass Meridian"]


def test_the_soonest_live_expiry_comes_first(tmp_path):
    rows = _rows(tmp_path, [
        ("Cinder Vale", "steam", {"redemptionExpiryDate": "2026-09-01T00:00:00"}),
        ("Amber Hollow", "steam", {"redemptionExpiryDate": "2026-08-11T00:00:00"}),
    ])
    assert [r["product"] for r in rows] == ["Amber Hollow", "Cinder Vale"]


def test_the_most_recently_expired_comes_first(tmp_path):
    rows = _rows(tmp_path, [
        ("Cinder Vale", "steam", {"redemptionExpiryDate": "2025-01-01T00:00:00"}),
        ("Glass Meridian", "steam", {"redemptionExpiryDate": "2026-07-01T00:00:00"}),
    ])
    assert [r["product"] for r in rows] == ["Glass Meridian", "Cinder Vale"]


def test_undated_rows_tie_break_deterministically(tmp_path):
    # A pure function of the data, never of the query plan -- the guarantee
    # the harvest worklist order design established.
    rows = _rows(tmp_path, [("Verdant Reach", "uplay", None),
                            ("Cinder Vale", "steam", None)])
    assert [r["product"] for r in rows] == ["Cinder Vale", "Verdant Reach"]


def test_expiring_counts_only_rows_that_can_still_be_lost(tmp_path):
    conn = _conn(tmp_path, [
        ("Amber Hollow", "steam", {"redemptionExpiryDate": "2026-08-11T00:00:00"}),
        ("Glass Meridian", "steam", {"redemptionExpiryDate": "2026-07-01T00:00:00"}),
        ("Cinder Vale", "steam", None)])
    try:
        assert keys.report(conn, now=NOW)["expiring"] == 1
    finally:
        conn.close()


def _text(tmp_path, rows, show_all=False, hidden=False, marked=(), **kw):
    """format_report's output for a catalog built from `rows`.

    **kw goes to _conn (library, imported). `marked` names the products
    the owner has hidden, and is kept separate from format_report's own
    `hidden` flag, which selects the hidden listing rather than the
    report -- one call cannot pass the same keyword to both.
    """
    conn = _conn(tmp_path, rows, hidden=marked, **kw)
    try:
        report = keys.report(conn, now=NOW)
    finally:
        conn.close()
    return keys.format_report(report, show_all=show_all, hidden=hidden)


def test_the_summary_line_accounts_for_every_key(tmp_path):
    text = _text(tmp_path, [("Widget Quest", "steam", None),
                            ("Cinder Vale", "steam", None),
                            ("Verdant Reach", "uplay", None)])
    assert "3 keys - 1 in a library, 1 not, 1 uncheckable" in text


def test_the_default_prints_only_the_rows_that_can_still_be_lost(tmp_path):
    text = _text(tmp_path, [
        ("Amber Hollow", "steam", {"redemptionExpiryDate": "2026-08-11T00:00:00"}),
        ("Cinder Vale", "steam", None)])
    assert "Amber Hollow" in text
    assert "in 12 days" in text
    assert "Cinder Vale" not in text
    assert "keys --all" in text


def test_all_prints_the_undated_and_expired_rows_too(tmp_path):
    text = _text(tmp_path, [
        ("Amber Hollow", "steam", {"redemptionExpiryDate": "2026-08-11T00:00:00"}),
        ("Cinder Vale", "steam", None),
        ("Glass Meridian", "steam", {"redemptionExpiryDate": "2026-07-01T00:00:00"})],
        show_all=True)
    for name in ("Amber Hollow", "Cinder Vale", "Glass Meridian"):
        assert name in text
    assert "keys --all" not in text     # nothing left to point at


def test_an_uncertain_row_prints_what_it_nearly_matched(tmp_path):
    text = _text(tmp_path, [("Starfall Rally Turbo", "steam", None)],
                 show_all=True, library=(("steam", "Starfall Rally"),))
    assert "Starfall Rally Turbo" in text
    assert "~ Starfall Rally" in text


def test_the_report_says_which_stores_it_could_not_check(tmp_path):
    # Without this the reader cannot tell "checked and absent" from
    # "unfalsifiable", which is the difference the third state exists for.
    text = _text(tmp_path, [("Verdant Reach", "uplay", None)], show_all=True)
    assert "no importer" in text
    assert "Verdant Reach" in text


def test_the_report_dates_the_libraries_it_matched_against(tmp_path):
    # An approximate answer from a stale library is the one worth
    # distrusting most, so the answer carries its age.
    text = _text(tmp_path, [("Cinder Vale", "steam", None)])
    assert "Libraries: steam" in text


def test_an_empty_catalog_prints_a_well_formed_report(tmp_path):
    text = _text(tmp_path, [], library=(), imported=())
    assert "0 keys" in text


def test_format_report_degrades_for_a_console_that_cannot_encode(tmp_path):
    # Product names are arbitrary data. cp437 is the Windows console
    # default and cannot encode most of Latin-1, let alone anything above.
    conn = _conn(tmp_path, [("Cafe\u0301 of Broken Clocks", "steam", None)])
    try:
        report = keys.report(conn, now=NOW)
    finally:
        conn.close()
    text = keys.format_report(report, encoding="cp437", show_all=True)
    text.encode("cp437")     # must not raise


def test_a_key_expiring_today_says_today(tmp_path):
    # "in 0 days" is what the arithmetic produces and not what anyone
    # says. Found by running the command, not by a test -- and keys.js
    # renders the same word, so one key cannot read two ways.
    text = _text(tmp_path, [("Amber Hollow", "steam",
                             {"redemptionExpiryDate": "2026-07-30T18:00:00"})])
    assert "today" in text
    assert "in 0 days" not in text


def test_one_long_name_does_not_widen_every_other_row(tmp_path):
    # A 92-character key name was padding all 63 default rows out past an
    # 80-column console. Past MAX_NAME a name overflows its own row only,
    # so how far past makes no difference to anyone else's line.
    expiry = {"redemptionExpiryDate": "2026-08-11T00:00:00"}
    lines = []
    for n, length in enumerate((keys.MAX_NAME + 1, keys.MAX_NAME + 60)):
        room = tmp_path / str(n)
        room.mkdir()
        text = _text(room, [("Long" + "g" * length, "steam", expiry),
                            ("Amber Hollow", "steam", expiry)])
        lines.append(next(ln for ln in text.splitlines()
                          if "Amber Hollow" in ln))
    assert lines[0] == lines[1]
    # and the column it pads to is MAX_NAME, not either long name
    assert "Amber Hollow".ljust(keys.MAX_NAME) in lines[0]


def test_a_hidden_row_is_annotated_not_removed(tmp_path):
    # report() annotates and never filters: the CLI and the viewer then
    # filter the same field, so they cannot disagree about what is hidden.
    conn = _conn(tmp_path, [("Cinder Vale", "steam", None)],
                 hidden=["Cinder Vale"])
    try:
        rows = keys.report(conn, now=NOW)["rows"]
        assert len(rows) == 1
        assert rows[0]["hidden_at"] == "2026-07-31T00:00:00+00:00"
    finally:
        conn.close()


def test_an_unhidden_row_has_no_hidden_at(tmp_path):
    conn = _conn(tmp_path, [("Cinder Vale", "steam", None)])
    try:
        assert keys.report(conn, now=NOW)["rows"][0]["hidden_at"] is None
    finally:
        conn.close()


def test_hiding_does_not_change_the_state_counts(tmp_path):
    # Hidden is an annotation on the server, not a fourth state: `counts`
    # must keep partitioning every key. The viewer's fourth chip is a
    # display choice that does not travel back across the route.
    (tmp_path / "a").mkdir()
    (tmp_path / "b").mkdir()
    plain = _states(tmp_path / "a", [("Cinder Vale", "steam", None)])
    hid = _states(tmp_path / "b", [("Cinder Vale", "steam", None)],
                  hidden=["Cinder Vale"])
    assert plain == hid
    assert hid["unredeemed"] == 1


def test_expiring_ignores_a_hidden_row(tmp_path):
    # The sibling of the tab badge. A hide that silences the row but
    # leaves the badge lit has not stopped the row reappearing.
    rows = [("Amber Hollow", "steam", {"redemptionExpiryDate": "2026-08-11T00:00:00"})]
    conn = _conn(tmp_path, rows, hidden=["Amber Hollow"])
    try:
        assert keys.report(conn, now=NOW)["expiring"] == 0
    finally:
        conn.close()


def test_stale_hides_counts_a_hide_whose_key_is_gone(tmp_path):
    conn = _conn(tmp_path, [("Cinder Vale", "steam", None)],
                 hidden=["Cinder Vale"])
    try:
        assert keys.report(conn, now=NOW)["stale_hides"] == 0
        conn.execute("DELETE FROM external_keys")
        conn.commit()
        assert keys.report(conn, now=NOW)["stale_hides"] == 1
    finally:
        conn.close()


def test_a_hide_on_a_matched_key_is_not_stale(tmp_path):
    # The reason stale_hides is its own query rather than "hides minus
    # hidden rows shown": a matched key is not in `rows` either, so the
    # cheap derivation would call this stale and be wrong.
    conn = _conn(tmp_path, [("Widget Quest", "steam", None)],
                 hidden=["Widget Quest"])
    try:
        built = keys.report(conn, now=NOW)
        assert built["counts"]["matched"] == 1
        assert built["rows"] == []
        assert built["stale_hides"] == 0
    finally:
        conn.close()


def test_the_default_report_omits_hidden_rows_and_says_how_many(tmp_path):
    rows = [("Amber Hollow", "steam", {"redemptionExpiryDate": "2026-08-11T00:00:00"}),
            ("Cinder Vale", "steam", {"redemptionExpiryDate": "2026-08-12T00:00:00"})]
    text = _text(tmp_path, rows, marked=["Cinder Vale"])
    assert "Amber Hollow" in text
    assert "Cinder Vale" not in text
    assert "1 hidden" in text


def test_hidden_lists_the_hidden_rows_with_their_date(tmp_path):
    rows = [("Amber Hollow", "steam", {"redemptionExpiryDate": "2026-08-11T00:00:00"}),
            ("Cinder Vale", "steam", None)]
    text = _text(tmp_path, rows, marked=["Cinder Vale"], hidden=True)
    assert "Cinder Vale" in text
    assert "2026-07-31" in text
    assert "Amber Hollow" not in text


def test_hidden_says_so_when_nothing_is_hidden(tmp_path):
    text = _text(tmp_path, [("Cinder Vale", "steam", None)], hidden=True)
    assert "No keys are hidden." in text


def test_hidden_reports_the_hides_whose_key_is_gone(tmp_path):
    conn = _conn(tmp_path, [("Cinder Vale", "steam", None)],
                 hidden=["Cinder Vale"])
    try:
        conn.execute("DELETE FROM external_keys")
        conn.commit()
        text = keys.format_report(keys.report(conn, now=NOW), hidden=True)
        assert "1 hide" in text
        assert "reparse" in text
    finally:
        conn.close()


def test_a_single_uncheckable_key_reads_as_one_key(tmp_path):
    # "1 keys are" -- the same slip as the bundle preview's "1 items",
    # which no test caught and a browser did. Caught here by reading the
    # real output while building the hidden listing.
    text = _text(tmp_path, [("Verdant Reach", "uplay", None)])
    assert "1 key is for stores with no importer" in text
    assert "1 keys are" not in text


def test_the_expiry_falls_back_to_unavailable_after(tmp_path):
    rows = _rows(tmp_path, [("Cinder Vale", "steam",
                             {"unavailableAfter": "2026-08-11T00:00:00"})])
    assert rows[0]["days_left"] == 12


def test_the_label_is_the_key_type(tmp_path):
    rows = _rows(tmp_path, [("Verdant Reach", "uplay", None)])
    assert rows[0]["key_type_label"] == "uplay"


def test_report_rows_carry_no_order_or_bundle_link(tmp_path):
    conn = _conn(tmp_path, [("Cinder Vale", "steam", None)])
    try:
        built = keys.report(conn, now=NOW)
    finally:
        conn.close()
    assert not {"gamekey", "bundle_url"} & set(built["rows"][0])
    assert "missing_keys" not in built


def _legacy(tmp_path):
    """A migrated catalog that has not harvested the library yet."""
    conn = db.connect(_old_catalog(tmp_path / "catalog.db"))
    conn.execute("UPDATE external_keys_legacy SET raw=?", (json.dumps({
        "machine_name": "widgetquest_steam", "expiry_date": "2026-08-11T00:00:00",
        "redeemed_key_val": "EXMPL-KEY00-TEXT0",
        "key_type_human_name": "Steam"}),))
    conn.execute("DELETE FROM hidden_keys")
    conn.commit()
    return conn


def test_report_reads_legacy_keys_until_the_first_harvest(tmp_path):
    conn = _legacy(tmp_path)
    try:
        row, = keys.report(conn, now=NOW)["rows"]
    finally:
        conn.close()
    assert (row["product"], row["bundle"], row["key_type_label"]) == (
        "Widget Quest", GAMES, "Steam")
    assert row["key_id"] == "legacy:key789:widgetquest_steam"
    assert row["days_left"] == 12 and row["revealed"] is True


def test_hide_and_unhide_by_key_id_before_the_first_harvest(tmp_path):
    conn = _legacy(tmp_path)
    try:
        key_id = "legacy:key789:widgetquest_steam"
        assert keys.hide(conn, key_id, "2026-07-31T00:00:00+00:00") is True
        assert keys.report(conn, now=NOW)["rows"][0]["hidden_at"] == \
            "2026-07-31T00:00:00+00:00"
        keys.unhide(conn, key_id)
        assert keys.report(conn, now=NOW)["rows"][0]["hidden_at"] is None
        assert keys.hide(conn, "legacy:key789:nosuchgame", "now") is False
        assert keys.hide(conn, "ent-widgetquest", "now") is False
    finally:
        conn.close()


def test_hide_and_unhide_by_key_id_after_it(tmp_path):
    conn = _conn(tmp_path, [("Cinder Vale", "steam", None)])
    try:
        assert keys.hide(conn, "ent-cindervale", "2026-07-31T00:00:00+00:00") is True
        assert keys.hide(conn, "ent-cindervale", "later") is True
        assert keys.report(conn, now=NOW)["rows"][0]["hidden_at"] == \
            "2026-07-31T00:00:00+00:00"
        keys.unhide(conn, "ent-cindervale")
        assert keys.report(conn, now=NOW)["rows"][0]["hidden_at"] is None
        assert keys.hide(conn, "ent-nosuchkey", "now") is False
        assert keys.hide(conn, "legacy:kv789:cindervale_ex", "now") is False
    finally:
        conn.close()


def test_unhide_removes_a_hide_whose_key_is_gone(tmp_path):
    conn = _conn(tmp_path, [("Cinder Vale", "steam", None)], hidden=["Cinder Vale"])
    try:
        conn.execute("DELETE FROM external_keys")
        conn.commit()
        keys.unhide(conn, "ent-cindervale")
        assert keys.report(conn, now=NOW)["stale_hides"] == 0
    finally:
        conn.close()


def test_unmapped_hides_count_as_stale(tmp_path):
    conn = db.connect(_old_catalog(tmp_path / "catalog.db"))
    try:
        entries = [{"id": f"ent-{n}", "contentId": "widgetquest_steam",
                    "title": "Widget Quest", "subTitle": sub, "type": "steam",
                    "entitlements": {"keys": [{"id": f"key-{n}", "type": "steam",
                                               "title": "Widget Quest"}]}}
                   for n, sub in enumerate((GAMES, "Bundle One"))]
        result = store.store_library(conn, library.parse_library(entries, frozenset()),
                                     entries, "2026-11-22T00:00:00")
        assert result.unmapped_hides == 1
        assert keys.report(conn, now=NOW)["stale_hides"] == 1
    finally:
        conn.close()


def test_a_key_carries_its_bundles_purchase_date(tmp_path):
    conn = _conn(tmp_path, [("Neon Drifter", "steam", None)])
    conn.execute("INSERT INTO purchase_dates VALUES "
                 "('o1', 'humble game bundle key vault', '2023-05-06')")
    row, = keys.report(conn, now=NOW)["rows"]
    assert row["purchased_at"] == "2023-05-06"
    conn.close()


def test_a_key_bought_alone_is_dated_by_its_own_name(tmp_path):
    conn = _conn(tmp_path, [("Neon Drifter", "steam", None),
                            ("Starfall Rally", "steam", None)])
    conn.execute("UPDATE external_keys SET bundle_name = NULL")
    conn.execute("INSERT INTO purchase_dates VALUES "
                 "('o1', 'neon drifter', '2023-05-06')")
    rows = keys.report(conn, now=NOW)["rows"]
    assert {r["product"]: r["purchased_at"] for r in rows} == {
        "Neon Drifter": "2023-05-06", "Starfall Rally": None}
    conn.close()
