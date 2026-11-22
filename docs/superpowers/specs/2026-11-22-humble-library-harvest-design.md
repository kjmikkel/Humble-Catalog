# Harvesting the library from Humble's redesigned site

Date: 2026-11-22. Status: design, awaiting the owner's approval.

## Why

Humble's 2026-11 redesign moved humblebundle.com to Next.js. The public
side (Bundle Check, Browse live bundles) was ported in #174. The private
side is still dead:

- `/api/v1/user/order` and `/api/v1/order/{gamekey}`, which `extract`
  reads through `humble_api.list_order_keys` / `get_order`, answer 404
  HTML for everyone.
- `/login` is a 404; sign-in moved to `auth.humblebundle.com`.
- `HumbleClient.logged_in()` probes the dead order API, so it can never
  return True, and `login` / `ensure_login` loop.

So `extract`, `update` (which starts with extract), `login` and the
viewer's Fetch task do not work. The catalog cannot take in new
purchases.

## What the new site offers (measured 2026-11-12 and 2026-11-22)

Full notes are in `.trail/learnings/2026-11-12-humble-s-new-library-is-a-mikkel.md`
and `.trail/learnings/2026-11-22-ten-days-on-humble-s-library-mikkel.md`.
In short:

- **The library is a Next.js Server Action.** The Library page calls
  `POST /home/library` with a `Next-Action` header, a
  `next-router-state-tree` header and a FormData body:
  `_1_requestId`, `_1_query`, `_1_sort` (`mostRecent`), `_1_cursor`,
  `_1_page`, `_1_limit`, `_1_hideRevealed`, `_1_hideExpired`,
  `_1_dateExpires`, plus an opaque ~90-character bound argument `0`. The
  answer is an RSC flight payload (`text/x-component`) holding
  `{results, bundlesCount, pagination: {page, totalPages, totalDocs},
  success, requestId}`. `_1_limit=100` is honoured.
- **The action id is a build hash and changes on Humble deploys** — it
  did between the two measurements. Nothing outside a live page can be
  relied on to know it.
- **Each result is one entitlement**: `id` (uuid), `contentId`, `title`,
  `subTitle`, `itemType`, `type` (`download_drm_free`, `steam`,
  `blizzard_keyless`, `generic`), `deliveryMethods`, `collection`,
  `productEntitlementId`, `releaseDate`, `choiceDate`, `preOrder`,
  `entitlements: {keys: [...], downloads: [...]}`. Values may be RSC
  references (`"$<row>"`, `"$<row>:path"`), and an absent value is the
  string `"$undefined"`.
- **`contentId` is the old order API's `machine_name`** — the value
  `items.machine_name`, `merges.dropped_machine_name` and
  `external_keys.machine_name` hold. 97 of 100 and 148 of 152 sampled
  items matched; the misses were bought after the last harvest.
- **`subTitle` is the bundle name.** For every sampled item linked to a
  bundle in the catalog it equals that bundle's stored name.
- **Nothing links an item to an order.** `collection` is one constant
  value; the Purchases page (`GET /home/purchases?page=N`, header
  `RSC: 1`) lists orders but not their items; order detail URLs and the
  old `downloads?key=` links only redirect. **Purchase dates and order
  links are not recoverable** for new items.
- **The list carries no cover image and no formats.** There is no image
  field, and `entitlements.downloads[].downloads` / `.signedUrls` are
  `"$undefined"` in the list response.
- **A key entitlement carries the key itself** in
  `redemptionData.keyFormatted`, plus `redeemedAt`,
  `redemptionExpiryDate`, `unavailableAfter`, `type`, `title`,
  `gameKey`, `id`.
- Sessions expire: the owner's Chrome session on Humble had lapsed
  within ten days.

## Goals

1. `extract`, `update`, `login` and the viewer's Fetch task work again
   against the new site.
2. New purchases land in the catalog with their title, type, bundle
   name and keys, keyed so existing rows, owner data (ratings, tags,
   comments, read status), merges and key hides line up untouched.
3. The harvest survives Humble deploys that change the action id.
4. The bundle data the new site can no longer supply is removed
   everywhere, consistently — for old rows as well as new — so the
   catalog never shows a value for some items that it cannot have for
   others.

## Non-goals

- **Humble Choice preview.** `/membership/home` also lost its data
  block; porting it is a separate change.
- Recovering purchase dates or order links by any indirect route.
- Downloading the books themselves.

## Anti-goals (a failure even if it works)

- **Storing a key's text.** `redemptionData.keyFormatted` must never
  reach `catalog.db`, a cache, a log, progress output or an exception
  message. Only whether a key has been revealed is kept.
- **A harvest that silently writes less.** If the action cannot be
  captured, a page parses to nothing, or a required field is missing,
  the harvest stops with a message naming what changed — never "0 new
  items, success". (`humble_api.MalformedOrderList` states this stance
  today; keep it.)
- **Losing the owner's data.** Ratings, tags, comments, read status,
  merges, hand edits and key hides survive the migration and every later
  harvest.
- **Hard-coding the action id, the bound argument or the router-state
  header in Python.**

## Decided

### Fetching: inside a real browser page (owner's choice)

The harvest drives the existing Playwright persistent profile
(`.playwright-profile`), headless, and lets Humble's own page make the
call:

1. Open `https://www.humblebundle.com/home/library`. A redirect to
   `auth.humblebundle.com` means signed out → raise `NotLoggedIn`.
2. Capture the page's own Server Action request to `/home/library`
   (Playwright request interception or `page.expect_request`): its
   headers and FormData.
3. Replay it from inside the page (`page.evaluate` with `fetch`) with
   `_1_limit=100` and `_1_page`/`_1_cursor` advanced, until a page comes
   back empty or `pagination.totalPages` is reached. Keep the client's
   existing politeness delay between pages.
4. Return the parsed results to Python. Everything after this point is
   ordinary Python with no browser.

**Completeness** *(designer's call)*: a run is complete only when the
number of distinct entitlement ids parsed equals `pagination.totalDocs`
from the first page. Anything else stops the harvest before writing,
with both numbers in the message.

Every run fetches the whole library: the new site has no per-order index
to diff against, and a key's revealed state changes on items already
known. (Stopping early is the builder's call, below.)

### Login

- `logged_in()` asks `GET /api/auth/session-status`; `{"status":
  "anonymous"}` means signed out. The builder records the signed-in
  value when first seen and tests against it.
- `manual_login` keeps its design — a plain, non-automated Chromium on
  the same profile, because Google refuses sign-in in automated browsers
  — but opens the library URL and lets Humble redirect to
  `auth.humblebundle.com`. The success check is the new `logged_in()`.
- `allow_login=False` (the viewer's job runner) keeps raising
  `NotLoggedIn` rather than opening a window, so the viewer shows
  "session expired" and offers the terminal handoff as today.

### The flight parser becomes shared

`bundle_preview._flight`, `_rows`, `_dicts` and `_deref` move to a new
`humble_catalog/rsc.py` used by both bundle_preview and the harvest.
The server action's response is a flight payload without the
`self.__next_f.push` wrapper, so `rsc.py` takes the raw payload too.
References are resolved generically (`$<row>`, `$<row>:a:b`), and
`"$undefined"` reads as absent. The byte-length and termination rules
from #174 carry over unchanged, with their tests.

### Mapping a library entitlement onto the catalog

| Catalog | From |
|---|---|
| `items.machine_name` | `contentId` |
| `items.name` | `title` |
| `items.type` | `classify(subTitle, platforms, formats, title)`, with `platforms` derived from `type`/`deliveryMethods` (see below) |
| `items.publisher` | nothing — left as stored; NULL for new items |
| `items.cover_url` | nothing — left as stored; NULL for new items |
| bundle link | `subTitle` |
| `downloads` (kind `humble`) | one row per item, `url` = `https://www.humblebundle.com/home/library`; `formats` kept as stored, empty for new items |
| `external_keys` | each entry of `entitlements.keys` |

**Re-harvest keeps today's `store_order` rules** (from the code, not a
new decision): a new `machine_name` inserts an item and restores
`user_item_data`; an existing one updates only `type`, and only when
`type_overridden=0` and the change is not a comic being demoted to
`ebook`; `name`, owner fields and enrichment are never overwritten; a
merged-away `machine_name` links its bundle to the surviving item. Items
that disappear from the library are not deleted.

**One `contentId` may arrive in several entitlements** — the same book
in two bundles. *(Designer's call.)* The mapper groups by `contentId`:
one item, one bundle link per distinct `subTitle`.

**An entitlement with no usable `subTitle`** (absent or `"$undefined"`,
e.g. a store purchase) gets no bundle link. It is not a missing
required field. *(Designer's call.)* Unrelated purchases that share a
name share a bundle row — accepted, since the name is the identity.

**Required fields** — a harvest stops on an entitlement missing `id`,
`contentId`, `title` or `type`, naming the entitlement's position, not
its title.

**Which entitlements become items** (owner's decision: what the data
cannot identify is left out, because a type every download shares
carries no information). A Steam or other key becomes an `external_keys`
row, as today. A `download_drm_free` entitlement becomes an item only
on positive evidence that it is a book, comic or audiobook, checked in
this order:

1. its `contentId` is already an `items.machine_name` or a
   `merges.dropped_machine_name` — the old order data classified it;
2. a field the builder finds in the library data that marks the kind
   (probe `itemType`, `deliveryMethods` and the download entitlement's
   own fields first, by shape and counts only);
3. its bundle name (`subTitle`) or title carries the book, comic or
   audiobook hints `classify` already uses (`audiobook`,
   `_COMIC_BUNDLE_HINTS`) or names a book bundle (e.g. "Book Bundle").

*(Designer's reading of the owner's answer: rules 1 and 3 are inferred
from it, not stated.)* Anything else, a game's DRM-free build included,
is left out. The harvest reports how many entitlements it left out,
counted by `type`, never named, so a shift in Humble's data shows up as
a number rather than as silently missing books.

### Bundles keep their name, lose date and link (owner's choice)

- `bundles` becomes `bundles(name TEXT PRIMARY KEY)`.
- `item_bundles` becomes `(item_id, bundle_name)` referencing it.
- `external_keys` gains `bundle_name` (from the key's item `subTitle`).
- `bundles.url`, `bundles.purchased_at` and every use of them go:
  - Library: the **First purchased** column; bundle tags stop being
    links (they become plain tags, or a link that filters the Library by
    that bundle — builder's call).
  - Export: the `first_purchased` column. The `bundles` column stays.
  - Keys tab: the **Purchased** column; the Bundle cell stops being a
    link.
  - Bundle Check's keyed-games line (`game_match.keyed_games`) keeps its
    bundle name, now read from `external_keys.bundle_name`.
- Two old orders of the same bundle name collapse into one bundle row.
  That is correct now that the name is the identity.

### Keys

- `external_keys` is keyed by the entitlement's uuid `id`
  (`entitlement_id TEXT PRIMARY KEY`), with `machine_name` (the item's
  `contentId`), `bundle_name`, `human_name` (`title`), `key_type`
  (`type`) and `raw`.
- `raw` is the key entitlement **with `redemptionData.keyFormatted`
  removed** before it is serialised. `keys.py` reads the new fields:
  revealed = `redeemedAt` present (or `keyFormatted` present at parse
  time — it is read to decide this and then dropped); expiry =
  `redemptionExpiryDate`/`unavailableAfter`; the label comes from `type`.
- **Until the first new harvest** *(designer's call)*. The migration
  renames the old `external_keys` to `external_keys_legacy` (keeping
  `gamekey`, and gaining `bundle_name` copied from its old bundle) and
  leaves `hidden_keys` untouched. Until the first new harvest, the Keys
  tab and `keyed_games` read the legacy table, so they keep working. The
  first successful harvest writes the new `external_keys`, maps the
  hides (below) into `hidden_keys_new(entitlement_id, hidden_at)`, swaps
  the tables, and drops `external_keys_legacy` — all in one transaction.
- `hidden_keys` moves to `(entitlement_id, hidden_at)`. Existing hides
  must survive. The migration can't map them, because old rows have no
  entitlement id. So they are mapped during the first harvest, as just
  described. The key's `gameKey` field may equal
  the old gamekey — the builder verifies that (hash comparison, as in
  the learnings) and, if it holds, maps on `(gameKey, machine_name)`;
  otherwise on `machine_name` where it identifies exactly one key, and
  reports the hides it could not map rather than dropping them.
  `keys.stale_hides` already reports dangling hides; extend it.

### The raw cache and `reparse`

- `raw_orders` is replaced by `raw_library(entitlement_id TEXT PRIMARY
  KEY, fetched_at, json)`, holding each fetched entitlement — keys with
  their text stripped, as above. Like `raw_orders` it is the preserved
  layer: absent from `reset.DERIVED_TABLES`.
- `reparse` and the backfill at the start of `extract` re-run the
  mapping over `raw_library` only, as they do over `raw_orders` today.
  *(Designer's call.)* `parse_order`, `store_order` and the `raw_orders`
  backfill are deleted with the order API they read.
- `raw_orders` is **never dropped automatically**. After migration it is
  an inert archive of the old orders, which nothing reads. Removing it
  is a later, explicit change once the new harvest has run for a while.

### Migration of the existing catalog

A new `user_version` step in `db._migrate`, the first destructive one:

1. **Take a backup first** with `backup.run` into the usual `backups/`
   folder; if the backup fails, stop and change nothing. Print where it
   went.
2. Rebuild `bundles` from the distinct names; rebuild `item_bundles` on
   names; add `bundle_name` to `external_keys` from its old bundle.
3. Drop `bundles.url` and `bundles.purchased_at` (table rebuild, as
   `_migrate_external_keys_to_machine_name` does).
4. Rename `external_keys` to `external_keys_legacy` as described under
   Keys; leave `hidden_keys` and `raw_orders` untouched.
5. Replace the `downloads` rows of kind `humble` (they hold dead
   `downloads?key=` links) with the one library link per item, keeping
   each item's `formats`.

Everything is idempotent, like the steps before it, and covered by a
test that migrates a copy of an old-shape database built from invented
data.

### Privacy

- Fixtures are invented and follow `docs/TEST-DATA.md`; the flight
  payloads are built in-test like `tests/test_bundle_preview.py` does,
  not captured from the owner's library.
- Probing the live site returns key names, value shapes and hash
  prefixes only.
- `leak_check.py` on every change; `check_no_data_tracked.py` via
  `verify`.

## Left to the builder

- How to capture the action in Playwright (route interception vs.
  `expect_request`) and how to rebuild multipart FormData for the
  replay.
- Whether to stop fetching early once a whole page is already known
  and unchanged (an optimisation; correctness must not depend on it).
- Whether a separate lookup can supply covers and formats for new items
  — the download dialog presumably calls another action. If one is
  found and is cheap, use it; otherwise leave them empty. Do not block
  the port on it.
- The progress phases and wording for the new extract.
- Whether bundle tags become plain or filter links.
- The exact signed-in value of `/api/auth/session-status`.

## Testing

- `rsc.py`: the #174 parser tests move with it; add the raw-payload
  entry point, generic references and `"$undefined"`.
- Mapping: entitlement → items / keys / bundle, with books, a comic, an
  audiobook, a Steam key, a revealed and an unrevealed key, an item
  already merged away, and a payload whose required field is missing.
- Keys: the stored `raw` never contains a `keyFormatted` value — assert
  the invented key string is absent from every table and from progress
  output.
- Migration: old-shape database → new shape; owner data, merges and
  hides intact; backup taken first; a second run is a no-op.
- Harvest driver: the browser step behind a seam (`fetch_library()`
  returning parsed results) so everything downstream tests without
  Playwright; one opt-in live test, skipped by default.
- Viewer: Library, export and Keys tab without the removed columns.
