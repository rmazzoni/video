"""Prepare a copied VID tree on DOPPIO.

The Qt process stays free of training code. This module rewrites machine
paths, lays out D:\\voice, and builds the commands that install the separate
Python environments. It does not change drivers, the NVIDIA Control Panel,
or which card the monitors use.
"""

from __future__ import annotations

import re
import shutil
from dataclasses import dataclass, field
from datetime import datetime
from pathlib import Path


SOURCE_COMPUTER = "AI-MONSTER"
OLD_ROOT_DEFAULT = r"F:\VID"
TRAIN_NAME = "NVIDIA GeForce RTX 3090"
INFER_NAME = "NVIDIA GeForce RTX 4080 SUPER"

REQUIRED_RELATIVE = (
    "src/main.py",
    "src/ui/main_window.py",
    "src/narration/qwen_voice.py",
    "src/config/comfy.yaml",
    "config/sleepy.yaml",
    "config/settings.yaml",
    "config/recent_projects.yaml",
    "requirements.txt",
    "install.ps1",
    "voice/requirements.lock",
    "voice/Qwen3-TTS",
    "voice/models/Qwen3-TTS-12Hz-1.7B-Base",
    "voice/samples/Campione Italiano 1.wav",
    "voice/samples/Campione Italiano 1.txt",
    "voice/samples/Campione inglese 1.wav",
    "voice/samples/Campione inglese 1.txt",
    "ComfyUI/main.py",
)

OPTIONAL_RELATIVE = (
    "models",
    "ComfyUI/models",
    "voice/hf-home",
)

PATH_KEYS = {
    "project_path",
    "recent",
    "projects",
    "reference_wav",
    "reference_wav_it",
    "reference_wav_en",
}

TORCH_PACKAGES = {"torch", "torchaudio", "torchvision"}
QWEN_TORCH = "torch==2.11.0+cu128 torchaudio==2.11.0+cu128 torchvision==0.26.0+cu128"
CUDA_INDEX = "https://download.pytorch.org/whl/cu128"

MANUAL_STEPS = """\
These steps are yours to apply on DOPPIO. This program does not change them.

1. Plug the three monitor cables into the RTX 4080 SUPER. Leave the RTX 3090 headless so training keeps the full 24 GB. If the cables stay on the 3090, treat that card as about 23 GB.
2. NVIDIA Control Panel -> Manage 3D settings -> Global -> CUDA - Sysmem Fallback Policy -> Prefer No Sysmem Fallback.
3. During a long training job, watch the RTX 3090 entry "GPU Memory Junction Temperature" in HWiNFO. nvidia-smi does not show that sensor on a Windows GeForce card.
4. Moving the RTX 4080 SUPER into DOPPIO, removing the RTX 3060, and leaving the RTX 3090 in the main slot is physical work. Do that before you expect both cards in the report.
""".rstrip()

VOICE_DIRS = (
    "raw",
    "data/it_news",
    "models",
    "runs",
    "eval/renders",
    "eval/blind",
    "scripts",
)


@dataclass
class Command:
    title: str
    argv: tuple[str, ...]
    cwd: str


@dataclass
class ApplyResult:
    lines: list[str] = field(default_factory=list)
    commands: list[Command] = field(default_factory=list)
    wrote: list[str] = field(default_factory=list)


def package_dir() -> Path:
    return Path(__file__).resolve().parent


def default_vid_root() -> Path:
    return package_dir().parents[1]


def default_voice_root(computer_name: str, given: str | None) -> Path | None:
    """On the source PC, skip D:\\voice unless a path was passed in."""
    if given:
        return Path(given)
    if computer_name.upper() == SOURCE_COMPUTER:
        return None
    return Path(r"D:\voice")


def swap_root(value: str, old_root: str, new_root: str) -> str:
    old = old_root.rstrip("\\/")
    if not old:
        return value
    variants = (old, old.replace("\\", "/"), old.replace("/", "\\"))
    for variant in variants:
        if value.lower().startswith(variant.lower()):
            suffix = value[len(variant):].lstrip("\\/")
            joined = Path(new_root) if not suffix else Path(new_root) / suffix
            text = str(joined)
            if "/" in value and "\\" not in value:
                return joined.as_posix()
            return text
    return value


def is_under(path: str, root: Path) -> bool:
    if not path:
        return False
    candidate = str(Path(path)).replace("/", "\\").lower().rstrip("\\")
    base = str(root).replace("/", "\\").lower().rstrip("\\")
    return candidate == base or candidate.startswith(base + "\\")


def parse_blocks(text: str) -> list[tuple[str, list[str]]]:
    """Split a shallow YAML file into top-level keys and their raw lines."""
    blocks: list[tuple[str, list[str]]] = []
    key = ""
    lines: list[str] = []

    def flush() -> None:
        nonlocal key, lines
        if key or lines:
            blocks.append((key, lines))
        key = ""
        lines = []

    for line in text.splitlines():
        if lines and (line.startswith((" ", "\t", "- ")) or line.strip() == ""):
            lines.append(line)
            continue
        if not line.strip() or line.lstrip().startswith("#"):
            if not lines:
                blocks.append(("", [line]))
                continue
        flush()
        if ":" in line and not line.startswith("- "):
            key = line.split(":", 1)[0].strip()
            lines = [line]
        else:
            key = ""
            lines = [line]
    flush()
    return blocks


def as_scalar(lines: list[str]) -> str:
    first = lines[0].split(":", 1)[1].strip() if ":" in lines[0] else lines[0].strip()
    parts = [first] if first else []
    for line in lines[1:]:
        if line.startswith((" ", "\t")) and line.strip():
            parts.append(line.strip())
    value = " ".join(parts).strip()
    if len(value) >= 2 and value[0] == value[-1] and value[0] in {"'", '"'}:
        return value[1:-1]
    return value


def as_list(lines: list[str]) -> list[str]:
    items: list[str] = []
    for line in lines[1:]:
        if line.startswith("- "):
            items.append(line[2:].strip())
        elif line.startswith((" ", "\t")) and line.strip() and items:
            items[-1] = f"{items[-1]} {line.strip()}".strip()
    return items


def _format_scalar(key: str, value: str) -> str:
    if value == "":
        return f"{key}: ''"
    return f"{key}: {value}"


def _format_list(key: str, items: list[str]) -> str:
    if not items:
        return f"{key}: []"
    return key + ":\n" + "\n".join(f"- {item}" for item in items)


def decide_path(
    value: str,
    old_root: str,
    new_root: str,
    vid_root: Path,
    exists,
) -> tuple[str | None, str]:
    swapped = swap_root(value.strip(), old_root, new_root)
    if is_under(swapped, vid_root):
        if not exists(swapped):
            return swapped, f"kept in-tree path that is not on disk yet: {swapped}"
        return swapped, ""
    if swapped and exists(swapped):
        return swapped, ""
    return None, f"cleared missing path outside the project: {value.strip()}"


def rewrite_path_document(
    text: str,
    old_root: str,
    new_root: str,
    vid_root: Path,
    exists,
    path_keys: set[str],
) -> tuple[str, list[str]]:
    notes: list[str] = []
    rendered: list[str] = []
    for key, lines in parse_blocks(text):
        if key not in path_keys:
            rendered.extend(lines)
            continue
        if key in {"recent", "projects"} or any(line.startswith("- ") for line in lines[1:]):
            kept: list[str] = []
            for item in as_list(lines):
                chosen, note = decide_path(item, old_root, new_root, vid_root, exists)
                if note:
                    notes.append(note)
                if chosen:
                    kept.append(chosen)
            rendered.append(_format_list(key, kept))
            continue
        chosen, note = decide_path(as_scalar(lines), old_root, new_root, vid_root, exists)
        if note:
            notes.append(note)
        rendered.append(_format_scalar(key, chosen or ""))
    body = "\n".join(rendered).rstrip() + "\n"
    return body, notes


def rewrite_comfy(text: str, vid_root: Path) -> str:
    install = (vid_root / "ComfyUI").as_posix()
    python_exe = (vid_root / "venv" / "Scripts" / "python.exe").as_posix()
    text = re.sub(
        r"(?m)^install_dir:\s*.*$",
        f'install_dir: "{install}"',
        text,
        count=1,
    )
    text = re.sub(
        r"(?m)^python_executable:\s*.*$",
        f'python_executable: "{python_exe}"',
        text,
        count=1,
    )
    return text


def parse_gpu_csv(text: str) -> list[dict]:
    """Parse `nvidia-smi --format=csv,noheader,nounits` for the migrator's query."""
    gpus = []
    for line in text.splitlines():
        if not line.strip():
            continue
        parts = [part.strip() for part in line.split(",")]
        if len(parts) < 7:
            continue
        gpus.append({
            "index": int(float(parts[0])),
            "name": parts[1],
            "total_mib": _num(parts[2]),
            "free_mib": _num(parts[3]),
            "temp_c": _num(parts[4]),
            "pci_bus_id": parts[5],
            "uuid": parts[6],
        })
    return gpus


def _num(value: str) -> float | None:
    try:
        return float(value)
    except ValueError:
        return None


def assign_roles(gpus: list[dict]) -> tuple[dict | None, dict | None, list[str]]:
    """Pick the training and inference cards by name. Indexes are not identities."""
    warnings: list[str] = []
    train = _single([gpu for gpu in gpus if "3090" in gpu["name"].upper()], "RTX 3090", warnings)
    infer = _single([gpu for gpu in gpus if "4080" in gpu["name"].upper()], "RTX 4080 SUPER", warnings)
    if train is None and not any("3090" in gpu["name"].upper() for gpu in gpus):
        warnings.append("RTX 3090 is not in this machine. Training waits until that card is installed.")
    if infer is None and not any("4080" in gpu["name"].upper() for gpu in gpus):
        warnings.append("RTX 4080 SUPER is not in this machine. Inference waits until that card is installed.")
    return train, infer, warnings


def _single(matches: list[dict], label: str, warnings: list[str]) -> dict | None:
    if len(matches) == 1:
        return matches[0]
    if len(matches) > 1:
        warnings.append(f"More than one {label} is installed. Choose the UUID yourself.")
    return None


def render_compute(train: dict | None, infer: dict | None) -> str:
    def row(label: str, gpu: dict | None, expected: str) -> str:
        present = "true" if gpu else "false"
        name = gpu["name"] if gpu else expected
        uuid = gpu["uuid"] if gpu else ""
        bus = gpu["pci_bus_id"] if gpu else ""
        return (
            f"{label}_present: {present}\n"
            f"{label}_name: {name}\n"
            f"{label}_uuid: '{uuid}'\n"
            f"{label}_pci_bus_id: '{bus}'"
        )

    return (
        "# GPU roles for DOPPIO. A job uses the UUID, never a guessed index.\n"
        "cuda_device_order: PCI_BUS_ID\n"
        "training_profile: '3090'\n"
        "monitors: Plug the three monitors into the RTX 4080 SUPER. The RTX 3090 stays headless.\n"
        f"{row('training', train, TRAIN_NAME)}\n"
        f"{row('inference', infer, INFER_NAME)}\n"
    )


def parse_py_list(text: str) -> dict[str, str]:
    found: dict[str, str] = {}
    for line in text.splitlines():
        match = re.search(r"-V:(\d+\.\d+)\s+\*?\s*(\S.*)$", line)
        if match:
            found[match.group(1)] = match.group(2).strip()
    return found


def choose_python(found: dict[str, str], versions: tuple[str, ...]) -> str | None:
    for version in versions:
        if version in found:
            return found[version]
    return None


def pyvenv_executable(text: str) -> str:
    for line in text.splitlines():
        if line.startswith("executable ="):
            return line.split("=", 1)[1].strip()
    return ""


def venv_status(venv_dir: Path) -> str:
    cfg = venv_dir / "pyvenv.cfg"
    if not cfg.is_file():
        return "absent"
    executable = pyvenv_executable(cfg.read_text(encoding="utf-8", errors="replace"))
    if executable and Path(executable).is_file():
        return "usable"
    return "foreign"


def prepare_qwen_lock(text: str, local_checkout: Path | None) -> str:
    """Drop the CUDA wheels. Use the copied Qwen checkout instead of cloning it again."""
    kept: list[str] = []
    for line in text.splitlines():
        stripped = line.strip()
        if stripped.startswith("-e "):
            if local_checkout is None:
                kept.append(line)
            continue
        name = re.split(r"[<>=\[]", stripped, maxsplit=1)[0].strip().lower()
        if name in TORCH_PACKAGES:
            continue
        kept.append(line)
    return "\n".join(kept).rstrip() + "\n"


def tree_gaps(vid_root: Path) -> tuple[list[str], list[str]]:
    missing = [rel for rel in REQUIRED_RELATIVE if not (vid_root / rel).exists()]
    optional = [rel for rel in OPTIONAL_RELATIVE if not (vid_root / rel).exists()]
    return missing, optional


def _gpu_line(gpu: dict) -> str:
    total = "unknown" if gpu["total_mib"] is None else f"{gpu['total_mib']:.0f} MiB"
    return (
        f"index {gpu['index']} is only a label: {gpu['name']}, {total}, "
        f"bus {gpu['pci_bus_id']}, uuid {gpu['uuid']}"
    )


def preflight_lines(
    vid_root: Path,
    voice_root: Path | None,
    computer_name: str,
    gpus: list[dict],
    interpreters: dict[str, str],
    gpu_error: str = "",
) -> list[str]:
    lines = [
        f"Computer: {computer_name or '(unnamed)'}",
        f"VID root: {vid_root}",
    ]
    if computer_name.upper() == SOURCE_COMPUTER:
        lines.append(
            "This is the source PC. Copy the tree to DOPPIO and run this program there. "
            "Nothing on this PC is deleted."
        )
    else:
        lines.append("This run is treated as the target PC.")
    if voice_root is None:
        lines.append("Voice data root: not created on the source PC. On DOPPIO the default is D:\\voice.")
    else:
        lines.append(f"Voice data root: {voice_root}")

    if gpu_error:
        lines.append(f"GPU query failed: {gpu_error}")
    elif not gpus:
        lines.append("GPU query returned no cards.")
    else:
        lines.append("GPUs:")
        lines.extend(f"  {_gpu_line(gpu)}" for gpu in gpus)
    train, infer, warnings = assign_roles(gpus)
    if train:
        lines.append(f"Training card: {train['name']} uuid {train['uuid']}")
    if infer:
        lines.append(f"Inference card: {infer['name']} uuid {infer['uuid']}")
    lines.extend(f"Warning: {warning}" for warning in warnings)

    lines.append("Python launchers:")
    if not interpreters:
        lines.append("  none found. Install Python 3.11.9 and Python 3.12.10. Do not use Python 3.14 for these environments.")
    for version in ("3.10", "3.11", "3.12", "3.14"):
        if version in interpreters:
            note = " (not used for VID or the voice environments)" if version == "3.14" else ""
            lines.append(f"  {version}: {interpreters[version]}{note}")
    if "3.11" not in interpreters:
        lines.append("  Python 3.11 is required for the VID app and the VoxCPM2 environment.")
    if "3.12" not in interpreters:
        lines.append("  Python 3.12 is required for the Qwen3-TTS environment.")

    missing, optional = tree_gaps(vid_root)
    if missing:
        lines.append("Missing required paths:")
        lines.extend(f"  {rel}" for rel in missing)
    else:
        lines.append("Required project files are present.")
    if optional:
        lines.append("Optional paths not in this copy (stills weights or the voice cache):")
        lines.extend(f"  {rel}" for rel in optional)

    for label, folder in (
        ("VID app", vid_root / "venv"),
        ("Qwen voice", vid_root / "voice" / "venv"),
    ):
        lines.append(f"{label} environment: {venv_status(folder)} ({folder})")

    lines.append(MANUAL_STEPS)
    return lines


def _write_if_changed(path: Path, text: str, backup_dir: Path, dry_run: bool, result: ApplyResult) -> None:
    current = ""
    if path.is_file():
        current = path.read_text(encoding="utf-8-sig")
    if current.replace("\r\n", "\n") == text.replace("\r\n", "\n"):
        result.lines.append(f"Unchanged: {path}")
        return
    if dry_run:
        result.lines.append(f"Would write: {path}")
        return
    path.parent.mkdir(parents=True, exist_ok=True)
    if path.is_file():
        dest = backup_dir / path.name
        if dest.exists():
            dest = backup_dir / f"{path.stem}-{path.stat().st_mtime_ns}{path.suffix}"
        shutil.copy2(path, dest)
        result.lines.append(f"Backed up {path.name} to {dest}")
    path.write_text(text, encoding="utf-8", newline="\n")
    result.wrote.append(str(path))
    result.lines.append(f"Wrote: {path}")


def _copy_tree(source: Path, dest: Path, dry_run: bool, result: ApplyResult) -> None:
    if not source.is_dir():
        result.lines.append(f"Missing script folder: {source}")
        return
    if dry_run:
        result.lines.append(f"Would copy scripts from {source} to {dest}")
        return
    dest.mkdir(parents=True, exist_ok=True)
    for item in source.iterdir():
        if item.name == "__pycache__" or item.suffix == ".pyc":
            continue
        target = dest / item.name
        if item.is_dir():
            shutil.copytree(item, target, dirs_exist_ok=True)
        else:
            shutil.copy2(item, target)
    result.lines.append(f"Copied scripts to {dest}")


def _needs_venv(folder: Path, force_venv: bool) -> bool:
    return force_venv or venv_status(folder) != "usable"


def environment_commands(
    vid_root: Path,
    voice_root: Path | None,
    interpreters: dict[str, str],
    *,
    install_envs: bool,
    download_models: bool,
    force_venv: bool,
) -> tuple[list[str], list[Command]]:
    notes: list[str] = []
    commands: list[Command] = []
    if not install_envs:
        notes.append(
            "Environment install was not requested. Re-run with --install-envs on DOPPIO "
            "when you want the three environments created."
        )
        return notes, commands

    py311 = interpreters.get("3.11", "")
    py312 = interpreters.get("3.12", "")
    app_venv = vid_root / "venv"
    qwen_venv = vid_root / "voice" / "venv"
    notes.extend(_venv_plan("VID app", app_venv, force_venv))
    if _needs_venv(app_venv, force_venv):
        if not py311:
            notes.append("Cannot create the VID environment because Python 3.11 is not installed.")
        else:
            commands.append(Command(
                "Create the VID virtual environment with Python 3.11",
                ("py", "-3.11", "-m", "venv", str(app_venv)),
                str(vid_root),
            ))
            commands.append(Command(
                "Install the VID app dependencies (CUDA 12.8 PyTorch, then requirements.txt)",
                (
                    "powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass",
                    "-File", str(vid_root / "install.ps1"),
                    "-ProjectRoot", str(vid_root),
                    "-PythonExe", py311,
                    "-StartAtStep", "3",
                ),
                str(vid_root),
            ))
    else:
        notes.append("VID environment already runs on this PC. It was left in place.")

    notes.extend(_venv_plan("Qwen voice", qwen_venv, force_venv))
    checkout = vid_root / "voice" / "Qwen3-TTS"
    if _needs_venv(qwen_venv, force_venv):
        if not py312:
            notes.append("Cannot create the Qwen environment because Python 3.12 is not installed.")
        else:
            qwen_python = str(qwen_venv / "Scripts" / "python.exe")
            lock_path = str(vid_root / "voice" / "requirements.migrate.txt")
            commands.append(Command(
                "Create the Qwen3-TTS virtual environment with Python 3.12",
                ("py", "-3.12", "-m", "venv", str(qwen_venv)),
                str(vid_root),
            ))
            commands.append(Command(
                "Install the Qwen CUDA 12.8 wheels before the locked requirements",
                (qwen_python, "-m", "pip", "install", *QWEN_TORCH.split(), "--index-url", CUDA_INDEX),
                str(vid_root / "voice"),
            ))
            if checkout.is_dir():
                commands.append(Command(
                    "Install the copied Qwen3-TTS checkout (commit 022e286)",
                    (qwen_python, "-m", "pip", "install", "-e", str(checkout)),
                    str(vid_root / "voice"),
                ))
            commands.append(Command(
                "Install the locked Qwen packages except torch, which is already installed",
                (qwen_python, "-m", "pip", "install", "-r", lock_path),
                str(vid_root / "voice"),
            ))
    else:
        notes.append("Qwen environment already runs on this PC. It was left in place.")

    if voice_root is None:
        notes.append("VoxCPM2 environment was skipped because no voice data root was set.")
        return notes, commands

    vox_venv = voice_root / "venv"
    notes.extend(_venv_plan("VoxCPM2", vox_venv, force_venv))
    vox_ready = venv_status(vox_venv) == "usable" or bool(py311)
    if _needs_venv(vox_venv, force_venv):
        if not py311:
            notes.append("Cannot create the VoxCPM2 environment because Python 3.11 is not installed.")
            vox_ready = False
        else:
            vox_python = str(vox_venv / "Scripts" / "python.exe")
            commands.append(Command(
                "Create the VoxCPM2 environment with Python 3.11 (the plan also allows 3.10)",
                ("py", "-3.11", "-m", "venv", str(vox_venv)),
                str(voice_root),
            ))
            commands.append(Command(
                "Install PyTorch CUDA 12.8 for VoxCPM2 (same CUDA line as the Qwen environment)",
                (
                    vox_python, "-m", "pip", "install",
                    "torch", "torchvision", "torchaudio",
                    "--index-url", CUDA_INDEX,
                ),
                str(voice_root),
            ))
            commands.append(Command(
                "Install VoxCPM2 and the data-preparation packages",
                (
                    vox_python, "-m", "pip", "install",
                    "voxcpm", "tensorboardX", "argbind", "transformers", "librosa",
                    "safetensors", "soundfile", "num2words", "faster-whisper", "soxr",
                    "jiwer", "pyloudnorm", "numpy", "huggingface_hub",
                ),
                str(voice_root),
            ))

    repo = voice_root / "VoxCPM"
    if not repo.is_dir():
        commands.append(Command(
            "Clone the VoxCPM source (training script only, not the weights)",
            ("git", "clone", "https://github.com/OpenBMB/VoxCPM.git", str(repo)),
            str(voice_root),
        ))
    else:
        notes.append(f"VoxCPM source already exists at {repo}.")

    if download_models and vox_ready:
        downloader = str(voice_root / "venv" / "Scripts" / "huggingface-cli.exe")
        commands.append(Command(
            "Download VoxCPM2 weights into the voice models folder",
            (downloader, "download", "openbmb/VoxCPM2", "--local-dir", str(voice_root / "models" / "VoxCPM2")),
            str(voice_root),
        ))
    elif download_models:
        notes.append("VoxCPM2 weights were not downloaded because the VoxCPM2 environment cannot be created yet.")
    else:
        notes.append(
            "VoxCPM2 weights were not downloaded. Re-run with --download-models, "
            f"or later run: huggingface-cli download openbmb/VoxCPM2 --local-dir {voice_root}\\models\\VoxCPM2"
        )
    return notes, commands


def _venv_plan(label: str, folder: Path, force_venv: bool) -> list[str]:
    status = venv_status(folder)
    if status == "foreign":
        return [f"{label} environment was copied from another PC and will be moved aside, then recreated ({folder})."]
    if status == "usable" and force_venv:
        return [f"{label} environment will be recreated because --force-venv was set ({folder})."]
    if status == "absent":
        return [f"{label} environment is absent and will be created ({folder})."]
    return []


def retire_foreign_venvs(
    vid_root: Path,
    voice_root: Path | None,
    force_venv: bool,
    dry_run: bool,
    computer_name: str,
) -> list[str]:
    notes: list[str] = []
    targets = [vid_root / "venv", vid_root / "voice" / "venv"]
    if voice_root is not None:
        targets.append(voice_root / "venv")
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    for folder in targets:
        status = venv_status(folder)
        if status == "absent" or (status == "usable" and not force_venv):
            continue
        if computer_name.upper() == SOURCE_COMPUTER:
            notes.append(f"Refused to replace an environment on {SOURCE_COMPUTER}: {folder}")
            continue
        dest = folder.parent / f"{folder.name}.from-another-pc-{stamp}"
        if dry_run:
            notes.append(f"Would rename {folder} to {dest.name}")
            continue
        folder.rename(dest)
        notes.append(f"Renamed {folder.name} to {dest.name}")
    return notes


def apply_migration(
    vid_root: Path,
    voice_root: Path | None,
    old_root: str,
    *,
    dry_run: bool,
    install_envs: bool,
    download_models: bool,
    force_venv: bool,
    gpus: list[dict],
    interpreters: dict[str, str],
    computer_name: str,
) -> ApplyResult:
    result = ApplyResult()
    vid_root = vid_root.resolve()

    def exists(value: str) -> bool:
        return Path(value).exists()

    backup_dir = vid_root / "migrate-backups" / datetime.now().strftime("%Y%m%d-%H%M%S")
    if not dry_run:
        backup_dir.mkdir(parents=True, exist_ok=True)

    comfy_path = vid_root / "src" / "config" / "comfy.yaml"
    if comfy_path.is_file():
        rewritten = rewrite_comfy(comfy_path.read_text(encoding="utf-8-sig"), vid_root)
        _write_if_changed(comfy_path, rewritten, backup_dir, dry_run, result)
    else:
        result.lines.append(f"Missing {comfy_path}")

    for relative, keys in (
        (Path("config") / "sleepy.yaml", PATH_KEYS),
        (Path("config") / "recent_projects.yaml", {"projects"}),
    ):
        path = vid_root / relative
        if not path.is_file():
            result.lines.append(f"Missing {path}")
            continue
        rewritten, notes = rewrite_path_document(
            path.read_text(encoding="utf-8-sig"),
            old_root,
            str(vid_root),
            vid_root,
            exists,
            keys,
        )
        result.lines.extend(notes)
        _write_if_changed(path, rewritten, backup_dir, dry_run, result)

    train, infer, warnings = assign_roles(gpus)
    result.lines.extend(f"Warning: {warning}" for warning in warnings)
    compute = render_compute(train, infer)
    _write_if_changed(vid_root / "config" / "compute.yaml", compute, backup_dir, dry_run, result)

    voice_ready: Path | None = None
    if voice_root is None:
        result.lines.append(
            "Voice folder was not created. On DOPPIO it defaults to D:\\voice. "
            "Pass --voice-root to choose another disk."
        )
    else:
        voice_root = Path(voice_root)
        anchor = Path(voice_root.anchor)
        if voice_root.anchor and not anchor.exists():
            result.lines.append(f"Drive for the voice folder is not present: {voice_root.anchor}")
        else:
            voice_ready = voice_root
            for relative in VOICE_DIRS:
                folder = voice_root / relative
                if dry_run:
                    result.lines.append(f"Would create {folder}")
                else:
                    folder.mkdir(parents=True, exist_ok=True)
            if not dry_run:
                result.lines.append(f"Voice folders are ready at {voice_root}")
            _copy_tree(package_dir() / "voice_clone_scripts", voice_root / "scripts", dry_run, result)
            plan = package_dir() / "Voice_Clone_Plan_4080_3090.md"
            if plan.is_file() and not dry_run:
                shutil.copy2(plan, voice_root / plan.name)
                result.lines.append(f"Copied the voice plan to {voice_root / plan.name}")
            elif plan.is_file():
                result.lines.append(f"Would copy the voice plan to {voice_root / plan.name}")
            else:
                result.lines.append("The voice plan file is not in the migrate folder.")
            _write_if_changed(voice_ready / "compute.yaml", compute, backup_dir, dry_run, result)
            manual = voice_ready / "MANUAL_STEPS.txt"
            _write_if_changed(manual, MANUAL_STEPS + "\n", backup_dir, dry_run, result)
            result.lines.extend(_next_voice_commands(voice_ready))

    if computer_name.upper() == SOURCE_COMPUTER and install_envs:
        result.lines.append(
            f"Environment install was refused on {SOURCE_COMPUTER}. Run --install-envs on DOPPIO."
        )
        return result

    if install_envs:
        result.lines.extend(retire_foreign_venvs(
            vid_root, voice_ready, force_venv, dry_run, computer_name,
        ))
        checkout = vid_root / "voice" / "Qwen3-TTS"
        lock = vid_root / "voice" / "requirements.lock"
        if lock.is_file() and not dry_run:
            filtered = prepare_qwen_lock(
                lock.read_text(encoding="utf-8-sig"),
                checkout if checkout.is_dir() else None,
            )
            dest = vid_root / "voice" / "requirements.migrate.txt"
            dest.write_text(filtered, encoding="utf-8", newline="\n")
            result.lines.append(f"Wrote {dest}")

    notes, commands = environment_commands(
        vid_root,
        voice_ready,
        interpreters,
        install_envs=install_envs,
        download_models=download_models,
        force_venv=force_venv,
    )
    result.lines.extend(notes)
    result.commands.extend(commands)
    return result


def _next_voice_commands(voice_root: Path) -> list[str]:
    root = str(voice_root)
    python = str(voice_root / "venv" / "Scripts" / "python.exe")
    return [
        "Italian clone, after the VoxCPM2 environment exists. Put the raw WAV files in raw\\ first:",
        f"  {python} {root}\\scripts\\gpu_info.py --json",
        f"  {python} {root}\\scripts\\prep_clips.py --in {root}\\raw --out {root}\\data\\it_news --lang it",
        f"  {python} {root}\\scripts\\triage_review.py --data {root}\\data\\it_news",
        f"  {python} {root}\\scripts\\make_manifests.py --data {root}\\data\\it_news --lang it --target voxcpm",
        "Training stays a separate command from make_config.py. This program does not start it.",
        "Default roles: train on the RTX 3090, transcribe and render on the RTX 4080 SUPER. One job per card.",
    ]


def query_gpus() -> tuple[list[dict], str]:
    import subprocess
    query = "index,name,memory.total,memory.free,temperature.gpu,pci.bus_id,uuid"
    try:
        completed = subprocess.run(
            ["nvidia-smi", f"--query-gpu={query}", "--format=csv,noheader,nounits"],
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError:
        return [], "nvidia-smi is not on PATH. Install the NVIDIA driver, then run this program again."
    if completed.returncode != 0:
        detail = (completed.stderr or completed.stdout or "").strip()
        return [], detail or f"nvidia-smi exited {completed.returncode}"
    return parse_gpu_csv(completed.stdout), ""


def query_interpreters() -> dict[str, str]:
    import subprocess
    try:
        completed = subprocess.run(
            ["py", "-0p"],
            capture_output=True,
            text=True,
            check=False,
        )
    except FileNotFoundError:
        return {}
    text = "\n".join(part for part in (completed.stdout, completed.stderr) if part)
    return parse_py_list(text)
