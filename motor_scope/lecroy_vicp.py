"""LeCroy VICP (TCP 1861) client - pure Python, no VISA driver needed.

Tested target: WaveRunner HRO 64Zi (firmware 8.4.1).
"""
import socket
import struct

import numpy as np

VICP_PORT = 1861
OP_DATA, OP_REMOTE, OP_EOI = 0x80, 0x40, 0x01


class LeCroyScope:
    def __init__(self, ip="192.168.1.51", timeout=10.0):
        self.ip = ip
        self.sock = socket.create_connection((ip, VICP_PORT), timeout=timeout)
        self.sock.setsockopt(socket.IPPROTO_TCP, socket.TCP_NODELAY, 1)
        self.seq = 1
        self.sparsing = 1
        # Response format: no header, binary 16-bit words, little-endian
        self.write("COMM_HEADER OFF")
        self.write("COMM_FORMAT DEF9,WORD,BIN")
        self.write("COMM_ORDER LO")

    # ---------- low level ----------
    def write(self, cmd):
        data = cmd if isinstance(cmd, bytes) else cmd.encode("ascii")
        hdr = struct.pack(">BBBBI", OP_DATA | OP_REMOTE | OP_EOI, 1, self.seq, 0, len(data))
        self.seq = (self.seq % 255) + 1
        self.sock.sendall(hdr + data)

    def _recvn(self, n: int) -> bytes:
        buf = bytearray(n)
        view = memoryview(buf)
        got = 0
        while got < n:
            k = self.sock.recv_into(view[got:], n - got)
            if k == 0:
                raise ConnectionError("scope closed the connection")
            got += k
        return bytes(buf)

    def read_raw(self) -> bytes:
        out = bytearray()
        while True:
            op, _ver, _seq, _sp, ln = struct.unpack(">BBBBI", self._recvn(8))
            out += self._recvn(ln)
            if op & OP_EOI:
                return bytes(out)

    def query(self, cmd: str) -> str:
        self.write(cmd)
        return self.read_raw().decode("ascii", errors="replace").strip()

    def close(self):
        try:
            self.sock.close()
        except OSError:
            pass

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.close()

    # ---------- waveform ----------
    def set_transfer(self, sparsing=0, num_points=0, first_point=0):
        """Limit what is transferred (does not change the acquisition).
        sparsing=0/1 -> every point, N -> every Nth point. num_points=0 -> all."""
        self.write(f"WAVEFORM_SETUP SP,{sparsing},NP,{num_points},FP,{first_point},SN,0")
        self.sparsing = max(1, int(sparsing))

    def get_waveform(self, ch="C4"):
        """Return (t [s], y [vertical unit], info dict) of the latest acquisition."""
        self.write(f"{ch}:WAVEFORM? ALL")
        raw = self.read_raw()
        p = raw.find(b"#9")          # reply may be prefixed, e.g. b"ALL,#9..."
        if p < 0 or p > 64:
            raise RuntimeError(f"unexpected reply: {raw[:40]!r}")
        blk_len = int(raw[p + 2:p + 11])
        blk = raw[p + 11:p + 11 + blk_len]

        def i16(o): return struct.unpack_from("<h", blk, o)[0]
        def i32(o): return struct.unpack_from("<i", blk, o)[0]
        def f32(o): return struct.unpack_from("<f", blk, o)[0]
        def f64(o): return struct.unpack_from("<d", blk, o)[0]
        def s(o, n): return blk[o:o + n].split(b"\0")[0].decode(errors="replace")

        comm_type = i16(32)                  # 0 = byte, 1 = word
        desc_len = i32(36)
        user_len = i32(40)
        trig_len = i32(48)
        ris_len = i32(52)
        arr1_len = i32(60)
        gain = f32(156)
        voff = f32(160)
        # HORIZ_INTERVAL is the acquisition interval; it is NOT scaled by transfer sparsing
        dt = f32(176) * self.sparsing
        hoff = f64(180) + f32(176) * i32(124)   # + FIRST_VALID_PNT
        vunit = s(196, 48)
        hunit = s(244, 48)

        start = desc_len + user_len + trig_len + ris_len
        dtype = "<i2" if comm_type == 1 else "i1"
        codes = np.frombuffer(blk, dtype=dtype, count=arr1_len // np.dtype(dtype).itemsize,
                              offset=start)
        y = codes.astype(np.float64) * gain - voff
        t = np.arange(y.size) * dt + hoff
        info = dict(ch=ch, n=y.size, dt=dt, fs=1.0 / dt if dt else 0.0, t0=hoff,
                    gain=gain, offset=voff, vunit=vunit, hunit=hunit,
                    instrument=s(76, 16))
        return t, y, info
