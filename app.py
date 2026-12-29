"""프레스 + 모터검사 통합 프로그램 (run.bat 으로 실행).

한 창을 위아래로 스크롤한다: 위 = 웜샤프트 압입력, 아래 = 모터 전류 파형 / FFT / 판정.
마우스 휠은 화면을 스크롤하고, 그래프 확대/축소는 Ctrl + 휠.
"""
import argparse
import ctypes
import logging
import logging.handlers
import socket
import sys
import threading
import time
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parent
sys.path[:0] = [str(ROOT / "press_server"), str(ROOT / "motor_scope")]

import pyqtgraph as pg                                       # noqa: E402
from PySide6 import QtCore, QtGui, QtWidgets                 # noqa: E402

import viewer                                                # noqa: E402
from press_core import LASER_PORT, MODBUS_PORT               # noqa: E402
from press_panel import PressPanel                           # noqa: E402
from wave_archive import DEST, WaveArchiver                  # noqa: E402

TITLE = "프레스 + 모터검사 통합 프로그램"
PRESS_HEIGHT = 420           # 압입력 영역 높이 (px)
log = logging.getLogger("app")


class PagePlot(pg.PlotWidget):
    """휠은 화면 스크롤로 넘기고, Ctrl + 휠일 때만 그래프를 확대/축소한다."""

    def wheelEvent(self, ev):
        if ev.modifiers() & QtCore.Qt.ControlModifier:
            super().wheelEvent(ev)
        else:
            p = self.parentWidget()
            while p is not None and not isinstance(p, QtWidgets.QScrollArea):
                p = p.parentWidget()
            if p is not None:
                QtWidgets.QApplication.sendEvent(p.verticalScrollBar(), ev)
            ev.accept()


class AlarmBar(QtWidgets.QFrame):
    """창 맨 아래에 고정되는 오류 창 (스크롤해도 보인다). 오류가 없으면 숨는다."""
    alarm = QtCore.Signal(str)           # 다른 스레드 -> 화면
    retry = QtCore.Signal()

    def __init__(self):
        super().__init__()
        self.setStyleSheet("AlarmBar { background: #d62728; }"
                           "QLabel { color: white; font-size: 16px; font-weight: bold; }")
        self.lbl = QtWidgets.QLabel()
        self.lbl.setWordWrap(True)
        self.btn = QtWidgets.QPushButton("다시 시도")
        self.btn.clicked.connect(self.retry)
        lay = QtWidgets.QHBoxLayout(self)
        lay.addWidget(self.lbl, 1)
        lay.addWidget(self.btn)
        self.hide()
        self.alarm.connect(self.show_alarm)

    def show_alarm(self, msg):
        self.lbl.setText(f"⚠ {msg}\n발생: {datetime.now():%Y-%m-%d %H:%M:%S}" if msg else "")
        self.setVisible(bool(msg))


class MainWindow(QtWidgets.QMainWindow):
    def __init__(self, a):
        super().__init__()
        self.setWindowTitle(TITLE)
        self.setWindowIcon(QtGui.QIcon(str(ROOT / "ddmvs-scope-sine.ico")))
        self.resize(1200, 850)

        self.press = PressPanel(a.press_data, PagePlot)
        self.press.event_msg.connect(lambda m: self.statusBar().showMessage(f"[프레스] {m}"))
        self.press.setFixedHeight(PRESS_HEIGHT)
        self.press.core.start()                              # 모터 쪽이 접속할 Modbus 서버를 먼저 연다
        if not wait_port(MODBUS_PORT, 5):
            log.error("Modbus 서버가 5초 안에 열리지 않음")

        self.motor = viewer.Main(a.ip, a.ch, status_bar=self.statusBar(), plot_cls=PagePlot)
        self.motor.setWindowFlags(QtCore.Qt.Widget)          # 별도 창이 아니라 이 화면의 일부
        self.motor.chk_auto.setChecked(True)                 # 기본은 자동 모드 (▶ 시작을 눌러야 검사 시작)

        page = QtWidgets.QWidget()
        lay = QtWidgets.QVBoxLayout(page)
        lay.addWidget(self.press)
        lay.addWidget(self.motor, 1)
        self.scroll = QtWidgets.QScrollArea()
        self.scroll.setWidget(page)
        self.scroll.setWidgetResizable(True)

        self.alarm = AlarmBar()
        body = QtWidgets.QWidget()
        blay = QtWidgets.QVBoxLayout(body)
        blay.setContentsMargins(0, 0, 0, 0)
        blay.setSpacing(0)
        blay.addWidget(self.scroll, 1)
        blay.addWidget(self.alarm)
        self.setCentralWidget(body)

        self.archiver = None
        if a.archive_dir:
            self.archiver = WaveArchiver(viewer.DATA, a.archive_dir, self.alarm.alarm.emit)
            self.alarm.retry.connect(self.archiver.check_now)
            self.archiver.start()

    def closeEvent(self, ev):
        if self.archiver:
            self.archiver.stop()
        self.motor.shutdown()
        self.press.core.stop()
        ev.accept()


def port_open(port):
    with socket.socket() as s:
        s.settimeout(0.3)
        return s.connect_ex(("127.0.0.1", port)) == 0


def wait_port(port, sec):
    end = time.monotonic() + sec
    while time.monotonic() < end:
        if port_open(port):
            return True
        time.sleep(0.05)
    return False


def setup_logging():
    (ROOT / "logs").mkdir(exist_ok=True)
    h = logging.handlers.RotatingFileHandler(ROOT / "logs" / "app.log", maxBytes=1_000_000,
                                             backupCount=5, encoding="utf-8")
    logging.basicConfig(level=logging.INFO, handlers=[h],
                        format="%(asctime)s %(levelname)s %(name)s: %(message)s")
    # pythonw 는 콘솔이 없으므로 처리되지 않은 오류를 파일에 남긴다
    sys.excepthook = lambda *e: log.critical("처리되지 않은 오류", exc_info=e)
    threading.excepthook = lambda e: log.critical(
        "스레드 오류 (%s)", e.thread, exc_info=(e.exc_type, e.exc_value, e.exc_traceback))


def stabilize_comm():
    """다른 프로그램(GX Works2 등)이 바쁠 때 통신 응답이 늦어지지 않게 한다."""
    k = ctypes.windll.kernel32
    k.GetCurrentProcess.restype = ctypes.c_void_p
    k.SetPriorityClass.argtypes = [ctypes.c_void_p, ctypes.c_uint32]
    if not k.SetPriorityClass(k.GetCurrentProcess(), 0x80):      # HIGH_PRIORITY_CLASS
        log.warning("우선순위 설정 실패")
    ctypes.windll.winmm.timeBeginPeriod(1)
    sys.setswitchinterval(0.001)     # 화면/계산 중에도 통신 스레드가 빨리 차례를 받게 (기본 5 ms)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--ip", default="192.168.1.51", help="오실로스코프 IP")
    ap.add_argument("--ch", default="C4")
    ap.add_argument("--auto", action="store_true", help="▶ 시작을 누르지 않아도 모터 자동 검사를 바로 시작")
    ap.add_argument("--data-dir", type=Path, help="시험용: 두 프로그램의 데이터를 이 폴더에 저장")
    ap.add_argument("--archive-dir", help="지난 날짜의 파형을 옮길 폴더 (기본: wave_archive.py 의 DEST)")
    a = ap.parse_args()
    a.press_data = ROOT / "press_server" / "data"
    if a.data_dir:
        a.press_data = a.data_dir.resolve() / "press"
        viewer.DATA = a.data_dir.resolve() / "motor"
    elif a.archive_dir is None:          # 시험용 데이터는 공유 폴더로 옮기지 않는다
        a.archive_dir = DEST

    app = QtWidgets.QApplication(sys.argv)
    lock = QtCore.QLockFile(QtCore.QDir.temp().filePath("press_motor_inspection.lock"))
    lock.setStaleLockTime(0)
    busy = [p for p in (MODBUS_PORT, LASER_PORT) if port_open(p)]
    if busy or not lock.tryLock(100):
        QtWidgets.QMessageBox.warning(
            None, TITLE, "이 프로그램 또는 기존 프레스 프로그램이 이미 실행 중입니다."
            + (f"\n사용 중인 포트: {', '.join(map(str, busy))}" if busy else "")
            + "\n먼저 종료한 뒤 다시 실행하세요.")
        return 1
    stabilize_comm()
    pg.setConfigOptions(antialias=False, background="w", foreground="k")
    w = MainWindow(a)
    w.showMaximized()
    if a.auto:
        QtCore.QTimer.singleShot(200, w.motor.start)
    log.info("시작")
    code = app.exec()
    log.info("종료")
    return code


if __name__ == "__main__":
    setup_logging()
    try:
        sys.exit(main())
    except Exception as e:  # noqa: BLE001
        log.exception("시작 실패")
        ctypes.windll.user32.MessageBoxW(None, f"{type(e).__name__}: {e}\n\nlogs\\app.log 확인", TITLE, 0x10)
        sys.exit(1)
