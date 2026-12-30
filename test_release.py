"""Stable release checks run before either package is built."""
import importlib.util
import unittest
from tempfile import TemporaryDirectory
import subprocess
import sys
import release_info
from pathlib import Path

from collection import VERSION, TRIAL_PROFILE

ROOT = Path(__file__).resolve().parent


def read(path):
    return (ROOT / path).read_text(encoding="utf-8")


class ReleaseChecks(unittest.TestCase):
    def test_version_and_resources(self):
        self.assertEqual(VERSION, "2.4.0")
        self.assertEqual(release_info.ANDROID_CODE, 15)
        self.assertEqual(release_info.WINDOWS, (2, 4, 0, 6))
        self.assertEqual(TRIAL_PROFILE, "LifeTrace-1.6.1-Trial")
        with TemporaryDirectory() as tmp:
            release_info.windows_resources(Path(tmp))
            pe = (Path(tmp) / "windows.version").read_text()
            setup = (Path(tmp) / "AssemblyInfo.cs").read_text()
            self.assertIn(f"StringStruct('ProductVersion', '{VERSION}')", pe)
            self.assertIn("flags=0x0", pe)
            self.assertIn(f'AssemblyInformationalVersion("{VERSION}")', setup)
            self.assertIn(release_info.FILE_VERSION, setup)

    def test_stable_release_requires_matching_tag(self):
        for tag, valid in [(f"v{VERSION}", True), ("v2.0.0-rc.1", False), ("v2.2.0", False), ("v2.3.0", False)]:
            result = subprocess.run([sys.executable, ROOT / "release_info.py", "--tag", tag],
                                    capture_output=True, timeout=15)
            self.assertEqual(result.returncode == 0, valid)
        ci = read(".github/workflows/ci.yml")
        self.assertIn('release_info.py --tag "$GITHUB_REF_NAME"', ci)
        self.assertIn('--verify-tag --draft', ci)
        self.assertNotIn('--prerelease', ci)

    def test_invalid_properties(self):
        with TemporaryDirectory() as tmp:
            path = Path(tmp) / "bad.properties"
            for bad in ("2.0.0-rc.1", "99999.1.1", "02.0.0", "2.0.0/other"):
                path.write_text(f"version={bad}\nandroidCode=11\nwindowsRevision=2", encoding="ascii")
                with self.assertRaises(ValueError):
                    release_info.read_version(path)

    def test_mobile_versions_and_signing_inputs(self):
        for project in ("android-bridge", "watch-recorder"):
            gradle = read(project + "/build.gradle")
            self.assertIn("file('../release.properties')", gradle)
            self.assertIn("versionCode metadata.getProperty('androidCode')", gradle)
            self.assertIn("versionName metadata.getProperty('version')", gradle)
        self.assertIn("$metadata.androidCode", read("android-bridge/build-local.ps1"))

    def test_mixed_edition_apks_are_rejected(self):
        spec = importlib.util.spec_from_file_location("lt_bundle", ROOT / "packaging/bundle.py")
        bundle = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(bundle)
        for suffix, minimum in (("", 34), (".watch", 26)):
            package = "local.lifetrace" + suffix
            valid = (f"package: name='{package}' versionCode='{release_info.ANDROID_CODE}' versionName='{VERSION}'\n"
                     f"minSdkVersion:'{minimum}'\ntargetSdkVersion:'34'\n")
            bundle.check_manifest(valid, package, minimum)
            bundle.check_manifest(valid.replace("minSdkVersion", "sdkVersion"), package, minimum)
            for invalid in ("", valid.replace(package, package + ".other"),
                            valid.replace("versionCode='15'", "versionCode='14'"), valid.replace(VERSION, "1.8"),
                            valid.replace("minSdkVersion:", "other:"), valid.replace("'34'", "'35'")):
                with self.subTest(report=invalid), self.assertRaises(ValueError):
                    bundle.check_manifest(invalid, package, minimum)
