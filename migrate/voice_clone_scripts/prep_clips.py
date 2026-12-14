"""prep_clips.py - cut Roberto's LONG raw recordings (hours) into training clips + a review sheet.
Windows 11, Python 3.10-3.12.   pip install faster-whisper soundfile numpy soxr
(faster-whisper on GPU needs the CUDA 12 cuBLAS/cuDNN DLLs; Integration Engineer can sort that out.)

Changes versus rtx4090_scripts/prep_clips.py (long-file version):
  * Each source file is processed in SEGMENTS of --segment_min minutes (default 20), cut at the quietest
    moment near the segment end, so RAM stays small and a 5-hour file never sits in memory.
  * RESUMABLE: progress is stored in <out>/prep_progress.json and review.csv is appended after every segment.
    Re-run the same command after a crash or a Ctrl-C and it continues where it stopped.
  * Neighbour look-ups use word indexes (the old version was quadratic on long files).
  * --prompt gives Whisper a list of names/acronyms (initial_prompt) to help proper nouns. Optional, effect unverified.
  * Prints hours kept/dropped and a clip-length summary at the end.

Usage:
  python prep_clips.py --in D:/voice/raw --out D:/voice/data/it_news --lang it
  python prep_clips.py --in D:/voice/raw/session1.wav --out D:/voice/data/it_news --segment_min 15 --prompt "Meloni, Tajani, Mattarella, Zelensky, ISEE, BTP"
Output:
  <out>/clips/*.wav     source sample rate, PCM_24 unless the source is another PCM depth; audio is only CUT (mono mixdown if the file is stereo)
  <out>/review.csv      id, source, start, end, dur, wpm, min_word_prob, text, keep   (UTF-8 with BOM, opens in Excel)
Nothing is denoised, leveled, EQ'd or limited. Audio is only sliced. Untested on Roberto's hardware.
"""
import argparse, csv, json, re, time
from pathlib import Path
import numpy as np
import soundfile as sf

SENT_END = re.compile(r"[.!?\u2026][\"\u00bb\u201d')]*$")
SOFT_GAP = 0.25
LEAD, TAIL = 0.15, 0.25          # seconds of room kept around speech; trailing silence stays < 0.5 s
FIELDS = ["id", "source", "start", "end", "dur", "wpm", "min_word_prob", "text", "keep"]


def split_at_largest_gap(words, a, b, max_s):
    """Index j in (a, b] such that words[a:j] is 2..max_s seconds long and the pause before words[j] is the largest."""
    best, bi = -1.0, None
    for j in range(a + 1, b + 1):
        left = words[j - 1]["end"] - words[a]["start"]
        gap = words[j]["start"] - words[j - 1]["end"]
        if 2.0 <= left <= max_s and gap > best:
            best, bi = gap, j
    return bi


def build_clips(words, min_s=4.0, max_s=14.0):
    """Return a list of (first_word_index, last_word_index). Clips end at a sentence end followed by a pause."""
    clips, n, cur = [], len(words), 0
    for i in range(n):
        w = words[i]
        nxt = words[i + 1] if i + 1 < n else None
        gap = (nxt["start"] - w["end"]) if nxt else 99.0
        dur = w["end"] - words[cur]["start"]
        while dur >= max_s:                          # too long: cut at the biggest pause inside
            bi = split_at_largest_gap(words, cur, i, max_s)
            if bi is None:
                break
            clips.append((cur, bi - 1)); cur = bi
            dur = w["end"] - words[cur]["start"]
        if (dur >= min_s and SENT_END.search(w["word"].strip()) and gap >= SOFT_GAP) or nxt is None:
            clips.append((cur, i)); cur = i + 1
    return [c for c in clips if c[0] <= c[1] and (words[c[1]]["end"] - words[c[0]]["start"]) >= 2.0]


def quiet_point(path, sr, lo_s, hi_s, ch_mix=True):
    """Time (s) of the quietest 50 ms frame between lo_s and hi_s in the file: a safe place to cut a long recording."""
    a = sf.read(str(path), start=int(lo_s * sr), stop=int(hi_s * sr), dtype="float32", always_2d=True)[0]
    x = a.mean(axis=1) if ch_mix else a[:, 0]
    fr = int(0.05 * sr)
    n = len(x) // fr
    if n < 2:
        return hi_s
    rms = np.sqrt((x[: n * fr].reshape(n, fr) ** 2).mean(axis=1))
    k = int(np.argmin(rms))
    return lo_s + (k + 0.5) * fr / sr


def segment_plan(path, seg_s):
    info = sf.info(str(path))
    total, sr = info.frames / info.samplerate, info.samplerate
    cuts, start = [], 0.0
    while start < total - 1.0:
        end = start + seg_s
        if end >= total - 60.0:                      # do not leave a tiny tail segment
            end = total
        else:
            end = quiet_point(path, sr, end - 12.0, end)
        cuts.append((start, end)); start = end
    return cuts, sr, total, info


def next_id(csv_path):
    if not csv_path.exists():
        return 1
    last = 0
    with open(csv_path, encoding="utf-8-sig") as f:
        for r in csv.DictReader(f):
            m = re.match(r"c(\d+)$", r["id"])
            if m:
                last = max(last, int(m.group(1)))
    return last + 1


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--in", dest="inp", required=True, help="a folder of .wav files or one .wav file")
    ap.add_argument("--out", required=True)
    ap.add_argument("--lang", default="it")
    ap.add_argument("--model", default="large-v3")
    ap.add_argument("--device", default="cuda")
    ap.add_argument("--compute_type", default="float16", help="float16 on the 4080/3090; int8_float16 if Whisper itself runs out of memory")
    ap.add_argument("--segment_min", type=float, default=20.0, help="minutes per processing segment")
    ap.add_argument("--min_s", type=float, default=4.0)
    ap.add_argument("--max_s", type=float, default=14.0)
    ap.add_argument("--hard_max_s", type=float, default=16.0, help="clips longer than this are dropped (no usable pause found)")
    ap.add_argument("--prompt", default="", help="names/acronyms for Whisper's initial_prompt (optional)")
    a = ap.parse_args()

    import soxr
    from faster_whisper import WhisperModel

    out = Path(a.out); (out / "clips").mkdir(parents=True, exist_ok=True)
    rev, prog_p = out / "review.csv", out / "prep_progress.json"
    prog = json.loads(prog_p.read_text()) if prog_p.exists() else {}
    src = Path(a.inp)
    files = [src] if src.is_file() else sorted(src.glob("*.wav"))
    if not files:
        raise SystemExit("no .wav files found in %s" % a.inp)
    asr = WhisperModel(a.model, device=a.device, compute_type=a.compute_type)
    n = next_id(rev)
    new_file = not rev.exists()
    dropped_long = dropped_short = 0
    t_all = time.time()
    with open(rev, "a", newline="", encoding="utf-8-sig") as fh:
        wr = csv.DictWriter(fh, fieldnames=FIELDS)
        if new_file:
            wr.writeheader()
        for wav in files:
            cuts, sr, total, info = segment_plan(wav, a.segment_min * 60)
            subtype = info.subtype if info.subtype.startswith("PCM") else "PCM_24"
            done_until = float(prog.get(wav.name, 0.0))
            print("%s: %.1f min, %d segment(s), resume at %.1f s" % (wav.name, total / 60, len(cuts), done_until))
            for si, (t0s, t1s) in enumerate(cuts):
                if t1s <= done_until + 0.01:
                    continue
                t_seg = time.time()
                audio = sf.read(str(wav), start=int(t0s * sr), stop=int(t1s * sr), dtype="float32", always_2d=True)[0]
                mono = audio.mean(axis=1)
                y16 = soxr.resample(mono, sr, 16000, quality="HQ").astype(np.float32)
                segs, _ = asr.transcribe(y16, language=a.lang, word_timestamps=True, vad_filter=True,
                                         condition_on_previous_text=False, beam_size=5,
                                         initial_prompt=(a.prompt or None))
                words = [{"word": w.word, "start": w.start, "end": w.end, "p": w.probability}
                         for s in segs for w in (s.words or [])]
                seg_len = len(mono) / sr
                kept_here = 0
                for i0, i1 in build_clips(words, a.min_s, a.max_s):
                    c = words[i0:i1 + 1]
                    speech = c[-1]["end"] - c[0]["start"]
                    if speech > a.hard_max_s:
                        dropped_long += 1; continue
                    prev_end = words[i0 - 1]["end"] if i0 > 0 else 0.0
                    next_start = words[i1 + 1]["start"] if i1 + 1 < len(words) else seg_len
                    t0 = c[0]["start"] - min(LEAD, max(0.0, (c[0]["start"] - prev_end) / 2))
                    t1 = c[-1]["end"] + min(TAIL, max(0.0, (next_start - c[-1]["end"]) / 2))
                    t0, t1 = max(0.0, t0), min(seg_len, t1)
                    cid = "c%05d" % n; n += 1; kept_here += 1
                    sf.write(str(out / "clips" / (cid + ".wav")), mono[int(t0 * sr):int(t1 * sr)] if audio.shape[1] > 1 else audio[int(t0 * sr):int(t1 * sr), 0], sr, subtype=subtype)
                    wr.writerow({"id": cid, "source": wav.name, "start": round(t0s + t0, 2), "end": round(t0s + t1, 2),
                                 "dur": round(t1 - t0, 2), "wpm": round(len(c) / max(speech, 0.1) * 60),
                                 "min_word_prob": round(min(x["p"] for x in c), 2),
                                 "text": "".join(x["word"] for x in c).strip(), "keep": 1})
                fh.flush()
                prog[wav.name] = t1s
                prog_p.write_text(json.dumps(prog, indent=1))
                print("  segment %d/%d (%.0f-%.0f min): %d clips, %.0f s of compute" % (si + 1, len(cuts), t0s / 60, t1s / 60, kept_here, time.time() - t_seg))
    rows = list(csv.DictReader(open(rev, encoding="utf-8-sig")))
    durs = np.array([float(r["dur"]) for r in rows]) if rows else np.zeros(1)
    print("TOTAL %d clips, %.2f hours kept (mean %.1f s, p5 %.1f s, p95 %.1f s). Dropped: %d over %.0f s. Wall time %.0f min."
          % (len(rows), durs.sum() / 3600, durs.mean(), np.percentile(durs, 5), np.percentile(durs, 95), dropped_long, a.hard_max_s, (time.time() - t_all) / 60))
    print("Next: python triage_review.py --data %s   then fix review.csv, then make_manifests.py" % out)


if __name__ == "__main__":
    main()
