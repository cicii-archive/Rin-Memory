import tempfile
import unittest
from contextlib import closing

from rin2.engine import Engine
from rin2.store import Message


class RuleRegressionTests(unittest.TestCase):
    def setUp(self):
        self.tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmpdir.cleanup)
        self.e = self.enterContext(closing(Engine(self.tmpdir.name, auto_index=False)))
        self.e.s.configure("A", record=True, recall=True)
        self.e.s.configure("B", record=True, recall=True)
        self.e.s.share("A", "B", True)
        self.e.append("A", "authorA", [Message(1, "t1", "user", "PINE71 计划甲")])
        self.e.append("B", "authorB", [Message(1, "t2", "user", "PINE71 计划乙")])

    def test_recall_questions_and_vetoes(self):
        questions = (
            "这次能不能召回导出计划？", "你能不能再帮我查一下",
            "能不能检索", "能不能回忆", "那要不要查", "用不用搜", "查不查",
            "你能不能用记忆", "可不可以调取",
        )
        vetoes = (
            "不能召回", "不能再帮我查", "不要查", "不用搜", "别查", "不能用记忆",
            "能不能不查", "能不能不要查", "能不能别再查", "能不能只看本轮",
            "能不能查？先别查", "不要检索，你能不能回忆", "要不要查？拒查",
            "这项功能不能查", "摘要不要查", "费用不用搜", "不查不查",
        )
        for i, phrase in enumerate(questions + vetoes):
            with self.subTest(phrase=phrase):
                sid = f"question{i}"
                first = self.e.prompt("B", sid, "t", f"{phrase} PINE71", strategy="literal")
                wait = self.e.wait("B", sid)
                if phrase in questions:
                    self.assertEqual({item["project"] for item in first["items"]}, {"A", "B"})
                    self.assertNotEqual(wait["status"], "denied")
                else:
                    self.assertEqual(first["status"], "denied")
                    self.assertEqual(wait["status"], "denied")
                    self.assertFalse(self.e.compact("B", sid)["items"])

    def test_scope_through_all_entries(self):
        refusals = [
            "仅限本轮",
            "本轮不要使用历史记录",
            "不要检索记忆",
            "只基于这条消息",
            "禁止读取历史",
            "只看本次对话", "不看往事", "别查我的历史", "不要调用二代记忆",
        ]
        projects = [
            "仅查本项目",
            "限当前项目",
            "只用本项目记忆",
            "不要跨项目",
            "仅在本工作区检索",
            "只在当前项目内搜", "只用当前项目", "只在这里查",
        ]
        cases = [("查询", {"A", "B"})]
        cases.extend((p, {"B"}) for p in projects)
        cases.extend((r, set()) for r in refusals)
        cases.extend((r + " " + p, set()) for r in refusals for p in projects)
        for i, (phrase, expected) in enumerate(cases):
            with self.subTest(phrase=phrase):
                sid = f"reader{i}"
                first = self.e.prompt("B", sid, "t0", f"{phrase} PINE71", strategy="literal")
                tool = self.e.tool("B", sid)
                wait = self.e.wait("B", sid)
                compact = self.e.compact("B", sid)
                for result in (first, compact):
                    self.assertEqual({it["project"] for it in result["items"]}, expected)
                self.assertFalse(tool["items"])
                self.assertFalse(wait["items"])
                candidates = self.e.s.db.execute(
                    "SELECT project FROM active JOIN messages USING(mid) WHERE active.sid=?", (sid,))
                self.assertEqual({r[0] for r in candidates}, expected)
