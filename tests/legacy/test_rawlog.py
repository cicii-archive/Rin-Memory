"""Only synthetic messages, synthetic session folders and disposable databases."""
import json
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest
from concurrent.futures import ThreadPoolExecutor

import archive
import rawlog


class RawTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.folder = Path(tmp.name)
        self.root = self.folder/'临时档案'
        with archive.connect(self.root,True) as db:
            archive.save_note(db,'D01','旧日记',None,'只有日记')
        self.tid = 'a0000000-0000-0000-0000-000000000001'
        self.file = self.folder/'sessions/2026/12/15'/('rollout-test-'+self.tid+'.jsonl')
        self.file.parent.mkdir(parents=True)
        self.meta = {'type':'session_meta','payload':{'id':self.tid,'cwd':str(rawlog.PROJECT)}}
        self.add(self.meta)

    def add(self, obj, finish=True):
        with self.file.open('ab') as f:
            f.write(json.dumps(obj,ensure_ascii=False).encode()+ (b'\n' if finish else b''))

    def msg(self, idx, body, kind='UserMessage', turn=None):
        return {'type':'event_msg','timestamp':rawlog.utc(),
                'payload':{'type':'item_completed','thread_id':self.tid,'turn_id':turn or str(idx),
                           'item':{'type':kind,'id':'id-'+str(idx),'phase':'final_answer',
                                   'content':[{'type':'text','text':body}]}}}

    def cli(self,*args,data=None,fail=False,raw=True):
        cmd=[sys.executable,'-B','-X','utf8',str(rawlog.PROJECT/'rin.py'),'--home',str(self.root)]
        p=subprocess.run(cmd+(['raw'] if raw else [])+list(map(str,args)),
            input=json.dumps(data,ensure_ascii=False).encode(),capture_output=True,timeout=12,
            env=dict(os.environ,CODEX_HOME=str(self.folder),CODEX_THREAD_ID=self.tid))
        self.assertEqual(p.returncode,int(fail),(p.stdout,p.stderr))
        self.assertLessEqual(len(p.stdout),1500)
        return p.stdout.decode().rstrip('\n')

    def test_stop_and_incremental(self):
        self.add(self.msg(1,'原始问题'))
        self.add(self.msg(2,'不可见','CommandExecution'))
        self.add(self.msg(3,'不可见','Reasoning'))
        self.add({'type':'response_item','payload':{'type':'message','role':'developer'}})
        stop={'hook_event_name':'Stop','session_id':self.tid,'cwd':str(rawlog.PROJECT),
              'transcript_path':str(self.file)}
        self.assertEqual(self.cli('hook',data=stop),'')
        self.assertIn('Stop',self.cli('receipts'))
        self.add(self.msg(4,'.....第一段\n\n第二段','AgentMessage'),False)
        self.assertIn('新存 0',self.cli('sync'))
        with self.file.open('ab') as f:
            f.write(b'\n')
        self.add(self.msg(1,'原始问题'))
        out=self.cli('sync')
        sid=out.split()[0]
        self.assertIn('新存 1 · 未存正文 0 · 去重 1',out)
        self.assertIn('sync',self.cli('receipts'))
        self.assertIn('Stop',self.cli('receipts'))
        self.assertIn('正文 2/2',self.cli('status'))
        self.assertIn('.....第一段\n\n第二段',self.cli('read',sid,'M02'))
        self.assertIn('M02',self.cli('search','第二段'))
        self.assertNotIn('不可见',self.cli('search','不可见'))
        self.assertEqual(self.cli('search','原始问题',raw=False),'未找到记录')
        self.assertEqual(self.cli('score',raw=False),'未找到记录')
        self.assertIn('新存 0',self.cli('sync'))

    @unittest.skipUnless(os.name=='nt','Windows extended paths')
    def test_stop_extended_drive_paths(self):
        prefix = '\\\\?\\'
        self.meta['payload']['cwd'] = prefix+str(rawlog.PROJECT)
        self.file.write_bytes(b'')
        self.add(self.meta)
        self.add(self.msg(1,'路径兼容'))
        stop = dict(hook_event_name='Stop',session_id=self.tid,
                    cwd=prefix+str(rawlog.PROJECT),transcript_path=prefix+str(self.file))
        self.cli('hook',data=stop)
        self.assertIn('Stop',self.cli('receipts'))
        self.assertIn('正文 1/1',self.cli('status'))
        self.cli('hook',data=dict(stop,cwd=prefix+str(self.folder)),fail=True)
        outside = self.folder/self.file.name
        outside.write_bytes(self.file.read_bytes())
        self.cli('hook',data=dict(stop,transcript_path=prefix+str(outside)),fail=True)
        self.cli('hook',data=dict(stop,session_id='b'+self.tid[1:]),fail=True)

    def test_concurrent_with_corrupt_tail(self):
        self.add(self.msg(1,'并行测试'))
        with ThreadPoolExecutor(max_workers=2) as pool:
            outputs=list(pool.map(lambda _:self.cli('sync'),range(2)))
        self.assertEqual(sum('新存 1' in s for s in outputs),1)
        self.add(self.msg(2,'第二条'))
        self.add(self.msg(1,'冲突'))
        self.cli('sync',fail=True)
        self.assertIn('正文 1/1',self.cli('status'))
        self.file.write_text(json.dumps(self.meta)+'\n',encoding='utf8')
        self.cli('sync',fail=True)

    def test_optional_desktop_controls(self):
        def sync(turn=None, *, pause=False, resume=False, veto=False):
            return rawlog.sync_controls(self.root, self.tid, turn, pause, resume, veto)
        self.assertEqual(sync(), (False, None, []))
        self.assertEqual(sync("a", pause=True, veto=True), (True, None, ["a"]))
        self.assertTrue(sync()[0])
        paused, end, skipped = sync("b", resume=True, veto=True)
        self.assertFalse(paused)
        self.assertIsNotNone(end)
        self.assertEqual(set(skipped), {"a", "b"})
        self.assertFalse(sync("a", pause=True, veto=True)[0])
        self.assertEqual(set(sync("c", veto=True)[2]), {"a", "b", "c"})
        with self.assertRaises(ValueError):
            rawlog.sync_controls(self.folder/"missing", self.tid, None, False, False, False)

    def test_recording_veto_phrases(self):
        from privacy import VETO
        from tests.recording_cases import ORDINARY, VETOES
        for text in VETOES:
            self.assertTrue(VETO.search(text), text)
        for text in ORDINARY:
            self.assertIsNone(VETO.search(text), text)

    def test_recording_veto_covers_replies_but_not_next_turn(self):
        self.add(self.msg(1, '请不要把这句话记下来。'))
        self.add(self.msg(2, '第一条回复', 'AgentMessage', '1'))
        self.add(self.msg(3, 'Do not save this message.'))
        self.add(self.msg(4, '第二条回复', 'AgentMessage', '3'))
        self.add(self.msg(5, '下一轮正常记录。'))
        self.cli('sync')
        with archive.connect(self.root) as db:
            rows = db.execute('SELECT state,body FROM raw_lines ORDER BY n')
            self.assertEqual([tuple(r) for r in rows],
                             [('跳过', None)] * 4 + [('已存', '下一轮正常记录。')])

    def test_exclusions_and_forget(self):
        self.add(self.msg(1,'这条别记。'))
        self.add(self.msg(2,'收到','AgentMessage','1'))
        self.add(self.msg(3,'家庭住址在示例中'))
        self.add(self.msg(4,'密码：ABCD123456'))
        self.add(self.msg(5,'一段原话'))
        sid=self.cli('sync').split()[0]
        self.assertIn('正文 1/5',self.cli('status'))
        self.assertIn('待确认',self.cli('read',sid,3))
        self.assertIn('排除',self.cli('read',sid,4))
        self.assertIn('跳过',self.cli('read',sid,2))
        self.cli('sync','--approve','Other/M03',fail=True)
        self.cli('sync','--approve',sid+'/M03')
        self.assertIn('家庭住址',self.cli('read',sid,3))
        self.cli('forget',sid,'M05',fail=True)
        self.cli('forget',sid,'M05','--confirm')
        self.cli('sync','--approve',sid+'/M05',fail=True)
        self.assertIn('已删除',self.cli('read',sid,5))
        self.assertIn('正文 1/5',self.cli('status'))
        self.assertNotIn(b'ABCD123456',(self.root/'rin.sqlite').read_bytes())

    def test_filter_one_reply_without_blocking_next(self):
        self.add(self.msg(1, '检查一下隐私过滤。'))
        self.add(self.msg(2, '示例邮箱 test@example.invalid', 'AgentMessage', '1'))
        self.add(self.msg(3, '隐私保护规则正常，用户可以暂停记录。', 'AgentMessage', '1'))
        sid = self.cli('sync').split()[0]
        self.assertIn('检查一下隐私过滤', self.cli('read', sid, 1))
        self.assertIn('待确认', self.cli('read', sid, 2))
        self.assertIn('隐私保护规则正常', self.cli('read', sid, 3))
        self.assertNotIn(b'test@example.invalid', (self.root/'rin.sqlite').read_bytes())

    def test_pause(self):
        self.cli('pause')
        self.add(self.msg(1,'暂停时的内容'))
        self.assertIn('暂停',self.cli('sync'))
        self.cli('resume')
        self.add(self.msg(2,'恢复后'))
        self.cli('sync')
        self.assertIn('正文 1/2',self.cli('status'))
        self.assertEqual(self.cli('search','暂停时'),'未找到记录')

    def test_skip_complete_turn_and_export(self):
        self.add({'type':'event_msg','payload':{'type':'task_started','turn_id':'t1'}})
        self.add(self.msg(1,'第一个问题',turn='t1'))
        self.cli('skip')
        self.add(self.msg(2,'以后出现的回复','AgentMessage','t1'))
        self.add(self.msg(3,'允许保存的正文'))
        sid=self.cli('sync').split()[0]
        out=self.folder/'输出.txt'
        self.cli('export',sid,out)
        txt=out.read_text('utf8')
        self.assertEqual(txt.count('[跳过]'),2)
        self.assertIn('允许保存的正文',txt)
        self.assertNotIn('以后出现的回复',txt)
        self.cli('export',sid,out,fail=True)

    def test_old_pending_needs_new_review_and_exact_version(self):
        def push(text,*args,fail=False):
            batch = {'thread':'legacy','messages':[{'id':'1','speaker':'用户','text':text}]}
            return self.cli('push',*args,data=batch,fail=fail)
        original = '隐私示例甲'
        edited = '隐私示例乙'
        sid = push(original).split()[0]
        target = sid+'/M01'
        with archive.connect(self.root,True,existing=True) as db:
            db.execute('DROP TRIGGER raw_clear_pending')
            db.execute('DROP TABLE raw_pending')
        self.assertIn('待确认',self.cli('read',sid,1))
        push(edited)  # Routine sync does not manufacture a legacy approval.
        self.assertIn('--prepare',push(edited,'--approve',target,fail=True))
        self.assertIn('未存',push(original,'--prepare',target))
        push(edited,'--prepare',target,fail=True)
        push(edited,'--approve',target,fail=True)
        self.assertIn('待确认',self.cli('read',sid,1))
        self.assertNotIn(original.encode(),(self.root/'rin.sqlite').read_bytes())
        push(original,'--approve',target)
        self.assertIn(original,self.cli('read',sid,1))
        with archive.connect(self.root) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM raw_pending').fetchone()[0],0)

    def test_confirmation_does_not_consume_new_tail(self):
        self.add(self.msg(1,'隐私示例'))
        sid = self.cli('sync').split()[0]
        self.add(self.msg(2,'下一轮普通内容'))
        self.cli('sync','--approve',sid+'/M01')
        self.assertIn('正文 1/1',self.cli('status'))
        self.assertIn('新存 1',self.cli('sync'))
        self.assertIn('下一轮普通内容',self.cli('read',sid,2))

    def test_forget_and_skip_clear_pending(self):
        self.add(self.msg(1,'隐私示例甲'))
        self.add({'type':'event_msg','payload':{'type':'task_started','turn_id':'t2'}})
        self.add(self.msg(2,'隐私示例乙',turn='t2'))
        sid = self.cli('sync').split()[0]
        self.cli('skip')
        self.cli('forget',sid,1,'--confirm')
        with archive.connect(self.root) as db:
            self.assertEqual(db.execute('SELECT count(*) FROM raw_pending').fetchone()[0],0)
        self.cli('sync','--prepare',sid+'/M01',fail=True)
        self.cli('sync','--approve',sid+'/M02',fail=True)

    def test_source_limits(self):
        self.cli('hook',data={'session_id':self.tid,'cwd':str(self.folder)},fail=True)
        self.file.write_bytes(b'')
        self.meta['payload']['cwd']=str(self.folder)
        self.add(self.meta)
        self.cli('sync',fail=True)
        self.root=self.folder/'不存在'
        self.cli('sync',fail=True)
        self.assertFalse(self.root.exists())

    def test_work_and_restore(self):
        md=self.folder/'work.md'
        md.write_text('# Export\n## 01 · 用户\n\n你好\n\n## 02 · Rin\n\n第一段\n\n第二段\n',encoding='utf8')
        out=self.cli('work','Work1',md)
        sid=out.split()[0]
        self.assertIn('新存 2',out)
        batch={'thread':'Work1','messages':[{'id':'2','speaker':'Rin','text':'第一段\n\n第二段'},
                                            {'id':'3','speaker':'用户','text':'再见'}]}
        self.assertIn('去重 1',self.cli('push',data=batch))
        self.assertIn('再见',self.cli('read',sid,3))
        batch['messages'][0]['text']='被修改'
        self.cli('push',data=batch,fail=True)
        backup=self.folder/'backup.zip'
        self.cli('backup',backup,raw=False)
        self.root=self.folder/'restored'
        self.cli('restore',backup,raw=False)
        self.assertIn('正文 3/3',self.cli('status'))
        self.assertIn('去重 2',self.cli('work','Work1',md))
        self.cli('forget',sid,'--confirm')
        self.assertIn('正文 0/3',self.cli('status'))

    def test_attachments_and_paging(self):
        msg=self.msg(1,'# Files mentioned by the user:\n\n## My request:\n'+'测试页面'*300)
        msg['payload']['item']['content'].append({'type':'local_image','path':'example.png'})
        self.add(msg)
        sid=self.cli('sync').split()[0]
        first=self.cli('read',sid,1)
        self.assertIn('续 --offset',first)
        self.assertNotIn('Files mentioned',first)
        self.assertIn('附件未存',self.cli('status','--sid',sid))
