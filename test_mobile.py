"""Offline JVM regression checks. All recordings are synthetic."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
import xml.etree.ElementTree as ET

ROOT = Path(__file__).resolve().parent / "android-bridge"
SRC = ROOT / "src/main/java/local/lifetrace"


class MobileTests(unittest.TestCase):
    def test_no_background_microphone_or_health_access(self):
        app = ET.parse(ROOT / "src/main/AndroidManifest.xml")
        attr = "{http://schemas.android.com/apk/res/android}"
        permissions = {p.get(attr + "name") for p in app.findall("uses-permission")}
        self.assertNotIn("android.permission.RECORD_AUDIO", permissions)
        self.assertNotIn("android.permission.health.READ_HEALTH_DATA_IN_BACKGROUND", permissions)
        self.assertIn("android.permission.POST_NOTIFICATIONS", permissions)
        service, = app.findall("application/service")
        self.assertEqual(service.get(attr + "foregroundServiceType"), "dataSync")
        self.assertEqual(service.get(attr + "exported"), "false")

    @unittest.skipUnless(shutil.which("javac") and shutil.which("java"), "JDK required")
    def test_batch_and_background_controls(self):
        with tempfile.TemporaryDirectory() as out:
            subprocess.run(["javac", "--release", "17", "-encoding", "UTF-8", "-d", out,
                            SRC / "Transport.java", SRC / "MediaUpload.java", SRC / "SyncPolicy.java",
                            SRC / "AudioQueue.java", SRC / "Sessions.java", ROOT / "checks/MobileCheck.java"], check=True, timeout=45)
            subprocess.run(["java", "-cp", out, "local.lifetrace.MobileCheck"], check=True, timeout=20)
