"""Purchase dates from order names: the pure rules and their table."""
import json

import pytest

from humble_catalog import db, purchases
from humble_catalog.purchases import (MalformedOrders, PurchaseDates,
                                      PurchaseLine, name_key, parse_orders)

BOOKS = "Humble Book Bundle: The World of Examplia"


def _order(id="o1", state="Complete", names=(BOOKS,), legacy=None,
           completed="2026-12-02T10:00:00.000Z",
           created="2026-12-01T10:00:00.000Z"):
    """One order in the shape measured 2026-12-30, invented contents."""
    fields = {"cartType": "example"}
    if legacy:
        fields["legacyCreatedAt"] = legacy
    return {"id": id, "orderState": state, "createdAt": created,
            "completedAt": completed, "custom": {"fields": fields},
            "customerEmail": "secret",
            "lineItems": [{"name": {"en": name}} for name in names]}


def test_name_key_folds_case_punctuation_and_ampersands():
    assert name_key("Salt & Sextant:  A Novel!") == "salt and sextant a novel"


def test_name_key_keeps_letters_outside_ascii():
    assert name_key("Ærø_Tales") == "ærø tales"


def test_every_line_of_an_order_gets_its_date():
    assert parse_orders([_order(names=(BOOKS, "Salt and Sextant"))]) == [
        PurchaseLine("o1", name_key(BOOKS), "2026-12-02"),
        PurchaseLine("o1", "salt and sextant", "2026-12-02")]


def test_the_date_is_legacy_then_completed_then_created():
    def day(**kw):
        return parse_orders([_order(**kw)])[0].purchased_at
    assert day(legacy="2019-03-02T01:00:00.000Z") == "2019-03-02"
    assert day() == "2026-12-02"
    assert day(completed=None) == "2026-12-01"


def test_an_unfinished_order_gives_no_date():
    assert parse_orders([_order(state="Cancelled")]) == []


def test_a_name_may_be_plain_text_or_in_another_language():
    order = _order(names=("x", "x"))
    order["lineItems"][0]["name"] = "Salt and Sextant"
    order["lineItems"][1]["name"] = {"de": "The Quiet Harbor"}
    assert [line.name_key for line in parse_orders([order])] == [
        "salt and sextant", "the quiet harbor"]


@pytest.mark.parametrize("breakage, field", [
    (lambda o: o.pop("orderState"), "orderState"),
    (lambda o: o.pop("id"), "id"),
    (lambda o: o["lineItems"][0].update(name=["secret"]), "name"),
    (lambda o: o["lineItems"][0].update(name={"en": "!!!"}), "name"),
    (lambda o: o.update(completedAt="secret", createdAt=None), "date")])
def test_a_changed_shape_raises_naming_the_field_not_the_value(breakage, field):
    order = _order()
    breakage(order)
    with pytest.raises(MalformedOrders) as err:
        parse_orders([order])
    assert field in str(err.value) and "order 0" in str(err.value)
    assert "secret" not in str(err.value) and "Examplia" not in str(err.value)


def test_the_earliest_bundle_date_wins():
    dates = PurchaseDates({"bundle one": "2020-05-01", "bundle two": "2019-03-02"})
    assert dates.first(["Bundle One", "Bundle Two"], "Salt and Sextant") == "2019-03-02"


def test_a_title_is_used_only_when_no_bundle_is_dated():
    dates = PurchaseDates({"bundle one": "2020-05-01",
                           "salt and sextant": "2018-01-01"})
    assert dates.first(["Bundle One"], "Salt and Sextant") == "2020-05-01"
    assert dates.first(["Bundle Two"], "Salt and Sextant") == "2018-01-01"
    assert dates.first([], "The Quiet Harbor") is None
    assert dates.first([None], None) is None


def _schema_14(path, orders):
    """A catalog from just before purchase_dates, holding `orders`."""
    conn = db.connect(path)
    conn.execute("DROP TABLE IF EXISTS purchase_dates")
    conn.executemany("INSERT INTO raw_orders VALUES (?, '2026-01-01', ?)",
                     [(key, raw if isinstance(raw, str) else json.dumps(raw))
                      for key, raw in orders.items()])
    conn.execute("PRAGMA user_version = 14")
    conn.commit()
    conn.close()
    return path


def _rows(conn):
    return conn.execute("SELECT COUNT(*) FROM purchase_dates").fetchone()[0]


def test_schema_15_dates_bundles_from_the_old_orders(tmp_path):
    path = _schema_14(tmp_path / "t.db", {
        "k1": {"created": "2020-05-01T18:00:00.123456",
               "product": {"human_name": "Bundle One"}},
        "k2": {"created": "2019-03-02T18:00:00.123456",
               "product": {"human_name": "Bundle One"}},
        "k3": "not json", "k4": {"product": {"human_name": "Bundle Two"}},
        "k5": {"created": "2020-01-01T00:00:00"}, "k6": "[]"})
    conn = db.connect(path)
    assert conn.execute("PRAGMA user_version").fetchone()[0] == 15
    assert purchases.load(conn).first(["Bundle One"], None) == "2019-03-02"
    assert _rows(conn) == 2
    assert purchases.known_orders(conn) == frozenset()
    conn.close()
    conn = db.connect(path)
    assert _rows(conn) == 2
    conn.close()


def test_store_lines_counts_new_orders_once(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    lines = parse_orders([_order(names=(BOOKS, "Salt and Sextant"))])
    assert purchases.store_lines(conn, lines) == 1
    assert purchases.store_lines(conn, lines) == 0
    assert _rows(conn) == 2
    assert purchases.known_orders(conn) == frozenset({"o1"})
    assert purchases.load(conn).first([BOOKS], None) == "2026-12-02"
    conn.close()


def test_items_carry_the_day_they_were_first_bought(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    conn.execute("INSERT INTO bundles VALUES ('Bundle One')")
    for n, name in enumerate(("Salt and Sextant", "The Quiet Harbor",
                              "The Copper Almanac"), 1):
        conn.execute("INSERT INTO items (id, machine_name, name) VALUES (?,?,?)",
                     (n, f"m{n}", name))
        conn.execute("INSERT INTO enrichment (item_id) VALUES (?)", (n,))
    conn.execute("INSERT INTO item_bundles VALUES (1, 'Bundle One')")
    purchases.store_lines(conn, [PurchaseLine("o1", "bundle one", "2020-05-01"),
                                 PurchaseLine("o2", "the quiet harbor", "2021-06-02")])
    assert {i["name"]: i["first_purchased"] for i in db.fetch_items(conn)} == {
        "Salt and Sextant": "2020-05-01", "The Quiet Harbor": "2021-06-02",
        "The Copper Almanac": None}
    conn.close()
