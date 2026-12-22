"""Watch backlog and build identity regression checks. No device or user data."""
from pathlib import Path
import shutil
import subprocess
import tempfile
import unittest

BASE=Path(__file__).resolve().parent
WATCH=BASE/"watch-recorder/src/main/java/local/lifetrace/watch"


class WatchTests(unittest.TestCase):
    def test_keep_after_transfer(self):
        recorder=(WATCH/"Recorder.java").read_text(encoding="utf8")
        self.assertNotIn("toggle.setEnabled(last==null)", recorder)
        self.assertIn("Clips.next(", recorder)
        self.assertIn("Clips.list(", recorder)

    def test_persistent_signing(self):
        build=(BASE/"android-bridge/build-local.ps1").read_text(encoding="utf8")
        self.assertIn("ConvertFrom-SecureString",build)
        self.assertIn("Test-Path -LiteralPath $ks",build)
        self.assertNotIn('$target\\$([guid]::NewGuid()).p12',build)

    @unittest.skipUnless(shutil.which("javac") and shutil.which("java"),"JDK required")
    def test_multiple_clips(self):
        with tempfile.TemporaryDirectory() as folder:
            check=Path(folder)/"Check.java"
            check.write_text("""
                package local.lifetrace.watch;
                import java.io.*;
                public class Check {
                  public static void main(String[] args) throws Exception {
                    File root=new File(args[0]);
                    File a=Clips.next(root,1700000000000L);
                    if(!a.createNewFile()) throw new AssertionError();
                    File b=Clips.next(root,1700000000000L);
                    if(a.equals(b) || !b.createNewFile()) throw new AssertionError();
                    File ready=new File(root,a.getName().replace(".part",".m4a"));
                    if(!a.renameTo(ready)) throw new AssertionError();
                    if(Clips.next(root,1700000000000L).equals(a)) throw new AssertionError();
                    if(Clips.list(root).length!=1) throw new AssertionError();
                    if(!b.renameTo(new File(root,b.getName().replace(".part",".m4a")))) throw new AssertionError();
                    if(Clips.list(root).length!=2 || !ready.isFile()) throw new AssertionError();
                  }
                }""",encoding="utf8")
            subprocess.run(["javac","--release","17","-d",folder,WATCH/"Clips.java",check],check=True,timeout=45)
            subprocess.run(["java","-cp",folder,"local.lifetrace.watch.Check",folder],check=True,timeout=20)
