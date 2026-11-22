# Humble Library Harvest Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** `extract`, `update`, `login` and the viewer's Fetch task work against Humble's redesigned site, harvesting the library through the page's own Server Action.

**Architecture:** A Playwright step (`humble_api.fetch_library`) lets Humble's library page make its own Server Action call, replays it page by page and returns the raw entitlements. A pure parser (`library.parse_library`) turns them into items, bundle names and keys. `store.store_library` writes them under the existing owner-data rules. A one-time, backed-up schema migration moves bundles to name identity, keys to entitlement ids, and removes purchase dates and order links.

**Tech Stack:** Python 3.12, sqlite3, Playwright (sync API, persistent profile), Flask viewer, plain JS front end, pytest.

**Spec:** `docs/superpowers/specs/2026-11-22-humble-library-harvest-design.md`

## Global Constraints

- Privacy (CLAUDE.md): invented titles and bundle names only, from `docs/TEST-DATA.md`; run `.venv/Scripts/python scripts/leak_check.py` after any task that adds tests, fixtures or docs; reword any phrase it flags, never allowlist a phrase.
- `redemptionData.keyFormatted` never reaches `catalog.db`, a cache, a log, progress output or an exception message.
- Probing the live site returns key names, value shapes and hash prefixes only; never titles.
- Nothing hard-codes the Server Action id, the bound argument `0` or the `next-router-state-tree` header.
- Run tests with `.venv/Scripts/python -m pytest`; Playwright with `.venv/Scripts/python -m playwright` (the PATH one is another version); pip only as `python -m pip`.
- Work on branch `feat/humble-library-harvest`. Commit messages end with `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`.
- Never run the migration against the owner's real `catalog.db` without the owner's go-ahead in chat (Task 9).

## Review Focus

1. **The session expires mid-harvest** (a later page redirects to `auth.humblebundle.com` or returns non-200): the run raises `NotLoggedIn` and writes nothing, so the catalog is never half-updated. Pinned in Task 8.
2. **A malformed entitlement whose `repr` would contain a key**: every `MalformedLibrary` message names a position and a field, never a value. Pinned in Task 2.
3. **The migration is interrupted, or runs twice**: the old shape survives a failure (one transaction), a second run is a no-op, and the backup exists before any change. Pinned in Task 3.
4. **The same game keyed in two bundles, with one key hidden**: hide mapping is one-to-one via `gameKey`, and an ambiguous hide is reported, not dropped or doubled. Pinned in Task 4.
5. **Humble returns fewer results than `totalDocs`** (a short page, a deploy mid-run): the harvest stops before writing, naming both numbers. Pinned in Task 2 and Task 8.

---

### Task 1: Shared RSC flight parser

Moves the flight parser out of `bundle_preview.py` into its own module, adds an entry point for raw Server Action payloads, and replaces the `:bundlePage:`-only references with generic RSC references.

**Files:**
- Create: `humble_catalog/rsc.py`
- Modify: `humble_catalog/bundle_preview.py` (delete `_PUSH`, `_ROW`, `_HEX`, `_flight`, `_rows`, `_dicts`, `_deref`; call `rsc`)
- Create: `tests/test_rsc.py` (the `_rows` tests move here)
- Modify: `tests/test_bundle_preview.py` (the page builder's data row becomes `_row("e", [tree])` so `$e:0:props:…` resolves generically)

**Interfaces:**
- Produces:
  - `rsc.push_payload(page: str) -> str`: the joined `self.__next_f.push([1, "…"])` chunks (was `_flight`).
  - `rsc.rows(payload: str) -> Iterator[tuple[str, object]]`: `(row_id, value)` for every JSON row; `T` rows yield `(row_id, text)`. The byte-length, plain-hex and `RecursionError` rules from `_rows` are unchanged.
  - `rsc.table(payload: str) -> dict[str, object]`: `{row_id: value}`.
  - `rsc.resolve(value, table: dict[str, object]) -> object`: deep copy with references replaced. `"$<hex>"` → that row; `"$<hex>:a:b"` → walk the path (list + digits → index; a React element `["$", type, key, props]` + `"props"` → `props`; dict + key → value); `"$undefined"` → `None`; `"$$x"` → `"$x"`; an unresolvable reference → `None`; any other `$`-string is left as is. Cycles and depth over 64 → `None`.
  - `rsc.dicts(values: Iterable[object]) -> Iterator[dict]`: every dict under the values, outermost first, iterative.

- [ ] **Step 1: Move the existing `_rows` tests to `tests/test_rsc.py` against `rsc.rows`, and add:**

```python
def test_rows_yield_their_ids():
    assert list(rsc.rows('0:{"a":1}\n1a:[2]\n')) == [("0", {"a": 1}), ("1a", [2])]

def test_a_row_reference_resolves():
    t = rsc.table('1:{"x":"$2"}\n2:{"y":3}\n')
    assert rsc.resolve(t["1"], t) == {"x": {"y": 3}}

def test_a_path_reference_walks_lists_elements_and_dicts():
    t = rsc.table('e:[["$","main",null,{"children":{"tiers":[{"k":"v"}]}}]]\n'
                  '1:"$e:0:props:children:tiers:0"\n')
    assert rsc.resolve(t["1"], t) == {"k": "v"}

def test_undefined_escape_and_unresolvable():
    t = rsc.table('1:["$undefined","$$cash","$9","$9:a","$L1"]\n')
    assert rsc.resolve(t["1"], t) == [None, "$cash", None, None, "$L1"]

def test_a_reference_cycle_resolves_to_none_instead_of_recursing():
    t = rsc.table('1:{"a":"$2"}\n2:{"b":"$1"}\n')
    assert rsc.resolve(t["1"], t) == {"a": {"b": None}}
```

- [ ] **Step 2: Run** `.venv/Scripts/python -m pytest tests/test_rsc.py -q`. Expected: FAIL, `No module named 'humble_catalog.rsc'`.
- [ ] **Step 3: Implement `humble_catalog/rsc.py`** with the interfaces above; move the docstrings and comments from `bundle_preview.py` with the code. `resolve` tracks the reference chain it is inside to detect cycles.
- [ ] **Step 4: Point `bundle_preview.fetch_bundle` and `live_bundles` at `rsc`** (`t = rsc.table(rsc.push_payload(page))`, walk `rsc.dicts(rsc.resolve(v, t) for v in t.values())`), and change `_as_bundle_data` to read already-resolved items. Update the test page builder as listed under Files.
- [ ] **Step 5: Run** `.venv/Scripts/python -m pytest tests/test_rsc.py tests/test_bundle_preview.py -q`. Expected: all pass, the same count of bundle tests as before plus the new rsc tests.
- [ ] **Step 6: Commit** `Move the flight parser to rsc.py and resolve references generically`.

---

### Task 2: Parse library entitlements

A pure function from the Server Action's entitlements to what the catalog stores. No database, no network.

**Files:**
- Create: `humble_catalog/library.py`
- Create: `tests/test_library.py`

**Interfaces:**
- Consumes: `classify.classify(bundle_name, platforms, formats, item_name)`, `classify._COMIC_BUNDLE_HINTS`, `shapes` helpers.
- Produces:

```python
class MalformedLibrary(ValueError): ...

@dataclass(frozen=True)
class LibraryItem:
    machine_name: str          # contentId
    name: str                  # title
    type: str                  # classify(...) — used only for NEW items
    bundles: tuple[str, ...]   # distinct subTitle values, sorted

@dataclass(frozen=True)
class LibraryKey:
    entitlement_id: str        # the key entitlement's id
    machine_name: str          # the owning entitlement's contentId
    human_name: str | None     # key entitlement title
    key_type: str              # key entitlement type, e.g. "steam"
    bundle_name: str | None    # owning entitlement's subTitle
    game_key: str | None       # key entitlement gameKey
    raw: str                   # JSON of strip_key_text(key entitlement)

@dataclass(frozen=True)
class Library:
    items: tuple[LibraryItem, ...]
    keys: tuple[LibraryKey, ...]
    left_out: dict[str, int]   # entitlement type -> count left out

def strip_key_text(key: dict) -> dict
def check_complete(entitlements: list, total_docs: object) -> None
def parse_library(entitlements: list, known: frozenset[str]) -> Library
```

Rules the tests pin (from the spec):
- Required fields `id`, `contentId`, `title`, `type`; a missing one raises `MalformedLibrary(f"library entry {index}: '{field}' is missing or not text")`. The message never contains a value.
- `type == "download_drm_free"` → an item only if (1) `contentId in known`, (2) `_kind_from_fields(entitlement)` returns a kind, or (3) `subTitle` or `title`, lowercased, contains `"audiobook"`, `"book bundle"`, or a `_COMIC_BUNDLE_HINTS` entry. Otherwise `left_out["download_drm_free"] += 1`.
- `_kind_from_fields(entitlement) -> str | None` returns `None` until Task 7's probe finds a field (Task 7 fills it in).
- New items' `type`: `classify(subTitle or "", {"audio"} if "audiobook" in (subTitle + title).lower() else {"ebook"}, set(), title)`.
- Every other `type` (`steam`, `generic`, `blizzard_keyless`, …) is not an item, and is counted in `left_out` unless it carries keys.
- Each entry of `entitlements.keys` → a `LibraryKey`. `strip_key_text` returns a deep copy with `redemptionData.keyFormatted` removed and a top-level `"revealed": bool(keyFormatted or redeemedAt)`.
- `subTitle` absent, empty or `None` (after `rsc.resolve`) → no bundle; not an error.
- Entitlements with the same `contentId` → one `LibraryItem`; `bundles` is the union.
- `check_complete` raises `MalformedLibrary(f"Humble reported {total_docs} library entries but {n} arrived")` when the number of distinct `id`s differs from `total_docs`, or when `total_docs` is not an int.

- [ ] **Step 1: Write the failing tests** in `tests/test_library.py`. Use invented data from `docs/TEST-DATA.md` (e.g. bundle `"Humble Book Bundle: The World of Examplia"`, title `"The Quiet Harbor: A Novel"`, machine name `"quietharbor_examplepress"`) and the invented key string `"EXMPL-KEY00-TEXT0"`:
  - `test_a_known_download_becomes_an_item`
  - `test_an_unknown_download_in_a_book_bundle_becomes_an_item`
  - `test_an_unknown_download_with_no_book_evidence_is_left_out_and_counted` (asserts `left_out == {"download_drm_free": 1}`)
  - `test_a_comic_bundle_classifies_new_items_as_comics`
  - `test_an_audiobook_bundle_classifies_new_items_as_audiobooks`
  - `test_the_same_book_in_two_bundles_is_one_item_with_both_bundles`
  - `test_a_missing_subtitle_means_no_bundle`
  - `test_a_steam_key_becomes_a_key_with_its_owning_bundle`
  - `test_key_text_is_stripped_and_revealed_recorded`: `"EXMPL-KEY00-TEXT0" not in parsed.keys[0].raw` and `json.loads(raw)["revealed"] is True`
  - `test_an_unrevealed_key_records_revealed_false`
  - `test_a_missing_required_field_names_the_position_not_the_value`: an entry with `contentId` missing and a key carrying `"EXMPL-KEY00-TEXT0"`; `pytest.raises(MalformedLibrary, match="library entry 0: 'contentId'")`, and the key string is absent from `str(exc)`
  - `test_check_complete_accepts_a_full_set` / `test_check_complete_names_both_counts` / `test_check_complete_refuses_a_non_integer_total`
- [ ] **Step 2: Run** `.venv/Scripts/python -m pytest tests/test_library.py -q`. Expected: FAIL, module missing.
- [ ] **Step 3: Implement `humble_catalog/library.py`** to the interfaces and rules above, reading every field through `shapes`.
- [ ] **Step 4: Run** the same command. Expected: PASS.
- [ ] **Step 5: Run** `.venv/Scripts/python scripts/leak_check.py`. Expected: no hit in `tests/test_library.py`.
- [ ] **Step 6: Commit** `Parse Humble library entitlements into items, bundles and keys`.

---

### Task 3: Schema version 14 and the migration

**Files:**
- Modify: `humble_catalog/db.py` (`SCHEMA`, `_migrate`, new `_migrate_to_library_harvest`, `fetch_items`, `merge_items`)
- Modify: `humble_catalog/webapp/__init__.py:425-428` (edition-group bundle names)
- Modify: `humble_catalog/reset.py` (`DERIVED_TABLES`)
- Test: `tests/test_db.py`, `tests/test_reset.py`, `tests/test_migrate_library_harvest.py` (create)

**Interfaces:**
- Produces (new shape, created by `SCHEMA` for new databases):

```sql
CREATE TABLE IF NOT EXISTS bundles (name TEXT PRIMARY KEY);
CREATE TABLE IF NOT EXISTS item_bundles (
  item_id INTEGER NOT NULL REFERENCES items(id),
  bundle_name TEXT NOT NULL REFERENCES bundles(name),
  PRIMARY KEY (item_id, bundle_name));
CREATE TABLE IF NOT EXISTS external_keys (
  entitlement_id TEXT PRIMARY KEY, machine_name TEXT NOT NULL,
  bundle_name TEXT, human_name TEXT, key_type TEXT, game_key TEXT, raw TEXT);
CREATE TABLE IF NOT EXISTS raw_library (
  entitlement_id TEXT PRIMARY KEY, fetched_at TEXT NOT NULL, json TEXT NOT NULL);
```

  `hidden_keys` keeps its old shape until Task 4's first-harvest swap. `raw_orders` keeps its definition, so an old database's table stays inert.
- `LIBRARY_URL = "https://www.humblebundle.com/home/library"` in `db.py`: the one `downloads` URL of kind `humble`.
- `_migrate_to_library_harvest(conn, db_file: Path | None) -> None`: runs only when `bundles` still has a `gamekey` column. In order:
  1. `backup.run(db_path=db_file, dest=db_file.parent / "backups")`, skipped for an in-memory database; returns `None` → raise `RuntimeError("backup failed; catalog not migrated")`.
  2. Then, in one transaction:
     - rebuild `bundles` from the distinct names;
     - rebuild `item_bundles` on names;
     - rename `external_keys` to `external_keys_legacy`, adding `bundle_name` from its old bundle;
     - create the new `external_keys` and `raw_library`;
     - replace every `downloads` row of kind `humble` with one row per item: `url = LIBRARY_URL`, `formats` = the union of that item's old formats, comma-joined and sorted.
  3. Set `PRAGMA user_version = 14`.
- `fetch_items(conn)`: each item's `bundles` becomes `[{"name": …}]`, ordered by name; no `url`, no `purchased_at`.
- `reset.DERIVED_TABLES = ("item_bundles", "downloads", "external_keys", "enrichment", "merges", "dismissed_pairs", "run_status", "items", "bundles")`. Unchanged names; `raw_library` is NOT added (it is preserved, like `raw_orders`); `external_keys_legacy` is dropped by reset if present.

- [ ] **Step 1: Write the failing tests** in `tests/test_migrate_library_harvest.py`. Each one builds an old-shape database file in `tmp_path` with plain `sqlite3`, using the pre-change `SCHEMA` copied into the test module as `OLD_SCHEMA` and invented rows: two orders of the same bundle name, a merged item, an item with two orders' formats, a key, and a hide.
  - `test_the_migration_backs_up_first`: a file exists in `tmp_path/"backups"`, and it still has `bundles.gamekey`
  - `test_bundles_are_names_only`: `PRAGMA table_info(bundles)` names are `["name"]`; the two same-name orders are one row
  - `test_item_bundles_follow_the_names`
  - `test_owner_data_and_merges_survive`: `my_rating`, `user_tags`, `read_status` and `merges` are unchanged
  - `test_old_keys_move_to_the_legacy_table_with_their_bundle_name`
  - `test_hidden_keys_are_untouched`
  - `test_humble_downloads_become_one_library_link_keeping_formats`
  - `test_a_second_connect_is_a_no_op` (row counts and `user_version` unchanged, no second backup)
  - `test_a_failed_backup_changes_nothing` (monkeypatch `backup.run` to return `None`; `connect` raises; the file still has the old shape)
  - `test_a_failure_mid_migration_rolls_back` (monkeypatch the downloads step to raise; the old shape survives)
  - `test_a_new_database_needs_no_migration` (`db.connect(tmp_path/"new.db")` makes no backup)
- [ ] **Step 2: Run** `.venv/Scripts/python -m pytest tests/test_migrate_library_harvest.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement** the schema, the migration and the `fetch_items`/`merge_items`/edition-group changes. Get `db_file` from `PRAGMA database_list` (empty name means in-memory). Rebuild tables the way `_migrate_external_keys_to_machine_name` does.
- [ ] **Step 4: Update the existing tests that insert old-shape rows** (`tests/test_db.py`, `tests/test_reset.py`, `tests/test_webapp.py`, and any other `INTO bundles` / `item_bundles` inserts `grep -rn "INTO bundles\|item_bundles" tests` finds) to the new shape.
- [ ] **Step 5: Run** `.venv/Scripts/python -m pytest -q -x --ignore=tests/test_store.py --ignore=tests/test_parse_order.py --ignore=tests/test_extract.py --ignore=tests/test_keys.py --ignore=tests/test_export.py`. Expected: PASS; Tasks 4–8 own the ignored modules.
- [ ] **Step 6: Commit** `Migrate the catalog to name-keyed bundles and entitlement-keyed keys`.

---

### Task 4: Store a parsed library

**Files:**
- Modify: `humble_catalog/store.py` (replace `store_order` with `store_library`)
- Delete: `tests/test_store.py`; create `tests/test_store_library.py`

**Interfaces:**
- Consumes: `library.Library`, `LibraryItem`, `LibraryKey` (Task 2); the new schema (Task 3).
- Produces: `store.store_library(conn, library: Library, entitlements: list, fetched_at: str) -> StoreResult`, where `StoreResult` is a frozen dataclass `(new_items: int, keys: int, unmapped_hides: int)`. One transaction:
  1. `raw_library`: `INSERT OR REPLACE` each entitlement, keys stripped with `library.strip_key_text`.
  2. Items, under today's `store_order` rules except where noted:
     - a merged-away `machine_name` links its bundles to the kept item;
     - a new `machine_name` inserts the item, an `enrichment` row and one `downloads` row (`kind='humble'`, `url=db.LIBRARY_URL`, `formats=''`), and restores `user_item_data`;
     - **an existing item's `type` is not recomputed** (narrower than today: the new data carries no formats or platforms, so recomputing could only demote an audiobook or comic);
     - `name` and owner fields are never written for an existing item.
  3. Bundles: `INSERT OR IGNORE` names, then item links.
  4. Keys: replace `external_keys` wholesale with `library.keys`.
  5. If `external_keys_legacy` exists (the first harvest after migration), map each legacy hide `(gamekey, machine_name)`:
     - to the key with `game_key == gamekey and machine_name == machine_name`;
     - failing that, to the only key with that `machine_name`;
     - otherwise count it in `unmapped_hides` and keep it in a new table `hidden_keys_unmapped(gamekey, machine_name, hidden_at)`.
     Then rebuild `hidden_keys` as `(entitlement_id TEXT PRIMARY KEY, hidden_at TEXT NOT NULL)` and drop `external_keys_legacy`.

- [ ] **Step 1: Write the failing tests** in `tests/test_store_library.py`, built on a migrated database plus `library.parse_library` over invented entitlements:
  - `test_new_items_get_a_library_download_and_an_enrichment_row`
  - `test_an_existing_items_name_type_and_owner_fields_are_untouched`
  - `test_a_merged_away_item_links_its_bundle_to_the_survivor`
  - `test_user_item_data_is_restored_for_a_recreated_item`
  - `test_the_raw_cache_never_holds_key_text`: no table in the database contains `"EXMPL-KEY00-TEXT0"` (scan every text column of every table)
  - `test_keys_are_replaced_wholesale`
  - `test_first_harvest_maps_legacy_hides_by_game_key`
  - `test_a_game_keyed_in_two_bundles_maps_each_hide_to_its_own_key` (Review Focus 4)
  - `test_an_ambiguous_hide_is_kept_and_counted` (`unmapped_hides == 1`, row in `hidden_keys_unmapped`)
  - `test_the_legacy_table_is_gone_after_the_first_harvest`
  - `test_a_second_harvest_keeps_the_mapped_hides`
- [ ] **Step 2: Run** `.venv/Scripts/python -m pytest tests/test_store_library.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement `store_library`.** Delete `store_order`.
- [ ] **Step 4: Run** the same command. Expected: PASS.
- [ ] **Step 5: Commit** `Store a parsed library under the existing owner-data rules`.

---

### Task 5: Keys tab and keyed games on the new key identity

**Files:**
- Modify: `humble_catalog/keys.py` (`_key_rows`, `stale_hides`, `report`, delete `missing_keys` and its uses)
- Modify: `humble_catalog/game_match.py:150-175` (`keyed_games`)
- Modify: `humble_catalog/webapp/__init__.py:243-290` (hide and unhide routes)
- Modify: `humble_catalog/webapp/static/keys.js` (hide button data, Bundle cell, Purchased column)
- Test: `tests/test_keys.py`, `tests/test_webapp.py`, `tests/test_webapp_js.py`

**Interfaces:**
- Consumes: the schema from Tasks 3 and 4.
- Produces:
  - Each `report()` row carries `"key_id"`: the `entitlement_id`, or `f"legacy:{gamekey}:{machine_name}"` while `external_keys_legacy` exists. It drops `gamekey`, `bundle_url` and `purchased_at`, and keeps `"bundle"` (from `bundle_name`).
  - `keys.hide(conn, key_id: str, now: str) -> bool` and `keys.unhide(conn, key_id: str) -> None`, writing whichever `hidden_keys` shape is current. `hide` returns `False` for an unknown key.
  - The routes read `{"key_id": …}` instead of `{gamekey, machine_name}`, answering 400 `"key_id required"` and 404 for an unknown key.
- Rules:
  - `_key_rows` reads `external_keys` when `external_keys_legacy` does not exist, and the legacy table otherwise.
  - From new raw blobs: expiry is `redemptionExpiryDate`, else `unavailableAfter`; revealed is `raw["revealed"]`; the label is `key_type`.
  - From legacy blobs: today's fields (`expiry_date`, `redeemed_key_val`, `key_type_human_name`).
  - Ties break on the product name alone.
  - `stale_hides` also counts `hidden_keys_unmapped`.

- [ ] **Step 1: Write and update the failing tests:**
  - `test_keys.py`: `test_report_reads_new_keys_with_expiry_and_revealed`, `test_report_reads_legacy_keys_until_the_first_harvest`, `test_report_rows_carry_no_purchase_date_or_bundle_link`, `test_hide_and_unhide_by_key_id_in_both_phases`, `test_unmapped_hides_count_as_stale`.
  - `test_webapp.py`: the hide/unhide route tests use `key_id`.
  - `test_webapp_js.py`: the Keys table has no Purchased header, and the Bundle cell has no `<a`.
- [ ] **Step 2: Run** `.venv/Scripts/python -m pytest tests/test_keys.py tests/test_webapp.py tests/test_webapp_js.py -q`. Expected: the new tests fail.
- [ ] **Step 3: Implement** the changes listed under Files and Interfaces.
- [ ] **Step 4: Run** the same command. Expected: PASS.
- [ ] **Step 5: Commit** `Key the Keys tab on entitlements and drop its purchase dates and links`.

---

### Task 6: Remove purchase dates and order links from the Library and export

**Files:**
- Modify: `humble_catalog/export.py` (drop `first_purchased`, its date handling and its column formatting; keep `bundles`)
- Modify: `humble_catalog/webapp/static/catalog.js` (column list at `:441-457`; bundle tags at `:908` and `:1264-1282`)
- Modify: `scripts/demo_catalog.py` (writes the new shape)
- Test: `tests/test_export.py`, `tests/test_webapp_js.py`, `tests/test_webapp_js_cards.py`, `tests/test_demo_catalog.py`

**Interfaces:**
- Consumes: `fetch_items` bundles as `[{"name": …}]` (Task 3).
- Produces:
  - a Library bundle tag is `<button type="button" class="tag tag-link bundle-filter" data-bundle="…">`, which sets the Bundle filter to that name (builder's call in the spec, decided here: a filter link);
  - no "First purchased" column or column-picker entry; saved column choices naming `first_purchased` are ignored, not errors.

- [ ] **Step 1: Update the failing tests:**
  - export: `first_purchased` is not among the headers and `bundles` still joins names;
  - `test_cards_carry_the_title_series_and_download_link` and `test_the_title_is_the_button_and_holds_no_link` drop their `href` assertions on bundles and assert a `bundle-filter` button;
  - a new `test_a_bundle_tag_filters_the_library_by_that_bundle`;
  - a new `test_a_saved_first_purchased_column_is_ignored`;
  - demo catalog: builds and serves on the new shape.
- [ ] **Step 2: Run** `.venv/Scripts/python -m pytest tests/test_export.py tests/test_webapp_js.py tests/test_webapp_js_cards.py tests/test_demo_catalog.py -q`. Expected: the new assertions fail.
- [ ] **Step 3: Implement** the changes listed under Files and Interfaces.
- [ ] **Step 4: Run** the same command. Expected: PASS.
- [ ] **Step 5: Serve the demo** (`scripts/demo_catalog.py`, port 8099; never the real catalog). Use the built-in browser to confirm that a bundle tag filters the Library, and that no First purchased column exists. Screenshots are of the demo only.
- [ ] **Step 6: Commit** `Drop purchase dates and order links from the Library and export`.

---

### Task 7: Login and the browser-side library fetch

**Files:**
- Modify: `humble_catalog/humble_api.py` (`logged_in`, `manual_login`, new `fetch_library`; delete `list_order_keys`, `get_order`, `MalformedOrderList`)
- Modify: `humble_catalog/library.py` (`_kind_from_fields`, if the probe finds a field)
- Test: `tests/test_humble_api.py` (create or extend), `tests/test_library.py`

**Interfaces:**
- Produces:
  - `HumbleClient.logged_in() -> bool`: `GET /api/auth/session-status` → JSON with `status != "anonymous"`. A non-200 or non-JSON answer is `False`.
  - `manual_login(profile_dir)`: unchanged design; opens `f"{BASE}/home/library"`.
  - `LibraryFetch`, a frozen dataclass `(entitlements: list, total_docs: object)`.
  - `fetch_library(profile_dir=".playwright-profile", delay=4.0, page_size=100, _page=None) -> LibraryFetch`.
    - It opens a headless persistent context and goes to `/home/library`. A final URL on `auth.humblebundle.com` raises `NotLoggedIn`.
    - It captures the page's own `POST /home/library` request carrying a `next-action` header. None within 30 s raises `MalformedLibrary("the library page made no library request; Humble may have changed the page")`.
    - It replays the request in the page with `_1_limit=page_size` and `_1_page`/`_1_cursor` advanced, waiting `delay` seconds between pages. Each page is parsed with `rsc.table` + `rsc.resolve`, and the dict holding `results` is found with `rsc.dicts`. A non-200 page, or a redirect to the auth host, raises `NotLoggedIn`.
    - It stops on an empty page or at `pagination.totalPages`.
    - `_page` is the seam tests pass a fake page through.
- The in-page replay script lives in `humble_api.py` as a string constant `_REPLAY_JS`. It receives the captured headers and form entries plus `{page, limit}`, and returns the response status and text.

- [ ] **Step 1: Probe (manual, the owner's Chrome or the Playwright profile, shapes and counts only).** Record:
  - the signed-in `session-status` value;
  - whether `itemType`, `deliveryMethods` or a download entitlement's own fields separate books, comics and audio from game builds (distinct values and their counts per `type`);
  - how Playwright exposes the multipart body (`request.post_data_buffer`).

  Put the findings in a `trail note` (no titles). If a separating field exists, implement `_kind_from_fields` and add `test_kind_from_fields_*` tests to `tests/test_library.py`; if not, leave it returning `None` and say so in the note.
- [ ] **Step 2: Write the failing tests** with a fake page object (no Playwright) that records evaluate calls and returns invented flight payloads built with the Task 1 helpers:
  - `test_logged_in_is_false_for_anonymous`;
  - `test_logged_in_is_true_for_the_signed_in_status`;
  - `test_logged_in_is_false_for_a_non_json_answer`;
  - `test_fetch_library_pages_until_an_empty_page`;
  - `test_fetch_library_stops_at_total_pages`;
  - `test_fetch_library_raises_not_logged_in_on_the_auth_host`;
  - `test_fetch_library_raises_not_logged_in_when_a_later_page_redirects` (Review Focus 1);
  - `test_fetch_library_refuses_a_page_with_no_library_request`;
  - `test_fetch_library_waits_between_pages` (monkeypatched sleep records the delays).
- [ ] **Step 3: Run** `.venv/Scripts/python -m pytest tests/test_humble_api.py -q`. Expected: FAIL.
- [ ] **Step 4: Implement** the changes listed under Files and Interfaces.
- [ ] **Step 5: Run** the same command. Expected: PASS.
- [ ] **Step 6: Add one opt-in live test** `tests/test_humble_live.py::test_the_live_library_is_complete`, skipped unless `HUMBLE_LIVE=1`. It runs `fetch_library()` against the real profile and asserts only `check_complete` passes and `len(entitlements) > 0`. It prints no titles and asserts on no titles.
- [ ] **Step 7: Commit** `Fetch the library through Humble's own page and check the new session`.

---

### Task 8: `extract` and `reparse` on the new pipeline

**Files:**
- Modify: `humble_catalog/extract.py` (`run`, `reparse`, `_reparse_cached`; covers only for items with a `cover_url`)
- Modify: `humble_catalog/__main__.py` (`extract` help text: "Fetch your library from HumbleBundle")
- Delete: `humble_catalog/parse_order.py`, `tests/test_parse_order.py`, `scripts/capture_order_fixture.py`, `tests/fixtures` order fixtures that only `test_parse_order.py` uses
- Test: `tests/test_extract.py`, `tests/test_main.py`

**Interfaces:**
- Consumes: `humble_api.fetch_library` (Task 7), `library.parse_library` / `check_complete` (Task 2), `store.store_library` (Task 4).
- Produces:
  - `extract.run(db_path="catalog.db", covers_dir="covers", fetch=None, refetch=False, allow_login=True)`.
    - `fetch` defaults to `humble_api.fetch_library`. On `NotLoggedIn` with `allow_login=True`, it runs `manual_login` once and retries.
    - Sequence: fetch → `check_complete` → `parse_library` (known = items ∪ merges) → `store_library` → covers.
    - The final line is `f"Fetched {len(entitlements)} library entries: {new_items} new items, {keys} keys. Left out: {left_out_summary}. Covers downloaded: {n}."`, followed by `f"{unmapped} hidden keys could not be matched; see the Keys tab."` when `unmapped_hides > 0`.
    - `left_out_summary` is `"none"`, or `"<type> <n>"` pairs joined with `", "`.
    - `refetch` is kept as a no-op flag, since every run is a full fetch, so `jobs.py` needs no change.
  - `extract.reparse(db_path, covers_dir)`: re-runs `parse_library` + `store_library` over `raw_library` (no network) and relinks covers.

- [ ] **Step 1: Write the failing tests** with a fake `fetch` returning invented entitlements:
  - `test_extract_stores_a_fetched_library`;
  - `test_extract_writes_nothing_when_the_set_is_incomplete` (Review Focus 5);
  - `test_extract_writes_nothing_when_a_later_page_fails` (Review Focus 1);
  - `test_extract_logs_in_once_then_retries`;
  - `test_extract_with_allow_login_false_raises_not_logged_in`;
  - `test_the_summary_counts_left_out_entries_by_type_without_names`;
  - `test_progress_output_never_holds_key_text` (capsys: `"EXMPL-KEY00-TEXT0"` absent from stdout and stderr);
  - `test_reparse_rebuilds_from_raw_library_without_network`;
  - `test_main_extract_help_names_the_library`.
- [ ] **Step 2: Run** `.venv/Scripts/python -m pytest tests/test_extract.py tests/test_main.py -q`. Expected: FAIL.
- [ ] **Step 3: Implement** the changes listed under Files and Interfaces, and delete the order-API modules listed there.
- [ ] **Step 4: Run** `.venv/Scripts/python -m pytest -q`. Expected: the whole suite passes. `grep -rn "store_order\|parse_order\|raw_orders\|list_order_keys\|get_order" humble_catalog tests scripts` finds only `raw_orders` in `db.py`'s schema and in the migration.
- [ ] **Step 5: Commit** `Harvest the library through the new pipeline and retire the order API`.

---

### Task 9: Verify and hand over

- [ ] **Step 1: Run** the full suite, `.venv/Scripts/python scripts/leak_check.py`, `scripts/check_no_data_tracked.py` and `trail check`. Expected: the suite passes. The leak check's only hit may be the pre-existing phrase in `docs/superpowers/specs/2026-07-31-edition-linking-design.md`; nothing in this branch's files.
- [ ] **Step 2: Live check against a COPY of the owner's catalog** (only after the owner says yes in chat):
  - copy `catalog.db` to the scratchpad;
  - run `extract` with `db_path` pointing at the copy, after `login` if needed;
  - report counts only: new items, keys, left out by type, unmapped hides, and the backup path.
- [ ] **Step 3: Ask the owner before running the migration on the real `catalog.db`.** It is the first destructive migration. Name the backup it takes, and say that nothing else can undo it.
- [ ] **Step 4: Save a `trail note`** on anything the live run showed that the code can't (e.g. `_kind_from_fields` findings, the signed-in status value), with no titles. Commit it with the branch.
