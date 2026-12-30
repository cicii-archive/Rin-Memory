import tempfile
import unittest
from rin2.delivery import Budget, render
from rin2.engine import Engine
from rin2.store import Denied, Message
BUDGET = dict(items=5, bytes=2400, turn_bytes=7200, excerpt=8)
QUERY = "PINE73 交付条件？"

def make_engine(path):
    return Engine(path, budget=Budget(**BUDGET), auto_index=False)

def add(e, project, n=1, tag="x"):
    mids = []
    for i in range(n):
        mids += e.append(project, "src", [Message(i+1, f"t{tag}{i}", "user",
                                              "PINE73 " + str(i) if n>1 else f"PINE73 交付条件 {tag}{i} 其他文本")])
    return mids

class ControlsTest(unittest.TestCase):
    def check(self, r, project=None):
        self.assertIsInstance(r, dict)
        self.assertTrue(all(k in r for k in ("batch", "items", "status", "more")))
        self.assertTrue(r["batch"] is None or isinstance(r["batch"], str))
        self.assertIsInstance(r["items"], list)
        self.assertIsInstance(r["status"], str)
        self.assertIsInstance(r["more"], bool)
        self.assertIsInstance(render(r), str)
        for it in r["items"]:
            self.assertTrue(all(k in it for k in ("id", "span", "text", "project")))
            a, b = it["span"]
            self.assertTrue(0 <= a < b)
            if project is not None:
                self.assertEqual(it["project"], project)
        return {it["id"] for it in r["items"]}

    def test_truncate_tool_wait_restart(self):
        with tempfile.TemporaryDirectory() as d:
            e = make_engine(d)
            try:
                e.s.configure("A", record=True, recall=True)
                mids = add(e, "A", 7, "a")
                r = e.prompt("A", "s1", "n1", QUERY)
                ids = self.check(r, "A")
                self.assertTrue(ids <= set(mids) and len(ids) <= 5 and r["more"])
                self.assertFalse(self.check(e.tool("A", "s1"), "A") & set(mids))
                wids = self.check(e.wait("A", "s1"), "A")
                self.assertTrue(wids <= set(mids) and ids.isdisjoint(wids))
                self.assertEqual(ids | wids, set(mids))
            finally:
                e.close()
            e = make_engine(d)
            try:
                e.s.configure("A", record=True, recall=True)
                ids = self.check(e.prompt("A", "s2", "n1", QUERY), "A")
                self.assertTrue(ids & set(mids))
            finally:
                e.close()

    def test_gap_notice_only_also_counts_toward_the_turn_limit(self):
        from contextlib import closing
        with tempfile.TemporaryDirectory() as home:
            for cap in (16, 185, 1050):
                budget = Budget(items=1, bytes=cap, turn_bytes=1800, excerpt=180)
                sid = "r" + str(cap)
                with self.subTest(bytes=cap), closing(Engine(home, budget=budget, auto_index=False)) as e:
                    e.s.configure("A", record=True, recall=True)
                    e.append("A", "src", [Message(1, "orig", "user", "LOG45 " + '有换行\\n和引号"的长句。'*100)])
                    first = e.prompt("A",sid,"n1","LOG45",strategy="literal")
                    spent = 0
                    for reply in [first, e.wait("A",sid), *(e.compact("A",sid) for _ in range(22))]:
                        size = len(render(reply).encode("utf8"))
                        self.assertLessEqual(size, budget.bytes)
                        self.assertTrue(reply["more"])
                        spent += size
                    self.assertLessEqual(spent, budget.turn_bytes)
                    self.assertEqual(e.s.session("A",sid)["spent"], spent)
                    self.assertEqual(render(reply), "")
                    if cap < 200:
                        self.assertFalse(e.delivery.history("A", sid))
                with closing(Engine(home, budget=budget, auto_index=False)) as e:
                    self.assertEqual(render(e.compact("A",sid)), "")
                    self.assertEqual(e.s.session("A",sid)["spent"], spent)

    def test_compact_isolation(self):
        with tempfile.TemporaryDirectory() as d:
            e = make_engine(d)
            try:
                e.s.configure("A", record=True, recall=True)
                mid = add(e, "A", 1, "c")[0]
                self.assertIn(mid, self.check(e.prompt("A", "c1", "n1", QUERY), "A"))
                self.assertIn(mid, self.check(e.prompt("A", "c2", "n1", QUERY), "A"))
                before = [x["mid"] for x in e.delivery.history("A", "c2")]
                self.assertIn(mid, before)
                self.check(e.compact("A", "c1"))
                self.assertEqual([x["mid"] for x in e.delivery.history("A", "c2")], before)
                self.assertIn(mid, self.check(e.prompt("A", "c3", "n1", QUERY), "A"))
            finally:
                e.close()

    def test_failure_refetch_delete(self):
        with tempfile.TemporaryDirectory() as d:
            e = make_engine(d)
            try:
                e.s.configure("A", record=True, recall=True)
                mid, sid = add(e, "A", 1, "h")[0], "h1"
                r = e.prompt("A", sid, "n1", QUERY)
                self.assertIn(mid, self.check(r, "A"))
                batch = r["batch"]
                self.assertIsInstance(batch, str)
                hist = e.delivery.history("A", sid)
                self.assertTrue(hist and all("text" not in x for x in hist))
                self.assertTrue(all(k in x for x in hist for k in ("mid", "start", "end", "status", "entry", "seq")))
                hit = [x for x in hist if x["mid"] == mid]
                self.assertTrue(hit and hit[0]["status"] == "unknown")
                self.assertTrue(e.delivery.acknowledge("A", sid, batch, "failed"))
                w = e.wait("A", sid)
                self.assertIn(mid, self.check(w, "A"))
                self.assertEqual(w["items"], r["items"])
                b2 = w["batch"]
                self.assertIsInstance(b2, str)
                self.assertTrue(e.delivery.acknowledge("A", sid, b2, "delivered"))
                self.assertTrue(any(x["mid"] == mid for x in e.delivery.history("A", sid)))
                e.s.delete("A", mid)
                self.assertFalse(any(x["mid"] == mid for x in e.delivery.history("A", sid)))
                self.assertNotIn(mid, self.check(e.prompt("A", "h2", "n1", QUERY), "A"))
            finally:
                e.close()

    def test_modes_share_revoke_record_off(self):
        with tempfile.TemporaryDirectory() as d:
            e = make_engine(d)
            try:
                e.s.configure("A", record=True, recall=True)
                e.s.configure("B", record=True, recall=True)
                mid = add(e, "A", 1, "m")[0]
                e.s.share("A", "B", True)
                self.assertIn(mid, self.check(e.prompt("B", "b0", "n1", QUERY, mode="all"), "A"))
                for sid, mode in (("b1", "local"), ("b2", "off")):
                    self.assertNotIn(mid, self.check(e.prompt("B", sid, "n1", QUERY, mode=mode)))
                self.assertNotIn(mid, self.check(e.prompt("B", "bt", "n1", QUERY, mode="turn")))
                self.assertIn(mid, self.check(e.prompt("B", "bt", "n2", QUERY, mode="all"), "A"))
                e.s.share("A", "B", False)
                self.assertNotIn(mid, self.check(e.prompt("B", "b3", "n1", QUERY, mode="all")))
                e.s.configure("A", recall=True)
                self.assertIn(mid, self.check(e.prompt("A", "a1", "n1", QUERY), "A"))
                with self.assertRaises(Denied):
                    e.append("A", "src", [Message(1, "den", "user", "PINE73 新记录")])
            finally:
                e.close()

    def test_replayed_turn_cannot_undo_a_newer_denial_after_restart(self):
        from contextlib import closing
        with tempfile.TemporaryDirectory() as home:
            with closing(make_engine(home)) as e:
                e.s.configure("A", record=True, recall=True)
                add(e, "A")
                self.assertTrue(e.prompt("A", "r", "first", QUERY)["items"])
                e.prompt("A", "r", "second", QUERY, mode="turn")
            with closing(make_engine(home)) as e:
                self.assertFalse(e.prompt("A", "r", "first", QUERY)["items"])
                self.assertFalse(e.compact("A", "r")["items"])
                self.assertEqual(e.s.session("A", "r")["turn"], 2)
                self.assertFalse(e.wait("A", "r")["items"])
                self.assertFalse(e.tool("A", "r")["items"])
                self.assertTrue(e.prompt("A", "another", "first", QUERY)["items"])
                e.prompt("A", "r", "third", QUERY)
                self.assertTrue(e.compact("A", "r")["items"])

if __name__ == "__main__":
    unittest.main()
