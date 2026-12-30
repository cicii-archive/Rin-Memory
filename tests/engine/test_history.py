import tempfile
import unittest
from contextlib import closing
from datetime import datetime

from rin2.delivery import Budget, render
from rin2.engine import Engine
from rin2.store import Message

BODY = "LOG45 " + "有换行\n和引号\"的长句。" * 100
STAMP = "2026-01-02T01:02:03+08:00"
FIELDS = {
    "seq", "batch", "sid", "turn", "entry", "stamp",
    "mid", "start", "end", "status", "visible", "project",
}


def seed(e):
    e.s.configure("A", record=True, recall=True)
    mid, = e.append("A", "src", [Message(1, "orig", "user", BODY, STAMP)])
    e.finish("A", "src")
    return mid


class MemoryDeliveryRegression(unittest.TestCase):
    def check_history(self, e, mid, sent):
        hist = e.delivery.history("A", "reader")
        self.assertEqual(len(hist),len(sent))
        self.assertEqual([h["seq"] for h in hist], sorted({h["seq"] for h in hist}))
        self.assertEqual(len({h["batch"] for h in hist}), len(hist))
        for row, (result, entry, status, visible, turn) in zip(hist, sent, strict=True):
            self.assertEqual(set(row), FIELDS)
            self.assertEqual((row["project"],row["sid"],row["turn"]), ("A","reader",turn))
            self.assertIsNotNone(datetime.fromisoformat(row["stamp"]).utcoffset())
            self.assertEqual((row["batch"],row["entry"]), (result["batch"],entry))
            self.assertEqual((row["status"],row["visible"]), (status,visible))
            piece, = result["items"]
            a,b = row["start"],row["end"]
            self.assertEqual((row["mid"],a,b), (mid,*piece["span"]))
            self.assertEqual(piece["id"],mid)
            self.assertTrue(piece["excerpt"])
            self.assertEqual(piece["text"],BODY[a:b])

    def test_retry_ack_compact_restart_and_delete_history(self):
        budget = Budget(items=1, excerpt=20, bytes=1400, turn_bytes=7200)
        with tempfile.TemporaryDirectory() as home:
            with closing(Engine(home, auto_index=False, budget=budget)) as e:
                mid = seed(e)
                first = e.prompt("A", "reader", "n1", "LOG45", strategy="literal")
                self.assertEqual(first["items"][0]["span"], [0,20])
                def mark_once(r, status):
                    ack = e.delivery.acknowledge
                    self.assertTrue(ack("A","reader",r["batch"],status))
                    for again in ("delivered","failed"):
                        self.assertFalse(ack("A","reader",r["batch"],again))
                mark_once(first,"failed")
                retry = e.wait("A","reader")
                self.assertEqual(retry["items"],first["items"])
                mark_once(retry,"delivered")
                restored = e.compact("A","reader")
                self.assertEqual(restored["items"],first["items"])
            with closing(Engine(home, auto_index=False, budget=budget)) as e:
                self.check_history(e,mid,[(first,"user","failed",0,1),
                                          (retry,"wait","delivered",0,1),
                                          (restored,"compact","unknown",1,1)])
                e.s.delete("A",mid)
                self.assertEqual(e.delivery.history("A","reader"), [])

    def test_turn_budget_history_and_new_nonce(self):
        budget = Budget(items=1, excerpt=180, bytes=1050, turn_bytes=1800)
        with tempfile.TemporaryDirectory() as home, closing(
                Engine(home, auto_index=False, budget=budget)) as e:
            mid = seed(e)
            first = e.prompt("A","reader","n1","LOG45",strategy="literal")
            self.assertFalse(render(e.tool("A","reader")))
            second = e.wait("A","reader")
            self.assertEqual(first["items"][0]["span"][1],second["items"][0]["span"][0])
            attempts = [e.compact("A","reader") for _ in range(3)]
            self.assertTrue(all(r["more"] and not r["items"] for r in attempts))
            sizes = [len(render(r).encode("utf8")) for r in (first,second,*attempts)]
            self.assertLessEqual(max(sizes),budget.bytes)
            self.assertLessEqual(sum(sizes),budget.turn_bytes)
            self.assertEqual(sum(sizes),e.s.session("A","reader")["spent"])
            current = e.prompt("A","reader","n2","LOG45",strategy="literal")
            self.assertEqual(current["items"],first["items"])
            self.assertEqual(len(render(current).encode("utf8")),e.s.session("A","reader")["spent"])
            self.check_history(e,mid,[(first,"user","unknown",0,1),
                                      (second,"wait","unknown",0,1),
                                      (current,"user","unknown",1,2)])
