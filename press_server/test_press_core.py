"""장비 없이 press_core 시험:  .venv\\Scripts\\python.exe press_server\\test_press_core.py"""
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path
from unittest import mock

import openpyxl

import press_core as pc

ECHO = b"\x0201RCWT\x03"
REPLY = ECHO + b"\x0201RCWTSTNT+ 000%03dkg\x03"      # 실제 인디케이터 응답 (명령 에코 포함)


class FakeSerial:
    is_open = True
    reply = b""

    def __init__(self, *a, **k): pass
    def reset_input_buffer(self): pass
    def write(self, b): assert b == ECHO
    def read(self, n): return self.reply[:n]
    def close(self): pass


class Test(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self._tmp.cleanup)
        self.dir = Path(self._tmp.name)
        self.recs, self.events = [], []
        p = mock.patch.object(pc.serial, "Serial", FakeSerial)
        p.start()
        self.addCleanup(p.stop)
        self.core = pc.PressCore(self.dir, self.recs.append, self.events.append)
        self.addCleanup(self.core.excel.stop)

    def measure(self, reply):
        FakeSerial.reply = reply
        self.core.measure()
        return self.recs[-1]

    def rows(self, name):
        return list(openpyxl.load_workbook(self.dir / name).active.iter_rows(values_only=True))

    def test_judge_and_laser_value(self):
        self.assertEqual(self.core.laser_value(), "190")
        for kg, status, laser in ((135, "OK", "135"), (120, "OK", "120"), (240, "OK", "240"),
                                  (119, "NG", "190"), (241, "NG", "190")):
            r = self.measure(REPLY % kg)
            self.assertEqual((r.text, r.kg, r.status, self.core.laser_value()),
                             (f"{kg}kg", kg, status, laser))

    def test_no_reply_is_ng(self):
        r = self.measure(b"")
        self.assertEqual((r.text, r.kg, r.status, self.core.laser_value()), ("", 0.0, "NG", "190"))

    def test_excel_continues_numbering(self):
        self.measure(REPLY % 135)
        self.measure(REPLY % 100)
        self.core.excel.stop()
        core2 = pc.PressCore(self.dir, self.recs.append, self.events.append)
        core2.measure()
        core2.excel.stop()
        rows = self.rows(f"{datetime.now():%Y-%m-%d}.xlsx")
        self.assertEqual(rows[0], tuple(pc.ExcelLog.HEAD))
        self.assertEqual([(r[0], r[3], r[4]) for r in rows[1:]],
                         [("001", "135kg", "OK"), ("002", "100kg", "NG"), ("003", "100kg", "NG")])

    def test_new_file_after_midnight(self):
        ex = self.core.excel
        for when in (datetime(2026, 1, 1, 23, 59), datetime(2026, 1, 2, 0, 1)):
            ex.add(pc.Record(ex.next_seq(when), when, "150kg", 150, "OK"))
        ex.stop()
        for day in ("2026-01-01", "2026-01-02"):
            rows = self.rows(f"{day}.xlsx")
            self.assertEqual([r[:2] for r in rows[1:]], [("001", day)])

    def test_locked_file_is_retried_without_loss(self):
        self.core.excel.RETRY_S = 0.2
        real, blocked = pc.os.replace, [True]

        def replace(a, b):
            if blocked[0]:
                raise PermissionError("locked")
            real(a, b)
        with mock.patch.object(pc.os, "replace", replace):
            self.measure(REPLY % 135)
            self.measure(REPLY % 136)
            time.sleep(0.8)
            self.assertEqual(len(self.events), 1)
            blocked[0] = False
            self.core.excel.stop()
        rows = self.rows(f"{datetime.now():%Y-%m-%d}.xlsx")
        self.assertEqual([r[3] for r in rows[1:]], ["135kg", "136kg"])

    def test_corrupt_file_is_kept(self):
        name = f"{datetime.now():%Y-%m-%d}.xlsx"
        (self.dir / name).write_bytes(b"broken")
        self.measure(REPLY % 135)
        self.core.excel.stop()
        self.assertEqual((self.dir / name).read_bytes(), b"broken")
        other = [p.name for p in self.dir.glob("*.xlsx") if p.name != name]
        self.assertEqual(self.rows(other[0])[1][3], "135kg")


if __name__ == "__main__":
    unittest.main()
