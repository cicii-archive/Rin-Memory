"""Pure resolver for verified, same-topic records. No last-write-wins."""
from __future__ import annotations

_MAIN = frozenset({"set", "update", "correct", "revoke"})
_SUPERSEDING = frozenset({"update", "correct", "revoke"})


def _visible(row: dict, at: str) -> bool:
    return row["event"] <= at and row["effective"] <= at


def _key(row: dict) -> tuple[str, str, str]:
    return row["effective"], row["event"], row["id"]


def resolve(rows: list[dict], at: str, first: bool = False) -> tuple[str, list[str]]:
    if first:
        roots = [
            row
            for row in rows
            if row["kind"] == "set" and _visible(row, at)
        ]
        if not roots:
            return "unknown", []

        earliest = min(row["effective"] for row in roots)
        roots = sorted(
            (row for row in roots if row["effective"] == earliest),
            key=_key,
        )
        if any(not row["available"] for row in roots):
            return "missing", []
        if len(roots) != 1:
            return "conflict", [row["id"] for row in roots]
        return "first", [roots[0]["id"]]

    visible = [
        row
        for row in rows
        if _visible(row, at) and row["kind"] != "propose"
    ]
    main = [row for row in visible if row["kind"] in _MAIN]

    if not main:
        return "unknown", []
    if any(not row["available"] for row in main):
        return "missing", []

    main_ids = {row["id"] for row in main}
    for row in main:
        if any(parent not in main_ids for parent in row["parents"]):
            return "missing", []

    superseded: set[str] = set()
    for row in main:
        if row["kind"] in _SUPERSEDING:
            superseded.update(row["parents"])

    heads = sorted(
        (row for row in main if row["id"] not in superseded),
        key=_key,
    )
    if len(heads) != 1:
        return "conflict", [row["id"] for row in heads]

    head = heads[0]
    if head["kind"] == "revoke":
        return "revoked", [head["id"]]

    adds = [
        row
        for row in visible
        if row["kind"] == "add" and head["id"] in row["parents"]
    ]
    if any(not row["available"] for row in adds):
        return "missing", []

    add_ids = [row["id"] for row in sorted(adds, key=_key)]
    return "active", [head["id"], *add_ids]
