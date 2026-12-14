# Voice-cloning plan for Roberto: DOPPIO with RTX 3090 (24 GB) for training and RTX 4080 SUPER (16 GB) for inference, hours of training audio

**Prepared:** 14 Dec 2026 (America/New_York) by Audio Video Engineer; **revised the same day** after Roberto decided to move the whole project to DOPPIO with both GPUs. Research only: nothing was installed or changed on any of your machines, and nobody was contacted.
**Replaces for planning:** `/workspace/pilot/RTX4090_Voice_Clone_Plan.md` (written for an RTX 4090 24 GB; left unchanged). Older still: `/workspace/pilot/Qwen3-TTS_Setup_Brief.md` (the 16 GB Qwen3-TTS brief); I point to its sections instead of repeating them.
**Scripts:** `/workspace/pilot/voice_clone_scripts/` and `/workspace/pilot/voice_clone_scripts.zip` (same files).
**Two parts:** **Part A** (sections 0–17, plus an appendix) is for you: what fits where, how to prepare hours of audio, how to train, how to judge. **Part B** (at the end) is the brief you hand to Grok Build for the Qt app. Part B can be read on its own, but give Grok Build the scripts folder too.

**Decided on 14 Dec 2026 (Roberto):**
- Monster's monitors run on the motherboard's integrated Radeon, so the 4080 SUPER can leave Monster.
- **The Qt app and the whole project move to DOPPIO.** The 4080 SUPER replaces the RTX 3060 12 GB there, so DOPPIO has the **3090 (24 GB, main slot)** and the **4080 SUPER (16 GB, second slot)**, each at x8. The Ryzen 9 5900XT has no integrated graphics, so one of the NVIDIA cards must drive the monitors.
- **Monitors (my recommendation, you can override it):** plug the three monitors into the **4080 SUPER**, and keep the **3090 headless** for training, so it has the full 24 GB. If you prefer the monitors on the 3090 (as you wrote), budget about 1 GB less on it (about 23 GB free).
- Monster is out of this project.

**How I label facts.** [official] = the maker's own documentation. [1 user] = one independent person's measurement. [community] = a fork README or forum figure. [3rd party] = a company blog. [my arithmetic] = computed from the figures shown. [unverified] = I could not confirm it, or it is my judgement. I have not run any of these models on your hardware (my box has no GPU), so **no number below is a measurement of your cards.**

---

## 0. The short version

1. **The platform is DOPPIO with both cards, and the app runs on DOPPIO.** Default roles: **the 3090 trains; the 4080 SUPER runs the voice (inference), A/B renders and transcription.** The 4080 SUPER also drives the monitors (recommended). The earlier layouts (4080 SUPER alone in Monster; 3090 alone as fallback) are kept only as a short appendix.
2. **Primary training route: VoxCPM2 LoRA, rank 32, on the 3090**, with micro-batch 2 × accumulation 8, or 4 × 4 on the headless card [both unverified; the 16 GB figure for 1 × 16 is the only independent measurement]. The 4080 SUPER can train a second experiment at 1 × 16 while the 3090 trains, at the cost of its inference role at that moment.
3. **The two cards' memory does not add up to 40 GB** for one job. Each training job lives on one card. The realistic use: **train on the 3090 while the 4080 SUPER serves inference and A/B renders, or run two experiments in parallel.** Details in section 3.
4. **Hours of data change the arithmetic, not the model choice.** LoRA stays primary. The number of steps is **epochs × clips ÷ 16**, no longer a fixed 150. The official guidance is 1–3 epochs for a single speaker; more "often hurts" [official]. Section 9 has the table.
5. **More hours do not automatically help** [official: "More data does not always mean better results"]. Section 8.3 gives a **data-scaling test** (0.5 h, 1 h, 2 h, 4 h, all) and a **stop rule**.
6. **The slow parts are transcription and review, not training.** Training 2 epochs on 5 hours is roughly 15–20 minutes at the one speed I have (2.8 s per step on a 16 GB card) [my arithmetic, section 9.1]. Transcribing 5 hours takes roughly 10–60 minutes [unverified range]. Checking 2,500+ transcripts by hand is the real cost, so `triage_review.py` ranks them by risk.
7. **Full fine-tuning of VoxCPM2 does not fit 16 GB**, and on the 24 GB 3090 it is only reported by one third-party recipe that squeezed it in "at the ceiling" with a patched script (official estimate about 40 GB). Don't plan on it.
8. **Backup: Qwen3-TTS 1.7B full fine-tune with 8-bit AdamW + gradient checkpointing, community figure about 12–14 GB** [community, not re-measured]. Fits the 3090 comfortably; fits the 4080 SUPER probably. As of 13 Dec 2026 the upstream training script is **still unfixed** (PR #278 open; new bug report #406 filed 13 Dec), so the old brief's patched script is still required.
9. **Unchanged:** licences and model choice (VoxCPM2 primary, Qwen3-TTS backup, dots.tts test arm only; avoid F5-TTS, XTTS-v2, Fish S2-Pro, OmniVoice), your **raw, unprocessed training-audio rule**, the blind-test QA protocol and the hybrid local/ElevenLabs workflow.
10. **Your ElevenLabs result supports the data:** the Eleven v4 model gave clean output with no stutter or volume swings from your recordings, so they are good training material. The raw-audio rule stays.

---

## 1. What changed

| Topic | RTX 4090 plan (9 Dec) | This plan (revised 14 Dec) |
|---|---|---|
| Machine and cards | 4090 24 GB (defective, dropped) | **DOPPIO with 3090 24 GB (training) + 4080 SUPER 16 GB (inference, A/B, monitors recommended)**, app on DOPPIO |
| VoxCPM2 LoRA batch | 4 × accumulation 4, "well under 3 s per step" | **2 × 8 or 4 × 4 on the 3090** [unverified]; **1 × 16** if the 4080 SUPER trains (4×4 and 2×8 ran out of memory on a 16 GB card [1 user]) |
| Data | 80 minutes, 500–700 clips, fixed 150 steps | Several hours, thousands of clips; steps = epochs × clips ÷ 16; segment-based, resumable prep |
| Validation during training | val manifest in the config | Optional on the 3090; **off on 16 GB** (inline validation also renders audio and runs at step 0 and the last step); judge checkpoints afterwards |
| Qwen3 backup | batch 4 × 4, "try without 8-bit if memory allows" | 8-bit AdamW + gradient checkpointing; plain AdamW fits neither card |
| Inference + training | not discussed | **Run at the same time, on different cards.** On one card they must take turns (about 8 GB + about 15.6 GB) |
| Transcript review | read the whole sheet | triage by risk plus an audit sample |
| App work | short section 6 | Full brief for Grok Build (Part B): local engine service, job runner, GPU roles by name/UUID, long-file import, A/B listening. Remote/LAN use is optional |
| Unchanged | | Models, licences, QA protocol, hybrid workflow, sleep-channel plan |

---

## 2. Assumptions I had to make (please confirm)

| # | Assumption | If wrong |
|---|---|---|
| A1 | The hours of recordings are **Italian, your normal voice**, lossless WAV (48 kHz), same chain (Scarlett Solo, same mic and distance). | Avoid MP3 and other lossy copies. English: swap `--lang`. Mixed rooms or mics: the model learns the average, so group them (section 8.3). |
| A2 | You still own the untouched raw files; every step below writes **copies**. | Train from lossless copies only. |
| A3 | The app runs on **DOPPIO**, and I don't know its language, Qt version or how it calls Qwen today. | Part B tells Grok Build to inspect the repo first. |
| A4 | The 3090 stays in the main slot and the 4080 SUPER takes the second slot (currently the 3060's), each at x8. | If the slots differ, the plan does not change: a job stays on one card. |
| A5 | Monitors on the 4080 SUPER (recommended). The display load is roughly a few hundred MB to about 1 GB of VRAM on Windows [unverified]; inference needs about 8 GB, so it does not matter there. | Monitors on the 3090: budget about 23 GB for training. |
| A6 | Installs, drivers, BIOS and the **physical card swap** go through the Integration Engineer. I only list steps. | |

---

## 3. The platform: DOPPIO with both cards

| | **DOPPIO: 3090 + 4080 SUPER** |
|---|---|
| Cards | 3090 Founders Edition, 24 GB, Ampere, main slot, x8. 4080 SUPER, 16 GB, Ada, second slot, x8 |
| Monitors | Recommended: the **4080 SUPER**. Then the 3090 is headless with the full 24 GB. Alternative: the 3090 (about 23 GB free) |
| App | Runs on DOPPIO, talks to a local engine on 127.0.0.1 |
| Training | **3090**: LoRA 2×8 or 4×4 [unverified], rank 64 possible, Qwen 8-bit with room |
| Inference, A/B renders, Whisper | **4080 SUPER** (about 8 GB for VoxCPM2 inference), at the same time as training on the 3090 |
| Second training job | **4080 SUPER**, 1×16, when you want two experiments in parallel (for example rank 32 vs 64, or two rungs of the data-scaling ladder) |
| Heat | Both cards in one case (you planned a fan facing the 4080's back). Watch the 3090's memory-junction temperature in HWiNFO during long jobs |
| Physical work | Move the 4080 SUPER from Monster, remove the 3060, plug the monitor cables into the 4080 SUPER (or the 3090). **Integration Engineer** |

**The two cards do not pool.** A 3090 (24 GB) plus a 4080 SUPER (16 GB) is **not** 40 GB for one LoRA or SFT run:
- Normal multi-GPU training (DDP) keeps a **full copy of the model on every card**, so the need per card does not shrink. VoxCPM's docs say DDP adds about **10 GB per card** for gradient buckets and communication buffers [official], which hurts most on the 16 GB card.
- Splitting one model across cards (sharding: FSDP, DeepSpeed ZeRO) is not offered by the VoxCPM or Qwen3 training scripts, and it would cross PCIe x8 between mismatched cards with no NVLink (the 4080 SUPER has none) [my reasoning, unverified for this exact setup]. Impractical.
- PCIe x8 per card is **not** a bottleneck for a job that stays on one card [my reasoning]: the model loads once and per-step data is small.

**What the second card is good for:**
1. **Train on the 3090 while the 4080 SUPER serves inference**: renders for the blind test, name auditions, drafts for the next video.
2. **Two experiments in parallel**: rank 32 vs 64, or two rungs of the data-scaling ladder (section 8.3) at once.
3. **Keep the long job on the card with more headroom** and keep the other interactive.

**GPU identity.** Do not assume which card is index 0. Pick cards by **name** ("RTX 3090", "RTX 4080 SUPER") or by the card's **UUID**, and set `CUDA_DEVICE_ORDER=PCI_BUS_ID` before starting a job: CUDA's default device order can differ from `nvidia-smi`'s order, and PCI-bus order is the one that makes them agree [my understanding; check on DOPPIO with `python gpu_info.py`]. `gpu_info.py` lists index, name, UUID and PCI bus id.

---

## 4. What fits where

In the primary layout the **3090** is headless (recommended) and has the full 24 GB; with the monitors on it, budget about 23 GB. The **4080 SUPER** has 16 GB minus the display load if it drives the monitors; that only matters if it trains. **Verdicts:** *fits* = I expect it to run; *probably* = plausible, unmeasured; *tight* = may run with no headroom; *no* = does not fit.

| Workload | Figure and label | 3090 24 GB (primary training card) | 4080 SUPER 16 GB (inference card) |
|---|---|---|---|
| VoxCPM2 inference | about 8 GB [official, RTX 4090] | fits | **fits** (about 8 GB spare) |
| VoxCPM2 LoRA, official setting (batch 16, `max_batch_tokens` 8192) | about 20 GB, "rough estimate" [official] | probably (about 3–4 GB spare, unverified) | **no** |
| LoRA, micro-batch 4 × accum 4 | out of memory at 15.9 GB [1 user, RTX 5060 Ti 16 GB] | probably [inferred from the 20 GB figure] | **no** |
| LoRA, micro-batch 2 × accum 8 | out of memory at 15.6 GB [1 user, same card] | probably | **no** |
| **LoRA, micro-batch 1 × accum 16, rank 32** | trains; peak 15.6 GB; about 2.8 s per step; adapter checkpoint about 208 MB [1 user, same card, allocator in expandable-segments mode] | **fits** | **tight** (probably runs, no headroom; only needed if this card trains) |
| LoRA rank 64 | no figure | probably | **tight to no** |
| VoxCPM2 **full** fine-tune | about 40 GB [official] | **no** in practice. One recipe (patched script, gradient checkpointing, paged 8-bit AdamW, batch 1) completed on a 24 GB 3090 Ti using about 23 GB "at the ceiling" [3rd party] | **no** |
| Qwen3-TTS 1.7B full SFT, plain AdamW | about 22–24 GB [community, Kreeespy fork README; not re-measured] | **no** | no |
| Qwen3-TTS 1.7B full SFT, **8-bit AdamW + gradient checkpointing**, batch 2 | about 12–14 GB [community, same source] | **fits** | **probably** (2–4 GB slack) |
| Qwen3-TTS 0.6B full SFT | about 8–10 GB plain, 5–6 GB 8-bit [community] | fits | fits |
| Qwen3-TTS inference | not documented; weights 3.86 GB | fits | fits (measure) |
| dots.tts fine-tune or inference | no figure found | unknown | unknown |
| faster-whisper large-v3 (transcription) | about 4.5 GB for large-v2 fp16 in the library's benchmark, from memory, not re-fetched [unverified] | fits | **fits**: run it here, so it does not disturb training |
| Training and inference on the **same** card | 8 + 15.6 GB or more | **no** (not needed: use the other card) | **no** |

Two traps, mainly if the 4080 SUPER trains:
- **Windows can hide an out-of-memory.** Since driver 536.40 the NVIDIA driver can spill CUDA memory into system RAM instead of failing [NVIDIA support note]. Training then does not crash; it **slows down badly** (one blogger measured 45× on an RTX 4080 SUPER with ResNet50 [3rd party]). Section 5 turns this into a check; section 7 has the setting to change.
- **A peak figure may be "reserved", not "needed".** The 15.6 GB may include PyTorch's cache. That is why the preflight measures *your* card.

---

## 5. Roles, preflight and fallback rules

**Default roles:** training on the **3090**, inference / A-B renders / Whisper on the **4080 SUPER**. The app should default to this and let you change it.

**Preflight on the 3090 (about 15 minutes, about 200 clips are enough):**
1. Build the manifest and config (section 8): `python make_config.py --data D:/voice/data/it_news --run preflight` (the default profile is `3090`).
2. Close everything else that uses the GPUs. In one terminal start `python gpu_info.py --watch 5 --csv D:/voice/runs/vram_log.csv --gpu <3090 index>`. In another start training on the 3090 with `num_iters: 50`.
3. Read three numbers: **peak "used" MiB**, **seconds per step** (training log), and whether the log says "Filtering N / M training samples".

**The 3090 run is fine if** (thresholds are my proposals, [unverified]): it finishes without an out-of-memory error; peak used is at most about **23,000 MiB** headless (about **22,000 MiB** if the monitors are on the 3090); and no step takes more than about 3× the median (a sign of memory spilling into system RAM).

**If a 3090 LoRA run runs out of memory:** lower the micro-batch (4×4 → 2×8 → 1×16), then drop the longest clips (`make_manifests.py --max_dur 12`). The 3090 is the largest card you have, so there is no bigger card to move to.

**Fallback: training on the 4080 SUPER** (only if the 3090 is busy, hot or unavailable). Use the 16 GB profile (`--profile 4080`, 1×16). It is fine if the 50 steps finish, peak used is at most about **15,000 MiB** (a 16 GB card shows about 16,300 MiB), and no step takes more than about 3× the median. If it fails at 1×16 even after `--max_dur 12`, the 4080 SUPER cannot train this model and training waits for the 3090.

**Rules for the two cards together:**
- **Never** two training jobs on the same card, and never inference and training on the same card. Training on the 3090 plus inference on the 4080 SUPER is the normal state.
- **Two experiments in parallel:** one job per card, each with `CUDA_DEVICE_ORDER=PCI_BUS_ID` and the card chosen by name or UUID (section 3), `num_workers: 2` each. Your Ryzen 9 5900XT (16 cores) and 128 GB RAM should cope [my reasoning]. While the 4080 SUPER trains, inference waits.
- **Heat:** if the 3090's memory-junction temperature in HWiNFO stays high during a job, you can train on the 4080 SUPER instead. Your threshold; I would treat sustained values near 100 °C as a reason to stop, because GDDR6X is reported to throttle at 110 °C [community] and I have no manufacturer limit [unverified]. The app **cannot** read that sensor: `nvidia-smi` on Windows GeForce cards does not show the memory-junction temperature, it is HWiNFO-only [forum/3rd party].

---
## 6. Model shortlist and licences (carried from the 9 Dec plan; VoxCPM2 licence and fine-tuning facts re-read on 14 Dec)

"Licence" means what the Hugging Face card or LICENSE file says. Read the file yourself before you commit; I am not a lawyer (Legal Compliance can review).

| Model | Code licence | **Weights licence** | Italian | Fine-tune memory (4090-plan figures; verdicts for 16 GB and 24 GB are in section 4) | Verdict |
|---|---|---|---|---|---|
| **VoxCPM2** (OpenBMB, Apr 2026, 2B) | Apache-2.0 | **Apache-2.0** (HF card and README: "free for commercial use") | Yes, in the official list of 30 languages. Maker benchmark (MiniMax test set): WER 1.56, similarity 78.0. One independent Italian test I found: 7 of 10 clips fully correct, but on a quantized build. | **LoRA about 20 GB at the official setting (16 GB: only micro-batch 1; 3090: probably).** Full fine-tune about 40 GB: does not fit. Inference about 8 GB. | **Primary** |
| **Qwen3-TTS 1.7B / 0.6B Base** (Alibaba, Jan 2026) | Apache-2.0 | **Apache-2.0** | Yes (10 languages). Maker benchmark: WER 0.95, similarity 81.7. Best word accuracy of the group. | Full SFT: about 22–24 GB with AdamW, about 12–14 GB with 8-bit AdamW (community figure, in the old brief). 16 GB: probably, with 8-bit AdamW and gradient checkpointing; 3090: fits. | **Backup** |
| **dots.tts** (RedNote, Jun 2026, 2B; "soar" checkpoint) | Apache-2.0 | **Apache-2.0** (HF cards) | Italian is in the maker benchmark: WER 3.12, similarity 84.7 (highest of those compared). Higher word-error than Qwen3 or VoxCPM2. | Training script and manifest exist. **No VRAM figure published.** | Test zero-shot; fine-tune only if it wins |
| CosyVoice 3 (Fun-CosyVoice3-0.5B-2512) | Apache-2.0 | Apache-2.0 | Yes (9 languages) | The recipe trains the language-model part only; small model, should fit. Not tested by me. | Reserve |
| Orpheus 3B multilingual (Canopy Labs, Apr 2025) | Apache-2.0 | HF cards tag the es/it release Apache-2.0, but it is **Llama-based** and I did not check the base licence | Spanish+Italian "research release", beta | Probably feasible with LoRA; not verified | Skip: old, beta |
| Chatterbox Multilingual V3 (Resemble) | MIT | MIT | Yes (23 languages) | Community fine-tunes only | Skip: **retired Aug 2026, no support** |
| VibeVoice (Microsoft) | MIT | MIT | Experimental; the long-form TTS code was removed in Sept 2025 (secondary source) | n/a | Skip |
| IndexTTS 2 / 2.5 (bilibili) | bilibili licence | bilibili licence: scale thresholds, derivative-work rules; English and Chinese versions disagree on the revenue figure | **No Italian** (zh, en, ja, es, ar) | n/a | Skip |
| Higgs Audio v2 (Boson) | Boson community licence | Same: Llama-3-style, 100,000 annual active users threshold, bans using outputs to train other models | English-centric | n/a | Skip |
| Fish S2-Pro | Fish Community licence | **Research licence: non-commercial** | Not confirmed | n/a | **No** |
| Fish Audio Drama 3 | Community licence, free commercial below US$500k revenue | Contested wording; 35B parameters | Not confirmed | Does not fit | Skip |
| OmniVoice (k2-fsa) | Apache-2.0 | **CC-BY-NC** | Yes | n/a | **No** |
| F5-TTS (+ Italian community fine-tune) | MIT | **CC-BY-NC** | Yes (fine-tune only) | n/a | **No** |
| XTTS-v2 | n/a | **Non-commercial** | Yes | n/a | **No** |
| GPT-SoVITS | MIT | MIT | **No** (en, ja, ko, yue, zh) | n/a | No |
| StyleTTS 2 | MIT | MIT (English-trained) | Needs new training data | n/a | No |

**Voice conversion booster**

| Tool | Licence | Notes |
|---|---|---|
| RVC (Retrieval-based Voice Conversion WebUI) | **MIT** (code and the `lj1995/VoiceConversionWebUI` weights card) | Learns timbre only; language-independent. Works on top of any TTS output. |
| Seed-VC | **GPL-3.0**, repository **archived** | Zero-shot, no training needed. GPL is fine for private use, but it can't be embedded in something you distribute. |

### Why VoxCPM2 first, Qwen3 second

- **Maintenance.** VoxCPM2 ships official, documented LoRA and full fine-tuning scripts, a WebUI and a FAQ, and its weights were updated on 9 Nov 2026. For Qwen3-TTS, the last commit on `main` I saw was 17 Mar 2026 (`022e286`), and the label-alignment fix (PR #278, plus issues #371 and #399) was still open (re-checked 14 Dec: unchanged, and issue #406 was added on 13 Dec). Your old brief already has to patch the script by hand.
- **Format fit.** VoxCPM2 outputs **48 kHz** natively, like your whole pipeline. Qwen3-TTS works at 24 kHz and you would upsample.
- **Your problem is the data, not the model.** Qwen3-TTS zero-shot, which you use now, only hears a few seconds. Fine-tuning on hours of your own voice is the real upgrade, and both models can do it.
- **Honest caveat.** Zero-shot, an independent Italian blind test (Somenzi, Nov 2026) preferred Qwen3-TTS over VoxCPM2. That same author's first VoxCPM2 LoRA (100 steps over 49 clips, about 33 passes, tested without a reference clip) came out with the wrong voice. His own post says the cause was probably his setup. I have no evidence yet about how either model sounds after training on **your** recordings. That is why section 7 exists, and why Qwen3-TTS is kept as a live backup.

### Should you add RVC?

Not in round 1. It adds a second model, extra artifacts on sibilants, and another thing to maintain. Add it as a test arm only if, after fine-tuning, listeners say "the words and rhythm are right but it doesn't sound enough like me." In that case train RVC v2 on the same clips (your hours of data are more than it needs), then run TTS output through it. Settings I remember from the RVC community (unverified, check the WebUI help): pitch method `rmvpe`, index rate about 0.5, protect about 0.33.

---



---

## 7. Environment (high level; Integration Engineer runs the installs)

Keep **one separate environment per engine**. Their pins conflict (Qwen3-TTS pins `transformers==4.57.3` and prefers Python 3.12; VoxCPM2 training is documented for Python 3.10–3.11 [official]).

| | VoxCPM2 env (primary) | Qwen3-TTS env (backup) | Data-prep env (can share the VoxCPM2 one) |
|---|---|---|---|
| Python | 3.10 or 3.11 | 3.12 (old brief §1.3) | 3.10–3.12 |
| PyTorch | 2.5.0+ with a CUDA 12.x build [official] | cu128 or cu130 (old brief §1.3) | not needed |
| Packages | `pip install voxcpm` + `tensorboardX argbind transformers librosa safetensors`; clone the repo for `scripts/train_voxcpm_finetune.py` | old brief §1, §5; `bitsandbytes` for 8-bit AdamW (a 0.51.0 release appeared on 11 Dec 2026; check its Windows wheel and CUDA support before you rely on it [unverified]) | `faster-whisper soundfile soxr numpy num2words jiwer pyloudnorm` |
| Windows quirks | Triton: load with `optimize=False`. torchaudio ≥ 2.9 may need FFmpeg on PATH or `torchcodec` [official FAQ] | `attn_implementation="sdpa"`, `PYTHONUTF8=1` | Whisper on GPU needs CUDA 12 cuBLAS/cuDNN DLLs |
| Fallback | WSL2 Ubuntu if the training script misbehaves on native Windows (the docs don't say it was tested there) | WSL2 per old brief | |

**Physical work for the Integration Engineer:** move the 4080 SUPER from Monster to DOPPIO in place of the RTX 3060 12 GB (the 3090 stays in the main slot); plug the three monitor cables into the **4080 SUPER** (recommended) or the 3090; check power and slot clearance; install or update the NVIDIA driver so both cards show in `nvidia-smi`. Keep the app's data and project on DOPPIO.

**Settings for you to apply on DOPPIO** (I don't change your machines):
1. **Monitor cables:** into the 4080 SUPER if you follow my recommendation (the 3090 then stays headless with the full 24 GB); into the 3090 if you prefer (about 1 GB less training memory).
2. **NVIDIA Control Panel → Manage 3D settings → Global → "CUDA - Sysmem Fallback Policy" → "Prefer No Sysmem Fallback"**, on **DOPPIO**. This makes an out-of-memory fail loudly instead of crawling [NVIDIA support note and a third-party guide; exact menu wording may differ with your driver version].
3. **PYTORCH_CUDA_ALLOC_CONF=expandable_segments:True** is what the one 16 GB measurement used. Whether it works on **native Windows** is **unverified**: older PyTorch prints "expandable segments not supported on this platform", and a PyTorch pull request to enable it on Windows (#189163) was closed in Aug 2026 but I could not confirm which release carries it. If you see that warning, either test the run anyway and watch the peak, or use WSL2 for the training job.
4. **HWiNFO** open on the 3090's "GPU Memory Junction Temperature" during long training jobs. HWiNFO's free shared-memory feature may be time-limited; I don't remember the limit, so don't build the app around it [unverified].
5. Driver: current NVIDIA Studio or Game Ready; no separate CUDA Toolkit. Both cards are bf16-capable (Ada and Ampere).

Folder layout: `D:\voice\` with `raw\`, `data\it_news\`, `models\`, `runs\`, `eval\`, `scripts\`.

```powershell
# VoxCPM2 + data-prep environment (Integration Engineer)
conda create -n voxcpm python=3.10 -y
conda activate voxcpm
pip install torch torchvision torchaudio --index-url https://download.pytorch.org/whl/cu124
pip install voxcpm tensorboardX argbind transformers librosa safetensors soundfile num2words
pip install faster-whisper soxr jiwer pyloudnorm numpy
git clone https://github.com/OpenBMB/VoxCPM.git D:\voice\VoxCPM
huggingface-cli download openbmb/VoxCPM2 --local-dir D:\voice\models\VoxCPM2
```

---

## 8. Data preparation for several hours

### 8.1 Rules that follow your own training-audio rule

- Keep the raw files as masters. Everything below writes **copies**.
- **Raw hardware audio:** no noise reduction, EQ, compression or limiting. Allowed: cut silences, cut flawed takes, remove mouth clicks (do it before this step, in WaveLab, and save under a new name).
- **No synthetic audio in the training set.** Do not feed ElevenLabs or other TTS output back in as training data; the model would learn that voice's artifacts [my advice, unverified].
- **One optional exception, per session file, not per clip:** if two recording sessions differ by more than about 3 LU, apply a plain constant **gain change** to the quieter whole file. Measure with `ffmpeg -i session.wav -af ebur128=peak=true -f null -` (read "Integrated loudness"). VoxCPM's guide suggests normalizing inconsistent levels [official]. If your levels are steady, skip it.
- **Group by recording condition.** Different mics, rooms or very different energy (news voice vs soft sleep voice) go into **separate datasets and separate LoRAs** (section 13). Mixing them averages them.

### 8.2 Sizes on disk (my arithmetic)

| Item | Per hour | 5 hours |
|---|---|---|
| Raw mono 48 kHz 24-bit WAV | 518 MB (stereo: 1.04 GB) | 2.6 GB |
| Clips (copy, mono) | about 518 MB | about 2.6 GB |
| Qwen 24 kHz 16-bit copies | 173 MB | 0.9 GB |
| VoxCPM2 LoRA checkpoint (r=32) | about 208 MB each, plus an optimizer file [1 user; optimizer size unverified] | 12 checkpoints ≈ 2.5 GB+ |
| Qwen3 1.7B full checkpoint | about 4.5 GB each (old brief) | 6 epochs ≈ 27 GB |

Keep at least 50 GB free on the drive that holds `runs`. A VoxCPM2 full fine-tune run produced 159 GB in one report [3rd party]; you are not planning that.

### 8.3 How many hours actually help, and when to stop

What the evidence says:
- VoxCPM says **5–10 minutes** is enough to adapt a speaker, **50–500 clips** for a style, and lists full fine-tuning for **1000+ clips** or **500+ hours** for a new language [official]. It also warns that **more data does not always mean better results** and that over-training makes the model ignore the text [official].
- I found **no published curve** for VoxCPM2 quality versus hours of one speaker. A 2026 conference paper titled "Data Saturation in Low-Resource TTS Fine-Tuning" exists; I only saw its title and abstract, not results [unverified]. So I will not invent a number of hours. Measure it:

**Data-scaling test (do this before spending days on review):**
1. Prepare all the audio once (sections 8.4–8.5). Keep the same 100–120-clip validation set for every rung (`make_manifests.py` does).
2. Build nested training sets: `--subset_hours 0.5`, `1`, `2`, `4`, and all. Blocks are spread evenly across the recording, so a small set is not just "the first hour".
3. Train each with the same recipe (rank 32, 2 epochs; `make_config.py --epochs 2`). With two cards, run two rungs at once.
4. Judge each rung with the section 11 protocol on the **same unseen sentences**: automated word-error rate and speaker similarity (`auto_metrics.py`) plus a blind listen of the finalists.
5. **Stop rule (my proposal, [unverified]):** stop adding hours when **doubling the data improves mean likeness and naturalness by less than about 0.2 points (1–5 scale) and does not lower the artifact count or word-error rate.** To know your own listening noise, include the same file twice under two codes in one blind set; if you rate the twins 0.3 apart, a 0.2 difference means nothing.
6. **Quality before quantity:** before adding a rung, try removing the worst 10% of clips by triage flags. A cleaner small set often beats a bigger set with bad transcripts [my judgement, unverified].
7. **Diversity matters more than minutes** once past a couple of hours: numbers, names, questions, long and short sentences, the pace you will actually synthesize. Don't add more hours of the same sentence types.

### 8.4 Chunking and transcription of long files

`prep_clips.py` (new version) handles hours-long files:
- It reads each file in **segments of 20 minutes** (`--segment_min`), cutting each segment at the quietest 50 ms near its end, so RAM stays small and no word is cut.
- It transcribes with **faster-whisper `large-v3`**, language forced, word timestamps, VAD on, `condition_on_previous_text=False` (this avoids runaway repetition on long audio).
- It writes clips of **4–14 s** with 0.15 s lead-in and 0.25 s tail (VoxCPM's guide: 3–30 s practical, under 1 s unstable, trailing silence under 0.5 s) [official].
- It is **resumable**: it stores progress in `prep_progress.json` and appends to `review.csv` after every segment. Run the same command again after a crash.
- `--prompt "Meloni, Tajani, ISEE, ..."` passes a name list to Whisper's `initial_prompt`. Optional; effect on your names unverified.

```powershell
cd D:\voice\scripts
python prep_clips.py --in D:/voice/raw --out D:/voice/data/it_news --lang it --prompt "Meloni, Tajani, Mattarella, Zelensky, ISEE, BTP"
```

**Transcription time** [unverified range, not measured on your card]: a blogger measured a real-time factor of 0.186 for large-v3 on an RTX 3090 on a 66-second clip, which would be about 56 minutes for 5 hours; a vendor blog says one hour of audio takes under 2 minutes on a 4090 with faster-whisper, which would be about 10 minutes for 5 hours. Plan 10–60 minutes for 5 hours and measure the first segment (the script prints seconds per segment). Don't run Whisper at the same time as training on a 16 GB card.

### 8.5 Review at scale

At about 500 clips per hour (7 s average, [my arithmetic]), 5 hours is about 2,500 clips. You will not read them all.
1. `python triage_review.py --data D:/voice/data/it_news` flags clips with a doubtful word (`min_word_prob` under 0.55), odd speaking rate, digits, ALL-CAPS words, very short clips and repeated words, then adds a **5% random audit sample**. It writes `review_priority.csv` (worst first) and `triage_summary.txt`.
2. Open `review_priority.csv`, listen where needed, and fix the **text** (or set `keep=0`) **in `review.csv` by clip id**. Proper names, acronyms and numbers are where Whisper fails.
3. Optional: `--drop_low_prob 0.30` marks the very worst clips `keep=0` automatically.
4. **Judge the audit sample:** if more than a few percent of the audit clips need a text fix, review more of the flagged list before training. Mismatched text degrades cloning and text adherence [official].
5. If you read from written scripts, replace Whisper's text with your script wording wherever you did not deviate (old brief §4.1 step 2). That is faster than correcting Whisper.
6. The training text must be the **same form you send at synthesis time**: `frontend.py` spells numbers, times, percentages and euro amounts out in words, and `make_manifests.py` applies it. Check `frontend.normalize` on your real text (ordinals, Roman numerals and "il 1 gennaio" are not handled).

### 8.6 Manifests

```powershell
python make_manifests.py --data D:/voice/data/it_news --lang it --target voxcpm                      # all data
python make_manifests.py --data D:/voice/data/it_news --lang it --target voxcpm --subset_hours 2    # a scaling rung
python make_manifests.py --data D:/voice/data/it_news --lang it --target voxcpm --max_dur 12        # memory fallback: drop the longest clips
python make_manifests.py --data D:/voice/data/it_news --lang it --target qwen                       # backup route (24 kHz copies)
```

What it does: filters clips to 3–14 s; holds out **whole blocks of 10 consecutive clips** (about 3%, at most 120 clips) as validation so neighbours of a held-out clip are not all in training; picks `ref_audio` for 40% of **training** rows from other **training** clips of 4–12 s (VoxCPM recommends 30–50% [official]); writes `duration` and `ref_duration` so training start-up does not read thousands of file headers [official FAQ]; and prints the **steps per epoch** for an effective batch of 16 in `manifest_stats.json`.

### 8.7 English from the same voice (unchanged idea)

- **Option 1 (try first):** the Italian LoRA for English text gives Italian-accented English. Test it.
- **Option 2:** record 30–60 minutes of clean English in the same chain and train a second LoRA. VoxCPM2 can hot-swap LoRAs without reloading the model [official].

---

## 9. Training

### 9.1 Primary: VoxCPM2 LoRA

**Steps from hours** (effective batch 16; about 500 clips per hour assumes a 7-second mean clip, so use the real number from `manifest_stats.json`):

| Training data | Clips | Steps per epoch | 2 epochs | Time at 2.8 s/step (+20% for longer clips) |
|---|---|---|---|---|
| 1 h | ≈ 514 | 33 | 66 | ≈ 3–4 min |
| 2 h | ≈ 1,029 | 65 | 130 | ≈ 6–7 min |
| 5 h | ≈ 2,571 | 161 | 322 | ≈ 15–18 min |
| 10 h | ≈ 5,143 | 322 | 644 | ≈ 30–36 min |

[my arithmetic]. The 2.8 s per step comes from one user on a **16 GB RTX 5060 Ti with 49 clips of about 6 s**; I have no measurement for a 4080 SUPER or 3090, and the 3090 may be faster or slower. Treat these times as order-of-magnitude. The slow part will be model loading, checkpoint saving and your listening.

**Config:** `make_config.py` writes it from the manifest size:

```powershell
python make_config.py --data D:/voice/data/it_news --train train_voxcpm.jsonl --epochs 2 --run it_news_r32_3090 --with_val
# default profile is 3090 (2 x 8), headless: add --profile 3090x for 4 x 4 (unverified)
# 4080 SUPER training (fallback):
python make_config.py --profile 4080 --data D:/voice/data/it_news --train train_voxcpm.jsonl --epochs 2 --run it_news_r32_4080
```

The default 3090 profile sets `batch_size: 2`, `grad_accum_steps: 8`; the 3090x profile 4 and 4; the 4080 profile 1 and 16. The other settings follow the official LoRA example [official]: `sample_rate: 16000` (encoder rate, not the 48 kHz output), `learning_rate: 0.0001`, `weight_decay: 0.01`, warm-up about 10% of the steps, LoRA `enable_lm: true`, `enable_dit: true` ("essential for voice quality" [official]), `enable_proj: false`, `r: 32`, `alpha: 32`, a checkpoint **every quarter epoch**, **no val manifest** (see section 1), `max_grad_norm: 1.0` (the script has the option, default off; 1.0 is my suggestion to protect against a few bad clips, effect unverified). The script resumes by itself from `<save_path>/latest` when restarted with the same config [official script].

**What `max_batch_tokens` does** (read from the training script on 14 Dec): it drops clips whose estimated length exceeds `max_batch_tokens ÷ batch_size` tokens, and logs "Filtering N / M". With micro-batch 1 and 8192 it is a generous cap. I do **not** know how many seconds 8192 tokens are, so read that log line on your first run. For memory relief use the `--max_dur 12` manifest filter instead.

**Which runs to do** (each is short):

| Run | Change | Why |
|---|---|---|
| P0 | 50 steps, preflight on the 3090 (section 5) | Fit check on your card |
| R1 | rank 32, 2 epochs on the data size the scaling test picked | Recommended starting point; the guide says r=32 reaches about 98% of full fine-tuning similarity in its internal test [official] |
| R2 | rank 64, alpha 64 | Guide: 64 for style adaptation. Needs more room: run it on the 3090 |
| R3 | 3 epochs on the better rank | Only if R1/R2 sound under-trained. Compare the end-of-run checkpoints of separate runs rather than a mid-run one: the learning rate is still high mid-run in a cosine schedule [my caution] |

**Avoiding overfitting** (the main risk [official]): 1–3 epochs for one speaker, "1–2 epochs is almost always enough" [official walkthrough]. Watch `loss/diff` in TensorBoard (falls then flattens), `loss/stop` (low and stable), `grad_norm` (a spike points at a bad clip). **Pick the checkpoint by listening plus automated checks, not by the loss.** Symptoms: it **ignores the text** (same audio whatever you type; test three different sentences), runs on without stopping (trailing silence in training clips), or sounds like an average voice. Roll back to an earlier checkpoint. A third-party full fine-tune on about 10,000 clips found its best validation checkpoint at step 2,000 of 9,000, about 1.5 epochs in that setup, which fits the official advice [3rd party].

**Checkpoint evaluation after the run:** render the same held-out sentences with every checkpoint (`render_test.py` and the validation texts), then compute word-error rate and speaker similarity (`auto_metrics.py`), and listen to the top two or three blind. Part B asks Grok Build to automate this.

### 9.2 Backup: Qwen3-TTS 1.7B full fine-tune

Follow the old brief: §4 (data), §5 (patched script, launch), §8 (QA), §10 tasks T5–T8. What changes:
- **Status check, 14 Dec 2026:** `main` still ends at commit `022e286` (17 Mar 2026). PR #278 (label alignment) is **still open** (last updated 29 Oct 2026). A new issue **#406** (13 Dec 2026) reports more unfixed problems on `022e286`: the explicit `language` header mismatch, a crash when two rows in a batch use ref clips of different length, and an unfrozen speaker encoder. A user's note on #278 says its patch has an undefined `self` in `train()` (use the local `model`). **So still do not use the stock script**; build the patched one from old brief §5.2 and apply the #278 and #406 notes. Keep one `ref_audio` for every row (the manifest script already does), which avoids the variable-length crash.
- **16 GB settings:** bf16, **gradient checkpointing on, 8-bit AdamW on**, batch 1–2, accumulation 8–16. Out of memory: batch 1, drop clips over 12 s.
- **3090 settings:** same, batch 2–4; plain AdamW still does not fit.
- **Data:** Italian clips at 24 kHz (`--target qwen`). Epoch lengths scale with hours exactly as in 9.1 (steps per epoch = clips ÷ 16).
- **Learning rate sweep:** 2e-6, 5e-6, 1e-5 (the evidence is contested; PR #278's report used 5e-6 for 2 epochs on about 2 h with clean results). Save every epoch (about 4.5 GB each).
- **Time:** unmeasured; guess 1–3 hours per run for a few hours of data [unverified].
- A fine-tuned Qwen3 model becomes a single-speaker "custom voice"; it can't clone other voices any more. That is what you want.

### 9.3 Third arm: dots.tts (zero-shot only)

The repository now lives at `github.com/studio-dots-ai/dots.tts` (the old plan linked rednote-hilab; I did not check whether it redirects). It exposes `accelerate launch scripts/train_dots_tts.py --config configs/dots_tts.yaml` with gradient accumulation, but I found **no memory figure** and its example config is a smoke test. Compare it zero-shot only (old plan §5.3 command); do not plan a fine-tune until someone measures one.

### 9.4 Full fine-tuning of VoxCPM2

Official: about 40 GB; use learning rate 1e-5; overfits faster than LoRA [official]. On 16 GB: **no**. On the 24 GB 3090: **no** in practice. The third-party 24 GB recipe needs a patched script (the upstream script I read on 14 Dec has no gradient-checkpointing option and no 8-bit optimizer), and its authors say the card ran "at the ceiling" [3rd party]. Revisit only if the blind test shows LoRA cannot reach the likeness you need, and then on hardware with more memory.

### 9.5 Pause, resume, cancel, long jobs on Windows

- The VoxCPM script saves a checkpoint every `save_interval` steps and **resumes from `latest/`** automatically. It also registers handlers for SIGTERM and SIGINT to save a checkpoint when interrupted [official script]. I believe Windows does not deliver SIGTERM to a Python process the way Linux does (a plain kill ends it immediately) [unverified; test it]. **Design for "cancel = stop the process, resume from the last quarter-epoch checkpoint."**
- Heat: a 3090 at full load for tens of minutes is normal; hours-long runs are where the memory-junction temperature matters. Keep jobs to the sizes in the table above and let the app support "stop after the next checkpoint".

---


## 10. Integrating the engines into your Qt app (still holds; the full app brief is Part B)

**Principle: the Qt app should not import the model.** Run each engine as a small local server in its own environment, and let the app call it. Then you can swap or A/B models by changing a setting. `voxcpm_server.py` is a sketch (FastAPI on `127.0.0.1`). The old brief §7 has a job queue and API sketch for Qwen; reuse its structure.

| Area | What changes when you swap |
|---|---|
| **Inference API** | Qwen: `Qwen3TTSModel.generate_voice_clone(...)` or `generate_custom_voice(speaker=...)`, 24 kHz. VoxCPM2: `VoxCPM.from_pretrained(path, lora_weights_path=...)` then `model.generate(text=..., prompt_wav_path=..., prompt_text=..., reference_wav_path=..., cfg_value=2.0, inference_timesteps=10, seed=...)`, **48 kHz**. Put both behind one app interface: `synthesize(text, lang, seed) -> 48 kHz float32`. |
| **Reference clip** | Keep using one reference clip (8–12 s, clean, from your news voice) **plus the LoRA**. VoxCPM2's "ultimate cloning" mode (reference audio + its exact transcript) gives the highest similarity. dots.tts also recommends about 10 s. |
| **Long-form chunking** | Sentence-sized pieces, merged up to about 250 characters, never across a paragraph (same rule as old brief §6.1). VoxCPM2's context is 8,192 tokens, so keep chunks short anyway. Fixed seed per chunk (store it): a retake is a new seed. Insert exact digital silence: about 0.5 s between sentences and 1.2 s between paragraphs for news (old brief §6.3 uses longer values for sleep). Fade 10 ms at each join. |
| **Quality steps** | `inference_timesteps`: 10 for drafts, 16–30 for finals (slower, usually cleaner). |
| **Prosody / pace** | VoxCPM2 has no words-per-minute setting. Measure each chunk's wpm (target 140–160 for news). Outside range: retake with a new seed, then try a style cue (below), then time-stretch at most 5%. Qwen3: see old brief §6.3. |
| **Style cues** | VoxCPM2 reads a **parenthesis at the start of the text as an instruction** ("(slightly faster, calm tone)text"). So **a bracketed aside in your script would be treated as a command, not read.** `frontend.normalize` and `voxcpm_server.py` remove parentheses on purpose. Add deliberate cues through a separate field in the app. |
| **Pronunciation of names** | These models take plain text (no phoneme input in the documentation I read), so you fix names by **respelling** in a dictionary applied before synthesis (old brief §6.1 step 3), and keep the original text for display. Starter list, **all to be judged by ear:** Zelensky → "Zelenski"; von der Leyen → "fon der Laien"; Trump → "Trampp"; Netanyahu → "Netaniahu"; Xi Jinping → "Sci Cin-ping". For English dubs of Italian names: Meloni → "meh-LOH-nee", Mattarella → "mah-tah-REL-lah", Tajani → "tah-YAH-nee", Schlein → "shlyne". Build a small "audition" tool: render each name in a carrier sentence in 2–3 spellings and let you choose. |
| **Numbers and dates** | Always through `frontend.normalize` (same as in training). Italian "1" before a month needs "primo", handled only for "1°". |
| **Loudness** | The app outputs raw 48 kHz audio. Keep the final −14 LUFS / −1 dBTP in WaveLab. The only loudness work in the app is level-matching for blind tests. |
| **Memory** | VoxCPM2 inference about 8 GB [official]. **Unload it before any training job on the same card** (section 4); on DOPPIO inference runs on the 4080 SUPER while the 3090 trains. |
| **Windows** | `optimize=False` avoids Triton problems. If torchaudio complains about `torchcodec`, install FFmpeg or force the `soundfile` backend. |
| **If you let the app call ElevenLabs too** | Use the API with a 44.1 kHz output. One third-party connector note says `pcm_44100` needs Pro or above (confirm in ElevenLabs' docs). API use spends the same credits as the web editor. Resample to 48 kHz with `soxr`. |

---

## 11. Quality comparison protocol (unchanged protocol, now also used to pick checkpoints and data size)

### 11.1 What to render

Two scripts (section 11.4): `test_it.txt` (about 290 spoken words, roughly 2 minutes at news pace) and `test_en.txt` (about 310 spoken words).

| Code | System | Settings |
|---|---|---|
| elevenlabs | Your ElevenLabs Pro professional clone | The settings you already use (Stability 60–70%, Style low). One render per script. |
| qwen_zero | Current app: Qwen3-TTS zero-shot | Your current settings and reference clip. |
| voxcpm_zero | VoxCPM2 base, **no** LoRA, with reference clip | `inference_timesteps=16` |
| voxcpm_lora | VoxCPM2 + best LoRA checkpoint, with reference | same |
| voxcpm_lora_noref | same LoRA, no reference clip | tests whether the voice is "baked in" |
| qwen_ft | Fine-tuned Qwen3-TTS, best epoch | old brief settings |
| dots_zero | dots.tts-soar zero-shot | NFE 10 |
| *_rvc | (optional) best TTS output passed through RVC | only if you trained one |

Up to 8 systems × 2 languages is 16 files, about 32 minutes of listening. That's fine; do it in two sessions. For each local system render **seed 1234 only** for the blind test. For the finalist, render 3 seeds afterwards to see how much it varies.

Render commands (VoxCPM2 env):

```powershell
cd D:\voice\scripts
python render_test.py --lang it --out D:/voice/eval/renders/voxcpm_zero__it.wav --ref D:/voice/data/it_news/ref/ref_news.wav --ref_text "Trascrizione esatta."
python render_test.py --lang it --out D:/voice/eval/renders/voxcpm_lora__it.wav --lora D:/voice/runs/it_news_r32/step_0000100 --ref D:/voice/data/it_news/ref/ref_news.wav --ref_text "Trascrizione esatta."
python render_test.py --lang it --out D:/voice/eval/renders/voxcpm_lora_noref__it.wav --lora D:/voice/runs/it_news_r32/step_0000100 --noref
python render_test.py --lang en --out D:/voice/eval/renders/voxcpm_lora__en.wav --lora D:/voice/runs/it_news_r32/step_0000100 --ref D:/voice/data/it_news/ref/ref_news.wav --ref_text "Trascrizione esatta."
```

For ElevenLabs and the current app, paste the written text from section 11.4 as it is (they read digits themselves), and note that you did. The local engines get the normalized spoken form automatically from `render_test.py`. Save every file as `system__it.wav` or `system__en.wav` in `D:\voice\eval\renders\`.

### 11.2 Make it blind and fair

```powershell
python make_blind_set.py --in D:/voice/eval/renders --out D:/voice/eval/blind
```

This converts everything to 48 kHz/24-bit, **level-matches all files to −20 LUFS** (so louder doesn't win), renames them T01, T02… in random order and writes `key.csv` (don't open it) and `scores.csv`. Optional: `python auto_metrics.py --renders ... --texts ... --ref <clip>` writes word-error rate, speech rate and speaker similarity per file (a sanity check, not the verdict).

### 11.3 Listening and scoring (VLC, as you prefer)

- Same headphones, same volume, quiet room. Listen to the first 30 seconds of each file, then the full file. Do the Italian set and the English set on different days.
- Score each file in `scores.csv`:

| Criterion | 1 | 5 |
|---|---|---|
| **Naturalness** | robotic or tiring | I'd believe a person read this |
| **Likeness** | not me | indistinguishable from me |
| **Names and numbers** | several wrong | all right (list the misses in notes) |
| **Artifacts** (count) | — | 0: clicks, buzz, swallowed or repeated words, odd breaths, speed jumps, a word with the wrong stress |
| **Would publish?** | yes / no | |

- Then open `key.csv` and average per system.
- **Decision rule I suggest:**
  - A local model is good enough for **drafts and retakes** if naturalness and likeness are both ≥ 3.5 and it has no more than 3 artifacts per 2 minutes.
  - It is good enough for **routine finals** if it is within 0.3 points of ElevenLabs on all three scores, has ≤ 1 artifact per 2 minutes, and "would publish" is yes after the name dictionary is applied.
  - If nothing is close, the likely next steps are more or cleaner training data, R2/R3, or the RVC test. Don't conclude "local can't do it" from one run.

### 11.5 Automated checks added for checkpoints and data size

Use the held-out validation clips (about 100–120 sentences the model never trained on) in addition to the two test scripts:
1. For each checkpoint (or each rung of the data-scaling test), render the validation sentences with a fixed seed, **with** the reference clip.
2. Compute **word-error rate** (faster-whisper large-v3, text normalized as in `auto_metrics.py`; remember to resample the 48 kHz output properly, one blogger got nonsense transcripts by reading 48 kHz audio as 16 kHz) and **speaker similarity** to a clean clip of you (ECAPA, as in `auto_metrics.py`). These are sanity checks, not the verdict.
3. Count **stop failures** (renders that run on, more than about 1.6× the expected length) and **ignored-text failures** (WER above about 30%). Any such failure in a checkpoint is a reason to roll back to an earlier one (thresholds are my proposals, [unverified]).
4. Take the best two or three by these numbers into the blind listen (11.2–11.3).
5. Do all of this **after** training, in a separate process: on a 16 GB card, inline validation can push a run that sits at the memory ceiling over the edge [3rd party observation].

### 11.4 Test scripts

The two invented test texts are unchanged and live in the scripts folder as `test_it.txt` and `test_en.txt` (about 290 and 310 spoken words; they contain Italian and foreign politician names, acronyms, times, percentages, euro amounts, dates, a "1°" and a road code). **They are not real news; don't publish them.**



---

## 12. Hybrid workflow: local for drafts, ElevenLabs for finals

1. **Lock the script first.** Every ElevenLabs render costs credits per character, so no final render until the text, names and numbers are signed off.
2. **Local draft** (free, as many retakes as you like). Listen for mispronounced names, pace and awkward sentences. Fix the pronunciation dictionary and the text now.
3. **Final:**
   - If your local model passed the "routine finals" rule in 11.3 for this type of content: render locally, polish in WaveLab.
   - Otherwise render the final in ElevenLabs, in a few big calls (per paragraph or section, not per sentence). Re-render only the paragraphs that changed.
4. **Keep a render ledger** (a CSV: script hash, section, system, date, characters). It stops accidental duplicate renders and tells you what you really spend.
5. **Same pipeline after the voice:** save under a new filename → resample to 48 kHz if needed → WaveLab normalization to −14 LUFS / −1 dBTP (news) → VLC sync check.
6. **Credit math (my reasoning, not measured):** you said 2 h of ElevenLabs text-to-speech is about 1 h of final product because of retakes. If retakes move to your local model, most of those hours become finals, so you might get closer to 2 h of finished audio. Whether to change plan is your decision. I'd wait until the blind test.
7. **Risks to keep in mind:** I have not verified whether your ElevenLabs professional clone stays available if you downgrade or cancel. Check their terms before relying on that.

---

## 13. Does the same pipeline cover the sleep channel? (yes, with a separate dataset and LoRA)

Yes, with a separate voice model:

- Train a **second LoRA** on your soft-voice recordings (about 110 wpm, quiet). Same scripts; use the sleep recordings as input and the folder `data\it_sleep`.
- VoxCPM2 can load and swap LoRAs at runtime (`load_lora`, `unload_lora`, `set_lora_enabled`), so one server serves both channels.
- Do **not** use the news LoRA with a "(soft, slow, calm voice)" cue as a shortcut. Test it by all means, but a dedicated LoRA should be steadier over 2-hour episodes.
- Use the sleep chunking and pause values from the old brief (§6.3) and the sleep loudness target (−20 LUFS, −3 dBTP).
- Long episodes: the old brief's resumable job queue (and Part B's job runner) and QA checks apply unchanged.
- "Rome, Softly" (English): the old brief covers English Qwen3-TTS; run the same blind test with sleep text before switching.

---

## 14. Suggested order of work

| Step | Who | Output |
|---|---|---|
| 1 | Integration Engineer | Physical swap on DOPPIO (4080 SUPER replaces the 3060; monitor cables per section 7); VoxCPM2 + data-prep environments; both cards visible in `nvidia-smi` |
| 2 | You, with the scripts | Raw files in `D:\voice\raw`; `prep_clips.py` run; `triage_review.py`; corrections in `review.csv` |
| 2b | You | Apply the NVIDIA sysmem-fallback setting on DOPPIO (section 7); open HWiNFO on the 3090 memory-junction temperature |
| 3 | You | Manifests; **P0 preflight on the 3090**; check the section 5 thresholds |
| 4 | You | Data-scaling ladder (0.5/1/2/4/all h), R1 per rung (two rungs at a time, one per card, if you like) |
| 5 | You | Section 11 evaluation: automated checks, then blind test against ElevenLabs |
| 6 | You | R2 (rank 64) on the 3090 if you want it; pick the final checkpoint |
| 7 | Grok Build (Part B) | Engine service, job runner, GPU role picker, dataset import, A/B listening in the Qt app |
| 8 | You | One real news video through the hybrid workflow (section 12) |

Steps 7 and 2–6 can overlap: Grok Build can start on the app while you prepare data with the scripts by hand.

---


## 15. Licence and policy notes

- VoxCPM2, Qwen3-TTS, dots.tts, CosyVoice 3: Apache-2.0 on code and weights per the cards I read. Keep the licence files and notices. Your fine-tuned LoRA or model is your derivative; the training audio is your own voice.
- **Never train on other people's voices.** Every model's terms forbid cloning without consent. Your own voice is fine.
- Licence files change. Re-check the exact weights licence on the day you download.
- YouTube disclosure: the old brief §9 already covers it. Cloning your own voice for voice-overs does not need the synthetic-content label (YouTube help page quoted there, checked 9 Oct 2026). Realistic AI imitations of real people do. This plan doesn't involve that.
- For a formal licence opinion on a monetized channel, ask Legal Compliance.

---


## 16. What I could not verify (as of 14 Dec 2026)

1. **Every memory and speed figure is from someone else.** Nothing was measured on a 4080 SUPER or 3090. The 16 GB LoRA figure (15.6 GB peak, 2.8 s/step) is one user on an RTX 5060 Ti with 49 clips of about 6 s; I don't know his operating system, and the peak may be PyTorch's reserved memory. Longer clips and your longer dataset may use more.
2. Whether `expandable_segments` works on native Windows, and which PyTorch release (if any) enables it.
3. Whether the VoxCPM training script's SIGTERM/SIGINT checkpoint-on-exit works on Windows.
4. What the "Filtering N / M" token cap means in seconds (8192 tokens), and whether VoxCPM2's LoRA at rank 64 adds measurable memory.
5. Whether 2×8 or 4×4 fit on the 3090 FE at x8 (headless, or with about 23 GB if the monitors are on it).
6. Whisper large-v3 transcription speed and memory on your cards (secondary figures only).
7. How many hours of your voice are enough. No published VoxCPM2 curve; the stop rule is my proposal.
8. Qwen3-TTS figures (22–24 GB plain, 12–14 GB 8-bit, speed) are from the community fork README, carried from the old brief and not re-measured; its GitHub commit list I read could be cached (last commit 17 Mar 2026).
9. dots.tts: fine-tune and inference memory unknown; repository location moved; licence read on 9 Dec, not today.
10. Licences of models other than VoxCPM2 (Apache-2.0, re-read in its README on 14 Dec) are carried from 9 Dec. Re-check the weights licence on the day you download.
11. bitsandbytes on native Windows: a 0.51.0 release exists (11 Dec 2026); I did not verify Windows wheels or CUDA coverage.
12. HWiNFO shared-memory limits and any programmatic way to read the 3090's memory-junction temperature.
13. ElevenLabs items from the old plan (plan numbers, PCM tier, clone behaviour after downgrade).
15. How much VRAM the three monitors take on the 4080 SUPER, and how CUDA orders the two cards on DOPPIO (check with `gpu_info.py`).
14. **Scripts:** all compile. `prep_clips.py`, `triage_review.py`, `make_manifests.py` and `make_config.py` were run on my box against synthetic audio with a **stub** in place of Whisper (so segmenting, resume, review, manifests and config logic ran; real transcription did not). `voxcpm_server.py` was only imported and its token check exercised with the model stubbed. `gpu_info.py` and anything calling VoxCPM, Whisper, bitsandbytes or CUDA were **not run**. `render_test.py`, `make_blind_set.py`, `auto_metrics.py`, `frontend.py` are unchanged from the 4090 version.

---

## 17. Sources (opened on 14 Dec 2026 unless marked "9 Dec")

- VoxCPM fine-tuning guide: https://voxcpm.readthedocs.io/en/latest/finetuning/finetune.html · walkthrough: https://voxcpm.readthedocs.io/en/latest/finetuning/walkthrough.html · fine-tuning FAQ: https://voxcpm.readthedocs.io/en/latest/finetuning/faq.html · general FAQ: https://voxcpm.readthedocs.io/en/latest/faq.html · training script: https://github.com/OpenBMB/VoxCPM/blob/main/scripts/train_voxcpm_finetune.py · README: https://github.com/OpenBMB/VoxCPM
- 16 GB measurement (Somenzi, 18 Nov 2026): https://stefanosomenzi.com/voice-cloning-lora-fine-tuning-voxcpm2-16gb/
- Full SFT on 24 GB (instavar, third party): https://instavar.com/pdf/VoxCPM2_Full_SFT_24GB_GPU_2026.pdf
- Qwen3-TTS: https://github.com/QwenLM/Qwen3-TTS · PR #278: https://github.com/QwenLM/Qwen3-TTS/pull/278 · issue #406: https://github.com/QwenLM/Qwen3-TTS/issues/406 · issue #371: https://github.com/QwenLM/Qwen3-TTS/issues/371 · commits: https://github.com/QwenLM/Qwen3-TTS/commits/main/ · community 8-bit/checkpointing forks: https://github.com/Kreeespy/Qwen3-TTS-FineTune , https://github.com/grimavatar/Qwen3-TTS-Train
- dots.tts: https://github.com/studio-dots-ai/dots.tts
- Whisper speed: https://lucas.rangeltech.net/articles/voice-tts-stt-full-duplex-gpus/ (RTF 0.186, 3090) · https://privocio.com/blog/self-hosted-speech-to-text-docker-whisper-open-source-options (vendor claim)
- Windows memory spill: https://nvidia.custhelp.com/app/answers/detail/a_id/5490/~/system-memory-fallback-for-stable-diffusion · 45× slowdown report (Aug 2026, search result)
- expandable_segments on Windows: https://github.com/pytorch/pytorch/pull/189163
- GDDR6X temperature: https://www.tomshardware.com/news/hwinfo64-adds-gddr6x-temp-monitoring-rtx30series · NVML memory temperature on Windows: https://forums.developer.nvidia.com/t/request-gpu-memory-junction-temperature-via-nvidia-smi-or-nvml-api/168346
- bitsandbytes 0.51.0: https://github.com/bitsandbytes-foundation/bitsandbytes/releases/tag/0.51.0
- From the 9 Dec plan: model licence pages (Fish, OmniVoice, IndexTTS, Higgs, F5-TTS, XTTS-v2, RVC, Seed-VC, CosyVoice 3, Orpheus, Chatterbox), Somenzi's Italian blind tests, terryl.in VoxCPM2 test, cosmonet.info licence overview. Links are in `RTX4090_Voice_Clone_Plan.md` section 13.

---

## Appendix: earlier layouts (kept for reference only)

These were considered before Roberto decided to move the whole project to DOPPIO with both cards. They are no longer planned.

| | **A. Monster, 4080 SUPER alone** | **B. DOPPIO, 3090 alone** |
|---|---|---|
| Usable VRAM | 16 GB (Monster's monitors run on the integrated Radeon, so the card has no display load) | about 24 GB headless, about 23 GB with monitors |
| Training | LoRA 1×16, tight; Qwen 8-bit probably | LoRA 2×8 or 4×4, unverified |
| Inference during training | no, same card | no, same card |
| Note | the 16 GB figures in section 4 still describe this card if it ever trains | the 3090 as fallback |


---


# PART B: Brief for Grok Build (upgrade Roberto's Qt voice app to train and run his own voice clone)

*Everything from here to the end is addressed to Grok Build. Roberto Mazzoni is a tech journalist who makes Italian YouTube narration. This brief was written by his audio/video assistant from research only; it has never run on his hardware.*

## B0. Ground rules

1. **Inspect the repository first. I do not know the app's internals**: language (C++ or Python), Qt version and binding, build system, how it calls Qwen3-TTS today, how it stores settings, threading model, packaging, tests, logging. Do **not** assume anything not in the repo. Write your findings in `docs/ARCH_FINDINGS.md` and a short design in `docs/VOICE_TRAINING_DESIGN.md` **before** writing feature code, and keep changes in small, reviewable steps.
2. **Use only APIs and flags that exist.** Where this brief names a VoxCPM2 or Qwen3-TTS argument, check it against the installed package or the upstream source. If the source and this brief disagree, **the source wins**. Items marked **[UNVERIFIED]** must be tested empirically before you rely on them; record results in `docs/MEASUREMENTS.md`.
3. **Do not change machine settings** (drivers, NVIDIA Control Panel, power limits, monitor or display configuration). Print the exact steps for Roberto instead (see B7).
4. **Licences:** only VoxCPM2 (Apache-2.0), Qwen3-TTS (Apache-2.0) and dots.tts (Apache-2.0, test arm only). Do not add F5-TTS, XTTS-v2, Fish S2-Pro or OmniVoice (non-commercial). Don't commit model weights, voice data or tokens to the repo.
5. **Training audio stays raw:** no denoise, EQ, compression, limiting or loudness normalization on training data. Slicing, and a constant gain on a whole session file at the user's request, are the only allowed edits.
6. The hybrid workflow (local model for drafts and retakes, ElevenLabs for finals that must be perfect) is a user decision. Don't remove or replace anything the app already does with ElevenLabs.

## B1. Goal

Upgrade the existing Qt desktop app (Windows 11) so Roberto can, **inside the app**:
1. import **several hours** of his own recorded voice (one or many long WAV files);
2. have it chunked, transcribed, triaged and reviewed;
3. **fine-tune** a voice model (primary: VoxCPM2 LoRA; backup: Qwen3-TTS 1.7B full fine-tune; test arm: dots.tts zero-shot) as a cancellable background job with progress;
4. choose **which GPU** in DOPPIO runs training and which runs inference (by GPU name or UUID, never by an assumed index), with defaults: **train on the 3090, infer on the 4080 SUPER**;
5. synthesize narration with the resulting voice; and
6. **A/B listen** (blind) between checkpoints, models and ElevenLabs renders.

## B2. Hardware (facts you can rely on)

**Decided by Roberto (14 Dec 2026):** the Qt app and the whole project move to **DOPPIO**. Monster is out of the project (its monitors run on the motherboard's integrated Radeon).

| Item | Fact |
|---|---|
| Machine | **DOPPIO**: Windows 11, AM4, Ryzen 9 5900XT (no integrated graphics), 128 GB RAM. Runs the Qt app, the engine and all jobs **locally** |
| GPU 1 | **RTX 3090 Founders Edition**, 24 GB, Ampere, bf16, main slot, x8. **Default training card** |
| GPU 2 | **RTX 4080 SUPER**, 16 GB, Ada, bf16, second slot (replaces the RTX 3060 12 GB), x8. **Default inference, A/B-render and transcription card** |
| Monitors | Recommended: the three monitors are plugged into the **4080 SUPER**, so the 3090 is headless with the full 24 GB. If Roberto keeps them on the 3090, budget about 1 GB less on it (about 23 GB). Either way, one of the two NVIDIA cards drives the monitors |
| Pooling | The two cards' memory **does not pool**. One job per GPU. Typical use: train on the 3090 while the 4080 SUPER serves inference and A/B renders, or run two experiments in parallel |
| Remote | Not required. Remote or LAN access is optional (B7) |

So the app must handle **two GPUs in one machine**, chosen by **name or UUID**, and must not assume which card is index 0. The CUDA device order can differ from `nvidia-smi`'s order unless `CUDA_DEVICE_ORDER=PCI_BUS_ID` is set [check on DOPPIO]. Keep the design able to work with one GPU too (a card removed), but don't build for Monster.

**Memory rules that drive the design** (all [UNVERIFIED] until you measure; sources and labels are in Part A, sections 4–5):
- VoxCPM2 inference ≈ 8 GB. VoxCPM2 LoRA at micro-batch 1 × accumulation 16 peaked at ≈ 15.6 GB on a 16 GB card in one independent test; micro-batch 2 and 4 ran out of memory there. Therefore **inference and training must not share a GPU**: the job runner must refuse to start training on a GPU that holds an inference model, and must unload it first if the user agrees. With two cards this is normally avoided by the default roles.
- Windows can **silently spill** CUDA memory into system RAM and run extremely slowly instead of failing. The job runner needs a **step-time watchdog** (see B5).
- `nvidia-smi` does not show the GeForce memory-junction temperature on Windows (HWiNFO does). Show GPU core temperature, and tell the user to watch the 3090 in HWiNFO.

## B3. Architecture

Keep the **Qt app free of model code**. Each engine runs as a separate process in its own Python environment (their dependency pins conflict) and the app talks to it over HTTP+JSON on 127.0.0.1. (The same API could later be reached over the LAN, but that is optional.)

```
Qt app (UI, settings, A/B listening, dataset review)
   │  HTTP/JSON (+ WAV) on 127.0.0.1 (LAN optional)
   ▼
Voice Engine Daemon (one per machine, Python, FastAPI or equivalent)
   ├─ GPU inventory (nvidia-smi) and per-GPU lock/lease
   ├─ Job runner: prepare | train | eval | render  (subprocess per job, CUDA_VISIBLE_DEVICES set per job)
   ├─ Inference workers (one per GPU lease), model load/unload, LoRA hot-swap
   ├─ Dataset store (clips, review.csv, manifests), Voice registry (checkpoints + metadata)
   └─ Engines in separate envs: voxcpm (primary), qwen3 (backup), dots (test)
```

Reuse what exists: if the app already has a Qwen3-TTS integration, an engine abstraction, a job queue or a local server, **extend them** rather than adding parallel ones. The scripts in the folder `voice_clone_scripts/` are the reference implementations of the data steps and may be wrapped or ported:

| Script | Use |
|---|---|
| `prep_clips.py` | segment-based, resumable chunking + faster-whisper transcription of long files → `clips/` + `review.csv` |
| `triage_review.py` | risk flags, audit sample → `review_priority.csv` |
| `make_manifests.py` | block-based train/val split, `--subset_hours`, `--max_dur`, VoxCPM and Qwen manifests, steps-per-epoch stats |
| `make_config.py` | writes the VoxCPM2 LoRA YAML from the GPU profile; **default `3090`** (2×8); `3090x`: 4×4 (headless 3090); `4080`: 1×16 (16 GB) |
| `gpu_info.py` | GPU list (index, name, memory, temperature) and a VRAM/temperature logger; `--json` output is the inventory format |
| `voxcpm_server.py` | engine sketch: lazy `/load` and `/unload`, LoRA hot-swap, `VOICE_GPU` and `VOICE_TOKEN` |
| `frontend.py` | text normalization, **must be applied identically to training transcripts and synthesis text** |
| `render_test.py`, `make_blind_set.py`, `auto_metrics.py`, `test_it.txt`, `test_en.txt` | evaluation (B6) |

## B4. Engine daemon API (proposal; adapt to what the repo already has)

Version every route under `/v1` and return `api_version` in `/v1/info` so the app can refuse a mismatched engine.

| Route | Purpose |
|---|---|
| `GET /v1/info` | api_version, machine name, OS, engines available and their env paths, free disk, uptime |
| `GET /v1/gpus` | list: `uuid`, `name`, `index` (PCI-bus order), `pci_bus_id`, `total_mib`, `free_mib`, `temp_c`, `suggested_profile` (3090 or 4080), `leased_by` (job id or inference worker or null) |
| `POST /v1/datasets`, `PUT /v1/datasets/{id}/files/{name}` | create; register a local path (preferred, everything is on DOPPIO), or **resumable chunked upload** of long WAVs (Content-Range + sha256) |
| `POST /v1/datasets/{id}/prepare` | job: segment, transcribe, write clips + review.csv (params: lang, segment_min, prompt) |
| `GET /v1/datasets/{id}/clips?offset&limit&flag`, `PATCH …/clips/{cid}` (text, keep), `GET …/clips/{cid}/audio` | review grid backend; flags from triage |
| `POST /v1/datasets/{id}/manifests` | make_manifests (target, subset_hours, max_dur) → stats incl. steps per epoch |
| `POST /v1/jobs` | create a job: `type` train / eval / render, `gpu` (UUID, or name; default = the configured training GPU), `engine`, `params` (profile, epochs, rank, dataset/manifest) |
| `GET /v1/jobs/{id}` | state, progress (step, total_steps, epoch, loss, sec_per_step, eta), GPU snapshot (used MiB, temp) |
| `GET /v1/jobs/{id}/log?from=<offset>` | log tail for the UI |
| `POST /v1/jobs/{id}/cancel` `{mode: "after_checkpoint" or "now"}`, `POST /v1/jobs/{id}/resume` | cancel/resume (B5) |
| `GET /v1/voices`, `GET /v1/voices/{id}/checkpoints`, `GET …/checkpoints/{ck}/download` | the registry; download of a LoRA adapter (about 208 MB each at rank 32) back to the app machine |
| `POST /v1/workers/{gpu}/load`, `…/unload` | load or free the inference model on a GPU (needs a free lease) |
| `POST /v1/synthesize` | one chunk to WAV (voice, checkpoint, text, seed, steps, gpu); long text goes through the app's existing chunking or a render job |

Voice registry record: voice id, engine, base model id and hash, LoRA config (rank, alpha), dataset id and manifest hash, training params, checkpoints (step, epoch, path), metrics, creation time. Make training reproducible from that record.

## B5. Training job runner (requirements)

- **One job per GPU.** A GPU is *leased* by a training job or an inference worker, never both. Starting a train job on a GPU with a loaded inference model must unload it first (with the user's consent in the UI) or fail clearly.
- **Process model:** spawn the engine's training script as a **subprocess** in the right Python env with `CUDA_DEVICE_ORDER=PCI_BUS_ID` and `CUDA_VISIBLE_DEVICES=<UUID of the chosen card>` (a UUID is unambiguous; an index is only safe with the PCI-bus order) in its environment, so two jobs can run on two cards of one machine. Capture stdout/stderr to a rotating log. Survive the app closing: **jobs live in the daemon**, not in the UI process.
- **States:** queued → preparing → running → cancelling → cancelled | failed | succeeded, plus *paused* (a cancelled job that can resume).
- **Progress:** parse the training script's log lines and/or its TensorBoard event files (VoxCPM logs `loss/diff`, `loss/stop`, `grad_norm`, `lr` and an `epoch` value at `log_interval`). **Read the actual script** (`scripts/train_voxcpm_finetune.py`) to find the format; don't guess. Show step/total, epoch, loss curve, sec/step, ETA, peak VRAM and GPU temperature.
- **Total steps** = `round(epochs × ceil(train_clips ÷ effective_batch))` with effective batch 16 (micro-batch × accumulation). `make_config.py` shows the maths. The UI should offer **epochs** (default 2, range 1–3), **rank** (32 default, 64 as an option), the **GPU profile** (default `3090`) and a **checkpoint interval** (default about every quarter epoch).
- **Cancel and resume.** The VoxCPM script saves checkpoints at `save_interval` and resumes by itself from `<save_path>/latest` when restarted with the same config, and it installs SIGTERM/SIGINT handlers to save on exit. **On Windows a plain terminate may not run Python signal handlers [UNVERIFIED; test it].** Implement two modes: *after next checkpoint* (watch for a new `step_*` folder, then stop the process tree) and *now* (stop immediately; resume from the last checkpoint). Make resume a first-class button.
- **Preflight (fit test):** a "Check this GPU" action that runs a 50-step LoRA job with the chosen profile while logging peak `memory.used` (use `gpu_info.py` logic), then reports pass or fail by the **rules in Part A section 5**: on the 3090, pass if it finishes, peak ≤ about 23,000 MiB (about 22,000 if the monitors are on the 3090), and no step takes more than about 3× the median; on the 4080 SUPER, peak ≤ about 15,000 MiB and the same step-time test. On failure suggest a smaller micro-batch, then `--max_dur 12`, then the other card. Make the thresholds configurable.
- **Slowdown watchdog:** if sec/step exceeds 3× the running median for several consecutive steps, flag "possible GPU memory spill to system RAM" and offer to stop. Show the instruction to set the NVIDIA Control Panel's "CUDA - Sysmem Fallback Policy" to "Prefer No Sysmem Fallback" (the user applies it).
- **Guards:** refuse to start with too little free disk (at least about 50 GB free on the runs drive; Qwen checkpoints are about 4.5 GB each), or when free VRAM on the chosen GPU is below the profile's need. Don't run Whisper (prepare job) and training on the same card at once; by default Whisper runs on the 4080 SUPER and training on the 3090.
- **Evaluation job:** after training, render a fixed set of held-out sentences for **every checkpoint**, compute word-error rate (faster-whisper) and speaker similarity (`auto_metrics.py` logic), count stop failures and text-ignored failures, rank the checkpoints and push the top 2–3 into the A/B screen. Never pick "last checkpoint" automatically.

## B6. Dataset import, review and A/B listening (UI requirements)

**Dataset import (long files).**
- Add one or many WAV files; show total hours, sample rate, channels, and a loudness reading per file. Warn if the format is lossy (MP3/AAC) or if sessions differ by more than about 3 LU (suggest a constant gain, don't process automatically).
- The prepare job is **resumable** and shows per-segment progress (the script segments files in 20-minute pieces at the quietest point). Large files are never loaded whole into RAM.
- **Review grid:** clips sorted by risk (flags from triage), audio playback per row, editable text, keep/discard, filter by flag, a count of "reviewed vs flagged", and an **audit sample** button. Changes are written to the review data on the engine machine.
- **Data-scaling support:** build nested subsets of 0.5, 1, 2, 4 h and all (same validation set), and queue one train job per rung. Show the results side by side (B6 A/B, plus metrics) so the user can apply the stop rule: stop adding data when doubling it improves mean likeness and naturalness by less than about 0.2 points on a 1–5 scale and does not reduce artifacts or word-error rate (a proposal, not a proven threshold).
- Text normalization (`frontend.py`) is applied to transcripts when building manifests and to text at synthesis. Never train on one form and synthesize with another.

**A/B (blind) listening.**
- Pick N renders of the **same text** from different systems: ElevenLabs file (imported WAV), base model zero-shot with a reference clip, LoRA checkpoints, Qwen3 fine-tune, optional dots.tts.
- **Level-match** all renders to the same loudness (the reference script uses −20 LUFS, peak ≤ −3 dBFS) so louder doesn't win; **randomize** the order; **hide** system names (codes T01, T02…) until the user submits scores; store the key and scores in a CSV.
- Scoring per file: naturalness 1–5, likeness 1–5, names and numbers 1–5, artifact count, would-publish yes/no, notes. Show averages per system after reveal. Include an option to put the **same file twice** under two codes to measure the listener's own noise.
- Playback: the app's own audio output at 48 kHz, with a loop-section button and instant switching at the same timestamp. Don't use a processing chain.
- Reuse the decision rules from Part A section 11.3: a local model is good enough for drafts at naturalness and likeness ≥ 3.5 with at most 3 artifacts per 2 minutes, and for routine finals if within 0.3 points of ElevenLabs on all three scores with at most 1 artifact per 2 minutes.

## B7. GPU selection (local, two cards), with remote use optional

**Default roles:** **training on the 3090**, **inference, A/B renders and transcription on the 4080 SUPER**. Both defaults are settings the user can change.

**Identifying cards.** Never assume which card is index 0 or index 1. Identify each GPU by its **name** ("NVIDIA GeForce RTX 3090", "NVIDIA GeForce RTX 4080 SUPER") or, better, its **UUID**, which is unique. Indices are only a display convenience. CUDA's default device ordering can differ from `nvidia-smi`'s ordering unless `CUDA_DEVICE_ORDER=PCI_BUS_ID` is set in the child process, so set that variable in every training subprocess and inference worker, and pass the card as `CUDA_VISIBLE_DEVICES=<UUID>`. `gpu_info.py` lists index, name, UUID and PCI bus id. Resolve the defaults by name at start-up; if a name is missing or appears twice, ask the user instead of guessing. Store the chosen UUID in settings and warn if it disappears (card swapped or removed).

**Selection UI.** A "Compute" settings page that lists the local GPUs from `GET /v1/gpus`: name, UUID (short form), total/free VRAM, core temperature, and what holds the lease. Show two selectors: **Training GPU** (default 3090) and **Inference / A-B GPU** (default 4080 SUPER), plus the training profile (default `3090`). The daemon can run a training job on one card and an inference worker on the other at the same time; that is the normal state. Two training jobs in parallel (one per card) are allowed for experiments; in that case inference waits. Do **not** offer to combine the two cards for one job.

**Steps the user applies himself (show them as help text; never apply them):**
1. NVIDIA Control Panel → Manage 3D settings → "CUDA - Sysmem Fallback Policy" → "Prefer No Sysmem Fallback", on DOPPIO.
2. Keep HWiNFO open on the 3090's "GPU Memory Junction Temperature" during long training jobs.
3. Monitor cables: into the 4080 SUPER (recommended) or the 3090. The physical card swap is done by the Integration Engineer.

**Remote or LAN use: optional, not required.** The app and the engine run on the same DOPPIO machine, so the engine binds to `127.0.0.1` by default and **no firewall rule is needed**. If a remote client is ever wanted, the daemon may optionally bind to the LAN with a bearer token (the sketch `voxcpm_server.py` supports `VOICE_TOKEN`), LAN only, no port forwarding; that would then need a firewall rule that Roberto adds himself. Don't build remote features unless he asks.

**Resilience (local):** jobs live in the daemon, so closing the app does not stop them; on reconnect the app lists jobs and their state. Handle engine restarts (a job found `running` with no process becomes `paused` and offers resume). Compare `api_version` and explain a mismatch.

## B8. Qt-side requirements

- Never block the UI thread on network, disk or audio decoding. Use the app's existing async pattern (inspect the repo): Qt networking with signals, or the existing worker mechanism.
- Long operations show progress and are cancellable. Errors are shown with the log tail and the suggested fix (for example, the out-of-memory advice from the decision rule).
- Settings are persisted and validated; changing the engine never loses the registry of voices already trained.
- Add logging with a rotating file (job id, GPU index, step times, peak VRAM, errors).
- Keep the existing ElevenLabs and Qwen3 paths working. Add tests for the pure logic (step maths, manifest stats, decision-rule evaluation, token handling) and a **fake engine** that implements the API with canned data, so the UI can be developed and tested without a GPU.

## B9. Acceptance criteria

The work is accepted when **all** of these hold. "Verified" means demonstrated with logs or screenshots, not asserted.

1. **Repo inspection first.** `docs/ARCH_FINDINGS.md` exists and describes the app's actual language, build, settings, threading and current Qwen3 integration; the design doc follows from it.
2. **Fake-engine mode:** the full UI flow (import → review → train → evaluate → A/B) works against a fake engine with no GPU.
3. **Local training on one GPU:** a LoRA job started from the UI runs the real VoxCPM2 training script on the chosen card, shows live progress (step, epoch, loss, sec/step, ETA, VRAM, temperature), writes checkpoints, and ends in `succeeded`. A real run on DOPPIO's 3090 is recorded in `docs/MEASUREMENTS.md` (peak MiB, sec/step).
4. **Preflight:** "Check this GPU" produces pass/fail from the Part A section 5 thresholds, and its result is shown with the measured peak.
5. **Cancel and resume:** *after next checkpoint* and *now* both work on Windows 11; a cancelled job resumes from its last checkpoint and continues the step count (verified by killing a job mid-run).
6. **Out-of-memory handling:** a deliberately too-large profile (for example micro-batch 4 on 16 GB) ends in a clear `failed` with the OOM message and the suggestion to use a smaller micro-batch, then `--max_dur 12`, then the other card.
7. **Spill watchdog:** a simulated slow-step sequence triggers the warning (unit test).
8. **GPU lease:** starting training on a GPU that has an inference model loaded either unloads it after confirmation or refuses; training and inference are never active on the same GPU.
9. **Two GPUs on DOPPIO:** by default a training job runs on the 3090 while a render runs on the 4080 SUPER at the same time (verified on DOPPIO). Cards are selected by **name or UUID**; a test checks that the choice still lands on the right card when the CUDA device order differs from `nvidia-smi` (for example by starting with `CUDA_DEVICE_ORDER` unset in the parent), because every child process sets `CUDA_DEVICE_ORDER=PCI_BUS_ID` and uses the UUID.
10. **Local engine lifecycle:** the engine listens on 127.0.0.1 only by default; closing the app mid-job does not stop the job; reopening shows it. (Remote/LAN access is optional and not required for acceptance.)
11. **Long files:** a multi-hour WAV (at least 3 hours; generate or use real) is imported without loading it whole into RAM (RAM stays under a stated bound), the prepare job is interrupted and resumed with no duplicate or missing clips, and the review grid lists clips sorted by risk with playable audio and editable text.
12. **Scaling subsets:** nested subsets (0.5/1/2/4 h/all) are created with a shared validation set, and one train job per subset can be queued.
13. **Checkpoint evaluation:** after a run, every checkpoint is rendered on held-out sentences, scored (word-error rate, speaker similarity, stop/ignore failures) and ranked; the top 2–3 appear in the A/B screen.
14. **Blind A/B:** renders are level-matched, shuffled and anonymous until scores are submitted; scores and key are saved to CSV; the twin-file noise check works.
15. **Text-normalization parity:** the same `frontend.normalize` output is used for training transcripts and synthesis text (unit test with the sample sentences).
16. **Raw audio rule:** no function in the import/prepare path applies denoise, EQ, compression, limiting or loudness normalization to the clips (code review plus a test that clip samples equal source samples, apart from mono mixdown if the source is stereo).
17. **Licences and secrets:** only Apache-2.0 models are wired in; no weights, voice data or tokens are committed.
18. **Nothing breaks:** the existing Qwen3-TTS and ElevenLabs features still pass their existing tests (add some if none exist).

## B10. Suggested order for Grok Build

1. Inspect the repo, write the findings and the design (acceptance 1).
2. Define the API and build the **fake engine** plus the app-side client and Compute settings page (2, 8, 10 partially).
3. Wrap the data scripts as prepare/triage/manifests jobs; build the import and review UI (11, 12).
4. Real training job runner with progress, preflight, watchdog, cancel/resume (3–7).
5. Evaluation job and A/B screen (13–14).
6. GPU leases and GPU role selection by name/UUID (8, 9), then the local engine lifecycle (10).
7. Packaging notes for Roberto: how to install the engine environments on DOPPIO (list the commands; don't run them), the NVIDIA sysmem-fallback setting, HWiNFO advice.

## B11. Decisions (resolved 14 Dec 2026)

- **Where the app runs:** decided. The Qt app and the whole project move to **DOPPIO**, with the 3090 and the 4080 SUPER (which replaces the RTX 3060). Monster is out of the project; its monitors run on the motherboard's integrated Radeon.
- **Monitors:** recommended that the 4080 SUPER drives the three monitors and the 3090 stays headless for training (full 24 GB). Roberto can override; if the monitors stay on the 3090, budget about 1 GB less on it.
- **Still open, minor:** which languages and which voice profiles (news, sleep) get their own datasets and LoRAs. The plan assumes **separate datasets and LoRAs** for news and soft/sleep voice.
- **Still open, minor:** whether ElevenLabs rendering should be callable from the A/B screen or imported as WAV only (the plan assumes import only).
