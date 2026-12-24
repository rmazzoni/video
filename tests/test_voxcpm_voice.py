"""The Italian clone stays out of the Qt process and off the 3090."""

import ast
import json
import os
import sys
import tempfile
import unittest
import wave
from pathlib import Path
from unittest.mock import patch

import narration.voxcpm_voice as voice
import narration.voxcpm_voice_worker as worker
from narration.paragraph_join import (
    gapped_ffmpeg_command,
    pause_before_next_ms,
    timings_with_paragraph_gaps,
    write_joined_mp3,
)
from narration.voxcpm_voice import (
    CFG_VALUE,
    LORA_DIR,
    MODEL_DIR,
    POLISH_FILTER,
    POLISH_PREFILTER,
    polish_apply_filter,
    REF_TEXT,
    REF_WAV,
    SEED,
    STEPS,
    VOICE_ID,
    VOICE_PYTHON,
    mp3_ffmpeg_args,
    rate_factor,
    select_inference_gpu,
    shutdown_italian_voice,
    synthesize_scenes,
    text_token,
    validate_request,
)
from narration.voxcpm_voice_worker import (
    _cached_prompt_cache,
    _clean_tts_text,
    _disable_cudagraphs,
    _enable_cudagraphs,
    _generate_chunk,
    _merge_lora_weights,
    split_paragraph,
)
from ui.pipeline_controller import PipelineController


def _module_imports(path: Path):
    tree = ast.parse(path.read_text(encoding="utf-8"))
    imported = []
    for node in tree.body:
        if isinstance(node, ast.Import):
            imported.extend(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            imported.append(node.module or "")
    return imported


class ItalianVoiceContractTests(unittest.TestCase):
    def test_worker_stays_out_of_the_app_process(self):
        saved = {name: sys.modules.get(name) for name in ("voxcpm", "torch", "frontend")}
        sys.modules.pop("voxcpm", None)
        sys.modules.pop("torch", None)
        sys.modules.pop("frontend", None)
        try:
            import narration.voxcpm_voice_worker  # noqa: F401
            import narration.voxcpm_voice  # noqa: F401
            self.assertNotIn("voxcpm", sys.modules)
            self.assertNotIn("torch", sys.modules)
            self.assertNotIn("frontend", sys.modules)
        finally:
            for name, module in saved.items():
                if module is None:
                    sys.modules.pop(name, None)
                else:
                    sys.modules[name] = module
        for path in (Path(worker.__file__), Path(voice.__file__)):
            imported = _module_imports(path)
            self.assertFalse(any(name.split(".")[0] in {"voxcpm", "torch", "frontend"} for name in imported))
        source = Path(worker.__file__).read_text(encoding="utf-8")
        self.assertIn("load_denoiser=False", source)
        self.assertIn("optimize=False", source)
        self.assertNotIn("VOXCPM_OPTIMIZE", source)
        self.assertNotIn("triton", source.lower())
        self.assertIn('backend="cudagraphs"', source)
        self.assertIn("_enable_cudagraphs", source)
        self.assertIn("_disable_cudagraphs", source)
        self.assertIn("VID_VOXCPM_CUDAGRAPHS", source)
        self.assertIn("_merge_lora_weights", source)
        self.assertLess(source.index("_merge_lora_weights(model)"), source.index("_enable_cudagraphs(model, job)"))
        self.assertIn("build_prompt_cache", source)
        self.assertIn("generate_with_prompt_cache", source)
        self.assertIn("reference_wav_path=ref_audio", source)
        self.assertIn("cfg_value=cfg", source)
        self.assertIn("inference_timesteps=steps", source)
        self.assertIn("retry_badcase=True", source)
        self.assertIn('device="cuda:0"', source)
        self.assertIn("4080", source)
        self.assertIn("not the 3090", source)
        self.assertIn("--serve", source)
        self.assertIn("JOB DONE", source)
        self.assertLess(source.index('print(f"SPEAK'), source.index("audio = _generate_chunk("))

    def test_keeper_is_the_chosen_render(self):
        self.assertEqual(VOICE_ID, "voxcpm2-it")
        self.assertEqual(CFG_VALUE, 2.0)
        self.assertEqual(STEPS, 15)
        self.assertEqual(SEED, 1234)
        self.assertTrue(str(MODEL_DIR).endswith(os.path.join("models", "VoxCPM2")))
        self.assertTrue(str(LORA_DIR).endswith(os.path.join("step_0000100")))
        self.assertTrue(str(REF_WAV).endswith(os.path.join("clips", "c00004.wav")))
        self.assertTrue(REF_TEXT.startswith("Cominciamo dalla politica italiana."))
        self.assertTrue(MODEL_DIR.is_dir())
        self.assertTrue((LORA_DIR / "lora_weights.safetensors").is_file())
        self.assertTrue(REF_WAV.is_file())
        self.assertTrue(VOICE_PYTHON.is_file())

    def test_saved_italian_voice_is_the_clone(self):
        self.assertEqual(PipelineController.DEFAULT_SETTINGS["tts_voice"], VOICE_ID)
        settings = Path(voice.vid_root()) / "config" / "settings.yaml"
        text = settings.read_text(encoding="utf-8")
        self.assertIn("tts_voice: voxcpm2-it", text)

    def test_speed_changes_the_cache_token(self):
        self.assertAlmostEqual(rate_factor("-2%"), 0.98)
        self.assertAlmostEqual(rate_factor("+0%"), 1.0)
        self.assertNotEqual(text_token("Ciao.", "+0%"), text_token("Ciao.", "-2%"))
        self.assertNotEqual(text_token("Ciao.", "+0%"), text_token("Buonasera.", "+0%"))
        self.assertNotEqual(text_token("Ciao.", "+0%", seed=1), text_token("Ciao.", "+0%", seed=2))
        self.assertNotEqual(text_token("Ciao.", "+0%", cfg=2.0), text_token("Ciao.", "+0%", cfg=2.5))
        self.assertEqual(
            text_token("Ciao.", "+0%"),
            text_token("Ciao.", "+0%", cfg=CFG_VALUE, steps=STEPS, seed=SEED),
        )
        self.assertNotEqual(
            text_token("Ciao.", "+0%", voice_polish=True),
            text_token("Ciao.", "+0%", voice_polish=False),
        )

    def test_short_sentences_split_before_the_model(self):
        pieces = split_paragraph("Ciao. Come stai?")
        self.assertEqual(pieces, [("Ciao.", "sentence"), ("Come stai?", "end")])

    def test_render_stitches_the_chunks_of_one_paragraph(self):
        source = Path(worker.__file__).read_text(encoding="utf-8")
        self.assertIn("split_paragraph(spoken", source)
        self.assertIn("stitch_chunks(", source)
        self.assertLess(source.index('print(f"SPEAK'), source.index("audio = _generate_chunk("))
        self.assertIn("fixed_seed", source)
        self.assertIn('job.get("cfg", 2.0)', source)
        self.assertIn('job.get("steps", 15)', source)
        self.assertIn('scene.get("seed", fixed_seed)', source)
        self.assertIn('job, "max_internal_pause_ms", 220', source)
        self.assertIn('job, "keep_internal_pause_ms", 180', source)

    def test_selects_the_4080_super_and_skips_the_3090(self):
        gpu = select_inference_gpu([
            {"name": "NVIDIA GeForce RTX 3090", "uuid": "GPU-3090"},
            {"name": "NVIDIA GeForce RTX 4080", "uuid": "GPU-4080"},
            {"name": "NVIDIA GeForce RTX 4080 SUPER", "uuid": "GPU-SUPER"},
        ])
        self.assertEqual(gpu["uuid"], "GPU-SUPER")

    def test_refuses_when_only_the_3090_is_present(self):
        with self.assertRaises(RuntimeError) as raised:
            select_inference_gpu([
                {"name": "NVIDIA GeForce RTX 3090", "uuid": "GPU-3090"},
            ])
        message = str(raised.exception)
        self.assertIn("4080", message)
        self.assertIn("3090", message)

    def test_missing_reference_fails_before_the_model(self):
        with patch.object(voice, "REF_WAV", Path(r"D:\no\such\clip.wav")):
            with self.assertRaises(RuntimeError) as raised:
                validate_request()
        self.assertIn("reference", str(raised.exception).lower())

    def test_job_pins_the_4080_and_returns_one_file_per_scene(self):
        launched = []
        real_popen = voice.subprocess.Popen
        shutdown_italian_voice()

        class _Lines:
            def __init__(self):
                self._lines = []
                self._at = 0

            def append(self, line):
                self._lines.append(line)

            def readline(self):
                if self._at >= len(self._lines):
                    return ""
                line = self._lines[self._at]
                self._at += 1
                return line

        class _Process:
            def __init__(self, args, env=None, **_kwargs):
                self.args = args
                self.env = env or {}
                self.job = {}
                self.speaks = []
                self.alive = True
                self.stdout = _Lines()
                self.stderr = None
                self.stdin = self._Input(self)
                launched.append(self)

            class _Input:
                def __init__(self, process):
                    self.process = process

                def write(self, text):
                    payload = json.loads(text)
                    command = str(payload.get("cmd") or "")
                    if command == "load":
                        self.process.stdout.append("READY\n")
                    elif command == "speak":
                        self.process.job = payload
                        self.process.speaks.append(payload)
                        for scene in payload["scenes"]:
                            with wave.open(scene["wav"], "w") as wav_file:
                                wav_file.setnchannels(1)
                                wav_file.setsampwidth(2)
                                wav_file.setframerate(24000)
                                wav_file.writeframes(b"\x00\x00" * 24000)
                        total = len(payload["scenes"])
                        for index, scene in enumerate(payload["scenes"], start=1):
                            self.process.stdout.append(f"SPEAK {scene['id']}\n")
                            self.process.stdout.append(
                                f"PROGRESS {index} {total} {scene['id']}\n"
                            )
                        self.process.stdout.append("JOB DONE\n")
                    elif command == "quit":
                        self.process.alive = False
                    return len(text)

                def flush(self):
                    return None

            def poll(self):
                return None if self.alive else 0

            def wait(self, timeout=None):
                self.alive = False
                return 0

            def kill(self):
                self.alive = False

        def _popen(args, **kwargs):
            command = Path(str(args[0])).name.lower()
            if command in {"ffmpeg", "ffmpeg.exe", "ffprobe", "ffprobe.exe"}:
                return real_popen(args, **kwargs)
            return _Process(args, **kwargs)

        scenes = [
            {"id": 1, "text": "Buonasera. Questa è una prova."},
            {"id": 2, "text": "Seconda scena."},
        ]
        gpus = [
            {"name": "NVIDIA GeForce RTX 3090", "uuid": "GPU-3090"},
            {"name": "NVIDIA GeForce RTX 4080 SUPER", "uuid": "GPU-SUPER"},
        ]
        try:
            with tempfile.TemporaryDirectory() as folder:
                timings = os.path.join(folder, "timings.yaml")
                with patch.object(voice, "query_gpus", return_value=gpus), \
                        patch.object(voice, "release_comfy_memory"), \
                        patch.object(voice.subprocess, "Popen", _popen):
                    durations = synthesize_scenes(
                        scenes,
                        folder,
                        timings,
                        rate="+0%",
                        replace_existing=True,
                        voice_polish=False,
                    )
                    self.assertEqual(len(launched), 1)
                    process = launched[0]
                    self.assertEqual(process.args[0], str(VOICE_PYTHON))
                    self.assertTrue(process.args[1].endswith("voxcpm_voice_worker.py"))
                    self.assertEqual(process.args[2], "--serve")
                    self.assertEqual(process.env["CUDA_VISIBLE_DEVICES"], "GPU-SUPER")
                    self.assertNotIn("3090", process.env["CUDA_VISIBLE_DEVICES"])
                    self.assertEqual(process.env["CUDA_DEVICE_ORDER"], "PCI_BUS_ID")
                    self.assertEqual(process.job["cfg"], 2.0)
                    self.assertEqual(process.job["steps"], 15)
                    self.assertEqual(process.job["seed"], 1234)
                    self.assertEqual(process.job["max_words_per_chunk"], 34)
                    self.assertEqual(process.job["clause_pause_ms"], 60)
                    self.assertEqual(process.job["sentence_pause_ms"], 280)
                    self.assertNotIn("seed", process.job["scenes"][0])
                    self.assertEqual(process.job["lang"], "it")
                    self.assertTrue(process.job["lora"].endswith("step_0000100"))
                    self.assertTrue(
                        process.job["ref_text"].startswith("Cominciamo dalla politica italiana.")
                    )
                    self.assertEqual([scene["id"] for scene in process.job["scenes"]], [1, 2])
                    self.assertTrue(os.path.isfile(os.path.join(folder, "scene_001.mp3")))
                    self.assertTrue(os.path.isfile(os.path.join(folder, "scene_002.mp3")))
                    self.assertFalse(os.path.exists(os.path.join(folder, "scene_001.vox.wav")))
                    self.assertGreater(durations[1], 0)
                    self.assertGreater(durations[2], 0)
                    self.assertEqual(set(durations), {1, 2})
                    synthesize_scenes(
                        scenes,
                        folder,
                        timings,
                        rate="+0%",
                        replace_existing=True,
                        voice_polish=False,
                    )
                    self.assertEqual(len(launched), 1)
                    self.assertEqual(len(process.speaks), 2)
                    synthesize_scenes(
                        [
                            {"id": 1, "text": "Buonasera. Questa è una prova.", "seed": 4242},
                            {"id": 2, "text": "Seconda scena.", "seed": 4343},
                        ],
                        folder,
                        timings,
                        rate="+0%",
                        replace_existing=True,
                        voice_polish=False,
                        cfg=2.4,
                        steps=18,
                        max_words_per_chunk=28,
                        clause_pause_ms=60,
                        sentence_pause_ms=280,
                    )
                    self.assertEqual(process.job["cfg"], 2.4)
                    self.assertEqual(process.job["steps"], 18)
                    self.assertEqual(process.job["seed"], 1234)
                    self.assertEqual(
                        [scene["seed"] for scene in process.job["scenes"]],
                        [4242, 4343],
                    )
        finally:
            shutdown_italian_voice()


class PolishAndPauseTests(unittest.TestCase):
    def test_polish_filter_is_the_broadcast_chain(self):
        self.assertIn("highpass=f=80", POLISH_FILTER)
        self.assertIn(
            "acompressor=threshold=-18dB:ratio=3:attack=10:release=120:knee=4",
            POLISH_FILTER,
        )
        self.assertIn("loudnorm=I=-15:TP=-1.5:LRA=9", POLISH_FILTER)
        self.assertLess(POLISH_FILTER.index("highpass=f=80"), POLISH_FILTER.index("acompressor="))
        self.assertLess(POLISH_FILTER.index("acompressor="), POLISH_FILTER.index("loudnorm="))
        self.assertNotIn("equalizer=f=4000", POLISH_FILTER)
        self.assertNotIn("treble=g=1.5:f=10000", POLISH_FILTER)
        from narration.voxcpm_voice import polish_audio_file
        self.assertTrue(callable(polish_audio_file))
        polished = mp3_ffmpeg_args("in.wav", "out.mp3", polish=True)
        raw = mp3_ffmpeg_args("in.wav", "out.mp3", polish=False)
        self.assertIn(POLISH_FILTER, polished)
        measured = polish_apply_filter({
            "input_i": "-18.32",
            "input_tp": "-1.76",
            "input_lra": "0.00",
            "input_thresh": "-28.40",
            "target_offset": "0.31",
        })
        self.assertIn("measured_I=-18.32", measured)
        self.assertIn("linear=true", measured)
        self.assertIn(measured, mp3_ffmpeg_args("in.wav", "out.mp3", polish=True, measurements={
            "input_i": "-18.32",
            "input_tp": "-1.76",
            "input_lra": "0.00",
            "input_thresh": "-28.40",
            "target_offset": "0.31",
        }))
        self.assertNotIn("loudnorm", raw)
        self.assertNotIn("acompressor", raw)
        self.assertNotIn("highpass", raw)
        self.assertNotIn("-af", raw)

    def test_polish_prefilter_keeps_highpass_and_compressor_without_eq_boosts(self):
        self.assertIn("highpass=f=80", POLISH_PREFILTER)
        self.assertIn("acompressor", POLISH_PREFILTER)
        self.assertNotIn("4000", POLISH_PREFILTER)
        self.assertNotIn("10000", POLISH_PREFILTER)
        self.assertNotIn("equalizer=", POLISH_PREFILTER)
        self.assertNotIn("treble=", POLISH_PREFILTER)

    def test_paragraph_gap_is_between_scenes_and_not_after_the_last(self):
        # The player has already advanced the index past the paragraph that just finished.
        self.assertEqual(pause_before_next_ms(1, 1, 550), 0)
        self.assertEqual(pause_before_next_ms(1, 2, 550), 550)
        self.assertEqual(pause_before_next_ms(2, 2, 550), 0)
        self.assertEqual(pause_before_next_ms(1, 3, 0), 0)
        timings = timings_with_paragraph_gaps({1: 4.0, 2: 5.0, 3: 6.0}, 550)
        self.assertEqual(timings[1], 4.55)
        self.assertEqual(timings[2], 5.55)
        self.assertEqual(timings[3], 6.0)
        self.assertEqual(timings_with_paragraph_gaps({1: 4.0}, 550), {1: 4.0})
        command = gapped_ffmpeg_command(["a.mp3", "b.mp3", "c.mp3"], "out.mp3", 550)
        graph = command[command.index("-filter_complex") + 1]
        self.assertEqual(graph.count("apad=pad_dur=0.550"), 2)
        self.assertIn("[2:a]anull", graph)
        self.assertNotIn("[2:a]apad", graph)

    def test_joined_chapter_audio_keeps_one_file_and_the_paragraph_pause(self):
        import subprocess
        from ui.sleepy_dubbing import _audio_seconds

        with tempfile.TemporaryDirectory() as folder:
            first = os.path.join(folder, "a.mp3")
            second = os.path.join(folder, "b.mp3")
            for path, seconds in ((first, 0.30), (second, 0.40)):
                result = subprocess.run(
                    [
                        "ffmpeg", "-y", "-f", "lavfi",
                        "-i", f"sine=frequency=440:duration={seconds:.2f}",
                        "-c:a", "libmp3lame", "-b:a", "192k", path,
                    ],
                    capture_output=True,
                    text=True,
                )
                self.assertEqual(result.returncode, 0, result.stderr[-500:])
            copied = os.path.join(folder, "one.mp3")
            write_joined_mp3([first], copied, 550)
            self.assertAlmostEqual(_audio_seconds(copied), 0.30, delta=0.15)
            joined = os.path.join(folder, "chapter.mp3")
            write_joined_mp3([first, second], joined, 550)
            self.assertAlmostEqual(_audio_seconds(joined), 0.30 + 0.55 + 0.40, delta=0.20)


class VoxCPMSpeedupTests(unittest.TestCase):
    def test_clean_tts_text_matches_voxcpm_generate(self):
        self.assertEqual(_clean_tts_text("Ciao.\nCome   stai?"), "Ciao. Come stai?")

    def test_merge_lora_weights_matches_unmerged_linear(self):
        import torch
        import torch.nn as nn
        import torch.nn.functional as F

        class FakeLoRA(nn.Module):
            def __init__(self):
                super().__init__()
                self.r = 2
                self.weight = nn.Parameter(torch.arange(12, dtype=torch.float32).reshape(3, 4) / 10)
                self.bias = None
                self.lora_A = nn.Parameter(torch.tensor([[0.1, 0.2, 0.3, 0.4], [0.5, 0.0, -0.1, 0.2]]))
                self.lora_B = nn.Parameter(torch.tensor([[0.3, -0.2], [0.1, 0.4], [-0.5, 0.2]]))
                self.register_buffer("scaling", torch.tensor(0.5))

            def forward(self, x):
                result = F.linear(x, self.weight, self.bias)
                if self.r <= 0 or self.lora_A is None:
                    return result
                lora_out = F.linear(F.linear(x, self.lora_A), self.lora_B)
                return result + lora_out * self.scaling

        class FakeTTS(nn.Module):
            def __init__(self, layer):
                super().__init__()
                self.layer = layer

            def _iter_lora_modules(self):
                yield self.layer

        layer = FakeLoRA()
        sample = torch.tensor([[0.2, -0.1, 0.4, 0.0], [0.3, 0.5, -0.2, 0.1]])
        before = layer(sample).detach().clone()
        model = type("Model", (), {"tts_model": FakeTTS(layer)})()
        merged = _merge_lora_weights(model)
        self.assertEqual(merged, 1)
        self.assertEqual(layer.r, 0)
        self.assertIsNone(layer.lora_A)
        self.assertIsNone(layer.lora_B)
        after = layer(sample)
        self.assertTrue(torch.allclose(before, after, atol=1e-6, rtol=1e-5))

    def test_prompt_cache_is_built_once_for_the_same_reference(self):
        builds = []

        class FakeTTS:
            def build_prompt_cache(self, prompt_text, prompt_wav_path, reference_wav_path):
                builds.append((prompt_text, prompt_wav_path, reference_wav_path))
                return {"mode": "ref_continuation", "prompt_text": prompt_text}

        model = type("Model", (), {"tts_model": FakeTTS()})()
        with tempfile.TemporaryDirectory() as folder:
            ref_audio = os.path.join(folder, "c00004.wav")
            with open(ref_audio, "wb") as handle:
                handle.write(b"RIFF")
            first = _cached_prompt_cache(model, ref_audio, "Ciao.")
            second = _cached_prompt_cache(model, ref_audio, "Ciao.")
            self.assertIs(first, second)
            self.assertEqual(len(builds), 1)
            self.assertEqual(model._vid_prompt_cache_builds, 1)
            third = _cached_prompt_cache(model, ref_audio, "Altro testo.")
            self.assertIsNot(first, third)
            self.assertEqual(len(builds), 2)

    def test_generate_chunk_uses_cached_prompt_and_seed(self):
        seen = {}

        class FakeWav:
            def squeeze(self, _dim):
                return self

            def cpu(self):
                return self

            def numpy(self):
                return [0.0, 0.1]

        class FakeTTS:
            def generate_with_prompt_cache(self, **kwargs):
                seen.update(kwargs)
                return FakeWav(), None, None

        model = type("Model", (), {"tts_model": FakeTTS()})()
        cache = {"mode": "ref_continuation"}
        audio = _generate_chunk(model, "Ciao.\nMondo", cache, 2.0, 15, 1234)
        self.assertEqual(list(audio), [0.0, 0.1])
        self.assertEqual(seen["target_text"], "Ciao. Mondo")
        self.assertIs(seen["prompt_cache"], cache)
        self.assertEqual(seen["cfg_value"], 2.0)
        self.assertEqual(seen["inference_timesteps"], 15)
        self.assertTrue(seen["retry_badcase"])
        self.assertEqual(seen["max_len"], 4096)
        self.assertEqual(seen["seed"], 1234)


def _fake_cudagraph_model():
    class FeatDecoder:
        def __init__(self):
            self.estimator = lambda value: value

    class LM:
        def forward_step(self, value):
            return value

    tts = type("TTS", (), {})()
    tts.base_lm = LM()
    tts.residual_lm = LM()
    tts.feat_encoder = lambda value: value
    tts.feat_decoder = FeatDecoder()
    return type("Model", (), {"tts_model": tts})()


class CudaGraphWorkerTests(unittest.TestCase):
    def test_cudagraphs_are_enabled_by_default(self):
        model = _fake_cudagraph_model()
        originals = {
            "base": model.tts_model.base_lm.forward_step,
            "residual": model.tts_model.residual_lm.forward_step,
            "encoder": model.tts_model.feat_encoder,
            "estimator": model.tts_model.feat_decoder.estimator,
        }
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("VID_VOXCPM_CUDAGRAPHS", None)
            wrapped = _enable_cudagraphs(model, {})
        self.assertEqual(wrapped, 4)
        self.assertTrue(model.tts_model._cudagraphs_active)
        self.assertIs(model.tts_model._feat_encoder_raw, originals["encoder"])
        self.assertIsNot(model.tts_model.feat_encoder, originals["encoder"])
        self.assertIsNot(model.tts_model.feat_decoder.estimator, originals["estimator"])
        self.assertIs(
            model.tts_model._cudagraph_originals["base_lm.forward_step"].__func__,
            originals["base"].__func__,
        )

    def test_cudagraphs_disable_from_env_or_job(self):
        for env_value in ("0", "false", "NO", "Off"):
            model = _fake_cudagraph_model()
            original = model.tts_model.feat_encoder
            with patch.dict(os.environ, {"VID_VOXCPM_CUDAGRAPHS": env_value}):
                wrapped = _enable_cudagraphs(model, {})
            self.assertEqual(wrapped, 0)
            self.assertFalse(model.tts_model._cudagraphs_active)
            self.assertIs(model.tts_model.feat_encoder, original)
        model = _fake_cudagraph_model()
        original = model.tts_model.feat_encoder
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("VID_VOXCPM_CUDAGRAPHS", None)
            wrapped = _enable_cudagraphs(model, {"cudagraphs": False})
        self.assertEqual(wrapped, 0)
        self.assertFalse(model.tts_model._cudagraphs_active)
        self.assertIs(model.tts_model.feat_encoder, original)

    def test_wrap_failure_restores_originals_and_stays_eager(self):
        model = _fake_cudagraph_model()
        originals = {
            "base": model.tts_model.base_lm.forward_step,
            "encoder": model.tts_model.feat_encoder,
            "estimator": model.tts_model.feat_decoder.estimator,
        }

        def boom(*_args, **_kwargs):
            raise RuntimeError("compile failed")

        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("VID_VOXCPM_CUDAGRAPHS", None)
            with patch("torch.compile", side_effect=boom):
                wrapped = _enable_cudagraphs(model, {})
        self.assertEqual(wrapped, 0)
        self.assertFalse(model.tts_model._cudagraphs_active)
        self.assertIs(
            model.tts_model.base_lm.forward_step.__func__,
            originals["base"].__func__,
        )
        self.assertIs(model.tts_model.feat_encoder, originals["encoder"])
        self.assertIs(model.tts_model.feat_decoder.estimator, originals["estimator"])

    def test_runtime_failure_falls_back_to_eager_and_retries(self):
        model = _fake_cudagraph_model()
        with patch.dict(os.environ, {}, clear=False):
            os.environ.pop("VID_VOXCPM_CUDAGRAPHS", None)
            _enable_cudagraphs(model, {})
        compiled = model.tts_model.feat_encoder
        calls = {"count": 0}

        class FakeWav:
            def squeeze(self, _dim):
                return self

            def cpu(self):
                return self

            def numpy(self):
                return [0.2, 0.3]

        def generate_with_prompt_cache(**_kwargs):
            calls["count"] += 1
            if calls["count"] == 1:
                raise RuntimeError("CUDA graph capture failed")
            return FakeWav(), None, None

        model.tts_model.generate_with_prompt_cache = generate_with_prompt_cache
        audio = _generate_chunk(model, "Ciao.", {"mode": "ref"}, 1.8, 18, 1234)
        self.assertEqual(list(audio), [0.2, 0.3])
        self.assertEqual(calls["count"], 2)
        self.assertFalse(model.tts_model._cudagraphs_active)
        self.assertIs(model.tts_model.feat_encoder, model.tts_model._cudagraph_originals["feat_encoder"])
        self.assertIsNot(compiled, model.tts_model.feat_encoder)
        self.assertIs(
            model.tts_model.base_lm.forward_step.__func__,
            model.tts_model._cudagraph_originals["base_lm.forward_step"].__func__,
        )
        _disable_cudagraphs(model)
        self.assertFalse(model.tts_model._cudagraphs_active)


if __name__ == "__main__":
    unittest.main()
