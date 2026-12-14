"""make_blind_set.py - level-match and anonymize test renders for a blind listening test.
  pip install soundfile numpy pyloudnorm soxr
Input folder: files named  <system>__<scriptid>.wav   e.g.  elevenlabs__it.wav, voxcpm_lora__it.wav, qwen_zero__en.wav
Usage: python make_blind_set.py --in D:/voice/eval/renders --out D:/voice/eval/blind
Output: blind/<code>.wav (48 kHz, 24-bit, all at -20 LUFS integrated, peak <= -3 dBFS), key.csv (keep it closed!), scores.csv
Play the files in VLC, in the shuffled order of scores.csv.
"""
import argparse, csv, random
from pathlib import Path
import numpy as np, soundfile as sf, soxr, pyloudnorm as pyln

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--in", dest="inp", required=True); ap.add_argument("--out", required=True)
    a = ap.parse_args(); out = Path(a.out); out.mkdir(parents=True, exist_ok=True)
    files = sorted(Path(a.inp).glob("*__*.wav")); rnd = random.Random(); rnd.shuffle(files)
    key, score = [], []
    for i, f in enumerate(files, 1):
        y, sr = sf.read(str(f), dtype="float32")
        if y.ndim > 1: y = y.mean(axis=1)
        if sr != 48000: y = soxr.resample(y, sr, 48000, quality="VHQ")
        y = y.astype(np.float64)
        loud = pyln.Meter(48000).integrated_loudness(y)
        y = y * 10 ** ((-20.0 - loud) / 20)
        peak = np.max(np.abs(y)); lim = 10 ** (-3 / 20)
        if peak > lim: y = y * (lim / peak)
        code = "T%02d" % i
        sf.write(str(out / (code + ".wav")), y.astype(np.float32), 48000, subtype="PCM_24")
        system, script = f.stem.split("__", 1)
        key.append([code, system, script]); score.append([code, script, "", "", "", "", "", ""])
    with open(out / "key.csv", "w", newline="") as fh: csv.writer(fh).writerows([["code", "system", "script"]] + key)
    with open(out / "scores.csv", "w", newline="") as fh:
        csv.writer(fh).writerows([["code", "script", "naturalness_1to5", "likeness_1to5", "names_numbers_1to5", "artifacts_count", "would_publish_yes_no", "notes"]] + score)
    print(len(files), "files ->", out)

if __name__ == "__main__":
    main()
