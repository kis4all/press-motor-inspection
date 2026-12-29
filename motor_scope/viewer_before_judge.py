"""Real-time motor current viewer for LeCroy WaveRunner HRO 64Zi (VICP).

    .venv\\Scripts\\python viewer.py [--ip 192.168.1.51] [--ch C4]

- Each frame: ARM single acquisition -> wait for trigger (force trigger after timeout) -> read.
  So every displayed frame is a NEW acquisition.
- Buttons: inspection settings / restore ORIGINAL settings / save frame.
"""
import argparse
import sys
import time
from datetime import datetime
from pathlib import Path

import numpy as np
import pyqtgraph as pg
from PySide6 import QtCore, QtWidgets

import scope_settings as ss
from lecroy_vicp import LeCroyScope

ROOT = Path(__file__).parent
CAPT = ROOT / "captures"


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
    frame = QtCore.Signal(object)
    status = QtCore.Signal(str)
    finished = QtCore.Signal()

    def __init__(self, ip, ch, target_pts, fft_max):
        super().__init__()
        self.ip, self.ch = ip, ch
        self.target_pts, self.fft_max = target_pts, fft_max
        self._run = True

    def stop(self):
        self._run = False

    @QtCore.Slot()
    def run(self):
        sc = None
        prev_mode = None
        try:
            sc = LeCroyScope(self.ip)
            prev_mode = sc.query("TRIG_MODE?")
            vdiv = float(sc.query(f"{self.ch}:VOLT_DIV?"))
            ofs = float(sc.query(f"{self.ch}:OFFSET?"))
            msize = float(sc.query("MEMORY_SIZE?"))
            cur_target = None
            while self._run:
                if cur_target != self.target_pts:
                    cur_target = self.target_pts
                    sp = 1 if cur_target <= 0 else max(1, int(round(msize / cur_target)))
                    sc.set_transfer(sparsing=sp)
                t_start = time.perf_counter()
                sc.query("INR?")                          # clear status register
                sc.query("ARM;WAIT 1;*OPC?")             # single shot, wait <= 1 s
                triggered = bool(int(sc.query("INR?")) & 1)
                if not triggered:                         # no trigger -> force one
                    sc.query("FORCE_TRIGGER;WAIT 1;*OPC?")
                t_acq = time.perf_counter()
                t, y, info = sc.get_waveform(self.ch)
                t_rd = time.perf_counter()
                res = analyze(t, y, info["dt"], self.fft_max)
                clip = 4 * vdiv * 0.98
                res.update(t=t, y=y, info=info, triggered=triggered,
                           clipped=bool((y - (-ofs)).max() > clip or (y - (-ofs)).min() < -clip),
                           acq_ms=(t_acq - t_start) * 1e3, xfer_ms=(t_rd - t_acq) * 1e3,
                           vdiv=vdiv, sparsing=sc.sparsing)
                self.frame.emit(res)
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
    def __init__(self, ip, ch):
        super().__init__()
        self.ip, self.ch = ip, ch
        self.thread = self.worker = None
        self.last = None
        self.n_frames, self.t_fps = 0, time.perf_counter()
        self.setWindowTitle(f"Motor current viewer - {ip} {ch}")
        self.resize(1400, 850)

        pg.setConfigOptions(antialias=False, background="w", foreground="k")
        self.p_wave = pg.PlotWidget(title=f"{ch} 파형")
        self.p_wave.showGrid(x=True, y=True, alpha=0.3)
        self.p_wave.setLabel("bottom", "time", "s")
        self.c_wave = self.p_wave.plot(pen=pg.mkPen("#1f77b4", width=1))
        self.c_wave.setDownsampling(auto=True, method="peak")   # keeps spikes visible
        self.c_wave.setClipToView(True)
        self.p_wave.getViewBox().setAutoVisible(y=True)          # Y auto-fits the visible time window

        self.p_fft = pg.PlotWidget(title="FFT (진폭 스펙트럼)")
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
        self.sp_scale.setValue(1.0)
        form.addRow("환산 (단위/V)", self.sp_scale)
        self.ed_unit = QtWidgets.QLineEdit("V")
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

        grp = QtWidgets.QGroupBox("스코프 설정")
        gl = QtWidgets.QVBoxLayout(grp)
        self.btn_apply = QtWidgets.QPushButton("검사 설정 적용 (1.5 V/div, 10 ms/div)")
        self.btn_apply.clicked.connect(lambda: self.scope_op("apply"))
        self.btn_restore = QtWidgets.QPushButton("원래(최초) 설정 복구")
        self.btn_restore.clicked.connect(lambda: self.scope_op("restore"))
        gl.addWidget(self.btn_apply)
        gl.addWidget(self.btn_restore)
        lay.addWidget(grp)

        central = QtWidgets.QSplitter()
        central.addWidget(plots)
        central.addWidget(side)
        central.setStretchFactor(0, 1)
        self.setCentralWidget(central)
        self.statusBar().showMessage("정지됨")

    # ---- acquisition control
    def toggle(self):
        if self.thread:
            self.stop()
        else:
            self.start()

    def start(self):
        self.worker = Worker(self.ip, self.ch, self.cb_pts.currentData(), self.sp_fft.value())
        self.thread = QtCore.QThread()
        self.worker.moveToThread(self.thread)
        self.thread.started.connect(self.worker.run)
        self.worker.frame.connect(self.on_frame)
        self.worker.status.connect(self.statusBar().showMessage)
        self.worker.finished.connect(self.thread.quit)
        self.thread.finished.connect(self.on_stopped)
        self.thread.start()
        self.btn_run.setText("■ 정지")
        self.btn_apply.setEnabled(False)
        self.btn_restore.setEnabled(False)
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
        if not self.statusBar().currentMessage().startswith("오류"):
            self.statusBar().showMessage("정지됨")

    def params_changed(self):
        if self.worker:
            self.worker.target_pts = self.cb_pts.currentData()
            self.worker.fft_max = self.sp_fft.value()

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

    def apply_xwin(self):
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
        k = self.sp_scale.value()
        u = self.ed_unit.text() or "V"
        self.c_wave.setData(r["t"], r["y"] * k)
        self.p_wave.setLabel("left", self.ch, u)
        self.c_fft.setData(r["f"][1:], np.maximum(r["Y"][1:] * k, 1e-9))
        self.p_fft.setLabel("left", "amplitude", u)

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

    def save_frame(self):
        if not self.last:
            return
        CAPT.mkdir(exist_ok=True)
        r = self.last
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S_%f")[:-3]
        fn = CAPT / f"{self.ch}_{stamp}.npz"
        info = {k: v for k, v in r["info"].items()}
        np.savez(fn, t=r["t"], y=r["y"], scale=self.sp_scale.value(), unit=self.ed_unit.text(), **info)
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
                    ss.apply_inspection(sc)
                    msg = "검사 설정 적용됨"
                else:
                    ok = ss.restore(sc)
                    msg = "최초 설정 복구 완료(검증됨)" if ok else "복구 일부 실패 - 콘솔 확인"
            self.statusBar().showMessage(msg)
        except Exception as e:  # noqa: BLE001
            self.statusBar().showMessage(f"오류: {e}")
        finally:
            QtWidgets.QApplication.restoreOverrideCursor()

    def closeEvent(self, ev):
        self.stop(wait=True)
        ev.accept()


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--ip", default="192.168.1.51")
    ap.add_argument("--ch", default="C4")
    ap.add_argument("--autostart", action="store_true")
    ap.add_argument("--quit-after", type=float, default=0, help="test: close after N s")
    a = ap.parse_args()
    app = QtWidgets.QApplication(sys.argv)
    w = Main(a.ip, a.ch)
    w.show()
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
            w.close()
        QtCore.QTimer.singleShot(int(a.quit_after * 1000), _finish)
    sys.exit(app.exec())
