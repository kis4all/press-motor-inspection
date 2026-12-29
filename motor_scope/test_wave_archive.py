"""파형 옮기기 시험 (임시 폴더 사용):  .venv\\Scripts\\python.exe motor_scope\\test_wave_archive.py"""
import os
import tempfile
import time
import unittest
from datetime import date, timedelta
from pathlib import Path
from unittest import mock

import wave_archive as wa

TODAY = date.today().isoformat()
YDAY = (date.today() - timedelta(days=1)).isoformat()
OLD = (date.today() - timedelta(days=3)).isoformat()


class Test(unittest.TestCase):
    def setUp(self):
        t = tempfile.TemporaryDirectory()
        self.addCleanup(t.cleanup)
        self.data, self.dest = Path(t.name) / "data", Path(t.name) / "dest"
        self.data.mkdir()
        self.dest.mkdir()
        self.alarms = []
        self.a = wa.WaveArchiver(self.data, self.dest, self.alarms.append)

    def wave(self, day, name="C4_1_OK.npz", age=3600):
        f = self.data / day / name
        f.parent.mkdir(exist_ok=True)
        f.write_bytes(os.urandom(2_500_000))
        os.utime(f, (time.time() - age,) * 2)
        return f, f.read_bytes()

    def test_moves_past_days_only(self):
        (y, yb), (o, ob), (t, _) = self.wave(YDAY), self.wave(OLD), self.wave(TODAY)
        csv = self.data / f"{YDAY}.csv"
        csv.write_text("x")
        self.a.run_once()
        self.assertEqual((self.dest / YDAY / y.name).read_bytes(), yb)
        self.assertEqual((self.dest / OLD / o.name).read_bytes(), ob)
        self.assertFalse(y.parent.exists() or o.parent.exists())
        self.assertTrue(t.exists() and csv.exists())
        self.assertFalse((self.dest / TODAY).exists())
        self.assertEqual(self.alarms, [])

    def test_unreachable_folder_alarms_and_recovers(self):
        f, body = self.wave(YDAY)
        self.dest.rmdir()
        self.a.run_once()
        self.a.run_once()
        self.assertEqual(len(self.alarms), 1)                # 같은 알람은 한 번만
        self.assertIn("접근할 수 없습니다", self.alarms[0])
        self.assertTrue(f.exists())
        self.assertFalse(self.dest.exists())                 # 없는 폴더를 만들지 않는다
        self.dest.mkdir()
        self.a.run_once()
        self.assertEqual(self.alarms[-1], "")
        self.assertEqual((self.dest / YDAY / f.name).read_bytes(), body)

    def test_no_response_alarms_while_blocked(self):
        def hang(p):
            time.sleep(0.6)
            self.during = list(self.alarms)
            return []
        with mock.patch.object(wa, "SLOW_S", 0.2), mock.patch.object(wa.os, "listdir", hang):
            self.a.run_once()
        self.assertIn("응답하지 않습니다", self.during[0])
        self.assertEqual(self.alarms[-1], "")                # 응답이 돌아오면 해제

    def test_bad_copy_keeps_original(self):
        f, _ = self.wave(YDAY)
        real = self.a._hash
        with mock.patch.object(self.a, "_hash", lambda p, c=None: real(p, c) if c else "bad"):
            self.a.run_once()
        self.assertTrue(f.exists())
        self.assertFalse((self.dest / YDAY / f.name).exists())
        self.assertIn("원본과 다릅니다", self.alarms[-1])
        self.a.run_once()                                    # 다음 시도에서 정상 처리
        self.assertFalse(f.exists())
        self.assertEqual([p.name for p in (self.dest / YDAY).iterdir()], [f.name])

    def test_existing_copy(self):
        f, body = self.wave(YDAY)
        d = self.dest / YDAY
        d.mkdir()
        (d / f.name).write_bytes(b"other")
        self.a.run_once()
        self.assertTrue(f.exists())
        self.assertEqual((d / f.name).read_bytes(), b"other")   # 덮어쓰지 않는다
        (d / f.name).write_bytes(body)
        self.a.run_once()
        self.assertFalse(f.exists())

    def test_file_just_written_is_left(self):
        f, _ = self.wave(YDAY, age=0)
        self.a.run_once()
        self.assertTrue(f.exists())

    def test_stop_during_copy_keeps_original(self):
        f, _ = self.wave(YDAY)
        self.a._stop = True
        self.a.run_once()
        self.assertTrue(f.exists())
        self.assertEqual(self.alarms, [])


if __name__ == "__main__":
    unittest.main()
