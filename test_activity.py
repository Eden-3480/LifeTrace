import os
import json
import tempfile
import unittest
from pathlib import Path
from datetime import datetime, date
from unittest.mock import patch

from activity import Store, Tracker

day = '2026-12-14'
start = int(datetime.fromisoformat(day+'T09:00:00+08:00').timestamp())


class Accounting(unittest.TestCase):
    def setUp(self):
        self.db = Store(':memory:')
        self.addCleanup(self.db.db.close)
        self.t = Tracker(self.db)
        self.t.allowed = {'code.exe','msedge.exe'}

    def feed(self,s,app="code.exe",idle=0):
        self.t.sample(start+s,s,480,app,idle)

    def test_example(self):
        for i in range(0,2640,2):
            self.feed(i,'code.exe' if i<1200 else 'msedge.exe', i-1620 if 1620<=i<2340 else 0)
        self.feed(2640,None)
        rows = self.db.events(day)
        self.assertEqual(rows,self.db.events(day))
        self.assertEqual(len({r["event_id"] for r in rows*2}),3)
        expected = [json.loads(l) for l in Path("examples/windows-activity.v1.jsonl").read_text().splitlines()]
        for record in rows+expected:
            record.pop('device_id')
            record.pop('event_id')
        self.assertEqual(rows,expected)

    def test_exclusion_gap(self):
        self.feed(0)
        self.feed(2,'private.exe')
        self.feed(4)
        self.feed(64)
        self.feed(66)
        self.assertEqual([r['end']-r['start'] for r in self.db.rows(day)],[2,2])

    def test_clock(self):
        self.feed(0)
        self.feed(2)
        with self.assertRaises(ValueError):
            self.feed(-10)
        self.assertIsNone(self.t.app)

    def test_midnight_and_retention(self):
        self.feed(53999)
        self.feed(54002)
        self.assertEqual(self.db.rows(day)[0]['end'],start+54000)
        self.assertEqual(self.db.rows('2026-12-15')[0]['start'],start+54000)
        self.db.prune(date(2026,12,15),1)
        self.assertFalse(self.db.rows(day))
        self.assertTrue(self.db.rows('2026-12-15'))

    def test_restart(self):
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/'data.db'
            db = Store(path)
            db.save("one","code.exe",start,start+4,480)
            ev = db.events(day)
            db.db.close()
            db = Store(path)
            t = Tracker(db)
            t.allowed = {"code.exe"}
            t.sample(start+304,1,480,"code.exe")
            self.assertEqual(db.events(day),ev)
            db.db.close()


class Desktop(unittest.TestCase):
    def test_desktop(self):
        os.environ["QT_QPA_PLATFORM"]="offscreen"
        os.environ["QT_QPA_FONTDIR"]=os.environ["WINDIR"]+"\\Fonts"
        import main
        a = main.QApplication.instance() or main.QApplication([])
        a.setStyle("Fusion")
        a.setStyleSheet(main.STYLE)
        db = Store(":memory:")
        w = main.Window(db)
        w.timer.stop()
        self.addCleanup(w.close)
        w.show()
        a.processEvents()
        self.assertFalse(w.recording)
        w.checks["code.exe"].setChecked(True)
        w.save_config()
        with patch("windows.unlocked",return_value=True) as lock, patch("windows.current",return_value=("code.exe",0)) as current:
            w.toggle.click()
            self.assertEqual(w.tracker.app,"code.exe")
            lock.return_value=False
            w.poll()
            self.assertIsNone(w.tracker.app)
            w.toggle.click()
            lock.return_value=True
            w.poll()
            self.assertFalse(w.recording)
            current.assert_called_once()
        for e in map(json.loads,Path("examples/windows-activity.v1.jsonl").read_text().splitlines()):
            db.save(e["event_id"],e["app_id"],*(int(datetime.fromisoformat(e[k]).timestamp()) for k in ("start_utc","end_utc")),480)
        w.tabs.setCurrentWidget(w.activity_page)
        w.calendar.setMaximumDate(main.QDate(2030,1,1))
        w.calendar.setDate(main.QDate(2026,12,14))
        a.processEvents()
        self.assertEqual(w.metrics[0].text(),"00:37:00")
        self.assertEqual(w.lines.rowCount(),3)
        if os.getenv('LIFETRACE_PREVIEW'):
            w.grab().save("preview.png")
        w.filter.setCurrentIndex(1)
        self.assertEqual(w.metrics[0].text(),"00:20:00")
        with tempfile.TemporaryDirectory() as tmp:
            path = Path(tmp)/"output.jsonl"
            with patch.object(w,"confirm",return_value=True),patch.object(main.QFileDialog,"getSaveFileName",return_value=(str(path),"")),patch.object(main.QMessageBox,"information"):
                w.export()
                self.assertEqual([json.loads(l) for l in path.read_text().splitlines()],db.events(day))
                w.remove(False)
                self.assertFalse(db.events(day))
