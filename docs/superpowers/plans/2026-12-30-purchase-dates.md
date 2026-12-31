# Purchase Dates Implementation Plan

> **For agentic workers:** REQUIRED SUB-SKILL: Use superpowers:subagent-driven-development (recommended) or superpowers:executing-plans to implement this plan task-by-task. Steps use checkbox (`- [ ]`) syntax for tracking.

**Goal:** Show when each item and key was bought, from the old order cache and, for new purchases, Humble's order history.

**Architecture:** One table, `purchase_dates`, holds a date per order and folded name. A schema step fills it from `raw_orders`; each `extract` adds orders it has not seen, read in the same browser window as the library. A small pure module, `purchases.py`, parses orders and answers "when was this bought"; the Library, export and Keys tab only display its answer.

**Tech Stack:** Python 3.12, sqlite3, Playwright (existing fetch), plain JS viewer, pytest.

**Spec:** `docs/superpowers/specs/2026-12-30-purchase-dates-design.md`

## Global Constraints

- Nothing from an order is stored, printed or put in an error except a folded name, a date and the order id. Errors name positions and fields, never values.
- Failing to read the order history never fails or changes the library harvest.
- Exact names only, after folding case, punctuation, spacing and `&`/`and`. No fuzzy match.
- Unknown date: blank, and last in both sort directions.
- Invented names only, from `docs/TEST-DATA.md`; `leak_check.py` before each commit.
- Schema version becomes 15. `purchase_dates` is not in `reset.DERIVED_TABLES`.

## Review Focus

- An order that is not `Complete`: gives no date, and does not keep every run reading the whole history. (Task 1, Task 3)
- Humble changes the order shape again: the harvest finishes and says dates were not updated, not "0 new". (Task 1, Task 4)
- A game and a book share a title, and only the game's order names it: the book keeps its bundle's date. (Task 1)
- The first full read dies half way: nothing is stored, so the next run does not mistake the newest page for a complete read. (Task 3)
- A bundle bought twice: the earlier date shows. (Task 1)

---

### Task 1: `purchases.py`, the pure rules

**Files:** Create `humble_catalog/purchases.py`; Test `tests/test_purchases.py`

**Interfaces, produces:**
- `name_key(name) -> str`: lowercase, `&` to `and`, every run of non-alphanumerics to one space, stripped. Unicode letters are kept.
- `@dataclass(frozen=True) PurchaseLine(order_id: str, name_key: str, purchased_at: str)`, with `purchased_at` as `YYYY-MM-DD`.
- `class MalformedOrders(ValueError)`
- `parse_orders(orders: list) -> list[PurchaseLine]`
- `class PurchaseDates(by_name: dict[str, str])` with `first(bundles, title) -> str | None`

- [ ] **Step 1: Write the failing tests.** Helper `_order(id="o1", state="Complete", names=("Humble Book Bundle: The World of Examplia",), legacy=None, completed="2026-12-02T10:00:00.000Z", created="2026-12-01T10:00:00.000Z")` builds the measured shape: `lineItems[].name == {"en": name}`, `custom.fields.legacyCreatedAt` only when `legacy` is given.

```python
def test_name_key_folds_case_punctuation_and_ampersands():
    assert name_key("Salt & Sextant:  A Novel!") == "salt and sextant a novel"

def test_the_date_is_legacy_then_completed_then_created():
    def day(**kw): return parse_orders([_order(**kw)])[0].purchased_at
    assert day(legacy="2019-03-02T01:00:00.000Z") == "2019-03-02"
    assert day() == "2026-12-02"
    assert day(completed=None) == "2026-12-01"

def test_an_unfinished_order_gives_no_date():
    assert parse_orders([_order(state="Cancelled")]) == []

@pytest.mark.parametrize("breakage, field", [
    (lambda o: o.pop("orderState"), "orderState"),
    (lambda o: o.pop("id"), "id"),
    (lambda o: o["lineItems"][0].update(name=["secret"]), "name"),
    (lambda o: o.update(completedAt="secret", createdAt=None), "date")])
def test_a_changed_shape_raises_naming_the_field_not_the_value(breakage, field):
    order = _order(); breakage(order)
    with pytest.raises(MalformedOrders) as err:
        parse_orders([order])
    assert field in str(err.value) and "order 0" in str(err.value)
    assert "secret" not in str(err.value) and "Examplia" not in str(err.value)

def test_the_earliest_bundle_date_wins():
    dates = PurchaseDates({"bundle one": "2020-05-01", "bundle two": "2019-03-02"})
    assert dates.first(["Bundle One", "Bundle Two"], "Salt and Sextant") == "2019-03-02"

def test_a_title_is_used_only_when_no_bundle_is_dated():
    dates = PurchaseDates({"bundle one": "2020-05-01", "salt and sextant": "2018-01-01"})
    assert dates.first(["Bundle One"], "Salt and Sextant") == "2020-05-01"
    assert dates.first(["Bundle Two"], "Salt and Sextant") == "2018-01-01"
    assert dates.first([], "The Quiet Harbor") is None
    assert dates.first([None], None) is None
```

- [ ] **Step 2:** Run `.venv/Scripts/python -m pytest -q tests/test_purchases.py`. Expected: import error.
- [ ] **Step 3: Implement.** Read every field through `shapes`. `name` may be text or a one-language mapping: prefer `en`, else its first text value. A name that folds to nothing is malformed. Dates are the first ten characters, checked with `date.fromisoformat`. Module docstring states the privacy rule.
- [ ] **Step 4:** Run again. Expected: all pass.
- [ ] **Step 5: Commit** `Parse order names and dates without keeping the rest`.

### Task 2: The table, filled from the old cache

**Files:** Modify `humble_catalog/db.py`, `humble_catalog/purchases.py`; Test `tests/test_purchases.py`, `tests/test_db.py`, `tests/test_migrate_library_harvest.py`, `tests/test_reset.py`

**Interfaces, produces:**
- Table `purchase_dates(order_id TEXT NOT NULL, name_key TEXT NOT NULL, purchased_at TEXT NOT NULL, PRIMARY KEY (order_id, name_key))` in `SCHEMA`.
- `purchases.LEGACY = "legacy:"`
- `purchases.load(conn) -> PurchaseDates` (`MIN(purchased_at)` per name)
- `purchases.known_orders(conn) -> frozenset[str]` (without `legacy:` rows)
- `purchases.store_lines(conn, lines) -> int`: distinct new orders written; does not commit.

- [ ] **Step 1: Write the failing tests.**
  - `test_schema_15_dates_bundles_from_the_old_orders`: a schema 14 file with two `raw_orders` rows (`{"created": "2019-03-02T18:00:00.123456", "product": {"human_name": "Bundle One"}}` and the same name in 2020), plus one row that is not JSON and one without `created`. After `db.connect`: `user_version == 15`, `load(conn).first(["Bundle One"], None) == "2019-03-02"`, `known_orders(conn) == frozenset()`, and a second connect leaves the row count unchanged.
  - `test_store_lines_counts_new_orders_once`: storing the same two lines of one order twice returns 1, then 0.
  - `test_a_reset_keeps_purchase_dates` in `test_reset.py`: row count is unchanged by `reset.run`.
  - Change the `== 14` assertions in `test_db.py` and `test_migrate_library_harvest.py` that check the final version to `== 15`.
- [ ] **Step 2:** Run those four files. Expected: the new tests fail.
- [ ] **Step 3: Implement** the version 15 step after 14: `INSERT OR IGNORE` one row per readable `raw_orders` row, `order_id = "legacy:" + gamekey`, version bump in the same transaction. Import `purchases` inside the function, as `backup` is. It only adds, so no backup. Update the `raw_orders` comment in `SCHEMA` and the preserved-layer comment and printed list in `reset.py`.
- [ ] **Step 4:** Run the four files. Expected: pass.
- [ ] **Step 5: Commit** `Date bundles from the cached old orders`.

### Task 3: Read the order history in the library's window

**Files:** Modify `humble_catalog/humble_api.py`; Test `tests/test_humble_api.py`, `tests/test_humble_live.py`

**Interfaces:**
- Consumes: `parse_orders`, `PurchaseLine`, `MalformedOrders`.
- Produces: `LibraryFetch` gains `purchases: object = None` (list of `PurchaseLine`, or None when not read) and `purchases_error: object = None` (safe text). `fetch_library(..., known_orders=frozenset(), _page=None)`.

- [ ] **Step 1: Write the failing tests.** `FakePage.evaluate` serves a separate `order_answers` list when the script is `humble_api._ORDERS_JS`, recording the page numbers asked for in `order_pages`. Helper `_orders_answer(ids, total_pages, status=200, url=".../home/purchases", state="Complete")`.
  - `test_the_order_history_is_read_to_the_last_page`: 2 pages, both read, lines in order, `purchases_error is None`.
  - `test_reading_stops_after_a_page_of_known_orders`: `known_orders={"o1", "o2"}`, first page holds both, `total_pages=5`; `order_pages == [1]`.
  - `test_a_page_with_one_new_order_reads_on`: page 1 holds a known and a new order; `order_pages == [1, 2]`.
  - `test_an_unfinished_order_does_not_keep_the_reading_going`: page 1 holds a known order and a `Cancelled` one; `order_pages == [1]`.
  - `test_a_failed_order_page_keeps_the_library_and_no_dates`: page 2 answers 500; entitlements are complete, `purchases is None`, `purchases_error` names page 2.
  - `test_an_order_history_without_orders_is_an_error`: a payload with no `lineItems` list gives `purchases is None` and an error.
  - `test_a_browser_error_is_reported_by_type_only`: evaluate raises `RuntimeError("secret")`; `"RuntimeError" in purchases_error` and `"secret" not in purchases_error`.
  - `test_order_pages_wait_like_library_pages`: `time.sleep` is called with `delay` before every order page.
- [ ] **Step 2:** Run `tests/test_humble_api.py`. Expected: the new tests fail.
- [ ] **Step 3: Implement.** `_ORDERS_JS` fetches `/home/purchases?page=N` with header `RSC: 1` and same-origin credentials, returning status, url and text. `_fetch_orders(page, delay, known) -> list[PurchaseLine]` finds orders as dicts with a `lineItems` list, deduplicated by `id`, and the page count from the dict holding `totalPages`; a missing count is an error, and 200 pages is the ceiling. Stop when the page's `Complete` orders are all in `known`. Only lines of orders not in `known` are returned. `fetch_library` runs it after `_fetch_pages`, in both the `_page` and real paths, through one helper. Catch `Exception`: `MalformedOrders` and `NotLoggedIn` give their message, anything else its type name.
- [ ] **Step 4:** Run again. Expected: pass. Extend the live test to assert `fetched.purchases_error is None` and `fetched.purchases`.
- [ ] **Step 5: Commit** `Read Humble's order history beside the library`.

### Task 4: Store the dates during `extract`

**Files:** Modify `humble_catalog/extract.py`; Test `tests/test_extract.py`; Modify `README.md` (the `extract` bullet)

**Interfaces:** Consumes `known_orders`, `store_lines`, `LibraryFetch.purchases`, `.purchases_error`.

- [ ] **Step 1: Write the failing tests.** `_fetcher` accepts and records `**kw`, and takes `purchases=None, error=None`.
  - `test_extract_stores_the_dates_it_read`: one line for the test bundle; `purchases.load` returns its date, output contains `Purchase dates: 1 new order.`
  - `test_extract_passes_the_orders_it_already_knows`: a second run receives `known_orders == frozenset({"o1"})`.
  - `test_a_failed_order_history_does_not_fail_the_harvest`: `error="order page 2 -> 500"`; items are stored, earlier dates remain, output contains `Purchase dates were not updated: order page 2 -> 500.`
  - `test_dates_are_not_stored_when_the_library_is_incomplete`: `total=3`; `purchase_dates` is empty.
- [ ] **Step 2:** Run `tests/test_extract.py`. Expected: the new tests fail.
- [ ] **Step 3: Implement.** Pass `known_orders` to every fetch, the retry after a login included. Store after `store_library` and commit. Print one line: `Purchase dates: N new order(s).` with correct plural, or the failure line; nothing when neither is set. README: say `extract` also reads order dates, and that a purchase Humble does not list stays undated.
- [ ] **Step 4:** Run again. Expected: pass.
- [ ] **Step 5: Commit** `Date new purchases during extract`.

### Task 5: Show the dates

**Files:** Modify `humble_catalog/db.py` (`fetch_items`), `humble_catalog/export.py`, `humble_catalog/keys.py`, `webapp/static/{index.html,catalog.js,keys.js}`, `scripts/demo_catalog.py`; Tests `tests/test_db.py`, `tests/test_export.py`, `tests/test_keys.py`, `tests/test_webapp_js.py`, `tests/test_demo_catalog.py`

**Interfaces:** `fetch_items` rows gain `first_purchased`; `keys.report` rows gain `purchased_at`. Both are `YYYY-MM-DD` or None. Load `PurchaseDates` once per call, not per row.

- [ ] **Step 1: Write the failing tests.**
  - `fetch_items`: an item in a dated bundle has its date; one with neither bundle nor title dated has None.
  - Export: restore from `main` the five `first_purchased` tests (`git show main:tests/test_export.py`), seeding `purchase_dates` instead of `bundles.purchased_at`; add that an undated row writes an empty cell in both formats.
  - Keys: a key takes its bundle's date; a key with no bundle takes the date of its product name.
  - JS: `test_sort_by_purchase_date_keeps_blanks_last_both_ways`: dates 2020-01-01, null, 2019-01-01 as Beta, Alpha, Gamma give `["Gamma", "Beta", "Alpha"]` ascending and `["Beta", "Gamma", "Alpha"]` descending. The Library row and the edit row both render the date in the cell after Bundle; the Keys row renders it after Bundle; a null renders an empty cell. `EXPORT_COLUMNS` still equals `export.COLUMNS`.
  - Demo: some demo items are dated and at least one is not.
- [ ] **Step 2:** Run the five files. Expected: the new tests fail.
- [ ] **Step 3: Implement.**
  - Export: `first_purchased` after `bundles`, as on `main`: a `datetime.date` cell formatted `YYYY-MM-DD`. Remove the "No first_purchased" comment.
  - Library: a new sortable column **First purchased** after Bundle, in `index.html`, the row and the edit row. `sortValue` returns `item.first_purchased || ""`; the comparator puts blanks last for this column in both directions.
  - Keys: a **Purchased** column after Bundle. Row order is unchanged.
  - Phone cards and bundle links are unchanged.
  - Demo: invented dates for most `DEMO_BUNDLES`; clear `purchase_dates` with the other tables.
- [ ] **Step 4:** Run the five files. Expected: pass.
- [ ] **Step 5: Look at it.** Run `scripts/smoke_viewer.py` and `scripts/a11y_viewer.py`; expected: both pass. Then screenshot the demo's Library and Keys tabs at desktop width (port 8099, never the real catalog) and check the wider table still reads well.
- [ ] **Step 6: Commit** `Show purchase dates in the Library, export and Keys tab`.

### Task 6: Prove it on the real library

- [ ] **Step 1:** Run the full test suite, `check_no_data_tracked.py`, `leak_check.py` and `trail check`. Expected: the first three are clean.
- [ ] **Step 2:** `python -m humble_catalog backup`, then `HUMBLE_LIVE=1` with `tests/test_humble_live.py`. Expected: pass.
- [ ] **Step 3:** With the owner's agreement, run `extract`. Report counts only: items and keys with and without a date.
- [ ] **Step 4:** Save a learning: the order shape measured 2026-12-30, that names link orders to the library, and that `createdAt` on a moved order is the day it was moved.
