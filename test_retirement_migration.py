"""Independent historical archives never resurrect a retired segment relation."""
from contextlib import closing
import unittest

import archive_page as archive
import audio_segments as audio
import backup_points as points
import memory_migration as migration
import memory_tasks as tasks
import project_relations as relations
from media_sync import Media
import test_memory_migration_v22 as fixtures
from vault import Vault

PASSWORD=fixtures.PASSWORD
ALL=frozenset({"tasks","projects","segments","segment_projects"})


class RetirementMigration(unittest.TestCase):
    def setUp(self):
        f=self.f=fixtures.PortableRecording()
        self.addCleanup(f.doCleanups)
        f.setUp()
        fixtures.seed(f.a)
        src=audio.source(f.a.db,(f.uid,))
        self.ref=audio.confirmed_ref(f.a.db,src,0,1000)
        self.pid=relations.choices(f.a.db)[0][0]
        self.assertTrue(relations.associate(f.a,self.pid,self.ref))
        self.origin=tuple(f.a.db.execute("SELECT * FROM project_segment_relations WHERE project=?",(self.pid,)).fetchone())
        self.disk=f.root/"points"
        self.disk.mkdir()
        self.identity=points.identify(self.disk)

    def vault(self,name):
        root=self.f.root/name
        root.mkdir()
        v=Vault(root)
        self.addCleanup(v.db.close)
        return v

    def point(self,options=ALL,media=True,store=None):
        return points.create(store or self.f.a,self.disk,PASSWORD,expected=self.identity,
                             include_audio=media,memory_options=options)

    def plan(self,store,p):
        before=store.db.serialize()
        cipher=store.path.read_bytes()
        plan=points.rehearse(store,self.disk,p,PASSWORD,expected=self.identity).preview
        self.assertEqual(store.db.serialize(),before)
        self.assertEqual(store.path.read_bytes(),cipher)
        return plan

    def apply(self,store,p):
        plan=self.plan(store,p)
        self.assertTrue(plan.ready)
        changed=points.restore(store,self.disk,p,PASSWORD,expected=self.identity,confirmed=plan)
        return changed,plan

    def active_ref(self,db):
        src=audio.source(db,(self.f.uid,))
        return audio.confirmed_ref(db,src,0,1000)

    def test_prior_point_without_any_task_does_not_reactivate_old_id(self):
        origin=self.origin
        for i,options in enumerate((ALL,ALL-{"tasks"})):
            with self.subTest(options=options):
                p=self.point(options)
                v=self.vault(f"source-target-{i}")
                self.assertGreater(self.apply(v,p)[0],0)
                self.assertEqual(self.apply(v,p)[0],0)
                # Fresh cross-device migration remains valid despite approved-only SHA.
                ref=self.active_ref(v.db)
                self.assertEqual(relations.associations(v.db,ref),(self.pid,))
                self.assertTrue(relations.disassociate(v,self.pid,ref))
                self.assertTrue(relations.retired(v.db,origin[0]))
                plan=self.plan(v,p)
                self.assertTrue(plan.ready)
                self.assertGreaterEqual(plan.memory_unavailable,1)
                self.assertEqual(dict(plan.memory_counts)[migration.LABELS[migration.RETIRED_SKIP]],1)
                self.assertEqual(self.apply(v,p)[0],0)
                self.assertEqual(relations.associations(v.db,ref),())
                # A deliberate new confirmation is allowed, but has a new ID.
                self.assertTrue(relations.associate(v,self.pid,ref))
                new=tuple(v.db.execute("SELECT * FROM project_segment_relations").fetchone())
                self.assertNotEqual(new[0],origin[0])
                self.assertEqual(self.apply(v,p)[0],0)
                with closing(Vault(v.path.parent).db) as reopened:
                    self.assertTrue(relations.retired(reopened,origin[0]))
                    self.assertEqual(tuple(reopened.execute("SELECT * FROM project_segment_relations").fetchone()),new)
                    self.assertIsNone(relations.native_origin(reopened,origin))

    def test_tombstone_migrates_only_with_explicit_component_and_wins(self):
        p=self.point()
        v=self.vault("target-active")
        self.apply(v,p)
        ref=self.active_ref(v.db)
        self.assertTrue(relations.associations(v.db,ref))
        self.assertTrue(relations.disassociate(self.f.a,self.pid,self.ref))
        source=self.f.a
        self.assertNotIn((migration.RETIREMENTS,self.origin[0]),
                         archive.snapshot(source.db,memory_options={"tasks"}))
        selected=archive.snapshot(source.db,memory_options={"segment_projects"})
        self.assertEqual(selected[(migration.RETIREMENTS,self.origin[0])],(self.origin[0],))
        # This explicitly selected opaque tombstone can travel without any raw
        # clip, transcript or project index. It should retire only identical ID.
        retirement=self.point({"segment_projects"},False)
        plan=self.plan(v,retirement)
        self.assertEqual(dict(plan.memory_counts)[migration.LABELS[migration.RETIRE_ACTIVE]],1)
        self.assertGreater(self.apply(v,retirement)[0],0)
        self.assertTrue(relations.retired(v.db,self.origin[0]))
        self.assertFalse(relations.associations(v.db,ref))
        self.assertEqual(Media(v).read(self.f.digest),self.f.raw)
        self.assertEqual(self.apply(v,retirement)[0],0)
        self.assertEqual(self.apply(v,p)[0],0)
        self.assertTrue(relations.associate(v,self.pid,ref))
        fresh=tuple(v.db.execute("SELECT * FROM project_segment_relations").fetchone())
        self.assertNotEqual(fresh[0],self.origin[0])
        self.assertEqual(self.apply(v,retirement)[0],0)
        self.assertEqual(tuple(v.db.execute("SELECT * FROM project_segment_relations").fetchone()),fresh)

    def test_tombstone_outlives_retention_original_and_replays_after_transfer(self):
        p=self.point()
        with self.f.a.db:
            self.f.a.db.execute("DELETE FROM hub_events WHERE uid=?",(self.f.uid,))
        self.assertTrue(relations.retired(self.f.a.db,self.origin[0]))
        self.assertFalse(self.f.a.db.execute("SELECT 1 FROM media_links WHERE uid=?",(self.f.uid,)).fetchone())
        # No original or source dependency remains; event retention must not
        # purge the opaque retired ID or enable a past point to recreate it.
        retirement=self.point({"segment_projects"},False)
        target=self.vault("empty-target")
        self.assertGreater(self.apply(target,retirement)[0],0)
        self.assertTrue(relations.retired(target.db,self.origin[0]))
        self.assertEqual(self.apply(target,retirement)[0],0)
        self.assertGreater(self.apply(target,p)[0],0)
        self.assertTrue(relations.retired(target.db,self.origin[0]))
        self.assertFalse(relations.associations(target.db,self.active_ref(target.db)))
        self.assertEqual(self.apply(target,p)[0],0)

    def test_tombstone_restore_rolls_back_with_target_write_failure(self):
        from unittest.mock import patch
        p=self.point()
        target=self.vault("rollback-target")
        self.apply(target,p)
        ref=self.active_ref(target.db)
        self.assertTrue(relations.disassociate(self.f.a,self.pid,self.ref))
        retirement=self.point({"segment_projects"},False)
        preview=self.plan(target,retirement)
        before=target.db.serialize()
        cipher=target.path.read_bytes()
        with patch.object(target,"flush",side_effect=OSError("synthetic target write failure")):
            with self.assertRaises(OSError):
                points.restore(target,self.disk,retirement,PASSWORD,expected=self.identity,confirmed=preview)
        self.assertEqual(target.db.serialize(),before)
        self.assertEqual(target.path.read_bytes(),cipher)
        self.assertFalse(relations.retired(target.db,self.origin[0]))
        self.assertEqual(relations.associations(target.db,ref),(self.pid,))
        self.assertGreater(self.apply(target,retirement)[0],0)
        self.assertTrue(relations.retired(target.db,self.origin[0]))

    def test_first_retirement_write_failure_to_empty_vault_retries(self):
        from unittest.mock import patch
        self.assertTrue(relations.disassociate(self.f.a,self.pid,self.ref))
        p=self.point({"segment_projects"},False)
        target=self.vault("empty-fault")
        plan=self.plan(target,p)
        before=target.db.serialize()
        cipher=target.path.read_bytes()
        with patch.object(target,"flush",side_effect=OSError("synthetic first write failure")):
            with self.assertRaises(OSError):
                points.restore(target,self.disk,p,PASSWORD,expected=self.identity,confirmed=plan)
        self.assertEqual(target.db.serialize(),before)
        self.assertEqual(target.path.read_bytes(),cipher)
        self.assertEqual(relations.retire_rows(target.db,include_inferred=False),())
        self.assertGreater(self.apply(target,p)[0],0)
        self.assertTrue(relations.retired(target.db,self.origin[0]))

    def test_legacy_orphan_fallback_preview_readonly_and_materializes(self):
        f=self.f
        p=self.point(ALL-{"tasks"})
        task,created=tasks.create_report_task(f.a,fixtures.reference(f.a,f.uid,"audio"),
                                              "已校对的合成句",segment_origin=self.origin)
        self.assertTrue(created)
        self.assertTrue(relations.disassociate(f.a,self.pid,self.ref))
        # Model a live pre-fix DB which had neither retirement table contents
        # nor upgrade marker. The still-unblocked old bound task proves its ID.
        with f.a.db:
            f.a.db.execute(f"DELETE FROM {relations.RETIRED} WHERE id=?",(self.origin[0],))
        f.a.flush()
        self.assertEqual(relations.retire_rows(f.a.db,include_inferred=False),())
        self.assertTrue(relations.retired(f.a.db,self.origin[0]))
        plan=self.plan(f.a,p)
        self.assertGreaterEqual(plan.memory_unavailable,1)
        self.assertEqual(relations.retire_rows(f.a.db,include_inferred=False),())
        self.assertGreater(self.apply(f.a,p)[0],0)
        self.assertIn((self.origin[0],),relations.retire_rows(f.a.db,include_inferred=False))
        self.assertIsNone(relations.native_origin(f.a.db,self.origin))
        self.assertEqual(tasks.load(f.a.db,task.uid).task,task)
        self.assertEqual(self.apply(f.a,p)[0],0)

    def test_incremental_memory_v2_selective_replay_and_retirement(self):
        f=self.f
        options=ALL-{"tasks"}
        archive.backup(f.a,self.disk,PASSWORD,include_audio=True,memory_options=options)
        target=self.vault("incremental-target")
        archive.backup(target,self.disk,PASSWORD,restore=True,include_audio=True,memory_options=options)
        task,created=tasks.create_report_task(f.a,fixtures.reference(f.a,f.uid,"audio"),
                                              "已校对的合成句",segment_origin=self.origin)
        self.assertTrue(created)
        self.assertTrue(relations.disassociate(f.a,self.pid,self.ref))
        private=tasks.revise(f.a,task.uid,task.revision,tasks.Draft("private synthetic revision",refs=task.draft.refs))
        cipher=f.a.path.read_bytes()
        for choice in (options,{"segment_projects"}):
            plan=archive.preview(f.a,self.disk,PASSWORD,True,memory_options=choice)
            self.assertTrue(plan.ready)
            self.assertEqual(dict(plan.memory_counts)[migration.LABELS[migration.RETIRED_SKIP]],1)
            self.assertEqual(f.a.path.read_bytes(),cipher)
            self.assertEqual(archive.backup(f.a,self.disk,PASSWORD,restore=True,include_audio=True,
                                           memory_options=choice,confirmed=plan)[0],0)
            self.assertIsNone(relations.native_origin(f.a.db,self.origin))
            self.assertEqual(tasks.load(f.a.db,task.uid).task,private)
        # An independently written, explicit revocation-only V2 extension
        # (ordinary latest snapshot, not a historical point) retires old IDs.
        archive.backup(f.a,self.disk,PASSWORD,memory_options={"segment_projects"})
        plan=archive.preview(target,self.disk,PASSWORD,memory_options={"segment_projects"})
        self.assertEqual(dict(plan.memory_counts)[migration.LABELS[migration.RETIRE_ACTIVE]],1)
        archive.backup(target,self.disk,PASSWORD,restore=True,memory_options={"segment_projects"},confirmed=plan)
        self.assertTrue(relations.retired(target.db,self.origin[0]))
        self.assertEqual(archive.backup(target,self.disk,PASSWORD,restore=True,include_audio=True,
                                       memory_options=options)[0],0)
        self.assertFalse(relations.associations(target.db,self.active_ref(target.db)))

    def test_point_after_task_creation_before_revocation_preserves_private_edit(self):
        f=self.f
        task,created=tasks.create_report_task(f.a,fixtures.reference(f.a,f.uid,"audio"),
                                              "已校对的合成句",segment_origin=self.origin)
        self.assertTrue(created)
        p=self.point()
        self.assertTrue(relations.disassociate(f.a,self.pid,self.ref))
        private=tasks.revise(f.a,task.uid,task.revision,tasks.Draft("private updated title",refs=task.draft.refs))
        plan=self.plan(f.a,p)
        self.assertFalse(plan.ready)
        self.assertGreater(plan.protected_notes,0)
        with self.assertRaises(ValueError):
            points.restore(f.a,self.disk,p,PASSWORD,expected=self.identity,confirmed=plan)
        with closing(Vault(f.a.path.parent).db) as reopened:
            self.assertTrue(relations.retired(reopened,self.origin[0]))
            self.assertIsNone(relations.native_origin(reopened,self.origin))
            self.assertEqual(tasks.load(reopened,task.uid).task,private)

    def test_replacement_is_atomic_and_does_not_rebind_target_private_task(self):
        from unittest.mock import patch
        first=self.point()
        target=self.vault("replacement")
        self.apply(target,first)
        old=tuple(target.db.execute("SELECT * FROM project_segment_relations").fetchone())
        task,created=tasks.create_report_task(target,fixtures.reference(target,self.f.uid,"audio"),
                                              "已校对的合成句",segment_origin=old)
        self.assertTrue(created)
        private=tasks.revise(target,task.uid,task.revision,
                             tasks.Draft("private target update",refs=task.draft.refs))
        history=tasks.history(target.db,task.uid)
        self.assertTrue(relations.disassociate(self.f.a,self.pid,self.ref))
        self.assertTrue(relations.associate(self.f.a,self.pid,self.ref))
        replacement=self.f.a.db.execute("SELECT id FROM project_segment_relations").fetchone()[0]
        self.assertNotEqual(replacement,old[0])
        latest=self.point()
        plan=self.plan(target,latest)
        self.assertTrue(plan.ready)
        self.assertEqual(plan.conflicts,0)
        self.assertEqual(dict(plan.memory_counts)[migration.LABELS[migration.RETIRE_ACTIVE]],1)
        before=target.db.serialize()
        cipher=target.path.read_bytes()
        with patch.object(target,"flush",side_effect=OSError("synthetic replacement write failure")):
            with self.assertRaisesRegex(OSError,"synthetic replacement write failure"):
                points.restore(target,self.disk,latest,PASSWORD,expected=self.identity,confirmed=plan)
        self.assertEqual(target.db.serialize(),before)
        self.assertEqual(target.path.read_bytes(),cipher)
        self.assertFalse(relations.retired(target.db,old[0]))
        self.assertIsNotNone(relations.read_origin(target.db,old))
        self.assertGreater(self.apply(target,latest)[0],0)
        self.assertEqual(self.apply(target,latest)[0],0)
        self.assertEqual(self.apply(target,first)[0],0)
        with closing(Vault(target.path.parent).db) as db:
            self.assertTrue(relations.retired(db,old[0]))
            self.assertIsNone(relations.read_origin(db,old))
            new=tuple(db.execute("SELECT * FROM project_segment_relations").fetchone())
            self.assertEqual(new,(replacement,*old[1:]))
            self.assertIsNotNone(relations.read_origin(db,new))
            self.assertEqual(tasks.load(db,task.uid).task,private)
            self.assertEqual(tasks.history(db,task.uid),history)
        self.assertEqual(Media(target).read(self.f.digest),self.f.raw)

    def test_retired_task_origin_with_unchecked_cue_keeps_portable_identity(self):
        from unittest.mock import patch
        from dataclasses import replace
        f=self.f
        # The fixture deliberately has an unapproved second cue, so its native
        # transcript version differs from the portable approved-only version.
        task,created=tasks.create_report_task(f.a,fixtures.reference(f.a,f.uid,"audio"),
                                              "已校对的合成句",segment_origin=self.origin)
        self.assertTrue(created)
        private=tasks.revise(f.a,task.uid,task.revision,
                             tasks.Draft("private synthetic title",refs=task.draft.refs))
        original_history=tasks.history(f.a.db,private.uid)
        first=self.point()
        target=self.vault("retired-origin-with-unchecked")
        self.apply(target,first)
        before=tasks.load(target.db,private.uid).task
        portable=before.draft.segment_origin
        self.assertNotEqual(portable[3],self.origin[3])
        self.assertEqual(portable[:3]+portable[4:],self.origin[:3]+self.origin[4:])
        self.assertTrue(relations.disassociate(f.a,self.pid,self.ref))
        self.assertTrue(relations.associate(f.a,self.pid,self.ref))
        second=self.point()
        plan=self.plan(target,second)
        self.assertTrue(plan.ready)
        self.assertEqual(plan.conflicts,0)
        # Same private body/history can be restored atomically, with the old
        # task origin blocked permanently rather than reattached to new relation.
        original=target.db.serialize(),target.path.read_bytes()
        with patch.object(target,"flush",side_effect=OSError("synthetic retirement failure")):
            with self.assertRaises(OSError):
                points.restore(target,self.disk,second,PASSWORD,expected=self.identity,confirmed=plan)
        self.assertEqual((target.db.serialize(),target.path.read_bytes()),original)
        self.assertGreater(self.apply(target,second)[0],0)
        self.assertEqual(self.apply(target,first)[0],0)
        self.assertEqual(self.apply(target,second)[0],0)
        self.assertEqual(tasks.history(f.a.db,private.uid),original_history)
        with closing(Vault(target.path.parent).db) as reopened:
            loaded=tasks.load(reopened,private.uid).task
            self.assertEqual(loaded.draft.title,private.draft.title)
            self.assertEqual(loaded.draft.segment_origin,portable)
            self.assertTrue(loaded.draft.segment_blocked)
            self.assertTrue(all(ref.blocked for ref in loaded.draft.refs))
            self.assertTrue(relations.retired(reopened,portable[0]))
            self.assertIsNone(relations.read_origin(reopened,loaded.draft.segment_origin))
            live=tuple(reopened.execute("SELECT * FROM project_segment_relations").fetchone())
            self.assertNotEqual(live[0],portable[0])
            self.assertIsNotNone(relations.read_origin(reopened,live))
            # A genuine change to any origin identity/interval/version remains
            # a task conflict, even for the now-retired source.
            raw=next(r for r in migration._task_rows(reopened) if r[0]==private.uid)
            for changed in ((*portable[:3],"a"*64,*portable[4:]),
                            ("b"*32,*portable[1:]),
                            (*portable[:4],1,*portable[5:]),
                            (*portable[:-1],"c"*32)):
                other=migration._replace_task_refs(raw,tuple,lambda d:replace(d,segment_origin=changed))
                self.assertFalse(migration._same_task(reopened,raw,other))

    def test_replacement_does_not_ignore_conflicting_same_id(self):
        from types import SimpleNamespace
        from unittest.mock import patch
        target=self.vault("same-id-conflict")
        self.apply(target,self.point())
        second_project=next(id for id,_ in relations.choices(target.db) if id!=self.pid)
        self.assertTrue(relations.associate(target,second_project,self.active_ref(target.db)))
        collision=target.db.execute("SELECT id FROM project_segment_relations WHERE project=?",
                                    (second_project,)).fetchone()[0]
        self.assertTrue(relations.disassociate(self.f.a,self.pid,self.ref))
        with patch.object(relations,"uuid",SimpleNamespace(uuid4=lambda:SimpleNamespace(hex=collision))):
            self.assertTrue(relations.associate(self.f.a,self.pid,self.ref))
        latest=self.point()
        before=target.db.serialize()
        cipher=target.path.read_bytes()
        preview=self.plan(target,latest)
        self.assertFalse(preview.ready)
        self.assertEqual(preview.conflicts,1)
        with self.assertRaises(ValueError):
            points.restore(target,self.disk,latest,PASSWORD,expected=self.identity,confirmed=preview)
        self.assertEqual(target.db.serialize(),before)
        self.assertEqual(target.path.read_bytes(),cipher)
        self.assertFalse(relations.retired(target.db,self.origin[0]))
        self.assertEqual({r[0] for r in target.db.execute("SELECT id FROM project_segment_relations")},
                         {self.origin[0],collision})

    def test_incremental_replacement_requires_selected_unchanged_dependencies(self):
        options=ALL-{"tasks"}
        without_segments=options-{"segments"}
        source=self.f.a
        archive.backup(source,self.disk,PASSWORD,include_audio=True,memory_options=options)
        partial=self.vault("partial-replacement")
        changed=self.vault("changed-transcript")
        full=self.vault("incremental-replacement")
        for target in (partial,changed,full):
            archive.backup(target,self.disk,PASSWORD,restore=True,include_audio=True,memory_options=options)
        changed_src=audio.source(changed.db,(self.f.uid,))
        doc=audio.get(changed.db,changed_src)
        audio.save(changed,changed_src,(audio.Segment(0,1000,"different reviewed text",True),),
                   expected=doc.revision)
        self.assertTrue(relations.disassociate(source,self.pid,self.ref))
        self.assertTrue(relations.associate(source,self.pid,self.ref))
        replacement=source.db.execute("SELECT id FROM project_segment_relations").fetchone()[0]
        archive.backup(source,self.disk,PASSWORD,include_audio=True,memory_options=options)
        confirmed=archive.preview(full,self.disk,PASSWORD,True,memory_options=options)
        self.assertTrue(confirmed.ready)
        self.assertEqual(dict(confirmed.memory_counts)[migration.LABELS[migration.RETIRE_ACTIVE]],1)
        archive.backup(full,self.disk,PASSWORD,restore=True,include_audio=True,
                       memory_options=options,confirmed=confirmed)
        self.assertTrue(relations.retired(full.db,self.origin[0]))
        self.assertEqual(full.db.execute("SELECT id FROM project_segment_relations").fetchone()[0],
                         replacement)
        before=changed.db.serialize()
        cipher=changed.path.read_bytes()
        mismatch=archive.preview(changed,self.disk,PASSWORD,True,memory_options=options)
        self.assertFalse(mismatch.ready)
        self.assertGreater(mismatch.conflicts,0)
        with self.assertRaises(ValueError):
            archive.backup(changed,self.disk,PASSWORD,restore=True,include_audio=True,
                           memory_options=options,confirmed=mismatch)
        self.assertEqual(changed.db.serialize(),before)
        self.assertEqual(changed.path.read_bytes(),cipher)
        self.assertIsNone(changed.db.execute("SELECT id FROM project_segment_relations WHERE id=?",
                                            (replacement,)).fetchone())
        before=partial.db.serialize()
        preview=archive.preview(partial,self.disk,PASSWORD,True,memory_options=without_segments)
        self.assertEqual(partial.db.serialize(),before)
        self.assertTrue(preview.ready)
        self.assertGreaterEqual(preview.memory_unavailable,1)
        self.assertEqual(dict(preview.memory_counts)[migration.LABELS[migration.RETIRE_ACTIVE]],1)
        archive.backup(partial,self.disk,PASSWORD,restore=True,include_audio=True,
                       memory_options=without_segments,confirmed=preview)
        self.assertTrue(relations.retired(partial.db,self.origin[0]))
        self.assertEqual(partial.db.execute("SELECT id FROM project_segment_relations").fetchall(),[])
        preview=archive.preview(partial,self.disk,PASSWORD,True,memory_options=options)
        self.assertTrue(preview.ready)
        archive.backup(partial,self.disk,PASSWORD,restore=True,include_audio=True,
                       memory_options=options,confirmed=preview)
        self.assertEqual(partial.db.execute("SELECT id FROM project_segment_relations").fetchone()[0],
                         replacement)
