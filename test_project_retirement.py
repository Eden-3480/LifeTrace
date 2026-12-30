"""Retired relation IDs cannot be resurrected by an older independent backup point."""
from contextlib import closing
from datetime import timedelta,timezone
from pathlib import Path
from tempfile import TemporaryDirectory
import json,os,subprocess,sys,time,unittest
from unittest.mock import patch

import audio_segments as audio
import backup_points as points
import entity_trends as trend
import mcp_memory,mcp_broker
import memory_tasks as tasks
import project_relations as relations
import project_review as service
import test_memory_migration_v22 as fixtures
from activity import Store
from vault import Vault

PRIVATE='QA_PRIVATE_EDIT_RETIRED_AFTER_POINT'
A_TEXT='待办：QA_A_REAUTHORIZED_CUE'
B_TEXT='待办：QA_B_OTHER_CUE'
FULL=frozenset({'tasks','projects','segments','segment_projects'})


class Retirement(unittest.TestCase):
    def setUp(self):
        self.f=fixtures.PortableRecording();self.f.setUp();self.addCleanup(self.f.doCleanups)
        self.v=self.f.a;self.db=self.v.db
        fixtures.seed(self.v)
        self.src=audio.source(self.db,(self.f.uid,))
        self.cues=(audio.Segment(0,500,A_TEXT,True),audio.Segment(600,1000,B_TEXT,True))
        self.doc=audio.save(self.v,self.src,self.cues,expected=audio.get(self.db,self.src).revision)
        self.refs=[audio.confirmed_ref(self.db,self.src,c.start_ms,c.end_ms) for c in self.cues]
        self.A,self.B=(p[0] for p in relations.choices(self.db))
        for p,ref in zip((self.A,self.B),self.refs):self.assertTrue(relations.associate(self.v,p,ref))
        self.origins=[self.origin(p) for p in (self.A,self.B)]
        monday=fixtures.TODAY-timedelta(days=fixtures.TODAY.weekday())
        self.scope=trend.Scope(monday,monday+timedelta(days=13),frozenset({'notes','audio'}),timezone(timedelta(hours=8)))
        self.disk=self.f.root/'retirement-points';self.disk.mkdir();self.identity=points.identify(self.disk)

    def origin(self,p):return tuple(self.db.execute(f'SELECT * FROM {relations.TABLE} WHERE project=?',(p,)).fetchone())
    def task(self,p,ref):
        r=service.compare(self.db,self.scope,p,history=True,text=True)
        candidate=next(x for x in r.rows if x.category=='suggestion' and x.segment_origin and x.segment_origin[4]==ref.start_ms)
        t,created=service.confirm_suggestion(self.v,self.scope,p,candidate,history=True,text=True,comparison=True,expected=r.version)
        self.assertTrue(created);return t
    def ids(self):return {r[0] for r in relations.retire_rows(self.db,include_inferred=False)}

    def test_delete_triggers_and_new_identity_never_reuse(self):
        a,b=self.origins
        self.assertTrue(relations.disassociate(self.v,self.A,self.refs[0]));self.assertIn(a[0],self.ids())
        self.assertEqual(relations.classify_row(self.db,a),'retired')
        with self.db:
            with self.assertRaises(ValueError):relations.restore_row(self.db,a)
        self.assertTrue(relations.associate(self.v,self.A,self.refs[0]));new=self.origin(self.A);self.assertNotEqual(new[0],a[0])
        # Removing the final ordinary anchor must retire all its segment IDs.
        with self.db:self.db.execute(f'DELETE FROM {trend.TABLE} WHERE entity_id=?',(self.B,))
        self.assertIn(b[0],self.ids());self.assertIsNone(relations.current_origin(self.db,b))
        # Transcript same-interval text edit retires the old checked relationship.
        edited=(audio.Segment(0,500,'edited cue',True),self.cues[1]);doc=audio.save(self.v,self.src,edited,expected=self.doc.revision)
        self.assertIn(new[0],self.ids())
        ref=audio.confirmed_ref(self.db,self.src,0,500);self.assertTrue(relations.associate(self.v,self.A,ref));again=self.origin(self.A)
        # Original deletion cascades through the transcript trigger to a persistent ID.
        with self.db:self.db.execute('DELETE FROM hub_events WHERE uid=?',self.src.key)
        self.assertIn(again[0],self.ids());self.assertIsNone(relations.current_origin(self.db,again))
        self.assertEqual(len(self.ids()),4)
        self.v.flush()
        with closing(Vault(self.v.path.parent).db) as reopened:
            self.assertEqual({r[0] for r in relations.retire_rows(reopened,include_inferred=False)},self.ids())
            self.assertEqual(relations.classify_row(reopened,again),"retired")

    def test_failed_flush_compensates_relations_and_retirement_atomically(self):
        old,b=self.origins
        relations.disassociate(self.v,self.A,self.refs[0]);relations.associate(self.v,self.A,self.refs[0]);a=self.origin(self.A)
        before=self.ids();self.assertEqual(before,{old[0]})
        with patch.object(self.v,'flush',side_effect=OSError('synthetic failed flush')):
            with self.assertRaises(OSError):relations.disassociate(self.v,self.A,self.refs[0])
        self.assertEqual(self.ids(),before)
        self.assertEqual(relations.current_origin(self.db,a),a);self.assertEqual(relations.current_origin(self.db,b),b)
        with patch.object(self.v,'flush',side_effect=OSError('synthetic failed flush')):
            with self.assertRaises(OSError):audio.save(self.v,self.src,(audio.Segment(0,500,'changed',True),self.cues[1]),expected=self.doc.revision)
        self.assertEqual(self.ids(),before)
        self.assertEqual(relations.current_origin(self.db,a),a);self.assertEqual(relations.current_origin(self.db,b),b)
        # The same actual edit succeeds now and retires both associations; a
        # reopen must not regain either reference.
        audio.save(self.v,self.src,(audio.Segment(0,500,"changed",True),self.cues[1]),expected=self.doc.revision)
        self.assertEqual(self.ids(),{old[0],a[0],b[0]})
        with closing(Vault(self.v.path.parent).db) as reopened:
            self.assertEqual({r[0] for r in relations.retire_rows(reopened,include_inferred=False)},self.ids())
            self.assertIsNone(relations.current_origin(reopened,a))

    def test_legacy_orphan_detected_and_open_backfills_before_task_pruning(self):
        origin=self.origins[0];t=self.task(self.A,self.refs[0])
        # Reproduce schema and deletion used by 573b97c before this fix. Only
        # synthetic data is altered; this is not a downgrade of a real vault.
        with self.db:
            for name in (relations.DELETE_MARKER,relations.INSERT_GUARD,relations.UPDATE_GUARD):self.db.execute(f'DROP TRIGGER {name}')
            self.db.execute(f'DROP TABLE {relations.RETIRED}')
            self.db.execute(f'DELETE FROM {relations.TABLE} WHERE id=?',(origin[0],))
        self.assertTrue(relations.retired(self.db,origin[0]))
        self.assertEqual(relations.retire_rows(self.db,include_inferred=False),())
        self.assertIn((origin[0],),relations.retire_rows(self.db))
        self.assertEqual(relations.classify_row(self.db,origin),'retired')
        self.v.flush()
        v=Vault(self.v.path.parent);self.addCleanup(v.db.close)
        self.assertIn((origin[0],),relations.retire_rows(v.db,include_inferred=False))
        with v.db:v.db.execute('DELETE FROM notes WHERE id=?',(t.uid,))
        self.assertTrue(relations.retired(v.db,origin[0]))
        self.assertEqual(relations.classify_row(v.db,origin),'retired')
        v.flush()
        with closing(Vault(v.path.parent).db) as reopened:self.assertTrue(relations.retired(reopened,origin[0]))

    def test_opaque_import_empty_then_active_retirement_monotone(self):
        a,b=self.origins
        empty=Store(':memory:');self.addCleanup(empty.db.close)
        with empty.db:
            empty.db.execute('BEGIN')
            self.assertTrue(relations.retire_row(empty.db,(a[0],)))
            self.assertFalse(relations.retire_row(empty.db,(a[0],)))
        self.assertFalse(relations._exists(empty.db));self.assertTrue(relations.retired(empty.db,a[0]))
        t=self.task(self.A,self.refs[0])
        with self.db:
            self.db.execute('BEGIN')
            self.assertTrue(relations.retire_row(self.db,(a[0],)))
        self.assertEqual(relations.current_origin(self.db,b),b)
        self.assertIsNotNone(tasks.load(self.db,t.uid).task)
        self.assertEqual(relations.classify_row(self.db,a),'retired')
        self.assertTrue(relations.associate(self.v,self.A,self.refs[0]));self.assertNotEqual(self.origin(self.A)[0],a[0]);self.assertIn(a[0],self.ids())

    @unittest.skipUnless(sys.platform=='win32','Windows pipe and encrypted independent point')
    def test_official_sdk_replay_old_point_and_fresh_authorization_isolation(self):
        old=self.origins[0]
        # Unrelated note creates a genuine merge operation during replay rather
        # than merely asserting that a dry-run could not restore the relation.
        with self.db:self.db.execute('INSERT INTO notes VALUES(?,?,?,?,?)',('replay-ordinary',fixtures.DAY,'12:00','unrelated synthetic snapshot','recover me'))
        self.v.flush()
        point=points.create(self.v,self.disk,fixtures.PASSWORD,expected=self.identity,include_audio=True,memory_options=FULL-{'tasks'})
        t=self.task(self.A,self.refs[0])
        old_session=mcp_memory.Session(self.db,self.scope.first.isoformat(),self.scope.last.isoformat(),sorted(self.scope.sources),zone=self.scope.zone,project=self.A,comparison=True,history=True,text=True,unlocked=lambda:True)
        request=dict(first=self.scope.first.isoformat(),last=self.scope.last.isoformat(),sources=sorted(self.scope.sources),limit=1)
        prior=old_session.run("get_project_comparison",request);self.assertTrue(prior["next_cursor"])
        all_before=old_session.run("get_project_comparison",dict(request,limit=20))
        previous_ref=next(r["ref"] for r in all_before["records"] if r["category"]=="task")
        relations.disassociate(self.v,self.A,self.refs[0])
        edited=tasks.revise(self.v,t.uid,t.revision,tasks.Draft(PRIVATE,PRIVATE,refs=t.draft.refs))
        with self.db:self.db.execute('DELETE FROM notes WHERE id=?',('replay-ordinary',))
        self.v.flush()
        before=self.db.serialize()
        plan=points.rehearse(self.v,self.disk,point,fixtures.PASSWORD,expected=self.identity).preview
        self.assertEqual(before,self.db.serialize());self.assertTrue(plan.ready);self.assertGreaterEqual(plan.memory_unavailable,1)
        self.assertGreater(points.restore(self.v,self.disk,point,fixtures.PASSWORD,expected=self.identity,confirmed=plan),0)
        self.assertTrue(relations.retired(self.db,old[0]));self.assertIsNone(relations.current_origin(self.db,old))
        self.assertEqual(tasks.load(self.db,edited.uid).task.draft.detail,PRIVATE)
        with self.assertRaisesRegex(mcp_memory.Denied,"CURSOR_EXPIRED"):
            old_session.run("get_project_comparison",dict(request,cursor=prior["next_cursor"]))
        with self.assertRaisesRegex(mcp_memory.Denied,"STALE_SOURCE"):
            old_session.run("get_source",{"ref":previous_ref})
        self.assertEqual(self.db.execute('SELECT count(*) FROM notes WHERE id=?',('replay-ordinary',)).fetchone()[0],1)
        # Explicit new relation/new task is allowed, but no old task/revision is
        # rebound. Fresh A and B SDK sessions must both stay within their scope.
        self.assertTrue(relations.associate(self.v,self.A,self.refs[0]));new=self.task(self.A,self.refs[0]);self.assertNotEqual(new.uid,t.uid)
        with closing(Vault(self.v.path.parent).db) as db:
            self.assertTrue(relations.retired(db,old[0]));self.assertEqual(tasks.load(db,t.uid).task.draft.detail,PRIVATE)
            self._sdk_check(db,self.A,A_TEXT,B_TEXT,True)
            self._sdk_check(db,self.B,B_TEXT,A_TEXT,False)

    def _sdk_check(self,db,project,required,forbidden,expect_task):
        active=[True]
        session=mcp_memory.Session(db,self.scope.first.isoformat(),self.scope.last.isoformat(),sorted(self.scope.sources),zone=self.scope.zone,project=project,comparison=True,history=True,text=True,unlocked=lambda:active[0])
        broker=mcp_broker.Broker(session)
        code=r'''
import asyncio,json,os,sys
from pathlib import Path
from mcp_broker import api
api()
from mcp import Client,StdioServerParameters
name,folder,first,last,required,forbidden,private,expect_task=sys.argv[1:]
exe=os.environ.get('LIFETRACE_MCP_TEST_EXE')
params=StdioServerParameters(command=exe or sys.executable,args=[name] if exe else ['mcp_bridge.py',name],env={'LIFETRACE_MCP_TOKEN':os.environ['LIFETRACE_MCP_TOKEN'],**({'PYTHONPATH':os.environ['PYTHONPATH']} if 'PYTHONPATH' in os.environ else {})})
async def run():
 async with Client(params,mode='legacy') as c:
  assert 'get_project_comparison' in {t.name for t in (await c.list_tools()).tools}
  args={'first':first,'last':last,'sources':['notes','audio'],'limit':2}
  rows=[];cursor=None;seen=set()
  while True:
   result=(await c.call_tool('get_project_comparison',dict(args,cursor=cursor))).structured_content
   assert result
   raw=json.dumps(result,ensure_ascii=False);assert private not in raw and forbidden not in raw
   rows.extend(result['records']);cursor=result['next_cursor']
   if not cursor:break
   assert cursor not in seen;seen.add(cursor)
  assert required in json.dumps(rows,ensure_ascii=False)
  task_rows=[r for r in rows if r['category']=='task' and required in r['title']]
  assert bool(task_rows)==(expect_task=='1')
  for row in rows:
   r=(await c.call_tool('get_source',{'ref':row['ref']})).structured_content
   assert r and private not in json.dumps(r,ensure_ascii=False) and forbidden not in json.dumps(r,ensure_ascii=False)
   for source in r.get('source_refs',[]):
    x=(await c.call_tool('get_source',{'ref':source['ref']})).structured_content
    assert x and private not in json.dumps(x,ensure_ascii=False) and forbidden not in json.dumps(x,ensure_ascii=False)
  (Path(folder)/'ready').touch()
  for i in range(1000):
   if (Path(folder)/'locked').exists():break
   await asyncio.sleep(.02)
  assert (await c.call_tool('get_source',{'ref':rows[0]['ref']})).is_error
  print('RETIREMENT_ISOLATION_OK')
asyncio.run(run())
'''
        try:
            with TemporaryDirectory() as folder:
                p=subprocess.Popen([sys.executable,'-c',code,broker.name,folder,self.scope.first.isoformat(),self.scope.last.isoformat(),required,forbidden,PRIVATE,'1' if expect_task else '0'],env=dict(os.environ,LIFETRACE_MCP_TOKEN=broker.token,PYTHONIOENCODING='utf-8'),stdout=subprocess.PIPE,stderr=subprocess.PIPE)
                try:
                    start=time.monotonic()
                    while p.poll() is None and time.monotonic()-start<35:
                        if (Path(folder)/'ready').exists() and active[0]:active[0]=False;(Path(folder)/'locked').touch()
                        broker.pump();time.sleep(.005)
                    if p.poll() is None:p.kill()
                    out,err=p.communicate(timeout=10);self.assertEqual(p.returncode,0,err.decode(errors='replace'));self.assertIn(b'RETIREMENT_ISOLATION_OK',out)
                finally:
                    if p.poll() is None:p.kill()
        finally:broker.stop()
