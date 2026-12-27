"""Use generated passages and deterministic vectors. No personal store or real network."""
import json
from datetime import date, datetime, timedelta
import tempfile
from pathlib import Path
import unittest
from unittest.mock import patch
import os

os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
from PySide6.QtWidgets import QApplication
import knowledge as kb
import memory
import semantic_index as ix
from types import SimpleNamespace
import time
from vault import Vault


class Cases(unittest.TestCase):
    def setUp(self):
        temp=tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.store=Vault(Path(temp.name))
        self.db=self.store.db
        self.addCleanup(self.db.close)
        self.today=date.today()
        self.first=(self.today-timedelta(days=29)).isoformat()
        self.last=self.today.isoformat()

    def seed(self):
        for i in range(25):
            memory.note(self.db,"周会","待核对。" if i<24 else "一段记录。"*500+"决定使用异地副本。",
                        datetime.now()-timedelta(days=i))

    def test_older_and_late(self):
        self.seed()
        answer=kb.search(self.db,"近30天 周会",["notes"])
        self.assertEqual(len(answer.hits),25)
        plan=ix.plan(self.db,{"notes"},self.first,self.last)
        self.assertGreater(len(plan),25)
        ix.commit(self.db,plan,[[1,0] if "异地副本" in x.text else [0,1] for x in plan])
        self.assertFalse(ix.plan(self.db,{"notes"},self.first,self.last))
        ranking=ix.hybrid(self.db,answer,{"notes"},[1,0])
        self.assertIn("异地副本",ranking[0][1].snippet)
        self.assertIn("异地副本",ranking[0][1].read(self.db))
        self.assertEqual(ix.hybrid(self.db,answer,{"audio"},[1,0]),[])
        self.assertFalse(ix.hybrid(self.db,kb.search(self.db,"今天 #未授权",["notes"]),{"notes"},[1,0]))

    def test_consistency(self):
        self.seed()
        hits=kb.search(self.db,"异地副本",["notes"]).hits
        self.assertTrue(kb.verify("备份使用异地副本 [1]「决定使用异地副本」",hits))
        for claim in ("已使用云盘 [1]","确认 [1]「使用云盘」","完成 [2]「决定使用异地副本」",
                      "用了300个副本 [1]「决定使用异地副本」","没有使用异地副本 [1]「决定使用异地副本」"):
            with self.subTest(claim=claim),self.assertRaises(ValueError):
                kb.verify(claim,hits)

    def test_persistent_index_and_rollback(self):
        self.seed()
        segments=ix.plan(self.db,{"notes"},self.first,self.last)
        ix.commit(self.db,segments,[[1,0]]*len(segments))
        self.store.flush()
        self.assertNotIn("异地副本".encode(),self.store.path.read_bytes())
        old=Vault(self.store.path.parent)
        self.addCleanup(old.db.close)
        self.assertEqual(ix.count(old.db),len(segments))
        self.assertFalse(ix.plan(old.db,{"notes"},self.first,self.last))
        with self.assertRaises(ValueError), old.db:
            old.db.execute("DELETE FROM notes")
            self.assertEqual(ix.count(old.db),0)
            raise ValueError()
        self.assertEqual(ix.count(old.db),len(segments))
        old.prune(self.today,1)
        self.assertEqual(ix.count(old.db),1)
        old.db.execute("UPDATE notes SET body='different'")
        self.assertEqual(ix.count(old.db),0)
        self.assertFalse(ix.valid(old.db,segments))
        self.assertEqual(len(ix.plan(old.db,{"notes"},self.first,self.last)),1)

    def test_invalid_vectors_and_stale_preview(self):
        memory.note(self.db,"t","a"*481)
        plan=ix.plan(self.db,{"notes"},self.first,self.last)
        self.assertEqual([p.pos for p in plan],[0,400])
        for vals in ([[1,2]],[[1,2],[0,0]],[[1,2],[1]],[[1,2],[float("nan"),1]]):
            with self.assertRaises(ValueError):
                ix.commit(self.db,plan,vals)
        self.assertEqual(ix.count(self.db),0)
        self.store.delete()
        with self.assertRaises(ValueError):
            ix.commit(self.db,plan,[[1,0],[1,0]])

    def test_followup_and_contradictions(self):
        memory.note(self.db,"测试","#星桥 验证未通过，需要联调")
        memory.note(self.db,"测试","#星桥 验证通过，需要出报告")
        memory.note(self.db,"无关","需要完成")
        result=kb.search(self.db,"有哪些待办？",["notes"],context=["今天 #星桥 有哪些进展"])
        self.assertEqual(len(result.hits),2)
        self.assertEqual(result.groups[0].first,self.last)
        self.assertIn("冲突",kb.conflicts(result.hits))
        self.assertFalse(kb.search(self.db,"昨天有哪些待办",["notes"],context=result.context).hits)

    def test_indexed_ui_only_sends_question(self):
        from knowledge_page import KnowledgePage,Preview
        from index_dialog import IndexDialog
        app=QApplication.instance() or QApplication([])
        self.seed()
        host=SimpleNamespace(store=self.store)
        k=KnowledgePage(host)
        self.addCleanup(k.deleteLater)
        self.addCleanup(k.lock)
        dialog=IndexDialog(k)
        self.addCleanup(dialog.deleteLater)
        def reply(url,raw,key,**kwargs):
            return {"embeddings":[[1,0] if "异地副本" in x else [0,1] for x in json.loads(raw)["input"]]}
        with patch("windows.unlocked",return_value=True),patch("assistant_page.request_model",side_effect=reply) as post:
            dialog.prepare()
            scan_deadline=time.monotonic()+5
            while dialog.scanner is not None and time.monotonic()<scan_deadline:
                dialog.poll()
            self.assertIsNone(dialog.scanner)
            self.assertEqual(dialog.batches.count(),2)
            post.assert_not_called()
            dialog.start()
            stop=time.monotonic()+5
            while dialog.out is not None and time.monotonic()<stop:
                dialog.poll()
                time.sleep(.01)
            self.assertEqual(post.call_count,2)
            self.assertTrue(ix.count(self.db)>24)
            k.query.setText("近30天 周会")
            k.search()
            d=Preview(k,k.hits,True)
            self.addCleanup(d.deleteLater)
            d.prepare()
            self.assertEqual(json.loads(d.pending)["input"],[k.query.text()])
            d.submit()
            while k.job and time.monotonic()<stop:
                k.poll()
                time.sleep(.01)
            self.assertIn("语义排序",k.status.text())
            k.more()
            self.assertTrue(k.context)
            k.lock()
            self.assertFalse(k.context)
            self.assertEqual(post.call_count,3)
            app.processEvents()
