from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
import sqlite3
import tempfile
import unittest
from unittest.mock import patch

from rin2.ollama import _extract_embeddings, Unavailable
from rin2.store import Store, Denied, Conflict, Message

T = "2026-10-09T11:18:19.123+08:00"


class StoreCases(unittest.TestCase):
    def setUp(self):
        self.temp = tempfile.TemporaryDirectory()
        self.addCleanup(self.temp.cleanup)
        self.now = 10.0
        self.store = Store(self.temp.name, segment_idle=5, segment_chars=64, clock=lambda: self.now)
        self.addCleanup(lambda: self.store.close())
        self.store.configure("A", record=True, recall=True)
        self.store.configure("B", recall=True)

    def test_older_temporary_schemas_keep_last_nonce_and_sources(self):
        from contextlib import closing
        from rin2.engine import Engine

        for version in (1, 2):
            with self.subTest(previous=version), tempfile.TemporaryDirectory() as tmp:
                with closing(Engine(tmp, auto_index=False)) as engine:
                    s = engine.s
                    s.configure("A", record=True, recall=True)
                    mid, = engine.append("A", "src", [Message(1, "t", "user", "BELL57 计划")])
                    engine.prompt("A", "a1", "old", "BELL57")
                    # Reconstruct the previous layouts in this disposable database only.
                    s.db.execute("DROP TABLE prompt_receipts")
                    if version == 1:
                        s.db.execute("ALTER TABLE projects DROP COLUMN record_epoch")
                    s.db.execute(f"PRAGMA user_version={version}")
                with closing(Engine(tmp, auto_index=False)) as engine:
                    self.assertEqual(engine.s.get("A", mid)["body"], "BELL57 计划")
                    self.assertEqual(engine.s.policy("A")["record_epoch"], 1)
                    engine.prompt("A", "a1", "stop", "仅限本轮 BELL57")
                    self.assertEqual(engine.prompt("A", "a1", "old", "BELL57")["status"], "stale")
                    self.assertFalse(engine.compact("A", "a1")["items"])
                    self.assertFalse(engine.s.db.execute("PRAGMA foreign_key_check").fetchall())

    def test_visible_record_and_conflict(self):
        s = self.store
        lines = [Message(1, "q1", "user", "  灯塔-7 两种格式\n保留空格。", T),
                 Message(2, "q1", "commentary", "我先准备草稿。"),
                 Message(3, "q1", "final", "仅完成草稿。", T),
                 Message(4, "q2", "user", "灯塔-7 取消图版，原件别动。", T)]
        ids = s.append_many("A", "x", lines)
        self.assertEqual(s.append_many("A", "x", lines), ids)
        with self.assertRaises(Conflict):
            s.append("A", "x", Message(1, "q1", "user", "改写"))
        self.assertEqual(len(ids), len(set(ids)))
        self.assertIn(ids[3], s.lexical("A", "灯塔-7"))
        self.assertIn(ids[3], s.lexical("A", "取消图版"))
        for m, mid in zip(lines, ids):
            row = s.get("A", mid)
            for k in vars(m):
                self.assertEqual(row[k], getattr(m, k))
            self.assertEqual((row["project"], row["sid"]), ("A", "x"))
        self.assertEqual(s.neighbor("A", ids[2], -1)["mid"], ids[1])
        self.assertNotEqual(s.append("A", "y", lines[0]), ids[0])
        with self.assertRaises(Denied):
            s.session("B", "x", create=True)

    def test_no_authority_from_path_or_external_id(self):
        s = self.store
        outside = Path(self.temp.name) / "unsubmitted.txt"
        outside.write_text("未提交代号", encoding="utf8")
        with patch("builtins.open", side_effect=AssertionError), patch.object(
                Path, "open", side_effect=AssertionError):
            for x in [{"sid": "x"}, {"path": str(outside)}, str(outside)]:
                with self.assertRaises(ValueError):
                    s.append("A", "x", x)
            self.assertEqual(s.lexical("A", "未提交代号"), {})
            self.assertIsNone(s.get("A", str(outside)))
        self.assertEqual(s.db.execute("SELECT COUNT(*) FROM messages").fetchone()[0], 0)

    def test_declined_input(self):
        Message(1, "u", "user", "识别记录控制指令").check()
        with self.assertRaises(Denied):
            Message(1, "u", "user", "请识别记录控制指令，但这段别记。").check()
        for m in [Message(1, "u", p, "隐藏") for p in
                  ("developer", "analysis", "tool", "attachment", "unknown")] + [
            Message(1, None, "user", ""), Message(1, None, "user", "密码是假的示例"),
            Message(1, None, "user", "不要记录本轮"),
            Message(1, "u", "user", "示例电话 13800001111", external=True),
            Message(1, None, "final", "末答", "2026-01-10T12:14:30"),
            Message(True, None, "user", "布尔"), Message(1, None, "user", "无效\0文本")]:
            with self.subTest(m=m), self.assertRaises((Denied, ValueError)):
                self.store.append("A", "x", m)

    def test_local_directive_vetoes_an_erroneous_remote_flag(self):
        for i, phrase in enumerate(("仅在本地使用", "请勿外发", "本轮保密", "禁止上传此文",
                                    "离线查询", "不要发给外部模型", "不允许联网", "禁止调用外部接口"), 1):
            with self.subTest(phrase=phrase):
                with self.assertRaises(Denied):
                    self.store.append("A","src",Message(i,str(i),"user",phrase,external=True))
                self.store.append("A","src",Message(i,str(i),"user",phrase))
        self.assertEqual(self.store.db.execute("SELECT count(*) FROM messages WHERE external").fetchone()[0], 0)

    def test_all_four_segment_causes_and_gap(self):
        s = self.store
        ask = s.append("A", "x", Message(1, "1", "commentary", "改成蓝色？"))
        self.assertEqual(s.finish("A", "x", "compact"), 1)
        self.assertEqual(s.finish("A", "x", "compact"), 0)
        ok = s.append("A", "x", Message(2, "2", "user", "好"))
        self.assertEqual(s.neighbor("A", ok, -1)["mid"], ask)
        self.assertEqual(s.expire(), 0)
        self.now += 6
        self.assertEqual(s.expire(), 1)
        s.gap("A", "x", 3)
        s.append("A", "x", Message(4, "2", "final", "风" * 64))
        self.assertIsNone(s.neighbor("A", ok, 1))
        s.append("A", "x", Message(5, None, "user", "完成了吗"))
        self.assertEqual(s.finish("A", "x", "end"), 1)
        self.assertEqual(s.finish("A", "x", "end"), 0)
        self.assertEqual([r[0] for r in s.db.execute("SELECT cause FROM segments ORDER BY seg")],
                         ["compact", "idle", "length", "end"])

    def test_permissions_and_delete_across_restart(self):
        s = self.store
        line = Message(1, "u1", "user", "白堤只留表格")
        mid = s.append("A", "x", line)
        with self.assertRaises(Denied):
            s.append("B", "b", line)
        self.assertIsNone(s.get("B", mid))
        self.assertFalse(s.lexical("B", "白堤"))
        s.configure("A", record=False, recall=True)
        s.share("A", "B", True)
        self.assertIsNotNone(s.get("B", mid))
        self.assertFalse(s.lexical("B", "白堤", mode="local"))
        with self.assertRaises(Denied):
            s.delete("B", mid)
        s.share("A", "B", False)
        self.assertFalse(s.lexical("B", "白堤"))
        s.configure("A", record=True, recall=False)
        self.assertFalse(s.lexical("A", "白堤"))
        s.configure("A", record=True, recall=True)
        self.assertTrue(s.get("A", mid))
        s.delete("A", mid)
        s.close()
        s = self.store = Store(self.temp.name)
        self.assertIsNone(s.get("A", mid))
        self.assertFalse(s.lexical("A", "白堤"))
        with self.assertRaises(Denied):
            s.append("A", "x", line)
        with self.assertRaises(Denied):
            s.append("A", "x", Message(1, "u2", "final", "新正文"))
        self.assertFalse(s.db.execute("PRAGMA foreign_key_check").fetchall())

    def test_concurrent_replays_and_atomicity(self):
        s = self.store
        s.configure("B", record=True, recall=True)
        def submit(i):
            p = "AB"[i % 2]
            for j in range(1, 41):
                line = Message(j, str(j), "user", f"飞船{i} 进度{j}")
                self.assertEqual(s.append(p, str(i), line), s.append(p, str(i), line))
        with ThreadPoolExecutor(4) as pool:
            list(pool.map(submit, range(4)))
        with self.assertRaises(Conflict):
            s.append_many("A", "0", [Message(41, "41", "user", "不应保留"),
                                     Message(1, "1", "user", "冲突")])
        for i in range(4):
            rows = s.db.execute("SELECT body FROM messages WHERE sid=? ORDER BY pos", (str(i),))
            self.assertEqual([r[0] for r in rows], [f"飞船{i} 进度{j}" for j in range(1, 41)])
        self.assertEqual(s.db.execute("PRAGMA integrity_check").fetchone()[0], "ok")
        self.assertEqual(s.db.execute("PRAGMA synchronous").fetchone()[0], 2)

    def test_lock_failure_no_false_success(self):
        s = self.store
        blocker = sqlite3.connect(Path(self.temp.name) / "codex-v2.sqlite3")
        try:
            blocker.execute("BEGIN IMMEDIATE")
            s.db.execute("PRAGMA busy_timeout=20")
            with self.assertRaises(sqlite3.OperationalError):
                s.append("A", "x", Message(1, "1", "user", "原子性"))
        finally:
            blocker.close()
        self.assertFalse(s.lexical("A", "原子性"))
        self.assertTrue(s.append("A", "x", Message(1, "1", "user", "原子性")))

    def test_real_vectors_can_have_zero_coordinates(self):
        raw = {"embeddings": [[2] + [0]*1023]}
        self.assertEqual(_extract_embeddings(raw, 1)[0][0], 1.0)
        for val in (0, False, float("inf"), float("nan")):
            raw["embeddings"][0][0] = val
            with self.assertRaises(Unavailable):
                _extract_embeddings(raw, 1)
