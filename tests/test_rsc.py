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


def test_dicts_walks_outermost_first():
    found = list(rsc.dicts([{"a": {"b": 1}}, [{"c": 2}]]))
    assert found == [{"a": {"b": 1}}, {"b": 1}, {"c": 2}]
