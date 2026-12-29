import sys, csv, os
from pathlib import Path
import numpy as np
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT))
import judge as jd

D = str(ROOT / "data")
cfg = jd.load_config(); a = cfg["analysis"]
rows = list(csv.DictReader(open(os.path.join(D, "2026-12-17.csv"), encoding="utf-8-sig")))
keys = ["mean_current", "speed", "ripple_ratio", "ripple_cv", "missing_pulses", "rot_ratio", "spikes", "spk_ratio", "max_A", "min_A"]
res = {"OK": [], "NG": []}
for r in rows:
    z = np.load(os.path.join(D, r["파일"]), allow_pickle=True)
    t, y = z["t"], z["y"] * float(z["scale"])
    dt = float(t[1] - t[0])
    v = jd.measure(t, y, dt, cfg)
    # spike margin (largest residual / threshold)
    q = max(1, int(1.0 / a["analysis_fs"] / dt))
    yy = y[:y.size // q * q].reshape(-1, q).mean(axis=1); d = dt * q
    per = 1.0 / (v["ripple_freq"] * d)
    ys = jd._movavg(yy, max(1, int(round(per / a["smooth_div"]))))
    edges = np.round(np.arange(0, yy.size - per + 1, per)).astype(int)
    pp = np.array([np.ptp(ys[e:e + int(round(per))]) for e in edges])
    rs = yy - ys
    sig = 1.4826 * float(np.median(np.abs(rs - np.median(rs))))
    thr = max(a["spike_sigma"] * sig, a["spike_min_ripple_frac"] * float(np.median(pp)))
    v["spk_ratio"] = float(np.abs(rs).max() / thr)
    v["max_A"], v["min_A"] = float(y.max()), float(y.min())
    v["raw_max_V"] = float(z["y"].max()); v["offset"] = float(z["offset"]); v["gain"] = float(z["gain"])
    v["n_at_max"] = int((z["y"] >= z["y"].max() - 1e-9).sum())
    v["seq"] = r["순번"]; v["verdict"] = r["판정"]
    res["OK" if r["판정"] == "OK" else "NG"].append(v)

def line(v):
    return " ".join(f"{v.get(k, float('nan')):8.3f}" for k in keys)
print("seq vd  " + " ".join(f"{k[:8]:>8s}" for k in keys) + "  rawmaxV  n@max offset")
for g in ("OK", "NG"):
    for v in res[g]:
        print(f"{v['seq']} {v['verdict']:3s}" + line(v) + f"  {v['raw_max_V']:7.3f} {v['n_at_max']:5d} {v['offset']:6.2f}")
print()
print("OK stats (n=%d)" % len(res["OK"]))
print(f"{'item':14s} {'min':>8s} {'p5':>8s} {'median':>8s} {'mean':>8s} {'std':>8s} {'p95':>8s} {'max':>8s}")
for k in keys:
    x = np.array([v.get(k, np.nan) for v in res["OK"]], float); x = x[np.isfinite(x)]
    print(f"{k:14s} {x.min():8.3f} {np.percentile(x,5):8.3f} {np.median(x):8.3f} {x.mean():8.3f} {x.std(ddof=1):8.3f} {np.percentile(x,95):8.3f} {x.max():8.3f}")
