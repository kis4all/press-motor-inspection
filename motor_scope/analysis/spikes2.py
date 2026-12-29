import sys, glob, os
from pathlib import Path
import numpy as np
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import judge as jd

cfg = jd.load_config(); a = cfg["analysis"]
rpr = 10
files = sorted(glob.glob(str(ROOT / "data" / "**" / "*.npz"), recursive=True)) + \
        [str(ROOT / "captures" / "C4_20261211_165054_597.npz"), str(ROOT / "captures" / "C4_20261211_181254_684.npz")]
print(f"{'file':34s} {'mean':>6s} {'rpm':>5s} {'ripPP':>6s} {'noiseσ':>8s} {'8σ':>7s} {'50%PP':>7s} {'thr':>7s} {'max|res|':>8s} {'max/thr':>7s} {'n>thr/2':>7s}")
for fn in files:
    z = np.load(fn, allow_pickle=True)
    t, y = z["t"], z["y"] * (0.2 if "data" in fn else 1.0)
    dt = float(t[1] - t[0])
    v = jd.measure(t, y, dt, cfg)
    q = max(1, int(1.0 / a["analysis_fs"] / dt))
    yy = y[:y.size // q * q].reshape(-1, q).mean(axis=1); d = dt * q
    period = 1.0 / (v["ripple_freq"] * d)
    ys = jd._movavg(yy, max(1, int(round(period / a["smooth_div"]))))
    edges = np.round(np.arange(0, yy.size - period + 1, period)).astype(int)
    pp = np.array([np.ptp(ys[e:e + int(round(period))]) for e in edges])
    res = yy - ys
    sig = 1.4826 * float(np.median(np.abs(res - np.median(res))))
    t8, tpp = a["spike_sigma"] * sig, a["spike_min_ripple_frac"] * float(np.median(pp))
    thr = max(t8, tpp)
    mx = float(np.abs(res).max())
    hit = np.flatnonzero(np.abs(res) > thr / 2); gap = max(1, int(round(period / 4)))
    nh = int(1 + (np.diff(hit) > gap).sum()) if hit.size else 0
    print(f"{os.path.basename(fn)[3:36]:34s} {v['mean_current']:6.3f} {v['speed']:5.0f} {np.median(pp):6.3f} {sig:8.5f} {t8:7.4f} {tpp:7.4f} {thr:7.4f} {mx:8.4f} {mx/thr:7.2f} {nh:7d}")
