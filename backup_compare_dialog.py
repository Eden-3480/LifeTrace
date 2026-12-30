"""Private, cancellable desktop history-point comparison."""
from PySide6.QtCore import Qt, QThread, QTimer
from PySide6.QtWidgets import (QComboBox, QDialog, QFileDialog, QGridLayout, QHBoxLayout, QHeaderView,
                               QLabel, QLineEdit, QPushButton, QTableWidget, QTableWidgetItem, QVBoxLayout)

import backup_compare as comparison
import backup_points as points
import windows


def _plain(label):
    w = QLabel(label)
    w.setTextFormat(Qt.PlainText)
    w.setWordWrap(True)
    return w


class _CompareJob(QThread):
    def __init__(self, parent, args, generation):
        super().__init__(parent)
        self.args = args
        self.generation = generation
        self.result = None

    def run(self):
        def checked():
            if self.isInterruptionRequested() or not windows.unlocked():
                raise PermissionError("比较已取消。")
        try:
            left, right, left_password, right_password = self.args
            self.result = comparison.compare(left[0], left[1], left_password, right[0], right[1],
                                             right_password, left_expected=left[2], right_expected=right[2],
                                             guard=checked)
        except Exception:
            # A failure must never return one side's counts, decrypted data or
            # an exception message that could include a location or content.
            self.result = None
        finally:
            self.args = None


class CompareDialog(QDialog):
    def __init__(self, page):
        super().__init__(page)
        self.page = page
        self.worker = None
        self.generation = 0
        self.result = None
        self.bound = None
        self.open_for_result = False
        self.setWindowTitle("只读比较两个历史备份点")
        self.setWindowModality(Qt.WindowModal)
        self.resize(760, 600)
        layout = QVBoxLayout(self)
        layout.addWidget(_plain("明确选择左、右两个不同的历史点，并分别输入口令。方向为左 → 右。"
                                "这里只比较历史文件，不访问本机库、不恢复、不保存口令或解密副本。"))
        grid = QGridLayout()
        self.directories = []
        self.identities = []
        self.choices = []
        self.passwords = []
        self.folder_buttons = []
        for i, side in enumerate(("左侧", "右侧")):
            grid.addWidget(_plain(side), 0, i)
            folder = QPushButton("选择" + side + "文件夹")
            folder.clicked.connect(lambda _=False, side=i: self.choose_folder(side))
            self.folder_buttons.append(folder)
            grid.addWidget(folder, 1, i)
            self.identities.append(None)
            self.directories.append(_plain("尚未选择文件夹"))
            grid.addWidget(self.directories[-1], 2, i)
            combo = QComboBox()
            combo.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
            combo.setMinimumContentsLength(14)
            combo.setPlaceholderText("请选择" + side + "备份点")
            combo.currentIndexChanged.connect(lambda _, side=i: self.selection_changed(side))
            self.choices.append(combo)
            grid.addWidget(combo, 3, i)
            secret = QLineEdit()
            secret.setEchoMode(QLineEdit.Password)
            secret.setPlaceholderText(side + "独立口令")
            self.passwords.append(secret)
            grid.addWidget(secret, 4, i)
        layout.addLayout(grid)
        bar = QHBoxLayout()
        self.start_button = QPushButton("核验并比较")
        self.start_button.clicked.connect(self.start_comparison)
        self.cancel_button = QPushButton("取消比较")
        self.cancel_button.clicked.connect(self.cancel_comparison)
        self.cancel_button.setEnabled(False)
        bar.addWidget(self.start_button)
        bar.addWidget(self.cancel_button)
        layout.addLayout(bar)
        self.status = _plain("比较开始前无结果。")
        layout.addWidget(self.status)
        self.scope = _plain("")
        self.scope.hide()
        layout.addWidget(self.scope)
        self.table = QTableWidget(0, 6)
        self.table.setHorizontalHeaderLabels(("记录类型", "仅左", "仅右", "相同", "变更", "不可比较"))
        self.table.horizontalHeader().setSectionResizeMode(0, QHeaderView.Stretch)
        for col in range(1, 6):
            self.table.horizontalHeader().setSectionResizeMode(col, QHeaderView.ResizeToContents)
        self.table.verticalHeader().hide()
        self.table.setEditTriggers(QTableWidget.NoEditTriggers)
        layout.addWidget(self.table, 1)
        self.risk = _plain("")
        self.risk.hide()
        layout.addWidget(self.risk)
        buttons = QHBoxLayout()
        self.use_buttons = []
        for i, side in enumerate(("左侧", "右侧")):
            btn = QPushButton("选择" + side + "进行隔离演练")
            btn.clicked.connect(lambda _=False, side=i: self.use_side(side))
            btn.setEnabled(False)
            self.use_buttons.append(btn)
            buttons.addWidget(btn)
        close = QPushButton("关闭")
        close.clicked.connect(self.reject)
        buttons.addWidget(close)
        layout.addLayout(buttons)
        self.monitor = QTimer(self)
        self.monitor.setInterval(750)
        self.monitor.timeout.connect(self.check_result)
        if self.page.path.text() and self.page.point_identity is not None:
            for i in range(2):
                self.set_directory(i, self.page.path.text(), expected=self.page.point_identity)

    def _clear_result(self):
        self.result = self.bound = None
        self.monitor.stop()
        self.table.setRowCount(0)
        for label in (self.scope, self.risk):
            label.clear()
            label.hide()
        for btn in self.use_buttons:
            btn.setEnabled(False)

    def _forget(self):
        self.generation += 1
        if self.worker is not None:
            self.worker.requestInterruption()
        for password in self.passwords:
            password.setText("")
        self._clear_result()

    def done(self, code):
        self.open_for_result = False
        self._forget()
        for i, combo in enumerate(self.choices):
            combo.clear()
            self.identities[i] = None
            self.directories[i].setText("尚未选择文件夹")
        self.status.setText("比较开始前无结果。")
        super().done(code)

    def open(self):
        self.open_for_result = True
        super().open()

    def selection_changed(self, i):
        if self.worker is not None:
            self._forget()
        else:
            self.passwords[i].setText("")
            self._clear_result()
        self.status.setText("所选点已变化，请分别输入口令重新核验。")

    def choose_folder(self, i):
        directory = QFileDialog.getExistingDirectory(self, "选择独立备份点所在文件夹")
        if directory and self.open_for_result and windows.unlocked():
            self.set_directory(i, directory)

    def set_directory(self, i, directory, *, expected=None):
        self._forget()
        combo = self.choices[i]
        combo.clear()
        self.identities[i] = None
        self.directories[i].setText("尚未确认文件夹")
        try:
            identity = expected or points.identify(directory)
            listed = points.list_points(directory, expected=identity)
        except (OSError, ValueError):
            self.status.setText("无法核对所选目录；请重新选择。")
            return
        self.identities[i] = identity
        self.directories[i].setText(str(identity.path))
        for p in listed:
            text = f"{p.timestamp.astimezone():%Y-%m-%d %H:%M:%S} · {p.id[:8]}"
            combo.addItem(text, p)
        combo.setCurrentIndex(-1)
        self.status.setText("请选择两个历史点并分别输入口令。" if listed else "此目录没有可选择的历史点。")

    def _busy(self, busy):
        for w in (self.start_button, *self.folder_buttons, *self.choices, *self.passwords):
            w.setEnabled(not busy)
        self.cancel_button.setEnabled(busy)

    def start_comparison(self):
        if self.worker is not None:
            return
        self._clear_result()
        if not self.open_for_result or not windows.unlocked():
            self.reject()
            return
        left, right = (box.currentData() for box in self.choices)
        a, b = self.identities
        p1, p2 = (secret.text() for secret in self.passwords)
        if not all((left, right, a, b)) or left.id == right.id or min(len(p1), len(p2)) < 12:
            self.status.setText("请选择两个不同的历史点，并分别输入至少 12 字符的口令。")
            return
        bound = (str(a.path), left, a), (str(b.path), right, b)
        self._forget()
        self.bound = bound
        self.status.setText("正在只读核验两个历史文件和原件，可以取消。")
        self._busy(True)
        self.worker = _CompareJob(self, (*bound, p1, p2), self.generation)
        self.worker.finished.connect(self.finished_comparison)
        self.worker.start()

    def cancel_comparison(self):
        self._forget()
        self.status.setText("已取消比较；不保留结果或口令。")

    def finished_comparison(self):
        job, self.worker = self.worker, None
        job.deleteLater()
        self._busy(False)
        if not self.open_for_result or job.generation != self.generation:
            return
        if not windows.unlocked():
            self.reject()
            return
        self.result = job.result
        if self.result is None:
            self._forget()
            self.status.setText("未能核验两个历史点。请重新选择，检查口令、盘符、文件完整性和分项。")
            return
        if not self.check_result():
            return
        self.show_result()
        self.monitor.start()

    def check_result(self):
        if self.result is None:
            return False
        if not windows.unlocked():
            self.reject()
            return False
        try:
            for args in self.bound:
                comparison.selected_path(*args)
        except (OSError, ValueError):
            self._forget()
            self.status.setText("文件或磁盘已变化，已清除结果。请重新选择和核验。")
            return False
        return True

    def show_result(self):
        result = self.result
        def description(p):
            return f"{p.timestamp.astimezone():%Y-%m-%d %H:%M:%S %z} · {self.page._scope_label(*p.scope)}"
        self.scope.setText("左侧：" + description(result.left) + "\n右侧：" + description(result.right))
        self.scope.show()
        self.table.setRowCount(len(result.rows))
        for n, row in enumerate(result.rows):
            if row.scope == "both":
                values = row.title, row.left_only, row.right_only, row.same, row.changed, "—"
            else:
                side = "左" if row.scope == "left" else "右"
                values = row.title, "—", "—", "—", "—", f"{side}侧 {row.incomparable} 项"
            for col, value in enumerate(values):
                item = QTableWidgetItem(str(value))
                item.setToolTip("未包含分项，并非删除" if col and row.scope != "both" else "")
                self.table.setItem(n, col, item)
        risk = result.risk
        def n(value):
            return "未知" if value is None else str(value)
        self.risk.setText(
            f"片段项目关系：明确退休标记 左 {n(risk.left_markers)}／右 {n(risk.right_markers)}；"
            f"左明确退休右侧活动关系 {n(risk.left_retires_right)}，右明确退休左侧活动关系 {n(risk.right_retires_left)}。\n"
            f"新增确认身份 左 {n(risk.left_new)}／右 {n(risk.right_new)}；"
            f"缺依赖或版本不匹配 左 {n(risk.left_missing_dependencies)}／右 {n(risk.right_missing_dependencies)}。\n"
            "仅一侧有记录不代表删除；早期点或缺分项不证明未来没有撤销。"
            "空库仅拿到撤销前旧点，无法获知后续撤销。不能拼接两份历史点。")
        self.risk.show()
        self.status.setText("两个历史点完整核验通过。差异仅基于包内记录，无正文；当前库合并须另行演练。")
        for btn in self.use_buttons:
            btn.setEnabled(True)

    def use_side(self, i):
        if not self.check_result():
            return
        args = self.bound[i]
        self.accept()
        self.page.point_select_for_rehearsal(*args)
