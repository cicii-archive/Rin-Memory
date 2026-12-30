import json
import math
import unicodedata

_MAX_BYTES = 64 * 1024
_EVENT_KEYS = frozenset(("source_ids", "cues", "tag"))
_STEP_KEYS = frozenset(("select", "expand"))
_FULLWIDTH_TABLE = {
    **{c: c - 0xFEE0 for c in range(0xFF01, 0xFF5F)},
    0x3000: 32,
}


def _reject_constant(_token: str) -> None:
    raise ValueError("non-finite number")


def _parse_float(token: str) -> float:
    try:
        value = float(token)
    except (ValueError, OverflowError):
        raise ValueError("invalid number") from None
    if not math.isfinite(value):
        raise ValueError("non-finite number")
    return value


def _pairs_to_dict(pairs):
    result = {}
    for key, value in pairs:
        if key in result:
            raise ValueError("duplicate key")
        result[key] = value
    return result


def parse_object(raw: str, *, max_bytes: int = _MAX_BYTES) -> dict:
    if not isinstance(raw, str):
        raise ValueError("raw must be str")
    if len(raw) > max_bytes:
        raise ValueError("raw too large")
    try:
        encoded_size = len(raw.encode("utf-8"))
    except UnicodeEncodeError:
        raise ValueError("invalid raw text") from None
    if encoded_size > max_bytes:
        raise ValueError("raw too large")

    try:
        value = json.loads(
            raw,
            object_pairs_hook=_pairs_to_dict,
            parse_float=_parse_float,
            parse_constant=_reject_constant,
        )
    except (ValueError, RecursionError, UnicodeError, OverflowError):
        raise ValueError("invalid JSON") from None

    if not isinstance(value, dict):
        raise ValueError("JSON root must be an object")
    return value


def normalize_cue(text: str) -> str:
    if not isinstance(text, str):
        raise ValueError("cue must be str")
    halfwidth = text.translate(_FULLWIDTH_TABLE)
    return " ".join(halfwidth.lower().split())


def _has_edge_space(value: str) -> bool:
    return value[0].isspace() or value[-1].isspace()


def _has_forbidden_char(value: str) -> bool:
    return any(unicodedata.category(ch) in {"Cc", "Cf", "Cs"} for ch in value)


def validate_graph(
    obj: dict,
    ordered_ids: list[str],
    *,
    context: set[str] | frozenset[str] = frozenset(),
) -> list[dict]:
    if not isinstance(obj, dict):
        raise ValueError("graph must be an object")
    if set(obj.keys()) != {"events"}:
        raise ValueError("invalid graph keys")

    if not isinstance(ordered_ids, list):
        raise ValueError("ordered_ids must be a list")
    positions = {}
    for index, oid in enumerate(ordered_ids):
        if not isinstance(oid, str):
            raise ValueError("invalid ordered id")
        if oid in positions:
            raise ValueError("duplicate ordered id")
        positions[oid] = index

    if not isinstance(context, (set, frozenset)):
        raise ValueError("context must be a set")
    for cid in context:
        if not isinstance(cid, str) or cid not in positions:
            raise ValueError("invalid context id")

    events = obj["events"]
    if not isinstance(events, list):
        raise ValueError("events must be a list")
    if len(events) > 24:
        raise ValueError("too many events")

    seen_events = set()
    for event in events:
        if not isinstance(event, dict):
            raise ValueError("event must be an object")
        if set(event.keys()) != _EVENT_KEYS:
            raise ValueError("invalid event keys")

        source_ids = event["source_ids"]
        if not isinstance(source_ids, list) or not source_ids:
            raise ValueError("invalid source_ids")

        seen_sources = set()
        previous = -1
        has_non_context = False
        for sid in source_ids:
            if not isinstance(sid, str):
                raise ValueError("invalid source id")
            if sid in seen_sources:
                raise ValueError("duplicate source id")
            if sid not in positions:
                raise ValueError("unknown source id")
            position = positions[sid]
            if position <= previous:
                raise ValueError("source ids out of order")
            previous = position
            seen_sources.add(sid)
            if sid not in context:
                has_non_context = True
        if not has_non_context:
            raise ValueError("event lacks non-context source")

        cues = event["cues"]
        if not isinstance(cues, list) or not (1 <= len(cues) <= 8):
            raise ValueError("invalid cues")

        normalized_cues = []
        seen_cues = set()
        for cue in cues:
            if not isinstance(cue, str):
                raise ValueError("invalid cue")
            if not (1 <= len(cue) <= 48):
                raise ValueError("invalid cue length")
            if _has_edge_space(cue) or _has_forbidden_char(cue):
                raise ValueError("invalid cue text")
            normalized = normalize_cue(cue)
            if not normalized or normalized in seen_cues:
                raise ValueError("duplicate or empty normalized cue")
            seen_cues.add(normalized)
            normalized_cues.append(normalized)

        tag = event["tag"]
        if not isinstance(tag, str):
            raise ValueError("invalid tag")
        if not (1 <= len(tag) <= 180):
            raise ValueError("invalid tag length")
        if _has_edge_space(tag) or _has_forbidden_char(tag):
            raise ValueError("invalid tag text")

        event_key = (tuple(source_ids), frozenset(normalized_cues), tag)
        if event_key in seen_events:
            raise ValueError("duplicate event")
        seen_events.add(event_key)

    return events


def validate_step(obj: dict, offered: set[str]) -> tuple[list[str], list[str]]:
    if not isinstance(obj, dict):
        raise ValueError("step must be an object")
    if set(obj.keys()) != _STEP_KEYS:
        raise ValueError("invalid step keys")

    if not isinstance(offered, (set, frozenset)):
        raise ValueError("offered must be a set")
    for item in offered:
        if not isinstance(item, str):
            raise ValueError("invalid offered id")

    result = []
    for key in ("select", "expand"):
        value = obj[key]
        if not isinstance(value, list):
            raise ValueError("step value must be a list")
        if len(value) > 20:
            raise ValueError("step list too long")
        seen = set()
        for item in value:
            if not isinstance(item, str):
                raise ValueError("invalid step id")
            if item in seen:
                raise ValueError("duplicate step id")
            if item not in offered:
                raise ValueError("id not offered")
            seen.add(item)
        result.append(value)

    return result[0], result[1]
