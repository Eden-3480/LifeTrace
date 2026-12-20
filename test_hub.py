from datetime import date,timedelta
from pathlib import Path
import os
import tempfile
import time
import unittest
from unittest.mock import patch
import hub
from activity import Store
from vault import Vault
import archive_page
import assistant_page

os.environ.setdefault("QT_QPA_PLATFORM","offscreen")


class HubTests(unittest.TestCase):
    def setUp(self):
        self.day=date.today().isoformat()
        self.events=hub.demo(date.today())
        self.rows=hub.stage(self.events,self.day,self.day)[0]
        self.s=Store(":memory:")
        self.addCleanup(self.s.db.close)

    def test_import(self):
        self.assertEqual(hub.commit(self.s.db,self.rows),11)
        self.assertEqual(hub.commit(self.s.db,self.rows),0)
        t=int(hub.instant(self.events[6]["start"]).timestamp())
        self.s.save("sample","code.exe",t,t+3600,480)
        timeline=hub.timeline(self.s.db,self.day,self.day)
        self.assertEqual(len(timeline),12)
        a,b=hub.summary(timeline)
        self.assertEqual([v for _,v in a],["01:10:00","00:30:00","00:45:00","¥21.70"])
        self.assertIn("4,630","\n".join(b))
        self.assertIn("7 小时 35 分","\n".join(b))
        self.s.delete(self.day)
        self.assertFalse(hub.timeline(self.s.db,self.day,self.day))

    def test_optional_sources(self):
        self.events[6]["data"]["path"]="D:/private/secret.wav"
        hub.commit(self.s.db,hub.stage(self.events,self.day,self.day,True)[0])
        def docs(flags):
            return "\n".join(assistant_page.documents(self.s.db,[self.day]*2,flags))
        self.assertFalse(docs([True,True,True]))
        audio=docs([False]*6+[True])
        self.assertIn("课程实验",audio)
        self.assertNotIn("secret.wav",audio)
        self.assertNotIn("餐厅",audio)
        self.assertIn("餐厅",docs([False]*5+[True,False]))
        self.s.prune(date.today()+timedelta(days=31),30)
        self.assertFalse(docs([True]*7))

    def test_conflict(self):
        hub.commit(self.s.db,self.rows[-1:])
        self.events[-1]["data"]["amount_fen"]=5
        with self.assertRaises(ValueError):
            hub.commit(self.s.db,hub.stage(self.events,self.day,self.day)[0])
        self.assertEqual(len(hub.timeline(self.s.db,self.day,self.day)),1)

    def test_validation(self):
        for index,key,value in [(0,"value",float("nan")),(0,"unit","kcal"),(6,"path","file.exe"),
                                (-1,"amount_fen",0.01),(-1,"direction","???")]:
            e=hub.demo(date.today())[index]
            e["data"][key]=value
            with self.assertRaises(ValueError):
                hub.validate(e)
        self.assertEqual(hub.stage(self.events,"2099-01-01","2099-01-01"),([],11))

    def test_storage(self):
        with tempfile.TemporaryDirectory() as folder:
            path=Path(folder)
            store=Vault(path)
            hub.commit(store.db,self.rows)
            store.flush()
            self.assertNotIn("校园餐厅".encode(),store.path.read_bytes())
            store.db.close()
            store=Vault(path)
            count,_=archive_page.backup(store,path,"example-12345")
            self.assertEqual(count,11)
            store.db.close()
            archive_page.backup(self.s,path,"example-12345",restore=True)
            self.assertEqual(len(hub.timeline(self.s.db,self.day,self.day)),11)

    def test_gui(self):
        import main
        app=main.QApplication.instance() or main.QApplication([])
        w=main.Window(Store(":memory:"))
        w.timer.stop()
        w.maintenance.stop()
        page=w.hub
        page.mode.setChecked(True)
        self.assertFalse(page.pick.isEnabled())
        self.assertEqual(page.grid.rowCount(),12)
        page.mode.setChecked(False)
        self.assertFalse(page.rows)
        with tempfile.TemporaryDirectory() as folder:
            p=Path(folder)/"test.jsonl"
            p.write_text("\n".join(map(hub.dump,self.events)),encoding="utf-8")
            for allow in [False,True,True]:
                with patch.object(w,"confirm",return_value=allow):
                    page.begin(p)
                    deadline=time.monotonic()+8
                    while page.busy() and time.monotonic()<deadline:
                        app.processEvents()
                        time.sleep(.01)
                self.assertFalse(page.busy())
                self.assertEqual(len(page.rows),11 if allow else 0)
            page.search.setText("课程实验")
            page.apply()
            self.assertEqual(len(page.filtered),1)
        w.close()
