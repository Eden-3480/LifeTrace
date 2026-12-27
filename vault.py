"""Profile-bound Windows Data Protection for an in-memory SQLite database."""
import ctypes as c
from contextlib import closing
from ctypes import wintypes as w
import os
import sqlite3
import tempfile
from pathlib import Path

from activity import Store


class Blob(c.Structure):
    _fields_ = [("size", w.DWORD), ("data", c.c_void_p)]


def protect(raw, decrypt=False):
    crypt = c.WinDLL("crypt32", use_last_error=True)
    release = c.WinDLL("kernel32").LocalFree
    release.argtypes = [c.c_void_p]
    release.restype = c.c_void_p
    func = crypt.CryptUnprotectData if decrypt else crypt.CryptProtectData
    func.argtypes = [c.POINTER(Blob), c.c_void_p, c.c_void_p, c.c_void_p,
                     c.c_void_p, w.DWORD, c.POINTER(Blob)]
    func.restype = w.BOOL
    data = c.create_string_buffer(raw)
    src = Blob(len(raw), c.addressof(data))
    out = Blob()
    try:
        if not func(c.byref(src), None, None, None, None, 1, c.byref(out)):
            raise c.WinError(c.get_last_error())
        return c.string_at(out.data, out.size)
    finally:
        c.memset(c.addressof(data), 0, len(data))
        if out.data:
            c.memset(out.data, 0, out.size)
            release(out.data)


def atomic_write(path, data):
    with tempfile.NamedTemporaryFile(dir=path.parent, prefix="lt-", suffix=".tmp",delete=False) as f:
        tmp = Path(f.name)
        try:
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        except OSError:
            f.close()
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


class Vault(Store):
    def __init__(self, root):
        self.path = root/"activity.ltdata"
        legacy = root/"activity.sqlite3"
        self.migrated = False
        super().__init__(":memory:")
        try:
            self._load(legacy)
        except BaseException:
            self.db.close()
            raise

    def _load(self, legacy):
        self.db.execute("PRAGMA temp_store=MEMORY")
        existing = self.path.exists()
        if existing:
            self.db.deserialize(protect(self.path.read_bytes(), True))
        elif legacy.exists():
            with closing(sqlite3.connect(legacy.resolve().as_uri()+"?mode=ro", uri=True)) as old:
                old.backup(self.db)
            self.migrated = True
        if self.db.execute("PRAGMA quick_check").fetchone()[0]!="ok":
            raise sqlite3.DatabaseError("数据库校验未通过")
        self.db.execute("PRAGMA trusted_schema=OFF")
        self.db.execute("PRAGMA secure_delete=ON")
        self.device = self.get("device",None)
        if not self.device:
            raise sqlite3.DatabaseError("缺少设备标识")
        self.checkpoint = self.db.total_changes if existing else -1
        # SQLite total_changes does not count initialization that only creates schema objects.
        schema = self.db.execute("PRAGMA schema_version").fetchone()[0]
        import memory
        memory.initialize(self.db)
        import hub
        hub.init(self.db)
        if self.db.execute("PRAGMA schema_version").fetchone()[0] != schema:
            self.checkpoint = -1
        self.flush()

    def flush(self):
        if self.db.in_transaction or self.checkpoint == self.db.total_changes:
            return
        data = protect(self.db.serialize())
        atomic_write(self.path, data)
        self.checkpoint = self.db.total_changes
