import json
import threading
from datetime import datetime, timedelta, timezone
from unittest.mock import Mock
import requests
from humble_catalog import db, failures, harvest, runs
from humble_catalog.sources.base import CacheMiss, candidate

_mn = 0

def _seed(conn, name, typ):
    global _mn
    _mn += 1
    conn.execute("INSERT INTO items (machine_name, name, type) VALUES (?,?,?)",
                 (f"mn{_mn}", name, typ))
    conn.commit()

def test_worklist_covers_type_relevant_sources_only(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    _seed(conn, "Gray Waters", "ebook")     # -> hardcover, google_books, oreilly, open_library
    _seed(conn, "Shadow Hound", "comic")    # -> comicvine, google_books
    _seed(conn, "Night Signal", "audiobook")# -> audible, hardcover, google_books
    wl = harvest.build_worklist(conn)
    assert "Gray Waters" in wl["hardcover"]
    assert "Gray Waters" in wl["oreilly"]
    assert "Shadow Hound" in wl["comicvine"]
    assert "Shadow Hound" not in wl.get("oreilly", [])   # comics don't use oreilly
    assert "Night Signal" in wl["audible"]

def test_worklist_excludes_music_and_android(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    _seed(conn, "Neon Drift OST", "music")
    _seed(conn, "Cool Tower Defense", "android")
    wl = harvest.build_worklist(conn)
    assert all("Neon Drift OST" not in titles for titles in wl.values())
    assert all("Cool Tower Defense" not in titles for titles in wl.values())

def test_worklist_dedupes_titles_per_source(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    _seed(conn, "Gray Waters", "ebook")
    _seed(conn, "Gray Waters", "ebook")  # same cleaned title, two items
    wl = harvest.build_worklist(conn)
    assert wl["hardcover"].count("Gray Waters") == 1

def test_worklist_is_sorted_regardless_of_row_order(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    # Seeded deliberately out of alphabetical order: the guarantee is that
    # the list does not inherit the row order of an ORDER BY-less SELECT.
    _seed(conn, "Wings of Autumn Dusk (Book 1)", "ebook")
    _seed(conn, "Axebearer (Grim & Fell)", "ebook")
    _seed(conn, "Café of Broken Clocks", "ebook")
    wl = harvest.build_worklist(conn)
    # clean_title strips the parentheticals; the accent is not the deciding
    # character, so this title sorts at C rather than past z.
    assert wl["hardcover"] == ["Axebearer",
                               "Café of Broken Clocks",
                               "Wings of Autumn Dusk"]
    for titles in wl.values():
        assert titles == sorted(titles, key=lambda t: (t.casefold(), t))

def test_worklist_order_breaks_case_ties_by_content(tmp_path):
    """A case-only tie must be decided by the titles, not by row order.

    With key=str.casefold alone the two seedings below return different
    lists, because Python's stable sort falls back to the input order -
    which is the unordered SELECT this change exists to stop relying on.
    """
    def worklist(dbname, first, second):
        conn = db.connect(tmp_path / dbname)
        _seed(conn, first, "ebook")
        _seed(conn, second, "ebook")
        return harvest.build_worklist(conn)["hardcover"]
    # Distinct filenames on purpose: Windows paths are case-insensitive, so
    # naming these after the titles would collide on one file.
    forwards = worklist("one.db", "Gray Waters", "gray waters")
    backwards = worklist("two.db", "gray waters", "Gray Waters")
    assert forwards == backwards == ["Gray Waters", "gray waters"]

def _fake(cands=None):
    src = Mock()
    src.lookup.return_value = cands or []
    return src

def test_one_thread_per_source(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    for i in range(4):
        _seed(conn, f"Book {i}", "ebook")
    # Thread OBJECTS, not threading.get_ident(): an ident may be reused
    # once its thread exits, and run() starts the sources one after
    # another, so a fast source can finish before the next starts and hand
    # its ident on. On Linux that happens often enough to fail CI (2 == 4).
    # run() holds every Thread in a list until it joins them, so the
    # objects themselves stay distinct for the whole run.
    threads = {}  # source name -> set of Thread objects seen
    def make(name):
        s = Mock()
        def lookup(title):
            threads.setdefault(name, set()).add(threading.current_thread())
            return []
        s.lookup.side_effect = lookup
        return s
    sources = {n: make(n) for n in ("hardcover", "google_books",
                                    "oreilly", "open_library")}
    harvest.run(db_path=tmp_path / "t.db", sources=sources, _conn=conn)
    for name, seen in threads.items():
        assert len(seen) == 1, f"{name} used {len(seen)} threads"
    all_threads = [next(iter(s)) for s in threads.values()]
    assert len(set(all_threads)) == len(all_threads)  # distinct threads across sources
    assert threading.main_thread() not in all_threads

def test_one_failing_source_does_not_stop_others(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    _seed(conn, "Gray Waters", "ebook")
    boom = Mock(); boom.lookup.side_effect = RuntimeError("503")
    ok = _fake([candidate(source="google_books", title="Gray Waters")])
    incomplete = harvest.run(
        db_path=tmp_path / "t.db",
        sources={"hardcover": boom, "google_books": ok,
                 "oreilly": _fake(), "open_library": _fake()}, _conn=conn)
    ok.lookup.assert_called()          # sibling still ran
    assert "hardcover" in incomplete   # failing source reported

def _429():
    err = requests.HTTPError("429"); err.response = Mock(status_code=429)
    return err

RESET = datetime(2099, 1, 1, 8, 0, tzinfo=timezone.utc)

class _SpentQuota:
    """A source with a warm cache whose live quota is already used up.

    Cached titles are served whatever happens; anything else costs a live
    request, which 429s - unless the pool has switched the source offline,
    in which case it raises CacheMiss the way a real Source does.

    It declares a reset time as a real Source does. There is no getattr
    fallback in the pool, deliberately, so a double that 429s must.
    """
    def __init__(self, cached):
        self.cached, self.offline = set(cached), False
        self.calls, self.live = [], 0

    def quota_resets_at(self, now=None):
        return RESET

    def lookup(self, title):
        self.calls.append(title)
        if title in self.cached:
            return []
        if self.offline:
            raise CacheMiss(title)
        self.live += 1
        raise _429()

def test_429_stops_only_its_pool(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    for i in range(3):
        _seed(conn, f"Book {i}", "ebook")
    dead = _SpentQuota(cached=[])
    ok = _fake()
    incomplete = harvest.run(
        db_path=tmp_path / "t.db",
        sources={"hardcover": dead, "google_books": ok,
                 "oreilly": _fake(), "open_library": _fake()}, _conn=conn)
    assert dead.live == 1                     # one live attempt, then no more
    assert ok.lookup.call_count == 3          # sibling drained all titles
    assert "hardcover" in incomplete

def test_429_keeps_draining_the_titles_already_cached(tmp_path):
    # A dead quota kills the network, not the cache. The pool must keep
    # walking so titles fetched by an earlier run still count, or a source
    # whose first uncached title sits near the top of the list looks like
    # it never gets anywhere however often you rerun 'harvest'.
    conn = db.connect(tmp_path / "t.db")
    for i in range(5):
        _seed(conn, f"Book {i}", "ebook")
    titles = [f"Book {i}" for i in range(5)]
    src = _SpentQuota(cached=[t for t in titles if t != "Book 1"])
    incomplete = harvest.run(db_path=tmp_path / "t.db",
                             sources={"hardcover": src}, _conn=conn)
    assert src.calls == titles                # walked the whole list
    assert src.live == 1                      # but only one live attempt
    assert "hardcover" in incomplete
    row = conn.execute("SELECT done FROM run_status WHERE command='harvest'").fetchone()
    assert row["done"] == 4                   # the four cached ones, not the miss

def test_fully_cached_harvest_sends_nothing(tmp_path):
    # Resumability: with every query already in source_cache, a real source
    # returns from cache and never touches its http session.
    from urllib.parse import urlencode
    from humble_catalog.sources.google_books import GoogleBooks
    conn = db.connect(tmp_path / "t.db")
    _seed(conn, "Gray Waters", "ebook")
    http = Mock()
    src = GoogleBooks(conn, http=http, key="k")
    url = "https://www.googleapis.com/books/v1/volumes"
    # no "key": the credential is sent but deliberately not part of the key
    params = {"q": 'intitle:"Gray Waters"', "maxResults": 5}
    key = url + "?" + urlencode(sorted(params.items()))
    conn.execute("INSERT INTO source_cache (source, query, fetched_at, json) "
                 "VALUES (?,?,?,?)", ("google_books", key, "2026-01-01",
                                      json.dumps({"items": []})))
    conn.commit()
    harvest.run(db_path=tmp_path / "t.db",
                sources={"google_books": src}, _conn=conn)
    http.request.assert_not_called()

# --- quota records across runs -------------------------------------------

from humble_catalog import quota

def test_a_429_records_the_sources_own_reset_time(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    _seed(conn, "Gray Waters", "ebook")
    harvest.run(db_path=tmp_path / "t.db",
                sources={"hardcover": _SpentQuota(cached=[])}, _conn=conn)
    assert quota.blocked(conn, "hardcover") == RESET

def test_a_blocked_rerun_makes_no_live_attempt_but_still_counts_the_cache(tmp_path):
    # The point of the whole feature. Today's rerun spends one request to
    # rediscover a 429 yesterday already proved; it must spend none, while
    # the cached titles still tick so the progress number cannot go
    # backwards between runs.
    conn = db.connect(tmp_path / "t.db")
    for i in range(5):
        _seed(conn, f"Book {i}", "ebook")
    titles = [f"Book {i}" for i in range(5)]
    src = _SpentQuota(cached=[t for t in titles if t != "Book 1"])
    quota.record(conn, "hardcover", datetime.now(timezone.utc) + timedelta(hours=6))
    incomplete = harvest.run(db_path=tmp_path / "t.db",
                             sources={"hardcover": src}, _conn=conn)
    assert src.live == 0                      # was 1 before this feature
    assert src.calls == titles                # still walked the whole list
    assert "hardcover" in incomplete
    row = conn.execute(
        "SELECT done FROM run_status WHERE command='harvest'").fetchone()
    assert row["done"] == 4                   # the four cached ones

def test_a_blocked_run_reports_the_source_as_paused(tmp_path, capsys):
    conn = db.connect(tmp_path / "t.db")
    _seed(conn, "Gray Waters", "ebook")
    quota.record(conn, "hardcover", datetime.now(timezone.utc) + timedelta(hours=6))
    harvest.run(db_path=tmp_path / "t.db",
                sources={"hardcover": _SpentQuota(cached=[])}, _conn=conn)
    out = capsys.readouterr().out
    assert "hardcover is out of quota until" in out
    assert "rerun 'harvest' to resume" not in out   # wrong advice for this case

def test_a_fresh_429_also_reports_as_paused_not_merely_incomplete(tmp_path, capsys):
    # The two ways into the same condition must agree.
    conn = db.connect(tmp_path / "t.db")
    _seed(conn, "Gray Waters", "ebook")
    harvest.run(db_path=tmp_path / "t.db",
                sources={"hardcover": _SpentQuota(cached=[])}, _conn=conn)
    assert "hardcover is out of quota until" in capsys.readouterr().out

def test_an_expired_record_is_ignored(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    _seed(conn, "Gray Waters", "ebook")
    quota.record(conn, "hardcover", datetime.now(timezone.utc) - timedelta(minutes=1))
    src = _SpentQuota(cached=[])
    harvest.run(db_path=tmp_path / "t.db", sources={"hardcover": src}, _conn=conn)
    assert src.live == 1                      # went live again

def test_ignore_quota_overrides_a_live_record_without_deleting_it(tmp_path):
    # The escape hatch for a wrong guess - a rotated-in paid key, or a
    # limit that was per-minute. It asserts nothing about the future, so
    # the record stays: a genuine 429 will simply rewrite it.
    conn = db.connect(tmp_path / "t.db")
    _seed(conn, "Gray Waters", "ebook")
    quota.record(conn, "hardcover", datetime.now(timezone.utc) + timedelta(hours=6))
    src = _SpentQuota(cached=[])
    harvest.run(db_path=tmp_path / "t.db", sources={"hardcover": src},
                _conn=conn, ignore_quota=True)
    assert src.live == 1
    assert conn.execute("SELECT COUNT(*) FROM source_quota").fetchone()[0] == 1

def _rows(conn):
    return conn.execute(
        "SELECT * FROM source_failure ORDER BY source, title").fetchall()

def test_a_failed_title_is_recorded(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    _seed(conn, "Gray Waters", "ebook")
    boom = Mock(); boom.lookup.side_effect = RuntimeError("503 backendFailed")
    harvest.run(db_path=tmp_path / "t.db",
                sources={"hardcover": boom}, _conn=conn)
    rows = _rows(conn)
    assert len(rows) == 1
    assert rows[0]["source"] == "hardcover"
    assert rows[0]["title"] == "Gray Waters"
    assert rows[0]["failures"] == 1
    assert "503 backendFailed" in rows[0]["last_error"]

def test_the_same_title_failing_again_counts_the_second_run(tmp_path):
    # The property the whole feature exists to produce: because the pool
    # visits a title once per run, the counter counts runs. If anyone
    # reintroduces per-run retries this turns into "attempts" and lies.
    conn = db.connect(tmp_path / "t.db")
    _seed(conn, "Gray Waters", "ebook")
    boom = Mock(); boom.lookup.side_effect = RuntimeError("503 backendFailed")
    for _ in range(2):
        harvest.run(db_path=tmp_path / "t.db",
                    sources={"hardcover": boom}, _conn=conn)
    assert _rows(conn)[0]["failures"] == 2

def test_a_rate_limit_is_not_recorded_as_a_title_failure(tmp_path):
    # A 429 is a fact about the quota, not about the title, and
    # source_quota already holds it. Both errors arrive at the same
    # `except`, so this pins the branch that keeps them apart.
    conn = db.connect(tmp_path / "t.db")
    _seed(conn, "Gray Waters", "ebook")
    boom = Mock(); boom.lookup.side_effect = _429()
    boom.quota_resets_at.return_value = RESET
    harvest.run(db_path=tmp_path / "t.db",
                sources={"hardcover": boom}, _conn=conn)
    assert _rows(conn) == []
    assert conn.execute(
        "SELECT COUNT(*) FROM source_quota").fetchone()[0] == 1

def test_a_cache_miss_records_nothing(tmp_path):
    # An offline source declining to fetch is not a failure.
    conn = db.connect(tmp_path / "t.db")
    _seed(conn, "Gray Waters", "ebook")
    miss = Mock(); miss.lookup.side_effect = CacheMiss("x")
    harvest.run(db_path=tmp_path / "t.db",
                sources={"hardcover": miss}, _conn=conn)
    assert _rows(conn) == []

def test_a_recorded_error_never_contains_the_api_key(tmp_path, capsys):
    conn = db.connect(tmp_path / "t.db")
    _seed(conn, "Gray Waters", "ebook")
    boom = Mock(); boom.lookup.side_effect = RuntimeError(
        "503 Server Error for url: https://api.example/v1?q=x&key=SECRETKEY")
    harvest.run(db_path=tmp_path / "t.db",
                sources={"hardcover": boom}, _conn=conn)
    assert "SECRETKEY" not in _rows(conn)[0]["last_error"]
    assert "SECRETKEY" not in capsys.readouterr().out

def test_the_summary_lists_repeat_offenders(tmp_path, capsys):
    conn = db.connect(tmp_path / "t.db")
    _seed(conn, "Gray Waters", "ebook")
    boom = Mock(); boom.lookup.side_effect = RuntimeError("503 backendFailed")
    for _ in range(2):
        harvest.run(db_path=tmp_path / "t.db",
                    sources={"hardcover": boom}, _conn=conn)
    out = capsys.readouterr().out
    assert "Repeat failures" in out
    assert "2x" in out
    assert "Gray Waters" in out

def test_a_single_failure_is_not_called_a_repeat(tmp_path, capsys):
    # One failure is noise; the block would cry wolf on every flaky run.
    conn = db.connect(tmp_path / "t.db")
    _seed(conn, "Gray Waters", "ebook")
    boom = Mock(); boom.lookup.side_effect = RuntimeError("503 backendFailed")
    harvest.run(db_path=tmp_path / "t.db",
                sources={"hardcover": boom}, _conn=conn)
    assert "Repeat failures" not in capsys.readouterr().out

def test_a_clean_run_says_nothing_about_failures(tmp_path, capsys):
    conn = db.connect(tmp_path / "t.db")
    _seed(conn, "Gray Waters", "ebook")
    harvest.run(db_path=tmp_path / "t.db",
                sources={"hardcover": _fake()}, _conn=conn)
    assert "Repeat failures" not in capsys.readouterr().out

def test_report_failures_prints_the_rows_without_harvesting(tmp_path, capsys):
    conn = db.connect(tmp_path / "t.db")
    _seed(conn, "Gray Waters", "ebook")     # an item that would be harvested
    failures.record(conn, "google_books", "Shadow Hound Vol. 1-6",
                    "503 Server Error for url: https://x/?q=a")
    failures.record(conn, "google_books", "Shadow Hound Vol. 1-6",
                    "503 Server Error for url: https://x/?q=a")
    failures.record(conn, "comicvine", "Moonfall Vol. 1-3",
                    "503 Server Error for url: https://x/?q=b")
    harvest.report_failures(_conn=conn)
    out = capsys.readouterr().out
    assert "Shadow Hound Vol. 1-6" in out
    assert "Moonfall Vol. 1-3" in out
    assert "2  " in out                       # the run count
    # Two rows, two different URLs, one kind. The tally counts *titles*
    # hit by an error, not failure events - which is the number that says
    # how widespread a given error is.
    assert "2x  503 Server Error" in out

def test_report_failures_on_an_empty_table_says_so(tmp_path, capsys):
    conn = db.connect(tmp_path / "t.db")
    harvest.report_failures(_conn=conn)
    assert "No source failures recorded" in capsys.readouterr().out

def _caching(conn, source, ok_title):
    """A source that caches a row for one title and fails for any other.

    A real Source writes source_cache on a live fetch, which is what
    `succeeded` counts; a bare Mock would never write one, so the count
    would be untestable.
    """
    def lookup(title):
        if title != ok_title:
            raise RuntimeError("503 backendFailed")
        conn.execute(
            "INSERT OR REPLACE INTO source_cache "
            "(source, query, fetched_at, json) VALUES (?,?,?,?)",
            (source, title, datetime.now(timezone.utc).isoformat(), "{}"))
        conn.commit()
        return []
    src = Mock(); src.lookup.side_effect = lookup
    return src

def _run_rows(conn):
    return conn.execute("SELECT * FROM harvest_run ORDER BY source").fetchall()

def test_a_run_records_its_successes_and_failures(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    _seed(conn, "Gray Waters", "ebook")
    _seed(conn, "Learn C#", "ebook")
    harvest.run(db_path=tmp_path / "t.db",
                sources={"hardcover": _caching(conn, "hardcover", "Gray Waters")},
                _conn=conn)
    rows = _run_rows(conn)
    assert len(rows) == 1
    assert rows[0]["source"] == "hardcover"
    assert rows[0]["answered"] == 1      # only the cached title ticked
    assert rows[0]["succeeded"] == 1
    assert rows[0]["failed"] == 1
    assert rows[0]["quota_died"] == 0
    assert rows[0]["ended_at"] >= rows[0]["started_at"]

def test_a_run_that_exhausts_the_budget_is_marked(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    _seed(conn, "Gray Waters", "ebook")
    boom = Mock(); boom.lookup.side_effect = _429()
    boom.quota_resets_at.return_value = RESET
    harvest.run(db_path=tmp_path / "t.db",
                sources={"hardcover": boom}, _conn=conn)
    assert _run_rows(conn)[0]["quota_died"] == 1

def test_a_source_already_out_of_quota_is_not_marked_as_dying_here(tmp_path):
    # paused conflates these two; a measured rate must not.
    conn = db.connect(tmp_path / "t.db")
    _seed(conn, "Gray Waters", "ebook")
    conn.execute("INSERT INTO source_quota (source, hit_at, resets_at) "
                 "VALUES (?,?,?)",
                 ("hardcover", "2020-01-01T00:00:00+00:00", RESET.isoformat()))
    conn.commit()
    miss = Mock(); miss.lookup.side_effect = CacheMiss("x")
    harvest.run(db_path=tmp_path / "t.db",
                sources={"hardcover": miss}, _conn=conn)
    assert _run_rows(conn)[0]["quota_died"] == 0

def test_report_runs_shows_the_failure_rate(tmp_path, capsys):
    conn = db.connect(tmp_path / "t.db")
    runs.record(conn, "2026-07-30T21:25:00+00:00", "2026-07-30T22:04:00+00:00",
                {"google_books": (1718, 573, 427, True)})
    harvest.report_runs(_conn=conn)
    out = capsys.readouterr().out
    assert "google_books" in out
    assert "2026-07-30 21:25" in out
    assert "43%" in out            # 427 / (573 + 427)
    assert "spent" in out

def test_the_rate_column_is_blank_without_live_attempts(tmp_path, capsys):
    # A source served entirely from cache has no rate; 0% would read as
    # "never fails".
    conn = db.connect(tmp_path / "t.db")
    runs.record(conn, "2026-07-30T21:25:00+00:00", "2026-07-30T21:26:00+00:00",
                {"oreilly": (1214, 0, 0, False)})
    harvest.report_runs(_conn=conn)
    out = capsys.readouterr().out
    assert "0%" not in out
    assert "-" in out

def test_report_runs_on_an_empty_table_says_so(tmp_path, capsys):
    conn = db.connect(tmp_path / "t.db")
    harvest.report_runs(_conn=conn)
    assert "No harvest runs recorded" in capsys.readouterr().out

def test_forget_runs_empties_the_history(tmp_path, capsys):
    conn = db.connect(tmp_path / "t.db")
    runs.record(conn, "2026-07-30T21:25:00+00:00", "2026-07-30T22:04:00+00:00",
                {"google_books": (1, 1, 0, False)})
    harvest.forget_runs(_conn=conn)
    assert "Forgot 1 recorded run." in capsys.readouterr().out
    assert runs.history(conn) == []

# An interrupted run: a marker left open, run_status's window, and the
# rows the run wrote before it died. Recovery happens when the next
# harvest starts.
DIED_START = "2026-09-16T20:53:00+00:00"
DIED_LAST = "2026-09-16T21:04:00+00:00"

def _died(conn, progress_started=DIED_START.replace(":00+", ":01+")):
    runs.open_run(conn, DIED_START)
    conn.execute("INSERT OR REPLACE INTO run_status (command, phase, done, "
                 "total, current, started_at, updated_at) "
                 "VALUES ('harvest','Source',5,9,NULL,?,?)",
                 (progress_started, DIED_LAST))
    for i, at in enumerate(("2026-09-16T20:54:00+00:00",
                            "2026-09-16T20:58:00+00:00",
                            # the viewer's enrich, after the run died
                            "2026-09-17T08:00:00+00:00")):
        conn.execute("INSERT INTO source_cache (source, query, fetched_at, "
                     "json) VALUES ('google_books', ?, ?, '{}')", (f"q{i}", at))
    for i in range(3):
        conn.execute("INSERT INTO source_failure (source, title, failures, "
                     "first_failed_at, last_failed_at, last_error) "
                     "VALUES ('google_books', ?, 1, ?, ?, '503')",
                     (f"t{i}", "2026-09-16T20:55:00+00:00",
                      "2026-09-16T20:55:00+00:00"))
    conn.commit()

def test_the_next_harvest_records_an_interrupted_run(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    _died(conn)
    harvest.run(db_path=tmp_path / "t.db", sources={}, _conn=conn)
    rows = [r for r in runs.history(conn) if r["started_at"] == DIED_START]
    assert len(rows) == 1                  # only the source that did anything
    r = rows[0]
    assert r["source"] == "google_books"
    assert (r["succeeded"], r["failed"]) == (2, 3)   # not the 09-17 write
    assert r["answered"] is None
    assert r["interrupted"] == 1
    assert r["ended_at"] == DIED_LAST
    assert runs.open_runs(conn) == []

def test_a_run_that_died_before_its_progress_began_records_nothing(tmp_path):
    # run_status still holds an OLDER harvest, so there is no window to
    # count in, and nothing the dead run could have fetched.
    conn = db.connect(tmp_path / "t.db")
    _died(conn, progress_started="2026-09-01T10:00:00+00:00")
    harvest.run(db_path=tmp_path / "t.db", sources={}, _conn=conn)
    assert [r for r in runs.history(conn) if r["started_at"] == DIED_START] == []
    assert runs.open_runs(conn) == []

def test_a_finished_run_leaves_no_open_marker(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    _seed(conn, "Gray Waters", "ebook")
    harvest.run(db_path=tmp_path / "t.db",
                sources={"hardcover": _caching(conn, "hardcover", "Gray Waters")},
                _conn=conn)
    assert runs.open_runs(conn) == []
    assert _run_rows(conn)[0]["interrupted"] == 0

def test_report_runs_marks_an_interrupted_row(tmp_path, capsys):
    conn = db.connect(tmp_path / "t.db")
    runs.record(conn, DIED_START, DIED_LAST,
                {"google_books": (None, 30, 95, False)}, interrupted=True)
    harvest.report_runs(_conn=conn)
    line = [l for l in capsys.readouterr().out.splitlines()
            if "google_books" in l][0]
    assert "?" in line                 # answered is unknown, not zero
    assert "76%" in line
    assert "interrupted" in line

def test_report_runs_mentions_a_run_with_no_tally_yet(tmp_path, capsys):
    # Read-only: it names the open run but does not record it, because it
    # cannot tell a dead run from one still going in another window.
    conn = db.connect(tmp_path / "t.db")
    runs.open_run(conn, DIED_START)
    harvest.report_runs(_conn=conn)
    out = capsys.readouterr().out
    assert "2026-09-16 20:53" in out
    assert "next harvest" in out
    assert runs.open_runs(conn) == [DIED_START]

def test_a_later_run_s_progress_is_not_taken_as_the_dead_run_s_window(tmp_path):
    # Two harvests overlapped and the later one replaced run_status. Its
    # window would hand the dead run the later run's rows, so the dead
    # run is dropped rather than counted wrongly.
    conn = db.connect(tmp_path / "t.db")
    _died(conn, progress_started="2026-09-16T21:30:01+00:00")
    runs.record(conn, "2026-09-16T21:30:00+00:00", "2026-09-16T21:40:00+00:00",
                {"hardcover": (1, 0, 0, False)})
    harvest.run(db_path=tmp_path / "t.db", sources={}, _conn=conn)
    assert [r for r in runs.history(conn) if r["started_at"] == DIED_START] == []
    assert runs.open_runs(conn) == []

def test_recovery_counts_writes_made_after_the_last_progress_flush(tmp_path):
    # run_status is flushed at most every FLUSH_EVERY seconds, so a run
    # killed at a terminal may have written rows after its last updated_at.
    from humble_catalog.progress import FLUSH_EVERY
    conn = db.connect(tmp_path / "t.db")
    _died(conn)
    late = (datetime.fromisoformat(DIED_LAST)
            + timedelta(seconds=FLUSH_EVERY / 2)).isoformat()
    conn.execute("INSERT INTO source_cache (source, query, fetched_at, json) "
                 "VALUES ('google_books', 'late', ?, '{}')", (late,))
    conn.commit()
    harvest.run(db_path=tmp_path / "t.db", sources={}, _conn=conn)
    r = [r for r in runs.history(conn) if r["started_at"] == DIED_START][0]
    assert r["succeeded"] == 3


def test_a_video_is_looked_up_in_no_book_source(tmp_path):
    conn = db.connect(tmp_path / "t.db")
    _seed(conn, "Tidewright", "video")
    assert not any(harvest.build_worklist(conn).values())
    conn.close()
