# voice_clone_scripts (14 Dec 2026, revised for DOPPIO with two GPUs)

Companion to ../Voice_Clone_Plan_4080_3090.md. Windows 11, Python 3.10-3.12.
Platform: DOPPIO with RTX 3090 (24 GB, training) and RTX 4080 SUPER (16 GB, inference, A/B renders, transcription; monitors recommended).

Order of use:
1. gpu_info.py            list GPUs (index, name, UUID, default role) / log VRAM while a job runs (--watch 5 --csv file)
2. prep_clips.py          long raw WAVs -> clips + review.csv (segmented, resumable, faster-whisper large-v3)
3. triage_review.py       rank clips by risk; fix text in review.csv by id
4. make_manifests.py      train/val manifests (voxcpm or qwen), --subset_hours, --max_dur, steps per epoch
5. make_config.py         VoxCPM2 LoRA YAML; default profile 3090 (2x8); 3090x = 4x4; 4080 = 1x16 (16 GB)
6. render_test.py / make_blind_set.py / auto_metrics.py / test_it.txt / test_en.txt   evaluation (unchanged from the 4090 set)
7. voxcpm_server.py       engine sketch for the Qt app (lazy load/unload, LoRA swap, VOICE_TOKEN);
                          default GPU = 4080 SUPER, picked by name and passed to CUDA as a UUID. VOICE_GPU overrides (name, UUID, or index).
frontend.py is shared by training and synthesis (unchanged).

Pick cards by name or UUID, not by index: CUDA's device order can differ from nvidia-smi's unless CUDA_DEVICE_ORDER=PCI_BUS_ID is set.

Status: all files compile. prep_clips/triage_review/make_manifests/make_config ran on synthetic audio with a stubbed Whisper.
voxcpm_server.py GPU selection was tested with a fake nvidia-smi. Nothing was run against real VoxCPM2, Whisper, CUDA or bitsandbytes.
