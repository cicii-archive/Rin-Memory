"""Synthetic disclosure tests. No real account, network, listener or user profile."""
from contextlib import closing
import json
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

from rin2 import adapter, service
from rin2.approval import allowed, approved
from rin2.follow import LPlus
from rin2.store import Message, Denied


STAMP = "2026-01-01T10:00:00Z"
FLAGS = dict(record=True, recall=True, remote=True)


class Sink:
    def __init__(self):
        self.graphs = []
        self.steps = []

    def build(self, records):
        self.graphs.append(records)
        return {"events": [{"source_ids": [r["id"] for r in records],
                            "tag": "讨论", "cues": ["纸船"]}]}

    def step(self, question, records, *, timeout):
        self.steps.append((question, records))
        return {"select": [r["id"] for r in records if r["speaker"] == "assistant"],
                "expand": []}


class Chat(unittest.TestCase):
    def test_recording_veto_phrases(self):
        from privacy import VETO
        from rin2.store import capture_eligible
        for text in ("请不要把这句话记下来。", "别将这段对话存入记忆。", "请勿把我说的话记录下来。",
                     "拒记本轮。", "请勿保存。", "不要将这段聊天记录写入长期记忆。",
                     "Do not save this message.", "Please don’t store this conversation.",
                     "DON'T LOG THIS.", "Please do not remember what I just said."):
            with self.subTest(text=text):
                self.assertFalse(capture_eligible(text))
                self.assertTrue(VETO.search(text))
                for purpose in ("question", "candidate", "graph", "previous"):
                    self.assertFalse(allowed(text, purpose))
        for text in ("你记不记得那条回复？", "请识别记录控制指令。", "讨论一下隐私保护规则。",
                     "别把这句话翻译成英文。", "I don't remember what we decided.",
                     "Do not save this file.", "Please do not log in."):
            with self.subTest(text=text):
                self.assertTrue(capture_eligible(text))
                self.assertIsNone(VETO.search(text))

    def test_language(self):
        for text in ("今晚大家想吃火锅还是烧烤呀？", "这版登录页的按钮对齐比上一版舒服多了，继续保持。",
                     "我今天走了两万步，腿已经不是自己的了😂", "收到，明天上午十点会议室见～",
                     "这个需求文档的验收标准写得挺清楚，开发起来省心。",
                     "别慌，代码能跑就行，跑不了就说是环境问题🤣", "再多一点耐心嘛～",
                     "What was the name of that little boat we made together?"):
            for purpose in ("question", "graph", "previous", "candidate"):
                self.assertTrue(allowed(text, purpose), text)
        for text in ("只留在本地，千万不要转发或外发。", "测试账号 demo_user，示例密码 EXAMPLE_ONLY",
                     "工具输出里显示退出码为 1。", "附件《示例报价单.xlsx》写了底价。",
                     "我朋友林小满刚搬到幻想市云朵路 88 号。", "我同事周小舟在星河医院确诊了。",
                     "纸船，别 发 给 DeepSeek", "纸船，新地址是云朵街", "纸船：ＡＰＩ＿ＫＥＹ＝FakeOnly",
                     "纸船。<tool_output>private", "纸船。/home/test/example", "纸船。第三方资料",
                     "纸船只在本地处理", "Do not send this.", "纸船 联系 123-4567-8910",
                     "好呀"*500+"我家人住在城南"+"下次见"*400):
            for purpose in ("question", "graph", "previous", "candidate"):
                self.assertFalse(allowed(text, purpose), text[:25])

    def test_policy_language(self):
        for text in ("讨论一下隐私保护。", "隐私过滤规则怎么改？", "邮箱过滤规则需要调整。",
                     "重复出现的示例邮箱仍被过滤。", "示例邮箱被拦截了。"):
            for purpose in ("graph", "candidate", "question", "previous"):
                self.assertTrue(allowed(text, purpose), text)
        for text in ("用户明确拒绝外发时，仍然保护整轮对话。", "用户拒绝外发时，整轮禁止外发。"):
            for purpose in ("graph", "candidate"):
                self.assertFalse(allowed(text, purpose))
                for phase in ("commentary", "final"):
                    self.assertTrue(allowed(text, purpose, phase=phase))
                    for extra in ("这轮拒绝外发。", "不要发给远端。", "只留在本地。", "我朋友的隐私。"):
                        self.assertFalse(allowed(text + extra, purpose, phase=phase))
            for purpose in ("question", "previous"):
                self.assertFalse(allowed(text, purpose, phase="final"))
        for text in ("这段有隐私风险。", "用户明确拒绝外发。", "这轮我拒绝外发。", "邮箱是某某。",
                     "邮箱过滤规则需要调整，我的邮箱是 demo@example.invalid。",
                     "示例邮箱被拦截了。demo ＠ example.invalid", "隐私保护。电话 12345678901",
                     "隐私保护。账号在这里。", "隐私保护规则。附件中有说明。", "示例邮箱仍被过滤，我的邮箱是某某。",
                     "隐私保护规则。" + "好" * 1600 + "密码是FakeOnly"):
            for phase in ("user", "commentary", "final"):
                self.assertFalse(allowed(text, "graph", phase=phase), text[:40])

    def test_stream(self):
        # Use actual binding, hooks, reader and indexing. Replace only the IPC
        # transport, independent legacy controls and external API.
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp).resolve()
            root = path/"A"
            root.mkdir()
            home = service.initialize(path/"private", {"A": (root, FLAGS)})
            cfg = dict(service.profile(home), automatic=True, codex_home=str(path))
            (home/service.PROFILE).write_text(json.dumps(cfg), encoding="utf8")
            transcript = path/"sessions"/"example-s1.jsonl"
            transcript.parent.mkdir()
            header = dict(type="session_meta", payload=dict(id="s1", cwd=str(root)))
            transcript.write_text(json.dumps(header)+"\n", encoding="utf8")
            svc = service.Service(home, cfg)
            try:
                e = svc.engine
                e.auto_index = False
                from rin2.graph import GraphIndex
                sink = Sink()
                e.graph = GraphIndex(e.s, sink)
                def send(h, project, sid, event, **args):
                    return svc.dispatch(dict(project=project, sid=sid, event=event, **args))
                def hook(name, turn, **opts):
                    return adapter.hook(home, cfg, "A", dict(cwd=str(root), session_id="s1",
                        transcript_path=str(transcript), hook_event_name=name, turn_id=turn, **opts))
                def log(turn, phase, text):
                    item = dict(type="UserMessage" if phase=="user" else "AgentMessage",
                                id=turn+phase, phase=phase, content=[dict(type="text", text=text)])
                    row = dict(type="event_msg", timestamp=STAMP,
                               payload=dict(type="item_completed", thread_id="s1", turn_id=turn, item=item))
                    with transcript.open("a", encoding="utf8") as f:
                        f.write(json.dumps(row)+"\n")
                with patch("rin2.binding.controls", return_value=(False, None, [])), \
                     patch("rin2.capture.request", send), patch("rin2.adapter.request", send):
                    hook("UserPromptSubmit", "t1", prompt="那艘纸船呢？")
                    log("t1","user","那艘纸船呢？")
                    log("t1","commentary","我看一眼。")
                    hook("Stop", "t1")
                    log("t1","final_answer","它被风吹到了桥下。")
                    hook("Stop", "t1")
                    hook("Stop", "t1")
                    for n, text in enumerate(("别发给远端，这段留在这里", "同事家住空谷路", "拒查",
                                              "这是我打的招呼", "附件见上", "项目近况"),2):
                        t = f"t{n}"
                        hook("UserPromptSubmit",t,prompt=text,images=["fake"] if n==7 else [])
                        log(t,"user",text if n!=5 else "被替换的用户消息")
                        log(t,"final_answer",f"不应出现在出站内容里{n}")
                        hook("Stop", t)
                    for turn, text in (("v1", "请不要把这句话记下来。"), ("v2", "Do not save this message.")):
                        hook("UserPromptSubmit", turn, prompt=text)
                        log(turn, "user", text)
                        log(turn, "commentary", "本轮中间回复")
                        hook("Stop", turn)
                        log(turn, "final_answer", "本轮最终回复")
                        hook("Stop", turn)
                        self.assertIsNone(e.s.db.execute(
                            "SELECT 1 FROM messages WHERE turn=?", (turn,)).fetchone())
                    hook("UserPromptSubmit","t8",prompt="天气好呀")
                    log("t8","user","天气好呀")
                    log("t8","final_answer","同事家住云朵街")
                    hook("Stop","t8")
                sampled = {turn for turn, in e.s.db.execute("""SELECT m.turn FROM recall_samples t
                    JOIN messages m ON m.mid=t.origin WHERE t.kind='batch'""")}
                self.assertIn("t1", sampled)
                self.assertTrue(sampled.isdisjoint({"t3", "t4", "t7"}))
                e.finish("A","s1")
                self.assertTrue(e.graph.build())
                records = sink.graphs[0]
                self.assertEqual([r["text"] for r in records],
                                 ["那艘纸船呢？","我看一眼。","它被风吹到了桥下。","天气好呀"])
                self.assertEqual([r["speaker"] for r in records],["user","assistant","assistant","user"])
                epoch = e.s.policy("A")["epoch"]
                for i,q in enumerate(("同事家住空谷路，纸船", "纸船，不要发给远端")):
                    e.prompt("A","denied"+str(i),"n",q,allow_remote=True,approved_epoch=epoch)
                with e.signal:
                    self.assertTrue(e.signal.wait_for(lambda:not e.futures, 4))
                self.assertFalse(sink.steps)
                e.prompt("A","reader","n","那艘纸船去哪了？",allow_remote=True,approved_epoch=epoch)
                with e.signal:
                    self.assertTrue(e.signal.wait_for(lambda:not e.futures, 4))
                q, candidates = sink.steps[0]
                self.assertEqual(q,"那艘纸船去哪了？")
                self.assertIn("它被风吹到了桥下。",[r["text"] for r in candidates])
                self.assertNotIn("不应出现",str(candidates))
                self.assertNotIn("同事",str(candidates))

                # Each reply needs its own approval, even across hook callbacks.
                with patch("rin2.binding.controls", return_value=(False, None, [])), \
                     patch("rin2.capture.request", send), patch("rin2.adapter.request", send):
                    question = "核对一下隐私保护规则。"
                    check = "示例邮箱仍被过滤。"
                    explanation = "用户明确拒绝外发时，仍然保护整轮对话。"
                    veto = "讨论一下隐私保护。这轮不要外发。"
                    hook("UserPromptSubmit", "t9", prompt=question)
                    log("t9", "user", question)
                    log("t9", "commentary", "示例 fake@example.invalid")
                    hook("Stop", "t9")
                    log("t9", "commentary", check)
                    log("t9", "commentary", "再次提到 fake@example.invalid")
                    log("t9", "commentary", "这段有隐私风险。")
                    hook("Stop", "t9")
                    log("t9", "final_answer", explanation)
                    hook("Stop", "t9")
                    hook("Stop", "t9")
                    hook("UserPromptSubmit", "t10", prompt=veto)
                    log("t10", "user", veto)
                    log("t10", "final_answer", "规则已经写好。")
                    hook("Stop", "t10")
                rows = e.s.db.execute("""SELECT body,external FROM messages
                                         WHERE sid='s1' AND turn IN ('t9','t10') ORDER BY pos""")
                self.assertEqual([tuple(r) for r in rows], [
                    (question, 1), (check, 1), ("这段有隐私风险。", 0), (explanation, 1),
                    (veto, 0), ("规则已经写好。", 0)])
                self.assertFalse(allowed(veto, "question"))
                e.finish("A","s1")
                self.assertTrue(e.graph.build())
                sent = sink.graphs[-1]
                self.assertEqual([r["text"] for r in sent],
                                 [question, check, explanation])
                self.assertTrue(all(r.get("gap_before") for r in sent[1:]))
                self.assertNotIn("fake@example.invalid", str(sink.graphs))
                self.assertNotIn("隐私风险", str(sink.graphs))
                self.assertNotIn(veto, str(sink.graphs))
                e.prompt("A", "reader2", "n", question, allow_remote=True, approved_epoch=epoch)
                with e.signal:
                    self.assertTrue(e.signal.wait_for(lambda: not e.futures, 4))
                q, candidates = sink.steps[-1]
                self.assertEqual(q, question)
                self.assertIn(explanation, [r["text"] for r in candidates])
                self.assertIn(check, [r["text"] for r in candidates])
                self.assertNotIn("隐私风险", str(candidates))
                self.assertNotIn("fake@example.invalid", str(candidates))
                self.assertNotIn("规则已经写好。", str(candidates))
            finally:
                svc.close()

    def test_long_and_scoped(self):
        sink = Sink()
        with tempfile.TemporaryDirectory() as tmp, closing(
                LPlus(tmp, automatic=True, remote=sink, auto_index=False)) as e:
            e.s.configure("A",**FLAGS)
            epoch = e.s.policy("A")["epoch"]
            text = "风车" * 2400 + "中间的标记" + "河岸" * 2400
            mid, = e.append("A","one",[Message(1,"t","user",text,STAMP,True)])
            self.assertTrue(e.graph.build())
            self.assertEqual(e.s.get("A",mid)["body"], text)
            outbound = sink.graphs[0][0]["text"]
            self.assertLessEqual(len(outbound),768)
            self.assertNotIn("中间的标记",outbound)
            self.assertIn("省略",outbound)
            e.prompt("A","reader","n",text,allow_remote=True,approved_epoch=epoch)
            with e.signal:
                self.assertTrue(e.signal.wait_for(lambda:not e.futures, 4))
            self.assertEqual(sink.steps[0][0],outbound)
            self.assertEqual(sink.steps[0][1][0]["text"],outbound)
            with self.assertRaises(Denied):
                e.append("A","one",[Message(2,"other","final","不同轮回复",STAMP,True)])
            e.s.configure("A", recall=True)
            e.s.configure("A", **FLAGS)
            self.assertFalse(approved(e.s,e.s.get("A",mid),"candidate"))
            self.assertIsNone(e.graph.prepare(1))

    def test_deleting_question_restricts_echo(self):
        with tempfile.TemporaryDirectory() as tmp, closing(
                LPlus(tmp, automatic=True, remote=Sink(), auto_index=False)) as e:
            e.s.configure("A", **FLAGS)
            u, a = e.append("A", "pair", [Message(1, "t", "user", "还记得风筝吗？", STAMP, True),
                                          Message(2, "t", "final", "记得风筝呀。", STAMP, True)])
            e.finish("A", "pair")
            self.assertTrue(approved(e.s, e.s.get("A", a), "candidate"))
            e.s.delete("A", u)
            self.assertFalse(approved(e.s, e.s.get("A", a), "candidate"))
            self.assertIsNone(e.graph.prepare())
