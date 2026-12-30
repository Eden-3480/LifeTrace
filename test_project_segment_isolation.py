"""Independent P1 reproduction: no inferred project from a recording parent key."""
from datetime import date,timedelta
import json,os,subprocess,sys,time,unittest
from pathlib import Path
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import audio_segments as audio
import cross_review as cross
import entity_trends as trend
import memory_tasks as tasks
import mcp_broker,mcp_memory
import project_relations as links
import project_review as service
import test_project_weeks as weeks
from test_project_weeks import args,sample,ZONE,SOURCES

A_ONLY='QA_A_PRIVATE_SENTINEL'
B_ONLY='QA_B_VISIBLE_SENTINEL'
SAME='待办：同文也必须分离'


class SegmentIsolation(unittest.TestCase):
    def setUp(self):
        # Keep candidate confirmation's actual current date inside the selected two weeks.
        n=15*((date.today()-date(2025,12,28)).days//7)
        self.s,self.x,self.scope=sample(n);self.db=self.s.db;self.addCleanup(self.db.close)
        holder=SimpleNamespace(db=self.db,x=self.x,s=self.s)
        self.src,trans,_=weeks.ActualWorkflow.recording(holder)
        cues=(audio.Segment(120000,126000,'待办：'+A_ONLY,True),audio.Segment(130000,136000,SAME,True),
              audio.Segment(140000,146000,SAME,True),audio.Segment(615000,619000,'待办：'+B_ONLY,True),
              audio.Segment(625000,629000,SAME,True))
        self.trans=audio.save(self.s,self.src,cues,expected=trans.revision)
        self.refs=[audio.confirmed_ref(self.db,self.src,c.start_ms,c.end_ms) for c in cues]
        self.A,self.B=self.x.node,self.x.other
        for project,i in ((self.A,0),(self.A,1),(self.A,2),(self.B,3),(self.B,4)):
            self.assertTrue(links.associate(self.s,project,self.refs[i]))
        self.active=True

    def query(self,p,**kw):return service.compare(self.db,self.scope,p,history=kw.get('history',True),text=kw.get('text',True))
    def session(self,p):return mcp_memory.Session(self.db,self.scope.first.isoformat(),self.scope.last.isoformat(),sorted(self.scope.sources),zone=ZONE,project=p,comparison=True,history=True,text=True,unlocked=lambda:self.active)
    def confirm(self,p,index):
        result=self.query(p)
        row=next(x for x in result.rows if x.category=='suggestion' and x.segment_origin and x.segment_origin[4]==self.refs[index].start_ms)
        task,created=service.confirm_suggestion(self.s,self.scope,p,row,history=True,text=True,comparison=True,expected=result.version)
        self.assertTrue(created)
        return task
    def public(self,p):return json.dumps([r.public() for r in self.query(p).rows],ensure_ascii=False)
    def rows(self,p):return [r for r in self.query(p).rows if r.category in ('task','change')]

    def test_exact_binding_same_words_and_legacy_whole_record(self):
        t0=self.confirm(self.A,0);t1=self.confirm(self.A,1);t2=self.confirm(self.A,2);t3=self.confirm(self.B,4)
        self.assertEqual(len({t.uid for t in (t0,t1,t2,t3)}),4)
        self.assertEqual(tasks._unpack(tasks._pack(t0.draft)),t0.draft)
        self.assertEqual(t0.draft.segment_origin[-1],self.A)
        self.assertEqual(t3.draft.segment_origin[-1],self.B)
        again,created=tasks.create_report_task(self.s,t0.draft.refs[0],t0.draft.detail,segment_origin=t0.draft.segment_origin)
        self.assertFalse(created);self.assertEqual(again.uid,t0.uid)
        self.assertNotIn(A_ONLY,self.public(self.B));self.assertIn(B_ONLY,self.public(self.B))
        self.assertEqual({r.segment_origin for r in self.rows(self.B)},{t3.draft.segment_origin})
        self.assertNotIn(A_ONLY,json.dumps([r.public() for r in self.query(self.A,text=False).rows],ensure_ascii=False))
        # Whole recording task is preserved, but ONLY a separately confirmed whole relation can match it.
        legacy=tasks.create(self.s,'task',tasks.Draft('LEGACY_WHOLE_SENTINEL',refs=(t0.draft.refs[0],)))
        self.assertNotIn('LEGACY_WHOLE_SENTINEL',self.public(self.B))
        full=trend.exact_ref(self.db,self.scope,'audio',self.src.key)
        trend.decide(self.s,self.scope,trend.manual(self.db,self.scope,full,'项目','整录音确认'),'星桥',self.B)
        self.assertIn('LEGACY_WHOLE_SENTINEL',self.public(self.B))
        self.assertNotIn(t0.uid,[r.key[3] for r in self.rows(self.B) if len(r.key)>3])
        # B's explicitly authorized whole recording may show original text; not A's task history.
        self.assertFalse(any(r.segment_origin==t0.draft.segment_origin for r in self.rows(self.B)))

    def test_history_citation_revoke_edit_delete_and_no_rebind(self):
        t=self.confirm(self.A,0)
        taskrow=next(r for r in self.rows(self.A) if r.category=='task')
        result=self.query(self.A)
        hit,originals=service.comparison_recheck(self.db,self.scope,self.A,taskrow,history=True,text=True,expected=result.version,with_sources=True)
        self.assertEqual([r.segment_origin for r in originals],[t.draft.segment_origin]);self.assertIn(A_ONLY,originals[0].excerpt)
        self.assertEqual(service.comparison_task_version(self.db,self.scope,self.A,hit,history=True,text=True,expected=result.version).draft.segment_origin,t.draft.segment_origin)
        with self.assertRaises(ValueError):service.comparison_recheck(self.db,self.scope,self.B,taskrow,history=True,text=True)
        s=self.session(self.A);page=s.run('get_project_comparison',args(self.scope,1));self.assertTrue(page['next_cursor'])
        all_=s.run('get_project_comparison',args(self.scope,20));ref=next(r['ref'] for r in all_['records'] if r['category']=='task')
        # Preserve private task history on user revision/transition; relationship cannot be detached.
        edited=tasks.revise(self.s,t.uid,t.revision,tasks.Draft('edited private title','edited detail',refs=t.draft.refs))
        done=tasks.transition(self.s,edited.uid,edited.revision,'done');self.assertEqual(done.draft.segment_origin,t.draft.segment_origin)
        with self.assertRaises(ValueError):tasks.revise(self.s,done.uid,done.revision,tasks.Draft('detach'))
        with self.assertRaisesRegex(mcp_memory.Denied,'CURSOR_EXPIRED'):s.run('get_project_comparison',dict(args(self.scope,1),cursor=page['next_cursor']))
        with self.assertRaisesRegex(mcp_memory.Denied,'STALE_SOURCE'):s.run('get_source',{'ref':ref})
        self.assertTrue(links.disassociate(self.s,self.A,self.refs[0]));self.assertFalse(any(r.segment_origin==t.draft.segment_origin for r in self.rows(self.A)))
        self.assertTrue(links.associate(self.s,self.A,self.refs[0]));self.assertFalse(any(r.segment_origin==t.draft.segment_origin for r in self.rows(self.A)))
        tnew=self.confirm(self.A,0);self.assertNotEqual(tnew.uid,t.uid);self.assertNotEqual(tnew.draft.segment_origin[0],t.draft.segment_origin[0])
        newcues=(audio.Segment(120000,126000,'待办：changed same interval',True),*self.trans.segments[1:])
        audio.save(self.s,self.src,newcues,expected=self.trans.revision)
        self.assertFalse(any(r.segment_origin in {t.draft.segment_origin,tnew.draft.segment_origin} for r in self.rows(self.A)))
        with self.db:self.db.execute('DELETE FROM hub_events WHERE uid=?',self.src.key)
        self.assertIsNotNone(tasks.load(self.db,t.uid).task)
        self.assertIsNone(links.current_origin(self.db,tnew.draft.segment_origin))
        self.assertNotIn(A_ONLY,self.public(self.B))

    def test_different_name_and_partial_week_text_permissions(self):
        # Same ID, deliberately change display label: isolation must not depend on spelling.
        with self.db:self.db.execute(f'UPDATE {trend.TABLE} SET name=? WHERE entity_id=?',('different-project',self.B))
        self.confirm(self.A,0)
        self.assertNotIn(A_ONLY,self.public(self.B))
        self.assertTrue(all(w['counts']['new'] in (0,None) for w in self.query(self.B).weeks))
        self.assertIn(A_ONLY,self.public(self.A))
        day=self.x.last
        narrow=trend.Scope(day,day,SOURCES,ZONE)
        # A cue before the midnight boundary cannot authoritatively show history in the next day.
        r=service.build(self.db,narrow,self.A,history=True,text=True)
        self.assertNotIn(A_ONLY,json.dumps([x.public() for x in r.rows],ensure_ascii=False))
        self.assertIn(B_ONLY,json.dumps([x.public() for x in service.build(self.db,narrow,self.B,history=True,text=True).rows],ensure_ascii=False))

    def test_desktop_project_and_private_task_exact_source(self):
        from PySide6.QtWidgets import QApplication,QWidget
        from project_review_page import ProjectReviewDialog
        from tasks_page import TasksPage,Editor
        global QT_APP
        QT_APP=QApplication.instance() or QApplication([])
        t=self.confirm(self.A,0)
        parent=QWidget();host=SimpleNamespace(store=self.s,blocked=False,ready=True)
        parent.owner=SimpleNamespace(host=host,store=lambda:self.s)
        with patch("windows.unlocked",return_value=True):
            b=ProjectReviewDialog(parent,self.scope,self.B,lambda:True)
            b.history.setChecked(True);b.text.setChecked(True);b.comparison.setChecked(True);b.refresh()
            self.assertIsNotNone(b.result)
            self.assertNotIn(A_ONLY,"\n".join(b.items.item(i).text() for i in range(b.items.count())))
            self.assertTrue(all(A_ONLY not in str(r.public()) for r in b.result.rows))
            b.reject();b.deleteLater()
            a=ProjectReviewDialog(parent,self.scope,self.A,lambda:True)
            a.history.setChecked(True);a.text.setChecked(True);a.comparison.setChecked(True);a.refresh()
            i=next(i for i in range(a.items.count()) if a.items.item(i).data(__import__('PySide6.QtCore',fromlist=['Qt']).Qt.UserRole).category=='task')
            a.items.setCurrentRow(i);self.assertIn(A_ONLY,a.detail.toPlainText())
            with patch('segment_page.open_scoped') as opened:
                a.open_source();opened.assert_called_once()
                call=opened.call_args.args
                self.assertEqual(call[2],self.src.key)
                self.assertEqual(call[3],self.src.start+timedelta(milliseconds=self.refs[0].start_ms))
                self.assertEqual(call[4],self.src.start+timedelta(milliseconds=self.refs[0].end_ms))
                self.assertTrue(call[5]())
            a.reject();a.deleteLater()
            page=TasksPage(host)
            self.assertIn(A_ONLY,page.read_source(t.draft.refs[0],t.draft))
            self.assertNotIn(B_ONLY,page.read_source(t.draft.refs[0],t.draft))
            editor=Editor(parent,self.db,'task',t);editor.remove_source();self.assertEqual(tuple(editor.refs),t.draft.refs)
            editor.reject();editor.deleteLater()
            links.disassociate(self.s,self.A,self.refs[0])
            self.assertIn('已失效',page.read_source(t.draft.refs[0],t.draft))
            self.assertIn(A_ONLY,tasks.load(self.db,t.uid).task.draft.detail)
            page.close();page.deleteLater()
        parent.close();parent.deleteLater()

    @unittest.skipUnless(sys.platform=='win32','Windows named pipe')
    def test_real_official_sdk_never_returns_other_project_task_or_citation(self):
        self.confirm(self.A,0)
        broker=mcp_broker.Broker(self.session(self.B));self.addCleanup(broker.stop)
        code=r'''
import asyncio,os,sys,json
from pathlib import Path
from mcp_broker import api
api()
from mcp import Client,StdioServerParameters
name,folder,first,last=sys.argv[1:]
exe=os.environ.get('LIFETRACE_MCP_TEST_EXE')
params=StdioServerParameters(command=exe or sys.executable,args=[name] if exe else ['mcp_bridge.py',name],env={'LIFETRACE_MCP_TOKEN':os.environ['LIFETRACE_MCP_TOKEN'],**({'PYTHONPATH':os.environ['PYTHONPATH']} if 'PYTHONPATH' in os.environ else {})})
async def run():
 async with Client(params,mode='legacy') as c:
  assert {t.name for t in (await c.list_tools()).tools}=={'search_memory','get_timeline','get_source','get_project_review','get_project_comparison'}
  args={'first':first,'last':last,'sources':['local','phone','notes','audio'],'limit':2}
  rows=[];seen=set();cursor=None
  while True:
   result=(await c.call_tool('get_project_comparison',dict(args,cursor=cursor))).structured_content
   assert result and 'QA_A_PRIVATE_SENTINEL' not in json.dumps(result)
   assert all(w['counts']['new'] in (0,None) for w in result['weeks'])
   rows.extend(result['records']);cursor=result['next_cursor']
   if not cursor:break
   assert cursor not in seen;seen.add(cursor)
  assert any('QA_B_VISIBLE_SENTINEL' in x['excerpt'] for x in rows)
  for row in rows:
   r=(await c.call_tool('get_source',{'ref':row['ref']})).structured_content
   assert r and 'QA_A_PRIVATE_SENTINEL' not in json.dumps(r)
   for source in r.get('source_refs',[]):
    x=(await c.call_tool('get_source',{'ref':source['ref']})).structured_content
    assert x and 'QA_A_PRIVATE_SENTINEL' not in json.dumps(x)
  (Path(folder)/'ready').touch()
  for i in range(1000):
   if (Path(folder)/'locked').exists():break
   await asyncio.sleep(.02)
  assert (await c.call_tool('get_source',{'ref':rows[0]['ref']})).is_error
  print('ISOLATION_OK')
asyncio.run(run())
'''
        with TemporaryDirectory() as folder:
            p=subprocess.Popen([sys.executable,'-c',code,broker.name,folder,self.scope.first.isoformat(),self.scope.last.isoformat()],env=dict(os.environ,LIFETRACE_MCP_TOKEN=broker.token,PYTHONIOENCODING='utf-8'),stdout=subprocess.PIPE,stderr=subprocess.PIPE)
            try:
                start=time.monotonic()
                while p.poll() is None and time.monotonic()-start<35:
                    if (Path(folder)/'ready').exists() and self.active:self.active=False;(Path(folder)/'locked').touch()
                    broker.pump();time.sleep(.005)
                if p.poll() is None:p.kill()
                out,err=p.communicate(timeout=10);self.assertEqual(p.returncode,0,err.decode(errors='replace'));self.assertIn(b'ISOLATION_OK',out)
            finally:
                if p.poll() is None:p.kill()
