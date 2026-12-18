"""VoxCPM2 Italian narration worker.

Run this only with D:\\voice\\venv\\Scripts\\python.exe.
The VID window must not import voxcpm. Heavy imports stay inside main().

The LoRA directory is named for the 3090 that trained it. This process
renders on the 4080 SUPER and refuses any other card.
"""

from __future__ import annotations

import json
import os
import re
import sys
from pathlib import Path

MAX_CHUNK_CHARS = 250
CHUNK_PAUSE_S = 0.45


def _fail(message: str) -> None:
    print(f"ERROR {message}", flush=True)
    print(message, file=sys.stderr, flush=True)
    raise SystemExit(1)


def _fit_chunk(text: str, limit: int) -> list:
    remaining = " ".join(text.split())
    if len(remaining) <= limit:
        return [remaining] if remaining else []
    chunks = []
    while len(remaining) > limit:
        window = remaining[:limit]
        cut = window.rfind(" ")
        if cut < limit // 2:
            cut = limit
        chunks.append(remaining[:cut].strip())
        remaining = remaining[cut:].strip()
    if remaining:
        chunks.append(remaining)
    return [chunk for chunk in chunks if chunk]


def chunk_narration(text: str, limit: int = MAX_CHUNK_CHARS) -> list:
    """Return (chunk, pause_after_seconds) after the training normalizer.

    Sentences stay under 250 characters, the same limit Voice Bench uses.
    A break between those pieces waits 0.45 s. A hard split inside one
    long sentence does not. The last piece has no trailing pause.
    """
    flat = " ".join(str(text or "").split())
    if not flat:
        return []
    raw = [part.strip() for part in re.split(r"(?<=[.!?:;])\s+", flat) if part.strip()]
    groups = []
    current = ""
    for sentence in raw:
        if current and len(current) + 1 + len(sentence) > limit:
            groups.append(current)
            current = sentence
        else:
            current = (current + " " + sentence).strip()
    if current:
        groups.append(current)
    pieces = []
    for group_index, group in enumerate(groups):
        parts = _fit_chunk(group, limit)
        last_group = group_index == len(groups) - 1
        for part_index, part in enumerate(parts):
            last_part = part_index == len(parts) - 1
            pause = CHUNK_PAUSE_S if last_part and not last_group else 0.0
            pieces.append((part, pause))
    return pieces


def _register_cuda_dlls() -> None:
    if not hasattr(os, "add_dll_directory"):
        return
    site = Path(sys.prefix) / "Lib" / "site-packages"
    for rel in ("torch/lib", "nvidia/cublas/bin", "nvidia/cudnn/bin", "ctranslate2"):
        folder = site / rel
        if folder.is_dir():
            os.add_dll_directory(str(folder))
            os.environ["PATH"] = str(folder) + os.pathsep + os.environ.get("PATH", "")


def _silence(sample_rate: int, seconds: float):
    import numpy as np
    count = int(round(float(sample_rate) * max(0.0, float(seconds))))
    return np.zeros(count, dtype=np.float32)


def _as_mono(wav):
    import numpy as np
    audio = np.asarray(wav, dtype=np.float32).reshape(-1)
    return np.clip(audio, -1.0, 1.0)


def _require_4080() -> str:
    visible = os.environ.get("CUDA_VISIBLE_DEVICES", "").strip()
    if not visible:
        _fail(
            "CUDA_VISIBLE_DEVICES is empty. "
            "The Italian voice will not pick a GPU by index."
        )
    import torch
    if not torch.cuda.is_available():
        _fail("CUDA is not available. The Italian voice renders on the 4080 SUPER.")
    name = torch.cuda.get_device_name(0)
    upper = name.upper()
    if "4080" not in upper or "3090" in upper:
        _fail(
            f"This process sees {name}. "
            "Italian narration renders on the 4080 SUPER, not the 3090."
        )
    return name


def _load_model(job: dict):
    if str(job.get("lang") or "it") != "it":
        _fail("This voice speaks Italian.")
    try:
        from voxcpm import VoxCPM
    except Exception as exc:
        _fail(f"Could not import the voice stack: {exc}")
    ref_audio = str(job.get("ref_audio") or "")
    ref_text = str(job.get("ref_text") or "").strip()
    if not ref_audio or not os.path.isfile(ref_audio):
        _fail(f"Reference clip not found: {ref_audio}")
    if not ref_text:
        _fail("The reference transcript is empty.")
    try:
        return VoxCPM.from_pretrained(
            str(job["model"]),
            load_denoiser=False,
            optimize=False,
            device="cuda:0",
            lora_weights_path=str(job["lora"]),
        )
    except Exception as exc:
        message = str(exc)
        if "out of memory" in message.lower():
            _fail(
                "The Italian voice ran out of memory on the 4080 SUPER. "
                "Unload ComfyUI, then speak again. Do not move this job to the 3090."
            )
        _fail(f"Could not load the Italian voice: {exc}")


def _speak_loaded(model, job: dict) -> None:
    import numpy as np
    import soundfile as sf
    try:
        from frontend import normalize
    except Exception as exc:
        _fail(f"Could not import the voice stack: {exc}")

    ref_audio = str(job.get("ref_audio") or "")
    ref_text = str(job.get("ref_text") or "").strip()
    sample_rate = int(model.tts_model.sample_rate)
    cfg = float(job.get("cfg", 2.1))
    steps = int(job.get("steps", 16))
    seed = int(job.get("seed", 1234))
    scenes = job.get("scenes") or []
    total = len(scenes)
    for index, scene in enumerate(scenes, start=1):
        scene_id = int(scene["id"])
        raw = str(scene.get("text") or "").strip()
        if not raw:
            _fail(f"Scene {scene_id} has nothing to speak.")
        try:
            spoken = normalize(raw, "it").strip()
        except Exception as exc:
            _fail(f"Scene {scene_id} could not be normalized: {exc}")
        chunks = chunk_narration(spoken)
        if not chunks:
            _fail(f"Scene {scene_id} has nothing to speak after normalization.")
        print(f"SPEAK {scene_id}", flush=True)
        pieces = []
        try:
            for chunk_index, (text, pause) in enumerate(chunks):
                audio = model.generate(
                    text=text,
                    prompt_wav_path=ref_audio,
                    prompt_text=ref_text,
                    reference_wav_path=ref_audio,
                    cfg_value=cfg,
                    inference_timesteps=steps,
                    seed=seed + chunk_index,
                )
                pieces.append(_as_mono(audio))
                if pause > 0:
                    pieces.append(_silence(sample_rate, pause))
        except SystemExit:
            raise
        except Exception as exc:
            message = str(exc)
            if "out of memory" in message.lower():
                _fail(
                    "The Italian voice ran out of memory on the 4080 SUPER. "
                    "Unload ComfyUI, then speak again. Do not move this job to the 3090."
                )
            _fail(f"Scene {scene_id} failed: {exc}")
        if not pieces:
            _fail(f"Scene {scene_id} produced no audio.")
        sf.write(str(scene["wav"]), np.concatenate(pieces), sample_rate, subtype="PCM_16")
        print(f"PROGRESS {index} {total} {scene_id}", flush=True)


def _read_job_file(path: str) -> dict:
    try:
        with open(path, "r", encoding="utf-8") as handle:
            job = json.load(handle)
    except (OSError, json.JSONDecodeError) as exc:
        _fail(f"Could not read the voice job: {exc}")
    if not isinstance(job, dict):
        _fail("The voice job is not a JSON object.")
    return job


def main() -> None:
    """Speak one job file, then unload. Used when nothing is kept warm."""
    if len(sys.argv) != 2:
        _fail("Voice worker expects one job json path.")
    job = _read_job_file(sys.argv[1])
    _register_cuda_dlls()
    device_name = _require_4080()
    print(f"Rendering on {device_name}", file=sys.stderr, flush=True)
    import torch
    model = _load_model(job)
    try:
        _speak_loaded(model, job)
    finally:
        del model
        if torch.cuda.is_available():
            torch.cuda.empty_cache()


def serve() -> None:
    """Load the clone once and speak each JSON job from stdin."""
    _register_cuda_dlls()
    device_name = _require_4080()
    print(f"Rendering on {device_name}", file=sys.stderr, flush=True)
    model = None
    while True:
        line = sys.stdin.readline()
        if not line:
            return
        try:
            job = json.loads(line)
        except json.JSONDecodeError as exc:
            _fail(f"Could not read the voice job: {exc}")
        if not isinstance(job, dict):
            _fail("The voice job is not a JSON object.")
        command = str(job.get("cmd") or "speak")
        if command == "quit":
            return
        if command == "load":
            model = _load_model(job)
            print("READY", flush=True)
            continue
        if model is None:
            _fail("The Italian voice is not loaded.")
        _speak_loaded(model, job)
        print("JOB DONE", flush=True)


if __name__ == "__main__":
    if len(sys.argv) == 2 and sys.argv[1] == "--serve":
        serve()
    else:
        main()
