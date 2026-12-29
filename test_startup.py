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
            for _ in range(2):
                self.run_probe(program, temp)
                self.assertFalse((Path(temp)/"LifeTrace"/"app.lock").exists())

    def test_damaged_vault_only_recovers_after_confirmation(self):
        program = """
from contextlib import closing
from pathlib import Path
import os
from unittest.mock import patch
import main
from activity import Store
from vault import Vault, protect

root = Path(os.environ['LOCALAPPDATA']) / 'LifeTrace'
root.mkdir()
with closing(Store(':memory:').db) as original:
    (root / 'activity.ltdata').write_bytes(protect(original.serialize()))
with closing(Vault(root).db):
    pass
live = root / 'activity.ltdata'
live.write_bytes(b'broken-test-database')

class Probe(main.Window):
    def show(self):
        super().show()
        assert not self.recording and not self.store.get('auto_start', True)
        main.QTimer.singleShot(0, self.close)

main.Window = Probe
app = main.QApplication([])
with patch.object(main, 'QApplication', wraps=main.QApplication) as application:
    application.return_value = app
    with patch.object(main.QMessageBox, 'question', return_value=main.QMessageBox.No) as ask:
        assert main.main() == 1 and ask.call_count == 1
    assert live.read_bytes() == b'broken-test-database'
    assert not list(root.glob('activity.unreadable-*.ltdata'))
    assert not (root / 'app.lock').exists()
    with patch.object(main.QMessageBox, 'question', return_value=main.QMessageBox.Yes) as ask:
        with patch.object(main.QMessageBox, 'information'):
            assert main.main() == 0 and ask.call_count == 1
assert live.read_bytes() != b'broken-test-database'
assert [p.read_bytes() for p in root.glob('activity.unreadable-*.ltdata')] == [b'broken-test-database']
"""
        with tempfile.TemporaryDirectory() as temp:
            self.run_probe(program, temp)

    def test_upgrade_and_trial_begin_paused_without_crossing_profiles(self):
        program = """
from contextlib import closing
from pathlib import Path
import os
from unittest.mock import patch
import main
from activity import Store
from vault import Vault, protect

local = Path(os.environ['LOCALAPPDATA'])
personal = local / 'LifeTrace'
personal.mkdir()
with closing((old := Store(':memory:')).db):
    old.set(auto_start=True, started_once=True, device='formal-profile')
    (personal / 'activity.ltdata').write_bytes(protect(old.db.serialize()))
before = (personal / 'activity.ltdata').read_bytes()

trial = local / main.TRIAL_PROFILE
trial.mkdir()
trial_store = Vault(trial)
with closing(trial_store.db):
    trial_store.set(device='trial-profile')
    trial_store.flush()

class Probe(main.Window):
    def start_recording(self, **kwargs):
        if kwargs != {'automatic': True}:
            os._exit(3)
        automatic.append(self.store.device)

    def show(self):
        super().show()
        assert not self.recording and self.store.device == device
        main.QTimer.singleShot(10, self.close)

main.Window = Probe
app = main.QApplication([])
automatic = []
with patch.object(main, 'QApplication', wraps=main.QApplication) as application:
    application.return_value = app
    device = 'trial-profile'
    assert main.main(trial=True) == 0
    assert automatic == []
    trial_store = Vault(trial)
    with closing(trial_store.db):
        trial_store.set(auto_start=True, started_once=True)
        trial_store.flush()
    assert main.main(trial=True) == 0
    assert automatic == ['trial-profile']
    assert (personal / 'activity.ltdata').read_bytes() == before
    device = 'formal-profile'
    assert main.main() == 0
    assert automatic == ['trial-profile']
    assert (personal / 'activity.pre-2.0.ltdata').read_bytes() == before
"""
        with tempfile.TemporaryDirectory() as temp:
            self.run_probe(program, temp)

    def run_probe(self, program, temp):
        env = dict(os.environ, LOCALAPPDATA=temp, QT_QPA_PLATFORM="offscreen")
        subprocess.run([sys.executable, "-c", program], env=env,
                       cwd=Path(__file__).resolve().parent, timeout=45, check=True)
