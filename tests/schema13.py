"""The catalog schema as every build before the library harvest made it.

user_version 13, frozen: tests that start from an older catalog build
it from this, so they keep exercising the real old layout after
db.SCHEMA moves on. Never edit it to match db.SCHEMA.
"""

SCHEMA = """
CREATE TABLE IF NOT EXISTS bundles (
  gamekey TEXT PRIMARY KEY, name TEXT NOT NULL, url TEXT NOT NULL, purchased_at TEXT);
CREATE TABLE IF NOT EXISTS items (
  id INTEGER PRIMARY KEY, machine_name TEXT UNIQUE NOT NULL, name TEXT NOT NULL,
  type TEXT NOT NULL DEFAULT 'ebook', type_overridden INTEGER NOT NULL DEFAULT 0,
  publisher TEXT, cover_url TEXT, cover_path TEXT, my_rating INTEGER,
  user_tags TEXT, user_comment TEXT,
  read_status TEXT NOT NULL DEFAULT 'unread'
    CHECK (read_status IN ('want_to_read','unread','reading','read','dnf')));
CREATE TABLE IF NOT EXISTS item_bundles (
  item_id INTEGER NOT NULL REFERENCES items(id),
  gamekey TEXT NOT NULL REFERENCES bundles(gamekey),
  PRIMARY KEY (item_id, gamekey));
CREATE TABLE IF NOT EXISTS downloads (
  id INTEGER PRIMARY KEY, item_id INTEGER NOT NULL REFERENCES items(id),
  kind TEXT NOT NULL, url TEXT NOT NULL, formats TEXT);
CREATE INDEX IF NOT EXISTS ix_downloads_item_id ON downloads(item_id);
CREATE TABLE IF NOT EXISTS external_keys (
  gamekey TEXT NOT NULL REFERENCES bundles(gamekey),
  machine_name TEXT NOT NULL,
  human_name TEXT, key_type TEXT, raw TEXT,
  PRIMARY KEY (gamekey, machine_name));
/* The owner's "wherever this one ended up, I know it is resolved". Keyed
   on the pair rather than machine_name alone because 128 games are keyed
   in more than one bundle, and one bundle's key may have landed while the
   other's did not -- the hide is per key, not per game.
   No foreign key to external_keys, deliberately and against the
   convention around it: a hide has to OUTLIVE the row it names. It is
   absent from reset.DERIVED_TABLES on purpose, so a reset wipes the keys
   and keeps the hides, and an FK would either cascade them away or make
   the reset fail. keys.stale_hides reports the hides left dangling. */
CREATE TABLE IF NOT EXISTS hidden_keys (
  gamekey TEXT NOT NULL, machine_name TEXT NOT NULL,
  hidden_at TEXT NOT NULL,
  PRIMARY KEY (gamekey, machine_name));
CREATE TABLE IF NOT EXISTS enrichment (
  item_id INTEGER PRIMARY KEY REFERENCES items(id),
  genre TEXT, series TEXT, series_number REAL, authors TEXT, narrator TEXT,
  illustrator TEXT, external_rating REAL, rating_source TEXT,
  match_confidence REAL, status TEXT NOT NULL DEFAULT 'pending', candidates TEXT,
  source_url TEXT, pre_edit TEXT,
  hand_edited INTEGER NOT NULL DEFAULT 0,
  enrich_override INTEGER NOT NULL DEFAULT 0);
CREATE TABLE IF NOT EXISTS raw_orders (
  gamekey TEXT PRIMARY KEY, fetched_at TEXT NOT NULL, json TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS source_cache (
  source TEXT NOT NULL, query TEXT NOT NULL, fetched_at TEXT NOT NULL, json TEXT,
  PRIMARY KEY (source, query));
CREATE TABLE IF NOT EXISTS user_item_data (
  machine_name TEXT PRIMARY KEY, my_rating INTEGER,
  user_tags TEXT, user_comment TEXT, read_status TEXT);
CREATE TABLE IF NOT EXISTS run_status (
  command TEXT PRIMARY KEY, phase TEXT, done INTEGER, total INTEGER,
  current TEXT, started_at TEXT, updated_at TEXT);
CREATE TABLE IF NOT EXISTS merges (
  dropped_machine_name TEXT PRIMARY KEY,
  kept_item_id INTEGER NOT NULL REFERENCES items(id));
CREATE TABLE IF NOT EXISTS dismissed_pairs (
  a TEXT NOT NULL, b TEXT NOT NULL, PRIMARY KEY (a, b));
CREATE TABLE IF NOT EXISTS games (
  store TEXT NOT NULL, store_id TEXT NOT NULL, title TEXT NOT NULL,
  normalized_title TEXT NOT NULL, imported_at TEXT NOT NULL,
  source_timestamp TEXT,
  PRIMARY KEY (store, store_id));
CREATE INDEX IF NOT EXISTS ix_games_normalized ON games(normalized_title);
CREATE TABLE IF NOT EXISTS game_imports (
  store TEXT PRIMARY KEY, imported_at TEXT NOT NULL,
  count INTEGER NOT NULL, source TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS source_quota (
  source TEXT PRIMARY KEY, hit_at TEXT NOT NULL, resets_at TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS source_failure (
  source TEXT NOT NULL, title TEXT NOT NULL,
  failures INTEGER NOT NULL,
  first_failed_at TEXT NOT NULL, last_failed_at TEXT NOT NULL,
  last_error TEXT NOT NULL,
  PRIMARY KEY (source, title));
CREATE TABLE IF NOT EXISTS harvest_run (
  started_at TEXT NOT NULL, source TEXT NOT NULL, ended_at TEXT NOT NULL,
  answered INTEGER, succeeded INTEGER NOT NULL,
  failed INTEGER NOT NULL, quota_died INTEGER NOT NULL,
  interrupted INTEGER NOT NULL DEFAULT 0,
  PRIMARY KEY (started_at, source));
CREATE TABLE IF NOT EXISTS harvest_open (started_at TEXT PRIMARY KEY);
"""
