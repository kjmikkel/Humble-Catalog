"""When things were bought, by name.

Nothing on Humble's redesigned site links a library item to its order by
id, but an order line names what it sold: a bundle, which the library
calls an item's `subTitle`, or a single item's title. Names are compared
exactly once folded; nothing is ever matched by likeness, because a wrong
date looks exactly like a right one.

An order also carries an address, an email, an IP and payment details.
Only the folded name, the day and the order's id leave parse_orders, and
its errors name a position and a field, never a value.
"""
import json
import re
from dataclasses import dataclass, field
from datetime import date

from humble_catalog.shapes import as_list, as_mapping, as_text, first_text

# Everything that is not a letter or digit in any script; \W keeps "_".
_NOT_WORD = re.compile(r"[\W_]+")


# Prefixes the gamekey of an order copied from the old order cache.
LEGACY = "legacy:"


class MalformedOrders(ValueError):
    """The order history is not the shape this module reads."""


@dataclass(frozen=True)
class PurchaseLine:
    order_id: str
    name_key: str
    purchased_at: str          # YYYY-MM-DD


@dataclass(frozen=True)
class PurchaseDates:
    """The first day each folded name was bought."""
    by_name: dict = field(default_factory=dict)

    def first(self, bundles, title):
        """The day something was first bought, or None when unknown.

        The earliest among its bundles; its own title only when no bundle
        is dated, since a title alone can name a different product -- a
        game and a book that share one.
        """
        found = [day for day in map(self._day, bundles) if day]
        return min(found) if found else self._day(title)

    def _day(self, name):
        return self.by_name.get(name_key(name)) if name else None


def name_key(name):
    """A name folded for comparison: case, punctuation, spacing, "&"."""
    return _NOT_WORD.sub(" ", name.lower().replace("&", " and ")).strip()


def _day(value):
    """The YYYY-MM-DD a timestamp starts with, or None."""
    text = (as_text(value) or "")[:10]
    try:
        return date.fromisoformat(text).isoformat()
    except ValueError:
        return None


def _line_name(line):
    """A line's name: text, or one text per language with English first."""
    name = as_mapping(line).get("name")
    if isinstance(name, dict):
        name = as_text(name.get("en")) or first_text(list(name.values()))
    return as_text(name)


def parse_orders(orders):
    """A PurchaseLine for every line of every completed order.

    An order moved over from the old site was "created" the day it was
    moved; legacyCreatedAt is the day it was placed (measured 2026-12-30).
    A missing field raises rather than being skipped: this shape has
    already changed twice, and skipping would read as "nothing new".
    """
    lines = []
    for index, order in enumerate(orders):
        where = f"order {index}"
        order = as_mapping(order)
        state = as_text(order.get("orderState"))
        if state is None:
            raise MalformedOrders(f"{where}: 'orderState' is missing or not text")
        if state != "Complete":
            continue
        order_id = as_text(order.get("id"))
        if order_id is None:
            raise MalformedOrders(f"{where}: 'id' is missing or not text")
        custom = as_mapping(as_mapping(order.get("custom")).get("fields"))
        day = (_day(custom.get("legacyCreatedAt")) or _day(order.get("completedAt"))
               or _day(order.get("createdAt")))
        if day is None:
            raise MalformedOrders(f"{where}: no readable date")
        for n, line in enumerate(as_list(order.get("lineItems"))):
            key = name_key(_line_name(line) or "")
            if not key:
                raise MalformedOrders(f"{where}, line {n}: 'name' is missing or not text")
            lines.append(PurchaseLine(order_id, key, day))
    return lines


def copy_old_orders(conn):
    """Date every bundle the old order cache names. Does not commit."""
    lines = []
    for gamekey, raw in conn.execute("SELECT gamekey, json FROM raw_orders"):
        try:
            order = as_mapping(json.loads(raw))
        except ValueError:
            continue
        name = as_text(as_mapping(order.get("product")).get("human_name"))
        key, day = name_key(name or ""), _day(order.get("created"))
        if key and day:
            lines.append(PurchaseLine(LEGACY + gamekey, key, day))
    store_lines(conn, lines)


def store_lines(conn, lines):
    """Add lines; returns how many orders were new. Does not commit."""
    lines = list(lines)
    before = {r[0] for r in conn.execute("SELECT order_id FROM purchase_dates")}
    conn.executemany("INSERT OR IGNORE INTO purchase_dates VALUES (?,?,?)",
                     [(l.order_id, l.name_key, l.purchased_at) for l in lines])
    return len({l.order_id for l in lines} - before)


def known_orders(conn):
    """Ids of the orders already read from Humble's order history."""
    return frozenset(r[0] for r in conn.execute(
        "SELECT DISTINCT order_id FROM purchase_dates")
        if not r[0].startswith(LEGACY))


def load(conn):
    """The first purchase day of every name, ready to ask."""
    return PurchaseDates({r[0]: r[1] for r in conn.execute(
        "SELECT name_key, MIN(purchased_at) FROM purchase_dates GROUP BY name_key")})
