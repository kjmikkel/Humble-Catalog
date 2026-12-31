"""Behavioural tests for the viewer's JavaScript.

These run the real functions from app.js (see js_harness.py). They exist
because the text assertions in test_webapp.py cannot catch a renderer
that throws -- which is how the whole page once went blank.
"""
import json
import re
from pathlib import Path

import pytest

from humble_catalog import export, stats
from tests.js_harness import VIEWER_JS as _STATIC_JS, eval_js, eval_js_error


def _item(**overrides):
    """A catalog item as /api/items serves it, with fields overridable."""
    item = {
        "id": 1, "name": "The Quiet Harbor: A Novel", "type": "ebook",
        "publisher": "Example Press", "cover_path": None, "my_rating": 4,
        "genre": ["Fantasy"], "series": None, "series_number": None,
        "authors": ["Sam Coder"], "narrator": [], "illustrator": [],
        "external_rating": None, "rating_source": None, "status": "matched",
        "source_url": None, "edited": False, "re_enriched": False,
        "override": False, "bundles": [], "formats": [],
        "user_tags": [], "user_comment": None, "read_status": "unread",
    }
    item.update(overrides)
    return item


def test_tag_badges_survives_a_missing_array():
    # an older server, or any partial payload, omits the field entirely
    assert eval_js_error("app.tagBadges(undefined)") is None
    assert eval_js("app.tagBadges(undefined)") == ""
    assert eval_js("app.tagBadges(null)") == ""


def test_person_survives_a_missing_name_field():
    # same shape of bug as tagBadges, one function along: person() reads
    # .length off narrator before anything has checked it exists
    item = json.dumps(_item(narrator=None, illustrator=None))
    assert eval_js_error(f"app.person({item})") is None
    assert eval_js(f"app.person({item})") == []


def test_person_still_prefers_narrator_then_illustrator():
    narrated = json.dumps(_item(narrator=["Sam Reader"], illustrator=["Ann Art"]))
    drawn = json.dumps(_item(narrator=[], illustrator=["Ann Art"]))
    assert eval_js(f"app.person({narrated})") == ["Sam Reader"]
    assert eval_js(f"app.person({drawn})") == ["Ann Art"]


def test_load_renders_every_panel_even_when_one_renderer_throws():
    # bundles is deliberately absent, so render() throws deep inside the
    # row template. The review, duplicates and genre panels are unrelated
    # to that failure and must still be rendered.
    broken = json.dumps([_item(bundles=None)])
    result = eval_js(
        """(async () => {
             dom.reset();
             app.setFetch((url) => Promise.resolve({json: () => Promise.resolve(
               url === "/api/items"      ? {items: %s} :
               url === "/api/review"     ? {items: []} :
               url === "/api/duplicates" ? {groups: []} :
               url === "/api/stats"      ? {total: 1, sections: []} : {})}));
             let threw = null;
             try { await app.load(); } catch (e) { threw = e.message; }
             return {threw, wrote: Object.keys(dom.writes).sort()};
           })()""" % broken)
    # load() itself must not propagate the failure...
    assert result["threw"] is None
    # ...and the panels a broken row cannot affect must still be written
    assert "#dupes-panel" in result["wrote"]
    assert "#stats-panel" in result["wrote"]


def test_load_survives_a_duplicates_payload_without_groups():
    # loadDupes assigned the payload field straight into dupeGroups, so a
    # response without `groups` replaced the safe [] with undefined. The
    # throw inside renderDupes() is contained by load()'s loop -- but the
    # badge arithmetic after the loop is not, and it reads dupeGroups
    # too, so load() threw anyway from wherever it had been called.
    # loadKeys already had the answer: `data.rows || []`.
    result = eval_js(
        """(async () => {
             app.setFetch((url) => Promise.resolve({json: () => Promise.resolve(
               url === "/api/items"      ? {items: []} :
               url === "/api/review"     ? {items: []} :
               url === "/api/duplicates" ? {} :
               url === "/api/stats"      ? {total: 0, sections: []} : {})}));
             let threw = null;
             try { await app.load(); } catch (e) { threw = e.message; }
             return {threw, maintenance: app.getPending().maintenance};
           })()""")
    assert result["threw"] is None
    # and the badge is a number rather than NaN or a crash
    assert result["maintenance"] == 0


def test_review_panel_collapses_with_a_count_summary():
    # The panel body must be a <details> so it collapses, and the summary
    # must carry the count so a collapsed panel still signals pending work.
    review = json.dumps([
        {"id": 1, "name": "The Quiet Harbor: A Novel", "type": "ebook",
         "status": "low_confidence", "cover_path": None, "candidates": []}])
    html = eval_js(
        """(async () => {
             dom.reset();
             app.setFetch((url) => Promise.resolve({json: () => Promise.resolve(
               url === "/api/review" ? {items: %s} : {items: []})}));
             await app.loadReview();
             return dom.writes["#review-panel"];
           })()""" % review)
    assert "<details" in html
    assert "<summary" in html
    assert "1 item" in html


def _matches(comment, query, **extra):
    """Does an item with this note pass the filters when Notes is set?"""
    item = json.dumps(_item(user_comment=comment, **extra))
    return eval_js(
        """(() => {
             for (const f of Object.values(app.chipFilters)) {
               f.chips = []; f.text = "";
             }
             app.chipFilters.user_comment.text = %s;
             return app.passesChipFilters(%s);
           })()""" % (json.dumps(query), item))


def test_notes_filter_matches_a_substring_of_the_note():
    assert _matches("Gift from Sam.", "gift") is True
    assert _matches("Gift from Sam.", "borrowed") is False


def test_notes_filter_ignores_the_note_s_case():
    # The matcher lowercases the note but not the query: both places that
    # write f.text lowercase it first, so by the time it arrives here it is
    # already lowercase. Passing "REREAD" would test a state the UI cannot
    # produce, so the case difference belongs on the note side.
    assert _matches("REREAD Before The Sequel.", "reread") is True
    assert _matches("Reread before the sequel.", "sequel") is True


def test_notes_filter_never_matches_an_item_without_a_note():
    assert _matches(None, "gift") is False
    assert _matches("", "gift") is False


def test_notes_filter_empty_query_matches_everything():
    # including items that have no note at all
    assert _matches(None, "") is True
    assert _matches("Gift from Sam.", "") is True


def test_notes_filter_ands_with_a_user_tag_chip():
    item = json.dumps(_item(user_comment="Gift from Sam.",
                            user_tags=["to reread"]))
    result = eval_js(
        """(() => {
             for (const f of Object.values(app.chipFilters)) {
               f.chips = []; f.text = "";
             }
             app.chipFilters.user_comment.text = "gift";
             const item = %s;
             const before = app.passesChipFilters(item);
             app.chipFilters.user_tags.chips = ["lent out"];
             return {before, afterNonMatchingChip: app.passesChipFilters(item)};
           })()""" % item)
    assert result["before"] is True
    # a non-matching tag chip must exclude the row: fields AND together
    assert result["afterNonMatchingChip"] is False


def _sorted_names(catalog, key, asc=True):
    """Names in the order visible() yields for the given sort."""
    return eval_js(
        """(() => {
             app.setItems(%s);
             for (const f of Object.values(app.chipFilters)) {
               f.chips = []; f.text = "";
             }
             app.setSort(%s, %s);
             return app.visible().map(i => i.name);
           })()""" % (json.dumps(catalog), json.dumps(key),
                      "true" if asc else "false"))


def test_sort_by_bundle_uses_the_bundle_name_not_the_object():
    # item.bundle does not exist; sorting must derive the name from bundles[].
    catalog = [
        {**_item(id=1, name="Beta"), "bundles": [{"name": "Zephyr Bundle", "url": ""}]},
        {**_item(id=2, name="Alpha"), "bundles": [{"name": "Alpine Bundle", "url": ""}]},
    ]
    assert _sorted_names(catalog, "bundle", asc=True) == ["Alpha", "Beta"]
    assert _sorted_names(catalog, "bundle", asc=False) == ["Beta", "Alpha"]


def test_status_sort_follows_the_reading_lifecycle_not_the_alphabet():
    # Alphabetical would be dnf < read < reading < unread < want_to_read;
    # lifecycle order is want_to_read < unread < reading < read < dnf.
    catalog = [
        _item(id=1, name="All Systems Red", read_status="dnf"),
        _item(id=2, name="Unrelated Book", read_status="want_to_read"),
        _item(id=3, name="The Quiet Harbor: A Novel", read_status="reading"),
        _item(id=4, name="Cafe of Broken Clocks", read_status="unread"),
        _item(id=5, name="Wings of Autumn Dusk (Book 1)", read_status="read"),
    ]
    assert _sorted_names(catalog, "read_status", asc=True) == [
        "Unrelated Book",                 # want_to_read
        "Cafe of Broken Clocks",          # unread
        "The Quiet Harbor: A Novel",      # reading
        "Wings of Autumn Dusk (Book 1)",  # read
        "All Systems Red",                # dnf
    ]


def test_sort_by_narrator_follows_the_column_including_illustrator():
    # The column shows narrator‖illustrator; a comic with only an illustrator
    # must still sort under that name, not fall through to empty.
    catalog = [
        {**_item(id=1, name="Narrated"), "narrator": ["Sam Reader"], "illustrator": []},
        {**_item(id=2, name="Drawn", type="comic"), "narrator": [], "illustrator": ["Ann Art"]},
    ]
    # "Ann Art" < "Sam Reader", so the illustrator-only comic sorts first.
    assert _sorted_names(catalog, "narrator", asc=True) == ["Drawn", "Narrated"]


def _bulk_state(n_items, filter_text):
    """shownRows() with n_items in the catalog and an optional note filter."""
    catalog = json.dumps([
        _item(id=i, name=f"Item {i}", user_comment="keep" if i == 1 else None)
        for i in range(1, n_items + 1)])
    return eval_js(
        """(() => {
             app.setItems(%s);
             for (const f of Object.values(app.chipFilters)) {
               f.chips = []; f.text = "";
             }
             app.chipFilters.user_comment.text = %s;
             return app.shownRows();
           })()""" % (catalog, json.dumps(filter_text)))


def test_bulk_target_is_everything_when_unfiltered():
    state = _bulk_state(3, "")
    assert state["count"] == 3
    assert state["ids"] == [1, 2, 3]
    # not narrowed: removal must stay unavailable
    assert state["filtered"] is False


def test_bulk_target_follows_the_filter():
    state = _bulk_state(3, "keep")
    assert state["count"] == 1
    assert state["ids"] == [1]
    assert state["filtered"] is True


def test_bulk_target_is_empty_when_nothing_matches():
    state = _bulk_state(3, "nothing matches this")
    assert state["count"] == 0
    assert state["ids"] == []
    assert state["filtered"] is True


def test_search_now_finds_a_title_with_the_words_in_the_wrong_order():
    items = json.dumps([_item(id=1, name="The Quiet Harbor: A Novel")])
    found = eval_js(
        f"""(() => {{
              app.setItems({items});
              app.setSearch("harbor quiet");
              return app.visible().map(i => i.id);
            }})()""")
    assert found == [1]


def test_search_still_rejects_an_unrelated_query():
    items = json.dumps([_item(id=1, name="The Quiet Harbor: A Novel")])
    found = eval_js(
        f"""(() => {{
              app.setItems({items});
              app.setSearch("axebearer");
              return app.visible().map(i => i.id);
            }})()""")
    assert found == []


def test_an_empty_search_records_no_match_spans():
    items = json.dumps([_item(id=1, name="The Quiet Harbor: A Novel")])
    spans = eval_js(
        f"""(() => {{
              app.setItems({items});
              app.setSearch("");
              app.visible();
              return app.getMatchSpans().size;
            }})()""")
    assert spans == 0


def test_search_does_not_reach_into_notes_or_other_fields():
    # v1.12 narrowed the box to names; fuzzy matching must not widen it.
    # The comment is a verbatim match for the query and the name is not.
    items = json.dumps([_item(id=1, name="The Quiet Harbor: A Novel",
                              user_comment="lent to Sam Reader")])
    found = eval_js(
        f"""(() => {{
              app.setItems({items});
              app.setSearch("lent to Sam Reader");
              return app.visible().map(i => i.id);
            }})()""")
    assert found == []


def test_relevance_puts_the_exact_match_above_the_fuzzy_one():
    # sorted by name, "A Quiet Life in Harbors" would come first; by
    # relevance the verbatim match must win
    items = json.dumps([
        _item(id=1, name="A Quiet Life in Harbors"),
        _item(id=2, name="The Quiet Harbor: A Novel"),
    ])
    order = eval_js(
        f"""(() => {{
              app.setItems({items});
              app.setSort("name", true);
              app.setRelevance(true);
              app.setSearch("quiet harbor");
              return app.visible().map(i => i.id);
            }})()""")
    assert order == [2, 1]


def test_a_column_sort_overrides_relevance():
    items = json.dumps([
        _item(id=1, name="A Quiet Life in Harbors"),
        _item(id=2, name="The Quiet Harbor: A Novel"),
    ])
    order = eval_js(
        f"""(() => {{
              app.setItems({items});
              app.setSort("name", true);
              app.setRelevance(false);
              app.setSearch("quiet harbor");
              return app.visible().map(i => i.id);
            }})()""")
    assert order == [1, 2]


def test_an_empty_query_leaves_the_column_sort_alone():
    items = json.dumps([
        _item(id=2, name="The Quiet Harbor: A Novel"),
        _item(id=1, name="A Quiet Life in Harbors"),
    ])
    order = eval_js(
        f"""(() => {{
              app.setItems({items});
              app.setSort("name", true);
              app.setRelevance(true);
              app.setSearch("");
              return app.visible().map(i => i.id);
            }})()""")
    assert order == [1, 2]


def test_highlight_wraps_only_the_matched_range():
    assert eval_js('app.highlight("The Quiet Harbor", [[4, 9]])') \
        == "The <mark>Quiet</mark> Harbor"


def test_highlight_without_spans_is_plain_escaping():
    assert eval_js('app.highlight("Tom & Jerry <b>", [])') \
        == eval_js('app.esc("Tom & Jerry <b>")')
    assert eval_js('app.highlight("Tom & Jerry <b>", null)') \
        == eval_js('app.esc("Tom & Jerry <b>")')


def test_highlight_escapes_around_and_inside_a_mark():
    # the tempting implementation escapes first and matches second, which
    # displaces every span past an "&" and can split an entity in half
    assert eval_js('app.highlight("A & B <i>", [[4, 5]])') \
        == "A &amp; <mark>B</mark> &lt;i&gt;"


def test_highlight_ignores_a_span_that_overlaps_the_previous_one():
    assert eval_js('app.highlight("abcdef", [[0, 3], [1, 4]])') \
        == "<mark>abc</mark>def"


def _flagged(catalog, flag):
    """The ids visible() yields under the given #f-flag value."""
    return eval_js(
        """(() => {
             app.setItems(%s);
             app.setFlag(%s);
             return app.visible().map(i => i.id);
           })()""" % (json.dumps(catalog), json.dumps(flag)))


def test_no_flag_shows_annotated_and_un_annotated_items_alike():
    # the baseline the two flags narrow: neither reorders or drops rows
    catalog = [_item(id=1, name="The Quiet Harbor: A Novel",
                     user_comment="lent to Sam Reader", user_tags=["lent out"]),
               _item(id=2, name="Unrelated Book")]
    assert _flagged(catalog, "") == [1, 2]


def test_has_notes_keeps_only_the_commented_item():
    catalog = [_item(id=1, name="The Quiet Harbor: A Novel",
                     user_comment="lent to Sam Reader"),
               _item(id=2, name="Unrelated Book", user_comment=None)]
    assert _flagged(catalog, "notes") == [1]


def test_a_whitespace_only_comment_is_not_a_note():
    # saving an empty box can leave "" or "   " behind; neither is a note
    catalog = [_item(id=1, name="The Quiet Harbor: A Novel", user_comment="   "),
               _item(id=2, name="Unrelated Book", user_comment="")]
    assert _flagged(catalog, "notes") == []


def test_has_my_tags_keeps_only_the_tagged_item():
    catalog = [_item(id=1, name="The Quiet Harbor: A Novel", user_tags=["lent out"]),
               _item(id=2, name="Unrelated Book", user_tags=[])]
    assert _flagged(catalog, "mytags") == [1]


def test_no_cover_flag_keeps_only_the_coverless_item():
    catalog = [_item(id=1, cover_path=None),
               _item(id=2, cover_path="covers/2.jpg")]
    assert _flagged(catalog, "nocover") == [1]


def test_no_cover_flag_treats_an_empty_string_as_missing():
    catalog = [_item(id=1, cover_path=""),
               _item(id=2, cover_path="covers/2.jpg")]
    assert _flagged(catalog, "nocover") == [1]


def test_no_source_url_flag_keeps_only_the_linkless_item():
    catalog = [_item(id=1, source_url=None),
               _item(id=2, source_url="http://example.test/2")]
    assert _flagged(catalog, "nourl") == [1]


def test_the_annotation_flags_survive_a_missing_field():
    # same shape of bug as tagBadges: an older server omits the field, and
    # reading .length or .trim() off undefined blanks the whole page
    catalog = [_item(id=1, name="Unrelated Book")]
    del catalog[0]["user_tags"]
    del catalog[0]["user_comment"]
    assert _flagged(catalog, "notes") == []
    assert _flagged(catalog, "mytags") == []


def _rendered(item):
    """The table body app.js renders for a single item."""
    return eval_js(
        """(() => {
             dom.reset();
             app.setItems([%s]);
             for (const f of Object.values(app.chipFilters)) {
               f.chips = []; f.text = "";
             }
             app.setFlag("");
             app.render();
             return dom.writes["#catalog tbody"];
           })()""" % json.dumps(item))


def test_override_filter_keeps_only_queued_rows():
    queued = json.dumps(_item(id=1, edited=True, override=True))
    plain = json.dumps(_item(id=2, edited=True, override=False))
    assert eval_js(
        """(() => {
             app.setItems([%s, %s]);
             for (const f of Object.values(app.chipFilters)) {
               f.chips = []; f.text = "";
             }
             app.setFlag("override");
             return app.visible().map(i => i.id);
           })()""" % (queued, plain)) == [1]


def test_queued_row_renders_its_badge():
    assert "re-enrich queued" in _rendered(_item(edited=True, override=True))


def test_a_table_tag_carries_its_full_name_for_when_it_is_cut():
    # The Library's columns are fixed-width now (#46), so a long bundle or
    # author name is cut with an ellipsis; the title is where the rest of
    # it is read.
    html = _rendered(_item(
        authors=["Sam Coder"],
        bundles=[{"name": "Example Press Omnibus Bundle",
                  "url": "https://example.invalid/b1"}]))
    assert '<span class="tag" title="Sam Coder">Sam Coder</span>' in html
    assert 'title="Example Press Omnibus Bundle"' in html


def test_a_bundle_cell_starts_at_the_part_that_names_the_bundle():
    # At a fixed width the ellipsis cut every bundle to "Humble...", the
    # one word they all share (#46); dropping that still left "Book Bu...",
    # the kind of bundle rather than which one (#76). The cell starts after
    # both; the title and the link keep the full name.
    html = _rendered(_item(bundles=[{
        "name": "Humble Book Bundle: Example Harbor Tales",
        "url": "https://example.invalid/b2"}]))
    assert ('title="Humble Book Bundle: Example Harbor Tales">'
            'Example Harbor Tales</button>') in html


def test_bundle_label_drops_only_what_every_bundle_shares():
    label = lambda name: eval_js("app.bundleLabel(%s)" % json.dumps(name))
    assert label("Humble Audiobook Bundle: Epic Tales 2020") == \
        "Epic Tales 2020"
    # No kind prefix: only the shared word goes.
    assert label("Humble Comics Samples") == "Comics Samples"
    # A colon that does not follow "Bundle" is part of the name.
    assert label("Humble Choice: March") == "Choice: March"
    # Nothing left after a prefix: the name is kept rather than blanked.
    assert label("Humble") == "Humble"
    assert label("Humble Book Bundle:") == "Humble Book Bundle:"
    assert label("Example Press Omnibus") == "Example Press Omnibus"


def test_re_enriched_row_renders_a_revert_button_not_an_edited_badge():
    html = _rendered(_item(edited=False, re_enriched=True))
    assert "re-enriched" in html and "revert" in html
    assert "badge edited" not in html


def _name_cell_buttons(html):
    """{class: aria-label} for each icon-only control in the name cell."""
    found = re.findall(
        r'<(?:button|a) class="(src-link|redo|edit|revert|override)"'
        r'[^>]*?aria-label="([^"]*)"', html, re.S)
    return dict(found)


def test_every_name_cell_glyph_has_an_accessible_name():
    # Five controls that differ only by the shape of an arrow, and a title
    # was all each one had: a hover to read, and the weakest accessible
    # name there is (#50). Each needs an aria-label naming what it does
    # and which row it does it to.
    html = _rendered(_item(source_url="https://example.com/b",
                           edited=True))
    html += _rendered(_item(status="matched"))
    labels = _name_cell_buttons(html)
    assert set(labels) == {"src-link", "redo", "edit", "revert", "override"}
    for cls, label in labels.items():
        assert "The Quiet Harbor" in label, (cls, label)


def test_the_re_enriched_revert_is_labelled_too():
    labels = _name_cell_buttons(_rendered(_item(re_enriched=True)))
    assert "your edited values" in labels["revert"]


def _export_button(n_items, filter_text):
    """#export's label and disabled state after renderExportButton()."""
    catalog = json.dumps([
        _item(id=i, name=f"Item {i}", user_comment="keep" if i == 1 else None)
        for i in range(1, n_items + 1)])
    return eval_js(
        """(() => {
             app.setItems(%s);
             for (const f of Object.values(app.chipFilters)) {
               f.chips = []; f.text = "";
             }
             app.chipFilters.user_comment.text = %s;
             app.renderExportButton();
             return {label: dom.writes["#export:text"],
                     disabled: document.querySelector("#export").disabled};
           })()""" % (catalog, json.dumps(filter_text)))


def test_export_button_says_download_all_when_unfiltered():
    # The format moved to the select, so the label states only what rows.
    # Unfiltered IS the whole catalog, which is what "all" reports.
    state = _export_button(3, "")
    assert state["label"] == "Download all"
    assert state["disabled"] is False


def test_export_button_shows_the_row_count_when_filtered():
    # the label doubles as the blast-radius readout, like the bulk bar
    state = _export_button(3, "keep")
    assert state["label"] == "Download 1 matching"
    assert state["disabled"] is False


def _labels_past_the_cap():
    """Export and bulk labels over a filter matching more than ROW_CAP.

    One unmatched item keeps the view `filtered`; the rest all match, so
    the count exceeds what render() draws.
    """
    # Cloned in JS from one template: 251 serialized items overflow the
    # Windows command-line limit eval_js passes the script through.
    return eval_js(
        """(() => {
             const n = app.ROW_CAP + 50, base = %s;
             const rows = [];
             for (let i = 1; i <= n + 1; i++) {
               rows.push({...base, id: i, name: `Item ${i}`,
                          user_comment: i <= n ? "keep" : null});
             }
             app.setItems(rows);
             for (const f of Object.values(app.chipFilters)) {
               f.chips = []; f.text = "";
             }
             app.chipFilters.user_comment.text = "keep";
             app.renderExportButton();
             app.renderBulkBar();
             return {n, export: dom.writes["#export:text"],
                     add: dom.writes["#bulk-add:text"],
                     remove: dom.writes["#bulk-remove:text"]};
           })()""" % json.dumps(_item(id=0, name="template")))


def test_export_label_counts_matches_not_drawn_rows():
    # #85: the list draws ROW_CAP rows, the export carries every match.
    # "shown" would describe the drawn rows, so the label must not say it.
    s = _labels_past_the_cap()
    assert s["export"] == f"Download {s['n']} matching"


def test_bulk_labels_count_matches_not_drawn_rows():
    # #85: a bulk tag reaches undrawn matches too, which is exactly what
    # the label has to own up to before the click.
    s = _labels_past_the_cap()
    assert s["add"] == f"Add to {s['n']} matching"
    assert s["remove"] == f"Remove from {s['n']} matching"


def test_export_button_is_disabled_with_nothing_to_export():
    # a header-only file would look like a bug
    state = _export_button(3, "nothing matches this")
    assert state["disabled"] is True


def test_download_export_posts_visible_ids_in_screen_order():
    # Relevance ordering is part of what the viewer shows, so it must be
    # what gets posted -- not the catalog's title order.
    catalog = json.dumps([
        _item(id=1, name="A Quiet Life in Harbors"),
        _item(id=2, name="The Quiet Harbor: A Novel"),
        _item(id=3, name="Unrelated Book"),
    ])
    sent = eval_js(
        """(async () => {
             app.setItems(%s);
             for (const f of Object.values(app.chipFilters)) {
               f.chips = []; f.text = "";
             }
             app.setSearch("quiet harbor");
             app.setRelevance(true);
             let body = null;
             app.setFetch((url, opts) => {
               body = JSON.parse(opts.body);
               return Promise.resolve({ok: true, blob: () => ({})});
             });
             await app.downloadExport();
             return {body, order: app.visible().map(i => i.id)};
           })()""" % catalog)
    # the exact ranking is fuzzy.js's business; that the two agree is ours
    assert sent["body"]["ids"] == sent["order"]
    # and the closer title outranks the looser one, so this is a real order
    assert sent["body"]["ids"][0] == 2


def test_download_export_sends_nothing_when_no_rows_are_visible():
    called = eval_js(
        """(async () => {
             app.setItems([]);
             let calls = 0;
             app.setFetch(() => { calls += 1;
               return Promise.resolve({ok: true, blob: () => ({})}); });
             await app.downloadExport();
             return calls;
           })()""")
    assert called == 0


def _download_target(fmt, filter_text=""):
    """The URL posted and the filename set, for a given format select."""
    catalog = json.dumps([
        _item(id=i, name=f"Item {i}", user_comment="keep" if i == 1 else None)
        for i in range(1, 4)])
    return eval_js(
        """(async () => {
             app.setItems(%s);
             for (const f of Object.values(app.chipFilters)) {
               f.chips = []; f.text = "";
             }
             app.chipFilters.user_comment.text = %s;
             app.setExportFormat(%s);
             let url = null, anchor = null;
             const create = document.createElement;
             document.createElement = (t) => (anchor = create(t));
             app.setFetch((u) => { url = u;
               return Promise.resolve({ok: true, blob: () => ({})}); });
             await app.downloadExport();
             document.createElement = create;
             return {url, name: anchor.download};
           })()""" % (catalog, json.dumps(filter_text), json.dumps(fmt)))


def test_the_select_picks_the_route_and_the_extension():
    sent = _download_target("xlsx")
    assert sent["url"] == "/api/export.xlsx"
    assert sent["name"] == "catalog.xlsx"


def test_csv_stays_the_other_option():
    sent = _download_target("csv")
    assert sent["url"] == "/api/export.csv"
    assert sent["name"] == "catalog.csv"


def test_a_filtered_export_gets_its_own_filename_in_either_format():
    # A filtered export is a different artifact and must not silently
    # overwrite the full one in the downloads folder.
    assert _download_target("xlsx", "keep")["name"] == "catalog-filtered.xlsx"
    assert _download_target("csv", "keep")["name"] == "catalog-filtered.csv"


def test_export_columns_start_as_everything():
    assert eval_js("app.getExportColumns()") == list(export.COLUMNS)


def test_toggling_a_column_removes_it_from_the_payload():
    sent = eval_js(
        """(async () => {
             app.setItems([%s]);
             let body = null;
             app.setFetch((url, opts) => {
               body = JSON.parse(opts.body);
               return Promise.resolve({ok: true, blob: () => ({})});
             });
             app.toggleColumn("publisher", false);
             await app.downloadExport();
             return body;
           })()""" % json.dumps(_item(id=1, name="A Quiet Life in Harbors")))
    assert "publisher" not in sent["columns"]
    assert "title" in sent["columns"]


def test_a_column_only_narrowing_still_gets_the_filtered_filename():
    # The filter-aware spec pinned `filtered` to "fewer rows"; a partial
    # export must not silently overwrite catalog.csv whichever axis
    # narrowed it.
    name = eval_js(
        """(async () => {
             app.setItems([%s]);
             app.setFetch(() => Promise.resolve({ok: true, blob: () => ({})}));
             app.toggleColumn("publisher", false);
             const create = document.createElement;
             let anchor = null;
             document.createElement = () => (anchor = create());
             await app.downloadExport();
             document.createElement = create;
             return anchor.download;
           })()""" % json.dumps(_item(id=1, name="A Quiet Life in Harbors")))
    assert name == "catalog-filtered.csv"


def test_zero_columns_disables_the_export_button():
    disabled = eval_js(
        """(async () => {
             app.setItems([%s]);
             app.setExportColumns([]);
             app.renderExportButton();
             return document.querySelector("#export").disabled;
           })()""" % json.dumps(_item(id=1, name="A Quiet Life in Harbors")))
    assert disabled is True


def test_a_stored_selection_is_restored():
    cols = eval_js(
        """(async () => {
             app.setStored("hc-export-columns",
                           JSON.stringify(["title", "authors"]));
             app.loadColumnSelection();
             return app.getExportColumns();
           })()""")
    assert cols == ["title", "authors"]


def test_a_stored_name_that_no_longer_exists_is_dropped():
    cols = eval_js(
        """(async () => {
             app.setStored("hc-export-columns",
                           JSON.stringify(["title", "gone_column"]));
             app.loadColumnSelection();
             return app.getExportColumns();
           })()""")
    assert cols == ["title"]


def test_unparseable_stored_state_means_every_column():
    cols = eval_js(
        """(async () => {
             app.setStored("hc-export-columns", "{not json");
             app.loadColumnSelection();
             return app.getExportColumns();
           })()""")
    assert cols == list(export.COLUMNS)


def test_app_js_column_list_matches_the_exporter():
    # COLUMNS now exists twice, once per language. Duplicated constants
    # across a language boundary are fine; unpinned ones are not.
    from tests.js_harness import VIEWER_JS
    src = "\n".join(p.read_text(encoding="utf-8") for p in VIEWER_JS)
    listed = re.search(r"const EXPORT_COLUMNS = \[(.*?)\];", src, re.S).group(1)
    assert re.findall(r'"([a-z_]+)"', listed) == list(export.COLUMNS)


def test_the_picker_renders_one_checkbox_per_column():
    html = eval_js(
        """(async () => {
             app.renderColumnPicker();
             return dom.writes["#column-picker-body"];
           })()""")
    for name in export.COLUMNS:
        assert f'data-col="{name}"' in html
    assert html.count("checkbox") == len(export.COLUMNS)


def test_the_summary_counts_the_selection():
    text = eval_js(
        """(async () => {
             app.setExportColumns(%s);
             app.renderColumnPicker();
             return dom.writes["#column-picker-summary:text"];
           })()""" % json.dumps(list(export.COLUMNS)[:3]))
    assert text == "Columns (3/%d)" % len(export.COLUMNS)


def test_an_unselected_column_renders_unchecked():
    html = eval_js(
        """(async () => {
             app.toggleColumn("publisher", false);
             app.renderColumnPicker();
             return dom.writes["#column-picker-body"];
           })()""")
    checked = [line for line in html.split("<label") if "publisher" in line]
    assert checked and "checked" not in checked[0]


def test_toggling_does_not_rebuild_the_checkbox_list():
    # Rebuilding detaches the checkbox that was just clicked, and the
    # outside-click handler then measures contains() against a node no
    # longer in the document and closes the panel mid-click. The user's
    # own click already put the box in the right state, so the only thing
    # that needs redrawing is the count.
    rebuilt = eval_js(
        """(async () => {
             app.renderColumnPicker();
             dom.reset();
             app.toggleColumn("publisher", false);
             return {body: dom.writes["#column-picker-body"] ?? null,
                     summary: dom.writes["#column-picker-summary:text"]};
           })()""")
    assert rebuilt["body"] is None       # the list is left alone
    # one column toggled off from the full set: the count is redrawn
    assert rebuilt["summary"].startswith(
        "Columns (%d/" % (len(export.COLUMNS) - 1))


def test_status_select_marks_the_current_status_selected():
    item = json.dumps(_item(id=7, read_status="reading"))
    html = eval_js(f"app.statusSelect({item})")
    assert 'value="reading" selected' in html
    assert "read-status-select" in html
    assert "rs-reading" in html
    for key in ("want_to_read", "unread", "reading", "read", "dnf"):
        assert f'value="{key}"' in html


def test_status_select_defaults_a_missing_status_to_unread():
    item = json.dumps(_item(id=8))
    html = eval_js(
        "(() => { const i = %s; delete i.read_status; return app.statusSelect(i); })()"
        % item)
    assert 'value="unread" selected' in html


def _status_filtered(catalog, statuses):
    """The ids visible() yields with the given status chips ticked."""
    return eval_js(
        """(() => {
             app.setItems(%s);
             app.setStatusFilter(%s);
             return app.visible().map(i => i.id);
           })()""" % (json.dumps(catalog), json.dumps(statuses)))


def test_no_status_chips_shows_every_item():
    catalog = [_item(id=1, read_status="reading"),
               _item(id=2, read_status="unread")]
    assert _status_filtered(catalog, []) == [1, 2]


def test_status_filter_keeps_any_of_the_ticked_states():
    catalog = [_item(id=1, name="All Systems Red", read_status="reading"),
               _item(id=2, name="Unrelated Book", read_status="want_to_read"),
               _item(id=3, name="The Quiet Harbor: A Novel", read_status="read")]
    assert _status_filtered(catalog, ["reading", "want_to_read"]) == [1, 2]


def test_status_filter_treats_a_missing_status_as_unread():
    del_missing = eval_js(
        """(() => {
             const i = %s; delete i.read_status;
             app.setItems([i]); app.setStatusFilter(["unread"]);
             return app.visible().map(x => x.id);
           })()""" % json.dumps(_item(id=1, name="All Systems Red")))
    assert del_missing == [1]


def _rated(catalog, rating):
    """The ids visible() yields under the given #f-rating value."""
    return eval_js(
        """(() => {
             app.setItems(%s);
             app.setRating(%s);
             return app.visible().map(i => i.id);
           })()""" % (json.dumps(catalog), json.dumps(rating)))


def test_rating_filter_keeps_only_that_rating():
    catalog = [_item(id=1, my_rating=5), _item(id=2, my_rating=3),
               _item(id=3, my_rating=None)]
    assert _rated(catalog, "5") == [1]


def test_empty_rating_filter_keeps_everything():
    catalog = [_item(id=1, my_rating=5), _item(id=2, my_rating=None)]
    assert _rated(catalog, "") == [1, 2]


def test_matched_flag_keeps_only_matched_items():
    catalog = [_item(id=1, status="matched"), _item(id=2, status="pending")]
    assert _flagged(catalog, "matched") == [1]


def test_pending_flag_keeps_only_pending_items():
    catalog = [_item(id=1, status="matched"), _item(id=2, status="pending")]
    assert _flagged(catalog, "pending") == [2]


def test_each_enrichment_state_has_a_flag_of_its_own():
    # caught in the browser: the panel offered a row reading "Unmatched 4"
    # that jumped to #f-flag=review, which spans low_confidence too and so
    # showed 8. A row's count must be what the jump actually yields.
    catalog = [_item(id=1, status="low_confidence"),
               _item(id=2, status="unmatched")]
    assert _flagged(catalog, "low_confidence") == [1]
    assert _flagged(catalog, "unmatched") == [2]
    # the union flag stays: "what needs my attention" is its own question
    assert _flagged(catalog, "review") == [1, 2]


def _stats_payload(sections, total=3):
    return {"total": total, "sections": sections}


def _section(key, label, rows):
    return {"key": key, "label": label,
            "rows": [{"label": l, "count": n} for l, n in rows]}


def _render_stats(payload):
    """The #stats-panel HTML for a given report payload.

    Sets the data and draws it, rather than driving refreshStats: these
    tests are about the rendering, and since #43 the numbers are counted
    in the browser rather than fetched, which is not their subject.
    """
    return eval_js(
        """(() => {
             app.setStatsData(%s);
             app.renderStats();
             return dom.writes["#stats-panel"];
           })()""" % json.dumps(payload))


def test_stats_panel_renders_every_section_with_its_label():
    html = _render_stats(_stats_payload([
        _section("type", "By type", [("E-books", 2)]),
        _section("rating", "Ratings", [("★5", 1)]),
        _section("status", "Reading status", [("Unread", 3)]),
        _section("enrichment", "Enrichment", [("Matched", 2)]),
        _section("gaps", "Gaps", [("No cover", 1)]),
        _section("genre", "Genres", [("Fantasy", 2)]),
    ]))
    assert "<details" in html            # collapsible, like the other panels
    for label in ("By type", "Ratings", "Reading status",
                  "Enrichment", "Gaps", "Genres"):
        assert label in html
    assert "E-books" in html and "Fantasy" in html


def test_stats_rows_carry_their_section_key_and_value():
    html = _render_stats(_stats_payload([
        _section("gaps", "Gaps", [("No cover", 4)]),
    ]))
    # the jump control names the section, so the click handler knows which
    # filter to apply, and the row, so it knows which value
    assert 'data-section="gaps"' in html
    assert 'data-row="No cover"' in html


def test_a_zero_row_is_not_clickable():
    html = _render_stats(_stats_payload([
        _section("gaps", "Gaps", [("No cover", 0)]),
    ]))
    assert "stat-zero" in html
    assert 'data-section="gaps"' not in html


def test_genre_section_shows_fifteen_rows_until_show_all():
    rows = [(f"Genre {i:02d}", 20 - i) for i in range(20)]
    payload = _stats_payload([_section("genre", "Genres", rows)])

    collapsed = _render_stats(payload)
    assert "Genre 14" in collapsed
    assert "Genre 15" not in collapsed
    assert "Show all 20" in collapsed

    expanded = eval_js(
        """(() => {
             app.setStatsData(%s);
             app.setGenresShowAll(true);
             app.renderStats();
             return dom.writes["#stats-panel"];
           })()""" % json.dumps(payload))
    assert "Genre 19" in expanded


def test_edit_tags_toggle_reveals_the_rename_controls():
    payload = _stats_payload([_section("genre", "Genres", [("Fantasy", 2)])])
    plain = _render_stats(payload)
    assert "genre-rename" not in plain      # read-only by default

    editing = eval_js(
        """(() => {
             app.setStatsData(%s);
             app.setTagEditMode(true);
             app.renderStats();
             return dom.writes["#stats-panel"];
           })()""" % json.dumps(payload))
    assert "genre-rename" in editing
    assert "genre-delete" in editing


def _stats_panel(read_only, tag_edit_mode):
    payload = _stats_payload([_section("genre", "Genres", [("Fantasy", 2)])])
    return eval_js(
        """(() => {
             app.setReadOnly(%s);
             app.setStatsData(%s);
             app.setTagEditMode(%s);
             app.renderStats();
             return dom.writes["#stats-panel"];
           })()""" % ("true" if read_only else "false", json.dumps(payload),
                      "true" if tag_edit_mode else "false"))


def test_read_only_stats_have_no_tag_editing_controls():
    # The LAN app has no tag routes, so the controls would only fail.
    # Even with edit mode left on, nothing to rename or delete is drawn.
    for edit_mode in (False, True):
        html = _stats_panel(True, edit_mode)
        assert "Fantasy" in html
        for marker in ("stat-edit-tags", "genre-rename", "genre-delete"):
            assert marker not in html, (edit_mode, marker)
    assert "stat-edit-tags" in _stats_panel(False, False)
    assert "genre-rename" in _stats_panel(False, True)


def test_render_stats_before_any_fetch_draws_nothing():
    # renderStats is re-run on a toggle, so it must cope with no data yet
    # rather than throwing and blanking the panel
    assert eval_js_error("app.renderStats()") is None


_BUNDLE_REPORT = {
    "name": "Humble Book Bundle: The World of Examplia",
    "url": "https://www.humblebundle.com/books/the-world-of-examplia-books",
    "currency": "EUR",
    "tiers": [
        {"price": 21.9, "total": 6, "owned": 2, "new": 4,
         "adds": ["Moonfall Vol. 1-3", "The Hollow Crypt", "Unrelated Book"]},
        {"price": 13.13, "total": 3, "owned": 2, "new": 1,
         "adds": ["Shadow Hound Vol. 1-6"]},
        {"price": 5.47, "total": 1, "owned": 1, "new": 0, "adds": []},
    ],
    "overlaps": [
        {"offered": "Shadow Hound Vol. 1-6", "item_id": 2,
         "item_name": "Shadow Hound Vol 1", "score": 0.92},
    ],
}


def _render_bundle(report):
    """The #bundle-panel HTML for a given /api/bundle-preview body."""
    return eval_js(
        """(async () => {
             app.setFetch(() => Promise.resolve(
               {ok: true, json: () => Promise.resolve(%s)}));
             await app.previewBundle("https://www.humblebundle.com/books/x");
             return dom.writes["#bundle-panel"];
           })()""" % json.dumps(report))


def test_bundle_panel_renders_a_row_per_tier_highest_first():
    html = _render_bundle(_BUNDLE_REPORT)
    assert html.index("21.90") < html.index("13.13") < html.index("5.47")
    assert "Humble Book Bundle: The World of Examplia" in html


def test_bundle_panel_shows_owned_and_new_counts():
    html = _render_bundle(_BUNDLE_REPORT)
    assert ">2<" in html and ">4<" in html


def test_bundle_panel_never_shows_a_price_per_new_item():
    html = _render_bundle(_BUNDLE_REPORT)
    assert "/new" not in html and "per item" not in html


def test_bundle_panel_links_each_overlap_to_the_owned_row():
    # The one thing the CLI cannot offer: "you may own part of this"
    # becomes one click to WHICH part.
    html = _render_bundle(_BUNDLE_REPORT)
    assert 'data-item="2"' in html
    assert "Shadow Hound Vol 1" in html
    assert "Shadow Hound Vol. 1-6" in html


def test_bundle_panel_omits_the_overlap_block_when_there_is_none():
    report = dict(_BUNDLE_REPORT, overlaps=[])
    assert "Possibly already owned" not in _render_bundle(report)


_KEYED_REPORT = {
    "name": "Humble Game Bundle: Story Sampler",
    "url": "https://www.humblebundle.com/games/story-sampler",
    "currency": "EUR",
    "tiers": [
        {"price": 7.5, "total": 2, "owned": 2, "new": 0, "adds": [],
         "keyed": 1, "keyed_items": [
             {"offered": "Cinder Vale", "owned_title": "Cinder Vale",
              "score": 1.0, "key_type": "steam",
              "bundle": "Humble Game Bundle: Key Vault"}]},
    ],
    "overlaps": [],
}


def test_bundle_panel_lists_a_game_owned_only_via_a_key():
    # Counted in `owned` on the row above, named here: the panel must not
    # let an unactivated key pass as a library match.
    html = _render_bundle(_KEYED_REPORT)
    assert "Cinder Vale" in html
    assert "owned via a Humble key (not in any imported library)" in html
    assert "steam" in html
    assert "Humble Game Bundle: Key Vault" in html


def test_bundle_panel_omits_the_keyed_block_when_nothing_is_keyed():
    assert "Humble key" not in _render_bundle(_BUNDLE_REPORT)


def test_bundle_panel_survives_a_tier_with_no_keyed_field():
    # _BUNDLE_REPORT carries no keyed_items at all, which is exactly what a
    # response from an older server looks like. Throwing here would blank
    # the whole panel, the failure mode js_harness exists to catch.
    assert eval_js_error(
        """(async () => {
             app.setFetch(() => Promise.resolve(
               {ok: true, json: () => Promise.resolve(%s)}));
             await app.previewBundle("https://www.humblebundle.com/books/x");
           })()""" % json.dumps(_BUNDLE_REPORT)) is None


def test_bundle_panel_shows_the_error_from_a_rejected_url():
    html = eval_js(
        """(async () => {
             app.setFetch(() => Promise.resolve(
               {ok: false, json: () => Promise.resolve(
                 {error: "not a HumbleBundle URL: example.test"})}));
             await app.previewBundle("https://example.test/x");
             return dom.writes["#bundle-panel"];
           })()""")
    assert "not a HumbleBundle URL" in html


def test_render_bundle_preview_before_any_fetch_draws_nothing():
    # renderBundlePreview re-runs on every toggle, so it has to cope with
    # not having fetched yet rather than throwing and blanking the panel.
    assert eval_js_error("(async () => app.renderBundlePreview())()") is None


def test_bundle_panel_says_item_not_items_for_a_single_item_tier():
    # The cell is a bare number under an "Items" header now (#91); the
    # words survive in the bar's spoken label.
    html = _render_bundle(_BUNDLE_REPORT)
    assert "of 1 item\"" in html
    assert "1 items" not in html


def test_bundle_panel_lists_what_each_tier_adds():
    html = _render_bundle(_BUNDLE_REPORT)
    assert "adds 3 new" in html
    assert "Moonfall Vol. 1-3" in html
    assert "The Hollow Crypt" in html
    assert "adds 1 new" in html
    assert "Shadow Hound Vol. 1-6" in html


def test_bundle_panel_emits_no_adds_row_for_a_tier_that_adds_nothing():
    html = _render_bundle(_BUNDLE_REPORT)
    assert html.count('class="bundle-adds"') == 2


def test_bundle_panel_keeps_the_whole_tier_table_above_every_list():
    # The comparison is what must not scroll. Interleaving the lists
    # between the rows put eight titles between the first two prices and
    # pushed the cheapest tier off the panel entirely.
    html = _render_bundle(_BUNDLE_REPORT)
    assert html.index("5.47") < html.index("adds 3 new")
    assert html.index("21.90") < html.index("13.13") < html.index("5.47")


def test_bundle_panel_heads_each_list_with_its_own_price():
    # A list is no longer adjacent to its row, so it has to say which tier
    # it belongs to.
    html = _render_bundle(_BUNDLE_REPORT)
    assert "€21.90 adds 3 new" in html
    assert "€13.13 adds 1 new" in html


def test_bundle_panel_escapes_titles_from_the_bundle_page():
    # Names come off a remote page; the panel is built with innerHTML.
    report = dict(_BUNDLE_REPORT, tiers=[
        {"price": 1.0, "total": 1, "owned": 0, "new": 1,
         "adds": ["<img src=x onerror=alert(1)>"]}])
    html = _render_bundle(report)
    assert "<img src=x" not in html
    assert "&lt;img" in html


def test_harness_loads_every_viewer_script():
    # the harness used to take one path; the split needs it to take the
    # list, in load order, or a moved function becomes an undefined name.
    # Deliberately not a list of filenames: that pins the file layout,
    # which is the very thing VIEWER_JS exists to stop the tests caring
    # about. app.js leading is the one ordering fact worth asserting here
    # -- it holds the helpers every later script calls.
    from tests.js_harness import VIEWER_JS
    assert VIEWER_JS[0].name == "app.js"
    assert all(p.exists() for p in VIEWER_JS)
    assert eval_js("typeof app.esc") == "function"


def test_hash_selects_exactly_one_section():
    shown = eval_js("""(() => {
      app.showSection("maintenance");
      return app.SECTIONS.map((s) => [s.id, !!document.querySelector(
        `#section-${s.id}`).hidden]);
    })()""")
    assert shown == [["library", True], ["maintenance", False],
                     ["keys", True], ["bundles", True], ["tasks", True]]


def test_unknown_hash_falls_back_to_library():
    # a stale bookmark, or a hand-typed hash, must not leave a blank page
    hidden = eval_js("""(() => {
      app.showSection("nonsense");
      return document.querySelector("#section-library").hidden;
    })()""")
    assert hidden is False


def test_current_section_reads_the_hash_and_rejects_junk():
    assert eval_js('(() => { location.hash = "#/bundles";'
                   ' return app.currentSection(); })()') == "bundles"
    assert eval_js('(() => { location.hash = "#/nope";'
                   ' return app.currentSection(); })()') == "library"
    assert eval_js('(() => { location.hash = "";'
                   ' return app.currentSection(); })()') == "library"


def test_badge_shows_a_count_and_vanishes_at_zero():
    # The harness's textContent getter always returns "", so the write is
    # asserted through dom.writes rather than read back off the element.
    written = eval_js("""(() => {
      dom.reset();
      app.setPending({maintenance: 12});
      app.renderBadges();
      const shown = dom.writes["#tab-maintenance .badge-count:text"];
      app.setPending({maintenance: 0});
      app.renderBadges();
      return [shown, dom.writes["#tab-maintenance .badge-count:text"]];
    })()""")
    assert written == ["12", ""]


def test_an_optional_backlog_never_badges_the_library_tab():
    # Unrated items never reach zero, and a badge that is always lit is
    # one the eye stops reading -- which would cost the Maintenance badge
    # beside it its meaning too.
    written = eval_js("""(() => {
      dom.reset();
      app.setPending({library: 900, maintenance: 3});
      app.renderBadges();
      return [dom.writes["#tab-library .badge-count:text"],
              dom.writes["#tab-maintenance .badge-count:text"]];
    })()""")
    assert written == ["", "3"]


def test_sidebar_collapse_persists():
    stored = eval_js("""(() => {
      app.toggleSidebar();
      return [globalThis.localStorage.getItem("hc-sidebar"),
              app.sidebarCollapsed()];
    })()""")
    assert stored == ["1", True]


# A phone-width screen, as matchMedia reports it: every query the viewer
# asks about (the 900 px sidebar and the 600 px cards) matches.
_PHONE = "globalThis.matchMedia = () => ({matches: true, addEventListener() {}});"


def test_on_a_phone_the_filters_button_opens_the_filters():
    # Below 900 px style.css hides the filters unless #library-layout is
    # .expanded, and the button used to toggle only .collapsed -- so on a
    # phone every click left them hidden while aria-expanded said "true".
    result = eval_js("""(() => {
      %s
      const layout = document.querySelector("#library-layout");
      const btn = document.querySelector("#sidebar-toggle");
      const state = () => [layout.classList.contains("expanded"),
                           btn.getAttribute("aria-expanded")];
      app.applySidebar();
      const closed = state();
      app.toggleSidebar();
      const opened = state();
      app.toggleSidebar();
      return {closed, opened, reclosed: state(),
              stored: globalThis.localStorage.getItem("hc-sidebar")};
    })()""" % _PHONE)
    assert result["closed"] == [False, "false"]     # starts hidden on a phone
    assert result["opened"] == [True, "true"]
    assert result["reclosed"] == [False, "false"]
    # Opening them on a phone is for this page only; the saved desktop
    # choice is untouched.
    assert result["stored"] is None


def test_a_desktop_collapse_does_not_trap_the_phone_filters():
    # .collapsed hides the filters outright, so a collapse saved on the PC
    # must not be applied on a phone, or the button could never open them.
    result = eval_js("""(() => {
      app.setStored("hc-sidebar", "1");
      %s
      const layout = document.querySelector("#library-layout");
      app.applySidebar();
      const collapsed = layout.classList.contains("collapsed");
      app.toggleSidebar();
      return [collapsed, layout.classList.contains("expanded")];
    })()""" % _PHONE)
    assert result == [False, True]


def test_active_filters_are_summarised_outside_the_sidebar():
    # The summary is what makes collapsing safe, so it must name every
    # kind of filter, not only the chips.
    html = eval_js("""(() => {
      dom.reset();
      for (const f of Object.values(app.chipFilters)) { f.chips = []; f.text = ""; }
      app.setItems([]);
      app.chipFilters.genre.chips = ["Fantasy"];
      app.chipFilters.user_comment.text = "gift";
      app.setStatusFilter(["reading"]);
      app.setFlag("nocover");
      app.render();
      return dom.writes["#filter-chips"];
    })()""")
    assert "genre: Fantasy" in html
    assert 'user_comment: &quot;gift&quot;' in html
    assert "Status: Reading" in html
    assert "Flag:" in html


def test_active_filter_remove_buttons_avoid_the_tag_x_class():
    # tag-x is tested after chip-x in the click chain; an element with
    # tag-x but no chip-x splices the row-edit buffer instead of clearing
    # a filter. The summary's buttons must not carry it.
    html = eval_js("""(() => {
      dom.reset();
      for (const f of Object.values(app.chipFilters)) { f.chips = []; f.text = ""; }
      app.setItems([]);
      app.chipFilters.genre.chips = ["Fantasy"];
      app.render();
      return dom.writes["#filter-chips"];
    })()""")
    assert "active-x" in html
    assert "tag-x" not in html


_KEY_PAYLOAD = """{
  total: 5, reported: 4, expiring: 1, stale_hides: 0,
  counts: {matched: 1, unredeemed: 2, uncertain: 1, uncheckable: 1},
  libraries: {steam: {count: 2, imported_at: "2026-07-25T00:00:00"}},
  rows: [
    {product: "Amber Hollow", machine_name: "amberhollow_ex",
     key_id: "ent-amberhollow", store: "steam", key_type_label: "steam",
     bundle: "Humble Game Bundle: Expiring Keys",
     expires: "2099-08-11T00:00:00+00:00",
     expired: false, days_left: 12, revealed: true, state: "unredeemed",
     hidden_at: null, near_match: null},
    {product: "Starfall Rally Turbo", machine_name: "srt_ex",
     key_id: "ent-srt", store: "steam", key_type_label: "steam",
     bundle: "Humble Game Bundle: Key Vault",
     expires: null, expired: false, days_left: null, revealed: false,
     state: "uncertain", hidden_at: null,
     near_match: {owned_title: "Starfall Rally", score: 0.86}},
    {product: "Verdant Reach", machine_name: "verdantreach_ex",
     key_id: "ent-verdantreach", store: "uplay", key_type_label: "uplay",
     bundle: "Humble Game Bundle: Key Vault",
     expires: null, expired: false, days_left: null, revealed: false,
     state: "uncheckable", purchased_at: "2023-05-06", hidden_at: null, near_match: null},
    {product: "Cinder Vale", machine_name: "cindervale_ex",
     key_id: "ent-cindervale", store: "steam", key_type_label: "steam",
     bundle: "Humble Game Bundle: Key Vault",
     expires: null, expired: false, days_left: null, revealed: true,
     state: "unredeemed", hidden_at: "2026-07-31T00:00:00+00:00",
     near_match: null}
  ]
}"""


def _with_keys(expression):
    """Run `expression` after loadKeys() has consumed the payload above."""
    # The payload is parenthesised: `async () => {...}` reads the object
    # literal as a function body and yields undefined, not a syntax error
    # you would notice from the assertion.
    return eval_js("""(async () => {
      app.setFetch(async () => ({json: async () => (%s)}));
      await app.loadKeys();
      return (%s);
    })()""" % (_KEY_PAYLOAD, expression))


# ---- #145: toggle state is exposed, not just drawn ----------------------

def test_status_chips_report_pressed_from_the_filter():
    pressed = eval_js("""(() => {
      dom.reset();
      const chips = dom.plantAll(".status-chip",
        [{status: "read"}, {status: "dnf"}, {status: "unread"}]);
      app.setStatusFilter(["read", "dnf"]);
      app.syncStatusChips();
      return chips.map(c => [c.getAttribute("aria-pressed"), c.classList.contains("on")]);
    })()""")
    assert pressed == [["true", True], ["true", True], ["false", False]]


def test_clearing_all_filters_unpresses_every_status_chip():
    pressed = eval_js("""(() => {
      dom.reset();
      const chips = dom.plantAll(".status-chip", [{status: "read"}, {status: "dnf"}]);
      app.setStatusFilter(["read"]);
      app.syncStatusChips();
      app.clearAllFilters();
      return chips.map(c => c.getAttribute("aria-pressed"));
    })()""")
    assert pressed == ["false", "false"]


def test_a_jump_from_the_overview_presses_only_its_status():
    pressed = eval_js("""(() => {
      dom.reset();
      const chips = dom.plantAll(".status-chip", [{status: "read"}, {status: "reading"}]);
      app.setStatusFilter(["read"]);
      app.setOnlyStatus("reading");
      return chips.map(c => c.getAttribute("aria-pressed"));
    })()""")
    assert pressed == ["false", "true"]


def test_the_status_chips_start_unpressed_inside_a_named_group():
    html = (Path(__file__).resolve().parent.parent / "humble_catalog" / "webapp"
            / "static" / "index.html").read_text(encoding="utf-8")
    assert '<span id="status-filter" role="group"' in html
    chips = re.findall(r'<button[^>]*class="status-chip"[^>]*>', html)
    assert len(chips) == 5
    assert all('aria-pressed="false"' in c for c in chips)


def test_key_chips_report_which_states_are_shown():
    html = _with_keys('''(app.setKeyStates(["unredeemed"]), app.renderKeys(),
                          dom.writes["#keys-panel"])''')
    assert 'id="key-chips" role="group"' in html
    chips = re.findall(r'<button[^>]*class="key-chip[^"]*"[^>]*>', html)
    assert chips
    for chip in chips:
        on = 'data-state="unredeemed"' in chip
        assert f'aria-pressed="{str(on).lower()}"' in chip


def test_the_sheet_presses_only_the_star_that_holds_the_rating():
    html = eval_js("app.sheetFor(%s)" % json.dumps(_item(my_rating=3)))
    stars = re.findall(r'<button[^>]*class="sheet-star[ "][^>]*>', html)
    assert len(stars) == 5
    assert [('aria-pressed="true"' in s) for s in stars] == [False, False, True, False, False]


def test_the_keys_panel_lists_the_reported_rows():
    html = _with_keys('(app.renderKeys(), dom.writes["#keys-panel"])')
    assert "Amber Hollow" in html
    assert "Humble Game Bundle: Expiring Keys" in html


def test_an_uncertain_row_shows_what_it_nearly_matched():
    html = _with_keys('(app.renderKeys(), dom.writes["#keys-panel"])')
    assert "Starfall Rally" in html


def test_uncheckable_rows_are_hidden_by_default():
    # The default view is the falsifiable one: a store with no importer
    # cannot be checked, so its keys are not evidence of anything.
    shown = _with_keys('app.shownKeys().map((r) => r.product)')
    assert shown == ["Amber Hollow", "Starfall Rally Turbo"]


def test_a_state_chip_toggles_its_rows():
    shown = _with_keys("""(() => {
      app.setKeyStates(["uncheckable"]);
      return app.shownKeys().map((r) => r.product);
    })()""")
    assert shown == ["Verdant Reach"]


def test_the_keys_badge_counts_expiring_rows_not_unredeemed_ones():
    # Hundreds of unredeemed keys would light the tab permanently, which is
    # the policy shell.js already settled against for Library. Expiring
    # keys are a queue; unredeemed ones are a standing fact.
    written = _with_keys("""(() => {
      dom.reset();
      app.setPending({keys: app.keysExpiring()});
      app.renderBadges();
      return dom.writes["#tab-keys .badge-count:text"];
    })()""")
    assert written == "1"


def test_the_keys_section_markup_exists():
    html = (Path(__file__).parent.parent / "humble_catalog" / "webapp"
            / "static" / "index.html").read_text(encoding="utf-8")
    assert '<div id="keys-panel"></div>' in html
    assert '<script src="/static/keys.js"></script>' in html


def test_a_bundle_with_no_url_renders_as_plain_text():
    # A row whose bundle carries no url must still show its name rather
    # than an <a> pointing at nothing.
    html = _with_keys("""(() => {
      app.setKeyStates(["uncheckable"]);
      app.renderKeys();
      return dom.writes["#keys-panel"];
    })()""")
    assert "Humble Game Bundle: Key Vault" in html
    assert 'href="null"' not in html


def test_the_key_table_gets_its_own_scrollport():
    # A sticky header needs a scroller of its own to stick within, and 722
    # rows must scroll inside the section rather than growing the page.
    html = _with_keys('(app.renderKeys(), dom.writes["#keys-panel"])')
    assert '<div id="key-table-wrap">' in html


def test_a_hidden_row_is_not_shown_by_default():
    # Being off by default is the entire point of hiding.
    shown = _with_keys('app.shownKeys().map((r) => r.product)')
    assert shown == ["Amber Hollow", "Starfall Rally Turbo"]


def test_the_hidden_chip_shows_the_hidden_rows():
    shown = _with_keys("""(() => {
      app.setKeyStates(["hidden"]);
      return app.shownKeys().map((r) => r.product);
    })()""")
    assert shown == ["Cinder Vale"]


def test_a_hidden_row_keeps_its_underlying_state_in_the_table():
    # Only chip membership changes. Nothing about WHY the row was reported
    # is lost from the display -- the State column still says it.
    html = _with_keys("""(() => {
      app.setKeyStates(["hidden"]);
      app.renderKeys();
      return dom.writes["#keys-panel"];
    })()""")
    assert "Cinder Vale" in html
    assert "Not in a library" in html


def test_every_chip_count_equals_the_rows_it_delivers():
    # The statistics panel shipped a row reading "Unmatched 4" that jumped
    # to 8 rows. Counting by displayState makes the four chips partition
    # the reported rows, so this holds by construction rather than by
    # anyone remembering the rule.
    pairs = _with_keys("""(() => {
      const counts = app.keyChipCounts();
      const out = {};
      for (const s of Object.keys(counts)) {
        app.setKeyStates([s]);
        out[s] = [counts[s], app.shownKeys().length];
      }
      return out;
    })()""")
    assert pairs, "no chips counted"
    for state, (promised, delivered) in pairs.items():
        assert promised == delivered, state


def test_the_chip_counts_partition_every_reported_row():
    total = _with_keys("""(() => {
      const counts = app.keyChipCounts();
      app.setKeyStates(app.KEY_STATES.map((s) => s.state));
      return [Object.values(counts).reduce((a, b) => a + b, 0),
              app.shownKeys().length];
    })()""")
    assert total[0] == total[1] == 4


def test_the_keys_badge_ignores_hidden_rows():
    # A hide that silences the row but leaves the badge lit has not
    # stopped the row reappearing.
    written = _with_keys("""(() => {
      dom.reset();
      app.setPending({keys: app.keysExpiring()});
      app.renderBadges();
      return dom.writes["#tab-keys .badge-count:text"];
    })()""")
    assert written == "1"


def test_the_table_offers_hide_and_unhide():
    html = _with_keys("""(() => {
      app.setKeyStates(["unredeemed", "uncertain", "uncheckable", "hidden"]);
      app.renderKeys();
      return dom.writes["#keys-panel"];
    })()""")
    assert "key-hide" in html
    assert ">hide</button>" in html
    assert ">unhide</button>" in html
    assert "2026-07-31" in html



def test_the_key_table_has_no_bundle_link():
    # Humble's library carries no order link since the 2026-11 redesign.
    html = _with_keys('(app.renderKeys(), dom.writes["#keys-panel"])')
    assert "Humble Game Bundle: Expiring Keys" in html
    assert "tag-link" not in html and "<a " not in html


def test_the_hide_button_carries_the_key_id():
    html = _with_keys('(app.renderKeys(), dom.writes["#keys-panel"])')
    assert 'data-key-id="ent-amberhollow"' in html
    assert "data-gamekey" not in html


def test_hiding_posts_the_key_id_and_nothing_else():
    sent = _with_keys("""(async () => {
      const posts = [];
      app.setFetch(async (url, opts) => {
        posts.push([url, opts && opts.body]);
        return {ok: true, json: async () => ({ok: true})};
      });
      await app.toggleKeyHidden("ent-amberhollow");
      await app.toggleKeyHidden("ent-cindervale");
      return posts;
    })()""")
    assert sent == [["/api/keys/hide", '{"key_id":"ent-amberhollow"}'],
                    ["/api/keys/unhide", '{"key_id":"ent-cindervale"}']]

# A bulk write is followed by load(), which drives every panel loader.
# Answering them all matters: loadDupes() reading the wrong shape leaves
# dupeGroups undefined, and load()'s badge arithmetic afterwards is NOT
# inside its try/catch, so the whole call throws somewhere unrelated to
# what the test is asking about.
_STUB_FETCH = """
             app.setFetch((url, opts) => {
               if (url === "/api/user-tags/bulk") {
                 posted = JSON.parse(opts.body);
                 return Promise.resolve(
                   {ok: true, json: () => Promise.resolve({ids: %s})});
               }
               return Promise.resolve({ok: true, json: () => Promise.resolve(
                 url === "/api/items"      ? {items: []} :
                 url === "/api/review"     ? {items: []} :
                 url === "/api/duplicates" ? {groups: []} :
                 url === "/api/stats"      ? {total: 0, sections: []} : {})});
             });
"""


def _run_bulk(action, changed_ids, tag="lent out", n_items=2):
    """Drive runBulk to completion and report the state it leaves.

    Two calls because armOrFire arms on the first click and fires on the
    second; the fired promise is what makes the second call awaitable.
    """
    catalog = json.dumps([_item(id=i, name=f"Item {i}")
                          for i in range(1, n_items + 1)])
    return eval_js(
        """(async () => {
             let posted = null;
             app.setItems(%s);
             for (const f of Object.values(app.chipFilters)) {
               f.chips = []; f.text = "";
             }
             app.setLastTagOp(null);
             document.querySelector("#bulk-tag").value = %s;
             %s
             const btn = document.querySelector("#bulk-add");
             await app.runBulk(btn, %s);
             await app.runBulk(btn, %s);
             return app.getLastTagOp();
           })()""" % (catalog, json.dumps(tag),
                      _STUB_FETCH % json.dumps(changed_ids),
                      json.dumps(action), json.dumps(action)))


def test_a_bulk_add_leaves_an_undo_that_removes():
    # the slot stores the INVERSE verb, ready to post
    op = _run_bulk("add", [1, 2])
    assert op == {"ids": [1, 2], "tag": "lent out", "action": "remove"}


def test_a_bulk_remove_leaves_an_undo_that_adds():
    op = _run_bulk("remove", [1])
    assert op == {"ids": [1], "tag": "lent out", "action": "add"}


def test_an_operation_that_changed_nothing_leaves_no_undo():
    # every row already had the tag: there is nothing to offer to undo,
    # and the route rejects an empty id list anyway
    assert _run_bulk("add", []) is None


def test_a_later_operation_replaces_the_undo():
    op = eval_js(
        """(async () => {
             let posted = null;
             app.setLastTagOp({ids: [9], tag: "to reread", action: "add"});
             app.setItems([%s]);
             for (const f of Object.values(app.chipFilters)) {
               f.chips = []; f.text = "";
             }
             document.querySelector("#bulk-tag").value = "lent out";
             %s
             const btn = document.querySelector("#bulk-add");
             await app.runBulk(btn, "add");
             await app.runBulk(btn, "add");
             return app.getLastTagOp();
           })()""" % (json.dumps(_item(id=1, name="Item 1")),
                      _STUB_FETCH % "[1]"))
    assert op == {"ids": [1], "tag": "lent out", "action": "remove"}


def test_undo_posts_the_inverse_and_clears_the_slot():
    sent = eval_js(
        """(async () => {
             let posted = null;
             app.setItems([]);
             app.setLastTagOp({ids: [1, 2], tag: "lent out", action: "add"});
             %s
             await app.undoBulk();
             return {posted, after: app.getLastTagOp()};
           })()""" % (_STUB_FETCH % "[1, 2]"))
    assert sent["posted"] == {"ids": [1, 2], "tag": "lent out", "action": "add"}
    # single level: no redo, and no second undo of the same operation
    assert sent["after"] is None


def test_the_undo_button_names_the_tag_and_the_count():
    labels = eval_js(
        """(() => {
             app.setItems([]);
             const out = {};
             app.setLastTagOp({ids: [1, 2], tag: "lent out", action: "add"});
             app.renderBulkBar();
             out.afterRemove = dom.writes["#bulk-undo:text"];
             app.setLastTagOp({ids: [1], tag: "to reread", action: "remove"});
             app.renderBulkBar();
             out.afterAdd = dom.writes["#bulk-undo:text"];
             out.hiddenWithSlot = document.querySelector("#bulk-undo").hidden;
             app.setLastTagOp(null);
             app.renderBulkBar();
             out.hiddenWithoutSlot = document.querySelector("#bulk-undo").hidden;
             return out;
           })()""")
    assert labels["afterRemove"] == 'Undo: restore "lent out" to 2 items'
    assert labels["afterAdd"] == 'Undo: remove "to reread" from 1 items'
    assert labels["hiddenWithSlot"] is False
    assert labels["hiddenWithoutSlot"] is True


def test_the_result_message_survives_the_button_redraw():
    # renderBulkBar() writes #bulk-note unconditionally, so calling it
    # after the result message wipes it -- the note read "Narrow the view
    # to remove." straight after a successful add. Invisible to the DOM
    # stub until something asserted on the ordering; caught in a browser.
    note = eval_js(
        """(async () => {
             let posted = null;
             app.setItems([%s]);
             for (const f of Object.values(app.chipFilters)) {
               f.chips = []; f.text = "";
             }
             app.setLastTagOp(null);
             document.querySelector("#bulk-tag").value = "lent out";
             %s
             const btn = document.querySelector("#bulk-add");
             await app.runBulk(btn, "add");
             await app.runBulk(btn, "add");
             return dom.writes["#bulk-note:text"];
           })()""" % (json.dumps(_item(id=1, name="Item 1")),
                      _STUB_FETCH % "[1]"))
    assert note == "Added to 1 of 1 items."


def test_the_undo_result_message_survives_the_button_redraw():
    note = eval_js(
        """(async () => {
             let posted = null;
             app.setItems([]);
             app.setLastTagOp({ids: [1, 2], tag: "lent out", action: "add"});
             %s
             await app.undoBulk();
             return dom.writes["#bulk-note:text"];
           })()""" % (_STUB_FETCH % "[1, 2]"))
    assert note == 'Restored "lent out" on 2 of 2 items.'


def test_undo_is_offered_while_remove_is_gated_off():
    # The gate exists so "remove from all N" is never one click. Undo acts
    # on a recorded id list, not on the current view, so it is available
    # precisely when Remove is not -- which is the whole point after an
    # unfiltered bulk add.
    state = eval_js(
        """(() => {
             app.setItems(%s);
             for (const f of Object.values(app.chipFilters)) {
               f.chips = []; f.text = "";
             }
             document.querySelector("#bulk-tag").value = "lent out";
             app.setLastTagOp({ids: [1], tag: "lent out", action: "remove"});
             app.renderBulkBar();
             return {
               removeDisabled: document.querySelector("#bulk-remove").disabled,
               undoHidden: document.querySelector("#bulk-undo").hidden,
               filtered: app.shownRows().filtered,
             };
           })()""" % json.dumps([_item(id=1, name="Item 1")]))
    assert state["filtered"] is False
    assert state["removeDisabled"] is True
    assert state["undoHidden"] is False


_SERIES_REPORT = dict(_BUNDLE_REPORT, overlaps=[], series=[
    {"offered": "Shadow Hound Vol. 1-6", "series_name": "Shadow Hound",
     "kind": "collection", "offered_volume": None, "span": [1, 6],
     "owned": [1], "owned_display": "Vol. 1", "already_owned": False},
])


def test_bundle_panel_renders_a_series_section():
    html = _render_bundle(_SERIES_REPORT)
    assert "Series you already hold (1)" in html
    assert "you own 1 of 6" in html
    assert 'data-series="Shadow Hound"' in html


def test_bundle_panel_omits_the_series_block_when_there_is_none():
    assert "Series you already hold" not in _render_bundle(
        dict(_BUNDLE_REPORT, series=[]))


def test_bundle_panel_survives_a_payload_carrying_no_series_field():
    # The `|| []` guard, same as keyed_items: an older server sends no
    # series key at all, and a renderer that throws blanks the page.
    assert "The World of Examplia" in _render_bundle(_BUNDLE_REPORT)


def test_bundle_panel_shouts_a_re_buy():
    html = _render_bundle(dict(_BUNDLE_REPORT, overlaps=[], series=[
        {"offered": "Shadow Hound Vol. 1", "series_name": "Shadow Hound",
         "kind": "volume", "offered_volume": 1, "span": None,
         "owned": [1], "owned_display": "Vol. 1", "already_owned": True}]))
    assert "ALREADY OWNED" in html


def test_a_collection_with_no_span_states_no_denominator_in_the_panel():
    html = _render_bundle(dict(_BUNDLE_REPORT, overlaps=[], series=[
        {"offered": "Shadow Hound Omnibus", "series_name": "Shadow Hound",
         "kind": "collection", "offered_volume": None, "span": None,
         "owned": [1, 2], "owned_display": "Vol. 1-2", "already_owned": False}]))
    assert "you own 2 volumes (Vol. 1-2)" in html
    assert " of " not in html.split("Series you already hold")[1]


# --- The Humble Choice panel --------------------------------------------

_CHOICE_REPORT = {
    "name": "Humble Choice: January 2031", "price": 11.99, "currency": "EUR",
    "total": 4, "owned": 2, "possible": 1, "new": 1,
    "owned_items": ["Cinder Vale", "Neon Drifter"],
    "new_items": ["Lantern & Lockpick"],
    "possible_items": [{"offered": "Starfall Rally Turbo",
                        "owned_title": "Starfall Rally", "score": 0.86}],
    "keyed": 1,
    "keyed_items": [{"offered": "Cinder Vale", "owned_title": "Cinder Vale",
                     "score": 1.0, "key_type": "steam",
                     "bundle": "Humble Game Bundle: Key Vault"}],
    "extras": ["Sample Ambience Pack"],
    "libraries": {"steam": {"count": 3, "imported_at": "2026-08-01T10:00:00",
                            "source": "test", "source_timestamp": None}},
    "unimported_stores": ["gog"],
}


def _render_choice(report):
    return eval_js(
        """(async () => {
             app.setFetch(() => Promise.resolve(
               {ok: true, json: () => Promise.resolve(%s)}));
             await app.previewChoice();
             return dom.writes["#choice-panel"];
           })()""" % json.dumps(report))


def test_choice_panel_shows_the_month_and_the_three_counts():
    html = _render_choice(_CHOICE_REPORT)
    assert "Humble Choice: January 2031" in html
    assert "owned <b>2</b>" in html
    assert "new <b>1</b>" in html


def test_choice_panel_always_warns_that_matching_is_approximate():
    # A coloured count in a browser reads as more authoritative than the
    # same number in a terminal, so the caveat matters more here.
    assert "APPROXIMATE" in _render_choice(_CHOICE_REPORT)


def test_choice_panel_names_the_key_a_count_is_trusting():
    html = _render_choice(_CHOICE_REPORT)
    assert "owned via a Humble key" in html
    assert "Humble Game Bundle: Key Vault" in html


def test_choice_panel_labels_a_possible_as_counted_as_neither():
    html = _render_choice(_CHOICE_REPORT)
    assert "counted as neither owned nor new" in html
    assert "Starfall Rally Turbo" in html


def test_choice_panel_warns_about_a_store_with_no_import():
    assert "never been imported" in _render_choice(_CHOICE_REPORT)


def test_choice_panel_omits_empty_sections():
    report = dict(_CHOICE_REPORT, keyed=0, keyed_items=[], possible=0,
                  possible_items=[], extras=[], unimported_stores=[])
    html = _render_choice(report)
    assert "owned via" not in html
    assert "counted as neither" not in html
    assert "never been imported" not in html


def test_choice_panel_shows_the_error_when_humble_changed_the_page():
    html = eval_js(
        """(async () => {
             app.setFetch(() => Promise.resolve(
               {ok: false, json: () => Promise.resolve(
                 {error: "no Humble Choice data on that page"})}));
             await app.previewChoice();
             return dom.writes["#choice-panel"];
           })()""")
    assert "no Humble Choice data" in html


def test_choice_panel_says_so_when_the_page_showed_no_price():
    html = _render_choice(dict(_CHOICE_REPORT, price=None))
    assert "price not shown" in html


def test_render_choice_preview_before_any_fetch_draws_nothing():
    assert eval_js_error("(async () => app.renderChoicePreview())()") is None


def test_task_cards_cover_every_command_in_both_whitelists():
    from humble_catalog import handoff, jobs
    cards = eval_js("app.TASK_CARDS")
    in_page = {c["command"] for c in cards if not c.get("handoff")}
    handed = {c["command"] for c in cards if c.get("handoff")}
    # Each card posts to the endpoint whose whitelist owns its command. A
    # card on the wrong side would answer 400, which is a dead button.
    assert in_page == set(jobs.COMMANDS)
    assert handed == set(handoff.COMMANDS)


def test_update_everything_is_the_first_card_and_group():
    # #101: the one card a routine update needs.
    first = eval_js("app.TASK_CARDS[0]")
    assert first["command"] == "update"
    assert eval_js("app.TASK_GROUPS[0]") == first["group"]
    html = eval_js("(app.renderTasks(), dom.writes['#task-cards'])")
    # Set apart from the individual steps, which follow under their own
    # heading, so the one card a routine update needs is the obvious one.
    assert "task-primary" in html
    assert html.index("Update everything") < html.index("Individual steps")


def test_tasks_gets_no_badge_even_with_a_job_running():
    # A badge means a queue you can empty, never an optional backlog, and
    # "you could run a harvest" is the definition of an optional backlog.
    assert eval_js("(app.setPending({tasks: 5}), app.badgeCount('tasks'))") == 0


def test_render_tasks_groups_every_card_and_escapes_its_text():
    html = eval_js("(app.renderTasks(), dom.writes['#task-cards'])")
    for card in eval_js("app.TASK_CARDS"):
        assert card["label"] in html or "&" in card["label"]
    # Every group heading a card claims is actually rendered, so a typo in
    # a card's group cannot silently drop it off the page.
    for group in eval_js("app.TASK_CARDS.map((c) => c.group)"):
        assert f"<h3>{group}</h3>" in html
    # The options ride in an attribute, so a quote in the JSON would end
    # the attribute early and put the rest in the markup.
    assert "'{&quot;ignore_quota&quot;:true}'" in html


def test_tasks_is_a_section_the_shell_knows_about():
    assert "tasks" in eval_js("app.SECTIONS.map((s) => s.id)")
    assert eval_js("(location.hash = '#/tasks', app.currentSection())") == "tasks"


def test_job_panel_shows_progress_and_the_log():
    html = eval_js("""renderJobPanel({
      running: {command: "harvest", started_at: "2026-08-04T00:00:00+00:00"},
      progress: [{command: "harvest", phase: "Source", done: 5, total: 9,
                  current: "hardcover"}],
      log: ["harvest  hardcover 5/9"], last: null})""")
    assert "harvest" in html and "5" in html and "9" in html
    assert "hardcover 5/9" in html
    assert "job-cancel" in html          # a long run has to be stoppable


def test_job_panel_reports_a_cancelled_job_as_cancelled_not_failed():
    html = eval_js("""renderJobPanel({
      running: null, progress: [], log: [],
      last: {command: "harvest", state: "cancelled", exit_code: 2,
             finished_at: "2026-08-04T00:01:00+00:00"}})""")
    assert "cancelled" in html.lower()
    assert "fail" not in html.lower()


def test_job_panel_translates_an_expired_session():
    # The one failure the page must turn into an action rather than show
    # raw: the fix is a terminal command, and the page can only say so.
    html = eval_js("""renderJobPanel({
      running: null, progress: [],
      log: ["HumbleBundle session expired -- run "
            + "'python -m humble_catalog login', then try again."],
      last: {command: "extract", state: "failed", exit_code: 1,
             finished_at: "2026-08-04T00:01:00+00:00"}})""")
    assert "session" in html.lower()
    assert "humble_catalog login" in html


def test_job_panel_hides_itself_when_nothing_has_ever_run():
    hidden = eval_js("""(renderJobPanel({running: null, progress: [], log: [],
                                         last: null}),
                         document.querySelector("#job-panel").hidden)""")
    assert hidden is True


def test_job_panel_escapes_the_log():
    # The log is the child's stdout, and it names owned titles verbatim.
    html = eval_js("""renderJobPanel({
      running: null, progress: [],
      log: ["Row 1/2: <script>alert(1)</script>"],
      last: null})""")
    assert "<script>" not in html
    assert "&lt;script&gt;" in html


def test_job_panel_survives_a_running_job_with_no_progress_row_yet():
    # run_status is written by the CHILD, so there is a window after the
    # spawn where the job is running and no row exists. Throwing here
    # would blank the panel for the first few seconds of every job.
    assert eval_js_error("""renderJobPanel({
      running: {command: "check", started_at: "t"},
      progress: [], log: [], last: null})""") is None


# --- Read-only mode (the LAN viewer) ------------------------------------

def _render_row(read_only, **overrides):
    item = json.dumps(_item(
        status="matched", edited=True, source_url="https://example.com/b",
        bundles=[{"name": "Bundle One", "url": "https://www.humblebundle.com/downloads?key=k1",
                  "purchased_at": "2020-01-01"}], **overrides))
    return eval_js(
        """(() => { app.setReadOnly(%s); app.setItems([%s]); dom.reset();
                    app.render(); return dom.writes["#catalog tbody"]; })()"""
        % ("true" if read_only else "false", item))


def test_read_only_rows_have_no_editing_controls():
    html = _render_row(True)
    assert "<select" not in html
    # data-n marks the clickable star widget; read-only stars are plain
    # text (class "star-text"), so matching on a class prefix would not do.
    for marker in ('class="edit"', 'class="redo"', 'class="revert"',
                   'class="override"', 'data-n="'):
        assert marker not in html, marker
    assert "★★★★" in html                      # the rating, as text
    assert 'data-bundle="Bundle One"' in html  # the bundle filter stays
    assert "Unread" in html                    # status as text


def test_the_full_viewer_still_renders_its_controls():
    html = _render_row(False)
    assert "<select" in html and 'class="edit"' in html


def test_read_only_mode_hides_the_write_sections():
    result = eval_js("""(() => {
        app.applyMode(true);
        return ["library", "maintenance", "keys", "bundles", "tasks"]
          .map((id) => document.querySelector("#tab-" + id).hidden);
      })()""")
    assert result == [False, True, False, True, True]


def test_a_bookmark_to_a_hidden_section_lands_on_library():
    assert eval_js("""(() => { app.applyMode(true);
        location.hash = "#/tasks"; return app.currentSection(); })()""") == "library"


def test_read_only_load_does_not_ask_for_write_only_data():
    urls = eval_js("""(async () => {
        const seen = [];
        app.setReadOnly(true);
        app.setFetch((url) => { seen.push(url); return Promise.resolve({
          json: () => Promise.resolve(
            url === "/api/items" ? {items: []} :
            url === "/api/stats" ? {total: 0, sections: []} :
            url === "/api/keys"  ? {rows: []} : {})}); });
        await app.load();
        return seen;
      })()""")
    assert "/api/review" not in urls and "/api/duplicates" not in urls
    assert "/api/jobs" not in urls


def test_polling_starts_only_once_the_mode_is_known():
    # Before boot() has read /api/status, READ_ONLY is still false, so a
    # poll started alongside boot() asked the LAN app for /api/jobs.
    result = eval_js("""(async () => {
        const seen = [], intervals = [];
        globalThis.setInterval = (fn, ms) => { intervals.push(ms); return 1; };
        app.setFetch((url) => { seen.push(url); return Promise.resolve({
          json: () => Promise.resolve(
            url === "/api/status" ? {read_only: true, runs: []} :
            url === "/api/items" ? {items: []} :
            url === "/api/stats" ? {total: 0, sections: []} :
            url === "/api/keys"  ? {rows: []} : {})}); });
        await app.start();
        return {seen, intervals, readOnly: app.getReadOnly()};
      })()""")
    assert result["readOnly"] is True
    assert result["seen"][0] == "/api/status"
    assert "/api/jobs" not in result["seen"]
    assert result["intervals"] == [5000]


def test_read_only_keys_have_no_hide_button():
    # _with_keys (defined earlier in this file) loads the standard key
    # payload; the panel is rendered again once read-only mode is on.
    html = _with_keys(
        '(app.setReadOnly(true), app.renderKeys(), dom.writes["#keys-panel"])')
    assert "Amber Hollow" in html              # the rows still render
    assert "key-hide" not in html


def test_cards_carry_the_title_series_and_download_link():
    item = json.dumps(_item(
        name="The Quiet Harbor: A Novel", series="Harbor Tales", series_number=2,
        my_rating=4, formats=["epub", "pdf"],
        bundles=[{"name": "Bundle One", "url": "https://www.humblebundle.com/downloads?key=k1",
                  "purchased_at": "2020-01-01"}]))
    html = eval_js(f"app.renderCards([{item}])")
    assert html.count("</article>") == 1
    assert "The Quiet Harbor: A Novel" in html
    assert "Harbor Tales #2" in html
    assert 'class="card-link bundle-filter" data-bundle="Bundle One"' in html
    assert "humblebundle.com" not in html
    assert "★★★★" in html and "epub, pdf" in html


def test_a_card_without_a_cover_draws_no_cover_box():
    # An empty placeholder reserved a blank column on every coverless card;
    # with the cover floated, no cover should mean full-width text.
    html = eval_js(f"app.renderCards([{json.dumps(_item(cover_path=None))}])")
    assert "card-cover" not in html
    with_cover = eval_js(
        f"app.renderCards([{json.dumps(_item(cover_path='covers/1.jpg'))}])")
    assert '<img class="card-cover" src="/covers/1.jpg"' in with_cover


def test_cards_survive_missing_fields():
    # Same tolerance tagBadges and person have: an older server or a partial
    # payload must not blank the page.
    item = json.dumps(_item(bundles=None, authors=None, user_tags=None,
                            formats=None, read_status=None))
    assert eval_js(f"app.renderCards([{item}])").count("</article>") == 1


def test_a_narrow_screen_renders_cards_instead_of_the_table():
    result = eval_js("""(() => {
        globalThis.matchMedia = () => ({matches: true, addEventListener() {}});
        app.setItems([%s]); dom.reset(); app.render();
        return {cards: dom.writes["#card-list"] || "",
                table: dom.writes["#catalog tbody"] || "",
                tableHidden: document.querySelector("#table-wrap").hidden,
                cardsHidden: document.querySelector("#card-list").hidden};
      })()""" % json.dumps(_item()))
    assert "</article>" in result["cards"]
    assert result["table"] == ""
    assert result["tableHidden"] is True and result["cardsHidden"] is False


def test_a_wide_screen_keeps_the_table():
    result = eval_js("""(() => {
        app.setItems([%s]); dom.reset(); app.render();
        return {table: dom.writes["#catalog tbody"] || "",
                cardsHidden: document.querySelector("#card-list").hidden};
      })()""" % json.dumps(_item()))
    assert "<tr>" in result["table"] and result["cardsHidden"] is True


def test_handoff_cards_say_they_use_the_terminal():
    html = eval_js("(app.renderTasks(), dom.writes['#task-cards'])")
    assert html.count("uses the terminal") == 3
    assert 'data-handoff="1"' in html
    assert "<h3>Danger</h3>" in html


def test_reset_sits_alone_in_the_danger_group():
    cards = eval_js("app.TASK_CARDS.filter((c) => c.group === 'Danger')")
    assert [c["command"] for c in cards] == ["reset"]


def test_restore_body_carries_the_chosen_snapshot_and_covers():
    body = eval_js("""(() => {
        document.querySelector("#restore-snapshot").value =
          "catalog-20260101-120000.db";
        document.querySelector("#restore-covers").checked = true;
        return handoffBody("restore", {});
      })()""")
    assert body == {"command": "restore", "options": {"covers": True},
                    "snapshot": "catalog-20260101-120000.db"}


def test_a_plain_handoff_body_has_no_snapshot():
    assert eval_js('handoffBody("reset", {})') == {
        "command": "reset", "options": {}}


def test_start_handoff_shows_the_takeover_and_reconnects():
    result = eval_js("""(async () => {
        const posted = [];
        let reloaded = false;
        location.reload = () => { reloaded = true; };
        let polls = 0;
        app.setFetch((url, init) => {
          if (init && init.method === "POST") {
            posted.push([url, JSON.parse(init.body)]);
            return Promise.resolve({ok: true, status: 200,
              json: () => Promise.resolve({command: "reset", generation: 4})});
          }
          polls += 1;
          // down, still the old server, then back with a new generation
          if (polls === 1) return Promise.reject(new TypeError("refused"));
          const generation = polls === 2 ? 4 : 5;
          return Promise.resolve({ok: true,
            json: () => Promise.resolve({handoff: {generation}})});
        });
        const how = await startHandoff("reset", {}, () => Promise.resolve());
        return {how, posted, polls, reloaded,
                screen: dom.writes["#handoff-screen"],
                hidden: document.querySelector("#handoff-screen").hidden};
      })()""")
    assert result["how"] == "handed"
    assert result["posted"] == [["/api/jobs/handoff",
                                 {"command": "reset", "options": {}}]]
    assert result["polls"] == 3 and result["reloaded"] is True
    assert "RESET" in result["screen"] and result["hidden"] is False


def test_a_refused_handoff_stays_on_the_page():
    result = eval_js("""(async () => {
        app.setFetch(() => Promise.resolve({ok: false, status: 409,
          json: () => Promise.resolve({error: "harvest is running"})}));
        const how = await startHandoff("reset", {}, () => Promise.resolve());
        return {how, msg: dom.writes["#task-message:text"],
                screen: dom.writes["#handoff-screen"] || ""};
      })()""")
    assert result["how"] == "error"
    assert "harvest is running" in result["msg"]
    # A refusal must not tell the user to go and type RESET somewhere.
    assert "RESET" not in result["screen"]


def test_every_handoff_command_has_takeover_text():
    from humble_catalog import handoff
    text = eval_js("app.TAKEOVER_TEXT")
    assert set(text) == set(handoff.COMMANDS)
    assert "RESET" in text["reset"] and "RESTORE" in text["restore"]


def test_takeover_says_the_page_comes_back_by_itself():
    html = eval_js('renderTakeover("login")')
    assert "reconnect" in html.lower()


def test_render_backups_escapes_and_marks_covers():
    html = eval_js("""renderBackups([
        {name: "catalog-20260301-090000.db", size: 2000000,
         modified: "2026-03-01 09:00", covers: true},
        {name: "catalog-<x>.db", size: 1, modified: "m", covers: false}])""")
    assert "catalog-20260301-090000.db" in html and "covers" in html
    assert "<x>" not in html


def test_render_backups_with_none_disables_restore():
    html = eval_js("renderBackups([])")
    assert "No snapshots" in html
    assert eval_js("""(renderBackups([]),
        document.querySelector("#restore-go").disabled)""") is True


def test_the_first_poll_loads_the_snapshot_list_even_with_no_job_history():
    seen = eval_js("""(async () => {
        const seen = [];
        app.setFetch((url) => { seen.push(url); return Promise.resolve({
          json: () => Promise.resolve(url === "/api/backups"
            ? {backups: []}
            : {running: null, progress: [], log: [], last: null})}); });
        await pollJobs();
        await pollJobs();
        return seen;
      })()""")
    # Once on the first poll, not again until a job finishes.
    assert seen.count("/api/backups") == 1


def test_an_expired_session_offers_a_log_in_handoff():
    html = eval_js("""renderJobPanel({
      running: null, progress: [],
      log: ["HumbleBundle session expired -- run "
            + "'python -m humble_catalog login', then try again."],
      last: {command: "extract", state: "failed", exit_code: 1,
             finished_at: "2026-08-04T00:01:00+00:00"}})""")
    assert 'data-command="login"' in html and 'data-handoff="1"' in html


def test_job_panel_reports_the_last_handoff():
    html = eval_js("""renderJobPanel({running: null, progress: [], log: [],
      last: null, handoff: {available: true, generation: 1, pending: null,
        last: {command: "reset", exit_code: 0,
               finished_at: "2026-09-19T00:00:00+00:00"}}})""")
    assert "reset" in html and "terminal" in html.lower()


def test_a_fired_button_gets_its_label_back():
    # Only the unarmed timeout restored the label, so a button that FIRED
    # read "Click again to confirm" for good -- on a refused reset, that is
    # a Danger button inviting a click that has already happened.
    result = eval_js("""(() => {
        const el = {dataset: {}, textContent: "Run", isConnected: true,
                    classList: {add() {}, remove() {}},
                    getAttribute() { return null; }};
        armOrFire(el, () => null);
        const armed = el.textContent;
        armOrFire(el, () => null);
        return [armed, el.textContent, Boolean(el.dataset.armed)];
      })()""")
    assert result == ["Click again to confirm", "Run", False]


def _labelled_button():
    """A stand-in button with an aria-label, as the name-cell glyphs have."""
    return """{dataset: {}, textContent: "↩", isConnected: true,
               classList: {add() {}, remove() {}},
               attrs: {"aria-label": "Revert Book"},
               getAttribute(k) { return this.attrs[k] ?? null; },
               setAttribute(k, v) { this.attrs[k] = v; }}"""


def test_an_armed_glyph_announces_the_confirm_prompt():
    # An aria-label outranks the text, so swapping only textContent left a
    # reader hearing "Revert Book" on a button that now wants a second
    # click. The prompt has to reach the label as well (#50).
    result = eval_js("""(() => {
        const el = %s;
        armOrFire(el, () => null);
        const armed = el.attrs["aria-label"];
        armOrFire(el, () => null);
        return [armed, el.attrs["aria-label"]];
      })()""" % _labelled_button())
    assert result == ["Click again to confirm", "Revert Book"]


def test_an_armed_glyph_gets_its_label_back_on_timeout():
    result = eval_js("""(() => {
        const timers = [];
        const realTimeout = globalThis.setTimeout;
        globalThis.setTimeout = (fn) => timers.push(fn);
        const el = %s;
        armOrFire(el, () => null);
        globalThis.setTimeout = realTimeout;
        timers.forEach(fn => fn());
        return [el.textContent, el.attrs["aria-label"]];
      })()""" % _labelled_button())
    assert result == ["↩", "Revert Book"]


# --- Job log: follow, and hold still when not following (#36) -----------

def test_log_shift_counts_the_lines_that_fell_off_the_top():
    # The page shows the last 200 lines, so old lines drop off as new ones
    # arrive. Holding the view still means knowing how many.
    assert eval_js("logShift(['a','b','c'], ['a','b','c'])") == 0
    assert eval_js("logShift(['a','b'], ['a','b','c'])") == 0      # appended
    assert eval_js("logShift(['a','b','c'], ['c','d'])") == 2      # slid by 2
    assert eval_js("logShift([], ['a'])") == 0
    assert eval_js("logShift(['a','b'], ['x','y'])") == 2          # no overlap

_FAKE_PRE = """
  const pre = {
    lines: [], top: 0, clientHeight: 100, lineHeight: 10,
    get scrollHeight() { return this.lines.length * this.lineHeight; },
    get scrollTop() { return this.top; },
    set scrollTop(v) {
      this.top = Math.max(0, Math.min(v, Math.max(0, this.scrollHeight - this.clientHeight)));
    },
    get textContent() { return this.lines.join("\\n"); },
    set textContent(v) { this.lines = v === "" ? [] : v.split("\\n"); },
  };
"""

def test_following_keeps_the_log_at_the_bottom():
    top = eval_js("""(() => {
      %s
      const lines = Array.from({length: 30}, (_, i) => "line " + i);
      applyLog(pre, lines, {follow: true, prev: []});
      const first = pre.scrollTop;
      applyLog(pre, lines.concat(["line 30"]), {follow: true, prev: lines});
      return [first, pre.scrollTop, pre.scrollHeight - pre.clientHeight];
    })()""" % _FAKE_PRE)
    assert top[0] == 200                 # 30 lines * 10 - 100 viewport
    assert top[1] == top[2] == 210       # still pinned after a new line


def test_not_following_holds_the_same_lines_in_view_as_the_window_slides():
    # Keeping scrollTop alone is not enough: three lines leaving the top
    # shift everything up by their height, and the text slides under you.
    result = eval_js("""(() => {
      %s
      const prev = Array.from({length: 40}, (_, i) => "line " + i);
      applyLog(pre, prev, {follow: true, prev: []});
      pre.scrollTop = 150;               // the user scrolled up to read
      const next = prev.slice(3).concat(["line 40", "line 41", "line 42"]);
      applyLog(pre, next, {follow: false, prev});
      return pre.scrollTop;
    })()""" % _FAKE_PRE)
    assert result == 120                 # 150 - 3 dropped lines * 10


def test_not_following_leaves_the_position_alone_when_only_appending():
    result = eval_js("""(() => {
      %s
      const prev = Array.from({length: 40}, (_, i) => "line " + i);
      applyLog(pre, prev, {follow: true, prev: []});
      pre.scrollTop = 150;
      applyLog(pre, prev.concat(["new"]), {follow: false, prev});
      return pre.scrollTop;
    })()""" % _FAKE_PRE)
    assert result == 150


def test_the_panel_offers_follow_output_ticked():
    html = eval_js("""renderJobPanel({
      running: {command: "enrich", started_at: "t"},
      progress: [{command: "enrich", phase: "Item", done: 1, total: 9,
                  current: "x"}],
      log: ["Item 1/9"], last: null})""")
    assert 'id="job-follow"' in html
    assert "checked" in html            # on by default, every page load
    assert "Follow output" in html


def test_a_poll_during_a_run_updates_the_panel_instead_of_rebuilding_it():
    # The rebuild is what threw away the scroll position, the focused
    # Cancel button and any selected text.
    result = eval_js("""(() => {
      const state = (log, done) => ({
        running: {command: "enrich", started_at: "t"},
        progress: [{command: "enrich", phase: "Item", done, total: 9,
                    current: "item " + done}],
        log, last: null});
      renderJobPanel(state(["Item 1/9"], 1));
      const panel = document.querySelector("#job-panel");
      panel.innerHTML = "SENTINEL";
      renderJobPanel(state(["Item 1/9", "Item 2/9"], 2));
      return [panel.innerHTML, dom.writes["#job-log:text"] || ""];
    })()""")
    assert result[0] == "SENTINEL"           # no rebuild
    assert "Item 2/9" in result[1]           # the log still updated


def test_a_job_finishing_does_rebuild_the_panel():
    # The panel's shape changes then -- the bar and Cancel go, a verdict
    # arrives -- so it must be rebuilt rather than patched.
    result = eval_js("""(() => {
      renderJobPanel({running: {command: "enrich", started_at: "t"},
                      progress: [], log: ["Item 1/9"], last: null});
      const panel = document.querySelector("#job-panel");
      panel.innerHTML = "SENTINEL";
      renderJobPanel({running: null, progress: [], log: ["Item 9/9"],
        last: {command: "enrich", state: "done", exit_code: 0,
               finished_at: "t2"}});
      return panel.innerHTML;
    })()""")
    assert result != "SENTINEL"
    assert "finished" in result


def test_a_table_filtered_to_nothing_says_why_it_is_empty():
    # Searching for something that matches nothing left the header row and
    # several hundred pixels of blank space -- indistinguishable from a
    # failed load, and with nothing on screen naming the filters as the
    # reason.
    items = json.dumps([_item(id=1, name="A Quiet Life in Harbors")])
    html = eval_js(
        f"""(() => {{
              dom.reset();
              app.setItems({items});
              app.setSearch("zzzqqq");
              app.render();
              return dom.writes["#catalog tbody"];
            }})()""")
    assert "No items match" in html


def test_an_empty_catalog_does_not_blame_the_filters():
    # Same blank table, opposite cause: nothing has been fetched yet. The
    # line has to say which of the two it is, or it sends the reader to
    # clear filters that are not set.
    html = eval_js(
        """(() => {
             dom.reset();
             app.setItems([]);
             app.setSearch("");
             app.render();
             return dom.writes["#catalog tbody"];
           })()""")
    assert "No items match" not in html
    assert "Tasks" in html


def test_the_empty_catalog_line_does_not_send_the_lan_viewer_to_tasks():
    # The LAN viewer has no Tasks section at all -- READ_ONLY_SECTIONS is
    # library and keys -- so naming it there is an instruction the reader
    # cannot follow.
    html = eval_js(
        """(() => {
             dom.reset();
             app.setReadOnly(true);
             app.setItems([]);
             app.setSearch("");
             app.render();
             app.setReadOnly(false);
             return dom.writes["#catalog tbody"];
           })()""")
    assert "Tasks" not in html


def test_clear_all_is_offered_only_while_a_filter_is_active():
    # A permanent control with nothing to clear is noise, and the strip it
    # belongs to is itself only there when something is filtering.
    off, on = eval_js(
        """(() => {
             app.setItems([]);
             app.setSearch("");
             app.renderActiveFilters();
             const off = dom.writes["#filter-chips"];
             app.setSearch("quiet");
             app.renderActiveFilters();
             return [off, dom.writes["#filter-chips"]];
           })()""")
    assert "clear-all" not in off
    assert "clear-all" in on
    # "Clear all" alone does not say all WHAT, sitting in a toolbar beside
    # a column picker and an export button
    assert "Clear all filters" in on


def test_clear_all_clears_every_kind_of_filter_at_once():
    # Search, three selects, the status set and both halves of a chip
    # filter. Clearing them one chip at a time was four or more clicks.
    items = json.dumps([_item(id=1, name="A Quiet Life in Harbors",
                              genre=["Fantasy"])])
    state = eval_js(
        f"""(() => {{
              app.setItems({items});
              app.setSearch("quiet");
              app.setFlag("unrated");
              app.setRating("4");
              app.setStatusFilter(["read"]);
              app.chipFilters.genre.chips = ["Fantasy"];
              app.chipFilters.genre.text = "fan";
              document.querySelector("#f-type").value = "ebook";
              app.clearAllFilters();
              return {{
                search: document.querySelector("#search").value,
                type: document.querySelector("#f-type").value,
                rating: document.querySelector("#f-rating").value,
                flag: document.querySelector("#f-flag").value,
                chips: app.chipFilters.genre.chips,
                text: app.chipFilters.genre.text,
                shown: app.visible().map(i => i.id),
              }};
            }})()""")
    # the item is unread and unrated, so it reappears only if the status
    # set and every select really were emptied
    assert state == {"search": "", "type": "", "rating": "", "flag": "",
                     "chips": [], "text": "", "shown": [1]}


def test_spreadsheet_picker_is_inside_its_import_card():
    html = eval_js("(app.renderTasks(), dom.writes['#task-cards'])")
    # Slice the actual generated card, not the unrelated static Tasks shell.
    start = html.rfind('<div class="task-card">', 0, html.index('Import a spreadsheet'))
    end = html.index('<div class="task-card">', html.index('Import a spreadsheet'))
    card = html[start:end]
    assert html.count('id="sheet-file"') == 1
    assert 'for="sheet-file">Choose spreadsheet' in card
    assert 'id="sheet-file" type="file" accept=".xlsx"' in card
    assert 'aria-describedby="sheet-filename"' in card
    assert 'id="sheet-filename" role="status">No file selected' in card
    assert 'data-command="import_sheets"' in card
    assert 'Choosing a file below starts the import' in card


def test_a_catalog_that_cannot_be_read_says_so_rather_than_going_blank():
    # load() read /api/items outside its own guard, so a server that had
    # stopped left the page on the loading line for ever, with the reason
    # in the console and nothing on screen.
    result = eval_js(
        """(async () => {
             dom.reset();
             app.setItems([]);
             app.setFetch(() => Promise.reject(new Error("connection refused")));
             let threw = null;
             try { await app.load(); } catch (e) { threw = e.message; }
             return {threw, tbody: dom.writes["#catalog tbody"]};
           })()""")
    assert result["threw"] is None
    assert "Could not read the catalog" in result["tbody"]


def test_a_failed_load_does_not_tell_the_reader_to_go_and_fetch_bundles():
    # The empty-catalog line is the wrong advice here: the rows are
    # unknown, not absent.
    tbody = eval_js(
        """(async () => {
             dom.reset();
             app.setItems([]);
             app.setFetch(() => Promise.reject(new Error("connection refused")));
             await app.load();
             return dom.writes["#catalog tbody"];
           })()""")
    assert "No items in the catalog yet" not in tbody


def test_a_later_successful_load_clears_the_failure_line():
    # Otherwise the first failure sticks for the life of the page, and the
    # Tasks tab's own reload would look like it had done nothing.
    items = json.dumps([_item(id=1, name="A Quiet Life in Harbors")])
    tbody = eval_js(
        f"""(async () => {{
              app.setItems([]);
              app.setFetch(() => Promise.reject(new Error("refused")));
              await app.load();
              dom.reset();
              app.setFetch((url) => Promise.resolve({{json: () => Promise.resolve(
                url === "/api/items"      ? {{items: {items}}} :
                url === "/api/review"     ? {{items: []}} :
                url === "/api/duplicates" ? {{groups: []}} :
                url === "/api/stats"      ? {{total: 1, sections: []}} : {{}})}}));
              await app.load();
              return dom.writes["#catalog tbody"];
            }})()""")
    assert "Could not read the catalog" not in tbody
    assert "A Quiet Life in Harbors" in tbody


def test_clearing_every_filter_returns_focus_to_the_search_box():
    # The button deletes itself as it fires -- the strip it lives in is
    # re-rendered from a now-empty filter set -- so focus fell back to
    # <body> and a keyboard user was dropped at the top of the page. With
    # a focus ring now drawn (#38) it reads as focus simply vanishing.
    focused = eval_js(
        """(() => {
             dom.reset();
             app.setItems([]);
             app.setSearch("quiet");
             app.clearAllFilters();
             return dom.focused;
           })()""")
    assert "#search" in focused


def test_an_empty_table_announces_itself():
    # The line is drawn where the rows would be, which a sighted reader
    # sees immediately and a screen-reader user is never told about: the
    # table simply stops having rows. The announcement goes through a live
    # region that is present from first paint, because a region inserted
    # at the same moment as its text is not reliably spoken.
    items = json.dumps([_item(id=1, name="A Quiet Life in Harbors")])
    said = eval_js(
        f"""(() => {{
              dom.reset();
              app.setItems({items});
              app.setSearch("zzzqqq");
              app.render();
              return dom.writes["#table-status:text"];
            }})()""")
    assert "No items match these filters." == said


def test_the_announcement_is_dropped_once_rows_come_back():
    # A live region still holding the old sentence re-announces it on the
    # next unrelated change, so the all-clear has to be written too.
    items = json.dumps([_item(id=1, name="A Quiet Life in Harbors")])
    said = eval_js(
        f"""(() => {{
              dom.reset();
              app.setItems({items});
              app.setSearch("");
              app.render();
              return dom.writes["#table-status:text"];
            }})()""")
    assert said == ""


# ---- #146: the inline editor keeps the keyboard where it was ------------

def test_opening_the_editor_focuses_its_first_field():
    focused = eval_js("""(() => {
      dom.reset();
      app.setItems([%s]);
      app.openEditor(1);
      return [app.getEditingId(), dom.focused];
    })()""" % json.dumps(_item()))
    assert focused == [1, ["#catalog tbody .edit-field"]]


def test_closing_the_editor_returns_focus_to_the_rows_edit_button():
    focused = eval_js("""(async () => {
      dom.reset();
      app.setItems([%s]);
      app.openEditor(1);
      dom.focused.length = 0;
      let redrawn = false;
      await app.closeEditor(async () => { redrawn = true; });
      return [app.getEditingId(), redrawn, dom.focused];
    })()""" % json.dumps(_item()))
    assert focused == [None, True, ['#catalog tbody .edit[data-id="1"]']]


def _driven(items_json, body):
    """Run `body` against a loaded catalog with a stubbed fetch.

    isNarrow() reads matchMedia, which the sandbox does not have, so a
    test wanting the card or sheet path calls into it by hand. Posts are
    captured rather than sent.
    """
    return eval_js(
        f"""(async () => {{
              dom.reset();
              globalThis.posts = [];
              app.setFetch((url, opts) => {{
                // Writes only. Every write here also refreshes the stats
                // panel, and a plain GET is not what these tests are about.
                if (opts) posts.push({{url, body: JSON.parse(opts.body)}});
                return Promise.resolve({{ok: true, json: () => Promise.resolve({{}})}});
              }});
              app.setItems({items_json});
              {body}
            }})()""")


def test_a_phone_card_has_a_button_that_opens_the_editor():
    # The cards were display-only -- "editing needs the table's width" --
    # so a phone could not set the two fields a phone is actually for.
    # Since #149 the control is the title button, not the card itself.
    items = json.dumps([_item(id=1, name="A Quiet Life in Harbors")])
    html = _driven(items, "return app.renderCards(app.getItems());")
    assert '<button type="button" class="card-title card-open" data-open="1"' in html


def test_the_lan_viewers_cards_stay_display_only():
    # serve --lan has no write routes at all -- they are absent, not
    # refused -- so a control that posts must never be drawn there.
    items = json.dumps([_item(id=1, name="A Quiet Life in Harbors")])
    html = eval_js(
        f"""(() => {{
              app.setReadOnly(true);
              app.setItems({items});
              const html = app.renderCards(app.getItems());
              app.setReadOnly(false);
              return html;
            }})()""")
    assert 'role="button"' not in html
    assert "data-open" not in html


def test_the_sheet_offers_every_status_by_its_short_name():
    # "Want to read" wraps the five-button row at 375 px; "Want" does not.
    items = json.dumps([_item(id=1, name="A Quiet Life in Harbors")])
    html = _driven(items, "return app.sheetFor(app.getItems()[0]);")
    for label in ("Want", "Unread", "Reading", "Read", "DNF"):
        assert f">{label}<" in html, label


def test_choosing_a_status_in_the_sheet_posts_it_and_keeps_the_item():
    items = json.dumps([_item(id=1, read_status="unread")])
    out = _driven(items, """
      await app.setSheetStatus(1, "read");
      return {posts, status: app.getItems()[0].read_status};""")
    assert out["posts"] == [{"url": "/api/items/1/read-status",
                             "body": {"status": "read"}}]
    assert out["status"] == "read"


def test_rating_from_the_sheet_posts_the_star_that_was_tapped():
    items = json.dumps([_item(id=1, my_rating=None)])
    out = _driven(items, """
      await app.setSheetRating(1, 4);
      return {posts, rating: app.getItems()[0].my_rating};""")
    assert out["posts"] == [{"url": "/api/items/1/rating", "body": {"rating": 4}}]
    assert out["rating"] == 4


def test_clearing_the_rating_from_the_sheet_posts_null():
    # Re-tapping the current star clears it on the table too, but nothing
    # says so; the sheet has room for a control that does.
    items = json.dumps([_item(id=1, my_rating=4)])
    out = _driven(items, """
      await app.setSheetRating(1, 0);
      return {posts, rating: app.getItems()[0].my_rating};""")
    assert out["posts"] == [{"url": "/api/items/1/rating", "body": {"rating": None}}]
    assert out["rating"] is None


def test_opening_the_sheet_does_not_scroll_the_list():
    # The sheet is parked below the frame until it animates up, so a plain
    # focus() makes the browser scroll to bring the control into view --
    # and what visibly moves is the list behind it.
    items = json.dumps([_item(id=1, name="A Quiet Life in Harbors")])
    calls = _driven(items, "app.openSheet(1); return dom.focusCalls;")
    assert calls, "nothing was focused when the sheet opened"
    assert all(c["preventScroll"] for c in calls), calls


def test_closing_the_sheet_does_not_scroll_the_list_either():
    items = json.dumps([_item(id=1, name="A Quiet Life in Harbors")])
    calls = _driven(items, """
      app.openSheet(1);
      dom.reset();
      app.closeSheet();
      return dom.focusCalls;""")
    assert calls, "focus was not returned when the sheet closed"
    assert all(c["preventScroll"] for c in calls), calls


def test_the_sheet_reveals_itself_even_when_frames_never_come():
    # Found in the browser: requestAnimationFrame does not fire in a
    # hidden or throttled tab, so a reveal deferred to the next frame
    # never happened -- and the sheet sat parked below the viewport while
    # focused and taking taps. The animation is decoration; being visible
    # is not, so the class goes on synchronously.
    items = json.dumps([_item(id=1, name="A Quiet Life in Harbors")])
    opened = eval_js(
        f"""(() => {{
              // A frame callback that is registered and never called, which
              // is exactly what a backgrounded tab does.
              globalThis.requestAnimationFrame = () => 0;
              app.setItems({items});
              app.openSheet(1);
              return document.querySelector("#edit-sheet")
                       .classList.contains("open");
            }})()""")
    assert opened is True


def test_the_sheet_refuses_to_open_on_the_lan_viewer():
    # Defence in depth rather than a driven test: the cards there carry no
    # opener at all (above). This pins the second half of the LAN viewer's
    # safety story -- the controls are never drawn AND never reachable --
    # so removing the guard cannot pass unnoticed.
    items = json.dumps([_item(id=1, name="A Quiet Life in Harbors")])
    opened = eval_js(
        f"""(() => {{
              app.setReadOnly(true);
              app.setItems({items});
              app.openSheet(1);
              const open = app.getOpenSheetId();
              app.setReadOnly(false);
              return open;
            }})()""")
    assert opened is None


# -- Star titles (#61) -------------------------------------------------
# Clicking the star that matches the current rating clears it, and that
# was the only way to un-rate from the table. Each star now carries a
# title naming the action its own click performs, so the clear appears on
# the control that does it rather than in the source.

def _star_titles(my_rating):
    """The title of each of the five table stars, at `my_rating`."""
    return eval_js(
        '(() => { const html = app.stars({id: 1, my_rating: %s});'
        '  return [...html.matchAll(/title="([^"]*)"/g)].map(m => m[1]);'
        ' })()' % ("null" if my_rating is None else my_rating))


def test_the_star_matching_the_current_rating_is_titled_to_clear():
    assert _star_titles(3)[2] == "Clear rating"


def test_the_other_stars_are_titled_with_the_rating_they_set():
    titles = _star_titles(3)
    assert titles[1] == "Rate 2 stars" and titles[3] == "Rate 4 stars"


def test_an_unrated_row_offers_no_clear():
    assert _star_titles(None) == ["Rate 1 star", "Rate 2 stars",
                                  "Rate 3 stars", "Rate 4 stars",
                                  "Rate 5 stars"]


def test_the_read_only_rating_carries_no_title():
    # The LAN viewer has no click handler, so a title promising a click
    # would lie. It renders plain text and must stay that way.
    html = _render_row(True)
    assert "Clear rating" not in html and "Rate " not in html


# -- Keyboard-operable rating (#39) ------------------------------------
# The stars were <span>s with no tabindex, role or key handler, so the
# most-repeated action in the app was unavailable without a mouse. They
# are now one radiogroup per row: a single tab stop rather than five, so
# Tab still crosses a large table in a usable number of presses, with the
# arrows moving within the group.

def _star_attrs(my_rating, attr):
    """`attr` of each of the five table stars, at `my_rating`."""
    return eval_js(
        '(() => { const html = app.stars({id: 1, my_rating: %s});'
        '  return [...html.matchAll(/<span class="star[^>]*>/g)]'
        '    .map(m => (m[0].match(/ %s="([^"]*)"/) || [])[1] ?? null);'
        ' })()' % ("null" if my_rating is None else my_rating, attr))


def test_the_five_stars_are_wrapped_in_one_radiogroup():
    html = eval_js('app.stars({id: 7, my_rating: 3})')
    assert 'role="radiogroup"' in html and 'data-id="7"' in html


def test_exactly_one_star_is_tabbable():
    # The point of the radiogroup: a row costs one tab stop, not five.
    assert _star_attrs(3, "tabindex").count("0") == 1


def test_the_tab_stop_sits_on_the_current_rating():
    assert _star_attrs(3, "tabindex") == ["-1", "-1", "0", "-1", "-1"]


def test_an_unrated_row_puts_the_tab_stop_on_the_first_star():
    # With nothing checked there is no rating to return to, so the group
    # is entered at the low end and arrowed up from there.
    assert _star_attrs(None, "tabindex") == ["0", "-1", "-1", "-1", "-1"]


def test_only_the_exact_rating_is_checked():
    # The fill is cumulative -- three stars are lit at a rating of three --
    # but selection is not: a reader must hear "3 stars, selected" once,
    # not three separate selected radios.
    assert _star_attrs(3, "aria-checked") == ["false", "false", "true",
                                              "false", "false"]


def test_an_unrated_row_checks_nothing():
    assert _star_attrs(None, "aria-checked") == ["false"] * 5


def test_each_star_is_labelled_with_the_action_its_key_performs():
    # The same wording #61 put in the title, now as the accessible name:
    # a title is not announced reliably, and a radio needs a real label.
    labels = _star_attrs(3, "aria-label")
    assert labels[2] == "Clear rating" and labels[3] == "Rate 4 stars"


def test_the_read_only_rating_is_not_focusable():
    # The LAN viewer has no handlers, so a tab stop would be a promise
    # nothing keeps.
    html = _render_row(True)
    assert "radiogroup" not in html and "tabindex" not in html


# The key mapping is a pure function rather than logic inside the keydown
# listener, because the harness stubs addEventListener to a no-op: a rule
# written inside a listener cannot be tested here at all. It answers with
# the star to focus and the rating to store, or null when the key is not
# the group's to handle -- so the listener knows when to leave the event
# alone rather than swallowing Tab.

def _for_key(key, focused, current):
    return eval_js('app.ratingForKey("%s", %s, %s)'
                   % (key, focused, "null" if current is None else current))


def test_arrowing_right_moves_up_one_star_and_selects_it():
    # Selection follows focus, as it does in any radiogroup: arriving at a
    # star IS choosing it, with no second keypress to confirm.
    assert _for_key("ArrowRight", 2, 2) == {"focus": 3, "rating": 3}


def test_arrowing_left_moves_down_one_star():
    assert _for_key("ArrowLeft", 3, 3) == {"focus": 2, "rating": 2}


def test_up_and_down_mirror_right_and_left():
    assert _for_key("ArrowUp", 2, 2) == _for_key("ArrowRight", 2, 2)
    assert _for_key("ArrowDown", 2, 2) == _for_key("ArrowLeft", 2, 2)


def test_arrowing_past_the_last_star_stays_on_it():
    # Clamped rather than wrapped: wrapping turns one keypress at the top
    # into a five-star mis-rating, and this posts on every move.
    assert _for_key("ArrowRight", 5, 5) == {"focus": 5, "rating": 5}


def test_home_and_end_jump_to_the_ends():
    assert _for_key("Home", 3, 3) == {"focus": 1, "rating": 1}
    assert _for_key("End", 3, 3) == {"focus": 5, "rating": 5}


def test_activating_the_current_rating_clears_it():
    # The keyboard reading of the click that clears, so the "Clear rating"
    # label names something a keyboard user can actually do.
    assert _for_key("Enter", 3, 3) == {"focus": 3, "rating": None}


def test_activating_a_different_star_sets_it():
    assert _for_key(" ", 4, 3) == {"focus": 4, "rating": 4}


def test_a_key_the_group_does_not_own_is_left_alone():
    # Tab must still leave the group, so the listener needs to know the
    # difference between "handled" and "not mine".
    assert _for_key("Tab", 3, 3) is None
    assert _for_key("a", 3, 3) is None


def test_arrowing_down_from_an_unrated_row_rates_it_one_star():
    # Consequence of clamping, and the one place the pattern reads oddly:
    # focus starts on star 1 with nothing selected, so a LEFT arrow raises
    # the rating from none to one. Pinned deliberately -- the alternative
    # was letting it clear, which is not what a radiogroup does. Enter on
    # the current star remains the way to un-rate.
    assert _for_key("ArrowLeft", 1, None) == {"focus": 1, "rating": 1}


# render() rebuilds the table's innerHTML, so the star that had focus is
# destroyed by the very keypress that used it. The mouse never noticed;
# a keyboard user would find the second arrow key going nowhere, because
# focus had fallen back to the body. So the write restores it, the way
# closeSheet() already restores focus to the card it came from.

def _rating_run(items_json, body):
    return _driven(items_json, "dom.reset();\n" + body)


def test_rating_posts_the_new_value_and_updates_the_row():
    items = json.dumps([_item(id=1, my_rating=2)])
    out = _rating_run(items, """
      await app.applyRating(1, 3, 3);
      return {posts, rating: app.getItems()[0].my_rating};""")
    assert out["posts"][0] == {"url": "/api/items/1/rating", "body": {"rating": 3}}
    assert out["rating"] == 3


def test_rating_returns_focus_to_the_star_that_was_used():
    items = json.dumps([_item(id=1, my_rating=2)])
    out = _rating_run(items, """
      await app.applyRating(1, 3, 3);
      return dom.focused;""")
    assert any('.star[data-n="3"]' in sel and '[data-id="1"]' in sel
               for sel in out), out


def test_returning_focus_does_not_scroll_the_table():
    # Same reason the sheet passes preventScroll: the row is already where
    # the user is looking, and a scroll would move the page under them.
    items = json.dumps([_item(id=1, my_rating=2)])
    calls = _rating_run(items, """
      await app.applyRating(1, 3, 3);
      return dom.focusCalls;""")
    assert calls and all(c["preventScroll"] for c in calls), calls


def test_clearing_keeps_focus_on_the_star_that_cleared_it():
    # The star is still there after a clear -- unlit, and now labelled
    # "Rate 3 stars" -- so focus has somewhere to land.
    items = json.dumps([_item(id=1, my_rating=3)])
    out = _rating_run(items, """
      await app.applyRating(1, 3, null);
      return {posts, rating: app.getItems()[0].my_rating, focused: dom.focused};""")
    assert out["posts"][0]["body"] == {"rating": None}
    assert out["rating"] is None
    assert any('.star[data-n="3"]' in sel for sel in out["focused"])


# -- Sort headers announce the sort (#39) ------------------------------
# The active sort was conveyed by the .sort-ind glyph alone, which is
# invisible to a reader. aria-sort is the attribute made for it. As with
# the key mapping, the value is a pure function: renderSortIndicators()
# walks querySelectorAll, which the harness returns empty, so a rule
# written inside it could not be tested.

def _aria_sort(column, key="name", asc=True, search=""):
    return eval_js(
        '(() => { app.setSort("%s", %s); app.setSearch("%s");'
        '  app.setRelevance(%s); return app.ariaSortFor("%s"); })()'
        % (key, "true" if asc else "false", search,
           "true" if search else "false", column))


def test_the_sorted_column_announces_its_direction():
    assert _aria_sort("name", key="name", asc=True) == "ascending"
    assert _aria_sort("name", key="name", asc=False) == "descending"


def test_the_other_columns_announce_no_sort():
    # "none" rather than omitting the attribute: on a table that IS
    # sorted, silence on the other headers reads as "not sortable".
    assert _aria_sort("bundle", key="name", asc=True) == "none"


def test_relevance_ordering_claims_no_column():
    # The same reason the arrow is already suppressed here: the table is
    # ordered by relevance, so naming a sorted column would be a lie.
    assert _aria_sort("name", key="name", asc=True,
                      search="harbors") == "none"


# Arrow keys repeat when held, which is how a rating gets moved several
# stars at once. A write that reaches the model only after the response
# leaves the focused star reporting a stale rating for the length of a
# round trip, and the repeat recomputes from it -- pressing Right twice
# quickly moved one star, not two. So the model and the focus move first
# and the request follows. post() never inspects the response, so nothing
# was being guarded by the old order.

def _in_flight(items_json, body):
    """Run `body` with a fetch that hangs until `release()` is called."""
    return _driven(items_json, """
      let release;
      app.setFetch(() => new Promise(r => {
        release = () => r({ok: true, json: () => Promise.resolve({})});
      }));
    """ + body)


def test_the_rating_lands_before_the_request_is_answered():
    items = json.dumps([_item(id=1, my_rating=2)])
    out = _in_flight(items, """
      const p = app.applyRating(1, 3, 3);
      const duringFlight = app.getItems()[0].my_rating;
      release(); await p;
      return {duringFlight, settled: app.getItems()[0].my_rating};""")
    assert out["duringFlight"] == 3, "the row still reported the old rating"
    assert out["settled"] == 3


def test_focus_returns_before_the_request_is_answered():
    # The repeat arrives during the flight, so the star has to be back
    # under focus by then or the keypress lands on nothing.
    items = json.dumps([_item(id=1, my_rating=2)])
    out = _in_flight(items, """
      dom.reset();
      const p = app.applyRating(1, 3, 3);
      const duringFlight = [...dom.focused];
      release(); await p;
      return duringFlight;""")
    assert any('.star[data-n="3"]' in sel for sel in out), out


def test_a_write_that_never_arrives_puts_the_rating_back():
    # Optimism is only honest if it is undone when the write fails: the
    # row must not keep showing a rating the server never took.
    items = json.dumps([_item(id=1, my_rating=2)])
    # A TypeError, as a browser's fetch rejects for an unreachable server:
    # saved() reports only that, so other errors still surface as bugs.
    out = _driven(items, """
      app.setFetch(() => Promise.reject(new TypeError("offline")));
      await app.applyRating(1, 4, 4);
      return app.getItems()[0].my_rating;""")
    assert out == 2


def test_empty_keys_explains_setup_without_read_only_task_links():
    for read_only in (False, True):
        html = eval_js("""(async () => {
          app.setReadOnly(%s);
          app.setFetch(async () => ({json: async () =>
            ({total: 0, rows: [], libraries: {}})}));
          await app.loadKeys();
          return dom.writes["#keys-panel"];
        })()""" % json.dumps(read_only))
        assert "No Humble keys have been fetched yet" in html
        assert 'id="key-table-wrap" hidden' in html
        assert ('href="#/tasks"' in html) is not read_only
        assert ("catalog owner" in html) is read_only


def test_keys_filtered_empty_does_not_claim_there_are_no_keys():
    html = _with_keys('''(app.setKeyStates([]), app.renderKeys(),
                         dom.writes["#keys-panel"])''')
    assert "No keys match these filters" in html
    assert "No Humble keys have been fetched" not in html
    assert 'id="key-table-wrap" hidden' in html


def test_keys_all_matched_does_not_ask_for_a_new_import():
    html = eval_js("""(async () => {
      app.setFetch(async () => ({json: async () => ({total: 2,
        counts: {matched: 2}, rows: [],
        libraries: {steam: {count: 2, imported_at: "2026-01-01"}}})}));
      await app.loadKeys();
      return dom.writes["#keys-panel"];
    })()""")
    assert "All reported keys match an imported game library" in html
    assert 'href="#/tasks"' not in html


def test_maintenance_all_clear_is_replaced_when_review_work_arrives():
    result = eval_js("""(async () => {
      const review = [];
      app.setFetch(async (url) => ({json: async () =>
        url === "/api/review" ? {items: review} :
        url === "/api/duplicates" ? {groups: []} :
        url === "/api/stats" ? {total: 0, sections: []} : {items: []}}));
      await app.load();
      const empty = [dom.writes["#review-panel"], dom.writes["#dupes-panel"]];
      review.push({id: 1, name: "The Quiet Harbor: A Novel",
                   status: "review", type: "ebook", candidates: []});
      await app.loadReview();
      return {empty, populated: dom.writes["#review-panel"]};
    })()""")
    assert "All clear" in result["empty"][0]
    assert "No suggested duplicate groups" in result["empty"][1]
    assert "1 item needs review" in result["populated"]
    assert "All clear" not in result["populated"]


# -- The panel counts the rows the table shows (#43) -------------------
# The counting used to live only in stats.py and arrive over /api/stats,
# which is why the panel could only ever describe the whole catalog. It
# now runs in the browser over the filtered rows, so there ARE two
# implementations -- and this is what stops them drifting: one fixture,
# both implementations, asserted equal field for field. It is the same
# invariant the probe battery pins for the route, moved to the pair that
# can now disagree.

def _py_report(items):
    """stats.report reshaped into the JSON shape the viewer renders."""
    sections, total = stats.report(items)
    return {"total": total,
            "sections": [{"key": key, "label": label,
                          "rows": [{"label": rl, "count": c} for rl, c in rows]}
                         for key, label, rows in sections]}


def _js_report(items):
    return eval_js("app.statsReport(%s)" % json.dumps(items))


def test_the_browser_counts_agree_with_stats_py():
    items = [_item(id=1), _item(id=2, type="audiobook", my_rating=None),
             _item(id=3, type="comic", read_status="read", status="pending"),
             _item(id=4, type="music", my_rating=5, genre=["Fantasy", "Epic"])]
    assert _js_report(items) == _py_report(items)


def test_they_agree_on_a_value_outside_the_vocabulary():
    # stats.py counts it nowhere rather than inventing a row, so a section
    # need not sum to the total. The browser must be as silent about it.
    items = [_item(id=1, type="sheet music"), _item(id=2, status="invented")]
    assert _js_report(items) == _py_report(items)


def test_they_agree_when_read_status_is_missing_entirely():
    # A partial payload from an older server: stats.py defaults it to
    # "unread" via _tally's `default`, and nothing else does.
    items = [_item(id=1)]
    del items[0]["read_status"]
    assert _js_report(items) == _py_report(items)


def test_they_agree_on_the_gaps():
    items = [_item(id=1, my_rating=None, cover_path=None, source_url=None),
             _item(id=2, my_rating=3, cover_path="covers/a.jpg",
                   source_url="https://example.invalid/a")]
    assert _js_report(items) == _py_report(items)


def test_they_agree_on_a_genre_tie():
    # Genres sort by count descending, ties broken alphabetically, so the
    # order is total. A JS sort that left ties in insertion order would
    # pass every count assertion and fail this one.
    items = [_item(id=1, genre=["Westerns"]), _item(id=2, genre=["Epic"]),
             _item(id=3, genre=["Fantasy", "Epic"])]
    assert _js_report(items) == _py_report(items)


def test_they_agree_on_an_empty_catalog():
    assert _js_report([]) == _py_report([])


def _panel_after(items_json, setup=""):
    """The #stats-panel HTML after `setup` and a render."""
    return eval_js("""(async () => {
             dom.reset();
             app.setFetch(() => Promise.resolve(
               {ok: true, json: () => Promise.resolve({})}));
             app.setItems(%s);
             %s
             app.render();
             return dom.writes["#stats-panel"];
           })()""" % (items_json, setup))


_MIXED = json.dumps([
    _item(id=1, type="ebook", genre=["Fantasy"]),
    _item(id=2, type="ebook", genre=["Fantasy"]),
    _item(id=3, type="ebook", genre=["Westerns"]),
    _item(id=4, type="comic", genre=["Fantasy"]),
])


def test_the_panel_counts_only_the_rows_the_table_is_showing():
    # Filtered to Fantasy: two of the three e-books and the comic. The
    # panel used to answer for the whole catalog and say three e-books.
    html = _panel_after(_MIXED, 'app.chipFilters.genre.chips = ["Fantasy"];')
    block = html[html.index("stat-type"):html.index("stat-rating")]
    assert ">2<" in block, block
    assert ">3<" not in block, block


def test_the_panel_total_agrees_with_the_toolbar():
    # The complaint that opened #43: a panel reading "N items -- overview"
    # beside a toolbar reading "3 / 4 items".
    html = _panel_after(_MIXED, 'app.chipFilters.genre.chips = ["Fantasy"];')
    assert "3 items" in html, html[:200]


def test_clearing_the_filter_puts_the_whole_catalog_back():
    html = _panel_after(_MIXED)
    assert "4 items" in html, html[:200]


def test_a_filter_matching_nothing_hides_the_panel():
    # Reached through a filter now, but the same rule the empty catalog
    # already had: with no rows there is nothing to summarise, and the
    # table's own empty state is what says so. What must NOT happen is the
    # panel keeping the counts from before the filter.
    out = eval_js("""(() => {
             dom.reset();
             app.setItems(%s);
             app.chipFilters.genre.chips = ["Nothing"];
             app.render();
             return {written: dom.writes["#stats-panel"] ?? null,
                     total: app.getStatsData().total};
           })()""" % _MIXED)
    assert out["total"] == 0
    assert out["written"] is None, out["written"]


def test_a_single_row_is_summarised_in_the_singular():
    # "1 items" was unreachable while the panel counted the whole catalog
    # and became ordinary once it counts a filtered slice.
    html = _panel_after(json.dumps([_item(id=1)]))
    assert "1 item —" in html, html[:120]
    assert "1 items" not in html


def test_manual_merge_picker_is_reachable_with_no_suggested_duplicates():
    # The picker lived only inside a panel that was hidden whenever
    # /api/duplicates returned no groups. Picking a pair is the only thing
    # that set manualPair.shown, so the first pick could never happen: the
    # case the detector misses was exactly the case with no way to merge.
    result = eval_js("""(async () => {
      app.setFetch(async (url) => ({json: async () =>
        url === "/api/duplicates" ? {groups: []} :
        url === "/api/review" ? {items: []} :
        url === "/api/stats" ? {total: 0, sections: []} : {items: []}}));
      await app.load();
      const panel = document.querySelector("#dupes-panel");
      return {hidden: panel.hidden, html: dom.writes["#dupes-panel"]};
    })()""")
    assert result["hidden"] is False
    assert 'id="dupe-a"' in result["html"]
    assert 'id="dupe-b"' in result["html"]


def test_empty_duplicates_summary_says_so_and_points_to_the_picker():
    # The summary is all a collapsed panel shows. "0 possible duplicate
    # groups" gave no reason to open it, and the manual picker is inside.
    # No warning sign either: nothing suggested is the good outcome.
    html = eval_js("""(async () => {
      app.setFetch(async (url) => ({json: async () =>
        url === "/api/duplicates" ? {groups: []} :
        url === "/api/review" ? {items: []} :
        url === "/api/stats" ? {total: 0, sections: []} : {items: []}}));
      await app.load();
      return dom.writes["#dupes-panel"];
    })()""")
    summary = html.split("<summary>")[1].split("</summary>")[0]
    assert "No suggested duplicate groups" in summary
    assert "by hand" in summary
    assert "&#9888;" not in summary


def test_duplicates_panel_drops_its_warning_look_only_when_nothing_is_suggested():
    # The panel is amber because suggested duplicates need the owner's
    # attention. Always showing it (#71) made the amber say "warning" when
    # there is nothing to act on, so the empty state gets a neutral class
    # -- and loses it again once a group arrives.
    result = eval_js("""(async () => {
      let groups = [];
      app.setFetch(async (url) => ({json: async () =>
        url === "/api/duplicates" ? {groups} :
        url === "/api/review" ? {items: []} :
        url === "/api/stats" ? {total: 0, sections: []} : {items: []}}));
      const panel = document.querySelector("#dupes-panel");
      await app.load();
      const empty = panel.classList.contains("dupes-none");
      groups = [[
        {id: 1, name: "Amber Hollow", type: "ebook", bundles: []},
        {id: 2, name: "Amber Hollow", type: "ebook", bundles: []}]];
      await app.load();
      return {empty, populated: panel.classList.contains("dupes-none")};
    })()""")
    assert result == {"empty": True, "populated": False}


def test_bundle_guidance_disappears_after_either_preview():
    for method, report in (("previewBundle", _BUNDLE_REPORT),
                           ("previewChoice", _CHOICE_REPORT)):
        result = eval_js("""(async () => {
          app.renderBundlePreview();
          app.renderChoicePreview();
          const hint = document.querySelector("#bundle-empty");
          const before = !!hint.hidden;
          app.setFetch(async () => ({ok: true, json: async () => (%s)}));
          await app.%s("https://example.test/bundle");
          app.renderBundlePreview();
          app.renderChoicePreview();
          return {before, after: !!hint.hidden};
        })()""" % (json.dumps(report), method))
        assert result == {"before": False, "after": True}


def test_keys_text_filter_matches_title_and_store_without_changing_library_search():
    result = _with_keys('''(() => {
      app.setSearch("a separate library query");
      const search = document.querySelector("#keys-search");
      search.value = "  AMBER  ";
      const title = app.shownKeys().map(r => r.product);
      search.value = "steam";
      const store = app.shownKeys().map(r => r.store);
      app.setKeyStates([]);
      const none = app.shownKeys().length;
      app.setKeyStates(["unredeemed", "uncertain"]);
      search.value = "does-not-exist";
      const missing = app.shownKeys().length;
      search.value = "";
      return {title, store, none, missing, reset: app.shownKeys().length,
              library: document.querySelector("#search").value};
    })()''')
    assert result["title"] == ["Amber Hollow"]
    assert result["store"] and set(result["store"]) == {"steam"}
    assert result["none"] == result["missing"] == 0
    assert result["reset"] == 2
    assert result["library"] == "a separate library query"


def test_library_search_is_hidden_outside_library_and_restored_on_return():
    result = eval_js('''(() => {
      app.setSearch("retained query");
      const hidden = ["keys", "bundles", "maintenance", "tasks", "library"].map(id => {
        app.showSection(id);
        return document.querySelector("#search-row").hidden;
      });
      return {hidden, query: document.querySelector("#search").value};
    })()''')
    assert result == {"hidden": [True, True, True, True, False], "query": "retained query"}


def test_keys_emptied_by_the_search_box_does_not_blame_the_state_chips():
    # The chips are still all on here: the only thing narrowing the list
    # is the text box, so pointing at "another state above" sends the user
    # to the one control that cannot bring a row back.
    html = _with_keys('''(() => {
      document.querySelector("#keys-search").value = "zzz-no-such-key";
      app.renderKeys();
      return dom.writes["#keys-panel"];
    })()''')
    assert "No keys match that search" in html
    assert "Try another state above" not in html
    assert "No Humble keys have been fetched" not in html
    assert 'id="key-table-wrap" hidden' in html


def test_keys_emptied_by_search_and_chips_together_names_both_controls():
    # "amber" alone matches a row and the uncheckable chip alone matches a
    # row; it is only their intersection that is empty, so neither control
    # can be blamed on its own and the message says so.
    html = _with_keys('''(() => {
      document.querySelector("#keys-search").value = "amber";
      app.setKeyStates(["uncheckable"]);
      app.renderKeys();
      return dom.writes["#keys-panel"];
    })()''')
    assert "No keys match that search in the states shown" in html
    assert "Clear the box to see all keys" not in html


def test_keys_emptied_by_chips_alone_still_points_at_the_states():
    # The search box holds a query that matches on its own, and the chips
    # match nothing: the search is answerable, the chips are not.
    html = _with_keys('''(() => {
      document.querySelector("#keys-search").value = "amber";
      app.setKeyStates([]);
      app.renderKeys();
      return dom.writes["#keys-panel"];
    })()''')
    assert "No keys match these filters. Try another state above" in html
    assert "that search" not in html


# ---- Coalescing renders while typing (#52) --------------------------------
# Measured before building this: render() rebuilds the whole <tbody> through
# innerHTML at roughly 70us per row, so at a few thousand rows one keystroke
# costs 100-200ms and a burst of them queues a full rebuild each. visible()
# is not the cost -- fuzzy scoring the whole catalog runs in under 2ms.

def _burst(body):
    """Run `body` with frames and timers captured instead of scheduled."""
    return eval_js("""(() => {
      const cancelled = {frame: 0, timer: 0};
      const frames = [];
      const timers = [];
      globalThis.requestAnimationFrame = (fn) => { frames.push(fn); return frames.length; };
      globalThis.cancelAnimationFrame = () => { cancelled.frame += 1; };
      globalThis.setTimeout = (fn, ms) => { timers.push([fn, ms]); return timers.length; };
      globalThis.clearTimeout = () => { cancelled.timer += 1; };
      app.setItems(%s);
      dom.reset();
      return (%s);
    })()""" % (json.dumps([_item(id=1, name="Axebearer")]), body))


def test_a_burst_of_keystrokes_coalesces_into_one_render():
    result = _burst("""(() => {
      for (let i = 0; i < 6; i++) app.scheduleRender();
      const duringBurst = dom.writes["#count:text"] ?? null;
      frames.forEach((fn) => fn());
      return {framesAsked: frames.length, duringBurst,
              afterFrame: dom.writes["#count:text"] ?? null};
    })()""")
    # Six keystrokes, one frame asked for, and nothing drawn until it comes.
    assert result["framesAsked"] == 1
    assert result["duringBurst"] is None
    assert result["afterFrame"] is not None


def test_a_render_still_arrives_when_frames_never_come():
    # The trap openSheet already documents: requestAnimationFrame does not
    # fire in a hidden or throttled tab. A frame-only debounce would leave
    # the table showing the result of a query the box no longer holds.
    result = _burst("""(() => {
      app.scheduleRender();
      const beforeTimer = dom.writes["#count:text"] ?? null;
      timers.forEach(([fn]) => fn());       // the frame never came; the timer did
      return {timersSet: timers.length, beforeTimer,
              afterTimer: dom.writes["#count:text"] ?? null};
    })()""")
    assert result["timersSet"] == 1
    assert result["beforeTimer"] is None
    assert result["afterTimer"] is not None


def test_whichever_arrives_first_cancels_the_other_and_renders_once():
    result = _burst("""(() => {
      app.scheduleRender();
      frames.forEach((fn) => fn());         // frame wins
      const afterFrame = dom.writes["#count:text"];
      dom.reset();
      timers.forEach(([fn]) => fn());       // the loser must be a no-op
      return {afterFrame, afterStaleTimer: dom.writes["#count:text"] ?? null,
              cancelledTimer: cancelled.timer};
    })()""")
    assert result["afterFrame"] is not None
    assert result["afterStaleTimer"] is None
    assert result["cancelledTimer"] == 1


def test_a_later_keystroke_schedules_a_fresh_render():
    # The handle has to clear when it fires, or the table freezes after
    # the first render of the session.
    result = _burst("""(() => {
      app.scheduleRender();
      frames.forEach((fn) => fn());
      dom.reset();
      app.scheduleRender();
      frames.slice(1).forEach((fn) => fn());
      return {framesAsked: frames.length,
              rendered: dom.writes["#count:text"] ?? null};
    })()""")
    assert result["framesAsked"] == 2
    assert result["rendered"] is not None


# ---- Capping the rendered rows (#52) ---------------------------------------
# The debounce coalesces a burst, but each render still pays ~70us a row
# for every row in the DOM, and a table that size also makes any layout read
# (the search box's autocomplete positioning) cost tens of milliseconds. So
# only the first ROW_CAP rows are drawn, with a line that says so.

def _capped(n, body, narrow=False):
    """Render n items (names "Item 1".."Item n"), then evaluate `body`.

    The catalog is built inside the script from one template item: n
    serialised items overflow the command line on Windows.
    """
    return eval_js("""(() => {
      %s
      const base = %s;
      app.setItems(Array.from({length: %d},
        (_, k) => ({...base, id: k + 1, name: `Item ${k + 1}`})));
      app.setSort("name", true);
      app.render();
      return (%s);
    })()""" % ("globalThis.matchMedia = () => ({matches: true});" if narrow else "",
               json.dumps(_item()), n, body))


def _rows(html):
    return html.count("<tr")


def test_a_long_list_draws_only_the_first_rows_and_says_so():
    result = _capped(250, """({cap: app.ROW_CAP,
                              table: dom.writes["#catalog tbody"],
                              count: dom.writes["#count:text"]})""")
    cap = result["cap"]
    assert cap < 250
    # the cap's rows plus the one line saying what was left out
    assert _rows(result["table"]) == cap + 1
    assert f"first {cap} of 250" in result["table"]
    assert 'class="show-all"' in result["table"]
    # The count is of what matched, not of what was drawn: the bulk bar and
    # the export act on every matching row, and the count must agree.
    assert result["count"].startswith("250 / 250")


def test_a_list_at_the_cap_draws_every_row_and_no_more_line():
    table = _capped(200, 'dom.writes["#catalog tbody"]')
    assert eval_js("app.ROW_CAP") == 200
    assert _rows(table) == 200
    assert "show-all" not in table


def test_show_all_draws_every_row_and_moves_focus_to_the_first_new_one():
    result = _capped(250, """(() => {
      dom.reset();
      app.showAllRows();
      return {table: dom.writes["#catalog tbody"], focused: dom.focused};
    })()""")
    assert _rows(result["table"]) == 250
    assert "show-all" not in result["table"]
    # The button removes itself; the keyboard lands where reading continues,
    # not on <body>.
    assert result["table"].count("data-revealed") == 1
    assert result["focused"][-1] == "#catalog tbody [data-revealed]"


def test_redrawing_the_same_view_keeps_it_expanded():
    # Rating a star or saving an edit re-renders; neither changed what the
    # list is of, so neither may snap it back to the cap.
    table = _capped(250, """(() => {
      app.showAllRows();
      app.render();
      return dom.writes["#catalog tbody"];
    })()""")
    assert _rows(table) == 250


def test_a_new_query_collapses_an_expanded_list():
    # Typing is the hot path the cap exists for: an expanded list must not
    # make every later keystroke pay for the whole catalog again.
    table = _capped(250, """(() => {
      app.showAllRows();
      app.setSearch("Item");
      app.render();
      return dom.writes["#catalog tbody"];
    })()""")
    assert _rows(table) == eval_js("app.ROW_CAP") + 1


def test_the_phone_cards_are_capped_too():
    result = _capped(250, """(() => {
      const before = dom.writes["#card-list"];
      app.showAllRows();
      return {before, after: dom.writes["#card-list"], focused: dom.focused};
    })()""", narrow=True)
    cap = eval_js("app.ROW_CAP")
    assert result["before"].count("<article") == cap
    assert f"first {cap} of 250" in result["before"]
    assert result["after"].count("<article") == 250
    assert result["focused"][-1] == "#card-list [data-revealed]"


def test_the_bulk_target_is_every_matching_row_not_only_the_drawn_ones():
    state = _capped(250, "app.shownRows()")
    assert state["count"] == 250


def test_resorting_an_expanded_list_keeps_it_expanded():
    # A header click reorders the same set; the user asked to see all of it.
    table = _capped(250, """(() => {
      app.showAllRows();
      app.setSort("name", false);
      app.render();
      return dom.writes["#catalog tbody"];
    })()""")
    assert _rows(table) == 250


# ---- Restoring filters on reload (#44) --------------------------------------
# Restored behind a banner, never silently: a table that comes up missing
# rows for a reason two scrolls away reads as data loss. Stored locally,
# never in the URL, which would write author and tag names into history.

def _filters(body):
    """Run `body` against a fresh store and a small catalog."""
    return eval_js("""(() => {
      const store = globalThis.localStorage;
      store.removeItem("hc-filters");
      app.setItems(%s);
      return (%s);
    })()""" % (json.dumps([_item(id=1, name="Axebearer", type="ebook"),
                           _item(id=2, name="Brightwater", type="comic")]),
               body))


def test_a_render_with_filters_set_stores_them():
    stored = _filters("""(() => {
      app.setSearch("axe");
      document.querySelector("#f-type").value = "ebook";
      app.chipFilters.genre.chips = ["Fantasy"];
      app.render();
      return JSON.parse(localStorage.getItem("hc-filters"));
    })()""")
    assert stored["q"] == "axe"
    assert stored["type"] == "ebook"
    assert stored["chips"]["genre"]["chips"] == ["Fantasy"]


def test_an_unfiltered_render_leaves_nothing_stored():
    # Otherwise clearing every filter would still bring up the banner on
    # the next visit, offering to reset a view that is already the default.
    stored = _filters("""(() => {
      localStorage.setItem("hc-filters", '{"q":"old"}');
      app.clearAllFilters();
      app.render();
      return localStorage.getItem("hc-filters");
    })()""")
    assert stored is None


def test_restoring_applies_the_stored_filters_and_raises_the_banner():
    result = _filters("""(() => {
      localStorage.setItem("hc-filters", JSON.stringify({
        q: "axe", type: "ebook", flag: "", rating: "", status: ["reading"],
        chips: {genre: {chips: ["Fantasy"], mode: "any", text: ""}}}));
      const restored = app.restoreFilters();
      app.render();
      return {restored, q: document.querySelector("#search").value,
              type: document.querySelector("#f-type").value,
              genre: app.chipFilters.genre.chips, mode: app.chipFilters.genre.mode,
              banner: document.querySelector("#restored-banner").hidden,
              count: dom.writes["#count:text"]};
    })()""")
    assert result["restored"] is True
    assert result["q"] == "axe"
    assert result["type"] == "ebook"
    assert result["genre"] == ["Fantasy"]
    assert result["mode"] == "any"
    assert result["banner"] is False


def test_nothing_stored_means_no_banner():
    result = _filters("""(() => {
      const restored = app.restoreFilters();
      app.render();
      return {restored, banner: document.querySelector("#restored-banner").hidden};
    })()""")
    assert result["restored"] is False
    assert result["banner"] is True


def test_unusable_stored_state_restores_nothing():
    # Stored state outlives renames by months, like hc-export-columns: every
    # way of being unusable collapses to the unfiltered default, never to
    # a half-applied filter.
    for raw in ['{not json', '[]', '"axe"', '{"chips": 5}',
                '{"q": 42, "status": "reading"}']:
        result = _filters("""(() => {
          localStorage.setItem("hc-filters", %s);
          return {restored: app.restoreFilters(),
                  q: document.querySelector("#search").value};
        })()""" % json.dumps(raw))
        assert result == {"restored": False, "q": ""}, raw


def test_restoring_drops_what_no_longer_exists_and_keeps_the_rest():
    result = _filters("""(() => {
      localStorage.setItem("hc-filters", JSON.stringify({
        q: "axe", status: ["reading", "shelved"],
        chips: {genre: {chips: ["Fantasy", 7], mode: "sideways", text: 3},
                gone_field: {chips: ["x"]}}}));
      app.restoreFilters();
      return {status: [...app.getStatusFilter()],
              genre: app.chipFilters.genre.chips, mode: app.chipFilters.genre.mode,
              text: app.chipFilters.genre.text};
    })()""")
    assert result["status"] == ["reading"]
    assert result["genre"] == ["Fantasy"]
    assert result["mode"] == "all"       # the field's own default
    assert result["text"] == ""


def test_changing_a_filter_after_restoring_lowers_the_banner():
    # The banner describes what was brought back. Once the user has moved
    # on from that view, it is describing something no longer on screen.
    banner = _filters("""(() => {
      localStorage.setItem("hc-filters", '{"q": "axe"}');
      app.restoreFilters();
      app.render();
      app.setSearch("bright");
      app.render();
      return document.querySelector("#restored-banner").hidden;
    })()""")
    assert banner is True


def test_start_fresh_clears_everything_the_banner_restored():
    result = _filters("""(() => {
      localStorage.setItem("hc-filters", JSON.stringify({q: "axe", type: "ebook"}));
      app.restoreFilters();
      app.render();
      app.startFresh();
      return {q: document.querySelector("#search").value,
              type: document.querySelector("#f-type").value,
              banner: document.querySelector("#restored-banner").hidden,
              stored: localStorage.getItem("hc-filters"),
              count: dom.writes["#count:text"]};
    })()""")
    assert result["q"] == ""
    assert result["type"] == ""
    assert result["banner"] is True
    assert result["stored"] is None
    assert result["count"].startswith("2 / 2")


def test_the_lan_viewer_neither_stores_nor_restores():
    # The phone does not hold catalog.db, so storage there is not "local to
    # the machine that already has the library": it would leave author and
    # tag names on a device that paired once.
    result = _filters("""(() => {
      app.setReadOnly(true);
      localStorage.setItem("hc-filters", '{"q": "axe"}');
      const restored = app.restoreFilters();
      app.setSearch("bright");
      app.render();
      const stored = localStorage.getItem("hc-filters");
      app.setReadOnly(false);
      return {restored, stored};
    })()""")
    assert result["restored"] is False
    assert result["stored"] == '{"q": "axe"}'   # untouched, neither read nor written


# -- A failed check never leaves the previous result up (#88) -----------
# The response was parsed before anything was drawn, so a reply that was
# not JSON (a 500 page) or a request that never arrived (the server had
# stopped) threw before the renderer ran, and the panel went on showing
# the PREVIOUS bundle under the newly pasted URL.
_FAILURES = {
    "non-JSON 500": """() => Promise.resolve({ok: false, status: 500,
        json: () => Promise.reject(new SyntaxError("Unexpected token <"))})""",
    "unreachable server": """() => Promise.reject(
        new TypeError("Failed to fetch"))""",
}


@pytest.mark.parametrize("failure", sorted(_FAILURES))
def test_a_failed_bundle_check_replaces_the_previous_result(failure):
    html = eval_js("""(async () => {
      app.setFetch(() => Promise.resolve(
        {ok: true, json: () => Promise.resolve(%s)}));
      await app.previewBundle("https://www.humblebundle.com/books/a");
      app.setFetch(%s);
      await app.previewBundle("https://www.humblebundle.com/books/b");
      return dom.writes["#bundle-panel"];
    })()""" % (json.dumps(_BUNDLE_REPORT), _FAILURES[failure]))
    assert _BUNDLE_REPORT["name"] not in html
    assert "bundle-error" in html


@pytest.mark.parametrize("failure", sorted(_FAILURES))
def test_a_failed_choice_check_replaces_the_previous_result(failure):
    html = eval_js("""(async () => {
      app.setFetch(() => Promise.resolve(
        {ok: true, json: () => Promise.resolve(%s)}));
      await app.previewChoice();
      app.setFetch(%s);
      await app.previewChoice();
      return dom.writes["#choice-panel"];
    })()""" % (json.dumps(_CHOICE_REPORT), _FAILURES[failure]))
    assert _CHOICE_REPORT["name"] not in html
    assert "bundle-error" in html


# -- A check in flight says so, and runs once (#89) ---------------------
# The button stayed enabled and unchanged until the answer arrived, so a
# slow Choice check looked dead and a second click sent a second POST.
_IN_FLIGHT = {
    "bundle": ("#bundle-go",
               "previewBundle('https://www.humblebundle.com/books/a')",
               "Check bundle", _BUNDLE_REPORT),
    "choice": ("#choice-go", "previewChoice()", "Check", _CHOICE_REPORT),
}


@pytest.mark.parametrize("which", sorted(_IN_FLIGHT))
def test_a_check_in_flight_disables_its_button_and_runs_once(which):
    button, call, label, report = _IN_FLIGHT[which]
    result = eval_js("""(async () => {
      let calls = 0;
      const pending = [];
      const answer = (v) => pending.forEach((r) => r(v));
      app.setFetch(() => { calls += 1;
        return new Promise((r) => { pending.push(r); }); });
      const btn = document.querySelector(%(button)s);
      const first = app.%(call)s;
      const second = app.%(call)s;
      const during = {calls, disabled: btn.disabled,
                      label: dom.writes[%(button)s + ":text"]};
      answer({ok: true, json: () => Promise.resolve(%(report)s)});
      await first; await second;
      return {during, calls, disabled: btn.disabled,
              label: dom.writes[%(button)s + ":text"]};
    })()""" % {"button": json.dumps(button), "call": call,
               "report": json.dumps(report)})
    assert result["during"] == {"calls": 1, "disabled": True,
                                "label": "Checking…"}
    assert result["calls"] == 1
    assert result["disabled"] is False
    assert result["label"] == label


def test_a_failed_check_still_re_enables_its_button():
    disabled = eval_js("""(async () => {
      app.setFetch(() => Promise.reject(new TypeError("Failed to fetch")));
      await app.previewBundle("https://www.humblebundle.com/books/a");
      return document.querySelector("#bundle-go").disabled;
    })()""")
    assert disabled is False


# -- A finished job refreshes what it changed (#100) --------------------
# pollJobs noticed a job finishing but reloaded only the snapshot list,
# so Library, Maintenance and Keys went on showing the catalog from
# before the fetch or enrich until the page was reloaded by hand.
def _last_poll_fetches(*lasts):
    """The URLs the LAST of len(lasts) pollJobs() calls fetched.

    Entry i of `lasts` is what /api/jobs reports as `last` on poll i.
    """
    return eval_js("""(async () => {
      const lasts = %s;
      let i = 0, seen = [];
      app.setFetch((url) => { seen.push(url); return Promise.resolve({
        json: () => Promise.resolve(
          url === "/api/jobs" ? {running: null, progress: [], log: [],
                                 last: lasts[i]}
          : url === "/api/backups" ? {backups: []}
          : url === "/api/stats" ? {total: 0, sections: []}
          : url === "/api/duplicates" ? {groups: []}
          : {items: [], rows: [], libraries: {}})}); });
      for (i = 0; i < lasts.length; i++) {
        seen = [];
        await pollJobs();
      }
      return seen;
    })()""" % json.dumps(list(lasts)))


def _finished(command):
    return {"command": command, "state": "done", "exit_code": 0,
            "finished_at": "2026-09-26T10:00:00+00:00"}


def test_a_job_finishing_while_the_page_watches_reloads_the_catalog():
    assert "/api/items" in _last_poll_fetches(None, _finished("enrich"))


def test_a_finished_backup_reloads_only_the_snapshot_list():
    seen = _last_poll_fetches(None, _finished("backup"))
    assert "/api/items" not in seen
    assert "/api/backups" in seen


def test_the_first_poll_does_not_reload_for_a_job_that_ended_earlier():
    # A job that finished before this page loaded is already in what the
    # page's own load() fetched; reloading for it again is pure waste.
    assert "/api/items" not in _last_poll_fetches(_finished("enrich"))


# -- A viewer with no terminal says so, instead of arming a dead card (#98)
# The three "uses the terminal" cards used to arm and fire whatever the
# server could do; a detached viewer accepted the request and never came
# back. Now /api/jobs says whether a handoff is possible, and the page
# shows the command to run instead.

_TERMINAL = ("login", "reset", "restore")


def _task_html(available):
    return eval_js("""(app.setHandoffAvailable(%s), app.renderTasks(),
                       dom.writes['#task-cards'])""" % json.dumps(available))


def _card(html, command):
    """The markup of the card whose Run button runs `command`."""
    cards = html.split('<div class="task-card')
    return next(c for c in cards if f'data-command="{command}"' in c)


@pytest.mark.parametrize("command", _TERMINAL)
def test_without_a_terminal_each_terminal_card_is_disabled(command):
    card = _card(_task_html(False), command)
    assert re.search(r"<button[^>]*\bdisabled\b", card)
    assert f"python -m humble_catalog {command}" in card


@pytest.mark.parametrize("command", _TERMINAL)
def test_with_a_terminal_the_cards_stay_live(command):
    card = _card(_task_html(True), command)
    assert not re.search(r"<button[^>]*\bdisabled\b", card)
    assert "no terminal" not in card


def test_other_cards_are_unaffected_without_a_terminal():
    card = _card(_task_html(False), "harvest")
    assert not re.search(r"<button[^>]*\bdisabled\b", card)


def test_a_poll_reporting_no_terminal_redraws_the_cards():
    html = eval_js("""(async () => {
      app.setHandoffAvailable(true);
      app.renderTasks();
      app.setFetch((url) => Promise.resolve({json: () => Promise.resolve(
        url === "/api/backups" ? {backups: []}
        : {running: null, progress: [], log: [], last: null,
           handoff: {available: false, generation: 0, pending: null,
                     last: null}})}));
      await pollJobs();
      return dom.writes['#task-cards'];
    })()""")
    assert "python -m humble_catalog reset" in _card(html, "reset")


def test_an_expired_session_without_a_terminal_names_the_command():
    html = eval_js("""renderJobPanel({
      running: null, progress: [],
      handoff: {available: false, generation: 0, pending: null, last: null},
      log: ["HumbleBundle session expired -- run "
            + "'python -m humble_catalog login', then try again."],
      last: {command: "extract", state: "failed", exit_code: 1,
             finished_at: "2026-09-26T00:01:00+00:00"}})""")
    assert 'data-handoff="1"' not in html
    assert "python -m humble_catalog login" in html


# -- The empty Library walks a first run through (#99) -------------------
# "run Fetch new bundles in Tasks" was the whole guidance, and a fetch with
# no saved login fails. The checklist says the order, and ticks from
# /api/setup what is already done.

def _first_run(setup, available=True, read_only=False, narrow=False):
    return eval_js("""(() => {
      dom.reset();
      app.setReadOnly(%s);
      app.setHandoffAvailable(%s);
      app.setSetupState(%s);
      app.setItems([]);
      app.setSearch("");
      globalThis.matchMedia = () => ({matches: %s});
      app.render();
      const out = dom.writes[%s];
      app.setReadOnly(false);
      app.setHandoffAvailable(true);
      app.setSetupState(null);
      delete globalThis.matchMedia;
      return out;
    })()""" % (json.dumps(read_only), json.dumps(available),
               json.dumps(setup), json.dumps(narrow),
               json.dumps("#card-list" if narrow else "#catalog tbody")))


_NOTHING_DONE = {"login_saved": False, "game_stores": 0}


def _steps(html):
    """Each checklist step's markup, in order."""
    return html.split("<li")[1:]


def test_a_first_run_lists_login_then_fetch_then_the_extras():
    steps = _steps(_first_run(_NOTHING_DONE))
    assert len(steps) == 3
    assert "Log in" in steps[0]
    assert "Update everything" in steps[1]
    assert "game libraries" in steps[2] and "API keys" in steps[2]


def test_login_is_the_handoff_button_when_a_terminal_is_there():
    login = _steps(_first_run(_NOTHING_DONE))[0]
    assert 'data-command="login"' in login and 'data-handoff="1"' in login


def test_login_names_the_command_when_there_is_no_terminal():
    login = _steps(_first_run(_NOTHING_DONE, available=False))[0]
    assert 'data-handoff' not in login
    assert "python -m humble_catalog login" in login


def test_nothing_is_ticked_on_a_first_run():
    assert 'data-done' not in _first_run(_NOTHING_DONE)


def test_a_saved_login_is_ticked():
    steps = _steps(_first_run({"login_saved": True, "game_stores": 0}))
    assert 'data-done="1"' in steps[0]
    assert 'data-done' not in steps[1] + steps[2]


def test_imported_games_are_ticked():
    steps = _steps(_first_run({"login_saved": False, "game_stores": 2}))
    assert 'data-done="1"' in steps[2]
    assert 'data-done' not in steps[0] + steps[1]


def test_the_checklist_links_to_tasks():
    assert 'href="#/tasks"' in _first_run(_NOTHING_DONE)


def test_the_narrow_card_list_gets_the_checklist_too():
    assert len(_steps(_first_run(_NOTHING_DONE, narrow=True))) == 3


def test_the_lan_viewer_gets_no_checklist():
    # It has no Tasks section, no handoff and no /api/setup.
    html = _first_run(_NOTHING_DONE, read_only=True)
    assert "<li" not in html and "Tasks" not in html


def test_without_setup_state_the_line_still_points_to_tasks():
    # /api/setup failed, or has not answered yet.
    html = _first_run(None)
    assert "<li" not in html and "Update everything" in html


def _load_fetches(items, setup_fails=False):
    return eval_js("""(async () => {
      dom.reset();
      const seen = [];
      app.setFetch((url) => {
        seen.push(url);
        if (url === "/api/setup" && %s)
          return Promise.reject(new Error("down"));
        const body = url === "/api/items" ? {items: %s}
          : url === "/api/setup" ? {login_saved: true, game_stores: 0}
          : {};
        return Promise.resolve({json: () => Promise.resolve(body)});
      });
      await app.load();
      return {seen, tbody: dom.writes["#catalog tbody"]};
    })()""" % (json.dumps(setup_fails), json.dumps(items)))


def test_load_asks_for_setup_state_only_when_the_catalog_is_empty():
    assert "/api/setup" in _load_fetches([])["seen"]
    full = [_item(id=1, name="A Quiet Life in Harbors")]
    assert "/api/setup" not in _load_fetches(full)["seen"]


def test_load_draws_the_checklist_from_setup_state():
    tbody = _load_fetches([])["tbody"]
    assert 'data-done="1"' in _steps(tbody)[0]


def test_a_failed_setup_fetch_still_draws_the_empty_line():
    tbody = _load_fetches([], setup_fails=True)["tbody"]
    assert "No items in the catalog yet" in tbody and "<li" not in tbody


# -- The tier table reads as a table (#91) -------------------------------
# It had no header row and stretched across the page: price at the left
# edge, "owned" ~400 px away, "new" ~600 px. Now compact, labelled, and
# each tier carries a small owned/new bar. Counts only -- never a
# price-per-item figure (#13).

def _tier_table(report=None):
    html = _render_bundle(report or _BUNDLE_REPORT)
    start = html.index('<table class="bundle-tiers">')
    return html[start:html.index("</table>", start)]


def test_the_tier_table_has_a_header_row():
    table = _tier_table()
    head = table[table.index("<thead>"):table.index("</thead>")]
    labels = re.findall(r"<th[^>]*>([^<]*)</th>", head)
    assert labels[:4] == ["Price", "Items", "Owned", "New"]
    assert 'scope="col"' in head


def _tier_rows(table):
    body = table[table.index("<tbody>"):]
    return body.split("<tr>")[1:]


def test_each_tier_row_holds_its_three_counts_as_bare_numbers():
    first = _tier_rows(_tier_table())[0]
    nums = re.findall(r'<td class="bundle-num">(\d+)</td>', first)
    assert nums == ["6", "2", "4"]


def test_each_tier_has_an_owned_and_new_bar():
    # viewBox width is the tier's item count, so the rects ARE the counts:
    # no percentage is computed and nothing is styled inline.
    first = _tier_rows(_tier_table())[0]
    assert 'viewBox="0 0 6 1"' in first
    assert re.search(r'<rect class="bundle-bar-owned" x="0" width="2"', first)
    assert re.search(r'<rect class="bundle-bar-new" x="2" width="4"', first)
    assert 'role="img"' in first
    assert 'aria-label="2 owned, 4 new, of 6 items"' in first
    assert "style=" not in first


def test_a_tier_with_no_items_draws_no_bar():
    # A zero-width viewBox is invalid SVG.
    report = dict(_BUNDLE_REPORT, tiers=[
        {"price": 1.0, "total": 0, "owned": 0, "new": 0, "adds": []}])
    table = _tier_table(report)
    assert "<svg" not in table[table.index("<tbody>"):]


def test_the_table_still_never_shows_a_price_per_item():
    table = _tier_table().lower()
    assert "per item" not in table and "/item" not in table


def test_the_bar_has_a_key_in_its_header():
    table = _tier_table()
    head = table[table.index("<thead>"):table.index("</thead>")]
    assert 'class="bundle-bar-owned"' in head and "owned" in head
    assert 'class="bundle-bar-new"' in head and "new" in head


# -- Overlap and possible scores read as words (#93) ---------------------
# "(0.92)" named no scale and no direction. The server now sends a word;
# the number moves into a tooltip, so it is still there for whoever wants
# it.

def _overlap_line(html, offered):
    start = html.index(offered)
    return html[start:html.index("</li>", start)]


def test_a_bundle_overlap_shows_its_word_not_the_bare_number():
    report = json.loads(json.dumps(_BUNDLE_REPORT))
    report["overlaps"][0]["strength"] = "loose match"
    line = _overlap_line(_render_bundle(report), "Shadow Hound Vol. 1-6 ~")
    assert ">loose match<" in line
    assert "(0.92)" not in line
    assert re.search(r'title="[^"]*0\.92[^"]*"', line)


def test_a_choice_possible_shows_its_word_not_the_bare_number():
    report = json.loads(json.dumps(_CHOICE_REPORT))
    report["possible_items"][0]["strength"] = "loose match"
    line = _overlap_line(_render_choice(report), "Starfall Rally Turbo")
    assert ">loose match<" in line
    assert "(0.86)" not in line
    assert re.search(r'title="[^"]*0\.86[^"]*"', line)


def test_an_older_server_without_a_word_still_shows_the_score():
    # _BUNDLE_REPORT carries no strength, as a payload from before #93.
    line = _overlap_line(_render_bundle(_BUNDLE_REPORT), "Shadow Hound Vol. 1-6 ~")
    assert "0.92" in line


# -- Recently checked bundles (#94) --------------------------------------
# Comparing several live bundles meant re-pasting each URL. The last few
# successful checks are kept locally, as one-click re-checks. Bundle URLs
# are public, and storage keeps them out of the address bar and history
# (the reason the preview is a POST). Never stored on the LAN viewer, and
# a blocked store degrades to no list rather than an error.

def _recent(body, stored=None, read_only=False):
    return eval_js("""(async () => {
      dom.reset();
      localStorage.removeItem(app.RECENT_BUNDLES_KEY);
      if (%s !== null) localStorage.setItem(app.RECENT_BUNDLES_KEY, %s);
      app.setReadOnly(%s);
      try { return await (%s); } finally { app.setReadOnly(false); }
    })()""" % (json.dumps(stored), json.dumps(stored), json.dumps(read_only),
               body))


def _check(url, report):
    return """(async () => {
      app.setFetch(() => Promise.resolve(
        {ok: true, json: () => Promise.resolve(%s)}));
      await app.previewBundle(%s);
    })()""" % (json.dumps(report), json.dumps(url))


_URL_A = "https://www.humblebundle.com/books/the-world-of-examplia-books"
_URL_B = "https://www.humblebundle.com/books/lantern-and-lockpick-books"


def test_a_successful_check_is_remembered_with_its_name():
    got = _recent("""(async () => {
      await %s;
      return app.loadRecentBundles();
    })()""" % _check(_URL_A, _BUNDLE_REPORT))
    assert [(r["url"], r["name"]) for r in got] == [
        (_URL_A, "Humble Book Bundle: The World of Examplia")]
    assert got[0]["checked"]


def test_a_failed_check_is_not_remembered():
    got = _recent("""(async () => {
      app.setFetch(() => Promise.resolve({ok: false, status: 400,
        json: () => Promise.resolve({error: "not a bundle page"})}));
      await app.previewBundle(%s);
      return app.loadRecentBundles();
    })()""" % json.dumps(_URL_A))
    assert got == []


def test_rechecking_moves_a_bundle_to_the_top_without_a_duplicate():
    got = _recent("""(async () => {
      app.rememberBundle(%s, "A");
      app.rememberBundle(%s, "B");
      app.rememberBundle(%s, "A again");
      return app.loadRecentBundles();
    })()""" % (json.dumps(_URL_A), json.dumps(_URL_B), json.dumps(_URL_A)))
    assert [r["url"] for r in got] == [_URL_A, _URL_B]
    assert got[0]["name"] == "A again"


def test_only_the_last_five_are_kept():
    got = _recent("""(async () => {
      for (let i = 0; i < 7; i++)
        app.rememberBundle("https://www.humblebundle.com/books/b" + i, "B" + i);
      return app.loadRecentBundles();
    })()""")
    assert [r["name"] for r in got] == ["B6", "B5", "B4", "B3", "B2"]


def test_the_list_offers_a_recheck_per_bundle_and_a_clear_button():
    html = _recent("""(async () => {
      app.rememberBundle(%s, "Humble Book Bundle: The World of Examplia");
      app.renderRecentBundles();
      return dom.writes["#bundle-recent"];
    })()""" % json.dumps(_URL_A))
    assert f'data-recent-url="{_URL_A}"' in html
    assert "Humble Book Bundle: The World of Examplia" in html
    assert 'id="bundle-recent-clear"' in html


def test_names_and_urls_are_escaped():
    html = _recent("""(async () => {
      app.rememberBundle("https://www.humblebundle.com/books/x?a=1&b=\\"2",
                         "<b>Bold</b> Bundle");
      app.renderRecentBundles();
      return dom.writes["#bundle-recent"];
    })()""")
    assert "<b>Bold</b>" not in html and "&lt;b&gt;" in html
    assert '&quot;2' in html


def test_clear_forgets_every_bundle():
    got = _recent("""(async () => {
      app.rememberBundle(%s, "A");
      app.clearRecentBundles();
      return [app.loadRecentBundles(), localStorage.getItem(app.RECENT_BUNDLES_KEY)];
    })()""" % json.dumps(_URL_A))
    assert got == [[], None]


def test_the_lan_viewer_stores_nothing():
    got = _recent("""(async () => {
      app.rememberBundle(%s, "A");
      return localStorage.getItem(app.RECENT_BUNDLES_KEY);
    })()""" % json.dumps(_URL_A), read_only=True)
    assert got is None


def test_malformed_storage_is_ignored_entry_by_entry():
    stored = json.dumps([
        {"url": _URL_A, "name": "Kept", "checked": "2026-09-26T10:00:00Z"},
        {"url": 5, "name": "bad url"},
        "not an object",
        {"url": "javascript:alert(1)", "name": "Not http",
         "checked": "2026-09-26T10:00:00Z"},
    ])
    got = _recent("(async () => app.loadRecentBundles())()", stored=stored)
    assert [r["name"] for r in got] == ["Kept"]
    assert _recent("(async () => app.loadRecentBundles())()",
                   stored="{not json") == []


def test_a_blocked_store_degrades_to_no_list():
    # Private windows and blocked site data throw on access.
    got = eval_js("""(async () => {
      const real = globalThis.localStorage;
      globalThis.localStorage = {
        getItem() { throw new Error("blocked"); },
        setItem() { throw new Error("blocked"); },
        removeItem() { throw new Error("blocked"); },
      };
      try {
        app.rememberBundle(%s, "A");
        app.clearRecentBundles();
        app.renderRecentBundles();
        return app.loadRecentBundles();
      } finally { globalThis.localStorage = real; }
    })()""" % json.dumps(_URL_A))
    assert got == []


# -- The bundle's page, and what you already own (#92) -------------------

def _summary(html):
    return html[html.index("<summary>"):html.index("</summary>")]


def test_the_bundle_name_links_to_the_page_that_was_checked():
    summary = _summary(_render_bundle(_BUNDLE_REPORT))
    assert f'href="{_BUNDLE_REPORT["url"]}"' in summary
    assert 'target="_blank"' in summary
    assert 'rel="noopener noreferrer"' in summary
    assert "Humble Book Bundle: The World of Examplia" in summary


@pytest.mark.parametrize("url", [
    "", "javascript:alert(1)", "http://www.humblebundle.com/books/x",
    "https://humblebundle.com.example.net/books/x",
])
def test_anything_but_a_humble_https_url_is_not_linked(url):
    summary = _summary(_render_bundle(dict(_BUNDLE_REPORT, url=url)))
    assert "<a " not in summary
    assert "Humble Book Bundle: The World of Examplia" in summary


_OWNED = [
    {"offered": "The Quiet Harbor: A Novel", "item_id": 1,
     "owned_title": None, "keyed": False},
    {"offered": "Widget Quest: Definitive Edition", "item_id": None,
     "owned_title": "Widget Quest", "keyed": False},
    {"offered": "Cinder Vale", "item_id": None,
     "owned_title": "Cinder Vale", "keyed": True},
]


def _owned_block(html):
    start = html.index('class="bundle-owned"')
    return html[start:html.index("</details>", start)]


def test_owned_titles_are_listed_collapsed_below_the_new_ones():
    html = _render_bundle(dict(_BUNDLE_REPORT, owned_items=_OWNED))
    assert html.index("adds 3 new") < html.index('class="bundle-owned"')
    block = _owned_block(html)
    assert "Already owned (3)" in block
    opening = html[html.rindex("<details", 0, html.index('class="bundle-owned"')):]
    assert " open" not in opening[:opening.index(">")]


def test_an_owned_book_links_to_its_library_row():
    block = _owned_block(_render_bundle(dict(_BUNDLE_REPORT, owned_items=_OWNED)))
    assert 'class="bundle-jump" data-item="1"' in block
    assert "The Quiet Harbor: A Novel" in block


def test_an_owned_game_names_what_it_matched_and_how():
    block = _owned_block(_render_bundle(dict(_BUNDLE_REPORT, owned_items=_OWNED)))
    assert "Widget Quest: Definitive Edition" in block and "Widget Quest<" in block
    assert "Humble key" in block
    assert block.count("data-item=") == 1


def test_no_owned_titles_means_no_block():
    # An older server sends no owned_items at all.
    assert 'class="bundle-owned"' not in _render_bundle(_BUNDLE_REPORT)
    assert 'class="bundle-owned"' not in _render_bundle(
        dict(_BUNDLE_REPORT, owned_items=[]))


def test_an_owned_book_jumps_by_its_rows_name_not_the_offered_one():
    owned = [{"offered": "The Quiet Harbor: A Novel", "item_id": 1,
              "item_name": "Quiet Harbor (Reissue)", "owned_title": None,
              "keyed": False}]
    block = _owned_block(_render_bundle(dict(_BUNDLE_REPORT, owned_items=owned)))
    assert re.search(r'data-item="1"\s*>Quiet Harbor \(Reissue\)</button>', block)
    assert "The Quiet Harbor: A Novel ~" in block


# -- Browse current bundles (#95) ----------------------------------------
# The live list is one request; each bundle's owned/new headline is a full
# report, fetched only when the owner clicks Check on that row, and then
# remembered for the life of the page.

_LIVE = [
    {"kind": "books", "name": "Humble Book Bundle: The World of Examplia",
     "url": "https://www.humblebundle.com/books/the-world-of-examplia-books",
     "ends": "2026-10-08T18:00:00"},
    {"kind": "games", "name": "Widget Quest <Collection>",
     "url": "https://www.humblebundle.com/games/widget-quest-collection",
     "ends": "2026-10-05T18:00:00"},
]


def _browse(live=None, error=None, then=""):
    return eval_js("""(async () => {
      dom.reset();
      app.resetBrowse();
      const posted = [];
      app.setFetch((url, init) => {
        posted.push(url);
        if (url === "/api/live-bundles")
          return Promise.resolve(%s
            ? {ok: false, status: 502, json: () => Promise.resolve({error: %s})}
            : {ok: true, json: () => Promise.resolve({bundles: %s})});
        return Promise.resolve({ok: true, json: () => Promise.resolve(%s)});
      });
      await app.browseBundles();
      %s
      return {posted, html: dom.writes["#browse-panel"]};
    })()""" % (json.dumps(bool(error)), json.dumps(error), json.dumps(live or []),
               json.dumps(_BUNDLE_REPORT), then))


def _browse_row(html, url):
    start = html.rindex("<tr", 0, html.index(f'data-url="{url}"'))
    return html[start:html.index("</tr>", start)]


def test_browse_asks_for_the_live_list_only():
    result = _browse(_LIVE)
    assert result["posted"] == ["/api/live-bundles"]


def test_browse_lists_each_bundle_with_a_link_and_a_check():
    for b in _LIVE:
        html = _browse(_LIVE, then="app.selectBrowseKind(%s);" % json.dumps(b["kind"]))["html"]
        row = _browse_row(html, b["url"])
        assert f'href="{b["url"]}"' in row and 'target="_blank"' in row
        assert 'class="browse-check"' in row


# #134: grouped Books-then-Games inside a 40vh scroll box, every game
# bundle sat below its bottom edge and the list read as books-only. A
# switch names both kinds, with counts, and shows one at a time.

def _kinds(html):
    start = html.index('class="browse-kinds"')
    return html[start:html.index("</div>", start)]


def test_the_switch_names_every_kind_with_its_count():
    kinds = _kinds(_browse(_LIVE)["html"])
    assert re.search(r'data-kind="books"[^>]*aria-pressed="true"[^>]*>Books \(1\)<', kinds)
    assert re.search(r'data-kind="games"[^>]*aria-pressed="false"[^>]*>Games \(1\)<', kinds)
    assert re.search(r'data-kind="software"[^>]*aria-pressed="false"[^>]*>Software \(0\)<', kinds)


def test_books_are_shown_first_and_alone():
    html = _browse(_LIVE)["html"]
    assert _LIVE[0]["url"] in html and _LIVE[1]["url"] not in html


def test_switching_to_games_shows_only_the_games():
    html = _browse(_LIVE, then='app.selectBrowseKind("games");')["html"]
    assert _LIVE[1]["url"] in html and _LIVE[0]["url"] not in html
    assert re.search(r'data-kind="games"[^>]*aria-pressed="true"', _kinds(html))


def test_a_kind_with_nothing_live_says_so():
    html = _browse([_LIVE[0]], then='app.selectBrowseKind("games");')["html"]
    assert "Games (0)" in _kinds(html)
    assert "no live game bundles" in html


def test_the_chosen_kind_survives_a_redraw():
    # A Check redraws the list; it must not jump back to Books.
    html = _browse(_LIVE, then='app.selectBrowseKind("games"); app.renderBrowse();')["html"]
    assert _LIVE[1]["url"] in html and _LIVE[0]["url"] not in html


def test_browse_escapes_what_humble_sends():
    html = _browse(_LIVE, then='app.selectBrowseKind("games");')["html"]
    assert "Widget Quest &lt;Collection&gt;" in html and "<Collection>" not in html


def test_browse_shows_the_end_date():
    row = _browse_row(_browse(_LIVE)["html"], _LIVE[0]["url"])
    assert "2026" in row


def test_a_browse_failure_says_why():
    html = _browse(error="the /books listing carries no bundle list")["html"]
    assert 'class="bundle-error"' in html and "carries no bundle list" in html


def test_checking_a_row_fills_in_its_headline():
    # _BUNDLE_REPORT's richest tier: 6 items, owned 2, new 4.
    url = _LIVE[0]["url"]
    result = _browse(_LIVE, then="""
      await app.previewBundle(%s);
      app.renderBrowse();""" % json.dumps(url))
    assert result["posted"] == ["/api/live-bundles", "/api/bundle-preview"]
    row = _browse_row(result["html"], url)
    assert "owned 2" in row and "new 4" in row
    games = _browse(_LIVE, then="""
      await app.previewBundle(%s);
      app.selectBrowseKind("games");""" % json.dumps(url))["html"]
    assert "owned" not in _browse_row(games, _LIVE[1]["url"])


def test_a_row_is_only_linked_to_a_humble_page():
    live = [dict(_LIVE[0], url="javascript:alert(1)")]
    html = _browse(live)["html"]
    assert "href=" not in html


# -- Filtering the live list (#140) ---------------------------------------
# Inside a kind every live bundle was listed, so finding one meant reading
# every name in a 40vh box. A text box narrows it by name.

_LIVE_MORE = _LIVE + [
    {"kind": "books", "name": "Humble Book Bundle: Starship Engineering",
     "url": "https://www.humblebundle.com/books/starship-engineering-books",
     "ends": "2026-10-09T18:00:00"},
]


def test_the_filter_keeps_only_names_that_contain_it():
    html = _browse(_LIVE_MORE, then='app.filterBrowse("starship");')["html"]
    assert _LIVE_MORE[2]["url"] in html and _LIVE_MORE[0]["url"] not in html


def test_the_filter_ignores_case_and_surrounding_space():
    html = _browse(_LIVE_MORE, then='app.filterBrowse("  EXAMPLIA ");')["html"]
    assert _LIVE_MORE[0]["url"] in html and _LIVE_MORE[2]["url"] not in html


def test_the_counts_follow_the_filter():
    # A match in the other kind shows up in its count, not silently hidden.
    kinds = _kinds(_browse(_LIVE_MORE, then='app.filterBrowse("widget");')["html"])
    assert "Books (0)" in kinds and "Games (1)" in kinds


def test_no_match_says_so_and_names_the_filter():
    html = _browse(_LIVE_MORE, then='app.filterBrowse("<nothing>");')["html"]
    assert "No live book bundles match" in html
    assert "&lt;nothing&gt;" in html and "<nothing>" not in html
    assert "right now" not in html


def test_the_filter_survives_a_redraw_and_clears():
    html = _browse(_LIVE_MORE, then='app.filterBrowse("starship"); app.renderBrowse();')["html"]
    assert _LIVE_MORE[0]["url"] not in html
    html = _browse(_LIVE_MORE, then='app.filterBrowse("starship"); app.filterBrowse("");')["html"]
    assert _LIVE_MORE[0]["url"] in html and _LIVE_MORE[2]["url"] in html


def test_the_filter_box_shows_only_with_the_list():
    got = eval_js("""(async () => {
      dom.reset();
      app.resetBrowse();
      const box = document.querySelector("#browse-filter");
      box.hidden = true;
      app.setFetch(() => Promise.resolve({ok: false, status: 502,
        json: () => Promise.resolve({error: "down"})}));
      await app.browseBundles();
      const onError = box.hidden;
      app.setFetch(() => Promise.resolve({ok: true,
        json: () => Promise.resolve({bundles: %s})}));
      await app.browseBundles();
      return {onError, onList: box.hidden};
    })()""" % json.dumps(_LIVE))
    assert got == {"onError": True, "onList": False}



# -- The two-pane Bundles page (#136) -------------------------------------

def test_one_report_shows_at_a_time():
    # The right pane holds the latest check, whichever kind it was.
    got = eval_js("""(async () => {
      dom.reset();
      app.setFetch((url) => Promise.resolve({ok: true, json: () => Promise.resolve(
        url === "/api/choice-preview" ? %s : %s)}));
      const state = () => [document.querySelector("#bundle-panel").hidden,
                           document.querySelector("#choice-panel").hidden];
      await app.previewBundle("https://www.humblebundle.com/books/a");
      const afterBundle = state();
      await app.previewChoice();
      const afterChoice = state();
      await app.previewBundle("https://www.humblebundle.com/books/a");
      return {afterBundle, afterChoice, again: state()};
    })()""" % (json.dumps(_CHOICE_REPORT), json.dumps(_BUNDLE_REPORT)))
    assert got["afterBundle"] == [False, True]
    assert got["afterChoice"] == [True, False]
    assert got["again"] == [False, True]


def test_the_row_being_shown_is_marked():
    url = _LIVE[0]["url"]
    html = _browse(_LIVE, then="""
      await app.previewBundle(%s);
      app.renderBrowse();""" % json.dumps(url))["html"]
    assert 'aria-current="true"' in _browse_row(html, url)
    assert html.count('aria-current="true"') == 1


def test_each_report_offers_a_way_back_to_the_list():
    # Stacked on a phone, the report follows the list; after a Check the
    # page moves down to it, and this is the way back up.
    assert 'class="report-back"' in _render_bundle(_BUNDLE_REPORT)
    assert 'class="report-back"' in _render_choice(_CHOICE_REPORT)


# -- "Load when the tab opens" (#136) ------------------------------------
# Browse stays a button; the checkbox makes opening the Bundles tab load
# the list too, once per page -- the list is kept, not refetched. Its
# state is remembered across sessions, and never on the LAN viewer.

def _auto(body, stored=None, read_only=False):
    return eval_js("""(async () => {
      dom.reset();
      app.resetBrowse();
      localStorage.removeItem("hc-browse-auto");
      if (%s !== null) localStorage.setItem("hc-browse-auto", %s);
      app.setReadOnly(%s);
      const posted = [];
      app.setFetch((url) => { posted.push(url); return Promise.resolve(
        {ok: true, json: () => Promise.resolve({bundles: %s})}); });
      try { const r = await (%s); return {posted, r}; }
      finally { app.setReadOnly(false); }
    })()""" % (json.dumps(stored), json.dumps(stored), json.dumps(read_only),
               json.dumps(_LIVE), body))


def test_ticking_the_box_is_remembered():
    got = _auto("""(async () => { app.setBrowseAuto(true);
      const on = localStorage.getItem("hc-browse-auto");
      app.setBrowseAuto(false);
      return [on, localStorage.getItem("hc-browse-auto")]; })()""")
    assert got["r"] == ["1", None]


def test_opening_the_tab_loads_the_list_when_ticked_and_only_once():
    got = _auto("""(async () => { await app.onBundlesShown();
      await app.onBundlesShown(); })()""", stored="1")
    assert got["posted"] == ["/api/live-bundles"]


def test_opening_the_tab_loads_nothing_when_unticked():
    assert _auto("(async () => { await app.onBundlesShown(); })()")["posted"] == []


def test_the_lan_viewer_never_auto_loads():
    got = _auto("(async () => { await app.onBundlesShown(); })()",
                stored="1", read_only=True)
    assert got["posted"] == []


def test_a_blocked_store_leaves_the_box_unticked_and_quiet():
    got = eval_js("""(async () => {
      const real = globalThis.localStorage;
      globalThis.localStorage = {getItem() { throw new Error("blocked"); },
                                 setItem() { throw new Error("blocked"); },
                                 removeItem() { throw new Error("blocked"); }};
      try { app.setBrowseAuto(true); return app.browseAutoOn(); }
      finally { globalThis.localStorage = real; }
    })()""")
    assert got is False


# ---- Failed writes are reported, not shown as saved (#142) ---------------
# post() resolves on any HTTP status and rejects only when the server is
# unreachable, so a caller that just awaited it showed a refused or lost
# write exactly like a saved one.

_UNREACHABLE = 'app.setFetch(() => Promise.reject(new TypeError("Failed to fetch")));'
_REFUSED = ('app.setFetch(() => Promise.resolve({ok: false, status: 500, '
            'json: () => Promise.resolve({error: "database is locked"})}));')
_ERROR_TEXT = 'dom.writes["#write-error:text"]'


def test_a_refused_rating_is_put_back_and_the_reason_shown():
    items = json.dumps([_item(id=1, my_rating=2)])
    out = _driven(items, _REFUSED + """
      await app.applyRating(1, 4, 4);
      return {rating: app.getItems()[0].my_rating, error: %s};""" % _ERROR_TEXT)
    assert out["rating"] == 2
    assert "database is locked" in out["error"]


def test_an_unreachable_rating_says_the_viewer_is_unreachable():
    items = json.dumps([_item(id=1, my_rating=2)])
    out = _driven(items, _UNREACHABLE + """
      await app.applyRating(1, 4, 4);
      return {rating: app.getItems()[0].my_rating, error: %s};""" % _ERROR_TEXT)
    assert out["rating"] == 2
    assert "isn't reachable" in out["error"]


def test_a_status_change_that_never_arrives_is_put_back():
    # The case observed in the 2026-11-09 UI/UX pass: the select kept
    # showing "Reading" and nothing said the change was lost.
    items = json.dumps([_item(id=1, read_status="unread")])
    out = _driven(items, _UNREACHABLE + """
      await app.applyStatus(1, "reading");
      return {status: app.getItems()[0].read_status, error: %s};""" % _ERROR_TEXT)
    assert out["status"] == "unread"
    assert "isn't reachable" in out["error"]


def test_a_status_change_that_is_saved_is_kept():
    items = json.dumps([_item(id=1, read_status="unread")])
    out = _driven(items, """
      await app.applyStatus(1, "reading");
      return {status: app.getItems()[0].read_status, posts};""")
    assert out["status"] == "reading"
    assert out["posts"] == [{"url": "/api/items/1/read-status",
                             "body": {"status": "reading"}}]


def test_a_refused_sheet_status_and_rating_are_not_kept():
    items = json.dumps([_item(id=1, read_status="unread", my_rating=None)])
    out = _driven(items, _REFUSED + """
      await app.setSheetStatus(1, "read");
      await app.setSheetRating(1, 5);
      const i = app.getItems()[0];
      return {status: i.read_status, rating: i.my_rating, error: %s};""" % _ERROR_TEXT)
    assert out["status"] == "unread"
    assert out["rating"] is None
    assert "database is locked" in out["error"]


def test_a_saved_write_clears_an_earlier_error():
    items = json.dumps([_item(id=1, my_rating=2)])
    out = _driven(items, _UNREACHABLE + """
      await app.applyRating(1, 4, 4);
      const before = %s;
      app.setFetch(() => Promise.resolve({ok: true, json: () => Promise.resolve({})}));
      await app.applyRating(1, 4, 4);
      return {before, after: %s};""" % (_ERROR_TEXT, _ERROR_TEXT))
    assert out["before"]
    assert out["after"] == ""


def test_a_bug_in_a_write_is_not_swallowed_as_a_failed_save():
    # Only the two ways a save can fail are reported; a programming error
    # must still surface as one.
    items = json.dumps([_item(id=1)])
    err = eval_js_error("""(async () => {
      app.setItems(%s);
      app.setFetch(() => { throw new RangeError("a bug"); });
      await app.saved("/api/items/1/rating", {rating: 1});
    })()""" % items)
    assert err == "RangeError: a bug"


# ---- Every control says what it acts on (#144) ---------------------------
# A control repeated once per row or card names its item, visible word
# first, as the row's Edit and Redo buttons already did (A11Y-1 in
# docs/ui-ux/standards.md). Tabbing through the table used to announce
# "Unread, combo box" with no hint of which book it belonged to.

def test_the_row_status_select_names_its_item():
    html = eval_js("app.statusSelect(%s)" % json.dumps(
        _item(id=3, name='Café "Noir"', read_status="reading")))
    assert 'aria-label="Reading status: Café &quot;Noir&quot;"' in html


def test_the_inline_editor_names_every_field():
    items = json.dumps([_item(id=1, name="The Quiet Harbor: A Novel")])
    tags = json.dumps({"genre": ["Fantasy"], "authors": ["Sam Coder"],
                       "narrator": [], "user_tags": ["lent out"]})
    html = eval_js("""(() => {
      app.setItems(%s);
      app.setEditing(1, %s);
      app.render();
      return dom.writes["#catalog tbody"];
    })()""" % (items, tags))
    for label in ("Source URL", "Series", "Number in series", "Notes",
                  "Add genre", "Add author", "Add narrator", "Add my tag",
                  "Remove genre: Fantasy", "Remove author: Sam Coder",
                  "Remove my tag: lent out"):
        assert f'aria-label="{label}"' in html, label


def test_the_statistics_counts_say_what_they_show():
    html = _render_stats(_stats_payload([
        _section("type", "By type", [("E-books", 6)])]))
    # The visible count first (#152): axe's label-in-name rule flagged
    # "Show E-books (6)".
    assert 'aria-label="6: show E-books"' in html


def test_the_active_filter_chip_names_the_filter_it_clears():
    html = eval_js("""(() => {
      app.setItems([]);
      app.setSearch("quiet");
      app.renderActiveFilters();
      return dom.writes["#filter-chips"];
    })()""")
    assert re.search(r'class="active-x"[^>]*aria-label="Clear filter: [^"]*quiet', html)


def test_every_glyph_remove_button_has_a_name():
    # The text "×" outranks a title, so title="Remove" never reached a
    # screen reader. Text-level on purpose: some of these builders write
    # straight into the live DOM, out of the harness's reach.
    for path in _STATIC_JS:
        src = path.read_text(encoding="utf-8")
        for m in re.finditer(r"<button\b[^>]*>\s*&times;\s*</button>", src):
            assert "aria-label=" in m.group(0), (path.name, m.group(0))


def test_task_run_buttons_name_their_task():
    html = eval_js("(app.renderTasks(), dom.writes['#task-cards'])")
    assert 'aria-label="Run: Back up the catalog"' in html
    runs = re.findall(r'<button class="task-go"[^>]*>', html)
    assert runs and all('aria-label="Run: ' in b for b in runs)


def test_browse_check_buttons_name_their_bundle():
    html = _browse(_LIVE)["html"]
    row = _browse_row(html, _LIVE[0]["url"])
    assert f'aria-label="Check: {_LIVE[0]["name"]}"' in row


def test_key_hide_buttons_name_their_product():
    html = _with_keys('(app.renderKeys(), dom.writes["#keys-panel"])')
    assert 'aria-label="Hide: Amber Hollow"' in html


def test_keep_this_one_names_the_item_it_keeps():
    a = _item(id=1, name="Building Widget Services 2e", bundles=["B"])
    b = _item(id=2, name="Building Widget Services, 2nd Edition", bundles=["B"])
    html = eval_js("app.dupeCard(%s, %s)" % (json.dumps(a), json.dumps(b)))
    assert 'aria-label="Keep this one: Building Widget Services 2e"' in html


def test_a_bundle_tag_is_a_filter_button_not_a_link():
    # Nothing links an entitlement to an order any more, so a bundle has
    # no page of its own to open; the tag filters the Library instead.
    html = _rendered(_item(bundles=[{"name": "Bundle One"}]))
    assert ('<button type="button" class="tag tag-link bundle-filter" '
            'data-bundle="Bundle One"') in html
    assert "<a " not in html.split("bundle-filter")[1].split("</td>")[0]


def test_a_bundle_tag_filters_the_library_by_that_bundle():
    one = json.dumps(_item(id=1, bundles=[{"name": "Bundle One"}]))
    two = json.dumps(_item(id=2, bundles=[{"name": "Bundle Two"}]))
    got = eval_js(
        """(() => {
             app.setItems([%s, %s]);
             for (const f of Object.values(app.chipFilters)) {
               f.chips = []; f.text = "";
             }
             app.setFlag("");
             app.filterByBundle("Bundle One");
             app.filterByBundle("Bundle One");
             return {chips: app.chipFilters.bundle.chips,
                     ids: app.visible().map(i => i.id)};
           })()""" % (one, two))
    assert got == {"chips": ["Bundle One"], "ids": [1]}


def test_a_saved_first_purchased_column_is_kept():
    # A selection saved before the 2026-11 redesign works again.
    got = eval_js(
        """(async () => {
             app.setStored("hc-export-columns",
                           JSON.stringify(["title", "first_purchased", "bundles"]));
             app.loadColumnSelection();
             return app.getExportColumns();
           })()""")
    assert got == ["title", "first_purchased", "bundles"]


# -- Purchase dates ------------------------------------------------------


def test_sort_by_purchase_date_keeps_blanks_last_both_ways():
    # An unknown date is not the oldest one, and not the newest either.
    catalog = [_item(id=1, name="Beta", first_purchased="2020-01-01"),
               _item(id=2, name="Alpha", first_purchased=None),
               _item(id=3, name="Gamma", first_purchased="2019-01-01")]
    assert _sorted_names(catalog, "first_purchased", asc=True) == [
        "Gamma", "Beta", "Alpha"]
    assert _sorted_names(catalog, "first_purchased", asc=False) == [
        "Beta", "Gamma", "Alpha"]


def _cells(row_html):
    return re.findall(r"<td[^>]*>(.*?)</td>", row_html, re.S)


def _library_headers():
    html = (Path(__file__).parent.parent / "humble_catalog" / "webapp"
            / "static" / "index.html").read_text(encoding="utf-8")
    head = re.search(r'<table id="catalog".*?<thead>(.*?)</thead>', html, re.S).group(1)
    return re.findall(r"<th[^>]*>.*?</th>", head, re.S)


def test_the_library_row_shows_the_purchase_date_under_its_header():
    headers = _library_headers()
    at = next(n for n, th in enumerate(headers) if "First purchased" in th)
    assert 'data-sort="first_purchased"' in headers[at]
    assert 'data-sort="bundle"' in headers[at - 1]
    cells = _cells(_rendered(_item(first_purchased="2019-03-02")))
    assert len(cells) == len(headers)
    assert cells[at] == "2019-03-02"
    assert _cells(_rendered(_item(first_purchased=None)))[at] == ""


def test_the_edit_row_keeps_the_purchase_date_in_its_column():
    html = eval_js("""(() => {
      app.setItems([%s]);
      app.setEditing(1, {genre: [], authors: [], narrator: [],
                         illustrator: [], user_tags: []});
      app.render();
      return dom.writes["#catalog tbody"];
    })()""" % json.dumps(_item(first_purchased="2019-03-02")))
    assert "edit-save" in html
    assert re.search(r'<td class="purchase-date">2019-03-02</td>', html)
    assert len(re.findall(r"<td[ >]", html)) == len(_library_headers())


def test_the_keys_table_shows_the_purchase_date_after_the_bundle():
    html = _with_keys("""(() => {
      app.setKeyStates(["uncheckable"]);
      app.renderKeys();
      const before = dom.writes["#keys-panel"];
      return before;
    })()""")
    headers = re.findall(r"<th[^>]*>(.*?)</th>", html)
    assert headers[headers.index("Bundle") + 1] == "Purchased"
    row = re.search(r"<tbody><tr.*?</tr>", html, re.S).group(0)
    assert len(_cells(row)) == len(headers)
    assert _cells(row)[headers.index("Purchased")] == "2023-05-06"


def test_the_sign_in_instruction_says_to_wait_for_the_window():
    # Final review: closing it early loses the sign-in; it closes itself.
    text = eval_js("app.TAKEOVER_TEXT.login")
    assert "closes by itself" in text
    assert "close that window" not in text
