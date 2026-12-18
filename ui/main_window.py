import os
import json
import hashlib
import math
import re
import subprocess
import sys
from datetime import datetime
from pathlib import Path

import yaml

from utilis.project_paths import (
    DIR_DRAFT,
    DIR_DRAFT_CLIPS,
    DIR_FINAL_CLIPS,
    DIR_PREVIEW_IMAGES,
    ProjectLayout,
)

from PyQt6 import sip
from PyQt6.QtWidgets import (
    QMainWindow,
    QWidget,
    QVBoxLayout,
    QHBoxLayout,
    QGridLayout,
    QPushButton,
    QLabel,
    QFileDialog,
    QLineEdit,
    QComboBox,
    QProgressBar,
    QPlainTextEdit,
    QTabWidget,
    QFormLayout,
    QSpinBox,
    QDoubleSpinBox,
    QMessageBox,
    QInputDialog,
    QScrollArea,
    QSizePolicy,
    QStatusBar,
    QCheckBox,
    QSlider,
    QSplitter,
)
from PyQt6.QtWebEngineWidgets import QWebEngineView
from PyQt6.QtGui import QPixmap, QCursor, QKeySequence, QShortcut, QTextCharFormat, QColor, QSyntaxHighlighter, QPainter, QPen, QTextCursor, QFont
from PyQt6.QtCore import (Qt, pyqtSignal, QThread, QObject, QRect, QUrl,
                          QCoreApplication, QTimer, QEvent, QProcess,
                          QProcessEnvironment)
from ui.pipeline_controller import PipelineController
from ui.sleepy_panel import SleepyPanel
from ui.comfy_controller import ComfyController
from ui.widgets.workflow_selector import WorkflowSelector
from ui.widgets.node_editor_stub import NodeEditorStub
from ui.widgets.pipeline_status import PipelineStatus
from utilis.app_version import format_window_title, load_app_version
from utilis.config_loader import ConfigLoader


class _DualColorProgressBar(QProgressBar):
    """Progress bar whose percentage label switches from white to black at 50 %."""

    def paintEvent(self, event):
        super().paintEvent(event)
        if not self.isTextVisible():
            return
        text = self.text()
        if not text:
            return
        rect = self.rect()
        fill_ratio = (self.value() - self.minimum()) / max(self.maximum() - self.minimum(), 1)
        fill_px = int(rect.width() * fill_ratio)

        painter = QPainter(self)
        painter.setFont(self.font())

        # Left half (over the filled chunk) — black when >50 %, white when <=50 %
        if fill_ratio > 0.5:
            painter.setPen(QPen(Qt.GlobalColor.black))
        else:
            painter.setPen(QPen(QColor("#E6E1E5")))
        painter.drawText(rect, Qt.AlignmentFlag.AlignCenter, text)
        painter.end()


class _ClickableImageLabel(QLabel):
    clicked = pyqtSignal(str)  # emits the image file path

    def __init__(self, image_path: str, parent=None):
        super().__init__(parent)
        self._image_path = image_path
        self.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        self.setToolTip("Click to enlarge")

    def mousePressEvent(self, event):
        try:
            if event.button() == Qt.MouseButton.LeftButton:
                self.clicked.emit(self._image_path)
            super().mousePressEvent(event)
        except RuntimeError:
            # The label can be deleted mid-click if a background pipeline finishes
            # and rebuilds the grid while this click's dialog is still open/modal.
            pass


class _SpellHighlighter(QSyntaxHighlighter):
    """Underlines misspelled words in red using pyspellchecker."""

    _ITALIAN_ELISIONS = {
        "all", "bell", "c", "coll", "d", "dall", "dell", "gl", "l",
        "m", "n", "nell", "quest", "quell", "s", "senz", "sott", "sull", "t",
        "un",
    }

    # Path to the custom-words file (resolved relative to this source file's
    # grandparent directory, i.e. the repo root → config/).
    _CUSTOM_WORDS_PATH = os.path.join(
        os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))),
        "config", "spell_custom_words.txt",
    )
    _custom_words: set[str] = set()   # loaded once, shared by all instances

    @classmethod
    def _load_custom_words(cls) -> set[str]:
        """Read the custom word list and remove duplicate entries in place."""
        words: set[str] = set()
        try:
            path = Path(cls._CUSTOM_WORDS_PATH)
            lines = path.read_text(encoding="utf-8-sig").splitlines()
            cleaned_lines: list[str] = []
            for line in lines:
                word = line.split("#", 1)[0].strip()
                normalized = word.casefold()
                if word and normalized in words:
                    continue
                cleaned_lines.append(line)
                if word:
                    words.add(normalized)
            if cleaned_lines != lines:
                path.write_text("\n".join(cleaned_lines).rstrip() + "\n", encoding="utf-8")
        except FileNotFoundError:
            pass
        except Exception:
            pass
        return words

    @classmethod
    def add_custom_word(cls, word: str) -> bool:
        """Append a word to the custom dictionary; return False if it already exists."""
        normalized = word.strip().casefold()
        cls._custom_words = cls._load_custom_words()
        if not normalized or normalized in cls._custom_words:
            return False
        path = Path(cls._CUSTOM_WORDS_PATH)
        path.parent.mkdir(parents=True, exist_ok=True)
        needs_newline = path.exists() and path.stat().st_size > 0
        with path.open("a", encoding="utf-8") as fh:
            if needs_newline:
                with path.open("rb") as source:
                    source.seek(-1, os.SEEK_END)
                    if source.read(1) not in (b"\n", b"\r"):
                        fh.write("\n")
            fh.write(word.strip() + "\n")
        cls._custom_words.add(normalized)
        return True

    def __init__(self, parent, language: str = "it"):
        super().__init__(parent)
        self._fmt = QTextCharFormat()
        self._fmt.setUnderlineStyle(QTextCharFormat.UnderlineStyle.SpellCheckUnderline)
        self._fmt.setUnderlineColor(QColor("#FF5555"))
        self._checker = None
        # Load custom words once for the class
        if not _SpellHighlighter._custom_words:
            _SpellHighlighter._custom_words = _SpellHighlighter._load_custom_words()
        self.set_language(language)

    def set_language(self, language: str) -> None:
        try:
            from spellchecker import SpellChecker
            self._checker = SpellChecker(language=language)
            if _SpellHighlighter._custom_words:
                self._checker.word_frequency.load_words(_SpellHighlighter._custom_words)
        except Exception:
            self._checker = None
        self.rehighlight()

    def highlightBlock(self, text: str) -> None:
        if not self._checker or not text.strip():
            return
        import re
        for m in re.finditer(r"[A-Za-zÀ-ÖØ-öø-ÿ]+(?:['’][A-Za-zÀ-ÖØ-öø-ÿ]+)?", text):
            word = m.group()
            parts = re.split(r"['’]", word, maxsplit=1)
            checked_word = word
            offset = 0
            if len(parts) == 2 and parts[0].casefold() in self._ITALIAN_ELISIONS:
                checked_word = parts[1]
                offset = len(parts[0]) + 1
            if (checked_word.casefold() not in self._custom_words
                    and self._checker.unknown([checked_word])):
                self.setFormat(m.start() + offset, len(checked_word), self._fmt)


def _load_thumbnail(path: str, w: int, h: int) -> "QPixmap":
    """Load an image from *path* scaled to at most w×h without reading the full
    resolution into memory first.  Uses QImageReader's built-in scaled-read so
    only the required pixel data is decoded — much faster than QPixmap(path).scaled(…)
    for large source images."""
    from PyQt6.QtGui import QImageReader
    reader = QImageReader(path)
    reader.setAutoTransform(True)
    original = reader.size()
    if original.isValid() and not original.isEmpty():
        scaled = original.scaled(
            w, h,
            Qt.AspectRatioMode.KeepAspectRatio,
        )
        reader.setScaledSize(scaled)
    image = reader.read()
    return QPixmap.fromImage(image) if not image.isNull() else QPixmap()


_LIGHTBOX_THUMB_W = 180
_LIGHTBOX_THUMB_H = 102
_LIGHTBOX_THUMB_BATCH = 4


def lightbox_thumb_refresh_plan(loaded_mtime: dict, disk_mtime: dict) -> tuple:
    """How to refresh one scene's thumbnails after new stills are written.

    ("reload", names) when the filenames are unchanged and only some files were
    rewritten. ("rebuild", []) when images were added or removed, so the card
    widgets have to be recreated.
    """
    if set(loaded_mtime) != set(disk_mtime):
        return "rebuild", []
    changed = [
        name for name, mtime in disk_mtime.items()
        if loaded_mtime.get(name) != mtime
    ]
    return "reload", changed


class MainWindow(QMainWindow):
    _COMFY_WORKFLOW_MODELS = {
        "flux1_schnell_image.json": "schnell",
        "zimage_turbo_image.json": "zimage",
        "flux1_dev_image.json": "dev",
        "hidream_i1_dev_image.json": "hidream",
        "flux2_image.json": "flux2",
    }

    # Lightbox variant display/generation order (each model uses −1/base/+1 seeds)
    _LIGHTBOX_VARIANT_ORDER = [
        ("schnell_v1", "Schnell −1"),
        ("schnell_v2", "Schnell ●"),
        ("schnell_v3", "Schnell +1"),
        ("dev_v1",     "Dev −1"),
        ("dev_v2",     "Dev ●"),
        ("dev_v3",     "Dev +1"),
        ("hidream_v1", "HiDream −1"),
        ("hidream_v2", "HiDream ●"),
        ("hidream_v3", "HiDream +1"),
        ("flux2_v1",   "FLUX.2 -1"),
        ("flux2_v2",   "FLUX.2 base"),
        ("flux2_v3",   "FLUX.2 +1"),
    ]

    _BEATS_TEXT_SIZE_DEFAULT = 14
    _BEATS_TEXT_SIZE_MIN = 8
    _BEATS_TEXT_SIZE_MAX = 36
    _BEATS_FONT_SIZE_RE = re.compile(r"font-size:\s*\d+px")
    _UNSAVED_BUTTON_STYLE = (
        "QPushButton { background:#5B2026; color:#FFD7D9; border:1px solid #E73A4B; }"
        "QPushButton:hover { background:#7A2B33; }"
    )

    def __init__(self):
        super().__init__()

        self.resize(1100, 680)
        self.setMinimumWidth(1000)
        self.controller = PipelineController()
        self._window_title = format_window_title(
            load_app_version(self.controller.config_dir)
        )
        self.setWindowTitle(self._window_title)

        central = QWidget()
        layout = QVBoxLayout(central)

        self.tabs = QTabWidget()
        self.tabs.addTab(self._build_pipeline_tab(), "Pipeline")
        self.tabs.addTab(self._build_script_tab(), "Script")
        self.tabs.addTab(self._build_dubbing_tab(), "Dubbing")
        self.tabs.addTab(self._build_beats_tab(), "Beats")
        self.tabs.addTab(self._build_prompts_tab(), "Prompts")
        self.tabs.addTab(self._build_draft_tab(), "Preview Images")
        self.tabs.addTab(self._build_lightbox_tab(), "Lightbox")
        self.tabs.addTab(self._build_comfy_tab(), "Comfy lab")
        self.tabs.addTab(self._build_settings_tab(), "Settings")

        self.mode_tabs = QTabWidget()
        self.mode_tabs.setObjectName("modeTabs")
        self.mode_tabs.tabBar().setObjectName("modeTabBar")
        self.mode_tabs.addTab(self.tabs, "Main")
        self.sleepy_panel = SleepyPanel(self.controller)
        self.mode_tabs.addTab(self.sleepy_panel, "Clone")
        self.mode_tabs.currentChanged.connect(self._on_mode_changed)
        layout.addWidget(self.mode_tabs)

        self.setCentralWidget(central)

        # Status bar with Relaunch button
        status_bar = QStatusBar()
        self.setStatusBar(status_bar)
        btn_relaunch = QPushButton("⟳ Relaunch")
        btn_relaunch.setToolTip("Restart the application")
        btn_relaunch.clicked.connect(self._relaunch)
        status_bar.addPermanentWidget(btn_relaunch)

        self._apply_theme()
        self._wire_signals()

        def _ctrl_s():
            if self.mode_tabs.tabText(self.mode_tabs.currentIndex()) == "Clone":
                self.sleepy_panel.save_all()
                return
            tab_title = self.tabs.tabText(self.tabs.currentIndex())
            if tab_title == "Dubbing":
                self._dub_save()
            elif tab_title == "Beats":
                self._beats_save_notes()
            else:
                self._save_script()
        QShortcut(QKeySequence("Ctrl+S"), self).activated.connect(_ctrl_s)

        def _ctrl_b():
            if self.mode_tabs.tabText(self.mode_tabs.currentIndex()) == "Clone":
                titles = self.sleepy_panel.inner_tabs
                if titles.tabText(titles.currentIndex()) == "Dubbing":
                    self.sleepy_panel._dubbing.goto_next_bookmark()
                return
            tab_title = self.tabs.tabText(self.tabs.currentIndex())
            if tab_title == "Lightbox":
                self._lightbox_goto_bookmark()
            elif tab_title == "Dubbing":
                self._dub_goto_next_bookmark()
        QShortcut(QKeySequence("Ctrl+B"), self).activated.connect(_ctrl_b)

        def _ctrl_d():
            if self.mode_tabs.tabText(self.mode_tabs.currentIndex()) != "Clone":
                return
            titles = self.sleepy_panel.inner_tabs
            if titles.tabText(titles.currentIndex()) != "Dubbing":
                return
            self.sleepy_panel._dubbing.redub_selected()
        QShortcut(QKeySequence("Ctrl+D"), self).activated.connect(_ctrl_d)

        self._refresh_recent_projects(self.controller.get_recent_projects())
        self._load_settings_to_form(self.controller.load_settings())

        recent = self.controller.get_recent_projects()
        if recent:
            self.controller.set_project_path(recent[0])

    def _build_pipeline_tab(self) -> QWidget:
        page = QWidget()
        root = QVBoxLayout(page)

        project_row = QHBoxLayout()
        self.project_path_input = QLineEdit()
        self.project_path_input.setPlaceholderText("Select or create a project folder")
        btn_select_project = QPushButton("Browse")
        btn_select_project.clicked.connect(self.select_project)
        btn_open_project = QPushButton("Open Project File")
        btn_open_project.clicked.connect(self.open_project_file)
        btn_create_project = QPushButton("Create New Project")
        btn_create_project.clicked.connect(self.create_project)
        project_row.addWidget(QLabel("Project:"))
        project_row.addWidget(self.project_path_input, 1)
        project_row.addWidget(btn_select_project)
        project_row.addWidget(btn_open_project)
        project_row.addWidget(btn_create_project)

        recent_row = QHBoxLayout()
        self.recent_projects_combo = QComboBox()
        self.recent_projects_combo.setPlaceholderText("Recent projects")
        btn_use_recent = QPushButton("Use Selected")
        btn_use_recent.clicked.connect(self.use_recent_project)
        recent_row.addWidget(QLabel("Recent:"))
        recent_row.addWidget(self.recent_projects_combo, 1)
        recent_row.addWidget(btn_use_recent)

        self.pipeline_status_label = QLabel("Ready")
        self.pipeline_progress = _DualColorProgressBar()
        self.pipeline_progress.setRange(0, 100)
        self.pipeline_progress.setValue(0)

        # Individual stage buttons
        stages_row1 = QHBoxLayout()
        stages_row2 = QHBoxLayout()
        self._stage_btns: dict = {}
        stage_defs = [
            ("Create Preview Images",  "preview_images"),
            ("Create Preview Clips",   "preview_clips"),
            ("Create Preview Video",   "preview_video"),
            ("Create Lightbox Images", "final_images"),
            ("Create Final Clips",     "final_clips"),
            ("Create Final Video",     "final_video"),
        ]
        for i, (label, value) in enumerate(stage_defs):
            btn = QPushButton(label)
            btn.clicked.connect(lambda _checked, v=value: self.run_stage(v))
            btn.setMinimumWidth(110)
            self._stage_btns[value] = btn
            if i < 5:
                stages_row1.addWidget(btn)
            else:
                stages_row2.addWidget(btn)

        self.btn_cancel_pipeline = QPushButton("Cancel")
        self.btn_cancel_pipeline.setEnabled(False)
        self.btn_cancel_pipeline.clicked.connect(self.cancel_pipeline)
        stages_row2.addWidget(self.btn_cancel_pipeline)

        extras_row = QHBoxLayout()
        btn_clear_clips = QPushButton("🗑 Clear Final Clips")
        btn_clear_clips.setToolTip("Delete all files in output/final_clips/")
        btn_clear_clips.clicked.connect(self._clear_clips)
        btn_clear_draft = QPushButton("🗑 Clear Preview Images")
        btn_clear_draft.setToolTip("Delete images in output/preview_images/ so they are regenerated")
        btn_clear_draft.clicked.connect(self._clear_draft)
        btn_clear_preview_clips = QPushButton("🗑 Clear Preview Clips")
        btn_clear_preview_clips.setToolTip("Delete all files in output/draft_clips/")
        btn_clear_preview_clips.clicked.connect(self._clear_preview_clips)
        btn_clear_lightbox = QPushButton("🗑 Clear Lightbox")
        btn_clear_lightbox.setToolTip("Delete all generated images in output/lightbox/")
        btn_clear_lightbox.clicked.connect(self._clear_lightbox)
        extras_row.addStretch(1)
        extras_row.addWidget(btn_clear_draft)
        extras_row.addWidget(btn_clear_preview_clips)
        extras_row.addWidget(btn_clear_lightbox)
        extras_row.addWidget(btn_clear_clips)

        self.log_output = QPlainTextEdit()
        self.log_output.setReadOnly(True)
        self.log_output.setPlaceholderText("Pipeline logs will appear here")

        root.addLayout(project_row)
        root.addLayout(recent_row)
        root.addWidget(self.pipeline_status_label)
        root.addWidget(self.pipeline_progress)
        root.addLayout(stages_row1)
        root.addLayout(stages_row2)
        root.addLayout(extras_row)
        root.addWidget(self.log_output, 1)
        return page

    def _build_comfy_tab(self) -> QWidget:
        workflows_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "workflows")
        config_dir = os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "config")
        comfy_config = ConfigLoader(config_dir).load(
            "comfy.yaml", default={"host": "127.0.0.1", "port": 8188}
        )
        comfy_host = comfy_config.get("host", "127.0.0.1")
        comfy_port = int(comfy_config.get("port", 8188))
        self._comfy_base_url = f"http://{comfy_host}:{comfy_port}"
        self._comfy_install_dir = str(comfy_config.get("install_dir", ""))
        self._comfy_python_executable = str(comfy_config.get("python_executable", ""))
        self._comfy_snapshots_dir = os.path.join(config_dir, "comfy_snapshots")
        self._comfy_maintenance_process = None
        self.comfy_controller = ComfyController(workflows_dir, host=comfy_host, port=comfy_port)

        tab = QWidget()
        outer_layout = QVBoxLayout(tab)

        splitter = QSplitter(Qt.Orientation.Horizontal)

        left_panel = QWidget()
        layout = QVBoxLayout(left_panel)

        default_workflow = str(comfy_config.get("default_workflow", "zimage_turbo_image.json"))
        from comfy_bridge.graphs import lab_workflow_choices
        self.comfy_workflow_selector = WorkflowSelector(
            workflows_dir,
            default_workflow=default_workflow,
            choices=lab_workflow_choices(),
        )
        self.comfy_status = PipelineStatus()
        lab_note = QLabel(
            "Lab: send a graph to the ComfyUI server. Video stills are generated "
            "from the Pipeline tab. This tab does not lock beats or prompts."
        )
        lab_note.setWordWrap(True)

        parameter_form = QFormLayout()
        self.comfy_prompt_input = QPlainTextEdit()
        self.comfy_prompt_input.setPlaceholderText("Prompt used by Run Workflow and the canvas")
        self.comfy_prompt_input.setMaximumHeight(90)
        self.comfy_seed_input = QSpinBox()
        self.comfy_seed_input.setRange(0, 2147483647)
        self.comfy_width_input = QSpinBox()
        self.comfy_width_input.setRange(64, 4096)
        self.comfy_width_input.setSingleStep(64)
        self.comfy_height_input = QSpinBox()
        self.comfy_height_input.setRange(64, 4096)
        self.comfy_height_input.setSingleStep(64)
        self.comfy_steps_input = QSpinBox()
        self.comfy_steps_input.setRange(1, 200)
        self.comfy_guidance_input = QDoubleSpinBox()
        self.comfy_guidance_input.setRange(0.0, 30.0)
        self.comfy_guidance_input.setDecimals(2)
        self.comfy_guidance_input.setSingleStep(0.25)
        self.comfy_sampler_input = QComboBox()
        self.comfy_sampler_input.addItems([
            "euler", "res_multistep", "dpmpp_sde", "euler_ancestral",
            "lcm", "dpmpp_2m", "dpmpp_2m_sde", "heun", "uni_pc",
        ])
        self.comfy_scheduler_input = QComboBox()
        self.comfy_scheduler_input.addItems([
            "normal", "simple", "beta", "karras", "exponential", "sgm_uniform"
        ])
        self.comfy_shift_input = QDoubleSpinBox()
        self.comfy_shift_input.setRange(0.0, 100.0)
        self.comfy_shift_input.setDecimals(2)
        self.comfy_shift_input.setSingleStep(0.25)
        parameter_form.addRow("Prompt", self.comfy_prompt_input)
        parameter_form.addRow("Seed", self.comfy_seed_input)
        parameter_form.addRow("Width", self.comfy_width_input)
        parameter_form.addRow("Height", self.comfy_height_input)
        parameter_form.addRow("Steps", self.comfy_steps_input)
        parameter_form.addRow("Guidance", self.comfy_guidance_input)
        parameter_form.addRow("Sampler", self.comfy_sampler_input)
        parameter_form.addRow("Scheduler", self.comfy_scheduler_input)
        parameter_form.addRow("Shift", self.comfy_shift_input)

        run_row = QHBoxLayout()
        self.comfy_run_button = QPushButton("Run Workflow")
        self.comfy_apply_button = QPushButton("Apply to Canvas")
        self.comfy_apply_api_button = QPushButton("Apply to API")
        self.comfy_apply_api_button.setToolTip(
            "Replace the selected Qt API workflow with the current canvas graph"
        )
        self.comfy_cancel_button = QPushButton("Cancel")
        self.comfy_check_button = QPushButton("Check Connection")
        run_row.addWidget(self.comfy_run_button)
        run_row.addWidget(self.comfy_apply_button)
        run_row.addWidget(self.comfy_apply_api_button)
        run_row.addWidget(self.comfy_cancel_button)
        run_row.addWidget(self.comfy_check_button)

        snapshot_row = QHBoxLayout()
        self.comfy_save_snapshot_button = QPushButton("Save Snapshot")
        self.comfy_save_snapshot_button.setToolTip(
            "Record ComfyUI, custom-node, VID-node, and Python package versions"
        )
        self.comfy_load_snapshot_button = QPushButton("Load Snapshot")
        self.comfy_load_snapshot_button.setToolTip(
            "Restore ComfyUI, custom nodes, and recorded Python package versions"
        )
        snapshot_row.addWidget(self.comfy_save_snapshot_button)
        snapshot_row.addWidget(self.comfy_load_snapshot_button)

        layout.addWidget(lab_note)
        layout.addWidget(self.comfy_workflow_selector)
        layout.addLayout(parameter_form)
        layout.addLayout(run_row)
        layout.addLayout(snapshot_row)
        layout.addWidget(self.comfy_status, 1)

        # Embedded ComfyUI web interface, so the node graph lives inside the app
        self.comfy_web_view = QWebEngineView()
        self.comfy_web_view.setUrl(QUrl(self._comfy_base_url))
        self.comfy_web_view.loadFinished.connect(
            lambda loaded: self._load_comfy_workflow_canvas(
                self.comfy_workflow_selector.selected_workflow()
            ) if loaded else None
        )
        btn_reload_comfy_ui = QPushButton("Reload ComfyUI Page")
        btn_reload_comfy_ui.clicked.connect(
            lambda: self.comfy_web_view.setUrl(QUrl(self._comfy_base_url))
        )
        right_panel = QWidget()
        right_layout = QVBoxLayout(right_panel)
        right_layout.setContentsMargins(0, 0, 0, 0)
        right_layout.addWidget(btn_reload_comfy_ui)
        right_layout.addWidget(self.comfy_web_view, 1)

        splitter.addWidget(left_panel)
        splitter.addWidget(right_panel)
        splitter.setStretchFactor(0, 1)
        splitter.setStretchFactor(1, 3)
        outer_layout.addWidget(splitter)

        self.comfy_check_button.clicked.connect(self.comfy_controller.check_connection)
        self.comfy_save_snapshot_button.clicked.connect(self._save_comfy_snapshot)
        self.comfy_load_snapshot_button.clicked.connect(self._load_comfy_snapshot)
        self.comfy_workflow_selector.workflow_selected.connect(
            self._on_comfy_workflow_selected
        )
        self.comfy_run_button.clicked.connect(
            self._run_comfy_workflow
        )
        self.comfy_apply_button.clicked.connect(
            self._apply_comfy_params_to_canvas
        )
        self.comfy_apply_api_button.clicked.connect(self._apply_comfy_canvas_to_api)
        self.comfy_cancel_button.clicked.connect(self.comfy_controller.cancel)
        self.comfy_controller.connection_changed.connect(self.comfy_status.set_connected)
        self.comfy_controller.progress.connect(self.comfy_status.set_progress)
        self.comfy_controller.finished.connect(
            lambda result: self.comfy_status.append_log(f"Finished: {result.get('images', [])}")
        )
        self.comfy_controller.failed.connect(lambda err: self.comfy_status.append_log(f"Error: {err}"))

        self._load_comfy_parameter_controls(
            self.comfy_workflow_selector.selected_workflow()
        )

        return tab

    def _comfy_workflow_params(self) -> dict:
        return {
            "prompt": self.comfy_prompt_input.toPlainText().strip(),
            "seed": self.comfy_seed_input.value(),
            "width": self.comfy_width_input.value(),
            "height": self.comfy_height_input.value(),
            "steps": self.comfy_steps_input.value(),
            "guidance": self.comfy_guidance_input.value(),
            "sampler": self.comfy_sampler_input.currentText(),
            "scheduler": self.comfy_scheduler_input.currentText(),
            "shift": self.comfy_shift_input.value(),
            "filename_prefix": "vid/manual",
        }

    def _load_comfy_parameter_controls(self, workflow_name: str) -> None:
        model_key = self._COMFY_WORKFLOW_MODELS.get(workflow_name)
        config = self.controller.config
        self.comfy_seed_input.setValue(int(config.get("seed", 42)))
        self.comfy_width_input.setValue(int(config.get("image_width", 1344)))
        self.comfy_height_input.setValue(int(config.get("image_height", 768)))
        if model_key:
            defaults = {
                "schnell": (4, 0.0),
                "zimage": (9, 0.0),
                "dev": (20, 3.5),
                "hidream": (28, 1.5),
                "flux2": (4, 1.0),
            }
            default_steps, default_guidance = defaults[model_key]
            self.comfy_steps_input.setValue(
                int(config.get(f"{model_key}_steps", default_steps))
            )
            self.comfy_guidance_input.setValue(
                float(config.get(f"{model_key}_guidance", default_guidance))
            )
            sampler_default = "res_multistep" if model_key == "zimage" else "euler"
            scheduler_default = "simple" if model_key == "zimage" else "normal"
            shift_default = 6.0 if model_key == "hidream" else 3.0
            self.comfy_sampler_input.setCurrentText(
                str(config.get(f"{model_key}_sampler", sampler_default))
            )
            self.comfy_scheduler_input.setCurrentText(
                str(config.get(f"{model_key}_scheduler", scheduler_default))
            )
            self.comfy_shift_input.setValue(
                float(config.get(f"{model_key}_shift", shift_default))
            )
        self.comfy_guidance_input.setEnabled(
            self._workflow_uses_param(workflow_name, "guidance")
        )
        self.comfy_sampler_input.setEnabled(self._workflow_uses_param(workflow_name, "sampler"))
        self.comfy_scheduler_input.setEnabled(
            self._workflow_uses_param(workflow_name, "scheduler")
        )
        self.comfy_shift_input.setEnabled(self._workflow_uses_param(workflow_name, "shift"))

    def _workflow_uses_param(self, workflow_name: str, param_name: str) -> bool:
        try:
            graph = self.comfy_controller.load_workflow(workflow_name)
        except Exception:
            return False
        return f"@{param_name}" in json.dumps(graph)

    def _save_comfy_parameter_controls(self) -> None:
        workflow_name = self.comfy_workflow_selector.selected_workflow()
        model_key = self._COMFY_WORKFLOW_MODELS.get(workflow_name)
        params = self._comfy_workflow_params()
        self.controller.config.update({
            "seed": params["seed"],
            "image_width": params["width"],
            "image_height": params["height"],
        })
        if model_key:
            self.controller.config[f"{model_key}_steps"] = params["steps"]
            self.controller.config[f"{model_key}_guidance"] = params["guidance"]
            self.controller.config[f"{model_key}_sampler"] = params["sampler"]
            self.controller.config[f"{model_key}_scheduler"] = params["scheduler"]
            self.controller.config[f"{model_key}_shift"] = params["shift"]
        self.controller.config_loader.save_settings(self.controller.config)

    def _on_comfy_workflow_selected(self, workflow_name: str) -> None:
        self._load_comfy_parameter_controls(workflow_name)
        self._load_comfy_workflow_canvas(workflow_name)

    def _run_comfy_workflow(self) -> None:
        self._save_comfy_parameter_controls()
        workflow_name = self.comfy_workflow_selector.selected_workflow()
        from comfy_bridge.graphs import spec_for_filename
        spec = spec_for_filename(workflow_name)
        if spec is not None and spec.role == "compatibility":
            self.comfy_status.append_log(
                "This graph is the frozen VID stage loop (Comfy → Python → Comfy). "
                "Generate video stills from the Pipeline tab."
            )
        elif spec is not None and spec.role == "lab":
            self.comfy_status.append_log(f"Lab graph: {spec.display_name}")
        self.comfy_controller.run_workflow(
            workflow_name,
            self._comfy_workflow_params(),
        )

    def _apply_comfy_params_to_canvas(self) -> None:
        workflow_name = self.comfy_workflow_selector.selected_workflow()
        try:
            graph = self.comfy_controller.prepare_workflow(
                workflow_name, self._comfy_workflow_params()
            )
        except Exception as exc:
            self.comfy_status.append_log(f"Cannot apply parameters: {exc}")
            return

        graph_json = json.dumps(graph, ensure_ascii=True)
        app_module_json = json.dumps(f"{self._comfy_base_url}/scripts/app.js")
        script = f"""
            (() => {{
                window.__vidParameterApplyResult = {{ pending: true }};
                (async () => {{
                    try {{
                        const module = await import({app_module_json});
                        const app = module.app;
                        if (!app?.graph) throw new Error('ComfyUI graph is not initialized');
                        const apiGraph = {graph_json};
                        let updated = 0;
                        const missingNodes = [];
                        for (const [nodeId, apiNode] of Object.entries(apiGraph)) {{
                            const canvasNode = app.graph.getNodeById(Number(nodeId))
                                || app.graph.getNodeById(nodeId);
                            if (!canvasNode) {{
                                missingNodes.push(nodeId);
                                continue;
                            }}
                            for (const [inputName, value] of Object.entries(apiNode.inputs || {{}})) {{
                                if (value !== null && typeof value === 'object') continue;
                                const widget = (canvasNode.widgets || []).find(
                                    item => item.name === inputName
                                );
                                if (!widget) continue;
                                widget.value = value;
                                if (typeof widget.callback === 'function') {{
                                    widget.callback(value, app.canvas, canvasNode, widget);
                                }}
                                if (inputName === 'seed' || inputName === 'noise_seed') {{
                                    const control = (widget.linkedWidgets || []).find(
                                        item => item.name === 'control_after_generate'
                                    ) || (canvasNode.widgets || []).find(
                                        item => item.name === 'control_after_generate'
                                    );
                                    if (control) control.value = 'fixed';
                                }}
                                updated += 1;
                            }}
                        }}
                        app.graph.setDirtyCanvas(true, true);
                        window.__vidParameterApplyResult = {{ ok: true, updated, missingNodes }};
                    }} catch (error) {{
                        window.__vidParameterApplyResult = {{
                            ok: false,
                            error: error?.stack || error?.message || String(error)
                        }};
                    }}
                }})();
                return true;
            }})()
        """

        def _started(started) -> None:
            if not started:
                self.comfy_status.append_log(
                    f"Canvas parameter update failed for {workflow_name}: JavaScript did not start"
                )
                return
            attempts = 0

            def _poll() -> None:
                nonlocal attempts
                attempts += 1
                self.comfy_web_view.page().runJavaScript(
                    "window.__vidParameterApplyResult || null", _applied
                )

            def _applied(result) -> None:
                if isinstance(result, dict) and result.get("pending"):
                    if attempts < 100:
                        QTimer.singleShot(100, _poll)
                    else:
                        self.comfy_status.append_log(
                            f"Canvas parameter update failed for {workflow_name}: frontend timed out"
                        )
                    return
                self._finish_comfy_parameter_apply(workflow_name, result)

            _poll()

        self.comfy_web_view.page().runJavaScript(script, _started)

    def _finish_comfy_parameter_apply(self, workflow_name: str, result) -> None:
            if not isinstance(result, dict) or not result.get("ok"):
                error = result.get("error") if isinstance(result, dict) else result
                self.comfy_status.append_log(
                    f"Canvas parameter update failed for {workflow_name}: "
                    f"{error or 'frontend returned no result'}"
                )
                return
            missing_nodes = result.get("missingNodes") or []
            if missing_nodes:
                self.comfy_status.append_log(
                    f"Canvas layout does not match {workflow_name}; select the workflow "
                    "again to reload its graph."
                )
                return
            self._save_comfy_parameter_controls()
            self.comfy_status.append_log(
                f"Applied {result.get('updated', 0)} parameters without changing canvas layout"
            )

    def _apply_comfy_canvas_to_api(self) -> None:
        workflow_name = self.comfy_workflow_selector.selected_workflow()
        answer = QMessageBox.question(
            self,
            "Replace API workflow",
            f"Replace {workflow_name} with the current ComfyUI canvas?\n\n"
            "The existing file will be backed up with a .bak suffix.",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return

        app_module_json = json.dumps(f"{self._comfy_base_url}/scripts/app.js")
        script = f"""
            (() => {{
                window.__vidWorkflowExportResult = {{ pending: true }};
                (async () => {{
                    try {{
                        const module = await import({app_module_json});
                        const result = await module.app.graphToPrompt();
                        if (!result || !result.output) {{
                            throw new Error('ComfyUI graphToPrompt returned no API output');
                        }}
                        window.__vidWorkflowExportResult = {{
                            ok: true,
                            graph: result.output
                        }};
                    }} catch (error) {{
                        window.__vidWorkflowExportResult = {{
                            ok: false,
                            error: error?.stack || error?.message || String(error)
                        }};
                    }}
                }})();
                return true;
            }})()
        """

        def _started(started) -> None:
            if not started:
                self.comfy_status.append_log(
                    f"API save failed for {workflow_name}: JavaScript did not start"
                )
                return
            attempts = 0

            def _poll() -> None:
                nonlocal attempts
                attempts += 1
                self.comfy_web_view.page().runJavaScript(
                    "window.__vidWorkflowExportResult || null", _ready
                )

            def _ready(result) -> None:
                if isinstance(result, dict) and result.get("pending"):
                    if attempts < 100:
                        QTimer.singleShot(100, _poll)
                    else:
                        self.comfy_status.append_log(
                            f"API save failed for {workflow_name}: frontend timed out"
                        )
                    return
                if not isinstance(result, dict) or not result.get("ok"):
                    error = result.get("error") if isinstance(result, dict) else result
                    self.comfy_status.append_log(
                        f"API save failed for {workflow_name}: "
                        f"{error or 'frontend returned no result'}"
                    )
                    return
                try:
                    backup_path, parameter_values = self.comfy_controller.save_canvas_workflow(
                        workflow_name, result["graph"]
                    )
                except Exception as exc:
                    self.comfy_status.append_log(
                        f"API save failed for {workflow_name}: {exc}"
                    )
                    return
                controls = {
                    "prompt": self.comfy_prompt_input.setPlainText,
                    "seed": self.comfy_seed_input.setValue,
                    "width": self.comfy_width_input.setValue,
                    "height": self.comfy_height_input.setValue,
                    "steps": self.comfy_steps_input.setValue,
                    "guidance": self.comfy_guidance_input.setValue,
                    "sampler": self.comfy_sampler_input.setCurrentText,
                    "scheduler": self.comfy_scheduler_input.setCurrentText,
                    "shift": self.comfy_shift_input.setValue,
                }
                for key, value in parameter_values.items():
                    setter = controls.get(key)
                    if setter is not None:
                        setter(value)
                self._save_comfy_parameter_controls()
                self.comfy_status.append_log(
                    f"Applied canvas to API: {workflow_name} "
                    f"(backup: {os.path.basename(backup_path)})"
                )

            _poll()

        self.comfy_web_view.page().runJavaScript(script, _started)

    def _comfy_manager_cli(self) -> str:
        return os.path.join(
            self._comfy_install_dir, "custom_nodes", "ComfyUI-Manager", "cm-cli.py"
        )

    def _set_comfy_maintenance_enabled(self, enabled: bool) -> None:
        self.comfy_save_snapshot_button.setEnabled(enabled)
        self.comfy_load_snapshot_button.setEnabled(enabled)

    def _dirty_comfy_repositories(self) -> list:
        repositories = [("ComfyUI", self._comfy_install_dir)]
        custom_nodes_root = os.path.join(self._comfy_install_dir, "custom_nodes")
        if os.path.isdir(custom_nodes_root):
            for entry in os.scandir(custom_nodes_root):
                if entry.is_dir(follow_symlinks=False) and os.path.isdir(
                        os.path.join(entry.path, ".git")):
                    repositories.append((entry.name, entry.path))
        dirty = []
        for name, path in repositories:
            result = subprocess.run(
                ["git", "-C", path, "status", "--porcelain=v1"],
                capture_output=True, text=True, check=False,
            )
            if result.returncode != 0 or result.stdout.strip():
                dirty.append(name)
        return dirty

    def _run_comfy_manager(self, arguments: list, on_success) -> None:
        if self._comfy_maintenance_process is not None:
            QMessageBox.information(
                self, "ComfyUI maintenance", "A snapshot operation is already running."
            )
            return
        cli_path = self._comfy_manager_cli()
        if not os.path.isfile(cli_path) or not os.path.isfile(self._comfy_python_executable):
            QMessageBox.warning(
                self, "ComfyUI Manager unavailable",
                "Check install_dir and python_executable in config/comfy.yaml."
            )
            return

        process = QProcess(self)
        process.setProgram(self._comfy_python_executable)
        process.setArguments([cli_path, *arguments])
        process.setWorkingDirectory(self._comfy_install_dir)
        environment = QProcessEnvironment.systemEnvironment()
        environment.insert("COMFYUI_PATH", self._comfy_install_dir)
        process.setProcessEnvironment(environment)
        process.setProcessChannelMode(QProcess.ProcessChannelMode.MergedChannels)
        self._comfy_maintenance_process = process
        self._set_comfy_maintenance_enabled(False)

        def _read_output() -> None:
            output = bytes(process.readAllStandardOutput()).decode("utf-8", errors="replace")
            for line in output.splitlines():
                if line.strip():
                    self.comfy_status.append_log(line.strip())

        def _finished(exit_code: int, _exit_status) -> None:
            _read_output()
            self._comfy_maintenance_process = None
            self._set_comfy_maintenance_enabled(True)
            if exit_code == 0:
                on_success()
            else:
                QMessageBox.warning(
                    self, "ComfyUI maintenance failed",
                    f"ComfyUI Manager exited with code {exit_code}. See the ComfyUI log."
                )
            process.deleteLater()

        process.readyReadStandardOutput.connect(_read_output)
        process.finished.connect(_finished)
        process.errorOccurred.connect(
            lambda error: self.comfy_status.append_log(f"Snapshot process error: {error}")
        )
        process.start()

    def _vid_snapshot_metadata(self) -> dict:
        source_root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        node_root = os.path.join(source_root, "comfy_nodes", "vid_pipeline")
        custom_nodes_root = os.path.join(self._comfy_install_dir, "custom_nodes")

        def _git(*arguments: str) -> str:
            result = subprocess.run(
                ["git", "-C", source_root, *arguments],
                capture_output=True, text=True, check=False,
            )
            return result.stdout.strip() if result.returncode == 0 else ""

        hashes = {}
        for path in sorted(Path(node_root).rglob("*.py")):
            relative = path.relative_to(node_root).as_posix()
            hashes[relative] = hashlib.sha256(path.read_bytes()).hexdigest()
        standalone_hashes = {}
        if os.path.isdir(custom_nodes_root):
            for path in sorted(Path(custom_nodes_root).glob("*.py")):
                standalone_hashes[path.name] = hashlib.sha256(path.read_bytes()).hexdigest()
        return {
            "source_root": source_root,
            "git_commit": _git("rev-parse", "HEAD"),
            "git_dirty": bool(_git("status", "--porcelain=v1")),
            "junction_target": node_root,
            "python_file_sha256": hashes,
            "standalone_custom_node_sha256": standalone_hashes,
        }

    def _save_comfy_snapshot(self) -> None:
        dirty = self._dirty_comfy_repositories()
        if dirty:
            QMessageBox.warning(
                self, "Snapshot blocked",
                "Commit or discard local changes before saving an exact snapshot:\n"
                + "\n".join(f"- {name}" for name in dirty),
            )
            return
        os.makedirs(self._comfy_snapshots_dir, exist_ok=True)
        default_name = f"comfy-{datetime.now().strftime('%Y%m%d-%H%M%S')}.json"
        snapshot_path, _filter = QFileDialog.getSaveFileName(
            self, "Save ComfyUI Snapshot",
            os.path.join(self._comfy_snapshots_dir, default_name),
            "JSON snapshot (*.json)",
        )
        if not snapshot_path:
            return
        if not snapshot_path.lower().endswith(".json"):
            snapshot_path += ".json"
        self.comfy_status.append_log(f"Saving full snapshot: {snapshot_path}")

        def _saved() -> None:
            try:
                snapshot = json.loads(Path(snapshot_path).read_text(encoding="utf-8"))
                snapshot["vid_application"] = self._vid_snapshot_metadata()
                Path(snapshot_path).write_text(
                    json.dumps(snapshot, indent=4, ensure_ascii=True) + "\n",
                    encoding="utf-8",
                )
            except Exception as exc:
                QMessageBox.warning(
                    self, "Snapshot metadata failed",
                    f"Manager saved its snapshot, but VID metadata could not be added:\n{exc}"
                )
                return
            self.comfy_status.append_log(f"Snapshot saved: {snapshot_path}")
            QMessageBox.information(self, "Snapshot saved", snapshot_path)

        self._run_comfy_manager(
            ["save-snapshot", "--output", snapshot_path, "--full-snapshot"], _saved
        )

    def _load_comfy_snapshot(self) -> None:
        dirty = self._dirty_comfy_repositories()
        if dirty:
            QMessageBox.warning(
                self, "Restore blocked",
                "Restore could overwrite local changes. Clean these repositories first:\n"
                + "\n".join(f"- {name}" for name in dirty),
            )
            return
        snapshot_path, _filter = QFileDialog.getOpenFileName(
            self, "Load ComfyUI Snapshot", self._comfy_snapshots_dir,
            "Snapshot files (*.json *.yaml *.yml)",
        )
        if not snapshot_path:
            return
        reply = QMessageBox.warning(
            self, "Restore ComfyUI snapshot",
            "This will check out recorded ComfyUI/custom-node revisions and reinstall "
            "recorded Python package versions. Close active jobs first. A full application "
            "restart is required afterward.\n\nContinue?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        self.comfy_status.append_log(f"Restoring snapshot: {snapshot_path}")

        def _restored() -> None:
            warnings = []
            try:
                snapshot = json.loads(Path(snapshot_path).read_text(encoding="utf-8"))
                recorded = snapshot.get("vid_application", {})
                current = self._vid_snapshot_metadata()
                if recorded and recorded.get("git_commit") != current.get("git_commit"):
                    warnings.append(
                        "The snapshot belongs to a different VID application commit. "
                        "Application source was not changed automatically."
                    )
                if recorded and recorded.get("python_file_sha256") != current.get("python_file_sha256"):
                    warnings.append(
                        "The application-owned vid_pipeline node files differ from the snapshot."
                    )
                if (recorded and recorded.get("standalone_custom_node_sha256")
                        != current.get("standalone_custom_node_sha256")):
                    warnings.append(
                        "One or more standalone custom-node files differ from the snapshot."
                    )
            except Exception as exc:
                warnings.append(f"Could not verify VID snapshot metadata: {exc}")
            message = "Snapshot restored. Fully exit and restart launch_with_comfy.py."
            if warnings:
                message += "\n\n" + "\n".join(warnings)
            self.comfy_status.append_log(message)
            QMessageBox.information(self, "Snapshot restored", message)

        self._run_comfy_manager(
            [
                "restore-snapshot", snapshot_path,
                "--pip-non-url", "--pip-non-local-url",
            ],
            _restored,
        )

    def _load_comfy_workflow_canvas(self, workflow_name: str) -> None:
        if not workflow_name or not hasattr(self, "comfy_web_view"):
            return
        if self.comfy_web_view.url().scheme() not in ("http", "https"):
            return
        try:
            graph = self.comfy_controller.prepare_workflow(
                workflow_name, self._comfy_workflow_params()
            )
        except Exception as exc:
            self.comfy_status.append_log(f"Cannot load {workflow_name}: {exc}")
            return

        canvas_graph = graph
        if not isinstance(graph.get("nodes"), list):
            canvas_graph = {
                node_id: node
                for node_id, node in graph.items()
                if isinstance(node, dict) and node.get("class_type")
            }
        graph_json = json.dumps(canvas_graph, ensure_ascii=True)
        name_json = json.dumps(workflow_name, ensure_ascii=True)
        app_module_json = json.dumps(f"{self._comfy_base_url}/scripts/app.js")
        script = f"""
            (() => {{
                window.__vidWorkflowLoadResult = {{ pending: true }};
                (async () => {{
                try {{
                    const graph = {graph_json};
                    const workflowName = {name_json};
                    let comfyApp = window.app;
                    if (!comfyApp) {{
                        const module = await import({app_module_json});
                        comfyApp = module.app;
                    }}
                    if (!comfyApp) throw new Error('ComfyUI app is not available');

                    const deadline = Date.now() + 30000;
                    while (!comfyApp.graph || !comfyApp.canvas) {{
                        if (Date.now() >= deadline) {{
                            throw new Error('ComfyUI canvas did not initialize within 30 seconds');
                        }}
                        await new Promise(resolve => setTimeout(resolve, 100));
                    }}

                    if (Array.isArray(graph.nodes)) {{
                        await comfyApp.loadGraphData(graph);
                    }} else if (typeof comfyApp.handleFile === 'function') {{
                        const file = new File(
                            [JSON.stringify(graph)], workflowName,
                            {{ type: 'application/json' }}
                        );
                        await comfyApp.handleFile(file);
                    }} else if (typeof comfyApp.loadApiJson === 'function') {{
                        await comfyApp.loadApiJson(graph);
                    }} else {{
                        throw new Error('This ComfyUI frontend cannot import API workflow JSON');
                    }}
                    window.__vidWorkflowLoadResult = {{ ok: true }};
                }} catch (error) {{
                    window.__vidWorkflowLoadResult = {{
                        ok: false,
                        error: error?.stack || error?.message || String(error)
                    }};
                }}
                }})();
                return true;
            }})()
        """

        def _loaded(started) -> None:
            if not started:
                self.comfy_status.append_log(
                    f"Canvas load failed for {workflow_name}: JavaScript did not start"
                )
                return
            attempts = 0

            def _poll_result() -> None:
                nonlocal attempts
                attempts += 1
                self.comfy_web_view.page().runJavaScript(
                    "window.__vidWorkflowLoadResult || null",
                    _result_ready,
                )

            def _result_ready(result) -> None:
                if isinstance(result, dict) and result.get("pending"):
                    if attempts < 350:
                        QTimer.singleShot(100, _poll_result)
                    else:
                        self.comfy_status.append_log(
                            f"Canvas load failed for {workflow_name}: frontend timed out"
                        )
                    return
                if isinstance(result, dict) and result.get("ok"):
                    self.comfy_status.append_log(f"Loaded on canvas: {workflow_name}")
                    return
                error = result.get("error") if isinstance(result, dict) else result
                self.comfy_status.append_log(
                    f"Canvas load failed for {workflow_name}: "
                    f"{error or 'frontend returned no result'}"
                )

            _poll_result()

        self.comfy_web_view.page().runJavaScript(script, _loaded)

    def _build_settings_tab(self) -> QWidget:
        outer = QWidget()
        outer_layout = QVBoxLayout(outer)
        outer_layout.setContentsMargins(0, 0, 0, 0)
        outer_layout.setSpacing(0)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        page = QWidget()
        root = QVBoxLayout(page)
        scroll.setWidget(page)
        outer_layout.addWidget(scroll, 1)

        form = QFormLayout()

        from prompts.style_presets import STYLE_PRESETS
        self.style_preset_input = QComboBox()
        self.style_preset_input.addItems(list(STYLE_PRESETS.keys()))

        self.aspect_ratio_input = QComboBox()
        self.aspect_ratio_input.addItems(["16:9", "9:16", "1:1", "4:3", "21:9"])

        self.seed_input = QSpinBox()
        self.seed_input.setRange(0, 2147483647)

        self.fps_input = QSpinBox()
        self.fps_input.setRange(1, 120)

        self.scene_split_method_input = QComboBox()
        self.scene_split_method_input.addItems(["paragraph", "sentence", "semantic", "timed"])

        self.min_sentence_length_input = QSpinBox()
        self.min_sentence_length_input.setRange(1, 500)

        self.sdxl_model_input = QLineEdit()
        self.flux_dev_model_input = QLineEdit()
        self.flux_schnell_model_input = QLineEdit()
        self.flux2_model_input = QLineEdit()
        self.svd_model_input = QLineEdit()

        from images.image_generator import MODEL_TYPES
        self.image_model_input = QComboBox()
        for key, label in MODEL_TYPES.items():
            self.image_model_input.addItem(label, key)
        self.image_model_input.setToolTip("Image generation model architecture")

        self.clip_engine_input = QComboBox()
        self.clip_engine_input.addItems(["ken_burns", "svd"])
        self.clip_engine_input.setToolTip(
            "ken_burns: CPU-only pan/zoom effect (fast, no VRAM)\n"
            "svd: Stable Video Diffusion (GPU, slow, more realistic motion)"
        )

        self.ken_burns_motion_input = QComboBox()
        self.ken_burns_motion_input.addItems(["static", "auto"])
        self.ken_burns_motion_input.setToolTip(
            "static: image is held perfectly still (no zoom or pan)\n"
            "auto: each clip pans only left or only right (adjacent clips\n"
            "alternate direction) with a slight zoom-in"
        )

        self.decode_chunk_size_input = QSpinBox()
        self.decode_chunk_size_input.setRange(1, 25)
        self.decode_chunk_size_input.setValue(4)
        self.decode_chunk_size_input.setToolTip(
            "SVD only: how many frames the VAE decodes at once.\n"
            "Lower = less VRAM (use 2 if you hit out-of-memory), higher = faster."
        )

        self.noise_aug_strength_input = QDoubleSpinBox()
        self.noise_aug_strength_input.setRange(0.0, 1.0)
        self.noise_aug_strength_input.setDecimals(3)
        self.noise_aug_strength_input.setSingleStep(0.01)
        self.noise_aug_strength_input.setValue(0.02)
        self.noise_aug_strength_input.setToolTip(
            "SVD only: how far the clip may drift from the still image.\n"
            "Lower (e.g. 0.0-0.02) = fewer hallucinations / steadier; higher = more motion."
        )

        self.guidance_scale_input = QDoubleSpinBox()
        self.guidance_scale_input.setRange(0.0, 30.0)
        self.guidance_scale_input.setDecimals(2)
        self.guidance_scale_input.setSingleStep(0.5)
        self.guidance_scale_input.setVisible(False)  # legacy, kept for compat

        self.num_inference_steps_input = QSpinBox()
        self.num_inference_steps_input.setRange(1, 200)
        self.num_inference_steps_input.setVisible(False)  # legacy

        # FLUX Schnell settings
        self.schnell_steps_input = QSpinBox()
        self.schnell_steps_input.setRange(1, 20)
        self.schnell_steps_input.setValue(4)
        self.schnell_steps_input.setToolTip("Inference steps for FLUX schnell (Preview Images). Recommended: 4")

        self.schnell_guidance_input = QDoubleSpinBox()
        self.schnell_guidance_input.setRange(0.0, 10.0)
        self.schnell_guidance_input.setDecimals(2)
        self.schnell_guidance_input.setSingleStep(0.5)
        self.schnell_guidance_input.setValue(0.0)
        self.schnell_guidance_input.setToolTip("Guidance scale for FLUX schnell. Use 0.0 (distilled model)")

        # FLUX Dev settings
        self.dev_steps_input = QSpinBox()
        self.dev_steps_input.setRange(1, 100)
        self.dev_steps_input.setValue(20)
        self.dev_steps_input.setToolTip("Inference steps for FLUX dev (Final Images). Recommended: 20–30")

        self.dev_guidance_input = QDoubleSpinBox()
        self.dev_guidance_input.setRange(0.0, 30.0)
        self.dev_guidance_input.setDecimals(2)
        self.dev_guidance_input.setSingleStep(0.5)
        self.dev_guidance_input.setValue(3.5)
        self.dev_guidance_input.setToolTip("Guidance scale for FLUX dev. Recommended: 3.5–5.0")

        self.flux2_steps_input = QSpinBox()
        self.flux2_steps_input.setRange(1, 100)
        self.flux2_steps_input.setValue(4)
        self.flux2_steps_input.setToolTip("Inference steps for FLUX.2 final image variants")

        self.flux2_guidance_input = QDoubleSpinBox()
        self.flux2_guidance_input.setRange(0.0, 30.0)
        self.flux2_guidance_input.setDecimals(2)
        self.flux2_guidance_input.setSingleStep(0.5)
        self.flux2_guidance_input.setValue(1.0)
        self.flux2_guidance_input.setToolTip("Guidance scale for FLUX.2 final image variants")

        self.image_resolution_input = QComboBox()
        self.image_resolution_input.addItem("1024 × 576  (16:9 draft — looks soft)", (1024, 576))
        self.image_resolution_input.addItem("1280 × 720  (16:9)", (1280, 720))
        self.image_resolution_input.addItem("1344 × 768  (16:9 recommended)", (1344, 768))
        self.image_resolution_input.setToolTip(
            "Output image size. Z-Image Turbo is sharp at 1280×720 and above; "
            "1024×576 is a low-detail draft. 1344×768 is the usual 16:9 canvas."
        )

        self.num_frames_input = QSpinBox()
        self.num_frames_input.setRange(1, 120)
        self.num_frames_input.setToolTip("SVD only: frames generated per clip (SVD-XT native: 25)")

        self.motion_bucket_id_input = QSpinBox()
        self.motion_bucket_id_input.setRange(0, 255)
        self.motion_bucket_id_input.setToolTip("SVD only: motion intensity (0 = still, 127 = default, 255 = max)")

        self.audio_volume_input = QDoubleSpinBox()
        self.audio_volume_input.setRange(0.0, 3.0)
        self.audio_volume_input.setDecimals(2)
        self.audio_volume_input.setSingleStep(0.1)

        self.fade_in_input = QDoubleSpinBox()
        self.fade_in_input.setRange(0.0, 10.0)
        self.fade_in_input.setDecimals(2)
        self.fade_in_input.setSingleStep(0.1)

        self.fade_out_input = QDoubleSpinBox()
        self.fade_out_input.setRange(0.0, 10.0)
        self.fade_out_input.setDecimals(2)
        self.fade_out_input.setSingleStep(0.1)

        form.addRow("Style preset", self.style_preset_input)
        form.addRow("Aspect ratio", self.aspect_ratio_input)
        form.addRow("Seed", self.seed_input)
        form.addRow("FPS", self.fps_input)
        form.addRow("Scene split method", self.scene_split_method_input)
        form.addRow("Min sentence length", self.min_sentence_length_input)
        form.addRow("SD model path", self.sdxl_model_input)
        form.addRow("FLUX schnell model path", self.flux_schnell_model_input)
        form.addRow("FLUX dev model path", self.flux_dev_model_input)
        form.addRow("FLUX.2 model path", self.flux2_model_input)
        form.addRow("SVD model path", self.svd_model_input)
        form.addRow("Clip engine", self.clip_engine_input)
        form.addRow("Ken Burns motion", self.ken_burns_motion_input)
        form.addRow(QLabel("── FLUX Schnell (Preview Images) ──"))
        form.addRow("Schnell inference steps", self.schnell_steps_input)
        form.addRow("Schnell guidance scale", self.schnell_guidance_input)
        form.addRow(QLabel("── FLUX Dev (Final Images) ──"))
        form.addRow("Dev inference steps", self.dev_steps_input)
        form.addRow("Dev guidance scale", self.dev_guidance_input)
        form.addRow(QLabel("── FLUX.2 (Final Images) ──"))
        form.addRow("FLUX.2 inference steps", self.flux2_steps_input)
        form.addRow("FLUX.2 guidance scale", self.flux2_guidance_input)
        form.addRow(QLabel("── SVD Clip Generation ──"))
        form.addRow("Image resolution", self.image_resolution_input)
        form.addRow("SVD video frames", self.num_frames_input)
        form.addRow("SVD motion bucket id", self.motion_bucket_id_input)
        form.addRow("SVD decode chunk size", self.decode_chunk_size_input)
        form.addRow("SVD noise aug strength", self.noise_aug_strength_input)
        form.addRow("Audio volume", self.audio_volume_input)
        form.addRow("Audio fade in", self.fade_in_input)
        form.addRow("Audio fade out", self.fade_out_input)

        form.addRow(QLabel(""))  # spacer
        form.addRow(QLabel("── Narration voice ──"))

        self.tts_voice_input = QComboBox()
        self._populate_tts_voice_combo(self.tts_voice_input)
        self.tts_voice_input.setToolTip(
            "Italian narration is the VoxCPM2 clone (Roberto) on the 4080 SUPER. "
            "English stays on Edge TTS."
        )
        self.tts_voice_input.currentIndexChanged.connect(self._on_tts_voice_changed)

        self._tts_preview_btn = QPushButton("▶ Preview")
        self._tts_preview_btn.setToolTip("Play a sample of the selected voice")
        self._tts_preview_btn.clicked.connect(self._preview_tts_voice)
        voice_row = QHBoxLayout()
        voice_row.setContentsMargins(0, 0, 0, 0)
        voice_row.setSpacing(6)
        voice_row.addWidget(self.tts_voice_input, 1)
        voice_row.addWidget(self._tts_preview_btn)
        voice_widget = QWidget()
        voice_widget.setLayout(voice_row)
        voice_widget.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
        form.addRow("TTS voice", voice_widget)

        self.tts_rate_input = QSpinBox()
        self.tts_rate_input.setRange(-50, 100)
        self.tts_rate_input.setValue(0)
        self.tts_rate_input.setSuffix("%")
        self.tts_rate_input.setToolTip("Speaking rate offset (+10 = 10% faster, -10 = 10% slower)")
        self.tts_rate_input.valueChanged.connect(self._tts_rate_changed)
        form.addRow("TTS rate", self.tts_rate_input)

        self.tts_pitch_input = QSpinBox()
        self.tts_pitch_input.setRange(-20, 20)
        self.tts_pitch_input.setValue(0)
        self.tts_pitch_input.setSuffix(" Hz")
        self.tts_pitch_input.setToolTip("Pitch offset in Hz. Edge voices only.")
        form.addRow("TTS pitch", self.tts_pitch_input)

        self.tts_volume_input = QSpinBox()
        self.tts_volume_input.setRange(-50, 50)
        self.tts_volume_input.setValue(0)
        self.tts_volume_input.setSuffix("%")
        self.tts_volume_input.setToolTip("Volume offset. Edge voices only.")
        form.addRow("TTS volume", self.tts_volume_input)

        form.addRow(QLabel(""))  # spacer
        form.addRow(QLabel("── Prompt Enhancement (Ollama) ──"))

        self.use_ollama_input = QCheckBox("Enable Ollama prompt enhancement")
        form.addRow("", self.use_ollama_input)

        self.ollama_model_input = QLineEdit()
        self.ollama_model_input.setPlaceholderText("e.g. qwen3:8b")
        form.addRow("Ollama model", self.ollama_model_input)

        self.ollama_host_input = QLineEdit()
        self.ollama_host_input.setPlaceholderText("http://localhost:11434")
        form.addRow("Ollama host", self.ollama_host_input)

        buttons = QHBoxLayout()
        btn_reload = QPushButton("Reload Settings")
        btn_reload.clicked.connect(lambda: self._load_settings_to_form(self.controller.load_settings()))
        btn_save = QPushButton("Save Settings")
        btn_save.clicked.connect(self.save_settings)
        buttons.addWidget(btn_reload)
        buttons.addWidget(btn_save)

        root.addLayout(form)
        root.addLayout(buttons)
        return outer

    def _apply_theme(self) -> None:
        self.setStyleSheet("""
            QMainWindow, QWidget {
                background-color: #0F0D13;
                color: #E6E1E5;
                font-family: 'Segoe UI', sans-serif;
                font-size:14px;
            }
            QMenuBar {
                background-color: #1D1B20;
                color: #E6E1E5;
                border-bottom: 1px solid #211F26;
            }
            QMenuBar::item:selected { background-color: #2A282F; }
            QMenu {
                background-color: #1D1B20;
                color: #E6E1E5;
                border: 1px solid #211F26;
            }
            QMenu::item:selected { background-color: #96BDE2; color: #0F0D13; }
            QToolBar {
                background-color: #1D1B20;
                border-bottom: 1px solid #211F26;
                padding: 4px 6px;
                spacing: 4px;
            }
            QPushButton {
                background-color: #1D1B20;
                color: #E6E1E5;
                border: 1px solid #211F26;
                border-radius: 2px;
                padding: 4px 12px;
                min-height: 28px;
                font-weight: bold;
            }
            QPushButton:hover  { background-color: #2A282F; }
            QPushButton:pressed { background-color: #211F26; }
            QPushButton:disabled { color: #8E8B90; border-color: #211F26; }
            QComboBox {
                background-color: #1D1B20;
                color: #E6E1E5;
                border: 1px solid #211F26;
                border-radius: 2px;
                padding: 2px 6px;
                min-height: 26px;
            }
            QComboBox::drop-down { border: none; }
            QComboBox QAbstractItemView {
                background-color: #1D1B20;
                color: #E6E1E5;
                selection-background-color: #96BDE2;
                selection-color: #0F0D13;
            }
            QLineEdit {
                background-color: #1D1B20;
                color: #E6E1E5;
                border: 1px solid #211F26;
                border-radius: 2px;
                padding: 2px 6px;
                min-height: 26px;
            }
            QLineEdit:focus { border: 1px solid #96BDE2; }
            QSpinBox, QDoubleSpinBox {
                background-color: #1D1B20;
                color: #E6E1E5;
                border: 1px solid #211F26;
                border-radius: 2px;
                padding: 2px 6px;
                min-height: 26px;
            }
            QSpinBox::up-button, QDoubleSpinBox::up-button,
            QSpinBox::down-button, QDoubleSpinBox::down-button {
                background-color: #2A282F;
                border: 1px solid #36343B;
                width: 16px;
            }
            QSpinBox::up-button:hover, QDoubleSpinBox::up-button:hover,
            QSpinBox::down-button:hover, QDoubleSpinBox::down-button:hover {
                background-color: #96BDE2;
            }
            QSpinBox::up-arrow, QDoubleSpinBox::up-arrow {
                image: none;
                border-left: 4px solid transparent;
                border-right: 4px solid transparent;
                border-bottom: 6px solid #E6E1E5;
                width: 0; height: 0;
            }
            QSpinBox::down-arrow, QDoubleSpinBox::down-arrow {
                image: none;
                border-left: 4px solid transparent;
                border-right: 4px solid transparent;
                border-top: 6px solid #E6E1E5;
                width: 0; height: 0;
            }
            QPlainTextEdit {
                background-color: #1D1B20;
                color: #E6E1E5;
                border: 1px solid #211F26;
                border-radius: 2px;
                padding: 4px;
                font-family: 'Consolas', monospace;
                font-size:13px;
            }
            QPlainTextEdit:focus { border: 1px solid #96BDE2; }
            QTabWidget::pane {
                border: 1px solid #211F26;
                background-color: #0F0D13;
            }
            QTabBar::tab {
                background-color: #1D1B20;
                border: 1px solid #211F26;
                padding: 8px 16px;
            }
            QTabBar::tab:selected {
                background-color: #0F0D13;
                border-bottom: 2px solid #96BDE2;
            }
            QTabBar::tab:hover { background-color: #2A282F; }
            QTabBar#modeTabBar::tab {
                font-size:16px;
                font-weight: bold;
                padding: 8px 28px;
            }
            QTabBar#modeTabBar::tab:selected {
                color: #F4E8D0;
                border-bottom: 2px solid #D7B58A;
            }
            QTabBar#sleepyTabBar::tab:selected {
                border-bottom: 2px solid #D7B58A;
            }
            QListWidget {
                background-color: #1D1B20;
                color: #E6E1E5;
                border: 1px solid #211F26;
                border-radius: 2px;
            }
            QListWidget::item:selected {
                background-color: #96BDE2;
                color: #0F0D13;
            }
            QLabel { color: #8E8B90; }
            QProgressBar {
                border: 1px solid #211F26;
                border-radius: 2px;
                text-align: center;
                background: #0F0D13;
                color: #E6E1E5;
            }
            QProgressBar::chunk { background: #96BDE2; border-radius: 2px; }
            QScrollBar:vertical {
                background-color: #211F26; width: 22px; border: none;
            }
            QScrollBar::handle:vertical {
                background-color: #7d9ab9; border-radius: 5px; min-height: 20px;
            }
            QScrollBar::handle:vertical:hover { background-color: #96BDE2; }
            QScrollBar::sub-line:vertical, QScrollBar::add-line:vertical {
                border: none; background: none;
            }
        """)

    def _build_draft_tab(self) -> QWidget:
        page = QWidget()
        root = QVBoxLayout(page)
        root.setSpacing(6)

        header_row = QHBoxLayout()
        self._draft_status_label = QLabel("Click \"Run Preview Images\" to generate a storyboard with FLUX schnell.")
        self._draft_status_label.setStyleSheet("color:#8E8B90; font-size:13px;")
        header_row.addWidget(self._draft_status_label, 1)

        btn_run_draft = QPushButton("▶ Run Preview Images")
        btn_run_draft.setToolTip("Generate preview images using FLUX schnell (stage 5)")
        btn_run_draft.clicked.connect(lambda: self.run_stage("preview_images"))
        btn_refresh_draft = QPushButton("Refresh")
        btn_refresh_draft.clicked.connect(self._refresh_draft_grid)
        btn_clear_cache = QPushButton("Clear Prompt Cache")
        btn_clear_cache.setToolTip("Delete prompts.yaml so prompts are regenerated on the next run")
        btn_clear_cache.clicked.connect(self._clear_prompt_cache)
        header_row.addWidget(btn_run_draft)
        header_row.addWidget(btn_refresh_draft)
        header_row.addWidget(btn_clear_cache)
        root.addLayout(header_row)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)

        self._draft_grid_widget = QWidget()
        self._draft_grid_layout = QVBoxLayout(self._draft_grid_widget)
        self._draft_grid_layout.setSpacing(12)
        self._draft_grid_layout.addStretch(1)
        scroll.setWidget(self._draft_grid_widget)
        root.addWidget(scroll, 1)

        return page


    # ── Lightbox tab ──────────────────────────────────────────────────────────

    def _build_lightbox_tab(self) -> QWidget:
        page = QWidget()
        root = QVBoxLayout(page)
        root.setSpacing(6)

        header_row = QHBoxLayout()
        self._lightbox_status_label = QLabel(
            'Run "8. Final Images" to generate three seed variants for every visual beat.')
        self._lightbox_status_label.setStyleSheet("color:#8E8B90; font-size:13px;")
        header_row.addWidget(self._lightbox_status_label, 1)
        self._lightbox_total_badge = QLabel("Selected —")
        self._lightbox_total_badge.setStyleSheet(
            "color:#8E8B90; font-size:14px; font-weight:bold; background:#1D1B20; "
            "border:1px solid #36343B; border-radius:8px; padding:1px 6px;"
        )
        self._lightbox_total_badge.setToolTip(
            "Images checked in all scenes, and how many the dubbed audio needs"
        )
        header_row.addWidget(self._lightbox_total_badge)

        btn_run = QPushButton("\u25b6 Run Final Images")
        btn_run.setToolTip("Generate three seed variants per model-specific visual beat")
        btn_run.clicked.connect(lambda: self.run_stage("final_images"))
        btn_refresh = QPushButton("Refresh")
        btn_refresh.clicked.connect(self._refresh_lightbox)
        btn_save = QPushButton("\U0001f4be Save Selections")
        btn_save.setToolTip("Save selected images to lightbox_selections.yaml")
        btn_save.clicked.connect(self._save_lightbox_selections)
        btn_select_all = QPushButton("Select All")
        btn_select_all.clicked.connect(lambda: self._lightbox_set_all(True))
        btn_deselect_all = QPushButton("Deselect All")
        btn_deselect_all.clicked.connect(lambda: self._lightbox_set_all(False))
        self._lightbox_unselected_btn = QPushButton("Hide Unselected")
        self._lightbox_unselected_btn.setCheckable(True)
        self._lightbox_unselected_btn.setToolTip("Hide images that are not selected for Final Clips")
        self._lightbox_unselected_btn.toggled.connect(self._lightbox_toggle_unselected)
        for b in (btn_run, btn_refresh, btn_save, btn_select_all, btn_deselect_all,
                  self._lightbox_unselected_btn):
            header_row.addWidget(b)
        root.addLayout(header_row)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._lightbox_scroll_area = scroll
        self._lightbox_grid_widget = QWidget()
        self._lightbox_grid_layout = QVBoxLayout(self._lightbox_grid_widget)
        self._lightbox_grid_layout.setSpacing(14)
        self._lightbox_grid_layout.addStretch(1)
        scroll.setWidget(self._lightbox_grid_widget)
        scroll.verticalScrollBar().rangeChanged.connect(self._lightbox_on_scroll_range_changed)
        root.addWidget(scroll, 1)

        self._lightbox_checkboxes: dict = {}
        self._lightbox_cells: dict = {}
        self._lightbox_scene_cards: dict = {}
        self._lightbox_image_labels: dict = {}
        self._lightbox_bookmarks: dict = {}
        self._lightbox_bookmark_buttons: dict = {}
        self._lightbox_thumb_labels: dict = {}
        self._lightbox_thumb_mtime: dict = {}
        self._lightbox_thumb_queue: list = []
        self._lightbox_thumb_pump_pending = False
        return page

    def _lightbox_disk_mtimes(self) -> dict:
        project = self.project_path_input.text().strip()
        lightbox_dir = os.path.join(project, "output", "lightbox") if project else ""
        found: dict = {}
        if not lightbox_dir or not os.path.isdir(lightbox_dir):
            return found
        for fname in os.listdir(lightbox_dir):
            if not fname.lower().endswith(".png"):
                continue
            parts = fname.split("_")
            try:
                sid = int(parts[1])
            except (IndexError, ValueError):
                continue
            path = os.path.join(lightbox_dir, fname)
            try:
                mtime = os.path.getmtime(path)
            except OSError:
                mtime = None
            found.setdefault(sid, {})[fname] = mtime
        return found

    def _lightbox_reload_in_place(self, only_scene_id: int | None) -> bool:
        """Reload rewritten thumbnails without recreating cards.

        Returns False when a card has to be built or rebuilt.
        """
        cards = getattr(self, "_lightbox_scene_cards", None)
        if not cards:
            return False
        scene_ids = [only_scene_id] if only_scene_id is not None else list(cards)
        if any(sid not in cards for sid in scene_ids):
            return False
        disk = self._lightbox_disk_mtimes()
        if only_scene_id is None and set(disk) != set(cards):
            return False
        project = self.project_path_input.text().strip()
        lightbox_dir = os.path.join(project, "output", "lightbox") if project else ""
        planned = []
        for sid in scene_ids:
            labels = self._lightbox_thumb_labels.get(sid) or {}
            if not labels:
                return False
            plan, changed = lightbox_thumb_refresh_plan(
                self._lightbox_thumb_mtime.get(sid) or {},
                disk.get(sid) or {},
            )
            if plan == "rebuild":
                return False
            for fname in changed:
                label = labels.get(fname)
                if label is None or sip.isdeleted(label):
                    return False
            planned.append((sid, changed))
        for sid, changed in planned:
            labels = self._lightbox_thumb_labels.get(sid) or {}
            disk_scene = disk.get(sid) or {}
            for fname in changed:
                self._lightbox_thumb_mtime.setdefault(sid, {})[fname] = disk_scene.get(fname)
                self._lightbox_thumb_queue.append(
                    (labels[fname], os.path.join(lightbox_dir, fname), sid, fname)
                )
        if any(changed for _sid, changed in planned):
            self._lightbox_ensure_thumb_pump()
        return True

    def _lightbox_ensure_thumb_pump(self) -> None:
        if self._lightbox_thumb_pump_pending or not self._lightbox_thumb_queue:
            return
        self._lightbox_thumb_pump_pending = True
        QTimer.singleShot(0, self._lightbox_pump_thumbs)

    def _lightbox_pump_thumbs(self) -> None:
        self._lightbox_thumb_pump_pending = False
        batch = self._lightbox_thumb_queue[:_LIGHTBOX_THUMB_BATCH]
        del self._lightbox_thumb_queue[:_LIGHTBOX_THUMB_BATCH]
        for label, path, sid, fname in batch:
            if sip.isdeleted(label):
                continue
            if not os.path.exists(path):
                label.setText("(missing)")
                label.setPixmap(QPixmap())
                self._lightbox_thumb_mtime.setdefault(sid, {})[fname] = None
                continue
            px = _load_thumbnail(path, _LIGHTBOX_THUMB_W, _LIGHTBOX_THUMB_H)
            if px.isNull():
                label.setText("(error)")
                label.setStyleSheet("color:#E73A4B; font-size:12px;")
                continue
            label.setText("")
            label.setPixmap(px)
            try:
                self._lightbox_thumb_mtime.setdefault(sid, {})[fname] = os.path.getmtime(path)
            except OSError:
                pass
        if self._lightbox_thumb_queue:
            self._lightbox_ensure_thumb_pump()

    def _refresh_lightbox(self, only_scene_id: int | None = None) -> None:
        import yaml as _yaml

        # Rewritten stills keep their filenames. Swap those pixmaps in place,
        # including while the viewer is open, so closing it does not re-decode
        # every thumbnail on the UI thread. A filename added or removed still
        # needs a card rebuild, and that rebuild must wait until the viewer
        # closes: deleting the clicked thumbnail during exec() freezes Windows.
        if self._lightbox_reload_in_place(only_scene_id):
            return

        if getattr(self, "_lightbox_dialog_depth", 0) > 0:
            if not getattr(self, "_lightbox_grid_refresh_pending", False):
                self._lightbox_grid_refresh_scene_id = only_scene_id
            elif getattr(self, "_lightbox_grid_refresh_scene_id", None) != only_scene_id:
                self._lightbox_grid_refresh_scene_id = None
            self._lightbox_grid_refresh_pending = True
            return

        project = self.project_path_input.text().strip()
        lightbox_dir = os.path.join(project, "output", "lightbox") if project else ""

        # A targeted single-scene rebuild avoids tearing down and recreating
        # every scene card (and re-decoding every thumbnail) in the whole
        # project — that full rebuild is what caused the long delay after
        # "Update Lightbox" touched only one scene.
        partial = only_scene_id is not None and bool(self._lightbox_scene_cards)

        if not partial:
            while self._lightbox_grid_layout.count() > 1:
                item = self._lightbox_grid_layout.takeAt(0)
                if item.widget():
                    item.widget().deleteLater()
            self._lightbox_checkboxes.clear()
            self._lightbox_cells.clear()
            self._lightbox_scene_cards.clear()
            self._lightbox_image_labels.clear()
            self._lightbox_bookmark_buttons.clear()
            self._lightbox_thumb_labels.clear()
            self._lightbox_thumb_mtime.clear()
            self._lightbox_thumb_queue.clear()
            self._lightbox_bookmarks = {}
            bm_path = self._lightbox_bookmark_path()
            if bm_path and os.path.exists(bm_path):
                try:
                    bm_data = _yaml.safe_load(Path(bm_path).read_text(encoding="utf-8")) or {}
                    if bm_data.get("bookmarked_scene"):
                        self._lightbox_bookmarks[int(bm_data["bookmarked_scene"])] = True
                except Exception:
                    pass

        if not lightbox_dir or not os.path.isdir(lightbox_dir):
            self._lightbox_status_label.setText(
                'No lightbox folder found. Run "8. Final Images" first.')
            return

        scene_files: dict = {}
        for fname in sorted(os.listdir(lightbox_dir)):
            if not fname.lower().endswith(".png"):
                continue
            parts = fname.split("_")
            try:
                sid = int(parts[1])
            except (IndexError, ValueError):
                continue
            scene_files.setdefault(sid, {})[fname] = fname

        if not scene_files:
            self._lightbox_status_label.setText(
                'No lightbox images found. Run "8. Final Images" first.')
            return

        saved_selections: dict = {}
        sel_path = os.path.join(project, "output", "lightbox_selections.yaml")
        if os.path.exists(sel_path):
            try:
                data = _yaml.safe_load(Path(sel_path).read_text(encoding="utf-8")) or {}
                saved_selections = {int(k): set(v) for k, v in data.items()}
            except Exception:
                pass

        scenes_yaml = os.path.join(project, "output", "scenes.yaml")
        scene_texts: dict = {}
        if os.path.exists(scenes_yaml):
            try:
                data = _yaml.safe_load(Path(scenes_yaml).read_text(encoding="utf-8"))
                for s in (data or {}).get("scenes", []):
                    scene_texts[s["id"]] = s["text"]
            except Exception:
                pass

        total_images = sum(len(v) for v in scene_files.values())
        self._lightbox_status_label.setText(
            f"{len(scene_files)} scene(s), {total_images} image(s) \u2014 check images to include in Final Clips")

        THUMB_W, THUMB_H = _LIGHTBOX_THUMB_W, _LIGHTBOX_THUMB_H

        def _variant_parts(fname: str):
            match = re.match(
                r"^scene_\d+_(schnell|zimage|dev|hidream|flux2)_b(\d+)_v(\d+)\.png$", fname, re.IGNORECASE)
            if match:
                model_key, beat, variant = match.groups()
                return model_key.lower(), int(beat), int(variant)
            legacy = re.match(
                r"^scene_\d+_(schnell|zimage|dev|hidream|flux2)_v(\d+)\.png$", fname, re.IGNORECASE)
            if legacy:
                model_key, variant = legacy.groups()
                return model_key.lower(), 1, int(variant)
            return "other", 999, 999

        model_rank = {"schnell": 0, "zimage": 1, "dev": 2, "hidream": 3, "flux2": 4, "other": 5}

        def _variant_order(fname: str):
            model_key, beat, variant = _variant_parts(fname)
            return model_rank[model_key], beat, variant, fname

        def _build_scene_card(sid: int) -> QWidget:
            selected_set = saved_selections.get(sid, set())

            scene_card = QWidget()
            scene_card.setStyleSheet(
                "background:#1D1B20; border:1px solid #36343B; border-radius:4px;")
            scene_layout = QHBoxLayout(scene_card)
            scene_layout.setContentsMargins(10, 8, 10, 8)
            scene_layout.setSpacing(10)

            scene_number = QLabel(str(sid))
            scene_number.setFixedWidth(72)
            scene_number.setAlignment(Qt.AlignmentFlag.AlignCenter)
            scene_number.setStyleSheet(
                "color:#96BDE2; font-size:38px; font-weight:bold; "
                "background:transparent; border:none;"
            )
            scene_layout.addWidget(scene_number, 0, Qt.AlignmentFlag.AlignVCenter)

            scene_content = QWidget()
            scene_content.setStyleSheet("background:transparent; border:none;")
            scene_vlay = QVBoxLayout(scene_content)
            scene_vlay.setContentsMargins(0, 0, 0, 0)
            scene_vlay.setSpacing(4)
            scene_layout.addWidget(scene_content, 1)

            header_row = QHBoxLayout()
            bm_btn = QPushButton("🔖")
            bm_btn.setFixedSize(28, 28)
            bm_btn.setCheckable(True)
            bm_btn.setChecked(self._lightbox_bookmarks.get(sid, False))
            bm_btn.setToolTip("Bookmark this scene (Ctrl+B jumps here)")
            self._apply_bookmark_style(bm_btn, bm_btn.isChecked())
            bm_btn.toggled.connect(
                lambda checked, s=sid, b=bm_btn: self._lightbox_toggle_bookmark(s, checked, b)
            )
            hdr = QLabel(f"Scene {sid}  \u2014  {scene_texts.get(sid, '')[:120]}")
            hdr.setStyleSheet(
                "color:#96BDE2; font-weight:bold; font-size:13px; background:transparent; border:none;")
            hdr.setWordWrap(True)
            image_lbl = QLabel()
            image_lbl.setStyleSheet(
                "color:#F3C98B; font-size:14px; font-weight:bold; background:#3A2D1E; "
                "border:1px solid #6B5130; border-radius:8px; padding:1px 6px;"
            )
            header_row.addWidget(bm_btn, 0, Qt.AlignmentFlag.AlignTop)
            header_row.addWidget(hdr, 1)
            header_row.addWidget(image_lbl)
            scene_vlay.addLayout(header_row)

            thumb_grid = QGridLayout()
            thumb_grid.setSpacing(8)
            self._lightbox_checkboxes[sid] = {}
            self._lightbox_cells[sid] = {}
            self._lightbox_scene_cards[sid] = scene_card
            self._lightbox_image_labels[sid] = image_lbl
            self._lightbox_bookmark_buttons[sid] = bm_btn

            ordered_files = sorted(scene_files[sid], key=_variant_order)
            for variant_index, fname in enumerate(ordered_files):
                model_key, beat_idx, seed_variant = _variant_parts(fname)
                variant_label = (
                    f"{model_key.upper()} | beat {beat_idx} | seed {seed_variant}"
                    if model_key != "other" else fname
                )
                img_path = os.path.join(lightbox_dir, fname)

                cell = QWidget()
                cell.setFixedWidth(THUMB_W)
                cell.setStyleSheet("background:transparent; border:none;")
                cell_lay = QVBoxLayout(cell)
                cell_lay.setContentsMargins(0, 0, 0, 0)
                cell_lay.setSpacing(2)

                img_lbl = _ClickableImageLabel(img_path)
                img_lbl.clicked.connect(self._open_lightbox_viewer)
                img_lbl.setFixedSize(THUMB_W, THUMB_H)
                img_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
                self._lightbox_thumb_labels.setdefault(sid, {})[fname] = img_lbl
                if os.path.exists(img_path):
                    # Decode after this refresh returns so the window can paint.
                    # Reading every full-size PNG on the UI thread is what made
                    # the Lightbox freeze after the viewer closed.
                    try:
                        mtime = os.path.getmtime(img_path)
                    except OSError:
                        mtime = None
                    self._lightbox_thumb_mtime.setdefault(sid, {})[fname] = mtime
                    self._lightbox_thumb_queue.append((img_lbl, img_path, sid, fname))
                else:
                    img_lbl.setText("(missing)")
                    img_lbl.setStyleSheet("color:#8E8B90; font-size:12px;")
                    self._lightbox_thumb_mtime.setdefault(sid, {})[fname] = None
                cell_lay.addWidget(img_lbl)

                lbl_row = QHBoxLayout()
                lbl_row.setContentsMargins(0, 0, 0, 0)
                vlbl = QLabel(variant_label)
                vlbl.setStyleSheet(
                    "color:#8E8B90; font-size:12px; background:transparent; border:none;")
                chk = QCheckBox()
                chk.setChecked(fname in selected_set or (not selected_set and os.path.exists(img_path)))
                chk.setToolTip(f"Include {fname} in Final Clips")
                chk.setEnabled(os.path.exists(img_path))
                chk.toggled.connect(
                    lambda _checked, s=sid: self._lightbox_selection_changed(s)
                )
                lbl_row.addWidget(vlbl, 1)
                lbl_row.addWidget(chk)
                cell_lay.addLayout(lbl_row)

                self._lightbox_checkboxes[sid][fname] = chk
                self._lightbox_cells[sid][fname] = cell
                thumb_grid.addWidget(cell, variant_index // 3, variant_index % 3)

            scene_vlay.addLayout(thumb_grid)
            return scene_card

        if partial:
            old_card = self._lightbox_scene_cards.pop(only_scene_id, None)
            self._lightbox_checkboxes.pop(only_scene_id, None)
            self._lightbox_cells.pop(only_scene_id, None)
            self._lightbox_image_labels.pop(only_scene_id, None)
            self._lightbox_bookmark_buttons.pop(only_scene_id, None)
            self._lightbox_thumb_labels.pop(only_scene_id, None)
            self._lightbox_thumb_mtime.pop(only_scene_id, None)
            self._lightbox_thumb_queue = [
                item for item in self._lightbox_thumb_queue if item[2] != only_scene_id
            ]
            if old_card is not None:
                self._lightbox_grid_layout.removeWidget(old_card)
                old_card.deleteLater()
            if only_scene_id in scene_files:
                insert_index = sum(
                    1 for sid in scene_files
                    if sid < only_scene_id and sid in self._lightbox_scene_cards
                )
                new_card = _build_scene_card(only_scene_id)
                self._lightbox_grid_layout.insertWidget(insert_index, new_card)
        else:
            for sid in sorted(scene_files.keys()):
                scene_card = _build_scene_card(sid)
                self._lightbox_grid_layout.insertWidget(
                    self._lightbox_grid_layout.count() - 1, scene_card)

        # Build ordered flat list used by the navigable viewer.
        self._lightbox_image_list = [
            os.path.join(lightbox_dir, fname)
            for sid in sorted(scene_files.keys())
            for fname in sorted(scene_files[sid], key=_variant_order)
        ]
        if partial:
            self._lightbox_update_image_badges(only_scene_id)
            self._lightbox_apply_unselected_filter(only_scene_id)
        else:
            self._lightbox_update_image_badges()
            self._lightbox_apply_unselected_filter()
        self._lightbox_ensure_thumb_pump()


    def _lightbox_bookmark_path(self) -> str:
        project = self.project_path_input.text().strip()
        return os.path.join(project, "output", "lightbox_bookmark.yaml") if project else ""

    def _lightbox_toggle_bookmark(self, sid: int, checked: bool, btn) -> None:
        if checked:
            for other_sid, active in list(self._lightbox_bookmarks.items()):
                if active and other_sid != sid:
                    self._lightbox_bookmarks[other_sid] = False
                    other_btn = self._lightbox_bookmark_buttons.get(other_sid)
                    if other_btn is not None:
                        other_btn.blockSignals(True)
                        other_btn.setChecked(False)
                        other_btn.blockSignals(False)
                        self._apply_bookmark_style(other_btn, False)
        self._lightbox_bookmarks[sid] = checked
        self._apply_bookmark_style(btn, checked)
        bm_path = self._lightbox_bookmark_path()
        if bm_path:
            import yaml as _yaml
            os.makedirs(os.path.dirname(bm_path), exist_ok=True)
            data = {"bookmarked_scene": sid if checked else None}
            Path(bm_path).write_text(_yaml.dump(data, allow_unicode=True), encoding="utf-8")

    def _lightbox_goto_bookmark(self) -> None:
        bookmarked = [sid for sid, v in getattr(self, "_lightbox_bookmarks", {}).items() if v]
        if not bookmarked:
            return
        target = bookmarked[0]
        card = getattr(self, "_lightbox_scene_cards", {}).get(target)
        if card is None:
            return
        card.setVisible(True)
        scroll = getattr(self, "_lightbox_scroll_area", None)
        if scroll is not None:
            scroll.ensureWidgetVisible(card, 0, 48)
        self._lightbox_status_label.setText(f"Jumped to bookmarked scene {target}.")

    def _lightbox_toggle_unselected(self, hide_unselected: bool) -> None:
        self._lightbox_unselected_btn.setText(
            "Show Unselected" if hide_unselected else "Hide Unselected"
        )
        self._lightbox_apply_unselected_filter()

    def _lightbox_selection_changed(self, sid: int) -> None:
        self._lightbox_update_image_badges(sid)
        self._save_lightbox_selections(silent=True)
        if self._lightbox_unselected_btn.isChecked():
            self._lightbox_apply_unselected_filter(sid)

    def _lightbox_update_image_badges(self, only_sid: int = None) -> None:
        labels = getattr(self, "_lightbox_image_labels", {})
        scene_ids = [only_sid] if only_sid is not None else labels.keys()
        for sid in scene_ids:
            label = labels.get(sid)
            if label is None:
                continue
            selected = sum(
                checkbox.isChecked()
                for checkbox in self._lightbox_checkboxes.get(sid, {}).values()
            )
            required, audio = self._shot_requirement(sid)
            label.setText(f"Images {selected} / {required}")
            label.setStyleSheet(self._image_badge_style(selected, required))
            label.setToolTip(self._shot_badge_tooltip(selected, required, audio))
        self._lightbox_update_total_badge()

    def _lightbox_update_total_badge(self) -> None:
        label = getattr(self, "_lightbox_total_badge", None)
        if label is None:
            return
        checks = getattr(self, "_lightbox_checkboxes", {})
        if not checks:
            label.setText("Selected —")
            label.setStyleSheet(
                "color:#8E8B90; font-size:14px; font-weight:bold; background:#1D1B20; "
                "border:1px solid #36343B; border-radius:8px; padding:1px 6px;"
            )
            label.setToolTip("Images checked in all scenes, and how many the dubbed audio needs")
            return
        from video.ken_burns_generator import OPTIMAL_SHOT_SECONDS

        selected = 0
        required = 0
        for sid, fname_dict in checks.items():
            selected += sum(checkbox.isChecked() for checkbox in fname_dict.values())
            scene_required, _audio = self._shot_requirement(int(sid))
            required += scene_required
        label.setText(f"Selected {selected} / {required}")
        label.setStyleSheet(self._image_badge_style(selected, required))
        label.setToolTip(
            f"{selected} images checked in the Lightbox; {required} required "
            f"so each shot is about {OPTIMAL_SHOT_SECONDS:.0f} seconds of dubbed audio."
        )

    def _lightbox_capture_scroll_anchor(self) -> tuple:
        """Scene at the top of the viewport, and how far into that card we are."""
        scroll = getattr(self, "_lightbox_scroll_area", None)
        cards = getattr(self, "_lightbox_scene_cards", {})
        if scroll is None or not cards:
            return None, 0
        value = scroll.verticalScrollBar().value()
        grid = self._lightbox_grid_widget
        anchor_sid = None
        offset = 0
        for sid in sorted(cards):
            card = cards[sid]
            if card is None or not card.isVisible():
                continue
            top = card.mapTo(grid, card.rect().topLeft()).y()
            if top <= value + 4:
                anchor_sid = sid
                offset = value - top
            else:
                break
        return anchor_sid, offset

    def _lightbox_restore_scroll_anchor(self, anchor_sid, offset: int) -> None:
        if getattr(self, "_lightbox_restoring_scroll", False):
            return
        scroll = getattr(self, "_lightbox_scroll_area", None)
        cards = getattr(self, "_lightbox_scene_cards", {})
        if scroll is None or anchor_sid is None or not cards:
            return
        self._lightbox_restoring_scroll = True
        try:
            grid = self._lightbox_grid_widget
            layout = grid.layout()
            if layout is not None:
                layout.activate()
            visible = [
                sid for sid in sorted(cards)
                if cards[sid] is not None and cards[sid].isVisible()
            ]
            if not visible:
                return
            if anchor_sid not in visible:
                later = [sid for sid in visible if sid > anchor_sid]
                anchor_sid = later[0] if later else visible[-1]
                offset = 0
            card = cards.get(anchor_sid)
            if card is None:
                return
            top = card.mapTo(grid, card.rect().topLeft()).y()
            scroll.verticalScrollBar().setValue(max(0, top + int(offset)))
        finally:
            self._lightbox_restoring_scroll = False

    def _lightbox_on_scroll_range_changed(self, _minimum: int, _maximum: int) -> None:
        lock = getattr(self, "_lightbox_scroll_lock", None)
        if not lock or getattr(self, "_lightbox_restoring_scroll", False):
            return
        self._lightbox_restore_scroll_anchor(lock[0], lock[1])

    def _lightbox_release_scroll_lock(self) -> None:
        lock = getattr(self, "_lightbox_scroll_lock", None)
        if lock:
            self._lightbox_restore_scroll_anchor(lock[0], lock[1])
        focus = getattr(self, "_lightbox_filter_focus", None)
        self._lightbox_filter_focus = None
        grid = getattr(self, "_lightbox_grid_widget", None)
        if focus is not None and not sip.isdeleted(focus) and focus.isVisible() and grid is not None:
            from PyQt6.QtWidgets import QApplication
            current = QApplication.focusWidget()
            moved_into_grid = (
                current is not None
                and current is not focus
                and (current is grid or grid.isAncestorOf(current))
            )
            if moved_into_grid:
                focus.setFocus(Qt.FocusReason.OtherFocusReason)
        if lock:
            self._lightbox_restore_scroll_anchor(lock[0], lock[1])
        QTimer.singleShot(0, self._lightbox_drop_scroll_lock)

    def _lightbox_drop_scroll_lock(self) -> None:
        lock = getattr(self, "_lightbox_scroll_lock", None)
        self._lightbox_scroll_lock = None
        if lock:
            self._lightbox_restore_scroll_anchor(lock[0], lock[1])

    def _lightbox_apply_unselected_filter(self, only_sid: int = None) -> None:
        from PyQt6.QtWidgets import QApplication

        anchor_sid, offset = self._lightbox_capture_scroll_anchor()
        self._lightbox_scroll_lock = (anchor_sid, offset)
        self._lightbox_filter_focus = QApplication.focusWidget()
        hide_unselected = self._lightbox_unselected_btn.isChecked()
        scene_ids = [only_sid] if only_sid is not None else self._lightbox_cells.keys()
        for sid in scene_ids:
            cells = self._lightbox_cells.get(sid, {})
            checkboxes = self._lightbox_checkboxes.get(sid, {})
            for fname, cell in cells.items():
                cell.setVisible(not hide_unselected or checkboxes[fname].isChecked())
            card = self._lightbox_scene_cards.get(sid)
            if card is not None:
                card.setVisible(not hide_unselected or any(
                    checkbox.isChecked() for checkbox in checkboxes.values()
                ))
        self._lightbox_restore_scroll_anchor(anchor_sid, offset)
        QTimer.singleShot(0, self._lightbox_release_scroll_lock)

    def _lightbox_set_all(self, checked: bool) -> None:
        for sid_dict in self._lightbox_checkboxes.values():
            for chk in sid_dict.values():
                if chk.isEnabled():
                    chk.blockSignals(True)
                    chk.setChecked(checked)
                    chk.blockSignals(False)
        self._save_lightbox_selections(silent=True)
        self._lightbox_apply_unselected_filter()

    def _save_lightbox_selections(self, silent: bool = False, update_badges: bool = True) -> None:
        import yaml as _yaml

        project = self.project_path_input.text().strip()
        if not project:
            if not silent:
                QMessageBox.warning(self, "No project", "Load a project first.")
            return

        if not self._lightbox_checkboxes:
            if not silent:
                QMessageBox.information(self, "Nothing to save",
                                        "Refresh the Lightbox tab first to load images.")
            return

        selections: dict = {}
        def _order_key(fname: str):
            match = re.match(
                r"^scene_\d+_(schnell|zimage|dev|hidream|flux2)(?:_b(\d+))?_v(\d+)\.png$",
                fname, re.IGNORECASE)
            if not match:
                return 5, 999, 999, fname
            model_key, beat, variant = match.groups()
            return {"schnell": 0, "zimage": 1, "dev": 2, "hidream": 3, "flux2": 4}[model_key.lower()], int(beat or 1), int(variant), fname

        for sid, fname_dict in sorted(self._lightbox_checkboxes.items()):
            chosen = [fname for fname in sorted(fname_dict.keys(), key=_order_key)
                      if fname_dict[fname].isChecked()]
            if chosen:
                selections[sid] = chosen

        sel_path = os.path.join(project, "output", "lightbox_selections.yaml")
        with open(sel_path, "w", encoding="utf-8") as fh:
            _yaml.safe_dump(selections, fh, sort_keys=True, allow_unicode=True)

        total = sum(len(v) for v in selections.values())
        self._lightbox_status_label.setText(
            f"Saved {total} selection(s) across {len(selections)} scene(s) \u2192 lightbox_selections.yaml")
        if update_badges:
            self._dub_update_image_badges()
            self._lightbox_update_image_badges()
        if not silent:
            self._append_log(f"Lightbox selections saved: {total} image(s) in {len(selections)} scene(s).")

    def _delete_draft_image(self, image_path: str, card: QWidget) -> None:
        try:
            os.remove(image_path)
        except Exception as exc:
            QMessageBox.warning(self, "Delete failed", str(exc))
            return
        card.setParent(None)
        card.deleteLater()
        # Refresh grid to recount and update label
        self._refresh_draft_grid()

    def _open_image_viewer(self, image_path: str) -> None:
        from PyQt6.QtWidgets import QDialog, QVBoxLayout, QLabel, QScrollArea
        pixmap = QPixmap(image_path)
        if pixmap.isNull():
            return

        screen = self.screen().availableGeometry()
        max_w = int(screen.width() * 0.85)
        max_h = int(screen.height() * 0.85)
        scaled = pixmap.scaled(max_w, max_h, Qt.AspectRatioMode.KeepAspectRatio,
                               Qt.TransformationMode.SmoothTransformation)

        dlg = QDialog(self)
        dlg.setWindowTitle(os.path.basename(image_path))
        dlg.setModal(True)
        dlg.resize(scaled.width(), scaled.height())
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(0, 0, 0, 0)
        lbl = QLabel()
        lbl.setPixmap(scaled)
        lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lbl.mousePressEvent = lambda _: dlg.accept()
        lbl.setToolTip("Click to close")
        lay.addWidget(lbl)
        dlg.exec()

    def _open_lightbox_viewer(self, image_path: str) -> None:
        """Navigable lightbox viewer. Left/Right arrow keys browse all lightbox images."""
        from PyQt6.QtWidgets import (
            QDialog, QVBoxLayout, QHBoxLayout, QLabel, QPushButton, QCheckBox
        )
        from PyQt6.QtCore import Qt as _Qt
        from PyQt6.QtGui import QKeyEvent

        all_images: list = getattr(self, "_lightbox_image_list", [])
        hide_unselected = self._lightbox_unselected_btn.isChecked()
        image_list = [
            path for path in all_images
            if not hide_unselected
            or (
                (checkbox := self._lightbox_checkboxes
                 .get(int(os.path.basename(path).split("_")[1]), {})
                 .get(os.path.basename(path))) is not None
                and checkbox.isChecked()
            )
        ]
        if not image_list:
            self._open_image_viewer(image_path)
            return

        try:
            start_idx = image_list.index(image_path)
        except ValueError:
            start_idx = 0

        screen = self.screen().availableGeometry()
        max_w = int(screen.width()  * 0.88)
        max_h = int(screen.height() * 0.80)

        dlg = QDialog(self)
        dlg.setModal(True)
        dlg.setStyleSheet(
            "QDialog   { background:#0F0D13; }"
            "QLabel    { color:#E6E1E5; background:transparent; border:none; }"
            "QCheckBox { color:#E6E1E5; font-size:15px; spacing:6px; }"
            "QCheckBox::indicator { width:16px; height:16px; }"
        )
        lay = QVBoxLayout(dlg)
        lay.setContentsMargins(8, 8, 8, 8)
        lay.setSpacing(6)

        img_lbl = QLabel()
        img_lbl.setAlignment(_Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(img_lbl, 1)

        metadata_lbl = QLabel()
        metadata_lbl.setAlignment(_Qt.AlignmentFlag.AlignCenter)
        metadata_lbl.setStyleSheet("color:#E6E1E5; font-size:15px; font-weight:bold;")
        lay.addWidget(metadata_lbl)

        # ── Selection checkbox row ────────────────────────────────────────────
        chk_row = QHBoxLayout()
        chk_row.addStretch(1)
        sel_chk = QCheckBox("Include in Final Clips")
        sel_chk.setFocusPolicy(_Qt.FocusPolicy.NoFocus)
        chk_row.addWidget(sel_chk)
        chk_row.addStretch(1)
        lay.addLayout(chk_row)

        # ── Navigation row ────────────────────────────────────────────────────
        nav_row = QHBoxLayout()
        btn_prev = QPushButton("◀  Prev")
        btn_tweak_prompt = QPushButton("Tweak Prompt")
        btn_next = QPushButton("Next  ▶")
        btn_close = QPushButton("Close")
        info_lbl = QLabel()
        info_lbl.setAlignment(_Qt.AlignmentFlag.AlignCenter)
        info_lbl.setStyleSheet("color:#8E8B90; font-size:13px;")
        for btn in (btn_prev, btn_tweak_prompt, btn_next, btn_close):
            btn.setStyleSheet(
                "QPushButton { background:#36343B; color:#E6E1E5; border:none;"
                " border-radius:4px; padding:5px 18px; }"
                "QPushButton:hover { background:#4a4850; }"
                "QPushButton:disabled { color:#555; }"
            )
            btn.setFocusPolicy(_Qt.FocusPolicy.NoFocus)
        nav_row.addWidget(btn_prev)
        nav_row.addWidget(btn_tweak_prompt)
        nav_row.addStretch(1)
        nav_row.addWidget(info_lbl, 2)
        nav_row.addStretch(1)
        nav_row.addWidget(btn_next)
        nav_row.addSpacing(12)
        nav_row.addWidget(btn_close)
        lay.addLayout(nav_row)

        state = {"idx": start_idx}

        def _grid_checkbox(path: str):
            """Return the grid QCheckBox for this image path, or None."""
            fname = os.path.basename(path)
            try:
                sid = int(fname.split("_")[1])
            except Exception:
                return None
            return (getattr(self, "_lightbox_checkboxes", {})
                    .get(sid, {}).get(fname))

        def _image_metadata(path: str):
            match = re.match(
                r"^scene_(\d+)_(schnell|zimage|dev|hidream|flux2)(?:_b(\d+))?_v\d+\.png$",
                os.path.basename(path), re.IGNORECASE,
            )
            if not match:
                return None
            scene, model_key, beat = match.groups()
            model_name = {"schnell": "Schnell", "zimage": "Z-Image Turbo", "dev": "DEV", "hidream": "HiDream-I1 Dev", "flux2": "FLUX.2"}[
                model_key.lower()
            ]
            return int(scene), int(beat or 1), model_key.lower(), model_name

        def _tweak_prompt():
            metadata = _image_metadata(image_list[state["idx"]])
            if metadata:
                # Parent to this viewer dialog (not MainWindow) so the two modal
                # dialogs nest correctly instead of competing as separate top-level
                # modals, which made the viewer appear to vanish and reappear.
                self._open_prompt_beat_dialog(metadata[0], metadata[2], metadata[1], parent=dlg)

        # Sync the viewer checkbox → grid checkbox (one direction)
        def _on_viewer_chk(checked: int):
            grid_chk = _grid_checkbox(image_list[state["idx"]])
            if grid_chk is not None and grid_chk.isEnabled():
                grid_chk.setChecked(bool(checked))

        sel_chk.stateChanged.connect(_on_viewer_chk)

        def _load(idx: int):
            if sip.isdeleted(dlg):
                return
            idx = max(0, min(len(image_list) - 1, idx))
            state["idx"] = idx
            path = image_list[idx]
            # QImageReader (via _load_thumbnail) re-reads from disk, so a
            # just-regenerated file is not served from QPixmapCache.
            px = _load_thumbnail(path, max_w, max_h)
            if not px.isNull():
                img_lbl.setPixmap(px)
                dlg.resize(max(px.width() + 16, 480),
                            px.height() + 90)
            else:
                img_lbl.setText("(cannot load image)")
            name = os.path.basename(path)
            dlg.setWindowTitle(name)
            metadata = _image_metadata(path)
            metadata_lbl.setText(
                f"Scene {metadata[0]}  |  Beat {metadata[1]}  |  {metadata[3]}"
                if metadata else name
            )
            info_lbl.setText(
                f"{name}   [{idx + 1} / {len(image_list)}]"
                "   ◀ ▶  or  ← →  to navigate   ·  Esc to close"
            )
            btn_prev.setEnabled(idx > 0)
            btn_tweak_prompt.setEnabled(metadata is not None)
            btn_next.setEnabled(idx < len(image_list) - 1)

            # Mirror grid checkbox state into viewer checkbox (block signal to avoid loop)
            grid_chk = _grid_checkbox(path)
            sel_chk.blockSignals(True)
            if grid_chk is not None:
                sel_chk.setChecked(grid_chk.isChecked())
                sel_chk.setEnabled(grid_chk.isEnabled())
            else:
                sel_chk.setChecked(False)
                sel_chk.setEnabled(False)
            sel_chk.blockSignals(False)

        btn_prev.clicked.connect(lambda: _load(state["idx"] - 1))
        btn_tweak_prompt.clicked.connect(_tweak_prompt)
        btn_next.clicked.connect(lambda: _load(state["idx"] + 1))
        btn_close.clicked.connect(dlg.accept)

        def _key(event: QKeyEvent):
            key = event.key()
            if key in (_Qt.Key.Key_Right, _Qt.Key.Key_Down):
                _load(state["idx"] + 1)
            elif key in (_Qt.Key.Key_Left, _Qt.Key.Key_Up):
                _load(state["idx"] - 1)
            elif key == _Qt.Key.Key_Escape:
                dlg.accept()
            else:
                QDialog.keyPressEvent(dlg, event)

        dlg.keyPressEvent = _key
        _load(start_idx)

        def _reload_current():
            if sip.isdeleted(dlg):
                return
            _load(state["idx"])

        def _release_current():
            # Drop the displayed pixmap so Windows can overwrite the PNG
            # during Update Lightbox (the same path the viewer is showing).
            if sip.isdeleted(dlg):
                return
            img_lbl.clear()

        self._lightbox_dialog_depth = getattr(self, "_lightbox_dialog_depth", 0) + 1
        self._lightbox_viewer_reload = _reload_current
        self._lightbox_viewer_release = _release_current
        try:
            dlg.exec()
        finally:
            self._lightbox_viewer_reload = None
            self._lightbox_viewer_release = None
            self._lightbox_dialog_depth -= 1

        # Checkbox toggles already saved. This write is the safety net. Skip the
        # per-scene audio scan inside the badge update — that scan, plus a
        # synchronous thumbnail rebuild, is what froze the window on close.
        self._save_lightbox_selections(silent=True, update_badges=False)
        if getattr(self, "_lightbox_dialog_depth", 0) <= 0 and getattr(
            self, "_lightbox_grid_refresh_pending", False
        ):
            sid = getattr(self, "_lightbox_grid_refresh_scene_id", None)
            self._lightbox_grid_refresh_pending = False
            self._lightbox_grid_refresh_scene_id = None
            QTimer.singleShot(0, lambda sid=sid: self._refresh_lightbox(only_scene_id=sid))

    def _open_draft_zoom_dialog(self, image_path: str) -> None:
        """Zoom dialog for a draft image: shows zoomed image, narration text (read-only),
        editable prompt and a Save / Redo button that regenerates just that image."""
        import yaml
        from PyQt6.QtWidgets import (
            QDialog, QVBoxLayout, QHBoxLayout, QLabel,
            QTextEdit, QPushButton, QFrame,
        )

        fname = os.path.basename(image_path)
        try:
            scene_id = int(fname.split("_")[1].split(".")[0])
        except Exception:
            scene_id = None
        beat_match = re.search(
            r"_(schnell|zimage)_b(\d+)_v\d+\.png$", fname, re.IGNORECASE
        )
        preview_model_key = beat_match.group(1).lower() if beat_match else "schnell"
        beat_index = int(beat_match.group(2)) if beat_match else 1

        project = self.project_path_input.text().strip()
        scenes_yaml  = os.path.join(project, "output", "scenes.yaml")
        prompts_yaml = os.path.join(project, "output", "prompts.yaml")
        overrides_yaml = os.path.join(project, "output", "prompt_overrides.yaml")
        model_prompts_yaml = os.path.join(project, "output", "model_prompts.yaml")

        # Load narration text
        scene_text = ""
        if scene_id is not None and os.path.exists(scenes_yaml):
            try:
                data = yaml.safe_load(Path(scenes_yaml).read_text(encoding="utf-8"))
                for s in (data or {}).get("scenes", []):
                    if s["id"] == scene_id:
                        scene_text = s.get("text", "")
                        break
            except Exception:
                pass

        # Load prompt
        prompts: dict = {}
        overrides: dict = {}
        model_prompts: dict = {}
        model_row = None
        current_prompt = ""
        if scene_id is not None and os.path.exists(prompts_yaml):
            try:
                prompts = yaml.safe_load(Path(prompts_yaml).read_text(encoding="utf-8")) or {}
                current_prompt = prompts.get(scene_id) or prompts.get(str(scene_id)) or ""
            except Exception:
                pass
        if scene_id is not None and os.path.exists(model_prompts_yaml):
            try:
                model_prompts = yaml.safe_load(
                    Path(model_prompts_yaml).read_text(encoding="utf-8")
                ) or {}
                scene_entry = model_prompts.get(scene_id) or model_prompts.get(str(scene_id)) or {}
                from prompts.visual_beats import find_prompt_row

                model_rows = scene_entry.get("models", {}).get(preview_model_key, {}).get("prompts", [])
                model_row = find_prompt_row(model_rows, beat_index)
                if model_row is not None:
                    current_prompt = str(model_row.get("text", "")).strip() or current_prompt
            except Exception:
                model_row = None
        if scene_id is not None and os.path.exists(overrides_yaml):
            try:
                overrides = yaml.safe_load(Path(overrides_yaml).read_text(encoding="utf-8")) or {}
                if model_row is None:
                    current_prompt = (overrides.get(scene_id) or overrides.get(str(scene_id))
                                      or current_prompt)
            except Exception:
                pass

        pixmap = QPixmap(image_path)
        if pixmap.isNull():
            return

        screen = self.screen()
        if screen is None:
            screen = self.app.primaryScreen() if hasattr(self, 'app') else None
        if screen is None:
            from PyQt6.QtWidgets import QApplication
            screen = QApplication.primaryScreen()
        screen_geom = screen.availableGeometry() if screen is not None else None
        if screen_geom is None:
            img_max_w, img_max_h = 800, 450
        else:
            img_max_w = int(screen_geom.width()  * 0.60)
            img_max_h = int(screen_geom.height() * 0.45)
        scaled = pixmap.scaled(img_max_w, img_max_h,
                               Qt.AspectRatioMode.KeepAspectRatio,
                               Qt.TransformationMode.SmoothTransformation)


        dlg = QDialog(self)
        dlg.setWindowTitle(f"Scene {scene_id}  —  {fname}")
        dlg.setModal(True)
        # WA_DeleteOnClose ensures Qt destroys the C++ QDialog object when it
        # closes, rather than letting it accumulate as a hidden child of
        # MainWindow.  Without this, repeated zoom sessions pile up dead
        # QDialog instances which can eventually cause a segfault.
        dlg.setAttribute(Qt.WidgetAttribute.WA_DeleteOnClose)
        dlg.setMinimumWidth(max(scaled.width(), 620))
        dlg.setStyleSheet(
            "QDialog { background:#1D1B20; }"
            "QLabel  { color:#E6E1E5; background:transparent; border:none; }"
        )

        lay = QVBoxLayout(dlg)
        lay.setSpacing(8)
        lay.setContentsMargins(14, 14, 14, 14)

        # ── Zoomed image ─────────────────────────────────────────────────────
        img_lbl = QLabel()
        img_lbl.setPixmap(scaled)
        img_lbl.setAlignment(Qt.AlignmentFlag.AlignCenter)
        lay.addWidget(img_lbl)

        run_status = QLabel("")
        run_status.setStyleSheet("color:#8E8B90; font-size:13px;")
        lay.addWidget(run_status)
        run_progress = QProgressBar()
        run_progress.setRange(0, 100)
        run_progress.setVisible(False)
        lay.addWidget(run_progress)

        def _sep():
            f = QFrame()
            f.setFrameShape(QFrame.Shape.HLine)
            f.setStyleSheet("QFrame { color:#36343B; background:#36343B; max-height:1px; }")
            return f

        lay.addWidget(_sep())

        # ── Narration text (read-only) ────────────────────────────────────────
        narr_hdr = QLabel("Narration")
        narr_hdr.setStyleSheet("color:#96BDE2; font-weight:bold; font-size:13px;")
        lay.addWidget(narr_hdr)

        narr_view = QTextEdit()
        narr_view.setPlainText(scene_text)
        narr_view.setReadOnly(True)
        narr_view.setFixedHeight(70)
        narr_view.setStyleSheet(
            "QTextEdit { background:#0F0D13; color:#E6E1E5; border:1px solid #36343B;"
            " border-radius:3px; font-size:14px; padding:4px; }"
        )
        lay.addWidget(narr_view)

        lay.addWidget(_sep())

        # ── Prompt (editable) ────────────────────────────────────────────────
        prompt_hdr = QLabel("Image Prompt  (edit then click  Save & Redo  to regenerate)")
        prompt_hdr.setStyleSheet("color:#96BDE2; font-weight:bold; font-size:13px;")
        lay.addWidget(prompt_hdr)

        prompt_edit = QTextEdit()
        prompt_edit.setPlainText(current_prompt)
        prompt_edit.setFixedHeight(110)
        prompt_edit.setStyleSheet(
            "QTextEdit { background:#0F0D13; color:#E6E1E5; border:1px solid #36343B;"
            " border-radius:3px; font-size:16px; padding:4px; }"
            "QTextEdit:focus { border:1px solid #96BDE2; }"
        )
        lay.addWidget(prompt_edit)

        # ── Button row ───────────────────────────────────────────────────────
        btn_row = QHBoxLayout()
        btn_row.addStretch(1)

        btn_close = QPushButton("Close")
        btn_close.setStyleSheet(
            "QPushButton { background:#36343B; color:#E6E1E5; border:none;"
            " border-radius:4px; padding:6px 20px; }"
            "QPushButton:hover { background:#4a4850; }"
        )
        btn_close.clicked.connect(dlg.reject)

        btn_save = QPushButton("\U0001f4be  Save & Redo Image")
        btn_save.setToolTip("Save the edited prompt and regenerate this draft image only")
        btn_save.setStyleSheet(
            "QPushButton { background:#2A6099; color:white; font-weight:bold;"
            " border:none; border-radius:4px; padding:6px 20px; }"
            "QPushButton:hover { background:#3578B8; }"
        )

        btn_save_clip = QPushButton("\U0001f3ac  Redo Clip")
        btn_save_clip.setToolTip("Regenerate the preview clip from the current draft image")
        btn_save_clip.setStyleSheet(
            "QPushButton { background:#256040; color:white; font-weight:bold;"
            " border:none; border-radius:4px; padding:6px 20px; }"
            "QPushButton:hover { background:#2e7a50; }"
        )

        btn_update_lightbox = QPushButton("\U0001f5bc  Update Lightbox")
        btn_update_lightbox.setToolTip(
            "Regenerate this scene/beat's three Lightbox variants using the current prompt")
        btn_update_lightbox.setStyleSheet(
            "QPushButton { background:#6B5130; color:white; font-weight:bold;"
            " border:none; border-radius:4px; padding:6px 20px; }"
            "QPushButton:hover { background:#8A6A3E; }"
        )

        btn_reset = QPushButton("\u21bb  Reset to Auto-Generated")
        btn_reset.setToolTip("Discard manual edits and rebuild the prompt from current Settings")
        btn_reset.setStyleSheet(
            "QPushButton { background:#36343B; color:#E6E1E5; border:none;"
            " border-radius:4px; padding:6px 20px; }"
            "QPushButton:hover { background:#4a4850; }"
        )

        def _reset_to_auto_generated():
            if scene_id is None:
                return
            from prompts.prompt_builder import PromptBuilder
            builder = PromptBuilder(
                style_preset=self.style_preset_input.currentText(),
                default_aspect_ratio=self.aspect_ratio_input.currentText(),
                use_ollama=self.use_ollama_input.isChecked(),
                ollama_model=self.ollama_model_input.text().strip() or "qwen3:8b",
                ollama_host=self.ollama_host_input.text().strip() or "http://localhost:11434",
            )
            rebuilt = builder.build_prompt({"id": scene_id, "text": scene_text})
            prompt_edit.setPlainText(rebuilt)

        btn_reset.clicked.connect(_reset_to_auto_generated)

        def _persist_prompt_and_delete_image():
            """Save prompt to yaml and delete the draft image. Returns True on success."""
            new_prompt = prompt_edit.toPlainText().strip()
            if scene_id is None:
                return False
            try:
                from prompts.visual_beats import (
                    VisualBeat,
                    stub_prompt_row,
                    upsert_prompt_row,
                )

                scene_entry = model_prompts.get(scene_id) or model_prompts.get(str(scene_id)) or {
                    "scene_id": scene_id,
                    "models": {},
                }
                if not isinstance(scene_entry, dict):
                    scene_entry = {"scene_id": scene_id, "models": {}}
                models = scene_entry.setdefault("models", {})
                if not isinstance(models, dict):
                    models = {}
                    scene_entry["models"] = models
                model_entry = models.get(preview_model_key)
                if not isinstance(model_entry, dict):
                    model_entry = {"profile": f"{preview_model_key}.yaml", "prompts": []}
                    models[preview_model_key] = model_entry
                row_to_save = dict(model_row) if model_row is not None else stub_prompt_row(
                    scene_id,
                    preview_model_key,
                    VisualBeat(beat=new_prompt, source="pending"),
                    beat_index,
                )
                row_to_save["text"] = new_prompt
                row_to_save["source"] = "manually_edited"
                row_to_save["beat"] = beat_index
                model_entry["prompts"] = upsert_prompt_row(
                    model_entry.get("prompts", []), row_to_save
                )
                model_prompts[scene_id] = scene_entry
                model_prompts.pop(str(scene_id), None)
                Path(model_prompts_yaml).write_text(
                    yaml.safe_dump(model_prompts, allow_unicode=True, sort_keys=False),
                    encoding="utf-8",
                )
                if beat_index == 1:
                    overrides[scene_id] = new_prompt
                    overrides.pop(str(scene_id), None)
                    with open(overrides_yaml, "w", encoding="utf-8") as fh:
                        yaml.safe_dump(overrides, fh, allow_unicode=True, sort_keys=False)
                    prompts[scene_id] = new_prompt
                    prompts.pop(str(scene_id), None)
                    with open(prompts_yaml, "w", encoding="utf-8") as fh:
                        yaml.safe_dump(prompts, fh, allow_unicode=True, sort_keys=False)
            except Exception as exc:
                QMessageBox.warning(dlg, "Save failed", str(exc))
                return False
            if os.path.exists(image_path):
                try:
                    os.remove(image_path)
                except Exception as exc:
                    QMessageBox.warning(dlg, "Delete failed", str(exc))
                    return False
                    self._prompts_refresh()
            return True

        def _set_running(running: bool):
            btn_save.setEnabled(not running)
            btn_save_clip.setEnabled(not running)
            btn_update_lightbox.setEnabled(not running)
            btn_reset.setEnabled(not running)
            btn_close.setEnabled(not running)
            run_progress.setVisible(running)

        def _reload_image():
            if sip.isdeleted(dlg) or not os.path.exists(image_path):
                return
            fresh = QPixmap(image_path)
            if fresh.isNull():
                return
            rescaled = fresh.scaled(
                img_max_w, img_max_h,
                Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            )
            img_lbl.setPixmap(rescaled)

        def _disconnect_generation_signals():
            try:
                self.controller.pipeline_finished.disconnect(_on_images_done)
            except Exception:
                pass
            try:
                self.controller.pipeline_progress.disconnect(_on_progress)
            except Exception:
                pass

        dlg.finished.connect(lambda _result: _disconnect_generation_signals())

        def _on_progress(value: int, message: str):
            if sip.isdeleted(dlg):
                return
            run_progress.setValue(value)
            run_status.setText(message)

        def _on_images_done(success: bool, payload: str):
            _disconnect_generation_signals()
            if sip.isdeleted(dlg):
                return
            _set_running(False)
            if not success:
                run_status.setText(f"Generation failed: {payload}")
                return
            _reload_image()
            run_progress.setValue(100)
            run_status.setText(f"Scene {scene_id} image updated.")

        def _on_clip_done(success: bool, payload: str):
            _disconnect_generation_signals()
            if sip.isdeleted(dlg):
                return
            _set_running(False)
            run_progress.setValue(100)
            run_status.setText(
                f"Scene {scene_id} preview clip updated." if success
                else f"Clip generation failed: {payload}"
            )

        def _on_lightbox_done(success: bool, payload: str):
            _disconnect_generation_signals()
            if sip.isdeleted(dlg):
                return
            _set_running(False)
            run_progress.setValue(100)
            if success:
                self._refresh_lightbox(only_scene_id=scene_id)
                run_status.setText(f"Scene {scene_id} beat {beat_index} Lightbox variants updated.")
            else:
                run_status.setText(f"Lightbox update failed: {payload}")

        def _save_and_redo():
            if getattr(self.controller, "_thread", None) is not None:
                QMessageBox.warning(dlg, "Pipeline busy", "Wait for the current pipeline operation to finish.")
                return
            if not _persist_prompt_and_delete_image():
                return
            _set_running(True)
            run_progress.setValue(0)
            run_status.setText(
                f"Regenerating scene {scene_id}, beat {beat_index} with {preview_model_key}..."
            )
            self.controller.pipeline_progress.connect(_on_progress)
            self.controller.pipeline_finished.connect(_on_images_done)
            self.controller.run_pipeline("preview_images", {
                "preview_scene_id": scene_id,
                "preview_beat_index": beat_index,
                "preview_model_key": preview_model_key,
                "force_preview_update": True,
            })

        def _redo_clip():
            # Regenerate the preview clip from the already-updated draft image.
            clip_path = os.path.join(
                ProjectLayout(self.project_path_input.text().strip()).draft_clips,
                f"scene_{scene_id:03d}_{preview_model_key}_b{beat_index:02d}_v2.mp4",
            )
            if os.path.exists(clip_path):
                try:
                    os.remove(clip_path)
                except Exception as exc:
                    QMessageBox.warning(dlg, "Delete clip failed", str(exc))
                    return
            _set_running(True)
            run_progress.setValue(0)
            run_status.setText(f"Regenerating scene {scene_id} preview clip...")
            self.controller.pipeline_progress.connect(_on_progress)
            self.controller.pipeline_finished.connect(_on_clip_done)
            self.run_stage("preview_clips")

        btn_save.clicked.connect(_save_and_redo)
        btn_save_clip.clicked.connect(_redo_clip)

        def _update_lightbox():
            if getattr(self.controller, "_thread", None) is not None:
                QMessageBox.warning(dlg, "Pipeline busy", "Wait for the current pipeline operation to finish.")
                return
            _set_running(True)
            run_progress.setValue(0)
            run_status.setText(f"Updating Lightbox for scene {scene_id} beat {beat_index}...")
            self.controller.pipeline_progress.connect(_on_progress)
            self.controller.pipeline_finished.connect(_on_lightbox_done)
            self._pending_lightbox_scene_id = scene_id
            self._pending_lightbox_model_key = preview_model_key
            self.controller.run_pipeline("final_images", {
                "lightbox_scene_id": scene_id,
                "lightbox_beat_index": beat_index,
                "lightbox_model_key": preview_model_key,
                "force_lightbox_update": True,
            })

        btn_update_lightbox.clicked.connect(_update_lightbox)
        btn_row.addWidget(btn_reset)
        btn_row.addWidget(btn_close)
        btn_row.addWidget(btn_save)
        btn_row.addWidget(btn_save_clip)
        btn_row.addWidget(btn_update_lightbox)
        lay.addLayout(btn_row)

        # Suppress grid rebuilds while this dialog's nested event loop is running —
        # a background pipeline finishing mid-dialog would otherwise delete the very
        # card widget whose click opened this dialog, crashing on return to its
        # mousePressEvent. See _refresh_draft_grid().
        self._draft_dialog_depth = getattr(self, "_draft_dialog_depth", 0) + 1
        try:
            dlg.exec()
        finally:
            self._draft_dialog_depth -= 1
        if self._draft_dialog_depth <= 0:
            self._draft_grid_refresh_pending = False
            self._refresh_draft_grid()

    def _refresh_draft_grid(self) -> None:
        if getattr(self, "_draft_dialog_depth", 0) > 0:
            # A draft/prompt dialog's nested event loop is active — rebuilding now
            # would delete widgets still referenced further up the call stack.
            # Defer until the dialog closes (see _open_draft_zoom_dialog).
            self._draft_grid_refresh_pending = True
            return
        project = self.project_path_input.text().strip()
        layout = ProjectLayout(project) if project else None
        stills_dir = layout.preview_images if layout else ""

        def _images_from(folder: str):
            if not folder or not os.path.isdir(folder):
                return []
            return sorted(f for f in os.listdir(folder)
                          if f.lower().endswith((".png", ".jpg", ".jpeg")))

        def _scene_id_from(fname: str) -> int:
            try:
                return int(fname.split("_")[1].split(".")[0])
            except Exception:
                return 0

        scene_entries: dict = {}  # scene_id -> [(dir, fname), ...]
        for fname in _images_from(stills_dir):
            sid = _scene_id_from(fname)
            if sid > 0:
                scene_entries.setdefault(sid, []).append((stills_dir, fname))

        entries = [
            (sid, directory, fname)
            for sid, scene_images in sorted(scene_entries.items())
            for directory, fname in scene_images
        ]
        source_label = "preview images"

        # clear existing cards
        while self._draft_grid_layout.count() > 1:
            item = self._draft_grid_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        if not scene_entries:
            self._draft_status_label.setText("No images found. Run Preview Images (stage 5) first.")
            return

        scenes_yaml = os.path.join(project, "output", "scenes.yaml")
        scene_texts: dict = {}
        if os.path.exists(scenes_yaml):
            try:
                import yaml
                data = yaml.safe_load(Path(scenes_yaml).read_text(encoding="utf-8"))
                for s in (data or {}).get("scenes", []):
                    scene_texts[s["id"]] = s["text"]
            except Exception:
                pass

        self._draft_status_label.setText(f"{len(entries)} image(s) — showing {source_label}")

        for sid, active_dir, fname in entries:
            scene_id = sid

            card = QWidget()
            card.setStyleSheet("background:#1D1B20; border:1px solid #36343B; border-radius:4px;")
            card_layout = QHBoxLayout(card)
            card_layout.setContentsMargins(10, 8, 10, 8)
            card_layout.setSpacing(12)

            img_label = _ClickableImageLabel(os.path.join(active_dir, fname))
            img_label.clicked.connect(self._open_draft_zoom_dialog)
            img_label.setFixedSize(160, 90)
            img_label.setAlignment(Qt.AlignmentFlag.AlignCenter)
            pixmap = _load_thumbnail(os.path.join(active_dir, fname), 160, 90)
            if not pixmap.isNull():
                img_label.setPixmap(pixmap)
            else:
                img_label.setText("(no image)")
            img_label.setToolTip("Click to zoom, edit prompt or regenerate")
            card_layout.addWidget(img_label)

            text_block = QVBoxLayout()
            beat_match = re.search(
                r"_(schnell|zimage)_b(\d+)_v(\d+)\.", fname, re.IGNORECASE
            )
            image_detail = (
                f" | {beat_match.group(1).title()} | Beat {int(beat_match.group(2))}"
                if beat_match else ""
            )
            id_lbl = QLabel(f"Scene {scene_id}{image_detail}")
            id_lbl.setStyleSheet("color:#96BDE2; font-weight:bold; font-size:13px; background:transparent; border:none;")
            text_lbl = QLabel(scene_texts.get(scene_id, ""))
            text_lbl.setWordWrap(True)
            text_lbl.setStyleSheet("color:#E6E1E5; font-size:14px; background:transparent; border:none;")
            text_lbl.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Preferred)
            text_block.addWidget(id_lbl)
            text_block.addWidget(text_lbl)
            text_block.addStretch(1)
            card_layout.addLayout(text_block, 1)

            image_file = os.path.join(active_dir, fname)
            btn_delete = QPushButton("🗑")
            btn_delete.setToolTip("Delete this draft image")
            btn_delete.setFixedSize(28, 28)
            btn_delete.setStyleSheet(
                "QPushButton { color:#E73A4B; background:#1D1B20; border:1px solid #36343B; "
                "border-radius:3px; font-size:16px; padding:0; }"
                "QPushButton:hover { background:#2A282F; }"
            )
            btn_delete.clicked.connect(lambda checked, p=image_file, c=card: self._delete_draft_image(p, c))
            card_layout.addWidget(btn_delete)

            self._draft_grid_layout.insertWidget(self._draft_grid_layout.count() - 1, card)

    # ── Dubbing tab ───────────────────────────────────────────────────────────
    # Color palette (matches dubbing_editor.py)
    _DUB_NOT_DUBBED = ("#0e2a3d", "#5BB4D8")   # dark-blue bg, light-blue icon
    _DUB_TO_REDUB   = ("#3d3000", "#F8B23D")   # amber  — text changed after dub
    _DUB_DUBBED     = ("#0d2e14", "#4CAF50")   # green  — audio up-to-date

    _DUB_BTN_COLORS = {
        "none":      ("#555555", "#444444"),   # grey   — no segments loaded
        "all_stale": ("#c0392b", "#a93226"),   # red    — nothing dubbed yet
        "stale":     ("#e67e22", "#ca6f1e"),   # orange — some need redubbing
        "complete":  ("#27ae60", "#1e8449"),   # green  — all up to date
    }
    _BTN_SS = (
        "QPushButton {{ background-color:{bg}; color:white; font-weight:bold; "
        "font-size:15px; border-radius:5px; padding:4px 14px; border:none; }}"
        "QPushButton:hover {{ background-color:{hv}; }}"
        "QPushButton:pressed {{ background-color:{hv}; }}"
        "QPushButton:disabled {{ background-color:#555; color:#999; }}"
    )

    def _build_dubbing_tab(self) -> QWidget:
        page = QWidget()
        root = QVBoxLayout(page)
        root.setSpacing(4)

        # ── Toolbar ──────────────────────────────────────────────────────────
        bar = QHBoxLayout()
        self._dub_status_label = QLabel("Load scenes to start editing dubbed text.")
        self._dub_status_label.setStyleSheet("color:#8E8B90; font-size:13px;")
        bar.addWidget(self._dub_status_label, 1)

        btn_load = QPushButton("Load from Scenes")
        btn_load.setToolTip("Populate cards from scenes.yaml")
        btn_load.clicked.connect(self._dub_load_from_scenes)

        self._dub_save_btn = QPushButton("💾 Save Dubbing")
        self._dub_save_btn.setToolTip("Save all dubbed text to dubbing.yaml  (Ctrl+S)")
        self._dub_save_btn.clicked.connect(self._dub_save)

        self._dub_all_btn = QPushButton("⏩ Dub All")
        self._dub_all_btn.setToolTip("Synthesise audio for all segments")
        self._dub_all_btn.clicked.connect(self._dub_all)

        self._dub_redub_all_btn = QPushButton("↻ Redub All")
        self._dub_redub_all_btn.setToolTip(
            "Force re-synthesize EVERY segment, even if already dubbed "
            "(use after changing speed, pitch or voice for the whole project)"
        )
        self._dub_redub_all_btn.clicked.connect(lambda: self._dub_all(force=True))

        self._dub_play_btn = QPushButton("▶ Play")
        self._dub_play_btn.setToolTip("Play all dubbed audio starting from the current scene")
        self._dub_play_btn.clicked.connect(self._dub_play_from_current)

        speed_label = QLabel("Speed:")
        self._dub_speed_input = QDoubleSpinBox()
        self._dub_speed_input.setRange(0.5, 2.0)
        self._dub_speed_input.setSingleStep(0.01)
        self._dub_speed_input.setDecimals(2)
        self._dub_speed_input.setValue(1.0)
        self._dub_speed_input.setSuffix("x")
        self._dub_speed_input.setFixedHeight(28)
        self._dub_speed_input.setToolTip("Narration speed (1.0 = normal, 0.95 = 5% slower, 1.10 = 10% faster)")
        self._dub_speed_input.valueChanged.connect(self._dub_speed_changed)

        voice_label = QLabel("Voice:")
        self._dub_voice_input = QComboBox()
        self._populate_tts_voice_combo(self._dub_voice_input)
        self._dub_voice_input.setFixedHeight(28)
        self._dub_voice_input.setMinimumContentsLength(22)
        self._dub_voice_input.setSizeAdjustPolicy(
            QComboBox.SizeAdjustPolicy.AdjustToMinimumContentsLengthWithIcon
        )
        self._dub_voice_input.setToolTip(
            "Italian narration is the VoxCPM2 clone and renders on the 4080 SUPER. "
            "English stays on Edge TTS. Same list as Settings."
        )
        self._dub_voice_input.currentIndexChanged.connect(self._on_tts_voice_changed)

        btn_export_word = QPushButton("📄 Export Word")
        btn_export_word.setToolTip("Export all dubbed text to a .docx file in the project output folder")
        btn_export_word.clicked.connect(self._dub_export_word)

        # Spell-check language toggle (IT / EN — no Off button; spell check always on)
        self._dub_spell_lang = "it"
        self._dub_spell_highlighters: dict = {}  # sid → _SpellHighlighter
        btn_spell_it = QPushButton("🇮🇹 IT")
        btn_spell_en = QPushButton("🇬🇧 EN")
        for b in (btn_spell_it, btn_spell_en):
            b.setFixedHeight(28)
        self._dub_spell_btns = {"it": btn_spell_it, "en": btn_spell_en}
        btn_spell_it.clicked.connect(lambda: self._dub_set_spell_lang("it"))
        btn_spell_en.clicked.connect(lambda: self._dub_set_spell_lang("en"))
        self._dub_update_spell_btn_style()

        btn_find = QPushButton("🔍 Find")
        btn_find.setToolTip("Open Find / Replace panel  (Ctrl+F)")
        btn_find.setFixedHeight(28)
        btn_find.clicked.connect(self._dub_toggle_find_panel)

        self._dub_duration_label = QLabel("00:00")
        self._dub_duration_label.setToolTip("Overall length of dubbed scenes")
        self._dub_duration_label.setAlignment(
            Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter
        )
        self._dub_duration_label.setStyleSheet(
            "color:#E6E1E5; font-size:14px; font-weight:bold;"
        )

        bar.addWidget(btn_load)
        bar.addWidget(self._dub_save_btn)
        bar.addWidget(self._dub_all_btn)
        bar.addWidget(self._dub_redub_all_btn)
        bar.addWidget(self._dub_play_btn)
        bar.addWidget(speed_label)
        bar.addWidget(self._dub_speed_input)
        bar.addWidget(voice_label)
        bar.addWidget(self._dub_voice_input)
        bar.addWidget(btn_export_word)
        bar.addWidget(btn_find)
        bar.addWidget(btn_spell_it)
        bar.addWidget(btn_spell_en)
        bar.addStretch(1)   # pushes status label to expand on the left
        bar.addWidget(self._dub_duration_label)
        root.addLayout(bar)

        # ── Find / Replace panel (hidden by default) ──────────────────────────
        self._dub_find_panel = QWidget()
        self._dub_find_panel.setVisible(False)
        fp = QHBoxLayout(self._dub_find_panel)
        fp.setContentsMargins(0, 2, 0, 2)
        fp.setSpacing(4)

        self._dub_find_input = QLineEdit()
        self._dub_find_input.setPlaceholderText("Find…")
        self._dub_find_input.setFixedHeight(26)
        self._dub_find_input.returnPressed.connect(self._dub_find_next)
        self._dub_find_input.textChanged.connect(lambda: setattr(self, "_dub_find_cursor", None))

        self._dub_replace_input = QLineEdit()
        self._dub_replace_input.setPlaceholderText("Replace with…")
        self._dub_replace_input.setFixedHeight(26)

        self._dub_find_case = QCheckBox("Match case")
        self._dub_find_word = QCheckBox("Whole word")

        btn_fn = QPushButton("▼ Next")
        btn_fn.setFixedHeight(26)
        btn_fn.clicked.connect(self._dub_find_next)
        btn_fp = QPushButton("▲ Prev")
        btn_fp.setFixedHeight(26)
        btn_fp.clicked.connect(self._dub_find_prev)
        btn_repl = QPushButton("Replace")
        btn_repl.setFixedHeight(26)
        btn_repl.clicked.connect(self._dub_replace_one)
        btn_repl_all = QPushButton("Replace All")
        btn_repl_all.setFixedHeight(26)
        btn_repl_all.clicked.connect(self._dub_replace_all)
        btn_close_find = QPushButton("X")
        btn_close_find.setFixedSize(26, 26)
        btn_close_find.setToolTip("Close find/replace panel")
        btn_close_find.setStyleSheet("QPushButton { color: #E6E1E5; font-weight: bold; }")
        btn_close_find.clicked.connect(self._dub_close_find_panel)

        self._dub_find_status = QLabel("")
        self._dub_find_status.setStyleSheet("color:#8E8B90; font-size:13px;")

        fp.addWidget(QLabel("Find:"))
        fp.addWidget(self._dub_find_input, 2)
        fp.addWidget(QLabel("Replace:"))
        fp.addWidget(self._dub_replace_input, 2)
        fp.addWidget(self._dub_find_case)
        fp.addWidget(self._dub_find_word)
        fp.addWidget(btn_fp)
        fp.addWidget(btn_fn)
        fp.addWidget(btn_repl)
        fp.addWidget(btn_repl_all)
        fp.addWidget(self._dub_find_status, 1)
        fp.addWidget(btn_close_find)
        root.addWidget(self._dub_find_panel)

        # Ctrl+F shortcut to open the panel
        _find_sc = QShortcut(QKeySequence("Ctrl+F"), page)
        _find_sc.activated.connect(self._dub_open_find_panel)

        # ── Progress bar (shown only during Dub All) ──────────────────────────
        self._dub_progress = QProgressBar()
        self._dub_progress.setRange(0, 100)
        self._dub_progress.setFixedHeight(6)
        self._dub_progress.setTextVisible(False)
        self._dub_progress.setStyleSheet(
            "QProgressBar { background:#0F0D13; border:none; }"
            "QProgressBar::chunk { background:#4CAF50; }"
        )
        self._dub_progress.setVisible(False)
        root.addWidget(self._dub_progress)

        # ── Segment cards ─────────────────────────────────────────────────────
        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        self._dub_cards_widget = QWidget()
        self._dub_cards_layout = QVBoxLayout(self._dub_cards_widget)
        self._dub_cards_layout.setSpacing(6)
        self._dub_cards_layout.addStretch(1)
        scroll.setWidget(self._dub_cards_widget)
        self._dub_scroll_area = scroll
        root.addWidget(scroll, 1)

        return page

    def _beats_output_dir(self) -> str:
        project = self.project_path_input.text().strip()
        return os.path.join(project, "output") if project else ""

    def _build_beats_tab(self) -> QWidget:
        page = QWidget()
        self._beats_page = page
        root = QVBoxLayout(page)
        root.setSpacing(6)

        header_row = QHBoxLayout()
        header_row.setSpacing(6)
        self._beats_status_label = QLabel(
            "Extract shared visual beats, review them against the narration, then build prompts."
        )
        self._beats_status_label.setStyleSheet("color:#8E8B90; font-size:13px;")
        self._beats_status_label.setWordWrap(True)
        header_row.addWidget(self._beats_status_label, 1)

        self._beats_text_size = self._BEATS_TEXT_SIZE_DEFAULT
        reset_a = QPushButton("A")
        reset_a.setObjectName("beatsTextSizeReset")
        reset_a.setFixedSize(28, 28)
        reset_a.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
        reset_a.setToolTip("Reset text size to default")
        reset_a.setStyleSheet(
            "QPushButton { background:transparent; border:none; color:#E6E1E5; "
            "font-weight:bold; font-size:18px; padding:0; min-height:24px; }"
            "QPushButton:hover { color:#96BDE2; }"
        )
        reset_a.clicked.connect(self._beats_reset_text_size)
        self._beats_text_size_slider = QSlider(Qt.Orientation.Horizontal)
        self._beats_text_size_slider.setRange(self._BEATS_TEXT_SIZE_MIN, self._BEATS_TEXT_SIZE_MAX)
        self._beats_text_size_slider.setValue(self._BEATS_TEXT_SIZE_DEFAULT)
        self._beats_text_size_slider.setFixedWidth(120)
        self._beats_text_size_slider.setToolTip("Adjust text size for the Beats tab")
        self._beats_text_size_slider.valueChanged.connect(self._beats_set_text_size)
        self._beats_text_size_label = QLabel(f"{self._BEATS_TEXT_SIZE_DEFAULT}px")
        self._beats_text_size_label.setObjectName("beatsTextSizeValue")
        self._beats_text_size_label.setFixedWidth(44)
        self._beats_text_size_label.setStyleSheet("color:#8E8B90; font-size:12px; border:none;")
        header_row.addWidget(reset_a)
        header_row.addWidget(self._beats_text_size_slider)
        header_row.addWidget(self._beats_text_size_label)
        root.addLayout(header_row)

        notes_label = QLabel("Beat extraction notes")
        notes_label.setStyleSheet("font-weight:bold;")
        root.addWidget(notes_label)
        self._beats_notes_editor = QPlainTextEdit()
        self._beats_notes_editor.setMaximumHeight(90)
        self._beats_notes_editor.setPlaceholderText(
            "Optional instructions for Qwen on the next Regenerate Beats run. "
            "Example: one beat per visual action; keep named people; do not illustrate commentary."
        )
        root.addWidget(self._beats_notes_editor)

        notes_row = QHBoxLayout()
        self._beats_include_examples = QCheckBox("Use my saved corrections as Qwen examples")
        self._beats_include_examples.setChecked(True)
        self._beats_include_examples.setToolTip(
            "When you Save Beat after changing Qwen's extraction, that before/after pair "
            "is stored and sent with the next beat extraction."
        )
        notes_row.addWidget(self._beats_include_examples)
        notes_row.addStretch(1)
        btn_save_notes = QPushButton("Save Notes")
        btn_save_notes.setToolTip("Save extraction notes without regenerating beats")
        btn_save_notes.clicked.connect(self._beats_save_notes)
        self._beats_regenerate_btn = QPushButton("Regenerate Beats")
        self._beats_regenerate_btn.setToolTip(
            "Re-extract shared visual beats for every scene. Does not generate image prompts."
        )
        self._beats_regenerate_btn.clicked.connect(self._beats_regenerate_all)
        notes_row.addWidget(btn_save_notes)
        notes_row.addWidget(self._beats_regenerate_btn)
        root.addLayout(notes_row)

        self._beats_progress = QProgressBar()
        self._beats_progress.setRange(0, 100)
        self._beats_progress.setFixedHeight(8)
        self._beats_progress.setTextVisible(False)
        self._beats_progress.setVisible(False)
        self._beats_progress.setStyleSheet(
            "QProgressBar { background:#0F0D13; border:none; }"
            "QProgressBar::chunk { background:#4CAF50; }"
        )
        root.addWidget(self._beats_progress)

        scroll = QScrollArea()
        scroll.setWidgetResizable(True)
        scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
        cards_widget = QWidget()
        self._beats_cards_layout = QVBoxLayout(cards_widget)
        self._beats_cards_layout.setSpacing(8)
        self._beats_cards_layout.addStretch(1)
        scroll.setWidget(cards_widget)
        root.addWidget(scroll, 1)
        self._beats_apply_text_size()
        return page

    def _beats_reset_text_size(self) -> None:
        self._beats_set_text_size(self._BEATS_TEXT_SIZE_DEFAULT)

    def _beats_set_text_size(self, size: int) -> None:
        size = max(self._BEATS_TEXT_SIZE_MIN, min(self._BEATS_TEXT_SIZE_MAX, int(size)))
        self._beats_text_size = size
        slider = getattr(self, "_beats_text_size_slider", None)
        if slider is not None and slider.value() != size:
            slider.blockSignals(True)
            slider.setValue(size)
            slider.blockSignals(False)
        label = getattr(self, "_beats_text_size_label", None)
        if label is not None:
            label.setText(f"{size}px")
        self._beats_apply_text_size()

    def _beats_apply_text_size(self) -> None:
        page = getattr(self, "_beats_page", None)
        if page is None:
            return
        size = getattr(self, "_beats_text_size", self._BEATS_TEXT_SIZE_DEFAULT)
        skip = {"beatsTextSizeReset", "beatsTextSizeValue"}
        for widget in page.findChildren(QWidget):
            if widget.objectName() in skip:
                continue
            if not isinstance(widget, (QLabel, QPlainTextEdit, QPushButton, QCheckBox)):
                continue
            style = widget.styleSheet() or ""
            if self._BEATS_FONT_SIZE_RE.search(style):
                widget.setStyleSheet(self._BEATS_FONT_SIZE_RE.sub(f"font-size:{size}px", style))
            else:
                widget.setStyleSheet(f"{style} font-size:{size}px;".strip())
        notes = getattr(self, "_beats_notes_editor", None)
        if notes is not None:
            notes.setMaximumHeight(max(90, int(90 * size / self._BEATS_TEXT_SIZE_DEFAULT)))

    def _beats_save_notes(self) -> None:
        from prompts.beat_feedback import load_beat_feedback, save_beat_feedback

        output_dir = self._beats_output_dir()
        if not output_dir:
            QMessageBox.warning(self, "No project", "Open a project before saving beat notes.")
            return
        os.makedirs(output_dir, exist_ok=True)
        feedback = load_beat_feedback(output_dir)
        feedback["extraction_notes"] = self._beats_notes_editor.toPlainText().strip()
        feedback["include_examples"] = self._beats_include_examples.isChecked()
        save_beat_feedback(output_dir, feedback)
        example_count = len(feedback.get("examples") or [])
        self._beats_status_label.setText(
            f"Saved beat notes ({example_count} correction example(s) kept for Qwen)."
        )

    def _beats_set_busy(self, running: bool, message: str = "") -> None:
        if hasattr(self, "_beats_regenerate_btn"):
            self._beats_regenerate_btn.setEnabled(not running)
        for btn in getattr(self, "_beats_add_buttons", []):
            if not sip.isdeleted(btn):
                btn.setEnabled(not running)
        if hasattr(self, "_beats_progress"):
            self._beats_progress.setVisible(running)
            if running:
                self._beats_progress.setValue(0)
        if message:
            self._beats_status_label.setText(message)

    def _beats_regenerate_all(self) -> None:
        path = self.project_path_input.text().strip()
        if not path:
            QMessageBox.warning(self, "No project", "Open a project first.")
            return
        if getattr(self.controller, "_thread", None) is not None:
            QMessageBox.warning(
                self,
                "Pipeline busy",
                "Wait for the current pipeline operation to finish before regenerating beats.",
            )
            return
        answer = QMessageBox.question(
            self,
            "Regenerate beats",
            "Replace extracted visual beats for every scene?\n\n"
            "Image prompts are not generated. Review the new beats, then use "
            "Build Prompts or Regenerate Prompts on a beat.\n\n"
            "Manual beat edits in this project will be overwritten. Saved "
            "corrections still teach the next extraction.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
            QMessageBox.StandardButton.Yes,
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        self._beats_save_notes()
        if os.path.abspath(path) != os.path.abspath(self.controller.project_path or ""):
            self.controller.set_project_path(path)
        self._beats_run_pending = True
        self._beats_set_busy(True, "Extracting visual beats with Qwen. This can take a while per scene...")
        self.controller.run_pipeline("beats", {
            "beat_extraction_notes": self._beats_notes_editor.toPlainText().strip(),
            "include_beat_examples": self._beats_include_examples.isChecked(),
        })

    def _beats_refresh(self) -> None:
        if not hasattr(self, "_beats_cards_layout"):
            return
        layout = self._beats_cards_layout
        self._beats_add_buttons = []
        while layout.count() > 1:
            item = layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()

        from prompts.beat_feedback import load_beat_feedback
        from prompts.visual_beats import normalize_stored_beats

        project = self.project_path_input.text().strip()
        if not project:
            self._beats_status_label.setText("Open a project to review visual beats.")
            self._beats_apply_text_size()
            return

        output = os.path.join(project, "output")
        feedback = load_beat_feedback(output)
        self._beats_notes_editor.blockSignals(True)
        self._beats_notes_editor.setPlainText(str(feedback.get("extraction_notes") or ""))
        self._beats_notes_editor.blockSignals(False)
        self._beats_include_examples.setChecked(bool(feedback.get("include_examples", True)))

        scenes, _dubbing, _prompts, _overrides = self._prompts_project_data()
        if not scenes:
            self._beats_status_label.setText("No scenes found. Split scenes from the Script tab first.")
            self._beats_apply_text_size()
            return

        try:
            model_prompts = yaml.safe_load(
                Path(os.path.join(output, "model_prompts.yaml")).read_text(encoding="utf-8")
            ) or {}
        except Exception:
            model_prompts = {}

        single_beat_scenes = 0
        for scene in scenes:
            sid = int(scene["id"])
            narration = str(scene.get("text") or "")
            scene_entry = model_prompts.get(sid) or model_prompts.get(str(sid)) or {}
            beats = normalize_stored_beats(
                scene_entry.get("visual_beats", []) if isinstance(scene_entry, dict) else []
            )
            if len(beats) <= 1:
                single_beat_scenes += 1

            card = QWidget()
            card.setObjectName("beatSceneCard")
            card.setStyleSheet(
                "QWidget#beatSceneCard { background:#1D1B20; border:1px solid #36343B; border-radius:4px; }"
            )
            card_layout = QVBoxLayout(card)
            card_layout.setContentsMargins(10, 8, 10, 8)
            card_layout.setSpacing(4)

            sentence_count = len([
                part.strip() for part in re.split(r"(?<=[.!?])\s+", narration) if part.strip()
            ])
            title = QLabel(
                f"Scene {sid}  ·  {len(beats)} visual beat(s)"
                + (f"  ·  {sentence_count} sentences in narration" if sentence_count else "")
            )
            title.setStyleSheet("color:#96BDE2; font-weight:bold; font-size:13px; border:none;")
            header = QHBoxLayout()
            header.setContentsMargins(0, 0, 0, 0)
            header.setSpacing(8)
            header.addWidget(title, 1)
            add_btn = QPushButton("Add Beat")
            add_btn.setToolTip("Add a visual beat after the existing beats in this scene")
            add_btn.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
            add_btn.setEnabled(getattr(self.controller, "_thread", None) is None)
            add_btn.clicked.connect(lambda _checked=False, s=sid: self._beats_add_beat(s))
            header.addWidget(add_btn)
            self._beats_add_buttons.append(add_btn)
            card_layout.addLayout(header)

            narration_label = QLabel(narration or "(empty narration)")
            narration_label.setWordWrap(True)
            narration_label.setStyleSheet(
                "color:#96BDE2; font-size:14px; background:#131118; "
                "border:1px solid #2a2830; border-radius:2px; padding:6px;"
            )
            card_layout.addWidget(narration_label)

            if not beats:
                empty = QLabel(
                    "No camera-ready beat in this narration. Commentary-only scenes stay empty."
                )
                empty.setStyleSheet("color:#8E8B90; font-size:14px; border:none;")
                card_layout.addWidget(empty)
            for index, beat in enumerate(beats, 1):
                manual = beat.source == "manually_edited"
                added = beat.source == "user_added"
                heading = f"{index}. {beat.beat}"
                if manual:
                    heading += "  ·  manual"
                elif added:
                    heading += "  ·  new"
                beat_label = QLabel(heading)
                beat_label.setWordWrap(True)
                beat_label.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
                beat_label.setToolTip("Open this visual beat")
                beat_label.setStyleSheet(
                    "color:#9FD6B8; font-size:14px; background:#131118; "
                    "border:1px solid #2a2830; border-radius:2px; padding:5px;"
                )
                beat_label.mousePressEvent = (
                    lambda event, s=sid, beat_index=index:
                    self._open_beat_editor(s, beat_index)
                )
                card_layout.addWidget(beat_label)
                if beat.source_quote:
                    quote = QLabel(f"quote: {beat.source_quote}")
                    quote.setWordWrap(True)
                    quote.setStyleSheet("color:#8E8B90; font-size:13px; border:none; padding-left:8px;")
                    quote.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
                    quote.mousePressEvent = (
                        lambda event, s=sid, beat_index=index:
                        self._open_beat_editor(s, beat_index)
                    )
                    card_layout.addWidget(quote)

            layout.insertWidget(layout.count() - 1, card)

        example_count = len(feedback.get("examples") or [])
        hint = ""
        if scenes and single_beat_scenes == len(scenes):
            hint = (
                " Each scene currently has one stored beat, usually a first-sentence fallback "
                "from the last prompt build. Click Regenerate Beats to extract every visual moment."
            )
        self._beats_status_label.setText(
            f"{len(scenes)} scene(s). Beats are shared by every image model. "
            f"{example_count} correction example(s) will be sent to Qwen on the next extraction."
            + hint
        )
        self._beats_apply_text_size()

    def _beats_add_beat(self, scene_id: int) -> None:
        from prompts.model_prompt_service import MODEL_KEYS
        from prompts.visual_beats import (
            VisualBeat,
            beats_as_dicts,
            normalize_stored_beats,
            sync_model_prompts_to_beats,
        )

        project = self.project_path_input.text().strip()
        if not project:
            QMessageBox.warning(self, "No project", "Open a project first.")
            return
        if getattr(self.controller, "_thread", None) is not None:
            QMessageBox.warning(
                self,
                "Pipeline busy",
                "Wait for the current pipeline operation to finish before adding a beat.",
            )
            return

        prompts_path = os.path.join(project, "output", "model_prompts.yaml")
        scenes, _dubbing, _prompts, _overrides = self._prompts_project_data()
        scene = next((item for item in scenes if int(item["id"]) == scene_id), {})
        narration = str(scene.get("text") or "")
        try:
            data = yaml.safe_load(Path(prompts_path).read_text(encoding="utf-8")) or {}
        except Exception:
            data = {}
        if not isinstance(data, dict):
            data = {}
        scene_entry = data.get(scene_id) or data.get(str(scene_id)) or {
            "scene_id": scene_id,
            "visual_beats": [],
            "visual_beats_source": narration,
            "models": {},
        }
        if not isinstance(scene_entry, dict):
            scene_entry = {
                "scene_id": scene_id,
                "visual_beats": [],
                "visual_beats_source": narration,
                "models": {},
            }
        beats = normalize_stored_beats(scene_entry.get("visual_beats", []))
        beats.append(VisualBeat(
            beat="New visual beat",
            source_quote="",
            source="user_added",
        ))
        scene_entry["scene_id"] = scene_id
        scene_entry["visual_beats"] = beats_as_dicts(beats)
        scene_entry["visual_beats_source"] = str(
            scene_entry.get("visual_beats_source") or narration
        )
        scene_entry["models"] = sync_model_prompts_to_beats(
            scene_entry.get("models", {}),
            beats,
            scene_id,
            MODEL_KEYS,
        )
        data[scene_id] = scene_entry
        data.pop(str(scene_id), None)
        os.makedirs(os.path.dirname(prompts_path), exist_ok=True)
        Path(prompts_path).write_text(
            yaml.safe_dump(data, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )
        self._beats_refresh()
        self._prompts_refresh(only_scene_id=scene_id)
        self._beats_status_label.setText(
            f"Added visual beat {len(beats)} to scene {scene_id}."
        )
        self._open_beat_editor(scene_id, len(beats))

    def _set_unsaved_button_style(self, button: QPushButton, needs_save: bool) -> None:
        button.setStyleSheet(self._UNSAVED_BUTTON_STYLE if needs_save else "")

    def _confirm_create_missing_beat(
        self, host, scene_id: int, beat_index: int, stored_count: int
    ) -> bool:
        box = QMessageBox(host)
        box.setIcon(QMessageBox.Icon.Question)
        box.setWindowTitle("Beat unavailable")
        box.setText(f"Scene {scene_id} has no beat {beat_index}.")
        if stored_count <= 0:
            extra = f"Create beat {beat_index} as a new locked shot?"
        elif beat_index == stored_count + 1:
            extra = f"Create beat {beat_index} as a new locked shot?"
        else:
            extra = (
                f"{stored_count} beat(s) are stored now. Create beat {beat_index}? "
                f"Beats {stored_count + 1}–{beat_index} will be added so this still "
                f"keeps its beat number."
            )
        box.setInformativeText(
            "This still may be leftover from a previous beat list. " + extra
        )
        create_btn = box.addButton("Create Beat", QMessageBox.ButtonRole.AcceptRole)
        box.addButton("Cancel", QMessageBox.ButtonRole.RejectRole)
        box.setDefaultButton(create_btn)
        box.exec()
        return box.clickedButton() is create_btn

    def _seed_text_for_missing_beat(self, scene_entry: dict, beat_index: int) -> str:
        from prompts.visual_beats import find_prompt_row

        models = scene_entry.get("models") if isinstance(scene_entry, dict) else None
        if isinstance(models, dict):
            for entry in models.values():
                if not isinstance(entry, dict):
                    continue
                rows = entry.get("prompts", [])
                if not isinstance(rows, list):
                    continue
                row = find_prompt_row(rows, beat_index)
                if not isinstance(row, dict):
                    continue
                text = str(row.get("visual_beat") or row.get("text") or "").strip()
                if text:
                    return text
        return "New visual beat"

    def _open_beat_editor(self, scene_id: int, beat_index: int, parent=None) -> None:
        from PyQt6.QtWidgets import QDialog, QTextEdit
        from prompts.beat_feedback import (
            load_beat_feedback,
            record_correction,
            save_beat_feedback,
        )
        from prompts.model_prompt_service import MODEL_KEYS
        from prompts.visual_beats import (
            VisualBeat,
            beats_as_dicts,
            normalize_stored_beats,
            quote_in_narration,
            sync_model_prompts_to_beats,
        )

        project = self.project_path_input.text().strip()
        if not project:
            return
        prompts_path = os.path.join(project, "output", "model_prompts.yaml")
        scenes, _dubbing, _prompts, _overrides = self._prompts_project_data()
        scene = next((item for item in scenes if int(item["id"]) == scene_id), {})
        narration = str(scene.get("text") or "")
        try:
            data = yaml.safe_load(Path(prompts_path).read_text(encoding="utf-8")) or {}
        except Exception:
            data = {}
        if not isinstance(data, dict):
            data = {}
        scene_entry = data.get(scene_id) or data.get(str(scene_id)) or {}
        if not isinstance(scene_entry, dict):
            scene_entry = {
                "scene_id": scene_id,
                "visual_beats": [],
                "visual_beats_source": narration,
                "models": {},
            }
        beats = normalize_stored_beats(scene_entry.get("visual_beats", []))
        host = parent or self
        if beat_index < 1:
            QMessageBox.warning(
                host, "Beat unavailable", f"Scene {scene_id} has no beat {beat_index}."
            )
            return
        if beat_index > len(beats):
            if not self._confirm_create_missing_beat(
                host, scene_id, beat_index, len(beats)
            ):
                return
            if getattr(self.controller, "_thread", None) is not None:
                QMessageBox.warning(
                    host,
                    "Pipeline busy",
                    "Wait for the current pipeline operation to finish before adding a beat.",
                )
                return
            seed = self._seed_text_for_missing_beat(scene_entry, beat_index)
            while len(beats) < beat_index:
                target = len(beats) + 1 == beat_index
                beats.append(VisualBeat(
                    beat=seed if target else "New visual beat",
                    source="user_added",
                ))
            scene_entry["scene_id"] = scene_id
            scene_entry["visual_beats"] = beats_as_dicts(beats)
            scene_entry["visual_beats_source"] = str(
                scene_entry.get("visual_beats_source") or narration
            )
            scene_entry["models"] = sync_model_prompts_to_beats(
                scene_entry.get("models", {}),
                beats,
                scene_id,
                MODEL_KEYS,
            )
            data[scene_id] = scene_entry
            data.pop(str(scene_id), None)
            os.makedirs(os.path.dirname(prompts_path), exist_ok=True)
            Path(prompts_path).write_text(
                yaml.safe_dump(data, allow_unicode=True, sort_keys=False),
                encoding="utf-8",
            )
            self._beats_refresh()
            self._prompts_refresh(only_scene_id=scene_id)
        original = beats[beat_index - 1]

        dialog = QDialog(host)
        dialog.setModal(True)
        dialog.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
        dialog.setWindowTitle(f"Scene {scene_id} | Visual beat {beat_index}")
        dialog.resize(900, 720)
        layout = QVBoxLayout(dialog)

        popup_controls = QHBoxLayout()
        popup_controls.addStretch(1)
        popup_controls.addWidget(QLabel("Text size:"))
        font_slider = QSlider(Qt.Orientation.Horizontal)
        font_slider.setRange(8, 36)
        font_slider.setValue(17)
        font_slider.setFixedWidth(120)
        font_slider.setToolTip("Adjust popup text size")
        popup_controls.addWidget(font_slider)
        font_size_label = QLabel("17px")
        font_size_label.setFixedWidth(48)
        popup_controls.addWidget(font_size_label)
        fullscreen_button = QPushButton("⛶")
        fullscreen_button.setFixedSize(30, 30)
        fullscreen_button.setToolTip("Toggle full screen")
        popup_controls.addWidget(fullscreen_button)
        layout.addLayout(popup_controls)

        popup_text_editors = []

        def _readonly_section(title: str, text: str, height: int, color: str):
            title_label = QLabel(title)
            title_label.setStyleSheet(f"color:{color}; font-weight:bold;")
            layout.addWidget(title_label)
            editor = QTextEdit()
            editor.setPlainText(text)
            editor.setReadOnly(True)
            editor.setFixedHeight(height)
            palette = editor.palette()
            palette.setColor(editor.backgroundRole(), QColor("#131118"))
            palette.setColor(editor.foregroundRole(), QColor(color))
            palette.setColor(palette.ColorRole.Base, QColor("#131118"))
            palette.setColor(palette.ColorRole.Text, QColor(color))
            editor.setPalette(palette)
            layout.addWidget(editor)
            popup_text_editors.append((editor, color, height))

        def _editable_section(title: str, text: str, height: int, color: str,
                              tooltip: str = "") -> QTextEdit:
            title_label = QLabel(title)
            title_label.setStyleSheet(f"color:{color}; font-weight:bold;")
            if tooltip:
                title_label.setToolTip(tooltip)
            layout.addWidget(title_label)
            editor = QTextEdit()
            editor.setPlainText(text)
            editor.setFixedHeight(height)
            if tooltip:
                editor.setToolTip(tooltip)
            layout.addWidget(editor)
            popup_text_editors.append((editor, color, height))
            return editor

        _readonly_section("Scene narration", narration, 90, "#96BDE2")
        quote_editor = _editable_section(
            "Source quote (verbatim from narration)",
            original.source_quote,
            70,
            "#E6E1E5",
            "The exact words in the narration this shot is taken from. Prompts may not leave this quote.",
        )
        subject_editor = _editable_section(
            "Subject",
            original.subject,
            48,
            "#E6E1E5",
            "Who or what is on camera. Copied from the quote only.",
        )
        action_editor = _editable_section(
            "Action",
            original.action,
            48,
            "#E6E1E5",
            "What is happening in the frame. Copied from the quote only.",
        )
        setting_editor = _editable_section(
            "Setting",
            original.setting,
            48,
            "#E6E1E5",
            "Place or time of day visible in the quote.",
        )
        objects_editor = _editable_section(
            "Objects (one per line)",
            "\n".join(original.objects),
            70,
            "#E6E1E5",
            "Visible props named in the quote. One item per line.",
        )
        beat_editor = _editable_section(
            "English visual beat",
            original.beat,
            80,
            "#9FD6B8",
            "One English sentence that restates only the visible facts. This is the locked shot for every image model.",
        )

        def _set_popup_font_size(size: int):
            font_size_label.setText(f"{size}px")
            for editor, color, _normal_height in popup_text_editors:
                font = editor.font()
                font.setPixelSize(size)
                text_format = QTextCharFormat()
                text_format.setFont(font)
                text_format.setForeground(QColor(color))
                cursor = editor.textCursor()
                cursor_position = cursor.position()
                cursor.select(QTextCursor.SelectionType.Document)
                cursor.mergeCharFormat(text_format)
                cursor.clearSelection()
                cursor.setPosition(min(cursor_position, len(editor.toPlainText())))
                editor.setTextCursor(cursor)
                editor.setCurrentCharFormat(text_format)

        def _set_sections_expanded(expanded: bool):
            for editor, _color, normal_height in popup_text_editors:
                if expanded:
                    editor.setMinimumHeight(48)
                    editor.setMaximumHeight(16777215)
                    layout.setStretchFactor(editor, 1)
                else:
                    editor.setFixedHeight(normal_height)
                    layout.setStretchFactor(editor, 0)

        def _toggle_fullscreen():
            if dialog.isFullScreen():
                _set_sections_expanded(False)
                dialog.showNormal()
                fullscreen_button.setText("⛶")
                fullscreen_button.setToolTip("Enter full screen")
            else:
                _set_sections_expanded(True)
                dialog.showFullScreen()
                fullscreen_button.setText("▣")
                fullscreen_button.setToolTip("Exit full screen")

        font_slider.valueChanged.connect(_set_popup_font_size)
        fullscreen_button.clicked.connect(_toggle_fullscreen)
        _set_popup_font_size(font_slider.value())

        status = QLabel("")
        status.setStyleSheet("color:#8E8B90; font-size:13px;")
        layout.addWidget(status)
        progress = QProgressBar()
        progress.setRange(0, 100)
        progress.setVisible(False)
        layout.addWidget(progress)

        actions = QHBoxLayout()
        actions.addStretch(1)
        cancel = QPushButton("Close")
        save = QPushButton("Save Beat")
        regenerate = QPushButton("Regenerate Prompts")
        regenerate.setToolTip(
            "Generate image prompts for this beat on every enabled model, leaving other beats unchanged."
        )
        actions.addWidget(cancel)
        actions.addWidget(save)
        actions.addWidget(regenerate)
        layout.addLayout(actions)

        def _read_beat() -> VisualBeat:
            objects = [
                line.strip()
                for line in objects_editor.toPlainText().splitlines()
                if line.strip()
            ]
            return VisualBeat(
                beat=beat_editor.toPlainText().strip(),
                source_quote=quote_editor.toPlainText().strip(),
                subject=subject_editor.toPlainText().strip(),
                action=action_editor.toPlainText().strip(),
                setting=setting_editor.toPlainText().strip(),
                objects=objects,
                source="manually_edited",
            )

        def _beat_snapshot(beat: VisualBeat) -> tuple:
            return (
                beat.beat,
                beat.source_quote,
                beat.subject,
                beat.action,
                beat.setting,
                tuple(beat.objects),
            )

        saved_beat_state = {
            "snapshot": _beat_snapshot(original),
            "unsaved_new": original.source == "user_added",
        }

        def _update_save_state():
            current = _read_beat()
            changed = _beat_snapshot(current) != saved_beat_state["snapshot"]
            self._set_unsaved_button_style(
                save, changed or saved_beat_state["unsaved_new"]
            )

        def _persist_beat(corrected: VisualBeat) -> bool:
            if not corrected.beat and not corrected.source_quote:
                QMessageBox.warning(dialog, "Empty beat", "Enter a source quote or English beat before saving.")
                return False
            if corrected.source_quote and not quote_in_narration(corrected.source_quote, narration):
                answer = QMessageBox.question(
                    dialog,
                    "Quote not in narration",
                    "The source quote is not a verbatim substring of the scene narration. "
                    "Save anyway?",
                )
                if answer != QMessageBox.StandardButton.Yes:
                    return False
            beats[beat_index - 1] = corrected
            scene_entry["visual_beats"] = beats_as_dicts(beats)
            scene_entry["visual_beats_source"] = str(
                scene_entry.get("visual_beats_source") or narration
            )
            scene_entry["models"] = sync_model_prompts_to_beats(
                scene_entry.get("models", {}),
                beats,
                scene_id,
                MODEL_KEYS,
            )
            data[scene_id] = scene_entry
            data.pop(str(scene_id), None)
            os.makedirs(os.path.dirname(prompts_path), exist_ok=True)
            Path(prompts_path).write_text(
                yaml.safe_dump(data, allow_unicode=True, sort_keys=False),
                encoding="utf-8",
            )
            output_dir = os.path.join(project, "output")
            feedback = load_beat_feedback(output_dir)
            if original.source != "user_added" and record_correction(
                feedback,
                scene_id=scene_id,
                narration=narration,
                original=original,
                corrected=corrected,
            ):
                save_beat_feedback(output_dir, feedback)
            return True

        def _save(close_dialog: bool = False) -> bool:
            corrected = _read_beat()
            if not _persist_beat(corrected):
                return False
            saved_beat_state["snapshot"] = _beat_snapshot(corrected)
            saved_beat_state["unsaved_new"] = False
            _update_save_state()
            status.setText("Beat saved. Use Regenerate Prompts to rewrite model prompts for this shot.")
            self._beats_refresh()
            self._prompts_refresh()
            if close_dialog:
                dialog.accept()
            return True

        def _set_running(running: bool):
            save.setEnabled(not running)
            regenerate.setEnabled(not running)
            cancel.setEnabled(not running)
            progress.setVisible(running)

        def _show_progress(value: int, message: str):
            if sip.isdeleted(dialog):
                return
            progress.setValue(value)
            status.setText(message)

        def _disconnect_signals():
            try:
                self.controller.pipeline_finished.disconnect(_on_prompts_done)
            except Exception:
                pass
            try:
                self.controller.pipeline_progress.disconnect(_show_progress)
            except Exception:
                pass

        def _on_prompts_done(success: bool, payload: str):
            _disconnect_signals()
            if sip.isdeleted(dialog):
                return
            _set_running(False)
            progress.setValue(100)
            if success:
                status.setText("Prompts regenerated for this beat on every enabled model.")
                self._beats_refresh()
                self._prompts_refresh()
            else:
                status.setText(f"Prompt regeneration failed: {payload}")

        def _regenerate_prompts():
            if getattr(self.controller, "_thread", None) is not None:
                QMessageBox.warning(dialog, "Pipeline busy", "Wait for the current pipeline operation to finish.")
                return
            if not _save(close_dialog=False):
                return
            _disconnect_signals()
            _set_running(True)
            progress.setValue(0)
            status.setText("Regenerating prompts for this beat on every enabled model...")
            self.controller.pipeline_progress.connect(_show_progress)
            self.controller.pipeline_finished.connect(_on_prompts_done)
            path = self.project_path_input.text().strip()
            if path:
                self.controller.set_project_path(path)
            key = self._project_profile_combo.currentData() if hasattr(self, "_project_profile_combo") else None
            style_key = (
                self._visual_style_combo.currentData()
                if hasattr(self, "_visual_style_combo") else "cinematic"
            )
            self.controller.run_pipeline("beat_prompts", {
                "prompt_scene_id": scene_id,
                "prompt_beat_index": beat_index,
                "project_profile_key": str(key or "none"),
                "visual_style": str(style_key or "cinematic"),
            })

        dialog.finished.connect(lambda _result: _disconnect_signals())
        cancel.clicked.connect(dialog.reject)
        save.clicked.connect(lambda: _save(close_dialog=False))
        regenerate.clicked.connect(_regenerate_prompts)
        for editor in (
            quote_editor,
            subject_editor,
            action_editor,
            setting_editor,
            objects_editor,
            beat_editor,
        ):
            editor.textChanged.connect(_update_save_state)
        _update_save_state()
        dialog.show()
        dialog.raise_()
        dialog.activateWindow()
        dialog.exec()

    def _open_beat_editor_from_prompt(self, scene_id: int, beat_index: int,
                                      model_key: str, owner) -> None:
        """Open the beat editor after Tweak Prompt has closed, then restore it.

        Lightbox already nests Tweak Prompt with exec(); a third stacked exec()
        never appears on Windows. Closing Tweak Prompt first keeps this at the
        same depth that already works.
        """
        if owner is None or sip.isdeleted(owner):
            owner = self
        try:
            self._open_beat_editor(scene_id, beat_index, parent=owner)
        except Exception as exc:
            QMessageBox.warning(owner, "Tweak Beat failed", str(exc))
        if owner is not None and sip.isdeleted(owner):
            owner = self
        self._open_prompt_beat_dialog(scene_id, model_key, beat_index, parent=owner)

    def _build_prompts_tab(self) -> QWidget:
        page = QWidget()
        root = QVBoxLayout(page)
        root.setSpacing(6)

        self._prompts_status_label = QLabel("Build prompts or reload translations to populate scenes.")
        self._prompts_status_label.setStyleSheet("color:#8E8B90; font-size:13px;")
        root.addWidget(self._prompts_status_label)

        from prompts.visual_styles import visual_style_choices

        style_bar = QHBoxLayout()
        style_bar.addWidget(QLabel("Main Visual Style:"))
        self._visual_style_combo = QComboBox()
        for key, label in visual_style_choices().items():
            self._visual_style_combo.addItem(label, key)
        self._visual_style_combo.setToolTip(
            "Applies one coordinated visual style, tuned separately for every enabled model."
        )
        self._visual_style_combo.currentIndexChanged.connect(self._on_visual_style_selected)
        style_bar.addWidget(self._visual_style_combo, 1)
        btn_configure_models = QPushButton("Configure Models...")
        btn_configure_models.setToolTip(
            "Choose which models generate prompts and images in Preview and Lightbox stages"
        )
        btn_configure_models.clicked.connect(self._open_model_configuration)
        style_bar.addWidget(btn_configure_models)
        root.addLayout(style_bar)

        profile_bar = QHBoxLayout()
        profile_bar.addWidget(QLabel("Project Aesthetic Profile:"))
        self._project_profile_combo = QComboBox()
        self._project_profile_combo.setToolTip(
            "Geographic, historical, or stylistic constraints appended to every model's "
            "Qwen instructions."
        )
        self._project_profile_combo.currentIndexChanged.connect(self._on_project_profile_selected)
        profile_bar.addWidget(self._project_profile_combo, 1)
        btn_manage_profiles = QPushButton("Manage Profiles…")
        btn_manage_profiles.clicked.connect(self._open_project_profiles_dialog)
        profile_bar.addWidget(btn_manage_profiles)
        root.addLayout(profile_bar)

        self._prompt_model_tabs = QTabWidget()
        self._prompt_model_layouts = {}
        self._prompt_scene_cards = {}
        self._prompt_profile_editors = {}
        for model_key, title in (
            ("schnell", "Schnell"),
            ("zimage", "Z-Image Turbo"),
            ("dev", "Dev"),
            ("hidream", "HiDream-I1 Dev"),
            ("flux2", "FLUX.2"),
        ):
            model_page = QWidget()
            model_layout = QVBoxLayout(model_page)
            profile_label = QLabel("Qwen instructions")
            profile_label.setStyleSheet("font-weight:bold;")
            profile_editor = QPlainTextEdit()
            profile_editor.setMaximumHeight(110)
            profile_editor.setPlaceholderText("Base instructions used by Qwen for this model")
            self._prompt_profile_editors[model_key] = profile_editor
            btn_save_profile = QPushButton("Save Instructions")
            btn_save_profile.clicked.connect(
                lambda _checked, key=model_key: self._save_prompt_profile(key)
            )
            btn_regenerate = QPushButton("Regenerate This Model")
            btn_regenerate.clicked.connect(
                lambda _checked, key=model_key: self._regenerate_prompt_model(key)
            )
            profile_row = QHBoxLayout()
            profile_row.addWidget(profile_label)
            profile_row.addStretch(1)
            profile_row.addWidget(btn_save_profile)
            profile_row.addWidget(btn_regenerate)
            model_layout.addLayout(profile_row)
            model_layout.addWidget(profile_editor)

            scroll = QScrollArea()
            scroll.setWidgetResizable(True)
            scroll.setHorizontalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            cards_widget = QWidget()
            cards_layout = QVBoxLayout(cards_widget)
            cards_layout.setSpacing(8)
            cards_layout.addStretch(1)
            self._prompt_model_layouts[model_key] = cards_layout
            scroll.setWidget(cards_widget)
            model_layout.addWidget(scroll, 1)
            self._prompt_model_tabs.addTab(model_page, title)
        root.addWidget(self._prompt_model_tabs, 1)

        actions = QHBoxLayout()
        actions.addStretch(1)
        btn_build = QPushButton("Build Prompts")
        btn_build.setToolTip("Generate Qwen prompts from each scene using the selected visual style")
        btn_build.clicked.connect(self._prompts_build_all)
        btn_reload = QPushButton("Reload from Dubbing")
        btn_reload.setToolTip("Reload Italian translations from output/dubbing.yaml")
        btn_reload.clicked.connect(self._prompts_reload_from_dubbing)
        actions.addWidget(btn_build)
        actions.addWidget(btn_reload)
        root.addLayout(actions)
        return page

    def _prompt_profiles_dir(self) -> str:
        return os.path.join(os.path.dirname(os.path.dirname(__file__)), "config", "prompt_profiles")

    def _project_profiles_config_dir(self) -> str:
        return os.path.join(os.path.dirname(os.path.dirname(__file__)), "config")

    def _project_profile_settings_path(self) -> str:
        project = self.project_path_input.text().strip()
        return os.path.join(project, "output", "project_profile.yaml")

    def _load_project_profile_key(self) -> str:
        import yaml as _yaml
        from prompts.project_profiles import NONE_KEY

        path = self._project_profile_settings_path()
        if not os.path.exists(path):
            return NONE_KEY
        try:
            data = _yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
            return str(data.get("selected_profile_key", NONE_KEY)) or NONE_KEY
        except Exception:
            return NONE_KEY

    def _save_project_profile_key(self, key: str) -> None:
        import yaml as _yaml

        project = self.project_path_input.text().strip()
        if not project:
            return
        path = self._project_profile_settings_path()
        os.makedirs(os.path.dirname(path), exist_ok=True)
        Path(path).write_text(
            _yaml.safe_dump({"selected_profile_key": key}, allow_unicode=True, sort_keys=False),
            encoding="utf-8",
        )

    def _populate_project_profile_combo(self) -> None:
        from prompts.project_profiles import NONE_KEY, NONE_LABEL, load_project_profiles

        if not hasattr(self, "_project_profile_combo"):
            return
        profiles = load_project_profiles(self._project_profiles_config_dir())
        combo = self._project_profile_combo
        combo.blockSignals(True)
        combo.clear()
        combo.addItem(NONE_LABEL, NONE_KEY)
        for key in sorted(profiles.keys()):
            combo.addItem(key.replace("_", " ").title(), key)
        selected = self._load_project_profile_key()
        index = combo.findData(selected)
        combo.setCurrentIndex(index if index >= 0 else 0)
        combo.blockSignals(False)

    def _on_project_profile_selected(self, _index: int) -> None:
        key = self._project_profile_combo.currentData()
        self._save_project_profile_key(str(key or "none"))

    def _on_visual_style_selected(self, _index: int) -> None:
        key = str(self._visual_style_combo.currentData() or "cinematic")
        self.controller.update_setting("visual_style", key)

    def _enabled_model_keys(self) -> list:
        configured = self.controller.config.get(
            "enabled_image_models", ["schnell", "dev", "flux2"]
        )
        return [
            key for key in ("schnell", "zimage", "dev", "hidream", "flux2")
            if key in configured
        ]

    def _open_model_configuration(self) -> None:
        from PyQt6.QtWidgets import QDialog, QDialogButtonBox

        dialog = QDialog(self)
        dialog.setWindowTitle("Configure Image Models")
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel("Enabled models participate in Qwen prompt generation and their image stage."))

        enabled = set(self._enabled_model_keys())
        definitions = (
            ("schnell", "FLUX Schnell", "Preview Images + Lightbox"),
            ("zimage", "Z-Image Turbo", "Preview Images + Lightbox"),
            ("dev", "FLUX Dev", "Lightbox / Final Images"),
            ("hidream", "HiDream-I1 Dev", "Lightbox / Final Images"),
            ("flux2", "FLUX.2", "Lightbox / Final Images"),
        )
        checkboxes = {}
        for key, label, stage in definitions:
            checkbox = QCheckBox(f"{label}  -  {stage}")
            checkbox.setChecked(key in enabled)
            if key == "zimage":
                checkbox.setToolTip(
                    "Requires z_image_turbo_bf16.safetensors, qwen_3_4b.safetensors, "
                    "and ae.safetensors in ComfyUI"
                )
            elif key == "hidream":
                checkbox.setToolTip(
                    "Requires hidream_i1_dev_fp8.safetensors, four HiDream text encoders, "
                    "and ae.safetensors in ComfyUI"
                )
            checkboxes[key] = checkbox
            layout.addWidget(checkbox)

        buttons = QDialogButtonBox(
            QDialogButtonBox.StandardButton.Save | QDialogButtonBox.StandardButton.Cancel
        )
        layout.addWidget(buttons)

        def _save() -> None:
            selected = [key for key, checkbox in checkboxes.items() if checkbox.isChecked()]
            if not any(key in selected for key in ("schnell", "zimage")):
                QMessageBox.warning(
                    dialog, "Preview model required",
                    "Enable Schnell or Z-Image Turbo for Preview Images.",
                )
                return
            self.controller.update_setting("enabled_image_models", selected)
            self._apply_enabled_model_tabs()
            dialog.accept()

        buttons.accepted.connect(_save)
        buttons.rejected.connect(dialog.reject)
        dialog.exec()

    def _apply_enabled_model_tabs(self) -> None:
        if not hasattr(self, "_prompt_model_tabs"):
            return
        enabled = set(self._enabled_model_keys())
        tab_bar = self._prompt_model_tabs.tabBar()
        model_keys = ("schnell", "zimage", "dev", "hidream", "flux2")
        for index in range(self._prompt_model_tabs.count()):
            self._prompt_model_tabs.setTabEnabled(index, True)
            color = "#9FD6B8" if model_keys[index] in enabled else "#8E8B90"
            tab_bar.setTabTextColor(index, QColor(color))

    def _open_project_profiles_dialog(self) -> None:
        from PyQt6.QtWidgets import QDialog, QListWidget, QListWidgetItem, QCheckBox
        from prompts.project_profiles import (
            load_project_profiles, save_project_profiles, profiles_path,
        )

        config_dir = self._project_profiles_config_dir()
        profiles = load_project_profiles(config_dir)

        dialog = QDialog(self)
        dialog.setWindowTitle("Manage Project Aesthetic Profiles")
        dialog.resize(900, 600)
        dialog.setStyleSheet(
            "QListWidget, QLineEdit, QPlainTextEdit, QLabel, QPushButton, QCheckBox { font-size:16px; }"
        )
        layout = QHBoxLayout(dialog)

        list_widget = QListWidget()
        for key in sorted(profiles.keys()):
            list_widget.addItem(QListWidgetItem(key))
        layout.addWidget(list_widget, 1)

        right = QVBoxLayout()

        chk_show_yaml = QCheckBox("Show YAML source")
        right.addWidget(chk_show_yaml)

        editor_label = QLabel("Profile key (letters, digits, underscore):")
        right.addWidget(editor_label)
        key_input = QLineEdit()
        right.addWidget(key_input)
        text_label = QLabel("Steering text (appended after each model's Qwen instructions):")
        right.addWidget(text_label)
        text_editor = QPlainTextEdit()
        right.addWidget(text_editor, 1)

        yaml_viewer = QPlainTextEdit()
        yaml_viewer.setReadOnly(True)
        yaml_viewer.setFont(QFont("Consolas", 11))
        yaml_viewer.hide()
        right.addWidget(yaml_viewer, 1)

        yaml_buttons_row = QHBoxLayout()
        btn_edit_yaml = QPushButton("Edit YAML")
        btn_save_yaml = QPushButton("Save YAML")
        btn_edit_yaml.hide()
        btn_save_yaml.hide()
        btn_save_yaml.setEnabled(False)
        yaml_buttons_row.addWidget(btn_edit_yaml)
        yaml_buttons_row.addWidget(btn_save_yaml)
        right.addLayout(yaml_buttons_row)

        def _refresh_yaml_viewer() -> None:
            try:
                yaml_viewer.setPlainText(Path(profiles_path(config_dir)).read_text(encoding="utf-8"))
            except Exception as exc:
                yaml_viewer.setPlainText(f"# Unable to read YAML file: {exc}")

        def _toggle_yaml_view(checked: bool) -> None:
            key_input.setEnabled(not checked)
            text_editor.setEnabled(not checked)
            editor_label.setVisible(not checked)
            text_label.setVisible(not checked)
            text_editor.setVisible(not checked)
            yaml_viewer.setVisible(checked)
            btn_edit_yaml.setVisible(checked)
            btn_save_yaml.setVisible(checked)
            yaml_viewer.setReadOnly(True)
            btn_save_yaml.setEnabled(False)
            if checked:
                _refresh_yaml_viewer()

        def _enable_yaml_edit() -> None:
            yaml_viewer.setReadOnly(False)
            btn_save_yaml.setEnabled(True)
            yaml_viewer.setFocus()

        def _save_yaml() -> None:
            import yaml as _yaml

            raw = yaml_viewer.toPlainText()
            try:
                parsed = _yaml.safe_load(raw) or {}
            except Exception as exc:
                QMessageBox.warning(dialog, "Invalid YAML", f"Could not parse YAML:\n{exc}")
                return
            if not isinstance(parsed, dict) or not all(isinstance(v, str) for v in parsed.values()):
                QMessageBox.warning(dialog, "Invalid YAML", "YAML must be a mapping of profile_key: text.")
                return
            profiles.clear()
            profiles.update(parsed)
            save_project_profiles(config_dir, profiles)
            list_widget.clear()
            for existing_key in sorted(profiles.keys()):
                list_widget.addItem(QListWidgetItem(existing_key))
            key_input.clear()
            text_editor.clear()
            self._populate_project_profile_combo()
            yaml_viewer.setReadOnly(True)
            btn_save_yaml.setEnabled(False)
            _refresh_yaml_viewer()

        chk_show_yaml.toggled.connect(_toggle_yaml_view)
        btn_edit_yaml.clicked.connect(_enable_yaml_edit)
        btn_save_yaml.clicked.connect(_save_yaml)

        buttons_row = QHBoxLayout()
        btn_new = QPushButton("New")
        btn_save = QPushButton("Save")
        btn_delete = QPushButton("Delete")
        buttons_row.addWidget(btn_new)
        buttons_row.addWidget(btn_save)
        buttons_row.addWidget(btn_delete)
        right.addLayout(buttons_row)

        close_row = QHBoxLayout()
        close_row.addStretch(1)
        btn_close = QPushButton("Close")
        close_row.addWidget(btn_close)
        right.addLayout(close_row)
        layout.addLayout(right, 1)

        def _load_selected(item) -> None:
            if item is None:
                key_input.clear()
                text_editor.clear()
                return
            key = item.text()
            key_input.setText(key)
            text_editor.setPlainText(profiles.get(key, ""))

        def _new() -> None:
            list_widget.clearSelection()
            key_input.clear()
            text_editor.clear()
            key_input.setFocus()

        def _save() -> None:
            key = key_input.text().strip().lower().replace(" ", "_")
            if not key or not re.match(r"^[a-z0-9_]+$", key):
                QMessageBox.warning(dialog, "Invalid key", "Use lowercase letters, digits, and underscores only.")
                return
            profiles[key] = text_editor.toPlainText().strip()
            save_project_profiles(config_dir, profiles)
            list_widget.clear()
            for existing_key in sorted(profiles.keys()):
                list_widget.addItem(QListWidgetItem(existing_key))
            self._populate_project_profile_combo()
            if chk_show_yaml.isChecked():
                _refresh_yaml_viewer()

        def _delete() -> None:
            item = list_widget.currentItem()
            if item is None:
                return
            key = item.text()
            answer = QMessageBox.question(dialog, "Delete profile", f"Delete profile '{key}'?")
            if answer != QMessageBox.StandardButton.Yes:
                return
            profiles.pop(key, None)
            save_project_profiles(config_dir, profiles)
            list_widget.takeItem(list_widget.row(item))
            key_input.clear()
            text_editor.clear()
            self._populate_project_profile_combo()
            if chk_show_yaml.isChecked():
                _refresh_yaml_viewer()

        list_widget.currentItemChanged.connect(lambda current, _prev: _load_selected(current))
        btn_new.clicked.connect(_new)
        btn_save.clicked.connect(_save)
        btn_delete.clicked.connect(_delete)
        btn_close.clicked.connect(dialog.accept)
        dialog.exec()

    def _prompts_build_all(self) -> None:
        path = self.project_path_input.text().strip()
        if path:
            self.controller.set_project_path(path)
        key = self._project_profile_combo.currentData() if hasattr(self, "_project_profile_combo") else None
        style_key = self._visual_style_combo.currentData()
        self.controller.run_pipeline("prompts", {
            "project_profile_key": str(key or "none"),
            "visual_style": str(style_key or "cinematic"),
        })

    def _save_prompt_profile(self, model_key: str) -> None:
        import yaml as _yaml

        path = os.path.join(self._prompt_profiles_dir(), f"{model_key}.yaml")
        try:
            profile = _yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
            profile["system_instruction"] = self._prompt_profile_editors[model_key].toPlainText().strip()
            Path(path).write_text(
                _yaml.safe_dump(profile, allow_unicode=True, sort_keys=False), encoding="utf-8"
            )
            self._prompts_status_label.setText(f"Saved {model_key} Qwen instructions.")
        except Exception as exc:
            QMessageBox.critical(self, "Save instructions failed", str(exc))

    def _regenerate_prompt_model(self, model_key: str) -> None:
        self._save_prompt_profile(model_key)
        answer = QMessageBox.question(
            self,
            "Regenerate model prompts",
            f"Replace all {model_key} prompts, including manual edits, using the current instructions?",
        )
        if answer != QMessageBox.StandardButton.Yes:
            return
        path = self.project_path_input.text().strip()
        if path:
            self.controller.set_project_path(path)
        key = self._project_profile_combo.currentData() if hasattr(self, "_project_profile_combo") else None
        style_key = self._visual_style_combo.currentData()
        self.controller.run_pipeline("prompts", {
            "prompt_model_key": model_key,
            "force_regenerate_prompts": True,
            "project_profile_key": str(key or "none"),
            "visual_style": str(style_key or "cinematic"),
        })

    def _prompts_reload_from_dubbing(self) -> None:
        if getattr(self, "_dub_editors", None):
            self._dub_save()
        self._prompts_refresh()

    def _prompts_project_data(self):
        import yaml as _yaml

        project = self.project_path_input.text().strip()
        if not project:
            return [], {}, {}, {}

        output = os.path.join(project, "output")

        def _load(name: str):
            path = os.path.join(output, name)
            if not os.path.exists(path):
                return {}
            try:
                return _yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
            except Exception:
                return {}

        scenes = _load("scenes.yaml").get("scenes", [])
        return scenes, _load("dubbing.yaml"), _load("prompts.yaml"), _load("prompt_overrides.yaml")

    def _prompts_refresh(self, only_scene_id: int | None = None, only_model_key: str | None = None) -> None:
        if not hasattr(self, "_prompt_model_layouts"):
            return
        if getattr(self, "_prompt_dialog_depth", 0) > 0:
            # Tweak Prompt is often opened from a prompt-card click. Rebuilding
            # that card while its nested exec() is still running freezes Windows.
            if not getattr(self, "_prompt_grid_refresh_pending", False):
                self._prompt_grid_refresh_scene_id = only_scene_id
                self._prompt_grid_refresh_model_key = only_model_key
            else:
                if getattr(self, "_prompt_grid_refresh_scene_id", None) != only_scene_id:
                    self._prompt_grid_refresh_scene_id = None
                    self._prompt_grid_refresh_model_key = None
                elif getattr(self, "_prompt_grid_refresh_model_key", None) != only_model_key:
                    self._prompt_grid_refresh_model_key = None
            self._prompt_grid_refresh_pending = True
            return
        if not hasattr(self, "_prompt_scene_cards"):
            self._prompt_scene_cards = {}

        # A targeted (scene, model) rebuild only replaces the one changed card
        # instead of tearing down and recreating every card for every scene in
        # every model tab — that full rebuild is what caused the long delay
        # after a single image save.
        partial = only_scene_id is not None and bool(self._prompt_scene_cards)

        if not partial:
            self._populate_project_profile_combo()
            for cards_layout in self._prompt_model_layouts.values():
                while cards_layout.count() > 1:
                    item = cards_layout.takeAt(0)
                    if item.widget():
                        item.widget().deleteLater()
            self._prompt_scene_cards.clear()

        scenes, dubbing, prompts, overrides = self._prompts_project_data()
        if not scenes:
            self._prompts_status_label.setText("No scenes found. Split scenes from the Script tab first.")
            return

        import yaml as _yaml
        from prompts.visual_beats import coerce_beat_index

        project = self.project_path_input.text().strip()
        model_prompts_path = os.path.join(project, "output", "model_prompts.yaml")
        try:
            model_prompts = _yaml.safe_load(Path(model_prompts_path).read_text(encoding="utf-8")) or {}
        except Exception:
            model_prompts = {}

        saved_preview_beats = set()
        draft_dir = ProjectLayout(project).preview_images
        if os.path.isdir(draft_dir):
            for filename in os.listdir(draft_dir):
                match = re.match(
                    r"^scene_(\d+)_(schnell|zimage)_b(\d+)_v\d+\.(?:png|jpg|jpeg)$",
                    filename,
                    re.IGNORECASE,
                )
                if match:
                    saved_preview_beats.add(
                        (match.group(2).lower(), int(match.group(1)), int(match.group(3)))
                    )
                    continue
                legacy_match = re.match(
                    r"^scene_(\d+)\.(?:png|jpg|jpeg)$", filename, re.IGNORECASE)
                if legacy_match:
                    saved_preview_beats.add(("schnell", int(legacy_match.group(1)), 1))

        saved_lightbox_beats = set()
        lightbox_dir = os.path.join(project, "output", "lightbox")
        if os.path.isdir(lightbox_dir):
            for filename in os.listdir(lightbox_dir):
                match = re.match(
                    r"^scene_(\d+)_(schnell|zimage|dev|hidream|flux2)_b(\d+)_v\d+\.(?:png|jpg|jpeg)$",
                    filename,
                    re.IGNORECASE,
                )
                if match:
                    saved_lightbox_beats.add(
                        (match.group(2).lower(), int(match.group(1)), int(match.group(3)))
                    )
                    continue
                legacy_match = re.match(
                    r"^scene_(\d+)_(schnell|zimage|dev|hidream|flux2)_v\d+\.(?:png|jpg|jpeg)$",
                    filename,
                    re.IGNORECASE,
                )
                if legacy_match:
                    saved_lightbox_beats.add(
                        (legacy_match.group(2).lower(), int(legacy_match.group(1)), 1)
                    )

        if not partial:
            for model_key, editor in self._prompt_profile_editors.items():
                try:
                    profile_path = os.path.join(self._prompt_profiles_dir(), f"{model_key}.yaml")
                    profile = _yaml.safe_load(Path(profile_path).read_text(encoding="utf-8")) or {}
                    editor.setPlainText(str(profile.get("system_instruction", "")))
                except Exception:
                    editor.clear()

        def _build_card(model_key: str, scene: dict) -> QWidget:
            sid = int(scene["id"])
            scene_entry = model_prompts.get(sid) or model_prompts.get(str(sid)) or {}
            models = scene_entry.get("models", {}) if isinstance(scene_entry, dict) else {}
            model_entry = models.get(model_key, {})
            rows = model_entry.get("prompts", []) if isinstance(model_entry, dict) else []

            card = QWidget()
            card.setObjectName("promptCard")
            card.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
            card.setToolTip("Click to edit this model's visual beats")
            card.setStyleSheet(
                "QWidget#promptCard { background:#1D1B20; border:1px solid #36343B; border-radius:4px; }"
                "QWidget#promptCard:hover { border:1px solid #96BDE2; }"
            )
            layout = QVBoxLayout(card)
            layout.setContentsMargins(10, 8, 10, 8)
            layout.setSpacing(4)

            manual = any(row.get("source") == "manually_edited" for row in rows if isinstance(row, dict))
            ungrounded = any(row.get("source") == "ungrounded" for row in rows if isinstance(row, dict))
            pending = any(
                str(row.get("source") or "") in {"pending", "user_added"}
                for row in rows if isinstance(row, dict)
            )
            title_extra = ""
            if manual:
                title_extra = " | manual"
            elif ungrounded:
                title_extra = " | ungrounded"
            elif pending:
                title_extra = " | pending"
            title = QLabel(f"Scene {sid} | {len(rows)} visual beat(s)" + title_extra)
            title.setStyleSheet("color:#96BDE2; font-weight:bold; font-size:13px; border:none;")
            title.setAttribute(Qt.WidgetAttribute.WA_TransparentForMouseEvents)
            layout.addWidget(title)
            for index, row in enumerate(rows, 1):
                text = str(row.get("text", "")) if isinstance(row, dict) else str(row)
                row_source = str(row.get("source") or "") if isinstance(row, dict) else ""
                if row_source in {"pending", "user_added"}:
                    text = f"{text}  ·  pending"
                elif row_source == "ungrounded":
                    text = f"{text}  ·  ungrounded"
                elif row_source == "fallback":
                    text = f"{text}  ·  fallback"
                beat_index = coerce_beat_index(row.get("beat"), index) if isinstance(row, dict) else index
                has_preview = (
                    model_key in ("schnell", "zimage")
                    and (model_key, sid, beat_index) in saved_preview_beats
                )
                has_lightbox = (
                    model_key in ("schnell", "zimage", "dev", "hidream", "flux2")
                    and (model_key, sid, beat_index) in saved_lightbox_beats
                )
                has_saved_image = has_preview or has_lightbox
                value_label = QLabel(f"{index}. {text}")
                value_label.setWordWrap(True)
                value_label.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
                if has_saved_image:
                    saved_location = "Preview" if has_preview else "Lightbox"
                    value_label.setToolTip(
                        f"{saved_location} image saved. Click to open this visual beat")
                    value_label.setStyleSheet(
                        "color:#C9A6E6; font-size:14px; background:#173326; "
                        "border:2px solid #9FD6B8; border-radius:2px; padding:5px;"
                    )
                else:
                    value_label.setToolTip("Open this visual beat")
                    value_label.setStyleSheet(
                        "color:#C9A6E6; font-size:14px; background:#131118; "
                        "border:1px solid #2a2830; border-radius:2px; padding:5px;"
                    )
                value_label.mousePressEvent = (
                    lambda event, s=sid, key=model_key, beat=beat_index:
                    self._open_prompt_beat_dialog(s, key, beat)
                )
                layout.addWidget(value_label)
            if not rows:
                layout.addWidget(QLabel("Not generated"))
            return card

        if partial:
            model_keys = [only_model_key] if only_model_key else list(self._prompt_model_layouts.keys())
            scene = next((s for s in scenes if int(s["id"]) == only_scene_id), None)
            for model_key in model_keys:
                cards_layout = self._prompt_model_layouts.get(model_key)
                if cards_layout is None:
                    continue
                old_card = self._prompt_scene_cards.pop((model_key, only_scene_id), None)
                if old_card is not None:
                    cards_layout.removeWidget(old_card)
                    old_card.deleteLater()
                if scene is None:
                    continue
                insert_index = sum(
                    1 for s in scenes
                    if int(s["id"]) < only_scene_id and (model_key, int(s["id"])) in self._prompt_scene_cards
                )
                new_card = _build_card(model_key, scene)
                cards_layout.insertWidget(insert_index, new_card)
                self._prompt_scene_cards[(model_key, only_scene_id)] = new_card
        else:
            for model_key, cards_layout in self._prompt_model_layouts.items():
                for scene in scenes:
                    sid = int(scene["id"])
                    card = _build_card(model_key, scene)
                    cards_layout.insertWidget(cards_layout.count() - 1, card)
                    self._prompt_scene_cards[(model_key, sid)] = card

        self._prompts_status_label.setText(
            f"{len(scenes)} scene(s). Build Prompts generates every enabled model profile; click a card to edit beats."
        )

    def _edit_model_prompts(self, scene_id: int, model_key: str) -> None:
        import yaml as _yaml
        from PyQt6.QtWidgets import QDialog

        project = self.project_path_input.text().strip()
        path = os.path.join(project, "output", "model_prompts.yaml")
        try:
            data = _yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
        except Exception:
            data = {}
        scene_entry = data.get(scene_id) or data.get(str(scene_id)) or {"scene_id": scene_id, "models": {}}
        models = scene_entry.setdefault("models", {})
        model_entry = models.setdefault(model_key, {"profile": f"{model_key}.yaml", "prompts": []})
        rows = model_entry.get("prompts", [])

        dialog = QDialog(self)
        dialog.setWindowTitle(f"Scene {scene_id} | {model_key} prompts")
        dialog.resize(820, 560)
        layout = QVBoxLayout(dialog)
        layout.addWidget(QLabel("Separate visual beats with a blank line."))
        editor = QPlainTextEdit()
        editor.setPlainText("\n\n".join(str(row.get("text", "")) for row in rows if isinstance(row, dict)))
        layout.addWidget(editor, 1)
        actions = QHBoxLayout()
        actions.addStretch(1)
        cancel = QPushButton("Close")
        save = QPushButton("Save Manual Prompts")
        actions.addWidget(cancel)
        actions.addWidget(save)
        layout.addLayout(actions)

        def _save():
            texts = [part.strip() for part in editor.toPlainText().split("\n\n") if part.strip()]
            model_entry["prompts"] = [
                {
                    "id": f"scene_{scene_id:03d}_beat_{index:02d}_{model_key}",
                    "beat": index,
                    "text": text,
                    "source": "manually_edited",
                }
                for index, text in enumerate(texts, 1)
            ]
            data[scene_id] = scene_entry
            data.pop(str(scene_id), None)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            Path(path).write_text(
                _yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8"
            )
            if model_key == "schnell" and texts:
                legacy_path = os.path.join(project, "output", "prompts.yaml")
                try:
                    legacy = _yaml.safe_load(Path(legacy_path).read_text(encoding="utf-8")) or {}
                except Exception:
                    legacy = {}
                legacy[scene_id] = texts[0]
                legacy.pop(str(scene_id), None)
                Path(legacy_path).write_text(
                    _yaml.safe_dump(legacy, allow_unicode=True, sort_keys=False), encoding="utf-8"
                )
            dialog.accept()
            self._prompts_refresh(only_scene_id=scene_id, only_model_key=model_key)

        cancel.clicked.connect(dialog.reject)
        save.clicked.connect(_save)
        dialog.exec()

    def _open_prompt_beat_dialog(self, scene_id: int, model_key: str, beat_index: int,
                                  parent=None) -> None:
        import yaml as _yaml
        from PyQt6.QtWidgets import QDialog, QTextEdit
        from prompts.model_prompt_service import ModelPromptService
        from prompts.visual_beats import (
            VisualBeat,
            find_prompt_row,
            normalize_stored_beats,
            stub_prompt_row,
            upsert_prompt_row,
        )

        project = self.project_path_input.text().strip()
        prompts_path = os.path.join(project, "output", "model_prompts.yaml")
        scenes, _dubbing, _prompts, _overrides = self._prompts_project_data()
        scene = next((item for item in scenes if int(item["id"]) == scene_id), {})
        data = {}
        if os.path.exists(prompts_path):
            try:
                data = _yaml.safe_load(Path(prompts_path).read_text(encoding="utf-8")) or {}
            except Exception as exc:
                QMessageBox.warning(self, "Prompt unavailable", str(exc))
                return
        if not isinstance(data, dict):
            data = {}
        scene_entry = data.get(scene_id) or data.get(str(scene_id)) or {
            "scene_id": scene_id,
            "visual_beats": [],
            "models": {},
        }
        if not isinstance(scene_entry, dict):
            scene_entry = {"scene_id": scene_id, "visual_beats": [], "models": {}}
        models = scene_entry.setdefault("models", {})
        if not isinstance(models, dict):
            models = {}
            scene_entry["models"] = models
        model_entry = models.get(model_key)
        if not isinstance(model_entry, dict):
            model_entry = {"profile": f"{model_key}.yaml", "prompts": []}
            models[model_key] = model_entry
        rows = model_entry.get("prompts", [])
        if not isinstance(rows, list):
            rows = []
        # Match by the row's own "beat" field first — list position can drift
        # from the beat number once rows are regenerated/edited out of order.
        row = find_prompt_row(rows, beat_index)
        created_placeholder = row is None
        visual_beats = normalize_stored_beats(scene_entry.get("visual_beats", []))
        stored_beat = (
            visual_beats[beat_index - 1]
            if 1 <= beat_index <= len(visual_beats)
            else None
        )
        if row is None:
            row = stub_prompt_row(
                scene_id,
                model_key,
                stored_beat or VisualBeat(
                    beat=str(scene.get("text") or ""),
                    source="pending",
                ),
                beat_index,
            )
            rows = upsert_prompt_row(rows, row)
            model_entry["prompts"] = rows
            row = find_prompt_row(rows, beat_index) or row

        visual_beat = str(
            row.get("visual_beat")
            or (stored_beat.beat if stored_beat is not None else "")
            or scene.get("text", "")
        )
        generated_prompt = str(row.get("generated_prompt") or row.get("text", ""))
        lightbox_dir = os.path.join(project, "output", "lightbox")
        is_preview_model = model_key in ("schnell", "zimage")
        preview_dir = (
            ProjectLayout(project).preview_images
            if is_preview_model else lightbox_dir
        )
        preview_candidates = [
            os.path.join(preview_dir, f"scene_{scene_id:03d}_{model_key}_b{beat_index:02d}_v{variant}.png")
            for variant in (2, 1, 3)
        ]
        if model_key == "schnell" and beat_index == 1:
            preview_candidates.append(os.path.join(preview_dir, f"scene_{scene_id:03d}.png"))
        image_path = next((path for path in preview_candidates if os.path.exists(path)), "")

        dialog = QDialog(parent or self)
        dialog.setWindowTitle(f"Scene {scene_id} | {model_key} | Beat {beat_index}")
        dialog.resize(900, 820)
        layout = QVBoxLayout(dialog)

        popup_controls = QHBoxLayout()
        popup_controls.addStretch(1)
        popup_controls.addWidget(QLabel("Text size:"))
        font_slider = QSlider(Qt.Orientation.Horizontal)
        font_slider.setRange(8, 36)
        font_slider.setValue(17)
        font_slider.setFixedWidth(120)
        font_slider.setToolTip("Adjust popup text size")
        popup_controls.addWidget(font_slider)
        font_size_label = QLabel("17px")
        font_size_label.setFixedWidth(48)
        popup_controls.addWidget(font_size_label)
        fullscreen_button = QPushButton("⛶")
        fullscreen_button.setFixedSize(30, 30)
        fullscreen_button.setToolTip("Toggle full screen")
        popup_controls.addWidget(fullscreen_button)
        layout.addLayout(popup_controls)

        preview = QLabel("No image has been generated for this beat")
        preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        preview.setMinimumHeight(220)
        if image_path:
            pixmap = QPixmap(image_path)
            preview.setPixmap(pixmap.scaled(
                840, 300, Qt.AspectRatioMode.KeepAspectRatio,
                Qt.TransformationMode.SmoothTransformation,
            ))
            preview.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
            preview.mousePressEvent = lambda event: self._open_image_viewer(image_path)
        layout.addWidget(preview)

        popup_text_editors = []

        def _readonly_section(title: str, text: str, height: int, color: str,
                              extra_widget=None):
            title_label = QLabel(title)
            title_label.setStyleSheet(f"color:{color}; font-weight:bold;")
            if extra_widget is None:
                layout.addWidget(title_label)
            else:
                title_row = QHBoxLayout()
                title_row.addWidget(title_label, 1)
                title_row.addWidget(extra_widget)
                layout.addLayout(title_row)
            editor = QTextEdit()
            editor.setPlainText(text)
            editor.setReadOnly(True)
            editor.setFixedHeight(height)
            palette = editor.palette()
            palette.setColor(editor.backgroundRole(), QColor("#131118"))
            palette.setColor(editor.foregroundRole(), QColor(color))
            palette.setColor(palette.ColorRole.Base, QColor("#131118"))
            palette.setColor(palette.ColorRole.Text, QColor(color))
            editor.setPalette(palette)
            layout.addWidget(editor)
            popup_text_editors.append((editor, color, height))
            return editor

        _readonly_section("Original script", str(scene.get("text", "")), 75, "#96BDE2")
        tweak_beat = QPushButton("Tweak Beat")
        tweak_beat.setToolTip("Edit the locked visual beat for this shot")
        tweak_beat.setEnabled(True)
        beat_view = _readonly_section(
            "Visual beat identified by Qwen", visual_beat, 75, "#9FD6B8",
            extra_widget=tweak_beat,
        )
        _readonly_section("Original prompt generated by Qwen", generated_prompt, 105, "#C9A6E6")

        layout.addWidget(QLabel("Working prompt"))
        prompt_editor = QTextEdit()
        prompt_editor.setPlainText(str(row.get("text", "")))
        prompt_editor.setMinimumHeight(130)
        layout.addWidget(prompt_editor)
        popup_text_editors.append((prompt_editor, "#E6E1E5", None))

        def _set_popup_font_size(size: int):
            font_size_label.setText(f"{size}px")
            for editor, color, _normal_height in popup_text_editors:
                font = editor.font()
                font.setPixelSize(size)
                text_format = QTextCharFormat()
                text_format.setFont(font)
                text_format.setForeground(QColor(color))
                cursor = editor.textCursor()
                cursor_position = cursor.position()
                cursor.select(QTextCursor.SelectionType.Document)
                cursor.mergeCharFormat(text_format)
                cursor.clearSelection()
                cursor.setPosition(min(cursor_position, len(editor.toPlainText())))
                editor.setTextCursor(cursor)
                editor.setCurrentCharFormat(text_format)

        def _set_prompt_sections_expanded(expanded: bool):
            for editor, _color, normal_height in popup_text_editors:
                if expanded:
                    editor.setMinimumHeight(75)
                    editor.setMaximumHeight(16777215)
                    layout.setStretchFactor(editor, 1)
                elif normal_height is not None:
                    editor.setFixedHeight(normal_height)
                    layout.setStretchFactor(editor, 0)
                else:
                    editor.setMinimumHeight(130)
                    editor.setMaximumHeight(16777215)
                    layout.setStretchFactor(editor, 1)

        def _toggle_fullscreen():
            if dialog.isFullScreen():
                _set_prompt_sections_expanded(False)
                dialog.showNormal()
                fullscreen_button.setText("⛶")
                fullscreen_button.setToolTip("Enter full screen")
            else:
                _set_prompt_sections_expanded(True)
                dialog.showFullScreen()
                fullscreen_button.setText("▣")
                fullscreen_button.setToolTip("Exit full screen")

        font_slider.valueChanged.connect(_set_popup_font_size)
        fullscreen_button.clicked.connect(_toggle_fullscreen)
        _set_popup_font_size(font_slider.value())

        status = QLabel("")
        if created_placeholder:
            if stored_beat is None:
                status.setText(
                    f"No stored {model_key} prompt for beat {beat_index}. "
                    f"This Lightbox image may be leftover from a previous beat list "
                    f"({len(visual_beats)} beat(s) stored). Edit and Save to keep it."
                )
            else:
                status.setText(
                    f"No stored {model_key} prompt for beat {beat_index}. "
                    "Loaded the visual beat as a placeholder. Save or Regenerate with Qwen."
                )
        elif str(row.get("source") or "") == "ungrounded":
            status.setText(
                "Qwen's last prompt drifted from the locked beat and was discarded. "
                + str(row.get("grounding_error") or "Regenerate or edit.")
            )
        elif str(row.get("source") or "") in {"pending", "user_added"}:
            status.setText("This beat has no generated prompt yet. Save or Regenerate with Qwen.")
        layout.addWidget(status)
        progress = QProgressBar()
        progress.setRange(0, 100)
        progress.setVisible(False)
        layout.addWidget(progress)
        actions = QHBoxLayout()
        tweak_beat_action = QPushButton("Tweak Beat")
        tweak_beat_action.setToolTip(tweak_beat.toolTip())
        tweak_beat_action.setEnabled(tweak_beat.isEnabled())
        actions.addWidget(tweak_beat_action)
        actions.addStretch(1)
        cancel = QPushButton("Close")
        regenerate = QPushButton("Regenerate with Qwen")
        save = QPushButton("Save Prompt")
        generate_image = QPushButton("Generate Image")
        update_lightbox = QPushButton("Update Lightbox")
        update_lightbox.setToolTip(
            "Save this prompt and regenerate its image output"
        )
        save_image = QPushButton(
            "Save in Preview" if is_preview_model else "Save in Lightbox")
        save_image.setEnabled(False)
        actions.addWidget(cancel)
        actions.addWidget(regenerate)
        actions.addWidget(save)
        actions.addWidget(generate_image)
        actions.addWidget(update_lightbox)
        actions.addWidget(save_image)
        layout.addLayout(actions)
        candidate_state = {"path": ""}
        saved_prompt_state = {"text": prompt_editor.toPlainText().strip()}

        def _update_save_states():
            prompt_changed = prompt_editor.toPlainText().strip() != saved_prompt_state["text"]
            self._set_unsaved_button_style(save, prompt_changed)
            self._set_unsaved_button_style(save_image, bool(candidate_state["path"]))

        prompt_editor.textChanged.connect(_update_save_states)
        _update_save_states()

        def _regenerate():
            from prompts.project_profiles import get_profile_text, load_project_profiles

            project_key = self._load_project_profile_key()
            project_profile_text = get_profile_text(
                load_project_profiles(self._project_profiles_config_dir()), project_key
            )
            service = ModelPromptService(
                self._prompt_profiles_dir(),
                self.ollama_model_input.text().strip() or "qwen3:8b",
                self.ollama_host_input.text().strip() or "http://localhost:11434",
                project_profile_text=project_profile_text,
                visual_style_key=str(self._visual_style_combo.currentData() or "cinematic"),
            )
            regenerate.setEnabled(False)
            status.setText("Regenerating this prompt...")
            try:
                replacement, source, error = service.regenerate_prompt(
                    scene, model_key, stored_beat or visual_beat
                )
                prompt_editor.setPlainText(replacement)
                # Do NOT touch row["generated_prompt"] here — it must keep recording
                # Qwen's true original output, not the latest regeneration.
                if source == "ungrounded":
                    status.setText(
                        "Qwen drifted from the locked beat and was discarded. "
                        + (error or "Edit or try again.")
                    )
                elif source == "fallback":
                    status.setText(
                        "Qwen was unavailable. Using the locked beat as the prompt."
                    )
                else:
                    status.setText("New Qwen prompt ready. Save to keep it.")
            except Exception as exc:
                QMessageBox.warning(dialog, "Llama regeneration failed", str(exc))
                status.clear()
            finally:
                regenerate.setEnabled(True)

        def _save(close_dialog: bool = True):
            text = prompt_editor.toPlainText().strip()
            if not text:
                QMessageBox.warning(dialog, "Empty prompt", "Enter a prompt before saving.")
                return False
            previous_text = str(row.get("text", "")).strip()
            row["text"] = text
            row["source"] = "manually_edited"
            row["beat"] = beat_index
            model_entry["prompts"] = upsert_prompt_row(model_entry.get("prompts", []), row)
            data[scene_id] = scene_entry
            data.pop(str(scene_id), None)
            Path(prompts_path).write_text(
                _yaml.safe_dump(data, allow_unicode=True, sort_keys=False), encoding="utf-8"
            )
            saved_prompt_state["text"] = text
            _update_save_states()
            if model_key == "schnell" and beat_index == 1:
                legacy_path = os.path.join(project, "output", "prompts.yaml")
                try:
                    legacy = _yaml.safe_load(Path(legacy_path).read_text(encoding="utf-8")) or {}
                except Exception:
                    legacy = {}
                legacy[scene_id] = text
                legacy.pop(str(scene_id), None)
                Path(legacy_path).write_text(
                    _yaml.safe_dump(legacy, allow_unicode=True, sort_keys=False), encoding="utf-8"
                )
            if text != previous_text:
                invalidated = {
                    f"scene_{scene_id:03d}_{model_key}_b{beat_index:02d}_v{variant}.png"
                    for variant in (1, 2, 3)
                }
                for filename in invalidated:
                    path = os.path.join(preview_dir, filename)
                    if os.path.exists(path):
                        os.remove(path)
                selections_path = os.path.join(project, "output", "lightbox_selections.yaml")
                if os.path.exists(selections_path):
                    selections = _yaml.safe_load(
                        Path(selections_path).read_text(encoding="utf-8")) or {}
                    key = scene_id if scene_id in selections else str(scene_id)
                    if key in selections and isinstance(selections[key], list):
                        selections[key] = [name for name in selections[key] if name not in invalidated]
                        if not selections[key]:
                            selections.pop(key)
                        Path(selections_path).write_text(
                            _yaml.safe_dump(selections, allow_unicode=True, sort_keys=False),
                            encoding="utf-8",
                        )
            if close_dialog:
                dialog.accept()
                self._prompts_refresh(only_scene_id=scene_id, only_model_key=model_key)
                self._refresh_lightbox(only_scene_id=scene_id)
            else:
                status.setText("Prompt saved.")
            return True

        def _set_image_running(running: bool):
            generate_image.setEnabled(not running)
            update_lightbox.setEnabled(not running)
            regenerate.setEnabled(not running)
            save.setEnabled(not running)
            cancel.setEnabled(not running)
            tweak_beat.setEnabled(not running)
            tweak_beat_action.setEnabled(not running)
            save_image.setEnabled(not running and bool(candidate_state["path"]))
            progress.setVisible(running)

        # Defined once (not re-created per click) so a stray connection left over from
        # a previous click, or from this dialog being closed mid-generation, can always
        # be found and disconnected by identity instead of silently piling up on the
        # controller's shared signals — each extra stray connection would otherwise fire
        # against this dialog's widgets even after they were deleted, raising a
        # RuntimeError deep inside Qt's signal dispatch and stalling the event loop.
        def _show_progress(value: int, message: str):
            if sip.isdeleted(dialog):
                return
            progress.setValue(value)
            status.setText(message)

        def _show_candidate(success: bool, payload: str):
            try:
                self.controller.pipeline_finished.disconnect(_show_candidate)
                self.controller.pipeline_progress.disconnect(_show_progress)
            except Exception:
                pass
            if sip.isdeleted(dialog):
                return
            _set_image_running(False)
            if not success:
                missing_models_prefix = "[missing-models]\n"
                if payload.startswith(missing_models_prefix):
                    message = payload[len(missing_models_prefix):]
                    status.setText("Model setup required before image generation.")
                    QMessageBox.warning(dialog, "Model files missing", message)
                    return
                status.setText(f"Image generation failed: {payload}")
                return
            candidate_state["path"] = payload
            save_image.setEnabled(True)
            _update_save_states()
            pixmap = QPixmap(payload)
            if not pixmap.isNull():
                preview.setPixmap(pixmap.scaled(
                    840, 300, Qt.AspectRatioMode.KeepAspectRatio,
                    Qt.TransformationMode.SmoothTransformation,
                ))
                preview.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
                preview.mousePressEvent = lambda event: self._open_image_viewer(payload)
            progress.setValue(100)
            status.setText("Candidate ready. Save it or adjust the prompt and generate again.")

        def _reload_preview_image():
            if sip.isdeleted(dialog):
                return
            candidates = [
                os.path.join(
                    lightbox_dir,
                    f"scene_{scene_id:03d}_{model_key}_b{beat_index:02d}_v{variant}.png",
                )
                for variant in (2, 1, 3)
            ]
            if is_preview_model:
                candidates.extend(
                    os.path.join(
                        preview_dir,
                        f"scene_{scene_id:03d}_{model_key}_b{beat_index:02d}_v{variant}.png",
                    )
                    for variant in (2, 1, 3)
                )
            new_path = next((path for path in candidates if os.path.exists(path)), "")
            if not new_path:
                return
            pixmap = _load_thumbnail(new_path, 840, 300)
            if pixmap.isNull():
                return
            preview.setPixmap(pixmap)
            preview.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
            preview.mousePressEvent = (
                lambda event, path=new_path: self._open_image_viewer(path)
            )

        def _show_lightbox_done(success: bool, payload: str):
            _disconnect_generation_signals()
            if sip.isdeleted(dialog):
                return
            _set_image_running(False)
            progress.setValue(100)
            if success:
                self._prompts_refresh(only_scene_id=scene_id, only_model_key=model_key)
                self._refresh_lightbox(only_scene_id=scene_id)
                _reload_preview_image()
                reload_viewer = getattr(self, "_lightbox_viewer_reload", None)
                if callable(reload_viewer):
                    reload_viewer()
                status.setText(
                    f"Scene {scene_id} beat {beat_index} {model_key} Lightbox variants updated."
                )
            else:
                status.setText(f"Lightbox update failed: {payload}")

        def _disconnect_generation_signals():
            try:
                self.controller.pipeline_finished.disconnect(_show_candidate)
            except Exception:
                pass
            try:
                self.controller.pipeline_finished.disconnect(_show_lightbox_done)
            except Exception:
                pass
            try:
                self.controller.pipeline_progress.disconnect(_show_progress)
            except Exception:
                pass

        dialog.finished.connect(lambda _result: _disconnect_generation_signals())

        def _generate_image():
            prompt = prompt_editor.toPlainText().strip()
            if not prompt:
                QMessageBox.warning(dialog, "Empty prompt", "Enter a prompt before generating an image.")
                return
            if getattr(self.controller, "_thread", None) is not None:
                QMessageBox.warning(dialog, "Pipeline busy", "Wait for the current pipeline operation to finish.")
                return
            # Guard against a leftover connection from a previous click in this same
            # dialog (e.g. Generate Image clicked twice before the first finished).
            _disconnect_generation_signals()
            _set_image_running(True)
            progress.setValue(0)
            status.setText(f"Generating neutral-seed {model_key} image...")
            self.controller.pipeline_progress.connect(_show_progress)
            self.controller.pipeline_finished.connect(_show_candidate)
            self.controller.run_pipeline("prompt_image_candidate", {
                "preview_scene_id": scene_id,
                "preview_beat_index": beat_index,
                "preview_model_key": model_key,
                "preview_prompt": prompt,
            })

        def _save_image():
            candidate_path = candidate_state["path"]
            if not candidate_path or not os.path.exists(candidate_path):
                QMessageBox.warning(dialog, "No candidate", "Generate an image first.")
                return
            if not _save(close_dialog=False):
                return
            if is_preview_model:
                destination_dir = ProjectLayout(project).preview_images
            else:
                destination_dir = lightbox_dir
            os.makedirs(destination_dir, exist_ok=True)
            destination = os.path.join(
                destination_dir,
                f"scene_{scene_id:03d}_{model_key}_b{beat_index:02d}_v2.png",
            )
            import shutil as _shutil
            _shutil.copy2(candidate_path, destination)
            os.remove(candidate_path)
            candidate_state["path"] = ""
            save_image.setEnabled(False)
            _update_save_states()
            preview.mousePressEvent = lambda event: self._open_image_viewer(destination)
            status.setText(f"Saved neutral image to {destination_dir}.")
            self._prompts_refresh(only_scene_id=scene_id, only_model_key=model_key)
            # Only rebuild the grid whose folder actually changed — rebuilding both
            # forces every thumbnail in the *other*, untouched grid to be re-decoded
            # from disk, which is what made this action feel like a freeze.
            if is_preview_model:
                self._refresh_draft_grid()
            else:
                self._refresh_lightbox(only_scene_id=scene_id)

        def _update_lightbox():
            if getattr(self.controller, "_thread", None) is not None:
                QMessageBox.warning(
                    dialog, "Pipeline busy", "Wait for the current pipeline operation to finish."
                )
                return
            # Release pixmaps that are displaying the files about to be
            # overwritten, so Windows can replace those PNGs. Do this before
            # _save(), which deletes the same files for non-preview models.
            release_viewer = getattr(self, "_lightbox_viewer_release", None)
            if callable(release_viewer):
                release_viewer()
            preview.clear()
            if not _save(close_dialog=False):
                _reload_preview_image()
                reload_viewer = getattr(self, "_lightbox_viewer_reload", None)
                if callable(reload_viewer):
                    reload_viewer()
                return
            _disconnect_generation_signals()
            _set_image_running(True)
            progress.setValue(0)
            status.setText(
                f"Updating Lightbox for scene {scene_id} beat {beat_index} {model_key}..."
            )
            self.controller.pipeline_progress.connect(_show_progress)
            self.controller.pipeline_finished.connect(_show_lightbox_done)
            self._pending_lightbox_scene_id = scene_id
            self._pending_lightbox_model_key = model_key
            self.controller.run_pipeline("final_images", {
                "lightbox_scene_id": scene_id,
                "lightbox_beat_index": beat_index,
                "lightbox_model_key": model_key,
                "force_lightbox_update": True,
            })

        pending_beat_tweak = {"args": None}

        def _tweak_beat():
            # A third exec() on top of Lightbox + Tweak Prompt never appears on
            # Windows. Close this popup first, then open the beat editor after
            # exec() returns — same nesting depth as Tweak Prompt itself.
            owner = dialog.parentWidget() or self
            pending_beat_tweak["args"] = (scene_id, beat_index, model_key, owner)
            dialog.accept()

        cancel.clicked.connect(dialog.reject)
        regenerate.clicked.connect(_regenerate)
        save.clicked.connect(lambda: _save(close_dialog=False))
        generate_image.clicked.connect(_generate_image)
        update_lightbox.clicked.connect(_update_lightbox)
        save_image.clicked.connect(_save_image)
        tweak_beat.clicked.connect(_tweak_beat)
        tweak_beat_action.clicked.connect(_tweak_beat)
        self._prompt_dialog_depth = getattr(self, "_prompt_dialog_depth", 0) + 1
        try:
            dialog.exec()
        finally:
            self._prompt_dialog_depth -= 1
        if getattr(self, "_prompt_dialog_depth", 0) <= 0 and getattr(
            self, "_prompt_grid_refresh_pending", False
        ):
            pending_sid = getattr(self, "_prompt_grid_refresh_scene_id", None)
            pending_key = getattr(self, "_prompt_grid_refresh_model_key", None)
            self._prompt_grid_refresh_pending = False
            self._prompt_grid_refresh_scene_id = None
            self._prompt_grid_refresh_model_key = None
            self._prompts_refresh(only_scene_id=pending_sid, only_model_key=pending_key)
        pending = pending_beat_tweak["args"]
        if pending:
            self._open_beat_editor_from_prompt(*pending)

    def _open_prompt_scene_dialog(self, scene_id: int, candidate: bool = False,
                                  prior_override=None) -> None:
        import yaml as _yaml
        from PyQt6.QtWidgets import QDialog, QTextEdit

        scenes, dubbing, prompts, overrides = self._prompts_project_data()
        scene = next((s for s in scenes if int(s["id"]) == scene_id), {})
        original = scene.get("text", "")
        dub_entry = dubbing.get(scene_id) or dubbing.get(str(scene_id)) or {}
        italian = dub_entry.get("dubbed", "") if isinstance(dub_entry, dict) else str(dub_entry)
        llama_prompt = prompts.get(scene_id) or prompts.get(str(scene_id)) or ""
        working_prompt = overrides.get(scene_id) or overrides.get(str(scene_id)) or llama_prompt

        project = self.project_path_input.text().strip()
        image_path = os.path.join(ProjectLayout(project).preview_images, f"scene_{scene_id:03d}.png")
        backup_path = image_path + ".prompt_backup"
        overrides_path = os.path.join(project, "output", "prompt_overrides.yaml")

        dlg = QDialog(self)
        dlg.setWindowTitle(f"Scene {scene_id} prompt refinement")
        dlg.setModal(True)
        dlg.resize(900, 760)
        dlg.setMinimumSize(720, 600)
        dlg.setWindowFlag(Qt.WindowType.WindowMaximizeButtonHint, True)
        layout = QVBoxLayout(dlg)

        preview = QLabel("No preview image yet")
        preview.setAlignment(Qt.AlignmentFlag.AlignCenter)
        preview.setMinimumHeight(260)
        if os.path.exists(image_path):
            pixmap = QPixmap(image_path)
            preview.setPixmap(pixmap.scaled(820, 360, Qt.AspectRatioMode.KeepAspectRatio,
                                            Qt.TransformationMode.SmoothTransformation))
            preview.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
            preview.setToolTip("Click to view the full-size image")
            preview.mousePressEvent = lambda event: self._open_image_viewer(image_path)
        layout.addWidget(preview)

        run_status = QLabel("")
        run_status.setStyleSheet("color:#8E8B90; font-size:13px;")
        run_progress = QProgressBar()
        run_progress.setRange(0, 100)
        run_progress.setVisible(False)
        layout.addWidget(run_status)
        layout.addWidget(run_progress)

        for heading, text in (("English original", original), ("Italian translation", italian)):
            heading_label = QLabel(heading)
            heading_label.setStyleSheet("font-size:16px; font-weight:bold;")
            layout.addWidget(heading_label)
            view = QTextEdit()
            view.setPlainText(text)
            view.setReadOnly(True)
            view.setFixedHeight(70)
            view.setStyleSheet("QTextEdit { font-size:18px; }")
            layout.addWidget(view)

        original_prompt_label = QLabel("Original Llama prompt (read only)")
        original_prompt_label.setStyleSheet("font-size:17px; font-weight:bold;")
        layout.addWidget(original_prompt_label)
        original_prompt_view = QTextEdit()
        original_prompt_view.setPlainText(llama_prompt)
        original_prompt_view.setReadOnly(True)
        original_prompt_view.setMinimumHeight(100)
        original_prompt_view.setStyleSheet(
            "QTextEdit { background:#131118; color:#C9A6E6; border:1px solid #36343B; "
            "border-radius:3px; padding:5px; font-size:21px; }"
        )
        layout.addWidget(original_prompt_view)

        working_prompt_label = QLabel("Working prompt")
        working_prompt_label.setStyleSheet("font-size:17px; font-weight:bold;")
        layout.addWidget(working_prompt_label)
        prompt_edit = QTextEdit()
        prompt_edit.setPlainText(working_prompt)
        prompt_edit.setMinimumHeight(120)
        prompt_edit.setStyleSheet("QTextEdit { font-size:21px; }")
        layout.addWidget(prompt_edit)

        tuning = QHBoxLayout()
        tuning.addWidget(QLabel("Qwen model:"))
        llama_model = QLineEdit(self.ollama_model_input.text().strip() or "qwen3:8b")
        tuning.addWidget(llama_model, 1)
        tuning.addWidget(QLabel("Schnell steps:"))
        steps = QSpinBox()
        steps.setRange(1, 20)
        steps.setValue(self.schnell_steps_input.value())
        tuning.addWidget(steps)
        tuning.addWidget(QLabel("Guidance:"))
        guidance = QDoubleSpinBox()
        guidance.setRange(0.0, 10.0)
        guidance.setValue(self.schnell_guidance_input.value())
        tuning.addWidget(guidance)
        layout.addLayout(tuning)

        buttons = QHBoxLayout()
        buttons.addStretch(1)
        btn_close = QPushButton("Discard Candidate" if candidate else "Close")
        btn_llama = QPushButton("Regenerate with Qwen")
        btn_run = QPushButton("Run FLUX Schnell")
        btn_commit = QPushButton("Commit to Preview Images")
        btn_commit.setEnabled(candidate)
        buttons.addWidget(btn_close)
        buttons.addWidget(btn_llama)
        buttons.addWidget(btn_run)
        buttons.addWidget(btn_commit)
        layout.addLayout(buttons)

        def _save_override() -> bool:
            text = prompt_edit.toPlainText().strip()
            if not text:
                QMessageBox.warning(dlg, "Empty prompt", "Enter a prompt first.")
                return False
            overrides[scene_id] = text
            overrides.pop(str(scene_id), None)
            os.makedirs(os.path.dirname(overrides_path), exist_ok=True)
            Path(overrides_path).write_text(
                _yaml.safe_dump(overrides, allow_unicode=True, sort_keys=False), encoding="utf-8"
            )
            self.ollama_model_input.setText(llama_model.text().strip() or "qwen3:8b")
            self.schnell_steps_input.setValue(steps.value())
            self.schnell_guidance_input.setValue(guidance.value())
            self.controller.blockSignals(True)
            try:
                self.controller.save_settings(self._collect_settings_from_form())
            finally:
                self.controller.blockSignals(False)
            return True

        candidate_state = {"resolved": False, "has_candidate": candidate}

        def _set_running(running: bool):
            btn_run.setEnabled(not running)
            btn_llama.setEnabled(not running)
            btn_close.setEnabled(not running)
            btn_commit.setEnabled(not running and candidate_state["has_candidate"])
            run_progress.setVisible(running)

        def _run_preview():
            prompt = prompt_edit.toPlainText().strip()
            if not prompt:
                QMessageBox.warning(dlg, "Empty prompt", "Enter a prompt first.")
                return
            if getattr(self.controller, "_thread", None) is not None:
                QMessageBox.warning(dlg, "Pipeline busy", "Wait for the current pipeline operation to finish.")
                return
            if not candidate_state["has_candidate"] and os.path.exists(image_path):
                if os.path.exists(backup_path):
                    os.remove(backup_path)
                os.replace(image_path, backup_path)

            self.schnell_steps_input.setValue(steps.value())
            self.schnell_guidance_input.setValue(guidance.value())
            self.controller.blockSignals(True)
            try:
                self.controller.save_settings(self._collect_settings_from_form())
            finally:
                self.controller.blockSignals(False)

            _set_running(True)
            run_progress.setValue(0)
            run_status.setText(f"Generating scene {scene_id} with FLUX schnell...")

            def _show_progress(value: int, message: str):
                run_progress.setValue(value)
                run_status.setText(message)

            def _show_candidate(success: bool, payload: str):
                try:
                    self.controller.pipeline_finished.disconnect(_show_candidate)
                    self.controller.pipeline_progress.disconnect(_show_progress)
                except Exception:
                    pass
                _set_running(False)
                if success:
                    candidate_state["has_candidate"] = True
                    btn_close.setText("Discard Candidate")
                    btn_commit.setEnabled(True)
                    pixmap = QPixmap(image_path)
                    preview.setPixmap(pixmap.scaled(
                        820, 360, Qt.AspectRatioMode.KeepAspectRatio,
                        Qt.TransformationMode.SmoothTransformation
                    ))
                    preview.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
                    preview.setToolTip("Click to view the full-size image")
                    preview.mousePressEvent = lambda event: self._open_image_viewer(image_path)
                    run_progress.setValue(100)
                    run_status.setText(f"Scene {scene_id} candidate ready. Commit or adjust and run again.")
                else:
                    if os.path.exists(backup_path):
                        os.replace(backup_path, image_path)
                    run_status.setText(f"Generation failed: {payload}")

            self.controller.pipeline_progress.connect(_show_progress)
            self.controller.pipeline_finished.connect(_show_candidate)
            self.controller.run_pipeline("preview_scene", {
                "preview_scene_id": scene_id,
                "preview_prompt": prompt,
                "schnell_steps": steps.value(),
                "schnell_guidance": guidance.value(),
            })

        def _commit():
            if not _save_override():
                return
            if os.path.exists(backup_path):
                os.remove(backup_path)
            candidate_state["resolved"] = True
            self._prompts_refresh()
            self._refresh_draft_grid()
            dlg.accept()

        def _discard_candidate():
            if candidate_state["has_candidate"] and not candidate_state["resolved"]:
                candidate_state["resolved"] = True
                if os.path.exists(image_path):
                    os.remove(image_path)
                if os.path.exists(backup_path):
                    os.replace(backup_path, image_path)
                self._refresh_draft_grid()
                self._prompts_refresh()

        def _close_or_discard():
            _discard_candidate()
            dlg.reject()

        def _regenerate_with_llama():
            from prompts.prompt_builder import PromptBuilder
            builder = PromptBuilder(
                style_preset=self.style_preset_input.currentText(),
                default_aspect_ratio=self.aspect_ratio_input.currentText(),
                use_ollama=True,
                ollama_model=llama_model.text().strip() or "qwen3:8b",
                ollama_host=self.ollama_host_input.text().strip() or "http://localhost:11434",
            )
            try:
                prompt_edit.setPlainText(builder.build_prompt({"id": scene_id, "text": original}))
            except Exception as exc:
                QMessageBox.warning(dlg, "Llama generation failed", str(exc))

        btn_close.clicked.connect(_close_or_discard)
        dlg.rejected.connect(_discard_candidate)
        btn_llama.clicked.connect(_regenerate_with_llama)
        btn_run.clicked.connect(_run_preview)
        btn_commit.clicked.connect(_commit)

        # Suppress grid rebuilds while this dialog is modal (see _refresh_draft_grid).
        self._draft_dialog_depth = getattr(self, "_draft_dialog_depth", 0) + 1
        try:
            dlg.exec()
        finally:
            self._draft_dialog_depth -= 1
        if self._draft_dialog_depth <= 0 and getattr(self, "_draft_grid_refresh_pending", False):
            self._draft_grid_refresh_pending = False
            self._refresh_draft_grid()

    # ── Helpers ───────────────────────────────────────────────────────────────

    def _dub_yaml_path(self) -> str:
        project = self.project_path_input.text().strip()
        return os.path.join(project, "output", "dubbing.yaml") if project else ""

    def _dub_audio_path(self, sid: int) -> str:
        project = self.project_path_input.text().strip()
        return os.path.join(project, "output", "audio", f"scene_{sid:03d}.mp3") if project else ""

    def _dub_scenes_yaml_path(self) -> str:
        project = self.project_path_input.text().strip()
        return os.path.join(project, "output", "scenes.yaml") if project else ""

    def _dub_update_total_duration(self) -> None:
        """Show the combined duration of the currently dubbed scene audio."""
        total_seconds = 0.0
        for sid in getattr(self, "_dub_editors", {}):
            audio_path = self._dub_audio_path(sid)
            if not os.path.exists(audio_path):
                continue
            try:
                from mutagen.mp3 import MP3
                total_seconds += MP3(audio_path).info.length
            except Exception:
                try:
                    from moviepy import AudioFileClip
                    clip = AudioFileClip(audio_path)
                    total_seconds += clip.duration
                    clip.close()
                except Exception:
                    pass
        rounded_seconds = max(0, int(total_seconds + 0.5))
        minutes, seconds = divmod(rounded_seconds, 60)
        self._dub_duration_label.setText(f"{minutes:02d}:{seconds:02d}")

    def _dub_segment_speed_text(self, sid: int) -> str:
        """Speed badge text for a scene, based on the TTS rate used for its current audio."""
        if not os.path.exists(self._dub_audio_path(sid)):
            return "—"
        pct = getattr(self, "_dub_rates", {}).get(sid)
        if pct is None:
            return "—"
        return f"{1 + pct / 100:.2f}x"

    def _dub_segment_duration(self, sid: int) -> str:
        """Duration badge text (mm:ss) for a single scene's dubbed audio file."""
        audio_path = self._dub_audio_path(sid)
        if not os.path.exists(audio_path):
            return "--:--"
        seconds = 0.0
        try:
            from mutagen.mp3 import MP3
            seconds = MP3(audio_path).info.length
        except Exception:
            try:
                from moviepy import AudioFileClip
                clip = AudioFileClip(audio_path)
                seconds = clip.duration
                clip.close()
            except Exception:
                return "--:--"
        total = max(0, int(seconds + 0.5))
        minutes, secs = divmod(total, 60)
        return f"{minutes:02d}:{secs:02d}"

    def _dub_segment_duration_seconds(self, sid: int) -> float:
        audio_path = self._dub_audio_path(sid)
        cache = getattr(self, "_dub_duration_cache", None)
        if cache is None:
            cache = {}
            self._dub_duration_cache = cache
        try:
            stamp = os.path.getmtime(audio_path) if audio_path and os.path.exists(audio_path) else None
        except OSError:
            stamp = None
        cached = cache.get(audio_path)
        if cached is not None and cached[0] == stamp:
            return cached[1]
        duration = 0.0
        if stamp is not None:
            try:
                from mutagen.mp3 import MP3
                duration = float(MP3(audio_path).info.length)
            except Exception:
                try:
                    from moviepy import AudioFileClip
                    clip = AudioFileClip(audio_path)
                    duration = float(clip.duration)
                    clip.close()
                except Exception:
                    duration = 0.0
        cache[audio_path] = (stamp, duration)
        return duration

    def _shot_requirement(self, sid: int) -> tuple:
        """Required stills for one scene: dubbed seconds / optimal shot length."""
        from video.ken_burns_generator import required_shot_count

        audio = self._dub_segment_duration_seconds(sid)
        return required_shot_count(audio), audio

    def _shot_badge_tooltip(self, selected: int, required: int, audio: float) -> str:
        from video.ken_burns_generator import OPTIMAL_SHOT_SECONDS

        if audio <= 0:
            return "Dub this scene to calculate how many shots the audio needs."
        return (
            f"{selected} selected image(s); {required} required. "
            f"{audio:.0f}s of dubbed audio at {OPTIMAL_SHOT_SECONDS:.0f}s per shot."
        )

    def _dub_selected_image_counts(self) -> dict:
        project = self.project_path_input.text().strip()
        path = os.path.join(project, "output", "lightbox_selections.yaml") if project else ""
        if not path or not os.path.exists(path):
            return {}
        try:
            import yaml as _yaml
            data = _yaml.safe_load(Path(path).read_text(encoding="utf-8")) or {}
            return {int(sid): len(files) for sid, files in data.items() if isinstance(files, list)}
        except Exception:
            return {}

    def _image_badge_style(self, selected: int, optimum: int) -> str:
        if selected < optimum:
            bg, border, color = "#3A2D1E", "#6B5130", "#F3C98B"   # orange — under
        elif selected == optimum:
            bg, border, color = "#1E3A2C", "#2F5B41", "#9FD6B8"   # green — matched
        else:
            bg, border, color = "#3A1E1E", "#6B3030", "#F3908B"   # red — over
        return (
            f"color:{color}; font-size:14px; font-weight:bold; background:{bg}; "
            f"border:1px solid {border}; border-radius:8px; padding:1px 6px;"
        )

    def _dub_update_image_badges(self, only_sid: int = None) -> None:
        labels = getattr(self, "_dub_image_labels", {})
        selected_counts = self._dub_selected_image_counts()
        scene_ids = [only_sid] if only_sid is not None else labels.keys()
        for sid in scene_ids:
            label = labels.get(sid)
            if label is None:
                continue
            selected = selected_counts.get(sid, 0)
            required, audio = self._shot_requirement(sid)
            label.setText(f"Images {selected} / {required}")
            label.setStyleSheet(self._image_badge_style(selected, required))
            label.setToolTip(self._shot_badge_tooltip(selected, required, audio))

    def _dub_update_segment_badges(self, sid: int) -> None:
        """Refresh a single scene card's speed/duration badges."""
        speed_lbl = getattr(self, "_dub_speed_labels", {}).get(sid)
        if speed_lbl:
            speed_lbl.setText(self._dub_segment_speed_text(sid))
        dur_lbl = getattr(self, "_dub_duration_labels", {}).get(sid)
        if dur_lbl:
            dur_lbl.setText(self._dub_segment_duration(sid))
        self._dub_update_image_badges(sid)
        self._lightbox_update_image_badges(sid)

    def _dub_bookmark_path(self) -> str:
        project = self.project_path_input.text().strip()
        return os.path.join(project, "output", "dubbing_bookmark.yaml") if project else ""

    def _dub_state(self, sid: int) -> str:
        """Return 'not_dubbed', 'to_redub', or 'dubbed' for a scene."""
        audio = self._dub_audio_path(sid)
        if not os.path.exists(audio):
            return "not_dubbed"
        if self._dub_dirty.get(sid, False):
            return "to_redub"
        return "dubbed"

    def _dub_apply_card_state(self, sid: int) -> None:
        """Update card border colour and preview button to reflect current state."""
        state = self._dub_state(sid)
        card  = self._dub_cards.get(sid)
        btn   = self._dub_preview_btns.get(sid)
        if not card or not btn:
            return
        bg, col = {
            "not_dubbed": self._DUB_NOT_DUBBED,
            "to_redub":   self._DUB_TO_REDUB,
            "dubbed":     self._DUB_DUBBED,
        }[state]
        border = {
            "not_dubbed": "#36343B",
            "to_redub":   "#F8B23D",
            "dubbed":     "#4CAF50",
        }[state]
        if sid == getattr(self, "_dub_selected_sid", None):
            border = "#96BDE2"
        card.setStyleSheet(
            f"QWidget#dubCard {{ background:#1D1B20; border:2px solid {border}; border-radius:4px; }}"
        )
        icon = {"not_dubbed": "▶", "to_redub": "⟳", "dubbed": "▶"}[state]
        btn.setText(icon)
        btn.setStyleSheet(
            f"QPushButton {{ background:{bg}; color:{col}; border:1px solid {border}; "
            f"border-radius:3px; font-size:16px; "
            f"min-width:28px; max-width:28px; min-height:28px; max-height:28px; padding:0; }}"
            f"QPushButton:hover {{ background:#2A282F; }}"
        )

    def _dub_load_from_scenes(self) -> None:
        scenes_path = self._dub_scenes_yaml_path()
        if not scenes_path or not os.path.exists(scenes_path):
            QMessageBox.warning(self, "No scenes", "Run 'Split Scenes' first.")
            return
        import yaml as _yaml
        scenes = (_yaml.safe_load(Path(scenes_path).read_text(encoding="utf-8")) or {}).get("scenes", [])
        dub_path = self._dub_yaml_path()
        existing: dict = {}
        if dub_path and os.path.exists(dub_path):
            existing = _yaml.safe_load(Path(dub_path).read_text(encoding="utf-8")) or {}
        self._dub_populate(scenes, existing)

    # ── Find / Replace ────────────────────────────────────────────────────────

    def _dub_toggle_find_panel(self) -> None:
        if self._dub_find_panel.isVisible():
            self._dub_close_find_panel()
        else:
            self._dub_open_find_panel()

    def _dub_open_find_panel(self) -> None:
        self._dub_find_panel.setVisible(True)
        self._dub_find_input.setFocus()
        self._dub_find_input.selectAll()
        self._dub_find_cursor = None  # reset position tracker

    def _dub_close_find_panel(self) -> None:
        self._dub_find_panel.setVisible(False)
        self._dub_find_status.setText("")
        self._dub_find_cursor = None

    def _dub_find_editors(self):
        """Return list of (scene_id, QPlainTextEdit) in scene order."""
        if not hasattr(self, "_dub_editors"):
            return []
        return sorted(self._dub_editors.items())

    def _dub_search_flags(self):
        import re
        flags = 0 if self._dub_find_case.isChecked() else re.IGNORECASE
        return flags

    def _dub_find_in_text(self, text: str, query: str) -> list:
        """Return list of (start, end) match spans."""
        import re
        if not query:
            return []
        pattern = re.escape(query)
        if self._dub_find_word.isChecked():
            pattern = r'\b' + pattern + r'\b'
        flags = self._dub_search_flags()
        return [(m.start(), m.end()) for m in re.finditer(pattern, text, flags)]

    def _dub_find_next(self) -> None:
        self._dub_find_step(forward=True)

    def _dub_find_prev(self) -> None:
        self._dub_find_step(forward=False)

    def _dub_find_step(self, forward: bool) -> None:
        query = self._dub_find_input.text()
        if not query:
            return
        editors = self._dub_find_editors()
        if not editors:
            return

        # Build flat list of all matches: (sid, editor, start, end)
        all_matches = []
        for sid, ed in editors:
            for start, end in self._dub_find_in_text(ed.toPlainText(), query):
                all_matches.append((sid, ed, start, end))

        if not all_matches:
            self._dub_find_status.setText("No matches")
            self._dub_find_cursor = None
            return
        self._dub_find_status.setText(f"{len(all_matches)} match(es)")

        # Advance the index
        cur = getattr(self, "_dub_find_cursor", None)
        if cur is None:
            idx = 0 if forward else len(all_matches) - 1
        else:
            if forward:
                idx = (cur + 1) % len(all_matches)
            else:
                idx = (cur - 1) % len(all_matches)

        self._dub_find_cursor = idx
        sid, ed, start, end = all_matches[idx]
        self._dub_highlight_match(ed, start, end)

    def _dub_highlight_match(self, ed, start: int, end: int) -> None:
        from PyQt6.QtGui import QTextCursor
        cursor = ed.textCursor()
        cursor.setPosition(start)
        cursor.setPosition(end, QTextCursor.MoveMode.KeepAnchor)
        ed.setTextCursor(cursor)
        ed.setFocus()
        ed.ensureCursorVisible()
        # Scroll the card into the dubbing scroll area
        card = ed.parentWidget()
        if card and hasattr(self, "_dub_scroll_area"):
            self._dub_scroll_area.ensureWidgetVisible(card)

    def _dub_replace_one(self) -> None:
        from PyQt6.QtGui import QTextCursor
        query = self._dub_find_input.text()
        replacement = self._dub_replace_input.text()
        if not query:
            return
        # Replace current selection if it matches, then find next
        for sid, ed in self._dub_find_editors():
            if ed.hasFocus():
                cursor = ed.textCursor()
                if cursor.hasSelection():
                    selected = cursor.selectedText()
                    import re
                    pattern = re.escape(query)
                    if self._dub_find_word.isChecked():
                        pattern = r'\b' + pattern + r'\b'
                    flags = self._dub_search_flags()
                    if re.fullmatch(pattern, selected, flags):
                        cursor.insertText(replacement)
                        self._dub_dirty[sid] = True
                        self._dub_refresh_status()
                break
        self._dub_find_next()

    def _dub_replace_all(self) -> None:
        import re
        query = self._dub_find_input.text()
        replacement = self._dub_replace_input.text()
        if not query:
            return
        pattern = re.escape(query)
        if self._dub_find_word.isChecked():
            pattern = r'\b' + pattern + r'\b'
        flags = self._dub_search_flags()
        count = 0
        for sid, ed in self._dub_find_editors():
            text = ed.toPlainText()
            new_text, n = re.subn(pattern, replacement, text, flags=flags)
            if n:
                ed.setPlainText(new_text)
                self._dub_dirty[sid] = True
                self._dub_refresh_status()
                count += n
        self._dub_find_status.setText(f"Replaced {count} occurrence(s)")

    def _dub_speed_changed(self, value: float) -> None:
        """Mirror the Dubbing tab speed control into the Settings tab TTS rate field."""
        if not hasattr(self, "tts_rate_input"):
            return
        pct = round((value - 1.0) * 100)
        if self.tts_rate_input.value() != pct:
            self.tts_rate_input.blockSignals(True)
            self.tts_rate_input.setValue(pct)
            self.tts_rate_input.blockSignals(False)

    def _tts_rate_changed(self, value: int) -> None:
        """Mirror the Settings tab TTS rate field into the Dubbing tab speed control."""
        if not hasattr(self, "_dub_speed_input"):
            return
        speed = round(1.0 + value / 100.0, 2)
        if abs(self._dub_speed_input.value() - speed) > 1e-6:
            self._dub_speed_input.blockSignals(True)
            self._dub_speed_input.setValue(speed)
            self._dub_speed_input.blockSignals(False)

    def _dub_export_word(self) -> None:
        project = self.project_path_input.text().strip()
        if not project:
            QMessageBox.warning(self, "No project", "Open a project first.")
            return
        editors: dict = getattr(self, "_dub_editors", {})
        if not editors:
            QMessageBox.warning(self, "Nothing to export", "Load scenes in the Dubbing tab first.")
            return
        try:
            from docx import Document
            from docx.shared import Pt, RGBColor
        except ImportError:
            QMessageBox.critical(self, "Missing dependency",
                                 "python-docx is not installed.\nRun: pip install python-docx")
            return

        doc = Document()
        doc.core_properties.title = os.path.basename(project)

        style = doc.styles["Normal"]
        style.font.name = "Calibri"
        style.font.size = Pt(11)

        heading = doc.add_heading(os.path.basename(project), level=1)
        heading.runs[0].font.color.rgb = RGBColor(0x1F, 0x49, 0x7D)

        for sid in sorted(editors.keys()):
            text = editors[sid].toPlainText().strip()
            doc.add_paragraph(text)

        out_dir = os.path.join(project, "output")
        os.makedirs(out_dir, exist_ok=True)
        project_name = os.path.basename(project).replace(" ", "_")
        out_path = os.path.join(out_dir, f"{project_name}_dubbing.docx")
        try:
            doc.save(out_path)
        except PermissionError:
            QMessageBox.warning(self, "Export failed",
                                f"Could not write:\n{out_path}\n\nClose the file in Word and try again.")
            return
        msg = QMessageBox(self)
        msg.setWindowTitle("Exported")
        msg.setText(f"Word file saved to:\n{out_path}")
        msg.setIcon(QMessageBox.Icon.NoIcon)
        msg.exec()

    def _dub_populate(self, scenes: list, existing: dict = None, from_disk: bool = False) -> None:
        existing = existing or {}
        while self._dub_cards_layout.count() > 1:
            item = self._dub_cards_layout.takeAt(0)
            if item.widget():
                item.widget().deleteLater()
        self._dub_editors: dict       = {}   # sid → QPlainTextEdit
        self._dub_cards:   dict       = {}   # sid → card QWidget
        self._dub_preview_btns: dict  = {}   # sid → QPushButton
        self._dub_dirty:   dict       = {}   # sid → bool (text changed after last dub)
        self._dub_spell_highlighters  = {}   # sid → _SpellHighlighter
        self._dub_speed_labels: dict  = {}   # sid → QLabel (speed badge)
        self._dub_duration_labels: dict = {} # sid → QLabel (duration badge)
        self._dub_image_labels: dict = {}    # sid → QLabel (selected / required stills)
        self._dub_rates:   dict       = {}   # sid → TTS rate % used for its current audio
        self._dub_selected_sid = None
        # Load bookmark from disk for this project
        self._dub_bookmarks: dict = {}
        bm_path = self._dub_bookmark_path()
        if bm_path and os.path.exists(bm_path):
            try:
                import yaml as _yaml
                bm_data = _yaml.safe_load(Path(bm_path).read_text(encoding="utf-8")) or {}
                if bm_data.get("bookmarked_scene"):
                    self._dub_bookmarks[int(bm_data["bookmarked_scene"])] = True
            except Exception:
                pass

        for scene in scenes:
            sid      = int(scene["id"])
            original = scene.get("text", "")
            entry    = existing.get(sid, {})
            dubbed   = (entry.get("dubbed") if isinstance(entry, dict) else original) or original
            rate_pct = entry.get("rate_pct") if isinstance(entry, dict) else None
            if rate_pct is not None:
                self._dub_rates[sid] = int(rate_pct)

            card = QWidget()
            card.setObjectName("dubCard")
            cl = QVBoxLayout(card)
            cl.setContentsMargins(10, 8, 10, 8)
            cl.setSpacing(4)

            # Header row: scene label | char count | preview btn
            hdr = QHBoxLayout()
            id_lbl = QLabel(f"Scene {sid}")
            id_lbl.setStyleSheet("color:#96BDE2; font-weight:bold; font-size:13px; background:transparent; border:none;")
            char_lbl = QLabel(f"{len(dubbed)} chars")
            char_lbl.setStyleSheet("color:#8E8B90; font-size:12px; background:transparent; border:none;")
            char_lbl.setAlignment(Qt.AlignmentFlag.AlignRight | Qt.AlignmentFlag.AlignVCenter)

            speed_lbl = QLabel(self._dub_segment_speed_text(sid))
            speed_lbl.setToolTip("Speech speed used to dub this scene")
            speed_lbl.setStyleSheet(
                "color:#C9A6E6; font-size:12px; font-weight:bold; background:#2A2438; "
                "border:1px solid #46365A; border-radius:8px; padding:1px 6px;"
            )

            duration_lbl = QLabel(self._dub_segment_duration(sid))
            duration_lbl.setToolTip("Length of this scene's dubbed audio")
            duration_lbl.setStyleSheet(
                "color:#9FD6B8; font-size:12px; font-weight:bold; background:#1E3A2C; "
                "border:1px solid #2F5B41; border-radius:8px; padding:1px 6px;"
            )

            image_lbl = QLabel()
            image_lbl.setStyleSheet(
                "color:#F3C98B; font-size:14px; font-weight:bold; background:#3A2D1E; "
                "border:1px solid #6B5130; border-radius:8px; padding:1px 6px;"
            )

            font_size_slider = QSlider(Qt.Orientation.Horizontal)
            font_size_slider.setRange(8, 36)
            font_size_slider.setValue(17)
            font_size_slider.setFixedWidth(90)
            font_size_slider.setToolTip("Adjust translated text size for this scene")
            font_size_title = QLabel("Text size:")
            font_size_title.setCursor(QCursor(Qt.CursorShape.PointingHandCursor))
            font_size_title.setToolTip("Click to reset text size to 17px")
            font_size_lbl = QLabel("17px")
            font_size_lbl.setFixedWidth(44)
            font_size_lbl.setStyleSheet(
                "color:#8E8B90; font-size:12px; background:transparent; border:none;"
            )

            preview_btn = QPushButton("▶")
            preview_btn.setFixedSize(28, 28)
            preview_btn.setToolTip("Synthesise and play this segment")
            preview_btn.clicked.connect(lambda _, s=sid: self._dub_preview_segment(s))

            deepl_btn = QPushButton("DeepL")
            deepl_btn.setFixedHeight(28)
            deepl_btn.setToolTip("Select this translation and send Ctrl+C twice to DeepL")

            bm_btn = QPushButton("🔖")
            bm_btn.setFixedSize(28, 28)
            bm_btn.setCheckable(True)
            bm_btn.setChecked(self._dub_bookmarks.get(sid, False))
            bm_btn.setToolTip("Toggle bookmark (Ctrl+B cycles through bookmarks)")
            self._apply_bookmark_style(bm_btn, bm_btn.isChecked())
            bm_btn.toggled.connect(lambda checked, s=sid, b=bm_btn: self._dub_toggle_bookmark(s, checked, b))

            hdr.addWidget(id_lbl)
            hdr.addWidget(char_lbl, 1)
            hdr.addWidget(speed_lbl)
            hdr.addWidget(duration_lbl)
            hdr.addWidget(image_lbl)
            hdr.addWidget(font_size_title)
            hdr.addWidget(font_size_slider)
            hdr.addWidget(font_size_lbl)
            hdr.addWidget(deepl_btn)
            hdr.addWidget(bm_btn)
            hdr.addWidget(preview_btn)
            cl.addLayout(hdr)

            # Original (read-only)
            orig_lbl = QLabel(original)
            orig_lbl.setWordWrap(True)
            orig_lbl.setStyleSheet(
                "color:#5a6470; font-size:14px; background:#131118; "
                "border:1px solid #2a2830; border-radius:2px; padding:4px;"
            )
            cl.addWidget(orig_lbl)

            # Dubbed (editable)
            ed = QPlainTextEdit()
            ed.setPlainText(dubbed)
            ed.setPlaceholderText("Enter dubbed / translated text here…")
            ed.setMinimumHeight(70)
            ed.setVerticalScrollBarPolicy(Qt.ScrollBarPolicy.ScrollBarAlwaysOff)
            ed.setSizePolicy(QSizePolicy.Policy.Expanding, QSizePolicy.Policy.Fixed)
            ed.setCursorWidth(2)

            def _resize_editor(e=ed):
                last_block = e.document().lastBlock()
                document_height = math.ceil(e.blockBoundingGeometry(last_block).bottom())
                margins = e.contentsMargins()
                widget_chrome = (
                    margins.top() + margins.bottom() + e.frameWidth() * 2
                    + 12
                )
                target_height = max(70, document_height + widget_chrome)
                if e.height() != target_height:
                    e.setFixedHeight(target_height)

            def _on_editor_resize(event, e=ed, resize_editor=_resize_editor):
                QPlainTextEdit.resizeEvent(e, event)
                QTimer.singleShot(0, lambda: resize_editor(e))

            def _apply_font_size(size: int, e=ed, lbl=font_size_lbl, resize_editor=_resize_editor):
                lbl.setText(f"{size}px")
                e.setStyleSheet(
                    "QPlainTextEdit { background:#1D1B20; color:#E6E1E5; "
                    "border:1px solid #36343B; border-radius:2px; padding:4px; "
                    f"font-family:'Segoe UI',sans-serif; font-size:{size}px; }}"
                    "QPlainTextEdit:focus { border:1px solid #96BDE2; }"
                )
                resize_editor(e)

            _apply_font_size(font_size_slider.value())
            font_size_slider.valueChanged.connect(_apply_font_size)
            font_size_title.mousePressEvent = (
                lambda event, slider=font_size_slider: slider.setValue(17)
                if event.button() == Qt.MouseButton.LeftButton else None
            )
            ed.document().documentLayout().documentSizeChanged.connect(
                lambda _size, e=ed, resize_editor=_resize_editor: resize_editor(e)
            )
            ed.resizeEvent = _on_editor_resize

            def _on_text_changed(s=sid, lbl=char_lbl, e=ed, resize_editor=_resize_editor):
                lbl.setText(f"{len(e.toPlainText())} chars")
                resize_editor(e)
                self._dub_dirty[s] = True
                self._dub_has_unsaved = True
                self._dub_apply_card_state(s)
                self._dub_mark_unsaved()

            def _on_focus_in(event, s=sid, e=ed):
                self._dub_select_scene(s)
                QPlainTextEdit.focusInEvent(e, event)

            ed.textChanged.connect(_on_text_changed)
            ed.focusInEvent = _on_focus_in
            ed.setContextMenuPolicy(Qt.ContextMenuPolicy.CustomContextMenu)
            ed.customContextMenuRequested.connect(
                lambda pos, e=ed: self._dub_show_editor_context_menu(e, pos)
            )
            deepl_btn.clicked.connect(lambda _checked, e=ed: self._dub_send_to_deepl(e))

            cl.addWidget(ed)
            for card_widget in [card, *card.findChildren(QWidget)]:
                card_widget.setProperty("dubSceneId", sid)
                card_widget.installEventFilter(self)
            self._dub_editors[sid]      = ed
            self._dub_cards[sid]        = card
            self._dub_preview_btns[sid] = preview_btn
            self._dub_speed_labels[sid]    = speed_lbl
            self._dub_duration_labels[sid] = duration_lbl
            self._dub_image_labels[sid] = image_lbl
            # Attach spell-check highlighter — block signals so rehighlight()
            # does not fire textChanged and spuriously mark the scene as dirty.
            lang = getattr(self, "_dub_spell_lang", "it")
            if lang != "off":
                ed.blockSignals(True)
                hl = _SpellHighlighter(ed.document(), language=lang)
                ed.blockSignals(False)
                self._dub_spell_highlighters[sid] = hl
            self._dub_dirty[sid] = False  # must be set AFTER highlighter creation
            self._dub_cards_layout.insertWidget(self._dub_cards_layout.count() - 1, card)
            self._dub_apply_card_state(sid)

        if self._dub_editors:
            self._dub_select_scene(min(self._dub_editors))

        self._dub_status_label.setText(f"{len(scenes)} scene(s) loaded.")
        self._dub_update_total_duration()
        self._dub_update_image_badges()
        self._dub_has_unsaved = not from_disk
        self._dub_mark_unsaved() if self._dub_has_unsaved else self._dub_mark_saved()

    def _dub_send_to_deepl(self, editor: QPlainTextEdit) -> None:
        """Select one scene translation and invoke DeepL's double-copy shortcut."""
        import ctypes

        editor.setFocus()
        editor.selectAll()

        user32 = ctypes.windll.user32
        key_up = 0x0002
        vk_control = 0x11
        vk_c = 0x43
        for _ in range(2):
            user32.keybd_event(vk_control, 0, 0, 0)
            user32.keybd_event(vk_c, 0, 0, 0)
            user32.keybd_event(vk_c, 0, key_up, 0)
            user32.keybd_event(vk_control, 0, key_up, 0)

    def _dub_mark_unsaved(self) -> None:
        self._dub_update_save_btn()
        self._dub_update_dub_btn()

    def _dub_select_scene(self, sid: int) -> None:
        """Select the scene used as the starting point for sequential playback."""
        previous_sid = getattr(self, "_dub_selected_sid", None)
        self._dub_selected_sid = sid
        self._dub_focused_sid = sid
        if previous_sid in getattr(self, "_dub_cards", {}):
            self._dub_apply_card_state(previous_sid)
        if sid in getattr(self, "_dub_cards", {}):
            self._dub_apply_card_state(sid)
        if hasattr(self, "_dub_status_label"):
            self._dub_status_label.setText(f"Scene {sid} selected for playback.")

    def eventFilter(self, watched, event):
        if event.type() == QEvent.Type.MouseButtonPress:
            sid = watched.property("dubSceneId")
            if sid is not None and event.button() == Qt.MouseButton.LeftButton:
                self._dub_select_scene(int(sid))
        return super().eventFilter(watched, event)

    def _dub_mark_saved(self) -> None:
        self._dub_update_save_btn()
        self._dub_update_dub_btn()

    def _apply_bookmark_style(self, btn, active: bool) -> None:
        if active:
            btn.setStyleSheet(
                "QPushButton { background:#4A3800; color:#FFD600; border:1px solid #FFD600; "
                "border-radius:3px; font-size:16px; min-width:28px; min-height:28px; padding:0; }"
                "QPushButton:hover { background:#5A4A00; }"
            )
        else:
            btn.setStyleSheet(
                "QPushButton { background:#2A2830; color:#8E8B90; border:1px solid #36343B; "
                "border-radius:3px; font-size:16px; min-width:28px; min-height:28px; padding:0; }"
                "QPushButton:hover { background:#36343B; }"
            )

    def _dub_toggle_bookmark(self, sid: int, checked: bool, btn) -> None:
        if checked:
            # Remove any existing bookmark from other cards
            for other_sid, active in list(self._dub_bookmarks.items()):
                if active and other_sid != sid:
                    self._dub_bookmarks[other_sid] = False
                    # Update the button visually
                    other_card = self._dub_cards.get(other_sid)
                    if other_card:
                        for child in other_card.findChildren(QPushButton):
                            if child.isCheckable() and child.text() == "🔖":
                                child.blockSignals(True)
                                child.setChecked(False)
                                child.blockSignals(False)
                                self._apply_bookmark_style(child, False)
        self._dub_bookmarks[sid] = checked
        self._apply_bookmark_style(btn, checked)
        # Persist to disk
        bm_path = self._dub_bookmark_path()
        if bm_path:
            import yaml as _yaml
            data = {"bookmarked_scene": sid if checked else None}
            Path(bm_path).write_text(_yaml.dump(data, allow_unicode=True), encoding="utf-8")

    def _dub_goto_next_bookmark(self) -> None:
        bookmarked = [sid for sid, v in getattr(self, "_dub_bookmarks", {}).items() if v]
        if not bookmarked:
            return
        target = bookmarked[0]
        card = getattr(self, "_dub_cards", {}).get(target)
        if not card:
            return
        parent = card.parent()
        while parent:
            from PyQt6.QtWidgets import QScrollArea
            if isinstance(parent, QScrollArea):
                parent.ensureWidgetVisible(card)
                break
            parent = parent.parent()

    def _dub_reload_custom_words(self) -> None:
        """Reload the custom word list from disk and rehighlight all editors."""
        _SpellHighlighter._custom_words = _SpellHighlighter._load_custom_words()
        editors = getattr(self, "_dub_editors", {})
        for sid, hl in getattr(self, "_dub_spell_highlighters", {}).items():
            if hl._checker is not None and _SpellHighlighter._custom_words:
                hl._checker.word_frequency.load_words(_SpellHighlighter._custom_words)
            # Block the editor's signals so rehighlight() cannot trigger
            # _on_text_changed and falsely mark every scene as dirty.
            ed = editors.get(sid)
            if ed:
                ed.blockSignals(True)
            try:
                hl.rehighlight()
            finally:
                if ed:
                    ed.blockSignals(False)
        count = len(_SpellHighlighter._custom_words)
        self._dub_status_label.setText(f"Custom word list reloaded — {count} word(s).")

    def _dub_show_editor_context_menu(self, editor: QPlainTextEdit, pos) -> None:
        """Show the standard editor menu with an Italian dictionary action."""
        cursor = editor.textCursor()
        if not cursor.hasSelection():
            cursor = editor.cursorForPosition(pos)
            cursor.select(QTextCursor.SelectionType.WordUnderCursor)
        word = cursor.selectedText().strip()

        menu = editor.createStandardContextMenu()
        menu.addSeparator()
        add_action = menu.addAction(f'Add "{word}" to Dictionary' if word else "Add to Dictionary")
        import re
        add_action.setEnabled(
            self._dub_spell_lang == "it"
            and bool(re.fullmatch(r"[A-Za-zÀ-ÖØ-öø-ÿ']+", word))
            and word.casefold() not in _SpellHighlighter._custom_words
        )
        chosen = menu.exec(editor.viewport().mapToGlobal(pos))
        if chosen == add_action:
            try:
                added = _SpellHighlighter.add_custom_word(word)
            except OSError as exc:
                QMessageBox.warning(self, "Dictionary", f"Could not update the dictionary:\n{exc}")
                return
            self._dub_reload_custom_words()
            if added:
                self._dub_status_label.setText(f'Added "{word}" to the custom dictionary.')

    def _dub_update_spell_btn_style(self) -> None:
        """Color the active IT/EN button; dim the inactive one."""
        active_ss   = ("QPushButton { background:#2A5298; color:#FFFFFF; border:1px solid #4A72B8; "
                       "border-radius:3px; font-size:14px; padding:0 6px; }"
                       "QPushButton:hover { background:#3A63A8; }")
        inactive_ss = ("QPushButton { background:#2A2830; color:#8E8B90; border:1px solid #3A3840; "
                       "border-radius:3px; font-size:14px; padding:0 6px; }"
                       "QPushButton:hover { background:#3A3640; }")
        for key, btn in getattr(self, "_dub_spell_btns", {}).items():
            btn.setStyleSheet(active_ss if key == self._dub_spell_lang else inactive_ss)

    def _dub_set_spell_lang(self, lang: str) -> None:
        self._dub_spell_lang = lang
        self._dub_update_spell_btn_style()
        editors = getattr(self, "_dub_editors", {})
        hls = getattr(self, "_dub_spell_highlighters", {})
        # Update existing or create new highlighters (spell check always on)
        for sid, ed in editors.items():
            ed.blockSignals(True)
            if sid in hls:
                hls[sid].set_language(lang)
            else:
                hls[sid] = _SpellHighlighter(ed.document(), language=lang)
            ed.blockSignals(False)

    def _dub_play_from_current(self) -> None:
        """Play all dubbed audio files sequentially, starting from the focused scene."""
        project = self.project_path_input.text().strip()
        if not project:
            return
        audio_dir = os.path.join(project, "output", "audio")
        editors = getattr(self, "_dub_editors", {})
        if not editors:
            return

        all_sids = sorted(editors.keys())
        start_sid = getattr(self, "_dub_selected_sid", None) or all_sids[0]
        # Collect existing audio files from start_sid onward
        queue = [
            os.path.join(audio_dir, f"scene_{sid:03d}.mp3")
            for sid in all_sids
            if sid >= start_sid and os.path.exists(os.path.join(audio_dir, f"scene_{sid:03d}.mp3"))
        ]
        if not queue:
            self._dub_status_label.setText("No audio files found from this scene onward.")
            return

        self._dub_play_queue = queue
        self._dub_play_index = 0
        self._dub_play_btn.setEnabled(True)
        self._dub_play_btn.setText("⏹ Stop")
        self._dub_play_btn.clicked.disconnect()
        self._dub_play_btn.clicked.connect(self._dub_stop_playback)
        self._dub_advance_playback()

    def _dub_advance_playback(self) -> None:
        queue = getattr(self, "_dub_play_queue", [])
        idx   = getattr(self, "_dub_play_index", 0)
        if idx >= len(queue):
            self._dub_stop_playback()
            return
        from PyQt6.QtMultimedia import QMediaPlayer, QAudioOutput
        from PyQt6.QtCore import QUrl
        path = queue[idx]
        self._dub_play_index = idx + 1
        # Scroll the corresponding card into view
        try:
            fname = os.path.basename(path)          # scene_003.mp3
            sid = int(fname.split("_")[1].split(".")[0])
            card = self._dub_cards.get(sid)
            self._dub_select_scene(sid)
            if card and hasattr(self, "_dub_scroll_area"):
                self._dub_scroll_area.ensureWidgetVisible(card, 0, 12)
            total = len(queue)
            self._dub_status_label.setText(
                f"Playing scene {sid}  ({idx + 1}/{total})"
            )
        except Exception:
            pass
        if not hasattr(self, "_dub_full_player") or self._dub_full_player is None:
            self._dub_full_player = QMediaPlayer(self)
            self._dub_full_ao = QAudioOutput(self)
            self._dub_full_player.setAudioOutput(self._dub_full_ao)
            self._dub_full_ao.setVolume(1.0)
            self._dub_full_player.playbackStateChanged.connect(self._dub_on_playback_state)
        self._dub_full_player.setSource(QUrl.fromLocalFile(os.path.abspath(path)))
        self._dub_full_player.play()

    def _dub_on_playback_state(self, state) -> None:
        from PyQt6.QtMultimedia import QMediaPlayer
        if state == QMediaPlayer.PlaybackState.StoppedState:
            self._dub_advance_playback()

    def _dub_stop_playback(self) -> None:
        if hasattr(self, "_dub_full_player") and self._dub_full_player:
            # Disconnect BEFORE stop() — stop() emits playbackStateChanged(Stopped)
            # which would otherwise trigger _dub_advance_playback and start the next clip.
            try:
                self._dub_full_player.playbackStateChanged.disconnect()
            except Exception:
                pass
            self._dub_full_player.stop()
            self._dub_full_player = None
        self._dub_play_queue = []
        self._dub_play_btn.setEnabled(True)
        self._dub_play_btn.setText("▶ Play")
        try:
            self._dub_play_btn.clicked.disconnect()
        except Exception:
            pass
        self._dub_play_btn.clicked.connect(self._dub_play_from_current)
        self._dub_status_label.setText("Playback stopped.")

    def _dub_dubbing_status(self) -> str:
        """Compute overall dubbing status for the Dub All button.
        'complete'  — every scene has audio and text is unchanged since last dub
        'stale'     — every scene has audio but at least one text was edited (orange)
        'all_stale' — at least one scene has no audio at all (red)
        'none'      — no scenes loaded
        """
        if not hasattr(self, "_dub_editors") or not self._dub_editors:
            return "none"
        total = len(self._dub_editors)
        has_audio = sum(1 for sid in self._dub_editors if os.path.exists(self._dub_audio_path(sid)))
        if has_audio < total:
            return "all_stale"   # red — missing audio
        # All scenes have audio; check if any text was edited after last dub
        any_dirty = any(
            self._dub_dirty.get(sid, False)
            for sid in self._dub_editors
        )
        return "stale" if any_dirty else "complete"

    def _dub_refresh_status(self) -> None:
        """Refresh dub-all button and save button after programmatic text changes."""
        self._dub_update_dub_btn()
        self._dub_update_save_btn()

    def _dub_update_dub_btn(self) -> None:
        if not hasattr(self, "_dub_all_btn"):
            return
        status = self._dub_dubbing_status()
        bg, hv = self._DUB_BTN_COLORS.get(status, ("#c0392b", "#a93226"))
        self._dub_all_btn.setEnabled(status != "none")
        self._dub_all_btn.setStyleSheet(self._BTN_SS.format(bg=bg, hv=hv))
        if hasattr(self, "_dub_redub_all_btn"):
            self._dub_redub_all_btn.setEnabled(status != "none")

    def _dub_update_save_btn(self) -> None:
        if not hasattr(self, "_dub_save_btn"):
            return
        if not hasattr(self, "_dub_editors") or not self._dub_editors:
            bg, hv, enabled = "#555555", "#444444", False
        elif getattr(self, "_dub_has_unsaved", True):
            bg, hv, enabled = "#c0392b", "#a93226", True   # red — unsaved
        else:
            bg, hv, enabled = "#27ae60", "#1e8449", True   # green — saved
        self._dub_save_btn.setEnabled(enabled)
        self._dub_save_btn.setStyleSheet(self._BTN_SS.format(bg=bg, hv=hv))

    # ── Per-segment preview ───────────────────────────────────────────────────

    def _on_italian_progress(self, message: str) -> None:
        if hasattr(self, "_dub_status_label"):
            self._dub_status_label.setText(message)
        if not hasattr(self, "_dub_progress") or not message.startswith("Spoke scene"):
            return
        try:
            index, total = message.rsplit("(", 1)[1].rstrip(")").split("/")
            self._dub_progress.setValue(int(int(index) / max(int(total), 1) * 100))
        except (ValueError, IndexError):
            return

    def _start_voxcpm_job(
        self,
        scenes: list,
        output_dir: str,
        timings_path: str,
        replace: bool,
        on_success,
        on_failure,
        on_progress=None,
    ) -> bool:
        """Speak Italian in the voice process. This window does not load the model."""
        from narration.voxcpm_voice import VoiceCancelled, VoiceRun, synthesize_scenes, validate_request

        thread = getattr(self, "_vox_thread", None)
        if thread is not None and thread.isRunning():
            on_failure("The Italian voice is already speaking.")
            return False
        try:
            validate_request()
        except Exception as exc:
            on_failure(str(exc))
            return False
        if not self.controller.reserve_gpu("clone-voice"):
            owner = self.controller.gpu_owner() or "a pipeline run"
            on_failure(
                f"The 4080 SUPER is busy ({owner}). "
                "The Italian voice does not run on the 3090."
            )
            return False

        rate = f"{self.tts_rate_input.value():+d}%"
        voice_run = VoiceRun()
        self._vox_run = voice_run

        class _Worker(QObject):
            progress = pyqtSignal(str)
            finished = pyqtSignal(bool, str)

            def __init__(self, scenes, output_dir, timings_path, rate, replace, voice_run):
                super().__init__()
                self._scenes = scenes
                self._output_dir = output_dir
                self._timings_path = timings_path
                self._rate = rate
                self._replace = replace
                self._voice_run = voice_run

            def run(self):
                try:
                    synthesize_scenes(
                        self._scenes,
                        output_dir=self._output_dir,
                        timings_path=self._timings_path,
                        rate=self._rate,
                        replace_existing=self._replace,
                        on_progress=self.progress.emit,
                        voice_run=self._voice_run,
                    )
                    self.finished.emit(True, "")
                except VoiceCancelled as exc:
                    self.finished.emit(False, str(exc))
                except Exception as exc:
                    self.finished.emit(False, str(exc))

        worker = _Worker(scenes, output_dir, timings_path, rate, replace, voice_run)
        thread = QThread(self)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)
        if on_progress is not None:
            worker.progress.connect(on_progress)

        def _done(ok: bool, message: str) -> None:
            from narration.voxcpm_voice import italian_voice_running
            if not italian_voice_running():
                self.controller.release_gpu("clone-voice")
            if ok:
                on_success()
            else:
                on_failure(message)
            thread.quit()

        def _clear() -> None:
            if getattr(self, "_vox_thread", None) is thread:
                self._vox_thread = None
                self._vox_worker = None
                self._vox_run = None

        worker.finished.connect(_done)
        thread.finished.connect(_clear)
        self._vox_thread = thread
        self._vox_worker = worker
        try:
            thread.start()
        except Exception as exc:
            from narration.voxcpm_voice import italian_voice_running
            if not italian_voice_running():
                self.controller.release_gpu("clone-voice")
            self._vox_thread = None
            self._vox_worker = None
            self._vox_run = None
            on_failure(str(exc))
            return False
        return True

    def _speak_italian_scenes(self, scene_ids, replace: bool, play_sid=None) -> None:
        """Dubbing tab: one worker load for every pending Italian scene."""
        if not scene_ids or not getattr(self, "_dub_editors", None):
            self._dub_status_label.setText("Nothing to speak.")
            return
        project = self.project_path_input.text().strip()
        if not project:
            QMessageBox.warning(self, "Italian voice", "Open a project first.")
            return
        self._dub_save()
        scenes = []
        for sid in scene_ids:
            editor = self._dub_editors.get(sid)
            if editor is None:
                continue
            text = editor.toPlainText().strip()
            if text:
                scenes.append({"id": int(sid), "text": text})
        if not scenes:
            self._dub_status_label.setText("Nothing to speak.")
            return
        audio_dir = os.path.join(project, "output", "audio")
        os.makedirs(audio_dir, exist_ok=True)
        ids = [scene["id"] for scene in scenes]
        for sid in ids:
            button = self._dub_preview_btns.get(sid)
            if button:
                button.setEnabled(False)
                button.setText("…")
        if len(ids) > 1 and hasattr(self, "_dub_progress"):
            self._dub_progress.setVisible(True)
            self._dub_progress.setValue(0)
            self._dub_all_btn.setEnabled(False)
            self._dub_redub_all_btn.setEnabled(False)
        rate_pct = self.tts_rate_input.value()

        def _restore_buttons() -> None:
            for sid in ids:
                button = self._dub_preview_btns.get(sid)
                if button:
                    button.setEnabled(True)
                    self._dub_apply_card_state(sid)
            if hasattr(self, "_dub_progress"):
                self._dub_progress.setVisible(False)
            self._dub_update_dub_btn()

        def _ok() -> None:
            for sid in ids:
                self._dub_dirty[sid] = False
                self._dub_rates[sid] = rate_pct
                self._dub_update_segment_badges(sid)
            _restore_buttons()
            self._dub_update_total_duration()
            self._dub_save()
            self._dub_generate_timings()
            self._dub_status_label.setText(f"Italian voice finished — {len(ids)} scene(s).")
            if play_sid is None:
                return
            audio_path = self._dub_audio_path(play_sid)
            from PyQt6.QtMultimedia import QMediaPlayer, QAudioOutput
            from PyQt6.QtCore import QUrl
            self._seg_player = QMediaPlayer(self)
            audio_out = QAudioOutput(self)
            self._seg_player.setAudioOutput(audio_out)
            self._seg_audio_out = audio_out
            audio_out.setVolume(1.0)
            self._seg_player.setSource(QUrl.fromLocalFile(os.path.abspath(audio_path)))
            self._seg_player.play()

        def _bad(message: str) -> None:
            _restore_buttons()
            if "cancel" in message.lower():
                self._dub_status_label.setText("Italian voice cancelled.")
                return
            self._dub_status_label.setText("Italian voice failed.")
            QMessageBox.warning(self, "Italian voice", message)

        from narration.voxcpm_voice import italian_voice_running
        self._dub_status_label.setText(
            "Speaking…" if italian_voice_running()
            else "Loading the Italian voice on the 4080 SUPER…"
        )
        self._start_voxcpm_job(
            scenes,
            audio_dir,
            os.path.join(audio_dir, "timings.yaml"),
            replace,
            _ok,
            _bad,
            on_progress=self._on_italian_progress,
        )

    def _dub_preview_segment(self, sid: int, auto_next: int = None, silent: bool = False) -> None:
        """Synthesise and play a single segment, save its audio file."""
        self._dub_save()
        ed = self._dub_editors.get(sid)
        if not ed:
            return
        text = ed.toPlainText().strip()
        if not text:
            return
        from narration.voxcpm_voice import is_voxcpm_voice
        if is_voxcpm_voice(self._tts_voice_setting()):
            self._speak_italian_scenes([sid], replace=True, play_sid=None if silent else sid)
            return
        from narration.tts_engine import apply_tts_fixups
        text = apply_tts_fixups(
            text, os.path.join(self.controller.config_dir, "tts_fixups.yaml")
        )

        btn = self._dub_preview_btns.get(sid)
        if btn:
            btn.setEnabled(False)
            btn.setText("…")

        audio_path = self._dub_audio_path(sid)
        os.makedirs(os.path.dirname(audio_path), exist_ok=True)

        voice  = self._tts_voice_setting()
        rate_pct_value = self.tts_rate_input.value()
        rate   = f"{rate_pct_value:+d}%"
        pitch  = f"{self.tts_pitch_input.value():+d}Hz"
        volume = f"{self.tts_volume_input.value():+d}%"

        class _Worker(QObject):
            done  = pyqtSignal(int)
            error = pyqtSignal(int, str)

            def __init__(self, sid, text, voice, rate, pitch, volume, path):
                super().__init__()
                self._sid    = sid
                self._text   = text
                self._voice  = voice
                self._rate   = rate
                self._pitch  = pitch
                self._volume = volume
                self._path   = path

            def run(self):
                try:
                    import sys, subprocess, tempfile as _tf, os as _os
                    kw = ""
                    if self._rate.lstrip('+').rstrip('%') != '0':
                        kw += f"    kwargs['rate'] = {self._rate!r}\n"
                    if self._pitch.lstrip('+').rstrip('Hz') != '0':
                        kw += f"    kwargs['pitch'] = {self._pitch!r}\n"
                    if self._volume.lstrip('+').rstrip('%') != '0':
                        kw += f"    kwargs['volume'] = {self._volume!r}\n"
                    script = (
                        "# -*- coding: utf-8 -*-\nimport asyncio, edge_tts\n"
                        "async def _go():\n    kwargs = {}\n" + kw +
                        f"    c = edge_tts.Communicate({self._text!r}, {self._voice!r}, **kwargs)\n"
                        f"    await c.save({self._path!r})\nasyncio.run(_go())\n"
                    )
                    sf = _tf.NamedTemporaryFile(mode='w', suffix='.py', delete=False, encoding='utf-8')
                    sf.write(script); sf.close()
                    try:
                        r = subprocess.run([sys.executable, sf.name],
                                           capture_output=True, text=True, timeout=60)
                    finally:
                        _os.unlink(sf.name)
                    if r.returncode != 0:
                        raise RuntimeError(r.stderr.strip() or "Synthesis failed")
                    self.done.emit(self._sid)
                except Exception as exc:
                    self.error.emit(self._sid, str(exc))

        thread = QThread(self)
        worker = _Worker(sid, text, voice, rate, pitch, volume, audio_path)
        worker.moveToThread(thread)
        thread.started.connect(worker.run)

        def _on_done(s):
            self._dub_dirty[s] = False
            self._dub_rates[s] = rate_pct_value
            self._dub_apply_card_state(s)
            self._dub_update_dub_btn()
            self._dub_update_total_duration()
            self._dub_update_segment_badges(s)
            self._dub_save()
            b = self._dub_preview_btns.get(s)
            if b:
                b.setEnabled(True)
            if not silent:
                from PyQt6.QtMultimedia import QMediaPlayer, QAudioOutput
                from PyQt6.QtCore import QUrl
                self._seg_player = QMediaPlayer(self)
                ao = QAudioOutput(self); self._seg_player.setAudioOutput(ao)
                self._seg_audio_out = ao; ao.setVolume(1.0)
                self._seg_player.setSource(QUrl.fromLocalFile(os.path.abspath(audio_path)))
                self._seg_player.play()
            if auto_next is not None:
                self._dub_all_next(auto_next)
            thread.quit()

        def _on_error(s, msg):
            b = self._dub_preview_btns.get(s)
            if b:
                b.setEnabled(True)
                self._dub_apply_card_state(s)
            if auto_next is not None:
                self._dub_all_next(auto_next)   # continue even on error
            else:
                QMessageBox.warning(self, f"Scene {s} synthesis failed", msg)
            thread.quit()

        worker.done.connect(_on_done)
        worker.error.connect(_on_error)
        if not hasattr(self, "_dub_seg_threads"):
            self._dub_seg_threads = []
        self._dub_seg_threads.append((thread, worker))
        thread.start()

    def _populate_tts_voice_combo(self, combo: QComboBox) -> None:
        """Italian clone first, then Edge TTS voices grouped by locale."""
        from narration.tts_engine import narration_voice_choices, voice_locale

        combo.blockSignals(True)
        combo.clear()
        last_locale = None
        for label, short_name, _gender in narration_voice_choices():
            locale = voice_locale(short_name)
            if last_locale is not None and locale != last_locale:
                combo.insertSeparator(combo.count())
            combo.addItem(label, short_name)
            last_locale = locale
        combo.blockSignals(False)

    def _tts_voice_combos(self):
        return [
            combo
            for combo in (
                getattr(self, "tts_voice_input", None),
                getattr(self, "_dub_voice_input", None),
            )
            if combo is not None
        ]

    def _tts_voice_setting(self) -> str:
        from narration.voxcpm_voice import VOICE_ID
        for combo in self._tts_voice_combos():
            data = combo.currentData()
            if data:
                return str(data)
        return VOICE_ID

    def _sync_voice_controls(self) -> None:
        """Pitch and volume belong to Edge. The clone keeps the speed control."""
        from narration.voxcpm_voice import is_voxcpm_voice
        clone = is_voxcpm_voice(self._tts_voice_setting())
        if hasattr(self, "tts_pitch_input"):
            self.tts_pitch_input.setEnabled(not clone)
        if hasattr(self, "tts_volume_input"):
            self.tts_volume_input.setEnabled(not clone)
        if hasattr(self, "tts_rate_input"):
            self.tts_rate_input.setToolTip(
                "Speaking speed for the Italian clone, applied after it renders."
                if clone else
                "Speaking rate offset (+10 = 10% faster, -10 = 10% slower)"
            )

    def _set_tts_voice_combos(self, voice: str, origin=None) -> None:
        for combo in self._tts_voice_combos():
            if combo is origin:
                continue
            idx = combo.findData(voice)
            if idx >= 0 and combo.currentIndex() != idx:
                combo.blockSignals(True)
                combo.setCurrentIndex(idx)
                combo.blockSignals(False)

    def _on_tts_voice_changed(self) -> None:
        """Keep Settings and Dubbing pickers in sync; mark dubbed audio stale."""
        sender = self.sender()
        voice = None
        if sender is not None and hasattr(sender, "currentData"):
            data = sender.currentData()
            if data:
                voice = str(data)
        if not voice:
            voice = self._tts_voice_setting()
        self._set_tts_voice_combos(voice, origin=sender)
        from narration.voxcpm_voice import is_voxcpm_voice, shutdown_italian_voice
        if not is_voxcpm_voice(voice):
            run = getattr(self, "_vox_run", None)
            if run is not None:
                run.stop()
            shutdown_italian_voice()
            if hasattr(self, "controller"):
                self.controller.release_gpu("clone-voice")
        if hasattr(self, "controller") and getattr(self.controller, "config", None) is not None:
            self.controller.config["tts_voice"] = voice
        self._sync_voice_controls()
        if not hasattr(self, "_dub_editors") or not self._dub_editors:
            return
        changed = False
        for sid in self._dub_editors:
            if os.path.exists(self._dub_audio_path(sid)):
                self._dub_dirty[sid] = True
                self._dub_apply_card_state(sid)
                changed = True
        if changed:
            self._dub_has_unsaved = True
            self._dub_update_dub_btn()
            self._dub_update_save_btn()
            self._dub_status_label.setText("Voice changed — re-dub segments to update audio.")

    # ── Dub All ───────────────────────────────────────────────────────────────

    def _dub_all(self, force: bool = False) -> None:
        if not hasattr(self, "_dub_editors") or not self._dub_editors:
            QMessageBox.warning(self, "No segments", "Load scenes first.")
            return
        if force:
            # Redub every segment regardless of dirty/existing-audio state
            # (e.g. after changing speed, pitch or voice for the whole project).
            ids = sorted(self._dub_editors.keys())
        else:
            # Only queue segments that have no audio yet or whose text has changed
            ids = sorted(
                sid for sid in self._dub_editors
                if not os.path.exists(self._dub_audio_path(sid))
                or self._dub_dirty.get(sid, False)
            )
        if not ids:
            self._dub_status_label.setText("All segments already dubbed and up to date.")
            return
        from narration.voxcpm_voice import is_voxcpm_voice
        if is_voxcpm_voice(self._tts_voice_setting()):
            self._speak_italian_scenes(ids, replace=force, play_sid=None)
            return
        self._dub_all_queue = ids
        self._dub_all_total = len(ids)
        # Track progress relative to ALL segments so the bar shows meaningful
        # movement even when only a few segments remain.
        self._dub_all_grand_total = len(self._dub_editors)
        self._dub_all_already_done = self._dub_all_grand_total - self._dub_all_total
        self._dub_all_btn.setEnabled(False)
        self._dub_redub_all_btn.setEnabled(False)
        self._dub_progress.setVisible(True)
        start_pct = int(self._dub_all_already_done / self._dub_all_grand_total * 100)
        self._dub_progress.setValue(start_pct)
        from PyQt6.QtWidgets import QApplication
        QApplication.processEvents()
        self._dub_all_next(-1)

    def _dub_all_next(self, last_done_index: int) -> None:
        done = last_done_index + 1
        total = self._dub_all_total
        grand_total = getattr(self, "_dub_all_grand_total", total)
        already_done = getattr(self, "_dub_all_already_done", 0)
        if done >= total:
            self._dub_all_btn.setEnabled(True)
            self._dub_redub_all_btn.setEnabled(True)
            self._dub_progress.setVisible(False)
            self._dub_generate_timings()
            self._dub_save()
            self._dub_update_dub_btn()
            self._dub_status_label.setText(f"Dub All complete — {total} segment(s) synthesised.")
            return
        pct = int((already_done + done) / grand_total * 100)
        self._dub_progress.setValue(pct)
        sid = self._dub_all_queue[done]
        self._dub_preview_segment(sid, auto_next=done, silent=True)

    # ── Save ──────────────────────────────────────────────────────────────────

    def _dub_generate_timings(self) -> None:
        """Measure duration of each dubbed MP3 and write timings.yaml."""
        project = self.project_path_input.text().strip()
        if not project:
            return
        audio_dir = os.path.join(project, "output", "audio")
        timings_path = os.path.join(audio_dir, "timings.yaml")
        timings: dict = {}
        for sid in sorted(self._dub_editors.keys() if hasattr(self, "_dub_editors") else []):
            mp3 = os.path.join(audio_dir, f"scene_{sid:03d}.mp3")
            if not os.path.exists(mp3):
                continue
            try:
                from mutagen.mp3 import MP3
                timings[sid] = MP3(mp3).info.length
            except Exception:
                try:
                    from moviepy import AudioFileClip
                    c = AudioFileClip(mp3); dur = c.duration; c.close()
                    timings[sid] = dur
                except Exception:
                    pass
        if timings:
            import yaml as _yaml
            os.makedirs(audio_dir, exist_ok=True)
            Path(timings_path).write_text(
                _yaml.dump(timings, sort_keys=True), encoding="utf-8"
            )
            self._append_log(f"timings.yaml written: {len(timings)} scene(s).")

    def _dub_save(self) -> None:
        path = self._dub_yaml_path()
        if not path:
            QMessageBox.warning(self, "No project", "Load a project first.")
            return
        if not hasattr(self, "_dub_editors") or not self._dub_editors:
            QMessageBox.warning(self, "Nothing to save", "Load scenes first.")
            return
        scenes_path = self._dub_scenes_yaml_path()
        originals: dict = {}
        if scenes_path and os.path.exists(scenes_path):
            import yaml as _yaml
            scenes = (_yaml.safe_load(Path(scenes_path).read_text(encoding="utf-8")) or {}).get("scenes", [])
            originals = {int(s["id"]): s.get("text", "") for s in scenes}
        rates = getattr(self, "_dub_rates", {})
        data = {
            sid: {
                "original": originals.get(sid, ""),
                "dubbed": ed.toPlainText(),
                **({"rate_pct": rates[sid]} if sid in rates else {}),
            }
            for sid, ed in self._dub_editors.items()
        }
        try:
            import yaml as _yaml
            os.makedirs(os.path.dirname(path), exist_ok=True)
            Path(path).write_text(
                _yaml.dump(data, allow_unicode=True, sort_keys=True, default_flow_style=False),
                encoding="utf-8",
            )
            self._dub_status_label.setText(f"Saved {len(data)} scene(s) — {path}")
            self._dub_has_unsaved = False
            self._dub_mark_saved()
        except Exception as exc:
            QMessageBox.critical(self, "Save failed", str(exc))

    def _dub_refresh(self) -> None:
        dub_path = self._dub_yaml_path()
        scenes_path = self._dub_scenes_yaml_path()
        if not scenes_path or not os.path.exists(scenes_path):
            self._dub_update_save_btn()
            self._dub_update_dub_btn()
            return
        import yaml as _yaml
        scenes = (_yaml.safe_load(Path(scenes_path).read_text(encoding="utf-8")) or {}).get("scenes", [])
        existing: dict = {}
        if dub_path and os.path.exists(dub_path):
            existing = _yaml.safe_load(Path(dub_path).read_text(encoding="utf-8")) or {}
        self._dub_populate(scenes, existing, from_disk=True)

    def _build_script_tab(self) -> QWidget:
        page = QWidget()
        root = QVBoxLayout(page)
        root.setSpacing(6)

        header_row = QHBoxLayout()
        self._script_path_label = QLabel("No project loaded")
        self._script_path_label.setStyleSheet("color:#8E8B90; font-size:13px;")
        header_row.addWidget(self._script_path_label, 1)

        header_row.addWidget(QLabel("Text size:"))
        self._script_font_size = 17
        self._script_font_size_slider = QSlider(Qt.Orientation.Horizontal)
        self._script_font_size_slider.setMinimum(8)
        self._script_font_size_slider.setMaximum(36)
        self._script_font_size_slider.setValue(self._script_font_size)
        self._script_font_size_slider.setFixedWidth(120)
        self._script_font_size_slider.setToolTip("Adjust script text size")
        self._script_font_size_slider.valueChanged.connect(self._on_script_font_size_changed)
        header_row.addWidget(self._script_font_size_slider)
        self._script_font_size_label = QLabel(f"{self._script_font_size}px")
        self._script_font_size_label.setStyleSheet("color:#8E8B90; font-size:13px;")
        self._script_font_size_label.setFixedWidth(44)
        header_row.addWidget(self._script_font_size_label)
        root.addLayout(header_row)

        self._script_editor = QPlainTextEdit()
        self._script_editor.setPlaceholderText("Open or create a project to edit the narration script.")
        self._script_editor.textChanged.connect(self._on_script_text_changed)
        root.addWidget(self._script_editor, 1)
        self._apply_script_font_size(self._script_font_size)

        btn_row = QHBoxLayout()
        self._btn_save_script = QPushButton("Save Script")
        self._btn_save_script.clicked.connect(self._save_script)
        btn_reload_script = QPushButton("Reload from Disk")
        btn_reload_script.clicked.connect(self._reload_script)
        self._btn_sync_script = QPushButton("⟳ Sync to Dubbing")
        self._btn_sync_script.setToolTip(
            "Save script → re-split scenes → generate missing prompts (Ollama) → refresh Dubbing tab.\n"
            "Images are NOT generated — run Preview Images (stage 5) to check prompts first."
        )
        self._btn_sync_script.clicked.connect(self._sync_script_to_pipeline)
        btn_row.addStretch(1)
        btn_row.addWidget(btn_reload_script)
        btn_row.addWidget(self._btn_save_script)
        btn_row.addWidget(self._btn_sync_script)
        root.addLayout(btn_row)

        self._script_dirty = False
        self._script_set_saved_style()
        return page

    def _apply_script_font_size(self, size: int) -> None:
        self._script_editor.setStyleSheet(
            f"QPlainTextEdit {{ font-family: 'Segoe UI', sans-serif; font-size: {size}px; line-height: 1.5; }}"
        )

    def _on_script_font_size_changed(self, size: int) -> None:
        self._script_font_size = size
        self._script_font_size_label.setText(f"{size}px")
        self._apply_script_font_size(size)

    def _script_set_saved_style(self) -> None:
        self._btn_save_script.setStyleSheet(
            "QPushButton { background:#1e4620; color:#4CAF50; font-weight:bold; "
            "border:1px solid #4CAF50; border-radius:4px; padding:4px 14px; }"
            "QPushButton:hover { background:#27ae60; color:white; }"
        )
        self._btn_save_script.setText("Save Script")

    def _script_set_dirty_style(self) -> None:
        self._btn_save_script.setStyleSheet(
            "QPushButton { background:#4a1010; color:#e74c3c; font-weight:bold; "
            "border:1px solid #e74c3c; border-radius:4px; padding:4px 14px; }"
            "QPushButton:hover { background:#c0392b; color:white; }"
        )
        self._btn_save_script.setText("Save Script ●")

    def _on_script_text_changed(self) -> None:
        if not self._script_dirty:
            self._script_dirty = True
            self._script_set_dirty_style()

    def _script_file_path(self) -> str:
        project = self.project_path_input.text().strip()
        if not project:
            return ""
        return os.path.join(project, "input", "narration.txt")

    def _reload_script(self) -> None:
        path = self._script_file_path()
        if not path:
            return
        if os.path.exists(path):
            # Block textChanged so reload doesn't trigger dirty flag
            self._script_editor.blockSignals(True)
            self._script_editor.setPlainText(Path(path).read_text(encoding="utf-8"))
            self._script_editor.blockSignals(False)
            self._script_path_label.setText(path)
        else:
            self._script_editor.blockSignals(True)
            self._script_editor.clear()
            self._script_editor.blockSignals(False)
            self._script_path_label.setText(f"{path}  (not found)")
        self._script_dirty = False
        self._script_set_saved_style()

    def _save_script(self) -> None:
        path = self._script_file_path()
        if not path:
            QMessageBox.warning(self, "No project", "Load a project before saving the script.")
            return
        try:
            os.makedirs(os.path.dirname(path), exist_ok=True)
            Path(path).write_text(self._script_editor.toPlainText(), encoding="utf-8")
            self._script_path_label.setText(f"Saved: {path}")
            self._script_dirty = False
            self._script_set_saved_style()
        except Exception as exc:
            QMessageBox.critical(self, "Save failed", str(exc))

    def _sync_script_to_pipeline(self) -> None:
        """Save → split scenes → refresh Dubbing → run missing prompts+images."""
        # 1. Save first
        self._save_script()
        if self._script_dirty:
            return  # save failed

        # 2. Re-split scenes via pipeline (runs synchronously is not possible;
        #    run it as a pipeline stage so the user sees progress)
        reply = QMessageBox.question(
            self, "Sync to Dubbing",
            "This will:\n"
            "  1. Re-split scenes from the saved script\n"
            "  2. Generate missing prompts via Ollama\n"
            "  3. Refresh the Dubbing tab\n\n"
            "Existing scenes and prompts are preserved.\n"
            "Images are NOT generated — run Preview Images (stage 5) to check prompts.\n\n"
            "Continue?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return

        # Switch to Pipeline tab so the user can see progress
        for i in range(self.tabs.count()):
            if self.tabs.tabText(i) == "Pipeline":
                self.tabs.setCurrentIndex(i)
                break

        self._sync_pending = True
        self.controller.run_pipeline("prompts")  # narration → scenes → prompts only (no images)

    def _wire_signals(self) -> None:
        self.controller.project_changed.connect(self._on_project_changed)
        self.controller.recent_projects_changed.connect(self._refresh_recent_projects)
        self.controller.pipeline_started.connect(self._on_pipeline_started)
        self.controller.pipeline_progress.connect(self._on_pipeline_progress)
        self.controller.pipeline_log.connect(self._append_log)
        self.controller.pipeline_finished.connect(self._on_pipeline_finished)
        self.controller.settings_saved.connect(self._on_settings_saved)

    def _on_project_changed(self, path: str) -> None:
        # Only reload script from disk if the editor is empty or project actually changed
        current_project = self.project_path_input.text().strip()
        project_changed = os.path.abspath(path) != os.path.abspath(current_project) if current_project else True
        self.project_path_input.setText(path)
        if project_changed:
            self._reload_script()
        self._refresh_draft_grid()
        self._refresh_lightbox()
        self._dub_refresh()
        self._beats_refresh()
        self._prompts_refresh()

    def _refresh_recent_projects(self, projects) -> None:
        self.recent_projects_combo.blockSignals(True)
        self.recent_projects_combo.clear()
        self.recent_projects_combo.addItems(projects)
        self.recent_projects_combo.blockSignals(False)

    def _on_pipeline_started(self) -> None:
        for btn in getattr(self, "_stage_btns", {}).values():
            btn.setEnabled(False)
        self.btn_cancel_pipeline.setEnabled(True)
        self.pipeline_status_label.setText("Pipeline started")
        self.pipeline_progress.setValue(0)
        self._append_log("Pipeline started.")

    def _on_pipeline_progress(self, value: int, message: str) -> None:
        self.pipeline_progress.setValue(value)
        self.pipeline_status_label.setText(message)
        self._append_log(message)
        if getattr(self, "_beats_run_pending", False) and hasattr(self, "_beats_progress"):
            self._beats_progress.setVisible(True)
            self._beats_progress.setValue(value)
            self._beats_status_label.setText(message)

    def _append_log(self, message: str) -> None:
        self.log_output.appendPlainText(message)

    @staticmethod
    def _flush_cuda_background() -> None:
        """
        Runs on its own throwaway Python thread after a pipeline stage
        completes. Forces Python GC and, only if this process already imported
        torch (SVD clips), frees the CUDA allocator cache. Importing torch
        here would create a CUDA context in the Qt process and keep RAM high
        after Ken Burns / Comfy stages that never needed it.
        """
        import gc
        import sys
        gc.collect()
        try:
            from PyQt6.QtGui import QPixmapCache
            QPixmapCache.clear()
        except Exception:
            pass
        if "torch" not in sys.modules:
            return
        try:
            import torch
            if torch.cuda.is_available():
                torch.cuda.empty_cache()
                gc.collect()
        except Exception:
            pass

    def _on_pipeline_finished(self, success: bool, payload: str) -> None:
        for btn in getattr(self, "_stage_btns", {}).values():
            btn.setEnabled(True)
        self.btn_cancel_pipeline.setEnabled(False)

        # Flush any leftover CUDA work off the main thread so the GPU drops
        # back to idle without ever blocking the Qt event loop on the driver.
        import threading
        threading.Thread(target=self._flush_cuda_background, daemon=True).start()

        # Auto-refresh the preview grid whenever preview_images or final_images completes.
        preview_payload = bool(
            success and payload and os.path.isdir(payload)
            and os.path.basename(payload) in {
                DIR_PREVIEW_IMAGES, DIR_DRAFT, "draft", "draft_video", "images",
            }
        )
        if preview_payload:
            # Defer so we never rebuild the grid inside a nested event-loop
            # (e.g. while a zoom dialog is still open).
            QTimer.singleShot(0, self._refresh_draft_grid)

        # Auto-refresh the Lightbox tab when final_images completes, and when
        # Preview Images has copied v2 stills into lightbox/. Use the single
        # scene targeted by a Tweak Prompt / draft-zoom "Update Lightbox"
        # click (if any) so this doesn't force a full project rebuild — a full
        # rebuild here is what froze whichever dialog was still open on top of it.
        target_scene_id = getattr(self, "_pending_lightbox_scene_id", None)
        target_model_key = getattr(self, "_pending_lightbox_model_key", None)
        self._pending_lightbox_scene_id = None
        self._pending_lightbox_model_key = None
        if success and payload and os.path.isdir(payload) and (
            "lightbox" in os.path.basename(payload) or preview_payload
        ):
            QTimer.singleShot(0, lambda sid=target_scene_id: self._refresh_lightbox(only_scene_id=sid))

        # After a sync-triggered prompts run, refresh the Dubbing tab
        if success and hasattr(self, "_sync_pending") and self._sync_pending:
            self._sync_pending = False
            self._dub_refresh()

        beats_run = getattr(self, "_beats_run_pending", False)
        self._beats_run_pending = False
        if beats_run:
            self._beats_set_busy(False)

        if success:
            # Reuse the same single-scene target as the Lightbox refresh above so
            # this doesn't redundantly rebuild every prompt card in every model
            # tab right after the dialog-driven refresh already updated the one
            # card that changed — that redundant full rebuild was the remaining
            # freeze after "Update Lightbox" finished.
            QTimer.singleShot(
                0,
                lambda sid=target_scene_id, key=target_model_key:
                    self._prompts_refresh(only_scene_id=sid, only_model_key=key),
            )
            if beats_run or (payload and os.path.basename(payload) == "model_prompts.yaml"):
                QTimer.singleShot(0, self._beats_refresh)
            if payload and os.path.basename(payload) == "model_prompts.yaml":
                QTimer.singleShot(0, self._refresh_draft_grid)
                QTimer.singleShot(0, self._refresh_lightbox)

        if beats_run:
            if success:
                self._beats_status_label.setText("Visual beats updated. Review them before building prompts.")
            else:
                self._beats_status_label.setText(f"Beat extraction failed: {payload}")

        reload_viewer = getattr(self, "_lightbox_viewer_reload", None)
        if success and callable(reload_viewer):
            # Tweak Prompt may already have closed (disconnecting its own
            # finished handler). Reload the still-open Lightbox viewer here.
            QTimer.singleShot(0, reload_viewer)

        nested = (
            getattr(self, "_lightbox_dialog_depth", 0) > 0
            or getattr(self, "_prompt_dialog_depth", 0) > 0
            or getattr(self, "_draft_dialog_depth", 0) > 0
        )

        if success:
            self.pipeline_status_label.setText("Pipeline complete")
            self.pipeline_progress.setValue(100)
            self._append_log(f"Finished: {payload}")
            return

        if "canceled" in payload.lower():
            self.pipeline_status_label.setText("Pipeline canceled")
            self._append_log(payload)
            if not nested:
                QMessageBox.information(self, "Pipeline canceled", payload)
            return

        missing_models_prefix = "[missing-models]\n"
        if payload.startswith(missing_models_prefix):
            message = payload[len(missing_models_prefix):]
            self.pipeline_status_label.setText("Model setup required")
            self._append_log(f"Model setup required: {message}")
            if not nested:
                QMessageBox.warning(self, "Model files missing", message)
            return

        self.pipeline_status_label.setText("Pipeline failed")
        self._append_log(f"Error: {payload}")
        if not nested:
            QMessageBox.critical(self, "Pipeline failed", payload)

    def _on_settings_saved(self, path: str) -> None:
        self._dub_update_image_badges()
        self._lightbox_update_image_badges()
        QMessageBox.information(self, "Settings saved", f"Settings saved to:\n{path}")

    def _load_settings_to_form(self, settings: dict) -> None:
        if hasattr(self, "_visual_style_combo"):
            style_key = str(settings.get("visual_style", "cinematic"))
            index = self._visual_style_combo.findData(style_key)
            self._visual_style_combo.blockSignals(True)
            self._visual_style_combo.setCurrentIndex(index if index >= 0 else 0)
            self._visual_style_combo.blockSignals(False)
        self._apply_enabled_model_tabs()
        self.style_preset_input.setCurrentText(str(settings.get("style_preset", "cinematic")))
        self.aspect_ratio_input.setCurrentText(str(settings.get("aspect_ratio", "16:9")))
        self.seed_input.setValue(int(settings.get("seed", 42)))
        self.fps_input.setValue(int(settings.get("fps", 8)))
        self.scene_split_method_input.setCurrentText(str(settings.get("scene_split_method", "paragraph")))
        self.min_sentence_length_input.setValue(int(settings.get("min_sentence_length", 20)))
        self.sdxl_model_input.setText(str(settings.get("sdxl_base", "models/sd3")))
        self.flux_dev_model_input.setText(str(settings.get("flux_dev", "models/flux/FLUX.1-dev")))
        self.flux_schnell_model_input.setText(str(settings.get("flux_schnell", "models/flux/FLUX.1-schnell")))
        self.flux2_model_input.setText(str(settings.get("flux2", "models/flux/FLUX.2-klein-4B")))
        self.svd_model_input.setText(str(settings.get("svd", "models/svd")))
        self.clip_engine_input.setCurrentText(str(settings.get("clip_engine", "ken_burns")))
        self.ken_burns_motion_input.setCurrentText(str(settings.get("ken_burns_motion", "static")))
        self.schnell_steps_input.setValue(int(settings.get("schnell_steps", 4)))
        self.schnell_guidance_input.setValue(float(settings.get("schnell_guidance", 0.0)))
        self.dev_steps_input.setValue(int(settings.get("dev_steps", 20)))
        self.dev_guidance_input.setValue(float(settings.get("dev_guidance", 3.5)))
        self.flux2_steps_input.setValue(int(settings.get("flux2_steps", 4)))
        self.flux2_guidance_input.setValue(float(settings.get("flux2_guidance", 1.0)))
        w = int(settings.get("image_width", 1024))
        h = int(settings.get("image_height", 576))
        idx = self.image_resolution_input.findData((w, h))
        self.image_resolution_input.setCurrentIndex(idx if idx >= 0 else 0)
        self.num_frames_input.setValue(int(settings.get("num_frames", 14)))
        self.motion_bucket_id_input.setValue(int(settings.get("motion_bucket_id", 127)))
        self.audio_volume_input.setValue(float(settings.get("audio_volume", 1.0)))
        self.fade_in_input.setValue(float(settings.get("fade_in", 0.0)))
        self.fade_out_input.setValue(float(settings.get("fade_out", 0.0)))
        self.use_ollama_input.setChecked(bool(settings.get("use_ollama", False)))
        self.ollama_model_input.setText(str(settings.get("ollama_model", "qwen3:8b")))
        self.ollama_host_input.setText(str(settings.get("ollama_host", "http://localhost:11434")))

        # TTS
        from narration.voxcpm_voice import VOICE_ID
        tts_voice = str(settings.get("tts_voice", VOICE_ID))
        for combo in self._tts_voice_combos():
            idx = combo.findData(tts_voice)
            if idx >= 0:
                combo.blockSignals(True)
                combo.setCurrentIndex(idx)
                combo.blockSignals(False)
        tts_rate = str(settings.get("tts_rate", "+0%")).replace("+", "").replace("%", "")
        self.tts_rate_input.setValue(int(tts_rate) if tts_rate.lstrip("-").isdigit() else 0)
        self._tts_rate_changed(self.tts_rate_input.value())
        tts_pitch = str(settings.get("tts_pitch", "+0Hz")).replace("+", "").replace("Hz", "")
        self.tts_pitch_input.setValue(int(tts_pitch) if tts_pitch.lstrip("-").isdigit() else 0)
        tts_volume = str(settings.get("tts_volume", "+0%")).replace("+", "").replace("%", "")
        self.tts_volume_input.setValue(int(tts_volume) if tts_volume.lstrip("-").isdigit() else 0)
        self._sync_voice_controls()

    def _collect_settings_from_form(self) -> dict:
        return {
            "style_preset": self.style_preset_input.currentText(),
            "visual_style": str(self._visual_style_combo.currentData() or "cinematic"),
            "aspect_ratio": self.aspect_ratio_input.currentText(),
            "seed": self.seed_input.value(),
            "fps": self.fps_input.value(),
            "scene_split_method": self.scene_split_method_input.currentText(),
            "min_sentence_length": self.min_sentence_length_input.value(),
            "sdxl_base": self.sdxl_model_input.text().strip(),
            "flux_dev": self.flux_dev_model_input.text().strip(),
            "flux_schnell": self.flux_schnell_model_input.text().strip(),
            "flux2": self.flux2_model_input.text().strip(),
            "svd": self.svd_model_input.text().strip(),
            "clip_engine": self.clip_engine_input.currentText(),
            "ken_burns_motion": self.ken_burns_motion_input.currentText(),
            "schnell_steps": self.schnell_steps_input.value(),
            "schnell_guidance": self.schnell_guidance_input.value(),
            "dev_steps": self.dev_steps_input.value(),
            "dev_guidance": self.dev_guidance_input.value(),
            "flux2_steps": self.flux2_steps_input.value(),
            "flux2_guidance": self.flux2_guidance_input.value(),
            "zimage_steps": int(self.controller.config.get("zimage_steps", 9)),
            "zimage_guidance": float(self.controller.config.get("zimage_guidance", 0.0)),
            "zimage_sampler": str(self.controller.config.get("zimage_sampler", "res_multistep")),
            "zimage_scheduler": str(self.controller.config.get("zimage_scheduler", "simple")),
            "zimage_shift": float(self.controller.config.get("zimage_shift", 3.0)),
            "hidream_steps": int(self.controller.config.get("hidream_steps", 28)),
            "hidream_guidance": (
                1.5
                if float(self.controller.config.get("hidream_guidance", 1.5)) in (1.0, 5.0)
                else float(self.controller.config.get("hidream_guidance", 1.5))
            ),
            "hidream_sampler": str(self.controller.config.get("hidream_sampler", "euler")),
            "hidream_scheduler": str(self.controller.config.get("hidream_scheduler", "normal")),
            "hidream_shift": float(self.controller.config.get("hidream_shift", 6.0)),
            "enabled_image_models": self._enabled_model_keys(),
            "guidance_scale": self.schnell_guidance_input.value(),  # compat
            "num_inference_steps": self.schnell_steps_input.value(),  # compat
            "image_model": "flux-schnell",  # always schnell for preview now
            "image_width":  self.image_resolution_input.currentData()[0],
            "image_height": self.image_resolution_input.currentData()[1],
            "num_frames": self.num_frames_input.value(),
            "motion_bucket_id": self.motion_bucket_id_input.value(),
            "audio_volume": self.audio_volume_input.value(),
            "fade_in": self.fade_in_input.value(),
            "fade_out": self.fade_out_input.value(),
            "use_ollama": self.use_ollama_input.isChecked(),
            "ollama_model": self.ollama_model_input.text().strip() or "qwen3:8b",
            "ollama_host": self.ollama_host_input.text().strip() or "http://localhost:11434",
            "tts_voice": self._tts_voice_setting(),
            "tts_rate": f"{self.tts_rate_input.value():+d}%",
            "tts_pitch": f"{self.tts_pitch_input.value():+d}Hz",
            "tts_volume": f"{self.tts_volume_input.value():+d}%",
            # pass-through: no dedicated UI widget, preserve current config value
            "output_width": int(self.controller.config.get("output_width", 1920)),
            "output_height": int(self.controller.config.get("output_height", 1080)),
        }

    def select_project(self):
        folder = QFileDialog.getExistingDirectory(self, "Select Project Folder")
        if folder:
            try:
                self.controller.set_project_path(folder)
            except OSError as exc:
                QMessageBox.critical(self, "Open project failed", str(exc))

    def open_project_file(self):
        manifest_path, _filter = QFileDialog.getOpenFileName(
            self,
            "Open VID Project",
            "",
            "VID Project (vid_project.yaml);;YAML Files (*.yaml *.yml)",
        )
        if not manifest_path:
            return

        try:
            with open(manifest_path, "r", encoding="utf-8") as handle:
                manifest = yaml.safe_load(handle) or {}
            if manifest.get("format") != "vid_project":
                raise ValueError("The selected file is not a VID project file.")
            self.controller.set_project_path(os.path.dirname(manifest_path))
        except (OSError, ValueError, yaml.YAMLError) as exc:
            QMessageBox.critical(self, "Open project failed", str(exc))

    def use_recent_project(self):
        selected = self.recent_projects_combo.currentText().strip()
        if selected:
            self.controller.set_project_path(selected)

    def create_project(self):
        parent = QFileDialog.getExistingDirectory(self, "Select Parent Folder")
        if not parent:
            return

        name, accepted = QInputDialog.getText(self, "Create Project", "Project name:")
        if not accepted or not name.strip():
            return

        try:
            created = self.controller.create_project(parent, name.strip())
            QMessageBox.information(self, "Project created", f"Created project:\n{created}")
        except Exception as exc:
            QMessageBox.critical(self, "Create project failed", str(exc))

    def _preview_italian_voice(self) -> None:
        import tempfile
        from narration.voxcpm_voice import PREVIEW_TEXT

        folder = tempfile.mkdtemp(prefix="vid-vox-preview-")
        audio_path = os.path.join(folder, "scene_001.mp3")
        self._tts_preview_btn.setEnabled(False)
        self._tts_preview_btn.setText("…")

        def _reset() -> None:
            self._tts_preview_btn.setEnabled(True)
            self._tts_preview_btn.setText("▶ Preview")

        def _ok() -> None:
            _reset()
            from PyQt6.QtMultimedia import QMediaPlayer, QAudioOutput
            from PyQt6.QtCore import QUrl
            self._tts_preview_player = QMediaPlayer(self)
            audio_out = QAudioOutput(self)
            self._tts_preview_player.setAudioOutput(audio_out)
            self._tts_preview_audio_out = audio_out
            audio_out.setVolume(1.0)
            self._tts_preview_player.setSource(QUrl.fromLocalFile(audio_path))
            self._tts_preview_player.play()

        def _bad(message: str) -> None:
            _reset()
            if "cancel" in message.lower():
                return
            QMessageBox.warning(self, "Italian voice", message)

        self._start_voxcpm_job(
            [{"id": 1, "text": PREVIEW_TEXT}],
            folder,
            os.path.join(folder, "timings.yaml"),
            True,
            _ok,
            _bad,
        )

    def _preview_tts_voice(self) -> None:
        from narration.tts_engine import preview_text_for_voice
        from narration.voxcpm_voice import is_voxcpm_voice

        voice  = self._tts_voice_setting()
        if is_voxcpm_voice(voice):
            self._preview_italian_voice()
            return
        sample = preview_text_for_voice(voice)
        rate   = f"{self.tts_rate_input.value():+d}%"
        pitch  = f"{self.tts_pitch_input.value():+d}Hz"
        volume = f"{self.tts_volume_input.value():+d}%"

        self._tts_preview_btn.setEnabled(False)
        self._tts_preview_btn.setText("…")

        import tempfile, asyncio

        tmp = tempfile.NamedTemporaryFile(suffix=".mp3", delete=False)
        tmp_path = tmp.name
        tmp.close()

        class _Worker(QObject):
            done  = pyqtSignal(str)
            error = pyqtSignal(str)

            def __init__(self, voice, rate, pitch, volume, path, sample):
                super().__init__()
                self._voice  = voice
                self._rate   = rate
                self._pitch  = pitch
                self._volume = volume
                self._path   = path
                self._sample = sample

            def run(self):
                try:
                    import sys, subprocess, tempfile as _tf, os as _os
                    kwargs_lines = ""
                    if self._rate.lstrip('+').rstrip('%') != '0':
                        kwargs_lines += f"    kwargs['rate'] = {self._rate!r}\n"
                    if self._pitch.lstrip('+').rstrip('Hz') != '0':
                        kwargs_lines += f"    kwargs['pitch'] = {self._pitch!r}\n"
                    if self._volume.lstrip('+').rstrip('%') != '0':
                        kwargs_lines += f"    kwargs['volume'] = {self._volume!r}\n"
                    script = (
                        "# -*- coding: utf-8 -*-\n"
                        "import asyncio, edge_tts\n"
                        "async def _go():\n"
                        "    kwargs = {}\n"
                        + kwargs_lines +
                        f"    c = edge_tts.Communicate({self._sample!r}, {self._voice!r}, **kwargs)\n"
                        f"    await c.save({self._path!r})\n"
                        "asyncio.run(_go())\n"
                    )
                    sf = _tf.NamedTemporaryFile(mode='w', suffix='.py', delete=False, encoding='utf-8')
                    sf.write(script)
                    sf.close()
                    try:
                        result = subprocess.run(
                            [sys.executable, sf.name],
                            capture_output=True, text=True, timeout=30,
                        )
                    finally:
                        _os.unlink(sf.name)
                    if result.returncode != 0:
                        raise RuntimeError(result.stderr.strip() or "Synthesis failed")
                    self.done.emit(self._path)
                except Exception as exc:
                    self.error.emit(str(exc))

        self._tts_preview_thread = QThread(self)
        self._tts_preview_worker = _Worker(voice, rate, pitch, volume, tmp_path, sample)
        self._tts_preview_worker.moveToThread(self._tts_preview_thread)
        self._tts_preview_thread.started.connect(self._tts_preview_worker.run)

        def _on_done(path):
            self._tts_preview_btn.setEnabled(True)
            self._tts_preview_btn.setText("▶ Preview")
            from PyQt6.QtMultimedia import QMediaPlayer, QAudioOutput
            from PyQt6.QtCore import QUrl
            self._tts_preview_player = QMediaPlayer(self)
            audio_out = QAudioOutput(self)
            self._tts_preview_player.setAudioOutput(audio_out)
            self._tts_preview_audio_out = audio_out
            audio_out.setVolume(1.0)
            self._tts_preview_player.setSource(QUrl.fromLocalFile(path))
            self._tts_preview_player.play()
            self._tts_preview_thread.quit()

        def _on_error(msg):
            self._tts_preview_btn.setEnabled(True)
            self._tts_preview_btn.setText("▶ Preview")
            QMessageBox.warning(self, "TTS Preview failed", msg)
            self._tts_preview_thread.quit()

        self._tts_preview_worker.done.connect(_on_done)
        self._tts_preview_worker.error.connect(_on_error)
        self._tts_preview_thread.start()

    def _on_mode_changed(self, index: int) -> None:
        if not hasattr(self, "sleepy_panel"):
            return
        if self.mode_tabs.tabText(index) == "Clone":
            titles = self.sleepy_panel.inner_tabs
            if titles.tabText(titles.currentIndex()) == "Dubbing":
                self.sleepy_panel._dubbing.warm_voice()
            return
        self.sleepy_panel.release_clone_voice()

    def _relaunch(self) -> None:
        if hasattr(self, "sleepy_panel"):
            self.sleepy_panel.shutdown()
        self.controller.cancel_pipeline()
        if os.environ.get("VID_COMFY_LAUNCHER") == "1":
            QCoreApplication.exit(75)
            return

        subprocess.Popen([sys.executable] + sys.argv, cwd=os.getcwd())
        QCoreApplication.quit()

    def closeEvent(self, event) -> None:
        voice_run = getattr(self, "_vox_run", None)
        if voice_run is not None:
            voice_run.stop()
        if hasattr(self, "sleepy_panel"):
            self.sleepy_panel.shutdown()
        self.controller.cancel_pipeline()
        super().closeEvent(event)

    def _clear_prompt_cache(self) -> None:
        project = self.project_path_input.text().strip()
        if not project:
            QMessageBox.warning(self, "No project", "Load a project first.")
            return
        path = os.path.join(project, "output", "prompts.yaml")
        if not os.path.exists(path):
            QMessageBox.information(self, "No cache", "No prompts.yaml found — nothing to clear.")
            return
        try:
            os.remove(path)
            self._draft_status_label.setText("Prompt cache cleared — next run will regenerate all prompts.")
        except Exception as exc:
            QMessageBox.critical(self, "Delete failed", str(exc))

    def run_stage(self, stage: str):
        path = self.project_path_input.text().strip()
        if path:
            self.controller.set_project_path(path)
        self.controller.run_pipeline(stage)

    def run_selected_stage(self):
        """Legacy — kept for any remaining references."""
        pass

    def _clear_preview_clips(self) -> None:
        project = self.project_path_input.text().strip()
        if not project:
            QMessageBox.warning(self, "No project", "Load a project first.")
            return
        clips_dir = ProjectLayout(project).draft_clips
        if not os.path.isdir(clips_dir):
            QMessageBox.information(self, "No clips", f"No {DIR_DRAFT_CLIPS} folder found.")
            return
        files = [f for f in os.listdir(clips_dir) if f.lower().endswith(".mp4")]
        if not files:
            QMessageBox.information(self, "No clips", f"{DIR_DRAFT_CLIPS} folder is already empty.")
            return
        reply = QMessageBox.question(
            self, "Clear Preview Clips",
            f"Delete {len(files)} preview clip(s)?",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        errors = []
        for f in files:
            try:
                os.remove(os.path.join(clips_dir, f))
            except Exception as exc:
                errors.append(str(exc))
        if errors:
            QMessageBox.warning(self, "Some files not deleted", "\n".join(errors))
        else:
            self._append_log(f"Cleared {len(files)} preview clip(s) from output/{DIR_DRAFT_CLIPS}/.")

    def _clear_lightbox(self) -> None:
        project = self.project_path_input.text().strip()
        if not project:
            QMessageBox.warning(self, "No project", "Load a project first.")
            return
        lightbox_dir = os.path.join(project, "output", "lightbox")
        selections_path = os.path.join(project, "output", "lightbox_selections.yaml")
        files = ([f for f in os.listdir(lightbox_dir)
                  if f.lower().endswith((".png", ".jpg", ".jpeg"))]
                 if os.path.isdir(lightbox_dir) else [])
        if not files and not os.path.exists(selections_path):
            QMessageBox.information(self, "No images", "Lightbox is already empty.")
            return
        reply = QMessageBox.question(
            self, "Clear Lightbox",
            f"Delete {len(files)} lightbox image(s) and reset all Final Clips selections?\n"
            "The images will need to be regenerated with step 8.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        errors = []
        for f in files:
            try:
                os.remove(os.path.join(lightbox_dir, f))
            except Exception as exc:
                errors.append(str(exc))
        if not errors and os.path.exists(selections_path):
            try:
                os.remove(selections_path)
            except Exception as exc:
                errors.append(str(exc))
        if errors:
            QMessageBox.warning(self, "Some files not deleted", "\n".join(errors))
        else:
            self._append_log(
                f"Cleared {len(files)} lightbox image(s) and reset Final Clips selections."
            )
            self._refresh_lightbox()
            self._dub_update_image_badges()

    def _clear_draft(self) -> None:
        project = self.project_path_input.text().strip()
        if not project:
            QMessageBox.warning(self, "No project", "Load a project first.")
            return
        draft_dir = ProjectLayout(project).preview_images
        if not os.path.isdir(draft_dir):
            QMessageBox.information(self, "No draft", f"No {DIR_PREVIEW_IMAGES} folder found.")
            return
        files = [f for f in os.listdir(draft_dir) if f.lower().endswith((".png", ".jpg", ".jpeg"))]
        if not files:
            QMessageBox.information(self, "No draft", f"{DIR_PREVIEW_IMAGES} folder is already empty.")
            return
        reply = QMessageBox.question(
            self, "Clear Draft Images",
            f"Delete {len(files)} draft image(s)?\nThey will be regenerated using the current prompts.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        for f in files:
            try:
                os.remove(os.path.join(draft_dir, f))
            except Exception:
                pass
        self._refresh_draft_grid()
        self._append_log(f"Cleared {len(files)} draft image(s).")

    def _clear_clips(self) -> None:
        project = self.project_path_input.text().strip()
        if not project:
            QMessageBox.warning(self, "No project", "Load a project first.")
            return
        clips_dir = ProjectLayout(project).final_clips
        if not os.path.isdir(clips_dir):
            QMessageBox.information(self, "No clips", f"No {DIR_FINAL_CLIPS} folder found.")
            return
        files = [f for f in os.listdir(clips_dir) if f.lower().endswith(".mp4")]
        if not files:
            QMessageBox.information(self, "No clips", f"{DIR_FINAL_CLIPS} folder is already empty.")
            return
        reply = QMessageBox.question(
            self, "Clear Clips",
            f"Delete {len(files)} clip(s) from output/{DIR_FINAL_CLIPS}/?\nThey will be regenerated on the next run.",
            QMessageBox.StandardButton.Yes | QMessageBox.StandardButton.No,
        )
        if reply != QMessageBox.StandardButton.Yes:
            return
        errors = []
        for f in files:
            try:
                os.remove(os.path.join(clips_dir, f))
            except Exception as exc:
                errors.append(str(exc))
        if errors:
            QMessageBox.warning(self, "Some files not deleted", "\n".join(errors))
        else:
            self._append_log(f"Cleared {len(files)} clip(s) from output/{DIR_FINAL_CLIPS}/.")

    def cancel_pipeline(self):
        self.controller.cancel_pipeline()

    def save_settings(self):
        try:
            self.controller.save_settings(self._collect_settings_from_form())
        except Exception as exc:
            import traceback, sys
            traceback.print_exc(file=sys.stderr)
            QMessageBox.critical(self, "Save settings failed", traceback.format_exc())
