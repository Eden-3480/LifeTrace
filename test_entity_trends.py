import unittest
from datetime import date,datetime,timezone,timedelta
from types import SimpleNamespace
from unittest.mock import patch
from activity import Store
import entity_trends as t
import memory, hub
import entities_page
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QDate

class Relationships(unittest.TestCase):
    def setUp(self):
        self.store=Store(':memory:');self.db=self.store.db; self.addCleanup(self.db.close)
        self.first=date(2025,12,31);self.last=date(2026,1,1);self.zone=timezone(timedelta(hours=8))
        self.scope=t.Scope(self.first,self.last,frozenset({'notes','local','phone'}),self.zone)
        self.stamp=datetime(2025,12,31,23,50,tzinfo=self.zone)
        for i,(a,b) in enumerate(((0,10),(10,15))):
            self.store.save(f'pc{i}','test.exe',int((self.stamp+timedelta(minutes=a)).timestamp()),int((self.stamp+timedelta(minutes=b)).timestamp()),480)
        e={'v':1,'kind':'phone','source':'synthetic','device':'phone','id':'one','start':(self.stamp+timedelta(minutes=10)).isoformat(),'end':(self.stamp+timedelta(minutes=20)).isoformat(),'data':{'app':'test'}}
        hub.commit(self.db,[hub.validate(e)]);hub.commit(self.db,[hub.validate(e)])
        memory.note(self.db,'会议','#星桥 @小林 @小林 地点：青室。',datetime(2025,12,31,15,55))
        # An unauthorized bill never enters references.
        bill=next(x for x in hub.demo(self.first) if x['kind']=='bill');hub.commit(self.db,[hub.validate(bill)])
    def test_union_and_distinct_identity(self):
        records=t.refs(self.db,self.scope)
        self.assertEqual(len([r for r in records if r.kind=='phone']),1)
        self.assertFalse(any(r.kind=='bill' for r in records))
        node=None
        for ref in [r for r in records if r.kind in ('phone','local')]:
            c=t.manual(self.db,self.scope,ref,'项目','星桥');node=t.decide(self.store,self.scope,c,'星桥',node)
        daily=t.trends(self.db,self.scope,node)
        self.assertEqual([r[2:] for r in daily],[(600,0,0,600),(300,600,300,600)])
        other=t.decide(self.store,self.scope,t.manual(self.db,self.scope,records[-1],'项目','星桥别名'),'星桥')
        self.assertNotEqual(node,other)
    def test_candidate_reject_and_stale(self):
        note=next(r for r in t.refs(self.db,self.scope) if r.kind=='notes')
        candidates=t.candidates(self.db,self.scope,note)
        same=[c for c in candidates if c.kind=='人物' and c.alias=='小林'];self.assertEqual(len(same),2)
        ids=[t.decide(self.store,self.scope,c,'小林') for c in same];self.assertNotEqual(*ids)
        place=next(c for c in t.candidates(self.db,self.scope,note) if c.kind=='地点')
        t.decide(self.store,self.scope,place);self.assertNotIn(place,t.candidates(self.db,self.scope,note))
        denied=t.Scope(self.first,self.last,frozenset({'local'}),self.zone)
        with self.assertRaises(ValueError):t.read(self.db,denied,note)
        self.db.execute('UPDATE notes SET body=? WHERE id=?',('变化',note.key[0]))
        with self.assertRaises(ValueError):t.read(self.db,self.scope,note)
        self.assertFalse(any(e.ref.kind=='notes' for e in t.edges(self.db,self.scope)))
    def test_failed_flush_no_phantom(self):
        ref=t.refs(self.db,self.scope)[0];c=t.manual(self.db,self.scope,ref,'项目','故障')
        with patch.object(self.store,'flush',side_effect=OSError):
            with self.assertRaises(OSError):t.decide(self.store,self.scope,c,'故障')
        self.assertFalse(t.exists(self.db))


class ActiveProject(unittest.TestCase):
    def setUp(self):
        self.store = Store(':memory:')
        self.addCleanup(self.store.db.close)
        self.db = self.store.db
        self.day = date(2026, 1, 1)
        self.zone = timezone(timedelta(hours=8))
        self.start = int(datetime(2026, 1, 1, 9, tzinfo=self.zone).timestamp())
        self.scope = t.Scope(self.day, self.day, frozenset({'local'}), self.zone)

    def confirm(self):
        ref, = t.refs(self.db, self.scope)
        node = t.decide(self.store, self.scope, t.manual(self.db, self.scope, ref, '项目', '验收'), '验收')
        self.assertEqual(t.edges(self.db, self.scope)[0].entity_id, node)
        return ref, node

    def save(self):
        self.store.save('qa', 'app.exe', self.start, self.start + 2, 480)

    def test_identical_write_preserves_project(self):
        self.save()
        _, node = self.confirm()
        self.save()
        edges = t.edges(self.db, self.scope)
        self.assertEqual([edge.entity_id for edge in edges], [node])
        self.assertEqual(t.trends(self.db, self.scope, node)[0][-1], 2)

    def test_tracker_extension_preserves_project_and_rechecks_snapshot(self):
        from activity import Tracker
        tracker = Tracker(self.store)
        tracker.allowed = {'app.exe'}
        for offset in (0, 2):
            tracker.sample(self.start + offset, offset, 480, 'app.exe')
        before, node = self.confirm()
        tracker.sample(self.start + 4, 4, 480, 'app.exe')
        edges = t.edges(self.db, self.scope)
        self.assertEqual([edge.entity_id for edge in edges], [node])
        edge = edges[0]
        self.assertEqual(edge.ref.end, before.end + timedelta(seconds=2))
        self.assertEqual(t.trends(self.db, self.scope, node)[0][-1], 4)
        # A still-open UI snapshot must be refetched, not used to edit associations.
        with self.assertRaises(ValueError):
            t.read(self.db, self.scope, before)
        denied = t.Scope(self.day, self.day, frozenset({'notes'}), self.zone)
        self.assertEqual(t.edges(self.db, denied), [])
        with self.assertRaises(ValueError):
            t.read(self.db, denied, edge.ref)

    def test_real_changes_and_removal_clear_associations(self):
        actions = (
            "UPDATE activity_intervals SET end=end-1",
            "UPDATE activity_intervals SET start=start-1",
            "UPDATE activity_intervals SET day='2025-12-31'",
            "UPDATE activity_intervals SET app='other.exe'",
            "UPDATE activity_intervals SET offset=0",
            "UPDATE activity_intervals SET id='other'",
            "UPDATE tags SET project='改名'",
            "DELETE FROM activity_intervals",
            "INSERT OR REPLACE INTO activity_intervals SELECT * FROM activity_intervals",
        )
        for sql in actions:
            with self.subTest(sql=sql):
                with self.db:
                    self.db.execute("DELETE FROM activity_intervals")
                    self.db.execute("DELETE FROM tags")
                self.save()
                with self.db:
                    self.db.execute("INSERT INTO tags VALUES('qa','分类','项目')")
                self.confirm()
                with self.db:
                    self.db.execute(sql)
                self.assertEqual(self.db.execute(f"SELECT count(*) FROM {t.TABLE}").fetchone()[0], 0)
        self.store.delete()
        self.save()
        self.confirm()
        self.store.prune(self.day + timedelta(days=31), 30)
        self.assertEqual(self.db.execute(f"SELECT count(*) FROM {t.TABLE}").fetchone()[0], 0)

    def test_imported_activity_keeps_exact_end_version(self):
        scope = t.Scope(self.day, self.day, frozenset({'archive'}), self.zone)
        with self.db:
            self.db.execute("INSERT INTO archive VALUES(?,?,?,?,?,?,?)",
                            ('device', 'qa', self.day.isoformat(), 'app.exe', self.start, self.start + 2, 480))
        ref, = t.refs(self.db, scope)
        t.decide(self.store, scope, t.manual(self.db, scope, ref, '项目', '验收'), '验收')
        with self.db:
            self.db.execute("UPDATE archive SET end=end+2")
        self.assertEqual(t.edges(self.db, scope), [])


class RejectionPrivacy(unittest.TestCase):
    def test_rejection_stores_marker_not_literal_alias(self):
        store = Store(':memory:')
        self.addCleanup(store.db.close)
        today = date.today()
        memory.note(store.db, '合成', '@隐私占位', datetime.combine(today, datetime.min.time()) + timedelta(hours=12))
        scope = t.Scope(today, today, frozenset({'notes'}))
        ref, = t.refs(store.db, scope)
        candidate, = t.candidates(store.db, scope, ref)
        t.decide(store, scope, candidate)
        self.assertEqual(t.candidates(store.db, scope, ref), [])
        self.assertEqual(tuple(store.db.execute(f"SELECT alias,name,entity_id,marker FROM {t.TABLE}").fetchone()),
                         ('', '', '', candidate.marker))

    def test_existing_v21_vault_migrates_before_capture_and_scrubs_rejections(self):
        from contextlib import closing
        from pathlib import Path
        from tempfile import TemporaryDirectory
        import knowledge as kb
        from vault import Vault
        today = date.today()
        now = datetime.combine(today, datetime.min.time()).replace(hour=12).astimezone()
        offset = int(now.utcoffset().total_seconds() // 60)
        ts = int(now.timestamp())
        scope = t.Scope(today, today, frozenset({'local', 'notes'}))
        with TemporaryDirectory() as folder:
            with closing((old := Vault(Path(folder))).db) as db:
                old.save('qa', 'test.exe', ts, ts+2, offset)
                memory.note(db, '合成', '@隐私占位 #保留项目', now)
                local = next(r for r in t.refs(db, scope) if r.kind=='local')
                note = next(r for r in t.refs(db, scope) if r.kind=='notes')
                node = t.decide(old, scope, t.manual(db, scope, local, '项目', '继续绑定'), '继续绑定')
                reject = next(c for c in t.candidates(db, scope, note) if c.kind=='人物')
                confirm = next(c for c in t.candidates(db, scope, note) if c.kind=='项目')
                t.decide(old, scope, reject)
                note_node = t.decide(old, scope, confirm, '保留项目')
                with db:
                    db.execute("DROP TRIGGER IF EXISTS entity_review_v21_activity_intervals_revision")
                    db.execute("DROP TRIGGER IF EXISTS entity_review_v21_activity_intervals_UPDATE")
                    db.execute(f"""CREATE TRIGGER entity_review_v21_activity_intervals_UPDATE
                               AFTER UPDATE ON activity_intervals BEGIN DELETE FROM {t.TABLE}
                               WHERE source='local' AND device='' AND uid=OLD.id; END""")
                    old_revision = kb.revision(t.read(db, scope, local))
                    db.execute(f"UPDATE {t.TABLE} SET revision=? WHERE source='local'", (old_revision,))
                    db.execute(f"UPDATE {t.TABLE} SET alias=? WHERE entity_id=''", (reject.alias,))
                    db.execute(f"""INSERT INTO {t.TABLE} VALUES
                               ('orphan','local','','qa',X'01','项目','旧失效','orphan','stale','旧失效')""")
                old.flush()
                path = old.path
            before = path.read_bytes()
            with patch('vault.atomic_write', side_effect=OSError('合成写盘故障')), self.assertRaises(OSError):
                with closing(Vault(Path(folder)).db):
                    pass
            self.assertEqual(path.read_bytes(), before)
            with closing((migrated := Vault(Path(folder))).db) as db:
                self.assertEqual({e.entity_id for e in t.edges(db, scope)}, {node, note_node})
                self.assertEqual(db.execute(f"SELECT count(*) FROM {t.TABLE}").fetchone()[0], 3)
                self.assertEqual(db.execute(f"SELECT alias FROM {t.TABLE} WHERE entity_id=''").fetchone()[0], '')
                self.assertNotIn(reject, t.candidates(db, scope, note))
                migrated.save('qa', 'test.exe', ts, ts+4, offset)
                self.assertEqual(t.trends(db, scope, node)[0][-1], 4)
                migrated.flush()
            with patch('vault.atomic_write') as write, closing(Vault(Path(folder)).db) as db:
                self.assertEqual({e.entity_id for e in t.edges(db, scope)}, {node, note_node})
                write.assert_not_called()


class Interface(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])
    def test_scope_and_lock(self):
        store=Store(':memory:'); self.addCleanup(store.db.close)
        p=entities_page.EntitiesPage(SimpleNamespace(store=store));self.addCleanup(p.close)
        memory.note(store.db,'测试','@小林 #项目');p.resize(900,640);p.show();p.open_scoped();d=p.scoped
        d.scan();self.app.processEvents();self.assertTrue(d.records)
        self.assertFalse(d.sources['bill'].isChecked());self.assertFalse(d.sources['audio'].isChecked())
        d.sources['notes'].setChecked(False);self.assertFalse(d.records or d.body.toPlainText())
        d.sources['notes'].setChecked(True);d.scan();p.lock();self.assertFalse(d.scope or d.records or d.body.toPlainText() or d.isVisible())


class MoreRelationships(unittest.TestCase):
    setUp=Relationships.setUp
    def test_alias_correction_and_remove(self):
        note=next(ref for ref in t.refs(self.db,self.scope) if ref.kind=='notes')
        first,second=[c for c in t.candidates(self.db,self.scope,note) if c.alias=='小林']
        a=t.decide(self.store,self.scope,first,'同名');b=t.decide(self.store,self.scope,second,'同名')
        self.assertNotEqual(a,b)
        edges=t.edges(self.db,self.scope);old=next(e for e in edges if e.entity_id==b)
        t.correct(self.store,self.scope,old,'同名',a)
        self.assertEqual({e.entity_id for e in t.edges(self.db,self.scope)},{a})
        changed=next(e for e in t.edges(self.db,self.scope) if e.edge_id==old.edge_id)
        t.correct(self.store,self.scope,changed,'更正名称')
        self.assertEqual({e.name for e in t.edges(self.db,self.scope)},{'同名','更正名称'})
        self.assertIn('@小林 @小林',t.read(self.db,self.scope,note).body)
        self.db.execute('DELETE FROM notes WHERE id=?',note.key)
        self.assertFalse(t.edges(self.db,self.scope))
    def test_billing_not_read_and_retention(self):
        trace=[];self.db.set_trace_callback(trace.append)
        refs=t.refs(self.db,self.scope);note=next(r for r in refs if r.kind=='notes')
        t.candidates(self.db,self.scope,note)
        node=t.decide(self.store,self.scope,t.manual(self.db,self.scope,note,'项目','假样本'),'假样本')
        self.assertTrue(t.edges(self.db,self.scope));t.trends(self.db,self.scope,node)
        self.db.set_trace_callback(None)
        self.assertFalse(any("kind='bill'" in sql or "kind = 'bill'" in sql for sql in trace))
        self.store.prune(date(2026,3,1),30)
        self.assertFalse(t.edges(self.db,self.scope));self.assertEqual(self.db.execute('SELECT count(*) FROM entity_review_v21').fetchone()[0],0)
    def test_scope_midnight_empty_and_overlap(self):
        node=None
        for ref in [r for r in t.refs(self.db,self.scope) if r.kind in ('phone','local')]:
            node=t.decide(self.store,self.scope,t.manual(self.db,self.scope,ref,'项目','跨年'),'跨年',node)
        for day,expected in ((self.first,600),(self.last,600),(self.last+timedelta(days=1),0)):
            s=t.Scope(day,day,self.scope.sources,self.zone)
            row=t.trends(self.db,s,node)[0]
            self.assertEqual(row[-1],expected)
            if not expected:self.assertEqual(row[1],0)
    def test_additive_vault_and_old_archive_compatibility(self):
        import tempfile
        from pathlib import Path
        from vault import Vault
        from archive_page import backup
        import entities
        with tempfile.TemporaryDirectory() as d:
            root=Path(d);store=Vault(root);today=date.today();scope=t.Scope(today,today,frozenset({'notes'}))
            memory.note(store.db,'合成','@甲 #星桥');store.flush();ref=t.refs(store.db,scope)[0]
            rec=t.read(store.db,scope,ref);entities.save(store.db,rec,'项目','旧项目','旧项目');store.flush()
            c=t.manual(store.db,scope,ref,'项目','新项目');node=t.decide(store,scope,c,'新项目');store.db.close()
            store=Vault(root)
            try:
                self.assertEqual(t.edges(store.db,scope)[0].entity_id,node)
                # 2.0 archive format stays readable; independent identity never silently flattened.
                target=Store(':memory:');self.addCleanup(target.db.close)
                backup(store,root,'synthetic-only-passphrase',include_links=True)
                backup(target,root,'synthetic-only-passphrase',restore=True,include_links=True)
                self.assertFalse(t.exists(target.db));self.assertTrue(entities.index(target.db))
            finally:store.db.close()


class MoreInterface(unittest.TestCase):
    @classmethod
    def setUpClass(cls):cls.app=QApplication.instance() or QApplication([])
    def test_example_keyboard_theme_and_stale_action(self):
        from PySide6.QtCore import Qt
        from PySide6.QtTest import QTest
        from chart_theme import color
        import main
        original_style=self.app.styleSheet()
        self.addCleanup(self.app.setStyleSheet,original_style)
        self.app.setStyleSheet(main.STYLE)
        store=Store(':memory:');self.addCleanup(store.db.close);p=entities_page.EntitiesPage(SimpleNamespace(store=store));self.addCleanup(p.close)
        before=store.db.serialize();p.demo.setChecked(True);p.resize(900,640);p.show();p.open_scoped();d=p.scoped
        for css in ('','QWidget { background:#20262c; color:#eaeaea; }'):
            p.setStyleSheet(css);d.resize(820,600);d.scan();self.app.processEvents();self.assertTrue(d.timeline.count())
            self.assertLessEqual(d.minimumSizeHint().width(),900);self.assertLessEqual(d.minimumSizeHint().height(),640)
            self.assertLessEqual(d.width(),900);self.assertLessEqual(d.height(),640)
            d.scroll.ensureWidgetVisible(d.project);self.app.processEvents()
            self.assertTrue(d.scroll.viewport().rect().contains(d.project.mapTo(d.scroll.viewport(),d.project.rect().center())))
            d.scroll.ensureWidgetVisible(d.timeline)
            d.timeline.setFocus();QTest.keyClick(d.timeline,Qt.Key_Down);QTest.keyClick(d.timeline,Qt.Key_Return)
            self.assertTrue(d.body.toPlainText());self.assertIsNotNone(color(d.graph,'text'))
        d.choice.setCurrentIndex(0);d.name.setText('示例确认');d.confirm();self.assertEqual(store.db.serialize(),before)
        d.sources['notes'].setChecked(False);d.confirm();self.assertEqual(store.db.serialize(),before);self.assertFalse(d.records)
        p.lock();d.confirm();self.assertEqual(store.db.serialize(),before);self.assertFalse(d.scope)


class ProjectHistory(unittest.TestCase):
    def test_history_only_authorized_valid_evidence(self):
        import cross_review, review_sources, memory_tasks, event_memory,event_sources
        today=date.today();store=Store(':memory:');self.addCleanup(store.db.close)
        now=datetime.now().astimezone();memory.note(store.db,'会谈','#星桥',now)
        scope=t.Scope(today,today,frozenset({'notes'}));ref=t.refs(store.db,scope)[0]
        node=t.decide(store,scope,t.manual(store.db,scope,ref,'项目','星桥'),'星桥')
        src,_=cross_review.source_row(store.db,'notes',ref.key)
        task_ref=review_sources.Reference(src.kind,src.key,src.revision.hex(),src.end)
        task=memory_tasks.create(store,'task',memory_tasks.Draft('合成任务',refs=(task_ref,)))
        memory_tasks.transition(store,task.uid,task.revision,'done')
        generated=event_memory.generate(store.db,today,today,{'notes'})
        event_sources.save(store,event_memory.SAVED+'合成事件','仅测试',now,generated.events)
        lines='\n'.join(t.project_history(store.db,scope,node,t.edges(store.db,scope)))
        self.assertIn('合成任务',lines);self.assertIn('合成事件',lines)
        denied=t.Scope(today,today,frozenset({'local'}));self.assertEqual(t.project_history(store.db,denied,node,[]),[])
        store.db.execute('UPDATE notes SET body=? WHERE id=?',('changed',ref.key[0]));store.db.commit()
        self.assertNotIn('合成任务','\n'.join(t.project_history(store.db,scope,node,t.edges(store.db,scope))))


class DatePrivacy(unittest.TestCase):
    def test_audio_partial_excluded_before_full_body_read(self):
        store=Store(':memory:');self.addCleanup(store.db.close)
        zone=timezone(timedelta(hours=8));day=date(2025,12,31);nextday=day+timedelta(days=1)
        a=datetime(2025,12,31,23,50,tzinfo=zone);b=a+timedelta(minutes=20)
        clip={'v':1,'kind':'audio','source':'synthetic','device':'watch','id':'clip','start':a.isoformat(),'end':b.isoformat(),'data':{'title':'secret-title','duration_ms':1200000,'transcript':'secret-transcript','path':''}}
        far=dict(clip,id='out',start=(a-timedelta(days=3)).isoformat(),end=(b-timedelta(days=3)).isoformat())
        hub.commit(store.db,[hub.validate(clip),hub.validate(far)])
        first=t.Scope(day,day,frozenset({'audio'}),zone);both=t.Scope(day,nextday,frozenset({'audio'}),zone)
        trace=[];store.db.set_trace_callback(trace.append)
        self.assertEqual(t.refs(store.db,first),[])
        # Only metadata query touches hub_events, not SELECT * / raw payload.
        self.assertFalse(any('SELECT * FROM hub_events' in sql or 'SELECT uid,payload FROM hub_events' in sql for sql in trace))
        self.assertTrue(any('start<=' in sql and 'end>=' in sql for sql in trace))
        trace.clear();r=t.refs(store.db,both)[0];self.assertIn('secret-transcript',t.read(store.db,both,r).body)
        self.assertFalse(any('BETWEEN' in sql and '2025-11-' in sql for sql in trace))
        with self.assertRaises(ValueError):t.read(store.db,first,r)
        store.db.set_trace_callback(None)
    def test_partial_foreground_only_clipped_existing_relation(self):
        store=Store(':memory:');self.addCleanup(store.db.close)
        zone=timezone(timedelta(hours=8));day=date(2025,12,31);nextday=day+timedelta(days=1)
        stamp=datetime(2025,12,31,23,50,tzinfo=zone)
        store.save('pc','sensitive-app.exe',int(stamp.timestamp()),int((stamp+timedelta(minutes=20)).timestamp()),480)
        both=t.Scope(day,nextday,frozenset({'local'}),zone);ref=t.refs(store.db,both)[0]
        node=t.decide(store,both,t.manual(store.db,both,ref,'项目','合成项目'),'合成项目')
        narrow=t.Scope(day,day,frozenset({'local'}),zone);partial=t.refs(store.db,narrow)[0]
        self.assertNotIn('sensitive-app',partial.title)
        self.assertEqual(t.trends(store.db,narrow,node)[0][-1],600)
        for f in (t.read,t.candidates):
            with self.assertRaises(ValueError):f(store.db,narrow,partial)
        with self.assertRaises(ValueError):t.manual(store.db,narrow,partial,'项目','新关系')
