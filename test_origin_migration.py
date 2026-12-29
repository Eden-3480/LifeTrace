"""Synthetic exact task-origin roundtrip and blocked-origin regression."""
from contextlib import closing
import unittest
import archive_page as archive
import audio_segments as audio
import backup_points as points
import memory_tasks as tasks
import project_relations as relations
import test_memory_migration_v22 as fixtures
PASSWORD=fixtures.PASSWORD
from vault import Vault

FULL=frozenset({"tasks","projects","segments","segment_projects"})
A_TEXT="待办：D-QA-A-ONLY"
B_TEXT="待办：D-QA-B-ONLY"


class OriginMigration(unittest.TestCase):
    def setUp(self):
        f=self.fixture=fixtures.PortableRecording()
        self.addCleanup(f.doCleanups)
        f.setUp()
        fixtures.seed(f.a)
        self.disk=f.root/"points"
        self.disk.mkdir()
        self.identity=points.identify(self.disk)
        self.src=audio.source(f.a.db,(f.uid,))
        doc=audio.get(f.a.db,self.src)
        cues=(audio.Segment(0,500,A_TEXT,True),audio.Segment(600,1000,B_TEXT,True),
              audio.Segment(1300,1800,"不得迁移未校对",False))
        doc=audio.save(f.a,self.src,cues,expected=doc.revision)
        self.refs=[audio.confirmed_ref(f.a.db,self.src,c.start_ms,c.end_ms) for c in cues[:2]]
        self.projects=[p[0] for p in relations.choices(f.a.db)]
        self.assertEqual(len(self.projects),2)
        self.task=[]
        self.origins=[]
        for project,cue,ref in zip(self.projects,cues,self.refs):
            self.assertTrue(relations.associate(f.a,project,ref))
            row=tuple(f.a.db.execute("SELECT * FROM project_segment_relations WHERE project=?",(project,)).fetchone())
            task,created=tasks.create_report_task(f.a,fixtures.reference(f.a,f.uid,"audio"),cue.text,segment_origin=row)
            self.assertTrue(created)
            task=tasks.transition(f.a,task.uid,1,"done")
            self.task.append(task)
            self.origins.append(row)
        self.assertNotEqual(self.origins[0][0],self.origins[1][0])
        self.assertNotEqual(self.origins[0][6],self.origins[1][6])

    def vault(self,name):
        root=self.fixture.root/name
        root.mkdir()
        v=Vault(root)
        self.addCleanup(v.db.close)
        return v

    def create(self,options=FULL,media=True,store=None):
        return points.create(store or self.fixture.a,self.disk,PASSWORD,expected=self.identity,
                             include_audio=media,memory_options=options)

    def restore(self,target,point):
        before=target.db.serialize()
        plan=points.rehearse(target,self.disk,point,PASSWORD,expected=self.identity).preview
        self.assertEqual(before,target.db.serialize())
        self.assertTrue(plan.ready)
        count=points.restore(target,self.disk,point,PASSWORD,expected=self.identity,confirmed=plan)
        return count,plan

    def assert_task(self,db,index,blocked):
        task=tasks.load(db,self.task[index].uid).task
        self.assertTrue(task)
        self.assertEqual(task.state,"done")
        self.assertEqual(task.draft.segment_blocked,blocked)
        if blocked:
            self.assertTrue(all(ref.blocked for ref in task.draft.refs))
        origin=task.draft.segment_origin
        self.assertEqual(origin[:3],self.origins[index][:3])
        self.assertEqual(origin[4:],self.origins[index][4:])
        history=tasks.history(db,task.uid)
        self.assertEqual(len(history),2)
        self.assertTrue(all((x.draft.segment_origin,x.draft.segment_blocked)==(origin,blocked) for x in history))
        if not blocked:
            self.assertEqual(relations.current_origin(db,origin),origin)
            self.assertEqual(relations.read_origin(db,origin).text,[A_TEXT,B_TEXT][index])
            self.assertNotEqual(origin[3],self.origins[index][3])
        return task

    def test_full_independent_point_reopen_replay_and_distinct_origins(self):
        p=self.create()
        target=self.vault("full")
        self.assertGreater(self.restore(target,p)[0],0)
        a=self.assert_task(target.db,0,False)
        b=self.assert_task(target.db,1,False)
        self.assertNotEqual(a.draft.segment_origin,b.draft.segment_origin)
        self.assertEqual(self.restore(target,p)[0],0)
        with closing(Vault(target.path.parent).db) as reopened:
            self.assert_task(reopened,0,False)
            self.assert_task(reopened,1,False)
        tasks.transition(target,a.uid,2,"open")
        before=target.path.read_bytes()
        plan=points.rehearse(target,self.disk,p,PASSWORD,expected=self.identity).preview
        self.assertFalse(plan.ready)
        self.assertGreater(plan.protected_notes,0)
        self.assertEqual(target.path.read_bytes(),before)

    def test_missing_each_dependency_and_old_memory_v1_name(self):
        cases=(({"tasks"},False),(FULL,False),
               (FULL-{"projects"},True),(FULL-{"segments"},True),
               (FULL-{"segment_projects"},True))
        for i,(options,media) in enumerate(cases):
            with self.subTest(options=options,media=media):
                point=self.create(options,media)
                target=self.vault(f"partial-{i}")
                changed,plan=self.restore(target,point)
                self.assertGreater(changed,0)
                self.assertGreaterEqual(plan.memory_unavailable,2)
                self.assert_task(target.db,0,True)
                self.assert_task(target.db,1,True)
                self.assertEqual(self.restore(target,point)[0],0)
        self.assertEqual(archive.filename(memory_options={"tasks"}),"LifeTrace-Memory-v1.lta")
        archive.backup(self.fixture.a,self.disk,PASSWORD,memory_options={"tasks"})
        target=self.vault("legacy-v1")
        plan=archive.preview(target,self.disk,PASSWORD,memory_options={"tasks"})
        archive.backup(target,self.disk,PASSWORD,restore=True,memory_options={"tasks"},confirmed=plan)
        self.assert_task(target.db,0,True)

    def test_target_only_relation_and_full_later_never_unblock(self):
        dependency=self.create(FULL-{"tasks"},True)
        partial=self.create({"tasks"},False)
        full=self.create()
        target=self.vault("target-only")
        self.restore(target,dependency)
        self.assertTrue(relations._exists(target.db))
        self.restore(target,partial)
        a=self.assert_task(target.db,0,True)
        self.assertIsNotNone(relations.current_origin(target.db,a.draft.segment_origin))
        self.assertEqual(self.restore(target,full)[0],0)
        self.assert_task(target.db,0,True)
        replay=self.create(FULL,True,store=target)
        third=self.vault("reexport")
        self.restore(third,replay)
        self.assert_task(third.db,0,True)
        self.assert_task(third.db,1,True)

    def test_partial_selection_from_same_authenticated_v2_archive(self):
        # Unlike a separately created partial point, all origin dependencies
        # are physically present here but can be explicitly left unselected.
        archive.backup(self.fixture.a,self.disk,PASSWORD,include_audio=True,memory_options=FULL)
        for i,options in enumerate((FULL-{"projects"},FULL-{"segments"},FULL-{"tasks"})):
            with self.subTest(options=options):
                target=self.vault(f"selected-{i}")
                plan=archive.preview(target,self.disk,PASSWORD,True,memory_options=options)
                self.assertTrue(plan.ready)
                archive.backup(target,self.disk,PASSWORD,restore=True,include_audio=True,
                               memory_options=options,confirmed=plan)
                if "tasks" in options:
                    self.assert_task(target.db,0,True)
                else:
                    self.assertIsNone(tasks.load(target.db,self.task[0].uid).task)
                all_plan=archive.preview(target,self.disk,PASSWORD,True,memory_options=FULL)
                self.assertTrue(all_plan.ready)
                archive.backup(target,self.disk,PASSWORD,restore=True,include_audio=True,
                               memory_options=FULL,confirmed=all_plan)
                self.assert_task(target.db,0,"tasks" in options)
                self.assertEqual(archive.backup(target,self.disk,PASSWORD,restore=True,include_audio=True,
                                               memory_options=FULL)[0],0)

    def test_revoke_reconfirm_cannot_rebind_prior_task(self):
        f=self.fixture
        self.assertTrue(relations.disassociate(f.a,self.projects[0],self.refs[0]))
        self.assertTrue(relations.associate(f.a,self.projects[0],self.refs[0]))
        p=self.create()
        target=self.vault("revoked")
        self.assertGreater(self.restore(target,p)[0],0)
        self.assert_task(target.db,0,True)
        self.assert_task(target.db,1,False)
        self.assertEqual(self.restore(target,p)[0],0)

    def test_existing_native_and_portable_compare_are_idempotent(self):
        p=self.create()
        f=self.fixture
        plan=points.rehearse(f.a,self.disk,p,PASSWORD,expected=self.identity).preview
        self.assertTrue(plan.ready)
        self.assertEqual(points.restore(f.a,self.disk,p,PASSWORD,expected=self.identity,confirmed=plan),0)
        for i in range(2):
            self.assertEqual(tasks.load(f.a.db,self.task[i].uid).task.draft.segment_origin,self.origins[i])
