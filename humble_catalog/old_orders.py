"""What the retired order API's cache still knows (raw_orders).

Humble's library lists a download by name alone, and stops listing some
things the owner bought. The orders cached before the 2026-11 redesign
say which platforms and formats each product came in, who published it,
and which products and keys there were at all -- so they classify what
the library cannot, and keep what it no longer lists. Nothing new is ever
written there; this reads it the way the retired order parser did.
"""
import json
from dataclasses import dataclass, field

from humble_catalog.classify import classify
from humble_catalog.library import ITEM_PLATFORMS, LibraryItem, LibraryKey
from humble_catalog.shapes import as_list, as_mapping, as_text


@dataclass(frozen=True)
class OldOrders:
    items: dict = field(default_factory=dict)   # machine_name -> details
    files: dict = field(default_factory=dict)   # machine_name -> (platforms,
                                                # formats), games included
    keys: tuple = ()                            # LibraryKey, one per old key


def _files(sub):
    platforms, formats = set(), set()
    for download in as_list(sub.get("downloads")):
        download = as_mapping(download)
        platforms.add(as_text(download.get("platform")) or "")
        for struct in as_list(download.get("download_struct")):
            name = as_text(as_mapping(struct).get("name"))
            if name:
                formats.add(name.lower())
    return platforms, formats


def _key(gamekey, bundle, tpk):
    """An old key in the library's shape, without its text, or None.

    None for one given away. The stored blob is built field by field, so
    the key text (`redeemed_key_val`) can never come along.
    """
    tpk = as_mapping(tpk)
    machine_name = as_text(tpk.get("machine_name"))
    if machine_name is None or tpk.get("is_gift") is True:
        return None
    title, key_type = as_text(tpk.get("human_name")), as_text(tpk.get("key_type"))
    return LibraryKey(
        entitlement_id=f"order:{gamekey}:{machine_name}",
        machine_name=machine_name, human_name=title, key_type=key_type or "",
        bundle_name=bundle or None, game_key=gamekey,
        raw=json.dumps({
            "title": title, "type": key_type, "delisted": True,
            "redemptionExpiryDate": as_text(tpk.get("expiry_date")),
            "revealed": bool(tpk.get("redeemed_key_val"))}, sort_keys=True))


def read(conn):
    items, files, keys = {}, {}, []
    for gamekey, raw in conn.execute(
            "SELECT gamekey, json FROM raw_orders ORDER BY gamekey"):
        try:
            order = as_mapping(json.loads(raw))
        except ValueError:
            continue
        bundle = as_text(as_mapping(order.get("product")).get("human_name")) or ""
        for sub in as_list(order.get("subproducts")):
            sub = as_mapping(sub)
            name = as_text(sub.get("machine_name"))
            if not name:
                continue
            platforms, formats = _files(sub)
            known = files.setdefault(name, (set(), set()))
            known[0].update(platforms)
            known[1].update(formats)
            if not platforms & ITEM_PLATFORMS:
                continue
            title = as_text(sub.get("human_name")) or name
            kind = classify(bundle, platforms, formats, title)
            entry = items.setdefault(name, {
                "title": title, "type": kind, "bundles": set(), "formats": set(),
                "publisher": as_text(as_mapping(sub.get("payee")).get("human_name")),
                "cover_url": as_text(sub.get("icon"))})
            # Each order on its own, as the old harvest judged them:
            # "ebook" is the no-evidence default and never demotes a comic.
            if not (entry["type"] == "comic" and kind == "ebook"):
                entry["type"] = kind
            entry["formats"] |= formats
            if bundle:
                entry["bundles"].add(bundle)
        for tpk in as_list(as_mapping(order.get("tpkd_dict")).get("all_tpks")):
            key = _key(gamekey, bundle, tpk)
            if key is not None:
                keys.append(key)
    for entry in items.values():
        entry["formats"] = ",".join(sorted(entry["formats"]))
    return OldOrders(items=items, files=files, keys=tuple(keys))


def _fold(title):
    return " ".join((title or "").lower().split())


def delisted(old, entitlements, parsed):
    """(items, keys) of the old orders that the library does not list.

    An item the library lists in ANY state is skipped, so one given away
    since does not come back. A key is also skipped when the library has
    one of the same title: Humble has renamed some keys' machine names.
    """
    listed = {as_text(as_mapping(e).get("contentId")) for e in entitlements}
    items = tuple(
        LibraryItem(machine_name=name, name=entry["title"], type=entry["type"],
                    bundles=tuple(sorted(entry["bundles"])), formats=entry["formats"])
        for name, entry in sorted(old.items.items()) if name not in listed)
    titles = {_fold(as_text(as_mapping(k).get("title")))
              for e in entitlements
              for k in as_list(as_mapping(as_mapping(e).get("entitlements")).get("keys"))}
    keys = tuple(k for k in old.keys if k.machine_name not in listed
                 and _fold(k.human_name) not in titles)
    return items, keys
