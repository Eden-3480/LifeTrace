"""Exercise the actual Windows entry point with a disposable profile and file lock."""
import os
from pathlib import Path
import subprocess
import sys
import tempfile
import unittest


class Startup(unittest.TestCase):
    def test_normal_launch_exclusive_lock_and_reopen(self):
        program = """
from pathlib import Path
import os
import main

class Probe(main.Window):
    def show(self):
        super().show()
        lock = main.QLockFile(str(Path(os.environ["LOCALAPPDATA"])/"LifeTrace"/"app.lock"))
        if self.recording or lock.tryLock(0):
            raise AssertionError("expected a paused, exclusively locked session")
        main.QTimer.singleShot(0, self.close)

main.Window = Probe
raise SystemExit(main.main())
"""
        with tempfile.TemporaryDirectory() as temp:
            env = dict(os.environ, LOCALAPPDATA=temp, QT_QPA_PLATFORM="offscreen")
            for _ in range(2):
                subprocess.run([sys.executable, "-c", program], env=env,
                               cwd=Path(__file__).resolve().parent, timeout=45, check=True)
                self.assertFalse((Path(temp)/"LifeTrace"/"app.lock").exists())
