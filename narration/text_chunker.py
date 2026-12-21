"""Split one normalized paragraph into VoxCPM2 chunks, then stitch the audio.

The editor keeps the original paragraph. This module runs on the text that
is about to be spoken. A short sentence stays whole. A long one breaks at a
colon, a dash, a comma, or a conjunction, and only then at a word boundary.
"""

from __future__ import annotations

import re
from typing import List, Sequence, Tuple

MAX_WORDS_PER_CHUNK = 34
CLAUSE_PAUSE_MS = 60
SENTENCE_PAUSE_MS = 280
TAIL_MS = 50
END_TAIL_MS = 140
FADE_MS = 10
END_FADE_MS = 25
WINDOW_MS = 10
RMS_THRESHOLD = 0.012
EDGE_RMS_THRESHOLD = 0.006
QUIET_TAIL_FACTOR = 2.0
MAX_INTERNAL_PAUSE_MS = 220
KEEP_INTERNAL_PAUSE_MS = 180
MIN_WORDS = 5
WHITESPACE_SPLIT_WORDS = 30

_DOT = "\u0001"
_ABBREVIATIONS = ("dott", "sig", "on", "art", "n")
_COMMA_CONJUNCTIONS = (
    "e", "ma", "però", "pero", "quindi", "perché", "perche",
    "mentre", "oltre", "che", "dove", "quando", "con",
)
_BARE_CONJUNCTIONS = (
    "ma", "però", "pero", "quindi", "perché", "perche", "mentre", "oppure", "e",
)
_TERMINATORS = set(".!?…;")

Chunk = Tuple[str, str]


def split_paragraph(
    text: str,
    max_words_per_chunk: int = MAX_WORDS_PER_CHUNK,
) -> List[Chunk]:
    """Return (chunk, break_type) for one paragraph.

    break_type is "clause" inside a sentence, "sentence" after a sentence
    that is not the last, and "end" on the last chunk.
    """
    flat = " ".join(str(text or "").split())
    if not flat:
        return []
    limit = max(MIN_WORDS, int(max_words_per_chunk))
    sentences = _split_sentences(flat)
    pieces: List[Chunk] = []
    for index, sentence in enumerate(sentences):
        parts = _split_clauses(sentence, limit)
        last_sentence = index == len(sentences) - 1
        for part_index, part in enumerate(parts):
            last_part = part_index == len(parts) - 1
            if not last_part:
                kind = "clause"
            elif not last_sentence:
                kind = "sentence"
            else:
                kind = "end"
            pieces.append((part, kind))
    return pieces


def pause_samples(
    break_type: str,
    sample_rate: int,
    clause_pause_ms: int = CLAUSE_PAUSE_MS,
    sentence_pause_ms: int = SENTENCE_PAUSE_MS,
) -> int:
    """Silence inserted after a chunk. The last chunk adds none."""
    if break_type == "clause":
        milliseconds = clause_pause_ms
    elif break_type == "sentence":
        milliseconds = sentence_pause_ms
    else:
        return 0
    return int(round(int(sample_rate) * max(0, int(milliseconds)) / 1000.0))


def _window_samples(sample_rate: int, window_ms: int = WINDOW_MS) -> int:
    return max(1, int(round(int(sample_rate) * max(1, int(window_ms)) / 1000.0)))


def _window_rms(audio, sample_rate: int, window_ms: int = WINDOW_MS):
    """Return non-overlapping short-window RMS values and the window length."""
    import numpy as np

    samples = np.asarray(audio, dtype=np.float32).reshape(-1)
    window = _window_samples(sample_rate, window_ms)
    if samples.size == 0:
        return np.zeros(0, dtype=np.float32), window
    count = int(np.ceil(samples.size / float(window)))
    rms = np.empty(count, dtype=np.float32)
    for index in range(count):
        start = index * window
        piece = samples[start:start + window]
        rms[index] = float(np.sqrt(np.mean(np.square(piece, dtype=np.float64))))
    return rms, window


def trim_edges(
    audio,
    sample_rate: int,
    tail_ms: int = TAIL_MS,
    threshold: float = EDGE_RMS_THRESHOLD,
    window_ms: int = WINDOW_MS,
    quiet_tail_factor: float = QUIET_TAIL_FACTOR,
    lead_tail_ms: int | None = None,
    end_tail_ms: int | None = None,
):
    """Drop leading and trailing silence, leaving a short room tail.

    Silence is decided from short-window RMS, not single-sample peaks.
    The first and last windows at or above the edge threshold bound the
    kept audio, so a brief consonant closure cannot drop a quiet final
    syllable. quiet_tail_factor is accepted for older callers and unused.
    """
    import numpy as np

    samples = np.asarray(audio, dtype=np.float32).reshape(-1)
    if samples.size == 0:
        return samples
    rms, window = _window_rms(samples, sample_rate, window_ms)
    if rms.size == 0:
        return samples
    loud = np.flatnonzero(rms >= float(threshold))
    if loud.size == 0:
        return samples
    first = int(loud[0])
    last = int(loud[-1])
    lead_ms = tail_ms if lead_tail_ms is None else lead_tail_ms
    trail_ms = tail_ms if end_tail_ms is None else end_tail_ms
    lead_keep = int(round(int(sample_rate) * max(0, int(lead_ms)) / 1000.0))
    trail_keep = int(round(int(sample_rate) * max(0, int(trail_ms)) / 1000.0))
    start = max(0, first * window - lead_keep)
    end = min(int(samples.size), (last + 1) * window + trail_keep)
    if end <= start:
        return samples
    return samples[start:end]


def cap_internal_pauses(
    audio,
    sample_rate: int,
    max_pause_ms: int = MAX_INTERNAL_PAUSE_MS,
    keep_pause_ms: int = KEEP_INTERNAL_PAUSE_MS,
    fade_ms: int = FADE_MS,
    threshold: float = RMS_THRESHOLD,
    window_ms: int = WINDOW_MS,
):
    """Shorten over-long silence inside one generated chunk.

    Pauses at or under max_pause_ms stay as generated. Only the middle of a
    longer silence is removed, with short fades so the cut does not click.
    """
    import numpy as np

    samples = np.asarray(audio, dtype=np.float32).reshape(-1)
    if samples.size == 0:
        return samples
    rms, window = _window_rms(samples, sample_rate, window_ms)
    loud = np.flatnonzero(rms >= float(threshold))
    if loud.size < 2:
        return samples
    max_pause = int(round(int(sample_rate) * max(0, int(max_pause_ms)) / 1000.0))
    keep_pause = int(round(int(sample_rate) * max(0, int(keep_pause_ms)) / 1000.0))
    if max_pause <= 0 or keep_pause < 0:
        return samples
    keep_pause = min(keep_pause, max_pause)
    first = int(loud[0])
    last = int(loud[-1])
    runs = []
    run_start = None
    for index in range(first, last + 1):
        silent = float(rms[index]) < float(threshold)
        if silent and run_start is None:
            run_start = index
        elif not silent and run_start is not None:
            runs.append((run_start, index))
            run_start = None
    for run_start, run_end in reversed(runs):
        start = run_start * window
        end = min(int(samples.size), run_end * window)
        length = end - start
        if length <= max_pause:
            continue
        left_keep = keep_pause // 2
        right_keep = keep_pause - left_keep
        cut_from = start + left_keep
        cut_to = end - right_keep
        if cut_to <= cut_from:
            continue
        left = samples[:cut_from].copy()
        right = samples[cut_to:].copy()
        fade = int(round(int(sample_rate) * max(0, int(fade_ms)) / 1000.0))
        if fade > 0:
            fade = min(fade, left.size, right.size)
            if fade > 0:
                ramp = np.linspace(1.0, 0.0, fade, endpoint=False, dtype=np.float32)
                left[-fade:] *= ramp
                right[:fade] *= ramp[::-1]
        samples = np.concatenate([left, right])
    return samples


def apply_edge_fades(
    audio,
    sample_rate: int,
    fade_ms: int = FADE_MS,
    end_fade_ms: int | None = None,
):
    """Short fade at both ends so a cut does not click."""
    import numpy as np

    samples = np.asarray(audio, dtype=np.float32).reshape(-1).copy()
    lead = int(round(int(sample_rate) * max(0, int(fade_ms)) / 1000.0))
    trail_ms = fade_ms if end_fade_ms is None else end_fade_ms
    trail = int(round(int(sample_rate) * max(0, int(trail_ms)) / 1000.0))
    if samples.size < 2 or (lead <= 0 and trail <= 0):
        return samples
    lead = min(max(0, lead), int(samples.size) // 2)
    trail = min(max(0, trail), int(samples.size) // 2)
    if lead > 0:
        ramp = np.linspace(0.0, 1.0, lead, endpoint=False, dtype=np.float32)
        samples[:lead] *= ramp
    if trail > 0:
        ramp = np.linspace(0.0, 1.0, trail, endpoint=False, dtype=np.float32)
        samples[-trail:] *= ramp[::-1]
    return samples


def stitch_chunks(
    chunks: Sequence[tuple],
    sample_rate: int,
    clause_pause_ms: int = CLAUSE_PAUSE_MS,
    sentence_pause_ms: int = SENTENCE_PAUSE_MS,
    max_internal_pause_ms: int = MAX_INTERNAL_PAUSE_MS,
    keep_internal_pause_ms: int = KEEP_INTERNAL_PAUSE_MS,
):
    """Trim, cap internal pauses, and fade each chunk, then insert stitch gaps."""
    import numpy as np

    parts = []
    audible = [(audio, kind) for audio, kind in chunks if np.asarray(audio).size]
    for index, (audio, kind) in enumerate(audible):
        last_chunk = kind == "end" or index == len(audible) - 1
        trimmed = trim_edges(
            audio,
            sample_rate,
            lead_tail_ms=TAIL_MS,
            end_tail_ms=END_TAIL_MS if last_chunk else TAIL_MS,
        )
        capped = cap_internal_pauses(
            trimmed,
            sample_rate,
            max_pause_ms=max_internal_pause_ms,
            keep_pause_ms=keep_internal_pause_ms,
        )
        shaped = apply_edge_fades(
            capped,
            sample_rate,
            fade_ms=FADE_MS,
            end_fade_ms=END_FADE_MS if last_chunk else FADE_MS,
        )
        parts.append(np.asarray(shaped, dtype=np.float32).reshape(-1))
        if index >= len(audible) - 1:
            continue
        gap = pause_samples(kind, sample_rate, clause_pause_ms, sentence_pause_ms)
        if gap > 0:
            parts.append(np.zeros(gap, dtype=np.float32))
    if not parts:
        return np.zeros(0, dtype=np.float32)
    return np.concatenate(parts)


def _split_sentences(text: str) -> List[str]:
    protected = _protect(text)
    sentences: List[str] = []
    start = 0
    index = 0
    length = len(protected)
    while index < length:
        mark = _terminator_length(protected, index)
        if not mark:
            index += 1
            continue
        after = index + mark
        if after < length and not protected[after].isspace():
            index += 1
            continue
        cursor = after
        while cursor < length and protected[cursor].isspace():
            cursor += 1
        piece = protected[start:after].strip()
        if piece:
            sentences.append(_restore(piece))
        start = cursor
        index = cursor
    tail = protected[start:].strip()
    if tail:
        sentences.append(_restore(tail))
    return sentences or [_restore(protected.strip())]


def _terminator_length(text: str, index: int) -> int:
    if text.startswith("...", index):
        return 3
    if text[index] in _TERMINATORS:
        return 1
    return 0


def _protect(text: str) -> str:
    pattern = r"(?i)\b(?:" + "|".join(_ABBREVIATIONS) + r")\."
    hidden = re.sub(pattern, lambda match: match.group(0).replace(".", _DOT), text)
    return re.sub(r"(?<=\d)\.(?=\d)", _DOT, hidden)


def _restore(text: str) -> str:
    return text.replace(_DOT, ".")


def _split_clauses(text: str, max_words: int) -> List[str]:
    cleaned = " ".join(str(text or "").split())
    if not cleaned:
        return []
    if len(cleaned.split()) <= max_words:
        return [cleaned]
    cut = _best_cut(cleaned)
    if cut is None:
        return [cleaned]
    left = cleaned[:cut].strip()
    right = cleaned[cut:].strip()
    # The cut keeps the comma or dash on the left. The model reads that
    # dangling mark as "punto", so an internal piece does not carry it.
    left = left.rstrip(",:—– ")
    if not left or not right:
        return [cleaned]
    if len(left.split()) >= len(cleaned.split()) or len(right.split()) >= len(cleaned.split()):
        return [cleaned]
    return _split_clauses(left, max_words) + _split_clauses(right, max_words)


def _best_cut(text: str) -> int | None:
    words = text.split()
    total = len(words)
    groups = _cut_groups(text)
    for priority in range(4):
        close = [
            item for item in groups[priority]
            if _valid_side(item[0], total) and _near_middle(item[0], total)
        ]
        if close:
            return min(close, key=lambda item: (abs(item[0] - total / 2.0), item[1]))[1]
    for priority in range(4):
        usable = [item for item in groups[priority] if _valid_side(item[0], total)]
        if usable:
            return min(usable, key=lambda item: (abs(item[0] - total / 2.0), item[1]))[1]
    if total < WHITESPACE_SPLIT_WORDS:
        return None
    left_words = min(
        range(MIN_WORDS, total - MIN_WORDS + 1),
        key=lambda count: abs(count - total / 2.0),
    )
    return _boundary_after_word(text, left_words)


def _cut_groups(text: str) -> dict:
    groups = {0: [], 1: [], 2: [], 3: []}
    for match in re.finditer(r"[:—–]", text):
        if _digit_around(text, match.start(), ":"):
            continue
        end = match.end()
        groups[0].append((len(text[:end].split()), end))
    for match in re.finditer(r",", text):
        if _digit_around(text, match.start(), ","):
            continue
        end = match.end()
        follower = text[end:].lstrip()
        kind = 1 if _starts_with_word(follower, _COMMA_CONJUNCTIONS) else 2
        groups[kind].append((len(text[:end].split()), end))
    for match in re.finditer(
        r"\b(?:" + "|".join(_BARE_CONJUNCTIONS) + r")\b",
        text,
        flags=re.IGNORECASE,
    ):
        if match.start() == 0:
            continue
        if match.start() > 0 and text[match.start() - 1] in ",;:":
            continue
        groups[3].append((len(text[:match.start()].split()), match.start()))
    return groups


def _starts_with_word(text: str, words: Sequence[str]) -> bool:
    head = text.split(None, 1)[0] if text.split() else ""
    token = head.lower().strip(".,;:!?…\"'")
    return token in words


def _digit_around(text: str, index: int, mark: str) -> bool:
    if index >= len(text) or text[index] != mark:
        return False
    before = text[:index].rstrip()
    after = text[index + 1:].lstrip()
    return bool(before and before[-1].isdigit() and after and after[0].isdigit())


def _valid_side(left_words: int, total: int) -> bool:
    right = total - left_words
    return left_words >= MIN_WORDS and right >= MIN_WORDS


def _near_middle(left_words: int, total: int) -> bool:
    return abs(left_words - total / 2.0) <= max(8, total * 0.30)


def _boundary_after_word(text: str, left_words: int) -> int | None:
    seen = 0
    for match in re.finditer(r"\S+", text):
        seen += 1
        if seen == left_words:
            return match.end()
    return None
