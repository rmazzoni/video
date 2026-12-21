"""Speak Italian narration with the VoxCPM2 clone.

The Qt process does not import voxcpm. Synthesis runs in D:\\voice\\venv
and returns one MP3 plus a duration per scene.

Keeper chosen 17 Dec 2026. Training and clip review stay in Voice Bench.
The LoRA folder is named for the 3090 that trained it. Rendering uses the
4080 SUPER.

- Base model: D:\\voice\\models\\VoxCPM2
- LoRA: D:\\voice\\runs\\roberto_mazzoni_taylor_made_e8_r32_3090\\step_0000100
- Reference clip: D:\\voice\\data\\it_news2\\clips\\c00004.wav
- cfg 2.0, 15 diffusion steps, seed 1234
"""

from __future__ import annotations

import hashlib
import json
import os
import subprocess
import tempfile
import threading
from pathlib import Path
from typing import Callable, Dict, List, Optional, Sequence

import yaml

from narration.text_chunker import CLAUSE_PAUSE_MS, MAX_WORDS_PER_CHUNK, SENTENCE_PAUSE_MS

VOICE_ID = "voxcpm2-it"
VOICE_LABEL = "🇮🇹 Roberto · VoxCPM2 ♂"
PREVIEW_TEXT = "Buonasera. Questa è la voce del notiziario."

MODEL_DIR = Path(r"D:\voice\models\VoxCPM2")
LORA_DIR = Path(r"D:\voice\runs\roberto_mazzoni_taylor_made_e8_r32_3090\step_0000100")
REF_WAV = Path(r"D:\voice\data\it_news2\clips\c00004.wav")
REF_TEXT = (
    "Cominciamo dalla politica italiana. Il governo ha presentato stamattina "
    "un disegno di legge sulla semplificazione amministrativa, e le reazioni "
    "sono arrivate subito."
)
CFG_VALUE = 2.0
STEPS = 15
SEED = 1234

# Clear the mud, lift the presence, tame short-line peaks, then bring the
# paragraph to -15 LUFS. Off leaves the raw recording.
POLISH_PREFILTER = (
    "highpass=f=80,"
    "equalizer=f=4000:t=q:w=1.2:g=2.5,"
    "treble=g=1.5:f=10000,"
    "acompressor=threshold=-18dB:ratio=3:attack=10:release=120:knee=4"
)
POLISH_LOUDNORM = "loudnorm=I=-15:TP=-1.5:LRA=9"
POLISH_FILTER = f"{POLISH_PREFILTER},{POLISH_LOUDNORM}"
POLISH_TARGET_LUFS = -15.0
POLISH_TARGET_TP = -1.5
POLISH_LIMIT_DB = -1.7
POLISH_LIMIT = 10 ** (POLISH_LIMIT_DB / 20.0)

VOICE_PYTHON = Path(r"D:\voice\venv\Scripts\python.exe")
VOX_SRC = Path(r"D:\voice\VoxCPM\src")
VOICE_SCRIPTS = Path(r"D:\voice\scripts")


class VoiceCancelled(RuntimeError):
    """The user stopped an Italian narration run."""


class VoiceRun:
    """Cancel handle shared by the window and the subprocess reader."""

    def __init__(self) -> None:
        self._cancel = threading.Event()
        self._process: Optional[subprocess.Popen] = None
        self._lock = threading.Lock()

    def bind(self, process: subprocess.Popen) -> None:
        with self._lock:
            self._process = process
            if self._cancel.is_set() and process.poll() is None:
                process.kill()

    def unbind(self) -> None:
        """Drop the handle without stopping a voice that should stay loaded."""
        with self._lock:
            self._process = None

    def stop(self) -> None:
        self._cancel.set()
        with self._lock:
            process = self._process
        if process is not None and process.poll() is None:
            process.kill()

    def cancelled(self) -> bool:
        return self._cancel.is_set()


def is_voxcpm_voice(voice: str) -> bool:
    return str(voice or "").strip() == VOICE_ID


def vid_root() -> Path:
    return Path(__file__).resolve().parents[2]


def worker_script() -> Path:
    return Path(__file__).resolve().with_name("voxcpm_voice_worker.py")


def rate_factor(rate: str) -> float:
    """Edge-style percent ('-2%') as an ffmpeg atempo factor."""
    raw = str(rate or "0").strip().replace("%", "").replace(" ", "")
    if raw in {"", "+", "-", "+0", "-0", "0"}:
        return 1.0
    try:
        percent = float(raw)
    except ValueError as exc:
        raise RuntimeError(f"Speaking speed is not a percent: {rate}") from exc
    return min(2.0, max(0.5, 1.0 + percent / 100.0))


def text_token(
    text: str,
    rate: str = "+0%",
    cfg: Optional[float] = None,
    steps: Optional[int] = None,
    seed: Optional[int] = None,
    max_words: Optional[int] = None,
    clause_pause_ms: Optional[int] = None,
    sentence_pause_ms: Optional[int] = None,
    voice_polish: Optional[bool] = None,
) -> str:
    """Hash the text and the render settings that change the audio."""
    cfg_value = CFG_VALUE if cfg is None else float(cfg)
    step_count = STEPS if steps is None else int(steps)
    seed_value = SEED if seed is None else int(seed)
    word_limit = MAX_WORDS_PER_CHUNK if max_words is None else int(max_words)
    clause_pause = CLAUSE_PAUSE_MS if clause_pause_ms is None else int(clause_pause_ms)
    sentence_pause = SENTENCE_PAUSE_MS if sentence_pause_ms is None else int(sentence_pause_ms)
    polished = True if voice_polish is None else bool(voice_polish)
    payload = "\n".join([
        VOICE_ID,
        str(MODEL_DIR),
        str(LORA_DIR),
        str(REF_WAV),
        REF_TEXT,
        f"{cfg_value:.1f}",
        str(step_count),
        str(seed_value),
        str(word_limit),
        str(clause_pause),
        str(sentence_pause),
        "polish" if polished else "raw",
        f"{rate_factor(rate):.4f}",
        str(text or "").strip(),
    ])
    return hashlib.sha256(payload.encode("utf-8")).hexdigest()


def query_gpus() -> List[dict]:
    try:
        result = subprocess.run(
            ["nvidia-smi", "--query-gpu=name,uuid", "--format=csv,noheader"],
            capture_output=True,
            text=True,
            timeout=20,
            encoding="utf-8",
            errors="replace",
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        raise RuntimeError(
            "Could not list GPUs. Italian narration needs the 4080 SUPER."
        ) from exc
    if result.returncode != 0:
        detail = (result.stderr or result.stdout or "nvidia-smi failed").strip()
        raise RuntimeError(f"Could not list GPUs: {detail}")
    gpus = []
    for line in result.stdout.splitlines():
        line = line.strip()
        if not line or "," not in line:
            continue
        name, uuid = line.split(",", 1)
        gpus.append({"name": name.strip(), "uuid": uuid.strip()})
    return gpus


def select_inference_gpu(gpus: Sequence[dict]) -> dict:
    """The 4080 SUPER. A 3090 is never a match, even if it is the only card."""
    matches = []
    for gpu in gpus:
        name = str(gpu.get("name") or "")
        upper = name.upper()
        if "3090" in upper:
            continue
        if "4080" in upper:
            matches.append(gpu)
    supers = [gpu for gpu in matches if "SUPER" in str(gpu.get("name") or "").upper()]
    chosen = supers or matches
    if not chosen:
        raise RuntimeError(
            "The 4080 SUPER is not available. Italian narration does not use the 3090."
        )
    gpu = dict(chosen[0])
    uuid = str(gpu.get("uuid") or "").strip()
    name = str(gpu.get("name") or "")
    if not uuid or "3090" in name.upper() or "4080" not in name.upper():
        raise RuntimeError(
            "The 4080 SUPER is not available. Italian narration does not use the 3090."
        )
    return gpu


def gpu_label(gpu: dict) -> str:
    name = str(gpu.get("name") or "4080 SUPER")
    return name.replace("NVIDIA GeForce ", "")


def validate_request() -> dict:
    """Fail before the voice process starts."""
    if not REF_TEXT.strip():
        raise RuntimeError("The Italian reference transcript is empty.")
    if not REF_WAV.is_file():
        raise RuntimeError(
            f"The Italian reference clip is missing: {REF_WAV}"
        )
    if not MODEL_DIR.is_dir():
        raise RuntimeError(f"VoxCPM2 is not at {MODEL_DIR}.")
    weights = LORA_DIR / "lora_weights.safetensors"
    if not weights.is_file():
        raise RuntimeError(f"The Italian LoRA is missing: {weights}")
    if not VOICE_PYTHON.is_file():
        raise RuntimeError(
            f"The Voice Bench environment is not installed at {VOICE_PYTHON}."
        )
    script = worker_script()
    if not script.is_file():
        raise RuntimeError(f"Voice worker is missing: {script}")
    if not (VOX_SRC / "voxcpm").is_dir():
        raise RuntimeError(f"VoxCPM source is not at {VOX_SRC}.")
    if not (VOICE_SCRIPTS / "frontend.py").is_file():
        raise RuntimeError(f"The voice normalizer is missing: {VOICE_SCRIPTS / 'frontend.py'}")
    return select_inference_gpu(query_gpus())


def _read_yaml_dict(path: str) -> dict:
    if not os.path.isfile(path):
        return {}
    with open(path, "r", encoding="utf-8") as handle:
        data = yaml.safe_load(handle) or {}
    return data if isinstance(data, dict) else {}


def _media_duration(path: str) -> float:
    try:
        from mutagen.mp3 import MP3
        length = float(MP3(path).info.length)
        if length > 0:
            return length
    except Exception:
        pass
    result = subprocess.run(
        [
            "ffprobe", "-v", "error", "-show_entries", "format=duration",
            "-of", "default=noprint_wrappers=1:nokey=1", path,
        ],
        capture_output=True,
        text=True,
    )
    if result.returncode == 0 and result.stdout.strip():
        return float(result.stdout.strip())
    raise RuntimeError(f"Could not measure duration: {path}")


def _ffmpeg(args: List[str], failure: str) -> None:
    result = subprocess.run(args, capture_output=True, text=True)
    if result.returncode != 0:
        tail = (result.stderr or "")[-1500:]
        raise RuntimeError(f"{failure}\n{tail}")


def _loudnorm_json(stderr: str) -> dict:
    start = (stderr or "").rfind("{")
    end = (stderr or "").rfind("}")
    if start < 0 or end < start:
        raise RuntimeError("FFmpeg did not return loudness measurements")
    values = json.loads(stderr[start:end + 1])
    required = {"input_i", "input_tp", "input_lra", "input_thresh", "target_offset"}
    if not required.issubset(values):
        raise RuntimeError("FFmpeg returned incomplete loudness measurements")
    return {key: str(values[key]) for key in required}


def measure_loudness(audio_path: str, prefilter: str = "") -> dict:
    filters = f"{prefilter},{POLISH_LOUDNORM}" if prefilter else POLISH_LOUDNORM
    result = subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-nostats", "-i", audio_path,
            "-af", f"{filters}:print_format=json",
            "-f", "null", "-",
        ],
        capture_output=True,
        text=True,
    )
    if result.returncode != 0:
        tail = (result.stderr or "")[-1500:]
        raise RuntimeError(f"Could not measure paragraph loudness:\n{tail}")
    return _loudnorm_json(result.stderr)


def measure_polish_loudness(audio_path: str) -> dict:
    return measure_loudness(audio_path, POLISH_PREFILTER)


def polish_loudnorm_filter(measurements: Optional[dict] = None) -> str:
    if not measurements:
        return POLISH_LOUDNORM
    return (
        f"{POLISH_LOUDNORM}:"
        f"measured_I={measurements['input_i']}:"
        f"measured_TP={measurements['input_tp']}:"
        f"measured_LRA={measurements['input_lra']}:"
        f"measured_thresh={measurements['input_thresh']}:"
        f"offset={measurements['target_offset']}:"
        "linear=true:print_format=summary"
    )


def polish_apply_filter(measurements: Optional[dict] = None) -> str:
    if not measurements:
        return POLISH_FILTER
    return f"{POLISH_PREFILTER},{polish_loudnorm_filter(measurements)}"


def mp3_ffmpeg_args(
    wav_path: str,
    mp3_path: str,
    polish: bool = False,
    measurements: Optional[dict] = None,
) -> List[str]:
    command = ["ffmpeg", "-y", "-i", wav_path]
    if polish:
        command.extend(["-af", polish_apply_filter(measurements)])
    command.extend(["-c:a", "libmp3lame", "-b:a", "192k", mp3_path])
    return command


def _peak_level(src_path: str, dest_path: str) -> str:
    current = src_path
    temps = []
    try:
        for _step in range(4):
            measured = measure_loudness(current)
            loud_i = float(measured["input_i"])
            true_peak = float(measured["input_tp"])
            if abs(loud_i - POLISH_TARGET_LUFS) <= 0.5 and true_peak <= POLISH_TARGET_TP:
                break
            gain = POLISH_TARGET_LUFS - loud_i
            handle, nxt = tempfile.mkstemp(suffix=".wav", dir=os.path.dirname(dest_path) or None)
            os.close(handle)
            temps.append(nxt)
            _ffmpeg(
                [
                    "ffmpeg", "-y", "-i", current,
                    "-af",
                    (
                        f"volume={gain:.2f}dB,"
                        f"alimiter=limit={POLISH_LIMIT:.4f}:attack=5:release=50:level=disabled"
                    ),
                    nxt,
                ],
                "Could not level paragraph peaks:",
            )
            current = nxt
        if current != dest_path:
            _ffmpeg(["ffmpeg", "-y", "-i", current, dest_path], "Could not write the leveled paragraph:")
        return dest_path
    finally:
        for path in temps:
            if path != dest_path and os.path.isfile(path):
                try:
                    os.remove(path)
                except OSError:
                    pass


def polish_audio_file(src_path: str, dest_path: str) -> None:
    folder = os.path.dirname(dest_path)
    if folder:
        os.makedirs(folder, exist_ok=True)
    temps = []
    try:
        handle, pre_path = tempfile.mkstemp(suffix=".wav", dir=folder or None)
        os.close(handle)
        temps.append(pre_path)
        _ffmpeg(
            ["ffmpeg", "-y", "-i", src_path, "-af", POLISH_PREFILTER, pre_path],
            "Could not polish the Italian paragraph:",
        )
        handle, leveled_path = tempfile.mkstemp(suffix=".wav", dir=folder or None)
        os.close(handle)
        temps.append(leveled_path)
        _peak_level(pre_path, leveled_path)
        measurements = measure_loudness(leveled_path)
        handle, norm_path = tempfile.mkstemp(suffix=".wav", dir=folder or None)
        os.close(handle)
        temps.append(norm_path)
        _ffmpeg(
            [
                "ffmpeg", "-y", "-i", leveled_path,
                "-af", polish_loudnorm_filter(measurements),
                norm_path,
            ],
            "Could not polish the Italian paragraph:",
        )
        _ffmpeg(
            ["ffmpeg", "-y", "-i", norm_path, "-c:a", "libmp3lame", "-b:a", "192k", dest_path],
            "Could not polish the Italian paragraph:",
        )
    except (RuntimeError, ValueError, json.JSONDecodeError, OSError):
        measurements = None
        try:
            measurements = measure_polish_loudness(src_path)
        except (RuntimeError, ValueError, json.JSONDecodeError):
            measurements = None
        _ffmpeg(
            mp3_ffmpeg_args(src_path, dest_path, True, measurements),
            "Could not polish the Italian paragraph:",
        )
    finally:
        for path in temps:
            if os.path.isfile(path):
                try:
                    os.remove(path)
                except OSError:
                    pass
    if not os.path.isfile(dest_path) or os.path.getsize(dest_path) == 0:
        raise RuntimeError("Could not polish the Italian paragraph.")


def _wav_to_mp3(wav_path: str, mp3_path: str, rate: str, polish: bool = False) -> None:
    if polish:
        polish_audio_file(wav_path, mp3_path)
    else:
        _ffmpeg(
            mp3_ffmpeg_args(wav_path, mp3_path, False),
            "Could not convert the Italian voice to MP3:",
        )
    if not os.path.isfile(mp3_path) or os.path.getsize(mp3_path) == 0:
        raise RuntimeError("Could not convert the Italian voice to MP3.")
    factor = rate_factor(rate)
    if abs(factor - 1.0) < 0.005:
        return
    folder = os.path.dirname(mp3_path) or "."
    handle, temporary = tempfile.mkstemp(suffix=".mp3", dir=folder)
    os.close(handle)
    try:
        _ffmpeg(
            [
                "ffmpeg", "-y", "-i", mp3_path,
                "-filter:a", f"atempo={factor:.4f}",
                "-c:a", "libmp3lame", "-b:a", "192k",
                temporary,
            ],
            f"Could not apply speaking speed {factor:.2f}x:",
        )
        if not os.path.isfile(temporary) or os.path.getsize(temporary) == 0:
            raise RuntimeError(f"Could not apply speaking speed {factor:.2f}x.")
        os.replace(temporary, mp3_path)
        temporary = ""
    finally:
        if temporary and os.path.exists(temporary):
            try:
                os.remove(temporary)
            except OSError:
                pass


def _comfy_endpoint() -> tuple:
    host, port = "127.0.0.1", 8188
    for path in (
        vid_root() / "config" / "comfy.yaml",
        vid_root() / "src" / "config" / "comfy.yaml",
    ):
        if not path.is_file():
            continue
        data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        if isinstance(data, dict):
            host = str(data.get("host", host))
            port = int(data.get("port", port))
        break
    return host, port


def release_comfy_memory() -> None:
    """Ask ComfyUI to drop models so the 4080 SUPER can load the voice."""
    try:
        import requests
        host, port = _comfy_endpoint()
        requests.post(
            f"http://{host}:{port}/free",
            json={"unload_models": True, "free_memory": True},
            timeout=3,
        )
    except Exception:
        return


def voice_env(gpu_uuid: str) -> dict:
    env = os.environ.copy()
    env["PYTHONUTF8"] = "1"
    env["PYTHONIOENCODING"] = "utf-8"
    env["PYTHONUNBUFFERED"] = "1"
    env["CUDA_DEVICE_ORDER"] = "PCI_BUS_ID"
    env["CUDA_VISIBLE_DEVICES"] = str(gpu_uuid)
    env["PYTHONPATH"] = os.pathsep.join([str(VOX_SRC), str(VOICE_SCRIPTS)])
    env.pop("HF_HUB_OFFLINE", None)
    return env


class _ItalianVoice:
    """One VoxCPM2 process. The first paragraph loads it. Later ones reuse it."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._process: Optional[subprocess.Popen] = None
        self._gpu: Optional[dict] = None
        self._ready = False
        self._stderr: List[str] = []

    def running(self) -> bool:
        process = self._process
        return bool(self._ready and process is not None and process.poll() is None)

    def prepare(self) -> dict:
        with self._lock:
            if self._gpu is None or not self.running():
                self._gpu = validate_request()
            return dict(self._gpu)

    def ensure(self, on_progress: Callable[[str], None]) -> None:
        with self._lock:
            self._ensure_locked(on_progress)

    def speak(
        self,
        job: dict,
        on_progress: Callable[[str], None],
        on_line: Callable[[str], None],
        voice_run: Optional[VoiceRun],
    ) -> None:
        with self._lock:
            self._ensure_locked(on_progress)
            process = self._process
            if voice_run is not None and process is not None:
                voice_run.bind(process)
            try:
                if voice_run is not None and voice_run.cancelled():
                    raise VoiceCancelled("Voice cancelled.")
                self._write_locked({"cmd": "speak", **job})
                while True:
                    if voice_run is not None and voice_run.cancelled():
                        self._kill_locked()
                        raise VoiceCancelled("Voice cancelled.")
                    try:
                        line = self._readline_locked()
                    except RuntimeError:
                        if voice_run is not None and voice_run.cancelled():
                            raise VoiceCancelled("Voice cancelled.")
                        raise
                    if line == "JOB DONE":
                        return
                    if line.startswith("ERROR "):
                        raise RuntimeError(line[6:].strip() or "The Italian voice failed.")
                    on_line(line)
            finally:
                if (
                    voice_run is not None
                    and self._process is not None
                    and self._process.poll() is None
                ):
                    voice_run.unbind()

    def shutdown(self) -> None:
        """Unload the clone. A paragraph that is already speaking is killed."""
        process = self._process
        if not self._lock.acquire(blocking=False):
            self._ready = False
            if process is not None and process.poll() is None:
                process.kill()
            return
        try:
            self._shutdown_locked()
        finally:
            self._lock.release()

    def release_if_idle(self) -> bool:
        """Unload a clone that is waiting. False while one is loading or speaking."""
        if not self._lock.acquire(blocking=False):
            return False
        try:
            self._shutdown_locked()
            return True
        finally:
            self._lock.release()

    def _ensure_locked(self, on_progress: Callable[[str], None]) -> None:
        if self.running():
            return
        self._shutdown_locked()
        self._gpu = validate_request()
        on_progress("Loading the cloned voice…")
        release_comfy_memory()
        creationflags = subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0
        self._stderr = []
        self._process = subprocess.Popen(
            [str(VOICE_PYTHON), str(worker_script()), "--serve"],
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            env=voice_env(str(self._gpu["uuid"])),
            creationflags=creationflags,
        )
        threading.Thread(target=self._drain_stderr, args=(self._process,), daemon=True).start()
        self._write_locked({
            "cmd": "load",
            "model": str(MODEL_DIR),
            "lora": str(LORA_DIR),
            "ref_audio": str(REF_WAV),
            "ref_text": REF_TEXT,
            "cfg": CFG_VALUE,
            "steps": STEPS,
            "seed": SEED,
            "lang": "it",
        })
        line = self._readline_locked()
        if line != "READY":
            detail = line or self._failure_text("The Italian voice did not load.")
            self._shutdown_locked()
            raise RuntimeError(detail)
        self._ready = True
        on_progress("Cloned voice is ready.")

    def _write_locked(self, payload: dict) -> None:
        process = self._process
        if process is None or process.stdin is None:
            raise RuntimeError("The Italian voice is not running.")
        process.stdin.write(json.dumps(payload, ensure_ascii=False) + "\n")
        process.stdin.flush()

    def _readline_locked(self) -> str:
        process = self._process
        if process is None or process.stdout is None:
            raise RuntimeError("The Italian voice is not running.")
        line = process.stdout.readline()
        if not line:
            self._ready = False
            detail = self._failure_text("The Italian voice stopped.")
            self._shutdown_locked()
            raise RuntimeError(detail)
        return line.strip()

    def _kill_locked(self) -> None:
        process = self._process
        self._ready = False
        if process is not None and process.poll() is None:
            process.kill()

    def _shutdown_locked(self) -> None:
        process = self._process
        self._process = None
        self._ready = False
        if process is None or process.poll() is not None:
            return
        try:
            if process.stdin is not None:
                process.stdin.write(json.dumps({"cmd": "quit"}) + "\n")
                process.stdin.flush()
        except Exception:
            pass
        try:
            process.wait(timeout=2)
        except Exception:
            if process.poll() is None:
                process.kill()

    def _drain_stderr(self, process: subprocess.Popen) -> None:
        if process.stderr is None:
            return
        try:
            for line in process.stderr:
                text = str(line).strip()
                if text:
                    self._stderr.append(text)
                    del self._stderr[:-20]
        except Exception:
            return

    def _failure_text(self, fallback: str) -> str:
        tail = "\n".join(self._stderr[-8:]).strip()
        return tail or fallback


_VOICE = _ItalianVoice()


def italian_voice_running() -> bool:
    return _VOICE.running()


def warm_italian_voice(on_progress: Optional[Callable[[str], None]] = None) -> None:
    """Load the clone if it is not already resident."""
    _VOICE.ensure(on_progress or (lambda _message: None))


def shutdown_italian_voice() -> None:
    _VOICE.shutdown()


def release_idle_italian_voice() -> bool:
    """Free the 4080 when the clone is loaded but not speaking."""
    return _VOICE.release_if_idle()


def synthesize_scenes(
    scenes: Sequence[dict],
    output_dir: str,
    timings_path: str,
    rate: str = "+0%",
    replace_existing: bool = False,
    on_progress: Optional[Callable[[str], None]] = None,
    voice_run: Optional[VoiceRun] = None,
    cfg: Optional[float] = None,
    steps: Optional[int] = None,
    max_words_per_chunk: Optional[int] = None,
    clause_pause_ms: Optional[int] = None,
    sentence_pause_ms: Optional[int] = None,
    voice_polish: Optional[bool] = None,
) -> Dict[int, float]:
    """Write scene_NNN.mp3 and timings.yaml. The clone stays loaded between paragraphs."""
    cfg_value = CFG_VALUE if cfg is None else float(cfg)
    step_count = STEPS if steps is None else int(steps)
    word_limit = MAX_WORDS_PER_CHUNK if max_words_per_chunk is None else int(max_words_per_chunk)
    clause_pause = CLAUSE_PAUSE_MS if clause_pause_ms is None else int(clause_pause_ms)
    sentence_pause = SENTENCE_PAUSE_MS if sentence_pause_ms is None else int(sentence_pause_ms)
    polish = True if voice_polish is None else bool(voice_polish)
    gpu = _VOICE.prepare()
    if voice_run is not None and voice_run.cancelled():
        raise VoiceCancelled("Voice cancelled.")

    os.makedirs(output_dir, exist_ok=True)
    manifest_path = os.path.join(output_dir, "voxcpm_sources.yaml")
    manifest = _read_yaml_dict(manifest_path)
    timings: Dict[int, float] = {}
    for key, value in _read_yaml_dict(timings_path).items():
        try:
            timings[int(key)] = float(value)
        except (TypeError, ValueError):
            continue

    missing_speech = [
        int(scene["id"])
        for scene in scenes
        if not str(scene.get("text") or "").strip()
    ]
    if missing_speech:
        listed = ", ".join(f"{scene_id:03d}" for scene_id in missing_speech)
        raise RuntimeError(
            f"Scenes {listed} have no spoken lines. "
            "Add a line, or remove that scene, before speaking."
        )

    pending = []
    tokens = {}
    for scene in scenes:
        scene_id = int(scene["id"])
        text = str(scene.get("text") or "").strip()
        if not text:
            raise RuntimeError(f"Scene {scene_id} has no narration text.")
        raw_seed = scene.get("seed")
        used_seed = SEED if raw_seed is None else int(raw_seed)
        token = text_token(
            text,
            rate,
            cfg=cfg_value,
            steps=step_count,
            seed=used_seed,
            max_words=word_limit,
            clause_pause_ms=clause_pause,
            sentence_pause_ms=sentence_pause,
            voice_polish=polish,
        )
        tokens[scene_id] = token
        mp3_path = os.path.join(output_dir, f"scene_{scene_id:03d}.mp3")
        stored = manifest.get(scene_id, manifest.get(str(scene_id)))
        if (
            not replace_existing
            and os.path.isfile(mp3_path)
            and stored == token
            and scene_id in timings
        ):
            continue
        pending.append({
            "id": scene_id,
            "text": text,
            "seed": None if raw_seed is None else int(raw_seed),
        })

    def _report(message: str) -> None:
        if on_progress:
            on_progress(message)

    if not pending:
        _report("Narration already matches this text.")
        return timings

    _report(
        f"Speaking Italian on {gpu_label(gpu)} "
        f"(VoxCPM2, cfg {cfg_value}, {step_count} steps)."
    )

    wav_for: Dict[int, str] = {}
    job_scenes = []
    for scene in pending:
        scene_id = int(scene["id"])
        wav_path = os.path.join(output_dir, f"scene_{scene_id:03d}.vox.wav")
        wav_for[scene_id] = wav_path
        entry = {
            "id": scene_id,
            "text": scene["text"],
            "wav": wav_path,
        }
        if scene.get("seed") is not None:
            entry["seed"] = int(scene["seed"])
        job_scenes.append(entry)

    job = {
        "model": str(MODEL_DIR),
        "lora": str(LORA_DIR),
        "ref_audio": str(REF_WAV),
        "ref_text": REF_TEXT,
        "cfg": cfg_value,
        "steps": step_count,
        "seed": SEED,
        "lang": "it",
        "max_words_per_chunk": word_limit,
        "clause_pause_ms": clause_pause,
        "sentence_pause_ms": sentence_pause,
        "scenes": job_scenes,
    }
    _speak_job(
        job,
        wav_for,
        tokens,
        output_dir,
        timings,
        timings_path,
        manifest,
        manifest_path,
        rate,
        on_progress=_report,
        voice_run=voice_run,
        polish=polish,
    )
    return timings


def _speak_job(
    job: dict,
    wav_for: Dict[int, str],
    tokens: Dict[int, str],
    output_dir: str,
    timings: Dict[int, float],
    timings_path: str,
    manifest: dict,
    manifest_path: str,
    rate: str,
    on_progress: Callable[[str], None],
    voice_run: Optional[VoiceRun],
    polish: bool = False,
) -> None:
    def _on_line(text: str) -> None:
        if text.startswith("SPEAK "):
            parts = text.split()
            if len(parts) >= 2:
                on_progress(f"Speaking paragraph {parts[1]}…")
            return
        if not text.startswith("PROGRESS "):
            return
        parts = text.split()
        if len(parts) < 4:
            return
        try:
            index = int(parts[1])
            total = int(parts[2])
            scene_id = int(parts[3])
        except ValueError:
            return
        _commit_scene(
            scene_id, wav_for, tokens, output_dir, timings, timings_path,
            manifest, manifest_path, rate, polish,
        )
        on_progress(f"Spoke scene {scene_id} ({index}/{total})")

    _VOICE.speak(job, on_progress, _on_line, voice_run)


def _commit_scene(
    scene_id: int,
    wav_for: Dict[int, str],
    tokens: Dict[int, str],
    output_dir: str,
    timings: Dict[int, float],
    timings_path: str,
    manifest: dict,
    manifest_path: str,
    rate: str,
    polish: bool = False,
) -> None:
    wav_path = wav_for[scene_id]
    mp3_path = os.path.join(output_dir, f"scene_{scene_id:03d}.mp3")
    if not os.path.isfile(wav_path) or os.path.getsize(wav_path) == 0:
        raise RuntimeError(f"Scene {scene_id} produced no audio.")
    _wav_to_mp3(wav_path, mp3_path, rate, polish)
    try:
        os.remove(wav_path)
    except OSError:
        pass
    timings[scene_id] = round(_media_duration(mp3_path), 3)
    manifest[scene_id] = tokens[scene_id]
    with open(timings_path, "w", encoding="utf-8") as handle:
        yaml.safe_dump(timings, handle, sort_keys=True)
    stored = {str(key): value for key, value in manifest.items()}
    with open(manifest_path, "w", encoding="utf-8") as handle:
        yaml.safe_dump(stored, handle, sort_keys=True)
