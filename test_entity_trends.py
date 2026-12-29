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
