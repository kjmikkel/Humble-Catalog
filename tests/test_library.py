import json

import pytest

from humble_catalog import library
from humble_catalog.library import MalformedLibrary

KEY_TEXT = "EXMPL-KEY00-TEXT0"
BOOKS = "Humble Book Bundle: The World of Examplia"
COMICS = "Humble Comics Bundle: Shadow Hound"
AUDIO = "Humble Audiobook Bundle: Epic Tales 2020 by Example Audio"
GAMES = "Humble Game Bundle: Key Vault"


def _download(content_id, title, sub_title=BOOKS, **extra):
    entry = {"id": f"ent-{content_id}-{sub_title}", "contentId": content_id,
             "title": title, "subTitle": sub_title,
             "type": "download_drm_free", "itemType": "product",
             "entitlements": {"keys": [], "downloads": []}}
    entry.update(extra)
    return entry


def _key(key_id="key-1", title="Widget Quest", key_type="steam",
         revealed=False, redeemed_at=None, game_key="gk-1"):
    redemption = {"externalOrderStatus": None}
    if revealed:
        redemption["keyFormatted"] = KEY_TEXT
    return {"id": key_id, "title": title, "type": key_type,
            "gameKey": game_key, "redeemedAt": redeemed_at,
            "redemptionData": redemption,
            "redemptionExpiryDate": "2027-01-01T00:00:00.000Z"}


def _keyed(content_id="widgetquest", sub_title=GAMES, keys=None):
    return {"id": f"ent-{content_id}", "contentId": content_id,
            "title": "Widget Quest", "subTitle": sub_title, "type": "steam",
            "entitlements": {"keys": keys if keys is not None else [_key()],
                             "downloads": []}}


def _parse(entries, known=()):
    return library.parse_library(entries, frozenset(known))


def test_a_known_download_becomes_an_item():
    parsed = _parse([_download("plainbook_examplepress", "A Plain Title",
                               sub_title="Bundle One")],
                    known={"plainbook_examplepress"})
    assert [i.machine_name for i in parsed.items] == ["plainbook_examplepress"]
    assert parsed.items[0].name == "A Plain Title"


def test_an_unknown_download_in_a_book_bundle_becomes_an_item():
    parsed = _parse([_download("quietharbor_examplepress",
                               "The Quiet Harbor: A Novel")])
    item, = parsed.items
    assert (item.machine_name, item.type, item.bundles) == (
        "quietharbor_examplepress", "ebook", (BOOKS,))
    assert parsed.left_out == {}


def test_an_unknown_download_with_no_book_evidence_is_left_out_and_counted():
    parsed = _parse([_download("hollowcrypt_examplegames", "The Hollow Crypt",
                               sub_title="Humble Game Bundle: Samples")])
    assert parsed.items == ()
    assert parsed.left_out == {"download_drm_free": 1}


def test_a_comic_bundle_classifies_new_items_as_comics():
    parsed = _parse([_download("shadowhound_omnibus_examplecomics",
                               "Shadow Hound Vol. 1-6", sub_title=COMICS)])
    assert parsed.items[0].type == "comic"


def test_an_audiobook_bundle_classifies_new_items_as_audiobooks():
    parsed = _parse([_download("starlesswar_exampleaudio", "The Starless War",
                               sub_title=AUDIO)])
    assert parsed.items[0].type == "audiobook"


def test_the_same_book_in_two_bundles_is_one_item_with_both_bundles():
    parsed = _parse([
        _download("quietharbor_examplepress", "The Quiet Harbor: A Novel"),
        _download("quietharbor_examplepress", "The Quiet Harbor: A Novel",
                  sub_title="Bundle One")])
    item, = parsed.items
    assert item.bundles == ("Bundle One", BOOKS)


@pytest.mark.parametrize("sub_title", [None, "", "   "])
def test_a_missing_subtitle_means_no_bundle(sub_title):
    parsed = _parse([_download("plainbook_examplepress", "A Plain Title",
                               sub_title=sub_title)],
                    known={"plainbook_examplepress"})
    assert parsed.items[0].bundles == ()


def test_a_steam_key_becomes_a_key_with_its_owning_bundle():
    parsed = _parse([_keyed()])
    key, = parsed.keys
    assert (key.entitlement_id, key.machine_name, key.human_name,
            key.key_type, key.bundle_name, key.game_key) == (
        "key-1", "widgetquest", "Widget Quest", "steam", GAMES, "gk-1")
    assert parsed.items == ()
    assert parsed.left_out == {}


def test_a_non_download_entitlement_without_keys_is_left_out_and_counted():
    parsed = _parse([_keyed(keys=[])])
    assert parsed.left_out == {"steam": 1}


def test_key_text_is_stripped_and_revealed_recorded():
    parsed = _parse([_keyed(keys=[_key(revealed=True)])])
    raw = parsed.keys[0].raw
    assert KEY_TEXT not in raw
    assert json.loads(raw)["revealed"] is True


def test_a_redeemed_key_counts_as_revealed_without_its_text():
    parsed = _parse([_keyed(keys=[_key(redeemed_at="2026-01-02T00:00:00Z")])])
    assert json.loads(parsed.keys[0].raw)["revealed"] is True


def test_an_unrevealed_key_records_revealed_false():
    parsed = _parse([_keyed()])
    assert json.loads(parsed.keys[0].raw)["revealed"] is False


def test_strip_key_text_leaves_the_input_untouched():
    key = _key(revealed=True)
    library.strip_key_text(key)
    assert key["redemptionData"]["keyFormatted"] == KEY_TEXT


def test_a_missing_required_field_names_the_position_not_the_value():
    entry = _keyed(keys=[_key(revealed=True)])
    del entry["id"]
    with pytest.raises(MalformedLibrary,
                       match="library entry 0: 'id'") as exc:
        _parse([entry])
    assert KEY_TEXT not in str(exc.value)
    assert "Widget Quest" not in str(exc.value)


def test_a_key_missing_its_id_names_the_position_not_the_value():
    key = _key(revealed=True)
    del key["id"]
    with pytest.raises(MalformedLibrary, match="library entry 0, key 0: 'id'") as exc:
        _parse([_keyed(keys=[key])])
    assert KEY_TEXT not in str(exc.value)


def test_check_complete_accepts_a_full_set():
    library.check_complete([{"id": "a"}, {"id": "b"}], 2)


def test_check_complete_names_both_counts():
    with pytest.raises(MalformedLibrary, match="reported 3 library entries but 2 arrived"):
        library.check_complete([{"id": "a"}, {"id": "b"}, {"id": "b"}], 3)


@pytest.mark.parametrize("total", [None, "2", 2.0, True])
def test_check_complete_refuses_a_non_integer_total(total):
    with pytest.raises(MalformedLibrary):
        library.check_complete([{"id": "a"}, {"id": "b"}], total)


def test_strip_entitlement_strips_every_key_and_keeps_the_rest():
    entry = _keyed(keys=[_key(revealed=True), _key(key_id="key-2")])
    stripped = library.strip_entitlement(entry)
    assert KEY_TEXT not in json.dumps(stripped)
    assert [k["revealed"] for k in stripped["entitlements"]["keys"]] == [True, False]
    assert stripped["contentId"] == "widgetquest"
    assert entry["entitlements"]["keys"][0]["redemptionData"]["keyFormatted"] == KEY_TEXT


def test_strip_entitlement_drops_key_text_wherever_it_moved():
    entry = _keyed(keys=[])
    entry["somewhereElse"] = {"keyFormatted": KEY_TEXT}
    assert KEY_TEXT not in json.dumps(library.strip_entitlement(entry))


def test_stripping_a_stripped_key_keeps_revealed():
    # reparse feeds the cached, already-stripped keys back through the
    # parser; their key text is gone, so `revealed` has to survive itself.
    once = library.strip_key_text(_key(revealed=True))
    assert library.strip_key_text(once)["revealed"] is True
    assert library.strip_key_text(library.strip_key_text(_key()))["revealed"] is False


def test_an_entry_with_no_type_is_left_out_and_counted():
    # Measured 2026-11-24: the real library holds an "entitlement-group"
    # entry with an empty type, no contentId and nothing in it.
    group = {"id": "ent-group", "title": "Bundle One", "itemType": "entitlement-group",
             "type": "", "entitlements": {"keys": [], "downloads": []}}
    parsed = _parse([group, _keyed()])
    assert parsed.left_out == {"(no type)": 1}
    assert len(parsed.keys) == 1


def test_a_key_whose_entry_has_no_content_id_is_named_by_its_own_id():
    # Measured 2026-11-24: a "widget" entry carries a key but no contentId.
    entry = _keyed(keys=[_key(key_id="key-widget")])
    entry["type"] = "widget"
    entry["contentId"] = None
    del entry["entitlements"]["keys"][0]["type"]       # measured: absent too
    key, = _parse([entry]).keys
    assert (key.entitlement_id, key.machine_name, key.key_type) == (
        "key-widget", "key-widget", "widget")


def test_a_download_with_no_content_id_still_stops_the_parse():
    entry = _download("plainbook_examplepress", "A Plain Title")
    entry["contentId"] = None
    with pytest.raises(MalformedLibrary, match="library entry 0: 'contentId'"):
        _parse([entry])


def _given(*statuses):
    """The `entitlements` of a download whose files have these gift states.

    Measured 2026-12-30: giftStatus sits on each download and key inside an
    entry, never on the entry itself.
    """
    return {"keys": [], "downloads": [{"id": f"dl-{n}", "giftStatus": status}
                                      for n, status in enumerate(statuses)]}


def test_a_download_given_away_is_left_out_and_counted():
    parsed = _parse([_download("quietharbor_examplepress",
                               "The Quiet Harbor: A Novel",
                               entitlements=_given("gifted"))],
                    known={"quietharbor_examplepress"})
    assert parsed.items == ()
    assert parsed.left_out == {"gifted": 1}


def test_a_copy_given_away_leaves_the_other_copy():
    parsed = _parse([
        _download("quietharbor_examplepress", "The Quiet Harbor: A Novel",
                  entitlements=_given("gifted")),
        _download("quietharbor_examplepress", "The Quiet Harbor: A Novel",
                  sub_title="Humble Book Bundle: Second Helping",
                  entitlements=_given("unassigned"))])
    item, = parsed.items
    assert item.bundles == ("Humble Book Bundle: Second Helping",)
    assert parsed.left_out == {"gifted": 1}


@pytest.mark.parametrize("statuses", [
    (), ("unassigned",), (None,), ("",), (["gifted"],), ("gifted", "unassigned")])
def test_anything_short_of_wholly_given_away_keeps_the_item(statuses):
    # Only the one value known to mean "given away" may drop a book.
    parsed = _parse([_download("quietharbor_examplepress",
                               "The Quiet Harbor: A Novel",
                               entitlements=_given(*statuses))])
    assert len(parsed.items) == 1
    assert parsed.left_out == {}


def test_a_key_given_away_is_left_out_beside_one_that_was_kept():
    parsed = _parse([_keyed(keys=[
        {**_key(key_id="key-1"), "giftStatus": "gifted"},
        {**_key(key_id="key-2"), "giftStatus": "unassigned"}])])
    assert [k.entitlement_id for k in parsed.keys] == ["key-2"]
    assert parsed.left_out == {"gifted key": 1}


@pytest.mark.parametrize("title", ["No Content", " no content "])
def test_humbles_empty_placeholder_never_becomes_an_item(title):
    # Known or not: a catalog that once stored it must not keep it alive.
    parsed = _parse([_download("placeholder_example", title),
                     _download("placeholder_example", title, sub_title=COMICS)],
                    known={"placeholder_example"})
    assert parsed.items == ()
    assert parsed.left_out == {"placeholder": 2}


def test_a_title_that_only_contains_the_placeholders_words_is_kept():
    parsed = _parse([_download("quietharbor_examplepress",
                               "No Content Left Behind")])
    assert len(parsed.items) == 1


def test_a_key_with_the_placeholders_title_is_kept():
    parsed = _parse([{**_keyed(), "title": "No Content"}])
    assert len(parsed.keys) == 1


def _files(platforms, formats=()):
    return {"plain_examplepress": (frozenset(platforms), frozenset(formats))}


def _one(files, sub_title="Bundle One", known=()):
    return library.parse_library(
        [_download("plain_examplepress", "A Plain Title", sub_title=sub_title)],
        frozenset(known), files=files)


@pytest.mark.parametrize("platforms, formats, kind", [
    ({"ebook"}, {"pdf"}, "ebook"),
    # Measured 2026-12-31: two whole book bundles list their EPUBs under
    # the platform "other".
    ({"other"}, {"epub"}, "ebook"),
    ({"ebook"}, {"cbz", "pdf"}, "comic"),
    ({"audio"}, {"mp3"}, "music"),
    ({"other"}, {"mp3"}, "music"),
    ({"android", "windows"}, {"apk"}, "android")])
def test_a_downloads_files_say_what_it_is_when_its_names_do_not(platforms, formats, kind):
    item, = _one(_files(platforms, formats)).items
    assert (item.type, item.formats) == (kind, ",".join(sorted(formats)))


def test_a_download_whose_files_are_a_games_is_left_out_despite_its_bundle():
    parsed = _one(_files({"windows", "mac"}, {"zip"}), sub_title=BOOKS)
    assert parsed.items == ()
    assert parsed.left_out == {"download_drm_free": 1}


def test_files_that_settle_nothing_leave_the_names_to_decide():
    assert _one(_files({"other"}, {"zip"}), sub_title=BOOKS).items
    assert _one(_files({"other"}, {"zip"})).left_out == {"download_drm_free": 1}


def test_a_download_nobody_could_identify_is_counted_apart():
    assert _one({}).left_out == {"unidentified download": 1}


def test_a_video_is_kept_only_when_it_came_with_books():
    # Owner's decision, 2026-12-31: a course sold in a book bundle stays, a
    # game's making-of episodes do not.
    item, = _one(_files({"video"}, {"download"}), sub_title=BOOKS).items
    assert item.type == "video"
    assert _one(_files({"video"}, {"download"})).left_out == {"download_drm_free": 1}


def test_a_game_that_ships_a_video_is_still_a_game():
    assert _one(_files({"windows", "video"}), sub_title=BOOKS).items == ()


def test_a_book_that_ships_a_video_is_still_a_book():
    item, = _one(_files({"ebook", "video"}, {"pdf"})).items
    assert item.type == "ebook"
