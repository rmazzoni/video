"""voxcpm_server.py - the VoxCPM2 engine as a small HTTP service, in its OWN Python environment. The Qt app only calls HTTP.
  pip install voxcpm fastapi uvicorn soundfile numpy        (Python 3.10-3.11, torch 2.5.1+)
Run (PowerShell), on DOPPIO, where the engine serves inference:
  (default)  uvicorn voxcpm_server:app --host 127.0.0.1 --port 8771     # uses the 4080 SUPER, found BY NAME
  $env:VOICE_GPU="3090"                   # optional: pick another card by part of its name ...
  $env:VOICE_GPU="GPU-xxxxxxxx-..."       # ... or by its UUID (see gpu_info.py). A bare index is accepted but discouraged.
  $env:VOICE_TOKEN="a-long-random-string" # optional; only needed if the engine is ever reached over the LAN (not required: app and engine are on DOPPIO)
Changes versus rtx4090_scripts/voxcpm_server.py:
  * DEFAULT GPU = the RTX 4080 SUPER, picked by NAME from nvidia-smi (DOPPIO default roles: 3090 trains, 4080 SUPER runs inference and A/B renders).
    It is passed to CUDA as a UUID, so it does not depend on the order in which CUDA lists the cards (that order can differ from nvidia-smi's
    unless CUDA_DEVICE_ORDER=PCI_BUS_ID is set; the script sets it).
  * the model is NOT loaded at start. POST /load loads it, POST /unload frees the VRAM. VoxCPM2 inference holds about 8 GB (official).
    Training runs on the other card (the 3090), so inference and training can run at the same time.
  * LoRA hot-swap endpoints (load_lora / set_lora_enabled / unload_lora, per the VoxCPM docs)
  * /health and /gpu; optional bearer token
Sketch built from the VoxCPM README and docs. Check argument names against the installed version. UNTESTED (no GPU on my box).
"""
import io, os, re, threading
os.environ.setdefault("CUDA_DEVICE_ORDER", "PCI_BUS_ID")

def list_gpus():
    """[(index, name, uuid)] from nvidia-smi, in nvidia-smi (PCI bus) order."""
    import subprocess
    out = subprocess.run(["nvidia-smi", "--query-gpu=index,name,uuid", "--format=csv,noheader"],
                         capture_output=True, text=True, check=True).stdout
    gpus = []
    for line in out.strip().splitlines():
        parts = [x.strip() for x in line.split(",")]
        if len(parts) >= 3:
            gpus.append((int(parts[0]), parts[1], parts[2]))
    return gpus

def pick_gpu(want):
    """want: '' (= default '4080'), part of a name ('4080', '3090'), a UUID ('GPU-...'), or a bare index of at most 2 digits (discouraged).
    Returns the value for CUDA_VISIBLE_DEVICES (a UUID when it can be found), and a description."""
    want = (want or "4080").strip()
    if want.upper().startswith("GPU-"):
        return want, "uuid " + want
    try:
        gpus = list_gpus()
    except Exception as e:                      # nvidia-smi missing: fall back to the raw value
        return (want if (want.isdigit() and len(want) <= 2) else ""), "nvidia-smi unavailable (%s); GPU left at the CUDA default" % (e,)
    if want.isdigit() and len(want) <= 2:          # a bare index (0, 1, ...); "3090"/"4080" are treated as names
        hit = [g for g in gpus if g[0] == int(want)]
    else:
        hit = [g for g in gpus if want.upper() in g[1].upper()]
    if len(hit) == 1:
        return hit[0][2], "GPU %d %s %s" % hit[0]
    if not hit:
        raise SystemExit("VOICE_GPU=%r matches no GPU. Found: %s" % (want, "; ".join("%d %s" % (g[0], g[1]) for g in gpus)))
    raise SystemExit("VOICE_GPU=%r matches several GPUs; use a UUID: %s" % (want, "; ".join(g[2] for g in hit)))

GPU_VALUE, GPU_DESC = pick_gpu(os.environ.get("VOICE_GPU", ""))
if GPU_VALUE:
    os.environ["CUDA_VISIBLE_DEVICES"] = GPU_VALUE
import numpy as np, soundfile as sf
from fastapi import Depends, FastAPI, Header, HTTPException
from fastapi.responses import Response
from pydantic import BaseModel

MODEL_DIR = os.environ.get("VOICE_MODEL_DIR", "D:/voice/models/VoxCPM2")
TOKEN = os.environ.get("VOICE_TOKEN", "")
state = {"model": None, "lora": None, "lora_on": False}
lock = threading.Lock()          # one GPU job at a time; torch.compile/CUDA graphs are not thread-safe (VoxCPM FAQ)

def auth(authorization: str = Header(default="")):
    if TOKEN and authorization != "Bearer " + TOKEN:
        raise HTTPException(401, "bad token")

app = FastAPI(dependencies=[Depends(auth)])

class LoadReq(BaseModel):
    lora_path: str = ""

class Req(BaseModel):
    text: str
    seed: int = 1234
    steps: int = 10            # draft 10, final 16-30 (slower)
    cfg: float = 2.0
    ref_wav: str = ""          # one clean 8-12 s clip of Roberto (path ON THE ENGINE MACHINE)
    ref_text: str = ""         # its exact transcript
    use_lora: bool = True

def gpu_state():
    import torch
    if not torch.cuda.is_available():
        return {"cuda": False}
    free, total = torch.cuda.mem_get_info()
    return {"cuda": True, "name": torch.cuda.get_device_name(0), "total_mib": total // 2**20, "free_mib": free // 2**20,
            "allocated_mib": torch.cuda.memory_allocated() // 2**20, "reserved_mib": torch.cuda.memory_reserved() // 2**20}

@app.get("/health")
def health():
    return {"ok": True, "model_loaded": state["model"] is not None, "lora": state["lora"], "lora_enabled": state["lora_on"],
            "visible_gpu_env": os.environ.get("CUDA_VISIBLE_DEVICES", ""), "gpu": GPU_DESC}

@app.get("/gpu")
def gpu():
    return gpu_state()

@app.post("/load")
def load(r: LoadReq):
    from voxcpm import VoxCPM
    with lock:
        if state["model"] is None:
            kw = {"lora_weights_path": r.lora_path} if r.lora_path else {}
            state["model"] = VoxCPM.from_pretrained(MODEL_DIR, load_denoiser=False, optimize=False, **kw)   # optimize=False = no Triton needed on Windows
            state["lora"], state["lora_on"] = (r.lora_path or None), bool(r.lora_path)
    return health()

@app.post("/unload")
def unload():
    import gc, torch
    with lock:
        state["model"], state["lora"], state["lora_on"] = None, None, False
        gc.collect(); torch.cuda.empty_cache()
    return gpu_state()

@app.post("/lora")
def lora(r: LoadReq):
    with lock:
        m = state["model"]
        if m is None: raise HTTPException(409, "model not loaded")
        if state["lora"]: m.unload_lora()
        if r.lora_path:
            m.load_lora(r.lora_path); m.set_lora_enabled(True)
        state["lora"], state["lora_on"] = (r.lora_path or None), bool(r.lora_path)
    return health()

@app.post("/synthesize")
def synthesize(r: Req):
    with lock:
        m = state["model"]
        if m is None: raise HTTPException(409, "model not loaded; POST /load first")
        if state["lora"]: m.set_lora_enabled(bool(r.use_lora))
        text = re.sub(r"\s*\([^)]*\)", "", r.text)                # a leading (...) would be taken as a style instruction
        kw = dict(text=text, cfg_value=r.cfg, inference_timesteps=r.steps, seed=r.seed)
        if r.ref_wav:
            kw.update(prompt_wav_path=r.ref_wav, prompt_text=r.ref_text, reference_wav_path=r.ref_wav)
        wav = np.asarray(m.generate(**kw), dtype=np.float32)
        sr = m.tts_model.sample_rate
    buf = io.BytesIO(); sf.write(buf, wav, sr, format="WAV", subtype="PCM_24")
    return Response(buf.getvalue(), media_type="audio/wav", headers={"X-Sample-Rate": str(sr)})
