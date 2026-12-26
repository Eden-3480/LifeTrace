"""Explicit offline speech recognition, editable draft and time-adjacent activity."""
from datetime import timedelta
import os
from pathlib import Path
import sqlite3
import sys

from PySide6.QtCore import QDate, QProcess, QTimer
from PySide6.QtWidgets import (QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton,
                               QPlainTextEdit, QFileDialog, QMessageBox)
import hub
import memory

# Static child program. -I isolates the external interpreter from the checkout and .deps.
# Data arrives through stdin, never through argv. The only model accepted is local Whisper tiny.
DECODER = r"""
import sys,io,av
raw=sys.stdin.buffer.read()
samples=bytearray()
resampler=av.AudioResampler(format="s16",layout="mono",rate=16000)
def append(frame):
    for part in resampler.resample(frame):
        samples.extend(bytes(part.planes[0])[:part.samples*2])
        if len(samples)>1800*32000:
            sys.exit(4)
with av.open(io.BytesIO(raw),format="mov" if raw[4:8]==b"ftyp" else "wav",
             options={"protocol_whitelist":"pipe","enable_drefs":"0"}) as source:
    for frame in source.decode(audio=0):
        append(frame)
    append(None)
if not samples:
    sys.exit(4)
"""
FORMAT_SEGMENTS = r"""
lines=[]
for segment in out.get("segments",()):
    text=segment["text"].strip()
    if text:
        seconds,ms=divmod(max(0,round(segment["start"]*1000)),1000)
        lines.append(f"[{seconds//3600:02}:{seconds//60%60:02}:{seconds%60:02}.{ms:03}] {text}")
result="\n".join(lines) or out["text"].strip()
sys.stdout.buffer.write(result.encode("utf-8"))
"""
WORKER = r"""
import hashlib,sys,os
from pathlib import Path
model=Path(sys.argv[1])
with model.open("rb") as stream:
    if hashlib.file_digest(stream,"sha256").hexdigest()!="65147644a518d12f04e32d6f3b26facc3f8dd46e5390956a9424a650c0ce22b9":
        sys.exit(3)
import numpy as np
import whisper,torch
torch.set_num_threads(min(4,os.cpu_count() or 1))
""" + DECODER + r"""
audio=np.frombuffer(samples,np.int16).astype(np.float32)/32768
net=whisper.load_model(str(model),device="cpu")
out=net.transcribe(audio,fp16=False,verbose=None,temperature=0,condition_on_previous_text=False)
""" + FORMAT_SEGMENTS


def local_runtime():
    """Find the approved local speech environment without prompting for model files."""
    home = os.environ.get("LOCALAPPDATA")
    if home:
        speech = Path(home)/"LifeTraceSpeech"
        runtime = speech/"venv"/"Scripts"/"python.exe"
        if runtime.is_file():
            return str(runtime)
    return next((str(Path(p)/"python.exe") for p in os.get_exec_path()
                 if os.path.isabs(p) and (Path(p)/"python.exe").is_file()), None)


def local_tools(parent):
    python = local_runtime()
    if not python:
        return None, None
    home = os.environ.get("LOCALAPPDATA")
    if home:
        speech = Path(home)/"LifeTraceSpeech"
        model = speech/"tiny.pt"
        if Path(python) == speech/"venv"/"Scripts"/"python.exe" and model.is_file():
            return python, model
    root = Path(sys.executable).parent if getattr(sys,"frozen",False) else Path(__file__).resolve().parent
    model = root/"tiny.pt"
    if not model.is_file():
        name, _ = QFileDialog.getOpenFileName(parent,"选择官方 Whisper 多语言 tiny.pt，不会自动下载","","Whisper 模型 (*.pt)")
        if not name:
            return python, None
        model = Path(name)
    return python, model


def nearby(db, event):
    a,b=hub.instant(event["start"]),hub.instant(event["end"])
    start,end=a.timestamp()-900,b.timestamp()+900
    rows=hub.timeline(db,(a.date()-timedelta(days=2)).isoformat(),(b.date()+timedelta(days=2)).isoformat())
    return [r for r in rows if r["kind"]!="audio" and r["start"]<=end and r["end"]>=start][:100]


def launch_assistant(window, event):
    page=window.assistant_page
    day=QDate.fromString(event["start"][:10],"yyyy-MM-dd")
    page.mode.setCurrentIndex(0)
    for field in page.dates:
        field.setDate(day)
    for index,box in enumerate(page.sources):
        box.setChecked(index==2)
    page.query.setText("归纳这段录音的要点与待办，注明依据 "+event["id"][:10])
    window.tabs.setCurrentWidget(page)


class Review(QDialog):
    def __init__(self, window, event, media, digest):
        super().__init__(window)
        self.host,self.record,self.media,self.digest=window,event,media,digest
        self.setWindowTitle("录音复盘")
        self.resize(740,540)
        self.sending=False
        self.process=QProcess(self)
        self.process.setStandardErrorFile(QProcess.nullDevice())
        self.process.finished.connect(self.complete)
        self.process.errorOccurred.connect(self.failed)
        self.limit=QTimer(self)
        self.limit.setSingleShot(True)
        self.limit.timeout.connect(self.stop)
        self.finished.connect(self.stop)
        layout=QVBoxLayout(self)
        self.state=QLabel("可粘贴文字或调用本机 Whisper tiny，最长 30 分钟。保留段首时间码可在记忆问答中定位试听。")
        self.state.setWordWrap(True)
        layout.addWidget(self.state)
        self.text=QPlainTextEdit()
        self.text.setPlainText(event["data"]["transcript"])
        self.text.setPlaceholderText("在此填写、粘贴或校对录音文字…")
        layout.addWidget(self.text,2)
        self.context=QPlainTextEdit()
        self.context.setReadOnly(True)
        self.context.setPlaceholderText("按需查看录音前后 15 分钟内的其他来源。仅展示时间关联，不写入笔记。")
        layout.addWidget(self.context,1)
        bar=QHBoxLayout()
        layout.addLayout(bar)
        def add(title,fn):
            button=QPushButton(title)
            button.clicked.connect(fn)
            bar.addWidget(button)
            return button
        self.run=add("本地转写",self.recognize)
        self.cancel=add("停止",self.stop)
        self.cancel.setEnabled(False)
        add("查看同时段记录",self.related)
        self.save=add("保存笔记",lambda:self.commit(False))
        self.ask=add("保存并转到 AI 助理",lambda:self.commit(True))

    def related(self):
        rows=nearby(self.host.store.db,self.record)
        self.context.setPlainText("\n".join(
            f'{r["event"]["start"]}  {hub.NAMES[r["kind"]]}  {hub.describe(r["event"])}'
            for r in rows) or "未找到同时段记录。")

    def running(self, on):
        for b in (self.run,self.save,self.ask):
            b.setEnabled(not on)
        self.cancel.setEnabled(on)
        self.text.setReadOnly(on)

    def recognize(self):
        if self.record["data"]["duration_ms"]>1800000:
            self.state.setText("录音超过 30 分钟，请分段后处理。")
            return
        if self.text.toPlainText().strip() and not self.host.confirm("重新转写","成功后将替换当前草稿，继续？"):
            return
        python,model=local_tools(self)
        if not python:
            self.state.setText("请安装 Python 3.12、openai-whisper 和 PyAV，或直接粘贴文字。")
            return
        if not model:
            return
        if not self.host.confirm("本地转写",f"将解密这一段录音，交给本机 Python、PyAV 和 Whisper 识别。请确认程序可信。\n{python}\n不会请求云端模型。继续？"):
            return
        try:
            raw=self.media.read(self.digest)
        except (OSError,ValueError):
            self.state.setText("加密原件缺失或损坏。")
            return
        self.running(True)
        self.state.setText("正在本机识别，请稍候。关闭窗口将停止转写。")
        self.process.start(python,["-I","-c",WORKER,str(model)])
        self.process.write(raw)
        self.process.closeWriteChannel()
        self.limit.start(900000)

    def stop(self,*args):
        self.limit.stop()
        if self.process.state()!=QProcess.NotRunning:
            self.process.kill()
            self.process.waitForFinished(2000)
            self.state.setText("已停止转写。")
        self.running(False)

    def failed(self,*args):
        self.limit.stop()
        self.running(False)
        self.state.setText("本地识别进程未能运行。请检查 Python 和 Whisper。")

    def complete(self,code,*args):
        self.limit.stop()
        self.running(False)
        draft=bytes(self.process.readAllStandardOutput()).decode("utf-8",errors="replace").strip()
        if code==0 and draft:
            self.text.setPlainText(draft)
            self.state.setText("已生成草稿。分段时间为估算值，请校对时间码、文字和人名后再保存。")
        elif code==3:
            self.state.setText("模型校验不通过，请使用官方多语言 tiny.pt。")
        else:
            self.state.setText("未识别出文字。请检查音频、Whisper 或 PyAV，也可粘贴转写。")

    def commit(self,ask):
        body=self.text.toPlainText().strip()
        if not 1<=len(body)<=100000:
            self.state.setText("笔记请输入 1 至 100000 个字符。")
            return
        store=self.host.store
        uid=hub.validate(self.record,True)[0]
        if not self.media.link(uid):
            self.state.setText("原记录已删除或超出保留期。")
            return
        if not self.media.valid_day(hub.instant(self.record["start"]), "notes"):
            self.state.setText("该日期超出独立笔记保留期，请先调整存储管理设置。")
            return
        try:
            title="录音 "+self.digest[:10]+" · "+self.record["data"]["title"][:80]
            memory.note(store.db,title,body,hub.instant(self.record["start"]))
            store.flush()
        except (OSError,sqlite3.Error):
            QMessageBox.warning(self,"无法确认保存","请检查磁盘空间，并在重试前核对笔记。")
            return
        self.host.assistant_page.invalidate()
        self.sending=ask
        self.accept()
