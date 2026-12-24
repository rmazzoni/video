"""Sleepy episode contract: one HiDream seed, storybook prompts, clone voice guard."""

import ast
import os
import sys
import tempfile
import unittest
from pathlib import Path

from audio_loudness import configured_loudness
from narration import qwen_voice
from narration.qwen_voice import (
    chunks_for_scene,
    chunk_narration,
    validate_request,
    voice_python,
    default_model_dir,
    worker_script,
)
from sleepy.chapter import (
    add_narration,
    align_narration_to_scenes,
    align_stills,
    build_model_prompts,
    create_episode,
    episode_folder_name,
    ensure_rome_softly_prompt,
    filenames_for_offsets,
    image_prompt_map,
    is_sleepy_project,
    lightbox_cards,
    load_app_prefs,
    load_episode_settings,
    load_scenes,
    save_app_prefs,
    store_voice_reference,
    voice_reference,
    load_stills,
    narration_path,
    paragraphs_from_html,
    paragraphs_from_paste,
    parse_image_script,
    prepare_pasted_narration,
    prompts_missing,
    publish_scenes,
    save_stills,
    selections_for_stills,
    sleepy_pipeline_config,
    split_scenes,
    still_file_path,
    list_lightbox_stills,
)


def _narration_docx(path: str, blocks) -> None:
    """Write a small .docx. Each block is (text, style name or "")."""
    from docx import Document
    from docx.enum.style import WD_STYLE_TYPE

    document = Document()
    if "Titolo 1" not in [style.name for style in document.styles]:
        document.styles.add_style("Titolo 1", WD_STYLE_TYPE.PARAGRAPH)
    for text, style in blocks:
        paragraph = document.add_paragraph(text)
        if style:
            paragraph.style = style
    document.add_table(rows=1, cols=2)
    document.tables[0].cell(0, 0).text = "DO NOT READ TABLE LEFT"
    document.tables[0].cell(0, 1).text = "DO NOT READ TABLE RIGHT"
    document.save(path)


class SeedContractTests(unittest.TestCase):
    def test_main_keeps_three_seed_neighbours(self):
        names = filenames_for_offsets(4, 2, None)
        self.assertEqual(names, [
            "scene_004_hidream_b02_v1.png",
            "scene_004_hidream_b02_v2.png",
            "scene_004_hidream_b02_v3.png",
        ])

    def test_sleepy_uses_one_seed_named_v1(self):
        names = filenames_for_offsets(4, 2, [0])
        self.assertEqual(names, ["scene_004_hidream_b02_v1.png"])

    def test_pipeline_asks_for_offsets_instead_of_a_fixed_triple(self):
        source = Path("ui/pipeline_controller.py").read_text(encoding="utf-8")
        self.assertIn("resolve_seed_offsets", source)
        self.assertIn("variant_filename", source)
        self.assertNotIn("seed_offsets = [-1, 0, 1]", source)

    def test_main_loudness_default_stays_and_sleepy_uses_the_series_target(self):
        self.assertEqual(configured_loudness({}), (-15.0, -1.5))
        config = sleepy_pipeline_config(7, "rome_softly_ch01")
        self.assertEqual(configured_loudness(config), (-15.0, -1.5))
        sleepy = sleepy_pipeline_config(7, "rome_softly_ch01", mix_loudness_preset="sleepy")
        self.assertEqual(configured_loudness(sleepy), (-20.0, -3.0))
        self.assertEqual(config["seed_offsets"], [0])
        self.assertEqual(config["enabled_image_models"], ["hidream"])
        self.assertEqual(config["visual_style"], "rome_softly")
        self.assertEqual((config["image_width"], config["image_height"]), (1344, 768))
        self.assertEqual(config["lightbox_model_key"], "")
        self.assertEqual(config["ken_burns_motion"], "sleepy")
        self.assertEqual(config["paragraph_pause_ms"], 550)
        self.assertEqual(
            sleepy_pipeline_config(1, "rome_softly_ch01", paragraph_pause_ms=800)["paragraph_pause_ms"],
            800,
        )
        self.assertNotIn("schnell", config["enabled_image_models"])


class ChapterTests(unittest.TestCase):
    def test_storybook_sentence_is_kept_and_not_turned_into_a_photograph(self):
        prompt = ensure_rome_softly_prompt(
            "Wide shot of the Tiber at dawn in 509 BC, distant figures on the bank."
        )
        self.assertIn("flat vector-style illustration", prompt.lower())
        self.assertIn("tuff stone grey, roman ochre, terracotta and muted bronze", prompt.lower())
        self.assertIn("509 BC", prompt)
        self.assertNotIn("gouache", prompt.lower())
        self.assertNotIn("sharp photograph", prompt.lower())
        self.assertNotIn("sharp focus, clear air", prompt.lower())
        again = ensure_rome_softly_prompt(prompt)
        self.assertEqual(again, prompt)
        night = (
            "A moonlit bend of the Tiber, Rome about 509 BC, no people. "
            "Style: flat vector-style illustration, clean simplified shapes, "
            "limited muted palette of deep indigo and dusk blue with a single warm light source, "
            "no text, no gore."
        )
        self.assertEqual(ensure_rome_softly_prompt(night), " ".join(night.split()))
        legacy = (
            "Wide view of the Tiber. Painterly storybook illustration in gouache "
            "and watercolour on textured paper, no text."
        )
        self.assertEqual(ensure_rome_softly_prompt(legacy), legacy)

    def test_episode_roundtrip_keeps_one_prompt_per_still(self):
        with tempfile.TemporaryDirectory() as folder:
            project = create_episode(folder, "Roma capitolo 1")
            self.assertTrue(is_sleepy_project(project))
            text = "Prima scena sul Tevere all'alba.\n\nSeconda scena dentro la capanna."
            scenes = publish_scenes(project, "Italian", text)
            self.assertEqual([scene["id"] for scene in scenes], [1, 2])
            stills = align_stills(scenes, [{
                "scene_id": 1,
                "beat": 1,
                "prompt": "Dawn on the river.",
            }, {
                "scene_id": 1,
                "beat": 2,
                "prompt": "The hut interior.",
            }])
            self.assertEqual([(row["scene_id"], row["beat"]) for row in stills], [
                (1, 1), (1, 2), (2, 1),
            ])
            self.assertEqual(prompts_missing(stills), ["Scene 002 still 1"])
            stills[2]["prompt"] = "A timber hut."
            prompts = build_model_prompts(scenes, stills)
            self.assertEqual(set(prompts), {1, 2})
            row = prompts[1]["models"]["hidream"]["prompts"][0]
            self.assertEqual(row["source"], "manually_edited")
            self.assertIn("flat vector-style illustration", row["text"].lower())
            self.assertIn("tuff stone grey", row["text"].lower())
            self.assertNotIn("dev", prompts[1]["models"])
            selections, missing = selections_for_stills(
                stills, os.path.join(project, "output", "lightbox"),
            )
            self.assertEqual(selections, {})
            self.assertIn("scene_001_hidream_b01_v1.png", missing)
            self.assertIn("scene_001_hidream_b02_v1.png", missing)

    def test_a_main_project_is_not_a_sleepy_episode(self):
        with tempfile.TemporaryDirectory() as folder:
            self.assertFalse(is_sleepy_project(folder))

    def test_word_intake_keeps_both_languages_and_splits_the_italian(self):
        with tempfile.TemporaryDirectory() as folder:
            italian = os.path.join(folder, "narration_it.docx")
            english = os.path.join(folder, "narration_en.docx")
            _narration_docx(italian, [
                ("Roma, sottovoce", "Title"),
                ("Capitolo 1", "Heading 1"),
                ("Da non leggere", "Titolo 1"),
                ("", ""),
                ("Il  Tevere\xa0scorre piano davanti alle capanne all'alba.", ""),
                ("Dentro la capanna il fuoco è basso e nessuno parla.", ""),
            ])
            _narration_docx(english, [
                ("Chapter 1", "Heading 1"),
                ("The Tiber moves slowly past the huts at dawn.", ""),
                ("Inside the hut the fire is low and nobody speaks.", ""),
            ])
            project = create_episode(
                folder, "Episodio 1",
                italian_docx=italian,
                english_docx=english,
            )
            italian_text = Path(narration_path(project, "Italian")).read_text(encoding="utf-8")
            english_text = Path(narration_path(project, "English")).read_text(encoding="utf-8")
            self.assertEqual(
                italian_text,
                "Il Tevere scorre piano davanti alle capanne all'alba.\n\n"
                "Dentro la capanna il fuoco è basso e nessuno parla.\n",
            )
            self.assertEqual(
                english_text,
                "The Tiber moves slowly past the huts at dawn.\n\n"
                "Inside the hut the fire is low and nobody speaks.\n",
            )
            self.assertNotIn("DO NOT READ TABLE", italian_text)
            self.assertNotIn("Capitolo", italian_text)
            scenes = load_scenes(project)
            self.assertEqual([scene["id"] for scene in scenes], [1, 2])
            self.assertIn("Tevere", scenes[0]["text"])
            self.assertNotIn("Tiber", scenes[0]["text"])
            mirrored = Path(project, "input", "narration.txt").read_text(encoding="utf-8")
            self.assertEqual(mirrored, italian_text)
            self.assertTrue(os.path.isfile(os.path.join(project, "input", "narration_it.docx")))
            self.assertTrue(os.path.isfile(os.path.join(project, "input", "narration_en.docx")))
            settings = load_episode_settings(project)
            self.assertEqual(settings["language"], "Italian")
            self.assertEqual(settings["scenes_language"], "Italian")
            self.assertTrue(is_sleepy_project(project))

    def test_one_still_can_be_painted_without_the_others(self):
        config = sleepy_pipeline_config(42, "rome_softly_ch01", replace=True, scene_id=4, beat=2)
        self.assertEqual(config["lightbox_scene_id"], 4)
        self.assertEqual(config["lightbox_beat_index"], 2)
        self.assertEqual(config["lightbox_model_key"], "hidream")
        self.assertTrue(config["force_lightbox_update"])
        whole = sleepy_pipeline_config(42, "rome_softly_ch01")
        self.assertEqual(whole["lightbox_scene_id"], 0)
        self.assertEqual(whole["lightbox_model_key"], "")
        with tempfile.TemporaryDirectory() as folder:
            project = create_episode(folder, "Solo uno")
            lightbox = os.path.join(project, "output", "lightbox")
            os.makedirs(lightbox, exist_ok=True)
            name = "scene_004_hidream_b02_v1.png"
            Path(os.path.join(lightbox, name)).write_bytes(b"png")
            rows = list_lightbox_stills(project)
            self.assertEqual(
                [(row["scene_id"], row["beat"], row["filename"]) for row in rows],
                [(4, 2, name)],
            )

    def test_still_file_path_is_the_single_final_image(self):
        with tempfile.TemporaryDirectory() as folder:
            project = create_episode(folder, "Anteprima")
            path = still_file_path(project, 3, 2)
            self.assertTrue(path.endswith(os.path.join(
                "output", "lightbox", "scene_003_hidream_b02_v1.png",
            )))

    def test_image_cues_are_one_scene_and_the_prompt_is_not_spoken(self):
        script = (
            "Note di produzione (non leggere): questa riga non è una scena.\n\n"
            "[IMG 01] [IMMAGINE: Il Tevere al crepuscolo. Testo sobrio: \"Roma\".]\n\n"
            "IMG 01 — PROMPT (EN): Wide view of the Tiber at dusk, distant huts. "
            "Style: painterly storybook illustration in gouache and watercolour, no text.\n\n"
            "Buonasera, e benvenuti.\n\n"
            "Se siete arrivati fin qui, la giornata è stata lunga.\n\n"
            "[IMG 02] [IMMAGINE: Uno studio a lume di lampada.]\n\n"
            "IMG 02 — PROMPT (EN): A quiet study at night, one lamp, no people. "
            "Style: painterly storybook illustration, no text.\n\n"
            "In questa serie la racconteremo con calma.\n\n"
            "[IMG 03] [IMMAGINE: Cielo stellato. Fine.]\n\n"
            "IMG 03 — PROMPT (EN): A starry sky over a field. "
            "Style: painterly storybook illustration, no text.\n\n"
            "Tito Livio, Ab Urbe condita, praefatio; I.56–60 (Lucrezia); II.1–40 (Porsenna).\n\n"
            "Dionigi di Alicarnasso, Antichità romane, libri IV–XI "
            "(in particolare VI.13 sui Dioscuri, VI.95 sul foedus).\n\n"
            "T. J. Cornell, The Beginnings of Rome, Routledge 1995.\n"
        )
        with tempfile.TemporaryDirectory() as folder:
            project = create_episode(folder, "Novantasette")
            scenes = publish_scenes(project, "Italian", script, stills=[{
                "scene_id": 1,
                "beat": 1,
                "prompt": "The prompt I typed by hand.",
            }])
            self.assertEqual([scene["id"] for scene in scenes], [1, 2, 3])
            self.assertIn("Buonasera", scenes[0]["text"])
            self.assertIn("giornata è stata lunga", scenes[0]["text"])
            self.assertNotIn("PROMPT", scenes[0]["text"])
            self.assertNotIn("IMMAGINE", scenes[0]["text"])
            self.assertNotIn("non leggere", scenes[0]["text"].lower())
            self.assertEqual(
                scenes[0]["caption"],
                'Il Tevere al crepuscolo. Testo sobrio: "Roma".',
            )
            self.assertEqual(scenes[1]["text"], "In questa serie la racconteremo con calma.")
            self.assertEqual(scenes[2]["text"], "")
            self.assertNotIn("Routledge", "\n".join(scene["text"] for scene in scenes))
            stills = load_stills(project)
            by_scene = {int(row["scene_id"]): row["prompt"] for row in stills}
            self.assertEqual(by_scene[1], "The prompt I typed by hand.")
            self.assertIn("quiet study", by_scene[2])
            self.assertIn("starry sky", by_scene[3])
            self.assertEqual(
                [(row["scene_id"], row["beat"]) for row in stills],
                [(1, 1), (2, 1), (3, 1)],
            )

    def test_palette_tag_on_the_prompt_line_is_not_spoken(self):
        script = (
            "[IMG 01] [IMMAGINE: Il Tevere al crepuscolo.]\n\n"
            "IMG 01 — PROMPT (EN) [palette: Rural / domestic / dusk]: "
            "Wide view of the Tiber at dusk, distant huts. "
            "Style: flat vector-style illustration, no text.\n\n"
            "Buonasera, e benvenuti.\n\n"
            "[IMG 02] [IMMAGINE: Cielo stellato.]\n\n"
            "IMG 02 — PROMPT (EN): A starry sky over a field.\n\n"
            "Fine della storia.\n"
        )
        scenes = split_scenes(script)
        self.assertEqual([scene["id"] for scene in scenes], [1, 2])
        self.assertEqual(scenes[0]["text"], "Buonasera, e benvenuti.")
        self.assertEqual(scenes[1]["text"], "Fine della storia.")
        self.assertNotIn("PROMPT", scenes[0]["text"])
        self.assertNotIn("palette", scenes[0]["text"].lower())
        prompts = image_prompt_map(script)
        self.assertTrue(
            prompts[1].startswith("[palette: Rural / domestic / dusk]: Wide view")
        )
        self.assertEqual(prompts[2], "A starry sky over a field.")

    def test_benvenuti_starts_speech_and_immagine_is_the_caption(self):
        script = (
            "Note di produzione (non leggere): non è una scena.\n\n"
            "Titolo da non leggere prima del benvenuto.\n\n"
            "[IMG 01] [IMMAGINE: Il Tevere al crepuscolo, con le capanne lontane.]\n\n"
            "IMG 01 — PROMPT (EN) [palette: Rural / domestic / dusk]: Wide view of the Tiber.\n\n"
            "Questa frase sta prima del benvenuto e non si legge.\n\n"
            "Buonasera, e benvenuti. Qui inizia la narrazione.\n\n"
            "[IMG 02] [IMMAGINE: Uno studio a lume di lampada.]\n\n"
            "IMG 02 — PROMPT (EN): A quiet study at night.\n\n"
            "La seconda scena continua da qui.\n"
        )
        parsed = parse_image_script(script)
        self.assertEqual(
            parsed[0]["caption"],
            "Il Tevere al crepuscolo, con le capanne lontane.",
        )
        self.assertEqual(parsed[1]["caption"], "Uno studio a lume di lampada.")
        self.assertIn("benvenuti", parsed[0]["text"].lower())
        self.assertIn("Qui inizia", parsed[0]["text"])
        self.assertNotIn("prima del benvenuto", parsed[0]["text"].lower())
        self.assertNotIn("Titolo da non leggere", parsed[0]["text"])
        self.assertNotIn("PROMPT", parsed[0]["text"])
        self.assertNotIn("Wide view", parsed[0]["text"])
        self.assertEqual(parsed[1]["text"], "La seconda scena continua da qui.")
        self.assertTrue(parsed[0]["prompt"].startswith("[palette: Rural"))

    def test_speech_is_kept_when_the_script_has_no_welcome(self):
        script = (
            "[IMG 01] [IMMAGINE: Il fiume.]\n\n"
            "IMG 01 — PROMPT (EN): A river at dusk.\n\n"
            "Il racconto comincia senza la formula di benvenuto.\n"
        )
        parsed = parse_image_script(script)
        self.assertEqual(parsed[0]["caption"], "Il fiume.")
        self.assertIn("racconto", parsed[0]["text"])
        self.assertNotIn("A river", parsed[0]["text"])

    def test_lightbox_cards_skip_a_deleted_still_file(self):
        script = (
            "[IMG 01] [IMMAGINE: Il Tevere al crepuscolo.]\n\n"
            "IMG 01 — PROMPT (EN): Wide view of the Tiber.\n\n"
            "Buonasera, e benvenuti.\n\n"
            "[IMG 02] [IMMAGINE: Uno studio a lume di lampada.]\n\n"
            "IMG 02 — PROMPT (EN): A quiet study at night.\n\n"
            "La seconda scena.\n"
        )
        with tempfile.TemporaryDirectory() as folder:
            project = create_episode(folder, "Cartelle")
            publish_scenes(project, "Italian", script)
            lightbox = os.path.join(project, "output", "lightbox")
            os.makedirs(lightbox, exist_ok=True)
            for name in (
                "scene_001_hidream_b01_v1.png",
                "scene_001_hidream_b02_v1.png",
            ):
                Path(os.path.join(lightbox, name)).write_bytes(b"png")
            cards = lightbox_cards(load_scenes(project), load_stills(project), project)
            self.assertEqual([card["scene_id"] for card in cards], [1, 2])
            self.assertEqual(cards[0]["caption"], "Il Tevere al crepuscolo.")
            self.assertEqual(cards[1]["caption"], "Uno studio a lume di lampada.")
            self.assertEqual(
                [os.path.basename(image["path"]) for image in cards[0]["images"]],
                ["scene_001_hidream_b01_v1.png"],
            )
            self.assertEqual(cards[1]["images"], [{"beat": 1, "path": ""}])

    def test_a_colon_in_the_title_is_saved_as_a_folder_name(self):
        self.assertEqual(episode_folder_name("Ep. 01: Il Tevere"), "Ep. 01 - Il Tevere")
        self.assertEqual(episode_folder_name('Roma "sottovoce"'), "Roma sottovoce")
        self.assertEqual(episode_folder_name("Prima l'italiano"), "Prima l'italiano")
        with self.assertRaises(ValueError) as raised:
            episode_folder_name("   ")
        self.assertIn("episode name", str(raised.exception).lower())
        with tempfile.TemporaryDirectory() as folder:
            project = create_episode(folder, "Ep. 01: Il Tevere")
            self.assertTrue(project.endswith(os.path.join("Ep. 01 - Il Tevere")))
            self.assertTrue(is_sleepy_project(project))

    def test_chapter_lock_is_stored_on_the_episode_that_was_created(self):
        with tempfile.TemporaryDirectory() as folder:
            italian = os.path.join(folder, "it.docx")
            _narration_docx(italian, [
                ("Prima scena sul Tevere all'alba, con le capanne lontane.", ""),
            ])
            first = create_episode(
                folder, "Uno",
                italian_docx=italian,
                profile_key="rome_softly_ch01",
            )
            second = create_episode(folder, "Due", profile_key="rome_softly_ch02")
            self.assertEqual(load_episode_settings(first)["profile_key"], "rome_softly_ch01")
            self.assertEqual(load_episode_settings(second)["profile_key"], "rome_softly_ch02")
            self.assertEqual(load_scenes(second), [])
            self.assertEqual(Path(narration_path(first, "English")).read_text(encoding="utf-8"), "")
            self.assertIn("Tevere", load_scenes(first)[0]["text"])
            self.assertEqual(
                sleepy_pipeline_config(1, "rome_softly_ch02")["project_profile_key"],
                "rome_softly_ch02",
            )

    def test_english_word_can_be_added_after_the_italian_episode(self):
        with tempfile.TemporaryDirectory() as folder:
            italian = os.path.join(folder, "it.docx")
            _narration_docx(italian, [
                ("Capitolo 1", "Heading 1"),
                ("Prima scena sul Tevere all'alba, con le capanne lontane.", ""),
                ("Seconda scena dentro la capanna, con il fuoco basso.", ""),
            ])
            project = create_episode(folder, "Prima l'italiano", italian_docx=italian)
            self.assertEqual(Path(narration_path(project, "English")).read_text(encoding="utf-8"), "")
            self.assertEqual(load_episode_settings(project)["scenes_language"], "Italian")
            scenes_before = load_scenes(project)
            self.assertEqual([scene["id"] for scene in scenes_before], [1, 2])
            save_stills(project, [{
                "scene_id": 1,
                "beat": 1,
                "prompt": "Dawn on the river.",
            }])
            narration_txt = Path(project, "input", "narration.txt").read_text(encoding="utf-8")

            short_english = os.path.join(folder, "en_short.docx")
            _narration_docx(short_english, [
                ("Chapter 1", "Heading 1"),
                ("The Tiber moves slowly past the huts at dawn.", ""),
            ])
            with self.assertRaises(ValueError):
                add_narration(folder, "English", short_english)
            stored = add_narration(project, "English", short_english)
            self.assertIn("Tiber", stored)
            self.assertEqual(load_scenes(project), scenes_before)
            self.assertEqual(
                Path(project, "input", "narration.txt").read_text(encoding="utf-8"),
                narration_txt,
            )
            self.assertEqual(load_episode_settings(project)["scenes_language"], "Italian")
            self.assertEqual(load_stills(project)[0]["prompt"], "Dawn on the river.")
            self.assertIn("Prima scena", Path(narration_path(project, "Italian")).read_text(encoding="utf-8"))
            self.assertTrue(os.path.isfile(os.path.join(project, "input", "narration_en.docx")))

            revised = os.path.join(folder, "it_revised.docx")
            _narration_docx(revised, [
                ("Capitolo 1", "Heading 1"),
                ("Il Tevere di notte scorre piano sotto la luna piena.", ""),
                ("Nella capanna il fuoco è spento e la voce è più bassa.", ""),
                ("Una terza scena arriva solo nel copione rivisto, con calma.", ""),
            ])
            updated = add_narration(project, "Italian", revised)
            self.assertIn("luna piena", updated)
            self.assertNotIn("Capitolo", updated)
            self.assertEqual(load_scenes(project), scenes_before)
            self.assertEqual(
                Path(project, "input", "narration.txt").read_text(encoding="utf-8"),
                narration_txt,
            )
            self.assertEqual(load_stills(project)[0]["prompt"], "Dawn on the river.")
            self.assertIn("Tiber", Path(narration_path(project, "English")).read_text(encoding="utf-8"))
            self.assertIn("luna piena", Path(narration_path(project, "Italian")).read_text(encoding="utf-8"))
            self.assertTrue(os.path.isfile(os.path.join(project, "input", "narration_it.docx")))
            with self.assertRaises(ValueError) as raised:
                align_narration_to_scenes(stored, scenes_before, "English")
            self.assertIn("picture scenes", str(raised.exception))

            matching = os.path.join(folder, "en_full.docx")
            _narration_docx(matching, [
                ("The Tiber moves slowly past the huts at dawn.", ""),
                ("Inside the hut the fire is low and nobody speaks.", ""),
            ])
            matching_text = add_narration(project, "English", matching)
            self.assertEqual(load_scenes(project), scenes_before)
            spoken = align_narration_to_scenes(matching_text, scenes_before, "English")
            self.assertEqual([row["id"] for row in spoken], [1, 2])
            self.assertIn("Tiber", spoken[0]["text"])
            self.assertIn("Tevere", load_scenes(project)[0]["text"])

            legacy = os.path.join(folder, "late.doc")
            Path(legacy).write_bytes(b"not a docx")
            with self.assertRaises(ValueError):
                add_narration(project, "English", legacy)
            self.assertIn(
                "Inside the hut",
                Path(narration_path(project, "English")).read_text(encoding="utf-8"),
            )

    def test_english_only_word_file_becomes_the_split_language(self):
        with tempfile.TemporaryDirectory() as folder:
            english = os.path.join(folder, "rome.docx")
            _narration_docx(english, [
                ("The river is quiet and the bank is empty at dawn.", ""),
            ])
            project = create_episode(folder, "English only", english_docx=english)
            self.assertEqual(Path(narration_path(project, "Italian")).read_text(encoding="utf-8"), "")
            scenes = load_scenes(project)
            self.assertEqual(len(scenes), 1)
            self.assertIn("river", scenes[0]["text"])
            self.assertEqual(load_episode_settings(project)["language"], "English")
            self.assertEqual(load_episode_settings(project)["scenes_language"], "English")

    def test_unequal_word_files_still_create_the_episode(self):
        with tempfile.TemporaryDirectory() as folder:
            italian = os.path.join(folder, "it.docx")
            english = os.path.join(folder, "en.docx")
            _narration_docx(italian, [
                ("Prima scena sul Tevere all'alba, con le capanne lontane.", ""),
                ("Seconda scena dentro la capanna, con il fuoco basso.", ""),
            ])
            _narration_docx(english, [
                ("One English scene is enough to keep the other language on disk.", ""),
            ])
            project = create_episode(
                folder, "Conteggi diversi",
                italian_docx=italian,
                english_docx=english,
            )
            self.assertEqual([scene["id"] for scene in load_scenes(project)], [1, 2])
            english_text = Path(narration_path(project, "English")).read_text(encoding="utf-8")
            self.assertIn("One English scene", english_text)

    def test_legacy_doc_and_heading_only_do_not_create_a_folder(self):
        with tempfile.TemporaryDirectory() as folder:
            legacy = os.path.join(folder, "old.doc")
            Path(legacy).write_bytes(b"not a docx")
            italian = os.path.join(folder, "it.docx")
            _narration_docx(italian, [
                ("Il Tevere scorre piano davanti alle capanne all'alba.", ""),
            ])
            with self.assertRaises(ValueError) as raised:
                create_episode(
                    folder, "Da non creare",
                    italian_docx=italian,
                    english_docx=legacy,
                )
            self.assertIn(".docx", str(raised.exception))
            self.assertFalse(os.path.exists(os.path.join(folder, "Da non creare")))

            headings = os.path.join(folder, "headings.docx")
            _narration_docx(headings, [
                ("Solo un titolo", "Title"),
                ("Capitolo", "Heading 1"),
            ])
            with self.assertRaises(ValueError):
                create_episode(folder, "Solo titoli", italian_docx=headings)
            self.assertFalse(os.path.exists(os.path.join(folder, "Solo titoli")))

    def test_word_paste_keeps_a_paragraph_per_return(self):
        pasted = (
            "Prima frase del notiziario di oggi.\r\n"
            "Seconda frase, ancora nello stesso blocco.\r"
            "Terza frase dopo un solo invio.\n"
            "\n"
            "Quarta dopo una riga vuota."
        )
        text, minimum = prepare_pasted_narration(pasted)
        scenes = split_scenes(text, min_chars=minimum)
        self.assertEqual([scene["text"] for scene in scenes], [
            "Prima frase del notiziario di oggi.",
            "Seconda frase, ancora nello stesso blocco.",
            "Terza frase dopo un solo invio.",
            "Quarta dopo una riga vuota.",
        ])
        self.assertEqual(minimum, 1)
        short, short_min = prepare_pasted_narration(
            "Oggi.\r\nDomani il notiziario continua con la politica."
        )
        short_scenes = split_scenes(short, min_chars=short_min)
        self.assertEqual([scene["text"] for scene in short_scenes], [
            "Oggi.",
            "Domani il notiziario continua con la politica.",
        ])
        self.assertEqual(
            paragraphs_from_paste("Prima riga del paragrafo\x0bche continua qui."),
            ["Prima riga del paragrafo che continua qui."],
        )
        html = (
            "Version:1.0\n"
            "StartHTML:0000000100\n"
            "<html><head><style>p.MsoNormal{margin:0}</style></head><body>"
            "<!--StartFragment-->"
            "<p class=MsoNormal><span lang=IT>Nel video si\n"
            "riportano le lamentele.</span></p>\n"
            "<p class=MsoNormal>Quindi il\n"
            "problema non è il denaro.<br>\n"
            "Una riga morbida.</p>"
            "<!--EndFragment-->"
            "</body></html>"
        )
        self.assertEqual(paragraphs_from_html(html), [
            "Nel video si riportano le lamentele.",
            "Quindi il problema non è il denaro. Una riga morbida.",
        ])
        script = (
            "[IMG 01] [IMMAGINE: Il fiume.]\r\n\r\n"
            "IMG 01 — PROMPT (EN): Wide view of the river at dusk.\r\n\r\n"
            "Buonasera, e benvenuti. Il fiume scorre piano davanti alle capanne.\r\n"
        )
        kept, kept_min = prepare_pasted_narration(script)
        self.assertEqual(kept_min, 20)
        self.assertIsNotNone(parse_image_script(kept))
        self.assertIn("[IMG 01]", kept)


class VoiceChunkTests(unittest.TestCase):
    def test_sentence_and_paragraph_pauses(self):
        pieces = chunk_narration("Hello. There.\n\nNext paragraph.")
        self.assertEqual(pieces, [
            ("Hello.", 0.8),
            ("There.", 2.5),
            ("Next paragraph.", 0.0),
        ])

    def test_long_sentence_splits_without_a_pause_inside_it(self):
        sentence = "word " * 80
        pieces = chunk_narration(sentence.strip() + ".")
        self.assertGreater(len(pieces), 1)
        self.assertTrue(all(len(text) <= 300 for text, _pause in pieces))
        self.assertTrue(all(pause == 0.0 for _text, pause in pieces[:-1]))

    def test_between_scenes_adds_a_paragraph_pause(self):
        chunks = chunks_for_scene("Hello. There.", trailing_paragraph_pause=True)
        self.assertEqual(chunks[0]["pause_after_s"], 0.8)
        self.assertEqual(chunks[-1]["pause_after_s"], 2.5)

    def test_short_abbreviation_is_not_a_sentence(self):
        pieces = chunk_narration("Rome in c. 509 BC was small.")
        self.assertEqual(len(pieces), 1)
        self.assertIn("c. 509", pieces[0][0])

    def test_missing_reference_fails_before_the_model(self):
        with self.assertRaises(RuntimeError) as raised:
            validate_request("Italian", r"F:\no\such\clip.wav", "Ciao, questa è la mia voce.")
        self.assertIn("reference", str(raised.exception).lower())

    def test_empty_transcript_fails_before_the_model(self):
        with self.assertRaises(RuntimeError) as raised:
            validate_request("English", r"F:\no\such\clip.wav", "  ")
        self.assertIn("transcript", str(raised.exception).lower())

    def test_worker_stays_out_of_the_app_process(self):
        sys.modules.pop("qwen_tts", None)
        import narration.qwen_voice_worker  # noqa: F401
        self.assertNotIn("qwen_tts", sys.modules)
        tree = ast.parse(Path(worker_script()).read_text(encoding="utf-8"))
        imported = []
        for node in tree.body:
            if isinstance(node, ast.Import):
                imported.extend(alias.name for alias in node.names)
            if isinstance(node, ast.ImportFrom):
                imported.append(node.module or "")
        self.assertFalse(any("qwen" in name for name in imported))
        source = Path(worker_script()).read_text(encoding="utf-8")
        self.assertIn("non_streaming_mode=True", source)
        self.assertNotIn("qianwen-res.oss", source)
        app_tree = ast.parse(Path(qwen_voice.__file__).read_text(encoding="utf-8"))
        app_imports = []
        for node in ast.walk(app_tree):
            if isinstance(node, ast.Import):
                app_imports.extend(alias.name for alias in node.names)
            elif isinstance(node, ast.ImportFrom):
                app_imports.append(node.module or "")
        self.assertFalse(any(name.startswith("qwen") for name in app_imports))

    def test_voice_environment_is_the_sibling_venv(self):
        parts = voice_python().parts
        self.assertEqual(parts[-4:], ("voice", "venv", "Scripts", "python.exe"))
        self.assertTrue(voice_python().is_file())
        self.assertTrue(default_model_dir().is_dir())


class SleepyPanelTests(unittest.TestCase):
    def test_panel_has_only_the_chapter_tabs(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtGui import QColor, QImage
        from PyQt6.QtWidgets import QApplication, QPushButton
        from ui.pipeline_controller import PipelineController
        from ui.sleepy_panel import SleepyPanel, _EpisodeIntakeDialog

        app = QApplication.instance() or QApplication([])
        panel = SleepyPanel(PipelineController())
        dialog = _EpisodeIntakeDialog(panel, profiles={
            "rome_softly_ch01": "Chapter one lock.",
            "rome_softly_ch02": "Chapter two lock.",
        })
        self.assertEqual(dialog.windowTitle(), "Create episode")
        self.assertEqual(dialog.values(), ("", "", "rome_softly_ch01"))
        from PyQt6.QtWidgets import QLabel
        dialog_labels = [widget.text() for widget in dialog.findChildren(QLabel)]
        self.assertNotIn("English narration", dialog_labels)
        self.assertNotIn("Italian narration", dialog_labels)
        self.assertNotIn("Chapter lock for this episode", dialog_labels)
        self.assertFalse(any("Sleepy" in text or "HiDream" in text for text in dialog_labels))
        dialog.deleteLater()
        page_labels = [widget.text() for widget in panel.findChildren(QLabel)]
        self.assertNotIn("Chapter lock for this episode", page_labels)
        self.assertNotIn("Chapter profile", page_labels)
        self.assertFalse(any("Sleepy" in text or "HiDream" in text for text in page_labels))
        self.assertTrue(any("VoxCPM2" in text for text in page_labels))
        titles = [panel.inner_tabs.tabText(index) for index in range(panel.inner_tabs.count())]
        self.assertEqual(titles, ["Episode", "Dubbing", "Script", "Voice"])
        window_source = Path("ui/main_window.py").read_text(encoding="utf-8")
        self.assertIn('self.mode_tabs.addTab(self.tabs, "Main")', window_source)
        self.assertIn('self.mode_tabs.addTab(self.sleepy_panel, "Clone")', window_source)
        panel_source = Path("ui/sleepy_panel.py").read_text(encoding="utf-8")
        self.assertNotIn("Italian .docx", panel_source)
        self.assertIn("profile_key", panel_source)
        self.assertNotIn("english_docx", panel_source)
        self.assertNotIn("QInputDialog", panel_source)
        labels = [button.text() for button in panel.findChildren(QPushButton)]
        self.assertIn("Add English Word", labels)
        self.assertIn("Update Italian Word", labels)
        self.assertIn("Paste narration", labels)
        self.assertIn("Upload narration", labels)
        self.assertIn("Export text", labels)
        self.assertIn("Speak Italian", labels)
        self.assertNotIn("Generate this still", labels)
        self.assertNotIn("Make final video", labels)
        panel.deleteLater()
        app.processEvents()

    def test_lightbox_viewer_steps_through_captions(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtCore import QEvent, Qt
        from PyQt6.QtGui import QColor, QImage, QKeyEvent
        from PyQt6.QtWidgets import QApplication, QLabel, QPushButton
        from ui.pipeline_controller import PipelineController
        from ui.sleepy_panel import SleepyPanel

        app = QApplication.instance() or QApplication([])
        panel = SleepyPanel(PipelineController())
        with tempfile.TemporaryDirectory() as image_dir:
            first = os.path.join(image_dir, "scene_001_hidream_b01_v1.png")
            second = os.path.join(image_dir, "scene_002_hidream_b01_v1.png")
            for path, color in ((first, QColor(180, 140, 90)), (second, QColor(40, 70, 120))):
                image = QImage(32, 18, QImage.Format.Format_RGB32)
                image.fill(color)
                self.assertTrue(image.save(path, "PNG"))
            frames = [
                {"path": first, "scene_id": 1, "beat": 1, "caption": "Il Tevere al crepuscolo."},
                {"path": second, "scene_id": 2, "beat": 1, "caption": "Uno studio a lume di lampada."},
            ]
            dialog = panel._build_lightbox_viewer(frames, first)
            caption = dialog.findChild(QLabel, "lightboxViewerCaption")
            buttons = {button.text(): button for button in dialog.findChildren(QPushButton)}
            self.assertEqual(caption.text(), "Il Tevere al crepuscolo.")
            self.assertEqual(dialog.windowTitle(), "Scene 001 · still 1")
            self.assertFalse(buttons["◀  Prev"].isEnabled())
            self.assertTrue(buttons["Next  ▶"].isEnabled())
            buttons["Next  ▶"].click()
            self.assertEqual(caption.text(), "Uno studio a lume di lampada.")
            self.assertEqual(dialog.windowTitle(), "Scene 002 · still 1")
            self.assertTrue(buttons["◀  Prev"].isEnabled())
            self.assertFalse(buttons["Next  ▶"].isEnabled())
            buttons["Next  ▶"].click()
            self.assertEqual(caption.text(), "Uno studio a lume di lampada.")
            dialog.keyPressEvent(QKeyEvent(
                QEvent.Type.KeyPress, Qt.Key.Key_Left, Qt.KeyboardModifier.NoModifier,
            ))
            self.assertEqual(caption.text(), "Il Tevere al crepuscolo.")
            dialog.keyPressEvent(QKeyEvent(
                QEvent.Type.KeyPress, Qt.Key.Key_Right, Qt.KeyboardModifier.NoModifier,
            ))
            self.assertEqual(caption.text(), "Uno studio a lume di lampada.")
            buttons["◀  Prev"].click()
            self.assertEqual(caption.text(), "Il Tevere al crepuscolo.")
            self.assertIn("Close", buttons)
            self.assertIn("Tweak Prompt", buttons)
            panel._project = ""
            panel._scenes = [
                {"id": 1, "text": "Buonasera.", "caption": "Il Tevere al crepuscolo."},
                {"id": 2, "text": "La seconda scena.", "caption": "Uno studio a lume di lampada."},
            ]
            panel._stills = [
                {"scene_id": 1, "beat": 1, "prompt": "Tiber prompt"},
                {"scene_id": 2, "beat": 1, "prompt": "Study prompt"},
            ]
            panel._rebuild_still_list(select=(1, 1))
            buttons["Next  ▶"].click()
            dialog.show()
            app.processEvents()
            buttons["Tweak Prompt"].click()
            app.processEvents()
            self.assertFalse(dialog.isVisible())
            self.assertNotIn(
                "Stills",
                [panel.inner_tabs.tabText(index) for index in range(panel.inner_tabs.count())],
            )
            dialog.deleteLater()
            closed = panel._build_lightbox_viewer(frames, first)
            closed.show()
            app.processEvents()
            close_buttons = {button.text(): button for button in closed.findChildren(QPushButton)}
            close_buttons["Close"].click()
            app.processEvents()
            self.assertFalse(closed.isVisible())
            closed.deleteLater()
        panel.deleteLater()
        app.processEvents()

    def test_dubbing_tab_has_the_main_commands(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        import yaml
        from PyQt6.QtWidgets import QApplication, QLabel, QPushButton
        from ui.pipeline_controller import PipelineController
        from ui.sleepy_dubbing import rate_percent, speed_badge_text
        from ui.sleepy_panel import SleepyPanel

        self.assertEqual(rate_percent(1.0), 0)
        self.assertEqual(rate_percent(0.95), -5)
        self.assertEqual(speed_badge_text(None, False), "—")
        self.assertEqual(speed_badge_text(-5, True), "0.95x")

        app = QApplication.instance() or QApplication([])
        panel = SleepyPanel(PipelineController())
        dubbing = panel._dubbing
        labels = [button.text() for button in dubbing.findChildren(QPushButton)]
        for command in (
            "Load from Scenes",
            "💾 Save Dubbing",
            "⏩ Dub All",
            "↻ Redub All",
            "Redub Selected",
            "▶ Play",
            "📄 Export Word",
            "Export Audio",
            "🔍 Find",
            "🇮🇹 IT",
            "🇬🇧 EN",
        ):
            self.assertIn(command, labels)
        self.assertFalse(dubbing._find_panel.isVisible())
        bar_labels = [label.text() for label in dubbing.findChildren(QLabel)]
        self.assertNotIn("Speed:", bar_labels)
        self.assertNotIn("Guidance:", bar_labels)
        self.assertNotIn("Steps:", bar_labels)
        voice_page = panel.inner_tabs.widget(panel.inner_tabs.count() - 1)
        for index in range(panel.inner_tabs.count()):
            if panel.inner_tabs.tabText(index) == "Voice":
                voice_page = panel.inner_tabs.widget(index)
        voice_labels = [label.text() for label in voice_page.findChildren(QLabel)]
        self.assertIn("Guidance:", voice_labels)
        self.assertIn("Steps:", voice_labels)
        self.assertEqual(panel._vox_guidance.minimum(), 1.0)
        self.assertEqual(panel._vox_guidance.maximum(), 3.5)
        self.assertAlmostEqual(panel._vox_guidance.singleStep(), 0.1)
        self.assertAlmostEqual(panel._vox_guidance.value(), float(panel._prefs["vox_cfg"]))
        self.assertEqual(panel._vox_steps.minimum(), 5)
        self.assertEqual(panel._vox_steps.maximum(), 30)
        self.assertEqual(panel._vox_steps.singleStep(), 1)
        self.assertEqual(panel._vox_steps.value(), int(panel._prefs["vox_steps"]))
        self.assertIn("Paragraph pause:", voice_labels)
        self.assertEqual(panel._vox_pause.minimum(), 0)
        self.assertEqual(panel._vox_pause.maximum(), 2000)
        self.assertEqual(panel._vox_pause.singleStep(), 50)
        self.assertEqual(panel._vox_pause.value(), int(panel._prefs["paragraph_pause_ms"]))
        self.assertIn("Words per chunk:", voice_labels)
        self.assertEqual(panel._vox_max_words.minimum(), 10)
        self.assertEqual(panel._vox_max_words.maximum(), 80)
        self.assertEqual(panel._vox_max_words.singleStep(), 1)
        self.assertEqual(panel._vox_max_words.value(), int(panel._prefs["vox_max_words"]))
        self.assertEqual(panel._vox_polish.text(), "Voice polish (EQ + loudness)")
        self.assertEqual(panel._vox_polish.isChecked(), bool(panel._prefs["voice_polish"]))
        self.assertEqual(panel._mix_loudness.currentData(), panel._prefs["mix_loudness_preset"])
        self.assertIn("Mix loudness:", voice_labels)
        self.assertEqual(
            configured_loudness(panel._pipeline_config()),
            (-15.0, -1.5) if panel._prefs["mix_loudness_preset"] == "news" else (-20.0, -3.0),
        )
        self.assertIn(
            f"{configured_loudness(panel._pipeline_config())[0]:g} LUFS",
            panel._mix_note.text(),
        )
        voice_buttons = [button.text() for button in voice_page.findChildren(QPushButton)]
        self.assertIn("Pronunciation glossary", voice_buttons)
        self.assertEqual(dubbing._chunk_words, int(panel._prefs["vox_max_words"]))
        self.assertEqual(dubbing._clause_pause_ms, int(panel._prefs["vox_clause_pause_ms"]))
        self.assertEqual(dubbing._sentence_pause_ms, int(panel._prefs["vox_sentence_pause_ms"]))
        from PyQt6.QtGui import QShortcut
        self.assertTrue(any(
            shortcut.key().toString() == "Ctrl+D"
            for shortcut in dubbing.findChildren(QShortcut)
        ))
        main_source = (Path(__file__).resolve().parents[1] / "ui" / "main_window.py").read_text(encoding="utf-8")
        self.assertNotIn('QKeySequence("Ctrl+D")', main_source)
        self.assertEqual(dubbing._voice.itemText(0), "Italian · VoxCPM2")
        self.assertEqual(dubbing._voice.itemData(0), "Italian")
        self.assertEqual(dubbing._voice.itemText(1), "English")
        with tempfile.TemporaryDirectory() as folder:
            os.makedirs(os.path.join(folder, "output"))
            Path(os.path.join(folder, "output", "scenes.yaml")).write_text(
                "scenes:\n"
                "- {id: 1, text: The river was quiet., caption: Tiber}\n"
                "- {id: 2, text: Rome slept., caption: Night}\n",
                encoding="utf-8",
            )
            panel._project = folder
            dubbing.load_from_scenes()
            app.processEvents()
            self.assertEqual(set(dubbing._editors), {1, 2})
            self.assertEqual(dubbing._editors[1].toPlainText(), "The river was quiet.")
            self.assertFalse(dubbing._dirty[1])
            panel.resize(900, 600)
            panel.show()
            for index in range(panel.inner_tabs.count()):
                if panel.inner_tabs.tabText(index) == "Dubbing":
                    panel.inner_tabs.setCurrentIndex(index)
            app.processEvents()
            self.assertGreater(dubbing._cards[1].geometry().height(), 40)
            self.assertGreater(dubbing._editors[1].geometry().height(), 40)
            card_labels = [label.text() for label in dubbing._cards[1].findChildren(QLabel)]
            self.assertNotIn("The river was quiet.", card_labels)
            card_buttons = [
                button.text() for button in dubbing._cards[1].findChildren(QPushButton)
            ]
            self.assertIn("DeepL", card_buttons)
            self.assertIn("🔖", card_buttons)
            self.assertIn("Regenerate", card_buttons)
            self.assertIn("Images 0 / 0", dubbing._image_labels[1].text())
            dubbing._editors[1].setPlainText("The river moved slowly.")
            self.assertTrue(dubbing._dirty[1])
            self.assertTrue(dubbing.save(quiet=True))
            saved = yaml.safe_load(
                Path(os.path.join(folder, "output", "dubbing.yaml")).read_text(encoding="utf-8")
            )
            self.assertEqual(saved[1]["dubbed"], "The river moved slowly.")
            self.assertEqual(saved[1]["original"], "The river was quiet.")
            dubbing._open_find()
            dubbing._find_input.setText("Rome")
            dubbing.find_next()
            self.assertEqual(dubbing._editors[2].textCursor().selectedText(), "Rome")
            dubbing._replace_input.setText("The city")
            dubbing.replace_all()
            self.assertEqual(dubbing._editors[2].toPlainText(), "The city slept.")
            dubbing.set_spell_language("en")
            self.assertEqual(dubbing._spell_lang, "en")
            audio = os.path.join(folder, "output", "audio")
            os.makedirs(audio, exist_ok=True)
            Path(os.path.join(audio, "scene_001.mp3")).write_bytes(b"")
            dubbing._dirty[1] = False
            dubbing._voice.setCurrentIndex(1)
            self.assertEqual(panel._language_value(), "English")
            self.assertTrue(dubbing._dirty[1])
        panel.deleteLater()
        app.processEvents()

    def test_redub_selected_speaks_the_current_paragraph_again(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication
        from ui.pipeline_controller import PipelineController
        from ui.sleepy_panel import SleepyPanel

        app = QApplication.instance() or QApplication([])
        panel = SleepyPanel(PipelineController())
        dubbing = panel._dubbing
        with tempfile.TemporaryDirectory() as folder:
            audio = os.path.join(folder, "output", "audio")
            os.makedirs(audio, exist_ok=True)
            Path(os.path.join(folder, "output", "scenes.yaml")).write_text(
                "scenes:\n"
                "- {id: 1, text: Prima frase del paragrafo.}\n"
                "- {id: 2, text: Seconda frase del paragrafo.}\n",
                encoding="utf-8",
            )
            Path(os.path.join(audio, "scene_001.mp3")).write_bytes(b"spoken")
            panel._project = folder
            dubbing.load_from_scenes()
            spoken = dubbing._editors[1].toPlainText().strip()
            dubbing._spoken[1] = spoken
            dubbing._spoken_voice[1] = "Italian"
            dubbing._has_record[1] = True
            dubbing._dirty[1] = False
            dubbing._apply_card_state(1)
            started = []
            dubbing._start_voice = lambda scenes, replace=False: started.append((scenes, replace))
            dubbing.preview_segment(1)
            self.assertEqual(started, [])
            dubbing._select_scene(1)
            dubbing.redub_selected()
            self.assertEqual(started, [([{"id": 1, "text": spoken}], True)])
            app.processEvents()
            dubbing._select_scene(2)
            dubbing.redub_selected()
            self.assertEqual(started[-1][0][0]["id"], 2)
            self.assertTrue(dubbing._redub_one_btn.isEnabled())
            app.processEvents()
            for index in range(panel.inner_tabs.count()):
                if panel.inner_tabs.tabText(index) == "Dubbing":
                    panel.inner_tabs.setCurrentIndex(index)
            panel.show()
            dubbing._select_scene(1)
            editor = dubbing._editors[1]
            editor.setFocus()
            app.processEvents()
            from PyQt6.QtCore import Qt
            from PyQt6.QtTest import QTest
            QTest.keyClick(editor, Qt.Key.Key_D, Qt.KeyboardModifier.ControlModifier)
            app.processEvents()
            self.assertEqual(started[-1][0][0]["id"], 1)
            self.assertTrue(started[-1][1])
        panel.deleteLater()
        app.processEvents()

    def test_pronunciation_dialog_saves_an_entry(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        import json
        from PyQt6.QtWidgets import QApplication
        from ui.sleepy_panel import _PronunciationGlossaryDialog

        app = QApplication.instance() or QApplication([])
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "pronunciation_glossary.json")
            Path(path).write_text(
                json.dumps({"BCE": "bi-ci-è"}, ensure_ascii=False, indent=2) + "\n",
                encoding="utf-8",
            )
            dialog = _PronunciationGlossaryDialog(path)
            self.assertEqual(dialog.windowTitle(), "Pronunciation glossary")
            self.assertEqual(dialog._list.count(), 1)
            dialog._list.setCurrentRow(0)
            self.assertEqual(dialog._original.text(), "BCE")
            self.assertEqual(dialog._spoken.text(), "bi-ci-è")
            dialog._original.setText("Sree Iyer")
            dialog._spoken.setText("Sri Aier")
            dialog._add_entry()
            saved = json.loads(Path(path).read_text(encoding="utf-8"))
            self.assertEqual(list(saved), ["BCE", "Sree Iyer"])
            self.assertEqual(saved["BCE"], "bi-ci-è")
            self.assertEqual(saved["Sree Iyer"], "Sri Aier")
            self.assertEqual(dialog._original.text(), "")
            dialog._original.setText("Sree Iyer")
            dialog._spoken.setText("Sri Aier due")
            dialog._add_entry()
            saved = json.loads(Path(path).read_text(encoding="utf-8"))
            self.assertEqual(saved["Sree Iyer"], "Sri Aier due")
            self.assertEqual(list(saved), ["BCE", "Sree Iyer"])
            dialog._original.setText("   ")
            dialog._spoken.setText("x")
            dialog._add_entry()
            saved = json.loads(Path(path).read_text(encoding="utf-8"))
            self.assertEqual(list(saved), ["BCE", "Sree Iyer"])
            dialog._list.setCurrentRow(1)
            dialog._remove_entry()
            saved = json.loads(Path(path).read_text(encoding="utf-8"))
            self.assertEqual(saved, {"BCE": "bi-ci-è"})
            dialog.close()
            dialog.deleteLater()

            broken = os.path.join(folder, "broken.json")
            Path(broken).write_text("{ broken", encoding="utf-8")
            bad = _PronunciationGlossaryDialog(broken)
            bad._original.setText("A1")
            bad._spoken.setText("a uno")
            bad._add_entry()
            self.assertEqual(Path(broken).read_text(encoding="utf-8"), "{ broken")
            self.assertIn("not valid JSON", bad._status.text())
            bad.close()
            bad.deleteLater()
        app.processEvents()

    def test_regenerate_changes_only_that_paragraph_seed(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        import yaml
        from PyQt6.QtWidgets import QApplication, QPushButton
        from ui.pipeline_controller import PipelineController
        from ui.sleepy_panel import SleepyPanel

        app = QApplication.instance() or QApplication([])
        panel = SleepyPanel(PipelineController())
        dubbing = panel._dubbing
        with tempfile.TemporaryDirectory() as folder:
            os.makedirs(os.path.join(folder, "output"), exist_ok=True)
            Path(os.path.join(folder, "output", "scenes.yaml")).write_text(
                "scenes:\n"
                "- {id: 1, text: Prima frase del paragrafo.}\n"
                "- {id: 2, text: Seconda frase del paragrafo.}\n",
                encoding="utf-8",
            )
            Path(os.path.join(folder, "output", "dubbing.yaml")).write_text(
                "1: {dubbed: Prima frase del paragrafo., seed: 111}\n"
                "2: {dubbed: Seconda frase del paragrafo., seed: 222}\n",
                encoding="utf-8",
            )
            panel._project = folder
            dubbing.load_from_scenes()
            self.assertEqual(dubbing._seeds[1], 111)
            self.assertEqual(dubbing._seeds[2], 222)
            first = dubbing._editors[1].toPlainText().strip()
            second = dubbing._editors[2].toPlainText().strip()
            prepared = dubbing._scenes_for_voice([
                {"id": 1, "text": first},
                {"id": 2, "text": second},
            ])
            self.assertEqual([row["seed"] for row in prepared], [111, 222])
            self.assertEqual(dubbing._italian_job_settings()["cfg"], float(panel._vox_guidance.value()))
            self.assertEqual(dubbing._italian_job_settings()["steps"], int(panel._vox_steps.value()))
            self.assertEqual(
                dubbing._italian_job_settings()["max_words_per_chunk"],
                dubbing._chunk_words,
            )
            started = []
            dubbing._start_voice = lambda scenes, replace=False: started.append((scenes, replace))
            dubbing._select_scene(1)
            dubbing.redub_selected()
            self.assertEqual(dubbing._seeds[1], 111)
            self.assertEqual(started[-1][0][0]["id"], 1)
            self.assertNotIn("seed", started[-1][0][0])
            buttons = [
                button for button in dubbing._cards[1].findChildren(QPushButton)
                if button.text() == "Regenerate"
            ]
            self.assertEqual(len(buttons), 1)
            buttons[0].click()
            self.assertNotEqual(dubbing._seeds[1], 111)
            self.assertEqual(dubbing._seeds[2], 222)
            self.assertEqual(len(started), 2)
            self.assertEqual(
                started[-1],
                ([{"id": 1, "text": first, "seed": dubbing._seeds[1]}], True),
            )
            self.assertTrue(dubbing.save(quiet=True))
            saved = yaml.safe_load(
                Path(os.path.join(folder, "output", "dubbing.yaml")).read_text(encoding="utf-8")
            )
            self.assertEqual(saved[1]["seed"], dubbing._seeds[1])
            self.assertEqual(saved[2]["seed"], 222)
            dubbing.load_from_scenes()
            self.assertEqual(dubbing._seeds[1], saved[1]["seed"])
            self.assertEqual(dubbing._seeds[2], 222)
            app.processEvents()
        panel.deleteLater()
        app.processEvents()

    def test_dubbing_imports_narration_without_a_create_file(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication
        from ui.pipeline_controller import PipelineController
        from ui.sleepy_panel import SleepyPanel

        app = QApplication.instance() or QApplication([])
        panel = SleepyPanel(PipelineController())
        with tempfile.TemporaryDirectory() as folder:
            project = create_episode(folder, "Notiziario")
            self.assertEqual(Path(narration_path(project, "Italian")).read_text(encoding="utf-8").strip(), "")
            panel._project = project
            panel._dubbing._import_narration(
                "Cominciamo dalla politica.\n\nIl governo ha presentato un disegno di legge."
            )
            self.assertEqual(set(panel._dubbing._editors), {1, 2})
            self.assertEqual(
                panel._dubbing._editors[1].toPlainText(),
                "Cominciamo dalla politica.",
            )
            self.assertTrue(os.path.isfile(narration_path(project, "Italian")))
            panel._dubbing.export_text()
            exported = os.path.join(project, "output", "Notiziario_narration.txt")
            self.assertEqual(
                Path(exported).read_text(encoding="utf-8"),
                "Chapter 1\n\n"
                "Cominciamo dalla politica.\n\n"
                "Il governo ha presentato un disegno di legge.\n",
            )
        panel.deleteLater()
        app.processEvents()

    def test_export_text_keeps_the_chapter_division(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication
        from ui.pipeline_controller import PipelineController
        from ui.sleepy_panel import SleepyPanel

        app = QApplication.instance() or QApplication([])
        panel = SleepyPanel(PipelineController())
        dubbing = panel._dubbing
        with tempfile.TemporaryDirectory() as folder:
            project = create_episode(folder, "Notiziario")
            panel._project = project
            dubbing._import_narration(
                "Cominciamo dalla politica di oggi.\n\n"
                "Il governo ha presentato un disegno di legge.\n\n"
                "La chiusura parte dal voto in aula.\n\n"
                "Il commento finale resta per ultimo."
            )
            dubbing._split_chapter_at(3, "Chiusura")
            dubbing.move_paragraph(4, -1)
            dubbing.export_text()
            exported = Path(
                os.path.join(project, "output", "Notiziario_narration.txt")
            ).read_text(encoding="utf-8")
            self.assertEqual(
                exported,
                "Chapter 1\n\n"
                "Cominciamo dalla politica di oggi.\n\n"
                "Il governo ha presentato un disegno di legge.\n\n"
                "Chiusura\n\n"
                "Il commento finale resta per ultimo.\n\n"
                "La chiusura parte dal voto in aula.\n",
            )
            self.assertEqual(dubbing._chapters[0]["scene_ids"], [1, 2])
            self.assertEqual(dubbing._chapters[1]["scene_ids"], [4, 3])
        panel.deleteLater()
        app.processEvents()

    def test_export_word_keeps_the_chapter_division(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from unittest.mock import patch
        from docx import Document
        from PyQt6.QtWidgets import QApplication
        import ui.sleepy_dubbing as sleepy_dubbing
        from ui.pipeline_controller import PipelineController
        from ui.sleepy_panel import SleepyPanel

        app = QApplication.instance() or QApplication([])
        panel = SleepyPanel(PipelineController())
        dubbing = panel._dubbing
        with tempfile.TemporaryDirectory() as folder:
            project = create_episode(folder, "Notiziario")
            panel._project = project
            dubbing._import_narration(
                "Cominciamo dalla politica di oggi.\n\n"
                "Il governo ha presentato un disegno di legge.\n\n"
                "La chiusura parte dal voto in aula.\n\n"
                "Il commento finale resta per ultimo."
            )
            dubbing._split_chapter_at(3, "Chiusura")
            dubbing.move_paragraph(4, -1)
            with patch.object(sleepy_dubbing.QMessageBox, "exec", return_value=0):
                dubbing.export_word()
            exported = os.path.join(project, "output", "Notiziario_dubbing.docx")
            document = Document(exported)
            self.assertEqual(
                [(paragraph.style.name, paragraph.text) for paragraph in document.paragraphs],
                [
                    ("Heading 1", "Notiziario"),
                    ("Heading 2", "Chapter 1"),
                    ("Normal", "Cominciamo dalla politica di oggi."),
                    ("Normal", "Il governo ha presentato un disegno di legge."),
                    ("Heading 2", "Chiusura"),
                    ("Normal", "Il commento finale resta per ultimo."),
                    ("Normal", "La chiusura parte dal voto in aula."),
                ],
            )
            self.assertEqual(dubbing._chapters[0]["scene_ids"], [1, 2])
            self.assertEqual(dubbing._chapters[1]["scene_ids"], [4, 3])
        panel.deleteLater()
        app.processEvents()

    def test_export_audio_writes_one_file_per_chapter(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        import subprocess
        from unittest.mock import patch
        from PyQt6.QtWidgets import QApplication
        import ui.sleepy_dubbing as sleepy_dubbing
        from ui.pipeline_controller import PipelineController
        from ui.sleepy_dubbing import _audio_seconds
        from ui.sleepy_panel import SleepyPanel

        def _tone(path, seconds):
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

        app = QApplication.instance() or QApplication([])
        panel = SleepyPanel(PipelineController())
        dubbing = panel._dubbing
        with tempfile.TemporaryDirectory() as folder:
            project = create_episode(folder, "Notiziario")
            panel._project = project
            dubbing._import_narration(
                "Cominciamo dalla politica di oggi.\n\n"
                "Il governo ha presentato un disegno di legge.\n\n"
                "La chiusura parte dal voto in aula.\n\n"
                "Il commento finale resta per ultimo."
            )
            dubbing._split_chapter_at(3, "Chiusura")
            dubbing.move_paragraph(4, -1)
            audio = os.path.join(project, "output", "audio")
            os.makedirs(audio, exist_ok=True)
            lengths = {1: 0.30, 2: 0.30, 3: 0.30, 4: 0.80}
            for scene_id, seconds in lengths.items():
                _tone(os.path.join(audio, f"scene_{scene_id:03d}.mp3"), seconds)
                spoken = dubbing._editors[scene_id].toPlainText().strip()
                dubbing._spoken[scene_id] = spoken
                dubbing._spoken_voice[scene_id] = "Italian"
                dubbing._has_record[scene_id] = True
                dubbing._dirty[scene_id] = False
            with patch.object(sleepy_dubbing.QMessageBox, "exec", return_value=0):
                dubbing.export_audio()
            chapter_dir = os.path.join(project, "output", "chapters")
            first = os.path.join(chapter_dir, "01_Chapter_1.mp3")
            second = os.path.join(chapter_dir, "02_Chiusura.mp3")
            self.assertTrue(os.path.isfile(first))
            self.assertTrue(os.path.isfile(second))
            self.assertEqual(
                sorted(name for name in os.listdir(chapter_dir) if name.endswith(".mp3")),
                ["01_Chapter_1.mp3", "02_Chiusura.mp3"],
            )
            pause = dubbing._paragraph_pause_ms() / 1000.0
            self.assertAlmostEqual(_audio_seconds(first), 0.30 + pause + 0.30, delta=0.20)
            self.assertAlmostEqual(_audio_seconds(second), 0.80 + pause + 0.30, delta=0.20)
            self.assertGreater(_audio_seconds(second), _audio_seconds(first))
            os.remove(os.path.join(audio, "scene_003.mp3"))
            with patch.object(sleepy_dubbing.QMessageBox, "warning", return_value=0) as warned:
                dubbing.export_audio()
            self.assertTrue(warned.called)
            self.assertIn("3", warned.call_args[0][2])
        panel.deleteLater()
        app.processEvents()

    def test_dubbing_chapters_and_paragraph_status(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        import yaml
        from PyQt6.QtWidgets import QApplication
        from ui.pipeline_controller import PipelineController
        from ui.sleepy_dubbing import assign_chapters, chapter_mark, paragraph_dub_state
        from ui.sleepy_panel import SleepyPanel

        self.assertEqual(
            paragraph_dub_state(
                has_audio=False, text="Ciao", spoken=None, has_record=False,
            ),
            "not_dubbed",
        )
        self.assertEqual(
            paragraph_dub_state(
                has_audio=True, text="Ciao", spoken="Ciao", has_record=True,
            ),
            "dubbed",
        )
        self.assertEqual(
            paragraph_dub_state(
                has_audio=True, text="Ciao a tutti", spoken="Ciao", has_record=True,
            ),
            "to_redub",
        )
        self.assertEqual(chapter_mark(["dubbed", "dubbed"]), ("✓", "#22C55E"))
        self.assertEqual(chapter_mark(["dubbed", "not_dubbed"]), ("●", "#3B82F6"))
        self.assertEqual(chapter_mark(["dubbed", "to_redub"]), ("●", "#F59E0B"))
        chapters = assign_chapters([1, 2, 3, 4], [
            {"title": "Opening", "scene_ids": [1, 2]},
            {"title": "Close", "scene_ids": [9]},
        ])
        self.assertEqual(chapters[0]["scene_ids"], [1, 2])
        self.assertEqual(chapters[1]["title"], "Close")
        self.assertEqual(chapters[1]["scene_ids"], [3, 4])

        app = QApplication.instance() or QApplication([])
        panel = SleepyPanel(PipelineController())
        dubbing = panel._dubbing
        with tempfile.TemporaryDirectory() as folder:
            os.makedirs(os.path.join(folder, "output"))
            Path(os.path.join(folder, "output", "scenes.yaml")).write_text(
                "scenes:\n"
                "- {id: 1, text: First paragraph.}\n"
                "- {id: 2, text: Second paragraph.}\n"
                "- {id: 3, text: Third paragraph.}\n"
                "- {id: 4, text: Closing paragraph.}\n",
                encoding="utf-8",
            )
            panel._project = folder
            from PyQt6.QtCore import qInstallMessageHandler
            parse_errors = []

            def _capture_style_error(mode, context, message):
                if "parse stylesheet" in str(message).lower():
                    parse_errors.append(str(message))

            previous_handler = qInstallMessageHandler(_capture_style_error)
            try:
                dubbing.load_from_scenes()
                app.processEvents()
            finally:
                qInstallMessageHandler(previous_handler)
            self.assertEqual(parse_errors, [])
            preview_style = dubbing._preview_buttons[1].styleSheet()
            self.assertNotIn("}}", preview_style)
            self.assertEqual([chapter["title"] for chapter in dubbing._chapters], ["Chapter 1"])
            self.assertEqual(dubbing._chapter_list.count(), 1)
            self.assertIn("#3B82F6", preview_style)
            blue_icon = dubbing._preview_buttons[1].icon().pixmap(27, 24).toImage()
            self.assertFalse(blue_icon.isNull())
            self.assertEqual(blue_icon.pixelColor(4, 12).name().upper(), "#3B82F6")
            self.assertEqual(blue_icon.pixelColor(0, 0).name().upper(), "#F0F8FF")
            dubbing._split_chapter_at(3, "Chiusura")
            app.processEvents()
            self.assertEqual(
                [chapter["title"] for chapter in dubbing._chapters],
                ["Chapter 1", "Chiusura"],
            )
            self.assertEqual(dubbing._chapters[0]["scene_ids"], [1, 2])
            self.assertEqual(dubbing._chapters[1]["scene_ids"], [3, 4])
            self.assertTrue(dubbing._cards[1].isHidden())
            self.assertFalse(dubbing._cards[3].isHidden())
            self.assertEqual(dubbing._chapter_title.text(), "Chiusura")

            audio = os.path.join(folder, "output", "audio")
            os.makedirs(audio, exist_ok=True)
            Path(os.path.join(audio, "scene_003.mp3")).write_bytes(b"not empty")
            spoken = dubbing._editors[3].toPlainText().strip()
            dubbing._spoken[3] = spoken
            dubbing._spoken_voice[3] = "Italian"
            dubbing._has_record[3] = True
            dubbing._dirty[3] = False
            dubbing._apply_card_state(3)
            self.assertIn("#22C55E", dubbing._preview_buttons[3].styleSheet())
            green_icon = dubbing._preview_buttons[3].icon().pixmap(27, 24).toImage()
            self.assertEqual(green_icon.pixelColor(4, 12).name().upper(), "#22C55E")
            started = []
            dubbing._start_voice = lambda *args, **kwargs: started.append(True)
            dubbing.preview_segment(3)
            self.assertEqual(started, [])
            self.assertIn("Playing paragraph 3", dubbing._status.text())
            dubbing._editors[3].setPlainText(spoken + " changed")
            app.processEvents()
            self.assertIn("#F59E0B", dubbing._preview_buttons[3].styleSheet())
            orange_icon = dubbing._preview_buttons[3].icon().pixmap(27, 24).toImage()
            self.assertEqual(orange_icon.pixelColor(4, 12).name().upper(), "#F59E0B")
            self.assertEqual(dubbing._preview_buttons[3].text(), "")
            self.assertTrue(dubbing.save(quiet=True))
            dubbing.load_from_scenes()
            app.processEvents()
            self.assertEqual(dubbing._chapters[1]["title"], "Chiusura")
            self.assertEqual(dubbing._spoken[3], spoken)
            self.assertIn("#F59E0B", dubbing._preview_buttons[3].styleSheet())
            saved = yaml.safe_load(
                Path(os.path.join(folder, "output", "dubbing.yaml")).read_text(encoding="utf-8")
            )
            self.assertEqual(saved[3]["spoken"], spoken)
            self.assertNotEqual(saved[3]["dubbed"].strip(), spoken)
            dubbing.preview_segment(3)
            self.assertEqual(started, [True])
        panel.deleteLater()
        app.processEvents()

    def test_a_redub_marks_only_the_text_that_was_sent(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication
        from ui.pipeline_controller import PipelineController
        from ui.sleepy_panel import SleepyPanel

        app = QApplication.instance() or QApplication([])
        panel = SleepyPanel(PipelineController())
        dubbing = panel._dubbing
        with tempfile.TemporaryDirectory() as folder:
            os.makedirs(os.path.join(folder, "output", "audio"), exist_ok=True)
            Path(os.path.join(folder, "output", "scenes.yaml")).write_text(
                "scenes:\n- {id: 1, text: Prima versione del paragrafo.}\n",
                encoding="utf-8",
            )
            Path(os.path.join(folder, "output", "audio", "scene_001.mp3")).write_bytes(b"old")
            panel._project = folder
            dubbing.load_from_scenes()
            sent = "Prima versione del paragrafo con la prima modifica."
            dubbing._editors[1].setPlainText(sent)
            dubbing._sent_text = {1: sent}
            dubbing._on_scene_ready(1)
            self.assertEqual(dubbing._spoken[1], sent)
            self.assertIn("#22C55E", dubbing._preview_buttons[1].styleSheet())
            dubbing._editors[1].setPlainText(sent + " E un'altra frase.")
            self.assertIn("#F59E0B", dubbing._preview_buttons[1].styleSheet())
            later = sent + " E un'altra frase."
            dubbing._sent_text = {1: later}
            Path(os.path.join(folder, "output", "audio", "scene_001.mp3")).write_bytes(b"new")
            dubbing._on_scene_ready(1)
            self.assertEqual(dubbing._spoken[1], later)
            self.assertIn("#22C55E", dubbing._preview_buttons[1].styleSheet())
        panel.deleteLater()
        app.processEvents()

    def test_selecting_a_two_line_paragraph_keeps_both_lines_editable(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication
        from ui.pipeline_controller import PipelineController
        from ui.sleepy_panel import SleepyPanel

        app = QApplication.instance() or QApplication([])
        panel = SleepyPanel(PipelineController())
        dubbing = panel._dubbing
        with tempfile.TemporaryDirectory() as folder:
            os.makedirs(os.path.join(folder, "output"), exist_ok=True)
            Path(os.path.join(folder, "output", "scenes.yaml")).write_text(
                "scenes:\n"
                "- {id: 1, text: A short first paragraph.}\n"
                '- {id: 2, text: "Prima riga del paragrafo.\\nSeconda riga da modificare."}\n',
                encoding="utf-8",
            )
            panel._project = folder
            panel.resize(1100, 700)
            panel.show()
            dubbing.load_from_scenes()
            app.processEvents()
            self.assertEqual(dubbing._selected_sid, 1)
            self.assertTrue(dubbing._tool_rows[2].isHidden())
            dubbing._select_scene(2)
            app.processEvents()
            editor = dubbing._editors[2]
            tools = dubbing._tool_rows[2]
            card = dubbing._cards[2]
            self.assertFalse(tools.isHidden())
            self.assertEqual(editor.document().blockCount(), 2)
            self.assertGreater(editor.height(), 48)
            self.assertGreaterEqual(tools.height(), 20)
            self.assertEqual(editor.verticalScrollBar().value(), 0)
            self.assertGreater(tools.geometry().top(), editor.geometry().bottom())
            self.assertGreaterEqual(card.minimumHeight(), editor.height() + tools.height())
        panel.deleteLater()
        app.processEvents()

    def test_paragraph_tools_add_delete_and_merge(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        import yaml
        from PyQt6.QtWidgets import QApplication, QPushButton
        from ui.pipeline_controller import PipelineController
        from ui.sleepy_panel import SleepyPanel

        app = QApplication.instance() or QApplication([])
        panel = SleepyPanel(PipelineController())
        dubbing = panel._dubbing
        with tempfile.TemporaryDirectory() as folder:
            audio = os.path.join(folder, "output", "audio")
            os.makedirs(audio, exist_ok=True)
            Path(os.path.join(folder, "output", "scenes.yaml")).write_text(
                "scenes:\n"
                "- {id: 1, text: Prima frase.}\n"
                "- {id: 2, text: Seconda frase.}\n"
                "- {id: 3, text: Terza frase.}\n",
                encoding="utf-8",
            )
            Path(os.path.join(audio, "scene_002.mp3")).write_bytes(b"spoken")
            panel._project = folder
            dubbing.load_from_scenes()
            self.assertEqual(dubbing._selected_sid, 1)
            self.assertTrue(dubbing._tool_rows[2].isHidden())
            labels = [
                button.text()
                for button in dubbing._tool_rows[1].findChildren(QPushButton)
            ]
            self.assertIn("Add", labels)
            self.assertIn("Delete", labels)
            self.assertIn("Merge", labels)
            self.assertIn("↑", labels)
            self.assertIn("↓", labels)
            self.assertIn("Undo merge", labels)
            self.assertFalse(dubbing._undo_merge_buttons[1].isEnabled())
            dubbing._select_scene(1)
            self.assertFalse(dubbing._tool_rows[1].isHidden())
            self.assertTrue(dubbing._merge_buttons[3].isEnabled() is False)

            kept_editor = dubbing._editors[1]
            kept_card = dubbing._cards[3]
            dubbing.merge_paragraph_with_next(1)
            self.assertEqual(dubbing._scene_order(), [1, 3])
            self.assertEqual(dubbing._editors[1].toPlainText().strip(), "Prima frase. Seconda frase.")
            self.assertIs(dubbing._editors[1], kept_editor)
            self.assertIs(dubbing._cards[3], kept_card)
            self.assertNotIn(2, dubbing._editors)
            self.assertFalse(os.path.isfile(os.path.join(audio, "scene_002.mp3")))

            dubbing.add_paragraph_after(1)
            self.assertEqual(dubbing._scene_order(), [1, 4, 3])
            self.assertEqual(dubbing._editors[4].toPlainText(), "")
            self.assertEqual(dubbing._selected_sid, 4)
            dubbing.load_from_scenes()
            self.assertEqual(dubbing._scene_order(), [1, 4, 3])
            self.assertEqual(dubbing._editors[4].toPlainText().strip(), "")

            dubbing.delete_paragraph(4)
            self.assertEqual(dubbing._scene_order(), [1, 3])
            self.assertNotIn(4, dubbing._editors)
            saved = yaml.safe_load(
                Path(os.path.join(folder, "output", "scenes.yaml")).read_text(encoding="utf-8")
            )
            self.assertEqual([row["id"] for row in saved["scenes"]], [1, 3])
            self.assertEqual(saved["scenes"][0]["text"], "Prima frase. Seconda frase.")
            dubbing.merge_paragraph_with_next(3)
            self.assertEqual(dubbing._scene_order(), [1, 3])
            self.assertIn("no following paragraph", dubbing._status.text())
        panel.deleteLater()
        app.processEvents()

    def test_ctrl_enter_splits_a_paragraph_at_the_cursor(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        import yaml
        from PyQt6.QtCore import Qt
        from PyQt6.QtGui import QTextCursor
        from PyQt6.QtTest import QTest
        from PyQt6.QtWidgets import QApplication
        from ui.pipeline_controller import PipelineController
        from ui.sleepy_panel import SleepyPanel

        app = QApplication.instance() or QApplication([])
        panel = SleepyPanel(PipelineController())
        dubbing = panel._dubbing
        with tempfile.TemporaryDirectory() as folder:
            audio = os.path.join(folder, "output", "audio")
            os.makedirs(audio, exist_ok=True)
            Path(os.path.join(folder, "output", "scenes.yaml")).write_text(
                "scenes:\n"
                "- {id: 1, text: Prima parte. Seconda parte.}\n"
                "- {id: 2, text: Terza frase.}\n",
                encoding="utf-8",
            )
            Path(os.path.join(audio, "scene_001.mp3")).write_bytes(b"spoken")
            Path(os.path.join(folder, "output", "dubbing.yaml")).write_text(
                "1:\n"
                "  original: Prima parte. Seconda parte.\n"
                "  dubbed: Prima parte. Seconda parte.\n"
                "  spoken: Prima parte. Seconda parte.\n"
                "  spoken_voice: Italian\n",
                encoding="utf-8",
            )
            panel._project = folder
            panel.resize(1100, 700)
            panel.show()
            dubbing.load_from_scenes()
            app.processEvents()
            dubbing._select_scene(1)
            editor = dubbing._editors[1]
            editor.setFocus()
            app.processEvents()
            cursor = editor.textCursor()
            cursor.setPosition(0)
            editor.setTextCursor(cursor)
            QTest.keyClick(editor, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
            app.processEvents()
            self.assertEqual(dubbing._scene_order(), [1, 2])
            self.assertEqual(
                dubbing._editors[1].toPlainText().strip(),
                "Prima parte. Seconda parte.",
            )
            self.assertIn("inside the paragraph", dubbing._status.text())

            editor = dubbing._editors[1]
            editor.setFocus()
            cursor = editor.textCursor()
            cursor.setPosition(len("Prima parte. "))
            editor.setTextCursor(cursor)
            kept_editor = dubbing._editors[2]
            QTest.keyClick(editor, Qt.Key.Key_Return, Qt.KeyboardModifier.ControlModifier)
            app.processEvents()
            self.assertEqual(dubbing._scene_order(), [1, 3, 2])
            self.assertIs(dubbing._editors[2], kept_editor)
            self.assertEqual(dubbing._editors[1].toPlainText().strip(), "Prima parte.")
            self.assertEqual(dubbing._editors[3].toPlainText().strip(), "Seconda parte.")
            self.assertEqual(dubbing._editors[2].toPlainText().strip(), "Terza frase.")
            self.assertEqual(dubbing._selected_sid, 3)
            self.assertTrue(os.path.isfile(os.path.join(audio, "scene_001.mp3")))
            self.assertEqual(dubbing._state(1), "to_redub")
            self.assertEqual(dubbing._state(3), "not_dubbed")
            saved = yaml.safe_load(
                Path(os.path.join(folder, "output", "scenes.yaml")).read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual([row["id"] for row in saved["scenes"]], [1, 3, 2])
            self.assertEqual(saved["scenes"][0]["text"], "Prima parte.")
            self.assertEqual(saved["scenes"][1]["text"], "Seconda parte.")
            chapters = yaml.safe_load(
                Path(os.path.join(folder, "output", "chapters.yaml")).read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual(chapters["chapters"][0]["scene_ids"], [1, 3, 2])

            editor = dubbing._editors[1]
            editor.setFocus()
            cursor = editor.textCursor()
            cursor.movePosition(QTextCursor.MoveOperation.End)
            editor.setTextCursor(cursor)
            QTest.keyClick(editor, Qt.Key.Key_Enter, Qt.KeyboardModifier.ControlModifier)
            app.processEvents()
            self.assertEqual(dubbing._scene_order(), [1, 3, 2])
            self.assertEqual(dubbing._editors[1].toPlainText().strip(), "Prima parte.")
        panel.deleteLater()
        app.processEvents()

    def test_ctrl_a_resets_text_size_in_the_current_chapter(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtCore import Qt
        from PyQt6.QtGui import QShortcut
        from PyQt6.QtTest import QTest
        from PyQt6.QtWidgets import QApplication, QLabel
        from ui.pipeline_controller import PipelineController
        from ui.sleepy_panel import SleepyPanel

        app = QApplication.instance() or QApplication([])
        panel = SleepyPanel(PipelineController())
        dubbing = panel._dubbing
        self.assertTrue(any(
            shortcut.key().toString() == "Ctrl+A"
            for shortcut in dubbing.findChildren(QShortcut)
        ))
        with tempfile.TemporaryDirectory() as folder:
            Path(os.path.join(folder, "output")).mkdir(parents=True)
            Path(os.path.join(folder, "output", "scenes.yaml")).write_text(
                "scenes:\n"
                "- {id: 1, text: Prima frase.}\n"
                "- {id: 2, text: Seconda frase.}\n"
                "- {id: 3, text: Terza frase.}\n",
                encoding="utf-8",
            )
            panel._project = folder
            panel.resize(1100, 700)
            panel.show()
            dubbing.load_from_scenes()
            app.processEvents()
            dubbing._split_chapter_at(3, "Chiusura")
            dubbing._show_chapter(0)
            dubbing._size_sliders[1].setValue(24)
            dubbing._size_sliders[2].setValue(28)
            dubbing._size_sliders[3].setValue(30)
            self.assertEqual(dubbing._size_sliders[1].value(), 24)
            editor = dubbing._editors[1]
            editor.setFocus()
            app.processEvents()
            QTest.keyClick(editor, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
            app.processEvents()
            self.assertEqual(dubbing._size_sliders[1].value(), 17)
            self.assertEqual(dubbing._size_sliders[2].value(), 17)
            self.assertEqual(dubbing._size_sliders[3].value(), 30)
            dubbing._select_scene(1)
            size_title = next(
                label
                for label in dubbing._tool_rows[1].findChildren(QLabel)
                if label.text() == "Text size:"
            )
            dubbing._size_sliders[1].setValue(22)
            QTest.mouseClick(size_title, Qt.MouseButton.LeftButton)
            app.processEvents()
            self.assertEqual(dubbing._size_sliders[1].value(), 17)
            dubbing._open_find()
            dubbing._find_input.setText("frase")
            dubbing._find_input.setFocus()
            app.processEvents()
            QTest.keyClick(dubbing._find_input, Qt.Key.Key_A, Qt.KeyboardModifier.ControlModifier)
            app.processEvents()
            self.assertEqual(dubbing._find_input.selectedText(), "frase")
            self.assertEqual(dubbing._size_sliders[3].value(), 30)
        panel.deleteLater()
        app.processEvents()

    def test_play_button_returns_to_play_after_edit_if_audio_stops(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        import subprocess
        from PyQt6.QtCore import QUrl
        from PyQt6.QtTest import QTest
        from PyQt6.QtWidgets import QApplication
        from ui.pipeline_controller import PipelineController
        from ui.sleepy_panel import SleepyPanel

        app = QApplication.instance() or QApplication([])
        panel = SleepyPanel(PipelineController())
        dubbing = panel._dubbing
        with tempfile.TemporaryDirectory() as folder:
            audio = os.path.join(folder, "output", "audio")
            os.makedirs(audio, exist_ok=True)
            for name in ("scene_001.mp3", "scene_002.mp3"):
                subprocess.run(
                    [
                        "ffmpeg", "-y", "-f", "lavfi",
                        "-i", "sine=frequency=440:duration=1.2",
                        "-q:a", "9", os.path.join(audio, name),
                    ],
                    check=True,
                    capture_output=True,
                )
            Path(os.path.join(folder, "output", "scenes.yaml")).write_text(
                "scenes:\n"
                "- {id: 1, text: Prima frase.}\n"
                "- {id: 2, text: Seconda frase.}\n",
                encoding="utf-8",
            )
            Path(os.path.join(folder, "output", "dubbing.yaml")).write_text(
                "1:\n"
                "  original: Prima frase.\n"
                "  dubbed: Prima frase.\n"
                "  spoken: Prima frase.\n"
                "  spoken_voice: Italian\n"
                "2:\n"
                "  original: Seconda frase.\n"
                "  dubbed: Seconda frase.\n"
                "  spoken: Seconda frase.\n"
                "  spoken_voice: Italian\n",
                encoding="utf-8",
            )
            panel._project = folder
            panel.resize(1100, 700)
            panel.show()
            dubbing.load_from_scenes()
            app.processEvents()
            dubbing._select_scene(1)
            dubbing.play_from_current()
            QTest.qWait(250)
            app.processEvents()
            self.assertEqual(dubbing._play_btn.text(), "⏹ Stop")
            editor = dubbing._editors[1]
            editor.setFocus()
            editor.insertPlainText(" x")
            app.processEvents()
            self.assertEqual(dubbing._play_btn.text(), "⏹ Stop")
            player = dubbing._full_player
            try:
                player.playbackStateChanged.disconnect(dubbing._on_playback_state)
            except Exception:
                pass
            dubbing._pause_timer.stop()
            player.stop()
            editor.insertPlainText("y")
            app.processEvents()
            QTest.qWait(120)
            app.processEvents()
            self.assertEqual(dubbing._play_btn.text(), "▶ Play")
            self.assertEqual(dubbing._play_queue, [])
            dubbing.play_from_current()
            QTest.qWait(250)
            app.processEvents()
            self.assertEqual(dubbing._play_btn.text(), "⏹ Stop")
            dubbing.stop_playback()
            if dubbing._full_player is not None:
                dubbing._full_player.stop()
                dubbing._full_player.setSource(QUrl())
            app.processEvents()
        panel.deleteLater()
        app.processEvents()

    def test_dictionary_word_ignores_a_following_quote(self):
        from ui.sleepy_dubbing import dictionary_word

        self.assertEqual(dictionary_word("Mazzoni"), "Mazzoni")
        self.assertEqual(dictionary_word('Mazzoni"'), "Mazzoni")
        self.assertEqual(dictionary_word("Mazzoni»"), "Mazzoni")
        self.assertEqual(dictionary_word("«Mazzoni»"), "Mazzoni")
        self.assertEqual(dictionary_word('"Mazzoni"'), "Mazzoni")
        self.assertEqual(dictionary_word("l'ora"), "l'ora")
        self.assertEqual(dictionary_word("Mazzoni Rossi"), "")

        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtGui import QTextCursor
        from PyQt6.QtWidgets import QApplication, QPlainTextEdit

        app = QApplication.instance() or QApplication([])
        editor = QPlainTextEdit()
        editor.setPlainText("Disse «Mazzoni» ieri.")
        cursor = QTextCursor(editor.document())
        cursor.setPosition(editor.toPlainText().index("Mazzoni") + 2)
        cursor.select(QTextCursor.SelectionType.WordUnderCursor)
        self.assertEqual(cursor.selectedText(), "«Mazzoni»")
        self.assertEqual(dictionary_word(cursor.selectedText()), "Mazzoni")
        editor.setPlainText('Disse "Mazzoni" ieri.')
        cursor = editor.textCursor()
        start = editor.toPlainText().index("Mazzoni")
        cursor.setPosition(start)
        cursor.setPosition(start + len('Mazzoni"'), QTextCursor.MoveMode.KeepAnchor)
        self.assertEqual(cursor.selectedText(), 'Mazzoni"')
        self.assertEqual(dictionary_word(cursor.selectedText()), "Mazzoni")
        editor.deleteLater()
        app.processEvents()

    def test_leaving_a_paragraph_editor_saves_the_modified_text(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        import yaml
        from PyQt6.QtWidgets import QApplication
        from ui.pipeline_controller import PipelineController
        from ui.sleepy_panel import SleepyPanel

        app = QApplication.instance() or QApplication([])
        panel = SleepyPanel(PipelineController())
        dubbing = panel._dubbing
        with tempfile.TemporaryDirectory() as folder:
            os.makedirs(os.path.join(folder, "output"), exist_ok=True)
            Path(os.path.join(folder, "output", "scenes.yaml")).write_text(
                "scenes:\n"
                "- {id: 1, text: Prima frase.}\n"
                "- {id: 2, text: Seconda frase.}\n",
                encoding="utf-8",
            )
            panel._project = folder
            panel.resize(1100, 700)
            panel.show()
            dubbing.load_from_scenes()
            app.processEvents()
            dubbing.save(quiet=True)
            editor = dubbing._editors[1]
            editor.setFocus()
            app.processEvents()
            editor.setPlainText("Prima frase modificata.")
            app.processEvents()
            self.assertTrue(dubbing._has_unsaved)
            before = yaml.safe_load(
                Path(os.path.join(folder, "output", "dubbing.yaml")).read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual(before[1]["dubbed"], "Prima frase.")
            editor.clearFocus()
            app.processEvents()
            self.assertFalse(dubbing._has_unsaved)
            saved = yaml.safe_load(
                Path(os.path.join(folder, "output", "dubbing.yaml")).read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual(saved[1]["dubbed"], "Prima frase modificata.")
            self.assertEqual(saved[2]["dubbed"], "Seconda frase.")
            dubbing.load_from_scenes()
            self.assertEqual(
                dubbing._editors[1].toPlainText().strip(),
                "Prima frase modificata.",
            )
        panel.deleteLater()
        app.processEvents()

    def test_new_chapter_keeps_the_current_paragraphs(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        import yaml
        from unittest.mock import patch
        from PyQt6.QtWidgets import QApplication
        from ui.pipeline_controller import PipelineController
        from ui.sleepy_panel import SleepyPanel

        app = QApplication.instance() or QApplication([])
        panel = SleepyPanel(PipelineController())
        dubbing = panel._dubbing
        self.assertIn("stay where they are", dubbing._add_chapter_btn.toolTip())
        with tempfile.TemporaryDirectory() as folder:
            os.makedirs(os.path.join(folder, "output", "audio"), exist_ok=True)
            Path(os.path.join(folder, "output", "scenes.yaml")).write_text(
                "scenes:\n"
                "- {id: 1, text: Prima frase.}\n"
                "- {id: 2, text: Seconda frase.}\n"
                "- {id: 3, text: Terza frase.}\n",
                encoding="utf-8",
            )
            panel._project = folder
            dubbing.load_from_scenes()
            dubbing._select_scene(2)
            self.assertEqual(dubbing._selected_sid, 2)
            with patch(
                "ui.sleepy_dubbing.QInputDialog.getText",
                return_value=("Nuovo", True),
            ):
                dubbing._prompt_new_chapter()
            self.assertEqual(
                [chapter["title"] for chapter in dubbing._chapters],
                ["Chapter 1", "Nuovo"],
            )
            self.assertEqual(dubbing._chapters[0]["scene_ids"], [1, 2, 3])
            self.assertEqual(dubbing._chapters[1]["scene_ids"], [])
            self.assertEqual(dubbing._editors[1].toPlainText(), "Prima frase.")
            self.assertEqual(dubbing._editors[2].toPlainText(), "Seconda frase.")
            self.assertEqual(dubbing._editors[3].toPlainText(), "Terza frase.")
            self.assertEqual(dubbing._chapter_title.text(), "Nuovo")
            saved = yaml.safe_load(
                Path(os.path.join(folder, "output", "chapters.yaml")).read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual(saved["chapters"][0]["scene_ids"], [1, 2, 3])
            self.assertEqual(saved["chapters"][1]["scene_ids"], [])
            dubbing.load_from_scenes()
            self.assertEqual(dubbing._chapters[0]["scene_ids"], [1, 2, 3])
            self.assertEqual(dubbing._chapters[1]["title"], "Nuovo")
            self.assertEqual(dubbing._chapters[1]["scene_ids"], [])
            self.assertEqual(dubbing._scene_order(), [1, 2, 3])
        panel.deleteLater()
        app.processEvents()

    def test_paragraph_arrows_move_within_and_across_chapters(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        import yaml
        from PyQt6.QtWidgets import QApplication, QPushButton
        from ui.pipeline_controller import PipelineController
        from ui.sleepy_panel import SleepyPanel

        app = QApplication.instance() or QApplication([])
        panel = SleepyPanel(PipelineController())
        dubbing = panel._dubbing
        with tempfile.TemporaryDirectory() as folder:
            audio = os.path.join(folder, "output", "audio")
            os.makedirs(audio, exist_ok=True)
            Path(os.path.join(folder, "output", "scenes.yaml")).write_text(
                "scenes:\n"
                "- {id: 1, text: Prima frase.}\n"
                "- {id: 2, text: Seconda frase.}\n"
                "- {id: 3, text: Terza frase.}\n"
                "- {id: 4, text: Quarta frase.}\n",
                encoding="utf-8",
            )
            Path(os.path.join(audio, "scene_002.mp3")).write_bytes(b"keep-audio")
            panel._project = folder
            dubbing.load_from_scenes()
            layout = dubbing._tool_rows[1].layout()
            texts = []
            for index in range(layout.count()):
                widget = layout.itemAt(index).widget()
                if isinstance(widget, QPushButton):
                    texts.append(widget.text())
            merge_at = texts.index("Merge")
            self.assertEqual(texts[merge_at + 1:merge_at + 3], ["↑", "↓"])
            self.assertGreaterEqual(dubbing._up_buttons[1].width(), 36)
            self.assertGreaterEqual(dubbing._up_buttons[1].height(), 36)
            self.assertGreaterEqual(dubbing._down_buttons[1].width(), 36)
            self.assertGreaterEqual(dubbing._down_buttons[1].height(), 36)
            self.assertFalse(dubbing._up_buttons[1].isEnabled())
            self.assertTrue(dubbing._down_buttons[1].isEnabled())
            self.assertTrue(dubbing._up_buttons[4].isEnabled())
            self.assertFalse(dubbing._down_buttons[4].isEnabled())

            dubbing.move_paragraph(2, -1)
            self.assertEqual(dubbing._scene_order(), [2, 1, 3, 4])
            self.assertEqual(dubbing._selected_sid, 2)
            dubbing.move_paragraph(2, 1)
            self.assertEqual(dubbing._scene_order(), [1, 2, 3, 4])
            dubbing.move_paragraph(3, 1)
            self.assertEqual(dubbing._chapters[0]["scene_ids"], [1, 2, 4, 3])
            self.assertEqual(
                Path(os.path.join(audio, "scene_002.mp3")).read_bytes(),
                b"keep-audio",
            )
            dubbing.move_paragraph(1, -1)
            self.assertEqual(dubbing._scene_order(), [1, 2, 4, 3])
            self.assertIn("already first", dubbing._status.text())
            dubbing.move_paragraph(3, 1)
            self.assertEqual(dubbing._scene_order(), [1, 2, 4, 3])
            self.assertIn("already last", dubbing._status.text())

            dubbing._split_chapter_at(4, "Chiusura")
            self.assertEqual(dubbing._chapters[0]["scene_ids"], [1, 2])
            self.assertEqual(dubbing._chapters[1]["scene_ids"], [4, 3])
            dubbing._show_chapter(0)
            dubbing.move_paragraph(2, 1)
            self.assertEqual(dubbing._chapters[0]["scene_ids"], [1])
            self.assertEqual(dubbing._chapters[1]["scene_ids"], [2, 4, 3])
            self.assertEqual(dubbing._chapter_index, 1)
            self.assertEqual(dubbing._selected_sid, 2)
            dubbing.move_paragraph(2, -1)
            self.assertEqual(dubbing._chapters[0]["scene_ids"], [1, 2])
            self.assertEqual(dubbing._chapters[1]["scene_ids"], [4, 3])
            self.assertEqual(dubbing._chapter_index, 0)
            saved = yaml.safe_load(
                Path(os.path.join(folder, "output", "scenes.yaml")).read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual([row["id"] for row in saved["scenes"]], [1, 2, 4, 3])
            dubbing.load_from_scenes()
            self.assertEqual(dubbing._chapters[0]["scene_ids"], [1, 2])
            self.assertEqual(dubbing._chapters[1]["scene_ids"], [4, 3])
            self.assertEqual(dubbing._scene_order(), [1, 2, 4, 3])
            self.assertTrue(os.path.isfile(os.path.join(audio, "scene_002.mp3")))

            dubbing._show_chapter(1)
            dubbing._add_empty_chapter("Vuoto")
            self.assertEqual(dubbing._chapters[1]["scene_ids"], [4, 3])
            self.assertEqual(dubbing._chapters[2]["title"], "Vuoto")
            self.assertEqual(dubbing._chapters[2]["scene_ids"], [])
            dubbing._show_chapter(1)
            dubbing.move_paragraph(3, 1)
            self.assertEqual(dubbing._chapters[1]["scene_ids"], [4])
            self.assertEqual(dubbing._chapters[2]["scene_ids"], [3])
            self.assertEqual(dubbing._chapter_index, 2)
        panel.deleteLater()
        app.processEvents()

    def test_undo_merge_restores_both_paragraphs_and_audio(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        import yaml
        from PyQt6.QtWidgets import QApplication
        from ui.pipeline_controller import PipelineController
        from ui.sleepy_panel import SleepyPanel

        app = QApplication.instance() or QApplication([])
        panel = SleepyPanel(PipelineController())
        dubbing = panel._dubbing
        with tempfile.TemporaryDirectory() as folder:
            audio = os.path.join(folder, "output", "audio")
            os.makedirs(audio, exist_ok=True)
            Path(os.path.join(folder, "output", "scenes.yaml")).write_text(
                "scenes:\n"
                "- {id: 1, text: Prima frase.}\n"
                "- {id: 2, text: Seconda frase.}\n"
                "- {id: 3, text: Terza frase.}\n",
                encoding="utf-8",
            )
            Path(os.path.join(audio, "scene_001.mp3")).write_bytes(b"first-audio")
            Path(os.path.join(audio, "scene_002.mp3")).write_bytes(b"second-audio")
            Path(os.path.join(folder, "output", "dubbing.yaml")).write_text(
                "1:\n"
                "  original: Prima frase.\n"
                "  dubbed: Prima frase.\n"
                "  spoken: Prima frase.\n"
                "  spoken_voice: Italian\n"
                "2:\n"
                "  original: Seconda frase.\n"
                "  dubbed: Seconda frase.\n"
                "  spoken: Seconda frase.\n"
                "  spoken_voice: Italian\n"
                "  seed: 17\n",
                encoding="utf-8",
            )
            panel._project = folder
            dubbing.load_from_scenes()
            dubbing._select_scene(1)
            self.assertFalse(dubbing._undo_merge_buttons[1].isEnabled())
            dubbing.merge_paragraph_with_next(1)
            self.assertEqual(dubbing._scene_order(), [1, 3])
            self.assertEqual(
                dubbing._editors[1].toPlainText().strip(),
                "Prima frase. Seconda frase.",
            )
            self.assertNotIn(2, dubbing._editors)
            self.assertFalse(os.path.isfile(os.path.join(audio, "scene_002.mp3")))
            self.assertTrue(dubbing._undo_merge_buttons[1].isEnabled())
            dubbing.add_paragraph_after(1)
            self.assertEqual(dubbing._scene_order(), [1, 4, 3])
            self.assertNotIn(2, dubbing._editors)
            dubbing.delete_paragraph(4)
            self.assertEqual(dubbing._scene_order(), [1, 3])
            dubbing.undo_merge()
            self.assertEqual(dubbing._scene_order(), [1, 2, 3])
            self.assertEqual(dubbing._editors[1].toPlainText().strip(), "Prima frase.")
            self.assertEqual(dubbing._editors[2].toPlainText().strip(), "Seconda frase.")
            self.assertEqual(dubbing._editors[3].toPlainText().strip(), "Terza frase.")
            self.assertEqual(
                Path(os.path.join(audio, "scene_002.mp3")).read_bytes(),
                b"second-audio",
            )
            self.assertEqual(dubbing._spoken.get(2), "Seconda frase.")
            self.assertEqual(dubbing._seeds.get(2), 17)
            self.assertFalse(dubbing._undo_merge_buttons[1].isEnabled())
            saved = yaml.safe_load(
                Path(os.path.join(folder, "output", "scenes.yaml")).read_text(
                    encoding="utf-8"
                )
            )
            self.assertEqual([row["id"] for row in saved["scenes"]], [1, 2, 3])
            self.assertEqual(saved["scenes"][0]["text"], "Prima frase.")
            self.assertEqual(saved["scenes"][1]["text"], "Seconda frase.")
            dubbing.load_from_scenes()
            self.assertEqual(dubbing._scene_order(), [1, 2, 3])
            self.assertEqual(dubbing._editors[2].toPlainText().strip(), "Seconda frase.")
            self.assertTrue(os.path.isfile(os.path.join(audio, "scene_002.mp3")))
        panel.deleteLater()
        app.processEvents()

    def test_replace_keeps_the_old_scene_number_for_the_old_paragraph(self):
        from ui.sleepy_dubbing import place_chapter_scenes

        chapters, scenes, removed = place_chapter_scenes(
            [
                {"title": "Chapter 1", "scene_ids": [1]},
                {"title": "Chapter 2", "scene_ids": [2]},
            ],
            [
                {"id": 1, "text": "Opening paragraph.", "caption": ""},
                {"id": 2, "text": "The whole pasted block.", "caption": ""},
            ],
            1,
            [
                {"text": "First paragraph of the new paste.", "caption": ""},
                {"text": "Second paragraph of the new paste.", "caption": ""},
            ],
            replace=True,
        )
        self.assertEqual(removed, [2])
        self.assertEqual(chapters[0]["scene_ids"], [1])
        self.assertEqual(chapters[1]["scene_ids"], [3, 4])
        self.assertEqual(
            [scene["text"] for scene in scenes],
            [
                "Opening paragraph.",
                "First paragraph of the new paste.",
                "Second paragraph of the new paste.",
            ],
        )
        self.assertNotIn(2, [scene["id"] for scene in scenes])

    def test_paste_adds_to_the_open_chapter_only(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        import yaml
        from PyQt6.QtWidgets import QApplication
        from ui.pipeline_controller import PipelineController
        from ui.sleepy_dubbing import place_chapter_scenes
        from ui.sleepy_panel import SleepyPanel

        chapters, scenes, removed = place_chapter_scenes(
            [
                {"title": "Chapter 1", "scene_ids": [1]},
                {"title": "Chiusura", "scene_ids": []},
            ],
            [{"id": 1, "text": "Opening.", "caption": ""}],
            1,
            [{"text": "Closing line.", "caption": ""}],
            replace=False,
        )
        self.assertEqual(removed, [])
        self.assertEqual(chapters[0]["scene_ids"], [1])
        self.assertEqual(chapters[1]["scene_ids"], [2])
        self.assertEqual(scenes[1]["text"], "Closing line.")

        app = QApplication.instance() or QApplication([])
        panel = SleepyPanel(PipelineController())
        dubbing = panel._dubbing

        def _refuse(_title):
            raise AssertionError("paste asked about another chapter")

        dubbing._ask_chapter_paste = _refuse
        with tempfile.TemporaryDirectory() as folder:
            os.makedirs(os.path.join(folder, "output", "audio"), exist_ok=True)
            Path(os.path.join(folder, "output", "scenes.yaml")).write_text(
                "scenes:\n"
                "- {id: 1, text: Opening paragraph.}\n"
                "- {id: 2, text: Second paragraph.}\n",
                encoding="utf-8",
            )
            Path(os.path.join(folder, "output", "audio", "scene_001.mp3")).write_bytes(b"keep")
            panel._project = folder
            dubbing.load_from_scenes()
            dubbing._split_chapter_at(1, "Chiusura")
            self.assertEqual(dubbing._chapters[1]["scene_ids"], [])
            dubbing._import_narration(
                "Questa è la prima frase della chiusura.\n\n"
                "Questa è la seconda frase della chiusura."
            )
            self.assertEqual(dubbing._editors[1].toPlainText(), "Opening paragraph.")
            self.assertEqual(dubbing._editors[2].toPlainText(), "Second paragraph.")
            self.assertEqual(dubbing._chapters[0]["scene_ids"], [1, 2])
            self.assertEqual(dubbing._chapters[1]["title"], "Chiusura")
            self.assertEqual(dubbing._chapters[1]["scene_ids"], [3, 4])
            self.assertEqual(
                dubbing._editors[3].toPlainText(),
                "Questa è la prima frase della chiusura.",
            )
            self.assertEqual(dubbing._chapter_title.text(), "Chiusura")
            self.assertTrue(os.path.isfile(os.path.join(folder, "output", "audio", "scene_001.mp3")))

            dubbing._ask_chapter_paste = lambda _title: "replace"
            dubbing._show_chapter(0)
            dubbing._import_narration("Questa è la nuova apertura del capitolo.")
            self.assertEqual(dubbing._chapters[1]["scene_ids"], [3, 4])
            self.assertEqual(
                dubbing._editors[3].toPlainText(),
                "Questa è la prima frase della chiusura.",
            )
            self.assertNotIn(1, dubbing._editors)
            self.assertFalse(os.path.isfile(os.path.join(folder, "output", "audio", "scene_001.mp3")))
            opening = [
                scene_id for scene_id in dubbing._chapters[0]["scene_ids"]
            ]
            self.assertEqual(len(opening), 1)
            self.assertEqual(
                dubbing._editors[opening[0]].toPlainText(),
                "Questa è la nuova apertura del capitolo.",
            )
            saved = yaml.safe_load(
                Path(os.path.join(folder, "output", "scenes.yaml")).read_text(encoding="utf-8")
            )
            ids = [int(scene["id"]) for scene in saved["scenes"]]
            self.assertIn(3, ids)
            self.assertNotIn(1, ids)
        panel.deleteLater()
        app.processEvents()


class VoiceReferenceTests(unittest.TestCase):
    def test_each_language_keeps_its_own_clip(self):
        prefs = store_voice_reference({}, "Italian", r"F:\it.wav", "Nelle ore silenziose.")
        prefs = store_voice_reference(prefs, "English", r"F:\en.wav", "In the quiet hours.")
        self.assertEqual(voice_reference(prefs, "Italian"), (r"F:\it.wav", "Nelle ore silenziose."))
        self.assertEqual(voice_reference(prefs, "English"), (r"F:\en.wav", "In the quiet hours."))
        self.assertEqual(prefs["reference_wav"], r"F:\en.wav")

    def test_legacy_english_clip_is_adopted_on_load(self):
        with tempfile.TemporaryDirectory() as folder:
            path = os.path.join(folder, "sleepy.yaml")
            path_file = Path(path)
            path_file.write_text(
                "reference_wav: F:/old.wav\n"
                "reference_transcript: In the quiet hours before dawn.\n"
                "checkpoint: ''\n",
                encoding="utf-8",
            )
            loaded = load_app_prefs(folder)
            self.assertEqual(voice_reference(loaded, "English")[0], "F:/old.wav")
            self.assertEqual(voice_reference(loaded, "Italian"), ("", ""))
            save_app_prefs(folder, loaded)
            again = load_app_prefs(folder)
            self.assertEqual(again["reference_wav_en"], "F:/old.wav")
            self.assertEqual(again["reference_transcript_en"], "In the quiet hours before dawn.")

    def test_words_per_chunk_spinbox_is_what_the_next_dub_uses(self):
        os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
        from PyQt6.QtWidgets import QApplication
        from ui.pipeline_controller import PipelineController
        from ui.sleepy_panel import SleepyPanel

        app = QApplication.instance() or QApplication([])
        panel = SleepyPanel(PipelineController())
        with tempfile.TemporaryDirectory() as folder:
            panel._config_dir = folder
            panel._vox_max_words.setValue(22)
            self.assertEqual(panel._prefs["vox_max_words"], 22)
            self.assertEqual(panel._dubbing._chunk_words, 22)
            self.assertEqual(panel._dubbing._italian_job_settings()["max_words_per_chunk"], 22)
            saved = load_app_prefs(folder)
            self.assertEqual(saved["vox_max_words"], 22)
            panel._dubbing.set_busy(True)
            self.assertFalse(panel._vox_max_words.isEnabled())
            panel._dubbing.set_busy(False)
            self.assertTrue(panel._vox_max_words.isEnabled())
            panel._mix_loudness.setCurrentIndex(panel._mix_loudness.findData("sleepy"))
            self.assertEqual(panel._prefs["mix_loudness_preset"], "sleepy")
            self.assertEqual(configured_loudness(panel._pipeline_config()), (-20.0, -3.0))
            self.assertIn("-20 LUFS", panel._mix_note.text())
            saved_mix = load_app_prefs(folder)
            self.assertEqual(saved_mix["mix_loudness_preset"], "sleepy")
            panel._mix_loudness.setCurrentIndex(panel._mix_loudness.findData("news"))
            self.assertEqual(configured_loudness(panel._pipeline_config()), (-15.0, -1.5))
        panel.deleteLater()
        app.processEvents()

    def test_voice_render_defaults_roundtrip(self):
        with tempfile.TemporaryDirectory() as folder:
            loaded = load_app_prefs(folder)
            self.assertEqual(loaded["vox_cfg"], 2.0)
            self.assertEqual(loaded["vox_steps"], 15)
            self.assertEqual(loaded["vox_max_words"], 34)
            self.assertEqual(loaded["vox_clause_pause_ms"], 60)
            self.assertEqual(loaded["vox_sentence_pause_ms"], 280)
            self.assertEqual(loaded["paragraph_pause_ms"], 550)
            self.assertIs(loaded["voice_polish"], True)
            self.assertEqual(loaded["mix_loudness_preset"], "news")
            loaded["vox_cfg"] = 2.4
            loaded["vox_steps"] = 20
            loaded["mix_loudness_preset"] = "sleepy"
            save_app_prefs(folder, loaded)
            again = load_app_prefs(folder)
            self.assertEqual(again["vox_cfg"], 2.4)
            self.assertEqual(again["vox_steps"], 20)
            self.assertEqual(again["vox_max_words"], 34)
            self.assertEqual(again["vox_clause_pause_ms"], 60)
            self.assertEqual(again["vox_sentence_pause_ms"], 280)
            self.assertEqual(again["paragraph_pause_ms"], 550)
            self.assertIs(again["voice_polish"], True)
            self.assertEqual(again["mix_loudness_preset"], "sleepy")


if __name__ == "__main__":
    unittest.main()
