"""render_test.py - render the 2-minute test script with VoxCPM2 (base, or base + LoRA) for the blind test.
Run inside the voxcpm environment, from the folder that holds frontend.py.
  python render_test.py --lang it --out D:/voice/eval/renders/voxcpm_lora__it.wav --lora D:/voice/runs/it_news_r32/step_0000100 --ref D:/voice/data/it_news/ref/ref_news.wav --ref_text "Exact transcript."
  python render_test.py --lang it --out D:/voice/eval/renders/voxcpm_zero__it.wav --ref ... --ref_text ...          (no --lora = zero-shot base model)
Add --noref to test the LoRA without a reference clip. Sketch: check argument names against the installed voxcpm version.
"""
import argparse, re
import numpy as np, soundfile as sf
from voxcpm import VoxCPM
from frontend import normalize

def chunks(text, limit=250):
    sents = re.split(r"(?<=[.!?:;])\s+", text)
    out, cur = [], ""
    for s in sents:
        if cur and len(cur) + len(s) + 1 > limit:
            out.append(cur); cur = s
        else:
            cur = (cur + " " + s).strip()
    return out + ([cur] if cur else [])

ap = argparse.ArgumentParser()
ap.add_argument("--lang", default="it"); ap.add_argument("--out", required=True)
ap.add_argument("--model", default="D:/voice/models/VoxCPM2"); ap.add_argument("--lora")
ap.add_argument("--ref"); ap.add_argument("--ref_text"); ap.add_argument("--noref", action="store_true")
ap.add_argument("--seed", type=int, default=1234); ap.add_argument("--steps", type=int, default=16)
a = ap.parse_args()
m = VoxCPM.from_pretrained(a.model, load_denoiser=False, optimize=False, **({"lora_weights_path": a.lora} if a.lora else {}))
text = normalize(open("test_%s.txt" % a.lang, encoding="utf-8").read(), a.lang)
sr = m.tts_model.sample_rate; pause = np.zeros(int(0.45 * sr), dtype=np.float32); parts = []
for i, c in enumerate(chunks(text)):
    kw = dict(text=c, cfg_value=2.0, inference_timesteps=a.steps, seed=a.seed + i)
    if a.ref and not a.noref:
        kw.update(prompt_wav_path=a.ref, prompt_text=a.ref_text, reference_wav_path=a.ref)
    parts += [np.asarray(m.generate(**kw), dtype=np.float32), pause]
sf.write(a.out, np.concatenate(parts), sr, subtype="PCM_24"); print("wrote", a.out)
