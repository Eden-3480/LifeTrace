"""Synthetic cross-week fixture exercising v2.3 across actual installed modules.

Never opens a user's data, starts a network listener, runs a paid model,
or plays private material. The v2.2 fixture remains separately runnable.
"""
import base64
from datetime import date, datetime, timedelta, timezone
import hashlib
import json
import os
import subprocess
import sys
import time
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

import audio_segments as seg
import backup_points
import entity_trends as trend
import evidence_report
import evidence_report_sources as saved_reports
import hub
import mcp_memory
import memory_tasks as tasks
import project_relations as relations
import project_review
import test_v22_shared as prior
from media_sync import BLOCK
from sync_server import SyncCore

ZONE=timezone(timedelta(hours=8))
FIRST=date(2025,12,22)
LAST=FIRST+timedelta(days=13)
WEEK2=FIRST+timedelta(days=7)
REPORT_FIRST=FIRST+timedelta(days=3)
REPORT_LAST=REPORT_FIRST+timedelta(days=6)
MID=datetime.combine(WEEK2,datetime.min.time(),ZONE)
START=MID-timedelta(minutes=10)
END=MID+timedelta(minutes=10)
LOW=datetime.combine(FIRST,datetime.min.time(),ZONE)
HIGH=datetime.combine(LAST+timedelta(days=1),datetime.min.time(),ZONE)
KINDS=frozenset({"local","phone","notes","audio"})
PRIVATE="V23_PRIVATE_BILL_ONLY"
CROSS="V23_CROSS_WEEK_BOUNDARY"
CHECKED="V23_CONFIRMED_SECOND_CUE"
OTHER="V23_OTHER_PROJECT_ONLY"
NOTE="v23-project-note"
OTHER_NOTE="v23-other-note"
OPTIONS=frozenset({"tasks","projects","reports","segments","segment_projects"})


def at(stamp,op,*args,**kw):
    class Moment(datetime):
        @classmethod
        def now(cls,tz=None):
            return stamp if tz is None else stamp.astimezone(tz)
    with patch.object(tasks,"datetime",Moment):
        return op(*args,**kw)


class SharedV23(unittest.TestCase):
    library=prior.SharedV22.library
    call=prior.SharedV22.call
    pair=prior.SharedV22.pair

    def fixture(self):
        store=self.library()
        db=store.db
        core=SyncCore(store)
        phone=self.pair(core,"v23-phone")
        watch=self.pair(core,"v23-watch",watch=True)
        self.assertEqual(self.call(core,"sync/status",watch)["media_receipt"],1)
        # Do not infer receipt from health/use counts.
        self.call(core,"sync/self-check",phone,{"v":1,"sources":{
            "steps":{"state":"not_authorized"},"usage":{"state":"ready","queued":1,"awaiting":0}}})
        usage=dict(v=1,kind="phone",source="android_usage",device="v23-phone",
                   id="usage",start=MID.isoformat(),end=END.isoformat(),
                   data={"app":"synthetic-bridge"})
        self.assertEqual(self.call(core,"sync/usage",phone,dict(device="v23-phone",events=[usage]))["inserted"],1)
        self.assertIsNone(core.source_status("v23-phone")["steps"]["windows"])

        raw=prior.wav20()
        digest=hashlib.sha256(raw).hexdigest()
        manifest=dict(v=1,sha256=digest,size=len(raw),title="Synthetic cross-week.wav",start=START.isoformat())
        core.media.allow(True)
        def receipt(allowed=watch,awaiting=True,status=200,info=manifest):
            return self.call(core,"media/receipt",allowed,dict(info,awaiting=awaiting),status=status)
        self.assertEqual(self.call(core,"media/open",watch,manifest)["offset"],0)
        def chunk(pos):
            return self.call(core,"media/chunk",watch,dict(sha256=digest,offset=pos,
                content=base64.b64encode(raw[pos:pos+BLOCK]).decode("ascii")))
        chunk(0)
        # Disconnect/reconnect while the encrypted partial original is retained.
        core.media.allow(False)
        core.media.allow(True)
        status=receipt()
        self.assertEqual(status["state"],"partial")
        self.assertEqual(status["offset"],BLOCK)
        self.assertEqual(self.call(core,"media/open",watch,manifest)["offset"],BLOCK)
        for offset in range(BLOCK,len(raw),BLOCK):
            chunk(offset)
        self.assertEqual(self.call(core,"media/finish",watch,{"sha256":digest})["inserted"],1)
        # The sender lost the final ACK. The read-only receipt must re-confirm
        # the same paired original without creating or replacing it.
        self.assertEqual(receipt()["state"],"received")
        self.assertTrue(self.call(core,"media/open",watch,manifest)["done"])
        self.assertEqual(self.call(core,"media/open",watch,manifest)["inserted"],0)
        self.assertEqual(db.execute("SELECT count(*) FROM hub_events WHERE kind='audio'").fetchone()[0],1)
        self.assertEqual(len(list(core.media.root.glob("*.ltclip"))),1)
        self.assertEqual(hashlib.sha256(core.media.read(digest)).hexdigest(),digest)
        # Another authenticated device must not recover the old watch's receipt.
        self.assertNotEqual(receipt(phone)["state"],"received")
        self.call(core,"devices/unpair",watch,{})
        receipt(status=401)
        uid=db.execute("SELECT uid FROM hub_events WHERE kind='audio'").fetchone()[0]
        src=seg.source(db,(uid,))
        self.assertIsNotNone(src)
        self.assertEqual(src.duration_ms,1_200_000)
        cues=(seg.Segment(570_000,630_000,CROSS,True),
              seg.Segment(660_000,690_000,CHECKED,True))
        transcript=seg.save(store,src,cues)
        self.assertEqual(hashlib.sha256(core.media.read(digest)).hexdigest(),digest)
        ref=seg.confirmed_ref(db,src,660_000,690_000)
        self.assertIsNotNone(ref)
        self.assertTrue(seg.validate_ref(db,ref))
        self.assertEqual(ref,seg.SegmentRef(src.key,src.revision,transcript.revision,660_000,690_000))
        clipped=seg.scoped(db,src.key,MID,MID+timedelta(days=1),audio_allowed=True,text_allowed=True)
        self.assertEqual([r.text for r in clipped],[None,CHECKED])
        self.assertIsNone(seg.read(db,seg.SegmentRef(src.key,src.revision,transcript.revision,570_000,630_000),
                                  MID,MID+timedelta(days=1),audio_allowed=True,text_allowed=True))

        # 10 min Sunday + 5 min Monday desktop; 10 min Monday phone.
        for key,a,b in (("v23-pc-sun",START,MID),("v23-pc-mon",MID,MID+timedelta(minutes=5))):
            store.save(key,"synthetic-meeting.exe",int(a.timestamp()),int(b.timestamp()),480)
        bill=dict(v=1,kind="bill",source="synthetic",device="synthetic",id="private",
                  start=(MID+timedelta(minutes=1)).isoformat(),end=(MID+timedelta(minutes=1)).isoformat(),
                  data={"direction":"expense","amount_fen":873291,"merchant":PRIVATE,
                        "currency":"CNY","category":PRIVATE})
        hub.commit(db,[hub.validate(bill)])
        with db:
            db.execute("INSERT INTO notes VALUES(?,?,?,?,?)",
                       (NOTE,(WEEK2-timedelta(days=1)).isoformat(),"23:51","星桥","待办：核对合成录音。"))
            db.execute("INSERT INTO notes VALUES(?,?,?,?,?)",
                       (OTHER_NOTE,WEEK2.isoformat(),"00:03","星桥",OTHER))
        store.flush()
        scope=trend.Scope(FIRST,LAST,KINDS,ZONE)
        pid=other=None
        for edge in trend.refs(db,scope):
            if edge.key==(uid,):
                # Only the confirmed second clip, not the entire recording,
                # will be associated. The legacy whole-audio path is separate.
                continue
            if edge.key==(OTHER_NOTE,):
                other=trend.decide(store,scope,trend.manual(db,scope,edge,"项目","星桥"),"星桥")
            else:
                pid=trend.decide(store,scope,trend.manual(db,scope,edge,"项目","星桥"),"星桥",pid)
        self.assertNotEqual(pid,other)
        self.assertIsNotNone(pid)
        self.assertIsNotNone(other)
        self.assertTrue(relations.associate(store,pid,ref))
        self.assertFalse(relations.associate(store,pid,ref))
        self.assertTrue(relations.disassociate(store,pid,ref))
        self.assertTrue(relations.associate(store,pid,ref))
        self.assertFalse(relations.associate(store,pid,ref))

        note=prior.source_ref(db,"notes",(NOTE,))
        sunday=(WEEK2-timedelta(days=1)).isoformat()
        task=at(START+timedelta(minutes=2),tasks.create,store,"task",
                tasks.Draft("核对合成录音","待办：核对合成录音。",refs=(note,)),sunday)
        task=at(START+timedelta(minutes=5),tasks.transition,store,task.uid,task.revision,"done")
        task=at(MID+timedelta(minutes=2),tasks.transition,store,task.uid,task.revision,"open")
        decision=at(START+timedelta(minutes=3),tasks.create,store,"decision",
                    tasks.Draft("旧决定","先校对",refs=(note,)),sunday)
        decision=at(MID+timedelta(minutes=4),tasks.revise,store,decision.uid,decision.revision,
                    tasks.Draft("新决定","复验后交接",refs=(note,)))
        # Report and project comparison refer to the same media source, and
        # report content/model preview never includes an unauthorized bill.
        report_scope=evidence_report.Scope(REPORT_FIRST,REPORT_LAST,KINDS,frozenset({"audio"}),ZONE)
        report=evidence_report.build(db,report_scope)
        self.assertIn((uid,),[r.ref.key for r in report.records])
        self.assertNotIn(PRIVATE,report.text())
        for endpoint in ("https://api.openai.com/v1/chat/completions","https://api.deepseek.com/chat/completions",
                         "http://127.0.0.1:11434/api/chat"):
            self.assertNotIn(PRIVATE.encode(),evidence_report.proposal(report,endpoint,"synthetic"))
        report_id=saved_reports.save(store,report,report_scope,report.text())
        self.assertEqual(saved_reports.save(store,report,report_scope,report.text()),report_id)
        return store,core,src,ref,cues,pid,other,scope,task,decision,report_id,report_scope

    @staticmethod
    def request():
        return dict(first=FIRST.isoformat(),last=LAST.isoformat(),sources=sorted(KINDS),limit=1)

    def project_session(self,db,pid,active=lambda:True):
        session=mcp_memory.Session(db,FIRST.isoformat(),LAST.isoformat(),sorted(KINDS),zone=ZONE,
            project=pid,history=True,text=True,comparison=True,unlocked=active)
        self.addCleanup(session.stop)
        return session

    def checked_comparison(self,db,scope,pid,other,ref):
        result=project_review.compare(db,scope,pid,history=True,text=True)
        self.assertEqual(len(result.weeks),2)
        totals=[w["totals"] for w in result.weeks]
        self.assertEqual([x["combined_seconds"] for x in totals],[600,600])
        for key,value in zip(project_review.STAT_NAMES,(900,600,300,1200,30)):
            self.assertEqual(sum(x[key] for x in totals),value,key)
        self.assertEqual([x["audio_seconds"] for x in totals],[0,30])
        self.assertEqual(result.weeks[0]["counts"]["final_completed"],1)
        self.assertEqual(result.weeks[1]["counts"]["reopened"],1)
        self.assertEqual(result.weeks[1]["counts"]["final_completed"],0)
        self.assertEqual(result.weeks[1]["counts"]["still_open"],1)
        self.assertEqual(result.weeks[1]["counts"]["decision_changes"],1)
        self.assertTrue(any(r.clip==ref for r in result.rows))
        self.assertIn(CHECKED,repr(result.rows))
        for forbidden in (PRIVATE,OTHER,CROSS):
            self.assertNotIn(forbidden,repr(result.rows))
        distinct=project_review.compare(db,scope,other,history=True,text=True)
        self.assertNotIn(CHECKED,repr(distinct.rows))
        self.assertNotIn(CROSS,repr(distinct.rows))
        return result

    def check_mcp(self,db,pid,result):
        default=mcp_memory.Session(db,FIRST.isoformat(),LAST.isoformat(),sorted(KINDS),zone=ZONE,unlocked=lambda:True)
        self.addCleanup(default.stop)
        with self.assertRaisesRegex(mcp_memory.Denied,"UNKNOWN_TOOL"):
            default.run("get_project_comparison",self.request())
        active=[True]
        session=self.project_session(db,pid,lambda:active[0])
        req=self.request()
        first=session.run("get_project_comparison",req)
        wire=first
        records=[]
        for _ in range(150):
            self.assertEqual(wire["weeks"],first["weeks"])
            records.extend(wire["records"])
            cursor=wire["next_cursor"]
            if cursor is None:
                break
            wire=session.run("get_project_comparison",dict(req,cursor=cursor))
        else:
            self.fail("comparison cursor failed to terminate")
        self.assertIsNotNone(first["next_cursor"])
        self.assertEqual(tuple(first["weeks"]),result.weeks)
        self.assertEqual(len({r["ref"] for r in records}),len(records))
        self.assertNotIn(PRIVATE,json.dumps(records,ensure_ascii=False))
        self.assertNotIn(OTHER,json.dumps(records,ensure_ascii=False))
        hit=next(r for r in records if CHECKED in json.dumps(r,ensure_ascii=False))
        token=hit["ref"]
        self.assertIn(CHECKED,json.dumps(session.run("get_source",{"ref":token}),ensure_ascii=False))
        with self.assertRaises(mcp_memory.Denied):
            session.run("get_project_comparison",dict(req,first=WEEK2.isoformat()))
        fresh=session.run("get_project_comparison",req)
        self.assertIsNotNone(fresh["next_cursor"])
        return session,active,token,fresh["next_cursor"]


    def check_report_clip(self,store,core,report_id,ref):
        from dataclasses import replace
        from types import SimpleNamespace
        from PySide6.QtCore import QDate,QTimer,QCoreApplication,QEvent
        from PySide6.QtWidgets import QApplication
        from evidence_report_page import EvidenceReportPage
        import segment_page
        self.app=QApplication.instance() or QApplication([])
        host=SimpleNamespace(store=store,sync_page=SimpleNamespace(core=core),blocked=False,
                             confirm=lambda *_:True)
        with patch("windows.unlocked",return_value=True):
            page=EvidenceReportPage(host)
            original_scope=page.scope
            errors=[]
            observed=[]
            try:
                with patch.object(page,"scope",side_effect=lambda:replace(original_scope(),zone=ZONE)):
                    page.first.setDate(QDate(REPORT_FIRST.year,REPORT_FIRST.month,REPORT_FIRST.day))
                    page.last.setDate(QDate(REPORT_LAST.year,REPORT_LAST.month,REPORT_LAST.day))
                    for k,box in page.sources.items():box.setChecked(k in KINDS)
                    for k,box in page.consent.items():box.setChecked(k=="audio")
                    page.list_saved()
                    index=page.saved.findData(report_id)
                    self.assertGreaterEqual(index,0)
                    page.saved.setCurrentIndex(index)
                    page.load_saved()
                    row=next(i for i,r in enumerate(page.saved_refs,1) if r.key==ref.key)
                    page.number.setValue(row)
                    self.assertTrue(page.segment_button.isEnabled())
                    def check_modal():
                        dialog=self.app.activeModalWidget()
                        observed.append(dialog)
                        try:
                            self.assertIsInstance(dialog,segment_page.ScopedDialog)
                            dialog.text_ok.setChecked(True)
                            index=next(i for i,r in enumerate(dialog.rows) if r.ref==ref)
                            self.assertEqual(dialog.rows[index].text,CHECKED)
                            dialog.list.setCurrentRow(index)
                            dialog.audio_ok.setChecked(True)
                            with patch.object(dialog.player,"start") as play:
                                dialog.play()
                                play.assert_called_once()
                                self.assertEqual(play.call_args.args[1],((ref.start_ms,ref.end_ms),))
                        except BaseException as exc:
                            errors.append(exc)
                        finally:
                            if dialog is not None:dialog.reject()
                    # Use the actual saved-report action and modal; intercept
                    # the final audio start, never use a speaker in the test.
                    trigger=QTimer(page)
                    trigger.setSingleShot(True)
                    trigger.timeout.connect(check_modal)
                    trigger.start(0)
                    page.segment_button.click()
                    trigger.stop()
                    self.assertEqual(len(observed),1,"actual saved report did not open a modal")
                    if errors:raise errors[0]
                    page.consent["audio"].setChecked(False)
                    self.assertFalse(page.segment_button.isEnabled())
            finally:
                page.lock()
                page.close()
                page.deleteLater()
                QCoreApplication.sendPostedEvents(None,QEvent.DeferredDelete)

    def check_official_stdio(self,db,pid):
        """Official MCP SDK via actual local Windows pipe + source bridge."""
        import mcp_broker
        session=self.project_session(db,pid)
        broker=mcp_broker.Broker(session)
        program=r'''
import asyncio,json,os,sys
from mcp_broker import api
api()
from mcp import Client,StdioServerParameters
name,first,last,checked,private=sys.argv[1:]
env={"LIFETRACE_MCP_TOKEN":os.environ["LIFETRACE_MCP_TOKEN"]}
if "PYTHONPATH" in os.environ:env["PYTHONPATH"]=os.environ["PYTHONPATH"]
params=StdioServerParameters(command=sys.executable,args=["mcp_bridge.py",name],env=env)
async def run():
    async with Client(params,mode="legacy") as client:
        names={x.name for x in (await client.list_tools()).tools}
        assert names=={"search_memory","get_timeline","get_source","get_project_review","get_project_comparison"},names
        query={"first":first,"last":last,"sources":["local","phone","notes","audio"],"limit":2}
        rows=[]
        for _ in range(100):
            value=(await client.call_tool("get_project_comparison",query)).structured_content
            assert value and value["weeks"]
            rows.extend(value["records"])
            cursor=value["next_cursor"]
            if not cursor:break
            query["cursor"]=cursor
        else:raise AssertionError("comparison pagination failed to terminate")
        assert private not in json.dumps(rows)
        record=next(r for r in rows if checked in json.dumps(r))
        source=(await client.call_tool("get_source",{"ref":record["ref"]})).structured_content
        assert source and checked in json.dumps(source),source
        forbidden=await client.call_tool("get_project_comparison",dict(query,sources=["bill"]))
        assert forbidden.is_error or forbidden.structured_content is None
        print("V23_SDK_OK")
asyncio.run(run())
'''
        env=dict(os.environ,LIFETRACE_MCP_TOKEN=broker.token,PYTHONIOENCODING="utf-8")
        proc=subprocess.Popen([sys.executable,"-c",program,broker.name,FIRST.isoformat(),LAST.isoformat(),CHECKED,PRIVATE],
                              env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
        try:
            until=time.monotonic()+45
            while proc.poll() is None and time.monotonic()<until:
                broker.pump()
                time.sleep(.005)
            if proc.poll() is None:proc.kill()
            out,err=proc.communicate(timeout=10)
            self.assertEqual(proc.returncode,0,err.decode(errors="replace"))
            self.assertIn(b"V23_SDK_OK",out)
        finally:
            if proc.poll() is None:proc.kill()
            broker.stop()

    def test_cross_week_receipt_check_segment_project_comparison_and_rehearsal(self):
        store,core,src,ref,cues,pid,other,scope,task,decision,report_id,report_scope=self.fixture()
        db=store.db
        result=self.checked_comparison(db,scope,pid,other,ref)
        session,active,token,cursor=self.check_mcp(db,pid,result)
        self.check_report_clip(store,core,report_id,ref)
        self.check_official_stdio(db,pid)

        # Independently immutable historical backup point. The next task
        # state must not rewrite that point or corrupt the original target.
        disk=TemporaryDirectory()
        self.addCleanup(disk.cleanup)
        directory=Path(disk.name)
        identity=backup_points.identify(directory)
        pw="synthetic-v23-point-only"
        point=backup_points.create(store,directory,pw,expected=identity,include_audio=True,memory_options=OPTIONS)
        later=at(MID+timedelta(minutes=8),tasks.transition,store,task.uid,task.revision,"done")
        self.assertEqual(later.revision,4)
        original=store.db.serialize()
        first_bytes=(directory/point.name).read_bytes()
        with patch.object(backup_points,"_publish",side_effect=OSError("synthetic interrupted publish")):
            with self.assertRaises(OSError):
                backup_points.create(store,directory,pw,expected=identity,include_audio=True,memory_options=OPTIONS)
        self.assertEqual((directory/point.name).read_bytes(),first_bytes)
        self.assertEqual([p.id for p in backup_points.list_points(directory,expected=identity)],[point.id])
        self.assertEqual(original,store.db.serialize())
        conflict=backup_points.rehearse(store,directory,point,pw,expected=identity)
        self.assertFalse(conflict.preview.ready)
        self.assertEqual(original,store.db.serialize())
        target=self.library()
        before=target.db.serialize()
        trial=backup_points.rehearse(target,directory,point,pw,expected=identity)
        self.assertEqual(before,target.db.serialize())
        self.assertEqual(original,store.db.serialize())
        self.assertTrue(trial.preview.ready)
        self.assertGreater(backup_points.restore(target,directory,point,pw,expected=identity,confirmed=trial.preview),0)
        self.assertEqual(original,store.db.serialize())
        self.assertEqual(tasks.load(target.db,task.uid).task.state,"open")
        self.assertEqual(len(tasks.history(target.db,task.uid)),3)
        self.assertEqual(tasks.load(target.db,decision.uid).task.revision,2)
        self.assertEqual(hashlib.sha256(SyncCore(target).media.read(src.digest)).hexdigest(),src.digest)
        self.assertFalse(target.get("sync_devices",{}))
        restored=self.checked_comparison(target.db,scope,pid,other,ref)
        self.assertEqual(restored.weeks,result.weeks)
        self.assertTrue(saved_reports.refs(target.db,report_id,report_scope))
        restored_session,restored_active,restored_token,restored_cursor=self.check_mcp(target.db,pid,restored)
        self.check_report_clip(target,SyncCore(target),report_id,ref)
        self.check_official_stdio(target.db,pid)
        repeat=backup_points.rehearse(target,directory,point,pw,expected=identity)
        self.assertTrue(repeat.preview.ready)
        self.assertEqual(backup_points.restore(target,directory,point,pw,expected=identity,confirmed=repeat.preview),0)

        # Changing the original transcript at the same times invalidates the
        # old linked sentence + old comparison cursor, not an automatic rebind.
        # Task changes already invalidated the earlier query; get a fresh
        # grant/cursor to ensure this next failure is due to the transcript.
        updated=project_review.compare(db,scope,pid,history=True,text=True)
        session,active,token,cursor=self.check_mcp(db,pid,updated)
        seg.save(store,src,(cues[0],seg.Segment(660_000,690_000,"synthetic edit",True)),
                 expected=ref.transcript_revision)
        self.assertFalse(seg.validate_ref(db,ref))
        with self.assertRaises(mcp_memory.Denied):
            session.run("get_source",{"ref":token})
        with self.assertRaises(mcp_memory.Denied):
            session.run("get_project_comparison",dict(self.request(),cursor=cursor))
        restored_active[0]=False
        with self.assertRaises(mcp_memory.Denied):
            restored_session.run("get_source",{"ref":restored_token})
        restored_active[0]=True
        with self.assertRaises(mcp_memory.Denied):
            restored_session.run("get_project_comparison",dict(self.request(),cursor=restored_cursor))
        self.assertEqual(hashlib.sha256(core.media.read(src.digest)).hexdigest(),src.digest)


    def test_two_projects_distinct_recording_cues_keep_task_scope_after_history_restore(self):
        """Independent #25 QA boundary: exact linked cue, not the ambient recording."""
        store,core,src,oldref,cues,B,A,scope,_,_,_,_=self.fixture()
        db=store.db
        sentinel="QA_V23_SHARED_A_TASK_ONLY"
        # Changing a transcript invalidates the previous relation. Explicitly
        # confirm both new precise checked cues with different project IDs.
        reviewed=(seg.Segment(570_000,630_000,"待办："+sentinel,True),cues[1])
        seg.save(store,src,reviewed,expected=oldref.transcript_revision)
        a=seg.confirmed_ref(db,src,570_000,630_000)
        b=seg.confirmed_ref(db,src,660_000,690_000)
        self.assertTrue(relations.associate(store,A,a))
        self.assertTrue(relations.associate(store,B,b))
        def compare(database,pid):
            return project_review.compare(database,scope,pid,history=True,text=True)
        before_b=compare(db,B)
        earlier=compare(db,A)
        candidate=next(r for r in earlier.rows if r.category=="suggestion" and sentinel in r.excerpt)
        class WeekDate(date):
            @classmethod
            def today(cls):
                return WEEK2
        # The synthetic scope is an old week; use a synthetic confirmation
        # clock only inside this operation, no dependence on actual current date.
        with patch.object(tasks,"date",WeekDate):
            task,created=at(MID+timedelta(minutes=7),project_review.confirm_suggestion,
                store,scope,A,candidate,history=True,text=True,comparison=True,expected=earlier.version)
        self.assertTrue(created)
        self.assertIsNotNone(task)
        self.assertNotIn(sentinel,repr(compare(db,B).rows))
        self.assertEqual(compare(db,B).weeks,before_b.weeks)
        self.assertTrue(any(r.category in {"task","change"} and sentinel in str(r.public())
                            for r in compare(db,A).rows))
        self.assertTrue(getattr(task.draft,"segment_origin",None))

        def authorized_walk(database,pid,marker,permit):
            session=self.project_session(database,pid)
            req=dict(self.request(),limit=8)
            records=[]
            for _ in range(150):
                page=session.run("get_project_comparison",req)
                records.extend(page["records"])
                if page["next_cursor"] is None:
                    break
                req["cursor"]=page["next_cursor"]
            else:
                self.fail("comparison pagination did not terminate")
            originals=[session.run("get_source",{"ref":r["ref"]}) for r in records]
            full=json.dumps([records,originals],ensure_ascii=False)
            self.assertEqual(marker in full,permit)
            if not permit:self.assertIn(CHECKED,full)
            return session,records

        # Separate fresh sessions, also verify every returned source token.
        authorized_walk(db,A,sentinel,True)
        authorized_walk(db,B,sentinel,False)
        disk=TemporaryDirectory()
        self.addCleanup(disk.cleanup)
        directory=Path(disk.name)
        identity=backup_points.identify(directory)
        pw="synthetic-v23-qa-origin"
        point=backup_points.create(store,directory,pw,expected=identity,include_audio=True,memory_options=OPTIONS)
        target=self.library()
        before=target.db.serialize()
        trial=backup_points.rehearse(target,directory,point,pw,expected=identity)
        self.assertEqual(before,target.db.serialize())
        self.assertTrue(trial.preview.ready)
        self.assertGreater(backup_points.restore(target,directory,point,pw,expected=identity,confirmed=trial.preview),0)
        self.assertEqual(backup_points.restore(target,directory,point,pw,expected=identity,
            confirmed=backup_points.rehearse(target,directory,point,pw,expected=identity).preview),0)
        # Reopen target persisted data, regrant project authorization.
        from vault import Vault
        path=target.path.parent
        target.db.close()
        saved=Vault(path)
        self.addCleanup(saved.db.close)
        restored_task=tasks.load(saved.db,task.uid).task
        self.assertIsNotNone(restored_task)
        self.assertTrue(getattr(restored_task.draft,"segment_origin",None))
        self.assertTrue(any(r.category in {"task","change"} and sentinel in str(r.public())
                            for r in compare(saved.db,A).rows))
        self.assertEqual(compare(saved.db,B).weeks,before_b.weeks)
        self.assertNotIn(sentinel,repr(compare(saved.db,B).rows))
        freshA,rowsA=authorized_walk(saved.db,A,sentinel,True)
        authorized_walk(saved.db,B,sentinel,False)
        oldtask=next(r for r in rowsA if r["category"] in {"task","change"} and sentinel in json.dumps(r,ensure_ascii=False))
        oldcursor=freshA.run("get_project_comparison",self.request())["next_cursor"]
        self.assertIsNotNone(oldcursor)
        self.assertTrue(relations.disassociate(saved,A,a))
        with self.assertRaises(mcp_memory.Denied):
            freshA.run("get_source",{"ref":oldtask["ref"]})
        with self.assertRaises(mcp_memory.Denied):
            freshA.run("get_project_comparison",dict(self.request(),cursor=oldcursor))
        authorized_walk(saved.db,B,sentinel,False)
        self.assertFalse(any(sentinel in str(r.public()) for r in compare(saved.db,A).rows if r.category in {"task","change"}))
        # Reconfirm at the same coordinates creates a new relation identity,
        # not permission to resurrect the old bound task.
        self.assertTrue(relations.associate(saved,A,a))
        self.assertFalse(any(sentinel in str(r.public()) for r in compare(saved.db,A).rows if r.category in {"task","change"}))
        authorized_walk(saved.db,B,sentinel,False)
        self.assertEqual(tasks.load(saved.db,task.uid).task.state,"open")


    def test_retired_cross_week_relation_does_not_revive_on_historical_replay(self):
        """Replay before revocation on local and migrated vault, without task component."""
        store,core,src,oldref,cues,B,A,scope,_,_,_,_=self.fixture()
        db=store.db
        action="V23_QA_REPLAY_ORIGINAL"
        private="V23_QA_EDIT_AFTER_REVOCATION"
        reviewed=(seg.Segment(570_000,630_000,"待办："+action,True),cues[1])
        seg.save(store,src,reviewed,expected=oldref.transcript_revision)
        a=seg.confirmed_ref(db,src,570_000,630_000)
        b=seg.confirmed_ref(db,src,660_000,690_000)
        self.assertTrue(relations.associate(store,A,a))
        self.assertTrue(relations.associate(store,B,b))
        row=tuple(db.execute("SELECT * FROM project_segment_relations WHERE project=?",(A,)).fetchone())
        opts=OPTIONS-{"tasks"}
        disk=TemporaryDirectory()
        self.addCleanup(disk.cleanup)
        directory=Path(disk.name)
        identity=backup_points.identify(directory)
        password="v23-replay-only-synthetic"
        def create():
            return backup_points.create(store,directory,password,expected=identity,include_audio=True,memory_options=opts)
        def restore(target,point):
            old=target.db.serialize()
            trial=backup_points.rehearse(target,directory,point,password,expected=identity)
            self.assertEqual(target.db.serialize(),old)
            if trial.preview.ready:
                return backup_points.restore(target,directory,point,password,expected=identity,confirmed=trial.preview)
            return None
        before=create()
        initial=project_review.compare(db,scope,A,history=True,text=True)
        candidate=next(r for r in initial.rows if r.category=="suggestion" and action in r.excerpt)
        class WeekDate(date):
            @classmethod
            def today(cls):
                return WEEK2
        with patch.object(tasks,"date",WeekDate):
            task,created=at(MID+timedelta(minutes=7),project_review.confirm_suggestion,
                store,scope,A,candidate,history=True,text=True,comparison=True,expected=initial.version)
        self.assertTrue(created)
        self.assertTrue(relations.disassociate(store,A,a))
        edited=at(MID+timedelta(minutes=8),tasks.revise,store,task.uid,task.revision,
                  tasks.Draft(private,private,refs=task.draft.refs))
        self.assertEqual(edited.draft.title,private)
        after=create()
        self.assertNotEqual(before,after)
        original_hash=hashlib.sha256(core.media.read(src.digest)).hexdigest()
        def check(target,require_private_task=False):
            current=project_review.compare(target.db,scope,A,history=True,text=True)
            self.assertFalse(any(private in str(r.public()) for r in current.rows))
            for project in (A,B):
                session=self.project_session(target.db,project)
                req=dict(self.request(),limit=8)
                rows=[]
                for _ in range(150):
                    page=session.run("get_project_comparison",req)
                    rows.extend(page["records"])
                    if not page["next_cursor"]:break
                    req["cursor"]=page["next_cursor"]
                else:self.fail("unbounded pagination")
                sources=[session.run("get_source",{"ref":r["ref"]}) for r in rows]
                self.assertNotIn(private,json.dumps([rows,sources],ensure_ascii=False))
            self.assertIsNone(relations.current_origin(target.db,row))
            self.assertIn(B,relations.associations(target.db,b))
            if require_private_task:
                self.assertEqual(tasks.load(target.db,task.uid).task.draft.title,private)
            self.assertEqual(hashlib.sha256(SyncCore(target).media.read(src.digest)).hexdigest(),original_hash)
        check(store,True)
        restore(store,before)
        check(store,True)
        # A second clean vault legitimately imports the pre-revocation point.
        # Importing the later point propagates the retired ID even with tasks
        # omitted; replay of either point must never resurrect it afterwards.
        twin=self.library()
        self.assertGreater(restore(twin,before),0)
        self.assertIsNotNone(relations.current_origin(twin.db,row))
        self.assertIsNotNone(restore(twin,after))
        check(twin)
        restore(twin,before)
        check(twin)
        self.assertEqual(restore(twin,after),0)
        # Explicit re-confirmation may create a new ID in the original vault
        # but cannot expose a private edit bound to the retired ID.
        self.assertTrue(relations.associate(store,A,a))
        newrow=tuple(db.execute("SELECT * FROM project_segment_relations WHERE project=?",(A,)).fetchone())
        self.assertNotEqual(newrow[0],row[0])
        check(store,True)

if __name__=="__main__":
    unittest.main(verbosity=2)
