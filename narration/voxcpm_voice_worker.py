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

try:
    from text_chunker import (
        CLAUSE_PAUSE_MS,
        MAX_WORDS_PER_CHUNK,
        SENTENCE_PAUSE_MS,
        split_paragraph,
        stitch_chunks,
    )
except ImportError:
    from narration.text_chunker import (
        CLAUSE_PAUSE_MS,
        MAX_WORDS_PER_CHUNK,
        SENTENCE_PAUSE_MS,
        split_paragraph,
        stitch_chunks,
    )


def _fail(message: str) -> None:
    print(f"ERROR {message}", flush=True)
    print(message, file=sys.stderr, flush=True)
    raise SystemExit(1)


def _job_int(job: dict, key: str, default: int) -> int:
    value = job.get(key, default)
    if value is None:
        return int(default)
    return int(value)


def _register_cuda_dlls() -> None:
    if not hasattr(os, "add_dll_directory"):
        return
    site = Path(sys.prefix) / "Lib" / "site-packages"
    for rel in ("torch/lib", "nvidia/cublas/bin", "nvidia/cudnn/bin", "ctranslate2"):
        folder = site / rel
        if folder.is_dir():
            os.add_dll_directory(str(folder))
            os.environ["PATH"] = str(folder) + os.pathsep + os.environ.get("PATH", "")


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


def _iter_lora_modules(tts_model):
    iterator = getattr(tts_model, "_iter_lora_modules", None)
    if callable(iterator):
        return list(iterator())
    from voxcpm.modules.layers.lora import LoRALinear

    return [module for module in tts_model.modules() if isinstance(module, LoRALinear)]


_CUDAGRAPH_OFF = {"0", "false", "no", "off"}
_CUDAGRAPH_TARGETS = (
    "base_lm.forward_step",
    "residual_lm.forward_step",
    "feat_encoder",
    "feat_decoder.estimator",
)


def _cudagraphs_requested(job: dict | None = None) -> bool:
    if job is not None and job.get("cudagraphs") is False:
        return False
    flag = os.environ.get("VID_VOXCPM_CUDAGRAPHS", "").strip().lower()
    return flag not in _CUDAGRAPH_OFF


def _cudagraph_target(tts_model, name: str):
    if name == "base_lm.forward_step":
        return tts_model.base_lm.forward_step
    if name == "residual_lm.forward_step":
        return tts_model.residual_lm.forward_step
    if name == "feat_encoder":
        return tts_model.feat_encoder
    if name == "feat_decoder.estimator":
        return tts_model.feat_decoder.estimator
    raise KeyError(name)


def _set_cudagraph_target(tts_model, name: str, value) -> None:
    if name == "base_lm.forward_step":
        tts_model.base_lm.forward_step = value
        return
    if name == "residual_lm.forward_step":
        tts_model.residual_lm.forward_step = value
        return
    if name == "feat_encoder":
        tts_model.feat_encoder = value
        return
    if name == "feat_decoder.estimator":
        tts_model.feat_decoder.estimator = value
        return
    raise KeyError(name)


def _restore_cudagraph_originals(tts_model) -> None:
    originals = getattr(tts_model, "_cudagraph_originals", None)
    if not originals:
        return
    for name, fn in originals.items():
        _set_cudagraph_target(tts_model, name, fn)


def _enable_cudagraphs(model, job: dict | None = None) -> int:
    """Wrap the four VoxCPM2 hot paths with CUDA graphs. No extra compiler backend."""
    tts_model = model.tts_model
    tts_model._cudagraphs_active = False
    if not _cudagraphs_requested(job):
        print("CUDA graphs disabled", file=sys.stderr, flush=True)
        return 0
    originals = {name: _cudagraph_target(tts_model, name) for name in _CUDAGRAPH_TARGETS}
    tts_model._cudagraph_originals = originals
    tts_model._feat_encoder_raw = originals["feat_encoder"]
    try:
        import torch

        wrapped = 0
        for name, fn in originals.items():
            _set_cudagraph_target(
                tts_model,
                name,
                torch.compile(fn, backend="cudagraphs", fullgraph=True),
            )
            wrapped += 1
        tts_model._cudagraphs_active = True
        print(f"CUDA graphs enabled ({wrapped} targets)", file=sys.stderr, flush=True)
        return wrapped
    except Exception as exc:
        _restore_cudagraph_originals(tts_model)
        tts_model._cudagraphs_active = False
        print(
            f"Warning: CUDA graphs wrap failed ({exc}); continuing in eager mode",
            file=sys.stderr,
            flush=True,
        )
        return 0


def _disable_cudagraphs(model) -> None:
    """Restore eager methods and drop CUDA graph memory."""
    tts_model = model.tts_model
    _restore_cudagraph_originals(tts_model)
    tts_model._cudagraphs_active = False
    try:
        import torch

        if torch.cuda.is_available():
            torch.cuda.empty_cache()
    except Exception:
        pass


def _merge_lora_weights(model) -> int:
    """Fold LoRA adapters into the base Linear weights once after load."""
    import torch

    merged = 0
    with torch.no_grad():
        for module in _iter_lora_modules(model.tts_model):
            if int(getattr(module, "r", 0) or 0) <= 0:
                continue
            if module.lora_A is None or module.lora_B is None:
                continue
            delta = (module.lora_B.float() @ module.lora_A.float()) * module.scaling
            module.weight.data.add_(
                delta.to(dtype=module.weight.dtype, device=module.weight.device)
            )
            module.r = 0
            module.lora_A = None
            module.lora_B = None
            merged += 1
    print(f"Merged {merged} LoRA layers", file=sys.stderr, flush=True)
    return merged


def _clean_tts_text(text: str) -> str:
    cleaned = str(text or "").replace("\n", " ")
    return re.sub(r"\s+", " ", cleaned)


def _prompt_cache_key(ref_audio: str, ref_text: str):
    path = os.path.abspath(ref_audio)
    return (path, os.path.getmtime(path), str(ref_text))


def _cached_prompt_cache(model, ref_audio: str, ref_text: str):
    key = _prompt_cache_key(ref_audio, ref_text)
    store = getattr(model, "_vid_prompt_caches", None)
    if store is None:
        store = {}
        model._vid_prompt_caches = store
    cached = store.get(key)
    if cached is not None:
        return cached
    cache = model.tts_model.build_prompt_cache(
        prompt_text=ref_text,
        prompt_wav_path=ref_audio,
        reference_wav_path=ref_audio,
    )
    store[key] = cache
    model._vid_prompt_cache_builds = int(getattr(model, "_vid_prompt_cache_builds", 0)) + 1
    return cache


def _generate_chunk_once(model, text: str, prompt_cache, cfg: float, steps: int, seed):
    wav, _, _ = model.tts_model.generate_with_prompt_cache(
        target_text=_clean_tts_text(text),
        prompt_cache=prompt_cache,
        cfg_value=cfg,
        inference_timesteps=steps,
        retry_badcase=True,
        max_len=4096,
        seed=seed,
    )
    return wav.squeeze(0).cpu().numpy()


def _generate_chunk(model, text: str, prompt_cache, cfg: float, steps: int, seed):
    try:
        return _generate_chunk_once(model, text, prompt_cache, cfg, steps, seed)
    except Exception:
        if not getattr(model.tts_model, "_cudagraphs_active", False):
            raise
        print("CUDA graphs failed, falling back to eager mode", file=sys.stderr, flush=True)
        _disable_cudagraphs(model)
        return _generate_chunk_once(model, text, prompt_cache, cfg, steps, seed)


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
        model = VoxCPM.from_pretrained(
            str(job["model"]),
            load_denoiser=False,
            optimize=False,
            device="cuda:0",
            lora_weights_path=str(job["lora"]),
        )
        _merge_lora_weights(model)
        _enable_cudagraphs(model, job)
        return model
    except Exception as exc:
        message = str(exc)
        if "out of memory" in message.lower():
            _fail(
                "The Italian voice ran out of memory on the 4080 SUPER. "
                "Unload ComfyUI, then speak again. Do not move this job to the 3090."
            )
        _fail(f"Could not load the Italian voice: {exc}")


def _speak_loaded(model, job: dict) -> None:
    import soundfile as sf
    try:
        from frontend import normalize
    except Exception as exc:
        _fail(f"Could not import the voice stack: {exc}")

    ref_audio = str(job.get("ref_audio") or "")
    ref_text = str(job.get("ref_text") or "").strip()
    sample_rate = int(model.tts_model.sample_rate)
    cfg = float(job.get("cfg", 2.0))
    steps = int(job.get("steps", 15))
    fixed_seed = job.get("seed", 1234)
    max_words = _job_int(job, "max_words_per_chunk", MAX_WORDS_PER_CHUNK)
    clause_pause = _job_int(job, "clause_pause_ms", CLAUSE_PAUSE_MS)
    sentence_pause = _job_int(job, "sentence_pause_ms", SENTENCE_PAUSE_MS)
    max_internal_pause = _job_int(job, "max_internal_pause_ms", 220)
    keep_internal_pause = _job_int(job, "keep_internal_pause_ms", 180)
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
        chunks = split_paragraph(spoken, max_words_per_chunk=max_words)
        if not chunks:
            _fail(f"Scene {scene_id} has nothing to speak after normalization.")
        print(f"SPEAK {scene_id}", flush=True)
        rendered = []
        try:
            prompt_cache = _cached_prompt_cache(model, ref_audio, ref_text)
            for chunk_index, (text, break_type) in enumerate(chunks):
                scene_seed = scene.get("seed", fixed_seed)
                audio = _generate_chunk(
                    model,
                    text,
                    prompt_cache,
                    cfg,
                    steps,
                    None if scene_seed is None else int(scene_seed) + chunk_index,
                )
                rendered.append((_as_mono(audio), break_type))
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
        if not rendered:
            _fail(f"Scene {scene_id} produced no audio.")
        stitched = stitch_chunks(
            rendered,
            sample_rate,
            clause_pause_ms=clause_pause,
            sentence_pause_ms=sentence_pause,
            max_internal_pause_ms=max_internal_pause,
            keep_internal_pause_ms=keep_internal_pause,
        )
        sf.write(str(scene["wav"]), stitched, sample_rate, subtype="PCM_16")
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
