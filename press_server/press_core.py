"""웜샤프트 압입력 측정 통신부 (화면 없음). press_laser_server_v2.py 의 통신 규격을 그대로 따른다.

- Modbus TCP 서버 (5020): 1번지가 0 -> 1 이 되면 인디케이터를 읽고, 1번지는 바로 0 으로 되돌린다.
- 시리얼 (COM3, 38400): 인디케이터에 중량 요청 후 응답 수신.
- 레이저 TCP 서버 (1000): "TCP:Give me string" 요청에 마지막 측정값으로 응답.
- 측정 기록: <data>/YYYY-MM-DD.xlsx
"""
import logging
import os
import queue
import socket
import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path

import openpyxl
import serial
from openpyxl.styles import Alignment, Border, Font, PatternFill, Side
from pymodbus.datastore import ModbusSequentialDataBlock, ModbusServerContext, ModbusSlaveContext
from pymodbus.device import ModbusDeviceIdentification
from pymodbus.server import StartTcpServer

log = logging.getLogger("press")

UPPER_LIMIT, LOWER_LIMIT = 240, 120      # kg, 시작할 때의 값
MODBUS_PORT = 5020
LASER_PORT = 1000
SERIAL_PORT, BAUDRATE = "COM3", 38400
SEND_DATA = bytes.fromhex("02 30 31 52 43 57 54 03")
REQUEST_STR = "TCP:Give me string"
LASER_DEFAULT = "190"                    # 측정값이 없거나 상한/하한을 벗어날 때 레이저에 보내는 값


@dataclass
class Record:
    seq: int
    when: datetime
    text: str        # 인디케이터 표시값 (예: "135kg"), 응답이 없으면 ""
    kg: float
    status: str      # "OK" / "NG"


class ExcelLog:
    """날짜별 엑셀 기록. 저장은 전용 스레드에서 하고, 파일이 엑셀로 열려 있으면 닫힐 때까지 보관한다."""
    HEAD = ["순번", "날짜", "시간", "측정값(kg)", "상태"]
    RETRY_S = 2.0

    def __init__(self, folder, on_event):
        self.folder, self.on_event = Path(folder), on_event
        self._q = queue.Queue()
        self._stop = threading.Event()
        self._path = {}                          # 날짜 -> 실제 파일 (손상 시 다른 이름)
        self._seq_day, self._seq = None, 0
        self._thin = Border(*(Side(style="thin"),) * 4)
        self._th = threading.Thread(target=self._loop, name="excel", daemon=True)
        self._th.start()

    def next_seq(self, when):
        """그 날짜의 다음 순번 (이미 저장된 행에 이어서). 시리얼 스레드에서만 부른다."""
        day = when.strftime("%Y-%m-%d")
        if day != self._seq_day:
            self._seq_day, self._seq = day, 0
            p = self.folder / f"{day}.xlsx"
            try:
                if p.exists():
                    self._seq = openpyxl.load_workbook(p).active.max_row - 1
            except Exception as e:  # noqa: BLE001
                log.warning("순번 확인 실패 %s: %s", p, e)
        self._seq += 1
        return self._seq

    def add(self, rec):
        self._q.put(rec)

    def stop(self):
        self._stop.set()
        self._th.join(5)

    # ---- 저장 스레드
    def _open(self, day):
        p = self._path.setdefault(day, self.folder / f"{day}.xlsx")
        if p.exists():
            try:
                return openpyxl.load_workbook(p), p
            except OSError:
                raise                            # 잠김: 다시 시도
            except Exception as e:  # noqa: BLE001  손상된 파일은 건드리지 않고 새 파일에 기록
                p = self._path[day] = self.folder / f"{day}_{datetime.now():%H%M%S}.xlsx"
                self.on_event(f"엑셀 파일 손상 → {p.name}에 기록 ({e})")
        wb = openpyxl.Workbook()
        ws = wb.active
        ws.title = "Pressure Data"
        ws.append(self.HEAD)
        for c in ws[1]:
            c.font = Font(bold=True, color="FFFFFF")
            c.fill = PatternFill("solid", start_color="4F81BD", end_color="4F81BD")
            c.border = self._thin
            c.alignment = Alignment(horizontal="center")
        for col, w in zip("ABCDE", (8, 12, 12, 15, 10)):
            ws.column_dimensions[col].width = w
        return wb, p

    def _append(self, ws, rec):
        text = rec.text
        ws.append([f"{rec.seq:03d}", rec.when.strftime("%Y-%m-%d"), rec.when.strftime("%H:%M:%S"),
                   float(text) if text.replace(".", "", 1).isdigit() else text, rec.status])
        row = ws[ws.max_row]
        for c in row:
            c.border = self._thin
        color = "FF0000" if rec.status == "NG" else "00FF00"
        row[4].fill = PatternFill("solid", start_color=color, end_color=color)
        row[4].font = Font(bold=True)
        row[4].alignment = Alignment(horizontal="center")

    @staticmethod
    def _save(wb, path):
        """임시 파일에 쓴 뒤 교체: 저장 도중 전원이 꺼져도 기존 파일이 남는다."""
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".tmp")
        wb.save(tmp)
        os.replace(tmp, path)

    def _loop(self):
        pending, wb, path, day, dirty = deque(), None, None, None, False
        retry_at, failed = 0.0, False
        while True:
            stopping = self._stop.is_set()
            try:
                pending.append(self._q.get(timeout=0.05 if stopping else 0.3))
                while True:
                    pending.append(self._q.get_nowait())
            except queue.Empty:
                pass
            if (pending or dirty) and (stopping or time.monotonic() >= retry_at):
                try:
                    while pending:
                        d = pending[0].when.strftime("%Y-%m-%d")
                        if d != day:
                            if dirty:
                                self._save(wb, path)
                                dirty = False
                            wb, path = self._open(d)
                            day = d
                        self._append(wb.active, pending[0])
                        pending.popleft()
                        dirty = True
                    self._save(wb, path)
                    dirty = False
                    if failed:
                        self.on_event("엑셀 저장 재개됨")
                    failed = False
                except Exception as e:  # noqa: BLE001
                    retry_at = time.monotonic() + self.RETRY_S
                    if not failed:
                        self.on_event(f"엑셀 저장 실패, 보관 후 재시도 (엑셀로 열려 있으면 닫으세요): {e}")
                    failed = True
            if stopping:
                if pending or dirty:
                    log.error("종료 시 엑셀에 저장하지 못한 기록이 있음 (대기 %d건)", len(pending))
                return


class PressCore:
    """on_record(Record), on_event(str) 는 통신 스레드에서 불린다 (화면은 Qt 시그널로 받을 것)."""

    def __init__(self, data_dir, on_record, on_event, serial_port=SERIAL_PORT):
        self.on_record, self._on_event = on_record, on_event
        self.serial_port = serial_port
        self.upper, self.lower = UPPER_LIMIT, LOWER_LIMIT
        self.running = False
        self._last = None                        # 마지막 측정값 문자열 (레이저 응답용)
        self._last_lock = threading.Lock()
        self._ser = None
        self._requests = queue.Queue()
        self.excel = ExcelLog(data_dir, self.event)
        self.store = ModbusSlaveContext(di=None, co=None, ir=None,
                                        hr=ModbusSequentialDataBlock(0, [0] * 10))
        self.store.setValues(3, 0, [7])

    def event(self, msg):
        log.info(msg)
        self._on_event(msg)

    def start(self):
        self.running = True
        for f in (self._modbus_server, self._monitor, self._serial_worker, self._laser_server):
            threading.Thread(target=f, name=f.__name__, daemon=True).start()

    def stop(self):
        self.running = False
        self.excel.stop()

    # ---- Modbus
    def _modbus_server(self):
        ident = ModbusDeviceIdentification()
        ident.VendorName = "Custom"
        ident.ProductCode = "WORM"
        ident.ProductName = "Wormshaft Monitor"
        ident.ModelName = "ModbusServer"
        ident.MajorMinorRevision = "1.0"
        try:
            StartTcpServer(ModbusServerContext(slaves=self.store, single=True), identity=ident,
                           address=("0.0.0.0", MODBUS_PORT))
        except Exception as e:  # noqa: BLE001
            self.event(f"Modbus 서버 오류 (포트 {MODBUS_PORT}): {e}")

    def _monitor(self):
        """1번지 0 -> 1: 측정 요청."""
        while self.running:
            try:
                if self.store.getValues(3, 1, count=1)[0] == 1:
                    self.store.setValues(3, 1, [0])      # 먼저 내려서 다음 트리거를 놓치지 않는다
                    self._requests.put(True)
                time.sleep(0.1)
            except Exception as e:  # noqa: BLE001
                self.event(f"Modbus 감시 오류: {e}")
                time.sleep(1)

    # ---- 인디케이터 (포트는 계속 열어 두고, 오류가 났을 때만 다시 연다)
    def _close_serial(self):
        try:
            if self._ser is not None:
                self._ser.close()
        except Exception:  # noqa: BLE001
            pass
        self._ser = None

    def _transaction(self):
        for attempt in range(2):
            try:
                if self._ser is None or not self._ser.is_open:
                    self._ser = serial.Serial(self.serial_port, BAUDRATE, timeout=1, write_timeout=1)
                self._ser.reset_input_buffer()
                self._ser.write(SEND_DATA)
                # 응답 앞에 송신 명령 에코(02 ... 03)가 먼저 온다. read_until(ETX) 를 쓰면 에코에서
                # 끊겨 측정값을 못 받으므로 timeout(1초) 동안 전부 받는다.
                data = self._ser.read(100)
                if data:
                    return data
                self.event(f"인디케이터 응답 없음 ({self.serial_port})")
            except Exception as e:  # noqa: BLE001
                self.event(f"시리얼 통신 오류({attempt + 1}회): {e}")
                self._close_serial()
            time.sleep(0.3)
        return b""

    def judge(self, text):
        """측정값 문자열 -> (0~300 kg, OK/NG). 숫자가 아니면 NG."""
        try:
            kg = max(0.0, min(300.0, float(text)))
        except ValueError:
            return 0.0, "NG"
        return kg, "OK" if self.lower <= kg <= self.upper else "NG"

    def _serial_worker(self):
        while self.running:
            try:
                self._requests.get(timeout=0.5)
            except queue.Empty:
                continue
            try:
                self.measure()
            except Exception as e:  # noqa: BLE001
                log.exception("측정 처리 오류")
                self.event(f"측정 처리 오류: {e}")
        self._close_serial()

    def measure(self):
        try:
            s = self._transaction().decode("ascii")
        except UnicodeDecodeError:
            s = "[Invalid Data]"
        with self._last_lock:
            self._last = s[24:27]
        kg, status = self.judge(s[24:27])
        now = datetime.now()
        rec = Record(self.excel.next_seq(now), now, s[24:29], kg, status)
        self.excel.add(rec)
        self.on_record(rec)

    # ---- 레이저
    def laser_value(self):
        with self._last_lock:
            value = self._last
        try:
            if self.lower <= int(float(value.strip())) <= self.upper:
                return value.strip()
        except (AttributeError, ValueError):
            pass
        return LASER_DEFAULT

    def _laser_server(self):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
                s.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                s.bind(("0.0.0.0", LASER_PORT))
                s.listen()
                while self.running:
                    conn, addr = s.accept()
                    threading.Thread(target=self._laser_client, args=(conn, addr), daemon=True).start()
        except Exception as e:  # noqa: BLE001
            self.event(f"레이저 서버 오류 (포트 {LASER_PORT}): {e}")

    def _laser_client(self, conn, addr):
        log.info("레이저 접속 %s", addr)
        buf = ""
        try:
            conn.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
            conn.setsockopt(socket.SOL_SOCKET, socket.SO_KEEPALIVE, 1)
            conn.ioctl(socket.SIO_KEEPALIVE_VALS, (1, 10000, 3000))     # 죽은 연결 감지
            while self.running:
                chunk = conn.recv(1024)
                if not chunk:
                    break
                buf += chunk.decode("utf-8", errors="ignore")
                # 요청이 쪼개지거나 여러 개가 붙어서 와도 요청 개수만큼 응답
                n = buf.count(REQUEST_STR)
                if n:
                    buf = buf[buf.rfind(REQUEST_STR) + len(REQUEST_STR):]
                    for _ in range(n):
                        conn.sendall(self.laser_value().encode("utf-8"))
                elif buf.strip() and not REQUEST_STR.startswith(buf.strip()):
                    log.warning("레이저 %s 알 수 없는 요청: %r", addr, buf)
                    conn.sendall(b"Invalid request")
                    buf = ""
        except OSError as e:
            log.info("레이저 %s 연결 오류: %s", addr, e)
        finally:
            conn.close()
            log.info("레이저 접속 종료 %s", addr)
