"""Backup / restore / apply scope settings.

- The ORIGINAL settings are saved once into settings/original_* and never overwritten
  (unless --force), so they can always be restored.
- Full panel (PANEL_SETUP, VBScript text) + key settings (JSON) are both saved.

CLI:
    python scope_settings.py show
    python scope_settings.py backup [--force]
    python scope_settings.py apply       # backup (if missing) + inspection settings
    python scope_settings.py restore     # restore the original settings
"""
import json
import sys
import time
from datetime import datetime
from pathlib import Path

from lecroy_vicp import LeCroyScope

CH = "C4"
DIR = Path(__file__).parent / "settings"
PANEL_FILE = DIR / "original_panel.lss"
KEY_FILE = DIR / "original_key.json"

# key settings: name -> (query, set-command template)
KEYS = {
    "vdiv":      (f"{CH}:VOLT_DIV?",     f"{CH}:VOLT_DIV {{}}"),
    "offset":    (f"{CH}:OFFSET?",       f"{CH}:OFFSET {{}}"),
    "coupling":  (f"{CH}:COUPLING?",     f"{CH}:COUPLING {{}}"),
    "tdiv":      ("TIME_DIV?",           "TIME_DIV {}"),
    "tdelay":    ("TRIG_DELAY?",         "TRIG_DELAY {}"),
    "trig_sel":  ("TRIG_SELECT?",        "TRIG_SELECT {}"),
    "trig_lvl":  (f"{CH}:TRIG_LEVEL?",   f"{CH}:TRIG_LEVEL {{}}"),
    "trig_slope": (f"{CH}:TRIG_SLOPE?",  f"{CH}:TRIG_SLOPE {{}}"),
    "trig_cpl":  (f"{CH}:TRIG_COUPLING?", f"{CH}:TRIG_COUPLING {{}}"),
    "msize":     ("MEMORY_SIZE?",        "MEMORY_SIZE {}"),
    "trig_mode": ("TRIG_MODE?",          "TRIG_MODE {}"),   # keep last: sets run state
}

# settings used for inspection
INSPECTION = {
    "coupling": "D1M",      # DC 1 MOhm: keep the DC (mean current) component
    "vdiv": "1.5",
    "offset": "0",          # re-centred on the signal afterwards by auto_center()
    "tdiv": "10E-3",        # 100 ms window = 5 cycles of 50 Hz
    "tdelay": "0",
    "trig_sel": f"EDGE,SR,{CH},HT,OFF",
    "trig_cpl": "AC",       # trigger path AC-coupled: 0 V level crosses the ripple even with DC input
    "trig_lvl": "0",
    "trig_slope": "POS",
    "trig_mode": "NORM",
}
SCREEN_DIV = 4              # vertical divisions above/below centre


def read_keys(sc):
    return {k: sc.query(q) for k, (q, _) in KEYS.items()}


def backup(sc, force=False):
    DIR.mkdir(exist_ok=True)
    if KEY_FILE.exists() and PANEL_FILE.exists() and not force:
        print(f"original backup already exists ({KEY_FILE.name}) - kept as is")
        return False
    if force and KEY_FILE.exists():           # keep the old one, just in case
        stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
        KEY_FILE.rename(DIR / f"original_key_{stamp}.json")
        PANEL_FILE.rename(DIR / f"original_panel_{stamp}.lss")
    keys = read_keys(sc)
    sc.write("PANEL_SETUP?")
    panel = sc.read_raw()
    PANEL_FILE.write_bytes(panel)
    KEY_FILE.write_text(json.dumps({"saved": datetime.now().isoformat(timespec="seconds"),
                                    "idn": sc.query("*IDN?"), "keys": keys},
                                   indent=2, ensure_ascii=False), encoding="utf-8")
    print(f"original settings saved -> {DIR}")
    return True


def _clean(v: str) -> str:
    """'800E-3 V' -> '800E-3' for re-sending."""
    return v.replace(" V", "").replace(" S", "").strip()


def apply_settings(sc, values: dict):
    for k, v in values.items():
        sc.write(KEYS[k][1].format(_clean(v)))
    sc.query("*OPC?")


def _acquire(sc):
    """One new acquisition (forced if no trigger within 1 s) -> (y, triggered)."""
    sc.query("INR?")
    sc.query("ARM;WAIT 1;*OPC?")
    trig = bool(int(sc.query("INR?")) & 1)
    if not trig:
        sc.query("FORCE_TRIGGER;WAIT 1;*OPC?")
    _, y, _ = sc.get_waveform(CH)
    return y, trig


def auto_center(sc, tries=4):
    """With DC coupling the signal sits at its DC level: move OFFSET so the
    waveform is centred on screen (screen centre = -OFFSET). The motor must be
    running. Returns a short Korean message."""
    vdiv = float(_clean(sc.query(f"{CH}:VOLT_DIV?")))
    msize = float(sc.query("MEMORY_SIZE?"))
    sc.set_transfer(sparsing=max(1, int(msize // 50_000)))
    try:
        for _ in range(tries):
            ofs = float(_clean(sc.query(f"{CH}:OFFSET?")))
            y, _ = _acquire(sc)
            mid = (float(y.max()) + float(y.min())) / 2
            span = float(y.max() - y.min())
            if abs(mid + ofs) < 0.5 * vdiv:                     # already centred
                break
            new = round(-mid, 2)
            sc.write(f"{CH}:OFFSET {new}")
            sc.query("*OPC?")
        ofs = float(_clean(sc.query(f"{CH}:OFFSET?")))
        msg = f"오프셋 {ofs:+.2f} V (화면 중심 {0.0 - ofs:.2f} V)"
        if span > 2 * SCREEN_DIV * vdiv * 0.95:
            msg += " - 신호가 화면보다 큼: V/div 키울 것"
        return msg
    finally:
        sc.set_transfer(0, 0, 0)
        sc.write(f"TRIG_MODE {INSPECTION['trig_mode']}")


def apply_inspection(sc):
    backup(sc)                       # never lose the original
    apply_settings(sc, INSPECTION)
    msg = auto_center(sc)
    print("inspection settings applied:", msg)
    return msg


def restore(sc):
    if not KEY_FILE.exists():
        raise FileNotFoundError("no original backup found")
    orig = json.loads(KEY_FILE.read_text(encoding="utf-8"))["keys"]
    if PANEL_FILE.exists():
        blob = PANEL_FILE.read_bytes()
        p = blob.find(b"#9")
        sc.sock.settimeout(30)
        sc.write(b"PANEL_SETUP " + blob[p:])
        time.sleep(1.0)
        sc.query("*OPC?")
        sc.sock.settimeout(10)
    # verify key settings, fix any that differ
    # keys added after the backup was made (e.g. trig_cpl) are restored by the panel above
    keys = [k for k in KEYS if k in orig]
    apply_order = [k for k in keys if k != "trig_mode"] + ["trig_mode"]
    now = read_keys(sc)
    diff = {k: orig[k] for k in apply_order if now[k] != orig[k]}
    if diff:
        apply_settings(sc, diff)
        now = read_keys(sc)
    bad = {k: (now[k], orig[k]) for k in keys if now[k] != orig[k]}
    if bad:
        print("WARNING - not restored:", bad)
    else:
        print("original settings restored and verified")
    return not bad


def show(sc):
    for k, v in read_keys(sc).items():
        print(f"  {k:11s} {v}")


if __name__ == "__main__":
    cmd = sys.argv[1] if len(sys.argv) > 1 else "show"
    with LeCroyScope() as sc:
        if cmd == "backup":
            backup(sc, force="--force" in sys.argv)
        elif cmd == "apply":
            apply_inspection(sc)
        elif cmd == "restore":
            restore(sc)
        show(sc)
