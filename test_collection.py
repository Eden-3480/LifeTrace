from pathlib import Path
from datetime import date
import tempfile
import unittest
from unittest.mock import patch

from activity import Store, Tracker
from collection import ALL, EXCLUDE, SELECTED, capture_mode, retention_start
from vault import Vault


class CollectionTests(unittest.TestCase):
    def test_modes_switch_and_explicit_empty_legacy(self):
        store = Store(":memory:")
        self.addCleanup(store.db.close)
        self.assertEqual(capture_mode(store), ALL)
        store.set(allowed=[])
        self.assertEqual(capture_mode(store), SELECTED)
        tracker = Tracker(store)
        tracker.mode = ALL
        start = 1798272000
        tracker.sample(start,0,0,"new-app.exe")
        tracker.sample(start+2,2,0,"codex.exe")
        tracker.mode = EXCLUDE
        tracker.excluded = {"excluded.exe"}
        tracker.sample(start+4,4,0,"excluded.exe")
        tracker.sample(start+6,6,0,"excluded.exe")
        tracker.mode = SELECTED
        tracker.allowed = {"known.exe"}
        tracker.sample(start+8,8,0,"unlisted.exe")
        tracker.sample(start+10,10,0,"known.exe")
        tracker.sample(start+12,12,0,None)
        actual = store.db.execute("SELECT app,end-start FROM activity_intervals ORDER BY start")
        self.assertEqual([tuple(row) for row in actual],
                         [("new-app.exe",2),("codex.exe",2),("known.exe",2)])

    def test_sleep_gap_rolls_forward_and_idle_caps_interval(self):
        store = Store(":memory:")
        self.addCleanup(store.db.close)
        tracker = Tracker(store)
        tracker.mode = ALL
        tracker.limit = 5
        start = 1798272000
        for elapsed,idle in ((0,0),(2,2),(6,6),(40,0),(42,2)):
            tracker.sample(start+elapsed,elapsed,0,"test.exe",idle)
        actual = store.db.execute("SELECT end-start FROM activity_intervals ORDER BY start")
        self.assertEqual([row[0] for row in actual],[5,2])

    def test_permanent_retention_after_encrypted_reopen(self):
        with tempfile.TemporaryDirectory() as directory:
            root = Path(directory)
            store = Vault(root)
            store.set(days=0,capture_mode=EXCLUDE,excluded=["private.exe"])
            store.save("old","test.exe",1600000000,1600000002,0)
            store.flush()
            store.db.close()
            store = Vault(root)
            store.prune(date.today(),store.get("days",30))
            self.assertEqual(store.db.execute("SELECT COUNT(*) FROM activity_intervals").fetchone()[0],1)
            self.assertEqual(capture_mode(store),EXCLUDE)
            self.assertEqual(store.get("excluded",[]),["private.exe"])
            self.assertEqual(retention_start(date.today(),0),date.min)
            store.prune(date.today(),7)
            self.assertEqual(store.db.execute("SELECT COUNT(*) FROM activity_intervals").fetchone()[0],0)
            store.db.close()


class WindowCollectionTests(unittest.TestCase):
    def setUp(self):
        from main import QApplication, Window
        self.app = QApplication.instance() or QApplication([])
        self.store = Store(":memory:")
        with patch("windows.startup_enabled",return_value=False):
            self.window = Window(self.store,startup_name="test-key")
        self.window.timer.stop()
        self.addCleanup(self.close_window)

    def close_window(self):
        if self.window.ready:
            self.window.quit_app()

    def test_save_rules_and_start_opt_in(self):
        window = self.window
        self.assertEqual(window.scope.currentData(),ALL)
        self.assertFalse(window.recording)
        window.scope.setCurrentIndex(window.scope.findData(EXCLUDE))
        window.add_app("private.exe")
        window.auto_start.setChecked(True)
        window.retention.setCurrentIndex(window.retention.findData(0))
        with patch("windows.set_startup") as set_startup, patch("windows.unlocked",return_value=True), \
             patch("windows.current",return_value=("private.exe",0)):
            window.save_config()
            self.assertFalse(window.recording)
            self.assertFalse(self.store.get("started_once",False))
            set_startup.assert_not_called()
            window.startup.setChecked(True)
            window.save_config(True)
            set_startup.assert_called_once_with("test-key",True)
            self.assertTrue(window.recording)
            self.assertTrue(self.store.get("started_once",False))
            self.assertIsNone(window.tracker.app)
            self.assertEqual(self.store.get("days",30),0)
            self.assertEqual(self.store.get("excluded",[]),["private.exe"])

    def test_midnight_prune_does_not_resurrect(self):
        from datetime import timedelta
        w=self.window
        self.store.set(days=0,retention={"local":1})
        w.day=date.today()-timedelta(days=1)
        m=(date.today()-date(1970,1,1)).days*86400
        w.tracker.sample(m-3,0,0,"x.exe")
        w.tracker.sample(m-1,2,0,"x.exe")
        w.poll()
        w.tracker.sample(m+1,4,0,"x.exe")
        self.assertIsNone(self.store.db.execute("SELECT day FROM activity_intervals WHERE day<?",(date.today().isoformat(),)).fetchone())

    def test_cancel_shortening_for_dirty_note(self):
        w=self.window
        w.retention.setCurrentIndex(w.retention.findData(7))
        with patch.object(w.library,"discard",return_value=False), patch.object(w,"confirm",return_value=True):
            w.save_config()
        self.assertEqual(self.store.get("days",30),30)

    def test_session_pause_resume_and_tray_exit(self):
        window = self.window
        with patch("windows.unlocked",return_value=True) as unlocked, \
             patch("windows.current",return_value=("new.exe",0)), \
             patch("windows.foreground_path",return_value=None), \
             patch("main.QSystemTrayIcon.isSystemTrayAvailable",return_value=True):
            window.show()
            window.start_recording()
            self.assertEqual(window.tracker.app,"new.exe")
            unlocked.return_value = False
            window.poll()
            self.assertIsNone(window.tracker.last)
            self.assertTrue(window.recording)
            unlocked.return_value = True
            window.poll()
            self.assertEqual(window.tracker.app,"new.exe")
            self.store.set(resume_session=False,close_to_tray=True)
            window.blocked = True
            window.poll()
            self.assertFalse(window.recording)
            window.close()
            self.assertFalse(window.isVisible())
            self.assertTrue(window.ready)
            window.quit_app()
            self.assertFalse(window.ready)
