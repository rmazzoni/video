"""triage_review.py - decide WHICH clips a human must check when there are thousands.
Reads <data>/review.csv, flags risky clips, writes:
  review_priority.csv   only the flagged clips + a random audit sample, worst first  (open this one and fix 'text' / set keep=0 in review.csv by id)
  triage_summary.txt    counts per flag
Flags (all simple, no model needed):
  low_prob   min_word_prob < --min_prob (default 0.55): Whisper doubted a word
  rate       wpm outside median +/- 2.5 robust sigmas: probably a transcription error, a rushed/dragged read, or a false start
  digits     text contains digits: the spoken form may differ (frontend.normalize handles most)
  caps       an ALL-CAPS word or a name-like acronym: check pronunciation/spelling
  short      dur < --min_dur
  repeat     the same word twice in a row ("il il"): a false start or a Whisper loop
Optionally auto-drops the worst: --drop_low_prob 0.30 sets keep=0 in review.csv for clips with min_word_prob below that value.
  python triage_review.py --data D:/voice/data/it_news [--audit 0.05] [--drop_low_prob 0.30]
Pure Python, standard library only.
"""
import argparse, csv, random, re, statistics
from pathlib import Path

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--data", required=True)
    ap.add_argument("--min_prob", type=float, default=0.55)
    ap.add_argument("--min_dur", type=float, default=3.0)
    ap.add_argument("--audit", type=float, default=0.05, help="fraction of UNflagged clips added as a random audit sample")
    ap.add_argument("--drop_low_prob", type=float, default=0.0, help="auto keep=0 below this min_word_prob (0 = off)")
    a = ap.parse_args()
    d = Path(a.data)
    rows = list(csv.DictReader(open(d / "review.csv", encoding="utf-8-sig")))
    fields = list(rows[0].keys())
    wpm = [float(r["wpm"]) for r in rows if float(r["wpm"]) > 0]
    med = statistics.median(wpm)
    mad = statistics.median([abs(x - med) for x in wpm]) * 1.4826 or 1.0
    flags_of = {}
    for r in rows:
        f = []
        if float(r["min_word_prob"]) < a.min_prob: f.append("low_prob")
        if abs(float(r["wpm"]) - med) > 2.5 * mad: f.append("rate")
        if re.search(r"\d", r["text"]): f.append("digits")
        if re.search(r"\b[A-Z]{2,}\b", r["text"]): f.append("caps")
        if float(r["dur"]) < a.min_dur: f.append("short")
        if re.search(r"\b(\w+)\s+\1\b", r["text"], re.IGNORECASE): f.append("repeat")
        flags_of[r["id"]] = f
    dropped = 0
    if a.drop_low_prob > 0:
        for r in rows:
            if r["keep"].strip() == "1" and float(r["min_word_prob"]) < a.drop_low_prob:
                r["keep"] = "0"; dropped += 1
        with open(d / "review.csv", "w", newline="", encoding="utf-8-sig") as fh:
            w = csv.DictWriter(fh, fieldnames=fields); w.writeheader(); w.writerows(rows)
    flagged = [r for r in rows if flags_of[r["id"]]]
    rest = [r for r in rows if not flags_of[r["id"]]]
    audit = random.Random(1234).sample(rest, int(len(rest) * a.audit)) if rest else []
    def score(r):
        f = flags_of[r["id"]]
        return -(("low_prob" in f) * 3 + ("rate" in f) * 2 + ("repeat" in f) * 2 + ("short" in f) + ("digits" in f) + ("caps" in f)), float(r["min_word_prob"])
    out = sorted(flagged, key=score) + audit
    with open(d / "review_priority.csv", "w", newline="", encoding="utf-8-sig") as fh:
        w = csv.writer(fh); w.writerow(fields + ["flags"])
        for r in out:
            w.writerow([r[k] for k in fields] + [" ".join(flags_of[r["id"]]) or "audit"])
    counts = {}
    for f in flags_of.values():
        for x in f: counts[x] = counts.get(x, 0) + 1
    hours = sum(float(r["dur"]) for r in rows) / 3600
    txt = ["clips %d (%.2f h); median wpm %.0f, robust sigma %.1f" % (len(rows), hours, med, mad),
           "flagged %d (%.0f%%), audit sample %d, auto-dropped %d" % (len(flagged), 100 * len(flagged) / len(rows), len(audit), dropped)]
    txt += ["  %-9s %d" % (k, v) for k, v in sorted(counts.items(), key=lambda kv: -kv[1])]
    (d / "triage_summary.txt").write_text("\n".join(txt), encoding="utf-8")
    print("\n".join(txt)); print("review these:", d / "review_priority.csv")

if __name__ == "__main__":
    main()
