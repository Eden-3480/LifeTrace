"""Independent synthetic double-week questions and real UI/MCP project entrypoints."""
from datetime import date,datetime,timedelta,timezone
from pathlib import Path
import json,os,sys,time,subprocess,unittest
from tempfile import TemporaryDirectory
from types import SimpleNamespace
from unittest.mock import patch

import project_review as service
import project_relations as links
import entity_trends as trend
import audio_segments as audio
import mcp_memory,mcp_broker,memory_tasks,hub
from activity import Store
from test_project_review import fixture,put_task,ZONE,SOURCES


def sample(n):
    store=Store(':memory:')
    sunday=date(2025,12,28)+timedelta(weeks=n//15)
    x=fixture(store,n,sunday)
    scope=trend.Scope(sunday-timedelta(days=6),sunday+timedelta(days=7),SOURCES,ZONE)
    return store,x,scope


def args(scope,limit=20):return dict(first=scope.first.isoformat(),last=scope.last.isoformat(),sources=sorted(scope.sources),limit=limit)


class Questions(unittest.TestCase):
    def test_50_with_evidence(self):
        for i in range(50):
            with self.subTest(question=i+1):
                s,x,scope=sample(i)
                self.addCleanup(s.db.close)
                db=s.db; variant=i%10; mid=x.start+timedelta(minutes=10);node=x.node;history=True
                if variant in (0,1,2,3,4):
                    if variant==0:put_task(s,x,'task',(mid-timedelta(hours=1),mid+timedelta(minutes=1),mid+timedelta(minutes=2)),('done','open'))
                    elif variant==1:put_task(s,x,'task',(mid-timedelta(hours=1),mid+timedelta(minutes=1)),('done',))
                    elif variant==2:put_task(s,x,'decision',(mid-timedelta(hours=1),mid+timedelta(minutes=1)),('superseded',))
                    elif variant==3:put_task(s,x,'task',(mid+timedelta(minutes=1),),())
                    else:
                        task=put_task(s,x,'task',(mid-timedelta(minutes=1),),())
                        with db:db.execute('DELETE FROM memory_task_history WHERE note_id=?',(task.uid,))
                elif variant==5:history=False
                elif variant==6:node=x.other
                elif variant==7:scope=trend.Scope(scope.first,scope.last,frozenset({'local'}),ZONE)
                elif variant==8:
                    with db: db.execute("UPDATE notes SET body='stale source sentinel' WHERE id=?",(x.note,))
                before=db.serialize()
                r=service.compare(db,scope,node,history=history)
                self.assertEqual(before,db.serialize())
                self.assertEqual(len(r.weeks),2)
                rendered=json.dumps([row.public() for row in r.rows],ensure_ascii=False)
                self.assertNotIn('PROTECTED_BILL_ONLY',rendered)
                self.assertNotIn('跨日未授权全文哨兵',rendered)
                for row in r.rows:
                    self.assertEqual(service.comparison_recheck(db,scope,node,row,history=history,expected=r.version),row)
                    if row.key[0]=='week' and 'historical_version' in dict(row.details):
                        v=service.comparison_task_version(db,scope,node,row,history=history,expected=r.version)
                        self.assertEqual(v.sequence,dict(row.details)['historical_version'])
                a,b=r.weeks
                if variant==6:
                    self.assertIsNone(a['totals']['combined_seconds']);self.assertEqual(b['totals']['combined_seconds'],0)
                    self.assertIn('另一项目秘密',rendered)
                elif variant==7:
                    self.assertEqual((a['totals']['computer_seconds'],b['totals']['computer_seconds']),(600,300))
                    self.assertEqual((a['totals']['combined_seconds'],b['totals']['combined_seconds']),(None,None))
                    self.assertIsNone(r.totals['audio_seconds'])
                else:
                    self.assertEqual((a['totals']['combined_seconds'],b['totals']['combined_seconds']),(600,600))
                    self.assertEqual((a['totals']['overlap_seconds'],b['totals']['overlap_seconds']),(0,300))
                    self.assertEqual(r.totals['combined_seconds'],1200)
                    self.assertEqual(r.totals['audio_seconds'],1200)
                    self.assertNotIn('另一项目秘密',rendered)
                if variant==0:
                    self.assertEqual(a['counts']['new'],1);self.assertEqual(b['counts']['reopened'],1);self.assertEqual(b['counts']['completed'],1);self.assertEqual(b['counts']['final_completed'],0);self.assertEqual(b['counts']['still_open'],1)
                if variant==1:self.assertEqual(b['counts']['final_completed'],1);self.assertEqual(b['counts']['still_open'],0)
                if variant==2:self.assertEqual(b['counts']['decisions_superseded'],1)
                if variant==3:self.assertEqual(b['counts']['new'],1);self.assertEqual(b['counts']['still_open'],1)
                if variant==4:self.assertIsNone(b['counts']['still_open'])
                if variant==5:self.assertEqual(a['history'],'not_granted')
                if variant==8:self.assertNotIn('stale source sentinel',rendered)

    def test_30_rejected(self):
        for i in range(30):
            with self.subTest(question=i+51):
                s,x,scope=sample(i+50);self.addCleanup(s.db.close)
                variant=i%6
                if variant==0:
                    with self.assertRaises(ValueError):service.compare(s.db,scope,'星桥')
                elif variant==1:
                    with self.assertRaises(ValueError):service.compare(s.db,trend.Scope(scope.first,scope.last-timedelta(days=1),SOURCES,ZONE),x.node)
                elif variant==2:
                    with self.assertRaises(ValueError):service.compare(s.db,trend.Scope(scope.first+timedelta(days=14),scope.last+timedelta(days=14),SOURCES,ZONE),x.node)
                elif variant==3:
                    session=mcp_memory.Session(s.db,scope.first.isoformat(),scope.last.isoformat(),sorted(scope.sources),zone=ZONE,project=x.node,unlocked=lambda:True)
                    with self.assertRaises(mcp_memory.Denied):session.run('get_project_comparison',args(scope))
                elif variant==4:
                    session=mcp_memory.Session(s.db,scope.first.isoformat(),scope.last.isoformat(),sorted(scope.sources),zone=ZONE,project=x.node,comparison=True,unlocked=lambda:True)
                    with self.assertRaises(mcp_memory.Denied):session.run('get_project_comparison',dict(args(scope),sources=['bill']))
                elif variant==5:
                    r=service.compare(s.db,scope,x.node);old=r.rows[0]
                    with s.db:s.db.execute("UPDATE activity_intervals SET app='changed' WHERE id=?",(x.pc,))
                    with self.assertRaises(ValueError):service.comparison_recheck(s.db,scope,x.node,old,expected=r.version)


class ActualWorkflow(unittest.TestCase):
    def setUp(self):
        self.s,self.x,self.scope=sample(300);self.db=self.s.db;self.addCleanup(self.db.close);self.active=True
        self.session=mcp_memory.Session(self.db,self.scope.first.isoformat(),self.scope.last.isoformat(),sorted(self.scope.sources),zone=ZONE,project=self.x.node,comparison=True,history=True,text=True,unlocked=lambda:self.active)

    def recording(self):
        a=self.x.start.astimezone(timezone.utc);digest='8'*64
        row=hub.validate(dict(v=1,kind='audio',source='watch_audio',device='synthetic-weeks-watch',id=digest,start=a.isoformat(),end=(a+timedelta(minutes=20)).isoformat(),data=dict(title='合成原件',transcript='',path='',duration_ms=1200000)))
        hub.commit(self.db,[row])
        with self.db:self.db.execute('INSERT INTO media_links VALUES(?,?,?)',(row[0],digest,'.wav'))
        src=audio.source(self.db,(row[0],));cues=(audio.Segment(590000,610000,'跨界不得泄露',True),audio.Segment(615000,619000,'核对第二句',True),audio.Segment(700000,710000,'未确认草稿',False))
        trans=audio.save(self.s,src,cues)
        refs=[audio.SegmentRef(src.key,src.revision,trans.revision,c.start_ms,c.end_ms) for c in cues]
        return src,trans,refs

    def test_link_identity_portable_and_stale_cursor(self):
        src,trans,refs=self.recording()
        # Isolate the new exact audio relationship from the legacy sample audio.
        with self.db:self.db.execute('DELETE FROM hub_events WHERE uid=?',self.x.audio)
        self.assertTrue(links.associate(self.s,self.x.node,refs[1]));self.assertFalse(links.associate(self.s,self.x.node,refs[1]))
        self.assertEqual(links.associations(self.db,refs[1]),(self.x.node,))
        self.assertEqual(len(links.choices(self.db)),2)
        with self.assertRaises(ValueError):links.associate(self.s,self.x.node,refs[2])
        portable=links.export_rows(self.db)[0];self.assertNotEqual(portable[3],trans.revision);self.assertEqual(links.classify_row(self.db,portable),'same')
        r=service.compare(self.db,self.scope,self.x.node,history=True,text=True)
        self.assertEqual(r.totals['audio_seconds'],4)
        row=next(x for x in r.rows if x.key[0]=='linked');self.assertEqual(row.excerpt,'核对第二句')
        a=self.session.run('get_project_comparison',args(self.scope,1));self.assertTrue(a['next_cursor'])
        p=self.session.run('get_project_comparison',args(self.scope));ref=next(x['ref'] for x in p['records'] if x['excerpt']=='核对第二句')
        self.assertEqual(self.session.run('get_source',{'ref':ref})['excerpt'],'核对第二句')
        self.assertTrue(links.disassociate(self.s,self.x.node,refs[1]));self.assertTrue(links.associate(self.s,self.x.node,refs[1]))
        with self.assertRaisesRegex(mcp_memory.Denied,'CURSOR_EXPIRED'):self.session.run('get_project_comparison',dict(args(self.scope,1),cursor=a['next_cursor']))
        with self.assertRaisesRegex(mcp_memory.Denied,'STALE_SOURCE'):self.session.run('get_source',{'ref':ref})
        audio.save(self.s,src,(trans.segments[0],audio.Segment(615000,619000,'改稿',True),trans.segments[2]),expected=trans.revision)
        self.assertEqual(links.export_rows(self.db),())

    def test_metric_permissions_and_evidence_known_zero(self):
        for kinds in ({"notes"},{"phone"},{"local","notes"},{"local","phone","notes","audio"}):
            with self.subTest(sources=kinds):
                scope=trend.Scope(self.scope.first,self.scope.last,frozenset(kinds),ZONE)
                r=service.compare(self.db,scope,self.x.node)
                session=mcp_memory.Session(self.db,scope.first.isoformat(),scope.last.isoformat(),sorted(scope.sources),zone=ZONE,project=self.x.node,comparison=True,unlocked=lambda:True)
                wire=session.run("get_project_comparison",args(scope))
                self.assertEqual(wire["totals"],r.totals);self.assertEqual(wire["metric_status"],r.metric_status)
                self.assertEqual(wire["days"],r.days);self.assertEqual(wire["day_metric_status"],r.day_metric_status)
                self.assertEqual(wire["weeks"],r.weeks)
                second=r.weeks[1]
                if kinds=={"notes"}:
                    self.assertEqual(second["evidence"],"verified")
                    self.assertTrue(all(v is None for v in second["totals"].values()))
                    self.assertTrue(all(v=="not_granted" for v in second["metric_status"].values()))
                    self.assertTrue(all(v is None for v in r.totals.values()))
                elif kinds=={"phone"}:
                    self.assertEqual(second["totals"]["phone_seconds"],600)
                    self.assertEqual(second["metric_status"]["phone_seconds"],"verified")
                    self.assertIsNone(second["totals"]["combined_seconds"])
                    self.assertIsNone(second["totals"]["overlap_seconds"])
                    self.assertIsNone(r.totals["phone_seconds"])
                    self.assertEqual(r.metric_status["phone_seconds"],"no_evidence")
                elif kinds=={"local","notes"}:
                    self.assertEqual(r.totals["computer_seconds"],900)
                    self.assertIsNone(r.totals["combined_seconds"])
                    self.assertIsNone(r.totals["overlap_seconds"])
                else:
                    self.assertEqual(r.weeks[0]["totals"]["phone_seconds"],0)
                    self.assertEqual(r.weeks[0]["metric_status"]["phone_seconds"],"verified")
                    self.assertEqual(r.weeks[0]["totals"]["overlap_seconds"],0)
                    self.assertEqual(r.totals["combined_seconds"],1200)
                    # Ordinary v2.2 review compatibility: previous zero semantics are unchanged.
                    old=service.build(self.db,trend.Scope(scope.first,scope.last,frozenset({"notes"}),ZONE),self.x.node)
                    self.assertEqual(old.totals["combined_seconds"],0)

    def test_first_link_failed_flush_retries_cleanly(self):
        _,_,refs=self.recording()
        with patch.object(self.s,"flush",side_effect=OSError("synthetic")):
            with self.assertRaises(OSError):links.associate(self.s,self.x.node,refs[1])
        self.assertFalse(links._exists(self.db))
        self.assertTrue(links.associate(self.s,self.x.node,refs[1]))
        self.assertEqual(links.associations(self.db,refs[1]),(self.x.node,))

    def test_confirm_candidate_deduplicates_and_model_response_strict(self):
        import evidence_report
        r=service.compare(self.db,self.scope,self.x.node,history=True,text=True)
        candidate=next(x for x in r.rows if x.category=='suggestion' and x.title=='待办候选')
        _,created=service.confirm_suggestion(self.s,self.scope,self.x.node,candidate,history=True,text=True,comparison=True,expected=r.version)
        self.assertTrue(created)
        r=service.compare(self.db,self.scope,self.x.node,history=True,text=True)
        again=next(x for x in r.rows if x.category=='suggestion' and x.title=='待办候选')
        _,created=service.confirm_suggestion(self.s,self.scope,self.x.node,again,history=True,text=True,comparison=True,expected=r.version)
        self.assertFalse(created)
        report,_=service.model_report(r);url='http://127.0.0.1:11434/api/chat';raw=evidence_report.proposal(report,url,'fake')
        self.assertNotIn(b'PROTECTED_BILL',raw)
        with self.assertRaises(ValueError):evidence_report.validate_response(report,url,{'message':{'content':'{"order":[{"id":1,"quote":"fabricated"}]}'}})

    @unittest.skipUnless(sys.platform=='win32','Windows stdio and named pipe')
    def test_official_sdk_comparison_lock(self):
        program=r'''
import asyncio,os,sys
from pathlib import Path
from mcp_broker import api
api()
from mcp import Client,StdioServerParameters
name,folder,first,last=sys.argv[1:]
params=StdioServerParameters(command=sys.executable,args=['mcp_bridge.py',name],env={'LIFETRACE_MCP_TOKEN':os.environ['LIFETRACE_MCP_TOKEN'],**({'PYTHONPATH':os.environ['PYTHONPATH']} if 'PYTHONPATH' in os.environ else {})})
async def run():
 async with Client(params,mode='legacy') as c:
  assert {x.name for x in (await c.list_tools()).tools}=={'search_memory','get_timeline','get_source','get_project_review','get_project_comparison'}
  a={'first':first,'last':last,'sources':['notes','local','phone','audio'],'limit':1}
  p=(await c.call_tool('get_project_comparison',a)).structured_content
  assert p['weeks'][0]['totals']['combined_seconds']==600 and p['next_cursor']
  q=(await c.call_tool('get_project_comparison',dict(a,cursor=p['next_cursor']))).structured_content
  ref=q['records'][0]['ref'];assert (await c.call_tool('get_source',{'ref':ref})).structured_content
  assert (await c.call_tool('get_project_comparison',dict(a,last=first))).is_error
  (Path(folder)/'ready').touch()
  for i in range(1000):
   if (Path(folder)/'locked').exists():break
   await asyncio.sleep(.02)
  assert (await c.call_tool('get_source',{'ref':ref})).is_error
  print('SDK_OK')
asyncio.run(run())
'''
        broker=mcp_broker.Broker(self.session);self.addCleanup(broker.stop)
        with TemporaryDirectory() as folder:
            exe=subprocess.Popen([sys.executable,'-c',program,broker.name,folder,self.scope.first.isoformat(),self.scope.last.isoformat()],env=dict(os.environ,LIFETRACE_MCP_TOKEN=broker.token,PYTHONIOENCODING='utf-8'),stdout=subprocess.PIPE,stderr=subprocess.PIPE)
            try:
                start=time.monotonic()
                while exe.poll() is None and time.monotonic()-start<35:
                    if (Path(folder)/'ready').exists() and self.active:self.active=False;(Path(folder)/'locked').touch()
                    broker.pump();time.sleep(.005)
                if exe.poll() is None:exe.kill()
                out,err=exe.communicate(timeout=10);self.assertEqual(exe.returncode,0,err.decode(errors='replace'));self.assertIn(b'SDK_OK',out)
            finally:
                if exe.poll() is None:exe.kill()

    def test_access_page_compact_scroll_and_privacy_footer(self):
        from PySide6.QtCore import QPoint
        from PySide6.QtGui import QFont
        from PySide6.QtWidgets import QApplication,QWidget
        from mcp_access_page import AccessPage
        import main
        global QT_APP
        QT_APP=QApplication.instance() or QApplication([])
        host=QWidget();page=AccessPage(host);page.setStyleSheet(main.STYLE)
        # Deliberately reduce the viewport height and increase only the real page
        # font. All fields must still be reachable; revoke stays outside scrolling.
        page.setFont(QFont("Microsoft YaHei UI",14))
        host.resize(640,475);page.resize(640,475);host.show();page.show()
        try:
            QT_APP.processEvents()
            self.assertGreaterEqual(page.height(),page.minimumSizeHint().height())
            self.assertGreater(page.scroll.verticalScrollBar().maximum(),0)
            for control in (page.first,page.project_load,page.project_comparison,page.output):
                page.scroll.ensureWidgetVisible(control);QT_APP.processEvents()
                viewport=page.scroll.viewport()
                self.assertTrue(viewport.rect().intersects(control.geometry().translated(control.parentWidget().mapTo(viewport,QPoint(0,0)))))
            for control in (page.consent,page.start_button,page.stop_button,page.status):
                self.assertTrue(page.rect().contains(control.geometry()))
                self.assertIs(control.parentWidget(),page)
        finally:page.stop();host.close();host.deleteLater()

    def test_actual_desktop_two_weeks(self):
        from PySide6.QtWidgets import QApplication
        from PySide6.QtCore import QDate,QTimer
        from entities_page import EntitiesPage
        global QT_APP
        QT_APP=QApplication.instance() or QApplication([])
        host=SimpleNamespace(store=self.s,ready=True,blocked=False);page=EntitiesPage(host);page.resize(900,640);page.show();self.addCleanup(page.close)
        with patch('windows.unlocked',return_value=True):
            page.open_scoped();view=page.scoped;self.addCleanup(view.reject)
            view.first.setDate(QDate.fromString(self.scope.first.isoformat(),'yyyy-MM-dd'));view.last.setDate(QDate.fromString(self.scope.last.isoformat(),'yyyy-MM-dd'))
            for k,c in view.sources.items():c.setChecked(k in SOURCES)
            view.scan();view.project.setCurrentIndex(view.project.findData(self.x.node));failures=[]
            def check():
                dlg=view.project_dialog
                try:
                    self.assertTrue(dlg.comparison.isEnabled());dlg.comparison.setChecked(True);dlg.refresh();self.assertIsInstance(dlg.result,service.Comparison)
                    self.assertIn('前台并集',dlg.summary.toPlainText());host.blocked=True;dlg.check();self.assertIsNone(dlg.result)
                except BaseException as e:failures.append(e)
                finally:dlg.reject()
            QTimer.singleShot(0,check);view.project_review_button.click()
            if failures:raise failures[0]
