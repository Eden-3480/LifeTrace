"""Only synthetic records in memory or isolated temporary directories."""
from datetime import date, timedelta
import os
from pathlib import Path
import sys
import tempfile
import unittest
from types import SimpleNamespace
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
from PySide6.QtWidgets import QApplication
from PySide6.QtCore import QTimer
import entities as ent
import entities_page
import hub
import knowledge as kb
import memory
from activity import Store


class Entities(unittest.TestCase):
    def setUp(self):
        self.store=Store(":memory:")
        self.db=self.store.db
        self.today=date.today().isoformat()
        self.dates=self.today,self.today
        self.addCleanup(self.db.close)

    def note(self,body,title="记录"):
        memory.note(self.db,title,body)
        return list(kb.records(self.db,"notes",self.dates))[-1]

    def test_candidates_are_read_only(self):
        record=self.note("与小林在上海开会，项目：星桥。需要核对计划。")
        before=self.db.total_changes
        self.assertTrue({("人物","小林"),("项目","星桥"),("地点","上海"),("待办","核对计划")} <= set(ent.suggest(record)))
        self.assertFalse(ent.index(self.db))
        self.assertFalse(ent.exists(self.db))
        self.assertEqual(before,self.db.total_changes)
        self.assertNotIn(("人物","example"),ent.suggest(self.note("someone@example.org")))

    def test_disambiguate_merge_and_remove(self):
        a=self.note("与小林开会")
        b=self.note("联系小林沟通")
        for item,name in ((a,"小林·研发"),(b,"小林·设计")):
            ent.save(self.db,item,"人物","小林",name)
            ent.save(self.db,item,"项目","星桥","星桥")
        ent.save(self.db,a,"人物","林同学","小林·研发")
        tags=ent.confirmed(ent.index(self.db),a)
        self.assertIn("@小林·研发",tags)
        self.assertNotIn("@小林·设计",tags)
        self.assertIn("#星桥",tags)
        self.assertEqual([h.uid for h in kb.search(self.db,"@小林·设计",["notes"]).hits],[b.uid])
        self.assertEqual(ent.merge(self.db,"人物","小林·设计","小林·研发"),1)
        self.assertFalse(kb.search(self.db,"@小林·设计",["notes"]).hits)
        self.assertEqual(len(kb.search(self.db,"@小林·研发",["notes"]).hits),2)
        rows=ent.scan(self.db,self.dates,["notes"],"小林·研发")
        self.assertEqual(len(rows),2)
        self.assertEqual(ent.neighbors(rows,("项目","星桥"))[("人物","小林·研发")],2)
        self.assertEqual(len(ent.groups(rows)[("人物","小林·研发")]),2)
        ent.remove(self.db,b,"人物","小林")
        self.assertNotIn("@小林·研发",ent.confirmed(ent.index(self.db),b))
        self.assertEqual(b.body,next(kb.records(self.db,"notes",self.dates,b.uid)).body)

    def test_cross_source_and_identity(self):
        a=self.note("私密原始记录")
        ent.save(self.db,a,"人物","小林","小林·设计")
        for device in ("sample1","sample2"):
            self.db.execute("INSERT INTO archive VALUES (?,?,?,?,?,?,?)",(device,"same",self.today,"test.exe",1,2,0))
        self.db.execute("INSERT INTO activity_intervals VALUES ('same',?,'test.exe',1,2,0)",(self.today,))
        self.db.execute("INSERT INTO tags VALUES ('same','办公','星桥')")
        hub.commit(self.db,[hub.validate(e) for e in hub.demo(date.today())])
        for source in ("local","archive","audio","bill","phone","health"):
            for item in kb.records(self.db,source,self.dates):
                ent.save(self.db,item,"项目","星桥","星桥")
        rows=ent.scan(self.db,self.dates,kb.SOURCES,"星桥")
        self.assertEqual(len(rows),14)
        self.assertNotIn("私密原始记录",str(ent.index(self.db)))
        self.db.execute("DELETE FROM archive WHERE device='sample1'")
        self.db.execute("DELETE FROM hub_events WHERE kind='audio'")
        self.db.execute("DELETE FROM tags")
        snapshot=ent.index(self.db)
        self.assertNotIn(("archive","sample1","same"),snapshot)
        self.assertIn(("archive","sample2","same"),snapshot)
        self.assertNotIn(("local","","same"),snapshot)
        self.assertFalse(any(k[0]=="audio" for k in snapshot))
        self.store.delete()
        self.assertFalse(ent.index(self.db))

    def test_old_schema_nested_write_revision_and_retention(self):
        a=self.note("甲")
        self.db.execute("BEGIN")
        ent.save(self.db,a,"项目","项目甲","项目甲")
        self.assertTrue(self.db.in_transaction)
        self.db.rollback()
        self.assertFalse(ent.exists(self.db))
        ent.save(self.db,a,"项目","项目甲","项目甲")
        ref=ent.scan(self.db,self.dates,["notes"])[0]
        self.db.execute("UPDATE notes SET body='乙'")
        self.assertFalse(ent.index(self.db))
        with self.assertRaises(ValueError):
            ent.save(self.db,a,"人物","人","人")
        with self.assertRaises(ValueError):
            ref.read(self.db)
        b=next(kb.records(self.db,"notes",self.dates))
        ent.save(self.db,b,"人物","人","人")
        self.store.prune(date.today()+timedelta(days=30),30)
        self.assertFalse(ent.index(self.db))

    def test_persistent_round_trip_and_archive_policy(self):
        from vault import Vault
        from archive_page import backup
        with tempfile.TemporaryDirectory() as tmp:
            target=Path(tmp)
            vault=Vault(target)
            memory.note(vault.db,"合成","仅供联调")
            vault.flush()
            vault.db.close()
            vault=Vault(target)
            self.assertFalse(ent.exists(vault.db))
            item=next(kb.records(vault.db,"notes",self.dates))
            ent.save(vault.db,item,"项目","星桥","星桥")
            vault.flush()
            vault.db.close()
            vault=Vault(target)
            self.assertEqual(ent.confirmed(ent.index(vault.db),item),("#星桥",))
            backup(vault,target,"synthetic-only-password")
            backup(self.store,target,"synthetic-only-password",restore=True)
            self.assertEqual(item,next(kb.records(self.db,"notes",self.dates)))
            self.assertFalse(ent.index(self.db))
            vault.delete()
            self.assertFalse(ent.index(vault.db))
            vault.db.close()

    def test_invalid_label(self):
        item=self.note("测试")
        for name in ("","  ","x"*51,"a\nb","[tag]"):
            with self.assertRaises(ValueError):
                ent.save(self.db,item,"人物",name,"别名")
        self.assertFalse(ent.exists(self.db))


class Page(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.app=QApplication.instance() or QApplication([])

    def setUp(self):
        self.store=Store(":memory:")
        self.addCleanup(self.store.db.close)
        self.p=entities_page.EntitiesPage(SimpleNamespace(store=self.store))
        self.addCleanup(self.p.close)
        self.addCleanup(self.p.lock)
        self.p.resize(815,415)
        self.p.show()
        self.app.processEvents()

    def test_sample_graph_switch_and_lock(self):
        p=self.p
        with patch.object(sys,"excepthook") as errors:
            p.demo.setChecked(True)
            self.app.processEvents()
            self.assertEqual(p.subject.currentData(),("项目","星桥"))
            self.assertTrue(p.graph.targets)
            p.graph.selected.emit(("人物","小周"))
            self.assertEqual(p.subject.currentData(),("人物","小周"))
            p.toggle()
            p.subject.setCurrentIndex(0)
            self.assertIsNotNone(p.current)
            p.accept()
            self.assertFalse(ent.exists(self.store.db))
            p.lock()
            self.assertFalse(p.sample or p.current or p.rows or p.filtered or p.totals)
            self.assertFalse(p.body.toPlainText()+p.name.text()+p.alias.text())
            errors.assert_not_called()

    def test_manual_confirm_merge_and_delete(self):
        p=self.p
        memory.note(self.store.db,"合成记录","@阿明 在上海开会。")
        p.scan()
        p.name.setText("阿明·设计")
        p.accept()
        self.assertEqual(p.subject.count(),2)
        p.subject.setCurrentIndex(1)
        QTimer.singleShot(80,lambda:(p.modal.setTextValue("阿明·研发"),p.modal.accept()))
        p.merge()
        self.assertEqual(p.subject.currentData(),("人物","阿明·研发"))
        self.store.delete()
        p.reload()
        self.assertFalse(p.current or p.rows or p.name.text())
