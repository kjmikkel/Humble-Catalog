---
title: "Humble's purchase pages say what a download is; its library list never does"
author: Mikkel
date: 2026-12-31
branch: feat/humble-library-harvest
cost: { minutes: 108, tokens: 782978 }
id: l-9c26a571
scope: repo
status: active
touches:
  - humble_catalog/rsc.py
  - tests/test_rsc.py
  - scripts/leak_check.py
  - tests/test_leak_check.py
  - scripts/check_no_data_tracked.py
  - scripts/leak_check_history.py
  - README.md
  - humble_catalog/humble_api.py
  - humble_catalog/store.py
  - humble_catalog/webapp/static/tasks.js
---

## Decided
- A download is classified from its files, then from bundle and title words. The files come from `raw_orders` (old_orders.py) or from `/home/library/<productEntitlementId>` asked with `RSC: 1`, read once per purchase into `library_files`. Name hints alone left out two whole book bundles, because neither name says "book bundle".
- Humble files some bundles' EPUBs under the platform "other", so for that platform the format decides.
- Items and keys only the old orders still list are stored on every extract and reparse. Without that, a reset and reparse lost 141 items. Such a key is labelled "no longer listed".
- Each old order is classified on its own and "ebook" never demotes "comic". Judging by the first bundle's name turned 38 comics into ebooks.
- Humble Choice is read from the public `/membership` page, so it needs no login.

## Tried and ruled out
- Stopping at a purchase page without downloads. Some entitlements carry `downloads: null`, and one such page ended the reading of the 65 after it.
- Taking the Choice month from the page description: it was a month behind the games. The button label is right.
- Filling publisher or cover for new items: neither the library, the purchase page nor `enrich` supplies them.

## Watch out
- `raw_orders` keys hold the key text in `redeemed_key_val`. `old_orders._key` builds its blob field by field so it never reaches `external_keys`.
- An item the library lists in any state, gifted included, must not be restored from the old orders.
