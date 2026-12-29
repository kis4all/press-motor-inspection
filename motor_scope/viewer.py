"""Real-time motor current viewer for LeCroy WaveRunner HRO 64Zi (VICP).

    .venv\\Scripts\\python viewer.py [--ip 192.168.1.51] [--ch C4]

- Each frame: ARM single acquisition -> wait for trigger (force trigger after timeout) -> read.
  So every displayed frame is a NEW acquisition.
- Buttons: inspection settings / restore ORIGINAL settings / save frame.
"""
import argparse
import queue
import sys
import threading
import time
import csv
import json
from datetime import datetime, timedelta
from pathlib import Path

import numpy as np
import pyqtgraph as pg
from PySide6 import QtCore, QtWidgets

import scope_settings as ss
from lecroy_vicp import LeCroyScope

try:                      # OK/NG judgement (judge.py + judge_config.json); viewer works without it
    import judge as jd
except ImportError:
    jd = None

try:                      # shared register on the press server (press.bat); viewer works without it
    from pymodbus.client import ModbusTcpClient
except ImportError:
    ModbusTcpClient = None

ROOT = Path(__file__).parent
CAPT = ROOT / "captures"

# press.bat Modbus TCP server. Addresses are 0-based (5 = 40006). Usable 0..8:
# the server has 10 registers but pymodbus shifts addresses by +1 internally, so 9 is out of range.
# 0 = initial 7, 1 = press trigger (PLC) -> do not write those two.
MB_HOST, MB_PORT, MB_ADDR = "127.0.0.1", 5020, 5
MB_POLL_S = 0.05            # 50 ms: power-on edge latency (HMI writes 1 = power on, 2 = power off)
MB_POWER_ON, MB_POWER_OFF = 1, 2
# auto inspection result -> HMI (register MB_RESULT_ADDR). Cleared to 0 at each power-on,
# so the HMI can wait for a non-zero value = result of THIS cycle.
MB_RESULT_ADDR = 6
RES_PENDING, RES_OK, RES_NG, RES_ABORT, RES_NOJUDGE = 0, 1, 2, 3, 4
RES_CODE = {"OK": RES_OK, "NG": RES_NG, "중단": RES_ABORT}       # anything else -> RES_NOJUDGE

WAVE_H, FFT_H = 430, 575    # plot heights (px) when embedded in app.py

UI_STATE = ROOT / "settings" / "viewer_ui.json"   # last waveform display window, kept across restarts

DATA = ROOT / "data"        # auto inspection: data/YYYY-MM-DD.csv + data/YYYY-MM-DD/*.npz
CSV_HEAD = ["순번", "날짜", "시간", "판정", "RMS", "최대", "최소", "P-P", "평균", "Crest",
            "기본주파수(Hz)", "단위", "트리거", "클리핑", "투입후수집(ms)", "파일", "비고"]


class ModbusLink(QtCore.QObject):
    """Reads one holding register of the press server every MB_POLL_S in a background thread;
    writes are queued and sent by the same thread (GUI never blocks on the network).
    `edge(old, new, t)` fires on every value change (t = time.perf_counter() of detection).
    The first value read after (re)connecting is only a baseline, never an edge."""
    value = QtCore.Signal(object)    # int, or None while not connected
    edge = QtCore.Signal(int, int, float)
    written = QtCore.Signal(int, int)        # (address, value) after a successful write
    status = QtCore.Signal(str)

    def __init__(self, host, port, addr):
        super().__init__()
        self.host, self.port, self.addr = host, port, addr
        self._q = queue.Queue()
        self._reset = False
        self._run = True
        self._th = threading.Thread(target=self._loop, daemon=True)
        self._th.start()

    def set_target(self, host, port):
        self.host, self.port, self._reset = host, port, True

    def write(self, v, addr=None):
        """Queue a write; addr=None -> the watched register."""
        self._q.put((addr, int(v)))

    def stop(self):
        self._run = False
        self._th.join(3)

    def _loop(self):
        cli, last_err = None, None
        prev, prev_addr = None, None          # last value seen (edge detection baseline)
        while self._run:
            try:
                if self._reset and cli is not None:
                    cli.close()
                    cli = None
                    prev = None
                self._reset = False
                if cli is None:
                    cli = ModbusTcpClient(self.host, port=self.port, timeout=1, retries=0)
                if not cli.connected and not cli.connect():
                    raise ConnectionError(f"{self.host}:{self.port} 접속 실패 (프레스 서버 실행 중?)")
                addr = self.addr
                while not self._q.empty():
                    wa, v = self._q.queue[0]           # peek: drop only after a successful write
                    wa = addr if wa is None else wa
                    r = cli.write_register(wa, v)
                    if r.isError():
                        self._q.get_nowait()           # rejected by the server: do not retry forever
                        raise IOError(f"{wa}번지 쓰기 오류: {r}")
                    self._q.get_nowait()
                    self.written.emit(wa, v)
                r = cli.read_holding_registers(addr, count=1)
                t_read = time.perf_counter()
                if r.isError() or not r.registers:
                    raise IOError(f"{addr}번지 읽기 오류: {r}")
                v = r.registers[0]
                if addr != prev_addr:
                    prev, prev_addr = None, addr
                if prev is not None and v != prev:
                    self.edge.emit(prev, v, t_read)
                if v != prev:
                    self.value.emit(v)                 # only on change (poll is 20x per second)
                prev = v
                if last_err:
                    self.status.emit(f"Modbus {self.host}:{self.port} 연결됨")
                last_err = None
            except Exception as e:  # noqa: BLE001
                self.value.emit(None)
                prev = None
                if str(e) != last_err:                 # report each new error once, not every poll
                    last_err = str(e)
                    self.status.emit(f"Modbus 오류: {e}")
                if cli is not None:
                    cli.close()
                    cli = None
                time.sleep(1.5)                        # back off before reconnecting
            time.sleep(MB_POLL_S)
        if cli is not None:
            cli.close()


class WheelGuard(QtCore.QObject):
    """Event filter: a spin box / combo box takes the mouse wheel only after it was clicked
    (has focus). Otherwise the wheel goes to the enclosing scroll area's scrollbar, so the
    side panel scrolls instead of the value changing."""

    def eventFilter(self, obj, ev):
        if ev.type() == QtCore.QEvent.Wheel and not obj.hasFocus():
            p = obj.parentWidget()
            while p is not None and not isinstance(p, QtWidgets.QAbstractScrollArea):
                p = p.parentWidget()
            if p is not None:
                QtWidgets.QApplication.sendEvent(p.verticalScrollBar(), ev)
            return True                                      # never reaches the spin/combo box
        return super().eventFilter(obj, ev)


# ----------------------------------------------------------------- analysis
def analyze(t, y, dt, fft_max_hz):
    rms = float(np.sqrt(np.mean(y ** 2)))
    ymax, ymin = float(y.max()), float(y.min())
    peak = max(abs(ymax), abs(ymin))
    n = y.size
    win = np.hanning(n)
    Y = np.abs(np.fft.rfft((y - y.mean()) * win)) * 2 / win.sum()
    f = np.fft.rfftfreq(n, dt)
    # fundamental: strongest bin 5..1000 Hz, parabolic refinement
    band = np.where((f >= 5) & (f <= 1000))[0]
    f0 = float("nan")
    if band.size > 2:
        k = band[np.argmax(Y[band])]
        if 0 < k < Y.size - 1:
            a, b, c = np.log(Y[k - 1:k + 2] + 1e-20)
            d = 0.5 * (a - c) / (a - 2 * b + c) if (a - 2 * b + c) != 0 else 0.0
            f0 = float((k + d) * (f[1] - f[0]))
    keep = f <= fft_max_hz
    return dict(rms=rms, max=ymax, min=ymin, pp=ymax - ymin,
                crest=peak / rms if rms else float("nan"), mean=float(y.mean()),
                f0=f0, f=f[keep], Y=Y[keep])


# ----------------------------------------------------------------- worker
class Worker(QtCore.QObject):
    """Scope acquisition thread.
    live mode : continuous single shots (each frame = new acquisition).
    auto mode : idle until power_on(); then wait `delay_ms`, take ONE acquisition and emit it.
                power_off() before the acquisition is complete cancels it (aborted signal).
                The record is already in scope memory once triggered, so a power-off during the
                transfer does not cancel."""
    frame = QtCore.Signal(object)
    status = QtCore.Signal(str)
    state = QtCore.Signal(str)              # auto-mode progress text
    aborted = QtCore.Signal(object)         # auto mode: dict(t_on_wall=..., reason=...)
    finished = QtCore.Signal()

    def __init__(self, ip, ch, target_pts, fft_max, auto=False, delay_ms=300, trig_wait_ms=1000):
        super().__init__()
        self.ip, self.ch = ip, ch
        self.target_pts, self.fft_max = target_pts, fft_max
        self.auto, self.delay_ms, self.trig_wait_ms = auto, delay_ms, trig_wait_ms
        self._run = True
        # power cycle bookkeeping (written from the GUI thread, read here; plain attrs are fine)
        self._cycle = 0                     # incremented on each power-on
        self._cycle_t = 0.0                 # perf_counter of power-on detection
        self._cycle_wall = None             # datetime of power-on detection
        self._off = True

    def stop(self):
        self._run = False

    def power_on(self, t_detect):
        self._cycle_t = t_detect
        self._cycle_wall = datetime.now() - timedelta(seconds=time.perf_counter() - t_detect)
        self._off = False
        self._cycle += 1                    # last: the worker picks the cycle up by this counter

    def power_off(self):
        self._off = True

    # ---- helpers
    def _set_sparsing(self, sc, msize):
        if self._cur_target != self.target_pts:
            self._cur_target = self.target_pts
            sp = 1 if self._cur_target <= 0 else max(1, int(round(msize / self._cur_target)))
            sc.set_transfer(sparsing=sp)

    def _read(self, sc, vdiv, ofs, triggered, t_start, t_acq):
        t, y, info = sc.get_waveform(self.ch)
        t_rd = time.perf_counter()
        res = analyze(t, y, info["dt"], self.fft_max)
        clip = 4 * vdiv * 0.98
        res.update(t=t, y=y, info=info, triggered=triggered,
                   clipped=bool((y - (-ofs)).max() > clip or (y - (-ofs)).min() < -clip),
                   acq_ms=(t_acq - t_start) * 1e3, xfer_ms=(t_rd - t_acq) * 1e3,
                   vdiv=vdiv, sparsing=sc.sparsing)
        return res

    def _loop_live(self, sc, vdiv, ofs, msize):
        while self._run:
            self._set_sparsing(sc, msize)
            t_start = time.perf_counter()
            sc.query("INR?")                          # clear status register
            sc.query("ARM;WAIT 1;*OPC?")             # single shot, wait <= 1 s
            triggered = bool(int(sc.query("INR?")) & 1)
            if not triggered:                         # no trigger -> force one
                sc.query("FORCE_TRIGGER;WAIT 1;*OPC?")
            t_acq = time.perf_counter()
            self.frame.emit(self._read(sc, vdiv, ofs, triggered, t_start, t_acq))

    def _loop_auto(self, sc, vdiv, ofs, msize):
        handled = self._cycle               # ignore a power-on that happened before start
        self.state.emit("전원 투입 대기")
        while self._run:
            if self._cycle == handled:
                time.sleep(0.01)
                continue
            handled = cyc = self._cycle
            t_on, wall = self._cycle_t, self._cycle_wall

            def cancelled():
                return not self._run or self._off or self._cycle != cyc

            def abort(reason):
                self.aborted.emit(dict(t_on_wall=wall, reason=reason))
                self.state.emit(f"중단: {reason} → 전원 투입 대기")

            # 1) settle delay after power-on
            self.state.emit(f"전원 투입 → {self.delay_ms} ms 대기")
            t_arm = t_on + self.delay_ms / 1e3
            while time.perf_counter() < t_arm:
                if cancelled():
                    break
                time.sleep(0.005)
            if cancelled():
                if self._run:
                    abort("지연 시간 중 전원 차단")
                continue
            # 2) one single-shot acquisition, polled so a power-off can cancel it
            self.state.emit("수집 중")
            self._set_sparsing(sc, msize)
            t_start = time.perf_counter()
            sc.query("INR?")                          # clear status register
            sc.write("ARM")
            triggered = False
            deadline = t_start + self.trig_wait_ms / 1e3
            while True:
                if int(sc.query("INR?")) & 1:
                    triggered = True
                    break
                if cancelled():
                    break
                if time.perf_counter() > deadline:    # no trigger while powered -> force one
                    sc.query("FORCE_TRIGGER;WAIT 1;*OPC?")
                    break
                time.sleep(0.01)
            if not triggered and cancelled():
                sc.write("STOP")
                if self._run:
                    abort("수집 완료 전 전원 차단")
                continue
            t_acq = time.perf_counter()
            # 3) transfer (record is in scope memory; power state no longer matters)
            res = self._read(sc, vdiv, ofs, triggered, t_start, t_acq)
            res.update(auto=True, t_on_wall=wall, acq_wall=datetime.now(),
                       on_to_acq_ms=(t_acq - t_on) * 1e3)
            self.frame.emit(res)
            self.state.emit("수집 완료 → 전원 투입 대기")

    @QtCore.Slot()
    def run(self):
        sc = None
        prev_mode = None
        self._cur_target = None
        try:
            sc = LeCroyScope(self.ip)
            prev_mode = sc.query("TRIG_MODE?")
            vdiv = float(sc.query(f"{self.ch}:VOLT_DIV?"))
            ofs = float(sc.query(f"{self.ch}:OFFSET?"))
            msize = float(sc.query("MEMORY_SIZE?"))
            if self.auto:
                self._loop_auto(sc, vdiv, ofs, msize)
            else:
                self._loop_live(sc, vdiv, ofs, msize)
        except Exception as e:  # noqa: BLE001
            self.status.emit(f"오류: {e}")
        finally:
            if sc is not None:
                try:
                    if prev_mode:
                        sc.write(f"TRIG_MODE {prev_mode}")   # leave scope running as before
                    sc.set_transfer(0, 0, 0)
                except Exception:  # noqa: BLE001
                    pass
                sc.close()
            self.finished.emit()


# ----------------------------------------------------------------- GUI
class Main(QtWidgets.QMainWindow):
    def __init__(self, ip, ch, mb=(MB_HOST, MB_PORT, MB_ADDR), status_bar=None, plot_cls=pg.PlotWidget):
        """status_bar: given when embedded in app.py -> messages go there, and the side panel has no
        scroll area of its own (the page scrolls)."""
        super().__init__()
        self._status_bar = status_bar
        self.ip, self.ch = ip, ch
        self.mb = None              # ModbusLink; mb=None disables the press-server link
        self.thread = self.worker = None
        self.last = None
        self.n_frames, self.t_fps = 0, time.perf_counter()
        self.setWindowTitle(f"Motor current viewer - {ip} {ch}")
        self.resize(1400, 850)

        pg.setConfigOptions(antialias=False, background="w", foreground="k")
        self.p_wave = plot_cls(title="전류 파형")
        self.p_wave.showGrid(x=True, y=True, alpha=0.3)
        self.p_wave.setLabel("bottom", "time", "s")
        self.c_wave = self.p_wave.plot(pen=pg.mkPen("#1f77b4", width=1))
        self.c_wave.setDownsampling(auto=True, method="peak")   # keeps spikes visible
        self.c_wave.setClipToView(True)
        self.p_wave.getViewBox().setAutoVisible(y=True)          # Y auto-fits the visible time window

        self.p_fft = plot_cls(title="FFT (진폭 스펙트럼)")
        self.p_fft.showGrid(x=True, y=True, alpha=0.3)
        self.p_fft.setLabel("bottom", "frequency", "Hz")
        self.p_fft.setLogMode(y=True)
        self.c_fft = self.p_fft.plot(pen=pg.mkPen("#d62728", width=1))

        plots = QtWidgets.QSplitter(QtCore.Qt.Vertical)
        plots.addWidget(self.p_wave)
        plots.addWidget(self.p_fft)
        plots.setSizes([520, 330])

        # --- side panel
        side = QtWidgets.QWidget()
        side.setFixedWidth(330)
        lay = QtWidgets.QVBoxLayout(side)

        self.btn_run = QtWidgets.QPushButton("▶ 시작")
        self.btn_run.setMinimumHeight(40)
        self.btn_run.clicked.connect(self.toggle)
        lay.addWidget(self.btn_run)

        # --- auto inspection driven by the HMI via Modbus (1 = power on, 2 = power off)
        grp_auto = QtWidgets.QGroupBox("자동 검사 (Modbus 트리거)")
        fa = QtWidgets.QFormLayout(grp_auto)
        self.chk_auto = QtWidgets.QCheckBox("자동 모드 (1=전원투입→수집, 2=차단→중단)")
        self.chk_auto.setToolTip("체크 후 ▶ 시작: 전원 투입마다 파형 1개 수집·판정·저장.\n"
                                 "체크 해제 후 ▶ 시작: 기존 연속 수집(수동).")
        fa.addRow(self.chk_auto)
        self.sp_delay = QtWidgets.QSpinBox()
        self.sp_delay.setRange(0, 5000)
        self.sp_delay.setSingleStep(50)
        self.sp_delay.setValue(300)
        self.sp_delay.setSuffix(" ms")
        self.sp_delay.setToolTip("전원 투입 감지 후 수집 시작까지 (돌입전류·기동 구간 제외)")
        self.sp_delay.valueChanged.connect(self.params_changed)
        fa.addRow("투입 후 지연", self.sp_delay)
        self.sp_trigwait = QtWidgets.QSpinBox()
        self.sp_trigwait.setRange(50, 5000)
        self.sp_trigwait.setSingleStep(50)
        # 500 ms flagged real triggers as forced (2026-12-16: INR came late, record was triggered at t=0)
        self.sp_trigwait.setValue(1000)
        self.sp_trigwait.setSuffix(" ms")
        self.sp_trigwait.setToolTip("이 시간 안에 트리거가 안 걸리면 강제 트리거로 수집")
        self.sp_trigwait.valueChanged.connect(self.params_changed)
        fa.addRow("트리거 대기", self.sp_trigwait)
        self.lbl_auto = QtWidgets.QLabel("-")
        self.lbl_auto.setWordWrap(True)
        self.lbl_auto.setStyleSheet("font-weight: bold;")
        fa.addRow("상태", self.lbl_auto)
        self.lbl_count = QtWidgets.QLabel("-")
        fa.addRow("오늘", self.lbl_count)
        hb_res = QtWidgets.QHBoxLayout()
        self.chk_res = QtWidgets.QCheckBox("판정 결과 송신 →")
        self.chk_res.setChecked(True)
        self.sp_res_addr = QtWidgets.QSpinBox()
        self.sp_res_addr.setRange(2, 8)
        self.sp_res_addr.setValue(MB_RESULT_ADDR)
        self.sp_res_addr.setSuffix(" 번지")
        tip = (f"전원 투입 시 {RES_PENDING}(검사 중)으로 지우고, 판정 후\n"
               f"{RES_OK}=OK  {RES_NG}=NG  {RES_ABORT}=중단(수집 전 전원 차단)  {RES_NOJUDGE}=판정 없음(꺼짐/오류)")
        for wdg in (self.chk_res, self.sp_res_addr):
            wdg.setToolTip(tip)
        self.chk_res.toggled.connect(self.res_cfg_changed)
        self.sp_res_addr.valueChanged.connect(self.res_cfg_changed)
        hb_res.addWidget(self.chk_res)
        hb_res.addWidget(self.sp_res_addr)
        fa.addRow(hb_res)
        self.lbl_res = QtWidgets.QLabel("-")
        self.lbl_res.setToolTip(tip)
        fa.addRow("송신값", self.lbl_res)
        btn_data = QtWidgets.QPushButton("데이터 폴더 열기")
        btn_data.clicked.connect(self.open_data_dir)
        fa.addRow(btn_data)
        lay.addWidget(grp_auto)
        self.count = {"OK": 0, "NG": 0, "-": 0, "중단": 0}
        self.count_day = None
        self.seq = 0
        self._csv_pending = []
        self._res_addr = MB_RESULT_ADDR     # plain copies: read from the Modbus thread
        self._res_on = True

        # --- OK / NG judgement
        self.jcfg = None
        self.lbl_verdict = QtWidgets.QLabel("판정 대기")
        self.lbl_verdict.setAlignment(QtCore.Qt.AlignCenter)
        self.lbl_verdict.setMinimumHeight(56)
        self._set_verdict_style("#888")
        self.lbl_jdetail = QtWidgets.QLabel()
        self.lbl_jdetail.setTextFormat(QtCore.Qt.RichText)
        self.lbl_jdetail.setWordWrap(True)
        self.lbl_jdetail.setStyleSheet("font-family: Consolas, monospace; font-size: 12px;")
        self.chk_judge = QtWidgets.QCheckBox("OK/NG 판정 사용")
        self.chk_judge.toggled.connect(self.judge_toggled)
        btn_jreload = QtWidgets.QPushButton("기준 다시 읽기")
        btn_jreload.clicked.connect(self.reload_judge)
        btn_jopen = QtWidgets.QPushButton("기준 파일 열기")
        btn_jopen.clicked.connect(self.open_judge_file)
        grp_j = QtWidgets.QGroupBox("판정")
        gj = QtWidgets.QVBoxLayout(grp_j)
        gj.addWidget(self.lbl_verdict)
        gj.addWidget(self.lbl_jdetail)
        gj.addWidget(self.chk_judge)
        hb = QtWidgets.QHBoxLayout()
        hb.addWidget(btn_jreload)
        hb.addWidget(btn_jopen)
        gj.addLayout(hb)
        lay.addWidget(grp_j)
        if jd is None:
            grp_j.setEnabled(False)
            self.lbl_verdict.setText("판정 모듈 없음")

        form = QtWidgets.QFormLayout()
        self.cb_pts = QtWidgets.QComboBox()
        for label, v in [("50k", 50_000), ("100k", 100_000), ("250k", 250_000),
                         ("500k", 500_000), ("전체", 0)]:
            self.cb_pts.addItem(label, v)
        self.cb_pts.setCurrentIndex(2)
        self.cb_pts.currentIndexChanged.connect(self.params_changed)
        form.addRow("전송 포인트", self.cb_pts)

        self.sp_fft = QtWidgets.QSpinBox()
        self.sp_fft.setRange(100, 1_000_000)
        self.sp_fft.setSingleStep(1000)
        self.sp_fft.setValue(5000)
        self.sp_fft.setSuffix(" Hz")
        self.sp_fft.valueChanged.connect(self.params_changed)
        form.addRow("FFT 최대", self.sp_fft)

        self.sp_scale = QtWidgets.QDoubleSpinBox()
        self.sp_scale.setDecimals(4)
        self.sp_scale.setRange(0.0001, 100000)
        # BNC waveform output: 6.512 V mean measured while an ammeter read 1.30 A (2026-12-16)
        # -> 0.2 A/V (5 V/A)
        self.sp_scale.setValue(0.2)
        form.addRow("환산 (단위/V)", self.sp_scale)
        self.ed_unit = QtWidgets.QLineEdit("A")
        form.addRow("표시 단위", self.ed_unit)
        lay.addLayout(form)

        # --- waveform display window (time axis range, t=0 = trigger point)
        grp_x = QtWidgets.QGroupBox(f"{ch} 파형 표시 구간")
        fx = QtWidgets.QFormLayout(grp_x)
        self.cb_xwin = QtWidgets.QComboBox()
        self.cb_xwin.addItem("전체 (자동)", None)
        for ms in (0.5, 1, 2, 5, 10, 20, 50, 100):
            self.cb_xwin.addItem(f"±{ms:g} ms", (-ms, ms))
        self.cb_xwin.addItem("사용자 지정", "custom")
        self.cb_xwin.currentIndexChanged.connect(self.xwin_preset_changed)
        fx.addRow("프리셋", self.cb_xwin)
        self.sp_x0 = QtWidgets.QDoubleSpinBox()
        self.sp_x1 = QtWidgets.QDoubleSpinBox()
        for sp, v in ((self.sp_x0, -10.0), (self.sp_x1, 10.0)):
            sp.setDecimals(3)
            sp.setRange(-100_000, 100_000)
            sp.setSingleStep(1.0)
            sp.setSuffix(" ms")
            sp.setValue(v)
            sp.setKeyboardTracking(False)          # apply on Enter / focus-out, not per keystroke
            sp.valueChanged.connect(self.xwin_custom_changed)
        fx.addRow("시작", self.sp_x0)
        fx.addRow("끝", self.sp_x1)
        self.btn_xapply = QtWidgets.QPushButton("구간 다시 적용")
        self.btn_xapply.clicked.connect(self.apply_xwin)
        fx.addRow(self.btn_xapply)
        lay.addWidget(grp_x)
        self._load_xwin()                          # restore the last display window
        self.apply_xwin()                          # ... and put it on the plot now

        self.lbl = QtWidgets.QLabel()
        self.lbl.setTextFormat(QtCore.Qt.RichText)
        self.lbl.setStyleSheet("font-family: Consolas, monospace; font-size: 13px;")
        self.lbl.setAlignment(QtCore.Qt.AlignTop)
        box = QtWidgets.QGroupBox("측정값")
        QtWidgets.QVBoxLayout(box).addWidget(self.lbl)
        lay.addWidget(box, 1)

        self.btn_save = QtWidgets.QPushButton("현재 파형 저장")
        self.btn_save.clicked.connect(self.save_frame)
        lay.addWidget(self.btn_save)

        # --- press server Modbus register (shared with press.bat)
        grp_mb = QtWidgets.QGroupBox("프레스 서버 Modbus")
        fm = QtWidgets.QFormLayout(grp_mb)
        hb_srv = QtWidgets.QHBoxLayout()
        self.ed_mb_host = QtWidgets.QLineEdit(mb[0] if mb else MB_HOST)
        self.sp_mb_port = QtWidgets.QSpinBox()
        self.sp_mb_port.setRange(1, 65535)
        self.sp_mb_port.setValue(mb[1] if mb else MB_PORT)
        self.ed_mb_host.editingFinished.connect(self.mb_target_changed)
        self.sp_mb_port.editingFinished.connect(self.mb_target_changed)
        hb_srv.addWidget(self.ed_mb_host, 1)
        hb_srv.addWidget(self.sp_mb_port)
        fm.addRow("서버", hb_srv)
        self.sp_mb_addr = QtWidgets.QSpinBox()
        self.sp_mb_addr.setRange(0, 8)
        self.sp_mb_addr.setValue(mb[2] if mb else MB_ADDR)
        self.sp_mb_addr.setToolTip("0부터 세는 번지 (5번지 = 40006)\n"
                                   "0번지(초기값 7)·1번지(프레스 트리거)는 프레스 서버가 사용 중")
        self.sp_mb_addr.valueChanged.connect(self.mb_addr_changed)
        fm.addRow("번지", self.sp_mb_addr)
        self.lbl_mb = QtWidgets.QLabel("-")
        self.lbl_mb.setAlignment(QtCore.Qt.AlignCenter)
        self.lbl_mb.setStyleSheet("font-size: 22px; font-weight: bold;")
        fm.addRow("현재값", self.lbl_mb)
        hb_w = QtWidgets.QHBoxLayout()
        self.btn_mb = []
        for v in (0, 1, 2):
            b = QtWidgets.QPushButton(f"{v} 쓰기")
            b.clicked.connect(lambda _=False, v=v: self.mb_write(v))
            hb_w.addWidget(b)
            self.btn_mb.append(b)
        fm.addRow(hb_w)
        lay.addWidget(grp_mb)
        if ModbusTcpClient is None or mb is None:
            grp_mb.setEnabled(False)
            self.lbl_mb.setText("pymodbus 없음" if ModbusTcpClient is None else "사용 안 함")
        else:
            self.mb = ModbusLink(*mb)
            self.mb.value.connect(self.on_mb_value)
            self.mb.status.connect(self.statusBar().showMessage)
            # direct: runs in the Modbus thread -> power edge reaches the worker without GUI latency
            self.mb.edge.connect(self.on_mb_edge, QtCore.Qt.DirectConnection)
            self.mb.written.connect(self.on_mb_written)

        grp = QtWidgets.QGroupBox("스코프 설정")
        gl = QtWidgets.QVBoxLayout(grp)
        self.btn_apply = QtWidgets.QPushButton("검사 설정 적용 (DC, 1.5 V/div, 10 ms/div)")
        self.btn_apply.setToolTip("C4 DC 결합 + 트리거 AC 결합, 오프셋 자동 중앙 맞춤.\n"
                                  "모터를 돌리는 상태에서 누를 것.")
        self.btn_apply.clicked.connect(lambda: self.scope_op("apply"))
        self.btn_restore = QtWidgets.QPushButton("원래(최초) 설정 복구")
        self.btn_restore.clicked.connect(lambda: self.scope_op("restore"))
        gl.addWidget(self.btn_apply)
        gl.addWidget(self.btn_restore)
        lay.addWidget(grp)

        central = QtWidgets.QSplitter()
        if status_bar is None:
            central.addWidget(plots)
        else:                                          # fixed heights, blank space below
            plots.setFixedHeight(WAVE_H + FFT_H + plots.handleWidth())
            plots.setSizes([WAVE_H, FFT_H])
            left = QtWidgets.QWidget()
            left_lay = QtWidgets.QVBoxLayout(left)
            left_lay.setContentsMargins(0, 0, 0, 0)
            left_lay.addWidget(plots)
            left_lay.addStretch(1)
            central.addWidget(left)
        if status_bar is None:
            side_scroll = QtWidgets.QScrollArea()      # side panel scrolls on small screens
            side_scroll.setWidget(side)
            side_scroll.setWidgetResizable(True)
            side_scroll.setFixedWidth(350)
            side_scroll.setHorizontalScrollBarPolicy(QtCore.Qt.ScrollBarAlwaysOff)
            central.addWidget(side_scroll)
        else:
            central.addWidget(side)
        central.setStretchFactor(0, 1)
        # scrolling the side panel over a spin box / combo box must not change its value
        # (2026-12-17: the Modbus address went 5 -> 7 that way and power-on was missed)
        self._wheel_guard = WheelGuard(self)
        for wdg in side.findChildren(QtWidgets.QAbstractSpinBox) + side.findChildren(QtWidgets.QComboBox):
            wdg.setFocusPolicy(QtCore.Qt.StrongFocus)          # no focus by wheel
            wdg.installEventFilter(self._wheel_guard)
        self.setCentralWidget(central)
        self.statusBar().showMessage("정지됨")
        if jd is not None:
            self.reload_judge()

    def statusBar(self):
        return self._status_bar or super().statusBar()

    # ---- OK / NG judgement
    def _set_verdict_style(self, color):
        self.lbl_verdict.setStyleSheet(
            f"background:{color}; color:white; font-size:26px; font-weight:bold; border-radius:6px;")

    def reload_judge(self):
        try:
            self.jcfg = jd.load_config()
        except Exception as e:  # noqa: BLE001
            self.jcfg = None
            if isinstance(e, ValueError) and hasattr(e, "lineno"):     # json.JSONDecodeError
                msg = (f"{e.lineno}번째 줄 {e.colno}번째 칸 근처 문법 오류<br>"
                       f"(쉼표·따옴표·괄호 확인, 마지막 항목 뒤에는 쉼표 없음)<br>{e.msg}")
            else:
                msg = str(e)
            self.statusBar().showMessage(f"판정 기준 파일 오류: {msg.replace('<br>', ' ')}")
            self.lbl_verdict.setText("기준 파일 오류")
            self._set_verdict_style("#888")
            self.lbl_jdetail.setText(f"<span style='color:red'>{jd.CONFIG_PATH.name}: {msg}</span>")
            return
        self.chk_judge.blockSignals(True)
        self.chk_judge.setChecked(bool(self.jcfg.get("enabled", True)))
        self.chk_judge.blockSignals(False)
        self.statusBar().showMessage(f"판정 기준 읽음: {jd.CONFIG_PATH.name}")
        self.lbl_verdict.setText("판정 대기")                 # clear any previous error
        self._set_verdict_style("#888")
        self.lbl_jdetail.setText("")
        self.judge_toggled()

    def open_judge_file(self):
        if self.jcfg is None and not jd.CONFIG_PATH.exists():
            jd.load_config()
        QtCore.QProcess.startDetached("notepad.exe", [str(jd.CONFIG_PATH)])

    def judge_toggled(self):
        if not self.chk_judge.isChecked():
            self.lbl_verdict.setText("판정 꺼짐")
            self._set_verdict_style("#888")
            self.lbl_jdetail.setText("")
        elif self.last is not None:
            self.update_judge(self.last)

    def update_judge(self, r):
        r.pop("judge", None)
        if jd is None or self.jcfg is None or not self.chk_judge.isChecked():
            return
        k = self.sp_scale.value()
        try:
            res = jd.judge(r["t"], r["y"] * k, r["info"]["dt"], self.jcfg, clipped=r["clipped"],
                           triggered=r["triggered"], unit=self.ed_unit.text())
        except Exception as e:  # noqa: BLE001
            self.lbl_verdict.setText("판정 오류")
            self._set_verdict_style("#888")
            self.lbl_jdetail.setText(str(e))
            return
        r["judge"] = res
        text, color = {"OK": ("[OK] 양품", "#1a9c3a"),
                       "NG": ("[NG] 불량", "#d62728")}[res["verdict"]]
        self.lbl_verdict.setText(text)
        self._set_verdict_style(color)
        mark = {"ok": ("✓", "green"), "ng": ("✗", "red"), "ref": ("·", "#888"), "na": ("-", "#888")}
        lines = []
        for lab, val, lim, st in res["rows"]:
            m, c = mark[st]
            lines.append(f"<span style='color:{c}'>{m} {lab}: <b>{val}</b> ({lim})</span>")
        if res["reasons"]:
            lines.append("<br><b>" + "<br>".join(res["reasons"]) + "</b>")
        self.lbl_jdetail.setText("<br>".join(lines))

    # ---- press server Modbus register
    def on_mb_value(self, v):
        self.lbl_mb.setText("연결 안 됨" if v is None else str(v))
        self.lbl_mb.setStyleSheet("font-size: 22px; font-weight: bold; color: %s;"
                                  % ("#d62728" if v is None else "#1f77b4"))

    def mb_write(self, v):
        if self.mb:
            self.mb.write(v)

    def on_mb_edge(self, old, new, t):
        """Modbus thread (DirectConnection): only flag the worker, never touch widgets here."""
        w = self.worker
        if w is None or not w.auto:
            return
        if new == MB_POWER_ON:
            w.power_on(t)
            if self._res_on:
                self.mb.write(RES_PENDING, self._res_addr)    # result of this cycle not known yet
        elif new == MB_POWER_OFF:
            w.power_off()

    def res_cfg_changed(self):
        a = self.sp_res_addr.value()
        if a == self.sp_mb_addr.value():
            self.statusBar().showMessage(f"결과 번지({a})가 감시 번지와 같습니다 - 송신 꺼짐")
            self.chk_res.setChecked(False)
        self._res_addr, self._res_on = a, self.chk_res.isChecked()

    def send_result(self, verdict):
        if self.mb is None or not self._res_on:
            return
        self.mb.write(RES_CODE.get(verdict, RES_NOJUDGE), self._res_addr)

    def on_mb_written(self, addr, v):
        if addr == self._res_addr and self._res_on:
            name = {RES_PENDING: "검사 중", RES_OK: "OK", RES_NG: "NG",
                    RES_ABORT: "중단", RES_NOJUDGE: "판정 없음"}.get(v, "?")
            self.lbl_res.setText(f"{addr}번지 ← {v} ({name})  {datetime.now():%H:%M:%S}")
        else:
            self.statusBar().showMessage(f"Modbus {addr}번지 ← {v} 쓰기 완료")

    # ---- auto inspection logging: data/YYYY-MM-DD.csv (+ one .npz per waveform)
    @staticmethod
    def _csv_path(day):
        return DATA / f"{day}.csv"

    def _refresh_counts(self, day):
        if self.count_day == day:
            return
        self.count_day = day
        self.count = {"OK": 0, "NG": 0, "-": 0, "중단": 0}
        self.seq = 0
        p = self._csv_path(day)
        if p.exists():
            with open(p, encoding="utf-8-sig", newline="") as f:
                for row in csv.DictReader(f):
                    self.seq += 1
                    v = row.get("판정", "-")
                    self.count[v if v in self.count else "-"] += 1
        self._show_counts()

    def _show_counts(self):
        c = self.count
        self.lbl_count.setText(f"OK {c['OK']}  /  NG {c['NG']}  /  중단 {c['중단']}"
                               + (f"  /  판정없음 {c['-']}" if c["-"] else ""))

    def _append_csv(self, day, values):
        """Append one row; if the file is locked (opened in Excel) keep it and retry next time."""
        self._csv_pending.append((day, values))
        try:
            DATA.mkdir(exist_ok=True)
            while self._csv_pending:
                d, v = self._csv_pending[0]
                p = self._csv_path(d)
                new = not p.exists()
                with open(p, "a", encoding="utf-8-sig", newline="") as f:
                    wr = csv.writer(f)
                    if new:
                        wr.writerow(CSV_HEAD)
                    wr.writerow(v)
                self._csv_pending.pop(0)
            return True
        except OSError as e:
            self.statusBar().showMessage(
                f"CSV 기록 실패 (엑셀로 열려 있으면 닫으세요) - {len(self._csv_pending)}건 보류: {e}")
            return False

    def _log(self, when, t_on, verdict, r=None, fn="", note="", on_ms=""):
        day = when.strftime("%Y-%m-%d")
        self._refresh_counts(day)
        self.seq += 1
        k = self.sp_scale.value()
        u = self.ed_unit.text() or "V"
        if r is not None:
            meas = [f"{r['rms']*k:.5g}", f"{r['max']*k:.5g}", f"{r['min']*k:.5g}",
                    f"{r['pp']*k:.5g}", f"{r['mean']*k:.5g}", f"{r['crest']:.4g}", f"{r['f0']:.2f}",
                    u, "정상" if r["triggered"] else "강제", "예" if r["clipped"] else ""]
        else:
            meas = [""] * 10
        self._append_csv(day, [f"{self.seq:04d}", day, when.strftime("%H:%M:%S.%f")[:-3],
                               verdict, *meas, on_ms, fn, note])
        self.count[verdict if verdict in self.count else "-"] += 1
        self._show_counts()

    def auto_save(self, r):
        when = r["acq_wall"]
        verdict = r["judge"]["verdict"] if r.get("judge") else "-"
        folder = DATA / when.strftime("%Y-%m-%d")
        fn = folder / f"{self.ch}_{when.strftime('%Y%m%d_%H%M%S_%f')[:-3]}_{verdict}.npz"
        rel = str(fn.relative_to(DATA))
        note = "; ".join(r["judge"]["reasons"]) if r.get("judge") else "판정 꺼짐"
        try:
            folder.mkdir(parents=True, exist_ok=True)
            self._save_npz(r, fn)
        except OSError as e:                 # e.g. disk full: the inspection itself must go on
            rel, note = "", "; ".join(filter(None, [note, "파형 저장 실패"]))
            self.statusBar().showMessage(f"파형 저장 실패 (검사는 계속됨): {e}")
            try:
                fn.unlink(missing_ok=True)   # half-written file
            except OSError:
                pass
        self._log(when, r["t_on_wall"], verdict, r, fn=rel, note=note,
                  on_ms=f"{r['on_to_acq_ms']:.0f}")

    def on_aborted(self, d):
        self.send_result("중단")
        self._log(d["t_on_wall"] or datetime.now(), d["t_on_wall"], "중단", note=d["reason"])

    def on_auto_state(self, s):
        self.lbl_auto.setText(s)

    def open_data_dir(self):
        DATA.mkdir(exist_ok=True)
        QtCore.QProcess.startDetached("explorer.exe", [str(DATA)])

    def mb_addr_changed(self, a):
        if self.mb:
            self.mb.addr = a
            self.lbl_mb.setText("-")

    def mb_target_changed(self):
        if self.mb:
            self.mb.set_target(self.ed_mb_host.text().strip(), self.sp_mb_port.value())

    def mb_value(self):
        """Latest register value shown on screen (int) or None - for use by other code."""
        try:
            return int(self.lbl_mb.text())
        except ValueError:
            return None

    # ---- acquisition control
    def toggle(self):
        if self.thread:
            self.stop()
        else:
            self.start()

    def start(self):
        auto = self.chk_auto.isChecked()
        if auto and self.mb is None:
            self.statusBar().showMessage("자동 모드는 Modbus 연결이 필요합니다 (pymodbus / --no-modbus 확인)")
            return
        self.worker = Worker(self.ip, self.ch, self.cb_pts.currentData(), self.sp_fft.value(),
                             auto=auto, delay_ms=self.sp_delay.value(),
                             trig_wait_ms=self.sp_trigwait.value())
        self.thread = QtCore.QThread()
        self.worker.moveToThread(self.thread)
        self.thread.started.connect(self.worker.run)
        self.worker.frame.connect(self.on_frame)
        self.worker.status.connect(self.statusBar().showMessage)
        self.worker.state.connect(self.on_auto_state)
        self.worker.aborted.connect(self.on_aborted)
        # direct: a queued quit would wait for the GUI thread, which stop(wait=True) is blocking
        self.worker.finished.connect(self.thread.quit, QtCore.Qt.DirectConnection)
        self.thread.finished.connect(self.on_stopped)
        self.thread.start()
        self.btn_run.setText("■ 정지")
        self.btn_apply.setEnabled(False)
        self.btn_restore.setEnabled(False)
        self.chk_auto.setEnabled(False)
        if auto:
            self._refresh_counts(datetime.now().strftime("%Y-%m-%d"))
            self.statusBar().showMessage(
                f"자동 검사: Modbus {self.sp_mb_addr.value()}번지 감시 중 "
                f"({MB_POWER_ON}=전원투입 → 수집, {MB_POWER_OFF}=차단 → 중단)")
        else:
            self.lbl_auto.setText("수동(연속 수집)")
            self.statusBar().showMessage("수집 중...")

    def stop(self, wait=False):
        if self.worker:
            self.worker.stop()
        if wait and self.thread:
            self.thread.wait(5000)

    def on_stopped(self):
        self.thread = self.worker = None
        self.btn_run.setText("▶ 시작")
        self.btn_apply.setEnabled(True)
        self.btn_restore.setEnabled(True)
        self.chk_auto.setEnabled(True)
        self.lbl_auto.setText("정지됨")
        if not self.statusBar().currentMessage().startswith("오류"):
            self.statusBar().showMessage("정지됨")

    def params_changed(self):
        if self.worker:
            self.worker.target_pts = self.cb_pts.currentData()
            self.worker.fft_max = self.sp_fft.value()
            self.worker.delay_ms = self.sp_delay.value()
            self.worker.trig_wait_ms = self.sp_trigwait.value()

    # ---- waveform display window
    def xwin_preset_changed(self):
        d = self.cb_xwin.currentData()
        if isinstance(d, tuple):
            for sp, v in zip((self.sp_x0, self.sp_x1), d):
                sp.blockSignals(True)
                sp.setValue(v)
                sp.blockSignals(False)
        self.apply_xwin()

    def xwin_custom_changed(self):
        idx = self.cb_xwin.findData("custom")
        if self.cb_xwin.currentIndex() != idx:
            self.cb_xwin.blockSignals(True)
            self.cb_xwin.setCurrentIndex(idx)
            self.cb_xwin.blockSignals(False)
        self.apply_xwin()

    def _load_xwin(self):
        """Restore preset + start/end from UI_STATE (signals blocked: the plot applies it later)."""
        try:
            st = json.loads(UI_STATE.read_text(encoding="utf-8")).get("xwin", {})
            x0, x1 = float(st["x0"]), float(st["x1"])
            idx = self.cb_xwin.findText(st.get("preset", ""))
        except (OSError, ValueError, KeyError, TypeError, AttributeError):
            return                                           # no / bad file -> defaults
        for w, v in ((self.sp_x0, x0), (self.sp_x1, x1)):
            w.blockSignals(True)
            w.setValue(v)
            w.blockSignals(False)
        if idx >= 0:
            self.cb_xwin.blockSignals(True)
            self.cb_xwin.setCurrentIndex(idx)
            self.cb_xwin.blockSignals(False)

    def _save_xwin(self):
        try:
            st = json.loads(UI_STATE.read_text(encoding="utf-8")) if UI_STATE.exists() else {}
        except (OSError, ValueError):
            st = {}
        st["xwin"] = {"preset": self.cb_xwin.currentText(),
                      "x0": self.sp_x0.value(), "x1": self.sp_x1.value()}
        try:
            UI_STATE.parent.mkdir(exist_ok=True)
            UI_STATE.write_text(json.dumps(st, ensure_ascii=False, indent=2), encoding="utf-8")
        except OSError as e:
            self.statusBar().showMessage(f"표시 구간 저장 실패: {e}")

    def apply_xwin(self):
        self._save_xwin()
        vb = self.p_wave.getViewBox()
        if self.cb_xwin.currentData() is None:               # full record, auto range
            if self.last is not None:                        # rescale now to the whole record
                t = self.last["t"]
                vb.setXRange(t[0], t[-1], padding=0)
            vb.enableAutoRange(x=True, y=True)
            return
        x0, x1 = self.sp_x0.value(), self.sp_x1.value()
        if x1 <= x0:
            self.statusBar().showMessage("표시 구간 오류: 끝 시간이 시작 시간보다 커야 합니다")
            return
        vb.setXRange(x0 * 1e-3, x1 * 1e-3, padding=0)          # disables X auto-range
        vb.enableAutoRange(y=True)
        if self.last is not None:
            t = self.last["t"]
            if x0 * 1e-3 < t[0] or x1 * 1e-3 > t[-1]:
                self.statusBar().showMessage(
                    f"참고: 수집 구간은 {t[0]*1e3:.2f} ~ {t[-1]*1e3:.2f} ms 입니다 "
                    "(스코프 time/div 를 늘려야 전체가 보입니다)")

    # ---- display
    def on_frame(self, r):
        self.last = r
        self.update_judge(r)                 # judge + send to HMI before the (slow) plot redraw
        if r.get("auto"):
            self.send_result(r["judge"]["verdict"] if r.get("judge") else "-")
        k = self.sp_scale.value()
        u = self.ed_unit.text() or "V"
        self.c_wave.setData(r["t"], r["y"] * k)
        self.p_wave.setLabel("left", self.ch, u)
        self.c_fft.setData(r["f"][1:], np.maximum(r["Y"][1:] * k, 1e-9))
        self.p_fft.setLabel("left", "amplitude", u)
        if r.get("auto"):
            self.auto_save(r)

        self.n_frames += 1
        now = time.perf_counter()
        fps = self.n_frames / (now - self.t_fps)
        if now - self.t_fps > 5:
            self.n_frames, self.t_fps = 0, now
        info = r["info"]
        trig = "<span style='color:green'>트리거</span>" if r["triggered"] \
            else "<span style='color:#d60'>강제 트리거(신호 없음?)</span>"
        clip = "<br><b style='color:red'>⚠ 화면 범위 초과(클리핑) - V/div 키우기</b>" \
            if r["clipped"] else ""
        self.lbl.setText(
            f"RMS     : <b>{r['rms']*k:10.4f}</b> {u}<br>"
            f"최대    : {r['max']*k:10.4f} {u}<br>"
            f"최소    : {r['min']*k:10.4f} {u}<br>"
            f"P-P     : {r['pp']*k:10.4f} {u}<br>"
            f"평균    : {r['mean']*k:10.4f} {u}<br>"
            f"Crest   : {r['crest']:10.3f}<br>"
            f"기본주파수: <b>{r['f0']:8.2f}</b> Hz<br>"
            f"<br>포인트  : {info['n']:,} (1/{r['sparsing']})<br>"
            f"샘플링  : {info['fs']/1e6:.3f} MS/s<br>"
            f"구간    : {(r['t'][-1]-r['t'][0])*1e3:.1f} ms<br>"
            f"V/div   : {r['vdiv']} V<br>"
            f"수집/전송: {r['acq_ms']:.0f} / {r['xfer_ms']:.0f} ms<br>"
            f"갱신    : {fps:.1f} fps<br>{trig}{clip}")

    def _save_npz(self, r, fn):
        info = {k: v for k, v in r["info"].items()}
        if r.get("judge"):
            info["verdict"] = r["judge"]["verdict"]
            info["verdict_reasons"] = "; ".join(r["judge"]["reasons"])
        stamp = r.get("acq_wall") or datetime.now()
        info["acq_time"] = stamp.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]    # date/time in the file too
        if r.get("t_on_wall"):
            info["power_on_time"] = r["t_on_wall"].strftime("%Y-%m-%d %H:%M:%S.%f")[:-3]
            info["power_on_to_acq_ms"] = round(r["on_to_acq_ms"], 1)
        np.savez(fn, t=r["t"], y=r["y"], scale=self.sp_scale.value(), unit=self.ed_unit.text(), **info)

    def save_frame(self):
        if not self.last:
            return
        CAPT.mkdir(exist_ok=True)
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
        fn = CAPT / f"{self.ch}_{stamp}.npz"
        self._save_npz(self.last, fn)
        self.statusBar().showMessage(f"저장: {fn}")

    # ---- scope settings
    def scope_op(self, op):
        if op == "restore":
            if QtWidgets.QMessageBox.question(self, "확인", "스코프를 최초 설정으로 복구할까요?") \
                    != QtWidgets.QMessageBox.Yes:
                return
        QtWidgets.QApplication.setOverrideCursor(QtCore.Qt.WaitCursor)
        try:
            with LeCroyScope(self.ip) as sc:
                if op == "apply":
                    msg = "검사 설정 적용됨 (C4 DC 결합): " + ss.apply_inspection(sc)
                else:
                    ok = ss.restore(sc)
                    msg = "최초 설정 복구 완료(검증됨)" if ok else "복구 일부 실패 - 콘솔 확인"
            self.statusBar().showMessage(msg)
        except Exception as e:  # noqa: BLE001
            self.statusBar().showMessage(f"오류: {e}")
        finally:
            QtWidgets.QApplication.restoreOverrideCursor()

    def shutdown(self):
        self.stop(wait=True)
        if self.mb:
            self.mb.stop()

    def closeEvent(self, ev):
        self.shutdown()
        ev.accept()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--ip", default="192.168.1.51")
    ap.add_argument("--ch", default="C4")
    ap.add_argument("--autostart", action="store_true")
    ap.add_argument("--quit-after", type=float, default=0, help="test: close after N s")
    ap.add_argument("--mb-host", default=MB_HOST, help="press.bat Modbus server (other PC: 192.168.1.11)")
    ap.add_argument("--mb-port", type=int, default=MB_PORT)
    ap.add_argument("--mb-addr", type=int, default=MB_ADDR, choices=range(0, 9), metavar="0..8")
    ap.add_argument("--no-modbus", action="store_true", help="disable the press server link")
    ap.add_argument("--auto", action="store_true", help="start in auto inspection mode (implies --autostart)")
    ap.add_argument("--delay-ms", type=int, default=None, help="auto: wait after power-on before capture")
    ap.add_argument("--data-dir", default=None, help="auto inspection data folder (default: data)")
    a = ap.parse_args()
    if a.data_dir:
        DATA = Path(a.data_dir).resolve()
    app = QtWidgets.QApplication(sys.argv)
    w = Main(a.ip, a.ch, None if a.no_modbus else (a.mb_host, a.mb_port, a.mb_addr))
    w.show()
    if a.delay_ms is not None:
        w.sp_delay.setValue(a.delay_ms)
    if a.auto:
        w.chk_auto.setChecked(True)
        a.autostart = True
    if a.autostart:
        QtCore.QTimer.singleShot(200, w.start)
    if a.quit_after:
        def _finish():
            if w.last:
                r = w.last
                print(f"frames ok: rms={r['rms']:.4f} f0={r['f0']:.2f}Hz n={r['info']['n']} "
                      f"fs={r['info']['fs']/1e6:.3f}MS/s trig={r['triggered']} clip={r['clipped']} "
                      f"acq={r['acq_ms']:.0f}ms xfer={r['xfer_ms']:.0f}ms")
                w.grab().save(str(ROOT / "captures" / "viewer_screenshot.png"))
            print("status:", w.statusBar().currentMessage())
            print(f"modbus {w.sp_mb_addr.value()}번지:", w.lbl_mb.text())
            print("auto:", w.lbl_auto.text(), "|", w.lbl_count.text())
            w.close()
        QtCore.QTimer.singleShot(int(a.quit_after * 1000), _finish)
    sys.exit(app.exec())
