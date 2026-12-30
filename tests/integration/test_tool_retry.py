"""Same-turn retry for an active pointer omitted from the initial batch."""
from dataclasses import replace
import tempfile
import unittest
from unittest.mock import Mock, patch

from rin2.delivery import Budget, render
from rin2.follow import LPlus
from rin2.store import Message


def ids(result):
    return [p["id"] for p in result["items"]]


class ToolRetry(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.remote = Mock()
        self.remote.step.return_value = {"select": [], "expand": []}
        self.e = LPlus(tmp.name, automatic=True, remote=self.remote, auto_index=False)
        self.addCleanup(self.e.close)
        self.e.s.configure("A", record=True, recall=True, remote=True)
        self.epoch = self.e.s.policy("A")["epoch"]
        self.mids = []
        for i in range(8):
            body = "取消原计划" if i == 7 else f"海港观测记录第{i}条，雨停了。"
            msg = Message(1, "t", "user", body, "2026-01-01T00:00:00Z", True)
            self.mids.extend(self.e.append("A", f"s{i}", [msg]))

    def prompt(self, nonce="n", count=7):
        with patch.object(self.e.s, "lexical", return_value=dict.fromkeys(self.mids[:count], 1)):
            out = self.e.prompt("A", "reader", nonce, "海港观测记录", allow_remote=True,
                                approved_epoch=self.epoch)
        with self.e.signal:
            self.assertTrue(self.e.signal.wait_for(lambda: not self.e.futures, timeout=5))
        self.ticket, status, _ = self.e.runs["reader"]
        self.assertEqual(status, "done")
        return out

    def publish(self, *indices):
        return self.e.publish(self.ticket, {self.mids[i]: self.mids[0] for i in indices})

    def tool(self):
        return self.e.tool("A", "reader")

    def budget(self, **kw):
        self.e.budget = self.e.delivery.budget = Budget(**kw)

    def test_real_walk_order_one_per_turn_without_sampling(self):
        self.remote.step.return_value = {"select": ["m0", "m6", "m5"], "expand": []}
        out = self.prompt()
        self.assertEqual(ids(out), self.mids[:5])
        self.assertEqual(ids(self.tool()), [self.mids[6]])
        self.assertTrue(self.publish(5))
        self.assertFalse(ids(self.tool()))
        self.remote.step.assert_called_once()

    def test_bytes(self):
        self.budget(bytes=850)
        out = self.prompt()
        self.assertLess(len(ids(out)), 5)
        self.assertNotIn(self.mids[5], ids(out))
        self.assertTrue(self.publish(5))
        late = self.tool()
        self.assertIn(self.mids[5], ids(late))
        self.assertLessEqual(len(render(late).encode()), 850)
        self.assertFalse(ids(self.tool()))

    def test_priority_over_other_fresh_items(self):
        self.budget(items=1)
        self.prompt()
        self.assertTrue(self.publish(7, 5))
        self.assertEqual(ids(self.tool()), [self.mids[5]])
        self.assertFalse(ids(self.tool()))

    def test_partial_seen_and_unselected_are_excluded(self):
        self.budget(excerpt=5)
        first = self.prompt()
        self.assertTrue(all(p["excerpt"] for p in first["items"]))
        self.assertTrue(self.publish(0, 1))
        self.assertFalse(ids(self.tool()))
        self.assertTrue(self.publish(6))
        self.assertEqual(ids(self.tool()), [self.mids[6]])
        self.assertFalse(ids(self.tool()))

    def test_remaining_budget_is_not_extended(self):
        self.budget(items=1, bytes=650, turn_bytes=650)
        first = self.prompt()
        self.assertEqual(ids(first), self.mids[:1])
        self.assertTrue(self.publish(5))
        late = self.tool()
        self.assertFalse(ids(late))
        self.assertLessEqual(sum(len(render(r).encode()) for r in (first, late)), 650)
        self.assertFalse(ids(self.tool()))

    def test_wait_consumes_pending_retry(self):
        self.prompt()
        self.assertTrue(self.publish(5))
        self.assertIn(self.mids[5], ids(self.e.wait("A", "reader")))
        self.assertFalse(ids(self.tool()))

    def test_wait_before_publish_excludes_delivered_pointer(self):
        self.budget(items=1)
        self.prompt()
        self.assertEqual(ids(self.e.wait("A", "reader")), [self.mids[1]])
        self.assertTrue(self.publish(1, 6))
        self.assertEqual(ids(self.tool()), [self.mids[6]])

    def test_previous_visible_evidence_not_requeued(self):
        self.prompt(count=2)
        self.budget(items=1)
        self.prompt(nonce="next")
        self.assertTrue(self.publish(1, 6))
        self.assertEqual(ids(self.tool()), [self.mids[6]])

    def test_invalid_batch_stale_turn_and_revocation(self):
        self.prompt()
        self.assertFalse(self.e.publish(self.ticket,
                         {self.mids[6]: self.mids[0], self.mids[5]: "not-a-root"}))
        self.assertFalse(ids(self.tool()))
        self.assertTrue(self.e.publish(replace(self.ticket, turn=self.ticket.turn-1),
                                      {self.mids[5]: self.mids[0]}))
        self.assertFalse(ids(self.tool()))
        self.assertTrue(self.publish(6))
        self.e.s.configure("A", record=True, recall=True, remote=False)
        self.assertFalse(ids(self.tool()))

    def test_new_prompt_discards_pending_retry(self):
        self.prompt()
        self.assertTrue(self.publish(6))
        self.prompt(nonce="next")
        self.assertFalse(ids(self.tool()))
