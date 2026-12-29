"""Step 1: grab one waveform from the scope, print stats, save .npz + .png.

usage:  python step1_capture.py [--ch C4] [--ip 192.168.1.51] [--points 0]
"""
import argparse
import time
from datetime import datetime
from pathlib import Path

import numpy as np

from lecroy_vicp import LeCroyScope

ap = argparse.ArgumentParser()
ap.add_argument("--ip", default="192.168.1.51")
ap.add_argument("--ch", default="C4")
ap.add_argument("--points", type=int, default=0, help="max points to transfer (0 = all)")
args = ap.parse_args()

out = Path(__file__).parent / "captures"
out.mkdir(exist_ok=True)

with LeCroyScope(args.ip) as sc:
    print("IDN       :", sc.query("*IDN?"))
    print(f"{args.ch} trace  :", sc.query(f"{args.ch}:TRACE?"))
    print(f"{args.ch} V/div  :", sc.query(f"{args.ch}:VOLT_DIV?"))
    print(f"{args.ch} offset :", sc.query(f"{args.ch}:OFFSET?"))
    print("Time/div  :", sc.query("TIME_DIV?"))
    print("Trig mode :", sc.query("TRIG_MODE?"))
    print("Trig src  :", sc.query("TRIG_SELECT?"))

    sparse = 0
    if args.points:
        sc.set_transfer(0, 0, 0)
        full = int(float(sc.query(f"{args.ch}:INSPECT? WAVE_ARRAY_COUNT").split(":")[-1].strip('" ')))
        sparse = max(1, full // args.points)
    sc.set_transfer(sparsing=sparse, num_points=0)

    t0 = time.perf_counter()
    t, y, info = sc.get_waveform(args.ch)
    dt_xfer = time.perf_counter() - t0

print(f"\npoints={info['n']:,}  fs={info['fs']/1e6:.3f} MS/s  span={t[-1]-t[0]:.6g} {info['hunit']}"
      f"  transfer={dt_xfer*1000:.0f} ms")
print(f"unit={info['vunit']}  min={y.min():.5g}  max={y.max():.5g}  mean={y.mean():.5g}"
      f"  rms={np.sqrt(np.mean(y**2)):.5g}  p-p={np.ptp(y):.5g}")

stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
np.savez(out / f"{args.ch}_{stamp}.npz", t=t, y=y, **{k: v for k, v in info.items()})

import matplotlib
matplotlib.use("Agg")
import matplotlib.pyplot as plt
fig, ax = plt.subplots(figsize=(12, 4))
step = max(1, y.size // 200_000)
ax.plot(t[::step], y[::step], lw=0.6)
ax.set_xlabel(f"time [{info['hunit']}]")
ax.set_ylabel(f"{args.ch} [{info['vunit']}]")
ax.set_title(f"{info['instrument']} {args.ch}  {stamp}")
ax.grid(alpha=0.3)
fig.tight_layout()
png = out / f"{args.ch}_{stamp}.png"
fig.savefig(png, dpi=110)
print("saved:", png)
