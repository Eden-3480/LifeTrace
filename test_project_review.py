"""Independent deterministic project-review questions and real entry-point tests."""
from datetime import date, datetime, timedelta, timezone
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

from activity import Store
import entity_trends as trend
import event_memory
import event_sources
import hub
import mcp_broker
import mcp_memory
import memory_tasks
import project_review as projects
import review_sources

ZONE=timezone(timedelta(hours=8))
SOURCES=frozenset({"local","phone","notes","audio"})
PRIVATE_PREFIX="PROTECTED_BILL_ONLY_"


def fixture(store,variant=0,day=date(2025,12,31)):
    """Vary identities and content independently of the named project."""
    db=store.db
    store.set(days=0)
    key=lambda s:f"case-{variant}-{s}"
    first,last=day,day+timedelta(days=1)
    start=datetime.combine(day,datetime.min.time(),ZONE)+timedelta(hours=23,minutes=50)
    pc=key("pc")
    store.save(pc,"fixture.exe",int(start.timestamp()),int(start.timestamp())+900,480)
    other=timezone(timedelta(hours=-5))
    def event(kind,alias,begin,end,data,zone=ZONE):
        row=hub.validate(dict(v=1,kind=kind,source="synthetic",device=key("device"),id=key(alias),
            start=(start+timedelta(seconds=begin)).astimezone(zone).isoformat(),
            end=(start+timedelta(seconds=end)).astimezone(zone).isoformat(),data=data),local_audio=True)
        return row
    events=[
        event("phone","phone",600,1200,{"app":"移动协作"},other),
        event("audio","audio",0,1200,{"title":"未授权音频标题哨兵","transcript":"跨日未授权全文哨兵。",
            "path":"","duration_ms":1200000}),
        event("bill","bill",650,650,{"direction":"expense","amount_fen":352861,
            "merchant":PRIVATE_PREFIX+str(variant),"currency":"CNY","category":"不可泄露账单"})
    ]
    hub.commit(db,events)
    note,other_note=key("note"),key("same-name")
    with db:
        db.executemany("INSERT INTO notes VALUES(?,?,?,?,?)",[
            (note,last.isoformat(),"00:02:00","星桥·真实记录","待办：核对分段。决定：选用方案 A。"),
            (other_note,last.isoformat(),"00:03:00","星桥·另一组记录","另一项目秘密："+key("other-secret"))])
    scope=trend.Scope(first,last,SOURCES,ZONE)
    node=other_node=None
    for ref in trend.refs(db,scope):
        if ref.key==(other_note,):
            other_node=trend.decide(store,scope,trend.manual(db,scope,ref,"项目","星桥"),"星桥")
            continue
        node=trend.decide(store,scope,trend.manual(db,scope,ref,"项目","星桥"),"星桥",node)
        if ref.kind=="local":
            trend.decide(store,scope,trend.manual(db,scope,ref,"项目","桥接别名"),"星桥",node)
    ref,raw=__import__("cross_review").source_row(db,"notes",(note,))
    source=review_sources.Reference("notes",(note,),ref.revision.hex(),ref.end)
    return SimpleNamespace(scope=scope,node=node,other=other_node,first=first,last=last,
                   start=start,note=note,pc=pc,other_note=other_note,source=source,
                   audio=next(x.key for x in trend.refs(db,scope) if x.kind=="audio"))


def put_task(store,data,kind,stamps,states,title="确认的合成项目任务"):
    class Clock(datetime):
        @classmethod
        def now(cls,tz=None):
            return current[0] if tz is None else current[0].astimezone(tz)
    current=[stamps[0]]
    with patch("memory_tasks.datetime",Clock):
        task=memory_tasks.create(store,kind,memory_tasks.Draft(title,"来源经过人工确认。",refs=(data.source,)),
                                 day=data.last.isoformat())
        for t,state in zip(stamps[1:],states):
            current[0]=t
            task=memory_tasks.transition(store,task.uid,task.revision,state)
    return task


def snapshot(rows):
    return json.dumps([r.public() for r in rows],ensure_ascii=False)


class ProjectQuestions(unittest.TestCase):
    """Four date/identity variations of ten positive and five negative prompts."""

    def new_fixture(self,n):
        with self.subTest(sample=n):
            store=Store(":memory:")
            self.addCleanup(store.db.close)
            return store,fixture(store,n,date(2025,12,31)+timedelta(days=7*(n//15)))

    def test_positive_questions_40(self):
        expected=0
        for n in range(40):
            variant=n%10
            with self.subTest(question=n+1,variant=variant):
                store,x=self.new_fixture(n);db=store.db
                scope=x.scope
                history=False
                project=x.node
                if variant==1:
                    scope=trend.Scope(x.first,x.first,SOURCES,ZONE)
                elif variant==2:
                    scope=trend.Scope(x.last,x.last,SOURCES,ZONE)
                elif variant==3:
                    scope=trend.Scope(x.first,x.last,frozenset({"local"}),ZONE)
                elif variant==4:
                    project=x.other
                elif variant in (5,6,7,8):
                    lo,hi=scope.bounds()
                    if variant==5:
                        put_task(store,x,"task",(lo-timedelta(seconds=1),lo+timedelta(minutes=12),hi-timedelta(minutes=1)),
                                 ("done","open"))
                    elif variant==6:
                        put_task(store,x,"decision",(lo+timedelta(minutes=1),lo+timedelta(minutes=50)),("superseded",))
                        put_task(store,x,"decision",(lo+timedelta(minutes=51),),(),title="替代方案，亦为独立决定")
                    elif variant==7:
                        task=put_task(store,x,"task",(lo+timedelta(minutes=1),),(),title="不可泄露的历史标题")
                        with db:db.execute("DELETE FROM memory_task_history WHERE note_id=?",(task.uid,))
                    else:
                        put_task(store,x,"task",(lo+timedelta(minutes=1),),(),title="未授权历史哨兵")
                    history=variant!=8
                elif variant==9:
                    # Confirmed note was genuinely edited. Other sources remain.
                    with db:db.execute("UPDATE notes SET body='新正文不可用于旧关联' WHERE id=?",(x.note,))
                before=db.serialize()
                out=projects.build(db,scope,project,history=history)
                text=snapshot(out.rows)
                self.assertNotIn(PRIVATE_PREFIX,text)
                self.assertNotIn("跨日未授权全文哨兵",text)
                self.assertNotIn("未授权音频标题哨兵",text)
                self.assertNotIn(x.node,text)
                self.assertNotIn(x.note,text)
                self.assertEqual(before,db.serialize())
                self.assertTrue(all(projects.recheck(db,scope,project,row,history=history) for row in out.rows))
                if variant in (0,5,6,7,8,9):
                    self.assertEqual(tuple(out.totals.values()),(900,600,300,1200,1200))
                    self.assertEqual([d["combined_seconds"] for d in out.days.values()],[600,600])
                if variant==0:
                    self.assertEqual(out.source_count,4) # two labels on PC still count once
                    self.assertIn("核对分段",text)
                    self.assertNotIn("另一项目秘密",text)
                elif variant==1:
                    self.assertEqual(tuple(out.totals.values()),(600,0,0,600,600))
                    self.assertNotIn("核对分段",text)
                elif variant==2:
                    self.assertEqual(tuple(out.totals.values()),(300,600,300,600,600))
                    self.assertIn("核对分段",text)
                elif variant==3:
                    self.assertEqual(out.source_count,1)
                    self.assertEqual(tuple(out.totals.values()),(900,0,0,900,0))
                    self.assertNotIn("核对分段",text)
                elif variant==4:
                    self.assertEqual(out.source_count,1)
                    self.assertEqual(tuple(out.totals.values()),(0,0,0,0,0))
                    self.assertIn("另一项目秘密",text)
                    self.assertNotIn("核对分段",text)
                elif variant==5:
                    summary=next(r for r in out.rows if r.category=="task")
                    self.assertEqual(dict(summary.details),dict(start_state="open",end_state="open",current_state="open",
                        new=False,completed=True,superseded=False,historical_version=3,current_version=3))
                    self.assertEqual([dict(r.details)["state"] for r in out.rows if r.category=="change"],["done","open"])
                elif variant==6:
                    decision=[dict(r.details) for r in out.rows if r.category=="decision"]
                    self.assertEqual(len(decision),2)
                    self.assertEqual({r["end_state"] for r in decision},{"superseded","active"})
                    self.assertEqual(sum(r["superseded"] for r in decision),1)
                elif variant==7:
                    self.assertEqual(out.history_status,"unknown")
                    self.assertIn("history_unknown",text)
                    self.assertNotIn("不可泄露的历史标题",text)
                elif variant==8:
                    self.assertEqual(out.history_status,"not_granted")
                    self.assertNotIn("未授权历史哨兵",text)
                elif variant==9:
                    self.assertNotIn("新正文不可用于旧关联",text)
                    self.assertEqual(out.source_count,3)
                expected+=1
        self.assertEqual(expected,40)

    def test_negative_questions_20(self):
        expected=0
        for n in range(20):
            variant=n%5
            with self.subTest(question=41+n):
                store,x=self.new_fixture(n+40);db=store.db
                if variant==0:
                    with self.assertRaisesRegex(ValueError,"没有可核对"):
                        projects.build(db,x.scope,"星桥") # Same name is not identity.
                elif variant==1:
                    date_=x.first-timedelta(days=1)
                    with self.assertRaisesRegex(ValueError,"没有可核对"):
                        projects.build(db,trend.Scope(date_,date_,SOURCES,ZONE),x.node)
                elif variant==2:
                    with self.assertRaisesRegex(ValueError,"没有可核对"):
                        projects.build(db,trend.Scope(x.first,x.last,frozenset({"bill"}),ZONE),x.node)
                elif variant==3:
                    with db:db.execute("DELETE FROM notes WHERE id=?",(x.other_note,))
                    with self.assertRaisesRegex(ValueError,"没有可核对"):
                        projects.build(db,x.scope,x.other)
                else:
                    base=mcp_memory.Session(db,x.first.isoformat(),x.last.isoformat(),sorted(SOURCES),
                                            zone=ZONE,unlocked=lambda:True)
                    with self.assertRaisesRegex(mcp_memory.Denied,"UNKNOWN_TOOL"):
                        base.run("get_project_review",dict(first=x.first.isoformat(),last=x.last.isoformat(),
                                                          sources=sorted(SOURCES)))
                expected+=1
        self.assertEqual(expected,20)


class ProjectEntry(unittest.TestCase):
    def setUp(self):
        self.store=Store(":memory:")
        self.addCleanup(self.store.db.close)
        self.x=fixture(self.store,71)
        self.db=self.store.db
        self.active=True
        self.session=mcp_memory.Session(self.db,self.x.first.isoformat(),self.x.last.isoformat(),
            sorted(SOURCES),zone=ZONE,unlocked=lambda:self.active,project=self.x.node,history=True,text=True)
        self.addCleanup(self.session.stop)
        self.args=dict(first=self.x.first.isoformat(),last=self.x.last.isoformat(),sources=sorted(SOURCES))

    def test_reference_and_cursor_invalidation_and_no_permanent_ids(self):
        result=self.session.run("get_project_review",dict(self.args,limit=1))
        first=result["records"][0]
        ref=first["ref"]
        next_=result["next_cursor"]
        self.assertEqual(self.session.run("get_source",{"ref":ref})["category"],first["category"])
        data=json.dumps(result,ensure_ascii=False)
        self.assertNotIn(self.x.node,data)
        # An explicit project audio grant cannot be escalated to raw
        # transcription by calling one of the original tools.
        old=self.session.run("get_timeline",self.args)
        audio=next(r for r in old["records"] if r["source"]=="audio")
        self.assertEqual(audio["excerpt"],"")
        self.assertEqual(self.session.run("get_source",{"ref":audio["ref"]})["excerpt"],"")
        self.assertFalse(self.session.run("search_memory",dict(self.args,query="跨日未授权全文哨兵"))["records"])
        for k in (self.x.note,self.x.pc,*self.x.audio):
            self.assertNotIn(k,data)
        with self.assertRaisesRegex(mcp_memory.Denied,"OUT_OF_SCOPE"):
            self.session.run("get_project_review",dict(self.args,sources=["bill"]))
        with self.assertRaisesRegex(mcp_memory.Denied,"INVALID_ARGUMENTS"):
            self.session.run("get_project_review",dict(self.args,project=self.x.other))
        # Genuine source deletion also removes its project relation.
        start=datetime.fromisoformat(first["start"])
        if first["source"]=="local":
            with self.db:self.db.execute("DELETE FROM activity_intervals WHERE id=?",(self.x.pc,))
        else:
            with self.db:self.db.execute("DELETE FROM hub_events WHERE uid=?",self.x.audio)
        with self.assertRaisesRegex(mcp_memory.Denied,"STALE_SOURCE"):
            self.session.run("get_source",{"ref":ref})
        with self.assertRaisesRegex(mcp_memory.Denied,"CURSOR_EXPIRED"):
            self.session.run("get_project_review",dict(self.args,limit=1,cursor=next_))
        result=self.session.run("get_project_review",dict(self.args,limit=1))
        self.active=False
        with self.assertRaisesRegex(mcp_memory.Denied,"ACCESS_REVOKED"):
            self.session.run("get_source",{"ref":result["records"][0]["ref"]})
        self.active=True
        with self.assertRaisesRegex(mcp_memory.Denied,"ACCESS_REVOKED"):
            self.session.run("get_project_review",dict(self.args,limit=1,cursor=result["next_cursor"]))
        self.assertEqual(self.session.refs,{})
        self.assertEqual(self.session.cursors,{})

    def test_segment_private_slice_and_reference_recheck(self):
        a=self.x.start.astimezone(timezone.utc)
        def scoped(db,key,lo,hi,*,audio_allowed,text_allowed):
            if not audio_allowed:
                return ()
            self.assertEqual(key,self.x.audio)
            intervals=((595,605,"跨界文字哨兵",1),(610,620,"已核对后半夜文字",2))
            return tuple(SimpleNamespace(start=max(lo,a+timedelta(seconds=x)),end=min(hi,a+timedelta(seconds=y)),
                          text=txt if text_allowed and lo<=a+timedelta(seconds=x) and a+timedelta(seconds=y)<=hi else None,
                          ref=ref if lo<=a+timedelta(seconds=x) and a+timedelta(seconds=y)<=hi else None)
                         for x,y,txt,ref in intervals if lo<a+timedelta(seconds=y) and a+timedelta(seconds=x)<hi)
        def read(db,ref,lo,hi,*,audio_allowed,text_allowed):
            return next((s for s in scoped(db,self.x.audio,lo,hi,audio_allowed=audio_allowed,text_allowed=text_allowed)
                         if s.ref==ref),None)
        with patch("project_review._segment_service",return_value=SimpleNamespace(scoped=scoped,read=read)):
            exact=self.session.run("get_project_review",self.args)
            self.assertIn("跨界文字哨兵",json.dumps(exact,ensure_ascii=False))
            scoped_result=self.session.run("get_project_review",dict(self.args,first=self.x.last.isoformat()))
            data=json.dumps(scoped_result,ensure_ascii=False)
            self.assertNotIn("跨界文字哨兵",data)
            self.assertIn("已核对后半夜文字",data)
            clip=next(r for r in scoped_result["records"] if r["excerpt"]=="已核对后半夜文字")
            self.assertEqual(self.session.run("get_source",{"ref":clip["ref"]})["excerpt"],clip["excerpt"])
            no_text=projects.build(self.db,self.x.scope,self.x.node,text=False)
            self.assertNotIn("已核对后半夜文字",snapshot(no_text.rows))
            no_audio=self.session.run("get_project_review",dict(self.args,sources=["phone","notes"]))
            self.assertFalse(any(r["source"]=="audio" for r in no_audio["records"]))

    def test_project_status_does_not_invent_historical_state(self):
        lo,hi=self.x.scope.bounds()
        task=put_task(self.store,self.x,"task",(lo+timedelta(minutes=1),hi+timedelta(minutes=1)),("done",))
        result=projects.build(self.db,self.x.scope,self.x.node,history=True)
        view=next(r for r in result.rows if r.category=="task")
        data=dict(view.details)
        self.assertEqual((data["start_state"],data["end_state"],data["current_state"]),
                         ("not_created","open","done"))
        self.assertFalse(data["completed"])
        self.assertEqual(data["historical_version"],1)
        self.assertTrue(all(dict(r.details)["state"]!="done" for r in result.rows if r.category=="change"))
        self.assertEqual(projects.task_version(self.db,self.x.scope,self.x.node,view,history=True).sequence,1)
        with self.assertRaisesRegex(ValueError,"单独授权"):
            projects.task_version(self.db,self.x.scope,self.x.node,view)


    def test_wire_response_redacts_literal_paths_tokens_and_persistent_ids(self):
        body=r"路径 C:\private\audio.wav； 密钥=synthetic-sentinel； 记录 d0781180-28f9-4d33-bcc1-fdffa53b6a62"
        with self.db:self.db.execute("UPDATE notes SET body=? WHERE id=?",(body,self.x.note))
        ref=next(r for r in trend.refs(self.db,self.x.scope) if r.key==(self.x.note,))
        trend.decide(self.store,self.x.scope,trend.manual(self.db,self.x.scope,ref,"项目","星桥"),"星桥",self.x.node)
        result=self.session.run("get_project_review",self.args)
        wire=json.dumps(result,ensure_ascii=False)
        self.assertIn("已隐藏",wire)
        for leak in ("audio.wav","synthetic-sentinel","d0781180"):
            self.assertNotIn(leak,wire)

    def test_real_recording_segment_service_reads_checked_cross_midnight(self):
        try:
            import audio_segments
        except ModuleNotFoundError as exc:
            if exc.name!="audio_segments":
                raise
            self.skipTest("Parallel B worktree not yet integrated")
        a=self.x.start.astimezone(timezone.utc)
        digest="8"*64
        row=hub.validate(dict(v=1,kind="audio",source="watch_audio",device="synthetic-project-watch",
          id=digest,start=a.isoformat(),end=(a+timedelta(minutes=20)).isoformat(),
          data=dict(title="共享合成原件",transcript="",path="",duration_ms=1200000)))
        hub.commit(self.db,[row])
        with self.db:self.db.execute("INSERT INTO media_links VALUES(?,?,?)",(row[0],digest,".wav"))
        recording=audio_segments.source(self.db,(row[0],))
        self.assertIsNotNone(recording)
        clips=(
            audio_segments.Segment(590000,610000,"跨午夜不得泄露哨兵",True),
            audio_segments.Segment(615000,619000,"经核对的次日片段",True)
        )
        saved=audio_segments.save(self.store,recording,clips)
        ref=trend.exact_ref(self.db,self.x.scope,"audio",recording.key)
        trend.decide(self.store,self.x.scope,trend.manual(self.db,self.x.scope,ref,"项目","星桥"),"星桥",self.x.node)
        full=self.session.run("get_project_review",dict(self.args,limit=20))
        self.assertIn("跨午夜不得泄露哨兵",json.dumps(full,ensure_ascii=False))
        next_day=self.session.run("get_project_review",dict(self.args,first=self.x.last.isoformat(),limit=20))
        rendered=json.dumps(next_day,ensure_ascii=False)
        self.assertNotIn("跨午夜不得泄露哨兵",rendered)
        text=next(r for r in next_day["records"] if r["category"]=="segment" and r["excerpt"]=="经核对的次日片段")
        self.assertEqual(self.session.run("get_source",{"ref":text["ref"]})["excerpt"],text["excerpt"])
        audio_segments.save(self.store,recording,(clips[0],audio_segments.Segment(615000,619000,"新的校对",True)),
                           expected=saved.revision)
        with self.assertRaisesRegex(mcp_memory.Denied,"STALE_SOURCE"):
            self.session.run("get_source",{"ref":text["ref"]})

    def test_saved_derivatives_dont_recount_and_wire_citations_recheck(self):
        import evidence_report
        import evidence_report_sources
        x=self.x
        scope=evidence_report.Scope(x.first,x.last,frozenset({"local"}),frozenset(),ZONE)
        report=evidence_report.build(self.db,scope)
        uid=evidence_report_sources.save(self.store,report,scope,report.text()+"\\n私人派生文字不从项目输出")
        self.assertEqual(uid,evidence_report_sources.save(self.store,report,scope,report.text()+"\\n私人派生文字不从项目输出"))
        events=event_memory.generate(self.db,x.first,x.last,{"local"},zone=ZONE).events
        event_sources.save(self.store,event_memory.SAVED+"手工确认的标题","未授权项目正文",
                           x.start+timedelta(minutes=11),events)
        result=self.session.run("get_project_review",self.args)
        self.assertEqual(result["source_count"],4)
        self.assertEqual(result["totals"]["combined_seconds"],1200)
        self.assertEqual(len([r for r in result["records"] if r["category"]=="evidence"]),4)
        self.assertIn("event",{r["category"] for r in result["records"]})
        derived=next(r for r in result["records"] if r["category"]=="report")
        self.assertNotIn("私人派生文字",json.dumps(result,ensure_ascii=False))
        detail=self.session.run("get_source",{"ref":derived["ref"]})
        self.assertEqual(len(detail["source_refs"]),1)
        scoped_ref=detail["source_refs"][0]["ref"]
        self.assertEqual(self.session.run("get_source",{"ref":scoped_ref})["source"],"local")
        with self.db:self.db.execute("UPDATE activity_intervals SET app='另一个应用' WHERE id=?",(x.pc,))
        for ref in (scoped_ref,derived["ref"]):
            with self.assertRaisesRegex(mcp_memory.Denied,"STALE_SOURCE"):
                self.session.run("get_source",{"ref":ref})

    def test_desktop_project_entry_preserves_source_gate_and_cleans_lock(self):
        from PySide6.QtCore import QDate,QTimer
        from PySide6.QtWidgets import QApplication
        from entities_page import EntitiesPage
        global QT_APP
        QT_APP=QApplication.instance() or QApplication([])
        host=SimpleNamespace(store=self.store,ready=True,blocked=False)
        page=EntitiesPage(host)
        page.resize(900,640)
        page.show()
        self.addCleanup(page.close)
        page.open_scoped()
        scope=page.scoped
        self.addCleanup(scope.reject)
        scope.first.setDate(QDate.fromString(self.x.first.isoformat(),"yyyy-MM-dd"))
        scope.last.setDate(QDate.fromString(self.x.last.isoformat(),"yyyy-MM-dd"))
        for k,choice in scope.sources.items():
            choice.setChecked(k in SOURCES)
        scope.scan()
        scope.project.setCurrentIndex(scope.project.findData(self.x.node))
        self.assertTrue(scope.project_review_button.isEnabled())
        checks=[]
        def inspect():
            dialog=scope.project_dialog
            try:
                self.assertIsNotNone(dialog)
                self.assertFalse(dialog.history.isChecked())
                self.assertFalse(dialog.text.isChecked())
                dialog.resize(900,640)
                dialog.refresh()
                self.assertLessEqual(dialog.minimumSizeHint().height(),640)
                self.assertEqual(dialog.result.source_count,4)
                i=next(i for i in range(dialog.items.count()) if "星桥·真实记录" in dialog.items.item(i).text())
                dialog.items.setCurrentRow(i)
                dialog.open.click()
                self.assertIn("核对分段",dialog.detail.toPlainText())
                host.blocked=True
                dialog.check()
                self.assertFalse(dialog.isVisible())
                self.assertFalse(dialog.detail.toPlainText())
                self.assertIsNone(dialog.result)
            except BaseException as exc:
                checks.append(exc)
            finally:
                if dialog is not None:dialog.reject()
        with patch("windows.unlocked",return_value=True):
            QTimer.singleShot(0,inspect)
            scope.project_review_button.click()
        if checks:
            raise checks[0]

    @unittest.skipUnless(sys.platform=="win32","Windows DPAPI and pipe")
    def test_access_page_project_choices_and_revocation(self):
        from PySide6.QtWidgets import QApplication,QWidget
        from mcp_access_page import AccessPage
        from vault import Vault
        global QT_APP
        QT_APP=QApplication.instance() or QApplication([])
        with TemporaryDirectory() as folder:
            with __import__("contextlib").closing((store:=Vault(Path(folder))).db):
                x=fixture(store,301)
                host=QWidget()
                host.ready=True;host.blocked=False;host.store=store
                page=AccessPage(host)
                try:
                    with patch("windows.unlocked",return_value=True):
                        page.first.setText(x.first.isoformat());page.last.setText(x.last.isoformat())
                        for k,choice in page.sources.items():choice.setChecked(k in SOURCES)
                        page.project_enabled.setChecked(True)
                        page.load_projects()
                        self.assertEqual(page.project.count(),3)
                        page.consent.setChecked(True);page.start()
                        self.assertIsNone(page.broker)
                        page.project.setCurrentIndex(page.project.findData(x.node))
                        page.project_history.setChecked(True)
                        page.project_text.setChecked(True)
                        page.consent.setChecked(True);page.start()
                        self.assertIsNotNone(page.broker)
                        self.assertTrue(page.broker.session.history)
                        self.assertTrue(page.broker.session.text)
                        page.sources["audio"].setChecked(False)
                        self.assertIsNone(page.broker)
                        self.assertEqual(page.project.count(),0)
                        self.assertFalse(page.project_text.isChecked())
                        self.assertEqual(page.output.toPlainText(),"")
                finally:
                    page.stop();host.close();host.deleteLater()

    @unittest.skipUnless(sys.platform=="win32","Windows pipe only")
    def test_real_official_stdio_project_grant_then_lock(self):
        """Use the official SDK through actual stdio and locally scoped pipe."""
        program=r'''
import asyncio,json,os,sys,time
from pathlib import Path
from mcp_broker import api
api()
from mcp import Client, StdioServerParameters
name,base,first,last=sys.argv[1:]
params=StdioServerParameters(command=sys.executable,args=['mcp_bridge.py',name],env={
    "LIFETRACE_MCP_TOKEN":os.environ["LIFETRACE_MCP_TOKEN"],
    # CI installs dependencies into site-packages; local isolated builds may set PYTHONPATH.
    **({"PYTHONPATH":os.environ["PYTHONPATH"]} if "PYTHONPATH" in os.environ else {})})
async def run():
    async with Client(params,mode="legacy") as c:
        assert c.protocol_version=='2025-11-25'
        names={t.name for t in (await c.list_tools()).tools}
        assert names=={'search_memory','get_timeline','get_source','get_project_review'},names
        args={"first":first,"last":last,"sources":["local","phone","notes","audio"],"limit":1}
        a=(await c.call_tool("get_project_review",args)).structured_content
        assert a and a["next_cursor"]
        b=(await c.call_tool("get_project_review",dict(args,cursor=a["next_cursor"]))).structured_content
        assert b and b["records"][0]["ref"]!=a["records"][0]["ref"]
        ref=b["records"][0]["ref"]
        assert (await c.call_tool("get_source",{"ref":ref})).structured_content
        refused=await c.call_tool("get_project_review",dict(args,sources=["bill"]))
        assert refused.structured_content is None or refused.is_error
        p=Path(base)
        (p/"obtained").touch()
        for _ in range(1000):
            if (p/"locked").exists(): break
            await asyncio.sleep(0.02)
        else: raise AssertionError("test did not set lock")
        locked=await c.call_tool("get_source",{"ref":ref})
        assert locked.structured_content is None or locked.is_error
        print("SDK_OK")
asyncio.run(run())
'''
        broker=mcp_broker.Broker(self.session)
        self.addCleanup(broker.stop)
        with TemporaryDirectory() as folder:
            env=dict(os.environ,LIFETRACE_MCP_TOKEN=broker.token,PYTHONIOENCODING="utf-8")
            exe=subprocess.Popen([sys.executable,"-c",program,broker.name,folder,
                                 self.x.first.isoformat(),self.x.last.isoformat()],env=env,
                                 stdout=subprocess.PIPE,stderr=subprocess.PIPE)
            try:
                start=time.monotonic()
                while exe.poll() is None and time.monotonic()-start<35:
                    if (Path(folder)/"obtained").exists() and self.active:
                        self.active=False
                        (Path(folder)/"locked").touch()
                    broker.pump()
                    time.sleep(.005)
                if exe.poll() is None:
                    exe.kill()
                out,err=exe.communicate(timeout=10)
                self.assertEqual(exe.returncode,0,err.decode(errors="replace"))
                self.assertIn(b"SDK_OK",out)
                self.assertFalse(self.session.enabled)
            finally:
                if exe.poll() is None:exe.kill()
