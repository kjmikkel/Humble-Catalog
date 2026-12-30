"""Purchase dates from order names: the pure rules and their table."""
import pytest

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
