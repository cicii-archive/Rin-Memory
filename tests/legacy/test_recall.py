"""Independent integration checks. Synthetic archives only, no Ollama required."""
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

import archive
import decisions
import handoff
import local_embed
import rawlog
import recall
import rin


class RecallTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.home = Path(tmp.name)
        self.parser = rin.cli()
        with archive.connect(self.home,True) as db:
            db.execute("INSERT INTO sessions(sid,dt) VALUES('S1','2020-01-01')")
            db.executemany("INSERT INTO messages VALUES('S1',?,?,?,NULL)",[
                (1,'用户','星图月报用长图交付。'),
                (2,'Rin','建议换成网页。'),
                (3,'用户','以后改用双栏 PDF。'),
                (4,'用户','改成横版图。'),
                (5,'助手','点心选哪种？A 是豆沙包，B 是糖糕。'),
                (6,'用户','B吧。'),
                (7,'用户','风铃挂在东窗，明天再去刷漆。'),
                (8,'用户','校刊只发纸质版。')])
            archive.save_note(db,'N1','东窗','2020-01-01','一起挂风铃。','S1',7,7)
            archive.save_note(db,'N2','第一版月报','2020-01-02','怀念那张长图。','S1',1,1)
            rawlog.tables(db)
            self.sid = rawlog.thread(db,'Work','dummy')['sid']
            rawlog.append(db,self.sid,[rawlog.Line(str(i),str(i),None,'用户','work',s)
                                      for i,s in enumerate(['雨棚颜色选松绿。','隐私示例'],1)])
            db.execute("UPDATE raw_lines SET body='雨棚隐藏内容' WHERE n=2")
        self.base = self.mark(1,'set')
        self.mark(2,'propose')
        self.new = self.mark(3,'update',[self.base])

    def mark(self,n,kind,parents=(),topic='星图月报格式'):
        data = dict(privacy='ordinary',source=f'message/S1/M{n}',topic=topic,
                    kind=kind,event='2020-01-01',effective='2020-01-01',parents=list(parents))
        return decisions.mark(self.home,data,True).split()[1]

    def ask(self,*args,before=()):
        x = self.parser.parse_args(['--home',str(self.home),*before,'recall',*args])
        out = rin.run(x)
        self.assertLessEqual(len(out.encode('utf8'))+1,min(300,x.cap))
        return out

    def test_no_read_when_skipped_or_sensitive(self):
        with patch('archive.connect',side_effect=AssertionError('unexpected archive read')):
            for text in ['晚上好','今天天气真好','帮我解释一下数据库索引','只按本条写星图月报',
                         '别查历史，帮我排一下星图月报','不要回忆上次约定','这是一条隐私示例',
                         '别沿用旧约定，请制作星图月报','翻译下面的原句','网络 network 进度如何？']:
                self.assertEqual(self.ask(text,'--hybrid'),recall.SKIP)
            self.assertEqual(self.ask('照旧','--covered','--dependent','--raw'),recall.SKIP)
            self.assertEqual(self.ask('别查，照旧','--dependent'),recall.SKIP)
            self.assertEqual(self.ask('你记得风铃吗','--clue','密码示例'),recall.SKIP)
            with self.assertRaisesRegex(ValueError,'剩余预算'):
                self.ask('按老规矩来',before=['--meter','830/900'])

    def test_implicit_action_and_current_vs_first(self):
        with patch('local_embed.model_id',side_effect=AssertionError('unexpected model')):
            out = self.ask('帮我排一下本期星图月报','--hybrid')
            self.assertIn('双栏 PDF',out)
            self.assertNotIn('长图',out)
            self.assertNotIn('网页',out)
            self.assertIn('长图',self.ask('我们最初的星图月报格式是什么？'))
            self.assertIn('双栏 PDF',self.ask('按以前的方案交付','--clue','第一版月报'))
            self.assertIn('双栏 PDF',self.ask('需要怎样交付？','--dependent','--clue','星图月报格式'))
            self.assertIn('双栏 PDF',self.ask('继续上次的星图月报格式'))

    def test_plan_does_not_establish_actual_delivery(self):
        out = self.ask('上次星图月报有没有真的交付？','--clue','星图月报')
        self.assertTrue(out.startswith('消息候选'))
        self.assertNotIn('双栏 PDF',out)

    def test_unmarked_project_dependency_and_followup_pages(self):
        handoff.save(self.home,dict(privacy='ordinary',origin='Work',topic='制图项目',
                     result='已有一台绘图仪',evidence='盘点记录',next='核对尺寸'))
        text = '给制图项目做设备选型'
        self.assertEqual(self.ask(text),recall.SKIP)
        out = self.ask(text,'--dependent','--clue','绘图仪')
        self.assertIn('已有一台绘图仪',out)
        with archive.connect(self.home,True,existing=True) as db:
            for i in range(3):
                archive.save_note(db,'T'+str(i),'海盐','2020-01-01','试做'+str(i))
        page = self.ask('你还记得海盐吗')
        self.assertIn('续 --offset 2',page)
        self.assertIn('日记 T0',self.ask('你还记得海盐吗','--offset','2'))

    def test_probe_never_trawls_unmarked_sources(self):
        with patch('reader.search',side_effect=AssertionError), \
             patch('decisions.evidence',side_effect=AssertionError), \
             patch('handoff.resume',side_effect=AssertionError), \
             patch('local_embed.model_id',side_effect=AssertionError):
            self.assertEqual(self.ask('帮我制作一张风铃海报','--hybrid'),recall.SKIP)
            self.assertEqual(self.ask('请整理本周预算','--clue','东窗'),recall.SKIP)

    def test_conflict_and_revocation_do_not_fall_through_to_diary(self):
        other = self.mark(4,'update',[self.base])
        conflict = self.ask('帮我制作星图月报')
        self.assertIn('冲突待核',conflict)
        self.assertIn('横版图',conflict)
        self.assertNotIn('怀念',conflict)
        with archive.connect(self.home,True,existing=True) as db:
            db.execute("INSERT INTO messages VALUES('S1',9,'用户','撤销这两条。',NULL)")
        self.mark(9,'revoke',[self.new,other])
        self.assertIn('已撤销',self.ask('帮我制作星图月报'))
        with archive.connect(self.home,True,existing=True) as db:
            db.execute("DELETE FROM messages WHERE n=9")
        self.assertIn('依据缺失',self.ask('帮我制作星图月报'))

    def test_two_topics_require_explicit_choice(self):
        self.mark(8,'set',topic='校刊格式')
        q = '请安排校刊和星图月报'
        self.assertEqual(self.ask(q),recall.AMBIGUOUS)
        self.assertIn('纸质版',self.ask(q,'--clue','校刊格式'))

    def test_diary_before_messages_and_quote_skips_diary(self):
        out = self.ask('你还记得风铃吗？')
        self.assertIn('日记 N1',out)
        self.assertNotIn('刷漆',out)
        out = self.ask('那次“风铃”的原话是什么？')
        self.assertIn('S1/M07',out)
        self.assertIn('刷漆',out)
        self.assertNotIn('日记',out)
        reply = self.ask('点心选了什么来着？','--clue','点心')
        self.assertIn('糖糕',reply)
        self.assertIn('B吧',reply)

    def test_no_raw_without_explicit_option_and_no_hidden_row(self):
        self.assertEqual(self.ask('上次雨棚选了什么？','--clue','雨棚'),recall.MISSING)
        out = self.ask('上次雨棚选了什么？','--clue','雨棚','--raw')
        self.assertIn('松绿',out)
        self.assertNotIn('隐藏',out)
        self.assertIn(self.sid,out)
        self.assertEqual(self.ask('还记得吗？'),recall.NEED_CLUE)

    def test_resume_and_scope(self):
        for origin in ('Work','Codex'):
            handoff.save(self.home,dict(privacy='ordinary',origin=origin,topic='校样',
                         result='查看'+origin+'版',evidence='临时记录',next='验收'))
        out = self.ask('Work 那边进展如何？')
        self.assertIn('查看Work版',out)
        self.assertIn('有更新',out)
        self.assertNotIn('查看Codex版',out)
        self.assertIn('查看Codex版',self.ask('测完了'))
        self.assertEqual(self.ask('接着做','--clue','不相关'),handoff.EMPTY)
        self.assertEqual(self.ask('现在我们几比几？'),'未找到记录')

    def test_read_only_and_meter(self):
        path = self.home/'rin.sqlite'
        before = path.read_bytes()
        for text in ('帮我做星图月报','还记得风铃吗','“点心”的原话是什么'):
            out = self.ask(text,before=['--meter','0/192'])
            self.assertTrue(out.endswith(f'[{len(out.encode())+1:03d}/192]'))
        self.assertEqual(path.read_bytes(),before)

    def test_hybrid_only_for_shortage_and_offline_fallback(self):
        def vectors(texts,**kw):
            return [[1.]+[0.]*1023 for _ in texts]
        with patch.object(local_embed,'model_id',return_value='a'*64), \
             patch.object(local_embed,'embed',side_effect=vectors) as embed:
            rin.run(self.parser.parse_args(['--home',str(self.home),'index','message','S1']))
            embed.reset_mock()
            self.ask('你还记得风铃吗','--hybrid')
            self.ask('按老规矩来','--clue','星图月报格式','--hybrid')
            embed.assert_not_called()
            q = '你还记得那次海报吗？'
            self.assertIn('~S1/',self.ask(q,'--hybrid'))
            embed.assert_called_once_with([q])
            embed.side_effect = local_embed.Unavailable
            out = self.ask('上次点心选了什么？','--clue','点心','--hybrid')
            self.assertIn('模型不可用',out)
            self.assertIn('糖糕',out)
