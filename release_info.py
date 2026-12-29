"""Shared metadata for the two Gradle projects and Windows release tools."""
from pathlib import Path
import re

ROOT = Path(__file__).resolve().parent


def read_version(path):
    lines = path.read_text(encoding="ascii").splitlines()
    values = dict(line.split("=", 1) for line in lines)
    if len(lines) != 3 or values.keys() != {"version", "androidCode", "windowsRevision"}:
        raise ValueError("Expected three distinct release properties")
    version = values["version"]
    if not re.fullmatch(r"(?:0|[1-9][0-9]*)(?:\.(?:0|[1-9][0-9]*)){2}", version):
        raise ValueError("Expected a stable major.minor.patch version")
    if not all(re.fullmatch(r"[1-9][0-9]*", values[k]) for k in ("androidCode", "windowsRevision")):
        raise ValueError("Expected positive build numbers")
    code = int(values["androidCode"])
    windows = (*map(int, version.split(".")), int(values["windowsRevision"]))
    if max(windows) > 65535 or code > 2100000000:
        raise ValueError("Release number exceeds platform range")
    return version, code, windows


VERSION, ANDROID_CODE, WINDOWS = read_version(ROOT / "release.properties")
FILE_VERSION = ".".join(map(str, WINDOWS))


def windows_resources(directory):
    directory.mkdir(parents=True, exist_ok=True)
    template = (ROOT / "packaging/windows.version").read_text(encoding="utf-8")
    (directory / "windows.version").write_text(
        template.format(version=VERSION, product=WINDOWS, file=FILE_VERSION), encoding="utf-8")
    (directory / "AssemblyInfo.cs").write_text(
        f'using System.Reflection;\n[assembly: AssemblyVersion("{FILE_VERSION}")]\n'
        f'[assembly: AssemblyInformationalVersion("{VERSION}")]\n', encoding="ascii")


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("--windows", action="store_true")
    parser.add_argument("--tag")
    args = parser.parse_args()
    if args.tag is not None and args.tag != f"v{VERSION}":
        parser.error("Tag does not match release.properties")
    if args.windows:
        windows_resources(ROOT / "build")
    print(VERSION)
