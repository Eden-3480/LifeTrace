"""RC release checks run before either package is built."""
import importlib.util
import unittest
from pathlib import Path

from collection import VERSION, TRIAL_PROFILE

ROOT = Path(__file__).resolve().parent


def read(path):
    return (ROOT / path).read_text(encoding="utf-8")


class ReleaseChecks(unittest.TestCase):
    def test_desktop_and_ci_ship_the_same_candidate(self):
        self.assertEqual(VERSION, "2.0.0-rc.1")
        self.assertEqual(TRIAL_PROFILE, "LifeTrace-1.6.1-Trial")
        self.assertIn(f'AssemblyInformationalVersion("{VERSION}")', read("packaging/Setup.cs"))
        self.assertIn(f'LifeTrace {VERSION}', read("packaging/Setup.cs"))
        self.assertIn(f"StringStruct('ProductVersion', '{VERSION}')", read("packaging/windows.version"))
        ci = read(".github/workflows/ci.yml")
        self.assertIn(f"refs/tags/v{VERSION}'", ci)
        self.assertIn(f"dist/LifeTrace-v{VERSION}-Windows-x64.zip.sha256", ci)

    def test_mobile_versions_and_signing_inputs(self):
        for project in ("android-bridge", "watch-recorder"):
            gradle = read(project + "/build.gradle")
            self.assertIn("versionCode 10", gradle)
            self.assertIn(f"versionName '{VERSION}'", gradle)
        self.assertIn(f'android:versionCode="10" android:versionName="{VERSION}"',
                      read("android-bridge/build-local.ps1"))

    def test_mixed_edition_apks_are_rejected(self):
        spec = importlib.util.spec_from_file_location("lt_bundle", ROOT / "packaging/bundle.py")
        bundle = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(bundle)
        for suffix, minimum in (("", 34), (".watch", 26)):
            package = "local.lifetrace" + suffix
            valid = (f"package: name='{package}' versionCode='10' versionName='{VERSION}'\n"
                     f"minSdkVersion:'{minimum}'\ntargetSdkVersion:'34'\n")
            bundle.check_manifest(valid, package, minimum)
            bundle.check_manifest(valid.replace("minSdkVersion", "sdkVersion"), package, minimum)
            for invalid in ("", valid.replace(package, package + ".other"),
                            valid.replace("'10'", "'9'"), valid.replace(VERSION, "1.8"),
                            valid.replace("minSdkVersion:", "other:"), valid.replace("'34'", "'35'")):
                with self.subTest(report=invalid), self.assertRaises(ValueError):
                    bundle.check_manifest(invalid, package, minimum)
