"""Turn Humble's library entitlements into what the catalog stores.

Pure: no database, no network. The entitlements are what the Library
page's Server Action returns (see humble_api.fetch_library), with their
RSC references already resolved. Each one is a thing the owner is
entitled to -- a DRM-free download, a store key -- tagged with the
`contentId` the old order API called `machine_name` and the bundle name
in `subTitle`. Nothing links one to an order, so nothing here carries a
purchase date or an order link.

Third-party content, read through `shapes`. A required field that is
missing stops the harvest with a message naming its POSITION and field,
never its value: a key entitlement's value can be the key itself.
"""
import copy
import json
from collections import Counter
from dataclasses import dataclass

from humble_catalog import shapes
from humble_catalog.classify import _COMIC_BUNDLE_HINTS, classify

DOWNLOAD = "download_drm_free"
NO_TYPE = "(no type)"          # how an entry without a type is counted
GIFTED = "gifted"              # how a download given away is counted
GIFTED_KEY = "gifted key"      # how a key given away is counted
PLACEHOLDER = "placeholder"    # how Humble's empty filler entry is counted
# Humble lists a DRM-free download with this title, and nothing in it, in
# many bundles. It is filler, not a product: stored, it became one ebook
# linked to all of them (found 2026-12-30). Matched as the whole title.
_PLACEHOLDER_TITLE = "no content"
UNIDENTIFIED = "unidentified download"   # neither its files nor its names tell
# The file platforms that make a download an item, as the order API had it.
ITEM_PLATFORMS = frozenset({"ebook", "audio", "android"})
# Kept only when its bundle or title says "book" (owner's decision,
# 2026-12-31): a course sold with books, not a game's making-of episodes.
VIDEO = frozenset({"video"})
# Humble files some book bundles' EPUBs under the platform "other"
# (measured 2026-12-31), so for those the format decides.
_VAGUE_PLATFORMS = frozenset({"other", ""})
_BOOK_FORMATS = frozenset({"epub", "pdf", "mobi", "azw3", "prc", "cbz", "cbr"})
_AUDIO_FORMATS = frozenset({"mp3", "flac", "m4a", "m4b", "ogg", "wav", "aac", "alac"})
# Words in a bundle name or title that say "this download is reading or
# listening matter". The library's own list does not tell a book from a
# game, so these are the fallback for a download whose files are unknown
# or say nothing. "book bundle" covers "Humble Book Bundle: ..."; the
# rest are the hints classify() already trusts.
_BOOK_HINTS = ("audiobook", "book bundle") + _COMIC_BUNDLE_HINTS


class MalformedLibrary(ValueError):
    """The library data is not the shape the harvest reads."""


@dataclass(frozen=True)
class LibraryItem:
    machine_name: str          # contentId
    name: str                  # title
    type: str                  # classify(...) -- used only for NEW items
    bundles: tuple             # distinct subTitle values, sorted
    formats: str = ""          # comma-joined, when its files are known
    from_files: bool = False   # True when `type` came from those files


@dataclass(frozen=True)
class LibraryKey:
    entitlement_id: str        # the key entitlement's id
    machine_name: str          # the owning entitlement's contentId
    human_name: object         # key entitlement title, or None
    key_type: str              # key entitlement type, e.g. "steam"
    bundle_name: object        # owning entitlement's subTitle, or None
    game_key: object           # key entitlement gameKey, or None
    raw: str                   # JSON of strip_key_text(key entitlement)


@dataclass(frozen=True)
class Library:
    items: tuple
    keys: tuple
    left_out: dict             # entitlement type, or GIFTED / GIFTED_KEY /
                               # PLACEHOLDER / UNIDENTIFIED, -> count left out


def _required(mapping, field, where):
    value = shapes.as_text(mapping.get(field))
    if value is None:
        raise MalformedLibrary(f"{where}: '{field}' is missing or not text")
    return value


def _drop_key_text(value):
    """Remove every `keyFormatted` field under `value`, in place."""
    stack = [value]
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            node.pop("keyFormatted", None)
            stack.extend(node.values())
        elif isinstance(node, list):
            stack.extend(node)


def strip_key_text(key):
    """A copy of a key entitlement without its key, plus `revealed`.

    The key text is read here only to decide `revealed` and is then
    dropped -- from `redemptionData`, where Humble puts it, and from
    anywhere else a later shape might, so a moved field cannot carry it
    into the catalog unnoticed.
    """
    stripped = copy.deepcopy(shapes.as_mapping(key))
    redemption = shapes.as_mapping(stripped.get("redemptionData"))
    # An already-stripped key (reparse reads the cache) has no key text
    # left; its recorded `revealed` is then the only evidence.
    revealed = bool(shapes.as_text(redemption.get("keyFormatted"))
                    or shapes.as_text(stripped.get("redeemedAt"))
                    or stripped.get("revealed") is True)
    _drop_key_text(stripped)
    stripped["revealed"] = revealed
    return stripped


def strip_entitlement(entitlement):
    """A copy of a library entitlement safe to cache: every key stripped.

    Each of its keys goes through strip_key_text, which also records
    `revealed`; then any `keyFormatted` left anywhere else is dropped too.
    """
    stripped = copy.deepcopy(shapes.as_mapping(entitlement))
    holder = shapes.as_mapping(stripped.get("entitlements"))
    if isinstance(holder.get("keys"), list):
        holder["keys"] = [strip_key_text(key) for key in holder["keys"]]
    _drop_key_text(stripped)
    return stripped


def check_complete(entitlements, total_docs):
    """Refuse a set smaller (or larger) than the total Humble reported.

    Counted on distinct ids, so a page fetched twice cannot make up for
    one never fetched.
    """
    if not isinstance(total_docs, int) or isinstance(total_docs, bool):
        raise MalformedLibrary(
            "Humble reported no usable library total; Humble may have "
            "changed the page")
    arrived = len({shapes.as_text(shapes.as_mapping(e).get("id"))
                   for e in shapes.as_list(entitlements)} - {None})
    if arrived != total_docs:
        raise MalformedLibrary(
            f"Humble reported {total_docs} library entries but {arrived} arrived")


def _given_away(child):
    """True when Humble says this key or download was given to someone.

    `giftStatus` sits on each key and download inside an entry, never on
    the entry itself, and reads "unassigned" when it was not given away
    (measured 2026-12-30). Only the one value known to mean a gift counts:
    a value never seen before must not drop a book the owner still has.
    """
    return shapes.as_text(shapes.as_mapping(child).get("giftStatus")) == "gifted"


def _hinted(group):
    """True when a bundle name or title in the group says "book"."""
    return any(hint in f"{entry['subTitle'] or ''} {entry['title']}".lower()
               for entry in group for hint in _BOOK_HINTS)


def item_platforms(files):
    """What a download's files make it, as platforms classify() reads.

    Empty for a download that is not an item (a game, a video), and None
    when its files are unknown or settle nothing.
    """
    platforms, formats = files or ((), ())
    if ITEM_PLATFORMS & set(platforms):
        return frozenset(platforms)
    named = set(platforms) - _VAGUE_PLATFORMS
    if named:
        return VIDEO if named == VIDEO else frozenset()
    if _BOOK_FORMATS & set(formats):
        return frozenset({"ebook"})
    if _AUDIO_FORMATS & set(formats):
        return frozenset({"audio"})
    return None


def is_product(entitlement):
    """True for a download that could be a book: no key, no filler."""
    entitlement = shapes.as_mapping(entitlement)
    title = shapes.as_text(entitlement.get("title")) or ""
    return (entitlement.get("type") == DOWNLOAD
            and title.strip().lower() != _PLACEHOLDER_TITLE)


def download_ids(entitlement):
    """The ids of an entitlement's downloads, which its files go by."""
    holder = shapes.as_mapping(shapes.as_mapping(entitlement).get("entitlements"))
    ids = (shapes.as_text(shapes.as_mapping(d).get("id"))
           for d in shapes.as_list(holder.get("downloads")))
    return [i for i in ids if i]


def _file_type(group, platforms, formats):
    """classify() over every bundle; "ebook" never demotes a comic."""
    kinds = [classify(e["subTitle"] or "", platforms, formats, e["title"])
             for e in group]
    return "comic" if "comic" in kinds else kinds[0]


def _new_type(sub_title, title):
    words = f"{sub_title or ''} {title}".lower()
    platforms = {"audio"} if "audiobook" in words else {"ebook"}
    return classify(sub_title or "", platforms, set(), title)


def parse_library(entitlements, known, files=None):
    """The items, keys and left-out counts in a list of entitlements.

    `known` is every machine_name the catalog already accounts for
    (items and merges): the old order data classified those, which is
    the first and strongest evidence a download is a book. `files` is
    {contentId: (platforms, formats)} for the downloads whose files are
    known, which is the next strongest; names come last.
    """
    downloads = {}            # contentId -> [entry, ...], in input order
    keys = []
    left_out = Counter()
    for index, raw in enumerate(shapes.as_list(entitlements)):
        raw = shapes.as_mapping(raw)
        where = f"library entry {index}"
        entry = {field: _required(raw, field, where) for field in ("id", "title")}
        # Not required everywhere (measured 2026-11-24): an empty
        # "entitlement-group" entry has no type, and a "widget" entry holds
        # a key but no contentId. A download needs its contentId, which
        # becomes the item's machine_name, so it is checked there.
        entry["type"] = shapes.as_text(raw.get("type"))
        entry["contentId"] = shapes.as_text(raw.get("contentId"))
        entry["subTitle"] = shapes.as_text(raw.get("subTitle"))
        entry["raw"] = raw
        holder = shapes.as_mapping(raw.get("entitlements"))
        key_list = shapes.as_list(holder.get("keys"))
        for k, key in enumerate(key_list):
            key = shapes.as_mapping(key)
            key_where = f"{where}, key {k}"
            key_id = _required(key, "id", key_where)
            if _given_away(key):
                left_out[GIFTED_KEY] += 1
                continue
            keys.append(LibraryKey(
                entitlement_id=key_id,
                machine_name=entry["contentId"] or key_id,
                human_name=shapes.as_text(key.get("title")),
                # The widget entry's key has no type either; the entry's
                # own type still says where the key is redeemed.
                key_type=(shapes.as_text(key.get("type")) or entry["type"]
                          or NO_TYPE),
                bundle_name=entry["subTitle"],
                game_key=shapes.as_text(key.get("gameKey")),
                raw=json.dumps(strip_key_text(key), sort_keys=True)))
        if entry["type"] == DOWNLOAD:
            _required(raw, "contentId", where)
            if entry["title"].strip().lower() == _PLACEHOLDER_TITLE:
                left_out[PLACEHOLDER] += 1
                continue
            held = shapes.as_list(holder.get("downloads"))
            if held and all(_given_away(d) for d in held):
                left_out[GIFTED] += 1
                continue
            downloads.setdefault(entry["contentId"], []).append(entry)
        elif not key_list:
            left_out[entry["type"] or NO_TYPE] += 1
    items = []
    for content_id, group in downloads.items():
        found = (files or {}).get(content_id)
        platforms = item_platforms(found)
        if content_id not in known:
            if platforms is None and not _hinted(group):
                unknown = files is not None and found is None
                left_out[UNIDENTIFIED if unknown else DOWNLOAD] += len(group)
                continue
            if platforms is not None and (
                    not platforms or platforms == VIDEO and not _hinted(group)):
                left_out[DOWNLOAD] += len(group)
                continue
        first = group[0]
        formats = frozenset(found[1]) if found and platforms else frozenset()
        items.append(LibraryItem(
            machine_name=content_id,
            name=first["title"],
            type=(_file_type(group, platforms, formats) if platforms
                  else _new_type(first["subTitle"], first["title"])),
            bundles=tuple(sorted({e["subTitle"] for e in group} - {None})),
            formats=",".join(sorted(formats)), from_files=bool(platforms)))
    return Library(items=tuple(items), keys=tuple(keys),
                   left_out=dict(left_out))
