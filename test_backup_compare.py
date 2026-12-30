"""Read-only history comparison: independent points, exact IDs and actual Qt entry."""
from contextlib import closing
from datetime import date
from pathlib import Path
from tempfile import TemporaryDirectory
from time import monotonic, sleep
from unittest import TestCase
from unittest.mock import patch
import os
import shutil

from PySide6.QtWidgets import QApplication

import archive_page as archive
import audio_segments as audio
import backup_compare as compare
import backup_points as points
import memory_migration as memory_index
import project_relations as relations
import test_retirement_migration as fixtures
from activity import Store
from media_sync import Media
from vault import Vault

OTHER_PASSWORD = "independent-synthetic-second"
PASSWORD = fixtures.PASSWORD


class Comparisons(TestCase):
    def setUp(self):
        tmp = TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.root = Path(tmp.name)
        self.first = self.root / "disk A"
        self.second = self.root / "disk B"
        self.first.mkdir()
        self.second.mkdir()
        self.a = points.identify(self.first)
        self.b = points.identify(self.second)
        self.source = Store(":memory:")
        self.addCleanup(self.source.db.close)

    def notes(self, **rows):
        with self.source.db as db:
            db.execute("DELETE FROM notes")
            db.executemany("INSERT INTO notes VALUES (?,?,?,?,?)",
                           ((key, date.today().isoformat(), "10:00", "private synthetic title", value)
                            for key, value in rows.items()))

    def three(self):
        self.notes(a="first", b="stable")
        p = points.create(self.source, self.first, PASSWORD, expected=self.a)
        self.notes(a="revised", b="stable", c="created")
        q = points.create(self.source, self.second, OTHER_PASSWORD, expected=self.b)
        self.notes(a="revised", c="revised", d="created")
        r = points.create(self.source, self.first, PASSWORD, expected=self.a)
        return [(self.first, p, PASSWORD, self.a),
                (self.second, q, OTHER_PASSWORD, self.b),
                (self.first, r, PASSWORD, self.a)]

    @staticmethod
    def run_pair(left, right, guard=None):
        return compare.compare(*left[:3], *right[:3], left_expected=left[3], right_expected=right[3], guard=guard)

    def test_every_pair_both_directions_as_of_and_cross_directory(self):
        records = self.three()
        # No call to archive.merge, no current-store access, and no output text.
        disk = {d/p.name:(d/p.name).read_bytes() for d,p,_,_ in records}
        before = self.source.db.serialize()
        with patch("archive_page.merge", side_effect=AssertionError("must not merge")):
            for (i,j), metrics in { (0,1):(0,1,1,1), (0,2):(1,2,0,1), (1,2):(1,1,1,1) }.items():
                for l,r,expect in ((i,j,metrics),(j,i,(metrics[1],metrics[0],*metrics[2:]))):
                    with self.subTest(left=l,right=r):
                        result = self.run_pair(records[l], records[r])
                        self.assertEqual((result.left.timestamp, result.right.timestamp),
                                         (records[l][1].timestamp, records[r][1].timestamp))
                        row = next(r for r in result.rows if r.category == "notes")
                        self.assertEqual((row.left_only, row.right_only, row.same, row.changed), expect)
                        self.assertEqual(row.incomparable, 0)
                        self.assertIsNone(result.risk.right_retires_left)
                        self.assertNotIn("private synthetic title", repr(result))
                        self.assertNotIn(PASSWORD, repr(result))
        self.assertEqual(self.source.db.serialize(),before)
        self.assertEqual({x:x.read_bytes() for x in disk},disk)

    def test_corruption_wrong_password_renamed_legacy_and_stale_replacement(self):
        l,r,d = self.three()
        bad = self.root / "damaged copy"
        bad.mkdir()
        ident = points.identify(bad)
        damaged = bad / d[1].name
        shutil.copy2(d[0]/d[1].name,damaged)
        damaged.write_bytes(b"broken")
        x = points.list_points(bad,expected=ident)[0]
        with self.assertRaises(Exception):
            self.run_pair(l,(bad,x,PASSWORD,ident))
        self.assertEqual((d[0]/d[1].name).stat().st_size,d[1].bytes)
        with self.assertRaises(Exception):
            self.run_pair(l,(*r[:2],PASSWORD,r[3]))
        archive.backup(self.source,bad,PASSWORD)
        # A legacy mirror cannot become a historical point by editing its name.
        renamed = bad/l[1].name
        shutil.copy2(bad/archive.filename(),renamed)
        copied = next(p for p in points.list_points(bad,expected=ident) if p.name == renamed.name)
        with self.assertRaises(Exception):
            self.run_pair((bad,copied,PASSWORD,ident),r)
        self.assertEqual(self.run_pair(l,r).left.id,l[1].id)
        active = r[0]/r[1].name
        same_stamp = active.stat()
        replacement = r[0]/"replacement"
        shutil.copy2(active,replacement)
        os.replace(replacement,active)
        os.utime(active,ns=(same_stamp.st_atime_ns,same_stamp.st_mtime_ns))
        with self.assertRaises(OSError):
            self.run_pair(l,r)

    def test_cancel_and_directory_identity_change_leave_no_mutation(self):
        l,r,_ = self.three()
        before = {(d/p.name):(d/p.name).read_bytes() for d,p,_,_ in (l,r)}
        checks=0
        def stop():
            nonlocal checks
            checks += 1
            if checks == 6:
                raise InterruptedError("synthetic cancel")
        with self.assertRaisesRegex(InterruptedError,"synthetic cancel"):
            self.run_pair(l,r,stop)
        self.assertEqual(checks,6)
        self.assertEqual({x:x.read_bytes() for x in before},before)
        moved = self.root/"detached"
        self.second.rename(moved)
        self.second.mkdir()
        shutil.copy2(moved/r[1].name,self.second/r[1].name)
        with self.assertRaises(OSError):
            self.run_pair(l,r)
        (l[0]/(l[1].name+"-wal")).touch()
        with self.assertRaises(ValueError):
            self.run_pair(l,r)

    @patch("windows.unlocked",return_value=True)
    def test_actual_qt_entry_result_invalidates_and_rehearsal_is_fresh(self,_unlocked):
        app = QApplication.instance() or QApplication([])
        l,r,_ = self.three()
        host = type("Host", (), {"store":self.source})()
        page = archive.ArchivePage(host)
        self.addCleanup(page.close)
        page.resize(900,640)
        page.show()
        page.path.setText(str(self.first))
        page.point_compare()
        dlg = page.point_compare_dialog
        dlg.set_directory(1,str(self.second))
        self.addCleanup(dlg.reject)

        def start():
            for i,p in enumerate((l[1],r[1])):
                idx = next(j for j in range(dlg.choices[i].count()) if dlg.choices[i].itemData(j).id==p.id)
                dlg.choices[i].setCurrentIndex(idx)
            for w,pw in zip(dlg.passwords,(PASSWORD,OTHER_PASSWORD)):
                w.setText(pw)
            dlg.start_button.click()
            self.assertTrue(all(not w.text() and not w.isUndoAvailable() for w in dlg.passwords))

        def wait():
            until=monotonic()+12
            while page.point_comparison_busy() and monotonic()<until:
                app.processEvents()
                sleep(0.01)
            app.processEvents()
            self.assertFalse(page.point_comparison_busy())

        before = self.source.db.serialize()
        start()
        dlg.cancel_button.click()
        wait()
        self.assertIsNone(dlg.result)
        self.assertEqual(dlg.table.rowCount(),0)
        start()
        wait()
        self.assertIsNotNone(dlg.result)
        self.assertIn("完整核验通过",dlg.status.text())
        self.assertIn("左侧",dlg.scope.text())
        self.assertIn("右侧",dlg.scope.text())
        self.assertIn("未知",dlg.risk.text())
        self.assertNotIn("private synthetic title",dlg.scope.text()+dlg.risk.text())
        old = r[0]/r[1].name
        stamp = old.stat()
        os.utime(old,ns=(stamp.st_atime_ns,stamp.st_mtime_ns+1_000_000_000))
        self.assertFalse(dlg.check_result())
        self.assertTrue(all(not w.isEnabled() for w in dlg.use_buttons))
        self.assertEqual(dlg.table.rowCount(),0)
        os.utime(old,ns=(stamp.st_atime_ns,stamp.st_mtime_ns))
        start()
        wait()
        self.assertIsNotNone(dlg.result)
        dlg.use_buttons[1].click()
        self.assertEqual(page.points.currentData().id,r[1].id)
        self.assertFalse(page.secret.text())
        page.point_check()
        self.assertIn("未能核验",page.point_status.text())
        page.secret.setText(OTHER_PASSWORD)
        page.point_check()
        self.assertIn("隔离演练通过",page.point_status.text())
        self.assertEqual(self.source.db.serialize(),before)
        page.point_compare()
        dlg = page.point_compare_dialog
        dlg.set_directory(0,str(self.first))
        start()
        wait()
        self.assertIsNotNone(dlg.result)
        page.lock()
        self.assertFalse(dlg.isVisible())
        self.assertIsNone(dlg.result)
        self.assertTrue(all(not choice.count() for choice in dlg.choices))
        self.assertFalse(page.secret.text())


class RetiredRelationships(TestCase):
    def setUp(self):
        f=self.fixture=fixtures.RetirementMigration()
        self.addCleanup(f.doCleanups)
        f.setUp()

    def compare(self,p,q):
        f=self.fixture
        return compare.compare(f.disk,p,PASSWORD,f.disk,q,PASSWORD,left_expected=f.identity,right_expected=f.identity)

    def test_exact_retirement_and_new_identity_never_rebind_or_mutate(self):
        f=self.fixture
        source, ref, project = f.f.a, f.ref, f.pid
        initial = f.point()
        target = f.vault("plain-destination")
        divergent = f.vault("fork-destination")
        f.apply(target,initial)
        f.apply(divergent,initial)
        self.assertTrue(relations.disassociate(source,project,ref))
        self.assertTrue(relations.associate(source,project,ref))
        new = source.db.execute("SELECT id FROM project_segment_relations").fetchone()[0]
        self.assertNotEqual(new,f.origin[0])
        latest = f.point()
        origin_audio = Media(source).clip(f.f.digest)
        watched = [initial, latest]
        files = {p:(f.disk/p.name).read_bytes() for p in watched}
        clip = origin_audio.read_bytes()
        original = source.db.serialize(), target.db.serialize(), divergent.db.serialize()
        diff = self.compare(initial,latest)
        self.assertEqual((diff.risk.left_retires_right,diff.risk.right_retires_left),(0,1))
        self.assertEqual((diff.risk.left_new,diff.risk.right_new),(0,1))
        self.assertEqual((diff.risk.left_missing_dependencies,diff.risk.right_missing_dependencies),(0,0))
        self.assertEqual((source.db.serialize(),target.db.serialize(),divergent.db.serialize()),original)
        self.assertEqual({p:(f.disk/p.name).read_bytes() for p in watched},files)
        self.assertEqual(origin_audio.read_bytes(),clip)
        plan = f.plan(target,latest)
        self.assertTrue(plan.ready)
        protected = target.path.read_bytes()
        with patch.object(target,"flush",side_effect=OSError("synthetic failure")):
            with self.assertRaises(OSError):
                points.restore(target,f.disk,latest,PASSWORD,expected=f.identity,confirmed=plan)
        self.assertEqual(target.path.read_bytes(),protected)
        self.assertEqual(target.db.serialize(),original[1])
        with closing(Vault(target.path.parent).db) as reopened:
            self.assertFalse(relations.retired(reopened,f.origin[0]))
        self.assertGreater(f.apply(target,latest)[0],0)
        self.assertEqual(f.apply(target,initial)[0],0)
        self.assertEqual(f.apply(target,latest)[0],0)
        foreign_ref=f.active_ref(divergent.db)
        self.assertTrue(relations.disassociate(divergent,project,foreign_ref))
        self.assertTrue(relations.associate(divergent,project,foreign_ref))
        conflict=f.plan(divergent,latest)
        self.assertFalse(conflict.ready)
        before=divergent.db.serialize()
        with self.assertRaises(ValueError):
            points.restore(divergent,f.disk,latest,PASSWORD,expected=f.identity,confirmed=conflict)
        self.assertEqual(divergent.db.serialize(),before)

    def test_missing_component_is_incomparable_and_dependencies_visible(self):
        f=self.fixture
        bare=f.point(options=frozenset(),media=False)
        v1=f.point(options=frozenset({"tasks","projects"}),media=False)
        partial=f.point(options=frozenset({"segment_projects"}),media=False)
        full=f.point()
        different=self.compare(bare,full)
        audio_row=next(r for r in different.rows if r.category=="media_links")
        self.assertEqual((audio_row.scope,audio_row.right_only,audio_row.incomparable),("right",0,1))
        self.assertIsNone(different.risk.right_new)
        self.assertIsNone(different.risk.left_markers)
        old_new=self.compare(v1,full)
        self.assertEqual(next(r for r in old_new.rows if r.category==memory_index.PROJECTS).scope,"both")
        self.assertIsNone(old_new.risk.left_new)
        both=self.compare(partial,full)
        self.assertEqual((both.risk.left_missing_dependencies,both.risk.right_missing_dependencies),(1,0))
        region=next(r for r in both.rows if r.category==memory_index.SEGMENT_PROJECTS)
        self.assertEqual(region.same,1)
