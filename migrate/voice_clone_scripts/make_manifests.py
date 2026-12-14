"""make_manifests.py - turn the reviewed review.csv into training manifests (built for hours of audio).
  pip install soundfile soxr
Usage:
  python make_manifests.py --data D:/voice/data/it_news --lang it --target voxcpm
  python make_manifests.py --data D:/voice/data/it_news --lang it --target voxcpm --subset_hours 2      # nested subset for the data-scaling test
  python make_manifests.py --data D:/voice/data/it_news --lang it --target voxcpm --max_dur 12          # 16 GB fallback: drop the longest clips
  python make_manifests.py --data D:/voice/data/it_news --lang it --target qwen
Writes train_<target>[_h<H>].jsonl, val_<target>.jsonl and manifest_stats.json next to review.csv.

Changes versus rtx4090_scripts/make_manifests.py:
  * validation = whole BLOCKS of consecutive clips (default 10), capped at --val_max clips, so neighbours of a val clip are not all in train
  * ref_audio is picked only from TRAIN clips of 4-12 s (never from validation)
  * --min_dur/--max_dur filters; --subset_hours picks blocks spread evenly over the whole recording (same val set every time)
  * prints steps per epoch for the effective batch of 16 (the number that sets num_iters in the config)
  * Qwen 24 kHz copies are made only for clips actually used, and skipped if they already exist
Transcripts are normalized with frontend.normalize() so numbers etc. are spelled out the way he says them.
"""
import argparse, csv, json, math, random
from pathlib import Path
from frontend import normalize

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True); ap.add_argument("--lang", default="it")
    ap.add_argument("--target", choices=["voxcpm", "qwen"], required=True)
    ap.add_argument("--min_dur", type=float, default=3.0); ap.add_argument("--max_dur", type=float, default=14.0)
    ap.add_argument("--val_frac", type=float, default=0.03); ap.add_argument("--val_max", type=int, default=120)
    ap.add_argument("--block", type=int, default=10, help="clips per block for the train/val split")
    ap.add_argument("--subset_hours", type=float, default=0.0, help="0 = use all train clips")
    ap.add_argument("--ref_frac", type=float, default=0.4)          # VoxCPM: share of rows that carry a ref_audio
    ap.add_argument("--eff_batch", type=int, default=16)
    a = ap.parse_args()
    d = Path(a.data)
    rows = [r for r in csv.DictReader(open(d / "review.csv", encoding="utf-8-sig")) if r["keep"].strip() == "1"]
    n_all = len(rows)
    rows = [r for r in rows if a.min_dur <= float(r["dur"]) <= a.max_dur]
    rnd = random.Random(1234)
    blocks = [rows[i:i + a.block] for i in range(0, len(rows), a.block)]
    idx = list(range(len(blocks))); rnd.shuffle(idx)
    n_val_blocks = max(1, min(a.val_max // a.block, int(len(rows) * a.val_frac / a.block + 0.5)))
    val_ids = set(idx[:n_val_blocks])
    val = [r for i in sorted(val_ids) for r in blocks[i]]
    train_blocks = [blocks[i] for i in range(len(blocks)) if i not in val_ids]       # stays in recording order
    if a.subset_hours > 0:                                          # evenly spaced blocks until the hour budget is reached
        tot = sum(float(r["dur"]) for b in train_blocks for r in b)
        want = a.subset_hours * 3600
        if want < tot:
            keep_n = max(1, int(len(train_blocks) * want / tot))
            step = len(train_blocks) / keep_n
            train_blocks = [train_blocks[int(i * step)] for i in range(keep_n)]
    train = [r for b in train_blocks for r in b]
    ref_pool = [r for r in train if 4.0 <= float(r["dur"]) <= 12.0] or train
    tag = ("_h%g" % a.subset_hours) if a.subset_hours > 0 else ""
    if a.target == "qwen":                                          # Qwen3-TTS wants 24 kHz mono copies
        import soundfile as sf, soxr
        (d / "clips24k").mkdir(exist_ok=True)
        for r in train + val:
            o = d / "clips24k" / (r["id"] + ".wav")
            if not o.exists():
                y, sr = sf.read(str(d / "clips" / (r["id"] + ".wav")), dtype="float32")
                sf.write(str(o), soxr.resample(y, sr, 24000, quality="VHQ"), 24000, subtype="PCM_16")
        good = [r for r in train if 5.0 <= float(r["dur"]) <= 10.0] or train
        ref = (d / "clips24k" / (good[len(good) // 2]["id"] + ".wav")).as_posix()
    def item_for(r):
        text = normalize(r["text"], a.lang)
        if a.target == "voxcpm":
            item = {"audio": (d / "clips" / (r["id"] + ".wav")).as_posix(), "text": text, "duration": float(r["dur"])}
            if r["id"] in train_ids and rnd.random() < a.ref_frac:
                other = rnd.choice([x for x in ref_pool if x["id"] != r["id"]])
                item["ref_audio"] = (d / "clips" / (other["id"] + ".wav")).as_posix()
                item["ref_duration"] = float(other["dur"])
            return item
        return {"audio": (d / "clips24k" / (r["id"] + ".wav")).as_posix(), "text": text, "ref_audio": ref}
    train_ids = {r["id"] for r in train}
    out_train = [item_for(r) for r in train]
    out_val = [item_for(r) for r in val]
    for name, items in (("train_%s%s" % (a.target, tag), out_train), ("val_%s" % a.target, out_val)):
        with open(d / (name + ".jsonl"), "w", encoding="utf-8") as f:
            for it in items: f.write(json.dumps(it, ensure_ascii=False) + "\n")
    th = sum(float(r["dur"]) for r in train) / 3600
    spe = math.ceil(len(train) / a.eff_batch)
    stats = {"kept_in_review": n_all, "after_duration_filter": len(rows), "train_clips": len(train), "train_hours": round(th, 3),
             "val_clips": len(val), "steps_per_epoch_at_eff_batch_%d" % a.eff_batch: spe,
             "num_iters_for_1_2_3_epochs": [spe, 2 * spe, 3 * spe], "mean_clip_s": round(th * 3600 / max(1, len(train)), 2)}
    (d / ("manifest_stats%s.json" % tag)).write_text(json.dumps(stats, indent=1))
    print(json.dumps(stats, indent=1))
    if a.target == "qwen":
        print("Qwen next step: finetuning/prepare_data.py on both files (see Qwen3-TTS_Setup_Brief.md section 4.3)")

if __name__ == "__main__":
    main()
