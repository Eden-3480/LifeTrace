import json
import os
from pathlib import Path
import unittest
from datetime import date,datetime,timedelta
from unittest.mock import patch

from activity import Store
import memory


class LibraryTests(unittest.TestCase):
    def setUp(self):
        self.s=Store(":memory:")
        self.addCleanup(self.s.db.close)
        self.db=self.s.db
        self.today=date(2026,12,14)
        self.day=self.today.isoformat()
        self.raw=Path("examples/windows-activity.v1.jsonl").read_bytes()
        self.records=memory.parse(self.raw,self.s.device,self.today,self.today)

    def test_reimport_and_overlap(self):
        self.assertEqual(memory.ingest(self.db,self.records),3)
        self.assertEqual(memory.ingest(self.db,self.records),0)
        r=self.records[0]
        self.s.save("local","code.exe",r[4],r[5],480)
        rows,_=memory.analyze(self.db,self.day,self.day)
        self.assertEqual(len(rows),4)
        self.assertEqual(memory.span(rows),37*60)
        self.assertEqual(memory.span(memory.analyze(self.db,self.day,self.day,include=False)[0]),1200)
        self.assertEqual(len(self.s.events(self.day)),1)

    def test_invalid(self):
        for bad in [b"{}",b"null",b"[",self.raw.replace(b'code.exe',b'../code.exe'),
                    self.raw.replace(b'01:20:00',b'00:10:00')]:
            with self.assertRaises(ValueError):
                memory.parse(bad,self.s.device,self.today,self.today)
        with self.assertRaises(ValueError):
            memory.parse(self.raw,"demo-pc-01",self.today,self.today)

    def test_atomic_import(self):
        r=self.records[0]
        memory.ingest(self.db,[r])
        with self.assertRaises(ValueError):
            memory.ingest(self.db,[self.records[1],(*r[:3],"other.exe",*r[4:])])
        self.assertEqual(self.db.execute("SELECT count(*) FROM archive").fetchone()[0],1)

    def test_note_tag_purge(self):
        r=self.records[0]
        self.s.save("abc","code.exe",r[4],r[5],480)
        self.db.execute("INSERT INTO tags VALUES('abc','学习','课程实验')")
        memory.note(self.db,"课程记录","数据库查询",datetime(2026,12,14))
        memory.ingest(self.db,self.records)
        rows,notes=memory.analyze(self.db,self.day,self.day,"课程")
        self.assertEqual((len(rows),len(notes)),(1,1))
        self.assertNotIn("数据库查询",memory.report(rows,notes,self.day,self.day,"课程"))
        self.s.prune(self.today+timedelta(days=2),1)
        for table in ("notes","archive","tags","activity_intervals"):
            self.assertEqual(self.db.execute(f"SELECT count(*) FROM {table}").fetchone()[0],0)

    def test_question(self):
        self.assertEqual(memory.question("近7天 VS Code 用了多久？",self.today),("2026-12-08",self.day,"code.exe"))
        self.assertEqual(memory.question("上周哪个应用用得最多",self.today),("2026-12-07","2026-12-13",""))
        with self.assertRaises(ValueError):
            memory.question("打开浏览器",self.today)


class Interface(unittest.TestCase):
    def test_library(self):
        os.environ["QT_QPA_PLATFORM"]="offscreen"
        os.environ["QT_QPA_FONTDIR"]=os.environ["WINDIR"]+"\\Fonts"
        import main
        from PySide6.QtGui import QFontDatabase
        from PySide6.QtCore import QTimer
        app=main.QApplication.instance() or main.QApplication([])
        QFontDatabase.addApplicationFont("C:/Windows/Fonts/msyh.ttc")
        app.setStyle("Fusion")
        app.setStyleSheet(main.STYLE)
        s=Store(":memory:")
        w=main.Window(s)
        w.timer.stop()
        w.show()
        app.processEvents()
        lib=w.library
        w.tabs.setCurrentWidget(lib.page)
        lib.title.setText("测试记忆")
        lib.body.setPlainText("窗口校验")
        lib.save()
        lib.body.setPlainText("第二次校验")
        lib.save()
        lib.find.setText("第二次")
        self.assertEqual(lib.items.count(),1)
        with patch.object(w,"confirm",return_value=True):
            lib.delete()
        self.assertFalse(s.db.execute("SELECT * FROM notes").fetchall())
        w.tabs.setCurrentWidget(lib.report_page)
        with patch.object(main.workspace.QInputDialog,"getText",return_value=("今天开发用了多久",True)):
            lib.ask()
        self.assertEqual(lib.term.text(),"开发")
        def check_demo():
            dlg=app.activeModalWidget()
            if dlg:
                if os.environ.get("LIFETRACE_PREVIEW"):
                    dlg.grab().save("week.png")
                dlg.accept()
        QTimer.singleShot(100,check_demo)
        w.demo()
        self.assertFalse(s.db.execute("SELECT * FROM activity_intervals").fetchall())
        if os.environ.get("LIFETRACE_PREVIEW"):
            w.tabs.setCurrentWidget(w.settings_page)
            app.processEvents()
            w.grab().save("settings.png")
        lib.term.setText("退出前查询")
        w.hub.delay.start(250)
        w.close()
        self.assertFalse(lib.delay.isActive())
        self.assertFalse(w.hub.delay.isActive())
