"""Read a Next.js React Server Components "flight" payload.

Since the 2026-11 redesign every humblebundle.com page is a Next.js App
Router app. Its data is not a <script type="application/json"> block but
the RSC flight payload: rows of `id:payload`, streamed into the page as
string chunks of `self.__next_f.push([1, "..."])`, and returned bare as
the body of a Server Action response. Both callers -- the public bundle
pages and the logged-in library -- read it through this module.

Third-party content throughout: nothing here trusts a length, a nesting
depth or a reference, and every walk is iterative or bounded.
"""
import json
import re

# Only type-1 chunks carry the payload. Whitespace after "[1," because
# json.dumps writes "[1, " and a real page writes "[1,".
_PUSH = re.compile(r'self\.__next_f\.push\((\[\s*1\s*,\s*".*?"\s*\])\)</script>',
                   re.S)
# One flight row: a hex id, a colon, and an optional uppercase tag.
_ROW = re.compile(rb"([0-9a-f]+):([A-Z]*)")
_HEX = re.compile(rb"[0-9a-fA-F]+")
# A reference to a row, optionally with a path into it: "$e",
# "$e:0:props:children". Any other "$"-string ("$L1", "$@2",
# "$Sreact.fragment") is a different RSC token and is left as it is.
_REF = re.compile(r"\$([0-9a-f]+)((?::[^:]+)*)\Z")
# References followed inside one another before giving up. Real pages
# nest a handful deep; a hostile one could chain without end.
_MAX_DEPTH = 64
# Longest string read as a reference. Real ones are a few dozen characters;
# matching one costs its length each time it is met.
_MAX_REFERENCE = 1_000
# Values copied and reference steps taken by resolve() for one payload before it refuses. A
# reference is a pointer, so a few bytes of rows that each name the next
# twice expand to 2**n values: the page's byte cap does not bound what
# resolving it builds, this does. A real 425 KB bundle page resolves to a
# few tens of thousands; a 100-entry library page to fewer.
BUDGET = 1_000_000
_MISSING = object()


class PayloadTooLarge(ValueError):
    """Resolving the payload would take more than BUDGET units of work."""


def _spend(budget, units=1):
    budget[0] -= units
    if budget[0] < 0:
        raise PayloadTooLarge(
            "the page's data expands past a sane size -- refusing it")


def push_payload(page):
    """A page's flight payload: its type-1 push chunks, joined in order."""
    parts = []
    for match in _PUSH.finditer(page):
        try:
            chunk = json.loads(match.group(1))
        except ValueError:
            continue
        if len(chunk) == 2 and isinstance(chunk[1], str):
            parts.append(chunk[1])
    return "".join(parts)


def rows(payload):
    """(row_id, value) for every row of a flight payload, in order.

    Rows are `id:payload` ending in a newline -- except a `T` row, which
    is `id:T<hex length>,<text>` with the length counted in UTF-8 BYTES
    and no newline after it, and which yields its text. That is why this
    walks bytes: splitting on newlines would glue the row after a text row
    onto the text, and counting characters would land mid-row after the
    first non-ASCII description. Rows that are not JSON are skipped.
    """
    data = payload.encode("utf-8")
    pos = 0
    while pos < len(data):
        match = _ROW.match(data, pos)
        if match is None:
            newline = data.find(b"\n", pos)
            if newline < 0:
                return
            pos = newline + 1
            continue
        row_id = match.group(1).decode("ascii")
        pos = match.end()
        if match.group(2) == b"T":
            # Plain hex digits only, never int()'s full grammar: int()
            # also takes a sign, so "T-10," from a hostile page would move
            # pos backwards and loop forever. With digits required, pos
            # strictly increases -- the invariant that ends this loop.
            comma = data.find(b",", pos)
            digits = data[pos:comma] if comma > pos else b""
            if not _HEX.fullmatch(digits):
                return
            start = comma + 1
            pos = start + int(digits, 16)
            yield row_id, data[start:pos].decode("utf-8", "replace")
            continue
        newline = data.find(b"\n", pos)
        end = len(data) if newline < 0 else newline
        try:
            yield row_id, json.loads(data[pos:end])
        except (ValueError, RecursionError):
            # RecursionError: json's decoder recurses per nesting level,
            # so a row nested thousands deep raises rather than parses.
            pass
        pos = end + 1


def table(payload):
    """{row_id: value} for a flight payload; a later row wins."""
    return dict(rows(payload))


def _step(node, step):
    """One step of a reference path, or _MISSING."""
    if isinstance(node, list):
        # A React element is ["$", type, key, props]; RSC names its props
        # by name in a path, not by index.
        if step == "props" and len(node) == 4 and node[0] == "$":
            return node[3]
        if step.isdigit() and int(step) < len(node):
            return node[int(step)]
    elif isinstance(node, dict) and step in node:
        return node[step]
    return _MISSING


def _target(value, tbl, chain, budget):
    """(raw value, chain) that `value` stands for, following references.

    `chain` is the references already being followed; meeting one again
    is a cycle and resolves to None, as does a chain past _MAX_DEPTH, a
    missing row or a path that does not resolve. Every reference and every
    step of a path spends from `budget`: they are work, though they copy
    nothing.
    """
    while isinstance(value, str) and value.startswith("$"):
        if value == "$undefined":
            return None, chain
        if value.startswith("$$"):
            return value[1:], chain
        if len(value) > _MAX_REFERENCE:
            return value, chain
        match = _REF.match(value)
        if match is None:
            return value, chain
        if value in chain or len(chain) >= _MAX_DEPTH:
            return None, chain
        _spend(budget)
        chain = chain + (value,)
        if match.group(1) not in tbl:
            return None, chain
        node = tbl[match.group(1)]
        for step in match.group(2).split(":")[1:]:
            _spend(budget)
            node, chain = _target(node, tbl, chain, budget)
            node = _step(node, step)
            if node is _MISSING:
                return None, chain
        value = node
    return value, chain


def resolve(value, tbl, budget=None):
    """A deep copy of `value` with every row reference replaced.

    "$<row>" is that row and "$<row>:a:b" a path into it; "$undefined" is
    None and "$$x" the literal "$x". An unresolvable reference is None,
    which callers read as absent. Iterative, so a tree nested deeper than
    Python's recursion limit copies rather than raises.

    `budget` is a one-item list holding the units of work still allowed, shared
    between calls so a whole payload is bounded rather than each row;
    None starts a fresh BUDGET. Raises PayloadTooLarge when it runs out.
    """
    if budget is None:
        budget = [BUDGET]
    holder = [None]
    stack = [(value, holder, 0, ())]
    _spend(budget)
    while stack:
        node, parent, key, chain = stack.pop()
        node, chain = _target(node, tbl, chain, budget)
        # A container's values are paid for before they are laid out: paid
        # one by one as they are copied, a nest of wide lists would fill
        # memory long before the budget ran out.
        if isinstance(node, (dict, list)):
            _spend(budget, len(node))
        if isinstance(node, dict):
            copy = dict.fromkeys(node)
            stack.extend((v, copy, k, chain) for k, v in node.items())
        elif isinstance(node, list):
            copy = [None] * len(node)
            stack.extend((v, copy, i, chain) for i, v in enumerate(node))
        else:
            copy = node
        parent[key] = copy
    return holder[0]


def dicts(values):
    """Every dict anywhere under `values`, outermost first.

    Iterative, not recursive: a React tree nests deeper than it is wide,
    and recursion depth is the one limit here that size does not set.
    """
    stack = list(reversed(list(values)))
    while stack:
        node = stack.pop()
        if isinstance(node, dict):
            yield node
            stack.extend(reversed(list(node.values())))
        elif isinstance(node, list):
            stack.extend(reversed(node))


def resolved_dicts(payload, budget=BUDGET):
    """Every dict in a payload once each row's references are resolved.

    One budget for the whole payload: every row may reference every
    other, so per-row budgets would multiply by the row count.
    """
    tbl = table(payload)
    shared = [budget]
    return dicts(resolve(value, tbl, shared) for value in tbl.values())
