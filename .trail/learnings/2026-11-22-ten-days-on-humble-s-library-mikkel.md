---
title: "Ten days on, Humble's library action id had changed and nothing on the new site links an item to its order"
author: Mikkel
date: 2026-11-22
branch: main
cost: { minutes: 8, tokens: 251997 }
id: l-3060128a
scope: repo
status: active
touches:
  - humble_catalog/humble_api.py
  - humble_catalog/extract.py
---

## Decided
- Re-checked 2026-11-22 for the harvest port in `humble_catalog/humble_api.py` / `humble_catalog/extract.py`. The `/home/library` Server Action id had changed (a Humble deploy) while its FormData fields and headers were identical. This confirms the browser-side design: let the page's own call supply the id and the bound argument, never hard-code them in Python.
- `contentId` still equals the catalog's `machine_name` (148 of 152 sampled matched; the misses are the newest items, bought after the last harvest).

## Tried and ruled out
- Item `collection` as the bundle link: every item in a 300-item sample carries the same value, so it is a category, not a bundle.
- Purchases `lineItems[].productSlug`: present on 2026-11-12, gone by 2026-11-22. Orders now carry `productKey`, `legacyOrderId`, `legacyCreatedAt`, `sourceSystem`, `cartType`.
- An item's `contentId`/`id`/`productEntitlementId` inside the purchases data: only key items' contentIds appear (via order key lists), never the books.
- Order detail pages: `/home/purchases/<orderNumber|legacyOrderId>` and `/downloads?key=<id>` both just redirect.

## Watch out
- The owner's Chrome session on Humble had expired within 10 days (redirect to `auth.humblebundle.com`). A browser-side harvest must expect to start with a login.
- The site's response shapes are still moving week to week; parse through `shapes` and fail loudly on a missing field.
