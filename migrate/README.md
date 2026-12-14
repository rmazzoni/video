# VID migration to DOPPIO

Run this on DOPPIO after the VID folder has been copied. The default action is a check. It does not change drivers, the NVIDIA Control Panel, or monitor cables.

The voice plan is `Voice_Clone_Plan_4080_3090.md`. The data-preparation scripts are in `voice_clone_scripts`. Training uses the RTX 3090. Italian speech, transcription, and A/B renders use the RTX 4080 SUPER. The two cards do not share one job.

## Check

```powershell
cd D:\VID\src\migrate
powershell -NoProfile -ExecutionPolicy Bypass -File .\Migrate-To-DOPPIO.ps1
```

`RUN_ON_DOPPIO.cmd` does the same check.

## Apply

```powershell
powershell -NoProfile -ExecutionPolicy Bypass -File .\Migrate-To-DOPPIO.ps1 -Apply
powershell -NoProfile -ExecutionPolicy Bypass -File .\Migrate-To-DOPPIO.ps1 -Apply -InstallEnvs
powershell -NoProfile -ExecutionPolicy Bypass -File .\Migrate-To-DOPPIO.ps1 -Apply -InstallEnvs -DownloadModels
```

`--apply` rewrites `src\config\comfy.yaml`, `config\sleepy.yaml`, and `config\recent_projects.yaml` from `F:\VID` to this copy, writes `config\compute.yaml`, and creates `D:\voice` (raw audio, scripts, and the plan). A missing shelved episode path is cleared. Reference clips inside this tree are kept.

`--install-envs` creates three environments:

- `venv` with Python 3.11, then `install.ps1` from step 3 (CUDA 12.8 PyTorch and `requirements.txt`). That installer also pulls the Ollama `llama3` model. The app settings currently name `qwen3:8b`.
- `voice\venv` with Python 3.12 and the copied Qwen3-TTS checkout
- `D:\voice\venv` with Python 3.11, VoxCPM2, and the clip tools

A copied virtual environment is renamed, not reused. `--download-models` fetches the VoxCPM2 weights. The Qwen weights are already in `voice\models` when that folder was copied.

## What you still do by hand

`D:\voice\MANUAL_STEPS.txt` repeats these:

1. Plug the three monitors into the RTX 4080 SUPER and leave the RTX 3090 headless.
2. Set NVIDIA Control Panel, CUDA - Sysmem Fallback Policy, to Prefer No Sysmem Fallback.
3. Watch the 3090 memory-junction temperature in HWiNFO during training.
4. Put the raw Italian WAV files in `D:\voice\raw`, then run the `prep_clips.py` command printed in the report.

This program does not start training and does not add the training screens to the Qt app.
