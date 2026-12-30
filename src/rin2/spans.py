"""Half-open Unicode offsets. Never merge evidence across a missing span."""
from collections.abc import Iterable


def _as_int(value: object) -> int:
    if isinstance(value, bool) or not isinstance(value, int):
        raise ValueError("invalid integer")
    return value


def _read_span(raw: object, length: int) -> tuple[int, int]:
    if not isinstance(raw, tuple) or len(raw) != 2:
        raise ValueError("invalid span")
    a, b = raw
    a = _as_int(a)
    b = _as_int(b)
    if a < 0 or a > b or b > length:
        raise ValueError("span out of range")
    return a, b


def unseen(length: int, shown: Iterable[tuple[int, int]]) -> list[tuple[int, int]]:
    length = _as_int(length)
    if length < 0:
        raise ValueError("invalid length")

    try:
        it = iter(shown)
    except TypeError as exc:
        raise ValueError("shown must be iterable") from exc

    spans = []
    for raw in it:
        a, b = _read_span(raw, length)
        if a < b:
            spans.append((a, b))

    spans.sort()
    result = []
    cur = 0
    for a, b in spans:
        if a > cur:
            result.append((cur, a))
        if b > cur:
            cur = b
    if cur < length:
        result.append((cur, length))
    return result


def choose_span(
    text: str,
    shown: Iterable[tuple[int, int]],
    limit: int,
    anchors: Iterable[str] = (),
) -> tuple[int, int] | None:
    if not isinstance(text, str):
        raise ValueError("text must be str")
    limit = _as_int(limit)
    if limit < 0:
        raise ValueError("invalid limit")

    try:
        it = iter(anchors)
    except TypeError as exc:
        raise ValueError("anchors must be iterable") from exc

    usable = []
    for anchor in it:
        if not isinstance(anchor, str):
            raise ValueError("anchor must be str")
        if anchor and len(anchor) <= limit:
            usable.append(anchor)

    gaps = unseen(len(text), shown)
    if limit == 0 or not gaps:
        return None

    for a, b in gaps:
        best_pos = -1
        best_len = -1
        for anchor in usable:
            n = len(anchor)
            if n > b - a:
                continue
            pos = text.find(anchor, a, b)
            if pos != -1 and (
                best_pos == -1 or pos < best_pos or (pos == best_pos and n > best_len)
            ):
                best_pos = pos
                best_len = n

        if best_pos != -1:
            if b - a <= limit:
                return (a, b)
            end = best_pos + best_len
            desired = best_pos - limit // 3
            lo = max(a, end - limit)
            hi = min(best_pos, b - limit)
            start = max(lo, min(desired, hi))
            return (start, start + limit)

    a, b = gaps[0]
    return (a, min(a + limit, b))


def group_order(ordered: list[str], direct: list[str]) -> list[str]:
    if not isinstance(ordered, list) or not isinstance(direct, list):
        raise ValueError("ordered and direct must be lists")

    ids = set()
    for item in ordered:
        if not isinstance(item, str):
            raise ValueError("invalid id")
        ids.add(item)

    if any(not isinstance(item, str) or item not in ids for item in direct):
        raise ValueError("unknown id")
    return list(dict.fromkeys([*direct, *ordered[:1], *reversed(ordered)]))
