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

    def damage_in_place(self, item):
        path=item[0]/item[1].name
        saved=path.read_bytes()
        before=path.stat()
        with path.open("r+b") as stream:
            stream.write(b"BAD SYNTHETIC...")
        os.utime(path,ns=(before.st_atime_ns,before.st_mtime_ns))
        after=path.stat()
        self.assertEqual((before.st_ino,before.st_size,before.st_mtime_ns),
                         (after.st_ino,after.st_size,after.st_mtime_ns))
        def repair():
            with path.open("r+b") as stream:
                stream.write(saved)
            os.utime(path,ns=(before.st_atime_ns,before.st_mtime_ns))
        return repair

    def assert_damage_during_compare(self, *, expect_lease=False):
        original=archive._inspect_point
        for index in (0,1):
            with self.subTest(index=index):
                l,r,_=self.three()
                # _selected resolves the directory. CI may supply a different
                # spelling of the same path (e.g. a short Windows temp path).
                # Exercise that difference deterministically on every run.
                aliased=r[0]/".."/r[0].name
                requested=aliased/r[1].name
                self.assertNotEqual(requested,r[0]/r[1].name)
                self.assertEqual(requested.resolve(),(r[0]/r[1].name).resolve())
                repairs,attempts,denied=[],[],[]
                target=(l,r)[index]
                target_path=target[0]/target[1].name
                intact=target_path.read_bytes()
                native=all(compare._change_token(compare.selected_path(item[0],item[1],item[3]))
                           is not None for item in (l,r))
                if expect_lease:
                    self.assertFalse(native)
                def damaged(*args,**kwargs):
                    data=original(*args,**kwargs)
                    # The successful authenticated point name is stable across
                    # spelling/normalization of paths; never skip the mutation.
                    if args[2]==r[1].name:
                        self.assertEqual(args[0].resolve(),requested.resolve())
                        self.assertNotEqual(args[0],requested)
                        attempts.append(args[2])
                        if native:
                            repairs.append(self.damage_in_place(target))
                        else:
                            # Prove the write open itself is denied, not some
                            # unrelated failure while reading/writing/statting.
                            try:
                                with target_path.open("r+b"):
                                    pass
                            except OSError:
                                denied.append(True)
                                raise
                            self.fail("fallback permitted a concurrent write handle")
                    return data
                try:
                    with patch("archive_page._inspect_point",side_effect=damaged):
                        with self.assertRaises((OSError,ValueError)):
                            self.run_pair(l,(aliased,*r[1:]))
                    self.assertEqual(attempts,[r[1].name],"authenticated mutation must run exactly once")
                    self.assertEqual(len(repairs)+len(denied),1)
                    if native:
                        self.assertEqual(denied,[],"native test must actually corrupt the file")
                        self.assertEqual(len(repairs),1)
                        self.assertNotEqual(target_path.read_bytes(),intact)
                    else:
                        self.assertEqual(denied,[True],"fallback must deny concurrent write")
                        self.assertEqual(repairs,[])
                        self.assertEqual(target_path.read_bytes(),intact)
                finally:
                    for repair in repairs:
                        repair()
                self.assertEqual(target_path.read_bytes(),intact)

    def test_original_size_and_mtime_damage_during_compare_both_sides(self):
        self.assert_damage_during_compare()

    @patch("windows.unlocked",return_value=True)
    def test_original_size_and_mtime_damage_clears_comparison_and_blocks_handoff(self,_unlocked):
        app=QApplication.instance() or QApplication([])
        l,r,_=self.three()
        host=type("Host",(),{"store":self.source})()
        page=archive.ArchivePage(host)
        self.addCleanup(page.close)
        page.path.setText(str(self.first))
        for index,action in ((0,False),(1,False),(0,True),(1,True)):
            with self.subTest(index=index,action=action):
                page.point_compare()
                dlg=page.point_compare_dialog
                self.addCleanup(dlg.reject)
                dlg.set_directory(1,str(r[0]))
                for box,secret,(_,p,password,_) in zip(dlg.choices,dlg.passwords,(l,r)):
                    box.setCurrentIndex(next(j for j in range(box.count()) if box.itemData(j).id==p.id))
                    secret.setText(password)
                dlg.start_button.click()
                until=monotonic()+30
                while page.point_comparison_busy() and monotonic()<until:
                    app.processEvents()
                    sleep(.01)
                app.processEvents()
                self.assertIsNotNone(dlg.result,dlg.status.text())
                self.assertTrue(dlg.check_result())
                repair=self.damage_in_place((l,r)[index])
                try:
                    if action:
                        # Even choosing the intact side must reject a stale pair.
                        with patch.object(page,"point_select_for_rehearsal") as select:
                            dlg.use_side(1-index)
                            select.assert_not_called()
                    else:
                        self.assertFalse(dlg.check_result())
                    self.assertIsNone(dlg.result)
                    self.assertEqual(dlg.table.rowCount(),0)
                    self.assertFalse(any(b.isEnabled() for b in dlg.use_buttons))
                finally:
                    repair()
                    dlg.reject()

    def test_non_ntfs_or_remote_volume_cannot_supply_reliable_change_token(self):
        from unittest.mock import Mock
        op,close,get,volume,drive,fs,Basic,FileId=compare._windows_api()
        opened=Mock(return_value=42)
        closed=Mock()
        get=Mock()
        def volume_name(path,buf,length):
            buf.value="X:\\"
            return True
        def fs_name(handle,_,a,b,c,d,buf,length):
            buf.value="exFAT"
            return True
        for dtype in (4,3):
            with self.subTest(dtype=dtype),patch("backup_compare._windows_api",return_value=(
                    opened,closed,get,volume_name,lambda _:dtype,fs_name,Basic,FileId)):
                self.assertIsNone(compare._change_token(self.first/"synthetic"))
        # Remote rejected before opening; local exFAT rejected before sampling
        # a potentially nonzero but unreliable FileBasicInfo.ChangeTime.
        opened.assert_called_once()
        closed.assert_called_once_with(42)
        get.assert_not_called()

    @patch("backup_compare._change_token",return_value=None)
    def test_hash_fallback_rejects_mid_compare(self,_):
        self.assert_damage_during_compare(expect_lease=True)

    @patch("backup_compare._change_token",return_value=None)
    def test_fallback_read_leases_pin_both_points_and_fail_closed(self,_):
        l,r,_=self.three()
        fingerprint=compare._fingerprint
        denied=[]
        def attempt(args,guard):
            # While hashing the right file, even the left path is held
            # without sharing write/delete. This covers the exact sequential
            # digest race that a final metadata check cannot see.
            if args[1].id==r[1].id:
                path=l[0]/l[1].name
                with self.assertRaises(OSError):
                    with path.open("r+b") as stream:
                        stream.write(b"bad synthetic")
                denied.append(True)
            return fingerprint(args,guard)
        before=l[0]/l[1].name
        intact=before.read_bytes()
        with patch("backup_compare._fingerprint",side_effect=attempt):
            result=self.run_pair(l,r)
        self.assertTrue(result.needs_recheck)
        self.assertEqual(len(denied),2)
        self.assertEqual(before.read_bytes(),intact)
        # A writer holding the file prevents acquiring the read lease.
        with before.open("r+b"):
            with self.assertRaises(OSError):
                self.run_pair(l,r)
        # All temporary handles were released on both success and refusal.
        self.damage_in_place(l)()
        self.assertEqual(before.read_bytes(),intact)

    @patch("windows.unlocked",return_value=True)
    @patch("backup_compare._change_token",return_value=None)
    def test_async_hash_fallback_monitor_handoff_and_late_close(self,_,_unlocked):
        from threading import Event, get_ident
        app=QApplication.instance() or QApplication([])
        l,r,_=self.three()
        page=archive.ArchivePage(type("Host",(),{"store":self.source})())
        self.addCleanup(page.close)
        page.path.setText(str(l[0]))
        main_thread=get_ident()

        def wait():
            until=monotonic()+30
            while page.point_comparison_busy() and monotonic()<until:
                app.processEvents()
                sleep(.01)
            app.processEvents()
            self.assertFalse(page.point_comparison_busy())

        def start():
            page.point_compare()
            dlg=page.point_compare_dialog
            self.addCleanup(dlg.reject)
            dlg.set_directory(0,str(l[0]))
            dlg.set_directory(1,str(r[0]))
            for choice,secret,(_,p,password,_) in zip(dlg.choices,dlg.passwords,(l,r)):
                choice.setCurrentIndex(next(j for j in range(choice.count()) if choice.itemData(j).id==p.id))
                secret.setText(password)
            dlg.start_button.click()
            wait()
            self.assertIsNotNone(dlg.result,dlg.status.text())
            self.assertTrue(dlg.result.needs_recheck)
            self.assertTrue(all(seal.digest for seal in dlg.result.seals))
            self.assertIn("最近一次核验快照",dlg.status.text())
            self.assertTrue(all(button.isEnabled() for button in dlg.use_buttons))
            return dlg

        def assert_pending(dlg):
            self.assertTrue(page.point_comparison_busy())
            self.assertEqual(dlg.table.rowCount(),0)
            self.assertFalse(any(button.isEnabled() for button in dlg.use_buttons))
            self.assertNotIn("完整核验通过",dlg.status.text())

        def assert_invalid(dlg):
            self.assertIsNone(dlg.result)
            self.assertEqual(dlg.table.rowCount(),0)
            self.assertFalse(any(button.isEnabled() for button in dlg.use_buttons))

        # Real async monitor starts an off-GUI full-file check and may publish
        # the same snapshot only after both files pass.
        dlg=start()
        fingerprint=compare._fingerprint
        worker_threads=[]
        def traced(*args):
            worker_threads.append(get_ident())
            return fingerprint(*args)
        with patch("backup_compare._fingerprint",side_effect=traced):
            self.assertFalse(dlg.check_result())
            assert_pending(dlg)
            wait()
        self.assertEqual(len(worker_threads),2)
        self.assertTrue(all(t!=main_thread for t in worker_threads))
        self.assertIsNotNone(dlg.result)
        self.assertTrue(all(button.isEnabled() for button in dlg.use_buttons))

        # Same-size/mtime corruption while idle is caught by monitor recheck.
        repair=self.damage_in_place(r)
        try:
            # Exercise the actual Qt timer without manually triggering the
            # monitor callback. Wait until the stale snapshot is cleared.
            dlg.monitor.setInterval(30)
            until=monotonic()+10
            while dlg.result is not None and monotonic()<until:
                app.processEvents()
                sleep(.01)
            wait()
            assert_invalid(dlg)
        finally:
            repair()
            dlg.reject()

        # A click cannot select the untouched right file if its left peer is stale.
        dlg=start()
        repair=self.damage_in_place(l)
        try:
            with patch.object(page,"point_select_for_rehearsal") as select:
                dlg.use_side(1)
                assert_pending(dlg)
                wait()
                select.assert_not_called()
            assert_invalid(dlg)
        finally:
            repair()
            dlg.reject()

        # A late successful check must never republish old rows after cancel,
        # lock or close, even if the worker has already verified the bytes.
        for action in ("cancel","lock","close"):
            with self.subTest(action=action):
                dlg=start()
                started,release=Event(),Event()
                validate=compare.validate
                def late(*args,**kwargs):
                    validate(*args,**kwargs)
                    if kwargs.get("deep",False):
                        started.set()
                        self.assertTrue(release.wait(10))
                try:
                    with patch("backup_compare.validate",side_effect=late):
                        dlg.use_side(1)
                        self.assertTrue(started.wait(10))
                        assert_pending(dlg)
                        if action=="cancel":
                            dlg.cancel_comparison()
                        elif action=="lock":
                            page.lock()
                        else:
                            dlg.reject()
                        release.set()
                        wait()
                    assert_invalid(dlg)
                    # Late action worker must release both leases after any
                    # invalidated generation (also when closing or locking).
                    self.damage_in_place(l)()
                    self.damage_in_place(r)()
                finally:
                    release.set()
                    dlg.reject()

        # The successful path rechecks both files on the worker at click time,
        # and enters the existing fresh-password rehearsal (not restore).
        dlg=start()
        worker_threads.clear()
        selected=page.point_select_for_rehearsal
        held=[]
        def guarded_select(*args,**kwargs):
            for item in (l,r):
                with self.assertRaises(OSError):
                    with (item[0]/item[1].name).open("r+b") as stream:
                        stream.write(b"bad synthetic")
                held.append(True)
            return selected(*args,**kwargs)
        with patch("backup_compare._fingerprint",side_effect=traced),patch.object(page,"point_select_for_rehearsal",side_effect=guarded_select):
            dlg.use_side(1)
            assert_pending(dlg)
            wait()
        self.assertEqual(held,[True,True])
        self.assertEqual(len(worker_threads),2)
        self.assertTrue(all(t!=main_thread for t in worker_threads))
        self.assertEqual(page.points.currentData().id,r[1].id)
        self.assertFalse(page.secret.text())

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
