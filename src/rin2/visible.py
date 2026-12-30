"""Decode only completed visible messages, with attachment gaps."""
from datetime import datetime
import re

_ID_RE = re.compile(r"[A-Za-z0-9_.:-]{1,128}")
_ATTACHMENT_HEADER = "# Files mentioned by the user:"


def _valid_id(value: object) -> bool:
    return isinstance(value, str) and _ID_RE.fullmatch(value) is not None


def _valid_timestamp(value: object) -> bool:
    if not isinstance(value, str) or not value:
        return False
    try:
        parsed = datetime.fromisoformat(value)
    except ValueError:
        return False
    return parsed.tzinfo is not None and parsed.utcoffset() is not None


def plain_prompt(event: dict) -> bool:
    body = event.get("prompt")
    return (isinstance(body, str) and not body.lstrip().startswith(_ATTACHMENT_HEADER)
            and not any(event.get(k) for k in ("attachments","files","images","local_images")))


def _extract_body(content: object) -> str | None:
    if not isinstance(content, list) or not content:
        return None
    parts: list[str] = []
    for part in content:
        if not isinstance(part, dict) or part.get("type") not in ("text", "Text"):
            return None
        text = part.get("text")
        if not isinstance(text, str):
            return None
        parts.append(text)
    body = "".join(parts)
    if not body.strip():
        return None
    if body.lstrip().startswith(_ATTACHMENT_HEADER) or any(
        part.lstrip().startswith(_ATTACHMENT_HEADER) for part in parts
    ):
        return None
    return body


def decode(row: dict, sid: str) -> tuple[str, str, str, str, str | None] | None:
    if not isinstance(row, dict) or row.get("type") != "event_msg":
        return None
    payload = row.get("payload")
    if not isinstance(payload, dict) or payload.get("type") != "item_completed":
        return None
    item = payload.get("item")
    if not isinstance(item, dict):
        return None

    item_type = item.get("type")
    if item_type == "UserMessage":
        phase = "user"
    elif item_type == "AgentMessage":
        phase = item.get("phase")
        if phase not in ("commentary", "final_answer"):
            return None
        if phase == "final_answer":
            phase = "final"
    else:
        return None

    if not _valid_id(sid) or payload.get("thread_id") != sid:
        raise ValueError("invalid thread_id")
    turn_id = payload.get("turn_id")
    item_id = item.get("id")
    if not _valid_id(turn_id) or not _valid_id(item_id):
        raise ValueError("invalid message identifiers")
    timestamp = row.get("timestamp")
    if not _valid_timestamp(timestamp):
        raise ValueError("invalid timestamp")
    body = _extract_body(item.get("content"))
    return item_id, turn_id, phase, timestamp, body
