"""One UTC+8 cross-year synthetic fixture across all four v2.4 modules.

Only disposable Vaults, local dispatch and synthetic WAVs are used. No actual
recordings, devices, external model, installation or private user data.
"""
import base64
from contextlib import closing
from datetime import date, datetime, timedelta, timezone
import hashlib
import io
import json
import os
from pathlib import Path
import subprocess
import sys
import time
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch
import wave

import audio_segments as audio
import backup_points
import entity_trends as trend
import hub
import mcp_memory
import memory_tasks as tasks
import project_relations as relations
import project_review
import test_v22_shared as prior
import test_v23_shared as v23
from sync_server import SyncCore
from vault import Vault

ZONE=timezone(timedelta(hours=8))
FIRST=date(2025,12,22)
WEEK2=date(2025,12,29)
LAST=date(2026,1,4)
LOW=datetime.combine(FIRST,datetime.min.time(),ZONE)
MID=datetime.combine(WEEK2,datetime.min.time(),ZONE)
HIGH=datetime.combine(LAST+timedelta(days=1),datetime.min.time(),ZONE)
SOURCES=frozenset({"local","phone","notes","audio"})
OPTIONS=frozenset({"tasks","projects","segments","segment_projects","reports"})
QUOTE="请核对春季报告"
OTHER="V24_Q_ONLY"
PRIVATE="V24_PRIVATE_AFTER_CUTOFF"
FUTURE="V24_FUTURE_TITLE"
BILL="V24_BILL_UNAUTHORIZED"


def wav(index):
    stream=io.BytesIO()
    with wave.open(stream,"wb") as w:
        w.setparams((1,2,1000,0,"NONE",""))
        sample=(index+1).to_bytes(2,"little")
        w.writeframes(sample*4000)
    return stream.getvalue()


def usage(key,app):
    start=MID+timedelta(hours=9,minutes={"a":0,"b":10,"c":20}.get(key,30))
    return dict(v=1,kind="phone",source="android_usage",device="v24-phone",id=key,
                start=start.isoformat(),end=(start+timedelta(minutes=5)).isoformat(),
                data={"app":app})


class SharedV24(unittest.TestCase):
    library=prior.SharedV22.library
    call=prior.SharedV22.call
    pair=prior.SharedV22.pair

    def phone(self,store,core):
        import daily_receipts as days
        auth=self.pair(core,"v24-phone")
        a,b,c=(usage(k,"synthetic-"+k) for k in ("a","b","c"))
        class FrozenDate(date):
            @classmethod
            def today(cls):
                return WEEK2
        def send(rows):
            return self.call(core,"sync/usage",auth,dict(device="v24-phone",events=rows))
        def check(items,nonce,state="ready",source="usage"):
            code,answer=core.dispatch("POST",days.ROUTE,auth,dict(v=1,day=WEEK2.isoformat(),
                offset=480,source=source,run=nonce*32,page=0,last=True,state=state,items=items))
            self.assertEqual(code,200,answer)
            return answer
        with patch("daily_receipts.today",return_value=WEEK2),patch("sync_server.date",FrozenDate):
            self.assertEqual(send([a,c])["inserted"],2)
            before=store.db.serialize()
            self.assertEqual(check([days.fingerprint(a),days.fingerprint(b)],"a")["states"],
                             ["verified","missing"])
            self.assertEqual(before,store.db.serialize(),"daily check is read-only")
            modified=dict(a,data={"app":"different version"})
            self.assertEqual(check([days.fingerprint(modified)],"b")["states"],["conflict"])
            self.assertEqual(before,store.db.serialize(),"conflict does not write")
            # Health is explicitly unavailable. Unknown must not contain counts or IDs.
            check([],"c",state="unknown",source="steps")
            health=[x for x in core.daily_status("v24-phone") if x["source"]=="steps"]
            self.assertTrue(health)
            self.assertTrue(all(x["counts"] is None for x in health))
            self.assertEqual(before,store.db.serialize())
            # User confirms exactly the missing event, not the original C on Windows.
            send([b]) # receiver committed, ACK lost
            self.assertEqual(send([b])["inserted"],0)
            self.assertEqual(check([days.fingerprint(a),days.fingerprint(b)],"d")["states"],
                             ["verified","verified"])
        self.assertEqual(store.db.execute("SELECT count(*) FROM hub_events WHERE kind='phone'").fetchone()[0],3)
        self.assertEqual(store.db.execute("SELECT count(*) FROM hub_events WHERE kind='health'").fetchone()[0],0)
        return a,b,c

    def recording(self,core,auth,index,tag,when):
        raw=wav(index)
        digest=hashlib.sha256(raw).hexdigest()
        info=dict(v=1,sha256=digest,size=len(raw),title=f"Synthetic {index}.wav",start=when.isoformat())
        self.assertEqual(self.call(core,"media/open",auth,info)["offset"],0)
        self.call(core,"media/chunk",auth,dict(sha256=digest,offset=0,
            content=base64.b64encode(raw).decode("ascii")))
        self.assertEqual(self.call(core,"media/finish",auth,{"sha256":digest})["inserted"],1)
        uid=core.store.db.execute("SELECT uid FROM media_links WHERE digest=?",(digest,)).fetchone()[0]
        src=audio.source(core.store.db,(uid,))
        self.assertIsNotNone(src)
        audio.save(core.store,src,(audio.Segment(0,1000,QUOTE,True),
                                   audio.Segment(1000,2000,tag,False)))
        ref=audio.confirmed_ref(core.store.db,src,0,1000)
        self.assertIsNotNone(ref)
        self.assertEqual(hashlib.sha256(core.media.read(digest)).hexdigest(),digest)
        return src,ref

    def setup_fixture(self):
        s=self.library();db=s.db;core=SyncCore(s)
        expected=self.phone(s,core)
        watch=self.pair(core,"v24-watch",watch=True);core.media.allow(True)
        a,ref_a=self.recording(core,watch,1,"V24_UNCHECKED_A",MID+timedelta(minutes=1))
        q,ref_q=self.recording(core,watch,2,"V24_UNCHECKED_Q",HIGH-timedelta(days=1))
        # Independent same-name projects; not a whole-record association.
        with db:
            db.executemany("INSERT INTO notes VALUES(?,?,?,?,?)",[
                ("v24-p-note","2025-12-24","12:00","星桥","任务证据：核对春季报告。"),
                ("v24-q-note","2025-12-25","12:00","星桥",OTHER),
            ])
        s.flush()
        scope=trend.Scope(FIRST,LAST,SOURCES,ZONE)
        project_ids=[]
        for key in ("v24-p-note","v24-q-note"):
            edge=next(e for e in trend.refs(db,scope) if e.key==(key,))
            project_ids.append(trend.decide(s,scope,trend.manual(db,scope,edge,"项目","星桥"),"星桥"))
        pid,qid=project_ids
        self.assertNotEqual(pid,qid)
        self.assertTrue(relations.associate(s,pid,ref_a))
        self.assertTrue(relations.associate(s,qid,ref_q))
        row_a=tuple(db.execute("SELECT * FROM project_segment_relations WHERE project=?",(pid,)).fetchone())
        row_q=tuple(db.execute("SELECT * FROM project_segment_relations WHERE project=?",(qid,)).fetchone())
        # Three P tasks: two old open at week boundary, one completes/reopens,
        # other stays done; one new open, despite a later edit and completion.
        note=prior.source_ref(db,"notes",("v24-p-note",))
        def create(title,when):
            return v23.at(when,tasks.create,s,"task",tasks.Draft(title,refs=(note,)),when.date().isoformat())
        def state(task,when,value):
            return v23.at(when,tasks.transition,s,task.uid,task.revision,value)
        t1=create("延续待核对",MID-timedelta(days=3))
        t2=create("本周完成",MID-timedelta(days=2))
        t1=state(t1,MID+timedelta(hours=1),"done")
        t1=state(t1,MID+timedelta(hours=2),"open")
        t2=state(t2,MID+timedelta(hours=3),"done")
        t3=create("本周新增",MID+timedelta(hours=4))
        t3=v23.at(HIGH+timedelta(seconds=1),tasks.revise,s,t3.uid,t3.revision,
                  tasks.Draft(FUTURE,refs=(note,)))
        t3=state(t3,HIGH+timedelta(seconds=2),"done")
        qnote=prior.source_ref(db,"notes",("v24-q-note",))
        v23.at(MID+timedelta(minutes=1),tasks.create,s,"task",tasks.Draft(OTHER,refs=(qnote,)),
               WEEK2.isoformat())
        # A private exact-origin task created after the authorization cutoff,
        # not part of the P as-of count; its content is retained but A must
        # never be transparently changed to B after explicit retirement.
        class FutureDate(date):
            @classmethod
            def today(cls):
                return HIGH.date()
        with patch.object(tasks,"date",FutureDate):
            private,created=v23.at(HIGH+timedelta(minutes=1),tasks.create_report_task,s,
              prior.source_ref(db,"audio",ref_a.key),QUOTE,segment_origin=row_a)
        self.assertTrue(created)
        private=v23.at(HIGH+timedelta(minutes=2),tasks.revise,s,private.uid,private.revision,
                       tasks.Draft(PRIVATE,PRIVATE,refs=private.draft.refs))
        bill=hub.validate(dict(v=1,kind="bill",source="synthetic",device="synthetic",id="private-bill",
                    start=(MID+timedelta(minutes=3)).isoformat(),end=(MID+timedelta(minutes=3)).isoformat(),
                    data={"direction":"expense","amount_fen":123,"merchant":BILL,"currency":"CNY","category":BILL}))
        hub.commit(db,[bill]);s.flush()
        return s,core,pid,qid,scope,a,q,ref_a,ref_q,row_a,row_q,private,expected

    def require_search(self,store,pid,ref,row):
        import cue_search
        scope=cue_search.Scope(LOW,HIGH,project=pid,text_allowed=True)
        media=SyncCore(store).media
        result=cue_search.search(store.db,media,scope,QUOTE)
        self.assertFalse(result.truncated)
        self.assertEqual(len(result.hits),1)
        hit=result.hits[0]
        self.assertEqual(hit.ref,ref)
        self.assertEqual(hit.relation,row)
        self.assertEqual(hit.text,QUOTE)
        self.assertIsNotNone(cue_search.locate(store.db,media,scope,ref,relation=row))
        return scope

    def open_items(self,store,scope,pid):
        before=store.db.serialize()
        result=project_review.open_items(store.db,scope,pid,history=True,text=True,body=True)
        self.assertEqual(before,store.db.serialize())
        for key,value in {"end_open":2,"carried_open":1,"new_open":1,
                          "previous_open_final_completed":1,"reopened":1}.items():
            self.assertEqual(result.counts[key],value,(key,result.counts))
        rendered=repr(result.rows)
        for word in (OTHER,PRIVATE,FUTURE,BILL):
            self.assertNotIn(word,rendered)
        return result

    def check_open_items_mcp(self,store,scope,pid,result,*,official=False):
        active=[True]
        session=mcp_memory.Session(store.db,FIRST.isoformat(),LAST.isoformat(),sorted(SOURCES),
            zone=ZONE,project=pid,history=True,text=True,comparison=True,open_items=True,
            open_items_body=True,unlocked=lambda:active[0])
        self.addCleanup(session.stop)
        request=dict(first=FIRST.isoformat(),last=LAST.isoformat(),sources=sorted(SOURCES),limit=1)
        comparison_only=mcp_memory.Session(store.db,FIRST.isoformat(),LAST.isoformat(),sorted(SOURCES),
            zone=ZONE,project=pid,history=True,text=True,comparison=True,unlocked=lambda:True)
        self.addCleanup(comparison_only.stop)
        with self.assertRaises(mcp_memory.Denied):
            comparison_only.run("get_project_open_items",request)
        def walk(query):
            rows=[]
            for _ in range(100):
                page=session.run("get_project_open_items",query)
                self.assertEqual(page["counts"],result.counts)
                rows.extend(page["records"])
                if page["next_cursor"] is None:break
                query=dict(query,cursor=page["next_cursor"])
            else:self.fail("open-items pagination did not terminate")
            self.assertEqual(len(rows),page["count"])
            return rows
        rows=walk(request)
        self.assertEqual(len(rows),len(result.rows))
        full=[]
        for row in rows:
            raw=session.run("get_source",{"ref":row["ref"]})
            full.extend((row,raw))
            for ref in raw.get("source_refs",()):
                full.append(session.run("get_source",{"ref":ref["ref"]}))
            if row["category"]=="open_item":
                for change in walk(dict(request,item_ref=row["ref"])):
                    full.append(change)
                    source=session.run("get_source",{"ref":change["ref"]})
                    full.append(source)
                    for ref in source.get("source_refs",()):
                        full.append(session.run("get_source",{"ref":ref["ref"]}))
        for word in (OTHER,PRIVATE,FUTURE,BILL):
            self.assertNotIn(word,json.dumps(full,ensure_ascii=False))
        self.assertTrue(any("本周新增" in json.dumps(x,ensure_ascii=False) for x in rows))
        first=session.run("get_project_open_items",request)
        cursor=first["next_cursor"]
        self.assertIsNotNone(cursor)
        oldref=first["records"][0]["ref"]
        active[0]=False
        with self.assertRaises(mcp_memory.Denied):session.run("get_source",{"ref":oldref})
        active[0]=True
        with self.assertRaises(mcp_memory.Denied):session.run("get_project_open_items",dict(request,cursor=cursor))
        if official:self.official_sdk(store,pid)

    def official_sdk(self,store,pid):
        """Use actual local pipe + official client; packaged EXE when selected."""
        import mcp_broker
        s=mcp_memory.Session(store.db,FIRST.isoformat(),LAST.isoformat(),sorted(SOURCES),
            zone=ZONE,project=pid,history=True,text=True,comparison=True,open_items=True,
            open_items_body=True,unlocked=lambda:True)
        broker=mcp_broker.Broker(s)
        program=r"""
import asyncio,json,os,sys
from mcp_broker import api
api()
from mcp import Client,StdioServerParameters
name,first,last=sys.argv[1:]
env={"LIFETRACE_MCP_TOKEN":os.environ["LIFETRACE_MCP_TOKEN"]}
if "PYTHONPATH" in os.environ:env["PYTHONPATH"]=os.environ["PYTHONPATH"]
exe=os.environ.get("LIFETRACE_MCP_TEST_EXE")
params=StdioServerParameters(command=exe or sys.executable,args=[name] if exe else ["mcp_bridge.py",name],env=env)
async def main():
    async with Client(params,mode="legacy") as client:
        names={x.name for x in (await client.list_tools()).tools}
        assert "get_project_open_items" in names,names
        req={"first":first,"last":last,"sources":["local","phone","notes","audio"],"limit":1}
        async def walk(query):
            records=[]
            for _ in range(100):
                result=await client.call_tool("get_project_open_items",query)
                assert not result.is_error,result
                payload=result.structured_content
                assert payload["counts"]["end_open"]==2,payload
                assert payload["counts"]["carried_open"]==1 and payload["counts"]["new_open"]==1,payload
                records.extend(payload["records"])
                cursor=payload["next_cursor"]
                if not cursor:break
                query=dict(query,cursor=cursor)
            else:raise AssertionError("cursor did not terminate")
            assert len(records)==payload["count"]
            return records
        async def sources(row):
            result=await client.call_tool("get_source",{"ref":row["ref"]})
            assert not result.is_error,result
            data=result.structured_content
            full=[row,data]
            for ref in data.get("source_refs",[]):
                original=await client.call_tool("get_source",{"ref":ref["ref"]})
                assert not original.is_error,original
                full.append(original.structured_content)
            return full
        rows=await walk(req)
        full=[]
        for row in rows:
            full+=await sources(row)
            if row["category"]=="open_item":
                for v in await walk(dict(req,item_ref=row["ref"])):
                    full+=await sources(v)
        assert rows and all(x not in json.dumps(full,ensure_ascii=False) for x in
            ("V24_Q_ONLY","V24_PRIVATE_AFTER_CUTOFF","V24_FUTURE_TITLE","V24_BILL_UNAUTHORIZED"))
        denied=await client.call_tool("get_project_open_items",dict(req,sources=["bill"]))
        assert denied.is_error or denied.structured_content is None
        print("V24_SHARED_SDK_OK")
asyncio.run(main())
"""
        env=dict(os.environ,LIFETRACE_MCP_TOKEN=broker.token,PYTHONIOENCODING="utf-8")
        proc=subprocess.Popen([sys.executable,"-c",program,broker.name,FIRST.isoformat(),LAST.isoformat()],
             env=env,stdout=subprocess.PIPE,stderr=subprocess.PIPE)
        try:
            until=time.monotonic()+90
            while proc.poll() is None and time.monotonic()<until:
                broker.pump();time.sleep(.005)
            if proc.poll() is None:proc.kill()
            out,err=proc.communicate(timeout=10)
            self.assertEqual(proc.returncode,0,err.decode(errors="replace"))
            self.assertIn(b"V24_SHARED_SDK_OK",out)
        finally:
            if proc.poll() is None:proc.kill()
            broker.stop()

    def restore(self,target,directory,point,password,identity,*,expect=True):
        before=target.db.serialize()
        plan=backup_points.rehearse(target,directory,point,password,expected=identity).preview
        self.assertEqual(before,target.db.serialize())
        self.assertEqual(plan.ready,expect)
        if not expect:return None
        return backup_points.restore(target,directory,point,password,expected=identity,confirmed=plan)

    def test_cross_year_daily_cue_open_items_and_backup_comparison(self):
        import backup_compare,cue_search
        s,core,pid,qid,scope,a,q,ref_a,ref_q,row_a,row_q,private,events=self.setup_fixture()
        self.require_search(s,pid,ref_a,row_a)
        self.require_search(s,qid,ref_q,row_q)
        details=self.open_items(s,scope,pid)
        self.check_open_items_mcp(s,scope,pid,details,official=True)
        # Two candidates are different recordings, never collapse same words.
        all_hits=cue_search.search(s.db,core.media,cue_search.Scope(LOW,HIGH,text_allowed=True),QUOTE)
        self.assertEqual({h.ref.key for h in all_hits.hits},{ref_a.key,ref_q.key})
        self.assertNotIn("V24_UNCHECKED",repr(all_hits.hits))
        self.assertFalse(cue_search.search(s.db,core.media,cue_search.Scope(LOW,HIGH),QUOTE).hits)
        self.assertIsNone(cue_search.locate(s.db,core.media,cue_search.Scope(LOW,HIGH,project=pid),ref_a,relation=row_a))
        self.assertIsNone(cue_search.locate(s.db,core.media,cue_search.Scope(LOW,HIGH,project=pid,text_allowed=True),
                                           ref_q,relation=row_q))
        temp=TemporaryDirectory();self.addCleanup(temp.cleanup)
        root=Path(temp.name);identity=backup_points.identify(root)
        pw1,pw2="synthetic-v24-first","synthetic-v24-second"
        def point(password):
            return backup_points.create(s,root,password,expected=identity,
                include_audio=True,memory_options=OPTIONS)
        p1=point(pw1)
        before_bytes=(root/p1.name).read_bytes()
        self.assertTrue(relations.disassociate(s,pid,ref_a))
        self.assertIsNone(cue_search.locate(s.db,core.media,cue_search.Scope(LOW,HIGH,project=pid,text_allowed=True),
                                           ref_a,relation=row_a))
        self.assertTrue(relations.associate(s,pid,ref_a))
        row_b=tuple(s.db.execute("SELECT * FROM project_segment_relations WHERE project=?",(pid,)).fetchone())
        self.assertNotEqual(row_a[0],row_b[0])
        self.assertTrue(relations.retired(s.db,row_a[0]))
        p2=point(pw2);p3=point(pw2)
        # Only the disposable S3 test file is damaged. S1 & S2 stay intact.
        with (root/p3.name).open("r+b") as f:
            f.seek(-1,os.SEEK_END);b=f.read(1);f.seek(-1,os.SEEK_END);f.write(bytes([b[0]^1]))
        saved=s.db.serialize();orig2=(root/p2.name).read_bytes()
        from cryptography.exceptions import InvalidTag
        damaged=next(x for x in backup_points.list_points(root,expected=identity) if x.id==p3.id)
        with self.assertRaises((ValueError,OSError,InvalidTag)):
            backup_compare.compare(root,p1,pw1,root,damaged,pw2,left_expected=identity,right_expected=identity)
        diff=backup_compare.compare(root,p1,pw1,root,p2,pw2,left_expected=identity,right_expected=identity)
        self.assertEqual(diff.risk.right_retires_left,1)
        self.assertEqual(diff.risk.right_new,1)
        self.assertEqual(saved,s.db.serialize())
        self.assertEqual((root/p1.name).read_bytes(),before_bytes)
        self.assertEqual((root/p2.name).read_bytes(),orig2)
        target=self.library();fork=self.library();fresh=self.library()
        self.assertGreater(self.restore(target,root,p1,pw1,identity),0)
        self.assertGreater(self.restore(fork,root,p1,pw1,identity),0)
        native_a=tuple(fork.db.execute("SELECT * FROM project_segment_relations WHERE project=?",(pid,)).fetchone())
        fork_ref=audio.SegmentRef((native_a[1],),native_a[2],native_a[3],native_a[4],native_a[5])
        self.assertTrue(relations.disassociate(fork,pid,fork_ref))
        self.assertTrue(relations.associate(fork,pid,fork_ref))
        local=tuple(fork.db.execute("SELECT * FROM project_segment_relations WHERE project=?",(pid,)).fetchone())
        self.assertNotIn(local[0],(row_a[0],row_b[0]))
        self.restore(fork,root,p2,pw2,identity,expect=False)
        self.assertEqual(tuple(fork.db.execute("SELECT * FROM project_segment_relations WHERE project=?",(pid,)).fetchone()),local)
        # An actual confirmed restore must roll back encrypted disk and
        # in-memory relation changes as one transaction when persistence fails.
        pending=backup_points.rehearse(target,root,p2,pw2,expected=identity).preview
        self.assertTrue(pending.ready)
        original=(target.db.serialize(),target.path.read_bytes())
        with patch.object(target,"flush",side_effect=OSError("synthetic integrated failure")):
            with self.assertRaises(OSError):
                backup_points.restore(target,root,p2,pw2,expected=identity,confirmed=pending)
        self.assertEqual((target.db.serialize(),target.path.read_bytes()),original)
        self.assertFalse(relations.retired(target.db,row_a[0]))
        self.assertGreater(self.restore(target,root,p2,pw2,identity),0)
        self.assertEqual(self.restore(target,root,p1,pw1,identity),0)
        self.assertEqual(self.restore(target,root,p2,pw2,identity),0)
        self.assertGreater(self.restore(fresh,root,p2,pw2,identity),0)
        for old in (target,fresh):
            path=old.path.parent
            old.db.close()
            dest=Vault(path)
            self.addCleanup(dest.db.close)
            self.assertFalse(dest.get("sync_devices",{}))
            self.assertEqual(dest.db.execute("SELECT count(*) FROM hub_events WHERE kind='phone'").fetchone()[0],3)
            self.assertEqual(dest.db.execute("SELECT count(*) FROM hub_events WHERE kind='health'").fetchone()[0],0)
            self.assertTrue(relations.retired(dest.db,row_a[0]))
            self.assertIsNone(relations.current_origin(dest.db,row_a))
            # Restored native approved transcript revision may differ from the
            # source whole-transcript revision; map only explicit relation ID.
            b=tuple(dest.db.execute("SELECT * FROM project_segment_relations WHERE project=?",(pid,)).fetchone())
            self.assertEqual(b[0],row_b[0])
            native=audio.SegmentRef((b[1],),b[2],b[3],b[4],b[5])
            self.require_search(dest,pid,native,b)
            details=self.open_items(dest,scope,pid)
            self.check_open_items_mcp(dest,scope,pid,details)
            self.assertEqual(tasks.load(dest.db,private.uid).task.draft.title,PRIVATE)
            self.assertNotEqual(tasks.load(dest.db,private.uid).task.draft.segment_origin[0],b[0])
            self.assertEqual(hashlib.sha256(SyncCore(dest).media.read(a.digest)).hexdigest(),a.digest)
        self.assertEqual(saved,s.db.serialize())

if __name__=="__main__":
    unittest.main(verbosity=2)
