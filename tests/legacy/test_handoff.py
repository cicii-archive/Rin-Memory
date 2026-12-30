"""Separate CLI processes, temporary databases, no real client activity."""
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import re
import subprocess
import sys
import tempfile
import unittest

import archive
import handoff
import reader

CLI = Path(__file__).resolve().parents[2]/'src'/'rin.py'
EXAMPLE = dict(privacy='ordinary', origin='Work', topic='跨端接续',
               result='已验证中文检索', evidence='临时测试数据命中 2 条', next='复核分段')


class HandoffTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = Path(tmp.name)
        self.root = self.tmp/'共享 临时库'
        with archive.connect(self.root, write=True) as db:
            archive.save_note(db,'D01','花开',None,'旧日记')

    def cli(self,*args,data=None,ok=True):
        payload = b'' if data is None else json.dumps(data,ensure_ascii=False).encode()
        proc = subprocess.run([sys.executable,'-B','-X','utf8',str(CLI),
                               '--home',str(self.root),*args],cwd=self.tmp,
                              input=payload,capture_output=True,timeout=15)
        text = proc.stdout.decode('utf-8')
        self.assertEqual(proc.returncode,0 if ok else 1,(text,proc.stderr))
        cap = int(args[args.index('--cap')+1]) if '--cap' in args else 1500
        self.assertLessEqual(len(proc.stdout),cap)
        return text.rstrip('\n')

    def test_exchange(self):
        # The second process discovers the identifier without the caller passing it in.
        saved = self.cli('handoff',data=EXAMPLE)
        first = self.cli('resume','--from','Work')
        parent = first.split()[0]
        self.assertRegex(parent,r'^H[0-9a-f]{16}$')
        self.assertIn(parent,saved)
        for field in ('result','evidence','next','topic'):
            self.assertIn(EXAMPLE[field],first)
        self.assertEqual(self.cli('resume','中文检索'),first)
        self.assertEqual(self.cli('resume','--from','Codex'),handoff.EMPTY)
        other = dict(EXAMPLE,origin='Codex',result='复核完成',next='无')
        self.cli('handoff','--reply-to',parent,data=dict(other,topic='无关事项'),ok=False)
        self.cli('handoff','--reply-to',parent,data=other)
        latest = self.cli('resume')
        self.assertIn('复核完成',latest)
        self.assertIn('接 '+parent,latest)
        self.assertIn('--offset 1',latest)
        previous = self.cli('resume','--from','Work')
        self.assertIn('同主题有更新 '+latest.split()[0],previous)
        self.assertEqual(self.cli('resume','--id',parent),previous)
        self.assertEqual(self.cli('resume','--offset','1'),previous)
        self.assertIn('未重复',self.cli('handoff',data=EXAMPLE))
        self.assertEqual(self.cli('resume'),latest)
        self.assertEqual(self.cli('resume','没提过的事项'),handoff.EMPTY)

    def test_missing_parent_preserves_chain_and_warns_on_read(self):
        def save(result, parent=None):
            saved = handoff.save(self.root,dict(EXAMPLE,result=result),reply_to=parent)
            return re.search(r'H[0-9a-f]{16}',saved)[0]

        first = save('起点')
        middle = save('中间环节',first)
        last = save('复核结果',middle)
        self.assertIn('接 '+middle,self.cli('resume','复核结果'))
        self.cli('delete','handoff',middle,'--confirm')
        self.assertEqual(self.cli('resume','--id',middle),handoff.EMPTY)
        self.assertEqual(self.cli('resume','中间环节'),handoff.EMPTY)
        path = self.root/'rin.sqlite'
        before = path.read_bytes()
        for args in [('resume','--id',last),('resume','--from','Work'),
                     ('--cap','192','resume')]:
            out = self.cli(*args)
            self.assertIn('上一条交接不可用',out)
            self.assertNotIn('接 '+middle,out)
            self.assertNotIn('接 '+first,out)
            self.assertNotIn('中间环节',out)
        self.assertIn('复核结果',self.cli('resume'))
        self.assertIn('同主题有更新 '+last,self.cli('resume','--id',first))
        with archive.connect(self.root) as db:
            self.assertEqual(db.execute('SELECT reply_to FROM handoffs WHERE id=?',
                                        (last,)).fetchone()[0],middle)
        self.assertEqual(path.read_bytes(),before)
        self.assertEqual(save('中间环节',first),middle)
        restored = self.cli('resume','--id',last)
        self.assertIn('接 '+middle,restored)
        self.assertNotIn('上一条交接不可用',restored)

    def test_isolation_backup_delete(self):
        saved = self.cli('handoff',data=EXAMPLE)
        key = re.search(r'H[0-9a-f]{16}',saved)[0]
        self.assertEqual(self.cli('search','跨端接续'),reader.EMPTY)
        self.assertEqual(self.cli('score'),reader.EMPTY)
        f = self.tmp/'reading.html'
        self.cli('export',str(f))
        self.assertNotIn('跨端接续',f.read_text('utf-8'))
        snapshot = self.tmp/'saved.zip'
        self.cli('backup',str(snapshot))
        self.root = self.tmp/'restore'
        self.cli('restore',str(snapshot))
        self.assertIn(key,self.cli('resume'))
        self.cli('delete','handoff',key,ok=False)
        self.assertIn(key,self.cli('resume'))
        self.cli('delete','handoff',key,'--confirm')
        self.assertEqual(self.cli('resume'),handoff.EMPTY)
        self.assertIn('旧日记',self.cli('search','花开'))

    def test_read_old_db_no_creation(self):
        path = self.root/'rin.sqlite'
        before = path.read_bytes()
        self.assertEqual(self.cli('resume'),handoff.EMPTY)
        self.cli('handoff','--reply-to','Hmissing',data=EXAMPLE,ok=False)
        self.assertEqual(before,path.read_bytes())
        self.root = self.tmp/'不存在'
        self.cli('resume',ok=False)
        self.cli('handoff',data=EXAMPLE,ok=False)
        self.assertFalse(self.root.exists())

    def test_privacy_and_invalid_input(self):
        for update in [dict(privacy=None),dict(privacy='sensitive'),dict(result='这条别记'),
                       dict(result='病历'),dict(origin='Other'),dict(evidence=''),
                       dict(topic='标题\n结果'),dict(next='很长'*300),dict(irrelevant='忽略')]:
            with self.subTest(fields=list(update)),self.assertRaises(ValueError):
                handoff.save(self.root,dict(EXAMPLE,**update))
        self.assertEqual(self.cli('resume'),handoff.EMPTY)
        self.cli('handoff','--confirmed',data=dict(EXAMPLE,privacy='sensitive'))
        self.assertIn(EXAMPLE['result'],self.cli('resume'))

    def test_privacy_policy_discussion_is_not_consent(self):
        report = dict(EXAMPLE, result='隐私风险检查完成，隐私过滤已更新，隐私保护仍然生效。按用户发言识别记录控制指令。')
        self.cli('handoff', data=report)
        self.assertIn(report['result'], self.cli('resume'))
        for extra in ('我的隐私示例', '家庭住址', 'test@example.invalid', '密码是ExampleOnly', '别记这段'):
            with self.subTest(extra=extra):
                self.cli('handoff', data=dict(report, evidence=extra), ok=False)
        self.cli('handoff', data=dict(report, privacy='sensitive'), ok=False)

    def test_parallel_retries_and_small_budget(self):
        data = dict(EXAMPLE,result='检查🌙'*85)
        with ThreadPoolExecutor(max_workers=2) as pool:
            out = list(pool.map(lambda _:self.cli('handoff',data=data),range(2)))
        self.assertEqual(sum('已交接' in x for x in out),1)
        preview = self.cli('--cap','192','resume')
        self.assertIn('仅预览',preview)
        self.assertIn(data['result'],self.cli(*preview.split('完整读取 ')[1].split()))
        self.assertEqual(self.cli('resume','--offset','1'),handoff.EMPTY)
