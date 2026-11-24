---
title: "Humble's library refuses headless Chromium, and its sign-in cookie dies with the window"
author: Mikkel
date: 2026-11-24
branch: feat/humble-library-harvest
cost: { minutes: 140, tokens: 1208198 }
id: l-b6814d52
scope: repo
status: active
touches:
  - docs/TEST-DATA.md
  - humble_catalog/__main__.py
  - humble_catalog/extract.py
  - humble_catalog/library.py
  - humble_catalog/reset.py
  - humble_catalog/shapes.py
---

## Decided
- `humble_catalog/humble_api.py` `fetch_library` runs in a VISIBLE Chromium window. Measured 2026-11-24: from headless Chromium, Humble answers every `/home/library` Server Action with 403 and a small HTML page, the page's own calls included, so this is not the replay. Making headless look like ordinary Chrome would be evading bot protection; the owner chose the visible window instead.
- `manual_login` keeps the sign-in itself. Humble's sign-in (Ory Kratos on auth.humblebundle.com) sets its `ory_session_*` cookie on `.humblebundle.com` with no expiry, so Chromium dropped it when the login window closed and every later run was signed out. The window now opens with a local `--remote-debugging-port`; `_keep_sign_in` connects only after Humble's session check stops saying "anonymous", re-saves Humble's session-only cookies with a 30-day expiry, and closes Chromium through the protocol's `Browser.close` (on a connected browser `browser.close()` only disconnects, and the cookies would not be flushed).
- The signed-out answer of `GET /api/auth/session-status` is 200 JSON `{"status": "anonymous"}`; signed in, it is another short string. `logged_in` treats anything unreadable as signed out.
- `_capture` takes the first Server Action request whose body is `multipart/form-data`: the Library page makes two small `text/plain` actions (`[]`) first.
- No library field separates books from game downloads: `itemType`, `deliveryMethods` and every field of a download entitlement are identical for known books and for new downloads. `library._kind_from_fields` stays `None`; sorting rests on the catalog's known machine_names and the bundle/title hints.
- `library.parse_library` requires only `id` and `title` on every entry. Real entries break the rest: an empty `entitlement-group` entry has `type: ""` and no `contentId` (left out, counted as `(no type)`), and a `widget` entry holds a key but no `contentId` and a key with no `type` (machine_name falls back to the key's id, key_type to the entry's type). A download still needs `contentId`.

## Tried and ruled out
- `--restore-last-session` on the login window and on the headless launches: Humble's cookie was still not saved.
- Setting `session.restore_on_startup` in the profile's Preferences: Chromium reset it on the next launch.

## Watch out
- Signing in in your own Chrome does nothing for the harvest: it uses `.playwright-profile`.
- A login window left open blocks the next one: Chromium hands a second launch on the same profile to the running one and exits at once.
- The viewer's background extract also opens a visible window now.
