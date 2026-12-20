from datetime import datetime, timezone
import hashlib
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest
from unittest.mock import patch
import wave

from hub_audio import recording, suggested_start, play


class AudioTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.path = Path(folder.name) / "手表_20261218_235959.wav"
        with wave.open(str(self.path), "wb") as wav:
            wav.setparams((1, 2, 8000, 0, "NONE", ""))
            wav.writeframes(bytes(32000))
        self.start = datetime(2026, 12, 18, 23, 59, 59, tzinfo=timezone.utc)

    def test_metadata(self):
        self.assertEqual(suggested_start(self.path), self.start.replace(tzinfo=None).astimezone())
        self.path.with_suffix(".srt").write_text("1\n00:00:00,000 --> 00:00:01,000\n测试\n123", encoding="utf-8-sig")
        item = recording(self.path, self.start, "A")
        self.assertEqual(item["data"], dict(duration_ms=2000, path=str(self.path.resolve()), title=self.path.name, transcript="测试\n123"))
        self.assertEqual(item["end"], "2026-12-19T00:00:01+00:00")
        self.assertEqual(item["id"], hashlib.sha256(self.path.read_bytes()).hexdigest())
        self.path.with_suffix(".txt").write_text("优先", encoding="gb18030")
        self.assertEqual(recording(self.path, self.start, "A")["data"]["transcript"], "优先")
        with self.assertRaises(ValueError):
            recording(self.path, datetime.now(), "A")

    def test_amr(self):
        path = self.path.with_name("sample.amr")
        path.write_bytes(b"#!AMR\n" + (b"\x04" + bytes(12)) * 50)
        os.utime(path, (1800000000, 1800000000))
        self.assertEqual(suggested_start(path).timestamp(), 1799999999)
        path.write_bytes(b"#!AMR\n\x04")
        with self.assertRaises(ValueError):
            recording(path, self.start, "A")

    @patch("os.startfile", create=True)
    def test_play(self, launch):
        for invalid in (self.path.with_suffix(".exe"), "//example.org/share/test.mp3",
                        "https://example.org/test.wav", "file:sample.mp3"):
            with self.assertRaises(ValueError):
                play(None, invalid)
        launch.assert_not_called()
        play(None, self.path)
        launch.assert_called_once_with(str(self.path.resolve()), "open")

    @unittest.skipUnless(shutil.which("ffmpeg"), "optional encoder")
    def test_compressed(self):
        for suffix in ("m4a", "mp3", "aac", "flac", "ogg", "opus"):
            with self.subTest(suffix=suffix):
                path = self.path.with_suffix("." + suffix)
                subprocess.run(["ffmpeg", "-loglevel", "error", "-i", str(self.path), "-ar", "48000", str(path)], check=True)
                self.assertAlmostEqual(recording(path, self.start, "A")["data"]["duration_ms"], 2000, delta=100)
