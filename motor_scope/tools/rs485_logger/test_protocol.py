"""프레임 해석 시험: python test_protocol.py"""
from gijcy_protocol import FrameParser, decode, encode

# 매뉴얼 예시와 같은 값: 12.00 V, 700 mA, 7000 rpm, 절연 정상, 합격
EXAMPLE = bytes.fromhex("06 04B0 02BC 00001B58 00 00 01 12")


def test_encode_matches_manual_layout():
    assert encode(12.00, 700, 7000) == EXAMPLE


def test_decode():
    r = decode(EXAMPLE)
    assert r and r.voltage_v == 12.0 and r.current_ma == 700 and r.rpm == 7000
    assert r.ok and not r.insulation_ng and not r.spare_err


def test_rejects_bad_frames():
    assert decode(EXAMPLE[:-1]) is None                  # 길이 부족
    assert decode(EXAMPLE[:-1] + b"\x00") is None        # 종료 바이트 틀림
    assert decode(EXAMPLE[:11] + b"\x05\x12") is None    # 판정 바이트가 0/1 아님


def test_parser_split_and_noise():
    p = FrameParser()
    f2 = encode(11.98, 812, 6890, insulation_ng=True, ok=False)
    stream = b"\x06\x99\x12" + EXAMPLE + b"\xff\x06" + f2   # 잡음 + 가짜 시작 바이트
    got = []
    for i in range(0, len(stream), 4):                     # 4바이트씩 나눠 수신
        got += p.feed(stream[i:i + 4])
    assert [r.rpm for r in got] == [7000, 6890]
    assert got[1].insulation_ng and not got[1].ok
    assert p.discarded == 5


def test_start_byte_inside_data():
    # 데이터 값에 0x06이 들어 있어도 제대로 잘라야 함 (전류 0x0606 = 1542 mA)
    f = encode(6.06, 0x0606, 0x06060606 % 100000)
    got = FrameParser().feed(f + f)
    assert len(got) == 2 and got[0].current_ma == 1542


if __name__ == "__main__":
    for name, fn in list(globals().items()):
        if name.startswith("test_"):
            fn()
            print("PASS", name)
