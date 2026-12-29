"""Read-only: print current key settings and test PANEL_SETUP? size."""
from lecroy_vicp import LeCroyScope

Q = ["C4:VOLT_DIV?", "C4:OFFSET?", "C4:COUPLING?", "C4:ATTENUATION?", "C4:TRACE?",
     "TIME_DIV?", "TRIG_DELAY?", "TRIG_MODE?", "TRIG_SELECT?", "C4:TRIG_LEVEL?",
     "C4:TRIG_SLOPE?", "C4:TRIG_COUPLING?", "MEMORY_SIZE?", "BANDWIDTH_LIMIT?",
     "C1:TRACE?", "C2:TRACE?", "C3:TRACE?"]
with LeCroyScope() as sc:
    for q in Q:
        try:
            print(f"{q:20s} {sc.query(q)}")
        except Exception as e:
            print(q, "ERR", e)
    print("CMR?", sc.query("CMR?"))
    sc.write("PANEL_SETUP?")
    blob = sc.read_raw()
    print("PANEL_SETUP? bytes:", len(blob), blob[:60])
