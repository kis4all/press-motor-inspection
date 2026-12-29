"""Temporarily switch trigger to AUTO, grab a few C4 frames, then restore the trigger mode."""
import time
import numpy as np
from lecroy_vicp import LeCroyScope

with LeCroyScope() as sc:
    prev = sc.query("TRIG_MODE?")
    try:
        sc.write("TRIG_MODE AUTO")
        sc.set_transfer(sparsing=20, num_points=0)   # 5 MS/s effective, enough to see shape
        for i in range(3):
            time.sleep(0.5)
            t, y, info = sc.get_waveform("C4")
            print(f"frame{i}: n={info['n']}  min={y.min():.4f}  max={y.max():.4f}  "
                  f"mean={y.mean():.4f}  rms={np.sqrt(np.mean(y**2)):.4f}  std={y.std():.4f} V")
        np.savez("captures/C4_auto_check.npz", t=t, y=y)
    finally:
        sc.write(f"TRIG_MODE {prev}")
        sc.set_transfer(0, 0, 0)
        print("trigger mode restored:", sc.query("TRIG_MODE?"))

print(f"span={t[-1]-t[0]:.6g}s  fs={info['fs']/1e6:.3f} MS/s")
Y = np.abs(np.fft.rfft((y - y.mean()) * np.hanning(y.size)))
f = np.fft.rfftfreq(y.size, info["dt"])
top = np.argsort(Y[1:])[::-1][:8] + 1
print("top FFT peaks [Hz]:", ", ".join(f"{f[k]:.0f}" for k in sorted(top)))

import matplotlib; matplotlib.use("Agg")
import matplotlib.pyplot as plt
fig, ax = plt.subplots(figsize=(12, 4))
ax.plot(t * 1e3, y, lw=0.6); ax.set_xlabel("ms"); ax.set_ylabel("C4 [V]"); ax.grid(alpha=.3)
ax.set_title("C4 AUTO trigger check"); fig.tight_layout(); fig.savefig("captures/C4_auto_check.png", dpi=110)
