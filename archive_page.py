"""Encrypted, single-writer portable snapshot. No plaintext staging files."""
import hashlib
import json
import os
import sqlite3
import tempfile
import audio_archive
import retention
from contextlib import closing
from datetime import datetime
from pathlib import Path

from cryptography.hazmat.primitives.ciphers.aead import AESGCM
from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
from PySide6.QtCore import Qt, QThread
from PySide6.QtWidgets import (QCheckBox, QFileDialog, QHBoxLayout, QLabel,
                               QLineEdit, QMessageBox, QPushButton, QVBoxLayout, QWidget)

TABLES = {"activity_intervals": 1, "notes": 1, "tags": 1, "archive": 2, "hub_events": 1}
NAME = "LifeTrace.lta"
FORMAT = b"LifeTrace snapshot 1"


def tables(include_audio):
    return dict(TABLES,media_links=1) if include_audio else TABLES


def snapshot(db,include_audio=False):
    return {(table, *row[:n]): tuple(row) for table, n in tables(include_audio).items()
            for row in db.execute(f"SELECT * FROM {table}")}


def seal(cipher, context, value):
    nonce = os.urandom(12)
    data = json.dumps(value, ensure_ascii=False).encode()
    return nonce + cipher.encrypt(nonce, data, FORMAT + context)


def unseal(cipher, context, blob):
    return json.loads(cipher.decrypt(blob[:12], blob[12:], FORMAT + context))


def digest(blocks):
    h = hashlib.sha256()
    for i, blob in sorted(blocks.items()):
        h.update(i.to_bytes(8) + hashlib.sha256(blob).digest())
    return h.digest()


def backup(store, directory, password, expected=None, restore=False, records=None, include_audio=False):
    """Return number changed and archive identity. Pin identity between timer ticks."""
    path = Path(directory) / (audio_archive.NAME if include_audio else NAME)
    if not restore and expected is None and not path.exists():
        with tempfile.TemporaryDirectory(dir=directory) as tmp:
            fresh=Path(tmp)/path.name
            fresh.touch(exist_ok=False)
            result=_write(store,fresh,password,expected,restore,records,include_audio,True)
            # Publish only a complete first snapshot, never overwrite a concurrent creator.
            if os.name=="nt":
                os.rename(fresh,path)
            else:
                os.link(fresh,path)
            return result
    return _write(store,path,password,expected,restore,records,include_audio,False)


def rehearse(directory,password,expected=None,include_audio=False,records=None):
    """Authenticate the whole portable file, reconstruct in memory, and optionally compare the source."""
    from activity import Store
    path = Path(directory)/(audio_archive.NAME if include_audio else NAME)
    target = Store(":memory:")
    with closing(target.db) as db:
        db.execute("PRAGMA temp_store=MEMORY")
        result = _write(target,path,password,expected,True,None,include_audio,False,rehearsal=True)
        if records is not None and snapshot(db,include_audio)!=records:
            raise ValueError("restored rows differ")
        return result


def _write(store,path,password,expected,restore,records,include_audio,create,rehearsal=False):
    mode = "ro" if restore else "rw"
    with closing(sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True, timeout=1)) as disk, disk:
        disk.execute("PRAGMA trusted_schema=OFF")
        disk.execute("BEGIN" if restore else "BEGIN IMMEDIATE")
        if create:
            disk.execute("CREATE TABLE header(salt BLOB, proof BLOB)")
            disk.execute("CREATE TABLE blocks(i INTEGER PRIMARY KEY, data BLOB)")
            if include_audio:
                disk.execute("CREATE TABLE clips(i INTEGER PRIMARY KEY, data BLOB NOT NULL)")
            salt = os.urandom(32)
        else:
            (salt, proof), = disk.execute("SELECT salt,proof FROM header")
            if len(salt) != 32 or (expected is not None and salt != expected):
                raise ValueError("archive changed")
        key = Scrypt(salt=salt, length=32, n=2**16, r=8, p=2).derive(password.encode())
        cipher = AESGCM(key)
        blocks = dict(disk.execute("SELECT i,data FROM blocks"))
        previous, ids, old_clips = {}, {}, {}
        header = b"media-header" if include_audio else b"header"
        if not create:
            owner = unseal(cipher, header + digest(blocks), proof)
            if not restore and owner != store.device:
                raise PermissionError("other device")
            for i, blob in blocks.items():
                table, row = unseal(cipher, b"row" + i.to_bytes(8), blob)
                k = (table, *row[:tables(include_audio)[table]])
                previous[k], ids[k] = tuple(row), i
            if include_audio:
                old_clips=audio_archive.verify(disk,cipher,salt,previous,ids)
        current = snapshot(store.db,include_audio) if records is None else records
        if restore:
            if rehearsal:
                count = merge(store.db,current,previous)
                if (count!=len(blocks) or snapshot(store.db,include_audio)!=previous
                        or store.db.execute("PRAGMA quick_check").fetchone()[0]!="ok"):
                    raise ValueError("recovery mismatch")
                return count,salt
            if store.get("retention",{}):
                previous = retention.retained(store,previous)
            if include_audio:
                return audio_archive.restore(store,disk,cipher,salt,current,previous,old_clips,merge),salt
            return merge(store.db, current, previous), salt
        removed = previous.keys() - current.keys()
        for k in removed:
            disk.execute("DELETE FROM blocks WHERE i=?", (ids[k],))
            del blocks[ids[k]]
        count = len(removed)
        index = max(blocks, default=0)
        for k, row in current.items():
            if previous.get(k) == row:
                continue
            if k not in ids:
                index += 1
                ids[k] = index
            i = ids[k]
            blocks[i] = seal(cipher, b"row" + i.to_bytes(8), (k[0], row))
            disk.execute("INSERT OR REPLACE INTO blocks VALUES(?,?)", (i, blocks[i]))
            count += 1
        if include_audio:
            audio_archive.sync(store,disk,cipher,salt,current,ids,old_clips)
        if create or count:
            disk.execute("DELETE FROM header")
            disk.execute("INSERT INTO header VALUES(?,?)",
                         (salt, seal(cipher, header + digest(blocks), store.device)))
        return count, salt


def merge(db, current, incoming, install=None):
    count = 0
    with db:
        for k, row in incoming.items():
            old = current.get(k)
            if old == row:
                continue
            table = k[0]
            if old and table=="media_links":
                raise ValueError("recording conflict")
            if table=="hub_events":
                import hub
                if old or hub.validate(json.loads(row[-1]),True)!=row:
                    raise ValueError("invalid or conflicting hub event")
            if old and table in ("activity_intervals", "archive"):
                if old[:-2] != row[:-2] or old[-1] != row[-1]:
                    raise ValueError("conflicting event")
                if old[-2] > row[-2]:
                    continue
            db.execute(f"INSERT OR REPLACE INTO {table} VALUES({','.join('?' for _ in row)})", row)
            count += 1
        if install:
            install()
    return count


class Writer(QThread):
    """Only immutable rows cross the thread boundary, never a live connection."""
    def __init__(self, page, check_only=False):
        super().__init__(page)
        from types import SimpleNamespace
        store = page.w.store
        include=page.media.isChecked()
        target=SimpleNamespace(device=store.device)
        if hasattr(store,"path"):
            target.path=store.path
        self.check_only = check_only
        self.params = (target, page.path.text(), page.secret.text(), page.identity, False,
                       None if check_only else snapshot(store.db,include), include)
        self.result = None
        self.generation = page.generation
        self.changes = store.db.total_changes

    def run(self):
        try:
            _,directory,password,expected,_,records,include = self.params
            if self.check_only:
                self.result = rehearse(directory,password,expected,include)
            else:
                result = backup(*self.params)
                rehearse(directory,password,result[1],include,records)
                self.result = result
        except Exception:
            self.result = None
        finally:
            self.params = None


class ArchivePage(QWidget):
    def __init__(self, w):
        super().__init__()
        self.w = w
        self.identity = None
        self.worker = None
        self.generation = 0
        self.last_changes = None
        layout = QVBoxLayout(self)
        layout.setSpacing(12)
        self.heading=QLabel("便携归档   /   LifeTrace.lta")
        self.heading.setObjectName("metric")
        layout.addWidget(self.heading)
        info = QLabel("选择本机或移动硬盘上的专用文件夹。每个目录只允许一台设备写入。"
                      "默认包含活动、笔记、标签、健康、账单及录音路径和转写。请另存口令，遗失后无法恢复。")
        info.setWordWrap(True)
        layout.addWidget(info)
        self.media=QCheckBox("包含无线接收的录音原件   ·   使用独立文件 LifeTrace-Media.lta")
        self.media.setEnabled(hasattr(w.store,"path"))
        self.media.toggled.connect(self.mode)
        layout.addWidget(self.media)
        hint=QLabel("手动导入的外部音频只备份路径。恢复时请选择与备份一致的选项。录音越多，完整校验需要的时间越长。")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        line = QHBoxLayout()
        self.path = QLineEdit()
        self.path.setReadOnly(True)
        self.path.setPlaceholderText("尚未选择文件夹")
        line.addWidget(self.path)
        choose = QPushButton("选择文件夹")
        choose.clicked.connect(self.choose)
        line.addWidget(choose)
        layout.addLayout(line)
        self.secret = QLineEdit()
        self.secret.setEchoMode(QLineEdit.Password)
        self.secret.setPlaceholderText("独立归档口令，至少 12 个字符")
        self.secret.textChanged.connect(self.disarm)
        layout.addWidget(self.secret)
        self.auto = QCheckBox("本次解锁期间每 30 秒增量归档一次（勾选后立即写入）")
        self.auto.toggled.connect(self.toggle)
        layout.addWidget(self.auto)
        warning = QLabel("手动和自动归档都会同步本机的修改、删除和到期清理，仅保留最新快照。"
                         "如需保留历史版本，请先复制归档。恢复的数据仍受本机保留期限制。")
        warning.setWordWrap(True)
        layout.addWidget(warning)
        actions = QHBoxLayout()
        for title, fn in (("立即归档", self.save), ("只读恢复演练", self.check),
                          ("合并恢复", self.restore), ("清除口令", self.lock)):
            button = QPushButton(title)
            button.clicked.connect(fn)
            actions.addWidget(button)
        layout.addLayout(actions)
        self.status = QLabel("自动归档已关闭")
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        layout.addStretch()

    def mode(self,enabled):
        self.disarm()
        self.heading.setText("便携归档   /   "+(audio_archive.NAME if enabled else NAME))
        self.status.setText("已切换归档文件，自动归档已关闭")

    def choose(self):
        folder = QFileDialog.getExistingDirectory(self, "选择归档文件夹")
        if folder:
            self.lock()
            self.path.setText(folder)

    def disarm(self):
        self.generation += 1
        self.last_changes = None
        self.auto.setChecked(False)
        self.identity = None

    def lock(self):
        self.disarm()
        self.secret.clear()
        self.status.setText("已清除口令，自动归档已关闭")

    def toggle(self, enabled):
        if enabled:
            self.save()
        else:
            self.status.setText("自动归档已关闭")

    def tick(self):
        if self.auto.isChecked() and self.last_changes != self.w.store.db.total_changes:
            self.save()

    def busy(self):
        return self.worker is not None

    def written(self):
        job,self.worker = self.worker,None
        job.deleteLater()
        if self.generation != job.generation:
            return
        if job.result is None:
            self.disarm()
            self.status.setText("写入或恢复演练失败，自动归档已关闭。请检查移动盘、空间、口令、归档完整性和来源设备。")
            return
        if job.check_only:
            self.status.setText(f"{datetime.now():%H:%M:%S}   只读恢复演练通过，校验 {job.result[0]} 行。本机库未改动。")
            return
        count,self.identity = job.result
        self.last_changes = job.changes
        self.status.setText(f"{datetime.now():%H:%M:%S}   已归档，变更 {count} 条。恢复演练通过。")

    def restore(self):
        if self.busy():
            return
        self.disarm()
        if QMessageBox.question(self, "合并恢复", "归档活动将并入本机活动，同编号活动保留较长时段。"
                                "同编号笔记和标签将由归档覆盖。恢复后会按本机各来源保留期清理。继续吗？",
                                QMessageBox.Yes|QMessageBox.No,QMessageBox.No) == QMessageBox.Yes:
            self.run(True)

    def check(self):
        self.run(False,check_only=True)

    def save(self):
        self.run(False)

    def run(self, restore, check_only=False):
        if self.busy():
            self.status.setText("归档写入中，请等完成后再操作。")
            return
        if not self.path.text() or len(self.secret.text()) < 12:
            self.disarm()
            self.status.setText("请选择文件夹并输入至少 12 个字符的口令。")
            return
        try:
            if not restore:
                self.status.setText("正在只读恢复演练，本机库不会改变。" if check_only else
                                    "正在写入并进行恢复演练，请勿拔出设备。")
                self.worker = Writer(self,check_only)
                self.worker.finished.connect(self.written)
                self.worker.start()
                return
            self.w.stop()
            count, self.identity = backup(self.w.store, self.path.text(), self.secret.text(),
                                          self.identity, restore, include_audio=self.media.isChecked())
            if restore:
                self.w.load_config()
                self.w.store.flush()
        except Exception:
            self.disarm()
            self.status.setText("操作失败，自动归档已关闭。请检查移动盘、空间、口令、归档完整性和来源设备。")
            return
        action = "已合并" if restore else "已归档"
        self.status.setText(f"{datetime.now():%H:%M:%S}   {action}，变更 {count} 条")
        if restore:
            self.identity = None
            self.w.assistant_page.invalidate()
            self.w.memory_page.reload()
            self.w.refresh()
