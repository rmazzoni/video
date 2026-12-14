"""auto_metrics.py - objective checks on every render: word errors (Whisper), speech rate, optional speaker similarity.
  pip install faster-whisper jiwer soundfile numpy
  optional similarity: pip install speechbrain torch torchaudio
Usage: python auto_metrics.py --renders D:/voice/eval/renders --texts D:/voice/eval/texts --ref D:/voice/data/it_news/clips/c0100.wav
  texts/it.txt and texts/en.txt hold the SPOKEN (normalized) test scripts.  Untested; WER is a sanity check, not a quality score.
"""
import argparse, csv, re
from pathlib import Path
import soundfile as sf, jiwer
from faster_whisper import WhisperModel

def norm(s): return re.sub(r"\s+", " ", re.sub(r"[^\w\s]", " ", s.lower())).strip()

def main():
    ap = argparse.ArgumentParser(); ap.add_argument("--renders", required=True); ap.add_argument("--texts", required=True); ap.add_argument("--ref")
    a = ap.parse_args()
    asr = WhisperModel("large-v3", device="cuda", compute_type="float16")
    sim = None
    if a.ref:
        import torch, torchaudio
        from speechbrain.inference.speaker import EncoderClassifier
        enc = EncoderClassifier.from_hparams(source="speechbrain/spkrec-ecapa-voxceleb")
        def emb(p):
            y, sr = torchaudio.load(p); y = torchaudio.functional.resample(y.mean(0, keepdim=True), sr, 16000)
            return torch.nn.functional.normalize(enc.encode_batch(y).squeeze(), dim=0)
        ref = emb(a.ref); sim = lambda p: float(torch.dot(ref, emb(p)))
    rows = []
    for f in sorted(Path(a.renders).glob("*__*.wav")):
        system, script = f.stem.split("__", 1)
        truth = norm((Path(a.texts) / (script + ".txt")).read_text(encoding="utf-8"))
        segs, _ = asr.transcribe(str(f), language=script[:2], condition_on_previous_text=False)
        hyp = norm(" ".join(s.text for s in segs))
        dur = sf.info(str(f)).duration
        rows.append([system, script, round(jiwer.wer(truth, hyp) * 100, 1), round(len(truth.split()) / dur * 60), round(sim(str(f)), 3) if sim else ""])
    with open("auto_metrics.csv", "w", newline="") as fh:
        csv.writer(fh).writerows([["system", "script", "WER_pct", "wpm", "speaker_sim"]] + rows)
    for r in rows: print(r)

if __name__ == "__main__":
    main()
