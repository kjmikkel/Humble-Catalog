---
title: "Humble's new library is a paginated Server Action keyed by contentId; orders no longer carry the old gamekey"
author: Mikkel
date: 2026-11-12
branch: main
cost: { minutes: 1, tokens: 2744 }
id: l-9d8cf02a
scope: repo
status: active
touches:
  - humble_catalog/humble_api.py
  - humble_catalog/parse_order.py
---

## Decided
- Replaces what `humble_catalog/humble_api.py` (`list_order_keys`, `get_order`) and `humble_catalog/parse_order.py` read. Library data (2026-11 redesign): `POST /home/library` is a Next.js Server Action (`Next-Action` header, response `text/x-component`). FormData fields `_1_requestId`, `_1_query`, `_1_sort` (`mostRecent`), `_1_cursor`, `_1_page`, `_1_limit` (100 is honoured), `_1_hideRevealed`, `_1_hideExpired`, `_1_dateExpires`, plus an opaque ~90-char bound argument `0`; it also sends `next-router-state-tree`. The action id is a build hash and will change on every Humble deploy.
- Each result is an entitlement: `contentId`, `title`, `subTitle`, `itemType`, `type` (e.g. `download_drm_free`, `steam`), `collection`, `deliveryMethods`, `entitlements.{keys,downloads}`. `contentId` IS the old order API's `machine_name` (what `parse_order` stores): hashed comparison matched 97 of a 100-item sample to catalog items or stored external keys (the rest were newer than the last harvest).
- Orders: `GET /home/purchases?page=N` with header `RSC: 1` returns orders (`orderNumber`, `legacyOrderId`, `legacyCreatedAt`, `lineItems[].productKey/productSlug`, `tpkdKeys`), paginated `{page,totalPages,totalDocs}`.

## Watch out
- `legacyOrderId` is NOT the old `gamekey` (0 of 12 sampled matched `bundles.gamekey`), and the purchases history lists fewer orders than the catalog has bundles. The `bundles` table's one-row-per-gamekey model cannot be rebuilt 1:1 from the new site.
- Login moved to `auth.humblebundle.com`, so `manual_login` and `logged_in()` in `humble_catalog/humble_api.py` need new targets; the `.playwright-profile` session reads `anonymous` at `/api/auth/session-status`. The in-app browser pane could not complete sign-in; the owner's real Chrome could.
- Probe with in-page hooks that return key names, value *shapes* and SHA-1 prefixes only; compare hashes against catalog.db locally. Never return titles.
