"""Synthetic activity, simulated day and unclean shutdown. Never sample the desktop."""
from datetime import date,datetime,timedelta
import os
from pathlib import Path
import tempfile
import unittest
from unittest.mock import patch

os.environ.setdefault("QT_QPA_PLATFORM","offscreen")
from activity import Store,Tracker
from collection import EXCLUDE
from capture_health import daily, Session
from vault import Vault


class Health(unittest.TestCase):
    def test_simulated_full_day_exclusion_idle_sleep(self):
        s=Store(":memory:")
        self.addCleanup(s.db.close)
        tr=Tracker(s)
        tr.mode=EXCLUDE
        tr.excluded={"private.exe"}
        start=1767225600
        for t in range(0,86401,2):
            if 36000<=t<39600:
                continue
            idle=t-18000 if 18000<=t<21600 else 0
            app="private.exe" if 7200<=t<10800 else "synthetic.exe"
            tr.sample(start+t,t,0,app,idle)
        report=daily(s.db,date(2026,1,1),datetime(2026,1,2))
        self.assertEqual(report.recorded,86400-3600-3300-3602)
        self.assertEqual(report.gaps,((7200,10800),(18300,21600),(35998,39600)))
        self.assertEqual([n for n,_ in report.apps],["synthetic.exe"])

    def test_local_day_clipped_union_and_volatile_reasons(self):
        s=Store(":memory:")
        self.addCleanup(s.db.close)
        now=datetime(2026,1,1,9)
        for i in range(2):
            s.save(str(i),"a.exe",1767225600,1767227400,480)
        r=daily(s.db,now.date(),now)
        self.assertEqual((r.recorded,r.last,r.gaps),(1800,30600,((0,28800),(30600,32400))))
        session=Session(s)
        session.changes.clear()
        session.mark("空闲中",now-timedelta(minutes=10))
        self.assertIn("00:10:00",session.hint(now.date(),30600,32400,now))
        self.assertNotIn("空闲中",str(s.get("capture_open",None)))

    def test_encrypted_interrupted_and_clean_restart(self):
        with tempfile.TemporaryDirectory() as folder:
            profile=Path(folder)
            s=Vault(profile)
            session=Session(s)
            self.assertFalse(session.interrupted)
            session.start()
            s.db.close()  # no clean stop
            s=Vault(profile)
            session=Session(s)
            self.assertTrue(session.interrupted)
            self.assertFalse(session.active)
            self.assertEqual(s.rows(date.today().isoformat()),[])
            session.start()
            session.finish()
            s.db.close()
            s=Vault(profile)
            self.assertFalse(Session(s).interrupted)
            s.db.close()

    def test_dashboard_and_demo_isolation(self):
        import main
        app=main.QApplication.instance() or main.QApplication([])
        s=Store(":memory:")
        s.set(capture_open=True)
        w=main.Window(s)
        self.addCleanup(w.quit_app)
        w.timer.stop()
        w.show()
        app.processEvents()
        self.assertIn("上次中断",w.home.capture.text())
        w.home.inspect.click()
        self.assertTrue(w.health_details.isVisible())
        w.lock_tools()
        self.assertIsNone(w.health_details)
        w.home.mode.setChecked(True)
        self.assertTrue(w.home.capture.isHidden())
        w.home.mode.setChecked(False)
        with patch("windows.unlocked",return_value=True),patch("windows.current",return_value=(None,0)):
            w.start_recording()
            self.assertNotIn("上次中断",w.home.capture.text())
            w.stop()
        self.assertFalse(s.get("capture_open",False))
