"""Optional encrypted recordings for the portable snapshot. No plaintext files."""
from collection import retention_start
from datetime import date
import hashlib
import json
import os
from pathlib import Path
import tempfile

from media_sync import Media, DIGEST, MAX_SIZE
from vault import atomic_write, protect

NAME = "LifeTrace-Media.lta"
CONTEXT = b"LifeTrace audio 1\0"


def _index(rows, ids):
    """Map a digest to its lowest live authenticated link block, without exposing it in SQLite."""
    links = {}
    for k, row in rows.items():
        if k[0] != "media_links":
            continue
        uid, digest, ext = row
        event = rows.get(("hub_events", uid))
        if (not event or event[2] != "audio" or not DIGEST.fullmatch(digest)
                or ext not in (".wav", ".m4a") or json.loads(event[-1])["id"] != digest):
            raise ValueError("bad recording reference")
        links[digest] = min(links.get(digest, ids[k]), ids[k])
    return links


def _aad(salt, digest):
    return CONTEXT + salt + bytes.fromhex(digest)


class MissingRecording(ValueError):
    """A required encrypted clip is absent or malformed."""


def verify(disk, cipher, salt, rows, ids, *, guard=None):
    """Authenticate the complete source before writing a single restored file."""
    index = _index(rows, ids)
    if set(index.values()) != {i for i, in disk.execute("SELECT i FROM clips")}:
        raise MissingRecording("missing or extra recording")
    for digest,i in index.items():
        if guard:
            guard()
        read(disk,cipher,salt,digest,i)
    return index


def read(disk,cipher,salt,digest,i):
    row = disk.execute("SELECT data FROM clips WHERE i=? AND length(data) BETWEEN 29 AND ?",
                       (i, MAX_SIZE+28)).fetchone()
    if not row:
        raise MissingRecording("missing recording")
    blob = row[0]
    raw = cipher.decrypt(blob[:12],blob[12:],_aad(salt,digest))
    if hashlib.sha256(raw).hexdigest() != digest:
        raise ValueError("invalid recording")
    return raw


def sync(store,disk,cipher,salt,current,ids,previous):
    media = Media(store)
    index = _index(current,ids)
    for digest,i in previous.items():
        if index.get(digest) != i:
            disk.execute("DELETE FROM clips WHERE i=?", (i,))
    for digest,i in index.items():
        if previous.get(digest)==i:
            continue
        raw = media.read(digest)
        nonce = os.urandom(12)
        blob = nonce + cipher.encrypt(nonce,raw,_aad(salt,digest))
        disk.execute("INSERT INTO clips VALUES(?,?)",(i,blob))


def restore(store,disk,cipher,salt,current,incoming,index,merge):
    """Prepare DPAPI ciphertext on the target volume. Only merge if every clip is valid."""
    media = Media(store)
    cutoff = (retention_start(date.today(),store.get("days",30))).isoformat()
    rows = {k:r for k,r in incoming.items() if k[0]!="hub_events" or r[1]>=cutoff}
    rows = {k:r for k,r in rows.items() if k[0]!="media_links" or ("hub_events",k[1]) in rows}
    wanted = {r[1] for k,r in rows.items() if k[0]=="media_links"}
    if not wanted:
        return merge(store.db,current,rows)
    if not media.root:
        raise ValueError("persistent store required")
    media.root.mkdir(exist_ok=True)
    if media.root.is_symlink() or media.root.is_junction():
        raise ValueError("unsafe media folder")
    staged = []
    with tempfile.TemporaryDirectory(dir=media.root) as tmp:
        for digest in wanted:
            target = media.clip(digest)
            if target.exists():
                try:
                    media.read(digest)
                    continue
                except (ValueError,OSError):
                    pass
            path = Path(tmp)/target.name
            raw = read(disk,cipher,salt,digest,index[digest])
            atomic_write(path,protect(raw))
            staged.append((path,target))
        installed=[]
        def install():
            for path,target in staged:
                saved=None
                if target.exists():
                    saved=path.with_suffix(".previous")
                    os.replace(target,saved)
                installed.append((target,saved))
                os.replace(path,target)
        try:
            return merge(store.db,current,rows,install)
        except Exception:
            for target,saved in reversed(installed):
                if saved is None:
                    target.unlink(missing_ok=True)
                else:
                    os.replace(saved,target)
            raise
