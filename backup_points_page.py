"""Explicit historical archive controls, separate from incremental auto-save."""
from PySide6.QtCore import Qt
from PySide6.QtWidgets import QComboBox, QHBoxLayout, QLabel, QMessageBox, QPushButton
import backup_points as points
import memory_migration as memory
import windows


class PointControls:
    def point_controls(self,layout):
        self.point_identity=None
        self.point_results={}
        label=QLabel("独立历史备份点")
        label.setObjectName("metric")
        layout.addWidget(label)
        hint=QLabel("旧点可能含已修改、删除或过期的正文。主动创建独立完整副本；不会自动留存历史或覆盖其它点。")
        hint.setWordWrap(True)
        layout.addWidget(hint)
        self.points=QComboBox()
        self.points.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.points.setMinimumContentsLength(20)
        layout.addWidget(self.points)
        row=QHBoxLayout()
        for title,fn in (("刷新列表",self.point_refresh),("创建备份点",self.point_create),
                         ("隔离演练",self.point_check),("合并所选点",self.point_restore),
                         ("删除所选点",self.point_delete)):
            btn=QPushButton(title)
            btn.clicked.connect(fn)
            row.addWidget(btn)
        layout.addLayout(row)
        self.point_status=QLabel("请选择归档目录。口令核验前可恢复性未知。")
        self.point_status.setTextFormat(Qt.PlainText)
        self.point_status.setWordWrap(True)
        layout.addWidget(self.point_status)
        self.path.textChanged.connect(self.pin_points)
        self.secret.textChanged.connect(self.point_forget_verifications)

    def point_forget_verifications(self,*_):
        self.point_results.clear()
        for i in range(self.points.count()):
            label=self.points.itemText(i).rsplit(" · ",1)[0]+" · 待核验"
            self.points.setItemText(i,label)
            self.points.setItemData(i,label,Qt.ToolTipRole)

    def point_clear(self):
        self.point_results.clear()
        self.points.clear()
        self.point_status.setText("已清除历史备份点核验结果，请重新刷新。")

    def pin_points(self,*_):
        self.point_identity=None
        self.point_clear()
        try:
            self.point_identity=points.identify(self.path.text())
        except (OSError,ValueError):
            self.point_status.setText("无法确认归档磁盘，请重新选择目录。")
            return
        self.point_refresh()

    @staticmethod
    def _point_guard():
        if not windows.unlocked():
            raise PermissionError("已锁屏。")

    def _point_access(self,password=True):
        if self.busy() or not self.point_identity or not self.path.text():
            raise ValueError("请先选择目录，等待其它归档操作结束。")
        self._point_guard()
        if password and len(self.secret.text())<12:
            raise ValueError("请输入至少 12 字符的归档口令。")

    @staticmethod
    def _scope_label(audio,links,refs,mem):
        return "、".join((["录音"] if audio else [])+(["关系"] if links else [])+
                         (["证据"] if refs else [])+
                         [memory.LABELS[memory.COMPONENTS[k]] for k in sorted(mem)]) or "普通"

    def point_refresh(self,*_,selected=None):
        try:
            self._point_access(False)
            old=selected or self.points.currentData()
            items=points.list_points(self.path.text(),expected=self.point_identity)
            self.points.clear()
            for p in items:
                status=self.point_results.get((p.name,p.stamp),"unknown")
                mark={"unknown":"待核验","verified":"回验通过","failed":"未能核验"}[status]
                text=f"{p.timestamp.astimezone():%Y-%m-%d %H:%M:%S} · {p.bytes/1048576:.2f} MiB · {self._scope_label(*p.scope)} · {mark}"
                self.points.addItem(text,p)
                self.points.setItemData(self.points.count()-1,text,Qt.ToolTipRole)
                if old and old.name==p.name:
                    self.points.setCurrentIndex(self.points.count()-1)
            self.point_status.setText(f"共 {len(items)} 个独立备份点；未核验点的可恢复性未知。")
        except (OSError,ValueError,PermissionError):
            self.points.clear()
            self.point_status.setText("无法读取已选磁盘，请重新选择目录。")

    def _point_ask(self,title,message):
        return QMessageBox.question(self,title,message,QMessageBox.Yes|QMessageBox.No,QMessageBox.No)==QMessageBox.Yes

    def point_create(self):
        try:
            self._point_access()
            scope=self.media.isChecked(),self.links.isChecked(),self.refs.isChecked(),self.memory_options()
            gen=self.generation
            if not self._point_ask("创建历史备份点",
                   "将创建独立完整副本，写入并回验后命名。旧点可能含已改删内容。\n目录："+self.path.text()+
                   "\n范围："+self._scope_label(*scope)+"\n请确认已输入正确的独立口令。"):
                return
            if gen!=self.generation:
                return
            self._point_access()
            self.disarm()
            p=points.create(self.w.store,self.path.text(),self.secret.text(),expected=self.point_identity,
                  include_audio=scope[0],include_links=scope[1],include_refs=scope[2],memory_options=scope[3],
                  guard=self._point_guard)
            self.point_results[(p.name,p.stamp)]="verified"
            self.point_refresh(selected=p)
            self.point_status.setText("已创建并回验独立备份点；本机库及其它副本未修改。")
        except Exception:
            self.point_status.setText("未能创建完整备份点；已有副本不受影响。请检查空间、磁盘和口令。")

    def _point_rehearse(self,p):
        self._point_access()
        result=points.rehearse(self.w.store,self.path.text(),p,self.secret.text(),expected=self.point_identity,
                               guard=self._point_guard)
        self.point_results[(p.name,p.stamp)]="verified"
        self.point_refresh(selected=p)
        return result

    def point_check(self):
        p=self.points.currentData()
        if p is None:
            return
        try:
            result=self._point_rehearse(p)
            self.point_status.setText(f"隔离演练通过，核验 {result.rows} 行；本机库未改动。\n"+result.preview.summary())
        except Exception:
            self.point_results[(p.name,p.stamp)]="failed"
            self.point_refresh(selected=p)
            self.point_status.setText("未能核验所选点（可能是口令错误、磁盘故障或损坏）。本机库未改动。")

    def point_restore(self):
        p=self.points.currentData()
        if p is None:
            return
        try:
            self.disarm()
            plan=self._point_rehearse(p).preview
            if not plan.ready:
                self.point_status.setText("已停止合并。"+plan.summary())
                return
            gen=self.generation
            if not self._point_ask("从历史备份点合并恢复",plan.summary()+
                        "\n继续将暂停采集、关闭接收、撤销本机配对和会话，恢复后重新授权。是否确认？"):
                self.point_status.setText("已取消，本机库未改动。")
                return
            if gen!=self.generation:
                return
            self._point_access()
            if not self.w.library.discard() or self.w.stop() is False:
                return
            if self.w.store.db.total_changes!=plan.stamp[1]:
                self.point_status.setText("本机记录已变化，请重新预览。")
                return
            self.w.sync_page.stop()
            self.w.mcp_access.stop()
            self.w.memory_page.lock()
            count=points.restore(self.w.store,self.path.text(),p,self.secret.text(),expected=self.point_identity,
                                 confirmed=plan,guard=self._point_guard)
        except Exception:
            self.point_status.setText("未能合并所选历史点；未提交部分内容，请重新核验。")
            return
        self.point_status.setText(f"已合并 {count} 行。采集仍暂停，请重新配对及授权。")
        try:
            self.w.sync_page.reset_after_restore()
            self.w.auto_start.setChecked(False)
            self.w.library.list_notes()
            self.w.assistant_page.invalidate()
            self.w.memory_page.reload()
            self.w.refresh()
        except Exception:
            self.point_status.setText(self.point_status.text()+" 已提交，请重新打开查看。")

    def point_delete(self):
        p=self.points.currentData()
        if p is None:
            return
        try:
            self._point_access(False)
            gen=self.generation
            if not self._point_ask("永久删除所选历史备份点",
                  f"永久删除 {p.timestamp.astimezone():%Y-%m-%d %H:%M:%S} 的副本？此操作不可撤销。"):
                return
            if gen!=self.generation:
                return
            self._point_access(False)
            points.delete(self.path.text(),p,expected=self.point_identity,confirmed=True)
            self.point_results.pop((p.name,p.stamp),None)
            self.point_refresh()
            self.point_status.setText("已删除选中的历史副本，其它点未修改。")
        except Exception:
            self.point_status.setText("未删除历史点，请重新选择和核验磁盘。")
