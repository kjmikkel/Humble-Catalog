# Purchase dates, from the old order cache and Humble's order history

Date: 2026-12-30. Status: approved by the owner.

Amends `2026-11-22-humble-library-harvest-design.md`, which made
recovering purchase dates a non-goal because nothing links a library item
to its order. No id does, but names do.

## Intent

The owner wants purchase dates back: **First purchased** in the Library
and the export, **Purchased** in the Keys tab, as before the redesign.

## What was measured (2026-12-30, counts only)

- `raw_orders`, the old order cache, dates every item in the catalog at
  the time of writing, through at least one of its bundles. No network.
- `GET /home/purchases?page=N` with header `RSC: 1`, made from inside the
  signed-in Library page, answers a flight payload of orders, six a page.
  An order carries `id`, `createdAt`, `completedAt`, `orderState`,
  `custom.fields` and `lineItems`; a line's `name` is `{"en": ...}`.
- An order moved over from the old site has `custom.fields.legacyCreatedAt`,
  and its `createdAt` is the day it was moved. `legacyCreatedAt` and
  `completedAt` both fall on the old cache's date for every matched line.
- An order line names either a bundle (the library's `subTitle`) or a
  single item (its `title`). Every line of the orders placed on the new
  site matched one or the other.
- The history is incomplete: some library bundles match no order.
- The shape has changed since November (`name` was text, `legacyCreatedAt`
  sat on the order), so it will change again.

## Goals

1. Every item and key with a known date shows it, in the three places.
2. New purchases are dated by the ordinary `extract` / `update`.
3. An unknown date is blank and sorts last. This reverses the earlier
   spec's rule against a value only some rows can have.

## Non-goals

- Links to orders: those pages no longer work.
- Approximate dates, such as when a bundle was on sale.

## Anti-goals

- **Storing or printing anything else from an order.** Orders carry an
  address, email, IP and payment details. Only a name and a date leave
  the function that reads them; error messages name fields, not values.
- **Losing a harvest to the order history.** If it cannot be read, the
  library is stored, dates stay as they were, and the summary says so.
- **A guessed date.** Exact names only, after folding case, punctuation,
  spacing and `&`/`and`.

## Approaches

1. **Old cache first, then order history (chosen).** Dates everything
   already owned at once, and new purchases as they come.
2. Old cache only. Simplest, but nothing new would ever have a date.
3. Published bundle sale dates. Approximate, and a list to maintain.

## Design

- **Storage**: a table of `(name key, order id, purchased_at)` for dates
  read from the order history. The order id is only there to recognise
  orders already read. It is preserved by `reset`, like `raw_orders`.
  Dates from the old cache are derived from `raw_orders`, not copied.
- **An item's date** is the earliest among its bundles' names and its own
  title. A title counts only from the order history, where a line can
  name a single item. **A key's date** is its bundle's, else its title's.
- **Which date of an order**: `legacyCreatedAt`, else `completedAt`, else
  `createdAt`. Only orders whose `orderState` is `Complete`.
- **Reading**: newest first, in the same browser window as the library
  fetch and at the same pace, stopping after a page whose orders are all
  known. A first run reads every page.
- **Privacy**: fixtures are invented, from `docs/TEST-DATA.md`.

## Left to the builder

Whether the old cache's dates are computed on read or kept in a table;
the summary's wording; where the shared sort for blanks lives.
