"""gpu_info.py - list GPUs, suggest a training profile, and log VRAM/temperature while a job runs. Standard library only.
  python gpu_info.py                      # table of GPUs (index, name, total/used/free MiB, temp, power)
  python gpu_info.py --json               # same as JSON (what a GUI should parse)
  python gpu_info.py --watch 5 --csv D:/voice/runs/vram_log.csv    # sample every 5 s, print PEAK memory.used when you press Ctrl-C
Uses nvidia-smi (installed with the NVIDIA driver). nvidia-smi on Windows GeForce cards does NOT show the GDDR6X memory-junction
temperature (the 3090's number is only in HWiNFO); this script logs GPU core temperature only.
Pick a card by NAME or UUID, not by index: CUDA's default device order can differ from nvidia-smi's unless CUDA_DEVICE_ORDER=PCI_BUS_ID is set.
CUDA_VISIBLE_DEVICES accepts a UUID (GPU-xxxx...), which is unambiguous.
"""
import argparse, csv, json, subprocess, sys, time

Q = "index,name,memory.total,memory.used,memory.free,temperature.gpu,power.draw,utilization.gpu,pci.bus_id,uuid"

def role(name):
    """DOPPIO default roles: the 3090 trains, the 4080 SUPER runs inference / A-B renders / transcription."""
    n = name.upper()
    if "3090" in n: return "train"
    if "4080" in n: return "inference"
    return ""

def query():
    try:
        out = subprocess.run(["nvidia-smi", "--query-gpu=" + Q, "--format=csv,noheader,nounits"], capture_output=True, text=True, check=True).stdout
    except (FileNotFoundError, PermissionError, subprocess.CalledProcessError):
        sys.exit("nvidia-smi not found: install/repair the NVIDIA driver (it ships nvidia-smi) or add its folder to PATH")
    gpus = []
    for line in out.strip().splitlines():
        p = [x.strip() for x in line.split(",")]
        def num(s):
            try: return float(s)
            except ValueError: return None
        total = num(p[2]) or 0
        gpus.append({"index": int(p[0]), "name": p[1], "total_mib": total, "used_mib": num(p[3]), "free_mib": num(p[4]),
                     "temp_c": num(p[5]), "power_w": num(p[6]), "util_pct": num(p[7]), "bus_id": p[8], "uuid": p[9] if len(p) > 9 else "",
                     "suggested_profile": "3090" if total >= 22000 else "4080",
                     "default_role": role(p[1])})
    return gpus

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--json", action="store_true"); ap.add_argument("--watch", type=float, default=0.0); ap.add_argument("--csv", default="")
    ap.add_argument("--gpu", type=int, default=-1, help="only log this index")
    a = ap.parse_args()
    if not a.watch:
        g = query()
        if a.json:
            print(json.dumps(g, indent=1)); return
        for x in g:
            print("GPU %d  %-28s %6.0f MiB total  %6.0f used  %6.0f free  %s C  %s W  profile=%s  role=%s  %s" % (x["index"], x["name"], x["total_mib"], x["used_mib"] or 0, x["free_mib"] or 0, x["temp_c"], x["power_w"], x["suggested_profile"], x["default_role"] or "-", x["uuid"]))
        return
    peak, fh, wr = {}, None, None
    if a.csv:
        fh = open(a.csv, "w", newline=""); wr = csv.writer(fh); wr.writerow(["time", "index", "used_mib", "temp_c", "power_w", "util_pct"])
    try:
        while True:
            for x in query():
                if a.gpu >= 0 and x["index"] != a.gpu: continue
                peak[x["index"]] = max(peak.get(x["index"], 0), x["used_mib"] or 0)
                if wr: wr.writerow([time.strftime("%H:%M:%S"), x["index"], x["used_mib"], x["temp_c"], x["power_w"], x["util_pct"]]); fh.flush()
                print("%s GPU%d used %6.0f MiB (peak %6.0f) %s C" % (time.strftime("%H:%M:%S"), x["index"], x["used_mib"] or 0, peak[x["index"]], x["temp_c"]), end="\r")
            time.sleep(a.watch)
    except KeyboardInterrupt:
        print("\nPEAK memory.used (MiB):", peak)

if __name__ == "__main__":
    main()
