"""Profile-bound Windows Data Protection for an in-memory SQLite database."""
import ctypes as c
from contextlib import closing
from ctypes import wintypes as w
from dataclasses import dataclass
from datetime import date, datetime
import errno
from hashlib import sha256
import json
import os
import shutil
import sqlite3
import tempfile
from pathlib import Path
from uuid import uuid4

from activity import Store
import hub
import memory
import retention


LIVE = "activity.ltdata"
BACKUP = "activity.pre-2.0.ltdata"
POLICY = "activity.recovery-policy.ltdata"
UPGRADE = "vault_upgraded_2_0"


class VaultUnreadable(OSError):
    def __init__(self, diagnosis, encrypted):
        super().__init__(diagnosis)
        self.digest = sha256(encrypted).hexdigest()


class VaultWriteError(OSError):
    def __init__(self, stage, fault):
        super().__init__(str(fault))
        self.stage = stage
        self.full = (getattr(fault, "errno", None) == errno.ENOSPC
                     or getattr(fault, "winerror", None) in (39, 112))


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


def atomic_write(path, data, *, verify=None, replace=True):
    tmp = None
    try:
        with tempfile.NamedTemporaryFile(dir=path.parent, prefix="lt-", suffix=".tmp", delete=False) as f:
            tmp = Path(f.name)
            f.write(data)
            f.flush()
            os.fsync(f.fileno())
        if verify is not None:
            verify(tmp.read_bytes())
        if replace:
            os.replace(tmp, path)
        else:
            # Windows rename fails if the destination already exists.
            os.rename(tmp, path)
    finally:
        if tmp is not None:
            tmp.unlink(missing_ok=True)


def _check_space(root, needed):
    if shutil.disk_usage(root).free < needed:
        raise OSError(errno.ENOSPC, "磁盘剩余空间不足")


def _check_db(db, *, exhaustive=False):
    db.execute("PRAGMA temp_store=MEMORY")
    db.execute("PRAGMA trusted_schema=OFF")
    db.execute("PRAGMA secure_delete=ON")
    query = "PRAGMA integrity_check" if exhaustive else "PRAGMA quick_check"
    if db.execute(query).fetchone()[0] != "ok":
        raise sqlite3.DatabaseError("数据库校验未通过")


def _load_snapshot(store, raw, *, exhaustive=False):
    store.db.deserialize(raw)
    _check_db(store.db, exhaustive=exhaustive)
    store.device = store.get("device", None)
    if not isinstance(store.device, str) or not store.device:
        raise sqlite3.DatabaseError("缺少设备标识")


def _verify_snapshot(encrypted, original):
    raw = protect(encrypted, True)
    if raw != original:
        raise OSError("备份内容与升级前数据库不一致")
    with closing(sqlite3.connect(":memory:")) as check:
        check.deserialize(raw)
        _check_db(check, exhaustive=True)


def _stricter(first, second):
    return {key: min(first[key], second[key]) if first[key] and second[key] else first[key] or second[key]
            for key in retention.LABELS}


def _read_policy(path):
    digest, limits = json.loads(protect(path.read_bytes(), True))
    if (not isinstance(digest, str) or len(digest) != 64 or not isinstance(limits, dict)
            or limits.keys() != retention.LABELS.keys()
            or any(type(n) is not int or not 0 <= n <= 3650 for n in limits.values())):
        raise ValueError("恢复保留期限记录无效")
    return digest, limits


def _policy_bytes(digest, policy):
    return protect(json.dumps([digest, policy]).encode("utf-8"))


class Vault(Store):
    def __init__(self, root):
        self.path = root/LIVE
        legacy = root/"activity.sqlite3"
        self.migrated = False
        self.upgraded = False
        self.recovery_policy = None
        super().__init__(":memory:")
        try:
            self._load(legacy)
        except BaseException:
            self.db.close()
            raise

    def _load(self, legacy):
        try:
            encrypted = self.path.read_bytes()
        except FileNotFoundError:
            encrypted = None
        raw = None
        if encrypted is not None:
            try:
                raw = protect(encrypted, True)
            except OSError as exc:
                raise VaultUnreadable("无法解密数据库，文件可能损坏或属于其他 Windows 账户。", encrypted) from exc
            try:
                _load_snapshot(self, raw)
            except (sqlite3.Error, ValueError, RecursionError) as exc:
                raise VaultUnreadable("数据库结构或完整性校验失败。", encrypted) from exc
        elif legacy.exists():
            with closing(sqlite3.connect(legacy.resolve().as_uri()+"?mode=ro", uri=True)) as old:
                old.backup(self.db)
            raw = self.db.serialize()
            _load_snapshot(self, raw)
            self.migrated = True
        else:
            _check_db(self.db)
        self.checkpoint = self.db.total_changes if encrypted is not None else -1
        # SQLite total_changes does not count initialization that only creates schema objects.
        try:
            self.upgraded = raw is not None and self.get(UPGRADE, False) is not True
            schema = self.db.execute("PRAGMA schema_version").fetchone()[0]
            memory.initialize(self.db)
            hub.init(self.db)
            self._upgrade_entity_review()
            if self.db.execute("PRAGMA schema_version").fetchone()[0] != schema:
                self.checkpoint = -1
        except (sqlite3.Error, ValueError, RecursionError) as exc:
            if encrypted is None:
                raise
            raise VaultUnreadable("无法初始化数据库，数据库结构或设置损坏。", encrypted) from exc
        if self.upgraded:
            self.set(**{UPGRADE: True})
            self._save_upgrade(raw, encrypted)
        elif encrypted is None:
            self.set(**{UPGRADE: True})
            atomic_write(self.path, protect(self.db.serialize()), replace=False)
            self.checkpoint = self.db.total_changes
        else:
            try:
                self.recovery_policy = _read_policy(self.path.with_name(POLICY))
            except (OSError, TypeError, ValueError, RecursionError):
                # A missing or unreadable recovery policy cannot be rebuilt from an older backup.
                pass
            self._update_recovery_policy()
            self.flush()

    def _save_upgrade(self, raw, encrypted):
        root = self.path.parent
        backup = root/BACKUP
        try:
            try:
                saved = backup.read_bytes()
            except FileNotFoundError:
                saved = None
            original = saved if saved is not None else encrypted
            if original is None:
                original = protect(raw)
            policy = retention.limits(self)
            digest = sha256(original).hexdigest()
            state = _policy_bytes(digest, policy)
            converted = self.db.serialize()
            target = protect(converted)
            _check_space(root, (0 if saved is not None else len(original)) + len(state) + len(target))
            if saved is None:
                atomic_write(backup, original, verify=lambda data: _verify_snapshot(data, raw), replace=False)
            else:
                _verify_snapshot(saved, raw)
            atomic_write(root/POLICY, state)
        except (OSError, sqlite3.Error, ValueError) as exc:
            raise VaultWriteError("升级前备份", exc) from exc

        def verify(data):
            _verify_snapshot(data, converted)
            if encrypted is not None and self.path.read_bytes() != encrypted:
                raise OSError("升级期间原数据库已变更")

        try:
            atomic_write(self.path, target, verify=verify, replace=encrypted is not None)
        except (OSError, sqlite3.Error, ValueError) as exc:
            raise VaultWriteError("写入升级后的数据库", exc) from exc
        self.recovery_policy = digest, policy
        self.checkpoint = self.db.total_changes

    def flush(self):
        if self.db.in_transaction or self.checkpoint == self.db.total_changes:
            return
        data = protect(self.db.serialize())
        self._update_recovery_policy()
        atomic_write(self.path, data)
        self.checkpoint = self.db.total_changes

    def _update_recovery_policy(self):
        if self.recovery_policy is not None:
            digest, previous = self.recovery_policy
            policy = _stricter(previous, retention.limits(self))
            if policy != previous:
                # Publish the stricter floor before the corresponding database changes.
                atomic_write(self.path.with_name(POLICY), _policy_bytes(digest, policy))
                self.recovery_policy = digest, policy


@dataclass(frozen=True)
class RecoveryPlan:
    damaged_digest: str
    backup_digest: str
    backup_date: date


def preview_recovery(root, failure):
    """Validate the local recovery inputs without writing either database."""
    backup = root/BACKUP
    encrypted = backup.read_bytes()
    digest, _ = _read_policy(root/POLICY)
    if digest != sha256(encrypted).hexdigest():
        raise OSError("升级备份与保留期限记录不匹配")
    probe = Store(":memory:")
    with closing(probe.db):
        _load_snapshot(probe, protect(encrypted, True), exhaustive=True)
        retention.limits(probe)
    return RecoveryPlan(failure.digest, digest, datetime.fromtimestamp(backup.stat().st_mtime).date())


def recover(root, plan):
    """Restore a verified local snapshot after the caller explicitly confirms the plan."""
    path = root/LIVE
    damaged = path.read_bytes()
    if sha256(damaged).hexdigest() != plan.damaged_digest:
        raise OSError("原数据库已变更")
    backup = (root/BACKUP).read_bytes()
    digest, floor = _read_policy(root/POLICY)
    if digest != plan.backup_digest or digest != sha256(backup).hexdigest():
        raise OSError("升级备份已变更或与保留期限记录不匹配")

    candidate = Store(":memory:")
    with closing(candidate.db):
        _load_snapshot(candidate, protect(backup, True), exhaustive=True)
        memory.initialize(candidate.db)
        hub.init(candidate.db)
        policy = _stricter(_stricter(floor, retention.limits(candidate)), dict.fromkeys(retention.LABELS, 30))
        candidate.set(days=max(policy.values()), retention=policy, auto_start=False, started_once=False,
                      capture_open=False, **{UPGRADE: True})
        with candidate.db:
            candidate.db.execute("DELETE FROM settings WHERE k IN ('sync_devices','sync_tls')")
            candidate.db.execute("DELETE FROM sync_receipts")
            retention.prune(candidate.db, policy, date.today())
        raw = candidate.db.serialize()
    data = protect(raw)
    tightened = _policy_bytes(digest, policy) if policy != floor else None
    _check_space(root, len(damaged) + len(data) + (len(tightened) if tightened else 0))
    quarantine = root/f"activity.unreadable-{uuid4().hex}.ltdata"

    def verify_original(original):
        if original != damaged:
            raise OSError("无法回验原数据库的保留副本")

    def verify_replacement(encrypted):
        _verify_snapshot(encrypted, raw)
        verify_original(path.read_bytes())

    # A failed policy update must leave the damaged file in place for a retry.
    if tightened:
        atomic_write(root/POLICY, tightened)
    atomic_write(quarantine, damaged, verify=verify_original, replace=False)
    atomic_write(path, data, verify=verify_replacement)
    return quarantine
