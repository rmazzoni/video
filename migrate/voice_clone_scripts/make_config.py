"""make_config.py - write a VoxCPM2 LoRA training YAML sized for the card you will use, from the manifest size.
  python make_config.py --data D:/voice/data/it_news --train train_voxcpm.jsonl --epochs 2 --run it_news_r32          # default profile: 3090 (24 GB)
  python make_config.py --profile 3090x --data D:/voice/data/it_news --train train_voxcpm.jsonl --epochs 2 --run it_news_r32_4x4
  python make_config.py --profile 4080 --data D:/voice/data/it_news --train train_voxcpm_h2.jsonl --epochs 2 --run it_news_h2_r32   # 16 GB profile
Profiles (micro-batch x accumulation, effective batch 16 in all of them):
  4080   16 GB: batch_size 1, grad_accum 16   (the only combination one independent user got to train on a 16 GB card; see the plan, section 4)
  3090   DEFAULT. 24 GB card, headless (monitors on the 4080 SUPER, recommended) or not: batch_size 2, grad_accum 8.  UNVERIFIED.
  3090x  headless 3090, bigger micro-batch: batch_size 4, grad_accum 4.  UNVERIFIED; if it runs out of memory use 3090.
Validation: by default NO val_manifest is written (the training script's inline validation also renders audio, which costs VRAM, and it
also runs at step 0 and at the last step). Judge checkpoints afterwards (render + WER + speaker similarity). Use --with_val on the 3090 profiles.
Step maths: steps per epoch = ceil(train_clips / 16); num_iters = epochs x that. A checkpoint is saved about every quarter epoch.
Writes <data>/conf/<run>.yaml and prints the launch commands. Standard library only.
"""
import argparse, math
from pathlib import Path

PROFILES = {"4080": (1, 16), "3090": (2, 8), "3090x": (4, 4)}

def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--profile", choices=list(PROFILES), default="3090", help="default 3090 (24 GB); use 4080 for the 16 GB card")
    ap.add_argument("--data", required=True); ap.add_argument("--train", default="train_voxcpm.jsonl"); ap.add_argument("--val", default="val_voxcpm.jsonl")
    ap.add_argument("--pretrained", default="D:/voice/models/VoxCPM2"); ap.add_argument("--runs", default="D:/voice/runs")
    ap.add_argument("--run", required=True); ap.add_argument("--epochs", type=float, default=2.0)
    ap.add_argument("--rank", type=int, default=32); ap.add_argument("--lr", type=float, default=1e-4)
    ap.add_argument("--max_batch_tokens", type=int, default=8192); ap.add_argument("--grad_clip", type=float, default=1.0)
    ap.add_argument("--with_val", action="store_true")
    a = ap.parse_args()
    d = Path(a.data)
    n = sum(1 for _ in open(d / a.train, encoding="utf-8"))
    bs, acc = PROFILES[a.profile]
    spe = math.ceil(n / (bs * acc))
    iters = max(20, int(round(a.epochs * spe)))
    save = max(10, spe // 4)
    warm = max(5, iters // 10)
    save_path = "%s/%s" % (a.runs, a.run)
    yml = [
        "pretrained_path: %s" % a.pretrained,
        "train_manifest: %s" % (d / a.train).as_posix(),
        "val_manifest: %s" % ((d / a.val).as_posix() if a.with_val else '""'),
        "sample_rate: 16000          # encoder rate, NOT the 48 kHz output",
        "out_sample_rate: 48000",
        "batch_size: %d" % bs,
        "grad_accum_steps: %d        # effective batch %d" % (acc, bs * acc),
        "num_workers: 2",
        "preprocessing_num_workers: 4",
        "num_iters: %d              # %.1f epochs of %d clips (%d steps per epoch)" % (iters, a.epochs, n, spe),
        "max_steps: %d" % iters,
        "log_interval: 5",
        "valid_interval: %d" % (save if a.with_val else 10 ** 6),
        "save_interval: %d          # about every quarter epoch; pick the checkpoint by ear/metrics, not by the last one" % save,
        "learning_rate: %g" % a.lr,
        "weight_decay: 0.01",
        "warmup_steps: %d" % warm,
        "max_batch_tokens: %d       # per-sample cap = max_batch_tokens // batch_size; the log prints how many clips it filtered" % a.max_batch_tokens,
        "max_grad_norm: %g          # 0 disables; 1.0 guards against a few bad clips (my suggestion, effect unverified)" % a.grad_clip,
        "save_path: %s" % save_path,
        "tensorboard: %s/logs" % save_path,
        "lambdas:", "  loss/diff: 1.0", "  loss/stop: 1.0",
        "lora:", "  enable_lm: true", "  enable_dit: true", "  enable_proj: false",
        "  r: %d" % a.rank, "  alpha: %d" % a.rank, "  dropout: 0.0",
    ]
    out = d / "conf"; out.mkdir(exist_ok=True)
    p = out / (a.run + ".yaml"); p.write_text("\n".join(yml) + "\n", encoding="utf-8")
    print("wrote", p)
    print("%d clips -> %d steps per epoch -> num_iters %d, checkpoint every %d steps" % (n, spe, iters, save))
    print("\nlaunch (PowerShell, from the VoxCPM repo folder, inside the voxcpm env):")
    print('  $env:CUDA_DEVICE_ORDER="PCI_BUS_ID"; $env:CUDA_VISIBLE_DEVICES="<UUID of the 3090 from gpu_info.py>"   # UUID, not index: unambiguous whichever order CUDA uses')
    print('  $env:PYTORCH_CUDA_ALLOC_CONF="expandable_segments:True"   # may be ignored on native Windows (warning); then try WSL2')
    print("  python scripts/train_voxcpm_finetune.py --config_path %s" % p.as_posix())
    print("The script resumes by itself from <save_path>/latest if you start it again with the same config.")

if __name__ == "__main__":
    main()
