"""Assemble only audited release files. Never include signing material or local models."""
import hashlib
from pathlib import Path
import argparse
from zipfile import ZipFile, ZIP_DEFLATED

ROOT=Path(__file__).resolve().parents[1]
OUT=ROOT/"dist"


def digest(path):
    with path.open("rb") as stream:
        return hashlib.file_digest(stream,"sha256").hexdigest()


def package(android):
    suffix="Windows-Android" if android else "Windows-x64"
    output=OUT/f"LifeTrace-v1.9-{suffix}.zip"
    members={name: OUT/name for name in ["LifeTrace.exe","LifeTrace-Setup.exe"]}
    if android:
        for name in ("LifeTrace-Bridge-debug.apk","LifeTrace-Watch-debug.apk"):
            members[name]=OUT/name
    for name in ("README.md","CHANGELOG.md","API.md","DATABASE.md","ARCHITECTURE.md","ROADMAP.md",
                 "memory_guide.md","capture_guide.md","migration_guide.md","recall_guide.md","entities_guide.md","storage_guide.md","audio_evidence.md","audio.md","数据中心接入与联调.md","adapters.md","android-bridge/README.md",
                 "navigation_guide.md","event_memory_guide.md","review_sources_guide.md","memory_tasks_guide.md",
                 "long_memory_alpha2_guide.md","sync_device_guide.md","search_theme_guide.md","ui_beta_guide.md",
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
    output.with_suffix(".zip.sha256").write_text(digest(output)+"  "+output.name+"\n",encoding="ascii")
    print(output.name,"verified",len(members),"files")


if __name__=="__main__":
    parser=argparse.ArgumentParser()
    parser.add_argument("--android",action="store_true")
    package(parser.parse_args().android)
