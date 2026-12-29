"""Assemble only audited release files. Never include signing material or local models."""
import hashlib
from pathlib import Path
import argparse
import re
import subprocess
import sys
from zipfile import ZipFile, ZIP_DEFLATED

ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/"dist"
if __name__ == "__main__":
    sys.path.insert(0, str(ROOT))
from release_info import ANDROID_CODE, VERSION


def check_manifest(report, package, minimum):
    """Reject a valid APK for a different app, SDK or release."""
    package_line = re.search(r"^package: (.*)$", report, re.MULTILINE)
    fields = dict(re.findall(r"(\w+)='([^']*)'", package_line[1])) if package_line else {}
    if (fields.get("name") != package or fields.get("versionCode") != str(ANDROID_CODE)
            or fields.get("versionName") != VERSION
            or not {f"minSdkVersion:'{minimum}'", f"sdkVersion:'{minimum}'"}.intersection(report.splitlines())
            or "targetSdkVersion:'34'" not in report.splitlines()):
        raise ValueError(f"Expected {package} {VERSION} ({ANDROID_CODE}), min SDK {minimum}, target 34")



def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream,"sha256").hexdigest()


APPS = (
    ("Bridge", "local.lifetrace", 34, "android-bridge"),
    ("Watch", "local.lifetrace.watch", 26, "watch-recorder"),
)


def verify_gradle(tools):
    for _, package_id, minimum, project in APPS:
        apk, = (ROOT / project / "build/outputs/apk/debug").glob("*.apk")
        subprocess.run([tools / "apksigner", "verify", apk], check=True)
        report = subprocess.check_output([tools / "aapt2", "dump", "badging", apk], encoding="utf-8")
        check_manifest(report, package_id, minimum)
        print(package_id, VERSION, "manifest and signature verified")


def checksum(path):
    path.with_name(path.name + ".sha256").write_bytes(
        f"{digest(path)}  {path.name}\n".encode("ascii"))


def source_archive():
    OUT.mkdir(exist_ok=True)
    # Archive the committed tree only. Refuse to mislabel a different checkout.
    committed = subprocess.check_output(["git", "show", "HEAD:release.properties"], cwd=ROOT)
    if committed.splitlines() != (ROOT / "release.properties").read_bytes().splitlines():
        raise ValueError("Commit the release metadata before archiving")
    output = OUT / f"LifeTrace-v{VERSION}-source.zip"
    subprocess.run(["git", "archive", "--format=zip", f"--prefix=LifeTrace-v{VERSION}/",
                    f"--output={output}", "HEAD"], cwd=ROOT, check=True)
    with ZipFile(output) as archive:
        if archive.testzip() is not None:
            raise ValueError("Source archive failed verification")
    checksum(output)
    print(output.name, "verified")


def package(android):
    suffix="Windows-Android" if android else "Windows-x64"
    output=OUT/f"LifeTrace-v{VERSION}-{suffix}.zip"
    members={name: OUT/name for name in ["LifeTrace.exe","LifeTrace-Setup.exe","LifeTrace-MCP.exe"]}
    if android:
        aapt = ROOT / "android-bridge/build/aapt2.exe"
        for app, package_id, minimum, _ in APPS:
            name = f"LifeTrace-{app}-debug.apk"
            report = subprocess.check_output([aapt, "dump", "badging", OUT/name], encoding="utf-8")
            check_manifest(report, package_id, minimum)
            members[name]=OUT/name
    for name in ("README.md","RELEASE_CHECKLIST.md","RELEASE_NOTES.md","RC_CHECKLIST.md","CHANGELOG.md","API.md","DATABASE.md","ARCHITECTURE.md","ROADMAP.md",
                 "memory_guide.md","capture_guide.md","migration_guide.md","recall_guide.md","entities_guide.md","storage_guide.md","audio_evidence.md","audio.md","数据中心接入与联调.md","adapters.md","android-bridge/README.md",
                 "navigation_guide.md","event_memory_guide.md","review_sources_guide.md","memory_tasks_guide.md",
                 "long_memory_alpha2_guide.md","sync_device_guide.md","search_theme_guide.md","ui_beta_guide.md",
                 "evidence_report_guide.md","entity_trends_guide.md","mcp_memory_guide.md",
                 "audio_segments_guide.md","project_review_guide.md",
                 "examples/windows-activity.v1.jsonl","examples/hub/events.jsonl","examples/hub/phone.csv",
                 "examples/hub/health.csv","packaging/prepare-speech.ps1","packaging/先读我.md"):
        members[name.removeprefix("packaging/")]=ROOT/name
    checks={name:digest(path) for name,path in members.items()}
    pending=output.with_suffix(".tmp")
    with ZipFile(pending,"w",ZIP_DEFLATED) as z:
        for name,path in members.items():
            z.write(path,name)
        z.writestr("SHA256SUMS.txt","".join(f"{sha}  {name}\n" for name,sha in checks.items()).encode())
    with ZipFile(pending) as z:
        for name,sha in checks.items():
            with z.open(name) as stream:
                if hashlib.file_digest(stream,"sha256").hexdigest()!=sha:
                    raise RuntimeError("Package mismatch: "+name)
    pending.replace(output)
    checksum(output)
    print(output.name,"verified",len(members),"files")


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    mode = parser.add_mutually_exclusive_group()
    mode.add_argument("--source", action="store_true")
    mode.add_argument("--installer", action="store_true")
    mode.add_argument("--android", action="store_true")
    mode.add_argument("--verify-gradle", type=Path, metavar="SDK_BUILD_TOOLS")
    args = parser.parse_args()
    if args.source:
        source_archive()
    elif args.installer:
        checksum(OUT / "LifeTrace-Setup.exe")
    elif args.verify_gradle:
        verify_gradle(args.verify_gradle)
    else:
        package(args.android)
