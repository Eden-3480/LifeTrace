"""Local watch recordings. The caller supplies the file chosen by the user."""
from datetime import datetime, timedelta
import hashlib
import os
from pathlib import Path
import re
import wave

from mutagen import File, MutagenError
from mutagen.aac import AAC

EXTENSIONS = frozenset({".wav", ".m4a", ".mp3", ".amr", ".awb", ".aac", ".flac", ".ogg", ".opus"})
_DATE = re.compile(r"(?<!\d)(20\d\d)[-_.年]?(\d\d)[-_.月]?(\d\d)[日T _.-]*(\d\d)[时_.-]?(\d\d)[分_.-]?(\d\d)(?!\d)")
_TIMING = re.compile(r"^\s*\d+:\d+:\d+[,.]\d+\s*-->\s*\d+:\d+:\d+[,.]\d+.*$")


def _local(path: Path) -> Path:
    path = Path(path)
    def validate(candidate):
        if (str(candidate).startswith(("//", "\\\\")) or ":" in str(candidate)[len(candidate.drive):]
                or candidate.suffix.lower() not in EXTENSIONS):
            raise ValueError("请选择支持的本地音频文件")
    validate(path)
    path = path.resolve()
    validate(path)
    if not path.is_file():
        raise FileNotFoundError(str(path))
    return path


def _amr_ms(path):
    # Payload bytes per frame in single-channel storage format, excluding TOC.
    with path.open("rb") as stream:
        header = stream.readline(10)
        if header == b"#!AMR\n":
            sizes = (12, 13, 15, 17, 19, 20, 26, 31, 5, 6, 5, 5, None, None, None, 0)
        elif header == b"#!AMR-WB\n":
            sizes = (17, 23, 32, 36, 40, 46, 50, 58, 60, 5, None, None, None, None, 0, 0)
        else:
            raise ValueError("无效的 AMR 文件头")
        frames = 0
        while toc := stream.read(1):
            size = sizes[(toc[0] >> 3) & 15]
            if toc[0] & 0x83 or size is None or len(stream.read(size)) != size:
                raise ValueError("AMR 音频帧损坏")
            frames += 1
    return frames * 20


def _duration(path):
    suffix = path.suffix.lower()
    try:
        if suffix in {".amr", ".awb"}:
            ms = _amr_ms(path)
        elif suffix == ".wav":
            with wave.open(str(path)) as wav:
                ms = round(wav.getnframes() * 1000 / wav.getframerate())
        else:
            audio = AAC(path) if suffix == ".aac" else File(path)
            ms = round(audio.info.length * 1000) if audio is not None else 0
    except (MutagenError, wave.Error, EOFError, OverflowError, ZeroDivisionError) as exc:
        raise ValueError(f"无法读取录音时长，文件可能损坏或编码不支持：{path.name}") from exc
    if ms <= 0:
        raise ValueError(f"录音为空或无法识别：{path.name}")
    return ms


def sidecar_text(path, ext):
    """Read an adjacent transcript only for an explicitly selected local recording."""
    if ext not in (".txt", ".srt"):
        raise ValueError("无效的转写格式")
    sidecar = path.with_suffix(ext)
    if sidecar.is_symlink() or not sidecar.is_file():
        return None
    with sidecar.open("rb") as stream:
        raw = stream.read(8000001)
    if len(raw)>8000000:
        raise ValueError("同名转写文件超过 8 MB，请分段后再导入")
    if raw.startswith((b"\xff\xfe", b"\xfe\xff")):
        return raw.decode("utf-16")
    try:
        return raw.decode("utf-8-sig")
    except UnicodeDecodeError:
        return raw.decode("gb18030", errors="replace")


def srt_transcript(body):
    """Preserve the existing plain-text import, plus cue offsets for local verification."""
    lines = body.splitlines()
    text, cues, pos = [], [], 0
    for index,line in enumerate(lines):
        line = line.strip()
        if _TIMING.match(line):
            cues.append((pos,line.split("-->")[0].strip()))
        elif line and not (line.isdigit() and index+1<len(lines) and _TIMING.match(lines[index+1])):
            text.append(line)
            pos += len(line)+1
    return "\n".join(text), cues


def _transcript(path):
    body = sidecar_text(path,".txt")
    if body is not None:
        return body.strip()
    body = sidecar_text(path,".srt")
    return srt_transcript(body)[0] if body else ""


def suggested_start(path: Path) -> datetime:
    path = _local(path)
    for match in _DATE.finditer(path.stem):
        try:
            return datetime(*map(int, match.groups())).astimezone()
        except ValueError:
            continue
    return datetime.fromtimestamp(path.stat().st_mtime - _duration(path) / 1000).astimezone().replace(microsecond=0)


def recording(path: Path, start: datetime, device: str) -> dict:
    if start.utcoffset() is None:
        raise ValueError("录音开始时间需包含时区")
    path = _local(path)
    ms = _duration(path)
    with path.open("rb") as stream:
        digest = hashlib.file_digest(stream, "sha256").hexdigest()
    end = datetime.fromtimestamp(start.timestamp() + ms / 1000, start.tzinfo)
    return {
        "v": 1, "kind": "audio", "source": "watch_audio", "device": device,
        "id": digest, "start": start.isoformat(timespec="seconds"),
        "end": end.isoformat(timespec="seconds"),
        "data": {"path": str(path), "title": path.name,
                 "transcript": _transcript(path), "duration_ms": ms},
    }


def play(parent, path):
    """Call only in response to a user selecting a local recording for playback."""
    os.startfile(str(_local(path)), "open")
