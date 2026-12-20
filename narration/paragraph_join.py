"""Silence between paragraphs when several scenes are played or exported.

A single paragraph file stays as recorded. The gap is added only where
one paragraph is followed by another.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
from typing import Dict, List, Sequence


def paragraph_gap_seconds(pause_ms: int) -> float:
    return max(0, min(2000, int(pause_ms))) / 1000.0


def pause_before_next_ms(next_index: int, queue_length: int, pause_ms: int) -> int:
    """Milliseconds to wait before the paragraph at next_index. The last one waits none."""
    if int(next_index) < int(queue_length) and int(pause_ms) > 0:
        return max(0, min(2000, int(pause_ms)))
    return 0


def timings_with_paragraph_gaps(timings: dict, pause_ms: int) -> Dict[int, float]:
    """Hold every picture except the last one for the pause that follows its speech."""
    cleaned = {int(key): float(value) for key, value in (timings or {}).items()}
    gap = paragraph_gap_seconds(pause_ms)
    ordered = sorted(cleaned)
    if gap <= 0 or len(ordered) < 2:
        return cleaned
    last = ordered[-1]
    return {
        scene_id: cleaned[scene_id] + (0.0 if scene_id == last else gap)
        for scene_id in ordered
    }


def gapped_ffmpeg_command(paths: Sequence[str], dest: str, pause_ms: int) -> List[str]:
    """Re-encode scene files with silence after every paragraph except the last."""
    pause_s = paragraph_gap_seconds(pause_ms)
    command = ["ffmpeg", "-y"]
    for path in paths:
        command.extend(["-i", str(path)])
    filters = []
    labels = []
    last = len(paths) - 1
    for index in range(len(paths)):
        label = f"a{index}"
        if pause_s > 0 and index < last:
            filters.append(f"[{index}:a]apad=pad_dur={pause_s:.3f}[{label}]")
        else:
            filters.append(f"[{index}:a]anull[{label}]")
        labels.append(f"[{label}]")
    filters.append(f"{''.join(labels)}concat=n={len(paths)}:v=0:a=1[out]")
    command.extend([
        "-filter_complex", ";".join(filters),
        "-map", "[out]",
        "-c:a", "libmp3lame", "-b:a", "192k",
        dest,
    ])
    return command


def write_gapped_mp3(paths: Sequence[str], dest: str, pause_ms: int) -> None:
    if len(paths) < 2 or paragraph_gap_seconds(pause_ms) <= 0:
        raise RuntimeError("A paragraph gap needs two scenes and a pause.")
    command = gapped_ffmpeg_command(paths, dest, pause_ms)
    result = subprocess.run(command, capture_output=True, text=True)
    if result.returncode != 0 or not os.path.isfile(dest) or os.path.getsize(dest) == 0:
        tail = (result.stderr or "")[-1500:]
        raise RuntimeError(f"Could not join the paragraphs.\n{tail}")


def write_joined_mp3(paths: Sequence[str], dest: str, pause_ms: int = 0) -> None:
    """Write one mp3 from paragraph files, with the paragraph pause between them."""
    files = [str(path) for path in paths]
    if not files:
        raise RuntimeError("No paragraph audio to join.")
    folder = os.path.dirname(dest)
    if folder:
        os.makedirs(folder, exist_ok=True)
    if len(files) == 1:
        shutil.copy2(files[0], dest)
        if not os.path.isfile(dest) or os.path.getsize(dest) == 0:
            raise RuntimeError(f"Could not write {dest}.")
        return
    if paragraph_gap_seconds(pause_ms) > 0:
        write_gapped_mp3(files, dest, pause_ms)
        return
    with tempfile.NamedTemporaryFile(mode="w", suffix=".txt", delete=False, encoding="utf-8") as listing:
        for path in files:
            listing.write(f"file '{path.replace(chr(39), chr(39) + chr(92) + chr(39) + chr(39))}'\n")
        listing_path = listing.name
    try:
        result = subprocess.run(
            ["ffmpeg", "-y", "-f", "concat", "-safe", "0", "-i", listing_path, "-c", "copy", dest],
            capture_output=True,
            text=True,
        )
    finally:
        os.unlink(listing_path)
    if result.returncode != 0 or not os.path.isfile(dest) or os.path.getsize(dest) == 0:
        tail = (result.stderr or "")[-1500:]
        raise RuntimeError(f"Could not join the paragraphs.\n{tail}")
