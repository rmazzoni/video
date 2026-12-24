"""Dubbing tab for a news episode.

Italian speech is the VoxCPM2 clone. English uses the reference clip.
Edge TTS is not used.
"""

from __future__ import annotations

import math
import os
import random
import re
import subprocess
import sys
import tempfile
import threading
from pathlib import Path

import yaml
from PyQt6.QtCore import QEvent, QObject, QSize, Qt, QThread, QTimer, QUrl, pyqtSignal
from PyQt6.QtGui import (
    QColor,
    QIcon,
    QImage,
    QKeySequence,
    QPixmap,
    QShortcut,
    QSyntaxHighlighter,
    QTextCharFormat,
    QTextCursor,
)
from PyQt6.QtMultimedia import QAudioOutput, QMediaPlayer
from PyQt6.QtWidgets import (
    QCheckBox,
    QComboBox,
    QDialog,
    QDialogButtonBox,
    QFileDialog,
    QHBoxLayout,
    QInputDialog,
    QLabel,
    QLineEdit,
    QListWidget,
    QListWidgetItem,
    QMenu,
    QMessageBox,
    QPlainTextEdit,
    QProgressBar,
    QPushButton,
    QScrollArea,
    QSizePolicy,
    QSlider,
    QSplitter,
    QVBoxLayout,
    QWidget,
)

from narration.qwen_voice import VoiceCancelled, VoiceRun, synthesize_scenes, validate_request
from narration.voxcpm_voice import (
    italian_voice_running,
    shutdown_italian_voice,
    warm_italian_voice,
)
from narration.tts_engine import apply_tts_fixups
from sleepy.chapter import (
    normalize_language,
    paragraphs_from_html,
    paragraphs_from_paste,
    prepare_pasted_narration,
)
from video.ken_burns_generator import OPTIMAL_SHOT_SECONDS, required_shot_count

_GPU_OWNER = "clone-voice"

# Filled paragraph mark: blue missing, green current, orange text changed.
_STATUS_FILL = {
    "not_dubbed": "#3B82F6",
    "to_redub": "#F59E0B",
    "dubbed": "#22C55E",
}
_STATUS_TIP = {
    "not_dubbed": "Not dubbed",
    "to_redub": "The text changed after this paragraph was dubbed",
    "dubbed": "Dubbed and up to date",
}
_PREVIEW_ICON = Path(__file__).resolve().parent / "icons" / "preview_play.png"
_PREVIEW_PIXMAPS: dict = {}
_PREVIEW_SOURCE_FILL = (26, 115, 181)
_PREVIEW_SOURCE_WHITE = (240, 248, 255)


def _preview_pixmap(fill: str) -> QPixmap:
    """Recolor the sample play icon. The white border and triangle stay white."""
    cached = _PREVIEW_PIXMAPS.get(fill)
    if cached is not None:
        return cached
    source = QImage(str(_PREVIEW_ICON))
    if source.isNull():
        pixmap = QPixmap()
        _PREVIEW_PIXMAPS[fill] = pixmap
        return pixmap
    image = source.convertToFormat(QImage.Format.Format_ARGB32)
    target = QColor(fill)
    fill_red, fill_green, fill_blue = _PREVIEW_SOURCE_FILL
    white_red, white_green, white_blue = _PREVIEW_SOURCE_WHITE
    span = max(1, white_red - fill_red)
    for y in range(image.height()):
        for x in range(image.width()):
            color = image.pixelColor(x, y)
            if color.alpha() == 0:
                continue
            if color.red() > 200 and color.green() > 200 and color.blue() > 200:
                continue
            white_weight = (color.red() - fill_red) / span
            white_weight = 0.0 if white_weight < 0 else 1.0 if white_weight > 1 else white_weight
            mixed = QColor(
                int(target.red() + (white_red - target.red()) * white_weight),
                int(target.green() + (white_green - target.green()) * white_weight),
                int(target.blue() + (white_blue - target.blue()) * white_weight),
                color.alpha(),
            )
            image.setPixelColor(x, y, mixed)
    pixmap = QPixmap.fromImage(image)
    _PREVIEW_PIXMAPS[fill] = pixmap
    return pixmap
_BTN_COLORS = {
    "none": ("#555555", "#444444"),
    "all_stale": ("#c0392b", "#a93226"),
    "stale": ("#e67e22", "#ca6f1e"),
    "complete": ("#27ae60", "#1e8449"),
}
_BTN_SS = (
    "QPushButton {{ background-color:{bg}; color:white; font-weight:bold; "
    "font-size:15px; border-radius:5px; padding:4px 14px; border:none; }}"
    "QPushButton:hover {{ background-color:{hv}; }}"
    "QPushButton:pressed {{ background-color:{hv}; }}"
    "QPushButton:disabled {{ background-color:#555; color:#999; }}"
)


class _SpellHighlighter(QSyntaxHighlighter):
    """Underlines misspelled words. Same dictionary file as Main's Dubbing tab."""

    _ITALIAN_ELISIONS = {
        "all", "bell", "c", "coll", "d", "dall", "dell", "gl", "l",
        "m", "n", "nell", "quest", "quell", "s", "senz", "sott", "sull", "t",
        "un",
    }
    _CUSTOM_WORDS_PATH = os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
        "config", "spell_custom_words.txt",
    )
    _custom_words: set[str] = set()
    _shared_checkers: dict = {}

    @classmethod
    def _load_custom_words(cls) -> set[str]:
        words: set[str] = set()
        try:
            path = Path(cls._CUSTOM_WORDS_PATH)
            lines = path.read_text(encoding="utf-8-sig").splitlines()
            cleaned: list[str] = []
            for line in lines:
                word = line.split("#", 1)[0].strip()
                normalized = word.casefold()
                if word and normalized in words:
                    continue
                cleaned.append(line)
                if word:
                    words.add(normalized)
            if cleaned != lines:
                path.write_text("\n".join(cleaned).rstrip() + "\n", encoding="utf-8")
        except FileNotFoundError:
            pass
        except Exception:
            pass
        return words

    @classmethod
    def add_custom_word(cls, word: str) -> bool:
        normalized = word.strip().casefold()
        cls._custom_words = cls._load_custom_words()
        if not normalized or normalized in cls._custom_words:
            return False
        path = Path(cls._CUSTOM_WORDS_PATH)
        path.parent.mkdir(parents=True, exist_ok=True)
        needs_newline = path.exists() and path.stat().st_size > 0
        with path.open("a", encoding="utf-8") as handle:
            if needs_newline:
                with path.open("rb") as source:
                    source.seek(-1, os.SEEK_END)
                    if source.read(1) not in (b"\n", b"\r"):
                        handle.write("\n")
            handle.write(word.strip() + "\n")
        cls._custom_words.add(normalized)
        return True

    def __init__(self, parent, language: str = "it"):
        super().__init__(parent)
        self._fmt = QTextCharFormat()
        self._fmt.setUnderlineStyle(QTextCharFormat.UnderlineStyle.SpellCheckUnderline)
        self._fmt.setUnderlineColor(QColor("#FF5555"))
        self._checker = None
        if not _SpellHighlighter._custom_words:
            _SpellHighlighter._custom_words = _SpellHighlighter._load_custom_words()
        self.set_language(language)

    def set_language(self, language: str) -> None:
        try:
            from spellchecker import SpellChecker
            checker = _SpellHighlighter._shared_checkers.get(language)
            if checker is None:
                checker = SpellChecker(language=language)
                _SpellHighlighter._shared_checkers[language] = checker
            if _SpellHighlighter._custom_words:
                checker.word_frequency.load_words(_SpellHighlighter._custom_words)
            self._checker = checker
        except Exception:
            self._checker = None
        self.rehighlight()

    def highlightBlock(self, text: str) -> None:
        if not self._checker or not text.strip():
            return
        for match in re.finditer(r"[A-Za-zÀ-ÖØ-öø-ÿ]+(?:['’][A-Za-zÀ-ÖØ-öø-ÿ]+)?", text):
            word = match.group()
            parts = re.split(r"['’]", word, maxsplit=1)
            checked = word
            offset = 0
            if len(parts) == 2 and parts[0].casefold() in self._ITALIAN_ELISIONS:
                checked = parts[1]
                offset = len(parts[0]) + 1
            if checked.casefold() not in self._custom_words and self._checker.unknown([checked]):
                self.setFormat(match.start() + offset, len(checked), self._fmt)


def rate_percent(speed: float) -> int:
    return int(round((float(speed) - 1.0) * 100))


def speed_badge_text(percent, has_audio: bool) -> str:
    if not has_audio or percent is None:
        return "—"
    return f"{1 + int(percent) / 100:.2f}x"


def apply_playback_speed(path: str, speed: float) -> None:
    """Stretch a scene mp3. 1.0 leaves the clone's file untouched."""
    factor = float(speed)
    if abs(factor - 1.0) < 0.005:
        return
    factor = min(2.0, max(0.5, factor))
    folder = os.path.dirname(path) or "."
    handle, temporary = tempfile.mkstemp(suffix=".mp3", dir=folder)
    os.close(handle)
    try:
        result = subprocess.run(
            [
                "ffmpeg", "-y", "-i", path,
                "-filter:a", f"atempo={factor:.4f}",
                "-c:a", "libmp3lame", "-b:a", "192k",
                temporary,
            ],
            capture_output=True,
            text=True,
        )
        if result.returncode != 0 or not os.path.isfile(temporary) or os.path.getsize(temporary) == 0:
            tail = (result.stderr or "")[-800:]
            raise RuntimeError(f"Could not apply speed {factor:.2f}x.\n{tail}")
        os.replace(temporary, path)
        temporary = ""
    finally:
        if temporary and os.path.exists(temporary):
            try:
                os.remove(temporary)
            except OSError:
                pass


def _audio_seconds(path: str) -> float:
    if not path or not os.path.isfile(path):
        return 0.0
    try:
        from mutagen.mp3 import MP3
        return float(MP3(path).info.length)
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
    return 0.0


def _clock(seconds: float) -> str:
    total = max(0, int(float(seconds) + 0.5))
    minutes, secs = divmod(total, 60)
    return f"{minutes:02d}:{secs:02d}"


def _chapter_audio_filename(number: int, title: str) -> str:
    safe = re.sub(r'[<>:"/\\|?*]', "", str(title or "")).strip() or "Chapter"
    safe = re.sub(r"\s+", "_", safe)
    return f"{int(number):02d}_{safe}.mp3"


_DICTIONARY_EDGE = "\"'«»“”„‟‘’‹›`"


def dictionary_word(text: str) -> str:
    """Return the dictionary word inside a selection, ignoring wrapping quotes."""
    raw = str(text or "").replace("\u2029", " ").strip().strip(_DICTIONARY_EDGE).strip()
    if re.fullmatch(r"[A-Za-zÀ-ÖØ-öø-ÿ]+(?:['’][A-Za-zÀ-ÖØ-öø-ÿ]+)?", raw):
        return raw
    return ""


def _yaml_entry(existing: dict, scene_id: int) -> dict:
    if not isinstance(existing, dict):
        return {}
    entry = existing.get(scene_id, existing.get(str(scene_id), {}))
    return entry if isinstance(entry, dict) else {}


def paragraph_dub_state(
    *,
    has_audio: bool,
    text: str,
    spoken: str | None,
    has_record: bool,
    voice_ok: bool = True,
    edited: bool = False,
) -> str:
    """Blue when there is no audio, green when it matches, orange when it does not.

    ``spoken`` is the paragraph text last sent to the voice. A record without
    that field is an older save: the paragraph stays green until it is edited.
    Audio with no record at all is stale, because the file is not tied to this text.
    """
    if not has_audio:
        return "not_dubbed"
    if not voice_ok:
        return "to_redub"
    if spoken is not None:
        return "to_redub" if text.strip() != str(spoken).strip() else "dubbed"
    if edited or not has_record:
        return "to_redub"
    return "dubbed"


def chapter_mark(states: list) -> tuple:
    """One mark for a chapter: orange wins, then blue, then a green check."""
    if not states:
        return "–", "#8E8B90"
    if any(state == "to_redub" for state in states):
        return "●", "#F59E0B"
    if any(state == "not_dubbed" for state in states):
        return "●", "#3B82F6"
    return "✓", "#22C55E"


def assign_chapters(scene_ids, stored) -> list:
    """Put every scene in one chapter, keeping a saved split when the ids still exist.

    Scene ids that are no longer in the episode are dropped. Ids that are not
    listed yet are added to the last chapter. With no saved split, every
    paragraph starts in Chapter 1.
    """
    ids = []
    known = set()
    for raw in scene_ids or []:
        try:
            scene_id = int(raw)
        except (TypeError, ValueError):
            continue
        if scene_id not in known:
            ids.append(scene_id)
            known.add(scene_id)
    if not isinstance(stored, list) or not stored:
        return [{"title": "Chapter 1", "scene_ids": list(ids)}]
    chapters = []
    used = set()
    for row in stored:
        if not isinstance(row, dict):
            continue
        title = str(row.get("title") or "").strip() or f"Chapter {len(chapters) + 1}"
        kept = []
        for raw in row.get("scene_ids") or []:
            try:
                scene_id = int(raw)
            except (TypeError, ValueError):
                continue
            if scene_id in known and scene_id not in used:
                kept.append(scene_id)
                used.add(scene_id)
        chapters.append({"title": title, "scene_ids": kept})
    if not chapters:
        return [{"title": "Chapter 1", "scene_ids": list(ids)}]
    missing = [scene_id for scene_id in ids if scene_id not in used]
    if missing:
        chapters[-1]["scene_ids"].extend(missing)
    return chapters


def place_chapter_scenes(chapters, scenes, chapter_index, new_scenes, *, replace: bool):
    """Add paragraphs to one chapter. Other chapters keep their scene ids.

    ``replace`` removes that chapter's current paragraphs first. New ids
    continue after the highest id already used, so existing audio files stay
    attached to the paragraphs that were not replaced.
    """
    copied = []
    for index, chapter in enumerate(chapters or []):
        if not isinstance(chapter, dict):
            continue
        title = str(chapter.get("title") or "").strip() or f"Chapter {len(copied) + 1}"
        scene_ids = []
        for raw in chapter.get("scene_ids") or []:
            try:
                scene_ids.append(int(raw))
            except (TypeError, ValueError):
                continue
        copied.append({"title": title, "scene_ids": scene_ids})
    if not copied:
        copied = [{"title": "Chapter 1", "scene_ids": []}]
    index = max(0, min(int(chapter_index or 0), len(copied) - 1))
    by_id = {}
    for scene in scenes or []:
        if not isinstance(scene, dict):
            continue
        try:
            scene_id = int(scene["id"])
        except (KeyError, TypeError, ValueError):
            continue
        by_id[scene_id] = {
            "id": scene_id,
            "text": str(scene.get("text") or ""),
            "caption": str(scene.get("caption") or ""),
        }
    removed = []
    if replace:
        removed = list(copied[index]["scene_ids"])
        copied[index]["scene_ids"] = []
        for scene_id in removed:
            by_id.pop(scene_id, None)
    used = set(by_id)
    # A removed paragraph keeps its number. The next paragraph must not
    # inherit that number, or the old text and audio come back with it.
    next_id = max(used | set(removed), default=0) + 1
    fresh_ids = []
    for row in new_scenes or []:
        if not isinstance(row, dict):
            continue
        text = str(row.get("text") or "")
        if not text.strip():
            continue
        while next_id in used:
            next_id += 1
        by_id[next_id] = {
            "id": next_id,
            "text": text,
            "caption": str(row.get("caption") or ""),
        }
        fresh_ids.append(next_id)
        used.add(next_id)
        next_id += 1
    copied[index]["scene_ids"].extend(fresh_ids)
    ordered = []
    seen = set()
    for chapter in copied:
        for scene_id in chapter["scene_ids"]:
            if scene_id in by_id and scene_id not in seen:
                ordered.append(by_id[scene_id])
                seen.add(scene_id)
    return copied, ordered, removed


class _DubWorker(QObject):
    progress = pyqtSignal(str)
    scene_ready = pyqtSignal(int)
    finished = pyqtSignal(bool, str)

    def __init__(self, kwargs: dict, voice_run, speed: float, speak, cancelled):
        super().__init__()
        self._kwargs = kwargs
        self._voice_run = voice_run
        self._speed = float(speed)
        self._speak = speak
        self._cancelled = cancelled

    def run(self) -> None:
        def _on_progress(message: str) -> None:
            text = str(message or "")
            self.progress.emit(text)
            if not text.startswith("Spoke scene "):
                return
            parts = text.split()
            if len(parts) < 3:
                return
            try:
                scene_id = int(parts[2])
            except ValueError:
                return
            audio = os.path.join(str(self._kwargs["output_dir"]), f"scene_{scene_id:03d}.mp3")
            try:
                apply_playback_speed(audio, self._speed)
                _store_scene_timing(str(self._kwargs["timings_path"]), scene_id, _audio_seconds(audio))
            except Exception as exc:
                self.progress.emit(f"Scene {scene_id} speed change failed: {exc}")
            self.scene_ready.emit(scene_id)

        try:
            self._speak(
                on_progress=_on_progress,
                voice_run=self._voice_run,
                **self._kwargs,
            )
            self.finished.emit(True, "Dubbing finished.")
        except self._cancelled as exc:
            self.finished.emit(False, str(exc))
        except Exception as exc:
            self.finished.emit(False, str(exc))


def _store_scene_timing(path: str, scene_id: int, seconds: float) -> None:
    data = {}
    if os.path.isfile(path):
        loaded = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        if isinstance(loaded, dict):
            data = loaded
    data[int(scene_id)] = round(float(seconds), 3)
    os.makedirs(os.path.dirname(path), exist_ok=True)
    Path(path).write_text(yaml.safe_dump(data, sort_keys=True), encoding="utf-8")


class _PasteNarrationEdit(QPlainTextEdit):
    """Keep each Word paragraph when the clipboard is HTML or plain text."""

    def insertFromMimeData(self, source) -> None:
        plain = []
        html_paragraphs = []
        if source is not None and source.hasText():
            plain = paragraphs_from_paste(source.text())
        if source is not None and source.hasHtml():
            html_paragraphs = paragraphs_from_html(source.html())
        # Word's plain text has one return per paragraph. Its HTML also
        # wraps a paragraph across lines, so a longer HTML split is not
        # used when the plain text already has the paragraphs.
        if len(plain) > 1:
            paragraphs = plain
        elif len(html_paragraphs) > 1:
            paragraphs = html_paragraphs
        else:
            paragraphs = plain or html_paragraphs
        if paragraphs:
            self.insertPlainText("\n\n".join(paragraphs))
            return
        super().insertFromMimeData(source)


class SleepyDubbingTab(QWidget):
    """Scene cards, the Main Dubbing commands, and the cloned voice."""

    _warm_note = pyqtSignal(str)
    _warm_failed = pyqtSignal(str)

    def __init__(self, host):
        super().__init__(host)
        self.host = host
        self.setObjectName("sleepyDubbing")
        self._editors: dict = {}
        self._cards: dict = {}
        self._preview_buttons: dict = {}
        self._dirty: dict = {}
        self._highlighters: dict = {}
        self._speed_labels: dict = {}
        self._duration_labels: dict = {}
        self._image_labels: dict = {}
        self._tool_rows: dict = {}
        self._rates: dict = {}
        self._bookmarks: dict = {}
        self._spoken: dict = {}
        self._spoken_voice: dict = {}
        self._seeds: dict = {}
        self._regen_buttons: dict = {}
        self._merge_buttons: dict = {}
        self._undo_merge_buttons: dict = {}
        self._up_buttons: dict = {}
        self._down_buttons: dict = {}
        self._size_sliders: dict = {}
        self._merge_undos: list = []
        self._sent_text: dict = {}
        self._has_record: dict = {}
        self._baseline: dict = {}
        self._chapters: list = []
        self._chapter_index = 0
        self._chapter_marks: list = []
        self._refreshing_chapters = False
        self._selected_sid = None
        self._has_unsaved = False
        self._spell_lang = "it"
        self._loaded_for = ""
        self._synthesis_busy = False
        self._redub_armed = False
        self._pause_timer = QTimer(self)
        self._pause_timer.setSingleShot(True)
        self._pause_timer.timeout.connect(self._advance_playback)
        self._play_watch = QTimer(self)
        self._play_watch.setInterval(200)
        self._play_watch.timeout.connect(self._recover_stopped_playback)
        self._play_switching = False
        self._gpu_held = False
        self._play_sid = None
        self._warm_thread: threading.Thread | None = None
        self._worker = None
        self._thread = None
        self._full_player = None
        self._find_cursor = None
        self._build()
        self._warm_note.connect(self._status.setText)
        self._warm_failed.connect(self._on_warm_failed)

    def _build(self) -> None:
        root = QVBoxLayout(self)
        root.setSpacing(4)
        bar = QHBoxLayout()
        self._status = QLabel(
            "Paste or upload the narration. A blank line starts a paragraph. "
            "Split the paragraphs into chapters on the left."
        )
        self._status.setStyleSheet("color:#8E8B90; font-size:13px;")
        bar.addWidget(self._status, 1)

        paste = QPushButton("Paste narration")
        paste.setToolTip(
            "Paste the narration. A Word paragraph, or a blank line, becomes a scene."
        )
        paste.clicked.connect(self.paste_narration)

        upload = QPushButton("Upload narration")
        upload.setToolTip("Load a .txt or .docx file. A blank line, or a Word paragraph, separates scenes.")
        upload.clicked.connect(self.upload_narration)

        load = QPushButton("Load from Scenes")
        load.setToolTip("Show the scenes already saved for this episode")
        load.clicked.connect(self.load_from_scenes)

        self._save_btn = QPushButton("💾 Save Dubbing")
        self._save_btn.setToolTip("Save all dubbed text to dubbing.yaml  (Ctrl+S)")
        self._save_btn.clicked.connect(lambda: self.save(quiet=False))

        self._all_btn = QPushButton("⏩ Dub All")
        self._all_btn.setToolTip("Synthesise the cloned voice for every scene that needs it")
        self._all_btn.clicked.connect(lambda: self.dub_all(force=False))

        self._redub_btn = QPushButton("↻ Redub All")
        self._redub_btn.setToolTip(
            "Speak every scene again with the cloned voice, even when the line has not changed."
        )
        self._redub_btn.clicked.connect(lambda: self.dub_all(force=True))

        self._redub_one_btn = QPushButton("Redub Selected")
        self._redub_one_btn.setToolTip("Speak the selected paragraph again  (Ctrl+D)")
        self._redub_one_btn.clicked.connect(self.redub_selected)

        self._play_btn = QPushButton("▶ Play")
        self._play_btn.setToolTip("Play all dubbed audio starting from the current scene")
        self._play_btn.clicked.connect(self.play_from_current)

        self._voice = QComboBox()
        self._voice.setFixedHeight(28)
        self._voice.setMinimumContentsLength(16)
        self._voice.addItem("Italian · VoxCPM2", "Italian")
        self._voice.addItem("English", "English")
        self._voice.setToolTip(
            "Italian is the VoxCPM2 clone. English uses the reference clip on the Voice tab."
        )
        self._voice.currentIndexChanged.connect(self._on_voice_changed)

        prefs = getattr(self.host, "_prefs", None) or {}

        def _pref_int(key: str, default: int) -> int:
            try:
                return int(prefs.get(key, default))
            except (TypeError, ValueError):
                return int(default)

        self._chunk_words = _pref_int("vox_max_words", 34)
        self._clause_pause_ms = _pref_int("vox_clause_pause_ms", 60)
        self._sentence_pause_ms = _pref_int("vox_sentence_pause_ms", 280)

        export_text = QPushButton("Export text")
        export_text.setToolTip(
            "Save the edited narration as a .txt file, with the chapter titles and paragraph order"
        )
        export_text.clicked.connect(self.export_text)

        export = QPushButton("📄 Export Word")
        export.setToolTip(
            "Export all dubbed text to a .docx file, with the chapter titles and paragraph order"
        )
        export.clicked.connect(self.export_word)

        export_audio = QPushButton("Export Audio")
        export_audio.setToolTip(
            "Save one audio file per chapter, with the dubbed paragraphs in chapter order"
        )
        export_audio.clicked.connect(self.export_audio)

        find = QPushButton("🔍 Find")
        find.setToolTip("Open Find / Replace panel  (Ctrl+F)")
        find.setFixedHeight(28)
        find.clicked.connect(self._toggle_find)

        spell_it = QPushButton("🇮🇹 IT")
        spell_en = QPushButton("🇬🇧 EN")
        for button in (spell_it, spell_en):
            button.setFixedHeight(28)
        self._spell_buttons = {"it": spell_it, "en": spell_en}
        spell_it.clicked.connect(lambda: self.set_spell_language("it"))
        spell_en.clicked.connect(lambda: self.set_spell_language("en"))
        self._update_spell_style()

        self._duration = QLabel("00:00")
        self._duration.setToolTip("Overall length of dubbed scenes")
        self._duration.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        self._duration.setStyleSheet("color:#E6E1E5; font-size:14px; font-weight:bold;")

        self._toolbar = [
            paste, upload, load, self._save_btn, self._all_btn, self._redub_btn,
            self._redub_one_btn, self._play_btn, export_text, export, export_audio,
            find, spell_it, spell_en,
        ]
        bar.addWidget(paste)
        bar.addWidget(upload)
        bar.addWidget(load)
        bar.addWidget(self._save_btn)
        bar.addWidget(self._all_btn)
        bar.addWidget(self._redub_btn)
        bar.addWidget(self._redub_one_btn)
        bar.addWidget(self._play_btn)
        bar.addWidget(QLabel("Voice:"))
        bar.addWidget(self._voice)
        bar.addWidget(export_text)
        bar.addWidget(export)
        bar.addWidget(export_audio)
        bar.addWidget(find)
        bar.addWidget(spell_it)
        bar.addWidget(spell_en)
        bar.addStretch(1)
        bar.addWidget(self._duration)
        root.addLayout(bar)

        self._find_panel = QWidget()
        self._find_panel.setVisible(False)
        find_row = QHBoxLayout(self._find_panel)
        find_row.setContentsMargins(0, 2, 0, 2)
        find_row.setSpacing(4)
        self._find_input = QLineEdit()
        self._find_input.setPlaceholderText("Find…")
        self._find_input.setFixedHeight(26)
        self._find_input.returnPressed.connect(self.find_next)
        self._find_input.textChanged.connect(lambda: setattr(self, "_find_cursor", None))
        self._replace_input = QLineEdit()
        self._replace_input.setPlaceholderText("Replace with…")
        self._replace_input.setFixedHeight(26)
        self._find_case = QCheckBox("Match case")
        self._find_word = QCheckBox("Whole word")
        previous = QPushButton("▲ Prev")
        previous.setFixedHeight(26)
        previous.clicked.connect(self.find_prev)
        nxt = QPushButton("▼ Next")
        nxt.setFixedHeight(26)
        nxt.clicked.connect(self.find_next)
        replace_one = QPushButton("Replace")
        replace_one.setFixedHeight(26)
        replace_one.clicked.connect(self.replace_one)
        replace_all = QPushButton("Replace All")
        replace_all.setFixedHeight(26)
        replace_all.clicked.connect(self.replace_all)
        close_find = QPushButton("X")
        close_find.setFixedSize(26, 26)
        close_find.setToolTip("Close find/replace panel")
        close_find.setStyleSheet("QPushButton { color: #E6E1E5; font-weight: bold; }")
        close_find.clicked.connect(self._close_find)
        self._find_status = QLabel("")
        self._find_status.setStyleSheet("color:#8E8B90; font-size:13px;")
        find_row.addWidget(QLabel("Find:"))
        find_row.addWidget(self._find_input, 2)
        find_row.addWidget(QLabel("Replace:"))
        find_row.addWidget(self._replace_input, 2)
        find_row.addWidget(self._find_case)
        find_row.addWidget(self._find_word)
        find_row.addWidget(previous)
        find_row.addWidget(nxt)
        find_row.addWidget(replace_one)
        find_row.addWidget(replace_all)
        find_row.addWidget(self._find_status, 1)
        find_row.addWidget(close_find)
        root.addWidget(self._find_panel)

        find_shortcut = QShortcut(QKeySequence("Ctrl+F"), self)
        find_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        find_shortcut.activated.connect(self._open_find)
        bookmark_shortcut = QShortcut(QKeySequence("Ctrl+B"), self)
        bookmark_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        bookmark_shortcut.activated.connect(self.goto_next_bookmark)
        redub_shortcut = QShortcut(QKeySequence("Ctrl+D"), self)
        redub_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        redub_shortcut.activated.connect(self.redub_selected)
        reset_size_shortcut = QShortcut(QKeySequence("Ctrl+A"), self)
        reset_size_shortcut.setContext(Qt.ShortcutContext.WidgetWithChildrenShortcut)
        reset_size_shortcut.activated.connect(self._on_reset_text_size_shortcut)

        self._progress = QProgressBar()
        self._progress.setRange(0, 100)
        self._progress.setFixedHeight(6)
        self._progress.setTextVisible(False)
        self._progress.setStyleSheet(
            "QProgressBar { background:#0F0D13; border:none; }"
            "QProgressBar::chunk { background:#4CAF50; }"
        )
        self._progress.setVisible(False)
        root.addWidget(self._progress)

        side = QWidget()
        side.setObjectName("chapterSide")
        side.setMinimumWidth(200)
        side.setMaximumWidth(320)
        side_layout = QVBoxLayout(side)
        side_layout.setContentsMargins(8, 8, 8, 8)
        side_layout.setSpacing(6)
        side_head = QHBoxLayout()
        chapters_label = QLabel("Chapters")
        chapters_label.setStyleSheet(
            "color:#E6E1E5; font-size:16px; font-weight:bold; background:transparent; border:none;"
        )
        self._add_chapter_btn = QPushButton("+")
        self._add_chapter_btn.setObjectName("addChapterButton")
        self._add_chapter_btn.setFixedSize(28, 28)
        self._add_chapter_btn.setToolTip(
            "New empty chapter. The paragraphs already in this chapter stay where they are."
        )
        self._add_chapter_btn.clicked.connect(self._prompt_new_chapter)
        self._toolbar.append(self._add_chapter_btn)
        side_head.addWidget(chapters_label)
        side_head.addStretch(1)
        side_head.addWidget(self._add_chapter_btn)
        side_layout.addLayout(side_head)
        self._chapter_list = QListWidget()
        self._chapter_list.setObjectName("chapterList")
        self._chapter_list.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._chapter_list.setStyleSheet(
            "QListWidget { background:#141218; color:#E6E1E5; border:none; font-size:14px; }"
            "QListWidget::item { border-radius:6px; }"
            "QListWidget::item:selected { background:#2A3140; }"
            "QListWidget::item:hover { background:#221F28; }"
        )
        self._chapter_list.currentRowChanged.connect(self._on_chapter_row)
        self._chapter_list.itemDoubleClicked.connect(self._rename_chapter_item)
        self._chapter_list.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        self._chapter_list.customContextMenuRequested.connect(self._chapter_menu)
        side_layout.addWidget(self._chapter_list, 1)
        side.setStyleSheet("QWidget#chapterSide { background:#141218; }")

        right = QWidget()
        right_layout = QVBoxLayout(right)
        right_layout.setContentsMargins(8, 4, 4, 0)
        right_layout.setSpacing(2)
        self._chapter_title = QLabel("")
        self._chapter_title.setStyleSheet(
            "color:#E6E1E5; font-size:16px; font-weight:bold; background:transparent; border:none;"
        )
        self._chapter_hint = QLabel(
            "Blue: not dubbed.    Green: up to date.    Orange: the text changed."
        )
        self._chapter_hint.setStyleSheet(
            "color:#8E8B90; font-size:12px; background:transparent; border:none;"
        )
        self._chapter_empty = QLabel("This chapter has no paragraphs yet.")
        self._chapter_empty.setStyleSheet(
            "color:#8E8B90; font-size:13px; background:transparent; border:none;"
        )
        self._chapter_empty.setVisible(False)
        right_layout.addWidget(self._chapter_title)
        right_layout.addWidget(self._chapter_hint)
        right_layout.addWidget(self._chapter_empty)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._cards_widget = QWidget()
        self._cards_layout = QVBoxLayout(self._cards_widget)
        self._cards_layout.setSpacing(10)
        self._cards_layout.addStretch(1)
        scroll.setWidget(self._cards_widget)
        self._scroll = scroll
        right_layout.addWidget(scroll, 1)

        splitter = QSplitter()
        splitter.setChildrenCollapsible(False)
        splitter.addWidget(side)
        splitter.addWidget(right)
        splitter.setStretchFactor(0, 0)
        splitter.setStretchFactor(1, 1)
        splitter.setSizes([220, 860])
        root.addWidget(splitter, 1)
        # The source line used to give this list a height-for-width. Without it,
        # the scroll area shrinks the list to the viewport and every card to 0.
        self._update_dub_btn()
        self._update_save_btn()

    def project(self) -> str:
        return str(getattr(self.host, "_project", "") or "").strip()

    def _output(self, name: str) -> str:
        project = self.project()
        return os.path.join(project, "output", name) if project else ""

    def _audio_path(self, scene_id: int) -> str:
        project = self.project()
        if not project:
            return ""
        return os.path.join(project, "output", "audio", f"scene_{int(scene_id):03d}.mp3")

    def voice_language(self) -> str:
        return normalize_language(str(self._voice.currentData() or "Italian"))

    def sync_language(self, language: str) -> None:
        """Follow the episode language without marking audio stale."""
        target = normalize_language(language)
        index = self._voice.findData(target)
        if index < 0 or self._voice.currentIndex() == index:
            return
        self._voice.blockSignals(True)
        self._voice.setCurrentIndex(index)
        self._voice.blockSignals(False)

    def set_busy(self, busy: bool) -> None:
        self._synthesis_busy = bool(busy)
        for button in self._toolbar:
            button.setEnabled(not busy)
        self._voice.setEnabled(not busy)
        guidance = getattr(self.host, "_vox_guidance", None)
        steps = getattr(self.host, "_vox_steps", None)
        if guidance is not None:
            guidance.setEnabled(not busy)
        if steps is not None:
            steps.setEnabled(not busy)
        pause = getattr(self.host, "_vox_pause", None)
        polish = getattr(self.host, "_vox_polish", None)
        max_words = getattr(self.host, "_vox_max_words", None)
        if pause is not None:
            pause.setEnabled(not busy)
        if polish is not None:
            polish.setEnabled(not busy)
        if max_words is not None:
            max_words.setEnabled(not busy)
        for button in self._regen_buttons.values():
            button.setEnabled(not busy)
        for scene_id, button in self._merge_buttons.items():
            order = self._scene_order()
            button.setEnabled(
                not busy
                and scene_id in order
                and order.index(scene_id) < len(order) - 1
            )
        for tools in self._tool_rows.values():
            for button in tools.findChildren(QPushButton):
                if button.text() in {"Add", "Delete"}:
                    button.setEnabled(not busy)
        for button in self._undo_merge_buttons.values():
            button.setEnabled(not busy and bool(self._merge_undos))
        self._sync_paragraph_move_buttons()
        if not busy:
            self._update_dub_btn()
            self._update_save_btn()

    def reset_chapter_text_size(self) -> None:
        """Reset every paragraph in the current chapter to the default 17px."""
        if not self._chapters:
            return
        chapter = self._chapters[max(0, min(self._chapter_index, len(self._chapters) - 1))]
        for scene_id in chapter.get("scene_ids") or []:
            slider = self._size_sliders.get(scene_id)
            if slider is not None:
                slider.setValue(17)
        title = str(chapter.get("title") or "this chapter")
        self._status.setText(f"Text size reset to 17px for {title}.")

    def _on_reset_text_size_shortcut(self) -> None:
        if self._find_input.hasFocus():
            self._find_input.selectAll()
            return
        if self._replace_input.hasFocus():
            self._replace_input.selectAll()
            return
        self.reset_chapter_text_size()

    def note_project_changed(self) -> None:
        self._loaded_for = ""
        self._merge_undos = []
        self._clear_cards()
        self._status.setText(
            "Paste or upload the narration. A blank line starts a paragraph. "
            "Split the paragraphs into chapters on the left."
        )
        self._update_dub_btn()
        self._update_save_btn()
        tabs = getattr(self.host, "inner_tabs", None)
        if tabs is not None and tabs.tabText(tabs.currentIndex()) == "Dubbing":
            self.ensure_loaded()
            self.warm_voice()

    def ensure_loaded(self) -> None:
        project = self.project()
        if not project or self._loaded_for == os.path.abspath(project):
            return
        scenes_path = self._output("scenes.yaml")
        if not scenes_path or not os.path.isfile(scenes_path):
            return
        self._populate_from_disk()

    def load_from_scenes(self) -> None:
        self._merge_undos = []
        scenes_path = self._output("scenes.yaml")
        if not scenes_path or not os.path.isfile(scenes_path):
            QMessageBox.warning(
                self, "No scenes",
                "Paste or upload the narration first.",
            )
            return
        scenes = (yaml.safe_load(Path(scenes_path).read_text(encoding="utf-8")) or {}).get("scenes", [])
        existing = self._read_dubbing()
        self._populate(scenes, existing, from_disk=False)

    def _populate_from_disk(self) -> None:
        scenes_path = self._output("scenes.yaml")
        if not scenes_path or not os.path.isfile(scenes_path):
            self._update_save_btn()
            self._update_dub_btn()
            return
        scenes = (yaml.safe_load(Path(scenes_path).read_text(encoding="utf-8")) or {}).get("scenes", [])
        self._populate(scenes, self._read_dubbing(), from_disk=True)

    def _read_dubbing(self) -> dict:
        path = self._output("dubbing.yaml")
        if not path or not os.path.isfile(path):
            return {}
        loaded = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        return loaded if isinstance(loaded, dict) else {}

    def _clear_cards(self) -> None:
        while self._cards_layout.count() > 1:
            item = self._cards_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self._editors = {}
        self._cards = {}
        self._preview_buttons = {}
        self._dirty = {}
        self._highlighters = {}
        self._speed_labels = {}
        self._duration_labels = {}
        self._image_labels = {}
        self._tool_rows = {}
        self._rates = {}
        self._bookmarks = {}
        self._spoken = {}
        self._spoken_voice = {}
        self._seeds = {}
        self._regen_buttons = {}
        self._merge_buttons = {}
        self._undo_merge_buttons = {}
        self._up_buttons = {}
        self._down_buttons = {}
        self._size_sliders = {}
        self._sent_text = {}
        self._has_record = {}
        self._baseline = {}
        self._chapters = []
        self._chapter_index = 0
        self._chapter_marks = []
        self._selected_sid = None
        self._refresh_chapter_list()
        self._chapter_title.setText("")
        self._chapter_empty.setVisible(False)
        self._cards_widget.setMinimumHeight(0)

    def _invalidate_layout(self, layout) -> None:
        """Drop cached row heights, including nested rows.

        Showing the tool row does not clear the cached height of the column
        inside the card. That cache still describes the text alone.
        """
        layout.invalidate()
        for index in range(layout.count()):
            nested = layout.itemAt(index).layout()
            if nested is not None:
                self._invalidate_layout(nested)

    def _apply_box_height(self, widget, layout) -> None:
        """Size the widget to its rows, then place those rows in the new height.

        A card can stay at the height it had before the tool row was shown.
        The row is then placed on top of the last line.
        """
        self._invalidate_layout(layout)
        hint = max(0, layout.sizeHint().height())
        if widget.minimumHeight() != hint:
            widget.setMinimumHeight(hint)
        if hint > 0 and widget.height() < hint:
            widget.resize(max(widget.width(), 1), hint)
        rect = widget.contentsRect()
        if rect.height() < hint:
            rect.setHeight(hint)
        if layout.geometry() != rect:
            layout.setGeometry(rect)

    def _fit_cards(self) -> None:
        """Keep every card at its own height inside the scroll area."""
        for card in self._cards.values():
            card_layout = card.layout()
            if card_layout is None or card.isHidden():
                continue
            self._apply_box_height(card, card_layout)
        self._apply_box_height(self._cards_widget, self._cards_layout)

    def _populate(
        self,
        scenes: list,
        existing: dict = None,
        from_disk: bool = False,
        reset_chapters: bool = False,
        focus_chapter: int = None,
    ) -> None:
        existing = existing or {}
        self._clear_cards()
        bookmark_path = self._output("dubbing_bookmark.yaml")
        if bookmark_path and os.path.isfile(bookmark_path):
            try:
                data = yaml.safe_load(Path(bookmark_path).read_text(encoding="utf-8")) or {}
                if data.get("bookmarked_scene"):
                    self._bookmarks[int(data["bookmarked_scene"])] = True
            except Exception:
                pass

        for scene in scenes or []:
            if not isinstance(scene, dict) or "id" not in scene:
                continue
            try:
                scene_id = int(scene["id"])
            except (TypeError, ValueError):
                continue
            self._add_card(scene_id, str(scene.get("text") or ""), _yaml_entry(existing, scene_id))

        project = self.project()
        self._loaded_for = os.path.abspath(project) if project else ""
        self._status.setText(f"{len(self._editors)} scene(s) loaded.")
        self._update_total_duration()
        self._update_image_badges()
        self._has_unsaved = not from_disk
        self._install_chapters(
            sorted(self._editors), reset=reset_chapters, focus=focus_chapter,
        )
        visible = []
        if self._chapters:
            visible = [
                scene_id for scene_id in self._chapters[self._chapter_index]["scene_ids"]
                if scene_id in self._editors
            ]
        if visible:
            self._select_scene(visible[0])
        elif self._editors:
            self._select_scene(min(self._editors))
        self._update_save_btn()
        self._update_dub_btn()
        self._fit_cards()
        QTimer.singleShot(0, self._fit_cards)

    def _add_card(self, scene_id: int, original: str, entry: dict) -> None:
        dubbed = entry.get("dubbed")
        if not isinstance(dubbed, str) or not dubbed:
            dubbed = original
        rate = entry.get("rate_pct")
        if rate is not None:
            try:
                self._rates[scene_id] = int(rate)
            except (TypeError, ValueError):
                pass

        spoken = entry.get("spoken")
        if isinstance(spoken, str):
            self._spoken[scene_id] = spoken
        voice = str(entry.get("spoken_voice") or "").strip()
        if voice:
            self._spoken_voice[scene_id] = voice
        seed = entry.get("seed")
        if seed is not None:
            try:
                self._seeds[scene_id] = int(seed)
            except (TypeError, ValueError):
                pass
        self._has_record[scene_id] = bool(entry)

        card = QWidget()
        card.setObjectName("dubCard")
        row = QHBoxLayout(card)
        row.setContentsMargins(2, 2, 8, 2)
        row.setSpacing(10)

        column = QVBoxLayout()
        column.setSpacing(2)
        tools = QWidget()
        header = QHBoxLayout(tools)
        header.setContentsMargins(0, 0, 0, 0)
        title = QLabel(f"{scene_id:03d}")
        title.setStyleSheet("color:#96BDE2; font-weight:bold; font-size:13px; background:transparent; border:none;")
        chars = QLabel(f"{len(dubbed)} chars")
        chars.setStyleSheet("color:#8E8B90; font-size:12px; background:transparent; border:none;")
        chars.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)
        speed = QLabel(speed_badge_text(self._rates.get(scene_id), os.path.isfile(self._audio_path(scene_id))))
        speed.setToolTip("Speech speed used to dub this scene")
        speed.setStyleSheet(
            "color:#C9A6E6; font-size:12px; font-weight:bold; background:#2A2438; "
            "border:1px solid #46365A; border-radius:8px; padding:1px 6px;"
        )
        duration = QLabel(self._duration_text(scene_id))
        duration.setToolTip("Length of this scene's dubbed audio")
        duration.setStyleSheet(
            "color:#9FD6B8; font-size:12px; font-weight:bold; background:#1E3A2C; "
            "border:1px solid #2F5B41; border-radius:8px; padding:1px 6px;"
        )
        images = QLabel()
        images.setStyleSheet(
            "color:#F3C98B; font-size:14px; font-weight:bold; background:#3A2D1E; "
            "border:1px solid #6B5130; border-radius:8px; padding:1px 6px;"
        )
        size_slider = QSlider(Qt.Orientation.Horizontal)
        size_slider.setRange(8, 36)
        size_slider.setValue(17)
        size_slider.setFixedWidth(90)
        size_slider.setToolTip("Adjust translated text size for this scene")
        size_title = QLabel("Text size:")
        size_title.setCursor(Qt.CursorShape.PointingHandCursor)
        size_title.setToolTip(
            "Click to reset this paragraph to 17px. Ctrl+A resets every paragraph in this chapter."
        )
        self._size_sliders[scene_id] = size_slider
        size_label = QLabel("17px")
        size_label.setFixedWidth(44)
        size_label.setStyleSheet("color:#8E8B90; font-size:12px; background:transparent; border:none;")
        preview = QPushButton()
        preview.setFixedSize(28, 28)
        preview.setIconSize(QSize(27, 24))
        preview.setToolTip("Play this paragraph")
        preview.clicked.connect(
            lambda _checked=False, sid=scene_id: (self._select_scene(sid), self.preview_segment(sid))
        )
        regenerate = QPushButton("Regenerate")
        regenerate.setFixedHeight(28)
        regenerate.setToolTip("Pick a new seed and speak only this paragraph again.")
        regenerate.clicked.connect(
            lambda _checked=False, sid=scene_id: self.regenerate_paragraph(sid)
        )
        self._regen_buttons[scene_id] = regenerate
        deepl = QPushButton("DeepL")
        deepl.setFixedHeight(28)
        deepl.setToolTip("Select this translation and send Ctrl+C twice to DeepL")
        bookmark = QPushButton("🔖")
        bookmark.setFixedSize(28, 28)
        bookmark.setCheckable(True)
        bookmark.setChecked(bool(self._bookmarks.get(scene_id, False)))
        bookmark.setToolTip("Toggle bookmark (Ctrl+B cycles through bookmarks)")
        self._apply_bookmark_style(bookmark, bookmark.isChecked())
        bookmark.toggled.connect(
            lambda checked, sid=scene_id, button=bookmark: self._toggle_bookmark(sid, checked, button)
        )
        header.addWidget(title)
        header.addWidget(chars)
        header.addWidget(speed)
        header.addWidget(duration)
        header.addWidget(images)
        header.addWidget(size_title)
        header.addWidget(size_slider)
        header.addWidget(size_label)
        header.addStretch(1)
        header.addWidget(deepl)
        header.addWidget(bookmark)
        add_paragraph = QPushButton("Add")
        add_paragraph.setFixedHeight(28)
        add_paragraph.setToolTip("Add an empty paragraph after this one")
        add_paragraph.clicked.connect(
            lambda _checked=False, sid=scene_id: self.add_paragraph_after(sid)
        )
        delete_paragraph = QPushButton("Delete")
        delete_paragraph.setFixedHeight(28)
        delete_paragraph.setToolTip("Delete this paragraph and its text")
        delete_paragraph.clicked.connect(
            lambda _checked=False, sid=scene_id: self.delete_paragraph(sid)
        )
        merge_paragraph = QPushButton("Merge")
        merge_paragraph.setFixedHeight(28)
        merge_paragraph.setToolTip("Merge this paragraph with the following one")
        merge_paragraph.clicked.connect(
            lambda _checked=False, sid=scene_id: self.merge_paragraph_with_next(sid)
        )
        self._merge_buttons[scene_id] = merge_paragraph
        undo_merge = QPushButton("Undo merge")
        undo_merge.setFixedHeight(28)
        undo_merge.setToolTip("Put back the two paragraphs from the last merge")
        undo_merge.clicked.connect(self.undo_merge)
        undo_merge.setEnabled(bool(self._merge_undos) and not self._synthesis_busy)
        self._undo_merge_buttons[scene_id] = undo_merge
        arrow_style = (
            "QPushButton { background-color:#1D1B20; color:#E6E1E5; "
            "border:1px solid #211F26; border-radius:2px; padding:0; "
            "min-width:36px; min-height:36px; font-size:22px; font-weight:bold; }"
            "QPushButton:hover { background-color:#2A282F; }"
            "QPushButton:pressed { background-color:#211F26; }"
            "QPushButton:disabled { color:#8E8B90; border-color:#211F26; }"
        )
        move_up = QPushButton("↑")
        move_up.setFixedSize(36, 36)
        move_up.setStyleSheet(arrow_style)
        move_up.setToolTip("Move this paragraph up")
        move_up.clicked.connect(
            lambda _checked=False, sid=scene_id: self.move_paragraph(sid, -1)
        )
        move_down = QPushButton("↓")
        move_down.setFixedSize(36, 36)
        move_down.setStyleSheet(arrow_style)
        move_down.setToolTip("Move this paragraph down")
        move_down.clicked.connect(
            lambda _checked=False, sid=scene_id: self.move_paragraph(sid, 1)
        )
        self._up_buttons[scene_id] = move_up
        self._down_buttons[scene_id] = move_down
        header.addWidget(add_paragraph)
        header.addWidget(delete_paragraph)
        header.addWidget(merge_paragraph)
        header.addWidget(move_up)
        header.addWidget(move_down)
        header.addWidget(undo_merge)

        editor = QPlainTextEdit()
        editor.setPlainText(dubbed)
        editor.setPlaceholderText("Spoken line…")
        editor.setMinimumHeight(48)
        self._baseline[scene_id] = editor.toPlainText().strip()
        editor.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        editor.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
        editor.setCursorWidth(2)

        def _resize(edit=editor):
            last = edit.document().lastBlock()
            # Content coordinates, so a scrolled view still counts every line.
            rect = edit.blockBoundingGeometry(last).translated(edit.contentOffset())
            # The last block ends above the document margin. Leave that margin
            # in the editor, or the last line sits a couple of pixels too low.
            document_height = math.ceil(
                rect.bottom() - edit.contentOffset().y() + edit.document().documentMargin()
            )
            margins = edit.contentsMargins()
            chrome = margins.top() + margins.bottom() + edit.frameWidth() * 2 + 12
            target = max(48, document_height + chrome)
            if edit.height() != target:
                edit.setFixedHeight(target)
            bar = edit.verticalScrollBar()
            if bar.value() != 0:
                bar.setValue(0)
            self._fit_cards()

        def _on_resize(event, edit=editor, resize=_resize):
            QPlainTextEdit.resizeEvent(edit, event)
            QTimer.singleShot(0, lambda: resize(edit))

        def _apply_size(size: int, edit=editor, label=size_label, resize=_resize):
            label.setText(f"{size}px")
            edit.setStyleSheet(
                "QPlainTextEdit { background:transparent; color:#E8EEF6; "
                "border:none; padding:0; "
                f"font-family:'Segoe UI',sans-serif; font-size:{int(size)}px; }}"
            )
            resize(edit)

        _apply_size(size_slider.value())
        size_slider.valueChanged.connect(_apply_size)
        size_title.mousePressEvent = (
            lambda event, slider=size_slider: slider.setValue(17)
            if event.button() == Qt.MouseButton.LeftButton else None
        )
        editor.document().documentLayout().documentSizeChanged.connect(
            lambda _size, edit=editor, resize=_resize: resize(edit)
        )
        editor.resizeEvent = _on_resize

        def _on_text(sid=scene_id, label=chars, edit=editor, resize=_resize):
            label.setText(f"{len(edit.toPlainText())} chars")
            resize(edit)
            reference = self._spoken[sid] if sid in self._spoken else self._baseline.get(sid, "")
            self._dirty[sid] = edit.toPlainText().strip() != str(reference).strip()
            self._has_unsaved = True
            self._apply_card_state(sid)
            self._update_save_btn()
            self._update_dub_btn()
            self._recover_stopped_playback()

        def _on_focus(event, sid=scene_id, edit=editor):
            self._select_scene(sid)
            QPlainTextEdit.focusInEvent(edit, event)

        def _on_blur(event, edit=editor):
            QPlainTextEdit.focusOutEvent(edit, event)
            self._save_after_edit()
            self._recover_stopped_playback()

        def _on_key(event, sid=scene_id, edit=editor):
            mods = event.modifiers() & ~Qt.KeyboardModifier.KeypadModifier
            if (
                event.key() in (Qt.Key.Key_Return, Qt.Key.Key_Enter)
                and mods == Qt.KeyboardModifier.ControlModifier
            ):
                self.split_paragraph_at_cursor(sid)
                return
            if event.key() == Qt.Key.Key_A and mods == Qt.KeyboardModifier.ControlModifier:
                self.reset_chapter_text_size()
                return
            QPlainTextEdit.keyPressEvent(edit, event)

        editor.textChanged.connect(_on_text)
        editor.focusInEvent = _on_focus
        editor.focusOutEvent = _on_blur
        editor.keyPressEvent = _on_key
        editor.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
        editor.customContextMenuRequested.connect(
            lambda pos, edit=editor: self._context_menu(edit, pos)
        )
        deepl.clicked.connect(lambda _checked=False, edit=editor: self._send_to_deepl(edit))
        column.addWidget(editor)
        column.addWidget(tools)
        self._tool_rows[scene_id] = tools
        marks = QWidget()
        marks_layout = QVBoxLayout(marks)
        marks_layout.setSpacing(4)
        marks_layout.setContentsMargins(0, 0, 0, 0)
        marks_layout.addWidget(preview, 0, Qt.AlignmentFlag.AlignHCenter)
        marks_layout.addWidget(regenerate)
        row.addWidget(marks, 0, Qt.AlignmentFlag.AlignTop)
        row.addLayout(column, 1)

        for widget in [card, *card.findChildren(QWidget)]:
            if widget is preview or widget is regenerate:
                continue
            widget.setProperty("dubSceneId", scene_id)
            widget.installEventFilter(self)

        self._editors[scene_id] = editor
        self._cards[scene_id] = card
        self._preview_buttons[scene_id] = preview
        self._speed_labels[scene_id] = speed
        self._duration_labels[scene_id] = duration
        self._image_labels[scene_id] = images
        tools.setVisible(False)
        if self._spell_lang != "off":
            editor.blockSignals(True)
            self._highlighters[scene_id] = _SpellHighlighter(editor.document(), language=self._spell_lang)
            editor.blockSignals(False)
        self._dirty[scene_id] = False
        self._cards_layout.insertWidget(self._cards_layout.count() - 1, card)
        self._apply_card_state(scene_id)
        if self._state(scene_id) == "to_redub":
            self._dirty[scene_id] = True

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.MouseButtonPress:
            scene_id = watched.property("dubSceneId")
            if scene_id is not None and event.button() == Qt.MouseButton.LeftButton:
                self._select_scene(int(scene_id))
        return super().eventFilter(watched, event)

    def _select_scene(self, scene_id: int) -> None:
        previous = self._selected_sid
        self._selected_sid = scene_id
        if previous in self._cards:
            self._apply_card_state(previous)
        if scene_id in self._cards:
            self._apply_card_state(scene_id)
        title = self._chapters[self._chapter_index]["title"] if self._chapters else "Paragraph"
        self._status.setText(f"{title} · { _STATUS_TIP[self._state(scene_id)] }.")
        # The tool row appears under the selected paragraph. Grow the card
        # so that row does not cover the last line of the text.
        self._fit_cards()
        self._update_dub_btn()

    def _state(self, scene_id: int) -> str:
        editor = self._editors.get(scene_id)
        text = editor.toPlainText() if editor is not None else ""
        voice = self._spoken_voice.get(scene_id)
        return paragraph_dub_state(
            has_audio=os.path.isfile(self._audio_path(scene_id)),
            text=text,
            spoken=self._spoken.get(scene_id),
            has_record=bool(self._has_record.get(scene_id, False)),
            voice_ok=not voice or voice == self.voice_language(),
            edited=bool(self._dirty.get(scene_id, False)),
        )

    def _apply_card_state(self, scene_id: int) -> None:
        state = self._state(scene_id)
        card = self._cards.get(scene_id)
        button = self._preview_buttons.get(scene_id)
        if card is None or button is None:
            return
        fill = "#1C2430" if scene_id == self._selected_sid else "transparent"
        card.setStyleSheet(
            f"QWidget#dubCard {{ background:{fill}; border:none; border-radius:6px; }}"
        )
        color = _STATUS_FILL[state]
        button.setProperty("statusFill", color)
        button.setText("")
        button.setIcon(QIcon(_preview_pixmap(color)))
        button.setIconSize(QSize(27, 24))
        if state == "dubbed":
            action = "Click to play the saved audio."
        elif state == "to_redub":
            action = "Click to dub this paragraph again and play it."
        else:
            action = "Click to dub this paragraph and play it."
        button.setToolTip(f"{_STATUS_TIP[state]}. {action}")
        button.setStyleSheet(
            f"QPushButton {{ background:transparent; color:{color}; border:none; "
            "min-width:28px; max-width:28px; min-height:28px; max-height:28px; padding:0; }"
            "QPushButton:hover { border:1px solid #FFFFFF; }"
        )
        tools = self._tool_rows.get(scene_id)
        if tools is not None:
            tools.setVisible(scene_id == self._selected_sid)
        merge = self._merge_buttons.get(scene_id)
        if merge is not None:
            order = self._scene_order()
            merge.setEnabled(
                scene_id in order
                and order.index(scene_id) < len(order) - 1
                and not self._synthesis_busy
            )
        undo_merge = self._undo_merge_buttons.get(scene_id)
        if undo_merge is not None:
            undo_merge.setEnabled(bool(self._merge_undos) and not self._synthesis_busy)
        self._sync_paragraph_move_buttons(scene_id)
        self._update_chapter_marks()

    def _chapters_path(self) -> str:
        return self._output("chapters.yaml")

    def _install_chapters(self, scene_ids: list, reset: bool = False, focus: int = None) -> None:
        stored = None
        path = self._chapters_path()
        if not reset and path and os.path.isfile(path):
            try:
                loaded = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
            except Exception:
                loaded = {}
            if isinstance(loaded, dict):
                stored = loaded.get("chapters")
        self._chapters = assign_chapters(scene_ids, None if reset else stored)
        if focus is None:
            self._chapter_index = 0
        else:
            self._chapter_index = max(0, min(int(focus), len(self._chapters) - 1))
        self._save_chapters()
        self._refresh_chapter_list()
        self._show_chapter(self._chapter_index)

    def _save_chapters(self) -> None:
        path = self._chapters_path()
        if not path:
            return
        payload = {
            "chapters": [
                {"title": chapter["title"], "scene_ids": list(chapter["scene_ids"])}
                for chapter in self._chapters
            ]
        }
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            Path(path).write_text(
                yaml.safe_dump(payload, allow_unicode=True, sort_keys=False),
                encoding="utf-8",
            )
        except OSError:
            return

    def _refresh_chapter_list(self) -> None:
        if not hasattr(self, "_chapter_list"):
            return
        self._refreshing_chapters = True
        self._chapter_list.blockSignals(True)
        self._chapter_list.clear()
        self._chapter_marks = []
        for index, chapter in enumerate(self._chapters):
            item = QListWidgetItem(chapter["title"])
            item.setData(Qt.ItemDataRole.UserRole, index)
            item.setSizeHint(QSize(180, 36))
            self._chapter_list.addItem(item)
            row, mark = self._chapter_row(chapter)
            self._chapter_list.setItemWidget(item, row)
            self._chapter_marks.append(mark)
        if self._chapters:
            row = max(0, min(self._chapter_index, len(self._chapters) - 1))
            self._chapter_list.setCurrentRow(row)
        self._chapter_list.blockSignals(False)
        self._refreshing_chapters = False

    def _chapter_row(self, chapter: dict) -> tuple:
        row = QWidget()
        row.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        layout = QHBoxLayout(row)
        layout.setContentsMargins(8, 4, 8, 4)
        layout.setSpacing(8)
        mark = QLabel("●")
        mark.setFixedWidth(18)
        mark.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        title = QLabel(chapter["title"])
        title.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents, True)
        title.setStyleSheet(
            "color:#E6E1E5; background:transparent; border:none; font-size:14px;"
        )
        layout.addWidget(mark)
        layout.addWidget(title, 1)
        states = [
            self._state(scene_id)
            for scene_id in chapter["scene_ids"]
            if scene_id in self._editors
        ]
        symbol, color = chapter_mark(states)
        mark.setText(symbol)
        mark.setStyleSheet(
            f"color:{color}; background:transparent; border:none; font-size:14px;"
        )
        return row, mark

    def _update_chapter_marks(self) -> None:
        if len(self._chapter_marks) != len(self._chapters):
            return
        for index, chapter in enumerate(self._chapters):
            mark = self._chapter_marks[index]
            if mark is None:
                continue
            states = [
                self._state(scene_id)
                for scene_id in chapter["scene_ids"]
                if scene_id in self._editors
            ]
            symbol, color = chapter_mark(states)
            mark.setText(symbol)
            mark.setStyleSheet(
                f"color:{color}; background:transparent; border:none; font-size:14px;"
            )

    def _on_chapter_row(self, row: int) -> None:
        if self._refreshing_chapters or row < 0:
            return
        self._show_chapter(row)

    def _show_chapter(self, index: int) -> None:
        if not self._chapters:
            self._chapter_title.setText("")
            self._chapter_empty.setVisible(False)
            return
        index = max(0, min(index, len(self._chapters) - 1))
        self._chapter_index = index
        visible = [
            scene_id for scene_id in self._chapters[index]["scene_ids"]
            if scene_id in self._cards
        ]
        visible_set = set(visible)
        for scene_id in list(self._cards):
            self._cards_layout.removeWidget(self._cards[scene_id])
        for scene_id in visible:
            card = self._cards[scene_id]
            card.setVisible(True)
            self._cards_layout.insertWidget(self._cards_layout.count() - 1, card)
        for scene_id, card in self._cards.items():
            if scene_id in visible_set:
                continue
            card.setVisible(False)
            self._cards_layout.insertWidget(self._cards_layout.count() - 1, card)
        self._chapter_title.setText(self._chapters[index]["title"])
        self._chapter_empty.setVisible(not visible)
        self._sync_paragraph_move_buttons()
        self._fit_cards()

    def _chapter_of(self, scene_id: int) -> tuple:
        if not self._chapters:
            self._chapters = [{"title": "Chapter 1", "scene_ids": [scene_id]}]
            return 0, 0
        for index, chapter in enumerate(self._chapters):
            try:
                return index, chapter["scene_ids"].index(scene_id)
            except ValueError:
                continue
        self._chapters[-1]["scene_ids"].append(scene_id)
        return len(self._chapters) - 1, len(self._chapters[-1]["scene_ids"]) - 1

    def _scene_order(self) -> list:
        ordered = []
        seen = set()
        for chapter in self._chapters:
            for scene_id in chapter["scene_ids"]:
                if scene_id in self._editors and scene_id not in seen:
                    ordered.append(scene_id)
                    seen.add(scene_id)
        for scene_id in sorted(self._editors):
            if scene_id not in seen:
                ordered.append(scene_id)
        return ordered

    def _reveal_scene(self, scene_id: int) -> None:
        for index, chapter in enumerate(self._chapters):
            if scene_id not in chapter["scene_ids"]:
                continue
            if index != self._chapter_index:
                self._chapter_index = index
                self._chapter_list.blockSignals(True)
                self._chapter_list.setCurrentRow(index)
                self._chapter_list.blockSignals(False)
                self._show_chapter(index)
            break
        card = self._cards.get(scene_id)
        if card is not None:
            self._scroll.ensureWidgetVisible(card, 0, 40)

    def _prompt_new_chapter(self) -> None:
        if not self._editors:
            self._status.setText("Paste or upload the narration before adding a chapter.")
            return
        suggested = f"Chapter {len(self._chapters) + 1}"
        title, accepted = QInputDialog.getText(
            self, "New chapter", "Chapter name:", text=suggested,
        )
        if not accepted:
            return
        title = title.strip()
        if not title:
            return
        self._add_empty_chapter(title)

    def _add_empty_chapter(self, title: str) -> None:
        """Insert an empty chapter after the current one. No paragraph moves."""
        title = str(title or "").strip() or f"Chapter {len(self._chapters) + 1}"
        if not self._chapters:
            self._chapters = [{"title": "Chapter 1", "scene_ids": []}]
        insert = min(self._chapter_index + 1, len(self._chapters))
        self._chapters.insert(insert, {"title": title, "scene_ids": []})
        self._chapter_index = insert
        self._save_chapters()
        self._refresh_chapter_list()
        self._show_chapter(self._chapter_index)
        self._status.setText(
            f"{title} is empty. Paste or upload narration to add its paragraphs."
        )

    def _split_chapter_at(self, scene_id: int | None, title: str | None = None) -> None:
        if not self._editors:
            return
        if title is None:
            suggested = f"Chapter {len(self._chapters) + 1}"
            title, accepted = QInputDialog.getText(
                self, "New chapter", "Chapter name:", text=suggested,
            )
            if not accepted:
                return
            title = title.strip()
            if not title:
                return
        else:
            title = title.strip() or f"Chapter {len(self._chapters) + 1}"
        if scene_id is None or scene_id not in self._editors:
            insert = min(self._chapter_index + 1, len(self._chapters))
            self._chapters.insert(insert, {"title": title, "scene_ids": []})
            self._chapter_index = insert
        else:
            index, position = self._chapter_of(scene_id)
            if position <= 0:
                self._chapters.insert(index + 1, {"title": title, "scene_ids": []})
                self._chapter_index = index + 1
            else:
                moving = self._chapters[index]["scene_ids"][position:]
                self._chapters[index]["scene_ids"] = self._chapters[index]["scene_ids"][:position]
                self._chapters.insert(index + 1, {"title": title, "scene_ids": moving})
                self._chapter_index = index + 1
        self._save_chapters()
        self._refresh_chapter_list()
        self._show_chapter(self._chapter_index)
        if not self._chapters[self._chapter_index]["scene_ids"]:
            title = self._chapters[self._chapter_index]["title"]
            self._status.setText(
                f"{title} is empty. Paste or upload narration to add its paragraphs."
            )

    def _rename_chapter_item(self, item) -> None:
        self._rename_chapter(self._chapter_list.row(item))

    def _rename_chapter(self, index: int) -> None:
        if index < 0 or index >= len(self._chapters):
            return
        current = self._chapters[index]["title"]
        title, accepted = QInputDialog.getText(
            self, "Rename chapter", "Chapter name:", text=current,
        )
        if not accepted:
            return
        title = title.strip()
        if not title or title == current:
            return
        self._chapters[index]["title"] = title
        self._save_chapters()
        self._refresh_chapter_list()
        self._show_chapter(index)

    def _chapter_menu(self, pos) -> None:
        item = self._chapter_list.itemAt(pos)
        if item is None:
            return
        index = self._chapter_list.row(item)
        menu = QMenu(self)
        rename = menu.addAction("Rename")
        delete = menu.addAction("Delete")
        delete.setEnabled(len(self._chapters) > 1)
        chosen = menu.exec(self._chapter_list.mapToGlobal(pos))
        if chosen == rename:
            self._rename_chapter(index)
        elif chosen == delete:
            self._delete_chapter(index)

    def _delete_chapter(self, index: int) -> None:
        if len(self._chapters) <= 1 or index < 0 or index >= len(self._chapters):
            return
        victim = self._chapters[index]
        if victim["scene_ids"]:
            answer = QMessageBox.question(
                self,
                "Delete chapter",
                f"Delete {victim['title']}? Its paragraphs move into the neighboring chapter.",
            )
            if answer != QMessageBox.StandardButton.Yes:
                return
        moving = list(victim["scene_ids"])
        del self._chapters[index]
        dest = index - 1 if index > 0 else 0
        self._chapters[dest]["scene_ids"].extend(moving)
        self._chapter_index = min(dest, len(self._chapters) - 1)
        self._save_chapters()
        self._refresh_chapter_list()
        self._show_chapter(self._chapter_index)

    def _move_scene(self, scene_id: int, target: int) -> None:
        source, position = self._chapter_of(scene_id)
        if source == target or target < 0 or target >= len(self._chapters):
            return
        self._chapters[source]["scene_ids"].pop(position)
        self._chapters[target]["scene_ids"].append(scene_id)
        self._chapter_index = target
        self._save_chapters()
        self._refresh_chapter_list()
        self._show_chapter(target)
        self._select_scene(scene_id)

    def _dubbing_status(self) -> str:
        if not self._editors:
            return "none"
        states = [self._state(scene_id) for scene_id in self._editors]
        if any(state == "not_dubbed" for state in states):
            return "all_stale"
        if any(state == "to_redub" for state in states):
            return "stale"
        return "complete"

    def _update_dub_btn(self) -> None:
        status = self._dubbing_status()
        background, hover = _BTN_COLORS.get(status, ("#c0392b", "#a93226"))
        enabled = status != "none" and not self._synthesis_busy
        self._all_btn.setEnabled(enabled)
        self._all_btn.setStyleSheet(_BTN_SS.format(bg=background, hv=hover))
        self._redub_btn.setEnabled(enabled)
        self._redub_one_btn.setEnabled(
            self._selected_sid in self._editors and not self._synthesis_busy
        )

    def _update_save_btn(self) -> None:
        if not self._editors:
            background, hover, enabled = "#555555", "#444444", False
        elif self._has_unsaved:
            background, hover, enabled = "#c0392b", "#a93226", True
        else:
            background, hover, enabled = "#27ae60", "#1e8449", True
        self._save_btn.setEnabled(enabled and not self._synthesis_busy)
        self._save_btn.setStyleSheet(_BTN_SS.format(bg=background, hv=hover))

    def _save_after_edit(self) -> None:
        if self._has_unsaved and self._editors and self.project():
            self.save(quiet=True)

    def _fresh_scene_id(self) -> int:
        highest = 0
        for scene_id in self._editors:
            highest = max(highest, int(scene_id))
        audio_dir = os.path.join(self.project(), "output", "audio") if self.project() else ""
        if audio_dir and os.path.isdir(audio_dir):
            for name in os.listdir(audio_dir):
                if not (name.startswith("scene_") and name.endswith(".mp3")):
                    continue
                try:
                    highest = max(highest, int(name[6:-4]))
                except ValueError:
                    continue
        for record in self._merge_undos:
            try:
                highest = max(highest, int(record.get("next_id")))
            except (TypeError, ValueError):
                continue
        return highest + 1

    def _apply_card_record(self, scene_id: int, entry: dict) -> None:
        entry = entry if isinstance(entry, dict) else {}
        rate = entry.get("rate_pct")
        if rate is None:
            self._rates.pop(scene_id, None)
        else:
            try:
                self._rates[scene_id] = int(rate)
            except (TypeError, ValueError):
                self._rates.pop(scene_id, None)
        spoken = entry.get("spoken")
        if isinstance(spoken, str):
            self._spoken[scene_id] = spoken
        else:
            self._spoken.pop(scene_id, None)
        voice = str(entry.get("spoken_voice") or "").strip()
        if voice:
            self._spoken_voice[scene_id] = voice
        else:
            self._spoken_voice.pop(scene_id, None)
        seed = entry.get("seed")
        if seed is None:
            self._seeds.pop(scene_id, None)
        else:
            try:
                self._seeds[scene_id] = int(seed)
            except (TypeError, ValueError):
                self._seeds.pop(scene_id, None)
        self._has_record[scene_id] = bool(entry)

    def _drop_paragraph_card(self, scene_id: int) -> None:
        card = self._cards.pop(scene_id, None)
        if card is not None:
            self._cards_layout.removeWidget(card)
            card.hide()
            card.deleteLater()
        for store in (
            self._editors,
            self._preview_buttons,
            self._dirty,
            self._highlighters,
            self._speed_labels,
            self._duration_labels,
            self._image_labels,
            self._tool_rows,
            self._rates,
            self._bookmarks,
            self._spoken,
            self._spoken_voice,
            self._seeds,
            self._regen_buttons,
            self._merge_buttons,
            self._undo_merge_buttons,
            self._up_buttons,
            self._down_buttons,
            self._size_sliders,
            self._has_record,
            self._baseline,
            self._sent_text,
        ):
            store.pop(scene_id, None)

    def _sync_paragraph_cards(self, scenes: list, snapshot: dict) -> None:
        wanted = []
        by_id = {}
        for scene in scenes or []:
            if not isinstance(scene, dict) or "id" not in scene:
                continue
            try:
                scene_id = int(scene["id"])
            except (TypeError, ValueError):
                continue
            wanted.append(scene_id)
            by_id[scene_id] = scene
        for scene_id in list(self._editors):
            if scene_id not in by_id:
                self._drop_paragraph_card(scene_id)
        for scene_id in wanted:
            scene = by_id[scene_id]
            text = str(scene.get("text") or "")
            entry = _yaml_entry(snapshot, scene_id)
            if scene_id not in self._editors:
                self._add_card(scene_id, text, entry)
                self._update_segment_badges(scene_id)
                continue
            editor = self._editors[scene_id]
            previous_text = editor.toPlainText()
            previous_spoken = self._spoken.get(scene_id)
            previous_voice = self._spoken_voice.get(scene_id)
            previous_record = bool(self._has_record.get(scene_id, False))
            previous_rate = self._rates.get(scene_id)
            self._apply_card_record(scene_id, entry)
            text_changed = previous_text != text
            if text_changed:
                editor.setPlainText(text)
            self._baseline[scene_id] = editor.toPlainText().strip()
            reference = (
                self._spoken[scene_id]
                if scene_id in self._spoken
                else self._baseline.get(scene_id, "")
            )
            self._dirty[scene_id] = editor.toPlainText().strip() != str(reference).strip()
            record_changed = (
                previous_spoken != self._spoken.get(scene_id)
                or previous_voice != self._spoken_voice.get(scene_id)
                or previous_record != bool(self._has_record.get(scene_id, False))
                or previous_rate != self._rates.get(scene_id)
            )
            if text_changed or record_changed:
                self._apply_card_state(scene_id)
                if self._state(scene_id) == "to_redub":
                    self._dirty[scene_id] = True
                self._update_segment_badges(scene_id)
            elif self._state(scene_id) == "to_redub":
                self._dirty[scene_id] = True
        order = self._scene_order()
        last_index = len(order) - 1
        for index, scene_id in enumerate(order):
            merge = self._merge_buttons.get(scene_id)
            if merge is not None:
                merge.setEnabled(index < last_index and not self._synthesis_busy)
        undo_on = bool(self._merge_undos) and not self._synthesis_busy
        for button in self._undo_merge_buttons.values():
            button.setEnabled(undo_on)
        self._sync_paragraph_move_buttons()
        self._update_chapter_marks()
        self._update_total_duration()
        self._has_unsaved = False
        self._update_save_btn()
        self._update_dub_btn()

    def _store_paragraphs(self, scenes: list) -> list:
        from sleepy.chapter import narration_path, scenes_path, store_scenes, write_text

        language = self.voice_language()
        project = self.project()
        if scenes:
            return store_scenes(project, language, scenes)
        write_text(narration_path(project, language), "")
        write_text(os.path.join(project, "input", "narration.txt"), "")
        Path(scenes_path(project)).write_text("scenes: []\n", encoding="utf-8")
        return []

    def _rewrite_paragraphs(
        self,
        chapters: list,
        scenes: list,
        removed: list,
        *,
        focus: int,
        select_id: int = None,
        snapshot: dict = None,
    ) -> None:
        language = self.voice_language()
        kept = [int(scene["id"]) for scene in scenes]
        if snapshot is None:
            snapshot = self._dubbing_snapshot(kept)
        else:
            snapshot = dict(snapshot)
        scenes = self._store_paragraphs(scenes)
        for scene in scenes:
            scene_id = int(scene["id"])
            row = snapshot.get(scene_id)
            if not isinstance(row, dict):
                continue
            if str(row.get("dubbed") or "").strip() != str(scene.get("text") or "").strip():
                snapshot.pop(scene_id, None)
        for scene_id in removed:
            path = self._audio_path(scene_id)
            if path and os.path.isfile(path):
                try:
                    os.remove(path)
                except OSError:
                    pass
        self._chapters = chapters
        self._chapter_index = max(0, min(int(focus), max(0, len(chapters) - 1)))
        self._save_chapters()
        narration = "\n\n".join(
            str(scene.get("text") or "").strip()
            for scene in scenes
            if str(scene.get("text") or "").strip()
        )
        self.host._scenes = scenes
        script = getattr(self.host, "_script", None)
        if script is not None and getattr(self.host, "_shown_language", "") == language:
            script.blockSignals(True)
            script.setPlainText(narration)
            script.blockSignals(False)
        if hasattr(self.host, "_update_counts"):
            self.host._update_counts()
        self._sync_paragraph_cards(scenes, snapshot)
        self._refresh_chapter_list()
        self._show_chapter(self._chapter_index)
        if self._editors:
            self.save(quiet=True)
        if select_id in self._editors:
            self._reveal_scene(int(select_id))
            self._select_scene(int(select_id))

    def add_paragraph_after(self, scene_id: int) -> None:
        if self._synthesis_busy or scene_id not in self._editors:
            return
        chapter_index, position = self._chapter_of(scene_id)
        new_id = self._fresh_scene_id()
        chapters = [
            {"title": chapter["title"], "scene_ids": list(chapter["scene_ids"])}
            for chapter in self._chapters
        ]
        chapters[chapter_index]["scene_ids"].insert(position + 1, new_id)
        scenes = self._current_scene_rows()
        insert_at = 0
        for index, row in enumerate(scenes):
            if int(row["id"]) == int(scene_id):
                insert_at = index + 1
                break
        scenes.insert(insert_at, {"id": new_id, "text": "", "caption": ""})
        self._rewrite_paragraphs(
            chapters, scenes, [], focus=chapter_index, select_id=new_id,
        )
        self._status.setText(f"Added empty paragraph {new_id:03d}.")

    def split_paragraph_at_cursor(self, scene_id: int) -> None:
        if self._synthesis_busy or scene_id not in self._editors:
            return
        editor = self._editors[scene_id]
        text = editor.toPlainText()
        position = max(0, min(int(editor.textCursor().position()), len(text)))
        left = text[:position].strip()
        right = text[position:].strip()
        if not left or not right:
            self._status.setText("Place the cursor inside the paragraph to split it.")
            return
        chapter_index, insert_at = self._chapter_of(scene_id)
        new_id = self._fresh_scene_id()
        chapters = [
            {"title": chapter["title"], "scene_ids": list(chapter["scene_ids"])}
            for chapter in self._chapters
        ]
        chapters[chapter_index]["scene_ids"].insert(insert_at + 1, new_id)
        scenes = []
        for row in self._current_scene_rows():
            row = dict(row)
            if int(row["id"]) == int(scene_id):
                row["text"] = left
                scenes.append(row)
                scenes.append({"id": new_id, "text": right, "caption": ""})
            else:
                scenes.append(row)
        self._rewrite_paragraphs(
            chapters, scenes, [], focus=chapter_index, select_id=new_id,
        )
        self._status.setText(
            f"Split paragraph {scene_id:03d} into {scene_id:03d} and {new_id:03d}."
        )

    def delete_paragraph(self, scene_id: int) -> None:
        if self._synthesis_busy or scene_id not in self._editors:
            return
        order = self._scene_order()
        position = order.index(scene_id) if scene_id in order else -1
        neighbor = None
        if position >= 0 and position + 1 < len(order):
            neighbor = order[position + 1]
        elif position > 0:
            neighbor = order[position - 1]
        chapters = []
        focus = self._chapter_index
        for index, chapter in enumerate(self._chapters):
            ids = [item for item in chapter["scene_ids"] if item != scene_id]
            if scene_id in chapter["scene_ids"]:
                focus = index
            chapters.append({"title": chapter["title"], "scene_ids": ids})
        scenes = [row for row in self._current_scene_rows() if int(row["id"]) != int(scene_id)]
        self._rewrite_paragraphs(
            chapters, scenes, [scene_id], focus=focus, select_id=neighbor,
        )
        self._status.setText(f"Deleted paragraph {scene_id:03d}.")

    def _paragraph_move_destination(self, scene_id: int, step: int):
        if scene_id not in self._editors or step not in (-1, 1) or not self._chapters:
            return None
        chapter_index, position = self._chapter_of(scene_id)
        ids = self._chapters[chapter_index]["scene_ids"]
        if step < 0:
            if position > 0:
                return chapter_index, position - 1
            if chapter_index > 0:
                previous = self._chapters[chapter_index - 1]["scene_ids"]
                return chapter_index - 1, len(previous)
            return None
        if position < len(ids) - 1:
            return chapter_index, position + 1
        if chapter_index + 1 < len(self._chapters):
            return chapter_index + 1, 0
        return None

    def _sync_paragraph_move_buttons(self, scene_id: int = None) -> None:
        scene_ids = [scene_id] if scene_id is not None else list(self._up_buttons)
        for sid in scene_ids:
            up = self._up_buttons.get(sid)
            down = self._down_buttons.get(sid)
            if up is not None:
                up.setEnabled(
                    not self._synthesis_busy
                    and self._paragraph_move_destination(sid, -1) is not None
                )
            if down is not None:
                down.setEnabled(
                    not self._synthesis_busy
                    and self._paragraph_move_destination(sid, 1) is not None
                )

    def _rows_in_chapter_order(self, chapters: list) -> list:
        by_id = {int(row["id"]): row for row in self._current_scene_rows()}
        scenes = []
        seen = set()
        for chapter in chapters:
            for scene_id in chapter["scene_ids"]:
                row = by_id.get(int(scene_id))
                if row is None or int(scene_id) in seen:
                    continue
                scenes.append(row)
                seen.add(int(scene_id))
        for scene_id, row in by_id.items():
            if scene_id not in seen:
                scenes.append(row)
        return scenes

    def move_paragraph(self, scene_id: int, step: int) -> None:
        if self._synthesis_busy or scene_id not in self._editors:
            return
        destination = self._paragraph_move_destination(scene_id, step)
        if destination is None:
            if step < 0:
                self._status.setText("This paragraph is already first.")
            else:
                self._status.setText("This paragraph is already last.")
            return
        source, position = self._chapter_of(scene_id)
        dest_chapter, dest_index = destination
        chapters = [
            {"title": chapter["title"], "scene_ids": list(chapter["scene_ids"])}
            for chapter in self._chapters
        ]
        chapters[source]["scene_ids"].pop(position)
        chapters[dest_chapter]["scene_ids"].insert(dest_index, scene_id)
        self._rewrite_paragraphs(
            chapters,
            self._rows_in_chapter_order(chapters),
            [],
            focus=dest_chapter,
            select_id=scene_id,
        )
        direction = "up" if step < 0 else "down"
        self._status.setText(f"Moved paragraph {scene_id:03d} {direction}.")

    def merge_paragraph_with_next(self, scene_id: int) -> None:
        if self._synthesis_busy or scene_id not in self._editors:
            return
        order = self._scene_order()
        if scene_id not in order or order.index(scene_id) >= len(order) - 1:
            self._status.setText("There is no following paragraph to merge.")
            return
        next_id = order[order.index(scene_id) + 1]
        left = self._editors[scene_id].toPlainText().strip()
        right = self._editors[next_id].toPlainText().strip()
        if left and right:
            merged = left + " " + right
        else:
            merged = left or right
        chapters = []
        focus = self._chapter_index
        for index, chapter in enumerate(self._chapters):
            ids = [item for item in chapter["scene_ids"] if item != next_id]
            if scene_id in chapter["scene_ids"]:
                focus = index
            chapters.append({"title": chapter["title"], "scene_ids": ids})
        scenes = []
        next_row = None
        for row in self._current_scene_rows():
            row_id = int(row["id"])
            if row_id == int(next_id):
                next_row = dict(row)
                continue
            if row_id == int(scene_id):
                row = dict(row)
                row["text"] = merged
            scenes.append(row)
        audio_bytes = b""
        audio_path = self._audio_path(next_id)
        if audio_path and os.path.isfile(audio_path):
            try:
                audio_bytes = Path(audio_path).read_bytes()
            except OSError:
                audio_bytes = b""
        record = {
            "kept_id": int(scene_id),
            "kept_text": self._editors[scene_id].toPlainText(),
            "next_id": int(next_id),
            "next_text": self._editors[next_id].toPlainText(),
            "next_caption": str((next_row or {}).get("caption") or ""),
            "dubbing": self._dubbing_snapshot([scene_id, next_id]),
            "audio": audio_bytes,
        }
        self._rewrite_paragraphs(
            chapters, scenes, [next_id], focus=focus, select_id=scene_id,
        )
        self._merge_undos.append(record)
        for button in self._undo_merge_buttons.values():
            button.setEnabled(not self._synthesis_busy)
        self._status.setText(
            f"Merged paragraph {next_id:03d} into {scene_id:03d}. Undo merge puts both back."
        )

    def undo_merge(self) -> None:
        if self._synthesis_busy or not self._merge_undos:
            self._status.setText("There is no merge to undo.")
            return
        record = self._merge_undos[-1]
        kept_id = int(record["kept_id"])
        next_id = int(record["next_id"])
        if kept_id not in self._editors or next_id in self._editors:
            self._status.setText("That merge can no longer be undone.")
            return
        self._merge_undos.pop()
        scenes = []
        inserted = False
        for row in self._current_scene_rows():
            row_id = int(row["id"])
            if row_id == kept_id:
                row = dict(row)
                row["text"] = str(record.get("kept_text") or "")
                scenes.append(row)
                scenes.append({
                    "id": next_id,
                    "text": str(record.get("next_text") or ""),
                    "caption": str(record.get("next_caption") or ""),
                })
                inserted = True
            else:
                scenes.append(row)
        if not inserted:
            self._merge_undos.append(record)
            self._status.setText("That merge can no longer be undone.")
            return
        chapters = []
        focus = self._chapter_index
        for index, chapter in enumerate(self._chapters):
            ids = list(chapter["scene_ids"])
            if kept_id in ids:
                ids.insert(ids.index(kept_id) + 1, next_id)
                focus = index
            chapters.append({"title": chapter["title"], "scene_ids": ids})
        audio_bytes = record.get("audio") or b""
        if audio_bytes:
            path = self._audio_path(next_id)
            if path:
                os.makedirs(os.path.dirname(path), exist_ok=True)
                Path(path).write_bytes(audio_bytes)
        snapshot = self._dubbing_snapshot([int(row["id"]) for row in scenes])
        snapshot.update(record.get("dubbing") or {})
        self._rewrite_paragraphs(
            chapters,
            scenes,
            [],
            focus=focus,
            select_id=kept_id,
            snapshot=snapshot,
        )
        self._status.setText(f"Restored paragraphs {kept_id:03d} and {next_id:03d}.")

    def save(self, quiet: bool = False) -> bool:
        path = self._output("dubbing.yaml")
        if not path:
            if not quiet:
                QMessageBox.warning(self, "No project", "Load a project first.")
            return False
        if not self._editors:
            if not quiet:
                QMessageBox.warning(self, "Nothing to save", "Load scenes first.")
            return False
        originals = {}
        scenes_path = self._output("scenes.yaml")
        if scenes_path and os.path.isfile(scenes_path):
            scenes = (yaml.safe_load(Path(scenes_path).read_text(encoding="utf-8")) or {}).get("scenes", [])
            originals = {
                int(scene["id"]): str(scene.get("text") or "")
                for scene in scenes
                if isinstance(scene, dict) and "id" in scene
            }
        data = {}
        for scene_id, editor in self._editors.items():
            row = {"original": originals.get(scene_id, ""), "dubbed": editor.toPlainText()}
            if scene_id in self._rates:
                row["rate_pct"] = self._rates[scene_id]
            if scene_id in self._spoken:
                row["spoken"] = self._spoken[scene_id]
            if scene_id in self._spoken_voice:
                row["spoken_voice"] = self._spoken_voice[scene_id]
            if scene_id in self._seeds:
                row["seed"] = int(self._seeds[scene_id])
            data[scene_id] = row
            self._has_record[scene_id] = True
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            Path(path).write_text(
                yaml.safe_dump(data, allow_unicode=True, sort_keys=True, default_flow_style=False),
                encoding="utf-8",
            )
        except Exception as exc:
            if not quiet:
                QMessageBox.critical(self, "Save failed", str(exc))
            return False
        if not quiet:
            self._status.setText(f"Saved {len(data)} scene(s) — {path}")
        self._has_unsaved = False
        self._update_save_btn()
        self._update_dub_btn()
        return True

    def paste_narration(self) -> None:
        if not self.host._require_project():
            return
        dialog = QDialog(self)
        dialog.setWindowTitle("Paste narration")
        dialog.setMinimumSize(680, 460)
        layout = QVBoxLayout(dialog)
        chapter = self._current_chapter_title()
        note = QLabel(
            f"These paragraphs go into {chapter}. "
            "Each paragraph from Word stays a paragraph. "
            "Other chapters stay as they are."
        )
        note.setWordWrap(True)
        editor = _PasteNarrationEdit()
        editor.setPlaceholderText("Paste the narration here.")
        layout.addWidget(note)
        layout.addWidget(editor, 1)
        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Ok | QDialogButtonBox.StandardButton.Cancel
        )
        buttons.button(QDialogButtonBox.StandardButton.Ok).setText("Use this narration")
        buttons.accepted.connect(dialog.accept)
        buttons.rejected.connect(dialog.reject)
        layout.addWidget(buttons)
        if dialog.exec() != QDialog.DialogCode.Accepted:
            return
        self._import_narration(editor.toPlainText(), from_paste=True)

    def upload_narration(self) -> None:
        if not self.host._require_project():
            return
        path, _selected = QFileDialog.getOpenFileName(
            self,
            "Narration file",
            self.project(),
            "Narration (*.txt *.docx);;Text (*.txt);;Word (*.docx)",
        )
        if not path:
            return
        suffix = os.path.splitext(path)[1].lower()
        try:
            if suffix == ".docx":
                from sleepy.chapter import read_docx_narration
                text = read_docx_narration(path)
            elif suffix == ".txt":
                text = Path(path).read_text(encoding="utf-8-sig")
            else:
                QMessageBox.warning(self, "Narration file", "Use a .txt or .docx file.")
                return
        except Exception as exc:
            self.host._fail(str(exc))
            return
        self._import_narration(text)

    def _current_chapter_title(self) -> str:
        if self._chapters:
            index = max(0, min(self._chapter_index, len(self._chapters) - 1))
            return str(self._chapters[index]["title"] or "Chapter 1")
        return "Chapter 1"

    def _chapter_has_narration(self, index: int) -> bool:
        if index < 0 or index >= len(self._chapters):
            return False
        for scene_id in self._chapters[index]["scene_ids"]:
            editor = self._editors.get(scene_id)
            if editor is not None and editor.toPlainText().strip():
                return True
        return False

    def _ask_chapter_paste(self, title: str) -> str:
        """Ask whether new paragraphs join this chapter or replace only it."""
        box = QMessageBox(self)
        box.setWindowTitle("Narration")
        box.setText(
            f"{title} already has paragraphs.\n"
            "Add these after them, or replace only this chapter?\n"
            "The other chapters stay as they are."
        )
        add = box.addButton("Add", QMessageBox.ButtonRole.AcceptRole)
        replace = box.addButton("Replace this chapter", QMessageBox.ButtonRole.DestructiveRole)
        box.addButton(QMessageBox.StandardButton.Cancel)
        box.exec()
        chosen = box.clickedButton()
        if chosen == add:
            return "add"
        if chosen == replace:
            return "replace"
        return "cancel"

    def _current_scene_rows(self) -> list:
        captions = {}
        for scene in getattr(self.host, "_scenes", []) or []:
            if isinstance(scene, dict) and "id" in scene:
                try:
                    captions[int(scene["id"])] = str(scene.get("caption") or "")
                except (TypeError, ValueError):
                    continue
        rows = []
        for scene_id in self._scene_order():
            editor = self._editors.get(scene_id)
            rows.append({
                "id": scene_id,
                "text": editor.toPlainText() if editor is not None else "",
                "caption": captions.get(scene_id, ""),
            })
        return rows

    def _dubbing_snapshot(self, scene_ids) -> dict:
        kept = set(scene_ids)
        data = {}
        for scene_id, editor in self._editors.items():
            if scene_id not in kept:
                continue
            row = {"dubbed": editor.toPlainText()}
            if scene_id in self._rates:
                row["rate_pct"] = self._rates[scene_id]
            if scene_id in self._spoken:
                row["spoken"] = self._spoken[scene_id]
            if scene_id in self._spoken_voice:
                row["spoken_voice"] = self._spoken_voice[scene_id]
            if scene_id in self._seeds:
                row["seed"] = int(self._seeds[scene_id])
            data[scene_id] = row
        return data

    def _import_narration(self, text: str, from_paste: bool = False) -> None:
        if from_paste:
            body, min_chars = prepare_pasted_narration(text)
        else:
            body = str(text or "").strip()
            min_chars = None
        if not body:
            QMessageBox.warning(self, "Narration", "The narration is empty.")
            return
        from sleepy.chapter import publish_scenes, split_scenes, store_scenes
        language = self.voice_language()
        if not any(editor.toPlainText().strip() for editor in self._editors.values()):
            try:
                scenes = publish_scenes(
                    self.project(), language, body, min_chars=min_chars,
                )
            except Exception as exc:
                self.host._fail(str(exc))
                return
            self._show_imported(scenes, language, body, reset_chapters=True, focus=0)
            return
        try:
            fresh = split_scenes(body, min_chars=min_chars)
        except Exception as exc:
            self.host._fail(str(exc))
            return
        if not fresh:
            self.host._fail(
                "No scenes were produced. Leave a blank line between paragraphs."
            )
            return
        index = 0
        if self._chapters:
            index = max(0, min(self._chapter_index, len(self._chapters) - 1))
        title = self._current_chapter_title()
        replace = False
        if self._chapter_has_narration(index):
            choice = self._ask_chapter_paste(title)
            if choice == "cancel":
                return
            replace = choice == "replace"
        chapters, scenes, removed = place_chapter_scenes(
            self._chapters,
            self._current_scene_rows(),
            index,
            fresh,
            replace=replace,
        )
        kept = [scene["id"] for scene in scenes]
        snapshot = self._dubbing_snapshot(kept)
        try:
            scenes = store_scenes(self.project(), language, scenes)
        except Exception as exc:
            self.host._fail(str(exc))
            return
        for scene in scenes:
            try:
                scene_id = int(scene["id"])
            except (KeyError, TypeError, ValueError):
                continue
            row = snapshot.get(scene_id)
            if not isinstance(row, dict):
                continue
            if str(row.get("dubbed") or "").strip() != str(scene.get("text") or "").strip():
                snapshot.pop(scene_id, None)
        for scene_id in removed:
            path = self._audio_path(scene_id)
            if path and os.path.isfile(path):
                try:
                    os.remove(path)
                except OSError:
                    pass
        self._chapters = chapters
        self._chapter_index = index
        self._save_chapters()
        narration = "\n\n".join(
            str(scene.get("text") or "").strip()
            for scene in scenes
            if str(scene.get("text") or "").strip()
        )
        self._show_imported(
            scenes, language, narration, reset_chapters=False,
            focus=index, existing=snapshot,
        )
        verb = "replaced" if replace else "added to"
        self._status.setText(f"{len(fresh)} paragraph(s) {verb} {title}.")

    def _show_imported(
        self,
        scenes: list,
        language: str,
        narration: str,
        *,
        reset_chapters: bool,
        focus: int,
        existing: dict = None,
        select_id: int = None,
    ) -> None:
        self.host._scenes = scenes
        script = getattr(self.host, "_script", None)
        if script is not None and getattr(self.host, "_shown_language", "") == language:
            script.blockSignals(True)
            script.setPlainText(narration)
            script.blockSignals(False)
        if hasattr(self.host, "_update_counts"):
            self.host._update_counts()
        self._populate(
            scenes,
            existing or {},
            from_disk=True,
            reset_chapters=reset_chapters,
            focus_chapter=focus,
        )
        if self._editors:
            self.save(quiet=True)
        elif self._output("dubbing.yaml"):
            Path(self._output("dubbing.yaml")).write_text("{}\n", encoding="utf-8")
        if select_id in self._editors:
            self._reveal_scene(int(select_id))
            self._select_scene(int(select_id))
        self.host._log(f"{language} narration loaded ({len(scenes)} scene(s)).")
        if reset_chapters:
            self._status.setText(
                f"{len(scenes)} scene(s) ready to edit. "
                "Preview the voice, then export the text. Dub All writes the audio."
            )

    def export_text(self) -> None:
        project = self.project()
        if not project:
            QMessageBox.warning(self, "No project", "Open a project first.")
            return
        if not self._editors:
            QMessageBox.warning(self, "Nothing to export", "Paste or upload the narration first.")
            return
        body = self._chapter_export_text()
        if not body.strip():
            QMessageBox.warning(self, "Nothing to export", "The scenes have no text.")
            return
        out_dir = os.path.join(project, "output")
        os.makedirs(out_dir, exist_ok=True)
        out_path = os.path.join(
            out_dir,
            f"{os.path.basename(project).replace(' ', '_')}_narration.txt",
        )
        try:
            Path(out_path).write_text(body, encoding="utf-8")
        except OSError as exc:
            QMessageBox.warning(self, "Export failed", str(exc))
            return
        self._status.setText(f"Text saved — {out_path}")
        self.host._log(
            f"Narration text saved: {out_path}. "
            "The audio files are output/audio/scene_NNN.mp3 after Dub All or preview."
        )

    def _chapter_export_parts(self) -> list:
        """Chapter titles and non-empty paragraphs in chapter reading order.

        Each item is (title, paragraphs). title is None for leftover scenes
        that are not listed in any chapter.
        """
        parts = []
        seen = set()
        chapters = self._chapters or [{"title": "Chapter 1", "scene_ids": list(self._scene_order())}]
        for chapter in chapters:
            title = str(chapter.get("title") or "").strip() or "Chapter"
            paragraphs = []
            for scene_id in chapter.get("scene_ids") or []:
                editor = self._editors.get(scene_id)
                if editor is None:
                    continue
                seen.add(scene_id)
                text = editor.toPlainText().strip()
                if text:
                    paragraphs.append(text)
            parts.append((title, paragraphs))
        leftovers = []
        for scene_id in self._scene_order():
            if scene_id in seen:
                continue
            text = self._editors[scene_id].toPlainText().strip()
            if text:
                leftovers.append(text)
        if leftovers:
            parts.append((None, leftovers))
        return parts

    def _chapter_export_text(self) -> str:
        """One document: each chapter title, then that chapter's paragraphs in order."""
        if not any(
            self._editors[scene_id].toPlainText().strip()
            for scene_id in self._editors
        ):
            return ""
        blocks = []
        for title, paragraphs in self._chapter_export_parts():
            if title is None:
                blocks.append("\n\n".join(paragraphs))
            elif paragraphs:
                blocks.append(title + "\n\n" + "\n\n".join(paragraphs))
            else:
                blocks.append(title)
        return "\n\n".join(blocks) + "\n"

    def export_word(self) -> None:
        project = self.project()
        if not project:
            QMessageBox.warning(self, "No project", "Open a project first.")
            return
        if not self._editors:
            QMessageBox.warning(self, "Nothing to export", "Load scenes in the Dubbing tab first.")
            return
        if not any(
            self._editors[scene_id].toPlainText().strip()
            for scene_id in self._editors
        ):
            QMessageBox.warning(self, "Nothing to export", "The scenes have no text.")
            return
        try:
            from docx import Document
            from docx.shared import Pt, RGBColor
        except ImportError:
            QMessageBox.critical(
                self, "Missing dependency",
                "python-docx is not installed.\nRun: pip install python-docx",
            )
            return
        document = Document()
        document.core_properties.title = os.path.basename(project)
        style = document.styles["Normal"]
        style.font.name = "Calibri"
        style.font.size = Pt(11)
        heading_color = RGBColor(0x1F, 0x49, 0x7D)
        heading = document.add_heading(os.path.basename(project), level=1)
        heading.runs[0].font.color.rgb = heading_color
        for title, paragraphs in self._chapter_export_parts():
            if title:
                chapter_heading = document.add_heading(title, level=2)
                if chapter_heading.runs:
                    chapter_heading.runs[0].font.color.rgb = heading_color
            for text in paragraphs:
                document.add_paragraph(text)
        out_dir = os.path.join(project, "output")
        os.makedirs(out_dir, exist_ok=True)
        out_path = os.path.join(out_dir, f"{os.path.basename(project).replace(' ', '_')}_dubbing.docx")
        try:
            document.save(out_path)
        except PermissionError:
            QMessageBox.warning(
                self, "Export failed",
                f"Could not write:\n{out_path}\n\nClose the file in Word and try again.",
            )
            return
        box = QMessageBox(self)
        box.setWindowTitle("Exported")
        box.setText(f"Word file saved to:\n{out_path}")
        box.setIcon(QMessageBox.Icon.NoIcon)
        box.exec()

    def _chapter_audio_groups(self) -> list:
        """Chapters that have spoken text: (number, title, scene ids in chapter order)."""
        groups = []
        seen = set()
        chapters = self._chapters or [{"title": "Chapter 1", "scene_ids": list(self._scene_order())}]
        for index, chapter in enumerate(chapters, start=1):
            title = str(chapter.get("title") or "").strip() or "Chapter"
            scene_ids = []
            for scene_id in chapter.get("scene_ids") or []:
                editor = self._editors.get(scene_id)
                if editor is None:
                    continue
                seen.add(scene_id)
                if editor.toPlainText().strip():
                    scene_ids.append(scene_id)
            if scene_ids:
                groups.append((index, title, scene_ids))
        leftovers = []
        for scene_id in self._scene_order():
            if scene_id in seen:
                continue
            editor = self._editors.get(scene_id)
            if editor is not None and editor.toPlainText().strip():
                leftovers.append(scene_id)
        if leftovers:
            groups.append((len(chapters) + 1, "Other", leftovers))
        return groups

    def export_audio(self) -> None:
        project = self.project()
        if not project:
            QMessageBox.warning(self, "No project", "Open a project first.")
            return
        if not self._editors:
            QMessageBox.warning(self, "Nothing to export", "Load scenes in the Dubbing tab first.")
            return
        groups = self._chapter_audio_groups()
        if not groups:
            QMessageBox.warning(self, "Nothing to export", "The scenes have no text.")
            return
        missing = []
        for _number, _title, scene_ids in groups:
            for scene_id in scene_ids:
                path = self._audio_path(scene_id)
                ready = (
                    self._state(scene_id) == "dubbed"
                    and path
                    and os.path.isfile(path)
                    and os.path.getsize(path) > 0
                )
                if not ready:
                    missing.append(scene_id)
        if missing:
            labels = ", ".join(str(scene_id) for scene_id in missing)
            QMessageBox.warning(
                self,
                "Audio not ready",
                "Dub these paragraphs before exporting the chapter audio:\n" + labels,
            )
            return
        out_dir = os.path.join(project, "output", "chapters")
        try:
            os.makedirs(out_dir, exist_ok=True)
            for name in os.listdir(out_dir):
                if name.endswith(".mp3"):
                    os.remove(os.path.join(out_dir, name))
        except OSError as exc:
            QMessageBox.warning(self, "Export failed", str(exc))
            return
        written = []
        pause_ms = self._paragraph_pause_ms()
        try:
            from narration.paragraph_join import write_joined_mp3
            for number, title, scene_ids in groups:
                dest = os.path.join(out_dir, _chapter_audio_filename(number, title))
                write_joined_mp3(
                    [self._audio_path(scene_id) for scene_id in scene_ids],
                    dest,
                    pause_ms,
                )
                written.append(dest)
        except Exception as exc:
            QMessageBox.warning(self, "Export failed", str(exc))
            return
        self._status.setText(f"Chapter audio saved — {out_dir}")
        self.host._log("Chapter audio saved:\n" + "\n".join(written))
        box = QMessageBox(self)
        box.setWindowTitle("Exported")
        box.setText("Chapter audio saved to:\n" + "\n".join(written))
        box.setIcon(QMessageBox.Icon.NoIcon)
        box.exec()

    def dub_all(self, force: bool = False) -> None:
        if not self._editors:
            QMessageBox.warning(self, "No segments", "Load scenes first.")
            return
        if force:
            scene_ids = self._scene_order()
        else:
            scene_ids = [
                scene_id for scene_id in self._scene_order()
                if self._state(scene_id) != "dubbed"
            ]
        if not scene_ids:
            self._status.setText("All segments already dubbed and up to date.")
            return
        spoken = []
        skipped = []
        for scene_id in scene_ids:
            text = self._spoken_text(scene_id)
            if not text:
                skipped.append(scene_id)
                continue
            spoken.append({"id": scene_id, "text": text})
        if skipped:
            listed = ", ".join(f"{scene_id:03d}" for scene_id in skipped)
            self.host._log(f"Skipped empty scenes: {listed}")
        if not spoken:
            QMessageBox.warning(self, "Nothing to speak", "The selected scenes have no dubbed text.")
            return
        self._play_sid = None
        self._start_voice(spoken, replace=True)

    def redub_selected(self) -> None:
        """Speak the selected paragraph again, even when its audio is current."""
        # Ctrl+D lives only on this tab. A second window shortcut makes Qt
        # treat the key as ambiguous, and the press never reaches here.
        if self._redub_armed:
            return
        self._redub_armed = True
        QTimer.singleShot(0, self._clear_redub_arm)
        scene_id = self._selected_sid
        if scene_id not in self._editors:
            self._status.setText("Select a paragraph to redub.")
            return
        text = self._spoken_text(scene_id)
        if not text:
            self._status.setText(f"Paragraph {scene_id} has nothing to speak.")
            return
        self._play_sid = scene_id
        button = self._preview_buttons.get(scene_id)
        if button is not None:
            button.setEnabled(False)
            button.setIcon(QIcon())
            button.setText("…")
        self._start_voice([{"id": scene_id, "text": text}], replace=True)

    def regenerate_paragraph(self, scene_id: int) -> None:
        """Give this paragraph a new seed and speak only that paragraph."""
        if self._synthesis_busy or scene_id not in self._editors:
            return
        text = self._spoken_text(scene_id)
        if not text:
            self._status.setText(f"Paragraph {scene_id} has nothing to speak.")
            return
        self._select_scene(scene_id)
        seed = self._fresh_seed(self._seeds.get(scene_id))
        self._seeds[scene_id] = seed
        self._play_sid = scene_id
        button = self._preview_buttons.get(scene_id)
        if button is not None:
            button.setEnabled(False)
            button.setIcon(QIcon())
            button.setText("…")
        regen = self._regen_buttons.get(scene_id)
        if regen is not None:
            regen.setEnabled(False)
        self._start_voice([{"id": scene_id, "text": text, "seed": seed}], replace=True)

    def _fresh_seed(self, previous: int | None = None) -> int:
        seed = random.randrange(1, 2_147_483_647)
        while previous is not None and seed == int(previous):
            seed = random.randrange(1, 2_147_483_647)
        return seed

    def _ensure_seed(self, scene_id: int) -> int:
        seed = self._seeds.get(scene_id)
        if seed is None:
            seed = self._fresh_seed()
            self._seeds[scene_id] = seed
        return int(seed)

    def _scenes_for_voice(self, scenes: list) -> list:
        """Italian jobs carry each paragraph's own seed. Other languages stay as given."""
        if self.voice_language() != "Italian":
            return scenes
        prepared = []
        for scene in scenes:
            try:
                scene_id = int(scene["id"])
            except (KeyError, TypeError, ValueError):
                continue
            text = str(scene.get("text") or "").strip()
            if scene.get("seed") is None:
                seed = self._ensure_seed(scene_id)
            else:
                seed = int(scene["seed"])
                self._seeds[scene_id] = seed
            prepared.append({"id": scene_id, "text": text, "seed": seed})
        return prepared

    def render_prefs(self) -> dict:
        guidance = getattr(self.host, "_vox_guidance", None)
        steps = getattr(self.host, "_vox_steps", None)
        stored = getattr(self.host, "_prefs", None) or {}
        if guidance is not None:
            cfg = float(guidance.value())
        else:
            try:
                cfg = float(stored.get("vox_cfg", 2.0))
            except (TypeError, ValueError):
                cfg = 2.0
        if steps is not None:
            step_count = int(steps.value())
        else:
            try:
                step_count = int(stored.get("vox_steps", 15))
            except (TypeError, ValueError):
                step_count = 15
        pause = getattr(self.host, "_vox_pause", None)
        if pause is not None:
            pause_ms = int(pause.value())
        else:
            try:
                pause_ms = int(stored.get("paragraph_pause_ms", 550))
            except (TypeError, ValueError):
                pause_ms = 550
        polish = getattr(self.host, "_vox_polish", None)
        if polish is not None:
            voice_polish = bool(polish.isChecked())
        else:
            voice_polish = bool(stored.get("voice_polish", True))
        words = getattr(self.host, "_vox_max_words", None)
        if words is not None:
            self._chunk_words = int(words.value())
        return {
            "vox_cfg": cfg,
            "vox_steps": step_count,
            "vox_max_words": int(self._chunk_words),
            "vox_clause_pause_ms": int(self._clause_pause_ms),
            "vox_sentence_pause_ms": int(self._sentence_pause_ms),
            "paragraph_pause_ms": max(0, min(2000, pause_ms)),
            "voice_polish": voice_polish,
        }

    def _italian_job_settings(self) -> dict:
        prefs = self.render_prefs()
        return {
            "cfg": prefs["vox_cfg"],
            "steps": prefs["vox_steps"],
            "max_words_per_chunk": prefs["vox_max_words"],
            "clause_pause_ms": prefs["vox_clause_pause_ms"],
            "sentence_pause_ms": prefs["vox_sentence_pause_ms"],
            "voice_polish": bool(prefs["voice_polish"]),
        }

    def _paragraph_pause_ms(self) -> int:
        return int(self.render_prefs()["paragraph_pause_ms"])

    def _clear_redub_arm(self) -> None:
        self._redub_armed = False

    def preview_segment(self, scene_id: int) -> None:
        text = self._spoken_text(scene_id)
        if not text:
            return
        path = self._audio_path(scene_id)
        if (
            self._state(scene_id) == "dubbed"
            and path
            and os.path.isfile(path)
            and os.path.getsize(path) > 0
        ):
            if getattr(self, "_play_queue", None):
                self.stop_playback()
            self._status.setText(f"Playing paragraph {scene_id}.")
            self._play_file(path)
            return
        self._play_sid = scene_id
        button = self._preview_buttons.get(scene_id)
        if button is not None:
            button.setEnabled(False)
            button.setIcon(QIcon())
            button.setText("…")
        self._start_voice([{"id": scene_id, "text": text}], replace=True)

    def _spoken_text(self, scene_id: int) -> str:
        editor = self._editors.get(scene_id)
        if editor is None:
            return ""
        text = editor.toPlainText().strip()
        if not text or self.voice_language() == "Italian":
            return text
        fixups = os.path.join(str(getattr(self.host, "_config_dir", "") or ""), "tts_fixups.yaml")
        return apply_tts_fixups(text, fixups).strip()

    def _start_voice(self, scenes: list, replace: bool) -> None:
        if not self.host._require_project() or self.host._busy:
            self._restore_preview_buttons()
            return
        self.save(quiet=True)
        self._release_player()
        pending = {}
        for scene in scenes:
            try:
                pending[int(scene["id"])] = str(scene.get("text") or "").strip()
            except (KeyError, TypeError, ValueError):
                continue
        self._sent_text = pending
        language = self.voice_language()
        if language == "Italian":
            from narration.voxcpm_voice import (
                VoiceCancelled as VoxCancelled,
                VoiceRun as VoxRun,
                synthesize_scenes as speak_italian,
                validate_request as validate_italian,
            )
            speak = speak_italian
            cancelled = (VoiceCancelled, VoxCancelled)
            try:
                validate_italian()
            except Exception as exc:
                self.host._fail(str(exc))
                self._restore_preview_buttons()
                return
            job = {
                "scenes": self._scenes_for_voice(scenes),
                "output_dir": "",
                "timings_path": "",
                "rate": "+0%",
                "replace_existing": replace,
            }
            job.update(self._italian_job_settings())
            voice_run = VoxRun()
            spoken = "Italian with the VoxCPM2 clone"
        else:
            reference = self.host._ref_path.text().strip()
            transcript = self.host._ref_text.toPlainText().strip()
            checkpoint = self.host._checkpoint.text().strip()
            speak = synthesize_scenes
            cancelled = VoiceCancelled
            try:
                validate_request(language, reference, transcript, checkpoint or None)
            except Exception as exc:
                self.host._fail(str(exc))
                self._restore_preview_buttons()
                return
            job = {
                "scenes": scenes,
                "output_dir": "",
                "timings_path": "",
                "language": language,
                "ref_audio": reference,
                "ref_text": transcript,
                "model_dir": checkpoint or None,
                "seed": int(self.host._seed.value()),
                "replace_existing": replace,
            }
            voice_run = VoiceRun()
            spoken = "English with the reference clip"
        if not self.host.controller.reserve_gpu(_GPU_OWNER):
            owner = self.host.controller.gpu_owner() or "a pipeline run"
            self.host._fail(f"The GPU is busy ({owner}). Wait until it is free.")
            self._restore_preview_buttons()
            return
        self._gpu_held = True
        from utilis.project_paths import ProjectLayout
        layout = ProjectLayout(self.project())
        layout.ensure_dirs()
        job["output_dir"] = layout.audio
        job["timings_path"] = os.path.join(layout.audio, "timings.yaml")
        self.host._voice_run = voice_run
        worker = _DubWorker(job, voice_run, 1.0, speak, cancelled)
        thread = QThread()
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        worker.progress.connect(self._on_progress)
        worker.scene_ready.connect(self._on_scene_ready)
        worker.finished.connect(self._on_finished)
        worker.finished.connect(thread.quit)
        thread.finished.connect(self._clear_thread)
        self._worker = worker
        self._thread = thread
        self.host._voice_worker = worker
        self.host._voice_thread = thread
        self.host._set_busy(True)
        self._progress.setVisible(True)
        self._progress.setValue(0)
        if language == "Italian" and italian_voice_running():
            self._status.setText("Speaking…")
        else:
            self._status.setText("Loading the cloned voice…")
        self.host._log(f"Dubbing {spoken}.")
        thread.start()

    def _on_progress(self, message: str) -> None:
        text = str(message or "").strip()
        if not text:
            return
        self._status.setText(text)
        self.host._log(text)
        parts = text.split()
        if text.startswith("Spoke scene ") and len(parts) >= 3 and "/" in parts[-1]:
            try:
                done, total = parts[-1].strip("()").split("/")
                self._progress.setValue(int(int(done) / max(int(total), 1) * 100))
            except ValueError:
                pass

    def _on_scene_ready(self, scene_id: int) -> None:
        editor = self._editors.get(scene_id)
        sent = self._sent_text.get(scene_id)
        if sent is None and editor is not None:
            sent = editor.toPlainText().strip()
        spoken = str(sent or "")
        self._spoken[scene_id] = spoken
        self._baseline[scene_id] = spoken
        self._spoken_voice[scene_id] = self.voice_language()
        self._has_record[scene_id] = True
        current = editor.toPlainText().strip() if editor is not None else ""
        self._dirty[scene_id] = current != spoken
        self._rates[scene_id] = 0
        self._apply_card_state(scene_id)
        self._update_segment_badges(scene_id)
        self._update_total_duration()
        self._update_dub_btn()
        self.save(quiet=True)
        button = self._preview_buttons.get(scene_id)
        if button is not None:
            button.setEnabled(True)

    def _on_finished(self, ok: bool, message: str) -> None:
        # The clone stays loaded, so the card stays reserved for the next paragraph.
        if self._gpu_held and not italian_voice_running():
            self.host.controller.release_gpu(_GPU_OWNER)
            self._gpu_held = False
        self.host._set_busy(False)
        self._progress.setVisible(False)
        self._restore_preview_buttons()
        play_sid = self._play_sid
        self._play_sid = None
        if ok:
            self._status.setText(message or "Dubbing finished.")
            self.host._log(message or "Dubbing finished.")
            if play_sid is not None:
                self._play_file(self._audio_path(play_sid))
            return
        if "cancel" in str(message).lower():
            self._status.setText("Dubbing cancelled")
            self.host._log(message)
            return
        self._status.setText("Dubbing failed")
        self.host._log(message)
        QMessageBox.critical(self, "Dubbing failed", message)

    def _restore_preview_buttons(self) -> None:
        for scene_id, button in self._preview_buttons.items():
            button.setEnabled(True)
            self._apply_card_state(scene_id)
        if not self._synthesis_busy:
            for button in self._regen_buttons.values():
                button.setEnabled(True)

    def _clear_thread(self) -> None:
        thread = self._thread
        self._worker = None
        self._thread = None
        if getattr(self.host, "_voice_thread", None) is thread:
            self.host._clear_voice()

    def stop(self) -> None:
        run = getattr(self.host, "_voice_run", None)
        if run is not None:
            run.stop()

    def warm_voice(self) -> None:
        """Load the clone when Dubbing is shown, so a paragraph does not load it."""
        if "unittest" in sys.modules or os.environ.get("QT_QPA_PLATFORM") == "offscreen":
            return
        if self.voice_language() != "Italian":
            return
        if self._warm_thread is not None and self._warm_thread.is_alive():
            return
        if italian_voice_running():
            if not self._gpu_held and self.host.controller.reserve_gpu(_GPU_OWNER):
                self._gpu_held = True
            return
        if not self.host.controller.reserve_gpu(_GPU_OWNER):
            return
        self._gpu_held = True
        self._status.setText("Loading the cloned voice…")
        self._warm_thread = threading.Thread(target=self._run_warm, daemon=True)
        self._warm_thread.start()

    def _run_warm(self) -> None:
        try:
            warm_italian_voice(on_progress=self._warm_note.emit)
        except Exception as exc:
            self._warm_failed.emit(str(exc))

    def _on_warm_failed(self, message: str) -> None:
        if self._synthesis_busy or italian_voice_running():
            self.host._log(str(message))
            return
        if self._gpu_held:
            self.host.controller.release_gpu(_GPU_OWNER)
            self._gpu_held = False
        self._status.setText("The cloned voice will load when you dub a paragraph.")
        self.host._log(str(message))

    def _unload_italian_voice(self) -> None:
        self.stop()
        shutdown_italian_voice()
        if self._gpu_held or not italian_voice_running():
            controller = getattr(self.host, "controller", None)
            if controller is not None:
                controller.release_gpu(_GPU_OWNER)
            self._gpu_held = False

    def shutdown(self) -> None:
        self._unload_italian_voice()

    def _on_voice_changed(self) -> None:
        language = self.voice_language()
        if language != "Italian":
            self._unload_italian_voice()
        elif not self._synthesis_busy:
            self.warm_voice()
        if hasattr(self.host, "_language_value") and self.host._language_value() != language:
            self.host._set_language(language)
        changed = False
        for scene_id in self._editors:
            if os.path.isfile(self._audio_path(scene_id)):
                self._dirty[scene_id] = True
                self._apply_card_state(scene_id)
                changed = True
        if changed:
            self._has_unsaved = True
            self._update_dub_btn()
            self._update_save_btn()
            self._status.setText("Voice changed — re-dub segments to update audio.")

    def _duration_text(self, scene_id: int) -> str:
        path = self._audio_path(scene_id)
        if not os.path.isfile(path):
            return "--:--"
        return _clock(_audio_seconds(path))

    def _update_total_duration(self) -> None:
        total = 0.0
        for scene_id in self._editors:
            path = self._audio_path(scene_id)
            if os.path.isfile(path):
                total += _audio_seconds(path)
        self._duration.setText(_clock(total))

    def _update_segment_badges(self, scene_id: int) -> None:
        speed = self._speed_labels.get(scene_id)
        if speed is not None:
            speed.setText(speed_badge_text(
                self._rates.get(scene_id),
                os.path.isfile(self._audio_path(scene_id)),
            ))
        duration = self._duration_labels.get(scene_id)
        if duration is not None:
            duration.setText(self._duration_text(scene_id))
        self._update_image_badges(scene_id)

    def _selected_image_counts(self) -> dict:
        path = self._output("lightbox_selections.yaml")
        if not path or not os.path.isfile(path):
            return {}
        try:
            data = yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        except Exception:
            return {}
        counts = {}
        if isinstance(data, dict):
            for key, files in data.items():
                if isinstance(files, list):
                    try:
                        counts[int(key)] = len(files)
                    except (TypeError, ValueError):
                        continue
        return counts

    def _update_image_badges(self, only_sid: int = None) -> None:
        counts = self._selected_image_counts()
        scene_ids = [only_sid] if only_sid is not None else list(self._image_labels)
        for scene_id in scene_ids:
            label = self._image_labels.get(scene_id)
            if label is None:
                continue
            selected = counts.get(scene_id, 0)
            audio = _audio_seconds(self._audio_path(scene_id))
            required = required_shot_count(audio)
            label.setText(f"Images {selected} / {required}")
            if selected < required:
                background, border, color = "#3A2D1E", "#6B5130", "#F3C98B"
            elif selected == required:
                background, border, color = "#1E3A2C", "#2F5B41", "#9FD6B8"
            else:
                background, border, color = "#3A1E1E", "#6B3030", "#F3908B"
            label.setStyleSheet(
                f"color:{color}; font-size:14px; font-weight:bold; background:{background}; "
                f"border:1px solid {border}; border-radius:8px; padding:1px 6px;"
            )
            if audio <= 0:
                label.setToolTip("Dub this scene to calculate how many shots the audio needs.")
            else:
                label.setToolTip(
                    f"{selected} selected image(s); {required} required. "
                    f"{audio:.0f}s of dubbed audio at {OPTIMAL_SHOT_SECONDS:.0f}s per shot."
                )

    def _toggle_find(self) -> None:
        if self._find_panel.isVisible():
            self._close_find()
        else:
            self._open_find()

    def _open_find(self) -> None:
        self._find_panel.setVisible(True)
        self._find_input.setFocus()
        self._find_input.selectAll()
        self._find_cursor = None

    def _close_find(self) -> None:
        self._find_panel.setVisible(False)
        self._find_status.setText("")
        self._find_cursor = None

    def _editors_in_order(self):
        return [(scene_id, self._editors[scene_id]) for scene_id in self._scene_order()]

    def _search_flags(self):
        return 0 if self._find_case.isChecked() else re.IGNORECASE

    def _find_spans(self, text: str, query: str) -> list:
        if not query:
            return []
        pattern = re.escape(query)
        if self._find_word.isChecked():
            pattern = r"\b" + pattern + r"\b"
        return [(match.start(), match.end()) for match in re.finditer(pattern, text, self._search_flags())]

    def find_next(self) -> None:
        self._find_step(True)

    def find_prev(self) -> None:
        self._find_step(False)

    def _find_step(self, forward: bool) -> None:
        query = self._find_input.text()
        if not query:
            return
        matches = []
        for scene_id, editor in self._editors_in_order():
            for start, end in self._find_spans(editor.toPlainText(), query):
                matches.append((scene_id, editor, start, end))
        if not matches:
            self._find_status.setText("No matches")
            self._find_cursor = None
            return
        self._find_status.setText(f"{len(matches)} match(es)")
        cursor = self._find_cursor
        if cursor is None:
            index = 0 if forward else len(matches) - 1
        elif forward:
            index = (cursor + 1) % len(matches)
        else:
            index = (cursor - 1) % len(matches)
        self._find_cursor = index
        _scene_id, editor, start, end = matches[index]
        self._highlight(editor, start, end)

    def _highlight(self, editor, start: int, end: int) -> None:
        cursor = editor.textCursor()
        cursor.setPosition(start)
        cursor.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
        editor.setTextCursor(cursor)
        editor.setFocus()
        editor.ensureCursorVisible()
        scene_id = next((sid for sid, edit in self._editors.items() if edit is editor), None)
        if scene_id is not None:
            self._reveal_scene(scene_id)

    def replace_one(self) -> None:
        query = self._find_input.text()
        replacement = self._replace_input.text()
        if not query:
            return
        for scene_id, editor in self._editors_in_order():
            if not editor.hasFocus():
                continue
            cursor = editor.textCursor()
            if cursor.hasSelection():
                pattern = re.escape(query)
                if self._find_word.isChecked():
                    pattern = r"\b" + pattern + r"\b"
                if re.fullmatch(pattern, cursor.selectedText(), self._search_flags()):
                    cursor.insertText(replacement)
                    self._dirty[scene_id] = True
                    self._has_unsaved = True
                    self._update_dub_btn()
                    self._update_save_btn()
            break
        self.find_next()

    def replace_all(self) -> None:
        query = self._find_input.text()
        replacement = self._replace_input.text()
        if not query:
            return
        pattern = re.escape(query)
        if self._find_word.isChecked():
            pattern = r"\b" + pattern + r"\b"
        count = 0
        for scene_id, editor in self._editors_in_order():
            updated, found = re.subn(pattern, replacement, editor.toPlainText(), flags=self._search_flags())
            if found:
                editor.setPlainText(updated)
                self._dirty[scene_id] = True
                self._has_unsaved = True
                count += found
        self._update_dub_btn()
        self._update_save_btn()
        self._find_status.setText(f"Replaced {count} occurrence(s)")

    def set_spell_language(self, language: str) -> None:
        self._spell_lang = language
        self._update_spell_style()
        for scene_id, editor in self._editors.items():
            editor.blockSignals(True)
            highlighter = self._highlighters.get(scene_id)
            if highlighter is not None:
                highlighter.set_language(language)
            else:
                self._highlighters[scene_id] = _SpellHighlighter(editor.document(), language=language)
            editor.blockSignals(False)

    def _update_spell_style(self) -> None:
        active = (
            "QPushButton { background:#2A5298; color:#FFFFFF; border:1px solid #4A72B8; "
            "border-radius:3px; font-size:14px; padding:0 6px; }"
            "QPushButton:hover { background:#3A63A8; }"
        )
        inactive = (
            "QPushButton { background:#2A2830; color:#8E8B90; border:1px solid #3A3840; "
            "border-radius:3px; font-size:14px; padding:0 6px; }"
            "QPushButton:hover { background:#3A3640; }"
        )
        for key, button in self._spell_buttons.items():
            button.setStyleSheet(active if key == self._spell_lang else inactive)

    def _reload_custom_words(self) -> None:
        _SpellHighlighter._custom_words = _SpellHighlighter._load_custom_words()
        for scene_id, highlighter in self._highlighters.items():
            if highlighter._checker is not None and _SpellHighlighter._custom_words:
                highlighter._checker.word_frequency.load_words(_SpellHighlighter._custom_words)
            editor = self._editors.get(scene_id)
            if editor is not None:
                editor.blockSignals(True)
            try:
                highlighter.rehighlight()
            finally:
                if editor is not None:
                    editor.blockSignals(False)
        self._status.setText(f"Custom word list reloaded — {len(_SpellHighlighter._custom_words)} word(s).")

    def _context_menu(self, editor: QPlainTextEdit, pos) -> None:
        cursor = editor.textCursor()
        if not cursor.hasSelection():
            cursor = editor.cursorForPosition(pos)
            cursor.select(QTextCursor.SelectionType.WordUnderCursor)
        word = dictionary_word(cursor.selectedText())
        menu = editor.createStandardContextMenu()
        scene_id = next((sid for sid, edit in self._editors.items() if edit is editor), None)
        start_chapter = None
        move_actions = []
        if scene_id is not None and self._chapters:
            menu.addSeparator()
            start_chapter = menu.addAction("Start chapter here")
            move_menu = menu.addMenu("Move to chapter")
            current_index, _position = self._chapter_of(scene_id)
            for index, chapter in enumerate(self._chapters):
                if index == current_index:
                    continue
                move_actions.append((move_menu.addAction(chapter["title"]), index))
            if not move_actions:
                move_menu.setEnabled(False)
        menu.addSeparator()
        add_action = menu.addAction(f'Add "{word}" to Dictionary' if word else "Add to Dictionary")
        add_action.setEnabled(
            self._spell_lang == "it"
            and bool(word)
            and word.casefold() not in _SpellHighlighter._custom_words
        )
        chosen = menu.exec(editor.viewport().mapToGlobal(pos))
        if chosen is not None and chosen == start_chapter and scene_id is not None:
            self._split_chapter_at(scene_id)
            return
        for action, index in move_actions:
            if chosen == action:
                self._move_scene(scene_id, index)
                return
        if chosen != add_action:
            return
        try:
            added = _SpellHighlighter.add_custom_word(word)
        except OSError as exc:
            QMessageBox.warning(self, "Dictionary", f"Could not update the dictionary:\n{exc}")
            return
        self._reload_custom_words()
        if added:
            self._status.setText(f'Added "{word}" to the custom dictionary.')

    def _send_to_deepl(self, editor: QPlainTextEdit) -> None:
        import ctypes
        editor.setFocus()
        editor.selectAll()
        user32 = ctypes.windll.user32
        key_up = 0x0002
        for _ in range(2):
            user32.keybd_event(0x11, 0, 0, 0)
            user32.keybd_event(0x43, 0, 0, 0)
            user32.keybd_event(0x43, 0, key_up, 0)
            user32.keybd_event(0x11, 0, key_up, 0)

    def _apply_bookmark_style(self, button, active: bool) -> None:
        if active:
            button.setStyleSheet(
                "QPushButton { background:#4A3800; color:#FFD600; border:1px solid #FFD600; "
                "border-radius:3px; font-size:16px; min-width:28px; min-height:28px; padding:0; }"
                "QPushButton:hover { background:#5A4A00; }"
            )
        else:
            button.setStyleSheet(
                "QPushButton { background:#2A2830; color:#8E8B90; border:1px solid #36343B; "
                "border-radius:3px; font-size:16px; min-width:28px; min-height:28px; padding:0; }"
                "QPushButton:hover { background:#36343B; }"
            )

    def _toggle_bookmark(self, scene_id: int, checked: bool, button) -> None:
        if checked:
            for other_id, active in list(self._bookmarks.items()):
                if active and other_id != scene_id:
                    self._bookmarks[other_id] = False
                    card = self._cards.get(other_id)
                    if card is None:
                        continue
                    for child in card.findChildren(QPushButton):
                        if child.isCheckable() and child.text() == "🔖":
                            child.blockSignals(True)
                            child.setChecked(False)
                            child.blockSignals(False)
                            self._apply_bookmark_style(child, False)
        self._bookmarks[scene_id] = checked
        self._apply_bookmark_style(button, checked)
        path = self._output("dubbing_bookmark.yaml")
        if not path:
            return
        os.makedirs(os.path.dirname(path), exist_ok=True)
        Path(path).write_text(
            yaml.safe_dump({"bookmarked_scene": scene_id if checked else None}, allow_unicode=True),
            encoding="utf-8",
        )

    def goto_next_bookmark(self) -> None:
        marked = [scene_id for scene_id, active in self._bookmarks.items() if active]
        if not marked:
            return
        self._reveal_scene(marked[0])
        self._select_scene(marked[0])

    def play_from_current(self) -> None:
        if not self._editors:
            return
        scene_ids = self._scene_order()
        start = self._selected_sid if self._selected_sid in scene_ids else (scene_ids[0] if scene_ids else None)
        if start is None:
            return
        start_at = scene_ids.index(start)
        queue = [
            self._audio_path(scene_id)
            for scene_id in scene_ids[start_at:]
            if os.path.isfile(self._audio_path(scene_id))
        ]
        if not queue:
            self._status.setText("No audio files found from this scene onward.")
            return
        self._play_queue = queue
        self._play_index = 0
        self._set_play_button_active()
        self._play_watch.start()
        self._advance_playback()

    def _advance_playback(self) -> None:
        queue = getattr(self, "_play_queue", [])
        index = getattr(self, "_play_index", 0)
        if index >= len(queue):
            self.stop_playback()
            return
        path = queue[index]
        self._play_index = index + 1
        try:
            scene_id = int(os.path.basename(path).split("_")[1].split(".")[0])
            self._reveal_scene(scene_id)
            self._select_scene(scene_id)
            self._status.setText(f"Playing scene {scene_id}  ({index + 1}/{len(queue)})")
        except Exception:
            pass
        self._play_file(path, chain=True)

    def _set_play_button_active(self) -> None:
        self._play_btn.setText("⏹ Stop")
        try:
            self._play_btn.clicked.disconnect()
        except Exception:
            pass
        self._play_btn.clicked.connect(self.stop_playback)

    def _set_play_button_idle(self) -> None:
        self._play_btn.setText("▶ Play")
        try:
            self._play_btn.clicked.disconnect()
        except Exception:
            pass
        self._play_btn.clicked.connect(self.play_from_current)

    def _playback_running(self) -> bool:
        if self._play_switching or self._pause_timer.isActive():
            return True
        player = self._full_player
        if player is None:
            return False
        if player.playbackState() == QMediaPlayer.PlaybackState.PlayingState:
            return True
        return player.mediaStatus() in (
            QMediaPlayer.MediaStatus.LoadingMedia,
            QMediaPlayer.MediaStatus.BufferingMedia,
            QMediaPlayer.MediaStatus.StalledMedia,
        )

    def _recover_stopped_playback(self) -> None:
        """Put Play back when sequential playback is no longer running."""
        queue = getattr(self, "_play_queue", None) or []
        if not queue:
            self._play_watch.stop()
            if self._play_btn.text() != "▶ Play":
                self._set_play_button_idle()
            return
        if self._playback_running():
            return
        # The end-of-clip handler starts the pause or the next file on this
        # same turn. Check again after that handler has had a chance to run.
        QTimer.singleShot(50, self._finish_or_recover_playback)

    def _finish_or_recover_playback(self) -> None:
        if not getattr(self, "_play_queue", None):
            if self._play_btn.text() != "▶ Play":
                self._set_play_button_idle()
            return
        if self._playback_running():
            return
        self.stop_playback()

    def _play_file(self, path: str, chain: bool = False) -> None:
        if not path or not os.path.isfile(path):
            if chain:
                self.stop_playback()
            return
        if self._full_player is None:
            self._full_player = QMediaPlayer(self)
            self._full_audio = QAudioOutput(self)
            self._full_player.setAudioOutput(self._full_audio)
            self._full_audio.setVolume(1.0)
        try:
            self._full_player.playbackStateChanged.disconnect(self._on_playback_state)
        except Exception:
            pass
        # A redub replaces the same scene file. The player keeps the previous
        # audio unless the source is cleared before the new file is set.
        # Disconnect first: stop() reports StoppedState, and that must not
        # advance the queue while the next file is being opened.
        self._play_switching = True
        try:
            self._full_player.stop()
            self._full_player.setSource(QUrl())
            self._full_player.setSource(QUrl.fromLocalFile(os.path.abspath(path)))
            if chain:
                self._full_player.playbackStateChanged.connect(self._on_playback_state)
            self._full_player.play()
        finally:
            self._play_switching = False

    def _release_player(self) -> None:
        """Drop the open scene file so the next dub can replace it."""
        self._pause_timer.stop()
        self._play_watch.stop()
        player = self._full_player
        if player is not None:
            try:
                player.playbackStateChanged.disconnect(self._on_playback_state)
            except Exception:
                pass
            player.stop()
            player.setSource(QUrl())
        if getattr(self, "_play_queue", None) or self._play_btn.text() != "▶ Play":
            self._play_queue = []
            self._set_play_button_idle()

    def _on_playback_state(self, state) -> None:
        if self._play_switching:
            return
        if state != QMediaPlayer.PlaybackState.StoppedState:
            return
        if not getattr(self, "_play_queue", None):
            return
        from narration.paragraph_join import pause_before_next_ms
        wait = pause_before_next_ms(
            getattr(self, "_play_index", 0),
            len(getattr(self, "_play_queue", [])),
            self._paragraph_pause_ms(),
        )
        if wait > 0:
            self._pause_timer.start(wait)
            return
        self._advance_playback()

    def stop_playback(self) -> None:
        self._pause_timer.stop()
        self._play_watch.stop()
        if self._full_player is not None:
            try:
                self._full_player.playbackStateChanged.disconnect(self._on_playback_state)
            except Exception:
                pass
            self._full_player.stop()
        self._play_queue = []
        self._set_play_button_idle()
        self._status.setText("Playback stopped.")
