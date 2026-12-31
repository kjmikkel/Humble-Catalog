---
title: "Names are the only link from Humble's order history to the library"
author: Mikkel
date: 2026-12-30
branch: feat/humble-library-harvest
cost: { minutes: 26, tokens: 330515 }
id: l-909cc506
scope: repo
status: active
touches:
  - humble_catalog/db.py
  - humble_catalog/export.py
  - humble_catalog/keys.py
  - humble_catalog/webapp/static/catalog.js
  - humble_catalog/webapp/static/index.html
  - humble_catalog/webapp/static/keys.js
  - humble_catalog/webapp/static/style.css
  - scripts/demo_catalog.py
  - tests/test_demo_catalog.py
  - tests/test_export.py
---

## Decided
- Purchase dates come from `GET /home/purchases?page=N` with header `RSC: 1`, fetched inside the page (`humble_api._fetch_orders`). An order line's name equals a library bundle name (`subTitle`) or an item title once folded (`purchases.name_key`). Exact match only: a wrong date looks just like a right one.
- The date is `custom.fields.legacyCreatedAt`, then `completedAt`, then `createdAt`. On an order moved over from the old site `createdAt` is the day it was moved; the first two agreed with the old order cache wherever both existed (measured 2026-12-30).
- A failed read stores nothing. The history lists newest first and reading stops at a page of known orders, so half a first read would hide the rest for good.

## Tried and ruled out
- Linking by id: no id on a library entry appears on an order.
- Reading `name` as text: it is now `{"en": ...}`. The first probe matched nothing because of it.
- Dating old bundles from Humble alone: the history leaves orders out, so older dates come from `raw_orders`.

## Watch out
- An order holds address, email and IP. Only folded name, day and order id may leave `parse_orders`; its errors name a field, never a value.
- The Library table is `table-layout: fixed`. A header with no width in style.css is drawn under the next one, and the smoke and a11y checks both still pass.
