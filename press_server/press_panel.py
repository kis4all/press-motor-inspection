"""웜샤프트 압입력 화면: 측정 목록 + 추이 그래프. 통신은 press_core.PressCore 가 맡는다."""
from collections import deque

import pyqtgraph as pg
from PySide6 import QtCore, QtGui, QtWidgets

from press_core import PressCore

MAX_POINTS = 50          # 그래프에 표시할 최근 측정 수
MAX_LINES = 1000         # 목록에 남길 줄 수 (엑셀에는 모두 저장됨)
COLOR = {"OK": "#1a9c3a", "NG": "#d62728"}


class LimitDialog(QtWidgets.QDialog):
    def __init__(self, core, parent=None):
        super().__init__(parent)
        self.setWindowTitle("상한/하한값 설정")
        form = QtWidgets.QFormLayout(self)
        self.upper, self.lower = QtWidgets.QSpinBox(), QtWidgets.QSpinBox()
        for sp, v, name in ((self.upper, core.upper, "상한치"), (self.lower, core.lower, "하한치")):
            sp.setRange(0, 300)
            sp.setSuffix(" kg")
            sp.setValue(v)
            form.addRow(name, sp)
        bb = QtWidgets.QDialogButtonBox()
        bb.addButton("저장", QtWidgets.QDialogButtonBox.AcceptRole)
        bb.addButton("취소", QtWidgets.QDialogButtonBox.RejectRole)
        bb.accepted.connect(self.check)
        bb.rejected.connect(self.reject)
        form.addRow(bb)

    def check(self):
        if self.lower.value() >= self.upper.value():
            QtWidgets.QMessageBox.warning(self, "확인", "상한치가 하한치보다 커야 합니다.")
            return
        self.accept()


class PressPanel(QtWidgets.QGroupBox):
    record = QtCore.Signal(object)       # 통신 스레드 -> 화면
    event_msg = QtCore.Signal(str)

    def __init__(self, data_dir, plot_cls=pg.PlotWidget, parent=None):
        super().__init__("웜샤프트 압입력", parent)
        self.core = PressCore(data_dir, self.record.emit, self.event_msg.emit)
        self.record.connect(self.on_record)

        self.text = QtWidgets.QPlainTextEdit(readOnly=True)
        self.text.setMaximumBlockCount(MAX_LINES)
        self.text.setStyleSheet("font-size: 20px;")

        self.plot = plot_cls(title="웜샤프트 압입력 추이")
        self.plot.showGrid(x=True, y=True, alpha=0.3)
        self.plot.setLabel("left", "압입력 (kg)")
        self.plot.setLabel("bottom", "순번")
        self.plot.setYRange(0, 300, padding=0)
        self.plot.setMouseEnabled(x=False, y=False)
        self.plot.getAxis("bottom").setStyle(maxTickLevel=0)
        self.points = deque(maxlen=MAX_POINTS)
        self.curve = self.plot.plot(pen=pg.mkPen("#1a9c3a", width=1), symbol="o", symbolSize=7,
                                    symbolPen=None)
        pen = pg.mkPen("#1f77b4", style=QtCore.Qt.DashLine)
        opts = {"color": "#1f77b4", "position": 0.06}
        self.l_upper = pg.InfiniteLine(self.core.upper, 0, pen, label="상한 {value:.0f}", labelOpts=opts)
        self.l_lower = pg.InfiniteLine(self.core.lower, 0, pen, label="하한 {value:.0f}", labelOpts=opts)
        self.plot.addItem(self.l_upper)
        self.plot.addItem(self.l_lower)

        btn = QtWidgets.QPushButton("상한/하한값 설정")
        btn.clicked.connect(self.edit_limits)
        left = QtWidgets.QVBoxLayout()
        left.addWidget(self.text, 1)
        left.addWidget(btn)
        lay = QtWidgets.QHBoxLayout(self)
        lay.addLayout(left, 1)
        lay.addWidget(self.plot, 1)

    def edit_limits(self):
        d = LimitDialog(self.core, self)
        if d.exec():
            self.core.upper, self.core.lower = d.upper.value(), d.lower.value()
            self.l_upper.setValue(self.core.upper)
            self.l_lower.setValue(self.core.lower)

    def on_record(self, r):
        cur = QtGui.QTextCursor(self.text.document())
        cur.movePosition(QtGui.QTextCursor.End)
        fmt = QtGui.QTextCharFormat()
        fmt.setForeground(QtGui.QColor(COLOR[r.status]))
        if not self.text.document().isEmpty():
            cur.insertBlock()
        cur.insertText(f"{r.when:%Y-%m-%d %H:%M:%S}   {r.text or '응답없음'}   {r.status}", fmt)
        bar = self.text.verticalScrollBar()
        bar.setValue(bar.maximum())

        if self.points and r.seq <= self.points[-1][0]:      # 날짜가 바뀌어 순번이 다시 시작됨
            self.points.clear()
        self.points.append((r.seq, r.kg, r.status))
        x = [p[0] for p in self.points]
        self.curve.setData(x, [p[1] for p in self.points],
                           symbolBrush=[pg.mkBrush(COLOR[p[2]]) for p in self.points])
        self.plot.setXRange(x[0] - 0.5, max(x[-1], x[0] + 9) + 0.5, padding=0)
