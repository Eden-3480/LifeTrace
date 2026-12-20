"""Encrypted, single-writer portable snapshot. No plaintext staging files."""
import hashlib
import json
import os
import sqlite3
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


def snapshot(db):
    return {(table, *row[:n]): tuple(row) for table, n in TABLES.items()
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


def backup(store, directory, password, expected=None, restore=False, records=None):
    """Return number changed and archive identity. Pin identity between timer ticks."""
    path = Path(directory) / NAME
    create = False
    if not restore and expected is None:
        try:
            with path.open("xb"):
                create = True
        except FileExistsError:
            pass
    mode = "ro" if restore else "rw"
    with closing(sqlite3.connect(path.as_uri() + "?mode=" + mode, uri=True, timeout=1)) as disk, disk:
        disk.execute("PRAGMA trusted_schema=OFF")
        disk.execute("BEGIN" if restore else "BEGIN IMMEDIATE")
        if create:
            disk.execute("CREATE TABLE header(salt BLOB, proof BLOB)")
            disk.execute("CREATE TABLE blocks(i INTEGER PRIMARY KEY, data BLOB)")
            salt = os.urandom(32)
        else:
            (salt, proof), = disk.execute("SELECT salt,proof FROM header")
            if len(salt) != 32 or (expected is not None and salt != expected):
                raise ValueError("archive changed")
        key = Scrypt(salt=salt, length=32, n=2**16, r=8, p=2).derive(password.encode())
        cipher = AESGCM(key)
        blocks = dict(disk.execute("SELECT i,data FROM blocks"))
        previous, ids = {}, {}
        if not create:
            owner = unseal(cipher, b"header" + digest(blocks), proof)
            if not restore and owner != store.device:
                raise PermissionError("other device")
            for i, blob in blocks.items():
                table, row = unseal(cipher, b"row" + i.to_bytes(8), blob)
                k = (table, *row[:TABLES[table]])
                previous[k], ids[k] = tuple(row), i
        current = snapshot(store.db) if records is None else records
        if restore:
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
        if create or count:
            disk.execute("DELETE FROM header")
            disk.execute("INSERT INTO header VALUES(?,?)",
                         (salt, seal(cipher, b"header" + digest(blocks), store.device)))
        return count, salt


def merge(db, current, incoming):
    count = 0
    with db:
        for k, row in incoming.items():
            old = current.get(k)
            if old == row:
                continue
            table = k[0]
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
    return count


class Writer(QThread):
    """Only immutable rows cross the thread boundary, never a live connection."""
    def __init__(self, page):
        super().__init__(page)
        from types import SimpleNamespace
        store = page.w.store
        self.params = (SimpleNamespace(device=store.device), page.path.text(),
                       page.secret.text(), page.identity, False, snapshot(store.db))
        self.result = None
        self.generation = page.generation
        self.changes = store.db.total_changes

    def run(self):
        try:
            self.result = backup(*self.params)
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
        layout.addWidget(QLabel("便携归档   /   LifeTrace.lta"))
        info = QLabel("选择本机或移动硬盘上的专用文件夹。每个目录只允许一台设备写入。"
                      "包含活动、笔记、标签、健康、账单及录音路径和转写，不包含音频文件。请另存口令，遗失后无法恢复。")
        info.setWordWrap(True)
        layout.addWidget(info)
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
        for title, fn in (("立即归档", self.save), ("合并恢复", self.restore), ("清除口令", self.lock)):
            button = QPushButton(title)
            button.clicked.connect(fn)
            actions.addWidget(button)
        layout.addLayout(actions)
        self.status = QLabel("自动归档已关闭")
        self.status.setTextFormat(Qt.PlainText)
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        layout.addStretch()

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
            self.status.setText("归档失败，自动归档已关闭。请检查移动盘、空间、口令、归档完整性和来源设备。")
            return
        count,self.identity = job.result
        self.last_changes = job.changes
        self.status.setText(f"{datetime.now():%H:%M:%S}   已归档，变更 {count} 条")

    def restore(self):
        if self.busy():
            return
        self.disarm()
        if QMessageBox.question(self, "合并恢复", "归档活动将并入本机活动，同编号活动保留较长时段。"
                                "同编号笔记和标签将由归档覆盖，其他本机数据保留。继续吗？") == QMessageBox.Yes:
            self.run(True)

    def save(self):
        self.run(False)

    def run(self, restore):
        if self.busy():
            self.status.setText("归档写入中，请等完成后再操作。")
            return
        if not self.path.text() or len(self.secret.text()) < 12:
            self.disarm()
            self.status.setText("请选择文件夹并输入至少 12 个字符的口令。")
            return
        try:
            if not restore:
                self.status.setText("正在加密并写入，请勿拔出设备。")
                self.worker = Writer(self)
                self.worker.finished.connect(self.written)
                self.worker.start()
                return
            self.w.stop()
            count, self.identity = backup(self.w.store, self.path.text(), self.secret.text(),
                                          self.identity, restore)
        except Exception:
            self.disarm()
            self.status.setText("操作失败，自动归档已关闭。请检查移动盘、空间、口令、归档完整性和来源设备。")
            return
        action = "已合并" if restore else "已归档"
        self.status.setText(f"{datetime.now():%H:%M:%S}   {action}，变更 {count} 条")
        if restore:
            self.identity = None
            self.w.load_config()
            self.w.store.flush()
            self.w.refresh()
