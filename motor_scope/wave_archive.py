"""지난 날짜의 자동 검사 파형(.npz)을 공유 폴더로 옮긴다 (화면 없음, 전용 스레드).

    <data>/YYYY-MM-DD/*.npz  ->  <dest>/YYYY-MM-DD/*.npz

- 날짜가 바뀐 뒤 전날까지의 폴더를 옮긴다. 밀린 날짜가 있으면 모두 옮긴다.
- 복사본을 다시 읽어 원본과 같을 때만 이 PC의 파일을 지운다. 실패하면 지우지 않고 다음에 다시 한다.
- 날짜별 CSV 는 이 PC에 그대로 둔다.
- 옮길 파일이 없어도 CHECK_S 마다 공유 폴더 접근을 확인한다.
- 공유 폴더는 이 스레드에서만 접근한다. 폴더가 끊기거나 응답이 없어도 압입력 측정과 파형 검사는 계속된다.
"""
import hashlib
import logging
import os
import re
import threading
import time
from contextlib import contextmanager
from datetime import date
from pathlib import Path

log = logging.getLogger("archive")

DEST = r"Z:\검단공장\27_오운식\data\square-motor"
CHECK_S = 60
SLOW_S = 15               # 폴더 확인이나 파일 1개 이동이 이보다 오래 걸리면 알람 (끊긴 서버는 오류도 늦게 온다)
MIN_AGE_S = 60            # 방금 쓴 파일은 저장 중일 수 있으므로 건너뛴다
DAY = re.compile(r"\d{4}-\d{2}-\d{2}")


class Stopped(Exception):
    pass


class WaveArchiver:
    """on_alarm(str) 은 전용 스레드에서 불린다: 오류 내용, 정상으로 돌아오면 ""."""

    def __init__(self, data_dir, dest, on_alarm):
        self.data, self.dest, self.on_alarm = Path(data_dir), Path(dest), on_alarm
        self._stop = False
        self._wake = threading.Event()
        self._alarm = ""
        self._th = threading.Thread(target=self._loop, name="archive", daemon=True)

    def start(self):
        self._th.start()

    def check_now(self):
        self._wake.set()

    def stop(self):
        self._stop = True
        self._wake.set()
        self._th.join(2)          # 네트워크 응답을 기다리는 중이면 기다리지 않고 끝낸다 (원본은 남아 있음)

    def _loop(self):
        while not self._stop:
            self._wake.clear()
            self.run_once()
            self._wake.wait(CHECK_S)

    @contextmanager
    def _watch(self):
        """안의 작업이 SLOW_S 안에 끝나지 않으면 (막힌 채라도) 알람을 띄운다."""
        t = threading.Timer(SLOW_S, self._set_alarm,
                            (f"파형 저장 폴더가 응답하지 않습니다: {self.dest}", f"{SLOW_S}초 이상 응답 없음"))
        t.daemon = True
        t.start()
        try:
            yield
        finally:
            t.cancel()
            t.join()

    def run_once(self):
        try:
            with self._watch():
                os.listdir(self.dest)                       # 접근 확인 (없는 폴더를 새로 만들지 않는다)
        except OSError as e:
            self._set_alarm(f"파형 저장 폴더에 접근할 수 없습니다: {self.dest}", e)
            return
        try:
            n = self._move_old()
            if n:
                log.info("파형 %d개를 %s 로 옮김", n, self.dest)
            self._set_alarm("")
        except Stopped:
            pass
        except Exception as e:  # noqa: BLE001
            self._set_alarm(f"파형을 옮기지 못했습니다: {self.dest}", e)

    def _set_alarm(self, msg, err=None):
        if msg:
            try:
                n = len(self.pending())
            except OSError:
                n = "?"
            msg += f"\n원인: {err}\n옮기지 못한 파형 {n}개는 이 PC에 보관 중이며, {CHECK_S}초마다 다시 시도합니다."
        if msg != self._alarm:
            if msg:
                log.error(msg.replace("\n", " | "))
            else:
                log.info("파형 저장 폴더 정상")
            self._alarm = msg
            self.on_alarm(msg)

    def pending(self):
        """옮길 파일 목록: 오늘보다 이전 날짜 폴더의 .npz (오래된 순)."""
        today = date.today().isoformat()
        if not self.data.is_dir():
            return []
        return [f for d in sorted(self.data.iterdir())
                if d.is_dir() and DAY.fullmatch(d.name) and d.name < today
                for f in sorted(d.glob("*.npz"))]

    def _move_old(self):
        n = 0
        for src in self.pending():
            if time.time() - src.stat().st_mtime < MIN_AGE_S:
                continue
            with self._watch():
                self._move(src)
            n += 1
            try:
                src.parent.rmdir()                      # 비었을 때만 지워진다
            except OSError:
                pass
        return n

    def _move(self, src):
        folder = self.dest / src.parent.name
        folder.mkdir(exist_ok=True)
        dst = folder / src.name
        if dst.exists():                                # 지난번에 복사까지만 끝난 경우
            if self._hash(dst) != self._hash(src):
                raise OSError(f"같은 이름의 다른 파일이 이미 있습니다: {dst}")
        else:
            tmp = dst.with_suffix(".tmp")
            want = self._hash(src, tmp)
            if self._hash(tmp) != want:
                raise OSError(f"복사본이 원본과 다릅니다: {tmp}")
            os.replace(tmp, dst)
        src.unlink()

    def _hash(self, path, copy_to=None):
        """파일의 SHA-256. copy_to 를 주면 읽으면서 복사도 한다."""
        h = hashlib.sha256()
        out = open(copy_to, "wb") if copy_to else None
        try:
            with open(path, "rb") as f:
                while chunk := f.read(1 << 20):
                    if self._stop:
                        raise Stopped
                    h.update(chunk)
                    if out:
                        out.write(chunk)
            if out:
                out.flush()
                os.fsync(out.fileno())
        finally:
            if out:
                out.close()
        return h.hexdigest()
