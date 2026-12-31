---
title: "Humble marks gifts on the keys and downloads inside a library entry, and its paging can skip entries"
author: Mikkel
date: 2026-12-30
branch: feat/humble-library-harvest
cost: { minutes: 6, tokens: 162659 }
id: l-bd44a3dc
scope: repo
status: active
touches:
  - humble_catalog/library.py
  - humble_catalog/humble_api.py
  - tests/test_humble_live.py
---

## Decided
- `humble_catalog/library.py` `parse_library` leaves out what was given away. `giftStatus` ("gifted" / "unassigned") sits on each `entitlements.keys[]` and `entitlements.downloads[]` object, never on the entry itself (measured 2026-12-30 over the cached `raw_library`, by field name and value only). A check on the entry would silently never fire. Only the exact value "gifted" counts, so an unknown value never drops a book.
- `humble_catalog/humble_api.py` `_PAGE_SIZE` is 1000, up from 100. Humble's `mostRecent` order is not stable between requests, so entries can be skipped at page boundaries, and `check_complete` then refuses the harvest. Source: published measurements in the docs of github.com/GalacticHamster/Humble-Comic-Library, one 8,235-entry library: 250 per page lost one, 1,000 lost none.
- A cached entry is at most a few dozen values, so 1,000 entries stay far below `rsc.BUDGET`.

## Watch out
- That repository is GPL-3.0-or-later and this one is MIT: take facts and ideas from its docs, never code.
- 1000 per page passed `tests/test_humble_live.py` (`HUMBLE_LIVE=1`) on 2026-12-30: full pages came back and every reported entry arrived. One pass; skips stay possible at the remaining boundaries, and `check_complete` still refuses an incomplete set.
- Its docs also report that `/home/library/<productEntitlementId>` gives each file's `platform` and formats, which would fill the gap `library._kind_from_fields` leaves. Not tried here yet.
