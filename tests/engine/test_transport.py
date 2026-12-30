from io import BytesIO
import struct
import unittest
from datetime import datetime, timezone

from rin2.mcp import caller
from rin2.visible import decode
from rin2.wire import receive, send

MAX = 2 * 1024 * 1024


def _frame(data): return struct.pack(">I", len(data)) + data


def _event(item, sid="r", turn="x", ts="2026-01-01T10:00:00Z", kind="item_completed", row_type="event_msg"):
    return {"type": row_type, "timestamp": ts, "payload": {"type": kind, "thread_id": sid, "turn_id": turn, "item": item}}


def _call(name, args=None, thread="r", meta=True):
    out = {"name": name, "arguments": {} if args is None else args}
    if meta: out["_meta"] = {"threadId": thread}
    return out


class FakeChannel:
    def __init__(self):
        self.buf = BytesIO()

    def sendall(self, raw):
        self.buf.write(raw)

    def finish(self):
        self.buf.seek(0)

    def recv(self, n):
        return self.buf.read(n)


class _SmallReads:
    def __init__(self, sock): self.sock = sock
    def recv(self, size): return self.sock.recv(min(size, 1))


class WireTest(unittest.TestCase):
    def pair(self):
        channel = FakeChannel()
        return channel, channel

    def bad(self, raw):
        a, b = self.pair()
        a.sendall(raw)
        a.finish()
        with self.assertRaises(ValueError): receive(b)

    def test_fragmented(self):
        a, b = self.pair()
        send(a, {"text": "合成"})
        a.finish()
        self.assertEqual(receive(_SmallReads(b)), {"text": "合成"})

    def test_back_to_back(self):
        a, b = self.pair()
        send(a, {"n": 1})
        send(a, {"n": 2})
        a.finish()
        self.assertEqual(receive(b), {"n": 1})
        self.assertEqual(receive(b), {"n": 2})

    def test_malformed_frames(self):
        a, _ = self.pair()
        with self.assertRaises(ValueError): send(a, ["not", "object"])
        cases = [_frame(x) for x in (b"[]", b'"x"', b"null", b'{"a":"\xff"}', b'{"a":1,"a":2}', b'{"a":NaN}', b'{"a":1e999}')]
        cases += [b"\x00\x00", struct.pack(">I", 50) + b'{"a":1}', struct.pack(">I", MAX + 1)]
        for raw in cases:
            with self.subTest(raw=raw[:8]): self.bad(raw)


class VisibleTest(unittest.TestCase):
    def assert_ts(self, ts):
        if isinstance(ts, str): ts = datetime.fromisoformat(ts.replace("Z", "+00:00"))
        self.assertIsNotNone(ts.tzinfo)
        self.assertEqual(ts.astimezone(timezone.utc), datetime(2026, 1, 1, 10, tzinfo=timezone.utc))

    def check(self, item, phase, body):
        got = decode(_event(item), "r")
        self.assertEqual(got[:3], (item["id"], "x", phase))
        self.assertEqual(got[4], body)
        self.assert_ts(got[3])

    def test_messages(self):
        row = {"type": "event_msg", "timestamp": "2026-01-01T10:00:00Z", "payload": {"type": "item_completed", "thread_id": "r", "turn_id": "x", "item": {"type": "UserMessage", "id": "msg1", "content": [{"type": "text", "text": "合成例 "}]}}}
        got = decode(row, "r")
        self.assertEqual(got[:3], ("msg1", "x", "user"))
        self.assertEqual(got[4], "合成例 ")
        self.assert_ts(got[3])
        for phase, want in (("commentary", "commentary"), ("final_answer", "final")):
            with self.subTest(phase=phase):
                item = {"type": "AgentMessage", "id": "a1", "phase": phase, "content": [{"type": "text", "text": "回复"}]}
                self.check(item, want, "回复")
        for item in (
            {"type": "UserMessage", "id": "m1", "content": [{"type": "text", "text": "文字"}, {"type": "image", "url": "data:image/png;base64,AA"}]},
            {"type": "UserMessage", "id": "m2", "attachments": [{"name": "a"}], "content": [{"type": "text", "text": "文字"}, {"type": "attachment", "name": "a"}]},
        ):
            with self.subTest(item=item["id"]): self.check(item, "user", None)

    def test_ignored_and_errors(self):
        user = {"type": "UserMessage", "id": "m", "content": [{"type": "text", "text": "x"}]}
        for row in (_event({"type": "Reasoning", "id": "z", "content": []}), _event(user, kind="turn_started"), _event(user, row_type="response_item")):
            with self.subTest(row=row): self.assertIsNone(decode(row, "r"))
        with self.assertRaises(ValueError): decode(_event(user), "other")
        no_item = _event({"type": "UserMessage", "content": [{"type": "text", "text": "x"}]})
        no_turn = _event(dict(user)); del no_turn["payload"]["turn_id"]
        no_thread = _event(dict(user)); del no_thread["payload"]["thread_id"]
        for row in (no_item, no_turn, no_thread):
            with self.subTest(row=row), self.assertRaises(ValueError): decode(row, "r")
        with self.assertRaises(ValueError): decode(_event(user, ts="2026-01-01T10:00:00"), "r")


class McpCallerTest(unittest.TestCase):
    def test_caller(self):
        self.assertEqual(caller({"name": "wait_for_memory", "_meta": {"threadId": "r"}, "arguments": {}}), ("r", "wait"))
        self.assertEqual(caller(_call("pull_if_ready", {"session_id": "r", "tool_name": "tool"})), ("r", "tool"))
        cases = (
            _call("wait_for_memory", meta=False),
            _call("wait_for_memory", {"extra": 1}),
            _call("pull_if_ready", {"session_id": "r", "tool_name": "tool"}, meta=False),
            _call("pull_if_ready", {"tool_name": "tool"}),
            _call("pull_if_ready", {"session_id": "r"}),
            _call("pull_if_ready", {"session_id": "s", "tool_name": "tool"}),
            _call("pull_if_ready", {"session_id": "r", "tool_name": "tool", "extra": 1}),
            _call("pull_if_ready", {"session_id": "r", "tool_name": "mcp__rin2__wait_for_memory"}),
            _call("pull_if_ready", {"session_id": "r", "tool_name": "mcp__rin2__pull_if_ready"}),
            _call("mcp__rin2__wait_for_memory"),
        )
        for params in cases:
            with self.subTest(params=params): self.assertIsNone(caller(params))
