import json
import unittest
from unittest.mock import patch

from rin2.adapter import hook
from rin2.capture import permit, submit
from rin2.service import request, profile, PROFILE, ENDPOINT
from rin2.store import Denied

from tests.engine.helpers import lab,inspect_db


class CaptureCases(unittest.TestCase):
    def setUp(self):
        manager = lab()
        base, home = manager.__enter__()
        self.addCleanup(manager.__exit__,None,None,None)
        self.home = home
        self.root = base/"A"
        self.codex = base/"isolated"
        sessions = self.codex/"sessions"
        sessions.mkdir(parents=True)
        self.config = dict(profile(home), codex_home=str(self.codex))
        (home/PROFILE).write_text(json.dumps(self.config),encoding="utf8")
        self.source = sessions/"rollout-2026-aa.jsonl"
        self.event = dict(hook_event_name="Stop",cwd=str(self.root),session_id="aa",
                          transcript_path=str(self.source))
        self.line(dict(type="session_meta",payload=dict(id="aa",cwd=str(self.root))))
        permit(home,"A","aa",self.source)

    def line(self,event):
        with self.source.open("ab") as out:
            out.write((json.dumps(event)+"\n").encode())

    def add(self,n,body,kind="UserMessage",phase=None,turn=None):
        self.line(dict(type="event_msg",timestamp="2026-07-04T08:00:00Z",payload=dict(
            type="item_completed",thread_id="aa",turn_id=turn or "t"+str(n),
            item=dict(id="p"+str(n),type=kind,content=[dict(type="text",text=body)],phase=phase))))

    def test_visibility_gaps_and_replays(self):
        self.add(1,"下周出发")
        self.add(2,"隐藏推理","Reasoning")
        self.add(3,"工具输出","CommandExecution")
        self.add(4,"仅为草图","AgentMessage","commentary","t1")
        self.add(5,"# Files mentioned by the user:\n照片\n## My request:\n内容")
        self.add(6,"这条不要记录")
        self.add(7,"同轮回复","AgentMessage","final_answer","t6")
        self.assertEqual(submit(self.home,"A","aa",self.event),dict(saved=2,gaps=3,position=5))
        interrupt = dict(self.event,hook_event_name="Interrupt")
        self.assertEqual(submit(self.home,"A","aa",interrupt)["gaps"],1)
        self.assertEqual(submit(self.home,"A","aa",interrupt)["gaps"],0)
        self.add(8,"新回合")
        self.assertEqual(submit(self.home,"A","aa",self.event)["saved"],1)
        self.assertEqual(submit(self.home,"A","aa",self.event)["saved"],0)
        with inspect_db(self.home) as db:
            self.assertEqual([tuple(r) for r in db.execute("SELECT pos,body FROM messages ORDER BY pos")],
                             [(1,"下周出发"),(2,"仅为草图"),(7,"新回合")])
            self.assertEqual([r[0] for r in db.execute("SELECT pos FROM gaps ORDER BY pos")],[3,4,5,6])
        self.source.write_bytes(b"")
        with self.assertRaises((ValueError,Denied)):
            submit(self.home,"A","aa",self.event)

    def test_message_gap_does_not_suppress_later_visible_text(self):
        self.add(1, "请检查归档规则。")
        self.add(2, "发现一个隐私风险。", "AgentMessage", "commentary", "t1")
        self.add(3, "测试联系地址 fake@example.invalid", "AgentMessage", "commentary", "t1")
        self.add(4, "检查完毕。", "AgentMessage", "commentary", "t1")
        self.assertEqual(submit(self.home, "A", "aa", self.event),
                         dict(saved=3, gaps=1, position=4))
        self.add(5, "第三方私人信息仍然拦截，隐私过滤已核对。", "AgentMessage", "final_answer", "t1")
        self.add(6, "访问 https://example.invalid/test")
        self.add(7, "这段操作已经结束。", "AgentMessage", "final_answer", "t6")
        self.assertEqual(submit(self.home, "A", "aa", self.event),
                         dict(saved=2, gaps=1, position=7))
        self.assertEqual(submit(self.home, "A", "aa", self.event),
                         dict(saved=0, gaps=0, position=7))
        with inspect_db(self.home) as db:
            self.assertEqual([r[0] for r in db.execute("SELECT pos FROM messages ORDER BY pos")],
                             [1, 2, 4, 5, 7])
            self.assertEqual([r[0] for r in db.execute("SELECT pos FROM gaps ORDER BY pos")],[3, 6])

    def test_only_user_controls_recording(self):
        self.add(1, "查看本地设置")
        self.add(2, "正在核对拒记和暂停记录规则。", "AgentMessage", "commentary", "t1")
        self.add(3, "隐私风险核查完成，明确拒记、暂停记录等保护仍在。",
                 "AgentMessage", "final_answer", "t1")
        self.add(4, "密码是ExampleOnly", "AgentMessage", "commentary", "t1")
        self.add(5, "拒记本轮。")
        self.add(6, "收到。", "AgentMessage", "final_answer", "t5")
        self.assertEqual(submit(self.home,"A","aa",self.event),dict(saved=3,gaps=3,position=6))
        with inspect_db(self.home) as db:
            self.assertEqual([r[0] for r in db.execute("SELECT pos FROM messages ORDER BY pos")],[1,2,3])
            self.assertEqual([r[0] for r in db.execute("SELECT pos FROM gaps ORDER BY pos")],[4,5,6])

    def test_cross_check_before_read_and_no_fallback(self):
        self.add(1,"合成例")
        self.assertIsNone(submit(self.home,"A","unbound",self.event))
        for event in (dict(self.event,cwd=str(self.root.parent/"B")),
                      dict(self.event,transcript_path=str(self.home/PROFILE)),
                      dict(self.event,session_id="other")):
            with self.assertRaises(Denied):
                submit(self.home,"A","aa",event)
        with self.assertRaises(Denied):
            permit(self.home,"A","b", self.codex/"other"/"x-b.jsonl")
        with patch("rin2.adapter.request") as req:
            with self.assertRaises(Denied):
                hook(self.home,self.config,"A",dict(self.event,thread_id="other"))
            req.assert_not_called()
        self.assertFalse((self.home/ENDPOINT).exists())

    def test_record_regrant_never_backfills_disabled_turns(self):
        self.add(1,"合成例一")
        request(self.home,"B",None,"share",dst="A",enabled=True)
        self.assertEqual(submit(self.home,"A","aa",self.event)["saved"],1)
        request(self.home,"A",None,"configure",grants={"recall":True})
        self.add(2,"不能回填")
        request(self.home,"A",None,"configure",grants={"recall":True,"record":True})
        with self.assertRaises(Denied):
            submit(self.home,"A","aa",self.event)
        with self.assertRaises(Denied):
            request(self.home,"A","aa","append",epoch=1,
                    messages=[dict(pos=2,turn="t",phase="user",body="迟到的旧批次")])
        with inspect_db(self.home) as db:
            self.assertEqual(db.execute("SELECT count(*) FROM messages").fetchone()[0],1)

    def test_commit_prior_to_transcript_time_only_on_exact_match(self):
        e = dict(self.event,hook_event_name="UserPromptSubmit",turn_id="t1",prompt="先留原件。")
        for _ in range(2):
            hook(self.home,self.config,"A",e)
        with inspect_db(self.home) as db:
            rows = db.execute("SELECT mid,turn,body,stamp,external FROM messages").fetchall()
            self.assertEqual([tuple(r[1:]) for r in rows],[("t1","先留原件。",None,0)])
            mid = rows[0][0]
        self.add(1,e["prompt"])
        submit(self.home,"A","aa",e)
        submit(self.home,"A","aa",e)
        with inspect_db(self.home) as db:
            after = db.execute("SELECT mid,body,stamp FROM messages").fetchall()
            self.assertEqual([tuple(r) for r in after],[(mid,e["prompt"],"2026-07-04T08:00:00Z")])

    def test_fail_closed_on_mismatched_completion(self):
        e = dict(self.event,hook_event_name="UserPromptSubmit",turn_id="t1",prompt="保留原件。")
        submit(self.home,"A","aa",e)
        self.add(1,"替换原件。")
        with self.assertRaisesRegex(Denied,"Conflict"):
            submit(self.home,"A","aa",self.event)
        with inspect_db(self.home) as db:
            self.assertEqual([tuple(r) for r in db.execute("SELECT body,stamp FROM messages")],
                             [("保留原件。",None)])

    def test_no_unverified_or_private_early_write(self):
        e = dict(self.event,hook_event_name="UserPromptSubmit",turn_id="t1",prompt="候选正文")
        for changes in (dict(turn_id=None),dict(transcript_path=None),dict(attachments=["x"]),
                        dict(prompt="# Files mentioned by the user:\n附件"),
                        dict(prompt="不要记录"),dict(prompt="第三方资料")):
            self.assertEqual(submit(self.home,"A","aa",dict(e,**changes))["saved"],0)
        with inspect_db(self.home) as db:
            self.assertFalse(db.execute("SELECT 1 FROM messages").fetchone())

    def test_interrupt_before_completion_and_old_replay(self):
        early = dict(self.event,hook_event_name="UserPromptSubmit",turn_id="t1",prompt="草稿保留")
        submit(self.home,"A","aa",early)
        submit(self.home,"A","aa",dict(self.event,hook_event_name="Interrupt"))
        self.add(1,early["prompt"])
        self.add(2,"已暂停")
        submit(self.home,"A","aa",self.event)
        with self.assertRaises(Denied):
            submit(self.home,"A","aa",early)
        with inspect_db(self.home) as db:
            self.assertEqual([tuple(r) for r in db.execute(
                "SELECT pos,body,stamp IS NOT NULL FROM messages ORDER BY pos")],
                [(1,"草稿保留",1),(3,"已暂停",1)])
            self.assertEqual(db.execute("SELECT pos FROM gaps").fetchone()[0],2)

    def test_pause_survives_restart_only_live_user_may_resume(self):
        from tests.engine.helpers import stop

        def live(n,text):
            return submit(self.home,"A","aa",dict(self.event,hook_event_name="UserPromptSubmit",
                prompt=text,turn_id=f"t{n}"))
        self.add(1,"可见开头")
        submit(self.home,"A","aa",self.event)
        self.assertTrue(live(2,"暂停记录。")["paused"])
        self.add(2,"暂停记录。")
        self.add(3,"恢复记录","AgentMessage","final_answer","t2")
        self.assertTrue(submit(self.home,"A","aa",self.event)["paused"])
        stop(self.home)
        self.assertTrue(live(4,"不应保存")["paused"])
        self.add(4,"不应保存")
        self.add(5,"恢复记录。")
        self.assertTrue(submit(self.home,"A","aa",self.event)["paused"])
        self.assertEqual(live(6,"恢复记录。")["gaps"],1)
        self.add(5,"迟到的回应","AgentMessage","final_answer","t5")
        self.add(6,"恢复记录。")
        submit(self.home,"A","aa",self.event)
        live(7,"可见结尾")
        self.add(7,"可见结尾")
        submit(self.home,"A","aa",self.event)
        with inspect_db(self.home) as db:
            self.assertEqual([tuple(r) for r in db.execute("SELECT pos,body FROM messages ORDER BY pos")],
                             [(1,"可见开头"),(3,"可见结尾")])
            self.assertEqual([r[0] for r in db.execute("SELECT pos FROM gaps")],[2])

    def test_old_resume_cannot_lift_a_new_pause(self):
        from tests.engine.helpers import stop

        def live(n, text, **extra):
            event = dict(self.event, hook_event_name="UserPromptSubmit",
                         prompt=text, turn_id=f"t{n}", **extra)
            return submit(self.home, "A", "aa", event)

        live(1, "恢复记录。")
        self.add(1, "恢复记录。")
        submit(self.home, "A", "aa", self.event)
        self.assertTrue(live(2, "暂停记录。")["paused"])
        self.add(2, "暂停记录。")
        stop(self.home)
        self.assertTrue(live(1, "恢复记录。").get("paused"))
        self.assertTrue(live(3, "不能补写")["paused"])
        self.add(3, "不能补写")
        self.assertEqual(live(4, "恢复记录。")["gaps"], 1)
        self.add(4, "恢复记录。")
        live(5, "可记录")
        self.add(5, "可记录")
        submit(self.home, "A", "aa", self.event)
        self.assertTrue(live(6, "暂停记录。", attachments=["opaque"])["paused"])
        self.assertTrue(live(4, "恢复记录。")["paused"])
        self.assertTrue(live(7, "不能记录")["paused"])
        with inspect_db(self.home) as db:
            self.assertEqual([r[0] for r in db.execute("SELECT body FROM messages ORDER BY pos")],
                             ["恢复记录。", "可记录"])

    def test_multiple_refusals_and_missing_user_item_never_save_late_replies(self):
        from tests.engine.helpers import stop
        self.add(1, "这轮不记录。")
        self.add(2, "这条不要记录。")
        self.add(3, "这条也不要记录。")
        self.add(4, "迟到的回复", "AgentMessage", "final_answer", "t2")
        self.assertEqual(submit(self.home, "A", "aa", self.event)["saved"], 0)
        stop(self.home)
        self.add(5, "可记录的正文。")
        self.add(6, "迟到的说明", "AgentMessage", "commentary", "t1")
        submit(self.home, "A", "aa", self.event)
        event = dict(self.event, hook_event_name="UserPromptSubmit", prompt="拒记本轮。", turn_id="t7")
        submit(self.home, "A", "aa", event)
        self.add(8, "用户原文缺失时的回复", "AgentMessage", "final_answer", "t7")
        self.add(9, "只在本地使用的普通文本。")
        submit(self.home, "A", "aa", self.event)
        with inspect_db(self.home) as db:
            self.assertEqual([tuple(r) for r in db.execute("SELECT pos,body,external FROM messages ORDER BY pos")],
                             [(5, "可记录的正文。", 0), (8, "只在本地使用的普通文本。", 0)])
            self.assertEqual([r[0] for r in db.execute("SELECT pos FROM gaps ORDER BY pos")],
                             [1, 2, 3, 4, 6, 7])
