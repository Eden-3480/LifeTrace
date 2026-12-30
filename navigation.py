"""Responsive page navigation; no search of records or network activity."""
from dataclasses import dataclass

from PySide6.QtGui import QKeySequence, QShortcut
from PySide6.QtWidgets import (
    QButtonGroup, QComboBox, QDialog, QFrame, QHBoxLayout, QLabel,
    QLineEdit, QListWidget, QListWidgetItem, QPushButton, QSizePolicy,
    QVBoxLayout, QWidget,
)
from PySide6.QtCore import QEvent, Qt


STYLE = """
QFrame#sideRail {background:#e9eff6; border:1px solid #dbe4ed; border-radius:12px}
QFrame#sideRail QLabel {background:transparent;color:#51677f;font-size:12px}
QFrame#sideRail QPushButton {background:transparent; border:1px solid transparent;
    border-radius:7px; padding:5px 2px; min-height:24px; text-align:center}
QFrame#sideRail QPushButton:hover {background:#f6fbfb; border-color:#b4d8d2}
QFrame#sideRail QPushButton:checked {background:#d4ede7; border-color:#a7d7cd;
    color:#0a5147;font-weight:700}
QFrame#sideRail QPushButton:focus {border-color:#327c73}
QLabel#navTitle {font-size:16px;font-weight:700;color:#173a54}
QListWidget#pageMatches {background:white;border:1px solid #d9e4ee;border-radius:8px;
    selection-background-color:#d4ede7;selection-color:#123d37}
QListWidget#pageMatches::item {padding:8px}
QLineEdit#pageQuery {background:white;border:1px solid #d9e4ee;border-radius:8px;padding:8px}
"""


@dataclass(frozen=True)
class Route:
    key: str
    label: str
    page: QWidget
    subpage: QWidget | None = None
    aliases: str = ""


@dataclass(frozen=True)
class Section:
    title: str
    compact: str
    routes: tuple[Route, ...]


def sections(window):
    w = window
    m = w.memory_page
    memory = (
        Route("content-search", "内容搜索", w.content_search, aliases="统一搜索 原始记录 查找内容"),
        Route("daily", "每日总结", m, m.daily, "日报 daily"),
        Route("evidence-report", "证据日报与周报", m, m.evidence_report, "来源 行动建议 有据报告"),
        Route("event-drafts", "事件草稿", m, m.event_memory, "事件整理 自动记忆 周草稿"),
        Route("tasks", "待办与决策", m, m.tasks, "行动项 确认 状态 决定 任务"),
        Route("people", "人物与项目", m, m.entities, "关联 标签 project 地点 趋势 项目回顾 项目双周 双周对比 未结事项 跨周未结"),
        Route("period", "长期回顾", m, m.period, "复盘 历史 月报 周报"),
        Route("cross", "跨设备回顾", m, m.cross_review, "证据 原文 同时段"),
        Route("transcribe", "录音转写", m, m.audio, "语音 whisper 录音片段 校对 定位播放 波形选段 待校对 逐句搜索 搜索已校对片段"),
        Route("notes", "屏幕记忆", w.library.page, aliases="笔记 ocr notes"),
    )
    return (
        Section("首页", "首页", (Route("home", "首页", w.home, aliases="home 概览 今日"),)),
        Section("时间线", "时间", (Route("timeline", "活动概览", w.activity_page, aliases="排行 前台 timeline"),)),
        Section("数字记忆", "记忆", memory),
        Section("AI 问答", "问答", (
            Route("knowledge", "记忆问答", m, m.knowledge, "检索 引用 追问"),
            Route("assistant", "AI 助理", w.assistant_page, aliases="本地模型 ollama GPT DeepSeek"),
        )),
        Section("数据分析", "分析", (
            Route("hub", "数据中心", w.hub, aliases="健康 消费 账单 趋势 数据质量"),
            Route("reports", "检索与复盘", w.library.report_page, aliases="统计 周报"),
        )),
        Section("设备同步", "设备", (Route("sync", "设备同步", w.sync_page, aliases="手表 手机 配对 接收 设备诊断 复测清单 逐条收件 收件核对 日期核对 每日补传"),)),
        Section("设置与隐私", "设置", (
            Route("privacy", "采集与隐私", w.settings_page, aliases="规则 允许名单 保留期"),
            Route("capture", "窗口识别", w.capture_page, aliases="OCR 截图"),
            Route("storage", "存储管理", w.storage_page, aliases="磁盘 容量 清理"),
            Route("archive", "加密归档", w.archive_page, aliases="备份 恢复 迁移 backup 完整记忆迁移 历史备份点 隔离演练 历史点比较 备份差异"),
            Route("mcp", "本地只读 MCP", w.mcp_access, aliases="模型上下文协议 授权 本地接口 项目查询 MCP双周 未结明细"),
        )),
    )


class PagePicker(QDialog):
    """Only the fixed page catalog is searchable, never personal content."""

    def __init__(self, navigation):
        super().__init__(navigation)
        self.navigation = navigation
        self.setWindowTitle("查找功能")
        self.resize(445, 380)
        layout = QVBoxLayout(self)
        self.query = QLineEdit()
        self.query.setObjectName("pageQuery")
        self.query.setAccessibleName("按页面、分类或关键词查找功能")
        self.query.setPlaceholderText("例如：跨设备、配对、备份")
        layout.addWidget(self.query)
        self.results = QListWidget()
        self.results.setObjectName("pageMatches")
        self.results.setAccessibleName("可跳转页面")
        layout.addWidget(self.results)
        self.hint = QLabel("仅搜索页面名称和功能，不读取个人记录。")
        layout.addWidget(self.hint)
        self.query.textChanged.connect(self.render)
        self.query.returnPressed.connect(self.choose)
        self.query.installEventFilter(self)
        self.results.itemActivated.connect(self.choose)
        self.render()
        self.query.setFocus()

    def render(self, *_):
        terms = self.query.text().casefold().split()
        self.results.clear()
        for section in self.navigation.sections:
            for route in section.routes:
                metadata = f"{section.title} {route.label} {route.aliases}".casefold()
                if all(term in metadata for term in terms):
                    title = route.label if section.title == route.label else f"{section.title} / {route.label}"
                    item = QListWidgetItem(title)
                    item.setData(Qt.UserRole, route.key)
                    self.results.addItem(item)
        self.results.setCurrentRow(0)
        self.hint.setText(
            "仅搜索页面名称和功能，不读取个人记录。" if self.results.count() else "没有匹配功能，请缩短关键词。"
        )

    def eventFilter(self, watched, event):
        if watched is self.query and event.type() == QEvent.KeyPress and event.key() in (Qt.Key_Down, Qt.Key_Up):
            if self.results.count():
                step = 1 if event.key() == Qt.Key_Down else -1
                row = min(self.results.count() - 1, max(0, self.results.currentRow() + step))
                self.results.setCurrentRow(row)
            return True
        return super().eventFilter(watched, event)

    def choose(self, item=None):
        item = item or self.results.currentItem()
        if item is not None:
            self.navigation.go(item.data(Qt.UserRole))
            self.accept()


class Navigation(QWidget):
    """Controller for the existing top-level tabs and MemoryPage deep links."""

    def __init__(self, window):
        super().__init__(window)
        self.window = window
        self.tabs = window.tabs
        self.memory_tabs = window.memory_page.tabs
        self.tabs.tabBar().hide()
        self.memory_tabs.tabBar().hide()
        self.sections = sections(window)
        self.routes = {route.key: (i, route) for i, section in enumerate(self.sections) for route in section.routes}
        self.last = [section.routes[0].key for section in self.sections]
        self.active = None
        self._routing = False
        self._compact = None
        self.picker = None
        self.setStyleSheet(STYLE)

        shell = QHBoxLayout(self)
        shell.setContentsMargins(0, 0, 0, 0)
        shell.setSpacing(10)
        self.rail = QFrame()
        self.rail.setObjectName("sideRail")
        self.rail.setAccessibleName("主导航")
        rail = QVBoxLayout(self.rail)
        rail.setContentsMargins(5, 8, 5, 8)
        rail.setSpacing(4)
        self.rail_caption = QLabel("主导航")
        self.rail_caption.setAlignment(Qt.AlignCenter)
        rail.addWidget(self.rail_caption)
        self.buttons = QButtonGroup(self)
        for index, section in enumerate(self.sections):
            button = QPushButton(section.title)
            button.setCheckable(True)
            button.setAccessibleName(section.title)
            button.setToolTip(f"{section.title} · Ctrl+{index+1}")
            button.setAccessibleDescription("上下键移动，回车打开当前分类")
            button.installEventFilter(self)
            rail.addWidget(button)
            self.buttons.addButton(button, index)
        self.buttons.idClicked.connect(lambda index: self.go(self.last[index]))
        rail.addStretch()
        shell.addWidget(self.rail)

        content = QVBoxLayout()
        content.setSpacing(3)
        bar = QHBoxLayout()
        bar.setSpacing(9)
        self.title = QLabel()
        self.title.setObjectName("navTitle")
        bar.addWidget(self.title)
        self.pages = QComboBox()
        self.pages.setAccessibleName("当前分类的子页面")
        self.pages.setSizePolicy(QSizePolicy.Maximum, QSizePolicy.Fixed)
        self.pages.activated.connect(self.select_page)
        bar.addWidget(self.pages)
        bar.addStretch()
        self.find = QPushButton("查找功能  Ctrl+K")
        self.find.setAccessibleName("查找功能")
        self.find.clicked.connect(self.open_picker)
        bar.addWidget(self.find)
        self.search = QPushButton("搜内容")
        self.search.setAccessibleName("统一内容搜索")
        self.search.setToolTip("统一内容搜索  Ctrl+Shift+F")
        self.search.clicked.connect(self.open_search)
        bar.addWidget(self.search)
        self.theme = QPushButton("深色")
        self.theme.setCheckable(True)
        self.theme.setAccessibleName("切换浅色或深色主题")
        self.theme.toggled.connect(window.change_theme)
        bar.addWidget(self.theme)
        content.addLayout(bar)
        content.addWidget(self.tabs, 1)
        shell.addLayout(content, 1)

        self.shortcut = QShortcut(QKeySequence("Ctrl+K"), self)
        self.shortcut.activated.connect(self.open_picker)
        self.search_shortcut = QShortcut(QKeySequence("Ctrl+Shift+F"), self)
        self.search_shortcut.activated.connect(self.open_search)
        self.rail_shortcut = QShortcut(QKeySequence("F6"),self)
        self.rail_shortcut.activated.connect(self.focus_rail)
        self.content_shortcut = QShortcut(QKeySequence("Shift+F6"),self)
        self.content_shortcut.activated.connect(self.focus_content)
        self.category_shortcuts=[]
        for index in range(len(self.sections)):
            key=QShortcut(QKeySequence(f"Ctrl+{index+1}"),self)
            key.activated.connect(lambda i=index:self.go(self.last[i]))
            self.category_shortcuts.append(key)
        self.tabs.currentChanged.connect(self.sync)
        self.memory_tabs.currentChanged.connect(self.sync)
        self.compact(False)
        self.sync()

    def resizeEvent(self, event):
        super().resizeEvent(event)
        self.compact(event.size().width() < 955)

    def compact(self, on):
        if self._compact is on:
            return
        self._compact = on
        self.rail.setFixedWidth(55 if on else 132)
        self.rail_caption.setVisible(not on)
        for index, section in enumerate(self.sections):
            self.buttons.button(index).setText(section.compact if on else section.title)

    def open_search(self):
        self.go("content-search")
        self.window.content_search.query.setFocus(Qt.ShortcutFocusReason)
        self.window.content_search.query.selectAll()

    def focus_rail(self):
        button=self.buttons.checkedButton()
        if button:
            button.setFocus(Qt.ShortcutFocusReason)

    def focus_content(self):
        if self.active is None:
            return
        page=self.active.subpage or self.active.page
        for child in page.findChildren(QWidget):
            if child.isVisible() and child.isEnabled() and child.focusPolicy() & Qt.TabFocus:
                child.setFocus(Qt.ShortcutFocusReason)
                return
        if self.pages.isVisible():
            self.pages.setFocus(Qt.ShortcutFocusReason)

    def eventFilter(self, watched, event):
        if event.type()==QEvent.KeyPress and watched in self.buttons.buttons():
            index=self.buttons.id(watched)
            key=event.key()
            if key in (Qt.Key_Up,Qt.Key_Down,Qt.Key_Home,Qt.Key_End):
                target=(0 if key==Qt.Key_Home else len(self.sections)-1 if key==Qt.Key_End
                        else (index+(-1 if key==Qt.Key_Up else 1))%len(self.sections))
                self.buttons.button(target).setFocus(Qt.ShortcutFocusReason)
                return True
            if key in (Qt.Key_Return,Qt.Key_Enter):
                self.go(self.last[index])
                return True
        return super().eventFilter(watched,event)

    def select_page(self, index):
        key = self.pages.itemData(index)
        if key is not None:
            self.go(key)

    def go(self, key):
        _, route = self.routes[key]
        self._routing = True
        try:
            if route.subpage is not None:
                self.memory_tabs.setCurrentWidget(route.subpage)
            self.tabs.setCurrentWidget(route.page)
        finally:
            self._routing = False
        self.sync()

    def sync(self, *_):
        if self._routing:
            return
        page, subpage = self.tabs.currentWidget(), self.memory_tabs.currentWidget()
        for index, route in self.routes.values():
            if page is route.page and (route.subpage is None or subpage is route.subpage):
                section = self.sections[index]
                self.active = route
                self.last[index] = route.key
                self.buttons.button(index).setChecked(True)
                self.title.setText(section.title)
                self.pages.clear()
                for option in section.routes:
                    self.pages.addItem(option.label, option.key)
                self.pages.setCurrentIndex(self.pages.findData(route.key))
                self.pages.setVisible(len(section.routes) > 1)
                return

    def open_picker(self):
        if self.picker is None:
            picker = self.picker = PagePicker(self)
            picker.finished.connect(self.picker_closed)
            picker.finished.connect(picker.deleteLater)
            picker.open()
        else:
            self.picker.raise_()
            self.picker.query.setFocus()

    def picker_closed(self, *_):
        self.picker = None

    def close_picker(self):
        if self.picker is not None:
            self.picker.reject()
