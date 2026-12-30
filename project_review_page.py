"""Desktop presentation for the same bounded read-only project service as MCP."""
import sqlite3
import queue
import threading

from PySide6.QtCore import Qt, QSignalBlocker, QTimer
from PySide6.QtWidgets import (QCheckBox, QComboBox, QDialog, QHBoxLayout, QLabel,
    QListWidget, QListWidgetItem, QPlainTextEdit, QPushButton, QScrollArea, QVBoxLayout, QWidget, QMessageBox, QDialogButtonBox, QInputDialog)

import cross_review
import project_review as service
import windows

LABEL = dict(evidence="原件", segment="录音片段", task="待办", decision="决定",
             change="版本变更", suggestion="未核实建议", event="关联事件", report="关联报告",
             history_unknown="未知历史",open_item="未结追踪",open_decision="决定变化",open_item_unknown="历史不足")
STATE = dict(open="待完成",done="已完成",active="现行",superseded="已被取代",
             unknown="未知",not_created="尚未建立",not_granted="未授权",no_evidence="无可核对历史",
             verified="已核对",unverified="未核实")
METRIC = dict(computer_seconds="电脑",phone_seconds="手机",overlap_seconds="重叠",
              combined_seconds="前台并集",audio_seconds="录音时长（单列）")
OPEN_LABEL=dict(carried="延续未结",completed="期间完成",reopened="完成后重开／重开",new="本周新增",
                insufficient="历史不足",decision_change="决定变化",open="期末未结",closed="已结")


class ProjectReviewDialog(QDialog):
    PAGE=40
    def __init__(self,parent,scope,node,allowed):
        super().__init__(parent)
        self.parent_page=parent
        self.host=parent.owner.host
        self.store=parent.owner.store()
        self.scope=scope
        self.node=node
        self.allowed=allowed
        self.result=None
        self.job=None
        self.preview_dialog=None
        self.page=0
        self.selected=None
        self.setWindowTitle("项目回顾")
        self.resize(760,540)
        outer=QVBoxLayout(self)
        scroll=QScrollArea()
        scroll.setWidgetResizable(True)
        outer.addWidget(scroll)
        panel=QWidget()
        scroll.setWidget(panel)
        layout=QVBoxLayout(panel)
        intro=QLabel("仅按已确认项目和当前授权的日期/来源回顾。未核实建议不是事实；不调用模型。")
        intro.setWordWrap(True)
        layout.addWidget(intro)
        options=QHBoxLayout()
        self.history=QCheckBox("授权待办与决定历史")
        self.history.setEnabled("notes" in scope.sources)
        self.text=QCheckBox("授权录音片段文字")
        self.text.setEnabled("audio" in scope.sources)
        refresh=QPushButton("生成项目回顾")
        refresh.clicked.connect(self.refresh)
        for widget in (self.history,self.text,refresh):
            options.addWidget(widget)
        layout.addLayout(options)
        self.comparison=QCheckBox("比较连续两个完整周（周一至周日）")
        self.comparison.setEnabled(scope.first.weekday()==0 and (scope.last-scope.first).days==13)
        layout.addWidget(self.comparison)
        self.open_items=QCheckBox("未结事项 · 按项追踪")
        self.open_body=QCheckBox("单独授权未结事项正文")
        layout.addWidget(self.open_items)
        layout.addWidget(self.open_body)
        self.status=QLabel("勾选所需的单独权限，再生成回顾。")
        self.status.setWordWrap(True)
        layout.addWidget(self.status)
        self.summary=QPlainTextEdit()
        self.summary.setReadOnly(True)
        self.summary.setMaximumHeight(102)
        layout.addWidget(self.summary)
        controls=QHBoxLayout()
        self.previous=QPushButton("上一页")
        self.next=QPushButton("下一页")
        self.previous.clicked.connect(lambda:self.turn(-1))
        self.next.clicked.connect(lambda:self.turn(1))
        for widget in (self.previous,self.next):
            controls.addWidget(widget)
        layout.addLayout(controls)
        self.items=QListWidget()
        self.items.setAccessibleName("按时间排列的项目回顾结果，方向键浏览，回车回查")
        self.items.setMinimumHeight(100)
        layout.addWidget(self.items)
        self.items.currentRowChanged.connect(self.pick)
        self.items.itemActivated.connect(lambda _:self.pick(self.items.currentRow()))
        detail_controls=QHBoxLayout()
        self.citations=QComboBox()
        self.citations.setAccessibleName("项目证据原件")
        self.citations.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.citations.setMinimumContentsLength(12)
        self.open=QPushButton("核对原件 / 定位片段")
        self.open.clicked.connect(self.open_source)
        detail_controls.addWidget(self.citations,1)
        detail_controls.addWidget(self.open)
        layout.addLayout(detail_controls)
        revisions=QHBoxLayout()
        self.version_button=QPushButton("核对当时版本")
        self.current_button=QPushButton("查看当前状态")
        self.version_button.clicked.connect(self.open_version)
        self.current_button.clicked.connect(self.open_current)
        revisions.addWidget(self.version_button);revisions.addWidget(self.current_button)
        layout.addLayout(revisions)
        self.open_versions=QComboBox()
        self.open_versions.setAccessibleName("选择在授权日期内的事项版本")
        self.open_versions.setSizeAdjustPolicy(QComboBox.AdjustToMinimumContentsLengthWithIcon)
        self.open_versions.setMinimumContentsLength(14)
        self.open_versions.currentIndexChanged.connect(self.pick_open_version)
        self.open_versions.hide()
        layout.addWidget(self.open_versions)
        actions=QHBoxLayout()
        self.confirm_task=QPushButton("确认选中待办候选")
        self.confirm_task.clicked.connect(self.confirm_candidate)
        self.model_button=QPushButton("本地模型排序预览…")
        self.model_button.clicked.connect(self.model_preview)
        actions.addWidget(self.confirm_task);actions.addWidget(self.model_button)
        layout.addLayout(actions)
        self.detail=QPlainTextEdit()
        self.detail.setReadOnly(True)
        self.detail.setMinimumHeight(80)
        layout.addWidget(self.detail,1)
        self.history.toggled.connect(self._open_controls_changed)
        self.comparison.toggled.connect(self._open_controls_changed)
        self.open_items.toggled.connect(self._open_controls_changed)
        self.open_body.toggled.connect(self.clear)
        self.text.toggled.connect(self.clear)
        self._open_controls()
        self.timer=QTimer(self)
        self.timer.timeout.connect(self.check)
        self.finished.connect(self.close_content)
        self.timer.start(300)
        self.clear()

    def valid(self):
        return bool(self.allowed() and windows.unlocked() and
                    self.store is self.parent_page.owner.store() and
                    not getattr(self.host,"blocked",False))

    def check(self):
        if not self.valid():
            if self.preview_dialog:self.preview_dialog.reject()
            self.reject()
            return
        if isinstance(self.result,service.OpenItems) and self.open_epoch!=self._open_epoch():
            try:
                if self._query_open().version!=self.result.version:raise ValueError()
                self.open_epoch=self._open_epoch()
            except (ValueError,sqlite3.Error):
                self.clear()
                self.status.setText("已授权的未结事项或来源已变化，请重新生成。")
        if self.job:self.poll_model()

    def close_content(self,*_):
        self.timer.stop()
        self.clear()

    def clear(self,*_):
        self.result=None
        self.job=None
        if self.preview_dialog:self.preview_dialog.reject()
        self.selected=None
        self.open_version_row=None
        self.open_epoch=None
        with QSignalBlocker(self.open_versions):self.open_versions.clear()
        self.open_versions.hide()
        self.page=0
        with QSignalBlocker(self.items):
            self.items.clear()
        self.citations.clear()
        self.open.setEnabled(False)
        self.version_button.setEnabled(False)
        self.current_button.setEnabled(False)
        self.confirm_task.setEnabled(False)
        self.model_button.setEnabled(False)
        self.previous.setEnabled(False)
        self.next.setEnabled(False)
        for widget in (self.summary,self.detail):
            widget.clear()
        self.status.setText("权限或选择已更新，请重新生成项目回顾。")

    def _open_controls(self):
        on=(self.comparison.isEnabled() and self.comparison.isChecked()
            and self.history.isEnabled() and self.history.isChecked())
        self.open_items.setEnabled(on)
        self.open_body.setEnabled(on and self.open_items.isChecked())
        for field in (self.open_items,self.open_body):
            if not field.isEnabled():
                with QSignalBlocker(field):field.setChecked(False)

    def _open_controls_changed(self,*_):
        self._open_controls()
        self.clear()

    def _open_epoch(self):
        db=self.store.db
        return db,db.total_changes

    def _query_open(self):
        return service.open_items(self.store.db,self.scope,self.node,
                                  history=self.history.isChecked(),text=self.text.isChecked(),
                                  body=self.open_body.isChecked())

    def show_open_item(self,row):
        stat=dict(row.details)
        with QSignalBlocker(self.open_versions):
            self.open_versions.addItem("两周状态摘要",None)
            for stage in self.result.changes(row):
                detail=dict(stage.details)
                when=stage.start.astimezone(self.scope.zone).strftime("%m-%d %H:%M")
                self.open_versions.addItem(
                    f"{when} · 版本 {detail['historical_version']} · {detail['action']}",stage)
        self.open_versions.setVisible(self.open_versions.count()>1)
        self.detail.setPlainText(f"{row.title}\n{OPEN_LABEL[stat['status']]}\n"
                                 f"上周期末：{STATE[stat['start_state']]}；"
                                 f"本周期末：{STATE[stat['end_state']]}")
        self._open_citations(row)

    def _open_citations(self,row):
        _,_,originals=service.open_item_recheck(
            self.store.db,self.scope,self.node,row,history=self.history.isChecked(),
            text=self.text.isChecked(),body=self.open_body.isChecked(),expected=self.result.version)
        self.citations.clear()
        for i,original in enumerate(originals,1):
            self.citations.addItem(f"来源 {i} · {cross_review.LABELS[original.source]}",original)
        self.open.setEnabled(bool(originals))

    def pick_open_version(self,index):
        if not isinstance(self.result,service.OpenItems) or self.selected is None or index<0:
            return
        if not self.valid():
            self.reject()
            return
        try:
            row=self.open_versions.itemData(index)
            self.open_version_row=row
            if row is None:
                s=dict(self.fresh(self.selected).details)
                self.detail.setPlainText(f"{self.selected.title}\n{OPEN_LABEL[s['status']]}\n"
                    f"上周期末：{STATE[s['start_state']]}；本周期末：{STATE[s['end_state']]}")
                self._open_citations(self.selected)
                return
            row=self.fresh(row)
            stat=dict(row.details)
            self.detail.setPlainText(f"{row.title}\n历史版本 {stat['historical_version']} · "
                f"{stat['action']} · {STATE[stat['state']]}\n{row.excerpt}")
            self._open_citations(row)
        except (ValueError,sqlite3.Error):
            self.clear()
            self.status.setText("历史版本或授权已变化，请重新生成。")

    def open_item_source(self):
        original=self.citations.currentData()
        if original is None:
            return
        try:
            owner=self.selected
            version=self.open_version_row
            self.fresh(owner)
            if version is not None:self.fresh(version)
            hit=self.fresh(original)
            if hit.source=="audio":
                if not self.text.isChecked() or hit.segment_origin is None or hit.clip is None:
                    raise ValueError("需要明确授权精确的已校对录音片段。")
                import cue_search
                from segment_page import open_exact
                scope=cue_search.Scope(*self.scope.bounds(),project=self.node,text_allowed=True)
                expected=self.result
                epoch=self._open_epoch()
                def allowed():
                    nonlocal epoch
                    if (self.result is not expected or self.selected is not owner
                            or self.open_version_row is not version or not self.valid()):
                        return False
                    try:
                        now=self._open_epoch()
                        if now!=epoch:
                            # The result fingerprint covers every eligible
                            # version and its exact sources; the successor
                            # waveform service also checks the physical media.
                            if self._query_open().version!=expected.version:
                                return False
                            epoch=now
                        return True
                    except (ValueError,sqlite3.Error):
                        return False
                if not open_exact(self,self.host,scope,hit.clip,allowed,relation=hit.segment_origin):
                    raise ValueError("原件已变化或当前精确授权已失效。")
            elif self.open_body.isChecked():
                self.detail.setPlainText(f"{hit.title}\n{hit.excerpt}")
            else:
                self.detail.setPlainText(f"已核对原件 · {hit.start.isoformat()}\n未单独授权正文。")
        except (ValueError,sqlite3.Error,ImportError):
            self.clear()
            self.status.setText("精确原件或授权无法核对。")

    def refresh(self,*_):
        self.clear()
        if not self.valid():
            self.reject()
            return
        try:
            if self.open_items.isEnabled() and self.open_items.isChecked():
                self.result=self._query_open()
                self.open_epoch=self._open_epoch()
                if not self.valid():self.reject();return
                r=self.result
                names=dict(end_open="期末未结",carried_open="延续未结",new_open="新增未结",
                           previous_open_final_completed="原未结本周结清",reopened="重开",
                           insufficient="历史不足",decision_changes="决定变化")
                values=" · ".join(f"{label} {r.counts[k] if r.counts[k] is not None else '未知'}"
                                  for k,label in names.items())
                self.summary.setPlainText(f"{r.label} · 按授权历史截止核对（不读取当前状态）\n{values}")
                self.populate()
                return
            query=service.compare if self.comparison.isChecked() else service.build
            self.result=query(self.store.db,self.scope,self.node,
                                      history=self.history.isChecked(),text=self.text.isChecked())
            if not self.valid():
                self.reject()
                return
            r=self.result
            history=STATE.get(r.history_status,r.history_status)
            totals=" · ".join(f"{METRIC[k]} {n/60:g} 分" if n is not None else f"{METRIC[k]} 未知" for k,n in r.totals.items())
            days="\n".join(f"{d} 前台并集 {x['combined_seconds']/60:g} 分" if x["combined_seconds"] is not None else f"{d} 前台并集 未知" for d,x in r.days.items())
            self.summary.setPlainText(f"{r.label} · {r.source_count} 个独立原件 · 任务历史：{history}\n{totals}\n{days}")
            if isinstance(r,service.Comparison):
                counts={"new":"新增","completed":"曾完成","final_completed":"最终完成","reopened":"重开","still_open":"仍未完成","decisions_new":"新增决定","decisions_superseded":"被取代","decision_changes":"决定变更"}
                lines=[]
                for w in r.weeks:
                    m=" · ".join(f"{METRIC[k]} {n/60:g} 分" if n is not None else f"{METRIC[k]} {'未授权' if w['metric_status'][k]=='not_granted' else '未知（无证据）'}" for k,n in w["totals"].items())
                    c=" · ".join(f"{counts[k]} {n if n is not None else '未知'}" for k,n in w["counts"].items())
                    lines.append(f"{w['first']} — {w['last']} · {STATE.get(w['history'],w['history'])}\n{m}\n{c}")
                self.summary.setPlainText(r.label+"\n"+"\n".join(lines))
            self.model_button.setEnabled(True)
            self.populate()
        except (ValueError,sqlite3.Error) as exc:
            self.status.setText(str(exc) if isinstance(exc,ValueError) else "项目资料无法读取，请缩小范围。")

    def turn(self,n):
        if not self.valid():
            self.reject()
            return
        if self.result:
            try:
                if isinstance(self.result,service.OpenItems):
                    if self._query_open().version!=self.result.version:raise ValueError()
                elif isinstance(self.result,service.Comparison):
                    current=service.compare(self.store.db,self.scope,self.node,history=self.history.isChecked(),text=self.text.isChecked())
                    if current.version!=self.result.version:raise ValueError()
            except (ValueError,sqlite3.Error):
                self.clear();return
            self.page=max(0,min((len(self.result.rows)-1)//self.PAGE,self.page+n))
            self.populate()

    def populate(self):
        if not self.result:
            return
        start=self.page*self.PAGE
        with QSignalBlocker(self.items):
            self.items.clear()
            for r in self.result.rows[start:start+self.PAGE]:
                t=r.start.astimezone(self.scope.zone).strftime("%m-%d %H:%M")
                title=r.title or cross_review.LABELS[r.source]
                week=dict(r.details).get("week")
                item=QListWidgetItem(f"{t} · "+(f"第{week}周 · " if week else "")+f"{LABEL[r.category]} · {title[:72]}")
                item.setData(Qt.UserRole,r)
                self.items.addItem(item)
        self.status.setText(f"核对记录 · 第 {self.page+1} 页 · {len(self.result.rows)} 项")
        self.previous.setEnabled(self.page>0)
        self.next.setEnabled(start+self.PAGE<len(self.result.rows))
        self.pick(-1)

    def fresh(self,row):
        if not self.valid():
            raise ValueError("会话、项目或日期授权已失效。")
        if isinstance(self.result,service.OpenItems):
            return service.open_item_recheck(self.store.db,self.scope,self.node,row,
                history=self.history.isChecked(),text=self.text.isChecked(),
                body=self.open_body.isChecked(),expected=self.result.version)[1]
        if isinstance(self.result,service.Comparison):
            return service.comparison_recheck(self.store.db,self.scope,self.node,row,history=self.history.isChecked(),text=self.text.isChecked(),expected=self.result.version)
        return service.recheck(self.store.db,self.scope,self.node,row,
                    history=self.history.isChecked(),text=self.text.isChecked())

    def pick(self,index):
        self.detail.clear()
        self.citations.clear()
        self.open.setEnabled(False)
        self.version_button.setEnabled(False)
        self.current_button.setEnabled(False)
        self.confirm_task.setEnabled(False)
        self.selected=None
        self.open_version_row=None
        with QSignalBlocker(self.open_versions):self.open_versions.clear()
        self.open_versions.hide()
        if index<0 or not self.items.item(index):
            return
        try:
            r=self.fresh(self.items.item(index).data(Qt.UserRole))
            self.selected=r
            if isinstance(self.result,service.OpenItems):
                self.show_open_item(r)
                return
            stat=dict(r.details)
            lines=[r.title,r.excerpt]
            if "start_state" in stat:
                lines.append("期初："+STATE[stat["start_state"]]+"；期末："+STATE[stat["end_state"]])
                if "current_state" in stat:
                    lines.append("当前："+STATE[stat["current_state"]]+"；期内新建/完成/取代："+"/".join(
                        "是" if stat[k] else "否" for k in ("new","completed","superseded")))
            if "historical_version" in stat:
                lines.append(f"所示历史版本 {stat['historical_version']}")
            if "action" in stat:
                lines.append(f"{stat['action']} · {STATE.get(stat['state'],stat['state'])}")
            self.detail.setPlainText("\n".join(x for x in lines if x))
            for num,key in enumerate(r.support,1):
                self.citations.addItem(f"来源 {num} · {cross_review.LABELS[key[0]]}",key)
            self.open.setEnabled(bool(r.support))
            self.version_button.setEnabled(r.category in {"task","decision","change"} and "historical_version" in stat)
            self.current_button.setEnabled("current_state" in stat)
            self.confirm_task.setEnabled(r.category=="suggestion" and r.title=="待办候选")
        except (ValueError,sqlite3.Error):
            self.clear()
            self.status.setText("原件、项目或授权已变化。请重新生成项目回顾。")

    def open_version(self,*_):
        if self.selected is None:
            return
        try:
            row=self.fresh(self.selected)
            query=service.comparison_task_version if isinstance(self.result,service.Comparison) else service.task_version
            kwargs={"expected":self.result.version} if isinstance(self.result,service.Comparison) else {}
            history=query(self.store.db,self.scope,self.node,row,history=self.history.isChecked(),text=self.text.isChecked(),**kwargs)
            if not self.valid():
                self.reject()
                return
            self.detail.setPlainText(f"历史版本 {history.sequence} · {history.stamp} · "
                f"{STATE.get(history.state,history.state)}\n{history.draft.title}\n\n{history.draft.detail}")
        except (ValueError,sqlite3.Error):
            self.detail.clear()
            self.status.setText("旧版本或原件无法核对，重新生成回顾后再试。")

    def open_current(self,*_):
        if self.selected is None:
            return
        try:
            state=dict(self.fresh(self.selected).details)
            if "current_state" in state:
                label=STATE[state["current_state"]]
                version=state.get("current_version")
                self.detail.setPlainText(f"当前状态（不等同期末）：{label}"+(f" · 当前版本 {version}" if version else ""))
        except (ValueError,sqlite3.Error):
            self.detail.clear()
            self.status.setText("当前状态或原件无法核对，请重新生成。")

    def open_source(self,*_):
        if not self.selected or not self.result:
            return
        if isinstance(self.result,service.OpenItems):
            self.open_item_source()
            return
        key=self.citations.currentData()
        if not key:
            return
        try:
            row=self.selected
            self.fresh(row)
            if row.segment_origin is not None:
                original=next((x for x in self.result.rows if x.key[0]=="linked" and x.segment_origin==row.segment_origin),None)
            else:original=next((x for x in self.result.rows if x.key==("source",*key)),None)
            if original is None:
                raise ValueError("原件不在当前项目授权内。")
            self.fresh(original)
            if key[0]=="audio":
                from segment_page import open_scoped
                lo,hi=self.scope.bounds()
                if row.segment_origin is not None:lo,hi=original.start,original.end
                elif row.category=="segment" or row.key[0]=="suggestion" and row.source=="audio":
                    lo,hi=row.start,row.end
                elif original.key[0]=="linked":lo,hi=original.start,original.end
                if lo>=hi:
                    raise ValueError("录音时长不足以定位。")
                def allowed():
                    try:
                        return self.selected is row and self.fresh(row) is not None
                    except (ValueError,sqlite3.Error):
                        return False
                open_scoped(self,self.host,key[1],lo,hi,allowed)
            elif original.clipped:
                self.detail.setPlainText("原件跨越授权范围，仅展示时段："+original.start.isoformat()+" — "+original.end.isoformat())
            else:
                item,raw=cross_review.source_row(self.store.db,*key)
                if item is None or not self.valid():
                    raise ValueError("原件已失效。")
                self.detail.setPlainText(cross_review.source_body(item,raw)[:4000])
        except (ValueError,sqlite3.Error,ImportError) as exc:
            self.detail.clear()
            self.status.setText(str(exc) if isinstance(exc,ValueError) else "原件无法读取或录音片段入口尚不可用。")

    def confirm_candidate(self,*_):
        if not self.selected or not self.valid():return
        row=self.selected
        if QMessageBox.question(self,"确认待办候选","只确认该条待办？已有相同原件与建议时复用。")!=QMessageBox.Yes:return
        try:
            result=self.fresh(row)
            _,created=service.confirm_suggestion(self.store,self.scope,self.node,result,history=self.history.isChecked(),text=self.text.isChecked(),comparison=isinstance(self.result,service.Comparison),expected=self.result.version)
            self.refresh();self.status.setText("已确认待办。" if created else "已存在同一确认待办，没有重复创建。")
        except (ValueError,sqlite3.Error) as exc:self.status.setText(str(exc))

    def model_preview(self,*_):
        if not self.result or not self.valid() or self.job:return
        import assistant_page as ai
        import evidence_report as er
        url,default=ai.MODES["Ollama 问答"]
        model,ok=QInputDialog.getText(self,"本地模型","已安装的本机模型名称：",text=default)
        if not ok:return
        result=self.result
        try:
            query=service.compare if isinstance(result,service.Comparison) else service.build
            if query(self.store.db,self.scope,self.node,history=self.history.isChecked(),text=self.text.isChecked()).version!=result.version:raise ValueError("证据已变化，请重新生成。")
            report,rows=service.model_report(result)
            raw=er.proposal(report,url,model)
        except ValueError as exc:self.status.setText(str(exc));return
        dialog=self.preview_dialog=QDialog(self);dialog.setWindowTitle("精确请求预览（仅本机模型）");dialog.resize(650,430)
        layout=QVBoxLayout(dialog);layout.addWidget(QLabel(url+" · 确认后仅发送下列已预览内容。"))
        body=QPlainTextEdit(raw.decode("utf-8"));body.setReadOnly(True);layout.addWidget(body)
        buttons=QDialogButtonBox(QDialogButtonBox.Ok|QDialogButtonBox.Cancel);buttons.accepted.connect(dialog.accept);buttons.rejected.connect(dialog.reject);layout.addWidget(buttons)
        accepted=dialog.exec()==QDialog.Accepted;body.clear();self.preview_dialog=None;dialog.deleteLater()
        if not accepted or not self.valid() or self.result is not result:return
        try:
            if query(self.store.db,self.scope,self.node,history=self.history.isChecked(),text=self.text.isChecked()).version!=result.version:raise ValueError()
        except ValueError:self.clear();return
        output=queue.Queue()
        def work():
            try:output.put(er.validate_response(report,url,ai.request_model(url,raw,"",timeout=45)))
            except Exception:output.put(None)
        self.job=(output,result,rows);self.model_button.setEnabled(False);threading.Thread(target=work,daemon=True).start()

    def poll_model(self):
        output,result,rows=self.job
        try:order=output.get_nowait()
        except queue.Empty:return
        self.job=None
        if not self.valid() or self.result is not result:return
        self.model_button.setEnabled(True)
        try:
            query=service.compare if isinstance(result,service.Comparison) else service.build
            if query(self.store.db,self.scope,self.node,history=self.history.isChecked(),text=self.text.isChecked()).version!=result.version:raise ValueError()
        except ValueError:self.clear();return
        if order is None:self.status.setText("模型请求或引用验证失败，本地事实不变。");return
        self.detail.setPlainText("模型仅排序原有证据：\n"+"\n".join(rows[i-1].title+" · "+rows[i-1].excerpt for i in order))
        self.status.setText("模型逐字依据通过核验，统计与原始记录不变。")
