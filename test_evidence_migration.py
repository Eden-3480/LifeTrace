"""Encrypted portable references: synthetic stores only."""
from contextlib import closing
from datetime import date, datetime, timedelta
from pathlib import Path
from tempfile import TemporaryDirectory
import sqlite3
import unittest
from unittest.mock import patch

from cryptography.exceptions import InvalidTag
from activity import Store
import archive_page as archive
import cross_review
import event_memory
from event_memory_page import demo
import event_sources
import evidence_migration as evidence
import memory
import review_sources
import hub


class PortableEvidence(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name)
        self.a, self.b = demo(date.today()), Store(":memory:")
        for store in (self.a,self.b):
            self.addCleanup(store.db.close)
        self.key="synthetic-passphrase"
        self.day=date.today()
        self.stamp=datetime.combine(self.day,datetime.min.time())
        events=event_memory.generate(self.a.db,self.day,self.day,event_memory.SOURCES).events
        self.event=event_sources.save(self.a,event_memory.SAVED+"synthetic",event_memory.render_period(events,self.day,self.day),
                                      self.stamp,events)
        anchor=cross_review.anchors(self.a.db,self.day.isoformat(),"notes")[0]
        matches,_=cross_review.nearby(self.a.db,anchor,{"local","audio","phone"},30)
        self.review=review_sources.save(self.a,anchor,matches,cross_review.draft(anchor,matches))

    def save(self,**kwargs):
        return archive.backup(self.a,self.root,self.key,include_refs=True,**kwargs)

    def preview(self,**kwargs):
        return archive.preview(self.b,self.root,self.key,include_refs=True,**kwargs)

    def restore(self,**kwargs):
        return archive.backup(self.b,self.root,self.key,restore=True,include_refs=True,**kwargs)[0]

    def stored_refs(self):
        event=event_sources.load(self.b.db,self.event)
        review=review_sources.load(self.b.db,self.review)
        return event.refs,review.references

    def test_explicit_format_and_authentication(self):
        archive.backup(self.a,self.root,self.key)
        self.save()
        path=self.root/archive.filename(include_refs=True)
        with path.open("rb") as file:
            ciphertext=file.read()
        self.assertNotIn(b"event_note_sources",ciphertext)
        self.assertNotIn("待办：核对一次断网重试".encode(),ciphertext)
        self.assertTrue((self.root/archive.NAME).exists())
        with self.assertRaises(InvalidTag):
            archive.preview(self.b,self.root,"wrong",include_refs=True)
        # Header domain separation: a renamed ordinary archive cannot be queried as evidence.
        import shutil
        path.unlink()
        shutil.copyfile(self.root/archive.NAME,path)
        with self.assertRaises(InvalidTag):
            self.preview()

    def test_readonly_preview_exact_refs_and_repeat(self):
        self.save()
        self.assertGreater(archive.rehearse(self.root,self.key,include_refs=True)[0],0)
        before=self.b.db.serialize(); version=self.b.db.total_changes
        p=self.preview()
        self.assertEqual(p.evidence_indexes,2)
        self.assertEqual(p.evidence_unavailable,0)
        self.assertEqual(before,self.b.db.serialize())
        self.assertEqual(version,self.b.db.total_changes)
        self.assertTrue(p.ready)
        self.assertGreater(self.restore(confirmed=p),0)
        self.assertEqual(self.restore(),0)
        refs, revs=self.stored_refs()
        self.assertTrue(all(event_sources.resolve(self.b.db,r).original for r in refs))
        self.assertTrue(all(review_sources.resolve(self.b.db,r).item is not None for r in revs))
        self.assertEqual(archive.snapshot(self.a.db,include_refs=True),archive.snapshot(self.b.db,include_refs=True))

    def test_absent_source_never_attaches_target_only(self):
        row=tuple(self.a.db.execute("SELECT * FROM activity_intervals WHERE id='example-event-a'").fetchone())
        tag=tuple(self.a.db.execute("SELECT * FROM tags WHERE id='example-event-a'").fetchone())
        with self.a.db:
            self.a.db.execute("DELETE FROM activity_intervals WHERE id='example-event-a'")
        # Target happens to have an identical historical row. Exporting no source must
        # not make a deleted reference point to this target-only match.
        with self.b.db:
            self.b.db.execute("INSERT INTO activity_intervals VALUES(?,?,?,?,?,?)",row)
            self.b.db.execute("INSERT INTO tags VALUES(?,?,?)",tag)
        self.save()
        self.assertGreater(self.preview().evidence_unavailable,0)
        self.restore()
        refs,revs=self.stored_refs()
        for r in refs:
            if r.key==("example-event-a",):
                self.assertTrue(r.blocked)
                self.assertFalse(event_sources.resolve(self.b.db,r).original)
        for r in revs:
            if r.key==("example-event-a",):
                self.assertTrue(r.blocked)
                self.assertIsNone(review_sources.resolve(self.b.db,r).item)
        self.assertEqual(self.restore(),0)

    def test_retention_reference_block_never_auto_recovers(self):
        # Preserve notes permanently, but target excludes old computer records.
        oldday=self.day-timedelta(days=2)
        first=datetime.combine(oldday,datetime.min.time()).astimezone()
        stamp=int(first.timestamp())
        offset=int(first.utcoffset().total_seconds()/60)
        self.a.save("expired-two","old.exe",stamp+3600,stamp+3660,offset)
        events=event_memory.generate(self.a.db,oldday,self.day,{"local"}).events
        uid=event_sources.save(self.a,event_memory.SAVED+"time-span","test only",self.stamp,events)
        self.b.set(days=0,retention={"local":1})
        self.save()
        self.assertGreater(self.preview().evidence_unavailable,0)
        self.restore()
        r=next(r for r in event_sources.load(self.b.db,uid).refs if r.key==("expired-two",))
        self.assertTrue(r.blocked)
        self.assertIsNone(self.b.db.execute("SELECT 1 FROM activity_intervals WHERE id='expired-two'").fetchone())
        # The explicit later ordinary policy can allow source recovery, but
        # the frozen failed reference must stay unverifiable.
        self.b.set(days=0,retention={"local":0})
        self.restore()
        self.assertIsNotNone(self.b.db.execute("SELECT 1 FROM activity_intervals WHERE id='expired-two'").fetchone())
        r=next(r for r in event_sources.load(self.b.db,uid).refs if r.key==("expired-two",))
        self.assertTrue(r.blocked)
        self.assertFalse(event_sources.resolve(self.b.db,r).original)
        self.assertEqual(self.restore(),0)

    def test_parent_conflict_and_failure_rollback(self):
        self.save()
        row=list(self.a.db.execute("SELECT * FROM notes WHERE id=?",(self.event,)).fetchone())
        row[-1]="target edited"
        with self.b.db:
            self.b.db.execute("INSERT INTO notes VALUES(?,?,?,?,?)",tuple(row))
        p=self.preview()
        self.assertFalse(p.ready)
        with self.assertRaises(ValueError):
            self.restore(confirmed=p)
        self.assertEqual(self.b.db.execute("SELECT body FROM notes WHERE id=?",(self.event,)).fetchone()[0],"target edited")
        with self.b.db:
            self.b.db.execute("DELETE FROM notes")
        p=self.preview()
        before=self.b.db.serialize()
        with patch.object(self.b,"flush",side_effect=OSError("synthetic full disk")),self.assertRaises(OSError):
            self.restore(confirmed=p)
        self.assertEqual(self.b.db.serialize(),before)
        self.assertFalse(self.b.db.execute("SELECT 1 FROM sqlite_schema WHERE name='event_note_sources'").fetchone())

    def test_reference_index_opt_out_and_removal_propagates(self):
        self.save()
        archive.backup(self.a,self.root,self.key)
        archive.backup(self.b,self.root,self.key,restore=True)
        self.assertFalse(event_sources.load(self.b.db,self.event).refs)
        self.assertFalse(review_sources.load(self.b.db,self.review).references)
        self.restore()
        self.assertGreater(len(self.stored_refs()[0]),0)
        with self.a.db:
            self.a.db.execute("DELETE FROM notes WHERE id=?",(self.event,))
        self.save()
        self.assertFalse(any(k[1]==self.event for k in archive.snapshot(self.a.db,include_refs=True)
                             if k[0] in evidence.TABLES))
        self.assertGreater(archive.rehearse(self.root,self.key,include_refs=True)[0],0)


    def test_cross_zone_note_identity_uses_original_wall_revision(self):
        from dataclasses import replace
        import review_sources as rs
        source = rs.load(self.a.db,self.review)
        ref=next(r for r in source.references if r.kind=="notes")
        raw=tuple(self.a.db.execute("SELECT * FROM notes WHERE id=?",ref.key).fetchone())
        original=cross_review.from_note(raw)
        shifted=replace(original,start=original.start+timedelta(hours=8),end=original.end+timedelta(hours=8))
        with patch.object(cross_review,"from_note",return_value=shifted):
            resolved=rs.resolve(self.a.db,ref)
            self.assertIsNotNone(resolved.item)
            self.assertEqual(resolved.item.end,ref.end)
            self.assertTrue(evidence.valid(rs.TABLE,archive.snapshot(self.a.db),ref))
        with self.a.db:
            self.a.db.execute("UPDATE notes SET body='changed' WHERE id=?",ref.key)
        self.assertIsNone(rs.resolve(self.a.db,ref).item)

    def test_malformed_reference_payload_and_target_source_edit(self):
        import json
        row=tuple(self.a.db.execute("SELECT * FROM event_note_sources WHERE note_id=?",(self.event,)).fetchone())
        bad=json.loads(row[2]); bad["version"]=2; bad["blocked"]=[1000000]
        with self.assertRaises(ValueError):
            evidence.decode(event_sources.TABLE,json.dumps(bad))
        bad=json.loads(row[2]); bad["refs"][0][3]=["one","two","three"]
        with self.assertRaises(ValueError):
            evidence.decode(event_sources.TABLE,json.dumps(bad))
        with self.assertRaises(ValueError):
            evidence.decode(event_sources.TABLE,"x"*(evidence.MAX_PAYLOAD+1))
        source=event_sources.load(self.a.db,self.event)
        ref=next(r for r in source.refs if r.kind=="notes")
        old=list(self.a.db.execute("SELECT * FROM notes WHERE id=?",ref.key).fetchone())
        old[-1]="different personal target note"
        with self.b.db:
            self.b.db.execute("INSERT INTO notes VALUES(?,?,?,?,?)",old)
        self.save()
        p=self.preview()
        self.assertTrue(p.ready)
        self.assertGreater(p.evidence_unavailable,0)
        self.restore(confirmed=p)
        migrated=next(r for r in event_sources.load(self.b.db,self.event).refs if r.key==ref.key)
        self.assertTrue(migrated.blocked)
        self.assertFalse(event_sources.resolve(self.b.db,migrated).original)

    def test_combined_dpapi_media_links_evidence(self):
        from vault import Vault,protect
        from media_sync import Media
        from test_media import synthetic
        import hashlib
        import entities
        import knowledge
        import audio_archive
        v1=self.root/"v1"; v2=self.root/"v2"; v1.mkdir(); v2.mkdir()
        a,b=Vault(v1),Vault(v2)
        self.addCleanup(a.db.close); self.addCleanup(b.db.close)
        archive.merge(a.db,{},archive.snapshot(self.a.db,include_refs=True))
        raw=synthetic(2000); digest=hashlib.sha256(raw).hexdigest()
        e=dict(hub.demo(self.day)[6],id=digest)
        e["data"].update(duration_ms=250,transcript="synthetic-media-evidence")
        e["end"]=(datetime.fromisoformat(e["start"])+timedelta(milliseconds=250)).isoformat()
        row=hub.validate(e)
        hub.commit(a.db,[row])
        with a.db:
            a.db.execute("INSERT INTO media_links VALUES(?,?,?)",(row[0],digest,".wav"))
        clip=Media(a).clip(digest); clip.parent.mkdir(); clip.write_bytes(protect(raw))
        event=event_memory.generate(a.db,self.day,self.day,{"audio"}).events
        uid=event_sources.save(a,event_memory.SAVED+"clip", "verified synthetic clip", self.stamp,event)
        item=next(knowledge.records(a.db,"notes",(self.day.isoformat(),self.day.isoformat())))
        entities.save(a.db,item,"项目","测试","示例")
        archive.backup(a,self.root,self.key,include_audio=True,include_links=True,include_refs=True)
        p=archive.preview(b,self.root,self.key,True,True,include_refs=True)
        self.assertTrue(p.ready)
        self.assertEqual(p.evidence_indexes,3)
        before=b.path.read_bytes()
        with patch.object(b,"flush",side_effect=OSError("simulated")),self.assertRaises(OSError):
            archive.backup(b,self.root,self.key,restore=True,include_audio=True,include_links=True,include_refs=True,confirmed=p)
        self.assertEqual(b.path.read_bytes(),before)
        self.assertFalse(Media(b).clip(digest).exists())
        archive.backup(b,self.root,self.key,restore=True,include_audio=True,include_links=True,include_refs=True)
        self.assertEqual(Media(b).read(digest),raw)
        with closing(Vault(v2).db) as opened:
            result=event_sources.load(opened,uid)
            self.assertIsNotNone(result)
            self.assertTrue(all(event_sources.resolve(opened,r).original for r in result.refs))
            self.assertIsNotNone(review_sources.load(opened,self.review))
            self.assertEqual(entities.index(a.db),entities.index(opened))
        self.assertEqual(archive.backup(b,self.root,self.key,restore=True,include_audio=True,include_links=True,include_refs=True)[0],0)
        path=self.root/archive.filename(True,True,True)
        with closing(sqlite3.connect(path)) as conn,conn:
            conn.execute("DELETE FROM clips")
        with self.assertRaises(audio_archive.MissingRecording):
            archive.preview(b,self.root,self.key,True,True,include_refs=True)

    def test_window_explicit_opt_in_confirm_and_lock(self):
        from types import SimpleNamespace
        from unittest.mock import Mock
        import os
        os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
        from PySide6.QtWidgets import QApplication,QMessageBox
        app=QApplication.instance() or QApplication([])
        self.save()
        host=SimpleNamespace(store=self.b, library=Mock(), stop=Mock(return_value=False),
                             load_config=Mock(),assistant_page=Mock(),memory_page=Mock(),refresh=Mock())
        host.library.discard.return_value=True
        page=archive.ArchivePage(host)
        self.assertFalse(page.refs.isChecked())
        self.assertEqual(page.heading.text(),"便携归档   /   LifeTrace.lta")
        page.path.setText(str(self.root))
        page.secret.setText(self.key)
        page.refs.setChecked(True)
        self.assertIn("Evidence-v1",page.heading.text())
        self.assertFalse(page.auto.isChecked())
        before=self.b.db.serialize()
        with patch.object(QMessageBox,"question",return_value=QMessageBox.No):
            page.restore()
        host.stop.assert_not_called()
        self.assertEqual(self.b.db.serialize(),before)
        with patch.object(QMessageBox,"question",return_value=QMessageBox.Yes):
            page.restore()
        self.assertIn("无法确认暂停采集",page.status.text())
        self.assertEqual(self.b.db.serialize(),before)
        host.stop.return_value=None
        with patch.object(QMessageBox,"question",return_value=QMessageBox.Yes):
            page.restore()
        self.assertEqual(len(self.stored_refs()[0]),len(event_sources.load(self.a.db,self.event).refs))
        page.lock()
        self.assertFalse(page.secret.text())
        self.assertFalse(page.auto.isChecked())
        page.deleteLater()
        app.processEvents()

if __name__=="__main__":
    unittest.main()
