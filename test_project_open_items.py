"""v2.4 deterministic as-of questions and real UI / official SDK entry points."""
from datetime import date,datetime,timedelta,timezone
import json
import os
from pathlib import Path
import subprocess
import sys
from tempfile import TemporaryDirectory
import time
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import audio_segments as audio
import cross_review as cross
import entity_trends as trend
import memory_tasks as tasks
import mcp_broker
import mcp_memory
import project_relations as links
import project_review as service
import review_sources
import test_project_weeks as weeks
from test_project_weeks import args, sample, ZONE, SOURCES

NEW="本周新建未结"
REOPEN="完成后重开"
DONE="期末已完成"
FUTURE="FUTURE_PRIVATE_TITLE_BODY"
OUTSIDE="OUTSIDE_WINDOW_TITLE_SENTINEL"
PRIVATE="Q_ONLY_PRIVATE_TITLE"
SAME="待办：同文两个精确句"


def at(dt):
    class Clock(datetime):
        @classmethod
        def now(cls,tz=None):
            return dt if tz is None else dt.astimezone(tz)
    return patch("memory_tasks.datetime",Clock)


def event_ref(db,kind,key):
    item,_=cross.source_row(db,kind,key)
    return review_sources.Reference(kind,key,item.revision.hex(),item.end)


def public(result):
    return json.dumps([x.public() for x in result.rows],ensure_ascii=False)


class Workflow(unittest.TestCase):
    def setUp(self):
        self.s,self.x,self.scope=sample(0)
        self.db=self.s.db
        self.addCleanup(self.db.close)
        self.lo,self.hi=self.scope.bounds()
        self.mid=self.scope.boundaries(self.scope.first+timedelta(days=7))[0]
        self.active=True
        self.p,self.q=self.x.node,self.x.other

    def make(self,title,when,*,detail="独立授权的事项正文",source=None,kind="task"):
        with at(when):
            return tasks.create(self.s,kind,tasks.Draft(title,detail,refs=tuple(source or (self.x.source,))),
                                day=self.x.last.isoformat())

    def move(self,t,when,state):
        with at(when):
            return tasks.transition(self.s,t.uid,t.revision,state)

    def revise(self,t,when,title):
        with at(when):
            return tasks.revise(self.s,t.uid,t.revision,tasks.Draft(title,FUTURE,refs=t.draft.refs))

    def story(self):
        a=self.make(REOPEN,self.lo+timedelta(days=1))
        a=self.move(a,self.mid+timedelta(minutes=1),"done")
        a=self.move(a,self.mid+timedelta(minutes=2),"open")
        b=self.make(DONE,self.mid-timedelta(seconds=1))
        b=self.move(b,self.mid,"done")
        c=self.make(NEW,self.mid)
        self.make(PRIVATE,self.mid+timedelta(minutes=3),
                  source=(event_ref(self.db,"notes",(self.x.other_note,)),))
        # Same human project label is not an authoritative relationship.
        with at(self.mid+timedelta(minutes=4)):
            tasks.create(self.s,"task",tasks.Draft("NO_EXACT_PROJECT","",project="星桥"),
                         day=self.x.last.isoformat())
        return a,b,c

    def query(self,project=None,**kw):
        return service.open_items(self.db,self.scope,project or self.p,
                                  history=kw.get("history",True),text=kw.get("text",False),
                                  body=kw.get("body",False))

    def session(self,project=None,**kw):
        return mcp_memory.Session(self.db,self.scope.first.isoformat(),self.scope.last.isoformat(),
            sorted(self.scope.sources),zone=ZONE,project=project or self.p,history=kw.get("history",True),
            text=kw.get("text",False),comparison=kw.get("comparison",True),
            open_items=kw.get("open_items",True),open_items_body=kw.get("body",False),unlocked=lambda:self.active)

    def pages(self,s,**extra):
        request=dict(args(self.scope,1),**extra); result=[]
        while True:
            page=s.run("get_project_open_items",request)
            result+=page["records"]
            cur=page["next_cursor"]
            if cur is None:
                self.assertEqual(page["count"],len(result))
                return page,result
            request["cursor"]=cur

    def test_16_expected_as_of_questions(self):
        a,b,c=self.story()
        d=self.make("明确决定",self.lo+timedelta(hours=2),kind="decision")
        self.move(d,self.mid+timedelta(minutes=3),"superseded")
        before=self.query(body=True)
        # The exact right endpoint is excluded, as is a valid later private title/body.
        self.move(a,self.hi,"done")
        renamed=self.revise(c,self.hi+timedelta(seconds=1),FUTURE)
        self.make(FUTURE,self.hi)
        unchanged=self.query(body=True)
        raw=public(unchanged)
        p={x.key[1]:x for x in unchanged.rows}
        questions=(
            ("上周期末未结几个?",unchanged.counts["previous_open"],2),
            ("本周期末未结几个?",unchanged.counts["end_open"],2),
            ("延续未结几个?",unchanged.counts["carried_open"],1),
            ("本周新建仍未结几个?",unchanged.counts["new_open"],1),
            ("上周未结最终完成几个?",unchanged.counts["previous_open_final_completed"],1),
            ("完成后重开几个?",unchanged.counts["completed_then_reopened"],1),
            ("本周完成动作发生于几项?",unchanged.counts["completed"],2),
            ("本周重开几项?",unchanged.counts["reopened"],1),
            ("跨界 12 月 29 日零点完成项上周末状态?",dict(p[b.uid].details)["start_state"],"open"),
            ("跨界 12 月 29 日零点新建项上周末状态?",dict(p[c.uid].details)["start_state"],"not_created"),
            ("1 月 5 日零点完成会影响前一晚?",dict(p[a.uid].details)["end_state"],"open"),
            ("有 1 月 5 日以后才编辑的期末标题?",p[c.uid].title,NEW),
            ("截止之后的变化会失效当前游标版本?",unchanged.version,before.version),
            ("末周明确决定状态?",dict(p[d.uid].details)["end_state"],"superseded"),
            ("末周保留明确决定变化数?",unchanged.counts["decision_changes"],1),
            ("同名项目及将来文字会进入结果?",any(t in raw for t in (PRIVATE,FUTURE,"NO_EXACT_PROJECT")),False),
        )
        for prompt,actual,expected in questions:
            with self.subTest(question=prompt):
                self.assertEqual(actual,expected)
        self.assertEqual(tasks.load(self.db,renamed.uid).task.draft.title,FUTURE)
        self.assertEqual(len(unchanged.changes(p[a.uid])),3)
        old=unchanged.changes(p[a.uid])[-1]
        self.assertEqual(service.open_item_recheck(self.db,self.scope,self.p,old,
            history=True,body=True,expected=unchanged.version)[1],old)

    def test_12_denial_or_unknown_questions(self):
        a,_,_=self.story()
        with self.subTest(question="没授历史是否可读"):
            with self.assertRaises(ValueError): self.query(history=False)
        with self.subTest(question="一周子范围是否可用"):
            reduced=trend.Scope(self.scope.first,self.scope.last-timedelta(days=7),SOURCES,ZONE)
            with self.assertRaises(ValueError): service.open_items(self.db,reduced,self.p,history=True)
        with self.subTest(question="提供同名文字能否代替项目身份"):
            with self.assertRaises(ValueError): self.query("星桥")
        with self.subTest(question="无 notes授权有记录吗"):
            reduced=trend.Scope(self.scope.first,self.scope.last,frozenset({"local"}),ZONE)
            with self.assertRaises(ValueError): service.open_items(self.db,reduced,self.p,history=True)
        with self.subTest(question="MCP旧比较授权是否自动增加明细"):
            s=self.session(open_items=False)
            self.assertNotIn("project_open_items",s.run("_tool_profile",{}))
            with self.assertRaisesRegex(mcp_memory.Denied,"OPEN_ITEMS_NOT_GRANTED"):
                s.run("get_project_open_items",args(self.scope))
        with self.subTest(question="MCP历史许可不可选省略"):
            with self.assertRaisesRegex(mcp_memory.Denied,"OPEN_ITEMS_NOT_GRANTED"):
                self.session(history=False)
        with self.subTest(question="MCP双周授权不可省略"):
            with self.assertRaisesRegex(mcp_memory.Denied,"OPEN_ITEMS_NOT_GRANTED"):
                self.session(comparison=False)
        with self.subTest(question="MCP授权外账单返回详情吗"):
            with self.assertRaisesRegex(mcp_memory.Denied,"OUT_OF_SCOPE"):
                self.session().run("get_project_open_items",dict(args(self.scope),sources=["bill"]))
        with self.subTest(question="MCP调用可借同名另选项目吗"):
            with self.assertRaisesRegex(mcp_memory.Denied,"INVALID_ARGUMENTS"):
                self.session().run("get_project_open_items",dict(args(self.scope),project=self.q))
        with self.subTest(question="缺版本可以假设历史0吗"):
            with self.db:self.db.execute("DELETE FROM memory_task_history WHERE note_id=? AND seq=2",(a.uid,))
            result=self.query()
            self.assertEqual(result.history_status,"unknown")
            self.assertIsNone(result.counts["end_open"])
            self.assertNotIn(REOPEN,public(result))
        with self.subTest(question="区间外没有变化的任务可以暴露标题吗"):
            self.make(OUTSIDE,self.lo-timedelta(seconds=1))
            result=self.query()
            self.assertIsNone(result.counts["previous_open"])
            self.assertNotIn(OUTSIDE,public(result))
        with self.subTest(question="授权过后重新配新会话能够使用原引用吗"):
            s=self.session(); ref=s.run("get_project_open_items",args(self.scope))["records"][0]["ref"]
            s.stop()
            with self.assertRaisesRegex(mcp_memory.Denied,"ACCESS_REVOKED"):
                s.run("get_source",{"ref":ref})
            with self.assertRaisesRegex(mcp_memory.Denied,"REFERENCE_EXPIRED"):
                self.session().run("get_source",{"ref":ref})

    def test_pagination_exact_versions_body_and_unrelated_write(self):
        a,_,_=self.story()
        db=self.db; before=db.serialize()
        s=self.session()
        header,rows=self.pages(s)
        query=self.query()
        self.assertEqual(header["counts"],query.counts)
        self.assertEqual(len(rows),len(query.rows))
        self.assertEqual(before,db.serialize())
        self.assertEqual(list(r["title"] for r in rows),[r.title for r in query.rows])
        parent=next(r for r in rows if r["title"]==REOPEN)
        _,children=self.pages(s,item_ref=parent["ref"])
        self.assertEqual([v["historical_version"] for v in children],[1,2,3])
        self.assertTrue(all(v["excerpt"]=="" for v in children))
        detail=s.run("get_source",{"ref":children[0]["ref"]})
        original=s.run("get_source",{"ref":detail["source_refs"][0]["ref"]})
        self.assertEqual((original["title"],original["excerpt"]),("已核对原件",""))
        visible=self.session(body=True)
        page=visible.run("get_project_open_items",args(self.scope,1))
        cursor=page["next_cursor"]; ref=page["records"][0]["ref"]
        for i in range(10):
            with db:db.execute("INSERT INTO notes VALUES(?,?,?,?,?)",
                               (f"unrelated-open-{i}",self.x.last.isoformat(),"01:00:00","","irrelevant"))
        self.assertEqual(visible.run("get_source",{"ref":ref})["title"],page["records"][0]["title"])
        next_=visible.run("get_project_open_items",dict(args(self.scope,1),cursor=cursor))
        self.assertEqual(next_["count"],3)
        with self.assertRaisesRegex(mcp_memory.Denied,"CURSOR_EXPIRED"):
            visible.run("get_project_open_items",dict(args(self.scope,1),cursor=cursor))
        _,v=self.pages(visible)
        target=next(r for r in v if r["title"]==REOPEN)
        _,h=self.pages(visible,item_ref=target["ref"])
        self.assertEqual(h[0]["excerpt"],"独立授权的事项正文")
        old=visible.run("get_project_open_items",args(self.scope,1))
        self.move(a,self.mid+timedelta(minutes=10),"done")
        with self.assertRaisesRegex(mcp_memory.Denied,"CURSOR_EXPIRED"):
            visible.run("get_project_open_items",dict(args(self.scope,1),cursor=old["next_cursor"]))
        with self.assertRaisesRegex(mcp_memory.Denied,"STALE_SOURCE"):
            visible.run("get_source",{"ref":h[0]["ref"]})

    def test_exact_two_same_text_cues_retirement_and_text_authorization(self):
        src,trans,_=weeks.ActualWorkflow.recording(SimpleNamespace(db=self.db,x=self.x,s=self.s))
        cues=(audio.Segment(120000,126000,SAME,True),audio.Segment(625000,629000,SAME,True))
        trans=audio.save(self.s,src,cues,expected=trans.revision)
        refs=[audio.confirmed_ref(self.db,src,c.start_ms,c.end_ms) for c in cues]
        self.assertTrue(links.associate(self.s,self.p,refs[0]))
        self.assertTrue(links.associate(self.s,self.q,refs[1]))
        origins={r[6]:tuple(r) for r in self.db.execute("SELECT * FROM project_segment_relations")}
        ref=event_ref(self.db,"audio",src.key)
        fake_day=self.x.last
        class Day(date):
            @classmethod
            def today(cls):return fake_day
        with at(self.mid),patch("memory_tasks.date",Day):
            left,_=tasks.create_report_task(self.s,ref,SAME,segment_origin=origins[self.p])
            right,_=tasks.create_report_task(self.s,ref,SAME,segment_origin=origins[self.q])
            self.make("LEGACY_WHOLE_RECORD_SENTINEL",self.mid,source=(ref,))
        left=self.revise(left,self.mid+timedelta(hours=1),"LEFT_PRIVATE")
        a=self.session(text=True,body=True);b=self.session(self.q,text=True,body=True)
        for session,uid,cue,denied in ((a,left.uid,refs[0],right.uid),(b,right.uid,refs[1],left.uid)):
            page,rr=self.pages(session)
            self.assertEqual(page["counts"]["new_open"],1)
            only=self.query(session.project,text=True,body=True).rows
            self.assertEqual([r.key[1] for r in only],[uid])
            self.assertNotIn(denied,json.dumps(rr,ensure_ascii=False))
            overview=session.run("get_source",{"ref":rr[0]["ref"]})
            self.assertEqual(len(overview["source_refs"]),1)
            original=session.run("get_source",{"ref":overview["source_refs"][0]["ref"]})
            self.assertEqual(original["excerpt"],SAME)
            self.assertEqual(datetime.fromisoformat(original["start"]),src.start+timedelta(milliseconds=cue.start_ms))
            self.assertEqual(datetime.fromisoformat(original["end"]),src.start+timedelta(milliseconds=cue.end_ms))
            _,versions=self.pages(session,item_ref=rr[0]["ref"])
            history=session.run("get_source",{"ref":versions[0]["ref"]})
            self.assertEqual(history["source_refs"][0]["source"],"audio")
        self.assertNotIn("LEFT_PRIVATE",json.dumps(self.pages(b)[1],ensure_ascii=False))
        self.assertNotIn("LEGACY_WHOLE_RECORD_SENTINEL",public(self.query(text=True)))
        self.assertFalse(self.query().rows)
        old=a.run("get_project_open_items",args(self.scope))["records"][0]["ref"]
        self.assertTrue(links.disassociate(self.s,self.p,refs[0]))
        with self.assertRaisesRegex(mcp_memory.Denied,"STALE_SOURCE"):a.run("get_source",{"ref":old})
        self.assertTrue(links.associate(self.s,self.p,refs[0]))
        self.assertFalse(self.query(text=True).rows)
        self.assertEqual(tasks.load(self.db,left.uid).task.draft.title,"LEFT_PRIVATE")
        self.assertNotIn("LEFT_PRIVATE",public(self.query(self.q,text=True)))

    def test_desktop_read_only_versions_and_lock(self):
        from PySide6.QtCore import QDate,QTimer
        from PySide6.QtWidgets import QApplication
        from entities_page import EntitiesPage
        global QT_APP
        QT_APP=QApplication.instance() or QApplication([])
        self.story()
        host=SimpleNamespace(store=self.s,ready=True,blocked=False)
        page=EntitiesPage(host);page.resize(900,640);page.show();self.addCleanup(page.close)
        errors=[]
        with patch("windows.unlocked",return_value=True):
            page.open_scoped();view=page.scoped;self.addCleanup(view.reject)
            view.first.setDate(QDate.fromString(self.scope.first.isoformat(),"yyyy-MM-dd"))
            view.last.setDate(QDate.fromString(self.scope.last.isoformat(),"yyyy-MM-dd"))
            for k,control in view.sources.items():control.setChecked(k in SOURCES)
            view.scan();view.project.setCurrentIndex(view.project.findData(self.p))
            def check():
                dlg=view.project_dialog
                try:
                    self.assertFalse(dlg.open_items.isEnabled())
                    dlg.comparison.setChecked(True);dlg.history.setChecked(True)
                    self.assertTrue(dlg.open_items.isEnabled())
                    dlg.open_items.setChecked(True);dlg.refresh()
                    self.assertIsInstance(dlg.result,service.OpenItems)
                    self.assertIn("期末未结 2",dlg.summary.toPlainText())
                    self.assertFalse(dlg.model_button.isEnabled())
                    self.assertFalse(dlg.current_button.isEnabled())
                    dlg.items.setCurrentRow(next(i for i,r in enumerate(dlg.result.rows) if r.title==REOPEN))
                    self.assertEqual(dlg.open_versions.count(),4)
                    dlg.open_versions.setCurrentIndex(1)
                    self.assertIn("历史版本 1",dlg.detail.toPlainText())
                    self.assertNotIn("独立授权的事项正文",dlg.detail.toPlainText())
                    dlg.open_body.setChecked(True);self.assertIsNone(dlg.result)
                    dlg.refresh();dlg.items.setCurrentRow(next(i for i,r in enumerate(dlg.result.rows) if r.title==REOPEN))
                    dlg.open_versions.setCurrentIndex(1)
                    self.assertIn("独立授权的事项正文",dlg.detail.toPlainText())
                    host.blocked=True;dlg.check()
                    self.assertIsNone(dlg.result);self.assertEqual(dlg.detail.toPlainText(),"")
                except BaseException as e:errors.append(e)
                finally:dlg.reject()
            QTimer.singleShot(0,check);view.project_review_button.click()
        if errors:raise errors[0]

    @unittest.skipUnless(sys.platform=="win32","Windows stdio and named pipe")
    def test_official_sdk_and_revoke(self):
        self.story()
        s=self.session(body=True)
        program=r'''
import asyncio,os,sys
from pathlib import Path
from mcp_broker import api
api()
from mcp import Client,StdioServerParameters
name,folder,first,last=sys.argv[1:]
exe=os.environ.get("LIFETRACE_MCP_TEST_EXE")
cmd=exe or sys.executable
argv=[name] if exe else ["mcp_bridge.py",name]
env={"LIFETRACE_MCP_TOKEN":os.environ["LIFETRACE_MCP_TOKEN"]}
if "PYTHONPATH" in os.environ:env["PYTHONPATH"]=os.environ["PYTHONPATH"]
async def run():
 async with Client(StdioServerParameters(command=cmd,args=argv,env=env),mode="legacy") as c:
  assert {t.name for t in (await c.list_tools()).tools}=={"search_memory","get_timeline","get_source","get_project_review","get_project_comparison","get_project_open_items"}
  a=dict(first=first,last=last,sources=["notes","local","phone","audio"],limit=1)
  p=(await c.call_tool("get_project_open_items",a)).structured_content
  assert p["counts"]["end_open"]==2 and p["count"]==3 and p["next_cursor"]
  records=list(p["records"]);cursor=p["next_cursor"]
  while cursor:
   q=(await c.call_tool("get_project_open_items",dict(a,cursor=cursor))).structured_content
   records+=q["records"];cursor=q["next_cursor"]
  assert len(records)==3
  item=next(x for x in records if x["reopened"])
  h=(await c.call_tool("get_project_open_items",dict(a,item_ref=item["ref"]))).structured_content
  assert h["count"]==3 and h["next_cursor"]
  page=list(h["records"]);cursor=h["next_cursor"]
  while cursor:
   q=(await c.call_tool("get_project_open_items",dict(a,item_ref=item["ref"],cursor=cursor))).structured_content
   page+=q["records"];cursor=q["next_cursor"]
  assert [r["historical_version"] for r in page]==[1,2,3]
  assert all(r["excerpt"] for r in page)
  direct=(await c.call_tool("get_source",dict(ref=item["ref"]))).structured_content
  assert len(direct["source_refs"])==1
  for record in page:
   v=(await c.call_tool("get_source",dict(ref=record["ref"]))).structured_content
   orig=v["source_refs"][0]["ref"]
   assert (await c.call_tool("get_source",dict(ref=orig))).structured_content["source"]=="notes"
  stale=(await c.call_tool("get_project_open_items",dict(a,item_ref=item["ref"]))).structured_content["next_cursor"]
  assert (await c.call_tool("get_project_open_items",dict(a,last=first))).is_error
  (Path(folder)/"ready").touch()
  for i in range(1200):
   if (Path(folder)/"locked").exists():break
   await asyncio.sleep(.02)
  assert (await c.call_tool("get_source",dict(ref=orig))).is_error
  assert (await c.call_tool("get_project_open_items",dict(a,item_ref=item["ref"],cursor=stale))).is_error
  print("OPEN_ITEMS_SDK_OK")
asyncio.run(run())
'''
        broker=mcp_broker.Broker(s);self.addCleanup(broker.stop)
        with TemporaryDirectory() as folder:
            run=subprocess.Popen([sys.executable,"-c",program,broker.name,folder,self.scope.first.isoformat(),
                                   self.scope.last.isoformat()],env=dict(os.environ,LIFETRACE_MCP_TOKEN=broker.token,
                                   PYTHONIOENCODING="utf-8"),stdout=subprocess.PIPE,stderr=subprocess.PIPE)
            try:
                began=time.monotonic()
                while run.poll() is None and time.monotonic()-began<55:
                    if (Path(folder)/"ready").exists() and self.active:
                        self.active=False;(Path(folder)/"locked").touch()
                    broker.pump();time.sleep(.005)
                if run.poll() is None:run.kill()
                out,err=run.communicate(timeout=10)
                self.assertEqual(run.returncode,0,err.decode(errors="replace"))
                self.assertIn(b"OPEN_ITEMS_SDK_OK",out)
            finally:
                if run.poll() is None:run.kill()


if __name__=="__main__":
    unittest.main()
