"""GiJCY-0618 미세모터 검사기 RS485 프레임 해석 모듈.

프레임 (13바이트, 다중 바이트 값은 상위 바이트 먼저 = 빅엔디언):
    [0]     0x06            시작 바이트
    [1:3]   모터 전압       단위 0.01 V
    [3:5]   측정 전류       단위 mA
    [5:9]   측정 회전수     단위 rpm
    [9]     절연 초과 여부  0 = 정상, 1 = 초과(불량)
    [10]    예비            0 = 정상, 1 = 오류
    [11]    종합 판정       1 = OK, 0 = NG
    [12]    0x12            종료 바이트
"""
from __future__ import annotations

import struct
from dataclasses import dataclass
from datetime import datetime

START = 0x06
END = 0x12
FRAME_LEN = 13

# 장비 사양을 크게 벗어나는 값이면 동기가 어긋난 프레임으로 보고 버린다.
MAX_VOLTAGE_CV = 3500      # 사양 0~30 V, 여유 포함
MAX_CURRENT_MA = 12000     # 사양 0~10 A, 여유 포함
MAX_RPM = 120000           # 사양 500~99,999 rpm, 여유 포함


@dataclass
class Record:
    time: datetime
    voltage_v: float
    current_ma: int
    rpm: int
    insulation_ng: bool
    spare_err: bool
    ok: bool
    raw: bytes

    @property
    def raw_hex(self) -> str:
        return self.raw.hex(" ").upper()


def decode(frame: bytes, when: datetime | None = None) -> Record | None:
    """13바이트 프레임 하나를 해석한다. 형식이 맞지 않으면 None."""
    if len(frame) != FRAME_LEN or frame[0] != START or frame[-1] != END:
        return None
    v_cv, i_ma, rpm, ins, spare, ok = struct.unpack(">HHIBBB", frame[1:12])
    if ins > 1 or spare > 1 or ok > 1:
        return None
    if v_cv > MAX_VOLTAGE_CV or i_ma > MAX_CURRENT_MA or rpm > MAX_RPM:
        return None
    return Record(
        time=when or datetime.now(),
        voltage_v=v_cv / 100.0,
        current_ma=i_ma,
        rpm=rpm,
        insulation_ng=bool(ins),
        spare_err=bool(spare),
        ok=bool(ok),
        raw=bytes(frame),
    )


def encode(voltage_v: float, current_ma: int, rpm: int,
           insulation_ng: bool = False, spare_err: bool = False, ok: bool = True) -> bytes:
    """테스트·시뮬레이션용 프레임 생성."""
    body = struct.pack(">HHIBBB", round(voltage_v * 100), current_ma, rpm,
                       int(insulation_ng), int(spare_err), int(ok))
    return bytes([START]) + body + bytes([END])


class FrameParser:
    """바이트 스트림에서 프레임을 찾아낸다. 잡음이나 끊긴 데이터가 섞여도 다시 동기를 맞춘다."""

    def __init__(self) -> None:
        self.buf = bytearray()
        self.discarded = 0   # 버린 바이트 수 (통신 품질 지표)

    def feed(self, data: bytes) -> list[Record]:
        self.buf += data
        out: list[Record] = []
        while True:
            idx = self.buf.find(START)
            if idx < 0:
                self.discarded += len(self.buf)
                self.buf.clear()
                break
            if idx > 0:
                self.discarded += idx
                del self.buf[:idx]
            if len(self.buf) < FRAME_LEN:
                break
            rec = decode(bytes(self.buf[:FRAME_LEN]))
            if rec is None:
                # 이 0x06은 진짜 시작이 아님 -> 1바이트 버리고 다시 찾기
                self.discarded += 1
                del self.buf[0]
                continue
            del self.buf[:FRAME_LEN]
            out.append(rec)
        return out
