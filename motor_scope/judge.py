"""OK / NG judgement for small brushed DC motors from the current waveform.

All limits and on/off switches live in judge_config.json (created with the
defaults below if it does not exist). Edit that file and press
"기준 다시 읽기" in the viewer - no code change and no restart needed.

Result verdict is one of:
    "OK"     all enabled items inside limits
    "NG"     at least one enabled item outside limits, or the measurement is
             not valid (clipping, forced trigger, wrong unit)
To add a NEW item: compute it in `measure()` under a new key, then add an
entry with the same key to "items" in judge_config.json.
"""
import copy
import json
from pathlib import Path

import numpy as np

CONFIG_PATH = Path(__file__).parent / "judge_config.json"

DEFAULT_CONFIG = {
    "_설명": "OK/NG 판정 기준. min/max 를 null 로 두면 그 방향은 검사 안 함. "
             "enabled=false 면 항목 계산만 하고 판정에서 제외(참고 표시). "
             "이 파일을 지우면 기본값으로 다시 만들어짐.",
    "enabled": True,
    "motor": {
        "rated_voltage_V": 12.0,
        "commutator_segments": 10,
        "ripple_per_rev": None,
        "_ripple_per_rev": "1회전당 리플 수. null 이면 자동(편수 짝수=편수, 홀수=2x편수)",
    },
    "invalid": {
        "_설명": "측정 조건 이상. true 면 해당 조건일 때 NG 로 판정",
        "clipped": True,
        "force_trigger": True,
        "require_unit": "A",
    },
    "window_ms": None,
    "_window_ms": "판정에 쓸 시간 구간 [시작, 끝] (ms, 트리거=0). null 이면 수집 구간 전체. "
                  "기동 돌입 구간은 빼야 함. 예: [-40, 40]",
    "analysis": {
        "analysis_fs": 500000,
        "_analysis_fs": "판정 계산 전에 블록 평균으로 낮출 샘플링(S/s). 리플(~1 kHz) 분석엔 충분, 속도 향상용",
        "min_ripple_snr": 6.0,
        "_min_ripple_snr": "리플 피크가 탐색 대역 잡음(중앙값)의 이 배수 미만이면 '회전 검출 불가'",
        "speed_search_margin": 0.3,
        "_speed_search_margin": "리플 주파수 탐색 범위 = 회전수 기준 x (1-margin ~ 1+margin)",
        "smooth_div": 20,
        "_smooth_div": "리플 1주기를 몇 등분한 길이로 이동평균(고주파 노이즈 제거)할지",
        "missing_ratio": 0.3,
        "_missing_ratio": "주기별 리플 P-P 가 중앙값의 이 비율 미만이면 누락 펄스로 셈",
        "spike_sigma": 8.0,
        "_spike_sigma": "노이즈(원신호-평활신호)가 이 배수 x 표준편차(MAD) 를 넘으면 스파이크",
        "spike_min_ripple_frac": 0.5,
        "_spike_min_ripple_frac": "스파이크 크기는 리플 P-P(중앙값)의 이 비율 이상이어야 함",
    },
    "items": {
        "mean_current": {"enabled": True, "label": "평균 전류", "unit": "A",
                         "min": None, "max": 4.0, "fmt": ".3f"},
        "speed": {"enabled": True, "label": "회전수", "unit": "rpm",
                  "min": 5000, "max": 7000, "fmt": ".0f"},
        "ripple_ratio": {"enabled": False, "label": "리플률", "unit": "%",
                         "min": None, "max": 25.0, "fmt": ".1f"},
        "ripple_cv": {"enabled": True, "label": "리플 균일도(CV)", "unit": "%",
                      "min": None, "max": 15.0, "fmt": ".1f"},
        "missing_pulses": {"enabled": True, "label": "누락 펄스", "unit": "개",
                           "min": None, "max": 0, "fmt": ".0f"},
        "rot_ratio": {"enabled": False, "label": "회전주파수 성분비", "unit": "%",
                      "min": None, "max": 30.0, "fmt": ".1f"},
        "spikes": {"enabled": False, "label": "스파이크", "unit": "개",
                   "min": None, "max": 3, "fmt": ".0f"},
    },
}


# ----------------------------------------------------------------- config
def _merge(base, over):
    out = copy.deepcopy(base)
    for k, v in over.items():
        out[k] = _merge(out[k], v) if isinstance(v, dict) and isinstance(out.get(k), dict) else v
    return out


def load_config(path=CONFIG_PATH):
    """Read the config file; create it with defaults if missing.
    Keys missing from the file fall back to defaults; the file's "items" list
    decides which items exist (missing fields inside an item use defaults)."""
    path = Path(path)
    if not path.exists():
        path.write_text(json.dumps(DEFAULT_CONFIG, ensure_ascii=False, indent=2), encoding="utf-8")
        return copy.deepcopy(DEFAULT_CONFIG)
    # utf-8-sig: Windows Notepad saves UTF-8 with a BOM, plain utf-8 would reject it
    user = json.loads(path.read_text(encoding="utf-8-sig"))
    cfg = _merge(DEFAULT_CONFIG, user)
    if isinstance(user.get("items"), dict):       # the file's item list is authoritative
        cfg["items"] = {k: _merge(DEFAULT_CONFIG["items"].get(k, {}), v) if isinstance(v, dict) else v
                        for k, v in user["items"].items()}
    return cfg


# ----------------------------------------------------------------- helpers
def _movavg(y, n):
    if n <= 1:
        return y
    c = np.cumsum(np.concatenate(([0.0], y)))
    m = (c[n:] - c[:-n]) / n
    pad = n // 2
    return np.concatenate((np.full(pad, m[0]), m, np.full(y.size - m.size - pad, m[-1])))


def _peak_freq(f, Y, lo, hi):
    idx = np.where((f >= lo) & (f <= hi))[0]
    if idx.size < 3:
        return float("nan"), 0.0
    k = idx[np.argmax(Y[idx])]
    amp = float(Y[k])
    if 0 < k < Y.size - 1:
        a, b, c = np.log(Y[k - 1:k + 2] + 1e-20)
        den = a - 2 * b + c
        d = 0.5 * (a - c) / den if den != 0 else 0.0
        return float(f[k] + d * (f[1] - f[0])), amp
    return float(f[k]), amp


def _amp_near(f, Y, f0, bins=3):
    k = int(round(f0 / (f[1] - f[0])))
    lo, hi = max(k - bins, 0), min(k + bins + 1, Y.size)
    return float(Y[lo:hi].max()) if hi > lo else 0.0


# ----------------------------------------------------------------- measure
def measure(t, y, dt, cfg):
    """Compute every judgement quantity. y must already be in amperes."""
    m_cfg, a_cfg = cfg["motor"], cfg["analysis"]
    seg = int(m_cfg["commutator_segments"])
    rpr = m_cfg.get("ripple_per_rev") or (seg if seg % 2 == 0 else 2 * seg)
    out = {"ripple_per_rev": rpr}

    win = cfg.get("window_ms")
    if win:
        sel = (t >= win[0] * 1e-3) & (t <= win[1] * 1e-3)
        t, y = t[sel], y[sel]
    out["n"] = y.size
    out["span_ms"] = float((t[-1] - t[0]) * 1e3) if y.size > 1 else 0.0
    if y.size < 64:
        return out

    q = max(1, int(1.0 / (a_cfg.get("analysis_fs") or 1e12) / dt))   # block-average decimation
    if q > 1 and y.size // q >= 64:
        y = y[:y.size // q * q].reshape(-1, q).mean(axis=1)
        dt *= q
    mean = float(y.mean())
    out["mean_current"] = mean

    # ripple frequency -> speed, searched only around the expected speed range
    sp = cfg["items"].get("speed", {})
    rpm_lo = sp.get("min") or 1000
    rpm_hi = sp.get("max") or 30000
    mg = a_cfg["speed_search_margin"]
    f_lo = rpm_lo * (1 - mg) * rpr / 60
    f_hi = rpm_hi * (1 + mg) * rpr / 60
    n = y.size
    w = np.hanning(n)
    Y = np.abs(np.fft.rfft((y - mean) * w)) * 2 / w.sum()
    f = np.fft.rfftfreq(n, dt)
    fr, amp_r = _peak_freq(f, Y, f_lo, f_hi)
    band = Y[(f >= f_lo) & (f <= f_hi)]
    snr = amp_r / float(np.median(band)) if band.size and np.median(band) > 0 else 0.0
    out["ripple_freq"], out["ripple_snr"] = fr, snr
    if not np.isfinite(fr) or snr < a_cfg.get("min_ripple_snr", 0):
        return out                                # no clear commutation ripple -> not rotating
    out["speed"] = fr * 60 / rpr

    # rotation-frequency component relative to the commutation ripple
    out["rot_ratio"] = _amp_near(f, Y, fr / rpr) / amp_r * 100

    # per-commutation-period ripple
    period = 1.0 / (fr * dt)                      # samples per ripple period
    ys = _movavg(y, max(1, int(round(period / a_cfg["smooth_div"]))))
    edges = np.round(np.arange(0, n - period + 1, period)).astype(int)
    pp = np.array([np.ptp(ys[e:e + int(round(period))]) for e in edges])
    if pp.size >= 3:
        med = float(np.median(pp))
        out["ripple_ratio"] = med / abs(mean) * 100 if mean else float("nan")
        good = pp >= a_cfg["missing_ratio"] * med
        out["missing_pulses"] = int((~good).sum())
        out["ripple_cv"] = float(pp[good].std() / pp[good].mean() * 100) if good.sum() > 1 else float("nan")
        out["periods"] = int(pp.size)

    # spikes = fast excursions of (raw - smoothed)
    res = y - ys
    sig = 1.4826 * float(np.median(np.abs(res - np.median(res)))) or 1e-12
    thr = a_cfg["spike_sigma"] * sig
    if pp.size:
        thr = max(thr, a_cfg.get("spike_min_ripple_frac", 0) * float(np.median(pp)))
    hit = np.abs(res) > thr
    gap = max(1, int(round(period / 4)))          # hits closer than 1/4 period = one event
    ix = np.flatnonzero(hit)
    out["spikes"] = int(1 + (np.diff(ix) > gap).sum()) if ix.size else 0
    return out


# ----------------------------------------------------------------- judge
def judge(t, y_amp, dt, cfg, *, clipped=False, triggered=True, unit="A"):
    """Return dict(verdict, reasons, rows, values).
    rows: list of (label, value_str, limit_str, state) with state in
    'ok' / 'ng' / 'ref' (disabled item, shown for reference) / 'na'."""
    inv = cfg["invalid"]
    ng = []                                       # invalid measurement conditions also count as NG
    if inv.get("require_unit") and unit.strip() != inv["require_unit"]:
        ng.append(f"표시 단위가 '{inv['require_unit']}' 아님 (환산 값 확인)")
    if inv.get("clipped") and clipped:
        ng.append("화면 범위 초과(클리핑)")
    if inv.get("force_trigger") and not triggered:
        ng.append("강제 트리거(신호 없음)")

    vals = measure(t, y_amp, dt, cfg)
    if vals.get("n", 0) < 64:
        ng.append("판정 구간에 데이터 부족 (window_ms 확인)")

    rows = []
    for key, it in cfg["items"].items():
        if key.startswith("_") or not isinstance(it, dict):
            continue
        lab, unit_s, fmt = it.get("label", key), it.get("unit", ""), it.get("fmt", ".3g")
        lo, hi = it.get("min"), it.get("max")
        lim = (f"{lo:g} ~ {hi:g}" if lo is not None and hi is not None else
               f"≤ {hi:g}" if hi is not None else f"≥ {lo:g}" if lo is not None else "판정 없음")
        v = vals.get(key)
        if v is None or not np.isfinite(v):
            state = "ng" if it.get("enabled", True) and key in ("speed",) else "na"
            if state == "ng":
                ng.append(f"{lab}: 검출 불가 (회전 안 함/리플 없음)")
            rows.append((lab, "-", f"{lim} {unit_s}", state))
            continue
        bad = (lo is not None and v < lo) or (hi is not None and v > hi)
        if not it.get("enabled", True):
            state = "ref"
        elif bad:
            state = "ng"
            side = "낮음" if lo is not None and v < lo else "높음"
            ng.append(f"{lab} {side} ({v:{fmt}} {unit_s}, 기준 {lim})")
        else:
            state = "ok"
        rows.append((lab, f"{v:{fmt}}", f"{lim} {unit_s}", state))

    verdict = "NG" if ng else "OK"
    return dict(verdict=verdict, reasons=ng, rows=rows, values=vals)
