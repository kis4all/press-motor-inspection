"""GiJCY-0618 미세모터 검사기 RS485 데이터 수집 프로그램.

검사기가 검사마다 보내는 13바이트 프레임을 받아 화면에 표시하고,
날짜별 CSV 파일(엑셀에서 바로 열림)에 한 줄씩 저장한다.

사용 예:
    python motor_logger.py --list                 # COM 포트 목록
    python motor_logger.py --port COM3            # 수집 시작
    python motor_logger.py --port COM3 --raw      # 받은 원본 바이트도 따로 저장
    python motor_logger.py --simulate             # 장비 없이 동작 시험
종료: Ctrl+C
"""
from __future__ import annotations

import argparse
import csv
import random
import sys
import time
from datetime import datetime
from pathlib import Path

from gijcy_protocol import FrameParser, Record, encode

HEADER = ["시각", "전압(V)", "전류(mA)", "회전수(rpm)", "절연", "예비", "판정", "원본(HEX)"]


class CsvStore:
    """날짜가 바뀌면 새 파일로 넘어가는 CSV 저장소."""

    def __init__(self, folder: Path, prefix: str) -> None:
        self.folder = folder
        self.prefix = prefix
        self.folder.mkdir(parents=True, exist_ok=True)
        self._day = None
        self._fh = None
        self._writer = None

    def _open(self, day: str) -> None:
        self.close()
        path = self.folder / f"{self.prefix}_{day}.csv"
        new = not path.exists()
        # utf-8-sig: 엑셀에서 한글이 깨지지 않게 BOM 포함
        self._fh = open(path, "a", newline="", encoding="utf-8-sig")
        self._writer = csv.writer(self._fh)
        if new:
            self._writer.writerow(HEADER)
        self._day = day
        print(f"[저장] {path}")

    def write(self, r: Record) -> None:
        day = r.time.strftime("%Y%m%d")
        if day != self._day:
            self._open(day)
        self._writer.writerow([
            r.time.strftime("%Y-%m-%d %H:%M:%S.%f")[:-3],
            f"{r.voltage_v:.2f}",
            r.current_ma,
            r.rpm,
            "NG" if r.insulation_ng else "OK",
            "ERR" if r.spare_err else "0",
            "OK" if r.ok else "NG",
            r.raw_hex,
        ])
        self._fh.flush()   # 갑자기 꺼져도 데이터가 남도록 매번 기록

    def close(self) -> None:
        if self._fh:
            self._fh.close()
            self._fh = None


class RawStore:
    """수신한 바이트를 그대로 남기는 진단용 로그."""

    def __init__(self, folder: Path) -> None:
        folder.mkdir(parents=True, exist_ok=True)
        self.path = folder / f"raw_{datetime.now():%Y%m%d_%H%M%S}.log"
        self.fh = open(self.path, "a", encoding="ascii")
        print(f"[원본 로그] {self.path}")

    def write(self, data: bytes) -> None:
        self.fh.write(f"{datetime.now():%H:%M:%S.%f} {data.hex(' ').upper()}\n")
        self.fh.flush()

    def close(self) -> None:
        self.fh.close()


class Stats:
    def __init__(self) -> None:
        self.total = self.ok = self.ins_ng = 0
        self.started = datetime.now()

    def add(self, r: Record) -> None:
        self.total += 1
        self.ok += r.ok
        self.ins_ng += r.insulation_ng

    @property
    def ng(self) -> int:
        return self.total - self.ok

    def line(self) -> str:
        y = (self.ok / self.total * 100) if self.total else 0.0
        return f"누적 {self.total}  OK {self.ok}  NG {self.ng} (절연NG {self.ins_ng})  수율 {y:.1f}%"


def show(r: Record, st: Stats) -> None:
    mark = "OK" if r.ok else "NG"
    extra = []
    if r.insulation_ng:
        extra.append("절연NG")
    if r.spare_err:
        extra.append("예비=ERR")
    print(f"{r.time:%H:%M:%S}  [{mark}]  {r.voltage_v:6.2f} V  {r.current_ma:6d} mA  "
          f"{r.rpm:6d} rpm  {' '.join(extra):<12} | {st.line()}")


def list_ports() -> None:
    from serial.tools import list_ports as lp
    ports = list(lp.comports())
    if not ports:
        print("COM 포트가 없습니다. USB-RS485 변환기 연결과 드라이버를 확인하세요.")
    for p in ports:
        print(f"{p.device:8s} {p.description}")


def source_serial(port: str, baud: int):
    """시리얼 포트에서 바이트를 읽어 내보낸다. 끊기면 3초마다 다시 연결한다."""
    import serial
    while True:
        try:
            with serial.Serial(port, baud, bytesize=8, parity="N", stopbits=1, timeout=0.2) as ser:
                print(f"[연결] {port} {baud}bps 8N1 — 검사 데이터를 기다리는 중…")
                while True:
                    data = ser.read(ser.in_waiting or 1)
                    if data:
                        yield data
        except serial.SerialException as e:
            print(f"[오류] {port}: {e}  → 3초 후 다시 연결")
            time.sleep(3)


def source_simulate():
    """장비 없이 시험: 실제와 비슷한 프레임 + 잡음 바이트를 섞어 보낸다."""
    print("[시뮬레이션] 1초마다 가짜 검사 데이터를 만듭니다.")
    while True:
        time.sleep(1.0)
        rpm = int(random.gauss(7000, 250))
        cur = int(random.gauss(700, 40))
        ins = random.random() < 0.03
        ok = (6500 <= rpm <= 7500) and cur <= 800 and not ins
        frame = encode(12.0 + random.uniform(-0.02, 0.02), cur, rpm, ins, False, ok)
        noise = bytes(random.randrange(256) for _ in range(random.choice([0, 0, 0, 3])))
        data = noise + frame
        cut = random.randrange(1, len(data))   # 일부러 두 번에 나눠 보내 분할 수신을 시험
        yield data[:cut]
        yield data[cut:]


def main() -> int:
    ap = argparse.ArgumentParser(description="GiJCY-0618 RS485 데이터 수집")
    ap.add_argument("--port", help="COM 포트 (예: COM3)")
    ap.add_argument("--baud", type=int, default=19200, help="통신 속도 (기본 19200)")
    ap.add_argument("--out", default=str(Path(__file__).parent / "data"), help="저장 폴더")
    ap.add_argument("--prefix", default="motor_test", help="CSV 파일 이름 앞부분")
    ap.add_argument("--raw", action="store_true", help="수신 원본 바이트도 저장 (통신 문제 진단용)")
    ap.add_argument("--list", action="store_true", help="COM 포트 목록 보기")
    ap.add_argument("--simulate", action="store_true", help="장비 없이 가짜 데이터로 시험")
    args = ap.parse_args()

    if args.list:
        list_ports()
        return 0
    if not args.port and not args.simulate:
        ap.print_help()
        print("\n--port COM3 처럼 포트를 지정하세요. (--list 로 목록 확인)")
        return 1

    out = Path(args.out)
    store = CsvStore(out, args.prefix + ("_sim" if args.simulate else ""))
    raw = RawStore(out) if args.raw else None
    parser = FrameParser()
    stats = Stats()
    src = source_simulate() if args.simulate else source_serial(args.port, args.baud)

    try:
        for data in src:
            if raw:
                raw.write(data)
            for rec in parser.feed(data):
                stats.add(rec)
                store.write(rec)
                show(rec, stats)
    except KeyboardInterrupt:
        pass
    finally:
        store.close()
        if raw:
            raw.close()
        dur = datetime.now() - stats.started
        print(f"\n[종료] {str(dur).split('.')[0]} 동안 {stats.line()}  "
              f"(버린 바이트 {parser.discarded})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
