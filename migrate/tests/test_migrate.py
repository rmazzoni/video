"""Checks for the DOPPIO migration tool. No GPU, no installers, no live VID configs."""

from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import migrate_lib


SLEEPY = """\
project_path: F:\\01 Sleepy\\La nascita della Repubblica - Lucrezia, Cincinnato e le
  Dodici Tavole (509–449 a.C.)
recent:
- F:\\01 Sleepy\\La nascita della Repubblica - Lucrezia, Cincinnato e le Dodici Tavole
  (509–449 a.C.)
reference_wav: F:\\VID\\voice\\samples\\Campione Italiano 1.wav
reference_transcript: Nelle ore silenziose prima dell'alba, l'antica Roma riposava.
  Le lampade ardevano piano, e la città dormiva sotto le stelle.
reference_wav_it: F:/VID/voice/samples/Campione Italiano 1.wav
reference_transcript_it: Nelle ore silenziose prima dell'alba, l'antica Roma riposava.
checkpoint: ''
"""


class PathRewriteTests(unittest.TestCase):
    def test_swap_root_keeps_the_slash_style(self):
        self.assertEqual(
            migrate_lib.swap_root(r"F:\VID\voice\samples\a.wav", r"F:\VID", r"D:\VID"),
            r"D:\VID\voice\samples\a.wav",
        )
        self.assertEqual(
            migrate_lib.swap_root("F:/VID/ComfyUI", "F:/VID", "D:/VID"),
            "D:/VID/ComfyUI",
        )

    def test_sleepy_clears_the_shelved_episode_and_keeps_the_italian_clip(self):
        with tempfile.TemporaryDirectory() as folder:
            vid = Path(folder)
            rewritten, notes = migrate_lib.rewrite_path_document(
                SLEEPY, r"F:\VID", str(vid), vid, lambda _value: False, migrate_lib.PATH_KEYS,
            )
        self.assertIn("project_path: ''", rewritten)
        self.assertIn("recent: []", rewritten)
        self.assertIn(str(vid / "voice" / "samples" / "Campione Italiano 1.wav"), rewritten)
        self.assertIn("Nelle ore silenziose prima dell'alba", rewritten)
        self.assertIn("Le lampade ardevano piano", rewritten)
        self.assertNotIn(r"F:\VID", rewritten)
        self.assertNotIn("F:/VID", rewritten)
        self.assertNotIn("Dodici Tavole", rewritten)
        self.assertTrue(any("cleared missing path" in note for note in notes))

    def test_comfy_points_at_this_tree(self):
        with tempfile.TemporaryDirectory() as folder:
            vid = Path(folder)
            text = migrate_lib.rewrite_comfy(
                'install_dir: "F:/VID/ComfyUI"\npython_executable: "F:/VID/venv/Scripts/python.exe"\n',
                vid,
            )
        self.assertIn(f'install_dir: "{(vid / "ComfyUI").as_posix()}"', text)
        self.assertIn(f'python_executable: "{(vid / "venv" / "Scripts" / "python.exe").as_posix()}"', text)

    def test_recent_projects_drop_a_missing_outside_path(self):
        with tempfile.TemporaryDirectory() as folder:
            vid = Path(folder)
            (vid / "projects").mkdir()
            (vid / "projects" / "sanity_project").mkdir()
            source = "projects:\n- Z:\\not-copied\\outside-project\n- F:\\VID\\projects\\sanity_project\n"
            rewritten, notes = migrate_lib.rewrite_path_document(
                source, r"F:\VID", str(vid), vid, lambda value: Path(value).exists(), {"projects"},
            )
        self.assertIn("sanity_project", rewritten)
        self.assertNotIn("outside-project", rewritten)
        self.assertTrue(any("outside-project" in note for note in notes))


class GpuRoleTests(unittest.TestCase):
    def test_roles_follow_the_card_name_when_the_4080_is_index_zero(self):
        text = "\n".join((
            "0, NVIDIA GeForce RTX 4080 SUPER, 16376, 15000, 45, 00000000:01:00.0, GPU-4080",
            "1, NVIDIA GeForce RTX 3090, 24576, 24000, 40, 00000000:02:00.0, GPU-3090",
        ))
        train, infer, warnings = migrate_lib.assign_roles(migrate_lib.parse_gpu_csv(text))
        self.assertEqual(train["uuid"], "GPU-3090")
        self.assertEqual(infer["uuid"], "GPU-4080")
        self.assertEqual(warnings, [])
        rendered = migrate_lib.render_compute(train, infer)
        self.assertIn("training_uuid: 'GPU-3090'", rendered)
        self.assertIn("inference_uuid: 'GPU-4080'", rendered)
        self.assertNotIn("training_uuid: 'GPU-4080'", rendered)

    def test_a_missing_3090_does_not_borrow_the_4080(self):
        text = "0, NVIDIA GeForce RTX 4080 SUPER, 16376, 15000, 45, 00000000:01:00.0, GPU-4080\n"
        train, infer, warnings = migrate_lib.assign_roles(migrate_lib.parse_gpu_csv(text))
        self.assertIsNone(train)
        self.assertEqual(infer["uuid"], "GPU-4080")
        self.assertTrue(any("3090" in warning for warning in warnings))

    def test_two_cards_with_the_same_name_are_not_guessed(self):
        text = "\n".join((
            "0, NVIDIA GeForce RTX 3090, 24576, 24000, 40, 00000000:02:00.0, GPU-A",
            "1, NVIDIA GeForce RTX 3090, 24576, 24000, 41, 00000000:03:00.0, GPU-B",
        ))
        train, _infer, warnings = migrate_lib.assign_roles(migrate_lib.parse_gpu_csv(text))
        self.assertIsNone(train)
        self.assertTrue(any("More than one" in warning for warning in warnings))


class EnvironmentPlanTests(unittest.TestCase):
    def test_python_314_is_not_chosen_for_the_app(self):
        found = migrate_lib.parse_py_list(
            " -V:3.14 *        C:\\Python314\\python.exe\n"
            " -V:3.12          C:\\Python312\\python.exe\n"
            " -V:3.11          C:\\Python311\\python.exe\n"
        )
        self.assertEqual(migrate_lib.choose_python(found, ("3.11",)), r"C:\Python311\python.exe")
        self.assertNotIn("3.14", migrate_lib.choose_python(found, ("3.11", "3.12")))

    def test_qwen_lock_drops_torch_and_uses_the_local_checkout(self):
        lock = (
            "transformers==4.57.3\n"
            "-e git+https://github.com/QwenLM/Qwen3-TTS.git@022e286#egg=qwen_tts\n"
            "torch==2.11.0+cu128\n"
        )
        filtered = migrate_lib.prepare_qwen_lock(lock, Path("D:/VID/voice/Qwen3-TTS"))
        self.assertIn("transformers==4.57.3", filtered)
        self.assertNotIn("torch", filtered)
        self.assertNotIn("git+", filtered)
        kept = migrate_lib.prepare_qwen_lock(lock, None)
        self.assertIn("git+https://github.com/QwenLM/Qwen3-TTS.git@022e286", kept)

    def test_install_commands_target_cuda_128_and_do_not_touch_nvidia_settings(self):
        with tempfile.TemporaryDirectory() as folder:
            vid = Path(folder) / "VID"
            voice = Path(folder) / "voice"
            (vid / "voice" / "Qwen3-TTS").mkdir(parents=True)
            (vid / "voice" / "requirements.lock").write_text("transformers==4.57.3\n", encoding="utf-8")
            notes, commands = migrate_lib.environment_commands(
                vid,
                voice,
                {"3.11": r"C:\Python311\python.exe", "3.12": r"C:\Python312\python.exe"},
                install_envs=True,
                download_models=False,
                force_venv=False,
            )
        blob = "\n".join(command.argv_text() if hasattr(command, "argv_text") else " ".join(command.argv) for command in commands)
        self.assertIn("https://download.pytorch.org/whl/cu128", blob)
        self.assertIn("-3.11", blob)
        self.assertIn("-3.12", blob)
        self.assertIn("Qwen3-TTS", blob)
        self.assertNotIn("Sysmem", blob)
        self.assertNotIn("nvidia-smi", blob.lower())
        self.assertTrue(any("not downloaded" in note for note in notes))

    def test_a_working_environment_is_left_in_place(self):
        with tempfile.TemporaryDirectory() as folder:
            vid = Path(folder)
            venv = vid / "venv"
            venv.mkdir()
            (venv / "pyvenv.cfg").write_text(
                f"executable = {sys.executable}\n",
                encoding="utf-8",
            )
            self.assertEqual(migrate_lib.venv_status(venv), "usable")
            _notes, commands = migrate_lib.environment_commands(
                vid,
                None,
                {"3.11": sys.executable, "3.12": sys.executable},
                install_envs=True,
                download_models=False,
                force_venv=False,
            )
        self.assertFalse(any("VID app" in command.title and "Create" in command.title for command in commands))

    def test_source_pc_refuses_to_install_environments(self):
        with tempfile.TemporaryDirectory() as folder:
            vid = Path(folder)
            (vid / "src" / "config").mkdir(parents=True)
            (vid / "config").mkdir()
            (vid / "src" / "config" / "comfy.yaml").write_text(
                'install_dir: "F:/VID/ComfyUI"\npython_executable: "F:/VID/venv/Scripts/python.exe"\n',
                encoding="utf-8",
            )
            (vid / "config" / "sleepy.yaml").write_text("checkpoint: ''\n", encoding="utf-8")
            (vid / "config" / "recent_projects.yaml").write_text("projects: []\n", encoding="utf-8")
            result = migrate_lib.apply_migration(
                vid,
                None,
                r"F:\VID",
                dry_run=False,
                install_envs=True,
                download_models=True,
                force_venv=True,
                gpus=[],
                interpreters={"3.11": sys.executable, "3.12": sys.executable},
                computer_name="AI-MONSTER",
            )
            self.assertEqual(result.commands, [])
            self.assertTrue(any("refused" in line.lower() for line in result.lines))
            comfy = (vid / "src" / "config" / "comfy.yaml").read_text(encoding="utf-8")
            self.assertIn((vid.resolve() / "ComfyUI").as_posix(), comfy)

    def test_apply_on_the_target_lays_out_the_voice_folder_without_installing(self):
        with tempfile.TemporaryDirectory() as folder:
            vid = Path(folder) / "VID"
            voice = Path(folder) / "voice-data"
            (vid / "src" / "config").mkdir(parents=True)
            (vid / "config").mkdir()
            (vid / "src" / "config" / "comfy.yaml").write_text("host: 127.0.0.1\n", encoding="utf-8")
            (vid / "config" / "sleepy.yaml").write_text(SLEEPY, encoding="utf-8")
            (vid / "config" / "recent_projects.yaml").write_text("projects: []\n", encoding="utf-8")
            result = migrate_lib.apply_migration(
                vid,
                voice,
                r"F:\VID",
                dry_run=True,
                install_envs=False,
                download_models=False,
                force_venv=False,
                gpus=[],
                interpreters={},
                computer_name="DOPPIO",
            )
        self.assertTrue(any("Would create" in line and "raw" in line for line in result.lines))
        self.assertTrue(any("MANUAL_STEPS.txt" in line for line in result.lines))
        self.assertFalse(voice.exists())
        self.assertIn("Prefer No Sysmem Fallback", migrate_lib.MANUAL_STEPS)

    def test_shipped_plan_and_scripts_are_in_the_package(self):
        package = migrate_lib.package_dir()
        self.assertTrue((package / "Voice_Clone_Plan_4080_3090.md").is_file())
        scripts = package / "voice_clone_scripts"
        for name in (
            "prep_clips.py",
            "triage_review.py",
            "make_manifests.py",
            "make_config.py",
            "gpu_info.py",
            "voxcpm_server.py",
            "frontend.py",
            "test_it.txt",
            "test_en.txt",
        ):
            self.assertTrue((scripts / name).is_file(), name)


if __name__ == "__main__":
    unittest.main()
