import json

import pytest

from humble_catalog import rsc


def _row(row_id, value):
    return f"{row_id}:{json.dumps(value)}\n"


def _text_row(row_id, text):
    return f"{row_id}:T{len(text.encode('utf-8')):x},{text}"


def test_push_payload_joins_the_type_one_chunks_in_order():
    chunks = ['0:{"a"', ":1}\n"]
    page = "<script>self.__next_f.push([0])</script>" + "".join(
        f"<script>self.__next_f.push({json.dumps([1, c])})</script>"
        for c in chunks)
    assert rsc.push_payload(page) == '0:{"a":1}\n'


def test_rows_yield_their_ids():
    assert list(rsc.rows('0:{"a":1}\n1a:[2]\n')) == [("0", {"a": 1}), ("1a", [2])]


def test_a_text_row_is_counted_in_bytes_and_yields_its_text():
    text = "Bücher für alle\nzwei Zeilen — ✓"
    payload = _text_row("6e", text) + _row(1, {"a": 1})
    assert list(rsc.rows(payload)) == [("6e", text), ("1", {"a": 1})]


@pytest.mark.parametrize("text_row", [
    "6e:T-10,abc",          # int() would accept the sign: pos goes back
    "6e:T 10,abc",          # ...and surrounding whitespace
    "6e:T10abc",            # no comma at all
    "6e:T,abc",             # no digits
    "6e:Tzz,abc",           # not hex
])
def test_a_malformed_text_row_ends_the_parse_instead_of_looping(text_row):
    assert list(rsc.rows(_row(0, {"a": 1}) + text_row)) == [("0", {"a": 1})]


def test_a_row_nested_too_deep_to_parse_is_skipped():
    deep = "[" * 100_000 + "]" * 100_000
    assert list(rsc.rows(f"0:{deep}\n" + _row(1, {"a": 1}))) == [("1", {"a": 1})]


def test_a_row_reference_resolves():
    t = rsc.table('1:{"x":"$2"}\n2:{"y":3}\n')
    assert rsc.resolve(t["1"], t) == {"x": {"y": 3}}


def test_a_path_reference_walks_lists_elements_and_dicts():
    t = rsc.table('e:[["$","main",null,{"children":{"tiers":[{"k":"v"}]}}]]\n'
                  '1:"$e:0:props:children:tiers:0"\n')
    assert rsc.resolve(t["1"], t) == {"k": "v"}


def test_a_path_through_a_reference_follows_it():
    t = rsc.table('1:{"a":"$2"}\n2:{"b":[7,8]}\n3:"$1:a:b:1"\n')
    assert rsc.resolve(t["3"], t) == 8


def test_undefined_escape_and_unresolvable():
    t = rsc.table('1:["$undefined","$$cash","$9","$9:a","$L1"]\n')
    assert rsc.resolve(t["1"], t) == [None, "$cash", None, None, "$L1"]


def test_a_reference_cycle_resolves_to_none_instead_of_recursing():
    t = rsc.table('1:{"a":"$2"}\n2:{"b":"$1"}\n')
    assert rsc.resolve(t["1"], t) == {"a": {"b": {"a": None}}}


def test_resolve_copies_rather_than_mutating_the_table():
    t = rsc.table('1:{"x":"$2"}\n2:{"y":3}\n')
    rsc.resolve(t["1"], t)
    assert t["1"] == {"x": "$2"}


def test_resolve_handles_a_value_nested_deeper_than_the_recursion_limit():
    value = node = []
    for _ in range(5000):
        node.append([])
        node = node[0]
    assert rsc.resolve(value, {}) is not None


def _doubling(levels):
    """Each row references the next twice: 2**levels nodes from a few bytes."""
    return "".join(_row(f"{i:x}", [f"${i + 1:x}"] * 2) for i in range(levels)) \
        + _row(f"{levels:x}", {"leaf": 1})


def test_a_reference_bomb_is_refused_instead_of_expanded():
    t = rsc.table(_doubling(40))
    with pytest.raises(rsc.PayloadTooLarge):
        rsc.resolve(t["0"], t)


def test_the_budget_is_shared_across_every_row_of_a_payload():
    # Row 0 alone resolves to ~393k values, under the budget; the rows
    # together come to ~786k, over it.
    with pytest.raises(rsc.PayloadTooLarge):
        list(rsc.resolved_dicts(_doubling(17), budget=500_000))


def test_a_payload_within_budget_resolves():
    # Row 0 expands to 16 leaves, row 1 to 8, ... row 4 is the leaf.
    assert len(list(rsc.resolved_dicts(_doubling(4)))) == 31


def test_dicts_walks_outermost_first():
    found = list(rsc.dicts([{"a": {"b": 1}}, [{"c": 2}]]))
    assert found == [{"a": {"b": 1}}, {"b": 1}, {"c": 2}]


def test_following_a_long_path_counts_against_the_budget():
    # A value that takes 200 steps to reach is 200 units of work, not one;
    # otherwise a small page of long paths runs far past the budget.
    deep = "end"
    for _ in range(200):
        deep = {"a": deep}
    tbl = {"1": deep}
    ref = "$1" + ":a" * 200
    assert rsc.resolve(ref, tbl) == "end"
    with pytest.raises(rsc.PayloadTooLarge):
        rsc.resolve([ref] * 10, tbl, [500])


def test_following_a_chain_of_references_counts_against_the_budget():
    tbl = {"1": "$2", "2": "$3", "3": "$4", "4": "end"}
    assert rsc.resolve("$1", tbl) == "end"
    with pytest.raises(rsc.PayloadTooLarge):
        rsc.resolve(["$1"] * 10, tbl, [20])


def test_an_absurdly_long_reference_is_not_followed():
    # Matching it costs its whole length each time it is met.
    key = "x" * 5000
    ref = f"$1:{key}"
    assert rsc.resolve(ref, {"1": {key: "end"}}) == ref


def test_a_wide_list_is_refused_before_it_is_copied():
    # Each list's last element is copied first and leads to the next list,
    # so every level laid out its whole width for the price of one value.
    import tracemalloc
    tbl = {"0" * n + "1": [0] * 50_000 + ["$" + "0" * (n + 1) + "1"]
           for n in range(60)}
    tracemalloc.start()
    try:
        with pytest.raises(rsc.PayloadTooLarge):
            rsc.resolve("$1", tbl, [60_000])
        peak = tracemalloc.get_traced_memory()[1]
    finally:
        tracemalloc.stop()
    assert peak < 20_000_000
